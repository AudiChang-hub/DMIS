import io
import json
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import Client
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from sales.models import (
    DraftFieldState,
    OrderDraft,
    SalesOrder,
    VehicleColor,
    VehicleModel,
)
from sales.tests.order_form_page import order_form_text


class OrderDraftTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="draft-user", password="test-pass-123"
        )
        self.client.force_login(self.user)
        self.model = VehicleModel.objects.create(
            brand="測試", name="125", energy_type=VehicleModel.EnergyType.GAS
        )
        self.color = VehicleColor.objects.create(
            vehicle_model=self.model, name="白"
        )

    def image(self, name):
        content = io.BytesIO()
        Image.new("RGB", (4, 4), "white").save(content, format="PNG")
        return SimpleUploadedFile(
            name, content.getvalue(), content_type="image/png"
        )

    def complete_data(self):
        return {
            "source_type": "store",
            "source": "",
            "owner_type": "local",
            "owner_name": "測試車主",
            "owner_name_en": "",
            "owner_phone": "0912345678",
            "owner_email": "",
            "owner_birth_date": "1990-01-01",
            "owner_nationality": "",
            "owner_address": "測試地址",
            "owner_id_number": "A123456789",
            "residence_expiry": "",
            "id_verified": "on",
            "vehicle_model": str(self.model.pk),
            "color": str(self.color.pk),
            "payment_type": "cash",
            "vehicle_price": "79800",
            "plate_insurance_fee": "0",
            "installment_opening_fee": "0",
            "deposit_amount": "0",
            "deposit_date": "",
            "deposit_method": "",
            "installment_company": "",
            "installment_amount": "0",
            "installment_periods": "0",
            "installment_monthly": "0",
            "installment_applied_on": "",
            "installment_status": "",
            "installment_decided_on": "",
            "trade_in_plate": "",
            "subsidy_type": "",
            "old_vehicle_valuation": "0",
            "old_vehicle_tax": "0",
            "plate_choice": "none",
            "watched_numbers": "",
            "plate_preference_note": "",
            "delivery_method": "store_pickup",
            "delivery_destination": "",
            "note": "",
            "accessories-TOTAL_FORMS": "1",
            "accessories-INITIAL_FORMS": "0",
            "accessories-MIN_NUM_FORMS": "0",
            "accessories-MAX_NUM_FORMS": "1000",
            "accessories-0-name": "",
            "accessories-0-quantity": "1",
            "accessories-0-line_type": "purchase",
            "accessories-0-amount": "0",
            "accessories-0-note": "",
            "other_fees-TOTAL_FORMS": "2",
            "other_fees-INITIAL_FORMS": "0",
            "other_fees-MIN_NUM_FORMS": "0",
            "other_fees-MAX_NUM_FORMS": "1000",
            "other_fees-0-name": "文件處理",
            "other_fees-0-amount": "500",
            "other_fees-1-name": "運送費",
            "other_fees-1-amount": "200",
        }

    def test_autosave_creates_and_updates_draft_with_conflict_protection(self):
        create_page = self.client.get(reverse("order_create"))
        create_text = order_form_text(create_page)
        self.assertIn('id="draft-delete-button"', create_text)
        self.assertIn('id="draft-delete-form"', create_text)
        self.assertIn("enableDraftDelete(data.id)", create_text)
        self.assertIn('id="draft-delete-button"', create_text)
        self.assertIn("hidden", create_text)

        response = self.client.post(
            reverse("draft_save"),
            {
                "owner_name": "測試車主",
                "id_front": self.image("front.png"),
                "id_back": self.image("back.png"),
            },
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["revision"], 1)
        draft = OrderDraft.objects.get(pk=payload["id"])
        self.assertEqual(draft.data["owner_name"], "測試車主")
        self.assertTrue(draft.id_front)
        self.assertTrue(draft.id_back)
        self.assertEqual(
            payload["updated_at"],
            timezone.localtime(draft.updated_at).strftime("%H:%M"),
        )
        self.assertIn(str(draft.pk), payload["edit_url"])

        updated = self.client.post(
            reverse("draft_save"),
            {
                "_draft_id": str(draft.pk),
                "_draft_revision": "1",
                "owner_name": "更新名稱",
            },
        )
        self.assertEqual(updated.json()["revision"], 2)

        conflict = self.client.post(
            reverse("draft_save"),
            {
                "_draft_id": str(draft.pk),
                "_draft_revision": "1",
                "owner_name": "舊頁面內容",
            },
        )
        self.assertEqual(conflict.status_code, 409)
        draft.refresh_from_db()
        self.assertEqual(draft.data["owner_name"], "更新名稱")
        self.assertTrue(draft.id_front)
        self.assertTrue(draft.id_back)

    def test_draft_can_resume_and_convert_to_formal_order(self):
        draft = OrderDraft.objects.create(
            data=self.complete_data(),
            id_front=self.image("front.png"),
            id_back=self.image("back.png"),
            created_by=self.user.username,
            updated_by=self.user.username,
        )

        resume = self.client.get(reverse("order_create"), {"draft": draft.pk})
        self.assertContains(resume, "訂單精靈")
        self.assertContains(resume, "測試車主")
        self.assertContains(resume, "已暫存正面照片")
        self.assertContains(resume, 'data-select-file="id_id_front"')
        self.assertContains(resume, "has-saved-photo")

        post_data = self.complete_data()
        post_data.update(
            {"_draft_id": str(draft.pk), "_draft_revision": str(draft.revision)}
        )
        response = self.client.post(reverse("order_create"), post_data)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(OrderDraft.objects.filter(pk=draft.pk).exists())
        order = SalesOrder.objects.get(owner_name="測試車主")
        # 開單者即接單人（2026-10-16）：建立後直接進入待配車。
        self.assertEqual(order.status, SalesOrder.Status.ALLOCATION_PENDING)
        self.assertEqual((order.submitted_by, order.accepted_by), (self.user, self.user))
        self.assertTrue(order.id_front)
        self.assertTrue(order.id_back)
        self.assertEqual(order.accessories.count(), 0)
        self.assertEqual(order.other_fees.count(), 2)
        self.assertEqual(order.calculate_balance(), 80500)

    def test_cash_order_accepts_blank_installment_and_other_fee_rows(self):
        data = self.complete_data()
        for field_name in (
            "installment_company",
            "installment_periods",
            "installment_opening_fee",
            "installment_monthly",
        ):
            data[field_name] = ""
        data.update(
            {
                "other_fees-TOTAL_FORMS": "1",
                "other_fees-0-name": "",
                "other_fees-0-amount": "",
            }
        )
        draft = OrderDraft.objects.create(
            data=data,
            id_front=self.image("front.png"),
            id_back=self.image("back.png"),
            created_by=self.user.username,
        )
        self.client.get(reverse("order_create"), {"draft": draft.pk})
        data.update(
            {"_draft_id": str(draft.pk), "_draft_revision": str(draft.revision)}
        )

        response = self.client.post(reverse("order_create"), data)

        self.assertEqual(response.status_code, 302)
        order = SalesOrder.objects.get(owner_name="測試車主")
        self.assertEqual(order.installment_periods, 0)
        self.assertEqual(order.other_fees.count(), 0)

    def test_order_creation_normalizes_blank_registration_totals_before_registration(self):
        data = self.complete_data()
        data.update(
            {
                "registration_date": "",
                "registration_calculated_total": "",
                # 油車牌險費必填（2026-10-15），由人員依實收輸入；試算與動保留空仍正規化為 0。
                "plate_insurance_fee": "0",
                "lien_registration_fee": "",
            }
        )
        draft = OrderDraft.objects.create(
            data=data,
            id_front=self.image("front.png"),
            id_back=self.image("back.png"),
            created_by=self.user.username,
        )
        self.client.get(reverse("order_create"), {"draft": draft.pk})
        data.update(
            {"_draft_id": str(draft.pk), "_draft_revision": str(draft.revision)}
        )

        response = self.client.post(reverse("order_create"), data)

        self.assertEqual(response.status_code, 302)
        order = SalesOrder.objects.get(owner_name="測試車主")
        self.assertEqual(order.registration_calculated_total, 0)
        self.assertEqual(order.plate_insurance_fee, 0)
        self.assertFalse(OrderDraft.objects.filter(pk=draft.pk).exists())

    def test_autosave_is_blocked_for_another_editing_session(self):
        draft = OrderDraft.objects.create(
            data={"owner_name": "伺服器最新姓名"},
            created_by=self.user.username,
        )
        self.client.post(reverse("draft_presence", args=[draft.pk]))
        second_user = get_user_model().objects.create_user(
            username="other-editor-lock", password="test-pass-123"
        )
        second_client = Client()
        second_client.force_login(second_user)
        response = second_client.post(
            reverse("draft_save"),
            {
                "_draft_id": str(draft.pk),
                "_draft_revision": str(draft.revision),
                "owner_name": "較舊頁面姓名",
            },
        )

        self.assertEqual(response.status_code, 423)
        self.assertTrue(response.json()["locked"])
        draft.refresh_from_db()
        self.assertEqual(draft.data["owner_name"], "伺服器最新姓名")

    def test_delete_draft_removes_saved_photos(self):
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                draft = OrderDraft.objects.create(
                    data={"owner_name": "待刪除"},
                    id_front=self.image("front.png"),
                    created_by=self.user.username,
                )
                photo_path = Path(draft.id_front.path)
                self.assertTrue(photo_path.exists())

                response = self.client.post(reverse("draft_delete", args=[draft.pk]))

                self.assertRedirects(response, reverse("dashboard"))
                self.assertFalse(OrderDraft.objects.filter(pk=draft.pk).exists())
                self.assertFalse(photo_path.exists())

    def test_ajax_delete_draft_returns_redirect_and_removes_draft(self):
        draft = OrderDraft.objects.create(
            data={"owner_name": "首次暫存後刪除"},
            created_by=self.user.username,
        )

        response = self.client.post(
            reverse("draft_delete", args=[draft.pk]),
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"ok": True, "redirect_url": reverse("dashboard")},
        )
        self.assertFalse(OrderDraft.objects.filter(pk=draft.pk).exists())

    def test_presence_warns_another_editor_and_can_be_released(self):
        draft = OrderDraft.objects.create(
            data={"owner_name": "多人編輯測試"},
            created_by=self.user.username,
        )
        first = self.client.post(reverse("draft_presence", args=[draft.pk]))
        self.assertTrue(first.json()["mine"])
        self.assertEqual(first.json()["editing_by"], self.user.username)

        second_user = get_user_model().objects.create_user(
            username="other-editor", password="test-pass-123"
        )
        second_client = Client()
        second_client.force_login(second_user)
        occupied = second_client.post(reverse("draft_presence", args=[draft.pk]))
        self.assertFalse(occupied.json()["mine"])
        self.assertEqual(occupied.json()["editing_by"], self.user.username)

        released = self.client.post(
            reverse("draft_presence", args=[draft.pk]), {"action": "release"}
        )
        self.assertFalse(released.json()["active"])
        claimed = second_client.post(reverse("draft_presence", args=[draft.pk]))
        self.assertTrue(claimed.json()["mine"])
        self.assertEqual(claimed.json()["editing_by"], second_user.username)
