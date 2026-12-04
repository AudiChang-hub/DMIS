"""T-423：訂單頁證件預覽載入長邊 2000 的縮圖，卡片照樣顯示；按「套用」存的裁切參數是原圖尺寸。

執行：python manage.py test tests.browser.id_photo_preview_t423（需要 Playwright 與 Chrome）。
"""
import asyncio
import json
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

# 4000×3000 的像素＋EXIF 方向 6（手機直拍），轉正後 3000×4000；縮圖是 1500×2000。
BIG_CORNERS = [[750, 625], [3125, 750], [3050, 2200], [700, 2050]]


@override_settings(DEBUG=True, ALLOWED_HOSTS=['localhost', '127.0.0.1', 'testserver'], SECURE_SSL_REDIRECT=False,
                   SESSION_COOKIE_SECURE=False, MEDIA_ROOT=tempfile.mkdtemp(prefix='t423-media-'))
class IdPhotoPreviewBrowserTests(StaticLiveServerTestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(settings.MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        if sys.platform == 'win32':
            previous = asyncio.get_event_loop_policy()
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            self.addCleanup(asyncio.set_event_loop_policy, previous)
        user = get_user_model().objects.create_superuser('t423-admin', password='test-only')
        model = VehicleModel.objects.create(brand='QA', name='證件車型', energy_type='gas')
        color = VehicleColor.objects.create(vehicle_model=model, name='白')
        source = SalesSource.objects.create(name='示範來源', source_type='store')
        photo = synthetic.jpeg_bytes(synthetic.scene('front', corners=BIG_CORNERS, size=(4000, 3000)), exif_orientation=6)
        self.order = SalesOrder.objects.create(
            source_type='store', source=source, order_date=date(2026, 12, 4), owner_type='local',
            owner_name='示範車主', owner_id_number='A123456789', owner_phone='0900000000', owner_address='示範地址',
            vehicle_model=model, color=color, vehicle_price=70000, actual_balance=70000, calculated_balance=70000,
            payment_type='cash', delivery_method='store_pickup',
            id_front=ContentFile(photo, name='front.jpg'),
            id_back=ContentFile(synthetic.jpeg_bytes(synthetic.scene('back')), name='back.jpg'),
        )
        self.client.force_login(user)

    def open_order(self, width):
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(channel='chrome', headless=True)
        context = browser.new_context(viewport={'width': width, 'height': 900})
        context.add_cookies([{'name': 'sessionid', 'value': self.client.cookies['sessionid'].value, 'url': self.live_server_url}])
        page = context.new_page()
        self.errors = []
        page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.photo_requests = []
        page.on('requestfinished', lambda request: self.photo_requests.append(request.url) if '/files/order/' in request.url else None)
        page.goto(f"{self.live_server_url}{reverse('order_detail', args=[self.order.pk])}?tab=order")
        page.wait_for_load_state('networkidle')
        return page, browser, playwright

    def test_preview_loads_thumbnail_and_card_still_renders(self):
        page, browser, playwright = self.open_order(1440)
        try:
            page.wait_for_function("() => document.querySelector('[data-photo-preview=\"id_front\"]').closest('.capture-card').classList.contains('has-card-view')", timeout=15000)
            state = page.evaluate("""() => { const i = document.querySelector('[data-photo-preview="id_front"]');
              return {src: i.currentSrc, w: i.naturalWidth, h: i.naturalHeight}; }""")
            self.assertIn('size=view', state['src'])
            self.assertEqual((state['w'], state['h']), (1500, 2000))
            # 原圖（不帶 size）不會為了預覽而下載。
            front = reverse('protected_media', args=['order', self.order.pk, 'id_front'])
            self.assertFalse([url for url in self.photo_requests if url.endswith(front)], self.photo_requests)

            # 點卡片開調整視窗、按「套用」：存回的參數是原圖尺寸 3000×4000。
            page.locator('[data-id-crop-editor="id_front"]').click()
            page.locator('[data-crop-apply]').click()
            params = json.loads(page.locator('[data-id-crop-input="id_front"]').input_value())
            self.assertEqual((params['src_w'], params['src_h']), (3000, 4000))
            self.assertEqual(self.errors, [])
        finally:
            browser.close()
            playwright.stop()

    def test_mobile_width_has_no_horizontal_scroll(self):
        page, browser, playwright = self.open_order(375)
        try:
            page.wait_for_function("() => document.querySelector('[data-photo-preview=\"id_front\"]').closest('.capture-card').classList.contains('has-card-view')", timeout=15000)
            self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 375)
            self.assertEqual(self.errors, [])
        finally:
            browser.close()
            playwright.stop()
