"""T-399 優化第 3 批「金額看清楚」（使用者 2026-12-03 逐項決定）。

A-05 訂單頁首「收款：應收・已收・尚欠」；C-07 訂單總覽「收款」摘要格（分期金額照舊）；A-06 選 A 建單第 6 步、確認頁、
成立頁補「尾款（牌險另計）」；A-08 取消結算即時顯示應退、確認視窗列金額；A-17 選 B 淨利公式收合、調整折扣預設收合、
頂端「＋ 新增收款」捷徑；B-10 選 B 車行單「車行應付」；C-02 套用「待收款」時狀態格列未收金額；C-11 停留天數與排序。
金額一律沿用既有計算（payment_summary、money_summary、contract_payment_amounts、stage_age），這裡逐項核對。
"""
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sales.models import PaymentRecord, SalesOrder
from sales.services.operations_cockpit import is_stuck, stage_age
from sales.services.order_list_outstanding import outstanding_lines
from sales.services.order_overview import build_order_overview
from sales.services.order_sorting import sort_orders
from sales.services.payment_summary import payment_summary
from sales.services.sales_metrics import money_summary
from sales.tests import test_order_lifecycle as lifecycle
from sales.tests import test_order_wizard
from sales.tests.test_order_wizard import MEDIA
from sales.tests.order_form_page import order_form_text

BASE = Path(settings.BASE_DIR)


def read(path):
    return (BASE / path).read_text(encoding="utf-8")


def money(value):
    return f"{value:,.0f}"


def ledger_rows(html):
    """畫面上的價款明細（T-467，_price_ledger.html）：[(種類, 項目連同小字, 金額文字)]。"""
    block = html.split("data-price-ledger", 1)[1].split("</dl>", 1)[0]
    pattern = r'<div class="price-ledger__row is-(\w+)"><dt>(.*?)</dt><dd>(.*?)</dd></div>'
    strip = lambda text: re.sub(r"<[^>]+>", "", text).strip()
    return [(kind, strip(label), strip(value)) for kind, label, value in re.findall(pattern, block)]


class MoneyFixtures(TestCase):
    setUp_lifecycle = lifecycle.OrderLifecycleTests.setUp
    make_order = lifecycle.OrderLifecycleTests.make_order

    def setUp(self):
        self.setUp_lifecycle()
        self.admin = get_user_model().objects.create_superuser("t399-admin", password="test-only-123")
        self.client.force_login(self.admin)

    def order(self, **kwargs):
        order, _vehicle = self.make_order(**kwargs)
        return SalesOrder.objects.get(pk=order.pk)

    def settle(self, order):
        """客人應收全部收清：系統應收列的實收＝應收並勾已確認。"""
        for record in order.payment_records.all():
            if record.effective_receipt_kind == "customer" and record.expected_amount:
                record.received_amount = record.expected_amount
                record.received_on = date(2026, 12, 1)
                record.confirmed = True
                record.save()
        order = SalesOrder.objects.get(pk=order.pk)
        self.assertEqual(payment_summary(order)["customer_due"], 0)
        return order

    def step_summary(self, page):
        """收入與支出步驟標題下的副標（order-step__heading p）。"""
        panel = page.split('id="panel-finance"', 1)[1]
        return panel.split('class="order-step__heading"', 1)[1].split("</p>", 1)[0]

    def detail(self, order):
        response = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertNotIn("{#", order_form_text(page))  # 樣板註解不可露到畫面（多行註解要用 comment 標籤）
        return page


class HeroReceiptA05Tests(MoneyFixtures):
    def hero(self, page):
        """頁首收款列（資料列上面一行）＋資料列本身。"""
        return page.split('class="order-hero-receipt"', 1)[-1].split("</ul>", 1)[0] if 'class="order-hero-receipt"' in page             else page.split('id="order-hero-facts"', 1)[1].split("</ul>", 1)[0]

    def test_hero_shows_expected_received_and_due_from_payment_summary(self):
        order = self.order()
        summary = payment_summary(order)
        self.assertGreater(summary["customer_due"], 0)
        hero = self.hero(self.detail(order))
        # 資料列上面一行「收款」，三個數字和收入與支出步驟副標同一份 payment_summary；T-42 的資料列不變。
        self.assertTrue(hero.startswith(' id="order-hero-receipt" data-inplace-region><span>收款</span>'))
        self.assertIn(f'應收 $<b data-receipt-value="customer_expected">{money(summary["customer_expected"])}</b>', hero)
        self.assertIn(f'已收 $<b data-receipt-value="customer_received">{money(summary["customer_received"])}</b>', hero)
        self.assertIn(f'<em class="is-due" data-hero-due>尚欠 $<b data-receipt-value="customer_due">{money(summary["customer_due"])}</b></em>', hero)
        self.assertIn('<em class="is-settled" data-hero-settled hidden>已收清</em>', hero)
        # 既有的電話、車型等欄位照舊在後面。
        self.assertLess(hero.index("收款"), hero.index("<span>電話</span>"))
        step = self.step_summary(self.detail(order))
        self.assertIn(f"客戶應收 {money(summary['customer_expected'])}・已收 {money(summary['customer_received'])}・尚欠 {money(summary['customer_due'])}", step)

    def test_settled_order_shows_received_in_full(self):
        order = self.settle(self.order())
        hero = self.hero(self.detail(order))
        self.assertIn('<em class="is-due" data-hero-due hidden>', hero)
        self.assertIn('<em class="is-settled" data-hero-settled>已收清</em>', hero)

    def test_cancelled_orders_do_not_show_receipt(self):
        order = self.order()
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.CANCEL_REFUND_PENDING)
        hero = self.hero(self.detail(order))
        self.assertNotIn("data-hero-receipt", hero)
        self.assertNotIn('class="order-hero-receipt"', self.detail(order))
        self.assertIn("<span>電話</span>", hero)

    def test_autosave_payload_refreshes_hero(self):
        js = read("static/js/order-workspace.js")
        block = js.split("if (payload.receipt_summary) {", 1)[1].split("if (Array.isArray(payload.locked_payments))", 1)[0]
        self.assertIn("const settled = Number(payload.receipt_summary.customer_due) <= 0;", block)
        self.assertIn("node.querySelector('[data-hero-due]').hidden = settled;", block)
        self.assertIn("node.querySelector('[data-hero-settled]').hidden = !settled;", block)
        css = read("static/css/order-workspace.css")
        self.assertIn(".order-hero-receipt__value .is-due { color: var(--amber); }", css)


class OverviewPaymentGlanceC07Tests(MoneyFixtures):
    def test_payment_glance_uses_payment_summary(self):
        order = self.order()
        summary = payment_summary(order)
        overview = build_order_overview(order)
        glance = overview["payment_glance"]
        self.assertEqual((glance["key"], glance["title"], glance["tone"]), ("payments", "收款", "due"))
        self.assertEqual(glance["main"], f"尚欠 ${money(summary['customer_due'])}")
        self.assertEqual([(line["label"], line["value"]) for line in glance["lines"]],
                         [("客人應收", f"${money(summary['customer_expected'])}"), ("已收", f"${money(summary['customer_received'])}")])
        # 原本的四格與「複製全部」不變。
        self.assertEqual([item["key"] for item in overview["glances"]], ["owner", "vehicle", "registration", "trade_in"])
        self.assertNotIn("尚欠", overview["plain_text"])

    def test_settled_dealer_and_installment_variants(self):
        settled = self.settle(self.order())
        self.assertEqual((build_order_overview(settled)["payment_glance"]["main"],
                          build_order_overview(settled)["payment_glance"]["tone"]), ("客人已收清", "done"))
        dealer = self.order(dealer=True)
        self.assertEqual(build_order_overview(dealer)["payment_glance"]["lines"][0]["label"], "車行應付")
        installment = self.order()
        SalesOrder.objects.filter(pk=installment.pk).update(payment_type=SalesOrder.PaymentType.INSTALLMENT)
        installment = SalesOrder.objects.get(pk=installment.pk)
        fake = {**payment_summary(installment), "lender_expected": Decimal("69920"), "lender_due": Decimal("69920")}
        with mock.patch("sales.services.payment_summary.payment_summary", return_value=fake):
            lines = build_order_overview(installment)["payment_glance"]["lines"]
        self.assertEqual((lines[-1]["label"], lines[-1]["value"], lines[-1]["tone"]), ("分期撥款", "$69,920 未撥", "plan"))
        # 「分期金額」照舊讀 installment_amount（使用者決定不改口徑）。
        rows = {row["label"]: row for section in build_order_overview(installment)["sections"] for row in section["rows"]}
        self.assertEqual(rows["分期金額"]["copy"], "")

    def test_hidden_without_finance_permission_or_when_cancelled(self):
        order = self.order()
        self.assertIsNone(build_order_overview(order, include_finance=False)["payment_glance"])
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.CANCELLED)
        self.assertIsNone(build_order_overview(SalesOrder.objects.get(pk=order.pk))["payment_glance"])

    def test_rendered_first_and_links_to_payments_table(self):
        order = self.order()
        page = self.client.get(reverse("order_overview", args=[order.pk]) + "?fragment=1").content.decode()
        glances = page.split("data-overview-glances", 1)[1].split('class="order-overview__pairs"', 1)[0]
        self.assertIn('order-overview__glances has-payment', page)
        self.assertLess(glances.index('href="#overview-payments"'), glances.index('href="#overview-owner"'))
        self.assertIn('id="overview-payments"', page)
        self.assertIn('class="order-overview__glance-main is-due"', glances)
        css = read("static/css/order-overview.css")
        self.assertIn(".order-overview__glance--payment { grid-column: 1 / -1; }", css)
        self.assertIn(".order-overview__glances.has-payment { grid-template-columns: repeat(5, minmax(0, 1fr)); }", css)


@override_settings(MEDIA_ROOT=MEDIA)
class IntakeBalanceA06Tests(TestCase):
    setUp_wizard = test_order_wizard.OrderWizardTests.setUp
    image = test_order_wizard.OrderWizardTests.image
    complete_data = test_order_wizard.OrderWizardTests.complete_data
    post = test_order_wizard.OrderWizardTests.post
    draft = test_order_wizard.OrderWizardTests.draft
    walk_to = test_order_wizard.OrderWizardTests.walk_to

    def setUp(self):
        self.setUp_wizard()
        self.model.displacement_cc = 124
        self.model.save(update_fields=["displacement_cc"])
        self.admin = get_user_model().objects.create_superuser("t399-wizard", password="test-only-123")
        self.client.force_login(self.admin)
        self.key = str(uuid.uuid4())

    DEPOSIT = dict(deposit_amount="5000", deposit_date="2026-12-03", deposit_method="cash")

    def confirm_amounts(self, draft):
        """確認頁最上面的金額：T-467 起是「價款明細」，回傳 [(種類, 項目連同小字, 金額文字)]；車行單沒有這段，回傳 None。"""
        page = self.client.get(reverse("order_create"), {"draft": draft.pk, "step": "confirm"}).content.decode()
        summary = page.split("wizard-summary", 1)[1].split("</section>", 1)[0]
        if "data-price-ledger" not in summary:
            return None, summary
        self.assertNotIn("wizard-summary__amounts", summary)  # 舊的三列金額只在加總對不上時才用
        return ledger_rows(summary), summary

    def submitted_rows(self, order):
        """成立頁的價款明細列；與訂購單同一份（contract_ledger）。"""
        from sales.services.contract_ledger import contract_ledger

        submitted = self.client.get(reverse("order_submitted", args=[order.pk]))
        self.assertEqual(submitted.status_code, 200)
        self.assertEqual(submitted.context["submitted_ledger"], contract_ledger(order))
        return ledger_rows(submitted.content.decode()), submitted.content.decode()

    def submit(self, draft, **changes):
        self.post("confirm", action="submit", draft=draft, **changes)
        return SalesOrder.objects.get()

    def test_step6_lists_total_deposit_and_balance_with_plate_pending(self):
        draft = self.walk_to("deposit", plate_insurance_fee="")
        page = order_form_text(self.client.get(reverse("order_create"), {"draft": draft.pk, "step": "deposit"}))
        panel = page.split('id="deposit"', 1)[1].split("</details>", 1)[0]
        for key in ("sum", "deposit", "balance"):
            self.assertIn(f'data-intake-balance="{key}"', panel)
        self.assertIn("data-intake-balance hidden", panel)
        self.assertIn("牌險由系統試算，訂單成立後列入尾款；這個畫面不顯示試算金額。", panel)
        script = page.split("function updateIntakeTotals", 1)[1].split("orderForm.addEventListener(\"input\", updateIntakeTotals)", 1)[0]
        self.assertIn('platePending ? "尾款（牌險另計）" : "尾款"', script)
        self.assertIn("yuan(Math.max(values.sum - depositValue, 0))", script)
        self.assertIn('sourceType?.value === "dealer"', script)
        # 牌險試算金額仍不出現在建單畫面（10-20 決定）。
        self.assertNotIn("系統預估", page)
        self.assertNotIn("分期外應收（牌險另計）", page)

    def test_confirm_and_submitted_match_contract_amounts_cash_with_system_plate(self):
        from sales.services.order_contract_pdf import contract_payment_amounts

        draft = self.walk_to("confirm", plate_insurance_fee="", **self.DEPOSIT)
        rows, summary = self.confirm_amounts(draft)
        self.assertNotIn("系統試算", summary)
        order = self.submit(draft, plate_insurance_fee="", **self.DEPOSIT)
        self.assertTrue(order.plate_insurance_auto)
        amounts = contract_payment_amounts(order)
        self.assertGreater(amounts["hidden_plate"], 0)
        # T-467：金額改成價款明細；總價、已收訂金、尾款仍與訂購單 contract_payment_amounts 相同，牌險寫「另計」。
        self.assertIn(("charge", "牌險費", "另計"), rows)
        self.assertIn(("total", "總價", f"${money(amounts['total'])}"), rows)
        self.assertIn(("minus", "已收訂金2026-12-03", "−$5,000"), rows)
        self.assertEqual(rows[-1], ("due", "尾款（應收、牌險另計）", f"${money(amounts['balance'])}"))
        # 牌險試算金額不出現在確認頁的金額段。
        self.assertNotIn(money(order.plate_insurance_fee), "".join(value for _kind, _label, value in rows))
        submitted_rows, html = self.submitted_rows(order)
        self.assertEqual(submitted_rows, rows)  # 成立頁與確認頁同一份價款明細
        self.assertIn("測試車主", html)  # 一般帳號列車主

    def test_typed_plate_has_no_pending_note(self):
        from sales.services.order_contract_pdf import contract_payment_amounts

        draft = self.walk_to("confirm", plate_insurance_fee="1200", **self.DEPOSIT)
        rows, summary = self.confirm_amounts(draft)
        order = self.submit(draft, plate_insurance_fee="1200", **self.DEPOSIT)
        amounts = contract_payment_amounts(order)
        self.assertNotIn("牌險另計", summary.split("data-price-ledger", 1)[1].split("</dl>", 1)[0])
        self.assertIn(("charge", "牌險費", "$1,200"), rows)
        self.assertIn(("total", "總價", f"${money(amounts['total'])}"), rows)
        self.assertIn(("minus", "已收訂金2026-12-03", "−$5,000"), rows)
        self.assertEqual(rows[-1], ("due", "尾款（應收）", f"${money(amounts['balance'])}"))
        self.assertEqual(self.submitted_rows(order)[0], rows)

    def test_installment_rows_follow_contract(self):
        from sales.services.order_contract_pdf import contract_payment_amounts
        from sales.tests.test_t195_installment_plate_default import INSTALLMENT

        draft = self.walk_to("confirm", plate_insurance_fee="", **INSTALLMENT, **self.DEPOSIT)
        rows, _summary = self.confirm_amounts(draft)
        order = self.submit(draft, plate_insurance_fee="", **INSTALLMENT, **self.DEPOSIT)
        amounts = contract_payment_amounts(order)
        total_at = rows.index(("total", "總價", f"${money(amounts['total'])}"))
        self.assertEqual(rows[total_at:], [
            ("total", "總價", f"${money(amounts['total'])}"),
            ("minus", "車價分期（由分期公司付）", f"−${money(amounts['financed'])}"),
            ("total", "分期外應收", f"${money(amounts['receivable'])}"),
            ("minus", "已收訂金2026-12-03", "−$5,000"),
            # T-509 D10（使用者 2026-12-09 選定全站顯示負數，PM 同意改這一行）：訂金超過分期外應收時尾款印負數、註明應退。
            ("due", "尾款（多收，應退）", f"−${money(-amounts['balance'])}")])
        self.assertEqual(self.submitted_rows(order)[0], rows)

    def test_dealer_orders_keep_current_screens(self):
        # 車行單應收要扣傭金、建單前算不出來（B-11 決定不顯示傭金），先不列，待使用者決定。
        from sales.models import SalesSource

        dealer = SalesSource.objects.create(name="示範車行乙", source_type=SalesOrder.SourceType.DEALER)
        changes = dict(source_type="dealer", source=str(dealer.pk), plate_insurance_fee="", **self.DEPOSIT)
        draft = self.walk_to("confirm", **changes)
        rows, summary = self.confirm_amounts(draft)
        self.assertIsNone(rows)
        self.assertIn("請核對整張訂單", self.client.get(reverse("order_create"), {"draft": draft.pk, "step": "confirm"}).content.decode())
        order = self.submit(draft, **changes)
        self.assertIsNone(self.client.get(reverse("order_submitted", args=[order.pk])).context["submitted_ledger"])


class RefundPreviewA08Tests(MoneyFixtures):
    def refund_order(self):
        order = self.order()
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.CANCEL_REFUND_PENDING,
                                                       cancellation_reason="客人改買其他車款")
        return SalesOrder.objects.get(pk=order.pk)

    def test_refund_form_has_preview_and_lock_confirm(self):
        page = self.detail(self.refund_order())
        panel = page.split("取消待退款結算", 1)[1].split("撤銷取消", 1)[0]
        self.assertIn("data-refund-form", panel)
        self.assertIn('<p class="refund-preview" data-refund-preview role="status" aria-live="polite" hidden></p>', panel)
        self.assertIn("data-refund-received=", panel)
        self.assertIn("<dl data-lock-values data-refund-confirm-values hidden></dl>", panel)
        self.assertIn('data-lock-confirm="確認已退款並完成取消"', panel)
        self.assertIn('data-lock-confirm-label="確認已退款，完成取消"', panel)
        # 不再用瀏覽器內建確認框；共用的 lock-confirm.js 不改（小字維持「確認後會鎖定」）。
        self.assertNotIn("確認已依應退金額完成退款", panel)
        self.assertIn("js/refund-preview.js", page)
        self.assertIn("確認後會鎖定", read("static/js/lock-confirm.js"))
        # 其他狀態的訂單不載入這支。
        self.assertNotIn("js/refund-preview.js", order_form_text(self.detail(self.order())))

    def test_preview_message_matches_server_and_server_still_validates(self):
        from sales.forms import RefundCompletionForm

        order = self.refund_order()
        form = RefundCompletionForm(order, data={"forfeited_amount": str(10 ** 7),
                                                 "completed_on": "2026-12-03", "method": "cash"})
        self.assertFalse(form.is_valid())
        server = form.errors["forfeited_amount"][0]
        js = read("static/js/refund-preview.js")
        self.assertIn("`沒收金額不可超過已收 ${amount(received)} 元。`", js)
        self.assertEqual(server, f"沒收金額不可超過已收 {form.received:,.0f} 元。")
        self.assertIn("received - forfeited", js)
        self.assertIn("missing: refund > 0 && !methodText", js)


class FinanceStepA17Tests(MoneyFixtures):
    def finance(self, order):
        page = self.detail(order)
        return page.split('class="finance-step"', 1)[1]

    def test_formula_collapsed_shortcut_and_discount_collapsed(self):
        from sales.services.site_copy import catalog

        step = self.finance(self.order())
        toolbar = step.split('class="finance-step__toolbar"', 1)[1].split("</div>", 1)[0]
        self.assertIn('<details class="finance-step__formula-toggle"><summary>淨利怎麼算</summary><p class="finance-step__formula">', toolbar)
        self.assertIn(catalog()["order_operations.5581c6988866"]["default"], toolbar)
        self.assertIn('data-add-payment-shortcut aria-controls="payment-records">＋ 新增收款</button>', toolbar)
        self.assertIn('<details class="finance-strip__disclosure">', step)
        self.assertNotIn('<details class="finance-strip__disclosure" open>', order_form_text(step))
        # 優惠備註照舊顯示、收款區的「＋ 新增收款」照舊在；①～⑦順序不動：內部折扣在收款之前。
        self.assertIn("discount_internal_note", step)
        self.assertIn('id="add-payment">＋ 新增收款</button>', step)
        self.assertLess(step.index("internal-discount-title"), step.index('id="finance-receipts"'))
        self.assertLess(step.index("finance-step__toolbar"), step.index("internal-discount-title"))

    def test_shortcut_reuses_add_payment(self):
        script = read("templates/sales/_order_operations_scripts.html")
        block = script.split('document.querySelector("[data-add-payment-shortcut]")', 1)[1].split("});", 1)[0]
        self.assertIn('document.getElementById("add-payment")?.click();', block)
        self.assertIn("section.open = true", block)

    def test_no_shortcut_when_payments_read_only(self):
        order = self.order()
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.CANCELLED)
        page = self.detail(SalesOrder.objects.get(pk=order.pk))
        self.assertNotIn("data-add-payment-shortcut aria-controls", page)
        self.assertNotIn('id="add-payment"', page)

    def test_discount_disclosure_opens_when_form_has_errors(self):
        template = read("templates/sales/_order_operations_content.html")
        self.assertIn('<details class="finance-strip__disclosure"{% if discount_request_form.errors %} open{% endif %}>', template)


class DealerWordingB10Tests(MoneyFixtures):
    def v2(self, order):
        # 尾款區（④）只在新口徑訂單顯示收款進度。
        SalesOrder.objects.filter(pk=order.pk).update(cash_receivable_v2=True)
        return SalesOrder.objects.get(pk=order.pk)

    def test_dealer_order_says_dealer_payable_and_keeps_unpaid_status(self):
        order = self.v2(self.order(dealer=True))
        summary = payment_summary(order)
        page = self.detail(order)
        step = self.step_summary(page)
        self.assertIn(f"車行應付 {money(summary['customer_expected'])}・已收 {money(summary['customer_received'])}", step)
        self.assertNotIn("客戶應收 ", step)
        finance = page.split('class="finance-step"', 1)[1]
        self.assertIn("<span>車行應付合計</span>", finance)
        self.assertNotIn("<span>客戶應收合計</span>", order_form_text(finance))
        # 收款狀態的「車行未付」保留（T-288 全系統用語）。
        self.assertIn("車行未付（已扣傭金）還差", finance)

    def test_store_order_unchanged(self):
        order = self.v2(self.order())
        page = self.detail(order)
        self.assertIn("客戶應收 ", self.step_summary(page))
        self.assertIn("<span>客戶應收合計</span>", page.split('class="finance-step"', 1)[1])


class OutstandingListC02Tests(MoneyFixtures):
    def listing(self, **params):
        response = self.client.get(reverse("order_list"), {"tab": "all", **params})
        self.assertEqual(response.status_code, 200)
        return response

    def test_outstanding_filter_shows_unpaid_under_status_and_keeps_profit(self):
        order = self.order()
        due = money_summary(order, payment_summary(order))["customer_due"]
        response = self.listing(risk="outstanding")
        html = response.content.decode()
        row = next(item for item in response.context["orders"] if item.pk == order.pk)
        self.assertEqual(row.outstanding_lines, [{"label": "客人未付", "amount": due}])
        self.assertIn(f'<small class="order-outstanding">客人未付 <b>${money(due)}</b></small>', html)
        # 淨利欄照舊、不加欄、不加排序。
        self.assertContains(response, '<th scope="col"', count=9)
        self.assertIn("淨利", html.split("<thead>", 1)[1].split("</thead>", 1)[0])
        self.assertNotIn('data-order-sort-key="outstanding"', html)
        # 手機卡片同樣顯示（電腦表格一次、卡片一次）。
        self.assertEqual(html.count(f"客人未付 <b>${money(due)}</b>"), 2)

    def test_not_shown_without_outstanding_filter(self):
        self.order()
        html = self.listing().content.decode()
        self.assertNotIn('class="order-outstanding"', html)

    def test_line_variants(self):
        order = self.order()
        base = {"customer_due": Decimal("0"), "lender_due": Decimal("0"), "legacy_settled": True, "platform_due": None}
        self.assertEqual(outstanding_lines(order, {**base, "customer_due": Decimal("1500"), "lender_due": Decimal("69920")}),
                         [{"label": "客人未付", "amount": Decimal("1500")}, {"label": "撥款未入", "amount": Decimal("69920")}])
        self.assertEqual(outstanding_lines(order, {**base, "platform_due": Decimal("52000")}),
                         [{"label": "撥款未入（約）", "amount": Decimal("52000")}])
        self.assertEqual(outstanding_lines(order, {**base, "legacy_settled": False}), [{"label": "收款待確認", "amount": None}])
        dealer = self.order(dealer=True)
        self.assertEqual(outstanding_lines(dealer, {**base, "customer_due": Decimal("800")})[0]["label"], "車行未付")


class StageAgeC11Tests(MoneyFixtures):
    def setup_orders(self):
        today = timezone.localdate()
        a = self.order()  # 待配車→make_order 已配車＝待領牌
        b = self.order()
        c = self.order(registered=True)  # 待交付
        d = self.order()
        SalesOrder.objects.filter(pk=a.pk).update(allocated_at=timezone.now() - timedelta(days=20))
        SalesOrder.objects.filter(pk=b.pk).update(allocated_at=timezone.now() - timedelta(days=2))
        SalesOrder.objects.filter(pk=c.pk).update(registration_completed_at=timezone.now() - timedelta(days=9))
        SalesOrder.objects.filter(pk=d.pk).update(status=SalesOrder.Status.ALLOCATION_PENDING, allocated_vehicle=None,
                                                  established_on=today - timedelta(days=5))
        done = self.order()
        SalesOrder.objects.filter(pk=done.pk).update(status=SalesOrder.Status.COMPLETED)
        return today, [SalesOrder.objects.get(pk=o.pk) for o in (a, b, c, d, done)]

    def test_sort_matches_stage_age(self):
        today, orders = self.setup_orders()
        active = [o for o in orders if o.status != SalesOrder.Status.COMPLETED]
        ages = {o.pk: stage_age(o, today) for o in active}
        self.assertEqual(sorted(ages.values()), [2, 5, 9, 20])
        longest = [o.pk for o in sort_orders(SalesOrder.objects.all(), ["-stage_age"])]
        shortest = [o.pk for o in sort_orders(SalesOrder.objects.all(), ["stage_age"])]
        by_age = sorted(ages, key=ages.get)
        self.assertEqual(longest[:4], list(reversed(by_age)))
        self.assertEqual(shortest[:4], by_age)
        # 已結案等沒有停留天數的單兩個方向都排最後。
        self.assertEqual(longest[-1], orders[-1].pk)
        self.assertEqual(shortest[-1], orders[-1].pk)

    def test_list_shows_days_and_stuck_threshold(self):
        _today, orders = self.setup_orders()
        response = self.client.get(reverse("order_list"), {"tab": "all"})
        rows = {o.pk: o for o in response.context["orders"]}
        a, b, c, d, done = orders
        # 天數與卡關判斷都和營運總表同一份 stage_age／is_stuck（門檻：待配車 3 天、待領牌＝配車逾期天數、待交付 7 天）。
        self.assertEqual((rows[a.pk].stage_days, rows[a.pk].stage_stuck), (20, False))
        self.assertEqual((rows[b.pk].stage_days, rows[b.pk].stage_stuck), (2, False))
        self.assertEqual((rows[c.pk].stage_days, rows[c.pk].stage_stuck), (9, True))
        self.assertEqual((rows[d.pk].stage_days, rows[d.pk].stage_stuck), (5, True))
        for order in (a, b, c, d):
            self.assertEqual(rows[order.pk].stage_stuck, is_stuck(order, timezone.localdate()))
        self.assertFalse(hasattr(rows[done.pk], "stage_days"))
        html = response.content.decode()
        self.assertIn('<small class="order-stage-age is-stuck">已停留 9 天<span class="visually-hidden">（超過門檻）</span></small>', html)
        self.assertIn('<small class="order-stage-age">已停留 20 天</small>', html)

    def test_sort_link_under_status_header_and_mobile_sheet(self):
        self.setup_orders()
        response = self.client.get(reverse("order_list"), {"tab": "all"})
        html = response.content.decode()
        header = html.split("<thead>", 1)[1].split("</thead>", 1)[0]
        status_th = [th for th in header.split("<th ")[1:] if 'data-order-sort-key="status"' in th][0]
        self.assertIn('class="order-number-sort order-stage-sort"', status_th)
        self.assertIn('data-order-sort-key="stage_age">停留天數排序</a>', status_th)
        self.assertContains(response, '<th scope="col"', count=9)
        mobile = html.split('class="order-sort-mobile"', 1)[1].split("</div>", 1)[0]
        self.assertIn('data-order-sort-key="stage_age">停留天數 · 排序</a>', mobile)
        sorted_page = self.client.get(reverse("order_list"), {"tab": "all", "sort": "-stage_age"})
        self.assertEqual(sorted_page.context["sort_stage_column"]["direction_label"], "多→少")

    def test_dashboard_rows_unchanged(self):
        self.setup_orders()
        page = self.client.get(reverse("dashboard")).content.decode()
        self.assertNotIn("order-stage-age", page)
        self.assertNotIn("order-outstanding", page)
