"""T-509（使用者 2026-12-09 選 B）：分期單客人應付＝總價－分期金額，多退少補；所有畫面多收都寫「應退 −$X」。

使用者原話：「總價扣掉分期的金額就是客人要多退少補的部分」、「應該就統一開放負數，將實際的顯示出來，該寫收就寫收該寫退就寫退」。
判斷（交車閘門、待辦、due／delivery_due／settled）照舊 ≥0；只有顯示改成帶正負號。

合成資料（t431 InstallmentFixtures）：車價 79,800 全額分期、牌險 2,350、其他費用 700 → 客人應付（分期外應收）3,050。
- SO20261121-DB8046 型：訂金 1,000、尾款再收 2,156 → 多收 106。
- 訂金超出型：訂金 5,000 → 多收 1,950（原 U-06／A-04 不算溢收）。
"""
from datetime import date
from decimal import Decimal

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from sales.models import PaymentRecord, SalesOrder
from sales.services.customer_receivable import installment_payable, signed_customer_balance
from sales.services.order_overview import build_order_overview
from sales.services.order_steps import build_order_steps
from sales.services.order_workspace import receipt_status
from sales.services.payment_ledger import refund_overpayment
from sales.services.payment_summary import balance_breakdown, payment_summary
from sales.tests import test_installment_display_t431 as t431

REMINDER = t431.DepositOverpaidA04Tests.REMINDER


class InstallmentOverpaidT509Tests(t431.InstallmentFixtures):
    def installment(self, *rows, deposit="1000"):
        """同 t431 的分期單；分期方案只建一次，一個測試可建多張單。"""
        if not getattr(self, "_planned", False):
            self.plan()
            self._planned = True
        return self.create(payment_splits=t431.splits(*(rows or [("installment", 79800)])), plate_insurance_fee="2350",
                           installment_company="和潤", installment_periods="24", installment_monthly="3000",
                           deposit_amount=deposit, deposit_date="2026-12-01", deposit_method="cash")

    def db8046(self):
        """訂金 1,000 收妥，尾款列再收 2,156（客人應付 3,050）→ 多收 106。"""
        order = self.installment(deposit="1000")
        PaymentRecord.objects.filter(order=order, system_key="balance").update(
            received_amount=Decimal("2156"), confirmed=True, received_on=date(2026, 12, 5))
        return SalesOrder.objects.get(pk=order.pk)

    def deposit_over(self):
        return self.installment(deposit="5000")

    def glance(self, order):
        return build_order_overview(order)["payment_glance"]

    # ── 口徑 ─────────────────────────────────────────────────

    def test_db8046_type_overpaid_shows_negative_due(self):
        order = self.db8046()
        self.assertEqual(installment_payable(order), Decimal("3050"))
        summary = payment_summary(order)
        self.assertEqual((summary["customer_expected"], summary["customer_received"]), (Decimal("3050"), Decimal("3156")))
        self.assertEqual(summary["customer_overpaid"], Decimal("106"))
        b = balance_breakdown(order, summary)
        self.assertTrue(b["exact"], b)
        self.assertEqual((b["due"], b["overpaid"], b["signed_due"]), (0, Decimal("106"), Decimal("-106")))
        ledger = t431.ledger_html(self.page(order))
        self.assertIn("多收，應退客人 $106", ledger)
        self.assertNotIn("<dt>應收</dt><dd>$0</dd>", ledger)

    def test_deposit_over_payable_is_refund_and_reminder_not_repeated(self):
        order = self.deposit_over()
        summary = payment_summary(order)
        self.assertEqual((summary["customer_expected"], summary["customer_overpaid"]), (Decimal("3050"), Decimal("1950")))
        b = balance_breakdown(order, summary)
        self.assertTrue(b["exact"], b)
        self.assertEqual((b["overpaid"], b["signed_due"], b["deposit_overpaid"]), (Decimal("1950"), Decimal("-1950"), ""))
        page = self.page(order)
        self.assertNotIn(REMINDER, page)
        # 交車頁已退客人開關（T-495）出現，預帶多收額。
        self.assertIn("已退客人？", t431.delivery_panel(page))

    def test_refund_registered_clears_refund_and_reminder(self):
        order = self.deposit_over()
        refund_overpayment(order_id=order.pk, kind="customer", amount=Decimal("1950"), actor_name="測試", reason="",
                           method_label="現金", refunded_on=timezone.localdate())
        order = SalesOrder.objects.get(pk=order.pk)
        summary = payment_summary(order)
        self.assertEqual(summary["customer_overpaid"], 0)
        b = balance_breakdown(order, summary)
        self.assertEqual((b["overpaid"], b["signed_due"], b["deposit_overpaid"]), (0, 0, ""))
        self.assertEqual(b["refunded"], Decimal("1950"))
        page = self.page(order)
        self.assertNotIn(REMINDER, page)
        self.assertIn("data-hero-overpaid hidden", page)
        self.assertNotIn("多收，應退客人", t431.ledger_html(page))
        self.assertIsNone(receipt_status(order, summary)["refund"])

    def test_deposit_over_but_unreceived_collects_payable_only(self):
        # 約定訂金超出但還沒收妥：應收照「客人應付－實付」，不多要；沒有應退，琥珀提醒照舊說明約定訂金超出。
        order = self.deposit_over()
        PaymentRecord.objects.filter(order=order, system_key="deposit").update(received_amount=0, confirmed=False)
        order = SalesOrder.objects.get(pk=order.pk)
        summary = payment_summary(order)
        self.assertEqual((summary["customer_due"], summary["delivery_due"], summary["customer_overpaid"]),
                         (Decimal("3050"), Decimal("3050"), 0))
        b = balance_breakdown(order, summary)
        self.assertEqual(b["signed_due"], Decimal("3050"))
        self.assertEqual(b["deposit_overpaid"], REMINDER)

    def test_manual_balance_kept(self):
        order = self.deposit_over()
        PaymentRecord.objects.filter(order=order, system_key="balance").update(expected_amount=Decimal("500"))
        order = SalesOrder.objects.get(pk=order.pk)
        summary = payment_summary(order)
        # 人工尾款 > 0 照舊：應收＝約定訂金 5,000＋人工尾款 500。
        self.assertEqual((summary["customer_expected"], summary["customer_due"]), (Decimal("5500"), Decimal("500")))
        self.assertEqual(summary["customer_overpaid"], 0)

    def test_imported_and_cancelled_installment_not_overpaid(self):
        order = self.deposit_over()
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.CANCEL_REFUND_PENDING)
        self.assertEqual(payment_summary(SalesOrder.objects.get(pk=order.pk))["customer_overpaid"], 0)
        old = self.deposit_over()
        SalesOrder.objects.filter(pk=old.pk).update(cash_receivable_v2=False)
        old = SalesOrder.objects.get(pk=old.pk)
        self.assertIsNone(installment_payable(old))
        self.assertEqual(payment_summary(old)["customer_overpaid"], 0)

    def test_dealer_installment_negative_settlement_not_overpaid(self):
        # T-154：分期車行單扣傭金後不大於 0，差額由給付頁付給車行，不算溢收。
        from unittest import mock

        order = self.deposit_over()
        with mock.patch("sales.services.customer_receivable.dealer_account_due", return_value=Decimal("-800")):
            self.assertIsNone(installment_payable(order))
            self.assertEqual(payment_summary(order)["customer_overpaid"], 0)
            self.assertEqual(signed_customer_balance(order), 0)
        with mock.patch("sales.services.customer_receivable.dealer_account_due", return_value=Decimal("2000")):
            self.assertEqual(installment_payable(order), Decimal("2000"))
            self.assertEqual(payment_summary(order)["customer_overpaid"], Decimal("3000"))

    # ── 判斷 J1–J7 不變 ─────────────────────────────────────

    def test_judgements_stay_non_negative(self):
        for order in (self.db8046(), self.deposit_over()):
            summary = payment_summary(order)
            self.assertEqual((summary["customer_due"], summary["delivery_due"]), (0, 0))
            self.assertTrue(summary["customer_settled"])
            self.assertEqual(balance_breakdown(order, summary)["due"], 0)
            # 多收可以交車：交車原因清單沒有尾款；保存的尾款應收列不為負。
            self.assertFalse([item for item in order.delivery_blockers(summary, include_prep=False) if "尾款" in item])
            self.assertGreaterEqual(order.payment_records.get(system_key="balance").expected_amount, 0)
            self.assertGreaterEqual(order.customer_balance_due, 0)

    # ── 顯示 D2–D8 ───────────────────────────────────────────

    def test_hero_receipt_shows_refund(self):
        order = self.db8046()
        page = self.page(order)
        hero = page.split('id="order-hero-receipt"', 1)[1].split("</p>", 1)[0]
        self.assertIn('<em class="is-refund" data-hero-overpaid>應退 −$<b data-receipt-value="customer_overpaid">106</b></em>', hero)
        self.assertIn('<em class="is-settled" data-hero-settled hidden>已收清</em>', hero)
        self.assertIn('data-hero-due hidden', hero)

    def test_hero_receipt_normal_order_has_hidden_refund(self):
        order = self.installment(deposit="1000")
        hero = self.page(order).split('id="order-hero-receipt"', 1)[1].split("</p>", 1)[0]
        self.assertIn('data-hero-overpaid hidden', hero)
        self.assertIn('尚欠 $<b data-receipt-value="customer_due">2,050</b>', hero)

    def test_finance_balance_shows_negative(self):
        order = self.deposit_over()
        page = self.page(order, query="?tab=finance")
        balance = page.split('aria-label="尾款"', 1)[1].split("</section>", 1)[0]
        self.assertIn('data-receipt-balance data-state="refund"', balance)
        self.assertIn('<strong class="is-refund">−$<b data-receipt-value="customer_overpaid">1,950</b></strong>', balance)
        self.assertIn('<span class="is-refund">＝ 多收，應退</span>', balance)
        self.assertIn('<span hidden>＝ 還要收</span><strong hidden>$<b data-receipt-value="delivery_due">0</b>', balance)

    def test_overview_glance_step_and_receipt_status(self):
        order = self.db8046()
        glance = self.glance(order)
        self.assertEqual((glance["main"], glance["tone"]), ("應退 −$106", "refund"))
        summary = build_order_steps(order)["steps"]["finance"]["summary"]
        self.assertTrue(summary.endswith("・應退 −106"), summary)
        self.assertNotIn("尚欠", summary)
        status = receipt_status(order, payment_summary(order))
        self.assertEqual(status["refund"]["text"], "多收，應退客人 −$106")
        self.assertIn("tab=delivery#delivery-balance", status["refund"]["href"])
        # 收款狀態卡（車行、平台單才顯示）：收清照舊，另列一行應退。
        from django.template.loader import render_to_string
        html = render_to_string("sales/_receipt_status.html", {"order": order, "receipt_status": status})
        self.assertIn('<p class="receipt-status__refund"><span>多收，應退客人 −$106</span>', html)
        self.assertIn("款項還沒收清", html)  # 分期撥款還沒入帳；應退不影響收清判斷

    def test_overview_balance_row_signed_and_copy(self):
        order = self.deposit_over()
        price = next(s for s in build_order_overview(order)["sections"] if s["key"] == "price")
        row = next(r for r in price["rows"] if r["label"] == "尾款")
        self.assertEqual((row["value"], row["copy"]), ("−$1,950（訂金多收，應退）", "-1950"))
        self.assertEqual(price["notice"], "")
        self.assertEqual(signed_customer_balance(order), Decimal("-1950"))

    def test_normal_orders_unchanged(self):
        order = self.installment(deposit="1000")
        self.assertEqual(signed_customer_balance(order), order.customer_balance_due)
        price = next(s for s in build_order_overview(order)["sections"] if s["key"] == "price")
        self.assertEqual(next(r for r in price["rows"] if r["label"] == "尾款")["value"], "$2,050")
        self.assertEqual(self.glance(order)["tone"], "due")
        self.assertIsNone(receipt_status(order, payment_summary(order))["refund"])

    # ── 全部訂單列表 ─────────────────────────────────────────

    def order_list(self):
        self.client.force_login(self.root)
        response = self.client.get(reverse("order_list") + "?tab=all&per_page=100")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_list_marks_installment_overpaid(self):
        self.db8046()
        html = self.order_list()
        self.assertEqual(html.count('應退 <b>−$106</b>'), 2)  # 電腦表格與手機卡片

    def test_list_query_count_fixed_with_installment_rows(self):
        def measure():
            self.order_list()
            with CaptureQueriesContext(connection) as ctx:
                html = self.order_list()
            return len(ctx.captured_queries), html

        self.deposit_over()
        self.db8046()
        small, html = measure()
        self.assertEqual(html.count("order-overpaid"), 4)
        for _ in range(3):
            self.deposit_over()
        self.installment(deposit="1000")
        large, html = measure()
        self.assertEqual(html.count("order-overpaid"), 10)
        self.assertEqual(small, large)
