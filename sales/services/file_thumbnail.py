"""私密檔案的畫面縮圖 `?size=thumb`（T-450，使用者 2026-12-08 選 B 案，不含 B2）。

訂單頁的檔案縮圖（document-previews.js）原本直接載原圖，手機照片最大約 3.9 MB，經 Cloudflare Tunnel 要好幾秒。
縮圖格只有約 300px 寬，改給長邊 640 的 JPEG；點開放大、下載檔案照舊是原檔。做法沿用證件預覽（id_photo_preview，T-423）。

- 第一次讀取時產生，放在 Django 快取，一定設 TTL（正式 Redis 沒設 maxmemory、noeviction，不能留無期限的 key）。
- key 含版本號、長邊、檔名雜湊、檔案大小與修改時間：換檔就換 key，不會拿到舊縮圖；版本號改了舊 key 自然過期。
- 依 EXIF 方向轉正、JPEG、不帶 EXIF（也去掉 GPS 等拍攝資訊）；透明背景補白。
- 只處理 jpg／png／webp；PDF、其他檔案、讀不到或壞檔回傳 None，呼叫端照舊給原檔。
"""
import hashlib
import io
import logging
import warnings
from pathlib import Path

from django.core.cache import cache
from PIL import Image, ImageOps

from sales.services.id_card_crop import MAX_SOURCE_PIXELS

logger = logging.getLogger(__name__)

LONG_EDGE = 640
QUALITY = 80
CACHE_SECONDS = 24 * 60 * 60  # 一天：只留當天看過的縮圖，重做一張只要零點幾秒
CACHE_VERSION = 1
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
_ORIGINAL = b""  # 快取「這個檔照舊給原檔」，不必每次重新打開判斷


def wants_thumbnail(request):
    return request.GET.get("size") == "thumb"


def is_image_name(*names):
    return any(Path(name or "").suffix.lower() in IMAGE_SUFFIXES for name in names)


def _cache_key(file_field):
    storage, name = file_field.storage, file_field.name
    try:
        stamp = f"{storage.size(name)}:{storage.get_modified_time(name).timestamp():.0f}"
    except (OSError, NotImplementedError, ValueError):
        return None
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]
    return f"file-thumb:v{CACHE_VERSION}:{LONG_EDGE}:{digest}:{stamp}"


def render_thumbnail(file_field):
    """從原檔產生長邊 640 的 JPEG；讀不到或壞檔時回傳 None。"""
    try:
        with file_field.open("rb") as handle, warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(handle) as raw:
                if raw.width * raw.height > MAX_SOURCE_PIXELS:
                    return None
                raw.draft("RGB", (LONG_EDGE, LONG_EDGE))  # JPEG 直接以 1/2、1/4、1/8 解碼，省時間與記憶體
                image = ImageOps.exif_transpose(raw)
                if image.mode in ("RGBA", "LA", "P"):
                    image = image.convert("RGBA")
                    background = Image.new("RGB", image.size, "white")
                    background.paste(image, mask=image.getchannel("A"))
                    image = background
                else:
                    image = image.convert("RGB")
        image.thumbnail((LONG_EDGE, LONG_EDGE), Image.LANCZOS)
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=QUALITY, optimize=True, progressive=True)
        return output.getvalue()
    except Exception:  # noqa: BLE001  壞檔或格式問題：照舊給原檔，不讓畫面缺圖。
        logger.warning("檔案縮圖產生失敗，改給原檔", exc_info=True)
        return None


def shrink_bytes(data):
    """把已產生的 JPEG（例如 ?card=1 的裁切圖）縮成縮圖格用的長邊 640（T-470）；失敗回傳 None。"""
    try:
        with Image.open(io.BytesIO(data)) as raw:
            image = raw.convert("RGB")
        image.thumbnail((LONG_EDGE, LONG_EDGE), Image.LANCZOS)
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=QUALITY, optimize=True, progressive=True)
        return output.getvalue()
    except Exception:  # noqa: BLE001  縮不了就照舊給整張裁切圖。
        logger.warning("裁切圖縮圖產生失敗，改給整張裁切圖", exc_info=True)
        return None


def thumbnail_bytes(file_field, *names):
    """長邊 640 的縮圖 JPEG（快取一天）；不是圖片或應照舊給原檔時回傳 None。"""
    if not is_image_name(file_field.name, *names):
        return None
    key = _cache_key(file_field)
    cached = cache.get(key) if key else None
    if cached is not None:
        return cached or None
    data = render_thumbnail(file_field)
    if key:
        cache.set(key, data or _ORIGINAL, timeout=CACHE_SECONDS)
    return data
