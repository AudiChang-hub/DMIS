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


@register.simple_tag(takes_context=True)
def doc_crop(context, target, order):
    """補助區文件的裁切資料（T-451）：補助文件（SubsidyDocument）、沿用的下訂附件（evidence 含 attachment）、
    或已備好 crop 的唯讀預覽（新車主身分證）。不能裁切時回傳 None，畫面照舊。

    save_url：有權限（同上傳、刪除的訂單作業 operate）且補助還能改時才有，否則只顯示、不給調整。
    """
    from django.urls import reverse

    from sales.services import document_crop
    from sales.templatetags.screen_access import can_access

    if not target:
        return None
    if isinstance(target, dict):
        if "crop" in target:
            return target["crop"]
        attachment = target.get("attachment")
        if attachment is None:
            return None
        kind, side = document_crop.intake_kind(attachment)
        crop = document_crop.view(attachment.file, attachment.crop, kind, side,
                                  reverse("order_intake_attachment", args=[attachment.pk]))
        route, label, rerun = "order_intake_attachment_crop", attachment.get_kind_display(), False
        args = [order.pk, attachment.pk]
    else:
        kind, side = document_crop.subsidy_kind(target)
        crop = document_crop.view(target.file, target.crop, kind, side, reverse("subsidy_document_file", args=[target.pk]))
        route, label = "subsidy_document_crop", target.name or target.get_document_type_display()
        rerun = target.document_type in document_crop.SUBSIDY_CARD_SIDES
        args = [order.pk, target.pk]
    if not crop:
        return None
    allowed = order.can_manage_subsidy and can_access(context, route, *args)
    return {**crop, "save_url": reverse(route, args=args) if allowed else "", "label": label, "rerun": rerun}


@register.filter
def id_copy_label(order):
    """訂單頁「列印與簽署文件」的影本入口（T-208）：適用時回傳「身分證」或「居留證」，不適用回傳空字串。"""
    from sales.services import form_print

    return form_print.id_copy_document_label(order) if form_print.id_copy_applies(order) else ""
