"""車色色碼（T-223）：欄位、顯示「名稱 色碼」、機種與售價可編輯。"""
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import SalesOrder, VehicleColor, VehicleModel
from sales.services.order_search import build_order_search_payload
from sales.services.vehicle_model_copy import execute_new_year


def make_order(model, color, **kwargs):
    fields = dict(
        source_type="store", order_date=date(2026, 9, 1), owner_type="local", owner_name="色碼測試",
        owner_id_number="A123456789", owner_phone="0912345678", owner_address="測試地址",
        vehicle_model=model, color=color, vehicle_price=Decimal("79800"), plate_insurance_fee=Decimal("2350"),
        payment_type="cash", delivery_method="store_pickup",
    )
    fields.update(kwargs)
    order = SalesOrder(**fields)
    order.calculated_balance = order.calculate_balance()
    order.actual_balance = order.calculated_balance
    order.save()
    return order


class ColorCodeDisplayTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin", password="Test-Only-123")
        cls.model = VehicleModel.objects.create(brand="SUZUKI", name="SUI 125", model_number="UC125", energy_type="gas",
                                                model_year=2026, model_code="drum", displacement_cc=125)
        cls.coded = VehicleColor.objects.create(vehicle_model=cls.model, name="帕瑪森白", code="W17")
        cls.plain = VehicleColor.objects.create(vehicle_model=cls.model, name="白")

    def setUp(self):
        self.client.force_login(self.admin)

    def test_label_shows_code_only_when_present(self):
        self.assertEqual(self.coded.label, "帕瑪森白 W17")
        self.assertEqual(self.plain.label, "白")
        self.assertEqual(VehicleColor.objects.get(pk=self.plain.pk).code, "")

    def test_order_detail_and_list_show_name_and_code(self):
        order = make_order(self.model, self.coded)
        self.assertContains(self.client.get(reverse("order_detail", args=[order.pk])), "帕瑪森白 W17")
        self.assertContains(self.client.get(reverse("order_list")), "帕瑪森白 W17")
        plain_order = make_order(self.model, self.plain)
        response = self.client.get(reverse("order_detail", args=[plain_order.pk]))
        self.assertContains(response, "<strong>白</strong>", html=True)

    def test_color_options_api_and_search_payload_use_label(self):
        response = self.client.get(reverse("vehicle_colors"), {"model": self.model.pk})
        self.assertCountEqual(response.json()["results"], [
            {"id": self.plain.pk, "name": "白"}, {"id": self.coded.pk, "name": "帕瑪森白 W17"},
        ])
        order = make_order(self.model, self.coded)
        payload = build_order_search_payload(SalesOrder.objects.get(pk=order.pk))
        self.assertIn("帕瑪森白 W17", [item.get("value") for item in payload if item.get("label") == "車色"])

    def test_vehicle_model_form_edits_code(self):
        url = reverse("vehicle_model_edit", args=[self.model.pk])
        page = self.client.get(url)
        self.assertContains(page, 'name="colors-0-code"')
        form = page.context["form"]
        formset = page.context["color_formset"]
        data = {key: value for key, value in form.initial.items() if value is not None and not isinstance(value, (list, tuple))}
        data.update({"action": "save_model", "name": self.model.name, "brand": self.model.brand,
                     "model_number": self.model.model_number, "energy_type": "gas"})
        for name, field in form.fields.items():
            value = form.initial.get(name, field.initial)
            if value not in (None, "") and name not in data and not isinstance(value, (list, tuple)):
                data[name] = value
        data.update({"colors-TOTAL_FORMS": "2", "colors-INITIAL_FORMS": "2", "colors-MIN_NUM_FORMS": "0",
                     "colors-MAX_NUM_FORMS": "1000"})
        for index, color_form in enumerate(formset.forms):
            color = color_form.instance
            data.update({f"colors-{index}-id": color.pk, f"colors-{index}-name": color.name,
                         f"colors-{index}-code": " w 17 " if color.pk == self.plain.pk else color.code,
                         f"colors-{index}-active": "on"})
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
        self.plain.refresh_from_db()
        self.assertEqual(self.plain.code, "W17")

    def test_copy_to_new_year_keeps_code(self):
        execute_new_year(entries=[(self.model.pk, 2027)], effective_from=timezone.localdate(), datasets=[],
                         extras=["colors"], activate=False, actor=self.admin)
        new_model = VehicleModel.objects.get(name="SUI 125", model_year=2027)
        self.assertEqual(dict(new_model.colors.values_list("name", "code")), {"帕瑪森白": "W17", "白": ""})
