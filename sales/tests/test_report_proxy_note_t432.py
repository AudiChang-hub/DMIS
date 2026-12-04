"""T-432 C-06（T-400，使用者 2026-12-04 選 A）：報表摘要在範圍內有代交車／中獎車時多一行，說明和營運總表領牌台數的差。
口徑不變（T-320）：報表照樣算進代交車、中獎車，只加說明。全部合成資料。"""
import re
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import ReportDefinition, SalesOrder, VehicleColor, VehicleModel
from sales.reporting.views import results
from sales.reporting.kpis import non_performance_note
from sales.reporting.source_templates import electric_vehicle_sales, total_vehicle_sales


def make_order(model, color, day, transaction_type="regular_new"):
    return SalesOrder.objects.create(
        source_type="store", order_date=day, registration_date=day, registration_completed_at=timezone.now(), owner_type="local",
        owner_name="合成車主", owner_id_number="A123456789", vehicle_model=model, color=color, vehicle_price=10000,
        actual_balance=10000, calculated_balance=10000, payment_type="cash", status="completed", transaction_type=transaction_type)


class NonPerformanceNoteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin", "admin@example.invalid", "Test-Only-123")
        model = VehicleModel.objects.create(brand="eReady", name="Fun", model_number="EV060L", energy_type="electric")
        color = VehicleColor.objects.create(vehicle_model=model, name="白")
        for day in (3, 4):
            make_order(model, color, date(2026, 10, day))
        for day in (5, 6, 7):
            make_order(model, color, date(2026, 11, day))
        cls.proxies = [make_order(model, color, date(2026, 11, day), "proxy_delivery") for day in (8, 9)]
        cls.config = total_vehicle_sales()
        cls.report = ReportDefinition.objects.create(draft=cls.config, published=cls.config, version=1)

    def setUp(self):
        self.client.force_login(self.admin)

    def note(self, filters, config=None, today=date(2026, 12, 4)):
        config = config or self.config
        return non_performance_note(config, filters, results(config, filters), today=today)

    def page(self, query=""):
        html = self.client.get(reverse("report_display", args=[self.report.pk]) + query).content.decode()
        return re.search(r'<section class="report-kpis".*?</section>', html, re.S).group(0)

    def test_single_month_explains_the_gap_to_operations_cockpit(self):
        self.assertEqual(self.note({"months": ["2026-11"]}),
                         "含代交車 2 台。營運總表的領牌台數不計代交車、中獎車，所以 11 月寫 3 台；兩邊的差就是這 2 台。")

    def test_prize_orders_are_named_and_counted(self):
        SalesOrder.objects.filter(pk=self.proxies[0].pk).update(transaction_type="prize")
        self.assertEqual(self.note({"months": ["2026-11"]}),
                         "含代交車 1 台、中獎車 1 台。營運總表的領牌台數不計代交車、中獎車，所以 11 月寫 3 台；兩邊的差就是這 2 台。")

    def test_other_year_names_the_year(self):
        self.assertIn("所以 2026 年 11 月寫 3 台", self.note({"months": ["2026-11"]}, today=date(2027, 1, 5)))

    def test_no_proxy_or_prize_means_no_line(self):
        self.assertEqual(self.note({"months": ["2026-10"]}), "")

    def test_ranges_the_cockpit_cannot_show_only_say_what_is_included(self):
        short = "含代交車 2 台。營運總表的領牌台數不計代交車、中獎車。"
        self.assertEqual(self.note({}), short)                                          # 全部期間
        self.assertEqual(self.note({"months": ["2026-10", "2026-11"]}), short)          # 多個月
        self.assertEqual(self.note({"months": ["2026-11"], "legacy_source": ["代交車"]}), short)  # 另有讀者篩選
        electric = electric_vehicle_sales()
        self.assertEqual(self.note({"months": ["2026-11"]}, config=electric), short)  # 報表固定範圍（電動車）

    def test_page_shows_line_and_numbers_stay_the_same(self):
        strip = self.page("?months=2026-11")
        self.assertIn('<p class="report-kpis__note">含代交車 2 台。營運總表的領牌台數不計代交車、中獎車，所以 ', strip)
        self.assertRegex(strip, r"所以 (2026 年 )?11 月寫 3 台；兩邊的差就是這 2 台。</p>")
        self.assertIn("<strong>5</strong>", strip)  # 報表照樣算進代交車（T-320）：台數 5

    def test_page_without_proxy_has_no_line(self):
        strip = self.page("?months=2026-10")
        self.assertNotIn("report-kpis__note", strip)
        self.assertNotIn("代交車", strip)
