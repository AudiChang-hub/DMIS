"""T-488 訂購單「訂單與車主資料」表：內容多行時要撐高該列，不可蓋到上下列。

根因：第 3～5 列（戶籍地址、車型／車色、備註）原本是固定列高 8／8／12 mm，儲存格又是垂直置中；
中古車在「車型／車色」多印引擎／車身號碼與車牌（T-443）後內容約 3 行，超出 8 mm，
ReportLab 不會撐高固定列高，文字以列中心往上下溢出，蓋到「戶籍地址」與「備註」。
新車遇到長地址、長備註、長送達地點、長選號需求、長車主名稱也一樣。

- 每列內容放得下時維持原本列高（一般新車版面不變）；放不下才撐高。
- 使用者 2026-12-09 決定：中古車的引擎／車身號碼與車牌各自獨立欄位，在車型／車色下方另起一列，
  車型格只印車型與車色；沒填印「—」；新車單沒有這一列。
- 新版（價款明細）與舊版（明細表）共用這張表，兩版都要對。
"""
from unittest.mock import patch

import pypdfium2 as pdfium
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph

from sales.models import SalesOrder
from sales.services import order_contract_pdf
from sales.services.order_contract_pdf import VERSION_LEDGER, VERSION_TABLE, build_order_contract_pdf
from sales.services.print_company import initialize_company
from sales.services.used_vehicle import confirm_used_vehicle
from sales.tests.test_used_transaction_t443 import REGULAR, Base

ORIGINAL_HEIGHTS = [7 * mm, 7 * mm, 8 * mm, 8 * mm, 12 * mm]  # T-488 之前的固定列高
CELL_PADDING_X, CELL_PADDING_Y = 8, 5  # make_table 左右 4＋4、上下 2.5＋2.5
INFO_LABELS = ["車主姓名", "行動電話", "戶籍地址", "車型／車色", "備註"]  # 新車單的五列（左欄標籤）
IDENTIFIER = "SYM-JET-ENG-7654321"
PLATE = "ABC-1234"
LONG_ADDRESS = "合成市合成區合成里合成路一段一百二十三巷四十五弄六十七號八樓之九（合成大廈 B 棟，管理室代收）" * 3
LONG_NOTE = "合成備註：客戶希望週末交車，請先電話聯絡；安全帽與手機架於交車時一併點交，發票抬頭另行提供。" * 5
LONG_DESTINATION = "合成縣合成鄉合成村合成路九十九號旁邊的合成車行（請先電話聯絡）"


class InfoTable:
    def __init__(self, data, widths, heights, styles):
        self.data, self.widths, self.heights, self.styles = data, widths, heights, styles

    def text(self, row, column):
        cell = self.data[row][column]
        return cell.getPlainText() if isinstance(cell, Paragraph) else str(cell)

    def labels(self):
        return [self.text(row, 0) for row in range(len(self.data))]


def info_tables(order, version):
    """攔下畫訂購單時建立的「訂單與車主資料」表（第一格是「車主姓名」）。"""
    captured = []
    original = order_contract_pdf.make_table

    def spy(data, col_widths, row_heights=None, styles=None, repeat_rows=0):
        first = data[0][0]
        if isinstance(first, Paragraph) and "車主姓名" in first.getPlainText():
            captured.append(InfoTable(data, list(col_widths), list(row_heights or []), list(styles or [])))
        return original(data, col_widths, row_heights, styles, repeat_rows)

    with patch.object(order_contract_pdf, "make_table", spy):
        build_order_contract_pdf(order, version=version)
    return captured


def overflowing_cells(table):
    """回傳放不下的儲存格（列, 欄, 需要高度, 列高）；合併儲存格（SPAN）以合併後的寬度量。"""
    data, widths, heights = table.data, table.widths, table.heights
    spans = {(start[1], start[0]): end[0] for command, start, end, *_ in table.styles if command == "SPAN"}
    problems = []
    for row_index, (row, height) in enumerate(zip(data, heights)):
        for column, cell in enumerate(row):
            if not isinstance(cell, Paragraph):
                continue
            width = sum(widths[column:spans.get((row_index, column), column) + 1])
            needed = cell.wrap(width - CELL_PADDING_X, 10000)[1] + CELL_PADDING_Y
            if needed > height + 0.01:
                problems.append((row_index, column, round(needed, 1), round(height, 1)))
    return problems


def text_box(textpage, text):
    """PDF 上某段文字的外框（left, bottom, right, top，單位 pt，y 往上）。"""
    found = textpage.search(text).get_next()
    if found is None:
        raise AssertionError(f"PDF 找不到「{text}」")
    index, count = found
    boxes = [textpage.get_charbox(i) for i in range(index, index + count)]
    boxes = [box for box in boxes if box[2] > box[0]]
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


class PrintableBase(Base):
    def printable(self, order):
        """訂購單要有開單公司快照才印得出來。"""
        initialize_company(order, self.admin)
        order.save(update_fields=["print_company", "print_company_snapshot"])
        return SalesOrder.objects.get(pk=order.pk)

    def make_order(self, kind=REGULAR, **kwargs):
        return self.printable(super().make_order(kind, **kwargs))

    def used_order(self):
        order = self.create_used(used_plate_number=PLATE)
        confirm_used_vehicle(order.pk, identifier=IDENTIFIER, actor_name="測試")
        return self.printable(SalesOrder.objects.get(pk=order.pk))


class ContractInfoRowsTests(PrintableBase):
    def assert_no_overflow(self, order):
        for version in (VERSION_LEDGER, VERSION_TABLE):
            tables = info_tables(order, version)
            self.assertTrue(tables, version)
            for table in tables:
                self.assertEqual(overflowing_cells(table), [], version)

    def test_used_vehicle_lines_fit_in_row(self):
        order = self.used_order()
        self.assertTrue(order.is_used_transaction)
        self.assert_no_overflow(order)

    def test_used_vehicle_lines_do_not_cross_neighbour_rows_in_pdf(self):
        # 以左欄標籤（垂直置中、內容短不會撐高）推回「戶籍地址」列下緣與「備註」列上緣，
        # 車型格第一行不可高過戶籍地址列下緣，車牌那行不可低過備註列上緣。
        order = self.used_order()
        for version in (VERSION_LEDGER, VERSION_TABLE):
            document = pdfium.PdfDocument(build_order_contract_pdf(order, version=version))
            try:
                textpage = document[0].get_textpage()
                address_label = text_box(textpage, "戶籍地址")
                note_label = text_box(textpage, "備註")
                address_row_bottom = (address_label[1] + address_label[3]) / 2 - ORIGINAL_HEIGHTS[2] / 2
                note_row_top = (note_label[1] + note_label[3]) / 2 + ORIGINAL_HEIGHTS[4] / 2
                model_line = text_box(textpage, "SYM JET SL 125")
                plate_line = text_box(textpage, PLATE)
                self.assertLessEqual(model_line[3], address_row_bottom, f"{version}：車型蓋到戶籍地址列")
                self.assertGreaterEqual(plate_line[1], note_row_top, f"{version}：車牌蓋到備註列")
            finally:
                document.close()

    def test_new_order_long_contents_fit_in_rows(self):
        order = self.make_order(
            REGULAR, owner_name="合成機車股份有限公司台北市第一分公司附設合成車隊", owner_address=LONG_ADDRESS,
            note=LONG_NOTE, delivery_method="direct_delivery", delivery_destination=LONG_DESTINATION,
        )
        self.assert_no_overflow(SalesOrder.objects.get(pk=order.pk))

    def test_regular_new_order_keeps_original_row_heights(self):
        order = SalesOrder.objects.get(pk=self.make_order(REGULAR, note="合成備註").pk)
        for version in (VERSION_LEDGER, VERSION_TABLE):
            tables = info_tables(order, version)
            self.assertEqual(len(tables), 3, version)  # 試排一次＋兩聯
            for table in tables:
                self.assertEqual(table.labels(), INFO_LABELS, version)  # 新車單沒有中古車那一列
                self.assertEqual([round(h, 3) for h in table.heights], [round(h, 3) for h in ORIGINAL_HEIGHTS], version)
                self.assertNotIn("引擎", "".join(table.text(r, c) for r in range(5) for c in range(6)), version)
                self.assertEqual(table.text(3, 1), "SUZUKI 中古測試新車／白", version)  # 新車照舊印「品牌 車型／車色」


class UsedVehicleRowTests(PrintableBase):
    """使用者 2026-12-09 決定：中古車的引擎／車身號碼與車牌各自獨立欄位，另起一列；新車單的表完全不變。"""

    def used_row(self, table):
        labels = table.labels()
        self.assertIn("引擎／車身號碼", labels)
        return labels.index("引擎／車身號碼")

    def test_used_model_cell_has_only_model_and_colour(self):
        order = self.used_order()
        for version in (VERSION_LEDGER, VERSION_TABLE):
            for table in info_tables(order, version):
                model = table.text(3, 1)
                self.assertEqual(table.text(3, 0), "車型／車色", version)
                # 使用者 2026-12-09：不印中古車專用的品牌名「中古車」（交易類型已寫「中古車交易」）。
                self.assertEqual(model, "SYM JET SL 125 2019 年／消光黑", version)
                self.assertNotIn("中古車", model, version)
                self.assertNotIn(IDENTIFIER, model, version)
                self.assertNotIn(PLATE, model, version)

    def test_used_order_gets_its_own_identifier_and_plate_row(self):
        order = self.used_order()
        for version in (VERSION_LEDGER, VERSION_TABLE):
            for table in info_tables(order, version):
                self.assertEqual(table.labels(), ["車主姓名", "行動電話", "戶籍地址", "車型／車色", "引擎／車身號碼", "備註"], version)
                row = self.used_row(table)
                self.assertEqual([table.text(row, column) for column in range(4)],
                                 ["引擎／車身號碼", IDENTIFIER, "車牌", PLATE], version)
                self.assertEqual(overflowing_cells(table), [], version)

    def test_used_row_prints_dash_when_not_filled(self):
        order = self.printable(self.create_used())
        self.assertEqual((order.used_vehicle_identifier, order.final_plate_number), ("", ""))
        for version in (VERSION_LEDGER, VERSION_TABLE):
            for table in info_tables(order, version):
                row = self.used_row(table)
                self.assertEqual([table.text(row, column) for column in range(4)],
                                 ["引擎／車身號碼", "—", "車牌", "—"], version)

    def test_used_row_label_stays_inside_label_column_in_pdf(self):
        # 標籤欄寬 19 mm，「引擎／車身號碼」一行放不下：不可橫向溢出蓋到號碼。
        order = self.used_order()
        label_right = order_contract_pdf.MARGIN_X + 19 * mm
        for version in (VERSION_LEDGER, VERSION_TABLE):
            document = pdfium.PdfDocument(build_order_contract_pdf(order, version=version))
            try:
                textpage = document[0].get_textpage()
                for text in ("引擎／", "車身號碼"):
                    self.assertLessEqual(text_box(textpage, text)[2], label_right, f"{version}：{text}")
                identifier = text_box(textpage, IDENTIFIER)
                self.assertGreater(identifier[0], label_right, version)
            finally:
                document.close()

    def test_contract_fingerprint_unchanged_by_used_row(self):
        # 號碼、車牌本來就不在訂購單內容指紋裡；版面改變不影響指紋。
        from sales.services.document_signing import contract_terms, current_fingerprint
        order = self.used_order()
        terms = contract_terms(order)
        self.assertNotIn(IDENTIFIER, str(terms))
        self.assertNotIn(PLATE, str(terms))
        before = current_fingerprint(order, "contract")
        build_order_contract_pdf(order)
        build_order_contract_pdf(order, version=VERSION_TABLE)
        self.assertEqual(current_fingerprint(SalesOrder.objects.get(pk=order.pk), "contract"), before)
