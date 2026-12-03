# 目前狀態

核對日期：2026-12-03。

- 版本：**2.51.0**（`config/release_notes.py`）；正式站 2.51.0，migration 至 0233。最近上線：2.51.0 T-402 第 6 批入口與資訊整理（本月至今卡、補助未申請、搜尋標色、庫存已放天數、可賣台數、日常作業選單、每月業績與傭金、報表匯出選單、給付頁應付）；2.50.4 T-399 金額看清楚、T-407 報表明細車種／車號；2.50.3 三批——T-397 疑似 bug 五項（交車完成提示加「前往結案」、無調價權限的分期單開辦費顯示、庫存調出一鍵送出、空白建單不留草稿、已取消單步驟顯示不適用）；T-398 技術面（錯誤完整 log、twisted 升級、拿掉 gunicorn、cloudflared 鎖 2026.3.0、首頁「備份需要檢查」提示）；T-403 對帳頁（待入帳／已入帳三格合計、平台每列預估、交車後已等欄與排列、實際金額空白停點）。2.50.2 領牌說明欄位順序（T-393）；2.50.1 領牌資料發票日期移到左邊、訂單總覽同序，說明截圖更新（T-391、T-389）。營運總表（T-363）：所有數字與項目點擊統一從側邊滑出明細（href 仍是完整頁，Ctrl／⌘ 點擊照常換頁；片段端點 `operations/drawer/…`，權限比照完整頁，只列前 50 筆）；對帳頁兩個入口是例外，照常換頁並標「整頁 ↗」。各版內容看版本說明，規則看 BUSINESS_RULES（原廠代墊、訂單頁、撥款對帳、分期、獎勵、台數獎金、訂購單、建立訂單七步皆在其中）。
- 系統只給本店人員使用：無車行帳號、無代開單、無待接單，不用 Email 通知，不需設定預設店別。訂單頁 GET 只讀、全面自動儲存。收款明細可取消勾錯的「已確認」（已沖銷不可）。說明頁與手冊由 `sales/help/articles*.py` 產生。
- 正式資料已於 2026-10-05 依使用者要求清空，正在重建主檔；目前 10 個 SUZUKI 機種啟用並上架。重建順序見[手冊](../USER_MANUAL.md)〈系統清空後重建資料〉。
- 待辦：12 月底確認 eReady（Fun EV060L／76 Belt EV076SZV／Run EV076S）原廠獎勵 2027 年是否延續；結束日已於 11-11 清空，備份在主機 backups/t146_incentive_effective_to_20261111.json。本店單指定車行不算該車行基礎傭金（維持現行）。
- 帳號權限：三個業務帳號一致、業務全開；帳號管理、完整性報告限 admin；淨利店內帳號都看得到。2026-10-15 起取消淨利解鎖與敏感資料的密碼驗證／身分證遮罩（見 BUSINESS_RULES）。
- 部署：藍綠零停機 `./scripts/deploy_django.sh`（`--rollback` 秒退）；migration 先擴充後收斂，否則自動短暫停機（見 [OPERATIONS](../reference/OPERATIONS.md)）。
- 主機與 SSH：見 [HANDOFF](HANDOFF.md)。
- CI 由 PostgreSQL job 跑 Django 全套（不再跑 SQLite 全套），2.50.3 實測約 16 分鐘（PG 15、migration 13、其餘 1–2；上限 45）。O4 異地備份等 QNAP（T-406）。
- 規則：[商業規則](BUSINESS_RULES.md)、[UI](../reference/UI_GUIDELINES.md)；工具：[AI_TOOL_POLICY](../reference/AI_TOOL_POLICY.md)。1.23–1.34 見[發布歷史](../archive/2026-10-02/CURRENT_STATE-release-history.md)。
- 技術棧：Python 3.12、Django 5.2、HTMX、Channels、RQ、PostgreSQL 16、Redis 7。
