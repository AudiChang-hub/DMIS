"""發布時縮小自家 CSS：去掉註解與多餘空白（T-478 方案 C）。

只做不會改變解析結果的處理，原始檔照舊保留註解：
- 空白：只認 CSS 的空白字元（空格、tab、換行、CR、FF）；\\u00a0 等其他字元一律當一般字元，不縮。
  含換行的一段空白縮成一個換行，檔頭檔尾與行尾空白拿掉；不含換行的空白原樣保留。
- 註解：前後至少一側是空白、檔頭檔尾或 { } ; , 時才拿掉；兩側都緊貼其他字元（例如 a/**/b）就原樣保留，
  避免拿掉後兩個記號黏在一起、意思改變。
- 跳脫字元（\\, 、\\ 、\\31 ）整段原樣保留，不算空白也不算分隔符號：\\, 後面的註解不拿；
  hex 跳脫後面那一格空白屬於跳脫本身，不縮也不刪。
- 字串（'…'、"…"，含跳脫引號與 \\ 續行）與不加引號的 url(…) 內容一字不動。
結果經 Chromium 解析後與原檔逐條規則相同（tools/ui_audit/css_minify_check.py 在 CI 檢查）。
"""

SEPARATORS = "{};,"
CSS_WHITESPACE = " \t\n\r\f"
HEX_DIGITS = "0123456789abcdefABCDEF"

# 輸出片段的種類
TOKEN, SPACE, NEWLINE, ESCAPE, VERBATIM = "token", "space", "newline", "escape", "verbatim"


def _string_end(text, start):
    quote, i, n = text[start], start + 1, len(text)
    while i < n and text[i] != quote:
        if text[i] == "\\":
            i += 1
        elif text[i] == "\n":  # 未結束的字串在換行處結束（CSS 規格）
            return i
        i += 1
    return min(i + 1, n)


def _url_end(text, start):
    """start 指向 url( 的左括號後一格；不加引號的網址內容到右括號為止。"""
    i, n = start, len(text)
    while i < n and text[i] in CSS_WHITESPACE:
        i += 1
    if i < n and text[i] in "\"'":
        return start  # 加引號的網址交給字串處理
    while i < n and text[i] != ")":
        i += 2 if text[i] == "\\" else 1
    return min(i + 1, n)


def _escape_end(text, start):
    """start 指向反斜線；回傳整段跳脫的結尾（hex 跳脫含其後一格空白）。"""
    i, n = start + 1, len(text)
    if i >= n or text[i] == "\n":
        return i  # 檔尾或換行前的反斜線不是跳脫，只保留反斜線本身
    if text[i] in HEX_DIGITS:
        while i < n and i < start + 7 and text[i] in HEX_DIGITS:
            i += 1
        if i < n and text[i] in CSS_WHITESPACE:
            i += 1
        return i
    return i + 1


def minify_css(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    parts, kinds = [], []
    i, n = 0, len(text)

    def emit(chunk, kind):
        parts.append(chunk)
        kinds.append(kind)

    def drop_trailing_spaces():
        while kinds and kinds[-1] == SPACE:
            parts.pop()
            kinds.pop()

    while i < n:
        ch = text[i]
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            if kinds and kinds[-1] in (SPACE, NEWLINE):
                before_ok = True
            elif kinds and kinds[-1] == TOKEN:
                before_ok = parts[-1][-1] in SEPARATORS
            else:
                before_ok = not kinds  # 檔頭；跳脫、字串、保留的註解後面都不算
            after = text[end] if end < n else ""
            if before_ok or not after or after in CSS_WHITESPACE or after in SEPARATORS:
                i = end
            else:
                emit(text[i:end], VERBATIM)
                i = end
            continue
        if ch == "\\":
            end = _escape_end(text, i)
            emit(text[i:end], ESCAPE)
            i = end
            continue
        if ch in "\"'":
            end = _string_end(text, i)
            emit(text[i:end], VERBATIM)
            i = end
            continue
        if ch in CSS_WHITESPACE:
            end = i
            while end < n and text[end] in CSS_WHITESPACE:
                end += 1
            chunk = text[i:end]
            i = end
            if not kinds:
                continue  # 檔頭空白
            if "\n" in chunk:
                drop_trailing_spaces()
                if kinds and kinds[-1] != NEWLINE:
                    emit("\n", NEWLINE)
            else:
                emit(chunk, SPACE)
            continue
        if ch in "uU" and text[i:i + 4].lower() == "url(" and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] in "-_")):
            end = _url_end(text, i + 4)
            if end > i + 4:
                emit(text[i:end], VERBATIM)
                i = end
                continue
        emit(ch, TOKEN)
        i += 1
    while kinds and kinds[-1] in (SPACE, NEWLINE):
        parts.pop()
        kinds.pop()
    return "".join(parts) + "\n"
