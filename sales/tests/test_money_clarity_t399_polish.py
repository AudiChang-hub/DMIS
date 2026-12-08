"""T-399 第 3 批收尾（使用者 2026-12-03 看過實作後決定的三項）。

1. 成立頁金額區列車主姓名：看得到這筆訂單的一般帳號才列，只有建單權限的接待帳號照舊不列。
2. 建單確認頁的總價口徑：牌險手填時總價照舊含牌險；留空由系統試算時，優惠前／後總價都不含牌險並註明「（牌險另計）」，
   和最上面的「金額」同一口徑，任兩個數字相減推不出試算牌險。只改顯示，送出後的訂單金額不變。
3. 套用「待收款」時，電腦表格狀態格已有「款項未結清 $X」紅標的單，不再重複列「客人未付／車行未付 $X」；
   撥款未入照常，手機卡片（沒有紅標）照舊列。
"""
import re
import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import SalesOrder
from sales.services.payment_summary import payment_summary
from sales.tests import test_order_intake as intake_fixtures
from sales.tests import test_order_lifecycle as lifecycle
from sales.tests import test_order_wizard
from sales.tests.test_order_wizard import MEDIA

OWNER = "測試車主"


def money(value):
    return f"{value:,.0f}"


class SubmittedOwnerTests(TestCase):
    setUp = intake_fixtures.OrderIntakeTests.setUp
    image = intake_fixtures.OrderIntakeTests.image
    complete_data = intake_fixtures.OrderIntakeTests.complete_data

    def submit_from_reception(self):
        data = self.complete_data()
        data.update(id_front=self.image("front.png"), id_back=self.image("back.png"))
        result = self.client.post(reverse("order_start"), data)
        self.assertEqual(result.status_code, 302, result.context and result.context["form"].errors)
        order = SalesOrder.objects.get()
        self.assertEqual(result.url, reverse("order_submitted", args=[order.pk]))
        self.assertEqual(order.owner_name, OWNER)
        return self.client.get(result.url)

    def money_block(self, response):
        """價款明細（T-467）下方的車主與車款資料。"""
        html = response.content.decode()
        self.assertIn("data-price-ledger", html)
        card = html.split('class="card reception-confirmation"', 1)[1]
        return card.split("<dl>", 1)[1].split("</dl>", 1)[0]

    def assert_owner_shown(self, user):
        self.client.force_login(user)
        receipt = self.submit_from_reception()
        self.assertTrue(receipt.context["show_owner"])
        self.assertIn(f"<dt>車主</dt><dd>{OWNER}</dd>", self.money_block(receipt))

    def test_general_staff_account_sees_owner_in_amounts(self):
        self.assert_owner_shown(self.clerk)  # 有訂單權限、只看自己的單的店內人員

    def test_admin_sees_owner_in_amounts(self):
        self.assert_owner_shown(self.root)

    def test_reception_only_account_does_not_see_owner(self):
        UserAccessState.objects.update_or_create(user=self.user, defaults={"configured": True})
        ScreenAccessGrant.objects.create(user=self.user, screen_key="order_intake", view=True, operate=True)
        self.client.force_login(self.user)
        receipt = self.submit_from_reception()
        self.assertFalse(receipt.context["show_owner"])
        self.assertNotContains(receipt, OWNER)
        self.assertNotContains(receipt, "<dt>車主</dt>", html=False)
        # 金額照舊列出。
        self.assertContains(receipt, "尾款")


@override_settings(MEDIA_ROOT=MEDIA)
class ConfirmTotalsPlateBasisTests(TestCase):
    setUp_wizard = test_order_wizard.OrderWizardTests.setUp
    image = test_order_wizard.OrderWizardTests.image
    complete_data = test_order_wizard.OrderWizardTests.complete_data
    post = test_order_wizard.OrderWizardTests.post
    draft = test_order_wizard.OrderWizardTests.draft
    walk_to = test_order_wizard.OrderWizardTests.walk_to

    DISCOUNT = dict(deposit_amount="5000", deposit_date="2026-12-03", deposit_method="cash",
                    intake_discount_mode="amount", intake_discount_amount="1800")

    def setUp(self):
        self.setUp_wizard()
        self.model.displacement_cc = 124
        self.model.save(update_fields=["displacement_cc"])
        self.admin = get_user_model().objects.create_superuser("t399-polish", password="test-only-123")
        self.client.force_login(self.admin)
        self.key = str(uuid.uuid4())

    def confirm_rows(self, draft):
        page = self.client.get(reverse("order_create"), {"draft": draft.pk, "step": "confirm"}).content.decode()
        summary = page.split("wizard-summary", 1)[1].split("</section>", 1)[0]
        rows = {re.sub(r"<[^>]+>", "", label): value for label, value in re.findall(r"<dt>(.*?)</dt><dd>(.*?)</dd>", summary)}
        return rows, summary

    @staticmethod
    def ledger(summary):
        """確認頁最上面的價款明細（T-467）：{項目: 金額文字}。"""
        from sales.tests.test_money_clarity_t399 import ledger_rows

        return {re.sub(r"[（(].*$", "", label) if kind == "due" else label: value
                for kind, label, value in ledger_rows(summary)}

    @staticmethod
    def yuan(text):
        return Decimal(re.search(r"[\d,]+", text).group().replace(",", ""))

    def submit(self, draft, **changes):
        self.post("confirm", action="submit", draft=draft, **changes)
        return SalesOrder.objects.get()

    def test_system_plate_totals_exclude_plate_and_match_amounts(self):
        from sales.services.order_contract_pdf import contract_payment_amounts

        changes = dict(plate_insurance_fee="", **self.DISCOUNT)
        draft = self.walk_to("confirm", **changes)
        rows, summary = self.confirm_rows(draft)
        self.assertIn('優惠前總價<span class="wizard-summary__note">（牌險另計）</span>', summary)
        before = self.yuan(rows["優惠前總價（牌險另計）"])
        after = self.yuan(rows["優惠後總價（牌險另計）"])
        # T-467：最上面改成價款明細，「總價」列不加註，牌險另計註在牌險費與尾款。
        ledger = self.ledger(summary)
        total = self.yuan(ledger["總價"])
        self.assertEqual(ledger["牌險費"], "另計")
        self.assertEqual(self.yuan(ledger["費用合計"]), before)
        self.assertEqual(self.yuan(ledger["已核准優惠"]), Decimal("1800"))
        self.assertEqual(before - after, Decimal("1800"))
        self.assertEqual(after, total)  # 優惠後總價與最上面的總價同一口徑，相減為 0

        order = self.submit(draft, **changes)
        self.assertTrue(order.plate_insurance_auto)
        plate = contract_payment_amounts(order)["hidden_plate"]
        self.assertGreater(plate, 0)
        # 送出後的訂單金額不變（仍含試算牌險）；畫面只是扣掉不顯示的牌險。
        self.assertEqual(order.pre_discount_total, before + plate)
        self.assertEqual(order.approved_discount_amount, Decimal("1800"))
        # 畫面上任兩個金額相減都不等於試算牌險。
        values = {self.yuan(value) for label, value in rows.items() if re.search(r"\d", value) and "元" in value}
        values |= {self.yuan(value) for value in ledger.values() if re.search(r"\d", value)}
        self.assertFalse({a - b for a in values for b in values} & {plate})
        self.assertNotIn(f"{money(plate)} 元", summary)

    def test_typed_plate_totals_include_plate(self):
        changes = dict(plate_insurance_fee="1200", **self.DISCOUNT)
        draft = self.walk_to("confirm", **changes)
        rows, summary = self.confirm_rows(draft)
        self.assertNotIn("牌險另計", summary)
        before, after = self.yuan(rows["優惠前總價"]), self.yuan(rows["優惠後總價"])
        ledger = self.ledger(summary)
        self.assertEqual(after, self.yuan(ledger["總價"]))
        self.assertEqual(before, self.yuan(ledger["費用合計"]))
        order = self.submit(draft, **changes)
        self.assertFalse(order.plate_insurance_auto)
        self.assertEqual(order.plate_insurance_fee, Decimal("1200"))
        self.assertEqual(order.pre_discount_total, before)
        self.assertEqual(before - after, order.approved_discount_amount)


class OutstandingNoDuplicateTests(TestCase):
    setUp_lifecycle = lifecycle.OrderLifecycleTests.setUp
    make_order = lifecycle.OrderLifecycleTests.make_order

    def setUp(self):
        self.setUp_lifecycle()
        self.admin = get_user_model().objects.create_superuser("t399-polish-list", password="test-only-123")
        self.client.force_login(self.admin)

    def order(self, **kwargs):
        order, _vehicle = self.make_order(**kwargs)
        return SalesOrder.objects.get(pk=order.pk)

    def deliver(self, order):
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.DELIVERED_DOCS_PENDING)
        return SalesOrder.objects.get(pk=order.pk)

    def listing(self, **params):
        response = self.client.get(reverse("order_list"), {"tab": "all", **params})
        self.assertEqual(response.status_code, 200)
        return response

    def table_cell(self, html, order):
        row = html.split(f'href="{reverse("order_detail", args=[order.pk])}"', 1)[1].split("</tr>", 1)[0]
        return row

    def card(self, html, order):
        cards = html.split("</tbody></table>", 1)[1]
        return cards.split(order.number, 1)[1].split("order-row-status", 1)[1].split("</span>\n", 1)[0]

    def assert_badge_only_in_table(self, dealer, label):
        order = self.deliver(self.order(dealer=dealer))
        due = payment_summary(order)["customer_due"]
        self.assertGreater(due, 0)
        html = self.listing(risk="outstanding").content.decode()
        row = self.table_cell(html, order)
        self.assertIn(f'<small class="order-unsettled">款項未結清 ${money(due)}</small>', row)
        self.assertNotIn(f"{label} <b>", row)
        # 手機卡片沒有紅標，照舊列未付金額。
        self.assertIn(f"{label} <b>${money(due)}</b>", self.card(html, order))
        self.assertEqual(html.count(f"{label} <b>${money(due)}</b>"), 1)

    def test_delivered_unsettled_store_order_shows_red_badge_only(self):
        self.assert_badge_only_in_table(False, "客人未付")

    def test_delivered_unsettled_dealer_order_shows_red_badge_only(self):
        self.assert_badge_only_in_table(True, "車行未付")

    def test_not_delivered_still_shows_unpaid_in_table(self):
        order = self.order()
        due = payment_summary(order)["customer_due"]
        html = self.listing(risk="outstanding").content.decode()
        self.assertIn(f'<small class="order-outstanding">客人未付 <b>${money(due)}</b></small>', self.table_cell(html, order))
        self.assertNotIn("order-unsettled", self.table_cell(html, order))

    def test_payout_line_kept_when_customer_line_hidden(self):
        from sales.services import order_list_outstanding

        order = self.deliver(self.order())
        original = order_list_outstanding.outstanding_lines

        def with_payout(target, summary):
            return original(target, {**summary, "lender_due": Decimal("69920")})

        from unittest import mock
        with mock.patch.object(order_list_outstanding, "outstanding_lines", with_payout):
            html = self.listing(risk="outstanding").content.decode()
        row = self.table_cell(html, order)
        self.assertIn("撥款未入 <b>$69,920</b>", row)
        self.assertNotIn("客人未付 <b>", row)
        self.assertIn("款項未結清", row)

    def test_other_pages_keep_red_badge(self):
        order = self.deliver(self.order())
        due = payment_summary(order)["customer_due"]
        html = self.listing().content.decode()
        self.assertIn(f'<small class="order-unsettled">款項未結清 ${money(due)}</small>', self.table_cell(html, order))
        self.assertNotIn('class="order-outstanding"', html)
