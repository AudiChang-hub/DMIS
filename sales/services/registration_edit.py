"""領牌資料存檔後的連動（T-147；2026-11-14 T-172 A′ 改成按「確認完成」才完成）。

- 領牌日與車牌可以事先分別填寫、自動儲存；確認前的日期只是預計日（不進報表、不觸發獎勵撤銷），
  依預計日試算規費、預估成本與傭金；獎勵依訂單成立日預先觸發（T-176）。
- 實際領牌後按「確認完成」（`finish_registration`）才算實際領牌日：依這一天重判獎勵資格、鎖定成本、獎勵、
  傭金，訂單轉待交車；文件選填。
- 確認後任何人、任何訂單狀態都能再改領牌日與車牌（使用者 2026-11-14 第 2 題選 (2)，沿用 T-147）。
- 改領牌日：系統算出的規費、牌照稅、領牌稅金收支，以及成本、獎勵、傭金依新日期重算；人工改過的值保留。
- 只改車牌：不重算任何金額。
- 已結算台數獎金的訂單維持訂單驗證原本的阻擋，不另做跨期處理（台數獎金流程由 T-148 重新設計）。
- 每次改領牌日或車牌都寫 OrderChange（改前、改後）。
- 同一格的發票號碼與發票日期（T-388）一起自動儲存，不重算任何金額；有改一樣寫 OrderChange（改前、改後）。
"""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from sales.models import OrderChange, OrderEvent, OrderOperationsProfile
from sales.services.agency_fee import default_agency_fee, plate_fee_waived, registration_fee_cost
from sales.services.dealer_commission import apply_order_dealer_commission
from sales.services.dealer_reward_campaign import apply_order_dealer_rewards
from sales.services.incentive_rule import apply_order_incentive_rule
from sales.services.operations_sync import sync_order_operations
from sales.services.settlement_cost import apply_order_settlement_cost, resolve_settlement_cost


def _date_text(value):
    return f"{value:%Y/%m/%d}" if value else "未填"


def record_registration_change(order, *, actor_name, before_date, before_plate):
    """改前、改後寫進 OrderChange；沒有變動時不寫。回傳 (日期有改, 車牌有改)。"""
    date_changed = order.registration_date != before_date
    plate_changed = (order.final_plate_number or "") != (before_plate or "")
    changes = {}
    if date_changed:
        # 確認前改的是預計日（T-172 A′）。
        label = "實際領牌日期" if order.registration_completed_at else "預計領牌日期"
        changes[label] = {"before": _date_text(before_date), "after": _date_text(order.registration_date)}
    if plate_changed:
        changes["車牌號碼"] = {"before": before_plate or "未填", "after": order.final_plate_number or "未填"}
    if changes:
        summary = "、".join(f"{label} {value['before']} → {value['after']}" for label, value in changes.items())
        OrderChange.objects.create(order=order, actor_name=actor_name, reason=f"領牌資料：{summary}", changes=changes)
    return date_changed, plate_changed


INVOICE_LABELS = {"balance_invoice_number": "發票號碼", "invoice_date": "發票日期"}


def save_registration_invoice(order, form, *, actor_name):
    """領牌區塊的發票號碼與發票日期（T-388）：只寫有改的欄位，改前、改後照領牌日與車牌的方式寫 OrderChange。

    重新讀取營運資料、只存這兩欄（加上更新時間與人員），不覆蓋同一次存檔裡領牌連動剛重算的成本、獎勵與傭金；
    照常觸發存檔訊號（搜尋索引跟著更新）。回傳有改的欄位標籤清單。"""
    changed = form.changed_values()
    if not changed:
        return []
    profile, _created = OrderOperationsProfile.objects.get_or_create(order=order)
    for name, (_before, after) in changed.items():
        setattr(profile, name, after)
    profile.updated_by = actor_name
    profile.save(update_fields=[*changed, "updated_by", "updated_at"])

    def text(value):
        return _date_text(value) if hasattr(value, "year") or value is None else (value or "未填")

    changes = {INVOICE_LABELS[name]: {"before": text(before), "after": text(after)} for name, (before, after) in changed.items()}
    summary = "、".join(f"{label} {value['before']} → {value['after']}" for label, value in changes.items())
    OrderChange.objects.create(order=order, actor_name=actor_name, reason=f"領牌資料：{summary}", changes=changes)
    return list(changes)


def finish_registration(order, actor_name):
    """完成領牌並固定成本、獎勵與傭金；回傳 (成功, 訊息)。中古車叫「過戶」，不套新車結算成本、不檢查成本規則（T-443）。"""
    step = order.registration_step_name
    if not order.is_used_transaction and not resolve_settlement_cost(order.vehicle_model_id, order.registration_date):
        return False, "找不到符合機種及領牌日期的車輛結算成本規則，請先至車型資料補建後再完成領牌。"
    try:
        order.complete_registration(actor_name)
    except ValidationError as exc:
        return False, " ".join(exc.messages)
    apply_order_settlement_cost(order, actor_name, lock=True)
    apply_order_incentive_rule(order, actor_name, lock=True)
    apply_order_dealer_rewards(order, force=True, actor_name=actor_name)
    apply_order_dealer_commission(order, lock=True)
    OrderEvent.objects.create(
        order=order,
        event_type="registration_completed",
        description=f"確認{step}完成：實際{step}日 {order.registration_date}／{order.final_plate_number}",
        actor_name=actor_name,
    )
    # T-401 A-27：用詞同狀態名稱「待交車」；全站其他「待交付」留給 T-400 C-09。
    return True, f"已確認{step}完成，實際{step}日已鎖定，訂單進入待交車。"


def _resync_registration_tax(order):
    """領牌稅金收支依新領牌日重算，人工改過的欄位保留。
    一般同步（sync_order_operations）不重算已完成與取消的訂單，這裡補上，任何狀態改領牌日都一致。"""
    profile = OrderOperationsProfile.objects.filter(order=order).first()
    if profile is None:
        return
    manual = set(profile.manual_financial_fields or [])
    if "registration_tax_expense" not in manual:
        profile.registration_tax_expense = Decimal(registration_fee_cost(order) or 0)
    if "registration_tax_income" not in manual:
        profile.registration_tax_income = Decimal("0") if plate_fee_waived(order) else profile.registration_tax_expense
    if "agency_fee_income" not in manual:
        profile.agency_fee_income = Decimal(default_agency_fee(order, profile) or 0)
    profile.save(update_fields=["registration_tax_expense", "registration_tax_income", "agency_fee_income", "updated_at"])


def _recalculate_after_date_change(order, actor_name):
    """已完成領牌的單改了領牌日：依新日期重套版本後再固定；人工輸入的值由各服務照舊保留。"""
    profile, _created = OrderOperationsProfile.objects.get_or_create(order=order)
    unlock = {"incentive_locked_at": None, "dealer_commission_locked_at": None}
    manual = set(profile.manual_financial_fields or [])
    if not (profile.vehicle_cost_manual or "vehicle_cost" in manual):
        unlock["vehicle_cost_locked_at"] = None
    OrderOperationsProfile.objects.filter(pk=profile.pk).update(**unlock)
    if "vehicle_cost_locked_at" in unlock:
        apply_order_settlement_cost(order, actor_name, lock=True)
    apply_order_incentive_rule(order, actor_name, lock=True)
    apply_order_dealer_rewards(order, force=True, actor_name=actor_name)
    apply_order_dealer_commission(order, lock=True)


@transaction.atomic
def apply_registration_edit(order, *, actor_name, before_date, before_plate):
    """領牌資料存檔後呼叫（訂單已存入新值）。回傳 {"completed": False, "notes": [(等級, 訊息)]}。

    存檔不會完成領牌（T-172 A′）；`completed` 保留給呼叫端相容，一律 False。"""
    notes = []
    date_changed, _plate_changed = record_registration_change(
        order, actor_name=actor_name, before_date=before_date, before_plate=before_plate,
    )
    if date_changed:
        # 領牌稅金依新日期重算；人工改過的保留（使用者 2026-11-11 T-147，取代 11-07 T-127 p6「覆蓋人工金額」）。
        sync_order_operations(order.pk)
        _resync_registration_tax(order)
    if order.is_registration_complete:
        if date_changed and order.registration_date:
            _recalculate_after_date_change(order, actor_name)
        return {"completed": False, "notes": notes}
    # 尚未確認：依預計日帶入預估成本與傭金；獎勵依訂單成立日（預計日不影響，T-176）。不自動完成。
    apply_order_settlement_cost(order, actor_name)
    apply_order_incentive_rule(order, actor_name)
    apply_order_dealer_rewards(order, actor_name=actor_name)
    apply_order_dealer_commission(order)
    return {"completed": False, "notes": notes}
