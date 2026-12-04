import json

from django import template
from django.utils.html import format_html


register = template.Library()


@register.filter
def crop_json(value):
    """證件裁切參數（T-190）放進隱藏欄位；沒有參數時留空。"""
    return json.dumps(value, ensure_ascii=False) if value else ""


@register.simple_tag
def id_card_view(instance, field_name, model_name="order"):
    """訂單明細的證件：裁切卡片網址、原圖網址、是否建議確認裁切（T-199／T-200）。"""
    from sales.services.id_card_crop import card_view

    return card_view(instance, model_name, field_name)


@register.simple_tag
def id_photo_source_attrs(file_field):
    """證件預覽 <img> 的原圖尺寸（T-423）：預覽載入的是縮圖，裁切參數的 src_w／src_h 仍要用原圖（已轉正）的尺寸。

    讀不到尺寸時不輸出，前端照舊用圖片本身的 naturalWidth/Height。
    """
    from sales.services.id_card_crop import oriented_size

    size = oriented_size(file_field) if file_field else None
    if not size:
        return ""
    return format_html(' data-source-width="{}" data-source-height="{}"', size[0], size[1])


@register.filter
def id_copy_label(order):
    """訂單頁「列印與簽署文件」的影本入口（T-208）：適用時回傳「身分證」或「居留證」，不適用回傳空字串。"""
    from sales.services import form_print

    return form_print.id_copy_document_label(order) if form_print.id_copy_applies(order) else ""
