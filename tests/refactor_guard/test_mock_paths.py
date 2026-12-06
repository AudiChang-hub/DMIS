"""tools/refactor_guard/mock_paths.py 的測試：只用記憶體裡的假原始碼。"""
import sys
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "refactor_guard"))
from ast_equiv import Tree  # noqa: E402
from mock_paths import check_target, patch_targets, scan  # noqa: E402

BASE = {
    "app/__init__.py": "",
    "app/views.py": "from django.shortcuts import render\nfrom app.services import notify\n\n\ndef helper():\n    pass\n\nLIMIT = 3\n",
    "app/services.py": "def notify():\n    pass\n",
}
# helper 搬到 app/inventory_views.py；views 為了其他呼叫端仍 import 它。
HEAD = {
    "app/__init__.py": "",
    "app/views.py": "from django.shortcuts import render\nfrom app.services import notify\nfrom app.inventory_views import helper\n",
    "app/inventory_views.py": "def helper():\n    pass\n\nLIMIT = 3\n",
    "app/services.py": "def notify():\n    pass\n",
}


class PatchTargetTests(unittest.TestCase):
    def test_collects_string_targets_from_all_patch_forms(self):
        source = textwrap.dedent('''
            from unittest import mock
            from unittest.mock import patch, patch as p2

            @patch("app.views.helper")
            def test_a(self, m):
                with mock.patch("app.views.render"), p2("app.views.notify"):
                    pass
                with patch.dict("app.views.SETTINGS", {}), patch.multiple("app.views", LIMIT=1, create=True):
                    pass
                with patch.object(object(), "name"), patch(f"app.views.{x}"):
                    pass
        ''')
        self.assertEqual([t for _, t in patch_targets(source)], [
            "app.views.helper", "app.views.render", "app.views.notify", "app.views.SETTINGS", "app.views.LIMIT"])


class CheckTargetTests(unittest.TestCase):
    def setUp(self):
        self.base, self.head = Tree(BASE.get), Tree(HEAD.get)

    def test_missing_name_fails_even_without_base(self):
        self.assertIn("已經沒有 LIMIT", check_target(self.head, None, "app.views.LIMIT"))

    def test_moved_definition_still_imported_fails_with_base(self):
        self.assertIsNone(check_target(self.head, None, "app.views.helper"))
        self.assertIn("已搬走", check_target(self.head, self.base, "app.views.helper"))

    def test_patching_where_used_is_allowed(self):
        # views 一直都是 import notify／render，patch 在使用端是正確寫法。
        for target in ("app.views.notify", "app.views.render", "app.inventory_views.helper", "app.services.notify.__name__"):
            with self.subTest(target=target):
                self.assertIsNone(check_target(self.head, self.base, target))

    def test_external_modules_are_skipped(self):
        self.assertIsNone(check_target(self.head, self.base, "django.utils.timezone.now"))

    def test_submodule_target_is_allowed(self):
        self.assertIsNone(check_target(self.head, self.base, "app.services"))

    def test_scan_reports_file_and_line(self):
        files = {"app/tests/test_x.py": 'from unittest.mock import patch\n\n\n@patch("app.views.helper")\ndef t():\n    pass\n'}
        count, problems = scan(files, self.head, self.base, files.get)
        self.assertEqual(count, 1)
        self.assertTrue(problems[0].startswith('app/tests/test_x.py:4 patch("app.views.helper")'), problems)


if __name__ == "__main__":
    unittest.main()
