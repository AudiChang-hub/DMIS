"""報表中心快取（T-281 g，使用者 2026-11-21 選 A；T-374 改良，使用者 2026-12-01 選 T-371 方案 B）。

報表中心首頁一次算 4 張卡片，兩條依匯入列 JSON 分類的 SQL 各約 650ms（正式站 2.35.1 共 1.9 秒）。

- 快取後端沿用專案的 default cache（正式站 Redis，與營運總表同一套）；本機與測試是 LocMem。
- 快取三種內容（T-374 起）：
  - cards：圖卡結果；
  - records：明細的 context（分頁物件只留筆數與當頁資料）；
  - fragment：圖卡區 HTML。key 另含呼叫端給的畫面輸入（使用者實際的權限判斷結果、可否編輯、revision、
    篩選、focus、查詢字串），權限不同就不共用，避免別人看到不屬於他的按鈕。
- key＝種類＋報表 id＋版號（CURRENT_VERSION 與程式雜湊）＋設定與篩選等輸入＋今天日期（年齡分組依今天計算）
  ＋資料指紋。
- 資料指紋：這類內容會讀到的每張資料表各算一個指紋。表的清單＝固定的預設清單（常用頁實際讀的表）
  ＋執行時從 SQL 擷取、累積記在快取裡的表。PostgreSQL 用「筆數＋全部列的 ctid／xmin」：任何新增、刪除、
  修改（含 QuerySet.update()、批次寫入、同一交易內的連續修改）都會改變；SQLite（本機、測試）直接雜湊整張表的內容。
  其他資料庫不快取。
- 第一次計算就存（T-374 拿掉兩段式）：指紋在計算「前」量，結果存在這個指紋底下；計算途中有人改資料，
  下一次量到的指紋不同就會重算，不會把舊結果存到新指紋底下。計算時讀到清單外的表，這次不存、把表加進清單，
  下一次起就涵蓋。
- 同一頁請求內（`page_scope`）每張表的指紋只量一次，三種內容共用。
- `REPORT_CARD_CACHE_SECONDS = 0` 可關閉；快取服務出錯時直接重算，不影響頁面。

同一請求內共用相同 SQL（`shared_queries`）：同一頁的卡片範圍相同時，合計 COUNT／SUM 與相同的分組查詢只跑一次。
"""
import copy
import hashlib
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar

from django.apps import apps
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone

CACHE_VERSION = 2
DEFAULT_SECONDS = 3600
DEPENDENCY_SECONDS = 86400
# 常用頁（總車輛銷售、電動車／油車銷售統計）實際讀到的表，第一次計算前就量得到指紋（T-374）。
# 分類規則在同一請求內有快取，SQL 不一定每次出現，所以固定列入。
CARD_TABLES = (
    "sales_legacyimportrow", "sales_legacysalessnapshot", "sales_reportclassification", "sales_salesorder",
    "sales_salessource", "sales_vehiclemodel",
)
DEFAULT_TABLES = {
    "cards": CARD_TABLES,
    "records": CARD_TABLES + ("sales_orderoperationsprofile", "sales_paymentrecord", "sales_vehiclecolor", "sales_vehicleinventory",
                                "sales_vehiclemodelfamily"),  # T-407：明細的車種名稱讀機種主檔
}
# 圖卡區 HTML 由圖卡結果加上畫面輸入組成；畫面上的說明文字可由管理頁覆寫（site_text）。
FRAGMENT_TABLES = ("sales_sitetextoverride",)
ALWAYS_DEPENDS_ON = ("sales_reportclassification",)

_shared = ContextVar("report_shared_queries", default=None)
_fingerprints = ContextVar("report_table_fingerprints", default=None)
_IDENTIFIER = re.compile(r'"([A-Za-z0-9_]+)"')


@contextmanager
def shared_queries():
    """同一次 results() 內，SQL 與參數完全相同的查詢只執行一次。"""
    token = _shared.set({})
    try:
        yield
    finally:
        _shared.reset(token)


def shared(kind, queryset, compute):
    memo = _shared.get()
    if memo is None:
        return compute()
    try:
        sql, params = queryset.query.sql_with_params()
    except Exception:  # 空範圍（.none()）等無法產生 SQL 的情況照原本方式執行
        return compute()
    key = (kind, sql, repr(params))
    if key not in memo:
        memo[key] = compute()
    return copy.deepcopy(memo[key])


@contextmanager
def page_scope():
    """一次頁面請求（或一次預熱）內，每張表的指紋只量一次；量的時間點在第一次查快取之前（T-374）。"""
    token = _fingerprints.set({})
    try:
        yield
    finally:
        _fingerprints.reset(token)


def _table_names():
    return {model._meta.db_table for model in apps.get_models(include_auto_created=True)}


@contextmanager
def capture_tables(found):
    known = _table_names()

    def wrapper(execute, sql, params, many, context):
        found.update(name for name in _IDENTIFIER.findall(sql) if name in known)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper):
        yield


def _measure(tables):
    quote = connection.ops.quote_name
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            parts = ", ".join(
                f"(SELECT count(*)::text || ':' || coalesce(md5(string_agg(ctid::text || ':' || xmin::text, ',' ORDER BY ctid)), '') "
                f"FROM {quote(name)})" for name in tables)
            if not parts:
                return {}
            cursor.execute(f"SELECT {parts}")
            return dict(zip(tables, (str(value) for value in cursor.fetchone())))
        values = {}
        for name in tables:
            cursor.execute(f"SELECT * FROM {quote(name)} ORDER BY rowid")
            values[name] = hashlib.sha256(repr(cursor.fetchall()).encode()).hexdigest()
        return values


def data_version(tables):
    """這些資料表目前內容的指紋；不支援的資料庫回傳 None（不快取）。在 page_scope 內同一張表只量一次。"""
    if connection.vendor not in ("postgresql", "sqlite"):
        return None
    known = _table_names()
    tables = sorted(name for name in set(tables) if name in known)
    memo = _fingerprints.get()
    if memo is None:
        values = _measure(tables)
    else:
        missing = [name for name in tables if name not in memo]
        if missing:
            memo.update(_measure(missing))
        values = memo
    return hashlib.sha256(json.dumps([tables, [values[name] for name in tables]]).encode()).hexdigest()[:32]


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:32]


def _get(key):
    try:
        return cache.get(key)
    except Exception:
        return None


def _set(key, value, seconds):
    try:
        cache.set(key, value, seconds)
    except Exception:
        pass


def _seconds(report_id):
    seconds = getattr(settings, "REPORT_CARD_CACHE_SECONDS", DEFAULT_SECONDS)
    if not seconds or report_id is None or connection.vendor not in ("postgresql", "sqlite"):
        return 0
    return seconds


def _base(kind, report_id, parts):
    from config.app_version import get_app_version
    from config.release_notes import CURRENT_VERSION

    return _digest([CACHE_VERSION, CURRENT_VERSION, get_app_version(), kind, report_id, parts, timezone.localdate()])


def _dependency_key(kind):
    return f"report-{kind}:deps:v{CACHE_VERSION}"


def tables_for(kind):
    """這類內容目前要量指紋的表：預設清單＋執行時累積的表。"""
    return sorted(set(DEFAULT_TABLES[kind]) | set(_get(_dependency_key(kind)) or ()))


def current_version(kind="cards"):
    """圖卡資料目前的指紋（預熱判斷「資料改了沒」用）；在 page_scope 內不重量。"""
    return data_version(tables_for(kind))


def _cached(kind, report_id, parts, compute, prepare=None):
    seconds = _seconds(report_id)
    if not seconds:
        return compute()
    stored_tables = _get(_dependency_key(kind))
    tables = set(DEFAULT_TABLES[kind]) | set(stored_tables or ())
    version = data_version(tables)  # 計算前量
    if not version:
        return compute()
    key = f"report-{kind}:{_base(kind, report_id, parts)}:{version}"
    hit = _get(key)
    if hit is not None:
        return hit
    read = set(ALWAYS_DEPENDS_ON)
    with capture_tables(read):
        value = compute()
    if stored_tables is None or not read <= set(stored_tables):
        _set(_dependency_key(kind), sorted(tables | read), DEPENDENCY_SECONDS)
    if read <= tables:
        _set(key, prepare(value) if prepare else value, seconds)
    return value


def cached_results(report_id, config, filters, retain_candidates, compute):
    return _cached("cards", report_id, [config, filters, bool(retain_candidates)], compute)


def _slim_records(context):
    """分頁物件只留筆數、頁數與當頁資料；不把整個範圍的 pk 查詢一起存進快取。"""
    page = context.get("records_page")
    if page is None:
        return context
    paginator = copy.copy(page.paginator)
    paginator.count, paginator.num_pages = page.paginator.count, page.paginator.num_pages
    paginator.object_list = ()
    page = copy.copy(page)
    page.paginator = paginator
    page.object_list = list(page.object_list)
    return {**context, "records_page": page}


def cached_records(report_id, config, filters, page_number, compute):
    return _cached("records", report_id, [config, filters, str(page_number)], compute, prepare=_slim_records)


def cached_fragment(report_id, parts, compute):
    """圖卡區 HTML：parts 必須涵蓋所有影響畫面的輸入；資料指紋沿用圖卡的表再加說明文字覆寫表。"""
    seconds = _seconds(report_id)
    if not seconds:
        return compute()
    version = data_version(set(tables_for("cards")) | set(FRAGMENT_TABLES))  # 計算前量
    if not version:
        return compute()
    key = f"report-fragment:{_base('fragment', report_id, parts)}:{version}"
    hit = _get(key)
    if hit is not None:
        return hit
    value = compute()
    _set(key, value, seconds)
    return value
