"""T-522：微型電動二輪車沒有車控與電池合約（使用者 2026-12-11 確認）。

交車頁不顯示車控與電池合約、交車不要求勾「車控與電池合約已確認」；一般電動車、輕型電動車照舊，油車照舊不顯示。
微電車既有的車控資料不刪，只是不顯示。"""
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.forms import DeliveryCompletionForm, OrderOperationsForm
from sales.models import OrderOperationsProfile, VehicleModel
from sales.order_exchange.reimport import _payload
from sales.services import order_workspace
from sales.tests import test_order_steps as steps

BLOCKER = "電動車須先在「交車前確認」勾選「車控與電池合約已確認」。"


class MicroElectricVehicleControlTests(TestCase):
    setUp = steps.OrderStepTests.setUp
    make_order = steps.OrderStepTests.make_order
    registered_v2 = steps.OrderStepTests.registered_v2

    def order_with(self, energy_type):
        VehicleModel.objects.filter(pk=self.model.pk).update(energy_type=VehicleModel.EnergyType.GAS)
        order, _vehicle = self.registered_v2()  # 夾具的庫存車是油車號碼，建好單再換車型能源別（同 test_delivery_prep）
        VehicleModel.objects.filter(pk=self.model.pk).update(energy_type=energy_type)
        OrderOperationsProfile.objects.filter(order=order).update(
            vehicle_control_confirmed_at=None, vehicle_control_confirmed_by="")
        order.refresh_from_db()
        return order

    def delivery_panel(self, order):
        self.client.force_login(self.user)
        page = self.client.get(reverse("order_detail", args=[order.pk])).content.decode()
        return page.split('id="panel-delivery"', 1)[1].split('id="panel-subsidy"', 1)[0]

    def test_micro_electric_is_not_blocked_by_vehicle_control(self):
        order = self.order_with(VehicleModel.EnergyType.MICRO_ELECTRIC)
        self.assertTrue(order.is_electric_vehicle)  # 信封、車身號碼等其他用途照舊算電車
        self.assertNotIn(BLOCKER, order.delivery_blockers(ignore_balance=True))
        self.assertNotIn("vehicle_control_checked", DeliveryCompletionForm(order).fields)
        self.assertFalse(order.needs_vehicle_control_contract)

    def test_micro_electric_delivery_page_has_no_vehicle_control_contract(self):
        order = self.order_with(VehicleModel.EnergyType.MICRO_ELECTRIC)
        delivery = self.delivery_panel(order)
        self.assertIn("交車前確認", delivery)
        for hidden in ("車控與電池合約", "車控、電池合約", "operations-vehicle_control_confirmed",
                       "vehicle_control_checked", "operations-vehicle_control_account"):
            self.assertNotIn(hidden, delivery)

    def test_electric_and_light_electric_still_require_confirmation(self):
        for energy_type in (VehicleModel.EnergyType.ELECTRIC, VehicleModel.EnergyType.LIGHT_ELECTRIC):
            with self.subTest(energy_type=energy_type):
                order = self.order_with(energy_type)
                self.assertTrue(order.needs_vehicle_control_contract)
                self.assertIn(BLOCKER, order.delivery_blockers(ignore_balance=True))
                self.assertIn("vehicle_control_checked", DeliveryCompletionForm(order).fields)
                delivery = self.delivery_panel(order)
                for shown in ("車控與電池合約", "operations-vehicle_control_confirmed", "vehicle_control_checked"):
                    self.assertIn(shown, delivery)

    def test_gas_still_has_no_vehicle_control_contract(self):
        order = self.order_with(VehicleModel.EnergyType.GAS)
        self.assertFalse(order.needs_vehicle_control_contract)
        self.assertNotIn(BLOCKER, order.delivery_blockers(ignore_balance=True))
        delivery = self.delivery_panel(order)
        for hidden in ("車控與電池合約", "operations-vehicle_control_confirmed", "vehicle_control_checked"):
            self.assertNotIn(hidden, delivery)

    def test_micro_electric_existing_vehicle_control_data_is_kept(self):
        order = self.order_with(VehicleModel.EnergyType.MICRO_ELECTRIC)
        confirmed_at = timezone.now()
        OrderOperationsProfile.objects.filter(order=order).update(
            vehicle_control_account="micro-owner", battery_account="battery-1",
            vehicle_control_confirmed_at=confirmed_at, vehicle_control_confirmed_by="舊確認人")
        self.client.force_login(self.user)
        url = reverse("order_operations", args=[order.pk])
        page = self.client.get(url).content.decode()
        self.assertNotIn("車控與電池合約", page)
        profile = OrderOperationsProfile.objects.get(order=order)
        # 獨立營運頁送出時畫面上沒有車控欄位，不可把既有資料清空：照畫面組出整張表單，拿掉車控與電池那組欄位。
        form = OrderOperationsForm(instance=profile, prefix="operations", section="standalone")
        data = _payload(form)
        for name in OrderOperationsForm.FULFILLMENT_SECTION_FIELDS:
            data.pop(f"operations-{name}", None)
        payments = order_workspace.payment_formset_for(order)
        for sub in (payments.management_form, *payments.forms):
            data.update(_payload(sub))
        before = profile.updated_at
        self.client.post(url, data)
        profile.refresh_from_db()
        self.assertNotEqual(profile.updated_at, before, "獨立營運頁送出應有存檔")
        self.assertEqual((profile.vehicle_control_account, profile.battery_account), ("micro-owner", "battery-1"))
        self.assertEqual(profile.vehicle_control_confirmed_at, confirmed_at)
        self.assertEqual(profile.vehicle_control_confirmed_by, "舊確認人")
