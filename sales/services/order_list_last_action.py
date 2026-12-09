"""全部訂單列表狀態格的「經手人 · 時間」（T-501，使用者 2026-12-09 選 A）：最後一個動作的人和時間。

- 候選：接單（accepted_name／accepted_at，同改前），以及處理經過（OrderEvent）、訂單變更紀錄（OrderChange）裡最新一筆人員動作；取最晚的。
- 不算：建立訂單事件（與接單同時，接單已代表）、只檢視或列印的事件、自動儲存沒有任何變動（「0 個」／空變更）、
  匯入程式與系統整理（同 order_origin 的系統操作者判斷）。
- 只算目前這一頁：一次查詢用子查詢取出每張單最新一筆，另一次把帳號名稱換成全名（舊事件有的記帳號、有的記全名）；不逐筆查。
- 只是呈現，不寫入、不加欄位。"""
from django.contrib.auth import get_user_model
from django.db.models import OuterRef, Subquery

from sales.models import OrderChange, OrderEvent, SalesOrder

from .order_origin import SCRIPT_ACTOR_MARKER, SYSTEM_ACTOR_PREFIX, SYSTEM_ACTORS

NOT_AN_ACTION = frozenset({
    "created",  # 與接單同時寫入，接單本身就是這個動作
    "secret_viewed", "payout_account_viewed", "identity_document_printed", "identity_copy_printed",
})
NO_CHANGE_MARKER = "（0 個"


def _human(records):
    return (records.exclude(actor_name="").exclude(actor_name__in=SYSTEM_ACTORS)
            .exclude(actor_name__startswith=SYSTEM_ACTOR_PREFIX).exclude(actor_name__contains=SCRIPT_ACTOR_MARKER))


def action_events():
    return _human(OrderEvent.objects.exclude(event_type__in=NOT_AN_ACTION).exclude(description__contains=NO_CHANGE_MARKER))


def action_changes():
    return _human(OrderChange.objects.exclude(changes={}))


def mark_last_action(orders):
    orders = list(orders)
    if not orders:
        return orders
    event = action_events().filter(order=OuterRef("pk")).order_by("-created_at", "-pk")
    change = action_changes().filter(order=OuterRef("pk")).order_by("-created_at", "-pk")
    rows = {
        row["pk"]: row
        for row in SalesOrder.all_objects.filter(pk__in=[order.pk for order in orders]).annotate(
            event_at=Subquery(event.values("created_at")[:1]), event_by=Subquery(event.values("actor_name")[:1]),
            change_at=Subquery(change.values("created_at")[:1]), change_by=Subquery(change.values("actor_name")[:1]),
        ).values("pk", "event_at", "event_by", "change_at", "change_by")
    }
    for order in orders:
        row = rows.get(order.pk, {})
        candidates = [(order.accepted_at, order.accepted_name), (row.get("event_at"), row.get("event_by")),
                      (row.get("change_at"), row.get("change_by"))]
        at, name = max(((at, name) for at, name in candidates if at), default=(None, ""), key=lambda item: item[0])
        order.last_action_at, order.last_action_name = at, name or ""
    usernames = {order.last_action_name for order in orders if order.last_action_name}
    full_names = {
        user.get_username(): user.get_full_name()
        for user in get_user_model().objects.filter(username__in=usernames)
        if user.get_full_name()
    }
    for order in orders:
        order.last_action_name = full_names.get(order.last_action_name, order.last_action_name)
    return orders
