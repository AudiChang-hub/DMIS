"""T-198：已暫存區塊小字與伺服器樣板一致；車主類型切換時重算自動偵測的裁切。"""
import json
import re
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from sales.tests.order_form_page import order_form_text


class CropFollowupTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user(username="t198", password="test-pass-123"))

    def page(self):
        return self.client.get(reverse("order_create")).content.decode()

    def test_saved_photo_state_built_by_script_uses_same_hint_as_template(self):
        page = order_form_text(self.page())
        # T-405 9-5：小字改由 order_form_config 帶給 order-form.js；JS 組的區塊讀 config，config 的值等於伺服器樣板的小字。
        self.assertIn("<small>${orderFormConfig.saved_photo_hint}</small></span>\n        <a target=\"_blank\">查看原圖</a>", page)
        config = json.loads(re.search(r'<script id="order-form-config" type="application/json">(.*?)</script>', page).group(1))
        self.assertEqual(config["saved_photo_hint"], "點卡片可調整裁切／旋轉")
        server_template = Path("templates/sales/_order_owner_section.html").read_text(encoding="utf-8")
        self.assertIn(f'<small>{config["saved_photo_hint"]}</small>', server_template)
        self.assertNotIn("照片已安全保存，可繼續填寫", page)

    def test_owner_type_switch_recomputes_auto_crops(self):
        page = order_form_text(self.page())
        self.assertIn('ownerType.addEventListener("change", recropOnOwnerTypeChange)', page)
        self.assertIn("recropPlan(cropInput(fieldName).value)", page)
