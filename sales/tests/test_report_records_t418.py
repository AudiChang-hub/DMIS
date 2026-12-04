"""T-418 線②（使用者 12-04）：報表中心內建報表頁的來源訂單明細。
D：閱讀版型的畫面與明細 CSV 不顯示「收款價」「歷史公司禮券／匯款」「歷史平台贈品」「歷史公司贈品」；資料庫與報表設定不動；
   口徑說明改短版（自訂報表維持原文）；設計器在這四欄旁加小字。
G：不調欄序，桌機（表格排版）凍結前幾欄——電動車／油車頁五欄、其他內建頁（含台數統計）四欄；自訂報表不凍結。"""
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
from sales.reporting.engine import validate_config
from sales.reporting.models import ReportDefinition
from sales.reporting.records import RECORD_COLUMNS, RECORD_NOTE, record_context, visible_record_columns
from sales.reporting.source_templates import (
    dealer_counts, dealer_sales, electric_platform_sales, electric_vehicle_sales, gasoline_vehicle_sales, total_vehicle_sales,
)
from sales.reporting.views import initial_config

HIDDEN = ("historical_received_price", "legacy_gift_card", "legacy_platform_gift", "legacy_premium")
HIDDEN_LABELS = ("收款價", "歷史公司禮券／匯款", "歷史平台贈品", "歷史公司贈品")


class ReportRecordsT418Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin", "t418@example.invalid", "Test-Only-123")
        source = SalesSource.objects.create(name="測試車行", source_type="dealer")
        family = VehicleModelFamily.objects.create(brand="測試品牌", name="測試車種甲")
        model = VehicleModel.objects.create(brand="測試品牌", name="測試車種甲", model_number="ZZ060T", energy_type="electric", family=family)
        color = VehicleColor.objects.create(vehicle_model=model, name="測試白")
        orders = [SalesOrder.objects.create(
            source_type="dealer", source=source, order_date=date(2026, 8, 15), registration_date=date(2026, 9, day),
            registration_completed_at=timezone.now(), owner_type="company", owner_name=f"測試車主{day}", owner_id_number="83739807",
            owner_phone="0900000000", owner_address="測試地址", vehicle_model=model, color=color, final_plate_number=f"TST-{day:04d}",
            vehicle_price=1000, actual_balance=1000, calculated_balance=1000, payment_type="cash", status="completed") for day in (1, 2)]
        batch = LegacyImportBatch.objects.create(import_type="operations", source_file="t418.xlsx", original_filename="t418.xlsx",
                                                 file_sha256="4" * 64, file_size=0, uploaded_by="tester")
        row = LegacyImportRow.objects.create(batch=batch, sheet_name="測試", source_row=1, fingerprint="5" * 64, action="create",
                                             mapped_data={"model_number": "ZZ060T", "dealer_name_raw": "測試車行"},
                                             raw_data={"收款價": 54321, "公司禮卷、匯款": "禮券甲", "平台贈品": "機油", "其他": "安全帽"})
        LegacySalesSnapshot.objects.create(order=orders[0], import_row=row, historical_received_price=54321)
        cls.electric = validate_config(electric_vehicle_sales())

    def section(self, config):
        report = ReportDefinition.objects.create(draft=config, published=config, version=1)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("report_display", args=[report.pk]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        section = html[html.index('id="source-records"'):]
        return report, section[:section.index("</section>")]

    # ── D ──
    def test_reader_layouts_hide_four_historical_columns_but_custom_reports_keep_them(self):
        for factory in (total_vehicle_sales, electric_vehicle_sales, gasoline_vehicle_sales, electric_platform_sales, dealer_sales):
            config = validate_config(factory())
            with self.subTest(factory.__name__):
                self.assertFalse(set(HIDDEN) & set(visible_record_columns(config)))
                labels = [header["label"] for header in record_context(config, {})["records_sort_headers"]]
                self.assertFalse(set(HIDDEN_LABELS) & set(labels))
                # 報表設定本身不動：欄位仍在 records_columns 裡。
                self.assertTrue(set(HIDDEN) & set(config["records_columns"]))
        custom = {**initial_config(), "include_records": True, "records_columns": ["number", *HIDDEN, "total_received"]}
        self.assertEqual(visible_record_columns(custom), ["number", *HIDDEN, "total_received"])
        labels = [header["label"] for header in record_context(custom, {})["records_sort_headers"]]
        self.assertEqual(labels, ["訂單編號", *HIDDEN_LABELS, "DMIS 已確認實收"])

    def test_electric_extra_toggle_counts_only_remaining_columns(self):
        context = record_context(self.electric, {})
        self.assertEqual(context["records_extra_count"], 4)
        extra = [header["label"] for header in context["records_sort_headers"] if header["extra"]]
        self.assertEqual(extra, ["引擎／車身號碼", "油車／電車分類", "能源別", "收款狀態"])

    def test_record_note_is_short_for_reader_layouts_and_original_for_custom_reports(self):
        short = record_context(self.electric, {})["records_note"]
        self.assertNotEqual(short, RECORD_NOTE)
        for word in ("收款價", "禮券", "贈品"):
            self.assertNotIn(word, short)
        self.assertIn("不輸出證件", short)
        custom = {**initial_config(), "include_records": True, "records_columns": ["number"]}
        self.assertEqual(record_context(custom, {})["records_note"], RECORD_NOTE)

    def test_csv_hides_columns_and_uses_short_note_for_built_in_reports(self):
        report, section = self.section(self.electric)
        for label in HIDDEN_LABELS:
            self.assertNotIn(label, section)
        self.assertIn("顯示其他 4 欄", section)
        rows = list(csv.reader(io.StringIO(self.client.get(reverse("report_records_export", args=[report.pk])).content.decode("utf-8-sig"))))
        self.assertFalse(set(HIDDEN_LABELS) & set(rows[3]))
        self.assertNotIn("54321", [cell for row in rows[4:] for cell in row])
        self.assertEqual(rows[2][1], record_context(self.electric, {})["records_note"])
        custom = {**initial_config(), "include_records": True, "records_columns": ["number", *HIDDEN]}
        report = ReportDefinition.objects.create(draft=custom, published=custom, version=1)
        rows = list(csv.reader(io.StringIO(self.client.get(reverse("report_records_export", args=[report.pk])).content.decode("utf-8-sig"))))
        self.assertEqual(rows[3], ["訂單編號", *HIDDEN_LABELS])
        self.assertEqual(rows[2][1], RECORD_NOTE)
        self.assertIn("54321", [cell for row in rows[4:] for cell in row])

    def test_reader_layout_ignores_hidden_sort_parameters(self):
        for key in HIDDEN:
            for prefix in ("", "-"):
                context = record_context(self.electric, {"records_sort": prefix + key})
                self.assertEqual(len(context["records_rows"]), 2)
                self.assertFalse(any(header["direction"] != "none" for header in context["records_sort_headers"]))

    def test_designer_marks_hidden_columns_only_for_built_in_reports(self):
        self.client.force_login(self.admin)
        built_in = ReportDefinition.objects.create(draft=self.electric, published=self.electric, version=1)
        html = self.client.get(reverse("report_edit", args=[built_in.pk])).content.decode()
        options = html[html.index('class="report-record-options"'):]
        options = options[:options.index("</details>")]
        self.assertEqual(options.count("內建報表不顯示這欄"), 4)
        for key in HIDDEN:
            label = re.search(r'<label[^>]*>\s*<input[^>]*value="%s"[^>]*>.*?</label>' % key, options, re.S)
            self.assertIsNotNone(label, key)
            self.assertIn("內建報表不顯示這欄", label.group(0))
        label = re.search(r'<label[^>]*>\s*<input[^>]*value="total_received"[^>]*>.*?</label>', options, re.S)
        self.assertNotIn("內建報表不顯示這欄", label.group(0))
        custom = {**initial_config(), "include_records": True, "records_columns": ["number", *HIDDEN]}
        report = ReportDefinition.objects.create(draft=custom, published=custom, version=1)
        html = self.client.get(reverse("report_edit", args=[report.pk])).content.decode()
        self.assertNotIn("內建報表不顯示這欄", html)

    # ── G ──
    def test_frozen_column_count_per_layout_without_reordering(self):
        expected = {total_vehicle_sales: 4, electric_vehicle_sales: 5, gasoline_vehicle_sales: 5, electric_platform_sales: 4,
                    dealer_sales: 4, dealer_counts: 4}
        for factory, count in expected.items():
            context = record_context(validate_config(factory()), {})
            with self.subTest(factory.__name__):
                self.assertEqual(context["records_freeze"], count)
                frozen = [header["label"] for header in context["records_sort_headers"] if header.get("frozen") is not None]
                self.assertEqual(len(frozen), count)
                self.assertEqual([header.get("frozen") for header in context["records_sort_headers"]][:count], list(range(count)))
                self.assertFalse(any(header["extra"] for header in context["records_sort_headers"][:count]))
                for row in context["records_rows"]:
                    self.assertEqual([cell.get("frozen") for cell in row["cells"]][:count + 1], [*range(count), None])
        labels = [header["label"] for header in record_context(self.electric, {})["records_sort_headers"]][:5]
        self.assertEqual(labels, ["領牌日期", "車號", "售出車行", "銷售來源", "車種／型號"])
        custom = {**initial_config(), "include_records": True, "records_columns": ["number", "registration_date", "color"]}
        context = record_context(custom, {})
        self.assertEqual(context["records_freeze"], 0)
        self.assertFalse(any(header.get("frozen") is not None for header in context["records_sort_headers"]))

    def test_page_marks_frozen_cells(self):
        _, section = self.section(self.electric)
        self.assertIn('data-record-freeze="5"', section)
        head = section[section.index("<thead>"):section.index("</thead>")]
        self.assertEqual(re.findall(r'data-record-frozen="(\d)"', head), ["0", "1", "2", "3", "4"])
        body = section[section.index("<tbody>"):]
        first_row = body[body.index("<tr>"):body.index("</tr>")]
        self.assertEqual(re.findall(r'data-record-frozen="(\d)"', first_row), ["0", "1", "2", "3", "4"])
        self.assertIn('data-record-frozen="4" data-record-frozen-edge', head)
        _, count_section = self.section(validate_config(dealer_counts()))
        self.assertIn('data-record-freeze="4"', count_section)
        custom = {**initial_config(), "include_records": True, "records_columns": ["number", "registration_date"]}
        _, custom_section = self.section(custom)
        self.assertNotIn("data-record-freeze", custom_section)
        self.assertNotIn("data-record-frozen", custom_section)

    def test_frozen_columns_css_is_sticky_nowrap_on_table_layout_only(self):
        css = Path(settings.BASE_DIR, "static", "css", "reporting.css").read_text(encoding="utf-8")
        start = css.index("T-418 G")
        block = css[start:css.index("/* end T-418 G */", start)]
        self.assertIn("@media(min-width:800.02px)", block.replace(" ", ""))
        compact = block.replace(" ", "")
        self.assertIn("position:sticky", compact)
        self.assertIn("white-space:nowrap", compact)
        self.assertIn("width:1px", compact)  # 自動表格排版下縮到內容寬
        self.assertNotIn("ellipsis", compact)
        self.assertNotIn("overflow:hidden", compact)
        for index in range(1, 5):
            self.assertIn(f'[data-record-frozen="{index}"]', compact)
            self.assertIn(f"var(--record-freeze-{index}", compact)
