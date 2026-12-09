"""T-478 方案 C：發布時去掉自家 CSS 的註解與多餘空白，規則內容不變。

瀏覽器解析後逐條相同的檢查在 tools/ui_audit/css_minify_check.py（CI 瀏覽器檢查 job）；這裡測縮小規則與儲存層。
"""
import importlib.util
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, override_settings

from config.css_minify import minify_css
from config.storage import MinifiedCompressedManifestStaticFilesStorage, should_minify

CSS_DIR = Path(settings.BASE_DIR) / "static" / "css"


class MinifyCssTests(SimpleTestCase):
    def test_removes_comments_and_blank_lines(self):
        source = "/* 標題 */\r\n.a {\r\n  color: red; /* 說明 */\r\n\r\n  margin: 0;\r\n}\r\n\r\n/* 結尾 */\r\n"
        self.assertEqual(minify_css(source), ".a {\ncolor: red;\nmargin: 0;\n}\n")

    def test_keeps_strings_and_unquoted_urls_untouched(self):
        source = '.a::before { content: "/* 不是註解 */"; }\n.b { background: url(data:x/*y*/z); }\n.c::after { content: \'a  b\'; }\n'
        result = minify_css(source)
        self.assertIn('content: "/* 不是註解 */";', result)
        self.assertIn("url(data:x/*y*/z)", result)
        self.assertIn("content: 'a  b';", result)

    def test_keeps_comment_between_two_tokens(self):
        # 拿掉會讓兩個記號黏在一起（1px2px），所以原樣保留
        self.assertIn("1px/**/2px", minify_css(".a { margin: 1px/**/2px; }\n"))
        self.assertEqual(minify_css(".a { margin: 1px /**/2px; }\n"), ".a { margin: 1px 2px; }\n")

    def test_keeps_whitespace_inside_a_line(self):
        source = ".a .b > .c { box-shadow: 0 0 0 1px var(--line), 0 2px 4px rgba(0, 0, 0, .1); }\n"
        self.assertEqual(minify_css(source), source)

    def test_is_idempotent_and_shrinks_project_css(self):
        for path in sorted(CSS_DIR.glob("*.css")):
            with self.subTest(path.name):
                source = path.read_text(encoding="utf-8")
                once = minify_css(source)
                self.assertEqual(minify_css(once), once)
                self.assertLessEqual(len(once.encode()), len(source.replace("\r\n", "\n").encode()))
        app = (CSS_DIR / "app.css").read_text(encoding="utf-8")
        self.assertNotIn("/*", minify_css(app))


class MinifiedStorageTests(SimpleTestCase):
    def test_only_project_css_is_minified(self):
        self.assertTrue(should_minify("css/app.css"))
        self.assertTrue(should_minify("css/app.0123456789ab.css"))
        self.assertTrue(should_minify("css\\order-list.css"))
        self.assertFalse(should_minify("admin/css/base.css"))
        self.assertFalse(should_minify("js/app.js"))

    def test_save_writes_minified_css_and_leaves_other_files(self):
        with tempfile.TemporaryDirectory() as root, override_settings(STATIC_ROOT=root):
            storage = MinifiedCompressedManifestStaticFilesStorage(location=root)
            css = "/* 註解 */\n.a {\n  color: red;\n}\n"
            storage._save("css/x.css", ContentFile(css.encode()))
            storage._save("admin/css/x.css", ContentFile(css.encode()))
            self.assertEqual((Path(root) / "css" / "x.css").read_text(encoding="utf-8"), ".a {\ncolor: red;\n}\n")
            self.assertEqual((Path(root) / "admin" / "css" / "x.css").read_text(encoding="utf-8"), css)

    def test_production_uses_minified_storage(self):
        source = (Path(settings.BASE_DIR) / "config" / "settings.py").read_text(encoding="utf-8")
        self.assertIn('"config.storage.MinifiedCompressedManifestStaticFilesStorage"', source)


def _load_check_tool():
    path = Path(settings.BASE_DIR) / "tools" / "ui_audit" / "css_minify_check.py"
    spec = importlib.util.spec_from_file_location("css_minify_check_t478", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CssMinifyCheckToolTests(SimpleTestCase):
    """CI 比對工具的比較邏輯（不需瀏覽器）：宣告要真的比、空白只放寬「長短」。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tool = _load_check_tool()

    def test_normalize_ws_only_collapses_whitespace_runs_outside_strings(self):
        normalize = self.tool.normalize_ws
        self.assertEqual(normalize("a,\n    b"), normalize("a,\nb"))
        self.assertEqual(normalize("a \t\f\r\n b"), "a b")
        self.assertNotEqual(normalize("1px 2px"), normalize("1px2px"))
        self.assertNotEqual(normalize('"a  b"'), normalize('"a b"'))
        self.assertNotEqual(normalize("'x\\'  y'"), normalize("'x\\' y'"))
        #   不是 CSS 空白，不可被縮掉
        self.assertNotEqual(normalize("a b"), normalize("a b"))
        # hex 跳脫後的一格空白屬於跳脫本身，後面還有空白時是另一個記號
        self.assertNotEqual(normalize("\\31  .b"), normalize("\\31 .b"))
        self.assertEqual(normalize("\\31 \n  .b"), "\\31  .b")

    def test_compare_rules_reports_declaration_and_structure_differences(self):
        compare = self.tool.compare_rules
        rule = [0, "CSSStyleRule", ".a", "color: red;"]
        self.assertEqual(compare([rule], [list(rule)]), (1, 0, []))
        self.assertEqual(len(compare([rule], [[0, "CSSStyleRule", ".a", "color: blue;"]])[2]), 1)
        self.assertEqual(len(compare([rule], [[1, "CSSStyleRule", ".a", "color: red;"]])[2]), 1)
        self.assertEqual(len(compare([rule], [rule, rule])[2]), 1)
        spaced = [0, "CSSStyleRule", ".a", "transition: a var(--x),\n    b;"]
        tight = [0, "CSSStyleRule", ".a", "transition: a var(--x),\nb;"]
        self.assertEqual(compare([spaced], [tight]), (0, 1, []))

    def test_self_check_pairs_cover_required_cases(self):
        lefts = " ".join(left for left, _ in self.tool.MUST_DIFFER)
        for needle in ("color:red", "@media", "@supports", "@layer", "@keyframes", "--x:", "!important", "calc(", "content:"):
            with self.subTest(needle):
                self.assertIn(needle, lefts + " ".join(right for _, right in self.tool.MUST_DIFFER))
        self.assertIn((".a{color:red}", ".a{color:blue}"), self.tool.MUST_DIFFER)
