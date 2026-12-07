from calendar import monthrange
from datetime import datetime, time, timedelta

from django.db.models import Count, Q, prefetch_related_objects
from django.utils import timezone

from sales.models import (
    OrderDraft,
    SalesOrder,
    registration_confirmed_q,
    VehicleInventory,
)
from sales.services.business_days import build_dealer_reminders
from sales.services.payment_summary import payment_summary
from sales.services.sales_metrics import (CANCELLED_STATUSES, filter_payment_risk, is_legacy_history, is_outstanding,
                                          money_summary, summarize_sales)


def _month_bounds(day):
    start = day.replace(day=1)
    end = day.replace(day=monthrange(day.year, day.month)[1])
    return start, end


def _previous_month(day):
    return (day.replace(day=1) - timedelta(days=1)).replace(day=1)


def _aware_start(day):
    return timezone.make_aware(datetime.combine(day, time.min))


def _aware_end(day):
    return timezone.make_aware(datetime.combine(day + timedelta(days=1), time.min))


def _last_year(day):
    """去年同一天；2/29 對到 2/28。"""
    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return day.replace(year=day.year - 1, day=28)


# 在庫＝還在店裡的車：可售、已預留、車況異常（T-167；已售出、調出、已交車、停用都不算）。
ON_HAND_STATUSES = (
    VehicleInventory.Status.AVAILABLE,
    VehicleInventory.Status.RESERVED,
    VehicleInventory.Status.CONDITION_ISSUE,
)


def _percent_change(current, previous):
    if previous == 0:
        return None
    return round(((current - previous) / abs(previous)) * 100, 1)


def _sales_snapshot(start, end, source=None, used=None):
    """業績快照：代交車、中獎車不計業績（T-320），不在這裡；傳入的 source 由呼叫端先排除。

    中古車（T-443）：不算台數（source 不含），金額另外加總——成交額、淨利主數字＝新車＋中古車，
    台數、可計入筆數、平均每台、平均車價只算新車（分子、分母同一批單）。"""
    def registered(types):
        # 只算按過「確認完成」的領牌日；確認前填的是預計日（T-172 A′）。
        return list(
            SalesOrder.objects.filter(
                registration_confirmed_q(),
                registration_date__gte=start,
                registration_date__lte=end,
            )
            .exclude(status__in=CANCELLED_STATUSES)
            .filter(types)
            .select_related("operations", "legacy_snapshot")
            .prefetch_related("payment_records")
        )

    orders = registered(~Q(transaction_type__in=SalesOrder.NON_UNIT_TRANSACTION_TYPES)) if source is None else [
        order for order in source if start <= order.registration_date <= end]
    used_orders = registered(Q(transaction_type=SalesOrder.TransactionType.USED)) if used is None else [
        order for order in used if start <= order.registration_date <= end]
    summary = summarize_sales(orders)
    used_summary = summarize_sales(used_orders)
    return {
        **summary,
        "orders": orders,
        "sales_total": summary['vehicle_sales'] + used_summary['vehicle_sales'],
        "profit_total": summary['net_profit'] + used_summary['net_profit'],
        "actual_received": summary['actual_received'] + used_summary['actual_received'],
        "used_orders": used_orders,
        "used_count": used_summary['count'],
        "used_sales_total": used_summary['vehicle_sales'],
        "used_profit_total": used_summary['net_profit'],
        "used_profit_ready": used_summary['profit_ready'],
    }


def build_dashboard_metrics(today=None):
    today = today or timezone.localdate()
    month_start, month_end = _month_bounds(today)
    previous_start, previous_end = _month_bounds(_previous_month(today))
    comparison_end = previous_end if today == month_end else previous_start.replace(day=min(today.day, previous_end.day))
    starts = [month_start]
    for _ in range(11):
        starts.insert(0, _previous_month(starts[0]))
    # 往前多取 12 個月當去年同期對照（T-167）；既有 12 個月走勢的口徑不變。
    last_year_today = _last_year(today)
    last_year_starts = [start.replace(year=start.year - 1) for start in starts]
    # T-170 效能：未取消的單只載入一次，同時供「未結清／溢收」判斷與 24 個月成交彙總使用；
    # 收款紀錄要用 prefetch（OrderOperationsProfile.total_received 讀預載快取，否則逐張查）；配件、其他費用
    # payment_summary 用不到，不預載。營運資料與車型只補抓 24 個月內那幾張（不對全部單 join）。
    # 結果和原本逐項查詢相同（test_operations_cockpit 有對照）。
    open_orders = list(SalesOrder.objects.exclude(status__in=CANCELLED_STATUSES).select_related('legacy_snapshot')
                       .prefetch_related('payment_records'))
    registered = [order for order in open_orders
                  if order.confirmed_registration_date and last_year_starts[0] <= order.registration_date <= today]
    prefetch_related_objects(registered, 'operations', 'vehicle_model')
    # 代交車、中獎車不計業績（T-320）：成交彙總、走勢只算其他交易類型；這兩類另外交給營運總表寫在副標。
    # 中古車不計台數（T-443）：不在 source，另成 used，成交額與淨利再加回來（_sales_snapshot）。
    source = [order for order in registered if order.counts_as_unit]
    non_performance = [order for order in registered if order.is_non_performance]
    used = [order for order in registered if order.is_used_transaction]
    summaries = {order.pk: payment_summary(order) for order in open_orders}
    current = _sales_snapshot(month_start, today, source, used)
    previous = _sales_snapshot(previous_start, comparison_end, source, used)
    trend_last_year = []
    for start in last_year_starts:
        end = min(_month_bounds(start)[1], last_year_today)
        trend_last_year.append({'label': start.strftime('%Y/%m'), 'start': start.isoformat(), 'end': end.isoformat(),
                                **_sales_snapshot(start, end, source, used)})
    trend = []
    for start in starts:
        end = min(_month_bounds(start)[1], today)
        trend.append({'label': start.strftime('%Y/%m'), 'start': start.isoformat(), 'end': end.isoformat(),
                      **_sales_snapshot(start, end, source, used)})
    charts = []
    for key, label, unit in [('count', '領牌成交台數', '台'), ('sales_total', '車款成交額', '元'), ('profit_total', '可計入訂單淨利', '元')]:
        values = [float(row[key]) if key != 'profit_total' or row['profit_ready'] or row['used_profit_ready'] else None
                  for row in trend]
        low, high = min([0] + [v for v in values if v is not None]), max([0] + [v for v in values if v is not None])
        scale = high - low or 1
        zero_y = 130 - (0 - low) / scale * 110
        points, segments, segment = [], [], []
        for index, (row, value) in enumerate(zip(trend, values)):
            if value is None:
                if segment:
                    segments.append(' '.join(segment))
                    segment = []
                continue
            x, y = 20 + index * 40, 130 - (value - low) / scale * 110
            segment.append(f'{x},{y:.2f}')
            points.append({'x': x, 'y': f'{y:.2f}', 'label': row['label'], 'value': row[key]})
        if segment:
            segments.append(' '.join(segment))
        charts.append({'label': label, 'unit': unit, 'segments': segments, 'points': points,
                       'low': low, 'high': high, 'zero_y': f'{zero_y:.2f}'})
    all_orders = SalesOrder.objects.all()
    # 未結清與溢收：條件和 filter_payment_risk 同一套，只是用上面已算好的 payment_summary，不再各自重載全部訂單。
    # Excel 匯入單＝歷史資料，一律視為已收款、已對帳，不算進待收與溢收（T-275 第 8 項，is_legacy_history）。
    money_orders = [order for order in open_orders if not is_legacy_history(order)]
    # 平台撥款未入帳也算待收（T-278 B1-A，money_summary）；預估金額要讀收支，只補抓平台單的營運資料。
    prefetch_related_objects([order for order in money_orders if order.source_type == SalesOrder.SourceType.PLATFORM],
                             'operations')
    money = {order.pk: money_summary(order, summaries[order.pk]) for order in money_orders}
    outstanding = [order for order in money_orders if is_outstanding(money[order.pk])]
    outstanding_ids = [order.pk for order in outstanding]
    overpaid_ids = [order.pk for order in money_orders if order.cash_receivable_v2
                    and ((summary := summaries[order.pk])['customer_overpaid'] > 0 or summary['lender_overpaid'] > 0)]
    open_queryset = all_orders.exclude(status__in=CANCELLED_STATUSES)
    risk_orders = {
        'outstanding': open_queryset.filter(pk__in=outstanding_ids),
        'unconfirmed': filter_payment_risk(all_orders, 'unconfirmed'),
        'refund': filter_payment_risk(all_orders, 'refund'),
        'overpaid': open_queryset.filter(pk__in=overpaid_ids),
        'stale_allocation': filter_payment_risk(all_orders, 'stale_allocation'),
    }
    precounted = {'outstanding': len(outstanding_ids), 'overpaid': len(overpaid_ids)}
    risk = {key: precounted[key] if key in precounted else rows.count() for key, rows in risk_orders.items()}

    active = SalesOrder.objects.exclude(
        status__in=[SalesOrder.Status.COMPLETED, SalesOrder.Status.CANCELLED, SalesOrder.Status.EXCEPTION_CLOSED]
    )
    urgent_statuses = [
        SalesOrder.Status.CANCEL_REFUND_PENDING,
        SalesOrder.Status.DELIVERED_DOCS_PENDING,
    ]
    dealer_reminders = build_dealer_reminders(today)
    due_dealer_reminders = [item for item in dealer_reminders if item["is_due"]]
    in_progress = active.exclude(
        status__in=[SalesOrder.Status.ALLOCATION_PENDING, *urgent_statuses]
    )
    inventory_counts = dict(
        VehicleInventory.objects.values_list("status")
        .annotate(total=Count("id"))
        .values_list("status", "total")
    )
    from .order_filters import fee_variance_orders
    registration_fee_variances = fee_variance_orders(SalesOrder.objects.all()).order_by("registration_date", "id")
    return {
        'trend': trend,
        'trend_last_year': trend_last_year,
        'charts': charts,
        'risk': risk,
        'risk_orders': risk_orders,
        # 未結清的單與其 payment_summary（已載入的物件，營運總表「錢」直接用，不再重查）。
        'outstanding_summaries': [(order, summaries[order.pk]) for order in outstanding],
        # 平台撥款預估（T-278 B1-A，只有待撥款的平台單）；「錢」用 money_summary 的同一個值。
        'platform_due': {order.pk: money[order.pk]['platform_due'] for order in outstanding
                         if money[order.pk]['platform_due'] is not None},
        'new_orders': (all_orders.filter(established_on__range=(month_start, today)).exclude(status__in=CANCELLED_STATUSES)
                       .exclude(transaction_type__in=SalesOrder.NON_UNIT_TRANSACTION_TYPES).count()),
        # 24 個月內已領牌的代交車、中獎車（已預載收支與車型）；不在 trend／performance 裡。
        'non_performance_orders': non_performance,
        # 24 個月內已領牌的中古車（T-443）：不在台數裡，成交額與淨利已加進 trend／performance。
        'used_orders': used,
        "period": {
            "label": f"{month_start.year}年{month_start.month}月",
            "start": month_start,
            "end": today,
            "previous_start": previous_start,
            "previous_end": comparison_end,
        },
        "performance": {
            **current,
            "count_change": _percent_change(current["count"], previous["count"]),
            "sales_change": _percent_change(
                current["sales_total"], previous["sales_total"]
            ),
            "profit_change": _percent_change(
                current["profit_total"], previous["profit_total"]
            ),
        },
        "workload": {
            "drafts": OrderDraft.objects.count(),
            "urgent": active.filter(status__in=urgent_statuses).count(),
            "allocation": active.filter(
                status=SalesOrder.Status.ALLOCATION_PENDING
            ).count(),
            "in_progress": in_progress.count(),
            "registration": active.filter(
                status__in=[
                    SalesOrder.Status.ALLOCATED,
                ]
            ).count(),
            "delivery": active.filter(
                status=SalesOrder.Status.DELIVERY_PENDING
            ).count(),
        },
        "inventory": {
            "total": sum(inventory_counts.get(status, 0) for status in ON_HAND_STATUSES),
            "available": inventory_counts.get(VehicleInventory.Status.AVAILABLE, 0),
            "reserved": inventory_counts.get(VehicleInventory.Status.RESERVED, 0),
            "issues": inventory_counts.get(
                VehicleInventory.Status.CONDITION_ISSUE, 0
            ),
        },
        "urgent_statuses": urgent_statuses,
        "dealer_reminders": due_dealer_reminders,
        "registration_fee_variances": registration_fee_variances,
    }
