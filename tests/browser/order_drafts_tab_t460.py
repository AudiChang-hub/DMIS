"""T-460（使用者選 A）：全部訂單的「草稿」頁籤和其他頁籤一樣，只換頁籤下方的列表區。

原本草稿頁籤是整頁連結（?drafts=1#drafts），草稿區開在頁籤列上方、捲到頂欄底下，列表仍是訂單，再點一次畫面不變。
期望：從「已結案」點草稿，不整頁載入、不捲動，列表區換成草稿清單，焦點落在草稿頁籤；再點一次草稿不重新載入；
點回「已結案」就換回已結案的訂單列表。
執行：python manage.py test tests.browser.order_drafts_tab_t460（需要 Playwright 與 Chrome）。
"""
import asyncio
import sys
from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import OrderAccountProfile, OrderDraft, SalesOrder, VehicleColor, VehicleModel

STATE = """() => {
  const region = document.querySelector('[data-order-results]');
  const current = [...document.querySelectorAll('.order-scope-tabs [aria-current="page"]')];
  return {
    timeOrigin: performance.timeOrigin,
    scrollY: window.scrollY,
    search: location.search,
    hash: location.hash,
    draftsInRegion: Boolean(region.querySelector('#drafts')),
    draftsOutside: document.querySelectorAll('#drafts').length - (region.querySelector('#drafts') ? 1 : 0),
    orderSummary: Boolean(region.querySelector('.order-list-summary')),
    current: current.map(tab => tab.querySelector('strong').textContent),
    focused: document.activeElement?.closest('.order-scope-tabs a')?.querySelector('strong')?.textContent || '',
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def make_clerk(username):
    user = get_user_model().objects.create_user(username, password='test-only')
    UserAccessState.objects.create(user=user, configured=True)
    for key in ('orders', 'order_intake'):
        ScreenAccessGrant.objects.create(user=user, screen_key=key, view=True, operate=True)
    OrderAccountProfile.objects.create(user=user, order_scope='all')
    return user


@override_settings(DEBUG=True, ALLOWED_HOSTS=['localhost', '127.0.0.1', 'testserver'], SECURE_SSL_REDIRECT=False,
                   SESSION_COOKIE_SECURE=False)
class OrderDraftsTabBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        if sys.platform == 'win32':
            previous = asyncio.get_event_loop_policy()
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            self.addCleanup(asyncio.set_event_loop_policy, previous)
        clerk_a = make_clerk('t460-clerk-a')
        clerk_b = make_clerk('t460-clerk-b')
        model = VehicleModel.objects.create(brand='QA', name='草稿頁籤車型', energy_type='gas')
        color = VehicleColor.objects.create(vehicle_model=model, name='白')
        for status in ('allocation_pending', 'completed', 'completed'):
            SalesOrder.objects.create(owner_name='合成車主', owner_phone='0900000000', owner_address='合成地址',
                                      owner_id_number='A123456789', vehicle_model=model, color=color, status=status,
                                      registration_date=date(2026, 9, 10), established_on=date(2026, 9, 10), vehicle_price=70000)
        # 店員 A 建立的接待草稿，由店員 B 操作（同正式站回報的情境）。
        OrderDraft.objects.create(owner_account=clerk_a, data={'_reception': True}, created_by=clerk_a.username)
        self.client.force_login(clerk_b)

    def run_flow(self, width, height):
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(channel='chrome', headless=True)
        try:
            context = browser.new_context(viewport={'width': width, 'height': height})
            context.add_cookies([{'name': 'sessionid', 'value': self.client.cookies['sessionid'].value, 'url': self.live_server_url}])
            page = context.new_page()
            errors, documents = [], []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('request', lambda request: documents.append(request.url) if request.resource_type == 'document' else None)
            page.goto(f"{self.live_server_url}{reverse('order_list')}?tab=closed")
            page.wait_for_load_state('networkidle')
            start = page.evaluate(STATE)
            self.assertEqual(start['current'], ['已結案'])
            self.assertTrue(start['orderSummary'])
            documents.clear()

            # 從「已結案」點草稿：只換列表區。
            page.locator('.order-scope-tabs a.order-scope-tab--drafts').click()
            page.wait_for_function("() => document.querySelector('[data-order-results] #drafts')"
                                   " && !document.querySelector('[data-order-results]').hasAttribute('aria-busy')")
            drafts = page.evaluate(STATE)
            self.assertEqual(documents, [], '不應整頁載入')
            self.assertEqual(drafts['timeOrigin'], start['timeOrigin'])
            self.assertEqual(drafts['search'], '?drafts=1')
            self.assertEqual(drafts['hash'], '')
            self.assertEqual(drafts['scrollY'], start['scrollY'], '不應捲動')
            self.assertTrue(drafts['draftsInRegion'])
            self.assertEqual(drafts['draftsOutside'], 0)
            self.assertFalse(drafts['orderSummary'])
            self.assertEqual(drafts['current'], ['草稿'])
            self.assertEqual(drafts['focused'], '草稿')
            self.assertLessEqual(drafts['overflow'], 0, '不應出現水平捲動')
            self.assertIn('由草稿建立人接續填寫', page.locator('[data-order-results] #drafts').inner_text())

            # 再點一次草稿：已是選取中的頁籤，不重新載入。
            fetches = []
            page.on('request', lambda request: fetches.append(request.url) if '/orders/' in request.url else None)
            page.locator('.order-scope-tabs a.order-scope-tab--drafts').click()
            page.wait_for_timeout(300)
            self.assertEqual(fetches, [])

            # 點回「已結案」：換回已結案的訂單列表。
            page.locator('.order-scope-tabs a', has_text='已結案').click()
            page.wait_for_function("() => document.querySelector('[data-order-results] .order-list-summary')"
                                   " && !document.querySelector('[data-order-results]').hasAttribute('aria-busy')")
            closed = page.evaluate(STATE)
            self.assertEqual(documents, [], '不應整頁載入')
            self.assertEqual(closed['timeOrigin'], start['timeOrigin'])
            self.assertIn('tab=closed', closed['search'])
            self.assertNotIn('drafts', closed['search'])
            self.assertFalse(closed['draftsInRegion'])
            self.assertEqual(closed['current'], ['已結案'])
            self.assertEqual(closed['focused'], '已結案')
            self.assertEqual(closed['scrollY'], start['scrollY'])

            # 上一頁回到草稿頁籤。
            page.go_back()
            page.wait_for_function("() => document.querySelector('[data-order-results] #drafts')"
                                   " && !document.querySelector('[data-order-results]').hasAttribute('aria-busy')")
            self.assertEqual(page.evaluate(STATE)['current'], ['草稿'])
            self.assertEqual(errors, [])
        finally:
            browser.close()
            playwright.stop()

    def test_desktop(self):
        self.run_flow(1440, 900)

    def test_phone(self):
        self.run_flow(375, 812)
