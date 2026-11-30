"""營運總表側邊明細（T-363）：卡片上的數字、項目點下去從側邊滑出，這裡回 HTML 片段。

每一種明細都附「開完整頁」（同樣的篩選條件）並讓每一筆點進對應頁面；權限比照完整頁（sales/access/registry.py）。
片段只列前 ROW_LIMIT 筆，其餘到完整頁看。
"""
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

ROW_LIMIT = 50


def _full_url(name, params):
    query = urlencode([(key, value) for key, value in params.items() if value not in (None, "")])
    return f"{reverse(name)}{'?' + query if query else ''}"


def _query(request, drop=()):
    params = request.GET.copy()
    for key in ("fragment", "page", *drop):
        params.pop(key, None)
    return params


@login_required
@require_GET
def ops_drawer_orders(request):
    """訂單明細：吃跟全部訂單一樣的篩選參數，張數和全部訂單相同；show=profit 時多一欄淨利（要看得到淨利）。"""
    from sales.services.order_filters import filter_order_analysis
    from sales.services.order_intake import scoped_drafts, scoped_orders
    from sales.services.order_sorting import default_sort, sort_orders
    from sales.services.profit_access import profit_is_unlocked
    from sales.views import _without_profit_filter

    profit_visible = profit_is_unlocked(request)
    params = _query(request)
    if not profit_visible:
        params = _without_profit_filter(params)
        params.pop("show", None)
    full = _full_url("order_list", {key: params.get(key) for key in params if key != "show"})
    if params.get("drafts") == "1":
        drafts = scoped_drafts(request.user)
        return render(request, "sales/_ops_drawer_drafts.html", {
            "drafts": drafts[:ROW_LIMIT], "total": drafts.count(), "limit": ROW_LIMIT,
            "full_url": f"{reverse('order_list')}?drafts=1#drafts",
        })
    orders = scoped_orders(request.user).select_related("vehicle_model", "operations", "source")
    orders = filter_order_analysis(orders, params)
    tokens, _label = default_sort("all")
    orders = sort_orders(orders, tokens)
    total = orders.count()
    show_profit = profit_visible and params.get("show") == "profit"
    date_basis = params.get("date_basis", "")
    return render(request, "sales/_ops_drawer_orders.html", {
        "orders": list(orders[:ROW_LIMIT]), "total": total, "limit": ROW_LIMIT, "full_url": full,
        "show_profit": show_profit, "date_basis": date_basis,
    })


def _inventory_rows(params):
    from django.db.models import Q
    from sales.models import VehicleInventory
    from sales.services.operations_cockpit import ON_HAND_STATUSES, aged_stock_cutoff

    today = timezone.localdate()
    rows = VehicleInventory.objects.filter(status__in=ON_HAND_STATUSES).select_related("vehicle_model", "color")
    if params.get("model", "").isdigit():
        rows = rows.filter(vehicle_model_id=int(params["model"]))
    families = [int(value) for value in params.getlist("vehicle_family") if value.isdigit()]
    if families:
        rows = rows.filter(vehicle_model__family_id__in=families)
    keyword = params.get("q", "").strip()
    if keyword:
        rows = rows.filter(Q(vehicle_model__name__icontains=keyword) | Q(engine_number__icontains=keyword))
    age_min, age_max = params.get("age_min", ""), params.get("age_max", "")
    if age_min.isdigit() and (int(age_min) > 0 or age_max.isdigit()):
        rows = rows.filter(received_on__lte=aged_stock_cutoff(today, int(age_min)))
    if age_max.isdigit() and not (age_min.isdigit() and int(age_max) < int(age_min)):
        rows = rows.filter(received_on__gte=aged_stock_cutoff(today, int(age_max)))
    order = "received_on" if params.get("sort") == "received_asc" else "-received_on"
    return rows.order_by(order, "pk"), today


@login_required
@require_GET
def ops_drawer_inventory(request):
    """庫存明細：view=shortage／slow 列車型（在庫、近 90 天、可銷天數），其他列車輛（同庫存列表的車型、庫齡條件）。"""
    from sales.services.operations_cockpit import model_velocity

    params = _query(request)
    view = params.get("view", "")
    if view in ("shortage", "slow"):
        today = timezone.localdate()
        models, _excluded = model_velocity(today)
        rows = [row for row in models if row[view]]
        full = reverse("inventory_shortage") if view == "shortage" else _full_url("inventory_list", {"sort": "received_asc"})
        return render(request, "sales/_ops_drawer_models.html", {"rows": rows, "view": view, "full_url": full})
    rows, today = _inventory_rows(params)
    total = rows.count()
    vehicles = list(rows[:ROW_LIMIT])
    for vehicle in vehicles:
        vehicle.age_days = (today - vehicle.received_on).days if vehicle.received_on else None
    full = _full_url("inventory_list", {key: params.get(key) for key in params if key != "view"})
    return render(request, "sales/_ops_drawer_inventory.html", {
        "vehicles": vehicles, "total": total, "limit": ROW_LIMIT, "full_url": full})


@login_required
@require_GET
def ops_drawer_payouts(request):
    """車行傭金／獎金未給付：依車行列出未付項目，張數、金額和營運總表相同（同 totals 的 counted）。"""
    from collections import OrderedDict
    from sales.reporting.payouts import collect_items

    groups = OrderedDict()
    for item in collect_items():
        if item.estimate or item.pending_settle or item.prior_settled or item.paid:
            continue
        group = groups.setdefault(item.dealer.pk, {"dealer": item.dealer, "items": [], "amount": 0})
        group["items"].append(item)
        if not item.is_quantity:
            group["amount"] += item.amount
    rows = sorted(groups.values(), key=lambda group: (-group["amount"], group["dealer"].name))
    return render(request, "sales/_ops_drawer_payouts.html", {
        "groups": rows, "count": sum(len(group["items"]) for group in rows),
        "full_url": _full_url("dealer_payout_list", {"status": "unpaid"}),
    })


@login_required
@require_GET
def ops_drawer_dealer_credit(request):
    """車行未付：車行與其未付訂單的小清單（和「車行未付」整頁同一份資料）。"""
    from sales.access.services import policy_for
    from sales.services import operations_cockpit as cockpit

    dealers = cockpit.dealer_credit_rows()
    return render(request, "sales/_ops_drawer_dealer_credit.html", {
        "dealers": dealers, "today": timezone.localdate(), "can_open_orders": policy_for(request).route("order_list"),
        "order_count": sum(len(row["orders"]) for row in dealers),
        "full_url": _full_url("operations_dealer_credit", {"scope": "all"}),
    })


@login_required
@require_GET
def ops_drawer_campaigns(request):
    """原廠獎勵活動：活動名稱、種類、結束日、剩餘天數；ending_within 時只列即將結束的。"""
    from sales.access.services import policy_for
    from sales.services.operations_cockpit import CAMPAIGN_ENDING_DAYS, campaign_rows

    today = timezone.localdate()
    ending = request.GET.get("ending_within", "").isdigit()
    rows = [row for row in campaign_rows(today) if row["ending"] or not ending]
    return render(request, "sales/_ops_drawer_campaigns.html", {
        "rows": rows, "ending": ending, "ending_days": CAMPAIGN_ENDING_DAYS,
        "can_edit": policy_for(request).route("incentive_campaign_edit", kwargs={"pk": 0}),
        "full_url": _full_url("incentive_rule_list", {"ending_within": CAMPAIGN_ENDING_DAYS} if ending else {}),
    })


@login_required
@require_GET
def ops_drawer_volume_bonus(request):
    """台數獎金：某車行在某期間的台數、門檻與計入的訂單；沒指定時列全部進行中的期間。"""
    from sales.access.services import policy_for
    from sales.services.operations_cockpit import volume_bonus_details

    period = request.GET.get("period", "")
    dealer = request.GET.get("dealer", "")
    rows = volume_bonus_details(timezone.localdate(), period_id=int(period) if period.isdigit() else None,
                                dealer_id=int(dealer) if dealer.isdigit() else None)
    return render(request, "sales/_ops_drawer_volume_bonus.html", {
        "rows": rows, "can_open_orders": policy_for(request).route("order_list"),
        "full_url": _full_url("dealer_volume_bonus_list", {"tab": "trial"}),
    })
