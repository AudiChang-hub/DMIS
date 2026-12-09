"""T-431（T-400 線②，使用者 2026-12-04 決定 A-03、A-04 都選 A）：分期單的金額說法一致、訂金多收要提醒。

A-03：交車頁「應收怎麼算」的分期那一行改讀車價分期（installment_split_amount），名稱「車價分期（由分期公司付）」；
交車頁與訂單總覽「收入與支出」的分期公司撥款列加小字「預計＝車價分期 × 撥款比例」。總覽「分期金額」照舊（T-399）。
A-04：分期單訂金超過分期外應收時，交車頁與訂單總覽「金額與付款」加琥珀色提醒，訂金收妥後也保留；收款口徑不變（U-06 方案 A）。
"""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from sales.models import PaymentRecord, SalesOrder
from sales.services.customer_receivable import installment_customer_part
from sales.services.order_overview import build_order_overview
from sales.services.payment_summary import balance_breakdown, payment_summary
from sales.tests import test_payment_splits as split_tests
from sales.tests import test_vehicle_revenue_t62 as t62

splits = split_tests.splits
SPLIT_LABEL = "車價分期（由分期公司付）"


def delivery_panel(page):
    return page.split('id="panel-delivery"', 1)[1].split('id="panel-subsidy"', 1)[0]


def ledger_html(page):
    return delivery_panel(page).split('class="balance-ledger"', 1)[1].split("</section>", 1)[0]


class InstallmentFixtures(TestCase):
    setUp = split_tests.PaymentSplitTests.setUp
    image = split_tests.PaymentSplitTests.image
    complete_data = split_tests.PaymentSplitTests.complete_data
    submit = split_tests.PaymentSplitTests.submit
    create = split_tests.PaymentSplitTests.create
    plan = t62.VehicleRevenueTests.plan

    def installment(self, *rows, deposit="1000"):
        """系統建立的分期單：車價 79,800、牌險 2,350、撥款比例 96%；建單填的訂金直接算已收妥（T-29）。"""
        self.plan()
        return self.create(payment_splits=splits(*(rows or [("installment", 79800)])), plate_insurance_fee="2350",
                           installment_company="和潤", installment_periods="24", installment_monthly="3000",
                           deposit_amount=deposit, deposit_date="2026-12-01", deposit_method="cash")

    def resync(self, order, **changes):
        from sales.services.operations_sync import sync_order_operations
        if changes:
            SalesOrder.objects.filter(pk=order.pk).update(**changes)
        sync_order_operations(order.pk)
        return SalesOrder.objects.get(pk=order.pk)

    def page(self, order, name="order_detail", query=""):
        self.client.force_login(self.root)
        return self.client.get(reverse(name, args=[order.pk]) + query).content.decode()


class DeliveryLedgerSplitA03Tests(InstallmentFixtures):
    def assert_split_row(self, order, split):
        summary = payment_summary(order)
        b = balance_breakdown(order, summary)
        self.assertTrue(b["exact"], b)
        self.assertEqual(b["due"], summary["delivery_due"])
        rows = {row["label"]: row["amount"] for row in b["deductions"]}
        self.assertEqual(rows.get(SPLIT_LABEL), split, rows)
        self.assertNotIn("分期公司撥款（車價分期）", rows)
        return b

    def test_not_overpaid_reads_split_amount(self):
        order = self.installment(deposit="1000")
        b = self.assert_split_row(order, Decimal("79800"))
        self.assertEqual(b["due"], installment_customer_part(order) - Decimal("1000"))

    def test_overpaid_deposit_still_reads_split_amount_not_back_calculated(self):
        # 分期外應收 2,350、訂金收 5,000：以前倒推出 79,800−2,650＝77,150，現在照讀車價分期 79,800，應收仍是 0。
        order = self.installment(deposit="5000")
        self.assertGreater(order.deposit_amount, installment_customer_part(order))
        b = self.assert_split_row(order, Decimal("79800"))
        self.assertEqual(b["due"], 0)

    def test_mixed_payment_reads_only_installment_part(self):
        order = self.installment(("installment", 30000), ("cash", 49800), deposit="1000")
        self.assert_split_row(order, Decimal("30000"))

    def test_trade_in_and_discount_keep_exact_ledger(self):
        order = self.installment(deposit="1000")
        order = self.resync(order, old_vehicle_valuation=Decimal("500"), approved_discount_amount=Decimal("300"),
                            discount_status="approved")
        b = self.assert_split_row(order, Decimal("79800"))
        self.assertIn("舊車折抵", [row["label"] for row in b["deductions"]])
        self.assertEqual(b["discount"], Decimal("300"))

    def test_delivery_page_shows_renamed_row_and_disbursement_formula(self):
        order = self.installment(deposit="1000")
        ledger = ledger_html(self.page(order))
        self.assertIn(f"<dt>{SPLIT_LABEL}</dt>", ledger)
        self.assertIn("−$79,800", ledger)
        self.assertIn("預計 $76,608＝車價分期 $79,800 × 撥款比例 96%", ledger)

    def test_cash_order_has_no_split_row_or_formula(self):
        order = self.create(deposit_amount="1000", deposit_date="2026-12-01", deposit_method="cash")
        ledger = ledger_html(self.page(order))
        self.assertNotIn(SPLIT_LABEL, ledger)
        self.assertNotIn("撥款比例", ledger)


class OverviewPayoutFormulaA03Tests(InstallmentFixtures):
    def payout_line(self, order):
        table = next(t for t in build_order_overview(order)["tables"] if t["key"] == "payments")
        return next(line for line in table["lines"] if line["cells"][0][1] == "分期公司撥款")

    def test_payout_row_has_formula_hint_not_in_copy(self):
        order = self.installment(deposit="1000")
        line = self.payout_line(order)
        self.assertEqual(line["hint"], "預計＝車價分期 $79,800 × 撥款比例 96%")
        self.assertNotIn("撥款比例", line["copy"])
        self.assertIn("預計＝車價分期 $79,800 × 撥款比例 96%", self.page(order, "order_overview"))

    def test_overridden_payout_has_no_formula(self):
        order = self.installment(deposit="1000")
        PaymentRecord.objects.filter(order=order, system_key="installment_disbursement").update(
            expected_amount=Decimal("70000"), expected_amount_overridden=True)
        order = SalesOrder.objects.get(pk=order.pk)
        self.assertEqual(self.payout_line(order)["hint"], "")


class DepositOverpaidA04Tests(InstallmentFixtures):
    """分期外應收 3,050（牌險 2,350＋其他費用 700）；訂金 5,000 多收 1,950。"""
    REMINDER = "訂金多收 $1,950：訂金 $5,000 超過分期外應收（客人自付）$3,050。多收的錢不會抵分期撥款，交車前請退還客人或改訂金。"

    # T-509（使用者 2026-12-09 選 B，規則改變才改下面兩個測試）：取代 U-06／A-04「訂金多收不算溢收」，
    # 客人應付＝總價－分期金額、多退少補；收妥的超出訂金算溢收顯示應退，琥珀提醒不再和應退重複出現。
    def test_delivery_ledger_shows_amber_reminder(self):
        order = self.installment(deposit="5000")
        self.assertEqual(installment_customer_part(order), Decimal("3050"))
        self.assertTrue(order.payment_records.get(system_key="deposit").confirmed)  # 建單填的訂金已收妥
        ledger = ledger_html(self.page(order))
        self.assertNotIn(self.REMINDER, ledger)
        self.assertIn("多收，應退客人 $1,950", ledger)
        # 判斷不變：應收（delivery_due）仍是 0；多收 1,950 算溢收。
        summary = payment_summary(order)
        self.assertEqual((summary["delivery_due"], summary["customer_overpaid"]), (0, Decimal("1950")))

    def test_overview_price_section_shows_reminder(self):
        order = self.installment(deposit="5000")
        price = next(section for section in build_order_overview(order)["sections"] if section["key"] == "price")
        self.assertEqual(price["notice"], "")
        balance = next(row for row in price["rows"] if row["label"] == "尾款")
        self.assertEqual(balance["value"], "−$1,950（訂金多收，應退）")
        self.assertNotIn(self.REMINDER, self.page(order, "order_overview"))

    def test_deposit_step_keeps_warning_after_received(self):
        from sales.forms import DepositStepForm
        from sales.services.deposit_step import deposit_state
        order = self.installment(deposit="5000")
        self.assertTrue(deposit_state(order)["confirmed"])
        self.assertIn("提醒：訂金超過分期外應收", deposit_state(order)["warning"])
        payment = order.payment_records.get(system_key="deposit")
        self.assertIn("提醒：訂金超過分期外應收", DepositStepForm(order=order, payment=payment).deposit_warning)

    def test_no_reminder_when_not_overpaid_or_cash(self):
        order = self.installment(deposit="3050")
        cash = self.create(deposit_amount="5000", deposit_date="2026-12-01", deposit_method="cash")
        for each in (order, cash):
            self.assertNotIn("訂金多收", ledger_html(self.page(each)))
            self.assertNotIn("訂金多收", self.page(each, "order_overview"))
            price = next(section for section in build_order_overview(each)["sections"] if section["key"] == "price")
            self.assertEqual(price.get("notice", ""), "")
