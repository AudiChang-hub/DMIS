"""T-388 追加（PM 2026-12-02）：匯出選欄畫面把「發票日期」「尾款發票號碼」從「停用欄位」移到「訂單基本」。

只改選欄畫面的分組；匯出檔的欄名、欄位順序、預設勾選與回匯（這兩欄仍只能看）都鎖住不變。
測試資料全部是合成的。
"""
from datetime import date
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import load_workbook

from sales.models import OrderBulkUpdate, OrderOperationsProfile
from sales.order_exchange import columns as cols
from sales.order_exchange import reimport
from sales.order_exchange.workbook import ID_KEY, SHEET_TITLE
from sales.tests import test_order_lifecycle as lifecycle

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
INVOICE_KEYS = ("invoice_date", "balance_invoice_number")

# 2.49.0（cd78fef8）的匯出欄位代碼與欄名，依宣告順序；匯出檔與回匯都依這個順序。
COLUMN_KEYS = (
    'number', 'order_date', 'vehicle_model', 'model_number', 'model_code', 'color', 'vehicle_identifier', 'owner_name',
    'final_plate_number', 'vehicle_price', 'actual_disbursement', 'vehicle_cost', 'total_received', 'payment_confirmed',
    'installment_company', 'installment_periods', 'installment_monthly', 'installment_transfer_confirmed', 'owner_id_number',
    'owner_birth_date', 'owner_birth_roc', 'owner_address', 'owner_phone', 'owner_email', 'delivery_destination',
    'invoice_date', 'balance_invoice_number', 'subsidy_type', 'subsidy_amount', 'bank_name', 'remittance_account',
    'subsidy_applied_on', 'industry_bureau_progress', 'environment_ministry_progress', 'local_government_progress',
    'old_owner_name', 'old_owner_id_number', 'trade_in_plate', 'old_vehicle_engine_number', 'old_vehicle_brand',
    'old_vehicle_displacement_cc', 'old_vehicle_manufactured_on', 'scrapped_on', 'recycled_on', 'registration_tax_expense',
    'compulsory_insurance_expense', 'plate_selection_expense', 'gift_expense', 'shipping_expense', 'dealer_commission_expense',
    'card_fee_expense', 'registration_tax_income', 'compulsory_insurance_income', 'agency_fee_income', 'plate_selection_income',
    'installment_fee_income', 'card_fee_income', 'other_income', 'scrap_agency_income', 'scrap_vehicle_income', 'sales_bonus',
    'promotion_subsidy', 'installment_interest_subsidy', 'insurance_commission', 'credit_card_commission',
    'vehicle_control_account', 'battery_plan', 'battery_activated_on', 'battery_account', 'helmet',
    'company_gift_or_remittance', 'other_fulfillment', 'platform_gift', 'customer_service_phone', 'installment_info',
    'dealer_name', 'total_income', 'total_expense', 'net_profit', 'commission_recipient', 'established_on',
    'legacy_card_fee_expense', 'installment_fee_expense', 'used_vehicle_expense', 'gift_shipping_expense',
    'friendly_dealer_bonus_expense', 'first_sale_bonus_expense', 'volume_bonus_expense', 'used_vehicle_income',
    'card_installment_fee_income', 'yamaha_bonus_income', 'friendly_dealer_bonus_income', 'transaction_type', 'status',
    'registration_date', 'registration_state', 'delivered_at', 'closed_at', 'source_type', 'source',
    'assigned_commission_recipient', 'owner_type', 'owner_name_en', 'owner_nationality', 'residence_expiry',
    'delivery_method', 'plate_choice', 'watched_numbers', 'plate_preference_note', 'note', 'trade_in_intent',
    'payment_type', 'payment_splits', 'installment_opening_fee', 'plate_insurance_fee', 'plate_selection_fee',
    'approved_discount_amount', 'discounted_total', 'deposit_amount', 'actual_balance', 'accessories', 'other_fees',
    'old_owner_phone', 'old_owner_same_as_owner', 'battery_rate_plan', 'vehicle_control_confirmed',
    'plate_insurance_fee_expense',
    # T-428（2026-12-04 使用者選 B）：舊車主銀行與帳號，加在最後、預設不勾；前面各欄不變。
    'old_owner_bank_name', 'old_owner_remittance_account',
)
COLUMN_LABELS = (
    '訂單編號', '訂單日期', '車種', '型號', '型式', '顏色', '引擎／車身號碼', '車主名稱', '車牌號碼', '車款售價', '實際撥款', '成本',
    '總收款金額', '收款狀態', '分期公司', '期數', '每期金額', '分期公司確認匯款', '身分證字號', '西元生日', '民國生日', '戶籍地址', '手機',
    'Email', '自送托運地點', '發票日期', '尾款發票號碼', '補助方案', '補助金額', '銀行', '匯款帳戶', '申請日', '工業局補助進度',
    '環境部補助進度', '地方政府補助進度', '舊車車主', '舊車車主身分證', '舊車牌照號碼', '舊車引擎號碼', '舊車廠牌', '排氣量', '出廠日期',
    '報廢日期', '回收日期', '領牌稅金支出', '強制險支出', '選號支出', '贈品支出', '運費支出', '車行傭金支出', '銀行刷卡手續費支出',
    '領牌稅金收入', '強制險收入', '代辦費收入', '選號收入', '分期手續費收入', '刷卡手續費收入', '其他收入', '報廢代辦收入', '報廢車收入',
    '實銷獎勵金', '促銷補助金', '分期補貼息', '強制險傭金', '信用卡傭金', '車控帳號', '電池合約方案', '電池合約啟用日期', '電池合約帳號',
    '安全帽', '公司禮券、匯款', '其他', '平台贈品', '客服電話', '分期資訊', '車行', '總收入', '總支出', '單筆淨利', '台數與傭金歸屬車行',
    '訂單成立日期', '匯入信用卡手續費支出', '分期手續費支出', '中古車支出', '贈品、運費合併支出', '友善車行獎金支出', '首賣獎金支出',
    '歷史台數獎金支出', '中古車收入', '刷卡、分期手續費合併收入', '山葉獎金收入', '友善車行獎金收入', '交易類型', '訂單狀態', '領牌日',
    '領牌日狀態', '交車日', '結案日', '訂單來源類型', '訂單來源', '指定歸屬車行', '車主類型', '英文姓名', '國籍', '居留期限', '交車方式',
    '選號方式', '指定號碼與志願序', '領牌偏好備註', '訂單備註', '是否有汰舊', '付款方式', '付款方式明細', '分期開辦費', '牌險費', '選號費',
    '總價優惠', '優惠後總價', '訂金', '尾款', '配件', '其他費用', '舊車主電話', '舊車主同新車主', '車控與電池備註', '車控與電池已確認',
    '牌險手續費支出', '舊車主銀行', '舊車主匯款帳戶',
)


class ExportInvoiceGroupTests(lifecycle.OrderLifecycleTests.__bases__[0]):
    setUp_base = lifecycle.OrderLifecycleTests.setUp
    make_order = lifecycle.OrderLifecycleTests.make_order

    def setUp(self):
        self.setUp_base()
        admin = get_user_model().objects.create_superuser("admin", password="Export-test-388!")
        self.client.force_login(admin)

    def export_book(self, keys):
        response = self.client.post(reverse("order_export_download"), {"cols": keys, "tab": "all"})
        self.assertEqual(response.status_code, 200, response.content[:200])
        return load_workbook(BytesIO(response.content))

    def order_with_invoice(self):
        order, _vehicle = self.make_order()
        profile, _created = OrderOperationsProfile.objects.get_or_create(order=order)
        OrderOperationsProfile.objects.filter(pk=profile.pk).update(
            balance_invoice_number="ZZ00000388", invoice_date=date(2026, 11, 18))
        return order

    def test_column_keys_labels_and_order_are_unchanged(self):
        self.assertEqual(tuple(column.key for column in cols.COLUMNS), COLUMN_KEYS)
        self.assertEqual(tuple(column.label for column in cols.COLUMNS), COLUMN_LABELS)
        self.assertEqual(cols.DEFAULT_COLUMNS, COLUMN_KEYS[:92])
        self.assertEqual(cols.DEFAULT_COLUMNS.index("invoice_date"), 25)
        self.assertEqual(cols.DEFAULT_COLUMNS.index("balance_invoice_number"), 26)

    def test_invoice_columns_only_move_to_order_group_in_picker(self):
        for key in INVOICE_KEYS:
            column = cols.COLUMN_BY_KEY[key]
            self.assertEqual(column.group, "order")
            self.assertFalse(column.editable, "仍只能看，回匯不寫入")
            self.assertEqual(column.permission, "")
            self.assertTrue(cols.column_allowed(column, set()), "和原本一樣不需要額外授權")
        history = [column.key for column in cols.COLUMNS if column.group == "history"]
        self.assertEqual(history, ["helmet", "company_gift_or_remittance", "other_fulfillment", "platform_gift",
                                   "customer_service_phone"])
        rows = {row["group"].key: [item["column"].key for item in row["columns"]] for row in cols.group_rows(set(), set())}
        order_group = rows["order"]
        self.assertLess(order_group.index("final_plate_number"), order_group.index("invoice_date"))
        self.assertLess(order_group.index("invoice_date"), order_group.index("balance_invoice_number"))
        self.assertNotIn("invoice_date", rows["history"])
        # 摘要旗標（個資／財務／淨利提醒）不因此改變。
        self.assertEqual(cols.summary([cols.COLUMN_BY_KEY[key] for key in INVOICE_KEYS]),
                         {"count": 2, "editable": 0, "pii": False, "finance": False, "profit": False})

    def test_default_selection_and_resolve_keep_order(self):
        for granted in (set(), {"finance", "profit", "payout_account"}):
            selection = cols.default_selection(granted)
            self.assertIn("invoice_date", selection)
            self.assertEqual(selection.index("balance_invoice_number"), selection.index("invoice_date") + 1)
        picked = cols.resolve(["balance_invoice_number", "owner_phone", "invoice_date", "delivery_destination"], set())
        self.assertEqual([column.key for column in picked],
                         ["number", "owner_phone", "delivery_destination", "invoice_date", "balance_invoice_number"])

    def test_export_file_headers_and_values(self):
        order = self.order_with_invoice()
        book = self.export_book(list(cols.DEFAULT_COLUMNS))
        sheet = book[SHEET_TITLE]
        codes = [cell.value for cell in sheet[1]]
        labels = [cell.value for cell in sheet[2]]
        self.assertEqual(codes[0], ID_KEY)
        self.assertEqual(tuple(codes[1:93]), COLUMN_KEYS[:92])
        self.assertEqual(tuple(labels[1:93]), COLUMN_LABELS[:92])
        row = next(cells for cells in sheet.iter_rows(min_row=3, values_only=True) if cells[0] == order.pk)
        self.assertEqual(row[codes.index("balance_invoice_number")], "ZZ00000388")
        self.assertEqual(row[codes.index("invoice_date")].date(), date(2026, 11, 18))

    def test_reimport_still_ignores_invoice_edits_as_readonly(self):
        order = self.order_with_invoice()
        book = self.export_book(["invoice_date", "balance_invoice_number", "owner_phone"])
        sheet = book[SHEET_TITLE]
        codes = [cell.value for cell in sheet[1]]
        for cells in sheet.iter_rows(min_row=3):
            if cells[0].value == order.pk:
                cells[codes.index("balance_invoice_number")].value = "ZZ99999999"
        buffer = BytesIO()
        book.save(buffer)
        response = self.client.post(reverse("order_bulk_update"),
                                    {"file": SimpleUploadedFile("改好的.xlsx", buffer.getvalue(), content_type=XLSX)})
        self.assertEqual(response.status_code, 302)
        batch = OrderBulkUpdate.objects.latest("pk")
        plan = self.client.get(reverse("order_bulk_update_detail", args=[batch.pk])).context["plan"]
        item = next(entry for entry in plan["rows"] if entry["id"] == str(order.pk))
        self.assertEqual(item["fields"], [])
        self.assertEqual([(entry["label"], entry["reason"]) for entry in item["ignored"]],
                         [("尾款發票號碼", reimport.IGNORED_READONLY)])
        self.client.post(reverse("order_bulk_update_apply", args=[batch.pk]), {"fingerprint": plan["fingerprint"]})
        self.assertEqual(OrderOperationsProfile.objects.get(order=order).balance_invoice_number, "ZZ00000388")
