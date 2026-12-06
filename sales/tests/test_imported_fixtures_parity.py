"""T-405 9-3：imported_fixtures 用 ORM 建的匯入單，必須和舊 confirm_import 匯入同一份 Excel 的結果逐欄相同。

這個對照測試只在移除舊匯入程式之前存在：同一個測試裡先用舊程式匯入、再用 helper 建立，各自在交易內做完就回復，
比對 sales app 所有資料表的每一筆、每一欄。主鍵不比；外鍵改成「被參照那筆在自己表內的序位」；
本次執行中產生的時間改記為「本次」；檔案欄只比有沒有檔；隨機訂單編號換成 <訂單編號>。
"""
import json
import re
from datetime import timedelta
from io import BytesIO
from tempfile import TemporaryDirectory

from django.apps import apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import models, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook

from sales.models import LegacyImportBatch, LegacyImportCorrection, LegacyImportRow, SalesOrder, SalesSource, Store
from sales.services import import_order_review
from sales.services.legacy_import import build_import_preview, confirm_import, file_sha256
from sales.tests import imported_fixtures as fx
from sales.tests.test_inventory_disposition import inventory_workbook
from sales.tests.test_legacy_import import workbook_bytes


class _Rollback(Exception):
    pass


def _workbook(**cells):
    workbook = load_workbook(BytesIO(workbook_bytes()))
    for cell, value in cells.items():
        workbook["銷貨"][cell] = value
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def _import(content, *, filename="sales.xlsx", sheets=("銷貨",), confirm=True, import_type="operations",
            uploaded_by="tester"):
    upload = SimpleUploadedFile(filename, content)
    batch = LegacyImportBatch.objects.create(
        import_type=import_type, source_file=upload, original_filename=filename,
        file_sha256=file_sha256(upload), file_size=len(content), uploaded_by=uploaded_by,
    )
    build_import_preview(batch, sheets=list(sheets) if sheets else None)
    if confirm:
        confirm_import(batch, "tester")
    return batch


class ImportedFixtureParityTests(TestCase):
    exclude_models = ()

    def setUp(self):
        Store.objects.create(name="總店", code="MAIN")
        tempdir = TemporaryDirectory()
        override = override_settings(MEDIA_ROOT=tempdir.name)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(tempdir.cleanup)

    def dump(self, started, exclude=()):
        tables = {}
        positions = {}
        for model in apps.get_app_config("sales").get_models():
            if model in exclude:
                continue
            objects = list(model._base_manager.order_by("pk"))
            positions[model] = {obj.pk: index for index, obj in enumerate(objects)}
            tables[model] = objects
        numbers = list(SalesOrder._base_manager.values_list("number", flat=True))

        def scrub(value):
            if isinstance(value, str):
                for number in numbers:
                    for variant in (number, number.replace("-", "")):
                        value = value.replace(variant, "<訂單編號>").replace(variant.lower(), "<訂單編號>")
                return value
            if isinstance(value, dict):
                return {key: scrub(item) for key, item in value.items()}
            if isinstance(value, list):
                return [scrub(item) for item in value]
            return value

        result = {}
        for model, objects in tables.items():
            rows = []
            for obj in objects:
                row = {}
                for field in model._meta.concrete_fields:
                    if field.primary_key:
                        continue
                    value = getattr(obj, field.attname)
                    if isinstance(field, models.ForeignKey):
                        target = field.related_model
                        value = None if value is None else (
                            positions[target].get(value, "表外") if target in positions else "（不比）")
                    elif isinstance(field, models.FileField):
                        value = bool(value)
                    elif isinstance(field, models.DateTimeField) and value is not None and value >= started:
                        value = "本次"
                    row[field.name] = scrub(value)
                if model._meta.label == "sales.SalesOrderSearchIndex":
                    # 搜尋文字依內容排序；隨機訂單編號換成佔位字後順序會變，排序後再比。
                    for name, value in row.items():
                        if isinstance(value, str):
                            row[name] = sorted(value.split("\n"))
                        elif isinstance(value, list):
                            row[name] = sorted(value, key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True))
                rows.append(row)
            if rows:
                result[model._meta.label] = rows
        return result

    def capture(self, build, exclude=()):
        started = timezone.now() - timedelta(seconds=1)
        captured = {}
        try:
            with transaction.atomic():
                build()
                captured.update(self.dump(started, exclude))
                raise _Rollback
        except _Rollback:
            pass
        return captured

    def assert_same(self, old, new, exclude=()):
        expected = self.capture(old, exclude)
        actual = self.capture(new, exclude)
        self.assertEqual(sorted(expected), sorted(actual), "資料表不同")
        for label in expected:
            self.assertEqual(len(expected[label]), len(actual[label]), f"{label} 筆數不同")
            for index, (want, got) in enumerate(zip(expected[label], actual[label])):
                self.assertEqual(want, got, f"{label} 第 {index + 1} 筆不同")

    def test_completed_order_with_plate(self):
        content = _workbook()
        self.assert_same(lambda: _import(content), lambda: fx.create_imported_order(content=content))

    def test_delivery_pending_order_without_plate(self):
        content = _workbook(AS4=None)
        self.assert_same(lambda: _import(content, filename="sales-1.xlsx"),
                         lambda: fx.create_imported_order(**fx.NO_PLATE, content=content, filename="sales-1.xlsx"))

    def test_both_sheets_allocates_the_inventory_vehicle_with_payout_account(self):
        content = _workbook(BF4="299540972331", BG4="中國信託基隆分行")
        self.assert_same(
            lambda: _import(content, filename="payout.xlsx", sheets=None, uploaded_by=""),
            lambda: fx.create_imported_order(
                mapped={"remittance_account": "299540972331", "bank_name": "中國信託基隆分行"},
                raw={"銀行": "299540972331", "匯款帳戶": "中國信託基隆分行"},
                inventory=True, content=content, filename="payout.xlsx", uploaded_by=""),
        )

    def test_old_owner_and_old_vehicle_columns(self):
        content = _workbook(BL4="舊車主乙", BN4="OLD-456", BV4="0922333444", BU4="新北市板橋區", BO4="ENG-789", BP4="三陽")
        self.assert_same(
            lambda: _import(content),
            lambda: fx.create_imported_order(
                mapped={"old_owner_name": "舊車主乙", "trade_in_plate": "OLD-456", "old_owner_phone": "0922333444",
                        "old_owner_household": "新北市板橋區", "old_vehicle_engine_number": "ENG-789",
                        "old_vehicle_brand": "三陽"},
                raw={"舊車車主": "舊車主乙", "舊車牌照號碼": "OLD-456", "舊車車主電話": "0922333444",
                     "舊車戶籍": "新北市板橋區", "舊車引擎號碼": "ENG-789", "舊車廠牌": "三陽"},
                content=content),
        )

    def test_preview_batch_before_confirm(self):
        content = workbook_bytes()
        self.assert_same(lambda: _import(content, filename="retired-1.xlsx", confirm=False),
                         lambda: fx.create_import_batch([fx.sales_row()], confirm=False, content=content,
                                                        filename="retired-1.xlsx"))

    def test_channel_roster_preview_batch(self):
        content = workbook_bytes("channels")
        self.assert_same(
            lambda: _import(content, filename="roster.xlsx", sheets=None, confirm=False, import_type="channels"),
            lambda: fx.create_import_batch([fx.channel_row()], confirm=False, import_type="channels",
                                           content=content, filename="roster.xlsx"),
        )

    def test_inventory_rows_with_location_columns(self):
        SalesSource.objects.create(name="示範車行甲", source_type=SalesSource.SourceType.DEALER, active=True)
        content = inventory_workbook([("FR040", 0, "示範車行乙"), ("FR041", 1, "示範車行甲"), ("FR042", 0, "")])
        self.assert_same(
            lambda: _import(content, filename="inventory.xlsx", sheets=("進貨",)),
            lambda: fx.create_import_batch(
                [fx.inventory_row("FR040", 0, source_row=2, notes=("示範車行乙",)),
                 fx.inventory_row("FR041", 1, source_row=3, notes=("示範車行甲",)),
                 fx.inventory_row("FR042", 0, source_row=4)],
                sheets=["進貨"], source_sheets=["進貨"], content=content, filename="inventory.xlsx"),
        )

    def test_excel_plate_update_on_the_order(self):
        """重新匯入用 Excel 補車牌：只比訂單端（第二批的預覽列、比對決定屬匯入流程本身，隨匯入移除）。"""
        def old():
            first = _import(_workbook(AS4=None), filename="sales-1.xlsx")
            order = SalesOrder.objects.get(legacy_snapshot__import_row__batch=first)
            second = _import(_workbook(), filename="sales-2.xlsx", confirm=False)
            row = second.rows.get(sheet_name="銷貨", source_row=4)
            import_order_review.decide(row, decision="update", order_id=order.pk, fields=["plate_number"],
                                       reason="Excel 補車牌", actor_name="admin")
            confirm_import(second, "tester")

        def new():
            order = fx.create_imported_order(**fx.NO_PLATE, filename="sales-1.xlsx")
            fx.record_excel_plate_update(order, reason="Excel 補車牌", actor_name="tester")

        exclude = (LegacyImportBatch, LegacyImportRow, LegacyImportCorrection)
        expected = self.capture(old, exclude)
        actual = self.capture(new, exclude)
        event = "sales.OrderEvent"
        for table in (expected, actual):
            for item in table.get(event, []):
                if item["event_type"] == "legacy_import_update":
                    item["description"] = re.sub(r"^來源列 \d+", "來源列 <列>", item["description"])
        self.assertEqual(sorted(expected), sorted(actual))
        for label in expected:
            self.assertEqual(expected[label], actual[label], label)
