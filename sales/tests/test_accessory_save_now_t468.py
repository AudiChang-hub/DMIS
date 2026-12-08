"""配件區「儲存配件」鍵（T-468，使用者 2026-12-08 選方案 A）。

平板觸控鍵盤很少離開欄位，打字後要等自動存才更新應收；訂單頁配件區在「＋ 新增配件」旁加一顆立即儲存的鍵。
建單精靈沒有自動存，不加這顆鍵，新增配件的版面維持原樣。前端行為見 tests/frontend/accessory-save-now-t468.test.cjs。
"""
import re
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from sales.models import SalesOrder, VehicleColor, VehicleModel
from sales.services.order_steps import order_step_url

SAVE_NOW = "data-workspace-save-now"


class AccessorySaveNowButtonTests(TestCase):
    def setUp(self):
        from sales.services.print_company import initialize_company

        self.user = get_user_model().objects.create_superuser("t468", "", "test-pass-123")
        self.client.force_login(self.user)
        model = VehicleModel.objects.create(brand="SUZUKI", name="SUI 125", energy_type=VehicleModel.EnergyType.GAS)
        color = VehicleColor.objects.create(vehicle_model=model, name="灰")
        self.order = SalesOrder(
            owner_name="王小明", owner_phone="0912345678", owner_address="新北市汐止區", owner_id_number="A123456789",
            vehicle_model=model, color=color, vehicle_price=Decimal("75000"), deposit_amount=Decimal("5000"),
            actual_balance=Decimal("70000"), id_verified=True, status=SalesOrder.Status.ALLOCATION_PENDING,
        )
        initialize_company(self.order, self.user)
        self.order.save()

    def test_order_page_has_one_save_button_next_to_add_accessory(self):
        page = self.client.get(order_step_url(self.order.pk, "order")).content.decode()
        self.assertEqual(page.count(SAVE_NOW), 1)
        accessories = page.split('id="accessories"', 1)[1].split('id="tradein"', 1)[0]
        actions = re.search(r'<div class="accessory-actions">(.*?)</div>', accessories, re.S)
        self.assertIsNotNone(actions, "新增配件與儲存配件在同一排")
        row = actions.group(1)
        self.assertLess(row.index('id="add-accessory"'), row.index(SAVE_NOW), "儲存配件在新增配件右邊")
        button = re.search(r"<button[^>]*" + SAVE_NOW + r"[^>]*>(.*?)</button>", row, re.S)
        self.assertIsNotNone(button)
        self.assertIn('type="button"', button.group(0), "不是 submit：走自動存的提示方式，不跳全頁訊息")
        self.assertIn("儲存配件", button.group(1))
        # 鍵在訂單表單裡，點了才存得到這張表單。
        form = page.split('id="order-form"', 1)[1].split("</form>", 1)[0]
        self.assertIn(SAVE_NOW, form)

    def test_wizard_has_no_save_button_and_add_accessory_markup_unchanged(self):
        page = self.client.get(reverse("order_create")).content.decode()
        self.assertIn('id="add-accessory"', page)
        self.assertNotIn(SAVE_NOW, page)
        self.assertNotIn('class="accessory-actions"', page)
        self.assertIn(
            '<template id="empty-accessory">', page.split('id="accessory-forms"', 1)[1].split('id="add-accessory"', 1)[0]
        )
