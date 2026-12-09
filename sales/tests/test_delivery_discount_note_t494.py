"""T-494：交車頁「應收怎麼算」的折扣列顯示優惠備註（內部），沒填維持「已核准優惠」（使用者選 A，2026-12-09）。

只改店內的交車步驟；訂購單、簽署頁、訂購單 PDF 仍印 discount_reason（T-467 的 discount_label），不出現內部備註。
"""
import re
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.urls import reverse
from pypdf import PdfReader

from sales.models import SalesOrder
from sales.services.payment_summary import balance_breakdown
from sales.tests.test_intake_deposit_discount import IntakeFixtures

NOTE = "配件金折1000+RUN 中古車收購2000 NOTE494X"
DISCOUNT_ROW = re.compile(r'<div class="ledger__row is-minus"><dt>(.*?)</dt><dd>(.*?)</dd></div>')


class DeliveryDiscountNoteTests(IntakeFixtures):
    def create_with_note(self, note=NOTE):
        response = self.submit(intake_discount_mode="amount", intake_discount_amount="1800", discount_internal_note=note)
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
        order = SalesOrder.objects.latest("pk")
        self.assertEqual((order.discount_reason, order.approved_discount_amount), ("", 1800))
        return order

    def delivery_panel(self, order):
        page = self.client.get(reverse("order_detail", args=[order.pk]), {"tab": "delivery"}).content.decode()
        return page.split('id="panel-delivery"', 1)[1].split('id="panel-', 1)[0]

    def discount_row(self, html):
        """「應收怎麼算」裡金額 −$1,800 的折扣列（標籤、金額）。"""
        rows = [row for row in DISCOUNT_ROW.findall(html) if row[1] == "−$1,800"]
        self.assertEqual(len(rows), 1, html)
        return rows[0]

    def test_delivery_ledger_discount_row_shows_internal_note(self):
        order = self.create_with_note()
        breakdown = balance_breakdown(order)
        self.assertTrue(breakdown["exact"])
        self.assertEqual(breakdown["discount_label"], NOTE)
        self.assertEqual(self.discount_row(self.delivery_panel(order)), (NOTE, "−$1,800"))

    def test_blank_or_whitespace_note_keeps_default_label(self):
        for note in ("", "   "):
            with self.subTest(note=repr(note)):
                order = self.create_with_note(note=note)
                SalesOrder.objects.filter(pk=order.pk).update(discount_internal_note=note)  # 只有空格的舊資料
                order.refresh_from_db()
                self.assertEqual(balance_breakdown(order)["discount_label"], "已核准優惠")
                self.assertEqual(self.discount_row(self.delivery_panel(order)), ("已核准優惠", "−$1,800"))

    def test_note_only_renames_row_amounts_unchanged(self):
        order = self.create_with_note()
        with_note = balance_breakdown(order)
        SalesOrder.objects.filter(pk=order.pk).update(discount_internal_note="")
        order.refresh_from_db()
        without = balance_breakdown(order)
        for key in ("due", "total", "charges_total", "discount", "deductions", "exact"):
            self.assertEqual(with_note[key], without[key], key)

    def test_note_never_on_contract_ledger_sign_page_or_pdf(self):
        from sales.services.contract_ledger import contract_ledger
        from sales.services.document_signing import contract_terms
        from sales.services.order_contract_pdf import build_order_contract_pdf
        order = self.create_with_note()
        self.assertIn("NOTE494X", self.delivery_panel(order))  # 店內交車步驟看得到
        labels = [row.label for row in contract_ledger(order)]
        self.assertIn("已核准優惠", labels)
        self.assertNotIn(NOTE, labels)
        self.assertNotIn("NOTE494X", str(contract_terms(order)))
        sign = self.client.get(reverse("order_sign", args=[order.pk]))
        self.assertEqual(sign.status_code, 200)
        self.assertContains(sign, "已核准優惠")
        self.assertNotContains(sign, "NOTE494X")
        text = "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(build_order_contract_pdf(order))).pages)
        self.assertIn("1,800", text)  # 讀得到 PDF 內容
        self.assertNotIn("NOTE494X", text)

    def test_long_note_wraps_in_label_and_amount_stays_one_piece(self):
        long_note = ("配件金折1000+RUN 中古車收購2000；店長同意再折抹零，老客戶介紹；" * 10)[:250]
        order = self.create_with_note(note=long_note)
        label, amount = self.discount_row(self.delivery_panel(order))
        self.assertEqual((label, amount), (long_note, "−$1,800"))  # 全文照列，不截斷；金額獨立在 dd
        html = render_to_string("sales/_delivery_balance_ledger.html", {"order": order, "balance_breakdown": balance_breakdown(order)})
        self.assertEqual(self.discount_row(html), (long_note, "−$1,800"))
        # 版面：列名欄可縮（minmax(0, 1fr)、min-width: 0）可換行，金額欄 auto 且不換行，長備註不會擠壓或折斷金額。
        css = (Path(settings.BASE_DIR) / "static" / "css" / "order-steps.css").read_text(encoding="utf-8")
        rule = lambda selector: re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css).group(1)  # noqa: E731
        self.assertIn("grid-template-columns: minmax(0, 1fr) auto", rule(".ledger__row"))
        self.assertIn("min-width: 0", rule(".ledger__row dt"))
        self.assertIn("white-space: nowrap", rule(".ledger__row dd"))
        self.assertNotIn("nowrap", rule(".ledger__row dt"))
