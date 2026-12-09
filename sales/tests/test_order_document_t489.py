"""T-489（使用者 2026-12-09 選 A）：訂購單＋個資同意書改網頁版面，簽完由 headless Chromium 轉成 PDF 存檔。

- 簽署頁直接嵌入網頁文件（不再把 PDF 轉圖）；列印用瀏覽器列印；已電子簽署的文件列印仍讀存檔 PDF。
- 中古車的引擎／車身號碼與車牌各自獨立一列，「車型／車色」只放車型與車色；新車沒有這一列。
- 存檔 PDF 存回原附件欄位，事件紀錄照舊記指紋、SHA-256、訂購單版本，另記「版面：網頁版」。
- 設定 DMIS_DOCUMENT_PDF_ENGINE=reportlab 整套切回原本的 PDF（過渡期退路）。
- 欣鈴退稅同意書不在範圍，維持 PDF。

T-514（使用者 2026-12-09 選 A，PM 同意改測試）：簽署頁照舊嵌入網頁版；存檔改成簽名當下用 reportlab 產生，
列印一律印 PDF（未簽印 reportlab 空白文件、退稅同意書接在同一份），DMIS_DOCUMENT_PDF_ENGINE 不再有作用。
這裡的列印、存檔、失敗處理測試照新行為改寫，斷言的內容不變。
"""
import re
import unicodedata
import time
from decimal import Decimal
from io import BytesIO
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse
from pypdf import PdfReader

from sales.models import AccessoryLine, SalesOrder
from sales.services import html_pdf
from sales.services.order_document import contract_detail_rows, info_fields, render_archive_html
from sales.services.used_vehicle import resolve_used_vehicle
from sales.tests import test_order_flow as flow
from sales.tests import test_document_signing as signing
from sales.tests.order_document_page import document_texts


def pdf_pages(content):
    return [page.extract_text() or "" for page in PdfReader(BytesIO(content)).pages]


def visible_text(html):
    """模板輸出的可見文字（去掉標籤與多餘空白），檢查文件內容用。"""
    html = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


class WebDocumentTests(TestCase):
    setUp = flow.OrderFlowTests.setUp
    make_order = flow.OrderFlowTests.make_order
    sign = signing.DocumentSigningTests.sign

    def used_order(self, identifier="ENG-778／VIN-990", plate="ABC-1234"):
        order = self.make_order()
        # 中古車開單時打字的車型掛在佔位廠牌「中古車」下（services/used_vehicle.py）。
        model, color = resolve_used_vehicle("SYM JET SL 125 2019 年", "消光黑")
        SalesOrder.objects.filter(pk=order.pk).update(
            transaction_type=SalesOrder.TransactionType.USED, used_vehicle_identifier=identifier,
            final_plate_number=plate, vehicle_model=model, color=color,
        )
        return SalesOrder.objects.get(pk=order.pk)

    # ── 中古車號碼獨立一列 ─────────────────────────────
    def test_used_car_identifier_and_plate_have_their_own_row(self):
        fields = {item.key or item.label: item for item in info_fields(self.used_order())}
        # 使用者 2026-12-09：中古車不印佔位廠牌「中古車」，只印打的車型與車色。
        self.assertEqual(fields["vehicle"].lines, ["SYM JET SL 125 2019 年／消光黑"])
        self.assertEqual(fields["used_identifier"].label, "引擎／車身號碼")
        self.assertEqual(fields["used_identifier"].lines, ["ENG-778／VIN-990"])
        self.assertEqual(fields["used_plate"].label, "車牌")
        self.assertEqual(fields["used_plate"].lines, ["ABC-1234"])
        labels = [item.label for item in info_fields(self.used_order())]
        self.assertLess(labels.index("車型／車色"), labels.index("引擎／車身號碼"))
        self.assertLess(labels.index("車牌"), labels.index("備註"))

    def test_used_car_blank_numbers_print_dash_and_new_car_has_no_row(self):
        fields = {item.key: item for item in info_fields(self.used_order(identifier="", plate="")) if item.key}
        self.assertEqual(fields["used_identifier"].lines, ["—"])
        self.assertEqual(fields["used_plate"].lines, ["—"])
        new_fields = info_fields(self.make_order())
        self.assertEqual(next(item for item in new_fields if item.key == "vehicle").lines, ["測試廠牌 通勤 125／白"])
        new_labels = [item.label for item in new_fields]
        self.assertNotIn("引擎／車身號碼", new_labels)
        self.assertNotIn("車牌", new_labels)

    # ── 簽署頁 ─────────────────────────────────────
    def test_sign_page_embeds_web_documents_instead_of_pdf_images(self):
        order = self.used_order()
        self.client.force_login(self.user)
        response = self.client.get(reverse("order_sign", args=[order.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store, max-age=0")
        self.assertNotContains(response, "data:image/png;base64,")
        self.assertContains(response, 'data-order-doc="contract"')
        self.assertContains(response, 'data-order-doc="privacy"')
        self.assertContains(response, "css/order-document.css")
        text = visible_text(response.content.decode())
        self.assertIn("車 輛 訂 購 單", text)
        self.assertIn("個 人 資 料 使 用 同 意 書", text)
        self.assertIn("引擎／車身號碼 ENG-778／VIN-990", text)
        self.assertIn("車牌 ABC-1234", text)
        self.assertIn("車型／車色 SYM JET SL 125 2019 年／消光黑 ", text)
        self.assertIn("尾款", text)
        # 簽署頁不分聯；簽名欄先放預留位置，客人簽名後由畫面帶入預覽。
        self.assertNotIn("店家留存聯", text)
        self.assertContains(response, "data-doc-signature-hint", count=2)

    def test_sign_page_version_switch_changes_the_embedded_middle_section(self):
        order = self.make_order()
        self.client.force_login(self.user)
        ledger = visible_text(self.client.get(reverse("order_sign", args=[order.pk])).content.decode())
        table = visible_text(self.client.get(reverse("order_sign", args=[order.pk]), {"contract_version": "table"}).content.decode())
        self.assertIn("價款明細", ledger)
        self.assertNotIn("車價與費用明細", ledger)
        self.assertIn("車價與費用明細", table)
        self.assertIn("收款資料", table)
        # 頁首、車主資料、確認事項、簽名區兩版共用。
        for shared in ("訂單與車主資料", "汰舊／補助資料", "確認事項", "承辦人員：", "客戶簽名："):
            with self.subTest(shared=shared):
                self.assertIn(shared, ledger)
                self.assertIn(shared, table)

    # ── 列印 ──────────────────────────────────────
    def test_blank_contract_print_is_a_pdf_with_two_copies(self):
        order = self.make_order()
        self.client.force_login(self.user)
        response = self.client.get(reverse("contract_print", args=[order.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(response["Cache-Control"], "private, no-store, max-age=0")
        pages = pdf_pages(b"".join(response.streaming_content))
        self.assertEqual(len(pages), 2)
        self.assertIn("店家留存聯", pages[0])
        self.assertIn("客戶留存聯", pages[1])
        for text in pages:
            self.assertIn("價款明細", text)
            self.assertNotIn("電子簽署", text)
        table = self.client.get(reverse("contract_print", args=[order.pk]), {"contract_version": "table"})
        self.assertIn("車價與費用明細", "".join(pdf_pages(b"".join(table.streaming_content))))

    def test_blank_privacy_print_is_a_pdf(self):
        order = self.make_order()
        self.client.force_login(self.user)
        response = self.client.get(reverse("privacy_consent_print", args=[order.pk]))
        self.assertEqual(response["Content-Type"], "application/pdf")
        pages = pdf_pages(b"".join(response.streaming_content))
        self.assertEqual(len(pages), 1)
        self.assertIn("親愛的車主 王小明 您好", pages[0])
        self.assertIn(f"訂單編號：{order.number}", pages[0])

    def test_print_picker_always_prints_one_pdf(self):
        order = self.make_order()
        self.client.force_login(self.user)
        url = reverse("order_documents_print", args=[order.pk])
        blank = self.client.post(url, {"part": ["contract_store", "privacy"], "contract_version": "table"})
        self.assertEqual(blank["Content-Type"], "application/pdf")
        pages = pdf_pages(b"".join(blank.streaming_content))
        self.assertEqual(len(pages), 2)
        self.assertIn("店家留存聯", pages[0])
        self.assertIn("車價與費用明細", pages[0])
        self.assertIn("個 人 資 料 使 用 同 意 書", pages[1])

        self.sign(order, documents=("contract",))
        signed = self.client.get(url, {"part": ["contract_customer", "privacy"]})
        self.assertEqual(signed["Content-Type"], "application/pdf")
        pages = pdf_pages(b"".join(signed.streaming_content))
        self.assertEqual(len(pages), 2)
        self.assertIn("客戶留存聯", pages[0])
        self.assertIn("電子簽署", pages[0])
        self.assertNotIn("電子簽署", pages[1])
        # 只勾還沒簽的個資同意書：印空白 PDF。
        privacy_only = self.client.get(url, {"part": ["privacy"]})
        self.assertEqual(privacy_only["Content-Type"], "application/pdf")
        pages = pdf_pages(b"".join(privacy_only.streaming_content))
        self.assertEqual(len(pages), 1)
        self.assertNotIn("電子簽署", pages[0])

    def test_tax_consent_is_appended_to_the_same_pdf(self):
        self.model.brand = "SUZUKI"
        self.model.save()
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(is_trade_in_subsidy=True)
        self.client.force_login(self.user)
        url = reverse("order_documents_print", args=[order.pk])
        page = self.client.post(url, {"part": ["contract_store", "privacy", "tax_consent"]})
        self.assertEqual(page["Content-Type"], "application/pdf")
        pages = pdf_pages(b"".join(page.streaming_content))
        self.assertEqual(len(pages), 3)
        self.assertIn("店家留存聯", pages[0])
        self.assertIn("個 人 資 料 使 用 同 意 書", pages[1])
        self.assertIn("申請退稅同意書", pages[2])
        only_tax = self.client.get(url, {"part": ["tax_consent"]})
        self.assertEqual(only_tax["Content-Type"], "application/pdf")
        self.assertEqual(len(pdf_pages(b"".join(only_tax.streaming_content))), 1)
        # 「列印全部客戶簽署文件」連結（GET、不帶 part）：兩聯、個資同意書、退稅同意書一次印完，不會漏印。
        print_all = pdf_pages(b"".join(self.client.get(url).streaming_content))
        self.assertEqual(len(print_all), 4)
        self.assertIn("申請退稅同意書", print_all[3])
        # 不需要退稅同意書的單不附。
        SalesOrder.objects.filter(pk=order.pk).update(is_trade_in_subsidy=False)
        without = pdf_pages(b"".join(self.client.get(url).streaming_content))
        self.assertEqual(len(without), 3)
        self.assertNotIn("申請退稅同意書", "".join(without))

    # ── 存檔 ──────────────────────────────────────
    def test_archive_html_has_no_external_resources(self):
        order = self.used_order()
        html = render_archive_html(order, "contract")
        self.assertNotRegex(html, r"<(link|script|iframe)\b")
        self.assertNotRegex(html, r"(src|href)=\"(?!data:)")
        self.assertNotRegex(html, r"url\((?!\"?data:)")
        self.assertNotIn("@import", html)
        self.assertIn("<style>", html)
        self.assertEqual(html.count('data-order-doc="contract"'), 2)

    def test_signing_archives_reportlab_pdf_and_records_confirmation_layout(self):
        import hashlib

        order = self.used_order()
        self.client.force_login(self.user)
        response = self.sign(order)
        self.assertRedirects(response, reverse("order_sign_done", args=[order.pk]))
        order.refresh_from_db()
        with order.signed_contract.open("rb") as handle:
            contract_bytes = handle.read()
        contract = pdf_pages(contract_bytes)
        self.assertEqual(len(contract), 2)
        for index, label in enumerate(("店家留存聯", "客戶留存聯")):
            with self.subTest(copy=label):
                text = contract[index]
                self.assertIn(label, text)
                self.assertIn("車 輛 訂 購 單", text)
                # 格內換行位置隨字型而定，比對時去掉空白與換行：號碼與車牌各自一格，車型格只有車型與車色。
                flat = "".join(text.split())
                self.assertIn("引擎／車身號碼ENG-778／VIN-990車牌ABC-1234", flat)
                self.assertIn("車型／車色SYMJETSL1252019年／消光黑交車方式", flat)
                self.assertNotIn("中古車SYM", flat)
                self.assertIn("電子簽署", text)
                self.assertIn("簽署人 王小明", text)
                # 康熙部首（例「⾞」）都換回一般漢字，抽出與複製的文字才搜尋得到。
                self.assertFalse([char for char in text if 0x2E80 <= ord(char) <= 0x2FDF])
        with order.privacy_consent.open("rb") as handle:
            privacy_bytes = handle.read()
        privacy = pdf_pages(privacy_bytes)
        self.assertEqual(len(privacy), 1)
        self.assertIn("個 人 資 料 使 用 同 意 書", privacy[0])
        self.assertIn("簽署人 王小明", privacy[0])
        # T-514：簽名當下就有 PDF，_esigned 直接記檔案 SHA-256 與「確認畫面：網頁版；存檔：PDF」；不再有快照與 _esign_pdf_ready。
        for event_type, content in (("contract_esigned", contract_bytes), ("privacy_esigned", privacy_bytes)):
            with self.subTest(event=event_type):
                description = order.events.get(event_type=event_type).description
                self.assertIn("確認畫面：網頁版；存檔：PDF", description)
                self.assertIn(f"檔案 SHA-256：{hashlib.sha256(content).hexdigest()}", description)
                self.assertNotIn("簽署快照 SHA-256：", description)
        self.assertEqual(order.events.filter(event_type__endswith="_esign_pdf_ready").count(), 0)
        self.assertIn("訂購單版本：新版（價款明細）", order.events.get(event_type="contract_esigned").description)

    def test_many_accessories_keep_closing_block_with_signature(self):
        order = self.make_order()
        AccessoryLine.objects.bulk_create(
            AccessoryLine(order=order, name=f"多買配件{index:02d}", amount=Decimal("500")) for index in range(40)
        )
        order = SalesOrder.objects.get(pk=order.pk)
        order.actual_balance = order.calculate_balance()
        order.save()
        self.client.force_login(self.user)
        self.sign(order, documents=("contract",))
        order.refresh_from_db()
        with order.signed_contract.open("rb") as handle:
            pages = pdf_pages(handle.read())
        self.assertEqual(len(pages) % 2, 0)
        per_copy = len(pages) // 2
        self.assertGreater(per_copy, 1)
        for copy_index, label in enumerate(("店家留存聯", "客戶留存聯")):
            copy = pages[copy_index * per_copy:(copy_index + 1) * per_copy]
            with self.subTest(copy=label):
                self.assertTrue(all(label in text for text in copy))
                # 續頁沒有頁首，靠每頁左下角的文件名稱與訂單編號認出是哪一張單。
                self.assertTrue(all(f"車輛訂購單・訂單編號：{order.number}" in text for text in copy))
                self.assertIn("多買配件39", "".join(copy))
                # 總價到尾款、確認事項與簽名在該聯最後一頁。
                for phrase in ("總價", "尾款", "確認事項", "客戶簽名", "電子簽署"):
                    self.assertIn(phrase, copy[-1])
                    self.assertTrue(all(phrase not in text for text in copy[:-1]), phrase)

    def test_conversion_failure_saves_nothing_and_asks_to_sign_again(self):
        # T-514：存檔 PDF 改由 reportlab 在交易內產生；第一份就失敗時整筆不存，請客人重簽。
        order = self.make_order()
        self.client.force_login(self.user)
        with mock.patch("sales.services.order_contract_pdf.build_order_contract_pdf", side_effect=RuntimeError("boom")):
            response = self.sign(order)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "簽名沒有存檔，請重簽", status_code=400)
        order.refresh_from_db()
        self.assertFalse(order.signed_contract)
        self.assertFalse(order.privacy_consent)
        self.assertFalse(order.events.filter(event_type__endswith="_esigned").exists())

    def test_timeout_stays_within_budget_and_signing_no_longer_waits_for_chromium(self):
        """Chromium 轉檔（只剩 2.62.x 舊單的背景轉檔在用）每份最多 15 秒、等鎖也算在內，逾時回報錯誤；
        T-514 起簽署不呼叫 Chromium，Chromium 再慢也不影響簽署。"""
        with override_settings(DMIS_HTML_PDF_TIMEOUT=30):
            self.assertEqual(html_pdf.timeout_seconds(), 15)
        self.assertLess(html_pdf.MAX_TIMEOUT * 2, 40)
        order = self.make_order()
        self.client.force_login(self.user)

        def slow_render(html, timeout_ms):
            time.sleep(1.5)
            return b""

        try:
            with override_settings(DMIS_HTML_PDF_TIMEOUT=0.3), \
                    mock.patch("sales.services.html_pdf._render", side_effect=slow_render):
                started = time.monotonic()
                with self.assertRaisesMessage(html_pdf.HtmlPdfError, "文件產生逾時"):
                    html_pdf.html_to_pdf("<p>x</p>")
                elapsed = time.monotonic() - started
                response = self.sign(order)
        finally:
            # 背景轉檔執行緒睡完才放鎖；等它結束，不影響後面的測試。
            self.assertTrue(html_pdf._lock.acquire(timeout=5))
            html_pdf._lock.release()
        self.assertLess(elapsed, 1.5)
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertTrue(order.signed_contract)
        self.assertTrue(order.privacy_consent)

    def test_only_one_conversion_at_a_time(self):
        with override_settings(DMIS_HTML_PDF_TIMEOUT=0.2):
            self.assertTrue(html_pdf._lock.acquire(timeout=1))
            try:
                with self.assertRaisesMessage(html_pdf.HtmlPdfError, "其他文件正在產生"):
                    html_pdf.html_to_pdf("<p>x</p>")
            finally:
                html_pdf._lock.release()

    # ── 原本的過渡期退路：T-514 起 DMIS_DOCUMENT_PDF_ENGINE 不再切換任何東西 ─────────────
    @override_settings(DMIS_DOCUMENT_PDF_ENGINE="reportlab")
    def test_reportlab_switch_no_longer_changes_sign_page_or_records(self):
        order = self.make_order()
        self.client.force_login(self.user)
        sign_page = self.client.get(reverse("order_sign", args=[order.pk]))
        self.assertNotContains(sign_page, "data:image/png;base64,")
        self.assertContains(sign_page, 'data-order-doc="contract"', count=1)
        self.assertEqual(self.client.get(reverse("contract_print", args=[order.pk]))["Content-Type"], "application/pdf")
        self.assertEqual(self.client.get(reverse("privacy_consent_print", args=[order.pk]))["Content-Type"], "application/pdf")
        self.sign(order)
        event = order.events.get(event_type="contract_esigned")
        self.assertIn("確認畫面：網頁版；存檔：PDF", event.description)


class ContractDetailRowsTests(TestCase):
    """舊版明細表網頁版的逐列內容與 reportlab 版相同（過渡期兩邊並存）。"""

    setUp = flow.OrderFlowTests.setUp
    make_order = flow.OrderFlowTests.make_order
    used_order = WebDocumentTests.used_order

    def test_used_car_price_row_prints_typed_model_only(self):
        """使用者 2026-12-09 選 A：舊版明細表「車價」列，中古車不印佔位廠牌「中古車／」只印車型；新車照舊。
        網頁版與 reportlab 備援一致。"""
        from sales.services.order_contract_pdf import build_order_contract_pdf

        self.client.force_login(self.user)
        for order, expected in ((self.used_order(), "SYM JET SL 125 2019 年"), (self.make_order(), "測試廠牌／通勤 125")):
            with self.subTest(expected=expected):
                rows = contract_detail_rows(order)
                self.assertEqual((rows[0].category, rows[0].item), ("車價", expected))
                # T-514：網頁版只剩簽署頁（舊版明細表），列印改成 reportlab PDF。
                web = document_texts(self.client.get(
                    reverse("order_sign", args=[order.pk]), {"contract_version": "table"}).content.decode())[0]
                reportlab = "".join(pdf_pages(build_order_contract_pdf(order, version="table")))
                for text in (web, reportlab):
                    flat = unicodedata.normalize("NFKC", "".join(text.split()))
                    self.assertIn(unicodedata.normalize("NFKC", "車價" + "".join(expected.split())), flat)
                    self.assertNotIn(unicodedata.normalize("NFKC", "中古車／"), flat)

    def test_rows_match_reportlab_table_version(self):
        from sales.services.order_contract_pdf import build_order_contract_pdf

        order = self.make_order()
        AccessoryLine.objects.create(order=order, name="後箱", amount=Decimal("1200"), labor_fee=Decimal("300"))
        SalesOrder.objects.filter(pk=order.pk).update(
            approved_discount_amount=Decimal("800"), discount_reason="最終成交抹零", plate_selection_fee=Decimal("500"))
        order = SalesOrder.objects.get(pk=order.pk)
        rows = contract_detail_rows(order)
        self.assertEqual([row.category for row in rows][:2], ["車價", "稅金"])
        reportlab = unicodedata.normalize("NFKC", "".join(pdf_pages(build_order_contract_pdf(order, version="table"))))
        for row in rows:
            with self.subTest(item=row.item):
                self.assertIn(unicodedata.normalize("NFKC", row.item), reportlab)
                self.assertIn(row.subtotal, reportlab)
        self.assertIn("後箱", [row.item for row in rows])
        self.assertIn("-800", [row.subtotal for row in rows])
