"""T-472：新增訂單草稿、原地編輯、文件上傳遇到 500／502／斷線時的提示（沿用 T-461 分流）。

- 500（回應帶 X-Request-ID）：說明重試或等待都不會好，附查修編號與時間，不再顯示英文 JSON 錯誤。
- 502／503／504 且沒有查修編號：新增訂單草稿每 15 秒自動補存，恢復後顯示已儲存；手動送出（原地編輯、上傳）只提示、不自動重送。
- 斷線：草稿顯示中文並在恢復後自動補存。

用 page.route 攔截請求模擬各種回應。
執行：python manage.py test tests.browser.save_error_t472（需要 Playwright 與 Chrome；補存那兩項各要等約 15 秒）。
"""
import asyncio
import sys
from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from sales.models import SalesOrder, SalesSource, VehicleColor, VehicleModel

RID = '7F3A2C9D1B0E'
HTML500 = {'Content-Type': 'text/html; charset=utf-8', 'X-Request-ID': RID}
DRAFT_BUG = ('系統出錯，草稿沒有存進去；重試或等待都不會好。畫面上的輸入仍保留，請先記下剛才填了什麼，再通知管理員，'
             f'並告知查修編號 {RID}（')
DRAFT_UNAVAILABLE = '系統正在更新或暫時連不上，草稿還沒存。會每 15 秒自動再試，請先不要關閉或重新整理頁面。'
DRAFT_OFFLINE = '網路中斷，草稿還沒存。恢復連線後會自動補存，請先不要關閉或重新整理頁面。'
INPLACE_BUG = ('系統出錯，這次的修改沒有存進去；重試或等待都不會好。畫面上的輸入仍保留，請先記下剛才改了什麼，再通知管理員，'
               f'並告知查修編號 {RID}（')
INPLACE_UNAVAILABLE = '系統正在更新或暫時連不上，這次的修改還沒存。輸入都還在，請等 1 分鐘再送出一次；一直不行再通知管理員。'
UPLOAD_BUG = f'系統出錯，檔案沒有上傳成功；重新上傳或等待都不會好。請通知管理員，並告知查修編號 {RID}（'
UPLOAD_UNAVAILABLE = '系統正在更新或暫時連不上，檔案還沒上傳。請等 1 分鐘再選一次檔案上傳；一直不行再通知管理員。'


@override_settings(DEBUG=True, ALLOWED_HOSTS=['localhost', '127.0.0.1', 'testserver'], SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False)
class SaveFailureMessageBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        if sys.platform == 'win32':
            previous = asyncio.get_event_loop_policy()
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            self.addCleanup(asyncio.set_event_loop_policy, previous)
        # 公告管理限 root（帳號 admin）
        user = get_user_model().objects.create_superuser('admin', password='test-only')
        model = VehicleModel.objects.create(brand='QA', name='示範車型', energy_type='gas')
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
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(channel='chrome', headless=True)

    def tearDown(self):
        self.browser.close()
        self.playwright.stop()

    def page(self, path_fragment, url):
        context = self.browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-TW')
        context.add_cookies([{'name': 'sessionid', 'value': self.client.cookies['sessionid'].value, 'url': self.live_server_url}])
        page = context.new_page()
        self.errors = []
        page.on('pageerror', lambda error: self.errors.append(str(error)))

        def handle(route, request):
            if request.method != 'POST' or path_fragment not in request.url:
                route.continue_()
                return
            mode = self.mode['value']
            self.posts.append(mode)
            if mode == 'pass':
                route.continue_()
            elif mode == '500':
                route.fulfill(status=500, body='<h1>Server Error (500)</h1>', headers=HTML500)
            elif mode == '502':  # nginx／Cloudflare 回的 502：沒有 X-Request-ID
                route.fulfill(status=502, body='<html><body>502 Bad Gateway</body></html>', headers={'Content-Type': 'text/html'})
            elif mode == 'offline':
                route.abort('internetdisconnected')
        page.route('**/*', handle)
        # 訂單頁有共編連線與輪詢，不一定等得到 networkidle；等 load（defer 腳本已跑完）再多留一點時間。
        page.goto(f'{self.live_server_url}{url}', wait_until='load')
        page.wait_for_timeout(1500)
        return page

    # ---------- 新增訂單草稿 ----------
    def draft_page(self, mode):
        page = self.page('/orders/drafts/save/', reverse('order_create'))
        self.mode['value'] = mode
        # 草稿要等使用者真的操作（isTrusted）才自動存：用鍵盤改第一個下拉選單。
        page.locator('#order-form select:visible').first.focus()
        page.keyboard.press('ArrowDown')
        page.wait_for_selector('#draft-status.error', timeout=15000)
        return page

    def draft_text(self, page):
        return page.locator('#draft-status-message').inner_text()

    def test_draft_500_shows_request_id_not_english(self):
        page = self.draft_page('500')
        text = self.draft_text(page)
        self.assertTrue(text.startswith(DRAFT_BUG), text)
        self.assertRegex(text, rf'查修編號 {RID}（\d{{2}}:\d{{2}}）。$')
        self.assertNotRegex(text, r'[A-Za-z]{3,}')
        # 程式錯誤不自動重試
        page.wait_for_timeout(16000)
        self.assertEqual(self.posts, ['500'])
        self.assertEqual(self.errors, [])

    def test_draft_502_retries_every_15_seconds_and_recovers(self):
        page = self.draft_page('502')
        self.assertEqual(self.draft_text(page), DRAFT_UNAVAILABLE)
        self.mode['value'] = 'pass'
        page.wait_for_selector('#draft-status.saved', timeout=20000)
        self.assertRegex(self.draft_text(page), r'^草稿已儲存')
        self.assertEqual(self.posts[:2], ['502', 'pass'])
        self.assertEqual(self.errors, [])

    def test_draft_offline_retries_and_recovers(self):
        page = self.draft_page('offline')
        self.assertEqual(self.draft_text(page), DRAFT_OFFLINE)
        self.mode['value'] = 'pass'
        page.wait_for_selector('#draft-status.saved', timeout=20000)
        self.assertEqual(self.posts[:2], ['offline', 'pass'])
        self.assertEqual(self.errors, [])

    # ---------- 原地編輯（系統公告管理） ----------
    def inplace_message(self, mode):
        url = reverse('announcement_manage')
        page = self.page(url, url)
        self.mode['value'] = mode
        page.fill('form.announcement-form [name=title]', '示範公告')
        page.fill('form.announcement-form [name=body]', '示範內容')
        page.locator('form.announcement-form button[value=save]').click()
        page.wait_for_function("() => [...document.querySelectorAll('[data-document-upload-progress]')].some(n => /系統/.test(n.textContent))", timeout=15000)
        return page, page.locator('[data-document-upload-progress]').last.inner_text()

    def test_inplace_500_and_502_messages(self):
        page, text = self.inplace_message('500')
        self.assertIn(INPLACE_BUG, text)
        self.assertNotIn('稍後再試', text)
        page.context.close()
        self.posts.clear()
        page, text = self.inplace_message('502')
        self.assertIn(INPLACE_UNAVAILABLE, text)
        # 手動送出不自動重送
        page.wait_for_timeout(16000)
        self.assertEqual(self.posts, ['502'])
        self.assertEqual(self.errors, [])

    # ---------- 文件上傳（訂單第 3 步簽署文件） ----------
    def upload_message(self, mode):
        url = reverse('contract_upload', args=[self.order.pk])
        page = self.page(url, f"{reverse('order_detail', args=[self.order.pk])}?tab=documents")
        self.mode['value'] = mode
        form = page.locator(f'form[action="{url}"]:visible').first
        form.locator('input[type=file]').set_input_files({'name': 'demo.pdf', 'mimeType': 'application/pdf', 'buffer': b'%PDF-1.4\n%demo\n'})
        page.wait_for_function("() => [...document.querySelectorAll('[data-document-upload-progress]')].some(n => /系統/.test(n.textContent))", timeout=15000)
        return page, form.evaluate("f => (f.closest('.registration-document-row, [data-upload-row]') || f).querySelector('[data-document-upload-progress]').textContent")

    def test_upload_500_and_502_messages(self):
        page, text = self.upload_message('500')
        self.assertIn(UPLOAD_BUG, text)
        self.assertNotIn('稍後再試', text)
        page.context.close()
        page, text = self.upload_message('502')
        self.assertIn(UPLOAD_UNAVAILABLE, text)
        self.assertEqual(self.errors, [])
