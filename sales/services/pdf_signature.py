"""電子簽名蓋印：訂購單與個資同意書共用的圖像與頁尾註記。"""
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO

from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader

MUTED = HexColor("#777777")
# T-514：簽名照原始像素嵌入（不重新取樣）。小簽名只放大到這個解析度為止，不再放大填滿簽名框，避免印出來變糊。
MIN_SIGNATURE_DPI = 376


@dataclass(frozen=True)
class DocumentSignature:
    image: bytes
    signer_name: str
    signed_at: datetime
    fingerprint: str
    staff_name: str = ""


def draw_signature_image(c, signature, x, baseline, max_width, max_height):
    reader = ImageReader(BytesIO(signature.image))
    width, height = reader.getSize()
    # scale 是每個像素占幾 pt；72 / scale 就是印出來的 dpi。
    scale = min(max_width / width, max_height / height, 72 / MIN_SIGNATURE_DPI)
    c.drawImage(
        reader, x, baseline, width=width * scale, height=height * scale, mask="auto"
    )


def draw_signature_note(c, signature, font, x, y):
    from sales.services.document_pdf_fonts import draw_string

    c.saveState()
    c.setFillColor(MUTED)
    # 簽署人姓名可能有文件字型缺的罕用字，逐字退回系統字型（T-514）。
    draw_string(
        c, x, y,
        f"電子簽署 {signature.signed_at:%Y-%m-%d %H:%M}・簽署人 {signature.signer_name}"
        f"・內容指紋 {signature.fingerprint[:12].upper()}",
        font, 6.5,
    )
    c.restoreState()
