"""T-451 補助文件裁切／旋轉（使用者 2026-12-08 選 B 案＋三題）。

- 舊車主身分證正反面（補助文件、沿用的下訂附件）用證件模式：85.6×54、沒存參數時自動偵測，可「套用並重新辨識」。
- 其他圖片型補助文件（存摺、行照、報廢證明、回收管制聯、聲明書、其他）用文件模式：自由比例，沒存參數照舊顯示原檔。
- 補助區「新車主」的身分證改顯示「車主與證件」裁好的卡片（只改顯示）。
- 只存參數（SubsidyDocument.crop、OrderIntakeAttachment.crop），原檔不改；替換檔案時參數作廢。
- 新車主證件的裁切、OCR、身分證影本列印不變（守門）。
示範資料都是合成的（測試車主／測試舊車主），不含真實個資。
"""
import io
import json
from unittest.mock import patch

import numpy as np
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.management.commands.check_migration_compat import migration_issues
from sales.models import OrderEvent, OrderIntakeAttachment, SalesOrder, SubsidyDocument
from sales.services import document_crop, id_card_crop
from sales.tests import id_card_synthetic as synthetic
from sales.tests.test_subsidy_doc_layout_t428 import T428Helpers

T = SubsidyDocument.DocumentType
SCENE = (1600, 1200)
PAPER = [[400, 150], [1100, 180], [1080, 1080], [380, 1050]]  # 直式紙張（約 700×900）貼在照片上的四角


def id_jpeg(side="front"):
    return synthetic.jpeg_bytes(synthetic.scene(side))


def paper_jpeg():
    """合成的直式文件：白紙、上半部一條深色字列（看得出上下），貼在深色桌面上。"""
    sheet = np.full((900, 700, 3), 240, np.uint8)
    sheet[60:110, 60:640] = (30, 30, 30)
    image = synthetic.background(SCENE)
    return synthetic.jpeg_bytes(synthetic.paste(image, sheet, PAPER))


def paper_params(turn=0):
    return id_card_crop.params_from_pixels(PAPER, turn, SCENE, "manual")


def card_params(turn=0):
    return id_card_crop.params_from_pixels(synthetic.TILTED, turn, SCENE, "manual")


def streamed(response):
    """FileResponse 讀完要關檔，Windows 才刪得掉暫存的 media 資料夾。

    讀完 streaming_content 時，Django test client 的 closing_iterator_wrapper 會在暫時解除
    close_old_connections 的狀態下呼叫 response.close() 關檔。不要自己再 response.close()：
    那會觸發 request_finished → close_old_connections，在 PostgreSQL 上關掉測試交易中的連線，
    同一個 TestCase 之後的測試都會 "the connection is closed"（SQLite 記憶體資料庫不會真的關，本機測不出）。
    """
    return b"".join(response.streaming_content)


def jpeg_size(content):
    with Image.open(io.BytesIO(content)) as image:
        return image.format, image.size


class CropHelpers(T428Helpers):
    def setUp(self):
        super().setUp()
        self.order = self.trade_in_order(different=True)

    def image_document(self, document_type, content, name=None, order=None):
        name = name or f"{document_type}.jpg"
        document = SubsidyDocument(order=order or self.order, document_type=document_type, name="", uploaded_by="測試")
        document.file.save(name, ContentFile(content), save=False)
        document.save()
        return document

    def image_intake(self, kind, content, order=None):
        attachment = OrderIntakeAttachment(order=order or self.order, kind=kind, uploaded_by=self.user,
                                           name=f"{kind}.jpg", checksum="0" * 64)
        attachment.file.save(f"{kind}.jpg", ContentFile(content), save=False)
        attachment.save()
        return attachment

    def crop_url(self, document):
        return reverse("subsidy_document_crop", args=[document.order_id, document.pk])

    def save_crop(self, document, params, **extra):
        return self.client.post(self.crop_url(document), {"crop": json.dumps(params), **extra},
                                HTTP_X_REQUESTED_WITH="XMLHttpRequest")


class DocumentModeServiceTests(TestCase):
    def test_output_ratio_follows_the_four_sides_and_turn(self):
        params = paper_params()
        width, height = document_crop.document_size(params)
        self.assertLess(width, height)  # 直式文件照直式輸出，不硬轉成橫式
        self.assertAlmostEqual(width / height, 700.6 / 900.2, delta=0.01)
        self.assertLessEqual(max(width, height), document_crop.DOCUMENT_LONG_EDGE)
        sideways = document_crop.document_size(paper_params(turn=1))
        self.assertAlmostEqual(sideways[0] / sideways[1], height / width, delta=0.02)

    def test_apply_document_crop_straightens_the_sheet(self):
        image = id_card_crop.open_oriented(paper_jpeg())
        output = document_crop.apply_document_crop(image, paper_params())
        self.assertEqual(output.size, document_crop.document_size(paper_params()))
        pixels = np.asarray(output)
        top, middle = pixels[: pixels.shape[0] // 8].mean(), pixels[pixels.shape[0] // 2].mean()
        self.assertLess(top, middle)  # 字列在上：沒有轉反
        upside_down = np.asarray(document_crop.apply_document_crop(image, paper_params(turn=2)))
        self.assertGreater(upside_down[: upside_down.shape[0] // 8].mean(), upside_down[-upside_down.shape[0] // 8:].mean())

    def test_kinds(self):
        def doc(document_type, name):
            document = SubsidyDocument(document_type=document_type)
            document.file.name = name
            return document

        self.assertEqual(document_crop.subsidy_kind(doc(T.OLD_OWNER_ID_FRONT, "a.jpg")), ("card", "front"))
        self.assertEqual(document_crop.subsidy_kind(doc(T.OLD_OWNER_ID_BACK, "a.PNG")), ("card", "back"))
        for document_type in (T.OLD_OWNER_BANKBOOK, T.NEW_OWNER_BANKBOOK, T.OLD_VEHICLE_REGISTRATION,
                              T.SCRAP_CERTIFICATE, T.RECYCLING_RECEIPT, T.OWNER_DECLARATION, T.OTHER):
            self.assertEqual(document_crop.subsidy_kind(doc(document_type, "a.webp")), ("document", None), document_type)
        self.assertEqual(document_crop.subsidy_kind(doc(T.OLD_OWNER_ID_FRONT, "a.pdf")), (None, None))
        for kind, expected in (("old_id_front", ("card", "front")), ("old_id_back", ("card", "back")),
                               ("old_bankbook", ("document", None)), ("owner_bankbook", ("document", None)),
                               ("installment", (None, None)), ("supplement", (None, None))):
            attachment = OrderIntakeAttachment(kind=kind, name="a.jpg")
            attachment.file.name = "a.jpg"
            self.assertEqual(document_crop.intake_kind(attachment), expected, kind)


class SaveAndServeTests(CropHelpers):
    def test_document_crop_is_saved_without_touching_the_file(self):
        self.login_admin()
        document = self.image_document(T.OLD_OWNER_BANKBOOK, paper_jpeg())
        original = document.file.read()
        response = self.save_crop(document, paper_params())
        self.assertEqual(response.status_code, 200, response.content)
        document.refresh_from_db()
        self.assertEqual(document.crop["corners"], paper_params()["corners"])
        self.assertEqual(document.crop["mode"], "manual")
        with document.file.open("rb") as handle:
            self.assertEqual(handle.read(), original)
        self.assertTrue(OrderEvent.objects.filter(order=self.order, event_type="id_crop_adjusted").exists())

    def test_params_for_another_photo_size_are_rejected(self):
        self.login_admin()
        document = self.image_document(T.SCRAP_CERTIFICATE, paper_jpeg())
        wrong = {**paper_params(), "src_w": 800, "src_h": 600}
        response = self.save_crop(document, wrong)
        self.assertEqual(response.status_code, 400)
        document.refresh_from_db()
        self.assertIsNone(document.crop)

    def test_pdf_cannot_be_cropped(self):
        self.login_admin()
        document = self.image_document(T.SCRAP_CERTIFICATE, b"%PDF-1.4 demo", name="scrap.pdf")
        self.assertEqual(self.save_crop(document, paper_params()).status_code, 400)

    def test_card_url_serves_cropped_image_and_uncropped_document_stays_original(self):
        self.login_admin()
        document = self.image_document(T.RECYCLING_RECEIPT, paper_jpeg())
        url = reverse("subsidy_document_file", args=[document.pk])
        # 沒存參數：?card=1 照舊給原檔（文件模式不自動裁）
        response = self.client.get(url, {"card": "1"})
        self.assertEqual(streamed(response), paper_jpeg())
        self.save_crop(document, paper_params())
        response = self.client.get(url, {"card": "1"})
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertEqual(jpeg_size(response.content), ("JPEG", document_crop.document_size(paper_params())))
        self.assertEqual(response["Cache-Control"], "private, no-cache")  # T-470 A 案：衍生圖每次用 ETag 向伺服器確認
        self.assertIn("ETag", response)
        view = self.client.get(url, {"size": "view"})
        self.assertEqual(view["Content-Type"], "image/jpeg")
        self.assertEqual(jpeg_size(streamed(view) if view.streaming else view.content)[1], SCENE)  # 不到長邊 2000：原圖
        # T-450 縮圖照舊：沒裁的 ?size=thumb 是長邊 640 的小圖
        thumb = self.client.get(url, {"size": "thumb"})
        self.assertEqual(max(jpeg_size(thumb.content)[1]), 640)

    def test_old_owner_id_card_is_auto_cropped_to_id_ratio(self):
        self.login_admin()
        document = self.image_document(T.OLD_OWNER_ID_FRONT, id_jpeg("front"))
        response = self.client.get(reverse("subsidy_document_file", args=[document.pk]), {"card": "1"})
        self.assertEqual(jpeg_size(response.content), ("JPEG", (id_card_crop.CROP_WIDTH, id_card_crop.CROP_HEIGHT)))
        document.refresh_from_db()
        self.assertIsNone(document.crop)  # 自動偵測只放快取，不寫回

    def test_detect_returns_auto_params_for_id_only(self):
        self.login_admin()
        front = self.image_document(T.OLD_OWNER_ID_FRONT, id_jpeg("front"))
        response = self.client.post(self.crop_url(front), {"detect": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["crop"]["mode"], "auto")
        front.refresh_from_db()
        self.assertIsNone(front.crop)
        bankbook = self.image_document(T.NEW_OWNER_BANKBOOK, paper_jpeg())
        self.assertEqual(self.client.post(self.crop_url(bankbook), {"detect": "1"}).status_code, 400)

    def test_replacing_the_file_clears_the_crop(self):
        self.login_admin()
        document = self.image_document(T.OLD_VEHICLE_REGISTRATION, paper_jpeg())
        self.save_crop(document, paper_params())
        document.refresh_from_db()
        self.assertIsNotNone(document.crop)
        upload = SimpleUploadedFile("new.jpg", paper_jpeg(), content_type="image/jpeg")
        self.client.post(reverse("subsidy_document_upload", args=[self.order.pk]),
                         {"document_type": T.OLD_VEHICLE_REGISTRATION, "file": upload})
        document.refresh_from_db()
        self.assertIsNone(document.crop)

    def test_cancelled_order_cannot_change_crop(self):
        self.login_admin()
        document = self.image_document(T.OLD_OWNER_BANKBOOK, paper_jpeg())
        SalesOrder.objects.filter(pk=self.order.pk).update(status=SalesOrder.Status.CANCELLED)
        self.assertEqual(self.save_crop(document, paper_params()).status_code, 409)
        document.refresh_from_db()
        self.assertIsNone(document.crop)

    def test_document_of_another_order_is_not_found(self):
        self.login_admin()
        other = self.trade_in_order(different=True)
        document = self.image_document(T.OLD_OWNER_BANKBOOK, paper_jpeg(), order=other)
        url = reverse("subsidy_document_crop", args=[self.order.pk, document.pk])
        self.assertEqual(self.client.post(url, {"crop": json.dumps(paper_params())}).status_code, 404)


class IntakeAttachmentTests(CropHelpers):
    def test_reused_intake_attachment_can_be_cropped(self):
        self.login_admin()
        attachment = self.image_intake("old_bankbook", paper_jpeg())
        url = reverse("order_intake_attachment_crop", args=[self.order.pk, attachment.pk])
        response = self.client.post(url, {"crop": json.dumps(paper_params())})
        self.assertEqual(response.status_code, 200, response.content)
        attachment.refresh_from_db()
        self.assertEqual(attachment.crop["mode"], "manual")
        card = self.client.get(reverse("order_intake_attachment", args=[attachment.pk]), {"card": "1"})
        self.assertEqual(jpeg_size(card.content), ("JPEG", document_crop.document_size(paper_params())))

    def test_reused_old_owner_id_shows_card_and_adjust_button(self):
        self.login_admin()
        attachment = self.image_intake("old_id_front", id_jpeg("front"))
        html = self.page(self.order)
        pair = self.pair(html, "old_owner_id_front")
        intake = reverse("order_intake_attachment", args=[attachment.pk])
        self.assertIn(f'href="{intake}?card=1&amp;c=', pair)
        self.assertIn(reverse("order_intake_attachment_crop", args=[self.order.pk, attachment.pk]), pair)
        self.assertIn('data-crop-kind="card"', pair)
        self.assertIn('data-crop-rerun="0"', pair)  # 沿用附件不提供重新辨識（現行 OCR 只辨識補助文件）
        card = self.client.get(intake, {"card": "1"})
        self.assertEqual(jpeg_size(card.content)[1], (id_card_crop.CROP_WIDTH, id_card_crop.CROP_HEIGHT))

    def test_other_intake_kinds_are_not_croppable(self):
        self.login_admin()
        attachment = self.image_intake("installment", paper_jpeg())
        url = reverse("order_intake_attachment_crop", args=[self.order.pk, attachment.pk])
        self.assertEqual(self.client.post(url, {"crop": json.dumps(paper_params())}).status_code, 400)
        response = self.client.get(reverse("order_intake_attachment", args=[attachment.pk]), {"card": "1"})
        self.assertEqual(streamed(response), paper_jpeg())


class PageTests(CropHelpers):
    def test_old_owner_id_shows_cropped_card_with_rerun(self):
        self.login_admin()
        document = self.image_document(T.OLD_OWNER_ID_FRONT, id_jpeg("front"))
        pair = self.pair(self.page(self.order), "old_owner_id_front")
        file_url = reverse("subsidy_document_file", args=[document.pk])
        self.assertIn(f'href="{file_url}?card=1&amp;c=', pair)
        self.assertIn(f'href="{file_url}" target="_blank" rel="noopener">查看原圖', pair)
        self.assertIn(f'data-crop-save-url="{self.crop_url(document)}"', pair)
        self.assertIn('data-crop-kind="card"', pair)
        self.assertIn('data-crop-rerun="1"', pair)
        self.assertIn(f'data-crop-src="{file_url}?size=view"', pair)
        self.assertIn('data-source-width="1600" data-source-height="1200"', pair)
        self.assertIn("id-card-view__badge", pair)

    def test_document_without_crop_keeps_original_thumbnail_and_offers_adjust(self):
        self.login_admin()
        document = self.image_document(T.OLD_OWNER_BANKBOOK, paper_jpeg())
        pair = self.pair(self.page(self.order), "old_owner_bankbook")
        file_url = reverse("subsidy_document_file", args=[document.pk])
        self.assertIn(f'href="{file_url}" data-preview-name="{document.file.name}"', pair)  # 照舊：縮圖由 T-450 ?size=thumb
        self.assertIn('data-crop-kind="document"', pair)
        self.assertIn('data-crop-rerun="0"', pair)
        self.assertNotIn("id-card-view__badge", pair)
        self.assertNotIn("查看原圖", pair)

    def test_cropped_document_uses_card_url_in_card_and_list(self):
        self.login_admin()
        registration = self.image_document(T.OLD_VEHICLE_REGISTRATION, paper_jpeg())
        other = self.image_document(T.OTHER, paper_jpeg(), name="other.jpg")
        for document in (registration, other):
            self.assertEqual(self.save_crop(document, paper_params()).status_code, 200)
        html = self.page(self.order)
        for document in (registration, other):
            document.refresh_from_db()
            url = reverse("subsidy_document_file", args=[document.pk])
            self.assertIn(f'href="{url}?card=1&amp;c={document_crop.digest(document.crop)}"', html)
        self.assertIn("已手動調整", self.pair(html, "old_vehicle_registration"))

    def test_new_owner_preview_shows_owner_card_read_only(self):
        self.login_admin()
        SalesOrder.objects.filter(pk=self.order.pk).update(owner_name="測試車主")
        self.order.id_front.save("front.jpg", ContentFile(id_jpeg("front")), save=True)
        pair = self.pair(self.page(self.order), "new_owner_id_front")
        media = reverse("protected_media", args=["order", self.order.pk, "id_front"])
        self.assertIn(f'href="{media}?card=1&amp;c=', pair)
        self.assertIn("查看原圖", pair)
        self.assertNotIn("data-doc-crop ", pair)  # 只顯示；調整在「車主與證件」
        self.assertNotIn("subsidy_document_upload", pair)

    def test_page_loads_crop_scripts(self):
        self.login_admin()
        html = self.page(self.order)
        self.assertIn("js/subsidy-doc-crop.js", html)
        self.assertEqual(html.count("js/id-crop-editor.js"), 1)

    def test_unreadable_image_keeps_existing_markup(self):
        self.login_admin()
        document = self.add_document(self.order, T.OLD_OWNER_ID_FRONT)  # 假 PNG：讀不到尺寸
        pair = self.pair(self.page(self.order), "old_owner_id_front")
        url = reverse("subsidy_document_file", args=[document.pk])
        self.assertIn(f'href="{url}" data-preview-name="{document.file.name}"', pair)
        self.assertNotIn("data-doc-crop", pair)


class PermissionTests(CropHelpers):
    def limited(self, *grants):
        user = get_user_model().objects.create_user("limited-t451", password="Test-Only-451")
        UserAccessState.objects.create(user=user, configured=True)
        for key, operate in grants:
            ScreenAccessGrant.objects.create(user=user, screen_key=key, view=True, operate=operate)
        self.client.force_login(user)
        return user

    def test_no_access_cannot_view_or_change(self):
        document = self.image_document(T.OLD_OWNER_ID_FRONT, id_jpeg("front"))
        self.limited()
        self.assertEqual(self.client.get(reverse("subsidy_document_file", args=[document.pk]), {"card": "1"}).status_code, 403)
        self.assertEqual(self.save_crop(document, card_params()).status_code, 403)

    def test_view_only_can_see_card_but_not_adjust(self):
        document = self.image_document(T.OLD_OWNER_ID_FRONT, id_jpeg("front"))
        attachment = self.image_intake("old_bankbook", paper_jpeg())
        self.limited(("orders", False), ("work", False))
        response = self.client.get(reverse("subsidy_document_file", args=[document.pk]), {"card": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.save_crop(document, card_params()).status_code, 403)
        url = reverse("order_intake_attachment_crop", args=[self.order.pk, attachment.pk])
        self.assertEqual(self.client.post(url, {"crop": json.dumps(paper_params())}).status_code, 403)
        document.refresh_from_db()
        attachment.refresh_from_db()
        self.assertIsNone(document.crop)
        self.assertIsNone(attachment.crop)

    def test_operator_can_adjust(self):
        document = self.image_document(T.OLD_OWNER_ID_FRONT, id_jpeg("front"))
        self.limited(("orders", True), ("work", True))
        self.assertEqual(self.save_crop(document, card_params()).status_code, 200)

    def test_anonymous_is_redirected(self):
        document = self.image_document(T.OLD_OWNER_ID_FRONT, id_jpeg("front"))
        self.client.logout()
        self.assertEqual(self.save_crop(document, card_params()).status_code, 302)


class RerunOcrTests(CropHelpers):
    def setUp(self):
        super().setUp()
        self.front = self.image_document(T.OLD_OWNER_ID_FRONT, id_jpeg("front"))
        self.back = self.image_document(T.OLD_OWNER_ID_BACK, id_jpeg("back"))
        self.login_admin()

    @patch("sales.views.recognize_id_card")
    def test_rerun_uses_saved_crops_and_conflicts_go_to_confirmation(self, recognize):
        recognize.return_value = {"fields": {"name": "測試舊車主", "id_number": "A100000001"}, "warnings": []}
        SalesOrder.objects.filter(pk=self.order.pk).update(old_owner_name="人工姓名", old_owner_id_number="")
        response = self.save_crop(self.front, card_params(turn=2), rerun="1")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["reload"])
        crops = recognize.call_args.kwargs["crops"]
        self.assertEqual(crops["front"]["turn"], 2)
        self.assertNotIn("back", crops)  # 反面沒存參數：照舊由 OCR 自動偵測
        self.order.refresh_from_db()
        self.assertEqual(self.order.old_owner_name, "人工姓名")  # 已填的不覆蓋
        self.assertEqual(self.order.old_owner_ocr_name, "測試舊車主")  # 進確認框
        self.assertEqual(self.order.old_owner_id_number, "A100000001")  # 空白欄位照現行規則帶入
        self.assertIn("採用辨識結果", self.page(self.order))

    @patch("sales.views.recognize_id_card")
    def test_apply_without_rerun_does_not_call_ocr(self, recognize):
        self.assertEqual(self.save_crop(self.front, card_params()).status_code, 200)
        recognize.assert_not_called()

    @patch("sales.views.recognize_id_card")
    def test_rerun_is_ignored_for_documents(self, recognize):
        bankbook = self.image_document(T.OLD_OWNER_BANKBOOK, paper_jpeg())
        response = self.save_crop(bankbook, paper_params(), rerun="1")
        self.assertFalse(response.json()["reload"])
        recognize.assert_not_called()

    @patch("sales.views.recognize_id_card")
    def test_upload_without_crops_calls_ocr_exactly_as_before(self, recognize):
        recognize.return_value = {"fields": {}, "warnings": []}
        upload = SimpleUploadedFile("front.jpg", id_jpeg("front"), content_type="image/jpeg")
        self.client.post(reverse("subsidy_document_upload", args=[self.order.pk]),
                         {"document_type": T.OLD_OWNER_ID_FRONT, "file": upload})
        self.assertEqual(len(recognize.call_args.args), 2)
        self.assertEqual(recognize.call_args.kwargs, {})


class NewOwnerGuardTests(CropHelpers):
    """共用元件守門：新車主證件的 ?card=1、參數格式、裁切欄位都和改版前相同。"""

    def test_new_owner_card_and_params_unchanged(self):
        self.login_admin()
        self.order.id_front.save("front.jpg", ContentFile(id_jpeg("front")), save=False)
        self.order.id_front_crop = card_params()
        self.order.save(update_fields=["id_front", "id_front_crop", "updated_at"])
        response = self.client.get(reverse("protected_media", args=["order", self.order.pk, "id_front"]), {"card": "1"})
        image = id_card_crop.open_oriented(id_jpeg("front"))
        expected = io.BytesIO()
        id_card_crop.apply_crop(image, card_params()).save(expected, format="JPEG", quality=90)
        self.assertEqual(response.content, expected.getvalue())
        self.assertEqual(id_card_crop.CROP_FIELDS, {"id_front": "id_front_crop", "id_back": "id_back_crop"})
        self.assertEqual(set(id_card_crop.clean_params(card_params(), SCENE)),
                         {"v", "corners", "turn", "src_w", "src_h", "mode", "by_ocr", "needs_review"})
        self.assertEqual((id_card_crop.CROP_WIDTH, id_card_crop.CROP_HEIGHT), (1012, 638))


class MigrationTests(TestCase):
    def test_migration_only_adds_nullable_fields(self):
        loader = MigrationLoader(None, ignore_no_migrations=True)
        key = ("sales", "0238_t451_document_crop")
        self.assertEqual(migration_issues(loader, [key]), [])
        migration = loader.graph.nodes[key]
        self.assertEqual([(op.model_name, op.name, op.field.null) for op in migration.operations],
                         [("subsidydocument", "crop", True), ("orderintakeattachment", "crop", True)])


class PreviousVersionTests(CropHelpers):
    def test_previous_version_models_still_write(self):
        """舊版（0237 的模型）在新欄位已建立後照常新增補助文件與下訂附件，crop 自動是 NULL。"""
        loader = MigrationLoader(None, ignore_no_migrations=True)
        old_apps = loader.project_state(("sales", "0237_t445_help_seen")).apps
        old_order = old_apps.get_model("sales", "SalesOrder").objects.get(pk=self.order.pk)
        old_apps.get_model("sales", "SubsidyDocument").objects.create(
            order=old_order, document_type="scrap_certificate", file="orders/subsidy/demo.jpg")
        old_apps.get_model("sales", "OrderIntakeAttachment").objects.create(
            order=old_order, kind="old_bankbook", file="orders/intake/demo.jpg", name="demo.jpg",
            checksum="0" * 64, uploaded_by_id=self.user.pk)
        self.assertIsNone(SubsidyDocument.objects.get(order=self.order).crop)
        self.assertIsNone(OrderIntakeAttachment.objects.get(order=self.order).crop)
