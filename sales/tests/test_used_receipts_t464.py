"""T-464 中古車單殘留（使用者 2026-12-08 決定 A 案）。

1. 中古車單所有收款都不能刷卡：訂金（建單、訂單頁訂金步驟）、收入與支出的收款列、交車尾款；
   表單選項拿掉刷卡、表單 clean 擋、模型（SalesOrder.clean 的訂金方式、PaymentRecord.save）也擋。
   已存的刷卡舊值保留、不擋其他欄位存檔；沖銷、退款列不擋；Excel 匯入的中古車單不套用。
2. 中古車單的「領牌文件」字樣一律改「過戶文件」（附件分頁、ZIP、刪除確認、鎖定說明、歸類、上傳提示、處理紀錄、NAS 檔名）。
3. 中古車確認過戶後，日期欄下方說明不再寫「車輛結算成本會依機種與實際領牌日期判斷」。
新車（含代交車、中獎車）全部維持原樣，每段都有對照。
"""
import hashlib
import tempfile
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from sales.forms import DeliveryPaymentForm, DepositStepForm, PaymentRecordForm, SalesOrderForm
from sales.models import OrderAttachment, OrderEvent, PaymentRecord, RegistrationDocument, SalesOrder, Store, VehicleInventory
from sales.services.operations_sync import sync_order_operations
from sales.services.order_archive import order_files
from sales.services.order_attachments import (
    classify_route, collect_order_file_groups, document_slots, zip_entries,
)
from sales.services.payment_ledger import reverse_payment
from sales.services.registration_edit import finish_registration
from sales.services.site_copy import catalog
from sales.services.used_vehicle import confirm_used_vehicle
from sales.tests.test_used_transaction_t443 import REGULAR, TODAY, USED, Base, mark_imported

CARD_ERROR = "中古車的收款不能刷卡，請選現金、匯款或其他。"
PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


def choice_values(field):
    return [value for value, _label in field.widget.choices]


class UsedReceiptBase(Base):
    def used_order(self, **kwargs):
        kwargs = {"deposit_amount": "5000", "deposit_date": "2026-11-20", "deposit_method": "cash", **kwargs}
        order = self.create_used(**kwargs)
        sync_order_operations(order.pk)
        return SalesOrder.objects.get(pk=order.pk)

    def regular_order(self, **kwargs):
        kwargs = {"deposit_amount": Decimal("5000"), "deposit_date": TODAY, "deposit_method": "cash", **kwargs}
        order = self.make_order(REGULAR, **kwargs)
        sync_order_operations(order.pk)
        return SalesOrder.objects.get(pk=order.pk)

    def receipt(self, order, method="現金", **kwargs):
        fields = dict(order=order, item_name="加收款項", received_amount=Decimal("1000"), received_on=TODAY,
                      payment_method=method)
        fields.update(kwargs)
        return PaymentRecord.objects.create(**fields)

    def legacy_card_receipt(self, order, **kwargs):
        """正式站目前沒有，但要確定已存的刷卡舊值不會讓其他欄位存不進去：繞過檢查直接寫進資料庫。"""
        row = self.receipt(order, **kwargs)
        PaymentRecord.objects.filter(pk=row.pk).update(payment_method="刷卡")
        return PaymentRecord.objects.get(pk=row.pk)


class DepositMethodTests(UsedReceiptBase):
    def deposit_form(self, order, data=None):
        payment = order.payment_records.get(system_key="deposit")
        return DepositStepForm(data, prefix="deposit", order=order, payment=payment)

    def deposit_data(self, method):
        return {"deposit-amount": "5000", "deposit-received_on": "2026-11-20", "deposit-method": method}

    def test_deposit_step_hides_and_refuses_card_for_used_orders(self):
        order = self.used_order()
        self.assertEqual(choice_values(self.deposit_form(order).fields["method"]), ["", "cash", "transfer", "other"])
        form = self.deposit_form(order, self.deposit_data("card"))
        self.assertFalse(form.is_valid())
        self.assertIn(CARD_ERROR, form.errors["method"])
        self.assertTrue(self.deposit_form(order, self.deposit_data("transfer")).is_valid())

    def test_deposit_step_keeps_card_for_regular_orders(self):
        order = self.regular_order()
        self.assertIn("card", choice_values(self.deposit_form(order).fields["method"]))
        self.assertTrue(self.deposit_form(order, self.deposit_data("card")).is_valid())

    def test_deposit_step_view_does_not_save_card(self):
        order = self.used_order()
        self.client.force_login(self.admin)
        self.client.post(reverse("deposit_payment_update", args=[order.pk]), self.deposit_data("card"))
        order.refresh_from_db()
        self.assertEqual(order.deposit_method, "cash")
        self.assertEqual(order.payment_records.get(system_key="deposit").payment_method, "現金")

    def test_create_form_refuses_card_deposit_for_used_orders(self):
        form = SalesOrderForm(data=self.used_data(deposit_amount="5000", deposit_date="2026-11-20", deposit_method="card"))
        self.assertFalse(form.is_valid())
        self.assertIn(CARD_ERROR, form.errors["deposit_method"])
        regular = SalesOrderForm(data=self.post_data(deposit_amount="5000", deposit_date="2026-11-20", deposit_method="card"))
        self.assertTrue(regular.is_valid(), regular.errors)

    def test_model_refuses_card_deposit_for_used_orders(self):
        order = self.used_order()
        order.deposit_method = "card"
        with self.assertRaises(ValidationError) as caught:
            order.save()
        self.assertIn(CARD_ERROR, caught.exception.message_dict["deposit_method"])
        regular = self.regular_order()
        regular.deposit_method = "card"
        regular.save()
        self.assertEqual(SalesOrder.objects.get(pk=regular.pk).deposit_method, "card")

    def test_existing_card_deposit_does_not_block_other_saves(self):
        order = self.used_order()
        SalesOrder.objects.filter(pk=order.pk).update(deposit_method="card")
        PaymentRecord.objects.filter(order=order, system_key="deposit").update(payment_method="刷卡")
        order = SalesOrder.objects.get(pk=order.pk)
        order.owner_phone = "0922333444"
        order.save()
        SalesOrder.objects.filter(pk=order.pk).update(deposit_amount=Decimal("6000"))
        sync_order_operations(order.pk, update_receivables=True)   # 訂金列帶著「刷卡」舊值重存也不擋
        deposit = order.payment_records.get(system_key="deposit")
        self.assertEqual((deposit.payment_method, deposit.expected_amount), ("刷卡", Decimal("6000")))
        form = self.deposit_form(order)
        self.assertIn("card", choice_values(form.fields["method"]))   # 舊值保留在選單

    def test_imported_used_orders_are_not_checked(self):
        order = mark_imported(self.used_order(), "t464-deposit")
        order.deposit_method = "card"
        order.save()
        self.assertEqual(SalesOrder.objects.get(pk=order.pk).deposit_method, "card")


class ReceiptRowTests(UsedReceiptBase):
    def row_form(self, order, instance=None, method="刷卡", **extra):
        instance = instance or PaymentRecord(order=order)
        data = {"item_name": instance.item_name or "加收款項", "receipt_kind": "customer",
                "received_amount": str(instance.received_amount or 1000), "card_fee_charged": "",
                "received_on": "2026-11-20", "payment_method": method, **extra}
        return PaymentRecordForm(data, instance=instance, parent_order=order)

    def test_receipt_rows_hide_and_refuse_card_for_used_orders(self):
        order = self.used_order()
        blank = PaymentRecordForm(instance=PaymentRecord(order=order), parent_order=order)
        self.assertNotIn("刷卡", choice_values(blank.fields["payment_method"]))
        form = self.row_form(order)
        self.assertFalse(form.is_valid())
        self.assertIn(CARD_ERROR, form.errors["payment_method"])
        self.assertTrue(self.row_form(order, method="匯款").is_valid())

    def test_receipt_rows_keep_card_for_regular_orders(self):
        order = self.regular_order()
        blank = PaymentRecordForm(instance=PaymentRecord(order=order), parent_order=order)
        self.assertIn("刷卡", choice_values(blank.fields["payment_method"]))
        self.assertTrue(self.row_form(order).is_valid())

    def test_existing_card_row_shows_as_old_value_and_still_saves(self):
        order = self.used_order()
        row = self.legacy_card_receipt(order)
        form = PaymentRecordForm(instance=row, parent_order=order)
        self.assertIn(("刷卡", "刷卡（原資料）"), list(form.fields["payment_method"].widget.choices))
        form = self.row_form(order, instance=row, received_on="2026-11-21")
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

    def test_delivery_balance_hides_and_refuses_card_for_used_orders(self):
        order = self.used_order()
        balance = order.payment_records.get(system_key="balance")
        form = DeliveryPaymentForm(instance=balance, prefix="balance", due=Decimal("30000"))
        self.assertEqual(choice_values(form.fields["payment_method"]), ["", "現金", "匯款", "其他"])
        data = {"balance-received_amount": "30000", "balance-received_on": "2026-11-20", "balance-payment_method": "刷卡"}
        form = DeliveryPaymentForm(data, instance=balance, prefix="balance", due=Decimal("30000"))
        self.assertFalse(form.is_valid())
        self.assertIn(CARD_ERROR, form.errors["payment_method"])
        data["balance-payment_method"] = "現金"
        self.assertTrue(DeliveryPaymentForm(data, instance=balance, prefix="balance", due=Decimal("30000")).is_valid())

    def test_delivery_balance_keeps_card_for_regular_orders(self):
        order = self.regular_order()
        balance = order.payment_records.get(system_key="balance")
        form = DeliveryPaymentForm(instance=balance, prefix="balance", due=Decimal("65000"))
        self.assertIn("刷卡", choice_values(form.fields["payment_method"]))
        data = {"balance-received_amount": "65000", "balance-received_on": "2026-11-20", "balance-payment_method": "刷卡"}
        self.assertTrue(DeliveryPaymentForm(data, instance=balance, prefix="balance", due=Decimal("65000")).is_valid())


class ReceiptModelTests(UsedReceiptBase):
    def test_model_refuses_new_card_receipt_for_used_orders(self):
        order = self.used_order()
        with self.assertRaisesMessage(ValidationError, CARD_ERROR):
            self.receipt(order, method="刷卡")
        row = self.receipt(order)
        row.payment_method = "刷卡"
        with self.assertRaisesMessage(ValidationError, CARD_ERROR):
            row.save()
        self.assertEqual(PaymentRecord.objects.get(pk=row.pk).payment_method, "現金")

    def test_model_keeps_card_for_regular_and_imported_orders(self):
        self.assertEqual(self.receipt(self.regular_order(), method="刷卡").payment_method, "刷卡")
        imported = mark_imported(self.used_order(), "t464-receipt")
        self.assertEqual(self.receipt(imported, method="刷卡").payment_method, "刷卡")

    def test_existing_card_receipt_can_still_be_confirmed_and_reversed(self):
        order = self.used_order()
        row = self.legacy_card_receipt(order)
        row.confirmed = True
        row.save()
        reversal = reverse_payment(order_id=order.pk, payment_id=row.pk, actor_name="測試", reason="登記錯誤")
        self.assertEqual((reversal.entry_type, reversal.payment_method), (PaymentRecord.EntryType.REVERSAL, "刷卡"))

    def test_switching_to_used_is_blocked_while_card_receipts_are_open(self):
        order = self.regular_order(deposit_amount=Decimal("0"), deposit_method="")
        row = self.receipt(order, method="刷卡", confirmed=True)
        order.transaction_type = USED
        with self.assertRaises(ValidationError) as caught:
            order.save()
        self.assertIn("已有刷卡收款的訂單不能改成中古車交易，請先沖銷或改收款方式。",
                      caught.exception.message_dict["transaction_type"])
        reverse_payment(order_id=order.pk, payment_id=row.pk, actor_name="測試", reason="改收現金")
        order = SalesOrder.objects.get(pk=order.pk)
        order.transaction_type = USED
        order.save()
        self.assertEqual(SalesOrder.objects.get(pk=order.pk).transaction_type, USED)

    def test_regular_order_with_card_receipt_can_change_to_other_types(self):
        order = self.regular_order(deposit_amount=Decimal("0"), deposit_method="")
        self.receipt(order, method="刷卡", confirmed=True)
        order.transaction_type = SalesOrder.TransactionType.TEST_RIDE
        order.save()
        self.assertEqual(SalesOrder.objects.get(pk=order.pk).transaction_type, SalesOrder.TransactionType.TEST_RIDE)


class DocumentPageBase(UsedReceiptBase):
    def setUp(self):
        super().setUp()
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.client.force_login(self.admin)

    def used_ready(self):
        order = self.create_used(used_plate_number="ABC-1234")
        confirm_used_vehicle(order.pk, identifier="", actor_name="測試")
        SalesOrder.objects.filter(pk=order.pk).update(registration_date=TODAY)
        return SalesOrder.objects.get(pk=order.pk)

    def regular_ready(self):
        order = self.make_order(REGULAR)
        store = Store.objects.create(name="示範店", code="T464W")
        vehicle = VehicleInventory.objects.create(vehicle_model=self.model, color=self.color, engine_number="ENG-T464W",
                                                  ownership_store=store, location_store=store)
        order.allocate(vehicle)
        SalesOrder.objects.filter(pk=order.pk).update(registration_date=TODAY, final_plate_number="NEW-0001")
        return SalesOrder.objects.get(pk=order.pk)

    def upload(self, order, **headers):
        return self.client.post(reverse("registration_document_upload", args=[order.pk]), {
            "document_type": "new_license", "file": SimpleUploadedFile("行照.pdf", PDF, content_type="application/pdf")},
            **headers)

    def page(self, order, tab):
        return self.client.get(reverse("order_detail", args=[order.pk]), {"tab": tab}).content.decode()

    def request(self, order):
        return self.client.get(reverse("order_detail", args=[order.pk])).wsgi_request



class TransferDocumentWordingTests(DocumentPageBase):
    def check_documents(self, order, word, other):
        self.assertEqual(self.upload(order).status_code, 302)
        document = order.registration_documents.get()
        self.assertTrue(OrderEvent.objects.filter(order=order, description__startswith=f"已上傳{word}：").exists())
        request = self.request(order)
        titles = [group["title"] for group in collect_order_file_groups(order, request)]
        self.assertIn(word, titles)
        self.assertNotIn(other, titles)
        self.assertIn(word, [folder for folder, _name, _file in zip_entries(order, request)])
        rows = [{"type": "new_license", "label": "行照照片", "required": False, "document": document}]
        slots = [slot for slot in document_slots(order, request, rows) if slot.key.startswith("registration:")]
        self.assertEqual({slot.group for slot in slots}, {word})
        self.assertTrue(all(name.startswith(f"{word}_") for name, _file in order_files(order)
                            if _file.name == document.file.name))
        attachments = self.page(order, "attachments")
        self.assertIn(f"依「其他附件」「{word}」等類別分資料夾", attachments)
        self.assertNotIn(f"依「其他附件」「{other}」等類別分資料夾", attachments)
        registration = self.page(order, "registration")
        self.assertIn(f"確定刪除這份{word}嗎？刪除後無法復原。", registration)
        self.assertNotIn(f"確定刪除這份{other}嗎？", registration)
        self.client.post(reverse("registration_document_delete", args=[order.pk, document.pk]))
        self.assertTrue(OrderEvent.objects.filter(order=order, description__startswith=f"已刪除{word}：").exists())
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.CANCELLED)
        cancelled = SalesOrder.objects.get(pk=order.pk)
        slots = [slot for slot in document_slots(cancelled, request, rows) if slot.key.startswith("registration:")]
        self.assertEqual({slot.closed_note for slot in slots}, {f"已取消或例外結案的訂單無法修改{word}"})

    def test_used_orders_say_transfer_documents(self):
        self.check_documents(self.used_ready(), "過戶文件", "領牌文件")

    def test_regular_orders_still_say_registration_documents(self):
        self.check_documents(self.regular_ready(), "領牌文件", "過戶文件")

    def test_upload_before_vehicle_confirmed_names_the_step(self):
        order = self.create_used()
        response = self.upload(order, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 400)
        # T-469（使用者 2026-12-08 決定）：中古車沒有配車，前半句改「確認車輛資料」。
        self.assertEqual(response.json()["message"], "請先確認車輛資料，再上傳過戶文件。")

    def test_classify_label_follows_the_step_name(self):
        self.assertEqual(classify_route("registration:new_license")[3], "領牌文件／新行照照片")
        self.assertEqual(classify_route("registration:new_license", step_name="過戶")[3], "過戶文件／新行照照片")
        order = self.used_ready()
        attachment = OrderAttachment.objects.create(
            order=order, name="行照.pdf", file=SimpleUploadedFile("行照.pdf", PDF, content_type="application/pdf"))
        self.client.post(reverse("order_attachment_classify", args=[order.pk, attachment.pk]),
                         {"target": "registration:new_license"})
        self.assertTrue(OrderEvent.objects.filter(order=order, description__contains="歸類為 過戶文件／").exists())
        self.assertTrue(RegistrationDocument.objects.filter(order=order).exists())


class ConfirmedDateHelpTests(DocumentPageBase):
    OLD = "車輛結算成本會依機種與實際領牌日期判斷。"
    NEW = "報表依實際過戶日期統計；車輛成本照收支填的收購價，不鎖定。"

    def test_used_confirmed_help_does_not_mention_settlement_cost(self):
        order = self.used_ready()
        self.assertTrue(finish_registration(order, "測試")[0])
        page = self.page(order, "registration")
        self.assertIn(self.NEW, page)
        self.assertNotIn(self.OLD, page)

    def test_regular_confirmed_help_unchanged(self):
        order = self.regular_ready()
        self.assertTrue(finish_registration(order, "測試")[0])
        page = self.page(order, "registration")
        self.assertIn(self.OLD, page)
        self.assertNotIn(self.NEW, page)

    def test_catalog_key_is_hash_of_default_text(self):
        key = "order_detail." + hashlib.sha256(self.NEW.encode()).hexdigest()[:12]
        self.assertEqual(key, "order_detail.6baa7b8ad750")
        self.assertEqual(catalog()[key]["default"], self.NEW)
        self.assertEqual(catalog()["order_detail.b03ace01bdda"]["default"], self.OLD)
