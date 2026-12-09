"""T-502：營運總表側邊明細的原廠代墊／代轉卡片，車型那行要看得到引擎／車身號碼與車牌號碼。

取值一律沿用「全部訂單」列表（不另寫備援）：
- 號碼：`templates/sales/_order_vehicle_number.html`（已配車：油車引擎號碼、電動車車身號碼；
  匯入單沒配車：`with_legacy_vehicle_number` 帶出的匯入列號碼，空格照原樣）。
- 車牌：`order.final_plate_number`（列表「車號」欄）。
號碼與車牌各自一個元素，不和車型混在同一段文字；沒值就不輸出元素。側邊明細一次列多筆，查詢數不隨筆數增加。
測試資料一律明顯虛構。
"""
import re
from datetime import date

from django.db import connection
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
from sales.tests.test_manufacturer_advance_t334 import AdvanceTestBase

GAS_ENGINE = "TEST502-GAS001"
EV_FRAME = "TEST502-EVF001"
LEGACY_RAW = "T502  LEG001"
PLATE = "TST-5020"


def number_html(label, value):
    """全部訂單列表機種下方號碼的同一份標記（_order_vehicle_number.html）。"""
    return (f'<small class="order-vehicle-number" title="{label}">'
            f'<span class="visually-hidden">{label}：</span>{value}</small>')


class DrawerCardIdentifierTests(AdvanceTestBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.store = Store.objects.create(name="虛構門市", code="T502")
        cls.ev_model = VehicleModel.objects.create(brand="SUZUKI", name="虛構電車乙", energy_type="electric")
        cls.ev_color = VehicleColor.objects.create(vehicle_model=cls.ev_model, name="灰")
        cls.batch = LegacyImportBatch.objects.create(import_type="operations", original_filename="t502.xlsx", file_size=0)

    def vehicle(self, model, color, **numbers):
        return VehicleInventory.objects.create(vehicle_model=model, color=color, ownership_store=self.store,
                                               location_store=self.store, **numbers)

    def item_for(self, order):
        return self.add(order, campaign_name="虛構加碼回饋", amount="3000")

    def gas_order(self, plate=PLATE):
        return self.make_order(owner_name="虛構客人甲", registration_date=date(2026, 7, 14), final_plate_number=plate,
                               allocated_vehicle=self.vehicle(self.model, self.color, engine_number=GAS_ENGINE))

    def ev_order(self):
        vehicle = self.vehicle(self.ev_model, self.ev_color, frame_number=EV_FRAME)
        return self.make_order(owner_name="虛構客人乙", vehicle_model=self.ev_model, color=self.ev_color,
                               registration_date=date(2026, 7, 15), final_plate_number="EVT-5021", allocated_vehicle=vehicle)

    def imported_order(self):
        order = self.make_order(owner_name="虛構客人丙", registration_date=date(2026, 7, 16), final_plate_number="LEG-5022")
        row = LegacyImportRow.objects.create(batch=self.batch, sheet_name="銷貨", source_row=order.pk,
                                             fingerprint=f"t502-{order.pk}",
                                             mapped_data={"identifier_raw": LEGACY_RAW, "identifier": "T502LEG001"})
        # 快照的 vehicle_identifier 故意留空：列表取的是匯入列 mapped_data，不是這個欄位。
        LegacySalesSnapshot.objects.create(order=order, import_row=row)
        return order

    def used_order(self):
        return self.make_order(owner_name="虛構客人丁", transaction_type="used", source_type="store", source=None, used_vehicle_identifier="T502-USED01",
                               registration_date=date(2026, 7, 17), final_plate_number="USD-5023")

    def drawer(self):
        response = self.client.get(reverse("manufacturer_advance_list") + "?view=all&fragment=panel")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def card(self, item, html=None):
        match = re.search(rf'<li class="advance-row advance-cards__item[^"]*" data-advance-item="{item.pk}".*?</li>',
                          html or self.drawer(), re.S)
        self.assertIsNotNone(match, "側邊明細找不到這張卡片")
        return match.group(0).split('<div class="advance-item__checks">')[0]

    def plate_html(self, value):
        return f'<span class="advance-cards__plate">車牌 {value}</span>'

    # --- 修前失敗：取值沿用列表 ---

    def test_imported_order_shows_list_number_and_plate(self):
        """正式站回報的情況：匯入單沒配車，引擎號碼和車牌都要出現（號碼和列表一樣取匯入列原樣）。"""
        card = self.card(self.item_for(self.imported_order()))
        self.assertIn(number_html("引擎號碼", LEGACY_RAW), card)
        self.assertIn(self.plate_html("LEG-5022"), card)

    def test_electric_shows_frame_number_not_engine(self):
        card = self.card(self.item_for(self.ev_order()))
        self.assertIn(number_html("車身號碼", EV_FRAME), card)
        self.assertNotIn("引擎號碼", card)
        self.assertIn(self.plate_html("EVT-5021"), card)

    def test_gas_shows_engine_number_and_plate(self):
        card = self.card(self.item_for(self.gas_order()))
        self.assertIn(number_html("引擎號碼", GAS_ENGINE), card)
        self.assertIn(self.plate_html(PLATE), card)

    def test_used_car_plate_follows_list(self):
        """中古車：列表的機種欄不顯示中古車號碼（_order_vehicle_number.html 沒有這一支），卡片照列表；車牌照常。"""
        card = self.card(self.item_for(self.used_order()))
        self.assertIn(self.plate_html("USD-5023"), card)
        self.assertNotIn("order-vehicle-number", card)

    # --- 版面：獨立元素、缺值不留空 ---

    def test_number_and_plate_are_not_inside_model_text(self):
        card = self.card(self.item_for(self.gas_order()))
        self.assertIn("<span>SUZUKI 虛構車型甲</span>", card)

    def test_missing_values_leave_no_empty_element(self):
        order = self.make_order(owner_name="虛構客人戊", registration_date=date(2026, 7, 18))
        card = self.card(self.item_for(order))
        self.assertNotIn("order-vehicle-number", card)
        self.assertNotIn("advance-cards__plate", card)
        self.assertNotIn("車牌", card)
        self.assertNotRegex(card, r"<(span|small|b)[^>]*>\s*</\1>")

    # --- 效能 ---

    def test_query_count_does_not_grow_with_cards(self):
        self.item_for(self.imported_order())
        self.drawer()  # 暖機（權限、設定快取）
        with CaptureQueriesContext(connection) as one:
            self.drawer()
        for make in (self.gas_order, self.ev_order, self.imported_order, self.used_order, self.imported_order):
            self.item_for(make())
        with CaptureQueriesContext(connection) as many:
            html = self.drawer()
        self.assertEqual(html.count("advance-cards__item"), 6)
        self.assertEqual(len(many), len(one), [q["sql"] for q in many.captured_queries])
