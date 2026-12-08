"""發布時的 CSS 縮小（config/css_minify.py，T-478）不可改變任何規則：CI 的「瀏覽器版面與無障礙檢查」執行。

  python tools/ui_audit/css_minify_check.py

對 static/css/*.css 每一個檔，用 Chromium 分別解析原檔與縮小後的內容，逐條比對規則（含 @media 等巢狀規則）的 cssText；
規則數或任何一條內容不同就以 1 結束。CSSOM 不保留註解與空白，兩邊完全相同就表示畫面不會因縮小而改變。
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from config.css_minify import minify_css  # noqa: E402

COMPARE = """([a, b]) => {
  const flat = text => {
    const sheet = new CSSStyleSheet(); sheet.replaceSync(text); const out = [];
    const walk = list => { for (const rule of list) {
      out.push(rule.cssRules ? rule.cssText.slice(0, rule.cssText.indexOf('{')) : rule.cssText);
      if (rule.cssRules) walk(rule.cssRules);
    } };
    walk(sheet.cssRules); return out;
  };
  const x = flat(a), y = flat(b), diffs = [];
  for (let i = 0; i < Math.max(x.length, y.length); i++) if (x[i] !== y[i]) diffs.push([i, x[i] || null, y[i] || null]);
  return {rules: x.length, minifiedRules: y.length, diffs: diffs.slice(0, 5), diffCount: diffs.length};
}"""


def main():
    failed = 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto("about:blank")
        for path in sorted((ROOT / "static" / "css").glob("*.css")):
            text = path.read_text(encoding="utf-8")
            minified = minify_css(text)
            result = page.evaluate(COMPARE, [text, minified])
            ok = result["diffCount"] == 0 and result["rules"] == result["minifiedRules"]
            before, after = len(text.replace("\r\n", "\n").encode()), len(minified.encode())
            print(f"{'OK ' if ok else 'NG '} {path.name}: {result['rules']} 條規則，{before:,} → {after:,} bytes")
            if not ok:
                failed += 1
                for index, old, new in result["diffs"]:
                    print(f"     第 {index} 條\n       原檔：{(old or '')[:160]}\n       縮小：{(new or '')[:160]}")
        browser.close()
    if failed:
        print(f"{failed} 個檔縮小後規則不同；請修 config/css_minify.py，不要改 CSS 迴避。")
        return 1
    print("全部相同。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
