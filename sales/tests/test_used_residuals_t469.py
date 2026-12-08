"""T-469 中古車單同類殘留（使用者 2026-12-08 決定 Q1=A、Q2=A、Q3=A、Q4 改 type_label）。

1. 中古車單（系統建立）的退款方式不列刷卡：取消結算、例外結案、溢收退款、交車後退車四張表單，
   退款紀錄（create_refund_entry）也擋。新車、Excel 匯入的中古車單照舊可以刷卡退款。
2. 中古車的行照叫「行照照片」：全部檔案、ZIP、上傳提示、處理紀錄、NAS 檔名、全站搜尋的文件類型值都跟著改。
3. 中古車還沒確認車輛資料時，上傳被擋的訊息與上傳格說明寫「確認車輛資料」。
4. 單張訂單的「領牌」字樣改「過戶」：狀態「待過戶」、未過戶、尚未過戶、抬頭過戶日期、全部檔案說明、
   收支「過戶相關」、已完成過戶、改配鎖定說明；中古車不顯示原廠獎勵警告。跨訂單的篩選、營運總表、匯出照舊。
5. 0239 資料 migration：Excel 匯入「歷史收款」列的英文收款方式改中文，搜尋索引同步；可反向。
新車（含代交車、中獎車）全部維持原樣，每段都有對照。
"""
import hashlib
import importlib
from datetime import date
from decimal import Decimal

from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.urls import reverse

from sales.forms import ExceptionCloseForm, OverpaymentRefundForm, RefundCompletionForm
from sales.models import (
    PaymentRecord, RegistrationDocument, SalesOrder, SalesOrderSearchIndex, Store, VehicleInventory,
)
from sales.order_return_views import OrderReturnForm
from sales.services import operations_cockpit
from sales.services.deposit_step import confirm_intake_deposit
from sales.services.order_archive import order_files
from sales.services.order_attachments import classify_route, document_slots, zip_entries
from sales.services.order_filters import STATUS_OPTION_GROUPS
from sales.services.order_search import build_order_search_payload, rebuild_order_search_index
from sales.services.payment_ledger import complete_cancellation_refund, create_refund_entry
from sales.services.registration_edit import finish_registration
from sales.services.site_copy import catalog
from sales.services.used_vehicle import confirm_used_vehicle
from sales.tests.test_used_receipts_t464 import DocumentPageBase, UsedReceiptBase, choice_values
from sales.tests.test_used_transaction_t443 import REGULAR, TODAY, USED, mark_imported

REFUND_ERROR = "中古車的退款不能刷卡，請選現金、匯款或其他。"


class RefundMethodTests(UsedReceiptBase):
    def imported_used(self):
        return mark_imported(self.used_order(), "t469-refund")

    def check_forms(self, order, card_listed):
        summary = {"customer_overpaid": Decimal("100"), "lender_overpaid": Decimal("0")}
        forms = {
            "RefundCompletionForm": (RefundCompletionForm(order).fields["method"]),
            "ExceptionCloseForm": (ExceptionCloseForm(order).fields["method"]),
            "OverpaymentRefundForm": (OverpaymentRefundForm(order, summary).fields["method"]),
            "OrderReturnForm": (OrderReturnForm(order=order, received=Decimal("5000")).fields["refund_method"]),
        }
        for name, field in forms.items():
            with self.subTest(form=name):
                self.assertEqual("card" in choice_values(field), card_listed)
                self.assertIn("cash", choice_values(field))

    def test_used_refund_forms_hide_card(self):
        self.check_forms(self.used_order(), card_listed=False)

    def test_regular_and_imported_used_refund_forms_keep_card(self):
        self.check_forms(self.regular_order(), card_listed=True)
        self.check_forms(self.imported_used(), card_listed=True)

    def test_used_refund_forms_refuse_card(self):
        order = self.used_order()
        summary = {"customer_overpaid": Decimal("100"), "lender_overpaid": Decimal("0")}
        forms = {
            "RefundCompletionForm": (RefundCompletionForm(order, {"method": "card"}), "method"),
            "ExceptionCloseForm": (ExceptionCloseForm(order, {"method": "card"}), "method"),
            "OverpaymentRefundForm": (OverpaymentRefundForm(order, summary, {"method": "card"}), "method"),
            "OrderReturnForm": (OrderReturnForm({"refund_method": "card"}, order=order, received=Decimal("5000")),
                                "refund_method"),
        }
        for name, (form, field) in forms.items():
            with self.subTest(form=name):
                self.assertFalse(form.is_valid())
                self.assertIn(REFUND_ERROR, form.errors[field])

    def test_regular_refund_forms_accept_card(self):
        order = self.regular_order()
        form = RefundCompletionForm(order, {"method": "card"})
        form.is_valid()
        self.assertNotIn("method", form.errors)
        form = OrderReturnForm({"refund_method": "card"}, order=order, received=Decimal("5000"))
        form.is_valid()
        self.assertNotIn("refund_method", form.errors)

    def test_refund_entry_refuses_card_for_used_orders(self):
        order = self.used_order()
        with self.assertRaisesMessage(ValidationError, REFUND_ERROR):
            create_refund_entry(order, kind="customer", amount=Decimal("100"), actor_name="測試", reason="測試退款",
                                method_label="刷卡", refunded_on=TODAY, reference="", item_name="測試退款")
        self.assertFalse(order.payment_records.filter(entry_type=PaymentRecord.EntryType.REFUND).exists())
        for other in (self.regular_order(), self.imported_used()):
            create_refund_entry(other, kind="customer", amount=Decimal("100"), actor_name="測試", reason="測試退款",
                                method_label="刷卡", refunded_on=TODAY, reference="", item_name="測試退款")
            self.assertTrue(other.payment_records.filter(entry_type=PaymentRecord.EntryType.REFUND,
                                                         payment_method="刷卡").exists())

    def test_cancellation_refund_by_card_is_rolled_back_for_used_orders(self):
        order = self.used_order()
        confirm_intake_deposit(order, "測試")
        order = SalesOrder.objects.get(pk=order.pk)
        order.request_cancellation("測試", "")
        order = SalesOrder.objects.get(pk=order.pk)
        self.assertEqual(order.status, SalesOrder.Status.CANCEL_REFUND_PENDING)
        with self.assertRaisesMessage(ValidationError, REFUND_ERROR):
            complete_cancellation_refund(order, actor_name="測試", forfeited_amount=0, completed_on=TODAY, method="card")
        self.assertEqual(SalesOrder.objects.get(pk=order.pk).status, SalesOrder.Status.CANCEL_REFUND_PENDING)
        complete_cancellation_refund(SalesOrder.objects.get(pk=order.pk), actor_name="測試", forfeited_amount=0,
                                     completed_on=TODAY, method="cash")
        self.assertEqual(SalesOrder.objects.get(pk=order.pk).status, SalesOrder.Status.CANCELLED)


class LicenseNameTests(DocumentPageBase):
    def check(self, order, label, folder):
        self.assertEqual(self.upload(order).status_code, 302)
        document = order.registration_documents.get()
        self.assertEqual(document.type_label, label)
        self.assertEqual(document.display_name, label)
        self.assertTrue(order.events.filter(description=f"已上傳{folder}：{label}").exists())
        request = self.request(order)
        self.assertIn((folder, f"{label}.pdf"),
                      [(entry[0], entry[1]) for entry in zip_entries(order, request) if entry[0] == folder])
        self.assertIn(f"{folder}_{label}", [name.rsplit(".", 1)[0] for name, _file in order_files(order)])
        payload = build_order_search_payload(SalesOrder.objects.get(pk=order.pk))
        self.assertIn({"label": "領牌文件類型", "value": label, "sensitive": False}, payload)
        named = RegistrationDocument(order=order, document_type="new_license", name="自訂名稱")
        self.assertEqual(named.display_name, "自訂名稱")

    def test_used_license_is_called_license_photo(self):
        order = self.used_ready()
        self.check(order, "行照照片", "過戶文件")
        self.assertNotIn("新行照照片", self.page(order, "attachments"))

    def test_regular_license_keeps_new_license_photo(self):
        self.check(self.regular_ready(), "新行照照片", "領牌文件")

    def test_classify_uses_the_order_label(self):
        self.assertEqual(classify_route("registration:new_license", order=self.used_ready())[3], "過戶文件／行照照片")
        self.assertEqual(classify_route("registration:new_license", order=self.regular_ready())[3],
                         "領牌文件／新行照照片")


class VehicleConfirmationWordingTests(DocumentPageBase):
    def rows(self, order):
        return [{"type": "new_license", "label": order.registration_document_label("new_license"),
                 "required": False, "document": None}]

    def check(self, order, message, note):
        response = self.upload(order, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["message"], message)
        slots = [slot for slot in document_slots(order, self.request(order), self.rows(order))
                 if slot.key.startswith("registration:")]
        self.assertEqual({slot.closed_note for slot in slots}, {note})

    def test_used_order_asks_to_confirm_vehicle_data(self):
        self.check(self.create_used(), "請先確認車輛資料，再上傳過戶文件。", "確認車輛資料後開放上傳")

    def test_regular_order_still_asks_for_allocation(self):
        self.check(self.make_order(REGULAR), "請先完成配車，再上傳領牌文件。", "配車後開放上傳")


class TransferWordingTests(DocumentPageBase):
    RELOCK_OLD = "此訂單已有車牌號碼、領牌完成紀錄或領牌文件，為避免車輛與文件對錯，請先確認並處理領牌資料。"
    RELOCK_NEW = "此訂單已有車牌號碼、過戶完成紀錄或過戶文件，為避免車輛與文件對錯，請先確認並處理過戶資料。"
    INCENTIVE_WARNING = "原廠獎勵活動，三項金額將以 0 元認列。"

    def confirmed_used(self):
        order = self.create_used()
        confirm_used_vehicle(order.pk, identifier="ABC-7654321", actor_name="測試")
        return SalesOrder.objects.get(pk=order.pk)

    def allocated_regular(self):
        order = self.make_order(REGULAR)
        store = Store.objects.get_or_create(name="示範店", code="T469W")[0]
        vehicle = VehicleInventory.objects.create(vehicle_model=self.model, color=self.color,
                                                  engine_number=f"ENG-T469-{order.pk}",
                                                  ownership_store=store, location_store=store)
        order.allocate(vehicle)
        return SalesOrder.objects.get(pk=order.pk)

    def test_used_status_and_dates_say_transfer(self):
        order = self.confirmed_used()
        self.assertEqual(order.status, SalesOrder.Status.ALLOCATED)
        self.assertEqual(order.status_label, "待過戶")
        self.assertEqual(order.display_status, "待過戶")
        self.assertEqual(order.registration_display, "未過戶")
        page = self.page(order, "allocation")
        self.assertIn("待過戶", page)
        self.assertIn('order-hero-facts__pending">尚未過戶<', page)
        self.assertNotIn('order-hero-facts__pending">尚未領牌<', page)
        self.assertIn("· 過戶日期 未過戶", page)
        self.assertNotIn("· 領牌日期", page)

    def test_regular_status_and_dates_unchanged(self):
        order = self.allocated_regular()
        self.assertEqual(order.status_label, "待領牌")
        self.assertEqual(order.registration_display, "未領牌")
        page = self.page(order, "allocation")
        self.assertIn('order-hero-facts__pending">尚未領牌<', page)
        self.assertIn("· 領牌日期 未領牌", page)
        for word in ("待過戶", "未過戶", "過戶日期"):
            self.assertNotIn(word, page)

    def test_cross_order_names_unchanged(self):
        self.confirmed_used()
        self.assertEqual(SalesOrder.Status.ALLOCATED.label, SalesOrder(status="allocated").get_status_display())
        self.assertIn(("allocated", "待領牌"), [choice for _group, choices in STATUS_OPTION_GROUPS for choice in choices])
        self.assertEqual(operations_cockpit.STAGE_LABELS["allocated"], "待領牌")

    def test_attachments_hint_and_finance_group(self):
        used = self.used_ready()
        regular = self.regular_ready()
        used_page, regular_page = self.page(used, "attachments"), self.page(regular, "attachments")
        self.assertIn("簽署文件、證件、收款證明、過戶文件都集中在這裡", used_page)
        self.assertNotIn("領牌與補助文件", used_page)
        self.assertIn("簽署文件、證件、收款證明、領牌與補助文件都集中在這裡", regular_page)
        used_finance, regular_finance = self.page(used, "finance"), self.page(regular, "finance")
        self.assertIn('<h3 class="ledger-group__title">過戶相關', used_finance)
        self.assertNotIn('<h3 class="ledger-group__title">領牌相關', used_finance)
        self.assertIn('<h3 class="ledger-group__title">領牌相關', regular_finance)
        self.assertNotIn("過戶相關", regular_finance)

    def test_completed_transfer_messages_and_no_incentive_warning(self):
        used, regular = self.used_ready(), self.regular_ready()
        for order, word in ((used, "過戶"), (regular, "領牌")):
            with self.subTest(word=word):
                self.assertTrue(finish_registration(order, "測試")[0])
                order = SalesOrder.objects.get(pk=order.pk)
                with self.assertRaisesMessage(ValidationError, f"此訂單已完成{word}。"):
                    order.complete_registration("測試")
                response = self.client.post(reverse("registration_complete", args=[order.pk]), follow=True)
                self.assertContains(response, f"此訂單已完成{word}。")
        self.assertNotIn(self.INCENTIVE_WARNING, self.page(used, "registration"))
        self.assertIn(self.INCENTIVE_WARNING, self.page(regular, "registration"))

    def test_relock_note_follows_the_step_name(self):
        used = self.allocated_regular()
        SalesOrder.objects.filter(pk=used.pk).update(transaction_type=USED, final_plate_number="OLD-0001")
        regular = self.allocated_regular()
        SalesOrder.objects.filter(pk=regular.pk).update(final_plate_number="NEW-0002")
        used_page = self.page(SalesOrder.objects.get(pk=used.pk), "allocation")
        regular_page = self.page(SalesOrder.objects.get(pk=regular.pk), "allocation")
        self.assertIn(self.RELOCK_NEW, used_page)
        self.assertNotIn(self.RELOCK_OLD, used_page)
        self.assertIn(self.RELOCK_OLD, regular_page)
        self.assertNotIn(self.RELOCK_NEW, regular_page)

    def test_relock_catalog_key_is_hash_of_default_text(self):
        key = "order_detail." + hashlib.sha256(self.RELOCK_NEW.encode()).hexdigest()[:12]
        self.assertEqual(catalog()[key]["default"], self.RELOCK_NEW)
        self.assertEqual(catalog()["order_detail.1061a429c530"]["default"], self.RELOCK_OLD)


class LegacyPaymentMethodMigrationTests(UsedReceiptBase):
    MIGRATION = "sales.migrations.0239_t469_legacy_payment_method_labels"

    def legacy_order(self, fingerprint, *rows):
        order = mark_imported(self.make_order(REGULAR), fingerprint)
        for key, method, amount in rows:
            PaymentRecord.objects.create(order=order, system_key=key, item_name="歷史收款", expected_amount=amount,
                                         received_amount=amount, received_on=date(2020, 9, 4), payment_method=method,
                                         confirmed=True)
        rebuild_order_search_index(order.pk)
        return order

    def methods(self, order):
        # 系統同步的尾款列（balance）不是這次的對象，只看匯入列與自建的對照列。
        rows = order.payment_records.exclude(system_key__in=["", "balance", "deposit"])
        return dict(rows.values_list("system_key", "payment_method"))

    def index_methods(self, order):
        index = SalesOrderSearchIndex.objects.get(order=order)
        values = {item["value"] for item in index.match_payload if item["label"] == "收款方式"}
        safe = {item["value"] for item in index.safe_match_payload if item["label"] == "收款方式"}
        return values, safe, set(index.search_text.split("\n")), set(index.safe_search_text.split("\n"))

    def fresh_index(self, order):
        rebuild_order_search_index(order.pk)
        return self.index_methods(order)

    def test_forward_and_reverse(self):
        migration = importlib.import_module(self.MIGRATION)
        both = self.legacy_order("t469-a", ("legacy_cash", "cash", Decimal("2000")), ("legacy_card", "card", Decimal("70000")))
        cash = self.legacy_order("t469-b", ("legacy_cash", "cash", Decimal("74980")))
        manual = self.regular_order()
        other = self.receipt(manual, method="現金")
        PaymentRecord.objects.filter(pk=other.pk).update(payment_method="cash")  # 不是匯入列：不動
        before_updated = dict(PaymentRecord.objects.values_list("pk", "updated_at"))

        migration.relabel_legacy_methods(django_apps, None)
        self.assertEqual(self.methods(both), {"legacy_cash": "現金", "legacy_card": "刷卡"})
        self.assertEqual(self.methods(cash), {"legacy_cash": "現金"})
        self.assertEqual(PaymentRecord.objects.get(pk=other.pk).payment_method, "cash")
        self.assertEqual(dict(PaymentRecord.objects.values_list("pk", "updated_at")), before_updated)
        for order in (both, cash):
            patched = self.index_methods(order)
            self.assertEqual(patched, self.fresh_index(order))
            self.assertTrue({"現金"} <= patched[0])
            self.assertFalse({"cash", "card"} & patched[0])
        self.assertIn("刷卡", self.index_methods(both)[0])

        migration.restore_legacy_methods(django_apps, None)
        self.assertEqual(self.methods(both), {"legacy_cash": "cash", "legacy_card": "card"})
        self.assertEqual(self.methods(cash), {"legacy_cash": "cash"})
        self.assertEqual(PaymentRecord.objects.get(pk=other.pk).payment_method, "cash")
        for order in (both, cash):
            restored = self.index_methods(order)
            self.assertEqual(restored, self.fresh_index(order))
            self.assertIn("cash", restored[0])

    def test_rows_already_in_chinese_and_other_keys_are_left_alone(self):
        migration = importlib.import_module(self.MIGRATION)
        order = self.legacy_order("t469-c", ("legacy_cash", "現金", Decimal("1000")))
        deposit = self.receipt(order, method="匯款", system_key="deposit_like")
        migration.relabel_legacy_methods(django_apps, None)
        self.assertEqual(self.methods(order), {"legacy_cash": "現金", "deposit_like": "匯款"})
        self.assertEqual(PaymentRecord.objects.get(pk=deposit.pk).payment_method, "匯款")
