"""T-497（使用者 2026-12-09 選 A）：全部訂單列表看得出訂金多收、應退客人多少。

多收的判斷同 T-492 交車頁尾款區：非分期單、`payment_summary` 的 `customer_overpaid`（只有系統建立的新口徑單會算）。
狀態格既有的金額提醒位置（`_order_list_money_stage.html`，電腦表格與手機卡片共用）顯示一行「應退 −$X」
（T-505 使用者 2026-12-09 改寫法，原本兩行「應收 −$X／多收應退」），
用 T-492 同一組琥珀提醒色。分期單照舊、一般單不變；只對這一頁一次預取，每頁固定多幾個查詢，不逐筆查。
金額照使用者那張單（合成資料）：總價 84,290、訂金 86,000 已收妥 → 多收 1,710。
"""
from decimal import Decimal

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from sales.models import PaymentRecord, SalesOrder
from sales.services.payment_summary import payment_summary
from sales.tests import test_delivery_overpaid_t492 as t492
from sales.tests import test_order_steps as steps

MARK = '<small class="order-overpaid" title="多收 $1,710，應退客人">應退 <b>−$1,710</b></small>'


def split_views(html):
    """回傳（電腦表格, 手機卡片）兩段 HTML。"""
    table = html.split('<table class="inventory-table', 1)[1].split("</table>", 1)[0]
    cards = html.split('class="order-list order-sort-cards"', 1)[1]
    return table, cards


class OrderListOverpaidTests(TestCase):
    setUp = steps.OrderStepTests.setUp
    make_order = steps.OrderStepTests.make_order
    registered_v2 = steps.OrderStepTests.registered_v2
    cash_order = t492.CashOverpaidDeliveryTests.cash_order

    def named(self, order, name):
        SalesOrder.objects.filter(pk=order.pk).update(owner_name=name)
        return SalesOrder.objects.get(pk=order.pk)

    def order_list(self, query="?tab=all&per_page=100"):
        self.client.force_login(self.user)
        response = self.client.get(reverse("order_list") + query)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_overpaid_cash_order_shows_negative_due_in_table_and_card(self):
        order = self.named(self.cash_order(), "多收客")
        self.assertEqual(order.discounted_total, Decimal("84290"))
        self.assertEqual(payment_summary(order)["customer_overpaid"], Decimal("1710"))
        table, cards = split_views(self.order_list())
        # 電腦表格與手機卡片同一段模板，各出現一次。
        self.assertEqual(table.count(MARK), 1, table)
        self.assertEqual(cards.count(MARK), 1)
        # 在狀態格裡：緊接在狀態標籤之後。
        self.assertRegex(table, r'status-pill status-[a-z_]+">[^<]+</span>' + MARK.replace("$", r"\$"))
        # 多收時應收已收清，不會同時出現「款項未結清」。
        self.assertNotIn("款項未結清", table)

    def test_overpaid_mark_single_line_without_old_wording(self):
        # T-505（使用者 2026-12-09：「這個格式幫我寫成應退-$1,710」）：改成一行「應退 −$X」，舊字樣不再出現。
        self.named(self.cash_order(), "多收客")
        html = self.order_list()
        table, cards = split_views(html)
        self.assertEqual(table.count(MARK), 1)
        self.assertEqual(cards.count(MARK), 1)
        self.assertNotIn("多收應退", html)
        self.assertNotIn("應收 <b>−", html)

    def test_normal_cash_orders_unchanged(self):
        self.named(self.cash_order(deposit=Decimal("80000")), "尚欠客")  # 應收 4,290
        self.named(self.cash_order(deposit=Decimal("84290")), "剛好客")  # 剛好收清
        html = self.order_list()
        self.assertIn("尚欠客", html)
        self.assertNotIn("order-overpaid", html)
        self.assertNotIn("多收應退", html)

    def test_installment_order_unchanged(self):
        # T-509（使用者 2026-12-09 選 B，規則改變才改本測試）：分期單也一樣，payment_summary 算得出溢收就在列表標應退。
        order = self.cash_order()
        SalesOrder.objects.filter(pk=order.pk).update(payment_type=SalesOrder.PaymentType.INSTALLMENT)
        order = SalesOrder.objects.get(pk=order.pk)
        amount = payment_summary(order)["customer_overpaid"]
        self.assertGreater(amount, 0)
        html = self.order_list()
        self.assertEqual(html.count(f'應退 <b>−${amount:,.0f}</b>'), 2)  # 電腦表格與手機卡片
        self.assertNotIn("多收應退", html)

    def test_cancelled_order_not_marked(self):
        order = self.cash_order()
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.CANCEL_REFUND_PENDING)
        self.assertNotIn("order-overpaid", self.order_list())

    def test_deposit_record_drives_mark(self):
        # 收款列改回沒多收（例如退還後改實收），列表就不再標。
        order = self.cash_order()
        PaymentRecord.objects.filter(order=order, system_key="deposit").update(received_amount=Decimal("84290"))
        self.assertNotIn("order-overpaid", self.order_list())

    def test_query_count_fixed_regardless_of_rows(self):
        def measure():
            self.order_list()  # 暖機（權限、設定快取）
            with CaptureQueriesContext(connection) as ctx:
                html = self.order_list()
            return len(ctx.captured_queries), html

        for i in range(2):
            self.named(self.cash_order(), f"多收客{i}")
        self.named(self.cash_order(deposit=Decimal("80000")), "尚欠客")
        small, html = measure()
        self.assertEqual(html.count(MARK), 2 * 2)
        for i in range(2, 6):
            self.named(self.cash_order(), f"多收客{i}")
        self.named(self.cash_order(deposit=Decimal("80000")), "尚欠客2")
        large, html = measure()
        self.assertEqual(html.count(MARK), 6 * 2)
        # 這一頁一次預取收款、配件、匯入快照，筆數變多查詢數不變（不逐筆查）。
        self.assertEqual(small, large)
