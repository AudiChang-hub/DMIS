"""T-432（T-400 線③，使用者 2026-12-04 決定）：報表中心說法。數字與口徑都不變，只改顯示文字。

- C-22（A）：依領牌日的報表，沒有領牌日的單寫「未領牌」；依成立日／版本日的照舊寫「日期未填寫」。
全部合成資料。
"""
from datetime import date

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import ReportDefinition, SalesOrder, VehicleColor, VehicleModel
from sales.reporting.engine import card_result, dimension_label
from sales.reporting.records import record_cells
from sales.reporting.source_templates import total_vehicle_sales


def make_order(model, color, *, registration_date=None, transaction_type="regular_new"):
    return SalesOrder.objects.create(
        source_type="store", order_date=date(2026, 10, 2), registration_date=registration_date,
        registration_completed_at=timezone.now() if registration_date else None, owner_type="local", owner_name="合成車主",
        owner_id_number="A123456789", vehicle_model=model, color=color, vehicle_price=10000, actual_balance=10000,
        calculated_balance=10000, payment_type="cash", status="completed", transaction_type=transaction_type)


class UndatedLabelTests(SimpleTestCase):
    def test_registration_basis_says_unregistered(self):
        for dimension in ("year", "month", "day"):
            with self.subTest(dimension=dimension):
                self.assertEqual(dimension_label(dimension, None, {}, basis="registration_date"), "未領牌")

    def test_other_bases_keep_date_unfilled(self):
        for basis in ("established_on", "order_date", None):
            with self.subTest(basis=basis):
                self.assertEqual(dimension_label("month", None, {}, basis=basis), "日期未填寫")
        # 非日期維度的空值說法不受 date_basis 影響。
        self.assertEqual(dimension_label("source", None, {}, basis="registration_date"), "本店／未指定通路")


class UnregisteredWordingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin", "admin@example.invalid", "Test-Only-123")
        cls.model = VehicleModel.objects.create(brand="eReady", name="Fun", model_number="EV060L", energy_type="electric")
        cls.color = VehicleColor.objects.create(vehicle_model=cls.model, name="白")
        for day in (3, 4):
            make_order(cls.model, cls.color, registration_date=date(2026, 10, day))
        cls.unregistered = make_order(cls.model, cls.color)

    def setUp(self):
        self.client.force_login(self.admin)

    def test_month_chart_row_and_total_unchanged(self):
        config = {**total_vehicle_sales(), "include_undated": True}
        card = {**config["cards"][0], "chart": "bar", "series": "", "dimension": "month"}
        result = card_result(config, card, {})
        self.assertEqual(result["count"], 3)  # 合計照算（A 案）
        self.assertIn(("未領牌", 1), [(row["label"], row["count"]) for row in result["rows"]])
        self.assertNotIn("日期未填寫", [row["label"] for row in result["rows"]])

    def test_established_basis_keeps_date_unfilled(self):
        SalesOrder.objects.filter(pk=self.unregistered.pk).update(established_on=None)
        config = {**total_vehicle_sales(), "include_undated": True, "date_basis": "established_on"}
        card = {**config["cards"][0], "chart": "bar", "series": "", "dimension": "month"}
        labels = [row["label"] for row in card_result(config, card, {})["rows"]]
        self.assertIn("日期未填寫", labels)
        self.assertNotIn("未領牌", labels)

    def test_record_cell_follows_basis(self):
        self.assertEqual(record_cells(self.unregistered, ["registration_date"], basis="registration_date")[0]["value"], "未領牌")
        self.assertEqual(record_cells(self.unregistered, ["registration_date"], basis="established_on")[0]["value"], "日期未填寫")
        self.assertEqual(record_cells(self.unregistered, ["registration_date"])[0]["value"], "日期未填寫")

    def test_total_sales_page_says_unregistered_in_chart_and_records(self):
        config = total_vehicle_sales()
        report = ReportDefinition.objects.create(draft=config, published=config, version=1)
        html = self.client.get(reverse("report_display", args=[report.pk])).content.decode()
        self.assertIn("未領牌", html)
        self.assertNotIn("日期未填寫", html)
