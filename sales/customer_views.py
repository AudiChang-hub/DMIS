"""客戶查詢：客戶列表與客戶明細（T-405 9-9 從 sales/views.py 原樣搬出）。

客戶數 _customer_count 資料維護首頁也在用，留在 sales/views.py。
"""
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, OuterRef, Q, Subquery
from django.shortcuts import get_object_or_404, render


def _same_customer(value):
    """客戶歸戶條件（使用者 2026-11-13 T-156）：有證號以證號歸戶（不變）；證號空白改以「姓名＋電話」歸戶，
    不把所有沒填證號的訂單併成同一位客戶。value(欄位名) 回傳比對值（OuterRef 或某張訂單的欄位值）。"""
    return Q(owner_id_number=value("owner_id_number")) & (
        ~Q(owner_id_number="") | Q(owner_name=value("owner_name"), owner_phone=value("owner_phone"))
    )


@login_required
def customer_list(request):
    from sales.services.order_intake import scoped_orders
    visible_orders = scoped_orders(request.user)
    latest_id = (
        visible_orders.filter(_same_customer(OuterRef))
        .order_by("-order_date", "-id")
        .values("id")[:1]
    )
    order_count = (
        visible_orders.filter(_same_customer(OuterRef))
        .values("owner_id_number")
        .annotate(total=Count("id"))
        .values("total")[:1]
    )
    customers = visible_orders.filter(id=Subquery(latest_id)).annotate(
        order_count=Subquery(order_count)
    )
    keyword = request.GET.get("q", "").strip()
    if keyword:
        customers = customers.filter(
            Q(owner_name__icontains=keyword)
            | Q(owner_phone__icontains=keyword)
            | Q(owner_email__icontains=keyword)
            | Q(owner_id_number__icontains=keyword)
            | Q(owner_address__icontains=keyword)
        )
    customers = customers.order_by("owner_name", "-order_date")
    page = Paginator(customers, 100).get_page(request.GET.get("page"))
    return render(
        request,
        "sales/customer_list.html",
        {
            "customers": page.object_list,
            "page_obj": page,
            "keyword": keyword,
        },
    )


@login_required
def customer_detail(request, pk):
    from sales.services.order_intake import scoped_orders
    customer = get_object_or_404(scoped_orders(request.user), pk=pk)
    orders = (
        scoped_orders(request.user).filter(_same_customer(lambda name: getattr(customer, name)))
        .select_related("vehicle_model", "color", "source")
        .order_by("-order_date", "-id")
    )
    from sales.services.order_origin import with_order_origin
    from sales.services.compulsory_gift import with_compulsory_gift_flag
    # 「牌險少收」要看有沒有贈送強制險（T-309），一起用子查詢取出，不逐張查詢。
    page = Paginator(with_compulsory_gift_flag(with_order_origin(orders)), 100).get_page(request.GET.get("page"))
    return render(
        request,
        "sales/customer_detail.html",
        {
            "customer": customer,
            "orders": page.object_list,
            "page_obj": page,
        },
    )
