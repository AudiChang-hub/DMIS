"""訂購單「價款明細」（T-467，使用者 2026-12-08）：排法比照交車頁「應收怎麼算」。

車價、配件（小字逐項）、牌險費、選號費…加到費用合計，扣折扣得總價，分期單再扣車價分期得分期外應收，
扣已收訂金得尾款（最大字）。訂購單 PDF、簽署頁、建單確認頁、成立頁共用這裡的列資料；
金額一律與訂購單收款資料（`order_contract_pdf.contract_payment_amounts`）同一組，不另算一套：
- 牌險照系統算時寫「另計」、不計入，尾款註明（牌險另計）（使用者 2026-10-20）。
- 0 元的費用不列；訂金 0 不列「已收訂金」。
- 贈送配件列在「配件」底下寫「贈送」、不計入配件總額；標題寫「N 項，其中 M 項贈送」。配件金列實際折抵（負數）。
- 折扣列顯示使用者填的名稱（discount_reason），沒填才寫「已核准優惠」；交車頁「應收怎麼算」同一規則。
- 舊車估價折抵、應收調整排在總價之前，總價與既有訂購單、確認頁的「總價」是同一個數字。
"""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sales.services.money import or_default
from sales.services.payment_summary import MICRO_SPLIT_LABEL, SPLIT_LABEL

ZERO = Decimal("0")
TITLE = "價款明細"
DISCOUNT_LABEL = "已核准優惠"


def discount_label(reason):
    """折扣列名稱：使用者填的名稱（例「配件金」「最終成交抹零」），沒填寫「已核准優惠」。"""
    return (reason or "").strip() or DISCOUNT_LABEL


@dataclass
class LedgerRow:
    label: str
    kind: str  # charge 費用｜item 配件子項｜subtotal 費用合計｜minus 扣項｜total 總價、分期外應收｜due 尾款
    amount: Decimal | None = None  # 有正負號；扣項是負數。text 有值時不顯示金額
    text: str = ""  # 取代金額的文字：「另計」「贈送」
    hint: str = ""  # 標籤旁的小字


@dataclass
class LedgerItem:
    name: str
    quantity: int
    kind: str  # purchase｜gift｜credit
    amount: Decimal  # purchase：本列小計（含工資）；credit：實際折抵（負數）；gift：0


@dataclass
class LedgerParts:
    """組成價款明細的資料；訂單（`contract_ledger`）與建單表單（`intake_ledger`）各自填入。"""
    vehicle_price: Decimal
    vehicle_hint: str
    accessories: list = field(default_factory=list)
    accessory_total: Decimal = ZERO
    plate_auto: bool = False
    plate_fee: Decimal = ZERO
    selection_fee: Decimal = ZERO
    lien_fee: Decimal = ZERO
    installment_fee: Decimal = ZERO
    other_fees: list = field(default_factory=list)  # [(名稱, 金額)]
    old_vehicle_tax: Decimal = ZERO
    discount: Decimal = ZERO
    discount_reason: str = ""
    valuation: Decimal = ZERO
    adjustment: Decimal = ZERO
    total: Decimal = ZERO
    financed: Decimal = ZERO
    receivable: Decimal = ZERO
    deposit: Decimal = ZERO
    deposit_date: date | None = None
    balance: Decimal = ZERO
    hidden_plate: Decimal = ZERO
    micro: bool = False  # 微電車分期單（T-521）：分期列只寫「分期」


def _money(value):
    return or_default(value, ZERO, missing="none")


def build_rows(parts):
    rows = [LedgerRow("車價", "charge", _money(parts.vehicle_price), hint=parts.vehicle_hint)]
    items = parts.accessories
    if items:
        counted = [item for item in items if item.kind != "credit"]
        gifts = sum(1 for item in counted if item.kind == "gift")
        hint = f"{len(counted)} 項" + (f"，其中 {gifts} 項贈送" if gifts else "") if counted else ""
        rows.append(LedgerRow("配件", "charge", _money(parts.accessory_total), hint=hint))
        for item in items:
            name = item.name + (f" ×{item.quantity}" if item.quantity != 1 else "")
            if item.kind == "gift":
                rows.append(LedgerRow(name, "item", text="贈送"))
            elif item.kind == "credit":
                rows.append(LedgerRow(f"{name}（配件金）", "item", item.amount))
            else:
                rows.append(LedgerRow(name, "item", item.amount))
    if parts.plate_auto:
        rows.append(LedgerRow("牌險費", "charge", text="另計"))
    elif parts.plate_fee:
        rows.append(LedgerRow("牌險費", "charge", parts.plate_fee))
    for label, value in (("選號費", parts.selection_fee), ("動保設定費", parts.lien_fee),
                         ("分期開辦費", parts.installment_fee)):
        if value:
            rows.append(LedgerRow(label, "charge", _money(value)))
    fees = [(name or "其他費用", _money(amount)) for name, amount in parts.other_fees if amount]
    if len(fees) == 1:
        rows.append(LedgerRow("其他費用", "charge", fees[0][1], hint=fees[0][0]))
    elif fees:
        rows.append(LedgerRow("其他費用", "charge", sum((amount for _, amount in fees), ZERO), hint=f"{len(fees)} 項"))
        rows += [LedgerRow(name, "item", amount) for name, amount in fees]
    if parts.old_vehicle_tax:
        rows.append(LedgerRow("舊車稅金", "charge", _money(parts.old_vehicle_tax)))
    deductions = []
    if parts.discount:
        deductions.append(LedgerRow(discount_label(parts.discount_reason), "minus", -parts.discount))
    if parts.valuation:
        deductions.append(LedgerRow("舊車估價折抵", "minus", -parts.valuation))
    if parts.adjustment:
        deductions.append(LedgerRow("應收調整", "minus", parts.adjustment))
    if deductions:
        subtotal = sum((row.amount for row in rows if row.kind == "charge" and row.amount is not None), ZERO)
        rows.append(LedgerRow("費用合計", "subtotal", subtotal))
        rows += deductions
    rows.append(LedgerRow("總價", "total", parts.total))
    if parts.financed:
        # 微電車分期單（T-521，使用者 2026-12-10）：只寫「分期」與金額、不加說明；分期大於車價時分期外應收註明「餘款」（不寫付款方式，使用者 2026-12-11）。
        beyond = parts.micro and parts.financed > _money(parts.vehicle_price)
        rows.append(LedgerRow(MICRO_SPLIT_LABEL if parts.micro else SPLIT_LABEL, "minus", -parts.financed))
        rows.append(LedgerRow("分期外應收", "total", parts.receivable, hint="餘款" if beyond else ""))
    if parts.deposit:
        rows.append(LedgerRow("已收訂金", "minus", -parts.deposit,
                              hint=parts.deposit_date.strftime("%Y-%m-%d") if parts.deposit_date else ""))
    # 尾款為負＝訂金多收、應退（T-509，使用者 2026-12-09：該寫退就寫退），金額照印 －$X；
    # 正數加註「應收」、0 不加註（T-514，使用者 2026-12-09）。
    direction = "多收，應退" if parts.balance < 0 else "應收" if parts.balance > 0 else ""
    hint = "、".join(part for part in (direction, "牌險另計" if parts.hidden_plate else "") if part)
    rows.append(LedgerRow("尾款", "due", parts.balance, hint=hint))
    return rows


def _vehicle_hint(model, color):
    return "／".join(part for part in (getattr(model, "name", ""), getattr(color, "label", "")) if part)


def contract_ledger(order):
    """訂購單的價款明細；總價、分期外應收、尾款與 `contract_payment_amounts` 相同。"""
    from sales.services.order_contract_pdf import contract_payment_amounts, printed_detail_total

    amounts = contract_payment_amounts(order)
    items = []
    for line in order.accessory_lines:
        if line.is_credit:
            items.append(LedgerItem(line.name, line.quantity, "credit", line.effective_total))
        elif line.line_type == "gift":
            items.append(LedgerItem(line.name, line.quantity, "gift", ZERO))
        else:
            items.append(LedgerItem(line.name, line.quantity, "purchase", line.line_total))
    parts = LedgerParts(
        vehicle_price=order.vehicle_price, vehicle_hint=_vehicle_hint(order.vehicle_model, order.color),
        accessories=items, accessory_total=_money(order.accessory_total),
        plate_auto=order.plate_insurance_auto, plate_fee=_money(order.plate_insurance_fee),
        selection_fee=_money(order.plate_selection_fee), lien_fee=_money(order.lien_registration_fee),
        installment_fee=_money(order.effective_installment_fee),
        other_fees=[(fee.name, fee.amount) for fee in order.other_fees.all()],
        old_vehicle_tax=_money(order.old_vehicle_tax),
        discount=_money(order.approved_discount_amount), discount_reason=order.discount_reason,
        valuation=_money(order.old_vehicle_valuation),
        adjustment=amounts["total"] - printed_detail_total(order),
        total=amounts["total"], financed=amounts["financed"], receivable=amounts["receivable"],
        deposit=amounts["deposit"], deposit_date=order.deposit_date, balance=amounts["balance"],
        hidden_plate=amounts["hidden_plate"], micro=order.is_micro_installment,
    )
    return build_rows(parts)


def intake_ledger(form, formset, fee_formset, amounts):
    """建單「確認送出」的價款明細：訂單還沒建立，從驗證後的表單組出同一組列。

    amounts 是 `order_wizard_views.confirm_amount_values` 算好的總價、分期、訂金、尾款（與建立後的
    contract_payment_amounts 同口徑）。逐項加總對不上時回傳 None，確認頁改回只列總價、已收訂金、尾款。
    """
    from sales.services.accessory_credit import breakdown, form_lines
    from sales.services.compulsory_gift import intake_plate_fee

    instance = form.instance
    data = form.cleaned_data
    items = []
    raw = []
    for row in formset.forms:
        cleaned = getattr(row, "cleaned_data", None) or {}
        if cleaned.get("DELETE") or not (cleaned.get("accessory_product") or (cleaned.get("custom_name") or "").strip()):
            continue
        raw.append(cleaned)
    credit = breakdown(form_lines(formset))
    applied = iter(credit.applied)
    for cleaned in raw:
        product = cleaned.get("accessory_product")
        name = (cleaned.get("custom_name") or "").strip() or str(product)
        quantity = cleaned.get("quantity") or 1
        if product is not None and product.kind == "credit":
            items.append(LedgerItem(name, quantity, "credit", -next(applied)))
        elif cleaned.get("line_type") == "gift":
            items.append(LedgerItem(name, quantity, "gift", ZERO))
        else:
            items.append(LedgerItem(name, quantity, "purchase",
                                    (_money(cleaned.get("amount")) + _money(cleaned.get("labor_fee"))) * quantity))
    fees = []
    for row in fee_formset.forms:
        cleaned = getattr(row, "cleaned_data", None) or {}
        if cleaned.get("DELETE") or not cleaned.get("name"):
            continue
        fees.append((cleaned["name"], _money(cleaned.get("amount"))))
    parts = LedgerParts(
        vehicle_price=_money(instance.vehicle_price),
        vehicle_hint=_vehicle_hint(data.get("vehicle_model"), data.get("color")),
        accessories=items, accessory_total=credit.total,
        plate_auto=instance.plate_insurance_auto, plate_fee=intake_plate_fee(form, formset),
        selection_fee=_money(instance.plate_selection_fee), lien_fee=_money(instance.lien_registration_fee),
        installment_fee=_money(instance.effective_installment_fee), other_fees=fees,
        old_vehicle_tax=_money(instance.old_vehicle_tax),
        discount=amounts["discount"], discount_reason="",
        total=amounts["total"], financed=amounts["financed"], receivable=amounts["receivable"],
        deposit=amounts["deposit"], deposit_date=data.get("deposit_date") if amounts["deposit"] else None,
        balance=amounts["balance"], hidden_plate=amounts["hidden_plate"],
        micro=bool(instance.payment_type == "installment" and data.get("vehicle_model")
                   and data["vehicle_model"].energy_type == "micro_electric"),
    )
    rows = build_rows(parts)
    visible = sum((row.amount for row in rows if row.kind == "charge" and row.amount is not None), ZERO)
    if visible - amounts["discount"] != amounts["total"]:
        return None
    return rows


def delivery_checklist(order):
    """交車前確認的配件清單（T-467，使用者 2026-12-08 同意示意圖）：數量｜品名｜金額，贈送標「贈送」，
    最後一列「配件總額（贈送不計）」＝價款明細的「配件」（`order.accessory_total`）。

    配件金、贈送強制險不是實物，照舊不列（T-305、T-309）；有配件金時多一列「配件金折抵」，金額欄加起來才等於配件總額。"""
    lines = order.delivery_accessory_lines
    credit = order.accessory_credit
    return {
        "lines": lines,
        "gifts": sum(1 for line in lines if line.line_type == "gift"),
        "credit_applied": credit.credit_applied,
        "total": order.accessory_total,
    }
