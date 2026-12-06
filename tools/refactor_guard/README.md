# 搬移重構防護（refactor_guard）

T-405 第 9 批的拆檔、刪程式批次用來證明「只搬不改行為、URL 名稱不變」。只給開發與 CI 用，不屬於 runtime，也不進正式映像（`.dockerignore` 採 allowlist，沒有 `tools/`）。

在 repo 根目錄執行，Windows 先設 `PYTHONUTF8=1`，看 exit code 判斷成敗。

## 一次跑完本機 1～4

```powershell
python tools/refactor_guard/run.py --base origin/main
python tools/refactor_guard/run.py --base origin/main --allow-removed   # 刪程式的批次（S2）
```

## 各項檢查

| # | 檢查 | 指令 | 失敗代表 |
| --- | --- | --- | --- |
| 1 | URL 快照＋權限 registry | `python tools/refactor_guard/url_snapshot.py check` | URL 名稱、路徑樣式、允許的方法或轉址目標和 `url_snapshot.json` 不同；或有 URL 名稱沒登記在 `sales/access/registry.py` |
| 2 | AST 等價 | `python tools/refactor_guard/ast_equiv.py --base origin/main` | 搬走的函式／類別內容不同、用到的全域名稱在新檔綁到別的東西、原檔留下的被改過、或有只消失／只新增的 |
| 3 | mock 路徑 | `python tools/refactor_guard/mock_paths.py --base origin/main` | 測試 `patch("模組.X")` 的 X 已不在該模組，或 base 時定義在那裡、現在搬走只剩 import（mock 會悄悄失效） |
| 4 | 沒有新 migration | `python manage.py makemigrations --check --dry-run` | model 搬檔改到 app_label、類別名稱或欄位，Django 會想產生 migration；`--dry-run` 不寫檔，有變更時 exit 1 並列出 |
| 5 | CI PostgreSQL 全套 | 推送後看 CI | 測試數不等於上一版 ± 明列的增刪數 |
| 6 | 正式站唯讀驗證 | 部署後 | 受影響頁面 GET 不是 200，或有 URL 名稱 `reverse` 不到 |

- 1 由 `tests/refactor_guard/test_url_snapshot.py` 接進 CI（「Django 品質檢查」job）；2、3 是比對 git 前後兩版，搬移批次在本機跑，結果附在報告。
- **有意改 URL**（新增、刪除、改方法）時：`python tools/refactor_guard/url_snapshot.py write` 重產快照，在 commit 說明原因；搬移批次不可以重產。
- 允許的方法從 `require_http_methods` 系列 decorator 與 class-based view 推得；在函式裡自己判斷 `request.method` 的 view 記成 `"ANY"`。Django admin 與 Channels WebSocket 路由不在快照裡。
- 2 預設略過測試與 migration（測試要改 mock 路徑，由 3 檢查）；`--head <ref>` 比兩個 commit，`--files` 指定檔案。只比頂層函式與類別；常數只在被搬走時比對；import 列與 `urlpatterns` 這類原地指派不算修改。
- 3 只看字串目標（`patch`、`mock.patch`、`patch.dict`、`patch.multiple`），`patch.object` 不在範圍；外部套件（`django.*`）略過。

工具本身的測試：`python -m unittest discover -s tests/refactor_guard -v`（URL 快照那一組需要 Django，不連資料庫）。
