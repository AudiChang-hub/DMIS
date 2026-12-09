"""發布時的 CSS 縮小（config/css_minify.py，T-478）不可改變任何規則：CI 的「瀏覽器版面與無障礙檢查」執行。

  python tools/ui_audit/css_minify_check.py

對 static/css/*.css 每一個檔，用 Chromium 分別解析原檔與縮小後的內容，逐條比對規則（含 @media、@supports、@layer、
@container、@keyframes 與 CSS 巢狀規則）：每條規則記下巢狀深度、規則種類、前段（選擇器、條件、名稱）與宣告
（style.cssText）。規則數或任何一條不同就以 1 結束。

空白的比對規則（normalize_ws）：字串外面，連續的 CSS 空白（空格、tab、換行、CR、FF）視為一個空格再比。
CSS 斷詞時一段連續空白本來就只是一個空白記號，所以長短不同不改變意義；但「有空白」和「沒空白」仍然算不同，
字串裡的空白、跳脫字元（含 \\31 後面那一格屬於跳脫的空白）也一字不動。
需要這條的原因：宣告含 var() 或自訂屬性時，Chromium 保留原始文字，「換行＋縮排」縮成「換行」後 cssText 會不同。
這類只差空白的規則會列出條數，不算失敗。

開始比對前先做自我檢查（SELF_CHECK）：一組故意不同的 CSS 必須被判為不同、一組只差空白長度的必須被判為相同，
否則比對本身壞了，以 2 結束。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from config.css_minify import minify_css  # noqa: E402

CSS_WHITESPACE = " \t\n\r\f"
HEX_DIGITS = "0123456789abcdefABCDEF"

# 每條規則攤平成 [深度, 種類, 前段, 宣告]；巢狀規則（cssRules.length > 0）遞迴進去。
FLATTEN = """(text) => {
  const sheet = new CSSStyleSheet(); sheet.replaceSync(text); const out = [];
  const head = rule => {
    if ('selectorText' in rule) return rule.selectorText;
    if ('keyText' in rule) return rule.keyText;
    const css = rule.cssText, brace = css.indexOf('{');
    return brace < 0 ? css : css.slice(0, brace);
  };
  const walk = (list, depth) => { for (const rule of list) {
    out.push([depth, rule.constructor.name, head(rule), rule.style ? rule.style.cssText : '']);
    if (rule.cssRules && rule.cssRules.length > 0) walk(rule.cssRules, depth + 1);
  } };
  walk(sheet.cssRules, 0); return out;
}"""

# 自我檢查：左右兩邊必須判為不同。
MUST_DIFFER = [
    (".a{color:red}", ".a{color:blue}"),
    (".a{margin:1px 2px}", ".a{margin:1px2px}"),
    (".a{color:red}", ".a{color:red!important}"),
    (".a .b{color:red}", ".a.b{color:red}"),
    ("@media (min-width:1px){.a{color:red}}", "@media (min-width:1px){.a{color:blue}}"),
    ("@media (min-width:1px){.a{color:red}}", "@media (min-width:2px){.a{color:red}}"),
    ("@media (min-width:1px){.a{color:red}}", ".a{color:red}"),
    ("@supports (display:grid){.a{color:red}}", "@supports (display:grid){.a{color:blue}}"),
    ("@layer x{.a{color:red}}", "@layer x{.a{color:blue}}"),
    ("@keyframes k{from{opacity:0}to{opacity:1}}", "@keyframes k{from{opacity:0}to{opacity:.5}}"),
    (".a{color:red;.b{color:red}}", ".a{color:red;.b{color:blue}}"),
    (".a{--x:red}", ".a{--x:blue}"),
    (".a{--x:a b}", ".a{--x:ab}"),
    (".a{--x:a /* c */ b}", ".a{--x:a b}"),
    (".a{box-shadow:0 0 var(--x),0 1px red}", ".a{box-shadow:0 0 var(--x),0 1pxred}"),
    (".a{width:calc(1px + 2px)}", ".a{width:calc(1px - 2px)}"),
    ('.a::before{content:"a  b"}', '.a::before{content:"a b"}'),
    ('.a::before{content:"a\\"b"}', '.a::before{content:"a\\"c"}'),
    (".a{color:red}", ".a{color:red}.b{color:red}"),
]
# 自我檢查：只差空白長度，必須判為相同（normalize_ws 的範圍）。
MUST_MATCH = [
    (".a { color : red }", ".a{color:red}"),
    (".a{--x:a\n    b}", ".a{--x:a\nb}"),
    (".a{box-shadow:0 0 var(--x),\n    0 1px red}", ".a{box-shadow:0 0 var(--x),\n0 1px red}"),
]


def normalize_ws(text):
    """字串外連續的 CSS 空白縮成一個空格；字串內容與跳脫字元（含 hex 跳脫後屬於它的一格空白）原樣保留。"""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'":
            j = i + 1
            while j < n and text[j] != ch:
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif ch == "\\":
            j = i + 1
            while j < n and j < i + 7 and text[j] in HEX_DIGITS:
                j += 1
            if j == i + 1:
                j = min(i + 2, n)
            elif j < n and text[j] in CSS_WHITESPACE:
                j += 1
            out.append(text[i:j])
            i = j
        elif ch in CSS_WHITESPACE:
            while i < n and text[i] in CSS_WHITESPACE:
                i += 1
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def compare_rules(original, minified):
    """回傳 (完全相同, 只差空白, 不同清單)。不同清單是 [(索引, 原檔, 縮小)]。"""
    same, whitespace_only, diffs = 0, 0, []
    for index in range(max(len(original), len(minified))):
        old = original[index] if index < len(original) else None
        new = minified[index] if index < len(minified) else None
        if old == new:
            same += 1
        elif old is not None and new is not None and [normalize_ws(str(x)) for x in old] == [normalize_ws(str(x)) for x in new]:
            whitespace_only += 1
        else:
            diffs.append((index, old, new))
    return same, whitespace_only, diffs


def self_check(flatten):
    """比對本身要能分辨不同；壞了就回傳錯誤訊息清單。"""
    errors = []
    for left, right in MUST_DIFFER:
        if not compare_rules(flatten(left), flatten(right))[2]:
            errors.append(f"應判為不同卻相同：{left!r} ↔ {right!r}")
    for left, right in MUST_MATCH:
        a, b = flatten(left), flatten(right)
        if compare_rules(a, b)[2] or not any(entry[3] for entry in a):
            errors.append(f"應判為相同（只差空白）卻不同或沒有宣告：{left!r} ↔ {right!r}")
    return errors


def _describe(entry):
    if entry is None:
        return "（沒有這條）"
    depth, kind, head, body = entry
    return f"[深度 {depth} {kind}] {head} {{ {body} }}"[:200]


def main():
    from playwright.sync_api import sync_playwright

    failed = 0
    totals = {"rules": 0, "declared": 0, "same": 0, "whitespace": 0}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto("about:blank")

        def flatten(text):
            return page.evaluate(FLATTEN, text)

        errors = self_check(flatten)
        if errors:
            print("自我檢查失敗，比對本身壞了：")
            for error in errors:
                print("  " + error)
            browser.close()
            return 2
        print(f"自我檢查通過：{len(MUST_DIFFER)} 組故意不同的都判為不同，{len(MUST_MATCH)} 組只差空白的都判為相同。")

        for path in sorted((ROOT / "static" / "css").glob("*.css")):
            text = path.read_text(encoding="utf-8")
            minified = minify_css(text)
            original_rules, minified_rules = flatten(text), flatten(minified)
            same, whitespace_only, diffs = compare_rules(original_rules, minified_rules)
            declared = sum(1 for entry in original_rules if entry[3])
            totals["rules"] += len(original_rules)
            totals["declared"] += declared
            totals["same"] += same
            totals["whitespace"] += whitespace_only
            before, after = len(text.replace("\r\n", "\n").encode()), len(minified.encode())
            note = f"，其中 {whitespace_only} 條只差空白" if whitespace_only else ""
            print(f"{'OK ' if not diffs else 'NG '} {path.name}: {len(original_rules)} 條規則（{declared} 條有宣告）{note}，{before:,} → {after:,} bytes")
            if diffs:
                failed += 1
                for index, old, new in diffs[:5]:
                    print(f"     第 {index} 條\n       原檔：{_describe(old)}\n       縮小：{_describe(new)}")
        browser.close()
    print(f"合計 {totals['rules']:,} 條規則（{totals['declared']:,} 條有宣告）：完全相同 {totals['same']:,}、只差空白 {totals['whitespace']:,}。")
    if failed:
        print(f"{failed} 個檔縮小後規則不同；請修 config/css_minify.py，不要改 CSS 迴避。")
        return 1
    print("全部相同。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
