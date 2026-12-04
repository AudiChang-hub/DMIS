import copy
import csv
import hashlib
import json
from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.template.loader import render_to_string
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .engine import DATE_DIMENSIONS, NAVIGATION_GROUPS, card_result, drill_query, scope_labels, validate_config
from .kpis import non_performance_note, reader_kpis
from .reader_layouts import kpi_spark, reader_cards, reader_meta
from .forms import CardFormSet, FilterForm, ReportForm
from .tree_filter import build_tree, drop_stale_focus, expand_cards, tree_enabled
from .models import ReportDefinition, ReportRevision
from .records import RECORD_COLUMNS, DEFAULT_RECORD_COLUMNS, record_note, record_context, record_queryset, record_cells, screen_cell_value, screen_model_number, visible_record_columns


def is_editor(user):
    return user.is_authenticated and user.is_active and user.is_superuser and user.get_username() == "admin"


def editor_required(view):
    @wraps(view)
    @login_required
    @never_cache
    def wrapped(request, *args, **kwargs):
        if not is_editor(request.user):
            raise PermissionDenied("只有 admin 可以管理報表設計。")
        return view(request, *args, **kwargs)
    return wrapped


def initial_config():
    return {"title": "銷售台數分析", "description": "依領牌日期探索銷售結構；不含草稿及取消訂單。",
            "audience": "admin", "date_basis": "registration_date", "cards": [
                {"title": "品牌銷售台數", "dimension": "brand", "metric": "count", "chart": "bar", "formula": "", "limit": 20, "sort": "value"},
                {"title": "每月銷售走勢", "dimension": "month", "metric": "count", "chart": "line", "formula": "", "limit": 200, "sort": "key"},
            ]}


def card_filters(filters, index):
    return {**filters, "_card_grain": filters.get(f"grain_{index}"), "_card_sort": filters.get(f"sort_{index}")}


def results(config, filters, *, retain_candidates=False, report_id=None):
    """report_id 有給時（讀者頁）結果走卡片快取；同一頁相同的合計與分組查詢只跑一次（T-281 g）。"""
    from .cache import cached_results, shared_queries

    def compute():
        with shared_queries():
            return _results(config, filters, retain_candidates=retain_candidates)
    return cached_results(report_id, config, filters, retain_candidates, compute)


def _results(config, filters, *, retain_candidates=False):
    items = []
    for index, card in enumerate(config["cards"]):
        visual_filters = filters
        if retain_candidates and filters.get("focus"):
            from .cross_filter import selections
            chosen = selections(filters["focus"])
            remaining = [item for item in chosen if item["card"] != index]
            if len(remaining) != len(chosen):
                visual_filters = {**filters, "focus": json.dumps(remaining)}
        result = card_result(config, card, card_filters(visual_filters, index))
        result["retained_candidates"] = visual_filters is not filters
        result["index"] = index
        result["sort_field"] = f"sort_{index}"
        result["grain_field"] = f"grain_{index}"
        result["selected_sort"] = filters.get(f"sort_{index}", "")
        result["selected_grain"] = filters.get(f"grain_{index}", "")
        result["date_dimension"] = card["dimension"] in DATE_DIMENSIONS
        result["controls_hidden"] = [{"name": key, "value": entry} for key, value in filters.items()
            if value and key not in (f"sort_{index}", f"grain_{index}") and not key.startswith("_")
            for entry in (value if isinstance(value, (list, tuple)) else [value])]
        items.append(result)
    from .model_labels import apply_family_model_labels
    return apply_family_model_labels(config, items)


def accessible_report(request, pk):
    if hasattr(request, "_designer_report"):
        if not is_editor(request.user) or request._designer_report.pk != pk:
            raise PermissionDenied
        return request._designer_report
    report = get_object_or_404(ReportDefinition, pk=pk, published__isnull=False)
    from sales.access.services import policy_for
    if not policy_for(request).report(report):
        raise Http404
    return report


def publication_key(report):
    from .classification import published_snapshot
    classification_version = published_snapshot()[1]
    return hashlib.sha256(json.dumps([report.published, classification_version], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]


def stale_publication(request, report):
    return ((bool(request.GET.get("focus")) and not request.GET.get("revision")) or
            (request.GET.get("revision") and request.GET["revision"] != publication_key(report)))


def filters_for(request, config=None):
    form = FilterForm(request.GET, date_basis=(config or {}).get("date_basis", "registration_date"), config=config,
                      tree_filter=tree_enabled(config))
    if not form.is_valid():
        raise ValidationError("；".join(str(error) for errors in form.errors.values() for error in errors))
    return form, form.cleaned_data


def filter_query(filters):
    return urlencode({key: value for key, value in filters.items() if value and not key.startswith("_")}, doseq=True)


def navigation(request):
    if not request.user.is_active:
        return []
    reports = ReportDefinition.objects.filter(published__isnull=False)
    groups = {key: [] for key in NAVIGATION_GROUPS}
    for report in reports:
        from sales.access.services import policy_for
        if not policy_for(request).report(report):
            continue
        report.reader_title = reader_title(report.published)
        groups[report.published.get("navigation_group", "custom")].append(report)
    return [{"label": NAVIGATION_GROUPS[key], "pages": sorted(pages, key=lambda page: (page.published.get("page_order", 0), page.pk))}
            for key, pages in groups.items() if pages]


def reader_title(config):
    return config["title"].replace("｜原報表核對版", "").replace("原報表核對版", "").rstrip(" ｜|")


@login_required
@never_cache
def center(request):
    pages = [report for group in navigation(request) for report in group["pages"]]
    if not pages:
        request.session.pop("report_reader_page", None)
        return render(request, "sales/reporting/center.html")
    remembered = request.session.get("report_reader_page", {})
    if not isinstance(remembered, dict) or remembered.get("user") != str(request.user.pk):
        remembered = {}
    selected = next((page for page in pages if page.pk == remembered.get("report")), pages[0])
    return display(request, selected.pk)


def publish_state(report):
    if not report:
        return "new"
    return "draft" if not report.published else "changed" if report.draft != report.published else "published"


def catalog_groups(reports):
    """T-164 報表目錄：依報表中心的分組與順序排列（以草稿為準，拖拉後草稿與已發布一致）。"""
    groups = {key: [] for key in NAVIGATION_GROUPS}
    for report in reports:
        draft = report.draft
        report.reader_title = reader_title(draft)
        report.publish_state = publish_state(report)
        cards = draft.get("cards", [])
        report.card_count = len(cards)
        report.first_chart = cards[0].get("chart", "bar") if cards else "table"
        group = draft.get("navigation_group", "custom")
        groups[group if group in groups else "custom"].append(report)
    return [{"key": key, "label": NAVIGATION_GROUPS[key],
             "reports": sorted(pages, key=lambda page: (page.draft.get("page_order", 0), page.pk))} for key, pages in groups.items()]


def unclassified_model_count():
    from .classification import initial_snapshot, unclassified
    from .models import ReportClassification
    row = ReportClassification.objects.filter(pk=1).values("draft").first()
    return unclassified(row["draft"] if row and row["draft"] else initial_snapshot()).count()


@editor_required
def manage(request):
    from .starters import starter_choices
    reports = list(ReportDefinition.objects.all())
    return render(request, "sales/reporting/manage.html", {"groups": catalog_groups(reports), "reports": reports,
                  "starters": starter_choices(), "unclassified_count": unclassified_model_count()})


def plan_page_orders(entries):
    """依目標順序決定每份報表的 page_order，盡量沿用原值：保留最長的遞增序列，只替其他報表在空檔中找新值；
    空檔不夠或超過 999 時，整組改為 10、20、30…。entries 為 [(pk, 原值或 None)]，回傳 {pk: 新值}。"""
    values = [value for _, value in entries]
    best, previous = [1 if value is not None else 0 for value in values], [-1] * len(values)
    for i, value in enumerate(values):
        if value is None:
            continue
        for j in range(i):
            if values[j] is not None and values[j] < value and best[j] + 1 > best[i]:
                best[i], previous[i] = best[j] + 1, j
    keep, cursor = set(), max(range(len(values)), key=lambda i: best[i], default=-1)
    while cursor >= 0 and best[cursor]:
        keep.add(cursor)
        cursor = previous[cursor]
    result, i = {}, 0
    while i < len(entries):
        if i in keep:
            result[entries[i][0]] = values[i]
            i += 1
            continue
        end = i
        while end < len(entries) and end not in keep:
            end += 1
        low = result[entries[i - 1][0]] if i else 0
        high = values[end] if end < len(entries) else min(1000, low + 10 * (end - i + 1))
        count = end - i
        planned = [low + (high - low) * (step + 1) // (count + 1) for step in range(count)]
        if any(not low < value < high for value in planned) or len(set(planned)) != count or (planned and planned[-1] > 999):
            step = 10 if len(entries) * 10 <= 999 else 1
            return {pk: min(999, (index + 1) * step) for index, (pk, _) in enumerate(entries)}
        result.update({entries[i + offset][0]: value for offset, value in enumerate(planned)})
        i = end
    return result


@editor_required
@require_POST
def reorder(request):
    """T-164 拖拉調整分組與順序：只改 navigation_group／page_order，草稿與已發布同步生效，各留一筆 revision。

    必須送出全部報表；任何一份版本不符就整批拒絕，避免覆蓋另一個分頁的修改。"""
    try:
        pages = json.loads(request.body or b"{}")["pages"]
        items = [(int(item["pk"]), str(item["group"]), int(item["version"])) for item in pages]
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"error": "排序資料格式不正確，請重新整理後再試。"}, status=400)
    if len(items) > 500 or len({pk for pk, _, _ in items}) != len(items) or any(group not in NAVIGATION_GROUPS for _, group, _ in items):
        return JsonResponse({"error": "排序資料格式不正確，請重新整理後再試。"}, status=400)
    changed = []
    with transaction.atomic():
        reports = {report.pk: report for report in ReportDefinition.objects.select_for_update().order_by("pk")}
        if set(reports) != {pk for pk, _, _ in items}:
            return JsonResponse({"error": "報表清單已變更（有新增或刪除），請重新整理後再排。"}, status=409)
        if any(reports[pk].version != version for pk, _, version in items):
            return JsonResponse({"error": "有報表已在其他分頁更新，請重新整理後再排。"}, status=409)
        positions = {}
        for key in NAVIGATION_GROUPS:
            members = [pk for pk, group, _ in items if group == key]
            current = [(pk, reports[pk].draft.get("page_order", 0) if reports[pk].draft.get("navigation_group", "custom") == key else None) for pk in members]
            positions.update({pk: (key, order) for pk, order in plan_page_orders(current).items()})
        for pk, (group, order) in positions.items():
            report = reports[pk]
            configs = [report.draft] + ([report.published] if report.published else [])
            if all(config.get("navigation_group", "custom") == group and config.get("page_order", 0) == order for config in configs):
                continue
            for config in configs:
                config["navigation_group"], config["page_order"] = group, order
                try:
                    validate_config(config)
                except ValidationError as error:
                    transaction.set_rollback(True)
                    return JsonResponse({"error": f"「{reader_title(report.draft)}」不能放在「{NAVIGATION_GROUPS[group]}」：{' '.join(error.messages)}"}, status=400)
            report.version += 1
            report.save(update_fields=["draft", "published", "version", "updated_at"])
            ReportRevision.objects.create(report=report, version=report.version, action="reorder", config=report.draft, actor=request.user)
            changed.append(report.pk)
    return JsonResponse({"changed": changed, "versions": {str(pk): report.version for pk, report in reports.items()}})


@editor_required
def draft_preview(request, pk):
    """只讀取已儲存草稿；不發布、不新增版本，不能由讀者路由存取。"""
    report = get_object_or_404(ReportDefinition, pk=pk)
    config = report.draft
    form = FilterForm(request.GET, date_basis=config["date_basis"], config=config)
    items, records, error = [], {}, ""
    active_filters, clear_filters_query = form.active_filters()
    per_model = None
    if form.is_valid():
        try:
            validate_config(config)
            config, per_model = expand_cards(config, form.cleaned_data)
            items = results(config, drop_stale_focus(form.cleaned_data, config))
            if config.get("include_records"):
                records = record_context(config, drop_stale_focus(form.cleaned_data, config), request.GET.get("records_page", 1))
        except ValidationError as exc:
            error = "；".join(exc.messages)
    return render(request, "sales/reporting/draft_preview.html", {
        "report": report, "config": config, "filter_form": form, "results": items,
        "scope_labels": scope_labels(config.get("fixed_filters", {})), "error": error,
        "query": filter_query(form.cleaned_data) if form.is_valid() else "", **records,
        "is_preview": True, "standalone_preview": True, "per_model": per_model, "active_filters": active_filters, "clear_filters_query": clear_filters_query,
        "draft_reports": sorted(ReportDefinition.objects.all(), key=lambda row: (row.draft.get("page_order", 0), row.pk)),
    })


# T-165 根因：存檔時把每個選填欄位都寫成表單預設值（如 height 520、width 6、series ""），
# 範本建立、從未設定過的鍵因此被補上，什麼都沒改只按儲存，草稿也和已發布版本不同而顯示「有未發布的修改」。
# 原本沒有、而且送出值仍等於預設值的鍵不寫入；讀取端對缺少的鍵本來就用同一個預設值，畫面不變。
REPORT_DEFAULTS = {"reader_layout": "standard", "navigation_group": "custom", "page_order": 0, "fixed_filters": {},
                   "include_undated": False, "include_records": False, "records_columns": DEFAULT_RECORD_COLUMNS,
                   "records_page_size": 10, "records_mode": "orders"}
CARD_DEFAULTS = {"fixed_filters": {}, "series": "", "series_limit": 200, "series_other": False, "series_sort": "value",
                 "additional_metrics": [], "width": 6, "height": 520, "font_size": 0, "title_align": "", "palette": "",
                 "show_legend": "", "show_tooltip": "", "cross_filter": ""}


def keep_untouched_defaults_absent(values, original, defaults):
    return {key: value for key, value in values.items()
            if key in original or key not in defaults or value != defaults[key]}


def designer_return_url(request, report):
    """T-164 從報表頁「編輯此報表」進入時，返回同一份報表（含讀者當時的篩選）；只接受本報表的站內路徑。"""
    target = request.POST.get("return_to") or request.GET.get("from") or ""
    if not report or len(target) > 4000 or not target.startswith(f"/reports/{report.pk}/") or "//" in target or "\\" in target:
        return ""
    return target


@editor_required
def edit(request, pk=None):
    report = get_object_or_404(ReportDefinition, pk=pk) if pk else None
    return_url = designer_return_url(request, report)
    if report:
        config = report.draft
    else:
        from .starters import starter_config
        config = starter_config(request.GET.get("start", ""))
    form = ReportForm(request.POST or None, initial={**config, "version": report.version if report else 0})
    formset = CardFormSet(request.POST or None, initial=config["cards"], prefix="cards")
    preview = None
    preview_records = {}
    status = 200
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        config = {key: form.cleaned_data[key] for key in ("reader_layout", "title", "description", "audience", "date_basis", "navigation_group", "page_order", "include_undated", "include_records", "records_columns", "records_page_size", "records_mode")}
        config["fixed_filters"] = form.scope_data()
        config["cards"] = [{**{key: card.cleaned_data[key] for key in ("title", "dimension", "metric", "chart", "formula", "limit", "sort", "series", "series_limit", "series_other", "series_sort", "additional_metrics", "width", "height", "font_size", "title_align", "palette", "show_legend", "show_tooltip", "cross_filter")}, "fixed_filters": card.scope_data(),
                            **({"per_model": True} if card.cleaned_data.get("per_model") else {})}
                           for card in formset.ordered_forms]
        config = keep_untouched_defaults_absent(config, report.draft if report else {}, REPORT_DEFAULTS)
        config["cards"] = [keep_untouched_defaults_absent(values, card.initial or {}, CARD_DEFAULTS)
                           for values, card in zip(config["cards"], formset.ordered_forms)]
        action = request.POST.get("action")
        try:
            validate_config(config)
            if action == "canvas":
                from .designer import preview_response
                response = preview_response(request, report, config)
                return JsonResponse({"document": response.content.decode(), "status": response.status_code,
                                     "content_type": response.get("Content-Type", "text/html")})
            elif action == "preview":
                preview = results(config, {})
                if config.get("include_records"):
                    preview_records = record_context(config, {})
            elif action in ("save", "publish"):
                with transaction.atomic():
                    if report:
                        report = ReportDefinition.objects.select_for_update().get(pk=report.pk)
                        if report.version != form.cleaned_data["version"]:
                            raise ValidationError("此報表已由另一個分頁更新。本頁輸入仍保留，請另開管理頁確認最新版本，避免覆蓋。")
                    else:
                        if form.cleaned_data["version"] != 0:
                            raise ValidationError("新報表版本不正確。")
                        report = ReportDefinition()
                    report.draft = config
                    report.version += 1
                    if action == "publish":
                        # 發布前實際執行，無效或超限的公式不進入讀者版本。
                        results(config, {})
                        if config.get("include_records"):
                            record_context(config, {})
                        report.published = copy.deepcopy(config)
                        report.published_at = timezone.now()
                    report.save()
                    ReportRevision.objects.create(report=report, version=report.version, action=action, config=config, actor=request.user)
                if action == "publish":
                    from .warm import schedule_warm
                    schedule_warm()  # T-374：發布後在背景把常用頁先算好
                messages.success(request, "報表已發布。" if action == "publish" else "草稿已儲存，已發布版本不受影響。")
                target = reverse("report_edit", args=[report.pk])
                return_url = designer_return_url(request, report)
                return redirect(target + ("?" + urlencode({"from": return_url}) if return_url else ""))
            else:
                raise ValidationError("請使用儲存草稿、預覽或發布按鈕。")
        except ValidationError as error:
            form.add_error(None, error)
            status = 400
    if request.method == "POST" and request.POST.get("action") == "canvas":
        return JsonResponse({"errors": {"report": form.errors.get_json_data(), "cards": formset.errors, "formset": list(formset.non_form_errors())}}, status=400)
    rendered_cards = [*formset.ordered_forms, *formset.deleted_forms] if formset.is_bound and formset.is_valid() else formset
    return render(request, "sales/reporting/edit.html", {"report": report, "form": form, "formset": formset, "rendered_cards": rendered_cards,
                  "return_url": return_url, "publish_state": publish_state(report),
                  "preview": preview, "is_preview": True, **preview_records, "revisions": report.revisions.all()[:20] if report else []}, status=status)


@editor_required
@require_POST
def lifecycle(request, pk):
    with transaction.atomic():
        report = get_object_or_404(ReportDefinition.objects.select_for_update(), pk=pk)
        if str(report.version) != request.POST.get("version"):
            return HttpResponse("報表已更新，請重新整理後再操作。", status=409)
        action = request.POST.get("action")
        if action == "duplicate":
            config = copy.deepcopy(report.draft)
            config["title"] = config["title"][:94] + "（複本）"
            config["audience"] = "admin"
            duplicate = ReportDefinition.objects.create(draft=config, version=1)
            ReportRevision.objects.create(report=duplicate, version=1, action="duplicate", config=config, actor=request.user)
            return redirect("report_edit", pk=duplicate.pk)
        if action == "unpublish":
            report.published = None
            report.published_at = None
        elif action == "restore":
            raw_revision = request.POST.get("revision", "")
            if not raw_revision.isascii() or not raw_revision.isdigit() or len(raw_revision) > 9:
                return HttpResponse("版本編號不正確。", status=400)
            revision = get_object_or_404(report.revisions, version=int(raw_revision))
            report.draft = copy.deepcopy(revision.config)
            report.draft["title"] = reader_title(report.draft)
        else:
            return HttpResponse("不支援此操作。", status=400)
        report.version += 1
        report.save()
        ReportRevision.objects.create(report=report, version=report.version, action=action, config=report.draft, actor=request.user)
    messages.success(request, "已取消發布，讀者不再能開啟。" if action == "unpublish" else "已還原為草稿，檢查後再發布。")
    return redirect("report_edit", pk=pk)


def reader_form(request, report):
    return FilterForm(request.GET, date_basis=report.published["date_basis"], reader_layout=report.published.get("reader_layout", "standard"),
                      config=report.published, tree_filter=tree_enabled(report.published))


def reader_data(request, report, form):
    """讀者頁的圖卡結果與明細（display 與預熱共用）；設計器預覽不走快取。"""
    from .cache import cached_records
    report_id = None if hasattr(request, "_designer_report") else report.pk
    items = []
    records = {}
    error = ""
    config, per_model = report.published, None
    if form.is_valid():
        try:
            # 大數據分析「依勾選車型各一張圖」：先依讀者條件展開圖卡，後續查詢、點選、明細都用展開後的設定。
            config, per_model = expand_cards(report.published, form.cleaned_data)
            form.cleaned_data.update(drop_stale_focus(form.cleaned_data, config))
            items = results(config, form.cleaned_data, retain_candidates=True, report_id=report_id)
            if report.published.get("include_records"):
                page_number = request.GET.get("records_page", 1)
                filters = form.cleaned_data
                records = cached_records(report_id, config, filters, page_number, lambda: record_context(config, filters, page_number))
        except ValidationError as exc:
            error = "；".join(exc.messages)
    return config, per_model, items, records, error


# 圖卡區模板（_report_grid.html 與其引入的 result／stacked／summary_table／_month_switch）用到的權限判斷。
# 片段快取的 key 含這些判斷對目前使用者的實際結果；模板新增 if_access 時要一併加在這裡（測試會檢查）。
GRID_ACCESS_ROUTES = ("report_detail", "report_export")


def _render_grid(request, context):
    return render_to_string("sales/reporting/_report_grid.html", {**context, "request": request})


def reader_grid(request, report, form, items, per_model, error):
    """圖卡區 HTML（T-374 片段快取）。key 涵蓋所有會影響這段畫面的輸入，權限不同的使用者不共用。"""
    from django.utils.safestring import mark_safe
    from sales.templatetags.screen_access import can_access
    from .cache import cached_fragment
    query = filter_query(form.cleaned_data) if form.is_valid() else ""
    query += ("&" if query else "") + urlencode({"revision": publication_key(report)})
    context = {"report": report, "config": report.published, "reader_cards": reader_cards(report.published, items), "per_model": per_model,
               "query": query, "publication_key": publication_key(report),
               "reader_overview": report.published.get("reader_layout", "standard") != "standard"}
    access = [[can_access({"request": request}, name, report.pk, item["index"]) for name in GRID_ACCESS_ROUTES] for item in items]
    cacheable = not hasattr(request, "_designer_report") and not error and form.is_valid()
    parts = [report.published, form.cleaned_data if form.is_valid() else {}, per_model, query, context["publication_key"],
             is_editor(request.user), access]
    return mark_safe(cached_fragment(report.pk if cacheable else None, parts, lambda: _render_grid(request, context)))


@login_required
@never_cache
def display(request, pk):
    report = accessible_report(request, pk)
    if (request.GET.get("records_page") or request.GET.get("focus")) and stale_publication(request, report):
        return render(request, "sales/reporting/stale.html", {"report": report}, status=409)
    from .cache import page_scope
    with page_scope():
        form = reader_form(request, report)
        config, per_model, items, records, error = reader_data(request, report, form)
        if not hasattr(request, "_designer_report"):
            from .warm import note_page_view
            note_page_view()
        grid_html = reader_grid(request, report, form, items, per_model, error)
    query = filter_query(form.cleaned_data) if form.is_valid() else ""
    focus_items = []
    if form.is_valid():
        from .cross_filter import selections, selection_label
        chosen = selections(form.cleaned_data.get("focus"))
        for item in chosen:
            if item["card"] < len(config["cards"]):
                remaining = [value for value in chosen if value != item]
                clear_filters = {**form.cleaned_data, "focus": json.dumps(remaining) if remaining else ""}
                focus_items.append({"title": config["cards"][item["card"]]["title"] + "：" + selection_label(config, item),
                    "remove_query": filter_query(clear_filters) + "&revision=" + publication_key(report)})
    query += ("&" if query else "") + urlencode({"revision": publication_key(report)})
    tree = None
    if tree_enabled(report.published):
        tree = build_tree(report.published, form.cleaned_data if form.is_valid() else {})
    active_filters, clear_filters_query = form.active_filters({"revision": publication_key(report)}, tree=tree)
    remembered = {"user": str(request.user.pk), "report": report.pk}
    if not hasattr(request, "_designer_report") and request.session.get("report_reader_page") != remembered:
        request.session["report_reader_page"] = remembered
    return render(request, "sales/reporting/display.html", {"report": report, "config": report.published,
                  "reader_title": reader_title(report.published),
                  "reader_overview": report.published.get('reader_layout', 'standard') != 'standard',
                  "navigation": navigation(request), "scope_labels": scope_labels(report.published.get("fixed_filters", {})),
                  "filter_form": form, "results": items, "report_grid_html": grid_html, **records, "query": query, "error": error, "queried_at": timezone.now(),
                  "kpis": reader_kpis(items), "kpi_note": non_performance_note(config, form.cleaned_data, items, timezone.localdate()) if form.is_valid() else "",
                  "publication_key": publication_key(report), "focus_items": focus_items,
                  "reader_meta": reader_meta(items) if report.published.get('reader_layout', 'standard') != 'standard' else {},
                  "kpi_spark": kpi_spark(items, timezone.localdate().strftime("%Y/%m")) if report.published.get('reader_layout', 'standard') != 'standard' else [],
                  "active_filters": active_filters, "clear_filters_query": clear_filters_query, "tree_filter": tree, "per_model": per_model,
                  "can_edit_report": is_editor(request.user) and not hasattr(request, "_designer_report"),
                  "designer_frame": hasattr(request, "_designer_report"),
                  "report_base": "sales/reporting/designer_frame.html" if hasattr(request, "_designer_report") else "sales/reporting/layout.html",
                  "preview_boot": {"channel": getattr(request, "_designer_channel", ""),
                                   "url": request.build_absolute_uri(request.path + "?" + query)}})


@login_required
@never_cache
def records_export(request, pk):
    report = accessible_report(request, pk)
    from sales.access.services import policy_for
    if not policy_for(request).report(report, "export"):
        raise PermissionDenied
    if not report.published.get("include_records"):
        raise Http404
    if stale_publication(request, report):
        return render(request, "sales/reporting/stale.html", {"report": report}, status=409)
    try:
        _, filters = filters_for(request, report.published)
    except ValidationError as error:
        return HttpResponse("；".join(error.messages), status=400, content_type="text/plain; charset=utf-8")
    grouped = report.published.get("records_mode") == "population"
    config, _ = expand_cards(report.published, filters)
    filters = drop_stale_focus(filters, config)
    if grouped:
        from .population_table import population_color_labels, population_queryset, population_cells, HEADERS, NOTE
        # accessible_report 與上方 export 檢核均已套用逐份授權。
        queryset = population_queryset(config, filters)
        color_labels = population_color_labels(config, filters)
    else:
        queryset = record_queryset(config, filters)
    if queryset.count() > 5000:
        return HttpResponse("明細超過 5000 筆，請縮小篩選範圍後匯出。", status=400)
    columns = visible_record_columns(report.published)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="report-{pk}-orders.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(["報表", csv_safe(report.published["title"]), "篩選", csv_safe(filter_query(filters))])
    writer.writerow(["報表固定範圍", csv_safe("；".join(scope_labels(report.published.get("fixed_filters", {}))) or "不限")])
    writer.writerow(["口徑", NOTE if grouped else record_note(report.published)])
    writer.writerow(HEADERS if grouped else [RECORD_COLUMNS[key] for key in columns])
    for order in queryset.iterator(chunk_size=250):
        values = population_cells(order, color_labels) if grouped else [cell["value"] for cell in record_cells(order, columns, report.published.get("date_basis"))]
        writer.writerow([csv_safe(value) for value in values])
    return response


def selected_card(config, index):
    if index < 0 or index >= len(config["cards"]):
        raise Http404
    return config["cards"][index]


@login_required
@never_cache
def detail(request, pk, index):
    report = accessible_report(request, pk)
    if stale_publication(request, report):
        return render(request, "sales/reporting/stale.html", {"report": report}, status=409)
    try:
        _, filters = filters_for(request, report.published)
        config, _ = expand_cards(report.published, filters)
        card = selected_card(config, index)
        queryset = drill_query(config, card, card_filters(filters, index), request.GET.get("group", "__all__"))
    except ValidationError as error:
        return HttpResponse("；".join(error.messages), status=400, content_type="text/plain; charset=utf-8")
    if request.GET.get("inline") == "1" and request.GET.get("view") == "count" and report.published.get("reader_layout") == "count_overview":
        return count_orders(request, report, card, queryset)
    if request.GET.get("inline") == "1" and request.GET.get("view") == "cell" and report.published.get("reader_layout") in HEAT_CELL_LAYOUTS:
        return heat_cell_orders(request, report, card, queryset)
    page = Paginator(queryset.select_related("vehicle_model", "source", "commission_recipient", "operations").order_by("-order_date", "-pk"), 50).get_page(request.GET.get("page"))
    from sales.services.order_origin import attach_order_origin
    page.object_list = attach_order_origin(page.object_list)
    query = request.GET.copy()
    query.pop("page", None)
    template = "sales/reporting/detail_panel.html" if request.GET.get("inline") == "1" else "sales/reporting/detail.html"
    return render(request, template, {"report": report, "card": card, "page_obj": page,
                  "scope_labels": scope_labels(report.published.get("fixed_filters", {})) + scope_labels(card.get("fixed_filters", {})),
                  "query": query.urlencode(), "back_query": filter_query(filters)})


# T-311 台數統計（#13 #14）點車行就地展開：同一個 report_detail、同一個 group，只換成對帳用的精簡欄位
# （領牌日期、車主、車型 · 車色、台數獎金、傭金、看訂單）。欄位與數字沿用明細的 record_cells，不另算。
COUNT_ORDER_COLUMNS = ["registration_date", "owner_name", "model_number", "color", "commission_recipient", "dealer_bonus", "dealer_commission"]


def _count_money(text):
    """金額加千分位；0 回傳空字串（畫面顯示淡灰「—」）；「待補收支資料」等文字照原樣。"""
    from decimal import Decimal, InvalidOperation
    try:
        value = Decimal(str(text))
    except (InvalidOperation, ValueError):
        return text
    if not value:
        return ""
    return f"{value:,.0f}" if value == value.to_integral_value() else f"{value:,.2f}"


def _family_cells(order, cells):
    """T-410：兩個側邊清單比照 T-407 來源訂單明細——第一行車種名稱，下一行小字型號（和第一行相同或空白就不顯示）。"""
    family = screen_cell_value(order, "model_family")
    return {"family": family, "model_sub": screen_model_number(order, family, cells["model_number"])}


def count_orders(request, report, card, queryset):
    from .financial_query import with_saved_bonus
    from django.db.models import F
    ordering = F(report.published.get("date_basis", "registration_date")).desc(nulls_first=True)
    queryset = with_saved_bonus(queryset).select_related(
        "source", "commission_recipient", "vehicle_model__family", "color", "allocated_vehicle", "legacy_snapshot__import_row", "operations",
    ).order_by(ordering, "-pk")
    page = Paginator(queryset, 50).get_page(request.GET.get("page"))
    dealer = request.GET.get("label", "")
    rows = []
    for order in page:
        cells = {cell["key"]: cell["value"] for cell in record_cells(order, COUNT_ORDER_COLUMNS, report.published.get("date_basis"))}
        for key in ("dealer_bonus", "dealer_commission"):
            cells[key] = _count_money(cells[key])
        rows.append({"pk": order.pk, **cells, **_family_cells(order, cells), "other_recipient": bool(dealer) and cells["commission_recipient"] != dealer})
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "sales/reporting/_count_orders.html", {"report": report, "card": card, "page_obj": page, "rows": rows,
                  "query": query.urlencode()})


# T-322 車行／平台頁的熱度格點格子、從側邊看那一格的訂單：同一個 report_detail、同一個 group
# （堆疊圖每一段原本的 c:[主分類, 細分]），只多 view=cell，回傳精簡清單。
# 筆數就是 drill_query 的筆數（和格子上的數字同一個查詢條件）；欄位沿用明細的 record_cells，不另算。
# 車行／平台名稱與月份已寫在面板標題，清單不重複列。
HEAT_CELL_LAYOUTS = ("dealer_overview", "platform_overview")
HEAT_CELL_COLUMNS = ["registration_date", "owner_name", "model_number", "color", "payment_confirmed"]


def heat_cell_orders(request, report, card, queryset):
    from django.db.models import F
    ordering = F(report.published.get("date_basis", "registration_date")).desc(nulls_first=True)
    queryset = queryset.select_related(
        "source", "vehicle_model__family", "color", "allocated_vehicle", "legacy_snapshot__import_row", "operations",
    ).order_by(ordering, "-pk")
    page = Paginator(queryset, 50).get_page(1)
    rows = []
    for order in page:
        cells = {cell["key"]: cell["value"] for cell in record_cells(order, HEAT_CELL_COLUMNS, report.published.get("date_basis"))}
        rows.append({"pk": order.pk, **cells, **_family_cells(order, cells)})
    query = request.GET.copy()
    for key in ("inline", "view", "page"):
        query.pop(key, None)
    return render(request, "sales/reporting/_heat_cell_orders.html", {"report": report, "card": card, "page_obj": page, "rows": rows,
                  "full_url": request.path + "?" + query.urlencode()})


def csv_safe(value):
    text = str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@", "\t", "\r", "\n")) else text


@login_required
@never_cache
def export(request, pk, index):
    report = accessible_report(request, pk)
    from sales.access.services import policy_for
    if not policy_for(request).report(report, "export"):
        raise PermissionDenied
    if stale_publication(request, report):
        return render(request, "sales/reporting/stale.html", {"report": report}, status=409)
    try:
        _, filters = filters_for(request, report.published)
        config, _ = expand_cards(report.published, filters)
        card = selected_card(config, index)
        try:
            # T-245：CSV 匯出完整清單（最多 MAX_GROUPS 群），圖上仍只畫前 N 群。
            result = card_result(config, card, card_filters(filters, index), full_list=True)
        except ValidationError:
            # 完整清單超過堆疊細分上限時，退回圖上顯示的群組；圖本身也失敗則照常回報錯誤。
            result = card_result(config, card, card_filters(filters, index))
    except ValidationError as error:
        return HttpResponse("；".join(error.messages), status=400, content_type="text/plain; charset=utf-8")
    export_format = request.GET.get('format', 'excel')
    if export_format not in ('csv', 'excel') or request.GET.get('formatted', '0') not in ('0', '1'):
        return HttpResponse('不支援的匯出格式。', status=400)
    formatted = request.GET.get('formatted') == '1'
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="report-{pk}-chart-{index}.csv"'
    if export_format == 'excel':
        response.write("\ufeff")
    writer = csv.writer(response)
    # 原入口保留稽核說明；新明確格式輸出矩形資料，方便匯入試算表。
    include_notes = 'format' not in request.GET
    if include_notes:
        writer.writerow(["報表", csv_safe(report.published["title"]), "圖表", csv_safe(card["title"])])
        writer.writerow(["日期依據", report.published["date_basis"], "篩選", csv_safe(filter_query(filters))])
        writer.writerow(["報表固定範圍", csv_safe("；".join(scope_labels(report.published.get("fixed_filters", {}))) or "不限")])
        writer.writerow(["圖表固定範圍", csv_safe("；".join(result["scope_labels"]) or "沿用報表範圍")])
        writer.writerow(["統計範圍", "不含草稿與取消訂單；車價不是實收／淨利"])
        if result.get("financial_note"):
            writer.writerow(["財務口徑", result["financial_note"]])
        if result.get("compatibility_note"):
            writer.writerow(["分類口徑", result["compatibility_note"]])
        writer.writerow(["公式", csv_safe(card["formula"] if card["metric"] == "formula" else card["metric"])])
        writer.writerow(["未填日期", "未選期間時納入，另列未填日期" if report.published.get("include_undated") else "領牌日期基準時排除"])
    if result.get("summary_table"):
        writer.writerow([*result["table_dimension_labels"], *result["table_metric_labels"]])
        for row in result["rows"]:
            writer.writerow([*[csv_safe(value) for value in row["dimension_cells"]],
                             *[cell["value"] if cell["value"] is not None else cell["display"] for cell in row["metric_cells"]]])
    elif card["chart"] == "stacked":
        include_count = card['metric'] != 'count'  # T-192：指標已是訂單台數時不再重複補一欄
        writer.writerow([result["dimension_label"], result["series_label"], result["metric_label"], *(['訂單台數'] if include_count else [])])
        for row in result["rows"]:
            # T-367：圖上沒畫的系列（不在前 N 名）也逐一匯出，加總等於全部。
            for segment in [*row["segments"], *row.get("hidden_segments", [])]:
                writer.writerow([csv_safe(row["label"]), csv_safe(segment["label"]), segment["display"] if formatted else segment["value"], *([segment['count']] if include_count else [])])
    else:
        include_count = card['metric'] != 'count'  # T-192：指標已是訂單台數時不再重複補一欄
        writer.writerow([result["dimension_label"], result["metric_label"], *(['訂單台數'] if include_count else [])])
        for row in result["rows"]:
            writer.writerow([csv_safe(row["label"]), row["display"] if formatted or row["value"] is None else row["value"], *([row['count']] if include_count else [])])
    if include_notes and result["truncated"]:
        writer.writerow(["提醒", f"僅匯出前 {len(result['rows'])} 群，非全部群組"])
    if include_notes and result["series_truncated"]:
        writer.writerow(["細分系列", "其餘合併為其他" if card.get("series_other") else f"圖上只畫前 {card.get('series_limit', 200)} 個，匯出含全部系列"])
    return response
