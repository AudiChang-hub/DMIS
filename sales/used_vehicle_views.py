"""中古車訂單（T-443）：配車步驟的「確認車輛資料」（不占新車庫存）。權限和配車相同（access/registry.py）。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from sales.models import SalesOrder
from sales.services.order_steps import order_step_url
from sales.services.used_vehicle import confirm_used_vehicle


@login_required
@require_POST
def confirm(request, pk):
    get_object_or_404(SalesOrder, pk=pk)
    actor = request.user.get_full_name() or request.user.get_username()
    try:
        confirm_used_vehicle(pk, identifier=request.POST.get("used_vehicle_identifier", ""), actor_name=actor)
    except ValidationError as exc:
        messages.error(request, "未完成確認：" + " ".join(exc.messages))
        return redirect(order_step_url(pk, "allocation"))
    messages.success(request, "已確認中古車車輛資料，接著辦理過戶。")
    return redirect(order_step_url(pk, "registration"))
