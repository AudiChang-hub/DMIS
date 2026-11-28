"""T-353：追蹤頁整頁表格上的「原廠已撥」也要能直接勾（同 T-352 的側邊明細卡片）。

原本表格對「原廠已撥」傳 readonly，框是灰的、勾不了。改成有收支修改權限的人可以勾：勾了就存，
記日期與經手人，可以復原。多選後「登記原廠撥款」、只能看收支的人不能勾都不變。測試資料一律明顯虛構。
"""
import re

from django.contrib.auth import get_user_model
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.tests.test_manufacturer_advance_t334 import AdvanceTestBase


class TrackingTableReimbursedTickTests(AdvanceTestBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        User = get_user_model()
        cls.viewer = User.objects.create_user("viewer353", password="Test-Only-123")
        UserAccessState.objects.create(user=cls.viewer, configured=True)
        for key in ("orders", "work", "dashboard"):
            ScreenAccessGrant.objects.create(user=cls.viewer, screen_key=key, view=True, operate=True)
        ScreenAccessGrant.objects.create(user=cls.viewer, screen_key="order_finance", view=True, operate=False)

    def row(self, item, tab="reimburse"):
        html = self.client.get(reverse("manufacturer_advance_list") + f"?tab={tab}").content.decode()
        self.assertNotIn("advance-cards__item", html)  # 追蹤頁整頁是表格，不是側邊明細的卡片
        match = re.search(rf'<tr class="advance-row[^"]*" data-advance-item="{item.pk}".*?</tr>', html, re.S)
        self.assertIsNotNone(match, "追蹤頁表格找不到這一列")
        return match.group(0)

    @staticmethod
    def check(row, flag):
        return re.search(rf'<label[^>]*data-advance-check="{flag}">\s*<input[^>]*>', row).group(0)

    def test_reimbursed_is_tickable_on_tracking_table(self):
        item = self.add(self.make_order())
        for tab in ("reimburse", "handover"):
            reimbursed = self.check(self.row(item, tab), "reimbursed")
            self.assertNotIn(" disabled", reimbursed, tab)
            self.assertNotIn("is-readonly", reimbursed, tab)
        self.assertEqual(self.toggle(item, "reimbursed", expected="0").status_code, 200)
        item.refresh_from_db()
        self.assertTrue(item.reimbursed)
        self.assertTrue(item.reimbursed_by)
        self.assertIsNotNone(item.reimbursed_on)
        self.assertIn(" checked", self.check(self.row(item, "handover"), "reimbursed"))
        # 復原：取消勾選就清掉日期與經手人。
        self.assertEqual(self.toggle(item, "reimbursed", value=False, expected="1", undo="1").status_code, 200)
        item.refresh_from_db()
        self.assertFalse(item.reimbursed)
        self.assertEqual(item.reimbursed_by, "")

    def test_handed_over_and_batch_payout_unchanged(self):
        item = self.add(self.make_order())
        row = self.row(item)
        self.assertNotIn(" disabled", self.check(row, "handed_over"))
        self.assertIn("data-advance-pick", row)
        self.assertContains(self.client.get(reverse("manufacturer_advance_list")), "登記原廠撥款")

    def test_view_only_still_cannot_tick(self):
        item = self.add(self.make_order())
        self.client.force_login(self.viewer)
        row = self.row(item)
        self.assertIn(" disabled", self.check(row, "reimbursed"))
        self.assertIn(" disabled", self.check(row, "handed_over"))
        self.assertEqual(self.toggle(item, "reimbursed").status_code, 403)
