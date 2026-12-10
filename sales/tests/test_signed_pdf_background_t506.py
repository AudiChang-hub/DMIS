"""T-506（使用者 2026-12-09 選 A）：簽署當下凍結 HTML 快照、簽完列印直接印快照、存檔 PDF 背景產生。

- 簽署交易內只存快照與 SHA-256、建立 SignedDocumentRender（pending），不呼叫 Chromium；PDF 欄位先留空。
- 快照網址：單號與編號要對得上、必須是目前有效的那份、雜湊不符回 409 不回內容；只讀；權限同列印（export）。
- 列印規則（§3.2／§3.3，判斷集中在 signed_pdf.print_source）。
- 簽名畫布倍率與「簽名太短」門檻換算（§5.3）。
（背景轉檔與其鎖、交易的測試已隨 T-516 移除；SignedPdfConcurrencyTests 只留 T-514 簽署 1 秒內完成的案例，只在 PostgreSQL 跑。）

T-514（使用者 2026-12-09 選 A，PM 同意改測試）：新簽的單在簽名當下就用 reportlab 產生 PDF，不再凍結快照、不排背景。
背景轉檔、快照網址、快照列印只剩 2.62.x 已簽、PDF 還沒產生的舊單在用；這裡改用 order_document_page.legacy_signed_snapshot
（signed_pdf.freeze_snapshot）直接建這種舊單，原本的斷言照留。簽署本身的新行為見 test_signed_pdf_reportlab_t514。

T-516（使用者 2026-12-10 選 A，PM 同意改測試）：背景轉檔、documents 佇列、補排／重試、Chromium 都移除，
測這些功能的案例（排程、佇列、寫回、重試與通知、補排、真的跑 Chromium、認領與鎖）一併刪除；舊單改由
legacy_signed_snapshot 直接建資料（固定的 HTML 原件），快照網址、列印規則、--verify 的斷言照留。
"""
import base64
import hashlib
import importlib.util
import json
import re
import sys
import time
from io import BytesIO, StringIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import (Notification, OrderAccountProfile, PrintCompany, SalesOrder, SignatureMethod,
                          SignedDocumentRender)
from sales.services import signed_pdf
from sales.services.document_signing import decode_signature, document_state, signature_scale
from sales.tests import test_document_signing as signing
from sales.tests import test_order_flow as flow
from sales.tests.order_document_page import legacy_signed_snapshot

Status = SignedDocumentRender.Status


def fake_pdf(text="fake"):
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.add_metadata({"/Title": text})
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def stroke_png(scale, length=520, height=110):
    """依 signature-pad 的畫法模擬：CSS 600×200 的框、筆畫 2.6 CSS px，畫布像素 = CSS × 倍率。"""
    image = Image.new("RGBA", (int(600 * scale), int(200 * scale)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    points = [(40, 150), (40 + length * 0.3, 150 - height), (40 + length * 0.65, 150), (40 + length, 150 - height * 0.8)]
    draw.line([(x * scale, y * scale) for x, y in points], fill=(20, 20, 20, 255), width=max(1, round(2.6 * scale)))
    output = BytesIO()
    image.save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


class SignedPdfBase:
    setUp_flow = flow.OrderFlowTests.setUp
    make_order = flow.OrderFlowTests.make_order
    sign = signing.DocumentSigningTests.sign

    def setUp(self):
        self.setUp_flow()
        self.admin = get_user_model().objects.create_superuser("admin", password="test-pass-123")

    def sign_frozen(self, order, documents=("contract", "privacy"), signature=None):
        """2.62.x 的電子簽署：凍結快照、PDF 欄位留空、背景 job 還沒跑（T-514 起只剩舊單是這樣，直接建資料）。"""
        self.client.force_login(self.user)
        return [legacy_signed_snapshot(order, document, signature=signature) for document in documents]


class SigningFreezesSnapshotTests(SignedPdfBase, TestCase):
    def test_legacy_snapshot_is_self_contained_and_counts_as_signed(self):
        # T-514：簽署不再凍結快照（見 test_signed_pdf_reportlab_t514）；2.62.x 留下的快照照樣自給自足、算已簽。
        # T-516：Chromium 已移除，拿掉「不呼叫 Chromium」的 mock；pdf_title 欄位已從程式狀態移除，拿掉該斷言。
        order = self.make_order()
        renders = self.sign_frozen(order)
        self.assertEqual([item.document for item in renders], ["contract", "privacy"])
        order.refresh_from_db()
        for render in renders:
            with self.subTest(document=render.document):
                field = {"contract": "signed_contract", "privacy": "privacy_consent"}[render.document]
                self.assertFalse(getattr(order, field))
                self.assertEqual(getattr(order, f"{field}_method"), SignatureMethod.ELECTRONIC)
                self.assertEqual(getattr(order, f"{field}_fingerprint"), render.fingerprint)
                self.assertEqual(render.status, Status.PENDING)
                self.assertEqual(render.layout, "html")
                with render.snapshot.open("rb") as handle:
                    content = handle.read()
                self.assertEqual(hashlib.sha256(content).hexdigest(), render.snapshot_sha256)
                self.assertTrue(render.snapshot.name.startswith("orders/signing-snapshots/"))
                html = content.decode()
                # 自給自足：樣式內嵌、簽名是 data URL、有簽署人與內容指紋，沒有 script。
                self.assertIn("<style>", html)
                self.assertIn("data:image/png;base64,", html)
                self.assertIn("簽署人 王小明", html)
                self.assertIn(render.fingerprint[:12].upper(), html)
                self.assertNotRegex(html, r"<script\b")
                self.assertEqual(document_state(order, render.document), "electronic")
        self.assertEqual(renders[0].contract_version, "ledger")
        # 「電子簽署但沒檔」也算已簽：步驟、待辦、完成頁都看得到已簽。
        self.assertTrue(order.has_signed_contract)
        self.assertTrue(order.has_privacy_consent)
        self.assertTrue(order.signed_contract_is_electronic)
        self.assertEqual(order.signed_document_status, "2／2 已簽署")

    def test_signing_page_sends_canvas_scale(self):
        order = self.make_order()
        self.client.force_login(self.user)
        page = self.client.get(reverse("order_sign", args=[order.pk]))
        self.assertContains(page, 'name="signature_scale" value="1" data-signature-scale')


class BackgroundRenderTests(SignedPdfBase, TestCase):
    def test_tampered_snapshot_is_never_rendered_and_verify_reports_it(self):
        # T-516：背景轉檔已移除，只留 --verify 的核對。
        order = self.make_order()
        render = self.sign_frozen(order, documents=("privacy",))[0]
        out = StringIO()
        call_command("render_signed_documents", "--verify", stdout=out)
        self.assertIn("核對 1 份簽署快照；不符 0 份", out.getvalue())
        render.snapshot.storage.delete(render.snapshot.name)
        render.snapshot.storage.save(render.snapshot.name, ContentFile(b"<html>changed</html>"))
        with self.assertRaises(CommandError):
            call_command("render_signed_documents", "--verify", stdout=StringIO())

    def test_order_page_shows_pending_state_and_links_snapshot(self):
        # T-516：不再補產生 PDF，「存檔 PDF 產生中」改成「只有簽署快照（無存檔 PDF）」。
        order = self.make_order()
        contract, _privacy = self.sign_frozen(order)
        page = self.client.get(reverse("order_detail", args=[order.pk]))
        snapshot_url = reverse("order_signed_snapshot", args=[order.pk, contract.pk])
        self.assertContains(page, "只有簽署快照（無存檔 PDF）")
        self.assertContains(page, f'href="{snapshot_url}"')
        self.assertContains(page, '<small class="slot-row__note">只有簽署快照（無存檔 PDF）</small>')  # 附件分頁的文件格


class SnapshotUrlTests(SignedPdfBase, TestCase):
    def setUp(self):
        super().setUp()
        self.order = self.make_order()
        self.contract, self.privacy = self.sign_frozen(self.order)
        self.url = reverse("order_signed_snapshot", args=[self.order.pk, self.contract.pk])

    def test_returns_stored_bytes_with_locked_down_headers_and_no_writes(self):
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        with self.contract.snapshot.open("rb") as handle:
            self.assertEqual(response.content, handle.read())
        self.assertEqual(response["Content-Type"], "text/html; charset=utf-8")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("private", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["Content-Security-Policy"],
                         "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox")
        self.assertEqual(response["X-Frame-Options"], "DENY")
        writes = [q["sql"] for q in ctx.captured_queries
                  if re.match(r"^\s*(INSERT|UPDATE|DELETE)", q["sql"], re.I) and "django_session" not in q["sql"]]
        self.assertEqual(writes, [])
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_other_order_superseded_and_paper_return_404(self):
        other = self.make_order()
        self.assertEqual(self.client.get(reverse("order_signed_snapshot", args=[other.pk, self.contract.pk])).status_code, 404)
        # 改上傳紙本：快照不再有效。
        SalesOrder.objects.filter(pk=self.order.pk).update(privacy_consent_method=SignatureMethod.PAPER)
        privacy_url = reverse("order_signed_snapshot", args=[self.order.pk, self.privacy.pk])
        self.assertEqual(self.client.get(privacy_url).status_code, 404)
        # 再簽一次：舊的被取代。
        newer = self.sign_frozen(self.order, documents=("contract",))[0]
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(reverse("order_signed_snapshot", args=[self.order.pk, newer.pk])).status_code, 200)

    def test_tampered_snapshot_returns_409_without_content_and_notifies_admin_once(self):
        storage, name = self.contract.snapshot.storage, self.contract.snapshot.name
        storage.delete(name)
        storage.save(name, ContentFile("<html><body>竄改後的內容</body></html>".encode()))
        with self.assertLogs("sales.views", level="ERROR"), self.captureOnCommitCallbacks(execute=True):
            first = self.client.get(self.url)
        self.assertEqual(first.status_code, 409)
        self.assertNotIn("竄改後的內容", first.content.decode())
        with self.assertLogs("sales.views", level="ERROR"), self.captureOnCommitCallbacks(execute=True):
            self.client.get(self.url)
        self.assertEqual(Notification.objects.filter(event_key="signed_snapshot_tampered").count(), 1)

    def test_requires_export_permission(self):
        clerk = get_user_model().objects.create_user("t506-clerk")
        UserAccessState.objects.create(user=clerk, configured=True)
        grant = ScreenAccessGrant.objects.create(user=clerk, screen_key="orders", view=True, operate=True)
        self.client.force_login(clerk)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        grant.export = True
        grant.save()
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_own_scope_cannot_open_other_accounts_snapshot(self):
        """訂單範圍同列印：order_scope＝own 只能取本人開的單的快照，看不到的單一律 404。"""
        clerk = get_user_model().objects.create_user("t506-own-clerk")
        OrderAccountProfile.objects.create(user=clerk, order_scope="own")
        UserAccessState.objects.create(user=clerk, configured=True)
        ScreenAccessGrant.objects.create(user=clerk, screen_key="orders", view=True, operate=True, export=True)
        self.client.force_login(clerk)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        SalesOrder.objects.filter(pk=self.order.pk).update(submitted_by=clerk)
        self.assertEqual(self.client.get(self.url).status_code, 200)


class PrintRuleTests(SignedPdfBase, TestCase):
    """§3.2 表格每一列；判斷集中在 signed_pdf.print_source（§3.3）。"""

    def print_parts(self, order, parts, method="post"):
        url = reverse("order_documents_print", args=[order.pk])
        return getattr(self.client, method)(url, {"part": parts})

    def sources(self, response):
        match = re.search(r'<script id="signed-print-sources" type="application/json">(.*?)</script>',
                          response.content.decode(), re.S)
        return json.loads(match.group(1))

    def test_print_source_rule(self):
        order = self.make_order()
        self.assertEqual(signed_pdf.print_source(order, "contract"), signed_pdf.BLANK)
        self.sign_frozen(order, documents=("contract",))
        order.refresh_from_db()
        self.assertEqual(signed_pdf.print_source(order, "contract"), signed_pdf.SNAPSHOT)
        order.signed_contract.save("x.pdf", ContentFile(fake_pdf()), save=True)
        self.assertEqual(signed_pdf.print_source(order, "contract"), signed_pdf.PDF)
        SalesOrder.objects.filter(pk=order.pk).update(signed_contract_method=SignatureMethod.PAPER)
        order.refresh_from_db()
        self.assertEqual(signed_pdf.print_source(order, "contract"), signed_pdf.BLANK)

    def test_all_unsigned_prints_blank_pdf(self):
        # T-514：勾選的都沒簽 → reportlab 空白 PDF（原本是網頁列印頁），不走快照列印頁。
        order = self.make_order()
        self.client.force_login(self.user)
        response = self.print_parts(order, ["contract_store", "privacy"])
        self.assertEqual(response["Content-Type"], "application/pdf")
        pages = [page.extract_text() for page in PdfReader(BytesIO(b"".join(response.streaming_content))).pages]
        self.assertEqual(len(pages), 2)
        self.assertIn("個 人 資 料 使 用 同 意 書", pages[1])

    def test_signed_with_pdf_ready_uses_existing_pdf_merge(self):
        order = self.make_order()
        self.client.force_login(self.user)
        self.sign(order)
        response = self.print_parts(order, ["contract_customer", "privacy"])
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_pdf_not_ready_prints_snapshot_page_without_waiting(self):
        # T-516：html_pdf 已移除，拿掉「列印不應轉檔」的 mock，其餘斷言不變。
        order = self.make_order()
        contract, privacy = self.sign_frozen(order)
        response = self.print_parts(order, ["contract_customer", "privacy"])
        self.assertTrue(response["Content-Type"].startswith("text/html"))
        self.assertEqual(response["Cache-Control"], "private, no-store, max-age=0")
        self.assertContains(response, "客人簽署當下保存的內容")
        self.assertEqual(self.sources(response), [
            {"kind": "snapshot", "label": "車輛訂購單", "keep": ["customer"],
             "url": reverse("order_signed_snapshot", args=[order.pk, contract.pk])},
            {"kind": "snapshot", "label": "個人資料使用同意書", "keep": [],
             "url": reverse("order_signed_snapshot", args=[order.pk, privacy.pk])},
        ])
        self.assertContains(response, "js/signed-snapshot-print.js")

    def test_snapshot_page_also_uses_snapshot_for_documents_whose_pdf_is_ready(self):
        order = self.make_order()
        contract, privacy = self.sign_frozen(order)
        # T-516：背景轉檔已移除，訂購單的存檔 PDF 直接存進附件欄位（同當時轉好寫回的狀態）。
        order.refresh_from_db()
        order.signed_contract.save("contract.pdf", ContentFile(fake_pdf()), save=True)
        response = self.print_parts(order, ["contract_store", "contract_customer", "privacy"])
        self.assertEqual([item["kind"] for item in self.sources(response)], ["snapshot", "snapshot"])
        self.assertEqual(self.sources(response)[0]["keep"], ["store", "customer"])

    def test_mixed_with_unsigned_document_adds_blank_into_same_frame(self):
        order = self.make_order()
        self.sign_frozen(order, documents=("contract",))
        response = self.print_parts(order, ["contract_customer", "privacy"])
        self.assertEqual([item["kind"] for item in self.sources(response)], ["snapshot", "blank"])
        html = response.content.decode()
        self.assertIn('<template id="signed-print-blank-0">', html)
        self.assertIn('<template id="signed-print-blank-style">', html)
        self.assertEqual(html.count('data-order-doc="privacy"'), 1)

    def test_old_order_with_pdf_only_gets_archive_pdf_button(self):
        order = self.make_order()
        self.sign_frozen(order, documents=("contract",))
        # T-506 以前簽的個資同意書：只有存檔 PDF，沒有快照。
        order.refresh_from_db()
        order.privacy_consent.save("old.pdf", ContentFile(fake_pdf()), save=False)
        order.privacy_consent_method = SignatureMethod.ELECTRONIC
        order.privacy_consent_fingerprint = order.document_fingerprint("privacy")
        order.save()
        response = self.print_parts(order, ["contract_customer", "privacy"], method="get")
        self.assertEqual([item["kind"] for item in self.sources(response)], ["snapshot"])
        self.assertContains(response, "列印存檔 PDF")
        self.assertContains(response, reverse("order_documents_print", args=[order.pk]) + "?part=privacy")
        self.assertContains(response, "data-legacy-pdf-notice")

    def test_tax_consent_prints_separately_from_snapshot_page(self):
        self.model.brand = "SUZUKI"
        self.model.save()
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(is_trade_in_subsidy=True)
        self.sign_frozen(order, documents=("contract",))
        response = self.print_parts(order, ["contract_customer", "tax_consent"])
        self.assertContains(response, "列印欣鈴退稅同意書（PDF）")
        self.assertContains(response, "data-tax-consent-notice")
        self.assertContains(response, 'method="post"')
        self.assertContains(response, 'name="part" value="tax_consent"')


class SignatureClarityTests(TestCase):
    def test_scale_three_gives_three_times_the_pixels(self):
        def cropped(scale):
            return Image.open(BytesIO(decode_signature(stroke_png(scale), scale))).size

        one, three = cropped(1), cropped(3)
        pad = 16  # 裁切時四邊各留 8 px
        self.assertAlmostEqual((three[0] - pad) / (one[0] - pad), 3, delta=0.15)
        self.assertAlmostEqual((three[1] - pad) / (one[1] - pad), 3, delta=0.2)

    def test_too_short_judgement_is_the_same_at_one_and_three_times(self):
        short = {"length": 18, "height": 6}
        for scale in (1, 3):
            with self.subTest(scale=scale):
                with self.assertRaises(ValidationError):
                    decode_signature(stroke_png(scale, **short), scale)
                self.assertTrue(decode_signature(stroke_png(scale), scale))
        # 不換算門檻的話，3 倍畫布上的同一筆短簽名會被放過。
        self.assertTrue(decode_signature(stroke_png(3, **short), 1))

    def test_small_signature_at_three_times_is_at_least_376_dpi(self):
        # 個資同意書簽名最高印 0.55 吋（訂購單 0.48 吋）；小簽名墨跡高約 63 CSS px。
        height = Image.open(BytesIO(decode_signature(stroke_png(3, height=63), 3))).size[1]
        self.assertGreaterEqual(height / 0.55, 376)

    def test_wide_desktop_pad_at_three_times_is_accepted(self):
        # 桌機簽名框 1338×240 CSS px，3 倍＝4014×720，超過舊的 4000 px 長邊上限，不能被拒收。
        image = Image.new("RGBA", (4014, 720), (0, 0, 0, 0))
        ImageDraw.Draw(image).line([(300, 500), (1500, 200), (2800, 520)], fill=(20, 20, 20, 255), width=8)
        output = BytesIO()
        image.save(output, format="PNG")
        self.assertTrue(decode_signature("data:image/png;base64," + base64.b64encode(output.getvalue()).decode(), 3))

    def test_canvas_over_pixel_limit_is_rejected(self):
        output = BytesIO()
        Image.new("RGBA", (12000, 1400), (0, 0, 0, 0)).save(output, format="PNG")
        with self.assertRaisesMessage(ValidationError, "簽名格式不正確"):
            decode_signature("data:image/png;base64," + base64.b64encode(output.getvalue()).decode(), 3)

    def test_scale_is_clamped_to_one_to_four(self):
        self.assertEqual(signature_scale(None), 1)
        self.assertEqual(signature_scale("abc"), 1)
        self.assertEqual(signature_scale("nan"), 1)
        self.assertEqual(signature_scale("0.5"), 1)
        self.assertEqual(signature_scale("3"), 3)
        self.assertEqual(signature_scale("9"), 4)


@skipUnlessDBFeature("has_select_for_update_skip_locked", "has_select_for_update_nowait", "has_select_for_update_of")
class SignedPdfConcurrencyTests(SignedPdfBase, TransactionTestCase):
    """鎖與交易：只在 PostgreSQL 跑（CI 的 PostgreSQL job）。"""

    def setUp(self):
        super().setUp()
        # TransactionTestCase 每個測試後清空資料表，migration 0148 種下的本店公司（key="home"）會被清掉，
        # 簽署頁就回 409「請先確認開單公司」。這裡補回一筆（TestCase 的測試靠 migration 那筆，不受影響）。
        PrintCompany.objects.update_or_create(key="home", defaults=dict(
            legal_name="測試機車行", tax_id="12345678", address="測試地址", phone="02-1234"))

    def test_signing_is_fast_without_snapshot_or_chromium(self):
        # T-514 的簽署：當場產生 reportlab PDF，不建快照、不呼叫 Chromium，仍在 1 秒內完成。
        # T-516 補回（原本在 test_signing_is_fast_and_rendering_runs_outside_transaction_without_order_lock）：
        # html_pdf 已移除，改成確認它不存在、簽署期間也沒有載入 playwright。
        self.assertIsNone(importlib.util.find_spec("sales.services.html_pdf"))
        self.client.force_login(self.user)
        signed_now = self.make_order()
        # 先開一次簽署頁（同一組模板），量的是按下簽署後的時間，不含第一次載入模板。
        self.assertEqual(self.client.get(reverse("order_sign", args=[signed_now.pk])).status_code, 200)
        loaded_before = set(sys.modules)
        started = time.monotonic()
        response = self.sign(signed_now)
        elapsed = time.monotonic() - started
        loaded = set(sys.modules) - loaded_before
        self.assertEqual(response.status_code, 302)
        self.assertLess(elapsed, 1)
        self.assertFalse(SignedDocumentRender.objects.filter(order=signed_now).exists())
        self.assertFalse([name for name in loaded if name == "playwright" or name.startswith("playwright.")])
        self.assertNotIn("sales.services.html_pdf", sys.modules)
