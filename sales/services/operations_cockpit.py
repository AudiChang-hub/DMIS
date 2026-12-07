"""營運總表駕駛艙（T-167，使用者 2026-11-13 選 A 案）：公司現在好不好、為什麼、哪裡要處理。

- 只彙總既有服務的結果，不新增金額或狀態規則；顯示門檻見 BUSINESS_RULES「營運總表顯示門檻」。
- 比較基準：上月同期與去年同期並列、份量相同（「上月」時寫成前一個月、去年同月，T-430）；走勢是近 12 個月今年 vs 去年。
- 先算出全部指標（純資料，可快取），再依檢視者權限遮蔽；權限見 `for_viewer`。
- 快取鍵含版號、日期、期間與資料指紋（各表筆數＋最後更新時間）：部署新版或資料一改就重算；
  不在指紋內的異動（例如只改車型、車行資料）最晚 CACHE_SECONDS 後反映。`refresh=True` 略過快取。
"""
from collections import Counter, OrderedDict
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.core.cache import cache
from django.db.models import Count, Max
from django.urls import reverse
from django.utils import timezone

from config.release_notes import CURRENT_VERSION
from sales.models import (
    DealerVolumeBonusRule,
    IncentiveCampaign,
    OrderDraft,
    OrderOperationsProfile,
    OrderVolumeBonus,
    PaymentRecord,
    SalesOrder,
    registration_confirmed_q,
    SalesSource,
    SubsidyItem,
    VehicleInventory,
    VehicleModel,
)
from sales.reporting.payout_models import DealerPayoutEntry
from sales.services.dashboard_metrics import (
    ON_HAND_STATUSES,
    _last_year,
    _month_bounds,
    _percent_change,
    _previous_month,
    _sales_snapshot,
    build_dashboard_metrics,
)
from sales.services.order_filters import new_orders_between, performance_orders
from sales.services.order_next_actions import STALE_ALLOCATION_DAYS
from sales.services.business_days import DEALER_BALANCE_DAYS
from sales.services.sales_metrics import (CANCELLED_STATUSES, DELIVERED_STATUSES, PAYMENT_CATEGORIES, money_bucket,
                                          payment_category, payout_due)

ZERO = Decimal("0")
CACHE_VERSION = 6       # T-430 多帶 today（即時區塊標籤）；原：T-402 多帶補助未申請（B-01）
CACHE_SECONDS = 600

# ── 顯示門檻（使用者 2026-11-13 選定；文字說明只寫在 BUSINESS_RULES「營運總表顯示門檻」）──
# 各關停留超過幾天算卡關；已配車待領牌沿用配車保留逾期的天數。
STAGE_LIMITS = OrderedDict((
    ("allocation_pending", 3),
    ("allocated", STALE_ALLOCATION_DAYS),
    ("delivery_pending", 7),
))
STOCK_AGE_ALERT_DAYS = 90       # 庫齡達 90 天標紅
STOCK_AGE_BUCKETS = ((0, 29, "未滿 30 天"), (30, 59, "30–59 天"), (60, 89, "60–89 天"), (90, None, "90 天以上"))
VELOCITY_DAYS = 90              # 可銷天數用近 90 天領牌台數算日均
SLOW_PARKED_DAYS = 90           # T-316：最早進車那台已放 90 天以上、進車後這個車型都沒賣出＝滯銷
SHORTAGE_MIN_SOLD = 3           # 近 90 天賣 3 台以上
SHORTAGE_COVER_DAYS = 14        # 且可銷天數不到 14 天＝缺貨風險
RECEIVABLE_AGE_BUCKETS = ((0, 7, "0–7 天"), (8, 30, "8–30 天"), (31, None, "30 天以上"))
CAMPAIGN_ENDING_DAYS = 30       # 原廠獎勵 30 天內結束要提醒

PERIODS = OrderedDict((("month", "本月"), ("last_month", "上月"), ("ytd", "今年至今")))
STAGE_LABELS = {
    "allocation_pending": "待配車", "allocated": "待領牌", "delivery_pending": "待交車",  # T-430 C-09：待交付→待交車
}
STAGE_FILTERS = {
    "allocation_pending": "allocation_pending", "allocated": "registration_pending",
    "delivery_pending": "delivery_pending",
}
SOURCE_MIX = (("store", "本店"), ("dealer", "車行"), ("platform", "網路平台"))
ENERGY_MIX = (("gas", "油車"), ("electric", "電動（含輕型、微型）"))
PAYMENT_MIX = (("cash", "現金／刷卡"), ("installment", "分期"))
# 「錢」依付款方式拆列（T-275 第 9 項）：每一格點進全部訂單 risk＋pay，張數和卡片相同。
MONEY_SPLIT_RISK = OrderedDict((("unsettled", "unsettled_delivered"), ("before_delivery", "before_delivery"),
                                ("awaiting_payout", "awaiting_payout")))
UNSETTLED_LABELS = {"cash": "現金", "card": "刷卡", "installment": "分期，客人自付部分", "platform": "平台，客人自付部分"}
RECONCILIATION_CHANNELS = (("installment", "分期撥款待入帳"), ("platform", "平台撥款待入帳"))
# 車行尾款到期的依據（T-280）；工作日從交車日的下一天算，跳過週末與營業日設定的假日。
# 一定先領牌才交車（T-298），交車後不會再有領牌未完成，只剩尾款。
DEALER_DUE_RULE = f"交車後第 {DEALER_BALANCE_DAYS} 個工作天起尾款未收清"
# 油電領牌（T-263）：未領牌＝訂單流程的待配車＋待領牌兩站。
ENERGY_REGISTRATION = (("gas", "油車"), ("electric", "電車"))
PENDING_REGISTRATION = ("allocation_pending", "allocated")
# 代交車、中獎車不計業績（T-320，使用者 2026-11-25 選 A：副標寫在卡片內）：業績類主數字只算其他交易類型，
# 這兩類寫在副標（0 時不顯示）；庫存、配車、交車、款項類照實際作業計入。口徑見 BUSINESS_RULES「代交車、中獎車」。
NON_PERFORMANCE_KINDS = (("proxy_delivery", "代交車"), ("prize", "中獎車"))
NON_PERFORMANCE_TYPES = tuple(key for key, _label in NON_PERFORMANCE_KINDS)
# 中古車不計台數（T-443）：台數類主數字不含、副標寫「另有中古車 N 台」；金額類含、副標拆「新車＋中古車」；
# 流程、未領牌照實際作業計入，副標寫「含中古車 N 張」。口徑見 BUSINESS_RULES「中古車」。
USED_KINDS = (("used", "中古車"),)
WORK_ASIDE_KINDS = NON_PERFORMANCE_KINDS + USED_KINDS


def _url(name, params=None, *args):
    url = reverse(name, args=args)
    return f"{url}?{urlencode(params)}" if params else url


def _fingerprint():
    """各來源表的筆數與最後更新時間；任一筆新增、刪除或儲存都會改變。"""
    parts = []
    for model in (SalesOrder, PaymentRecord, OrderOperationsProfile, VehicleInventory, OrderDraft,
                  IncentiveCampaign, OrderVolumeBonus, DealerPayoutEntry, SubsidyItem):
        manager = getattr(model, "all_objects", model.objects)
        row = manager.aggregate(total=Count("pk"), latest=Max("updated_at"))
        parts.append(f"{row['total']}:{row['latest'].timestamp() if row['latest'] else 0}")
    return "|".join(parts)


def load(period="month", today=None, refresh=False):
    period = period if period in PERIODS else "month"
    today = today or timezone.localdate()
    # 版號放進鍵：部署新版後不沿用舊版算的結果（T-170）。
    key = f"ops-cockpit:{CURRENT_VERSION}:v{CACHE_VERSION}:{today.isoformat()}:{period}:{_fingerprint()}"
    data = None if refresh else cache.get(key)
    if data is None:
        data = build(period, today)
        cache.set(key, data, CACHE_SECONDS)
    return data


# ── 計算 ─────────────────────────────────────────────────────────────────


def _windows(period, today):
    month_start, _month_end = _month_bounds(today)
    if period == "last_month":
        start, end = _month_bounds(_previous_month(today))
        previous = _month_bounds(_previous_month(start))
        last_year = (start.replace(year=start.year - 1), _month_bounds(start.replace(year=start.year - 1))[1])
        label = f"{start.year} 年 {start.month} 月"
    elif period == "ytd":
        start, end = today.replace(month=1, day=1), today
        previous = None
        last_year = (start.replace(year=start.year - 1), _last_year(today))
        label = f"{start.year} 年 1 月 1 日–{today.month} 月 {today.day} 日"
    else:
        start, end = month_start, today
        previous_start, previous_end = _month_bounds(_previous_month(today))
        comparison_end = previous_end if today == _month_bounds(today)[1] else previous_start.replace(
            day=min(today.day, previous_end.day))
        previous = (previous_start, comparison_end)
        last_year = (start.replace(year=start.year - 1), _last_year(today))
        label = f"{start.year} 年 {start.month} 月 1–{today.day} 日"
    return {"current": (start, end), "previous": previous, "last_year": last_year, "label": label}


def _compare(current, previous, last_year):
    return {
        "value": current, "previous": previous, "last_year": last_year,
        "vs_previous": _percent_change(current, previous) if previous is not None else None,
        "vs_last_year": _percent_change(current, last_year) if last_year is not None else None,
    }


def _new_orders(start, end):
    # 補登單算到領牌那個月（T-271）；和全部訂單 date_basis=new_order 共用 new_orders_between。
    # 代交車、中獎車不計業績（T-320），和全部訂單 txn=performance 同一條件。
    return performance_orders(new_orders_between(SalesOrder.objects.all(), start, end)).count()


def _kinds(counts, unit, params=None, kinds=NON_PERFORMANCE_KINDS):
    """代交車、中獎車（或 kinds 指定的類別）各幾張，只列有的；params 是全部訂單的篩選（再加 txn＝該類），張數和連結點進去相同。"""
    return [{"key": key, "label": label, "count": counts[key], "text": f"{label} {counts[key]:,} {unit}",
             "url": _url("order_list", {**params, "txn": key}) if params else ""}
            for key, label in kinds if counts[key]]


def _signed_money(value):
    return f"{'−' if value < 0 else '+' if value > 0 else ''}${abs(value):,.0f}"


def _how(rule, included, excluded, detail, links):
    """「怎麼算」的內容：怎麼算、含哪些、不含哪些、和明細怎麼對；links 連到全部訂單同一批單。"""
    return {"rows": [("怎麼算", rule), ("含", included), ("不含", excluded), ("明細", detail)],
            "links": [link for link in links if link["url"]]}


def _new_orders_by_kind(start, end):
    """本期新成立訂單：計入台數的張數，以及代交車、中獎車、中古車各幾張（同一次查詢，和 _new_orders 同口徑）。"""
    counts = Counter(new_orders_between(SalesOrder.objects.all(), start, end).values_list("transaction_type", flat=True))
    aside = Counter({kind: counts[kind] for kind, _label in WORK_ASIDE_KINDS})
    return sum(counts.values()) - sum(aside.values()), aside


def _pulse_asides(windows, current, new_orders, new_aside, non_performance):
    """四張業績卡的副標與「怎麼算」（T-320）。副標只在本期有代交車、中獎車時才有（None＝不顯示）。
    中古車（T-443）另寫 used_aside：台數「另有中古車 N 台」、金額「新車 $A＋中古車 $B」；本期沒有就不顯示。"""
    start, end = windows["current"]
    registered = {"date_from": start.isoformat(), "date_to": end.isoformat(), "business_only": "1"}
    established = {"date_basis": "new_order", **registered}
    aside_orders = _orders_between(non_performance, start, end)
    kinds = _kinds(Counter(order.transaction_type for order in aside_orders), "台", registered)
    aside_count = sum(kind["count"] for kind in kinds)
    main_link = {"label": f"看這 {current['count']:,} 台", "url": _url("order_list", {**registered, "txn": "performance"})}
    kind_links = [{"label": f"看{kind['text']}", "url": kind["url"]} for kind in kinds]
    excluded = "代交車、中獎車（不計業績）" + ("，另列在副標" if kinds else "；本期沒有")
    count_detail = f"計入 {current['count']:,} 台"
    if kinds:
        count_detail += "".join(f"＋{kind['text']}" for kind in kinds) + f"＝本期領牌 {current['count'] + aside_count:,} 張"
    ready = [order.operations for order in aside_orders
             if getattr(order, "operations", None) and order.operations.profit_is_ready]
    aside_profit = sum((profile.net_profit for profile in ready), ZERO)
    profit_detail = f"計入 {current['profit_ready']:,} 筆 {_signed_money(current['profit_total'])}"
    if kinds:
        profit_detail += f"；另計 {len(ready):,} 筆 {_signed_money(aside_profit)}"
    new_kinds = _kinds(new_aside, "張", established)
    new_used = _kinds(new_aside, "張", established, USED_KINDS)
    new_detail = f"計入 {new_orders:,} 張"
    if new_kinds:
        new_detail += ("".join(f"＋{kind['text']}" for kind in new_kinds)
                       + f"＝本期成立 {new_orders + sum(kind['count'] for kind in new_kinds):,} 張")
    used = _used_asides(current, registered)
    if new_used:
        new_detail += f"；另有{new_used[0]['text']}（不計台數）"
    return {
        "count": {
            "url": main_link["url"],
            "aside": {"lead": "另有 ", "items": kinds, "tail": "（不計業績）"} if kinds else None,
            "used_aside": used["count"],
            "how": _how("本期已確認領牌的訂單台數（依領牌日），排除取消／退款；比較與走勢同口徑",
                        "代交車、中獎車、中古車以外的訂單（本店、車行、網路平台）",
                        excluded + "；中古車不計台數" + ("，另列在副標" if used["count"] else ""), count_detail,
                        [main_link, *kind_links, *used["links"]]),
        },
        "sales": {
            "url": main_link["url"],
            "aside": {"lead": "不含代交車、中獎車（這兩種沒有車價）", "items": [], "tail": ""} if kinds else None,
            "used_aside": used["sales"],
            "how": _how("本期領牌訂單的車價合計；無車價的匯入單用 Excel 收款價",
                        f"計入台數的 {current['count']:,} 台" + ("，加上中古車（不算台數、車價照算）" if used["count"] else ""),
                        "代交車、中獎車：沒有車價，不算成交額",
                        f"{current['count']:,} 張，合計 ${current['sales_total'] - current['used_sales_total']:,.0f}"
                        + (f"；中古車 {current['used_count']:,} 張 ${current['used_sales_total']:,.0f}" if used["count"] else ""),
                        [main_link, *used["links"]]),
        },
        "profit": {
            "url": main_link["url"],
            # 資料可信度「淨利待補 N 筆」：同一批單裡成本或核對沒補齊的（T-363）。
            "pending_url": _url("order_list", {**registered, "txn": "performance", "profit": "pending"}),
            "aside": {"lead": "代交車／中獎車 牌險配件損益 ", "items": [{"text": _signed_money(aside_profit), "url": ""}],
                      "tail": "（另計）"} if kinds else None,
            "used_aside": used["profit"],
            "how": _how("計入業績的訂單淨利合計（各項收入－支出，含車價收入與車輛成本）；成本或核對沒補齊的單先不計入",
                        f"{current['profit_ready']:,}／{current['count']:,} 筆可計入"
                        + (f"；另含中古車 {current['used_profit_ready']:,}／{current['used_count']:,} 筆" if used["count"] else ""),
                        "代交車、中獎車：沒有車價收入與車輛成本，只有牌險、配件的損益" + ("，另列在副標" if kinds else "；本期沒有"),
                        profit_detail + (f"；中古車 {current['used_profit_ready']:,} 筆 "
                                         f"{_signed_money(current['used_profit_total'])}" if used["count"] else ""),
                        [main_link, *kind_links, *used["links"]]),
        },
        "new_orders": {
            "aside": {"lead": "另有 ", "items": new_kinds, "tail": "（不計業績）"} if new_kinds else None,
            "used_aside": {"lead": "另有 ", "items": new_used, "tail": "（不計台數）"} if new_used else None,
            "how": _how("本期成立的訂單張數（依成立日，補登單依領牌日），排除取消／退款",
                        "代交車、中獎車、中古車以外的訂單",
                        "代交車、中獎車（不計業績）" + ("，另列在副標" if new_kinds else "；本期沒有")
                        + "；中古車不計台數" + ("，另列在副標" if new_used else ""),
                        new_detail,
                        [{"label": f"看這 {new_orders:,} 張", "url": _url("order_list", {**established, "txn": "performance"})},
                         *[{"label": f"看{kind['text']}", "url": kind["url"]} for kind in new_kinds + new_used]]),
        },
    }


def _used_asides(current, registered):
    """中古車副標（T-443）：台數卡「另有中古車 N 台（不計台數）」；成交額、淨利卡「新車 $A＋中古車 $B」。本期沒有回 None。"""
    count = current["used_count"]
    if not count:
        return {"count": None, "sales": None, "profit": None, "links": []}
    url = _url("order_list", {**registered, "txn": "used"})
    text = f"中古車 {count:,} 台"
    new_sales = current["sales_total"] - current["used_sales_total"]
    new_profit = current["profit_total"] - current["used_profit_total"]
    return {
        "count": {"lead": "另有 ", "items": [{"text": text, "url": url}], "tail": "（不計台數）"},
        "sales": {"lead": f"新車 ${new_sales:,.0f}＋", "items": [
            {"text": f"中古車 ${current['used_sales_total']:,.0f}", "url": url}], "tail": ""},
        "profit": {"lead": f"新車 {_signed_money(new_profit)}＋", "items": [
            {"text": f"中古車 {_signed_money(current['used_profit_total'])}", "url": url}], "tail": ""},
        "links": [{"label": f"看{text}", "url": url}],
    }


def _pulse(windows, source, non_performance=(), used=None):
    current = _sales_snapshot(*windows["current"], source, used)
    previous = _sales_snapshot(*windows["previous"], source, used) if windows["previous"] else None
    last_year = _sales_snapshot(*windows["last_year"], source, used)

    def pick(snapshot, key):
        return snapshot[key] if snapshot else None

    profit = _compare(current["profit_total"], pick(previous, "profit_total"), last_year["profit_total"])
    profit.update({"ready": current["profit_ready"], "count": current["count"], "pending": current["profit_pending"],
                   "average": current["average_profit"]})
    new_orders, new_aside = _new_orders_by_kind(*windows["current"])
    asides = _pulse_asides(windows, current, new_orders, new_aside, non_performance)
    return {
        "count": _compare(current["count"], pick(previous, "count"), last_year["count"]) | asides["count"],
        "sales": _compare(current["sales_total"], pick(previous, "sales_total"), last_year["sales_total"]) | asides["sales"],
        "profit": profit | asides["profit"],
        "new_orders": _compare(
            new_orders,
            _new_orders(*windows["previous"]) if windows["previous"] else None,
            _new_orders(*windows["last_year"])) | {"url": _url("order_list", {
                "date_basis": "new_order", "date_from": windows["current"][0].isoformat(),
                "date_to": windows["current"][1].isoformat(), "business_only": "1", "txn": "performance"})}
            | asides["new_orders"],
        "received": current["actual_received"],
    }


def _spark(this_year, last_year, width=240, height=56, pad=6):
    """今年實線、去年虛線；共用同一條縱軸，0 以下照實畫。None 代表該月淨利還不能計入，線段斷開。"""
    values = [value for value in this_year + last_year if value is not None] + [0]
    low, high = min(values), max(values)
    scale = (high - low) or 1
    step = width / (len(this_year) - 1 or 1)

    def y(value):
        return round(pad + (height - 2 * pad) * (1 - (float(value) - float(low)) / float(scale)), 2)

    def segments(series):
        result, current = [], []
        for index, value in enumerate(series):
            if value is None:
                if current:
                    result.append(" ".join(current))
                current = []
                continue
            current.append(f"{round(index * step, 2)},{y(value)}")
        if current:
            result.append(" ".join(current))
        return result

    last_point = next(((round(index * step, 2), y(value)) for index, value in reversed(list(enumerate(this_year)))
                       if value is not None), None)
    return {"this": segments(this_year), "last": segments(last_year), "zero": y(0), "now": last_point,
            "width": width, "height": height, "step": round(step, 2)}


def _trend(metrics):
    rows, last_rows = metrics["trend"], metrics["trend_last_year"]
    series = OrderedDict()
    for key, label, unit in (("count", "領牌台數", "台"), ("sales_total", "車款成交額", "元"),
                             ("profit_total", "訂單淨利", "元")):
        def value(row):
            return None if key == "profit_total" and not (row["profit_ready"] or row["used_profit_ready"]) else row[key]
        this_year, last_year = [value(row) for row in rows], [value(row) for row in last_rows]
        spark = _spark(this_year, last_year)
        series[key] = {"label": label, "unit": unit, "spark": spark,
                       "points": [{"label": row["label"], "this": this_value, "last": last_value,
                                   "last_label": last_row["label"], "x": round(index * spark["step"] - spark["step"] / 2, 2)}
                                  for index, (row, last_row, this_value, last_value)
                                  in enumerate(zip(rows, last_rows, this_year, last_year))]}
    negative = [row["label"] for row in rows if row["profit_ready"] and row["average_profit"] is not None
                and row["average_profit"] < 0]
    return {"series": series, "negative_profit_months": negative,
            "first": rows[0]["label"], "last": rows[-1]["label"]}


def _orders_between(source, start, end):
    return [order for order in source if order.confirmed_registration_date and start <= order.registration_date <= end
            and not order.is_cancelled_sale]


def _non_performance_aside(windows, non_performance):
    """結構變化、車型貢獻的副標（T-320）：本期有幾台代交車、中獎車沒算在裡面；沒有回 None。"""
    start, end = windows["current"]
    kinds = _kinds(Counter(order.transaction_type for order in _orders_between(non_performance, start, end)), "台",
                   {"date_from": start.isoformat(), "date_to": end.isoformat(), "business_only": "1"})
    return {"lead": "本期不含 ", "items": kinds, "tail": "（不計業績）"} if kinds else None


# 結構變化長條各段點進全部訂單（T-363）：同期間、同交易類型範圍，再加該維度的篩選，張數和長條相同。
MIX_FILTERS = {"source": "source_type", "energy": "energy_group", "payment": "pay_type"}


def _mix(windows, source, trend_start, today):
    groups = (("本期", windows["current"]), ("去年同期", windows["last_year"]), ("近 12 個月", (trend_start, today)))
    rows = {key: [] for key in ("source", "energy", "payment")}
    for label, (start, end) in groups:
        orders = _orders_between(source, start, end)
        source_counts = Counter(order.source_type for order in orders)
        energy_counts = Counter("gas" if order.vehicle_model.energy_type == VehicleModel.EnergyType.GAS else "electric"
                                for order in orders)
        payment_counts = Counter("installment" if order.payment_type == SalesOrder.PaymentType.INSTALLMENT else "cash"
                                 for order in orders)
        for key, counts, keys in (("source", source_counts, SOURCE_MIX), ("energy", energy_counts, ENERGY_MIX),
                                  ("payment", payment_counts, PAYMENT_MIX)):
            total = sum(counts[item] for item, _ in keys)
            period = {"date_from": start.isoformat(), "date_to": end.isoformat(), "business_only": "1", "txn": "performance"}
            rows[key].append({"label": label, "total": total, "parts": [
                {"key": item, "label": name, "count": counts[item],
                 "share": round(counts[item] * 100 / total) if total else 0,
                 "url": _url("order_list", {**period, MIX_FILTERS[key]: item})} for item, name in keys]})
    return {
        "source": {"label": "通路", "keys": SOURCE_MIX, "rows": rows["source"]},
        "energy": {"label": "能源", "keys": ENERGY_MIX, "rows": rows["energy"]},
        "payment": {"label": "付款", "keys": PAYMENT_MIX, "rows": rows["payment"]},
    }


def _energy_key(order):
    # 與 `_mix` 同一寫法：油車以外（電動、輕型、微型）都算電車。訂單車型是必填外鍵，不會沒有車型。
    return "gas" if order.vehicle_model.energy_type == VehicleModel.EnergyType.GAS else "electric"


def _energy_param(key):
    return {"energy_type": "gas"} if key == "gas" else {"energy_group": "electric"}


def _energy_registration(windows, source, active, non_performance=()):
    """油電領牌（T-263，使用者 2026-11-21 選 A）：口徑只寫在 BUSINESS_RULES「營運總表顯示門檻」。

    已領牌＝本期領牌台數依能源拆開（油＋電＝領牌台數）；未領牌＝目前在手的待配車＋待領牌，不隨期間切換。
    """
    start, end = windows["current"]
    registered = Counter(_energy_key(order) for order in _orders_between(source, start, end))
    pending = Counter((_energy_key(order), order.status) for order in active if order.status in PENDING_REGISTRATION)
    # 代交車、中獎車（T-320）：已領牌是業績，不算、寫在副標「另有」；未領牌是手上的作業，照算、副標寫「含」幾張。
    aside_registered = Counter((_energy_key(order), order.transaction_type)
                               for order in _orders_between(non_performance, start, end))
    aside_pending = Counter((_energy_key(order), order.transaction_type) for order in active
                            if order.status in PENDING_REGISTRATION and not order.counts_as_unit)
    rows = []
    for key, label in ENERGY_REGISTRATION:
        stages = [{"key": status, "label": STAGE_LABELS[status], "count": pending[(key, status)],
                   # 電車（含輕型、微型）用 T-363 的 energy_group=electric（油車以外）；油車沿用 energy_type。
                   "url": _url("order_list", {"status": STAGE_FILTERS[status], **_energy_param(key)})}
                  for status in PENDING_REGISTRATION]
        registered_params = {**_energy_param(key), "date_from": start.isoformat(), "date_to": end.isoformat(),
                             "business_only": "1"}
        rows.append({"key": key, "label": label, "registered": registered[key],
                     "registered_url": _url("order_list", {**registered_params, "txn": "performance"}),
                     "registered_aside": _kinds(Counter({kind: aside_registered[(key, kind)] for kind in NON_PERFORMANCE_TYPES}),
                                                "台", registered_params),
                     "pending": sum(stage["count"] for stage in stages), "stages": stages,
                     "pending_url": _url("order_list", {"status": "unregistered", **_energy_param(key)}),
                     # 中古車（T-443）也是手上的作業：未領牌照算，副標寫「含中古車 N 張」。
                     "pending_aside": _kinds(Counter({kind: aside_pending[(key, kind)] for kind, _label in WORK_ASIDE_KINDS}),
                                             "張", kinds=WORK_ASIDE_KINDS)})
    return {"rows": rows, "registered": sum(row["registered"] for row in rows),
            "pending": sum(row["pending"] for row in rows)}


def _mover_url(name, window):
    """車型貢獻的台數點進全部訂單（T-363）：同車型名稱、同期間、計入業績的領牌單。"""
    start, end = window
    return _url("order_list", {"vehicle_model": name, "date_from": start.isoformat(), "date_to": end.isoformat(),
                               "business_only": "1", "txn": "performance"})


def _movers(windows, source, limit=5):
    current = Counter(order.vehicle_model.name for order in _orders_between(source, *windows["current"]))
    last_year = Counter(order.vehicle_model.name for order in _orders_between(source, *windows["last_year"]))
    names = sorted(set(current) | set(last_year), key=lambda name: (-max(current[name], last_year[name]),
                                                                    -current[name], name))
    rows = []
    for name in names[:limit]:
        delta = current[name] - last_year[name]
        rows.append({"name": name, "current": current[name], "last_year": last_year[name], "delta": delta,
                     "delta_text": f"+{delta}" if delta > 0 else f"−{-delta}" if delta < 0 else "0",
                     "current_url": _mover_url(name, windows["current"]),
                     "last_year_url": _mover_url(name, windows["last_year"])})
    return rows


def _age_days(today, value):
    if value is None:
        return None
    day = timezone.localtime(value).date() if hasattr(value, "tzinfo") else value
    return (today - day).days


def dealer_credit_rows():
    """有未付的車行（現金新版應收的已交車單，依車行加總）；營運總表與「車行未付」清單共用（T-275；額度 T-288 移除）。"""
    from sales.services.dealer_credit import ON_ACCOUNT_STATUSES, on_account_orders

    dealer_ids = SalesOrder.objects.filter(
        source_type=SalesOrder.SourceType.DEALER, status__in=ON_ACCOUNT_STATUSES, cash_receivable_v2=True,
        source__isnull=False).values_list("source_id", flat=True).distinct()
    rows = []
    for dealer in SalesSource.objects.filter(pk__in=list(dealer_ids)):
        orders = on_account_orders(dealer.pk)
        amount = sum((due for _order, due in orders), ZERO)
        if amount > 0:
            rows.append({"dealer": dealer, "amount": amount, "orders": orders})
    rows.sort(key=lambda row: -row["amount"])
    return rows


def _money(metrics, today):
    outstanding_total, unsettled, unsettled_payout = ZERO, [], ZERO
    # 含平台預估的金額要標「預估」（T-278 QA 疑慮 a）：交車後未結清那幾張只看撥款部分是否含預估。
    unsettled_payout_estimated = False
    counts, amounts = Counter(), {bucket: ZERO for bucket in MONEY_SPLIT_RISK}
    # payout／customer：這一格的金額裡撥款和客人應收各多少；payout_count＝其中有撥款待入帳的張數（T-284，
    # 撥款待入帳兩列用它對回三格）。交車後未結清那格的金額只算客人，撥款部分記在 payout，不加進 amount。
    split = {bucket: OrderedDict((key, {"count": 0, "amount": ZERO, "ages": [], "estimated": False, "payout": ZERO,
                                        "payout_count": 0, "payout_estimated": False, "customer": ZERO})
                                 for key, _label in PAYMENT_CATEGORIES) for bucket in MONEY_SPLIT_RISK}
    for order, summary in metrics["outstanding_summaries"]:
        summary = {**summary, "platform_due": metrics["platform_due"].get(order.pk)}
        customer, payout = max(summary["customer_due"], ZERO), payout_due(summary)
        outstanding_total += customer + payout
        # 三格和全部訂單 risk 共用 money_bucket；交車後未結清和「款項未結清」紅標同一口徑（order_list_unsettled）。
        # 已交車待撥款：客戶已收清，只剩分期／平台撥款（事後對帳）；平台是收支的預估車價收入（T-278 B1-A）。
        bucket = money_bucket(order, summary)
        # 三格金額（T-278 D1-A）：交車後未結清只算客人應收（同紅標），那幾張的撥款部分另列，合計才對得上。
        amount = customer if bucket == "unsettled" else customer + payout
        if bucket == "unsettled":
            delivered = order.delivered_at or order.registration_completed_at
            unsettled.append((customer, _age_days(today, delivered)))
            unsettled_payout += payout
            unsettled_payout_estimated = unsettled_payout_estimated or summary.get("platform_due") is not None
        counts[bucket] += 1
        amounts[bucket] += amount
        cell = split[bucket][payment_category(order)]
        cell["count"] += 1
        cell["amount"] += amount
        cell["estimated"] = cell["estimated"] or (bucket != "unsettled" and summary.get("platform_due") is not None)
        cell["customer"] += customer
        if payout > 0 or summary.get("platform_due") is not None:
            cell["payout"] += payout
            cell["payout_count"] += 1
            cell["payout_estimated"] = cell["payout_estimated"] or summary.get("platform_due") is not None
        if bucket == "unsettled":
            cell["ages"].append(unsettled[-1][1])
    buckets = []
    for low, high, label in RECEIVABLE_AGE_BUCKETS:
        rows = [row for row in unsettled if row[1] is not None and row[1] >= low and (high is None or row[1] <= high)]
        key = f"{low}-{high if high is not None else ''}"
        buckets.append({"key": key, "label": label, "count": len(rows), "amount": sum((row[0] for row in rows), ZERO),
                        "late": low > 30, "url": _url("order_list", {"risk": "unsettled_delivered", "aging": key})})
    ages = [row[1] for row in unsettled if row[1] is not None]
    dealers = [{"name": row["dealer"].name, "amount": row["amount"], "orders": len(row["orders"])} for row in dealer_credit_rows()]
    return {
        "outstanding_count": metrics["risk"]["outstanding"],
        "outstanding_amount": outstanding_total,
        "unsettled_count": len(unsettled),
        "unsettled_amount": sum((row[0] for row in unsettled), ZERO),
        "unsettled_oldest": max(ages) if ages else None,
        "unsettled_payout_amount": unsettled_payout,
        "unsettled_payout_estimated": unsettled_payout_estimated,
        "before_delivery_count": counts["before_delivery"],
        "before_delivery_amount": amounts["before_delivery"],
        "before_delivery_estimated": any(cell["estimated"] for cell in split["before_delivery"].values()),
        "awaiting_payout_count": counts["awaiting_payout"],
        "awaiting_payout_amount": amounts["awaiting_payout"],
        "awaiting_payout_estimated": any(cell["estimated"] for cell in split["awaiting_payout"].values()),
        "outstanding_estimated": unsettled_payout_estimated or any(
            cell["estimated"] for bucket in ("before_delivery", "awaiting_payout") for cell in split[bucket].values()),
        "aging": buckets,
        "unconfirmed": metrics["risk"]["unconfirmed"],
        "refund": metrics["risk"]["refund"],
        "overpaid": metrics["risk"]["overpaid"],
        "dealer_credit": dealers,
        "dealer_credit_total": sum((row["amount"] for row in dealers), ZERO),
        "dealer_credit_orders": sum(row["orders"] for row in dealers),
        "split": _money_split(split),
    }


def _money_split(split):
    labels = dict(PAYMENT_CATEGORIES)
    result = OrderedDict()
    # 三格都固定列「現金→刷卡→分期→平台」四列（T-284 追加，使用者 2026-11-23），0 張也列，同一種付款方式三格同一列。
    for bucket, risk in MONEY_SPLIT_RISK.items():
        rows = []
        for key, cell in split[bucket].items():
            ages = [age for age in cell["ages"] if age is not None]
            rows.append({"key": key, "label": labels[key], "count": cell["count"], "amount": cell["amount"],
                         "estimated": cell["estimated"], "oldest": max(ages) if ages else None,
                         "payout": cell["payout"], "payout_count": cell["payout_count"],
                         "payout_estimated": cell["payout_estimated"], "customer": cell["customer"],
                         "params": {"risk": risk, "pay": key}})
        result[bucket] = rows
    return result


def _reconciliation(queryset):
    # 待入帳算訂單張數（使用者 2026-11-21，和「已交車待撥款」同單位）；分期預計金額照舊把每筆撥款加總。
    rows = list(queryset.filter(confirmed=False).values_list(
        "expected_amount", "order_id", "order__source_type", "order__status", "order__operations__actual_disbursement"))
    channels = []
    # 依撥款來源拆列（T-275 第 9 項）：平台單算平台撥款，其餘是分期公司撥款，和對帳頁 channel 同一判斷。
    for key, label in RECONCILIATION_CHANNELS:
        part = [row for row in rows if (row[2] == SalesOrder.SourceType.PLATFORM) == (key == "platform")]
        if key == "platform":
            # 平台撥款沒有預計金額（T-96），改列收支的預估車價收入，一張單算一次（T-278 D3-A）。
            expected = sum({row[1]: max(row[4] or ZERO, ZERO) for row in part}.values(), ZERO)
        else:
            expected = sum((row[0] or ZERO for row in part), ZERO)
        channel = {"key": key, "label": label, "pending": len({row[1] for row in part}), "expected": expected,
                   "estimated": key == "platform"}
        # 分期撥款待入帳拆已交車／交車前（T-278 D2-A）；已交車那部分就是「已交車待撥款・分期」的撥款。
        for side, delivered in (("delivered", True), ("before", False)):
            side_rows = [row for row in part if (row[3] in DELIVERED_STATUSES) == delivered]
            channel[side] = {"count": len({row[1] for row in side_rows}),
                             "expected": sum((row[0] or ZERO for row in side_rows), ZERO)}
        channels.append(channel)
    return {"pending": len({row[1] for row in rows}), "expected": sum((row[0] or ZERO for row in rows), ZERO),
            "channels": channels}


def _payouts():
    from sales.reporting.payouts import collect_items, totals
    result = totals(collect_items())
    return {"unpaid_amount": result["unpaid_amount"], "unpaid_count": result["unpaid_count"],
            "changed_count": result["changed_count"]}


def _active_orders():
    """訂單流程四站的在手訂單；「油電領牌」的未領牌共用這一次查詢（T-263），所以一併帶車型能源別。"""
    return list(SalesOrder.objects.filter(status__in=list(STAGE_LIMITS)).select_related("vehicle_model").only(
        "status", "established_on", "allocated_at", "registration_completed_at", "registration_date", "delivered_at",
        "transaction_type", "vehicle_model__energy_type"))


def stage_age(order, today):
    """訂單在目前這一站停留的天數（各站起算日見 BUSINESS_RULES「營運總表顯示門檻」）；沒有起算日回傳 None。"""
    start = {
        "allocation_pending": order.established_on,
        "allocated": order.allocated_at,
        "delivery_pending": order.registration_completed_at or order.registration_date,
    }[order.status]
    return _age_days(today, start)


def is_stuck(order, today):
    """流程卡關：停留超過該站門檻（STAGE_LIMITS）；營運總表與全部訂單 attention=stuck 共用（T-275）。"""
    age = stage_age(order, today)
    return age is not None and age > STAGE_LIMITS[order.status]


def stuck_order_ids(today=None):
    today = today or timezone.localdate()
    return [order.pk for order in _active_orders() if is_stuck(order, today)]


# 補助未申請（T-402 B-01，使用者 2026-12-03 方案 A）：系統建立的單（不含 Excel 匯入，T-276）、
# 不含草稿、取消（含取消待退款）、例外結案、已確認結案；已交車還沒結案的也算。至少一個補助項目是「未申請」。
SUBSIDY_EXCLUDED_STATUSES = (SalesOrder.Status.DRAFT, SalesOrder.Status.CANCEL_REFUND_PENDING,
                             SalesOrder.Status.CANCELLED, SalesOrder.Status.EXCEPTION_CLOSED)


def subsidy_pending_orders(rows=None):
    """營運總表「補助未申請」與全部訂單 attention=subsidy 共用。"""
    rows = SalesOrder.objects.all() if rows is None else rows
    pending = SubsidyItem.objects.filter(status=SubsidyItem.Status.NOT_SUBMITTED).values("order_id")
    return rows.filter(pk__in=pending, legacy_snapshot__isnull=True, closed_at__isnull=True).exclude(
        status__in=SUBSIDY_EXCLUDED_STATUSES)


def _subsidy_pending():
    """張數與各補助方案的張數（一張單有兩個方案未申請時兩個方案各算一張）；方案依張數多到少。"""
    pairs = set(SubsidyItem.objects.filter(order__in=subsidy_pending_orders(), status=SubsidyItem.Status.NOT_SUBMITTED)
                .values_list("order_id", "program__name", "item_name"))
    by_program = Counter()
    for order_id, label in {(order_id, program or name) for order_id, program, name in pairs}:
        by_program[label] += 1
    # 有未申請項目的單就是 subsidy_pending_orders 那一批，張數直接數，不另查一次。
    return {"count": len({order_id for order_id, _program, _name in pairs}),
            "programs": sorted(by_program.items(), key=lambda row: (-row[1], row[0]))}


def _flow(metrics, today, active=None):
    active = _active_orders() if active is None else active
    ages = {key: [] for key in STAGE_LIMITS}
    counts, stuck_counts, aside = Counter(), Counter(), Counter()
    for order in active:
        counts[order.status] += 1
        if not order.counts_as_unit:
            aside[(order.status, order.transaction_type)] += 1
        age = stage_age(order, today)
        if age is not None:
            ages[order.status].append(age)
        if is_stuck(order, today):
            stuck_counts[order.status] += 1
    stages = []
    for key, limit in STAGE_LIMITS.items():
        oldest = max(ages[key]) if ages[key] else None
        stages.append({"key": key, "label": STAGE_LABELS[key], "count": counts[key], "oldest": oldest,
                       "limit": limit, "stuck": stuck_counts[key],
                       "url": _url("order_list", {"status": STAGE_FILTERS[key]}),
                       # 代交車、中獎車照實際作業算在各站（T-320），副標寫其中有幾張。
                       # 中古車（T-443）照實際作業算在各站，副標同樣寫「含中古車 N 張」。
                       "aside": _kinds(Counter({kind: aside[(key, kind)] for kind, _label in WORK_ASIDE_KINDS}), "張",
                                       {"status": STAGE_FILTERS[key]}, WORK_ASIDE_KINDS)})
    return {
        "stages": stages,
        "stuck": sum(stage["stuck"] for stage in stages),
        "dealer_due": len({item["order"].pk for item in metrics["dealer_reminders"]}),
        "dealer_due_balance": len({item["order"].pk for item in metrics["dealer_reminders"]
                                   if item["kind"] == "dealer_balance"}),
        "dealer_due_rule": DEALER_DUE_RULE,
        "drafts": metrics["workload"]["drafts"],
    }


def aged_stock_cutoff(today, days=STOCK_AGE_ALERT_DAYS):
    """進車日在這天（含）以前＝庫齡達 days 天；營運總表與車輛庫存 age_min 共用（T-275）。"""
    return today - timedelta(days=days)


def stock_age(vehicle, today=None):
    """T-402 B-04：庫存列表與查看／編輯頁的「已放 N 天」；只給在庫的車（可銷售、已配車、車況異常），
    進車日起算、當下計算不存資料庫；達 STOCK_AGE_ALERT_DAYS（同總表「庫齡 90 天以上」）標紅。"""
    if vehicle.status not in ON_HAND_STATUSES or not vehicle.received_on:
        return None
    days = max(((today or timezone.localdate()) - vehicle.received_on).days, 0)
    return {"days": days, "alert": days >= STOCK_AGE_ALERT_DAYS}


def _on_hand():
    return list(VehicleInventory.objects.filter(status__in=ON_HAND_STATUSES).select_related("vehicle_model")
                .only("status", "received_on", "vehicle_model__name", "vehicle_model__family_id"))


def _cover_reason(on_hand, sold):
    """可銷天數旁的一行原因（T-303）：用月賣台數說明天數怎麼來；沒賣出算不出天數，由模板另寫一行。"""
    if not sold:
        return ""
    per_month = sold * 30 / VELOCITY_DAYS
    if per_month < 1:
        rate = "月賣不到 1 台"
    elif per_month >= 10:
        rate = f"月賣約 {round(per_month)} 台"
    else:
        rate = f"月賣約 {per_month:.1f}".removesuffix(".0") + " 台"
    return f"沒有庫存・{rate}" if not on_hand else rate


def model_velocity(today, live=None):
    """各車型在庫、近 90 天領牌、可銷天數與缺貨／滯銷判斷；營運總表與「缺貨風險車型」清單共用（T-275）。"""
    return _model_velocity(today, live)[0]


def _model_velocity(today, live=None):
    """回傳 (各車型列, 近 90 天領牌但不算賣速的代交車、中獎車台數)。"""
    live = _on_hand() if live is None else live
    since = today - timedelta(days=VELOCITY_DAYS)
    # 賣出速度、缺貨、滯銷不算代交車、中獎車（T-320，不計業績）；在庫台數照實際庫存，配車照扣。
    recent = list(SalesOrder.objects.exclude(status__in=CANCELLED_STATUSES)
                  .filter(registration_confirmed_q(), registration_date__gt=since, registration_date__lte=today)
                  .values_list("vehicle_model_id", "transaction_type"))
    # 中古車也不算賣速（T-443，不計台數、沒有新車庫存）；excluded 照舊只數代交車、中獎車（副標文字是這兩類）。
    sold = Counter(model_id for model_id, kind in recent if kind not in SalesOrder.NON_UNIT_TRANSACTION_TYPES)
    excluded = sum(1 for _model_id, kind in recent if kind in NON_PERFORMANCE_TYPES)
    stock = Counter(vehicle.vehicle_model_id for vehicle in live)
    # T-316 滯銷：最早進車那台已放 ≥ 90 天，且從那天起這個車型都沒領牌（使用者 2026-11-24 定義）。
    first_in = {}
    for vehicle in live:
        if vehicle.received_on and (vehicle.vehicle_model_id not in first_in
                                    or vehicle.received_on < first_in[vehicle.vehicle_model_id]):
            first_in[vehicle.vehicle_model_id] = vehicle.received_on
    parked = {model_id: (today - day).days for model_id, day in first_in.items()
              if (today - day).days >= SLOW_PARKED_DAYS}
    sold_since = set()
    if parked:
        for model_id, day in (performance_orders(SalesOrder.objects.exclude(status__in=CANCELLED_STATUSES))
                              .filter(registration_confirmed_q(), vehicle_model_id__in=parked,
                                      registration_date__gte=min(first_in[pk] for pk in parked),
                                      registration_date__lte=today)
                              .values_list("vehicle_model_id", "registration_date")):
            if day >= first_in[model_id]:
                sold_since.add(model_id)
    names = dict(VehicleModel.objects.filter(pk__in=set(stock) | set(sold)).values_list("pk", "name"))
    families = dict(VehicleModel.objects.filter(pk__in=set(stock) | set(sold)).values_list("pk", "family_id"))
    rows = []
    for model_id in set(stock) | set(sold):
        on_hand, recent = stock[model_id], sold[model_id]
        cover = round(on_hand * VELOCITY_DAYS / recent) if recent else None
        shortage = recent >= SHORTAGE_MIN_SOLD and (cover or 0) < SHORTAGE_COVER_DAYS
        slow = model_id in parked and model_id not in sold_since
        if not on_hand and not shortage:
            continue
        family = families.get(model_id)
        rows.append({"model_id": model_id, "name": names.get(model_id, "—"), "on_hand": on_hand, "sold": recent, "cover": cover,
                     "reason": _cover_reason(on_hand, recent), "shortage": shortage, "slow": slow,
                     "stale_days": parked[model_id] if slow else None,
                     "url": _url("inventory_list", {"vehicle_family": family} if family else {"q": names.get(model_id, "")})})
    rows.sort(key=lambda row: (not row["shortage"], not row["slow"], -row["on_hand"], row["name"]))
    return rows, excluded


def _stock(today):
    live = _on_hand()
    status_counts = Counter(vehicle.status for vehicle in live)
    ages = [(today - vehicle.received_on).days for vehicle in live if vehicle.received_on]
    rows, velocity_excluded = _model_velocity(today, live)
    shown = rows[:6]
    in_table = {row["model_id"] for row in shown}
    hits = {row["model_id"]: [] for row in shown}
    age_buckets = []
    for key, (low, high, label) in enumerate(STOCK_AGE_BUCKETS, start=1):
        alert = low >= STOCK_AGE_ALERT_DAYS
        # T-304：這一段有哪些車型、各幾台（加總＝count）；點車型到庫存列表只列「該車型＋該庫齡區間」那幾台。
        per_model, names = Counter(), {}
        for vehicle in live:
            age = (today - vehicle.received_on).days if vehicle.received_on else None
            if age is not None and age >= low and (high is None or age <= high):
                per_model[vehicle.vehicle_model_id] += 1
                names[vehicle.vehicle_model_id] = vehicle.vehicle_model.name
        count = sum(per_model.values())
        models = []
        for model_id, model_count in sorted(per_model.items(), key=lambda item: (-item[1], names[item[0]])):
            params = {"model": model_id, "age_min": low, "sort": "received_asc"}
            if high is not None:
                params["age_max"] = high
            entry = {"name": names[model_id], "count": model_count, "in_table": model_id in in_table,
                     "url": _url("inventory_list", params)}
            models.append(entry)
            if model_id in hits:
                hits[model_id].append({"key": key, "label": label, "count": model_count, "alert": alert, "url": entry["url"]})
        age_buckets.append({"key": key, "label": label, "count": count, "alert": alert,
                            "share": round(count * 100 / len(ages)) if ages else 0,
                            "models": models, "outside": sum(1 for entry in models if not entry["in_table"])})
    shown = [{**row, "age_hits": hits[row["model_id"]]} for row in shown]
    cutoff = aged_stock_cutoff(today)
    return {
        "on_hand": len(live),
        "available": status_counts[VehicleInventory.Status.AVAILABLE],
        "reserved": status_counts[VehicleInventory.Status.RESERVED],
        "issues": status_counts[VehicleInventory.Status.CONDITION_ISSUE],
        "aging": age_buckets,
        "aged": sum(1 for vehicle in live if vehicle.received_on and vehicle.received_on <= cutoff),
        "oldest": max(ages) if ages else None,
        "models": shown,
        "age_default": max((bucket["key"] for bucket in age_buckets if bucket["count"]), default=None),
        "model_count": len(rows),
        "shortage": [row["name"] for row in rows if row["shortage"]],
        "slow": [row["name"] for row in rows if row["slow"]],
        # 近 90 天領牌的代交車、中獎車：不算賣速（T-320），有的時候在卡片下方寫一行。
        "velocity_excluded": velocity_excluded,
    }


def volume_bonus_details(today, period_id=None, dealer_id=None):
    """進行中的台數獎金期間，每個車行一列：台數、門檻、差幾台、計入的訂單；可只取某期間、某車行（T-363 側邊明細）。"""
    from sales.models import DealerVolumeBonusPeriod
    from sales.services.volume_bonus import group_preview, scope_dealers
    from django.db.models import Q

    periods = DealerVolumeBonusPeriod.objects.filter(
        starts_on__lte=today, ends_on__gte=today, rule__active=True,
    ).filter(Q(rule__dealer__source_type=SalesSource.SourceType.DEALER) | Q(rule__dealer__isnull=True)).select_related(
        "rule").prefetch_related("rule__tiers")
    if period_id is not None:
        periods = periods.filter(pk=period_id)
    rows = []
    for period in periods:
        for dealer in scope_dealers(period.rule, period):
            if dealer_id is not None and dealer.pk != dealer_id:
                continue
            group = group_preview(period.rule, period, dealer)
            if not group["quantity"]:
                continue
            rows.append({"dealer": dealer.name, "rule": period.rule.display_name, "quantity": group["quantity"],
                         "tier": group["tier"].minimum_quantity if group["tier"] else None,
                         "next": group["next_tier"].minimum_quantity if group["next_tier"] else None,
                         "shortfall": group["shortfall"], "per_vehicle": group["bonus_per_vehicle"],
                         "ends_on": period.ends_on, "days_left": (period.ends_on - today).days,
                         "period": period.pk, "dealer_id": dealer.pk, "starts_on": period.starts_on,
                         "orders": group["orders"],
                         "tiers": [(tier.minimum_quantity, tier.bonus_per_vehicle) for tier in period.rule.tiers.all()]})
    rows.sort(key=lambda row: (row["next"] is None, row["shortfall"], row["days_left"], row["dealer"]))
    return rows


def _volume_bonus(today):
    """營運總表卡片用：不帶訂單物件與門檻表（可快取的純資料），留 period／dealer pk 給側邊明細連結。"""
    return [{key: value for key, value in row.items() if key not in ("orders", "tiers")}
            for row in volume_bonus_details(today)]


def campaign_is_ending(campaign, today, days=CAMPAIGN_ENDING_DAYS):
    """啟用中、已開始、結束日在今天起 days 天內（含今天）；營運總表與原廠獎勵 ending_within 共用（T-275）。"""
    return (campaign.active and campaign.effective_from <= today and campaign.effective_to is not None
            and today <= campaign.effective_to <= today + timedelta(days=days))


def campaign_rows(today):
    """進行中的原廠獎勵（營運總表卡片與側邊明細共用，T-363）。"""
    rows = []
    for campaign in IncentiveCampaign.objects.filter(active=True, effective_from__lte=today).exclude(
            effective_to__lt=today).order_by("effective_to", "name"):
        days_left = (campaign.effective_to - today).days if campaign.effective_to else None
        rows.append({"pk": campaign.pk, "name": campaign.name, "kind": campaign.get_kind_display(),
                     "ends_on": campaign.effective_to, "starts_on": campaign.effective_from,
                     "days_left": days_left, "ending": campaign_is_ending(campaign, today)})
    rows.sort(key=lambda row: (row["days_left"] is None, row["days_left"] or 0, row["name"]))
    return rows


def build(period, today):
    """全部指標，不分權限；回傳純資料（可快取）。"""
    from sales.views import _reconciliation_queryset

    metrics = build_dashboard_metrics(today)
    windows = _windows(period, today)
    source = {order.pk: order for row in metrics["trend"] + metrics["trend_last_year"] for order in row["orders"]}
    source = list(source.values())
    # 代交車、中獎車不計業績（T-320）：source 已不含這兩類，另外拿來寫各卡的副標。
    non_performance = metrics["non_performance_orders"]
    # 中古車（T-443）：不在 source（不計台數），成交額、淨利由 _sales_snapshot 另外加回。
    used = metrics["used_orders"]
    trend_start = date.fromisoformat(metrics["trend"][0]["start"])
    active = _active_orders()

    class _Request:
        GET = {}

    return {
        "generated_at": timezone.localtime(),
        "today": today,
        "period": period,
        "windows": windows,
        "pulse": _pulse(windows, source, non_performance, used),
        "trend": _trend(metrics),
        "mix": _mix(windows, source, trend_start, today),
        "non_performance_aside": _non_performance_aside(windows, non_performance),
        "movers": _movers(windows, source),
        "money": _money(metrics, today),
        "reconciliation": _reconciliation(_reconciliation_queryset(_Request())),
        "payouts": _payouts(),
        "flow": _flow(metrics, today, active),
        "subsidy": _subsidy_pending(),
        "energy": _energy_registration(windows, source, active, non_performance),
        "stock": _stock(today),
        "fee_variances": metrics["registration_fee_variances"].count(),
        "volume_bonus": _volume_bonus(today),
        "campaigns": campaign_rows(today),
    }


# ── 顯示文字（比較膠囊、一句話摘要）────────────────────────────────────────


def _amount_text(value, unit):
    if value is None:
        return "—"
    return f"${value:,.0f}" if unit == "元" else f"{value:,.0f} {unit}"


COMPARISON_LABELS = {"previous": "上月同期", "last_year": "去年同期"}


def _comparison_labels(period, windows):
    """比較基準的說法（T-430 C-18）：只改字，比較的期間不變。「上月」比的是前一個整月與去年同月。"""
    if period != "last_month":
        return dict(COMPARISON_LABELS)
    start = windows["current"][0]
    previous_start = windows["previous"][0]
    return {"previous": f"前一個月（{previous_start.month} 月）",
            "last_year": f"去年同月（{start.year - 1}/{start.month}）"}


def _chips(metric, unit, has_previous, labels=None):
    labels = labels or COMPARISON_LABELS
    chips = []
    for key, pct_key in (("previous", "vs_previous"), ("last_year", "vs_last_year")):
        label = labels[key]
        if key == "previous" and not has_previous:
            continue
        base, pct = metric[key], metric[pct_key]
        if pct is None:
            tone, change = "flat", "無比較基準" if not base else ""
        else:
            tone = "up" if pct > 0 else "down" if pct < 0 else "flat"
            change = "持平" if pct == 0 else f"{pct:+.0f}%".replace("-", "−")
        chips.append({"key": key, "label": label, "base": _amount_text(base, unit), "change": change, "tone": tone})
    return chips


def _headline(view, has_previous, attention_count, labels=None):
    labels = labels or COMPARISON_LABELS
    count = view["pulse"]["count"]
    period_word = {"month": "本月至今", "last_month": "上月", "ytd": "今年至今"}[view["period"]]
    parts = [{"text": f"{period_word} "}, {"text": f"{count['value']:,}", "tone": "num"}, {"text": " 台"}]
    comparisons = []
    for pct_key, label in (("vs_previous", labels["previous"]), ("vs_last_year", labels["last_year"])):
        if pct_key == "vs_previous" and not has_previous:
            continue
        pct = count[pct_key]
        if pct is None:
            continue
        word = "持平" if pct == 0 else f"{'多' if pct > 0 else '少'} {abs(pct):.0f}%"
        comparisons.append((f"比{label}", word, "up" if pct > 0 else "down" if pct < 0 else "flat"))
    for index, (prefix, word, tone) in enumerate(comparisons):
        parts.append({"text": ("，" if index == 0 else "、") + prefix})
        parts.append({"text": word, "tone": tone})
    parts.append({"text": "；成交額 "})
    parts.append({"text": _amount_text(view["pulse"]["sales"]["value"], "元"), "tone": "num"})
    parts.append({"text": "。"})
    if attention_count:
        parts += [{"text": "有 "}, {"text": str(attention_count), "tone": "alert"}, {"text": " 件需要處理。"}]
    else:
        parts.append({"text": "目前沒有需要處理的事。"})
    return parts


# ── 依權限遮蔽 ───────────────────────────────────────────────────────────


def viewer_flags(policy, profit):
    return {
        "dashboard": policy.screen("dashboard"),
        "operations": policy.screen("operations"),
        "profit": bool(profit),
        "reconciliation": policy.screen("reconciliation"),
        "dealer_payouts": policy.screen("dealer_payouts"),
        "incentives": policy.screen("incentives"),
        "links": {name: policy.route(name) for name in (
            "order_list", "inventory_list", "reconciliation_list", "dealer_payout_list", "report_center",
            "dealer_volume_bonus_list", "incentive_rule_list", "operations_report_export", "inventory_shortage",
            "operations_dealer_credit", "manufacturer_advance_list")},
    }


def _attention(data, flags):
    """需要處理：只列有事的項目；紅色（錢有風險、庫齡過久）在前，同色依金額與件數排序。"""
    return _attention_split(_attention_items(data, flags))


def _attention_split(items):
    active = sorted((item for item in items if item["value"]), key=_attention_rank)
    clear = [item["label"] for item in items if not item["value"]]
    return active, clear


def _payout_parts(row):
    """C-10（T-430，使用者 2026-12-04 選 A）：撥款待入帳那一列的組成小字，直接用 card_terms 依三格加總，不另算。
    例：「未交車 8＋已交車待撥款 2＋交車後未結清 5」；對帳佇列和三格張數對不上時，差額照寫。"""
    counts = OrderedDict((label, 0) for _bucket, label, _suffix in RECONCILIATION_TERMS)
    for term in row["card_terms"]:
        counts[term["bucket"]] += term["count"]
    parts = "＋".join(f"{label} {count}" for label, count in counts.items() if count)
    if row["gap"]["count"]:
        gap = f"對帳佇列{'多' if row['gap']['count_more'] else '少'} {row['gap']['count']} 張"
        parts = f"{parts}；{gap}" if parts else gap
    return parts


def _attention_items(data, flags, reconciliation=None):
    """需要處理的全部項目（含沒有事的）；每項帶 group（T-299 四類）。reconciliation 是 _reconciliation_terms 的結果。"""
    money, stock, flow, links = data["money"], data["stock"], data["flow"], flags["links"]
    order_url = lambda params: _url("order_list", params) if links["order_list"] else ""  # noqa: E731
    # 交車後未結清依付款方式拆成四項（T-275 第 9 項）；點進去是 risk＋pay 同一批單。
    items = [
        {"key": f"unsettled_{row['key']}", "label": f"交車後未結清（{UNSETTLED_LABELS[row['key']]}）",
         "value": row["count"], "unit": "張", "amount": row["amount"] if flags["operations"] else None,
         "detail": f"最久 {row['oldest']} 天" if row["oldest"] is not None else "",
         "severity": "red" if (row["oldest"] or 0) > 30 else "amber", "url": order_url(row["params"])}
        for row in money["split"]["unsettled"]
    ] + [
        {"key": "refund", "label": "取消待退款", "value": money["refund"], "unit": "張", "severity": "red",
         "url": order_url({"risk": "refund"})},
        {"key": "overpaid", "label": "溢收待退", "value": money["overpaid"], "unit": "張", "severity": "red",
         "url": order_url({"risk": "overpaid"})},
        {"key": "unconfirmed", "label": "已收款待確認", "value": money["unconfirmed"], "unit": "張",
         "severity": "amber", "url": order_url({"risk": "unconfirmed"})},
    ]
    if flags["reconciliation"]:
        reconciliation = reconciliation or _reconciliation_terms(data["reconciliation"], data["money"]["split"],
                                                                 flags["operations"])
        for row in reconciliation["channels"]:
            shown = flags["operations"] and row["expected"]
            items.append({"key": f"reconciliation_{row['key']}", "label": row["label"], "value": row["pending"],
                          "unit": "張", "amount": row["expected"] if shown else None,
                          "detail": ("預估金額" if row["estimated"] else "預計金額") if shown else "",
                          "parts": _payout_parts(row) if row["pending"] else "",
                          "severity": "amber",
                          "url": _url("reconciliation_list", {"status": "pending", "by_order": 1, "channel": row["key"]})
                          if links["reconciliation_list"] else ""})
    if flags["dealer_payouts"]:
        payouts = data["payouts"]
        items.append({"key": "payouts", "label": "車行傭金／獎金未給付", "value": payouts["unpaid_count"], "unit": "項",
                      "amount": payouts["unpaid_amount"] or None, "severity": "amber",
                      "url": _url("dealer_payout_list", {"status": "unpaid"}) if links["dealer_payout_list"] else ""})
    if flags["dashboard"]:
        stuck = [stage for stage in flow["stages"] if stage["stuck"]]
        items += [
            {"key": "aged", "label": f"庫齡 {STOCK_AGE_ALERT_DAYS} 天以上", "value": stock["aged"], "unit": "台",
             "detail": f"最久 {stock['oldest']} 天" if stock["oldest"] is not None else "", "severity": "red",
             "url": _url("inventory_list", {"age_min": STOCK_AGE_ALERT_DAYS, "sort": "received_asc"})
             if links["inventory_list"] else ""},
            {"key": "shortage", "label": "缺貨風險車型", "value": len(stock["shortage"]), "unit": "款",
             "detail": "、".join(stock["shortage"][:3]), "severity": "amber",
             "url": _url("inventory_shortage") if links.get("inventory_shortage") else ""},
            {"key": "stuck", "label": "流程卡關訂單", "value": flow["stuck"], "unit": "張",
             "detail": "、".join(f"{stage['label']} {stage['stuck']}" for stage in stuck), "severity": "amber",
             "url": order_url({"attention": "stuck"})},
            {"key": "subsidy", "label": "補助未申請", "value": data["subsidy"]["count"], "unit": "張",
             "detail": "・".join(f"{label} {count}" for label, count in data["subsidy"]["programs"]),
             "severity": "amber", "url": order_url({"attention": "subsidy"})},
            {"key": "dealer_due", "label": "車行尾款到期", "value": flow["dealer_due"], "unit": "張",
             "detail": f"交車後第 {DEALER_BALANCE_DAYS} 個工作天起尾款未收清 {flow['dealer_due_balance']} 張",
             "severity": "amber", "url": order_url({"attention": "dealer"})},
        ]
    if flags["incentives"]:
        ending = [row for row in data["campaigns"] if row["ending"]]
        items.append({"key": "campaigns", "label": f"原廠獎勵 {CAMPAIGN_ENDING_DAYS} 天內結束", "value": len(ending),
                      "unit": "項", "detail": "、".join(row["name"] for row in ending[:2]), "severity": "amber",
                      "url": _url("incentive_rule_list", {"ending_within": CAMPAIGN_ENDING_DAYS})
                      if links["incentive_rule_list"] else ""})
    for item in items:
        item.setdefault("amount", None)
        item.setdefault("detail", "")
        item.setdefault("parts", "")
        item["group"] = _attention_group(item["key"])
    return items


# 需要處理分四類（T-299，使用者 2026-11-23 選定）：一眼看出是誰的事。key 是 _attention 各項的 key，
# 前綴相同的一組（unsettled_*、reconciliation_*）用前綴對應；新增項目要先決定歸哪一類，沒對應會直接報錯。
ATTENTION_GROUPS = (
    ("collect", "收錢、對帳", ("reconciliation_", "unconfirmed", "unsettled_", "dealer_due")),
    ("pay", "付錢、退錢", ("refund", "overpaid", "payouts")),
    ("stuck", "訂單卡住", ("stuck", "subsidy")),
    ("stock", "車與進貨", ("aged", "shortage", "campaigns")),
)


def _attention_group(key):
    for group, _label, keys in ATTENTION_GROUPS:
        if any(key == name or (name.endswith("_") and key.startswith(name)) for name in keys):
            return group
    raise KeyError(f"需要處理「{key}」沒有歸類（ATTENTION_GROUPS）")


def _attention_rank(item):
    """紅色優先，同色依金額與件數排序。"""
    return item["severity"] != "red", -(item["amount"] or 0), -item["value"]


def _attention_groups(items):
    """四類依固定順序；類別內只列有事的項目、排序同整張卡。沒有任何項目（沒有權限）的類別不列；
    沒有事的類別保留該類檢查了哪些項目（clear），畫面收成一行「目前沒有」。"""
    groups = []
    for key, label, _keys in ATTENTION_GROUPS:
        members = [item for item in items if item["group"] == key]
        if members:
            groups.append({"key": key, "label": label,
                           "items": sorted((item for item in members if item["value"]), key=_attention_rank),
                           "clear": [item["label"] for item in members if not item["value"]]})
    return groups


# 寬版兩欄：左欄收錢、付錢，右欄訂單卡住、車與進貨；窄版依序疊成單欄，DOM 順序就是閱讀順序。
ATTENTION_COLUMNS = (("collect", "pay"), ("stuck", "stock"))


def _attention_columns(groups):
    columns = [[group for group in groups if group["key"] in keys] for keys in ATTENTION_COLUMNS]
    return [column for column in columns if column]


def _outstanding_terms(money, show_amounts):
    """待收合計怎麼組成（T-282）：三格（名稱、順序同卡片，T-295 依時間）＋交車後未結清那幾張的撥款；張數、金額加總＝合計。
    交車後未結清那幾張的撥款是同一批單，不另算張數；沒有 operations 權限時不給金額。"""
    terms = [{"label": "未交車・尾款待收", "count": money["before_delivery_count"],
              "amount": money["before_delivery_amount"], "estimated": money["before_delivery_estimated"]},
             {"label": "已交車待撥款", "count": money["awaiting_payout_count"],
              "amount": money["awaiting_payout_amount"], "estimated": money["awaiting_payout_estimated"]},
             {"label": "交車後未結清", "count": money["unsettled_count"], "amount": money["unsettled_amount"],
              "estimated": False}]
    if money["unsettled_payout_amount"]:
        terms.append({"label": "交車後未結清那幾張的撥款", "count": None, "amount": money["unsettled_payout_amount"],
                      "estimated": money["unsettled_payout_estimated"]})
    if not show_amounts:
        terms = [{**term, "amount": None, "estimated": False} for term in terms if term["count"] is not None]
    return terms


# 撥款待入帳對回三格（T-284）：依卡片順序（T-295 依時間）列未交車、已交車待撥款、交車後未結清；
# suffix 表示只算那幾張的撥款部分。
RECONCILIATION_TERMS = (("before_delivery", "未交車", "的撥款"), ("awaiting_payout", "已交車待撥款", ""),
                        ("unsettled", "交車後未結清", "的撥款"))


def _reconciliation_terms(reconciliation, split, show_amounts):
    """撥款待入帳兩列各自對回三格的哪幾格（T-284，使用者 2026-11-23 選 A）。

    兩邊範圍不同：撥款待入帳是統一撥款對帳裡 confirmed=False 的列（含取消單，分期金額是未入帳列的預計金額），
    三格是待收單依 money_bucket 分的格子（不含取消單，撥款金額是 lender_due＝應撥減已入帳，平台是預估）。
    所以逐格列出三格裡的撥款部分，加總和這一列相同才寫「＝」，不同就把差額寫出來（matches=False）。
    沒有 operations 權限時只比張數、不給金額。"""
    labels = dict(PAYMENT_CATEGORIES)
    channels = []
    for row in reconciliation["channels"]:
        keys = ["platform"] if row["key"] == "platform" else [key for key, _ in PAYMENT_CATEGORIES if key != "platform"]
        terms = []
        for bucket, bucket_label, suffix in RECONCILIATION_TERMS:
            for cell in split[bucket]:
                if cell["key"] not in keys or not cell["payout_count"]:
                    continue
                terms.append({"label": f"{bucket_label}・{labels[cell['key']]}", "bucket": bucket_label,
                              "count": cell["payout_count"],
                              "of": cell["count"] if cell["payout_count"] < cell["count"] else None, "suffix": suffix,
                              "amount": cell["payout"], "estimated": cell["payout_estimated"]})
        count = sum(term["count"] for term in terms)
        amount = sum((term["amount"] for term in terms), ZERO)
        count_gap, amount_gap = row["pending"] - count, row["expected"] - amount
        if not show_amounts:
            amount_gap = ZERO
            terms = [{**term, "amount": None, "estimated": False} for term in terms]
        channels.append({**row, "card_terms": terms, "matches": not count_gap and not amount_gap,
                         "gap": {"count": abs(count_gap), "count_more": count_gap > 0,
                                 "amount": abs(amount_gap), "amount_more": amount_gap > 0}})
    return {**reconciliation, "channels": channels, "matches": all(row["matches"] for row in channels)}


# 待收合計依付款方式拆開（T-296）：列名、順序同卡片內四列；每一列的組成依卡片順序（T-295 依時間）。
PAYMENT_ROW_LABELS = {"cash": "現金未結清", "card": "刷卡未結清", "installment": "分期待撥款", "platform": "平台待撥款"}
CARD_BUCKETS = (("before_delivery", "未交車・尾款待收"), ("awaiting_payout", "已交車待撥款"), ("unsettled", "交車後未結清"))


def _outstanding_by_payment(split, reconciliation, flags):
    """待收合計依付款方式拆成四列（T-296，使用者 2026-11-23）：每張單只有一種付款方式、只落在一格，
    所以同一種付款方式三格相加就是這一列，四列加總＝待收合計（張數、金額）。金額口徑不變：
    每格的客人應收＋撥款（交車後未結清那格的撥款另記在 payout，這裡加回來）。分期、平台列附對帳頁的撥款待入帳。"""
    show = flags["operations"]
    channels = {row["key"]: row for row in (reconciliation or {}).get("channels", [])}
    rows = []
    for key, _label in PAYMENT_CATEGORIES:
        cells = [(bucket, label, next(cell for cell in split[bucket] if cell["key"] == key))
                 for bucket, label in CARD_BUCKETS]
        customer = sum((cell["customer"] for _b, _l, cell in cells), ZERO)
        payout = sum((cell["payout"] for _b, _l, cell in cells), ZERO)
        terms = [{"label": label, "count": cell["count"],
                  "amount": cell["amount"] + (cell["payout"] if bucket == "unsettled" else ZERO),
                  "payout": cell["payout"] if bucket == "unsettled" else ZERO,
                  "payout_estimated": cell["payout_estimated"],
                  "estimated": cell["estimated"] or (bucket == "unsettled" and cell["payout_estimated"])}
                 for bucket, label, cell in cells if cell["count"]]
        row = {"key": key, "label": PAYMENT_ROW_LABELS[key], "count": sum(cell["count"] for _b, _l, cell in cells),
               "amount": customer + payout, "customer": customer, "payout": payout,
               "estimated": any(cell["estimated"] or cell["payout_estimated"] for _b, _l, cell in cells),
               "payout_estimated": any(cell["payout_estimated"] for _b, _l, cell in cells),
               "terms": terms, "recon": channels.get(key),
               "url": _url("order_list", {"risk": "outstanding", "pay": key}) if flags["links"]["order_list"] else ""}
        row["parts"] = bool(row["payout"] and row["customer"])
        if not show:
            row.update({"amount": None, "customer": None, "payout": None, "estimated": False, "parts": False,
                        "terms": [{**term, "amount": None, "payout": None, "estimated": False} for term in terms]})
        rows.append(row)
    return rows


def _without_links(aside):
    return {**aside, "items": [{**item, "url": ""} for item in aside["items"]]} if aside else aside


def for_viewer(data, flags):
    """依權限組成畫面用的內容；沒有權限的區塊不放進 context，HTML 也就不會出現。"""
    pulse = dict(data["pulse"])
    trend = dict(data["trend"])
    trend["series"] = OrderedDict(data["trend"]["series"])
    if not flags["profit"]:
        pulse.pop("profit")
        trend["series"].pop("profit_total")
        trend.pop("negative_profit_months")
    if not flags["operations"]:
        pulse.pop("received")
    reconciliation = (_reconciliation_terms(data["reconciliation"], data["money"]["split"], flags["operations"])
                      if flags["reconciliation"] else None)
    attention_items = _attention_items(data, flags, reconciliation)
    attention, clear = _attention_split(attention_items)
    attention_groups = _attention_groups(attention_items)
    view = {
        "generated_at": data["generated_at"], "period": data["period"], "periods": PERIODS,
        "windows": data["windows"], "pulse": pulse, "trend": trend, "mix": data["mix"], "movers": data["movers"],
        "non_performance_aside": data["non_performance_aside"],
        "attention": attention, "attention_clear": clear,
        "attention_groups": attention_groups, "attention_columns": _attention_columns(attention_groups),
        "links": flags["links"], "flags": flags,
    }
    money = dict(data["money"])
    money["outstanding_terms"] = _outstanding_terms(money, flags["operations"])
    if not flags["operations"]:
        for key in ("outstanding_amount", "unsettled_amount", "unsettled_payout_amount", "before_delivery_amount",
                    "awaiting_payout_amount", "dealer_credit", "dealer_credit_total", "dealer_credit_orders"):
            money.pop(key)
        money["aging"] = [{**bucket, "amount": None} for bucket in money["aging"]]
    hidden = {} if flags["operations"] else {"amount": None, "payout": None, "customer": None}
    money["split"] = OrderedDict(
        (bucket, [{**row, **hidden, "url": _url("order_list", row["params"]) if flags["links"]["order_list"] else ""}
                  for row in rows])
        for bucket, rows in data["money"]["split"].items())
    view["money"] = money
    if flags["reconciliation"]:
        view["reconciliation"] = reconciliation
    money["by_payment"] = _outstanding_by_payment(data["money"]["split"], view.get("reconciliation"), flags)
    if flags["dealer_payouts"]:
        view["payouts"] = data["payouts"]
        view["volume_bonus"] = data["volume_bonus"]
    if flags["dashboard"]:
        view.update({"flow": data["flow"], "stock": data["stock"]})
    # 已領牌和領牌台數一樣人人可看；未領牌與訂單流程同一批單，跟著訂單流程的權限（dashboard）。
    energy = {**data["energy"], "show_pending": flags["dashboard"]}
    if not flags["dashboard"]:
        energy.update({"pending": None, "rows": [{**row, "pending": None, "stages": []} for row in energy["rows"]]})
    view["energy"] = energy
    health = {}
    if flags["dashboard"]:
        health["fee_variances"] = data["fee_variances"]
    if flags["profit"]:
        health["profit_pending"] = data["pulse"]["profit"]["pending"]
    view["health"] = health
    if flags["incentives"]:
        view["campaigns"] = data["campaigns"]
    has_previous = data["windows"]["previous"] is not None
    labels = _comparison_labels(data["period"], data["windows"])
    for key, unit in (("count", "台"), ("sales", "元"), ("profit", "元"), ("new_orders", "張")):
        if key in pulse:
            pulse[key] = {**pulse[key], "chips": _chips(pulse[key], unit, has_previous, labels)}
    if not flags["links"]["order_list"]:
        pulse["new_orders"].pop("url", None)
        # 沒有全部訂單權限：副標與「怎麼算」只留文字，不給連結（T-320）。
        for key in ("count", "sales", "profit", "new_orders"):
            if key in pulse:
                pulse[key] = {**pulse[key], "url": "", "pending_url": "", "aside": _without_links(pulse[key]["aside"]),
                              "how": {**pulse[key]["how"], "links": []}}
        view["non_performance_aside"] = _without_links(view["non_performance_aside"])
        energy["rows"] = [{**row, "registered_aside": [{**kind, "url": ""} for kind in row["registered_aside"]]}
                          for row in energy["rows"]]
        if "flow" in view:
            view["flow"] = {**view["flow"], "stages": [{**stage, "aside": [{**kind, "url": ""} for kind in stage["aside"]]}
                                                       for stage in view["flow"]["stages"]]}
    view["headline"] = _headline(view, has_previous, len(attention), labels)
    view.update(_live_scope(data))
    return view


def _live_scope(data):
    """C-05（T-430）：需要處理、訂單流程、錢、貨、台數獎金、原廠獎勵都是今天的即時數字，不跟期間切換。
    各區標題旁放同一句標籤；期間不是本月時，「需要處理」最上面多一行提醒。只改顯示，不改數字。"""
    today = data["today"]
    day = f"{today.month}/{today.day}"
    notice = None
    if data["period"] == "last_month":
        start = data["windows"]["current"][0]
        notice = {"lead": f"你在看 {start.year} 年 {start.month} 月。",
                  "body": f"上面四張卡是 {start.month} 月的數字；以下標「今天 {day} 的即時數字」的區塊是今天的狀況，"
                          f"不是 {start.month} 月底的數字。"}
    elif data["period"] == "ytd":
        notice = {"lead": f"你在看今年至今（{data['windows']['label']}）。",
                  "body": f"上面四張卡是這段期間的數字；以下標「今天 {day} 的即時數字」的區塊是今天的狀況，不跟期間切換。"}
    return {"live_scope": f"今天 {day} 的即時數字・不跟期間切換", "period_notice": notice}


def home_summary(view):
    """首頁「本月至今」摘要（T-402 C-08）：直接取營運總表 for_viewer 的結果，不另算。
    成交額只給有財務彙總（operations）權限的帳號；需要處理的前三項與總表同順序，連結沿用各項的權限判斷。"""
    pulse = view["pulse"]

    def previous_chip(metric):
        # T-430 C-18：用固定鍵找，不靠中文字（「上月」時說法不同）；沒有鍵的舊格式才看字。
        def is_previous(chip):
            return chip["key"] == "previous" if "key" in chip else chip.get("label") == COMPARISON_LABELS["previous"]

        return next((chip for chip in metric.get("chips", []) if is_previous(chip)), None)

    attention = view["attention"]
    return {
        "windows": view["windows"], "generated_at": view["generated_at"],
        "count": {"value": pulse["count"]["value"], "chip": previous_chip(pulse["count"])},
        "sales": ({"value": pulse["sales"]["value"], "chip": previous_chip(pulse["sales"])}
                  if view["flags"]["operations"] else None),
        "attention": {"count": len(attention), "red": sum(1 for item in attention if item["severity"] == "red"),
                      "top": attention[:3]},
    }
