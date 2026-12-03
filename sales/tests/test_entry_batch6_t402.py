"""T-402 優化第 6 批「入口與資訊集中」（使用者 2026-12-03 逐項決定）。

- B-07＋B-08：資料維護區最上方「日常作業」、手機「更多」待辦追蹤、營運總表頁首「原廠代墊／代轉」；車輛庫存與客戶查詢原位置不留。
- C-08：首頁「本月至今」摘要（營運總表同一份資料，頁面出來後才載入）；待刪除審核 0 筆改一行小字。
- C-14：報表頁首「匯出」總入口；C-15：給付頁車行標題列「N 台・已付／應付・看這家的台數報表」。
- C-03：本店人員每月業績與傭金（唯讀，方案 A）；B-01：營運總表「補助未申請」（方案 A）。
- B-09：列上已顯示欄位符合搜尋時就地標色；B-04：庫存「已放 N 天」；B-05：台數表「其中可賣」。
權限一律不放寬：沒有權限的帳號看不到新的金額與連結。
"""
import re
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import (LegacyImportBatch, LegacyImportRow, LegacySalesSnapshot, OrderOperationsProfile, SalesOrder,
                          SalesSource, Store, SubsidyItem, SubsidyProgram, VehicleColor, VehicleInventory,
                          VehicleModel)
from sales.reporting import payouts
from sales.reporting.models import ReportDefinition
from sales.reporting.payout_models import DealerPayoutEntry
from sales.services import operations_cockpit, staff_performance
from sales.services.order_filters import filter_order_analysis
from sales.templatetags.search_mark import search_hit
from sales.tests.test_finance_ledger import FinanceLedgerTestBase

PASSWORD = "Local-t402-entry-913!"


def limited_user(username, **grants):
    """grants：screen_key=(view, operate)；只開指定畫面。"""
    user = get_user_model().objects.create_user(username, password=PASSWORD)
    UserAccessState.objects.create(user=user, configured=True)
    for key, (view, operate) in grants.items():
        ScreenAccessGrant.objects.create(user=user, screen_key=key, view=view, operate=operate)
    return user


class MenuEntryTests(TestCase):
    """B-07＋B-08：日常作業列、手機待辦追蹤、營運總表頁首按鈕。"""

    def setUp(self):
        Store.objects.create(name="總店", code="MAIN")
        self.root = get_user_model().objects.create_superuser("admin", password=PASSWORD)

    def daily(self, html):
        return html.split('aria-label="日常作業"', 1)[1].split("</section>", 1)[0]

    def test_daily_row_lists_everyday_pages_and_moves_inventory_and_customers(self):
        self.client.force_login(self.root)
        html = self.client.get(reverse("dashboard")).content.decode()
        daily = self.daily(html)
        for url in (reverse("inventory_list"), reverse("inventory_stock_count"), reverse("customer_list"),
                    reverse("reconciliation_list"), reverse("manufacturer_advance_list"),
                    reverse("dealer_payout_list"), reverse("order_list") + "?attention=subsidy"):
            self.assertIn(f'href="{url}"', daily)
        for heading in ("庫存與客戶", "撥款與代墊", "車行給付", "補助"):
            self.assertIn(f"<h3>{heading}</h3>", daily)
        rest = html.split('aria-label="日常作業"', 1)[1].split("</section>", 1)[1].split('class="mobile-nav', 1)[0]
        self.assertNotIn(f'href="{reverse("inventory_list")}"', rest.split("mobile-data-popover", 1)[0])
        self.assertNotIn(f'href="{reverse("customer_list")}"', rest.split("mobile-data-popover", 1)[0])
        todo = html.split('class="mobile-data-popover__todo"', 1)[1].split("</div></div>", 1)[0]
        self.assertEqual(re.findall(r">([^<>]+)</a>", todo), ["撥款對帳", "原廠代墊／代轉", "車行給付"])

    def test_links_follow_existing_permissions(self):
        user = limited_user("t402-inventory", inventory=(True, False), dashboard=(True, False))
        self.client.force_login(user)
        html = self.client.get(reverse("dashboard")).content.decode()
        daily = self.daily(html)
        self.assertIn(f'href="{reverse("inventory_list")}"', daily)
        for hidden in ("reconciliation_list", "manufacturer_advance_list", "dealer_payout_list", "customer_list"):
            self.assertNotIn(f'href="{reverse(hidden)}"', html)
        # 待辦追蹤三頁都沒有權限：整塊沒有連結（CSS :has 隱藏）。
        todo = html.split('class="mobile-data-popover__todo"', 1)[1].split("</div></div>", 1)[0]
        self.assertNotIn("<a ", todo)

    def test_operations_header_links_manufacturer_advances_only_with_permission(self):
        self.client.force_login(self.root)
        html = self.client.get(reverse("operations_report")).content.decode()
        header = html.split('class="hero-actions ops-hero__actions"', 1)[1].split("</section>", 1)[0]
        self.assertIn(f'href="{reverse("manufacturer_advance_list")}">原廠代墊／代轉</a>', header)
        user = limited_user("t402-ops", operations=(True, False), dashboard=(True, False))
        self.client.force_login(user)
        html = self.client.get(reverse("operations_report")).content.decode()
        self.assertNotIn(reverse("manufacturer_advance_list"), html)


class SubsidyPendingTests(FinanceLedgerTestBase):
    """B-01：補助未申請的範圍、副標與連結。"""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Store.objects.create(name="總店", code="MAIN")
        cls.eco = SubsidyProgram.objects.create(name="示範環保局新購", category="local")
        cls.trade = SubsidyProgram.objects.create(name="示範汰舊換新", category="industry")

    def order(self, status="allocation_pending", items=("not_submitted",), program=None, closed=False, legacy=False):
        order = self.make_order(source_type="store", source=self.staff)
        SalesOrder.all_objects.filter(pk=order.pk).update(status=status, closed_at=timezone.now() if closed else None)
        for state in items:
            SubsidyItem.objects.create(order=order, program=program or self.eco, category="local",
                                       item_name=(program or self.eco).name, status=state)
        if legacy:
            batch = LegacyImportBatch.objects.create(import_type="operations", original_filename="t402.xlsx", file_size=0)
            row = LegacyImportRow.objects.create(batch=batch, sheet_name="銷貨", source_row=order.pk,
                                                 fingerprint=f"t402-{order.pk}")
            LegacySalesSnapshot.objects.create(order=order, import_row=row)
        return order

    def test_scope_counts_open_and_delivered_system_orders_only(self):
        waiting = self.order()
        delivered = self.order(status="delivered_docs_pending", program=self.trade)
        both = self.order(items=("not_submitted",))
        SubsidyItem.objects.create(order=both, program=self.trade, category="industry", item_name="示範汰舊換新")
        self.order(status="completed", closed=True)                      # 已確認結案
        self.order(status="cancelled")
        self.order(status="cancel_refund_pending")
        self.order(status="exception_closed")
        self.order(legacy=True)                                          # Excel 匯入
        self.order(items=("submitted",))                                 # 全部已申請
        self.order(items=())                                             # 沒有補助
        expected = {waiting.pk, delivered.pk, both.pk}
        self.assertEqual(set(operations_cockpit.subsidy_pending_orders().values_list("pk", flat=True)), expected)
        listed = filter_order_analysis(SalesOrder.objects.all(), {"attention": "subsidy"})
        self.assertEqual(set(listed.values_list("pk", flat=True)), expected)
        summary = operations_cockpit._subsidy_pending()
        self.assertEqual(summary["count"], 3)
        self.assertEqual(summary["programs"], [("示範汰舊換新", 2), ("示範環保局新購", 2)])

    def test_attention_item_sits_in_stuck_group_and_links_to_orders(self):
        self.order()
        cache.clear()
        flags = operations_cockpit.viewer_flags(_RootPolicy(), True)
        view = operations_cockpit.for_viewer(operations_cockpit.build("month", timezone.localdate()), flags)
        item = next(item for item in view["attention"] if item["key"] == "subsidy")
        self.assertEqual((item["label"], item["value"], item["unit"], item["group"]), ("補助未申請", 1, "張", "stuck"))
        self.assertEqual(item["detail"], "示範環保局新購 1")
        self.assertEqual(item["url"], reverse("order_list") + "?attention=subsidy")
        stuck = next(group for group in view["attention_groups"] if group["key"] == "stuck")
        self.assertIn("補助未申請", [row["label"] for row in stuck["items"]])

    def test_order_list_shows_subsidy_filter_chip(self):
        self.order()
        self.client.force_login(self.admin)
        response = self.client.get(reverse("order_list"), {"attention": "subsidy", "tab": "all"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "補助未申請")


class _RootPolicy:
    root = True

    def screen(self, *_args):
        return True

    def route(self, *_args, **_kwargs):
        return True

    def report(self, _report):
        return True


class StaffPerformanceTests(FinanceLedgerTestBase):
    """C-03：依來源人員、實際領牌月份加總傭金支出；權限比照車行給付。"""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Store.objects.create(name="總店", code="MAIN")
        cls.other = SalesSource.objects.create(name="示範業務乙", source_type="store", staff_commission=500)

    def registered(self, source, day, commission, *, status="completed", confirmed=True, **kwargs):
        order = self.make_order(source_type=kwargs.pop("source_type", "store"), source=source, **kwargs)
        SalesOrder.all_objects.filter(pk=order.pk).update(
            status=status, registration_date=day, registration_completed_at=timezone.now() if confirmed else None)
        OrderOperationsProfile.objects.filter(order=order).update(dealer_commission_expense=commission)
        return order

    def test_month_rows_totals_and_links(self):
        nov = date(2026, 11, 5)
        self.registered(self.staff, nov, 1500)
        self.registered(self.staff, nov + timedelta(days=10), 1200)       # 人工改過的金額照改過的算
        self.registered(self.other, nov, 500)
        self.registered(None, nov, 0)                                     # 沒有指定人員
        self.registered(self.staff, date(2026, 10, 31), 1500)             # 別的月份
        self.registered(self.staff, date(2026, 12, 1), 1500)
        self.registered(self.staff, nov, 1500, transaction_type=SalesOrder.TransactionType.PROXY_DELIVERY)
        self.registered(self.staff, nov, 1500, transaction_type=SalesOrder.TransactionType.PRIZE)
        self.registered(self.staff, nov, 1500, status="cancelled")
        self.registered(self.staff, nov, 1500, status="exception_closed")
        self.registered(self.staff, nov, 1500, confirmed=False)           # 只填預計日
        self.registered(self.dealer, nov, 2300, source_type="dealer")    # 車行單
        result = staff_performance.monthly(date(2026, 11, 1))
        rows = [(row["name"], row["count"], row["commission"]) for row in result["rows"]]
        self.assertEqual(rows, [("馭盛 王小明", 2, Decimal("2700")), ("示範業務乙", 1, Decimal("500"))])
        self.assertEqual(result["total"], {"count": 3, "commission": Decimal("3200")})
        self.assertEqual(result["unassigned"], 1)
        # 「看 N 張訂單」連到全部訂單同一批單，張數相同。
        self.client.force_login(self.admin)
        response = self.client.get(result["rows"][0]["url"])
        self.assertEqual(response.context["page_obj"].paginator.count, 2)

    def test_block_requires_dealer_payout_view_permission(self):
        self.registered(self.staff, timezone.localdate().replace(day=1), 1500)
        url = reverse("sales_source_staff_list")
        self.client.force_login(limited_user("t402-sources", sources=(True, False)))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "每月業績與傭金")
        self.assertNotContains(response, "傭金合計")
        self.client.force_login(limited_user("t402-payouts", sources=(True, False), dealer_payouts=(True, False)))
        response = self.client.get(url)
        self.assertContains(response, "每月業績與傭金")
        self.assertContains(response, "$1,500")
        self.assertNotContains(response, "看 1 張訂單")  # 沒有全部訂單權限：不給連結

    def test_month_param_is_kept_and_invalid_month_falls_back(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("sales_source_staff_list"), {"month": "2026-11"})
        self.assertContains(response, '<option value="2026-11" selected>2026 年 11 月</option>', html=False)
        response = self.client.get(reverse("sales_source_staff_list"), {"month": "壞掉"})
        self.assertEqual(response.context["staff_performance"]["value"], timezone.localdate().strftime("%Y-%m"))


class HomeSummaryTests(TestCase):
    """C-08：首頁摘要卡（延後載入）與權限；待刪除審核 0 筆一行小字。"""

    def setUp(self):
        cache.clear()
        Store.objects.create(name="總店", code="MAIN")
        self.root = get_user_model().objects.create_superuser("admin", password=PASSWORD)

    def test_root_gets_placeholder_and_fragment_with_amounts(self):
        self.client.force_login(self.root)
        home = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn(f'data-home-month="{reverse("dashboard_month_summary")}"', home)
        self.assertIn("home-month-summary.js", home)
        self.assertIn('class="home-task-quiet"', home)
        self.assertIn("待刪除審核 0 筆", home)
        self.assertNotIn('class="home-task is-pending" href="' + reverse("order_deletion_queue"), home)
        fragment = self.client.get(reverse("dashboard_month_summary"))
        self.assertEqual(fragment.status_code, 200)
        self.assertContains(fragment, "領牌台數")
        self.assertContains(fragment, "車款成交額")
        self.assertContains(fragment, "需要處理")
        self.assertContains(fragment, reverse("operations_report"))

    def test_fragment_hides_sales_without_finance_summary(self):
        self.client.force_login(limited_user("t402-dashboard", dashboard=(True, False)))
        self.assertIn("data-home-month", self.client.get(reverse("dashboard")).content.decode())
        fragment = self.client.get(reverse("dashboard_month_summary"))
        self.assertEqual(fragment.status_code, 200)
        self.assertContains(fragment, "領牌台數")
        self.assertNotContains(fragment, "車款成交額")

    def test_users_without_operations_report_see_nothing(self):
        self.client.force_login(limited_user("t402-orders", orders=(True, False)))
        self.assertNotIn("data-home-month", self.client.get(reverse("dashboard")).content.decode())
        self.assertIn(self.client.get(reverse("dashboard_month_summary")).status_code, (302, 403, 404))

    def test_top_three_follow_cockpit_order(self):
        view = {"pulse": {"count": {"value": 4, "chips": [{"label": "上月同期", "base": "2 台"}]},
                          "sales": {"value": 100, "chips": []}},
                "flags": {"operations": False}, "windows": {}, "generated_at": None,
                "attention": [{"severity": "red", "label": f"項目{index}"} for index in range(2)]
                + [{"severity": "amber", "label": "項目2"}, {"severity": "amber", "label": "項目3"}]}
        summary = operations_cockpit.home_summary(view)
        self.assertIsNone(summary["sales"])
        self.assertEqual(summary["count"]["chip"]["base"], "2 台")
        self.assertEqual((summary["attention"]["count"], summary["attention"]["red"]), (4, 2))
        self.assertEqual([item["label"] for item in summary["attention"]["top"]], ["項目0", "項目1", "項目2"])


class PayoutHeaderTests(TestCase):
    """C-15：標題列台數只算車、應付不含待結算台數獎金；報表連結看權限。"""

    def item(self, dealer, order, kind="commission", amount=1000, **fields):
        return payouts.PayoutItem(source_key=f"{kind}-{order}-{amount}", kind=kind, dealer=dealer, label="傭金",
                                  amount=Decimal(amount), order=SimpleNamespace(pk=order) if order else None, **fields)

    def test_vehicle_count_and_amounts(self):
        dealer = SimpleNamespace(pk=1, name="示範車行甲")
        paid = DealerPayoutEntry(paid=True, paid_amount=Decimal("1000"))
        items = [
            self.item(dealer, 11, entry=paid),
            self.item(dealer, 11, kind="reward", amount=500),
            self.item(dealer, 12, amount=1500),
            self.item(dealer, 13, amount=800, imported_before_start=True),      # 匯入前已結清
            self.item(dealer, None, kind="volume_bonus", amount=3000, settle_state="pending"),
        ]
        group = payouts.summarize(items)[0]
        self.assertEqual(group["vehicle_count"], 3)
        self.assertEqual(group["paid_total_amount"], Decimal("1800"))
        self.assertEqual(group["payable_amount"], Decimal("3800"))  # 1800 已付＋2000 未付；待結算 3000 不算
        self.assertEqual(group["settle_amount"], Decimal("3000"))

    def test_report_link_only_for_readers_of_count_report(self):
        from sales.reporting.payout_views import _count_report_links, _count_reports
        config = {"title": "電動車－台數統計", "reader_layout": "count_overview", "audience": "team", "cards": []}
        report = ReportDefinition.objects.create(draft=config, published=config, version=1)
        dealer = SimpleNamespace(pk=1, name="示範 車行甲")
        links = _count_report_links(_count_reports(_RootPolicy()), dealer, {"start": "2026-11-01", "end": ""})
        self.assertEqual(links, [{"title": "電動車－台數統計",
                                  "url": reverse("report_display", args=[report.pk])
                                  + "?legacy_dealer=%E7%A4%BA%E7%AF%84%E8%BB%8A%E8%A1%8C%E7%94%B2&start=2026-11-01"}])

        class NoReports(_RootPolicy):
            def report(self, _report):
                return False

        self.assertEqual(_count_report_links(_count_reports(NoReports()), dealer, {"start": "", "end": ""}), [])

    def test_page_header_line(self):
        Store.objects.create(name="總店", code="MAIN")
        root = get_user_model().objects.create_superuser("admin", password=PASSWORD)
        self.client.force_login(root)
        html = self.client.get(reverse("dealer_payout_list")).content.decode()
        self.assertNotIn("個項目</small>", html)


class ReportExportMenuTests(TestCase):
    """C-14：頁首「匯出」總入口。"""

    def setUp(self):
        from sales.reporting.views import initial_config
        Store.objects.create(name="總店", code="MAIN")
        self.root = get_user_model().objects.create_superuser("admin", password=PASSWORD)
        config = {**initial_config(), "audience": "team", "include_records": True}
        self.report = ReportDefinition.objects.create(draft=config, published=config, version=1)

    def test_menu_has_print_records_and_each_chart(self):
        self.client.force_login(self.root)
        html = self.client.get(reverse("report_display", args=[self.report.pk])).content.decode()
        menu = html.split("data-report-export-menu>", 1)[1].split("</details>", 1)[0]
        self.assertIn("data-report-print", menu)
        self.assertIn(reverse("report_records_export", args=[self.report.pk]), menu)
        self.assertIn("單張圖表（CSV）", menu)
        for index, card in enumerate(self.report.published["cards"]):
            self.assertIn(reverse("report_export", args=[self.report.pk, index]), menu)
            self.assertIn(card["title"], menu)
        heading = html.split('class="report-heading"', 1)[1].split("</header>", 1)[0]
        self.assertNotIn('class="button ghost" data-report-print', heading)

    def test_more_label_is_visible_next_to_overview_tools(self):
        from pathlib import Path
        script = Path("static/js/report-overview.js").read_text(encoding="utf-8")
        self.assertIn('<span class="report-overview-tools__label" aria-hidden="true">更多</span>', script)


class SearchMarkTests(TestCase):
    """B-09：只標列上已顯示、而且這次符合的欄位。"""

    def order(self, hits):
        from sales.services.order_search import prepare_terms
        return SimpleNamespace(search_row_hits=hits, search_mark_terms=prepare_terms(["e00003"]))

    def test_marks_matching_visible_field_with_note(self):
        html = search_hit(self.order({"引擎號碼"}), "DEMOE00003", "引擎號碼", "引擎號碼")
        self.assertEqual(html, 'DEMO<mark>E00003</mark><span class="search-hit-note">符合：引擎號碼</span>')
        self.assertEqual(search_hit(self.order({"引擎號碼"}), "DEMOE00003", "引擎號碼"), "DEMO<mark>E00003</mark>")

    def test_other_fields_and_plain_pages_stay_unchanged(self):
        self.assertEqual(search_hit(self.order({"車色"}), "DEMOE00003", "引擎號碼", "引擎號碼"), "DEMOE00003")
        self.assertEqual(search_hit(SimpleNamespace(), "DEMOE00003", "引擎號碼", "引擎號碼"), "DEMOE00003")
        self.assertEqual(search_hit(self.order({"引擎號碼"}), "<b>E00003", "引擎號碼"), "&lt;b&gt;<mark>E00003</mark>")

    def test_order_list_marks_order_number(self):
        Store.objects.create(name="總店", code="MAIN")
        root = get_user_model().objects.create_superuser("admin", password=PASSWORD)
        model = VehicleModel.objects.create(brand="SUZUKI", name="搜尋車型", energy_type="gas")
        with self.captureOnCommitCallbacks(execute=True):
            order = SalesOrder(source_type="store", order_date=date(2026, 11, 1), owner_type="company",
                               owner_name="搜尋測試公司", owner_id_number="83739807", vehicle_model=model,
                               color=VehicleColor.objects.create(vehicle_model=model, name="白"),
                               vehicle_price=Decimal("79800"), payment_type="cash", delivery_method="store_pickup")
            order.calculated_balance = order.calculate_balance()
            order.actual_balance = order.calculated_balance
            order.save()
        self.client.force_login(root)
        html = self.client.get(reverse("order_list"), {"q": order.number, "tab": "all"}).content.decode()
        self.assertIn(f"<mark>{order.number}</mark>", html)
        self.assertIn('<span class="search-hit-note">符合：訂單編號</span>', html)


class StockAgeAndSellableTests(TestCase):
    """B-04 已放 N 天（只給在庫的車）；B-05 其中可賣。"""

    def setUp(self):
        self.root = get_user_model().objects.create_superuser("admin", password=PASSWORD)
        self.store = Store.objects.create(name="總店", code="HQ")
        self.dealer = SalesSource.objects.create(name="示範車行甲", source_type="dealer")
        self.model = VehicleModel.objects.create(brand="SUZUKI", name="示範車", model_number="T402", model_year=2026,
                                                 energy_type="gas", displacement_cc=125)
        self.color = VehicleColor.objects.create(vehicle_model=self.model, name="白")
        self.serial = 0
        self.client.force_login(self.root)

    def vehicle(self, status=VehicleInventory.Status.AVAILABLE, days=10, dealer=None):
        self.serial += 1
        return VehicleInventory.objects.create(
            vehicle_model=self.model, color=self.color, engine_number=f"T402-{self.serial}", status=status,
            ownership_store=self.store, location_store=self.store, current_dealer=dealer,
            received_on=timezone.localdate() - timedelta(days=days))

    def test_stock_age_only_for_vehicles_on_hand(self):
        Status = VehicleInventory.Status
        today = timezone.localdate()
        self.assertEqual(operations_cockpit.stock_age(self.vehicle(days=89), today), {"days": 89, "alert": False})
        self.assertEqual(operations_cockpit.stock_age(self.vehicle(Status.RESERVED, days=90), today),
                         {"days": 90, "alert": True})
        self.assertEqual(operations_cockpit.stock_age(self.vehicle(Status.CONDITION_ISSUE, days=3), today)["days"], 3)
        for status in (Status.DELIVERED, Status.SOLD, Status.TRANSFERRED_OUT, Status.INACTIVE):
            self.assertIsNone(operations_cockpit.stock_age(self.vehicle(status), today))

    def test_list_and_edit_page_show_age(self):
        old = self.vehicle(days=120)
        self.vehicle(days=5)
        html = self.client.get(reverse("inventory_list")).content.decode()
        self.assertIn('<small class="stock-age is-alert">已放 120 天</small>', html)
        self.assertIn('<small class="stock-age">已放 5 天</small>', html)
        edit = self.client.get(reverse("inventory_edit", args=[old.pk])).content.decode()
        self.assertIn('<small class="stock-age is-alert">已放 120 天</small>', edit)
        self.assertFalse(hasattr(VehicleInventory, "stock_age_days"))  # 不存資料庫

    def test_stock_count_sellable_line_keeps_main_number(self):
        Status = VehicleInventory.Status
        self.vehicle()
        self.vehicle()
        self.vehicle(dealer=self.dealer)
        self.vehicle(Status.RESERVED)
        self.vehicle(Status.CONDITION_ISSUE)
        self.vehicle(Status.RESERVED, dealer=self.dealer)
        self.vehicle(Status.DELIVERED)
        response = self.client.get(reverse("inventory_stock_count"))
        html = response.content.decode()
        self.assertIn("<strong data-stock-total>6</strong>", html)
        self.assertIn("其中可賣 <b>3</b> 台（扣掉已配車 2、車況異常 1）<small>含放在車行 1 台</small>", html)
