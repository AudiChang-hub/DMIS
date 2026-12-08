from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from sales.access.views import root_required
from sales.models import OrderAccountProfile, OrderIntakeAttachment, SalesSource, UserAccountAuditLog
from sales.services.order_intake import scoped_orders, scoped_drafts


@login_required
@require_http_methods(["GET", "HEAD"])
def intake_drafts(request):
    from django.core.paginator import Paginator
    from sales.access.services import AccessPolicy
    if not AccessPolicy(request.user).screen("order_intake", "operate"):
        raise PermissionDenied("沒有建立訂單權限。")
    rows = scoped_drafts(request.user, reception=True).filter(data___reception=True).order_by("-updated_at", "pk")
    return render(request, "sales/intake_drafts.html", {"page_obj": Paginator(rows, 20).get_page(request.GET.get("page"))})


class AccountScopeForm(forms.ModelForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)

    class Meta:
        model = OrderAccountProfile
        fields = ["source", "order_scope"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["source"].queryset = SalesSource.objects.filter(active=True).order_by("source_type", "name")
        self.fields["order_scope"].help_text = "全公司訂單不限銷售來源或建立人。畫面、財務與操作功能仍依各自權限。"
        self.fields["expected_revision"].initial = self.instance.revision
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"


@root_required
@require_http_methods(["GET", "POST"])
def order_account_scope(request, pk):
    from sales.permission_workspace import workspace_redirect
    destination = workspace_redirect(request, pk, "scope")
    if destination:
        return destination
    account = get_object_or_404(get_user_model(), pk=pk)
    profile = OrderAccountProfile.objects.filter(user=account).first() or OrderAccountProfile(user=account, order_scope="all")
    form = AccountScopeForm(request.POST or None, instance=profile)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=account.pk)
            current = OrderAccountProfile.objects.select_for_update().filter(user=account).first()
            if form.cleaned_data["expected_revision"] != (current.revision if current else 0):
                form.add_error(None, "設定已被其他視窗更新，請重新整理。")
            else:
                changed = form.save(commit=False)
                changed.revision += 1
                changed.save()
                UserAccountAuditLog.objects.create(actor=request.user, target=account, target_username=account.username, action="update", description="修改預設店別與訂單資料範圍", metadata={"before": {"source": current.source_id, "order_scope": current.order_scope} if current else None, "after": {"source": changed.source_id, "order_scope": changed.order_scope}})
                messages.success(request, "預設店別與訂單資料範圍已更新；不改變其他帳號。")
                return redirect("user_management")
    return render(request, "sales/order_account_scope.html", {"form": form, "account": account})


@login_required
@require_http_methods(["GET", "HEAD"])
def order_intake_attachment(request, pk):
    attachment = get_object_or_404(OrderIntakeAttachment, pk=pk)
    if attachment.order_id:
        from sales.access.services import policy_for
        if not policy_for(request).route("order_detail"):
            raise PermissionDenied
        from sales.services.order_customer_access import customer_orders
        get_object_or_404(customer_orders(request.user), pk=attachment.order_id)
    else:
        get_object_or_404(scoped_drafts(request.user), pk=attachment.draft_id)
    if attachment.order_id:
        # T-451：補助區沿用的舊車主證件、存摺可裁切：?card=1 是裁切後的圖、?size=view 給調整視窗；權限已在上面檢查。
        from sales.services import document_crop
        from sales.views import _document_crop_file_response

        cropped = _document_crop_file_response(request, attachment.file, attachment.crop, *document_crop.intake_kind(attachment))
        if cropped:
            return cropped
    from sales.services import file_thumbnail
    # T-450：縮圖格要 ?size=thumb（長邊 640、不帶 EXIF）；權限已在上面檢查，PDF 與其他檔照舊。
    thumbnail = file_thumbnail.thumbnail_bytes(attachment.file, attachment.name) if file_thumbnail.wants_thumbnail(request) else None
    if thumbnail:
        response = HttpResponse(thumbnail, content_type="image/jpeg")
        response["Content-Disposition"] = 'inline; filename="thumb.jpg"'
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
    try:
        stream = attachment.file.open("rb")
    except FileNotFoundError:
        raise Http404("附件檔案不存在，請聯絡店內人員。") from None
    from pathlib import Path
    from sales.services.document_preview import is_unpreviewable_pdf, preview_unavailable_response
    preview = request.GET.get("preview") == "1" and Path(attachment.name).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
    if preview and is_unpreviewable_pdf(attachment.file, attachment.name):
        stream.close()
        return preview_unavailable_response()
    response = FileResponse(stream, as_attachment=not preview, filename=attachment.name)
    if preview and response.get("Content-Type", "").split(";", 1)[0] == "application/pdf":
        response["X-Frame-Options"] = "SAMEORIGIN"
        response["Content-Security-Policy"] = "frame-ancestors 'self'"
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_http_methods(["GET", "HEAD"])
def order_submitted(request, pk):
    """接待確認只讀本人建立的本筆摘要，不載入內部財務明細。"""
    from sales.access.services import policy_for

    order = get_object_or_404(scoped_orders(request.user).select_related("vehicle_model", "color"),
                              pk=pk, submitted_by=request.user)
    # T-399 收尾（使用者 2026-12-03）：看得到這筆訂單的一般帳號，金額區列車主姓名；
    # 只有建單權限的接待帳號（開不了訂單詳情）照舊不列。
    show_owner = policy_for(request).route("order_detail", kwargs={"pk": order.pk})
    return render(request, "sales/order_submitted.html", {"order": order, "reception_mode": True,
                                                           "submitted_amounts": submitted_amounts(order),
                                                           "show_owner": show_owner})


def submitted_amounts(order):
    """T-399 A-06（使用者 2026-12-03 選 A）：成立頁的總價、已收訂金、尾款，直接用訂購單的 contract_payment_amounts，
    和印出來的訂購單一模一樣；牌險照系統算時不顯示試算金額，寫「（牌險另計）」。
    車行單的總價已扣傭金（B-11 決定成立頁不顯示傭金），先不列，待使用者決定。"""
    if order.source_type == order.SourceType.DEALER:
        return None
    from sales.services.order_contract_pdf import contract_payment_amounts

    amounts = contract_payment_amounts(order)
    note = "（牌險另計）" if amounts["hidden_plate"] else ""
    rows = [(f"總價{note}", amounts["total"], False)]
    if order.payment_type == order.PaymentType.INSTALLMENT:
        rows += [("車價分期金額", amounts["financed"], False), (f"分期外應收{note}", amounts["receivable"], False)]
    rows += [("已收訂金", amounts["deposit"], False), (f"尾款{note}", amounts["balance"], True)]
    return rows
