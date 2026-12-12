"""T-388（使用者 2026-12-02 選 A：沿用既有欄位）：領牌步驟「領牌資料與文件」多了發票號碼與發票日期。

- 讀寫營運資料既有的 balance_invoice_number／invoice_date，不新增 migration；畫面標籤叫「發票號碼」。
- 和領牌日、車牌同一個表單自動儲存、權限相同；有改就寫 OrderChange（改前、改後）。
- 訂單總覽「選號與領牌」列出發票號碼與發票日期，沒有值顯示「—」；Excel 匯入單的舊值照常顯示。
- 套表列印、匯出、搜尋讀的是同一組欄位，畫面上填的值會反映過去。
測試資料全部是合成的。
"""
import re
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import (
    LegacyImportBatch,
    LegacyImportRow,
    LegacySalesSnapshot,
    OrderChange,
    OrderEvent,
    OrderOperationsProfile,
    SalesOrder,
    Store,
    VehicleColor,
    VehicleInventory,
    VehicleModel,
    VehicleSettlementCostRule,
)
from sales.order_exchange.columns import COLUMN_BY_KEY
from sales.services.order_overview import build_order_overview
from sales.services.order_search import build_order_search_query
from sales.services.order_steps import order_step_url
from sales.services.positioned_template_pdf import order_print_values
from sales.tests.order_form_page import order_form_text

INVOICE_NUMBER = "ZZ00000388"  # 合成號碼


class RegistrationInvoiceTests(TestCase):
    def setUp(self):
        from sales.services.print_company import initialize_company

        self.admin = get_user_model().objects.create_superuser("admin388", "", "test-pass-388")
        self.client.force_login(self.admin)
        store = Store.objects.create(name="測試店", code="T388")
        self.model = VehicleModel.objects.create(brand="測試廠牌", name="測試車款 388", energy_type=VehicleModel.EnergyType.GAS,
                                                 displacement_cc=125)
        color = VehicleColor.objects.create(vehicle_model=self.model, name="灰")
        VehicleSettlementCostRule.objects.create(vehicle_model=self.model, amount=Decimal("60000"),
                                                 effective_from=date(2026, 1, 1))
        self.order = SalesOrder(
            owner_name="測試車主", owner_phone="0900000388", owner_address="測試地址", owner_id_number="A100000388",
            vehicle_model=self.model, color=color, vehicle_price=Decimal("75000"), deposit_amount=Decimal("5000"),
            actual_balance=Decimal("70000"), id_verified=True, status=SalesOrder.Status.ALLOCATION_PENDING,
        )
        initialize_company(self.order, self.admin)
        self.order.save()
        vehicle = VehicleInventory.objects.create(
            vehicle_model=self.model, color=color, engine_number="ENG-T388", ownership_store=store, location_store=store,
        )
        self.order.allocate(vehicle)
        self.save_url = reverse("registration_save", args=[self.order.pk])

    def autosave(self, client=None, **data):
        return (client or self.client).post(self.save_url, data, HTTP_X_ORDER_WORKSPACE="1", HTTP_ACCEPT="application/json")

    def profile(self):
        return OrderOperationsProfile.objects.get(order=self.order)

    def overview_rows(self, order=None):
        order = SalesOrder.objects.get(pk=(order or self.order).pk)
        section = next(s for s in build_order_overview(order)["sections"] if s["key"] == "registration")
        return {row["label"]: row for row in section["rows"]}

    def registration_form_html(self):
        page = self.client.get(order_step_url(self.order.pk, "registration")).content.decode()
        match = re.search(r'<form class="registration-data-form".*?</form>', page, re.S)
        self.assertIsNotNone(match, "領牌步驟要有領牌資料表單")
        return page, match.group(0)

    def test_fields_appear_in_registration_block(self):
        OrderOperationsProfile.objects.filter(order=self.order).update(
            balance_invoice_number=INVOICE_NUMBER, invoice_date=date(2026, 11, 30))
        page, form = self.registration_form_html()
        self.assertIn('data-workspace-save="registration"', form)
        self.assertIn('<label for="reg_balance_invoice_number">發票號碼</label>', form)
        self.assertIn('<label for="reg_invoice_date">發票日期</label>', form)
        self.assertIn(f'name="balance_invoice_number" value="{INVOICE_NUMBER}"', form)
        self.assertRegex(form, r'type="date" name="invoice_date" value="2026-11-30"')
        # 欄位在「車牌號碼」之後、自動儲存狀態之前，同一個表單。
        self.assertLess(form.index("final_plate_number"), form.index("balance_invoice_number"))
        self.assertLess(form.index("invoice_date"), form.index("data-autosave-status"))
        # 整頁只有這一組發票輸入框（收支等其他區塊不重複出現）；畫面不再用「尾款發票號碼」這個標籤。
        self.assertEqual(page.count('name="balance_invoice_number"'), 1)
        self.assertEqual(page.count('name="invoice_date"'), 1)
        self.assertNotIn(">尾款發票號碼<", order_form_text(page))

    def test_t391_invoice_date_left_and_number_right(self):
        """T-391：發票日期在左（領牌日期下方）、發票號碼在右（車牌下方）；模板順序＝Tab 順序＝手機單欄順序。"""
        from pathlib import Path

        from django.conf import settings

        _, form = self.registration_form_html()
        order = [form.index(key) for key in ('name="registration_date"', 'name="final_plate_number"',
                                             'name="invoice_date"', 'name="balance_invoice_number"', "data-autosave-status")]
        self.assertEqual(order, sorted(order))
        # T-478：領牌表單子元素樣式已搬到 order-detail.css，和 app.css 一起讀。
        css = "".join(
            (Path(settings.BASE_DIR) / "static" / "css" / name).read_text(encoding="utf-8")
            for name in ("app.css", "order-detail.css")
        )
        self.assertIn('"date plate submit" "help help ." "invoice-date invoice-number ."', css)
        self.assertIn('"date" "plate" "help" "invoice-date" "invoice-number" "submit"', css)
        self.assertNotRegex(css, r"\.registration-data-form__[\w-]+\s*\{[^}]*\border\s*:")

    def test_autosave_writes_existing_fields_and_audits(self):
        response = self.autosave(registration_date="2026-11-20", final_plate_number="abc-0388",
                                 balance_invoice_number=f"  {INVOICE_NUMBER} ", invoice_date="2026-11-18")
        self.assertEqual(response.status_code, 200, response.content[:300])
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("financial_revision", payload)
        profile = self.profile()
        self.assertEqual((profile.balance_invoice_number, profile.invoice_date), (INVOICE_NUMBER, date(2026, 11, 18)))
        self.assertEqual(payload["financial_revision"], profile.updated_at.isoformat(), "收支區塊的版本號跟著更新")
        change = OrderChange.objects.filter(order=self.order, changes__has_key="發票號碼").get()
        self.assertEqual(change.changes["發票號碼"], {"before": "未填", "after": INVOICE_NUMBER})
        self.assertEqual(change.changes["發票日期"], {"before": "未填", "after": "2026/11/18"})
        self.assertTrue(change.reason.startswith("領牌資料："))
        event = OrderEvent.objects.filter(order=self.order, event_type="registration_data_updated").latest("pk")
        self.assertIn(f"發票號碼 {INVOICE_NUMBER}", event.description)
        self.assertIn("發票日期 2026-11-18", event.description)

        # 再存一次但發票沒改：不另寫發票的變更紀錄；清空也照實寫入。
        self.autosave(registration_date="2026-11-20", final_plate_number="ABC-0388",
                      balance_invoice_number=INVOICE_NUMBER, invoice_date="2026-11-18")
        self.assertEqual(OrderChange.objects.filter(order=self.order, changes__has_key="發票號碼").count(), 1)
        self.autosave(registration_date="2026-11-20", final_plate_number="ABC-0388",
                      balance_invoice_number="", invoice_date="")
        profile = self.profile()
        self.assertEqual((profile.balance_invoice_number, profile.invoice_date), ("", None))
        latest = OrderChange.objects.filter(order=self.order, changes__has_key="發票號碼").latest("pk")
        self.assertEqual(latest.changes["發票號碼"], {"before": INVOICE_NUMBER, "after": "未填"})

    def test_blank_invoice_is_not_appended_to_event(self):
        response = self.autosave(registration_date="2026-11-20", final_plate_number="ABC-0388",
                                 balance_invoice_number="", invoice_date="")
        self.assertEqual(response.status_code, 200)
        event = OrderEvent.objects.filter(order=self.order, event_type="registration_data_updated").latest("pk")
        self.assertNotIn("發票", event.description, "沒填過發票的單，處理紀錄不多掛「發票 未填」")
        self.assertFalse(OrderChange.objects.filter(order=self.order, changes__has_key="發票號碼").exists())

    def test_invoice_change_does_not_overwrite_recalculated_finance(self):
        self.autosave(registration_date="2026-11-20", final_plate_number="ABC-0388",
                      balance_invoice_number=INVOICE_NUMBER, invoice_date="2026-11-18")
        self.assertEqual(self.profile().vehicle_cost, Decimal("60000"), "領牌日帶入的預估成本不被發票存檔覆蓋")

    def test_request_without_invoice_fields_keeps_existing_values(self):
        OrderOperationsProfile.objects.filter(order=self.order).update(
            balance_invoice_number=INVOICE_NUMBER, invoice_date=date(2026, 11, 30))
        response = self.autosave(registration_date="2026-11-20", final_plate_number="ABC-0388")
        self.assertEqual(response.status_code, 200)
        profile = self.profile()
        self.assertEqual((profile.balance_invoice_number, profile.invoice_date), (INVOICE_NUMBER, date(2026, 11, 30)))
        self.assertFalse(OrderChange.objects.filter(order=self.order, changes__has_key="發票號碼").exists())

    def test_invalid_invoice_date_is_rejected_with_field_error(self):
        response = self.autosave(registration_date="2026-11-20", final_plate_number="ABC-0388",
                                 balance_invoice_number=INVOICE_NUMBER, invoice_date="not-a-date")
        self.assertEqual(response.status_code, 400)
        self.assertIn("invoice_date", response.json()["errors"])
        self.order.refresh_from_db()
        self.assertIsNone(self.order.registration_date, "整格都不存")
        self.assertEqual(self.profile().balance_invoice_number, "")

    def test_account_without_operate_permission_cannot_change(self):
        OrderOperationsProfile.objects.filter(order=self.order).update(balance_invoice_number=INVOICE_NUMBER)
        viewer = get_user_model().objects.create_user("viewer388", password="test-pass-388")
        UserAccessState.objects.update_or_create(user=viewer, defaults={"configured": True})
        ScreenAccessGrant.objects.create(user=viewer, screen_key="orders", view=True)
        ScreenAccessGrant.objects.create(user=viewer, screen_key="work", view=True)
        client = self.client_class()
        client.force_login(viewer)
        response = self.autosave(client=client, registration_date="2026-11-20", final_plate_number="ABC-0388",
                                 balance_invoice_number="ZZ99999999", invoice_date="2026-11-18")
        self.assertEqual(response.status_code, 403)
        profile = self.profile()
        self.assertEqual((profile.balance_invoice_number, profile.invoice_date), (INVOICE_NUMBER, None))

        # 有訂單作業操作權限的店內帳號和領牌日、車牌一樣可以改。
        ScreenAccessGrant.objects.filter(user=viewer, screen_key="work").update(operate=True)
        response = self.autosave(client=client, registration_date="2026-11-20", final_plate_number="ABC-0388",
                                 balance_invoice_number="ZZ99999999", invoice_date="2026-11-18")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.profile().balance_invoice_number, "ZZ99999999")

    def test_overview_shows_invoice_rows_and_blank_dash(self):
        rows = self.overview_rows()
        for label in ("發票號碼", "發票日期"):
            self.assertEqual((rows[label]["value"], rows[label]["copy"]), ("—", ""), "沒有值和其他空欄位一樣顯示「—」")
        labels = list(rows)
        self.assertEqual(labels[-2:], ["發票日期", "發票號碼"])
        self.autosave(registration_date="2026-11-20", final_plate_number="ABC-0388",
                      balance_invoice_number=INVOICE_NUMBER, invoice_date="2026-11-18")
        rows = self.overview_rows()
        self.assertEqual((rows["發票號碼"]["value"], rows["發票號碼"]["copy"]), (INVOICE_NUMBER, INVOICE_NUMBER))
        self.assertEqual(rows["發票日期"]["value"], "2026/11/18")
        page = self.client.get(reverse("order_overview", args=[self.order.pk]), {"fragment": "1"}).content.decode()
        self.assertIn('data-label="發票號碼"', page)
        self.assertIn(INVOICE_NUMBER, page)
        self.assertIn("2026/11/18", page)

    def test_overview_shows_imported_order_values(self):
        batch = LegacyImportBatch.objects.create(import_type="operations", original_filename="synthetic.xlsx", file_size=0)
        row = LegacyImportRow.objects.create(batch=batch, sheet_name="銷貨", source_row=1, fingerprint="t388-invoice")
        LegacySalesSnapshot.objects.create(order=self.order, import_row=row)
        OrderOperationsProfile.objects.filter(order=self.order).update(
            balance_invoice_number="YY00000001", invoice_date=date(2025, 3, 4))
        rows = self.overview_rows()
        self.assertEqual(rows["發票號碼"]["value"], "YY00000001")
        self.assertEqual(rows["發票日期"]["value"], "2025/03/04")
        _page, form = self.registration_form_html()
        self.assertIn('value="YY00000001"', form)

    def test_order_without_operations_profile_shows_blank(self):
        OrderOperationsProfile.objects.filter(order=self.order).delete()
        rows = self.overview_rows()
        self.assertEqual((rows["發票號碼"]["value"], rows["發票日期"]["value"]), ("—", "—"))
        page = self.client.get(order_step_url(self.order.pk, "registration"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="balance_invoice_number"')

    def test_print_export_and_search_read_values_entered_on_screen(self):
        self.autosave(registration_date="2026-11-20", final_plate_number="ABC-0388",
                      balance_invoice_number=INVOICE_NUMBER, invoice_date="2026-11-18")
        order = SalesOrder.objects.get(pk=self.order.pk)
        values = order_print_values(order)
        self.assertEqual(values["invoice_number"], INVOICE_NUMBER)
        self.assertTrue(values["invoice_date"])
        # 匯出欄名不變（「尾款發票號碼」「發票日期」），值是畫面上填的。
        self.assertEqual(COLUMN_BY_KEY["balance_invoice_number"].label, "尾款發票號碼")
        self.assertEqual(COLUMN_BY_KEY["invoice_date"].label, "發票日期")
        self.assertEqual(COLUMN_BY_KEY["balance_invoice_number"].getter(order), INVOICE_NUMBER)
        self.assertEqual(COLUMN_BY_KEY["invoice_date"].getter(order), date(2026, 11, 18))
        self.assertTrue(SalesOrder.objects.filter(build_order_search_query(INVOICE_NUMBER), pk=order.pk).exists())

    def test_database_labels_unchanged(self):
        self.assertEqual(OrderOperationsProfile._meta.get_field("balance_invoice_number").verbose_name, "尾款發票號碼")
        self.assertEqual(OrderOperationsProfile._meta.get_field("invoice_date").verbose_name, "發票日期")
