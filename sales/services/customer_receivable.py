"""客戶尾款的共同讀取口徑；不修改收款紀錄或歷史訂單。"""
from decimal import Decimal


def installment_customer_part(order):
    """分期單客人自付的部分（扣訂金前），即「分期外應收」。"""
    zero = Decimal("0")
    # 分期公司只分車款；牌險、選號、其他費用、舊車稅與配件由客人付（使用者 2026-10-10）。
    # 付款方式可多筆（使用者 2026-10-16）：分期以外的現金／刷卡／匯款車款也由客人付。
    # 已核准折扣與舊車估價：分期撥款不跟著折扣，從客人自付的部分扣（使用者 2026-10-17）。
    # 分期開辦費不在分期金額內，也由客人付（舊版公式「應收－分期金額」本來就含開辦費；收支的開辦費收入＝支出）：
    # 只有車價可以分期，分期外應收＝總價－車價分期金額（使用者 2026-10-20）。
    return (
        order.customer_vehicle_split_amount
        + plate_insurance_charged(order) + order.other_fee_total
        + (order.old_vehicle_tax or zero) + order.accessory_total
        + (order.effective_installment_fee or zero)
        - (order.approved_discount_amount or zero) - (order.old_vehicle_valuation or zero)
    )


def default_customer_balance(order):
    zero = Decimal("0")
    if order.payment_type == "installment":
        if order.cash_receivable_v2:
            # 系統建立的分期車行單：由車行付的費用先扣傭金（T-154），其餘分期單照分期外應收。
            dealer_due = dealer_account_due(order)
            part = installment_customer_part(order) if dealer_due is None else dealer_due
            return max(part - (order.deposit_amount or zero), zero)
        return max((order.actual_balance or zero) - (order.installment_amount or zero), zero)
    dealer_due = dealer_cash_credit(order)
    if dealer_due is not None:
        return max(dealer_due - (order.deposit_amount or zero), zero)
    return order.actual_balance or zero


def installment_payable(order):
    """分期單客人應付＝總價－分期金額（舊車折抵一併扣，即分期外應收），多退少補（T-509，使用者 2026-12-09：
    「總價扣掉分期的金額就是客人要多退少補的部分」）。取代 U-06／A-04「訂金多收不算溢收」。

    只適用系統建立的分期單（cash_receivable_v2、非 Excel 匯入）；其他回傳 None。分期車行單照 T-154 扣傭金
    （`dealer_account_due`），扣完不大於 0 時差額由給付頁付給車行、不算溢收，也回傳 None。回傳值不小於 0。"""
    if (order.payment_type != "installment" or not order.cash_receivable_v2
            or not order.pk or hasattr(order, "legacy_snapshot")):
        return None
    dealer_due = dealer_account_due(order)
    if dealer_due is not None:
        return dealer_due if dealer_due > 0 else None
    return max(installment_customer_part(order), Decimal("0"))


def dealer_account_due(order, profile=None):
    """系統建立的車行單向車行收的金額（扣訂金前）＝車行結算的合計，可為負（傭金比要收的費用多，差額付給車行）。

    - 現金單：原現金價－傭金＋牌險＋選號＋配件（T-120 p16，使用者 2026-11-06 選 A，取代 10-17「掛帳不扣傭金」）。
    - 分期單：分期外應收（牌險、選號、配件等由車行付的費用）－傭金（T-154，使用者 2026-11-12 選 B）；
      分期總價本身仍固定、不扣傭金，分期公司撥款不變。
    台數獎金結算後另外發放給車行（使用者 2026-11-17 T-203 選 C），不扣本單應收；車行結算本身已不扣台數獎金。
    Excel 匯入單與非車行單回傳 None。profile：呼叫端已取得的營運資料（給付頁整批計算用，T-281），省略時照舊查詢。"""
    from sales.services.dealer_settlement import dealer_settlement

    if (order.source_type != "dealer" or not order.cash_receivable_v2
            or not order.pk or hasattr(order, "legacy_snapshot")):
        return None
    settlement = dealer_settlement(order, profile)
    if settlement is None:
        return None
    return settlement["total"]


def dealer_cash_credit(order):
    """車行現金單的掛帳應收＝車行結算的「向車行收」金額（傭金直接在掛帳裡抵掉），不會變成溢收。
    只適用系統建立的車行現金單；分期車行單（見 `dealer_account_due`）、Excel 匯入單回傳 None。"""
    if order.payment_type == "installment":
        return None
    due = dealer_account_due(order)
    return None if due is None else max(due, Decimal("0"))


PLATE_INCOME_FIELDS = (
    "registration_tax_income", "compulsory_insurance_income", "plate_selection_income", "agency_fee_income",
)


def plate_insurance_charged(order):
    """向客人收的牌險＋選號（含舊有動保設定費）。

    預設就是訂單牌險＋選號；在收支頁人工調整過「領牌相關」收入（例如分期吸收規費與強制險、只收選號）時，
    改以領牌稅金＋強制險＋選號＋代辦費收入合計，應收跟著改（使用者 2026-10-14；
    2026-10-15 起牌險溢收記在牌險手續費收入，欄位 agency_fee_income）。
    """
    zero = Decimal("0")
    from sales.models import OrderOperationsProfile

    try:
        profile = order.operations if order.pk else None
    except OrderOperationsProfile.DoesNotExist:
        profile = None
    lien = order.lien_registration_fee or zero
    if profile is None or not set(PLATE_INCOME_FIELDS) & set(profile.manual_financial_fields or []):
        return (order.plate_insurance_fee or zero) + (order.plate_selection_fee or zero) + lien
    return sum((getattr(profile, name) or zero for name in PLATE_INCOME_FIELDS), zero) + lien


def customer_balance(order):
    # 優先採用已保存的應收，包含有原因與稽核的人工調整。
    payment = order.payment_records.filter(system_key="balance").first() if order.pk else None
    return payment.expected_amount if payment is not None else default_customer_balance(order)


def signed_customer_balance(order):
    """尾款的顯示值，可為負（T-509，使用者 2026-12-09：「統一開放負數…該寫收就寫收、該寫退就寫退」）。

    一般就是保存的尾款（customer_balance，≥0）；分期單約定訂金超過客人應付（`installment_payable`）時
    改成「客人應付－訂金」，負數＝訂金多收、應退客人。訂單總覽「金額與付款」、訂購單、建單確認頁的尾款用；
    判斷（交車、待辦、應收列）照舊用 customer_balance。"""
    balance = customer_balance(order)
    deposit = order.deposit_amount or Decimal("0")
    if balance <= 0 and deposit > 0:
        payable = installment_payable(order)
        if payable is not None and deposit > payable:
            return balance + payable - deposit
    return balance


def customer_receivable_total(order):
    """扣訂金前的客人應收：現金單的「應收」、分期單的「分期外應收」。

    尾款（customer_balance）＝這個金額－訂金。尾款以保存的應收為準，這裡跟著它加回訂金，兩個數字才對得起來；
    分期單訂金多於自付部分時尾款停在 0，分期外應收改回自付部分，不把多收的訂金算成應收（使用者 2026-10-20）。
    """
    zero = Decimal("0")
    deposit = order.deposit_amount or zero
    balance = customer_balance(order)
    total = balance + deposit
    if balance <= zero and order.payment_type == "installment" and order.cash_receivable_v2:
        dealer_due = dealer_account_due(order)
        part = installment_customer_part(order) if dealer_due is None else dealer_due
        total = min(total, max(part, zero))
    return total
