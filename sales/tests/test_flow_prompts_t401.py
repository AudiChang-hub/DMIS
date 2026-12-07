"""T-401 優化第 5 批「流程提示與按鈕」（使用者 2026-12-04 逐題決定）。

- A-09：交車後側欄「取消與結案」依狀態改名「結案」、圖示換成 ✓；未交車、已取消維持「× 取消與結案」。
- A-10：訂單頁、共用側欄、機種清單的釘選鈕改寫狀態「固定中／固定側欄」＋圖釘，次要樣式；行為不變。
- A-12：已結案、網址沒指定 ?tab= 時預設開「結案」結果區；不加唯讀模式。
- A-25：領牌確認卡列發票日期、發票號碼（空白寫「未填」，不擋確認）。
- A-26：領牌「確認完成」區塊搬到日期／車牌／發票欄位正下方。
- A-27：領牌完成提示改「待交車」；完成區加「下一步：交車與收尾款 →」。
- A-29：取消與結案區 5 顆按鈕改用系統確認卡（data-lock-confirm），列出後果。
- A-31：成立頁「查看這筆訂單」改主按鈕排第一；列印鈕加差別說明。
測試資料全部是合成的。
"""
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import OrderOperationsProfile, SalesOrder, SubsidyItem, VehicleSettlementCostRule
from sales.services.order_next_actions import build_order_next_actions
from sales.services.order_steps import build_order_steps, order_step_url
from sales.templatetags.lock_confirm_tags import registration_lock_rows
from sales.tests import test_order_steps as steps
from sales.tests.order_form_page import order_form_text

CHECK_PATH = 'd="M3.5 8.5l3 3 6-7"'
CROSS_PATH = 'd="M5 5l6 6M11 5l-6 6"'


def tab_markup(page, key):
    start = page.index(f'id="tab-{key}"')
    return page[page.rindex("<a", 0, start):page.index("</a>", start)]


def panel_markup(page, key):
    start = page.rindex("<section", 0, page.index(f'id="panel-{key}"'))
    end = page.find('<section class="order-step', start + 10)
    return page[start:end if end > 0 else len(page)]


class FlowPromptBase(TestCase):
    setUp = steps.OrderStepTests.setUp
    make_order = steps.OrderStepTests.make_order
    delivery_payload = steps.OrderStepTests.delivery_payload
    registered_v2 = steps.OrderStepTests.registered_v2

    def delivered(self):
        order, vehicle = self.registered_v2()
        self.client.force_login(self.user)
        payload = {**self.delivery_payload(), "balance-received_amount": "75000",
                   "balance-received_on": "2026-08-05", "balance-payment_method": "現金"}
        response = self.client.post(reverse("delivery_complete", args=[order.pk]), payload, follow=True)
        order.refresh_from_db()
        self.assertTrue(order.awaiting_close)
        return order, response

    def closed(self):
        order, _response = self.delivered()
        order.mark_closed("測試人員")
        order.refresh_from_db()
        self.assertTrue(order.is_closed)
        return order

    def page(self, order, query=""):
        self.client.force_login(self.user)
        return self.client.get(reverse("order_detail", args=[order.pk]) + query).content.decode()

    def context(self, order, requested=None):
        return build_order_steps(order, next_actions=build_order_next_actions(order), requested=requested)


class ClosingStepTitleTests(FlowPromptBase):
    """A-09：交車後（待結案、已結案）名稱「結案」、圖示 ✓；其他狀態維持「取消與結案」、×。"""

    def test_not_delivered_keeps_cancel_and_close(self):
        order, _vehicle = self.make_order()
        self.assertEqual(self.context(order)["steps"]["closing"]["title"], "取消與結案")
        tab = tab_markup(self.page(order), "closing")
        self.assertIn("取消與結案", tab)
        self.assertIn(CROSS_PATH, tab)
        self.assertNotIn(CHECK_PATH, tab)

    def test_delivered_awaiting_close_shows_close_with_check(self):
        order, _response = self.delivered()
        context = self.context(order)
        self.assertEqual(context["steps"]["closing"]["title"], "結案")
        self.assertEqual(context["current_step"], "closing")
        page = self.page(order)
        tab = tab_markup(page, "closing")
        self.assertIn(">結案<", tab)
        self.assertNotIn("取消與結案", tab)
        self.assertIn(CHECK_PATH, tab)
        self.assertNotIn(CROSS_PATH, tab)
        # 步驟面板標題同一份 title。
        header = panel_markup(page, "closing").split("</header>", 1)[0]
        self.assertNotIn("取消與結案", header)
        self.assertIn("結案", header)

    def test_closed_order_shows_close_with_check(self):
        order = self.closed()
        self.assertEqual(self.context(order)["steps"]["closing"]["title"], "結案")
        tab = tab_markup(self.page(order), "closing")
        self.assertIn(CHECK_PATH, tab)
        self.assertNotIn("取消與結案", tab)

    def test_cancelled_order_keeps_cancel_and_close(self):
        order, _vehicle = self.make_order(deposit=Decimal("0"))
        PaymentRecordModel = order.payment_records.model
        PaymentRecordModel.objects.filter(order=order).update(received_amount=0, confirmed=False)
        order.request_cancellation("測試人員", "客戶不買了")
        order.refresh_from_db()
        self.assertTrue(order.is_cancelled_sale)
        self.assertEqual(self.context(order)["steps"]["closing"]["title"], "取消與結案")
        self.assertIn(CROSS_PATH, tab_markup(self.page(order), "closing"))

    def test_delivery_message_points_to_close_step(self):
        _order, response = self.delivered()
        self.assertContains(response, "補助與文件處理完，再到「結案」按「確認結案」。")
        self.assertNotIn("再到「取消與結案」", order_form_text(response))

    def test_old_closing_link_still_opens(self):
        order, _response = self.delivered()
        self.assertEqual(order_step_url(order.pk, "closing"), f"/orders/{order.pk}/?tab=closing#step-closing")
        page = self.page(order, "?tab=closing")
        self.assertIn("is-active", panel_markup(page, "closing")[:200])


class ClosedOrderDefaultStepTests(FlowPromptBase):
    """A-12：已結案、沒指定 ?tab= 時開「結案」結果區；指定分頁照舊，表單照常可自動儲存。"""

    def test_closed_order_opens_closing_by_default(self):
        order = self.closed()
        self.assertEqual(self.context(order)["open_step"], "closing")
        page = self.page(order)
        self.assertIn("is-active", panel_markup(page, "closing")[:200])
        self.assertIn("已結案", panel_markup(page, "closing"))
        self.assertNotIn("is-active", panel_markup(page, "order")[:200])

    def test_requested_tab_still_wins(self):
        order = self.closed()
        self.assertEqual(self.context(order, requested="order")["open_step"], "order")
        page = self.page(order, "?tab=order")
        self.assertIn("is-active", panel_markup(page, "order")[:200])
        self.assertIn("data-workspace-save", panel_markup(page, "order"))

    def test_reopened_order_back_to_normal_rule(self):
        order = self.closed()
        order.reopen_closed("測試人員")
        order.refresh_from_db()
        self.assertFalse(order.is_closed)
        # 撤回後回到已交車／待結案：目前步驟仍是結案。
        self.assertEqual(self.context(order)["open_step"], "closing")

    def test_open_order_without_closing_unchanged(self):
        order, _vehicle = self.make_order(deposit=Decimal("5000"))
        self.assertEqual(self.context(order)["open_step"], "registration")


class RegistrationConfirmTests(FlowPromptBase):
    """A-25、A-26、A-27：領牌確認卡列發票、確認區塊在欄位正下方、完成後有下一步。"""

    def allocated(self):
        VehicleSettlementCostRule.objects.get_or_create(
            vehicle_model=self.model, effective_from=date(2026, 1, 1), defaults={"amount": Decimal("60000")})
        order, _vehicle = self.make_order(deposit=Decimal("0"))
        SalesOrder.objects.filter(pk=order.pk).update(
            registration_date=date(2026, 8, 4), final_plate_number="STP-0401",
        )
        order.refresh_from_db()
        return order

    def test_lock_rows_list_invoice_values(self):
        order = self.allocated()
        OrderOperationsProfile.objects.filter(order=order).update(
            invoice_date=date(2026, 8, 3), balance_invoice_number="ZZ00000401")
        order = SalesOrder.objects.get(pk=order.pk)
        rows = {row["label"]: row for row in registration_lock_rows(order)}
        self.assertEqual(rows["發票日期"]["value"], "2026/08/03")
        self.assertEqual(rows["發票號碼"]["value"], "ZZ00000401")
        self.assertFalse(rows["發票日期"]["missing"])
        labels = [row["label"] for row in registration_lock_rows(order)]
        self.assertEqual(labels.index("發票日期"), labels.index("車牌號碼") + 1)
        self.assertEqual(labels.index("發票號碼"), labels.index("車牌號碼") + 2)

    def test_lock_rows_show_unfilled_invoice_without_blocking(self):
        order = self.allocated()
        rows = {row["label"]: row for row in registration_lock_rows(order)}
        self.assertEqual(rows["發票日期"]["value"], "未填")
        self.assertEqual(rows["發票號碼"]["value"], "未填")
        self.assertFalse(rows["發票日期"]["missing"])
        self.assertFalse(rows["發票號碼"]["missing"])

    def test_completion_block_sits_right_below_fields(self):
        order = self.allocated()
        panel = panel_markup(self.page(order, "?tab=registration"), "registration")
        form_end = panel.index("</form>", panel.index('class="registration-data-form"'))
        completion = panel.index('id="registration-completion"')
        self.assertLess(form_end, completion)
        self.assertLess(completion, panel.index('class="registration-figures"'))
        self.assertLess(completion, panel.index('id="registration-documents"'))

    def test_complete_message_says_delivery_pending(self):
        order = self.allocated()
        self.client.force_login(self.user)
        response = self.client.post(reverse("registration_complete", args=[order.pk]), follow=True)
        order.refresh_from_db()
        self.assertTrue(order.is_registration_complete)
        self.assertContains(response, "已確認領牌完成，實際領牌日已鎖定，訂單進入待交車。")
        self.assertNotIn("訂單進入待交付", order_form_text(response))

    def test_next_step_button_after_registration(self):
        order = self.allocated()
        self.client.force_login(self.user)
        self.client.post(reverse("registration_complete", args=[order.pk]))
        order.refresh_from_db()
        completion = self.page(order, "?tab=registration").split('id="registration-completion"', 1)[1].split("</div>\n", 2)
        completion = "".join(completion[:2])
        href = order_step_url(order.pk, "delivery").replace("&", "&amp;")
        self.assertIn(f'href="{href}"', completion)
        self.assertIn("下一步：交車與收尾款", completion)

    def test_no_next_step_before_confirm_or_after_delivery(self):
        order = self.allocated()
        before = self.page(order, "?tab=registration")
        self.assertNotIn("下一步：交車與收尾款", order_form_text(before))
        delivered, _response = self.delivered()
        after = self.page(delivered, "?tab=registration")
        self.assertNotIn("下一步：交車與收尾款", order_form_text(after))


class ClosingConfirmCardTests(FlowPromptBase):
    """A-29：取消與結案區的按鈕改用確認卡（data-lock-confirm），不再用原生 data-confirm。"""

    def closing_panel(self, order):
        return panel_markup(self.page(order), "closing")

    def test_confirm_close_lists_consequences(self):
        order, _response = self.delivered()
        SubsidyItem.objects.create(order=order, category=SubsidyItem.Category.LOCAL, item_name="測試補助",
                                   status=SubsidyItem.Status.SUBMITTED)
        SubsidyItem.objects.create(order=order, category=SubsidyItem.Category.OTHER, item_name="測試補助二")
        panel = self.closing_panel(order)
        self.assertNotIn("data-confirm=", panel)
        self.assertIn('data-lock-confirm="確認結案"', panel)
        values = panel.split("<dl data-lock-values hidden>", 1)[1].split("</dl>", 1)[0]
        self.assertIn("<dt>交車日期</dt><dd>2026/08/05</dd>", values)
        self.assertRegex(values, r"<dt>收款</dt><dd>應收 \$[\d,]+・已收清</dd>")
        self.assertIn("<dt>補助</dt><dd>1／2 項已申請</dd>", values)
        self.assertIn("<dt>結案後</dt><dd>移到「已結案」；可撤回</dd>", values)

    def test_confirm_close_without_subsidy(self):
        order, _response = self.delivered()
        values = self.closing_panel(order).split("<dl data-lock-values hidden>", 1)[1].split("</dl>", 1)[0]
        self.assertIn("<dt>補助</dt><dd>沒有補助項目</dd>", values)

    def test_reopen_uses_confirm_card(self):
        order = self.closed()
        panel = self.closing_panel(order)
        self.assertNotIn("data-confirm=", panel)
        self.assertIn('data-lock-confirm="撤回結案"', panel)
        self.assertIn("訂單回到「已交車」，重新出現在待結案", panel)

    def test_cancel_request_lists_vehicle_and_refund(self):
        order, vehicle = self.make_order(deposit=Decimal("5000"))
        panel = self.closing_panel(order)
        self.assertNotIn("data-confirm=", panel)
        self.assertIn('data-lock-confirm="登記取消訂單"', panel)
        values = panel.split("<dl data-lock-values hidden>", 1)[1].split("</dl>", 1)[0]
        self.assertIn(f"<dt>已配車輛</dt><dd>{vehicle.identifier}：解除預留，回到可銷售</dd>", values)
        received = order.payment_records.get(system_key="deposit")
        if received.confirmed and received.received_amount:
            self.assertIn("下一步要做退款結算", values)
        else:
            self.assertIn("沒有已確認實收", values)

    def test_withdraw_cancellation_uses_confirm_card(self):
        order, _vehicle = self.make_order(deposit=Decimal("5000"))
        deposit = order.payment_records.get(system_key="deposit")
        deposit.received_amount = Decimal("5000")
        deposit.confirmed = True
        deposit.received_on = date(2026, 8, 1)
        deposit.save()
        order.request_cancellation("測試人員", "客戶不買了")
        order.refresh_from_db()
        self.assertEqual(order.status, SalesOrder.Status.CANCEL_REFUND_PENDING)
        panel = self.closing_panel(order)
        self.assertNotIn("data-confirm=", panel)
        self.assertIn('data-lock-confirm="撤銷取消"', panel)
        self.assertIn("訂單回到待處理；原配車已釋回，要重新配車", panel)

    def test_exception_close_uses_confirm_card(self):
        order, _vehicle = self.registered_v2()
        panel = self.closing_panel(order)
        self.assertIn(f'action="{reverse("order_exception_close", args=[order.pk])}"', panel)
        self.assertNotIn("data-confirm=", panel)
        self.assertIn('data-lock-confirm="確認例外結案"', panel)
        self.assertIn("車輛改為已領牌車，不回新車庫存", panel)


class SubmittedPageTests(FlowPromptBase):
    """A-31：看得到訂單的帳號，「查看這筆訂單」是唯一的主按鈕；「再建立一筆」改一般按鈕。
    主按鈕位置依 UI 規範放在按鈕列最後（test_ui_consistency.test_primary_action_is_last_in_action_rows）。"""

    def submitted_page(self):
        order, _vehicle = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(submitted_by=self.user)  # 成立頁只給建單者本人看
        self.client.force_login(self.user)
        response = self.client.get(reverse("order_submitted", args=[order.pk]))
        self.assertEqual(response.status_code, 200)
        return order, response.content.decode()

    def test_view_order_is_the_primary_action(self):
        order, page = self.submitted_page()
        actions = page.rsplit('<div class="form-actions">', 1)[1].split("</div>", 1)[0]
        detail = reverse("order_detail", args=[order.pk])
        self.assertTrue(actions.rstrip().endswith(f'<a class="button primary" href="{detail}">查看這筆訂單</a>'), actions)
        self.assertNotIn('class="button primary" href="' + reverse("order_start"), actions)
        self.assertRegex(actions, r'<a class="button secondary" href="[^"]+">再建立一筆</a>')
        self.assertEqual(actions.count("button primary"), 1)

    def test_print_difference_note(self):
        _order, page = self.submitted_page()
        self.assertIn("「列印本筆訂購單」只印訂購單；「列印全部客戶簽署文件」會連個資同意書", page)


class PinButtonSpecTests(TestCase):
    """A-10：三處釘選鈕寫狀態「固定中／固定側欄」＋圖釘，不再出現「取消釘選」與實心主色。"""

    FILES = {
        "order": ("static/js/order-step-nav.js", "templates/sales/_order_step_nav.html", "static/css/order-steps.css", "order-nav__pin"),
        "side": ("static/js/side-nav.js", "templates/sales/_side_nav.html", "static/css/app.css", "side-nav__pin"),
        "model": ("static/js/vehicle-model-workspace.js", "templates/sales/_vehicle_model_workspace.html",
                  "static/css/vehicle-model-workspace.css", "model-nav__pin"),
    }

    def read(self, path):
        return (Path(settings.BASE_DIR) / path).read_text(encoding="utf-8")

    def test_scripts_write_state_not_action(self):
        for key, (script, _template, _css, _cls) in self.FILES.items():
            with self.subTest(key):
                source = self.read(script)
                self.assertNotIn("取消釘選", source)
                self.assertIn('"固定中"', source)
                self.assertIn('"固定側欄"', source)
                self.assertIn("[data-pin-label]", source)

    def test_templates_render_pin_icon_and_label(self):
        for key, (_script, template, _css, _cls) in self.FILES.items():
            with self.subTest(key):
                source = self.read(template)
                self.assertNotIn(">釘選<", source)
                self.assertIn('class="nav-pin__icon"', source)
                self.assertIn("<span data-pin-label>固定側欄</span>", source)

    def test_pressed_style_is_secondary(self):
        for key, (_script, _template, css, cls) in self.FILES.items():
            with self.subTest(key):
                source = self.read(css)
                rule = re.search(rf"\.{cls}\[aria-pressed=\"true\"\]\s*\{{([^}}]*)\}}", source)
                self.assertIsNotNone(rule)
                self.assertNotIn("var(--forest)", rule.group(1))
                self.assertNotIn("--on-accent", rule.group(1))
