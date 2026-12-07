"""營運指標、查單與舊匯出共用的明細條件。"""
from django.core.exceptions import SuspiciousOperation
from django.db.models import Case, DateField, F, Q, When
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone
from django.utils.dateparse import parse_date
from datetime import timedelta

from sales.models import SalesOrder, VehicleModel, registration_confirmed_q
from .sales_metrics import CANCELLED_STATUSES, PAYMENT_CATEGORIES, filter_payment_risk, payment_category_q

FILTER_KEYS = ("risk", "date_basis", "date_from", "date_to", "brand", "energy_type", "payment_status", "registered", "business_only", "include_cancelled", "attention", "drafts", "pay", "txn", "src",
               "source_type", "energy_group", "pay_type", "vehicle_model", "aging", "profit")

# 營運總表下鑽用的交易類型範圍（T-320）：代交車、中獎車不計業績，主數字只算其他交易類型（performance），
# 副標各自連到這兩類；張數要和卡片相同。網址參數 txn，沒帶時不影響。
NON_PERFORMANCE = tuple(SalesOrder.NON_PERFORMANCE_TRANSACTION_TYPES)
# 中古車不計台數（T-443）：performance 範圍（營運總表台數、人員業績、賣速）再排除中古車；網址參數名稱不變。
NON_UNIT = tuple(SalesOrder.NON_UNIT_TRANSACTION_TYPES)
TRANSACTION_SCOPES = {
    "performance": ("計入台數的訂單（不含代交車、中獎車、中古車）", ~Q(transaction_type__in=NON_UNIT)),
    "non_performance": ("代交車、中獎車（不計業績）", Q(transaction_type__in=NON_PERFORMANCE)),
    "proxy_delivery": ("代交車", Q(transaction_type=SalesOrder.TransactionType.PROXY_DELIVERY)),
    "prize": ("中獎車", Q(transaction_type=SalesOrder.TransactionType.PRIZE)),
    "used": ("中古車（不計台數）", Q(transaction_type=SalesOrder.TransactionType.USED)),
}


def performance_orders(rows):
    """計入台數的訂單：排除代交車、中獎車（T-320）與中古車（T-443）。營運總表台數、銷售速度、人員業績共用。"""
    return rows.exclude(transaction_type__in=NON_UNIT)


def plate_fee_variance_q():
    """牌險差異：0 < 牌險費 < 試算合計（T-168，使用者 2026-11-13 選 A）。

    填 0（不向客人收）與收得比試算高（照通路價收）都不算。全部訂單 attention=fees 與訂單頁「牌險差異」卡共用。
    配件贈送強制險時門檻改用「試算合計－強制險」（T-309，使用者 2026-11-24）。
    """
    from .compulsory_gift import compulsory_gift_q

    gifted = compulsory_gift_q()
    below = (Q(~gifted, plate_insurance_fee__lt=F("registration_calculated_total"))
             | Q(gifted, plate_insurance_fee__lt=F("registration_calculated_total") - F("compulsory_insurance_fee")))
    return Q(below, registration_calculated_total__gt=0, plate_insurance_fee__gt=0)


def new_order_date():
    """新成立訂單的歸屬日（T-271，使用者 2026-11-21 選 A）：口徑只寫在 BUSINESS_RULES「營運總表顯示門檻」。

    實際領牌日（已確認）早於成立日的補登單用領牌日，其他用成立日；只算查詢，不改 established_on。
    """
    return Case(When(registration_confirmed_q() & Q(registration_date__lt=F("established_on")), then=F("registration_date")),
                default=F("established_on"), output_field=DateField())


def new_orders_between(rows, start, end):
    """營運總表「新成立訂單」：歸屬日落在期間內、排除取消／退款。"""
    return (rows.exclude(status__in=CANCELLED_STATUSES).alias(new_order_on=new_order_date())
            .filter(new_order_on__range=(start, end)))


def fee_variance_orders(rows):
    # 牌險差異只看已確認領牌的單；確認前的試算會隨預計日變動（T-172 A′）。
    return (rows.filter(plate_fee_variance_q(), registration_confirmed_q())
        .exclude(status__in=CANCELLED_STATUSES)
        .exclude(registration_fee_variance_confirmed_calculated_total=F("registration_calculated_total"),
                 registration_fee_variance_confirmed_actual_total=F("plate_insurance_fee")))


# T-363 營運總表側邊明細補的條件（全部訂單同樣吃，「開完整頁」才帶得過去）：
# 結構變化三個維度（通路、能源、付款）、車型貢獻（車型名稱＋期間）、帳齡區間（交車日起）、淨利待補。
SOURCE_TYPES = {"store": "本店", "dealer": "車行", "platform": "網路平台"}
ENERGY_GROUPS = {"gas": "油車", "electric": "電動（含輕型、微型）"}
PAY_TYPES = {"cash": "現金／刷卡", "installment": "分期"}
PROFIT_FILTERS = {"pending": "淨利待補成本或核對"}


def parse_aging(value):
    """帳齡區間 aging=低-高（含），高可省略＝以上；例：0-7、8-30、31-。格式不對回 None。"""
    low, sep, high = str(value or "").partition("-")
    if not sep or not low.isdigit() or (high and not high.isdigit()):
        return None
    low, high = int(low), int(high) if high else None
    return None if high is not None and high < low else (low, high)


def aging_label(value):
    bounds = parse_aging(value)
    if bounds is None:
        return ""
    from .operations_cockpit import RECEIVABLE_AGE_BUCKETS
    for low, high, label in RECEIVABLE_AGE_BUCKETS:
        if (low, high) == bounds:
            return label
    low, high = bounds
    return f"{low} 天以上" if high is None else f"{low}–{high} 天"


def filter_delivered_age(rows, value, today=None):
    """交車日（沒有交車日用領牌完成日）起算的天數落在區間內；和營運總表「交車後未結清・帳齡」同口徑。"""
    bounds = parse_aging(value)
    if bounds is None:
        return rows
    today = today or timezone.localdate()
    low, high = bounds
    rows = rows.alias(delivered_on=TruncDate(Coalesce("delivered_at", "registration_completed_at")))
    rows = rows.filter(delivered_on__lte=today - timedelta(days=low))
    if high is not None:
        rows = rows.filter(delivered_on__gte=today - timedelta(days=high))
    return rows


def profit_pending_orders(rows):
    """淨利待補：成本或核對沒補齊、不計入淨利合計的單（同 summarize_sales 的 profit_ready 反面）。"""
    pending = [order.pk for order in rows.select_related("operations", "legacy_snapshot")
               if not (getattr(order, "operations", None) and order.operations.profit_is_ready)]
    return rows.filter(pk__in=pending)


# T-430 C-09（使用者 2026-12-04）：狀態下拉分組、站名和營運總表一致（待配車／待領牌／待交車）。只改顯示，不改 Status.choices。
# 「進行中」和全部訂單的「進行中」頁籤同口徑（order_tabs.tab_filter("open")，含待配車）。
IN_PROGRESS_LABEL = "進行中（待配車＋待領牌＋待交車）"
_STATUS_TEXT = dict(SalesOrder.Status.choices)
STATUS_OPTION_GROUPS = (
    ("流程", (("in_progress", IN_PROGRESS_LABEL), ("allocation_pending", "待配車"), ("allocated", "待領牌"),
              ("delivery_pending", "待交車"))),
    ("結果", tuple((key, _STATUS_TEXT[key]) for key in ("completed", "cancel_refund_pending", "cancelled", "exception_closed"))),
    ("其他", (("urgent", "需要優先處理"), ("deletion_pending", "刪除確認中"))),
)
# 舊狀態（正式站目前 0 張）：有單才放進「其他」。
LEGACY_STATUSES = ("delivered_docs_pending", "draft")
# 舊網址照用：registration_pending 和「待領牌」是同一批單，下拉直接選「待領牌」。
STATUS_ALIASES = {"registration_pending": "allocated"}
STATUS_FILTER_LABELS = {
    **_STATUS_TEXT, **{key: label for _group, rows in STATUS_OPTION_GROUPS for key, label in rows},
    "registration_pending": "待領牌", "unregistered": "未領牌（待配車＋待領牌）",
}
# 不在下拉裡的值（從營運總表等處帶入），選單裡放一個臨時項，看得出現在套用的條件。
STATUS_CARRIED_LABELS = {"unregistered": "未領牌（待配車＋待領牌，從營運總表帶入）"}


def status_filter_label(status):
    return STATUS_FILTER_LABELS.get(status, status)


def status_select(selected, legacy_present=()):
    """狀態下拉的內容：分組選項＋（必要時）一個臨時項。legacy_present 是目前有單的舊狀態。"""
    selected = STATUS_ALIASES.get(selected, selected or "")
    groups = [{"label": label, "options": list(rows)} for label, rows in STATUS_OPTION_GROUPS]
    groups[-1]["options"] += [(key, _STATUS_TEXT[key]) for key in LEGACY_STATUSES if key in legacy_present]
    values = {value for group in groups for value, _label in group["options"]}
    for group in groups:
        group["options"] = [{"value": value, "label": label, "selected": value == selected}
                            for value, label in group["options"]]
    extra = None
    if selected and selected not in values:
        extra = {"value": selected, "label": STATUS_CARRIED_LABELS.get(selected) or status_filter_label(selected)}
    return {"groups": groups, "extra": extra}


def filter_order_analysis(rows, params, *, business_default=False):
    status = params.get("status")
    groups = {
        "registration_pending": ["allocated"],
        # T-363 營運總表「油電領牌」未領牌＝待配車＋待領牌（同訂單流程兩站）。
        "unregistered": ["allocation_pending", "allocated"],
        "urgent": ["cancel_refund_pending", "delivered_docs_pending"],
    }
    if status == "deletion_pending":
        rows = rows.filter(deletion_requested_at__isnull=False)
    elif status in groups:
        rows = rows.filter(status__in=groups[status])
    elif status == "in_progress":
        from sales.services.order_tabs import tab_filter   # T-430 C-09：和「進行中」頁籤同口徑（含待配車）
        rows = rows.filter(tab_filter("open"))
    elif status:
        rows = rows.filter(status=status)
    # 車行／平台（T-323）：只比對訂單來源；沒選時不加條件。
    from .order_source_filter import PARAM as SOURCE_PARAM, filter_by_source
    rows = filter_by_source(rows, params.get(SOURCE_PARAM))
    rows = filter_payment_risk(rows, params.get("risk", ""))
    if params.get("txn") in TRANSACTION_SCOPES:
        rows = rows.filter(TRANSACTION_SCOPES[params["txn"]][1])
    if params.get("pay") in dict(PAYMENT_CATEGORIES):
        # 營運總表款項依付款方式拆列（T-275 第 9 項）：沒帶 pay 時不影響。
        rows = rows.filter(payment_category_q(params["pay"]))
    # 品牌（T-384）：多選，比對訂單車型主檔的品牌名稱（匯入單也有車型）；母品牌、子品牌各自一項，選母品牌不帶入子品牌。
    from .order_brand_filter import filter_by_brand
    rows = filter_by_brand(rows, params.get("brand"))
    if params.get("energy_type") in {v for v, _ in VehicleModel.EnergyType.choices}:
        rows = rows.filter(vehicle_model__energy_type=params["energy_type"])
    if params.get("payment_status") in ("confirmed", "pending"):
        # Excel 匯入的歷史單一律算已收款（T-276），不論存檔時的收款確認。
        from .payment_summary import settled_history_q
        confirmed = Q(operations__payment_confirmed=True) | settled_history_q()
        if params["payment_status"] == "confirmed":
            rows = rows.filter(confirmed)
        else:
            # 與「風險：未收」同口徑：已取消類的單沒有待收款（使用者 2026-11-06，T-113）。
            rows = rows.exclude(confirmed).exclude(status__in=CANCELLED_STATUSES)
    # 領牌（T-233，使用者 2026-11-18）：沿用 registration_confirmed_q，按過確認完成且有領牌日才算已領牌；
    # 只填預計日的單算未領牌。日期起訖依實際領牌日期，所以「未領牌」加日期範圍不會有結果。
    if params.get("registered") == "yes":
        rows = rows.filter(registration_confirmed_q())
    elif params.get("registered") == "no":
        rows = rows.exclude(registration_confirmed_q())
    field = {"order": "order_date", "established": "established_on", "delivery": "delivered_at__date",
             "new_order": "new_order_on"}.get(params.get("date_basis"), "registration_date")
    if field == "new_order_on":
        rows = rows.alias(new_order_on=new_order_date())
    dates = {}
    for key, lookup in (("date_from", "gte"), ("date_to", "lte")):
        if params.get(key):
            try:
                value = parse_date(params[key])
            except ValueError:
                value = None
            if value is None:
                raise SuspiciousOperation("日期格式不正確，請使用 YYYY-MM-DD。")
            dates[key] = value
            rows = rows.filter(**{f"{field}__{lookup}": value})
            if field == "registration_date":
                # 依領牌日篩選只算已確認領牌；預計日不算（T-172 A′）。
                rows = rows.filter(registration_confirmed_q())
    if len(dates) == 2 and dates["date_from"] > dates["date_to"]:
        raise SuspiciousOperation("開始日期不能晚於結束日期。")
    if (business_default or params.get("business_only") == "1") and params.get("include_cancelled") != "1" and params.get("risk") != "refund":
        rows = rows.exclude(status__in=CANCELLED_STATUSES)
    if params.get("source_type") in SOURCE_TYPES:
        rows = rows.filter(source_type=params["source_type"])
    if params.get("energy_group") == "gas":
        rows = rows.filter(vehicle_model__energy_type=VehicleModel.EnergyType.GAS)
    elif params.get("energy_group") == "electric":
        rows = rows.exclude(vehicle_model__energy_type=VehicleModel.EnergyType.GAS)
    if params.get("pay_type") == "installment":
        rows = rows.filter(payment_type=SalesOrder.PaymentType.INSTALLMENT)
    elif params.get("pay_type") == "cash":
        rows = rows.exclude(payment_type=SalesOrder.PaymentType.INSTALLMENT)
    if params.get("vehicle_model", "").strip():
        rows = rows.filter(vehicle_model__name=params["vehicle_model"].strip())
    if params.get("aging"):
        rows = filter_delivered_age(rows, params["aging"])
    if params.get("profit") == "pending":
        rows = profit_pending_orders(rows)
    if params.get("attention") == "fees":
        rows = fee_variance_orders(rows)
    elif params.get("attention") == "dealer":
        from .business_days import build_dealer_reminders
        rows = rows.filter(pk__in={item["order"].pk for item in build_dealer_reminders() if item["is_due"]})
    elif params.get("attention") == "stuck":
        # 營運總表「流程卡關訂單」（T-275）：四站各自超過門檻的單一起列，判斷與卡片共用 is_stuck。
        from .operations_cockpit import stuck_order_ids
        rows = rows.filter(pk__in=stuck_order_ids())
    elif params.get("attention") == "subsidy":
        # 營運總表「補助未申請」（T-402 B-01）：判斷與卡片共用 subsidy_pending_orders。
        from .operations_cockpit import subsidy_pending_orders
        rows = subsidy_pending_orders(rows)
    return rows


# T-233（使用者 2026-11-18）：全部訂單畫面只留日期起訖、能源別、收款確認；以下四項不在畫面上，
# 但營運總表等連結帶來的網址參數照舊有效，篩選表單以隱藏欄位帶著走，並在已套用條件列顯示名稱。
# 預設值（實際領牌日期、包含取消／退款）不算條件。
HIDDEN_FILTERS = {
    "date_basis": ("日期依據", {"established": "訂單成立日期", "order": "訂單版本日期", "delivery": "實際交付日期",
                               "new_order": "訂單成立日期（補登依領牌日）"}),
    "risk": ("收款風險", {"outstanding": "待收款", "unconfirmed": "已有收款待確認", "refund": "取消待退款",
                         "overpaid": "溢收待退", "stale_allocation": "配車保留逾期",
                         "unsettled_delivered": "交車後未結清", "before_delivery": "未交車・尾款待收",
                         "awaiting_payout": "已交車待撥款"}),
    "pay": ("付款方式", dict(PAYMENT_CATEGORIES)),
    "attention": ("作業提醒", {"dealer": "車行尾款到期", "fees": "牌險金額差異待確認", "stuck": "流程卡關",
                                   "subsidy": "補助未申請"}),
    "business_only": ("成交範圍", {"1": "排除取消／退款"}),
    "txn": ("交易類型", {key: label for key, (label, _q) in TRANSACTION_SCOPES.items()}),
    "source_type": ("通路", SOURCE_TYPES),
    "energy_group": ("能源", ENERGY_GROUPS),
    "pay_type": ("付款", PAY_TYPES),
    "profit": ("淨利", PROFIT_FILTERS),
}


def analysis_filter_context(params):
    from .order_brand_filter import PARAM as BRAND_PARAM, parse_tokens as parse_brands
    from .order_source_filter import PARAM as SOURCE_PARAM, parse_tokens
    selected = [(key, params[key]) for key in FILTER_KEYS if params.get(key)
                and (key != SOURCE_PARAM or parse_tokens(params[key])) and (key != BRAND_PARAM or parse_brands(params[key]))]
    hidden = [(key, params[key], f"{name}「{values[params[key]]}」")
              for key, (name, values) in HIDDEN_FILTERS.items() if params.get(key) in values]
    # 車型、帳齡區間的值不是固定清單（T-363）：有值就顯示並帶著走。
    if params.get("vehicle_model", "").strip():
        hidden.append(("vehicle_model", params["vehicle_model"].strip(), f"車型「{params['vehicle_model'].strip()}」"))
    if aging_label(params.get("aging")):
        hidden.append(("aging", params["aging"], f"帳齡「{aging_label(params['aging'])}」"))
    return {"analysis_filters": selected, "has_analysis_filters": bool(selected), "hidden_filters": hidden,
            "energy_types": VehicleModel.EnergyType.choices}
