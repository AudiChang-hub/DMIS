"""T-430 B-03（使用者 2026-12-04）：「調車紀錄」只收調出，改名「調出紀錄」；車輛編輯頁的「調車歷程」其實是改實際位置，
改成「放在哪裡／位置異動」並加一行說明。網址不變、兩種紀錄不合併。"""
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from sales.back_source import SOURCE_LABELS
from sales.models import Store, VehicleColor, VehicleInventory, VehicleModel


class InventoryWordingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin", password="test-only")
        model = VehicleModel.objects.create(brand="測試", name="T430車型", energy_type="gas")
        color = VehicleColor.objects.create(vehicle_model=model, name="白")
        store = Store.objects.get_or_create(code="T430", defaults={"name": "T430測試店"})[0]
        cls.vehicle = VehicleInventory.objects.create(
            vehicle_model=model, color=color, engine_number="ENG-T430-00001", ownership_store=store,
            location_store=store, status="available", received_on=date(2026, 11, 1))

    def setUp(self):
        self.client.force_login(self.admin)

    def html(self, name, *args):
        response = self.client.get(reverse(name, args=args))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_transfer_out_records_are_called_transfer_out(self):
        url = reverse("transfer_signoff_list")
        for name in ("inventory_list", "inventory_receipt_list"):
            html = self.html(name)
            self.assertIn(f'href="{url}">調出紀錄</a>', html, name)
            self.assertNotIn("調車紀錄", html, name)
        html = self.html("transfer_signoff_list")
        self.assertIn("<h1>調出紀錄</h1>", html)
        self.assertIn("<title>調出紀錄｜", html)
        self.assertNotIn("調車紀錄", html)
        self.assertEqual(SOURCE_LABELS["transfer_signoff_list"], "調出紀錄")

    def test_vehicle_edit_calls_location_changes_by_their_name(self):
        html = self.html("inventory_edit", self.vehicle.pk)
        self.assertIn('<p class="eyebrow">放在哪裡</p><h2 id="transfer-history-title">位置異動</h2>', html)
        self.assertIn("改「實際位置」（放本店、放車行）的紀錄。調給別家（車改成已調出）看庫存頁首的「調出紀錄」。", html)
        self.assertIn('<h3 class="empty-state__title" data-empty-title>還沒有位置異動</h3>', html)  # T-480：共用空狀態
        for old in ("調車歷程", "車輛調度", "尚無調車紀錄"):
            self.assertNotIn(old, html)
