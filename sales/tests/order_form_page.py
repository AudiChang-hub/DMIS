"""T-405 9-5：訂單表單 JS 從頁面內嵌搬到 static/js/order-form.js 後，測試比對用的頁面文字。

原本 _order_form_scripts.html 的 JS 內嵌在頁面裡，測試直接在頁面 HTML 找 JS 字串（含「不應出現」）。
搬走後改用這裡：頁面有載入 order-form.js 時，回傳「頁面 HTML＋order-form.js 全文」，
檢查範圍（含「不應出現」的斷言）與搬移前相同；沒有載入的頁面照原樣回傳。"""
import re
from pathlib import Path

from django.conf import settings

ORDER_FORM_JS = Path(settings.BASE_DIR) / "static" / "js" / "order-form.js"
_SCRIPT = re.compile(r'<script src="[^"]*js/order-form[^"]*\.js"></script>')


def order_form_text(page):
    """page 可以是 response（先確認 200，與 assertContains 相同）或已解碼的 HTML。"""
    if hasattr(page, "content"):
        if page.status_code != 200:
            raise AssertionError(f"Couldn't retrieve content: Response code was {page.status_code} (expected 200)")
        page = page.content.decode(page.charset or "utf-8")
    if not _SCRIPT.search(page):
        return page
    # 包在 <script> 裡，與原本內嵌的樣子相同（只看畫面文字、會去掉 <script> 的測試照舊）。
    return page + "\n<script>\n" + ORDER_FORM_JS.read_text(encoding="utf-8") + "</script>\n"
