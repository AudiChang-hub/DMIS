"""T-428 追加：新舊車主不同人時的銀行帳號（使用者 2026-12-04 選 B，選填）。

- 多一組舊車主銀行與帳號 `old_owner_bank_name`／`old_owner_remittance_account`，放在舊車主存摺封面右邊。
  完全選填：不提醒、不列缺件或列印清單、不擋步驟，空白也不出現警示。
- 不同人時既有那組撥款帳戶搬到新車主存摺封面右邊，小標加「（新車主）」；同一人、沒汰舊照舊。
- 權限照既有那組：財務可改、作業人員唯讀、都沒有只放說明；匯出要 payout_account 並留查看紀錄。
- 退稅同意書、舊 Excel 匯入、搜尋都不改。
示範資料都是假的。
"""
import re
from pathlib import Path

from django.urls import reverse

from sales.forms import OrderOperationsForm
from sales.models import OrderEvent, OrderExportRecord, OrderOperationsProfile
from sales.order_exchange import columns as cols
from sales.tests.test_subsidy_doc_layout_t428 import PermissionLayoutTests, T428Helpers
from sales.tests.order_form_page import order_form_text

OLD_BANK = "舊車示範銀行"
OLD_ACCOUNT = "000000000222"


class OldOwnerBankHelpers(T428Helpers):
    def trade_in_order(self, *, different, trade_in=True, old_bank=True):
        order = super().trade_in_order(different=different, trade_in=trade_in)
        if old_bank:
            OrderOperationsProfile.objects.filter(order=order).update(
                old_owner_bank_name=OLD_BANK, old_owner_remittance_account=OLD_ACCOUNT)
        return order

    def tag(self, html, name):
        return re.search(rf'<input[^>]*name="{name}"[^>]*>', html).group(0)


class ModelAndFormTests(OldOwnerBankHelpers):
    def test_fields_are_expand_only_and_optional(self):
        for name in ("old_owner_bank_name", "old_owner_remittance_account"):
            field = OrderOperationsProfile._meta.get_field(name)
            self.assertTrue(field.blank, name)
            self.assertEqual(field.default, "", name)
            self.assertEqual(field.db_default, "", name)
            self.assertEqual(field.max_length, 120, name)

    def test_fields_belong_to_subsidy_section_only(self):
        self.assertIn("old_owner_bank_name", OrderOperationsForm.SUBSIDY_SECTION_FIELDS)
        self.assertIn("old_owner_remittance_account", OrderOperationsForm.SUBSIDY_SECTION_FIELDS)
        order = self.trade_in_order(different=True)
        profile = order.operations
        self.assertIn("old_owner_bank_name", OrderOperationsForm(instance=profile, section="subsidy").fields)
        for section in ("finance", "standalone", "old_vehicle", "fulfillment"):
            fields = OrderOperationsForm(instance=profile, section=section).fields
            self.assertNotIn("old_owner_bank_name", fields, section)
            self.assertNotIn("old_owner_remittance_account", fields, section)
            self.assertFalse(fields.get("old_owner_bank_name") and fields["old_owner_bank_name"].required)

    def post_subsidy(self, order, **values):
        profile = order.operations
        profile.refresh_from_db()
        data = {"_section": "subsidy", "operations-financial_revision": profile.updated_at.isoformat(),
                "operations-bank_name": "示範銀行測試分行", "operations-remittance_account": "000000000111"}
        data.update({f"operations-{key}": value for key, value in values.items()})
        return self.client.post(reverse("order_operations", args=[order.pk]), data, HTTP_X_ORDER_WORKSPACE="1")

    def test_old_owner_bank_autosaves_with_subsidy_section(self):
        self.login_admin()
        order = self.trade_in_order(different=True, old_bank=False)
        response = self.post_subsidy(order, old_owner_bank_name="另一家示範銀行", old_owner_remittance_account="000000000333")
        self.assertEqual(response.status_code, 200, response.content)
        profile = OrderOperationsProfile.objects.get(order=order)
        self.assertEqual((profile.old_owner_bank_name, profile.old_owner_remittance_account), ("另一家示範銀行", "000000000333"))
        self.assertEqual((profile.bank_name, profile.remittance_account), ("示範銀行測試分行", "000000000111"))

    def test_blank_is_accepted(self):
        self.login_admin()
        order = self.trade_in_order(different=True)
        response = self.post_subsidy(order, old_owner_bank_name="", old_owner_remittance_account="")
        self.assertEqual(response.status_code, 200, response.content)
        profile = OrderOperationsProfile.objects.get(order=order)
        self.assertEqual((profile.old_owner_bank_name, profile.old_owner_remittance_account), ("", ""))

    def test_save_without_the_new_fields_keeps_them(self):
        # 畫面上沒有這組欄位（沒有汰舊，或部署切換期間的舊版頁面）時送出，不可把已存的舊車主帳號清空。
        self.login_admin()
        order = self.trade_in_order(different=True)
        response = self.post_subsidy(order)
        self.assertEqual(response.status_code, 200, response.content)
        profile = OrderOperationsProfile.objects.get(order=order)
        self.assertEqual((profile.old_owner_bank_name, profile.old_owner_remittance_account), (OLD_BANK, OLD_ACCOUNT))


class DifferentOwnerBankLayoutTests(OldOwnerBankHelpers):
    def test_old_owner_bank_beside_old_bankbook_and_payout_beside_new_bankbook(self):
        self.login_admin()
        html = self.page(self.trade_in_order(different=True))
        old = self.pair(html, "old_owner_bankbook")
        self.assertIn("舊車主銀行與帳號", old)
        self.assertIn('name="operations-old_owner_bank_name"', old)
        self.assertIn('name="operations-old_owner_remittance_account"', old)
        self.assertNotIn('name="operations-bank_name"', old)
        self.assertNotRegex(old, r"data-old-owner-bank[^>]*hidden")
        new = self.pair(html, "new_owner_bankbook")
        self.assertRegex(new, r"撥款銀行與匯款帳戶<span data-payout-owner-suffix>（新車主）</span>")
        self.assertIn('name="operations-bank_name"', new)
        self.assertIn('name="operations-remittance_account"', new)
        self.assertNotIn("撥款帳戶登記在上一列", order_form_text(html))
        self.assertIn("新車主存摺封面</strong>", new)
        for name in ("operations-old_owner_bank_name", "operations-old_owner_remittance_account",
                     "operations-bank_name", "operations-remittance_account"):
            self.assertEqual(html.count(f'name="{name}"'), 1, name)
            tag = self.tag(html, name)
            self.assertIn('form="ops-subsidy-form"', tag, name)
            self.assertNotIn("required", tag, name)

    def test_values_shown_in_their_own_rows(self):
        self.login_admin()
        html = self.page(self.trade_in_order(different=True))
        self.assertIn(f'value="{OLD_BANK}"', self.tag(html, "operations-old_owner_bank_name"))
        self.assertIn(f'value="{OLD_ACCOUNT}"', self.tag(html, "operations-old_owner_remittance_account"))
        self.assertIn('value="000000000111"', self.tag(html, "operations-remittance_account"))

    def test_blank_old_owner_bank_has_no_warning(self):
        self.login_admin()
        html = self.page(self.trade_in_order(different=True, old_bank=False))
        old = self.pair(html, "old_owner_bankbook")
        for warning in ("尚未登記", "is-missing", "is-warning", "warning", "需補", "缺件", "未填寫"):
            self.assertNotIn(warning, old)


class SameOwnerAndNoTradeInTests(OldOwnerBankHelpers):
    def test_same_owner_keeps_payout_beside_merged_bankbook(self):
        self.login_admin()
        html = self.page(self.trade_in_order(different=False))
        old = self.pair(html, "old_owner_bankbook")
        self.assertIn('name="operations-bank_name"', old)
        self.assertRegex(old, r"撥款銀行與匯款帳戶<span data-payout-owner-suffix hidden>（新車主）</span>")
        # 舊車主那組先收起，打勾「不同人」時立刻出現，不用等存好。
        self.assertRegex(old, r"data-old-owner-bank hidden")
        self.assertNotIn('name="operations-bank_name"', self.pair(html, "new_owner_bankbook"))
        self.assertEqual(html.count('name="operations-bank_name"'), 1)
        self.assertEqual(html.count('name="operations-old_owner_bank_name"'), 1)

    def test_no_trade_in_unchanged(self):
        self.login_admin()
        html = self.page(self.trade_in_order(different=False, trade_in=False))
        self.assertNotIn("old_owner_bank_name", order_form_text(html))
        self.assertNotIn("old_owner_remittance_account", order_form_text(html))
        self.assertNotIn("（新車主）", order_form_text(html))
        self.assertNotIn("data-payout-owner-suffix", order_form_text(html))
        new = self.pair(html, "new_owner_bankbook")
        self.assertIn('name="operations-bank_name"', new)
        self.assertIn("新車主存摺封面（選填）", new)

    def test_toggle_script_moves_payout_without_waiting_for_save(self):
        script = Path("static/js/subsidy-items.js").read_text(encoding="utf-8")
        self.assertIn("[data-tradein-payout]", script)
        self.assertIn("[data-payout-owner-suffix]", script)
        self.assertIn("[data-old-owner-bank]", script)


class OldOwnerBankPermissionTests(OldOwnerBankHelpers):
    make_user = PermissionLayoutTests.make_user
    worker_page = PermissionLayoutTests.worker_page

    def test_order_worker_sees_both_read_only(self):
        order = self.trade_in_order(different=True)
        html = self.worker_page(order, orders=(True, True), work=(True, True))
        old = self.pair(html, "old_owner_bankbook")
        self.assertIn("舊車主銀行與帳號", old)
        self.assertIn(OLD_BANK, old)
        self.assertIn(OLD_ACCOUNT, old)
        self.assertIn('class="subsidy-payout subsidy-payout--old-owner is-readonly"', old)
        new = self.pair(html, "new_owner_bankbook")
        self.assertIn("000000000111", new)
        self.assertIn('class="subsidy-payout is-readonly"', new)
        self.assertNotIn('name="operations-old_owner_bank_name"', html)
        self.assertNotIn('name="operations-bank_name"', html)

    def test_order_worker_blank_old_owner_bank_is_neutral(self):
        order = self.trade_in_order(different=True, old_bank=False)
        html = self.worker_page(order, orders=(True, True), work=(True, True))
        old = self.pair(html, "old_owner_bankbook")
        self.assertIn("舊車主銀行與帳號", old)
        self.assertNotIn("尚未登記", old)

    def test_no_permission_shows_note_only(self):
        order = self.trade_in_order(different=True)
        html = self.worker_page(order, orders=(True, True))
        self.assertIn("舊車主銀行與帳號由財務人員登記。", self.pair(html, "old_owner_bankbook"))
        self.assertIn("撥款銀行與匯款帳戶由財務人員登記。", self.pair(html, "new_owner_bankbook"))
        self.assertNotIn(OLD_BANK, html)
        self.assertNotIn(OLD_ACCOUNT, html)


class ExportTests(OldOwnerBankHelpers):
    def test_columns_need_payout_permission(self):
        by_key = {column.key: column for column in cols.COLUMNS}
        for key, label in (("old_owner_bank_name", "舊車主銀行"), ("old_owner_remittance_account", "舊車主匯款帳戶")):
            column = by_key[key]
            self.assertEqual((column.label, column.group, column.permission, column.editable), (label, "pii", "payout_account", False))
            # 舊匯出 92 欄與預設勾選不變：放在「舊匯出沒有的欄位」。
            self.assertIn(column, cols.EXTRA)
            self.assertNotIn(key, cols.DEFAULT_COLUMNS + cols.DEFAULT_EXTRA_COLUMNS)

    def test_export_logs_payout_account_viewed(self):
        self.login_admin()
        order = self.trade_in_order(different=True)
        self.client.post(reverse("order_export_download"), {"cols": ["owner_name", "old_owner_remittance_account"]})
        self.assertTrue(OrderExportRecord.objects.get().contains_pii)
        self.assertTrue(OrderEvent.objects.filter(order=order, event_type="payout_account_viewed").exists())
