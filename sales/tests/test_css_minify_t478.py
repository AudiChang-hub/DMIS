"""T-478 方案 C：發布時去掉自家 CSS 的註解與多餘空白，規則內容不變。

瀏覽器解析後逐條相同的檢查在 tools/ui_audit/css_minify_check.py（CI 瀏覽器檢查 job）；這裡測縮小規則與儲存層。
"""
import hashlib
import importlib.util
import json
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management import call_command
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

    def test_media_query_blocks(self):
        source = "@media (max-width: 640px) {\n  /* 手機 */\n  .a {\n    color: red;\n  }\n}\n"
        self.assertEqual(minify_css(source), "@media (max-width: 640px) {\n.a {\ncolor: red;\n}\n}\n")
        # 註解一側是 { 時可拿；兩側緊貼記號（and/**/(）就保留
        self.assertEqual(minify_css("@media screen and (min-width:1px)/**/{.a{x:y}}\n"),
                         "@media screen and (min-width:1px){.a{x:y}}\n")
        self.assertEqual(minify_css("@media screen and/**/(min-width:1px){.a{x:y}}\n"),
                         "@media screen and/**/(min-width:1px){.a{x:y}}\n")

    def test_calc_keeps_operator_whitespace(self):
        source = ".a {\n  width: calc(100% - 2 * var(--gap));\n  height: calc(1px\n      + 2px);\n  top: calc(1px/**/- 2px);\n}\n"
        self.assertEqual(minify_css(source),
                         ".a {\nwidth: calc(100% - 2 * var(--gap));\nheight: calc(1px\n+ 2px);\ntop: calc(1px/**/- 2px);\n}\n")

    def test_important(self):
        source = ".a { color: red !important; margin: 0 ! important; }\n"
        self.assertEqual(minify_css(source), source)
        self.assertEqual(minify_css(".a {\n  color: red /* 強制 */ !important;\n  top: 0\n    !important;\n}\n"),
                         ".a {\ncolor: red  !important;\ntop: 0\n!important;\n}\n")

    def test_custom_properties_keep_inline_whitespace(self):
        source = ".a {\n  --shadow: 0 1px 2px rgba(0,0,0,.1),\n      0 2px 4px red;\n  --sp:  a   b ;\n  --empty: ;\n}\n"
        self.assertEqual(minify_css(source),
                         ".a {\n--shadow: 0 1px 2px rgba(0,0,0,.1),\n0 2px 4px red;\n--sp:  a   b ;\n--empty: ;\n}\n")

    def test_content_strings_with_escaped_quotes_and_line_continuation(self):
        source = (
            '.a::before { content: "say \\"hi\\" /* 不是註解 */"; }\n'
            ".b::after { content: 'it\\'s  /**/ ok'; }\n"
            '.c::after { content: "line one \\\n      line two"; }\n'
        )
        self.assertEqual(minify_css(source), source)

    def test_escaped_comma_before_comment_is_not_a_separator(self):
        # \, 是選擇器的一部分，不是分隔符號；拿掉註解會讓 .a\,b 變成另一個選擇器
        self.assertEqual(minify_css(".a\\,/**/b { color: red; }\n"), ".a\\,/**/b { color: red; }\n")
        self.assertEqual(minify_css(".a\\;/**/b { color: red; }\n"), ".a\\;/**/b { color: red; }\n")
        self.assertEqual(minify_css(".a\\{/**/b { color: red; }\n"), ".a\\{/**/b { color: red; }\n")

    def test_escaped_space_before_newline_is_kept(self):
        self.assertEqual(minify_css(".a\\ \n  .b { color: red; }\n"), ".a\\ \n.b { color: red; }\n")
        self.assertEqual(minify_css(".a\\ \n{ color: red; }\n"), ".a\\ \n{ color: red; }\n")
        # 跳脫的空白後面接註解再換行：註解可拿（後面是空白），跳脫的空白本身不能被當成行尾空白去掉
        self.assertEqual(minify_css(".a\\ /* c */\n.b { color: red; }\n"), ".a\\ \n.b { color: red; }\n")
        # hex 跳脫吃掉後面一格空白；剩下的換行是子孫選擇器，不可一起縮掉
        self.assertEqual(minify_css(".\\31 \n\n  .b { color: red; }\n"), ".\\31 \n.b { color: red; }\n")
        self.assertEqual(minify_css(".\\31\n\n  .b { color: red; }\n"), ".\\31\n\n.b { color: red; }\n")

    def test_only_css_whitespace_is_collapsed(self):
        #  、　 不是 CSS 空白（是識別字字元），不可縮掉或當成行尾空白去掉
        self.assertEqual(minify_css(".a {\n  color: red;\n}\n"), ".a {\n  color: red;\n}\n")
        self.assertEqual(minify_css(".x \n  .y{}\n"), ".x \n.y{}\n")
        self.assertEqual(minify_css(".x\n　\n.y{}\n"), ".x\n　\n.y{}\n")
        self.assertEqual(minify_css(".a {\tcolor:\fred; }\n"), ".a {\tcolor:\fred; }\n")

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

    def test_hashed_name_is_md5_of_minified_content(self):
        """雜湊檔名要跟發布出去的（縮小後）內容一致；只改縮小邏輯時檔名也要跟著變，長快取才不會拿到舊內容。"""
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as root:
            files = {
                "css/a.css": "/* 標題 */\n.a {\n    color: red; /* 說明 */\n}\n\n.b { background: url(b.css); }\n",
                "css/b.css": "/* 只有註解不同 */\n.b {\n  color: blue;\n}\n",
                "admin/css/x.css": "/* 第三方 */\n.x {\n  color: red;\n}\n",
            }
            for name, text in files.items():
                path = Path(source) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode("utf-8"))
            storages = {
                "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                "staticfiles": {"BACKEND": "config.storage.MinifiedCompressedManifestStaticFilesStorage"},
            }
            with override_settings(STATIC_ROOT=root, STATICFILES_DIRS=[source], STORAGES=storages,
                                   STATICFILES_FINDERS=["django.contrib.staticfiles.finders.FileSystemFinder"]):
                call_command("collectstatic", interactive=False, verbosity=0)
            manifest = json.loads((Path(root) / "staticfiles.json").read_text(encoding="utf-8"))["paths"]
            for name in files:
                with self.subTest(name):
                    hashed = manifest[name]
                    content = (Path(root) / hashed).read_bytes()
                    self.assertEqual(hashed.rsplit(".", 2)[1], hashlib.md5(content).hexdigest()[:12])
                    self.assertEqual(should_minify(name), b"/*" not in content)
            # 原始內容的雜湊不可再拿來當檔名
            original = files["css/b.css"].encode("utf-8")
            self.assertNotEqual(manifest["css/b.css"].rsplit(".", 2)[1], hashlib.md5(original).hexdigest()[:12])
            # a.css 裡引用 b.css 的網址也改寫成同一個（縮小後內容的）雜湊檔名
            self.assertIn(f'url("{manifest["css/b.css"].split("/")[-1]}")',
                          (Path(root) / manifest["css/a.css"]).read_text(encoding="utf-8"))

    def test_file_hash_uses_minified_content_for_project_css_only(self):
        storage = MinifiedCompressedManifestStaticFilesStorage(location=tempfile.gettempdir())
        css = b"/* x */\n.a {\n  color: red;\n}\n"
        minified = minify_css(css.decode()).encode()
        self.assertEqual(storage.file_hash("css/a.css", ContentFile(css)), hashlib.md5(minified).hexdigest()[:12])
        self.assertEqual(storage.file_hash("admin/css/a.css", ContentFile(css)), hashlib.md5(css).hexdigest()[:12])
        self.assertIsNone(storage.file_hash("css/a.css", None))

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
