"""T-508：訂購單、個資同意書的文件字型（網頁、瀏覽器列印、伺服器轉 PDF 用同一份）。

從 manifest.json 的官方來源下載（比對 SHA-256），產生三個處理過的 TrueType 字型：
- 黑體：Noto Sans TC 可變字型切出 400／700 靜態版。用 TrueType 輪廓，Chromium 轉 PDF 才嵌成一般字型子集（OTF 的 CFF 會變 Type3）。
- 楷體：霞鶩文楷 TC Regular（沒有粗體，粗體由瀏覽器合成，網頁與伺服器相同）。
處理內容：
1. 拿掉「和漢字共用同一個字形」的次要字碼（康熙部首、∕、· 等）。不拿掉的話，Chromium 產生 PDF 文字層時取編號最小的字碼，
   抽出或複製的「／」「・」「車」會變成別的字。
2. 家族名改成 DMIS Doc Sans／DMIS Doc Kai：OFL 修改版不沿用原名，也避開 Windows 11 內建、版本不同的 Noto Sans TC。

用法（需要 requirements.txt 的 fontTools／brotli；只在建置時用，執行期不需要）：
  python tools/document_fonts/build.py ttf --out DIR [--cache DIR]
      產生三個 TTF 到 DIR（Docker 映像、CI 安裝成系統字型給 headless Chromium 用）；manifest 有記雜湊時逐檔比對，不同就失敗。
  python tools/document_fonts/build.py web [--cache DIR]
      重新產生 static/fonts/document/*.woff2 與 static/css/order-document-fonts.css（網頁用），並把 TTF 雜湊寫回 manifest。
      字型改版時不要覆蓋舊檔：已簽的快照只記家族名，換字型請改家族名或檔名版本。
"""
import argparse
import glob
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import urllib.request
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
MANIFEST = os.path.join(HERE, "manifest.json")
WEB_DIR = os.path.join(ROOT, "static", "fonts", "document")
WEB_CSS = os.path.join(ROOT, "static", "css", "order-document-fonts.css")
SUMS = os.path.join(WEB_DIR, "SHA256SUMS")
# 延伸片每片約 300 字：只用到一兩個罕用字時，多下載的量約 50 KB。
CHUNK = 300


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_manifest():
    with open(MANIFEST, encoding="utf-8") as handle:
        return json.load(handle)


def fetch(key, source, cache):
    """下載官方來源到 cache（已有且雜湊相同就沿用）；雜湊不同一律失敗，不用來路不明的檔。"""
    os.makedirs(cache, exist_ok=True)
    path = os.path.join(cache, f"{key}-{source['sha256'][:12]}.ttf")
    if not (os.path.exists(path) and sha256(path) == source["sha256"]):
        partial = path + ".part"
        request = urllib.request.Request(source["url"], headers={"User-Agent": "dmis-document-fonts"})
        with urllib.request.urlopen(request, timeout=120) as response, open(partial, "wb") as handle:  # nosec B310 — 固定 https 網址
            shutil.copyfileobj(response, handle)
        actual = sha256(partial)
        if actual != source["sha256"]:
            os.remove(partial)
            raise SystemExit(f"{key}：下載檔 SHA-256 {actual} 與 manifest 不符，停止。")
        os.replace(partial, path)
    return path


def preferred(code):
    """PDF 文字層應該用的字碼：CJK 符號與標點、漢字、相容漢字、全形字、擴充 B 以後。"""
    return 0x3000 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF or 0xFF00 <= code <= 0xFFEF or code >= 0x20000


def secondary_codes(font):
    groups = defaultdict(list)
    for code, glyph in font.getBestCmap().items():
        groups[glyph].append(code)
    drop = set()
    for codes in groups.values():
        codes.sort()
        # 只處理「最小字碼不是漢字類」的組：Chromium 會取最小的那個，這種組才會抽錯字。
        if len(codes) > 1 and not preferred(codes[0]) and any(preferred(code) for code in codes):
            drop.update(code for code in codes if not preferred(code))
    return drop


def make_ttf(spec, source_path, out_dir):
    from fontTools.ttLib import TTFont
    from fontTools.varLib import instancer

    font = TTFont(source_path, recalcTimestamp=False)
    if spec["wght"] is not None:
        font = instancer.instantiateVariableFont(font, {"wght": spec["wght"]}, updateFontNames=True)
    drop = secondary_codes(font)
    for table in font["cmap"].tables:
        if table.isUnicode():
            for code in drop:
                table.cmap.pop(code, None)
    name = font["name"]
    # 連各語言的在地名稱一起換掉（霞鶩文楷有中文家族名），系統與 fontconfig 只看得到 DMIS 的家族名。
    for name_id in (1, 2, 4, 6, 16, 17, 21, 22):
        name.removeNames(nameID=name_id)
    family, style = spec["family"], spec["style"]
    postscript = spec["file"].rsplit(".", 1)[0]
    # 兩個黑體剛好是 Regular／Bold，名稱 1、2 用同一個家族即可（Windows 的家族只容許 Regular／Bold／Italic 四種）。
    for platform in ((3, 1, 0x409), (1, 0, 0)):
        name.setName(family, 1, *platform)
        name.setName(style, 2, *platform)
        name.setName(family if style == "Regular" else f"{family} {style}", 4, *platform)
        name.setName(postscript, 6, *platform)
    font.recalcTimestamp = False
    path = os.path.join(out_dir, spec["file"])
    font.save(path)
    font.close()
    return path, len(drop)


def build_ttfs(out_dir, cache, verify=True):
    manifest = load_manifest()
    os.makedirs(out_dir, exist_ok=True)
    sources = {key: fetch(key, source, cache) for key, source in manifest["sources"].items()}
    built = {}
    for spec in manifest["fonts"]:
        path, dropped = make_ttf(spec, sources[spec["source"]], out_dir)
        digest = sha256(path)
        print(f"{spec['file']}: {os.path.getsize(path)} bytes, 拿掉 {dropped} 個共用字形的次要字碼, sha256 {digest}")
        if verify and spec.get("sha256") and spec["sha256"] != digest:
            raise SystemExit(f"{spec['file']}：產生的字型 SHA-256 與 manifest 不同（fontTools 版本不對？），停止。")
        built[spec["file"]] = path
    for source in manifest["sources"].values():
        shutil.copy(os.path.join(ROOT, source["license_file"]), out_dir)
    return built


def fixed_text_codes():
    """文件固定文字（模板、條文、欄名、付款方式等）用到的字，放進核心檔。"""
    codes = set()
    paths = glob.glob(os.path.join(ROOT, "templates", "sales", "documents", "*.html"))
    paths += glob.glob(os.path.join(ROOT, "sales", "services", "*.py")) + [os.path.join(ROOT, "sales", "models.py")]
    for path in sorted(paths):
        with open(path, encoding="utf-8") as handle:
            codes |= {ord(char) for char in handle.read() if ord(char) > 0x2E7F}
    return codes


def core_codes():
    common = set()
    for code in range(0xA440, 0xC67F):  # Big5 常用字
        try:
            common.add(ord(code.to_bytes(2, "big").decode("big5")))
        except UnicodeDecodeError:
            pass
    base = set(range(0x20, 0x7F)) | set(range(0xA0, 0x100)) | set(range(0x2000, 0x2070)) | set(range(0x3000, 0x3040)) \
        | set(range(0xFF00, 0xFFF0)) | {0x25A1, 0x25A0, 0x2192, 0x30FB, 0x2116, 0x2027, 0x2212}
    return base | common | fixed_text_codes()


def make_woff2(src, path, codes):
    from fontTools import subset

    logging.getLogger("fontTools.subset").setLevel(logging.ERROR)  # 每片都會報「meta 表不子集化、丟掉」，不是錯誤

    options = subset.Options()
    options.flavor = "woff2"
    options.layout_features = ["*"]
    options.name_IDs = ["*"]
    options.notdef_outline = False
    options.hinting = False
    font = subset.load_font(src, options)
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes=codes)
    subsetter.subset(font)
    subset.save_font(font, path, options)
    font.close()


def build_web(cache):
    from fontTools.ttLib import TTFont

    manifest = load_manifest()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        built = build_ttfs(work, cache, verify=False)
        for spec in manifest["fonts"]:
            spec["sha256"] = sha256(built[spec["file"]])
        for old in glob.glob(os.path.join(WEB_DIR, "*.woff2")):
            os.remove(old)
        os.makedirs(WEB_DIR, exist_ok=True)
        core = core_codes()
        css = [
            "/* T-508：訂購單、個資同意書的文件字型（tools/document_fonts/build.py 產生，不要手改）。",
            "   授權 SIL OFL 1.1，來源與授權檔見 static/fonts/document/。伺服器轉 PDF 用映像裡安裝的同一份 TTF。",
            "   每個字重：延伸片在前（各帶 unicode-range）、核心在後（不設範圍）。瀏覽器先找核心，",
            "   核心沒有的字（姓名、地址的罕用字）才下載涵蓋那個字的延伸片；字型也沒有的字退回 order-document.css 字型清單的下一套。 */",
        ]
        for spec in manifest["fonts"]:
            src = built[spec["file"]]
            weight = spec["wght"] or 400
            with TTFont(src) as font:
                cmap = set(font.getBestCmap())
            extra = sorted(cmap - core)
            face = f'@font-face {{ font-family: "{spec["family"]}"; font-style: normal; font-weight: {weight}; font-display: swap; '
            for index in range(0, len(extra), CHUNK):
                part = extra[index:index + CHUNK]
                name = f"{spec['web']}-x{index // CHUNK:02d}.woff2"
                make_woff2(src, os.path.join(WEB_DIR, name), set(part))
                css.append(face + f'src: url("../fonts/document/{name}") format("woff2"); unicode-range: U+{part[0]:X}-{part[-1]:X}; }}')
            name = f"{spec['web']}-core.woff2"
            make_woff2(src, os.path.join(WEB_DIR, name), core & cmap)
            css.append(face + f'src: url("../fonts/document/{name}") format("woff2"); }}')
    with open(WEB_CSS, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(css) + "\n")
    with open(SUMS, "w", encoding="utf-8", newline="\n") as handle:
        for path in sorted(glob.glob(os.path.join(WEB_DIR, "*.woff2"))):
            handle.write(f"{sha256(path)}  {os.path.basename(path)}\n")
    with open(MANIFEST, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(f"web: {len(glob.glob(os.path.join(WEB_DIR, '*.woff2')))} 個 woff2，CSS {os.path.getsize(WEB_CSS)} bytes")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("ttf", "web"))
    parser.add_argument("--out", help="ttf：輸出資料夾")
    parser.add_argument("--cache", default=os.path.join(tempfile.gettempdir(), "dmis-document-fonts"), help="下載快取")
    args = parser.parse_args(argv)
    if args.command == "ttf":
        if not args.out:
            parser.error("ttf 需要 --out")
        build_ttfs(args.out, args.cache)
    else:
        build_web(args.cache)
    return 0


if __name__ == "__main__":
    sys.exit(main())
