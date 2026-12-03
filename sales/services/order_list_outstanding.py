"""全部訂單套用「待收款」（risk=outstanding）時，狀態格下面列每張還差多少（T-399 C-02，使用者 2026-12-03）。

只計算目前這一頁的訂單，數字和篩選同一套（payment_summary → money_summary）：
- 客人（車行單是車行）應收還沒收清：「客人未付 $1,500」／「車行未付 $1,500」。
- 分期撥款或平台撥款還沒入帳：「撥款未入 $69,920」；平台撥款是預估，寫「撥款未入（約）」（payout_due）。
- 兩者都沒有、只是收款還沒核對（is_outstanding 的其餘條件）：「收款待確認」。
不改篩選本身（filter_payment_risk），不排序、不寫資料。

T-399 收尾（使用者 2026-12-03）：已交車、狀態格已有「款項未結清 $X」紅標（mark_unsettled，要先跑）的單，
order.outstanding_badged＝客人／車行未付那行（一定在第一行）已由紅標顯示，電腦表格不再重複列；
手機卡片沒有紅標，照舊列。撥款未入照常。"""
from django.db.models import prefetch_related_objects

from .payment_summary import payment_summary
from .sales_metrics import money_summary, payout_due


def outstanding_lines(order, summary):
    """summary 用 money_summary；回傳 [{label, amount}]，amount 為 None 時只顯示文字。"""
    lines = []
    if summary["customer_due"] > 0:
        dealer = order.source_type == order.SourceType.DEALER
        lines.append({"label": "車行未付" if dealer else "客人未付", "amount": summary["customer_due"]})
    platform = summary.get("platform_due") is not None
    if summary["lender_due"] > 0 or platform:
        lines.append({"label": "撥款未入（約）" if platform else "撥款未入", "amount": payout_due(summary)})
    if not lines:
        lines.append({"label": "收款待確認", "amount": None})
    return lines


def mark_outstanding(orders):
    rows = list(orders)
    prefetch_related_objects(rows, "legacy_snapshot", "payment_records", "accessories")
    for order in rows:
        summary = money_summary(order, payment_summary(order))
        order.outstanding_lines = outstanding_lines(order, summary)
        order.outstanding_badged = bool(getattr(order, "unsettled_due", None)) and summary["customer_due"] > 0
    return orders
