"""訂單圖片的瀏覽器快取（T-470，使用者 2026-12-08 選 A 案：每次向伺服器確認）。

縮圖（?size=thumb）、放大版（?size=view）、裁切圖（?card=1）這些「衍生圖」改成 private, no-cache 加 ETag／Last-Modified：
瀏覽器可以留著，但每次使用前都要先問伺服器；伺服器照舊做完整的登入與權限檢查，內容沒變才回 304（不帶內容）。

- ETag 由檔名、大小、修改時間、輸出版本（含裁切參數）與部署版本算出，不必先產生圖片；換檔、改裁切、升版都會換。
- 原檔、PDF、下載照舊 private, no-store（使用者 Q5 選「不存」），同一頁再放大由 document-previews.js 留 blob。
- ScreenAccessMiddleware 只對帶 REVALIDATE_ATTR 的回應不補 no-store；其他回應不受影響。
- 裁切圖（card=1）另放 Django 快取一天，key 就是 ETag（正式 Redis 沒設 maxmemory、noeviction，一定設 TTL）。
"""
import hashlib
import json

from django.core.cache import cache
from django.utils.cache import get_conditional_response
from django.utils.http import http_date

REVALIDATE_ATTR = "dmis_revalidate_cache"
CACHE_CONTROL = "private, no-cache"
RENDER_CACHE_SECONDS = 24 * 60 * 60


def _stamp(file_field):
    storage, name = file_field.storage, file_field.name
    try:
        return storage.size(name), storage.get_modified_time(name)
    except (OSError, NotImplementedError, ValueError):
        return None


def validators(file_field, *parts):
    """(etag, last_modified)；讀不到檔案資訊時 (None, None)，呼叫端照舊 no-store。"""
    from config.app_version import get_app_version

    stamp = _stamp(file_field)
    if stamp is None:
        return None, None
    size, modified = stamp
    raw = json.dumps([file_field.name, size, modified.timestamp(), get_app_version(), *parts],
                     ensure_ascii=False, sort_keys=True, default=str)
    return f'"{hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]}"', modified


def mark(response, etag, last_modified):
    """衍生圖的回應標頭：private, no-cache 加 ETag／Last-Modified，並告訴 ScreenAccessMiddleware 不要補 no-store。"""
    response["Cache-Control"] = CACHE_CONTROL
    response["ETag"] = etag
    response["Last-Modified"] = http_date(last_modified.timestamp())
    response["X-Content-Type-Options"] = "nosniff"
    if "Pragma" in response:
        del response["Pragma"]
    setattr(response, REVALIDATE_ATTR, True)
    return response


def not_modified(request, etag, last_modified):
    """瀏覽器手上的版本還是最新：回 304；否則 None。呼叫前必須已做完與原檔相同的權限檢查。"""
    if not etag:
        return None
    response = get_conditional_response(request, etag=etag, last_modified=int(last_modified.timestamp()))
    if response is None or response.status_code != 304:
        return None
    return mark(response, etag, last_modified)


def card_bytes(etag, thumb_etag, render):
    """裁切圖（?card=1）；thumb_etag 不是 None 時給縮圖格用的長邊 640 版（?card=1&size=thumb）。兩種都快取一天。"""
    from sales.services.file_thumbnail import shrink_bytes

    def full():
        return cached_render(etag, "card", render)

    if thumb_etag is None:
        return full()

    def small():
        data = full()
        return (shrink_bytes(data) or data) if data else None

    return cached_render(thumb_etag, "card-thumb", small)


def cached_render(etag, variant, produce):
    """以 ETag 當 key 快取產生好的圖片一天；produce 回傳 None（照舊給原檔）時不快取，下次再試。etag 為 None 時不快取。"""
    if not etag:
        return produce()
    key = f"derived-image:{variant}:{etag.strip(chr(34))}"
    cached = cache.get(key)
    if cached:
        return cached
    data = produce()
    if data:
        cache.set(key, data, timeout=RENDER_CACHE_SECONDS)
    return data
