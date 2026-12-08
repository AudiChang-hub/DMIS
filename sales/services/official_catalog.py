"""原廠官網車型比對：只讀官網、記錄差異，寫入僅限補上空白的車色圖片。

不修改既有車型的名稱、型號、年份、排氣量、動力類型、領牌級別、車色名稱、
啟用／上架狀態與售價版本；這些欄位由既有管理頁維護。
"""

import hashlib
import html
import io
import json
import logging
import re
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from urllib.parse import urljoin, urlsplit

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; DMIS-catalog-check/1.0)"
REQUEST_TIMEOUT = 20
REQUEST_DELAY = 0.5
FINGERPRINT_DELAY = 0.2
MAX_PAGE_BYTES = 3 * 1024 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_ERRORS = 50
STALE_AFTER_SECONDS = 30 * 60

SOURCES = {
    "sym": {
        "label": "SYM",
        "brand_query": "SYM",
        "list_url": "https://tw.sym-global.com/product",
        "hosts": {"tw.sym-global.com"},
    },
    "suzuki": {
        "label": "SUZUKI",
        "brand_query": "SUZUKI",
        "list_url": "https://www.suzukimotor.com.tw/products.html",
        "hosts": {"www.suzukimotor.com.tw", "suzukimotor.com.tw"},
        # 台鈴 eReady 電動車列在 SUZUKI 產品頁，但車型頁在 eReady 官網；車型歸 eReady 品牌（若主檔有）。
        "extra_brand_queries": ("eReady",),
    },
}

# eReady 車型頁只允許這兩個網域；轉址同樣不得離開。
EREADY_HOSTS = {"www.eready.com.tw", "eready.com.tw"}
EREADY_MODEL_PATH = re.compile(r"^/(eready-[a-z0-9][a-z0-9-]*)\.php$", re.I)
EREADY_NON_MODEL = re.compile(r"accessor|index|news|about|contact|dealer|store|faq|service|event|file|privacy", re.I)


class OfficialCatalogError(Exception):
    """官網讀取或解析失敗；訊息可直接顯示給管理者。"""


# ---------- 讀取 ----------

class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed_url(newurl, self.hosts):
            raise OfficialCatalogError("官網轉址到非原廠網域，已停止讀取。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _allowed_url(url, hosts):
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "").lower() in hosts


def _fetch(url, hosts, limit):
    if not _allowed_url(url, hosts):
        raise OfficialCatalogError("網址不屬於原廠官網。")
    opener = urllib.request.build_opener(_SameHostRedirect(hosts))
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
            body = response.read(limit + 1)
            content_type = response.headers.get("Content-Type", "")
    except OfficialCatalogError:
        raise
    except urllib.error.HTTPError as exc:
        raise OfficialCatalogError(f"官網回應 {exc.code}。") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise OfficialCatalogError("無法連線到官網。") from None
    if len(body) > limit:
        raise OfficialCatalogError("官網回應內容過大。")
    return body, content_type


def fetch_page(url, hosts):
    body, _ = _fetch(url, hosts, MAX_PAGE_BYTES)
    return body.decode("utf-8", errors="replace")


def fetch_image_fingerprint(url, hosts):
    """以 HEAD 取得圖片版本標記；檔名不變但原廠換了照片時，ETag／修改時間／大小會不同。"""
    if not _allowed_url(url, hosts):
        return ""
    opener = urllib.request.build_opener(_SameHostRedirect(hosts))
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="HEAD")
    try:
        with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
            headers = response.headers
    except (OfficialCatalogError, urllib.error.URLError, TimeoutError, OSError):
        return ""
    return "|".join(headers.get(name, "") for name in ("ETag", "Last-Modified", "Content-Length"))


def add_image_fingerprints(entry, hosts):
    """單張失敗只留空白，不影響整頁；空白不列為變動。"""
    for color in entry.get("colors", []):
        if color.get("image_url"):
            time.sleep(FINGERPRINT_DELAY)
            color["image_fingerprint"] = fetch_image_fingerprint(color["image_url"], hosts)
    if entry.get("main_image_url"):
        entry["main_image_fingerprint"] = fetch_image_fingerprint(entry["main_image_url"], hosts)
    return entry


def fetch_image(url, hosts):
    """下載並驗證原廠圖片，回傳可存入 ImageField 的檔案。"""
    from PIL import Image, UnidentifiedImageError

    body, _ = _fetch(url, hosts, MAX_IMAGE_BYTES)
    try:
        with Image.open(io.BytesIO(body)) as image:
            fmt = image.format
            image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        raise OfficialCatalogError("官網圖片無法辨識或已損壞。") from None
    extension = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}.get(fmt)
    if not extension:
        raise OfficialCatalogError("官網圖片不是 JPEG、PNG 或 WebP。")
    return ContentFile(body, name=f"{uuid.uuid4().hex}.{extension}")


# ---------- 解析 ----------

def _strip_comments(text):
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def _text(fragment):
    value = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def _attr(tag, name):
    match = re.search(rf'\b{name}\s*=\s*(["\'])(.*?)\1', tag, flags=re.S)
    return html.unescape(match.group(2)).strip() if match else ""


def _img_src(tag):
    return _attr(tag, "data-src") or _attr(tag, "src")


def _section(text, start_marker, end_markers):
    start = text.find(start_marker)
    if start < 0:
        return ""
    ends = [text.find(marker, start + len(start_marker)) for marker in end_markers]
    ends = [pos for pos in ends if pos >= 0]
    return text[start:min(ends)] if ends else text[start:]


def _split_blocks(text, marker):
    """以 class 開頭切成同層區塊；官網以固定 class 排列，不做完整 DOM 解析。"""
    positions = [match.start() for match in re.finditer(marker, text)]
    return [text[pos:positions[index + 1] if index + 1 < len(positions) else len(text)]
            for index, pos in enumerate(positions)]


YEAR_PATTERN = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
SHORT_YEAR_PATTERN = re.compile(r"(?<!\d)(\d{2})\s*年式")


def _year_hint(*values):
    for value in values:
        match = YEAR_PATTERN.search(value or "")
        if match:
            return int(match.group(1))
        match = SHORT_YEAR_PATTERN.search(value or "")
        if match:
            return 2000 + int(match.group(1))
    return None


def _number(value):
    match = re.search(r"\d+(?:\.\d+)?", (value or "").replace(",", ""))
    return match.group(0) if match else ""


def _price(text):
    match = re.search(r"NT\.?\$?\s*([\d,]{4,})\s*元", text)
    return int(match.group(1).replace(",", "")) if match else None


def parse_sym_list(text, base_url):
    text = _strip_comments(text)
    entries, seen = [], set()
    category = ""
    for match in re.finditer(r'<h3[^>]*>(.*?)</h3>|(<span class="new-label[^"]*">[^<]*</span>\s*</div>\s*<div class="product__thumb">\s*)?<a class="first__img" href="([^"]+)"[^>]*>(.*?)</a>\s*<div class="product__content">\s*<h4>(.*?)</h4>', text, flags=re.S):
        if match.group(1) is not None:
            category = _text(match.group(1))
            continue
        url = urljoin(base_url, html.unescape(match.group(3)))
        slug = urlsplit(url).path.strip("/")
        if not slug or slug in seen:
            continue
        seen.add(slug)
        image = re.search(r"<img[^>]*>", match.group(4))
        entries.append({
            "slug": slug, "url": url, "name": _text(match.group(5)), "category": category,
            "image_url": urljoin(base_url, _img_src(image.group(0))) if image else "",
            "official_label": _text(match.group(2) or "").upper(),
        })
    return entries


SYM_CODE = re.compile(r"\b([A-Z]{1,3}\d{2,4})\s*$")


def _sym_color(label, image_url):
    code_match = SYM_CODE.search(label)
    code = code_match.group(1) if code_match else ""
    stem = label[:code_match.start()].strip() if code_match else label
    stem = re.split(r"[-－]", stem, maxsplit=1)[0].strip()
    return {"name": label, "code": code, "stem": stem, "image_url": image_url}


SYM_MODEL_CODE = re.compile(r"^[A-Z]{2,3}\d{1,2}[A-Z][A-Z0-9]{1,2}$")


def sym_energy_label_codes(text, base_url):
    """SYM 能源標示只有圖片（alt 都是「能源標章」），認證型號（例如 HJ11U3）只出現在標示圖檔名，
    以及頁面 JSON-LD 的型號別名網址（/hj11u3 會轉址回車型頁）。兩邊各有缺漏（檔名 e-woo.webp、
    別名帶 -h 尾碼或少列一個），取聯集，只收符合認證型號格式的字串；不做 OCR。"""
    names = [
        urlsplit(_img_src(tag)).path.rsplit("/", 1)[-1].rsplit(".", 1)[0].rsplit("-", 1)[-1]
        for tag in re.findall(r"<img[^>]*>", _section(text, 'class="energymark"', ["</div>"]))
    ]
    host = urlsplit(base_url).hostname
    for block in re.findall(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", text, flags=re.S | re.I):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if not isinstance(item, dict) or item.get("@type") != "ItemList":
                continue
            for element in item.get("itemListElement") or []:
                parts = urlsplit(str(element.get("url", "")) if isinstance(element, dict) else "")
                if parts.hostname == host and parts.path.count("/") == 1:
                    names.append(re.sub(r"-[a-z]$", "", parts.path.strip("/"), flags=re.I))
    return sorted({name.upper() for name in names if SYM_MODEL_CODE.match(name.upper())})


def parse_sym_model(text, listing):
    """一頁可有多個版本（例如 ABS／標準），每個版本各為一筆官網車型。"""
    text = _strip_comments(text)
    base_url = listing["url"]
    tabs = [_text(tab) for tab in re.findall(r"<a[^>]*>(.*?)</a>", _section(text, 'class="butline"', ["</div>"]))]
    names = [_text(name) for name in re.findall(r"<div>(.*?)</div>", _section(text, 'class="typeabscba"', ['id="changtp-next"']), flags=re.S)]
    colors_area = _section(text, 'id="colorposition"', ['class="motoslide"', 'id="mobile_colorposition"'])
    color_groups = [
        [_text(label) for label in re.findall(r'<div class="text">(.*?)</div>', block, flags=re.S)]
        for block in _split_blocks(colors_area, r'<div class="colorchose')
    ]
    slides = _section(text, 'class="motoslide"', ['id="mobile_colorposition"'])
    image_groups = [
        [urljoin(base_url, _img_src(tag)) for tag in re.findall(r'<div class="x">\s*(<img[^>]*>)', block)]
        for block in _split_blocks(slides, r'<div class="picgroup')
    ]
    spec_area = _section(text, 'class="formtable"', ['id="jumpform-end"', "<footer"])
    spec_groups = [
        {_text(label): _text(value) for label, value in re.findall(r"<span>(.*?)</span>(.*?)</div>", block, flags=re.S)}
        for block in _split_blocks(spec_area, r'<div class="onef')
    ]
    variant_count = max(len(color_groups), len(image_groups), len(names), 1)
    # 一頁多版本（例如 ABS／CBS）時標示與版本無法對應，只列候選、不預填。
    label_codes = sym_energy_label_codes(text, base_url)
    entries = []
    for index in range(variant_count):
        labels = color_groups[index] if index < len(color_groups) else []
        images = image_groups[index] if index < len(image_groups) else []
        if labels and len(labels) != len(images):
            raise OfficialCatalogError(f"{listing['name']}：車色與圖片數量不一致，未採用。")
        specs = spec_groups[index] if index < len(spec_groups) else {}
        name = names[index] if index < len(names) else " ".join(
            part for part in (listing["name"], tabs[index] if index < len(tabs) else "") if part)
        entries.append({
            "source_key": listing["slug"] if variant_count == 1 else f"{listing['slug']}#{index + 1}",
            "source_url": base_url,
            "name": name or listing["name"],
            "variant": tabs[index] if index < len(tabs) else "",
            "category": listing.get("category", ""),
            "energy": "electric" if "電" in listing.get("category", "") or "電動馬達" in specs.get("引擎形式", "") else "gas",
            "official_label": listing.get("official_label", ""),
            "year_hint": _year_hint(name, *images),
            "displacement_cc": _number(specs.get("排氣量", "")),
            "power": specs.get("最大馬力", ""),
            "model_number": "、".join(label_codes) if variant_count == 1 else "",
            "model_number_candidates": label_codes if variant_count > 1 else [],
            "price": None,
            "price_note": "",
            "main_image_url": images[0] if images else listing.get("image_url", ""),
            "colors": [_sym_color(label, image) for label, image in zip(labels, images)],
            "specs": specs,
        })
    return entries


def parse_suzuki_list(text, base_url):
    text = _strip_comments(text)
    entries, seen = [], set()
    cards = list(re.finditer(r'<figure>\s*(<img[^>]*>)\s*</figure>\s*<h5[^>]*>((?:[^<]|<br\s*/?>)*)</h5>\s*<a href="([^"]*product/([^"/]+)/intro\.html)"', text))
    for index, match in enumerate(cards):
        slug = match.group(4)
        if slug in seen:
            continue
        seen.add(slug)
        card_end = cards[index + 1].start() if index + 1 < len(cards) else len(text)
        entries.append({
            "official_label": _ribbon(text[match.end():card_end]),
            "slug": slug,
            "url": urljoin(base_url, f"product/{slug}/style_price.html"),
            "name": _text(match.group(2)),
            "category": "",
            "image_url": urljoin(base_url, _img_src(match.group(1))),
        })
    return entries + parse_eready_list(text, base_url)


def eready_model_slug(url):
    """eReady 官網的車型頁（例如 eready-run-new.php）回傳 slug；首頁、配件、新聞等非車型頁回傳空字串。"""
    parts = urlsplit(url)
    if parts.scheme != "https" or (parts.hostname or "").lower() not in EREADY_HOSTS:
        return ""
    match = EREADY_MODEL_PATH.match(parts.path)
    if not match or EREADY_NON_MODEL.search(match.group(1)):
        return ""
    return match.group(1).lower()


def parse_eready_list(text, base_url):
    """SUZUKI 產品頁上連到 eReady 官網的電動車卡片；同一車型多個連結只取一筆，名稱與圖片以卡片為準。"""
    text = _strip_comments(text)
    found = {}
    for match in re.finditer(r'<a\b[^>]*?\bhref\s*=\s*(["\'])(.*?)\1', text, flags=re.S):
        slug = eready_model_slug(urljoin(base_url, html.unescape(match.group(2)).strip()))
        if not slug:
            continue
        card_start = text.rfind("<li", 0, match.start())
        card = text[card_start if card_start >= 0 else max(0, match.start() - 2000):match.start()]
        card_end = text.find("</li>", match.end())
        headings = [_text(value) for value in re.findall(r"<h5[^>]*>(.*?)</h5>", card, flags=re.S)]
        images = re.findall(r"<img[^>]*>", card)
        item = found.setdefault(slug, {
            "slug": f"eready:{slug}",
            "url": f"https://www.eready.com.tw/{slug}.php",
            "name": "", "category": "", "image_url": "", "official_label": "",
            "parser": "eready", "hosts": EREADY_HOSTS,
        })
        if not item["name"] and headings and headings[-1]:
            item["name"] = headings[-1]
            item["image_url"] = urljoin(base_url, _img_src(images[-1])) if images else ""
            item["official_label"] = _ribbon(text[match.end():card_end if card_end >= 0 else len(text)])
    for slug, item in found.items():
        item["name_from_card"] = bool(item["name"])
        item["name"] = item["name"] or slug
    return list(found.values())


def _ribbon(fragment):
    match = re.search(r'class="product-ribbon"><span>(.*?)</span>', fragment, flags=re.S)
    return _text(match.group(1)).upper() if match else ""


SUZUKI_CODE = re.compile(r"[（(]\s*([A-Za-z0-9]{2,4})\s*[)）]")


SUZUKI_CERTIFIED_CODE = re.compile(r"[（(]\s*([A-Za-z0-9]{3,15})\s*[)）]")


def suzuki_model_number(certified):
    """能源效率標示「認證車型 SUI 125 (UQ125DA)」取出 UQ125DA；括號內的型號長度與車色色碼（2–4 碼）不同，另用一個規則。"""
    codes = SUZUKI_CERTIFIED_CODE.findall(certified or "")
    return codes[-1].upper() if codes else ""


def _suzuki_color(label, image_url):
    code_match = SUZUKI_CODE.search(label)
    code = code_match.group(1).upper() if code_match else ""
    stem = re.split(r"[（(]", label, maxsplit=1)[0].strip()
    return {"name": label, "code": code, "stem": stem, "image_url": image_url}


def parse_suzuki_model(text, listing):
    text = _strip_comments(text)
    base_url = listing["url"]
    color_area = _section(text, 'id="color"', ['class="color-pager', 'id="spec"'])
    colors = [
        _suzuki_color(_attr(tag, "alt"), urljoin(base_url, _img_src(tag)))
        for tag in re.findall(r"<img[^>]*>", _section(color_area, "cycle-slideshow", ["</div>"]))
        if _attr(tag, "alt")
    ]
    specs = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", _section(text, 'id="spec"', ["<footer"]), flags=re.S):
        cells = [_text(cell) for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, flags=re.S)]
        if len(cells) == 2 and cells[0] and not cells[0].startswith("(") and cells[0] not in specs:
            specs[cells[0]] = cells[1]
    price_area = _section(text, 'id="color"', ['id="spec"'])
    price = _price(_text(price_area))
    kv = re.search(r'<img[^>]*src="([^"]*kv_[^"]*)"', text)
    return [{
        "source_key": listing["slug"],
        "source_url": base_url,
        "name": listing["name"],
        "variant": "",
        "category": "",
        "energy": "electric" if "電動" in specs.get("引擎形式", "") else "gas",
        "official_label": listing.get("official_label", ""),
        "year_hint": _year_hint(*(color["name"] for color in colors)),
        "displacement_cc": _number(specs.get("排氣量", "")),
        "power": specs.get("最大馬力") or specs.get("馬力", ""),
        "model_number": suzuki_model_number(specs.get("認證車型", "")),
        "price": price,
        "price_note": "不含牌險" if price and "不含牌險" in _text(price_area) else "",
        "main_image_url": urljoin(base_url, kv.group(1)) if kv else listing.get("image_url", ""),
        "colors": colors,
        "specs": specs,
    }]


EREADY_CODE = re.compile(r"\b([A-Z]{1,3}\d{2,4}[A-Z]{0,4})(?:\s+([A-Z]\d{1,2}))?\s*$")


def eready_model_number(certified):
    """認證車型「台鈴 eReady Run EV076S A1」取出型號「EV076S A1」；讀不到回傳空字串。"""
    match = EREADY_CODE.search(certified or "")
    return " ".join(part for part in match.groups() if part) if match else ""


def _eready_specs(text):
    """eReady 規格表：<th colspan> 為分組，兩欄為項目；rowspan 的後續列併入同一項目，重複項目名稱加上分組。"""
    specs = {}
    for table in re.findall(r"<table\b[^>]*>(.*?)</table>", text, flags=re.S):
        group, last = "", None
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, flags=re.S):
            cells = re.findall(r"<t([dh])([^>]*)>(.*?)</t[dh]>", row, flags=re.S)
            values = [_text(cell[2]) for cell in cells]
            if len(cells) == 1 and (cells[0][0] == "h" or "colspan" in cells[0][1]):
                group, last = values[0], None
            elif len(cells) == 2 and values[0]:
                key = values[0] if values[0] not in specs else f"{group}／{values[0]}"
                specs[key] = values[1]
                last = key if "rowspan" in cells[0][1] else None
            elif len(cells) == 1 and last and values[0]:
                specs[last] = f"{specs[last]} {values[0]}".strip()
    return specs


def parse_eready_model(text, listing):
    """eReady 車型頁是各款不同的行銷版型；只讀規格表與頁面標題。車色只在圖片中、沒有售價，因此不列車色與價格。"""
    text = _strip_comments(text)
    text = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "", text, flags=re.S | re.I)
    specs = _eready_specs(text)
    if not (specs.get("認證車型") or specs.get("最大功率")):
        raise OfficialCatalogError("找不到規格表（認證車型、最大功率），官網可能已改版。")
    title = re.search(r"<title[^>]*>(.*?)</title>", text, flags=re.S)
    title = _text(title.group(1)) if title else ""
    title_name = title.rsplit(" - ", 1)[-1].strip() if " - " in title else ""
    name = listing["name"] if listing.get("name_from_card") else (title_name or listing["name"])
    return [{
        "source_key": listing["slug"],
        "source_url": listing["url"],
        "site": "eready",
        "name": name,
        "variant": "",
        "category": listing.get("category", ""),
        "energy": "electric",
        "official_label": listing.get("official_label", ""),
        "year_hint": _year_hint(name),
        "displacement_cc": "",
        "power": specs.get("最大功率", ""),
        "power_label": "最大功率",
        "model_number": eready_model_number(specs.get("認證車型", "")),
        "price": None,
        "price_note": "",
        "main_image_url": listing.get("image_url", ""),
        "colors": [],
        "specs": specs,
    }]


MODEL_PARSERS = {"eready": parse_eready_model}


def listing_hosts(source, listing):
    """讀取車型頁用的網域；eReady 車型頁只允許 eReady 官網。"""
    return listing.get("hosts") or source["hosts"]


PARSERS = {
    "sym": (parse_sym_list, parse_sym_model),
    "suzuki": (parse_suzuki_list, parse_suzuki_model),
}


def content_hash(entry):
    """只以會影響判斷的欄位計算，避免官網排版調整造成誤報。"""
    relevant = {
        "name": entry.get("name"),
        "displacement_cc": entry.get("displacement_cc"),
        "power": entry.get("power"),
        "price": entry.get("price"),
        "official_label": entry.get("official_label", ""),
        "specs": entry.get("specs", {}),
        "main_image": (entry.get("main_image_url"), entry.get("main_image_fingerprint", "")),
        "colors": sorted((color["code"] or color["name"], color["image_url"], color.get("image_fingerprint", ""))
                         for color in entry.get("colors", [])),
    }
    return hashlib.sha256(json.dumps(relevant, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def describe_changes(before, after):
    """比對上次確認與目前官網內容，回傳可讀的差異清單。"""
    if not before:
        return []
    changes = []
    old_colors = {color["code"] or color["name"]: color for color in before.get("colors", [])}
    new_colors = {color["code"] or color["name"]: color for color in after.get("colors", [])}
    added = [new_colors[key]["name"] for key in new_colors if key not in old_colors]
    removed = [old_colors[key]["name"] for key in old_colors if key not in new_colors]
    if added:
        changes.append("新增車色：" + "、".join(added))
    if removed:
        changes.append("官網已移除車色：" + "、".join(removed))
    replaced = [new_colors[key]["name"] for key in new_colors
                if key in old_colors and _image_changed(old_colors[key], new_colors[key])]
    if replaced:
        changes.append("車色圖片更換（可能改款或改外觀）：" + "、".join(replaced))
    if _image_changed({"image_url": before.get("main_image_url"), "image_fingerprint": before.get("main_image_fingerprint")},
                      {"image_url": after.get("main_image_url"), "image_fingerprint": after.get("main_image_fingerprint")}):
        changes.append("官網主圖更換")
    for field, label in (("official_label", "官網標籤"), ("name", "官網名稱"), ("displacement_cc", "排氣量"), ("power", "馬力"), ("price", "建議售價")):
        if (before.get(field) or "") != (after.get(field) or ""):
            changes.append(f"{label}：{before.get(field) or '—'} → {after.get(field) or '—'}")
    old_specs, new_specs = before.get("specs", {}), after.get("specs", {})
    # 已在上方欄位列出的規格不重複；eReady 的「馬力」欄位取自「最大功率」。
    shown = {"排氣量", after.get("power_label")} if after.get("power_label") else {"排氣量", "最大馬力", "馬力"}
    spec_changes = [f"{label}：{old_specs.get(label) or '—'} → {new_specs.get(label) or '—'}"
                    for label in dict.fromkeys([*old_specs, *new_specs])
                    if label not in shown and old_specs.get(label) != new_specs.get(label)]
    if spec_changes:
        changes.append("規格變更：" + "；".join(spec_changes[:8]) + ("…" if len(spec_changes) > 8 else ""))
    return changes


def _image_changed(old, new):
    """網址不同，或同網址但版本標記不同才算更換；任一邊沒取得標記時不下結論。"""
    if (old.get("image_url") or "") != (new.get("image_url") or ""):
        return True
    old_mark, new_mark = old.get("image_fingerprint") or "", new.get("image_fingerprint") or ""
    return bool(old_mark and new_mark and old_mark != new_mark)


# ---------- 車型與車色對應 ----------

def _norm(value):
    value = unicodedata.normalize("NFKC", str(value or "")).lower()
    return re.sub(r"[\s\-_/．.·()（）]+", "", value)


CODE_SEPARATORS = re.compile(r"[、,，;；/\s]+")


def _code_key(value):
    return re.sub(r"[\s\-_]+", "", unicodedata.normalize("NFKC", str(value or ""))).upper()


def official_model_codes(entry):
    """官網型號：單一版本頁的 model_number（可多個，以「、」分隔）；多版本頁只有候選。回傳 (型號, 是否確定)。"""
    codes = [code for code in CODE_SEPARATORS.split(entry.get("model_number") or "") if code]
    if codes:
        return codes, True
    return list(entry.get("model_number_candidates") or []), False


def system_model_codes(model):
    """系統車型的原廠型號：啟用的「適用原廠型號」，沒有時用車型的型號欄位。"""
    manager = getattr(model, "factory_model_codes", None)
    codes = [code.code for code in manager.all() if code.active] if manager is not None else []
    if not codes:
        codes = [code for code in CODE_SEPARATORS.split(getattr(model, "model_number", "") or "") if code]
    return codes


def code_match(entry, model):
    """官網型號與系統車型的型號是否相符："exact"（確定型號相符）、"candidate"（多版本頁候選之一）或 ""。"""
    codes, certain = official_model_codes(entry)
    official = {_code_key(code) for code in codes}
    if not official or not official & {_code_key(code) for code in system_model_codes(model)}:
        return ""
    return "exact" if certain else "candidate"


def suggest_vehicle_models(entry, candidates):
    """型號相符排第一，其次依名稱相似度；只是預設選項，必須由人確認對應。"""
    official = _norm(re.sub(r"^\s*20\d{2}\s*", "", entry.get("name", "")))
    official_cc = float(entry["displacement_cc"]) if entry.get("displacement_cc") else None
    scored = []
    for model in candidates:
        match = code_match(entry, model)
        name = _norm(model.name)
        if not name and not match:
            continue
        # 同名不同排氣量（例如 125／158）不建議，避免誤選；型號完全相符時以型號為準。
        if match != "exact" and official_cc and model.displacement_cc and abs(model.displacement_cc - official_cc) > 3:
            continue
        if name and name == official:
            score = 2
        elif name and (name in official or official in name):
            score = 1
        else:
            score = 0
        if match == "exact":
            score += 10
        elif match == "candidate" and score:
            score += 5
        if not score:
            continue
        scored.append((score, model.model_year or 0, model))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2].pk))
    return [model for _, _, model in scored]


def _same_color_name(name, official):
    return name in {_norm(official.get("stem")), _norm(official.get("name"))}


def _narrow_code_hits(name, code_hits, official_colors):
    """T-446：官網同一色碼用在多個色（例如「消光黑(YKV) 23年式」與「冷勁黑(YKV)」）時，再用色名區分；
    唯一對上才縮小為該筆，仍分不出來就原樣回傳（不猜）。"""
    if len(code_hits) > 1:
        named = [index for index in code_hits if _same_color_name(name, official_colors[index])]
        if len(named) == 1:
            return named
    return code_hits


def match_colors(official_colors, system_colors):
    """回傳 {系統車色 pk: 官網車色}；只接受雙向唯一的對應，其餘不猜。"""
    candidates = {}
    for color in system_colors:
        name = _norm(color.name)
        system_code = _code_key(getattr(color, "code", ""))
        hits, code_hits = [], []
        for index, official in enumerate(official_colors):
            code = _norm(official.get("code"))
            official_code = _code_key(official.get("code"))
            # T-223 起色碼存在車色的色碼欄，不再寫在色名裡；兩種寫法都比對。兩邊都有色碼卻不同時，同名也不算。
            if system_code and official_code:
                if system_code == official_code:
                    code_hits.append(index)
            elif (code and code in name) or _same_color_name(name, official):
                hits.append(index)
        candidates[color.pk] = sorted(_narrow_code_hits(name, code_hits, official_colors) + hits)
    usage = {}
    for hits in candidates.values():
        for index in hits:
            usage[index] = usage.get(index, 0) + 1
    return {
        pk: official_colors[hits[0]]
        for pk, hits in candidates.items()
        if len(hits) == 1 and usage[hits[0]] == 1
    }


def compare_with_model(entry, model):
    """卡片並排對照官網與系統車型的型號、車色色碼；mismatch 為 True 的列要標出不一致。"""
    official_codes, certain = official_model_codes(entry)
    system_codes = system_model_codes(model)
    official_keys, system_keys = {_code_key(c) for c in official_codes}, {_code_key(c) for c in system_codes}
    if not official_keys or not system_keys:
        model_note = "官網未列型號" if not official_keys else "系統未填型號"
    elif (official_keys == system_keys) if certain else bool(official_keys & system_keys):
        model_note = ""
    else:
        model_note = "部分相同" if official_keys & system_keys else "型號不同"
    model_row = {"label": "型號", "official": "、".join(official_codes), "system": "、".join(system_codes),
                 "note": model_note, "mismatch": bool(model_note)}

    system_colors = [color for color in model.colors.all() if color.active]
    official_colors = entry.get("colors", [])
    # T-471：與 match_colors 一致，官網同一色碼出現多次時先用色名區分；唯一對上的系統車色保留給該筆官網色。
    # 分不出來（或多個系統車色搶同一筆）時不保留，照舊由第一筆同色碼的官網色取用。
    claims = {}
    for color in system_colors:
        system_code = _code_key(color.code)
        code_hits = [index for index, official in enumerate(official_colors)
                     if system_code and _code_key(official.get("code")) == system_code]
        narrowed = _narrow_code_hits(_norm(color.name), code_hits, official_colors)
        if len(code_hits) > 1 and len(narrowed) == 1:
            claims.setdefault(narrowed[0], []).append(color)
    reserved = {index: colors[0] for index, colors in claims.items() if len(colors) == 1}
    used, rows = {color.pk for color in reserved.values()}, []
    for index, official in enumerate(official_colors):
        official_code = _code_key(official.get("code"))
        names = {_norm(official.get("stem")), _norm(official.get("name"))}
        match = reserved.get(index) or next((c for c in system_colors if c.pk not in used and official_code
                                             and _code_key(c.code) == official_code), None)
        match = match or next((c for c in system_colors if c.pk not in used and _norm(c.name) in names), None)
        if match is None:
            note = "系統沒有"
        else:
            used.add(match.pk)
            system_code = _code_key(match.code)
            note = "" if system_code == official_code else (
                "系統未填色碼" if not system_code else "官網未列色碼" if not official_code else "色碼不同")
        official_label = " ".join(part for part in (official.get("stem") or official["name"], official.get("code")) if part)
        rows.append({"label": "車色", "official": official_label, "system": match.label if match else "",
                     "note": note, "mismatch": bool(note)})
    for color in system_colors:
        if color.pk not in used:
            rows.append({"label": "車色", "official": "", "system": color.label, "note": "官網沒有", "mismatch": True})
    return {"rows": [model_row, *rows], "mismatches": sum(row["mismatch"] for row in [model_row, *rows])}


BRAKE_TYPES = (
    # (必須都出現的字, 型式)；先比對較具體的寫法。
    (("ABS", "三碟"), "abs_triple_disc"),
    (("ABS", "雙碟"), "abs_dual_disc"),
    (("CBS", "雙碟"), "cbs_dual_disc"),
    (("前碟後鼓",), "front_disc_rear_drum"),
    (("CBS", "碟"), "cbs_disc"),
    (("CBS", "鼓"), "cbs_drum"),
    (("ABS",), "abs_disc"),
)


def guess_model_type(*names):
    """依官網名稱推測型式（ABS／CBS、碟／鼓）；只有一種可能時才回傳，其他留空由人選。"""
    text = unicodedata.normalize("NFKC", " ".join(name or "" for name in names)).upper()
    for words, value in BRAKE_TYPES:
        if all(word in text for word in words):
            return value
    if "CBS" in text:
        return ""
    has_disc, has_drum = "碟" in text, "鼓" in text
    if has_disc != has_drum:
        return "disc" if has_disc else "drum"
    return ""


def fillable_colors(link):
    """已對應車型中，啟用、尚無圖片且可唯一對應官網圖片的車色。"""
    if not link.vehicle_model_id:
        return []
    system_colors = [color for color in link.vehicle_model.colors.all() if color.active]
    matches = match_colors(link.data.get("colors", []), system_colors)
    return [(color, matches[color.pk]) for color in system_colors
            if color.pk in matches and not color.catalog_image and matches[color.pk].get("image_url")]


# ---------- 從官網建立車型 ----------

def _without_code(label, code):
    if not code:
        return label
    stripped = re.sub(rf"[（(]?\s*(?<![A-Za-z0-9]){re.escape(code)}(?![A-Za-z0-9])\s*[)）]?", " ", label, flags=re.I)
    return re.sub(r"\s+", " ", stripped).strip() or label


def official_color_initials(entry):
    """車色預填名稱與色碼（T-239）：色名不重複時用簡名（去除色號與配色說明），否則用官網全名去掉色碼；
    色碼另填到色碼欄，畫面才不會顯示成「名稱 色碼 色碼」。"""
    colors = entry.get("colors", [])
    stems = [color.get("stem") or color["name"] for color in colors]
    unique = len({_norm(stem) for stem in stems}) == len(stems)
    rows = []
    for color, stem in zip(colors, stems):
        code = "".join((color.get("code") or "").split()).upper()[:20]
        rows.append({"name": stem if unique else _without_code(color["name"], code), "code": code})
    return rows


def model_prefill(link, base_model=None):
    """新增機種／年式表單的預填值；只是起點，儲存前由人確認、可修改。"""
    from datetime import date

    entry = link.data
    initial = {"active": False}
    # 既有資料（T-239 前抓的）只有 specs 的認證車型，沒有 model_number 欄位。
    official_number = entry.get("model_number") or suzuki_model_number(entry.get("specs", {}).get("認證車型", ""))
    if base_model:
        initial.update({
            "existing_family": base_model.family_id,
            "brand": base_model.brand,
            "energy_type": base_model.energy_type,
            "name": base_model.family.name if base_model.family_id else base_model.name,
            "model_code": base_model.model_code,
            "electric_registration_class": base_model.electric_registration_class,
            # 改款通常換型號：官網有型號時用官網的新型號，沒有才沿用舊年式。
            "model_number": official_number or "、".join(
                base_model.factory_model_codes.filter(active=True).order_by("code").values_list("code", flat=True)
            ) or base_model.model_number,
        })
    else:
        brands = list(brand_models(link.brand).values_list("brand", flat=True))
        name = re.sub(r"^\s*20\d{2}\s*[-－]?\s*", "", entry.get("name", ""))
        initial.update({
            "brand": (_eready_brand() if entry.get("site") == "eready" else "")
            or (max(set(brands), key=brands.count) if brands else SOURCES[link.brand]["label"]),
            "energy_type": "electric" if entry.get("energy") == "electric" else "gas",
            "name": re.sub(r"^全新\s*", "", name).strip(),
        })
        if official_number:
            initial["model_number"] = official_number
        model_type = guess_model_type(entry.get("name", ""), entry.get("variant", ""))
        if model_type:
            initial["model_code"] = model_type
    base_year = base_model.model_year if base_model else None
    initial["model_year"] = entry.get("year_hint") or (base_year + 1 if base_year else date.today().year)
    if entry.get("displacement_cc") and initial["energy_type"] == "gas":
        initial["displacement_cc"] = round(float(entry["displacement_cc"]))
    power = re.search(r"(\d+(?:\.\d+)?)\s*kw", entry.get("power", ""), flags=re.I)
    if power and initial["energy_type"] != "gas":
        initial["motor_power_kw"] = power.group(1)
    return initial, official_color_initials(entry)


def _eready_brand():
    """品牌主檔有 eReady（名稱或別名、啟用中）才用；否則沿用 SUZUKI 的預設品牌。"""
    from sales.models import VehicleBrand
    from sales.services.vehicle_brands import canonical_vehicle_brand_name

    brand = VehicleBrand.objects.filter(name__iexact=canonical_vehicle_brand_name("eReady"), active=True).first()
    return brand.name if brand else ""


# ---------- 背景檢查 ----------

def brand_models(brand):
    from sales.models import VehicleModel
    from sales.services.vehicle_brands import vehicle_brand_search_q

    query = vehicle_brand_search_q(SOURCES[brand]["brand_query"])
    for extra in SOURCES[brand].get("extra_brand_queries", ()):
        query |= vehicle_brand_search_q(extra)
    return VehicleModel.objects.filter(query).order_by("name", "-model_year", "pk")


def active_check(brand):
    from sales.models import OfficialCatalogCheck

    cutoff = timezone.now() - timezone.timedelta(seconds=STALE_AFTER_SECONDS)
    return OfficialCatalogCheck.objects.filter(
        brand=brand, status__in=("queued", "running"), updated_at__gte=cutoff,
    ).order_by("-created_at").first()


def run_official_catalog_check(check_id):
    """RQ 背景工作；逐頁讀取，單頁失敗只記錄錯誤，不影響其他車型。"""
    from sales.models import OfficialCatalogCheck

    check = OfficialCatalogCheck.objects.get(pk=check_id)
    if check.status != "queued":
        return
    source = SOURCES[check.brand]
    list_parser, model_parser = PARSERS[check.brand]
    check.status, check.started_at = "running", timezone.now()
    check.save(update_fields=["status", "started_at", "updated_at"])
    errors = []
    try:
        listings = list_parser(fetch_page(source["list_url"], source["hosts"]), source["list_url"])
        if not listings:
            raise OfficialCatalogError("官網產品列表沒有讀到任何車型，可能已改版。")
    except OfficialCatalogError as exc:
        _finish(check, "failed", [f"產品列表：{exc}"], 0)
        _notify_automatic(check, {}, [f"產品列表：{exc}"], failed=True)
        return
    except Exception:
        logger.exception("official_catalog_list_failed check=%s", check.pk)
        _finish(check, "failed", ["產品列表：解析失敗，官網可能已改版。"], 0)
        _notify_automatic(check, {}, ["產品列表：解析失敗，官網可能已改版。"], failed=True)
        return
    OfficialCatalogCheck.objects.filter(pk=check.pk).update(pages_total=len(listings), updated_at=timezone.now())
    seen, found, failed_slugs, summary = set(), 0, set(), {}
    for number, listing in enumerate(listings, start=1):
        try:
            time.sleep(REQUEST_DELAY)
            parser = MODEL_PARSERS.get(listing.get("parser"), model_parser)
            page_hosts = listing_hosts(source, listing)
            entries = parser(fetch_page(listing["url"], page_hosts), listing)
            for entry in entries:
                # 圖片可能在 SUZUKI 官網（eReady 卡片圖），兩邊原廠網域都允許。
                add_image_fingerprints(entry, source["hosts"] | page_hosts)
                outcome = _upsert_entry(check, entry)
                if outcome:
                    summary.setdefault(outcome, []).append(entry["name"])
                seen.add(entry["source_key"])
                found += 1
        except OfficialCatalogError as exc:
            failed_slugs.add(listing["slug"])
            errors.append(f"{listing['name']}：{exc}")
        except Exception:
            logger.exception("official_catalog_page_failed check=%s url=%s", check.pk, listing["url"])
            failed_slugs.add(listing["slug"])
            errors.append(f"{listing['name']}：解析失敗，官網可能已改版。")
        OfficialCatalogCheck.objects.filter(pk=check.pk).update(pages_done=number, updated_at=timezone.now())
    _mark_missing(check.brand, seen, failed_slugs)
    _finish(check, "succeeded", errors, found)
    _notify_automatic(check, summary, errors)
    return summary


def _upsert_entry(check, entry):
    """回傳 "new"（首次出現或忽略後又變動）、"changed"（已對應車型內容變動）或 None。"""
    from sales.models import OfficialCatalogModel

    now = timezone.now()
    digest = content_hash(entry)
    with transaction.atomic():
        link, created = OfficialCatalogModel.objects.select_for_update().get_or_create(
            brand=check.brand, source_key=entry["source_key"],
            defaults={"source_url": entry["source_url"], "name": entry["name"], "data": entry,
                      "content_hash": digest, "last_seen_at": now, "last_check": check},
        )
        if created:
            return "new"
        previous = link.content_hash
        link.source_url, link.name, link.data = entry["source_url"], entry["name"], entry
        link.content_hash, link.last_seen_at, link.last_check, link.missing = digest, now, check, False
        link.save(update_fields=["source_url", "name", "data", "content_hash", "last_seen_at",
                                 "last_check", "missing", "updated_at"])
    if previous == digest:
        return None
    if link.vehicle_model_id:
        return "changed" if digest != link.acknowledged_hash else None
    return "new" if link.ignored_hash else None


def _notify_automatic(check, summary, errors, failed=False):
    """只有排程自動檢查才通知 admin；手動檢查的人就在畫面上。"""
    from django.contrib.auth import get_user_model
    from sales.services.notifications import notify

    if check.requested_by_id:
        return
    new, changed = summary.get("new", []), summary.get("changed", [])
    if not (new or changed or errors):
        return
    admin = get_user_model().objects.filter(username="admin", is_superuser=True, is_active=True).first()
    if not admin:
        return
    label = SOURCES[check.brand]["label"]
    if failed:
        title = f"{label} 官網每週檢查失敗"
    else:
        title = f"{label} 官網有 {len(new)} 款新出現、{len(changed)} 款有變動"
    lines = []
    if new:
        lines.append("新出現：" + "、".join(new[:10]) + ("…" if len(new) > 10 else ""))
    if changed:
        lines.append("有變動：" + "、".join(changed[:10]) + ("…" if len(changed) > 10 else ""))
    if errors:
        lines.append(f"讀取失敗 {len(errors)} 頁：" + "；".join(errors[:3]))
    lines.append("請到 資料維護區 → 原廠車型比對 查看並確認。")
    notify("official_catalog_check", None, title, "\n".join(lines), recipients=[admin], dedupe_suffix=str(check.pk))


def run_scheduled_checks(brands=None):
    """排程入口：逐一建立自動檢查並同步執行；已有進行中的檢查則略過。"""
    from sales.models import OfficialCatalogCheck

    results = {}
    for brand in brands or SOURCES:
        if active_check(brand):
            results[brand] = "skipped"
            continue
        check = OfficialCatalogCheck.objects.create(brand=brand)
        run_official_catalog_check(check.pk)
        check.refresh_from_db()
        results[brand] = check
    return results


def _mark_missing(brand, seen, uncertain_slugs):
    """官網列表不再出現的車型標示為已下架；讀取失敗的頁面不下結論。"""
    from sales.models import OfficialCatalogModel

    for link in OfficialCatalogModel.objects.filter(brand=brand, missing=False).exclude(source_key__in=seen):
        if link.source_key.split("#", 1)[0] in uncertain_slugs:
            continue
        link.missing = True
        link.save(update_fields=["missing", "updated_at"])


def _finish(check, status, errors, found):
    from sales.models import OfficialCatalogCheck

    OfficialCatalogCheck.objects.filter(pk=check.pk).update(
        status=status, finished_at=timezone.now(), entries_found=found,
        errors=errors[:MAX_ERRORS], error_count=len(errors), updated_at=timezone.now(),
    )
