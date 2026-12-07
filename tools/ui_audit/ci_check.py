"""CI 瀏覽器檢查（T-405 9-2／U1）：手機版面與基本無障礙。有改到畫面相關檔案時由 CI 的「瀏覽器版面與無障礙檢查」執行。

  python tools/ui_audit/ci_check.py OUT --axe PATH/axe.min.js [--jobs 4] [--limit 400]
  python tools/ui_audit/ci_check.py OUT --axe PATH/axe.min.js --write-baseline   # 重寫基準檔（要 PM 同意）

流程：暫存 SQLite＋seed_help_demo 合成資料 → 示範伺服器 → 從主要入口沿站內連結爬頁（同一 URL 樣式只取 1 頁）
→ 每頁在 375（手機模式）、768、1280 寬度打開（網址加 ?ui_audit=1 才會載入 layout-audit.js），檢查：
  layout：runUILayoutAudit() 的重疊、超出左右邊界、整頁水平溢出（三種寬度）；
  hscroll／overflow／truncated：mobile_text_audit.js 的整頁水平捲動、元素超出視窗、文字被截斷（375）；
  axe：axe-core（版本由 CI 固定）WCAG 2.0 A／AA 規則（375、1280）。
訂單頁的各步驟在 375 寬另用 ?tab= 逐一打開檢查。

每個問題轉成不含像素數與資料文字的「指紋」（寬度＋URL 樣式＋類別＋元素），和 ui_baseline.json 比對：
基準檔以外的新問題、頁面打不開都會讓指令以 1 結束（CI 失敗）；基準檔有但這次沒出現的只列出，提醒可以從基準檔移除。
全程只用合成資料與 tmp/ 下的暫存 SQLite，不連正式資料庫。
"""
import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import ROOT  # noqa: E402

os.environ.setdefault("UI_AUDIT_DB_DIR", str(ROOT / "tmp" / "ui-ci-db"))
BASELINE = HERE / "ui_baseline.json"
WIDTHS = {375: 812, 768: 1024, 1280: 900}
MOBILE_WIDTH = 375
AXE_WIDTHS = (375, 1280)
AXE_TAGS = ["wcag2a", "wcag2aa"]
AXE_RUN = "async tags => (await axe.run(document, {runOnly: {type: 'tag', values: tags}, resultTypes: ['violations']})).violations" \
          ".map(v => ({id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.slice(0, 5).map(n => n.target.join(' '))}))"


def with_audit(url):
    return url + ("&" if "?" in url else "?") + "ui_audit=1"


def route_key(route, url):
    parsed = urlparse(url)
    keys = ",".join(sorted(k for k, _ in parse_qsl(parsed.query)))
    return (route(parsed.path) or parsed.path) + (f"?{keys}" if keys else "")


def normalize(message):
    """去掉像素數、座標與畫面上的資料文字，只留下「哪個元素、什麼問題」，資料或字型小差異不會變成新問題。"""
    message = re.sub(r"「.*?」", "", message)
    message = re.sub(r"\b[LR]=-?\d+", "", message)
    message = re.sub(r"\d+(×\d+)?px", "", message)
    message = re.sub(r"（scrollWidth \d+）", "", message)
    message = re.sub(r"\d+行(/\d+字)?|寬-?\d+", "", message)
    return re.sub(r"\s+", " ", message).strip()


def check_page(page, url, width, axe_source, text_audit):
    from snapshot_compare import MASK, SETTLE
    response = page.goto(with_audit(url), wait_until="networkidle", timeout=45000)
    if not response or response.status >= 400:
        return {"error": f"HTTP {response.status if response else '無回應'}"}
    page.add_style_tag(content=MASK)
    page.evaluate(SETTLE)
    result = {}
    if page.evaluate("typeof window.runUILayoutAudit === 'function'"):
        result["layout"] = page.evaluate("window.runUILayoutAudit().issues")
    if width == MOBILE_WIDTH:
        text = page.evaluate(text_audit)
        result["hscroll"] = [f"整頁水平捲動（scrollWidth {text['scrollW']}）"] if text["scrollW"] > text["vw"] else []
        result["overflow"] = text["overflow"]
        result["truncated"] = text["truncated"]
    if width in AXE_WIDTHS:
        page.add_script_tag(content=axe_source)
        result["axe"] = page.evaluate(AXE_RUN, AXE_TAGS)
    return result


def worker(args):
    base, key, items, axe_path = args
    if sys.platform == "win32":
        import asyncio
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    from mobile_text_audit import AUDIT, UA
    from playwright.sync_api import sync_playwright
    axe_source = Path(axe_path).read_text(encoding="utf-8")
    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width, height in WIDTHS.items():
            mobile = width == MOBILE_WIDTH
            ctx = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1,
                                      is_mobile=mobile, has_touch=mobile, user_agent=UA if mobile else None,
                                      locale="zh-TW", reduced_motion="reduce")
            ctx.add_cookies([{"name": "sessionid", "value": key, "url": base}])
            page = ctx.new_page()
            for url, rkey in items:
                targets = [(url, rkey)]
                while targets:
                    target, tkey = targets.pop(0)
                    try:
                        results[f"{width} {tkey}"] = {"url": target, **check_page(page, base + target, width, axe_source, AUDIT)}
                    except Exception as error:  # noqa: BLE001
                        results[f"{width} {tkey}"] = {"url": target, "error": str(error)[:200]}
                        continue
                    # 訂單頁只顯示目前步驟：手機寬度再用 ?tab= 逐一打開其他步驟（伺服器端會把該步驟設為目前步驟）。
                    if mobile and target == url and "tab=" not in url:
                        steps = page.evaluate("[...document.querySelectorAll('[role=tabpanel][data-step-key]:not(.is-active)')]"
                                              ".map(p => p.dataset.stepKey)")
                        sep = "&" if "?" in url else "?"
                        targets += [(f"{url}{sep}tab={step}", f"{rkey} tab={step}") for step in steps]
            ctx.close()
        browser.close()
    return results


def fingerprints(results):
    found = {}
    for page_key, result in results.items():
        if "error" in result:
            continue
        for kind in ("layout", "hscroll", "overflow", "truncated"):
            for message in result.get(kind, []):
                found.setdefault(f"{page_key} {kind}: {normalize(message)}", message)
        for violation in result.get("axe", []):
            found.setdefault(f"{page_key} axe: {violation['id']}",
                             f"{violation['impact']} {violation['help']}：{'、'.join(violation['nodes'])}")
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path)
    parser.add_argument("--axe", required=True, help="axe-core 的 axe.min.js（CI 用 npm 安裝固定版本）")
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--port", type=int, default=8875)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--limit", type=int, default=400, help="最多檢查幾個 URL 樣式（合成資料目前約 274 個，全部涵蓋）")
    parser.add_argument("--write-baseline", action="store_true", help="把這次的問題寫成基準檔（要 PM 同意才提交）")
    args = parser.parse_args()
    started = time.monotonic()

    import snapshot_compare as sc
    from common import crawl, prepare, route_of, session_key, start_server
    from playwright.sync_api import sync_playwright

    args.out.mkdir(parents=True, exist_ok=True)
    env = prepare(sc.WORK, fresh=True)
    key = session_key(env)
    base = f"http://127.0.0.1:{args.port}"
    with open(args.out / "server.log", "wb") as log:
        server = start_server(env, args.port, log)
        try:
            route = route_of(env)
            with sync_playwright() as p:
                browser = p.chromium.launch()
                ctx = browser.new_context(viewport={"width": 1280, "height": 900})
                ctx.add_cookies([{"name": "sessionid", "value": key, "url": base}])
                urls = crawl(ctx.new_page(), base, route, limit=args.limit, per_route=1)
                browser.close()
            items = [(url, route_key(route, url)) for url in urls]
            crawled = time.monotonic()
            print(f"爬到 {len(items)} 個 URL 樣式（{crawled - started:.0f} 秒）", flush=True)
            chunks = [items[i::args.jobs] for i in range(args.jobs) if items[i::args.jobs]]
            results = {}
            with ProcessPoolExecutor(len(chunks)) as pool:
                for part in pool.map(worker, [(base, key, chunk, args.axe) for chunk in chunks]):
                    results.update(part)
        finally:
            server.terminate()

    results = dict(sorted(results.items()))
    found = fingerprints(results)
    errors = {k: v["error"] for k, v in results.items() if "error" in v}
    if args.write_baseline:
        args.baseline.write_text(json.dumps(sorted(found), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"已寫入基準檔 {args.baseline}：{len(found)} 項")
    baseline = set(json.loads(args.baseline.read_text(encoding="utf-8"))) if args.baseline.exists() else set()
    new = {k: v for k, v in found.items() if k not in baseline}
    gone = sorted(baseline - set(found))
    report = {"pages": len(results), "urls": len(items), "seconds": round(time.monotonic() - started),
              "errors": errors, "new": new, "known": sorted(set(found) & baseline), "gone_from_baseline": gone}
    (args.out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    (args.out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"檢查 {len(items)} 個 URL 樣式、{len(results)} 個頁面×寬度，共 {report['seconds']} 秒；"
          f"新問題 {len(new)}、基準內 {len(report['known'])}、打不開 {len(errors)}、基準可移除 {len(gone)}")
    for page_key, error in errors.items():
        print(f"::error title=頁面打不開::{page_key} {error}")
    for fingerprint, detail in new.items():
        print(f"::error title=新的版面／無障礙問題::{fingerprint} ｜ {detail}")
    for fingerprint in gone:
        print(f"已不再出現（可從基準檔移除）：{fingerprint}")
    return 1 if new or errors else 0


if __name__ == "__main__":
    sys.exit(main())
