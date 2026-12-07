"""白名單彙總查詢。禁止任意 ORM 路徑、SQL 與 Python eval。"""
import ast
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext

from django.core.exceptions import ValidationError
from django.db.models import Avg, Case, Count, DateField, F, IntegerField, Q, Sum, Value, When
from django.db.models.functions import TruncMonth, TruncYear

from sales.models import SalesOrder, SalesSource, VehicleModel, VehicleModelFamily, registration_confirmed_q
from .source_compatibility import SOURCE_CLASSIFICATIONS, MODEL_PRESENCE, model_presence_query, motor_type_expression, source_model_query, sales_source_expression, sales_source_query
from .source_compatibility import SOURCE_ENERGIES, source_energy_expression, source_dealer_query
from .records import RECORD_COLUMNS, DEFAULT_RECORD_COLUMNS
from .demographics import AGE_DIMENSIONS, AGE_GROUP_COLORS, DEMOGRAPHIC_DIMENSIONS, age_sort_key, demographic_query
from .combined_dimensions import (UNFILLED_FINANCE, family_color_expression, family_color_labels, family_color_sort_key,
                                  finance_company_expression, finance_company_labels)
from .reader_layouts import READER_LAYOUTS
from .cache import shared


DIMENSIONS = {
    "month": "月份", "brand": "品牌", "model": "車型", "energy": "能源別",
    "source": "原銷售車行／通路", "recipient": "台數與傭金歸屬車行",
    "year": "年份", "day": "日期", "family": "機種", "source_type": "來源類型", "color": "車色",
    "legacy_motor_type": "舊報表車種分類（比對用）",
    "legacy_sales_source": "銷售來源",
    "legacy_model": "原型號文字（比對用）",
    "legacy_energy": "油車／電車分類",
    "legacy_dealer": "原報表車行／平台名稱（比對用）",
}
DIMENSIONS.update(DEMOGRAPHIC_DIMENSIONS)
# T-268／T-269：只新增鍵，既有維度與已存報表不變。
DIMENSIONS.update({"family_color": "車型＋顏色", "finance_company": "分期公司"})
# T-443：交易類型維度（一般新車、中古車交易、代交車…），只新增鍵。
DIMENSIONS["transaction_type"] = "交易類型"
# 依分類本身的順序排列（「分類順序」排序與細分系列的名稱排序用）；其餘維度照原本的鍵值／名稱排序。
KEY_SORTERS = {**{key: age_sort_key for key in AGE_DIMENSIONS}, "family_color": family_color_sort_key}

# T-189：車行／平台名稱維度依報表＋圖卡固定的銷售來源顯示「車行」「平台」或「車行／平台」；鍵值與篩選參數不變。
SCOPED_DEALER_LABELS = {frozenset({"車行"}): "車行", frozenset({"網路平台"}): "平台"}
NEUTRAL_DEALER_LABEL = "車行／平台"
# T-418：圖卡副標與圖表 CSV 欄名拿掉「舊報表／原／（比對用）」；只改顯示名稱，DIMENSIONS、鍵值與已存報表不變。
DISPLAY_DIMENSION_LABELS = {"legacy_motor_type": "車種分類", "legacy_model": "型號"}


def display_dimension(dimension, config=None, card=None):
    """畫面與圖表 CSV 共用的維度名稱；legacy_dealer 依固定條件改名，其餘先看 DISPLAY_DIMENSION_LABELS。"""
    if dimension != "legacy_dealer":
        return DISPLAY_DIMENSION_LABELS.get(dimension) or DIMENSIONS.get(dimension, "")
    fixed = None
    for scope in ((config or {}).get("fixed_filters") or {}, (card or {}).get("fixed_filters") or {}):
        if scope.get("legacy_source"):
            values = set(scope["legacy_source"])
            fixed = values if fixed is None else fixed & values
    return SCOPED_DEALER_LABELS.get(frozenset(fixed or ()), NEUTRAL_DEALER_LABEL)
METRICS = {"count": "訂單台數", "sale_total": "訂單車價合計", "average_price": "平均訂單車價", "formula": "自訂試算"}
METRICS["dealer_commission"] = "DMIS 車行傭金支出"
METRICS["dealer_bonus"] = "DMIS 已分配台數獎金"
CHARTS = {"bar": "長條圖", "line": "折線圖", "donut": "圓環占比圖", "table": "資料表", "score": "指標卡"}
CHARTS["stacked"] = "堆疊長條圖"
DATE_DIMENSIONS = ("year", "month", "day")
NAVIGATION_GROUPS = {"sales": "銷售統計", "analysis": "大數據分析", "custom": "自訂報表"}
# 平均訂單車價不算代交車、中獎車（T-320）：這兩類沒有車價，算進去會拉低平均；台數、車價合計照列。
# 中古車（T-443）也不算：平均車價只看新車，分子、分母同一批單。
AGGREGATES = {"count": Count("pk"), "sale_total": Sum("vehicle_price"),
              "average_price": Avg("vehicle_price", filter=~Q(transaction_type__in=SalesOrder.NON_UNIT_TRANSACTION_TYPES))}
EXCLUDED_STATUSES = ["draft", "cancel_refund_pending", "cancelled", "exception_closed"]
MAX_GROUPS = 200
# T-182：圖表色引用 app.css 的 --chart-s1～s8／--chart-other（淺深色自動切換）；同一分類在每頁固定同色，與 report-interactions.js 的對應一致。
PALETTE = [f"var(--chart-s{index})" for index in range(1, 9)]
OTHER_COLOR = "var(--chart-other)"
FIXED_COLOR_SLOTS = {"車行": 0, "馭盛": 1, "網路平台": 2, "店內員工": 3, "展場": 4, "代交車": 6,
                     "白牌電車": 0, "速克達": 1, "綠牌電車": 2, "擋車": 3, "微型電車": 4, "男性": 0, "女性": 1}
# 不在 8 色調色盤內的固定色（T-320）。色差用 CIEDE2000 比過：代交車用第 7 色（藍綠），和既有五類最小色差 20
# （既有五類彼此最小 22）；第 6 色紫和「車行」藍只有 8–11、第 8 色棕和「馭盛」橘只有 12–15，都會撞色，
# 所以中獎車另用 --chart-prize（淺色橄欖、深色萊姆，和其他類別最小色差 28–29）。
# 中古車（T-443）另用 --chart-used（淺色酒紅、深色淺玫瑰，和其他類別最小色差 26–30）。
FIXED_COLOR_VARS = {"中獎車": "var(--chart-prize)", "中古車": "var(--chart-used)"}
NEUTRAL_LABELS = {"公司或其他", "其他", "生日未填", "生日異常", "未填寫或格式錯誤"}


def dimension_color(dimension, raw, index):
    if dimension == 'legacy_motor_type':
        from .classification import published_snapshot
        category = next((c for c in published_snapshot()[0]['categories'] if c['name'] == raw), None)
        if category:
            return category['color']
    if dimension in AGE_DIMENSIONS and raw in AGE_GROUP_COLORS:
        return AGE_GROUP_COLORS[raw]
    if dimension in ("legacy_sales_source", "legacy_motor_type", "sex", "legacy_sex", "age_group"):
        if raw in NEUTRAL_LABELS:
            return OTHER_COLOR
        if fixed_color(raw):
            return fixed_color(raw)
    return PALETTE[index % len(PALETTE)]


def fixed_color(label):
    """分類的固定色（每頁同色）；沒有固定色回空字串。"""
    if label in FIXED_COLOR_VARS:
        return FIXED_COLOR_VARS[label]
    return PALETTE[FIXED_COLOR_SLOTS[label]] if label in FIXED_COLOR_SLOTS else ""


SCOPE_LOOKUPS = {"brand": "vehicle_model__brand", "energy": "vehicle_model__energy_type", "payment_type": "payment_type",
                 "source_type": "source_type", "source": "source_id", "model": "vehicle_model_id", "legacy_source": "report_legacy_source"}
# 設計器依此順序列條件；銷售來源（T-183）取代來源類型的位置，來源類型只為舊設定保留。
SCOPE_LABELS = {"brand": "品牌", "energy": "能源別", "payment_type": "付款方式", "legacy_source": "銷售來源", "source_type": "來源類型", "source": "車行／平台", "model": "指定車型"}
SCOPE_LOOKUPS["model_presence"] = "report_model_presence"
SCOPE_LABELS["model_presence"] = "型號完整性"
SCOPE_LOOKUPS["legacy_energy"] = "report_legacy_energy"
SCOPE_LABELS["legacy_energy"] = "油車／電車分類"
MODEL_TEXT_SCOPES = {
    "model_exact": "原型號完整符合（每行一項）",
    "model_prefix": "原型號開頭符合（每行一項）",
    "model_contains": "原型號包含文字（每行一項）",
    "model_exclude": "排除完整原型號（每行一項）",
}
SCOPE_LOOKUPS.update({key: "report_source_model" for key in MODEL_TEXT_SCOPES})
SCOPE_LABELS.update(MODEL_TEXT_SCOPES)
SCOPE_LOOKUPS["age_scope"] = "report_age_scope"
SCOPE_LABELS["age_scope"] = "年齡範圍（保留未知資料）"
# T-443：固定條件可限定交易類型（例如只看新車，和平均訂單車價比同一批單）。
SCOPE_LOOKUPS["transaction_type"] = "transaction_type"
SCOPE_LABELS["transaction_type"] = "交易類型"


def validate_scope(scope):
    if not isinstance(scope, dict) or set(scope) - SCOPE_LOOKUPS.keys():
        raise ValidationError("固定條件包含不支援的欄位。")
    for key, values in scope.items():
        if not isinstance(values, list) or len(values) > 200:
            raise ValidationError("每個固定條件最多選擇 200 項。")
        for value in values:
            if not isinstance(value, str) or not value or len(value) > 100:
                raise ValidationError("固定條件格式不正確。")
            if key in ("model", "source") and (not value.isascii() or not value.isdigit() or not 0 < int(value) <= 9223372036854775807):
                raise ValidationError("固定條件的資料編號不正確。")
            choices = (dict(VehicleModel.EnergyType.choices) if key == "energy" else dict(SalesOrder.SourceType.choices) if key == "source_type"
                       else dict(SalesOrder.PaymentType.choices) if key == "payment_type"
                       else dict(SalesOrder.TransactionType.choices) if key == "transaction_type" else None)
            if choices is not None and value not in choices:
                raise ValidationError("固定條件的分類不正確。")
            if key == "legacy_source" and value not in SOURCE_CLASSIFICATIONS:
                raise ValidationError("原報表來源分類不正確。")
            if key == "model_presence" and value not in MODEL_PRESENCE:
                raise ValidationError("原型號完整性條件不正確。")
            if key == "legacy_energy" and value not in SOURCE_ENERGIES:
                raise ValidationError("油車／電車分類不正確。")
            if key == "age_scope" and value != "adult_or_unknown":
                raise ValidationError("年齡範圍不正確。")


def scope_labels(scope):
    """顯示已保存條件；主檔已刪除時保留 ID 提醒，不默默放寬範圍。"""
    validate_scope(scope)
    items = []
    for key, values in scope.items():
        if not values:
            continue
        labels = {}
        if key == "energy":
            labels = dict(VehicleModel.EnergyType.choices)
        elif key == "source_type":
            labels = dict(SalesOrder.SourceType.choices)
        elif key == "payment_type":
            labels = dict(SalesOrder.PaymentType.choices)
        elif key == "transaction_type":
            labels = dict(SalesOrder.TransactionType.choices)
        elif key == "model_presence":
            labels = MODEL_PRESENCE
        elif key == "age_scope":
            labels = {"adult_or_unknown": "20 歲以上；另列生日未填、生日異常及公司或其他"}
        elif key == "source":
            labels = {str(pk): name for pk, name in SalesSource.objects.filter(pk__in=values).values_list("pk", "name")}
        elif key == "model":
            labels = {str(model.pk): str(model) for model in VehicleModel.objects.filter(pk__in=values)}
        items.append(f"{SCOPE_LABELS[key]}：" + "、".join(labels.get(value, f"已移除項目 #{value}" if key in ("model", "source") else value) for value in values))
    return items


def formula_tree(expression):
    if not isinstance(expression, str) or not expression.strip() or len(expression) > 200:
        raise ValidationError("公式請輸入 1–200 字。")
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError, RecursionError):
        raise ValidationError("公式格式錯誤，請檢查括號與運算符號。")
    nodes = list(ast.walk(tree))
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Add, ast.Sub, ast.Mult, ast.Div,
               ast.UAdd, ast.USub, ast.Name, ast.Load, ast.Constant)
    if len(nodes) > 60 or any(not isinstance(node, allowed) for node in nodes):
        raise ValidationError("公式只允許指標、數字、括號及 + − * /，不可呼叫程式或函數。")
    for node in nodes:
        if isinstance(node, ast.Name) and node.id not in AGGREGATES:
            raise ValidationError("可用指標只有 count、sale_total、average_price。")
        if isinstance(node, ast.Constant):
            if type(node.value) not in (int, float) or not Decimal(str(node.value)).is_finite() or abs(node.value) > 10**12:
                raise ValidationError("公式數字超出允許範圍。")
    return tree.body


def calculate(expression, metrics):
    tree = formula_tree(expression)

    def visit(node):
        if isinstance(node, ast.Constant):
            return Decimal(str(node.value))
        if isinstance(node, ast.Name):
            return Decimal(str(metrics[node.id] or 0))
        if isinstance(node, ast.UnaryOp):
            result = visit(node.operand)
            return -result if isinstance(node.op, ast.USub) else result
        left, right = visit(node.left), visit(node.right)
        if isinstance(node.op, ast.Add):
            result = left + right
        elif isinstance(node.op, ast.Sub):
            result = left - right
        elif isinstance(node.op, ast.Mult):
            result = left * right
        else:
            if right == 0:
                raise ZeroDivisionError
            result = left / right
        if not result.is_finite() or abs(result) > Decimal("1e30"):
            raise InvalidOperation
        return result

    try:
        with localcontext() as context:
            context.prec = 28
            return visit(tree)
    except (ZeroDivisionError, InvalidOperation):
        return None


def validate_config(config):
    required = {"title", "description", "audience", "date_basis", "cards"}
    if not isinstance(config, dict) or not required <= set(config) or set(config) - required - {"reader_layout", "navigation_group", "page_order", "fixed_filters", "include_undated", "include_records", "records_columns", "records_page_size", "records_mode"}:
        raise ValidationError("報表設定格式不正確。")
    if config.get("reader_layout", "standard") not in READER_LAYOUTS:
        raise ValidationError("閱讀版型不正確。")
    if type(config.get("include_undated", False)) is not bool:
        raise ValidationError("未領牌資料設定不正確。")
    if type(config.get("include_records", False)) is not bool:
        raise ValidationError("明細表設定不正確。")
    columns = config.get("records_columns", DEFAULT_RECORD_COLUMNS)
    if not isinstance(columns, list) or any(not isinstance(key, str) or key not in RECORD_COLUMNS for key in columns) or len(set(columns)) != len(columns):
        raise ValidationError("明細欄位不正確。")
    if config.get("include_records") and not columns and config.get("records_mode") != "population":
        raise ValidationError("請至少選擇一個明細欄位。")
    if type(config.get("records_page_size", 10)) is not int or config.get("records_page_size", 10) not in (10, 25, 50, 100):
        raise ValidationError("明細每頁筆數須為 10、25、50 或 100。")
    if config.get("records_mode", "orders") not in ("orders", "population"):
        raise ValidationError("明細表模式不正確。")
    if config.get("records_mode") == "population" and config["audience"] != "admin":
        raise ValidationError("人口分組附表僅供 admin 核對，不開放其他帳號。")
    if 'legacy_notes' in columns and config['audience'] != 'admin':
        raise ValidationError('歷史訂單備註僅供 admin 核對。')
    validate_scope(config.get("fixed_filters", {}))
    if config.get("navigation_group", "custom") not in NAVIGATION_GROUPS:
        raise ValidationError("報表導覽分類不正確。")
    if type(config.get("page_order", 0)) is not int or not 0 <= config.get("page_order", 0) <= 999:
        raise ValidationError("頁面順序須為 0–999。")
    for key, maximum in (("title", 100), ("description", 1000)):
        if not isinstance(config[key], str) or len(config[key]) > maximum:
            raise ValidationError("報表名稱或說明過長。")
    if not config["title"].strip():
        raise ValidationError("請填寫報表名稱。")
    if config["audience"] not in ("admin", "team") or config["date_basis"] not in ("registration_date", "order_date", "established_on"):
        raise ValidationError("請選擇有效的查看對象與日期依據。")
    if not isinstance(config["cards"], list) or not (0 if config.get("include_records") else 1) <= len(config["cards"]) <= 8:
        raise ValidationError("每份報表最多 8 張圖表；沒有圖表時請啟用明細表。")
    for card in config["cards"]:
        card_fields = {"title", "dimension", "metric", "chart", "formula", "limit", "sort"}
        if not isinstance(card, dict) or not card_fields <= set(card) or set(card) - card_fields - {"fixed_filters", "series", "series_limit", "series_other", "series_sort", "additional_metrics", "width", "height", "font_size", "title_align", "palette", "show_legend", "show_tooltip", "cross_filter", "per_model"}:
            raise ValidationError("圖表格式不正確。")
        if type(card.get("per_model", False)) is not bool:
            raise ValidationError("依車型展開設定不正確。")
        if card.get("per_model") and config.get("navigation_group") != "analysis":
            raise ValidationError("「依勾選車型各一張圖」只用於大數據分析群組。")
        if card.get("per_model") and len(config["cards"]) != 1:
            raise ValidationError("「依勾選車型各一張圖」只能用在只有一張圖的報表。")
        if type(card.get("font_size", 0)) is not int or card.get("font_size", 0) not in (0, 16, 18, 20, 24):
            raise ValidationError("圖表字級不正確。")
        for option, allowed in {"title_align": ("", "left", "center", "right"), "palette": ("", "accessible"), "show_legend": ("", "hide"), "show_tooltip": ("", "hide"), "cross_filter": ("", "off")}.items():
            if card.get(option, "") not in allowed:
                raise ValidationError("圖表樣式或互動設定不正確。")
        if type(card.get("width", 6)) is not int or card.get("width", 6) not in (6, 12):
            raise ValidationError("圖表寬度須為半寬或全寬。")
        if "height" in card and (type(card["height"]) is not int or not 320 <= card["height"] <= 1200):
            raise ValidationError("圖表高度須為 320–1200 像素。")
        if type(card.get("series_limit", 200)) is not int or not 1 <= card.get("series_limit", 200) <= 200:
            raise ValidationError("細分系列上限須為 1–200。")
        if type(card.get("series_other", False)) is not bool:
            raise ValidationError("其他系列設定不正確。")
        if card.get("series_sort", "value") not in ("value", "key", "key_desc"):
            raise ValidationError("系列排序不正確。")
        if card.get("series", "") not in ("", *DIMENSIONS):
            raise ValidationError("細分系列不正確。")
        extra = card.get("additional_metrics", [])
        if not isinstance(extra, list) or len(extra) > 4 or any(not isinstance(key, str) or key not in METRICS or key == "formula" for key in extra) or len(set(extra)) != len(extra) or card["metric"] in extra:
            raise ValidationError("附加指標須互不重複，最多 4 項，且不能重複主要指標或使用試算公式。")
        if (extra or card["metric"] == "dealer_bonus") and card["chart"] != "table":
            raise ValidationError("附加指標及已分配台數獎金目前請使用資料表。")
        if card["chart"] == "table" and (extra or card.get("series")) and (card["metric"] == "formula" or card.get("series") == card["dimension"]):
            raise ValidationError("多欄彙總表請選不同的分類，且不使用自訂試算。")
        if card["chart"] == "stacked" and (not card.get("series") or card["series"] == card["dimension"] or card["metric"] not in ("count", "sale_total")):
            raise ValidationError("堆疊圖請選不同的分類與細分系列，指標限訂單台數或非負車價合計。")
        validate_scope(card.get("fixed_filters", {}))
        if not isinstance(card["title"], str) or not 1 <= len(card["title"].strip()) <= 100:
            raise ValidationError("每張圖表請填寫 1–100 字的標題。")
        if card["dimension"] not in DIMENSIONS or card["metric"] not in METRICS or card["chart"] not in CHARTS:
            raise ValidationError("圖表使用了不支援的欄位或圖型。")
        if type(card["limit"]) is not int or not 1 <= card["limit"] <= MAX_GROUPS or card["sort"] not in ("key", "key_desc", "value"):
            raise ValidationError("顯示筆數須為 1–200，並選擇有效排序。")
        if not isinstance(card["formula"], str) or len(card["formula"]) > 200:
            raise ValidationError("公式過長。")
        if card["metric"] == "formula":
            formula_tree(card["formula"])
        if card["chart"] == "donut" and card["metric"] not in ("count", "sale_total"):
            raise ValidationError("圓環占比請使用訂單台數或車價合計；平均與自訂試算不能相加計算占比。")
    return config


def base_query(config, filters, card=None):
    queryset = SalesOrder.objects.exclude(status__in=EXCLUDED_STATUSES)
    if filters.get("empty_months") or filters.get("empty_legacy_source") or filters.get("empty_legacy_dealer") or filters.get("empty_model"):
        queryset = queryset.none()
    if (card or {}).get("vehicle_model"):
        # 依車型展開的圖卡（T-151）：展開時才加上，不存進報表設定。T-228 起是同一車種的車型主檔清單。
        vehicle_models = card["vehicle_model"]
        queryset = queryset.filter(vehicle_model_id__in=vehicle_models if isinstance(vehicle_models, (list, tuple))
                                   else [vehicle_models])
    scopes = (config.get("fixed_filters", {}), (card or {}).get("fixed_filters", {}))
    for scope in scopes:
        validate_scope(scope)
    if any(any(scope.get(key) for key in MODEL_TEXT_SCOPES) for scope in scopes):
        queryset = source_model_query(queryset)
    if any(isinstance(scope, dict) and scope.get("model_presence") for scope in scopes):
        queryset = model_presence_query(queryset)
    if filters.get("legacy_energy") or any(isinstance(scope, dict) and scope.get("legacy_energy") for scope in scopes):
        queryset = source_model_query(queryset).annotate(report_legacy_energy=source_energy_expression())
    if filters.get("legacy_source") or any(isinstance(scope, dict) and scope.get("legacy_source") for scope in scopes):
        queryset = sales_source_query(queryset).annotate(report_legacy_source=sales_source_expression())
    if filters.get('legacy_dealer'):
        queryset = source_dealer_query(queryset).filter(report_dealer_label__in=filters['legacy_dealer'])
    # 各層皆取交集；讀者 GET 參數無法覆蓋發布版本的固定範圍。
    for scope in scopes:
        for key, values in scope.items():
            if values:
                if key in MODEL_TEXT_SCOPES:
                    if key == "model_exact":
                        queryset = queryset.filter(report_source_model__in=values)
                    elif key == "model_exclude":
                        queryset = queryset.exclude(report_source_model__in=values)
                    else:
                        condition = Q()
                        for value in values:
                            # 使用固定運算子與跳脫的文字，不接受任意 regex 或 ORM 路徑。
                            pattern = ("^" if key == "model_prefix" else "") + re.escape(value)
                            condition |= Q(report_source_model__regex=pattern)
                        queryset = queryset.filter(condition)
                    continue
                if key == "age_scope":
                    queryset = demographic_query(queryset, "age_group", "report_age_scope").exclude(report_age_scope="20歲以下")
                    continue
                queryset = queryset.filter(**{SCOPE_LOOKUPS[key] + "__in": values})
    basis = config["date_basis"]
    # 領牌日只算按過「確認完成」的；確認前填的是預計日，視同尚未領牌（T-172 A′）。
    if basis == "registration_date" and (
        not config.get("include_undated", False) or filters.get("start") or filters.get("end") or filters.get("months")
    ):
        queryset = queryset.filter(registration_confirmed_q())
    for key, lookup in (("start", f"{basis}__gte"), ("end", f"{basis}__lte")):
        if filters.get(key):
            queryset = queryset.filter(**{lookup: filters[key]})
    for key, lookup in (("brand", "vehicle_model__brand"), ("energy", "vehicle_model__energy_type"),
                        ("source", "source_id"), ("source_type", "source_type"), ("legacy_source", "report_legacy_source"),
                        ("legacy_energy", "report_legacy_energy"), ("model", "vehicle_model_id"),
                        ("transaction_type", "transaction_type")):
        selected = filters.get(key)
        if selected:
            queryset = queryset.filter(**{lookup + "__in": selected if isinstance(selected, (list, tuple)) else [selected]})
    if filters.get("months"):
        months = Q()
        for month in filters["months"]:
            first = date.fromisoformat(month + "-01")
            interval = {basis + "__gte": first}
            if first != date(9999, 12, 1):
                interval[basis + "__lt"] = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
            months |= Q(**interval)
        queryset = queryset.filter(months)
    from .cross_filter import selections
    # 每個選取以不含 focus 的發布範圍下鑽，避免遞迴與讀者覆蓋固定條件。
    for selected in selections(filters.get("focus")):
        if selected["card"] >= len(config["cards"]):
            raise ValidationError("選取圖表已不存在，請清除選取後再試。")
        selection_filters = {key: value for key, value in filters.items() if key != "focus" and not key.startswith("_")}
        selection_filters["grain"] = selected["grain"]
        groups = selected["group"] if isinstance(selected["group"], list) else [selected["group"]]
        alternatives = Q()
        for group in groups:
            selected_card = config["cards"][selected["card"]]
            # 人口分析選的是性別／車色；各目標圖仍保留自己的車型條件。
            # 不把 FUN 的車型限制傳到 RUN 而讓其他三圖全部變零。
            if config.get('reader_layout') == 'analysis_overview' and selected_card['dimension'] in ('sex', 'color', 'age_group'):
                selected_card = {key: value for key, value in selected_card.items() if key != 'vehicle_model'}
                selected_card['fixed_filters'] = {}
            subset = drill_query(config, selected_card, selection_filters, group)
            alternatives |= Q(pk__in=subset.values("pk"))
        queryset = queryset.filter(alternatives)
    return queryset


def dimension_query(queryset, dimension, basis, alias="report_key"):
    if dimension in DEMOGRAPHIC_DIMENSIONS:
        return demographic_query(queryset, dimension, alias)
    if dimension == "legacy_dealer":
        return source_dealer_query(queryset).annotate(**{alias: F("report_dealer_label")})
    if dimension == "legacy_energy":
        return source_model_query(queryset).annotate(**{alias: source_energy_expression()})
    if dimension == "legacy_model":
        return source_model_query(queryset).annotate(**{alias: F("report_source_model")})
    if dimension == "legacy_motor_type":
        return source_model_query(queryset).annotate(**{alias: motor_type_expression()})
    if dimension == "legacy_sales_source":
        return sales_source_query(queryset).annotate(**{alias: sales_source_expression()})
    if dimension == "family_color":
        return queryset.annotate(**{alias: family_color_expression()})
    if dimension == "finance_company":
        return queryset.annotate(**{alias: finance_company_expression()})
    if dimension == "color":
        # 同一廣告色依年式分開的車色（「盧卡綠（UC125D）」）統計時合併成同一色（T-228）。
        from .colors import report_color_expression
        return queryset.annotate(**{alias: report_color_expression()})
    mapping = {
        "brand": "vehicle_model__brand", "model": "vehicle_model_id",
        "energy": "vehicle_model__energy_type", "source": "source_id",
        "family": "vehicle_model__family_id", "source_type": "source_type", "color": "color__name", "day": basis,
        "transaction_type": "transaction_type",
    }
    date_field = basis
    if basis == "registration_date":
        # 包含尚未領牌的單時，預計日不分到月份或日期，和未填一樣歸「未領牌」（T-172 A′）。
        date_field = Case(When(registration_confirmed_q(), then=F("registration_date")), default=Value(None),
                          output_field=DateField())
    if dimension == "month":
        expression = TruncMonth(date_field)
    elif dimension == "year":
        expression = TruncYear(date_field)
    elif dimension == "day" and basis == "registration_date":
        expression = date_field
    elif dimension == "recipient":
        expression = Case(
            When(commission_recipient__isnull=False, then=F("commission_recipient_id")),
            When(source_type="dealer", then=F("source_id")), default=Value(None), output_field=IntegerField(),
        )
    else:
        expression = F(mapping[dimension])
    return queryset.annotate(**{alias: expression})


# T-373：車種分類（legacy_motor_type）不再在 SQL 裡逐列跑每條規則的 CASE；SQL 只依「原型號文字＋主檔車型名」分組，
# 在 Python 用同一份規則（classification.Classifier）對應到分類後合併；下鑽改成「型號文字 IN 對應清單」。
# 設為 False 會走原本的 CASE（測試用來逐項比對新舊結果）。
CLASSIFY_IN_PYTHON = True
CLASSIFIED_DIMENSIONS = ("legacy_motor_type",)
# dealer_bonus 只出現在資料表（summary_table，T-377）：已保存分配的加總，可直接相加。
MERGEABLE_AGGREGATES = ("count", "sale_total", "dealer_commission", "financial_count", "dealer_bonus")


def classified_grouping(card, *dimensions):
    """這張圖的分組能不能改走「分組後在 Python 對應」：維度或系列是車種分類，且用到的指標都能直接相加。
    平均（average_price，含公式裡用到的）無法從各組平均合併成與資料庫逐位相同的值，維持原 CASE。"""
    if not CLASSIFY_IN_PYTHON or not CLASSIFIED_DIMENSIONS_SET.intersection(dimensions):
        return False
    if card["metric"] == "average_price":
        return False
    if card["metric"] == "formula":
        names = {node.id for node in ast.walk(formula_tree(card["formula"])) if isinstance(node, ast.Name)}
        return "average_price" not in names
    return True


CLASSIFIED_DIMENSIONS_SET = frozenset(CLASSIFIED_DIMENSIONS)


def classified_rows(queryset, fields, aggregates, basis):
    """fields：[(別名, 維度)]。等同 dimension_query(...).values(*別名).annotate(**aggregates)（不含排序），
    但車種分類的欄位在 SQL 只依原型號文字＋主檔車型名分組，再在 Python 對應分類並合併各組的加總與筆數。"""
    from .classification import classification_inputs, classifier
    queryset = classification_inputs(queryset)
    columns = []
    for alias, dimension in fields:
        if dimension not in CLASSIFIED_DIMENSIONS_SET:
            queryset = dimension_query(queryset, dimension, basis, alias)
            columns.append(alias)
    grouped = queryset.values(*columns, "report_source_model", "report_motor_master").annotate(
        **{name: aggregates[name] for name in MERGEABLE_AGGREGATES if name in aggregates}).order_by()
    classify = classifier()
    merged = {}
    for row in shared("classified", grouped, lambda: list(grouped)):
        category = classify(row.pop("report_source_model"), row.pop("report_motor_master"))
        key = tuple(category if dimension in CLASSIFIED_DIMENSIONS_SET else row[alias] for alias, dimension in fields)
        target = merged.get(key)
        if target is None:
            merged[key] = {**row, **{alias: value for (alias, _), value in zip(fields, key)}}
            continue
        for name, value in row.items():
            if name in MERGEABLE_AGGREGATES and value is not None:
                target[name] = value if target[name] is None else target[name] + value
    return list(merged.values())


def sql_ordered(rows, ordering):
    """依資料庫 ORDER BY 的規則在 Python 排序 classified_rows 合併後的列。
    ordering：[(欄位, 是否遞減, nulls_last 或 None＝資料庫預設)]。文字依資料庫定序（向資料庫取排名），
    NULL 位置依資料庫預設（PostgreSQL 視為最大、SQLite 視為最小），與原本 SQL 排序逐列一致。"""
    from django.db import connection
    larger_nulls = connection.vendor == "postgresql"
    for field, descending, nulls_last in reversed(ordering):
        values = {row[field] for row in rows if row[field] is not None}
        texts = {value for value in values if isinstance(value, str)}
        # 同一欄混有文字與非文字（SQLite 的 JSON 數字型號，T-377）時整欄都向資料庫取名次；PostgreSQL 一律是文字。
        mixed = bool(texts) and len(texts) != len(values)
        ranked = values if mixed else texts
        rank = database_text_rank(tuple(sorted(ranked, key=lambda value: (isinstance(value, str), value)))) if ranked else {}
        if nulls_last is None:
            nulls_last = larger_nulls != descending
        null_group = 1 if nulls_last != descending else -1

        def sort_key(row, field=field, rank=rank, null_group=null_group, mixed=mixed):
            value = row[field]
            if value is None:
                return (null_group, 0)
            return (0, rank[value] if mixed or isinstance(value, str) else value)
        rows.sort(key=sort_key, reverse=descending)
    return rows


def database_text_rank(values):
    """文字在資料庫預設定序下的名次（與 ORDER BY 分類名稱相同的定序）。"""
    from django.db import connection
    memo = _TEXT_RANKS.setdefault(connection.vendor, {})
    if values not in memo:
        placeholders = ", ".join(["(%s)"] * len(values))
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT column1 FROM (VALUES {placeholders}) AS report_text_rank ORDER BY column1", list(values))
            memo[values] = {value: index for index, (value,) in enumerate(cursor.fetchall())}
        if len(memo) > 256:
            memo.pop(next(iter(memo)))
    return memo[values]


_TEXT_RANKS = {}


def effective_card(card, filters):
    """讀者的日期粒度只改變日期分類，不修改發布設定或非日期圖。"""
    grain = filters.get("_card_grain") or filters.get("grain")
    sort = filters.get("_card_sort")
    if sort:
        if sort not in ("key", "key_desc", "value", "value_asc"):
            raise ValidationError("圖表排序不正確。")
        card = {**card, "sort": sort}
    if grain and grain not in DATE_DIMENSIONS:
        raise ValidationError("日期粒度不正確。")
    if grain and card["dimension"] in DATE_DIMENSIONS:
        if card.get("series") == grain:
            raise ValidationError("日期粒度與細分系列相同，請改回依原設計。")
        return {**card, "dimension": grain}
    return card


def dimension_labels(dimension, keys, queryset=None):
    """queryset 只用在車色：標籤的色碼取自這個範圍內的訂單（T-231）；未給時用全部訂單。"""
    if dimension == "color":
        from .colors import report_color_labels
        return report_color_labels(queryset if queryset is not None else SalesOrder.objects.all(), keys)
    if dimension == "family_color":
        return family_color_labels(queryset if queryset is not None else SalesOrder.objects.all(), keys)
    if dimension == "finance_company":
        return finance_company_labels(keys)
    if dimension in ("source", "recipient"):
        return dict(SalesSource.objects.filter(pk__in=keys).values_list("pk", "name"))
    if dimension == "model":
        return {model.pk: f"{model.brand} / {model.name} / {model.model_year or '未填年式'} / {model.model_number}" for model in VehicleModel.objects.filter(pk__in=keys)}
    if dimension == "family":
        return {family.pk: str(family) for family in VehicleModelFamily.objects.filter(pk__in=keys)}
    if dimension == "energy":
        return dict(VehicleModel.EnergyType.choices)
    if dimension == "source_type":
        return dict(SalesOrder.SourceType.choices)
    if dimension == "transaction_type":
        return dict(SalesOrder.TransactionType.choices)
    return {}


def undated_label(basis):
    """沒有日期的那一組怎麼稱呼（T-432 C-22）：依領牌日的報表是還沒領牌的單，寫「未領牌」；依其他日期的照舊。"""
    return "未領牌" if basis == "registration_date" else "日期未填寫"


def dimension_label(dimension, raw, labels, basis=None):
    if raw is None or raw == "":
        return (undated_label(basis) if dimension in DATE_DIMENSIONS else "本店／未指定通路" if dimension == "source" else "未歸屬車行" if dimension == "recipient"
                else UNFILLED_FINANCE if dimension == "finance_company" else "未填寫")
    if dimension in DATE_DIMENSIONS:
        return raw.strftime({"year": "%Y", "month": "%Y/%m", "day": "%Y/%m/%d"}[dimension])
    return str(labels.get(raw, raw))


def encode_key(raw):
    if raw is None:
        return "__none__"
    if isinstance(raw, str):
        return "v:" + raw
    return raw.isoformat() if isinstance(raw, date) else str(raw)


def decode_key(dimension, key):
    if not isinstance(key, str) or len(key) > (402 if dimension == "family_color" else 202):
        raise ValueError
    if key == "__none__":
        return None
    if dimension in ("model", "family", "source", "recipient", "finance_company"):
        value = int(key)
        if not 0 < value <= 9223372036854775807:
            raise ValueError
        return value
    if dimension in DATE_DIMENSIONS:
        value = date.fromisoformat(key)
        if (dimension in ("month", "year") and value.day != 1) or (dimension == "year" and value.month != 1):
            raise ValueError
        return value
    if not key.startswith("v:"):
        raise ValueError
    return key[2:]


def format_value(value):
    if value is None:
        return "無法計算（除數為零或數值超限）"
    number = Decimal(str(value))
    return f"{number:,.0f}" if number == number.to_integral() else f"{number:,.2f}"


def numeric_text(value):
    """統一 SQLite／PostgreSQL Decimal 尾零，保留所有有效小數。"""
    if value is None:
        return None
    text = format(value, "f") if isinstance(value, Decimal) else str(value)
    return text.rstrip("0").rstrip(".") if "." in text else text


def group_limit(card, full_list=False):
    """T-245：時間類分類顯示篩選期間內全部期數；分類圖只在畫面取前 N 群，CSV（full_list）取完整清單。
    兩者上限都是 MAX_GROUPS。"""
    return MAX_GROUPS if full_list or card["dimension"] in DATE_DIMENSIONS else card["limit"]


def truncation_note(card, truncated, over_max, *, surface="圖表", unit="群"):
    """截斷提示；回傳空字串代表圖表已含全部群組。"""
    if not truncated:
        return ""
    if card["dimension"] in DATE_DIMENSIONS:
        unit = "期" if unit == "群" else unit
        coarser = {"day": "，或把日期層級改成按月或按年", "month": "，或把日期層級改成按年"}.get(card["dimension"], "")
        return (f"超過 {MAX_GROUPS} {unit}，{surface}與 CSV 只含排序後的前 {MAX_GROUPS} {unit}；"
                f"請縮小篩選期間{coarser}。上方彙總仍包含完整篩選範圍。")
    exported = f"CSV 含完整清單（上限 {MAX_GROUPS} {unit}，其餘未匯出）" if over_max else "CSV 含完整清單"
    return f"{surface}顯示前 {card['limit']} {unit}，{exported}；上方彙總包含完整篩選範圍。"


def card_result(config, card, filters, *, full_list=False):
    card = effective_card(card, filters)
    if card["chart"] == "table" and (card.get("series") or card.get("additional_metrics") or card["metric"] == "dealer_bonus"):
        from .summary_table import summary_result
        return summary_result(config, card, filters, full_list=full_list)
    queryset = base_query(config, filters, card)
    if card["chart"] in ("donut", "stacked") and card["metric"] == "sale_total" and queryset.filter(vehicle_price__lt=0).exists():
        raise ValidationError("篩選範圍包含負車價，不適合以圓環或堆疊占比呈現，請改用資料表。")
    metric = card["metric"]
    aggregates = dict(AGGREGATES)
    if metric == "dealer_commission":
        # OneToOne 收支資料不會倍增訂單；不可再 JOIN 獎金分配後重複加總。
        aggregates.update(dealer_commission=Sum("operations__dealer_commission_expense"),
                          financial_count=Count("operations__pk"))
    totals = shared(("totals", tuple(aggregates)), queryset, lambda: queryset.aggregate(**aggregates))

    def value_of(row):
        if metric == "dealer_commission" and row["financial_count"] != row["count"]:
            return None
        return calculate(card["formula"], row) if metric == "formula" else row[metric] or 0

    def display_value(value):
        if metric == "dealer_commission" and value is None:
            return "待補收支資料"
        return format_value(value)
    total = value_of(totals)
    classified = classified_grouping(card, card["dimension"])
    if classified:
        # T-373：車種分類依原型號文字＋主檔車型名分組，在 Python 對應分類、合併後依下方原本的 ORDER BY 排序。
        ordering = [("report_key", False, None)]
        if card["sort"] == "key_desc":
            ordering = [("report_key", True, True)]
        if metric != "formula" and card["sort"] == "value":
            ordering = [(metric, True, None), ("report_key", False, None)]
        if metric != "formula" and card["sort"] == "value_asc":
            ordering = [(metric, False, None), ("report_key", False, None)]
        rows = sql_ordered(classified_rows(queryset, [("report_key", card["dimension"])], aggregates, config["date_basis"]),
                           ordering)[:MAX_GROUPS + 1]
    else:
        groups = dimension_query(queryset, card["dimension"], config["date_basis"])
        # 有界查詢：最多 201 群。自訂公式先取完整的最多 200 群後排序；過量明確拒絕。
        grouped = groups.values("report_key").annotate(**aggregates).order_by("report_key")
        if card["sort"] == "key_desc":
            grouped = grouped.order_by(F("report_key").desc(nulls_last=True))
        if metric != "formula" and card["sort"] == "value":
            grouped = grouped.order_by(f"-{metric}", "report_key")
        if metric != "formula" and card["sort"] == "value_asc":
            grouped = grouped.order_by(metric, "report_key")
        bounded = grouped[:MAX_GROUPS + 1]
        rows = shared("rows", bounded, lambda: list(bounded))
    if card["dimension"] in KEY_SORTERS and card["sort"] in ("key", "key_desc"):
        rows.sort(key=lambda row: KEY_SORTERS[card["dimension"]](row["report_key"]), reverse=card["sort"] == "key_desc")
    if len(rows) > MAX_GROUPS and metric == "formula":
        raise ValidationError("自訂試算超過 200 個群組，請縮小期間或改用其他維度。")
    limit = group_limit(card, full_list)
    over_max = len(rows) > MAX_GROUPS
    truncated = len(rows) > limit
    if metric == "formula" and card["sort"] in ("value", "value_asc"):
        rows.sort(key=lambda row: (value_of(row) is not None, value_of(row) or 0), reverse=card["sort"] == "value")
    rows = rows[:limit]
    dimension = card["dimension"]
    keys = [row["report_key"] for row in rows if row["report_key"] is not None]
    labels = dimension_labels(dimension, keys, queryset)
    values = []
    for row in rows:
        raw = row["report_key"]
        value = value_of(row)
        key = encode_key(raw)
        label = dimension_label(dimension, raw, labels, config["date_basis"])
        values.append({"key": key, "label": str(label), "color": dimension_color(dimension, raw, len(values)), "value": numeric_text(value),
                       "display": display_value(value), "count": row["count"]})
    maximum = max((abs(Decimal(row["value"])) for row in values if row["value"] is not None), default=Decimal(0))
    for row in values:
        row["width"] = float(abs(Decimal(row["value"])) / maximum * 100) if maximum and row["value"] is not None else 0
        row["percentage"] = float(Decimal(row["value"]) / total * 100) if metric in ("count", "sale_total") and total and row["value"] is not None else None
    series_legend = []
    other_series_keys = []
    series_truncated = False
    if card["chart"] == "stacked":
        if classified_grouping(card, card["dimension"], card["series"]):
            # T-373：主分類或細分是車種分類時，格子也依原型號文字＋主檔車型名分組後在 Python 合併；
            # 只留畫面上的主分類（同原本 report_key IN keys），排序同原本 ORDER BY report_key, report_series。
            shown = {row["report_key"] for row in rows}
            cells = [cell for cell in classified_rows(queryset, [("report_key", card["dimension"]), ("report_series", card["series"])],
                                                      aggregates, config["date_basis"]) if cell["report_key"] in shown]
            cells = sql_ordered(cells, [("report_key", False, None), ("report_series", False, None)])[:2001]
        else:
            primary = Q(report_key__in=keys)
            if any(row["report_key"] is None for row in rows):
                primary |= Q(report_key__isnull=True)
            cells = list(dimension_query(groups.filter(primary), card["series"], config["date_basis"], "report_series")
                         .values("report_key", "report_series").annotate(**aggregates).order_by("report_key", "report_series")[:2001])
        if len(cells) > 2000:
            raise ValidationError("堆疊圖超過 2000 個細分組合，請縮小篩選期間或改用較粗的日期層級。" if dimension in DATE_DIMENSIONS
                                  else "堆疊圖超過 2000 個細分組合，請減少顯示群數或縮小篩選範圍。")
        series_keys = list(dict.fromkeys(cell["report_series"] for cell in cells))
        series_totals = {key: 0 for key in series_keys}
        for cell in cells:
            series_totals[cell["report_series"]] += value_of(cell)
        # 依目前顯示主分類中的合計排名；同值依原始查詢順序穩定排列。
        all_series_labels = dimension_labels(card["series"], [key for key in series_keys if key is not None], queryset)
        if card.get("series_sort", "value") == "value":
            series_keys.sort(key=lambda key: series_totals[key], reverse=True)
        elif card["series"] in KEY_SORTERS:
            series_keys.sort(key=KEY_SORTERS[card["series"]], reverse=card["series_sort"] == "key_desc")
        else:
            series_keys.sort(key=lambda key: dimension_label(card["series"], key, all_series_labels, config["date_basis"]), reverse=card["series_sort"] == "key_desc")
        other_series_keys = series_keys[card.get("series_limit", 200):]
        series_truncated = bool(other_series_keys)
        series_keys = series_keys[:card.get("series_limit", 200)]
        series_labels = all_series_labels
        colors = {key: dimension_color(card["series"], key, index) for index, key in enumerate(series_keys)}
        # T-274：細分系列是車色時依車色名稱配實際顏色（同圖不重複），淺色另標 outline；其他系列與依車色分組的圖不變。
        car_series = card["series"] == "color"
        if car_series:
            from .car_colors import car_series_colors, outline
            colors = car_series_colors(series_keys)
        marks = (lambda key: {"outline": outline(colors[key])}) if car_series else (lambda key: {})
        series_legend = [{"label": dimension_label(card["series"], key, series_labels, config["date_basis"]), "color": colors[key], **marks(key)} for key in series_keys]
        if other_series_keys and card.get("series_other"):
            series_legend.append({"label": "其他系列（合併）", "color": OTHER_COLOR})
        primary_values = {row["key"]: row for row in values}
        series_rank = {key: index for index, key in enumerate(series_keys)}
        for row in values:
            row["segments"] = []
            row["hidden_segments"] = []
        for cell in sorted(cells, key=lambda cell: series_rank.get(cell["report_series"], len(series_keys))):
            if cell["report_series"] in other_series_keys:
                continue
            parent = primary_values[encode_key(cell["report_key"])]
            value = value_of(cell)
            label = dimension_label(card["series"], cell["report_series"], series_labels, config["date_basis"])
            parent["segments"].append({"key": "c:" + json.dumps([parent["key"], encode_key(cell["report_series"])], separators=(",", ":")),
                "label": label, "point_label": parent["label"] + " · " + label, "value": str(value), "display": display_value(value),
                "count": cell["count"], "color": colors[cell["report_series"]], **marks(cell["report_series"]),
                "width": float(value / Decimal(parent["value"]) * 100) if Decimal(parent["value"]) else 0})
        # T-367：沒合併成「其他系列」時，每根長條另帶圖上沒畫的系列與數值，只給浮動框逐一列出；
        # 不畫進長條、不進圖例與 CSV（匯出仍只用 segments）。
        if other_series_keys and not card.get("series_other"):
            hidden_rank = {key: index for index, key in enumerate(other_series_keys)}
            hidden = {}
            for cell in cells:
                if cell["report_series"] in hidden_rank and value_of(cell):
                    hidden.setdefault(encode_key(cell["report_key"]), []).append(cell)
            for row in values:
                omitted = sorted(hidden.get(row["key"], []), key=lambda cell: (-value_of(cell), hidden_rank[cell["report_series"]]))
                row["hidden_segments"] = [{"label": dimension_label(card["series"], cell["report_series"], series_labels, config["date_basis"]),
                                           "value": str(value_of(cell)), "display": display_value(value_of(cell)), "count": cell["count"]}
                                          for cell in omitted]
        if other_series_keys and card.get("series_other"):
            for parent in values:
                omitted = [cell for cell in cells if encode_key(cell["report_key"]) == parent["key"] and cell["report_series"] in other_series_keys]
                if not omitted:
                    continue
                value = sum(value_of(cell) for cell in omitted)
                parent["segments"].append({"key": "o:" + parent["key"], "label": "其他系列（合併）",
                    "point_label": parent["label"] + " · 其他系列（合併）", "value": str(value), "display": display_value(value),
                    "count": sum(cell["count"] for cell in omitted), "color": OTHER_COLOR,
                    "width": float(value / Decimal(parent["value"]) * 100) if Decimal(parent["value"]) else 0})
    if card["chart"] == "donut" and (metric not in ("count", "sale_total") or any(Decimal(row["value"] or 0) < 0 for row in values)):
        raise ValidationError("圓環占比不支援平均、試算或負值，請改用資料表。")
    financial_note = ""
    if metric == "dealer_commission":
        financial_note = "讀取 DMIS 保存的車行傭金支出（可能含已分配獎金），不代表已付款；報表不重算或重複加計獎金。"
        missing = totals["count"] - totals["financial_count"]
        if missing:
            financial_note += f" 其中 {missing} 張訂單缺少收支資料，合計暫不顯示，請由來源訂單補齊。"
    return {"card": card, "rows": values, "total": display_value(total), "count": totals["count"],
            "compatibility_note": ("比對用分類：依已核對的原型號、車種／來源公式（油車／電車依車型主檔能源別）；歷史訂單使用匯入型號／原車行文字，新訂單使用 DMIS 主檔。各公式的整段匹配、字首、大小寫與加號規則不同。不影響車型、傭金或獎金規則，亦不代表兩套來源資料已逐筆核對。"
                                   if {"legacy_motor_type", "legacy_sales_source", "legacy_model", "legacy_energy", "legacy_dealer"}.intersection((dimension, card.get("series"))) else ""),
            "scope_labels": scope_labels(card.get("fixed_filters", {})),
            "financial_note": financial_note,
            "series_legend": series_legend, "series_label": display_dimension(card.get("series"), config, card),
            "classification_colors": (card.get('series') or card['dimension']) == 'legacy_motor_type',
            "series_truncated": series_truncated, "other_series_keys": other_series_keys,
            "raw_total": str(total) if total is not None else None,
            "truncated": truncated, "truncation_note": truncation_note(card, truncated, over_max),
            "metric_label": METRICS[metric], "dimension_label": display_dimension(dimension, config, card)}


def classified_drill_query(config, card, filters, key):
    """drill_query 的車種分類版（T-373）：車種分類不在 SQL 跑 CASE，改成「型號文字 IN 這個分類對應到的文字清單」
    （classification_condition）；其他維度照原本的 dimension_query 加等號條件。可接受的鍵與錯誤訊息同 drill_query。"""
    from .classification import classification_condition, classification_inputs
    basis = config["date_basis"]
    base = classification_inputs(base_query(config, filters, card))
    pairs = []

    def where(queryset, dimension, alias, values):
        if dimension in CLASSIFIED_DIMENSIONS_SET:
            if not pairs:
                pairs.append(list(base.order_by().values_list("report_source_model", "report_motor_master").distinct()))
            condition = Q(pk__in=[])
            for value in values:
                condition |= classification_condition(queryset, value, pairs=pairs[0])
            return queryset.filter(condition)
        queryset = dimension_query(queryset, dimension, basis, alias)
        if len(values) == 1:
            return queryset.filter(**{alias: values[0]})
        condition = Q(**{alias + "__in": [value for value in values if value is not None]})
        if None in values:
            condition |= Q(**{alias + "__isnull": True})
        return queryset.filter(condition)

    if key == "__all__":
        return base
    try:
        if isinstance(key, str) and key.startswith("o:"):
            if card["chart"] != "stacked" or not card.get("series_other"):
                raise ValueError
            parent = decode_key(card["dimension"], key[2:])
            omitted = card_result(config, card, filters)["other_series_keys"]
            return where(where(base, card["dimension"], "report_key", [parent]), card["series"], "report_series", list(omitted))
        if isinstance(key, str) and key.startswith("c:"):
            if card["chart"] not in ("stacked", "table") or not card.get("series") or len(key) > 600:
                raise ValueError
            pair = json.loads(key[2:])
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError
            primary, series = decode_key(card["dimension"], pair[0]), decode_key(card["series"], pair[1])
            return where(where(base, card["dimension"], "report_key", [primary]), card["series"], "report_series", [series])
        key = decode_key(card["dimension"], key)
    except (ValueError, TypeError, RecursionError):
        raise ValidationError("明細條件不正確。")
    return where(base, card["dimension"], "report_key", [key])


def drill_query(config, card, filters, key):
    card = effective_card(card, filters)
    if CLASSIFY_IN_PYTHON and CLASSIFIED_DIMENSIONS_SET.intersection((card["dimension"], card.get("series"))):
        return classified_drill_query(config, card, filters, key)
    queryset = dimension_query(base_query(config, filters, card), card["dimension"], config["date_basis"])
    if key == "__all__":
        return queryset
    try:
        if isinstance(key, str) and key.startswith("o:"):
            if card["chart"] != "stacked" or not card.get("series_other"):
                raise ValueError
            parent = decode_key(card["dimension"], key[2:])
            omitted = card_result(config, card, filters)["other_series_keys"]
            conditions = Q(report_series__in=[value for value in omitted if value is not None])
            if None in omitted:
                conditions |= Q(report_series__isnull=True)
            return dimension_query(queryset, card["series"], config["date_basis"], "report_series").filter(conditions, report_key=parent)
        if isinstance(key, str) and key.startswith("c:"):
            if card["chart"] not in ("stacked", "table") or not card.get("series") or len(key) > 600:
                raise ValueError
            pair = json.loads(key[2:])
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError
            queryset = dimension_query(queryset, card["series"], config["date_basis"], "report_series")
            return queryset.filter(report_key=decode_key(card["dimension"], pair[0]), report_series=decode_key(card["series"], pair[1]))
        key = decode_key(card["dimension"], key)
    except (ValueError, TypeError, RecursionError):
        raise ValidationError("明細條件不正確。")
    return queryset.filter(report_key=key)
