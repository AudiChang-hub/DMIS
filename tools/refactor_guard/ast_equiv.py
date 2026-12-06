"""AST 等價檢查：證明搬移批次「只搬不改」。

用法（在 repo 根目錄）：
    python tools/refactor_guard/ast_equiv.py --base origin/main            # 比對 base 與目前工作樹
    python tools/refactor_guard/ast_equiv.py --base main~1 --head HEAD     # 比對兩個 commit
    python tools/refactor_guard/ast_equiv.py --base origin/main --files sales/views.py sales/inventory_views.py

檢查內容（只看模組頂層的函式與類別；常數只在被搬走時比對）：
1. 從 A 檔消失、在 B 檔出現的同名函式／類別，`ast.dump` 必須完全相同（不比行號；decorator、docstring 都算）。
2. 搬過去的程式用到的每個全域名稱（helper、import、常數），在新模組必須綁到同一個東西
   （例如舊檔的 `_money` 和新檔的 `_money` 是兩個不同函式，就算失敗）。
3. 留在原檔的函式與類別不可被修改（import 列與其他頂層指派不算）。
4. 只消失沒出現、或只出現不知從哪來的函式與類別，預設也算失敗（`--allow-removed`、`--allow-added` 放行）。

預設略過測試與 migration（測試要改 mock 路徑，另由 mock_paths.py 檢查）。
"""
import argparse
import ast
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEF_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
SKIP_PARTS = ("tests", "migrations")


def module_name(path):
    parts = Path(path).with_suffix("").as_posix().split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def module_paths(module):
    base = module.replace(".", "/")
    return (base + ".py", base + "/__init__.py")


class Tree:
    """一邊（base 或 head）的程式碼；reader(path) 回傳原始碼或 None。"""

    def __init__(self, reader):
        self.reader = reader
        self._cache = {}

    def source(self, module):
        for path in module_paths(module):
            text = self.reader(path)
            if text is not None:
                return path, text
        return None, None

    def info(self, module):
        if module not in self._cache:
            path, text = self.source(module)
            self._cache[module] = None if text is None else ModuleInfo(module, path, text)
        return self._cache[module]


def _top_statements(body):
    for stmt in body:
        yield stmt
        if isinstance(stmt, ast.If):
            yield from _top_statements(stmt.body)
            yield from _top_statements(stmt.orelse)
        elif isinstance(stmt, ast.Try):
            yield from _top_statements(stmt.body)
            for handler in stmt.handlers:
                yield from _top_statements(handler.body)
            yield from _top_statements(stmt.orelse)
            yield from _top_statements(stmt.finalbody)


class ModuleInfo:
    def __init__(self, module, path, text):
        self.module = module
        self.package = module if path.endswith("__init__.py") else module.rpartition(".")[0]
        tree = ast.parse(text)
        self.defs, self.consts, self.bindings, self.stars = {}, {}, {}, []
        for stmt in tree.body:  # 只算真正的頂層定義；if/try 內的只登記名稱綁定
            if isinstance(stmt, DEF_TYPES):
                self.defs[stmt.name] = stmt
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                if len(targets) == 1 and isinstance(targets[0], ast.Name):
                    self.consts[targets[0].id] = stmt
        for stmt in _top_statements(tree.body):
            if isinstance(stmt, DEF_TYPES):
                self.bindings[stmt.name] = ("local",)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    if alias.asname:
                        self.bindings[alias.asname] = ("module", alias.name)
                    else:
                        top = alias.name.split(".")[0]
                        self.bindings[top] = ("module", top)
            elif isinstance(stmt, ast.ImportFrom):
                source = self.absolute(stmt.module, stmt.level)
                for alias in stmt.names:
                    if alias.name == "*":
                        self.stars.append(source)
                    else:
                        self.bindings[alias.asname or alias.name] = ("from", source, alias.name)
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                for target in targets:
                    for node in ast.walk(target):
                        if isinstance(node, ast.Name):
                            self.bindings[node.id] = ("local",)

    def absolute(self, module, level):
        if not level:
            return module or ""
        package = self.package.split(".") if self.package else []
        if level > 1:
            package = package[: len(package) - (level - 1)]
        return ".".join(package + ([module] if module else []))


def resolve(tree, module, name, depth=0):
    """名稱最後綁到哪裡：("ref", 定義模組, 名稱)、("module", 模組) 或 ("unbound", 名稱)。"""
    info = tree.info(module)
    if info is None or depth > 10:
        return ("ref", module, name)
    binding = info.bindings.get(name)
    if binding is None:
        for star in info.stars:
            star_info = tree.info(star)
            if star_info is not None and name in star_info.bindings:
                return resolve(tree, star, name, depth + 1)
        if tree.info(f"{module}.{name}") is not None:
            return ("module", f"{module}.{name}")
        return ("unbound", name)  # builtins 或真的沒定義；兩邊一致就算相同
    if binding[0] == "local":
        return ("ref", module, name)
    if binding[0] == "module":
        return ("module", binding[1])
    target_module, attr = binding[1], binding[2]
    target = tree.info(target_module)
    if target is not None:
        if attr in target.bindings or target.stars:
            return resolve(tree, target_module, attr, depth + 1)
        if tree.info(f"{target_module}.{attr}") is not None:
            return ("module", f"{target_module}.{attr}")
    return ("ref", target_module, attr)


def free_names(node):
    """節點裡讀取、但不在節點內被指派或當參數的名稱。"""
    loaded, stored = set(), set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            (loaded if isinstance(child.ctx, ast.Load) else stored).add(child.id)
        elif isinstance(child, ast.arg):
            stored.add(child.arg)
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and child is not node:
            stored.add(child.name)
        elif isinstance(child, (ast.Global, ast.Nonlocal)):
            loaded.update(child.names)
    return loaded - stored


@dataclass
class Report:
    moved: list = field(default_factory=list)            # (名稱, 舊模組, 新模組)
    content_diffs: list = field(default_factory=list)    # (名稱, 舊模組, 新模組)
    binding_diffs: list = field(default_factory=list)    # (名稱, 舊模組, 新模組, 全域名稱, 舊綁定, 新綁定)
    modified_in_place: list = field(default_factory=list)  # (名稱, 模組)
    removed: list = field(default_factory=list)          # (名稱, 模組)
    added: list = field(default_factory=list)            # (名稱, 模組)
    moved_consts: list = field(default_factory=list)
    const_diffs: list = field(default_factory=list)

    def failed(self, allow_removed=False, allow_added=False):
        return bool(self.content_diffs or self.binding_diffs or self.modified_in_place or self.const_diffs
                    or (self.removed and not allow_removed) or (self.added and not allow_added))

    def lines(self):
        out = [f"搬移 {len(self.moved)} 個、內容差異 {len(self.content_diffs)} 個、全域綁定差異 {len(self.binding_diffs)} 個、"
               f"原地修改 {len(self.modified_in_place)} 個、只消失 {len(self.removed)} 個、只新增 {len(self.added)} 個；"
               f"常數搬移 {len(self.moved_consts)} 個、常數差異 {len(self.const_diffs)} 個"]
        out += [f"  搬移：{n}  {a} → {b}" for n, a, b in self.moved]
        out += [f"! 內容差異：{n}  {a} → {b}" for n, a, b in self.content_diffs]
        out += [f"! 全域綁定差異：{n}（{a} → {b}）用到的 {g}：{o} → {w}" for n, a, b, g, o, w in self.binding_diffs]
        out += [f"! 原地修改：{n}  {m}" for n, m in self.modified_in_place]
        out += [f"! 只消失：{n}  {m}" for n, m in self.removed]
        out += [f"! 只新增：{n}  {m}" for n, m in self.added]
        out += [f"  常數搬移：{n}  {a} → {b}" for n, a, b in self.moved_consts]
        out += [f"! 常數差異：{n}  {a} → {b}" for n, a, b in self.const_diffs]
        return out


def _pair(removed, added, dumps_old, dumps_new):
    """同名配對；同名有多個去處時優先配內容相同的。回傳 (配對, 剩下的 removed, 剩下的 added)。"""
    pairs, left_added = [], list(added)
    left_removed = []
    for name, old_mod in removed:
        candidates = [(n, m) for n, m in left_added if n == name]
        if not candidates:
            left_removed.append((name, old_mod))
            continue
        same = [c for c in candidates if dumps_new[c] == dumps_old[(name, old_mod)]]
        chosen = (same or candidates)[0]
        left_added.remove(chosen)
        pairs.append((name, old_mod, chosen[1]))
    return pairs, left_removed, left_added


def compare(base, head, modules):
    """base、head 是 Tree；modules 是要比對的模組名稱。"""
    report = Report()
    removed, added, c_removed, c_added = [], [], [], []
    dumps_old, dumps_new, cdumps_old, cdumps_new = {}, {}, {}, {}
    for module in sorted(modules):
        old, new = base.info(module), head.info(module)
        old_defs = old.defs if old else {}
        new_defs = new.defs if new else {}
        for name, node in old_defs.items():
            dumps_old[(name, module)] = ast.dump(node)
            if name in new_defs:
                if ast.dump(new_defs[name]) != dumps_old[(name, module)]:
                    report.modified_in_place.append((name, module))
            else:
                removed.append((name, module))
        for name, node in new_defs.items():
            dumps_new[(name, module)] = ast.dump(node)
            if name not in old_defs:
                added.append((name, module))
        old_consts = old.consts if old else {}
        new_consts = new.consts if new else {}
        for name in old_consts.keys() - new_consts.keys():
            c_removed.append((name, module))
            cdumps_old[(name, module)] = ast.dump(old_consts[name])
        for name in new_consts.keys() - old_consts.keys():
            c_added.append((name, module))
            cdumps_new[(name, module)] = ast.dump(new_consts[name])

    pairs, report.removed, report.added = _pair(removed, added, dumps_old, dumps_new)
    c_pairs, _, _ = _pair(c_removed, c_added, cdumps_old, cdumps_new)
    moved_map = {(b, n): a for n, a, b in pairs + c_pairs}

    def canon(binding):
        if binding[0] == "ref" and (binding[1], binding[2]) in moved_map:
            return ("ref", moved_map[(binding[1], binding[2])], binding[2])
        return binding

    for name, a, b in pairs:
        if dumps_new[(name, b)] != dumps_old[(name, a)]:
            report.content_diffs.append((name, a, b))
            continue
        report.moved.append((name, a, b))
        node = base.info(a).defs[name]
        for glob in sorted(free_names(node) | {name}):
            old_b, new_b = resolve(base, a, glob), canon(resolve(head, b, glob))
            if old_b != new_b:
                report.binding_diffs.append((name, a, b, glob, old_b, new_b))
    for name, a, b in c_pairs:
        target = report.moved_consts if cdumps_new[(name, b)] == cdumps_old[(name, a)] else report.const_diffs
        target.append((name, a, b))
    return report


def _git_show(ref, path):
    result = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=ROOT, capture_output=True)
    return result.stdout.decode("utf-8") if result.returncode == 0 else None


def _worktree(path):
    file = ROOT / path
    return file.read_text(encoding="utf-8") if file.is_file() else None


def changed_files(base, head):
    args = ["git", "diff", "--name-only", base] + ([head] if head else [])
    names = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    if not head:
        names += subprocess.run(["git", "ls-files", "--others", "--exclude-standard"], cwd=ROOT,
                                capture_output=True, text=True, check=True).stdout.split()
    return sorted({n for n in names if n.endswith(".py")})


def main(argv=None):
    parser = argparse.ArgumentParser(description="搬移前後的 AST 等價檢查")
    parser.add_argument("--base", required=True, help="搬移前的 git ref，例如 origin/main")
    parser.add_argument("--head", help="搬移後的 git ref；省略時讀目前工作樹（含未提交與未追蹤檔）")
    parser.add_argument("--files", nargs="*", help="只比對這些檔；省略時取 base 以來有變更的 .py")
    parser.add_argument("--include-tests", action="store_true", help="連測試與 migration 一起比對")
    parser.add_argument("--allow-removed", action="store_true", help="允許只消失的函式／類別（刪除批次用）")
    parser.add_argument("--allow-added", action="store_true", help="允許新出現的函式／類別")
    args = parser.parse_args(argv)
    files = args.files or changed_files(args.base, args.head)
    if not args.include_tests:
        files = [f for f in files if not any(p in Path(f).parts for p in SKIP_PARTS)]
    base = Tree(lambda path: _git_show(args.base, path))
    head = Tree((lambda path: _git_show(args.head, path)) if args.head else _worktree)
    report = compare(base, head, {module_name(f) for f in files})
    print(f"比對 {len(files)} 個檔：{', '.join(files) or '（無）'}")
    for line in report.lines():
        print(line)
    return 1 if report.failed(args.allow_removed, args.allow_added) else 0


if __name__ == "__main__":
    sys.exit(main())
