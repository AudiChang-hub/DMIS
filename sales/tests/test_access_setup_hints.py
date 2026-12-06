"""UAT U-09、U-10 方案 B（使用者 2026-11-06）。

U-09：沒有畫面權限紀錄的帳號在帳號管理標「尚未設定權限」並連到設定頁，完整性報告列出這些帳號。
U-10：匯入頁上傳前檢查淨利權限；T-405 9-3 移除匯入程式後，這項測試一併刪除。
T-244：舊 Excel 匯入停用後，權限頁拿掉「舊資料匯入與歷史修正」，舊網址登入即可導回。
"""
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.legacy_import_retired import RETIRED_MESSAGE


class AccessSetupHintTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.root = users.create_superuser("admin", password="Test-Only-123")
        cls.legacy = users.create_user("legacy_cli", password="Test-Only-123")
        cls.stock = users.create_user("stock", password="Test-Only-123")
        UserAccessState.objects.create(user=cls.stock, configured=True)
        for key in ("imports",):
            ScreenAccessGrant.objects.create(user=cls.stock, screen_key=key, view=True, operate=True)

    def test_user_management_marks_unconfigured_accounts_with_setup_link(self):
        self.client.force_login(self.root)
        html = self.client.get(reverse("user_management")).content.decode()
        legacy_row = html[html.index("@legacy_cli"):html.index("@legacy_cli") + 3000]
        self.assertIn("尚未設定權限", legacy_row)
        self.assertIn(f'{reverse("permission_workspace", args=[self.legacy.pk])}?tab=features', legacy_row)
        stock_row = html[html.index("@stock"):html.index("@stock") + 3000]
        self.assertNotIn("尚未設定權限", stock_row.split("account-row")[0])
        admin_row = html[html.index("@admin"):html.index("@admin") + 1500]
        self.assertNotIn("尚未設定權限", admin_row.split("account-row")[0])

    def test_integrity_report_lists_active_unconfigured_accounts(self):
        self.client.force_login(self.root)
        response = self.client.get(reverse("system_integrity_report"))
        self.assertContains(response, "1 個啟用中的帳號尚未設定畫面權限")
        self.assertContains(response, "@legacy_cli")
        self.legacy.is_active = False
        self.legacy.save()
        response = self.client.get(reverse("system_integrity_report"))
        self.assertContains(response, "所有啟用中的帳號都已設定畫面權限")

    def test_access_page_no_longer_offers_legacy_import_and_saving_drops_the_stale_grant(self):
        self.client.force_login(self.root)
        url = reverse("access_edit", args=[self.stock.pk])
        page = self.client.get(url, {"tab": "features"}, follow=True)
        self.assertNotContains(page, "舊資料匯入與歷史修正")
        self.assertNotContains(page, "screens.imports")
        # 舊的 imports 授權還在資料庫，但不影響其他項目；admin 儲存時只重建現有的畫面項目。
        preview = self.client.post(url, {"action": "preview", "version": "0", "screens.imports.view": "on",
                                         "screens.orders.view": "on"})
        self.assertEqual(preview.status_code, 200)
        self.client.post(url, {"action": "apply", "preview_token": preview.context["preview_token"]}, follow=True)
        self.assertFalse(ScreenAccessGrant.objects.filter(user=self.stock, screen_key="imports").exists())
        self.assertTrue(ScreenAccessGrant.objects.filter(user=self.stock, screen_key="orders", view=True).exists())

    def test_old_import_urls_redirect_for_any_signed_in_account(self):
        other = get_user_model().objects.create_user("no_imports", password="Test-Only-123")
        UserAccessState.objects.create(user=other, configured=True)
        ScreenAccessGrant.objects.create(user=other, screen_key="orders", view=True)
        for user in (self.stock, other, self.legacy):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                for method in (self.client.get, self.client.post):
                    response = method(reverse("legacy_import_list"))
                    self.assertRedirects(response, reverse("order_list"), fetch_redirect_response=False)
                    self.assertIn(RETIRED_MESSAGE, [str(m) for m in get_messages(response.wsgi_request)])
