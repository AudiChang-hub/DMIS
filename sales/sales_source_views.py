"""通路與人員：車行列表（篩選、分區、合作類別）、本店人員、網路平台、年節送禮名單、通路新增／編輯／刪除與狀態切換（T-405 9-8 從 sales/views.py 原樣搬出）。

通用的「主檔快速啟用／停用」master_record_set_active 也管其他主檔，留在 sales/views.py。
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Prefetch, Q, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from .sales_source_forms import (
    SalesSourceBrandPolicyFormSet,
    SalesSourceCooperationForm,
    SalesSourceCooperationProfileForm,
    SalesSourceForm,
    SalesSourcePlatformContactFormSet,
    SalesSourceStaffForm,
)
from .models import (
    SalesSource,
    SalesSourceBrandPolicy,
    SalesSourceCooperationProfile,
    SalesSourcePlatformContact,
    TaiwanCounty,
)
from .services.price_list_distribution import (
    full_distribution_address,
    google_maps_directions_url,
)
from .services.sales_source_deletion import (
    delete_unused_dealer,
    sales_source_delete_blockers,
)


@login_required
def sales_source_list(request):
    from sales.services.taiwan_address import district_choices

    keyword = request.GET.get("q", "").strip()
    status = request.GET.get("status", "active").strip()
    if status not in {"active", "inactive"}:
        status = "active"
    # 合作類別可複選；同時勾選時列出符合任一類別的車行。
    requested_scopes = request.GET.getlist("cooperation_scope") or request.GET.getlist(
        "brand"
    )
    holiday_gift = request.GET.get("holiday_gift", "")
    line_group = request.GET.get("line_group", "").strip()
    relationship_type = request.GET.get("relationship_type", "").strip()
    city = request.GET.get("city", "").strip()
    district = request.GET.get("district", "").strip()
    sources = SalesSource.objects.filter(
        source_type=SalesSource.SourceType.DEALER
    ).select_related("category").order_by(
        "source_type", "category__name", "name", "id"
    )
    sources = sources.filter(active=status == "active")
    if status == "inactive":
        # 停用車行只作為歷史資料收納，不再依 LINE 群組狀態區分或篩選。
        line_group = ""
    if keyword:
        keyword_filter = (
            Q(name__icontains=keyword)
            | Q(address__icontains=keyword)
            | Q(city__icontains=keyword)
            | Q(district__icontains=keyword)
            | Q(responsible_person__icontains=keyword)
            | Q(phone__icontains=keyword)
            | Q(phone_secondary__icontains=keyword)
            | Q(mobile__icontains=keyword)
            | Q(other_contact__icontains=keyword)
            | Q(note__icontains=keyword)
            | Q(category__name__icontains=keyword)
            | Q(cooperation_profiles__note__icontains=keyword)
        )
        for relationship_value, relationship_label in (
            SalesSourceCooperationProfile.RelationshipType.choices
        ):
            if keyword in relationship_label:
                keyword_filter |= Q(
                    cooperation_profiles__relationship_type=relationship_value
                )
        if any(keyword in label for label in ("年節送禮", "送禮", "月餅")):
            keyword_filter |= Q(holiday_gift=True)
        if "line" in keyword.casefold() or "群組" in keyword:
            keyword_filter |= Q(has_line_group=True)
        sources = sources.filter(keyword_filter).distinct()
    valid_scopes = {
        value for value, _ in SalesSourceBrandPolicy.CooperationScope.choices
    }
    cooperation_scopes = [
        scope
        for scope in dict.fromkeys(value.strip() for value in requested_scopes)
        if scope in valid_scopes
    ]
    if cooperation_scopes:
        today = timezone.localdate()
        scope_annotations = {}
        scope_filter = Q()
        for scope in cooperation_scopes:
            selected_profile = SalesSourceCooperationProfile.objects.filter(
                source_id=OuterRef("pk"), cooperation_scope=scope
            )
            latest_scope_state = (
                SalesSourceBrandPolicy.objects.filter(
                    source_id=OuterRef("pk"),
                    cooperation_scope=scope,
                    effective_from__lte=today,
                )
                .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=today))
                .order_by("-effective_from", "-pk")
                .values("cooperates")[:1]
            )
            scope_annotations.update(
                {
                    f"scope_{scope}_profile_exists": Exists(selected_profile),
                    f"scope_{scope}_profile_cooperates": Exists(
                        selected_profile.filter(cooperates=True)
                    ),
                    f"scope_{scope}_policy_cooperates": Subquery(latest_scope_state),
                }
            )
            scope_filter |= Q(**{f"scope_{scope}_profile_cooperates": True}) | Q(
                **{
                    f"scope_{scope}_profile_exists": False,
                    f"scope_{scope}_policy_cooperates": True,
                }
            )
        sources = sources.annotate(**scope_annotations).filter(scope_filter)
    valid_relationship_types = {
        value for value, _ in SalesSourceCooperationProfile.RelationshipType.choices
    }
    if relationship_type in valid_relationship_types:
        sources = sources.filter(
            cooperation_profiles__cooperates=True,
            cooperation_profiles__relationship_type=relationship_type,
        )
    if holiday_gift in {"yes", "no"}:
        sources = sources.filter(
            source_type=SalesSource.SourceType.DEALER,
            holiday_gift=holiday_gift == "yes",
        )
    if line_group == "yes":
        sources = sources.filter(
            source_type=SalesSource.SourceType.DEALER,
            has_line_group=True,
        )
    elif line_group == "no":
        sources = sources.filter(
            source_type=SalesSource.SourceType.DEALER,
            has_line_group=False,
        )
    region_count_queryset = sources.filter(
        source_type=SalesSource.SourceType.DEALER
    )
    region_counts = {
        row["city"] or "__unassigned__": row["total"]
        for row in region_count_queryset.values("city").annotate(total=Count("id"))
    }
    valid_cities = {value for value, _ in TaiwanCounty.choices}
    district_filters_by_city = {}
    for row in (
        region_count_queryset.exclude(city="")
        .values("city", "district")
        .annotate(total=Count("id"))
        .order_by("city", "district")
    ):
        if row["city"] not in valid_cities:
            continue
        district_filters_by_city.setdefault(row["city"], []).append(
            {
                "value": row["district"] or "__unassigned__",
                "label": row["district"] or "行政區待補",
                "count": row["total"],
            }
        )
    for district_city, options in district_filters_by_city.items():
        official_district_order = {
            value: index
            for index, value in enumerate(district_choices(district_city))
        }
        options.sort(
            key=lambda option: official_district_order.get(
                option["value"], len(official_district_order)
            )
        )
    if city == "__unassigned__":
        sources = sources.filter(
            source_type=SalesSource.SourceType.DEALER,
            city="",
        )
    elif city in valid_cities:
        sources = sources.filter(
            source_type=SalesSource.SourceType.DEALER,
            city=city,
        )
    else:
        city = ""
    available_district_filters = []
    if city and city != "__unassigned__":
        available_district_filters = district_filters_by_city.get(city, [])
        if district == "__unassigned__":
            sources = sources.filter(district="")
        elif district in district_choices(city):
            sources = sources.filter(district=district)
        else:
            district = ""
    else:
        district = ""
    today = timezone.localdate()
    current_policy_queryset = SalesSourceBrandPolicy.objects.filter(
        cooperation_scope__in=valid_scopes,
        effective_from__lte=today,
    ).filter(
        Q(effective_to__isnull=True) | Q(effective_to__gte=today)
    ).order_by("cooperation_scope", "-effective_from", "-pk")
    page = Paginator(sources.distinct().prefetch_related(
        Prefetch(
            "brand_policies",
            queryset=current_policy_queryset,
            to_attr="current_cooperation_policies",
        ),
        Prefetch(
            "cooperation_profiles",
            queryset=SalesSourceCooperationProfile.objects.order_by(
                "cooperation_scope"
            ),
            to_attr="current_cooperation_profiles",
        ),
    ), 500).get_page(
        request.GET.get("page")
    )
    for item in page.object_list:
        item.cooperation_overview = _sales_source_brand_overview(
            item,
            policies=item.current_cooperation_policies,
            profiles=item.current_cooperation_profiles,
        )
        item.list_type_label = _sales_source_list_type_label(
            item,
            item.cooperation_overview,
        )
        item.line_group_marker = _sales_source_line_group_marker(
            item,
            item.cooperation_overview,
        )
        item.display_address = full_distribution_address(
            city=item.city,
            district=item.district,
            address=item.address,
        )
        item.google_maps_url = google_maps_directions_url(
            dealer_name=item.name,
            city=item.city,
            district=item.district,
            address=item.address,
        )
    city_order = {value: index for index, (value, _) in enumerate(TaiwanCounty.choices)}
    section_configs = (
        (
            ("inactive", "已停用車行", "歷史資料統一收納，不再依 LINE 群組區分"),
        )
        if status == "inactive"
        else (
            ("with_group", "有 LINE 群組", "已建立日常聯繫群組的車行"),
            ("without_group", "無 LINE 群組", "目前沒有 LINE 群組的車行"),
        )
    )
    dealer_buckets = {key: {} for key, _, _ in section_configs}
    for item in page.object_list:
        line_group_key = (
            "inactive"
            if status == "inactive"
            else ("with_group" if item.has_line_group else "without_group")
        )
        city_key = item.city or "__unassigned__"
        district_key = item.district or "__unassigned__"
        dealer_buckets[line_group_key].setdefault(city_key, {}).setdefault(
            district_key, []
        ).append(item)
    line_group_sections = []
    for line_group_key, section_label, section_description in section_configs:
        city_buckets = dealer_buckets[line_group_key]
        region_groups = []
        for city_key, district_bucket in sorted(
            city_buckets.items(),
            key=lambda entry: city_order.get(entry[0], len(city_order)),
        ):
            official_district_order = {
                value: index for index, value in enumerate(district_choices(city_key))
            }
            district_groups = [
                {
                    "value": district_key,
                    "label": (
                        "行政區待補"
                        if district_key == "__unassigned__"
                        else district_key
                    ),
                    "sources": items,
                    "count": len(items),
                }
                for district_key, items in sorted(
                    district_bucket.items(),
                    key=lambda entry: official_district_order.get(
                        entry[0], len(official_district_order)
                    ),
                )
            ]
            region_groups.append(
                {
                    "value": city_key,
                    "storage_key": f"{line_group_key}:{city_key}",
                    "label": "地區待補" if city_key == "__unassigned__" else city_key,
                    "district_groups": district_groups,
                    "count": sum(group["count"] for group in district_groups),
                    "open": bool(keyword or city or district or len(city_buckets) == 1),
                }
            )
        line_group_sections.append(
            {
                "key": line_group_key,
                "label": section_label,
                "description": section_description,
                "count": sum(group["count"] for group in region_groups),
                "region_groups": region_groups,
            }
        )
    city_filters = [
        {"value": value, "label": label, "count": region_counts.get(value, 0)}
        for value, label in TaiwanCounty.choices
        if region_counts.get(value, 0)
    ]
    if region_counts.get("__unassigned__"):
        city_filters.append(
            {"value": "__unassigned__", "label": "地區待補", "count": region_counts["__unassigned__"]}
        )
    status_query = request.GET.copy()
    status_query.pop("page", None)
    status_query.pop("category", None)
    if status == "inactive":
        status_query.pop("line_group", None)
    status_query["status"] = "active"
    active_status_url = f"{reverse('sales_source_list')}?{status_query.urlencode()}"
    status_query["status"] = "inactive"
    inactive_status_url = f"{reverse('sales_source_list')}?{status_query.urlencode()}"
    source_status_counts = {
        "active": SalesSource.objects.filter(source_type=SalesSource.SourceType.DEALER, active=True).count(),
        "inactive": SalesSource.objects.filter(source_type=SalesSource.SourceType.DEALER, active=False).count(),
    }
    status_urls = {"active": active_status_url, "inactive": inactive_status_url}
    return render(
        request,
        "sales/sales_source_list.html",
        {
            "page_obj": page,
            "sources": page.object_list,
            "line_group_sections": line_group_sections,
            "city_filters": city_filters,
            "district_filters": available_district_filters,
            "district_filters_by_city": district_filters_by_city,
            "cooperation_scopes": SalesSourceBrandPolicy.CooperationScope.choices,
            "relationship_types": SalesSourceCooperationProfile.RelationshipType.choices,
            "holiday_gift_count": SalesSource.objects.filter(
                source_type=SalesSource.SourceType.DEALER,
                holiday_gift=True,
                active=True,
            ).count(),
            "source_status_counts": source_status_counts,
            "status_urls": status_urls,
            # 狀態頁籤共用 _status_tabs.html（T-210）。
            "status_tabs": {"status": status, "counts": source_status_counts, "urls": status_urls},
            "selected": {
                "q": keyword,
                "status": status,
                "cooperation_scopes": cooperation_scopes,
                "holiday_gift": holiday_gift,
                "line_group": line_group,
                "relationship_type": relationship_type,
                "city": city,
                "district": district,
            },
            "has_active_filters": any(
                (
                    keyword,
                    cooperation_scopes,
                    holiday_gift,
                    line_group,
                    relationship_type,
                    city,
                    district,
                )
            ),
        },
    )


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def sales_source_set_active(request, pk):
    source = get_object_or_404(
        SalesSource,
        pk=pk,
        source_type=SalesSource.SourceType.DEALER,
    )
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
    requested_state = request.POST.get("active", "")
    if requested_state not in {"0", "1"}:
        if is_ajax:
            return JsonResponse(
                {"ok": False, "message": "無法更新車行狀態，請重新操作。"},
                status=400,
            )
        messages.error(request, "無法更新車行狀態，請重新操作。")
    else:
        active = requested_state == "1"
        if source.active != active:
            source.active = active
            source.save(update_fields=["active", "updated_at"])
        success_message = (
            f"{source.name} 已啟用，已移至啟用中車行。"
            if active
            else f"{source.name} 已停用，已移至已停用車行。"
        )
        if is_ajax:
            status_totals = SalesSource.objects.filter(
                source_type=SalesSource.SourceType.DEALER
            ).aggregate(
                active_count=Count("id", filter=Q(active=True)),
                inactive_count=Count("id", filter=Q(active=False)),
            )
            return JsonResponse(
                {
                    "ok": True,
                    "active": active,
                    "status_counts": {
                        "active": status_totals["active_count"],
                        "inactive": status_totals["inactive_count"],
                    },
                    "message": success_message,
                }
            )
        messages.success(request, success_message)

    next_url = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = reverse("sales_source_list")
    return redirect(next_url)


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def sales_source_set_holiday_gift(request, pk):
    source = get_object_or_404(
        SalesSource,
        pk=pk,
        source_type=SalesSource.SourceType.DEALER,
    )
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
    requested_state = request.POST.get("holiday_gift", "")
    if requested_state not in {"0", "1"}:
        if is_ajax:
            return JsonResponse(
                {"ok": False, "message": "無法更新年節送禮名單，請重新操作。"},
                status=400,
            )
        messages.error(request, "無法更新年節送禮名單，請重新操作。")
    else:
        holiday_gift = requested_state == "1"
        if source.holiday_gift != holiday_gift:
            source.holiday_gift = holiday_gift
            source.save(update_fields=["holiday_gift", "updated_at"])
        success_message = (
            f"{source.name} 已列入年節送禮名單。"
            if holiday_gift
            else f"{source.name} 已移出年節送禮名單。"
        )
        if is_ajax:
            return JsonResponse(
                {
                    "ok": True,
                    "holiday_gift": holiday_gift,
                    "message": success_message,
                }
            )
        messages.success(request, success_message)

    next_url = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = reverse("sales_source_list")
    return redirect(next_url)


def _sales_source_simple_list(request, source_type, *, title, description, route_name, extra=None):
    keyword = request.GET.get("q", "").strip()
    status = request.GET.get("status", "active").strip()
    if status not in {"active", "inactive"}:
        status = "active"
    sources = SalesSource.objects.filter(
        source_type=source_type,
        active=status == "active",
    ).select_related("category").prefetch_related("platform_contacts").order_by("name", "id")
    if keyword:
        sources = sources.filter(
            Q(name__icontains=keyword)
            | Q(responsible_person__icontains=keyword)
            | Q(phone__icontains=keyword)
            | Q(phone_secondary__icontains=keyword)
            | Q(mobile__icontains=keyword)
            | Q(other_contact__icontains=keyword)
            | Q(address__icontains=keyword)
            | Q(note__icontains=keyword)
            | Q(platform_contacts__contact_person__icontains=keyword)
            | Q(platform_contacts__phone__icontains=keyword)
            | Q(platform_contacts__extension__icontains=keyword)
            | Q(platform_contacts__mobile__icontains=keyword)
            | Q(platform_contacts__email__icontains=keyword)
            | Q(platform_contacts__note__icontains=keyword)
        ).distinct()
    page = Paginator(sources, 100).get_page(request.GET.get("page"))
    status_query = request.GET.copy()
    status_query.pop("page", None)
    status_urls = {}
    for value in ("active", "inactive"):
        status_query["status"] = value
        status_urls[value] = f"{reverse(route_name)}?{status_query.urlencode()}"
    source_status_counts = {
        "active": SalesSource.objects.filter(source_type=source_type, active=True).count(),
        "inactive": SalesSource.objects.filter(source_type=source_type, active=False).count(),
    }
    return render(
        request,
        "sales/sales_source_simple_list.html",
        {
            "page_obj": page,
            "sources": page.object_list,
            "page_title": title,
            "page_description": description,
            "route_name": route_name,
            "create_kind": source_type,
            "selected": {"q": keyword, "status": status},
            "status_urls": status_urls,
            "source_status_counts": source_status_counts,
            # 狀態頁籤共用 _status_tabs.html（T-210）。
            "status_tabs": {"status": status, "counts": source_status_counts, "urls": status_urls},
            "is_platform_list": source_type == SalesSource.SourceType.PLATFORM,
            "is_staff_list": source_type == SalesSource.SourceType.STORE,
            **(extra or {}),
        },
    )


@login_required
def sales_source_staff_list(request):
    return _sales_source_simple_list(
        request,
        SalesSource.SourceType.STORE,
        title="本店人員",
        description="管理本店銷售與作業人員、所在店及每筆傭金；不混入車行或網路平台。",
        route_name="sales_source_staff_list",
        extra=_staff_performance_context(request),
    )


def _staff_performance_context(request):
    """T-402 C-03：每月業績與傭金（唯讀）；查看權限比照「車行傭金／獎金給付」，沒有權限就整塊不出現。"""
    from sales.access.services import policy_for
    from sales.services import staff_performance
    policy = policy_for(request)
    if not policy.screen("dealer_payouts"):
        return {}
    month = staff_performance.parse_month(request.GET.get("month"))
    performance = staff_performance.monthly(month, link_orders=policy.route("order_list"))
    months = staff_performance.month_choices()
    if performance["value"] not in dict(months):
        months.append((performance["value"], performance["label"]))
    return {"staff_performance": performance, "staff_performance_months": months}


@login_required
def sales_source_platform_list(request):
    return _sales_source_simple_list(
        request,
        SalesSource.SourceType.PLATFORM,
        title="網路平台",
        description="管理網路銷售平台與聯絡資料；不混入車行或本店人員。",
        route_name="sales_source_platform_list",
    )

@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def sales_source_holiday_gift_manage(request):
    dealers = SalesSource.objects.filter(
        source_type=SalesSource.SourceType.DEALER
    ).order_by("-holiday_gift", "name", "id")

    if request.method == "POST":
        raw_ids = request.POST.getlist("source_ids")
        try:
            selected_ids = {int(raw_id) for raw_id in raw_ids}
        except (TypeError, ValueError):
            messages.error(request, "名單未更新：送出的車行資料格式不正確，請重新操作。")
            return redirect("sales_source_holiday_gift_manage")

        valid_ids = set(
            SalesSource.objects.filter(
                source_type=SalesSource.SourceType.DEALER,
                pk__in=selected_ids,
            ).values_list("pk", flat=True)
        )
        if valid_ids != selected_ids:
            messages.error(request, "名單未更新：其中包含不存在或不適用的車行。")
            return redirect("sales_source_holiday_gift_manage")

        changed_at = timezone.now()
        SalesSource.objects.filter(
            source_type=SalesSource.SourceType.DEALER,
            holiday_gift=True,
        ).exclude(pk__in=selected_ids).update(
            holiday_gift=False,
            updated_at=changed_at,
        )
        SalesSource.objects.filter(
            source_type=SalesSource.SourceType.DEALER,
            holiday_gift=False,
            pk__in=selected_ids,
        ).update(
            holiday_gift=True,
            updated_at=changed_at,
        )
        messages.success(request, f"年節送禮名單已更新，目前共 {len(selected_ids)} 家。")
        return redirect(f"{reverse('sales_source_list')}?holiday_gift=yes")

    dealer_rows = list(dealers)
    return render(
        request,
        "sales/sales_source_holiday_gift_manage.html",
        {
            "dealers": dealer_rows,
            "dealer_count": len(dealer_rows),
            "holiday_gift_count": sum(dealer.holiday_gift for dealer in dealer_rows),
        },
    )


@login_required
@transaction.atomic
def sales_source_form(request, pk=None):
    from sales.services.taiwan_address import TAIWAN_DISTRICTS

    source = get_object_or_404(SalesSource, pk=pk) if pk else SalesSource()
    post_data = request.POST or None
    brand_overview = _sales_source_brand_overview(source)
    requested_kind = request.GET.get("kind", "").strip()
    # 通路類別由系統依來源類型自動帶入；類型取自既有資料或進入的清單。
    if source.pk:
        form_source_type = source.source_type
    elif requested_kind in {value for value, _ in SalesSource.SourceType.choices}:
        form_source_type = requested_kind
    else:
        form_source_type = SalesSource.SourceType.DEALER
    if form_source_type == SalesSource.SourceType.STORE:
        form = SalesSourceStaffForm(post_data, instance=source)
    else:
        form = SalesSourceForm(
            post_data,
            instance=source,
            source_type=form_source_type,
        )
    cooperation_sections = _sales_source_cooperation_sections(
        source, post_data=post_data, brand_overview=brand_overview
    )
    scoped_policies = (
        source.brand_policies.filter(
            cooperation_scope__in=SalesSourceCooperationForm.FIELD_BY_SCOPE
        )
        if source.pk
        else SalesSourceBrandPolicy.objects.none()
    )
    policy_formset = SalesSourceBrandPolicyFormSet(
        post_data,
        instance=source,
        prefix="policies",
        queryset=scoped_policies,
    )
    platform_contact_formset = SalesSourcePlatformContactFormSet(
        post_data if form_source_type == SalesSource.SourceType.PLATFORM else None,
        instance=source,
        prefix="platform_contacts",
        queryset=(
            source.platform_contacts.all()
            if source.pk
            else SalesSourcePlatformContact.objects.none()
        ),
    )
    form_valid = form.is_valid() if request.method == "POST" else False
    is_dealer = form_valid and form_source_type == SalesSource.SourceType.DEALER
    cooperation_valid = all(
        section["form"].is_valid() for section in cooperation_sections
    ) if request.method == "POST" and is_dealer else True
    policy_valid = (
        policy_formset.is_valid()
        if request.method == "POST" and is_dealer
        else True
    )
    platform_contact_valid = (
        platform_contact_formset.is_valid()
        if request.method == "POST" and form_valid
        and form_source_type == SalesSource.SourceType.PLATFORM
        else True
    )
    if (
        request.method == "POST"
        and form_valid
        and cooperation_valid
        and policy_valid
        and platform_contact_valid
    ):
        source = form.save()
        policy_formset.instance = source
        policy_formset.save()
        if source.source_type == SalesSource.SourceType.PLATFORM:
            platform_contact_formset.instance = source
            platform_contact_formset.save()
        desired_states = {}
        if source.source_type == SalesSource.SourceType.DEALER:
            for section in cooperation_sections:
                profile = section["form"].save(commit=False)
                profile.source = source
                profile.cooperation_scope = section["scope"]
                profile.save()
                desired_states[section["scope"]] = profile.cooperates
            _sync_sales_source_cooperation_scopes(source, desired_states)
        messages.success(
            request,
            f"已儲存{source.category.name if source.category_id else source.get_source_type_display()}：{source.name}。",
        )
        destination = {
            SalesSource.SourceType.DEALER: "sales_source_list",
            SalesSource.SourceType.STORE: "sales_source_staff_list",
            SalesSource.SourceType.PLATFORM: "sales_source_platform_list",
        }.get(source.source_type, "sales_source_list")
        return redirect(destination)
    context_kind = form_source_type
    form_context = {
        SalesSource.SourceType.DEALER: {
            "label": "車行",
            "list_route": "sales_source_list",
        },
        SalesSource.SourceType.STORE: {
            "label": "本店人員",
            "list_route": "sales_source_staff_list",
        },
        SalesSource.SourceType.PLATFORM: {
            "label": "網路平台",
            "list_route": "sales_source_platform_list",
        },
    }.get(
        context_kind,
        {"label": "通路資料", "list_route": "data_maintenance"},
    )
    return render(
        request,
        "sales/sales_source_form.html",
        {
            "form": form,
            "cooperation_sections": cooperation_sections,
            "policy_formset": policy_formset,
            "platform_contact_formset": platform_contact_formset,
            "source": source if source.pk else None,
            "brand_overview": brand_overview,
            "district_options_by_city": TAIWAN_DISTRICTS,
            "source_context_label": form_context["label"],
            "source_context_kind": context_kind,
            "source_list_url": reverse(form_context["list_route"]),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def sales_source_delete(request, pk):
    source = get_object_or_404(
        SalesSource,
        pk=pk,
        source_type=SalesSource.SourceType.DEALER,
    )
    blockers = sales_source_delete_blockers(source)

    if request.method == "POST":
        confirmation_name = request.POST.get("confirm_name", "").strip()
        if blockers:
            messages.error(
                request,
                "此車行已有營運資料，只能停用，不能永久刪除。",
            )
        elif confirmation_name != source.name:
            messages.error(request, "車行名稱不一致，未執行永久刪除。")
        else:
            try:
                deleted_name = delete_unused_dealer(source_id=source.pk)
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
                source.refresh_from_db()
                blockers = sales_source_delete_blockers(source)
            else:
                messages.success(request, f"已永久刪除誤建車行：{deleted_name}。")
                return redirect("sales_source_list")

    return render(
        request,
        "sales/sales_source_confirm_delete.html",
        {
            "source": source,
            "blockers": blockers,
            "can_delete": not blockers,
        },
    )


def _sales_source_cooperation_sections(source, post_data=None, brand_overview=None):
    profiles = {
        profile.cooperation_scope: profile
        for profile in (
            source.cooperation_profiles.all() if source.pk else []
        )
    }
    brand_overview = brand_overview or _sales_source_brand_overview(source)
    sections = []
    for scope, label in SalesSourceBrandPolicy.CooperationScope.choices:
        profile = profiles.get(scope)
        initial = None
        if profile is None:
            profile = SalesSourceCooperationProfile(cooperation_scope=scope)
            initial = {
                "cooperates": brand_overview["states"].get(scope, False),
                "relationship_type": SalesSourceCooperationProfile.RelationshipType.GENERAL,
            }
        sections.append(
            {
                "scope": scope,
                "label": label,
                "form": SalesSourceCooperationProfileForm(
                    post_data,
                    instance=profile,
                    initial=initial,
                    prefix=f"cooperation-{scope}",
                ),
            }
        )
    return sections


def _sync_sales_source_cooperation_scopes(source, desired_states):
    """Persist the three user-facing cooperation switches as effective rules."""
    if source.source_type != SalesSource.SourceType.DEALER:
        return

    today = timezone.localdate()
    for scope, cooperates in desired_states.items():
        current = (
            source.brand_policies.filter(
                cooperation_scope=scope,
                effective_from__lte=today,
            )
            .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=today))
            .order_by("-effective_from", "-pk")
            .first()
        )
        if current and current.cooperates == cooperates:
            continue
        defaults = {
            "cooperates": cooperates,
            "commission_adjustment": (
                current.commission_adjustment if current else 0
            ),
            "effective_to": None,
            "note": current.note if current else "",
        }
        policy, _ = SalesSourceBrandPolicy.objects.update_or_create(
            source=source,
            cooperation_scope=scope,
            effective_from=today,
            defaults=defaults,
        )
        policy.save()


def _sales_source_brand_overview(source, policies=None, profiles=None):
    """Return the currently effective cooperation state for the editor summary."""
    today = timezone.localdate()
    current_by_scope = {}
    if policies is None and source.pk:
        policies = source.brand_policies.filter(
            cooperation_scope__in=SalesSourceCooperationForm.FIELD_BY_SCOPE,
            effective_from__lte=today,
        ).filter(
            Q(effective_to__isnull=True) | Q(effective_to__gte=today)
        ).order_by("cooperation_scope", "-effective_from", "-pk")
    for policy in policies or []:
        if policy.cooperation_scope:
            current_by_scope.setdefault(policy.cooperation_scope, policy)
    if profiles is None and source.pk:
        profiles = source.cooperation_profiles.all()
    profile_by_scope = {
        profile.cooperation_scope: profile for profile in (profiles or [])
    }

    priority = []
    states = {}
    cooperating = []
    for cooperation_scope, label in SalesSourceBrandPolicy.CooperationScope.choices:
        policy = current_by_scope.get(cooperation_scope)
        profile = profile_by_scope.get(cooperation_scope)
        cooperates = profile.cooperates if profile is not None else bool(
            policy and policy.cooperates
        )
        if profile is None and policy is None:
            status = "unset"
            status_label = "尚未設定"
        elif cooperates:
            status = "cooperates"
            status_label = "有配合"
        else:
            status = "not_cooperating"
            status_label = "未配合"
        states[cooperation_scope] = cooperates
        if cooperates:
            cooperating.append(
                {
                    "scope": cooperation_scope,
                    "label": label,
                    "price_list_label": (
                        policy.price_list_label if policy else f"{label}價格表"
                    ),
                    "commission_adjustment": (
                        policy.commission_adjustment if policy else 0
                    ),
                    "relationship_type": (
                        profile.get_relationship_type_display() if profile else "一般"
                    ),
                    "relationship_type_code": (
                        profile.relationship_type
                        if profile
                        else SalesSourceCooperationProfile.RelationshipType.GENERAL
                    ),
                    "note": profile.note if profile else "",
                }
            )
        priority.append(
            {
                "cooperation_scope": cooperation_scope,
                "label": label,
                "status": status,
                "status_label": status_label,
                "price_list_label": f"{label}價格表",
                "relationship_type": (
                    profile.get_relationship_type_display() if profile else "一般"
                ),
            }
        )
    compact_rows = []
    cooperating_by_scope = {item["scope"]: item for item in cooperating}
    sym = cooperating_by_scope.get(SalesSourceBrandPolicy.CooperationScope.SYM)
    suzuki_gas = cooperating_by_scope.get(
        SalesSourceBrandPolicy.CooperationScope.SUZUKI_GAS
    )
    suzuki_electric = cooperating_by_scope.get(
        SalesSourceBrandPolicy.CooperationScope.SUZUKI_ELECTRIC
    )

    if sym:
        compact_rows.append(
            {
                "label": "SYM",
                "relationship_label": sym["relationship_type"],
                "capacity_label": (
                    f"{source.sym_vehicle_capacity} 台"
                    if source.sym_vehicle_capacity
                    else ""
                ),
            }
        )

    if suzuki_gas and suzuki_electric:
        if suzuki_gas["relationship_type"] == suzuki_electric["relationship_type"]:
            relationship_label = suzuki_gas["relationship_type"]
        else:
            relationship_label = (
                f"油車{suzuki_gas['relationship_type']}／"
                f"電車{suzuki_electric['relationship_type']}"
            )
        compact_rows.append(
            {
                "label": "台鈴油電",
                "relationship_label": relationship_label,
                "capacity_label": (
                    f"{source.suzuki_vehicle_capacity} 台"
                    if source.suzuki_vehicle_capacity
                    else ""
                ),
            }
        )
    elif suzuki_gas or suzuki_electric:
        suzuki = suzuki_gas or suzuki_electric
        compact_rows.append(
            {
                "label": "台鈴油車" if suzuki_gas else "台鈴電車",
                "relationship_label": suzuki["relationship_type"],
                "capacity_label": (
                    f"{source.suzuki_vehicle_capacity} 台"
                    if source.suzuki_vehicle_capacity
                    else ""
                ),
            }
        )

    return {
        "priority": priority,
        "cooperating": cooperating,
        "cooperating_count": len(cooperating),
        "states": states,
        "compact_rows": compact_rows,
    }


def _sales_source_list_type_label(source, cooperation_overview):
    """Return a concise, user-facing classification for the source list."""
    if source.source_type != SalesSource.SourceType.DEALER:
        return (
            source.category.name
            if source.category_id
            else source.get_source_type_display()
        )

    relationship_types = {
        item["relationship_type"]
        for item in cooperation_overview.get("cooperating", [])
    }
    if "專銷" in relationship_types:
        return "專銷車行"
    return "一般車行"


def _sales_source_line_group_marker(source, cooperation_overview):
    """Return the familiar LINE-group colour used for each cooperation scope."""
    if not source.has_line_group:
        return {
            "tone": "none",
            "description": "無 LINE 群組",
        }

    cooperation_by_scope = {
        item["scope"]: item
        for item in cooperation_overview.get("cooperating", [])
    }
    has_sym = SalesSourceBrandPolicy.CooperationScope.SYM in cooperation_by_scope
    has_suzuki = any(
        scope in cooperation_by_scope
        for scope in (
            SalesSourceBrandPolicy.CooperationScope.SUZUKI_GAS,
            SalesSourceBrandPolicy.CooperationScope.SUZUKI_ELECTRIC,
        )
    )
    sym_profile = cooperation_by_scope.get(
        SalesSourceBrandPolicy.CooperationScope.SYM
    )
    sym_is_exclusive = bool(
        sym_profile
        and sym_profile["relationship_type_code"]
        == SalesSourceCooperationProfile.RelationshipType.EXCLUSIVE
    )

    if has_sym and has_suzuki and sym_is_exclusive:
        return {
            "tone": "sym-exclusive",
            "description": "有 LINE 群組：三陽專銷，並與台鈴合作",
        }
    if has_sym and has_suzuki:
        return {
            "tone": "mixed",
            "description": "有 LINE 群組：三陽與台鈴一般合作",
        }
    if has_suzuki:
        return {
            "tone": "suzuki",
            "description": "有 LINE 群組：僅台鈴合作",
        }
    if has_sym:
        return {
            "tone": "sym",
            "description": "有 LINE 群組：僅三陽合作",
        }
    return {
        "tone": "group-only",
        "description": "有 LINE 群組，但目前沒有合作項目",
    }
