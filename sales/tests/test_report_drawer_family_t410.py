"""T-410（使用者 12-03 選 B）：報表中心還只顯示型號代碼的三處，比照 T-407 改寫車種名稱。

1. 台數統計點車行展開的訂單清單（count_orders）：第一行車種 · 車色，下一行小字型號。
2. 車行／平台頁熱度格的側邊清單（heat_cell_orders）：同上。
3. 電動車／油車銷售統計的型號圖：標籤改「車種（型號）」，只對到唯一車種才換；
   配色依原型號文字（color_key）取色、和改前一致；分組鍵與圖表 CSV 仍是原型號。
全部為合成資料。
"""
import csv
import io
import re
from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import (
    LegacyImportBatch, LegacyImportRow, LegacySalesSnapshot, SalesOrder, SalesSource,
    VehicleColor, VehicleModel, VehicleModelFamily,
)
from sales.reporting.engine import card_result, validate_config
from sales.reporting.kpis import _swatch, reader_kpis
from sales.reporting.model_labels import family_model_labels
from sales.reporting.models import ReportDefinition
from sales.reporting.source_templates import SOURCE_TEMPLATES
from sales.reporting.views import publication_key, results

ROOT = Path(settings.BASE_DIR)


class T410Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin", "t410@example.invalid", "Test-Only-123")
        source = SalesSource.objects.create(name="測試車行", source_type="dealer")
        family = VehicleModelFamily.objects.create(brand="測試品牌", name="測試車種甲")
        cls.model = VehicleModel.objects.create(brand="測試品牌", name="測試車種甲", model_number="ZZ060T",
                                                energy_type="electric", family=family)
        # 同一個型號文字對到兩個不同車種：不換，維持型號。
        cls.twin_a = VehicleModel.objects.create(brand="測試品牌", name="測試雙胞甲", model_number="ZZ070W",
                                                 energy_type="electric",
                                                 family=VehicleModelFamily.objects.create(brand="測試品牌", name="測試雙胞甲"))
        cls.twin_b = VehicleModel.objects.create(brand="測試品牌", name="測試雙胞乙", model_number="ZZ070W", model_year=2025,
                                                 energy_type="electric",
                                                 family=VehicleModelFamily.objects.create(brand="測試品牌", name="測試雙胞乙"))
        # 匯入時沒對上主檔的歷史單：「歷史資料」佔位車型，車型名稱＝原始型號文字，沒有機種主檔。
        cls.placeholder = VehicleModel.objects.create(brand="歷史資料", name="ZZ-OLD9", model_number="ZZ-OLD9",
                                                      energy_type="electric", active=False)

        def order(name, model, day, color_name="測試白"):
            color = VehicleColor.objects.get_or_create(vehicle_model=model, name=color_name)[0]
            return SalesOrder.objects.create(
                source_type="dealer", source=source, commission_recipient=source, order_date=date(2026, 8, 15),
                registration_date=date(2026, 9, day), registration_completed_at=timezone.now(),
                owner_type="company", owner_name=name, owner_id_number="83739807",
                owner_phone="0900000000", owner_address="測試地址", vehicle_model=model, color=color,
                final_plate_number="", vehicle_price=1000, actual_balance=1000, calculated_balance=1000,
                payment_type="cash", status="completed")

        cls.new = order("測試車主甲", cls.model, 2)
        cls.new2 = order("測試車主乙", cls.model, 3)
        cls.twin = order("測試車主丙", cls.twin_a, 4)
        cls.legacy = order("測試車主丁", cls.placeholder, 5, "測試黑")
        batch = LegacyImportBatch.objects.create(import_type="operations", source_file="t410.xlsx", original_filename="t410.xlsx",
                                                 file_sha256="4" * 64, file_size=0, uploaded_by="tester")
        row = LegacyImportRow.objects.create(batch=batch, sheet_name="測試", source_row=1, fingerprint="9" * 64, action="create",
                                             mapped_data={"model_number": "ZZ-OLD9", "dealer_name_raw": "測試車行"})
        LegacySalesSnapshot.objects.create(order=cls.legacy, import_row=row)

    def setUp(self):
        self.client.force_login(self.admin)

    def publish(self, template):
        config = validate_config(SOURCE_TEMPLATES[template]())
        return ReportDefinition.objects.create(draft=config, published=config, version=1)


class DrawerFamilyTests(T410Base):
    """位置 1、2：兩個側邊清單。"""

    def test_count_drawer_shows_family_then_small_model_number(self):
        report = self.publish("electric-count")
        url = reverse("report_detail", args=[report.pk, 0])
        html = self.client.get(url, {"group": "__all__", "inline": "1", "view": "count", "label": "測試車行",
                                     "revision": publication_key(report)}).content.decode()
        self.assertIn("data-count-orders", html)
        self.assertIn("<span>車種 · 車色</span>", html)
        self.assertNotIn("車型 · 車色", html)
        cars = re.findall(r'<span class="report-count-orders__car">(.*?)</span>\n', html)
        self.assertIn('測試車種甲 · 測試白<small class="report-model-sub">ZZ060T</small>', cars)
        # 歷史單查不到車種：只顯示原始型號文字一行，不重複小字。
        self.assertIn("ZZ-OLD9 · 測試黑", cars)
        self.assertNotIn('<small class="report-model-sub">ZZ-OLD9</small>', html)

    def test_drawers_add_no_per_row_queries_for_family_names(self):
        """車種名稱由 select_related 一起取回，型號小字沿用已算好的型號值：不另查車種／車型，也不多算一次整列。"""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        count_report, heat_report = self.publish("electric-count"), self.publish("electric-dealer")
        heat_key = next(segment["key"] for row in self.client.get(reverse("report_display", args=[heat_report.pk])).context["results"][0]["rows"]
                        for segment in row["segments"])
        for report, params in ((count_report, {"group": "__all__", "view": "count"}), (heat_report, {"group": heat_key, "view": "cell"})):
            with self.subTest(view=params["view"]):
                url = reverse("report_detail", args=[report.pk, 0])
                params = {**params, "inline": "1", "revision": publication_key(report)}
                self.client.get(url, params)  # 暖機
                with CaptureQueriesContext(connection) as captured:
                    html = self.client.get(url, params).content.decode()
                rows = html.count("看訂單</a>")
                self.assertGreater(rows, 0)
                sqls = [query["sql"] for query in captured.captured_queries]
                self.assertFalse([sql for sql in sqls if re.search(r'FROM "sales_vehiclemodel(family)?" WHERE "sales_vehiclemodel(family)?"\."id" = ', sql)])
                # 每列原本（T-410 前）就有一次收款合計查詢；改後不可變成兩次。
                self.assertLessEqual(sum('FROM "sales_paymentrecord"' in sql for sql in sqls), rows)

    def test_heat_cell_drawer_shows_family_then_small_model_number(self):
        report = self.publish("electric-dealer")
        response = self.client.get(reverse("report_display", args=[report.pk]))
        result = response.context["results"][0]
        key = next(segment["key"] for row in result["rows"] for segment in row["segments"])
        html = self.client.get(reverse("report_detail", args=[report.pk, 0]),
                               {"group": key, "inline": "1", "view": "cell", "revision": publication_key(report)}).content.decode()
        self.assertIn("data-cell-orders", html)
        self.assertIn('<span>測試車種甲 · 測試白</span><small class="report-model-sub">ZZ060T</small>', html)
        self.assertIn("<span>ZZ-OLD9 · 測試黑</span></span>", html)
        self.assertNotIn(">ZZ060T · 測試白<", html)

    def test_sub_line_style_is_one_shared_rule(self):
        css = (ROOT / "static/css/report-overview.css").read_text(encoding="utf-8")
        self.assertEqual(css.count(".report-model-sub {"), 1)


class ModelChartLabelTests(T410Base):
    """位置 3：電動車／油車銷售統計的型號圖。"""

    def cards(self, template="electric"):
        report = self.publish(template)
        return report, results(report.published, {})

    def test_family_model_labels_only_for_unique_family(self):
        labels = family_model_labels({"ZZ060T", "ZZ070W", "ZZ-OLD9", "NOPE1", ""})
        self.assertEqual(labels, {"ZZ060T": "測試車種甲（ZZ060T）"})  # 多車種、名稱同型號、對不到都不換

    def test_donut_and_month_legend_use_family_label_but_keep_model_key(self):
        report, items = self.cards()
        donut = next(item for item in items if item["card"]["chart"] == "donut" and item["card"]["dimension"] == "legacy_model")
        rows = {row["color_key"]: row for row in donut["rows"]}
        self.assertEqual(rows["ZZ060T"]["label"], "測試車種甲（ZZ060T）")
        self.assertEqual(rows["ZZ060T"]["key"], "v:ZZ060T")          # 分組、點圖連動鍵不變
        self.assertEqual(rows["ZZ070W"]["label"], "ZZ070W")
        self.assertEqual(rows["ZZ-OLD9"]["label"], "ZZ-OLD9")
        month = next(item for item in items if item["card"]["chart"] == "stacked" and item["card"].get("series") == "legacy_model")
        legend = {item["color_key"]: item["label"] for item in month["series_legend"]}
        self.assertEqual(legend["ZZ060T"], "測試車種甲（ZZ060T）")
        segment = next(segment for row in month["rows"] for segment in row["segments"] if segment["color_key"] == "ZZ060T")
        self.assertEqual(segment["label"], "測試車種甲（ZZ060T）")
        self.assertTrue(segment["point_label"].endswith(" · 測試車種甲（ZZ060T）"))
        self.assertIn('"v:ZZ060T"', segment["key"])
        # 銷售來源的圖不受影響（沒有 color_key、標籤照舊）。
        source = next(item for item in items if item["card"]["chart"] == "donut" and item["card"]["dimension"] == "legacy_sales_source")
        self.assertTrue(all("color_key" not in row for row in source["rows"]))

    def test_colors_match_the_original_model_labels(self):
        report, items = self.cards()
        config = report.published
        for item in items:
            original = card_result(config, item["card"], {})   # 改前（未換標籤）的同一張圖
            self.assertEqual([row["color"] for row in item["rows"]], [row["color"] for row in original["rows"]])
            self.assertEqual([entry["color"] for entry in item["series_legend"]], [entry["color"] for entry in original["series_legend"]])
            for row, before in zip(item["rows"], original["rows"]):
                if "color_key" in row:
                    self.assertEqual(row["color_key"], before["label"])
                for segment, old in zip(row.get("segments", []), before.get("segments", [])):
                    self.assertEqual(segment["color"], old["color"])
                    if "color_key" in segment:
                        self.assertEqual(segment["color_key"], old["label"])
        # 摘要列色塊依型號鍵取色，和改前用型號標籤取色相同。
        for row in next(item for item in items if item["card"]["chart"] == "donut")["rows"]:
            self.assertEqual(_swatch(row), _swatch({"label": row["color_key"]}))

    def test_page_html_carries_color_key_and_kpi_uses_family_label(self):
        report = self.publish("electric")
        html = self.client.get(reverse("report_display", args=[report.pk])).content.decode()
        self.assertIn('data-color-key="ZZ060T" data-point-label="測試車種甲（ZZ060T）"', html)      # 圓餅
        self.assertIn('<span data-color-key="ZZ060T"><i', html)                                   # 月份圖圖例
        self.assertIn('data-color-key="ZZ060T" data-series-label="測試車種甲（ZZ060T）"', html)    # 月份圖每一段
        kpis = reader_kpis(results(report.published, {}))
        self.assertIn("測試車種甲（ZZ060T）", [tile["label"] for tile in kpis])

    def test_gasoline_page_also_relabels(self):
        VehicleModel.objects.update(energy_type="gas")
        _report, items = self.cards("gasoline")
        donut = next(item for item in items if item["card"]["chart"] == "donut" and item["card"]["dimension"] == "legacy_model")
        self.assertIn("測試車種甲（ZZ060T）", [row["label"] for row in donut["rows"]])

    def test_chart_csv_still_exports_raw_model_numbers(self):
        report, items = self.cards()
        for index, item in enumerate(items):
            if "legacy_model" not in (item["card"]["dimension"], item["card"].get("series")):
                continue
            for params in ({}, {"format": "csv"}):
                body = self.client.get(reverse("report_export", args=[report.pk, index]), params).content.decode("utf-8-sig")
                text = "\n".join(",".join(row) for row in csv.reader(io.StringIO(body)))
                self.assertIn("ZZ060T", text)
                self.assertNotIn("測試車種甲", text)

    def test_other_layouts_keep_raw_model_labels(self):
        config = validate_config(SOURCE_TEMPLATES["electric"]())
        config["reader_layout"] = "standard"
        items = results(config, {})
        donut = next(item for item in items if item["card"]["chart"] == "donut" and item["card"]["dimension"] == "legacy_model")
        self.assertIn("ZZ060T", [row["label"] for row in donut["rows"]])
        self.assertTrue(all("color_key" not in row for row in donut["rows"]))

    def test_every_overview_color_call_uses_the_model_key_first(self):
        js = (ROOT / "static/js/report-interactions.js").read_text(encoding="utf-8")
        self.assertEqual(js.count("colorOf(segment.dataset.colorKey || segment.dataset.seriesLabel"), 2)
        self.assertIn("overviewColor(row.dataset.colorKey || row.dataset.pointLabel", js)
        self.assertIn("overviewColor(entry.dataset.colorKey || entry.textContent.trim()", js)
        self.assertEqual(js.count("overviewColor(segment.dataset.colorKey || segment.dataset.seriesLabel"), 2)
        self.assertNotRegex(js, r"overviewColor\((row\.dataset\.pointLabel|entry\.textContent\.trim\(\)|segment\.dataset\.seriesLabel)")
