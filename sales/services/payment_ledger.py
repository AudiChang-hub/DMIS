"""收款帳本：已確認收款不可改寫，更正與退款一律以負向紀錄入帳。"""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from sales.services.audit_note import SUMMARY_PREFIX, note_or_summary, with_note

ZERO = Decimal("0")
KINDS = ("customer", "lender")
# 溢收退款列的項目名稱；退款列的項目名稱寫入後鎖定（PaymentRecord.ADJUSTMENT_LOCKED_FIELDS）。
OVERPAYMENT_REFUND_ITEM = "退還溢收"


def ledger_totals(order, records=None):
    """依款項分類彙總收款、沖銷、退款與淨實收；未確認金額另列，不計入淨額。"""
    from sales.models import PaymentRecord

    records = list(order.payment_records.all()) if records is None else list(records)
    totals = {kind: dict(received=ZERO, reversed=ZERO, refunded=ZERO, net=ZERO, unconfirmed=ZERO) for kind in KINDS}
    for record in records:
        bucket = totals[record.effective_receipt_kind]
        amount = record.received_amount or ZERO
        if not record.confirmed:
            if record.entry_type == PaymentRecord.EntryType.RECEIPT and amount > 0:
                bucket["unconfirmed"] += amount
            continue
        if record.entry_type == PaymentRecord.EntryType.REVERSAL:
            bucket["reversed"] -= amount
        elif record.entry_type == PaymentRecord.EntryType.REFUND:
            bucket["refunded"] -= amount
        else:
            bucket["received"] += amount
        bucket["net"] += amount
    return totals


def is_reversible(payment):
    from sales.models import PaymentRecord

    return bool(
        payment.pk and payment.confirmed and payment.entry_type == PaymentRecord.EntryType.RECEIPT
        and (payment.received_amount or ZERO) > 0 and not payment.reversal_entries.exists()
    )


def refundable_overpayment(order, kind="customer"):
    from .payment_summary import payment_summary

    return payment_summary(order)[f"{kind}_overpaid"]


def find_duplicate_receipt(payment, *, order=None, received_amount=None, received_on=None, kind=None):
    """同訂單、同分類、同金額、同日期且未被沖銷的已確認收款，視為可能重複登記。"""
    from sales.models import PaymentRecord

    order = order or payment.order
    amount = received_amount if received_amount is not None else payment.received_amount
    day = received_on if received_on is not None else payment.received_on
    kind = kind or payment.effective_receipt_kind
    if not amount or amount <= 0 or not day:
        return None
    candidates = PaymentRecord.objects.filter(
        order=order, entry_type=PaymentRecord.EntryType.RECEIPT, confirmed=True,
        received_amount=amount, received_on=day, reversal_entries__isnull=True,
    )
    if payment.pk:
        candidates = candidates.exclude(pk=payment.pk)
    return next((item for item in candidates if item.effective_receipt_kind == kind), None)


def _locked(order_id, payment_id=None):
    from sales.models import PaymentRecord, SalesOrder

    order = SalesOrder.objects.select_for_update().get(pk=order_id)
    payment = PaymentRecord.objects.select_for_update().get(pk=payment_id, order=order) if payment_id else None
    return order, payment


def _audit(order, *, actor_name, reason, changes, event_type, description):
    from sales.models import OrderChange, OrderEvent

    OrderChange.objects.create(order=order, reason=reason, changes=changes, actor_name=actor_name)
    OrderEvent.objects.create(order=order, event_type=event_type, description=description, actor_name=actor_name)


def _note(reason):
    """沖銷、退款的備註選填（使用者 2026-10-21 T-39）；空白時各流程寫系統摘要。"""
    return (reason or "").strip()[:250]


@transaction.atomic
def reverse_payment(*, order_id, payment_id, actor_name, reason):
    """整筆沖銷登記錯誤的已確認收款；正確金額另行新增收款。"""
    from sales.models import PaymentRecord, SalesOrder

    note = _note(reason)
    order, payment = _locked(order_id, payment_id)
    if order.status in {SalesOrder.Status.CANCELLED, SalesOrder.Status.EXCEPTION_CLOSED}:
        raise ValidationError("已取消或結案的訂單帳務已結算，不能再沖銷。")
    if not is_reversible(payment):
        raise ValidationError("只能沖銷已確認且尚未沖銷的收款。")
    reason = note_or_summary(note, f"沖銷 {payment.item_name} {payment.received_amount:,.0f} 元", 250)
    reversal = PaymentRecord.objects.create(
        order=order,
        entry_type=PaymentRecord.EntryType.REVERSAL,
        reverses=payment,
        item_name=f"沖銷：{payment.item_name}"[:160],
        receipt_kind=payment.effective_receipt_kind,
        received_amount=-payment.received_amount,
        received_on=timezone.localdate(),
        payment_method=payment.payment_method,
        confirmed=True,
        confirmed_by=actor_name,
        confirmed_at=timezone.now(),
        adjustment_reason=reason,
    )
    _audit(
        order, actor_name=actor_name, reason=reason, event_type="payment_reversed",
        changes={"沖銷收款": {"before": f"{payment.item_name} {payment.received_amount:,.0f} 元", "after": "已沖銷"}},
        description=with_note(f"沖銷 {payment.item_name} ${payment.received_amount:,.0f}", note and f"備註：{note}"),
    )
    return reversal


def create_refund_entry(order, *, kind, amount, actor_name, reason, method_label, refunded_on, reference, item_name,
                        handler=""):
    from sales.models import PaymentRecord, SalesOrder

    # 中古車退款不能刷卡（T-469）：取消結算、例外結案、溢收退款、交車後退車都經過這裡；呼叫端都在交易內，擋下就整筆回復。
    # 系統建立的中古車單才擋，Excel 匯入單不套用（同 T-464 收款）。
    if method_label == SalesOrder.USED_CARD_RECEIPT_METHOD and order.applies_used_vehicle_rules:
        raise ValidationError(SalesOrder.USED_CARD_REFUND_ERROR)
    return PaymentRecord.objects.create(
        order=order,
        entry_type=PaymentRecord.EntryType.REFUND,
        item_name=item_name,
        receipt_kind=kind,
        received_amount=-amount,
        received_on=refunded_on,
        payment_method=method_label,
        receiving_account=(reference or "")[:120],
        confirmed=True,
        # 經手人（實際退錢的人，T-495）；沒指定時同登記人。登記人另寫在處理紀錄。
        confirmed_by=(handler or actor_name)[:150],
        confirmed_at=timezone.now(),
        adjustment_reason=reason,
    )


@transaction.atomic
def refund_overpayment(*, order_id, kind, amount, actor_name, reason, method_label, refunded_on, reference="", handler=""):
    """退還溢收；金額不得超過目前已確認淨實收超出應收的部分。

    T-495（使用者 2026-12-09 選 A）：交車頁尾款區勾「已退客人」也走這裡。退款日期可補填過去、不可晚於今天；
    handler＝經手人（記在退款列），actor_name＝實際登記的人（記在處理紀錄）。"""
    note = _note(reason)
    if kind not in KINDS:
        raise ValidationError("款項分類不正確。")
    if refunded_on and refunded_on > timezone.localdate():
        raise ValidationError("退款日期不可晚於今天。")
    order, _payment = _locked(order_id)
    if order.is_cancelled_sale:
        raise ValidationError("取消中或已取消的訂單請由取消退款結算處理。")
    amount = Decimal(amount or 0)
    limit = refundable_overpayment(order, kind)
    if amount <= 0 or amount > limit:
        raise ValidationError(f"退款金額須大於 0 且不超過溢收 {limit:,.0f} 元。")
    handler = (handler or "").strip() or actor_name
    reason = note_or_summary(note, f"退還溢收 {amount:,.0f} 元（{method_label}）", 250)
    record = create_refund_entry(
        order, kind=kind, amount=amount, actor_name=actor_name, reason=reason, method_label=method_label,
        refunded_on=refunded_on, reference=reference, handler=handler,
        item_name=OVERPAYMENT_REFUND_ITEM if kind == "customer" else "退還分期公司溢撥",
    )
    _audit(
        order, actor_name=actor_name, reason=reason, event_type="overpayment_refunded",
        changes={"退還溢收": {"before": f"{limit:,.0f}", "after": f"{limit - amount:,.0f}"}},
        description=with_note(f"退還溢收 ${amount:,.0f}（{method_label}，{refunded_on:%Y/%m/%d}，經手 {handler}）"
                              if refunded_on else f"退還溢收 ${amount:,.0f}（{method_label}，經手 {handler}）",
                              note and f"備註：{note}"),
    )
    return record


def is_overpayment_refund(payment):
    """尾款區「已退客人」登記的退款列（T-495）：客戶的「退還溢收」退款。取消結算、例外結案、退車的退款不算。"""
    from sales.models import PaymentRecord

    return bool(payment.entry_type == PaymentRecord.EntryType.REFUND and payment.item_name == OVERPAYMENT_REFUND_ITEM
                and payment.effective_receipt_kind == "customer")


def refund_snapshot(payment):
    """撤回前留在處理紀錄的內容：金額、退款日期、方式、經手人、登記時間。"""
    parts = [f"{payment.item_name} ${-(payment.received_amount or ZERO):,.0f}",
             f"{payment.received_on:%Y/%m/%d}" if payment.received_on else "未填日期",
             payment.payment_method or "未填方式", f"經手 {payment.confirmed_by or '未填'}"]
    if payment.confirmed_at:
        parts.append(f"登記 {timezone.localtime(payment.confirmed_at):%Y/%m/%d %H:%M}")
    return "｜".join(parts)


@transaction.atomic
def withdraw_overpayment_refund(*, order_id, payment_id, actor_name):
    """撤回勾錯的「已退客人」（T-495，使用者 2026-12-09 同意）：刪除該筆退還溢收列，刪前把內容寫進處理紀錄。

    只限進行中訂單的客戶「退還溢收」列；取消結算等其他退款列、沖銷列照舊不可刪（PaymentRecord.delete）。"""
    from sales.models import PaymentRecord, payment_ledger_maintenance

    order, _payment = _locked(order_id)
    payment = PaymentRecord.objects.select_for_update(of=("self",)).filter(pk=payment_id, order=order).first()
    if payment is None or not is_overpayment_refund(payment):
        raise ValidationError("只能撤回尾款區登記的退還溢收。")
    if order.is_cancelled_sale:
        raise ValidationError("取消中或已取消的訂單帳務由取消結算處理，不能撤回退款。")
    snapshot = refund_snapshot(payment)
    with payment_ledger_maintenance():
        payment.delete()
    _audit(
        order, actor_name=actor_name, reason="撤回退還溢收", event_type="overpayment_refund_withdrawn",
        changes={f"撤回退還溢收：{payment.item_name}": {"before": snapshot, "after": "已撤回（刪除）"}},
        description=f"撤回退還溢收：{snapshot}",
    )
    return snapshot


@transaction.atomic
def complete_cancellation_refund(order, *, actor_name, forfeited_amount, completed_on, method,
                                 reference="", proof=None, forfeit_reason=""):
    """取消結算：應退＝客戶已確認淨實收－沒收金額，退款以負向紀錄入帳。"""
    from sales.models import SalesOrder

    locked, _payment = _locked(order.pk)
    if locked.status != SalesOrder.Status.CANCEL_REFUND_PENDING:
        raise ValidationError("此訂單目前不在取消待退款狀態。")
    ledger = ledger_totals(locked)
    if ledger["customer"]["unconfirmed"] or ledger["lender"]["unconfirmed"]:
        raise ValidationError("尚有已登記但未確認的實收金額，請先確認或清除後再結算退款。")
    if ledger["lender"]["net"] > 0:
        raise ValidationError("分期公司已撥款，不能以取消結算。")
    received = ledger["customer"]["net"]
    forfeited = Decimal(forfeited_amount or 0)
    if forfeited < 0 or forfeited > received:
        raise ValidationError(f"沒收金額須介於 0 至已收 {received:,.0f} 元之間。")
    forfeit_reason = (forfeit_reason or "").strip()
    if forfeited and not forfeit_reason:
        forfeit_reason = f"{SUMMARY_PREFIX}取消沒收 {forfeited:,.0f} 元"
    refund = received - forfeited
    method_label = dict(SalesOrder.PaymentMethod.choices).get(method, method or "")
    if refund > 0:
        create_refund_entry(
            locked, kind="customer", amount=refund, actor_name=actor_name,
            reason=f"訂單取消退款（已收 {received:,.0f}、沒收 {forfeited:,.0f}）",
            method_label=method_label, refunded_on=completed_on, reference=reference, item_name="取消退款",
        )
    now = timezone.now()
    locked.refund_amount = refund
    locked.forfeited_amount = forfeited
    locked.forfeit_reason = forfeit_reason[:250]
    locked.refund_completed_on = completed_on
    locked.refund_method = method if refund > 0 else ""
    locked.refund_reference = reference if refund > 0 else ""
    if proof is not None:
        locked.refund_proof = proof
    locked.cancellation_completed_at = now
    locked.cancellation_completed_by = actor_name
    locked.status = SalesOrder.Status.CANCELLED
    locked.save(update_fields=[
        "refund_amount", "forfeited_amount", "forfeit_reason", "refund_completed_on", "refund_method",
        "refund_reference", "refund_proof", "cancellation_completed_at", "cancellation_completed_by",
        "status", "updated_at",
    ])
    description = f"取消結算：已收 ${received:,.0f}、沒收 ${forfeited:,.0f}、退款 ${refund:,.0f}"
    if forfeited:
        description += f"（{locked.forfeit_reason}）"
    _audit(
        locked, actor_name=actor_name, reason="完成取消退款結算", event_type="refund_completed",
        changes={"取消結算": {"before": f"已收 {received:,.0f}", "after": f"沒收 {forfeited:,.0f}／退款 {refund:,.0f}"}},
        description=description + "；訂單完成取消",
    )
    from .cancelled_receivables import clear_cancelled_receivables
    clear_cancelled_receivables(locked, actor_name=actor_name)
    from .notifications import notify
    notify("cancellation_settled", locked, f"訂單 {locked.number} 取消結算完成", description + "。")
    for name in ("refund_amount", "forfeited_amount", "forfeit_reason", "refund_completed_on", "refund_method",
                 "refund_reference", "refund_proof", "cancellation_completed_at", "cancellation_completed_by", "status"):
        setattr(order, name, getattr(locked, name))
    return locked


def settlement_gap(order, summary=None):
    """已交付的系統訂單在金額修正後產生的補收／退差；歷史匯入訂單不自動推算。"""
    from .payment_summary import payment_summary

    if not order.is_delivered or not order.cash_receivable_v2 or order.is_cancelled_sale:
        return None
    summary = summary or payment_summary(order)
    due = summary["customer_due"] if order.source_type != "dealer" else ZERO
    overpaid = summary["customer_overpaid"]
    if not due and not overpaid:
        return None
    return {"due": due, "overpaid": overpaid}
