"""訂單總覽：把一張訂單的全部資料整理成唯讀清單，方便人員查看與複製。

只讀取既有欄位與顯示用屬性，不計算新金額；空白欄位以「—」顯示且不提供複製。
"""
from decimal import Decimal

from django.core.exceptions import ObjectDoesNotExist

from sales.services.money import fmt
from sales.services.registration_fee import registration_rate_label

EMPTY = "—"


def _credit_note(line):
    """配件金列的備註：實際折抵與作廢（T-305）；一般配件回傳空字串。"""
    if not line.is_credit:
        return ""
    text = f"配件金最多折到配件小計 0 元，實際折抵 {-line.effective_total:,.0f} 元"
    text += f"，{line.credit_void:,.0f} 元作廢" if line.credit_void else ""
    return "；".join(item for item in (text, line.note) if item)


def _text(value):
    return str(value or "").strip()


def _date(value):
    return value.strftime("%Y/%m/%d") if value else ""


def _datetime(value):
    if not value:
        return ""
    from django.utils import timezone
    return timezone.localtime(value).strftime("%Y/%m/%d %H:%M")


def _roc(value):
    if not value:
        return ""
    year = value.year - 1911
    return f"民國 {year} 年 {value.month} 月 {value.day} 日" if year > 0 else _date(value)


def _money(value):
    """畫面顯示 $12,345；複製時給純數字 12345，貼到其他表單不必再刪符號。"""
    return (
        fmt(value, missing="blank", blank="", convert="str", prefix="$"),
        fmt(value, missing="blank", blank="", convert="str", grouping=False),
    )


def _accessory_money(line, value):
    """配件明細表的金額欄：配件金列的負數把負號放在金額符號前（−$1,000，T-312），0 不帶負號；一般配件照 `_money`。"""
    if not line.is_credit or value in (None, ""):
        return _money(value)[0]
    number = Decimal(str(value))
    return ("−" if number < 0 else "") + _money(abs(number))[0]


def _row(label, value, *, copy=None, wide=False, mono=False):
    value = _text(value)
    return {
        "label": label,
        "value": value or EMPTY,
        "copy": (_text(copy) if copy is not None else value) if value else "",
        "wide": wide,
        "mono": mono,
    }


def _money_row(label, value, *, skip_zero=False):
    # skip_zero：0 元顯示「—」、不進複製（T-289 欄位固定，不再整列拿掉）。
    if skip_zero and not value:
        value = None
    shown, raw = _money(value)
    return _row(label, shown, copy=raw, mono=True)


def _balance_row(value):
    """「金額與付款」的尾款（T-509）：多收時印負數並註明應退，複製時給帶負號的純數字。"""
    if value >= 0:
        return _money_row("尾款", value)
    shown, raw = _money(-value)
    return _row("尾款", f"−{shown}（訂金多收，應退）", copy=f"-{raw}", mono=True)


def _display(order, field):
    if not getattr(order, field, None):
        return ""
    getter = getattr(order, f"get_{field}_display", None)
    return getter() if getter else getattr(order, field)


def _section(key, title, rows):
    rows = [row for row in rows if row]
    return {"key": key, "title": title, "rows": rows}


def _join(*items, sep="／"):
    return sep.join(_text(item) for item in items if _text(item))


def _dealer_reward_section(order, include_finance):
    """車行獎勵＝傭金＋活動獎勵（T-258）：與訂單頁第 5 步卡片共用同一份資料，不另外重算。

    一律輸出、欄位列固定（T-292）：平台單、本店單、0 元或沒有活動獎勵的欄位顯示「—」。
    傭金屬收支金額，沒有訂單作業權限（include_finance=False）時不列傭金兩列（依權限，不依單據）。
    """
    from sales.services.dealer_commission import order_commission_display
    from sales.services.dealer_reward_campaign import order_dealer_rewards

    commission = order_commission_display(order, getattr(order, "operations", None)) if include_finance else None
    rewards = order_dealer_rewards(order)
    commission_value = commission_copy = ""
    if commission:
        shown, commission_copy = _money(commission["amount"])
        note = f"，含已結算台數獎金 {_money(commission['volume_bonus'])[0]}" if commission["volume_bonus"] else ""
        commission_value = f"{shown}（{commission['state_label']}{note}）"
    totals = campaigns = reward_value = ""
    if rewards["lines"]:
        state = "已固定" if rewards["locked"] else "預估"
        totals = "、".join(f"{total['name']} {total['quantity']} {total['unit']}" for total in rewards["totals"])
        reward_value = f"{totals}（{state}）"
        campaigns = "、".join(dict.fromkeys(line.campaign_name for line in rewards["lines"]))
    # T-315：給付狀態（唯讀）與訂單頁「車行獎勵」卡同一份資料（`payouts.order_card`），列在這一區最後，
    # 不改既有列；沒有傭金權限時只列實物。勾選只在訂單頁第 5 步。
    payout_value = reward_paid_value = ""
    if commission or rewards["lines"]:
        from sales.reporting.payouts import order_card, status_text

        card = order_card(order, commission, rewards)
        parts = []
        for row in card["commission_rows"] if include_finance else ():
            amount = _money(row["amount"])[0]
            if row.get("batch"):
                parts.append(f"台數獎金 {amount} · {status_text(row['item'])}（整批發放）")
            else:
                parts.append(f"傭金 {amount} · {status_text(row['item']) if row['item'] else row['reason']}")
        payout_value = "；".join(parts)
        reward_paid_value = "、".join(
            f"{row['name']}（{row['campaign']}）{format(row['quantity'].normalize(), 'f')} {row['unit']} · "
            f"{status_text(row['item']) if row['item'] else row['reason']}"
            for row in card["reward_rows"]
        )
    rows = []
    if include_finance:
        rows.append(_row("傭金", commission_value, copy=commission_copy, mono=True))
    rows.extend([
        _row("活動獎勵", reward_value, copy=totals, wide=True),
        _row("來源活動", campaigns, wide=True),
        _row("活動獎勵給", rewards["dealer"].name if rewards["lines"] and rewards["dealer"] else ""),
    ])
    if include_finance:
        rows.append(_row("傭金給", commission["recipient"].name if commission and commission["recipient"] else ""))
        rows.append(_row("傭金給付", payout_value, wide=True))
    rows.append(_row("活動獎勵給付", reward_paid_value, wide=True))
    return _section("dealer_reward", "車行獎勵", rows)


# T-307 卡片成對排列：一列兩張、左右對齊（寬度不足時合成單欄，順序不變）。
# 所有區塊每張單一律輸出（T-292），車行獎勵、汰舊、取消與退款沒資料也列（各欄「—」）。
# 畫面卡片與跳轉按鈕依這個順序；sections（「複製全部」的順序與內容）不變。備註不是卡片，改成標題區的便條紙。
OVERVIEW_PAIRS = (
    ("owner", "vehicle"),
    ("registration", "trade_in"),
    ("order", "price"),
    ("installment", "delivery"),
    ("dealer_reward", "cancellation"),
)
NOTE_KEY = "note"
# 重點摘要四格（T-307）：最常看的四項，點一格跳到該卡片。
GLANCE_KEYS = ("owner", "vehicle", "registration", "trade_in")


def build_order_overview(order, *, include_finance=True):
    """回傳 {sections, cards, glances, note, tables, plain_text}。

    sections 為標籤／值（含備註，「複製全部」依此順序）；cards 為畫面上成對排列的卡片（OVERVIEW_PAIRS 順序，不含備註）；
    glances 為重點摘要四格（只顯示，不進複製內容）；note 為標題區便條紙的備註列；tables 為明細列。

    include_finance=False 時不列收入與支出明細（沒有訂單作業權限的人在訂單頁也看不到）。
    """
    model = order.vehicle_model
    vehicle = order.allocated_vehicle if order.allocated_vehicle_id else None
    operations = getattr(order, "operations", None)
    legacy_identifier = ""
    if not vehicle:
        try:
            legacy_identifier = order.legacy_snapshot.vehicle_identifier
        except ObjectDoesNotExist:
            pass
    # 中古車（T-482）：沒有庫存車時，號碼取開單或確認車輛資料時填的；領牌步驟叫過戶。
    legacy_identifier = legacy_identifier or (order.used_vehicle_identifier if not vehicle else "")
    step = order.registration_step_name
    from sales.services.customer_receivable import signed_customer_balance
    signed_balance = signed_customer_balance(order)

    sections = [
        _section("order", "訂單", [
            _row("訂單編號", order.number, mono=True),
            _row("狀態", order.display_status),
            # 只列訂單日期：系統建單時兩者相同；匯入單的 established_on 是領牌日，已有「實際領牌日期」。
            _row("訂單日期", _date(order.order_date)),
            _row("接單人", order.accepted_name or (order.accepted_by.get_full_name() or order.accepted_by.get_username()
                                                   if order.accepted_by_id else "")),
            _row("訂單來源", order.source_display),
            _row("交易類型", _display(order, "transaction_type")),
            _row("開單公司", (order.print_company_snapshot or {}).get("legal_name", "") or (
                order.print_company.legal_name if order.print_company_id else "")),
        ]),
        _section("owner", "車主", [
            _row("車主類型", _display(order, "owner_type")),
            _row("姓名／公司名稱", order.owner_name),
            _row("英文姓名", order.owner_name_en),
            _row("證件號碼／統一編號", order.owner_id_number, mono=True),
            _row("生日（西元）", _date(order.owner_birth_date), mono=True),
            _row("生日（民國）", _roc(order.owner_birth_date)),
            _row("電話", order.owner_phone, mono=True),
            _row("Email", order.owner_email),
            _row("國籍", order.owner_nationality),
            _row("居留期限", _date(order.residence_expiry), mono=True),
            _row("戶籍／公司地址", order.owner_address, wide=True),
        ]),
        _section("vehicle", "車輛", [
            _row("廠牌", model.brand if model else ""),
            _row("車款", model.name if model else ""),
            _row("車型代碼", (model.get_model_code_display() if model and model.model_code else "")),
            _row("型號", getattr(model, "model_number", "") if model else "", mono=True),
            _row("年式", getattr(model, "model_year", "") if model else ""),
            _row("車色", order.color.label if order.color_id else ""),
            _row("引擎號碼", vehicle.engine_number if vehicle else legacy_identifier, mono=True),
            _row("車身號碼", vehicle.frame_number if vehicle else "", mono=True),
            _row("出廠年月", getattr(vehicle, "manufactured_year_month", "") if vehicle else ""),
            _row("確認車輛資料時間" if order.skips_inventory_allocation else "配車時間", _datetime(order.allocated_at)),
        ]),
        _section("registration", f"選號與{step}", [
            _row("選號方式", _display(order, "plate_choice")),
            _row("指定號碼與志願序", order.watched_numbers_display, wide=True),
            _row("領牌偏好備註", order.plate_preference_note, wide=True),
            _row("車牌號碼", order.final_plate_number, mono=True),
            # 未按「確認完成」的是預計日（T-172 A′）。
            _row(f"實際{step}日期" if order.registration_completed_at else f"預計{step}日期", _date(order.registration_date), mono=True),
            _row("強制險期間", _display(order, "compulsory_insurance_period")),
            _row("費率級距", registration_rate_label(order.registration_rate_class, getattr(model, "displacement_cc", None))
                 if order.registration_rate_class else ""),
            _row(f"{step}完成", _join(_datetime(order.registration_completed_at), order.registration_completed_by, sep="　")),
            # 領牌步驟的發票號碼與發票日期（T-388，營運資料既有欄位；匯入單的舊值照樣顯示）。日期在前、號碼在後，和表單一致（T-391）。
            _row("發票日期", _date(operations.invoice_date) if operations else "", mono=True),
            _row("發票號碼", operations.balance_invoice_number if operations else "", mono=True),
        ]),
        _dealer_reward_section(order, include_finance),
        _section("price", "金額與付款", [
            _money_row("車價", order.vehicle_price),
            _row("付款方式", "\n".join(order.payment_split_lines), wide=True),
            _money_row("牌險", order.plate_insurance_fee, skip_zero=True),
            _money_row("選號費", order.plate_selection_fee, skip_zero=True),
            _money_row("動保設定費", order.lien_registration_fee, skip_zero=True),
            _money_row("配件合計", order.accessory_total, skip_zero=True),
            _money_row("其他費用合計", order.other_fee_total, skip_zero=True),
            _money_row("已核准折扣", order.approved_discount_amount, skip_zero=True),
            _row("折扣原因", order.discount_reason if order.approved_discount_amount else ""),
            # 分期外應收＝扣訂金前客人自付的部分（使用者 2026-10-20），尾款才扣訂金。
            _money_row("分期外應收", order.customer_receivable_total
                       if order.payment_type == order.PaymentType.INSTALLMENT else None),
            _money_row("訂金", order.deposit_amount),
            _row("訂金收款日", _date(order.deposit_date) if order.deposit_amount else "", mono=True),
            _row("訂金收款方式", _display(order, "deposit_method") if order.deposit_amount else ""),
            _balance_row(signed_balance),
        ]),
    ]

    # 分期單訂金多收的琥珀提醒（T-431 A-04）：接在「金額與付款」最下方，只顯示、不進複製內容。
    # T-509（使用者 2026-12-09 選 B）：訂金超過客人應付時尾款已寫「−$X（訂金多收，應退）」，不再重複提醒。
    from sales.services.deposit_step import deposit_overpaid_notice
    next(section for section in sections if section["key"] == "price")["notice"] = (
        "" if signed_balance < 0 else deposit_overpaid_notice(order))

    # 分期一律列出（現金單各欄「—」），區塊位置不因付款方式改變（T-289）。
    sections.append(_section("installment", "分期", [
        _row("分期公司", order.installment_company),
        _money_row("分期金額", order.installment_amount, skip_zero=True),
        _row("期數", f"{order.installment_periods} 期" if order.installment_periods else "",
             copy=str(order.installment_periods or "")),
        _money_row("每期金額", order.installment_monthly, skip_zero=True),
        _money_row("分期開辦費", order.installment_opening_fee, skip_zero=True),
        _row("申請日期", _date(order.installment_applied_on), mono=True),
        _row("審核狀態", _display(order, "installment_status")),
        _row("核准／拒絕日期", _date(order.installment_decided_on), mono=True),
    ]))

    # 汰舊、取消與退款一律列出（沒有汰舊／未取消各欄「—」），區塊位置不因資料有無改變（T-292）。
    has_trade_in = order.is_trade_in_subsidy or bool(order.trade_in_plate)
    same = order.old_owner_same_as_owner

    def old_owner(own, other):
        return (own if same else other) if has_trade_in else ""

    # 中古車沒有汰舊與舊車主資料（T-443）：不列這一區；其他交易類型照舊一律列出。
    if order.offers_subsidy:
        sections.append(_section("trade_in", "汰舊", [
            _row("舊車車牌", order.trade_in_plate, mono=True),
            _row("新舊車主", ("同一人" if same else "不同人") if has_trade_in else ""),
            _row("舊車主姓名", old_owner(order.owner_name, order.old_owner_name)),
            _row("舊車主證件號碼", old_owner(order.owner_id_number, order.old_owner_id_number), mono=True),
            _row("舊車主電話", old_owner(order.owner_phone, order.old_owner_phone), mono=True),
            _row("舊車主戶籍", old_owner(order.owner_address, order.old_owner_household_address), wide=True),
            _money_row("舊車估價", order.old_vehicle_valuation, skip_zero=True),
        ]))

    sections.append(_section("delivery", "交車", [
        _row("交車方式", _display(order, "delivery_method")),
        _row("交車地點", order.delivery_destination, wide=True),
        _row("交車完成", _join(_datetime(order.delivered_at), order.delivered_by, sep="　")),
    ]))

    sections.append(_section("cancellation", "取消與退款", [
        _row("取消原因", order.cancellation_reason),
        _row("取消說明", order.cancellation_note, wide=True),
        _money_row("退款金額", order.refund_amount, skip_zero=True),
        _row("退款方式", _display(order, "refund_method")),
        _row("退款帳號／交易資訊", order.refund_reference, wide=True),
        _row("退款完成日期", _date(order.refund_completed_on), mono=True),
        _money_row("沒收金額", order.forfeited_amount, skip_zero=True),
    ]))

    sections.append(_section("note", "備註", [_row("備註", order.note, wide=True)]))

    tables = []
    accessories = order.accessory_lines
    # 明細表一律列出（沒有資料顯示空狀態）：加購→其他費用→補助項目→收支（T-289、T-292）。
    tables.append({
        "key": "accessories",
        "title": "加購項目與贈品",
        "empty": "沒有加購項目或贈品",
        "columns": ("項目", "類型", "數量", "單價", "工資", "小計", "備註"),
        "numeric": (2, 3, 4, 5),
        "rows": [
            (line.name, "配件金" if line.is_credit else line.get_line_type_display(), str(line.quantity), _accessory_money(line, line.amount),
             _money(line.labor_fee)[0], _accessory_money(line, line.effective_total), _credit_note(line) or line.note or EMPTY)
            for line in accessories
        ],
    })
    tables.append({
        "key": "fees",
        "title": "其他費用",
        "empty": "沒有其他費用",
        "columns": ("項目", "金額"),
        "numeric": (1,),
        "rows": [(fee.name, _money(fee.amount)[0]) for fee in order.other_fees.all()],
    })
    # 中古車沒有補助（T-443）：不列補助項目表。
    if order.offers_subsidy:
        tables.append({
            "key": "subsidies",
            "title": "補助項目",
            "empty": "沒有補助項目",
            "columns": ("類別", "項目", "預計金額", "申請日期", "狀態", "備註"),
            "numeric": (2,),
            "rows": [
                (item.get_category_display(), item.item_name, _money(item.expected_amount)[0],
                 _date(item.applied_on) or EMPTY, item.get_status_display(), item.note or EMPTY)
                for item in order.subsidy_items.all()
            ],
        })
    # 沒有訂單作業權限時不列收入與支出明細。
    if include_finance:
        from sales.services.payment_summary import installment_disbursement_basis
        payments = list(order.payment_records.all())
        basis = installment_disbursement_basis(order, payments)
        tables.append({
            "key": "payments",
            "title": "收入與支出",
            "empty": "尚無收入與支出紀錄",
            "columns": ("項目", "應收", "實收", "收款日期", "付款方式", "備註"),
            "numeric": (1, 2),
            "rows": [
                (record.item_name, _money(record.expected_amount)[0], _money(record.received_amount)[0],
                 _date(record.received_on) or EMPTY, record.payment_method or EMPTY, record.note or EMPTY)
                for record in payments
            ],
            # 分期公司撥款列的小字（T-431 A-03）：只顯示，不進複製內容。
            "hints": [f"預計＝{basis['formula']}" if basis and record.system_key == "installment_disbursement" else ""
                      for record in payments],
        })

    for table in tables:
        # 畫面用：每格帶欄名（手機版表格轉卡片時顯示）與是否靠右；複製用：Tab 分隔，可直接貼進試算表。
        table["lines"] = [
            {
                "copy": "	".join(row),
                "cells": [(column, cell, index in table["numeric"]) for index, (column, cell) in enumerate(zip(table["columns"], row))],
                "hint": hint,
            }
            for row, hint in zip(table["rows"], table.get("hints") or [""] * len(table["rows"]))
        ]
    by_key = {section["key"]: section for section in sections}
    # 中古車沒有汰舊卡（T-443），其他訂單每張卡都有。
    cards = [by_key[key] for pair in OVERVIEW_PAIRS for key in pair if key in by_key]
    note = by_key[NOTE_KEY]["rows"][0]
    return {
        "sections": sections, "cards": cards, "glances": _glances(order, sections), "note": note,
        "payment_glance": _payment_glance(order) if include_finance else None,
        "tables": tables, "plain_text": _plain_text(order, sections, tables),
    }


def _glances(order, sections):
    """重點摘要四格：取各卡片既有的值組成，不另外計算；沒有資料的格顯示「—」。"""
    values = {section["key"]: {row["label"]: row["copy"] and row["value"] for row in section["rows"]} for section in sections}
    titles = {section["key"]: section["title"] for section in sections}
    # 中古車沒有汰舊卡（T-443）：摘要不列汰舊格。
    owner, vehicle, registration, trade_in = (values.get(key) for key in GLANCE_KEYS)

    if order.registration_completed_at:
        # 已按「確認完成」：實際領牌日（沒填日期就用完成時間的日期）。
        from django.utils import timezone
        done_on = order.registration_date or timezone.localtime(order.registration_completed_at).date()
        plate_state, tone = f"已{order.registration_step_name} {_date(done_on)}", "done"
    elif order.registration_date:
        plate_state, tone = f"預計 {_date(order.registration_date)}", "plan"
    else:
        plate_state, tone = "", ""
    has_trade_in = bool(trade_in and (trade_in["舊車車牌"] or trade_in["新舊車主"]))

    def glance(key, main, lines, *, none=False):
        main = main or ""
        return {
            "key": key, "title": titles[key], "main": main or EMPTY, "none": none or not main,
            "lines": [{"label": label, "value": value or EMPTY, "blank": not value, "tone": tone if value else ""}
                      for label, value, tone in lines],
        }

    glances = [
        glance("owner", owner["姓名／公司名稱"], [("電話", owner["電話"], "")]),
        glance("vehicle", _join(vehicle["廠牌"], vehicle["車款"], sep=" "),
               [("車色", vehicle["車色"], ""), ("引擎", vehicle["引擎號碼"], "")]),
        glance("registration", registration["選號方式"],
               [("車牌", registration["車牌號碼"], ""), (order.registration_step_name, plate_state, tone)]),
    ]
    if trade_in is not None:
        glances.append(glance("trade_in", "有汰舊" if has_trade_in else "無汰舊", [("舊車車牌", trade_in["舊車車牌"], "")],
                              none=not has_trade_in))
    return glances


def _payment_glance(order):
    """T-399 C-07（使用者 2026-12-03）：重點摘要最前面的「收款」格，只顯示、不進複製內容。

    數字取訂單頁同一份 payment_summary（不另算）：大字尚欠或已收清，小字應收、已收；分期單多一列分期撥款。
    取消類的單不列；沒有訂單作業權限時由呼叫端不列（同收入與支出明細）。車行單的應收寫「車行應付」（同 B-10）。
    """
    if order.is_cancelled_sale:
        return None
    from sales.services.payment_summary import payment_summary

    summary = payment_summary(order)
    dealer = order.source_type == order.SourceType.DEALER
    due = summary["customer_due"]
    if due > 0:
        main, tone = f"尚欠 {_money(due)[0]}", "due"
    elif summary["customer_overpaid"] > 0:
        # 多收（T-509，使用者 2026-12-09）：寫「應退 −$X」，同全部訂單列表（T-505）。
        main, tone = f"應退 −{_money(summary['customer_overpaid'])[0]}", "refund"
    else:
        main, tone = ("車行已付清" if dealer else "客人已收清"), "done"
    lines = [("車行應付" if dealer else "客人應收", _money(summary["customer_expected"])[0], ""),
             ("已收", _money(summary["customer_received"])[0], "")]
    if order.payment_type == order.PaymentType.INSTALLMENT and summary["lender_expected"] > 0:
        lender_due = summary["lender_due"]
        lines.append(("分期撥款", f"{_money(lender_due)[0]} 未撥" if lender_due > 0 else "已撥",
                      "plan" if lender_due > 0 else "done"))
    return {
        "key": "payments", "title": "收款", "main": main, "tone": tone,
        "lines": [{"label": label, "value": value, "blank": False, "tone": line_tone} for label, value, line_tone in lines],
    }


def _plain_text(order, sections, tables):
    """「複製全部」用的純文字：一行一欄，空白欄位略過。"""
    lines = [f"{order.owner_name}　{order.number}"]
    for section in sections:
        filled = [row for row in section["rows"] if row["copy"]]
        if not filled:
            continue
        lines.extend(["", f"【{section['title']}】"])
        lines.extend(f"{row['label']}：{row['value'].replace(chr(10), '、')}" for row in filled)
    for table in tables:
        if not table["rows"]:
            continue
        lines.extend(["", f"【{table['title']}】", "\t".join(table["columns"])])
        lines.extend("\t".join(cell for cell in row) for row in table["rows"])
    return "\n".join(lines)
