"""T-470：訂單圖片縮圖補齊與快取（使用者 2026-12-08 選 A 案，另做 C、D、登出清快取）。

- 衍生圖（?size=thumb、?size=view、?card=1、?card=1&size=thumb）改 private, no-cache 加 ETag／Last-Modified，
  每次仍經過完整權限檢查，沒變才回 304；原檔、PDF、其他頁面照舊 private, no-store。
- ?card=1&size=thumb：裁切圖的長邊 640 縮圖（q80）；裁切圖放伺服器快取，key 就是 ETag。
- ?size=view：所有訂單圖片都有長邊 2000 的放大版（D）。
- 「車主與證件」證件預覽改 loading="lazy"（C）；登出回 Clear-Site-Data: "cache"。
"""
import io
import shutil
import tempfile
from datetime import date
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import (
    OrderAccountProfile, OrderIntakeAttachment, RegistrationDocument, SalesOrder, SalesSource, SubsidyDocument,
    VehicleColor, VehicleModel,
)
from sales.services import document_crop, image_cache
from sales.tests.test_file_thumbnail_t450 import PDF, body, phone_photo

MEDIA = tempfile.mkdtemp(prefix="t470-cache-")


def image_size(data):
    with Image.open(io.BytesIO(data)) as image:
        return image.format, image.size


@override_settings(MEDIA_ROOT=MEDIA)
class ImageCacheTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_superuser("t470-admin", password="test-only")
        self.model = VehicleModel.objects.create(brand="QA", name="快取車型", energy_type="gas")
        self.color = VehicleColor.objects.create(vehicle_model=self.model, name="白")
        self.source = SalesSource.objects.create(name="示範來源", source_type="store")
        self.photo = phone_photo()
        self.order = SalesOrder.objects.create(
            source_type="store", source=self.source, order_date=date(2026, 12, 8), owner_type="local",
            owner_name="測試車主", owner_id_number="A123456789", owner_phone="0900000000", owner_address="示範地址",
            vehicle_model=self.model, color=self.color, vehicle_price=70000, actual_balance=70000, calculated_balance=70000,
            payment_type="cash", delivery_method="store_pickup", id_front=ContentFile(self.photo, name="front.jpg"),
            is_trade_in_subsidy=True,
        )
        self.client.force_login(self.user)

    def subsidy(self, document_type="old_vehicle_registration", data=None, name="license.jpg"):
        document = SubsidyDocument.objects.create(order=self.order, document_type=document_type,
                                                  file=ContentFile(data or self.photo, name=name))
        return document, reverse("subsidy_document_file", args=[document.pk])

    def outsider(self):
        other = get_user_model().objects.create_user("t470-other", password="test-only")
        OrderAccountProfile.objects.create(user=other, order_scope="own")
        UserAccessState.objects.create(user=other, configured=True)
        for screen in ("orders", "order_intake"):
            ScreenAccessGrant.objects.create(user=other, screen_key=screen, view=True, operate=True)
        return other

    def assert_revalidated(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertEqual(response["Cache-Control"], "private, no-cache")
        self.assertNotIn("no-store", response["Cache-Control"])
        self.assertTrue(response["ETag"].startswith('"'))
        self.assertIn("Last-Modified", response)
        self.assertIn("Cookie", response["Vary"])
        return response["ETag"]

    def assert_no_store(self, response):
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("ETag", response)

    # ---------- A 案：private, no-cache 加 ETag，沒變回 304 ----------

    def test_thumbnail_revalidates_with_304_and_original_stays_no_store(self):
        _document, url = self.subsidy()
        etag = self.assert_revalidated(self.client.get(url, {"preview": "1", "size": "thumb"}))
        again = self.client.get(url, {"preview": "1", "size": "thumb"}, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(again.status_code, 304)
        self.assertEqual(again.content, b"")
        self.assertEqual(again["ETag"], etag)
        self.assertEqual(again["Cache-Control"], "private, no-cache")
        # 原檔照舊 no-store、沒有 ETag（Q5「不存」）；帶了 If-None-Match 也照樣給整個檔。
        original = self.client.get(url, {"preview": "1"}, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(original.status_code, 200)
        self.assertEqual(body(original), self.photo)
        self.assert_no_store(original)

    def test_304_still_requires_access(self):
        _document, url = self.subsidy()
        etag = self.client.get(url, {"size": "thumb"})["ETag"]
        self.client.force_login(self.outsider())
        denied = self.client.get(url, {"size": "thumb"}, HTTP_IF_NONE_MATCH=etag)
        self.assertIn(denied.status_code, (403, 404))
        self.client.logout()
        self.assertEqual(self.client.get(url, {"size": "thumb"}, HTTP_IF_NONE_MATCH=etag).status_code, 302)

    def test_replaced_or_deleted_file_is_not_served_from_old_etag(self):
        document, url = self.subsidy()
        etag = self.client.get(url, {"size": "thumb"})["ETag"]
        document.file = ContentFile(phone_photo("back"), name="license.jpg")
        document.save(update_fields=["file"])
        replaced = self.client.get(url, {"size": "thumb"}, HTTP_IF_NONE_MATCH=etag)
        self.assertNotEqual(self.assert_revalidated(replaced), etag)
        document.delete()
        self.assertEqual(self.client.get(url, {"size": "thumb"}, HTTP_IF_NONE_MATCH=etag).status_code, 404)

    def test_pdf_and_pages_keep_no_store(self):
        _document, url = self.subsidy("other", PDF, "other.pdf")
        self.assert_no_store(self.client.get(url, {"preview": "1", "size": "thumb"}))
        self.assert_no_store(self.client.get(url, {"preview": "1", "size": "view"}))
        page = self.client.get(reverse("order_detail", args=[self.order.pk]))
        self.assertIn("no-store", page["Cache-Control"])

    # ---------- 裁切圖：?card=1 與 ?card=1&size=thumb ----------

    def test_card_thumbnail_is_640_and_card_render_is_cached(self):
        document, url = self.subsidy("old_owner_id_front", name="old-front.jpg")
        real = document_crop.render
        with mock.patch.object(document_crop, "render", side_effect=real) as render:
            thumb = self.client.get(url, {"card": "1", "size": "thumb"})
            thumb_etag = self.assert_revalidated(thumb)
            fmt, size = image_size(thumb.content)
            self.assertEqual(fmt, "JPEG")
            self.assertEqual(max(size), 640)
            full = self.client.get(url, {"card": "1"})
            full_etag = self.assert_revalidated(full)
            self.assertEqual(image_size(full.content)[1], (1012, 638))
            self.assertNotEqual(thumb_etag, full_etag)
            self.client.get(url, {"card": "1"})
            self.assertEqual(render.call_count, 1)  # 縮圖與整張共用同一次裁切，之後走伺服器快取
            self.assertEqual(self.client.get(url, {"card": "1"}, HTTP_IF_NONE_MATCH=full_etag).status_code, 304)
            # 改裁切參數：ETag 換掉，不會拿到舊卡片。
            document.crop = {"v": 1, "corners": [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]], "turn": 0,
                             "src_w": 3000, "src_h": 4000, "mode": "manual"}
            document.save(update_fields=["crop"])
            changed = self.client.get(url, {"card": "1"}, HTTP_IF_NONE_MATCH=full_etag)
            self.assertEqual(changed.status_code, 200)
            self.assertNotEqual(changed["ETag"], full_etag)

    def test_order_id_card_thumbnail(self):
        url = reverse("protected_media", args=["order", self.order.pk, "id_front"])
        thumb = self.client.get(url, {"card": "1", "size": "thumb"})
        etag = self.assert_revalidated(thumb)
        self.assertEqual(max(image_size(thumb.content)[1]), 640)
        self.assertEqual(image_size(self.client.get(url, {"card": "1"}).content)[1], (1012, 638))
        self.assertEqual(self.client.get(url, {"card": "1", "size": "thumb"}, HTTP_IF_NONE_MATCH=etag).status_code, 304)
        self.client.force_login(self.outsider())
        self.assertIn(self.client.get(url, {"card": "1", "size": "thumb"}, HTTP_IF_NONE_MATCH=etag).status_code, (403, 404))

    # ---------- D：所有訂單圖片都有長邊 2000 的放大版 ----------

    def test_every_image_has_2000px_view(self):
        registration = RegistrationDocument.objects.create(order=self.order, document_type="new_license",
                                                           file=ContentFile(self.photo, name="new-license.jpg"))
        intake = OrderIntakeAttachment.objects.create(order=self.order, kind="installment", checksum="c", name="分期.jpg",
                                                      file=ContentFile(self.photo, name="installment.jpg"), uploaded_by=self.user)
        urls = [
            self.subsidy()[1],
            reverse("registration_document_file", args=[registration.pk]),
            reverse("order_intake_attachment", args=[intake.pk]),
            reverse("protected_media", args=["order", self.order.pk, "id_front"]),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url, {"preview": "1", "size": "view"})
                etag = self.assert_revalidated(response)
                self.assertEqual(image_size(response.content), ("JPEG", (1500, 2000)))  # 4000×3000 直拍轉正後縮到長邊 2000
                self.assertEqual(self.client.get(url, {"preview": "1", "size": "view"}, HTTP_IF_NONE_MATCH=etag).status_code, 304)

    # ---------- C、登出、前端 ----------

    def test_owner_section_previews_are_lazy(self):
        template = (Path(settings.BASE_DIR) / "templates" / "sales" / "_order_owner_section.html").read_text(encoding="utf-8")
        self.assertEqual(template.count('<img class="identity-preview" loading="lazy"'), 2)

    def test_logout_clears_browser_cache(self):
        response = self.client.post(reverse("logout"))
        self.assertEqual(response["Clear-Site-Data"], '"cache"')
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_previews_script_thumbs_cards_zooms_view_and_keeps_blob(self):
        script = (Path(settings.BASE_DIR) / "static" / "js" / "document-previews.js").read_text(encoding="utf-8")
        self.assertIn("if (!thumb.searchParams.has('size')) thumb.searchParams.set('size', 'thumb');", script)
        self.assertIn("zoom.searchParams.set('size', 'view')", script)
        self.assertIn("'查看原圖'", script)
        self.assertIn("URL.createObjectURL(blob)", script)
        self.assertIn(".split('/').pop()", script)

    def test_validators_change_with_parts_and_file(self):
        document, _url = self.subsidy()
        first, _ = image_cache.validators(document.file, "thumb")
        self.assertNotEqual(first, image_cache.validators(document.file, "view")[0])
        self.assertEqual(first, image_cache.validators(document.file, "thumb")[0])
