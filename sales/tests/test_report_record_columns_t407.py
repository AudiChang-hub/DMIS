"""T-407（使用者 12-03）：報表中心內建報表頁的來源訂單明細顯示車種名稱、加上車號欄；CSV 匯出不變。"""
import csv
import io
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import (
    LegacyImportBatch, LegacyImportRow, LegacySalesSnapshot, SalesOrder, SalesSource,
    VehicleColor, VehicleModel, VehicleModelFamily,
)
from sales.reporting.engine import validate_config
from sales.reporting.views import initial_config
from sales.reporting.models import ReportDefinition
from sales.reporting.records import record_context
from sales.reporting.source_templates import electric_vehicle_sales, dealer_counts


class ReportRecordColumnsT407Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin", "t407@example.invalid", "Test-Only-123")
        source = SalesSource.objects.create(name="測試車行", source_type="dealer")
        family = VehicleModelFamily.objects.create(brand="測試品牌", name="測試車種甲")
        cls.model = VehicleModel.objects.create(brand="測試品牌", name="測試車種甲", model_number="ZZ060T",
                                                energy_type="electric", family=family)
        # 匯入時沒對上主檔的歷史單：「歷史資料」佔位車型，車型名稱＝原始型號文字，沒有機種主檔。
        cls.placeholder = VehicleModel.objects.create(brand="歷史資料", name="ZZ-OLD9", model_number="ZZ-OLD9",
                                                      energy_type="electric", active=False)
        color = VehicleColor.objects.create(vehicle_model=cls.model, name="測試白")
        old_color = VehicleColor.objects.create(vehicle_model=cls.placeholder, name="測試黑")

        def order(name, plate, model=cls.model, car_color=color, day=1):
            return SalesOrder.objects.create(
                source_type="dealer", source=source, order_date=date(2026, 8, 15),
                registration_date=date(2026, 9, day), registration_completed_at=timezone.now(),
                owner_type="company", owner_name=name, owner_id_number="83739807",
                owner_phone="0900000000", owner_address="測試地址", vehicle_model=model, color=car_color,
                final_plate_number=plate, vehicle_price=1000, actual_balance=1000, calculated_balance=1000,
                payment_type="cash", status="completed")

        cls.plate_b = order("測試車主乙", "TST-2002", day=3)
        cls.plate_a = order("測試車主甲", "TST-1001", day=2)
        cls.unplated = order("測試車主丙", "", day=4)
        cls.legacy = order("測試車主丁", "", model=cls.placeholder, car_color=old_color, day=5)
        batch = LegacyImportBatch.objects.create(import_type="operations", source_file="t407.xlsx", original_filename="t407.xlsx",
                                                 file_sha256="7" * 64, file_size=0, uploaded_by="tester")
        row = LegacyImportRow.objects.create(batch=batch, sheet_name="測試", source_row=1, fingerprint="8" * 64, action="create",
                                             mapped_data={"model_number": "ZZ-OLD9", "dealer_name_raw": "測試車行"})
        LegacySalesSnapshot.objects.create(order=cls.legacy, import_row=row)
        cls.config = validate_config(electric_vehicle_sales())

    @staticmethod
    def column(context, label):
        index = [header["label"] for header in context["records_sort_headers"]].index(label)
        return {row["pk"]: row["cells"][index]["value"] for row in context["records_rows"]}

    def test_model_column_shows_family_name_not_model_code(self):
        context = record_context(self.config, {})
        labels = [header["label"] for header in context["records_sort_headers"]]
        self.assertIn("車種", labels)
        self.assertNotIn("車型／型號", labels)
        models = self.column(context, "車種")
        self.assertEqual(models[self.plate_a.pk], "測試車種甲")
        # 歷史單查不到車種：照舊顯示匯入的原始型號文字。
        self.assertEqual(models[self.legacy.pk], "ZZ-OLD9")
        values = [cell["value"] for row in context["records_rows"] for cell in row["cells"]]
        self.assertNotIn("ZZ060T", values)

    def test_plate_column_sits_next_to_registration_date_with_dash_for_unplated(self):
        context = record_context(self.config, {})
        keys = [header["label"] for header in context["records_sort_headers"]]
        self.assertEqual(keys.index("車號"), keys.index("領牌日期") + 1)
        plates = self.column(context, "車號")
        self.assertEqual(plates[self.plate_a.pk], "TST-1001")
        self.assertEqual(plates[self.unplated.pk], "—")
        self.assertEqual(plates[self.legacy.pk], "—")
        # 車種、車號都是常用欄，「收起其他欄」時照樣看得到。
        extra = {header["label"] for header in context["records_sort_headers"] if header["extra"]}
        self.assertFalse({"車種", "車號"} & extra)
        self.assertTrue(extra)

    def test_plate_and_family_columns_sort(self):
        descending = record_context(self.config, {"records_sort": "-plate"})
        self.assertEqual([row["pk"] for row in descending["records_rows"]][:2], [self.plate_b.pk, self.plate_a.pk])
        ascending = record_context(self.config, {"records_sort": "plate"})
        self.assertEqual([row["pk"] for row in ascending["records_rows"]][-2:], [self.plate_a.pk, self.plate_b.pk])
        header = next(item for item in ascending["records_sort_headers"] if item["label"] == "車號")
        self.assertTrue(header["sortable"])
        self.assertEqual(header["direction"], "ascending")
        family = record_context(self.config, {"records_sort": "model_family"})
        self.assertEqual(family["records_rows"][0]["pk"], self.legacy.pk)  # ZZ-OLD9 排在「測試車種甲」前
        self.assertTrue(next(item for item in family["records_sort_headers"] if item["label"] == "車種")["sortable"])

    def test_page_and_csv(self):
        report = ReportDefinition.objects.create(draft=self.config, published=self.config, version=1)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("report_display", args=[report.pk]), {"records_sort": "-plate"})
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        section = html[html.index('id="source-records"'):]
        section = section[:section.index("</section>")]
        self.assertIn("車號 ▼", section)
        self.assertIn("records_sort=-model_family", section.replace("&amp;", "&"))
        self.assertIn("TST-2002", section)
        self.assertNotIn("ZZ060T", section)
        self.assertNotIn("車型／型號", section)
        # CSV 匯出先不改：欄名、內容照舊（仍是型號代碼、沒有車號欄）。
        exported = self.client.get(reverse("report_records_export", args=[report.pk]))
        rows = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
        self.assertIn("車型／型號", rows[3])
        self.assertNotIn("車號", rows[3])
        self.assertIn("ZZ060T", [cell for row in rows[4:] for cell in row])

    def test_count_page_plate_column_and_custom_reports_unchanged(self):
        count = record_context(validate_config(dealer_counts()), {})
        labels = [header["label"] for header in count["records_sort_headers"]]
        self.assertEqual(labels.count("車號"), 1)
        self.assertNotIn("車牌號碼", labels)
        self.assertIn("車種", labels)
        # 一般自訂報表照設計器勾的欄位，不換欄。
        custom = {**initial_config(), "include_records": True, "records_columns": ["registration_date", "model_number", "plate_number"]}
        labels = [header["label"] for header in record_context(custom, {})["records_sort_headers"]]
        self.assertEqual(labels, ["領牌日期", "車型／型號", "車牌號碼"])
