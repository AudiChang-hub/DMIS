"""訂單「收入與支出」的版面分組：只決定欄位放在哪一側、哪一組，不改任何計算。

收入合計＝實際車價收入（欄位 actual_disbursement）＋收入欄位＋獎勵與補助；支出合計＝車輛成本＋支出欄位；
兩者相減即為 OrderOperationsProfile.net_profit。
"""
from decimal import Decimal

from sales.models import OrderOperationsProfile

ZERO = Decimal("0")

INCOME_GROUPS = (
    ("車價收入", "訂單車價；分期那筆依期數撥款比例計算，現金、刷卡、匯款全額", ("actual_disbursement",)),
    ("領牌相關", "客戶支付的牌險與選號；牌險多收的部分記在「牌險手續費收入」", ("registration_tax_income", "compulsory_insurance_income", "plate_selection_income")),
    ("手續費", "", ("agency_fee_income", "installment_fee_income", "card_fee_income", "other_income")),
    ("中古與報廢", "", ("used_vehicle_income", "scrap_agency_income", "scrap_vehicle_income")),
    ("獎勵與補助", "依實際領牌日期套用車型版本", OrderOperationsProfile.INCENTIVE_FIELDS),
    ("歷史匯入欄位", "舊資料合併欄位，新訂單通常為 0", ("card_installment_fee_income", "yamaha_bonus_income", "friendly_dealer_bonus_income")),
)
EXPENSE_GROUPS = (
    ("車輛成本", "", ("vehicle_cost",)),
    ("領牌相關", "監理站規費、強制險與選號", ("registration_tax_expense", "compulsory_insurance_expense", "plate_selection_expense")),
    ("傭金", "", ("dealer_commission_expense",)),
    # T-341：順序跟收入側一致（牌險 → 分期 → 刷卡）。
    ("手續費", "", ("plate_insurance_fee_expense", "installment_fee_expense", "card_fee_expense")),
    ("贈品、運費與中古車", "", ("gift_expense", "shipping_expense", "used_vehicle_expense")),
    ("歷史匯入欄位", "舊資料合併欄位，新訂單通常為 0", (
        "legacy_card_fee_expense", "gift_shipping_expense", "friendly_dealer_bonus_expense",
        "first_sale_bonus_expense", "volume_bonus_expense",
    )),
)
LABELS = {
    "actual_disbursement": "實際車價收入",
    # 欄位沿用 agency_fee_income；Excel 匯入單仍稱「代辦費收入」（使用者 2026-10-19）。
    "agency_fee_income": "牌險手續費收入",
    "dealer_commission_expense": "傭金支出（車行／本店人員）",
    "card_fee_expense": "刷卡手續費支出",
    "legacy_card_fee_expense": "匯入信用卡手續費支出",
}
HINTS = {
    "registration_tax_income": "預設等於規費支出",
    "registration_tax_expense": "號牌、行照、檢驗、公路養管、牌照稅",
    "compulsory_insurance_income": "預設等於強制險支出",
    "compulsory_insurance_expense": "依強制險年期帶入",
    "plate_selection_income": "客人付的選號費；沒有選號時為 0 元",
    "plate_selection_expense": "監理站 1,000 元；請代辦人員領牌時改成實際支出",
    "agency_fee_income": "牌險費－規費－強制險；少收為負數",
    "installment_fee_expense": "開辦費，預設跟分期手續費收入一樣",
    # T-332：只能人工填，系統不自動算、不帶牌險費差額。
    "plate_insurance_fee_expense": "自行填寫，系統不自動算；沒有就留 0",
}
LEGACY_GROUP = "歷史匯入欄位"
# 系統建立的中古車強制險傭金預設 0、有代辦才人工填（T-482 Q2=B）。
USED_INCENTIVE_HINT = "中古車沒有原廠獎勵活動；強制險傭金不自動帶入，有代辦強制險再填"


def ledger_fields():
    income = [name for _title, _hint, names in INCOME_GROUPS for name in names]
    expense = [name for _title, _hint, names in EXPENSE_GROUPS for name in names]
    return income, expense


def _amount(profile, name):
    return getattr(profile, name, None) or ZERO


def _source_tag(profile, form, name, manual):
    field = form.fields.get(name)
    if field is not None and field.disabled:
        return ("synced", "自動同步")
    if name in OrderOperationsProfile.MANUAL_PROTECTABLE_FINANCIAL_FIELDS:
        if name in manual or (name == "vehicle_cost" and profile.vehicle_cost_manual):
            return ("manual", "已人工調整")
        return ("system", "系統帶入")
    return ("", "")


def _installment_extra_bonus(order):
    """本單分期快照記下的額外撥款獎金；非分期單或快照沒有獎金時為 0。"""
    if order.payment_type != order.PaymentType.INSTALLMENT:
        return ZERO
    return Decimal(str((order.installment_plan_snapshot or {}).get("extra_disbursement_bonus") or 0))


def _order_overrides(profile):
    """依訂單狀況調整個別列的名稱與提示；只影響顯示。"""
    from sales.services.agency_fee import plate_fee_waived

    order = profile.order
    labels, hints = {}, {}
    payout = order.payout_reconciliation_kind
    if payout and profile.payment_disbursement_snapshot:
        hints["actual_disbursement"] = "已在統一撥款對帳入帳；金額有誤請到對帳頁取消入帳後更正"
    elif payout:
        # 分期、平台撥款入帳前是預估（使用者 2026-10-22 T-96）；入帳後才改稱實際並鎖定。
        labels["actual_disbursement"] = "預估車價收入"
        hints["actual_disbursement"] = (
            "可先填預估的平台撥款；在統一撥款對帳入帳後改為實際撥款" if payout == "platform"
            else "分期那筆×撥款比例＋客人自付車款；在統一撥款對帳入帳後改為實際"
        )
    bonus = _installment_extra_bonus(order)
    if bonus:
        # 額外撥款獎金已含在車價收入、計入淨利（T-285 A 案，使用者 2026-11-23）；金額取本單快照，0 不顯示。
        note = f"含分期公司額外撥款獎金 {bonus:,.0f} 元"
        base = hints.get("actual_disbursement", HINTS.get("actual_disbursement", ""))
        hints["actual_disbursement"] = f"{base}；{note}" if base else note
    if hasattr(order, "legacy_snapshot"):
        labels["agency_fee_income"] = "代辦費收入"
        hints["agency_fee_income"] = "Excel 匯入的代辦費"
    elif plate_fee_waived(order):
        for name in ("registration_tax_income", "compulsory_insurance_income"):
            hints[name] = "牌險費 0：沒有向客人收，支出由店家吸收"
    else:
        from sales.services.compulsory_gift import compulsory_insurance_gifted
        if compulsory_insurance_gifted(order):
            # 配件贈送強制險（T-309）：強制險支出照列、收入 0。
            hints["compulsory_insurance_income"] = "贈送強制險：不向客人收，支出由店家吸收"
            hints["agency_fee_income"] = "牌險費－規費（贈送強制險不扣）；少收為負數"
    if order.is_used_transaction:
        # 中古車的領牌步驟叫過戶（T-482）：收支列名與提示跟著改，只影響這張單的顯示，欄位、匯出與報表照舊。
        labels["registration_tax_income"] = "過戶規費收入"
        labels["registration_tax_expense"] = "過戶規費支出"
        hints["plate_selection_expense"] = "監理站 1,000 元；請代辦人員過戶時改成實際支出"
    return labels, hints


def _group_titles(order):
    """群組名稱依訂單調整（只影響顯示）：中古車的領牌步驟叫過戶，「領牌相關」改「過戶相關」（T-469）。"""
    if order.is_used_transaction:
        return {"領牌相關": f"{order.registration_step_name}相關"}
    return {}


def _block(groups, profile, form, manual, overrides=({}, {}), titles=None):
    from sales.forms import not_applicable_ledger_fields

    labels, hints = overrides
    not_applicable = not_applicable_ledger_fields(profile)
    rows_total = ZERO
    built = []
    for title, hint, names in groups:
        rows = []
        for name in names:
            if name not in form.fields:
                continue
            tag, tag_label = _source_tag(profile, form, name, manual)
            if name in not_applicable:
                # 代交車、中獎車（T-320）：固定 0，金額欄改顯示「不適用」，不給輸入框也不加來源標籤。
                tag, tag_label = "", ""
            # 金額一律整數；即時小計由 data-ledger-input 取值。
            form.fields[name].widget.attrs.update({
                "data-ledger-input": "", "placeholder": "0", "inputmode": "numeric", "step": "1",
            })
            rows.append({
                "name": name,
                "field": form[name],
                "label": labels.get(name) or LABELS.get(name) or form.fields[name].label,
                "hint": not_applicable[name] if name in not_applicable else hints.get(name, HINTS.get(name, "")),
                "not_applicable": name in not_applicable,
                "tag": tag,
                "tag_label": tag_label,
                "amount": _amount(profile, name),
            })
        if not rows:
            continue
        subtotal = sum((row["amount"] for row in rows), ZERO)
        rows_total += subtotal
        # 中古車沒有原廠獎勵活動（T-481）：說明改寫、不列活動判斷那行；強制險傭金等列照常顯示。
        used_incentive = title == "獎勵與補助" and profile.order.is_used_transaction
        built.append({
            "title": (titles or {}).get(title, title),
            "hint": USED_INCENTIVE_HINT if used_incentive else hint,
            "rows": rows,
            "subtotal": subtotal,
            "legacy": title == LEGACY_GROUP,
            "has_value": any(row["amount"] for row in rows),
            "incentive": title == "獎勵與補助",
            "used_incentive": used_incentive,
        })
    return {"groups": built, "total": rows_total}


def finance_totals(profile):
    """伺服器端的收入、支出合計；與 net_profit 使用同一組欄位。"""
    income_names, expense_names = ledger_fields()
    income = sum((_amount(profile, name) for name in income_names), ZERO)
    expense = sum((_amount(profile, name) for name in expense_names), ZERO)
    return {"income": income, "expense": expense, "net": income - expense}


def finance_ledger(form, profile):
    manual = set(profile.manual_financial_fields or [])
    overrides = _order_overrides(profile)
    titles = _group_titles(profile.order)
    return {
        "income": _block(INCOME_GROUPS, profile, form, manual, overrides, titles),
        "expense": _block(EXPENSE_GROUPS, profile, form, manual, overrides, titles),
    }
