"""電車信封「車控帳號：」空白（T-448）。

根因：訂單頁「交車與收尾款」的車控帳號在沒存過時，只在畫面上預設 Email 前綴（T-144，`initial`）；
自動儲存以頁面載入時的值為基準，沒人改動這一欄就不算修改、不會送出，資料庫仍是空白。
套表列印（Word 下載、直接列印 PDF、預覽）只讀已存的值，於是信封印出空白。
修正：已存的帳號照印；沒存時印新車主 Email 第一個 @ 之前的部分（和表單預設同一個函式）；
Email 也沒有才留白並提示「車控帳號」。
"""
import re
import zipfile
from decimal import Decimal
from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from pypdf import PdfReader

from sales.forms import OrderOperationsForm
from sales.models import OrderOperationsProfile, SalesOrder, VehicleModel
from sales.services import form_print, form_print_preview
from sales.tests import test_order_lifecycle as lifecycle


def docx_text(content):
    with zipfile.ZipFile(BytesIO(content)) as package:
        document = package.read("word/document.xml").decode("utf-8")
    return "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", document))


def pdf_text(content):
    return "".join("".join((page.extract_text() or "").split()) for page in PdfReader(BytesIO(content)).pages)


class EnvelopeControlAccountTests(TestCase):
    make_order = lifecycle.OrderLifecycleTests.make_order

    def setUp(self):
        lifecycle.OrderLifecycleTests.setUp(self)
        self.order, _vehicle = self.make_order(deposit=Decimal("5000"))
        self.client.force_login(self.user)
        self.electric()

    def electric(self, energy=VehicleModel.EnergyType.ELECTRIC):
        VehicleModel.objects.filter(pk=self.model.pk).update(energy_type=energy)

    def setup_owner(self, email="abcd@gnkl.com", account=""):
        SalesOrder.objects.filter(pk=self.order.pk).update(owner_email=email)
        OrderOperationsProfile.objects.update_or_create(order=self.order, defaults={"vehicle_control_account": account})

    def loaded(self):
        return SalesOrder.objects.select_related("vehicle_model", "source", "operations").get(pk=self.order.pk)

    def word_text(self):
        response = self.client.post(reverse("form_print_envelopes"), {"job": [f"{self.order.pk}:envelope"]})
        self.assertEqual(response.status_code, 200)
        return docx_text(b"".join(response.streaming_content))

    # ── 根因：畫面預設不等於已存 ─────────────────────────────────────────
    def test_root_cause_form_default_is_not_saved(self):
        self.setup_owner()
        profile = OrderOperationsProfile.objects.get(order=self.order)
        form = OrderOperationsForm(instance=profile, prefix="operations", section="fulfillment")

        self.assertEqual(form["vehicle_control_account"].value(), "abcd")  # 畫面看得到
        self.assertEqual(profile.vehicle_control_account, "")  # 沒改動就不會被自動儲存送出

    # ── 新行為：沒存時印 Email 前綴（Word、直接列印、預覽同一個值） ──────────
    def test_word_envelope_prints_email_prefix_when_account_unsaved(self):
        self.setup_owner()
        self.assertIn("車控帳號：abcd", self.word_text())

    def test_direct_print_pdf_prints_email_prefix(self):
        self.setup_owner()
        response = self.client.post(reverse("form_print_envelope_pdf"), {"job": [f"{self.order.pk}:envelope"]})
        self.assertEqual(response.status_code, 200)
        self.assertIn("車控帳號：abcd", pdf_text(b"".join(response.streaming_content)))

    def test_preview_prints_email_prefix(self):
        self.setup_owner()
        self.assertIn("車控帳號：abcd", pdf_text(form_print_preview.build_envelope_preview_pdf([self.loaded()])))

    def test_no_account_warning_when_email_prefix_is_used(self):
        self.setup_owner()
        order = self.loaded()
        values = form_print.form_values(order)
        self.assertEqual(values["vehicle_control_account"], "abcd")
        self.assertNotIn("車控帳號", form_print.form_warnings(order, values)["envelope"])

    def test_first_at_and_whitespace_rule_matches_form(self):
        self.setup_owner(email="  first @x@y.com ")
        self.assertEqual(form_print.form_values(self.loaded())["vehicle_control_account"], "first")

    def test_helper_rule(self):
        from sales.services.vehicle_control import default_vehicle_control_account

        for email, expected in (
            ("abcd@gnkl.com", "abcd"), (" first@x@y.com ", "first"), ("  a b @x.com", "a b"),
            ("", ""), (None, ""), ("abcd.gnkl.com", ""), ("@gnkl.com", ""), ("   @gnkl.com", ""),
            ("x" * 200 + "@a.com", "x" * 160),
        ):
            with self.subTest(email=email):
                self.assertEqual(default_vehicle_control_account(email), expected)

    # ── 既有行為不變 ───────────────────────────────────────────────────
    def test_saved_account_wins_over_email(self):
        self.setup_owner(account="saved-acct")
        self.assertIn("車控帳號：saved-acct", self.word_text())
        order = self.loaded()
        self.assertNotIn("車控帳號", form_print.form_warnings(order, form_print.form_values(order))["envelope"])

    def test_no_usable_email_stays_blank_and_warns(self):
        for email in ("", "abcd.gnkl.com", "@gnkl.com"):
            with self.subTest(email=email):
                self.setup_owner(email=email)
                order = self.loaded()
                values = form_print.form_values(order)
                self.assertEqual(values["vehicle_control_account"], "")
                self.assertIn("車控帳號", form_print.form_warnings(order, values)["envelope"])
                self.assertRegex(self.word_text(), r"車控帳號：車控密碼：")

    def test_password_logic_unchanged(self):
        self.setup_owner()
        self.assertIn("車控密碼：0912345678", self.word_text())  # 沒存密碼仍印車主電話
        order = self.loaded()
        self.assertIn("車控密碼（改印車主電話）", form_print.form_warnings(order, form_print.form_values(order))["envelope"])

    def test_gas_envelope_has_no_control_account(self):
        self.electric(VehicleModel.EnergyType.GAS)
        self.setup_owner()
        text = self.word_text()
        self.assertNotIn("車控", text)
        self.assertNotIn("abcd", text)
        order = self.loaded()
        warnings = form_print.form_warnings(order, form_print.form_values(order))["envelope"]
        self.assertFalse([item for item in warnings if "車控" in item])
