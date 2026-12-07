"""領牌「確認完成」確認卡要列的值（使用者 2026-11-14 T-172 A′、T-176）：一律取資料庫現值，畫面看到的就是確認後會鎖定的值。"""
from django import template
from django.core.exceptions import ObjectDoesNotExist

from sales.models import RegistrationDocument
from sales.services.money import fmt
from sales.services.settlement_cost import resolve_settlement_cost

register = template.Library()


def _money(value):
    return fmt(value, missing="falsy", default=0)


def plate_fee_text(order):
    """牌險規費：稅金總額＋強制險費用（使用者 11/13 簡報 p2：例 715+658=1373），與收支頁「領牌試算」同一組欄位。
    固定整包規則沒有分項、強制險含在整包裡，只列試算合計。"""
    total = order.registration_calculated_total or 0
    if order.registration_bundle_fee or order.registration_tax_total < 0 or not total:
        return f"{_money(total)} 元（試算合計）"
    return f"{_money(order.registration_tax_total)}＋{_money(order.compulsory_insurance_fee)}＝{_money(total)} 元（稅金＋強制險）"


def _campaign_change_text(before, after, *, paid=frozenset()):
    """before／after：{活動 id: 名稱}。列出保留、將撤銷、新符合；已給付的撤銷項目註明待追回。"""
    kept = [name for campaign_id, name in after.items() if campaign_id in before]
    added = [name for campaign_id, name in after.items() if campaign_id not in before]
    revoked = [
        f"{name}（已給付，將列待追回）" if campaign_id in paid else name
        for campaign_id, name in before.items() if campaign_id not in after
    ]
    parts = []
    if kept:
        parts.append("保留 " + "、".join(kept))
    if revoked:
        parts.append("⚠ 將撤銷 " + "、".join(revoked))
    if added:
        parts.append("新符合 " + "、".join(added))
    return "；".join(parts) or "沒有符合的活動"


def _incentive_row(order, profile):
    from sales.services.dealer_reward_campaign import order_reward_dealer
    from sales.services.incentive_rule import INCENTIVE_FIELDS, resolve_incentive_campaigns

    before = {} if profile is None else {
        application.campaign_id: application.campaign_name for application in profile.incentive_applications.all()
    }
    dealer = order_reward_dealer(order)
    resolved = resolve_incentive_campaigns(
        order.vehicle_model if order.vehicle_model_id else None, order.source_type, order.registration_date,
        dealer.pk if dealer else None,
    )
    after = {campaign.pk: campaign.name for campaign, _amounts, _given in resolved}
    if not before and not after:
        return None
    text = _campaign_change_text(before, after)
    manual = set(profile.manual_financial_fields or []) & set(INCENTIVE_FIELDS) if profile else set()
    if manual and set(before) - set(after):
        text += "；人工輸入的金額不會自動改"
    return ("原廠獎勵", text)


def _dealer_reward_row(order):
    from sales.reporting.payout_models import DealerPayoutEntry
    from sales.services.dealer_reward_campaign import order_reward_dealer, resolve_dealer_reward_campaigns

    dealer = order_reward_dealer(order)
    before = dict(order.dealer_reward_lines.values_list("campaign_id", "campaign_name"))
    after = {
        campaign.pk: campaign.name
        for campaign in resolve_dealer_reward_campaigns(
            order.vehicle_model if order.vehicle_model_id else None, dealer.pk if dealer else None, order.registration_date,
        )
    }
    if not before and not after:
        return None
    prefix = f"reward:order:{order.pk}:campaign:"
    paid = {
        int(key[len(prefix):].split(":", 1)[0])
        for key in DealerPayoutEntry.objects.filter(source_key__startswith=prefix, paid=True).values_list("source_key", flat=True)
    }
    return ("車行獎勵", _campaign_change_text(before, after, paid=paid))


@register.simple_tag
def registration_lock_rows(order):
    """確認領牌完成前列出：實際領牌日、車牌、發票日期與號碼、牌險規費明細、車輛結算成本、原廠與車行獎勵的變化、已上傳的領牌文件。
    獎勵依這個日期重新判斷（T-176）：確認前依訂單成立日預先觸發的活動，不符合的會撤銷。文件全部選填，只列份數。"""
    step = order.registration_step_name  # 中古車叫「過戶」（T-443）
    rows = [
        (f"實際{step}日期", f"{order.registration_date:%Y/%m/%d}" if order.registration_date else "", not order.registration_date),
        ("車牌號碼", order.final_plate_number or "", not order.final_plate_number),
    ]
    try:
        profile = order.operations
    except ObjectDoesNotExist:
        profile = None
    # 發票日期、號碼（T-401 A-25）：和領牌日、車牌同一處填（T-388），一起列出；選填，空白寫「未填」、不擋確認。
    invoice_date = profile.invoice_date if profile is not None else None
    rows += [
        ("發票日期", f"{invoice_date:%Y/%m/%d}" if invoice_date else "未填", False),
        ("發票號碼", (profile.balance_invoice_number if profile is not None else "") or "未填", False),
        ("牌險規費", plate_fee_text(order), False),
    ]
    if order.is_used_transaction:
        # 中古車（T-443）：收購價人工填、不鎖定，不看新車成本規則；沒有傭金。沒填只提醒淨利待補，不擋確認。
        cost = profile.vehicle_cost if profile is not None else 0
        rows.append(("車輛成本（收購價）", f"{_money(cost)} 元（人工填，不鎖定）" if cost else "未填，淨利待補（不鎖定，之後再填）",
                     False))
        rows.append(("傭金", "中古車沒有傭金", False))
    else:
        rule = resolve_settlement_cost(order.vehicle_model_id, order.registration_date)
        if profile is not None and profile.vehicle_cost_manual:
            cost, missing = f"{_money(profile.vehicle_cost)} 元（人工輸入）", False
        elif rule:
            cost, missing = f"{_money(rule.amount)} 元", False
        else:
            cost, missing = "找不到成本規則，請先補建", bool(order.registration_date)
        rows.append(("車輛結算成本", cost, missing))
    if order.registration_date:
        for row in (_incentive_row(order, profile), _dealer_reward_row(order)):
            if row:
                rows.append((*row, False))
    uploaded = order.registration_documents.exclude(
        document_type__in=RegistrationDocument.retired_document_types()
    ).count()
    rows.append((f"{step}文件", f"已上傳 {uploaded} 份（選填）", False))
    return [{"label": label, "value": value, "missing": missing} for label, value, missing in rows]


def _rows(rows):
    return [{"label": label, "value": value, "missing": False} for label, value in rows]


@register.simple_tag
def close_lock_rows(order):
    """「確認結案」確認卡（T-401 A-29）：交車日期、收款、補助申請進度與結案後會怎樣。
    只是換掉原生確認框、列出後果，不加任何檢查、不擋（結案按了就給過，使用者 2026-10-15）。"""
    from django.utils import timezone

    from sales.models import SubsidyItem
    from sales.services.payment_summary import payment_summary

    summary = payment_summary(order)
    due = summary["customer_due"] or 0
    delivered = timezone.localtime(order.delivered_at) if order.delivered_at else None
    items = list(order.subsidy_items.all())
    applied = sum(item.status == SubsidyItem.Status.SUBMITTED for item in items)
    return _rows([
        ("交車日期", f"{delivered:%Y/%m/%d}" if delivered else "未記錄"),
        ("收款", f"應收 ${_money(summary['customer_expected'])}・" + (f"尚欠 ${_money(due)}" if due > 0 else "已收清")),
        ("補助", f"{applied}／{len(items)} 項已申請" if items else "沒有補助項目"),
        ("結案後", "移到「已結案」；可撤回"),
    ])


@register.simple_tag
def cancel_lock_rows(order):
    """「登記取消訂單」確認卡（T-401 A-29）：已配車輛會解除預留；有已確認實收的下一步要做退款結算。"""
    from sales.services.payment_ledger import ledger_totals

    received = ledger_totals(order)["customer"]["net"]
    rows = []
    if order.allocated_vehicle_id:
        rows.append(("已配車輛", f"{order.allocated_vehicle.identifier}：解除預留，回到可銷售"))
    rows.append(("已確認實收", f"${_money(received)}，下一步要做退款結算" if received > 0 else "沒有已確認實收，登記後直接完成取消"))
    return _rows(rows)
