# 封存索引（Cold）

除非追查歷史，不載入這裡的文件。原文保留，不代表目前指令或規則；包含的相對連結以原位置理解，不批次改寫原文。

## 2026-09-19 文件分層

- [原 README](2026-09-19/README-before-context.md)：保存重構前功能描述及尚待重新核對的限制。
- [原治理](2026-09-19/CONSTITUTION.md)、[Gemini](2026-09-19/GEMINI.md)、[Copilot](2026-09-19/copilot-instructions.md)：有效內容已按職責集中；過時指令不再啟用。
- [舊 ERD](2026-09-19/erd.md)、[舊 CHANGELOG](2026-09-19/CHANGELOG.md)、[Odoo view 驗證](2026-09-19/validate_views.md)：不是現行 Django schema／發布紀錄。
- [2026-08 路線圖](2026-09-19/PRODUCT_IMPROVEMENT_ROADMAP.md)：已演進的設計，依現況與有效規則重新判斷。
- 舊 prompts 與四份 PR 原文分別保留於本期 `prompts/`、`PR/` 子目錄；原入口已轉為有效指引或導向頁。
- 大量舊 specs 保留原路徑，時效見 [specs 索引](../../specs/README.md)，不要求每次讀取。

## 2026-12-06 HANDOFF 清空（T-405 9-1）

- [2026-10-17 HANDOFF](2026-12-06/HANDOFF-2026-10-17.md)：清成空白範本前的原文。SSH 範本與各版退版注意已移到 [OPERATIONS](../reference/OPERATIONS.md)，發布前核對移到 [RELEASE_POLICY](../RELEASE_POLICY.md)，教學錄影提醒移到 `tools/tutorials/scenarios/open_order.py`。

## 2026-12-06 舊 Excel 匯入程式移除（T-405 9-3）

- [匯入流程規則](2026-12-06/BUSINESS_RULES-excel-import.md)：原 BUSINESS_RULES「Excel 匯入與識別」中描述上傳、預覽、主檔對應、重複判斷、重新匯入比對的條文；匯入單仍有效的規則留在 BUSINESS_RULES「匯入單（舊 Excel 匯入的訂單）」。

封存不是刪除；不得掃描 backups／logs／實際客戶輸出来補全文件。
