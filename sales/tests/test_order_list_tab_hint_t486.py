"""T-486 第 5 項：全部訂單在某個頁籤搜尋 0 筆、其他頁籤有符合時，空狀態直接指出在哪個頁籤；
列表標題下方列出目前生效的搜尋與篩選，附「清除條件」。

使用者在「進行中」搜尋單號，頁籤數字是「全部 1、進行中 0、已結案 1」，列表卻寫「找不到含…的訂單」，以為系統沒資料。
"""
from datetime import date

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.tests import test_command_center
from sales.tests.test_order_list_status_filter_t449 import results


class OrderListTabHintT486Tests(TestCase):
    make_order = test_command_center.CommandCenterTests.make_order

    @classmethod
    def setUpTestData(cls):
        test_command_center.CommandCenterTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.client.force_login(self.user)
        self.closed = self.make_order(date(2026, 9, 10), status="completed")
        type(self.closed).objects.filter(pk=self.closed.pk).update(closed_at=timezone.now())

    def page(self, **params):
        return self.client.get(reverse("order_list"), params)

    def test_search_in_other_tab_points_to_the_tab_with_matches(self):
        response = self.page(tab="open", q=self.closed.number)
        self.assertEqual(response.context["page_obj"].paginator.count, 0)
        block = results(response)
        self.assertNotIn("找不到", block)
        # 電腦版表格與手機卡片兩處都要指路，連結保留搜尋條件。
        self.assertEqual(block.count("這張訂單在「已結案」頁籤"), 2)
        self.assertEqual(block.count("目前看的是「進行中」"), 2)
        link = response.context["other_tab_hits"][0]["url"]
        self.assertIn("tab=closed", link)
        self.assertIn(f"q={self.closed.number}", link)
        self.assertEqual(block.count(f'href="{link}">切到「已結案」</a>'.replace("&", "&amp;")), 2)

    def test_several_tabs_list_counts_and_link_to_all(self):
        self.make_order(date(2026, 9, 12), status="cancelled")
        response = self.page(tab="open", q="戰情合成測試")
        block = results(response)
        self.assertIn("符合的訂單在其他頁籤", block)
        self.assertIn("「已結案」1 筆", block)
        self.assertIn("「已取消」1 筆", block)
        self.assertIn(">看全部頁籤</a>", block)

    def test_no_match_anywhere_keeps_filtered_wording(self):
        block = results(self.page(tab="open", q="ZZZ不存在999"))
        self.assertIn("沒有符合條件的訂單", block)
        self.assertNotIn("切到「", block)
        self.assertNotIn("符合的訂單在其他頁籤", block)

    def test_without_search_tab_empty_wording_unchanged(self):
        block = results(self.page(tab="open"))
        self.assertIn("這個頁籤目前沒有訂單", block)
        self.assertNotIn("order-list-conditions", block)

    def test_conditions_line_lists_search_and_clear_keeps_tab(self):
        block = results(self.page(tab="all", q=self.closed.number))
        self.assertIn('<p class="order-list-conditions">', block)
        self.assertIn(f"搜尋「{self.closed.number}」", block)
        self.assertIn("頁籤數字都是套用後的筆數", block)
        self.assertIn(f'href="{reverse("order_list")}?tab=all" data-order-conditions-clear>清除條件</a>', block)

    def test_conditions_line_lists_status_filter(self):
        block = results(self.page(status="draft"))
        self.assertIn("狀態「草稿」", block.split('<p class="order-list-conditions">', 1)[1].split("</p>", 1)[0])
