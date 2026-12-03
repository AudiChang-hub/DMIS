"""T-410：電動車／油車銷售統計頁的型號圖，標籤從原型號文字改成「車種（型號）」。

只改閱讀頁的顯示文字：分組、篩選、點圖連動仍用原型號文字（row／segment 的 key 不變）；
圖表 CSV 由 views.export 直接用 engine.card_result，不經過這裡，所以仍輸出原始型號。
配色原本依原型號文字對應（report-interactions.js），所以每一項另帶 color_key＝原型號文字，畫面依它取色，顏色和改前一致。
"""
from sales.models import VehicleModel

from .tree_filter import family_name

MODEL_LABEL_LAYOUTS = ("electric_overview", "gasoline_overview")
DIMENSION = "legacy_model"


def family_model_labels(texts):
    """原型號文字 → 「車種（型號）」。型號對到車型主檔的 model_number、而且只對到一個車種才換；
    對不到、對到多個車種，或車種名稱就是型號本身時不換（呼叫端維持原文字）。"""
    texts = {text for text in texts if text}
    if not texts:
        return {}
    names = {}
    for model in VehicleModel.objects.filter(model_number__in=texts).select_related("family"):
        names.setdefault(model.model_number, set()).add((family_name(model) or "").strip())
    labels = {}
    for text, found in names.items():
        name = next(iter(found)) if len(found) == 1 else ""
        if name and name.casefold() != text.casefold():
            labels[text] = f"{name}（{text}）"
    return labels


def apply_family_model_labels(config, items):
    if config.get("reader_layout") not in MODEL_LABEL_LAYOUTS:
        return items
    targets = [result for result in items if not result.get("summary_table")
               and DIMENSION in (result["card"].get("dimension"), result["card"].get("series") if result["card"].get("chart") == "stacked" else None)]
    if not targets:
        return items
    texts = set()
    for result in targets:
        primary = result["card"].get("dimension") == DIMENSION
        series = result["card"].get("chart") == "stacked" and result["card"].get("series") == DIMENSION
        for row in result["rows"]:
            if primary:
                texts.add(row["label"])
            if series:
                texts.update(segment["label"] for segment in row.get("segments", []))
                texts.update(segment["label"] for segment in row.get("hidden_segments", []))
        if series:
            texts.update(item["label"] for item in result.get("series_legend", []))
    labels = family_model_labels(texts)
    for result in targets:
        primary = result["card"].get("dimension") == DIMENSION
        series = result["card"].get("chart") == "stacked" and result["card"].get("series") == DIMENSION
        for row in result["rows"]:
            if primary:
                row["color_key"] = row["label"]
                row["label"] = labels.get(row["label"], row["label"])
            for segment in row.get("segments", []):
                if series:
                    segment["color_key"] = segment["label"]
                    segment["label"] = labels.get(segment["label"], segment["label"])
                if primary or series:
                    segment["point_label"] = row["label"] + " · " + segment["label"]
            if series:
                for segment in row.get("hidden_segments", []):
                    segment["label"] = labels.get(segment["label"], segment["label"])
        if series:
            for item in result.get("series_legend", []):
                item["color_key"] = item["label"]
                item["label"] = labels.get(item["label"], item["label"])
    return items
