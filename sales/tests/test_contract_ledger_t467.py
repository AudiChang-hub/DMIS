"""T-467（使用者 2026-12-08）：給客人簽署的訂購單改用交車頁「應收怎麼算」的排法，叫「價款明細」。

- 訂購單 PDF 新版（預設）把「車價與費用明細」「收款資料」合成價款明細；舊版（明細表）原封保留，每次簽署、列印前可選，
  不存在訂單上（使用者選 B），電子簽署時把版本寫進事件紀錄。
- 簽署頁上方、建單確認頁、成立頁都列同一份價款明細（contract_ledger），總價、分期外應收、尾款＝contract_payment_amounts。
- 折扣列印使用者填的名稱（discount_reason），沒填寫「已核准優惠」；交車頁「應收怎麼算」同一規則。
- 訂金 0 不列「已收訂金」；0 元的費用不列；牌險照系統算寫「另計」；贈送配件列在配件底下寫「贈送」、不計入配件總額。
- 「總價」到「尾款」一定和確認事項、簽名同一頁。
- 已簽署的 PDF 存檔與內容指紋不因版面改變而變。
- 交車前確認的配件清單：數量｜品名｜金額，最後一列「配件總額（贈送不計）」。
"""
import hashlib
import re
from decimal import Decimal
from io import BytesIO

import pypdfium2 as pdfium
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from pypdf import PdfReader

from sales.models import AccessoryLine, OrderEvent, OtherFeeLine, SalesOrder
from sales.services.contract_ledger import (
    DISCOUNT_LABEL, contract_ledger, delivery_checklist, discount_label,
)
from sales.services.document_pdf_fonts import minus_sign
from sales.services.document_signing import current_fingerprint
from sales.services.order_contract_pdf import (
    VERSION_LEDGER, VERSION_TABLE, build_order_contract_pdf, contract_payment_amounts, contract_version,
)
from sales.services.payment_summary import balance_breakdown
from sales.tests import test_installment_receivable as receivable
from sales.tests import test_order_flow as flow
from sales.tests.order_document_page import document_texts, print_pages
from sales.tests.test_document_signing import signature_data_url
from sales.tests.test_money_clarity_t399 import ledger_rows  # noqa: F401  畫面價款明細的解析
from sales.tests.test_order_wizard import MEDIA

ZERO = Decimal("0")
FULLWIDTH_MINUS = "－"  # 系統字型（MSJH／文泉驛）的負號（U+FF0D，T-313）
# 訂購單 PDF 的負號（T-514）：有文件字型時印網頁同款「−」（U+2212），退回系統字型時印全形「－」。
PDF_MINUS = minus_sign()


def pdf_lines(pdf):
    """pdfium 依版面讀文字：同一列的儲存格以空白連成一行（價款明細「項目 小字 金額」一行）。"""
    document = pdfium.PdfDocument(pdf)
    try:
        return [page.get_textpage().get_text_range().split("\r\n") for page in document]
    finally:
        document.close()


def document_ledger_rows(html):
    """簽署頁嵌入的訂購單（T-489）價款明細：[(種類, 項目連同小字, 金額文字)]，格式同畫面的 ledger_rows。
    明細分成「總價」前（汰舊／補助之後）與「總價」到「尾款」（和簽名同一區塊）兩段，依序接起來。"""
    contract = html.split('data-order-doc="contract"', 1)[1].split("</article>", 1)[0]
    pattern = r'<div class="order-doc__ledger-row is-(\w+)"><dt>(.*?)</dt><dd[^>]*>(.*?)</dd></div>'
    strip = lambda text: re.sub(r"<[^>]+>", "", text).strip()  # noqa: E731
    return [(kind, strip(label), strip(value)) for kind, label, value in re.findall(pattern, contract)]


def document_ledger_blocks(html):
    """嵌入訂購單裡價款明細兩段 <dl> 的原始 HTML（檢查不該出現的金額用）。"""
    contract = html.split('data-order-doc="contract"', 1)[1].split("</article>", 1)[0]
    return "".join(re.findall(r'<dl class="order-doc__ledger".*?</dl>', contract, re.S))


def amounts_of(rows, kind):
    return [row.amount for row in rows if row.kind == kind]


class LedgerFixtures(TestCase):
    setUp_flow = flow.OrderFlowTests.setUp
    make_order = flow.OrderFlowTests.make_order
    fdd722 = receivable.InstallmentReceivableTests.fdd722

    def setUp(self):
        self.setUp_flow()

    def reload(self, order):
        return SalesOrder.objects.get(pk=order.pk)

    def cash_order(self, **fields):
        """現金單：車價 79,800、訂金 4,600；加購兩項（其一含工資、數量 2）與一項贈送。"""
        order = self.make_order()
        AccessoryLine.objects.create(order=order, name="後照鏡", quantity=2, amount=Decimal("800"), labor_fee=Decimal("100"))
        AccessoryLine.objects.create(order=order, name="安全帽", quantity=1, amount=Decimal("1200"))
        AccessoryLine.objects.create(order=order, name="手機架", quantity=1, amount=Decimal("600"),
                                     line_type=AccessoryLine.LineType.GIFT)
        defaults = {"plate_insurance_fee": Decimal("2000"), "plate_insurance_auto": False,
                    "plate_selection_fee": Decimal("1500")}
        defaults.update(fields)
        SalesOrder.objects.filter(pk=order.pk).update(**defaults)
        order = self.reload(order)
        order.actual_balance = order.calculated_balance = order.calculate_balance()
        order.save(update_fields=["actual_balance", "calculated_balance", "updated_at"])
        return self.reload(order)

    def assert_matches_contract_amounts(self, order, rows=None):
        rows = rows if rows is not None else contract_ledger(order)
        amounts = contract_payment_amounts(order)
        labels = [row.label for row in rows]
        self.assertEqual(rows[labels.index("總價")].amount, amounts["total"])
        self.assertEqual(rows[-1].label, "尾款")
        self.assertEqual(rows[-1].amount, amounts["balance"])
        if amounts["financed"]:
            self.assertEqual(rows[labels.index("分期外應收")].amount, amounts["receivable"])
        # 逐列加總：費用列＋總價前的扣項＝總價；總價起逐列加減＝尾款（尾款停在 0 的情況除外）。
        head = rows[:labels.index("總價")]
        charges = sum((row.amount for row in head if row.kind == "charge" and row.amount is not None), ZERO)
        minus = sum((row.amount for row in head if row.kind == "minus"), ZERO)
        self.assertEqual(charges + minus, amounts["total"])
        if "費用合計" in labels:
            self.assertEqual(rows[labels.index("費用合計")].amount, charges)
        tail = rows[labels.index("總價") + 1:-1]
        running = amounts["total"] + sum((row.amount for row in tail if row.kind == "minus"), ZERO)
        if running >= 0:
            self.assertEqual(running, amounts["balance"])
        return rows


class ContractLedgerRowsTests(LedgerFixtures):
    def test_cash_order_rows_in_order_with_gift_and_quantity(self):
        order = self.cash_order(approved_discount_amount=Decimal("1000"))
        rows = self.assert_matches_contract_amounts(order)
        view = [(row.kind, row.label, row.hint, row.text or row.amount) for row in rows]
        self.assertEqual(view, [
            ("charge", "車價", "通勤 125／白", Decimal("79800")),
            ("charge", "配件", "3 項，其中 1 項贈送", Decimal("3000")),
            ("item", "後照鏡 ×2", "", Decimal("1800")),
            ("item", "安全帽", "", Decimal("1200")),
            ("item", "手機架", "", "贈送"),
            ("charge", "牌險費", "", Decimal("2000")),
            ("charge", "選號費", "", Decimal("1500")),
            ("subtotal", "費用合計", "", Decimal("86300")),
            ("minus", DISCOUNT_LABEL, "", Decimal("-1000")),
            ("total", "總價", "", Decimal("85300")),
            ("minus", "已收訂金", order.deposit_date.strftime("%Y-%m-%d") if order.deposit_date else "", Decimal("-4600")),
            ("due", "尾款", "應收", Decimal("80700")),
        ])
        # 贈送不計入配件總額，配件總額＝訂單配件合計。
        self.assertEqual(order.accessory_total, Decimal("3000"))

    def test_installment_fdd722_reads_as_one_equation_with_discount_name(self):
        order = self.fdd722()
        rows = self.assert_matches_contract_amounts(order)
        labels = [row.label for row in rows]
        self.assertEqual(labels[labels.index("費用合計"):], [
            "費用合計", "配件金折抵", "總價", "車價分期（由分期公司付）", "分期外應收", "已收訂金", "尾款"])
        self.assertEqual([row.amount for row in rows[labels.index("總價"):]],
                         [Decimal("90100"), Decimal("-79800"), Decimal("10300"), Decimal("-7000"), Decimal("3300")])
        # 0 元配件（不是贈送）照列 $0：訂購單是約定內容。
        self.assertIn(("五匹手機架", ZERO), [(row.label, row.amount) for row in rows if row.kind == "item"])

    def test_zero_deposit_and_zero_fees_are_not_listed(self):
        order = self.cash_order(deposit_amount=ZERO, plate_selection_fee=ZERO, plate_insurance_fee=ZERO)
        rows = self.assert_matches_contract_amounts(order)
        labels = [row.label for row in rows]
        for hidden in ("已收訂金", "選號費", "牌險費", "動保設定費", "分期開辦費", "其他費用", "舊車稅金", "費用合計"):
            self.assertNotIn(hidden, labels)
        self.assertEqual(rows[-1].amount, rows[labels.index("總價")].amount)

    def test_system_plate_is_another_charge_and_never_shown(self):
        order = self.cash_order(plate_insurance_auto=True, plate_insurance_fee=Decimal("1396"))
        rows = self.assert_matches_contract_amounts(order)
        plate = next(row for row in rows if row.label == "牌險費")
        self.assertEqual((plate.text, plate.amount), ("另計", None))
        self.assertEqual(rows[-1].hint, "應收、牌險另計")
        self.assertNotIn(Decimal("1396"), [abs(row.amount) for row in rows if row.amount is not None])
        self.assertEqual(contract_payment_amounts(order)["hidden_plate"], Decimal("1396"))

    def test_credit_other_fees_valuation_and_adjustment_add_up(self):
        order = self.cash_order(old_vehicle_valuation=Decimal("3000"), old_vehicle_tax=Decimal("500"),
                                approved_discount_amount=Decimal("700"), discount_reason="最終成交抹零")
        AccessoryLine.objects.create(order=order, name="配件金 5000", amount=Decimal("-5000"), is_credit=True)
        OtherFeeLine.objects.create(order=order, name="文件處理", amount=Decimal("500"))
        OtherFeeLine.objects.create(order=order, name="代辦", amount=Decimal("300"))
        order = self.reload(order)
        rows = self.assert_matches_contract_amounts(order)
        view = {row.label: (row.kind, row.amount, row.hint) for row in rows}
        # 配件金最多折到配件小計 0：小計 3,000，面額 5,000 只折 3,000。
        self.assertEqual(view["配件金 5000（配件金）"], ("item", Decimal("-3000"), ""))
        self.assertEqual(view["配件"][1], ZERO)
        self.assertEqual(view["其他費用"], ("charge", Decimal("800"), "2 項"))
        self.assertEqual((view["文件處理"][1], view["代辦"][1]), (Decimal("500"), Decimal("300")))
        self.assertEqual(view["舊車稅金"][1], Decimal("500"))
        self.assertEqual(view["最終成交抹零"], ("minus", Decimal("-700"), ""))
        self.assertEqual(view["舊車估價折抵"], ("minus", Decimal("-3000"), ""))
        # 收支頁人工調整應收：差額列「應收調整」，排在總價前，總價仍等於 contract_payment_amounts。
        order.payment_records.filter(system_key="balance").update(expected_amount=50000, expected_amount_overridden=True)
        order = self.reload(order)
        rows = self.assert_matches_contract_amounts(order)
        labels = [row.label for row in rows]
        self.assertLess(labels.index("應收調整"), labels.index("總價"))

    def test_compulsory_insurance_gift_listed_as_gift(self):
        order = self.cash_order()
        AccessoryLine.objects.create(order=order, name="強制險", line_type=AccessoryLine.LineType.GIFT,
                                     is_compulsory_insurance=True)
        rows = self.assert_matches_contract_amounts(self.reload(order))
        self.assertIn(("item", "強制險", "贈送"), [(row.kind, row.label, row.text) for row in rows])
        self.assertEqual(next(row for row in rows if row.label == "配件").hint, "4 項，其中 2 項贈送")

    def test_discount_label_falls_back_when_blank(self):
        self.assertEqual(discount_label(""), "已核准優惠")
        self.assertEqual(discount_label("  "), "已核准優惠")
        self.assertEqual(discount_label("配件金"), "配件金")


class ContractPdfLedgerTests(LedgerFixtures):
    def test_default_is_ledger_and_legacy_table_is_kept(self):
        order = self.cash_order(approved_discount_amount=Decimal("1000"), discount_reason="最終成交抹零")
        self.assertEqual(contract_version(None), VERSION_LEDGER)
        self.assertEqual(contract_version("nope"), VERSION_LEDGER)
        self.assertEqual(contract_version(VERSION_TABLE), VERSION_TABLE)
        lines = pdf_lines(build_order_contract_pdf(order))[0]
        text = "\n".join(lines)
        self.assertIn("價款明細", lines)
        for legacy in ("車價與費用明細", "收款資料", "訂金收款日", "類別"):
            self.assertNotIn(legacy, text)
        for line in ("車價 通勤 125／白 $79,800", "配件 3 項，其中 1 項贈送 $3,000", "後照鏡 ×2 $1,800", "手機架 贈送",
                     "牌險費 $2,000", "選號費 $1,500", "費用合計 $86,300", f"最終成交抹零 {PDF_MINUS}$1,000",
                     "總價 $85,300", "尾款 （應收） $80,700"):
            self.assertIn(line, lines)
        self.assertIn(f"{PDF_MINUS}$4,600", text)
        # 只印這個字型畫得出來的那一種負號（文件字型「−」；退回系統字型時「−」沒有字形，印「－」）。
        self.assertNotIn(FULLWIDTH_MINUS if PDF_MINUS == "−" else "−", text)
        # 舊版照舊：明細表＋收款資料，折扣原因印在項目欄。
        legacy = "\n".join(pdf_lines(build_order_contract_pdf(order, version=VERSION_TABLE))[0])
        for part in ("車價與費用明細", "收款資料", "訂金收款日", "最終成交抹零"):
            self.assertIn(part, legacy)
        self.assertNotIn("價款明細", legacy)
        # 新版的汰舊／補助排在價款明細之前，價款明細之後緊接確認事項。
        self.assertLess(lines.index("汰舊／補助資料"), lines.index("價款明細"))
        self.assertLess(lines.index("尾款 （應收） $80,700"), lines.index("確認事項"))

    def test_total_to_balance_stays_with_terms_and_signature(self):
        order = self.cash_order()
        for index in range(30):
            AccessoryLine.objects.create(order=order, name=f"配件{index:02d}", amount=Decimal("100"))
        order = self.reload(order)
        pages = pdf_lines(build_order_contract_pdf(order))
        self.assertGreater(len(pages), 2)
        self.assertEqual(len(pages) % 2, 0)
        for page in pages:
            text = "\n".join(page)
            if "總價 $" in text or "尾款 （應收） $" in text:
                for part in ("總價 $", "尾款 （應收） $", "確認事項", "客戶簽名"):
                    self.assertIn(part, text)
        # 每聯都看得到總價與尾款各一次（兩聯）。
        self.assertEqual(sum("\n".join(page).count("總價 $") for page in pages), 2)
        continued = [page for page in pages if "價款明細（續）" in page]
        for page in continued:
            self.assertIn("確認事項", page)

    def test_new_pdf_strings_have_glyphs_in_both_fonts(self):
        from reportlab.pdfbase import pdfmetrics

        order = self.fdd722(installment_opening_fee=Decimal("1500"))
        texts = ["價款明細（續）", "贈送", "另計", "牌險另計", FULLWIDTH_MINUS, "$×，"]
        for row in contract_ledger(order) + contract_ledger(self.cash_order(plate_insurance_auto=True)):
            texts += [row.label, row.hint, row.text]
        characters = {char for text in texts for char in text if not char.isspace()}
        for name in ("MSJH", "MSJH-Bold"):
            glyphs = pdfmetrics.getFont(name).face.charToGlyph
            self.assertEqual(sorted(char for char in characters if ord(char) not in glyphs), [], name)

    def test_credit_minus_is_drawn(self):
        order = self.cash_order()
        AccessoryLine.objects.create(order=order, name="配件金 1000", amount=Decimal("-1000"), is_credit=True)
        document = pdfium.PdfDocument(build_order_contract_pdf(self.reload(order)))
        self.addCleanup(document.close)
        page = document[0]
        textpage = page.get_textpage()
        found = textpage.search(f"{PDF_MINUS}$1,000").get_next()
        self.assertIsNotNone(found)
        index, _count = found
        left, bottom, right, top = textpage.get_charbox(index, loose=True)
        scale = 300 / 72
        image = page.render(scale=scale, grayscale=True).to_pil().convert("L")
        height = page.get_height()
        crop = image.crop((int(left * scale), int((height - top) * scale), int(right * scale) + 1, int((height - bottom) * scale) + 1))
        self.assertLess(min(crop.getdata()), 128, "負號位置沒有畫出任何東西")


class SigningAndPrintTests(LedgerFixtures):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def sign(self, order, **extra):
        order = self.reload(order)
        data = {"documents": ["contract", "privacy"], "signer_name": "王小明", "agree": "1",
                "signature": signature_data_url(),
                "fingerprint_contract": order.document_fingerprint("contract"),
                "fingerprint_privacy": order.document_fingerprint("privacy")}
        data.update(extra)
        return self.client.post(reverse("order_sign", args=[order.pk]), data)

    def test_sign_page_shows_price_ledger_and_version_choice(self):
        order = self.cash_order(plate_insurance_auto=True, plate_insurance_fee=Decimal("1396"))
        response = self.client.get(reverse("order_sign", args=[order.pk]))
        html = response.content.decode()
        # T-489：簽署頁的價款明細就在嵌入的訂購單裡（原本是上方獨立的價款明細卡）。
        rows = document_ledger_rows(html)
        amounts = contract_payment_amounts(order)
        self.assertEqual(rows[0], ("charge", "車價通勤 125／白", "$79,800"))
        self.assertIn(("charge", "牌險費", "另計"), rows)
        self.assertIn(("item", "手機架", "贈送"), rows)
        self.assertIn(("total", "總價", f"${amounts['total']:,.0f}"), rows)
        self.assertEqual(rows[-1], ("due", "尾款（應收、牌險另計）", f"${amounts['balance']:,.0f}"))
        self.assertNotIn("1,396", document_ledger_blocks(html))
        self.assertEqual(response.context["contract_version"], VERSION_LEDGER)
        self.assertIn('<input type="hidden" name="contract_version" value="ledger">', html)
        self.assertIn('value="ledger" form="contract-version-form" checked', html)
        self.assertIn("order-document.css", html)
        legacy = self.client.get(reverse("order_sign", args=[order.pk]), {"contract_version": "table"}).content.decode()
        self.assertIn('<input type="hidden" name="contract_version" value="table">', legacy)
        self.assertIn('value="table" form="contract-version-form" checked', legacy)
        # T-489：兩份文件嵌入網頁（原本 2 張預覽圖）。
        self.assertEqual(len(document_texts(html)), 2)

    def test_signing_records_version_and_never_rewrites_signed_file(self):
        order = self.cash_order()
        fingerprint = order.document_fingerprint("contract")
        self.assertEqual(current_fingerprint(order, "contract"), fingerprint)
        build_order_contract_pdf(order)
        build_order_contract_pdf(order, version=VERSION_TABLE)
        self.assertEqual(current_fingerprint(self.reload(order), "contract"), fingerprint)  # 版面不影響指紋

        self.assertRedirects(self.sign(order, contract_version="table"), reverse("order_sign_done", args=[order.pk]))
        order = self.reload(order)
        self.assertEqual(order.signed_contract_fingerprint, fingerprint)
        event = OrderEvent.objects.get(order=order, event_type="contract_esigned")
        self.assertIn("訂購單版本：舊版（明細表）", event.description)
        self.assertNotIn("訂購單版本", OrderEvent.objects.get(order=order, event_type="privacy_esigned").description)
        with order.signed_contract.open("rb") as handle:
            stored = handle.read()
        stored_text = "".join(page.extract_text() or "" for page in PdfReader(BytesIO(stored)).pages)
        self.assertIn("收款資料", stored_text)  # 簽的是舊版
        digest = hashlib.sha256(stored).hexdigest()

        # 之後開簽署頁、列印（兩種版本）、改訂單內容，都不會重寫已簽檔案，指紋欄位也不變。
        self.client.get(reverse("order_sign", args=[order.pk]))
        self.client.get(reverse("contract_print", args=[order.pk]))
        self.client.get(reverse("contract_print", args=[order.pk]), {"contract_version": "table"})
        for version in ("ledger", "table"):
            printed = self.client.post(reverse("order_documents_print", args=[order.pk]),
                                       {"part": ["contract_store", "contract_customer"], "contract_version": version})
            self.assertEqual(printed.status_code, 200)
            content = b"".join(printed.streaming_content)
            printed_text = "".join(page.extract_text() or "" for page in PdfReader(BytesIO(content)).pages)
            self.assertEqual(printed_text, stored_text)  # 已電子簽署：印的是當時簽的檔案
        order = self.reload(order)
        order.vehicle_price = Decimal("81800")
        order.save()
        order = self.reload(order)
        with order.signed_contract.open("rb") as handle:
            self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), digest)
        self.assertEqual(order.signed_contract_fingerprint, fingerprint)
        self.assertTrue(order.signed_contract_is_electronic)

    def test_default_signing_uses_ledger_version(self):
        order = self.cash_order()
        self.sign(order)
        order = self.reload(order)
        with order.signed_contract.open("rb") as handle:
            text = "".join(page.extract_text() or "" for page in PdfReader(BytesIO(handle.read())).pages)
        self.assertIn("價款明細", text)
        self.assertNotIn("收款資料", text)
        event = OrderEvent.objects.get(order=order, event_type="contract_esigned")
        self.assertIn("訂購單版本：新版（價款明細）", event.description)

    def test_print_views_follow_chosen_version(self):
        order = self.cash_order()

        def text_of(response):
            # T-489：尚未簽署的列印是網頁，取各份文件的文字（已簽署才是 PDF）。
            return "".join(print_pages(self.client, response))

        self.assertIn("價款明細", text_of(self.client.get(reverse("contract_print", args=[order.pk]))))
        self.assertIn("收款資料", text_of(self.client.get(reverse("contract_print", args=[order.pk]),
                                                       {"contract_version": "table"})))
        part = {"part": ["contract_store"]}
        self.assertIn("價款明細", text_of(self.client.post(reverse("order_documents_print", args=[order.pk]), part)))
        self.assertIn("收款資料", text_of(self.client.post(reverse("order_documents_print", args=[order.pk]),
                                                       {**part, "contract_version": "table"})))
        detail = self.client.get(reverse("order_detail", args=[order.pk])).content.decode()
        self.assertIn('name="contract_version" value="ledger" checked', detail)
        self.assertIn('?contract_version=table" target="_blank">列印舊版空白合約</a>', detail)


class DeliveryScreensTests(LedgerFixtures):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_superuser("t467-root", password="test-only-123"))

    def delivery_html(self, order):
        page = self.client.get(reverse("order_detail", args=[order.pk])).content.decode()
        return page.split('id="panel-delivery"', 1)[1]

    def test_delivery_ledger_uses_discount_name(self):
        from django.template.loader import render_to_string

        order = self.fdd722()  # 已核准優惠 1,000，折扣原因「配件金折抵」；收支已同步，逐項加總對得上
        breakdown = balance_breakdown(order)
        self.assertTrue(breakdown["exact"])
        self.assertEqual(breakdown["discount_label"], "配件金折抵")
        self.assertIn(("配件金折抵", Decimal("1000"), "-"), breakdown["lines"])
        html = render_to_string("sales/_delivery_balance_ledger.html", {"balance_breakdown": breakdown})
        self.assertIn('<div class="ledger__row is-minus"><dt>配件金折抵</dt><dd>−$1,000</dd></div>', html)
        self.assertNotIn("已核准優惠", html)
        SalesOrder.objects.filter(pk=order.pk).update(discount_reason="")
        breakdown = balance_breakdown(self.reload(order))
        html = render_to_string("sales/_delivery_balance_ledger.html", {"balance_breakdown": breakdown})
        self.assertIn('<div class="ledger__row is-minus"><dt>已核准優惠</dt><dd>−$1,000</dd></div>', html)
        self.assertEqual(breakdown["due"], balance_breakdown(order)["due"])  # 只改名稱，應收不變

    def test_delivery_checklist_lists_quantity_name_amount_and_total(self):
        order = self.cash_order()
        AccessoryLine.objects.create(order=order, name="強制險", line_type=AccessoryLine.LineType.GIFT,
                                     is_compulsory_insurance=True)
        order = self.reload(order)
        checklist = delivery_checklist(order)
        self.assertEqual([line.name for line in checklist["lines"]], ["後照鏡", "安全帽", "手機架"])  # 強制險不是實物
        self.assertEqual((checklist["gifts"], checklist["total"], checklist["credit_applied"]), (1, Decimal("3000"), ZERO))
        prep = self.delivery_html(order).split("data-delivery-accessories", 1)[1].split("車輛交付", 1)[0]
        self.assertIn("共 3 項，其中 1 項贈送", prep)
        self.assertIn('<span role="cell" class="delivery-accessories__qty"><strong>2</strong></span>'
                      '<span role="cell" class="delivery-accessories__name">後照鏡</span>'
                      '<span role="cell" class="delivery-accessories__amount">$1,800</span>', prep)
        self.assertIn('<span class="delivery-accessories__gift">贈送</span>', prep)
        self.assertIn('配件總額<small>贈送不計</small></span><span role="cell" class="delivery-accessories__amount">$3,000</span>', prep)
        self.assertNotIn("配件金折抵", prep)
        # 總額＝價款明細的「配件」。
        self.assertEqual(next(row for row in contract_ledger(order) if row.label == "配件").amount, checklist["total"])

    def test_delivery_checklist_shows_credit_so_rows_add_up(self):
        order = self.cash_order()
        AccessoryLine.objects.create(order=order, name="配件金 1000", amount=Decimal("-1000"), is_credit=True)
        order = self.reload(order)
        prep = self.delivery_html(order).split("data-delivery-accessories", 1)[1].split("車輛交付", 1)[0]
        self.assertIn("配件金折抵</span><span role=\"cell\" class=\"delivery-accessories__amount\">−$1,000</span>", prep)
        self.assertIn('class="delivery-accessories__amount">$2,000</span>', prep)
        self.assertEqual(order.accessory_total, Decimal("2000"))


@override_settings(MEDIA_ROOT=MEDIA)
class IntakeLedgerTests(TestCase):
    """建單「確認送出」與「訂單已成立」：同一份價款明細，送出後與訂購單（contract_ledger）一致。"""
    from sales.tests import test_money_clarity_t399 as _t399

    setUp = _t399.IntakeBalanceA06Tests.setUp
    setUp_wizard = _t399.IntakeBalanceA06Tests.setUp_wizard
    image = _t399.IntakeBalanceA06Tests.image
    complete_data = _t399.IntakeBalanceA06Tests.complete_data
    post = _t399.IntakeBalanceA06Tests.post
    draft = _t399.IntakeBalanceA06Tests.draft
    walk_to = _t399.IntakeBalanceA06Tests.walk_to
    confirm_amounts = _t399.IntakeBalanceA06Tests.confirm_amounts
    submitted_rows = _t399.IntakeBalanceA06Tests.submitted_rows

    def accessories(self):
        from sales.models import AccessoryCategory, AccessoryProduct

        category = AccessoryCategory.objects.get(name="安全帽")
        helmet = AccessoryProduct.objects.create(name="T467 安全帽", sale_price=Decimal("1200"), labor_fee=Decimal("100"))
        holder = AccessoryProduct.objects.create(name="T467 手機架", sale_price=Decimal("600"))
        for product in (helmet, holder):
            product.categories.add(category)
        data = {"accessories-TOTAL_FORMS": "2", "accessories-INITIAL_FORMS": "0"}
        for index, (product, kind, quantity) in enumerate(((helmet, "purchase", "2"), (holder, "gift", "1"))):
            data.update({f"accessories-{index}-accessory_category": str(category.pk),
                         f"accessories-{index}-accessory_product": str(product.pk), f"accessories-{index}-quantity": quantity,
                         f"accessories-{index}-line_type": kind, f"accessories-{index}-amount": str(product.sale_price),
                         f"accessories-{index}-labor_fee": str(product.labor_fee), f"accessories-{index}-note": ""})
        return data

    def test_confirm_and_submitted_list_the_same_ledger_as_the_contract(self):
        # 贈送要有 order_gift 權限：改用 root（帳號 admin）建單（T-309）。
        root = get_user_model().objects.filter(username="admin").first() or get_user_model().objects.create_superuser(
            "admin", password="test-only-123")
        self.client.force_login(root)
        changes = dict(plate_insurance_fee="", deposit_amount="5000", deposit_date="2026-12-08", deposit_method="cash",
                       intake_discount_mode="amount", intake_discount_amount="1000", **self.accessories())
        draft = self.walk_to("confirm", **changes)
        rows, summary = self.confirm_amounts(draft)
        self.post("confirm", action="submit", draft=draft, **changes)
        order = SalesOrder.objects.get()
        amounts = contract_payment_amounts(order)
        self.assertIn(("charge", "配件2 項，其中 1 項贈送", "$2,600"), rows)
        self.assertIn(("item", "T467 安全帽 ×2", "$2,600"), rows)
        self.assertIn(("item", "T467 手機架", "贈送"), rows)
        self.assertIn(("charge", "牌險費", "另計"), rows)
        self.assertIn(("minus", "已核准優惠", "−$1,000"), rows)
        self.assertIn(("total", "總價", f"${amounts['total']:,.0f}"), rows)
        self.assertIn(("minus", "已收訂金2026-12-08", "−$5,000"), rows)
        self.assertEqual(rows[-1], ("due", "尾款（應收、牌險另計）", f"${amounts['balance']:,.0f}"))
        submitted, _html = self.submitted_rows(order)
        self.assertEqual(submitted, rows)
        self.assertEqual(len(contract_ledger(order)), len(rows))
