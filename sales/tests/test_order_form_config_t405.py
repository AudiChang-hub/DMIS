"""T-405 9-5：訂單表單內嵌 JS 搬到 static/js/order-form.js。

原本內嵌 <script> 裡的 {% url %}、{% if reception_mode %}、{% site_text %} 改由 order_form_config 產生、
json_script 交給 JS；這裡鎖住四種頁面（新建單、接待、訂單頁編輯、訂單頁 inline）拿到的值與原本樣板相同，
以及 site_text 照原本的 HTML 跳脫。"""
import json
import re

from django.contrib.auth import get_user_model
from django.template import Context, RequestContext, Template
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils.html import conditional_escape

from sales.models import SiteTextOverride
from sales.tests import test_order_flow as flow

HINT_KEY = "order_form.72f1c1f87770"
DEFAULT_URLS = {
    "installment_plan_options": "installment_plan_options",
    "vehicle_price_options": "vehicle_price_options",
    "sales_sources": "sales_sources",
    "vehicle_colors": "vehicle_colors",
    "id_card_ocr": "id_card_ocr",
    "id_card_crop_detect": "id_card_crop_detect",
    "draft_save": "draft_save",
}
RECEPTION_URLS = {
    **DEFAULT_URLS,
    "installment_plan_options": "intake_installment_options",
    "vehicle_price_options": "intake_price_options",
    "draft_save": "intake_draft_save",
}
CONFIG_SCRIPT = re.compile(r'<script id="order-form-config" type="application/json">(.*?)</script>', re.S)


def config_of(html):
    found = CONFIG_SCRIPT.findall(html)
    assert len(found) == 1, found
    return json.loads(found[0])


def urls(names):
    return {key: reverse(name) for key, name in names.items()}


class OrderFormConfigTagTests(TestCase):
    """樣板標籤本身：路由照 |default 的規則、接待旗標照 {% if %} 的真假、文字照 site_text 跳脫。"""

    def render(self, context, request=None):
        template = Template(
            "{% load site_copy order_form_tags %}"
            '{% order_form_config as order_form_config %}{{ order_form_config|json_script:"order-form-config" }}'
            "|{% site_text 'order_form.72f1c1f87770' %}"
        )
        html = template.render(RequestContext(request, context) if request else Context(context))
        script, hint = html.rsplit("|", 1)
        return config_of(script), hint, script

    def test_routes_follow_default_filter(self):
        self.assertEqual(self.render({})[0]["urls"], urls(DEFAULT_URLS))
        self.assertEqual(self.render({"draft_save_route": "", "installment_options_route": None})[0]["urls"], urls(DEFAULT_URLS))
        reception = {
            "draft_save_route": "intake_draft_save",
            "installment_options_route": "intake_installment_options",
            "price_options_route": "intake_price_options",
        }
        self.assertEqual(self.render(reception)[0]["urls"], urls(RECEPTION_URLS))

    def test_reception_flag_follows_template_truthiness(self):
        for value, expected in ((True, True), (False, False), (None, False), ("", False)):
            self.assertIs(self.render({"reception_mode": value})[0]["reception_mode"], expected, value)
        self.assertIs(self.render({})[0]["reception_mode"], False)

    def test_saved_photo_hint_matches_site_text_html_escaping(self):
        # 原本 {% site_text %} 的輸出（已 HTML 跳脫）直接嵌進 innerHTML 的樣板字串；config 必須帶同一個已跳脫的字串。
        raw = '點<b>卡片</b> & "裁切" \'旋轉\''
        SiteTextOverride.objects.create(key=HINT_KEY, text=raw, updated_by="test")
        config, hint, _ = self.render({}, RequestFactory().get("/"))
        self.assertEqual(config["saved_photo_hint"], hint)
        self.assertEqual(config["saved_photo_hint"], conditional_escape(raw))
        self.assertEqual(config["saved_photo_hint"], "點&lt;b&gt;卡片&lt;/b&gt; &amp; &quot;裁切&quot; &#x27;旋轉&#x27;")

    def test_saved_photo_hint_default_without_request(self):
        config, hint, _ = self.render({})
        self.assertEqual(config["saved_photo_hint"], "點卡片可調整裁切／旋轉")
        self.assertEqual(config["saved_photo_hint"], hint)


class OrderFormPageConfigTests(TestCase):
    """四種情況的頁面都載入 config 與 order-form.js，config 在 JS 前面，值與原本樣板相同。"""

    setUp = flow.OrderFlowTests.setUp
    make_order = flow.OrderFlowTests.make_order

    def login(self):
        admin = get_user_model().objects.filter(username="admin").first() or get_user_model().objects.create_superuser(
            "admin", password="test-only")
        self.client.force_login(admin)

    def check(self, html, expected_urls, reception):
        config = config_of(html)
        self.assertEqual(config["urls"], urls(expected_urls))
        self.assertIs(config["reception_mode"], reception)
        self.assertEqual(config["saved_photo_hint"], "點卡片可調整裁切／旋轉")
        script = re.search(r'<script src="[^"]*js/order-form(\.[0-9a-f]+)?\.js"></script>', html)
        self.assertIsNotNone(script)
        self.assertLess(html.index('id="order-form-config"'), script.start())
        self.assertNotIn("{% url", html)
        self.assertNotIn("orderFormConfig", html)  # JS 本體不再內嵌

    def test_new_order(self):
        self.login()
        response = self.client.get(reverse("order_create"))
        self.assertEqual(response.status_code, 200)
        self.check(response.content.decode(), DEFAULT_URLS, reception=False)

    def test_reception(self):
        self.login()
        response = self.client.get(reverse("order_start"))
        self.assertEqual(response.status_code, 200)
        self.check(response.content.decode(), RECEPTION_URLS, reception=True)

    def test_order_page_inline(self):
        self.login()
        order = self.make_order()
        response = self.client.get(reverse("order_detail", args=[order.pk]) + "?tab=order")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["inline_order_form"])
        self.check(response.content.decode(), DEFAULT_URLS, reception=False)

    def test_order_page_editing(self):
        # 不經自動儲存的送出沒過驗證時，訂單頁以 editing_order 重畫（另一個 include 分支）。
        self.login()
        order = self.make_order()
        response = self.client.post(reverse("order_edit", args=[order.pk]), {"_order_revision": str(order.revision)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["editing_order"], order)
        self.check(response.content.decode(), DEFAULT_URLS, reception=False)
