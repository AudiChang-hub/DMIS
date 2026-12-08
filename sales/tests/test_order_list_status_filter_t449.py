"""T-449（使用者選 B）：全部訂單套用狀態篩選時要看得出來，0 張時說明是篩選造成的。

同事從「查看草稿」（?status=draft）一路回到全部訂單，頁籤和列表全是 0 張、畫面沒有任何篩選提示，以為訂單消失。
status 不在 order_filters.FILTER_KEYS，所以原本不顯示「已套用篩選條件」；空狀態也只寫「尚無訂單」。
"""
from datetime import date

from django.test import TestCase
from django.urls import reverse

from sales.tests import test_command_center


def drilldown(response):
    html = response.content.decode()
    return html.split('<div class="order-drilldown', 1)[1].split("</div>", 1)[0]


def results(response):
    html = response.content.decode()
    return html.split("<div class=\"order-results\" data-order-results>", 1)[1].split('<dialog class="order-overview-dialog"', 1)[0]


class OrderListStatusFilterT449Tests(TestCase):
    make_order = test_command_center.CommandCenterTests.make_order

    @classmethod
    def setUpTestData(cls):
        test_command_center.CommandCenterTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.client.force_login(self.user)
        self.make_order(date(2026, 9, 10), status="allocation_pending")
        self.make_order(date(2026, 9, 12), status="completed")

    def test_status_draft_shows_applied_filter_banner_with_clear_all(self):
        response = self.client.get(reverse("order_list"), {"status": "draft"})
        self.assertEqual(response.context["page_obj"].paginator.count, 0)
        banner = drilldown(response)
        self.assertIn("已套用篩選條件：狀態「草稿」", banner)
        self.assertIn(f'<a class="button ghost small" href="{reverse("order_list")}">清除所有篩選</a>', banner)

    def test_status_draft_empty_state_explains_filter_and_offers_clear(self):
        response = self.client.get(reverse("order_list"), {"status": "draft"})
        block = results(response)
        # 電腦版表格與手機版卡片兩處空狀態都要說明。
        self.assertEqual(block.count("目前套用了狀態「草稿」，這個條件下沒有訂單。"), 2)
        self.assertEqual(block.count(f'href="{reverse("order_list")}" data-empty-clear>清除篩選</a>'), 2)
        self.assertNotIn("建立第一張訂單後會顯示在這裡", block)

    def test_status_with_results_shows_banner_without_empty_note(self):
        response = self.client.get(reverse("order_list"), {"status": "allocation_pending"})
        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertIn("已套用篩選條件：狀態「待配車」", drilldown(response))
        self.assertNotIn("沒有符合的訂單。", results(response))

    def test_status_and_hidden_filter_labels_joined(self):
        response = self.client.get(reverse("order_list"), {"status": "draft", "risk": "outstanding"})
        self.assertIn("已套用篩選條件：狀態「草稿」、收款風險「待收款」", drilldown(response))

    def test_other_filters_empty_state_uses_generic_note(self):
        response = self.client.get(reverse("order_list"), {"date_from": "2000-01-01", "date_to": "2000-01-02"})
        self.assertEqual(response.context["page_obj"].paginator.count, 0)
        block = results(response)
        self.assertEqual(block.count("目前套用的篩選條件下沒有訂單。"), 2)
        self.assertEqual(block.count(f'href="{reverse("order_list")}" data-empty-clear>清除篩選</a>'), 2)

    def test_status_only_banner_follows_mobile_chip_rule(self):
        # 手機版狀態本來就以小標籤列出（order-list-filters.js NAMES 含 status），和其他小標籤條件一樣收起橫幅。
        response = self.client.get(reverse("order_list"), {"status": "draft"})
        self.assertIn('<div class="order-drilldown order-drilldown--chips">', response.content.decode())

    def test_without_filters_unchanged(self):
        response = self.client.get(reverse("order_list"))
        self.assertNotIn("已套用篩選條件", drilldown(response))
        empty_tab = self.client.get(reverse("order_list"), {"tab": "cancelled"})
        self.assertEqual(empty_tab.context["page_obj"].paginator.count, 0)
        block = results(empty_tab)
        self.assertNotIn("沒有符合的訂單。", block)
        self.assertIn("這個頁籤目前沒有訂單", block)
        self.assertIn(">看全部訂單</a>", block)
