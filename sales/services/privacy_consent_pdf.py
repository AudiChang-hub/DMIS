"""個人資料使用同意書 PDF（reportlab）。

T-514：簽署頁給客人看網頁版（order_document），按下簽名時用這裡產生存檔 PDF；未簽的列印也印這份空白 PDF。
條文、車牌、日期、公司讀 `order_document.privacy_context`（和網頁同一份）；字型用文件楷體（DMIS Doc Kai），
標題下加分隔線、段距同網頁收緊，結尾（敬啟、簽名、日期）固定靠頁底。
"""
from io import BytesIO

from reportlab.lib.colors import HexColor, black
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph
from sales.services.document_pdf_fonts import KAI, SANS, markup
from sales.services.pdf_signature import draw_signature_image, draw_signature_note

PAGE_W, PAGE_H = A4
MARGIN_X = 20 * mm
CONTENT_W = PAGE_W - 2 * MARGIN_X
MUTED = HexColor("#777777")
LINE = HexColor("#CBD5CF")

body_style = ParagraphStyle(
    "privacy-body",
    fontName=KAI,
    fontSize=10.5,
    leading=18,
    alignment=TA_JUSTIFY,
    textColor=black,
)
greeting_style = ParagraphStyle(
    "privacy-greeting",
    parent=body_style,
    fontName=KAI,
    fontSize=11.5,
    leading=19,
    alignment=0,
)


def _draw_paragraph(c, text, style, y, spacing=4 * mm):
    paragraph = Paragraph(text, style)
    width, height = paragraph.wrap(CONTENT_W, PAGE_H)
    paragraph.drawOn(c, MARGIN_X, y - height)
    return y - height - spacing


def _draw_title(c, y):
    """標題置中；楷體沒有粗體，照網頁由描邊加粗（瀏覽器合成粗體也是這樣），下方加一條分隔線。"""
    text = "個 人 資 料 使 用 同 意 書"
    size = 20
    c.saveState()
    c.setFillColor(black)
    c.setStrokeColor(black)
    c.setLineWidth(.45)
    title = c.beginText()
    title.setFont(KAI, size)
    title.setTextRenderMode(2)  # 填色＋描邊
    title.setTextOrigin((PAGE_W - c.stringWidth(text, KAI, size)) / 2, y - size)
    title.textOut(text)
    c.drawText(title)
    c.restoreState()
    line_y = y - size - 4 * mm
    c.setStrokeColor(LINE)
    c.setLineWidth(.6)
    c.line(MARGIN_X, line_y, PAGE_W - MARGIN_X, line_y)
    return line_y


def build_privacy_consent_pdf(order, signature=None):
    from sales.services.order_document import privacy_context

    context = privacy_context(order)
    output = BytesIO()
    # 起始字型設成文件字型：reportlab 預設每頁帶 Helvetica，PDF 才會只含文件字型（CI 的 DMIS_REQUIRE_DOC_FONTS 檢查）。
    c = canvas.Canvas(output, pagesize=A4, initialFontName=SANS)
    c.setTitle(f"{order.number} 個人資料使用同意書")
    company = context["company"]
    c.setAuthor(company["legal_name"])

    y = _draw_title(c, PAGE_H - 20 * mm) - 8 * mm

    y = _draw_paragraph(
        c,
        f"親愛的車主 {markup(order.owner_name, KAI)} 您好：",
        greeting_style,
        y,
        4 * mm,
    )
    plate_number = (
        markup(context["plate_number"], KAI)
        if context["plate_number"]
        else "________________"
    )
    y = _draw_paragraph(
        c,
        "因應個人資料保護法之實施，為維護您的權益、及台鈴工業股份有限公司"
        "提供貴車主服務之必需，就車主所提供車號："
        f"<u>{plate_number}</u> 所屬車主或使用人之個人資料，車主瞭解並同意如下：",
        body_style,
        y,
        4 * mm,
    )

    for clause in context["clauses"]:
        y = _draw_paragraph(c, markup(clause, KAI), body_style, y, 2.5 * mm)

    # 結尾（敬啟、公司、簽名、日期）固定靠頁底，同網頁版；條文很長時才往下接在條文後面。
    y = min(y - 7 * mm, 92 * mm)
    c.setFillColor(black)
    c.setFont(KAI, 11)
    c.drawString(MARGIN_X, y, "台鈴工業股份有限公司")
    c.drawString(MARGIN_X + 80 * mm, y, "敬啟")
    y -= 8 * mm
    _draw_paragraph(c, markup(company["legal_name"], KAI), body_style, y + 4 * mm, 0)

    signature_y = 53 * mm
    signature_x = PAGE_W - MARGIN_X - 90 * mm
    c.setStrokeColor(black)
    c.setFillColor(black)
    c.setFont(KAI, 11)
    c.drawString(signature_x, signature_y, "車主簽名：")
    c.line(signature_x + 25 * mm, signature_y - .5 * mm, PAGE_W - MARGIN_X, signature_y - .5 * mm)
    if signature:
        draw_signature_image(
            c, signature, signature_x + 26 * mm, signature_y,
            PAGE_W - MARGIN_X - (signature_x + 27 * mm), 16 * mm,
        )
        draw_signature_note(c, signature, SANS, MARGIN_X, 8 * mm)

    c.setFont(KAI, 13)
    c.drawString(MARGIN_X, 23 * mm, context["date"])

    c.setFillColor(MUTED)
    c.setFont(SANS, 6.5)
    c.drawRightString(PAGE_W - MARGIN_X, 8 * mm, f"訂單編號：{order.number}")

    c.showPage()
    c.save()
    return output.getvalue()
