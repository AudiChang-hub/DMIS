"""T-179（使用者 2026-11-14 選方案 1）：配件主檔依 bikecity 訂購表重建。

- X：自填加購名稱只在「這次新增或改了名稱的列」加回主檔，舊單再存檔不會把已刪的名稱加回來。
- 一個配件可屬於多個類別（多對多，舊的單一類別外鍵同步寫入排序最前的類別）。
- 類別管理恢復：可新增、改名、排序、停用；只能刪沒有配件的類別。
"""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from sales.models import AccessoryCategory, AccessoryLine, AccessoryProduct
from sales.tests import test_completed_order_corrections as correction_tests

WORKSPACE = {"HTTP_X_ORDER_WORKSPACE": "1", "HTTP_ACCEPT": "application/json"}
ROW = {"accessory_category": "", "accessory_product": "other", "custom_name": "", "quantity": "1",
       "line_type": "purchase", "amount": "0", "labor_fee": "0", "note": ""}


class OrderSaveLearnsOnlyNewRowsTests(TestCase):
    setUpTestData = classmethod(correction_tests.CompletedOrderCorrectionTests.setUpTestData.__func__)
    setUp = correction_tests.CompletedOrderCorrectionTests.setUp
    order = correction_tests.CompletedOrderCorrectionTests.order
    payload = correction_tests.CompletedOrderCorrectionTests.payload

    def save(self, order, existing=(), new=(), **overrides):
        order.refresh_from_db()
        data = self.payload(order, **overrides)
        rows = [*existing, *new]
        data.update({"accessories-TOTAL_FORMS": str(len(rows)), "accessories-INITIAL_FORMS": str(len(existing))})
        for index, row in enumerate(rows):
            data.update({f"accessories-{index}-{key}": value for key, value in {**ROW, **row}.items()})
        response = self.client.post(reverse("order_edit", args=[order.pk]), data, **WORKSPACE)
        self.assertEqual(response.status_code, 200, response.content[:800])
        self.assertTrue(response.json()["ok"], response.json())
        return response.json()

    def old_row(self, line, **changes):
        return {"id": str(line.pk), "custom_name": line.name, "amount": str(line.amount),
                "labor_fee": str(line.labor_fee), "line_type": line.line_type, **changes}

    def test_resaving_old_order_does_not_bring_deleted_name_back(self):
        order = self.order()
        line = AccessoryLine.objects.create(order=order, name="腳踏飛翼", amount=Decimal("1150"))
        self.save(order, existing=[self.old_row(line)], owner_phone="0911222333")
        self.assertFalse(AccessoryProduct.objects.filter(name="腳踏飛翼").exists())
        line.refresh_from_db()
        self.assertEqual((line.name, line.amount, line.accessory_product_id), ("腳踏飛翼", Decimal("1150"), None))

    def test_new_and_renamed_rows_are_still_learned(self):
        category = AccessoryCategory.objects.get(name="其他")
        order = self.order()
        line = AccessoryLine.objects.create(order=order, name="舊名稱", amount=Decimal("300"))
        payload = self.save(order, existing=[self.old_row(line, custom_name="改過的名稱", accessory_category=str(category.pk))],
                            new=[{"custom_name": "新配件", "accessory_category": str(category.pk), "amount": "500"}])
        self.assertEqual(set(AccessoryProduct.objects.values_list("name", flat=True)), {"改過的名稱", "新配件"})
        self.assertFalse(AccessoryProduct.objects.filter(name="舊名稱").exists())
        self.assertEqual({item["name"] for item in payload["accessory_products_added"]}, {"改過的名稱", "新配件"})


class MultiCategoryAccessoryTests(TestCase):
    setUpTestData = classmethod(correction_tests.CompletedOrderCorrectionTests.setUpTestData.__func__)

    def setUp(self):
        self.client.force_login(self.user)
        self.saluto = AccessoryCategory.objects.create(name="Saluto 精品配件", sort_order=40)
        self.sui = AccessoryCategory.objects.create(name="SUI 精品配件", sort_order=50)
        self.kick = AccessoryProduct.objects.create(name="SUZUKI 踩發桿", sale_price=Decimal("2000"), labor_fee=Decimal("100"))
        self.kick.categories.set([self.sui, self.saluto])
        self.only_sui = AccessoryProduct.objects.create(name="SUI 前風鏡", sale_price=Decimal("3200"))
        self.only_sui.categories.add(self.sui)

    def test_one_product_shows_in_every_category_tab_but_once_in_all(self):
        url = reverse("accessory_product_list")
        response = self.client.get(url)
        counts = {tab["label"]: tab["count"] for tab in response.context["tabs"]}
        self.assertEqual((counts["Saluto 精品配件"], counts["SUI 精品配件"]), (1, 2))
        self.assertEqual(response.context["page_obj"].paginator.count, AccessoryProduct.objects.count())
        self.assertContains(response, "Saluto 精品配件、SUI 精品配件")
        for category in (self.saluto, self.sui):
            names = [row["product"].name for row in self.client.get(url, {"category": category.pk}).context["rows"]]
            self.assertIn("SUZUKI 踩發桿", names)

    def test_order_menu_lists_product_under_each_category(self):
        from sales.forms import AccessoryLineForm
        html = str(AccessoryLineForm()["accessory_product"])
        for label in ("Saluto 精品配件", "SUI 精品配件"):
            group = html.split(f'<optgroup label="{label}">', 1)[1].split("</optgroup>", 1)[0]
            self.assertIn(f'value="{self.kick.pk}"', group)
        self.assertLess(html.index('<optgroup label="Saluto 精品配件">'), html.index('<optgroup label="SUI 精品配件">'))

    def test_edit_form_saves_several_categories_and_bulk_keeps_others(self):
        response = self.client.post(reverse("accessory_product_edit", args=[self.only_sui.pk]), {
            "name": "SUI 前風鏡", "categories": [self.sui.pk, self.saluto.pk], "sale_price": "3200", "labor_fee": "0",
            "cost": "", "active": "on", "note": ""})
        self.assertRedirects(response, reverse("accessory_product_list"), fetch_redirect_response=False)
        self.assertEqual(set(self.only_sui.categories.all()), {self.sui, self.saluto})
        # 批次修改只送這一列，移出 Saluto、保留 SUI。
        self.only_sui.refresh_from_db()
        prefix = f"p{self.only_sui.pk}"
        response = self.client.post(reverse("accessory_product_list"), {
            "row": [str(self.only_sui.pk)], f"{prefix}-name": "SUI 前風鏡", f"{prefix}-categories": [str(self.sui.pk)],
            f"{prefix}-sale_price": "3200", f"{prefix}-labor_fee": "0", f"{prefix}-cost": "", f"{prefix}-active": "on",
            f"{prefix}-version": self.only_sui.updated_at.isoformat()})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(self.only_sui.categories.all()), [self.sui])
        self.assertEqual(set(self.kick.categories.all()), {self.sui, self.saluto})
        from django.contrib.admin.models import LogEntry
        self.assertIn("類別：Saluto 精品配件、SUI 精品配件 → SUI 精品配件",
                      LogEntry.objects.filter(object_id=str(self.only_sui.pk)).latest("pk").change_message)

    def test_category_with_products_cannot_be_deleted(self):
        self.client.post(reverse("accessory_category_list"), {"action": "delete", "category_id": self.saluto.pk})
        self.assertTrue(AccessoryCategory.objects.filter(pk=self.saluto.pk).exists())
