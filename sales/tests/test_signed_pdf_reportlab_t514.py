"""T-514（使用者 2026-12-09 選 A）：網頁確認、簽名當下用 reportlab 產生存檔 PDF、列印一律印 PDF。

- 簽署：交易內當場產生 PDF 寫回原附件欄位，不凍結快照、不排背景、不呼叫 Chromium；事件記檔案 SHA-256、
  「確認畫面：網頁版；存檔：PDF」與確認畫面資料摘要；產生失敗整筆不存。
- 簽名照原始像素嵌入，有效解析度不低於 376 dpi（小簽名不再放大糊掉）。
- 尾款正數加註「（應收）」、負數「（多收，應退）」、0 不加註；網頁與 PDF 同一份資料。
- 列印：未簽、已簽、混合、含退稅同意書都回 PDF；2.62.x 只有快照的舊單照舊走快照列印頁，檔案總覽、NAS 與刪除也補上。
- DMIS_DOCUMENT_PDF_ENGINE 不再讓簽署頁變回 PDF 轉圖。
"""
import base64
import hashlib
import os
import re
from datetime import date
from decimal import Decimal
from io import BytesIO
from unittest import mock

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image, ImageDraw
from pypdf import PdfReader

from sales.models import AccessoryLine, OrderEvent, SalesOrder, SignatureMethod, SignedDocumentRender
from sales.services import document_pdf_fonts, signed_pdf
from sales.services.contract_ledger import contract_ledger
from sales.services.order_document import contract_context, display_digest, render_archive_html
from sales.services.pdf_signature import MIN_SIGNATURE_DPI, DocumentSignature
from sales.tests import test_document_signing as signing
from sales.tests import test_installment_receivable as receivable
from sales.tests import test_order_flow as flow
from sales.tests.order_document_page import document_texts, pdf_pages, visible_text


def signature_url(width, height, stroke):
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.line([(width * .05, height * .8), (width * .3, height * .15), (width * .6, height * .85), (width * .95, height * .2)],
              fill=(20, 20, 20, 255), width=stroke)
    output = BytesIO()
    image.save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def pdf_bytes(field_file):
    with field_file.open("rb") as handle:
        return handle.read()


def image_dpis(content):
    """PDF 裡每張圖的有效解析度（橫向，像素 ÷ 印出的英吋）。"""
    document = pdfium.PdfDocument(content)
    try:
        dpis = []
        for page in document:
            for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]):
                left, _bottom, right, _top = obj.get_bounds()
                width_px, _height_px = obj.get_px_size()
                dpis.append(width_px / ((right - left) / 72))
        return dpis
    finally:
        document.close()


def text_of(content):
    return "\n".join(pdf_pages(content))


class Base(TestCase):
    setUp_flow = flow.OrderFlowTests.setUp
    make_order = flow.OrderFlowTests.make_order
    sign = signing.DocumentSigningTests.sign
    fdd722 = receivable.InstallmentReceivableTests.fdd722

    def setUp(self):
        self.setUp_flow()
        self.client.force_login(self.user)

    def page(self, order, version=None):
        params = {"contract_version": version} if version else {}
        return self.client.get(reverse("order_sign", args=[order.pk]), params)

    def page_fields(self, order):
        html = self.page(order).content.decode()
        return dict(re.findall(r'name="((?:fingerprint|digest)_\w+)" value="([^"]+)"', html))

    def sign_page(self, order, documents=("contract", "privacy"), **overrides):
        """照簽署頁送出：帶頁面上的內容指紋與確認畫面資料摘要。"""
        data = self.page_fields(order)
        data.update(overrides)
        return self.sign(order, documents=documents, **data)


class SigningGeneratesPdfTests(Base):
    def test_signing_writes_reportlab_pdf_right_away_without_snapshot_or_chromium(self):
        order = self.make_order()
        with mock.patch("sales.services.html_pdf.html_to_pdf", side_effect=AssertionError("不應呼叫 Chromium")), \
                mock.patch("sales.services.signed_pdf.schedule", side_effect=AssertionError("不應排背景")):
            response = self.sign_page(order)
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertFalse(SignedDocumentRender.objects.filter(order=order).exists())
        for document, field in (("contract", "signed_contract"), ("privacy", "privacy_consent")):
            with self.subTest(document=document):
                content = pdf_bytes(getattr(order, field))
                self.assertTrue(content.startswith(b"%PDF"))
                self.assertEqual(getattr(order, f"{field}_method"), SignatureMethod.ELECTRONIC)
                self.assertEqual(signed_pdf.print_source(order, document), signed_pdf.PDF)
                event = OrderEvent.objects.get(order=order, event_type=f"{document}_esigned")
                self.assertIn(f"檔案 SHA-256：{hashlib.sha256(content).hexdigest()}", event.description)
                self.assertIn("確認畫面：網頁版；存檔：PDF", event.description)
                self.assertIn(f"確認畫面資料摘要：{display_digest(order, document)}", event.description)
                self.assertNotIn("未比對", event.description)
                self.assertNotIn("背景產生中", event.description)
                self.assertNotIn("快照", event.description)
                self.assertIn("電子簽署", text_of(content))
        self.assertFalse(OrderEvent.objects.filter(order=order, event_type__endswith="_esign_pdf_ready").exists())
        contract_pages = pdf_pages(pdf_bytes(order.signed_contract))
        self.assertEqual(len(contract_pages), 2)
        self.assertIn("店家留存聯　頁次：1 / 2", contract_pages[0])
        self.assertIn("客戶留存聯　頁次：2 / 2", contract_pages[1])
        self.assertIn(f"車輛訂購單・訂單編號：{order.number}", contract_pages[0])

    def test_pdf_failure_rolls_back_everything_and_asks_to_sign_again(self):
        order = self.make_order()
        with mock.patch("sales.services.privacy_consent_pdf.build_privacy_consent_pdf", side_effect=RuntimeError("字型")):
            response = self.sign_page(order)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "簽名沒有存檔，請重簽", status_code=400)
        order.refresh_from_db()
        self.assertFalse(order.signed_contract)
        self.assertFalse(order.privacy_consent)
        self.assertEqual(order.signed_contract_method, "")
        self.assertFalse(OrderEvent.objects.filter(order=order, event_type__endswith="_esigned").exists())

    def test_display_digest_mismatch_asks_to_confirm_again(self):
        order = self.make_order()
        fields = self.page_fields(order)
        self.assertIn("digest_contract", fields)
        self.assertIn("digest_privacy", fields)
        # 內容指紋沒涵蓋的欄位（訂金日）在客人看完之後被改：指紋相同，摘要不同。
        SalesOrder.objects.filter(pk=order.pk).update(deposit_amount=Decimal("1000"), deposit_date=date(2026, 12, 2))
        order = SalesOrder.objects.get(pk=order.pk)
        fields["fingerprint_contract"] = order.document_fingerprint("contract")
        response = self.sign(order, **fields)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "內容剛被修改", status_code=400)
        order.refresh_from_db()
        self.assertFalse(order.signed_contract)

    def test_engine_setting_no_longer_turns_sign_page_into_pdf_images(self):
        order = self.make_order()
        with override_settings(DMIS_DOCUMENT_PDF_ENGINE="reportlab"):
            response = self.page(order)
        self.assertContains(response, 'data-order-doc="contract"', count=1)
        self.assertContains(response, 'data-order-doc="privacy"', count=1)
        self.assertNotContains(response, "signing-document__preview")


class SignatureResolutionTests(Base):
    def test_signature_embedded_at_or_above_376_dpi(self):
        order = self.make_order()
        # 平板一般簽名（760×240 CSS px、3 倍畫布）與很小的簽名。
        for label, url, scale in (("一般", signature_url(2280, 720, 9), "3"), ("很小", signature_url(150, 60, 3), "1")):
            with self.subTest(label):
                response = self.sign_page(order, signature=url, signature_scale=scale)
                self.assertEqual(response.status_code, 302, response.content[:300])
                order.refresh_from_db()
                for field in ("signed_contract", "privacy_consent"):
                    dpis = image_dpis(pdf_bytes(getattr(order, field)))
                    self.assertTrue(dpis, field)
                    self.assertGreaterEqual(min(dpis), MIN_SIGNATURE_DPI - 0.5, (field, dpis))

    def test_embedded_pixels_equal_decoded_signature(self):
        from sales.services.document_signing import decode_signature
        from sales.services.order_contract_pdf import build_order_contract_pdf

        order = self.make_order()
        png = decode_signature(signature_url(2280, 720, 9), 3)
        signature = DocumentSignature(image=png, signer_name="王小明", signed_at=timezone.localtime(),
                                      fingerprint="0" * 64, staff_name="經手")
        document = pdfium.PdfDocument(build_order_contract_pdf(order, signature=signature))
        try:
            images = list(document[0].get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]))
            self.assertEqual(len(images), 1)
            self.assertEqual(tuple(images[0].get_px_size()), Image.open(BytesIO(png)).size)
        finally:
            document.close()


class BalanceNoteTests(Base):
    def test_balance_hint_receivable_refund_or_none(self):
        # 分期單客人應付 10,300（test_installment_receivable.fdd722）：訂金 7,000 尾款 3,300、10,300 尾款 0、12,000 應退 1,700。
        for label, deposit, expected, absent in (
            ("正數", "7000", "應收", "應退"),
            ("負數", "12000", "多收，應退", "應收"),
            ("零", "10300", "", "應"),
        ):
            with self.subTest(label):
                order = self.fdd722(deposit_amount=Decimal(deposit))
                due = contract_ledger(order)[-1]
                self.assertEqual(due.kind, "due")
                self.assertEqual(due.hint, expected)
                pdf_text = text_of(self.client.get(reverse("contract_print", args=[order.pk])).getvalue())
                web_text = document_texts(self.page(order).content.decode())[0]
                due_pdf = pdf_text[pdf_text.index("尾款"):pdf_text.index("確認事項")]
                due_web = web_text[web_text.index("尾款", web_text.index("價款明細")):web_text.index("確認事項")]
                if expected:
                    self.assertIn(f"（{expected}）", due_pdf)
                    self.assertIn(f"（{expected}）", due_web)
                else:
                    self.assertNotIn("（", due_pdf)
                    self.assertNotIn("（", due_web)
                self.assertNotIn(absent, due_pdf)


class PrintAlwaysPdfTests(Base):
    def print_parts(self, order, parts, method="post"):
        return getattr(self.client, method)(reverse("order_documents_print", args=[order.pk]), {"part": parts})

    def test_unsigned_prints_reportlab_blank_pdf(self):
        order = self.make_order()
        with mock.patch("sales.services.html_pdf.html_to_pdf", side_effect=AssertionError("不應呼叫 Chromium")):
            response = self.print_parts(order, ["contract_store", "contract_customer", "privacy"])
            contract = self.client.get(reverse("contract_print", args=[order.pk]))
            privacy = self.client.get(reverse("privacy_consent_print", args=[order.pk]))
        for item in (response, contract, privacy):
            self.assertEqual(item["Content-Type"], "application/pdf")
        pages = pdf_pages(b"".join(response.streaming_content))
        self.assertEqual(len(pages), 3)
        self.assertIn("店家留存聯", pages[0])
        self.assertIn("客戶留存聯", pages[1])
        self.assertIn("個 人 資 料 使 用 同 意 書", pages[2])
        self.assertNotIn("電子簽署", "".join(pages))
        self.assertEqual(len(pdf_pages(b"".join(contract.streaming_content))), 2)

    def test_signed_and_mixed_print_one_pdf(self):
        order = self.make_order()
        self.sign_page(order, documents=("contract",))
        order.refresh_from_db()
        response = self.print_parts(order, ["contract_customer", "privacy"])
        self.assertEqual(response["Content-Type"], "application/pdf")
        pages = pdf_pages(b"".join(response.streaming_content))
        self.assertEqual(len(pages), 2)
        self.assertIn("客戶留存聯", pages[0])
        self.assertIn("電子簽署", pages[0])
        self.assertNotIn("電子簽署", pages[1])

    def test_tax_consent_is_appended_to_the_same_pdf(self):
        self.model.brand = "SUZUKI"
        self.model.save()
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(is_trade_in_subsidy=True)
        response = self.print_parts(order, ["contract_customer", "tax_consent"])
        self.assertEqual(response["Content-Type"], "application/pdf")
        pages = pdf_pages(b"".join(response.streaming_content))
        self.assertEqual(len(pages), 2)
        self.assertIn("退稅", pages[1])


class LegacySnapshotTests(Base):
    """2.62.x 只有簽署快照、存檔 PDF 沒產生的舊單：照舊能看、能印，總覽／打包、NAS、刪除補上。"""

    def legacy(self, order, document="contract"):
        order = SalesOrder.objects.get(pk=order.pk)
        field = {"contract": "signed_contract", "privacy": "privacy_consent"}[document]
        fingerprint = order.document_fingerprint(document)
        signed_at = timezone.localtime()
        signature = DocumentSignature(image=signing.decode_signature(signing.signature_data_url()), signer_name="王小明",
                                      signed_at=signed_at, fingerprint=fingerprint, staff_name="經手")
        render = signed_pdf.freeze_snapshot(
            order, document, html=render_archive_html(order, document, signature), fingerprint=fingerprint,
            signed_at=signed_at, version="ledger", title=f"{order.number} 文件", author="合成公司")
        SalesOrder.objects.filter(pk=order.pk).update(**{
            f"{field}_method": SignatureMethod.ELECTRONIC, f"{field}_fingerprint": fingerprint,
            f"{field}_uploaded_at": timezone.now()})
        return SalesOrder.objects.get(pk=order.pk), render

    def test_snapshot_only_order_still_prints_and_opens(self):
        order, render = self.legacy(self.make_order())
        self.assertEqual(signed_pdf.print_source(order, "contract"), signed_pdf.SNAPSHOT)
        response = self.client.post(reverse("order_documents_print", args=[order.pk]), {"part": ["contract_customer"]})
        self.assertTrue(response["Content-Type"].startswith("text/html"))
        self.assertContains(response, reverse("order_signed_snapshot", args=[order.pk, render.pk]))
        snapshot = self.client.get(reverse("order_signed_snapshot", args=[order.pk, render.pk]))
        self.assertEqual(snapshot.status_code, 200)
        self.assertIn("王小明", visible_text(snapshot.content.decode()))

    def test_old_chromium_pdf_order_still_prints_its_pdf(self):
        order = self.make_order()
        order.signed_contract.save("old-chromium.pdf", ContentFile(signing_pdf("舊單存檔")), save=False)
        order.signed_contract_method = SignatureMethod.ELECTRONIC
        order.signed_contract_fingerprint = order.document_fingerprint("contract")
        order.save()
        response = self.client.post(reverse("order_documents_print", args=[order.pk]), {"part": ["contract_store"]})
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("舊單存檔", "".join(pdf_pages(b"".join(response.streaming_content))))

    def test_snapshot_listed_in_file_overview_zip_and_nas(self):
        from sales.services.order_archive import order_files
        from sales.services.order_attachments import collect_order_file_groups, zip_entries

        order, render = self.legacy(self.make_order())
        request = self.client.get(reverse("order_detail", args=[order.pk])).wsgi_request
        groups = {group["title"]: group["files"] for group in collect_order_file_groups(order, request)}
        files = groups["簽署文件"]
        self.assertEqual([item.label for item in files], ["訂購合約（電子簽署）"])
        self.assertEqual(files[0].url, reverse("order_signed_snapshot", args=[order.pk, render.pk]))
        self.assertTrue(files[0].delete_url)
        entries = [(folder, name) for folder, name, _file in zip_entries(order, request)]
        self.assertIn(("簽署文件", "訂購合約（電子簽署）.html"), entries)
        self.assertIn("車輛訂購單.html", [name for name, _file in order_files(order)])

    def test_snapshot_only_signature_can_be_deleted_and_snapshot_kept(self):
        order, render = self.legacy(self.make_order())
        response = self.client.post(reverse("order_file_delete", args=[order.pk, "signed_contract"]))
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.signed_contract_method, "")
        self.assertEqual(order.signed_contract_fingerprint, "")
        self.assertFalse(order.has_signed_contract)
        event = OrderEvent.objects.get(order=order, event_type="signed_contract_deleted")
        self.assertIn(render.snapshot_sha256, event.description)
        render.refresh_from_db()
        self.assertTrue(render.snapshot.storage.exists(render.snapshot.name))
        self.assertIsNone(signed_pdf.current_render(order, "contract"))


def signing_pdf(text):
    from reportlab.pdfgen import canvas

    output = BytesIO()
    c = canvas.Canvas(output)
    c.setTitle(text)
    c.setFont(document_pdf_fonts.SANS, 12)
    c.drawString(72, 700, text)
    c.save()
    return output.getvalue()


class ContentParityTests(Base):
    """網頁與 PDF 讀同一份資料：每個欄位值、每列價款金額都出現在 PDF 裡。"""

    def test_pdf_has_every_field_and_ledger_amount(self):
        order = self.fdd722(note="合成備註")
        AccessoryLine.objects.create(order=order, name="合成手機架", amount=Decimal("0"), line_type="gift")
        order = SalesOrder.objects.get(pk=order.pk)
        context = contract_context(order)
        text = text_of(self.client.get(reverse("contract_print", args=[order.pk])).getvalue())
        compact = re.sub(r"\s+", "", text)
        minus = document_pdf_fonts.minus_sign()
        for item in context["info_fields"] + context["subsidy_fields"]:
            for line in item.lines:
                self.assertIn(re.sub(r"\s+", "", line), compact, item.label)
        for entry in context["ledger_head"] + context["ledger_tail"]:
            self.assertIn(re.sub(r"\s+", "", entry.row.label), compact)
            self.assertIn(entry.amount_text.replace("−", minus), compact, entry.row.label)
        for term in context["terms"]:
            self.assertIn(re.sub(r"\s+", "", term), compact)


def embedded_font_names(content):
    names = set()
    for page in PdfReader(BytesIO(content)).pages:
        for font in page["/Resources"]["/Font"].values():
            names.add(str(font.get_object()["/BaseFont"]).lstrip("/").split("+")[-1])
    return names


class DocumentFontTests(Base):
    def require_document_fonts(self):
        if not all(document_pdf_fonts.DOC_FONT_SOURCES.values()):
            if os.environ.get("DMIS_REQUIRE_DOC_FONTS") == "1":
                self.fail("DMIS_REQUIRE_DOC_FONTS=1，但 reportlab 找不到文件字型（DMISDocSans／DMISDocKai TTF）")
            self.skipTest("這台沒有文件字型 TTF；CI 以 DMIS_REQUIRE_DOC_FONTS=1 必跑")

    def test_pdfs_embed_only_document_fonts_when_required(self):
        self.require_document_fonts()
        order = self.make_order()
        self.sign_page(order)
        order.refresh_from_db()
        for field, expected in (("signed_contract", {"DMISDocSans-Regular", "DMISDocSans-Bold"}),
                                ("privacy_consent", {"DMISDocKai-Regular", "DMISDocSans-Regular"})):
            names = embedded_font_names(pdf_bytes(getattr(order, field)))
            self.assertTrue(names <= expected, (field, names))  # 連 reportlab 預設的 Helvetica 都沒有
            self.assertTrue(names & expected, (field, names))
        self.assertEqual(document_pdf_fonts.minus_sign(), "−")

    def test_rare_characters_fall_back_to_system_font(self):
        # 「硘」不在文件字型裡：逐字退回系統字型，印得出來、抽得出來，不是方塊（同網頁字型清單的缺字退回）。
        self.require_document_fonts()
        if not document_pdf_fonts.FALLBACK_NAMES:
            self.skipTest("這台沒有可退回的系統字型")
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(owner_name="林曌堃", owner_address="測試市示範區硘磘里鯤鯓路 7 號")
        response = self.sign_page(SalesOrder.objects.get(pk=order.pk), signer_name="林曌堃")
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        contract = pdf_bytes(order.signed_contract)
        self.assertTrue(embedded_font_names(contract) - {"DMISDocSans-Regular", "DMISDocSans-Bold"}, "缺字應退回其他字型")
        flat = "".join(text_of(contract).split())
        self.assertIn("林曌堃", flat)
        self.assertIn("硘磘里鯤鯓路7號", flat)
