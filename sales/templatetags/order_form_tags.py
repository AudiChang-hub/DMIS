from django import template
from django.urls import reverse

from sales.templatetags.site_copy import site_text

register = template.Library()


@register.simple_tag(takes_context=True)
def order_form_config(context):
    """訂單表單 static/js/order-form.js 要用的網址、接待模式與文字（T-405 9-5）。

    原本這些是 _order_form_scripts.html 內嵌 <script> 裡的 {% url %}、{% if reception_mode %}、
    {% site_text %}；搬成靜態檔後改由這裡產生，再用 json_script 交給 JS，值與原本樣板算出的相同：
    路由名稱照 `|default` 的規則（沒有或空值時用預設名稱）；文字照 site_text 的 HTML 跳脫，
    JS 照原本的方式直接放進 innerHTML。"""
    return {
        "urls": {
            "installment_plan_options": reverse(context.get("installment_options_route") or "installment_plan_options"),
            "vehicle_price_options": reverse(context.get("price_options_route") or "vehicle_price_options"),
            "sales_sources": reverse("sales_sources"),
            "vehicle_colors": reverse("vehicle_colors"),
            "id_card_ocr": reverse("id_card_ocr"),
            "id_card_crop_detect": reverse("id_card_crop_detect"),
            "draft_save": reverse(context.get("draft_save_route") or "draft_save"),
        },
        "reception_mode": bool(context.get("reception_mode")),
        "saved_photo_hint": str(site_text(context, "order_form.72f1c1f87770")),
    }
