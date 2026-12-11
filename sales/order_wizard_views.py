"""建立訂單精靈的頁面流程：每一步存進草稿、由伺服器檢查並決定能否前往下一步。"""
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import models
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.datastructures import MultiValueDict

from sales.models import OrderEvent, SalesOrder
from sales.services import order_wizard as wizard


def _step_url(reception, draft, step):
    base = reverse("order_start" if reception else "order_create")
    return f"{base}?draft={draft.pk}&step={step}" if draft else base


def _validate_draft(request, draft, reception):
    from sales.views import _bound_intake_forms
    data = wizard.draft_query_dict(draft.data)
    form, formset, fee_formset = _bound_intake_forms(request, data, MultiValueDict(), draft, reception)
    form.is_valid()
    formset.is_valid()
    fee_formset.is_valid()
    from sales.services.order_discount import (
        validate_intake_deposit, validate_intake_discount, validate_intake_installment_cap,
    )
    validate_intake_discount(form, formset, fee_formset)
    validate_intake_deposit(form, formset, fee_formset)
    validate_intake_installment_cap(form, formset, fee_formset)
    grouped = wizard.collect_step_errors(form, {"accessories": formset, "other_fees": fee_formset})
    return form, formset, fee_formset, grouped


def _render_step(request, draft, reception, step, forms, *, errors=(), submission_key=None, summary=None):
    from sales.views import _intake_form_context
    form, formset, fee_formset = forms
    previous, following = wizard.step_neighbors(step, draft)
    context = _intake_form_context(request, form, formset, fee_formset, draft, reception, submission_key)
    data = draft.data if draft else {}
    visible = wizard.visible_step_keys(draft)
    context["wizard"] = {
        "current": step,
        "label": wizard.STEP_LABELS[step],
        # 中古車跳過「汰舊與補助」（T-443）：步驟編號與總數只算這張單會走的步驟。
        "number": (visible.index(step) if step in visible else wizard.step_index(step)) + 1,
        "total": len(visible),
        "steps": wizard.step_list(draft, step),
        "previous": previous,
        "next": following,
        "errors": [f"{label}：{message}" if label else message for label, message in errors],
        "summary": summary,
        "id_check": data.get(wizard.ID_CHECK_KEY, ""),
        "id_check_error": data.get(wizard.ID_CHECK_ERROR_KEY, ""),
    }
    return render(request, "sales/order_form.html", context)


def wizard_get(request, draft, reception):
    from sales.views import _initial_intake_forms
    requested = request.GET.get("step")
    step = wizard.allowed_step(draft, requested)
    if draft and requested and requested != step:
        messages.info(request, f"請先完成「{wizard.STEP_LABELS[wizard.first_open_step(draft)]}」再往下。")
        return redirect(_step_url(reception, draft, step))
    summary = None
    if step == "confirm":
        form, formset, fee_formset, grouped = _validate_draft(request, draft, reception)
        bad = wizard.first_error_step(grouped)
        if bad:
            messages.error(request, f"「{wizard.STEP_LABELS[bad]}」有資料需要修正，請修正後再送出。")
            wizard.prune_later_errors(form, {"accessories": formset, "other_fees": fee_formset}, bad)
            return _render_step(request, draft, reception, bad, (form, formset, fee_formset), errors=grouped[bad])
        summary = build_summary(form, formset, fee_formset, draft)
    forms = _initial_intake_forms(request, draft, reception)
    if forms is None:
        return redirect("catalog")
    return _render_step(request, draft, reception, step, forms, summary=summary)


def wizard_post(request, draft, reception, action, submission_key):
    from sales.intake_forms import validated_intake_uploads
    from sales.views import _bound_intake_forms, _create_intake_order, _new_order_draft, _store_order_draft
    step = request.POST.get("_wizard_step")
    if step not in wizard.STEP_KEYS:
        step = "vehicle"
    is_new = draft is None
    target = draft or _new_order_draft(request)
    try:
        uploads = validated_intake_uploads(request.FILES)
        reception = _store_order_draft(request, target, reception, uploads, is_new=is_new)
    except ValidationError as exc:
        forms = _bound_intake_forms(request, request.POST, request.FILES, None if is_new else draft, reception)
        forms[0].is_valid()
        wizard.prune_later_errors(forms[0], {"accessories": forms[1], "other_fees": forms[2]}, step)
        return _render_step(request, None if is_new else draft, reception, step, forms,
                            errors=[("", message) for message in exc.messages], submission_key=submission_key)
    draft = target
    previous, following = wizard.step_neighbors(step, draft)
    if action == "back":
        return redirect(_step_url(reception, draft, previous or step))
    if action == "goto":
        return redirect(_step_url(reception, draft, wizard.allowed_step(draft, request.POST.get("_wizard_goto"))))

    form, formset, fee_formset, grouped = _validate_draft(request, draft, reception)
    formsets = {"accessories": formset, "other_fees": fee_formset}
    if action == "next":
        bad = wizard.first_error_step(grouped, upto=step)
        if bad:
            wizard.prune_later_errors(form, formsets, bad)
            return _render_step(request, draft, reception, bad, (form, formset, fee_formset),
                                errors=grouped[bad], submission_key=submission_key)
        wizard.mark_done(draft, step)
        draft.save(update_fields=["data", "updated_at"])
        return redirect(_step_url(reception, draft, following or step))

    # 送出：前面每一步都要完成，且整張再驗證一次。
    first_open = wizard.first_open_step(draft)
    if first_open != "confirm":
        messages.error(request, f"請先完成「{wizard.STEP_LABELS[first_open]}」。")
        return redirect(_step_url(reception, draft, first_open))
    bad = wizard.first_error_step(grouped)
    if bad:
        wizard.prune_later_errors(form, formsets, bad)
        return _render_step(request, draft, reception, bad, (form, formset, fee_formset),
                            errors=grouped[bad], submission_key=submission_key)
    snapshot = dict(draft.data)
    response, form, formset, fee_formset = _create_intake_order(
        request, wizard.draft_query_dict(draft.data), MultiValueDict(), draft, reception, submission_key
    )
    if response is None:
        grouped = wizard.collect_step_errors(form, formsets)
        bad = wizard.first_error_step(grouped) or "confirm"
        wizard.prune_later_errors(form, formsets, bad)
        return _render_step(request, draft, reception, bad, (form, formset, fee_formset),
                            errors=grouped[bad], submission_key=submission_key)
    _record_identity_override(request, submission_key, snapshot)
    return response


def identity_status(data, has_photos, verified):
    """自然人證件的實際狀態（證件為選填）；全部完成或法人回傳空字串。"""
    if data.get("owner_type") not in {"local", "foreign"}:
        return ""
    if not has_photos:
        return "尚未上傳證件正反面"
    if data.get(wizard.ID_CHECK_KEY) == "passed":
        ocr = "自動辨識通過"
    elif data.get(wizard.ID_CHECK_KEY) == "failed":
        reason = (data.get(wizard.ID_CHECK_ERROR_KEY) or "").strip()
        ocr = f"自動辨識未通過（{reason}）" if reason else "自動辨識未通過"
    else:
        ocr = "未完成自動辨識"
    return f"{ocr}，{'已人工核對' if verified else '未人工核對'}"


def _record_identity_override(request, submission_key, data):
    from sales.models import SalesOrder
    order = SalesOrder.objects.filter(submission_key=submission_key).first()
    if not order:
        return
    status = identity_status(data, bool(order.id_front and order.id_back), order.id_verified)
    if not status or status == "自動辨識通過，已人工核對":
        return
    OrderEvent.objects.create(
        order=order,
        event_type="identity_manual_check",
        description=f"建立訂單時證件狀態：{status}。",
        actor_name=request.user.get_username(),
    )


def _display(form, name):
    if name not in form.fields:
        return ""
    value = form.cleaned_data.get(name)
    if value in (None, "", [], False):
        return ""
    field = form.fields[name]
    choices = getattr(field, "choices", None)
    if choices and not isinstance(value, models.Model):
        labels = {str(key): label for key, label in choices}
        if str(value) in labels:
            return str(labels[str(value)])
    if value is True:
        return "是"
    if isinstance(value, Decimal):
        return f"{value:,.0f} 元"
    if isinstance(value, date):
        return value.strftime("%Y/%m/%d")
    return str(value)


def _rows(form, names):
    rows = []
    for name in names:
        text = _display(form, name)
        if text:
            rows.append((form.fields[name].label, text))
    return rows


def _payment_split_rows(form):
    """確認頁的付款方式：單筆只列方式，多筆每筆一行並列出金額。"""
    splits = form.cleaned_data.get("payment_splits") or []
    if not splits:
        return _rows(form, ("payment_type",))
    # 與訂購單 PDF 一致：多筆時每筆各占一行（範本以 linebreaksbr 顯示）。
    return [("付款方式", "\n".join(SalesOrder(payment_splits=splits).payment_split_lines))]


def _hidden_plate(form, formset):
    """牌險費留空、由系統試算時，確認頁不顯示的試算牌險；使用者手填時回傳 0（總價照舊含牌險）。"""
    from sales.services.compulsory_gift import intake_plate_fee
    return intake_plate_fee(form, formset) if form.instance.plate_insurance_auto else Decimal("0")


def _discount_rows(form, formset, fee_formset):
    from sales.services.order_discount import intake_discount_preview
    preview = intake_discount_preview(form, formset, fee_formset)
    if not preview:
        return []  # 沒有優惠就不列，確認頁會給客人看
    rate = f"（{preview['rate'].normalize():f} 折）" if preview["mode"] == "rate" else ""
    # T-399 收尾（使用者 2026-12-03）：確認頁所有金額同一口徑。牌險由系統試算時，優惠前／後總價都扣掉試算牌險並註明
    # 「（牌險另計）」，與最上面的「金額」一致，任兩個數字相減都推不出試算牌險；只改顯示，優惠金額與存檔的值不變。
    from django.utils.html import format_html

    hidden_plate = _hidden_plate(form, formset)
    # 標籤欄 9em 放不下，「（牌險另計）」整段不拆，換行時落在括號前。
    label = (lambda text: format_html('{}<span class="wizard-summary__note">（牌險另計）</span>', text)) if hidden_plate         else (lambda text: text)
    return [
        (label("優惠前總價"), f"{preview['before'] - hidden_plate:,.0f} 元"),
        ("總價優惠", f"−{preview['amount']:,.0f} 元{rate}，送出即生效"),
        (label("優惠後總價"), f"{preview['after'] - hidden_plate:,.0f} 元"),
    ]


def confirm_amount_values(form, formset, fee_formset):
    """T-399 A-06（使用者 2026-12-03 選 A）：確認頁的總價、分期、訂金與尾款，與訂購單「收款資料」同一口徑。

    總價＝折扣前總價（intake_pre_discount_total）扣下單優惠；牌險照系統算時不顯示試算金額，總價與尾款都扣掉它並註明
    「（牌險另計）」（10-20 決定，同 contract_payment_amounts）。分期單再列車價分期金額與分期外應收。
    車行單的應收要扣傭金、建單前還算不出來（B-11 決定建單畫面不顯示傭金），先不列，待使用者決定。算不出來時回傳 None。
    """
    from sales.services.order_discount import discount_error, intake_discount_preview, intake_pre_discount_total

    instance = form.instance
    if instance.source_type == SalesOrder.SourceType.DEALER:
        return None
    before = intake_pre_discount_total(form, formset, fee_formset)
    if before is None:
        return None
    total = before
    zero = Decimal("0")
    discount = zero
    preview = intake_discount_preview(form, formset, fee_formset)
    if preview is not None and not discount_error(preview["amount"], preview["before"]):
        total = preview["after"]
        discount = preview["amount"]
    hidden_plate = _hidden_plate(form, formset)
    total -= hidden_plate
    deposit = form.cleaned_data.get("deposit_amount") or zero
    financed = instance.installment_split_amount if instance.payment_type == SalesOrder.PaymentType.INSTALLMENT else zero
    receivable = total - financed
    # 尾款與訂購單同一口徑：含牌險的應收扣訂金，再扣掉不顯示的牌險。分期單訂金超過客人應付（不小於 0）時
    # 印負數＝應退（T-509，使用者 2026-12-09）；現金單訂金不能超過總價，不會是負數。
    balance = max(receivable + hidden_plate, zero) - deposit - hidden_plate
    return {"discount": discount, "total": total, "financed": financed, "receivable": receivable,
            "deposit": deposit, "balance": balance, "hidden_plate": hidden_plate}


def confirm_amounts(form, formset, fee_formset):
    """確認頁最上面的金額。T-467（使用者 2026-12-08）起改成「價款明細」（contract_ledger.intake_ledger，與訂購單同一份列）；
    逐項加總對不上時（理論上不會發生）退回 T-399 的總價、已收訂金、尾款三列，確認頁不會因此少了金額。
    回傳 ("ledger", 列) 或 ("rows", [(標籤, 金額文字, 是否結果)])；車行單或算不出來時回傳 None。"""
    from sales.services.contract_ledger import intake_ledger

    values = confirm_amount_values(form, formset, fee_formset)
    if values is None:
        return None
    ledger = intake_ledger(form, formset, fee_formset, values)
    if ledger is not None:
        return "ledger", ledger
    total, financed, receivable = values["total"], values["financed"], values["receivable"]
    deposit, balance = values["deposit"], values["balance"]
    note = "（牌險另計）" if values["hidden_plate"] else ""
    yuan = lambda value: f"{value:,.0f} 元"
    rows = [(f"總價{note}", yuan(total), False)]
    if financed:
        model = form.cleaned_data.get("vehicle_model")
        label = "分期金額" if model and model.energy_type == "micro_electric" else "車價分期金額"  # T-521
        rows += [(label, yuan(financed), False), (f"分期外應收{note}", yuan(receivable), False)]
    rows += [("已收訂金", yuan(deposit), False), (f"尾款{note}", yuan(balance), True)]
    return "rows", rows


def build_summary(form, formset, fee_formset, draft):
    accessories = []
    accessory_total = Decimal("0")
    for row in formset.forms:
        data = getattr(row, "cleaned_data", None) or {}
        if data.get("DELETE") or not (data.get("accessory_product") or data.get("custom_name")):
            continue
        name = data.get("custom_name") or str(data.get("accessory_product"))
        if getattr(data.get("accessory_product"), "is_credit", False):
            # 配件金（T-305）：列面額，實際折抵由下方合計套用「最多折到配件小計 0 元」。
            accessories.append(f"{name}（配件金）面額 {-(data.get('amount') or Decimal('0')):,.0f} 元")
            continue
        quantity = data.get("quantity") or 1
        amount = (data.get("amount") or Decimal("0")) + (data.get("labor_fee") or Decimal("0"))
        line_type = dict(row.fields["line_type"].choices).get(data.get("line_type"), "") if "line_type" in row.fields else ""
        accessories.append(f"{name} × {quantity}（{line_type}）{amount * quantity:,.0f} 元" if line_type else f"{name} × {quantity}　{amount * quantity:,.0f} 元")
        accessory_total += amount * quantity
    from sales.services.accessory_credit import breakdown, form_lines

    credit = breakdown(form_lines(formset))
    if credit.credit_face:
        accessory_total = credit.total
        accessories.append(f"配件金實際折抵 {credit.credit_applied:,.0f} 元" + (f"，{credit.credit_void:,.0f} 元作廢" if credit.credit_void else ""))
    fees = []
    for row in fee_formset.forms:
        data = getattr(row, "cleaned_data", None) or {}
        if data.get("DELETE") or not data.get("name"):
            continue
        fees.append(f"{data['name']}　{(data.get('amount') or Decimal('0')):,.0f} 元")
    owner_rows = _rows(form, ("owner_type", "owner_name", "owner_name_en", "owner_id_number", "owner_birth_date",
                              "owner_phone", "owner_email", "owner_address", "owner_nationality", "residence_expiry"))
    status = identity_status(draft.data or {}, bool(draft.id_front and draft.id_back),
                             bool(getattr(form, "cleaned_data", {}).get("id_verified")))
    if status:
        owner_rows.append(("證件檢查", status))
    payment_rows = _payment_split_rows(form) + _rows(form, ("vehicle_price", "installment_company",
                                "installment_periods", "installment_monthly", "installment_opening_fee"))
    if form.finance_editable:
        # 牌險費留空＝照系統試算（使用者 2026-10-19）；確認頁客人看得到，不列試算金額（使用者 2026-10-20）。
        payment_rows += [(label, "留空，依系統計算" if form.instance.plate_insurance_auto else text)
                         for label, text in _rows(form, ("plate_insurance_fee",))]
    deposit = form.cleaned_data.get("deposit_amount") or Decimal("0")
    deposit_rows = [(form.fields["deposit_amount"].label, f"{deposit:,.0f} 元" if deposit else "無")]
    deposit_rows += _rows(form, ("deposit_date", "deposit_method") if deposit else ())
    if deposit:
        deposit_rows.append(("收款確認", "已收到，建立時直接入帳"))
    deposit_rows += _discount_rows(form, formset, fee_formset)
    # 「是否有汰舊」由補助方案推導（使用者 2026-10-22 T-80），確認頁只列申請的補助。
    tradein_rows = []
    if "subsidy_programs" in form.fields:
        programs = form.cleaned_data.get("subsidy_programs") or []
        from sales.services.subsidy_programs import other_subsidy_names
        names = [str(item) for item in programs] + other_subsidy_names(form.cleaned_data.get("subsidy_other"))
        tradein_rows.append((form.fields["subsidy_programs"].label, "、".join(names) or "無"))
    vehicle_rows = []
    model = form.cleaned_data.get("vehicle_model")
    if model:
        # 摘要只列品牌、車種名稱、型號、年份；車色只列顏色名稱。
        parts = (model.brand, model.name, model.model_number, str(model.model_year) if model.model_year else "")
        vehicle_rows.append((form.fields["vehicle_model"].label, "／".join(part for part in parts if part)))
    color = form.cleaned_data.get("color")
    if color:
        vehicle_rows.append((form.fields["color"].label, color.label))
    # 中古車（T-443）：引擎／車身號碼與原車牌（選填）。
    used_rows = (_rows(form, ("used_vehicle_identifier", "used_plate_number"))
                 if form.cleaned_data.get("transaction_type") == SalesOrder.TransactionType.USED else [])
    amounts = confirm_amounts(form, formset, fee_formset)
    return [
        *([{"step": "", "label": "價款明細" if amounts[0] == "ledger" else "金額",
            "ledger": amounts[1] if amounts[0] == "ledger" else None,
            "amounts": amounts[1] if amounts[0] == "rows" else None}] if amounts else []),
        {"step": "vehicle", "label": wizard.STEP_LABELS["vehicle"],
         "rows": vehicle_rows + _rows(form, ("transaction_type", "source_type", "source")) + used_rows + payment_rows},
        {"step": "owner", "label": wizard.STEP_LABELS["owner"], "rows": owner_rows},
        {"step": "tradein", "label": wizard.STEP_LABELS["tradein"], "rows": tradein_rows},
        {"step": "delivery", "label": wizard.STEP_LABELS["delivery"], "rows": _rows(form, (
            "plate_choice", "plate_selection_fee", "watched_numbers", "plate_preference_note", "delivery_method",
            "delivery_destination"))},
        # 配件可略過：沒選也列出這一段，讓人員確認是真的沒有加購。
        {"step": "accessories", "label": "加購項目與贈品",
         "rows": [("配件", "\n".join(accessories) or "未選配件")]
         + ([("配件合計", f"{accessory_total:,.0f} 元")] if accessories else [])},
        {"step": "deposit", "label": wizard.STEP_LABELS["deposit"],
         "rows": deposit_rows + ([("其他費用", "、".join(fees))] if fees else []) + _rows(form, ("note",))},
    ]
