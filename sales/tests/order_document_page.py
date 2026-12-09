"""T-489：訂購單、個資同意書改成網頁版面後，測試比對用的文件文字。

原本簽署頁放 PDF 轉的預覽圖、列印回傳合併 PDF，測試從 PDF 逐頁取文字。
改版後，尚未電子簽署的列印是網頁（瀏覽器列印，訂購單每聯、個資同意書各自從新的一頁開始），
欣鈴退稅同意書維持 PDF，由列印頁工具列的按鈕另外產生。這裡把兩者還原成「逐份文件的文字」：

- `print_pages(client, response)`：回應是 PDF 就逐頁取文字（已簽署的存檔照舊）；
  是網頁就逐份文件取可見文字（一份文件對應原本 PDF 的一頁），頁面上有退稅同意書按鈕時，
  照使用者的操作送出那顆按鈕，把產生的 PDF 頁接在後面。
- 斷言的內容與數量不變，只換取文字的來源（PM 2026-12-09 同意）。
"""
import re
from io import BytesIO

from pypdf import PdfReader

_ARTICLE = re.compile(r'<article class="order-doc\b.*?</article>', re.S)
_TAX_FORM = re.compile(
    r'<form method="(get|post)" action="([^"]+)"[^>]*>(?:(?!</form>).)*name="part" value="tax_consent"', re.S)


def pdf_pages(content):
    return [page.extract_text() or "" for page in PdfReader(BytesIO(content)).pages]


def visible_text(html):
    """模板輸出的可見文字（去掉標籤、<script>／<style> 與多餘空白）。"""
    html = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def document_texts(html):
    """頁面上每份網頁文件（訂購單每聯一份、個資同意書一份）的可見文字，依頁面順序。"""
    return [visible_text(match.group(0)) for match in _ARTICLE.finditer(html)]


_LINE_BREAK = re.compile(r"<br\s*/?>|</(?:div|p|li|h\d|dt|dd|tr|section|header|footer|ul|ol|dl|table)>", re.I)


def document_lines(html):
    """網頁文件逐行的可見文字（對應原本 PDF 的 extract_text().splitlines()）：
    <br> 與區塊元素結束處斷行，行內元素（如欄位名稱與值的 <span>）留在同一行。"""
    lines = []
    for match in _ARTICLE.finditer(html):
        lines += [text for text in map(visible_text, _LINE_BREAK.split(match.group(0))) if text]
    return lines


def document_kinds(html):
    """頁面上每份網頁文件的種類，依頁面順序：store（店家聯）、customer（客戶聯）、privacy。
    列印時第二份起每份都從新的一頁開始（order-document.css：.order-doc + .order-doc { break-before: page }）。"""
    pattern = r'<article class="order-doc order-doc--(\w+)(?: order-doc--(\w+))?"'
    return [copy or kind for kind, copy in re.findall(pattern, html)]


def signed_document(client, order, document="contract"):
    """電子簽署一份文件，回傳存檔 PDF 的 bytes（PDF 只在簽署後的存檔上，未簽署的列印是網頁）。"""
    from django.urls import reverse

    from sales.models import SalesOrder
    from sales.tests.test_document_signing import signature_data_url

    order = SalesOrder.objects.get(pk=order.pk)
    response = client.post(reverse("order_sign", args=[order.pk]), {
        "documents": [document], "signer_name": "王小明", "agree": "1", "signature": signature_data_url(),
        f"fingerprint_{document}": order.document_fingerprint(document),
    })
    assert response.status_code == 302, response.status_code
    order.refresh_from_db()
    with getattr(order, f"signed_{document}").open("rb") as handle:
        return handle.read()


def is_pdf(response):
    return response["Content-Type"] == "application/pdf"


def print_pages(client, response):
    """列印回應的逐頁（逐份）文字；網頁列印頁有退稅同意書按鈕時，一併送出並接上 PDF 頁。"""
    if is_pdf(response):
        return pdf_pages(b"".join(response.streaming_content))
    assert response.status_code == 200, response.status_code
    html = response.content.decode()
    pages = document_texts(html)
    form = _TAX_FORM.search(html)
    if form:
        method, url = form.groups()
        consent = getattr(client, method)(url.replace("&amp;", "&"), {"part": ["tax_consent"]})
        assert is_pdf(consent), consent["Content-Type"]
        pages += pdf_pages(b"".join(consent.streaming_content))
    return pages


def legacy_signed_snapshot(order, document, *, signature=None, signer_name="王小明", staff_name="tester", version="ledger"):
    """建立 2.62.x（T-506）電子簽署留下的資料，回傳 SignedDocumentRender。

    T-514 起簽名當下就用 reportlab 產生 PDF，不再凍結快照；2.62.x 已簽、PDF 還沒產生的舊單仍要能看、能印、能背景轉檔，
    所以這裡照當時的簽署交易建資料：鎖訂單、凍結快照（signed_pdf.freeze_snapshot）、PDF 欄位留空、寫方式與指紋、
    記 _esigned 事件（簽署快照 SHA-256、存檔 PDF：背景產生中）。不排背景 job（同當時「已提交、job 還沒跑」）。
    signature 是畫布輸出的 data URL（3 倍畫布）；沒給時用 test_document_signing 的 1 倍簽名。"""
    from django.db import transaction
    from django.utils import timezone

    from sales.models import OrderEvent, SalesOrder, SignatureMethod
    from sales.services import signed_pdf
    from sales.services.document_signing import DOCUMENTS, decode_signature
    from sales.services.order_contract_pdf import VERSIONS
    from sales.services.order_document import render_archive_html
    from sales.services.pdf_signature import DocumentSignature
    from sales.services.print_company import validate_header
    from sales.tests.test_document_signing import signature_data_url

    field = DOCUMENTS[document]["field"]
    with transaction.atomic():
        order = (SalesOrder.objects.select_for_update(of=("self",)).select_related("source", "vehicle_model", "color")
                 .get(pk=order.pk))
        fingerprint = order.document_fingerprint(document)
        signed_at = timezone.localtime()
        image = decode_signature(signature or signature_data_url(), 3 if signature else 1)
        mark = DocumentSignature(image=image, signer_name=signer_name, signed_at=signed_at, fingerprint=fingerprint,
                                 staff_name=staff_name)
        render = signed_pdf.freeze_snapshot(
            order, document, html=render_archive_html(order, document, mark, version), fingerprint=fingerprint,
            signed_at=signed_at, version=version, title=f"{order.number} {DOCUMENTS[document]['label']}",
            author=validate_header(order.print_company_snapshot)["legal_name"],
        )
        setattr(order, field, None)
        setattr(order, f"{field}_uploaded_at", timezone.now())
        setattr(order, f"{field}_method", SignatureMethod.ELECTRONIC)
        setattr(order, f"{field}_fingerprint", fingerprint)
        order.save(update_fields=[field, f"{field}_uploaded_at", f"{field}_method", f"{field}_fingerprint", "updated_at"])
        OrderEvent.objects.create(
            order=order, event_type=f"{document}_esigned", actor_name=staff_name,
            description=(f"客戶於店內行動裝置電子簽署{DOCUMENTS[document]['label']}。簽署人：{signer_name}；"
                         f"內容指紋：{fingerprint}；簽署快照 SHA-256：{render.snapshot_sha256}"
                         + (f"；訂購單版本：{VERSIONS[version]}" if document == "contract" else "")
                         + "；版面：網頁版；存檔 PDF：背景產生中"),
        )
    return render
