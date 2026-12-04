"""雙分類、多指標彙總表；獎金讀取已保存分配，不重算業務規則。"""
import json

from django.db.models import Count, F, Sum
from .financial_query import with_saved_bonus
from .reader_layouts import display_header


def summary_result(config, card, filters, *, full_list=False):
    from .engine import (AGGREGATES, CLASSIFIED_DIMENSIONS_SET, KEY_SORTERS, METRICS, MAX_GROUPS, base_query,
                         classified_grouping, classified_rows, display_dimension, dimension_query, dimension_labels,
                         dimension_label, encode_key, format_value, group_limit, scope_labels, sql_ordered,
                         truncation_note)

    metrics = [card["metric"], *card.get("additional_metrics", [])]
    dimensions = [card["dimension"]] + ([card["series"]] if card.get("series") else [])
    queryset = base_query(config, filters, card)
    aggregates = dict(AGGREGATES)
    financial = bool({"dealer_commission", "dealer_bonus"}.intersection(metrics))
    if financial:
        aggregates["financial_count"] = Count("operations__pk")
        aggregates["dealer_commission"] = Sum("operations__dealer_commission_expense")
    if "dealer_bonus" in metrics:
        # 先按訂單彙總，避免一張訂單多筆分配 JOIN 後把台數與車價倍增。
        queryset = with_saved_bonus(queryset)
        aggregates["dealer_bonus"] = Sum("report_saved_bonus")

    totals = queryset.aggregate(**aggregates)
    fields = ["report_key", "report_series"][:len(dimensions)]
    # T-377：車種分類比照 T-373，SQL 只依原型號文字＋主檔車型名分組，在 Python 對應分類後合併，再依下方同一個
    # ORDER BY 排序；平均類指標無法由各組合併成逐位相同的值，維持原 CASE。CLASSIFY_IN_PYTHON=False 退回原 CASE。
    classified = classified_grouping(card, *dimensions) and "average_price" not in metrics
    unannotated = queryset
    for dimension, field in zip(dimensions, fields):
        if not (classified and dimension in CLASSIFIED_DIMENSIONS_SET):
            queryset = dimension_query(queryset, dimension, config["date_basis"], field)
    # T-245：時間類分類不套用顯示群數；CSV 取完整清單。上限 MAX_GROUPS 列。
    limit = group_limit(card, full_list)
    if classified:
        ordering = [(fields[0], True, True)] if card["sort"] == "key_desc" else [(fields[0], False, None)]
        if card["sort"] == "value":
            ordering = [(card["metric"], True, True), (fields[0], False, None)]
        elif card["sort"] == "value_asc":
            ordering = [(card["metric"], False, False), (fields[0], False, None)]
        ordering += [(field, False, None) for field in fields[1:]]
        rows = sql_ordered(classified_rows(unannotated, list(zip(fields, dimensions)), aggregates, config["date_basis"]),
                           ordering)[:MAX_GROUPS + 1]
    else:
        grouped = queryset.values(*fields).annotate(**aggregates)
        ordering = [F(fields[0]).desc(nulls_last=True)] if card["sort"] == "key_desc" else [fields[0]]
        if card["sort"] == "value":
            ordering = [F(card["metric"]).desc(nulls_last=True), fields[0]]
        elif card['sort'] == 'value_asc':
            ordering = [F(card['metric']).asc(nulls_first=True), fields[0]]
        rows = list(grouped.order_by(*ordering, *fields[1:])[:MAX_GROUPS + 1])
    # T-268：年齡層、車型＋顏色依分類本身的順序（穩定排序：先排次要欄，再排主要欄）。
    if card["sort"] in ("key", "key_desc") and any(dimension in KEY_SORTERS for dimension in dimensions):
        position = {}
        for index, row in enumerate(rows):
            position.setdefault(row[fields[0]], index)
        if len(dimensions) == 2 and dimensions[1] in KEY_SORTERS:
            rows.sort(key=lambda row: KEY_SORTERS[dimensions[1]](row[fields[1]]))
        if dimensions[0] in KEY_SORTERS:
            rows.sort(key=lambda row: KEY_SORTERS[dimensions[0]](row[fields[0]]), reverse=card["sort"] == "key_desc")
        else:
            rows.sort(key=lambda row: position[row[fields[0]]])
    over_max = len(rows) > MAX_GROUPS
    truncated = len(rows) > limit
    rows = rows[:limit]
    labels = [dimension_labels(dimension, [row[field] for row in rows if row[field] is not None], queryset)
              for dimension, field in zip(dimensions, fields)]
    # 兩個維度之一是車色時，每列的色碼只取該列另一維度範圍內的訂單（T-231），
    # 例如「New NEX 125 · 白 RB5」不列 Saluto 的 W17。
    pair_codes = None
    if len(dimensions) == 2 and "color" in dimensions:
        from .colors import color_code_label
        pair_codes = {}
        if classified:
            # 車種分類那一欄不在 SQL 算：取型號文字＋主檔名與車色、色碼，在 Python 對應分類後只留表上各列的鍵。
            from .classification import classification_inputs, classifier
            classify = classifier()
            keys = {row["report_key"] for row in rows if row["report_key"] is not None}
            color_field = fields[dimensions.index("color")]
            scoped = classification_inputs(queryset)
            if color_field == "report_key":
                scoped = scoped.filter(report_key__in=list(keys))
            for color, model, master, code in scoped.order_by().values_list(
                    color_field, "report_source_model", "report_motor_master", "color__code").distinct():
                pair = {color_field: color}
                pair.update({field: classify(model, master) for field in fields if field != color_field})
                if pair["report_key"] in keys:
                    pair_codes.setdefault((pair[fields[0]], pair[fields[1]]), set()).add(code)
        else:
            scoped = queryset.filter(report_key__in=[row["report_key"] for row in rows if row["report_key"] is not None])
            for first, second, code in scoped.order_by().values_list(*fields, "color__code").distinct():
                pair_codes.setdefault((first, second), set()).add(code)

    def name_of(row, dimension, field, mapping):
        if pair_codes is not None and dimension == "color" and row[field] not in (None, ""):
            return color_code_label(row[field], pair_codes.get((row[fields[0]], row[fields[1]]), ()))
        return dimension_label(dimension, row[field], mapping, config["date_basis"])

    def cell(row, metric):
        missing = metric in ("dealer_commission", "dealer_bonus") and row["financial_count"] != row["count"]
        value = None if missing else row[metric] or 0
        return {"value": str(value) if value is not None else None,
                "display": "待補收支資料" if missing else format_value(value)}

    values = []
    for row in rows:
        names = [name_of(row, dimension, field, mapping)
                 for dimension, field, mapping in zip(dimensions, fields, labels)]
        keys = [encode_key(row[field]) for field in fields]
        key = "c:" + json.dumps(keys, separators=(",", ":")) if len(keys) == 2 else keys[0]
        cells = [cell(row, metric) for metric in metrics]
        values.append({"key": key, "label": " · ".join(names), "dimension_cells": names,
                       "metric_cells": cells, "count": row["count"], **cells[0]})
    total = cell(totals, metrics[0])
    note = ""
    if financial:
        note = ("金額讀取 DMIS 保存紀錄，不重算原報表獎金公式。車行傭金支出可能已含台數獎金，"
                "兩欄不可再相加；人工總額不推測基礎傭金拆分。台數獎金依規則自動計算，統計期間未結束的是預估，"
                "期間結束後才加進傭金支出；以上均不代表已付款。")
        if totals["count"] != totals["financial_count"]:
            note += " 範圍內有訂單缺少收支資料，受影響群組與總額暫不顯示。"
    return {"card": card, "rows": values, "total": total["display"], "raw_total": total["value"],
            "count": totals["count"], "truncated": truncated, "summary_table": True,
            "truncation_note": truncation_note(card, truncated, over_max, surface="表格",
                                               unit="列" if len(dimensions) == 2 else "群"),
            "table_dimension_labels": [display_dimension(key, config, card) for key in dimensions],
            "table_metric_labels": [METRICS[key] for key in metrics],
            "table_header_labels": [display_header(config, label) for label in
                                    [*(display_dimension(key, config, card) for key in dimensions), *(METRICS[key] for key in metrics)]],
            "table_total_cells": [cell(totals, metric) for metric in metrics],
            "table_colspan": len(dimensions) + len(metrics),
            "dimension_label": "／".join(display_dimension(key, config, card) for key in dimensions),
            "metric_label": METRICS[card["metric"]], "financial_note": note,
            "compatibility_note": "按原銷售車行彙總；實際台數／傭金歸屬請看來源明細，本表不取代 DMIS 結算。" if 'legacy_dealer' in dimensions and financial else ("原報表分類只供比對，不修改 DMIS 主檔或財務歸屬。" if any(key.startswith("legacy_") for key in dimensions) else ""),
            "scope_labels": scope_labels(card.get("fixed_filters", {})), "series_truncated": False}
