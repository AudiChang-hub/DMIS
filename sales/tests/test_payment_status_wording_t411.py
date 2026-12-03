"""T-411（使用者 2026-12-03 逐項決定）：整張訂單收清了沒有，全站統一叫「收款狀態：已收清／未收清」。

T-407 已把報表改好；這次跟上的是：
1. 全部訂單的篩選欄名與選項（網址參數 `payment_status=confirmed／pending` 與查詢不變）。
2. 訂單匯出頁的匯出範圍說明。
3. 訂單匯出 `payment_confirmed` 欄（3A）：表頭「收款狀態」、值「已收清／未收清」；判斷規則不變，
   舊檔這欄的是／否回匯時視為相同，不多列「只能看，已忽略」。取代 T-232 Q9 的同表頭約定。
4. 訂單頁收支的匯入單核對說明：「不會變更收款狀態」。
單筆收款確認入帳（收款明細的「已確認」等）的用詞不在這次範圍。
"""
import hashlib
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import load_workbook

from sales.forms import OrderOperationsForm
from sales.models import OrderBulkUpdate, OrderOperationsProfile, SalesOrder
from sales.order_exchange import columns as cols
from sales.order_exchange import reimport
from sales.order_exchange.scope import scope_labels
from sales.order_exchange.workbook import SHEET_TITLE
from sales.services.order_filters import filter_order_analysis
from sales.services.site_copy import catalog
from sales.tests import test_order_lifecycle as lifecycle

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def filter_form(response):
    html = response.content.decode()
    return html.split('<form class="filter-bar order-filter-bar"', 1)[1].split("</form>", 1)[0]


class PaymentStatusWordingT411Tests(lifecycle.OrderLifecycleTests.__bases__[0]):
    setUp_base = lifecycle.OrderLifecycleTests.setUp
    make_order = lifecycle.OrderLifecycleTests.make_order

    def setUp(self):
        self.setUp_base()
        admin = get_user_model().objects.create_superuser("admin411", password="Wording-test-411!")
        self.client.force_login(admin)
        self.settled, _ = self.make_order()
        self.unsettled, _ = self.make_order()
        self.set_confirmed(self.settled, True)
        self.set_confirmed(self.unsettled, False)

    def set_confirmed(self, order, value):
        self.assertEqual(OrderOperationsProfile.objects.filter(order=order).update(payment_confirmed=value), 1)

    # ---- 1. 全部訂單篩選 ----
    def test_order_list_filter_says_payment_status(self):
        form = filter_form(self.client.get(reverse("order_list"), {"payment_status": "pending"}))
        self.assertIn('收款狀態<select name="payment_status">', form)
        self.assertIn('<option value="confirmed">已收清</option>', form)
        self.assertIn('<option value="pending" selected>未收清</option>', form)
        for old in ("收款確認", "已確認", "待確認"):
            self.assertNotIn(old, form)

    def test_filter_results_and_url_params_unchanged(self):
        rows = SalesOrder.objects.filter(pk__in=[self.settled.pk, self.unsettled.pk])
        self.assertEqual(list(filter_order_analysis(rows, {"payment_status": "confirmed"}).values_list("pk", flat=True)),
                         [self.settled.pk])
        self.assertEqual(list(filter_order_analysis(rows, {"payment_status": "pending"}).values_list("pk", flat=True)),
                         [self.unsettled.pk])
        for value, expected in (("confirmed", self.settled), ("pending", self.unsettled)):
            response = self.client.get(reverse("order_list"), {"payment_status": value, "tab": "all"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual([order.pk for order in response.context["page_obj"]], [expected.pk], value)

    # ---- 2. 匯出範圍說明 ----
    def test_export_scope_label_says_payment_status(self):
        self.assertIn(("收款狀態", "未收清"), scope_labels({"payment_status": "pending"}, "all"))
        self.assertIn(("收款狀態", "已收清"), scope_labels({"payment_status": "confirmed"}, "all"))
        response = self.client.get(reverse("order_export"), {"payment_status": "pending", "tab": "all"})
        self.assertContains(response, "收款狀態")
        self.assertNotContains(response, "收款確認")

    # ---- 3. 匯出欄（3A）----
    def export_book(self, keys):
        response = self.client.post(reverse("order_export_download"), {"cols": keys, "tab": "all"})
        self.assertEqual(response.status_code, 200, response.content[:200])
        return load_workbook(BytesIO(response.content))

    def cell(self, book, order, key):
        sheet = book[SHEET_TITLE]
        index = [cell.value for cell in sheet[1]].index(key)
        return next(row[index] for row in sheet.iter_rows(min_row=3) if row[0].value == order.pk)

    def test_export_column_header_and_values(self):
        column = cols.COLUMN_BY_KEY["payment_confirmed"]
        self.assertEqual(column.label, "收款狀態")
        self.assertFalse(column.editable)
        # 判斷規則不變：取值照舊是 True／False（T-276 匯入單一律 True），只有輸出的文字改。
        self.assertIs(column.getter(self.settled), True)
        self.assertIs(column.getter(self.unsettled), False)
        self.assertEqual(cols.display_text(True, column.kind), "已收清")
        self.assertEqual(cols.display_text(False, column.kind), "未收清")
        self.assertEqual(cols.baseline_text(False, column.kind), "未收清")
        # 「分期公司確認匯款」維持是／否。
        self.assertEqual(cols.display_text(True, cols.COLUMN_BY_KEY["installment_transfer_confirmed"].kind), "是")

        book = self.export_book(["payment_confirmed"])
        sheet = book[SHEET_TITLE]
        self.assertEqual([cell.value for cell in sheet[2]][-1], "收款狀態")
        self.assertEqual(self.cell(book, self.settled, "payment_confirmed").value, "已收清")
        self.assertEqual(self.cell(book, self.unsettled, "payment_confirmed").value, "未收清")

        preview = self.client.get(reverse("order_export"), {"cols": ["payment_confirmed"], "tab": "all", "preview": "1"})
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "收款狀態")
        self.assertNotContains(preview, "確認收款")
        self.assertContains(preview, "已收清")
        self.assertContains(preview, "未收清")

    def test_order_without_operations_profile_is_unsettled(self):
        OrderOperationsProfile.objects.filter(order=self.unsettled).delete()
        order = SalesOrder.objects.get(pk=self.unsettled.pk)
        column = cols.COLUMN_BY_KEY["payment_confirmed"]
        self.assertEqual(cols.display_text(column.getter(order), column.kind), "未收清")

    # ---- 3. 回匯：舊檔的是／否不多列提示 ----
    def reimport_rows(self, book):
        buffer = BytesIO()
        book.save(buffer)
        response = self.client.post(reverse("order_bulk_update"),
                                    {"file": SimpleUploadedFile("改好的.xlsx", buffer.getvalue(), content_type=XLSX)})
        self.assertEqual(response.status_code, 302)
        batch = OrderBulkUpdate.objects.latest("pk")
        preview = self.client.get(reverse("order_bulk_update_detail", args=[batch.pk]))
        self.assertEqual(preview.status_code, 200)
        return {item["id"]: item for item in preview.context["plan"]["rows"]}

    def test_old_file_yes_no_is_not_listed_as_ignored(self):
        book = self.export_book(["payment_confirmed", "owner_phone"])
        # T-411 前的檔案這欄是「是／否」。
        self.cell(book, self.settled, "payment_confirmed").value = "是"
        self.cell(book, self.unsettled, "payment_confirmed").value = "否"
        rows = self.reimport_rows(book)
        for order in (self.settled, self.unsettled):
            self.assertEqual(rows[str(order.pk)]["ignored"], [], order.pk)
            self.assertEqual(rows[str(order.pk)]["errors"], [], order.pk)

    def test_new_values_unchanged_are_not_listed_and_changes_still_ignored(self):
        book = self.export_book(["payment_confirmed", "owner_phone"])
        self.cell(book, self.unsettled, "payment_confirmed").value = "已收清"
        old_style_changed = self.settled
        self.cell(book, old_style_changed, "payment_confirmed").value = "否"
        rows = self.reimport_rows(book)
        for order in (self.unsettled, old_style_changed):
            self.assertEqual(rows[str(order.pk)]["ignored"],
                             [{"label": "收款狀態", "reason": reimport.IGNORED_READONLY}], order.pk)
        self.assertFalse(OrderOperationsProfile.objects.get(order=self.unsettled).payment_confirmed)
        self.assertTrue(OrderOperationsProfile.objects.get(order=self.settled).payment_confirmed)

    # ---- 4. 匯入單核對說明 ----
    def test_legacy_finance_help_text_says_payment_status(self):
        text = OrderOperationsForm.base_fields["confirm_legacy_finance"].help_text
        self.assertEqual(text, "請先逐項確認金額，並填寫本次更新說明；不會變更收款狀態。")
        key = "field_help." + hashlib.sha256(text.encode()).hexdigest()[:12]
        self.assertEqual(catalog()[key]["default"], text)
        self.assertFalse(any("收款確認狀態" in entry["default"] for entry in catalog().values()))
