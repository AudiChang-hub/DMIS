from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from sales.models import SalesOrder, VehicleModel, VehicleColor
from sales.services.order_sorting import COLUMNS, parse_sort, sort_orders


class OrderSortingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser('sort-admin', password='test-only')
        model = VehicleModel.objects.create(brand='測試', name='排序機種', energy_type='gas')
        color = VehicleColor.objects.create(vehicle_model=model, name='白')
        cls.orders = []
        for name, day in [('BetaSort',date(2020,1,1)), ('AlphaSort',date(2020,1,1)), ('AlphaSort',date(2020,1,2)), ('GammaSort',None)]:
            order = SalesOrder.objects.create(owner_name=name, owner_phone='0912345678', owner_address='合成測試地址', owner_id_number='A123456789', vehicle_model=model, color=color, established_on=day)
            cls.orders.append(order)

    def test_multi_direction_nulls_and_stable_ties(self):
        a,b,c,d = self.orders
        self.assertEqual(list(sort_orders(SalesOrder.objects.all(), ['established_on','owner_name'])), [b,a,c,d])
        self.assertEqual(list(sort_orders(SalesOrder.objects.all(), ['-established_on','-owner_name'])), [c,a,b,d])
        self.assertEqual(list(sort_orders(SalesOrder.objects.filter(owner_name='AlphaSort'), ['owner_name'])), [c,b])

    def test_whitelist_and_all_columns(self):
        self.assertEqual(parse_sort('bad,--number,number,-number,-established_on'), ['number','-established_on'])
        for key, _ in COLUMNS:
            with self.subTest(key=key):
                self.assertEqual(sort_orders(SalesOrder.objects.all(), [key]).count(), 4)
                self.assertEqual(len(list(sort_orders(SalesOrder.objects.all(), ['-'+key]))), 4)

    def test_registration_date_null_position_and_secondary_sort(self):
        a, b, c, d = self.orders
        SalesOrder.objects.filter(pk=a.pk).update(registration_date=date(2020, 1, 1))
        SalesOrder.objects.filter(pk=c.pk).update(registration_date=date(2020, 1, 2))
        orders = SalesOrder.objects.all()
        self.assertEqual(list(sort_orders(orders, ['registration_date', 'owner_name'])), [a, c, b, d])
        self.assertEqual(list(sort_orders(orders, ['-registration_date', 'owner_name'])), [b, d, c, a])
        self.assertEqual(list(sort_orders(orders, ['-registration_date', '-owner_name'])), [d, b, c, a])
        self.assertEqual(list(sort_orders(orders, ['owner_name', '-registration_date'])), [b, c, a, d])

    def test_registration_date_pagination_keeps_unregistered_orders(self):
        self.client.force_login(self.user)
        pending = self.orders[-1]
        SalesOrder.objects.exclude(pk=pending.pk).update(registration_date=date(2020, 1, 1))
        template = self.orders[0]
        for index in range(23):
            SalesOrder.objects.create(
                owner_name=f'PageSort{index}', owner_phone=template.owner_phone,
                owner_address=template.owner_address, owner_id_number=template.owner_id_number,
                vehicle_model=template.vehicle_model, color=template.color,
                registration_date=date(2020, 1, 2),
            )
        for token, pending_page in [('registration_date', 2), ('-registration_date', 1)]:
            seen = []
            for page in (1, 2):
                response = self.client.get(reverse('order_list'), {'sort': token, 'per_page': 25, 'page': page})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['page_obj'].paginator.count, 27)
                rows = list(response.context['orders'])
                seen.extend(order.pk for order in rows)
                if page == pending_page:
                    self.assertEqual(rows[0 if token.startswith('-') else -1].pk, pending.pk)
            self.assertEqual(len(set(seen)), 27)
            self.assertEqual(set(seen), set(SalesOrder.objects.values_list('pk', flat=True)))

    def test_profit_sort_matches_model_net_profit(self):
        # 金額一律存整數；排序用的資料庫淨利須與模型計算一致。
        for index, order in enumerate(self.orders):
            p = order.operations
            p.actual_disbursement = Decimal('100') + index
            p.legacy_card_fee_expense = Decimal('7')
            p.save()
        sorted_rows = list(sort_orders(SalesOrder.objects.select_related('operations'), ['-profit']))
        self.assertEqual([o.pk for o in sorted_rows], [o.pk for o in reversed(self.orders)])
        for order in sorted_rows:
            self.assertEqual(order._sort_profit, order.operations.net_profit)

    def test_view_preserves_sort_and_resets_page_links(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('order_list'), {'sort':'owner_name,-established_on','q':'AlphaSort','page':2,'per_page':25})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['sort_value'], 'owner_name,-established_on')
        self.assertEqual(list(response.context['orders']), [self.orders[2], self.orders[1]])
        self.assertContains(response, 'name="sort" value="owner_name,-established_on"', count=2)
        self.assertContains(response, '登出系統')
        for column in response.context['sort_columns']:
            self.assertNotIn('page', parse_qs(urlsplit(column['url']).query))
            self.assertIn('q=', column['url'])
        links = {column['key']:parse_qs(urlsplit(column['url']).query)['sort'][0] for column in response.context['sort_columns']}
        self.assertEqual(links['owner_name'], '-owner_name,-established_on')
        self.assertEqual(links['established_on'], 'owner_name,established_on')
        self.assertEqual(links['profit'], 'owner_name,-established_on,profit')
        self.assertNotContains(response, 'data-sort-append')
        self.assertNotContains(response, 'Shift')
        self.assertContains(response, '<th scope="col"', count=9)  # T-265：顏色併進機種欄，表頭少一欄
        self.assertContains(response, 'class="order-table-owner"', count=2)
        # T-402 B-09：搜尋符合的姓名就地標色（PM 12-03 同意）
        self.assertContains(response, f'<a class="order-owner-link" href="{reverse("order_detail", args=[self.orders[1].pk])}"><span class="order-owner-line"><strong><mark>AlphaSort</mark></strong><span class="payment-chip payment-chip--cash" title="付款方式：現金">現金</span></span><span class="order-number-stack"><small>{self.orders[1].number}</small><span class="order-origin order-origin--manual" title="在系統裡建立的訂單" data-order-origin="manual"><i class="order-origin__mark" aria-hidden="true"></i><b class="order-origin__label">手動開單</b><span class="visually-hidden">：在系統裡建立的訂單</span></span></span></a>', html=True)

    def test_merged_header_retains_number_sort_and_empty_colspan(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('order_list'), {'sort':'-number'})
        self.assertContains(response, '<th scope="col" aria-sort="descending">', count=1)
        self.assertContains(response, 'class="order-number-sort"')
        self.assertEqual(response.context['sort_number_column']['rank'], 1)
        empty = self.client.get(reverse('order_list'), {'q':'no-matching-order-xyz'})
        self.assertContains(empty, 'colspan="9"')  # T-265：顏色併進機種欄，少一欄

    def test_order_list_shows_payment_type_chip(self):
        # 1.71.0：全部訂單一眼分出現金／分期（附分期公司與期數，1.71.1）／刷卡，表格與手機卡片都有。
        a, b, c, d = self.orders
        SalesOrder.objects.filter(pk=a.pk).update(payment_type='installment', installment_periods=36, installment_company='裕融')
        SalesOrder.objects.filter(pk=b.pk).update(payment_type='card')
        self.client.force_login(self.user)
        page = self.client.get(reverse('order_list')).content.decode()
        self.assertEqual(page.count('payment-chip--installment'), 2, '表格與手機卡片各一次')
        self.assertIn('分期<small>裕融</small><small>36期</small>', page)
        self.assertEqual(page.count('payment-chip--card'), 2)
        self.assertEqual(page.count('payment-chip--cash'), 4)

    def test_order_list_splits_open_delivered_and_closed_tabs(self):
        # 1.72.1：進行中／已交車／已結案；1.80.0 起已交車要由人員「確認結案」才移到已結案。
        from django.utils import timezone
        from sales.models import SubsidyItem
        a, b, c, d = self.orders
        SalesOrder.objects.filter(pk__in=[a.pk, b.pk]).update(status=SalesOrder.Status.COMPLETED)
        SalesOrder.objects.filter(pk=a.pk).update(closed_at=timezone.now(), closed_by="tester")
        SalesOrder.objects.filter(pk=c.pk).update(status=SalesOrder.Status.DELIVERED_DOCS_PENDING)
        SubsidyItem.objects.create(order=b, category=SubsidyItem.Category.OTHER, item_name="汰舊換新")
        SubsidyItem.objects.create(order=a, category=SubsidyItem.Category.OTHER, item_name="新購補助",
                                   status=SubsidyItem.Status.SUBMITTED)
        self.client.force_login(self.user)
        response = self.client.get(reverse('order_list'), {'tab': 'open'})
        self.assertEqual(response.context['order_tab'], 'open')
        self.assertEqual({o.pk for o in response.context['orders']}, {d.pk})
        tabs = {tab['key']: tab for tab in response.context['order_tabs']}
        self.assertEqual([tabs[k]['count'] for k in ('open', 'delivered', 'closed')], [1, 2, 1])
        # 1.72.3：已取消（含取消待退款、例外結案）另成一個頁籤，不再混在進行中。
        self.assertEqual(tabs['cancelled']['count'], 0)
        SalesOrder.objects.filter(pk=d.pk).update(status=SalesOrder.Status.CANCEL_REFUND_PENDING)
        again = {tab['key']: tab for tab in self.client.get(reverse('order_list')).context['order_tabs']}
        self.assertEqual([again[k]['count'] for k in ('open', 'delivered', 'closed', 'cancelled')], [0, 2, 1, 1])
        cancelled = self.client.get(again['cancelled']['url'])
        self.assertEqual({o.pk for o in cancelled.context['orders']}, {d.pk})
        SalesOrder.objects.filter(pk=d.pk).update(status=SalesOrder.Status.ALLOCATION_PENDING)
        self.assertContains(response, 'aria-label="訂單分類"')
        # 1.72.3：頁籤切換只替換列表區（order-tabs.js），排序連結以事件委派處理，替換後仍可用。
        self.assertContains(response, 'data-order-results')
        self.assertContains(response, 'js/order-tabs.js')
        from pathlib import Path
        self.assertIn("document.addEventListener('click'", Path('static/js/order-sorting.js').read_text(encoding='utf-8'))
        delivered = self.client.get(tabs['delivered']['url'])
        self.assertEqual({o.pk for o in delivered.context['orders']}, {b.pk, c.pk})
        self.assertContains(delivered, '補助未申請 1 項')
        # 已完成但還沒確認結案：狀態標籤顯示「已交車／待結案」；訂單狀態本身不變。
        self.assertContains(delivered, 'status-pill status-close_pending">已交車／待結案</span>')
        self.assertEqual(SalesOrder.objects.get(pk=b.pk).display_status, '已交車／待結案')
        self.assertEqual(SalesOrder.objects.get(pk=b.pk).status, SalesOrder.Status.COMPLETED)
        self.assertEqual(SalesOrder.objects.get(pk=a.pk).display_status, '已結案')
        closed = self.client.get(tabs['closed']['url'])
        self.assertEqual({o.pk for o in closed.context['orders']}, {a.pk})
        # 補助狀態不會自動結案；人員確認結案後才移過去。
        SubsidyItem.objects.filter(order=b).update(status=SubsidyItem.Status.SUBMITTED)
        self.assertEqual({o.pk for o in self.client.get(tabs['closed']['url']).context['orders']}, {a.pk})
        SalesOrder.objects.filter(pk=b.pk).update(closed_at=timezone.now(), closed_by="tester")
        closed = self.client.get(tabs['closed']['url'])
        self.assertEqual({o.pk for o in closed.context['orders']}, {a.pk, b.pk})
        # 搜尋或狀態篩選時列出全部符合；切頁籤時移除狀態篩選、保留搜尋。
        linked = self.client.get(reverse('order_list'), {'status': 'completed', 'q': 'Sort'})
        self.assertEqual(linked.context['order_tab'], 'all')
        back = {tab['key']: tab for tab in linked.context['order_tabs']}['open']['url']
        self.assertNotIn('status=', back)
        self.assertIn('q=Sort', back)
        # 1.75.1：搜尋表單不帶目前頁籤，從預設「進行中」搜已結案訂單也找得到。
        search_form = response.content.decode().split('order-filter-bar', 1)[1].split('</form>', 1)[0]
        self.assertNotIn('name="tab"', search_form)

    def test_default_sort_by_registration_then_established_per_tab(self):
        # T-204（使用者 2026-11-17）：進行中／已交車／已結案沒指定排序時，
        # 領牌日期新→舊（未領牌排最前）→ 訂單成立日期新→舊 → pk；T-387（使用者 2026-12-02）起已取消也一樣。
        from django.utils import timezone
        template = self.orders[0]
        # 共用的 4 張單日期都放到最舊，只比對前 5 張。
        SalesOrder.objects.update(registration_date=date(2000, 1, 1), order_date=date(2000, 1, 1))

        def make(name, registered, established, order_day, **fields):
            order = SalesOrder.objects.create(
                owner_name=name, owner_phone=template.owner_phone, owner_address=template.owner_address,
                owner_id_number=template.owner_id_number, vehicle_model=template.vehicle_model,
                color=template.color, established_on=established, **fields)
            SalesOrder.objects.filter(pk=order.pk).update(registration_date=registered, order_date=order_day)
            return order

        old_reg = make('OldReg', date(2026, 1, 5), date(2026, 1, 1), date(2026, 3, 1))
        new_reg = make('NewReg', date(2026, 2, 5), date(2025, 12, 1), date(2026, 1, 1))
        no_reg_old = make('NoRegOld', None, date(2026, 1, 10), date(2026, 3, 9))
        no_reg_new = make('NoRegNew', None, date(2026, 2, 10), date(2026, 1, 9))
        tie_a = make('TieA', date(2026, 2, 5), date(2025, 12, 1), date(2026, 2, 1))
        expected = [no_reg_new, no_reg_old, tie_a, new_reg, old_reg]
        self.client.force_login(self.user)

        response = self.client.get(reverse('order_list'), {'tab': 'open'})
        self.assertEqual(response.context['order_tab'], 'open')
        self.assertEqual(list(response.context['orders'])[:5], expected)
        self.assertEqual(response.context['sort_value'], '')
        self.assertContains(response, '目前排序：預設（領牌日期由新到舊 → 訂單成立日期由新到舊）')

        for tab, status, closed in [('delivered', SalesOrder.Status.COMPLETED, None),
                                    ('closed', SalesOrder.Status.COMPLETED, timezone.now())]:
            with self.subTest(tab=tab):
                SalesOrder.objects.update(status=status, closed_at=closed)
                rows = self.client.get(reverse('order_list'), {'tab': tab})
                self.assertEqual(list(rows.context['orders'])[:5], expected)
                self.assertContains(rows, '目前排序：預設（領牌日期由新到舊 → 訂單成立日期由新到舊）')

        # T-387：已取消也改成領牌日期新→舊 → 訂單成立日期新→舊。
        SalesOrder.objects.update(status=SalesOrder.Status.CANCELLED, closed_at=None)
        cancelled = self.client.get(reverse('order_list'), {'tab': 'cancelled'})
        self.assertEqual(list(cancelled.context['orders'])[:5], expected)
        self.assertContains(cancelled, '目前排序：預設（領牌日期由新到舊 → 訂單成立日期由新到舊）')

        # 使用者自己點的排序不受預設影響。
        SalesOrder.objects.update(status=SalesOrder.Status.ALLOCATION_PENDING)
        custom = self.client.get(reverse('order_list'), {'sort': 'owner_name'})
        self.assertEqual(custom.context['sort_value'], 'owner_name')
        self.assertEqual([o.owner_name for o in custom.context['orders']],
                         ['AlphaSort', 'AlphaSort', 'BetaSort', 'GammaSort', 'NewReg', 'NoRegNew', 'NoRegOld', 'OldReg', 'TieA'])
        self.assertNotContains(custom, '目前排序：預設')
