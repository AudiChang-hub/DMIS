"""T-367：堆疊長條只畫前 N 個系列；每根長條另帶「未顯示」的系列與台數，給浮動框逐一列出。

長條配色、圖例、前 N 名規則都不變；匯出改為完整（圖上沒畫的系列也逐一匯出），黃色提示拿掉「未匯出」。
"""
import csv
import io
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import ReportDefinition, SalesOrder, SalesSource, VehicleColor, VehicleModel
from sales.reporting.engine import card_result
from sales.reporting.views import initial_config

# 型號（虛構）：台數（兩個月份同一年）。前 2 名是 QA101、QB102；QC103、QD104 不在圖上。
PLAN = {
    date(2026, 10, 5): {"QA101": 4, "QB102": 3},
    date(2026, 11, 5): {"QA101": 2, "QB102": 1, "QC103": 1, "QD104": 2},
}


class ReportHiddenSeriesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin", "admin@example.invalid", "Test-Only-123")
        source = SalesSource.objects.create(name="虛構車行", source_type="dealer")
        models = {}
        for name in ("QA101", "QB102", "QC103", "QD104"):
            model = VehicleModel.objects.create(brand="SUZUKI", name=f"虛構{name}", model_number=name, energy_type="gas")
            models[name] = (model, VehicleColor.objects.create(vehicle_model=model, name="白"))
        for day, counts in PLAN.items():
            for name, count in counts.items():
                model, color = models[name]
                for _ in range(count):
                    SalesOrder.objects.create(source_type="dealer", source=source, order_date=day, registration_date=day,
                        registration_completed_at=timezone.now(), owner_type="company", owner_name="合成車主",
                        owner_id_number="83739807", vehicle_model=model, color=color, vehicle_price=10000,
                        actual_balance=10000, calculated_balance=10000, payment_type="cash", status="completed")
        cls.config = {**initial_config(), "audience": "team"}

    def card(self, **changes):
        return {"title": "每月銷售型號", "dimension": "month", "metric": "count", "chart": "stacked", "formula": "",
                "limit": 24, "sort": "key_desc", "series": "legacy_model", "series_limit": 2, "series_other": False,
                "series_sort": "value", **changes}

    def row(self, result, label):
        return next(row for row in result["rows"] if row["label"] == label)

    def test_month_bar_lists_each_hidden_series(self):
        result = card_result(self.config, self.card(), {})
        november = self.row(result, "2026/11")
        self.assertEqual([s["label"] for s in november["segments"]], ["QA101", "QB102"])
        self.assertEqual([(s["label"], s["display"]) for s in november["hidden_segments"]], [("QD104", "2"), ("QC103", "1")])
        shown = sum(int(s["value"]) for s in november["segments"] + november["hidden_segments"])
        self.assertEqual(shown, int(november["value"]))
        self.assertEqual(self.row(result, "2026/10")["hidden_segments"], [])

    def test_year_bar_lists_each_hidden_series(self):
        result = card_result(self.config, self.card(), {"_card_grain": "year"})
        year = self.row(result, "2026")
        self.assertEqual([(s["label"], s["display"]) for s in year["hidden_segments"]], [("QD104", "2"), ("QC103", "1")])
        self.assertEqual(sum(int(s["value"]) for s in year["segments"] + year["hidden_segments"]), int(year["value"]))

    def test_merged_other_series_keeps_single_segment(self):
        result = card_result(self.config, self.card(series_other=True), {})
        november = self.row(result, "2026/11")
        self.assertEqual(november["hidden_segments"], [])
        self.assertEqual(november["segments"][-1]["label"], "其他系列（合併）")

    def report(self):
        config = {**self.config, "cards": [self.card()]}
        return ReportDefinition.objects.create(draft=config, published=config, version=1)

    def test_page_carries_hidden_series_but_legend_unchanged(self):
        report = self.report()
        self.client.force_login(self.admin)
        page = self.client.get(reverse("report_display", args=[report.pk])).content.decode()
        self.assertIn('data-stack-hidden data-hidden-label="QD104" data-hidden-value="2" data-hidden-display="2"', page)
        legend = page.split('class="report-series-legend"', 1)[1].split("</div>", 1)[0]
        self.assertNotIn("QC103", legend)
        self.assertNotIn("QD104", legend)
        notice = page.split('依系列排序顯示前 2 個', 1)[1].split("</p>", 1)[0]
        self.assertNotIn("未匯出", notice)
        self.assertIn("匯出也是完整資料", notice)

    def test_export_includes_every_series_and_sums_to_total(self):
        report = self.report()
        self.client.force_login(self.admin)
        for query in ({}, {"format": "csv"}):
            response = self.client.get(reverse("report_export", args=[report.pk, 0]), query)
            rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
            data = [row for row in rows if len(row) == 3 and row[0] in ("2026/10", "2026/11")]
            self.assertEqual(sorted((row[0], row[1], row[2]) for row in data if row[0] == "2026/11"),
                             [("2026/11", "QA101", "2"), ("2026/11", "QB102", "1"), ("2026/11", "QC103", "1"), ("2026/11", "QD104", "2")])
            self.assertEqual(sum(int(row[2]) for row in data), sum(sum(counts.values()) for counts in PLAN.values()))
            notes = [row for row in rows if row and row[0] == "細分系列"]
            if "format" in query:
                self.assertEqual(notes, [])
            else:
                self.assertEqual(len(notes), 1)
                self.assertNotIn("未匯出", notes[0][1])
                self.assertIn("匯出含全部", notes[0][1])
