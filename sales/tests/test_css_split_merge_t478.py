"""T-478 方案 A：tools/ui_audit/css_split.py 把新一批規則併進已存在的模組檔時，依 app.css 原本的先後順序排列。

合併後模組檔裡所有規則的相對順序，要等於它們在模組檔第一次建立前（merge_base）的 app.css 裡的相對順序；
之後才加進 app.css 的規則，照它在現在 app.css 的位置排。外層 @media 原樣包回。
"""
import importlib.util
import sys
import tempfile
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase


def _load_split_tool():
    """css_split 只用到 css_coverage.parse_rules，不需要瀏覽器；CI 的 Django job 沒裝 playwright，載入時暫時補一個空模組。"""
    saved_path, saved_modules = list(sys.path), {name: sys.modules.get(name) for name in
                                                 ("playwright", "playwright.sync_api", "css_coverage", "common")}
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        sys.modules["playwright"] = types.ModuleType("playwright")
        sys.modules["playwright.sync_api"] = SimpleNamespace(sync_playwright=None)
    try:
        path = Path(settings.BASE_DIR) / "tools" / "ui_audit" / "css_split.py"
        spec = importlib.util.spec_from_file_location("css_split_t478", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path[:] = saved_path
        for name, value in saved_modules.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value


# 模組檔第一次建立前的 app.css：A～F 六條，B、F 在 @media 裡。
BASE = """.a { color: red; }
@media (max-width: 760px) { .b { color: blue; } }
.c {
  margin: 0;
}
.d { padding: 0; }
.e { gap: 0; }
@media (max-width: 760px) {
  .f { color: green; }
}
"""
# 前一批搬走 B、D 之後，又有人在 C 後面加了 G。
APP = """.a { color: red; }
.c {
  margin: 0;
}
.g { width: 0; }
.e { gap: 0; }
@media (max-width: 760px) {
  .f { color: green; }
}
"""
MODULE = """/* 前一批：只搬、不改規則內容，規則之間保持原本的先後順序；本檔在該頁其他模組 CSS 之前載入。 */
@media (max-width: 760px) {
  .b { color: blue; }
}
.d { padding: 0; }
"""


class CssSplitMergeTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tool = _load_split_tool()

    def merge(self, module_text, picked):
        """picked：本批要搬的規則（APP 裡的選擇器）。回傳合併後的模組檔內容。"""
        rules = [(s, e, c) for s, e, selector, c in self.tool.parse_rules(APP) if selector in picked]
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "module.css"
            target.write_text(module_text, encoding="utf-8")
            done = SimpleNamespace(stdout=BASE.encode("utf-8"))
            with mock.patch.object(self.tool.subprocess, "run", return_value=done) as run:
                merged = self.tool.merge_module(APP, {"title": "合併後", "merge_base": "abc1234"}, rules, target)
        self.assertEqual(run.call_args.args[0], ["git", "show", "abc1234:static/css/app.css"])
        return merged

    def selectors(self, text):
        return [selector for _, _, selector, _ in self.tool.parse_rules(text)]

    def test_new_rules_are_merged_in_original_app_css_order(self):
        merged = self.merge(MODULE, {".c", ".g", ".f"})
        self.assertEqual(merged, (
            "/* 合併後：只搬、不改規則內容，規則之間保持原本的先後順序；本檔在該頁其他模組 CSS 之前載入。 */\n"
            "@media (max-width: 760px) {\n"
            "  .b { color: blue; }\n"
            "}\n"
            ".c {\n  margin: 0;\n}\n"
            ".d { padding: 0; }\n"
            ".g { width: 0; }\n"
            "@media (max-width: 760px) {\n"
            "  .f { color: green; }\n"
            "}\n"))

    def test_merged_order_is_a_subsequence_of_the_base_app_css(self):
        merged = self.selectors(self.merge(MODULE, {".c", ".e", ".f"}))
        base = self.selectors(BASE)
        self.assertEqual(merged, [selector for selector in base if selector in {".b", ".c", ".d", ".e", ".f"}])

    def test_existing_rules_keep_their_text_and_wrapping(self):
        merged = self.merge(MODULE, {".a"})
        self.assertEqual(self.selectors(merged), [".a", ".b", ".d"])
        self.assertIn("@media (max-width: 760px) {\n  .b { color: blue; }\n}\n.d { padding: 0; }\n", merged)

    def test_module_rule_missing_from_base_stops(self):
        with self.assertRaises(SystemExit):
            self.merge(MODULE + ".x { color: red; }\n", {".c"})

