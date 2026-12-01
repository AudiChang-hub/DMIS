"""T-363 營運總表點擊統一成側邊明細（使用者 2026-11-30：一次做完、對帳頁列例外）。

- 卡片上的數字、項目帶 data-drawer-open（側邊明細片段），href 仍是完整頁；側邊明細的張數和完整頁相同。
- 新篩選（通路、能源、付款、車型、帳齡區間、淨利待補、未領牌）全部訂單也吃，「開完整頁」帶得過去。
- 對帳頁兩個入口照常換頁並標「整頁 ↗」；卡片標題列連結不開側邊。
- 權限比照各自的完整頁。
"""
import re
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from sales.models import IncentiveCampaign, OrderOperationsProfile as OperationsProfile, PaymentRecord, SalesOrder
from sales.services import operations_cockpit
from sales.services.order_filters import filter_order_analysis, parse_aging
from sales.templatetags.ops_drawer import drawer_url
from django.test import TestCase

from sales.tests import test_operations_cockpit as cockpit_tests

make_vehicle = cockpit_tests.make_vehicle
_Cockpit = cockpit_tests.CockpitTests


class Base(TestCase):
    """借用營運總表測試的合成資料（不繼承它的測試）。"""
    setUpTestData = classmethod(_Cockpit.setUpTestData.__func__)
    make_order = _Cockpit.make_order
    make_energy_orders = _Cockpit.make_energy_orders
    user_with = _Cockpit.user_with

    def setUp(self):
        cache.clear()


del _Cockpit   # 不讓測試探索把營運總表的測試在這個模組再跑一次


def query(url):
    return dict(parse_qsl(urlsplit(url).query))


def matched(url):
    return filter_order_analysis(SalesOrder.objects.all(), query(url)).count()


class DrawerUrlTests(Base):
    def test_maps_full_pages_to_drawers_and_keeps_query(self):
        self.assertEqual(drawer_url("/orders/?risk=refund&pay=cash"), "/operations/drawer/orders/?risk=refund&pay=cash")
        self.assertEqual(drawer_url(reverse("inventory_shortage")), "/operations/drawer/inventory/?view=shortage")
        self.assertEqual(drawer_url("/orders/?txn=performance", show="profit"), "/operations/drawer/orders/?txn=performance&show=profit")
        self.assertEqual(drawer_url("/orders/?show=profit", show=""), "/operations/drawer/orders/")
        # 對帳頁是例外（T-363），對不到就不開側邊。
        self.assertEqual(drawer_url(reverse("reconciliation_list") + "?status=pending"), "")
        self.assertEqual(drawer_url("/no-such-page/"), "")
        self.assertEqual(drawer_url(""), "")

    def test_parse_aging(self):
        self.assertEqual(parse_aging("0-7"), (0, 7))
        self.assertEqual(parse_aging("31-"), (31, None))
        for bad in ("", "7", "a-b", "9-3"):
            self.assertIsNone(parse_aging(bad), bad)


class DrawerCountTests(Base):
    """側邊明細的張數＝卡片數字＝全部訂單同條件的張數。"""

    def test_mix_movers_energy_and_aging_links_match_card_counts(self):
        today = timezone.localdate()
        self.make_energy_orders(today)
        self.make_order(today, payment_type=SalesOrder.PaymentType.INSTALLMENT)
        data = operations_cockpit.build("month", today)
        for key, mix in data["mix"].items():
            for row in mix["rows"]:
                for part in row["parts"]:
                    self.assertEqual(matched(part["url"]), part["count"], (key, row["label"], part["label"]))
        self.assertTrue(data["movers"])
        for row in data["movers"]:
            self.assertEqual(matched(row["current_url"]), row["current"], row["name"])
            self.assertEqual(matched(row["last_year_url"]), row["last_year"], row["name"])
        for row in data["energy"]["rows"]:
            self.assertEqual(matched(row["registered_url"]), row["registered"], row["key"])
            self.assertEqual(matched(row["pending_url"]), row["pending"], row["key"])
            for stage in row["stages"]:
                self.assertEqual(matched(stage["url"]), stage["count"], (row["key"], stage["key"]))
        electric = data["energy"]["rows"][1]
        self.assertEqual((electric["registered"], electric["pending"]), (2, 1))   # 輕型也算電車

    def test_receivable_aging_buckets_link_to_same_orders(self):
        today = timezone.localdate()
        for days in (2, 10, 40, 50):
            order = self.make_order(today - timedelta(days=days), status="completed",
                                    delivered_at=timezone.now() - timedelta(days=days))
            PaymentRecord.objects.create(order=order, expected_amount=500, received_amount=100, confirmed=True)
        aging = operations_cockpit.build("month", today)["money"]["aging"]
        self.assertEqual([bucket["count"] for bucket in aging], [1, 1, 2])
        for bucket in aging:
            self.assertEqual(query(bucket["url"])["aging"], bucket["key"])
            self.client.force_login(self.admin)
            response = self.client.get(drawer_url(bucket["url"]))
            self.assertEqual(response.context["total"], bucket["count"], bucket["label"])

    def test_profit_pending_link_and_profit_column(self):
        today = timezone.localdate()
        ready = self.make_order(today)
        pending = self.make_order(today)
        OperationsProfile.objects.filter(order=pending).update(vehicle_cost=0)
        pulse = operations_cockpit.build("month", today)["pulse"]
        self.assertEqual(pulse["profit"]["pending"], 1)
        self.client.force_login(self.user_with("orders", "profit"))   # 淨利只認明確授權（admin 帳號以外）
        response = self.client.get(drawer_url(pulse["profit"]["pending_url"], show="profit"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total"], pulse["profit"]["pending"])
        self.assertTrue(response.context["show_profit"])
        self.assertEqual([order.pk for order in response.context["orders"]], [pending.pk])
        self.assertNotEqual(ready.pk, pending.pk)
        self.assertContains(response, "data-profit-value")
        # 開完整頁不帶 show（全部訂單不認得它），其他條件照帶。
        full = response.context["full_url"]
        self.assertNotIn("show=", full)
        self.assertIn("profit=pending", full)
        self.assertEqual(self.client.get(full).status_code, 200)

    def test_kpi_count_drawer_matches_order_list(self):
        today = timezone.localdate()
        for _ in range(3):
            self.make_order(today)
        self.make_order(today, status="cancelled")
        self.client.force_login(self.admin)
        page = self.client.get(reverse("operations_report"))
        cockpit = page.context["cockpit"]
        url = cockpit["pulse"]["count"]["url"]
        drawer = self.client.get(drawer_url(url))
        self.assertEqual(drawer.context["total"], cockpit["pulse"]["count"]["value"])
        self.assertEqual(self.client.get(url).context["page_obj"].paginator.count, drawer.context["total"])
        self.assertContains(page, 'data-drawer-open="%s"' % drawer_url(url).replace("&", "&amp;"))


class DrawerPageTests(Base):
    def report_html(self, user=None):
        self.client.force_login(user or self.admin)
        response = self.client.get(reverse("operations_report"))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_every_endpoint_renders_with_full_page_link(self):
        today = timezone.localdate()
        self.make_order(today)
        model_vehicle = make_vehicle(self.model, self.color, "available", 1, received_on=today - timedelta(days=120))
        IncentiveCampaign.objects.create(name="合成獎勵", effective_from=today - timedelta(days=3),
                                         effective_to=today + timedelta(days=5), active=True)
        self.client.force_login(self.admin)
        for name, params in (("ops_drawer_orders", "?txn=performance"), ("ops_drawer_orders", "?drafts=1"),
                             ("ops_drawer_inventory", ""), ("ops_drawer_inventory", "?view=shortage"),
                             ("ops_drawer_inventory", "?view=slow"), ("ops_drawer_payouts", ""),
                             ("ops_drawer_dealer_credit", ""), ("ops_drawer_campaigns", "?ending_within=30"),
                             ("ops_drawer_volume_bonus", "")):
            response = self.client.get(reverse(name) + params)
            self.assertEqual(response.status_code, 200, (name, params))
            self.assertContains(response, "data-drawer-full=", msg_prefix=f"{name}{params}")
            self.assertNotContains(response, "<html", msg_prefix=name)     # 只回片段
        inventory = self.client.get(reverse("ops_drawer_inventory") + "?age_min=90&sort=received_asc")
        self.assertEqual(inventory.context["total"], 1)
        self.assertContains(inventory, reverse("inventory_edit", args=[model_vehicle.pk]))
        campaigns = self.client.get(reverse("ops_drawer_campaigns") + "?ending_within=30")
        self.assertContains(campaigns, "合成獎勵")
        self.assertContains(campaigns, "剩 5 天")

    # 單子放在今天往前 3、5 天，「車型貢獻」要本月有領牌單；固定在月中，每月 1–3 號才不會落到上個月（T-372）。
    @patch("django.utils.timezone.now", return_value=datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Asia/Taipei")))
    def test_card_items_open_drawer_and_reconciliation_stays_full_page(self, _now):
        today = timezone.localdate()
        installment = self.make_order(today - timedelta(days=3), status="completed",
                                      payment_type=SalesOrder.PaymentType.INSTALLMENT)
        PaymentRecord.objects.create(order=installment, receipt_kind="lender", expected_amount=500, received_amount=0)
        owing = self.make_order(today - timedelta(days=5), status="completed", delivered_at=timezone.now() - timedelta(days=5))
        PaymentRecord.objects.create(order=owing, expected_amount=500, received_amount=100, confirmed=True)
        self.make_order(status="allocation_pending")
        html = self.report_html()
        drawers = re.findall(r'data-drawer-open="([^"]+)"', html)
        self.assertTrue(any("/operations/drawer/orders/" in url for url in drawers))
        for expected in ("risk=unsettled_delivered", "aging=0-7", "status=unregistered", "energy_group=electric",
                         "source_type=store", "pay_type=cash", "vehicle_model="):
            self.assertTrue(any(expected in url for url in drawers), expected)
        # 對帳頁：沒有 data-drawer-open，標「整頁 ↗」。
        recon = reverse("reconciliation_list")
        self.assertNotIn(f'data-drawer-open="{recon}', html)
        for link in re.findall(r'<a [^>]*href="%s[^"]*"[^>]*>' % re.escape(recon), html):
            self.assertNotIn("data-drawer-open", link)
        self.assertIn("整頁 ↗", html)
        # 卡片標題列連結照舊換頁。
        heads = re.findall(r'<header class="ops-card__head">.*?</header>', html, re.S)
        self.assertTrue(heads)
        for head in heads:
            self.assertNotIn("data-drawer-open", head)

    def test_drawers_follow_full_page_permissions(self):
        today = timezone.localdate()
        self.make_order(today)
        viewer = self.user_with("operations")
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(reverse("ops_drawer_dealer_credit")).status_code, 200)
        for name in ("ops_drawer_orders", "ops_drawer_inventory", "ops_drawer_payouts", "ops_drawer_campaigns",
                     "ops_drawer_volume_bonus"):
            self.assertIn(self.client.get(reverse(name)).status_code, (302, 403), name)
        html = self.report_html(viewer)
        self.assertNotIn("/operations/drawer/orders/", html)   # 看不到全部訂單就不給訂單明細

    def test_profit_column_needs_profit_permission(self):
        today = timezone.localdate()
        self.make_order(today)
        viewer = self.user_with("orders")
        self.client.force_login(viewer)
        response = self.client.get(reverse("ops_drawer_orders") + "?profit=pending&show=profit")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["show_profit"])
        self.assertNotIn("profit=", response.context["full_url"])
        self.assertNotContains(response, "data-profit-value")


class OrderListNewFiltersTests(Base):
    """新篩選在全部訂單顯示成「已套用篩選條件」，張數和側邊明細相同。"""

    def test_order_list_accepts_new_filters(self):
        today = timezone.localdate()
        self.make_order(today)
        self.make_order(today, model=self.ev)
        self.make_order(status="allocation_pending")
        self.client.force_login(self.admin)
        for params, count, label in (("?energy_group=electric&business_only=1", 1, "能源「電動（含輕型、微型）」"),
                                     ("?status=unregistered", 1, None),
                                     (f"?vehicle_model={self.model.name}&date_from={today}&date_to={today}", 1,
                                      f"車型「{self.model.name}」"),
                                     ("?source_type=store", 3, "通路「本店」")):
            response = self.client.get(reverse("order_list") + params)
            self.assertEqual(response.status_code, 200, params)
            self.assertEqual(response.context["page_obj"].paginator.count, count, params)
            if label:
                self.assertContains(response, label)
            drawer = self.client.get(reverse("ops_drawer_orders") + params)
            self.assertEqual(drawer.context["total"], count, params)
