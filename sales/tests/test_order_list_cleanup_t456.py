"""T-456（使用者選 A）：全部訂單頁兩項清理。

1. 手機「更多操作」裡的「未完成草稿」和 T-453 的「草稿」頁籤重複（同一個網址 ?drafts=1#drafts，頁籤的顯示條件
   can_create_orders or draft_count 涵蓋原本看得到連結的人），拿掉連結。
2. T-453 拿掉 a.order-drilldown__drafts 後，.order-drilldown 底下只剩 <strong> 與 a.button，
   .order-drilldown > a:not(.button)（膠囊、hover、手機半列寬）與 .order-drilldown__drafts、.order-more-only 都對不到元素，一併清掉。
選單因此變空時（例如只給「訂單」可操作、沒有匯出／作業／回收區的帳號），沿用 order-list.css 既有規則把「更多操作」按鈕藏起來（A 案）。
"""
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import OrderDraft
from sales.tests.test_order_list_mobile_t252 import mobile_rule

STATIC = Path(settings.BASE_DIR) / "static"
TEMPLATE = Path(settings.BASE_DIR) / "templates" / "sales" / "order_list.html"
ACTIONS = re.compile(r'<div class="hero-actions" id="order-list-actions">(.*?)</div>', re.S)


def menu(html):
    return ACTIONS.search(html).group(1)


class MoreMenuDraftLinkRemovedTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = get_user_model().objects.create_superuser("t456-admin", password="Test-Only-123")
        cls.limited = get_user_model().objects.create_user("t456-orders-only", password="Test-Only-123")
        UserAccessState.objects.create(user=cls.limited, configured=True)
        # 建立訂單（order_create）要「訂單」與「建立訂單」兩個畫面都可操作；不給匯出、作業、回收區。
        for key in ("orders", "order_intake"):
            ScreenAccessGrant.objects.create(user=cls.limited, screen_key=key, view=True, operate=True)

    def test_admin_menu_has_no_draft_link_but_draft_tab_stays(self):
        OrderDraft.objects.create(owner_account=self.root, data={"owner_name": "合成草稿車主"}, created_by="合成")
        self.client.force_login(self.root)
        html = self.client.get(reverse("order_list")).content.decode()
        actions = menu(html)
        self.assertNotIn("drafts=1", actions)
        self.assertNotIn("未完成草稿", actions)
        self.assertIn(reverse("order_export"), actions)
        self.assertIn(f'href="{reverse("order_list")}?drafts=1#drafts" data-order-drafts-tab', html)

    def test_orders_only_account_gets_empty_menu_and_still_reaches_drafts(self):
        self.client.force_login(self.limited)
        response = self.client.get(reverse("order_list"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertEqual(menu(html), "", "只有訂單權限時，選單裡原本只有「未完成草稿」，拿掉後是空的")
        self.assertIn('data-order-more-toggle aria-expanded="false" aria-controls="order-list-actions">更多操作', html)
        self.assertIn(f'href="{reverse("order_list")}?drafts=1#drafts" data-order-drafts-tab', html)


class OrderListDeadCssRemovedTests(SimpleTestCase):
    def css(self):
        return {name: (STATIC / "css" / name).read_text(encoding="utf-8") for name in ("app.css", "order-list.css")}

    def test_dead_selectors_are_gone(self):
        for name, text in self.css().items():
            for dead in (".order-more-only", ".order-drilldown__drafts", ".order-drilldown > a:not(.button)"):
                self.assertNotIn(dead, text, f"{name}：{dead}")

    def test_drilldown_links_are_all_buttons(self):
        """死 CSS 的前提：捷徑列只會輸出 a.button。之後若加回非 .button 的連結，記得補樣式。"""
        page = TEMPLATE.read_text(encoding="utf-8")
        drilldown = page.split('<div class="order-drilldown', 1)[1].split("</div>", 1)[0]
        links = re.findall(r"<a\b[^>]*>", drilldown)
        self.assertTrue(links)
        for link in links:
            self.assertRegex(link, r'class="button\b', link)

    def test_empty_menu_hides_more_toggle_on_phone(self):
        # A 案：選單沒有任何項目時，「更多操作」按鈕整個藏起來（T-252 既有規則）。
        rule = mobile_rule(self.css()["order-list.css"], ".order-list-hero:not(:has(.hero-actions > *)) .order-more-toggle")
        self.assertEqual(rule, " display: none; ")
