"""T-495（使用者 2026-12-09 選 A）：現金單多收時，在交車頁尾款區勾「已退客人」登記退款。

沿用收款紀錄的退款列（負數實收），不改資料結構：
- 勾選時填退款金額、退款日期（可補填過去、不可晚於今天）、經手人（店內有財務權限的帳號，預設登入者）、方式。
- 登記後尾款區列「已退客人 +$1,710」、應收 $0；溢收歸 0、交車判斷不變；報表、取消結算、營運總表跟著帳本淨額。
- 勾錯可撤回：只有「退還溢收」退款列可刪，刪前留快照；取消結算的退款列照舊不可刪。
- 權限同既有退還溢收（訂單作業操作＋財務編輯）。
金額照使用者那張單（合成資料）：總價 84,290、訂金 86,000 已收妥、多收 1,710。
"""
import json
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import OrderChange, OrderEvent, OrderOperationsProfile, PaymentRecord, SalesOrder
from sales.services import order_workspace
from sales.services.order_steps import order_step_url
from sales.services.payment_ledger import (
    complete_cancellation_refund, create_refund_entry, ledger_totals, refund_overpayment, withdraw_overpayment_refund,
)
from sales.services.payment_summary import balance_breakdown, payment_summary
from sales.services.sales_metrics import filter_payment_risk
from sales.tests.test_delivery_balance_t73 import delivery_panel
from sales.tests import test_delivery_overpaid_t492 as t492

REFUND_DAY = date(2026, 12, 5)


class OverpaidRefundT495Tests(TestCase):
    setUp_base = t492.CashOverpaidDeliveryTests.setUp
    make_order = t492.CashOverpaidDeliveryTests.make_order
    registered_v2 = t492.CashOverpaidDeliveryTests.registered_v2
    cash_order = t492.CashOverpaidDeliveryTests.cash_order

    def setUp(self):
        self.setUp_base()
        self.handler = get_user_model().objects.create_user("handler-t495", password="test-only", first_name="經手甲")
        self.client.force_login(self.user)

    def post_refund(self, order, **values):
        data = {"kind": "customer", "amount": "1710", "refunded_on": REFUND_DAY.isoformat(), "handler": "經手甲",
                "method": "cash", "reason": "", "return_to": "delivery", **values}
        return self.client.post(reverse("payment_overpayment_refund", args=[order.pk]), data)

    def refund_row(self, order):
        return PaymentRecord.objects.get(order=order, entry_type=PaymentRecord.EntryType.REFUND)

    def delivery(self, order):
        return delivery_panel(self.client.get(reverse("order_detail", args=[order.pk])).content.decode())

    # ── 勾選入口 ──────────────────────────────────────────────

    def test_switch_shown_in_balance_block_when_overpaid(self):
        order = self.cash_order()
        panel = self.delivery(order)
        switch = panel.split("data-overpaid-refund", 1)[1].split("</form>", 1)[0]
        self.assertIn(reverse("payment_overpayment_refund", args=[order.pk]), panel)
        self.assertIn("已退客人", switch)
        self.assertRegex(switch, r'type="checkbox"[^>]*name="refunded"[^>]*required')
        self.assertIn('value="1710"', switch)  # 金額預帶多收額
        self.assertIn(f'max="{timezone.localdate().isoformat()}"', switch)  # 日期可補填過去、不可晚於今天
        self.assertRegex(switch, r'<option value="lifecycle" selected>')  # 經手人預設是登入的人
        self.assertIn('<option value="經手甲"', switch)  # 可以改選其他有財務權限的帳號
        self.assertIn('name="return_to" value="delivery"', switch)

    def test_no_switch_without_overpayment(self):
        order = self.cash_order(deposit=Decimal("84290"))
        self.assertNotIn("data-overpaid-refund", self.delivery(order))

    def test_autosave_overview_carries_switch(self):
        order = self.cash_order()
        request = RequestFactory().get("/")
        request.user = self.user
        payload = json.loads(order_workspace.saved(request, order).content)
        self.assertIn("data-overpaid-refund", payload["delivery_overview_html"])

    # ── 登記退款 ──────────────────────────────────────────────

    def test_register_refund_with_past_date_and_selected_handler(self):
        order = self.cash_order()
        response = self.post_refund(order)
        self.assertRedirects(response, order_step_url(order.pk, "delivery"), fetch_redirect_response=False)
        row = self.refund_row(order)
        self.assertEqual((row.received_amount, row.received_on, row.confirmed_by, row.item_name),
                         (Decimal("-1710"), REFUND_DAY, "經手甲", "退還溢收"))
        self.assertTrue(row.confirmed)
        # 經手人記在退款列；實際按下的人記在處理紀錄。
        change = OrderChange.objects.filter(order=order).latest("pk")
        self.assertEqual(change.actor_name, "lifecycle")
        self.assertTrue(OrderEvent.objects.filter(order=order, event_type="overpayment_refunded", actor_name="lifecycle").exists())
        event = OrderEvent.objects.filter(order=order, event_type="overpayment_refunded").latest("pk")
        self.assertIn("經手甲", event.description)

    def test_refund_settles_overpayment_without_touching_delivery_gate(self):
        order = self.cash_order()
        before = payment_summary(order)
        self.post_refund(order)
        order.refresh_from_db()
        after = payment_summary(order)
        self.assertEqual((before["customer_overpaid"], after["customer_overpaid"]), (Decimal("1710"), 0))
        self.assertEqual(after["customer_received"], Decimal("84290"))
        for key in ("delivery_due", "customer_due", "customer_settled"):
            with self.subTest(key=key):
                self.assertEqual(before[key], after[key])
        self.assertTrue(after["settled"])
        self.assertFalse([item for item in order.delivery_blockers(after, include_prep=False) if "尾款" in item])

    def test_future_date_rejected(self):
        order = self.cash_order()
        response = self.post_refund(order, refunded_on=(timezone.localdate() + timedelta(days=1)).isoformat())
        self.assertEqual(response.status_code, 302)
        self.assertFalse(PaymentRecord.objects.filter(order=order, entry_type="refund").exists())
        with self.assertRaisesMessage(ValidationError, "不可晚於今天"):
            refund_overpayment(order_id=order.pk, kind="customer", amount=1710, actor_name="測試", reason="",
                               method_label="現金", refunded_on=timezone.localdate() + timedelta(days=1))

    def test_amount_over_overpaid_rejected(self):
        order = self.cash_order()
        self.post_refund(order, amount="1711")
        self.assertFalse(PaymentRecord.objects.filter(order=order, entry_type="refund").exists())

    def test_handler_must_be_a_listed_account(self):
        order = self.cash_order()
        self.post_refund(order, handler="不在名單的人")
        self.assertFalse(PaymentRecord.objects.filter(order=order, entry_type="refund").exists())

    def test_blank_handler_defaults_to_actor(self):
        order = self.cash_order()
        self.post_refund(order, handler="")
        self.assertEqual(self.refund_row(order).confirmed_by, "lifecycle")

    # ── 尾款區顯示 ────────────────────────────────────────────

    def test_balance_block_lists_refund_and_zero_due(self):
        order = self.cash_order()
        self.post_refund(order)
        order.refresh_from_db()
        b = balance_breakdown(order)
        self.assertTrue(b["exact"], b)
        self.assertEqual((b["due"], b["overpaid"], b["refunded"]), (0, 0, Decimal("1710")))
        self.assertNotIn("其他已收款", [row["label"] for row in b["deductions"]])
        panel = self.delivery(order)
        ledger = panel.split('class="balance-ledger"', 1)[1].split("</section>", 1)[0]
        self.assertIn("<dt>已收訂金</dt><dd>−$86,000</dd>", ledger)
        self.assertRegex(ledger, r'<dt>已退客人<span class="ledger__hint">2026/12/05・現金・經手 經手甲</span></dt><dd>\+\$1,710</dd>')
        self.assertIn('<div class="ledger__row is-due"><dt>應收</dt><dd>$0</dd></div>', ledger)
        self.assertNotIn("−$-", panel)
        self.assertNotIn("應退客人", panel)
        self.assertIn("<dt>已確認收款</dt><dd>$86,000</dd>", panel)
        self.assertIn("<dt>已退客人</dt><dd>$1,710</dd>", panel)
        self.assertIn("已退客人 $1,710", panel)
        self.assertIn('name="action" value="withdraw"', panel)

    # ── 撤回（勾錯）──────────────────────────────────────────

    def test_withdraw_deletes_refund_with_snapshot(self):
        order = self.cash_order()
        self.post_refund(order)
        row = self.refund_row(order)
        response = self.client.post(reverse("payment_overpayment_refund", args=[order.pk]),
                                    {"action": "withdraw", "payment": row.pk, "return_to": "delivery"})
        self.assertRedirects(response, order_step_url(order.pk, "delivery"), fetch_redirect_response=False)
        self.assertFalse(PaymentRecord.objects.filter(pk=row.pk).exists())
        change = OrderChange.objects.filter(order=order, reason="撤回退還溢收").get()
        text = json.dumps(change.changes, ensure_ascii=False)
        for part in ("1,710", "2026/12/05", "現金", "經手甲"):
            with self.subTest(part=part):
                self.assertIn(part, text)
        self.assertEqual(change.actor_name, "lifecycle")
        self.assertTrue(OrderEvent.objects.filter(order=order, event_type="overpayment_refund_withdrawn").exists())
        order.refresh_from_db()
        self.assertEqual(payment_summary(order)["customer_overpaid"], Decimal("1710"))

    def test_cancellation_refund_rows_stay_undeletable(self):
        order = self.cash_order()
        row = create_refund_entry(order, kind="customer", amount=Decimal("500"), actor_name="測試", reason="取消退款",
                                  method_label="現金", refunded_on=REFUND_DAY, reference="", item_name="取消退款")
        with self.assertRaises(ValidationError):
            withdraw_overpayment_refund(order_id=order.pk, payment_id=row.pk, actor_name="測試")
        with self.assertRaisesMessage(ValidationError, "不可刪除"):
            row.delete()
        self.assertTrue(PaymentRecord.objects.filter(pk=row.pk).exists())

    def test_withdraw_refused_on_cancelled_order(self):
        order = self.cash_order()
        self.post_refund(order)
        row = self.refund_row(order)
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.CANCELLED)
        with self.assertRaises(ValidationError):
            withdraw_overpayment_refund(order_id=order.pk, payment_id=row.pk, actor_name="測試")
        self.assertTrue(PaymentRecord.objects.filter(pk=row.pk).exists())

    # ── 權限 ─────────────────────────────────────────────────

    def test_without_finance_permission_cannot_register_or_withdraw(self):
        from sales.access.models import ScreenAccessGrant, UserAccessState

        order = self.cash_order()
        refund = refund_overpayment(order_id=order.pk, kind="customer", amount=1710, actor_name="測試", reason="",
                                    method_label="現金", refunded_on=REFUND_DAY)
        # 有訂單與訂單作業畫面、沒有財務編輯（order_finance）的店內人員。
        clerk = get_user_model().objects.create_user("clerk-t495", password="test-only")
        UserAccessState.objects.create(user=clerk, configured=True)
        for key in ("orders", "work"):
            ScreenAccessGrant.objects.create(user=clerk, screen_key=key, view=True, operate=True)
        SalesOrder.objects.filter(pk=order.pk).update(accepted_by=clerk, submitted_by=clerk)
        self.client.force_login(clerk)
        denied = self.client.post(reverse("payment_overpayment_refund", args=[order.pk]),
                                  {"action": "withdraw", "payment": refund.pk, "return_to": "delivery"})
        self.assertEqual(denied.status_code, 403)
        self.assertTrue(PaymentRecord.objects.filter(pk=refund.pk).exists())
        self.assertEqual(self.post_refund(order).status_code, 403)
        self.assertNotIn('name="action" value="withdraw"', self.delivery(order))

    # ── 報表、營運總表、取消結算對上帳本淨額 ─────────────────

    def test_reports_cockpit_and_cancellation_follow_net_ledger(self):
        order = self.cash_order()
        self.assertTrue(filter_payment_risk(SalesOrder.objects.filter(pk=order.pk), "overpaid").exists())
        self.post_refund(order)
        order.refresh_from_db()
        self.assertFalse(filter_payment_risk(SalesOrder.objects.filter(pk=order.pk), "overpaid").exists())
        self.assertEqual(ledger_totals(order)["customer"]["net"], Decimal("84290"))
        self.assertEqual(OrderOperationsProfile.objects.get(order=order).total_received, Decimal("84290"))
        # 之後若取消（領牌前才能取消，這裡把合成資料的領牌完成清掉）：應退＝帳本淨實收 84,290，不會把已退的 1,710 再退一次。
        SalesOrder.objects.filter(pk=order.pk).update(registration_completed_at=None, status=SalesOrder.Status.ALLOCATED)
        order.refresh_from_db()
        order.request_cancellation("測試", "客戶取消")
        order.refresh_from_db()
        self.assertEqual(order.status, SalesOrder.Status.CANCEL_REFUND_PENDING)
        complete_cancellation_refund(order, actor_name="測試", forfeited_amount=0, completed_on=REFUND_DAY, method="cash")
        order.refresh_from_db()
        self.assertEqual(order.refund_amount, Decimal("84290"))
        self.assertEqual(ledger_totals(order)["customer"]["net"], 0)
