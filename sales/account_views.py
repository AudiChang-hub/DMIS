"""帳號管理：帳號列表、新增、編輯、啟用／停用、重設密碼，以及登入後的必要密碼變更（T-405 9-9、9-10 從 sales/views.py 原樣搬出）。

權限 decorator superuser_required 其他 view 也在用，留在 sales/views.py。
"""
from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.sessions.models import Session
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .account_forms import (
    AdminPasswordResetForm,
    AdminUserCreateForm,
    AdminUserEditForm,
    RequiredPasswordChangeForm,
)
from .models import UserAccountAuditLog, UserSecurityProfile
from .status_tabs import requested_status, status_tabs
from .views import superuser_required


def _account_audit(*, actor, target, action, description, metadata=None):
    return UserAccountAuditLog.objects.create(
        actor=actor,
        target=target,
        target_username=target.get_username(),
        action=action,
        description=description,
        metadata=metadata or {},
    )


def _invalidate_user_sessions(user):
    """重設密碼後立即登出該帳號在其他裝置上的既有登入。"""

    session_keys = []
    for session in Session.objects.filter(expire_date__gte=timezone.now()):
        try:
            if str(session.get_decoded().get("_auth_user_id")) == str(user.pk):
                session_keys.append(session.session_key)
        except Exception:
            continue
    if session_keys:
        Session.objects.filter(session_key__in=session_keys).delete()


def _active_superuser_count():
    return get_user_model().objects.filter(is_active=True, is_superuser=True).count()


USER_ROLE_FILTERS = {"admins": "系統管理者", "never_login": "尚未登入"}


@superuser_required
def user_management(request):
    query = request.GET.get("q", "").strip()
    # 「使用中／已停用」頁籤（T-209，使用者 11-17 決定），預設使用中；管理者、尚未登入改成頁籤底下的篩選。
    # 舊網址 status=all／admins／never_login 導到使用中頁籤（後兩者帶入對應篩選）。
    legacy = request.GET.get("status", "")
    if legacy in {"all", "admins", "never_login"}:
        params = request.GET.copy()
        params["status"] = "active"
        if legacy != "all":
            params["role"] = legacy
        return redirect(f"{reverse('user_management')}?{params.urlencode()}")
    status = requested_status(request.GET)
    role = request.GET.get("role", "")
    role = role if role in USER_ROLE_FILTERS else ""
    all_users = get_user_model().objects.all()
    users = get_user_model().objects.select_related("security_profile", "order_account__source")
    if query:
        users = users.filter(
            Q(username__icontains=query)
            | Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
        )
    users = users.filter(is_active=status == "active")
    role_counts = {
        "admins": users.filter(is_superuser=True).count(),
        "never_login": users.filter(last_login__isnull=True).count(),
    }
    if role == "admins":
        users = users.filter(is_superuser=True)
    elif role == "never_login":
        users = users.filter(last_login__isnull=True)

    users = list(users.order_by("-is_active", "-is_superuser", "username"))
    from .access.services import unconfigured_accounts
    unconfigured_ids = set(unconfigured_accounts().values_list("pk", flat=True))
    for account in users:
        profile = getattr(account, "security_profile", None)
        account.must_change_password = bool(profile and profile.must_change_password)
        account.access_unconfigured = account.pk in unconfigured_ids

    return render(
        request,
        "sales/user_management.html",
        {
            "accounts": users,
            "query": query,
            "status": status,
            "role": role,
            "roles": [(key, label, role_counts[key]) for key, label in USER_ROLE_FILTERS.items()],
            "status_tabs": status_tabs(request, status, {
                "active": all_users.filter(is_active=True).count(),
                "inactive": all_users.filter(is_active=False).count(),
            }),
            "audit_logs": UserAccountAuditLog.objects.select_related("actor", "target")[:20],
        },
    )


@superuser_required
@require_http_methods(["GET", "POST"])
def user_account_create(request):
    form = AdminUserCreateForm(request.POST or None)
    from .access.services import policy_for
    if policy_for(request).configured and not policy_for(request).root:
        form.fields["is_superuser"].disabled = True
        form.fields["is_superuser"].initial = False
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            user = get_user_model().objects.create_user(
                username=form.cleaned_data["username"],
                password=form.cleaned_data["password1"],
                first_name=form.cleaned_data["display_name"].strip(),
                is_active=form.cleaned_data["is_active"],
                is_staff=form.cleaned_data["is_superuser"],
                is_superuser=form.cleaned_data["is_superuser"],
            )
            UserSecurityProfile.objects.create(
                user=user,
                must_change_password=form.cleaned_data["must_change_password"],
            )
            from .access.models import UserAccessState
            UserAccessState.objects.create(user=user, configured=True)
            _account_audit(
                actor=request.user,
                target=user,
                action=UserAccountAuditLog.Action.CREATE,
                description=f"建立帳號 {user.get_username()}。",
                metadata={
                    "is_active": user.is_active,
                    "is_superuser": user.is_superuser,
                    "must_change_password": form.cleaned_data["must_change_password"],
                },
            )
        messages.success(request, f"已建立 {user.get_username()}；臨時密碼不會再次顯示，請立即交付本人。")
        return redirect("user_management")
    return render(
        request,
        "sales/user_account_form.html",
        {"form": form, "mode": "create", "account": None},
    )


@superuser_required
@require_http_methods(["GET", "POST"])
def user_account_edit(request, pk):
    from sales.permission_workspace import workspace_redirect
    from sales.access.services import is_root
    if is_root(request.user):
        destination = workspace_redirect(request, pk, "account")
        if destination:
            return destination
    account = get_object_or_404(get_user_model(), pk=pk)
    form = AdminUserEditForm(request.POST or None, instance=account)
    from .access.services import policy_for
    if policy_for(request).configured and not policy_for(request).root:
        form.fields["is_superuser"].disabled = True
    if request.method == "POST" and form.is_valid():
        new_active = form.cleaned_data["is_active"]
        new_superuser = form.cleaned_data["is_superuser"]
        if account.pk == request.user.pk and not new_active:
            form.add_error("is_active", "不能停用自己目前正在使用的帳號。")
        if account.pk == request.user.pk and request.user.is_superuser and not new_superuser:
            form.add_error("is_superuser", "不能移除自己目前的管理者權限。")
        if (
            account.is_active
            and account.is_superuser
            and (not new_active or not new_superuser)
            and _active_superuser_count() <= 1
        ):
            form.add_error(None, "系統至少要保留一個啟用中的管理者帳號。")

        if not form.errors:
            before = {
                "username": account.username,
                "display_name": account.get_full_name(),
                "is_active": account.is_active,
                "is_superuser": account.is_superuser,
            }
            with transaction.atomic():
                account.username = form.cleaned_data["username"]
                account.first_name = form.cleaned_data["display_name"].strip()
                account.last_name = ""
                account.is_active = new_active
                account.is_superuser = new_superuser
                account.is_staff = new_superuser
                account.save(update_fields=["username", "first_name", "last_name", "is_active", "is_superuser", "is_staff"])
                after = {
                    "username": account.username,
                    "display_name": account.get_full_name(),
                    "is_active": account.is_active,
                    "is_superuser": account.is_superuser,
                }
                _account_audit(
                    actor=request.user,
                    target=account,
                    action=UserAccountAuditLog.Action.UPDATE,
                    description=f"修改帳號 {account.get_username()} 的基本資料或權限。",
                    metadata={"before": before, "after": after},
                )
            messages.success(request, f"已儲存 {account.get_username()} 的帳號設定。")
            return redirect("user_management")
    return render(
        request,
        "sales/user_account_form.html",
        {"form": form, "mode": "edit", "account": account},
    )


@superuser_required
@require_http_methods(["POST"])
def user_account_status(request, pk):
    account = get_object_or_404(get_user_model(), pk=pk)
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
    requested_state = request.POST.get("active", "")
    requested_action = request.POST.get("action", "")
    if requested_state in {"0", "1"}:
        activate = requested_state == "1"
    elif requested_action in {"activate", "deactivate"}:
        activate = requested_action == "activate"
    else:
        message = "無法辨識帳號狀態操作，請重新操作。"
        if is_ajax:
            return JsonResponse({"ok": False, "message": message}, status=400)
        messages.error(request, message)
        return redirect("user_management")
    if account.pk == request.user.pk and not activate:
        message = "不能停用自己目前正在使用的帳號。"
        if is_ajax:
            return JsonResponse({"ok": False, "message": message}, status=400)
        messages.error(request, message)
        return redirect("user_management")
    if account.is_active and account.is_superuser and not activate and _active_superuser_count() <= 1:
        message = "系統至少要保留一個啟用中的管理者帳號。"
        if is_ajax:
            return JsonResponse({"ok": False, "message": message}, status=400)
        messages.error(request, message)
        return redirect("user_management")
    account.is_active = activate
    account.save(update_fields=["is_active"])
    action = UserAccountAuditLog.Action.ACTIVATE if activate else UserAccountAuditLog.Action.DEACTIVATE
    _account_audit(
        actor=request.user,
        target=account,
        action=action,
        description=f"{'啟用' if activate else '停用'}帳號 {account.get_username()}。",
    )
    if is_ajax:
        return JsonResponse(
            {
                "ok": True,
                "active": activate,
                "resource": "user-account",
                "pk": account.pk,
                "message": f"已{'啟用' if activate else '停用'} {account.get_username()}。",
            }
        )
    messages.success(request, f"已{'啟用' if activate else '停用'} {account.get_username()}。")
    return redirect("user_management")


@superuser_required
@require_http_methods(["GET", "POST"])
def user_account_reset_password(request, pk):
    account = get_object_or_404(get_user_model(), pk=pk)
    if account.pk == request.user.pk:
        messages.info(request, "自己的密碼請使用『變更我的密碼』，避免中斷目前登入。")
        return redirect("password_change_required")
    form = AdminPasswordResetForm(request.POST or None, user=account)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            account.set_password(form.cleaned_data["password1"])
            account.save(update_fields=["password"])
            profile, _ = UserSecurityProfile.objects.get_or_create(user=account)
            profile.must_change_password = form.cleaned_data["must_change_password"]
            profile.password_changed_at = (
                None if profile.must_change_password else timezone.now()
            )
            profile.save(update_fields=["must_change_password", "password_changed_at", "updated_at"])
            _invalidate_user_sessions(account)
            _account_audit(
                actor=request.user,
                target=account,
                action=UserAccountAuditLog.Action.RESET_PASSWORD,
                description=f"重設帳號 {account.get_username()} 的密碼並登出既有裝置。",
                metadata={"must_change_password": profile.must_change_password},
            )
        messages.success(request, f"已重設 {account.get_username()} 的密碼，既有裝置已登出。")
        return redirect("user_management")
    return render(request, "sales/user_password_reset.html", {"form": form, "account": account})


@login_required
@require_http_methods(["GET", "POST"])
def password_change_required(request):
    form = RequiredPasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        profile, _ = UserSecurityProfile.objects.get_or_create(user=user)
        profile.must_change_password = False
        profile.password_changed_at = timezone.now()
        profile.save(update_fields=["must_change_password", "password_changed_at", "updated_at"])
        _account_audit(
            actor=user,
            target=user,
            action=UserAccountAuditLog.Action.CHANGE_PASSWORD,
            description=f"帳號 {user.get_username()} 已自行變更密碼。",
        )
        messages.success(request, "密碼已更新，可以繼續使用系統。")
        return redirect("dashboard")
    profile = getattr(request.user, "security_profile", None)
    return render(
        request,
        "registration/password_change_required.html",
        {"form": form, "is_required": bool(profile and profile.must_change_password)},
    )
