"""T-492（使用者 2026-12-09 選 A）：現金單訂金多收時，交車頁尾款區的應收直接顯示負數，並標示多收應退客人。

金額照使用者那張單（合成資料）：車價 70,000、配件 10 項 14,590、牌險 1,500、選號 1,200、已核准優惠 3,000 → 總價 84,290；
訂金 86,000 已收妥 → 多收 1,710。尾款區應收顯示「−$1,710」、旁邊「多收，應退客人 $1,710」，右欄寫應退客人 $1,710。
只改呈現：delivery_due、customer_due、customer_settled 與交車判斷不變（多收仍算收清、不擋交車）；分期單 T-509 起也一樣（見 InstallmentOverpaidUnchangedTests）。
"""
import json
from decimal import Decimal
from pathlib import Path

from django.test import RequestFactory, TestCase
from django.urls import reverse

from sales.models import AccessoryLine, PaymentRecord, SalesOrder
from sales.services import order_workspace
from sales.services.operations_sync import sync_order_operations
from sales.services.payment_summary import balance_breakdown, payment_summary
from sales.tests import test_installment_display_t431 as t431
from sales.tests import test_order_steps as steps
from sales.tests.test_delivery_balance_t73 import delivery_panel

ACCESSORIES = [("安全帽", 1800), ("後扶手", 1200), ("腳踏墊", 900), ("手機架", 1500), ("坐墊套", 800),
               ("後照鏡", 1600), ("置物箱", 2600), ("防盜鎖", 1210), ("車罩", 2400), ("小風擋", 580)]  # 14,590


class CashOverpaidDeliveryTests(TestCase):
    setUp = steps.OrderStepTests.setUp
    make_order = steps.OrderStepTests.make_order
    registered_v2 = steps.OrderStepTests.registered_v2

    def cash_order(self, deposit=Decimal("86000")):
        order, _vehicle = self.registered_v2(deposit=deposit)
        for name, amount in ACCESSORIES:
            AccessoryLine.objects.create(order=order, name=name, quantity=1, amount=Decimal(amount))
        SalesOrder.objects.filter(pk=order.pk).update(
            vehicle_price=Decimal("70000"), payment_splits=[{"method": "cash", "amount": "70000"}],
            plate_insurance_fee=Decimal("1500"), plate_selection_fee=Decimal("1200"),
            approved_discount_amount=Decimal("3000"), discount_requested_amount=Decimal("3000"), discount_status="approved")
        order = SalesOrder.objects.get(pk=order.pk)
        balance = order.calculate_balance()
        SalesOrder.objects.filter(pk=order.pk).update(calculated_balance=balance, actual_balance=balance)
        sync_order_operations(order.pk, update_receivables=True)
        PaymentRecord.objects.filter(order=order, system_key="deposit").update(
            expected_amount=deposit, received_amount=deposit, confirmed=True)
        return SalesOrder.objects.get(pk=order.pk)

    def delivery(self, order):
        self.client.force_login(self.user)
        return delivery_panel(self.client.get(reverse("order_detail", args=[order.pk])).content.decode())

    def test_overpaid_cash_order_shows_negative_due_and_refund(self):
        order = self.cash_order()
        self.assertEqual(order.payment_type, "cash")
        self.assertEqual(order.discounted_total, Decimal("84290"))
        b = balance_breakdown(order)
        self.assertTrue(b["exact"], b)
        self.assertEqual(b["total"], Decimal("84290"))
        self.assertEqual((b["overpaid"], b["signed_due"]), (Decimal("1710"), Decimal("-1710")))
        delivery = self.delivery(order)
        ledger = delivery.split('class="balance-ledger"', 1)[1].split("</section>", 1)[0]
        self.assertIn("<dt>總價</dt><dd>$84,290</dd>", ledger)
        self.assertIn("<dt>已收訂金</dt><dd>−$86,000</dd>", ledger)
        self.assertRegex(ledger, r'is-due is-refund"><dt>應收<span class="ledger__hint">多收，應退客人 \$1,710</span></dt><dd>−\$1,710</dd>')
        self.assertNotIn("<dt>應收</dt><dd>$0</dd>", ledger)
        # 右欄（不收尾款時的應收卡）：應收 −$1,710、應退客人 $1,710，與左邊一致。
        self.assertIn('data-delivery-due-amount>−$1,710</strong>', delivery)
        self.assertIn('class="balance-summary" data-state="refund"', delivery)  # 多收用提醒色，和左邊應收列同色
        self.assertIn("<dt>應退客人</dt><dd>$1,710</dd>", delivery)
        self.assertIn("多收 $1,710，應退客人", delivery)

    def test_delivery_gate_and_summary_unchanged_when_overpaid(self):
        order = self.cash_order()
        summary = payment_summary(order)
        # 既有欄位意義不變：應收截在 0、算收清、溢收照舊記 1,710。
        self.assertEqual(summary["delivery_due"], 0)
        self.assertEqual(summary["customer_due"], 0)
        self.assertTrue(summary["customer_settled"])
        self.assertEqual(summary["customer_overpaid"], Decimal("1710"))
        self.assertEqual(balance_breakdown(order, summary)["due"], 0)
        # 多收不擋交車：交車原因清單裡沒有尾款。
        self.assertFalse([item for item in order.delivery_blockers(summary, include_prep=False) if "尾款" in item])

    def test_autosave_payload_carries_overpaid_without_changing_due(self):
        order = self.cash_order()
        request = RequestFactory().get("/")
        request.user = self.user
        payload = json.loads(order_workspace.saved(request, order).content)
        self.assertEqual(Decimal(payload["delivery_due"]), 0)
        self.assertEqual(Decimal(payload["delivery_overpaid"]), Decimal("1710"))
        self.assertIn("多收，應退客人 $1,710", payload["delivery_ledger_html"])
        self.assertIn("−$1,710", payload["delivery_overview_html"])
        script = Path("static/js/order-workspace.js").read_text(encoding="utf-8")
        self.assertIn("payload.delivery_overpaid", script)

    def test_normal_cash_order_unchanged(self):
        # 訂金小於總價：應收照舊是正數，不出現應退字樣。
        order = self.cash_order(deposit=Decimal("80000"))
        b = balance_breakdown(order)
        self.assertEqual((b["due"], b["overpaid"], b["signed_due"]), (Decimal("4290"), 0, Decimal("4290")))
        delivery = self.delivery(order)
        self.assertIn('<div class="ledger__row is-due"><dt>應收</dt><dd>$4,290</dd></div>', delivery)
        self.assertNotIn("應退客人", delivery)

    def test_exact_total_shows_zero_without_refund(self):
        order = self.cash_order(deposit=Decimal("84290"))
        b = balance_breakdown(order)
        self.assertEqual((b["due"], b["overpaid"]), (0, 0))
        delivery = self.delivery(order)
        self.assertIn('<div class="ledger__row is-due"><dt>應收</dt><dd>$0</dd></div>', delivery)
        self.assertIn('class="balance-summary" data-state="ok"', delivery)
        self.assertNotIn("應退客人", delivery)


class InstallmentOverpaidUnchangedTests(t431.InstallmentFixtures):
    # T-509（使用者 2026-12-09 選 B，規則改變才改本測試）：分期單客人應付＝總價－分期金額，多退少補；
    # 訂金多收也顯示負數應退客人，不再只有琥珀提醒（原「分期單照舊」）。
    def test_installment_deposit_overpaid_shows_refund_instead_of_reminder(self):
        order = self.installment(deposit="5000")
        b = balance_breakdown(order)
        self.assertEqual((b["due"], b["overpaid"], b["signed_due"]), (0, Decimal("1950"), Decimal("-1950")))
        ledger = t431.ledger_html(self.page(order))
        self.assertNotIn(t431.DepositOverpaidA04Tests.REMINDER, ledger)
        self.assertIn("多收，應退客人 $1,950", ledger)
        self.assertNotIn("<dt>應收</dt><dd>$0</dd>", ledger)
