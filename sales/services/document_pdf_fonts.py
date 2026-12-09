"""T-514：reportlab 產生訂購單、個資同意書 PDF 用的字型。

用 T-508 和網頁同一份文件字型（DMIS Doc Sans 400／700、DMIS Doc Kai 400，`tools/document_fonts/build.py ttf`），
標點、全形斜線、負號的字形才會和簽署頁一樣。字型檔放在：
- 正式映像 /usr/local/share/fonts/dmis-doc（Dockerfile.django）；CI ~/.local/share/fonts/dmis-doc（ci.yml）；
- 其他環境可設環境變數 DMIS_DOC_FONT_DIR 指到 build.py 的輸出資料夾。
找不到時退回系統字型（微軟正黑體／文泉驛、標楷體／AR PL），PDF 照樣產生，只是字形和網頁不同。
文件字型缺的罕用字（姓名、地址常見），逐字改用系統字型畫（`markup`、`draw_string`），同網頁字型清單的缺字退回。
"""
import os
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

SANS = "DocSans"
SANS_BOLD = "DocSans-Bold"
KAI = "DocKai"
DOC_FILES = {SANS: "DMISDocSans-Regular.ttf", SANS_BOLD: "DMISDocSans-Bold.ttf", KAI: "DMISDocKai-Regular.ttf"}
FALLBACKS = {
    SANS: [Path(r"C:\Windows\Fonts\msjh.ttc"), Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")],
    SANS_BOLD: [Path(r"C:\Windows\Fonts\msjhbd.ttc"), Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")],
    KAI: [Path(r"C:\Windows\Fonts\kaiu.ttf"), Path("/usr/share/fonts/truetype/arphic-bkai00mp/bkai00mp.ttf"),
          Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")],
}
# 負號：文件字型有「−」（U+2212，同網頁）；退回的系統字型沒有這個字形，改用全形「－」（T-313）。
MINUS = "−"
FULLWIDTH_MINUS = "－"


def doc_font_dirs():
    dirs = [os.environ.get("DMIS_DOC_FONT_DIR", ""), "/usr/local/share/fonts/dmis-doc",
            os.path.expanduser("~/.local/share/fonts/dmis-doc")]
    return [Path(item) for item in dirs if item]


def _find(name):
    for folder in doc_font_dirs():
        path = folder / DOC_FILES[name]
        if path.is_file():
            return path, True
    for path in FALLBACKS[name]:
        if path.exists():
            return path, False
    raise RuntimeError("找不到可用的繁體中文字型。")


def _register():
    sources = {}
    for name in DOC_FILES:
        path, is_doc = _find(name)
        pdfmetrics.registerFont(TTFont(name, str(path), subfontIndex=0))
        sources[name] = is_doc
    return sources


# 每個字型名稱是不是文件字型（False＝退回系統字型）；測試與 DMIS_REQUIRE_DOC_FONTS 檢查用。
DOC_FONT_SOURCES = _register()


def _register_fallbacks():
    """文件字型缺字時逐字退回的系統字型；本身已經是系統字型時不需要。"""
    names = {}
    for name, is_doc in DOC_FONT_SOURCES.items():
        path = next((item for item in FALLBACKS[name] if item.exists()), None) if is_doc else None
        if path:
            names[name] = f"{name}-Fallback"
            pdfmetrics.registerFont(TTFont(names[name], str(path), subfontIndex=0))
    return names


FALLBACK_NAMES = _register_fallbacks()


def _has(font, char):
    return ord(char) in pdfmetrics.getFont(font).face.charToGlyph


def runs(text, font):
    """把文字切成 (片段, 字型)：文件字型沒有的字改用退回字型（退回字型也沒有時照用原字型）。"""
    fallback = FALLBACK_NAMES.get(font)
    result = []
    for char in str(text):
        use = font
        if fallback and not char.isspace() and not _has(font, char) and _has(fallback, char):
            use = fallback
        if result and result[-1][1] == use:
            result[-1][0] += char
        else:
            result.append([char, use])
    return [(segment, name) for segment, name in result]


def markup(text, font):
    """Paragraph 用：跳脫後的文字，缺字的片段包成 <font name="退回字型">。"""
    return "".join(escape(segment) if name == font else f'<font name="{name}">{escape(segment)}</font>'
                   for segment, name in runs(text, font))


def draw_string(c, x, y, text, font, size, align="left"):
    """canvas 用：逐段換字型畫字串；align 是 left／right。"""
    parts = runs(text, font)
    width = sum(pdfmetrics.stringWidth(segment, name, size) for segment, name in parts)
    x = x - width if align == "right" else x
    for segment, name in parts:
        c.setFont(name, size)
        c.drawString(x, y, segment)
        x += pdfmetrics.stringWidth(segment, name, size)


def minus_sign(font=SANS):
    return MINUS if _has(font, MINUS) else FULLWIDTH_MINUS


def printable(text, font=SANS):
    """網頁用的「−」換成這個字型畫得出來的負號。"""
    return str(text).replace(MINUS, minus_sign(font))
