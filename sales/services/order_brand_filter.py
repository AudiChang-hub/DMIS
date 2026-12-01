"""全部訂單「品牌」多選篩選（T-384，使用者 2026-12-01）。

比對訂單車型主檔的品牌名稱（不分大小寫，Excel 匯入單也有車型）。母品牌、子品牌各自是一個選項，
可以只選一個或任意複選；選母品牌不會帶入子品牌（使用者：「母品牌跟子品牌要可以讓我複選或是只選其中一項」）。

選項沿用車型主檔的品牌清單（sales.forms._brand_choices，與原廠代墊同一份）；子品牌排在所屬母品牌下面。
網址參數 brand：逗號分隔的品牌名稱（和車行／平台的 src 同一種寫法），畫面用同一個多選元件（static/js/order-source-filter.js）。
"""
from django.db.models import Q

PARAM = "brand"
LABEL = "品牌"
SEPARATOR = "｜"  # VehicleBrand.hierarchy_label：「母品牌｜子品牌」
MAX_TOKENS = 100


def parse_tokens(raw):
    tokens, seen = [], set()
    for part in str(raw or "").split(","):
        part = part.strip()
        if part and part.casefold() not in seen:
            seen.add(part.casefold())
            tokens.append(part)
    return tokens[:MAX_TOKENS]


def has_brand_filter(params):
    return bool(parse_tokens(params.get(PARAM)))


def filter_by_brand(rows, raw):
    """沒選（或參數是空白）時原樣回傳，不加任何條件；多個品牌任一符合。"""
    query = Q()
    for token in parse_tokens(raw):
        query |= Q(vehicle_model__brand__iexact=token)
    return rows.filter(query) if query else rows


def brand_options(tokens=()):
    """選擇器的選項：母品牌一項、子品牌緊接在所屬母品牌下面一項（縮排並標「母品牌 子品牌」）。

    網址帶了清單以外的品牌（例如已停用）時照樣列在最後，和 _brand_choices 帶入目前值的做法相同。
    """
    from sales.forms import _brand_choices

    options = []
    for value, label in _brand_choices()[1:]:
        option = {"value": value, "label": value}
        if label != value and SEPARATOR in label:
            parent = label.split(SEPARATOR, 1)[0]
            option.update(child=True, tag=f"{parent} 子品牌", search=f"{parent} {value}")
        options.append(option)
    known = {option["value"].casefold() for option in options}
    for token in tokens:
        if token.casefold() not in known:
            known.add(token.casefold())
            options.append({"value": token, "label": token})
    return options


def selected_labels(tokens, options):
    """依選項順序列出選到的品牌；大小寫不同的寫法對回選項的名稱。"""
    chosen = {token.casefold() for token in tokens}
    return [option["value"] for option in options if option["value"].casefold() in chosen]


def summarize(labels):
    """「SUZUKI、eMOVING」；超過兩項寫「SUZUKI 等 3 個」。"""
    if len(labels) <= 2:
        return "、".join(labels)
    return f"{labels[0]} 等 {len(labels)} 個"


def brand_filter_context(raw):
    tokens = parse_tokens(raw)
    options = brand_options(tokens)
    labels = selected_labels(tokens, options)
    # 單一組、不顯示組名、沒有「整組」選項；母子關係用子品牌縮排與標籤表示。
    groups = [{"key": "", "label": "", "options": options}]
    return {
        "param": PARAM, "label": LABEL, "groups": groups,
        "value": ",".join(labels), "summary": summarize(labels), "names": "、".join(labels),
    }
