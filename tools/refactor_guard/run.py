"""搬移批次一次跑完本機防護 1～4；5、6 要到 CI 與正式站做，這裡只列提醒。

用法（在 repo 根目錄，先設 PYTHONUTF8=1）：
    python tools/refactor_guard/run.py --base origin/main
    python tools/refactor_guard/run.py --base origin/main --allow-removed   # 刪除程式的批次（例如 S2）

任何一步失敗，exit code 為 1；每一步的輸出照原樣印出，不吞掉。
"""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent


def main(argv=None):
    parser = argparse.ArgumentParser(description="搬移重構防護（本機 1～4）")
    parser.add_argument("--base", required=True, help="搬移前的 git ref，例如 origin/main")
    parser.add_argument("--allow-removed", action="store_true")
    parser.add_argument("--allow-added", action="store_true")
    args = parser.parse_args(argv)
    flags = [f for f, on in (("--allow-removed", args.allow_removed), ("--allow-added", args.allow_added)) if on]
    steps = [
        ("1 URL 快照與權限 registry", [sys.executable, str(HERE / "url_snapshot.py"), "check"]),
        ("2 AST 等價", [sys.executable, str(HERE / "ast_equiv.py"), "--base", args.base, *flags]),
        ("3 mock 路徑", [sys.executable, str(HERE / "mock_paths.py"), "--base", args.base]),
        ("4 沒有新的 migration", [sys.executable, "manage.py", "makemigrations", "--check", "--dry-run"]),
    ]
    results = []
    for title, command in steps:
        print(f"== {title} ==", flush=True)
        code = subprocess.run(command, cwd=ROOT).returncode
        results.append((title, code))
    print("== 結果 ==")
    for title, code in results:
        print(f"{'通過' if code == 0 else '失敗'}  {title}（exit {code}）")
    print("5 CI PostgreSQL 全套：測試數＝上一版 ± 明列的增刪數（看 CI log 的 Ran N tests）。")
    print("6 正式站唯讀驗證：已登入的 test Client 對受影響頁面 GET 回 200、所有 URL 名稱都能 reverse。")
    return 0 if all(code == 0 for _, code in results) else 1


if __name__ == "__main__":
    sys.exit(main())
