"""T-397 A-02：沒有「下單金額調整」權限的帳號建分期單，第 6 步試算讀到的開辦費要是方案金額，不能是空的（當成 0）。"""
import re

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.access.registry import SCREENS
from sales.models import InstallmentCompany, InstallmentPlanOption, InstallmentPlanVersion, OrderDraft
from sales.tests import test_order_intake as fixtures


class IntakeInstallmentFeeTests(TestCase):
    setUp_base = fixtures.OrderIntakeTests.setUp
    image = fixtures.OrderIntakeTests.image
    complete_data = fixtures.OrderIntakeTests.complete_data

    def setUp(self):
        self.setUp_base()
        company = InstallmentCompany.objects.create(name="示範融資")
        version = InstallmentPlanVersion.objects.create(vehicle_model=self.model, effective_from=timezone.localdate())
        InstallmentPlanOption.objects.create(version=version, company=company, periods=24,
                                             monthly_amount=3500, opening_fee=1500)

    def full_sales_user(self):
        """正式業務帳號的設定：業務全開（admin 專用的畫面除外）。"""
        user = get_user_model().objects.create_user("sales.full", password="test-only")
        UserAccessState.objects.create(user=user, configured=True)
        for screen in SCREENS:
            if screen.ceiling == "superuser":
                continue
            ScreenAccessGrant.objects.create(user=user, screen_key=screen.key, view=True,
                                             operate=screen.operate, export=screen.export)
        return user

    def deposit_step_fee(self, user, **posted):
        """模擬瀏覽器：選分期方案後存草稿，再打開精靈看開辦費欄位的值（第 6 步試算從這裡讀）。"""
        self.client.force_login(user)
        data = self.complete_data()
        data.update(payment_type="installment", installment_company="示範融資", installment_periods="24",
                    deposit_amount="3000")
        # 停用的欄位瀏覽器不會送出；有調價權限時前端選方案會把金額填進欄位。
        data.pop("installment_monthly")
        data.pop("installment_opening_fee")
        data.update(posted)
        response = self.client.post(reverse("intake_draft_save"), data)
        self.assertEqual(response.status_code, 200)
        draft = OrderDraft.objects.get(created_by=user.username)
        page = self.client.get(reverse("order_start"), {"draft": draft.pk})
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        tag = re.search(r'<input[^>]*id="id_installment_opening_fee"[^>]*>', html)
        self.assertIsNotNone(tag, "頁面上要有開辦費欄位供第 6 步試算")
        value = re.search(r'value="([^"]*)"', tag.group(0))
        return value.group(1) if value else ""

    def test_full_sales_account_sees_plan_opening_fee(self):
        fee = self.deposit_step_fee(self.full_sales_user(), installment_monthly="3500", installment_opening_fee="1500")
        self.assertEqual(fee, "1500")

    def test_account_without_pricing_still_sees_plan_opening_fee(self):
        # clerk：只有建立訂單與訂單畫面，沒有下單金額調整與財務權限。
        self.assertEqual(self.deposit_step_fee(self.clerk), "1500")
