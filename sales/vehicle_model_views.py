"""車型（機種）列表、新增／編輯、售價版本、傭金與獎勵、結算成本、套用規則頁（T-405 9-7 從 sales/views.py 原樣搬出）。

沿用建立、批次調整等批次工具在 sales/vehicle_model_tool_views.py，這裡不動。
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import BooleanField, Count, DecimalField, OuterRef, Prefetch, Q, Subquery
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .vehicle_model_forms import (
    VehicleColorMasterFormSet,
    VehicleModelFamilyMoveForm,
    VehicleModelMasterForm,
    VehicleModelVersionMergeForm,
    VehicleModelYearCorrectionForm,
    VehiclePriceVersionForm,
)
from .models import (
    DealerRewardCampaign,
    OfficialCatalogModel,
    UserAccountAuditLog,
    VehicleBrand,
    VehicleColor,
    VehicleInventory,
    VehicleModel,
    VehiclePriceVersion,
)
from .services import official_catalog
from .services import vehicle_model_copy
from .services.price_version import resolve_vehicle_price_version
from .services.vehicle_brands import vehicle_brand_search_q
from .services.vehicle_model_family import (
    correct_vehicle_model_year,
    delete_unused_vehicle_model,
    merge_vehicle_model_versions,
    move_vehicle_model_to_family,
    rename_vehicle_model_family,
    vehicle_model_delete_blockers,
    vehicle_model_delete_cascades,
    vehicle_model_relation_summary,
)
from .status_tabs import item_status_counts, requested_status, status_tabs


def _attach_current_reward_summaries(models, day):
    """列表顯示各年式今天進行中的車行獎勵活動項目（T-149：活動制，依品牌、能源別、指定年式比對）。"""
    from sales.services.campaign_conditions import active_on, vehicle_matches

    campaigns = list(
        active_on(DealerRewardCampaign.objects.prefetch_related("vehicle_models", "items"), day).order_by("pk")
    )
    for model in models:
        matched = [campaign for campaign in campaigns if vehicle_matches(campaign, model)]
        model.current_reward_items = [
            f"{item.name} {item.quantity:,.0f}{item.unit}" for campaign in matched for item in campaign.items.all()
        ]
        ends = [campaign.effective_to for campaign in matched if campaign.effective_to]
        model.current_reward_until = min(ends) if ends else None


@login_required
def vehicle_model_list(request):
    from sales.access.services import policy_for

    keyword = request.GET.get("q", "").strip()
    energy_type = request.GET.get("energy_type", "")
    status = request.GET.get("status", "").strip()
    if status not in {"active", "inactive"}:
        status = "inactive" if request.GET.get("active") == "no" else "active"
    today = timezone.localdate()
    current_prices = VehiclePriceVersion.objects.filter(
        vehicle_model_id=OuterRef("pk"),
        active=True,
        effective_from__lte=today,
    ).filter(Q(effective_to__isnull=True) | Q(effective_to__gte=today))
    # 中古車專用車型（T-443，開單時打字自動建立、停用）不列在車型主檔，免得停用分頁變雜亂。
    from sales.services.used_vehicle import USED_VEHICLE_BRAND
    models = VehicleModel.objects.filter(active=status == "active").exclude(brand=USED_VEHICLE_BRAND).annotate(
        available_count=Count(
            "vehicleinventory",
            filter=Q(vehicleinventory__status=VehicleInventory.Status.AVAILABLE),
            distinct=True,
        ),
        active_color_count=Count(
            "colors",
            filter=Q(colors__active=True),
            distinct=True,
        ),
        current_suggested_price=Subquery(
            current_prices.order_by("-effective_from", "-id").values(
                "suggested_price"
            )[:1],
            output_field=DecimalField(max_digits=12, decimal_places=0),
        ),
        current_suggested_includes_registration=Subquery(
            current_prices.order_by("-effective_from", "-id").values(
                "suggested_price_includes_registration"
            )[:1],
            output_field=BooleanField(),
        ),
    )
    matched_model_ids = set()
    if keyword:
        match_query = (
            vehicle_brand_search_q(keyword)
            | Q(family__name__icontains=keyword)
            | Q(name__icontains=keyword)
            | Q(model_number__icontains=keyword)
            | Q(factory_model_codes__code__icontains=keyword)
            | Q(model_code__icontains=keyword)
            | Q(colors__name__icontains=keyword)
        )
        if keyword.isdigit() and len(keyword) == 4:
            match_query |= Q(model_year=int(keyword))
        matched = models.filter(match_query).distinct()
        matched_model_ids = set(matched.values_list("pk", flat=True))
        matched_family_ids = list(
            matched.exclude(family_id__isnull=True)
            .values_list("family_id", flat=True)
            .distinct()
        )
        unmatched_family_model_ids = list(
            matched.filter(family_id__isnull=True).values_list("pk", flat=True)
        )
        models = models.filter(
            Q(family_id__in=matched_family_ids)
            | Q(pk__in=unmatched_family_model_ids)
        ).distinct()
    valid_energy_types = {
        value for value, _label in VehicleModel.EnergyType.choices
    }
    if energy_type in valid_energy_types:
        models = models.filter(energy_type=energy_type)
    missing_photo = request.GET.get("missing_photo") == "1"
    if missing_photo:
        models = models.filter(pk__in=VehicleColor.objects.filter(
            active=True, catalog_image="").values("vehicle_model_id"))
    models = list(
        models.select_related("family")
        .prefetch_related("factory_model_codes", Prefetch(
            "colors", queryset=VehicleColor.objects.filter(active=True).order_by("name", "pk"),
            to_attr="enabled_colors",
        ))
        .order_by("brand", "family__name", "name", "-model_year", "model_code")
    )
    _attach_current_reward_summaries(models, today)

    brand_records = {
        brand.name.casefold(): brand
        for brand in VehicleBrand.objects.select_related("parent").all()
    }
    grouped_models = {}
    for model in models:
        model.missing_photo_count = sum(not color.catalog_image for color in model.enabled_colors)
        brand_record = brand_records.get(model.brand.casefold())
        root_brand = (
            brand_record.parent
            if brand_record and brand_record.parent_id
            else brand_record
        )
        root_name = root_brand.name if root_brand else model.brand
        root_key = root_name.casefold()
        group = grouped_models.setdefault(
            root_key,
            {
                "name": root_name,
                "display_order": root_brand.display_order if root_brand else 999,
                "models": [],
                "families": {},
                "child_brands": set(),
                "active_count": 0,
            },
        )
        model.child_brand_label = (
            model.brand if model.brand.casefold() != root_key else ""
        )
        model.brand_display_order = (
            brand_record.display_order if brand_record else 999
        )
        family_name = model.family.name if model.family_id else model.name
        family_key = model.family_id or f"legacy:{model.brand.casefold()}:{family_name.casefold()}"
        family = group["families"].setdefault(
            family_key,
            {
                "key": str(family_key),
                "name": family_name,
                "models": [],
                "child_brand_label": model.child_brand_label,
                "brand_display_order": model.brand_display_order,
            },
        )
        family["models"].append(model)
        if model.child_brand_label:
            group["child_brands"].add(model.child_brand_label)

    vehicle_model_groups = sorted(
        grouped_models.values(),
        key=lambda group: (group["display_order"], group["name"].casefold()),
    )
    filters_applied = bool(keyword or energy_type or missing_photo)
    for group in vehicle_model_groups:
        for family in group["families"].values():
            family["models"].sort(
                key=lambda model: (
                    not model.active,
                    -(model.model_year or 0),
                    model.model_code,
                    model.model_number.casefold(),
                    model.pk,
                )
            )

        def family_power_sort_key(family):
            current_model = family["models"][0]
            is_electric = current_model.energy_type in {
                VehicleModel.EnergyType.ELECTRIC,
                VehicleModel.EnergyType.LIGHT_ELECTRIC,
                VehicleModel.EnergyType.MICRO_ELECTRIC,
            }
            if is_electric:
                energy_rank = 0
                power_value = current_model.motor_power_kw
            elif current_model.energy_type == VehicleModel.EnergyType.GAS:
                energy_rank = 1
                power_value = current_model.displacement_cc
            else:
                energy_rank = 2
                power_value = None
            # 同一主品牌底下：先排主品牌自己的機種，再依子品牌名稱往下排；
            # 每一段內才依能源別與動力大小排列。停用的機種仍排在最後。
            return (
                not any(model.active for model in family["models"]),
                bool(family["child_brand_label"]),
                family["child_brand_label"].casefold(),
                energy_rank,
                power_value is None,
                power_value or 0,
                family["name"].casefold(),
            )

        families = sorted(
            group["families"].values(),
            key=family_power_sort_key,
        )
        group["models"] = []
        inactive_section_started = False
        for family in families:
            family["is_active"] = any(model.active for model in family["models"])
            family["is_first_inactive"] = (
                not family["is_active"] and not inactive_section_started
            )
            if not family["is_active"]:
                inactive_section_started = True
            factory_codes = {
                code.code
                for model in family["models"]
                for code in model.factory_model_codes.all()
                if code.active
            }
            if not factory_codes:
                factory_codes = {
                    model.model_number
                    for model in family["models"]
                    if model.model_number
                }
            family["factory_codes"] = sorted(factory_codes, key=str.casefold)
            family["version_count"] = len(family["models"])
            family["active_count"] = sum(model.active for model in family["models"])
            family["code_count"] = len(family["factory_codes"])
            family["available_count"] = sum(
                model.available_count for model in family["models"]
            )
            family["active_color_count"] = sum(
                model.active_color_count for model in family["models"]
            )
            family["active_year_count"] = len(
                {
                    model.model_year
                    for model in family["models"]
                    if model.active and model.model_year
                }
            )
            family["energy_labels"] = sorted(
                {model.get_energy_type_display() for model in family["models"]},
                key=str.casefold,
            )
            current_prices = sorted(
                {
                    model.current_suggested_price
                    for model in family["models"]
                    if model.current_suggested_price is not None
                }
            )
            family["current_price_low"] = current_prices[0] if current_prices else None
            family["current_price_high"] = current_prices[-1] if current_prices else None
            latest_model = family["models"][0]
            matched_family_models = [
                model
                for model in family["models"]
                if model.pk in matched_model_ids
            ]
            family["display_model"] = (
                matched_family_models[0]
                if keyword and matched_family_models
                else latest_model
            )
            family["display_is_search_match"] = bool(
                keyword and family["display_model"].pk != latest_model.pk
            )
            group["active_count"] += int(bool(family["active_count"]))
            for family_index, model in enumerate(family["models"]):
                model.show_family_cell = family_index == 0
                model.family_rowspan = family["version_count"]
                model.family_display_name = family["name"]
                model.family_version_count = family["version_count"]
                model.family_code_count = family["code_count"]
                model.family_factory_codes = family["factory_codes"]
                group["models"].append(model)
        group["families"] = families
        group["child_brands"] = sorted(
            group["child_brands"], key=str.casefold
        )
        group["total_count"] = len(families)
        group["version_count"] = len(group["models"])

    vehicle_model_count = sum(group["total_count"] for group in vehicle_model_groups)

    status_query = request.GET.copy()
    status_query.pop("page", None)
    status_query.pop("active", None)
    status_urls = {}
    for value in ("active", "inactive"):
        status_query["status"] = value
        status_urls[value] = (
            f"{reverse('vehicle_model_list')}?{status_query.urlencode()}"
        )
    vehicle_model_status_counts = {
        "active": VehicleModel.objects.filter(active=True).count(),
        "inactive": VehicleModel.objects.filter(active=False).exclude(brand=USED_VEHICLE_BRAND).count(),
    }

    return render(
        request,
        "sales/vehicle_model_list.html",
        {
            "vehicle_model_groups": vehicle_model_groups,
            "vehicle_model_count": vehicle_model_count,
            "vehicle_model_version_count": len(models),
            "energy_types": VehicleModel.EnergyType.choices,
            "status_urls": status_urls,
            "vehicle_model_status_counts": vehicle_model_status_counts,
            # 狀態頁籤共用 _status_tabs.html（T-209）。
            "status_tabs": {"status": status, "counts": vehicle_model_status_counts, "urls": status_urls},
            "filters_applied": filters_applied,
            # 沿用建立與批次調整都會寫入，只有機種操作權限才顯示入口。
            "can_model_tools": policy_for(request).route("vehicle_model_copy", "POST"),
            "selected": {
                "q": keyword,
                "energy_type": energy_type,
                "status": status,
                "missing_photo": missing_photo,
            },
            "catalog_photo_missing_count": VehicleColor.objects.filter(
                active=True, vehicle_model__active=True, catalog_image=""
            ).count(),
        },
    )


def _coalesce_vehicle_color_post(post_data, instance):
    if not post_data or not instance:
        return post_data, (), ()
    data = post_data.copy()
    try:
        total_forms = int(data.get("colors-TOTAL_FORMS", 0))
    except (TypeError, ValueError):
        return data, (), ()
    original_names = dict(instance.colors.values_list("pk", "name"))
    grouped = {}
    for index in range(total_forms):
        name = (data.get(f"colors-{index}-name") or "").strip()
        if not name:
            continue
        try:
            color_id = int(data.get(f"colors-{index}-id") or 0) or None
        except (TypeError, ValueError):
            color_id = None
        grouped.setdefault(name.casefold(), []).append(
            {"index": index, "id": color_id, "name": name}
        )

    merged_names = []
    preserved_names = []
    for entries in grouped.values():
        if len(entries) < 2:
            continue
        canonical = next(
            (
                entry
                for entry in entries
                if entry["id"]
                and original_names.get(entry["id"], "").strip().casefold()
                == entry["name"].casefold()
            ),
            entries[0],
        )
        wants_active = any(
            f"colors-{entry['index']}-active" in data
            and f"colors-{entry['index']}-DELETE" not in data
            for entry in entries
        )
        canonical_index = canonical["index"]
        data.pop(f"colors-{canonical_index}-DELETE", None)
        if wants_active:
            data[f"colors-{canonical_index}-active"] = "on"

        for duplicate in entries:
            if duplicate is canonical:
                continue
            duplicate_index = duplicate["index"]
            if duplicate["id"]:
                original_name = original_names.get(duplicate["id"], "").strip()
                data[f"colors-{duplicate_index}-name"] = original_name
                data.pop(f"colors-{duplicate_index}-active", None)
                data.pop(f"colors-{duplicate_index}-DELETE", None)
                if original_name:
                    preserved_names.append(original_name)
            else:
                data[f"colors-{duplicate_index}-DELETE"] = "on"
        merged_names.append(canonical["name"])
    return (
        data,
        tuple(dict.fromkeys(merged_names)),
        tuple(dict.fromkeys(preserved_names)),
    )


def _vehicle_model_form_view(request, instance=None, official=None, base_model=None):
    is_editing = instance is not None
    action = request.POST.get("action", "save_model")
    move_form = (
        VehicleModelFamilyMoveForm(
            request.POST if request.method == "POST" and action == "move_family" else None,
            vehicle_model=instance,
        )
        if is_editing
        else None
    )
    merge_form = (
        VehicleModelVersionMergeForm(
            (
                request.POST
                if request.method == "POST" and action == "merge_version"
                else None
            ),
            vehicle_model=instance,
        )
        if is_editing
        else None
    )
    year_correction_form = (
        VehicleModelYearCorrectionForm(
            request.POST
            if request.method == "POST" and action == "correct_year"
            else None,
            vehicle_model=instance,
        )
        if is_editing
        else None
    )
    if request.method == "POST" and action == "correct_year" and is_editing:
        if year_correction_form.is_valid():
            try:
                corrected_model, original_year = correct_vehicle_model_year(
                    vehicle_model_id=instance.pk,
                    model_year=year_correction_form.cleaned_data["model_year"],
                )
            except ValidationError as exc:
                year_correction_form.add_error(None, exc)
            else:
                original_year_label = original_year or "未設定"
                messages.success(
                    request,
                    f"年份已由 {original_year_label} 修正為 {corrected_model.model_year}。",
                )
                return redirect(
                    f"{reverse('vehicle_model_edit', args=[corrected_model.pk])}#data-correction"
                )
    if request.method == "POST" and action == "merge_version" and is_editing:
        if merge_form.is_valid():
            target_model = merge_form.cleaned_data["target_model"]
            try:
                merged_model = merge_vehicle_model_versions(
                    source_model_id=instance.pk,
                    target_model_id=target_model.pk,
                )
            except ValidationError as exc:
                merge_form.add_error(None, exc)
            else:
                messages.success(
                    request,
                    f"已合併 {merged_model.model_year} 年的重複年式；訂單、庫存、顏色與商務設定均已保留。",
                )
                return redirect(
                    f"{reverse('vehicle_model_edit', args=[merged_model.pk])}#data-correction"
                )
    if request.method == "POST" and action == "move_family" and is_editing:
        if move_form.is_valid():
            try:
                moved_model, source_removed, merged = move_vehicle_model_to_family(
                    vehicle_model_id=instance.pk,
                    target_family_id=move_form.cleaned_data["target_family"].pk,
                )
            except ValidationError as exc:
                move_form.add_error(None, exc)
            else:
                cleanup_note = "，原本空白的錯誤機種也已清除" if source_removed else ""
                action_label = "合併至" if merged else "移至"
                messages.success(
                    request,
                    f"已將 {moved_model.model_year or '待補'} 年式{action_label}「{moved_model.family.name}」；"
                    f"訂單、庫存、顏色與商務設定均已保留{cleanup_note}。",
                )
                return redirect(
                    f"{reverse('vehicle_model_edit', args=[moved_model.pk])}#data-correction"
                )
    if request.method == "POST" and action == "delete_model" and is_editing:
        try:
            delete_unused_vehicle_model(vehicle_model_id=instance.pk)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, "未使用的年式／規格已永久刪除。")
            return redirect("vehicle_model_list")
    model_post = request.POST if request.method == "POST" and action == "save_model" else None
    model_post, merged_color_names, preserved_history_color_names = (
        _coalesce_vehicle_color_post(model_post, instance)
    )
    official_initial, official_colors = (
        official_catalog.model_prefill(official, base_model) if official else (None, [])
    )
    form = VehicleModelMasterForm(model_post, instance=instance, initial=official_initial)
    color_formset = VehicleColorMasterFormSet(
        model_post,
        instance=instance,
        prefix="colors",
        initial=official_colors or None,
    )
    # 新增車型時預設提供一個顏色欄位；編輯時只顯示既有顏色，
    # 需要更多顏色再由使用者按「新增顏色」。
    if is_editing:
        color_formset.extra = 0
    elif official_colors:
        color_formset.extra = len(official_colors)
    used_color_ids = set()
    if is_editing:
        used_color_ids = set(
            instance.colors.filter(
                Q(vehicleinventory__isnull=False) | Q(salesorder__isnull=False)
            )
            .values_list("pk", flat=True)
            .distinct()
        )
    for color_row_form in color_formset.forms:
        color_row_form.is_used = bool(
            color_row_form.instance.pk
            and color_row_form.instance.pk in used_color_ids
        )

    if (
        request.method == "POST"
        and action == "save_model"
        and form.is_valid()
        and color_formset.is_valid()
    ):
        renamed_family = None
        try:
            with transaction.atomic():
                if is_editing and instance.family_id:
                    desired_name = form.cleaned_data["name"]
                    if desired_name != instance.family.name:
                        renamed_family = rename_vehicle_model_family(
                            family_id=instance.family_id,
                            new_name=desired_name,
                        )
                vehicle_model = form.save()
                color_formset.instance = vehicle_model
                color_formset.save()
                if official:
                    _link_official_catalog_model(request, official, vehicle_model, base_model)
        except ValidationError as exc:
            form.add_error("name", exc)
        else:
            if official:
                messages.success(
                    request,
                    f"已從官網建立「{vehicle_model}」（停用、未上架）並完成對應。可先補上車色圖片，"
                    "再到機種與售價設定售價、確認後啟用。",
                )
                return redirect(f"{reverse('official_catalog')}?brand={official.brand}&tab=images")
            if merged_color_names:
                merged = "、".join(merged_color_names)
                preserved = "、".join(preserved_history_color_names)
                detail = f"；原顏色「{preserved}」已保留為停用歷史資料" if preserved else ""
                messages.info(
                    request,
                    f"偵測到同名顏色，已沿用並重新啟用既有的「{merged}」{detail}。",
                )
            if renamed_family:
                family, original_name, version_count = renamed_family
                messages.success(
                    request,
                    f"機種已由「{original_name}」改為「{family.name}」，共更新 {version_count} 個年式；訂單、庫存及商務設定均已保留。",
                )
            else:
                messages.success(
                    request,
                    "年式／規格已儲存，可以在上方分頁繼續設定售價、分期、傭金與成本。",
                )
            return redirect("vehicle_model_edit", pk=vehicle_model.pk)
    return render(
        request,
        "sales/vehicle_model_form.html",
        {
            "form": form,
            "color_formset": color_formset,
            "vehicle_model": instance,
            "is_editing": is_editing,
            "family_version_count": (
                instance.family.versions.count()
                if is_editing and instance.family_id
                else 0
            ),
            "official": official,
            "base_model": base_model,
            "move_form": move_form,
            "merge_form": merge_form,
            "year_correction_form": year_correction_form,
            "has_merge_targets": (
                merge_form.fields["target_model"].queryset.exists()
                if merge_form
                else False
            ),
            "has_move_targets": (
                move_form.fields["target_family"].queryset.exists()
                if move_form
                else False
            ),
            "relation_summary": (
                vehicle_model_relation_summary(instance) if is_editing else {}
            ),
            "delete_blockers": (
                vehicle_model_delete_blockers(instance) if is_editing else []
            ),
            "delete_cascades": (
                vehicle_model_delete_cascades(instance) if is_editing else []
            ),
        },
    )


def _link_official_catalog_model(request, official, vehicle_model, base_model):
    """官網建立的車型一律停用；對應移到新車型，舊年式保留原資料。"""
    if vehicle_model.active:
        vehicle_model.active = False
        vehicle_model.save(update_fields=["active", "updated_at"])
    link = OfficialCatalogModel.objects.select_for_update().get(pk=official.pk)
    expected = base_model.pk if base_model else None
    if link.vehicle_model_id != expected:
        raise ValidationError("官網車型的對應剛被其他人變更，請回到原廠車型比對重新操作。")
    link.vehicle_model, link.linked_by, link.linked_at = vehicle_model, request.user, timezone.now()
    link.acknowledged_data, link.acknowledged_hash, link.ignored_hash = link.data, link.content_hash, ""
    link.save(update_fields=["vehicle_model", "linked_by", "linked_at", "acknowledged_data",
                             "acknowledged_hash", "ignored_hash", "updated_at"])
    UserAccountAuditLog.objects.create(
        actor=request.user, target=request.user, target_username=request.user.username, action="create",
        description=f"從原廠官網建立車型：{link.name} → {vehicle_model}",
        metadata={"official_id": link.pk, "vehicle_model_id": vehicle_model.pk,
                  "base_model_id": base_model.pk if base_model else None},
    )


def _official_catalog_source(request):
    """只有 admin 可從官網帶入；新年式必須以目前對應的年式為基礎。"""
    from sales.access.services import is_root

    raw = request.POST.get("official") or request.GET.get("official") or ""
    if not raw.isdigit() or not is_root(request.user):
        return None, None
    official = OfficialCatalogModel.objects.filter(pk=int(raw)).select_related("vehicle_model__family").first()
    if not official:
        return None, None
    base_raw = request.POST.get("base") or request.GET.get("base") or ""
    if base_raw:
        if not official.vehicle_model_id or base_raw != str(official.vehicle_model_id):
            return None, None
        return official, official.vehicle_model
    if official.vehicle_model_id:
        return None, None
    return official, None


@login_required
def vehicle_model_create(request):
    official, base_model = _official_catalog_source(request)
    if request.method == "POST" and request.POST.get("official") and not official:
        messages.error(request, "官網車型的對應剛被變更或已不存在，資料尚未儲存，請回到原廠車型比對重新操作。")
        return redirect("official_catalog")
    return _vehicle_model_form_view(request, official=official, base_model=base_model)


@login_required
def vehicle_model_edit(request, pk):
    return _vehicle_model_form_view(
        request,
        get_object_or_404(VehicleModel, pk=pk),
    )


def _model_search_query(vehicle_model, **extra):
    """專屬設定頁的搜尋條件（T-286）：用型號帶入本機種；沒有型號時用車名。"""
    from urllib.parse import urlencode

    return urlencode({"q": vehicle_model.model_number or vehicle_model.name, **extra})


@login_required
@require_http_methods(["GET", "HEAD"])
def vehicle_model_settlement_costs(request, model_pk):
    """機種工作區「結算成本」分頁（T-286 改唯讀）：只列本機種的版本；新增、修改、停用在「車輛結算成本」設定。"""
    vehicle_model = get_object_or_404(VehicleModel, pk=model_pk)
    rule_rows = list(vehicle_model.settlement_cost_rules.order_by("-effective_from", "-id"))
    for rule in rule_rows:
        rule.display_status, rule.display_status_label = rule.lifecycle_status
    # 歷史版本分「啟用中／已停用」頁籤（T-209）。
    status = requested_status(request.GET)
    return render(request, "sales/vehicle_model_settlement_costs.html", {
        "vehicle_model": vehicle_model,
        "rules": rule_rows,
        "listed_rules": [rule for rule in rule_rows if rule.active == (status == "active")],
        "status_tabs": status_tabs(request, status, item_status_counts(rule_rows)),
        "cost_list_url": "{}?{}".format(
            reverse("settlement_cost_rule_list"),
            _model_search_query(vehicle_model, **({"status": "inactive"} if status == "inactive" else {})),
        ),
    })


def _registration_rule_status(rule, today):
    if not rule.active:
        return "inactive", "已停用"
    if rule.effective_from > today:
        return "scheduled", "預定生效"
    if rule.effective_to and rule.effective_to < today:
        return "expired", "已失效"
    if rule.applied_years:
        return "active", "今天套用"
    return "superseded", "未被採用"


def _bonus_rule_status(rule, periods, today):
    if not rule.active:
        return "inactive", "已停用"
    if rule.current_period:
        return "active", "統計中"
    if periods and all(period.starts_on > today for period in periods):
        return "scheduled", "尚未開始"
    return "expired", "已結束"


@login_required
@require_http_methods(["GET", "HEAD"])
def vehicle_model_rules(request, model_pk):
    """唯讀：不屬於單一機種、但會套用到本機種的領牌與強制險及車行台數獎金規則。"""
    from sales.access.services import policy_for
    from sales.services.dealer_commission import bonus_rules_for_vehicle_model
    from sales.services.registration_fee import (
        brand_registration_rule_candidates,
        resolve_brand_registration_rule,
    )

    vehicle_model = get_object_or_404(VehicleModel, pk=model_pk)
    policy = policy_for(request)
    today = timezone.localdate()
    can_fees = policy.route("brand_registration_fee_rule_list")
    can_bonuses = policy.route("dealer_volume_bonus_list")
    fee_rules = []
    # 油車未填排氣量時無法比對級距；提示先補規格，不猜測適用規則。
    missing_displacement = (
        vehicle_model.energy_type == VehicleModel.EnergyType.GAS and not vehicle_model.displacement_cc
    )
    if can_fees and not missing_displacement:
        applied = {}
        # 年期依車種：油車一、兩年；微電車一定三年；其他電動類一～三年（與建單可選的年期一致）。
        if vehicle_model.energy_type == VehicleModel.EnergyType.GAS:
            period_options = (1, 2)
        elif vehicle_model.energy_type == VehicleModel.EnergyType.MICRO_ELECTRIC:
            period_options = (3,)
        else:
            period_options = (1, 2, 3)
        for years in period_options:
            rule = resolve_brand_registration_rule(vehicle_model, today, years)
            if rule:
                applied.setdefault(rule.pk, []).append(years)
        fee_rules = list(
            brand_registration_rule_candidates(vehicle_model).order_by(
                "-active", "-effective_from", "-id"
            )
        )
        for rule in fee_rules:
            rule.applied_years = applied.get(rule.pk, [])
            rule.display_status, rule.display_status_label = _registration_rule_status(rule, today)
    bonus_rules = []
    if can_bonuses:
        bonus_rules = list(
            bonus_rules_for_vehicle_model(vehicle_model)
            .select_related("dealer")
            .prefetch_related("brands", "vehicle_models", "periods", "tiers")
            .order_by("-active", "-starts_on", "-id")
        )
        for rule in bonus_rules:
            periods = list(rule.periods.all())
            rule.current_period = next(
                (period for period in periods if period.starts_on <= today <= period.ends_on),
                None,
            )
            rule.display_status, rule.display_status_label = _bonus_rule_status(rule, periods, today)
    return render(request, "sales/vehicle_model_rules.html", {
        "vehicle_model": vehicle_model,
        "today": today,
        "can_fees": can_fees,
        "can_bonuses": can_bonuses,
        "missing_displacement": missing_displacement,
        "fee_rules": fee_rules,
        "fee_rules_applied": any(rule.applied_years for rule in fee_rules),
        "bonus_rules": bonus_rules,
    })


@login_required
def vehicle_model_price_versions(request, model_pk):
    vehicle_model = get_object_or_404(VehicleModel, pk=model_pk)
    versions = vehicle_model.price_versions.order_by("-effective_from", "-id")
    requested_id = request.POST.get("version_id") or request.GET.get("edit")
    editing = (
        get_object_or_404(versions, pk=requested_id) if requested_id else None
    )
    if request.method == "POST" and request.POST.get("action") == "delete":
        if editing.orders.exists():
            messages.error(
                request,
                "此售價版本已被訂單採用，為保留歷史價格不能刪除；請改為停用。",
            )
        else:
            editing.delete()
            messages.success(request, "售價版本已刪除。")
        return redirect("vehicle_model_price_versions", model_pk=vehicle_model.pk)
    prefill_initial, prefill_version = (None, None)
    if request.method != "POST" and not editing:
        prefill_initial, prefill_version = vehicle_model_copy.prefill_initial("price", vehicle_model.pk)
    form = VehiclePriceVersionForm(
        request.POST or None,
        instance=editing or VehiclePriceVersion(vehicle_model=vehicle_model),
        initial=prefill_initial,
    )
    if request.method == "POST" and request.POST.get("action") != "delete" and form.is_valid():
        version = form.save(commit=False)
        version.vehicle_model = vehicle_model
        version.save()
        messages.success(request, f"已{'更新' if editing else '新增'}售價版本。")
        list_url = reverse("vehicle_model_price_versions", kwargs={"model_pk": vehicle_model.pk})
        return redirect(list_url if version.active else f"{list_url}?status=inactive")
    today = timezone.localdate()
    current_version = resolve_vehicle_price_version(vehicle_model.pk, today)
    status = requested_status(request.GET)
    version_rows = list(versions)
    for version in version_rows:
        if not version.active:
            version.display_state = "disabled"
            version.display_state_label = "已停用"
        elif version.effective_from > today:
            version.display_state = "future"
            version.display_state_label = "尚未生效"
        elif version.effective_to and version.effective_to < today:
            version.display_state = "expired"
            version.display_state_label = "已到期"
        elif current_version and version.pk == current_version.pk:
            version.display_state = "current"
            version.display_state_label = "目前採用"
        else:
            version.display_state = "superseded"
            version.display_state_label = "已被新版取代"
    fallback_version = None
    editing_is_current = bool(
        editing and current_version and editing.pk == current_version.pk
    )
    if editing_is_current:
        fallback_version = resolve_vehicle_price_version(
            vehicle_model.pk,
            today,
            exclude_version_id=editing.pk,
        )
    return render(
        request,
        "sales/vehicle_model_price_versions.html",
        {
            "vehicle_model": vehicle_model,
            "versions": version_rows,
            # 歷史版本分「啟用中／已停用」頁籤（T-209）；版面判斷仍看全部版本。
            "listed_versions": [version for version in version_rows if version.active == (status == "active")],
            "status_tabs": status_tabs(request, status, item_status_counts(version_rows)),
            "form": form,
            "editing": editing,
            "current_version": current_version,
            "editing_is_current": editing_is_current,
            "fallback_version": fallback_version,
            "today": today,
            "prefill_version": prefill_version,
        },
    )


def commission_program_url(vehicle_model):
    """專屬頁「車行傭金與銷售獎勵」上本機種那一列（T-286）。"""
    query = _model_search_query(vehicle_model, **({} if vehicle_model.active else {"status": "inactive"}))
    return f"{reverse('dealer_sales_program_list')}?{query}#program-{vehicle_model.pk}"


@login_required
@require_http_methods(["GET", "HEAD"])
def vehicle_model_commission(request, model_pk):
    """機種工作區「傭金與獎勵」（T-286 改唯讀）：基礎傭金在「車行傭金與銷售獎勵」設定，車行獎勵活動在活動頁設定。"""
    from .campaign_views import workspace_reward_campaigns

    vehicle_model = get_object_or_404(VehicleModel, pk=model_pk)
    from_programs = request.GET.get("from") == "programs"
    return render(
        request,
        "sales/vehicle_model_commission.html",
        {
            "vehicle_model": vehicle_model,
            "reward_campaigns": workspace_reward_campaigns(vehicle_model),
            "program_url": commission_program_url(vehicle_model),
            "workspace_back": (
                (reverse("dealer_sales_program_list"), "車行傭金與銷售獎勵")
                if from_programs
                else None
            ),
        },
    )
