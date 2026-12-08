"""T-443 中古車訂單（使用者 2026-12-07 選方案 A，13 題決定見 BUSINESS_RULES「中古車」）。

- 車型、車色直接打字：系統建立廠牌「中古車」、停用的車型與車色，不進新車清單。
- 不算台數、金額照算；既有平均（每台淨利、平均車價）只算新車，分子、分母同一批單。
- 只能本店單；付款現金、匯款、分期（自訂分期），不能刷卡；沒有傭金；不套新車結算成本；牌險費預設 0。
- 不占新車庫存：配車步驟按「確認車輛資料」；領牌步驟叫「過戶」。
- 代交車、中獎車、一般新車的既有行為不變（各段都有對照）。
"""
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import QueryDict
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.forms import DeliveryCompletionForm, OrderOperationsForm, SalesOrderForm, USED_LEDGER_HELP
from sales.models import (
    LegacyImportBatch, LegacyImportRow, LegacySalesSnapshot, OrderOperationsProfile, ReportDefinition, SalesOrder,
    RegistrationDocument, SalesOrderSearchIndex, SalesSource, Store, SubsidyProgram, VehicleColor, VehicleInventory,
    VehicleModel, VehicleSettlementCostRule,
)
from sales.order_exchange import columns as export_columns
from sales.reporting.engine import base_query, card_result, dimension_labels, fixed_color
from sales.reporting.forms import FilterForm
from sales.reporting.source_compatibility import sales_source_expression, sales_source_query
from sales.reporting.views import initial_config
from sales.services import operations_cockpit
from sales.services.dashboard_metrics import build_dashboard_metrics
from sales.services.dealer_commission import store_staff_commission
from sales.services.order_filters import TRANSACTION_SCOPES, performance_orders
from sales.services.order_next_actions import build_order_next_actions as build_next_actions
from sales.services.order_search import rebuild_order_search_index
from sales.services.order_steps import build_order_steps
from sales.services.settlement_cost import apply_order_settlement_cost
from sales.services.used_vehicle import USED_VEHICLE_BRAND, confirm_used_vehicle, resolve_used_vehicle

USED = SalesOrder.TransactionType.USED
PROXY = SalesOrder.TransactionType.PROXY_DELIVERY
PRIZE = SalesOrder.TransactionType.PRIZE
REGULAR = SalesOrder.TransactionType.REGULAR_NEW
TODAY = date(2026, 11, 20)
TODAY_NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Asia/Taipei"))


def mark_imported(order, fingerprint):
    batch = LegacyImportBatch.objects.create(import_type="operations", original_filename="t443.xlsx", file_size=0)
    row = LegacyImportRow.objects.create(batch=batch, sheet_name="銷貨", source_row=1, fingerprint=fingerprint)
    LegacySalesSnapshot.objects.create(order=order, import_row=row)
    return SalesOrder.objects.get(pk=order.pk)


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        # 帳號名稱要是 admin：系統管理員才有淨利、收支等全部畫面。
        cls.admin = get_user_model().objects.create_superuser("admin", "t443@example.invalid", "Test-Only-123")
        cls.dealer = SalesSource.objects.create(name="甲車行", source_type="dealer")
        cls.platform = SalesSource.objects.create(name="示範平台", source_type="platform")
        cls.staff = SalesSource.objects.create(name="示範人員", source_type="store", staff_commission=800)
        cls.model = VehicleModel.objects.create(brand="SUZUKI", name="中古測試新車", energy_type="gas",
                                                displacement_cc=125, base_dealer_commission=2000)
        cls.color = VehicleColor.objects.create(vehicle_model=cls.model, name="白")
        VehicleSettlementCostRule.objects.create(vehicle_model=cls.model, amount=56000, effective_from=date(2025, 1, 1))

    def setUp(self):
        cache.clear()

    def post_data(self, **kwargs):
        data = dict(source_type="store", source="", owner_type="company", owner_name="測試公司",
                    owner_id_number="83739807", owner_phone="0912345678", owner_address="測試地址",
                    vehicle_model=str(self.model.pk), color=str(self.color.pk), payment_type="cash", vehicle_price="70000",
                    transaction_type="regular_new", plate_choice="none", delivery_method="store_pickup",
                    deposit_amount="0", plate_insurance_fee="2350", installment_opening_fee="0")
        data.update(kwargs)
        return data

    def used_data(self, **kwargs):
        defaults = dict(transaction_type=USED, vehicle_model="", color="", used_model_text="SYM JET SL 125 2019 年",
                        used_color_text="消光黑", vehicle_price="35000", plate_insurance_fee="")
        defaults.update(kwargs)
        return self.post_data(**defaults)

    def create_used(self, **kwargs):
        form = SalesOrderForm(data=self.used_data(**kwargs))
        self.assertTrue(form.is_valid(), form.errors)
        return SalesOrder.objects.get(pk=form.save().pk)

    def make_order(self, kind=REGULAR, **kwargs):
        fields = dict(
            transaction_type=kind, source_type="store", source=None, order_date=date(2026, 11, 1),
            owner_type="company", owner_name="合成車主", owner_id_number="83739807", owner_phone="0912345678",
            owner_address="合成地址", vehicle_model=self.model, color=self.color,
            vehicle_price=Decimal("0") if kind in SalesOrder.NON_PERFORMANCE_TRANSACTION_TYPES else Decimal("70000"),
            plate_insurance_fee=Decimal("2350"), payment_type="cash", delivery_method="store_pickup",
        )
        fields.update(kwargs)
        order = SalesOrder(**fields)
        order.calculated_balance = order.calculate_balance()
        order.actual_balance = order.calculated_balance
        order.save()
        return order

    def registered(self, kind=REGULAR, day=TODAY, cost=None, **kwargs):
        kwargs.setdefault("status", "completed")
        order = self.make_order(kind, registration_date=day, established_on=day,
                                registration_completed_at=timezone.now(), **kwargs)
        apply_order_settlement_cost(order, "測試人員", lock=True)
        if cost is not None:
            OrderOperationsProfile.objects.filter(order=order).update(vehicle_cost=cost)
        return SalesOrder.objects.get(pk=order.pk)

    def profile(self, order):
        return OrderOperationsProfile.objects.get(order=order)


class RuleConstantsTests(Base):
    def test_unit_types_add_used_without_touching_non_performance(self):
        self.assertEqual(set(SalesOrder.NON_PERFORMANCE_TRANSACTION_TYPES), {PROXY, PRIZE})
        self.assertEqual(set(SalesOrder.NON_UNIT_TRANSACTION_TYPES), {PROXY, PRIZE, USED})
        for kind in SalesOrder.TransactionType.values:
            order = SalesOrder(transaction_type=kind)
            self.assertEqual(order.counts_as_unit, kind not in (PROXY, PRIZE, USED), kind)
            self.assertEqual(order.is_non_performance, kind in (PROXY, PRIZE), kind)
        # 中古車的車價與成本照算：不是 zero_vehicle_finance。
        self.assertFalse(SalesOrder(transaction_type=USED).zero_vehicle_finance)

    def test_order_list_scopes(self):
        self.make_order(USED)
        self.make_order(PROXY)
        regular = self.make_order(REGULAR)
        self.assertEqual(list(performance_orders(SalesOrder.objects.all()).values_list("pk", flat=True)), [regular.pk])
        _label, used_q = TRANSACTION_SCOPES["used"]
        self.assertEqual(SalesOrder.objects.filter(used_q).count(), 1)


class OrderFormTests(Base):
    def test_typed_model_and_color_create_inactive_used_vehicle(self):
        order = self.create_used(used_vehicle_identifier=" fa6e-123456 ", used_plate_number="abc-1234")
        self.assertEqual(order.vehicle_model.brand, USED_VEHICLE_BRAND)
        self.assertEqual(order.vehicle_model.name, "SYM JET SL 125 2019 年")
        self.assertFalse(order.vehicle_model.active)
        self.assertEqual((order.color.name, order.color.active), ("消光黑", False))
        self.assertEqual(order.used_vehicle_identifier, "FA6E-123456")
        self.assertEqual(order.final_plate_number, "ABC-1234")   # 原車牌，過戶步驟預帶同一個
        self.assertEqual(order.status, SalesOrder.Status.ALLOCATION_PENDING)
        # 同名同色共用一筆，不重複建立。
        again = self.create_used()
        self.assertEqual((again.vehicle_model_id, again.color_id), (order.vehicle_model_id, order.color_id))
        self.assertEqual(VehicleModel.objects.filter(brand=USED_VEHICLE_BRAND).count(), 1)

    def test_used_models_stay_out_of_new_order_lists(self):
        used = self.create_used()
        choices = SalesOrderForm().fields["vehicle_model"].queryset
        self.assertNotIn(used.vehicle_model, choices)
        self.assertIn(self.model, choices)
        # 這張中古車單自己的車型、車色在訂單頁仍選得到，自動儲存不被擋。
        form = SalesOrderForm(instance=used)
        self.assertIn(used.vehicle_model, form.fields["vehicle_model"].queryset)
        self.assertIn(used.color, form.fields["color"].queryset)
        self.assertEqual(form.initial["used_model_text"], "SYM JET SL 125 2019 年")
        # 車型主檔不列中古車專用車型。
        self.client.force_login(self.admin)
        response = self.client.get(reverse("vehicle_model_list"), {"status": "inactive"})
        self.assertNotContains(response, "SYM JET SL 125 2019 年")

    def test_editing_without_changing_text_keeps_the_same_model(self):
        used = self.create_used()
        data = self.used_data(used_model_text="SYM JET SL 125 2019 年", vehicle_model=str(used.vehicle_model_id),
                              color=str(used.color_id), plate_insurance_fee="0")
        form = SalesOrderForm(data=data, instance=used)
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        self.assertEqual((saved.vehicle_model_id, saved.color_id), (used.vehicle_model_id, used.color_id))

    def test_model_text_is_required(self):
        form = SalesOrderForm(data=self.used_data(used_model_text=""))
        self.assertFalse(form.is_valid())
        self.assertIn(SalesOrderForm.USED_MODEL_ERROR, form.errors["used_model_text"])

    def test_only_store_orders(self):
        for source_type, source in (("dealer", self.dealer), ("platform", self.platform)):
            with self.subTest(source_type=source_type):
                form = SalesOrderForm(data=self.used_data(source_type=source_type, source=str(source.pk)))
                self.assertFalse(form.is_valid())
                self.assertIn(SalesOrderForm.USED_SOURCE_ERROR, form.errors["source_type"])
        with self.assertRaises(ValidationError):
            order = self.create_used()
            order.source_type, order.source = "dealer", self.dealer
            order.full_clean()

    def test_payment_methods_cash_transfer_installment_but_not_card(self):
        for splits in ([{"method": "cash", "amount": 35000}], [{"method": "transfer", "amount": 35000}],
                       [{"method": "cash", "amount": 5000}, {"method": "transfer", "amount": 30000}]):
            with self.subTest(splits=splits):
                form = SalesOrderForm(data=self.used_data(payment_splits=json.dumps(splits)))
                self.assertTrue(form.is_valid(), form.errors)
        form = SalesOrderForm(data=self.used_data(payment_splits=json.dumps([{"method": "card", "amount": 35000}])))
        self.assertFalse(form.is_valid())
        self.assertIn(SalesOrderForm.USED_PAYMENT_ERROR, form.errors["payment_splits"])
        # 分期沒有車型方案：一律自訂分期。
        form = SalesOrderForm(data=self.used_data(
            payment_splits=json.dumps([{"method": "installment", "amount": 35000}]), installment_company="示範分期",
            installment_periods="12", installment_monthly="3200", installment_opening_fee="0"))
        self.assertTrue(form.is_valid(), form.errors)
        order = form.save()
        self.assertEqual((order.payment_type, order.installment_custom), ("installment", True))

    def test_no_commission_recipient(self):
        form = SalesOrderForm(data=self.used_data(assign_commission_to_other="True", commission_recipient=str(self.dealer.pk)))
        self.assertFalse(form.is_valid())
        self.assertIn(SalesOrderForm.USED_RECIPIENT_ERROR, form.errors["commission_recipient"])

    def test_plate_fee_defaults_to_zero_without_new_car_estimate(self):
        # 選清單裡有規費試算的油車車型也一樣：中古車不套新車試算（Q13）。
        form = SalesOrderForm(data=self.used_data(used_model_text="", vehicle_model=str(self.model.pk),
                                                  color=str(self.color.pk)))
        self.assertFalse(form.is_valid())   # 中古車一律打字
        order = self.create_used()
        self.assertEqual((order.plate_insurance_fee, order.registration_calculated_total), (0, 0))
        self.assertFalse(order.plate_insurance_auto)
        manual = self.create_used(plate_insurance_fee="1800")
        self.assertEqual(manual.plate_insurance_fee, 1800)

    def test_cannot_switch_allocated_new_car_to_used(self):
        order = self.make_order()
        store = Store.objects.create(name="示範店", code="T443")
        vehicle = VehicleInventory.objects.create(vehicle_model=self.model, color=self.color, engine_number="ENG-T443",
                                                  ownership_store=store, location_store=store)
        order.allocate(vehicle)
        order = SalesOrder.objects.get(pk=order.pk)
        order.transaction_type = USED
        with self.assertRaisesMessage(ValidationError, "已配新車庫存的訂單不能改成中古車交易"):
            order.full_clean()


class FinanceTests(Base):
    def test_no_new_car_settlement_cost_and_profit_pending_until_cost_entered(self):
        order = self.make_order(USED, source=self.staff, registration_date=TODAY)
        profile = apply_order_settlement_cost(order, "測試人員", lock=True)
        self.assertEqual(profile.vehicle_cost, 0)                 # 不帶新車結算成本 56,000
        self.assertIsNone(profile.vehicle_cost_locked_at)          # 過戶也不鎖定，收購價人工填
        self.assertFalse(profile.profit_is_ready)                  # 淨利待補
        OrderOperationsProfile.objects.filter(pk=profile.pk).update(vehicle_cost=28000)
        self.assertTrue(self.profile(order).profit_is_ready)
        # 對照：一般新車照舊帶成本。
        regular = self.make_order(REGULAR, registration_date=TODAY)
        self.assertEqual(apply_order_settlement_cost(regular, "測試人員").vehicle_cost, 56000)

    def test_no_commission(self):
        order = self.make_order(USED, source=self.staff)
        self.assertEqual(store_staff_commission(order), 0)
        self.assertEqual(self.profile(order).dealer_commission_expense, 0)
        regular = self.make_order(REGULAR, source=self.staff)
        self.assertEqual(store_staff_commission(regular), 800)
        # 收支的傭金欄固定 0、不能填。
        form = OrderOperationsForm(instance=self.profile(order))
        self.assertTrue(form.fields["dealer_commission_expense"].disabled)
        self.assertEqual(form.fields["dealer_commission_expense"].help_text, USED_LEDGER_HELP)
        self.assertFalse(OrderOperationsForm(instance=self.profile(regular)).fields["dealer_commission_expense"].disabled)

    def test_imported_used_orders_keep_their_finance(self):
        order = self.make_order(USED, source=self.staff, source_type="store")
        imported = mark_imported(order, "t443-legacy-used")
        self.assertFalse(imported.applies_used_vehicle_rules)
        self.assertFalse(imported.counts_as_unit)                 # Q4：舊中古車單也不算台數


class FlowTests(Base):
    def delivery_payload(self):
        return {"delivery_method": "store_pickup", "delivery_destination": "", "delivered_at": "2026-11-20T15:30",
                "recipient_name": "王小明", "recipient_phone": "0912345678", "carrier_name": "",
                "handover_location": "本店", "vehicle_condition_note": DeliveryCompletionForm.VEHICLE_CONDITION_NORMAL,
                "condition_checked": "on", "documents_checked": "on", "keys_checked": "on",
                "accessories_checked": "on", "payment_checked": "on", "damage_note": "", "note": ""}

    def test_create_collect_transfer_deliver_without_inventory(self):
        self.client.force_login(self.admin)
        # 開單時收齊全額訂金（現金）；牌險費預設 0，應收就是車價。
        order = self.create_used(used_plate_number="ABC-1234", deposit_amount="35000", deposit_date="2026-11-20",
                                 deposit_method="cash")
        inventory_before = VehicleInventory.objects.count()
        steps = build_order_steps(order)["steps"]
        self.assertEqual((steps["allocation"]["state"], steps["registration"]["title"]), ("todo", "過戶"))
        self.assertEqual(build_next_actions(order).primary.title, "確認中古車車輛資料")
        self.assertIn("確認車輛資料", order.missing_registration_requirements())
        page = self.client.get(reverse("order_detail", args=[order.pk])).content.decode()
        self.assertIn("中古車不需占用新車庫存", page)
        self.assertNotIn("前往快速進車", page)

        # 配車步驟：確認車輛資料（不綁庫存車）。
        response = self.client.post(reverse("used_vehicle_confirm", args=[order.pk]), {"used_vehicle_identifier": "fa6e-9"})
        self.assertEqual(response.status_code, 302)
        order = SalesOrder.objects.get(pk=order.pk)
        self.assertEqual((order.status, order.allocated_vehicle_id, order.used_vehicle_identifier),
                         (SalesOrder.Status.ALLOCATED, None, "FA6E-9"))
        self.assertTrue(order.has_vehicle_assignment)
        with self.assertRaisesMessage(ValidationError, "已確認車輛資料"):
            confirm_used_vehicle(order.pk, identifier="", actor_name="測試")
        self.assertEqual(build_order_steps(order)["steps"]["allocation"]["state"], "done")

        # 收款：確認訂金入帳。
        self.assertEqual(order.customer_receivable_total, 35000)
        deposit = order.payment_records.get(system_key="deposit")
        deposit.received_on, deposit.payment_method, deposit.confirmed = TODAY, "現金", True
        deposit.save()

        # 過戶：車牌已預帶，只缺過戶日期。
        order = SalesOrder.objects.get(pk=order.pk)
        self.assertEqual(order.missing_registration_requirements(), ["過戶日期"])
        self.assertEqual(build_next_actions(order).primary.title, "補齊過戶資料（尚缺 1 項）")
        with self.assertRaisesMessage(ValidationError, "須先完成過戶確認"):
            order.complete_delivery(timezone.now(), "測試人員")
        response = self.client.post(reverse("registration_save", args=[order.pk]), {
            "registration_date": TODAY.isoformat(), "final_plate_number": "abc-1234",
            "invoice_date": "", "balance_invoice_number": ""}, follow=True)
        self.assertContains(response, "過戶資料已保存")
        order = SalesOrder.objects.get(pk=order.pk)
        self.assertEqual((order.registration_date, order.final_plate_number), (TODAY, "ABC-1234"))
        self.assertEqual(build_next_actions(order).primary.title, "確認過戶完成")
        page = self.client.get(reverse("order_detail", args=[order.pk]), {"tab": "registration"}).content.decode()
        self.assertIn("過戶資料與文件", page)
        self.client.post(reverse("registration_complete", args=[order.pk]))
        order = SalesOrder.objects.get(pk=order.pk)
        self.assertTrue(order.is_registration_complete)
        self.assertEqual(order.status, SalesOrder.Status.DELIVERY_PENDING)

        # 交車：沒有庫存車也能完成，庫存不變。
        self.assertEqual(order.delivery_blockers(), [])
        form = DeliveryCompletionForm(order, self.delivery_payload())
        self.assertTrue(form.is_valid(), form.errors)
        delivered, _record = form.save("測試人員")
        delivered.refresh_from_db()
        self.assertEqual(delivered.status, SalesOrder.Status.COMPLETED)
        self.assertEqual(VehicleInventory.objects.count(), inventory_before)
        self.assertEqual(self.profile(delivered).vehicle_cost, 0)   # 收購價仍待人工填

    def test_cancelling_resets_the_confirmation(self):
        order = self.create_used()
        confirm_used_vehicle(order.pk, identifier="", actor_name="測試")
        order = SalesOrder.objects.get(pk=order.pk)
        order.request_cancellation("測試人員", "客人不買了")
        order = SalesOrder.objects.get(pk=order.pk)
        self.assertEqual(order.status, SalesOrder.Status.CANCELLED)
        self.assertIsNone(order.allocated_at)
        self.assertFalse(order.has_vehicle_assignment)

    def test_regular_orders_still_need_inventory(self):
        order = self.make_order(REGULAR)
        self.assertFalse(order.skips_inventory_allocation)
        self.assertEqual(order.missing_registration_requirements()[:2], ["完成配車", "領牌日期"])
        self.assertIn("尚未配車，不能完成交付。", order.delivery_blockers())
        self.assertEqual(build_order_steps(order)["steps"]["registration"]["title"], "領牌")
        with self.assertRaisesMessage(ValidationError, "只有中古車交易"):
            confirm_used_vehicle(order.pk, identifier="", actor_name="測試")
        for kind in (PROXY, PRIZE):
            self.assertEqual(self.make_order(kind).missing_registration_requirements()[0], "完成配車")

    def test_identifier_is_searchable_exported_and_printed(self):
        order = self.create_used(used_vehicle_identifier="FA6E-777", used_plate_number="XYZ-9")
        rebuild_order_search_index(order.pk)
        text = SalesOrderSearchIndex.objects.get(order=order).search_text
        self.assertIn("fa6e777", text)      # 搜尋索引去掉符號、轉小寫
        self.assertIn("xyz9", text)
        column = next(column for column in export_columns.COLUMNS if column.key == "vehicle_identifier")
        self.assertEqual(column.getter(order), "FA6E-777")
        from sales.services.form_print import form_values
        self.assertEqual(form_values(order)["identifier"], "FA6E-777")


class MetricsTests(Base):
    def seed(self):
        self.r1 = self.registered(day=TODAY - timedelta(days=3))
        self.r2 = self.registered(day=TODAY - timedelta(days=5))
        self.u1 = self.registered(USED, day=TODAY - timedelta(days=2), vehicle_price=Decimal("35000"), cost=28000)
        self.u2 = self.registered(USED, day=TODAY - timedelta(days=4), vehicle_price=Decimal("20000"))  # 成本未填
        self.make_order(USED, status="allocation_pending", established_on=TODAY - timedelta(days=1))
        self.make_order(REGULAR, status="allocation_pending", established_on=TODAY - timedelta(days=1))
        cache.clear()

    def test_units_exclude_used_and_amounts_include_it(self):
        self.seed()
        data = operations_cockpit.build("month", TODAY)
        pulse = data["pulse"]
        regular_profit = sum(self.profile(order).net_profit for order in (self.r1, self.r2))
        used_profit = self.profile(self.u1).net_profit
        self.assertEqual(pulse["count"]["value"], 2)                           # 台數不含中古車
        self.assertEqual(pulse["sales"]["value"], 140000 + 35000 + 20000)      # 成交額含中古車
        self.assertEqual(pulse["profit"]["value"], regular_profit + used_profit)  # 淨利含已可計入的中古車
        # 既有比率只算新車：可計入筆數不會超過台數，平均每台是新車的平均。
        self.assertEqual((pulse["profit"]["ready"], pulse["profit"]["count"]), (2, 2))
        self.assertEqual(pulse["profit"]["average"], regular_profit / 2)
        self.assertEqual(pulse["new_orders"]["value"], 3)                      # r1、r2、待配車的一般單
        self.assertEqual(pulse["count"]["used_aside"]["items"][0]["text"], "中古車 2 台")
        self.assertIn("中古車 $55,000", pulse["sales"]["used_aside"]["items"][0]["text"])
        self.assertIn("新車 $140,000", pulse["sales"]["used_aside"]["lead"])
        self.assertEqual(pulse["new_orders"]["used_aside"]["items"][0]["text"], "中古車 3 張")  # 本月成立的 3 張中古車單
        # 結構、車型貢獻、油電已領牌都不含；流程照實際作業，副標寫含中古車。
        self.assertEqual(data["mix"]["source"]["rows"][0]["total"], 2)
        self.assertEqual(sum(row["current"] for row in data["movers"]), 2)
        self.assertEqual(data["energy"]["registered"], 2)
        allocation = next(stage for stage in data["flow"]["stages"] if stage["key"] == "allocation_pending")
        self.assertEqual(allocation["count"], 2)
        self.assertEqual([kind["text"] for kind in allocation["aside"]], ["中古車 1 張"])
        metrics = build_dashboard_metrics(TODAY)
        self.assertEqual(metrics["performance"]["count"], 2)
        self.assertEqual(metrics["performance"]["average_price"], 70000)      # 平均車價只算新車
        self.assertEqual({order.pk for order in metrics["used_orders"]}, {self.u1.pk, self.u2.pk})

    def test_model_velocity_leaves_out_used(self):
        # 中古車專用車型沒有庫存：算進賣速的話會被當成缺貨風險車型。
        model, color = resolve_used_vehicle("中古測試車", "黑")
        for offset in range(operations_cockpit.SHORTAGE_MIN_SOLD):
            self.registered(USED, day=TODAY - timedelta(days=offset + 1), vehicle_model=model, color=color)
        rows, excluded = operations_cockpit._model_velocity(TODAY, live=[])
        self.assertNotIn(model.pk, {row["model_id"] for row in rows})
        self.assertEqual(excluded, 0)    # 副標只數代交車、中獎車

    def test_used_drilldown_matches_the_card(self):
        self.seed()
        self.client.force_login(self.admin)
        url = operations_cockpit.build("month", TODAY)["pulse"]["count"]["used_aside"]["items"][0]["url"]
        with patch("django.utils.timezone.now", return_value=TODAY_NOON):
            response = self.client.get(url)
        self.assertEqual(response.context["page_obj"].paginator.count, 2)
        with patch("django.utils.timezone.now", return_value=TODAY_NOON):
            page = self.client.get(reverse("operations_report"), {"period": "month", "refresh": "1"}).content.decode()
        self.assertIn("（不計台數）", page)

    def test_regular_numbers_unchanged_by_used_orders(self):
        self.r1 = self.registered(day=TODAY - timedelta(days=3))
        self.r2 = self.registered(day=TODAY - timedelta(days=5))
        keys = ("count",)
        before = operations_cockpit.build("month", TODAY)["pulse"]
        self.registered(USED, day=TODAY - timedelta(days=2), vehicle_price=Decimal("35000"), cost=28000)
        cache.clear()
        after = operations_cockpit.build("month", TODAY)["pulse"]
        for key in keys:
            self.assertEqual(before[key]["value"], after[key]["value"])
        self.assertEqual((before["profit"]["ready"], before["profit"]["average"]),
                         (after["profit"]["ready"], after["profit"]["average"]))
        self.assertIsNone(before["count"]["used_aside"])

    def test_imported_used_orders_leave_the_unit_count(self):
        imported = mark_imported(self.registered(USED, day=TODAY - timedelta(days=2), cost=10000), "t443-legacy-metric")
        self.registered(day=TODAY - timedelta(days=3))
        pulse = operations_cockpit.build("month", TODAY)["pulse"]
        self.assertEqual(pulse["count"]["value"], 1)
        self.assertEqual(pulse["count"]["used_aside"]["items"][0]["text"], "中古車 1 台")
        self.assertTrue(imported.is_used_transaction)


class ReportTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.config = {**initial_config(), "audience": "team", "include_records": True}
        ReportDefinition.objects.create(draft=cls.config, published=cls.config, version=1)

    def setUp(self):
        super().setUp()
        self.regular = [self.make_order(REGULAR, registration_date=date(2026, 10, 3), registration_completed_at=timezone.now(),
                                        status="completed") for _ in range(2)]
        self.used = self.make_order(USED, vehicle_price=Decimal("30000"), registration_date=date(2026, 10, 3),
                                    registration_completed_at=timezone.now(), status="completed")

    def card(self, **kwargs):
        return {**self.config["cards"][0], **kwargs}

    def test_sales_source_has_used_class(self):
        result = dict(sales_source_query(SalesOrder.objects.all()).annotate(cls=sales_source_expression())
                      .values_list("pk", "cls"))
        self.assertEqual(result[self.used.pk], "中古車")
        self.assertEqual(result[self.regular[0].pk], "馭盛")
        self.assertEqual(fixed_color("中古車"), "var(--chart-used)")

    def test_average_price_only_counts_new_cars_but_totals_include_used(self):
        card = self.card(chart="bar", dimension="legacy_sales_source", metric="average_price")
        self.assertEqual(card_result(self.config, card, {})["total"], "70,000")
        count_card = self.card(chart="bar", dimension="legacy_sales_source", metric="count")
        self.assertEqual(card_result(self.config, count_card, {})["count"], 3)
        total_card = self.card(chart="bar", dimension="legacy_sales_source", metric="sale_total")
        self.assertEqual(card_result(self.config, total_card, {})["total"], "170,000")

    def test_transaction_type_filter_and_dimension(self):
        form = FilterForm(QueryDict("transaction_type=used"), config=self.config)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(list(base_query(self.config, form.cleaned_data).values_list("pk", flat=True)), [self.used.pk])
        form = FilterForm(QueryDict("transaction_type=regular_new"), config=self.config)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(base_query(self.config, form.cleaned_data).count(), 2)
        result = card_result(self.config, self.card(chart="bar", dimension="transaction_type", metric="count"), {})
        self.assertEqual({row["label"]: row["count"] for row in result["rows"]}, {"一般新車": 2, "中古車交易": 1})
        self.assertEqual(dimension_labels("transaction_type", [USED])[USED], "中古車交易")


class TransferStepWordingTests(Base):
    """過戶步驟的文件標題與「確認過戶完成」確認卡：中古車照實際行為寫，新車維持原樣（PM 12-07 補修）。"""

    def used_ready(self):
        order = self.create_used(used_plate_number="ABC-1234")
        confirm_used_vehicle(order.pk, identifier="", actor_name="測試")
        SalesOrder.objects.filter(pk=order.pk).update(registration_date=TODAY)
        return SalesOrder.objects.get(pk=order.pk)

    def regular_ready(self):
        order = self.make_order(REGULAR)
        store = Store.objects.create(name="示範店", code="T443W")
        vehicle = VehicleInventory.objects.create(vehicle_model=self.model, color=self.color, engine_number="ENG-T443W",
                                                  ownership_store=store, location_store=store)
        order.allocate(vehicle)
        SalesOrder.objects.filter(pk=order.pk).update(registration_date=TODAY, final_plate_number="NEW-0001")
        return SalesOrder.objects.get(pk=order.pk)

    def page(self, order):
        self.client.force_login(self.admin)
        return self.client.get(reverse("order_detail", args=[order.pk]), {"tab": "registration"}).content.decode()

    def test_used_documents_title_and_confirm_card(self):
        page = self.page(self.used_ready())
        self.assertIn("<h3>過戶文件</h3>", page)
        self.assertNotIn("<h3>領牌文件</h3>", page)
        self.assertIn('data-lock-confirm-label="確認過戶完成"', page)
        self.assertIn("不鎖定、之後仍可改；中古車沒有傭金", page)
        self.assertNotIn("鎖定成本", page)

    def test_used_confirm_rows_do_not_ask_for_cost_rule(self):
        from sales.templatetags.lock_confirm_tags import registration_lock_rows
        rows = {row["label"]: row for row in registration_lock_rows(self.used_ready())}
        self.assertIn("實際過戶日期", rows)
        self.assertEqual(rows["車輛成本（收購價）"]["value"], "未填，淨利待補（不鎖定，之後再填）")
        self.assertEqual(rows["傭金"]["value"], "中古車沒有傭金")
        self.assertIn("過戶文件", rows)
        self.assertNotIn("車輛結算成本", rows)
        self.assertFalse(any(row["missing"] for row in rows.values()))   # 沒填收購價也不擋確認

    def test_regular_order_wording_unchanged(self):
        from sales.templatetags.lock_confirm_tags import registration_lock_rows
        order = self.regular_ready()
        page = self.page(order)
        self.assertIn("<h3>領牌文件</h3>", page)
        self.assertIn('data-lock-confirm-label="確認完成並鎖定"', page)
        self.assertIn("並依這一天鎖定成本、原廠獎勵、車行獎勵與傭金", page)
        self.assertIn("並鎖定成本、獎勵與傭金。", page)
        labels = [row["label"] for row in registration_lock_rows(order)]
        self.assertEqual(labels[0], "實際領牌日期")
        self.assertIn("車輛結算成本", labels)
        self.assertEqual(labels[-1], "領牌文件")
        self.assertNotIn("傭金", labels)

    def test_used_confirm_card_eyebrow_says_reported(self):
        # T-463 A 案：中古車確認後成本不鎖，確認卡小字改成「確認後列入報表」。
        self.assertIn('data-lock-eyebrow="確認後列入報表"', self.page(self.used_ready()))

    def test_regular_confirm_card_keeps_default_eyebrow(self):
        # 新車不給 data-lock-eyebrow，確認卡沿用預設小字「確認後會鎖定」。
        self.assertNotIn("data-lock-eyebrow", self.page(self.regular_ready()))

    def test_order_form_loads_payment_method_filter(self):
        # 中古車的付款選單不列刷卡在前端（tests/frontend/order-payment-methods-t443.test.cjs）；送出時後端照樣擋。
        self.client.force_login(self.admin)
        page = self.client.get(reverse("order_create")).content.decode()
        self.assertIn("js/order-payment-methods.js", page)
        form = SalesOrderForm(data=self.used_data(payment_splits=json.dumps([{"method": "card", "amount": 35000}])))
        self.assertFalse(form.is_valid())
        regular = SalesOrderForm(data=self.post_data(payment_splits=json.dumps([{"method": "card", "amount": 70000}])))
        self.assertTrue(regular.is_valid(), regular.errors)   # 新車照舊可以刷卡


PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


class TransferDocumentsAndSubsidyTests(TransferStepWordingTests):
    """使用者 12-07 追加：中古車過戶只有行照；沒有補助、汰舊與舊車主文件和欄位（畫面不顯示、後端不收）。新車不變。"""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.program = SubsidyProgram.objects.create(name="示範補助方案", requires_old_vehicle=True)

    def upload(self, order, document_type):
        self.client.force_login(self.admin)
        return self.client.post(reverse("registration_document_upload", args=[order.pk]), {
            "document_type": document_type,
            "file": SimpleUploadedFile("行照.pdf", PDF, content_type="application/pdf")})

    def test_used_transfer_documents_only_have_the_license(self):
        order = self.used_ready()
        page = self.page(order)
        self.assertIn("<strong>行照照片</strong>", page)
        for label in ("新車領牌登記書", "選號單", "強制險單", "其他保險單", "其他領牌相關資料", "新行照照片"):
            self.assertNotIn(label, page, label)
        self.assertEqual(order.registration_document_types(), (RegistrationDocument.DocumentType.NEW_LICENSE,))
        # 確認車輛資料後就能上傳行照；其他類型後端擋。
        self.assertEqual(self.upload(order, "new_license").status_code, 302)
        self.assertTrue(order.registration_documents.filter(document_type="new_license").exists())
        for document_type in ("registration_application", "other", "other_insurance"):
            response = self.client.post(reverse("registration_document_upload", args=[order.pk]), {
                "document_type": document_type, "file": SimpleUploadedFile("x.pdf", PDF, content_type="application/pdf")},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            self.assertEqual(response.status_code, 400, document_type)
            self.assertEqual(response.json()["message"], "中古車過戶只需要行照，不收其他文件。")
        self.assertEqual(order.registration_documents.count(), 1)   # 其他類型都沒存進去
        # 附件分頁同一組文件格：中古車只有行照一格、已開放。
        from sales.services.order_attachments import document_slots
        request = self.client.get(reverse("order_detail", args=[order.pk])).wsgi_request
        rows = [{"type": "new_license", "label": "行照照片", "required": False, "document": None}]
        slots = [slot for slot in document_slots(order, request, rows) if slot.key.startswith("registration:")]
        self.assertEqual([(slot.label, slot.open) for slot in slots], [("行照照片", True)])

    def test_regular_order_documents_unchanged(self):
        order = self.regular_ready()
        page = self.page(order)
        for label in ("新行照照片", "新車領牌登記書", "發票", "選號單", "強制險單", "其他保險單", "其他領牌相關資料"):
            self.assertIn(label, page, label)
        self.assertEqual(order.registration_document_types(), RegistrationDocument.active_fixed_document_types())
        self.assertEqual(self.upload(order, "registration_application").status_code, 302)

    def test_used_order_has_no_subsidy_step_or_old_owner_section(self):
        order = self.used_ready()
        page = self.page(order)
        for text in ('id="panel-subsidy"', "汰舊／補助作業", "舊車主姓名", "新舊車主不同人", "補助申請項目"):
            self.assertNotIn(text, page, text)
        # 訂單頁「訂車與配件」的汰舊與補助段落一開始就收起；後面段落編號由 order-form.js 往前補。
        self.assertRegex(page, r'id="tradein"[^>]*data-conditional="subsidy" hidden')
        self.assertIn("data-after-subsidy", page)
        steps = build_order_steps(order)
        self.assertNotIn("subsidy", [step["key"] for step in steps["extra_step_list"]])
        self.assertNotEqual(build_order_steps(order, requested="subsidy")["open_step"], "subsidy")
        from sales.services.order_overview import build_order_overview
        overview = build_order_overview(order)
        self.assertNotIn("trade_in", [section["key"] for section in overview["sections"]])
        self.assertNotIn("subsidies", [table["key"] for table in overview["tables"]])
        # 對照：新車照舊有補助分頁、汰舊區與補助項目表。
        regular = self.regular_ready()
        regular_page = self.page(regular)
        self.assertIn('id="panel-subsidy"', regular_page)
        self.assertNotRegex(regular_page, r'id="tradein"[^>]*data-conditional="subsidy" hidden')
        self.assertIn("subsidy", [step["key"] for step in build_order_steps(regular)["extra_step_list"]])
        regular_overview = build_order_overview(regular)
        self.assertIn("trade_in", [section["key"] for section in regular_overview["sections"]])
        self.assertIn("subsidies", [table["key"] for table in regular_overview["tables"]])

    def test_backend_refuses_subsidy_data_for_used_orders(self):
        order = self.used_ready()
        self.assertFalse(order.can_manage_subsidy)
        self.client.force_login(self.admin)
        response = self.client.post(reverse("subsidy_toggle", args=[order.pk]), {"enabled": "1"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("中古車沒有補助", response.json()["error"])
        response = self.client.post(reverse("subsidy_document_upload", args=[order.pk]), {
            "document_type": "old_owner_id_front", "file": SimpleUploadedFile("id.pdf", PDF, content_type="application/pdf")})
        self.assertGreaterEqual(response.status_code, 300)
        self.client.post(reverse("subsidy_data_update", args=[order.pk]), {"old_owner_name": "示範舊車主"})
        order.refresh_from_db()
        self.assertFalse(order.is_trade_in_subsidy)
        self.assertEqual((order.subsidy_items.count(), order.subsidy_documents.count(), order.old_owner_name), (0, 0, ""))
        # 表單：中古車不能選補助方案或填其他補助；新車照舊可以。
        form = SalesOrderForm(data=self.used_data(subsidy_programs=[str(self.program.pk)]))
        self.assertFalse(form.is_valid())
        self.assertIn(SalesOrderForm.USED_SUBSIDY_ERROR, form.errors["subsidy_programs"])
        form = SalesOrderForm(data=self.used_data(subsidy_other="縣市加碼補助"))
        self.assertFalse(form.is_valid())
        regular = SalesOrderForm(data=self.post_data(subsidy_programs=[str(self.program.pk)]))
        self.assertTrue(regular.is_valid(), regular.errors)
        # 模型：中古車不能開汰舊補助；有補助項目的單不能改成中古車。
        order.is_trade_in_subsidy = True
        with self.assertRaisesMessage(ValidationError, "中古車沒有汰舊與補助"):
            order.full_clean()
        with_items = self.make_order(REGULAR)
        with_items.subsidy_items.create(item_name="示範補助", expected_amount=1000)
        with_items.transaction_type = USED
        with self.assertRaisesMessage(ValidationError, "已有補助項目的訂單不能改成中古車交易"):
            with_items.full_clean()

    def test_wizard_skips_trade_in_step_for_used_drafts(self):
        from types import SimpleNamespace
        from sales.services import order_wizard as wizard
        used = SimpleNamespace(data={"transaction_type": ["used"], wizard.DONE_KEY: ["vehicle"]})
        regular = SimpleNamespace(data={"transaction_type": "regular_new", wizard.DONE_KEY: ["vehicle"]})
        self.assertEqual(wizard.step_neighbors("owner", used), ("vehicle", "delivery"))
        self.assertEqual(wizard.step_neighbors("delivery", used), ("owner", "accessories"))
        self.assertEqual(wizard.step_neighbors("owner", regular), ("vehicle", "tradein"))
        self.assertNotIn("tradein", [row["key"] for row in wizard.step_list(used, "owner")])
        self.assertEqual([row["number"] for row in wizard.step_list(used, "owner")], list(range(1, 7)))
        self.assertIn("tradein", [row["key"] for row in wizard.step_list(regular, "owner")])
        self.assertEqual(wizard.allowed_step(used, "tradein"), "owner")
        wizard.mark_done(used, "owner")
        self.assertNotIn("tradein", used.data[wizard.DONE_KEY])   # 跳過的步驟不寫進草稿


class UnitCountDirectTests(Base):
    """QA 12-07：台數獎金、滯銷判斷、本店人員每月業績直接測中古車排除。"""

    def test_volume_bonus_orders_leave_out_used(self):
        from sales.models import DealerVolumeBonusRule
        from sales.services.dealer_commission import eligible_volume_bonus_orders
        dealer_order = self.make_order(REGULAR, source_type="dealer", source=self.dealer, registration_date=TODAY,
                                       registration_completed_at=timezone.now(), status="completed")
        imported = mark_imported(self.make_order(REGULAR, source_type="dealer", source=self.dealer, registration_date=TODAY,
                                                 registration_completed_at=timezone.now(), status="completed"),
                                 "t443-bonus-used")
        rule = DealerVolumeBonusRule.objects.create(dealer=self.dealer, starts_on=TODAY.replace(day=1),
                                                    ends_on=TODAY.replace(day=28))
        self.assertEqual(set(eligible_volume_bonus_orders(rule).values_list("pk", flat=True)), {dealer_order.pk, imported.pk})
        SalesOrder.objects.filter(pk=imported.pk).update(transaction_type=USED)   # 匯入的舊中古車單（Q4）
        self.assertEqual(list(eligible_volume_bonus_orders(rule).values_list("pk", flat=True)), [dealer_order.pk])

    def test_slow_model_is_not_rescued_by_used_sales(self):
        store = Store.objects.create(name="示範店", code="T443S")
        vehicle = VehicleInventory.objects.create(vehicle_model=self.model, color=self.color, engine_number="ENG-T443S",
                                                  ownership_store=store, location_store=store,
                                                  received_on=TODAY - timedelta(days=120))
        self.registered(USED, day=TODAY - timedelta(days=10))
        rows, _excluded = operations_cockpit._model_velocity(TODAY, live=[vehicle])
        row = next(row for row in rows if row["model_id"] == self.model.pk)
        self.assertTrue(row["slow"])            # 只賣出中古車：這個車型仍算滯銷
        self.assertEqual(row["sold"], 0)
        self.registered(REGULAR, day=TODAY - timedelta(days=5))
        rows, _excluded = operations_cockpit._model_velocity(TODAY, live=[vehicle])
        row = next(row for row in rows if row["model_id"] == self.model.pk)
        self.assertFalse(row["slow"])           # 對照：賣出新車就不算滯銷

    def test_staff_monthly_leaves_out_used(self):
        from sales.services.staff_performance import monthly
        self.registered(REGULAR, source=self.staff)
        self.registered(USED, source=self.staff, vehicle_price=Decimal("30000"))
        report = monthly(TODAY.replace(day=1), link_orders=False)
        self.assertEqual([(row["name"], row["count"]) for row in report["rows"]], [("示範人員", 1)])
        self.assertEqual(report["total"]["count"], 1)
        self.assertEqual(report["unassigned"], 0)
