"""全部訂單：進行中訂單在目前這一站停留幾天（T-399 C-11，使用者 2026-12-03）。

顯示沿用營運總表的 stage_age／is_stuck（起算日與門檻 STAGE_LIMITS 都同一份）；只有待配車、待領牌、待交付三種狀態有。
「停留天數排序」要在資料庫做，用同樣的起算日寫成排序欄位（stage_start_expression），由測試確認排序和 stage_age 一致：
停留天數由少到多＝起算日由新到舊。"""
from django.db.models import Case, DateField, When
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from .operations_cockpit import STAGE_LIMITS, is_stuck, stage_age


def stage_start_expression():
    """stage_age 各站的起算日（當地日期）；其他狀態為 NULL（排序時放最後）。"""
    return Case(
        When(status="allocation_pending", then="established_on"),
        When(status="allocated", then=TruncDate("allocated_at")),
        When(status="delivery_pending", then=Coalesce(TruncDate("registration_completed_at"), "registration_date")),
        default=None, output_field=DateField(),
    )


def mark_stage_age(orders, today=None):
    today = today or timezone.localdate()
    for order in orders:
        if order.status in STAGE_LIMITS:
            order.stage_days = stage_age(order, today)
            order.stage_stuck = order.stage_days is not None and is_stuck(order, today)
    return orders
