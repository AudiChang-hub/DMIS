from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from sales.models import SalesOrder, VehicleColor, VehicleInventory, VehicleInventoryHistory, VehicleModel
from sales.tests import test_order_lifecycle as lifecycle

TRANSFER = VehicleInventory.AcquisitionType.DEALER_TRANSFER
COMPANY = VehicleInventory.AcquisitionType.COMPANY


class InventoryAcquisitionTests(TestCase):
    setUp = lifecycle.OrderLifecycleTests.setUp
    make_order = lifecycle.OrderLifecycleTests.make_order

    def vehicle(self, tag, **extra):
        return VehicleInventory.objects.create(
            vehicle_model=self.model, color=self.color, engine_number=f"ACQ-{tag}",
            ownership_store=self.store, location_store=self.store, **extra,
        )

    def single_payload(self, **overrides):
        payload = {
            "vehicle_model": self.model.pk,
            "color": self.color.pk,
            "engine_number": "ACQ-SINGLE",
            "frame_number": "",
            "acquisition_type": COMPANY,
            "transfer_source_name": "",
            "current_dealer": "",
            "received_on": "2026-10-05",
            "manufactured_year_month": "2026/09",
            "condition_note": "",
            "condition_resolution": "",
            "resale_price": "",
        }
        payload.update(overrides)
        return payload

    def quick_payload(self, rows):
        payload = {
            "vehicles-TOTAL_FORMS": str(len(rows)),
            "vehicles-INITIAL_FORMS": "0",
            "vehicles-MIN_NUM_FORMS": "0",
            "vehicles-MAX_NUM_FORMS": "100",
        }
        for index, row in enumerate(rows):
            for field in ("vehicle_model", "color", "identifier", "received_on", "manufactured_year_month",
                          "condition_note", "acquisition_type", "transfer_source_name"):
                payload[f"vehicles-{index}-{field}"] = row.get(field, "")
        return payload

    def test_model_requires_source_for_transfer_and_clears_it_for_company(self):
        with self.assertRaises(ValidationError) as caught:
            self.vehicle("NO-SOURCE", acquisition_type=TRANSFER)
        self.assertIn("transfer_source_name", caught.exception.message_dict)
        company = self.vehicle("COMPANY", transfer_source_name="不該保留")
        self.assertEqual(company.acquisition_type, COMPANY)
        self.assertEqual(company.transfer_source_name, "")
        self.assertEqual(company.acquisition_label, "公司進車")
        transfer = self.vehicle("TRANSFER", acquisition_type=TRANSFER, transfer_source_name=" 大發機車 ")
        self.assertEqual(transfer.acquisition_label, "調車｜大發機車")

    def test_single_create_records_dealer_transfer(self):
        self.client.force_login(self.user)
        url = reverse("inventory_create")
        page = self.client.get(url)
        self.assertContains(page, 'id="transfer-source-options"')
        self.assertContains(page, '<option value="車行甲">')
        self.assertContains(page, "車行調車")

        response = self.client.post(url, self.single_payload(acquisition_type=TRANSFER))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "車行調車請填寫跟哪一家車行調車。")
        self.assertFalse(VehicleInventory.objects.filter(engine_number="ACQ-SINGLE").exists())

        response = self.client.post(url, self.single_payload(acquisition_type=TRANSFER, transfer_source_name="大發機車"))
        self.assertRedirects(response, reverse("inventory_list"), fetch_redirect_response=False)
        vehicle = VehicleInventory.objects.get(engine_number="ACQ-SINGLE")
        self.assertEqual((vehicle.acquisition_type, vehicle.transfer_source_name), (TRANSFER, "大發機車"))

    def test_quick_create_sets_source_per_row_and_defaults_to_company(self):
        self.client.force_login(self.user)
        base = {"vehicle_model": self.model.pk, "color": self.color.pk, "received_on": "2026-10-05"}
        missing = self.client.post(reverse("inventory_quick_create"), self.quick_payload([
            {**base, "identifier": "ACQ-Q1", "acquisition_type": TRANSFER},
        ]))
        self.assertContains(missing, "車行調車請填寫跟哪一家車行調車。")
        self.assertFalse(VehicleInventory.objects.filter(engine_number="ACQ-Q1").exists())

        response = self.client.post(reverse("inventory_quick_create"), self.quick_payload([
            {**base, "identifier": "ACQ-Q1", "acquisition_type": TRANSFER, "transfer_source_name": "大發機車"},
            {**base, "identifier": "ACQ-Q2", "acquisition_type": COMPANY, "transfer_source_name": "會被清除"},
            {**base, "identifier": "ACQ-Q3"},
        ]))
        self.assertRedirects(response, reverse("inventory_list"), fetch_redirect_response=False)
        rows = dict(
            (engine, (kind, source))
            for engine, kind, source in VehicleInventory.objects.filter(engine_number__startswith="ACQ-Q")
            .values_list("engine_number", "acquisition_type", "transfer_source_name")
        )
        self.assertEqual(rows, {
            "ACQ-Q1": (TRANSFER, "大發機車"),
            "ACQ-Q2": (COMPANY, ""),
            "ACQ-Q3": (COMPANY, ""),
        })

    def test_single_create_blocks_identifier_duplicates_after_normalizing(self):
        # U-01：大小寫、空格或連字號不同的重複號碼要回到表單，不能變成 500。
        self.vehicle("DUP")
        ev_model = VehicleModel.objects.create(
            brand="SUZUKI", name="EV 測試", model_number="EVQA1", model_year=2026,
            energy_type=VehicleModel.EnergyType.ELECTRIC,
        )
        ev_color = VehicleColor.objects.create(vehicle_model=ev_model, name="白")
        VehicleInventory.objects.create(
            vehicle_model=ev_model, color=ev_color, frame_number="FRAME-DUP-01",
            ownership_store=self.store, location_store=self.store,
        )
        self.client.force_login(self.user)
        url = reverse("inventory_create")
        ev_frame = {"vehicle_model": ev_model.pk, "color": ev_color.pk, "engine_number": ""}
        for overrides, field_label in (
            ({"engine_number": "acq-dup"}, "此引擎號碼已存在"),
            ({"engine_number": "ACQ DUP"}, "此引擎號碼已存在"),
            ({**ev_frame, "frame_number": "frame dup01"}, "此車身號碼已存在"),
        ):
            with self.subTest(overrides=overrides):
                response = self.client.post(url, self.single_payload(**overrides))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, field_label)
                self.assertNotContains(response, "必須填寫")
        self.assertEqual(VehicleInventory.objects.count(), 2)

    def test_duplicate_message_names_vehicle_status_and_order(self):
        # 測試客戶甲單：重複號碼要說出那台車的狀態、配給哪張單，並能點過去。
        sold = self.vehicle("SOLD", status=VehicleInventory.Status.SOLD)
        order = self.make_order()[0]
        SalesOrder.objects.filter(pk=order.pk).update(allocated_vehicle=sold)
        available = self.vehicle("STOCK")
        before = VehicleInventory.objects.count()
        self.client.force_login(self.user)
        response = self.client.post(reverse("inventory_quick_create"), self.quick_payload([
            {"vehicle_model": self.model.pk, "color": self.color.pk, "identifier": "acq sold", "received_on": "2026-10-05"},
            {"vehicle_model": self.model.pk, "color": self.color.pk, "identifier": "ACQ-STOCK", "received_on": "2026-10-05"},
        ]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "狀態「已售出」")
        self.assertContains(response, f"已配給訂單 {order.number}")
        self.assertContains(response, f'<a class="button ghost compact" href="{reverse("order_detail", args=[order.pk])}">打開訂單 {order.number}</a>', html=False)
        self.assertContains(response, f'<a class="button ghost compact" href="{reverse("inventory_edit", args=[sold.pk])}">查看這台車</a>', html=False)
        self.assertContains(response, "這台車已在庫存，不必再進車")
        self.assertContains(response, f'<a class="button ghost compact" href="{reverse("inventory_edit", args=[available.pk])}">查看這台車</a>', html=False)
        # 重畫時車色只列名稱，不重複整串車型。
        self.assertContains(response, f'<option value="{self.color.pk}" selected>{self.color.name}</option>', html=False)
        self.assertEqual(VehicleInventory.objects.count(), before)

    def test_editing_keeps_own_identifier_in_other_case(self):
        vehicle = self.vehicle("SELF")
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("inventory_edit", args=[vehicle.pk]),
            self.single_payload(engine_number="acq-self"),
        )
        self.assertRedirects(response, reverse("inventory_list"), fetch_redirect_response=False)
        vehicle.refresh_from_db()
        self.assertEqual(vehicle.engine_number, "ACQ-SELF")

    def test_editing_source_writes_inventory_history(self):
        vehicle = self.vehicle("EDIT")
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("inventory_edit", args=[vehicle.pk]),
            self.single_payload(engine_number="ACQ-EDIT", acquisition_type=TRANSFER, transfer_source_name="大發機車"),
        )
        self.assertRedirects(response, reverse("inventory_list"), fetch_redirect_response=False)
        change = VehicleInventoryHistory.objects.filter(vehicle=vehicle).latest("pk").changes["acquisition"]
        self.assertEqual((change["before"], change["after"]), ("公司進車", "調車｜大發機車"))

    def test_inventory_list_shows_badge_filters_and_searches_by_source(self):
        transfer = self.vehicle("LIST-T", acquisition_type=TRANSFER, transfer_source_name="大發機車")
        company = self.vehicle("LIST-C")
        self.client.force_login(self.user)
        response = self.client.get(reverse("inventory_list"))
        self.assertContains(response, '<small class="inventory-acquisition" title="車行調車">調車｜大發機車</small>', html=True)
        self.assertEqual({v.pk for v in response.context["vehicles"]}, {transfer.pk, company.pk})
        filtered = self.client.get(reverse("inventory_list"), {"acquisition": TRANSFER})
        self.assertEqual([v.pk for v in filtered.context["vehicles"]], [transfer.pk])
        searched = self.client.get(reverse("inventory_list"), {"q": "大發"})
        self.assertEqual([v.pk for v in searched.context["vehicles"]], [transfer.pk])


class ManufacturedYearMonthSelectTests(TestCase):
    """1.72.6：進車的出廠年月改為下拉選單（YYYY/MM，新到舊）；快速進車 T-138 改成直接打 6 碼（見 QuickInventoryYearMonthTests）。"""
    setUp = lifecycle.OrderLifecycleTests.setUp

    def test_create_and_quick_create_use_year_month_select(self):
        from django.utils import timezone
        today = timezone.localdate()
        current = f"{today.year:04d}/{today.month:02d}"
        self.client.force_login(self.user)
        for name in ("inventory_create",):
            with self.subTest(page=name):
                page = self.client.get(reverse(name)).content.decode()
                self.assertRegex(page, r'<select name="[^"]*manufactured_year_month"')
                self.assertIn(f'<option value="{current}">{current}</option>', page)
                self.assertIn('<option value="" selected>請選擇出廠年月</option>', page)

    def test_existing_value_outside_range_is_kept(self):
        from sales.forms import YearMonthSelect
        html = YearMonthSelect().render("manufactured_year_month", "2015/03")
        self.assertIn('<option value="2015/03" selected>2015/03</option>', html)
        newest_first = YearMonthSelect().year_month_choices()
        self.assertGreater(newest_first[1][0], newest_first[2][0])
        self.assertEqual(len(newest_first), 1 + 5 * 12 + 2)



class QuickInventoryYearMonthTests(TestCase):
    """使用者 2026-11-09 T-138：快速進車的出廠年月直接打 202611，系統判讀成 2026/11（跟舊車出廠年月 T-93 一樣）。"""
    setUp = lifecycle.OrderLifecycleTests.setUp
    quick_payload = InventoryAcquisitionTests.quick_payload

    def test_quick_create_saves_six_digits_as_year_month(self):
        self.client.force_login(self.user)
        base = {"vehicle_model": self.model.pk, "color": self.color.pk, "received_on": "2026-10-05"}
        response = self.client.post(reverse("inventory_quick_create"), self.quick_payload([
            {**base, "identifier": "YM-Q1", "manufactured_year_month": "202609"},
            {**base, "identifier": "YM-Q2"},
        ]))
        self.assertRedirects(response, reverse("inventory_list"), fetch_redirect_response=False)
        saved = dict(VehicleInventory.objects.filter(engine_number__startswith="YM-Q").values_list("engine_number", "manufactured_year_month"))
        self.assertEqual(saved, {"YM-Q1": "2026/09", "YM-Q2": ""})
        bad = self.client.post(reverse("inventory_quick_create"), self.quick_payload([
            {**base, "identifier": "YM-Q3", "manufactured_year_month": "202613"},
        ]))
        self.assertContains(bad, "月份要在 01 到 12 之間。")
        self.assertContains(bad, 'value="202613"')
        self.assertFalse(VehicleInventory.objects.filter(engine_number="YM-Q3").exists())

    def test_quick_create_renders_six_digit_input(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("inventory_quick_create")).content.decode()
        self.assertNotRegex(page, r'<select name="[^"]*manufactured_year_month"')
        self.assertRegex(page, r'<input type="text" name="vehicles-0-manufactured_year_month"[^>]*inputmode="numeric"[^>]*data-year-month')
        # 新增列用的範本也一樣
        self.assertRegex(page, r'name="vehicles-__prefix__-manufactured_year_month"[^>]*data-year-month')

    def test_six_digits_are_saved_as_year_slash_month(self):
        from django.utils import timezone
        from sales.inventory_forms import QuickInventoryEntryForm
        today = timezone.localdate()
        field = QuickInventoryEntryForm.base_fields["manufactured_year_month"]
        self.assertEqual(field.clean("202608"), "2026/08")
        self.assertEqual(field.clean("2026/8"), "2026/08")
        self.assertEqual(field.clean(""), "")
        for bad in ("2026", "202613", "194912"):
            with self.subTest(value=bad), self.assertRaises(ValidationError):
                field.clean(bad)
        nxt = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        with self.assertRaises(ValidationError):
            field.clean(f"{nxt[0]:04d}{nxt[1]:02d}")
