"""tools/refactor_guard/ast_equiv.py 的測試：只用記憶體裡的假原始碼，不碰 git。"""
import sys
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "refactor_guard"))
from ast_equiv import Tree, compare, free_names, module_name  # noqa: E402

HELPER = """
from django.shortcuts import render


def _money(value):
    return f"{value:,.0f}"
"""


def tree(files):
    files = {path: textwrap.dedent(src) for path, src in files.items()}
    return Tree(files.get)


def run(base_files, head_files, modules=("app.a", "app.b")):
    shared = {"app/__init__.py": ""}
    return compare(tree({**shared, **base_files}), tree({**shared, **head_files}), set(modules))


class AstEquivTests(unittest.TestCase):
    def test_pure_move_with_same_imports_passes(self):
        base = {"app/a.py": HELPER + "\n\ndef page(request):\n    return render(request, _money(1))\n"}
        head = {"app/a.py": HELPER, "app/b.py": "from django.shortcuts import render\n\nfrom .a import _money\n\n\n"
                "def page(request):\n    return render(request, _money(1))\n"}
        report = run(base, head)
        self.assertEqual(report.moved, [("page", "app.a", "app.b")])
        self.assertFalse(report.failed(), report.lines())

    def test_body_change_is_content_diff(self):
        base = {"app/a.py": "def page(request):\n    return 1\n"}
        head = {"app/a.py": "", "app/b.py": "def page(request):\n    return 2\n"}
        report = run(base, head)
        self.assertEqual(report.content_diffs, [("page", "app.a", "app.b")])
        self.assertTrue(report.failed())

    def test_decorator_and_docstring_count_as_content(self):
        base = {"app/a.py": "from x import deco\n\n@deco\ndef page(request):\n    '''舊說明'''\n"}
        head = {"app/a.py": "", "app/b.py": "from x import deco\n\ndef page(request):\n    '''舊說明'''\n"}
        self.assertEqual(len(run(base, head).content_diffs), 1)

    def test_line_numbers_and_blank_lines_do_not_matter(self):
        base = {"app/a.py": "def page(request):\n    return 1\n"}
        head = {"app/a.py": "", "app/b.py": "\n\n\n# 搬過來\ndef page(request):\n\n    return 1\n"}
        self.assertFalse(run(base, head).failed())

    def test_same_name_helper_with_different_body_is_binding_diff(self):
        # 舊檔與新檔各有一個 _money，搬過去的函式會改呼叫新檔那個。
        base = {"app/a.py": HELPER + "\n\ndef page(request):\n    return _money(1)\n"}
        head = {"app/a.py": HELPER, "app/b.py": "def _money(value):\n    return str(value)\n\n\n"
                "def page(request):\n    return _money(1)\n"}
        report = run(base, head)
        self.assertEqual(report.moved, [("page", "app.a", "app.b")])
        self.assertEqual([d[3] for d in report.binding_diffs], ["_money"])
        self.assertTrue(report.failed())

    def test_helper_moved_together_is_same_binding(self):
        base = {"app/a.py": HELPER + "\n\ndef page(request):\n    return _money(1)\n"}
        head = {"app/a.py": "from django.shortcuts import render\n",
                "app/b.py": "def _money(value):\n    return f\"{value:,.0f}\"\n\n\ndef page(request):\n    return _money(1)\n"}
        report = run(base, head)
        self.assertEqual(sorted(m[0] for m in report.moved), ["_money", "page"])
        self.assertFalse(report.failed(), report.lines())

    def test_missing_import_in_new_module_is_binding_diff(self):
        base = {"app/a.py": "from django.shortcuts import render\n\n\ndef page(request):\n    return render(request)\n"}
        head = {"app/a.py": "", "app/b.py": "def page(request):\n    return render(request)\n"}
        report = run(base, head)
        self.assertEqual(report.binding_diffs[0][3:], ("render", ("ref", "django.shortcuts", "render"), ("unbound", "render")))

    def test_import_through_reexport_resolves_to_same_definition(self):
        base = {"app/a.py": "from app.models import Order\n\n\ndef page(request):\n    return Order\n",
                "app/models.py": "class Order:\n    pass\n"}
        head = {"app/a.py": "", "app/b.py": "from .shim import Order\n\n\ndef page(request):\n    return Order\n",
                "app/models.py": "class Order:\n    pass\n", "app/shim.py": "from .models import Order\n"}
        self.assertFalse(run(base, head).failed())

    def test_builtins_and_locals_are_not_reported(self):
        base = {"app/a.py": "def page(request, rows):\n    total = len(rows)\n    return [r for r in rows if total]\n"}
        head = {"app/a.py": "", "app/b.py": "def page(request, rows):\n    total = len(rows)\n    return [r for r in rows if total]\n"}
        self.assertFalse(run(base, head).failed())

    def test_change_in_place_is_reported(self):
        base = {"app/a.py": "def page(request):\n    return 1\n"}
        head = {"app/a.py": "def page(request):\n    return 2\n"}
        report = run(base, head)
        self.assertEqual(report.modified_in_place, [("page", "app.a")])
        self.assertTrue(report.failed())

    def test_import_and_urlpatterns_changes_in_place_are_allowed(self):
        base = {"app/a.py": "from .b import x\nurlpatterns = [x]\n\ndef page():\n    pass\n"}
        head = {"app/a.py": "from .c import x\nurlpatterns = [x, x]\n\ndef page():\n    pass\n"}
        self.assertFalse(run(base, head).failed())

    def test_removed_and_added_fail_unless_allowed(self):
        report = run({"app/a.py": "def old():\n    pass\n"}, {"app/a.py": "", "app/b.py": "def new():\n    pass\n"})
        self.assertEqual((report.removed, report.added), ([("old", "app.a")], [("new", "app.b")]))
        self.assertTrue(report.failed())
        self.assertFalse(report.failed(allow_removed=True, allow_added=True))

    def test_same_name_in_two_new_files_pairs_with_identical_one(self):
        base = {"app/a.py": "def page():\n    return 1\n"}
        head = {"app/a.py": "", "app/b.py": "def page():\n    return 2\n", "app/c.py": "def page():\n    return 1\n"}
        report = run(base, head, ("app.a", "app.b", "app.c"))
        self.assertEqual(report.moved, [("page", "app.a", "app.c")])
        self.assertEqual(report.added, [("page", "app.b")])

    def test_moved_constant_is_compared(self):
        base = {"app/a.py": "LIMIT = 50\n"}
        head = {"app/a.py": "", "app/b.py": "LIMIT = 30\n"}
        self.assertEqual(run(base, head).const_diffs, [("LIMIT", "app.a", "app.b")])

    def test_summary_line_counts(self):
        base = {"app/a.py": "def page():\n    return 1\n"}
        head = {"app/a.py": "", "app/b.py": "def page():\n    return 1\n"}
        self.assertTrue(run(base, head).lines()[0].startswith("搬移 1 個、內容差異 0 個"))

    def test_helpers(self):
        self.assertEqual(module_name("sales/views.py"), "sales.views")
        self.assertEqual(module_name("sales/reporting/__init__.py"), "sales.reporting")
        import ast
        node = ast.parse("def f(a, *, b=C):\n    x = g(a)\n    def h():\n        pass\n    return x, h, D\n").body[0]
        self.assertEqual(free_names(node), {"C", "g", "D"})


if __name__ == "__main__":
    unittest.main()
