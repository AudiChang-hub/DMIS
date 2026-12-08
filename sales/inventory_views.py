"""庫存車輛的列表、新增、快速進車、編輯、配車優先與歷程照片刪除（T-405 9-6 從 sales/views.py 原樣搬出）。

庫存歷程欄位名稱與寫歷程的 _create_inventory_history 也在這裡，inventory_location_views 從這裡 import。
_editing_name、_schedule_model_file_cleanup 其他 view 也在用，留在 sales/views.py。
"""
import uuid
from pathlib import Path

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from .access.services import is_root
from .inventory_forms import QuickInventoryEntryFormSet, VehicleInventoryForm
from .models import (
    allocation_priority_age_months,
    allocation_priority_cutoff,
    annotate_allocation_priority,
    SalesSource,
    Store,
    VehicleColor,
    VehicleInventory,
    VehicleInventoryHistory,
    VehicleModel,
    VehicleModelFamily,
)
from .services.dealer_regions import region_label, region_order
from .services.home_stores import home_location_stores
from .services.inventory_history import change_rows
from .services.inventory_restore import deletion_review_vehicle_ids, inventory_restore_summary
from .services.vehicle_brands import vehicle_brand_search_q
from .views import _editing_name, _schedule_model_file_cleanup


INVENTORY_HISTORY_FIELDS = {
    "vehicle_model": "車型",
    "color": "車色",
    "engine_number": "引擎號碼",
    "frame_number": "車身號碼",
    "current_dealer": "實際位置",
    "received_on": "進車日期",
    "condition_note": "車況說明",
    "condition_photo": "車況照片",
    "condition_resolution": "處理結果",
    "resale_price": "領牌車再售價",
    "status": "庫存狀態",
    "acquisition": "車輛來源",
    "disposition": "去向",
    "note": "備註",
}


def _inventory_values(vehicle):
    return {
        "acquisition": (
            (vehicle.acquisition_type, vehicle.transfer_source_name),
            vehicle.acquisition_label,
        ),
        "vehicle_model": (vehicle.vehicle_model_id, str(vehicle.vehicle_model)),
        "color": (vehicle.color_id, vehicle.color.label),
        "engine_number": (vehicle.engine_number or "", vehicle.engine_number or "未填寫"),
        "frame_number": (vehicle.frame_number or "", vehicle.frame_number or "未填寫"),
        "current_dealer": (
            vehicle.current_dealer_id or f"store-{vehicle.location_store_id}",  # T-230：本店門市也算位置
            vehicle.actual_location_label,
        ),
        "received_on": (str(vehicle.received_on), str(vehicle.received_on)),
        "condition_note": (vehicle.condition_note, vehicle.condition_note or "未填寫"),
        "condition_photo": (
            vehicle.condition_photo.name if vehicle.condition_photo else "",
            "有照片" if vehicle.condition_photo else "無照片",
        ),
        "condition_resolution": (
            vehicle.condition_resolution,
            vehicle.condition_resolution or "未填寫",
        ),
        "status": (vehicle.status, vehicle.get_status_display()),
        "disposition": (
            (vehicle.disposition, vehicle.disposition_dealer_id, vehicle.disposition_dealer_name,
             str(vehicle.disposition_on or "")),
            " ".join(
                part for part in (
                    vehicle.get_disposition_display() if vehicle.disposition else "未記錄",
                    vehicle.disposition_target_label,
                    str(vehicle.disposition_on or ""),
                ) if part
            ),
        ),
        "note": (vehicle.note, vehicle.note or "未填寫"),
        "resale_price": (
            str(vehicle.resale_price or ""),
            f"{vehicle.resale_price:,.0f}" if vehicle.resale_price is not None else "未設定",
        ),
    }


def _create_inventory_history(
    vehicle,
    *,
    actor_name,
    event_type,
    reason="",
    changes=None,
    from_location_label="",
    to_location_label="",
):
    history = VehicleInventoryHistory(
        vehicle=vehicle,
        event_type=event_type,
        actor_name=actor_name,
        reason=reason,
        changes=changes or {},
        status_snapshot=vehicle.status,
        location_store_snapshot_id=vehicle.location_store_id,
        location_label_snapshot=vehicle.actual_location_label,
        condition_note_snapshot=vehicle.condition_note,
        condition_resolution_snapshot=vehicle.condition_resolution,
        from_location_label=from_location_label,
        to_location_label=to_location_label,
    )
    if vehicle.condition_photo:
        vehicle.condition_photo.open("rb")
        try:
            content = ContentFile(vehicle.condition_photo.read())
        finally:
            vehicle.condition_photo.close()
        suffix = Path(vehicle.condition_photo.name).suffix or ".jpg"
        history.condition_photo_snapshot.save(
            f"{uuid.uuid4().hex}{suffix}", content, save=False
        )
    history.save()
    return history


# T-304：庫存列表 age_min／age_max 最多 100 年；再大 today - timedelta 會超出日期範圍（500），超過就當作沒帶這個條件。
INVENTORY_AGE_MAX_DAYS = 36500


def _query_int(value, upper=None):
    """網址參數的非負整數：只收 ASCII 數字（「²」isdigit 為真但 int 會失敗），超過 upper 也不收；不收回傳 None。"""
    if not (value.isascii() and value.isdigit()):
        return None
    number = int(value)
    return None if upper is not None and number > upper else number


@login_required
def inventory_list(request):
    current_statuses = (
        VehicleInventory.Status.AVAILABLE,
        VehicleInventory.Status.RESERVED,
        VehicleInventory.Status.CONDITION_ISSUE,
    )
    # 已交車的車不列入庫存列表（資料保留供訂單與報表追溯）；分頁參數沿用 history，只收停用車輛。
    # 已售出與已調出（不算庫存但保留進車紀錄）另列「已售出／調出」分頁，可依去向與去向車行查詢。
    historical_statuses = (VehicleInventory.Status.INACTIVE,)
    sold_statuses = (VehicleInventory.Status.SOLD, VehicleInventory.Status.TRANSFERRED_OUT)
    requested_statuses = list(
        dict.fromkeys(value for value in request.GET.getlist("status") if value)
    )
    scope = request.GET.get("scope", "")
    if scope not in {"current", "history", "sold"}:
        scope = "current"
        for candidate, candidate_statuses in (
            ("history", historical_statuses),
            ("sold", sold_statuses),
        ):
            if requested_statuses and all(
                value in candidate_statuses for value in requested_statuses
            ):
                scope = candidate
    scope_statuses = {
        "history": historical_statuses,
        "sold": sold_statuses,
    }.get(scope, current_statuses)

    # 篩選互相連動（使用者 2026-10-13）：每個下拉只列出「其他條件都套用後」還有車的選項並附台數；
    # 已選的選項一律保留，方便取消。所有條件先收集成 Q，最後一次套用。
    filters = {}
    disposition = request.GET.get("disposition", "")
    if disposition in VehicleInventory.Disposition.values:
        filters["disposition"] = Q(disposition=disposition)
    elif disposition == "none":
        filters["disposition"] = Q(disposition="")
    else:
        disposition = ""
    disposition_dealer = request.GET.get("disposition_dealer", "")
    if disposition_dealer.isdigit():
        filters["disposition_dealer"] = Q(disposition_dealer_id=int(disposition_dealer))
    else:
        disposition_dealer = ""
    keyword = request.GET.get("q", "").strip()
    requested_family_ids = list(
        dict.fromkeys(
            int(value)
            for value in request.GET.getlist("vehicle_family")
            if value.isdigit()
        )
    )
    requested_colors = list(
        dict.fromkeys(
            value.strip()
            for value in request.GET.getlist("color")
            if value.strip()
        )
    )
    requested_locations = list(
        dict.fromkeys(value for value in request.GET.getlist("location") if value)
    )
    requested_brands = list(
        dict.fromkeys(value.strip() for value in request.GET.getlist("brand") if value.strip())
    )
    sort = request.GET.get("sort", "received_desc")
    acquisition = request.GET.get("acquisition", "")
    if acquisition in VehicleInventory.AcquisitionType.values:
        filters["acquisition"] = Q(acquisition_type=acquisition)
    else:
        acquisition = ""
    # 庫齡（T-275）：營運總表「庫齡 90 天以上」點進來帶 age_min；只在帶參數時篩選，條件與卡片共用。
    # T-304：貨卡庫齡區間的車型小卡再帶 age_max（含）與 model（單一車型），篩出「該車型＋該區間」那幾台，台數與小卡一致。
    age_min = request.GET.get("age_min", "")
    age_max = request.GET.get("age_max", "")
    age_max = age_max if _query_int(age_max, INVENTORY_AGE_MAX_DAYS) is not None else ""
    if _query_int(age_min, INVENTORY_AGE_MAX_DAYS) is not None and (int(age_min) > 0 or age_max):
        from sales.services.operations_cockpit import aged_stock_cutoff
        age_cutoff = aged_stock_cutoff(timezone.localdate(), int(age_min))
        filters["age"] = Q(received_on__lte=age_cutoff)
    else:
        age_min, age_cutoff = "", None
    age_floor = None
    if age_max:
        if age_min and int(age_max) < int(age_min):
            age_max = ""
        else:
            from sales.services.operations_cockpit import aged_stock_cutoff
            age_floor = aged_stock_cutoff(timezone.localdate(), int(age_max))
            filters["age"] = filters.get("age", Q()) & Q(received_on__gte=age_floor)
    model_filter = request.GET.get("model", "")
    model_filter = VehicleModel.objects.filter(pk=int(model_filter)).first() if _query_int(model_filter) is not None else None
    if model_filter:
        filters["model"] = Q(vehicle_model_id=model_filter.pk)
    selected_statuses = []
    status_values = set()
    for requested_status in requested_statuses:
        if requested_status in scope_statuses:
            selected_statuses.append(requested_status)
            status_values.add(requested_status)
    if status_values:
        filters["status"] = Q(status__in=status_values)

    selected_brands = []
    if requested_brands:
        brand_query = Q()
        for brand in requested_brands:
            brand_query |= Q(vehicle_model__brand__iexact=brand)
            selected_brands.append(brand.casefold())
        filters["brand"] = brand_query

    selected_families = list(VehicleModelFamily.objects.filter(pk__in=requested_family_ids))
    selected_family_keys = {
        (family.brand.strip().casefold(), family.name.strip().casefold())
        for family in selected_families
    }
    if selected_family_keys:
        family_query = Q()
        for brand_key, family_name_key in selected_family_keys:
            family_query |= Q(
                vehicle_model__family__brand__iexact=brand_key,
                vehicle_model__family__name__iexact=family_name_key,
            )
        filters["vehicle_family"] = family_query
    color_rows = list(VehicleColor.objects.values("id", "name").order_by("name", "id"))
    color_groups = {}
    for color_row in color_rows:
        color_name = color_row["name"].strip()
        color_key = color_name.casefold()
        if not color_key:
            continue
        if color_key not in color_groups:
            color_groups[color_key] = {"value": color_name, "label": color_name, "ids": []}
        color_groups[color_key]["ids"].append(color_row["id"])
    selected_colors = []
    selected_color_ids = set()
    for requested_color in requested_colors:
        if requested_color.isdigit():
            legacy_color = next(
                (row for row in color_rows if row["id"] == int(requested_color)),
                None,
            )
            color_key = legacy_color["name"].strip().casefold() if legacy_color else ""
        else:
            color_key = requested_color.casefold()
        selected_color_group = color_groups.get(color_key)
        if selected_color_group:
            selected_colors.append(selected_color_group["value"])
            selected_color_ids.update(selected_color_group["ids"])
    selected_colors = list(dict.fromkeys(selected_colors))
    if selected_color_ids:
        filters["color"] = Q(color_id__in=selected_color_ids)

    selected_locations = []
    selected_dealer_ids = []
    store_selected = "store" in requested_locations
    if store_selected:
        selected_locations.append("store")
    for requested_location in requested_locations:
        dealer_id = requested_location.removeprefix("dealer-")
        if requested_location.startswith("dealer-") and dealer_id.isdigit():
            selected_locations.append(requested_location)
            selected_dealer_ids.append(int(dealer_id))
    selected_dealer_ids = list(dict.fromkeys(selected_dealer_ids))
    # T-230 B：本店門市（馭盛、永湛）各一個選項，依實際存放門市篩選；舊網址的 store＝全部本店照舊。
    home_locations = {f"home-{store.pk}": store for store in home_location_stores()}
    selected_home_ids = []
    for requested_location in requested_locations:
        if requested_location in home_locations:
            selected_locations.append(requested_location)
            selected_home_ids.append(home_locations[requested_location].pk)
    if store_selected or selected_dealer_ids or selected_home_ids:
        location_query = Q(current_dealer__isnull=True) if store_selected else Q()
        if selected_dealer_ids:
            location_query |= Q(current_dealer_id__in=selected_dealer_ids)
        if selected_home_ids:
            location_query |= Q(current_dealer__isnull=True, location_store_id__in=selected_home_ids)
        filters["location"] = location_query
    selected_dealer_id = (
        str(selected_dealer_ids[0]) if selected_dealer_ids else ""
    )
    if keyword:
        matching_statuses = [
            value
            for value, label in VehicleInventory.Status.choices
            if keyword.casefold() in label.casefold()
        ]
        query = (
            Q(engine_number__icontains=keyword)
            | Q(frame_number__icontains=keyword)
            | vehicle_brand_search_q(keyword, "vehicle_model__brand")
            | Q(vehicle_model__name__icontains=keyword)
            | Q(vehicle_model__model_number__icontains=keyword)
            | Q(vehicle_model__factory_model_codes__code__icontains=keyword)
            | Q(color__name__icontains=keyword)
            | Q(color__code__icontains=keyword)
            | Q(current_dealer__name__icontains=keyword)
            | Q(current_dealer__isnull=True, location_store__name__icontains=keyword)
            | Q(condition_note__icontains=keyword)
            | Q(transfer_source_name__icontains=keyword)
            | Q(disposition_dealer__name__icontains=keyword)
            | Q(disposition_dealer_name__icontains=keyword)
            | Q(note__icontains=keyword)
        )
        if matching_statuses:
            query |= Q(status__in=matching_statuses)
        if "本店" in keyword:
            query |= Q(current_dealer__isnull=True)
        # 子查詢避免多對多搜尋產生重複列，也讓各篩選的台數計算不受影響。
        filters["q"] = Q(pk__in=VehicleInventory.objects.filter(query).values("pk"))

    scoped = VehicleInventory.objects.filter(status__in=scope_statuses)

    def narrowed(skip=None):
        rows = scoped
        for key, condition in filters.items():
            if key != skip:
                rows = rows.filter(condition)
        return rows

    def facet(skip, *fields):
        return list(narrowed(skip).order_by().values(*fields).annotate(total=Count("id")))

    vehicles = annotate_allocation_priority(
        narrowed().select_related(
            "vehicle_model", "vehicle_model__family", "color", "current_dealer",
            "disposition_dealer", "location_store",
        )
    )
    sort_options = {
        "received_desc": ("-received_on", "-id"),
        "received_asc": ("received_on", "id"),
        "brand": ("vehicle_model__brand", "vehicle_model__name", "color__name", "-received_on"),
        "model": ("vehicle_model__name", "color__name", "-received_on"),
        "color": ("color__name", "vehicle_model__name", "-received_on"),
        "identifier": ("engine_number", "frame_number", "-received_on"),
        "status": ("status", "-received_on"),
        "location": ("current_dealer__name", "vehicle_model__name"),
        "priority": (
            "-effective_allocation_priority", "missing_manufactured",
            "manufactured_year_month", "received_on", "id",
        ),
    }
    # 表頭排序（T-66）：文字欄可再點一次改成反向（<鍵>_desc），舊網址的排序鍵照常可用。
    for key in ("brand", "model", "color", "identifier", "status", "location"):
        sort_options[f"{key}_desc"] = tuple(
            field[1:] if field.startswith("-") else f"-{field}" for field in sort_options[key]
        )
    if sort not in sort_options:
        sort = "received_desc"
    if sort == "priority":
        vehicles = vehicles.annotate(
            missing_manufactured=Case(
                When(manufactured_year_month="", then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
    vehicles = vehicles.order_by(*sort_options[sort])
    paginator = Paginator(vehicles, 100)
    page = paginator.get_page(request.GET.get("page"))
    # T-402 B-04：進車日期下的「已放 N 天」（只給在庫的車，當下計算）。
    from sales.services.operations_cockpit import stock_age
    page.object_list = list(page.object_list)
    age_today = timezone.localdate()
    for vehicle in page.object_list:
        vehicle.stock_age = stock_age(vehicle, age_today)
    # T-308 B：現有庫存的實際位置直接下拉改。整頁共用一份選項（<template>），每列只放目前位置，
    # 點開時才換成完整選單，車行再多也不會讓每列都帶一整份。沒有操作權限只看文字。
    location_options = None
    if scope == "current":
        from sales.access.services import policy_for
        from sales.services.inventory_location import LocationOptions
        if policy_for(request).route("inventory_location", "POST"):
            location_options = LocationOptions()
            page.object_list = list(page.object_list)
            for vehicle in page.object_list:
                vehicle.location_value = location_options.value_for(vehicle)
                vehicle.location_option_label = location_options.label_for(vehicle)
    # T-310：現有庫存每列可勾選「調出」（離開本店庫存）；有操作權限才輸出勾選框與店名建議。
    transfer_out_names = None
    if scope == "current":
        from sales.access.services import policy_for
        if policy_for(request).route("inventory_transfer_out", "POST"):
            from sales.services.transfer_signoff import name_suggestions
            transfer_out_names = name_suggestions()
    from sales.transfer_signoff_views import pop_transfer_done
    transfer_done = pop_transfer_done(request)
    filter_params = request.GET.copy()
    filter_params.pop("page", None)

    def sort_header(label, first, second=None):
        """表頭排序連結：沒在排的欄先排 first，正在排的欄再點換方向；單向欄再點回預設排序。"""
        if sort == first:
            target, direction = second or "received_desc", "descending" if first.endswith("desc") else "ascending"
        elif second and sort == second:
            target, direction = first, "descending" if second.endswith("desc") else "ascending"
        else:
            target, direction = first, ""
        params = filter_params.copy()
        params["sort"] = target
        return {"label": label, "url": f"?{params.urlencode()}", "direction": direction}

    sort_headers = {
        "received": sort_header("進車日期", "received_desc", "received_asc"),
        "priority": sort_header("優先配車", "priority"),
        "brand": sort_header("品牌", "brand", "brand_desc"),
        "model": sort_header("車型", "model", "model_desc"),
        "color": sort_header("車色", "color", "color_desc"),
        "identifier": sort_header("引擎／車身號碼", "identifier", "identifier_desc"),
        "status": sort_header("狀態", "status", "status_desc"),
        "location": sort_header("實際位置", "location", "location_desc"),
    }
    sort_headers["priority"]["direction"] = "descending" if sort == "priority" else ""
    inventory_counts = VehicleInventory.objects.aggregate(
        current=Count("id", filter=Q(status__in=current_statuses)),
        history=Count("id", filter=Q(status__in=historical_statuses)),
        sold=Count("id", filter=Q(status__in=sold_statuses)),
    )

    # ---- 各篩選的選項：只列其他條件下仍有車的值（附台數），已選的保留 ----
    status_counts = {row["status"]: row["total"] for row in facet("status", "status")}
    status_choices = [
        (value, label, status_counts.get(value, 0))
        for value, label in VehicleInventory.Status.choices
        if value in scope_statuses and (status_counts.get(value) or value in selected_statuses)
    ]
    brand_choices = {}
    for row in facet("brand", "vehicle_model__brand"):
        name = (row["vehicle_model__brand"] or "").strip()
        if name:
            item = brand_choices.setdefault(name.casefold(), {"value": name, "label": name, "count": 0})
            item["count"] += row["total"]
    for brand in requested_brands:
        brand_choices.setdefault(brand.casefold(), {"value": brand, "label": brand, "count": 0})
    brand_choices = sorted(brand_choices.values(), key=lambda item: item["label"].casefold())
    family_counts = {}
    for row in facet("vehicle_family", "vehicle_model__family__brand", "vehicle_model__family__name"):
        key = ((row["vehicle_model__family__brand"] or "").strip().casefold(),
               (row["vehicle_model__family__name"] or "").strip().casefold())
        family_counts[key] = family_counts.get(key, 0) + row["total"]
    vehicle_family_choices = []
    family_choice_keys = set()
    selected_family_choice_ids = []
    for family in VehicleModelFamily.objects.order_by("-active", "brand", "name", "id"):
        choice_key = (family.brand.strip().casefold(), family.name.strip().casefold())
        if choice_key in family_choice_keys or not (family_counts.get(choice_key) or choice_key in selected_family_keys):
            continue
        family_choice_keys.add(choice_key)
        family.filter_count = family_counts.get(choice_key, 0)
        vehicle_family_choices.append(family)
        if choice_key in selected_family_keys:
            selected_family_choice_ids.append(family.pk)
    vehicle_family_choices.sort(key=lambda family: (family.brand.casefold(), family.name.casefold()))
    color_counts = {}
    color_codes = {}
    for row in facet("color", "color__name", "color__code"):
        key = (row["color__name"] or "").strip().casefold()
        color_counts[key] = color_counts.get(key, 0) + row["total"]
        code = (row["color__code"] or "").strip()
        if code:
            color_codes.setdefault(key, set()).add(code)
    selected_color_keys = {value.casefold() for value in selected_colors}
    # 篩選仍以車色名稱合併（T-223），選項文字比照列表顯示「名稱 色碼」（T-229）；
    # 同名車色在不同車型色碼不同時列出這些車的全部色碼。
    color_choices = [
        {
            **group,
            "label": (
                f"{group['label']} {'／'.join(sorted(color_codes[key]))}"
                if key in color_codes else group["label"]
            ),
            "count": color_counts.get(key, 0),
        }
        for key, group in sorted(color_groups.items(), key=lambda item: item[1]["label"])
        if color_counts.get(key) or key in selected_color_keys
    ]
    location_rows = facet("location", "current_dealer_id", "location_store_id")
    store_count = sum(row["total"] for row in location_rows if row["current_dealer_id"] is None)
    location_counts = {}
    store_location_counts = {}
    for row in location_rows:
        if row["current_dealer_id"]:
            location_counts[row["current_dealer_id"]] = location_counts.get(row["current_dealer_id"], 0) + row["total"]
        else:
            store_location_counts[row["location_store_id"]] = store_location_counts.get(row["location_store_id"], 0) + row["total"]
    home_location_choices = [
        {"value": value, "name": store.name, "count": store_location_counts.get(store.pk, 0),
         "selected": store.pk in selected_home_ids}
        for value, store in home_locations.items()
    ]
    # 本店門市以外的本店車（例如沒有門市資料）仍用舊的「本店」選項。
    other_store_count = store_count - sum(item["count"] for item in home_location_choices)
    location_dealers = list(
        SalesSource.objects.filter(Q(pk__in=list(location_counts)) | Q(pk__in=selected_dealer_ids)).order_by("name")
    )
    for dealer in location_dealers:
        dealer.filter_count = location_counts.get(dealer.pk, 0)
        # T-234：可搜尋多選依區域分組（沿用車行聯絡資料的縣市順序）。
        dealer.region_label = region_label(dealer.city)
        dealer.region_order = region_order(dealer.city)
    disposition_counts = {row["disposition"]: row["total"] for row in facet("disposition", "disposition")}
    disposition_choices = [
        (value, label, disposition_counts.get(value, 0))
        for value, label in VehicleInventory.Disposition.choices
        if disposition_counts.get(value) or value == disposition
    ]
    disposition_none_count = disposition_counts.get("", 0)
    disposition_dealer_counts = {
        row["disposition_dealer_id"]: row["total"]
        for row in facet("disposition_dealer", "disposition_dealer_id") if row["disposition_dealer_id"]
    }
    disposition_dealer_ids = list(disposition_dealer_counts) + ([int(disposition_dealer)] if disposition_dealer else [])
    disposition_dealers = list(SalesSource.objects.filter(pk__in=disposition_dealer_ids).order_by("name"))
    for dealer in disposition_dealers:
        dealer.filter_count = disposition_dealer_counts.get(dealer.pk, 0)
    acquisition_counts = {row["acquisition_type"]: row["total"] for row in facet("acquisition", "acquisition_type")}
    acquisition_choices = [
        (value, label, acquisition_counts.get(value, 0))
        for value, label in VehicleInventory.AcquisitionType.choices
        if acquisition_counts.get(value) or value == acquisition
    ]
    return render(
        request,
        "sales/inventory_list.html",
        {
            "vehicles": page.object_list,
            "page_obj": page,
            "location_options": location_options,
            "transfer_out_names": transfer_out_names,
            "transfer_done": transfer_done,
            # 停用分頁標示「刪單待確認」；admin 在停用與已售出／調出分頁可直接改回現有庫存。
            "deletion_review_ids": deletion_review_vehicle_ids() if scope == "history" else set(),
            "can_restore_stock": scope != "current" and is_root(request.user),
            "statuses": status_choices,
            "brands": brand_choices,
            "inventory_counts": inventory_counts,
            "priority_age_months": allocation_priority_age_months(),
            "priority_cutoff": allocation_priority_cutoff(),
            "vehicle_families": vehicle_family_choices,
            "colors": color_choices,
            "dealers": location_dealers,
            "store_count": store_count,
            "home_locations": home_location_choices,
            "other_store_count": other_store_count,
            "disposition_dealers": disposition_dealers,
            "disposition_none_count": disposition_none_count,
            "filter_query": filter_params.urlencode(),
            # T-480：0 台時分「篩選後沒結果」與「這個頁籤真的沒有車」；頁籤、排序、分頁不算篩選。
            "filters_active": any(value for key, value in request.GET.items() if key not in {"scope", "sort", "page"}),
            "sort_headers": sort_headers,
            "selected": {
                "q": keyword,
                "status": selected_statuses[0] if selected_statuses else "",
                "statuses": selected_statuses,
                "vehicle_family": (
                    str(selected_family_choice_ids[0])
                    if selected_family_choice_ids
                    else ""
                ),
                "vehicle_family_ids": selected_family_choice_ids,
                "brands": selected_brands,
                "color": selected_colors[0] if selected_colors else "",
                "colors": selected_colors,
                "location": selected_locations[0] if selected_locations else "",
                "locations": selected_locations,
                "store_selected": store_selected,
                "dealer_ids": selected_dealer_ids,
                "current_dealer": selected_dealer_id,
                "sort": sort,
                "scope": scope,
                "acquisition": acquisition,
                "disposition": disposition,
                "disposition_dealer": disposition_dealer,
                "age_min": age_min,
                "age_cutoff": age_cutoff,
                "age_max": age_max,
                "age_floor": age_floor,
                "model": model_filter,
            },
            "acquisition_choices": acquisition_choices,
            "disposition_choices": disposition_choices,
        },
    )


@login_required
def inventory_create(request):
    if request.method == "POST":
        form = VehicleInventoryForm(request.POST, request.FILES)
        if form.is_valid():
            with transaction.atomic():
                vehicle = form.save()
                _create_inventory_history(
                    vehicle,
                    actor_name=_editing_name(request.user),
                    event_type=VehicleInventoryHistory.EventType.CREATED,
                )
            messages.success(request, f"已建立庫存車輛：{vehicle.identifier}")
            return redirect("inventory_list")
    else:
        form = VehicleInventoryForm()
    return render(
        request,
        "sales/inventory_form.html",
        {
            "form": form,
            "is_editing": False,
            "transfer_source_suggestions": _transfer_source_suggestions(),
        },
    )


def _transfer_source_suggestions():
    """調車來源輸入提示：先前填過的車行名稱與啟用中的車行，去重後排序。"""
    names = set(
        VehicleInventory.objects.exclude(transfer_source_name="")
        .values_list("transfer_source_name", flat=True)
        .distinct()
    )
    names.update(
        SalesSource.objects.filter(
            source_type=SalesSource.SourceType.DEALER, active=True
        ).values_list("name", flat=True)
    )
    return sorted(name.strip() for name in names if name and name.strip())


@login_required
def inventory_quick_create(request):
    formset = QuickInventoryEntryFormSet(
        request.POST or None,
        prefix="vehicles",
    )
    if request.method == "POST" and formset.is_valid():
        store = (
            Store.objects.filter(active=True, code__iexact="HQ").first()
            or Store.objects.filter(active=True).order_by("id").first()
        )
        if not store:
            formset._non_form_errors = formset.error_class(
                ["目前沒有啟用中的存放地點，請先建立本店資料。"]
            )
        else:
            try:
                with transaction.atomic():
                    created = []
                    for form in formset:
                        if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                            continue
                        model = form.cleaned_data["vehicle_model"]
                        identifier = form.cleaned_data["identifier"]
                        vehicle = VehicleInventory(
                            vehicle_model=model,
                            color=form.cleaned_data["color"],
                            ownership_store=store,
                            location_store=store,
                            received_on=form.cleaned_data["received_on"],
                            manufactured_year_month=form.cleaned_data.get(
                                "manufactured_year_month", ""
                            ),
                            condition_note=form.cleaned_data.get("condition_note", ""),
                            acquisition_type=form.cleaned_data["acquisition_type"],
                            transfer_source_name=form.cleaned_data.get("transfer_source_name", ""),
                        )
                        if model.energy_type == VehicleModel.EnergyType.GAS:
                            vehicle.engine_number = identifier
                        else:
                            vehicle.frame_number = identifier
                        vehicle.save()
                        _create_inventory_history(
                            vehicle,
                            actor_name=_editing_name(request.user),
                            event_type=VehicleInventoryHistory.EventType.CREATED,
                        )
                        created.append(vehicle)
            except (IntegrityError, ValidationError):
                formset._non_form_errors = formset.error_class(
                    ["資料在送出期間發生變動，可能已有相同號碼，請檢查標示內容後再試一次。"]
                )
            else:
                messages.success(request, f"已完成快速進車，共建立 {len(created)} 台車輛。")
                return redirect("inventory_list")
    return render(
        request,
        "sales/inventory_quick_form.html",
        {
            "formset": formset,
            "transfer_source_suggestions": _transfer_source_suggestions(),
            "energy_types": {
                str(model.pk): model.energy_type
                for model in VehicleModel.objects.filter(active=True)
            },
        },
    )


def _allocation_priority_label(vehicle):
    if not vehicle.allocation_priority:
        return "關閉"
    return f"開啟（{vehicle.allocation_priority_source_label}）"


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def inventory_allocation_priority(request, pk):
    # 實際位置可為空（LEFT JOIN），PostgreSQL 不允許鎖外部連接的一側，只鎖車輛本身。
    vehicle = get_object_or_404(
        VehicleInventory.objects.select_for_update(of=("self",)).select_related(
            "location_store", "current_dealer"
        ),
        pk=pk,
    )
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
    requested = request.POST.get("priority", "")
    toggleable = vehicle.status in (
        VehicleInventory.Status.AVAILABLE,
        VehicleInventory.Status.RESERVED,
        VehicleInventory.Status.CONDITION_ISSUE,
    )
    error = ""
    if requested not in {"0", "1"}:
        error = "無法更新優先配車，請重新操作。"
    elif not toggleable:
        error = "只有現有庫存可以切換優先配車。"
    elif requested == "0" and vehicle.allocation_priority_auto:
        error = f"出廠超過 {allocation_priority_age_months()} 個月的車一律優先配車，不能關閉。"
    if error:
        if is_ajax:
            return JsonResponse({"ok": False, "message": error}, status=400)
        messages.error(request, error)
    else:
        before_label = _allocation_priority_label(vehicle)
        # 開啟：未滿門檻記為人工（到期後仍為人工）；已滿門檻本來就是優先，不改來源。
        # 關閉（僅未滿門檻）：清除人工設定，到期後由系統自動開啟。
        if requested == "1":
            override = True if not vehicle.allocation_priority_auto else vehicle.allocation_priority_override
        else:
            override = None
        if override != vehicle.allocation_priority_override:
            vehicle.allocation_priority_override = override
            VehicleInventory.objects.filter(pk=vehicle.pk).update(
                allocation_priority_override=override, updated_at=timezone.now()
            )
            after_label = _allocation_priority_label(vehicle)
            _create_inventory_history(
                vehicle,
                actor_name=_editing_name(request.user),
                event_type=VehicleInventoryHistory.EventType.UPDATED,
                reason="切換優先配車",
                changes={
                    "allocation_priority": {
                        "label": "優先配車",
                        "before": before_label,
                        "after": after_label,
                    }
                },
            )
        message = (
            f"{vehicle.identifier} 已開啟優先配車（{vehicle.allocation_priority_source_label}）。"
            if vehicle.allocation_priority
            else f"{vehicle.identifier} 已關閉優先配車。"
        )
        if is_ajax:
            return JsonResponse(
                {
                    "ok": True,
                    "pk": vehicle.pk,
                    "priority": vehicle.allocation_priority,
                    "source": vehicle.allocation_priority_source_label,
                    "locked": vehicle.allocation_priority_auto,
                    "message": message,
                }
            )
        messages.success(request, message)
    next_url = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = reverse("inventory_list")
    return redirect(next_url)


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def inventory_history_photo_delete(request, pk, history_pk):
    """刪除調車歷程裡的當下車況照片（使用者 2026-11-06 選擇開放）：先確認，誰、何時、原檔名記在該筆歷程，清掉實體檔。"""
    history = get_object_or_404(VehicleInventoryHistory.objects.select_for_update(), pk=history_pk, vehicle_id=pk)
    stored_name = history.condition_photo_snapshot.name
    if stored_name:
        history.condition_photo_snapshot = ""
        history.changes = {**(history.changes or {}), "photo_deleted": {
            "by": _editing_name(request.user), "at": timezone.now().isoformat(), "filename": Path(stored_name).name,
        }}
        history.save(update_fields=["condition_photo_snapshot", "changes"])
        _schedule_model_file_cleanup(VehicleInventoryHistory, "condition_photo_snapshot", stored_name)
        messages.success(request, "已刪除這筆歷程的當下車況照片。")
    return redirect("inventory_edit", pk=pk)


@login_required
def inventory_edit(request, pk):
    vehicle = get_object_or_404(
        VehicleInventory.objects.select_related(
            "vehicle_model", "color", "ownership_store", "location_store", "current_dealer"
        ),
        pk=pk,
    )
    if request.method == "POST":
        with transaction.atomic():
            vehicle = VehicleInventory.objects.select_for_update(of=("self",)).select_related(
                "vehicle_model", "color", "location_store", "current_dealer"
            ).get(pk=pk)
            before = _inventory_values(vehicle)
            before_location_id = (vehicle.current_dealer_id, vehicle.location_store_id)
            before_location_label = vehicle.actual_location_label
            form = VehicleInventoryForm(
                request.POST,
                request.FILES,
                instance=vehicle,
            )
            if form.is_valid():
                vehicle = form.save()
                after = _inventory_values(vehicle)
                changes = {
                    field_name: {
                        "label": INVENTORY_HISTORY_FIELDS[field_name],
                        "before": before[field_name][1],
                        "after": after[field_name][1],
                    }
                    for field_name in INVENTORY_HISTORY_FIELDS
                    if before[field_name][0] != after[field_name][0]
                }
                reason = form.cleaned_data.get("change_reason", "").strip()
                if changes or reason:
                    is_transfer = before_location_id != (vehicle.current_dealer_id, vehicle.location_store_id)
                    _create_inventory_history(
                        vehicle,
                        actor_name=_editing_name(request.user),
                        event_type=(
                            VehicleInventoryHistory.EventType.TRANSFERRED
                            if is_transfer
                            else VehicleInventoryHistory.EventType.UPDATED
                        ),
                        reason=reason,
                        changes=changes,
                        from_location_label=(before_location_label if is_transfer else ""),
                        to_location_label=(vehicle.actual_location_label if is_transfer else ""),
                    )
                messages.success(request, f"已更新庫存車輛：{vehicle.identifier}")
                return redirect("inventory_list")
    else:
        form = VehicleInventoryForm(instance=vehicle)
    inventory_history = vehicle.history_entries.select_related(
        "from_location", "to_location", "location_store_snapshot"
    )
    transfer_history = inventory_history.filter(
        event_type=VehicleInventoryHistory.EventType.TRANSFERRED
    )
    inventory_history = list(inventory_history)
    for history in inventory_history:
        history.change_rows = change_rows(history.changes)
    return render(
        request,
        "sales/inventory_form.html",
        {
            "form": form,
            "vehicle": vehicle,
            "is_editing": True,
            "transfer_source_suggestions": _transfer_source_suggestions(),
            "core_fields_locked": form.core_fields_locked,
            "final_fields_locked": form.final_fields_locked,
            "inventory_history": inventory_history,
            "transfer_history": transfer_history,
            "restore": inventory_restore_summary(vehicle, request.user),
            "stock_age": _inventory_stock_age(vehicle),
        },
    )


def _inventory_stock_age(vehicle):
    from sales.services.operations_cockpit import stock_age
    return stock_age(vehicle)
