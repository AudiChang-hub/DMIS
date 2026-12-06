# 舊 Excel 匯入流程規則（封存）

封存日期：2026-12-06（T-405 9-3，移除舊 Excel 匯入程式）。原在 `docs/context/BUSINESS_RULES.md`「Excel 匯入與識別」，文字未改；描述的程式（`sales/services/legacy_import.py`、`import_order_review.py` 等）與測試已刪除，不再是現行規則。
匯入單仍有效的規則（款項、交車狀態、財務不被覆寫等）留在 BUSINESS_RULES「匯入單（舊 Excel 匯入的訂單）」。

- 程式在 `sales/services/legacy_import.py`（財務還原 `legacy_finance.py`）。畫面入口 2026-11-18 停用（T-243）：舊網址導回全部訂單，批次修改用匯出／匯回；已匯入資料照舊。
- 營運 Excel（銷貨表頭在第 3 列、進貨在第 1 列）**依表頭名稱取值，不依欄位字母**；對照表是 `SALES_HEADER_ALIASES`／`INVENTORY_HEADER_ALIASES`，Excel 改欄名時在那裡補別名。缺必要表頭（車種型號、引擎／車身號碼、車主名稱）會寫入 `preview_summary.blocking`，`confirm_import` 拒絕匯入；其餘缺少的表頭只進 `warnings`。財務欄位仍依 `legacy_finance.MAPPING` 的表頭名，改名時補 `LABEL_ALIASES`。
- 營運 Excel 上傳時可選要匯入的頁籤（`build_import_preview(batch, sheets=...)`，預設進貨、銷貨都匯入）；沒選的頁籤完全不讀取，選擇存在 `preview_summary.selected_sheets`（舊批次沒有此鍵視為兩者）。只匯銷貨時 `inventory_skipped`：不做庫存比對，銷貨訂單不連實體車輛，之後另匯進貨也不會回頭補連結。
- 進貨頁籤：數量 1＝可銷售、0＝已售出（`SOLD`）；M 欄寫調出時為已調出，兩者都列在庫存「已售出／調出」分頁；尺碼不匯入。無表頭的 M 欄（或表頭「存放／調車」「備註」）與其後無表頭的 N～P 欄由 `inventory_location_note.resolve` 合併判讀（後面的欄位較新；「調回工廠」記為原廠／總公司；其他號碼存備註）：車行名稱＝存放位置（只有在庫車才改實際位置，已售出記「曾放在 X」）、「XX調走／XX調」＝已調出、「XX領」＝車行領車（寫入 `disposition*`；數量 1 時以數量為準，只存備註）、馭盛／公司＝本店、其他存備註；車行主檔對不到時保留原文於 `disposition_dealer_name`。
- 匯入預覽的「待補主檔」（未對應的車型與通路）**沒處理完不能確認匯入**：`legacy_import_confirm` 在第一次確認時以 `unresolved_master_count` 擋下；已開始匯入後的續跑（失敗重試）不檢查。處理方式有三種：對應既有、快速新增、保留歷史文字；「其餘全部保留」由 `ignore_all_unmapped` 一次寫入（附當時待處理個數，清單被改過就拒絕），可用 `restore_ignored_mapping` 改回（僅限預覽階段）。保留歷史文字的車型匯入時用停用的「歷史資料」佔位車型，來源則為空。
- Email 格式不正確的歷史列：略過 Email 欄並在預覽提示，不列為錯誤。
- 「銀行」「匯款帳戶」逐列依內容歸位（純數字≥5 位為帳號），不信任表頭順序；兩欄都是文字或都是數字時依表頭放入並標示人工確認。車控與電池密碼不從 Excel 匯入；Excel 公式留下的 0 視為空白；公司贈品併入「其他」。
- `_sales_transaction_key(data)` 使用車輛識別（缺值退回型號／車牌）、類別、領牌／發票／訂單日期順序擇一，以及車主身分證號或姓名的正規化雜湊組成；以函式為精確來源。
- 無車輛識別的銷貨列另以 `_sales_plateless_key`（交易鍵去掉車牌欄）比對：同檔多列相同列為衝突；與已完成批次相同但交易鍵不同（車牌欄常混入備註）列為「疑似已匯入」衝突，須排除或補號碼。只作預覽檢查，不取代交易鍵。
- 銷貨預覽另與既有訂單比對（`sales/services/import_order_review.py`）：新交易鍵但與已匯入訂單同車主（證號或姓名）＋同型號＋同交易日、車輛識別不同，或新車識別已屬另一位車主的已匯入新車訂單 → 列為衝突，須排除、確認仍新增，或（僅前者）用 Excel 更新既有訂單；交易鍵相同但 Excel 與第一次匯入不同的列仍略過並提示，可選擇更新。更新只寫入勾選欄位，且系統值須仍等於上次匯入值（匯入後在系統改過的不覆蓋）；Excel 清空須另勾選才清除（車主姓名、證號、電話、地址不可清空）；領牌日期、型號、來源、顏色、分期與收款只顯示差異；已配車訂單不改識別、新增或移除舊車牌需在訂單處理。決定存於列的 `mapped_data._review`，人工修正該列會清除決定；確認時預覽後被改過的欄位會讓該列失敗、不覆寫。更新寫入 `OrderChange` 與 `legacy_import_update` 事件。測試 `test_import_order_review.py`。
- 修改唯一鍵、映射或補值之前，先提出方案與歷史資料影響；測試：`sales/tests/test_legacy_import.py`、`test_legacy_finance.py`。
