"""T-413：證件照欄位不再外露 Django 預設的「目前：檔名／清除／修改」文字；預覽附載入失敗說明。

清除勾選框保留（隱藏），送出 `id_front-clear` 的行為不變（test_order_flow 另有送出測試）。
"""
import re
import shutil
import tempfile
from datetime import date
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from sales.forms import SalesOrderForm
from sales.models import OrderDraft, SalesOrder, SalesSource, VehicleColor, VehicleModel

MEDIA = tempfile.mkdtemp(prefix="t413-widget-")


@override_settings(MEDIA_ROOT=MEDIA)
class IdPhotoWidgetTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.user = get_user_model().objects.create_superuser("t413-widget", password="test-only")
        model = VehicleModel.objects.create(brand="QA", name="證件車型", energy_type="gas")
        color = VehicleColor.objects.create(vehicle_model=model, name="白")
        source = SalesSource.objects.create(name="示範來源", source_type="store")
        # 正式站的證件照多半沿用草稿檔案，路徑在 drafts/id/。
        for name in ("front.jpg", "back.jpg"):
            path = Path(MEDIA) / "drafts" / "id" / "2026" / "11" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\xff\xd8\xff\xd9")
        self.order = SalesOrder.objects.create(
            source_type="store", source=source, order_date=date(2026, 11, 27), owner_type="local",
            owner_name="示範車主", owner_id_number="A123456789", owner_phone="0900000000", owner_address="示範地址",
            vehicle_model=model, color=color, vehicle_price=70000, actual_balance=70000, calculated_balance=70000,
            payment_type="cash", delivery_method="store_pickup",
            id_front="drafts/id/2026/11/front.jpg", id_back="drafts/id/2026/11/back.jpg",
        )
        self.client.force_login(self.user)

    def test_order_page_with_id_photos_hides_default_widget_text(self):
        response = self.client.get(reverse("order_detail", args=[self.order.pk]), {"tab": "order"})

        self.assertEqual(response.status_code, 200)
        # 範圍是「新車主資料」區（證件欄位所在處）；其他區塊不在 T-413 範圍。
        section = re.search(r'<details class="form-section" id="owner".*?</details>', response.content.decode(), re.S).group(0)
        self.assertNotIn("目前:", section)
        self.assertNotIn("drafts/id/", section)
        self.assertNotIn("修改:", section)
        for field in ("id_front", "id_back"):
            # 檔案欄位與（隱藏的）清除勾選框照舊輸出，欄位名稱不變。
            self.assertEqual(section.count(f'<input type="file" name="{field}"'), 1)
            self.assertEqual(section.count(f'<input type="checkbox" name="{field}-clear" id="{field}-clear_id" hidden>'), 1)
            # 載入失敗說明：預設隱藏，「查看原圖」連到受保護的網址。
            original = reverse("protected_media", args=["order", self.order.pk, field])
            self.assertEqual(section.count(f'data-photo-error="{field}" role="status" hidden'), 1)
            self.assertEqual(section.count(f'<a data-photo-original href="{original}" target="_blank" rel="noopener">查看原圖</a>'), 1)

    def test_wizard_owner_step_with_draft_photos_hides_default_widget_text(self):
        # 建單精靈「車主與證件」和訂單頁共用同一個區塊；草稿的證件照一樣在 drafts/id/。
        draft = OrderDraft.objects.create(
            owner_account=self.user, data={"owner_type": "local", "owner_name": "示範草稿車主"},
            id_front="drafts/id/2026/11/front.jpg", id_back="drafts/id/2026/11/back.jpg",
        )
        response = self.client.get(reverse("order_create"), {"draft": draft.pk, "step": "owner"}, follow=True)

        self.assertEqual(response.status_code, 200)
        section = re.search(r'<details class="form-section" id="owner".*?</details>', response.content.decode(), re.S).group(0)
        self.assertIn("車主與證件", section)
        self.assertNotIn("目前:", section)
        self.assertNotIn("drafts/id/", section)
        self.assertNotIn("修改:", section)
        page = response.content.decode()
        for field in ("id_front", "id_back"):
            self.assertEqual(section.count(f'<input type="file" name="{field}"'), 1)
            # 精靈的表單初始值來自草稿 JSON、不含檔案，所以改前改後都沒有 clear 勾選框；
            # 移除照片走 _remove_id_front／_remove_id_back，照舊。
            self.assertNotIn(f'name="{field}-clear"', section)
            self.assertIn(f'<input type="hidden" name="_remove_{field}" id="remove-{field.replace("_", "-")}" value="0">', page)
            original = reverse("protected_media", args=["draft", draft.pk, field])
            self.assertEqual(section.count(f'data-photo-error="{field}" role="status" hidden'), 1)
            self.assertEqual(section.count(f'<a data-photo-original href="{original}" target="_blank" rel="noopener">查看原圖</a>'), 1)

    def test_widget_without_photo_renders_only_the_file_input(self):
        html = str(SalesOrderForm()["id_front"])

        self.assertNotIn("checkbox", html)
        self.assertIn('<input type="file" name="id_front" accept="image/*"', html)

    def test_clear_checkbox_still_clears_the_photo(self):
        widget = SalesOrderForm(instance=self.order).fields["id_front"].widget

        self.assertIs(widget.value_from_datadict({"id_front-clear": "on"}, {}, "id_front"), False)
