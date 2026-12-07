"""本店人員每月業績與傭金（T-402 C-03，使用者 2026-12-03 方案 A：唯讀月報，不新增資料表或欄位）。

口徑（BUSINESS_RULES「本店人員每月業績與傭金」）：
- 承辦人＝訂單的來源人員（`source`），依實際領牌日歸月（`registration_confirmed_q`）。
- 只算本店單；不含代交車、中獎車、中古車（`performance_orders`，中古車 T-443）、取消、取消待退款、例外結案（`CANCELLED_STATUSES`）。
- 傭金合計直接加總各單收支的「傭金支出」（`operations.dealer_commission_expense`），不重算；人工改過的照改過的算。
- 沒有指定人員（來源空白）的本店單另外寫一行。
「看 N 張訂單」連到全部訂單同一批單（src＋本店＋業績＋排除取消＋領牌日起訖），張數相同。
"""
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.db.models import Count, Sum
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from sales.models import SalesOrder, registration_confirmed_q
from sales.services.order_filters import performance_orders
from sales.services.sales_metrics import CANCELLED_STATUSES

MONTH_CHOICES = 24  # 月份選單往前列幾個月（含本月）


def _month_start(value):
    return value.replace(day=1)


def _next_month(value):
    return date(value.year + (value.month == 12), value.month % 12 + 1, 1)


def parse_month(raw, today=None):
    today = today or timezone.localdate()
    try:
        year, month = (int(part) for part in str(raw or "").split("-"))
        return date(year, month, 1)
    except (TypeError, ValueError):
        return _month_start(today)


def month_choices(today=None):
    current = _month_start(today or timezone.localdate())
    months = []
    for _ in range(MONTH_CHOICES):
        months.append(current)
        current = _month_start(current - timedelta(days=1))
    return [(month.strftime("%Y-%m"), f"{month.year} 年 {month.month} 月") for month in months]


def store_orders(month):
    end = _next_month(month)
    rows = SalesOrder.objects.filter(registration_confirmed_q(), source_type=SalesOrder.SourceType.STORE,
                                     registration_date__gte=month, registration_date__lt=end)
    return performance_orders(rows).exclude(status__in=CANCELLED_STATUSES)


def monthly(month, link_orders=True):
    """回傳每位人員一列（台數多到少、同台數依名稱）、合計與沒有指定人員的張數。"""
    zero = Decimal("0")
    params = {"source_type": SalesOrder.SourceType.STORE, "txn": "performance", "business_only": "1",
              "date_from": month.isoformat(), "date_to": (_next_month(month) - timedelta(days=1)).isoformat()}
    grouped = (store_orders(month).values("source_id", "source__name")
               .annotate(count=Count("pk"), commission=Coalesce(Sum("operations__dealer_commission_expense"), zero)))
    rows, unassigned = [], 0
    for row in grouped:
        if row["source_id"] is None:
            unassigned += row["count"]
            continue
        url = f"{reverse('order_list')}?{urlencode({'src': row['source_id'], **params})}" if link_orders else ""
        rows.append({"name": row["source__name"], "count": row["count"], "commission": row["commission"], "url": url})
    rows.sort(key=lambda row: (-row["count"], row["name"]))
    return {"month": month, "value": month.strftime("%Y-%m"), "label": f"{month.year} 年 {month.month} 月",
            "rows": rows, "unassigned": unassigned,
            "total": {"count": sum(row["count"] for row in rows),
                      "commission": sum((row["commission"] for row in rows), zero)}}
