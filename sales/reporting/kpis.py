"""報表頁 KPI 摘要列（T-182）：只用已查好的圖卡結果組出，不另查資料庫、不改任何口徑或公式（C-06 說明行例外，見 non_performance_note）。"""
from decimal import Decimal, InvalidOperation

from .engine import NEUTRAL_LABELS, OTHER_COLOR, fixed_color

DATE_PEAK_LABELS = {"month": "單月最高", "year": "單年最高", "day": "單日最高"}
MAX_TILES = 4
MONEY_METRICS = {"dealer_bonus", "dealer_commission", "sale_total", "average_price"}


def _number(text):
    try:
        return Decimal(str(text))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _unit(result):
    metric = result["card"].get("metric")
    if metric == "count":
        # T-432 C-25：報表中心的「訂單台數」單位一律寫「台」，和營運總表一致。
        return "台"
    if metric in ("sale_total", "average_price"):
        return "元"
    return ""


def _swatch(row):
    # T-410：型號圖的標籤改成「車種（型號）」後，色塊仍依原型號文字（color_key）取色，和改前一致。
    label = row.get("color_key", row["label"])
    if label in NEUTRAL_LABELS:
        return OTHER_COLOR
    return fixed_color(label)


def _page_wide(result):
    """只用整頁範圍一致的圖卡；各自固定車型或條件的圖（例如四款車型各一張）不放進整頁摘要。"""
    card = result["card"]
    return not card.get("fixed_filters") and not card.get("vehicle_model")


def _peak_label(result):
    # 車行／平台名稱已由 engine.display_dimension 依固定條件命名（T-189），這裡只取括號前的名稱。
    return str(result.get("dimension_label") or "分類").split("（")[0]


def reader_kpis(results):
    eligible = [result for result in results if _page_wide(result)]
    if not eligible:
        return []
    # 點選連動時，被點的那張圖保留完整候選範圍；摘要改用已套用選取的圖，數字才會跟著連動。
    applied = [result for result in eligible if not result.get("retained_candidates")] or eligible
    tiles = []
    base = applied[0]
    tiles.append({"label": "台數", "value": f"{base['count']:,}", "unit": "台", "sub": "完整篩選範圍"})
    donut = next((result for result in applied if result["card"]["chart"] == "donut" and result["rows"]), None)
    if donut:
        ranked = sorted((row for row in donut["rows"] if row.get("percentage") is not None), key=lambda row: -row["percentage"])
        for row in ranked[:2]:
            tiles.append({"label": row["label"], "value": f"{row['percentage']:.1f}", "unit": "%",
                          "sub": f"{row['display']} {_unit(donut)}".strip(), "color": _swatch(row)})
    for result in applied:
        if len(tiles) >= MAX_TILES:
            break
        card = result["card"]
        if result.get("summary_table"):
            header = (result.get("table_header_labels") or [""])[0]
            if header and len(tiles) < MAX_TILES:
                tiles.append({"label": f"{header}數", "value": f"{len(result['rows']):,}", "unit": "", "sub": "有資料的分類"})
            labels = (result.get("table_header_labels") or [])[len(result.get("table_dimension_labels") or [""]) + 1:]
            extra = card.get("additional_metrics") or []
            for position, (label, cell) in enumerate(zip(labels, (result.get("table_total_cells") or [])[1:])):
                if len(tiles) >= MAX_TILES:
                    break
                money = position < len(extra) and extra[position] in MONEY_METRICS
                tiles.append({"label": label, "value": cell["display"], "unit": "元" if money else "", "sub": "完整篩選範圍合計"})
            continue
        if card["chart"] not in ("stacked", "bar", "line") or not result["rows"]:
            continue
        rows = [row for row in result["rows"] if _number(row.get("value")) is not None]
        if card["dimension"] in DATE_PEAK_LABELS:
            dated = [row for row in rows if row["label"][:1].isdigit()]
            if dated:
                peak = max(dated, key=lambda row: _number(row["value"]))
                tiles.append({"label": DATE_PEAK_LABELS[card["dimension"]], "value": peak["display"], "unit": _unit(result), "sub": peak["label"]})
        else:
            named = [row for row in rows if row["label"] not in NEUTRAL_LABELS]
            if named:
                peak = max(named, key=lambda row: _number(row["value"]))
                share = f" · 占 {peak['percentage']:.1f}%" if peak.get("percentage") is not None else ""
                short = _peak_label(result)
                value, sub = peak["label"], f"{peak['display']} {_unit(result)}{share}".strip()
                name = peak["key"][2:] if card["dimension"] == "color" and peak["key"].startswith("v:") else ""
                if name and value.startswith(name + " "):
                    # 車色（T-231）：大字只放名稱，色碼移到小字，多個色碼時摘要卡不會被撐成好幾行。
                    value, sub = name, f"{value[len(name) + 1:]} · {sub}"
                tiles.append({"label": f"最多的{short}", "value": value, "unit": "", "sub": sub, "text": True})
    return tiles[:MAX_TILES]


# C-06（T-432，使用者 2026-12-04 選 A）：報表照樣算進代交車、中獎車（T-320 各自成一類），營運總表的領牌台數不計；
# 範圍內有這兩類時，摘要下多一行說明兩邊差多少。只加說明，口徑與數字不變。
NON_PERFORMANCE_TYPES = (("proxy_delivery", "代交車"), ("prize", "中獎車"))
# 讀者另外縮小範圍的條件；有這些時報表和營運總表比的不是同一批單，就不寫「X 月寫 Y 台」。
NARROWING_FILTERS = ("start", "end", "brand", "energy", "source", "source_type", "legacy_source", "legacy_dealer", "legacy_energy", "model",
                     "transaction_type")
# 中古車（T-443）也不計營運總表台數；範圍內有中古車時同一行補上。
USED_TYPES = (("used", "中古車"),)


def _cockpit_month(config, filters):
    """報表範圍和營運總表同一批單（依領牌日、沒有固定條件、只選一個月）時回傳那個月 (年, 月)。"""
    from .cross_filter import selections
    months = filters.get("months") or []
    if config.get("date_basis") != "registration_date" or len(months) != 1:
        return None
    # 「總車輛銷售」的固定條件「有原型號值」只排除缺型號鍵的舊匯入單，視同全部的單；其他固定條件（例如只看電動車）就不是同一批。
    fixed = {key: values for key, values in config.get("fixed_filters", {}).items()
             if values and not (key == "model_presence" and list(values) == ["present"])}
    if fixed or any(filters.get(key) for key in NARROWING_FILTERS):
        return None
    if selections(filters.get("focus")):
        return None
    year, month = (int(part) for part in months[0].split("-"))
    return year, month


def non_performance_note(config, filters, results, today):
    eligible = [result for result in results if _page_wide(result)]
    if not eligible:
        return ""
    base = ([result for result in eligible if not result.get("retained_candidates")] or eligible)[0]
    from django.db.models import Count, Q
    from .engine import base_query
    kinds = NON_PERFORMANCE_TYPES + USED_TYPES
    counts = base_query(config, filters, base["card"]).aggregate(
        **{key: Count("pk", filter=Q(transaction_type=key)) for key, _ in kinds})
    parts = [f"{label} {counts[key]:,} 台" for key, label in kinds if counts[key]]
    if not parts:
        return ""
    extra = sum(counts.values())
    lead = f"含{'、'.join(parts)}。營運總表的領牌台數不計代交車、中獎車" + ("、中古車" if counts["used"] else "")
    month = _cockpit_month(config, filters)
    if not month:
        return f"{lead}。"
    when = f"{month[1]} 月" if month[0] == today.year else f"{month[0]} 年 {month[1]} 月"
    return f"{lead}，所以 {when}寫 {base['count'] - extra:,} 台；兩邊的差就是這 {extra:,} 台。"
