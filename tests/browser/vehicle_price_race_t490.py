"""T-490：訂單頁進頁就查的適用售價，回應比 defer 的 request-failure.js 先到時，售價沒帶入、請求也一直沒結束。

order-form.js 是同步腳本，一執行就發 /api/vehicle-price-options/；request-failure.js（window.dmisFailure）在
base.html 是 defer，要等整頁解析完才執行。回應先到時 failureCopy().readJson 是 undefined 而出錯：
- 畫面顯示「暫時無法讀取售價版本」，售價沒帶入；
- 回應內容沒讀，Chromium 一直把這個請求當成未完成，Playwright 等不到 networkidle（CI「瀏覽器版面與無障礙檢查」
  間歇性 45 秒逾時的原因）。
這裡把 request-failure.js 延後 1.5 秒送達，讓售價回應一定先到，固定重現。

執行：python manage.py test tests.browser.vehicle_price_race_t490（需要 Playwright 與 Chrome）。
"""
import asyncio
import sys
import time
from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from sales.models import SalesOrder, SalesSource, VehicleColor, VehicleModel, VehiclePriceVersion

FAILED = '暫時無法讀取售價版本'


@override_settings(DEBUG=True, ALLOWED_HOSTS=['localhost', '127.0.0.1', 'testserver'], SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False)
class VehiclePriceBeforeDeferredScriptsTests(StaticLiveServerTestCase):
    def setUp(self):
        if sys.platform == 'win32':
            previous = asyncio.get_event_loop_policy()
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            self.addCleanup(asyncio.set_event_loop_policy, previous)
        user = get_user_model().objects.create_superuser('admin', password='test-only')
        model = VehicleModel.objects.create(brand='QA', name='示範車型', energy_type='gas')
        color = VehicleColor.objects.create(vehicle_model=model, name='白')
        source = SalesSource.objects.create(name='示範來源', source_type='store')
        VehiclePriceVersion.objects.create(vehicle_model=model, cash_price=70000, suggested_price=75000,
                                           effective_from=date(2026, 1, 1))
        self.order = SalesOrder.objects.create(
            source_type='store', source=source, order_date=date(2026, 12, 4), owner_type='local',
            owner_name='示範車主', owner_id_number='A123456789', owner_phone='0900000000', owner_address='示範地址',
            vehicle_model=model, color=color, vehicle_price=70000, actual_balance=70000, calculated_balance=70000,
            payment_type='cash', delivery_method='store_pickup',
        )
        self.client.force_login(user)
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(channel='chrome', headless=True)

    def tearDown(self):
        self.browser.close()
        self.playwright.stop()

    def test_price_applied_and_request_finishes_when_response_beats_deferred_scripts(self):
        context = self.browser.new_context(viewport={'width': 1280, 'height': 900}, locale='zh-TW')
        context.add_cookies([{'name': 'sessionid', 'value': self.client.cookies['sessionid'].value, 'url': self.live_server_url}])
        page = context.new_page()
        errors, price_requests = [], []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: price_requests.append(request) if '/api/vehicle-price-options/' in request.url else None)
        finished = set()
        page.on('requestfinished', lambda request: finished.add(id(request)))
        page.on('requestfailed', lambda request: finished.add(id(request)))

        def late_script(route, request):
            time.sleep(1.5)  # 售價回應先到，defer 腳本（含 window.dmisFailure）後到
            route.continue_()
        page.route('**/static/js/request-failure.js', late_script)

        page.goto(f'{self.live_server_url}{reverse("order_detail", args=[self.order.pk])}', wait_until='load')
        page.wait_for_function("() => !/正在確認適用售價/.test(document.getElementById('vehicle-price-guidance-title').textContent)",
                               timeout=10000)
        title = page.locator('#vehicle-price-guidance-title').inner_text()

        self.assertEqual(errors, [])
        self.assertNotIn(FAILED, title)
        self.assertIn('帶入現金價', title)
        self.assertEqual(len(price_requests), 1)
        # 回應內容有讀完，請求才算結束；沒讀完時 networkidle 永遠等不到。
        page.wait_for_load_state('networkidle', timeout=10000)
        self.assertEqual([r.url for r in price_requests if id(r) not in finished], [])
