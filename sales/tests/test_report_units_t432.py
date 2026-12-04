"""T-432 C-25（T-400，使用者 2026-12-04 決定）：報表中心「訂單台數」的單位一律寫「台」，KPI 第一格「訂單」改「台數」，
圓餅中間「張訂單」改「台」。明細「共 N 張；每張訂單一列」、卡片底部「共 N 張訂單」、CSV 欄名照舊。全部合成資料。"""
import re
from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import ReportDefinition, SalesOrder, VehicleColor, VehicleModel
from sales.reporting.kpis import reader_kpis
from sales.reporting.source_templates import total_vehicle_sales

ROOT = Path(settings.BASE_DIR)


def card(chart, dimension, **extra):
    return {"chart": chart, "dimension": dimension, "metric": "count", "fixed_filters": {}, **extra}


def row(label, value, percentage=None):
    return {"label": label, "value": str(value), "display": f"{value:,}", "percentage": percentage}


class KpiUnitTests(SimpleTestCase):
    def test_count_tiles_say_tai(self):
        results = [
            {"card": card("stacked", "month"), "count": 9, "rows": [row("2026/10", 4), row("2026/11", 5)]},
            {"card": card("donut", "legacy_sales_source"), "count": 9, "rows": [row("馭盛", 4, 44.4), row("代交車", 2, 22.2)]},
        ]
        tiles = reader_kpis(results)
        self.assertEqual((tiles[0]["label"], tiles[0]["value"], tiles[0]["unit"]), ("台數", "9", "台"))
        self.assertEqual([tile["sub"] for tile in tiles[1:3]], ["4 台", "2 台"])
        self.assertEqual((tiles[3]["label"], tiles[3]["unit"]), ("單月最高", "台"))
        self.assertNotIn("張", str(tiles))

    def test_report_scripts_use_tai_for_order_count(self):
        for name in ("report-interactions.js", "report-pie.js", "report-heat.js", "report-analysis-views.js"):
            source = (ROOT / "static/js" / name).read_text(encoding="utf-8")
            with self.subTest(script=name):
                self.assertNotRegex(source, r"訂單台數['\"] \? ['\"] ?張")
                self.assertNotIn("張訂單", source)
        pie = (ROOT / "static/js/report-pie.js").read_text(encoding="utf-8")
        self.assertIn("chart.dataset.metricLabel === '訂單台數' ? '台' :", pie)
        matrix = (ROOT / "static/js/report-analysis-views.js").read_text(encoding="utf-8")
        self.assertIn("`${family.total.toLocaleString('zh-TW')} 台`", matrix)


class ReaderPageUnitTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin", "admin@example.invalid", "Test-Only-123")
        model = VehicleModel.objects.create(brand="eReady", name="Fun", model_number="EV060L", energy_type="electric")
        color = VehicleColor.objects.create(vehicle_model=model, name="白")
        for day in (3, 4):
            SalesOrder.objects.create(source_type="store", order_date=date(2026, 10, 2), registration_date=date(2026, 10, day),
                                      registration_completed_at=timezone.now(), owner_type="local", owner_name="合成車主",
                                      owner_id_number="A123456789", vehicle_model=model, color=color, vehicle_price=10000,
                                      actual_balance=10000, calculated_balance=10000, payment_type="cash", status="completed")

    def test_overview_page_counts_in_tai_and_order_lists_keep_zhang(self):
        self.client.force_login(self.admin)
        config = total_vehicle_sales()
        report = ReportDefinition.objects.create(draft=config, published=config, version=1)
        html = self.client.get(reverse("report_display", args=[report.pk])).content.decode()
        self.assertRegex(html, r'data-report-meta><b>2026/10</b> · 共 <b>2</b> 台</p>')
        self.assertIn('<small class="report-card-count">共 2 台</small>', html)
        kpis = re.search(r'<section class="report-kpis".*?</section>', html, re.S).group(0)
        self.assertIn('<dt class="report-kpi__label">台數</dt>', kpis)
        self.assertIn("<span>台</span>", kpis)
        self.assertIn("每月台數", kpis)
        self.assertIn("2026/10：2 台", kpis)
        self.assertNotIn("張", kpis)
        # 講訂單列、訂單清單的地方維持「張」。
        self.assertIn("共 2 張；每張訂單一列", html)
        self.assertIn("共 2 張訂單", html)
