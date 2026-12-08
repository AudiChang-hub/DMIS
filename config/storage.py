"""正式環境的靜態檔儲存：沿用 WhiteNoise 的雜湊檔名＋壓縮，另外在寫出自家 CSS 時縮小（T-478 方案 C）。"""
from django.core.files.base import ContentFile
from whitenoise.storage import CompressedManifestStaticFilesStorage

from config.css_minify import minify_css

# 只處理專案自己的 static/css/；Django admin 等第三方樣式原樣保留。
MINIFY_PREFIX = "css/"


def should_minify(name):
    name = name.replace("\\", "/")
    return name.startswith(MINIFY_PREFIX) and name.endswith(".css")


class MinifiedCompressedManifestStaticFilesStorage(CompressedManifestStaticFilesStorage):
    """collectstatic 複製原檔、產生雜湊檔時都經過 _save；在這裡縮小 CSS，之後的 gzip 也是壓縮縮小後的內容。"""

    def _save(self, name, content):
        if should_minify(name):
            if hasattr(content, "seek"):
                content.seek(0)
            text = content.read()
            if isinstance(text, bytes):
                text = text.decode("utf-8")
            content = ContentFile(minify_css(text).encode("utf-8"))
        return super()._save(name, content)
