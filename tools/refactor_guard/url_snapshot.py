"""URL 快照：記錄每個 URL 的名稱、完整路徑樣式、允許的 HTTP 方法與轉址目標，比對搬移前後是否完全相同。

用法（在 repo 根目錄）：
    python tools/refactor_guard/url_snapshot.py check   # 與 url_snapshot.json 比對，並檢查權限 registry
    python tools/refactor_guard/url_snapshot.py write   # 有意改變 URL 時重產快照（要在 commit 說明原因）

- 不記 view 所在模組與函式名稱：只搬檔時這些會變，但對使用者的行為不變。
- 允許的方法從 `require_http_methods` 系列 decorator（含 require_GET／POST／safe）與 class-based view
  的方法推得；在函式內自行判斷 `request.method` 的 view 記為 "ANY"。
- 略過 Django admin（`admin` namespace，隨 Django 版本變動）；Channels 的 WebSocket 路由不在這裡。
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = Path(__file__).resolve().with_name("url_snapshot.json")
SKIP_NAMESPACES = {"admin"}
CLOSURE_FUNC_NAMES = ("func", "view_func", "function", "view")


def setup_django():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()


def _closure_vars(func):
    code = getattr(func, "__code__", None)
    cells = getattr(func, "__closure__", None) or ()
    if code is None:
        return {}
    values = {}
    for name, cell in zip(code.co_freevars, cells):
        try:
            values[name] = cell.cell_contents
        except ValueError:  # 尚未賦值的 cell
            continue
    return values


def allowed_methods(callback):
    """回傳排序後的方法清單；推不出限制時回傳 ["ANY"]。"""
    view_class = getattr(callback, "view_class", None)
    if view_class is not None:
        methods = {m.upper() for m in view_class.http_method_names if hasattr(view_class, m)}
        if "GET" in methods:
            methods.add("HEAD")  # View.setup() 在有 get 沒 head 時自動補上
        return sorted(methods)
    allowed = None
    func, seen = callback, set()
    while func is not None and id(func) not in seen:
        seen.add(id(func))
        closure = _closure_vars(func)
        limit = closure.get("request_method_list")
        if isinstance(limit, (list, tuple, set, frozenset)):
            limit = {str(m).upper() for m in limit}
            allowed = limit if allowed is None else allowed & limit
        nxt = getattr(func, "__wrapped__", None)
        if nxt is None:
            nxt = next((closure[n] for n in CLOSURE_FUNC_NAMES if callable(closure.get(n))), None)
        func = nxt
    return sorted(allowed) if allowed is not None else ["ANY"]


def _walk(patterns, prefix="", namespace=None):
    from django.urls import URLPattern, URLResolver

    for entry in patterns:
        if isinstance(entry, URLResolver):
            ns = entry.namespace or namespace
            if ns in SKIP_NAMESPACES:
                continue
            yield from _walk(entry.url_patterns, prefix + str(entry.pattern), ns)
        elif isinstance(entry, URLPattern):
            yield prefix + str(entry.pattern), namespace, entry


def collect():
    """目前 ROOT_URLCONF 的 URL 清單（已排序）。需先 setup_django()。"""
    from django.urls import get_resolver

    rows = []
    for pattern, namespace, entry in _walk(get_resolver().url_patterns):
        name = entry.name
        if name and namespace:
            name = f"{namespace}:{name}"
        row = {"name": name, "pattern": pattern, "methods": allowed_methods(entry.callback)}
        alias = getattr(entry.callback, "view_initkwargs", {}).get("pattern_name")
        if alias:
            row["redirect_to"] = alias
        rows.append(row)
    rows.sort(key=lambda r: (r["name"] or "", r["pattern"]))
    return rows


def diff(expected, actual):
    """比對兩份清單，回傳人看得懂的差異列（空清單＝相同）。"""
    def key(row):
        return (row["name"], row["pattern"])

    old = {key(r): r for r in expected}
    new = {key(r): r for r in actual}
    lines = []
    for k in sorted(old.keys() - new.keys(), key=str):
        lines.append(f"- 消失：{k[0]}  {k[1]}")
    for k in sorted(new.keys() - old.keys(), key=str):
        lines.append(f"+ 新增：{k[0]}  {k[1]}")
    for k in sorted(old.keys() & new.keys(), key=str):
        if old[k] != new[k]:
            changed = {f: (old[k].get(f), new[k].get(f)) for f in set(old[k]) | set(new[k]) if old[k].get(f) != new[k].get(f)}
            lines.append(f"~ 變更：{k[0]}  {k[1]}  {changed}")
    if len(expected) != len(old) or len(actual) != len(new):
        lines.append(f"! 名稱＋路徑重複：快照 {len(expected) - len(old)} 筆、目前 {len(actual) - len(new)} 筆")
    return lines


def registry_name(row):
    """權限 middleware 判斷用的名稱：RedirectView 別名看轉址目標（同 ScreenAccessMiddleware）。"""
    return row.get("redirect_to") or row["name"]


def unregistered(rows):
    """回傳沒在權限 registry 登記的 URL 名稱；沒有名稱的 URL 也算（middleware 會一律拒絕）。"""
    from sales.access.registry import LOOKUPS, PERSONAL, REPORT_ROUTES, ROOT_ONLY, ROUTES, SPECIAL

    known = set(ROUTES) | PERSONAL | ROOT_ONLY | set(REPORT_ROUTES) | set(LOOKUPS) | SPECIAL
    return sorted({f"{registry_name(r)}（{r['pattern']}）" for r in rows if registry_name(r) not in known})


def load(path=SNAPSHOT):
    return json.loads(Path(path).read_text(encoding="utf-8"))["urls"]


def write(rows, path=SNAPSHOT):
    """一個 URL 一行，git diff 直接看得出哪一條變了。"""
    note = json.dumps("由 tools/refactor_guard/url_snapshot.py write 產生；搬移重構前後必須相同。", ensure_ascii=False)
    body = ",\n".join("  " + json.dumps(r, ensure_ascii=False) for r in rows)
    text = f'{{\n "note": {note},\n "count": {len(rows)},\n "urls": [\n{body}\n ]\n}}\n'
    json.loads(text)  # 自我檢查格式
    Path(path).write_text(text, encoding="utf-8", newline="\n")


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="URL 快照比對")
    parser.add_argument("action", choices=("check", "write"))
    args = parser.parse_args(argv)
    setup_django()
    rows = collect()
    if args.action == "write":
        write(rows)
        print(f"已寫入 {SNAPSHOT.relative_to(ROOT)}：{len(rows)} 個 URL")
        return 0
    problems = diff(load(), rows)
    missing = unregistered(rows)
    for line in problems:
        print(line)
    for name in missing:
        print(f"! 未登記權限 registry：{name}")
    if problems or missing:
        print(f"URL 快照不一致：差異 {len(problems)}、未登記 {len(missing)}")
        return 1
    print(f"URL 快照相同：{len(rows)} 個 URL，全部已登記權限 registry")
    return 0


if __name__ == "__main__":
    sys.exit(main())
