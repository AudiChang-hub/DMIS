"""證件照的畫面預覽（T-423，使用者 2026-12-04 選 A 案）。

訂單頁與建單精靈的證件預覽原本直接下載手機原圖（3–4 MB），網路不穩時容易傳到一半中斷（T-413）。
畫面上的卡片、調整裁切視窗與放大鏡本來就只用到長邊 2000px（id-crop-editor.js 的 SOURCE_MAX），
所以預覽改給長邊 2000 的縮圖，清晰度與原本相同。

- 第一次讀取時產生，放在 Django 快取 7 天（不改資料庫、不在 media 新增檔案）；換照片時檔名／大小／時間不同，自然換 key。
- 已套用 EXIF 方向轉正、JPEG、不帶 EXIF（也去掉 GPS 等拍攝資訊）。
- 原圖不比 2000 大、讀不到或壞檔時回傳 None，呼叫端照舊給原圖。
- 原圖不改；查看原圖、列印、裁切偵測、OCR、?card=1 都照舊讀原檔。
"""
import hashlib
import io
import logging
import warnings

from django.core.cache import cache
from PIL import Image, ImageOps

from sales.services.id_card_crop import MAX_SOURCE_PIXELS

logger = logging.getLogger(__name__)

LONG_EDGE = 2000
QUALITY = 85
CACHE_SECONDS = 7 * 24 * 60 * 60
CACHE_VERSION = 1
_ORIGINAL = b""  # 快取「這張照舊給原圖」，不必每次重新打開檔案判斷


def _cache_key(file_field):
    storage, name = file_field.storage, file_field.name
    try:
        stamp = f"{storage.size(name)}:{storage.get_modified_time(name).timestamp():.0f}"
    except (OSError, NotImplementedError, ValueError):
        return None
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]
    return f"id-photo-view:v{CACHE_VERSION}:{LONG_EDGE}:{digest}:{stamp}"


def render_preview(file_field):
    """從原檔產生預覽 JPEG；不需要縮（不比 LONG_EDGE 大）或讀不到時回傳 None。"""
    try:
        with file_field.open("rb") as handle, warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(handle) as raw:
                if raw.width * raw.height > MAX_SOURCE_PIXELS or max(raw.size) <= LONG_EDGE:
                    return None
                raw.draft("RGB", (LONG_EDGE, LONG_EDGE))  # JPEG 直接以 1/2、1/4 解碼，省時間與記憶體
                image = ImageOps.exif_transpose(raw).convert("RGB")
        image.thumbnail((LONG_EDGE, LONG_EDGE), Image.LANCZOS)
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=QUALITY, optimize=True, progressive=True)
        return output.getvalue()
    except Exception:  # noqa: BLE001  壞檔或格式問題：照舊給原圖，不讓畫面缺圖。
        logger.warning("證件預覽縮圖產生失敗，改給原圖", exc_info=True)
        return None


def preview_bytes(file_field):
    """長邊 2000 的預覽 JPEG（快取 7 天）；應照舊給原圖時回傳 None。"""
    key = _cache_key(file_field)
    cached = cache.get(key) if key else None
    if cached is not None:
        return cached or None
    data = render_preview(file_field)
    if key:
        cache.set(key, data or _ORIGINAL, timeout=CACHE_SECONDS)
    return data
