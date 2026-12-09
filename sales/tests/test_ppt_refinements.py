import tempfile
from decimal import Decimal
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader, PdfWriter

from sales.announcement_views import AnnouncementForm
from sales.forms import AccessoryLineForm, PaymentRecordForm, SubsidyDataForm
from sales.models import AccessoryCategory, AnnouncementImage, AnnouncementAttachment, SystemAnnouncement, OrderIntakeAttachment, PaymentRecord, SalesOrder
from sales.services.operations_sync import sync_order_operations
from sales.services.settlement_cost import apply_order_settlement_cost
from sales.tests import test_order_workspace as workspace_fixtures
from sales.tests import test_order_intake as intake_fixtures
from sales.tests import test_order_lifecycle as lifecycle_fixtures


def picture(name="test.png"):
    content = BytesIO()
    Image.new("RGB", (8, 8), "white").save(content, "PNG")
    return SimpleUploadedFile(name, content.getvalue(), content_type="image/png")


def pdf_document(name='document.pdf'):
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    content = BytesIO()
    writer.write(content)
    return SimpleUploadedFile(name, content.getvalue(), content_type='application/pdf')


class PptRefinementTests(TestCase):
    def test_discount_form_ids_are_specific_and_needs_no_reason(self):
        from sales.forms import DiscountRequestForm
        form = DiscountRequestForm(data={'mode': 'amount', 'amount': '900'}, total=91900)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn('reason', form.fields)
        self.assertEqual(form['amount'].id_for_label, 'discount_request_amount')

    setUpTestData = classmethod(workspace_fixtures.OrderWorkspaceTests.setUpTestData.__func__)
    operations_data = workspace_fixtures.OrderWorkspaceTests.operations_data
    post = workspace_fixtures.OrderWorkspaceTests.post

    def setUp(self):
        self.client.force_login(self.admin)
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        settings = override_settings(MEDIA_ROOT=media.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def test_inline_announcement_keeps_audience_sorts_and_audits(self):
        item = SystemAnnouncement.objects.create(title="舊標題", body="文字", published=True, audience="selected", starts_at=timezone.now())
        item.recipients.add(self.staff)
        first = AnnouncementImage.objects.create(announcement=item, image=picture("one.png"))
        second = AnnouncementImage.objects.create(announcement=item, image=picture("two.png"))
        url = reverse("announcement_detail", args=[item.pk])
        response = self.client.post(url, {"title": "新版", "body": "圖文內容", "expected_version": item.version, "image_order": f"{second.pk},{first.pk}"})
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["inline_form"].errors)
        item.refresh_from_db()
        self.assertEqual(item.title, "新版")
        self.assertEqual(item.audience, "selected")
        self.assertEqual(list(item.recipients.all()), [self.staff])
        self.assertTrue(item.published)
        self.assertEqual(list(item.images.values_list("pk", flat=True)), [second.pk, first.pk])
        self.assertEqual(item.revisions.count(), 1)
        stale = self.client.post(url, {"title": "stale", "body": "x", "expected_version": 1, "image_order": f"{first.pk},{second.pk}"})
        self.assertEqual(stale.status_code, 409)
        self.client.force_login(self.staff)
        page = self.client.get(url)
        self.assertNotContains(page, "data-announcement-edit")
        self.assertLess(page.content.index(b'class="announcement-images"'), page.content.index(b'class="announcement-body"'))
        self.assertEqual(self.client.post(url, {"title": "forged"}).status_code, 403)

    def test_attachment_and_image_download_enforce_audience(self):
        item = SystemAnnouncement.objects.create(title="私有", body="x", published=True, audience="selected")
        attachment = AnnouncementAttachment.objects.create(announcement=item, file=SimpleUploadedFile("notes.txt", b"example"), name="notes.txt")
        image = AnnouncementImage.objects.create(announcement=item, image=picture())
        for route, pk, query in (("announcement_attachment", attachment.pk, ""), ("announcement_image", image.pk, "?download=1")):
            self.client.force_login(self.admin)
            response = self.client.get(reverse(route, args=[pk]) + query)
            self.assertEqual(response.status_code, 200)
            self.assertIn("attachment", response["Content-Disposition"])
            self.assertTrue(b"".join(response.streaming_content))
            self.client.force_login(self.staff)
            self.assertEqual(self.client.get(reverse(route, args=[pk]) + query).status_code, 404)

    def test_announcement_rejects_foreign_image_order_and_unsafe_attachment(self):
        data = {"title": "x", "body": "x", "expected_version": 0, "starts_at": "2026-09-21T10:00", "audience": "all", "image_order": "999"}
        form = AnnouncementForm(data, {"attachments_upload": SimpleUploadedFile("bad.html", b"<script>x</script>", content_type="text/html")})
        self.assertFalse(form.is_valid())

    def test_custom_accessory_open_to_everyone_and_keeps_fee(self):
        data = {"custom_name": "臨時手機架", "quantity": 2, "line_type": "purchase", "amount": 900, "labor_fee": 100}
        form = AccessoryLineForm(data, allow_manual=True)
        self.assertTrue(form.is_valid(), form.errors)
        line = form.save(commit=False)
        self.assertEqual(line.name, "臨時手機架")
        self.assertEqual(line.line_total, 2000)
        # 1.70.1：清單找不到的配件所有人都可自行填寫名稱與售價。
        everyone = AccessoryLineForm(data, allow_manual=False)
        self.assertTrue(everyone.is_valid(), everyone.errors)
        self.assertFalse(everyone.cleaned_data.get("DELETE"))
        self.assertEqual(everyone.save(commit=False).line_total, 2000)

    def test_manual_cost_survives_sync(self):
        data = self.operations_data()
        data["operations-vehicle_cost"] = "55000"
        data["operations-change_reason"] = "核對進貨金額"
        response = self.post("order_operations", data)
        self.assertEqual(response.status_code, 200, response.content)
        self.order.refresh_from_db()
        apply_order_settlement_cost(self.order)
        self.order.operations.refresh_from_db()
        self.assertEqual(self.order.operations.vehicle_cost, 55000)
        self.assertTrue(self.order.operations.vehicle_cost_manual)

    def test_receipt_proof_has_authorized_preview_link(self):
        payment = self.order.payment_records.get(system_key='balance')
        payment.proof = picture('receipt.png')
        payment.save()
        response = self.client.get(reverse('order_detail', args=[self.order.pk]))
        url = reverse('protected_media', args=['payment', payment.pk, 'proof'])
        self.assertContains(response, url)
        self.assertContains(response, 'data-preview-name="' + payment.proof.name + '"')
        download = self.client.get(url)
        self.assertEqual(download.status_code, 200)
        self.assertTrue(b"".join(download.streaming_content))

    @override_settings(X_FRAME_OPTIONS='DENY')
    def test_pdf_preview_allows_only_same_origin_and_keeps_authentication(self):
        self.order.signed_contract = pdf_document()
        self.order.save()
        attachment = OrderIntakeAttachment.objects.create(order=self.order, kind='supplement', file=pdf_document('intake.pdf'), name='intake.pdf', checksum='pdf-test', uploaded_by=self.admin)
        urls = [reverse('protected_media', args=['order', self.order.pk, 'signed_contract']) + '?preview=1', reverse('order_intake_attachment', args=[attachment.pk]) + '?preview=1']
        for url in urls:
            response = self.client.get(url)
            self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')
            self.assertEqual(response['Content-Security-Policy'], "frame-ancestors 'self'")
            self.assertIn('no-store', response['Cache-Control'])
            self.assertTrue(b''.join(response.streaming_content))
        self.assertEqual(self.client.get(reverse('order_detail', args=[self.order.pk]))['X-Frame-Options'], 'DENY')
        self.client.logout()
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 302)

    def test_new_installment_receivable_and_manual_override(self):
        self.order.cash_receivable_v2 = True
        self.order.payment_type = "installment"
        self.order.plate_insurance_fee = 2600
        self.order.deposit_amount = 600
        self.order.calculated_balance = self.order.calculate_balance()
        self.order.actual_balance = self.order.calculated_balance
        self.order.save()
        sync_order_operations(self.order.pk, update_receivables=True)
        balance = self.order.payment_records.get(system_key="balance")
        self.assertEqual(balance.expected_amount, 2000)
        self.assertEqual(balance.received_amount, 0)
        # 1.86.3x（使用者 2026-10-21 T-46）：應收一律照系統計算，表單不接受人工覆寫。
        data = {"expected_amount": "1800", "expected_amount_override_reason": "核定優惠", "received_amount": ""}
        form = PaymentRecordForm(data, instance=balance)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        sync_order_operations(self.order.pk, update_receivables=True)
        balance.refresh_from_db()
        self.assertEqual(balance.expected_amount, 2000)
        self.assertFalse(balance.expected_amount_overridden)

    def test_inline_discount_authority_revision_and_no_finance_side_effects(self):
        before = self.order.operations.actual_disbursement
        response = self.post("order_discount_request", {"mode": "amount", "amount": 1000, "reason": "成交折讓", "_order_revision": self.order.revision})
        self.assertEqual(response.status_code, 200, response.content)
        self.order.refresh_from_db()
        self.assertEqual(self.order.approved_discount_amount, 1000)
        self.assertEqual(self.order.operations.actual_disbursement, before)
        self.assertEqual(self.post("order_discount_request", {"mode": "amount", "amount": 1, "reason": "stale", "_order_revision": -1}).status_code, 409)
        self.client.force_login(self.staff)
        self.assertEqual(self.post("order_discount_request", {}).status_code, 403)

    def test_deposit_edit_updates_balance_without_inventing_receipt(self):
        self.order.cash_receivable_v2 = True
        self.order.save()
        deposit = PaymentRecord.objects.create(order=self.order, system_key="deposit", item_name="訂金")  # T-125：沒有訂金就不建訂金列；這裡模擬 1.86.73 前已建立的訂金列。
        data = self.operations_data()
        index = next(i for i in range(int(data['payments-TOTAL_FORMS'])) if data.get(f'payments-{i}-id') == str(deposit.pk))
        # 1.86.3x（T-46）：收支頁不能改應收；訂金請在「訂金」步驟修改。
        data[f'payments-{index}-expected_amount'] = '1000'
        data[f'payments-{index}-expected_amount_override_reason'] = '另收訂金'
        response = self.post('order_operations', data)
        self.assertEqual(response.status_code, 200, response.content)
        self.order.refresh_from_db()
        deposit.refresh_from_db()
        self.assertEqual(self.order.actual_balance, 70000)
        self.assertEqual((deposit.expected_amount, deposit.received_amount), (0, 0))
        self.assertEqual(self.order.payment_records.get(system_key='balance').expected_amount, 70000)

    def test_deleting_system_payment_rebuilds_it_as_unreceived(self):
        # 1.86.3x（使用者 2026-10-21 T-47）：系統收款列也能刪，刪除後由同步重建為未收的應收列。
        data = self.operations_data()
        removed = data['payments-0-id']
        key = PaymentRecord.objects.get(pk=removed).system_key
        data['payments-0-DELETE'] = 'on'
        response = self.post('order_operations', data)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(self.order.payment_records.filter(pk=removed).exists())
        self.assertTrue(self.order.payment_records.filter(system_key=key, confirmed=False).exists())

    def test_confirming_lender_receipt_updates_financial_single_source(self):
        self.order.payment_type = 'installment'
        self.order.cash_receivable_v2 = True
        self.order.save()
        data = self.operations_data()
        payment = self.order.payment_records.get(system_key='installment_disbursement')
        index = next(i for i in range(int(data['payments-TOTAL_FORMS'])) if data.get(f'payments-{i}-id') == str(payment.pk))
        data[f'payments-{index}-received_amount'] = '63000'
        data[f'payments-{index}-received_on'] = '2026-09-21'
        data[f'payments-{index}-confirmed'] = 'on'
        response = self.post('order_operations', data)
        self.assertEqual(response.status_code, 200, response.content)
        self.order.operations.refresh_from_db()
        self.assertEqual(self.order.operations.actual_disbursement, 63000)
        self.assertEqual(self.order.operations.payment_disbursement_snapshot['payment_id'], payment.pk)

    def test_same_owner_subsidy_uses_existing_documents_without_copying(self):
        self.order.old_owner_same_as_owner = True
        self.order.id_front = picture("front.png")
        self.order.id_back = picture("back.png")
        self.order.save()
        attachment = OrderIntakeAttachment.objects.create(order=self.order, kind="owner_bankbook", file=picture("bank.png"), name="bank.png", checksum="x", uploaded_by=self.admin)
        evidence = self.order.subsidy_intake_evidence()
        self.assertEqual(set(evidence), {"old_owner_id_front", "old_owner_id_back", "old_owner_bankbook", "new_owner_bankbook"})
        self.assertIn(str(attachment.pk), evidence["old_owner_bankbook"]["url"])
        self.assertIn(str(attachment.pk), evidence["new_owner_bankbook"]["url"])
        self.assertNotIn(attachment, self.order.owner_area_intake_attachments)
        form = SubsidyDataForm(instance=self.order)
        self.assertEqual(form["old_owner_name"].value(), self.order.owner_name)
        response = self.client.get(reverse("order_intake_attachment", args=[attachment.pk]) + "?preview=1")
        self.assertEqual(response.status_code, 200)
        self.assertIn("inline", response["Content-Disposition"])
        self.assertTrue(b"".join(response.streaming_content))

    def test_print_uses_saved_customer_receivable_and_removes_description_column(self):
        from sales.services.order_contract_pdf import build_order_contract_pdf
        self.order.payment_type = "installment"
        self.order.actual_balance = Decimal("75000")
        self.order.deposit_amount = Decimal("2000")
        self.order.installment_amount = Decimal("70000")
        self.order.payment_records.filter(system_key="balance").update(expected_amount=5000)
        pdf = build_order_contract_pdf(self.order)
        text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(pdf)).pages)
        self.assertIn("5,000", text)
        self.assertNotIn("說明\n數量", text)


    def test_saved_balance_is_shared_by_summary_and_pdf_without_mutation(self):
        from sales.services.order_contract_pdf import build_order_contract_pdf
        SalesOrder.objects.filter(pk=self.order.pk).update(payment_type='installment', cash_receivable_v2=True, actual_balance=90008, installment_amount=0, installment_periods=24, installment_monthly=3742, deposit_amount=0)
        self.order.refresh_from_db()
        self.order.payment_records.filter(system_key='balance').update(expected_amount=208, expected_amount_overridden=True)
        self.assertEqual(self.order.customer_balance_due, 208)
        text = '\n'.join(page.extract_text() for page in PdfReader(BytesIO(build_order_contract_pdf(self.order, version='table'))).pages)
        # 訂購單不再印分期還款總額（每期×期數），改列車價分期金額（使用者 2026-10-20）。
        self.assertNotIn('89,808', text)
        self.assertNotIn('分期還款總額', text)
        self.assertIn('車價分期金額', text)
        flat = text.replace(chr(10), ' ')
        self.assertIn('分期外應收 $208', flat)
        self.assertIn('尾款 $208', flat)
        self.assertNotIn('$90,008', text)
        # 新版（T-467 預設）：同一組金額，車價分期列名改「車價分期（由分期公司付）」。
        text = '\n'.join(page.extract_text() for page in PdfReader(BytesIO(build_order_contract_pdf(self.order))).pages)
        flat = ' '.join(text.split())
        self.assertNotIn('89,808', text)
        self.assertNotIn('分期還款總額', text)
        self.assertIn('車價分期（由分期公司付）', flat)
        self.assertIn('分期外應收 $208', flat)
        self.assertIn('尾款 （應收） $208', flat)
        self.assertNotIn('$90,008', text)
        response = self.client.get(reverse('order_detail', args=[self.order.pk]))
        balance = response.content.decode().split('aria-label="尾款"', 1)[1].split("</section>", 1)[0]
        self.assertRegex(balance, r'<span>尾款</span><strong[^>]*>\$(<b[^>]*>)?208<')
        self.order.refresh_from_db()
        self.assertEqual(self.order.actual_balance, 90008)

    def test_missing_payment_uses_legacy_or_new_default_and_clamps_zero(self):
        from sales.services.customer_receivable import customer_balance
        from sales.models import AccessoryLine
        self.order.payment_records.all().delete()
        self.order.payment_type = 'installment'
        self.order.actual_balance = Decimal('75000')
        self.order.installment_amount = Decimal('70000')
        self.order.cash_receivable_v2 = False
        self.assertEqual(customer_balance(self.order), 5000)
        self.order.cash_receivable_v2 = True
        self.order.plate_insurance_fee = Decimal('200')
        self.order.deposit_amount = Decimal('100')
        AccessoryLine.objects.create(order=self.order, name='測試', quantity=1, amount=208, labor_fee=0)
        self.assertEqual(customer_balance(self.order), 308)
        self.order.deposit_amount = Decimal('1000')
        self.assertEqual(customer_balance(self.order), 0)

    def test_other_accessory_requires_name_and_gift_is_zero(self):
        # T-153：自行填寫名稱要選類別。
        data = dict(accessory_category=AccessoryCategory.objects.get(name='其他').pk, accessory_product='other',
                    custom_name='手機架', quantity=1, line_type='gift', amount=999, labor_fee=50)
        form = AccessoryLineForm(data=data, allow_manual=True)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['amount'], 0)
        self.assertEqual(form.cleaned_data['labor_fee'], 0)
        everyone = AccessoryLineForm(data=data, allow_manual=False)
        self.assertTrue(everyone.is_valid(), everyone.errors)
        self.assertEqual(everyone.cleaned_data['amount'], 0)
        self.assertIn('自行填寫名稱', str(everyone['accessory_product']))
        missing = AccessoryLineForm(data={**data, 'custom_name': ''}, allow_manual=True)
        self.assertFalse(missing.is_valid())
        self.assertIn('custom_name', missing.errors)
        self.assertFalse(missing.cleaned_data.get('DELETE'))

    def test_same_owner_new_form_default_and_existing_value(self):
        from sales.forms import SalesOrderForm
        # T-84：改問「新舊車主不同人」，新單預設不勾（＝同一人），既有訂單反向帶入。
        self.assertFalse(SalesOrderForm()['old_owner_different'].value())
        self.order.old_owner_same_as_owner = False
        self.assertTrue(SalesOrderForm(instance=self.order)['old_owner_different'].value())
        self.order.old_owner_same_as_owner = True
        self.assertFalse(SalesOrderForm(instance=self.order)['old_owner_different'].value())


class CustomerBalanceDeliveryTests(TestCase):
    setUp = lifecycle_fixtures.OrderLifecycleTests.setUp
    make_order = lifecycle_fixtures.OrderLifecycleTests.make_order

    def test_delivery_uses_adjusted_receivable_and_rejects_short_or_unconfirmed(self):
        from django.core.exceptions import ValidationError
        order, vehicle = self.make_order(deposit=0)
        SalesOrder.objects.filter(pk=order.pk).update(payment_type='installment', installment_status='approved', cash_receivable_v2=True, actual_balance=90008, balance_adjustment_reason='隔離測試的歷史總額', installment_amount=0, registration_completed_at=timezone.now(), status=SalesOrder.Status.DELIVERY_PENDING)
        order.refresh_from_db()
        from sales.models import PaymentRecord
        from sales.services.payment_ledger import reverse_payment
        payment = order.payment_records.get(system_key='balance')
        payment.expected_amount = 208
        payment.expected_amount_overridden = True
        payment.received_amount = 207
        payment.confirmed = True
        payment.save()
        with self.assertRaises(ValidationError):
            order.complete_delivery(timezone.now(), 'admin')
        # 已入帳的短收只能沖銷後重新登記；未確認的更正列仍不能放行交付。
        reverse_payment(order_id=order.pk, payment_id=payment.pk, actor_name='admin', reason='短收登記錯誤')
        corrected = PaymentRecord.objects.create(order=order, item_name='尾款更正', received_amount=208,
                                                 received_on=timezone.localdate(), payment_method='現金')
        with self.assertRaises(ValidationError):
            order.complete_delivery(timezone.now(), 'admin')
        corrected.confirmed = True
        corrected.save()
        order.complete_delivery(timezone.now(), 'admin')
        order.refresh_from_db()
        self.assertTrue(order.is_delivered)


class IntakeRefinementTests(TestCase):
    setUp = intake_fixtures.OrderIntakeTests.setUp
    image = intake_fixtures.OrderIntakeTests.image
    complete_data = intake_fixtures.OrderIntakeTests.complete_data
    submit = intake_fixtures.OrderIntakeTests.submit

    def test_trade_in_choice_and_optional_bank_documents_survive_creation(self):
        # 2026-10-22 T-80：不再選「是否有汰舊」，勾到汰舊類補助方案就是有汰舊。
        from sales.models import SubsidyProgram
        program = SubsidyProgram.objects.update_or_create(name="汰舊換新", defaults={"category": "other", "requires_old_vehicle": True, "active": True})[0]
        response = self.submit(subsidy_programs=[str(program.pk)], subsidy_programs_present="1",
                               owner_bankbook=self.image("bank.png"), old_id_front=self.image("old.png"))
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
        order = SalesOrder.objects.get()
        self.assertTrue(order.cash_receivable_v2)
        self.assertTrue(order.is_trade_in_subsidy)
        self.assertTrue(order.old_owner_same_as_owner)
        self.assertEqual(set(order.intake_attachments.values_list("kind", flat=True)), {"owner_bankbook", "old_id_front"})

    def test_no_trade_in_does_not_check_different_owner(self):
        self.submit(trade_in_intent="no", old_owner_different="on")
        order = SalesOrder.objects.get()
        self.assertFalse(order.is_trade_in_subsidy)
        self.assertTrue(order.old_owner_same_as_owner)
