"""T-452：訂單列表「查看草稿」改走 ?drafts=1，只展開草稿區、下方訂單照常顯示。

原本寫死 ?status=draft，點了訂單列表變成 0 張（status=draft 是舊狀態，沒有訂單符合）。
同頁「未完成草稿」連結本來就用 ?drafts=1；舊網址 ?status=draft 的處理（開草稿區＋篩選提示）不變。
"""
from datetime import date

from django.test import TestCase
from django.urls import reverse

from sales.models import OrderDraft
from sales.tests import test_command_center


def draft_tab(response):
    # T-453：草稿入口改成頁籤列最後一格「草稿」（取代原「查看草稿」卡片）。
    html = response.content.decode()
    return html.split('<a class="inventory-scope-tab order-scope-tab--drafts', 1)[1].split("</a>", 1)[0]


class OrderListDraftLinkT452Tests(TestCase):
    make_order = test_command_center.CommandCenterTests.make_order

    @classmethod
    def setUpTestData(cls):
        test_command_center.CommandCenterTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.client.force_login(self.user)
        self.make_order(date(2026, 9, 10), status="allocation_pending")
        self.make_order(date(2026, 9, 12), status="completed")
        OrderDraft.objects.create(owner_account=self.user, data={"owner_name": "合成草稿車主"}, created_by=self.user.username)

    def test_view_drafts_button_uses_drafts_param(self):
        response = self.client.get(reverse("order_list"))
        self.assertEqual(response.context["draft_count"], 1)
        tab = draft_tab(response)
        self.assertIn(f'href="{reverse("order_list")}?drafts=1#drafts"', tab)
        self.assertNotIn("status=draft", tab)

    def test_following_view_drafts_keeps_orders_listed(self):
        plain = self.client.get(reverse("order_list"))
        response = self.client.get(reverse("order_list"), {"drafts": "1"})
        self.assertTrue(response.context["show_drafts"])
        self.assertContains(response, "合成草稿車主")
        self.assertGreater(plain.context["page_obj"].paginator.count, 0)
        self.assertEqual(response.context["page_obj"].paginator.count, plain.context["page_obj"].paginator.count)
        self.assertNotContains(response, "狀態「草稿」")
