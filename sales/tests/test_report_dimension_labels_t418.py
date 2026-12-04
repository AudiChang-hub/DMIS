"""T-418 C：圖卡副標、圖表 CSV 欄名、資料口徑與設計器選單拿掉「舊報表／原／（比對用）」字樣。

只改顯示名稱：DIMENSIONS 本身、維度鍵、篩選參數、已存報表都不變；設計器分組不變。
"""
from django.test import SimpleTestCase

from sales.reporting.engine import DIMENSIONS, SCOPE_LABELS, display_dimension
from sales.reporting.forms import designer_dimension_choices


class DisplayDimensionT418Tests(SimpleTestCase):
    def test_subtitle_names_drop_comparison_wording(self):
        self.assertEqual(display_dimension("legacy_motor_type"), "車種分類")
        self.assertEqual(display_dimension("legacy_model"), "型號")
        fixed = {"fixed_filters": {"legacy_source": ["車行"]}}
        self.assertEqual(display_dimension("legacy_motor_type", fixed, {"fixed_filters": {}}), "車種分類")
        self.assertEqual(display_dimension("legacy_model", fixed), "型號")

    def test_dimensions_table_itself_is_unchanged(self):
        self.assertEqual(DIMENSIONS["legacy_motor_type"], "舊報表車種分類（比對用）")
        self.assertEqual(DIMENSIONS["legacy_model"], "原型號文字（比對用）")

    def test_scope_label_for_model_presence(self):
        self.assertEqual(SCOPE_LABELS["model_presence"], "型號完整性")


class DesignerMenuT418Tests(SimpleTestCase):
    def test_designer_shows_model_without_legacy_wording_and_keeps_groups(self):
        groups = dict(designer_dimension_choices())
        options = dict(choice for group in groups.values() for choice in group)
        self.assertEqual(options["legacy_model"], "型號")
        self.assertEqual(options["legacy_motor_type"], "車種分類")
        self.assertFalse(any("原型號文字" in label or "舊報表車種分類" in label for label in options.values()))
        legacy = [key for key, _ in groups["沿用原 Excel 報表的分類"]]
        self.assertIn("legacy_model", legacy)
