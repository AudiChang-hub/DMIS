"""T-397 A-16：只是打開建單精靈、什麼都沒填，不應該自動存出一筆空草稿；真的動手填之後照常自動存。

頁面載入時前端會帶入車價並觸發 input 事件（isTrusted 為 false），舊版因此在 5 秒後存出草稿。
執行：python manage.py test tests.browser.intake_draft_autosave_t397（需要 Playwright 與 Chrome）。
"""
import asyncio
import sys

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import sync_playwright

from sales.models import OrderDraft, VehicleColor, VehicleModel, VehiclePriceVersion


@override_settings(DEBUG=True, ALLOWED_HOSTS=['localhost', '127.0.0.1', 'testserver'], SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False)
class IntakeDraftAutosaveBrowserTests(StaticLiveServerTestCase):
    def test_opening_wizard_alone_does_not_create_draft(self):
        if sys.platform == 'win32':
            previous = asyncio.get_event_loop_policy()
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            self.addCleanup(asyncio.set_event_loop_policy, previous)
        user = get_user_model().objects.create_superuser('t397-admin', password='test-only')
        model = VehicleModel.objects.create(brand='測試', name='125', energy_type=VehicleModel.EnergyType.GAS)
        color = VehicleColor.objects.create(vehicle_model=model, name='白')
        VehiclePriceVersion.objects.create(vehicle_model=model, cash_price=79800, effective_from=timezone.localdate())
        self.client.force_login(user)
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            try:
                context = browser.new_context(viewport={'width': 1440, 'height': 900})
                context.add_cookies([{'name': 'sessionid', 'value': self.client.cookies['sessionid'].value, 'url': self.live_server_url}])
                page = context.new_page()
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                saves = []
                page.on('request', lambda r: saves.append(r.url) if r.method == 'POST' and 'drafts/save' in r.url else None)
                page.goto(f"{self.live_server_url}{reverse('order_start')}?model={model.pk}&color={color.pk}")
                page.wait_for_load_state('networkidle')
                self.assertEqual(page.input_value('#id_vehicle_price'), '79800', '載入時有帶入車價（程式觸發的 input）')
                page.wait_for_timeout(6500)  # 自動儲存的延遲是 5 秒
                self.assertEqual(saves, [], '沒動手前不該自動存草稿')
                self.assertEqual(page.input_value('#draft-id'), '')

                with page.expect_response(lambda r: 'drafts/save' in r.url and r.request.method == 'POST', timeout=15000) as saved:
                    # 用鍵盤改「交易類型」：真人操作（isTrusted），不是程式帶值。
                    page.focus('select[name=transaction_type]')
                    page.keyboard.press('ArrowDown')
                self.assertTrue(saved.value.json()['ok'], saved.value.json())
                self.assertEqual(errors, [])
            finally:
                browser.close()
        # Playwright 執行期間有事件迴圈，資料庫查詢放到瀏覽器關閉後。
        self.assertEqual(OrderDraft.objects.count(), 1)
