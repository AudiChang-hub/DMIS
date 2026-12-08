"""發布時縮小自家 CSS：去掉註解與多餘空白（T-478 方案 C）。

只做不會改變解析結果的處理，原始檔照舊保留註解：
- 註解：前後至少一側是空白、檔頭檔尾或 { } ; , 時才拿掉；兩側都緊貼其他字元（例如 a/**/b）就原樣保留，
  避免拿掉後兩個記號黏在一起、意思改變。
- 空白：含換行的一段空白縮成一個換行，檔頭空白拿掉；不含換行的空白原樣保留。
- 字串（'…'、"…"）與不加引號的 url(…) 內容一字不動。
結果經 Chromium 解析後與原檔逐條規則相同（tools/ui_audit/css_minify_check.py 在 CI 檢查）。
"""

SEPARATORS = "{};,"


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
    while i < n and text[i] in " \t\r\n\f":
        i += 1
    if i < n and text[i] in "\"'":
        return start  # 加引號的網址交給字串處理
    while i < n and text[i] != ")":
        i += 2 if text[i] == "\\" else 1
    return min(i + 1, n)


def minify_css(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            before = out[-1][-1] if out and out[-1] else ""
            after = text[end] if end < n else ""
            if (not before or before.isspace() or before in SEPARATORS
                    or not after or after.isspace() or after in SEPARATORS):
                i = end
            else:
                out.append(text[i:end])
                i = end
            continue
        if ch in "\"'":
            end = _string_end(text, i)
            out.append(text[i:end])
            i = end
            continue
        if ch.isspace():
            end = i
            while end < n and text[end].isspace():
                end += 1
            chunk = text[i:end]
            if "\n" in chunk:
                if out and not out[-1].endswith("\n"):
                    out.append("\n")
            else:
                out.append(chunk)
            i = end
            continue
        if ch in "uU" and text[i:i + 4].lower() == "url(" and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] in "-_")):
            end = _url_end(text, i + 4)
            if end > i + 4:
                out.append(text[i:end])
                i = end
                continue
        out.append(ch)
        i += 1
    result = "".join(out).strip("\n")
    # 行尾空白（例如註解拿掉後留下的）也去掉
    return "\n".join(line.rstrip(" \t") for line in result.split("\n")) + "\n"
