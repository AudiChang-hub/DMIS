from io import BytesIO
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from openpyxl import load_workbook

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import LegacyImportBatch, OrderEvent, SalesOrder, Store
from sales.services.legacy_import import build_import_preview, confirm_import, file_sha256

from sales.services.order_workspace import mask_account
from sales.tests.test_legacy_import import workbook_bytes

FULL_ACCOUNT = "299540972331"
BANK = "中國信託基隆分行"


class MaskAccountTests(SimpleTestCase):
    def test_only_last_four_digits_are_visible(self):
        self.assertEqual(mask_account(FULL_ACCOUNT), "●●●●2331")
        self.assertEqual(mask_account("00113990812591"), "●●●●2591")  # 帳號長度不外洩
        self.assertEqual(mask_account("1234"), "●●●●")
        self.assertEqual(mask_account("12"), "●●●●")
        self.assertEqual(mask_account(""), "")
        self.assertEqual(mask_account(None), "")


class PayoutAccountVisibilityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.temp = TemporaryDirectory()
        override = override_settings(MEDIA_ROOT=self.temp.name)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(self.temp.cleanup)
        Store.objects.create(name="總店", code="MAIN")
        workbook = load_workbook(BytesIO(workbook_bytes()))
        sales = workbook["銷貨"]
        sales["BF4"], sales["BG4"] = FULL_ACCOUNT, BANK
        stream = BytesIO()
        workbook.save(stream)
        upload = SimpleUploadedFile("payout.xlsx", stream.getvalue())
        batch = LegacyImportBatch.objects.create(
            import_type="operations", source_file=upload, original_filename="payout.xlsx",
            file_sha256=file_sha256(upload), file_size=len(stream.getvalue()),
        )
        build_import_preview(batch)
        confirm_import(batch, "tester")
        self.order = SalesOrder.objects.get()
        self.assertEqual(self.order.operations.remittance_account, FULL_ACCOUNT)

    def make_user(self, name, **grants):
        user = get_user_model().objects.create_user(name, password="Test-Only-123")
        UserAccessState.objects.create(user=user, configured=True)
        for key, (view, operate) in grants.items():
            ScreenAccessGrant.objects.create(user=user, screen_key=key, view=view, operate=operate)
        return user

    def subsidy_page(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("order_detail", args=[self.order.pk]), {"tab": "subsidy"})

    def test_order_work_user_sees_bank_and_masked_account_read_only(self):
        user = self.make_user("worker", orders=(True, True), work=(True, True))
        response = self.subsidy_page(user)
        self.assertEqual(response.status_code, 200)
        # 撥款銀行與帳戶放在補助申請項目標題列右側（2026-10-22 T-82），沒有財務權限時唯讀。
        self.assertContains(response, "匯款帳戶")
        self.assertContains(response, BANK)
        # 1.62.4 起有訂單作業權限者直接看到完整帳號（使用者 2026-10-10）。
        self.assertContains(response, FULL_ACCOUNT)
        self.assertNotContains(response, "●●●●2331")
        self.assertNotContains(response, 'name="operations-remittance_account"')

    def test_reveal_returns_full_account_without_password_and_audits_each_view(self):
        # 2026-10-15 起只有店內人員使用：不再要求本人密碼，每次查看仍留下訂單紀錄。
        user = self.make_user("worker", orders=(True, True), work=(True, True))
        self.client.force_login(user)
        url = reverse("order_payout_reveal", args=[self.order.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        for _ in range(2):
            self.assertEqual(self.client.post(url).json(), {"ok": True, "value": FULL_ACCOUNT})
        events = OrderEvent.objects.filter(order=self.order, event_type="payout_account_viewed")
        self.assertEqual(events.count(), 2)
        self.assertEqual(events.first().actor_name, "worker")

    def test_finance_user_keeps_the_editable_form_not_the_read_only_block(self):
        user = self.make_user(
            "finance", orders=(True, True), work=(True, True), order_finance=(True, True),
        )
        response = self.subsidy_page(user)
        self.assertEqual(response.status_code, 200)
        # T-428：存摺封面旁有「撥款銀行與匯款帳戶」小標，改以唯讀區塊本身判斷。
        self.assertNotContains(response, "data-payout-summary")
        self.assertNotContains(response, "subsidy-payout is-readonly")
        self.assertContains(response, 'name="operations-remittance_account"')

    def test_user_without_order_work_cannot_see_or_reveal(self):
        user = self.make_user("viewer", orders=(True, False))
        response = self.subsidy_page(user)
        self.assertEqual(response.status_code, 200)
        # T-428：存摺封面旁只剩一行「由財務人員登記」說明，不出現任何撥款欄位或值。
        self.assertNotContains(response, "data-payout-summary")
        self.assertNotContains(response, "subsidy-payout")
        self.assertNotContains(response, BANK)
        self.assertNotContains(response, FULL_ACCOUNT)
        reveal = self.client.post(reverse("order_payout_reveal", args=[self.order.pk]))
        self.assertEqual(reveal.status_code, 403)
        self.assertFalse(OrderEvent.objects.filter(event_type="payout_account_viewed").exists())

    def test_work_user_with_view_only_cannot_reveal(self):
        user = self.make_user("looker", orders=(True, True), work=(True, False))
        self.client.force_login(user)
        response = self.client.post(reverse("order_payout_reveal", args=[self.order.pk]))
        self.assertEqual(response.status_code, 403)
        page = self.subsidy_page(user)
        self.assertNotContains(page, "data-payout-summary")
        self.assertNotContains(page, "subsidy-payout")
        self.assertNotContains(page, BANK)
