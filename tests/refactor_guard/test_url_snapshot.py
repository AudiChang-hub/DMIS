"""URL 快照：目前的 URL 必須和 tools/refactor_guard/url_snapshot.json 完全相同，且每個名稱都登記在權限 registry。

需要 Django（CI「Django 品質檢查」job 執行），不連資料庫。
有意新增、刪除或改 URL 時：執行 `python tools/refactor_guard/url_snapshot.py write` 重產快照，並在 commit 說明原因。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "refactor_guard"))
import url_snapshot  # noqa: E402


def setUpModule():
    url_snapshot.setup_django()


class AllowedMethodsTests(unittest.TestCase):
    def test_function_view_decorators(self):
        from django.contrib.auth.decorators import login_required
        from django.views.decorators.http import require_GET, require_http_methods, require_POST, require_safe

        def view(request):
            return None

        cases = [
            (view, ["ANY"]),
            (login_required(view), ["ANY"]),
            (require_POST(view), ["POST"]),
            (require_GET(view), ["GET"]),
            (require_safe(view), ["GET", "HEAD"]),
            (login_required(require_http_methods(["GET", "POST"])(view)), ["GET", "POST"]),
            (require_http_methods(["GET", "POST"])(require_POST(view)), ["POST"]),
        ]
        for callback, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(url_snapshot.allowed_methods(callback), expected)

    def test_wrapper_without_functools_wraps_is_followed_through_closure(self):
        from django.views.decorators.http import require_POST

        def plain_decorator(func):
            def inner(request):
                return func(request)
            return inner

        self.assertEqual(url_snapshot.allowed_methods(plain_decorator(require_POST(lambda request: None))), ["POST"])

    def test_class_based_views(self):
        from django.views import View
        from django.views.generic import RedirectView

        class OnlyPost(View):
            def post(self, request):
                return None

        self.assertEqual(url_snapshot.allowed_methods(OnlyPost.as_view()), ["OPTIONS", "POST"])
        self.assertIn("HEAD", url_snapshot.allowed_methods(RedirectView.as_view(url="/")))


class DiffTests(unittest.TestCase):
    ROW = {"name": "a", "pattern": "a/", "methods": ["GET"]}

    def test_identical_lists_have_no_diff(self):
        self.assertEqual(url_snapshot.diff([self.ROW], [dict(self.ROW)]), [])

    def test_added_removed_and_changed_are_reported(self):
        changed = dict(self.ROW, methods=["POST"])
        self.assertTrue(url_snapshot.diff([self.ROW], [])[0].startswith("- 消失：a"))
        self.assertTrue(url_snapshot.diff([], [self.ROW])[0].startswith("+ 新增：a"))
        self.assertIn("methods", url_snapshot.diff([self.ROW], [changed])[0])
        renamed = dict(self.ROW, pattern="b/")
        self.assertEqual(len(url_snapshot.diff([self.ROW], [renamed])), 2)

    def test_redirect_alias_uses_target_for_registry(self):
        self.assertEqual(url_snapshot.registry_name({"name": None, "pattern": "x/", "redirect_to": "inventory_list"}),
                         "inventory_list")


class SnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = url_snapshot.collect()

    def test_urls_match_snapshot(self):
        problems = url_snapshot.diff(url_snapshot.load(), self.rows)
        self.assertEqual(problems, [], "URL 與快照不同；有意變更請重產快照並在 commit 說明：\n" + "\n".join(problems))

    def test_every_url_is_registered_for_access_control(self):
        self.assertEqual(url_snapshot.unregistered(self.rows), [])

    def test_snapshot_file_is_consistent(self):
        import json
        payload = json.loads(url_snapshot.SNAPSHOT.read_text(encoding="utf-8"))
        self.assertEqual(payload["count"], len(payload["urls"]))
        keys = [(r["name"] or "", r["pattern"]) for r in payload["urls"]]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(keys), len(set(keys)))


if __name__ == "__main__":
    unittest.main()
