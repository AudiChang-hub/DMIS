"""正式環境的靜態檔儲存：沿用 WhiteNoise 的雜湊檔名＋壓縮，另外在寫出自家 CSS 時縮小（T-478 方案 C）。"""
from django.core.files.base import ContentFile
from whitenoise.storage import CompressedManifestStaticFilesStorage

from config.css_minify import minify_css

# 只處理專案自己的 static/css/；Django admin 等第三方樣式原樣保留。
MINIFY_PREFIX = "css/"


def should_minify(name):
    name = name.replace("\\", "/")
    return name.startswith(MINIFY_PREFIX) and name.endswith(".css")


def _minified_bytes(content):
    if hasattr(content, "seek"):
        content.seek(0)
    data = content.read()
    if hasattr(content, "seek"):
        content.seek(0)
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    return minify_css(data).encode("utf-8")


class MinifiedCompressedManifestStaticFilesStorage(CompressedManifestStaticFilesStorage):
    """collectstatic 複製原檔、產生雜湊檔時都經過 _save；在這裡縮小 CSS，之後的 gzip 也是壓縮縮小後的內容。

    雜湊檔名也用縮小後的內容計算（file_hash）：Django 的 _post_process 先用寫出前的內容算 hashed_name，
    再呼叫 _save；若只在 _save 縮小，縮小邏輯改了而原檔沒改時檔名不變、內容卻變了，長快取會讓瀏覽器拿到舊檔。
    """

    def file_hash(self, name, content=None):
        # save_manifest 會用 name=None 算 manifest 本身的雜湊
        if content is not None and name and should_minify(name):
            content = ContentFile(_minified_bytes(content))
        return super().file_hash(name, content)

    def _save(self, name, content):
        if should_minify(name):
            content = ContentFile(_minified_bytes(content))
        return super()._save(name, content)
