"""價格表分發：月份總覽、分配與排序、單筆更新、同步車行（T-405 9-7 從 sales/views.py 原樣搬出）。

_editing_name 其他 view 也在用，留在 sales/views.py。
"""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Max, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .models import PriceListDistributionItem, PriceListDistributionMonth, TaiwanCounty
from .services.price_list_distribution import (
    assignment_user_label,
    copy_previous_assignments,
    ensure_distribution_month,
    full_distribution_address,
    google_maps_directions_url,
    normalize_month,
)
from .views import _editing_name


def _price_distribution_geo_key(item):
    from sales.services.taiwan_address import district_choices

    city_order = {value: index for index, (value, _) in enumerate(TaiwanCounty.choices)}
    district_order = {
        value: index for index, value in enumerate(district_choices(item.city))
    }
    return (
        city_order.get(item.city, len(city_order)),
        district_order.get(item.district, len(district_order)),
        item.dealer_name,
        item.pk,
    )


def _price_distribution_users(distribution):
    assigned_ids = distribution.items.exclude(assigned_to_id=None).values_list(
        "assigned_to_id", flat=True
    )
    return list(
        get_user_model()
        .objects.filter(Q(is_active=True) | Q(pk__in=assigned_ids))
        .distinct()
        .order_by("first_name", "username", "pk")
    )


def _clear_price_distribution_assignment_confirmation(distribution):
    if not distribution.assignment_confirmed_at and not distribution.assignment_confirmed_by:
        return
    distribution.assignment_confirmed_at = None
    distribution.assignment_confirmed_by = ""
    distribution.save(
        update_fields=["assignment_confirmed_at", "assignment_confirmed_by", "updated_at"]
    )


def _normalize_price_distribution_orders(distribution, user_ids=None):
    user_ids = set(user_ids or [])
    if not user_ids:
        user_ids = set(
            distribution.items.exclude(assigned_to_id=None).values_list(
                "assigned_to_id", flat=True
            )
        )
    now = timezone.now()
    changed = []
    for user_id in user_ids:
        items = sorted(
            distribution.items.filter(assigned_to_id=user_id),
            key=lambda item: (
                item.visit_order <= 0,
                item.visit_order if item.visit_order > 0 else 10**9,
                _price_distribution_geo_key(item),
            ),
        )
        for index, item in enumerate(items, start=1):
            if item.visit_order == index:
                continue
            item.visit_order = index
            item.updated_at = now
            changed.append(item)
    if changed:
        PriceListDistributionItem.objects.bulk_update(changed, ["visit_order", "updated_at"])


@login_required
def price_list_distribution(request):
    from sales.services.taiwan_address import district_choices

    requested_month = request.GET.get("month", "").strip()
    try:
        month = normalize_month(requested_month) if requested_month else timezone.localdate().replace(day=1)
    except (TypeError, ValueError):
        month = timezone.localdate().replace(day=1)
    distribution, _ = ensure_distribution_month(month, generated_by="開啟頁面自動補建")

    all_items = distribution.items.select_related("assigned_to")
    items = all_items
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "all")
    city = request.GET.get("city", "").strip()
    district = request.GET.get("district", "").strip()
    users = _price_distribution_users(distribution)
    user_ids = {user.pk for user in users}
    owner = request.GET.get("owner", "").strip()
    if not owner:
        owner = "me" if all_items.filter(assigned_to=request.user).exists() else "all"
    items, owner = _price_distribution_owner_scope(items, owner, request.user, user_ids)
    # 完成進度只跟著負責人篩選（T-237）；搜尋、完成狀態、縣市、行政區不影響進度。
    owner_items = items
    if query:
        items = items.filter(
            Q(dealer_name__icontains=query)
            | Q(address__icontains=query)
            | Q(note__icontains=query)
            | Q(assigned_to_name__icontains=query)
        )
    if status == "completed":
        items = items.filter(completed=True)
    elif status == "pending":
        items = items.filter(completed=False)
    if city:
        items = items.filter(city=city)
    if district:
        items = items.filter(district=district)

    if owner == "all":
        items = sorted(items, key=_price_distribution_geo_key)
    else:
        items = sorted(
            items,
            key=lambda item: (
                item.visit_order <= 0,
                item.visit_order if item.visit_order > 0 else 10**9,
                _price_distribution_geo_key(item),
            ),
        )

    for item in items:
        item.display_address = full_distribution_address(
            city=item.city,
            district=item.district,
            address=item.address,
        )
        item.google_maps_url = google_maps_directions_url(
            dealer_name=item.dealer_name,
            city=item.city,
            district=item.district,
            address=item.address,
        )

    total_count = owner_items.count()
    completed_count = owner_items.filter(completed=True).count()
    month_options = list(PriceListDistributionMonth.objects.order_by("-month"))
    cities = list(
        all_items.exclude(city="").values_list("city", flat=True).distinct().order_by("city")
    )
    districts = list(
        all_items.filter(city=city).exclude(district="").values_list("district", flat=True).distinct().order_by("district")
    ) if city else []
    if city:
        official_district_order = {
            value: index for index, value in enumerate(district_choices(city))
        }
        districts.sort(
            key=lambda value: official_district_order.get(
                value, len(official_district_order)
            )
        )
    return render(
        request,
        "sales/price_list_distribution.html",
        {
            "distribution": distribution,
            "items": items,
            "month_options": month_options,
            "query": query,
            "status": status,
            "selected_owner": owner,
            "owner_users": users,
            "selected_city": city,
            "selected_district": district,
            "cities": cities,
            "districts": districts,
            "total_count": total_count,
            "completed_count": completed_count,
            "pending_count": total_count - completed_count,
            "progress_percent": round(completed_count * 100 / total_count) if total_count else 0,
            "can_sync": distribution.month >= timezone.localdate().replace(day=1),
            "assignment_editable": distribution.month >= timezone.localdate().replace(day=1),
        },
    )


@login_required
@transaction.atomic
def price_list_distribution_assignments(request, pk):
    from sales.services.taiwan_address import district_choices

    distribution = get_object_or_404(PriceListDistributionMonth, pk=pk)
    editable = distribution.month >= timezone.localdate().replace(day=1)
    users = _price_distribution_users(distribution)
    active_users = {user.pk: user for user in users if user.is_active}

    if request.method == "POST":
        if not editable:
            messages.error(request, "歷史月份已保存，不能再修改分工與順序。")
            return redirect(request.get_full_path())

        action = request.POST.get("action", "").strip()
        touched_user_ids = set()
        changed = False

        def build_row_updates(*, excluded_ids=None):
            excluded_ids = excluded_ids or set()
            item_ids = [value for value in request.POST.getlist("item_id") if value.isdigit()]
            selected_items = list(
                distribution.items.select_for_update()
                .filter(pk__in=item_ids)
                .exclude(pk__in=excluded_ids)
            )
            now = timezone.now()
            updated_items = []
            for item in selected_items:
                assignee_value = request.POST.get(f"assignee_{item.pk}", "").strip()
                assignee = active_users.get(int(assignee_value)) if assignee_value.isdigit() else None
                if (
                    assignee_value.isdigit()
                    and not assignee
                    and item.assigned_to_id == int(assignee_value)
                ):
                    assignee = item.assigned_to
                if assignee_value and not assignee:
                    return [], f"{item.dealer_name} 的負責人已停用，請重新選擇。"
                if item.assigned_to_id:
                    touched_user_ids.add(item.assigned_to_id)
                if assignee:
                    touched_user_ids.add(assignee.pk)
                try:
                    requested_order = max(0, int(request.POST.get(f"order_{item.pk}", "0") or 0))
                except (TypeError, ValueError):
                    requested_order = 0
                new_order = requested_order if assignee else 0
                new_name = assignment_user_label(assignee)
                if (
                    item.assigned_to_id == getattr(assignee, "pk", None)
                    and item.assigned_to_name == new_name
                    and item.visit_order == new_order
                ):
                    continue
                item.assigned_to = assignee
                item.assigned_to_name = new_name
                item.visit_order = new_order
                item.updated_at = now
                updated_items.append(item)
            return updated_items, ""

        if action == "assign_selected":
            selected_ids = [
                int(value)
                for value in request.POST.getlist("selected_item_id")
                if value.isdigit()
            ]
            if not selected_ids:
                messages.error(request, "請先勾選要分配的車行。")
                return redirect(request.get_full_path())
            assignee_value = request.POST.get("selected_assignee", "").strip()
            assignee = active_users.get(int(assignee_value)) if assignee_value.isdigit() else None
            if assignee_value and not assignee:
                messages.error(request, "選擇的負責人目前無法使用。")
                return redirect(request.get_full_path())
            row_updates, row_error = build_row_updates(excluded_ids=set(selected_ids))
            if row_error:
                messages.error(request, row_error)
                return redirect(request.get_full_path())
            if row_updates:
                PriceListDistributionItem.objects.bulk_update(
                    row_updates,
                    ["assigned_to", "assigned_to_name", "visit_order", "updated_at"],
                )
                changed = True
            target_by_id = {
                item.pk: item
                for item in distribution.items.select_for_update()
                .filter(pk__in=selected_ids)
            }
            target_items = [target_by_id[item_id] for item_id in selected_ids if item_id in target_by_id]
            next_order = (
                distribution.items.filter(assigned_to=assignee).aggregate(value=Max("visit_order"))["value"]
                or 0
            ) if assignee else 0
            now = timezone.now()
            updated_items = []
            for item in target_items:
                if item.assigned_to_id:
                    touched_user_ids.add(item.assigned_to_id)
                if assignee:
                    touched_user_ids.add(assignee.pk)
                    new_order = item.visit_order
                    if item.assigned_to_id != assignee.pk or item.visit_order <= 0:
                        next_order += 1
                        new_order = next_order
                    new_name = assignment_user_label(assignee)
                else:
                    new_order = 0
                    new_name = ""
                if (
                    item.assigned_to_id == getattr(assignee, "pk", None)
                    and item.assigned_to_name == new_name
                    and item.visit_order == new_order
                ):
                    continue
                item.assigned_to = assignee
                item.assigned_to_name = new_name
                item.visit_order = new_order
                item.updated_at = now
                updated_items.append(item)
            if updated_items:
                PriceListDistributionItem.objects.bulk_update(
                    updated_items,
                    ["assigned_to", "assigned_to_name", "visit_order", "updated_at"],
                )
                changed = True
                messages.success(
                    request,
                    f"已將勾選的 {len(updated_items)} 家車行"
                    f"{'分配給 ' + assignment_user_label(assignee) if assignee else '改為未分配'}"
                    f"{'，並儲存其他調整' if row_updates else ''}。",
                )
            elif not target_items:
                messages.info(request, "勾選的車行已不在本月清單中，請重新整理後再試。")
            elif row_updates:
                messages.success(request, "所選車行的分配未變更，其他排序與個別調整已儲存。")
            else:
                messages.info(request, "勾選的車行已是這項分配，不需要重複儲存。")

        elif action == "save_rows":
            updated_items, row_error = build_row_updates()
            if row_error:
                messages.error(request, row_error)
                return redirect(request.get_full_path())
            if updated_items:
                PriceListDistributionItem.objects.bulk_update(
                    updated_items,
                    ["assigned_to", "assigned_to_name", "visit_order", "updated_at"],
                )
                changed = True
                messages.success(request, f"已儲存 {len(updated_items)} 家車行的排序與個別調整。")
            else:
                messages.info(request, "沒有需要儲存的排序或個別調整。")

        elif action == "copy_previous":
            previous, updated_count = copy_previous_assignments(distribution)
            if previous:
                changed = updated_count > 0
                messages.success(
                    request,
                    f"已沿用 {previous.month:%Y 年 %m 月}分工，共更新 {updated_count} 家車行。",
                )
            else:
                messages.info(request, "目前沒有更早月份可供沿用。")

        elif action == "confirm":
            unassigned_count = distribution.items.filter(assigned_to=None).count()
            if unassigned_count:
                messages.error(request, f"尚有 {unassigned_count} 家車行未分配，完成分工後才能確認。")
            else:
                distribution.assignment_confirmed_at = timezone.now()
                distribution.assignment_confirmed_by = _editing_name(request.user)
                distribution.save(
                    update_fields=["assignment_confirmed_at", "assignment_confirmed_by", "updated_at"]
                )
                messages.success(request, "本月分工已確認，可以開始依各自清單進行分發。")
            return redirect(request.get_full_path())
        else:
            messages.error(request, "無法辨識這次操作，請重新整理後再試。")
            return redirect(request.get_full_path())

        if changed:
            _normalize_price_distribution_orders(distribution, touched_user_ids)
            _clear_price_distribution_assignment_confirmation(distribution)
        return redirect(request.get_full_path())

    query = request.GET.get("q", "").strip()
    owner = request.GET.get("owner", "all").strip()
    city = request.GET.get("city", "").strip()
    district = request.GET.get("district", "").strip()
    items = distribution.items.select_related("assigned_to")
    if query:
        items = items.filter(
            Q(dealer_name__icontains=query)
            | Q(address__icontains=query)
            | Q(assigned_to_name__icontains=query)
        )
    if owner == "unassigned":
        items = items.filter(assigned_to=None)
    elif owner.isdigit() and int(owner) in {user.pk for user in users}:
        items = items.filter(assigned_to_id=int(owner))
    else:
        owner = "all"
    if city:
        items = items.filter(city=city)
    if district:
        items = items.filter(district=district)
    items = list(items)
    if owner == "all":
        items.sort(
            key=lambda item: (
                item.assigned_to_name or "\uffff",
                item.visit_order <= 0,
                item.visit_order if item.visit_order > 0 else 10**9,
                _price_distribution_geo_key(item),
            )
        )
    else:
        items.sort(
            key=lambda item: (
                item.visit_order <= 0,
                item.visit_order if item.visit_order > 0 else 10**9,
                _price_distribution_geo_key(item),
            )
        )

    all_items = distribution.items.all()
    cities = list(
        all_items.exclude(city="").values_list("city", flat=True).distinct().order_by("city")
    )
    districts = list(
        all_items.filter(city=city)
        .exclude(district="")
        .values_list("district", flat=True)
        .distinct()
        .order_by("district")
    ) if city else []
    if city:
        official_order = {value: index for index, value in enumerate(district_choices(city))}
        districts.sort(key=lambda value: official_order.get(value, len(official_order)))
    previous_distribution = (
        PriceListDistributionMonth.objects.filter(month__lt=distribution.month)
        .order_by("-month")
        .first()
    )
    district_options_by_city = {}
    for option_city in cities:
        available = set(
            all_items.filter(city=option_city)
            .exclude(district="")
            .values_list("district", flat=True)
        )
        district_options_by_city[option_city] = [
            value for value in district_choices(option_city) if value in available
        ]
    return render(
        request,
        "sales/price_list_distribution_assignments.html",
        {
            "distribution": distribution,
            "items": items,
            "users": users,
            "editable": editable,
            "previous_distribution": previous_distribution,
            "query": query,
            "selected_owner": owner,
            "selected_city": city,
            "selected_district": district,
            "cities": cities,
            "districts": districts,
            "district_options_by_city": district_options_by_city,
            "unassigned_count": all_items.filter(assigned_to=None).count(),
            "assigned_count": all_items.exclude(assigned_to=None).count(),
            "total_count": all_items.count(),
        },
    )


def _price_distribution_owner_scope(items, owner, user, user_ids):
    """負責人篩選：清單與完成進度共用（T-237）。回傳 (篩選後的項目, 實際採用的負責人值)。"""
    if owner == "me":
        return items.filter(assigned_to=user), owner
    if owner == "unassigned":
        return items.filter(assigned_to=None), owner
    if owner != "all" and owner.isdigit() and int(owner) in user_ids:
        return items.filter(assigned_to_id=int(owner)), owner
    return items, "all"


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def price_list_distribution_item_update(request, pk):
    item = get_object_or_404(
        PriceListDistributionItem.objects.select_for_update().select_related("distribution"),
        pk=pk,
    )
    changed_fields = ["updated_at"]
    if "completed" in request.POST:
        completed = request.POST.get("completed") == "1"
        item.completed = completed
        item.completed_at = timezone.now() if completed else None
        item.completed_by = request.user.get_username() if completed else ""
        changed_fields.extend(["completed", "completed_at", "completed_by"])
    if "note" in request.POST:
        item.note = request.POST.get("note", "").strip()
        changed_fields.append("note")
    item.save(update_fields=changed_fields)
    # 回傳的進度沿用頁面的負責人篩選（T-237）；舊頁面沒帶 owner 時維持全部。
    users = _price_distribution_users(item.distribution)
    scoped, _ = _price_distribution_owner_scope(
        item.distribution.items.all(), request.POST.get("owner", "all").strip(), request.user, {user.pk for user in users},
    )
    total = scoped.count()
    completed_count = scoped.filter(completed=True).count()
    payload = {
        "ok": True,
        "completed": item.completed,
        "note": item.note,
        "completed_at": item.completed_at.isoformat() if item.completed_at else None,
        "completed_by": item.completed_by,
        "total_count": total,
        "completed_count": completed_count,
        "pending_count": total - completed_count,
        "progress_percent": round(completed_count * 100 / total) if total else 0,
    }
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse(payload)
    return redirect(f"{reverse('price_list_distribution')}?month={item.distribution.month:%Y-%m}")


@login_required
@require_http_methods(["POST"])
def price_list_distribution_sync(request, pk):
    distribution = get_object_or_404(PriceListDistributionMonth, pk=pk)
    current_month = timezone.localdate().replace(day=1)
    if distribution.month < current_month:
        messages.error(request, "歷史月份已保存，不能重新同步名單。")
    else:
        ensure_distribution_month(
            distribution.month,
            generated_by=request.user.get_username(),
            sync=True,
        )
        _clear_price_distribution_assignment_confirmation(distribution)
        messages.success(
            request,
            f"已重新同步 {distribution.month:%Y 年 %m 月}分發名單；請重新確認本月分工。",
        )
    return redirect(f"{reverse('price_list_distribution')}?month={distribution.month:%Y-%m}")
