"""T-480 Q5：全部訂單用關鍵字搜尋 0 張時，空狀態要說是搜尋條件造成的，並給清除入口。

原本 list_filtered 不含關鍵字 q：手機卡片顯示「尚無訂單／建立第一張訂單後會顯示在這裡」，電腦版表格只有一行小字，
看起來像系統裡沒有訂單。
"""
import re
from datetime import date

from django.test import TestCase
from django.urls import reverse

from sales.tests import test_command_center
from sales.tests.test_order_list_status_filter_t449 import results


class OrderListSearchEmptyT480Tests(TestCase):
    make_order = test_command_center.CommandCenterTests.make_order

    @classmethod
    def setUpTestData(cls):
        test_command_center.CommandCenterTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.client.force_login(self.user)
        self.make_order(date(2026, 9, 10), status="allocation_pending")

    def test_search_without_results_explains_search_and_offers_clear(self):
        response = self.client.get(reverse("order_list"), {"q": "ZZZ不存在999"})
        self.assertEqual(response.context["page_obj"].paginator.count, 0)
        block = results(response)
        self.assertNotIn("建立第一張訂單後會顯示在這裡", block)
        # 電腦版表格與手機版卡片兩處都要有清除入口。
        clear = re.findall(rf'href="{re.escape(reverse("order_list"))}"[^>]*>清除(?:所有)?篩選</a>', block)
        self.assertEqual(len(clear), 2, block)
