"""訂單工作台步驟：依作業順序整理狀態與摘要，目前步驟由既有下一步建議決定。

每個步驟在訂單頁是一個分頁（tab）；網址以 `?tab=<步驟>#step-<步驟>` 指定開啟的分頁。
"""
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from sales.services.money import fmt

ZERO = Decimal("0")

STEP_ORDER = ("order", "deposit", "documents", "allocation", "registration", "finance", "delivery")
EXTRA_STEPS = ("attachments", "subsidy", "closing", "history")

# 下一步建議（order_next_actions）對應到工作台步驟。
ACTION_STEP = {
    "receive-order": "order", "complete-order": "order",
    "allocation": "allocation", "inventory-entry": "allocation", "vehicle-condition": "allocation",
    "stale-allocation": "allocation",
    "registration": "registration", "settlement-cost": "registration",
    "delivery": "delivery", "documents": "documents",
    "reconciliation": "finance", "settlement-gap": "finance",
    "subsidy": "subsidy", "refund": "closing", "close": "closing",
}
# 舊網址 ?tab= 與各功能導回的參數。
TAB_STEP = {
    "order": "order", "deposit": "deposit", "documents": "documents", "allocation": "allocation",
    "registration": "registration", "finance": "finance", "delivery": "delivery", "subsidy": "subsidy",
    "closing": "closing", "history": "history", "attachments": "attachments",
}

STATE_LABELS = {
    "done": "已完成", "current": "目前步驟", "todo": "待處理", "optional": "隨時可填", "locked": "尚未開放",
    "reference": "查閱", "na": "不適用",
}


def _subsidy_step(order):
    """補助步驟的狀態與摘要（T-261，使用者 2026-11-20）：有補助項目時，全部「已申請」才算完成，並列出 X／Y 項已申請。

    只看申請狀態：附件一律選填（T-95）、撥款屬事後對帳，都不列入判斷。汰舊單仍需補助基本資料齊全；
    沒有任何補助項目的訂單維持原本的顯示。
    """
    from sales.models import SubsidyItem

    items = list(order.subsidy_items.all()) if order.pk else []
    # Excel 匯入單＝已人工處理完的歷史資料，不追蹤補助缺件（T-276）；之後另建的補助項目仍看申請狀態。
    legacy = bool(order.pk) and hasattr(order, "legacy_snapshot")
    if not items:
        if not order.is_trade_in_subsidy:
            return "optional", "未申請（需要時可開啟）"
        if legacy:
            return "done", "匯入前已處理"
        return ("done", "資料已齊") if order.is_subsidy_ready else ("todo", "補助資料待補")
    applied = sum(item.status == SubsidyItem.Status.SUBMITTED for item in items)
    data_ready = not order.is_trade_in_subsidy or legacy or order.is_subsidy_ready
    if applied == len(items) and data_ready:
        return "done", f"{len(items)} 項都已申請"
    progress = f"{applied}／{len(items)} 項已申請"
    return "todo", progress if data_ready else f"補助資料待補・{progress}"


def order_step_url(order_pk, step, anchor=""):
    """訂單頁指定分頁的網址；anchor 為分頁內的區塊 id，未指定時以 #step-<步驟> 標示分頁。"""
    if step not in TAB_STEP:
        raise ValueError(f"未知的訂單分頁：{step}")
    return f"{reverse('order_detail', args=[order_pk])}?tab={step}#{anchor or f'step-{step}'}"


def _document_summary(order, document):
    from sales.services.document_signing import document_state
    return {"electronic": "已電子簽署", "paper": "已上傳", "missing": "未簽署"}[
        document_state(order, document)
    ]


def _print_only_summary(order):
    """車行、網路平台的訂單不請客人簽名，只列印同意書（T-174）。"""
    from sales.services.tax_consent_pdf import needs_tax_consent
    return "不需客人簽名・可列印個資同意書" + ("、退稅同意書" if needs_tax_consent(order) else "")


def _money(value):
    return fmt(value, missing="falsy", default=ZERO)


def _deposit(order):
    record = next((p for p in order.payment_records.all() if p.system_key == "deposit"), None)
    expected = order.deposit_amount or ZERO
    received = record.received_amount if record and record.confirmed else ZERO
    return record, expected, received


def build_order_steps(order, *, next_actions=None, requested=None, summary=None):
    from .deposit_step import deposit_summary
    from .payment_summary import payment_summary

    summary = summary or payment_summary(order)
    record, expected, received = _deposit(order)
    accessories = list(order.accessories.all())
    # 中古車沒有庫存車時，「確認車輛資料」等同配車完成（T-443）；其他訂單照舊看有沒有配車。
    assigned, used = order.has_vehicle_assignment, order.skips_inventory_allocation
    steps = {
        "order": dict(
            number=1, title="訂車與配件", state="done",
            summary=f"{order.get_payment_type_display()}・車價 {_money(order.vehicle_price)}"
                    + (f"・配件 {len(accessories)} 項" if accessories else "・無配件"),
        ),
        "deposit": dict(
            number=2, title="訂金與費用",
            state="done" if expected <= 0 or (received >= expected) else "todo",
            # 訂金只有一個數字：已收妥／待收妥（使用者 2026-10-20 T-29）。
            summary=deposit_summary(order, record),
        ),
        "documents": dict(
            number=3, title="列印與簽署文件",
            # 簽署改為選用（使用者 2026-10-22 T-95）：沒簽不列為待辦，摘要照常顯示簽署狀態。
            state="done" if order.needs_customer_signatures and order.has_signed_contract
                  and order.has_privacy_consent else "optional",
            summary=("訂購單" + _document_summary(order, "contract")
                     + "・個資同意書" + _document_summary(order, "privacy")
                     + ("・退稅同意書" + _document_summary(order, "tax_consent") if order.needs_tax_consent else ""))
                    if order.needs_customer_signatures else _print_only_summary(order),
        ),
        "allocation": dict(
            # 沒有庫存車的中古車這一步是「確認車輛資料」，步驟名叫「車輛資料」（T-482 Q5）。
            number=4, title="車輛資料" if used else "配車",
            state="done" if assigned or order.is_delivered else "todo",
            summary=(str(order.allocated_vehicle.identifier) if order.allocated_vehicle_id
                     # 中古車不占新車庫存（T-443）：按「確認車輛資料」就完成這一步。
                     else f"中古車・{order.used_vehicle_identifier or '不占庫存'}" if used and assigned
                     else "已交付" if order.is_delivered
                     else "中古車不占庫存，確認車輛資料" if used else "有車配車，沒車先進車"),
        ),
        "registration": dict(
            number=5, title=order.registration_step_name,
            state="done" if order.is_registration_complete else ("todo" if assigned else "locked"),
            summary=(f"{order.final_plate_number}・{order.registration_date:%Y/%m/%d}"
                     if order.is_registration_complete and order.registration_date else
                     ("確認車輛資料後開放" if used else "配車後開放") if not assigned else
                     f"填寫{order.registration_step_name}資料與文件"),
        ),
        "finance": dict(
            number=6, title="收入與支出", state="optional",
            # T-399 B-10（使用者 2026-12-03 選 B）：車行單的客戶就是車行，主詞改「車行應付」；收款狀態的「車行未付」不動。
            summary=f"{'車行應付' if order.source_type == 'dealer' else '客戶應收'} {_money(summary['customer_expected'])}"
                    f"・已收 {_money(summary['customer_received'])}"
                    + (f"・尚欠 {_money(summary['customer_due'])}" if summary["customer_due"] else "")
                    # 多收寫「應退 −X」（T-509，使用者 2026-12-09：該寫收就寫收、該寫退就寫退）。
                    + (f"・應退 −{_money(summary['customer_overpaid'])}" if summary["customer_overpaid"] > 0 else ""),
        ),
        "delivery": dict(
            number=7, title="交車與收尾款",
            state="done" if order.is_delivered else ("todo" if assigned else "locked"),
            summary=(f"{order.delivered_at:%Y/%m/%d} 已交付" if order.is_delivered and order.delivered_at else
                     "已交付" if order.is_delivered else "收尾款並完成交車"),
        ),
        "subsidy": dict(number=None, title="補助"),  # 狀態與摘要見 _subsidy_step（T-261）
        "closing": dict(
            # T-401 A-09（使用者 2026-12-04 選 A）：交車後這一區只剩「確認結案」，名稱改「結案」、圖示改 ✓；
            # 未交車、已取消、例外結案維持「取消與結案」、×。網址 ?tab=closing 不變。
            number=None, title="結案" if order.is_delivered and not order.is_cancelled_sale else "取消與結案",
            state="done" if order.is_closed else ("todo" if order.is_delivered else "optional"),
            summary=(order.display_status if order.is_cancelled_sale else
                     f"{timezone.localtime(order.closed_at):%Y/%m/%d} 已結案" if order.is_closed else
                     "補助與文件跑完後確認結案" if order.is_delivered else "客戶不再購車時由此處理"),
        ),
        "attachments": dict(
            number=None, title="附件", state="reference", summary="這張訂單的所有檔案，集中預覽與下載",
        ),
        "history": dict(
            number=None, title="處理紀錄", state="reference", summary="處理經過與訂單變更紀錄",
        ),
    }
    steps["subsidy"]["state"], steps["subsidy"]["summary"] = _subsidy_step(order)
    # 車行、網路平台的訂單也有這一步，但只列印、不請客人簽名（使用者 2026-11-13 T-174）。
    step_order = STEP_ORDER
    for number, key in enumerate(step_order, 1):
        steps[key]["number"] = number
    current = None
    if next_actions and next_actions.primary:
        current = ACTION_STEP.get(next_actions.primary.key)
    if order.is_cancelled_sale:
        current = "closing"
        # 已取消／例外結案：沒做完的步驟不會再做，顯示「不適用」而不是待處理（T-397 A-30）。
        for key in step_order:
            if steps[key]["state"] in {"todo", "locked"}:
                steps[key]["state"] = "na"
    if current and steps[current]["state"] in {"todo", "optional"}:
        steps[current]["state"] = "current"
    for key, step in steps.items():
        step["key"] = key
        step["state_label"] = STATE_LABELS[step["state"]]
    if steps["documents"]["state"] == "optional":
        steps["documents"]["state_label"] = "選用"
    # 預設開啟目前步驟；沒有建議時開第一個待處理步驟，全部完成則回到訂單內容。
    # 已結案的單先開「結案」結果區（T-401 A-12，使用者 2026-12-04 選 A）；不加唯讀模式，要改照舊點側欄。
    extra_keys = [key for key in EXTRA_STEPS if key != "subsidy" or order.offers_subsidy]   # 中古車沒有補助（T-443）
    if requested == "subsidy" and not order.offers_subsidy:
        requested = None
    open_step = (
        TAB_STEP.get(requested or "") or current
        or ("closing" if order.is_closed else None)
        or next((key for key in step_order if steps[key]["state"] == "todo"), None)
        or "order"
    )
    return {
        "steps": steps,
        "step_list": [steps[key] for key in step_order],
        "extra_step_list": [steps[key] for key in extra_keys],
        "current_step": current,
        "open_step": open_step,
    }
