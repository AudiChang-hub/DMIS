"""車輛訂購單 PDF（reportlab）。

T-514（使用者 2026-12-09 選 A）：客人在簽署頁看的是網頁版文件（`order_document`），按下簽名時用這裡產生存檔 PDF；
未簽的列印也印這份空白 PDF。內容一律讀 `order_document` 的資料（欄位、價款列、明細表、收款資料、確認事項），
這裡只負責 A4 排版；樣式照網頁版：文件字型、粗體綠字標籤、金額粗體、負號「−」、頁尾印文件名稱與「聯別　頁次」。
"""
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape


from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, Table, TableStyle

from sales.services.document_pdf_fonts import SANS, SANS_BOLD, draw_string, markup, printable
from sales.services.money import fmt
from sales.services.pdf_signature import draw_signature_image, draw_signature_note


# 其他 reportlab 表單（form_print、positioned_template_pdf）共用的系統字型註冊，訂購單本身改用文件字型（T-514）。
FONT_CANDIDATES = [
    (
        Path(r"C:\Windows\Fonts\msjh.ttc"),
        Path(r"C:\Windows\Fonts\msjhbd.ttc"),
    ),
    (
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    ),
]
FONT_REGULAR, FONT_BOLD = next(
    ((regular, bold) for regular, bold in FONT_CANDIDATES if regular.exists() and bold.exists()),
    (None, None),
)
if not FONT_REGULAR:
    raise RuntimeError("找不到可用的繁體中文字型。")

pdfmetrics.registerFont(TTFont("MSJH", str(FONT_REGULAR), subfontIndex=0))
pdfmetrics.registerFont(TTFont("MSJH-Bold", str(FONT_BOLD), subfontIndex=0))

PAGE_W, PAGE_H = A4
MARGIN_X = 12 * mm
CONTENT_W = PAGE_W - 2 * MARGIN_X
CONTENT_BOTTOM = 15 * mm  # 續頁前的內容下緣，下方留給頁尾
SIGNATURE_TOP = 38 * mm  # 簽名區（含電子簽名圖）上緣，確認事項須排在此線之上
SECTION_GAP = 3 * mm
FOOTER_Y = 8 * mm
GREEN = HexColor("#174A39")
GREEN_2 = HexColor("#2D765B")
GREEN_LIGHT = HexColor("#EAF4EF")
INK = HexColor("#17221D")
MUTED = HexColor("#5E6B64")
LINE = HexColor("#CBD5CF")
RED = HexColor("#B23A30")

# 訂購單版本（T-467，使用者 2026-12-08 選 B）：每次簽署、列印前選，預設新版；不存在訂單上。
VERSION_LEDGER = "ledger"
VERSION_TABLE = "table"
VERSIONS = {VERSION_LEDGER: "新版（價款明細）", VERSION_TABLE: "舊版（明細表）"}


def contract_version(value):
    """網址參數或表單送來的版本；沒選或不認得時用新版。"""
    return value if value in VERSIONS else VERSION_LEDGER

body_style = ParagraphStyle(
    "body",
    fontName=SANS,
    fontSize=7.8,
    leading=10,
    textColor=INK,
)
small_style = ParagraphStyle(
    "small",
    fontName=SANS,
    fontSize=6.8,
    leading=8.5,
    textColor=INK,
)
center_style = ParagraphStyle(
    "center",
    parent=body_style,
    alignment=TA_CENTER,
)
# 中文沒有空白，需用 CJK 斷行才會在欄寬內自動換行。
wrap_style = ParagraphStyle(
    "wrap",
    parent=body_style,
    wordWrap="CJK",
)
small_wrap_style = ParagraphStyle("small-wrap", parent=small_style, wordWrap="CJK")
right_style = ParagraphStyle(
    "right",
    parent=body_style,
    alignment=TA_RIGHT,
)
# 欄位標籤：粗體綠字（同網頁 .order-doc__label）。
label_style = ParagraphStyle("label", parent=body_style, fontName=SANS_BOLD, textColor=GREEN, wordWrap="CJK")


def p(text, style=body_style):
    return Paragraph(str(text), style)


def text_cell(value, style=wrap_style):
    """order_document 給的純文字（一行或多行）→ 表格儲存格；網頁用的「−」換成字型畫得出來的負號，
    文件字型缺的罕用字逐字退回系統字型。"""
    lines = value if isinstance(value, (list, tuple)) else [value]
    return p("<br/>".join(markup(printable(line, style.fontName), style.fontName) for line in lines), style)


def label_cell(text, width):
    """標籤欄放不下一行時（例「引擎／車身號碼」）在「／」後換行，不在詞中間斷開。"""
    if "／" in text and pdfmetrics.stringWidth(text, SANS_BOLD, label_style.fontSize) > width - 8:
        head, tail = text.split("／", 1)
        return p(f"{escape(head)}／<br/>{escape(tail)}", label_style)
    return p(escape(text), label_style)


def draw_section_title(c, y, title):
    c.setFillColor(GREEN)
    c.roundRect(MARGIN_X, y - 4.3 * mm, 1.3 * mm, 4.3 * mm, .6 * mm, fill=1, stroke=0)
    c.setFont(SANS_BOLD, 9.2)
    c.drawString(MARGIN_X + 3.5 * mm, y - 3.4 * mm, title)
    c.setStrokeColor(LINE)
    c.setLineWidth(.5)
    c.line(MARGIN_X, y - 6 * mm, MARGIN_X + CONTENT_W, y - 6 * mm)
    return y - 7.2 * mm


def make_table(data, col_widths, row_heights=None, styles=None, repeat_rows=0):
    table = Table(data, colWidths=col_widths, rowHeights=row_heights, repeatRows=repeat_rows)
    commands = [
        ("FONTNAME", (0, 0), (-1, -1), SANS),
        ("FONTSIZE", (0, 0), (-1, -1), 7.4),
        ("TEXTCOLOR", (0, 0), (-1, -1), INK),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
    ]
    if styles:
        commands.extend(styles)
    # SPAN 必須先套用，格線才不會殘留在合併儲存格內。
    commands.append(("GRID", (0, 0), (-1, -1), 0.35, LINE))
    table.setStyle(TableStyle(commands))
    return table


def draw_table(c, data, col_widths, y_top, row_heights=None, styles=None):
    table = make_table(data, col_widths, row_heights, styles)
    width, height = table.wrapOn(c, CONTENT_W, PAGE_H)
    table.drawOn(c, MARGIN_X, y_top - height)
    return y_top - height


def table_height(c, table):
    return table.wrapOn(c, CONTENT_W, PAGE_H)[1]


def fitted_row_height(row, col_widths, minimum=7 * mm):
    """文字換行後撐高該列；一行放得下的列維持固定列高。左右 padding 共 8pt、上下共 5pt，同 draw_table。"""
    needed = max(
        cell.wrap(width - 8, PAGE_H)[1]
        for cell, width in zip(row, col_widths)
        if isinstance(cell, Paragraph)
    )
    return max(minimum, needed + 5)


def money(value):
    return fmt(value)


def printed_detail_total(order):
    """「車價與費用明細」逐列小計的合計（與下方各列的條件一致；照系統算的牌險印「另計」不計入）。"""
    zero = Decimal("0")
    return (
        (order.vehicle_price or zero)
        + (zero if order.plate_insurance_auto else (order.plate_insurance_fee or zero))
        + order.other_fee_total
        + (order.plate_selection_fee or zero)
        + (order.lien_registration_fee or zero)
        + order.accessory_total
        - (order.approved_discount_amount or zero)
        + (order.effective_installment_fee or zero)
        + (order.old_vehicle_tax or zero)
        - (order.old_vehicle_valuation or zero)
    )


def contract_payment_amounts(order):
    """訂購單「收款資料」的金額，彼此能直接加減對上（使用者 2026-10-20）：

    分期：總價－車價分期金額＝分期外應收，分期外應收－已收訂金＝尾款；現金：總價－已收訂金＝尾款。
    尾款以收支保存的應收為準；照系統算的牌險不印金額，各金額都不含它。
    分期單訂金超過客人應付時尾款印負數（應退，T-509 使用者 2026-12-09），分期外應收－訂金＝尾款照樣對得上。
    """
    from sales.services.customer_receivable import signed_customer_balance

    zero = Decimal("0")
    hidden_plate = (order.plate_insurance_fee or zero) if order.plate_insurance_auto else zero
    receivable = order.customer_receivable_total - hidden_plate
    financed = zero
    if order.payment_type == order.PaymentType.INSTALLMENT:
        financed = order.installment_split_amount if order.cash_receivable_v2 else (order.installment_amount or zero)
    return {
        "hidden_plate": hidden_plate,
        "total": receivable + financed,
        "financed": financed,
        "receivable": receivable,
        "deposit": order.deposit_amount or zero,
        "balance": signed_customer_balance(order) - hidden_plate,
    }


def draw_company_header(c, data, y):
    """固定左側寬度內換行並縮字，避免侵入中央文件標題。"""
    width = 65 * mm
    top = y
    for key, text, size, color, height in (
        ("name", data["legal_name"], 12.5, GREEN, 11 * mm),
        ("address", data["address"], 7, MUTED, 8 * mm),
        ("contact", f"電話：{data['phone']}　｜　統編：{data['tax_id']}", 7, MUTED, 6 * mm),
    ):
        while True:
            style = ParagraphStyle(f"company-{key}", fontName=SANS_BOLD if key == "name" else SANS,
                                   fontSize=size, leading=size * 1.2, textColor=color, wordWrap="CJK")
            paragraph = Paragraph(markup(text, style.fontName), style)
            _, actual_height = paragraph.wrap(width, PAGE_H)
            if actual_height <= height or size <= 5:
                break
            size -= .5
        paragraph.drawOn(c, MARGIN_X, top - actual_height)
        top -= actual_height + 1 * mm


def page_label(page_number, total_pages):
    return f"頁次：{page_number} / {total_pages or '—'}"


class CopyLayout:
    """單聯由上往下排；放不下就續頁，確認事項與簽名一定在該聯最後一頁（配件多時不再壓到簽名）。

    續頁不另印頁首（同網頁版）：每頁頁尾左邊印公司・車輛訂購單・訂單編號，右邊印聯別與頁次。"""

    def __init__(self, c, order, copy_label, first_page, total_pages, page_footer):
        self.c = c
        self.order = order
        self.copy_label = copy_label
        self.page = first_page
        self.total_pages = total_pages
        self.page_footer = page_footer
        self.y = self.page_top = 0

    def footer(self):
        self.c.setFillColor(MUTED)
        draw_string(self.c, MARGIN_X, FOOTER_Y, self.page_footer, SANS, 7)
        draw_string(self.c, PAGE_W - MARGIN_X, FOOTER_Y, f"{self.copy_label}　{page_label(self.page, self.total_pages)}",
                    SANS, 7, align="right")

    def new_page(self):
        self.footer()
        self.c.showPage()
        self.page += 1
        self.y = self.page_top = PAGE_H - 11 * mm

    def ensure(self, height, bottom=CONTENT_BOTTOM):
        if self.y - height < bottom:
            self.new_page()

    def draw_section(self, title, table, keep_with=0, bottom=CONTENT_BOTTOM):
        """小表與標題不拆開；keep_with 是後面須同頁的高度，整段放不下就移到下一頁。"""
        self.y -= SECTION_GAP
        self.ensure(7.2 * mm + table_height(self.c, table) + keep_with, bottom)
        self.y = draw_section_title(self.c, self.y, title)
        self.draw_table(table)

    def draw_table(self, table):
        """依剩餘高度拆表格（表頭重複），續頁接著畫。"""
        while True:
            height = table_height(self.c, table)
            if self.y - height >= CONTENT_BOTTOM:
                break
            parts = table.split(CONTENT_W, self.y - CONTENT_BOTTOM)
            if len(parts) < 2:
                if self.y == self.page_top:
                    break  # 整頁放不下一列時照畫，避免無限換頁
                self.new_page()
                continue
            head, table = parts
            head.drawOn(self.c, MARGIN_X, self.y - table_height(self.c, head))
            self.new_page()
        table.drawOn(self.c, MARGIN_X, self.y - height)
        self.y -= height


def field_grid(fields, widths, value_style=wrap_style, wide_style=small_wrap_style):
    """order_document 的 InfoField 排成「標籤｜值」三組一列的格線表（順序同網頁）：
    wide 占整列（排在列中間時占到列尾）、span2 占兩組；回傳 (資料, 每列合併範圍 {欄: 合併到第幾欄})。"""
    rows, spans, row, row_spans = [], [], [], {}

    def close_row():
        nonlocal row, row_spans
        if row:
            rows.append(row + [""] * (6 - len(row)))
            spans.append(row_spans)
        row, row_spans = [], {}

    for item in fields:
        pairs = 2 if item.span == "span2" else 1
        if item.span == "wide":
            pairs = 3 - len(row) // 2
        elif len(row) // 2 + pairs > 3:
            close_row()
        value_column = len(row) + 1
        row += [label_cell(item.label, widths[len(row)]),
                text_cell(item.lines, wide_style if item.span == "wide" else value_style)]
        row += [""] * (pairs * 2 - 2)
        if pairs > 1:
            row_spans[value_column] = value_column + pairs * 2 - 2
        if len(row) >= 6:
            close_row()
    close_row()
    return rows, spans


def grid_table(rows, spans, widths, minimums, extra_styles=()):
    """field_grid 的結果畫成表格：標籤格淺綠底、合併後的值格白底；每列至少維持最小列高，放不下時撐高。"""
    heights, styles = [], []
    for index, (row, row_spans) in enumerate(zip(rows, spans)):
        cells, cell_widths, column = [], [], 0
        while column < len(row):
            end = row_spans.get(column, column)
            cells.append(row[column])
            cell_widths.append(sum(widths[column:end + 1]))
            if column % 2 == 0 and row[column] != "":
                styles.append(("BACKGROUND", (column, index), (column, index), GREEN_LIGHT))
            column = end + 1
        heights.append(fitted_row_height(cells, cell_widths, minimums[index]))
        for start, end in row_spans.items():
            styles += [("SPAN", (start, index), (end, index)), ("BACKGROUND", (start, index), (end, index), white)]
    return make_table(rows, widths, row_heights=heights, styles=[*styles, *extra_styles])


def subsidy_table(order):
    """汰舊／補助資料表格（新舊版訂購單共用；內容同網頁 order_document.subsidy_fields）。"""
    from sales.services.order_document import subsidy_fields

    # 舊車主姓名與舊車車牌訂單階段不會填，訂購單不再列，汰舊區只剩一列（使用者 2026-10-20）；補助項目多時換行撐高該列。
    fields = subsidy_fields(order)
    widths = [25 * mm, 68 * mm, 25 * mm, 68 * mm]
    data = [[label_cell(fields[0].label, widths[0]), text_cell(fields[0].lines),
             label_cell(fields[1].label, widths[2]), text_cell(fields[1].lines)]]
    return make_table(
        data,
        widths,
        row_heights=[fitted_row_height(row, widths) for row in data],
        styles=[
            ("BACKGROUND", (0, 0), (0, -1), GREEN_LIGHT),
            ("BACKGROUND", (2, 0), (2, -1), GREEN_LIGHT),
        ],
    )


def draw_terms_table(terms):
    """確認事項表格（新舊版訂購單共用；文字同網頁，來自 order_document.contract_context）。"""
    return make_table(
        [[text_cell(term, small_wrap_style)] for term in terms],
        [CONTENT_W],
        row_heights=[7 * mm] * len(terms),
        styles=[("BACKGROUND", (0, 0), (-1, -1), HexColor("#FBFCFB"))],
    )


def finish_copy(c, layout, first_page, context):
    """附註、承辦人員與客戶簽名（電子簽署註記在簽名線下）、頁尾，回傳這一聯的頁數（新舊版訂購單共用）。"""
    signature = context["signature_raw"]
    c.setFillColor(MUTED)
    c.setFont(SANS, 6.6)
    c.drawString(MARGIN_X, layout.y - 4 * mm, context["note"])

    signature_y = 18 * mm
    line_y = signature_y + 4.5 * mm
    c.setStrokeColor(INK)
    c.setFillColor(INK)
    c.setLineWidth(.6)
    c.setFont(SANS_BOLD, 9.5)
    c.drawString(MARGIN_X, signature_y + 5 * mm, "承辦人員：")
    c.line(MARGIN_X + 21 * mm, line_y, MARGIN_X + 67 * mm, line_y)
    c.drawString(MARGIN_X + 88 * mm, signature_y + 5 * mm, "客戶簽名：")
    c.line(MARGIN_X + 108 * mm, line_y, PAGE_W - MARGIN_X, line_y)
    if signature:
        draw_string(c, MARGIN_X + 23 * mm, signature_y + 5.3 * mm, signature.staff_name, SANS, 8)
        draw_signature_image(
            c, signature, MARGIN_X + 109 * mm, signature_y + 5 * mm,
            PAGE_W - MARGIN_X - (MARGIN_X + 110 * mm), 12 * mm,
        )
        draw_signature_note(c, signature, SANS, MARGIN_X, signature_y - 1.5 * mm)
    layout.footer()
    c.showPage()
    return layout.page - first_page + 1


# 新版「價款明細」各種列的（標籤字型, 字級, 顏色）與金額字型：尾款最大、總價次之，配件子項小字灰色、金額一般字重；
# 其他列金額粗體（同網頁 .order-doc__ledger-row）。
LEDGER_FONTS = {
    "charge": (SANS, 8.6, INK), "item": (SANS, 7.6, MUTED), "minus": (SANS, 8.6, INK),
    "subtotal": (SANS_BOLD, 8.8, INK), "total": (SANS_BOLD, 10, INK), "due": (SANS_BOLD, 12.5, INK),
}
LEDGER_AMOUNT_W = 42 * mm


def ledger_table(items):
    """價款明細的兩欄表：左邊項目（旁邊小字說明）、右邊金額靠右；items 是 contract_context 的 ledger_head／tail。"""
    data, commands = [], [
        ("FONTNAME", (0, 0), (-1, -1), SANS),  # 沒指定時表格預設 Helvetica，PDF 會多帶一個非文件字型
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2.4), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.4),
    ]
    for index, item in enumerate(items):
        row = item.row
        font, size, color = LEDGER_FONTS[row.kind]
        label_para = ParagraphStyle(f"ledger-{row.kind}", fontName=font, fontSize=size, leading=size + 3,
                                    textColor=color, wordWrap="CJK")
        hint = row.hint if row.kind != "due" or not row.hint else f"（{row.hint}）"
        label = markup(row.label, font) + (
            f'<font name="{SANS}" size="7" color="#5E6B64">　{markup(hint, SANS)}</font>' if hint else "")
        gift = row.text == "贈送"
        amount_font = SANS_BOLD if gift or row.kind != "item" else SANS
        amount_para = ParagraphStyle(f"ledger-{row.kind}-amount", parent=label_para, alignment=TA_RIGHT,
                                     fontName=amount_font, textColor=GREEN if gift else color)
        data.append([Paragraph(label, label_para), text_cell(item.amount_text, amount_para)])
        if row.kind == "item":
            commands.append(("LEFTPADDING", (0, index), (0, index), 7 * mm))
            commands += [("TOPPADDING", (0, index), (-1, index), 1), ("BOTTOMPADDING", (0, index), (-1, index), 1)]
        if row.kind in ("subtotal", "total"):
            commands.append(("LINEABOVE", (0, index), (-1, index), .8, INK))
        elif row.kind == "due":
            # 尾款上方雙線、淺綠底，和交車頁「應收」一樣是全頁最醒目的數字。
            commands += [("LINEABOVE", (0, index), (-1, index), .6, INK, None, None, None, 2, 1.4),
                         ("BACKGROUND", (0, index), (-1, index), HexColor("#DDEFE6")),
                         ("TOPPADDING", (0, index), (-1, index), 4), ("BOTTOMPADDING", (0, index), (-1, index), 4)]
        elif index and row.kind != "item":
            commands.append(("LINEABOVE", (0, index), (-1, index), .35, LINE))
    table = Table(data, colWidths=[CONTENT_W - LEDGER_AMOUNT_W, LEDGER_AMOUNT_W])
    table.setStyle(TableStyle(commands))
    return table


def draw_ledger_copy_rest(c, order, layout, y, first_page, context):
    """新版訂購單在「訂單與車主資料」之後：汰舊／補助 → 價款明細 → 確認事項 → 簽名。

    價款明細的「總價」到「尾款」這一段一定和確認事項、簽名在同一頁；配件多時前段（車價、配件…）可以跨頁，
    後段放不下就整段移到下一頁（同網頁版，不另印「（續）」標題，靠頁尾辨識）。"""
    layout.y = y
    layout.draw_section("汰舊／補助資料", subsidy_table(order))
    head, tail = ledger_table(context["ledger_head"]), ledger_table(context["ledger_tail"])
    terms_table = draw_terms_table(context["terms"])
    note_height = 5 * mm
    layout.y -= SECTION_GAP
    layout.ensure(7.2 * mm + 8 * mm)  # 標題至少跟第一列同頁
    layout.y = draw_section_title(c, layout.y, context["ledger_title"])
    if context["ledger_head"]:
        layout.draw_table(head)
    layout.ensure(table_height(c, tail) + SECTION_GAP + 7.2 * mm + table_height(c, terms_table) + note_height,
                  SIGNATURE_TOP)
    layout.draw_table(tail)
    layout.draw_section("確認事項", terms_table, keep_with=note_height, bottom=SIGNATURE_TOP)
    return finish_copy(c, layout, first_page, context)


INFO_WIDTHS = [19 * mm, 45 * mm, 19 * mm, 32 * mm, 19 * mm, 52 * mm]


def info_minimums(rows):
    """每列原本的最小列高：前兩列 7 mm、其他 8 mm、備註 12 mm（內容放不下時撐高，T-488）。"""
    minimums = []
    for index, row in enumerate(rows):
        label = row[0].getPlainText() if isinstance(row[0], Paragraph) else ""
        minimums.append(12 * mm if label == "備註" else 7 * mm if index < 2 else 8 * mm)
    return minimums


def draw_order_copy(c, order, copy_label, first_page, total_pages, context):
    """畫一聯（可能多頁），回傳實際頁數；context 是 order_document.contract_context。"""
    layout = CopyLayout(c, order, copy_label, first_page, total_pages, context["page_footer_text"])
    y = PAGE_H - 11 * mm

    # Header
    draw_company_header(c, context["company"], y)

    c.setFillColor(INK)
    c.setFont(SANS_BOLD, 18)
    c.drawCentredString(PAGE_W / 2, y - 7 * mm, "車 輛 訂 購 單")
    notice = Paragraph("本文件含個人資料<br/>請妥善保管並限業務用途使用", ParagraphStyle(
        "company-privacy-notice", fontName=SANS, fontSize=7, leading=10, alignment=TA_CENTER, textColor=RED))
    _, notice_height = notice.wrap(65 * mm, 12 * mm)
    notice.drawOn(c, 79 * mm, y - 11 * mm - notice_height)

    # 頁次印在頁尾（同網頁版），右上只放日期、編號、列印時間與聯別框。
    meta_x = PAGE_W - MARGIN_X - 49 * mm
    c.setFillColor(INK)
    c.setFont(SANS, 7.5)
    c.drawString(meta_x, y - 5 * mm, f"訂單日期：{order.order_date:%Y-%m-%d}")
    c.drawString(meta_x, y - 10 * mm, f"訂單編號：{order.number}")
    c.drawString(meta_x, y - 15 * mm, f"列印時間：{context['printed_at']:%Y-%m-%d %H:%M}")
    c.setStrokeColor(GREEN_2)
    c.setLineWidth(.7)
    c.roundRect(meta_x, y - 21.5 * mm, 49 * mm, 5 * mm, 1 * mm, fill=0, stroke=1)
    c.setFillColor(GREEN_2)
    c.setFont(SANS_BOLD, 8)
    c.drawCentredString(meta_x + 24.5 * mm, y - 19.8 * mm, copy_label)
    c.setStrokeColor(LINE)
    c.setLineWidth(.5)
    c.line(MARGIN_X, y - 29 * mm, MARGIN_X + CONTENT_W, y - 29 * mm)
    y = layout.page_top = y - 33 * mm

    # Customer / vehicle overview（欄位同網頁 order_document.info_fields；中古車多一列引擎／車身號碼與車牌）
    y = draw_section_title(c, y, "訂單與車主資料")
    rows, spans = field_grid(context["info_fields"], INFO_WIDTHS)
    info = grid_table(rows, spans, INFO_WIDTHS, info_minimums(rows))
    width, height = info.wrapOn(c, CONTENT_W, PAGE_H)
    info.drawOn(c, MARGIN_X, y - height)
    y -= height
    if context["is_ledger"]:
        return draw_ledger_copy_rest(c, order, layout, y, first_page, context)

    # 舊版「車價與費用明細」：逐列內容同網頁 order_document.contract_detail_rows（不印「說明」欄）。
    price_header = [p(f"<b>{name}</b>", center_style) for name in ("類別", "項目", "數量", "單價", "小計")]
    rows = [
        [text_cell(row.category, body_style), text_cell(row.item), text_cell(row.quantity, center_style),
         text_cell(row.unit, right_style), text_cell(row.subtotal, right_style)]
        for row in context["detail_rows"]
    ]
    price_widths = [18 * mm, 96 * mm, 14 * mm, 29 * mm, 29 * mm]
    price_data = [price_header] + rows
    price_heights = [7 * mm] + [fitted_row_height(row, price_widths) for row in rows]
    price_table = make_table(
        price_data,
        price_widths,
        row_heights=price_heights,
        styles=[
            ("BACKGROUND", (0, 0), (-1, 0), GREEN_LIGHT),
            ("TEXTCOLOR", (0, 0), (-1, 0), GREEN),
            ("FONTNAME", (0, 0), (-1, 0), SANS_BOLD),
            ("ROWBACKGROUNDS", (0, 1), (-1, len(rows)), [white, HexColor("#F6F9F7")]),
        ],
        # 配件多時明細跨頁，續頁重複表頭。
        repeat_rows=1,
    )
    layout.y = y - SECTION_GAP
    # 標題至少要跟表頭與第一列同頁。
    layout.ensure(7.2 * mm + price_heights[0] + price_heights[1])
    layout.y = draw_section_title(c, layout.y, "車價與費用明細")
    layout.draw_table(price_table)

    layout.draw_section("汰舊／補助資料", subsidy_table(order))

    # 收款資料：同網頁 order_document.payment_fields，三組一列由左到右讀成一條算式（使用者 2026-10-20）；
    # 尾款放最後、金額粗體並加強調底色。
    payment_widths = [20 * mm, 36 * mm, 20 * mm, 36 * mm, 20 * mm, 54 * mm]
    fields = context["payment_fields"]
    rows, spans = field_grid(fields, payment_widths, wide_style=wrap_style)
    balance_styles = []
    balance = printable(next(item for item in fields if item.key == "balance").lines[0])
    amount, _, note = balance.partition("（")
    for row_index, row in enumerate(rows):
        for column in range(0, 6, 2):
            if isinstance(row[column], Paragraph) and row[column].getPlainText() == "尾款":
                row[column + 1] = p(f"<b>{escape(amount)}</b>" + (escape(f"（{note}") if note else ""), wrap_style)
                end = spans[row_index].get(column + 1, column + 1)
                balance_styles.append(("BACKGROUND", (column, row_index), (end, row_index), HexColor("#DDEFE6")))
    payment_table = grid_table(rows, spans, payment_widths, [7 * mm] * len(rows), balance_styles)

    terms_table = draw_terms_table(context["terms"])
    # 收款資料、確認事項與附註整段排在簽名區之上，放不下就一起移到下一頁，客人簽名的那頁一定看得到金額。
    note_height = 5 * mm
    layout.draw_section(
        "收款資料", payment_table,
        keep_with=SECTION_GAP + 7.2 * mm + table_height(c, terms_table) + note_height, bottom=SIGNATURE_TOP,
    )
    layout.draw_section("確認事項", terms_table, keep_with=note_height, bottom=SIGNATURE_TOP)

    return finish_copy(c, layout, first_page, context)


def build_order_contract_pdf(order, signature=None, version=VERSION_LEDGER):
    """version：新版（價款明細，預設）或舊版（明細表）；見 `contract_version`。資料來自 order_document.contract_context。"""
    from sales.services.order_document import contract_context

    version = contract_version(version)
    output = BytesIO()
    context = contract_context(order, version, signature)
    context["signature_raw"] = signature
    company = context["company"]
    context["page_footer_text"] = f"{company['legal_name']}・車輛訂購單・訂單編號：{order.number}"
    # 先試排一次取得每聯頁數，頁次才能印總頁數；兩聯內容相同、頁數一致。
    pages_per_copy = draw_order_copy(
        canvas.Canvas(BytesIO(), pagesize=A4), order, "店家留存聯", 1, None, context
    )
    total_pages = pages_per_copy * 2
    # 起始字型設成文件字型：reportlab 預設每頁帶 Helvetica，PDF 才會只含文件字型（CI 的 DMIS_REQUIRE_DOC_FONTS 檢查）。
    c = canvas.Canvas(output, pagesize=A4, initialFontName=SANS)
    c.setTitle(f"{order.number} 車輛訂購單")
    c.setAuthor(company["legal_name"])
    draw_order_copy(c, order, "店家留存聯", 1, total_pages, context)
    draw_order_copy(c, order, "客戶留存聯", pages_per_copy + 1, total_pages, context)
    c.save()
    return output.getvalue()
