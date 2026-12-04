"""報表明細白名單；不輸出證件、地址、電話、帳號或原始 JSON。"""
from django.core.paginator import Paginator
from django.db.models import F, Q, Case, When, Value, BooleanField, CharField, DecimalField, OuterRef, Subquery, Sum
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Coalesce, NullIf, Trim


# 明細欄位到查詢的固定白名單；不能把讀者輸入直接傳入 order_by。
RECORD_SORTS = {
    'established_on': 'established_on',
    'number': 'number', 'registration_date': 'registration_date', 'source': 'source__name',
    'legacy_source_name': 'record_sort_source', 'model_number': 'record_sort_model',
    'identifier': 'record_sort_identifier', 'energy': 'vehicle_model__energy_type',
    'color': 'color__name', 'owner_name': 'owner_name', 'subsidy': 'subsidy_type',
    'payment_confirmed': 'record_sort_confirmed', 'total_received': 'record_sort_received',
    'historical_received_price': 'legacy_snapshot__historical_received_price',
    'legacy_sales_source': 'record_source_classification',
    'legacy_energy': 'record_energy_classification',
    'legacy_gift_card': 'record_sort_gift_card',
    'legacy_platform_gift': 'record_sort_platform_gift',
    'legacy_premium': 'record_sort_premium',
    'legacy_notes': 'record_sort_notes',
    'legacy_dealer': 'report_dealer_label',
    'plate_number': 'final_plate_number',
    'commission_recipient': 'record_sort_recipient',
    'dealer_bonus': 'report_saved_bonus',
    'dealer_commission': 'operations__dealer_commission_expense',
    'sex': 'record_sex', 'age_group': 'record_age_group',
}


RECORD_COLUMNS = {
    "established_on": "訂單成立日期",
    "number": "訂單編號", "registration_date": "領牌日期", "source": "目前銷售通路",
    "legacy_source_name": "售出車行", "model_number": "車型／型號", "identifier": "引擎／車身號碼",
    "energy": "能源別", "color": "車色", "owner_name": "車主姓名", "subsidy": "補助方案",
    "payment_confirmed": "收款狀態", "total_received": "DMIS 已確認實收",
    "historical_received_price": "收款價",
    "legacy_gift_card": "歷史公司禮券／匯款",
    "legacy_platform_gift": "歷史平台贈品",
    "legacy_premium": "歷史公司贈品",
    "legacy_notes": "歷史訂單備註（admin）",
    "legacy_sales_source": "銷售來源", "legacy_energy": "油車／電車分類",
    "legacy_dealer": "售出車行",
    "commission_recipient": "台數與傭金歸屬車行", "plate_number": "車牌號碼",
    "dealer_commission": "DMIS 車行傭金支出",
    "dealer_bonus": "DMIS 已分配台數獎金",
    "sex": "性別（修正分類）", "age_group": "年齡層（修正分類）",
}
DEFAULT_RECORD_COLUMNS = ["registration_date", "source", "model_number", "energy", "color", "owner_name", "payment_confirmed", "total_received"]
RECORD_NOTE = "明細依 DMIS 目前訂單與收款紀錄顯示；歷史車行、收款價、禮券與贈品保留匯入來源值，不代表目前實收、已結清或獎勵已發放。原始未填寫、欄位未提供與實際零值分開呈現；新訂單的歷史欄標為非歷史匯入。不輸出證件、聯絡資訊或原始資料中的帳號密碼。"


# T-418 D（使用者 12-04 選 D-A）：內建報表頁（閱讀版型）的畫面與明細 CSV 不顯示這四欄；資料庫欄位、資料與報表設定都保留。
READER_HIDDEN_RECORD_COLUMNS = ("historical_received_price", "legacy_gift_card", "legacy_platform_gift", "legacy_premium")
# 內建報表的口徑說明短版：拿掉提到收款價、禮券與贈品的部分（這幾欄已不顯示）；自訂報表照用 RECORD_NOTE。
READER_RECORD_NOTE = "明細依 DMIS 目前訂單與收款紀錄顯示；歷史車行保留匯入來源值。原始未填寫、欄位未提供與實際零值分開呈現；新訂單的歷史欄標為非歷史匯入。不輸出證件、聯絡資訊或原始資料中的帳號密碼。"


def visible_record_columns(config):
    columns = config.get('records_columns', DEFAULT_RECORD_COLUMNS)
    if config.get('reader_layout', 'standard') == 'standard':
        return columns
    return [key for key in columns if key != 'total_received' and key not in READER_HIDDEN_RECORD_COLUMNS]


def record_note(config):
    return RECORD_NOTE if config.get('reader_layout', 'standard') == 'standard' else READER_RECORD_NOTE


# T-418 G（使用者 12-04 選 G-B）：不調欄序，桌機表格排版凍結畫面上的前幾欄；自訂報表與大數據分組不凍結。
RECORD_FREEZE_COLUMNS = {"electric_overview": 5, "gasoline_overview": 5, "sales_overview": 4, "platform_overview": 4,
                         "dealer_overview": 4, "count_overview": 4}


# T-407（使用者 12-03）：報表中心內建報表頁的明細表「車型／型號」改成「車種／型號」——第一行車種名稱、下一行小字型號，
# 並一定有「車號」欄（放在領牌日期右邊）。
# 只換畫面：CSV 匯出、側邊明細與報表設計器的欄位清單仍用 RECORD_COLUMNS 與 record_cells，內容不變。
SCREEN_RECORD_COLUMNS = {"model_family": "車種／型號", "plate": "車號"}
SCREEN_RECORD_SORTS = {"model_family": "record_sort_family", "plate": "record_sort_plate"}
SCREEN_REPLACES = {"model_number": "model_family", "plate_number": "plate"}


def record_sort_choices():
    labels = {**RECORD_COLUMNS, **SCREEN_RECORD_COLUMNS}
    return [(prefix + key, labels[key]) for key in [*RECORD_SORTS, *SCREEN_RECORD_SORTS] for prefix in ('', '-')]


def screen_record_columns(config, columns):
    """內建報表頁（閱讀版型）才換；一般自訂報表的明細照設計器勾的欄位。"""
    if config.get("reader_layout", "standard") == "standard":
        return list(columns)
    screen = [SCREEN_REPLACES.get(key, key) for key in columns]
    if "plate" not in screen:
        screen.insert(screen.index("registration_date") + 1 if "registration_date" in screen else 0, "plate")
    return screen


def screen_cell_value(order, key):
    if key == "model_family":
        from .tree_filter import family_name
        # 匯入時沒對上主檔的歷史單掛「歷史資料」佔位車型，車型名稱就是原始型號文字；空白才退回匯入文字。
        legacy = getattr(order, "legacy_snapshot", None)
        raw = legacy.import_row.mapped_data.get("model_number") if legacy else ""
        return (family_name(order.vehicle_model) or "").strip() or str(raw or "").strip() or "未填寫"
    return (order.final_plate_number or "").strip() or "—"


def screen_model_number(order, name, number=None):
    """車種／型號欄下一行的小字：與 CSV 同一個型號值（匯入單是原始型號文字）；和第一行相同或空白就不重複顯示。
    number：呼叫端已用 record_cells 取過型號值時直接帶入，不再整列重算（T-410 側邊清單）。"""
    number = str((record_cells(order, ["model_number"])[0]["value"] if number is None else number) or "").strip()
    return "" if number in ("", "未填寫") or number.casefold() == name.casefold() else number


def selling_dealer_expression():
    from .source_compatibility import imported_text
    return Coalesce(NullIf(Trim(Case(
        When(legacy_snapshot__isnull=False, then=imported_text('dealer_name_raw')),
        default=F('source__name'), output_field=CharField())), Value('')), Value('馭盛'))


def record_queryset(config, filters):
    from .engine import base_query
    from .source_compatibility import sales_source_query, sales_source_expression, source_model_query, source_energy_expression, source_dealer_query
    queryset = base_query(config, filters)
    columns = visible_record_columns(config)
    if "dealer_bonus" in columns:
        from .financial_query import with_saved_bonus
        queryset = with_saved_bonus(queryset)
    for dimension in ("sex", "age_group"):
        if dimension in columns:
            from .demographics import demographic_query
            queryset = demographic_query(queryset, dimension, "record_" + dimension)
    if "legacy_sales_source" in columns:
        queryset = sales_source_query(queryset).annotate(record_source_classification=sales_source_expression())
    if "legacy_energy" in columns:
        queryset = source_model_query(queryset).annotate(record_energy_classification=source_energy_expression())
    if "legacy_dealer" in columns:
        queryset = source_dealer_query(queryset)
    sort_key = filters.get('records_sort', '')
    sort_name = sort_key.removeprefix('-')
    if sort_name in screen_record_columns(config, columns) and sort_name in SCREEN_RECORD_SORTS:
        # T-407：畫面的車種、車號欄；CSV 也照這個順序匯出（內容不變）。
        if sort_name == 'model_family':
            queryset = queryset.annotate(record_sort_family=Coalesce(NullIf(Trim(F('vehicle_model__family__name')), Value('')), Trim(F('vehicle_model__name')), output_field=CharField()))
        else:
            queryset = queryset.annotate(record_sort_plate=NullIf(Trim(F('final_plate_number')), Value('')))
        expression = F(SCREEN_RECORD_SORTS[sort_name])
        ordering = expression.desc(nulls_last=True) if sort_key.startswith('-') else expression.asc(nulls_first=True)
    elif sort_name in columns and sort_name in RECORD_SORTS:
        text = CharField()
        if sort_name == 'total_received':
            from sales.models import PaymentRecord
            money = DecimalField(max_digits=16, decimal_places=2)
            received = PaymentRecord.objects.filter(order_id=OuterRef('pk'), confirmed=True).values('order_id').annotate(total=Sum('received_amount')).values('total')
            queryset = queryset.annotate(record_sort_received=Case(When(operations__isnull=True, then=Value(None, output_field=money)), default=Coalesce(Subquery(received, output_field=money), Value(0, output_field=money)), output_field=money))
        if sort_name == 'payment_confirmed':
            # 與明細顯示同一口徑：Excel 匯入的歷史單排在「已收清」（T-276）。
            from sales.services.payment_summary import settled_history_q
            queryset = queryset.annotate(record_sort_confirmed=Case(
                When(operations__isnull=True, then=Value(None, output_field=BooleanField())),
                When(settled_history_q(), then=Value(True)), default=F('operations__payment_confirmed'),
                output_field=BooleanField()))
        if sort_name in ('legacy_source_name', 'model_number'):
            legacy_text = KeyTextTransform('dealer_name_raw' if sort_name == 'legacy_source_name' else 'model_number', 'legacy_snapshot__import_row__mapped_data')
            fallback = Value('非歷史匯入') if sort_name == 'legacy_source_name' else Coalesce(NullIf(F('vehicle_model__model_number'), Value('')), F('vehicle_model__name'))
            queryset = queryset.annotate(**{RECORD_SORTS[sort_name]: Case(When(legacy_snapshot__isnull=False, then=legacy_text), default=fallback, output_field=text)})
            if sort_name == 'legacy_source_name':
                queryset = queryset.annotate(record_sort_source=selling_dealer_expression())
        if sort_name == 'identifier':
            queryset = queryset.annotate(record_sort_identifier=Coalesce(NullIf(F('allocated_vehicle__engine_number'), Value('')), NullIf(F('allocated_vehicle__frame_number'), Value('')), NullIf(F('legacy_snapshot__vehicle_identifier'), Value('')), Value('尚未填寫'), output_field=text))
        if sort_name == 'commission_recipient':
            queryset = queryset.annotate(record_sort_recipient=Case(When(commission_recipient__isnull=False, then=F('commission_recipient__name')), When(source_type='dealer', source__isnull=False, then=F('source__name')), default=Value('未歸屬車行'), output_field=text))
        raw_keys = {'legacy_gift_card':'公司禮卷、匯款', 'legacy_platform_gift':'平台贈品', 'legacy_premium':'其他', 'legacy_notes':'備註'}
        if sort_name in raw_keys:
            raw_key = raw_keys[sort_name]
            raw_path = 'legacy_snapshot__import_row__raw_data__' + raw_key
            raw_value = KeyTextTransform(raw_key, 'legacy_snapshot__import_row__raw_data')
            queryset = queryset.annotate(record_sort_trimmed=Trim(raw_value))
            queryset = queryset.annotate(**{RECORD_SORTS[sort_name]: Case(
                When(legacy_snapshot__isnull=True, then=Value('非歷史匯入')),
                When(**{raw_path + '__isnull':True}, then=Value('原始欄位未提供')),
                When(Q(**{raw_path:None}) | Q(record_sort_trimmed=''), then=Value('原始未填寫')),
                default=F('record_sort_trimmed'), output_field=text)})
        expression = F(RECORD_SORTS[sort_name])
        ordering = expression.desc(nulls_last=True) if sort_key.startswith('-') else expression.asc(nulls_first=True)
    else:
        ordering = F(config['date_basis']).desc(nulls_first=True)
    return queryset.select_related(
        "source", "commission_recipient", "vehicle_model__family", "color", "allocated_vehicle", "legacy_snapshot__import_row", "operations",
    ).prefetch_related("payment_records").order_by(ordering, "-pk")


def record_cells(order, columns, basis=None):
    from sales.services.payment_summary import is_settled_history
    legacy = getattr(order, "legacy_snapshot", None)
    operations = getattr(order, "operations", None)
    mapped = legacy.import_row.mapped_data if legacy else {}
    raw = legacy.import_row.raw_data if legacy else {}
    def original_text(key):
        if not legacy:
            return "非歷史匯入"
        if key not in raw:
            return "原始欄位未提供"
        return "原始未填寫" if raw[key] in (None, "") else str(raw[key]).strip() or "原始未填寫"
    vehicle = order.allocated_vehicle
    identifier = (vehicle.engine_number or vehicle.frame_number) if vehicle else ""
    values = {
        "established_on": order.established_on.strftime("%Y/%m/%d") if order.established_on else "待補領牌日",
        "number": order.number,
        # 未按「確認完成」的是預計日，標「預計」（T-172 A′）。
        "registration_date": ((order.registration_date.strftime("%Y/%m/%d") if order.registration_completed_at
                               else f'預計 {order.registration_date:%Y/%m/%d}') if order.registration_date
                              # T-432 C-22：依領牌日的報表寫「未領牌」，其他照舊。
                              else "未領牌" if basis == "registration_date" else "日期未填寫"),
        "source": order.source.name if order.source else "本店／未指定",
        "legacy_source_name": str((mapped.get("dealer_name_raw") if legacy else order.source.name if order.source else '') or '').strip() or '馭盛',
        "model_number": mapped.get("model_number") if legacy else order.vehicle_model.model_number or order.vehicle_model.name,
        "identifier": identifier or (legacy.vehicle_identifier if legacy else "") or "尚未填寫",
        "energy": order.vehicle_model.get_energy_type_display(), "color": order.color.label, "owner_name": order.owner_name,
        "subsidy": order.subsidy_type or "未填寫",
        # Excel 匯入的歷史單一律算已收清（T-276），不論存檔時的收款確認。
        # T-407 C-04（使用者 12-03 選 A）：用詞同訂單頁「收入與支出」的收款狀態；CSV 一起改。
        "payment_confirmed": ("已收清" if operations.payment_confirmed or is_settled_history(order) else "未收清") if operations else "待補收支資料",
        "total_received": str(operations.total_received) if operations else "待補收支資料",
        "historical_received_price": str(legacy.historical_received_price) if legacy else "非歷史匯入",
        "legacy_gift_card": original_text("公司禮卷、匯款"),
        "legacy_platform_gift": original_text("平台贈品"),
        # 原 Looker Premium 對應舊 Excel「其他」，992 筆逐列核對一致（2 筆僅邊界空白）。
        "legacy_premium": original_text("其他"),
        "legacy_notes": original_text('備註'),
        "legacy_sales_source": getattr(order, "record_source_classification", "待核對"),
        "legacy_energy": getattr(order, "record_energy_classification", "待核對"),
        "legacy_dealer": getattr(order, "report_dealer_label", "待核對"),
        "commission_recipient": order.commission_recipient.name if order.commission_recipient else order.source.name if order.source_type == "dealer" and order.source else "未歸屬車行",
        "plate_number": order.final_plate_number or "尚未填寫",
        "dealer_commission": str(operations.dealer_commission_expense) if operations else "待補收支資料",
        "dealer_bonus": str(getattr(order, "report_saved_bonus", 0)) if operations else "待補收支資料",
        "sex": getattr(order, "record_sex", "待核對"), "age_group": getattr(order, "record_age_group", "待核對"),
    }
    if legacy and ("收款價" not in raw or raw["收款價"] in (None, "")):
        values["historical_received_price"] = original_text("收款價")
    return [{"key": key, "label": RECORD_COLUMNS[key], "value": values[key] if values[key] is not None else "未填寫"} for key in columns]


def record_context(config, filters, page_number=1):
    if config.get("records_mode") == "population":
        from .population_table import population_context
        return population_context(config, filters, page_number)
    from .reader_layouts import display_header, record_extra_columns
    columns = screen_record_columns(config, visible_record_columns(config))
    extra = record_extra_columns(config, columns)
    # T-373：先只取當頁的 pk（排序與篩選同 record_queryset，LIMIT 子查詢），再用 select_related 抓這幾筆；
    # 避免資料庫把整個範圍連同 7 張關聯表的寬欄位一起排序後才取 10 筆。查詢次數不變（筆數、當頁、付款紀錄）。
    queryset = record_queryset(config, filters)
    page = Paginator(queryset.prefetch_related(None).values_list("pk", flat=True), config.get("records_page_size", 10)).get_page(page_number)
    page.object_list = list(queryset.filter(pk__in=page.object_list))
    from .views import filter_query
    sort = filters.get('records_sort', '')
    headers = []
    labels = {**RECORD_COLUMNS, **SCREEN_RECORD_COLUMNS}
    freeze = min(RECORD_FREEZE_COLUMNS.get(config.get("reader_layout"), 0), len(columns))
    frozen = {key: index for index, key in enumerate(columns[:freeze])}
    for key in columns:
        headers.append({'extra': key in extra, 'label': display_header(config, labels[key]), 'query': filter_query({**filters, 'records_sort': key if sort == '-' + key else '-' + key}),
                        'sortable': key in RECORD_SORTS or key in SCREEN_RECORD_SORTS, 'direction': 'descending' if sort == '-' + key else 'ascending' if sort == key else 'none',
                        'frozen': frozen.get(key), 'frozen_edge': frozen.get(key) == freeze - 1})
    data_columns = [key for key in columns if key in RECORD_COLUMNS]

    def cells(order):
        data = {cell["key"]: cell for cell in record_cells(order, data_columns, config.get("date_basis"))}
        row = [{**(data.get(key) or {"key": key, "label": labels[key], "value": screen_cell_value(order, key)}),
                "label": display_header(config, labels[key]), "extra": key in extra,
                "frozen": frozen.get(key), "frozen_edge": frozen.get(key) == freeze - 1} for key in columns]
        for cell in row:
            if cell["key"] == "model_family":
                cell["sub"] = screen_model_number(order, cell["value"])
        return row
    return {"records_page": page, "records_headers": [display_header(config, labels[key]) for key in columns], "records_sort_headers": headers,
            "records_rows": [{"pk": order.pk, "cells": cells(order)} for order in page], "records_note": record_note(config),
            "records_extra_count": len(extra), "records_freeze": freeze}
