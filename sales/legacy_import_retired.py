"""T-243：舊 Excel 匯入（營運進銷貨與車行名冊）停用，批次修改改用全部訂單的匯出／匯回（T-232）。

T-405 9-3 起匯入程式（上傳、預覽、確認、逐列修正、既有訂單比對、換買家、改日期）已移除；舊網址名稱與路徑保留
（權限 registry 與舊版本說明的受眾規則仍用 `legacy_import_list`），GET、POST 一律導回全部訂單並說明，不讀寫任何資料。
已匯入的資料（匯入批次、匯入列、銷貨快照）與 model 都保留，報表、淨利、應收、對帳、匯出、引擎號碼查詢仍在讀。
"""
from django.contrib import messages
from django.shortcuts import redirect

RETIRED_MESSAGE = "舊 Excel 匯入已停用，批次修改請用全部訂單的匯出／匯回。"


def retired_import(request, *args, **kwargs):
    messages.info(request, RETIRED_MESSAGE)
    return redirect("order_list")
