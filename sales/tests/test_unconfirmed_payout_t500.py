"""T-500：營運總表「已收款待確認」不算撥款。

正式站現象：一張已結案的平台單，「平台撥款」列填了實收、還沒按「入帳」，同時出現在「平台撥款待入帳」和
「已收款待確認」。撥款是事後對帳（T-96），未入帳的撥款只歸「撥款待入帳」；「已收款待確認」只算客人付的錢。
全部訂單 risk=unconfirmed、側邊明細、營運總表卡片都走 filter_payment_risk，一起比對。
"""
from decimal import Decimal

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from sales.models import PaymentRecord, SalesOrder
from sales.services.sales_metrics import filter_payment_risk
from sales.tests.test_finance_ledger import FinanceLedgerTestBase
from sales.tests import test_payout_reconciliation_t96 as t96   # 模組匯入：避免 T-96 測試被重複收進來


class PayoutFixture(FinanceLedgerTestBase):
    # 只借用 T-96 的建單工具，不繼承它的測試方法。
    platform_order = t96.PayoutReconciliationTests.platform_order
    installment_order = t96.PayoutReconciliationTests.installment_order
    payout = t96.PayoutReconciliationTests.payout

    def setUp(self):
        cache.clear()
        self.client.force_login(self.admin)

    def completed(self, order):
        SalesOrder.all_objects.filter(pk=order.pk).update(status="completed", delivered_at=timezone.now())
        return SalesOrder.objects.get(pk=order.pk)

    def fill_payout(self, order, amount):
        """撥款列填了實收、還沒入帳（confirmed=False）。"""
        PaymentRecord.objects.filter(pk=self.payout(order).pk).update(
            received_amount=Decimal(amount), received_on=timezone.localdate())

    def unconfirmed_ids(self):
        return set(filter_payment_risk(SalesOrder.objects.all(), "unconfirmed").values_list("pk", flat=True))

    def attention(self):
        response = self.client.get(reverse("operations_report"))
        self.assertEqual(response.status_code, 200)
        # 「需要處理」只列有事的項目（0 張不列），所以沒列出＝0。
        return {item["key"]: item for item in response.context["cockpit"]["attention"]}


class UnconfirmedExcludesPayoutTests(PayoutFixture):
    def test_platform_payout_filled_but_not_entered_is_only_in_platform_reconciliation(self):
        order = self.completed(self.platform_order())
        self.fill_payout(order, "61277")
        self.assertNotIn(order.pk, self.unconfirmed_ids())
        items = self.attention()
        self.assertNotIn("unconfirmed", items)
        self.assertEqual(items["reconciliation_platform"]["value"], 1)
        response = self.client.get(reverse("order_list"), {"risk": "unconfirmed"})
        self.assertNotIn(order.pk, {o.pk for o in response.context["page_obj"].paginator.object_list})
        drawer = self.client.get(reverse("ops_drawer_orders"), {"risk": "unconfirmed"})
        self.assertEqual(drawer.status_code, 200)
        self.assertNotContains(drawer, order.number)

    def test_installment_payout_filled_but_not_entered_is_not_unconfirmed(self):
        order = self.installment_order()
        self.fill_payout(order, "50000")
        self.assertNotIn(order.pk, self.unconfirmed_ids())
        self.assertEqual(self.attention()["reconciliation_installment"]["value"], 1)

    def test_customer_receipt_waiting_confirmation_still_counts_on_platform_order(self):
        # 既有行為不變：同一張平台單，客人付的錢填了實收未確認，照樣算「已收款待確認」。
        order = self.completed(self.platform_order())
        self.fill_payout(order, "61277")
        PaymentRecord.objects.create(order=order, expected_amount=0, received_amount=Decimal("3000"), confirmed=False)
        self.assertEqual(self.unconfirmed_ids(), {order.pk})
        self.assertEqual(self.attention()["unconfirmed"]["value"], 1)

    def test_entered_payout_leaves_both_lists(self):
        # 使用者按「入帳」後（confirmed=True）兩邊都不算，和正式站入帳後的結果一致。
        order = self.completed(self.platform_order())
        self.fill_payout(order, "61277")
        PaymentRecord.objects.filter(pk=self.payout(order).pk).update(confirmed=True)
        self.assertNotIn(order.pk, self.unconfirmed_ids())
        self.assertNotIn("reconciliation_platform", self.attention())


class UnconfirmedExcludesManualLenderRowTests(PayoutFixture):
    """T-500 B 案（使用者 2026-12-09 選定）：分期單上人工新增的「分期公司撥款」列（receipt_kind=lender、沒有
    system_key）也在統一撥款對帳佇列裡，一樣不算「已收款待確認」；不在對帳範圍的撥款列照算。"""

    def test_manual_lender_row_on_installment_order_is_only_in_reconciliation(self):
        order = self.installment_order()
        PaymentRecord.objects.create(order=order, receipt_kind="lender", expected_amount=0,
                                     received_amount=Decimal("8000"), confirmed=False)
        self.assertNotIn(order.pk, self.unconfirmed_ids())

    def test_lender_row_outside_reconciliation_scope_still_counts(self):
        # 現金單不在統一撥款對帳範圍；這種列若排除，兩邊都看不到，所以照舊算「已收款待確認」。
        order = self.make_order(source_type="store", source=self.staff, payment_type="cash")
        PaymentRecord.objects.create(order=order, receipt_kind="lender", expected_amount=0,
                                     received_amount=Decimal("8000"), confirmed=False)
        self.assertIn(order.pk, self.unconfirmed_ids())


class PayoutQueueScopeTests(PayoutFixture):
    """payout_queue_q 照抄統一撥款對帳佇列的撥款範圍（views._reconciliation_queryset，不改 views）；這裡鎖住兩邊一致：
    填了實收、還沒確認的列，不是在「撥款待入帳」就是在「已收款待確認」，不重疊也不漏。"""

    def test_payout_queue_q_matches_reconciliation_queue(self):
        from django.test import RequestFactory

        from sales.services.sales_metrics import payout_queue_q
        from sales.views import _reconciliation_queryset

        cash = self.make_order(source_type="store", source=self.staff, payment_type="cash")
        installment = self.installment_order()
        platform = self.platform_order()
        dealer_installment = self.installment_order(source_type="dealer", source=self.dealer)
        for order in (installment, platform, dealer_installment):
            self.fill_payout(order, "50000")
        for order in (cash, installment, platform, dealer_installment):
            for kind in ("customer", "lender"):
                PaymentRecord.objects.create(order=order, receipt_kind=kind, expected_amount=0,
                                             received_amount=Decimal("1000"), confirmed=False)
        pending = PaymentRecord.objects.filter(received_amount__gt=0, confirmed=False)
        queue = set(_reconciliation_queryset(RequestFactory().get("/")).filter(
            pk__in=pending).values_list("pk", flat=True))
        unconfirmed = set(pending.exclude(payout_queue_q()).values_list("pk", flat=True))
        self.assertEqual(queue & unconfirmed, set())                                    # 不重疊
        self.assertEqual(queue | unconfirmed, set(pending.values_list("pk", flat=True)))  # 不漏
        self.assertEqual(queue, set(pending.filter(payout_queue_q()).values_list("pk", flat=True)))
        # 這批資料兩邊都有東西，比對才有意義：3 筆系統撥款＋3 筆分期／平台單人工撥款列在佇列。
        self.assertEqual(len(queue), 6)
