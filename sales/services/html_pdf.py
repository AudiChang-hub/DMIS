"""T-489：用 headless Chromium（Playwright）把網頁版文件轉成 PDF 存檔。

- 同一個程序同時只轉一份：Chromium 一次約 200 MB，低規格主機的 web 容器不能同時開好幾個。
- 每份最多 15 秒（DMIS_HTML_PDF_TIMEOUT 只能調低）：等鎖與轉檔合計算在這 15 秒裡，逾時就放棄並回報錯誤。
  簽署在交易內轉檔，訂購單＋個資兩份合計不超過 30 秒，低於 PostgreSQL 閒置交易 60 秒的切斷（T-484、PM 2026-12-09）。
- HTML 與 CSS 都內嵌、簽名是 data URL；瀏覽器設成離線並擋掉所有非 data: 的請求，轉檔時不連網、不跑 JavaScript。
- 在獨立的執行緒、自己的事件迴圈裡跑 Playwright，不受 daphne／asgiref 的事件迴圈影響。
- T-506：簽署存檔改在背景（documents 佇列）轉檔，不在交易內，呼叫端可傳 timeout，上限 45 秒（BACKGROUND_MAX_TIMEOUT）；
  web 端（未傳 timeout）照舊最多 15 秒。
"""
import asyncio
import logging
import re
import sys
import threading
import time
import unicodedata
from io import BytesIO

from django.conf import settings

logger = logging.getLogger(__name__)
DEFAULT_TIMEOUT = 15
MAX_TIMEOUT = 15
BACKGROUND_MAX_TIMEOUT = 45
_lock = threading.Lock()
# 最近一次轉檔用的 Chromium 版本；轉檔一次只跑一份（_lock），拿到 PDF 後讀到的就是這一份的版本。
_last_browser = {"version": ""}
CHROMIUM_ARGS = ["--disable-dev-shm-usage", "--disable-gpu", "--disable-extensions", "--no-first-run"]


class HtmlPdfError(RuntimeError):
    """轉檔失敗、逾時或正在忙；訊息可以直接給使用者看。"""


def timeout_seconds():
    """每份的上限秒數；設定值超過 15 秒也只用 15 秒。"""
    return min(float(getattr(settings, "DMIS_HTML_PDF_TIMEOUT", DEFAULT_TIMEOUT)), MAX_TIMEOUT)


async def _block_network(route):
    if route.request.url.startswith("data:"):
        await route.continue_()
    else:
        await route.abort()


async def _render_async(html, timeout_ms):
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(args=CHROMIUM_ARGS, timeout=timeout_ms)
        _last_browser["version"] = browser.version
        try:
            context = await browser.new_context(java_script_enabled=False, offline=True)
            context.set_default_timeout(timeout_ms)
            await context.route("**/*", _block_network)
            page = await context.new_page()
            await page.set_content(html, wait_until="load")
            return await page.pdf(format="A4", print_background=True, prefer_css_page_size=True)
        finally:
            await browser.close()


def _render(html, timeout_ms):
    """在本執行緒自己開的事件迴圈裡跑；Windows 要用 Proactor 才能開子程序（全域 policy 可能被改成 Selector）。"""
    loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_render_async(html, timeout_ms))
    finally:
        loop.close()


# 微軟正黑體、Noto Sans TC 讓「車、子、人、頁」等字和康熙部首（U+2F00 起）共用同一個字形，Chromium 產生 PDF 文字層時
# 會取編號較小的部首，抽出或複製的文字就變成「⾞」「⼦」。這兩段文件裡不會真的出現部首，一律換回一般漢字（NFKC）。
_RADICAL_BLOCKS = ((0x2E80, 0x2EFF), (0x2F00, 0x2FDF))
_HEX = re.compile(r"<([0-9A-Fa-f]+)>")


def _is_radical(code):
    return any(low <= code <= high for low, high in _RADICAL_BLOCKS)


def _decode_utf16(hex_text):
    return bytes.fromhex(hex_text).decode("utf-16-be", errors="replace")


def _encode_utf16(text):
    return text.encode("utf-16-be").hex().upper()


def _cmap_mappings(body):
    """bfchar／bfrange 都展開成「字碼 → 文字」；回傳 (字碼位數, 對照表)。"""
    mappings, width = {}, 4
    for section, entries in re.findall(r"begin(bfchar|bfrange)(.*?)end(?:bfchar|bfrange)", body, re.S):
        for line in entries.strip().splitlines():
            tokens = _HEX.findall(line)
            if section == "bfchar" and len(tokens) == 2:
                width = len(tokens[0])
                mappings[int(tokens[0], 16)] = _decode_utf16(tokens[1])
            elif section == "bfrange" and len(tokens) >= 3:
                width = len(tokens[0])
                start, end = int(tokens[0], 16), int(tokens[1], 16)
                if "[" in line:
                    for offset, value in enumerate(tokens[2:]):
                        mappings[start + offset] = _decode_utf16(value)
                else:
                    first = _decode_utf16(tokens[2])
                    for offset in range(end - start + 1):
                        mappings[start + offset] = first[:-1] + chr(ord(first[-1]) + offset)
    return width, mappings


def _fix_to_unicode(data):
    text = data.decode("latin-1")
    if "beginbf" not in text:
        return None
    width, mappings = _cmap_mappings(text)
    if not any(_is_radical(ord(char)) for value in mappings.values() for char in value):
        return None
    fixed = {code: "".join(unicodedata.normalize("NFKC", char) if _is_radical(ord(char)) else char for char in value)
             for code, value in mappings.items()}
    head = text[:text.index("endcodespacerange") + len("endcodespacerange")]
    tail = text[text.index("endcmap"):]
    items = sorted(fixed.items())
    chunks = []
    for index in range(0, len(items), 100):
        part = items[index:index + 100]
        lines = "\n".join(f"<{code:0{width}X}> <{_encode_utf16(value)}>" for code, value in part)
        chunks.append(f"{len(part)} beginbfchar\n{lines}\nendbfchar")
    return (head + "\n" + "\n".join(chunks) + "\n" + tail).encode("latin-1")


def _fix_radicals(writer):
    from pypdf.generic import NameObject, StreamObject

    seen = set()
    for page in writer.pages:
        fonts = (page.get("/Resources") or {}).get("/Font") or {}
        for ref in fonts.values():
            font = ref.get_object()
            to_unicode = font.get("/ToUnicode")
            if to_unicode is None or id(to_unicode.get_object()) in seen:
                continue
            stream = to_unicode.get_object()
            seen.add(id(stream))
            fixed = _fix_to_unicode(stream.get_data())
            if fixed is not None:
                replacement = StreamObject()
                replacement.set_data(fixed)
                font[NameObject("/ToUnicode")] = writer._add_object(replacement)


def _with_metadata(pdf, title, author):
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(BytesIO(pdf)))
    _fix_radicals(writer)
    writer.add_metadata({"/Title": title, "/Author": author})
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def browser_version():
    return _last_browser["version"]


def html_to_pdf(html, *, title="", author="", timeout=None):
    """timeout 沒給時用 web 端上限（timeout_seconds，最多 15 秒）；背景轉檔傳入的值最多 45 秒。"""
    timeout = timeout_seconds() if timeout is None else min(float(timeout), BACKGROUND_MAX_TIMEOUT)
    deadline = time.monotonic() + timeout
    if not _lock.acquire(timeout=timeout):
        raise HtmlPdfError("目前有其他文件正在產生，請稍後再試一次。")
    # 等鎖用掉的時間從同一份預算扣：這一份從呼叫到回傳不超過 timeout 秒。
    remaining = max(deadline - time.monotonic(), 0.1)
    result = {}

    def work():
        try:
            result["pdf"] = _render(html, int(remaining * 1000))
        except Exception as exc:  # noqa: BLE001 — 任何錯誤都轉成使用者看得懂的訊息，原始例外保留在 __cause__
            result["error"] = exc
        finally:
            _lock.release()

    worker = threading.Thread(target=work, name="html-pdf", daemon=True)
    worker.start()
    worker.join(remaining)
    if worker.is_alive():
        logger.error("HTML 轉 PDF 逾時（%s 秒）", timeout)
        raise HtmlPdfError("文件產生逾時，請稍後再試一次。")
    if "error" in result:
        logger.error("HTML 轉 PDF 失敗", exc_info=result["error"])
        raise HtmlPdfError("文件產生失敗，請稍後再試一次；持續發生請通知系統管理員。") from result["error"]
    return _with_metadata(result["pdf"], title, author)
