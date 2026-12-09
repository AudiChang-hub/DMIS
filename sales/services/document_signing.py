"""店內行動裝置電子簽署：內容指紋、簽名驗證、簽署存檔與選擇列印。

指紋只涵蓋客戶同意的合約內容，不含收款進度與領牌結果；
簽署後再改內容不會讓已簽文件失效（使用者 2026-10-15），指紋只留作日後核對。
"""
import base64
import binascii
import hashlib
import json
from decimal import Decimal
from io import BytesIO

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from sales.services.pdf_signature import DocumentSignature

DOCUMENTS = {
    # copies：檔案依序由幾聯組成；配件多時一聯可能跨多頁，各聯頁數相同。
    "contract": {"label": "車輛訂購單", "field": "signed_contract", "copies": 2},
    "privacy": {"label": "個人資料使用同意書", "field": "privacy_consent", "copies": 1},
    # T-174：只對 SUZUKI 油車＋汰舊出現（applicable_documents）；不列入步驟完成判斷。
    "tax_consent": {"label": "欣鈴申請退稅同意書", "field": "tax_consent", "copies": 1},
}
PRINT_PARTS = {
    "contract_store": ("contract", 0, "訂購單・店家留存聯"),
    "contract_customer": ("contract", 1, "訂購單・客戶留存聯"),
    "privacy": ("privacy", 0, "個資同意書"),
}
MAX_SIGNATURE_BYTES = 1_500_000
# T-506：簽名框高 240 CSS px、寬隨畫面（桌機 1338 px 以上），畫布至少 3 倍時長邊會超過 4000；
# 改用面積上限防解壓炸彈（16M 像素＝原 4000×4000），長邊放寬到 12000。
MAX_SIGNATURE_SIDE = 12000
MAX_SIGNATURE_PIXELS = 16_000_000
MIN_INK_PIXELS = 120
MIN_INK_WIDTH = 30
# T-506：簽名畫布倍率（前端 signature_scale）；「簽名太短」的門檻依倍率換算，檢查標準和 1 倍時一樣。
MIN_SIGNATURE_SCALE = 1.0
MAX_SIGNATURE_SCALE = 4.0


def signature_scale(value):
    """前端送來的畫布倍率，限制在 1–4；沒帶或格式不對（舊版頁面）當 1 倍。"""
    try:
        scale = float(value)
    except (TypeError, ValueError):
        return MIN_SIGNATURE_SCALE
    if scale != scale:  # NaN
        return MIN_SIGNATURE_SCALE
    return min(max(scale, MIN_SIGNATURE_SCALE), MAX_SIGNATURE_SCALE)


def _plain(value):
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if value else "0"
    return "" if value is None else str(value)


def _company_name(order):
    from sales.services.print_company import ensure_order_company
    return (ensure_order_company(order).print_company_snapshot or {}).get("legal_name", "")


def contract_terms(order):
    fields = (
        "owner_name", "owner_phone", "owner_address", "transaction_type", "source_id",
        "vehicle_model_id", "color_id", "payment_type", "installment_company",
        "installment_periods", "installment_monthly", "installment_opening_fee",
        "delivery_method", "delivery_destination", "plate_choice", "watched_numbers",
        "plate_preference_note", "note", "vehicle_price", "plate_insurance_fee",
        "plate_selection_fee", "lien_registration_fee", "compulsory_insurance_period",
        "approved_discount_amount", "deposit_amount", "is_trade_in_subsidy", "subsidy_type",
        "old_owner_same_as_owner", "old_owner_name", "trade_in_plate",
    )
    terms = {name: _plain(getattr(order, name)) for name in fields}
    terms["company"] = _company_name(order)
    terms["total"] = _plain(order.calculate_balance()) if order.pk else ""
    if order.pk:
        terms["accessories"] = [
            [line.name, line.line_type, _plain(line.quantity), _plain(line.amount), _plain(line.labor_fee), line.note]
            for line in order.accessories.all()
        ]
        terms["other_fees"] = [[fee.name, _plain(fee.amount)] for fee in order.other_fees.all()]
    return terms


def privacy_terms(order):
    return {
        "owner_name": order.owner_name,
        "owner_id_number": order.owner_id_number,
        "company": _company_name(order),
    }


def tax_consent_terms(order):
    model = order.vehicle_model if order.vehicle_model_id else None
    return {
        "owner_name": order.owner_name,
        "owner_id_number": order.owner_id_number,
        "company": _company_name(order),
        "model_number": (model.model_number or model.name) if model else "",
        "order_date": _plain(order.order_date),
    }


TERMS = {"contract": contract_terms, "privacy": privacy_terms, "tax_consent": tax_consent_terms}


def applicable_documents(order):
    """這張訂單可以簽的文件；退稅同意書只給 SUZUKI 油車＋汰舊（T-158 條件）。"""
    return [key for key in DOCUMENTS if key != "tax_consent" or order.needs_tax_consent]


def current_fingerprint(order, document):
    terms = TERMS[document](order)
    payload = json.dumps(terms, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def document_state(order, document):
    field = DOCUMENTS[document]["field"]
    if getattr(order, f"{field}_is_electronic"):
        return "electronic"
    if getattr(order, {"contract": "has_signed_contract", "privacy": "has_privacy_consent",
                       "tax_consent": "has_tax_consent"}[document]):
        return "paper"
    return "missing"


def decode_signature(data_url, scale=1):
    """只接受畫布輸出的 PNG；重新編碼並裁切空白，避免保存原始上傳內容。

    scale 是畫布倍率（T-506 起至少 3 倍）：墨跡像素數隨倍率平方、寬度隨倍率放大，門檻照比例換算。"""
    scale = signature_scale(scale)
    prefix = "data:image/png;base64,"
    if not data_url or not data_url.startswith(prefix):
        raise ValidationError("請在簽名框內簽名。")
    encoded = data_url[len(prefix):]
    if len(encoded) > MAX_SIGNATURE_BYTES * 4 // 3 + 4:
        raise ValidationError("簽名資料過大，請清除後重新簽名。")
    try:
        raw = base64.b64decode(encoded, validate=True)
        image = Image.open(BytesIO(raw))
        if (image.format != "PNG" or max(image.size) > MAX_SIGNATURE_SIDE
                or image.width * image.height > MAX_SIGNATURE_PIXELS):
            raise ValidationError("簽名格式不正確，請清除後重新簽名。")
        image = image.convert("RGBA")
    except (binascii.Error, UnidentifiedImageError, OSError) as exc:
        raise ValidationError("簽名格式不正確，請清除後重新簽名。") from exc
    alpha = image.getchannel("A").point(lambda value: 255 if value > 40 else 0)
    box = alpha.getbbox()
    ink = alpha.histogram()[255] if box else 0
    if not box or ink < MIN_INK_PIXELS * scale * scale or box[2] - box[0] < MIN_INK_WIDTH * scale:
        raise ValidationError("簽名太短或空白，請完整簽名。")
    pad = 8
    box = (
        max(box[0] - pad, 0), max(box[1] - pad, 0),
        min(box[2] + pad, image.width), min(box[3] + pad, image.height),
    )
    # 夜間主題的筆跡是淺色；蓋到白色文件前一律改成黑色，只保留筆跡透明度。
    ink_only = Image.new("RGBA", image.size, (0, 0, 0, 0))
    ink_only.putalpha(image.getchannel("A"))
    output = BytesIO()
    ink_only.crop(box).save(output, format="PNG", optimize=True)
    return output.getvalue()


def build_document_pdf(order, document, signature=None, version=None):
    """version 只對訂購單有效：新版（價款明細，預設）或舊版（明細表），見 order_contract_pdf.contract_version。

    T-489：訂購單與個資同意書預設用網頁版面轉 PDF（headless Chromium，`order_document.build_web_pdf`）；
    過渡期設定 DMIS_DOCUMENT_PDF_ENGINE=reportlab 可切回原本的 reportlab 版。退稅同意書維持 reportlab。"""
    from sales.services.order_document import build_web_pdf, uses_web_layout

    if uses_web_layout(document):
        return build_web_pdf(order, document, signature=signature, version=version)
    from sales.services.order_contract_pdf import build_order_contract_pdf
    from sales.services.privacy_consent_pdf import build_privacy_consent_pdf
    from sales.services.tax_consent_pdf import build_tax_consent_pdf
    if document == "tax_consent":
        # 電子簽署版的銀行／郵局帳號留白：簽署頁預覽不顯示完整帳號（GET 不留查看紀錄），
        # 客人簽的內容要和看到的一樣；帳號以附上的存摺影本為準。
        return build_tax_consent_pdf(order, signature=signature)
    if document == "contract":
        return build_order_contract_pdf(order, signature=signature, version=version)
    return build_privacy_consent_pdf(order, signature=signature)


def render_preview_pngs(pdf_bytes, page_indexes, scale=1.6):
    import pypdfium2 as pdfium

    images = []
    document = pdfium.PdfDocument(pdf_bytes)
    try:
        for page_index in page_indexes:
            page = document[page_index]
            images.append(page.render(scale=scale).to_pil())
            page.close()
    finally:
        document.close()
    pngs = []
    for image in images:
        output = BytesIO()
        image.convert("RGB").save(output, format="PNG", optimize=True)
        pngs.append(output.getvalue())
    return pngs


# 簽署頁預覽專用：A4 約 1786 px 寬，平板 820 CSS px × 2x 螢幕也清楚（T-474）。
SIGN_PREVIEW_SCALE = 3.0


def render_first_copy_previews(pdf_bytes, document):
    """簽署前預覽第一聯的每一頁；配件多時一聯會跨頁，客人要看得到全部內容。"""
    from pypdf import PdfReader

    per_copy = max(1, len(PdfReader(BytesIO(pdf_bytes)).pages) // DOCUMENTS[document]["copies"])
    return render_preview_pngs(pdf_bytes, range(per_copy), scale=SIGN_PREVIEW_SCALE)


def sign_documents(order, *, documents, signature_png, signer_name, staff_name, actor, client_ip, user_agent,
                   version=None):
    """簽署並存檔；回傳 (訂單, 被取代的舊檔名) 供交易後清理。

    T-506：網頁版面的訂購單與個資同意書在交易內只凍結 HTML 快照，交易提交後才排進背景轉 PDF
    （signed_pdf.schedule；沒有 Redis 時同一個請求內接著轉）。DMIS_SIGNED_PDF_BACKGROUND=0 時照 T-489 在交易內轉檔。"""
    from sales.services import signed_pdf

    with transaction.atomic():
        order, replaced, render_ids = _sign_documents_locked(
            order, documents=documents, signature_png=signature_png, signer_name=signer_name,
            staff_name=staff_name, actor=actor, client_ip=client_ip, user_agent=user_agent, version=version,
        )
    signed_pdf.schedule(render_ids)
    return order, replaced


def _sign_documents_locked(order, *, documents, signature_png, signer_name, staff_name, actor, client_ip, user_agent,
                           version=None):
    """在交易內：產生含簽名的 PDF（或 T-506 的簽署快照）存回原附件欄位。

    version 是這次簽的訂購單版本（T-467，使用者選 B：不存在訂單上），寫進訂購單的簽署事件紀錄。"""
    from sales.models import OrderEvent, SalesOrder, SignatureMethod
    from sales.services import signed_pdf
    from sales.services.order_contract_pdf import VERSIONS, contract_version
    from sales.services.order_document import LAYOUT_LABEL, render_archive_html, uses_web_layout
    from sales.services.print_company import validate_header

    version = contract_version(version)

    order = (
        SalesOrder.objects.select_for_update(of=("self",))
        .select_related("source", "vehicle_model", "color")
        .prefetch_related("accessories", "other_fees")
        .get(pk=order.pk)
    )
    signed_at = timezone.localtime()
    replaced = {}
    render_ids = []
    update_fields = {"updated_at"}
    # T-489：先把每份 PDF 都產生好再寫檔；轉檔失敗（例如 Chromium 逾時）時一個檔都不留、交易整筆回復。
    # T-506：背景模式不在這裡轉檔，只凍結快照（render_archive_html 與存檔 PDF 用的是同一份 HTML）。
    built = []
    for document in documents:
        fingerprint = order.document_fingerprint(document)
        signature = DocumentSignature(
            image=signature_png,
            signer_name=signer_name,
            signed_at=signed_at,
            fingerprint=fingerprint,
            staff_name=staff_name,
        )
        if signed_pdf.uses_background(document):
            render = signed_pdf.freeze_snapshot(
                order, document, html=render_archive_html(order, document, signature, version),
                fingerprint=fingerprint, signed_at=signed_at, version=version,
                title=f"{order.number} {DOCUMENTS[document]['label']}",
                author=validate_header(order.print_company_snapshot)["legal_name"],
            )
            render_ids.append(render.pk)
            built.append((document, fingerprint, None, render))
        else:
            built.append((document, fingerprint, build_document_pdf(order, document, signature, version=version), None))
    for document, fingerprint, pdf, render in built:
        field = DOCUMENTS[document]["field"]
        replaced[field] = getattr(order, field).name or ""
        if pdf is not None:
            getattr(order, field).save(
                f"{order.number}-{document}-esign-{signed_at:%Y%m%d%H%M%S}.pdf",
                ContentFile(pdf),
                save=False,
            )
            file_note = f"檔案 SHA-256：{hashlib.sha256(pdf).hexdigest()}"
        else:
            # 存檔 PDF 在背景產生：先清空欄位（舊檔交易後清理），產生好時才寫回。
            setattr(order, field, None)
            file_note = f"簽署快照 SHA-256：{render.snapshot_sha256}"
        setattr(order, f"{field}_uploaded_at", timezone.now())
        setattr(order, f"{field}_method", SignatureMethod.ELECTRONIC)
        setattr(order, f"{field}_fingerprint", fingerprint)
        update_fields |= {field, f"{field}_uploaded_at", f"{field}_method", f"{field}_fingerprint"}
        OrderEvent.objects.create(
            order=order,
            event_type=f"{document}_esigned",
            description=(
                f"客戶於店內行動裝置電子簽署{DOCUMENTS[document]['label']}。簽署人：{signer_name}；"
                f"經手：{staff_name}；IP：{client_ip or '未知'}；裝置：{(user_agent or '未知')[:160]}；"
                f"內容指紋：{fingerprint}；{file_note}"
                + (f"；訂購單版本：{VERSIONS[version]}" if document == "contract" else "")
                + (f"；版面：{LAYOUT_LABEL}" if uses_web_layout(document) else "")
                + ("；存檔 PDF：背景產生中" if pdf is None else "")
            ),
            actor_name=actor,
        )
    order.save(update_fields=sorted(update_fields))
    return order, replaced, render_ids


def record_paper_upload(order, document):
    """紙本上傳視為簽署當下內容並記錄指紋；之後改內容不要求重簽（使用者 2026-10-15）。"""
    from sales.models import SignatureMethod

    field = DOCUMENTS[document]["field"]
    setattr(order, f"{field}_method", SignatureMethod.PAPER)
    setattr(order, f"{field}_fingerprint", order.document_fingerprint(document))


def build_selected_pdf(order, parts, version=None):
    """依選擇的聯別合併列印；有效電子簽署用已簽檔，否則印空白供紙本簽名（訂購單依 version 選新版或舊版）。"""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.add_metadata({"/Author": _company_name(order), "/Title": f"{order.number} 簽署文件"})
    readers = {}
    for part in parts:
        document, copy_index, _ = PRINT_PARTS[part]
        if document not in readers:
            field = DOCUMENTS[document]["field"]
            if getattr(order, f"{field}_is_electronic"):
                with getattr(order, field).open("rb") as handle:
                    content = handle.read()
            else:
                content = build_document_pdf(order, document, version=version)
            readers[document] = PdfReader(BytesIO(content))
        pages = readers[document].pages
        per_copy = max(1, len(pages) // DOCUMENTS[document]["copies"])
        for page in pages[copy_index * per_copy:(copy_index + 1) * per_copy]:
            writer.add_page(page)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()
