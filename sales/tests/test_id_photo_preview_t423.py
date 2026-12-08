"""T-423：證件預覽改用長邊 2000px 的縮圖（使用者 2026-12-04 選 A 案：第一次讀取時產生、快取 7 天、不改資料庫）。

- 同一個受保護網址加 `?size=view`：轉正、長邊 2000、JPEG、不帶 EXIF；權限與原圖相同。
- 原圖不比 2000 大、壞檔、非證件欄位：照舊給原圖。
- 「查看原圖」、不帶參數的網址照舊是原檔；預覽 <img> 帶原圖尺寸，裁切參數的 src_w／src_h 才會是原圖尺寸。
"""
import io
import re
import shutil
import tempfile
from datetime import date
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from sales.models import OrderDraft, SalesOrder, SalesSource, VehicleColor, VehicleModel
from sales.services import id_photo_preview
from sales.tests import id_card_synthetic as synthetic

MEDIA = tempfile.mkdtemp(prefix="t423-preview-")
# 手機原圖：4000×3000 的像素＋EXIF 方向 6（iPhone 直拍），轉正後是 3000×4000。
BIG_CORNERS = [[750, 625], [3125, 750], [3050, 2200], [700, 2050]]


def phone_photo(side="front", orientation=6):
    return synthetic.jpeg_bytes(synthetic.scene(side, corners=BIG_CORNERS, size=(4000, 3000)), exif_orientation=orientation)


def small_photo(side="front"):
    return synthetic.jpeg_bytes(synthetic.scene(side))  # 1600×1200


def body(response):
    return b"".join(response.streaming_content) if response.streaming else response.content


@override_settings(MEDIA_ROOT=MEDIA)
class IdPhotoPreviewTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_superuser("t423-admin", password="test-only")
        self.model = VehicleModel.objects.create(brand="QA", name="證件車型", energy_type="gas")
        self.color = VehicleColor.objects.create(vehicle_model=self.model, name="白")
        self.source = SalesSource.objects.create(name="示範來源", source_type="store")
        self.front = phone_photo("front")
        self.order = self.make_order(id_front=ContentFile(self.front, name="front.jpg"),
                                     id_back=ContentFile(small_photo("back"), name="back.jpg"))
        self.client.force_login(self.user)

    def make_order(self, **photos):
        return SalesOrder.objects.create(
            source_type="store", source=self.source, order_date=date(2026, 12, 4), owner_type="local",
            owner_name="示範車主", owner_id_number="A123456789", owner_phone="0900000000", owner_address="示範地址",
            vehicle_model=self.model, color=self.color, vehicle_price=70000, actual_balance=70000, calculated_balance=70000,
            payment_type="cash", delivery_method="store_pickup", **photos,
        )

    def url(self, field="id_front", model="order", pk=None):
        return reverse("protected_media", args=[model, pk or self.order.pk, field])

    # ---------- ?size=view ----------

    def test_view_size_is_upright_2000px_jpeg_without_exif(self):
        response = self.client.get(self.url(), {"size": "view"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertEqual(response["Cache-Control"], "private, no-cache")  # T-470 A 案：衍生圖每次用 ETag 向伺服器確認
        self.assertIn("ETag", response)
        data = body(response)
        self.assertLess(len(data), len(self.front) / 3)
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.format, "JPEG")
            # 已依 EXIF 方向 6 轉正（直式），長邊 2000。
            self.assertEqual(image.size, (1500, 2000))
            exif = image.getexif()
            self.assertNotIn(0x0112, exif)
            self.assertEqual(len(exif), 0)

    def test_without_size_still_serves_original_bytes(self):
        self.assertEqual(body(self.client.get(self.url())), self.front)
        self.assertEqual(body(self.client.get(self.url(), {"size": "other"})), self.front)

    def test_photo_not_larger_than_2000_is_served_as_original(self):
        back = body(self.client.get(self.url("id_back")))
        self.assertEqual(body(self.client.get(self.url("id_back"), {"size": "view"})), back)

    def test_unreadable_photo_falls_back_to_original(self):
        broken = b"\xff\xd8\xff\xd9"
        order = self.make_order(id_front=ContentFile(broken, name="broken.jpg"))

        response = self.client.get(self.url(pk=order.pk), {"size": "view"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(body(response), broken)

    def test_non_id_field_also_has_view_size(self):
        # T-470（D）：放大先看長邊 2000，所有訂單圖片都有 ?size=view，不再只限證件。
        self.order.signed_contract = ContentFile(phone_photo(orientation=None), name="contract.jpg")
        self.order.save(update_fields=["signed_contract"])
        original = body(self.client.get(self.url("signed_contract")))
        view = body(self.client.get(self.url("signed_contract"), {"size": "view"}))

        self.assertNotEqual(view, original)
        with Image.open(io.BytesIO(view)) as image:
            self.assertEqual((image.format, max(image.size)), ("JPEG", 2000))

    def test_view_size_has_same_access_check_as_original(self):
        other = get_user_model().objects.create_user("t423-other", password="test-only")
        draft = OrderDraft.objects.create(owner_account=other, data={"owner_type": "local"},
                                          id_front=ContentFile(self.front, name="front.jpg"))
        url = self.url(model="draft", pk=draft.pk)

        self.assertEqual(self.client.get(url, {"size": "view"}).status_code, 200)
        self.client.force_login(other)
        self.assertEqual(self.client.get(url, {"size": "view"}).status_code, self.client.get(url).status_code)
        self.client.logout()
        self.assertEqual(self.client.get(url, {"size": "view"}).status_code, 302)

    def test_preview_is_cached_and_regenerated_for_a_new_photo(self):
        real = id_photo_preview.render_preview
        with mock.patch.object(id_photo_preview, "render_preview", side_effect=real) as render:
            first = body(self.client.get(self.url(), {"size": "view"}))
            second = body(self.client.get(self.url(), {"size": "view"}))
            self.assertEqual(first, second)
            self.assertEqual(render.call_count, 1)

            self.order.id_front = ContentFile(phone_photo("back"), name="front.jpg")
            self.order.save(update_fields=["id_front"])
            third = body(self.client.get(self.url(), {"size": "view"}))
            self.assertEqual(render.call_count, 2)
            self.assertNotEqual(third, first)

    def test_preview_cache_lasts_seven_days(self):
        with mock.patch.object(id_photo_preview.cache, "set", wraps=id_photo_preview.cache.set) as cache_set:
            self.client.get(self.url(), {"size": "view"})
        args, kwargs = cache_set.call_args
        self.assertEqual(kwargs["timeout"] if "timeout" in kwargs else args[2], 7 * 24 * 60 * 60)

    def test_card_view_still_uses_original_photo(self):
        # ?card=1 是伺服器從原圖裁的卡片（1012×638），不受預覽縮圖影響。
        response = self.client.get(self.url(), {"card": "1"})
        with Image.open(io.BytesIO(body(response))) as image:
            self.assertEqual(image.size, (1012, 638))

    # ---------- 畫面 ----------

    def owner_section(self, response):
        return re.search(r'<details class="form-section" id="owner".*?</details>', response.content.decode(), re.S).group(0)

    def assert_preview_markup(self, section, model, pk):
        front, back = (reverse("protected_media", args=[model, pk, field]) for field in ("id_front", "id_back"))
        self.assertIn(f'data-photo-preview="id_front" src="{front}?size=view" data-source-width="3000" data-source-height="4000"', section)
        self.assertIn(f'data-photo-preview="id_back" src="{back}?size=view" data-source-width="1600" data-source-height="1200"', section)
        # 「查看原圖」照舊連原圖（已暫存照片列、載入失敗說明框）。
        for original in (front, back):
            self.assertIn(f'<a href="{original}" target="_blank">查看原圖</a>', section)
            self.assertIn(f'<a data-photo-original href="{original}" target="_blank" rel="noopener">查看原圖</a>', section)

    def test_order_page_preview_uses_view_size_and_original_dimensions(self):
        response = self.client.get(reverse("order_detail", args=[self.order.pk]), {"tab": "order"})

        self.assertEqual(response.status_code, 200)
        self.assert_preview_markup(self.owner_section(response), "order", self.order.pk)

    def test_wizard_preview_uses_view_size_and_original_dimensions(self):
        draft = OrderDraft.objects.create(owner_account=self.user, data={"owner_type": "local", "owner_name": "示範"},
                                          id_front=ContentFile(self.front, name="front.jpg"),
                                          id_back=ContentFile(small_photo("back"), name="back.jpg"))
        response = self.client.get(reverse("order_create"), {"draft": draft.pk, "step": "owner"}, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assert_preview_markup(self.owner_section(response), "draft", draft.pk)

    def test_draft_autosave_returns_preview_original_and_size(self):
        response = self.client.post(reverse("draft_save"), {
            "owner_name": "示範車主",
            "id_front": SimpleUploadedFile("front.jpg", self.front, content_type="image/jpeg"),
        })

        payload = response.json()
        draft = OrderDraft.objects.get(pk=payload["id"])
        original = reverse("protected_media", args=["draft", draft.pk, "id_front"])
        self.assertEqual(payload["photos"], {"id_front": f"{original}?size=view", "id_back": ""})
        self.assertEqual(payload["photo_originals"], {"id_front": original, "id_back": ""})
        self.assertEqual(payload["photo_sizes"], {"id_front": [3000, 4000], "id_back": None})

    def test_saved_crop_keeps_original_dimensions(self):
        # 前端套用時送原圖尺寸（data-source-width/height）；縮圖尺寸的參數照舊被拒。
        from sales.services.id_card_crop import clean_params, oriented_size

        size = oriented_size(self.order.id_front)
        self.assertEqual(size, (3000, 4000))
        params = {"v": 1, "corners": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]], "turn": 0, "mode": "manual"}
        self.assertIsNotNone(clean_params(dict(params, src_w=3000, src_h=4000), size))
        self.assertIsNone(clean_params(dict(params, src_w=1500, src_h=2000), size))
