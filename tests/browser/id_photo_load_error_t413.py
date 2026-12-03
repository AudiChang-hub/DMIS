"""T-413：訂單頁「新車主資料」的證件預覽圖載入失敗時，不能只留破圖與 alt 文字。

正式站檔案與網址都正常（200、整檔送出），破圖發生在傳到瀏覽器的途中；這裡用攔截請求模擬傳輸中斷。
期望：偶發失敗自動重試一次就好；一直失敗時改顯示「照片沒有載入成功」與「重新載入照片／查看原圖」。
執行：python manage.py test tests.browser.id_photo_load_error_t413（需要 Playwright 與 Chrome）。
"""
import asyncio
import re
import shutil
import sys
import tempfile
from datetime import date

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.base import ContentFile
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from sales.models import SalesOrder, SalesSource, VehicleColor, VehicleModel
from sales.tests import id_card_synthetic as synthetic

PREVIEW_STATE = """() => [...document.querySelectorAll('[data-photo-preview]')].map(image => ({
  field: image.dataset.photoPreview,
  loaded: image.complete && image.naturalWidth > 0,
  brokenVisible: image.complete && image.naturalWidth === 0 && image.getBoundingClientRect().height > 0,
  error: Boolean(document.querySelector(`[data-photo-error="${image.dataset.photoPreview}"]:not([hidden])`)),
}))"""


@override_settings(DEBUG=True, ALLOWED_HOSTS=['localhost', '127.0.0.1', 'testserver'], SECURE_SSL_REDIRECT=False,
                   SESSION_COOKIE_SECURE=False, MEDIA_ROOT=tempfile.mkdtemp(prefix='t413-media-'))
class IdPhotoLoadErrorBrowserTests(StaticLiveServerTestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(settings.MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        if sys.platform == 'win32':
            previous = asyncio.get_event_loop_policy()
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            self.addCleanup(asyncio.set_event_loop_policy, previous)
        user = get_user_model().objects.create_superuser('t413-admin', password='test-only')
        model = VehicleModel.objects.create(brand='QA', name='證件車型', energy_type='gas')
        color = VehicleColor.objects.create(vehicle_model=model, name='白')
        source = SalesSource.objects.create(name='示範來源', source_type='store')
        # 合成證件；路徑和正式站一樣留在草稿資料夾（建單時沿用草稿的檔案）。
        self.order = SalesOrder.objects.create(
            source_type='store', source=source, order_date=date(2026, 11, 27), owner_type='local',
            owner_name='示範車主', owner_id_number='A123456789', owner_phone='0900000000', owner_address='示範地址',
            vehicle_model=model, color=color, vehicle_price=70000, actual_balance=70000, calculated_balance=70000,
            payment_type='cash', delivery_method='store_pickup',
            id_front=ContentFile(synthetic.jpeg_bytes(synthetic.scene('front')), name='front.jpg'),
            id_back=ContentFile(synthetic.jpeg_bytes(synthetic.scene('back')), name='back.jpg'),
        )
        self.client.force_login(user)

    def open_order(self, failures):
        """failures：每個證件網址前幾次請求要中斷（None＝一直中斷）。回傳 (page, browser, playwright)。"""
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(channel='chrome', headless=True)
        context = browser.new_context(viewport={'width': 1440, 'height': 900})
        context.add_cookies([{'name': 'sessionid', 'value': self.client.cookies['sessionid'].value, 'url': self.live_server_url}])
        page = context.new_page()
        self.errors = []
        page.on('pageerror', lambda error: self.errors.append(str(error)))
        counts = {}

        def handle(route):
            key = re.sub(r'\?.*$', '', route.request.url)
            counts[key] = counts.get(key, 0) + 1
            if failures is None or counts[key] <= failures:
                route.abort('connectionreset')
            else:
                route.continue_()

        page.route(re.compile(rf'/files/order/{self.order.pk}/id_(front|back)/(\?(?!card=).*)?$'), handle)
        page.goto(f"{self.live_server_url}{reverse('order_detail', args=[self.order.pk])}?tab=order")
        page.wait_for_load_state('networkidle')
        page.wait_for_timeout(500)
        return page, browser, playwright

    def test_one_dropped_transfer_retries_and_shows_photo(self):
        page, browser, playwright = self.open_order(failures=1)
        try:
            page.wait_for_function("() => [...document.querySelectorAll('[data-photo-preview]')].every(i => i.naturalWidth > 0)", timeout=5000)
            for state in page.evaluate(PREVIEW_STATE):
                self.assertTrue(state['loaded'], state)
                self.assertFalse(state['error'], state)
            self.assertEqual(self.errors, [])
        finally:
            browser.close()
            playwright.stop()

    def test_persistent_failure_shows_error_state_instead_of_broken_image(self):
        page, browser, playwright = self.open_order(failures=None)
        try:
            for state in page.evaluate(PREVIEW_STATE):
                self.assertFalse(state['brokenVisible'], f'不應留下破圖與 alt 文字：{state}')
                self.assertTrue(state['error'], f'要顯示載入失敗的說明：{state}')
            front_error = page.locator('[data-photo-error="id_front"]')
            self.assertIn('沒有載入成功', front_error.inner_text())
            original = reverse('protected_media', args=['order', self.order.pk, 'id_front'])
            self.assertEqual(front_error.get_by_role('link', name='查看原圖').get_attribute('href'), original)

            # 網路恢復後按「重新載入照片」：照片出來、說明收起。
            page.unroute(re.compile(rf'/files/order/{self.order.pk}/id_(front|back)/(\?(?!card=).*)?$'))
            front_error.get_by_role('button', name='重新載入照片').click()
            page.wait_for_function("() => document.querySelector('[data-photo-preview=\"id_front\"]').naturalWidth > 0", timeout=5000)
            self.assertTrue(page.locator('[data-photo-error="id_front"]').is_hidden())
            self.assertEqual(self.errors, [])
        finally:
            browser.close()
            playwright.stop()
