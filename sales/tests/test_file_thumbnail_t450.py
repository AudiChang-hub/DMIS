"""T-450：私密檔案的縮圖改用伺服器縮圖 `?size=thumb`（使用者 2026-12-08 選 B 案，不含 B2）。

訂單頁的檔案縮圖原本直接下載手機原圖（最大約 3.9 MB），經 Cloudflare Tunnel 要好幾秒。
- 同一個受保護網址加 `?size=thumb`：轉正、長邊 640、JPEG、不帶 EXIF；權限檢查與原圖完全相同。
- 套用到 protected_media 全部欄位、補助文件、領牌文件、訂單附件、下訂附件。
- PDF、非圖片、壞檔照舊 private, no-store；縮圖本身 T-470 起改 private, no-cache 加 ETag。
- 快取一定有 TTL（正式 Redis noeviction），key 含版本與檔案識別，換檔就換 key。
"""
import io
import shutil
import tempfile
from datetime import date
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import (
    OrderAccountProfile, OrderAttachment, OrderDraft, OrderIntakeAttachment, RegistrationDocument,
    SalesOrder, SalesSource, SubsidyDocument, VehicleColor, VehicleModel,
)
from sales.services import file_thumbnail
from sales.tests import id_card_synthetic as synthetic

MEDIA = tempfile.mkdtemp(prefix="t450-thumb-")
BIG_CORNERS = [[750, 625], [3125, 750], [3050, 2200], [700, 2050]]
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def phone_photo(side="front", orientation=6):
    # 手機原圖：4000×3000＋EXIF 方向 6（直拍），轉正後是 3000×4000。
    return synthetic.jpeg_bytes(synthetic.scene(side, corners=BIG_CORNERS, size=(4000, 3000)), exif_orientation=orientation)


def body(response):
    return b"".join(response.streaming_content) if response.streaming else response.content


@override_settings(MEDIA_ROOT=MEDIA)
class FileThumbnailTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_superuser("t450-admin", password="test-only")
        self.model = VehicleModel.objects.create(brand="QA", name="縮圖車型", energy_type="gas")
        self.color = VehicleColor.objects.create(vehicle_model=self.model, name="白")
        self.source = SalesSource.objects.create(name="示範來源", source_type="store")
        self.photo = phone_photo()
        self.order = self.make_order(id_front=ContentFile(self.photo, name="front.jpg"))
        self.client.force_login(self.user)

    def make_order(self, **files):
        return SalesOrder.objects.create(
            source_type="store", source=self.source, order_date=date(2026, 12, 8), owner_type="local",
            owner_name="測試車主", owner_id_number="A123456789", owner_phone="0900000000", owner_address="示範地址",
            vehicle_model=self.model, color=self.color, vehicle_price=70000, actual_balance=70000, calculated_balance=70000,
            payment_type="cash", delivery_method="store_pickup", **files,
        )

    def media_url(self, field="id_front", model="order", pk=None):
        return reverse("protected_media", args=[model, pk or self.order.pk, field])

    def outsider(self):
        other = get_user_model().objects.create_user("t450-other", password="test-only")
        OrderAccountProfile.objects.create(user=other, order_scope="own")
        UserAccessState.objects.create(user=other, configured=True)
        for screen in ("orders", "order_intake"):
            ScreenAccessGrant.objects.create(user=other, screen_key=screen, view=True, operate=True)
        return other

    def assert_denied_like_original(self, url):
        # 無權限時縮圖與原檔一樣被擋（404 或存取中介層的 403），不會拿到圖。
        original = self.client.get(url).status_code
        self.assertIn(original, (403, 404))
        self.assertEqual(self.client.get(url, {"preview": "1", "size": "thumb"}).status_code, original)

    def assert_thumbnail(self, response, original):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertEqual(response["Cache-Control"], "private, no-cache")  # T-470 A 案：衍生圖每次用 ETag 向伺服器確認
        self.assertIn("ETag", response)
        self.assertIn("private", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        data = body(response)
        self.assertLess(len(data), len(original) / 5)
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertLessEqual(max(image.size), 640)
            self.assertEqual(len(image.getexif()), 0)
        return data

    # ---------- protected_media ----------

    def test_order_id_photo_thumbnail_is_upright_640px_jpeg_without_exif(self):
        data = self.assert_thumbnail(self.client.get(self.media_url(), {"preview": "1", "size": "thumb"}), self.photo)
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.size, (480, 640))  # 依 EXIF 方向 6 轉正成直式

    def test_every_protected_media_field_gets_thumbnail(self):
        self.order.signed_contract = ContentFile(phone_photo(orientation=None), name="contract.jpg")
        self.order.save(update_fields=["signed_contract"])
        original = body(self.client.get(self.media_url("signed_contract")))
        self.assert_thumbnail(self.client.get(self.media_url("signed_contract"), {"preview": "1", "size": "thumb"}), original)

    def test_without_thumb_size_original_and_existing_sizes_unchanged(self):
        self.assertEqual(body(self.client.get(self.media_url(), {"preview": "1"})), self.photo)
        with Image.open(io.BytesIO(body(self.client.get(self.media_url(), {"size": "view"})))) as image:
            self.assertEqual(image.size, (1500, 2000))
        with Image.open(io.BytesIO(body(self.client.get(self.media_url(), {"card": "1"})))) as image:
            self.assertEqual(image.size, (1012, 638))

    def test_pdf_ignores_thumb_size(self):
        self.order.signed_contract = ContentFile(PDF, name="contract.pdf")
        self.order.save(update_fields=["signed_contract"])
        plain = self.client.get(self.media_url("signed_contract"), {"preview": "1"})
        thumb = self.client.get(self.media_url("signed_contract"), {"preview": "1", "size": "thumb"})
        self.assertEqual(thumb.status_code, plain.status_code)
        self.assertEqual(thumb["Content-Type"], plain["Content-Type"])
        self.assertEqual(body(thumb), body(plain))
        self.assertIn("no-store", thumb["Cache-Control"])

    def test_unreadable_image_falls_back_to_original(self):
        broken = b"\xff\xd8\xff\xd9"
        order = self.make_order(id_front=ContentFile(broken, name="broken.jpg"))
        response = self.client.get(self.media_url(pk=order.pk), {"preview": "1", "size": "thumb"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body(response), broken)

    def test_thumbnail_has_same_access_check_as_original(self):
        other = self.outsider()
        draft = OrderDraft.objects.create(owner_account=self.user, data={"owner_type": "local"},
                                          id_front=ContentFile(self.photo, name="front.jpg"))
        url = self.media_url(model="draft", pk=draft.pk)
        self.client.force_login(other)
        for target in (url, self.media_url()):
            original = self.client.get(target).status_code
            self.assertNotEqual(original, 200)
            self.assertEqual(self.client.get(target, {"preview": "1", "size": "thumb"}).status_code, original)
        self.client.logout()
        self.assertEqual(self.client.get(url, {"size": "thumb"}).status_code, 302)

    def test_thumbnail_cache_has_ttl_and_changes_with_file(self):
        real = file_thumbnail.render_thumbnail
        with mock.patch.object(file_thumbnail, "render_thumbnail", side_effect=real) as render, \
                mock.patch.object(file_thumbnail.cache, "set", wraps=file_thumbnail.cache.set) as cache_set:
            first = body(self.client.get(self.media_url(), {"size": "thumb"}))
            second = body(self.client.get(self.media_url(), {"size": "thumb"}))
            self.assertEqual(first, second)
            self.assertEqual(render.call_count, 1)
            args, kwargs = cache_set.call_args
            timeout = kwargs["timeout"] if "timeout" in kwargs else args[2]
            self.assertIsNotNone(timeout)
            self.assertGreater(timeout, 0)
            self.assertEqual(timeout, file_thumbnail.CACHE_SECONDS)
            key = args[0]
            self.assertIn(f"v{file_thumbnail.CACHE_VERSION}", key)
            self.assertNotIn("front", key)  # 檔名只以雜湊進 key

            self.order.id_front = ContentFile(phone_photo("back"), name="front.jpg")
            self.order.save(update_fields=["id_front"])
            third = body(self.client.get(self.media_url(), {"size": "thumb"}))
            self.assertEqual(render.call_count, 2)
            self.assertNotEqual(third, first)

    # ---------- 補助文件、領牌文件、訂單附件、下訂附件 ----------

    def test_subsidy_document_thumbnail_and_access(self):
        document = SubsidyDocument.objects.create(order=self.order, document_type="old_vehicle_registration",
                                                  file=ContentFile(self.photo, name="license.jpg"))
        url = reverse("subsidy_document_file", args=[document.pk])
        self.assert_thumbnail(self.client.get(url, {"preview": "1", "size": "thumb"}), self.photo)
        self.client.force_login(self.outsider())
        self.assert_denied_like_original(url)

    def test_registration_document_thumbnail_and_access(self):
        document = RegistrationDocument.objects.create(order=self.order, document_type="new_license",
                                                       file=ContentFile(self.photo, name="new-license.jpg"))
        url = reverse("registration_document_file", args=[document.pk])
        self.assert_thumbnail(self.client.get(url, {"preview": "1", "size": "thumb"}), self.photo)
        self.client.force_login(self.outsider())
        self.assert_denied_like_original(url)

    def test_order_attachment_thumbnail(self):
        attachment = OrderAttachment.objects.create(order=self.order, name="photo.jpg",
                                                    file=ContentFile(self.photo, name="photo.jpg"))
        url = reverse("order_attachment_file", args=[attachment.pk])
        self.assert_thumbnail(self.client.get(url, {"preview": "1", "size": "thumb"}), self.photo)

    def test_intake_attachment_thumbnail_pdf_and_access(self):
        bankbook = OrderIntakeAttachment.objects.create(order=self.order, kind="owner_bankbook", checksum="a", name="存摺.jpg",
                                                        file=ContentFile(self.photo, name="bankbook.jpg"), uploaded_by=self.user)
        url = reverse("order_intake_attachment", args=[bankbook.pk])
        self.assert_thumbnail(self.client.get(url, {"preview": "1", "size": "thumb"}), self.photo)
        # 不帶 size 照舊是原檔
        self.assertEqual(body(self.client.get(url, {"preview": "1"})), self.photo)

        pdf = OrderIntakeAttachment.objects.create(order=self.order, kind="installment", checksum="b", name="分期表.pdf",
                                                   file=ContentFile(PDF, name="installment.pdf"), uploaded_by=self.user)
        pdf_url = reverse("order_intake_attachment", args=[pdf.pk])
        plain = self.client.get(pdf_url, {"preview": "1"})
        thumb = self.client.get(pdf_url, {"preview": "1", "size": "thumb"})
        self.assertEqual(thumb["Content-Type"], plain["Content-Type"])
        self.assertEqual(body(thumb), body(plain))
        self.assertIn("no-store", thumb["Cache-Control"])

        self.client.force_login(self.outsider())
        self.assert_denied_like_original(url)
