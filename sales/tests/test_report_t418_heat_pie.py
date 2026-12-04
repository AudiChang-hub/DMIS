"""T-418 線③：熱度格（F）對齊、凍結左兩欄、一月分隔、鍵盤讓位；大數據熱度矩陣對齊；圓餅「其他」收合與兩卡等高（E）。

欄寬用 em 計，表頭列若自己縮字級，em 換算出來的欄寬就和資料列不同，月份整排錯位（改前量到 −20px）。
這裡在真的 CSS 層疊上算：表頭列和資料列的字級要一樣，縮小只套在表頭的文字上。
"""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from sales.tests.test_report_redesign_t311 import computed, css_rules, node

ROOT = Path(settings.BASE_DIR)
FILES = ("static/css/app.css", "static/css/reporting.css", "static/css/report-overview.css")
# 熱度格頁（#7 電動車－網路平台）的祖先鏈。
HEAT_ANCESTORS = ("html", "body", "main.page-shell.report-reader-shell.report-overview-shell", "div.report-workspace",
                  "div.report-reader-main.report-sales-overview", "div.report-exploration", "div.report-grid",
                  "section.report-panel.report-chart.report-chart--heat", "div.report-heat-wrap", "div.report-heat-scroll", "div.report-heat")
MATRIX_ANCESTORS = ("html", "body", "main.page-shell.report-reader-shell.report-overview-shell", "div.report-workspace",
                    "div.report-reader-main", "div.report-exploration", "div.report-grid", "section.report-panel.report-chart",
                    "div.report-heat-wrap.report-matrix-wrap", "div.report-heat-scroll", "div.report-matrix")


def rules(width):
    return css_rules("\n".join((ROOT / path).read_text(encoding="utf-8") for path in FILES), width)


def chain(ancestors, *specs):
    return [node(spec) for spec in ancestors] + [node(spec) for spec in specs]


def overview_css():
    return (ROOT / "static/css/report-overview.css").read_text(encoding="utf-8")


class HeatAlignmentTests(SimpleTestCase):
    def test_head_row_and_data_rows_share_font_size_so_em_columns_match(self):
        for width in (1440, 375):
            sheet = rules(width)
            head = computed(sheet, chain(HEAT_ANCESTORS, "div.report-heat__row.report-heat__head"), "font-size", ("font",))
            row = computed(sheet, chain(HEAT_ANCESTORS, "div.report-heat__row"), "font-size", ("font",))
            foot = computed(sheet, chain(HEAT_ANCESTORS, "div.report-heat__row.report-heat__foot"), "font-size", ("font",))
            with self.subTest(width=width):
                self.assertEqual(head, row)
                self.assertEqual(foot, row)
                # 表頭的字仍然是小字：縮小只套在表頭文字上。
                for spec in ("span.report-heat__name", "span.report-heat__total", "span.report-heat__months"):
                    self.assertEqual(computed(sheet, chain(HEAT_ANCESTORS, "div.report-heat__row.report-heat__head", spec), "font-size"), "var(--text-xs)")

    def test_matrix_head_row_and_data_rows_share_font_size(self):
        for width in (1440, 375):
            sheet = rules(width)
            head = computed(sheet, chain(MATRIX_ANCESTORS, "div.report-matrix__row.report-matrix__head"), "font-size", ("font",))
            row = computed(sheet, chain(MATRIX_ANCESTORS, "div.report-matrix__row"), "font-size", ("font",))
            with self.subTest(width=width):
                self.assertEqual(head, row)
                # 表頭文字仍是小字（容器 ≤ 520px 時原本就再縮成 2xs；這個測試引擎把 @container 一律當成成立）。
                self.assertIn(computed(sheet, chain(MATRIX_ANCESTORS, "div.report-matrix__row.report-matrix__head", "span.report-matrix__col"), "font-size"),
                              ("var(--text-xs)", "var(--text-2xs)"))


class HeatFrozenColumnsTests(SimpleTestCase):
    def test_name_and_total_columns_are_sticky_with_background_in_every_row(self):
        sheet = rules(1440)
        for row in ("div.report-heat__row.report-heat__head", "div.report-heat__row", "div.report-heat__row.report-heat__foot"):
            for cell in ("span.report-heat__name", "span.report-heat__total"):
                with self.subTest(row=row, cell=cell):
                    target = chain(HEAT_ANCESTORS, row, cell)
                    self.assertEqual(computed(sheet, target, "position"), "sticky")
                    self.assertEqual(computed(sheet, target, "background", ("background-color",)), "var(--surface)")
                    self.assertTrue(computed(sheet, target, "z-index"))
        self.assertEqual(computed(sheet, chain(HEAT_ANCESTORS, "div.report-heat__row", "span.report-heat__name"), "left"), "0")
        # 表格跟內容一樣寬，sticky 才會在整段捲動距離內有效。
        self.assertEqual(computed(sheet, chain(HEAT_ANCESTORS), "width"), "max-content")
        self.assertEqual(computed(sheet, chain(HEAT_ANCESTORS), "min-width"), "100%")

    def test_desktop_total_column_sits_right_after_name_column(self):
        css = overview_css()
        desktop = css[:css.index("@container (max-width: 640px)")]
        # 名稱欄寬是 10em（列的字級 --text-sm）。left 不可用 em：表頭那格字級較小，em 會算短（實測表頭差 10px）。
        self.assertRegex(desktop, r"\.report-heat__row > \.report-heat__total \{[^}]*left:calc\(10 \* var\(--text-sm\) \+ var\(--space-3\)\)")
        self.assertRegex(desktop, r"\.report-heat__row \{[^}]*grid-template-columns:minmax\(6\.5em, 10em\) ")
        self.assertRegex(desktop, r"\.report-heat \{[^}]*font-size:var\(--text-sm\)")

    def test_phone_layout_uses_visible_width_set_by_script(self):
        css = overview_css()
        phone = re.search(r"@container \(max-width: 640px\) \{(.*?)\n\}", css, re.S).group(1)
        self.assertIn("var(--report-heat-view", phone)
        self.assertIn("var(--report-heat-number", phone)
        heat = (ROOT / "static/js/report-heat.js").read_text(encoding="utf-8")
        self.assertIn("ResizeObserver", heat)

    def test_keyboard_scrolling_leaves_room_for_frozen_columns(self):
        css = overview_css()
        self.assertRegex(css, r"\.report-heat-scroll \{[^}]*scroll-padding-left:calc\(")
        phone = re.search(r"@container \(max-width: 640px\) \{(.*?)\n\}", css, re.S).group(1)
        self.assertRegex(phone, r"\.report-heat-scroll \{[^}]*scroll-padding-left:0")


class HeatYearDividerTests(SimpleTestCase):
    def test_january_columns_get_a_two_pixel_divider(self):
        heat = (ROOT / "static/js/report-heat.js").read_text(encoding="utf-8")
        self.assertIn("is-year-start", heat)
        css = overview_css()
        rule = re.search(r"\.report-heat \.is-year-start::before \{([^}]*)\}", css)
        self.assertIsNotNone(rule)
        self.assertIn("width:2px", rule.group(1))
        self.assertIn("var(--line-strong)", rule.group(1))


class PieCardsEqualHeightTests(SimpleTestCase):
    SALES = ("html", "body", "main.page-shell.report-reader-shell.report-overview-shell", "div.report-workspace",
             "div.report-reader-layout.has-side-dock", "div.report-reader-main.report-sales-overview.report-electric-overview",
             "div.report-exploration", "div.report-grid")
    ANALYSIS = ("html", "body", "main.page-shell.report-reader-shell.report-overview-shell", "div.report-workspace",
                "div.report-reader-layout.has-side-dock", "div.report-reader-main.report-analysis-overview",
                "div.report-exploration", "div.report-grid")

    def card(self, ancestors):
        return [node(spec) for spec in ancestors] + [node("section.report-panel.report-chart", attrs=("data-chart",))]

    def test_pie_cards_stretch_only_on_sales_overview_pages(self):
        sheet = rules(1440)
        self.assertEqual(computed(sheet, self.card(self.SALES), "align-self"), "stretch")
        self.assertNotEqual(computed(sheet, self.card(self.ANALYSIS), "align-self"), "stretch")
        # 共用的 .report-grid 規則不動。
        self.assertEqual(computed(sheet, [node(spec) for spec in self.SALES], "align-items"), "start")
