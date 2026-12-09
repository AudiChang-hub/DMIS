"""中古車訂單（T-443，使用者 2026-12-07 選方案 A）：口徑只寫在 BUSINESS_RULES「中古車」。

- 開單時車型、車色直接打字：系統以廠牌「中古車」、停用（active=False）建立車型與車色，比照 Excel 匯入的佔位車型；
  不上型錄、不進庫存與新車清單，全系統讀 `order.vehicle_model`／`order.color` 的地方照常顯示打的字。
- 中古車不占新車庫存：配車步驟改成「確認車輛資料」，按下後訂單進「已配車」但不綁庫存車。
"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from sales.models import OrderEvent, SalesOrder, VehicleColor, VehicleModel

USED_VEHICLE_BRAND = "中古車"
MODEL_MAX_LENGTH = 120
COLOR_MAX_LENGTH = 80


def is_used_vehicle_model(model):
    return bool(model) and (model.brand or "").strip() == USED_VEHICLE_BRAND


def detail_vehicle_text(model):
    """舊版明細表「車價」列的項目：中古車只印開單時打的車型，不印佔位廠牌「中古車／」（使用者 2026-12-09 選 A，
    交易類型已寫「中古車交易」）；新車照舊「廠牌／車型」。網頁版與 reportlab 備援共用。"""
    return model.name if is_used_vehicle_model(model) else str(model)


def used_vehicle_text(order):
    """表單預帶的中古車車型與車色文字：中古車專用車型直接用名稱，其他車型用「廠牌 車型」。"""
    if not order or not order.vehicle_model_id:
        return "", ""
    model = order.vehicle_model
    model_text = model.name if is_used_vehicle_model(model) else f"{model.brand} {model.name}".strip()
    return model_text, order.color.name if order.color_id else ""


def resolve_used_vehicle(model_text, color_text, energy_type=""):
    """找到就用、沒有就建（同名同色共用一筆）。回傳 (車型, 車色)。"""
    model_text = " ".join((model_text or "").split())[:MODEL_MAX_LENGTH]
    color_text = " ".join((color_text or "").split())[:COLOR_MAX_LENGTH] or "未記錄"
    if not model_text:
        raise ValidationError("請填寫中古車車型。")
    energy_type = energy_type if energy_type in VehicleModel.EnergyType.values else VehicleModel.EnergyType.GAS
    model = VehicleModel.objects.filter(
        brand=USED_VEHICLE_BRAND, name__iexact=model_text, model_number="", model_year=None, model_code="",
    ).order_by("pk").first()
    if model is None:
        # 不走 full_clean：油車排氣量是新車領牌試算用，中古車不試算規費（Q13），留空。
        model = VehicleModel(brand=USED_VEHICLE_BRAND, name=model_text, energy_type=energy_type, active=False)
        model.save()
    color = VehicleColor.objects.filter(vehicle_model=model, name__iexact=color_text).order_by("pk").first()
    if color is None:
        color = VehicleColor.objects.create(vehicle_model=model, name=color_text, active=False)
    return model, color


@transaction.atomic
def confirm_used_vehicle(order_id, *, identifier, actor_name):
    """中古車「確認車輛資料」：待配車 → 已配車，不綁庫存車；引擎／車身號碼選填，可之後再改。"""
    order = SalesOrder.objects.select_for_update(of=("self",)).get(pk=order_id)
    if not order.skips_inventory_allocation:
        raise ValidationError("只有中古車交易的訂單可以不配庫存車。")
    if not order.is_editable:
        raise ValidationError("此訂單已交付、完成或進入取消流程，不能確認車輛資料。")
    if order.allocated_at:
        raise ValidationError("此訂單已確認車輛資料。")
    order.ensure_transition(SalesOrder.Status.ALLOCATED)
    identifier = " ".join((identifier or "").split()).upper()[:60]
    order.used_vehicle_identifier = identifier
    order.allocated_at = timezone.now()
    order.status = SalesOrder.Status.ALLOCATED
    order.save(update_fields=["used_vehicle_identifier", "allocated_at", "status", "updated_at"])
    detail = f"引擎／車身號碼 {identifier}" if identifier else "未填引擎／車身號碼"
    OrderEvent.objects.create(order=order, event_type="used_vehicle_confirmed", actor_name=actor_name,
                              description=f"確認中古車車輛資料（不占新車庫存）：{detail}")
    return order
