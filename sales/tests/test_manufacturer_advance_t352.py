"""T-352：營運總表側邊明細卡片上的「原廠已撥」要能直接勾。

原本卡片對「原廠已撥」一律傳 readonly，框是灰的、勾不了（只能多選後按「登記原廠撥款」）。
使用者確認卡片上要能直接勾：勾了就存，跟訂單頁一樣；「已交給對象」、登記原廠撥款、只能看的人不能勾都不變。
測試資料一律明顯虛構。
"""
import re

from django.contrib.auth import get_user_model
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.tests.test_manufacturer_advance_t334 import AdvanceTestBase


class DrawerReimbursedTickTests(AdvanceTestBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        User = get_user_model()
        cls.viewer = User.objects.create_user("viewer352", password="Test-Only-123")
        UserAccessState.objects.create(user=cls.viewer, configured=True)
        for key in ("orders", "work", "dashboard"):
            ScreenAccessGrant.objects.create(user=cls.viewer, screen_key=key, view=True, operate=True)
        ScreenAccessGrant.objects.create(user=cls.viewer, screen_key="order_finance", view=True, operate=False)

    def card(self, item, tab="reimburse"):
        html = self.client.get(reverse("manufacturer_advance_list") + f"?tab={tab}&fragment=panel").content.decode()
        match = re.search(rf'<li class="advance-row advance-cards__item[^"]*" data-advance-item="{item.pk}".*?</li>', html, re.S)
        self.assertIsNotNone(match, "側邊明細找不到這張卡片")
        return match.group(0)

    @staticmethod
    def check(card, flag):
        return re.search(rf'<label[^>]*data-advance-check="{flag}">\s*<input[^>]*>', card).group(0)

    def test_reimbursed_is_tickable_on_drawer_card(self):
        item = self.add(self.make_order())
        for tab in ("reimburse", "handover"):
            reimbursed = self.check(self.card(item, tab), "reimbursed")
            self.assertNotIn(" disabled", reimbursed, tab)
            self.assertNotIn("is-readonly", reimbursed, tab)
        # 勾了就存，跟訂單頁同一支。
        self.assertEqual(self.toggle(item, "reimbursed", expected="0").status_code, 200)
        item.refresh_from_db()
        self.assertTrue(item.reimbursed)
        self.assertIn(" checked", self.check(self.card(item, "handover"), "reimbursed"))

    def test_handed_over_and_batch_payout_unchanged(self):
        item = self.add(self.make_order())
        card = self.card(item)
        handed_over = self.check(card, "handed_over")
        self.assertNotIn(" disabled", handed_over)
        self.assertIn("data-advance-pick", card)
        html = self.client.get(reverse("manufacturer_advance_list") + "?tab=reimburse&fragment=panel").content.decode()
        self.assertIn("登記原廠撥款", html)

    def test_view_only_still_cannot_tick(self):
        item = self.add(self.make_order())
        self.client.force_login(self.viewer)
        card = self.card(item)
        self.assertIn(" disabled", self.check(card, "reimbursed"))
        self.assertIn(" disabled", self.check(card, "handed_over"))
        self.assertEqual(self.toggle(item, "reimbursed").status_code, 403)
