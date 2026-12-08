"""T-461 B 案：訂單頁自動儲存失敗時的提示依原因分流。

- 500（程式錯誤，回應帶 X-Request-ID）：提示列寫明重試或等待都不會好，附查修編號與時間。
- 502／503／504 且沒有查修編號（nginx／Cloudflare 暫時連不到程式）：比照斷線，每 15 秒自動補存，恢復後顯示已補存。
- 斷線、409、400、逾時：訊息維持原文。

用 page.route 攔截帶 X-Order-Workspace 的自動儲存 POST，模擬各種回應。
執行：python manage.py test tests.browser.save_error_t461（需要 Playwright 與 Chrome；逾時那一項要等 45 秒）。
"""
import asyncio
import json
import sys
from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from sales.models import SalesOrder, SalesSource, VehicleColor, VehicleModel

RID = '7F3A2C9D1B0E'
FIELD = '#order-form [name="owner_address"]'
ALERT = '[data-save-alert]:not([hidden])'
ALERT_TEXT = '[data-save-alert-text]'
STALE = '此訂單已更新，請先核對最新資料；本次未覆寫，您的輸入仍保留。'
UNAVAILABLE = '系統正在更新或暫時連不上，這一區還沒存。會每 15 秒自動再試，請先不要關閉或重新整理頁面。'


@override_settings(DEBUG=True, ALLOWED_HOSTS=['localhost', '127.0.0.1', 'testserver'], SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False)
class OrderSaveErrorMessageBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        if sys.platform == 'win32':
            previous = asyncio.get_event_loop_policy()
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            self.addCleanup(asyncio.set_event_loop_policy, previous)
        user = get_user_model().objects.create_superuser('t461-admin', password='test-only')
        model = VehicleModel.objects.create(brand='QA', name='存檔車型', energy_type='gas')
        color = VehicleColor.objects.create(vehicle_model=model, name='白')
        source = SalesSource.objects.create(name='示範來源', source_type='store')
        self.order = SalesOrder.objects.create(
            source_type='store', source=source, order_date=date(2026, 12, 4), owner_type='local',
            owner_name='示範車主', owner_id_number='A123456789', owner_phone='0900000000', owner_address='示範地址',
            vehicle_model=model, color=color, vehicle_price=70000, actual_balance=70000, calculated_balance=70000,
            payment_type='cash', delivery_method='store_pickup',
        )
        self.client.force_login(user)
        self.mode = {'value': 'pass'}
        self.posts = []
        self.hung = []
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(channel='chrome', headless=True)

    def tearDown(self):
        for route in self.hung:
            try:
                route.abort()
            except Exception:  # 頁面已先逾時中止請求
                pass
        self.browser.close()
        self.playwright.stop()

    def handle(self, route, request):
        if request.method != 'POST' or request.headers.get('x-order-workspace') != '1':
            route.continue_()
            return
        mode = self.mode['value']
        self.posts.append(mode)
        if mode == 'pass':
            route.continue_()
        elif mode == '500':
            route.fulfill(status=500, body='<h1>Server Error</h1>',
                          headers={'Content-Type': 'text/html; charset=utf-8', 'X-Request-ID': RID})
        elif mode == '502':  # nginx／Cloudflare 回的 502：沒有 X-Request-ID
            route.fulfill(status=502, body='<html><body>502 Bad Gateway</body></html>', headers={'Content-Type': 'text/html'})
        elif mode == 'offline':
            route.abort('internetdisconnected')
        elif mode == '409':
            route.fulfill(status=409, content_type='application/json', body=json.dumps({'ok': False, 'error': STALE, 'errors': {}}))
        elif mode == '400':
            route.fulfill(status=400, content_type='application/json', body=json.dumps(
                {'ok': False, 'error': '請修正標示的欄位。', 'errors': {'owner_address': ['地址格式不對。']}}))
        elif mode == 'hang':
            self.hung.append(route)  # 不回應，等前端 45 秒逾時；tearDown 再中止，避免關瀏覽器時留下未處理的攔截

    def open_and_edit(self, mode):
        context = self.browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-TW')
        context.add_cookies([{'name': 'sessionid', 'value': self.client.cookies['sessionid'].value, 'url': self.live_server_url}])
        page = context.new_page()
        self.errors = []
        page.on('pageerror', lambda error: self.errors.append(str(error)))
        # Playwright 執行期間有事件迴圈，不能查資料庫；改記下實際送到伺服器的自動儲存回應狀態碼。
        self.saved = []
        page.on('response', lambda r: self.saved.append(r.status)
                if r.request.method == 'POST' and r.request.headers.get('x-order-workspace') == '1' and r.request.url.startswith(self.live_server_url) and r.headers.get('content-type', '').startswith('application/json') else None)
        page.route('**/*', self.handle)
        page.goto(f"{self.live_server_url}{reverse('order_detail', args=[self.order.pk])}?tab=order")
        page.wait_for_load_state('networkidle')
        page.wait_for_timeout(2300)  # 等載入後重新記錄基準（order-workspace.js 的 rebase）
        self.mode['value'] = mode
        field = page.locator(FIELD)
        field.scroll_into_view_if_needed()
        field.click()
        field.press('End')
        field.type('二樓')
        field.press('Tab')
        return page

    def alert_text(self, page, timeout=15000):
        page.wait_for_selector(ALERT, timeout=timeout)
        return page.locator(ALERT_TEXT).inner_text()

    def test_500_shows_request_id_and_time(self):
        page = self.open_and_edit('500')
        text = self.alert_text(page)
        self.assertIn('系統出錯，這一區的修改沒有存進去；重試或等待都不會好。', text)
        self.assertRegex(text, rf'查修編號 {RID}（\d{{2}}:\d{{2}}）。$')
        self.assertNotIn('稍候一分鐘', text)
        self.assertEqual(self.errors, [])

    def test_502_retries_and_recovers_within_15_seconds(self):
        page = self.open_and_edit('502')
        self.assertEqual(self.alert_text(page), UNAVAILABLE)
        self.mode['value'] = 'pass'
        page.wait_for_function(
            "() => (document.querySelector('[data-workspace-message]')?.textContent || '').includes('已恢復連線，剛才的修改都已補存')",
            timeout=20000)
        message = page.locator('[data-workspace-message]').inner_text()
        self.assertRegex(message, r'已恢復連線.*已補存')
        page.wait_for_selector('[data-save-alert]', state='hidden', timeout=5000)
        self.assertEqual(self.posts[:2], ['502', 'pass'])
        self.assertIn(200, self.saved, '自動補存的那一次真的送到伺服器並存好')
        self.assertEqual(self.errors, [])

    def test_offline_message_unchanged(self):
        page = self.open_and_edit('offline')
        self.assertRegex(self.alert_text(page), r'^網路中斷，.+還沒存。恢復連線後會自動補存，請先不要關閉或重新整理頁面。$')

    def test_409_message_unchanged(self):
        page = self.open_and_edit('409')
        self.assertEqual(self.alert_text(page), STALE)

    def test_400_message_unchanged(self):
        page = self.open_and_edit('400')
        self.assertEqual(self.alert_text(page), '請依欄位旁的紅字修正。')
        self.assertEqual(page.locator('[data-autosave-error]').first.inner_text(), '地址格式不對。')

    def test_timeout_message_unchanged(self):
        page = self.open_and_edit('hang')
        text = self.alert_text(page, timeout=60000)
        self.assertEqual(text, '儲存回應逾時，結果尚未確認。請先另開此訂單確認是否已儲存，勿重複送出。')
