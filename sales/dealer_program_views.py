"""車行方案：車行台數獎金規則與台數試算、車行傭金與銷售獎勵、車行獎勵品項（T-405 9-9 從 sales/views.py 原樣搬出）。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Prefetch, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from .forms import (
    DealerRewardCatalogItemForm,
    DealerRewardCostVersionFormSet,
    DealerVolumeBonusRuleForm,
    DealerVolumeBonusTierFormSet,
    VehicleModelCommissionForm,
)
from .models import (
    DealerRewardCampaign,
    DealerRewardCatalogItem,
    DealerRewardCostVersion,
    DealerVehicleRewardItem,
    DealerVolumeBonusPeriod,
    DealerVolumeBonusRule,
    SalesSource,
    VehicleModel,
)
from .services.bonus_rule_deletion import bonus_rule_delete_preview, delete_bonus_rule
from .services.vehicle_brands import vehicle_brand_search_q
from .services.volume_bonus import (
    group_preview as volume_bonus_group_preview,
    period_ended as volume_bonus_period_ended,
    scope_dealers as volume_bonus_scope_dealers,
)
from .status_tabs import queryset_status_counts, requested_status, status_tabs


@login_required
def dealer_volume_bonus_list(request):
    # 「試算／結算」改為唯讀「台數試算」（T-148）；舊網址 tab=settlements 照樣可用。
    tab = "trial" if request.GET.get("tab") in {"trial", "settlements"} else "rules"
    show_all = request.GET.get("show") == "all"
    rules = (
        DealerVolumeBonusRule.objects.filter(
            Q(dealer__source_type=SalesSource.SourceType.DEALER) | Q(dealer__isnull=True)
        )
        .prefetch_related("tiers", "brands", "vehicle_models", "periods", "dealer_links__dealer")
    )
    # 規則管理分「啟用中／已停用」頁籤（T-209）；台數試算照舊列出全部規則。
    status = requested_status(request.GET)
    rule_tabs = None
    if tab == "rules":
        rule_tabs = status_tabs(request, status, queryset_status_counts(rules))
        rules = rules.filter(active=status == "active")
    rows = []
    hidden_count = 0
    for rule in rules:
        groups = []
        entries = []
        if tab == "trial":
            for period in rule.periods.all():
                period_entries = [volume_bonus_group_preview(rule, period, dealer) for dealer in volume_bonus_scope_dealers(rule, period)]
                period_entries = [entry for entry in period_entries if entry["quantity"] or show_all]
                entries.extend(period_entries)
                groups.append({"period": period, "entries": period_entries, "ended": volume_bonus_period_ended(period)})
        if tab == "trial" and not show_all and not any(entry["quantity"] for entry in entries):
            hidden_count += 1
            continue
        rows.append({
            "rule": rule,
            "display_name": rule.display_name,
            "period_groups": groups,
        })
    return render(
        request,
        "sales/dealer_volume_bonus_list.html",
        {
            "rows": rows,
            "tab": tab,
            "status_tabs": rule_tabs,
            "show_all": show_all,
            "hidden_count": hidden_count,
        },
    )


def _bonus_results_url(rule_id):
    return f"{reverse('dealer_volume_bonus_list')}?tab=trial&show=all#bonus-rule-{rule_id}"


@login_required
@require_http_methods(["GET", "POST"])
def dealer_volume_bonus_delete(request, pk):
    rule = get_object_or_404(DealerVolumeBonusRule.objects.select_related("dealer"), pk=pk)
    if request.method == "POST":
        try:
            if request.POST.get("confirm_delete") != "yes":
                raise ValidationError("請勾選確認已了解刪除影響。")
            name = delete_bonus_rule(rule_id=pk, actor=request.user, confirmation_token=request.POST.get("confirmation_token", ""))
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            rule = DealerVolumeBonusRule.objects.filter(pk=pk).select_related("dealer").first()
            if rule is None:
                return redirect("dealer_volume_bonus_list")
        else:
            messages.success(request, f"已刪除「{name}」及所屬期間、門檻；訂單與既有收支保留。")
            return redirect(f"{reverse('dealer_volume_bonus_list')}?tab=rules")
    return render(request, "sales/dealer_volume_bonus_confirm_delete.html", {
        "rule": rule, **bonus_rule_delete_preview(rule, request.user),
    }, status=400 if request.method == "POST" else 200)


@login_required
@transaction.atomic
def dealer_volume_bonus_form(request, pk=None):
    rule = get_object_or_404(DealerVolumeBonusRule.objects.select_for_update(), pk=pk) if pk else DealerVolumeBonusRule()
    post_data = request.POST or None
    form = DealerVolumeBonusRuleForm(post_data, instance=rule)
    tier_formset = DealerVolumeBonusTierFormSet(
        None if form.conditions_locked else post_data, instance=rule, prefix="tiers"
    )
    if rule.pk:
        tier_formset.extra = 0
    if request.method == "POST" and form.is_valid() and (form.conditions_locked or tier_formset.is_valid()):
        rule = form.save()
        tier_formset.instance = rule
        if not form.conditions_locked:
            tier_formset.save()
        messages.success(request, "車行台數獎金規則已儲存。")
        status_query = "" if rule.active else "&status=inactive"  # 停用的規則在「已停用」頁籤（T-209）
        return redirect(f"{reverse('dealer_volume_bonus_list')}?tab=rules{status_query}#bonus-rule-{rule.pk}")
    return render(
        request,
        "sales/dealer_volume_bonus_form.html",
        {"form": form, "tier_formset": tier_formset, "rule": rule if rule.pk else None},
    )


@login_required
@require_GET
def dealer_volume_bonus_detail(request, pk):
    """台數試算明細（唯讀）：自動計算，不需結算（T-148，使用者 2026-11-11）。"""
    rule = get_object_or_404(DealerVolumeBonusRule.objects.prefetch_related("tiers", "dealer_links__dealer", "brands", "vehicle_models"), pk=pk)
    return_url = _bonus_results_url(rule.pk)
    period_id = request.GET.get("period", "")
    dealer_id = request.GET.get("dealer", "")
    if not period_id.isdigit() or not dealer_id.isdigit():
        raise Http404
    period = get_object_or_404(DealerVolumeBonusPeriod, pk=int(period_id), rule=rule)
    dealer = get_object_or_404(SalesSource, pk=int(dealer_id), source_type=SalesSource.SourceType.DEALER)
    return render(request, "sales/dealer_volume_bonus_detail.html", {
        "rule": rule, "period": period, "group": volume_bonus_group_preview(rule, period, dealer), "return_url": return_url,
    })


PROGRAM_LIST_QUERY_KEYS = ("q", "brand", "energy_type", "reward", "status", "page")


def _save_base_dealer_commission(request):
    """「車行傭金與銷售獎勵」逐列設定車行基礎傭金（T-286，原機種工作區的寫入）：無版本、儲存即生效。

    權限由路由把關：POST 需要「車行傭金與銷售獎勵」的操作權限。
    """
    from django.http import QueryDict
    from urllib.parse import urlencode

    model_id = request.POST.get("vehicle_model", "")
    if not model_id.isdigit():
        raise Http404
    vehicle_model = get_object_or_404(VehicleModel, pk=int(model_id))
    # 只保留清單本身的篩選條件，送出後回到同一頁、同一列。
    returned = QueryDict(request.POST.get("return_query", "")[:500])
    query = urlencode([(key, returned[key][:100]) for key in PROGRAM_LIST_QUERY_KEYS if returned.get(key)])
    form = VehicleModelCommissionForm(request.POST)
    label = str(vehicle_model)
    if form.is_valid():
        vehicle_model.base_dealer_commission = form.cleaned_data["base_dealer_commission"]
        vehicle_model.save(update_fields=["base_dealer_commission", "updated_at"])
        messages.success(request, f"{label} 的車行基礎傭金已更新為 ${vehicle_model.base_dealer_commission:,.0f}。")
    else:
        errors = [error for field_errors in form.errors.values() for error in field_errors]
        messages.error(request, f"{label} 的車行基礎傭金未更新：{'；'.join(errors)}")
    return redirect(f"{reverse('dealer_sales_program_list')}{'?' + query if query else ''}#program-{vehicle_model.pk}")


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def dealer_sales_program_list(request):
    from .access.services import policy_for

    if request.method == "POST":
        return _save_base_dealer_commission(request)
    keyword = request.GET.get("q", "").strip()
    brand = request.GET.get("brand", "").strip()
    energy_type = request.GET.get("energy_type", "").strip()
    reward = request.GET.get("reward", "").strip()
    status = request.GET.get("status", "").strip()
    if status not in {"active", "inactive"}:
        status = "inactive" if request.GET.get("active") == "no" else "active"

    brand_choices = list(
        VehicleModel.objects.order_by("brand")
        .values_list("brand", flat=True)
        .distinct()
    )
    # 附加獎勵改為車行獎勵活動（T-149）：依品牌、能源別、指定年式比對每個年式適用的活動。
    from sales.services.campaign_conditions import vehicle_matches

    campaigns = list(DealerRewardCampaign.objects.prefetch_related("vehicle_models", "items").order_by("-effective_from", "-pk"))
    for campaign in campaigns:
        campaign.display_status = campaign.lifecycle_status[0]
    models = VehicleModel.objects.filter(active=status == "active").select_related("family")
    if keyword:
        keyword_query = (
            vehicle_brand_search_q(keyword)
            | Q(family__name__icontains=keyword)
            | Q(name__icontains=keyword)
            | Q(model_number__icontains=keyword)
            | Q(factory_model_codes__code__icontains=keyword)
        )
        if keyword.isdigit() and len(keyword) == 4:
            keyword_query |= Q(model_year=int(keyword))
        models = models.filter(keyword_query).distinct()
    if brand in brand_choices:
        models = models.filter(brand=brand)
    valid_energy_types = {value for value, _label in VehicleModel.EnergyType.choices}
    if energy_type in valid_energy_types:
        models = models.filter(energy_type=energy_type)
    models = models.order_by("brand", "family__name", "name", "-model_year", "model_number", "pk")

    def model_campaigns(vehicle_model):
        return [campaign for campaign in campaigns if vehicle_matches(campaign, vehicle_model)]

    if reward in {"yes", "no"}:
        with_current = {
            vehicle_model.pk for vehicle_model in models
            if any(campaign.display_status == "current" for campaign in model_campaigns(vehicle_model))
        }
        models = models.filter(pk__in=with_current) if reward == "yes" else models.exclude(pk__in=with_current)
    page = Paginator(models, 50).get_page(request.GET.get("page"))
    for vehicle_model in page.object_list:
        matched = model_campaigns(vehicle_model)
        current = [campaign for campaign in matched if campaign.display_status == "current"]
        future = [campaign for campaign in matched if campaign.display_status == "future"]
        vehicle_model.display_reward_campaigns = current or future[-1:]
        if current:
            vehicle_model.reward_state = "current"
            vehicle_model.reward_state_label = "目前有獎勵"
        elif future:
            vehicle_model.reward_state = "future"
            vehicle_model.reward_state_label = "已有未來活動"
        elif matched:
            vehicle_model.reward_state = "history"
            vehicle_model.reward_state_label = "僅有歷史活動"
        else:
            vehicle_model.reward_state = "empty"
            vehicle_model.reward_state_label = "尚未設定"

    status_query = request.GET.copy()
    status_query.pop("page", None)
    status_query.pop("active", None)
    status_urls = {}
    for value in ("active", "inactive"):
        status_query["status"] = value
        status_urls[value] = (
            f"{reverse('dealer_sales_program_list')}?{status_query.urlencode()}"
        )

    return render(
        request,
        "sales/dealer_sales_program_list.html",
        {
            "page_obj": page,
            "vehicle_models": page.object_list,
            "brand_choices": brand_choices,
            "energy_types": VehicleModel.EnergyType.choices,
            "status_urls": status_urls,
            "can_edit_commission": policy_for(request).route("dealer_sales_program_list", "POST"),
            "return_query": request.GET.urlencode(),
            "vehicle_status_counts": {
                "active": VehicleModel.objects.filter(active=True).count(),
                "inactive": VehicleModel.objects.filter(active=False).count(),
            },
            "selected": {
                "q": keyword,
                "brand": brand,
                "energy_type": energy_type,
                "reward": reward,
                "status": status,
            },
        },
    )


@login_required
def dealer_reward_catalog_list(request):
    keyword = request.GET.get("q", "").strip()
    reward_type = request.GET.get("reward_type", "")
    status = requested_status(request.GET)
    items = DealerRewardCatalogItem.objects.annotate(
        plan_usage_count=Count("plan_items", distinct=True)
    ).prefetch_related(
        Prefetch(
            "cost_versions",
            queryset=DealerRewardCostVersion.objects.order_by("-effective_from", "-id"),
            to_attr="prefetched_cost_versions",
        )
    )
    if keyword:
        items = items.filter(Q(name__icontains=keyword) | Q(note__icontains=keyword))
    if reward_type:
        items = items.filter(reward_type=reward_type)
    items = items.filter(active=status == "active").order_by("reward_type", "name", "unit")
    page = Paginator(items, 100).get_page(request.GET.get("page"))
    today = timezone.localdate()
    for item in page.object_list:
        item.current_cost_version = item.cost_version_on(today)
    return render(
        request,
        "sales/dealer_reward_catalog_list.html",
        {
            "items": page.object_list,
            "page_obj": page,
            "reward_types": DealerVehicleRewardItem.RewardType.choices,
            # 狀態頁籤共用 _status_tabs.html（T-210），切換時保留搜尋與類型。
            "status_tabs": status_tabs(request, status, queryset_status_counts(DealerRewardCatalogItem.objects.all())),
            "selected": {
                "q": keyword,
                "reward_type": reward_type,
                "status": status,
            },
        },
    )


def _dealer_reward_catalog_form_view(request, instance=None):
    catalog_item = instance or DealerRewardCatalogItem()
    form = DealerRewardCatalogItemForm(request.POST or None, instance=catalog_item)
    cost_formset = DealerRewardCostVersionFormSet(
        request.POST or None,
        instance=catalog_item,
        prefix="cost_versions",
    )
    if request.method == "POST" and form.is_valid() and cost_formset.is_valid():
        try:
            with transaction.atomic():
                saved_item = form.save()
                cost_formset.instance = saved_item
                cost_formset.save()
        except (ValidationError, IntegrityError) as exc:
            form.add_error(None, exc)
        else:
            messages.success(
                request,
                f"已{'更新' if instance else '新增'}車行獎勵品項：{saved_item.name}。",
            )
            return redirect("dealer_reward_catalog_list")
    return render(
        request,
        "sales/dealer_reward_catalog_form.html",
        {
            "form": form,
            "cost_formset": cost_formset,
            "editing_item": instance,
        },
    )


@login_required
def dealer_reward_catalog_create(request):
    return _dealer_reward_catalog_form_view(request)


@login_required
def dealer_reward_catalog_edit(request, pk):
    return _dealer_reward_catalog_form_view(
        request,
        get_object_or_404(DealerRewardCatalogItem, pk=pk),
    )
