"""T-460（使用者選 A）：全部訂單的「草稿」改成真正的頁籤。

店員回報「點草稿沒反應」：草稿頁籤原本是整頁連結 ?drafts=1#drafts，只在頁籤列「上方」打開草稿區，
頁籤下方仍是訂單列表，「進行中」和「草稿」同時顯示選取；#drafts 沒有 scroll-margin-top，標題被頂欄蓋住；
drafts=1 還被當成篩選，出現「已套用篩選條件」。
改成：點「草稿」時頁籤下方的列表區換成草稿清單，只有草稿頁籤是選取狀態；切回其他頁籤就換回訂單列表。
"""
import re
from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import OrderAccountProfile, OrderDraft
from sales.tests import test_command_center

STATIC = Path(settings.BASE_DIR) / "static"


def tabs_nav(html):
    return html.split('<nav class="inventory-scope-tabs order-scope-tabs"', 1)[1].split("</nav>", 1)[0]


def draft_tab(html):
    match = re.search(r'<a class="inventory-scope-tab order-scope-tab--drafts[^"]*"[^>]*>.*?</a>', tabs_nav(html), re.S)
    return match.group(0) if match else ""


def results(html):
    return html.split('<div class="order-results" data-order-results>', 1)[1].split('<dialog class="order-overview-dialog"', 1)[0]


def make_clerk(username):
    """非 admin、order_scope=all 的店員，訂單與建立訂單兩個畫面都可操作。"""
    user = get_user_model().objects.create_user(username, password="Test-Only-123")
    UserAccessState.objects.create(user=user, configured=True)
    for key in ("orders", "order_intake"):
        ScreenAccessGrant.objects.create(user=user, screen_key=key, view=True, operate=True)
    OrderAccountProfile.objects.create(user=user, order_scope="all")
    return user


class OrderListDraftsTabT460Tests(TestCase):
    make_order = test_command_center.CommandCenterTests.make_order

    @classmethod
    def setUpTestData(cls):
        test_command_center.CommandCenterTests.setUpTestData.__func__(cls)
        cls.clerk_a = make_clerk("t460-clerk-a")
        cls.clerk_b = make_clerk("t460-clerk-b")

    def setUp(self):
        self.make_order(date(2026, 9, 10), status="allocation_pending")
        self.make_order(date(2026, 9, 12), status="completed")
        # 店員 A 建立的接待草稿：店員 B 不是建立人，列上只有「由草稿建立人接續填寫」。
        OrderDraft.objects.create(owner_account=self.clerk_a, data={"_reception": True}, created_by=self.clerk_a.username)
        self.client.force_login(self.clerk_b)

    def get(self, **params):
        response = self.client.get(reverse("order_list"), params)
        self.assertEqual(response.status_code, 200)
        return response, response.content.decode()

    # 共同（A、B 兩案都適用）
    def test_drafts_heading_not_hidden_under_sticky_header(self):
        css = (STATIC / "css" / "order-list.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"#drafts[^{]*\{[^}]*scroll-margin-top:[^}]*--app-header-height",
                         "首頁等處的 ?drafts=1#drafts 落點不能被頂欄蓋住草稿標題")

    def test_drafts_param_is_not_an_order_filter(self):
        response, html = self.get(drafts="1")
        self.assertFalse(response.context["list_filtered"])
        self.assertNotIn("已套用篩選條件", html)
        self.assertNotIn("清除所有篩選", html)

    # A 案
    def test_drafts_tab_is_the_only_current_tab(self):
        for params in ({"drafts": "1"}, {"drafts": "1", "tab": "closed"}):
            response, html = self.get(**params)
            nav = tabs_nav(html)
            tab = draft_tab(html)
            self.assertIn("order-scope-tab--drafts is-active", tab, params)
            self.assertIn('aria-current="page"', tab, params)
            self.assertEqual(nav.count('aria-current="page"'), 1, params)
            self.assertEqual(nav.count("is-active"), 1, params)
            self.assertFalse(any(item["active"] for item in response.context["order_tabs"]), params)

    def test_drafts_list_replaces_order_list_in_results_region(self):
        _response, html = self.get(drafts="1")
        region = results(html)
        before_region = html.split('<div class="order-results" data-order-results>', 1)[0]
        self.assertNotIn('id="drafts"', before_region, "草稿區不再放在頁籤列上方")
        self.assertIn('id="drafts"', region)
        self.assertIn("未完成草稿", region)
        self.assertIn("尚未填寫車主", region)
        self.assertIn("由草稿建立人接續填寫", region)
        self.assertNotRegex(region, r"共 \d+ 張訂單", "草稿頁籤選取時，列表區不再列訂單")
        self.assertNotIn("訂單分頁", region)

    def test_order_tab_urls_drop_drafts(self):
        response, html = self.get(drafts="1", draft_page="2", q="合成")
        for item in response.context["order_tabs"]:
            self.assertNotIn("drafts=", item["url"], item["key"])
            self.assertNotIn("draft_page=", item["url"], item["key"])
            self.assertIn("q=", item["url"], item["key"])
        self.assertNotIn("drafts=1&amp;tab=", tabs_nav(html))

    def test_drafts_tab_url_keeps_query_and_drops_tab_page_status(self):
        _response, html = self.get(tab="closed", q="合成", page="2", status="completed", draft_page="3")
        href = re.search(r'href="([^"]+)"', draft_tab(html)).group(1).replace("&amp;", "&")
        path, _, query = href.partition("?")
        self.assertEqual(path, reverse("order_list"))
        self.assertNotIn("#", href)
        params = dict(pair.split("=", 1) for pair in query.split("&"))
        self.assertEqual(params.get("drafts"), "1")
        self.assertIn("q", params)
        for dropped in ("tab", "page", "status", "draft_page"):
            self.assertNotIn(dropped, params, dropped)

    def test_order_tabs_unchanged_without_drafts(self):
        response, html = self.get(tab="closed")
        self.assertEqual([item["key"] for item in response.context["order_tabs"] if item["active"]], ["closed"])
        self.assertNotIn("aria-current", draft_tab(html))
        self.assertNotIn('id="drafts"', html)
        self.assertRegex(results(html), r"共 \d+ 張訂單")
