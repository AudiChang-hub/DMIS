"""統一撥款對帳頁（T-403，優化第 7 批）。

C-01：平台待入帳列的預計欄顯示收支預估（＝收支 actual_disbursement，不算差額），沒填寫「預估未填」，已入帳不顯示。
C-12：頂端合計和營運總表「撥款待入帳」同一個數字；新增「交車後已等」欄與等最久優先排列；
「本單特殊撥款」收進操作欄，不佔預計金額欄。
B-06：單列沒填實際金額就按入帳時，訊息寫出單號與欄位，並帶回那一列標紅。
"""
import re
from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from sales.models import OrderOperationsProfile, SalesOrder
from sales.services import operations_cockpit
from sales.tests.test_finance_ledger import FinanceLedgerTestBase
from sales.tests import test_payout_reconciliation_t96 as t96


class ReconciliationPageTests(FinanceLedgerTestBase):
    # 借用 T-96 測試的建單與送出輔助，不繼承它的測試（避免重跑一遍）。
    setUp = t96.PayoutReconciliationTests.setUp
    platform_order = t96.PayoutReconciliationTests.platform_order
    installment_order = t96.PayoutReconciliationTests.installment_order
    payout = t96.PayoutReconciliationTests.payout
    listed = t96.PayoutReconciliationTests.listed
    post = t96.PayoutReconciliationTests.post

    def row_html(self, response, record):
        html = response.content.decode()
        match = re.search(rf'<tr id="reconciliation-row-{record.pk}".*?</tr>', html, re.S)
        self.assertIsNotNone(match, f"找不到 {record.order.number} 那一列")
        return match.group(0)

    def cockpit_reconciliation(self):
        from sales.views import _reconciliation_queryset

        class _Request:
            GET = {}

        return operations_cockpit._reconciliation(_reconciliation_queryset(_Request()))

    def deliver(self, order, days_ago):
        SalesOrder.objects.filter(pk=order.pk).update(delivered_at=timezone.now() - timedelta(days=days_ago))

    def test_totals_match_operations_cockpit(self):
        self.installment_order()
        estimated = self.platform_order()
        OrderOperationsProfile.objects.filter(order=estimated).update(
            actual_disbursement=61277, manual_financial_fields=["actual_disbursement"])
        self.platform_order()  # 收支沒填預估：金額算 0，照樣算張數（同總表）
        posted = self.payout(self.installment_order())
        self.post(posted, 76000)

        response, _ids = self.listed()
        totals = response.context["totals"]
        cockpit = {row["key"]: (row["pending"], row["expected"]) for row in self.cockpit_reconciliation()["channels"]}
        page = {row["key"]: (row["pending"], row["expected"]) for row in totals["channels"]}
        self.assertEqual(page, cockpit, "不帶篩選時和營運總表同一組數字")
        self.assertEqual(page, {"installment": (1, Decimal("76608")), "platform": (2, Decimal("61277"))})
        self.assertEqual((totals["confirmed_count"], totals["confirmed_amount"]), (1, Decimal("76000")))
        self.assertContains(response, "$76,608")
        self.assertContains(response, "約 $61,277")
        self.assertContains(response, "收支預估，不算差額")

        response, _ids = self.listed(channel="installment")
        page = {row["key"]: row["pending"] for row in response.context["totals"]["channels"]}
        self.assertEqual(page, {"installment": 1, "platform": 0}, "套用篩選時只算符合的資料")

    def expected_cell(self, response, record):
        return re.search(r'<td data-label="預計金額".*?</td>', self.row_html(response, record), re.S).group(0)

    def test_platform_rows_show_the_finance_estimate_without_difference(self):
        estimated = self.platform_order()
        OrderOperationsProfile.objects.filter(order=estimated).update(
            actual_disbursement=61277, manual_financial_fields=["actual_disbursement"])
        blank = self.platform_order()
        OrderOperationsProfile.objects.filter(order=blank).update(
            actual_disbursement=0, manual_financial_fields=["actual_disbursement"])
        rows = {order.pk: self.payout(order) for order in (estimated, blank)}

        response, _ids = self.listed()
        for order in (estimated, blank):
            record = next(r for r in response.context["records"] if r.order_id == order.pk)
            profile = OrderOperationsProfile.objects.get(order=order)
            self.assertEqual(record.reconciliation_estimate or Decimal("0"), profile.actual_disbursement,
                             f"{order.number} 每列預估＝收支的預估車價收入")
        cell = self.expected_cell(response, rows[estimated.pk])
        self.assertIn("預估 $61,277", cell)
        self.assertIn("收支預估，不算差額", cell)
        self.assertNotIn("平台撥款不比預計", cell)
        self.assertIn("預估未填", self.expected_cell(response, rows[blank.pk]), "收支沒填預估就寫明")
        self.assertIn('name="expected_amount" value="0"', self.row_html(response, rows[estimated.pk]), "送出的預計照舊是 0")
        self.assertNotIn("data-difference-preview", self.row_html(response, rows[estimated.pk]), "平台列不算差額")

        estimates = sum((r.reconciliation_estimate or Decimal("0") for r in response.context["records"]), Decimal("0"))
        platform = next(row for row in response.context["totals"]["channels"] if row["key"] == "platform")
        self.assertEqual(estimates, platform["expected"], "每列預估加起來＝頂端合計")

        self.post(rows[estimated.pk], 61000)
        response, _ids = self.listed()
        cell = self.expected_cell(response, rows[estimated.pk])
        self.assertNotIn("預估", cell, "已入帳的列不顯示預估")

    def test_empty_channel_total_shows_a_dash(self):
        self.payout(self.installment_order())
        response, _ids = self.listed()
        html = response.content.decode()
        platform = re.search(r'reconciliation-totals__item--platform.*?</div>', html, re.S).group(0)
        self.assertIn('<strong class="is-empty">—</strong>', platform)
        self.assertNotIn("約 $0", platform, "平台 0 張不寫約 $0")

    def test_waiting_days_column_and_sort(self):
        recent = self.platform_order()
        stale = self.platform_order()
        waiting = self.platform_order()
        self.deliver(recent, 3)
        self.deliver(stale, 45)
        rows = {order.pk: self.payout(order) for order in (recent, stale, waiting)}

        response, _ids = self.listed()
        self.assertIn("3 天", self.row_html(response, rows[recent.pk]))
        stale_html = self.row_html(response, rows[stale.pk])
        self.assertIn("45 天", stale_html)
        self.assertIn("reconciliation-waiting--long", stale_html, "超過 30 天標紅")
        self.assertIn("未交車", self.row_html(response, rows[waiting.pk]))

        response, _ids = self.listed(sort="waiting")
        order = [record.order_id for record in response.context["records"]]
        self.assertEqual(order, [stale.pk, recent.pk, waiting.pk], "交車後等最久的在前，沒交車的在最後")

        self.post(rows[stale.pk], 61000)
        response, _ids = self.listed()
        self.assertNotIn("45 天", self.row_html(response, rows[stale.pk]), "已入帳不再算等待天數")

    def test_special_expected_lives_in_the_action_cell(self):
        row = self.payout(self.installment_order())
        response, _ids = self.listed()
        html = self.row_html(response, row)
        expected_cell = re.search(r'<td data-label="預計金額".*?</td>', html, re.S).group(0)
        self.assertIn("$76,608", expected_cell)
        self.assertNotIn("本單特殊撥款", expected_cell, "預計金額欄只放金額")
        self.assertLess(html.index(">入帳</button>"), html.index("本單特殊撥款"), "收在入帳按鈕下方")
        self.assertIn(f'form="reconciliation-{row.pk}" type="number" min="0" step="1" name="expected_amount"', html)

        platform = self.payout(self.platform_order())
        response, _ids = self.listed()
        self.assertNotIn("本單特殊撥款", self.row_html(response, platform), "平台列沒有預計可改")

    def test_blank_amount_names_the_order_and_field_and_marks_the_row(self):
        row = self.payout(self.installment_order())
        response, _ids = self.listed()
        html = self.row_html(response, row)
        self.assertIn('placeholder="實際金額"', html, "範例文字不再寫 0，免得看起來已經填了")
        self.assertRegex(html, r'name="received_amount"[^>]* required')

        response = self.client.post(reverse("reconciliation_update", args=[row.pk]), {
            "received_amount": "", "expected_amount": "76608", "note": "",
            "next": reverse("reconciliation_list"),
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].endswith(f"#reconciliation-row-{row.pk}"), "帶回出錯的那一列")
        page = self.client.get(response["Location"].split("#")[0])
        self.assertContains(page, f"{row.order.number} 對帳更新失敗：請先填實際金額，不能空白")
        self.assertNotContains(page, "這個欄位是必須的")
        html = self.row_html(page, row)
        self.assertIn("is-error", html)
        self.assertIn('aria-invalid="true" data-error-focus', html)
        row.refresh_from_db()
        self.assertEqual((row.confirmed, row.received_amount), (False, Decimal("0")))

        page = self.client.get(reverse("reconciliation_list"))
        self.assertNotIn("is-error", self.row_html(page, row), "標紅只出現一次")

    def test_reconciliation_rows_hide_order_origin_badge_but_other_pages_keep_it(self):
        """收尾（使用者 12-03）：對帳頁每列都是系統建立的單，「手動開單」標記只佔版面，只在這頁不顯示。"""
        manual_label = '<b class="order-origin__label">手動開單</b>'
        row = self.payout(self.installment_order())
        platform = self.payout(self.platform_order())
        response, _ids = self.listed()
        for record in (row, platform):
            html = self.row_html(response, record)
            self.assertIn(record.order.number, html)
            self.assertNotIn("data-order-origin", html)
        self.assertNotContains(response, "手動開單")

        # 共用標記和其他頁面照舊。
        self.assertContains(self.client.get(reverse("order_detail", args=[row.order_id])), manual_label)
        self.assertContains(self.client.get(reverse("order_list"), {"q": row.order.number}), manual_label)

    def test_platform_hint_row_pads_action_cell_on_desktop_only(self):
        """收尾（使用者 12-03）：平台列金額框下有「已帶入收支的預估撥款」，入帳按鈕下補同字級、同間距的一行，按鈕和框對齊。"""
        from pathlib import Path
        from django.conf import settings

        css = (Path(settings.BASE_DIR) / "static" / "css" / "reconciliation-page.css").read_text(encoding="utf-8")
        desktop = css[css.index("@media (min-width: 600.02px)"):]
        rule = re.search(
            r"\.reconciliation-table tr:has\(\.reconciliation-money \+ \.reconciliation-hint\) "
            r"\.inventory-row-action::after \{([^}]*)\}", desktop)
        self.assertIsNotNone(rule, "補白只在桌面斷點，手機卡片不受影響")
        self.assertIn("margin-top: var(--space-1)", rule.group(1))
        self.assertIn("font-size: var(--text-2xs)", rule.group(1))
        hint = re.search(r"^\.reconciliation-hint \{([^}]*)\}", Path(settings.BASE_DIR, "static", "css", "app.css")
                         .read_text(encoding="utf-8"), re.M)
        self.assertIn("margin-top: var(--space-1)", hint.group(1), "和小字同間距")
        self.assertIn("font-size: var(--text-2xs)", hint.group(1), "和小字同字級")
