"""套表列印：一次勾選多張訂單、每張各自要印的套表；信封出 Word 檔，聲明書與簽收單出 A4 PDF。"""
import json
from io import BytesIO
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from sales.models import OrderEvent, SalesOrder
from sales.services import form_print, id_copy_note, order_tabs
from sales.services import form_print_preview as preview_service
from sales.services.order_intake import scoped_orders
from sales.services.order_search import build_order_search_query
from sales.services.tax_consent_pdf import needs_tax_consent, payout_account_text

PAGE_SIZE = 30
MAX_JOBS = 300
TAB_CHOICES = (("open", "進行中"), ("delivered", "已交車"), ("all", "全部"))


def _orders(user):
    return scoped_orders(user).exclude(status=SalesOrder.Status.DRAFT).select_related(
        "source", "vehicle_model__family", "color", "allocated_vehicle", "operations",
        "installment_company_master", "legacy_snapshot",
    )


UNAVAILABLE = {"ev_delivery": "限 eReady、eMOVING", "tax_consent": "限 SUZUKI 油車有汰舊",
               "id_copy": "限自然人、需有證件照片"}


def _applies(order, form):
    if form == "ev_delivery":
        return form_print.ev_delivery_applies(order)
    if form == "tax_consent":
        return needs_tax_consent(order)
    if form == "id_copy":
        return form_print.id_copy_applies(order)
    return True


def log_payout_account_views(request, jobs, action):
    """退稅同意書顯示完整補助撥款帳戶：每張有帳戶的訂單記一筆查看紀錄（比照「查看完整帳號」）。只在 POST 呼叫。"""
    actor = request.user.get_full_name() or request.user.get_username()
    logged = set()
    for job in jobs:
        if job.form != "tax_consent" or job.order.pk in logged or not payout_account_text(job.order):
            continue
        logged.add(job.order.pk)
        OrderEvent.objects.create(order=job.order, event_type="payout_account_viewed",
                                  description=f"套表列印{action}退稅同意書（含補助撥款帳戶）", actor_name=actor)


def log_id_copy_prints(request, jobs):
    """列印身分證影本（T-190）：每張訂單記一筆處理紀錄，比照證件浮水印文件。預覽不記。"""
    actor = request.user.get_full_name() or request.user.get_username()
    for order in {job.order.pk: job.order for job in jobs if job.form == "id_copy"}.values():
        label = form_print.id_copy_document_label(order)
        OrderEvent.objects.create(order=order, event_type="identity_copy_printed",
                                  description=f"套表列印{label}影本（每頁 5 組）", actor_name=actor)


@login_required
@require_POST
def form_print_id_crop(request, pk):
    """套表預覽點證件調整裁切（T-190 2.13.0）：存回訂單的裁切參數，訂單頁與之後列印都用這份。"""
    from sales.services import id_card_crop

    side = request.POST.get("side", "")
    field = {"front": "id_front", "back": "id_back"}.get(side)
    if not field:
        return JsonResponse({"ok": False, "error": "請指定正面或反面。"}, status=400)
    with transaction.atomic():
        order = get_object_or_404(_orders(request.user).select_for_update(of=("self",)), pk=pk)
        file_field = getattr(order, field)
        size = id_card_crop.oriented_size(file_field) if file_field else None
        params = id_card_crop.clean_params(request.POST.get("crop", ""), size) if size else None
        if params is None:
            return JsonResponse({"ok": False, "error": "裁切範圍無效或照片已更換，請重新整理後再調整。"}, status=400)
        crop_field = id_card_crop.CROP_FIELDS[field]
        if getattr(order, crop_field) != params:
            setattr(order, crop_field, params)
            # 訂單頁若還開著，下一次自動儲存會因版本不同停下，不會用舊參數蓋回去。
            order.revision += 1
            order.save(update_fields=[crop_field, "revision", "updated_at"])
            OrderEvent.objects.create(
                order=order, event_type="id_crop_adjusted",
                description=f"套表列印預覽調整車主證件{'正面' if side == 'front' else '反面'}的裁切／旋轉（原始照片保留）。",
                actor_name=request.user.get_full_name() or request.user.get_username(),
            )
    return JsonResponse({"ok": True, "crop": params})


def _row(order):
    values = form_print.form_values(order)
    warnings = form_print.form_warnings(order, values)
    suggested = form_print.suggested_forms(order, values)
    return {
        "order": order,
        "values": values,
        "electric": order.is_electric_vehicle,
        "forms": [
            {
                "spec": spec,
                "label": f"{spec.label}・{'電車' if order.is_electric_vehicle else '油車'}" if spec.key == "envelope" else spec.label,
                "warnings": warnings[spec.key],
                "suggested": spec.key in suggested,
                # 電車交車確認表只給 eReady、eMOVING，退稅同意書只給 SUZUKI 油車有汰舊；其他訂單這一格不給勾。
                "available": _applies(order, spec.key),
                "unavailable": UNAVAILABLE.get(spec.key, ""),
            }
            for spec in form_print.FORMS
        ],
        "receipt_note": form_print.default_receipt_note(values),
        "id_copy_note": form_print.default_id_copy_note(order),
    }


@login_required
def form_print_page(request):
    orders = _orders(request.user)
    query = request.GET.get("q", "").strip()
    tab = request.GET.get("tab", "")
    if query:
        orders = orders.filter(build_order_search_query(query, profit_unlocked=False)).distinct()
        tab = tab if tab in dict(TAB_CHOICES) else "all"
    elif tab not in dict(TAB_CHOICES):
        tab = "open"
    if tab != "all":
        orders = order_tabs.with_subsidy_progress(orders).filter(order_tabs.tab_filter(tab))
    orders = orders.order_by("-order_date", "-pk")
    page = Paginator(orders, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "sales/form_print.html", {
        "page_obj": page,
        "rows": [_row(order) for order in page.object_list],
        "forms": form_print.FORMS,
        "query": query,
        "tab": tab,
        "tab_choices": TAB_CHOICES,
        "field_sources": form_print.FORM_FIELD_SOURCES,
    })


def _parse_jobs(request):
    picked = []
    seen = set()
    for raw in request.POST.getlist("job")[: MAX_JOBS + 1]:
        pk, _, form = raw.partition(":")
        if not pk.isdigit() or form not in form_print.FORM_KEYS or (pk, form) in seen:
            continue
        seen.add((pk, form))
        picked.append((int(pk), form))
    return picked


def _collect(request, forms):
    """勾選且仍在權限範圍內的 (訂單, 套表)，依勾選順序；有問題時回傳 (None, 錯誤訊息)。"""
    picked = _parse_jobs(request)
    if not picked:
        return None, "請至少勾選一張訂單的一份套表。"
    if len(picked) > MAX_JOBS:
        return None, f"一次最多列印 {MAX_JOBS} 份，請分批列印。"
    picked = [(pk, form) for pk, form in picked if form in forms]
    if not picked:
        kind = "信封" if forms == ("envelope",) else "聲明書或簽收單"
        return None, f"勾選的項目裡沒有{kind}。"
    orders = _orders(request.user).in_bulk({pk for pk, _form in picked})
    # 不在權限範圍或已刪除：略過，不透露是否存在。
    found = [
        (orders[pk], form) for pk, form in picked
        if pk in orders and _applies(orders[pk], form)
    ]
    if not found:
        return None, "勾選的訂單已不存在或沒有權限列印。"
    return found, None


def _picked_orders(request, forms):
    found, error = _collect(request, forms)
    if error:
        messages.error(request, error)
        return None, redirect("form_print")
    return found, None


def _print_jobs(request, found):
    """勾選項目轉成 PrintJob；簽收單帶入列印清單裡逐張改過的備註與交車住址。預覽與列印共用。

    身分證影本的備註（T-208 方案 A）只跟著這次預覽／列印送出，不保存；沒送這個欄位時用預設備註。
    """
    jobs = []
    for order, form in found:
        note = address = id_note = ""
        if form == "receipt":
            note = request.POST.get(f"note_{order.pk}", "").strip()[: form_print.NOTE_MAX_CHARS]
            address = request.POST.get(f"address_{order.pk}", "").strip()[: form_print.ADDRESS_MAX_CHARS]
        if form == "id_copy":
            raw = request.POST.get(f"idnote_{order.pk}")
            id_note = (form_print.default_id_copy_note(order) if raw is None else raw.strip())[:id_copy_note.NOTE_MAX_CHARS]
        jobs.append(form_print.PrintJob(order, form, note=note, address=address, id_note=id_note))
    return jobs


def _file_response(content, *, content_type, ascii_name, quoted_name, inline):
    response = FileResponse(BytesIO(content), content_type=content_type)
    disposition = "inline" if inline else "attachment"
    response["Content-Disposition"] = f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted_name}"
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["Pragma"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_POST
def form_print_pdf(request):
    found, error = _picked_orders(request, ("tax_declaration", "receipt", "ev_delivery", "tax_consent", "id_copy"))
    if error:
        return error
    jobs = _print_jobs(request, found)
    pdf = form_print.build_forms_pdf(jobs, group_by_form=request.POST.get("group") != "order")
    log_payout_account_views(request, jobs, "列印")
    log_id_copy_prints(request, jobs)
    return _file_response(
        pdf, content_type="application/pdf", ascii_name="forms.pdf",
        quoted_name=quote("套表列印.pdf"), inline=True,
    )


@login_required
@require_POST
def form_print_preview(request):
    """列印預覽（使用者 2026-11-06 T-118）：用列印清單同一份表單內容產生和實際輸出相同的頁面。

    只讀不寫：信封的車控密碼不解密、不留處理紀錄。用 POST 是因為簽收單備註與交車住址要跟著送出，
    放在網址會進入瀏覽紀錄與存取紀錄。
    唯一例外是退稅同意書（T-158，使用者 2026-11-13 要預覽就能核對帳號）：預覽即顯示補助撥款帳戶，記一筆查看紀錄。
    """
    found, error = _collect(request, form_print.FORM_KEYS)
    if error:
        return render(request, "sales/_form_print_preview.html", {"error": error}, status=400)
    jobs = _print_jobs(request, found)
    sections = preview_service.build_preview(jobs, group_by_form=request.POST.get("group") != "order")
    log_payout_account_views(request, jobs, "預覽")
    response = render(request, "sales/_form_print_preview.html", {"sections": sections})
    response["Cache-Control"] = "private, no-store, max-age=0"
    return response


@login_required
def order_id_copy(request, pk):
    """單張訂單的身分證影本（T-208）：訂單頁「列印與簽署文件」進來。

    預覽與列印走套表列印同一份 PDF（form_print_preview／form_print_pdf，權限相同）；
    點卡片調整裁切存回訂單（form_print_id_crop）；備註預設車行／平台名稱與車主電話，當場改、不保存。
    """
    order = get_object_or_404(_orders(request.user), pk=pk)
    if not form_print.id_copy_applies(order):
        raise Http404("這張訂單不適用身分證影本")
    values = form_print.form_values(order)
    return render(request, "sales/order_id_copy.html", {
        "order": order,
        "values": values,
        "label": form_print.id_copy_document_label(order),
        "note": form_print.default_id_copy_note(order),
        "note_max": id_copy_note.NOTE_MAX_CHARS,
        "warnings": form_print.form_warnings(order, values)["id_copy"],
        "print_size": f"{form_print.ID_CARD_W:.1f} × {form_print.ID_CARD_H:.1f} mm",
    })


@login_required
def order_owner_declaration_pdf(request, pk):
    """單張訂單的新舊車主不同人聲明書（使用者 2026-11-03）：補助頁勾「新舊車主不同人」旁直接列印，
    不必到「套表列印」找訂單；帶入已儲存的新舊車主、車牌與引擎號碼，空白處可手寫。只讀不寫。"""
    order = get_object_or_404(_orders(request.user), pk=pk)
    pdf = form_print.build_forms_pdf([form_print.PrintJob(order, "tax_declaration")])
    return _file_response(
        pdf, content_type="application/pdf", ascii_name=f"owner-declaration-{order.pk}.pdf",
        quoted_name=quote(f"新舊車主不同人聲明書-{order.number}.pdf"), inline=True,
    )


@login_required
@require_POST
def form_print_envelope_pdf(request):
    """直接列印信封（T-173，使用者 11/13 選 A）：21×17 cm PDF 在新分頁開啟，用瀏覽器列印；Word 檔下載保留。

    瀏覽器會用印表機目前的紙張，印表機要先設好 21×17 cm 自訂紙張、列印選「實際大小」才不會縮放或印偏。
    """
    found, error = _picked_orders(request, ("envelope",))
    if error:
        return error
    orders = [order for order, _form in found]
    # 電車信封印出已存的車控密碼，和 Word 檔一樣每張訂單留處理紀錄。
    actor = request.user.get_full_name() or request.user.get_username()
    for order in orders:
        if form_print.has_control_password(order):
            OrderEvent.objects.create(order=order, event_type="secret_viewed", description="套表列印直接列印電車信封（含車控密碼）", actor_name=actor)
    return _file_response(
        preview_service.build_envelope_print_pdf(orders), content_type="application/pdf",
        ascii_name="envelopes.pdf", quoted_name=quote("信封.pdf"), inline=True,
    )


@login_required
@require_POST
def form_print_envelopes(request):
    """信封 Word 檔：沿用原稿 21×17 cm 自訂紙張，用 Word 列印才不會被瀏覽器縮放。"""
    found, error = _picked_orders(request, ("envelope",))
    if error:
        return error
    orders = [order for order, _form in found]
    # 電車信封印出已存的車控密碼，每張訂單留處理紀錄。
    actor = request.user.get_full_name() or request.user.get_username()
    for order in orders:
        if form_print.has_control_password(order):
            OrderEvent.objects.create(order=order, event_type="secret_viewed", description="套表列印電車信封（含車控密碼）", actor_name=actor)
    return _file_response(
        form_print.build_envelopes_docx(orders),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ascii_name="envelopes.docx", quoted_name=quote("信封.docx"), inline=False,
    )
