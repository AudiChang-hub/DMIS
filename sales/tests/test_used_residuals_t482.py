"""T-482 中古車單第三輪殘留（使用者 2026-12-09 決定 Q1=A、Q2=B、Q3 使用者自己改、Q4、Q5 照建議、Q6 不改）。

R1  狀態：中古車還沒確認車輛資料叫「待確認車輛資料」；跨訂單篩選、營運總表、匯出照舊「待配車」。
R2  沒有庫存車的中古車第 4 步叫「車輛資料」；R12、R13 兩句跟著寫「「車輛資料」步驟」。
R3  取消流程「已確認的車輛資料會一併撤回」；R4 撤銷取消確認窗「要重新確認車輛資料」。
R5  收支副標與圖例；R6 收支列「過戶規費收入／支出」、選號支出提示；R7 訂車步驟「過戶規費與強制險」。
R8  列印與簽署文件說明「未上傳不影響過戶與交付」（新 site_text 鍵，原鍵不動）。
R9  系統建立的中古車：頁首小卡改「訂單來源」，不出現台數與傭金歸屬選單；匯入的中古車照舊。
R10 過戶步驟金額區的無障礙標籤。
R11 系統建立的中古車強制險傭金預設 0、人工填才有；新車照舊 145／215，匯入單不受影響。
O1–O8 訂單總覽：確認車輛資料時間、選號與過戶、過戶日期、過戶完成、摘要「已過戶」、中古車號碼。
每段都對照新車原文字。
"""
import hashlib
import re
from decimal import Decimal

from django.urls import reverse

from sales.forms import SalesOrderForm
from sales.models import OrderOperationsProfile, SalesOrder
from sales.services import operations_cockpit
from sales.services.deposit_step import confirm_intake_deposit
from sales.services.incentive_rule import compulsory_insurance_commission
from sales.services.operations_sync import sync_order_operations
from sales.services.order_filters import STATUS_OPTION_GROUPS
from sales.services.order_steps import build_order_steps
from sales.services.site_copy import catalog
from sales.services.used_vehicle import confirm_used_vehicle
from sales.tests.test_used_residuals_t481 import T481Base
from sales.tests.test_used_transaction_t443 import REGULAR, TODAY, USED, mark_imported


def hero(page):
    return re.search(r'<div class="hero-row compact-hero detail-hero.*?</ul>', page, re.S).group(0)


class T482Base(T481Base):
    def overview(self, order):
        return self.client.get(reverse("order_overview", args=[order.pk])).content.decode()

    def confirmed_used(self, identifier="ABC-7654321"):
        order = self.create_used()
        confirm_used_vehicle(order.pk, identifier=identifier, actor_name="測試")
        return SalesOrder.objects.get(pk=order.pk)

    def old_used_with_stock(self):
        order = self.make_order(REGULAR)
        order.allocate(self.stock_vehicle(order))
        SalesOrder.objects.filter(pk=order.pk).update(transaction_type=USED)
        return SalesOrder.objects.get(pk=order.pk)

    def refund_pending(self, order):
        confirm_intake_deposit(order, "測試")
        order = SalesOrder.objects.get(pk=order.pk)
        order.request_cancellation("測試", "")
        order = SalesOrder.objects.get(pk=order.pk)
        self.assertEqual(order.status, SalesOrder.Status.CANCEL_REFUND_PENDING)
        return order


class StatusAndStepNameTests(T482Base):
    def test_used_waiting_for_vehicle_data(self):
        order = self.create_used()
        self.assertEqual(order.status, SalesOrder.Status.ALLOCATION_PENDING)
        self.assertEqual(order.status_label, "待確認車輛資料")
        self.assertEqual(order.display_status, "待確認車輛資料")
        page = self.page(order, "allocation")
        self.assertIn('id="order-status-pill" data-inplace-region>待確認車輛資料</span>', page)
        self.assertIn("data-compact-status>待確認車輛資料</span>", page)
        self.assertNotIn(">待配車<", page)

    def test_regular_and_cross_order_names_unchanged(self):
        order = self.make_order(REGULAR)
        self.assertEqual(order.status_label, "待配車")
        self.assertIn('data-inplace-region>待配車</span>', self.page(order, "allocation"))
        self.create_used()
        self.assertEqual(SalesOrder(status="allocation_pending").get_status_display(), "待配車")
        self.assertIn(("allocation_pending", "待配車"), [c for _group, choices in STATUS_OPTION_GROUPS for c in choices])
        self.assertEqual(operations_cockpit.STAGE_LABELS["allocation_pending"], "待配車")

    def test_step_four_is_vehicle_data_for_used_without_stock(self):
        used = self.create_used()
        self.assertEqual(build_order_steps(used)["steps"]["allocation"]["title"], "車輛資料")
        self.assertIn('order-step-tab__label">車輛資料<', self.page(used, "allocation"))
        for order in (self.make_order(REGULAR), self.old_used_with_stock()):
            with self.subTest(order=order.transaction_type):
                self.assertEqual(build_order_steps(order)["steps"]["allocation"]["title"], "配車")
                page = self.page(order, "allocation")
                self.assertIn('order-step-tab__label">配車<', page)
                self.assertNotIn('order-step-tab__label">車輛資料<', page)

    def test_vehicle_data_step_sentences(self):
        form = SalesOrderForm(data=self.used_data())
        self.assertEqual(form.fields["used_vehicle_identifier"].help_text, "選填；「車輛資料」步驟確認時也可以填。")
        used_form = SalesOrderForm(instance=self.create_used())
        self.assertEqual(used_form.fields["used_vehicle_identifier"].help_text, "選填；「車輛資料」步驟確認時也可以填。")
        # 既有的新車訂單頁：這欄在收起來的中古車區塊，維持原文（新車頁面逐字不變）。
        regular_form = SalesOrderForm(instance=self.make_order(REGULAR))
        self.assertEqual(regular_form.fields["used_vehicle_identifier"].help_text, "選填；配車步驟確認車輛資料時也可以填。")
        page = self.page(self.create_used(), "registration")
        self.assertIn("請先在「車輛資料」步驟按「確認車輛資料」。", page)
        self.assertNotIn("配車步驟", page)


class CancellationWordingTests(T482Base):
    USED_NOTICE = "登記取消後，已確認的車輛資料會一併撤回；"
    REGULAR_NOTICE = "登記取消後，已配車輛會解除預留；"

    def test_cancel_notice(self):
        used_page = self.page(self.confirmed_used(), "closing")
        regular_page = self.page(self.make_order(REGULAR), "closing")
        self.assertIn(self.USED_NOTICE, used_page)
        self.assertNotIn(self.REGULAR_NOTICE, used_page)
        self.assertIn(self.REGULAR_NOTICE, regular_page)
        self.assertNotIn(self.USED_NOTICE, regular_page)

    def test_withdraw_confirmation(self):
        used_page = self.page(self.refund_pending(self.used_order()), "closing")
        regular_page = self.page(self.refund_pending(self.regular_order()), "closing")
        self.assertIn("<dt>撤銷後</dt><dd>訂單回到待處理；要重新確認車輛資料</dd>", used_page)
        self.assertNotIn("原配車已釋回", used_page)
        self.assertIn("<dt>撤銷後</dt><dd>訂單回到待處理；原配車已釋回，要重新配車</dd>", regular_page)


class FinanceWordingTests(T482Base):
    def test_captions_legend_and_rows(self):
        used = self.page(self.used_ready(), "finance")
        regular = self.page(self.regular_ready(), "finance")
        pairs = (
            ("<small>撥款、過戶與手續費收入，以及獎勵與補助</small>", "<small>撥款、領牌與手續費收入，以及原廠獎勵與補助</small>"),
            ("<small>車輛成本、過戶規費、傭金與其他支出</small>", "<small>車輛成本、領牌規費、傭金與其他支出</small>"),
            ("由訂單、主檔或過戶資料自動計算", "由訂單、主檔或領牌資料自動計算"),
            ("<span>過戶規費收入</span>", "<span>領牌稅金收入</span>"),
            ("<span>過戶規費支出</span>", "<span>領牌稅金支出</span>"),
            ("監理站 1,000 元；請代辦人員過戶時改成實際支出", "監理站 1,000 元；請代辦人員領牌時改成實際支出"),
        )
        for used_text, regular_text in pairs:
            with self.subTest(text=regular_text):
                self.assertIn(used_text, used)
                self.assertNotIn(regular_text, used)
                self.assertIn(regular_text, regular)
                self.assertNotIn(used_text, regular)

    def test_fee_card_title(self):
        used = self.page(self.create_used(), "order")
        regular = self.page(self.make_order(REGULAR), "order")
        self.assertIn("<summary>過戶規費與強制險</summary>", used)
        self.assertNotIn("<summary>領牌規費與強制險</summary>", used)
        self.assertIn("<summary>領牌規費與強制險</summary>", regular)

    def test_plate_preference_wording_kept(self):
        # Q6：選號選項與備註欄名不改。
        self.assertEqual(SalesOrder.PlateChoice.PREFERENCE.label, "一般領牌偏好")
        self.assertEqual(SalesOrder._meta.get_field("plate_preference_note").verbose_name, "領牌偏好備註")


class SigningNoteAndAriaTests(T482Base):
    USED = "上傳已簽署或掃描的訂購合約；未上傳不影響過戶與交付。"
    REGULAR = "上傳已簽署或掃描的訂購合約；未上傳不影響配車與交付。"

    def test_signing_note(self):
        used = self.page(self.create_used(), "documents")
        regular = self.page(self.make_order(REGULAR), "documents")
        self.assertIn(f"<p>{self.USED}</p>", used)
        self.assertNotIn(self.REGULAR, used)
        self.assertIn(f"<p>{self.REGULAR}</p>", regular)
        key = "order_detail." + hashlib.sha256(self.USED.encode()).hexdigest()[:12]
        self.assertEqual(key, "order_detail.64d2720c0edf")
        self.assertEqual(catalog()[key]["default"], self.USED)
        self.assertEqual(catalog()["order_detail.8f7144ef61f6"]["default"], self.REGULAR)

    def test_registration_figures_aria_label(self):
        used = self.page(self.used_ready(), "registration")
        regular = self.page(self.regular_ready(), "registration")
        self.assertIn('aria-label="過戶帶入的成本、獎勵與撥款"', used)
        self.assertIn('aria-label="領牌帶入的成本、獎勵與撥款"', regular)


class AttributionCardTests(T482Base):
    def test_system_used_order_shows_source_card(self):
        page = self.page(self.confirmed_used(), "allocation")
        card = re.search(r'<section class="commission-attribution".*?</section>\s*</div>\s*</details>', page, re.S).group(0)
        self.assertIn('<span class="commission-attribution__label">訂單來源</span>', card)
        self.assertIn("中古車不列台數與傭金歸屬", card)
        self.assertIn("變更來源", card)
        self.assertNotIn("這台目前算給", card)
        self.assertNotIn("依原領牌期間計算", card)
        self.assertNotIn("調整台數與傭金歸屬", page)
        self.assertNotIn('name="attribution-commission_recipient"', page)
        self.assertIn('name="source_type"', card)  # 訂單來源與承辦人員仍可改
        self.assertIn('name="source"', card)
        self.assertIn("<small>訂單來源</small>", page)  # 手機精簡列
        self.assertIn("data-compact-change>變更來源</button>", page)

    def test_regular_and_imported_used_keep_attribution(self):
        imported = mark_imported(self.confirmed_used(), "t482-attribution")
        for order in (self.make_order(REGULAR), imported):
            with self.subTest(order=order.transaction_type):
                page = self.page(order, "allocation")
                self.assertIn('<span class="commission-attribution__label">這台目前算給</span>', page)
                self.assertIn("依原領牌期間計算", page)
                self.assertIn("調整台數與傭金歸屬", page)
                self.assertIn("data-compact-change>變更車行</button>", page)
                self.assertNotIn("中古車不列台數與傭金歸屬", page)


class InsuranceCommissionTests(T482Base):
    def profile_of(self, order):
        sync_order_operations(order.pk)
        return OrderOperationsProfile.objects.get(order_id=order.pk)

    def test_system_used_order_defaults_to_zero(self):
        order = self.create_used(compulsory_insurance_period="1")
        self.assertEqual(compulsory_insurance_commission(order), Decimal("0"))
        self.assertEqual(self.profile_of(order).insurance_commission, Decimal("0"))
        SalesOrder.objects.filter(pk=order.pk).update(compulsory_insurance_period=2)
        self.assertEqual(self.profile_of(SalesOrder.objects.get(pk=order.pk)).insurance_commission, Decimal("0"))

    def test_manual_value_is_kept(self):
        order = self.create_used()
        OrderOperationsProfile.objects.filter(order=order).update(
            insurance_commission=Decimal("300"), manual_financial_fields=["insurance_commission"])
        self.assertEqual(self.profile_of(order).insurance_commission, Decimal("300"))

    def test_zero_survives_transfer_lock(self):
        order = self.finished(self.used_ready())
        profile = OrderOperationsProfile.objects.get(order=order)
        self.assertIsNotNone(profile.incentive_locked_at)
        self.assertEqual(profile.insurance_commission, Decimal("0"))

    def test_regular_orders_still_get_145_and_215(self):
        for period, amount in ((1, Decimal("145")), (2, Decimal("215"))):
            with self.subTest(period=period):
                order = self.make_order(REGULAR, compulsory_insurance_period=period)
                self.assertEqual(compulsory_insurance_commission(order), amount)
                self.assertEqual(self.profile_of(order).insurance_commission, amount)

    def test_imported_used_order_rule_unchanged(self):
        order = mark_imported(self.create_used(compulsory_insurance_period="1"), "t482-insurance")
        self.assertFalse(order.applies_used_vehicle_rules)
        self.assertEqual(compulsory_insurance_commission(order), Decimal("145"))
        self.assertEqual(self.profile_of(order).insurance_commission, Decimal("145"))

    def test_finance_hint_matches_the_rule(self):
        page = self.page(self.used_ready(), "finance")
        self.assertIn("獎勵與補助<small>中古車沒有原廠獎勵活動；強制險傭金不自動帶入，有代辦強制險再填</small>", page)
        self.assertNotIn("強制險傭金照強制險年期帶入", page)


class OverviewTests(T482Base):
    def test_used_overview_says_transfer(self):
        unconfirmed = self.overview(self.create_used())
        self.assertIn(" · 待確認車輛資料</p>", unconfirmed)
        order = self.finished(self.used_ready())
        SalesOrder.objects.filter(pk=order.pk).update(used_vehicle_identifier="ABC-7654321")
        page = self.overview(SalesOrder.objects.get(pk=order.pk))
        for text in ('<h3 id="overview-registration-title">選號與過戶</h3>', 'data-label="確認車輛資料時間"',
                     'data-label="實際過戶日期"', 'data-label="過戶完成"', "<span>過戶</span>",
                     f"已過戶 {TODAY:%Y/%m/%d}", 'data-label="引擎號碼" data-copy="ABC-7654321"'):
            with self.subTest(text=text):
                self.assertIn(text, page)
        for text in ("選號與領牌", 'data-label="配車時間"', "實際領牌日期", 'data-label="領牌完成"', "已領牌 "):
            with self.subTest(absent=text):
                self.assertNotIn(text, page)
        self.assertIn('data-label="領牌偏好備註"', page)  # Q6 不改

    def test_used_planned_transfer_date(self):
        order = self.used_ready()
        self.assertIn('data-label="預計過戶日期"', self.overview(order))

    def test_regular_overview_unchanged(self):
        order = self.finished(self.regular_ready())
        page = self.overview(order)
        for text in ('<h3 id="overview-registration-title">選號與領牌</h3>', 'data-label="配車時間"',
                     'data-label="實際領牌日期"', 'data-label="領牌完成"', "<span>領牌</span>", f"已領牌 {TODAY:%Y/%m/%d}",
                     'data-label="引擎號碼" data-copy="ENG-T464W"'):
            with self.subTest(text=text):
                self.assertIn(text, page)
        for text in ("選號與過戶", "確認車輛資料時間", "過戶"):
            with self.subTest(absent=text):
                self.assertNotIn(text, page)
