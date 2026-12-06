"""舊 Excel 匯入單的測試資料（T-405 9-3）。

舊匯入程式已移除，正式站仍有匯入單：報表、淨利、應收、對帳、T-232 匯出、引擎號碼查詢都還在讀
LegacyImportBatch／LegacyImportRow（raw_data、mapped_data）與 LegacySalesSnapshot。這裡用 ORM 直接建立
「舊 confirm_import 匯入後」的同一組資料，給測試匯入單現行功能的測試使用；不讀 Excel、不呼叫匯入程式。

- 預設資料等於舊測試 workbook（銷貨第 4 列、進貨第 2 列）經舊匯入程式預覽、確認後的結果。
- 建立順序與欄位寫法照舊 `_commit_sales_row`／`_commit_inventory_row`（非「退訂換買家補匯」路徑）。
- 不支援舊匯入的主檔對應表（LegacyImportMasterMapping）：車型、車行只用名稱比對主檔，對不到建佔位車型。
- 移除前以逐欄對照測試證明與 confirm_import 相同（見 T-405 9-3 回報）。
"""
import hashlib
import json
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from sales.models import (
    LegacyImportBatch,
    LegacyImportRow,
    LegacySalesSnapshot,
    OrderChange,
    OrderEvent,
    OrderOperationsProfile,
    PaymentRecord,
    SalesOrder,
    SalesSource,
    Store,
    VehicleColor,
    VehicleInventory,
    VehicleModel,
    normalize_vehicle_identifier,
    normalize_vehicle_model_master_value,
    payment_ledger_maintenance,
)

PREVIEW_SCHEMA_VERSION = 9
IMPORT_ACTOR = "歷史資料匯入"

# 舊營運 Excel 銷貨頁籤第 3 列表頭（只有欄位名稱，沒有客戶資料）；raw_data 每列都有這 92 個鍵。
SALES_HEADERS = (
    "序號", "領牌日期", "車種型號", "油：引擎號碼、電：車身號碼",
    "車主名稱", "顏色", "收款價", "成本",
    "月份", "現金", "信用卡", "信用卡手續費支出",
    "分期手續費支出", "領牌稅金支出", "強制險支出", "選號支出",
    "中古車支出", "贈品、運費支出", "車行傭金支出", "友善車行獎金支出",
    "首賣獎金支出", "台數獎金支出", "領牌稅金收入", "強制險收入",
    "代辦費收入", "報廢代辦收入", "選號收入", "中古車收入",
    "報廢車收入", "手續費收入", "山葉獎金收入", "友善車行獎金收入",
    "其他收入", "實銷獎勵金", "促銷補助金", "分期補貼息",
    "強制險傭金", "信用卡傭金", "單筆淨利", "車行",
    "車行收款", "分期公司", "期數", "領牌日期2",
    "車牌號碼", "車主名稱2", "生日", "民國生日",
    "身分證字號", "戶籍地址", "手機", "Email",
    "工業局發票號碼", "發票日期", "尾款發票號碼", "補助方案",
    "補助金額", "銀行", "匯款帳戶", "申請日",
    "工業局", "環境部", "縣市政府", "舊車車主",
    "舊車車主身分證", "舊車牌照號碼", "舊車引擎號碼", "舊車廠牌",
    "排氣量", "出廠日期", "報廢日期", "回收日期",
    "舊車戶籍", "舊車車主電話", "車控帳號", "車控密碼",
    "電池合約方案", "電池合約啟用日期", "電池合約帳號", "電池合約密碼",
    "安全帽", "公司禮卷、匯款", "其他", "平台贈品",
    "欄1", "備註", "訂單日期", "公司贈品",
    "客服電話", "分期資訊", "特殊方案", "領牌年月",
)
SALES_RAW = {
    "領牌日期": "2026/08/01", "車種型號": "TEST125", "油：引擎號碼、電：車身號碼": " ab-123 ", "車主名稱": "舊欄姓名",
    "顏色": "白", "收款價": 70000, "成本": 60000, "現金": 70000, "車牌號碼": "ABC-1234", "車主名稱2": "正式車主",
    "身分證字號": "A123456789", "戶籍地址": "新北市測試路1號", "手機": "0912345678", "訂單日期": "2026/07/30",
}
SALES_MAPPED = {
    "transaction_type": "regular_new", "transaction_type_reason": "未發現特殊交易類型標記",
    "model_number": "TEST125", "identifier_raw": "ab-123", "identifier": "AB123",
    "owner_name": "正式車主", "owner_name_primary": "舊欄姓名", "owner_name_detail": "正式車主", "color": "白",
    "registration_date": "2026-08-01", "order_date": "2026-07-30", "plate_number": "ABC-1234",
    "historical_received_price": "70000", "cash_received": "70000", "card_received": "0", "payment_confirmed": False,
    "dealer_name": "", "dealer_name_raw": "", "installment_company": "", "installment_periods": 0,
    "owner_birth_date": None, "owner_id_number": "A123456789", "owner_address": "新北市測試路1號",
    "owner_phone": "0912345678", "owner_email": "", "invoice_date": None, "balance_invoice_number": "",
    "remittance_account": "", "bank_name": "", "trade_in_plate": "", "old_owner_name": "", "old_owner_id_number": "",
    "old_owner_same_as_owner": False, "old_owner_phone": "", "old_owner_household": "", "trade_in_marked": False,
    "old_vehicle_engine_number": "", "old_vehicle_brand": "", "old_vehicle_displacement_cc": None,
    "old_vehicle_manufactured_year_month": "", "scrapped_on": None, "recycled_on": None,
    "vehicle_control_account": "", "battery_plan": "", "battery_activated_on": None, "battery_account": "",
    "standard_gift": "", "company_voucher": "", "company_gift": "", "other_fulfillment": "", "platform_gift": "",
    "customer_service_phone": "", "installment_info": "", "sales_category": "", "note": "",
    "finance_reconciliation": {"status": "missing", "reason": "缺少原 Excel 單筆淨利，尚未核對"},
}
SALES_MESSAGES = ["銷貨與車主資料區姓名不同，採車主資料區", "財務待核對：缺少原 Excel 單筆淨利，尚未核對；匯入後不列入淨利合計。"]
SALES_NATURAL_KEY = "sales:AB123:new:2026-08-01:51ff20a57253"
INVENTORY_HEADERS = ("進貨日期", "車種型號", "車身號碼", "顏色", "尺碼", "數量", "單價", "總額", "月份", "出廠日期")
# 舊營運 Excel 有銷貨、進貨兩個頁籤；只有進貨頁籤的檔案（例如進貨補登）只記進貨。
WORKBOOK_SHEETS = ["銷貨", "進貨"]
SHEET_ORDER = {"進貨": 0, "車行": 1, "網路平台": 1, "銷貨": 2}
CHANNEL_SHEETS = ["車行", "網路平台"]


def _text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _decimal(value):
    if value in (None, "", "-"):
        return Decimal("0")
    try:
        return Decimal(str(value).replace(",", "").replace("$", "").strip())
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value).replace(".", "/").replace("-", "/")
    if not text:
        return None
    for fmt in ("%Y/%m/%d", "%Y/%m", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _clip(model, field, value):
    limit = model._meta.get_field(field).max_length
    text = _text(value)
    return text[:limit] if limit else text


def _join_unique_note_lines(*values):
    lines = []
    for value in values:
        for line in _text(value).splitlines():
            normalized = line.strip()
            if normalized and normalized not in lines:
                lines.append(normalized)
    return "\n".join(lines)


def _fingerprint(raw):
    return hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def sales_row(*, source_row=4, mapped=None, raw=None, messages=None, natural_key=SALES_NATURAL_KEY):
    """銷貨列：預設是舊測試 workbook 第 4 列；mapped／raw 只寫要改的欄位（raw 用 Excel 表頭）。"""
    raw_data = {header: None for header in SALES_HEADERS}
    raw_data.update(SALES_RAW)
    raw_data.update(raw or {})
    return {
        "sheet_name": "銷貨", "source_row": source_row, "raw_data": raw_data,
        "mapped_data": {**SALES_MAPPED, **(mapped or {})},
        "messages": list(SALES_MESSAGES if messages is None else messages), "natural_key": natural_key,
    }


def inventory_row(identifier_raw, quantity, *, source_row=2, notes=(), received_on="2026/03/01",
                  manufactured="2026/02", model_number="TEST125", color="白"):
    """進貨列：identifier_raw 是 Excel 原文（可含空白）；notes 是 M、N… 欄（存放／調車）文字。"""
    raw = {header: None for header in INVENTORY_HEADERS}
    raw.update({"進貨日期": received_on, "車種型號": model_number, "車身號碼": identifier_raw, "顏色": color,
                "數量": quantity, "出廠日期": manufactured})
    for column, text in zip("MNOP", notes):
        raw[column] = text
    identifier = normalize_vehicle_identifier(identifier_raw)
    return {
        "sheet_name": "進貨", "source_row": source_row, "raw_data": raw,
        "mapped_data": {
            "received_on": _date(received_on).isoformat(), "model_number": model_number,
            "identifier_raw": _text(identifier_raw), "identifier": identifier, "color": color, "quantity": quantity,
            "manufactured_year_month": manufactured, "location_notes": [text for text in notes if _text(text)],
        },
        "messages": [], "natural_key": identifier,
    }


def channel_row(*, source_row=3):
    """車行名冊預覽列（舊測試名冊的「測試車行」）。"""
    raw = {"店名": "測試車行", "負責人": "王先生", "電話一": "02-1234", "電話二": None, "手機": "0912", "傳真": None,
           "地址": "新北市", "三陽": None, "台鈴": "V", "排車容量": 5, "備註": "合作中"}
    return {
        "sheet_name": "車行", "source_row": source_row, "raw_data": raw,
        "mapped_data": {
            "name": "測試車行", "source_type": "dealer", "contact_name": "王先生", "phone": "02-1234", "phone_2": "",
            "mobile": "0912", "fax": "", "address": "新北市", "cooperation_scopes": ["suzuki_gas", "suzuki_electric"],
            "sym_capacity": None, "suzuki_capacity": 5, "holiday_gift": False, "has_line_group": False, "note": "合作中",
        },
        "messages": [], "natural_key": "dealer:測試車行",
    }


def _known_models():
    return {
        normalize_vehicle_model_master_value(value)
        for pair in VehicleModel.objects.values_list("model_number", "name")
        for value in pair
        if value
    }


def _preview_summary(import_type, rows, sheets, source_sheets):
    counts = {choice: 0 for choice, _label in LegacyImportRow.Action.choices}
    counts[LegacyImportRow.Action.CREATE] = len(rows)
    if import_type == LegacyImportBatch.ImportType.OPERATIONS:
        sales = [row["mapped_data"] for row in rows if row["sheet_name"] == "銷貨"]
        source_available = {
            row["mapped_data"]["identifier"] for row in rows
            if row["sheet_name"] == "進貨" and row["mapped_data"]["quantity"] == 1 and row["mapped_data"]["identifier"]
        }
        inventory_included = "進貨" in sheets
        system_available = set()
        if inventory_included:
            available = VehicleInventory.objects.filter(status=VehicleInventory.Status.AVAILABLE)
            system_available = set(available.values_list("normalized_engine_number", flat=True)) | set(
                available.values_list("normalized_frame_number", flat=True))
        system_available.discard(None)
        system_available.discard("")
        known_models = _known_models()
        known_sources = {name.casefold() for name in SalesSource.objects.values_list("name", flat=True)}
        validation = {
            "owner_name_differences": sum(
                bool(data.get("owner_name_primary") and data.get("owner_name_detail")
                     and data["owner_name_primary"] != data["owner_name_detail"])
                for data in sales
            ),
            "unmapped_models": sorted({
                data["model_number"] for data in sales
                if data.get("model_number") and normalize_vehicle_model_master_value(data["model_number"]) not in known_models
            }),
            "unmapped_sources": sorted({
                data["dealer_name"] for data in sales
                if data.get("dealer_name") and data["dealer_name"].casefold() not in known_sources
            }),
            "used_vehicle_sales": sum(data.get("transaction_type") == SalesOrder.TransactionType.USED for data in sales),
            "combined_fee_income_rows": 0,
            "source_available_count": len(source_available),
            "inventory_skipped": not inventory_included,
            "system_available_count": len(system_available),
            "source_only_inventory": sorted(source_available - system_available)[:100],
            "system_only_inventory": sorted(system_available - source_available)[:100],
        }
    else:
        validation = {"removed_source_keys": []}
    return {
        "parser_schema_version": PREVIEW_SCHEMA_VERSION, "source_rows": len(rows), "counts": counts,
        "errors": {}, "notices": {}, "warnings": [], "blocking": {},
        "selected_sheets": list(sheets) if import_type == LegacyImportBatch.ImportType.OPERATIONS else [],
        "sheets": list(source_sheets), "validation": validation,
    }


def create_import_batch(rows, *, confirm=True, import_type=LegacyImportBatch.ImportType.OPERATIONS, sheets=None,
                        source_sheets=None, filename="sales.xlsx", content=b"PK", file_size=None,
                        uploaded_by="tester", actor_name="tester"):
    """建立一個匯入批次與它的列；confirm=True 時照舊確認匯入建立訂單／庫存車，否則停在「待確認」預覽。

    rows 用 sales_row()／inventory_row()／channel_row() 產生；sheets 是當初勾選匯入的頁籤（預設＝列所在頁籤）。
    """
    rows = sorted(rows, key=lambda row: (SHEET_ORDER.get(row["sheet_name"], 9), row["source_row"]))
    if sheets is None:
        sheets = sorted({row["sheet_name"] for row in rows}, key=lambda name: SHEET_ORDER.get(name, 9))
    if source_sheets is None:
        source_sheets = CHANNEL_SHEETS if import_type == LegacyImportBatch.ImportType.CHANNELS else WORKBOOK_SHEETS
    batch = LegacyImportBatch.objects.create(
        import_type=import_type, source_file=SimpleUploadedFile(filename, content), original_filename=filename,
        file_sha256=hashlib.sha256(content).hexdigest(), file_size=len(content) if file_size is None else file_size,
        uploaded_by=uploaded_by,
    )
    batch.source_sheets = list(source_sheets)
    batch.preview_summary = _preview_summary(import_type, rows, sheets, source_sheets)
    batch.save(update_fields=["source_sheets", "preview_summary", "updated_at"])
    created = [
        LegacyImportRow.objects.create(
            batch=batch, sheet_name=row["sheet_name"], source_row=row["source_row"],
            fingerprint=_fingerprint(row["raw_data"]), natural_key=row["natural_key"],
            action=LegacyImportRow.Action.CREATE, raw_data=row["raw_data"], mapped_data=row["mapped_data"],
            messages=row["messages"],
        )
        for row in rows
    ]
    if confirm:
        _confirm(batch, created, actor_name)
    return batch


def _confirm(batch, rows, actor_name):
    started = timezone.now()
    for row in rows:
        if row.sheet_name == "進貨":
            _commit_inventory_row(row)
        elif row.sheet_name == "銷貨":
            _commit_sales_row(row, actor_name)
        else:
            raise ValueError("測試資料只建立銷貨與進貨的匯入結果。")
        row.save(update_fields=["action", "committed_model", "committed_pk", "updated_at"])
    finished = timezone.now()
    batch.status = LegacyImportBatch.Status.COMPLETED
    batch.result_summary = {"created": len(rows), "updated": 0, "skipped": 0, "excluded": 0, "conflicts": 0, "errors": 0}
    batch.confirmed_by = actor_name
    batch.confirmed_at = finished
    batch.processing_total = batch.processing_completed = len(rows)
    batch.processing_started_at = started
    batch.processing_finished_at = batch.processing_heartbeat_at = finished
    batch.processing_error = ""
    batch.save()


def _placeholder_model(model_number):
    from sales.services.vehicle_brands import canonical_vehicle_brand_name

    brand = canonical_vehicle_brand_name("歷史資料", create_missing=True)
    model, _ = VehicleModel.objects.get_or_create(
        brand=brand, name=model_number or "未辨識車型", model_number=model_number or "UNKNOWN",
        model_year=None, model_code="",
        defaults={"energy_type": VehicleModel.EnergyType.GAS, "displacement_cc": 125, "active": False},
    )
    return model


def _model_for_number(model_number):
    return (
        VehicleModel.objects.filter(model_number__iexact=model_number).first()
        or VehicleModel.objects.filter(
            factory_model_codes__normalized_code=normalize_vehicle_model_master_value(model_number)
        ).first()
        or VehicleModel.objects.filter(name__iexact=model_number).first()
        or _placeholder_model(model_number)
    )


def _color_for_model(model, name):
    color, _ = VehicleColor.objects.get_or_create(vehicle_model=model, name=name or "未記錄", defaults={"active": False})
    return color


def _default_store():
    return Store.objects.order_by("id").first() or Store.objects.create(name="總店", code="MAIN")


def _source_for_name(name):
    return SalesSource.objects.filter(name__iexact=name).first()


def _dealer_for_name(name):
    source = _source_for_name(name)
    return source if source and source.source_type == SalesSource.SourceType.DEALER else None


def _commit_inventory_row(row):
    from sales.services.inventory_location_note import resolve

    data = row.mapped_data
    model = _model_for_number(data["model_number"])
    color = _color_for_model(model, data["color"])
    store = _default_store()
    status = VehicleInventory.Status.AVAILABLE if data["quantity"] == 1 else VehicleInventory.Status.SOLD
    received_on = _date(data["received_on"]) or timezone.localdate()
    vehicle = VehicleInventory(
        vehicle_model=model, color=color, ownership_store=store, location_store=store,
        received_on=received_on, manufactured_year_month=data["manufactured_year_month"], status=status,
    )
    result = resolve(data.get("location_notes") or [""], received_on, data["quantity"] == 1, _dealer_for_name)
    if result["status"]:
        vehicle.status = result["status"]
    for field in ("disposition", "disposition_dealer", "disposition_dealer_name", "disposition_on", "note"):
        setattr(vehicle, field, result[field])
    if result["current_dealer"]:
        vehicle.current_dealer = result["current_dealer"]
    if model.energy_type == VehicleModel.EnergyType.GAS:
        vehicle.engine_number = data["identifier_raw"]
    else:
        vehicle.frame_number = data["identifier_raw"]
    vehicle.save()
    row.committed_model, row.committed_pk = "VehicleInventory", str(vehicle.pk)


def _commit_sales_row(row, actor_name):
    from sales.services.legacy_finance import import_financials
    from sales.services.order_search import rebuild_order_search_index

    data = row.mapped_data
    raw = row.raw_data
    model = _model_for_number(data["model_number"])
    color = _color_for_model(model, data["color"])
    is_new_sale = data.get("transaction_type") != SalesOrder.TransactionType.USED
    vehicle = None
    if is_new_sale and data["identifier"]:
        vehicle = (VehicleInventory.objects.filter(normalized_engine_number=data["identifier"]).first()
                   or VehicleInventory.objects.filter(normalized_frame_number=data["identifier"]).first())
    order_date = (_date(data["order_date"]) or _date(data["registration_date"]) or _date(data.get("invoice_date"))
                  or timezone.localdate())
    owner_id = data["owner_id_number"] or f"HIST-{str(row.batch_id)[:8]}-{row.source_row}"
    old_owner_same = bool(data.get("old_owner_same_as_owner"))
    old_owner_name = (data["owner_name"] or "歷史資料未填") if old_owner_same else data["old_owner_name"]
    old_owner_id_number = owner_id if old_owner_same and data["owner_id_number"] else (
        "" if old_owner_same else data["old_owner_id_number"]
    )
    source = _source_for_name(data.get("dealer_name", ""))
    order = SalesOrder.objects.create(
        order_date=order_date, established_on=_date(data["registration_date"]),
        status=SalesOrder.Status.ALLOCATION_PENDING,
        source=source, source_type=source.source_type if source else SalesOrder.SourceType.STORE,
        owner_name=data["owner_name"] or "歷史資料未填", owner_phone=data["owner_phone"] or "未提供",
        owner_email=data["owner_email"], owner_birth_date=_date(data["owner_birth_date"]),
        owner_address=data["owner_address"] or "未提供", owner_id_number=owner_id,
        vehicle_model=model, color=color, vehicle_price=0, actual_balance=0,
        balance_adjustment_reason="", vehicle_price_adjustment_reason="",
        transaction_type=SalesOrder.TransactionType.USED if not is_new_sale else (
            data.get("transaction_type") or SalesOrder.TransactionType.REGULAR_NEW
        ),
        registration_date=_date(data["registration_date"]), final_plate_number=data["plate_number"],
        payment_type=SalesOrder.PaymentType.INSTALLMENT if data["installment_periods"] else (
            SalesOrder.PaymentType.CARD if _decimal(data["card_received"]) else SalesOrder.PaymentType.CASH),
        installment_company=data["installment_company"], installment_periods=data["installment_periods"],
        trade_in_plate=data["trade_in_plate"],
        old_owner_same_as_owner=old_owner_same,
        old_owner_name=old_owner_name, old_owner_id_number=old_owner_id_number,
        old_owner_phone=_clip(SalesOrder, "old_owner_phone", data.get("old_owner_phone", "")),
        old_owner_household_address=_clip(SalesOrder, "old_owner_household_address", data.get("old_owner_household", "")),
        note=data.get("note", ""),
        is_trade_in_subsidy=is_new_sale and (bool(data["trade_in_plate"]) or bool(data.get("trade_in_marked"))),
        allocated_vehicle=vehicle,
    )
    if not data.get("plate_number"):
        # Excel 沒有車牌＝尚未領牌交車：待交車，保留預計領牌日期。
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.DELIVERY_PENDING)
    else:
        delivered_at = timezone.make_aware(datetime.combine(_date(data["registration_date"]) or order_date, time(hour=12)))
        SalesOrder.objects.filter(pk=order.pk).update(
            status=SalesOrder.Status.COMPLETED, delivered_at=delivered_at, delivered_by=IMPORT_ACTOR,
            registration_completed_at=delivered_at if data["registration_date"] else None,
            registration_completed_by=IMPORT_ACTOR if data["registration_date"] else "",
        )
    if vehicle:
        VehicleInventory.objects.filter(pk=vehicle.pk).update(
            status=VehicleInventory.Status.SOLD if data.get("plate_number") else VehicleInventory.Status.RESERVED)
    profile, _ = OrderOperationsProfile.objects.get_or_create(order=order)
    profile.dealer_name = data.get("dealer_name", "")
    for field, label in (
        ("vehicle_cost", "成本"), ("registration_tax_expense", "領牌稅金支出"),
        ("compulsory_insurance_expense", "強制險支出"), ("plate_selection_expense", "選號支出"),
        ("dealer_commission_expense", "車行傭金支出"), ("registration_tax_income", "領牌稅金收入"),
        ("compulsory_insurance_income", "強制險收入"), ("agency_fee_income", "代辦費收入"),
        ("plate_selection_income", "選號收入"), ("sales_bonus", "實銷獎勵金"), ("promotion_subsidy", "促銷補助金"),
        ("installment_interest_subsidy", "分期補貼息"), ("insurance_commission", "強制險傭金"),
        ("credit_card_commission", "信用卡傭金"),
    ):
        setattr(profile, field, _decimal(raw.get(label)))
    import_financials(profile, raw)
    profile.payment_confirmed = data["payment_confirmed"]
    profile.invoice_date = _date(data["invoice_date"])
    profile.old_vehicle_displacement_cc = data.get("old_vehicle_displacement_cc")
    ym = data.get("old_vehicle_manufactured_year_month")
    profile.old_vehicle_manufactured_on = _date(f"{ym}/01") if ym else None
    profile.scrapped_on = _date(data.get("scrapped_on"))
    profile.recycled_on = _date(data.get("recycled_on"))
    profile.battery_activated_on = _date(data.get("battery_activated_on"))
    for field, value in (
        ("balance_invoice_number", data["balance_invoice_number"]),
        ("bank_name", data["bank_name"]),
        ("remittance_account", data["remittance_account"]),
        ("old_vehicle_engine_number", data["old_vehicle_engine_number"]),
        ("old_vehicle_brand", data["old_vehicle_brand"]),
        ("vehicle_control_account", data["vehicle_control_account"]),
        ("battery_plan", data["battery_plan"]),
        ("battery_account", data["battery_account"]),
        ("helmet", data["standard_gift"]),
        ("company_gift_or_remittance", data.get("company_voucher", "")),
        ("platform_gift", data.get("platform_gift", "")),
        ("customer_service_phone", data.get("customer_service_phone", "")),
    ):
        setattr(profile, field, _clip(OrderOperationsProfile, field, value))
    profile.other_fulfillment = _join_unique_note_lines(
        data.get("other_fulfillment", ""),
        f"公司贈品：{data['company_gift']}" if data.get("company_gift") else "",
    )
    profile.installment_info = data.get("installment_info", "")
    profile.updated_by = actor_name
    profile.save()
    for key, amount, method in (("legacy_cash", data["cash_received"], "cash"), ("legacy_card", data["card_received"], "card")):
        if _decimal(amount):
            with payment_ledger_maintenance():
                PaymentRecord.objects.create(
                    order=order, system_key=key, item_name="歷史收款", expected_amount=_decimal(amount),
                    received_amount=_decimal(amount), received_on=order_date, payment_method=method,
                    confirmed=data["payment_confirmed"],
                )
    LegacySalesSnapshot.objects.create(
        order=order, import_row=row,
        historical_received_price=_decimal(data["historical_received_price"]),
        cash_received=_decimal(data["cash_received"]), card_received=_decimal(data["card_received"]),
        vehicle_identifier=data.get("identifier_raw") or data.get("identifier", ""),
        sales_category=data["sales_category"], raw_financials=raw,
    )
    rebuild_order_search_index(order.pk)
    row.committed_model, row.committed_pk = "SalesOrder", str(order.pk)


def create_imported_order(*, mapped=None, raw=None, inventory=False, **batch_options):
    """一張「已確認匯入」的銷貨訂單（預設車牌 ABC-1234＝已完成交車）；回傳 SalesOrder。

    沒有車牌的待交車單：mapped={"plate_number": ""}, raw={"車牌號碼": None}。
    inventory=True 時同一批也匯入進貨第 2 列（同一台車，數量 0），訂單會配到這台車。
    """
    rows = [sales_row(mapped=mapped, raw=raw)]
    if inventory:
        rows.append(inventory_row(" AB-123 ", 0, received_on="2026/07/01", manufactured="2026/06"))
    batch = create_import_batch(rows, **batch_options)
    return SalesOrder.objects.get(legacy_snapshot__import_row__batch=batch)


NO_PLATE = {"mapped": {"plate_number": ""}, "raw": {"車牌號碼": None}}


def record_excel_plate_update(order, *, plate="ABC-1234", source_row=4, reason="Excel 補車牌", actor_name="tester"):
    """舊「重新匯入、用 Excel 更新既有訂單的車牌」留在訂單上的結果：更新紀錄、匯入更新事件，待交車單一併完成交車。

    另建一個已完成的批次與一列（更新事件描述會寫來源列編號）；只重現訂單端的資料。
    """
    from sales.services import historical_delivery
    from sales.services.audit_note import with_note
    from sales.services.order_search import rebuild_order_search_index

    batch = LegacyImportBatch.objects.create(
        import_type=LegacyImportBatch.ImportType.OPERATIONS, source_file=SimpleUploadedFile("update.xlsx", b"PK"),
        original_filename="update.xlsx", file_sha256=hashlib.sha256(b"PK").hexdigest(), file_size=2,
        uploaded_by=actor_name, status=LegacyImportBatch.Status.COMPLETED, confirmed_by=actor_name,
        confirmed_at=timezone.now(),
    )
    row = LegacyImportRow.objects.create(
        batch=batch, sheet_name="銷貨", source_row=source_row, fingerprint="0" * 64, natural_key=SALES_NATURAL_KEY,
        action=LegacyImportRow.Action.UPDATE, mapped_data={**SALES_MAPPED, "plate_number": plate},
        committed_model="SalesOrder", committed_pk=str(order.pk),
    )
    order = SalesOrder.objects.get(pk=order.pk)
    before = order.final_plate_number
    order.final_plate_number = plate.upper()
    order.save()
    OrderChange.objects.create(
        order=order, reason=with_note(f"Excel 匯入更新（銷貨第 {source_row} 列）", reason),
        changes={"車牌": {"before": before, "after": plate}}, actor_name=actor_name,
    )
    OrderEvent.objects.create(
        order=order, event_type="legacy_import_update", actor_name=actor_name,
        description=f"來源列 {row.pk}（Excel 第 {source_row} 列）更新：車牌" + with_note("。其他欄位未變更", reason),
    )
    rebuild_order_search_index(order.pk)
    order.refresh_from_db()
    if historical_delivery.can_complete(order):
        historical_delivery.complete_imported_order(
            order.pk, plate=order.final_plate_number,
            delivered_on=order.registration_date or timezone.localdate(),
            actor=actor_name, reason=f"Excel 第 {source_row} 列補上車牌",
            event_type=historical_delivery.EVENT_IMPORT_COMPLETED,
        )
    return SalesOrder.objects.get(pk=order.pk)
