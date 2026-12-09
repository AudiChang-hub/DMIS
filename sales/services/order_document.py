"""T-489（使用者 2026-12-09 選 A）：車輛訂購單與個資同意書的網頁版面。

簽署頁直接嵌入網頁版（`templates/sales/documents/`、`static/css/order-document.css`）給客人確認；
T-514（使用者 2026-12-09 選 A）起，按下簽名時用 reportlab 產生存檔 PDF、未簽的列印也印 reportlab 空白 PDF
（`order_contract_pdf`、`privacy_consent_pdf`），兩者都讀這裡產生的資料，只有排版不同：
- 金額沿用 `contract_ledger`（新版價款明細）與 `contract_payment_amounts`（舊版收款資料），不另算一套。
- 條文沿用「說明文字管理」的 print_copy 文字鍵，改過的條文照樣生效。
- 中古車的引擎／車身號碼與車牌一律各自獨立一列（使用者 2026-12-09），「車型／車色」只放車型與車色；新車沒有這一列。
- 內容指紋（`document_signing.contract_terms`、`privacy_terms`）不變。

`display_digest` 是「確認畫面資料摘要」：簽署頁顯示的資料（不含時間、簽名）的 SHA-256，送出時重算比對、記進簽署事件。
`render_archive_html`／`build_web_pdf`（headless Chromium）只剩 2.62.x 舊單的背景轉檔在用，下一版收掉。
欣鈴退稅同意書不在範圍，維持 reportlab PDF。
"""
import base64
import hashlib
import json
from dataclasses import dataclass, field
from types import SimpleNamespace

from django.contrib.staticfiles import finders
from django.template.loader import render_to_string
from django.utils import timezone

from sales.services.money import fmt
from sales.services.print_company import validate_header
from sales.services.site_copy import print_copy
from sales.services.used_vehicle import detail_vehicle_text, is_used_vehicle_model

WEB_DOCUMENTS = ("contract", "privacy")
LAYOUT_LABEL = "網頁版"
STYLESHEET = "css/order-document.css"
# 兩聯各用一個具名頁面，列印與存檔的頁尾才印得出各自的聯別。
COPIES = {0: ("store", "店家留存聯"), 1: ("customer", "客戶留存聯")}
BLANK = "—"

TERM_KEYS = (
    ("contract.qualification", "□ 本人（或本公司）已自行審閱並詳讀中央或地方政府公告之補助辦法，包括申請資格、過戶限制及應備文件等。"),
    ("contract.subsidy", "□ 本人（或本公司）了解店方僅協助代辦補助申請，補助金額及核准與否以主管機關審核結果為準。"),
    ("contract.confirmation", "□ 本人（或本公司）了解並確認本訂購單所載車型、車色、價款、配件、付款方式及其他需求均屬正確。"),
    ("contract.registration", "□ 本人（或本公司）了解機車屬於財產登記制，經領牌不再是新車，領牌後無法辦理退換貨。"),
)
CONTRACT_NOTE = "本訂購單為交易內容確認文件；實際配車、領牌、交車及補助辦理進度依系統紀錄為準。"
PRIVACY_CLAUSES = (
    "1. 車主之個人資料係由台鈴工業股份有限公司（以下稱本公司）所蒐集。"
    "基於履行本契約、維修保養服務、事故處理、拖吊服務、保險及保險理賠、"
    "客戶關懷服務及行銷等目的，本公司得於中華民國境內，蒐集、處理及利用"
    "車主所提供之個人資料。蒐集個人資料類別包括：姓名、性別、身份證字號、"
    "出生日期、出生地、婚姻狀況、戶籍住址、聯絡地址、住家電話、行動電話、"
    "E-mail等識別個人者及其他為履行上述蒐集之目的所必要之相關個人資料。",
    "2. 車主同意基於上述目的之必要，台鈴工業股份有限公司得委託其關係企業、"
    "台鈴授權之經銷商，就個人資料蒐集、處理或是予以利用。個人資料之利用方式"
    "包括自動化機器或其他非自動化之利用方式。",
    "3. 車主瞭解在符合個人資料保護相關法令規定下，其得向本公司請求閱覽、"
    "補充、更正、停止蒐集、處理或利用，或抹除其個人資料，或請求提供該等資料之複製本。",
    "4. 車主瞭解如其不願提供上開個人資料，或要求本公司停止處理、利用或抹除其"
    "個人資料，可能導致上述部分或全部之目的無法完成，而對車主之權益有所影響。",
    "5. 本同意書如有未盡事宜，本公司將依個人資料保護法或其他相關法令之規定辦理。",
)


def uses_web_layout(document):
    """簽署頁是否嵌入網頁版文件給客人確認（訂購單、個資同意書）；只管顯示，存檔與列印一律是 reportlab PDF（T-514）。"""
    return document in WEB_DOCUMENTS


def _text(value, default=BLANK):
    text = str(value or "").strip()
    return text or default


def money(value):
    return fmt(value)


@dataclass
class InfoField:
    label: str
    lines: list
    span: str = ""  # ""｜span2（占兩格）｜wide（整列）
    key: str = ""


def _copy_source():
    """print_copy 需要一個可掛快取的物件；同一次產生共用一個，說明文字只查一次。"""
    return SimpleNamespace()


def vehicle_text(model):
    """車型／車色格的車型：中古車開單時打字的車型掛在佔位廠牌「中古車」下，只印打的字（使用者 2026-12-09，
    交易類型已寫「中古車交易」）；新車照舊「廠牌 車型」。"""
    if is_used_vehicle_model(model):
        return _text(model.name)
    return f"{_text(model.brand)} {_text(model.name)}"


def info_fields(order):
    """「訂單與車主資料」：A4 與寬畫面三組一列（順序同 reportlab 版），窄畫面一組一列。"""
    installment = "／".join(item for item in (
        order.installment_company,
        f"{order.installment_periods} 期" if order.installment_periods else "",
        f"每期 ${money(order.installment_monthly)}" if order.installment_monthly else "",
    ) if item)
    delivery = order.get_delivery_method_display() + (
        f"／{order.delivery_destination}" if order.delivery_destination else "")
    plate = "／".join(item for item in (
        order.get_plate_choice_display(),
        order.watched_numbers_display or order.plate_preference_note,
    ) if item)
    model = order.vehicle_model
    fields = [
        InfoField("車主姓名", [_text(order.owner_name)]),
        InfoField("交易類型", [order.get_transaction_type_display()]),
        InfoField("訂單來源", [_text(order.source.name if order.source_id else "馭盛")]),
        InfoField("行動電話", [_text(order.owner_phone)]),
        InfoField("付款方式", list(order.payment_split_lines)),
        InfoField("分期資訊", [_text(installment)]),
        InfoField("戶籍地址", [_text(order.owner_address)], "wide"),
        InfoField("車型／車色", [f"{vehicle_text(model)}／{_text(order.color.label)}"], key="vehicle"),
        InfoField("交車方式", [_text(delivery)]),
        InfoField("選號需求", [_text(plate)]),
    ]
    if order.is_used_transaction:
        # 使用者 2026-12-09：中古車號碼與車牌各自獨立一列，沒填印「—」；新車沒有這一列。
        fields += [
            InfoField("引擎／車身號碼", [_text(order.used_vehicle_identifier)], key="used_identifier"),
            InfoField("車牌", [_text(order.final_plate_number)], "span2", key="used_plate"),
        ]
    fields.append(InfoField("備註", [_text(order.note)], "wide"))
    return fields


def subsidy_fields(order):
    """汰舊／補助資料（新舊版共用）；舊車主姓名與車牌訂單階段不會填，不列（使用者 2026-10-20）。"""
    kind = "、".join(item.item_name for item in order.subsidy_items.all()) or (
        order.subsidy_type if order.is_trade_in_subsidy else "") or "無"
    owners = ("同一人" if order.old_owner_same_as_owner else "不同人") if order.is_trade_in_subsidy else BLANK
    return [InfoField("補助類型", [_text(kind)]), InfoField("新舊車主", [owners], "span2")]


def _credit_money(value):
    """與 reportlab 版相同：配件金負號用全形「－」，0 不帶負號，不加 $（T-313）。"""
    return ("－" if value < 0 else "") + money(abs(value))


@dataclass
class DetailRow:
    category: str
    item: str
    unit: str
    subtotal: str
    quantity: str = "1"


def contract_detail_rows(order):
    """舊版「車價與費用明細」逐列內容：類別｜項目｜數量｜單價｜小計（不印「說明」欄）。
    網頁版與 reportlab PDF（`order_contract_pdf.draw_order_copy`）都讀這一份（T-514）。"""
    from sales.services.order_contract_pdf import contract_payment_amounts, printed_detail_total

    def row(category, item, value, quantity="1", subtotal=None):
        return DetailRow(category, item, value, value if subtotal is None else subtotal, str(quantity))

    rows = [row("車價", _text(detail_vehicle_text(order.vehicle_model)), money(order.vehicle_price))]
    plate = money(order.plate_insurance_fee) if order.plate_insurance_fee else BLANK
    if order.plate_insurance_auto:
        plate = "另計"  # 照系統算的牌險不印金額（使用者 2026-10-20）
    rows.append(row("稅金", "牌險", plate))
    rows += [row("其他", _text(fee.name), money(fee.amount)) for fee in order.other_fees.all()]
    if order.plate_selection_fee:
        rows.append(row("其他", "選號費", money(order.plate_selection_fee)))
    if order.lien_registration_fee:
        rows.append(row("其他", "動保設定費", money(order.lien_registration_fee)))
    for accessory in order.accessory_lines:
        if accessory.is_credit:
            # 配件金（T-305）：單價印面額、小計印實際折抵，逐列加總才會等於總價。
            rows.append(row("配件金", _text(accessory.name), _credit_money(accessory.amount), accessory.quantity,
                            _credit_money(accessory.effective_total)))
        else:
            rows.append(row("配件", _text(accessory.name), money(accessory.amount + accessory.labor_fee),
                            accessory.quantity, money(accessory.line_total)))
    if order.approved_discount_amount:
        rows.append(row("其他", _text(order.discount_reason, "已核准優惠"), f"-{money(order.approved_discount_amount)}"))
    if order.old_vehicle_tax:
        rows.append(row("其他", "舊車稅金", money(order.old_vehicle_tax)))
    if order.old_vehicle_valuation:
        rows.append(row("其他", "舊車估價折抵", f"-{money(order.old_vehicle_valuation)}"))
    if order.effective_installment_fee:
        rows.append(row("分期", "分期開辦費", money(order.installment_opening_fee)))
    amounts = contract_payment_amounts(order)
    # 收支頁人工調整過應收時，差額列成一筆，明細合計才等於收款資料的總價。
    adjustment = amounts["total"] - printed_detail_total(order)
    if adjustment:
        rows.append(row("其他", "應收調整", f"{'-' if adjustment < 0 else ''}{money(abs(adjustment))}"))
    return rows


def payment_fields(order):
    """舊版「收款資料」：由左到右讀成一條算式，尾款最後並加底色（使用者 2026-10-20）。"""
    from sales.services.order_contract_pdf import contract_payment_amounts

    amounts = contract_payment_amounts(order)
    plate_note = "（牌險另計）" if amounts["hidden_plate"] else ""
    deposit_date = (order.deposit_date.strftime("%Y-%m-%d")
                    if order.deposit_date and order.deposit_amount else BLANK)
    fields = [InfoField("總價", [f"${money(amounts['total'])}{plate_note}"])]
    if order.payment_type == order.PaymentType.INSTALLMENT:
        fields += [
            InfoField("車價分期金額", [f"${money(amounts['financed'])}"]),
            InfoField("分期外應收", [f"${money(amounts['receivable'])}{plate_note}"]),
        ]
    fields += [
        InfoField("已收訂金", [f"${money(amounts['deposit'])}"]),
        InfoField("訂金收款日", [deposit_date]),
        # 尾款為負＝分期訂金多收、應退（T-509）：負號放在 $ 前，同價款明細 ledger_amount。
        InfoField("尾款", [f"{'−' if amounts['balance'] < 0 else ''}${money(abs(amounts['balance']))}"
                          f"{'（應退）' if amounts['balance'] < 0 else ''}{plate_note}"], "wide", key="balance"),
    ]
    return fields


def ledger_amount(row):
    """新版價款明細的金額：「另計」「贈送」照印；負號用「−」放在 $ 前（同簽署頁 signed_money）。"""
    if row.text:
        return row.text
    return ("−" if row.amount < 0 else "") + f"${money(abs(row.amount))}"


def signature_context(signature):
    if not signature:
        return None
    return {
        "image": "data:image/png;base64," + base64.b64encode(signature.image).decode("ascii"),
        "staff_name": signature.staff_name,
        "note": f"電子簽署 {signature.signed_at:%Y-%m-%d %H:%M}・簽署人 {signature.signer_name}"
                f"・內容指紋 {signature.fingerprint[:12].upper()}",
    }


def css_string(text):
    """放進 CSS content 的字串：跳脫反斜線、引號與 <（避免提早結束 <style>），去掉換行。"""
    text = " ".join(str(text).split())
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("<", "\\3C ")


def contract_context(order, version=None, signature=None, printed_at=None):
    from sales.services.contract_ledger import TITLE, contract_ledger
    from sales.services.order_contract_pdf import VERSION_LEDGER, contract_version

    version = contract_version(version)
    copy_source = _copy_source()
    printed_at = printed_at or (timezone.localtime(signature.signed_at) if signature else timezone.localtime())
    context = {
        "order": order,
        "company": validate_header(order.print_company_snapshot),
        "version": version,
        "is_ledger": version == VERSION_LEDGER,
        "printed_at": printed_at,
        "info_fields": info_fields(order),
        "subsidy_fields": subsidy_fields(order),
        "terms": [print_copy(copy_source, key, default) for key, default in TERM_KEYS],
        "note": CONTRACT_NOTE,
        "signature": signature_context(signature),
    }
    # 列印與存檔每頁左下角印公司、文件與訂單編號：配件多、一聯跨頁時，續頁也認得出是哪一張單（取代 reportlab 版的續頁頁首）。
    context["page_footer"] = css_string(f"{context['company']['legal_name']}・車輛訂購單・訂單編號：{order.number}")
    if context["is_ledger"]:
        rows = [SimpleNamespace(row=row, amount_text=ledger_amount(row)) for row in contract_ledger(order)]
        split = next(index for index, item in enumerate(rows) if item.row.kind == "total")
        # 「總價」到「尾款」一定和確認事項、簽名同一頁（同 reportlab 版）；前段配件多時可以跨頁。
        context.update(ledger_title=TITLE, ledger_head=rows[:split], ledger_tail=rows[split:])
    else:
        context.update(detail_rows=contract_detail_rows(order), payment_fields=payment_fields(order))
    return context


def roc_date(value):
    return f"中華民國 {value.year - 1911} 年 {value.month:02d} 月 {value.day:02d} 日"


def privacy_context(order, signature=None):
    copy_source = _copy_source()
    return {
        "order": order,
        "company": validate_header(order.print_company_snapshot),
        "plate_number": order.final_plate_number,
        "clauses": [print_copy(copy_source, f"privacy.clause{index}", clause)
                    for index, clause in enumerate(PRIVACY_CLAUSES, 1)],
        "date": roc_date(order.order_date),
        "signature": signature_context(signature),
    }


@dataclass
class DocumentPart:
    """一份要排的文件：訂購單的一聯或個資同意書。"""
    document: str
    context: dict
    copy_key: str = ""
    copy_label: str = ""
    template: str = field(init=False)

    def __post_init__(self):
        self.template = f"sales/documents/_{self.document}.html"


def document_parts(order, parts, version=None, signature=None):
    """依列印聯別（document_signing.PRINT_PARTS 的鍵）或文件名（contract、privacy）組出要排的文件，順序照傳入的順序。"""
    from sales.services.document_signing import PRINT_PARTS

    contexts = {}
    result = []
    for part in parts:
        # 列印聯別（contract_store…）帶聯別；直接給文件名（簽署頁）不分聯。
        document = PRINT_PARTS[part][0] if part in PRINT_PARTS else part
        if document not in contexts:
            contexts[document] = (contract_context(order, version, signature) if document == "contract"
                                  else privacy_context(order, signature))
        if part in PRINT_PARTS and document == "contract":
            key, label = COPIES[PRINT_PARTS[part][1]]
            result.append(DocumentPart(document, contexts[document], key, label))
        else:
            result.append(DocumentPart(document, contexts[document]))
    return result


def _digest_payload(document, context):
    """確認畫面上看得到的資料（不含列印時間、簽名）：欄位、價款列或明細表與收款資料、條文、公司、單號。"""
    company = {key: context["company"].get(key, "") for key in ("legal_name", "address", "phone", "tax_id")}
    order = context["order"]
    if document == "privacy":
        return {"document": document, "number": order.number, "owner_name": order.owner_name,
                "plate_number": context["plate_number"] or "", "clauses": context["clauses"],
                "date": context["date"], "company": company}

    def fields(items):
        return [[item.label, list(item.lines)] for item in items]

    payload = {"document": document, "number": order.number, "order_date": f"{order.order_date:%Y-%m-%d}",
               "version": context["version"], "company": company, "info": fields(context["info_fields"]),
               "subsidy": fields(context["subsidy_fields"]), "terms": context["terms"], "note": context["note"]}
    if context["is_ledger"]:
        payload["ledger"] = [[item.row.kind, item.row.label, item.row.hint or "", item.amount_text]
                             for item in context["ledger_head"] + context["ledger_tail"]]
    else:
        payload["detail"] = [[row.category, row.item, row.quantity, row.unit, row.subtotal]
                             for row in context["detail_rows"]]
        payload["payment"] = fields(context["payment_fields"])
    return payload


def context_digest(document, context):
    payload = json.dumps(_digest_payload(document, context), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def display_digest(order, document, version=None):
    """確認畫面資料摘要（T-514）：簽署頁顯示的資料的 SHA-256。內容指紋（document_signing.current_fingerprint）
    沒涵蓋中古車號碼、車牌、訂金日、補助項目、分期拆帳等印出來的欄位，用這個補；不改指紋、不動 schema。"""
    context = contract_context(order, version) if document == "contract" else privacy_context(order)
    return context_digest(document, context)


def inline_stylesheet():
    path = finders.find(STYLESHEET)
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def render_archive_html(order, document, signature=None, version=None):
    """存檔用的完整 HTML：樣式內嵌、簽名用 data URL，不引用任何外部資源（轉檔時不連網）。"""
    from sales.services.document_signing import DOCUMENTS

    parts = ["contract_store", "contract_customer"] if document == "contract" else [document]
    return render_to_string("sales/documents/archive.html", {
        "order": order,
        "title": f"{order.number} {DOCUMENTS[document]['label']}",
        "parts": document_parts(order, parts, version, signature),
        "stylesheet": inline_stylesheet(),
    })


def build_web_pdf(order, document, signature=None, version=None):
    """網頁版轉成 PDF（headless Chromium）；訂購單兩聯各自分頁，依頁數切聯的 build_selected_pdf 不用改。"""
    from sales.services.html_pdf import html_to_pdf

    company = validate_header(order.print_company_snapshot)
    from sales.services.document_signing import DOCUMENTS

    return html_to_pdf(
        render_archive_html(order, document, signature, version),
        title=f"{order.number} {DOCUMENTS[document]['label']}",
        author=company["legal_name"],
    )

