"""T-462：權限頁分頁拿掉「01～04」編號，焦點框改用全站的 --focus-ring；使用說明同步拿掉編號。"""
import re
from pathlib import Path

from django.test import SimpleTestCase, TestCase

from sales.permission_workspace import workspace_url
from sales.tests import test_customer_order_access as fixtures
from sales.tests.test_ui_audit_baseline_t440 import THEMES, contrast, resolve, theme_tokens

CSS_PATH = "static/css/permission-workspace.css"
TAB_LABELS = ["帳號資料", "畫面與操作", "訂單範圍", "指定訂單"]


def read(path):
    return Path(path).read_text(encoding="utf-8")


class PermissionTabsTests(TestCase):
    setUpTestData = classmethod(fixtures.CustomerOrderAccessTests.setUpTestData.__func__)

    def setUp(self):
        self.client.force_login(self.admin)

    def test_tabs_show_plain_labels_without_numbers(self):
        # 四個分頁分別走 user_account_form／access/edit／order_account_scope／permissions/orders 四條引用路徑。
        for tab in ("account", "features", "scope", "orders"):
            with self.subTest(tab=tab):
                response = self.client.get(workspace_url(self.user.pk, tab))
                self.assertEqual(response.status_code, 200)
                html = response.content.decode()
                nav = re.search(r'<nav class="permission-tabs"[^>]*>(.*?)</nav>', html, re.S).group(1)
                links = re.findall(r"<a [^>]*>(.*?)</a>", nav, re.S)
                self.assertEqual([link.strip() for link in links], TAB_LABELS)
                self.assertNotIn("<span", nav)
                self.assertIsNone(re.search(r">\s*0\d\s*<", nav))
                self.assertEqual(nav.count('aria-current="page"'), 1)


class PermissionTabFocusTests(SimpleTestCase):
    def test_tab_focus_uses_site_focus_ring(self):
        css = read(CSS_PATH)
        self.assertIn(".permission-tabs a:focus-visible{outline:3px solid var(--focus-ring);outline-offset:2px}", css)
        self.assertNotIn("var(--accent,var(--focus-ring))", css)
        self.assertNotIn(".permission-tabs a span", css)
        self.assertNotIn(".permission-tabs a[aria-current] span", css)

    def test_tab_focus_ring_contrast_on_tab_bar_in_every_theme(self):
        css = read(CSS_PATH)
        tab_bar = re.search(r"\.permission-tabs\{([^}]+)\}", css).group(1)
        self.assertIn("background:var(--surface)", tab_bar)
        for theme in THEMES:
            with self.subTest(theme=theme):
                tokens = theme_tokens(theme)
                self.assertGreaterEqual(contrast(resolve("var(--focus-ring)", tokens), resolve("var(--surface)", tokens)), 3)

    def test_notice_keeps_accent_border(self):
        css = read(CSS_PATH)
        self.assertIn(".permission-notice{padding:var(--inset-pad);border-left:3px solid var(--accent,var(--amber-strong));", css)
        self.assertIn("--accent:var(--gold)}", css)


class PermissionHelpTextTests(SimpleTestCase):
    def test_help_does_not_cite_tab_numbers(self):
        for path in ("sales/help/articles_manage.py", "docs/USER_MANUAL.md"):
            text = read(path)
            for number, label in zip(("01", "02", "03", "04"), TAB_LABELS):
                with self.subTest(path=path, label=label):
                    self.assertNotIn(f"{number} {label}", text)
        self.assertIn("用「指定訂單」分頁", read("sales/help/articles_manage.py"))
