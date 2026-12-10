"""T-517（使用者 2026-12-10）：身分證影本卡片改黑白（灰階）＋清晰化，預覽提高解析度；預覽與列印同一個結果。

只用合成證件圖（id_card_synthetic），不含真實證件。
"""
import base64
import hashlib
import re
import shutil
import tempfile
import time
from decimal import Decimal
from io import BytesIO

import cv2
import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from django.conf import settings
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from sales.services import form_print, form_print_preview, id_card_crop, id_copy_image
from sales.tests import id_card_synthetic as synthetic
from sales.tests import test_order_lifecycle as lifecycle
from sales.tests.test_form_print_id_copy import image_pixels, photo


def text_card(width=1012, blur=1.6):
    """彩色底＋細字的合成卡片，再輕微模糊（模擬對焦不準）。"""
    height = round(width * 54 / 85.6)
    card = np.full((height, width, 3), (232, 238, 226), np.uint8)
    cv2.rectangle(card, (int(width * .72), int(height * .2)), (int(width * .94), int(height * .8)), (225, 170, 120), -1)
    for row in range(6):
        cv2.putText(card, "A123456789 0123456789", (int(width * .05), int(height * (.18 + row * .12))),
                    cv2.FONT_HERSHEY_SIMPLEX, width / 1012 * .55, (30, 30, 30), max(1, round(width / 1012)), cv2.LINE_AA)
    return Image.fromarray(cv2.GaussianBlur(card, (0, 0), blur * width / 1012))


def gray_levels(image):
    return id_copy_image._levels(np.asarray(image.convert("L"), dtype=np.float32))


class IdCopyImageTests(SimpleTestCase):
    def test_result_is_grayscale_with_full_tones_and_same_size(self):
        card = text_card()
        out = id_copy_image.enhance(card)
        self.assertEqual(out.mode, "L")
        self.assertEqual(out.size, card.size)
        self.assertGreater(len(np.unique(np.asarray(out))), 64)  # 灰階，不是 1-bit 黑白

    def test_same_input_gives_same_output(self):
        card = text_card()
        self.assertEqual(id_copy_image.enhance(card).tobytes(), id_copy_image.enhance(card).tobytes())

    def test_edges_get_steeper_without_halo_or_false_edges(self):
        card = text_card()
        plain = np.asarray(card.convert("L"), dtype=np.float64)
        out = np.asarray(id_copy_image.enhance(card), dtype=np.float32)
        self.assertGreater(cv2.Laplacian(out.astype(np.float64), cv2.CV_64F).var(), cv2.Laplacian(plain, cv2.CV_64F).var() * 1.3)
        # 夾限：每一點都在色階後鄰近 3×3 的最暗～最亮之間（容許四捨五入 1 階），不會長出白邊或黑邊。
        levels = gray_levels(card).astype(np.float32)
        kernel = np.ones((3, 3), np.uint8)
        self.assertTrue((out <= cv2.dilate(levels, kernel) + 1).all())
        self.assertTrue((out >= cv2.erode(levels, kernel) - 1).all())

    def test_flat_areas_are_not_sharpened_into_noise(self):
        rng = np.random.default_rng(3)
        flat = np.clip(rng.normal(150, 1.0, (638, 1012)), 0, 255).astype(np.uint8)
        card = Image.fromarray(np.dstack([flat] * 3))
        expected = gray_levels(card)
        out = np.asarray(id_copy_image.enhance(card), dtype=np.float64)
        self.assertLessEqual(out.std(), expected.std() + 0.5)

    def test_largest_card_is_fast_enough(self):
        card = text_card(2024)
        started = time.perf_counter()
        id_copy_image.enhance(card)
        self.assertLess(time.perf_counter() - started, 1.5)  # 本機約 0.1 秒；舊筆電主機留 10 倍以上餘裕


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix="t517-idcopy-"))
class IdCopyPrintAndPreviewTests(TestCase):
    make_order = lifecycle.OrderLifecycleTests.make_order

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(settings.MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        lifecycle.OrderLifecycleTests.setUp(self)
        self.order, _vehicle = self.make_order(deposit=Decimal("5000"))
        self.order.id_front = photo("front")
        self.order.id_back = photo("back", upside_down=True)
        self.order.save(update_fields=["id_front", "id_back"])
        self.client.force_login(self.user)

    def job(self):
        return form_print.PrintJob(self.order, "id_copy")

    def pdf_images(self, pdf_bytes):
        document = pdfium.PdfDocument(pdf_bytes)
        try:
            page = document[0]
            return [(obj.get_metadata().colorspace, obj.get_metadata().bits_per_pixel, tuple(obj.get_px_size()))
                    for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE])]
        finally:
            document.close()

    def test_printed_cards_are_8bit_gray_and_keep_resolution(self):
        images = self.pdf_images(form_print.build_forms_pdf([self.job()]))
        self.assertEqual(images, [(pdfium_c.FPDF_COLORSPACE_DEVICEGRAY, 8, (1012, 638))] * 2)
        big = [[x * 2.5, y * 2.5] for x, y in synthetic.TILTED]  # 卡片約 2378 px：上限 2024（約 600 dpi）照舊
        self.order.id_front = ContentFile(synthetic.jpeg_bytes(synthetic.scene("front", corners=big, size=(4000, 3000))), name="front.jpg")
        self.order.id_front_crop = id_card_crop.params_from_pixels(big, 0, (4000, 3000), "manual")
        self.order.save(update_fields=["id_front", "id_front_crop"])
        images = self.pdf_images(form_print.build_forms_pdf([self.job()]))
        self.assertEqual(images[0], (pdfium_c.FPDF_COLORSPACE_DEVICEGRAY, 8, (2024, 1277)))
        self.assertEqual(image_pixels(form_print.build_forms_pdf([self.job()])), [(2024, 1277), (1012, 638)])

    def test_original_photos_and_crop_are_not_changed(self):
        def snapshot():
            self.order.refresh_from_db()
            files = {}
            for field in ("id_front", "id_back"):
                with getattr(self.order, field).open("rb") as handle:
                    files[field] = (getattr(self.order, field).name, hashlib.sha256(handle.read()).hexdigest())
            return files, self.order.id_front_crop, self.order.id_back_crop, self.order.revision

        before = snapshot()
        data = {"job": [f"{self.order.pk}:id_copy"]}
        self.assertEqual(self.client.post(reverse("form_print_preview"), data).status_code, 200)
        b"".join(self.client.post(reverse("form_print_pdf"), data).streaming_content)
        self.assertEqual(snapshot(), before)

    def test_preview_is_the_printed_pdf_in_gray_at_higher_resolution(self):
        data = {"job": [f"{self.order.pk}:id_copy"]}
        printed = b"".join(self.client.post(reverse("form_print_pdf"), data).streaming_content)
        content = self.client.post(reverse("form_print_preview"), data).content.decode()
        srcs = re.findall(r'src="(data:image/webp;base64,[^"]+)"', content)
        started = time.perf_counter()
        expected = form_print_preview.render_pages(printed, scales={0: form_print_preview.ID_COPY_RENDER_SCALE})
        self.assertLess(time.perf_counter() - started, 4)  # 本機約 0.4 秒；4 倍像素不能拖慢預覽太多
        self.assertEqual(srcs, [page["src"] for page in expected])
        image = Image.open(BytesIO(base64.b64decode(srcs[0].split(",", 1)[1]))).convert("RGB")
        self.assertEqual(image.size, (2382, 3368))  # 每 pt 4 px，影本卡片約 938 px 寬
        pixels = np.asarray(image, dtype=np.int16)
        self.assertLessEqual(int(np.abs(pixels[..., 0] - pixels[..., 1]).max()), 3)
        self.assertLessEqual(int(np.abs(pixels[..., 1] - pixels[..., 2]).max()), 3)

    def test_other_forms_keep_their_preview_scale(self):
        data = {"job": [f"{self.order.pk}:tax_declaration", f"{self.order.pk}:id_copy"], "group": "form"}
        content = self.client.post(reverse("form_print_preview"), data).content.decode()
        sizes = re.findall(r'<img src="data:image/webp;base64,[^"]+" width="(\d+)" height="(\d+)"', content)
        declaration = form_print.FORM_BY_KEY["tax_declaration"].label
        labels = re.findall(r"<strong>([^<]+)</strong><small>", content)
        id_copy = form_print.FORM_BY_KEY["id_copy"].label
        self.assertEqual(dict(zip(labels, sizes)), {declaration: ("1191", "1684"), id_copy: ("2382", "3368")})
