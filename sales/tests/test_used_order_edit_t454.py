"""T-454 中古車訂單在訂單頁「訂車與配件」自動儲存回 500（2.56.0 T-443 起）。

根因：訂單頁自動儲存的 OrderEditForm 會拿掉 is_trade_in_subsidy（不在這個畫面），
但 SalesOrderForm.clean() 對中古車仍把 cleaned_data["is_trade_in_subsidy"] 設成 False；
Django construct_instance 看到 Meta.fields 有、cleaned_data 也有這個 key，就去取
form["is_trade_in_subsidy"]，表單沒有這個欄位而丟出 KeyError。
"""
from decimal import Decimal

from django.urls import reverse

from sales.forms import OrderEditForm, SalesOrderForm
from sales.models import AccessoryCategory, AccessoryLine, SalesOrder
from sales.tests.test_order_workspace import form_data, formset_data
from sales.tests.test_used_transaction_t443 import REGULAR, Base


class UsedOrderWorkspaceSaveTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)

    def detail(self, order):
        response = self.client.get(reverse("order_detail", args=[order.pk]), {"tab": "order"})
        self.assertEqual(response.status_code, 200)
        return response

    def workspace_payload(self, response, accessory=False, **changes):
        formset = response.context["formset"]
        data = {**form_data(response.context["form"]), **formset_data(formset),
                **formset_data(response.context["fee_formset"]),
                "_order_revision": response.context["order"].revision, "_workspace": "1"}
        if accessory:
            prefix = formset.prefix
            index = int(data[f"{prefix}-TOTAL_FORMS"])
            category, _ = AccessoryCategory.objects.get_or_create(name="T454 類別")
            data[f"{prefix}-TOTAL_FORMS"] = str(index + 1)
            data.update({
                f"{prefix}-{index}-accessory_category": str(category.pk),
                f"{prefix}-{index}-accessory_product": "other", f"{prefix}-{index}-custom_name": "T454 安全帽",
                f"{prefix}-{index}-quantity": "1", f"{prefix}-{index}-line_type": "purchase",
                f"{prefix}-{index}-amount": "1200", f"{prefix}-{index}-labor_fee": "0",
            })
        data.update(changes)
        return data

    def save(self, order, **kwargs):
        data = self.workspace_payload(self.detail(order), **kwargs)
        return self.client.post(reverse("order_edit", args=[order.pk]), data, HTTP_X_ORDER_WORKSPACE="1")

    def test_used_order_autosave_adds_accessory(self):
        used = self.create_used()
        self.assertFalse(used.is_trade_in_subsidy)
        response = self.save(used, accessory=True)
        self.assertEqual(response.status_code, 200, response.content)
        used.refresh_from_db()
        self.assertTrue(AccessoryLine.objects.filter(order=used, name="T454 安全帽", amount=Decimal("1200")).exists())
        self.assertFalse(used.is_trade_in_subsidy)
        self.assertEqual(used.transaction_type, SalesOrder.TransactionType.USED)

    def test_used_order_autosave_changes_a_plain_field(self):
        used = self.create_used()
        response = self.save(used, note="T454 備註")
        self.assertEqual(response.status_code, 200, response.content)
        used.refresh_from_db()
        self.assertEqual(used.note, "T454 備註")
        self.assertFalse(used.is_trade_in_subsidy)

    def test_edit_form_without_subsidy_field_validates_used_order(self):
        # 訂單頁自動儲存與匯出回匯（order_exchange/reimport）都會拿掉這兩個欄位。
        used = self.create_used()
        data = self.used_data(vehicle_model=str(used.vehicle_model_id), color=str(used.color_id),
                              plate_insurance_fee="0", note="T454")
        form = OrderEditForm(data, instance=used)
        for name in ("is_trade_in_subsidy", "old_owner_different"):
            form.fields.pop(name, None)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn("is_trade_in_subsidy", form.cleaned_data)
        saved = form.save()
        self.assertFalse(saved.is_trade_in_subsidy)
        self.assertEqual(saved.note, "T454")

    # 守門：新車與汰舊補助欄位的既有行為不變。
    def test_regular_order_autosave_keeps_trade_in_subsidy(self):
        order = self.make_order(REGULAR, is_trade_in_subsidy=True)
        response = self.save(order, accessory=True)
        self.assertEqual(response.status_code, 200, response.content)
        order.refresh_from_db()
        self.assertTrue(order.is_trade_in_subsidy)
        self.assertTrue(AccessoryLine.objects.filter(order=order, name="T454 安全帽").exists())

    def test_new_order_form_still_saves_trade_in_subsidy_for_new_cars(self):
        form = SalesOrderForm(data=self.post_data(is_trade_in_subsidy="on"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.save().is_trade_in_subsidy)

    def test_new_order_form_still_forces_used_orders_off_trade_in_subsidy(self):
        form = SalesOrderForm(data=self.used_data(is_trade_in_subsidy="on"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(form.save().is_trade_in_subsidy)
