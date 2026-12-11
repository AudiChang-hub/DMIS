"""應收與實收分離；自行新增的款項依明確分類加總，不猜測項目文字。"""
from decimal import Decimal

ZERO = Decimal("0")
EXPECTED_KEYS = {"deposit", "balance", "installment_disbursement", "platform_disbursement"}
# 已取消類的單（取消、取消待退款、例外結案）不再推算系統應收（使用者 2026-11-06 B 方案，T-113）。
CLOSED_SALE_STATUSES = {"cancelled", "cancel_refund_pending", "exception_closed"}
# 其中已結束的（不再等退款結算），沒有待收就算已收清。
FINAL_CLOSED_STATUSES = {"cancelled", "exception_closed"}
# 交車頁應收計算式的分期那一行（T-431 A-03，同建立訂單與訂購單「由分期公司支付」的車價分期）。
SPLIT_LABEL = "車價分期（由分期公司付）"
# 微電車分期單（T-521，使用者 2026-12-10）：分期列只寫「分期」、只顯示金額，不寫由誰付。
MICRO_SPLIT_LABEL = "分期"


def split_label(order):
    """分期列名稱：微電車分期單寫「分期」，其他照舊。"""
    return MICRO_SPLIT_LABEL if order.is_micro_installment else SPLIT_LABEL


def is_settled_history(order):
    """Excel 匯入、已離開進行中狀態的訂單＝已人工處理完的歷史資料，收款一律算已收清（T-276，使用者 2026-11-21 B 方案）。

    只決定 payment_summary 的 settled（收款確認）；應收、尾款、溢收與舊應收列（legacy_settled）照舊，統計不受影響。
    進行中的匯入單（imported_balance.OPEN_STATUSES）仍依實收判斷，交車前照常要收清。與 settled_history_q 同一口徑。"""
    from .imported_balance import OPEN_STATUSES
    return order.status not in OPEN_STATUSES and hasattr(order, "legacy_snapshot")


def settled_history_q():
    """is_settled_history 的查詢版本：篩選、報表讀已存的收款確認時，匯入歷史單一律算已收款，不寫資料。"""
    from django.db.models import Q
    from .imported_balance import OPEN_STATUSES
    return Q(legacy_snapshot__isnull=False) & ~Q(status__in=OPEN_STATUSES)


def payment_summary(order, records=None):
    from .customer_receivable import default_customer_balance
    from .operations_sync import _expected_installment_disbursement

    records = list(order.payment_records.all()) if records is None else list(records)
    keyed = {p.system_key: p for p in records if p.system_key}
    deposit = keyed["deposit"].expected_amount if "deposit" in keyed else (order.deposit_amount or ZERO)
    balance = keyed["balance"].expected_amount if "balance" in keyed else default_customer_balance(order)
    customer_expected = deposit + balance
    if order.payment_type == "installment" and order.cash_receivable_v2 and balance <= ZERO and deposit > ZERO:
        # 分期單客人應付＝總價－分期金額，多退少補（T-509，使用者 2026-12-09 選 B）：約定訂金超過客人應付時，
        # 應收停在客人應付，超出的訂金收妥後算溢收（應退客人）。人工改過的尾款（>0）照舊。
        from .customer_receivable import installment_payable
        payable = installment_payable(order)
        if payable is not None:
            customer_expected = min(customer_expected, payable)
    lender_expected = (keyed["installment_disbursement"].expected_amount if "installment_disbursement" in keyed
                       else _expected_installment_disbursement(order)) if order.payment_type == "installment" else ZERO
    totals = {"customer": ZERO, "lender": ZERO}
    for record in records:
        if record.confirmed:
            totals[record.effective_receipt_kind] += record.received_amount or ZERO
    # 舊有人工新增應收仍是額外義務，不能因介面簡化而消失。
    for record in records:
        if record.system_key not in EXPECTED_KEYS:
            if record.effective_receipt_kind == "lender":
                lender_expected += record.expected_amount or ZERO
            else:
                customer_expected += record.expected_amount or ZERO
    historical = order.status == "completed" and hasattr(order, "legacy_snapshot")
    # 未完成的 Excel 匯入訂單：沒打「車行收款」V 時，以 Excel 收款價＋強制險收入作為客戶應收（方案 C）。
    from .imported_balance import imported_due
    imported = imported_due(order)
    imported_open = bool(imported and not imported["paid_in_excel"])
    if imported and imported["paid_in_excel"]:
        # 「車行收款」打 V＝已收清：應收以已收為準（尾款 0），不補收款紀錄。
        customer_expected = totals["customer"]
    if imported_open:
        # 匯入時建立的「歷史收款」列（legacy_cash／legacy_card）是實收，不是額外應收。
        extra = sum((p.expected_amount or ZERO for p in records
                     if p.system_key not in EXPECTED_KEYS and not p.system_key.startswith("legacy_")
                     and p.effective_receipt_kind == "customer"), ZERO)
        customer_expected = imported["total"] + extra
    if historical:
        # 已完成 Excel 訂單沒有當時完整價款快照，不憑現在欄位補出未曾存在的應收。
        customer_expected = sum((p.expected_amount for p in records if p.effective_receipt_kind == "customer"), ZERO)
        lender_expected = sum((p.expected_amount for p in records if p.effective_receipt_kind == "lender"), ZERO)
    closed_sale = order.status in CLOSED_SALE_STATUSES
    if closed_sale:
        # 取消後系統應收列已清除，不能再從訂單的約定訂金、尾款、撥款欄位推算回來；只算人工新增的應收列。
        manual = [p for p in records if p.system_key not in EXPECTED_KEYS and not p.system_key.startswith("legacy_")]
        customer_expected = sum((p.expected_amount or ZERO for p in manual if p.effective_receipt_kind != "lender"), ZERO)
        lender_expected = sum((p.expected_amount or ZERO for p in manual if p.effective_receipt_kind == "lender"), ZERO)
    customer_due = max(customer_expected - totals["customer"], ZERO)
    lender_due = max(lender_expected - totals["lender"], ZERO)
    delivery_due = customer_due
    if not order.cash_receivable_v2 and not imported:
        # 舊流程的訂金欄已扣在尾款內，交付原本只核對尾款；不追加歷史阻擋條件。
        deposit_received = sum((p.received_amount for p in records if p.system_key == "deposit" and p.confirmed), ZERO)
        delivery_due = max(customer_expected - deposit - (totals["customer"] - deposit_received), ZERO)
    # 有既定應收的舊實收列仍須各自收清；新自由收款列的應收為零。
    legacy_settled = all(p.is_settled for p in records if (historical or p.system_key not in EXPECTED_KEYS) and p.expected_amount > 0)
    # 溢收只在系統建立的新口徑訂單推算；舊資料應收依據不完整，不自動判定多收。
    # 取消單的實收是沒收或待退的錢，由取消結算處理，不算溢收。
    overpay_known = order.cash_receivable_v2 and not historical and not closed_sale
    customer_overpaid = max(totals["customer"] - customer_expected, ZERO) if overpay_known else ZERO
    lender_overpaid = max(totals["lender"] - lender_expected, ZERO) if overpay_known and order.payment_type == "installment" else ZERO
    unconfirmed = sum((p.received_amount for p in records if not p.confirmed and p.received_amount > 0), ZERO)
    return dict(customer_expected=customer_expected, lender_expected=lender_expected,
                customer_received=totals["customer"], lender_received=totals["lender"],
                customer_due=customer_due, lender_due=lender_due,
                customer_overpaid=customer_overpaid, lender_overpaid=lender_overpaid,
                unconfirmed_received=unconfirmed,
                customer_settled=delivery_due <= 0, delivery_due=delivery_due,
                legacy_settled=legacy_settled,
                settled=is_settled_history(order) or bool(
                    (customer_expected + lender_expected > 0 or order.status in FINAL_CLOSED_STATUSES)
                    and customer_due <= 0 and lender_due <= 0 and legacy_settled))


def balance_breakdown(order, summary=None, records=None):
    """交車收尾款的應收對帳單（使用者 2026-10-22 T-73、T-76）。

    從組成項目開始：車價、配件、牌險、選號、其他費用…加總＝費用合計，扣已核准優惠＝總價，
    再扣舊車折抵、分期公司撥款、已收訂金、其他已收款＝應收。應收一律取 payment_summary 的 delivery_due
    （與交車判斷同一個數字）；逐項推算對不上（人工調整過的尾款、舊資料）時改列收支合計並標示 fallback，不另算一套。
    0 元的項目不列。"""
    from sales.services.deposit_step import deposit_overpaid_notice

    records = list(order.payment_records.all()) if records is None else list(records)
    summary = summary or payment_summary(order, records)
    due = summary["delivery_due"]
    customer = [p for p in records if p.effective_receipt_kind != "lender"]
    extras = sum((p.expected_amount or ZERO for p in customer if p.system_key not in EXPECTED_KEYS), ZERO)
    base = summary["customer_expected"] - extras  # 訂金＋尾款的應收
    deposit_received = sum((p.received_amount or ZERO for p in customer if p.system_key == "deposit" and p.confirmed), ZERO)
    # 尾款區勾「已退客人」登記的退還溢收（T-495）另列一行「已退客人 +$」，不併進「其他已收款」（否則會出現 −$-1,710）。
    from sales.services.payment_ledger import is_overpayment_refund
    refund_rows = [{"label": "已退客人", "amount": -(p.received_amount or ZERO), "pk": p.pk,
                    "hint": "・".join(part for part in (p.received_on and f"{p.received_on:%Y/%m/%d}", p.payment_method,
                                                         p.confirmed_by and f"經手 {p.confirmed_by}") if part)}
                   for p in customer if p.confirmed and is_overpayment_refund(p)]
    refunded = sum((row["amount"] for row in refund_rows), ZERO)
    other_received = summary["customer_received"] - deposit_received + refunded

    # 配件金列列實際折抵（最多折到配件小計 0，T-305），子項加總＝配件合計。
    accessories = [(f"{line.name}{'（配件金）' if line.is_credit else ''}{f' ×{line.quantity}' if line.quantity != 1 else ''}", line.effective_total)
                   for line in order.accessory_lines if line.effective_total]
    fees = [(fee.name or "其他費用", fee.amount) for fee in order.other_fees.all() if fee.amount]
    charges = [
        {"label": "車價", "amount": order.vehicle_price or ZERO, "items": []},
        {"label": "配件", "amount": order.accessory_total or ZERO, "items": accessories},
        {"label": "牌險費", "amount": order.plate_insurance_fee or ZERO, "items": []},
        {"label": "選號費", "amount": order.plate_selection_fee or ZERO, "items": []},
        {"label": "動保設定費", "amount": order.lien_registration_fee or ZERO, "items": []},
        {"label": "分期開辦費", "amount": order.effective_installment_fee or ZERO, "items": []},
        {"label": "其他費用", "amount": order.other_fee_total or ZERO, "items": fees},
        {"label": "舊車稅", "amount": order.old_vehicle_tax or ZERO, "items": []},
    ]
    # 配件金把配件小計折到 0 元時，「配件」列仍保留並註明折抵多少，不讓人以為配件沒算（T-312）；只改顯示，金額照舊是 0。
    credit = order.accessory_credit
    if credit.credit_face and not charges[1]["amount"]:
        charges[1]["note"] = f"配件金折抵 ${credit.credit_applied:,.0f}" + (f"，${credit.credit_void:,.0f} 作廢" if credit.credit_void else "")
    charges = [row for row in charges if row["amount"] or row.get("note")]
    charges_total = sum((row["amount"] for row in charges), ZERO)
    discount = order.approved_discount_amount or ZERO
    # 折扣列：有優惠備註（內部）就顯示備註（T-494，只限店內交車步驟），否則同訂購單、簽署頁的折扣名稱，沒填寫「已核准優惠」（T-467）。
    from sales.services.contract_ledger import discount_label
    discount_name = (order.discount_internal_note or "").strip() or discount_label(order.discount_reason)
    total = charges_total - discount
    valuation = order.old_vehicle_valuation or ZERO
    lender = total - valuation - base
    deductions = []
    if valuation:
        deductions.append({"label": "舊車折抵", "amount": valuation})
    # 系統建立的分期單直接讀車價分期（T-431 A-03）：倒推的值在訂金多收時會少掉多收的部分；
    # 多收時應收照舊取 max(…, 0)＝delivery_due，畫面另顯示負數應退（T-509）。舊單照舊倒推。
    split = order.installment_split_amount if order.payment_type == "installment" and order.cash_receivable_v2 else ZERO
    if split > 0:
        deductions.append({"label": split_label(order), "amount": split})
        lender = max(lender - split, ZERO)  # 餘數為正＝客人應收比分期外應收少（人工調整過）→ 走備援顯示
    elif order.payment_type == "installment" and lender > 0:
        deductions.append({"label": split_label(order), "amount": lender})
        lender = ZERO
    if deposit_received:
        deductions.append({"label": "已收訂金", "amount": deposit_received})
    if other_received:
        deductions.append({"label": "其他已收款", "amount": other_received})
    computed = total + extras - sum((row["amount"] for row in deductions), ZERO) + refunded
    exact = lender == ZERO and charges_total == order.pre_discount_total and max(computed, ZERO) == due
    lines = ([(row["label"], row["amount"], "+") for row in charges]
             + ([(discount_name, discount, "-")] if discount else [])
             + ([("其他應收", extras, "+")] if extras else [])
             + [(row["label"], row["amount"], "-") for row in deductions]
             + [(row["label"], row["amount"], "+") for row in refund_rows])
    # 多收（T-492 現金單；T-509 使用者 2026-12-09 起分期單也一樣）：尾款區的應收顯示負數並標「多收，應退客人」。
    # 只是呈現：due（＝delivery_due，交車判斷）仍是 0，customer_due／customer_overpaid 的意義不變。
    overpaid = summary["customer_overpaid"]
    # 分期訂金多收的琥珀提醒（A-04）和應退不重複：已顯示應退或已登記已退客人時不再提醒（T-509 方案第 3 節）。
    deposit_notice = "" if overpaid or refund_rows else deposit_overpaid_notice(order, records)
    fallback = []
    if not exact:
        fallback = [{"label": "客戶應收合計", "amount": summary["customer_expected"], "sign": "+"},
                    {"label": "已收款", "amount": summary["customer_received"], "sign": "-"}]
    return {
        "due": due, "overpaid": overpaid, "signed_due": due - overpaid, "exact": exact, "charges": charges, "charges_total": charges_total, "discount": discount,
        "discount_label": discount_name,
        "total": total, "extras": extras, "deductions": deductions, "lines": lines if exact else [], "fallback": fallback,
        "received": summary["customer_received"],
        # T-495：已退客人的退還溢收；received_gross＝退款前的已確認收款（應收卡寫「已確認收款 $86,000、已退客人 $1,710」）。
        "refund_rows": refund_rows, "refunded": refunded, "received_gross": summary["customer_received"] + refunded,
        "disbursement": installment_disbursement_basis(order, records),
        "deposit_overpaid": deposit_notice,
    }


def installment_disbursement_basis(order, records=None):
    """分期公司撥款預計的算法（T-431 A-03）：預計＝車價分期 × 撥款比例（建單時保存的分期方案快照），
    交車頁與訂單總覽「收入與支出」的小字用，把車價分期和撥款預計兩個數字串起來。
    固定金額方案、本單另填沒有比例、撥款應收人工改過時不列，免得寫出對不上的算式。"""
    if order.payment_type != "installment":
        return None
    snapshot = order.installment_plan_snapshot or {}
    rate = snapshot.get("expected_disbursement_rate")
    if rate is None or snapshot.get("expected_disbursement_method") == "fixed":
        return None
    records = list(order.payment_records.all()) if records is None else records
    record = next((p for p in records if p.system_key == "installment_disbursement"), None)
    if record is None or record.expected_amount_overridden:
        return None
    rate = Decimal(str(rate))
    bonus = Decimal(str(snapshot.get("extra_disbursement_bonus") or 0))
    prefix = MICRO_SPLIT_LABEL if order.is_micro_installment else "車價分期"
    formula = f"{prefix} ${order.installment_split_amount:,.0f} × 撥款比例 {rate.normalize():f}%"
    if bonus:
        formula += f"＋額外撥款獎金 ${bonus:,.0f}"
    return {"expected": record.expected_amount or ZERO, "formula": formula}


def effective_records(records):
    """排除已被沖銷的收款與其沖銷列（兩者淨額為零）；退款列保留為實際退回。"""
    records = list(records)
    reversed_ids = {p.reverses_id for p in records if p.entry_type == "reversal" and p.reverses_id}
    return [p for p in records if p.entry_type != "reversal" and p.pk not in reversed_ids]


def disbursement_receipts(order, records=None):
    records = effective_records(order.payment_records.all() if records is None else records)
    if order.payment_type == "installment":
        return [p for p in records if p.confirmed and p.effective_receipt_kind == "lender"]
    if order.source_type == "platform":
        if hasattr(order, "legacy_snapshot"):
            # Excel 匯入的平台單以「歷史收款」同步過實際車價收入，維持舊規則，不還原既有金額。
            return [p for p in records if p.confirmed and p.effective_receipt_kind == "customer" and p.system_key != "deposit"]
        # 平台撥款只認對帳頁入帳的平台撥款列；客人另付的牌險等款項不是平台撥款（T-96）。
        return [p for p in records if p.confirmed and p.effective_receipt_kind == "lender"]
    return []
