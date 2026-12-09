# 目前狀態

核對日期：2026-12-09。

- 版本：**2.59.7**（`config/release_notes.py`）；正式站 2.59.7，migration 至 0239。T-405 第 9 批（9-1 文件／CI／`tools/refactor_guard`、9-4 共用金額模組 `sales/services/money.py`、9-3 移除舊 Excel 匯入程式（資料表與舊網址保留）、9-2 CI 瀏覽器版面與無障礙檢查（`tools/ui_audit/`，基準檔已清空；`layout-audit.js` 只在 `?ui_audit=1` 載入）、9-5 訂單頁內嵌 JS 搬成 `static/js/order-form.js`（設定由 `order_form_config` json_script 帶入）、9-6 庫存 view 搬到 `sales/inventory_views.py`、9-7 車型與價格表 view 搬到 `vehicle_model_views.py`／`price_list_views.py`、9-8 通路 view 搬到 `sales_source_views.py`、9-9 帳號／客戶／車行方案 view 搬到 `account_views.py`／`customer_views.py`／`dealer_program_views.py`、9-10 表單／模型拆到 `*_forms.py`、`account_models.py`、`price_list_models.py`、9-11 移除舊 Odoo 匯入＋鍵盤焦點外框 已上線）。最近上線：2.59.7 現金單多收顯示應收負數＋應退客人、`order-form.js` 售價讀取等 `request-failure.js`；2.59.5 worker 相容 rq 3；2.59.4 T-483 交車前確認內距、T-484 worker 每 job 前後關連線＋交易閒置 60 秒、T-485 移除 T-476 舊程式；2.59.2 T-480 空狀態共用元件（`{% emptystate %}`／`empty-state.js`）；2.59.0 T-467 訂購單價款明細（`contract_ledger.py`，新舊版每次選）、T-470 圖片縮圖＋ETag（`image_cache.py`）、T-472 `request-failure.js`；2.58.0 T-468 儲存配件鍵、T-464／T-469 中古車過戶用語（0239）。營運總表（T-363）：所有數字與項目點擊統一從側邊滑出明細（href 仍是完整頁，Ctrl／⌘ 點擊照常換頁；片段端點 `operations/drawer/…`，權限比照完整頁，只列前 50 筆）；對帳頁兩個入口是例外，照常換頁並標「整頁 ↗」。各版內容看版本說明，規則看 BUSINESS_RULES（原廠代墊、訂單頁、撥款對帳、分期、獎勵、台數獎金、訂購單、建立訂單七步皆在其中）。
- 系統只給本店人員使用：無車行帳號、無代開單、無待接單，不用 Email 通知，不需設定預設店別。訂單頁 GET 只讀、全面自動儲存。收款明細可取消勾錯的「已確認」（已沖銷不可）。說明頁與手冊由 `sales/help/articles*.py` 產生。
- 正式資料已於 2026-10-05 依使用者要求清空，正在重建主檔；目前 10 個 SUZUKI 機種啟用並上架。重建順序見[手冊](../USER_MANUAL.md)〈系統清空後重建資料〉。
- 待辦：12 月底確認 eReady（Fun EV060L／76 Belt EV076SZV／Run EV076S）原廠獎勵 2027 年是否延續；結束日已於 11-11 清空，備份在主機 backups/t146_incentive_effective_to_20261111.json。本店單指定車行不算該車行基礎傭金（維持現行）。
- 帳號權限：三個業務帳號一致、業務全開；帳號管理、完整性報告限 admin；淨利店內帳號都看得到。2026-10-15 起取消淨利解鎖與敏感資料的密碼驗證／身分證遮罩（見 BUSINESS_RULES）。
- 部署：藍綠零停機 `./scripts/deploy_django.sh`（`--rollback` 秒退）；migration 先擴充後收斂，否則自動短暫停機（見 [OPERATIONS](../reference/OPERATIONS.md)）。
- 主機與 SSH：見 [OPERATIONS](../reference/OPERATIONS.md)。
- CI 由 PostgreSQL job 跑 Django 全套（不再跑 SQLite 全套），2.50.3 實測約 16 分鐘（PG 15、migration 13、其餘 1–2；上限 45）。O4 異地備份等 QNAP（T-406）。
- 規則：[商業規則](BUSINESS_RULES.md)、[UI](../reference/UI_GUIDELINES.md)；工具：[AI_TOOL_POLICY](../reference/AI_TOOL_POLICY.md)。1.23–1.34 見[發布歷史](../archive/2026-10-02/CURRENT_STATE-release-history.md)。
- 技術棧：Python 3.12、Django 5.2、HTMX、Channels、RQ、PostgreSQL 16、Redis 7。
