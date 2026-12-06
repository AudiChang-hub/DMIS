"""mock 路徑檢查：測試裡 `patch("模組.名稱")` 指到的名稱，必須還在那個模組。

用法（在 repo 根目錄）：
    python tools/refactor_guard/mock_paths.py                     # 只查「名稱已不存在」
    python tools/refactor_guard/mock_paths.py --base origin/main  # 另查「base 時定義在那裡、現在已搬走」

為什麼要第二種：函式從 `sales.views` 搬到 `sales.inventory_views` 後，如果 `sales.views` 為了其他呼叫端
仍 import 這個名稱，`patch("sales.views.X")` 不會出錯，但被測的程式改從新模組找 X，mock 悄悄失效、測試照樣通過。

- 只看字串目標：`patch("…")`、`mock.patch("…")`、`patch.dict("…")`、`patch.multiple("…", 名稱=…)`；
  `patch.object(物件, "名稱")` 的物件不是字串，不在檢查範圍。
- 只檢查 repo 內的模組（例如 `sales.*`、`config.*`）；`django.*` 等外部套件略過。
- 純靜態分析，不 import Django、不連資料庫。
"""
import argparse
import ast
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ast_equiv import ROOT, Tree, _git_show, _worktree  # noqa: E402

MULTIPLE_SPECIAL = {"spec", "spec_set", "create", "autospec", "new_callable"}


def _is_patch(func, aliases):
    if isinstance(func, ast.Name):
        return func.id in aliases
    return isinstance(func, ast.Attribute) and func.attr == "patch"


def patch_aliases(tree):
    aliases = {"patch"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ("unittest.mock", "mock"):
            aliases.update(a.asname or a.name for a in node.names if a.name == "patch")
    return aliases


def patch_targets(source):
    """回傳 [(行號, 目標字串)]。"""
    tree = ast.parse(source)
    aliases = patch_aliases(tree)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        first = node.args[0]
        if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
            continue
        func = node.func
        if _is_patch(func, aliases):
            found.append((node.lineno, first.value))
        elif isinstance(func, ast.Attribute) and _is_patch(func.value, aliases):
            if func.attr == "dict":
                found.append((node.lineno, first.value))
            elif func.attr == "multiple":
                for kw in node.keywords:
                    if kw.arg and kw.arg not in MULTIPLE_SPECIAL:
                        found.append((node.lineno, f"{first.value}.{kw.arg}"))
    return sorted(found, key=lambda item: item[0])


def check_target(head, base, target):
    """回傳問題說明；沒問題或不在檢查範圍回傳 None。"""
    parts = target.split(".")
    for cut in range(len(parts) - 1, 0, -1):
        module = ".".join(parts[:cut])
        info = head.info(module)
        if info is not None:
            break
    else:
        return None  # repo 外的模組
    name = parts[cut]
    defined_now = name in info.defs or name in info.consts
    exists = name in info.bindings or head.info(f"{module}.{name}") is not None or any(
        head.info(star) is not None and name in head.info(star).bindings for star in info.stars)
    if not exists:
        return f"{module} 已經沒有 {name}"
    if base is not None and not defined_now:
        old = base.info(module)
        if old is not None and (name in old.defs or name in old.consts):
            return f"{name} 原本定義在 {module}，現在已搬走（這裡只剩 import），mock 會失效"
    return None


def list_test_files():
    names = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    names += subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "*.py"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout.split()
    return sorted({n for n in names if "tests" in Path(n).parts or Path(n).name.startswith("test_")})


def scan(files, head, base, reader):
    problems, count = [], 0
    for path in files:
        source = reader(path)
        if source is None:
            continue
        for lineno, target in patch_targets(source):
            count += 1
            problem = check_target(head, base, target)
            if problem:
                problems.append(f"{path}:{lineno} patch(\"{target}\")：{problem}")
    return count, problems


def main(argv=None):
    parser = argparse.ArgumentParser(description="檢查測試的 mock 路徑")
    parser.add_argument("--base", help="搬移前的 git ref；給了才檢查「已搬走」")
    parser.add_argument("files", nargs="*", help="只查這些測試檔；省略時查全部測試")
    args = parser.parse_args(argv)
    head = Tree(_worktree)
    base = Tree(lambda path: _git_show(args.base, path)) if args.base else None
    count, problems = scan(args.files or list_test_files(), head, base, _worktree)
    for line in problems:
        print("! " + line)
    print(f"檢查 {count} 個 patch 目標，問題 {len(problems)} 個")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
