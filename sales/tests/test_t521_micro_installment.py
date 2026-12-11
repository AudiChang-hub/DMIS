"""T-521（使用者 2026-12-10 選方案 A）：微電車分期金額可大於車價。

合成資料：微電車售價 49,800、牌險 2,300；自訂分期「和潤」24 期 × 2,183（客人向分期公司共還 52,392），
分期金額填分期公司實撥本店的 50,000；訂金 1,100（現金，建單即入帳）。
正確結果：車價 49,800、總價 52,100、分期 −50,000、分期外應收 2,100、尾款 1,000；預計撥款 50,000；
車價收入 49,800（對帳入帳 50,000 後仍是 49,800）；2,392 不入本店帳。
一般車（油車）同樣輸入照舊：車價＝明細合計 50,000、分期列「車價分期（由分期公司付）」。
"""
from datetime import date
from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse

from sales.forms import MICRO_CUSTOM_MONTHLY_ERROR, OrderEditForm
from sales.models import OrderOperationsProfile, PaymentRecord, SalesOrder, SalesSource, VehicleModel, VehiclePriceVersion
from sales.services.contract_ledger import contract_ledger
from sales.services.customer_receivable import installment_customer_part, installment_payable
from sales.services.order_contract_pdf import contract_payment_amounts
from sales.services.payment_summary import SPLIT_LABEL, balance_breakdown, payment_summary
from sales.tests import test_money_clarity_t399 as t399
from sales.tests import test_payment_splits as split_tests
from sales.tests import test_vehicle_revenue_t62 as t62

splits = split_tests.splits
CAP_ERROR = "分期金額 $52,392 超過這張單的總價 $52,100。分期金額請填分期公司撥給本店的金額，不是客人向分期公司共還的金額（含利息）。"


def micro(model, price=49800):
    VehicleModel.objects.filter(pk=model.pk).update(energy_type=VehicleModel.EnergyType.MICRO_ELECTRIC)
    VehiclePriceVersion.objects.filter(vehicle_model=model).update(cash_price=price)
    model.refresh_from_db()


def custom_installment(*rows, **changes):
    data = dict(payment_splits=splits(*(rows or [("installment", 50000)])), vehicle_price="49800",
                installment_custom="on", installment_company="和潤", installment_periods="24",
                installment_monthly="2183", installment_opening_fee="0", plate_insurance_fee="2300",
                deposit_amount="1100", deposit_date="2026-12-10", deposit_method="cash",
                **{"other_fees-TOTAL_FORMS": "0"})
    data.update(changes)
    return data


class MicroInstallmentFixtures(TestCase):
    image = split_tests.PaymentSplitTests.image
    complete_data = split_tests.PaymentSplitTests.complete_data
    submit = split_tests.PaymentSplitTests.submit
    create = split_tests.PaymentSplitTests.create
    errors = split_tests.PaymentSplitTests.errors
    plan = t62.VehicleRevenueTests.plan

    def setUp(self):
        split_tests.PaymentSplitTests.setUp(self)
        micro(self.model)

    def order(self, *rows, **changes):
        return self.create(**custom_installment(*rows, **changes))


class MicroInstallmentAmountsTests(MicroInstallmentFixtures):
    def test_installment_above_price_keeps_price_and_balances(self):
        order = self.order()
        self.assertEqual((order.payment_type, order.vehicle_price), ("installment", Decimal("49800")))
        self.assertEqual(order.payment_splits, [{"method": "installment", "amount": 50000}])
        self.assertEqual(order.customer_vehicle_split_amount, Decimal("-200"))
        self.assertEqual(order.installment_beyond_vehicle_price, Decimal("200"))
        self.assertEqual(installment_customer_part(order), Decimal("2100"))
        self.assertEqual(installment_payable(order), Decimal("2100"))
        amounts = contract_payment_amounts(order)
        self.assertEqual({key: amounts[key] for key in ("total", "financed", "receivable", "deposit", "balance")},
                         {"total": 52100, "financed": 50000, "receivable": 2100, "deposit": 1100, "balance": 1000})

    def test_contract_ledger_says_only_installment_amount(self):
        order = self.order()
        rows = [(row.label, row.kind, row.amount, row.hint) for row in contract_ledger(order)]
        self.assertEqual(rows[0][:3], ("車價", "charge", Decimal("49800")))
        self.assertIn(("牌險費", "charge", Decimal("2300"), ""), rows)
        self.assertIn(("總價", "total", Decimal("52100"), ""), rows)
        self.assertIn(("分期", "minus", Decimal("-50000"), ""), rows)
        self.assertIn(("分期外應收", "total", Decimal("2100"), "餘款"), rows)  # 2026-12-11：不寫付款方式
        self.assertEqual(rows[-1][:3], ("尾款", "due", Decimal("1000")))
        self.assertNotIn("應收調整", [row[0] for row in rows])
        self.assertFalse([row for row in rows if "分期公司" in row[0] or "分期公司" in row[3]])

    def test_delivery_breakdown_is_exact(self):
        order = self.order()
        summary = payment_summary(order)
        b = balance_breakdown(order, summary)
        self.assertTrue(b["exact"], b)
        self.assertEqual(b["due"], Decimal("1000"))
        self.assertEqual({row["label"]: row["amount"] for row in b["deductions"]}["分期"], Decimal("50000"))
        self.assertEqual(b["disbursement"]["formula"], "分期 $50,000 × 撥款比例 100%")

    def test_disbursement_and_revenue(self):
        order = self.order()
        self.assertEqual(order.installment_plan_snapshot["expected_disbursement_amount"], 50000)
        self.assertEqual(order.installment_plan_snapshot["expected_disbursement_method_label"], "微電車分期：撥款＝分期金額")
        record = order.payment_records.get(system_key="installment_disbursement")
        self.assertEqual(record.expected_amount, Decimal("50000"))
        profile = OrderOperationsProfile.objects.get(order=order)
        self.assertEqual(profile.actual_disbursement, Decimal("49800"))
        # 對帳入帳 50,000：實際車價收入＝50,000－200＝49,800；退車時的分期已撥款＝50,000。
        from sales.services.operations_sync import sync_payment_financials
        from sales.services.order_return import lender_disbursed
        PaymentRecord.objects.filter(pk=record.pk).update(
            received_amount=Decimal("50000"), confirmed=True, received_on=date(2026, 12, 20))
        sync_payment_financials(order.pk, adopt_payment_id=record.pk)
        profile.refresh_from_db()
        self.assertEqual(profile.actual_disbursement, Decimal("49800"))
        ledger = {"lender": {"net": Decimal("0")}}
        self.assertEqual(lender_disbursed(SalesOrder.objects.get(pk=order.pk), ledger, profile), Decimal("50000"))

    def test_contract_document_payment_and_installment_info(self):
        from sales.services.order_document import info_fields, payment_fields
        order = self.order()
        fields = {field.label: field.lines for field in info_fields(order)}
        self.assertEqual(fields["付款方式"], ["分期 $50,000", "餘款 $2,100"])  # 2026-12-11：不寫付款方式
        self.assertEqual(fields["分期資訊"], ["和潤／24 期／每期 $2,183／客人向分期公司共還 $52,392"])
        legacy = {field.label: field.lines for field in payment_fields(order)}
        self.assertEqual(legacy["分期金額"], ["$50,000"])
        self.assertNotIn("車價分期金額", legacy)

    def test_order_pages_never_say_paid_by_lender(self):
        order = self.order()
        self.client.force_login(self.root)
        for name in ("order_detail", "order_overview", "order_submitted"):
            page = self.client.get(reverse(name, args=[order.pk])).content.decode()
            for phrase in ("由分期公司付", "分期公司付）", "由分期公司支付"):
                self.assertNotIn(phrase, page, (name, phrase))

    def test_installment_above_total_is_blocked(self):
        errors = self.errors(**custom_installment(("installment", 52392)))
        self.assertEqual(errors["payment_splits"], [CAP_ERROR])

    def test_installment_up_to_total_is_allowed(self):
        order = self.order(("installment", 52100))
        self.assertEqual((order.vehicle_price, installment_customer_part(order)), (Decimal("49800"), Decimal("0")))

    def test_order_page_edit_blocks_above_total_and_keeps_price(self):
        from sales.order_exchange.reimport import _payload
        order = self.order()
        data = _payload(OrderEditForm(instance=order))
        form = OrderEditForm(data=data, instance=SalesOrder.objects.get(pk=order.pk))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["vehicle_price"], Decimal("49800"))
        self.assertEqual(form.cleaned_data["payment_splits"], [{"method": "installment", "amount": 50000}])
        data["payment_splits"] = splits(("installment", 52392))
        form = OrderEditForm(data=data, instance=SalesOrder.objects.get(pk=order.pk))
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["payment_splits"], [CAP_ERROR])

    def test_mixed_rows_still_sum_to_price(self):
        # 分期＋現金照上一條規則：車價＝各筆合計、現金那筆算客人自付；分期列仍只寫「分期」。
        order = self.order(("installment", 40000), ("cash", 9800))
        self.assertEqual((order.vehicle_price, order.customer_vehicle_split_amount), (Decimal("49800"), Decimal("9800")))
        self.assertEqual(order.installment_beyond_vehicle_price, 0)
        rows = {row.label: row for row in contract_ledger(order)}
        self.assertEqual(rows["分期外應收"].hint, "")
        self.assertIn("分期", rows)
        from sales.services.order_document import info_fields
        lines = {field.label: field.lines for field in info_fields(order)}["付款方式"]
        self.assertEqual(lines, list(order.payment_split_lines))

    def test_clerk_workaround_order_is_unchanged(self):
        # 正式站店員變通的填法（分期 50,000＋現金 2,100、牌險 0）：照舊車價＝合計 52,100，不被改成負數。
        order = self.order(("installment", 50000), ("cash", 2100), vehicle_price="52100", plate_insurance_fee="0")
        self.assertEqual((order.vehicle_price, order.customer_vehicle_split_amount), (Decimal("52100"), Decimal("2100")))
        self.assertEqual(installment_customer_part(order), Decimal("2100"))

    def test_model_plan_option_keeps_its_rate(self):
        self.plan()
        order = self.order(installment_custom="", installment_monthly="3000", installment_company="和潤")
        self.assertFalse(order.installment_custom)
        self.assertEqual(order.installment_plan_snapshot["expected_disbursement_amount"], 48000)

    def test_reimport_cannot_rewrite_price_or_payment(self):
        from sales.order_exchange.reimport import IGNORED_MICRO_INSTALLMENT, _money_lock
        order = self.order()
        self.assertEqual(_money_lock(order, "vehicle_price", {}), IGNORED_MICRO_INSTALLMENT)
        self.assertEqual(_money_lock(order, "payment_type", {}), IGNORED_MICRO_INSTALLMENT)
        self.assertEqual(_money_lock(order, "plate_insurance_fee", {}), "")

    def test_dealer_settlement_lists_lender_covered_fee_as_minus(self):
        from sales.services.dealer_settlement import dealer_settlement
        dealer = SalesSource.objects.create(name="微電車行", source_type="dealer")
        order = self.order(source_type="dealer", source=str(dealer.pk))
        settlement = dealer_settlement(order)
        terms = {term["key"]: term for term in settlement["terms"]}
        self.assertEqual((terms["customer_vehicle"]["label"], terms["customer_vehicle"]["sign"],
                          terms["customer_vehicle"]["amount"]), ("分期代付其他費用", -1, Decimal("200")))
        self.assertEqual(sum(term["sign"] * term["amount"] for term in settlement["terms"]), settlement["total"])


class MicroCustomMonthlyRequiredTests(MicroInstallmentFixtures):
    """2026-12-11 使用者決定：微電車自訂分期的每期金額留空必填，不帶「分期金額÷期數」預設；留空或 0 都擋。"""

    def test_blank_or_zero_monthly_is_blocked_with_micro_message(self):
        for value in ("", "0"):
            errors = self.errors(**custom_installment(installment_monthly=value))
            self.assertEqual(errors["installment_monthly"], [MICRO_CUSTOM_MONTHLY_ERROR], value)
        self.assertFalse(SalesOrder.objects.exists())

    def test_filled_monthly_is_saved_as_typed(self):
        order = self.order()
        self.assertEqual(order.installment_monthly, Decimal("2183"))

    def test_order_page_blocks_clearing_monthly(self):
        from sales.order_exchange.reimport import _payload
        order = self.order()
        data = _payload(OrderEditForm(instance=order))
        data["installment_monthly"] = ""
        form = OrderEditForm(data=data, instance=SalesOrder.objects.get(pk=order.pk))
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["installment_monthly"], [MICRO_CUSTOM_MONTHLY_ERROR])

    def test_model_plan_option_still_fills_monthly(self):
        self.plan()
        order = self.order(installment_custom="", installment_monthly="", installment_company="和潤")
        self.assertEqual(order.installment_monthly, Decimal("3000"))

    def test_gas_custom_monthly_keeps_existing_messages(self):
        VehicleModel.objects.filter(pk=self.model.pk).update(energy_type=VehicleModel.EnergyType.GAS)
        errors = self.errors(**custom_installment(("installment", 49800), installment_monthly=""))
        self.assertEqual(errors["installment_monthly"], ["選擇分期付款時，此欄位為必填。"])
        errors = self.errors(**custom_installment(("installment", 49800), installment_monthly="0"))
        self.assertEqual(errors["installment_monthly"], ["自訂分期的期數與每期金額必須大於零。"])


class GasInstallmentUnchangedTests(TestCase):
    """一般車（油車）同樣輸入：照舊車價＝明細合計，分期列與預計撥款都不變。"""
    image = split_tests.PaymentSplitTests.image
    complete_data = split_tests.PaymentSplitTests.complete_data
    submit = split_tests.PaymentSplitTests.submit
    create = split_tests.PaymentSplitTests.create
    setUp = split_tests.PaymentSplitTests.setUp

    def test_same_input_keeps_existing_rules(self):
        order = self.create(**custom_installment())
        self.assertEqual(order.vehicle_price, Decimal("50000"))
        self.assertFalse(order.is_micro_installment)
        self.assertEqual(order.customer_vehicle_split_amount, Decimal("0"))
        self.assertEqual(installment_customer_part(order), Decimal("2300"))
        amounts = contract_payment_amounts(order)
        self.assertEqual((amounts["total"], amounts["balance"]), (Decimal("52300"), Decimal("1200")))
        rows = {row.label: row for row in contract_ledger(order)}
        self.assertIn(SPLIT_LABEL, rows)
        self.assertEqual(rows["分期外應收"].hint, "")
        self.assertNotEqual(order.installment_plan_snapshot.get("expected_disbursement_method_label"), "微電車分期：撥款＝分期金額")
        from sales.services.order_document import info_fields, payment_fields
        fields = {field.label: field.lines for field in info_fields(order)}
        self.assertEqual(fields["付款方式"], list(order.payment_split_lines))
        self.assertEqual(fields["分期資訊"], ["和潤／24 期／每期 $2,183"])
        self.assertIn("車價分期金額", {field.label for field in payment_fields(order)})

    def test_single_installment_row_above_saved_price_still_rewrites_price(self):
        order = self.create(**custom_installment(("installment", 52392)))
        self.assertEqual(order.vehicle_price, Decimal("52392"))


@override_settings(MEDIA_ROOT=t399.MEDIA)
class MicroWizardConfirmTests(TestCase):
    """建單精靈：確認頁價款明細與訂購單同一份；分期超過總價擋在第 1 步。"""
    setUp_wizard = t399.IntakeBalanceA06Tests.setUp_wizard
    image = t399.IntakeBalanceA06Tests.image
    complete_data = t399.IntakeBalanceA06Tests.complete_data
    post = t399.IntakeBalanceA06Tests.post
    draft = t399.IntakeBalanceA06Tests.draft
    walk_to = t399.IntakeBalanceA06Tests.walk_to
    confirm_amounts = t399.IntakeBalanceA06Tests.confirm_amounts
    submitted_rows = t399.IntakeBalanceA06Tests.submitted_rows

    def setUp(self):
        t399.IntakeBalanceA06Tests.setUp(self)
        VehicleModel.objects.filter(pk=self.model.pk).update(energy_type=VehicleModel.EnergyType.MICRO_ELECTRIC)

    def test_confirm_page_lists_installment_without_lender_wording(self):
        changes = custom_installment()
        draft = self.walk_to("confirm", **changes)
        rows, summary = self.confirm_amounts(draft)
        self.assertIn(("minus", "分期", "−$50,000"), rows)
        self.assertIn(("total", "分期外應收餘款", "$2,100"), rows)
        self.assertNotIn("分期公司付", summary)
        self.post("confirm", action="submit", draft=draft, **changes)
        order = SalesOrder.objects.get()
        self.assertEqual(order.vehicle_price, Decimal("49800"))
        submitted, _html = self.submitted_rows(order)
        self.assertEqual(submitted, rows)

    def test_blank_monthly_blocks_vehicle_step(self):
        response = self.post("vehicle", **custom_installment(installment_monthly=""))
        self.assertEqual(response.status_code, 200)
        self.assertIn(MICRO_CUSTOM_MONTHLY_ERROR, response.content.decode())
        self.assertFalse(SalesOrder.objects.exists())

    def test_installment_above_total_returns_to_vehicle_step(self):
        # 每一步都驗整張單：第 1 步按「下一步」就擋下，錯誤顯示在付款方式旁。
        response = self.post("vehicle", **custom_installment(("installment", 52392)))
        self.assertEqual(response.status_code, 200)
        self.assertIn(CAP_ERROR, response.content.decode())
        self.assertFalse(SalesOrder.objects.exists())
