"""全部訂單列表的「應收 −$X／多收應退」（T-497，使用者 2026-12-09 選 A）。

判定同 T-492 交車頁尾款區（`payment_summary.balance_breakdown` 的 overpaid）：`customer_overpaid`，T-509（使用者 2026-12-09）起含分期單；
只有系統建立的新口徑單（cash_receivable_v2）會算溢收，取消類的單不算，所以先排除這些單、不替它們預取。
只計算目前這一頁的訂單：一次預取收款、配件、匯入快照，每頁固定多幾個查詢，不逐筆查；已交車的單 mark_unsettled 已預取過。
只是呈現，不改篩選（risk=overpaid）、匯出與報表。"""
from django.db.models import prefetch_related_objects

from .payment_summary import CLOSED_SALE_STATUSES, payment_summary


def mark_overpaid(orders):
    rows = [order for order in orders if order.cash_receivable_v2 and order.status not in CLOSED_SALE_STATUSES]
    # 分期單訂金超過客人應付時要算分期外應收（營運資料的領牌收入、其他費用），一併預取（T-509）。
    prefetch_related_objects(rows, "legacy_snapshot", "payment_records", "accessories", "other_fees", "operations")
    for order in rows:
        amount = payment_summary(order)["customer_overpaid"]
        order.overpaid_amount = amount if amount > 0 else None
    return orders
