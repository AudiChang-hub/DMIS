"""T-380（使用者選方案 B，只改顯示）：Excel 匯入單沒配車時，機種下方顯示匯入快照的號碼。

- 用匯入列 mapped_data 的 identifier_raw（原樣，空格照原樣），沒有才用 identifier；油車標引擎號碼、電動車標車身號碼。
- 已配車的單照舊顯示配到車的號碼（即使快照號碼不同）；匯入單沒號碼、手動單沒配車都不顯示。
- 不寫資料：顯示後訂單仍沒有配車；列表查詢數不隨列數增加。
"""
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from sales.models import (
    LegacyImportBatch,
    LegacyImportRow,
    LegacySalesSnapshot,
    SalesOrder,
    Store,
    VehicleColor,
    VehicleInventory,
    VehicleModel,
)


def number_html(label, value):
    return (f'<small class="order-vehicle-number" title="{label}">'
            f'<span class="visually-hidden">{label}：</span>{value}</small>')


class LegacyImportVehicleNumberTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("t380-admin", password="Test-Only-123")
        cls.store = Store.objects.create(name="T380 測試店", code="T380")
        cls.gas = VehicleModel.objects.create(brand="測試", name="T380 油車", energy_type="gas", displacement_cc=125)
        cls.electric = VehicleModel.objects.create(brand="測試", name="T380 電車", energy_type="electric")
        cls.gas_color = VehicleColor.objects.create(vehicle_model=cls.gas, name="白")
        cls.electric_color = VehicleColor.objects.create(vehicle_model=cls.electric, name="黑")
        cls.batch = LegacyImportBatch.objects.create(
            import_type="operations", original_filename="t380.xlsx", file_size=0)

    def setUp(self):
        self.client.force_login(self.admin)

    def make_order(self, model, *, engine=None, frame=None, owner="號碼合成車主"):
        color = self.gas_color if model == self.gas else self.electric_color
        vehicle = None
        if engine or frame:
            vehicle = VehicleInventory.objects.create(
                vehicle_model=model, color=color, engine_number=engine, frame_number=frame,
                ownership_store=self.store, location_store=self.store, status=VehicleInventory.Status.RESERVED)
        return SalesOrder.objects.create(
            owner_name=owner, owner_phone="0912345678", owner_address="合成地址", owner_id_number="A123456789",
            vehicle_model=model, color=color, allocated_vehicle=vehicle)

    def make_imported(self, model, mapped_data, **kwargs):
        order = self.make_order(model, **kwargs)
        row = LegacyImportRow.objects.create(
            batch=self.batch, sheet_name="銷貨", source_row=order.pk, fingerprint=f"t380-{order.pk}",
            mapped_data=mapped_data)
        LegacySalesSnapshot.objects.create(order=order, import_row=row)
        return order

    def page(self):
        response = self.client.get(reverse("order_list"), {"tab": "all"})
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_imported_unallocated_gas_shows_raw_engine_number(self):
        order = self.make_imported(self.gas, {"identifier_raw": "ABC  12345", "identifier": "ABC12345"})
        html = self.page()
        self.assertEqual(html.count(number_html("引擎號碼", "ABC  12345")), 2)  # 電腦版表格＋手機卡片
        self.assertNotIn("ABC12345", html)
        order.refresh_from_db()
        self.assertIsNone(order.allocated_vehicle_id)  # 只改顯示，不設配車

    def test_imported_unallocated_electric_shows_frame_number(self):
        self.make_imported(self.electric, {"identifier_raw": "EVF 0380", "identifier": "EVF0380"})
        html = self.page()
        self.assertEqual(html.count(number_html("車身號碼", "EVF 0380")), 2)
        self.assertNotIn('title="引擎號碼"', html)

    def test_falls_back_to_normalized_identifier_without_raw(self):
        self.make_imported(self.gas, {"identifier_raw": "", "identifier": "ONLYNORM380"})
        self.assertEqual(self.page().count(number_html("引擎號碼", "ONLYNORM380")), 2)

    def test_allocated_order_keeps_vehicle_number_even_if_snapshot_differs(self):
        self.make_imported(self.gas, {"identifier_raw": "XLS 9999", "identifier": "XLS9999"}, engine="VEH  0380")
        self.make_imported(self.electric, {"identifier_raw": "XLSF 8888", "identifier": "XLSF8888"},
                           frame="VEHF 0380")
        html = self.page()
        self.assertEqual(html.count(number_html("引擎號碼", "VEH  0380")), 2)
        self.assertEqual(html.count(number_html("車身號碼", "VEHF 0380")), 2)
        self.assertNotIn("XLS 9999", html)
        self.assertNotIn("XLSF 8888", html)
        self.assertEqual(html.count('class="order-vehicle-number"'), 4)

    def test_imported_without_number_and_manual_unallocated_show_nothing(self):
        self.make_imported(self.gas, {"identifier_raw": "", "identifier": ""})
        self.make_imported(self.electric, {})
        self.make_order(self.gas)
        self.make_order(self.electric)
        html = self.page()
        self.assertNotIn("order-vehicle-number", html.split("</head>", 1)[1].replace("css/order-vehicle-number.css", ""))

    def test_manual_allocated_order_unchanged(self):
        self.make_order(self.gas, engine="MAN  0380")
        self.make_order(self.electric, frame="MANF 0380")
        html = self.page()
        self.assertEqual(html.count(number_html("引擎號碼", "MAN  0380")), 2)
        self.assertEqual(html.count(number_html("車身號碼", "MANF 0380")), 2)
        self.assertEqual(html.count('class="order-vehicle-number"'), 4)

    def test_customer_page_rows_unchanged(self):
        """客戶查詢頁也 include _order_row.html，但沒開 show_order_details，機種／號碼區本來就不出現。"""
        order = self.make_imported(self.gas, {"identifier_raw": "CUS  0380", "identifier": "CUS0380"},
                                   owner="客戶頁合成車主")
        response = self.client.get(reverse("customer_detail", args=[order.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("CUS  0380", response.content.decode())

    def test_query_count_does_not_grow_with_rows(self):
        def add_rows(index):
            self.make_imported(self.gas, {"identifier_raw": f"QG {index:04d}", "identifier": f"QG{index:04d}"})
            self.make_imported(self.electric, {"identifier_raw": f"QE {index:04d}", "identifier": f"QE{index:04d}"})
            self.make_imported(self.gas, {"identifier_raw": f"QX {index:04d}"}, engine=f"QV {index:04d}")
            self.make_imported(self.gas, {})
            self.make_order(self.gas)
            self.make_order(self.gas, engine=f"QM {index:04d}")

        add_rows(0)
        self.page()  # 先熱身：快取、權限等一次性查詢
        with CaptureQueriesContext(connection) as few:
            self.page()
        for index in range(1, 6):
            add_rows(index)
        html = self.page()
        self.assertEqual(html.count(number_html("引擎號碼", "QG 0005")), 2)
        with CaptureQueriesContext(connection) as many:
            self.page()
        self.assertEqual(len(many), len(few), [q["sql"][:120] for q in many.captured_queries])
