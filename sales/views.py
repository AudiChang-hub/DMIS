import base64
import calendar
import json
import logging
import shutil
import tempfile
import uuid
from functools import wraps
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path

from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.sessions.models import Session
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import BooleanField, Case, Count, DecimalField, Exists, F, IntegerField, Max, OuterRef, Prefetch, Q, Subquery, Sum, Value, When
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.utils.datastructures import MultiValueDict
from django.template.loader import render_to_string
from django.shortcuts import get_object_or_404, redirect, render
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.html import format_html
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods
from django.views.decorators.cache import never_cache
import django_rq
from .services import official_catalog, order_workspace
from rq import Retry, Worker
from rq.registry import StartedJobRegistry

from .services.order_steps import order_step_url
from .services.order_contract_pdf import build_order_contract_pdf
from .services.privacy_consent_pdf import build_privacy_consent_pdf
from .services.document_preview import is_unpreviewable_pdf, preview_unavailable_response
from .access.services import is_root
from .services.inventory_history import change_rows
from .services.home_stores import home_location_stores
from .services.dealer_regions import region_label, region_order
from .services.audit_note import discount_summary, note_or_summary, with_note
from .services.inventory_restore import deletion_review_vehicle_ids, inventory_restore_summary
from .services.order_attachments import (
    classify_route,
    collect_order_file_groups,
    document_slots,
    group_slots,
    write_order_files_zip,
)
from .services.document_signing import (
    DOCUMENTS as SIGNING_DOCUMENTS,
    PRINT_PARTS,
    applicable_documents,
    build_document_pdf,
    build_selected_pdf,
    decode_signature,
    document_state,
    record_paper_upload,
    render_first_copy_previews,
    sign_documents,
)
from .forms import (
    AccessoryCategoryForm,
    AccessoryProductForm,
    AccessoryProductMergeForm,
    AdminPasswordResetForm,
    AdminUserCreateForm,
    AdminUserEditForm,
    AccessoryFormSet,
    AllocationForm,
    BusinessHolidayForm,
    BrandRegistrationFeeRuleForm,
    CancellationRequestForm,
    DealerVolumeBonusRuleForm,
    DealerVolumeBonusTierFormSet,
    DealerRewardCatalogItemForm,
    DealerRewardCostVersionFormSet,
    DiscountDecisionForm,
    DiscountRequestForm,
    DiscountNoteForm,
    DeliveryCompletionForm,
    DeliveryPaymentForm,
    DepositStepForm,
    InstallmentCompanyForm,
    InstallmentPlanOptionFormSet,
    InstallmentPlanVersionForm,
    LegacyImportUploadForm,
    LegacyImportRowCorrectionForm,
    LegacySalesSourceLinkForm,
    LegacySalesSourceQuickCreateForm,
    LegacyVehicleModelLinkForm,
    LegacyVehicleModelQuickCreateForm,
    OtherFeeFormSet,
    OrderPageAccessoryFormSet,
    OrderPageOtherFeeFormSet,
    OrderOperationsForm,
    OrderEditForm,
    OrderCommissionAttributionForm,
    PrivacyConsentForm,
    TaxConsentForm,
    PaymentRecordFormSet,
    PositionedPrintFieldFormSet,
    PositionedPrintTemplateForm,
    ReconciliationRecordForm,
    RefundCompletionForm,
    PaymentReversalForm,
    OverpaymentRefundForm,
    InstallmentDecisionForm,
    ExceptionCloseForm,
    QuickInventoryEntryFormSet,
    ReallocationForm,
    RegistrationDocumentUploadForm,
    RegistrationInvoiceForm,
    RegistrationStageForm,
    RequiredPasswordChangeForm,
    SalesOrderForm,
    SalesSourceBrandPolicyFormSet,
    SalesSourceCooperationForm,
    SalesSourceCooperationProfileForm,
    SalesSourceForm,
    SalesSourceStaffForm,
    SalesSourcePlatformContactFormSet,
    SignedContractForm,
    SubsidyDataForm,
    SubsidyItemFormSet,
    SubsidyDocumentUploadForm,
    VehicleInventoryForm,
    VehicleBrandForm,
    VehicleColorMasterFormSet,
    VehicleModelCommissionForm,
    VehicleModelFamilyMoveForm,
    VehicleModelMasterForm,
    VehicleModelVersionMergeForm,
    VehicleModelYearCorrectionForm,
    VehiclePriceVersionForm,
    VehicleSettlementCostRuleForm,
)
from .services.vehicle_brands import brand_tree_sort_key
from .services.subsidy_names import subsidy_name_suggestions
from .models import (
    sync_catalog_entry,
    allocation_priority_age_months,
    allocation_priority_cutoff,
    annotate_allocation_priority,
    AccessoryCategory,
    AccessoryLine,
    AccessoryProduct,
    BusinessHoliday,
    BrandRegistrationFeeRule,
    DealerVolumeBonusRule,
    DealerVolumeBonusPeriod,
    DealerVolumeBonusSettlement,
    DealerRewardCatalogItem,
    DealerRewardCostVersion,
    DealerVehicleRewardItem,
    DeliveryRecord,
    InstallmentCompany,
    InstallmentPlanVersion,
    LegacyImportBatch,
    LegacyImportMasterMapping,
    LegacyImportRow,
    OrderAttachment,
    OrderEvent,
    OrderOperationsProfile,
    PaymentRecord,
    PriceListDistributionItem,
    PriceListDistributionMonth,
    PositionedPrintTemplate,
    OrderChange,
    OrderDraft,
    IdOcrJob,
    RegistrationDocument,
    SalesOrder,
    SalesOrderSearchIndex,
    SalesSource,
    SalesSourceBrandPolicy,
    SalesSourceCooperationProfile,
    SalesSourcePlatformContact,
    Store,
    TaiwanCounty,
    SubsidyDocument,
    SubsidyProgram,
    VehicleColor,
    VehicleBrand,
    VehicleInventory,
    VehicleInventoryHistory,
    VehicleTransferSignoff,
    IncentiveCampaign,
    DealerRewardCampaign,
    VehicleModel,
    VehicleModelFamily,
    VehiclePriceVersion,
    VehicleSettlementCostRule,
    OfficialCatalogModel,
    UserAccountAuditLog,
    UserAppearancePreference,
    UserSecurityProfile,
    normalize_legacy_master_value,
    normalize_vehicle_model_master_value,
    normalize_vehicle_identifier,
)
from .services.price_list_distribution import (
    assignment_user_label,
    copy_previous_assignments,
    ensure_distribution_month,
    full_distribution_address,
    google_maps_directions_url,
    normalize_month,
)
from .services.sales_source_deletion import (
    delete_unused_dealer,
    sales_source_delete_blockers,
)
from .services.order_commission_attribution import change_order_commission_recipient
from .services.mobile_quick_links import (
    MAX_MOBILE_QUICK_LINKS,
    available_mobile_quick_links,
)
from .themes import DEFAULT_THEME, THEME_VALUES
from .services.vehicle_brands import (
    rename_vehicle_brand_references,
    vehicle_brand_search_q,
    vehicle_brand_is_used,
)
from .services import vehicle_model_copy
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
from .jobs import delete_id_ocr_job_files, run_id_ocr_job, run_legacy_import_job
from .services.id_ocr import recognize_id_card
from .services import id_card_crop
from .services import order_save
from .services.order_change_display import build_order_change_cards
from .services.order_next_actions import build_order_next_actions
from .services.order_search import (
    build_order_match_summary,
    condense_order_matches,
    order_match_terms,
    build_order_search_query,
    prepare_terms,
    row_visible_hits,
)
from .status_tabs import item_status_counts, keep_status, queryset_status_counts, requested_status, status_tabs
from .services.operations_sync import sync_order_operations
from .services.registration_edit import apply_registration_edit, finish_registration, save_registration_invoice
from .services.operations_sync import refresh_payment_confirmation
from .services.payment_summary import payment_summary
from .services.payment_ledger import (
    refund_overpayment,
    reverse_payment,
    settlement_gap,
)
from .services.price_version import (
    apply_order_price_snapshot,
    recommended_price_from_snapshot,
    recommended_vehicle_price,
    resolve_vehicle_price_version,
)
from .services.settlement_cost import (
    apply_order_settlement_cost,
    resolve_settlement_cost,
    vehicle_cost_card_context,
)
from .services.dealer_reward_campaign import order_dealer_rewards
from .services.dealer_commission import order_commission_display
from .reporting.payouts import order_card as order_payout_card
from .services.incentive_rule import (
    apply_order_incentive_rule,
)
from .services.installment_plan import (
    apply_order_installment_snapshot,
    installment_option_payload,
    resolve_installment_plan_version,
)
from .services.dealer_commission import apply_order_dealer_commission
from .services.bonus_rule_deletion import bonus_rule_delete_preview, delete_bonus_rule
from .services.volume_bonus import (
    group_preview as volume_bonus_group_preview,
    period_ended as volume_bonus_period_ended,
    scope_dealers as volume_bonus_scope_dealers,
)
from .services.secret_fields import decrypt_secret
from .services.legacy_import import (
    PREVIEW_SCHEMA_VERSION,
    apply_import_row_decision,
    build_import_master_workspace,
    build_import_preview,
    file_sha256,
    friendly_import_message,
    ignore_all_unmapped,
    restore_ignored_mapping,
    revalidate_import_batch,
    retry_completed_import_row,
    save_import_master_mapping,
    unresolved_master_count,
)
from .services.positioned_template_pdf import build_positioned_template_pdf
from .services.identity_document_pdf import (
    PURPOSE_LABELS as IDENTITY_DOCUMENT_PURPOSES,
    build_identity_document_pdf,
)
from .services.upload_validation import validate_image_upload, validate_order_attachment
from .services.system_integrity import backup_health_alerts, build_system_integrity_report


def _form_error_text(form):
    """將表單錯誤整理成可直接給一般使用者閱讀的一句話。"""
    return " ".join(
        str(error)
        for errors in form.errors.values()
        for error in errors
    )


def _protect_private_response(response, *, preview=False):
    """避免含個資的檔案被瀏覽器或中介快取保存。"""
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["Pragma"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    if preview and response.get("Content-Type", "").split(";", 1)[0] == "application/pdf":
        response["X-Frame-Options"] = "SAMEORIGIN"
        response["Content-Security-Policy"] = "frame-ancestors 'self'"
    return response


def _private_file_response(request, field_file, filename=None):
    """可預覽的檔案照舊內嵌；無法解析的 PDF 只提供下載、縮圖改顯示說明。"""
    filename = filename or Path(field_file.name).name
    preview = request.GET.get("preview") == "1"
    if is_unpreviewable_pdf(field_file, filename):
        if preview:
            return preview_unavailable_response()
        return _protect_private_response(
            FileResponse(field_file.open("rb"), as_attachment=True, filename=filename)
        )
    response = FileResponse(field_file.open("rb"), as_attachment=False, filename=filename)
    return _protect_private_response(response, preview=preview)


def system_health(request):
    """Minimal readiness check for container and deployment smoke tests."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        logger.exception("health_check_failed request_id=%s", getattr(request, "request_id", ""))
        return JsonResponse({"ok": False}, status=503)
    return JsonResponse({"ok": True})


@login_required
@require_http_methods(["POST"])
def appearance_theme_update(request):
    theme = request.POST.get("theme", "")
    return_to = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        return_to,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return_to = reverse("dashboard")

    if theme not in THEME_VALUES:
        messages.error(request, "無法套用這個配色，請重新選擇。")
        return redirect(return_to)

    UserAppearancePreference.objects.update_or_create(
        user=request.user,
        defaults={"theme": theme},
    )
    if theme == DEFAULT_THEME:
        messages.success(request, "已恢復系統預設配色。")
    else:
        messages.success(request, "外觀配色已儲存，其他裝置登入後也會自動套用。")
    return redirect(return_to)


@login_required
@require_http_methods(["POST"])
def mobile_quick_links_update(request):
    return_to = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        return_to,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return_to = reverse("dashboard")

    submitted = [value for value in request.POST.getlist("shortcut") if value]
    allowed_keys = {item["key"] for item in available_mobile_quick_links(request.user)}
    if not submitted:
        messages.error(request, "請至少保留一個快速前往功能。")
        return redirect(return_to)
    if len(submitted) > MAX_MOBILE_QUICK_LINKS:
        messages.error(request, "快速前往最多只能設定 6 個功能。")
        return redirect(return_to)
    if len(submitted) != len(set(submitted)):
        messages.error(request, "同一個功能不能重複設定。")
        return redirect(return_to)
    if any(value not in allowed_keys for value in submitted):
        messages.error(request, "快速前往包含無法使用的功能，請重新設定。")
        return redirect(return_to)

    UserAppearancePreference.objects.update_or_create(
        user=request.user,
        defaults={"mobile_quick_links": submitted},
    )
    messages.success(request, "手機快速前往已依這個帳號儲存。")
    return redirect(return_to)


def superuser_required(view_func):
    """舊制管理者或 admin 明確授權的畫面能力；不提升帳號角色。"""

    @wraps(view_func)
    @login_required
    def wrapped(request, *args, **kwargs):
        from .access.services import policy_for
        policy = policy_for(request)
        allowed = policy.route(view_func.__name__, request.method, kwargs) if policy.configured else request.user.is_superuser
        if not request.user.is_active or not allowed:
            raise PermissionDenied("只有系統管理者可以使用此功能。")
        return view_func(request, *args, **kwargs)

    return wrapped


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


@login_required
def system_diagnostics(request):
    """提供內部人員可理解、且不洩漏連線資訊的服務狀態。"""
    checks = []

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        checks.append(
            {"key": "database", "label": "訂單資料庫", "tone": "success", "summary": "連線正常"}
        )
    except Exception:
        logger.exception("diagnostics_database_failed request_id=%s", getattr(request, "request_id", ""))
        checks.append(
            {"key": "database", "label": "訂單資料庫", "tone": "danger", "summary": "目前無法連線"}
        )

    queue_details = []
    if settings.REDIS_URL:
        try:
            for queue_name, label in (
                ("ocr", "證件辨識"),
                ("search", "搜尋索引"),
                ("imports", "歷史資料匯入"),
            ):
                queue = django_rq.get_queue(queue_name)
                queue.connection.ping()
                worker_count = Worker.count(connection=queue.connection, queue=queue)
                processing_count = StartedJobRegistry(
                    queue.name,
                    connection=queue.connection,
                ).count
                if worker_count == 0:
                    service_status = "服務離線"
                elif processing_count:
                    service_status = "服務正常"
                else:
                    service_status = "服務正常 · 待命中"
                queue_details.append(
                    {
                        "label": label,
                        "waiting": queue.count,
                        "workers": worker_count,
                        "processing": processing_count,
                        "service_status": service_status,
                    }
                )
            waiting_total = sum(item["waiting"] for item in queue_details)
            processing_total = sum(item["processing"] for item in queue_details)
            online_service_total = sum(bool(item["workers"]) for item in queue_details)
            tone = "success" if online_service_total == len(queue_details) else "warning"
            summary = (
                f"{online_service_total} 個背景服務正常，"
                f"{processing_total} 件處理中，{waiting_total} 件等待"
            )
            checks.append(
                {"key": "workers", "label": "背景工作", "tone": tone, "summary": summary}
            )
        except Exception:
            logger.exception("diagnostics_redis_failed request_id=%s", getattr(request, "request_id", ""))
            checks.append(
                {"key": "workers", "label": "背景工作", "tone": "danger", "summary": "Redis 或背景工作無法連線"}
            )
    else:
        checks.append(
            {"key": "workers", "label": "背景工作", "tone": "neutral", "summary": "本機模式：工作會立即執行"}
        )

    total_orders = SalesOrder.objects.count()
    indexed_orders = SalesOrderSearchIndex.objects.count()
    missing_indexes = max(total_orders - indexed_orders, 0)
    checks.append(
        {
            "key": "search",
            "label": "全欄位搜尋",
            "tone": "success" if missing_indexes == 0 else "warning",
            "summary": (
                f"{indexed_orders:,} 張訂單已建立索引"
                if missing_indexes == 0
                else f"尚有 {missing_indexes:,} 張訂單等待建立搜尋索引"
            ),
        }
    )

    media_path = Path(settings.MEDIA_ROOT)
    usage_path = media_path if media_path.exists() else Path(settings.BASE_DIR)
    disk = shutil.disk_usage(usage_path)
    free_percent = (disk.free / disk.total * 100) if disk.total else 0
    free_gb = disk.free / (1024 ** 3)
    disk_tone = "success" if free_percent >= 20 else "warning" if free_percent >= 10 else "danger"
    checks.append(
        {
            "key": "storage",
            "label": "照片與文件空間",
            "tone": disk_tone,
            "summary": f"剩餘 {free_gb:,.1f} GB（{free_percent:.0f}%）",
        }
    )

    if any(item["tone"] == "danger" for item in checks):
        overall_tone = "danger"
    elif any(item["tone"] == "warning" for item in checks):
        overall_tone = "warning"
    else:
        overall_tone = "success"

    return render(
        request,
        "sales/system_diagnostics.html",
        {
            "checks": checks,
            "queue_details": queue_details,
            "checked_at": timezone.localtime(),
            "overall_tone": overall_tone,
        },
    )


@superuser_required
@never_cache
def system_integrity_report(request):
    """Show the latest versioned integrity audit to system administrators only."""

    return render(
        request,
        "sales/system_integrity_report.html",
        {"integrity_report": build_system_integrity_report()},
    )


logger = logging.getLogger(__name__)

ORDER_LIST_PAGE_SIZE_OPTIONS = (25, 50, 75, 100)
ORDER_LIST_DEFAULT_PAGE_SIZE = 50
ORDER_LIST_FILTER_KEYS = ("risk", "date_from", "date_to", "brand", "energy_type", "payment_status", "registered", "attention", "business_only", "pay", "txn",
                          "source_type", "energy_group", "pay_type", "vehicle_model", "aging", "profit")
DRAFT_PRESENCE_TIMEOUT = timedelta(seconds=90)
ORDER_PRESENCE_TIMEOUT = timedelta(seconds=90)


def _editing_name(user):
    return user.get_full_name() or user.get_username()


def _message_with_link(text, url=None, label=""):
    """提示文字後面可接一個選用連結（T-397 A-01）；沒傳網址時原樣回傳純文字，提示外觀與行為不變。"""
    if not url:
        return text
    return format_html('{} <a class="message-link" href="{}">{}</a>', text, url, label)


def _document_upload_response(
    request,
    *,
    order_pk,
    tab,
    ok,
    message,
    status=200,
    section="",
    confirm="",
):
    """同時支援一般表單與可顯示上傳進度的非同步表單。
    confirm：資料剛齊全、要在頁面跳出鎖定前確認卡時帶入（例如 "registration"，T-130）。"""
    if request.POST.get("return_tab") == "attachments":
        # 從附件分頁的「該上傳的文件」送出時，處理完回到附件分頁。
        tab, section = "attachments", "required-documents"
    target_url = order_step_url(order_pk, tab, section)
    if confirm:
        path, _sep, anchor = target_url.partition("#")
        target_url = f"{path}&confirm={confirm}" + (f"#{anchor}" if anchor else "")
    accepts_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in request.headers.get("Accept", "")
    )
    if accepts_json:
        return JsonResponse(
            {
                "ok": ok,
                "message": message,
                "redirect_url": target_url,
            },
            status=status,
        )
    if ok:
        messages.success(request, message)
    else:
        messages.error(request, message)
    return redirect(target_url)


def _order_detail_section_url(order_pk, section):
    return order_step_url(order_pk, "documents", section)


@login_required
def data_maintenance(request):
    context = {
        "customer_count": _customer_count(SalesOrder.objects.all()),
        "vehicle_model_count": VehicleModelFamily.objects.count(),
        "vehicle_model_version_count": VehicleModel.objects.count(),
        "catalog_photo_missing_count": VehicleColor.objects.filter(
            active=True, vehicle_model__active=True, catalog_image=""
        ).count(),
        "vehicle_brand_count": VehicleBrand.objects.count(),
        "accessory_product_count": AccessoryProduct.objects.count(),
        "dealer_reward_catalog_count": DealerRewardCatalogItem.objects.count(),
        "inventory_count": VehicleInventory.objects.count(),
        "dealer_source_count": SalesSource.objects.filter(
            source_type=SalesSource.SourceType.DEALER
        ).count(),
        "platform_source_count": SalesSource.objects.filter(
            source_type=SalesSource.SourceType.PLATFORM
        ).count(),
        "staff_source_count": SalesSource.objects.filter(
            source_type=SalesSource.SourceType.STORE
        ).count(),
        "price_list_distribution_count": PriceListDistributionMonth.objects.count(),
        "installment_company_count": InstallmentCompany.objects.count(),
        "subsidy_program_count": SubsidyProgram.objects.filter(active=True).count(),
        "settlement_cost_rule_count": VehicleSettlementCostRule.objects.count(),
        "incentive_campaign_count": IncentiveCampaign.objects.filter(active=True).count(),
        "dealer_reward_campaign_count": DealerRewardCampaign.objects.filter(active=True).count(),
        "dealer_sales_program_count": VehicleModel.objects.filter(active=True, base_dealer_commission__gt=0).count(),
        "dealer_bonus_rule_count": DealerVolumeBonusRule.objects.count(),
        "holiday_count": BusinessHoliday.objects.filter(active=True).count(),
        "registration_fee_rule_count": BrandRegistrationFeeRule.objects.filter(active=True).count(),
    }
    from .access.services import policy_for
    if policy_for(request).screen("accounts"):
        context["system_user_count"] = get_user_model().objects.count()
    context["allocation_priority_age_months"] = allocation_priority_age_months()
    return render(
        request,
        "sales/data_maintenance.html",
        context,
    )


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


@login_required
def business_holiday_list(request):
    saved_view = UserAppearancePreference.objects.filter(user=request.user).values_list("calendar_view", flat=True).first() or "month"
    selected_view = request.POST.get("view") or request.GET.get("view") or saved_view
    selected_view = selected_view if selected_view in {"year", "month", "day"} else "month"
    if selected_view != saved_view:
        UserAppearancePreference.objects.update_or_create(user=request.user, defaults={"calendar_view": selected_view})
    editing = None
    edit_pk = request.POST.get("holiday_id") or request.GET.get("edit")
    if edit_pk:
        editing = get_object_or_404(BusinessHoliday, pk=edit_pk)

    today = timezone.localdate()
    try:
        selected_date = date.fromisoformat(request.POST.get("selected_date") or request.GET.get("day") or today.isoformat())
        if not 2 <= selected_date.year <= 9998:
            raise ValueError
    except (TypeError, ValueError):
        selected_date = today
    requested_month = request.POST.get("month") or request.GET.get("month")
    if selected_view == "day":
        requested_month = selected_date.strftime("%Y-%m")
        if not editing and request.method != "POST":
            editing = BusinessHoliday.objects.filter(date=selected_date).first()
    try:
        year_text, month_text = (requested_month or "").split("-", 1)
        current_month = date(int(year_text), int(month_text), 1)
        if not 2 <= current_month.year <= 9998:
            raise ValueError
    except (TypeError, ValueError):
        reference_date = editing.date if editing else today
        current_month = reference_date.replace(day=1)

    if selected_view != "day" and selected_date.replace(day=1) != current_month:
        selected_date = current_month
    form = BusinessHolidayForm(request.POST or None, instance=editing,
                               initial={"date": selected_date} if selected_view == "day" and not editing else None)
    if request.method == "POST" and form.is_valid():
        holiday = form.save()
        messages.success(request, f"已儲存工作日排除日期：{holiday.date} {holiday.name}。")
        if selected_view == "day":
            selected_date = holiday.date
            current_month = holiday.date.replace(day=1)
        suffix = f"&view={selected_view}&day={selected_date.isoformat()}" if request.POST.get("view") else ""
        return redirect(f"{reverse('business_holiday_list')}?month={current_month:%Y-%m}{suffix}")

    next_month = (current_month.replace(day=28) + timedelta(days=4)).replace(day=1)
    previous_month = (current_month - timedelta(days=1)).replace(day=1)
    calendar_dates = calendar.Calendar(firstweekday=0).monthdatescalendar(
        current_month.year,
        current_month.month,
    )
    visible_start = calendar_dates[0][0]
    visible_end = calendar_dates[-1][-1]
    visible_holidays = list(
        BusinessHoliday.objects.filter(date__range=(visible_start, visible_end))
    )
    holidays_by_date = {holiday.date: holiday for holiday in visible_holidays}
    calendar_weeks = [
        [
            {
                "date": calendar_date,
                "in_month": calendar_date.month == current_month.month,
                "is_today": calendar_date == today,
                "is_weekend": calendar_date.weekday() >= 5,
                "holiday": holidays_by_date.get(calendar_date),
            }
            for calendar_date in week
        ]
        for week in calendar_dates
    ]
    month_holidays = [
        holiday
        for holiday in visible_holidays
        if holiday.date.year == current_month.year
        and holiday.date.month == current_month.month
    ]
    year_months = []
    if selected_view == "year":
        year_holidays = {item.date: item for item in BusinessHoliday.objects.filter(date__year=current_month.year)}
        for number in range(1, 13):
            weeks = calendar.Calendar(firstweekday=0).monthdayscalendar(current_month.year, number)
            year_months.append({"month": date(current_month.year, number, 1), "days": [
                {"number": day, "weekend": index % 7 >= 5,
                 "holiday": year_holidays.get(date(current_month.year, number, day)) if day else None}
                for index, day in enumerate(day for week in weeks for day in week)
            ]})
    if selected_view == "year":
        previous_period, next_period = current_month.replace(year=max(2, current_month.year - 1)), current_month.replace(year=min(9998, current_month.year + 1))
        period_label, period_title = "年", f"{current_month.year} 年"
    elif selected_view == "day":
        previous_period, next_period = selected_date - timedelta(days=1), selected_date + timedelta(days=1)
        period_label, period_title = "日", f"{selected_date.year} 年 {selected_date.month} 月 {selected_date.day} 日"
    else:
        previous_period, next_period = previous_month, next_month
        period_label, period_title = "月", f"{current_month.year} 年 {current_month.month} 月"
    day_holiday = BusinessHoliday.objects.filter(date=selected_date).first() if selected_view == "day" else None
    official_holidays = list(
        BusinessHoliday.objects.filter(source=BusinessHoliday.Source.DGPA)
    )
    latest_official_sync = max(
        (holiday.updated_at for holiday in official_holidays),
        default=None,
    )
    return render(
        request,
        "sales/business_holiday_list.html",
        {
            "calendar_view": selected_view, "selected_date": selected_date,
            "year_months": year_months, "period_label": period_label, "period_title": period_title,
            "previous_period": previous_period, "next_period": next_period,
            "day_holiday": day_holiday, "day_weekend": selected_date.weekday() >= 5,
            "day_excluded": selected_date.weekday() >= 5 or bool(day_holiday and day_holiday.active),
            "holidays": month_holidays,
            "form": form,
            "editing": editing,
            "editor_open": bool(editing or form.errors),
            "calendar_weeks": calendar_weeks,
            "current_month": current_month,
            "previous_month": previous_month,
            "next_month": next_month,
            "today": today,
            "month_excluded_count": sum(
                1 for holiday in month_holidays if holiday.active
            ),
            "month_manual_count": sum(
                1
                for holiday in month_holidays
                if holiday.source == BusinessHoliday.Source.MANUAL
            ),
            "latest_official_sync": latest_official_sync,
            "official_years": sorted(
                {holiday.date.year for holiday in official_holidays}
            ),
        },
    )


@login_required
def business_holiday_delete(request, pk):
    holiday = get_object_or_404(BusinessHoliday, pk=pk)
    if request.method == "POST":
        label = str(holiday)
        holiday.delete()
        messages.success(request, f"已刪除 {label}。")
    month = request.POST.get("month", "")
    try:
        year_text, month_text = month.split("-", 1)
        safe_month = date(int(year_text), int(month_text), 1).strftime("%Y-%m")
    except (TypeError, ValueError):
        safe_month = timezone.localdate().strftime("%Y-%m")
    selected_view = request.POST.get("view")
    suffix = ""
    if selected_view in {"year", "month", "day"}:
        try:
            selected_date = date.fromisoformat(request.POST.get("selected_date", ""))
        except ValueError:
            selected_date = timezone.localdate()
        suffix = f"&view={selected_view}&day={selected_date.isoformat()}"
    return redirect(f"{reverse('business_holiday_list')}?month={safe_month}{suffix}")


@login_required
def brand_registration_fee_rule_list(request):
    editing = None
    edit_pk = request.GET.get("edit")
    if edit_pk:
        editing = get_object_or_404(BrandRegistrationFeeRule, pk=edit_pk)
    form = BrandRegistrationFeeRuleForm(request.POST or None, instance=editing)
    if request.method == "POST" and form.is_valid():
        rule = form.save()
        messages.success(request, f"已儲存 {rule.brand} 的牌險計算規則。")
        return redirect(keep_status(reverse("brand_registration_fee_rule_list"), request))
    status = requested_status(request.GET)
    rules = BrandRegistrationFeeRule.objects.all()
    return render(
        request,
        "sales/brand_registration_fee_rule_list.html",
        {
            "rules": rules.filter(active=status == "active"),
            "status_tabs": status_tabs(request, status, queryset_status_counts(rules)),
            "form": form,
            "editing": editing,
        },
    )


@login_required
def brand_registration_fee_rule_delete(request, pk):
    rule = get_object_or_404(BrandRegistrationFeeRule, pk=pk)
    if request.method == "POST":
        label = f"{rule.brand}／{rule.get_calculation_type_display()}"
        rule.delete()
        messages.success(request, f"已刪除 {label}。")
    return redirect("brand_registration_fee_rule_list")


@login_required
def positioned_template_list(request):
    status = requested_status(request.GET)
    return render(
        request,
        "sales/positioned_template_list.html",
        {
            "templates": PositionedPrintTemplate.objects.filter(active=status == "active").prefetch_related("fields"),
            "status_tabs": status_tabs(request, status, queryset_status_counts(PositionedPrintTemplate.objects.all())),
        },
    )


@login_required
@transaction.atomic
def positioned_template_form(request, pk=None):
    template = get_object_or_404(PositionedPrintTemplate, pk=pk) if pk else PositionedPrintTemplate()
    form = PositionedPrintTemplateForm(request.POST or None, request.FILES or None, instance=template)
    field_formset = PositionedPrintFieldFormSet(
        request.POST or None,
        instance=template,
        prefix="print_fields",
    )
    if request.method == "POST" and form.is_valid() and field_formset.is_valid():
        template = form.save()
        field_formset.instance = template
        field_formset.save()
        messages.success(request, f"已儲存列印範本：{template.name}。")
        return redirect("positioned_template_edit", pk=template.pk)
    sample_order = SalesOrder.objects.select_related(
        "source", "vehicle_model", "color", "allocated_vehicle", "operations"
    ).order_by("-created_at").first()
    return render(
        request,
        "sales/positioned_template_form.html",
        {
            "form": form,
            "field_formset": field_formset,
            "template_object": template,
            "sample_order": sample_order,
        },
    )


@login_required
def positioned_template_preview(request, pk, order_pk=None):
    template = get_object_or_404(PositionedPrintTemplate.objects.prefetch_related("fields"), pk=pk)
    orders = SalesOrder.objects.select_related(
        "source", "vehicle_model", "color", "allocated_vehicle", "operations"
    )
    order = get_object_or_404(orders, pk=order_pk) if order_pk else orders.order_by("-created_at").first()
    if not order:
        messages.error(request, "目前沒有可供預覽的訂單，請先建立一張訂單。")
        return redirect("positioned_template_edit", pk=pk)
    try:
        output = build_positioned_template_pdf(template, order)
    except (ValueError, OSError) as exc:
        messages.error(request, f"無法產生套表：{exc}")
        return redirect("positioned_template_edit", pk=pk)
    response = FileResponse(
        output,
        content_type="application/pdf",
        filename=f"{template.document_type}-{order.number}.pdf",
    )
    response["Cache-Control"] = "private, no-store"
    return _protect_private_response(response)


@login_required
@transaction.atomic
def positioned_template_delete(request, pk):
    template = get_object_or_404(PositionedPrintTemplate, pk=pk)
    if request.method == "POST":
        background = template.background_file
        label = template.name
        template.delete()
        if background:
            background.delete(save=False)
        messages.success(request, f"已刪除列印範本：{label}。")
    return redirect("positioned_template_list")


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


ACTIVE_TOGGLE_RESOURCES = {
    "accessory-product": (AccessoryProduct, "配件"),
    "accessory-category": (AccessoryCategory, "配件類別"),
    "dealer-reward-catalog-item": (DealerRewardCatalogItem, "車行獎勵品項"),
    "brand-registration-fee-rule": (BrandRegistrationFeeRule, "領牌與強制險規則"),
    "business-holiday": (BusinessHoliday, "工作日排除設定"),
    "dealer-volume-bonus": (DealerVolumeBonusRule, "台數獎金規則"),
    "incentive-campaign": (IncentiveCampaign, "原廠獎勵活動"),
    "dealer-reward-campaign": (DealerRewardCampaign, "車行獎勵活動"),
    "installment-company": (InstallmentCompany, "分期公司"),
    "subsidy-program": (SubsidyProgram, "補助方案"),
    "installment-plan": (InstallmentPlanVersion, "分期方案版本"),
    "positioned-print-template": (PositionedPrintTemplate, "列印範本"),
    "sales-source": (SalesSource, "通路"),
    "settlement-cost-rule": (VehicleSettlementCostRule, "車輛結算成本版本"),
    "vehicle-brand": (VehicleBrand, "車輛品牌"),
    "vehicle-model": (VehicleModel, "車型版本"),
    "vehicle-price-version": (VehiclePriceVersion, "售價版本"),
}


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def master_record_set_active(request, resource, pk):
    resource_config = ACTIVE_TOGGLE_RESOURCES.get(resource)
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
    if resource_config is None:
        if is_ajax:
            return JsonResponse(
                {"ok": False, "message": "不支援此項目的快速狀態切換。"},
                status=404,
            )
        raise Http404("不支援此項目的快速狀態切換。")

    model, resource_label = resource_config
    record = get_object_or_404(model.objects.select_for_update(), pk=pk)
    requested_state = request.POST.get("active", "")
    if requested_state not in {"0", "1"}:
        message = f"無法更新{resource_label}狀態，請重新操作。"
        if is_ajax:
            return JsonResponse({"ok": False, "message": message}, status=400)
        messages.error(request, message)
    else:
        active = requested_state == "1"
        if record.active != active:
            update_values = {"active": active}
            if any(field.name == "updated_at" for field in model._meta.fields):
                update_values["updated_at"] = timezone.now()
            model.objects.filter(pk=record.pk).update(**update_values)
            if model is VehicleModel:
                sync_catalog_entry(record.pk, active)
        item_name = str(record)
        message = f"{resource_label}「{item_name}」已{'啟用' if active else '停用'}。"
        if is_ajax:
            payload = {
                "ok": True,
                "active": active,
                "resource": resource,
                "pk": record.pk,
                "message": message,
            }
            if resource == "sales-source":
                # 依這筆通路自己的類型計算（T-210）：本店人員、網路平台頁的頁籤筆數不會被車行數字蓋掉。
                status_totals = SalesSource.objects.filter(
                    source_type=record.source_type
                ).aggregate(
                    active_count=Count("id", filter=Q(active=True)),
                    inactive_count=Count("id", filter=Q(active=False)),
                )
                payload["status_counts"] = {
                    "active": status_totals["active_count"],
                    "inactive": status_totals["inactive_count"],
                }
            if model is VehicleModel:
                payload["status_counts"] = {
                    "active": VehicleModel.objects.filter(active=True).count(),
                    "inactive": VehicleModel.objects.filter(active=False).count(),
                }
            return JsonResponse(payload)
        messages.success(request, message)

    next_url = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = reverse("data_maintenance")
    return redirect(next_url)


@login_required
@transaction.atomic
def vehicle_brand_list(request):
    editing = None
    edit_pk = request.GET.get("edit")
    if edit_pk:
        editing = get_object_or_404(VehicleBrand, pk=edit_pk)
    original_name = editing.name if editing else ""
    form = VehicleBrandForm(request.POST or None, instance=editing)
    if request.method == "POST" and form.is_valid():
        brand = form.save(commit=False)
        try:
            with transaction.atomic():
                if editing and original_name != brand.name:
                    rename_vehicle_brand_references(original_name, brand.name)
                brand.save()
        except IntegrityError:
            form.add_error(
                "name",
                "無法改名：既有車型或規則會與另一筆資料重複，請先檢查相關資料。",
            )
        else:
            messages.success(request, f"已儲存品牌：{brand.name}。")
            return redirect(keep_status(reverse("vehicle_brand_list"), request))
    brands = list(VehicleBrand.objects.select_related("parent").all())
    brands.sort(key=brand_tree_sort_key)
    status = requested_status(request.GET)
    tabs = status_tabs(request, status, item_status_counts(brands))
    brands = [brand for brand in brands if brand.active == (status == "active")]
    for brand in brands:
        brand.is_used = vehicle_brand_is_used(brand.name)
    return render(
        request,
        "sales/vehicle_brand_list.html",
        {"brands": brands, "form": form, "editing": editing, "status_tabs": tabs},
    )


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


@login_required
def installment_company_list(request):
    editing = None
    edit_pk = request.GET.get("edit")
    if edit_pk:
        editing = get_object_or_404(InstallmentCompany, pk=edit_pk)
    form = InstallmentCompanyForm(request.POST or None, instance=editing)
    show_editor = bool(
        editing or request.GET.get("new") == "1" or request.method == "POST"
    )
    if request.method == "POST" and form.is_valid():
        company = form.save()
        messages.success(request, f"已儲存分期公司：{company.name}。")
        return redirect(keep_status(reverse("installment_company_list"), request))
    status = requested_status(request.GET)
    return render(
        request,
        "sales/installment_company_list.html",
        {
            "companies": InstallmentCompany.objects.filter(active=status == "active").annotate(
                option_count=Count("plan_options", distinct=True),
                order_count=Count("orders", distinct=True),
            ),
            "status_tabs": status_tabs(request, status, queryset_status_counts(InstallmentCompany.objects.all())),
            "form": form,
            "editing": editing,
            "show_editor": show_editor,
        },
    )


@login_required
@require_http_methods(["POST"])
def installment_company_quick_create(request):
    name = request.POST.get("name", "").strip()
    existing = (
        InstallmentCompany.objects.filter(name__iexact=name).first()
        if name
        else None
    )
    if existing:
        if not existing.active:
            return JsonResponse(
                {
                    "ok": False,
                    "errors": {
                        "name": [
                            "這家公司已存在但目前停用，請到「分期公司」維護頁重新啟用。"
                        ]
                    },
                },
                status=409,
            )
        return JsonResponse(
            {
                "ok": True,
                "created": False,
                "company": {"id": existing.pk, "name": existing.name},
            }
        )

    form = InstallmentCompanyForm(
        {
            "name": name,
            "customer_service_phone": request.POST.get(
                "customer_service_phone", ""
            ).strip(),
            "active": True,
            "note": "",
        }
    )
    if not form.is_valid():
        return JsonResponse(
            {"ok": False, "errors": form.errors.get_json_data()}, status=400
        )
    try:
        company = form.save()
    except IntegrityError:
        company = InstallmentCompany.objects.filter(name__iexact=name).first()
        if company and company.active:
            return JsonResponse(
                {
                    "ok": True,
                    "created": False,
                    "company": {"id": company.pk, "name": company.name},
                }
            )
        return JsonResponse(
            {"ok": False, "errors": {"name": [{"message": "公司名稱已被使用。"}]}},
            status=409,
        )
    return JsonResponse(
        {
            "ok": True,
            "created": True,
            "company": {"id": company.pk, "name": company.name},
        },
        status=201,
    )


@login_required
@transaction.atomic
def vehicle_installment_plan_list(request, model_pk):
    vehicle_model = get_object_or_404(VehicleModel, pk=model_pk)
    today = timezone.localdate()
    editing = None
    edit_pk = request.POST.get("plan_id") or request.GET.get("edit")
    if edit_pk:
        editing = get_object_or_404(
            InstallmentPlanVersion, pk=edit_pk, vehicle_model=vehicle_model
        )
    plan = editing or InstallmentPlanVersion(vehicle_model=vehicle_model)
    post_data = request.POST or None
    prefill_initial, prefill_version = (None, None)
    option_initial = []
    if request.method == "GET" and not editing:
        # 新增版本預填目前有效方案的各期數，生效日預設今天。
        prefill_initial, prefill_version = vehicle_model_copy.prefill_initial("installment", vehicle_model.pk)
        option_initial = vehicle_model_copy.installment_option_initial(prefill_version)
    form = InstallmentPlanVersionForm(post_data, instance=plan, prefix="plan", initial=prefill_initial)
    option_formset = InstallmentPlanOptionFormSet(
        post_data, instance=plan, prefix="options", initial=option_initial or None
    )
    if option_initial:
        option_formset.extra = len(option_initial)
    elif request.method == "GET" and not (plan.pk and plan.options.exists()):
        # 新版本或尚未設定期數的版本，提供第一列方便開始填寫；
        # 已有期數時只呈現實際資料，避免讓使用者誤以為尚有一筆未完成。
        option_formset.extra = 1
    if request.method == "POST" and form.is_valid() and option_formset.is_valid():
        plan = form.save(commit=False)
        plan.vehicle_model = vehicle_model
        plan.save()
        option_formset.instance = plan
        option_formset.save()
        messages.success(request, "分期方案版本已儲存。")
        return redirect(
            f"{reverse('vehicle_installment_plan_list', args=[vehicle_model.pk])}"
            f"?{'' if plan.active else 'status=inactive&'}edit={plan.pk}&saved=1"
        )
    plans = list(
        vehicle_model.installment_plan_versions.prefetch_related(
            "options__company"
        )
    )
    current_plan = resolve_installment_plan_version(vehicle_model.pk, today)
    status = requested_status(request.GET)
    editing_options = list(editing.options.select_related("company")) if editing else []
    editing_lifecycle = None
    if editing:
        if not editing.active:
            editing_lifecycle = {
                "key": "inactive",
                "label": "已儲存，目前停用",
                "detail": "這個版本不會自動套用到新訂單。",
            }
        elif current_plan and current_plan.pk == editing.pk:
            editing_lifecycle = {
                "key": "current",
                "label": "已儲存，目前生效中",
                "detail": "符合有效日期的新訂單會自動套用這個版本。",
            }
        elif editing.effective_from > today:
            editing_lifecycle = {
                "key": "scheduled",
                "label": "已儲存，等待生效",
                "detail": f"將於 {editing.effective_from:%Y/%m/%d} 起套用到符合日期的新訂單。",
            }
        elif editing.effective_to and editing.effective_to < today:
            editing_lifecycle = {
                "key": "expired",
                "label": "已儲存，效期已結束",
                "detail": "這個版本保留供歷史訂單查閱，不會再套用到新訂單。",
            }
        else:
            editing_lifecycle = {
                "key": "superseded",
                "label": "已儲存，已有較新版本生效",
                "detail": "這個版本仍會依原有效日期保留，不會覆蓋目前版本。",
            }
    return render(
        request,
        "sales/installment_plan_list.html",
        {
            "vehicle_model": vehicle_model,
            "plans": plans,
            # 歷史版本分「啟用中／已停用」頁籤（T-209）；版面判斷仍看全部版本。
            "listed_plans": [plan for plan in plans if plan.active == (status == "active")],
            "status_tabs": status_tabs(request, status, item_status_counts(plans)),
            "form": form,
            "option_formset": option_formset,
            "editing": editing,
            "editing_options": editing_options,
            "editing_lifecycle": editing_lifecycle,
            "saved_confirmation": bool(editing and request.GET.get("saved") == "1"),
            "current_plan": current_plan,
            "today": today,
            "prefill_version": prefill_version,
        },
    )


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


@login_required
def legacy_import_list(request):
    from .services.profit_access import can_view_profit
    # 檢查預覽含 Excel 原始財務欄位，需要淨利權限（UAT U-10 方案 B）：上傳前就說明並擋下，不先建立批次。
    upload_blocked = not can_view_profit(request)
    form = LegacyImportUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and upload_blocked:
        messages.error(request, "未上傳：這個帳號缺「查看淨利」權限，看不到上傳後的檢查預覽。請 admin 到帳號管理 › 畫面權限勾選「查看淨利」。")
        return redirect("legacy_import_list")
    if request.method == "POST" and form.is_valid():
        uploaded = form.cleaned_data["source_file"]
        batch = form.save(commit=False)
        batch.original_filename = uploaded.name
        batch.file_size = uploaded.size
        batch.file_sha256 = file_sha256(uploaded)
        batch.uploaded_by = _editing_name(request.user)
        batch.save()
        try:
            is_operations = batch.import_type == LegacyImportBatch.ImportType.OPERATIONS
            build_import_preview(batch, sheets=form.cleaned_data["sheets"] if is_operations else None)
        except Exception as exc:
            logger.exception("建立歷史資料匯入預覽失敗")
            batch.status = LegacyImportBatch.Status.FAILED
            batch.result_summary = {"error": str(exc)}
            batch.save(update_fields=["status", "result_summary", "updated_at"])
            messages.error(request, f"檔案解析失敗：{exc}")
        else:
            messages.success(request, "檔案已解析，請先檢查預覽與衝突報告再確認匯入。")
        return redirect("legacy_import_detail", pk=batch.pk)
    show_archived = request.GET.get("archived") == "1"
    batches = LegacyImportBatch.objects.all()
    batches = batches.filter(archived_at__isnull=not show_archived)
    return render(
        request,
        "sales/legacy_import_list.html",
        {"form": form, "batches": batches[:50], "show_archived": show_archived, "upload_blocked": upload_blocked},
    )


@login_required
def legacy_import_detail(request, pk):
    batch = get_object_or_404(LegacyImportBatch, pk=pk)
    if (
        batch.status == LegacyImportBatch.Status.PREVIEW
        and (batch.preview_summary or {}).get("parser_schema_version", 0)
        < PREVIEW_SCHEMA_VERSION
    ):
        revalidate_import_batch(batch)
        batch.refresh_from_db()
    rows = batch.rows.all()
    action = request.GET.get("action", "")
    if action in {value for value, _ in LegacyImportRow.Action.choices}:
        rows = rows.filter(action=action)
    search_query = request.GET.get("q", "").strip()
    if search_query:
        normalized_query = normalize_vehicle_model_master_value(search_query)
        normalized_identifier = normalize_vehicle_identifier(search_query) or ""
        matching_models = VehicleModel.objects.filter(
            Q(brand__icontains=search_query)
            | Q(name__icontains=search_query)
            | Q(model_number__icontains=search_query)
            | Q(factory_model_codes__code__icontains=search_query)
        ).distinct().values_list("pk", "name", "model_number")
        matching_model_ids = []
        matching_model_aliases = set()
        for model_id, name, model_number in matching_models:
            matching_model_ids.append(model_id)
            matching_model_aliases.update(
                normalize_vehicle_model_master_value(value)
                for value in (name, model_number)
                if value
            )
        matching_model_aliases.update(
            normalize_vehicle_model_master_value(value)
            for value in VehicleModel.objects.filter(pk__in=matching_model_ids)
            .values_list("factory_model_codes__code", flat=True)
            .distinct()
            if value
        )
        mapped_source_values = set(
            LegacyImportMasterMapping.objects.filter(
                mapping_type=LegacyImportMasterMapping.MappingType.VEHICLE_MODEL,
                vehicle_model_id__in=matching_model_ids,
            ).values_list("source_value", flat=True)
        )
        source_model_values = set(
            batch.rows.exclude(mapped_data__model_number="").values_list(
                "mapped_data__model_number", flat=True
            )
        )
        matching_source_models = {
            value
            for value in source_model_values
            if value
            and (
                normalized_query in normalize_vehicle_model_master_value(value)
                or normalize_vehicle_model_master_value(value)
                in matching_model_aliases
            )
        }
        matching_source_models.update(mapped_source_values)
        search_filter = (
            Q(mapped_data__model_number__in=matching_source_models)
            | Q(mapped_data__owner_name__icontains=search_query)
            | Q(mapped_data__plate_number__icontains=search_query)
            | Q(mapped_data__color__icontains=search_query)
            | Q(mapped_data__dealer_name__icontains=search_query)
            | Q(mapped_data__dealer_name_raw__icontains=search_query)
            | Q(mapped_data__name__icontains=search_query)
            | Q(mapped_data__contact_name__icontains=search_query)
        )
        transaction_aliases = {
            "一般新車": SalesOrder.TransactionType.REGULAR_NEW,
            "領牌車": SalesOrder.TransactionType.REGISTERED,
            "試乘車": SalesOrder.TransactionType.TEST_RIDE,
            "中獎車": SalesOrder.TransactionType.PRIZE,
            "中古車交易": SalesOrder.TransactionType.USED,
        }
        for label, value in transaction_aliases.items():
            if search_query in label:
                search_filter |= Q(mapped_data__transaction_type=value)
        if normalized_identifier:
            search_filter |= Q(mapped_data__identifier__icontains=normalized_identifier)
        rows = rows.filter(search_filter)
    filtered_rows = rows
    page = Paginator(rows, 100).get_page(request.GET.get("page"))
    for preview_row in page.object_list:
        preview_row.display_messages = [
            friendly_import_message(message) for message in preview_row.messages
        ]
    editing_row = None
    correction_form = None
    editing_id = request.GET.get("edit", "")
    if editing_id:
        candidate = get_object_or_404(batch.rows.prefetch_related("corrections"), pk=editing_id)
        can_edit_candidate = batch.status == LegacyImportBatch.Status.PREVIEW or (
            batch.status == LegacyImportBatch.Status.COMPLETED
            and candidate.action == LegacyImportRow.Action.ERROR
            and not candidate.committed_model
        )
        if can_edit_candidate:
            editing_row = candidate
            correction_form = LegacyImportRowCorrectionForm(row=editing_row)
    conflict_groups = []
    if action == LegacyImportRow.Action.CONFLICT:
        grouped = {}
        from sales.services.import_order_review import REVIEW_MESSAGES
        for conflict_row in filtered_rows:
            conflict_row.needs_order_review = bool(REVIEW_MESSAGES.intersection(conflict_row.messages or []))
            comparison_key = (
                conflict_row.mapped_data.get("identifier")
                if conflict_row.sheet_name == "銷貨"
                else conflict_row.natural_key
            )
            key = (conflict_row.sheet_name, comparison_key)
            grouped.setdefault(key, []).append(conflict_row)
        conflict_groups = [
            {"sheet_name": key[0], "comparison_key": key[1], "rows": group_rows}
            for key, group_rows in grouped.items()
        ]
    counts = {value: 0 for value, _label in LegacyImportRow.Action.choices}
    for item in batch.rows.values("action").annotate(total=Count("id")):
        counts[item["action"]] = item["total"]
    unresolved_count = counts.get("conflict", 0) + counts.get("error", 0)
    action_labels = dict(LegacyImportRow.Action.choices)
    # 與既有訂單比對（疑似重複、號碼已屬他人、匯入後 Excel 改動）。
    from sales.services import import_order_review
    review_ids = [
        item.pk for item in batch.rows.filter(sheet_name="銷貨").only("pk", "messages")
        if import_order_review.REVIEW_MESSAGES.intersection(item.messages or [])
    ]
    order_reviews = []
    if request.GET.get("review") == "orders" and review_ids:
        order_reviews = import_order_review.row_reviews(
            list(batch.rows.filter(pk__in=review_ids).order_by("source_row"))
        )
    master_workspace = {"models": [], "sources": [], "total": 0}
    master_unresolved_count = 0
    if (
        batch.status == LegacyImportBatch.Status.PREVIEW
        and batch.import_type == LegacyImportBatch.ImportType.OPERATIONS
    ):
        master_workspace = build_import_master_workspace(batch)
        master_unresolved_count = master_workspace["total"]
    return render(
        request,
        "sales/legacy_import_detail.html",
        {
            "batch": batch,
            "rows": page.object_list,
            "page_obj": page,
            "selected_action": action,
            "selected_action_label": action_labels.get(action, "全部資料"),
            "search_query": search_query,
            "counts": counts,
            "unresolved_count": unresolved_count,
            "master_unresolved_count": master_unresolved_count,
            "can_confirm": (
                batch.status == LegacyImportBatch.Status.PREVIEW
                and unresolved_count == 0
                and master_unresolved_count == 0
            ),
            "can_resume": (
                batch.status == LegacyImportBatch.Status.FAILED
                and batch.processing_started_at is not None
                and unresolved_count == 0
            ),
            "processing_percent": (
                min(100, int(batch.processing_completed * 100 / batch.processing_total))
                if batch.processing_total
                else 0
            ),
            "conflict_groups": conflict_groups,
            "order_review_count": len(review_ids),
            "order_reviews": order_reviews,
            "show_order_review": request.GET.get("review") == "orders",
            "editing_row": editing_row,
            "correction_form": correction_form,
            "master_workspace": master_workspace,
            "vehicle_model_link_form": LegacyVehicleModelLinkForm(prefix="model-link"),
            "sales_source_link_form": LegacySalesSourceLinkForm(prefix="source-link"),
            "vehicle_model_quick_form": LegacyVehicleModelQuickCreateForm(prefix="model-create"),
            "sales_source_quick_form": LegacySalesSourceQuickCreateForm(prefix="source-create"),
        },
    )


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def legacy_import_master_resolve(request, pk, mapping_type):
    batch = get_object_or_404(
        LegacyImportBatch.objects.select_for_update(),
        pk=pk,
        status=LegacyImportBatch.Status.PREVIEW,
        import_type=LegacyImportBatch.ImportType.OPERATIONS,
    )
    type_config = {
        LegacyImportMasterMapping.MappingType.VEHICLE_MODEL: (
            "unmapped_models",
            "車型",
        ),
        LegacyImportMasterMapping.MappingType.SALES_SOURCE: (
            "unmapped_sources",
            "通路",
        ),
    }
    if mapping_type not in type_config:
        raise Http404("不支援的主檔類型")
    validation_key, type_label = type_config[mapping_type]
    if request.POST.get("resolution_action") == "ignore_all":
        try:
            expected = int(request.POST.get("expected_count", ""))
        except ValueError:
            expected = -1
        try:
            kept = ignore_all_unmapped(batch, mapping_type, _editing_name(request.user), expected)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"已將其餘 {kept} 個{type_label}全部保留為歷史文字，不建立主檔；需要時可從「已保留的項目」改回。")
        return redirect(f"{reverse('legacy_import_detail', args=[batch.pk])}#master-data-workspace")
    source_value = request.POST.get("source_value", "").strip()
    unresolved_values = (
        (batch.preview_summary or {}).get("validation", {}).get(validation_key, [])
    )
    normalize_unresolved = (
        normalize_vehicle_model_master_value
        if mapping_type == LegacyImportMasterMapping.MappingType.VEHICLE_MODEL
        else normalize_legacy_master_value
    )
    unresolved_keys = {normalize_unresolved(value) for value in unresolved_values}
    if normalize_unresolved(source_value) not in unresolved_keys:
        messages.info(request, f"「{source_value or type_label}」已由其他操作處理，清單已更新。")
        return redirect(
            f"{reverse('legacy_import_detail', args=[batch.pk])}#master-data-workspace"
        )

    action = request.POST.get("resolution_action", "")
    actor_name = _editing_name(request.user)
    try:
        if action == "link":
            if mapping_type == LegacyImportMasterMapping.MappingType.VEHICLE_MODEL:
                form = LegacyVehicleModelLinkForm(request.POST, prefix="model-link")
                if not form.is_valid():
                    raise ValueError(_form_error_text(form))
                target = form.cleaned_data["vehicle_model"]
                save_import_master_mapping(
                    mapping_type=mapping_type,
                    source_value=source_value,
                    actor_name=actor_name,
                    vehicle_model=target,
                )
            else:
                form = LegacySalesSourceLinkForm(request.POST, prefix="source-link")
                if not form.is_valid():
                    raise ValueError(_form_error_text(form))
                target = form.cleaned_data["sales_source"]
                save_import_master_mapping(
                    mapping_type=mapping_type,
                    source_value=source_value,
                    actor_name=actor_name,
                    sales_source=target,
                )
            success_text = f"已將「{source_value}」對應至「{target}」。"
        elif action == "create":
            if mapping_type == LegacyImportMasterMapping.MappingType.VEHICLE_MODEL:
                form = LegacyVehicleModelQuickCreateForm(request.POST, prefix="model-create")
                if not form.is_valid():
                    raise ValueError(_form_error_text(form))
                target = form.save()
                save_import_master_mapping(
                    mapping_type=mapping_type,
                    source_value=source_value,
                    actor_name=actor_name,
                    vehicle_model=target,
                    note="由歷史匯入補齊工作台快速建立",
                )
            else:
                form = LegacySalesSourceQuickCreateForm(request.POST, prefix="source-create")
                if not form.is_valid():
                    raise ValueError(_form_error_text(form))
                target = form.save()
                save_import_master_mapping(
                    mapping_type=mapping_type,
                    source_value=source_value,
                    actor_name=actor_name,
                    sales_source=target,
                    note="由歷史匯入補齊工作台快速建立",
                )
            success_text = f"已建立「{target}」，並完成「{source_value}」的對應。"
        elif action == "ignore":
            save_import_master_mapping(
                mapping_type=mapping_type,
                source_value=source_value,
                actor_name=actor_name,
                ignored=True,
                note=request.POST.get("note", ""),
            )
            success_text = f"已將「{source_value}」標記為保留歷史文字，不建立{type_label}主檔。"
        else:
            raise ValueError("請選擇對應、快速新增或保留歷史文字。")
        summary = revalidate_import_batch(batch)
    except (ValueError, ValidationError, IntegrityError) as exc:
        messages.error(request, f"無法處理「{source_value}」：{exc}")
    else:
        remaining = len(summary["validation"].get(validation_key, []))
        messages.success(request, f"{success_text} 尚有 {remaining} 個未對應{type_label}。")
    return redirect(
        f"{reverse('legacy_import_detail', args=[batch.pk])}#master-data-workspace"
    )


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def legacy_import_master_restore(request, pk, mapping_type):
    batch = get_object_or_404(
        LegacyImportBatch.objects.select_for_update(),
        pk=pk,
        status=LegacyImportBatch.Status.PREVIEW,
        import_type=LegacyImportBatch.ImportType.OPERATIONS,
    )
    if mapping_type not in (
        LegacyImportMasterMapping.MappingType.VEHICLE_MODEL,
        LegacyImportMasterMapping.MappingType.SALES_SOURCE,
    ):
        raise Http404("不支援的主檔類型")
    source_value = request.POST.get("source_value", "").strip()
    try:
        restore_ignored_mapping(batch, mapping_type, source_value)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"已將「{source_value}」改回待處理，可以重新對應、新增或再次保留。")
    return redirect(f"{reverse('legacy_import_detail', args=[batch.pk])}#master-data-workspace")


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def legacy_import_row_decide(request, pk, row_pk):
    batch = get_object_or_404(LegacyImportBatch.objects.select_for_update(), pk=pk)
    row = get_object_or_404(batch.rows.select_for_update(), pk=row_pk)
    replacement_order = request.POST.get("replacement_order")
    date_order = request.POST.get("date_order")
    if replacement_order or date_order:
        from sales.services.historical_replacement import require_admin
        require_admin(request.user)
    form = LegacyImportRowCorrectionForm(request.POST, row=row)
    if not form.is_valid():
        rows = batch.rows.filter(action=row.action)
        page = Paginator(rows, 100).get_page(1)
        for preview_row in page.object_list:
            preview_row.display_messages = [
                friendly_import_message(message) for message in preview_row.messages
            ]
        counts = {value: 0 for value, _label in LegacyImportRow.Action.choices}
        for item in batch.rows.values("action").annotate(total=Count("id")):
            counts[item["action"]] = item["total"]
        return render(
            request,
            "sales/legacy_import_detail.html",
            {
                "batch": batch,
                "rows": page.object_list,
                "page_obj": page,
                "selected_action": row.action,
                "selected_action_label": row.get_action_display(),
                "search_query": "",
                "counts": counts,
                "unresolved_count": counts.get("conflict", 0) + counts.get("error", 0),
                "can_confirm": False,
                "conflict_groups": [],
                "editing_row": row,
                "correction_form": form,
                "master_workspace": {"models": [], "sources": [], "total": 0},
                "vehicle_model_link_form": LegacyVehicleModelLinkForm(prefix="model-link"),
                "sales_source_link_form": LegacySalesSourceLinkForm(prefix="source-link"),
                "vehicle_model_quick_form": LegacyVehicleModelQuickCreateForm(prefix="model-create"),
                "sales_source_quick_form": LegacySalesSourceQuickCreateForm(prefix="source-create"),
            },
            status=400,
        )
    try:
        if batch.status == LegacyImportBatch.Status.COMPLETED:
            if replacement_order and date_order:
                raise ValueError("改期與換買家不能同時執行，請重新核對。")
            if (replacement_order or date_order) and form.cleaned_data["decision"] != "correct":
                raise ValueError("核對流程不能同時選擇不匯入此列，請確認處理方式。")
            if form.cleaned_data["decision"] == "correct" and request.user.is_superuser and request.user.username == "admin":
                from sales.services.historical_replacement import prepare_replacement_review
                if not replacement_order:
                    target_order = prepare_replacement_review(row=row, mapping=form.cleaned_mapping(),
                        reason=form.cleaned_data["reason"], user=request.user, order_id=date_order, review_kind="date")
                    if target_order:
                        messages.info(request, "已保存本列與說明，請核對領牌改期；尚未修改原訂單或新增資料。")
                        return redirect("historical_date_change", pk=batch.pk, row_pk=row.pk, order_pk=target_order.pk)
                target_order = prepare_replacement_review(row=row, mapping=form.cleaned_mapping(),
                    reason=form.cleaned_data["reason"], user=request.user, order_id=replacement_order)
                if target_order:
                    messages.info(request, "已保存本頁資料與說明。下一步核對原／新買家；尚未取消、退款或補匯。")
                    return redirect("historical_buyer_replacement", pk=batch.pk, row_pk=row.pk, order_pk=target_order.pk)
            retry_result = retry_completed_import_row(
                row,
                form.cleaned_mapping(),
                form.cleaned_data["decision"],
                form.cleaned_data["reason"],
                _editing_name(request.user),
            )
            if not retry_result["ok"]:
                messages.error(request, f"仍無法匯入 Excel 第 {row.source_row} 列：{retry_result['error']}")
                return redirect(
                    f"{reverse('legacy_import_detail', args=[batch.pk])}?action=error&edit={row.pk}#row-editor"
                )
            if retry_result["excluded"]:
                messages.success(request, f"已排除 Excel 第 {row.source_row} 列，不影響其他已匯入資料。")
            else:
                messages.success(request, f"已修正並補匯 Excel 第 {row.source_row} 列。")
            if batch.rows.filter(action=LegacyImportRow.Action.ERROR).exists():
                return redirect(f"{reverse('legacy_import_detail', args=[batch.pk])}?action=error#row-preview")
            return redirect("legacy_import_detail", pk=batch.pk)
        summary = apply_import_row_decision(
            row,
            form.cleaned_mapping(),
            form.cleaned_data["decision"],
            form.cleaned_data["reason"],
            _editing_name(request.user),
        )
    except ValueError as exc:
        messages.error(request, str(exc))
        if batch.status == LegacyImportBatch.Status.COMPLETED:
            return redirect(f"{reverse('legacy_import_detail', args=[batch.pk])}?action=error&edit={row.pk}#row-editor")
    else:
        remaining = summary["counts"].get("conflict", 0) + summary["counts"].get("error", 0)
        if form.cleaned_data["decision"] == "exclude":
            messages.success(request, f"已排除 {row.sheet_name}第 {row.source_row} 列；尚有 {remaining} 筆問題待處理。")
        else:
            messages.success(request, f"已儲存修正並重新驗證；尚有 {remaining} 筆問題待處理。")
    remaining_action = "conflict" if batch.rows.filter(action="conflict").exists() else "error"
    if not batch.rows.filter(action__in=["conflict", "error"]).exists():
        return redirect("legacy_import_detail", pk=batch.pk)
    return redirect(f"{reverse('legacy_import_detail', args=[batch.pk])}?action={remaining_action}#issue-review")


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def legacy_import_delete(request, pk):
    batch = get_object_or_404(LegacyImportBatch.objects.select_for_update(), pk=pk)
    if batch.status in {LegacyImportBatch.Status.PROCESSING, LegacyImportBatch.Status.COMPLETED}:
        if batch.status == LegacyImportBatch.Status.PROCESSING:
            messages.error(request, "背景匯入正在執行，為避免資料不完整，目前不能刪除此批次。")
            return redirect("legacy_import_detail", pk=batch.pk)
        messages.error(request, "已完成匯入的批次不能直接刪除，避免破壞正式訂單與庫存。")
        return redirect("legacy_import_detail", pk=batch.pk)
    filename = batch.original_filename
    stored_name = batch.source_file.name
    storage = batch.source_file.storage
    batch.delete()
    if stored_name:
        transaction.on_commit(lambda: storage.delete(stored_name))
    messages.success(request, f"已刪除匯入批次：{filename}。正式資料未受影響。")
    return redirect("legacy_import_list")


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def legacy_import_source_delete(request, pk):
    """刪除已完成批次的原始 Excel（使用者 2026-11-06「全部都改成可以刪除修改」）：正式資料與逐列結果都不變，
    批次頁照常開；誰、何時、原檔名記在批次的處理紀錄。未完成的批次重新預覽會讀原始檔，請改用「刪除此批次」。"""
    batch = get_object_or_404(LegacyImportBatch.objects.select_for_update(), pk=pk)
    if batch.status != LegacyImportBatch.Status.COMPLETED:
        messages.error(request, "尚未完成匯入的批次還會用到原始檔，請改用「刪除此批次」。")
        return redirect("legacy_import_detail", pk=batch.pk)
    stored_name = batch.source_file.name
    if not stored_name:
        messages.info(request, "原始檔已經刪除。")
        return redirect("legacy_import_detail", pk=batch.pk)
    storage = batch.source_file.storage
    batch.source_file = ""
    batch.result_summary = {**(batch.result_summary or {}), "source_file_deleted": {
        "by": _editing_name(request.user), "at": timezone.now().isoformat(), "filename": batch.original_filename,
    }}
    batch.save(update_fields=["source_file", "result_summary", "updated_at"])
    transaction.on_commit(lambda: storage.delete(stored_name))
    messages.success(request, f"已刪除原始檔：{batch.original_filename}。匯入結果與正式資料不受影響。")
    return redirect("legacy_import_detail", pk=batch.pk)


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def legacy_import_source_replace(request, pk):
    """替換已完成批次的原始 Excel（使用者 2026-11-06 選擇開放）：只換存檔，絕不重新匯入、不動正式資料；
    誰、何時、舊檔名記在批次，之後這個批次也不能再重新處理（build_import_preview 會擋下）。"""
    from sales.services.upload_validation import validate_excel_upload

    batch = get_object_or_404(LegacyImportBatch.objects.select_for_update(), pk=pk)
    if batch.status != LegacyImportBatch.Status.COMPLETED:
        messages.error(request, "尚未完成匯入的批次請改用「刪除此批次」後重新上傳。")
        return redirect("legacy_import_detail", pk=batch.pk)
    upload = request.FILES.get("source_file")
    if not upload:
        messages.error(request, "請先選擇要替換的 Excel 檔案。")
        return redirect("legacy_import_detail", pk=batch.pk)
    try:
        validate_excel_upload(upload)
    except ValidationError as exc:
        messages.error(request, "原始檔替換失敗：" + " ".join(exc.messages))
        return redirect("legacy_import_detail", pk=batch.pk)
    previous_name = batch.source_file.name
    summary = dict(batch.result_summary or {})
    current_name = (summary.get("source_file_replacements") or [{}])[-1].get("new_filename") or batch.original_filename
    summary["source_file_replacements"] = [*summary.get("source_file_replacements", []), {
        "by": _editing_name(request.user), "at": timezone.now().isoformat(),
        "old_filename": current_name, "new_filename": upload.name,
    }]
    summary.pop("source_file_deleted", None)
    batch.source_file = upload
    batch.result_summary = summary
    batch.save(update_fields=["source_file", "result_summary", "updated_at"])
    _schedule_model_file_cleanup(LegacyImportBatch, "source_file", previous_name)
    messages.success(request, f"已替換原始檔為「{upload.name}」。已匯入的資料不受影響，也不會重新匯入。")
    return redirect("legacy_import_detail", pk=batch.pk)


@login_required
@require_http_methods(["POST"])
def legacy_import_archive(request, pk):
    batch = get_object_or_404(LegacyImportBatch, pk=pk)
    if batch.status != LegacyImportBatch.Status.COMPLETED:
        messages.error(request, "只有已完成匯入的批次需要封存。")
        return redirect("legacy_import_detail", pk=batch.pk)
    batch.archived_at = timezone.now()
    batch.archived_by = _editing_name(request.user)
    batch.save(update_fields=["archived_at", "archived_by", "updated_at"])
    messages.success(request, "匯入紀錄已封存；正式資料與稽核紀錄仍完整保留。")
    return redirect("legacy_import_list")


@login_required
@require_http_methods(["POST"])
def legacy_import_restore(request, pk):
    batch = get_object_or_404(LegacyImportBatch, pk=pk)
    batch.archived_at = None
    batch.archived_by = ""
    batch.save(update_fields=["archived_at", "archived_by", "updated_at"])
    messages.success(request, "匯入紀錄已恢復顯示。")
    return redirect("legacy_import_detail", pk=batch.pk)


@login_required
@require_http_methods(["POST"])
def legacy_import_confirm(request, pk):
    actor_name = _editing_name(request.user)
    previous_status = None
    with transaction.atomic():
        batch = get_object_or_404(LegacyImportBatch.objects.select_for_update(), pk=pk)
        if batch.status == LegacyImportBatch.Status.PROCESSING:
            messages.info(request, "這個批次已在背景匯入，不需要重複送出。")
            return redirect("legacy_import_detail", pk=pk)
        if batch.status not in {LegacyImportBatch.Status.PREVIEW, LegacyImportBatch.Status.FAILED}:
            messages.error(request, "這個批次已完成，不能重複匯入。")
            return redirect("legacy_import_detail", pk=pk)
        if batch.status == LegacyImportBatch.Status.FAILED and not batch.processing_started_at:
            messages.error(request, "這是檔案解析錯誤，請修正 Excel 後重新上傳。")
            return redirect("legacy_import_detail", pk=pk)
        unresolved = batch.rows.filter(
            action__in=[LegacyImportRow.Action.CONFLICT, LegacyImportRow.Action.ERROR]
        ).count()
        if unresolved:
            messages.error(request, f"尚有 {unresolved} 筆衝突或錯誤資料，請先修正或排除。")
            return redirect("legacy_import_detail", pk=pk)
        # 已開始匯入後的續跑不再檢查；只擋第一次確認，避免誤產生佔位車型與空白來源。
        pending_masters = unresolved_master_count(batch) if batch.status == LegacyImportBatch.Status.PREVIEW else 0
        if pending_masters:
            messages.error(
                request,
                f"還有 {pending_masters} 個車型或通路沒有處理，請在「待補主檔工作台」逐筆對應、新增或保留歷史文字後再匯入。",
            )
            return redirect(f"{reverse('legacy_import_detail', args=[pk])}#master-data-workspace")
        previous_status = batch.status
        total = batch.rows.count()
        batch.status = LegacyImportBatch.Status.PROCESSING
        batch.processing_started_at = timezone.now()
        batch.processing_finished_at = None
        batch.processing_heartbeat_at = timezone.now()
        batch.processing_error = ""
        batch.processing_total = total
        batch.processing_completed = 0
        batch.processing_job_id = ""
        batch.save(
            update_fields=[
                "status",
                "processing_started_at",
                "processing_finished_at",
                "processing_heartbeat_at",
                "processing_error",
                "processing_total",
                "processing_completed",
                "processing_job_id",
                "updated_at",
            ]
        )
    job_id = f"legacy-import-{batch.pk}-{uuid.uuid4().hex[:12]}"
    try:
        queue = django_rq.get_queue("imports")
        job = queue.enqueue(
            run_legacy_import_job,
            str(batch.pk),
            actor_name,
            job_timeout=3600,
            job_id=job_id,
        )
    except Exception:
        logger.exception("無法排入歷史資料背景匯入", extra={"batch_id": str(batch.pk)})
        LegacyImportBatch.objects.filter(
            pk=batch.pk,
            status=LegacyImportBatch.Status.PROCESSING,
            processing_job_id="",
        ).update(
            status=previous_status,
            processing_error="無法啟動背景匯入，請稍後再試。",
            processing_finished_at=timezone.now(),
            updated_at=timezone.now(),
        )
        messages.error(request, "無法啟動背景匯入，資料尚未寫入，請稍後再試。")
    else:
        LegacyImportBatch.objects.filter(pk=batch.pk).update(
            processing_job_id=getattr(job, "id", job_id) or job_id,
            updated_at=timezone.now(),
        )
        messages.success(request, "已開始背景匯入。你可以留在此頁查看進度，也可以先處理其他工作。")
    return redirect("legacy_import_detail", pk=pk)


@login_required
def legacy_import_status(request, pk):
    batch = get_object_or_404(LegacyImportBatch, pk=pk)
    total = batch.processing_total
    completed = min(batch.processing_completed, total) if total else batch.processing_completed
    percent = min(100, int(completed * 100 / total)) if total else 0
    return JsonResponse(
        {
            "status": batch.status,
            "status_label": batch.get_status_display(),
            "total": total,
            "completed": completed,
            "percent": percent,
            "result": batch.result_summary or {},
            "error": batch.processing_error,
            "finished": batch.status in {LegacyImportBatch.Status.COMPLETED, LegacyImportBatch.Status.FAILED},
        }
    )


def _same_customer(value):
    """客戶歸戶條件（使用者 2026-11-13 T-156）：有證號以證號歸戶（不變）；證號空白改以「姓名＋電話」歸戶，
    不把所有沒填證號的訂單併成同一位客戶。value(欄位名) 回傳比對值（OuterRef 或某張訂單的欄位值）。"""
    return Q(owner_id_number=value("owner_id_number")) & (
        ~Q(owner_id_number="") | Q(owner_name=value("owner_name"), owner_phone=value("owner_phone"))
    )


def _customer_count(orders):
    """客戶數：有證號依證號、證號空白依姓名＋電話各算一位（與客戶列表同一歸戶規則）。"""
    return (
        orders.exclude(owner_id_number="").values("owner_id_number").distinct().count()
        + orders.filter(owner_id_number="").values("owner_name", "owner_phone").distinct().count()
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


def _session_key(request):
    if not request.session.session_key:
        request.session.create()
    return request.session.session_key


def _claim_edit_lock(instance, request, timeout):
    session_key = _session_key(request)
    now = timezone.now()
    active_elsewhere = bool(
        instance.editing_session
        and instance.editing_session != session_key
        and instance.editing_at
        and instance.editing_at >= now - timeout
    )
    if active_elsewhere:
        return False
    instance.editing_session = session_key
    instance.editing_by = _editing_name(request.user)
    instance.editing_at = now
    instance.save(
        update_fields=["editing_session", "editing_by", "editing_at"]
    )
    return True


def _vehicle_rate_data():
    from sales.services.registration_fee import insurance_period_options

    models = list(VehicleModel.objects.filter(active=True).only(
        "id", "brand", "energy_type", "displacement_cc", "electric_registration_class"
    ))
    # 強制險期間可選的年期（T-333）：前端依車型限制選項，只有一種時直接顯示、不能改。
    periods = insurance_period_options(models, timezone.localdate())
    return {
        str(model.pk): {
            "energy_type": model.energy_type,
            "displacement_cc": model.displacement_cc,
            "electric_registration_class": model.electric_registration_class,
            "insurance_periods": periods.get(model.pk, []),
        }
        for model in models
    }


def _learned_accessory_payload(names):
    """訂單頁自動儲存新加進主檔的配件（T-177）：名稱、所屬類別（分組名稱同 AccessoryLineForm._grouped_product_choices，
    T-179 起可多個）、售價與工資，另附類別順序，讓畫面把新分組插在正確位置。沒有新名稱時回傳空字典。"""
    if not names:
        return {}
    products = AccessoryProduct.objects.filter(name__in=names, active=True).prefetch_related("categories").order_by("name")
    return {
        "accessory_products_added": [{
            "id": product.pk, "name": product.name,
            "categories": [category.name for category in product.sorted_categories()] or ["未分類"],
            "sale_price": str(product.sale_price), "labor_fee": str(product.labor_fee),
        } for product in products],
        "accessory_category_order": [*AccessoryCategory.objects.order_by("sort_order", "name").values_list("name", flat=True), "未分類"],
    }


def _accessory_product_data():
    from sales.services.accessory_credit import CREDIT_COVERS_LABOR

    return {
        str(product.pk): {
            "name": product.name,
            "sale_price": str(product.sale_price),
            "labor_fee": str(product.labor_fee),
            # 配件金（T-305）：畫面鎖住售價、工資、數量，伺服器也一律改回主檔面額。
            "credit": product.is_credit,
            **({"covers_labor": CREDIT_COVERS_LABOR} if product.is_credit else {}),
            # 強制險（T-309）：只能贈送；送了牌險費留空時扣掉強制險（畫面試算總價用）。
            **({"compulsory_insurance": True} if product.is_compulsory_insurance else {}),
        }
        for product in AccessoryProduct.objects.filter(active=True).only(
            "id", "name", "sale_price", "labor_fee", "kind"
        )
    }


def app_version(request):
    from config.app_version import get_app_version

    response = JsonResponse({"version": get_app_version()})
    response["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response["Pragma"] = "no-cache"
    return _protect_private_response(response)


@login_required
def dashboard(request):
    from sales.announcement_views import home_news_context
    from sales.access.services import policy_for
    from config.release_notes import RELEASE
    from sales.services.home_favorites import favorite_context
    from sales.services.home_drafts import home_draft_context
    if request.GET.get("q", "").strip():
        if not policy_for(request).route("order_list"):
            raise PermissionDenied
        return redirect(f"{reverse('order_list')}?{request.GET.urlencode()}")
    return render(request, "sales/dashboard.html", {
        "release": RELEASE,
        "month_summary_visible": policy_for(request).route("dashboard_month_summary"),
        "deletion_pending_count": SalesOrder.objects.filter(deletion_requested_at__isnull=False).count() if policy_for(request).root else 0,
        "unread_notification_count": request.user.dmis_notifications.filter(channel="in_app", read_at__isnull=True).count(),
        "backup_alerts": backup_health_alerts() if request.user.is_superuser else [],
        **home_draft_context(request.user, policy_for(request)),
        **favorite_context(request.user, UserAppearancePreference.objects.filter(user=request.user).first(), policy=policy_for(request)),
        **home_news_context(request),
    })


def dashboard_month_summary(request):
    """首頁「本月至今」摘要卡（T-402 C-08）：頁面出來後才載入，數字與營運總表「本月至今」同一份快取。"""
    from sales.access.services import policy_for
    from sales.services import operations_cockpit
    from sales.services.profit_access import profit_is_unlocked
    policy = policy_for(request)
    flags = operations_cockpit.viewer_flags(policy, profit_is_unlocked(request))
    view = operations_cockpit.for_viewer(operations_cockpit.load("month"), flags)
    return render(request, "sales/_home_month_summary.html", {"summary": operations_cockpit.home_summary(view)})


@login_required
@transaction.atomic
def registration_fee_variance_confirm(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method == "POST":
        if order.registration_calculated_total == order.plate_insurance_fee:
            messages.info(request, "系統試算與實際牌險已相同，無須另外確認。")
        else:
            order.registration_fee_variance_confirmed_at = timezone.now()
            order.registration_fee_variance_confirmed_by = _editing_name(request.user)
            order.registration_fee_variance_confirmed_calculated_total = (
                order.registration_calculated_total
            )
            order.registration_fee_variance_confirmed_actual_total = (
                order.plate_insurance_fee
            )
            order.save(
                update_fields=[
                    "registration_fee_variance_confirmed_at",
                    "registration_fee_variance_confirmed_by",
                    "registration_fee_variance_confirmed_calculated_total",
                    "registration_fee_variance_confirmed_actual_total",
                    "updated_at",
                ]
            )
            OrderEvent.objects.create(
                order=order,
                event_type="registration_fee_variance_confirmed",
                description=(
                    f"確認牌險差額：系統 {order.registration_calculated_total:,.0f} 元／"
                    f"實際 {order.plate_insurance_fee:,.0f} 元"
                ),
                actor_name=_editing_name(request.user),
            )
            messages.success(request, "牌險差額已確認並保存紀錄。")
    return redirect("order_detail", pk=order.pk) if request.POST.get("return_to_order") == "1" else redirect("operations_report")


@login_required
def order_list(request):
    from sales.services.business_days import registration_marks
    from sales.services.order_intake import scoped_orders, scoped_drafts
    from sales.access.services import policy_for
    from sales.services.profit_access import profit_is_unlocked
    profit_visible = profit_is_unlocked(request)
    orders = scoped_orders(request.user).select_related(
        "source",
        "vehicle_model",
        "vehicle_model__family",
        "color",
        "operations",
        "search_index",
        "allocated_vehicle",  # T-256：機種下方顯示引擎／車身號碼
    )
    query = request.GET.get("q", "").strip()
    if query:
        orders = orders.filter(build_order_search_query(query, profit_unlocked=profit_visible)).distinct()
    from sales.services.order_filters import (LEGACY_STATUSES, analysis_filter_context, filter_order_analysis,
                                              status_select)
    # 淨利待補（T-363）只給看得到淨利的人用；看不到淨利時忽略這個條件。
    orders = filter_order_analysis(orders, request.GET if profit_visible else _without_profit_filter(request.GET))
    from sales.services.order_source_filter import has_source_filter, source_filter_context
    from sales.services.order_brand_filter import brand_filter_context, has_brand_filter
    # 頁籤：全部／進行中／已交車／已結案／已取消，筆數依目前搜尋與篩選計算（services/order_tabs.py）。
    # T-387（使用者 2026-12-02，反轉 T-382 的預設）：沒指定頁籤時停在「進行中」；「全部」卡保留，點了照常列全部。
    # 有搜尋、狀態或營運條件（例如從營運總表點進來的明細）且沒指定頁籤時仍列出全部符合的訂單，數字才對得上。
    # 這條規則與匯出頁（order_exchange/scope.py）相同，所以頁首「匯出」直接帶目前網址，範圍就跟列表一致。
    from sales.services import order_tabs as tab_rules
    orders = tab_rules.with_subsidy_progress(orders)
    order_tab = request.GET.get("tab")
    if order_tab != "all" and order_tab not in tab_rules.TAB_KEYS:
        # 品牌只有空白或逗號（T-384 視為沒選）不算篩選，和車行／平台一樣用有效值判斷。
        filtered = (query or request.GET.get("status") or any(request.GET.get(key) for key in ORDER_LIST_FILTER_KEYS if key != "brand")
                    or has_source_filter(request.GET) or has_brand_filter(request.GET))
        order_tab = "all" if filtered else "open"
    order_tabs = []
    # T-382（使用者 2026-12-01）：最前面加「全部」，對資料時不用因為階段不同來回切換；數字＝目前條件下全部符合的筆數。
    for key, label, hint in (("all", "全部", "所有階段"), *tab_rules.TABS):
        params = request.GET.copy()
        params.pop("page", None)
        params.pop("status", None)  # 頁籤本身就是狀態分類，切換時不保留狀態篩選，避免切過去是空的。
        params["tab"] = key
        order_tabs.append({"key": key, "label": label, "hint": hint, "count": (orders if key == "all" else orders.filter(tab_rules.tab_filter(key))).count(),
                           "url": f"{reverse('order_list')}?{params.urlencode()}", "active": key == order_tab})
    if order_tab != "all":
        orders = orders.filter(tab_rules.tab_filter(order_tab))
    from sales.services.order_sorting import default_sort, parse_sort, sort_context, sort_orders
    sort_tokens = parse_sort(request.GET.get("sort", ""))
    if not profit_visible:
        sort_tokens = [token for token in sort_tokens if token.lstrip("-") != "profit"]
    default_tokens, default_sort_label = default_sort(order_tab)
    orders = sort_orders(orders, sort_tokens or default_tokens)
    # 訂單編號下方的來源標記（手動開單／Excel 匯入／已修改）用子查詢一起取出，不逐張查詢。
    from sales.services.order_origin import with_order_origin
    from sales.services.compulsory_gift import with_compulsory_gift_flag
    # 「牌險少收」要看有沒有贈送強制險（T-309），一起用子查詢取出，不逐張查詢。
    orders = with_compulsory_gift_flag(with_order_origin(orders))
    # T-380：匯入單沒配車時機種下方顯示匯入快照的號碼，用子查詢一起取出，不逐張查詢。
    from sales.services.legacy_vehicle_number import with_legacy_vehicle_number
    orders = with_legacy_vehicle_number(orders)
    try:
        per_page = int(request.GET.get("per_page", ORDER_LIST_DEFAULT_PAGE_SIZE))
    except (TypeError, ValueError):
        per_page = ORDER_LIST_DEFAULT_PAGE_SIZE
    if per_page not in ORDER_LIST_PAGE_SIZE_OPTIONS:
        per_page = ORDER_LIST_DEFAULT_PAGE_SIZE
    page = Paginator(orders, per_page).get_page(request.GET.get("page"))
    from sales.services.order_list_unsettled import mark_unsettled
    mark_unsettled(page.object_list)
    # T-399 C-11：待配車、待領牌、待交付的單在狀態下面列「已停留 N 天」（同營運總表 stage_age／門檻）。
    from sales.services.order_list_stage import mark_stage_age
    mark_stage_age(page.object_list)
    # T-399 C-02：套用「待收款」時，狀態下面列每張還差多少（和篩選同一套 money_summary，只算這一頁）。
    if request.GET.get("risk") == "outstanding":
        from sales.services.order_list_outstanding import mark_outstanding
        mark_outstanding(page.object_list)
    if query:
        search_terms = order_match_terms(query)  # 整頁共用，不逐列查品牌別名（T-281）
        mark_terms = prepare_terms(search_terms)
        for order in page.object_list:
            matches = build_order_match_summary(order, query, profit_unlocked=profit_visible, search_terms=search_terms)
            # T-319：只列短摘要（最多 2 項、不列該列已顯示的欄位與系統稽核資料），其餘只算數量。
            order.search_matches, order.search_match_more = condense_order_matches(order, matches, search_terms)
            # T-402 B-09：列上已顯示的欄位符合時，就地標色並寫「符合：欄位」（search_mark 標籤）。
            order.search_row_hits = row_visible_hits(matches, search_terms)
            order.search_mark_terms = mark_terms
    query_params = request.GET.copy()
    query_params.pop("page", None)
    draft_rows = scoped_drafts(request.user)
    if query:
        draft_rows = draft_rows.filter(Q(data__owner_name__icontains=query) | Q(data__owner_phone__icontains=query) | Q(created_by__icontains=query))
    show_drafts = request.GET.get("drafts") == "1" or request.GET.get("status") == "draft"
    return render(
        request,
        "sales/order_list.html",
        {
            "orders": page.object_list,
            "page_obj": page,
            "query": query,
            "query_params": query_params.urlencode(),
            # T-430 C-09：狀態下拉分組；舊狀態（草稿、已交車／待領牌）有單才列。
            "status_select": status_select(request.GET.get("status"), set(
                scoped_orders(request.user).filter(status__in=LEGACY_STATUSES).order_by()
                .values_list("status", flat=True).distinct())),
            "per_page": per_page,
            "per_page_options": ORDER_LIST_PAGE_SIZE_OPTIONS,
            **analysis_filter_context(request.GET),
            # 品牌（T-384）：多選，選項沿用車型主檔的品牌清單（_brand_choices，T-347 同一份）；網址帶的品牌不在清單時照樣列出。
            "brand_filter": brand_filter_context(request.GET.get("brand")),
            "source_filter": source_filter_context(request.GET.get("src")),
            "drafts": Paginator(draft_rows, 25).get_page(request.GET.get("draft_page")) if show_drafts else [],
            "draft_count": draft_rows.count(), "show_drafts": show_drafts,
            "order_tabs": order_tabs, "order_tab": order_tab,
            **sort_context(request.GET, sort_tokens, profit_unlocked=profit_visible),
            "default_sort_label": default_sort_label,
            "registration_marks": registration_marks(),
        },
    )


def _without_profit_filter(params):
    params = params.copy()
    params.pop("profit", None)
    return params


@login_required
def operations_report(request):
    from sales.access.services import policy_for
    from sales.services import operations_cockpit
    from sales.services.profit_access import profit_is_unlocked
    policy = policy_for(request)
    if any(request.GET.get(key) for key in ("q", "risk", "date_from", "date_to", "energy_type", "payment_status", "include_cancelled")):
        if not policy.route("order_list"):
            raise PermissionDenied
        params = request.GET.copy()
        params["business_only"] = "0" if params.get("include_cancelled") == "1" or params.get("risk") == "refund" else "1"
        return redirect(f"{reverse('order_list')}?{params.urlencode()}")
    # T-167 駕駛艙：指標與門檻在 services/operations_cockpit.py；這裡只依權限組 context。
    data = operations_cockpit.load(request.GET.get("period", "month"), refresh=request.GET.get("refresh") == "1")
    flags = operations_cockpit.viewer_flags(policy, profit_is_unlocked(request))
    context = {"cockpit": operations_cockpit.for_viewer(data, flags)}
    # T-334 原廠代墊／代轉卡：每次即時算「目前未結」，不進駕駛艙快取、不跟期間走；權限比照訂單「收入與支出」。
    if policy.route("manufacturer_advance_list"):
        from sales.services import manufacturer_advance
        context.update(advance_summary=manufacturer_advance.summary(request.user), list_url=reverse("manufacturer_advance_list"))
    return render(request, "sales/operations_report.html", context)


def _reconciliation_queryset(request):
    # 統一撥款對帳只核對事後才撥入的車款（使用者 2026-10-22 T-96）：系統建立的分期單（車行來源也算）對分期公司撥款、
    # 網路平台單對平台撥款。現金、刷卡、匯款、客人另付的款項與 Excel 匯入單都不列，已入帳的紀錄照舊保留。
    records = PaymentRecord.objects.filter(
        order__deleted_at__isnull=True, order__legacy_snapshot__isnull=True,
    ).select_related(
        "order",
        "order__source",
        "order__vehicle_model",
        "order__color",
        "order__operations",
    ).prefetch_related("reversal_entries").filter(
        Q(receipt_kind="lender") | Q(system_key__in=PaymentRecord.PAYOUT_KEYS),
        Q(order__payment_type=SalesOrder.PaymentType.INSTALLMENT)
        | Q(order__source_type=SalesOrder.SourceType.PLATFORM),
    )
    records = records.exclude(
        system_key="installment_disbursement", order__operations__payment_confirmed=True,
        received_amount=0, confirmed=False, confirmed_at__isnull=True, confirmed_by="",
        received_on__isnull=True, receiving_account="", proof="", note="",
        card_principal=0, card_fee_charged=0, bank_card_fee=0,
    )
    keyword = request.GET.get("q", "").strip()
    if keyword:
        records = records.filter(
            Q(order__number__icontains=keyword)
            | Q(order__owner_name__icontains=keyword)
            | Q(order__installment_company__icontains=keyword)
            | Q(order__source__name__icontains=keyword)
            | Q(order__final_plate_number__icontains=keyword)
        )
    channel = request.GET.get("channel", "")
    if channel == "installment":
        records = records.exclude(order__source_type=SalesOrder.SourceType.PLATFORM)
    elif channel == "platform":
        records = records.filter(order__source_type=SalesOrder.SourceType.PLATFORM)
    status = request.GET.get("status", "")
    if status == "confirmed":
        records = records.filter(confirmed=True)
    elif status == "pending":
        records = records.filter(confirmed=False)
    if request.GET.get("date_from"):
        records = records.filter(order__order_date__gte=request.GET["date_from"])
    if request.GET.get("date_to"):
        records = records.filter(order__order_date__lte=request.GET["date_to"])
    return records.order_by("confirmed", "-order__order_date", "-order_id")


def _decorate_reconciliation_record(record):
    order = record.order
    record.reconciliation_platform = order.source_type == SalesOrder.SourceType.PLATFORM
    # 平台撥款沒有預計金額，不算差額，只記實際撥款（T-96）；舊的人工收款列沿用「只記實收」。
    record.reconciliation_receipt_only = record.reconciliation_platform or (
        not record.system_key and record.expected_amount == 0
    )
    if record.reconciliation_platform:
        record.reconciliation_channel = "platform"
        record.reconciliation_channel_label = "平台撥款"
        record.reconciliation_party = order.source.name if order.source_id else "未填平台"
    else:
        record.reconciliation_channel = "installment"
        record.reconciliation_channel_label = "分期公司撥款"
        record.reconciliation_party = order.installment_company or "未填分期公司"
    # 差額＝實際－預計，按下入帳後才算；之前只顯示「待入帳」（T-96）。
    record.reconciliation_difference = record.received_amount - record.expected_amount
    record.reconciliation_state = ("已入帳" if record.confirmed else
        "預計金額待核對" if record.expected_amount == 0 and not record.reconciliation_receipt_only else
        "待入帳")
    record.reconciliation_confirmed_on = (
        timezone.localtime(record.confirmed_at).date() if record.confirmed_at else record.received_on
    )
    # 交車後已等幾天（T-403 C-12）：只給待入帳列；交車日取交付時間的當地日期，沒交車寫「未交車」。
    record.reconciliation_waiting_days = (
        (timezone.localdate() - timezone.localtime(order.delivered_at).date()).days
        if not record.confirmed and order.delivered_at else None
    )
    # 平台待入帳列的預計欄只顯示收支預估供參考、不算差額（T-403 C-01）；口徑同營運總表（負數算 0，沒填為 None）。
    record.reconciliation_estimate = None
    if not record.confirmed and record.reconciliation_platform:
        operations = getattr(order, "operations", None)
        estimate = max((operations.actual_disbursement if operations else None) or Decimal("0"), Decimal("0"))
        record.reconciliation_estimate = estimate or None
    prefill = record.received_amount
    if not record.confirmed and not prefill and record.reconciliation_platform:
        # 收支先填的預估平台撥款帶進實際金額，由人員核對後按入帳；不先寫進收款紀錄。
        operations = getattr(order, "operations", None)
        prefill = operations.actual_disbursement if operations else Decimal("0")
    record.reconciliation_prefill = prefill or Decimal("0")
    record.reconciliation_correctable = bool(
        record.confirmed and not record.is_adjustment and not order.is_settled_closed
        and not record.reversal_entries.all()
    )
    return record


def _reconciliation_eligible(record):
    return (
        record.effective_receipt_kind == PaymentRecord.ReceiptKind.LENDER
        and bool(record.order.payout_reconciliation_kind)
    )


def _reconciliation_redirect(request):
    next_url = request.POST.get("next")
    if not url_has_allowed_host_and_scheme(
        url=next_url or "",
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = None
    return redirect(next_url or "reconciliation_list")


def _reconciliation_state_text(record):
    return "已入帳" if record.confirmed else "尚未入帳"


def _post_reconciliation(request, record, data, *, batch_label=""):
    """登記一筆撥款入帳並留下異動紀錄；回傳表單，呼叫端依 is_valid() 顯示結果。"""
    was_confirmed = record.confirmed
    before = {
        "預計金額": str(record.expected_amount),
        "實際金額": str(record.received_amount),
        "確認日期": str(record.received_on or ""),
        "入帳狀態": _reconciliation_state_text(record),
    }
    form = ReconciliationRecordForm(data, instance=record)
    if not form.is_valid():
        return form
    record = form.save(commit=False)
    if record.confirmed and not was_confirmed:
        record.confirmed_by = _editing_name(request.user)
        record.confirmed_at = timezone.now()
    elif not record.confirmed:
        record.confirmed_by = ""
        record.confirmed_at = None
    record.save()
    _record_duplicate_acknowledgements(record.order, [form], request.user)
    refresh_payment_confirmation(record.order_id)
    after = {
        "預計金額": str(record.expected_amount),
        "實際金額": str(record.received_amount),
        "確認日期": str(record.received_on or ""),
        "入帳狀態": _reconciliation_state_text(record),
    }
    OrderChange.objects.create(
        order=record.order,
        reason=f"統一對帳更新：{record.item_name}",
        changes={
            key: {"before": before[key], "after": value}
            for key, value in after.items()
            if before[key] != value
        },
        actor_name=_editing_name(request.user),
    )
    description = (
        f"更新{record.item_name}：預計 {record.expected_amount:.0f} 元、"
        f"實際 {record.received_amount:.0f} 元。"
    )
    OrderEvent.objects.create(
        order=record.order,
        event_type="reconciliation_updated",
        description=description + batch_label,
        actor_name=_editing_name(request.user),
    )
    return form


def _form_error_text(form):
    return " ".join(error for errors in form.errors.values() for error in errors)


# 交車後等最久的排前面（T-403 C-12）：待入帳仍在已入帳之前，沒交車的排在待入帳最後。
RECONCILIATION_SORTS = {
    "waiting": ("confirmed", F("order__delivered_at").asc(nulls_last=True), "-order__order_date", "-order_id"),
}


def _reconciliation_totals(queryset):
    """對帳頁頂端合計（T-403 C-12）：待入帳用營運總表同一個函式算，不帶篩選時兩頁數字相同。"""
    from sales.services.operations_cockpit import _reconciliation

    pending = _reconciliation(queryset)
    confirmed = queryset.filter(confirmed=True).aggregate(count=Count("pk"), amount=Sum("received_amount"))
    return {
        "pending": pending["pending"],
        "channels": pending["channels"],
        "confirmed_count": confirmed["count"],
        "confirmed_amount": confirmed["amount"] or Decimal("0"),
    }


@login_required
def reconciliation_list(request):
    queryset = _reconciliation_queryset(request)
    totals = _reconciliation_totals(queryset)
    if request.GET.get("sort") in RECONCILIATION_SORTS:
        queryset = queryset.order_by(*RECONCILIATION_SORTS[request.GET["sort"]])
    page = Paginator(queryset, 100).get_page(
        request.GET.get("page")
    )
    records = [_decorate_reconciliation_record(record) for record in page.object_list]
    from sales.services.order_origin import attach_order_origin
    attach_order_origin(record.order for record in records)
    # 依訂單計算（T-275，使用者 2026-11-21）：營運總表「撥款待入帳」算張數，點進來帶 by_order=1，
    # 標題改列訂單張數（同一張單的撥款本來就相鄰排列）；不帶參數時照舊列紀錄筆數。
    by_order = {"order_count": queryset.order_by().values("order_id").distinct().count()} \
        if request.GET.get("by_order") == "1" else {}
    return render(
        request,
        "sales/reconciliation_list.html",
        {
            **by_order,
            "totals": totals,
            "records": records,
            "page_obj": page,
            "selected": request.GET,
            "duplicate_pk": request.session.pop("reconciliation_duplicate_pk", None),
            "error_pk": request.session.pop("reconciliation_error_pk", None),
            # 平台與分期待入帳列都能勾選一起入帳（T-283）。
            "has_batch_pending": any(not r.confirmed for r in records),
        },
    )


def _lock_reconciliation_record(pk):
    order_id = get_object_or_404(PaymentRecord, pk=pk).order_id
    get_object_or_404(SalesOrder.objects.select_for_update(), pk=order_id)
    return get_object_or_404(
        PaymentRecord.objects.select_for_update().select_related("order"),
        pk=pk,
    )


@login_required
@transaction.atomic
def reconciliation_update(request, pk):
    record = _lock_reconciliation_record(pk)
    if request.method != "POST" or not _reconciliation_eligible(record):
        messages.error(request, "此筆資料不屬於統一對帳範圍。")
        return redirect("reconciliation_list")
    if record.order.is_settled_closed or record.is_adjustment:
        messages.error(request, "已取消訂單的收款與沖銷／退款紀錄已結算，不能修改。")
        return redirect("reconciliation_list")
    was_confirmed = record.confirmed
    form = _post_reconciliation(request, record, request.POST)
    if form.is_valid():
        record = form.instance
        messages.success(
            request,
            f"已登記 {record.order.number} 實際入帳 {record.received_amount:,.0f} 元，訂單收支已同步。"
            if record.confirmed and not was_confirmed else f"已更新 {record.order.number} 的對帳資料。",
        )
    else:
        if getattr(form, "duplicate_of", None) is not None:
            # 對帳頁平時不顯示「非重複」勾選，只在被擋下的那一列出現。
            request.session["reconciliation_duplicate_pk"] = record.pk
        # 錯誤訊息寫出是哪一張單，並帶回那一列標紅（T-403 B-06）。
        request.session["reconciliation_error_pk"] = record.pk
        messages.error(request, f"{record.order.number} 對帳更新失敗：" + _form_error_text(form))
        response = _reconciliation_redirect(request)
        response["Location"] += f"#reconciliation-row-{record.pk}"
        return response
    return _reconciliation_redirect(request)


@login_required
@transaction.atomic
def reconciliation_unconfirm(request, pk):
    """取消入帳（T-96）：入帳後訂單收支鎖定，金額登記錯了在對帳頁取消、改正後再入帳。"""
    record = _lock_reconciliation_record(pk)
    if request.method != "POST" or not _reconciliation_eligible(record):
        messages.error(request, "此筆資料不屬於統一對帳範圍。")
        return redirect("reconciliation_list")
    if not record.confirmed:
        messages.info(request, f"{record.order.number} 這筆還沒入帳。")
        return _reconciliation_redirect(request)
    if record.order.is_settled_closed or record.is_adjustment or record.reversal_entries.exists():
        messages.error(request, "已沖銷或已結算的撥款不能取消入帳。")
        return _reconciliation_redirect(request)
    record.confirmed = False
    record.confirmed_by = ""
    record.confirmed_at = None
    record.save(update_fields=["confirmed", "confirmed_by", "confirmed_at", "updated_at"])
    refresh_payment_confirmation(record.order_id)
    OrderChange.objects.create(
        order=record.order,
        reason=f"統一對帳取消入帳：{record.item_name}",
        changes={"入帳狀態": {"before": "已入帳", "after": "尚未入帳"}},
        actor_name=_editing_name(request.user),
    )
    OrderEvent.objects.create(
        order=record.order,
        event_type="reconciliation_updated",
        description=f"取消{record.item_name}入帳（原登記 {record.received_amount:.0f} 元），回到待入帳。",
        actor_name=_editing_name(request.user),
    )
    messages.success(request, f"已取消 {record.order.number} 的入帳，改好金額後再按「入帳」。")
    return _reconciliation_redirect(request)


def _blank_or_zero_amount(value):
    try:
        return not value or Decimal(value) == 0
    except InvalidOperation:
        return False  # 格式錯誤交給表單驗證回報


@login_required
@transaction.atomic
def reconciliation_batch(request):
    """合併撥款（使用者 2026-10-22 T-96 平台；2026-11-23 T-283 加分期公司）：一次撥多張單時，勾選各單、
    各填實際金額，一起入帳。分期列的實際金額照樣逐張自己填，不帶入預計金額；
    任何一張沒填、填 0 或失敗就全部不入帳，避免合計對不上。"""
    if request.method != "POST":
        return redirect("reconciliation_list")
    ids = list(dict.fromkeys(int(value) for value in request.POST.getlist("records") if value.isdigit()))
    if not ids:
        messages.error(request, "請先勾選要一起入帳的撥款。")
        return _reconciliation_redirect(request)
    order_ids = set(PaymentRecord.objects.filter(pk__in=ids).values_list("order_id", flat=True))
    list(SalesOrder.objects.select_for_update().filter(pk__in=order_ids).order_by("pk"))
    records = list(
        PaymentRecord.objects.select_for_update().select_related("order").filter(pk__in=ids).order_by("pk")
    )
    errors = []
    if len(records) != len(ids):
        errors.append("有勾選的資料已不存在，請重新整理")
    all_platform = all(record.order.source_type == SalesOrder.SourceType.PLATFORM for record in records)
    batch_label = (
        f"（與其他 {len(ids) - 1} 張{'平台單' if all_platform else '單'}合併入帳）" if len(ids) > 1 else ""
    )
    missing = []
    savepoint = transaction.savepoint()
    posted = []
    for record in records:
        number = record.order.number
        amount = request.POST.get(f"amount_{record.pk}", "").strip()
        if not _reconciliation_eligible(record):
            errors.append(f"{number} 不屬於統一對帳範圍")
        elif record.confirmed:
            errors.append(f"{number} 已經入帳")
        elif record.order.is_settled_closed or record.is_adjustment:
            errors.append(f"{number} 已結算，不能入帳")
        elif _blank_or_zero_amount(amount):
            missing.append(number)
        else:
            platform = record.order.source_type == SalesOrder.SourceType.PLATFORM
            # 分期列展開「本單特殊撥款」改過預計金額時一併送出；平台列照舊沿用原預計（0）。
            expected = record.expected_amount if platform else (
                request.POST.get(f"expected_{record.pk}", "").strip() or record.expected_amount
            )
            form = _post_reconciliation(request, record, {
                "received_amount": amount,
                "expected_amount": expected,
                "note": record.note,
                "duplicate_confirmed": request.POST.get(f"duplicate_{record.pk}", ""),
            }, batch_label=batch_label)
            if not form.is_valid():
                errors.append(f"{number}：{_form_error_text(form)}")
            elif not form.instance.confirmed:
                missing.append(number)
            else:
                posted.append(form.instance)
    if missing:
        errors.append(f"{'、'.join(missing)} 沒有填實際金額（不能空白或 0）")
    if errors:
        transaction.savepoint_rollback(savepoint)
        messages.error(request, "合併入帳沒有完成，勾選的單都維持待入帳：" + "；".join(errors) + "。")
        return _reconciliation_redirect(request)
    transaction.savepoint_commit(savepoint)
    total = sum((record.received_amount for record in posted), Decimal("0"))
    platform_count = sum(record.order.source_type == SalesOrder.SourceType.PLATFORM for record in posted)
    if platform_count == len(posted):
        kind = "平台撥款"
    elif platform_count == 0:
        kind = "分期公司撥款"
    else:
        kind = f"撥款（平台 {platform_count} 筆、分期公司 {len(posted) - platform_count} 筆）"
    messages.success(
        request,
        f"已合併入帳 {len(posted)} 筆{kind}，合計 {total:,.0f} 元，各訂單收支已同步。",
    )
    return _reconciliation_redirect(request)


@login_required
@transaction.atomic
def order_create(request, reception=False):
    import uuid
    from sales.access.services import policy_for
    from django.contrib.auth import get_user_model
    from sales.intake_forms import IntakeOrderForm, validated_intake_uploads
    from sales.services.order_intake import intake_context, save_intake_uploads, prepare_intake_uploads, scoped_drafts
    submission_key = None
    if request.method == "POST":
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        try:
            submission_key = uuid.UUID(request.POST["_submission_key"]) if request.POST.get("_submission_key") else uuid.uuid4()
        except (ValueError, AttributeError):
            return HttpResponse("送出識別碼無效，請重新開啟訂單表單。", status=400)
        submitted = SalesOrder.all_objects.filter(submission_key=submission_key).first()
        if submitted:
            if submitted.submitted_by_id != request.user.pk:
                raise PermissionDenied
            if submitted.deleted_at:
                return HttpResponse("這次送出對應的訂單已刪除，請洽授權人員還原，或重新建立新的訂單草稿。", status=409)
            messages.info(request, "這次送出已建立訂單，沒有重複新增。")
            return redirect("order_submitted" if reception else "order_detail", pk=submitted.pk)
    draft_id = request.POST.get("_draft_id") or request.GET.get("draft")
    if draft_id:
        try:
            uuid.UUID(str(draft_id))
        except ValueError:
            raise Http404 from None  # 草稿編號格式錯誤視同找不到，不回 500
    draft = (
        get_object_or_404(scoped_drafts(request.user, reception=reception).select_for_update(), pk=draft_id)
        if draft_id
        else None
    )
    if reception and draft and not draft.data.get("_reception"):
        return HttpResponse("這是內部建檔草稿，請由原內部草稿入口繼續，避免覆寫既有財務內容。", status=409)
    if draft and draft.data.get("_reception"):
        if draft.owner_account_id != request.user.pk:
            raise PermissionDenied("接待草稿僅限本人繼續。")
        reception = True
    if draft and not _claim_edit_lock(draft, request, DRAFT_PRESENCE_TIMEOUT):
        messages.error(
            request,
            f"此草稿目前由 {draft.editing_by or '其他人員'} 編輯，暫時無法進入。",
        )
        return redirect(("catalog" if policy_for(request).route("catalog") else "order_start") if reception else "dashboard")
    wizard_action = _order_wizard_action(request) if request.method == "POST" else None
    if wizard_action:
        from sales.order_wizard_views import wizard_post
        return wizard_post(request, draft, reception, wizard_action, submission_key)
    if request.method == "POST":
        response, form, formset, fee_formset = _create_intake_order(
            request, request.POST, request.FILES, draft, reception, submission_key
        )
        if response:
            return response
    else:
        if request.GET.get("classic") != "1":
            from sales.order_wizard_views import wizard_get
            return wizard_get(request, draft, reception)
        forms_or_none = _initial_intake_forms(request, draft, reception)
        if forms_or_none is None:
            return redirect("catalog")
        form, formset, fee_formset = forms_or_none
    return render(
        request,
        "sales/order_form.html",
        _intake_form_context(request, form, formset, fee_formset, draft, reception, submission_key),
    )


def _order_wizard_action(request):
    if request.POST.get("_wizard_goto"):
        return "goto"
    action = request.POST.get("_wizard_action")
    return action if action in {"next", "back", "submit"} else None


def _bound_intake_forms(request, post_data, files, draft, reception):
    from sales.access.services import policy_for
    from sales.intake_forms import IntakeOrderForm
    form = IntakeOrderForm(
        post_data,
        files,
        user=request.user,
        reception=reception,
    )
    if not form.finance_editable:
        post_data = post_data.copy()
        post_data.update({"other_fees-TOTAL_FORMS": "0", "other_fees-INITIAL_FORMS": "0"})
    formset = AccessoryFormSet(post_data, form_kwargs={"allow_manual": form.pricing_editable, "purchase_only": not policy_for(request).screen("order_gift", "operate")})
    fee_formset = OtherFeeFormSet(post_data, prefix="other_fees")
    return form, formset, fee_formset


def _apply_submitted_subsidy_programs(order, form, post_data):
    """表單有顯示「申請補助」才套用（隱藏標記 subsidy_programs_present），避免沒有此欄位的儲存誤刪補助項目。"""
    if post_data.get("subsidy_programs_present") != "1" or "subsidy_programs" not in form.cleaned_data:
        return
    from sales.services.subsidy_programs import apply_subsidy_programs, other_subsidy_names
    apply_subsidy_programs(order, form.cleaned_data["subsidy_programs"], other_subsidy_names(form.cleaned_data.get("subsidy_other")))


def _create_intake_order(request, post_data, files, draft, reception, submission_key):
    """驗證並建立訂單；成功回傳導向回應，失敗回傳含錯誤的表單供重新顯示。"""
    from sales.intake_forms import validated_intake_uploads
    from sales.services.order_intake import mark_accepted, save_intake_uploads, prepare_intake_uploads
    form, formset, fee_formset = _bound_intake_forms(request, post_data, files, draft, reception)
    uploads = []
    form.is_valid()
    remove_ids = post_data.getlist("_remove_intake_attachments")
    try:
        uploads = validated_intake_uploads(files)
        prepare_intake_uploads(uploads, draft=draft, remove_ids=remove_ids)
    except ValidationError as exc:
        form.add_error(None, exc)
    if not (form.is_valid() and formset.is_valid() and fee_formset.is_valid()):
        return None, form, formset, fee_formset
    from sales.services.order_discount import (
        apply_intake_discount, intake_discount_detail, validate_intake_deposit, validate_intake_discount,
    )
    validate_intake_discount(form, formset, fee_formset)
    validate_intake_deposit(form, formset, fee_formset)
    if not form.is_valid():
        return None, form, formset, fee_formset
    savepoint = transaction.savepoint()
    order = form.save(commit=False)
    # 裁切參數（T-190）：照片從草稿搬過來就沿用草稿的參數；表單另外送來的（例如剛調整過）優先。
    crop_data = {}
    if draft:
        if not form.cleaned_data.get("id_front") and draft.id_front:
            order.id_front = draft.id_front.name
            draft.id_front = ""
            crop_data["id_front_crop"] = draft.id_front_crop
        if not form.cleaned_data.get("id_back") and draft.id_back:
            order.id_back = draft.id_back.name
            draft.id_back = ""
            crop_data["id_back_crop"] = draft.id_back_crop
    crop_data.update({key: post_data[key] for key in id_card_crop.CROP_FIELDS.values() if post_data.get(key)})
    id_card_crop.apply_posted_crops(order, crop_data, changed=tuple(id_card_crop.CROP_FIELDS))
    mark_accepted(order, request.user)
    order.cash_receivable_v2 = True
    order.submission_key = submission_key
    order.submitted_by = request.user
    from sales.services.print_company import initialize_company
    initialize_company(order, request.user)
    order.discount_internal_note = form.cleaned_data.get("discount_internal_note", "")
    order.save()
    apply_order_price_snapshot(order)
    apply_order_installment_snapshot(order)
    formset.instance = order
    formset.save()
    fee_formset.instance = order
    fee_formset.save()
    from sales.services.compulsory_gift import formset_gifts_compulsory, refresh_auto_plate_fee
    if formset_gifts_compulsory(formset) and refresh_auto_plate_fee(order):
        # 配件用「贈送」選了強制險（T-309）：牌險費留空時扣掉強制險，優惠與應收都用扣掉後的金額。
        order.save(update_fields=["plate_insurance_fee", "updated_at"])
    if form.pricing_editable:
        # 只有可訂價的人輸入的「其他」配件才加入主檔，避免接待模式的價格成為主檔售價。
        from sales.services.accessory_catalog import custom_accessory_categories, learn_custom_accessories
        learn_custom_accessories(order, request.user.get_username(), categories=custom_accessory_categories(formset))
    _apply_submitted_subsidy_programs(order, form, post_data)
    # 下單時填寫的總價優惠以實際明細重新換算後直接核定，訂購單簽署時即為最終金額。
    discount_message = apply_intake_discount(order, form, request.user.get_username())
    if discount_message:
        transaction.savepoint_rollback(savepoint)
        form.add_error("intake_discount_rate" if form.cleaned_data.get("intake_discount_mode") == "rate" else "intake_discount_amount", discount_message)
        return None, form, formset, fee_formset
    transaction.savepoint_commit(savepoint)
    order.calculated_balance = order.calculate_balance()
    order.actual_balance = order.calculated_balance
    from sales.services.order_discount import DISCOUNT_FIELDS
    order.save(
        update_fields=[*DISCOUNT_FIELDS, "updated_at"] if order.discount_status else ["calculated_balance", "actual_balance", "updated_at"]
    )
    OrderEvent.objects.create(
        order=order,
        event_type="created",
        description=f"建立訂單，由 {order.accepted_name} 接單。",
        actor_name=request.user.get_username(),
    )
    if order.discount_status:
        OrderEvent.objects.create(
            order=order,
            event_type="discount_decided",
            description=f"下單時填寫總價優惠並直接生效：{intake_discount_detail(order, form)}。未變更分期撥款、成本與佣金。",
            actor_name=request.user.get_username(),
        )
    # 建單填了訂金就算已收妥（使用者 2026-10-20 T-29 方案 A）：實收＝訂金，確認人記建單者。
    _confirm_intake_deposit(request, order)
    # 獎勵依訂單成立日預先觸發（T-176）：建單當下就和改單一樣重算原廠獎勵、車行獎勵（T-225）。
    from .services.financial_refresh import refresh_unlocked_financials
    refresh_unlocked_financials(order.pk)
    if draft:
        draft.intake_attachments.update(order=order, draft=None)
    save_intake_uploads(request.user, uploads, order=order, remove_ids=remove_ids if draft else ())
    if draft:
        draft.delete_with_files()
    messages.success(request, "訂單已建立並由你接單。")
    if reception:
        return redirect("order_submitted", pk=order.pk), form, formset, fee_formset
    return redirect(f"{reverse('order_detail', kwargs={'pk': order.pk})}?created=1"), form, formset, fee_formset


def _confirm_intake_deposit(request, order):
    """建單填了訂金：直接登記實收並確認入帳（services/deposit_step.py）。"""
    from .services.deposit_step import confirm_intake_deposit
    payment = confirm_intake_deposit(order, _editing_name(request.user))
    if payment is None:
        return
    OrderEvent.objects.create(
        order=order, event_type="deposit_payment_updated", actor_name=_editing_name(request.user),
        description=f"建立訂單時填寫訂金 ${payment.received_amount:,.0f}，視為已收妥並入帳",
    )


def _initial_intake_forms(request, draft, reception):
    """依草稿、選車結果或網址參數建立空白表單；選車結果失效時回傳 None。"""
    from sales.access.services import policy_for
    from sales.intake_forms import IntakeOrderForm
    initial = _draft_form_initial(draft.data) if draft else {}
    if not draft and request.GET.get("selection"):
        from sales.services.catalog_selection import selection_initial
        try:
            initial.update(selection_initial(request.GET["selection"]))
            selected_model = VehicleModel.objects.get(pk=initial["vehicle_model"])
            initial["vehicle_energy_type"] = selected_model.energy_type
        except ValidationError:
            messages.error(request, "原選擇已失效，或車色、售價與方案已有異動，請重新選擇車款與付款方案。")
            return None
    if not draft and not request.GET.get("selection") and request.GET.get("model", "").isdigit():
        selected_model = VehicleModel.objects.filter(pk=request.GET["model"], active=True).first()
        if selected_model:
            initial.update(vehicle_model=selected_model.pk, vehicle_energy_type=selected_model.energy_type)
            if request.GET.get("color", "").isdigit() and VehicleColor.objects.filter(pk=request.GET["color"], vehicle_model=selected_model, active=True).exists():
                initial["color"] = request.GET["color"]
    form = IntakeOrderForm(initial=initial, user=request.user, reception=reception)
    # 多選欄位（申請補助）要還原整份清單；_draft_form_initial 只取最後一個值，
    # 否則換步驟重新載入只剩最後勾的一項，下一步送出就把其他項目覆蓋掉。
    for name, field in form.fields.items():
        stored = draft.data.get(name) if draft else None
        if getattr(field.widget, "allow_multiple_selected", False) and stored not in (None, ""):
            form.initial[name] = stored if isinstance(stored, list) else [stored]
    formset = AccessoryFormSet(
        initial=_draft_lines(
            draft.data,
            "accessories",
            (
                # 類別也要還原（T-153）：否則換步驟後類別回到「全部類別」，自填名稱送出時歸到未分類。
                "accessory_category",
                "accessory_product",
                "custom_name",
                "quantity",
                "line_type",
                "amount",
                "labor_fee",
                "note",
            ),
        )
        if draft
        else None,
        form_kwargs={"allow_manual": form.pricing_editable, "purchase_only": not policy_for(request).screen("order_gift", "operate")},
    )
    fee_formset = OtherFeeFormSet(
        initial=_draft_lines(draft.data, "other_fees", ("name", "amount"))
        if draft and not reception
        else None,
        prefix="other_fees",
    )
    # 新訂單的明細列全是「額外列」，inline formset 預設只開 1 列；草稿有幾筆就開幾列，
    # 否則換步驟重新載入只剩第一筆，下一步送出後其餘明細就被覆蓋（SO20261010-2AE018）。
    for lines in (formset, fee_formset):
        lines.extra = max(lines.extra, len(lines.initial_extra or ()))
    return form, formset, fee_formset


TRADEIN_ATTACHMENT_KINDS = ("owner_bankbook", "old_id_front", "old_id_back", "old_bankbook")


def _intake_form_context(request, form, formset, fee_formset, draft, reception, submission_key):
    import uuid
    from sales.access.services import policy_for
    from sales.services.order_intake import intake_context
    return {
        "form": form,
        "formset": formset,
        "fee_formset": fee_formset,
        "draft": draft,
        "document_source": draft,
        "document_model": "draft",
        "intake_mode": True,
        "submission_key": submission_key or (draft.data.get("_submission_key") if draft else None) or uuid.uuid4(),
        # 證件與存摺在「汰舊與補助」上傳，已存的檔案也列在那一步；分期表、補充檔案留在訂金步驟。
        "intake_attachments": draft.intake_attachments.exclude(kind__in=TRADEIN_ATTACHMENT_KINDS) if draft else [],
        "tradein_attachments": draft.intake_attachments.filter(kind__in=TRADEIN_ATTACHMENT_KINDS) if draft else [],
        **intake_context(request.user),
        "reception_mode": reception,
        "reception_back_url": reverse("catalog" if policy_for(request).route("catalog") else "dashboard"),
        "reception_back_label": "返回選車" if policy_for(request).route("catalog") else "離開接待",
        "intake_finance_editable": form.finance_editable,
        "intake_pricing_editable": form.pricing_editable,
        "draft_save_route": "intake_draft_save" if reception else "draft_save",
        "installment_options_route": "intake_installment_options" if reception else "installment_plan_options",
        "price_options_route": "intake_price_options" if reception else "vehicle_price_options",
        "vehicle_rate_data": _vehicle_rate_data(),
        "accessory_product_data": _accessory_product_data(),
    }

def _draft_form_initial(data):
    return {
        key: (value[-1] if isinstance(value, list) and value else value)
        for key, value in data.items()
        if not key.startswith("accessories-")
    }


def _field_versions(post_data):
    try:
        versions = json.loads(post_data.get("_field_versions", "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    if not isinstance(versions, dict):
        return {}
    result = {}
    for key, version in versions.items():
        try:
            result[str(key)] = max(0, int(version))
        except (TypeError, ValueError):
            continue
    return result


def _reconcile_collaborative_post(draft, post_data):
    if not draft:
        return post_data
    reconciled = post_data.copy()
    client_versions = _field_versions(post_data)
    for state in draft.field_states.all():
        if client_versions.get(state.field_key, 0) < state.version:
            reconciled.setlist(
                state.field_key,
                state.value if isinstance(state.value, list) else [str(state.value)],
            )
    return reconciled


def _draft_lines(data, prefix, fields):
    try:
        total = int(data.get(f"{prefix}-TOTAL_FORMS", 0))
    except (TypeError, ValueError):
        total = 0
    rows = []
    for index in range(min(total, 50)):
        if data.get(f"{prefix}-{index}-DELETE"):
            continue
        row = {
            field: data.get(f"{prefix}-{index}-{field}", "")
            for field in fields
        }
        if any(str(value).strip() for value in row.values()):
            rows.append(row)
    return rows


def _validate_draft_image(upload):
    return validate_image_upload(upload, max_bytes=10 * 1024 * 1024)


@login_required
@transaction.atomic
def draft_save(request, reception=False):
    from sales.intake_forms import validated_intake_uploads
    from sales.services.order_intake import save_intake_uploads, prepare_intake_uploads, scoped_drafts
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "僅接受 POST。"}, status=405)
    try:
        uploads = validated_intake_uploads(request.FILES)
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": " ".join(exc.messages)}, status=400)
    draft_id = request.POST.get("_draft_id")
    is_new = not draft_id
    if draft_id:
        draft = get_object_or_404(scoped_drafts(request.user, reception=reception).select_for_update(), pk=draft_id)
        if reception and not draft.data.get("_reception"):
            return JsonResponse({"ok": False, "error": "請由原內部草稿入口繼續編輯。"}, status=409)
        if draft.data.get("_reception"):
            if draft.owner_account_id != request.user.pk:
                raise PermissionDenied("接待草稿僅限本人繼續。")
            reception = True
        if not _claim_edit_lock(draft, request, DRAFT_PRESENCE_TIMEOUT):
            return JsonResponse(
                {
                    "ok": False,
                    "locked": True,
                    "error": f"此草稿目前由 {draft.editing_by or '其他人員'} 編輯。",
                },
                status=423,
            )
        try:
            client_revision = int(request.POST.get("_draft_revision", 0))
        except (TypeError, ValueError):
            client_revision = 0
        if client_revision != draft.revision:
            return JsonResponse(
                {
                    "ok": False,
                    "conflict": True,
                    "error": "此草稿已被其他人更新，請重新載入後再編輯。",
                    "revision": draft.revision,
                },
                status=409,
            )
    else:
        draft = _new_order_draft(request)

    try:
        reception = _store_order_draft(request, draft, reception, uploads, is_new=is_new)
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": " ".join(exc.messages)}, status=400)
    # T-423：預覽載入長邊 2000 的縮圖（?size=view）；「查看原圖」用原圖網址，裁切參數用原圖尺寸。
    photo_originals = {
        field_name: reverse("protected_media", args=["draft", str(draft.pk), field_name]) if getattr(draft, field_name) else ""
        for field_name in ("id_front", "id_back")
    }
    photo_urls = {field_name: f"{url}?size=view" if url else "" for field_name, url in photo_originals.items()}
    photo_sizes = {
        field_name: (list(size) if (size := id_card_crop.oriented_size(getattr(draft, field_name))) else None)
        if getattr(draft, field_name) else None
        for field_name in ("id_front", "id_back")
    }
    return JsonResponse(
        {
            "ok": True,
            "id": str(draft.pk),
            "revision": draft.revision,
            "updated_at": timezone.localtime(draft.updated_at).strftime("%H:%M"),
            "edit_url": f"{reverse('order_start' if reception else 'order_create')}?draft={draft.pk}",
            "photos": photo_urls,
            "photo_originals": photo_originals,
            "photo_sizes": photo_sizes,
            # 建單精靈的附件卡（T-128）：存好後列出已存的檔案，畫面可直接刪除或替換。
            "attachments": [
                {"id": item.pk, "kind": item.kind, "label": item.get_kind_display(), "name": item.name,
                 "url": reverse("order_intake_attachment", args=[item.pk])}
                for item in draft.intake_attachments.order_by("created_at", "pk")
            ],
        }
    )


def _new_order_draft(request):
    return OrderDraft(
        owner_account=request.user,
        created_by=request.user.get_username(),
        editing_session=_session_key(request),
        editing_by=_editing_name(request.user),
        editing_at=timezone.now(),
    )


def _store_order_draft(request, draft, reception, uploads, *, is_new):
    """把表單送出的內容存進草稿；自動儲存與訂單精靈共用。錯誤以 ValidationError 回報並回復交易。"""
    from sales.services.order_intake import save_intake_uploads, prepare_intake_uploads
    from sales.services.order_wizard import SERVER_KEYS
    remove_ids = request.POST.getlist("_remove_intake_attachments")
    if draft.pk:
        # 證件與存摺每類一份：重新選檔就取代已存的那份，不必先勾移除。
        replaced = {kind for kind, _upload in uploads if kind in TRADEIN_ATTACHMENT_KINDS}
        remove_ids += [str(pk) for pk in draft.intake_attachments.filter(kind__in=replaced).values_list("pk", flat=True)]
    prepare_intake_uploads(uploads, draft=draft, remove_ids=remove_ids)
    preserved = {key: draft.data[key] for key in SERVER_KEYS if key in (draft.data or {})}
    excluded = {
        "csrfmiddlewaretoken",
        "_draft_id",
        "_draft_revision",
        "_remove_id_front",
        "_remove_id_back",
        "id_front_crop",
        "id_back_crop",
        "_field_versions",
        "_remove_intake_attachments",
        "_reception",
        "_wizard_step",
        "_wizard_action",
        "_wizard_goto",
        *SERVER_KEYS,
    }
    draft.data = {
        key: values if len(values) > 1 else values[0]
        for key, values in request.POST.lists()
        if key not in excluded
    }
    from sales.intake_forms import FINANCE_FIELDS, PRICING_FIELDS
    from sales.access.services import policy_for
    from sales.services.order_intake import can_edit_finance
    pricing_editable = policy_for(request).screen("order_pricing", "operate") or (not reception and can_edit_finance(request.user))
    if reception or not can_edit_finance(request.user):
        blocked_fields = set(FINANCE_FIELDS) - (PRICING_FIELDS if pricing_editable else set())
        draft.data = {key: value for key, value in draft.data.items() if key not in blocked_fields and not key.startswith("other_fees-")}
    if not pricing_editable:
        draft.data.pop("installment_custom", None)
        for key in list(draft.data):
            if key.startswith("accessories-") and key.endswith(("-amount", "-labor_fee")):
                draft.data.pop(key)
    if reception:
        draft.data["_reception"] = True
    draft.data.pop("accept_by_me", None)  # 舊草稿可能留著「由我接單」勾選
    changed_photos = set()
    for field_name in ("id_front", "id_back"):
        if request.POST.get(f"_remove_{field_name}") == "1":
            current = getattr(draft, field_name)
            if current:
                current.delete(save=False)
            setattr(draft, field_name, "")
            changed_photos.add(field_name)
        upload = request.FILES.get(field_name)
        if upload:
            _validate_draft_image(upload)
            current = getattr(draft, field_name)
            if current:
                current.delete(save=False)
            setattr(draft, field_name, upload)
            changed_photos.add(field_name)
    id_card_crop.apply_posted_crops(draft, request.POST, changed=changed_photos)
    draft.data.update(preserved)
    if not is_new:
        draft.revision += 1
    draft.updated_by = request.user.get_username()
    draft.save()
    try:
        save_intake_uploads(request.user, uploads, draft=draft, remove_ids=remove_ids)
    except ValidationError:
        transaction.set_rollback(True)
        raise
    return reception


@login_required
@transaction.atomic
def draft_delete(request, pk):
    from sales.access.services import policy_for
    if request.method != "POST":
        if request.headers.get("Accept") == "application/json":
            return JsonResponse(
                {"ok": False, "error": "刪除草稿僅接受 POST。"},
                status=405,
            )
        return redirect(f"{reverse('order_create')}?draft={pk}")
    draft = get_object_or_404(OrderDraft.objects.select_for_update(), pk=pk)
    return_route = ("catalog" if policy_for(request).route("catalog") else "order_start") if draft.is_reception_draft else "dashboard"
    if not _claim_edit_lock(draft, request, DRAFT_PRESENCE_TIMEOUT):
        error = f"此草稿目前由 {draft.editing_by or '其他人員'} 編輯，無法刪除。"
        if request.headers.get("Accept") == "application/json":
            return JsonResponse({"ok": False, "error": error}, status=423)
        messages.error(
            request,
            error,
        )
        return redirect(return_route)
    draft.delete_with_files()
    if request.headers.get("Accept") == "application/json":
        messages.success(request, "草稿與暫存證件照片已刪除。")
        return JsonResponse({"ok": True, "redirect_url": reverse(return_route)})
    messages.success(request, "草稿與暫存證件照片已刪除。")
    return redirect(return_route)


@login_required
@transaction.atomic
def draft_presence(request, pk):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "僅接受 POST。"}, status=405)

    if not request.session.session_key:
        request.session.create()
    session_key = request.session.session_key
    draft = get_object_or_404(OrderDraft.objects.select_for_update(), pk=pk)
    now = timezone.now()
    is_active = bool(
        draft.editing_session
        and draft.editing_at
        and draft.editing_at >= now - DRAFT_PRESENCE_TIMEOUT
    )
    is_current_session = draft.editing_session == session_key

    if request.POST.get("action") == "release":
        if is_current_session:
            draft.editing_session = ""
            draft.editing_by = ""
            draft.editing_at = None
            draft.save(
                update_fields=[
                    "editing_session",
                    "editing_by",
                    "editing_at",
                ]
            )
        return JsonResponse({"ok": True, "active": False})

    if is_active and not is_current_session:
        return JsonResponse(
            {
                "ok": True,
                "active": True,
                "mine": False,
                "editing_by": draft.editing_by or "其他人員",
            }
        )

    draft.editing_session = session_key
    draft.editing_by = _editing_name(request.user)
    draft.editing_at = now
    draft.save(
        update_fields=[
            "editing_session",
            "editing_by",
            "editing_at",
        ]
    )
    return JsonResponse(
        {
            "ok": True,
            "active": True,
            "mine": True,
            "editing_by": draft.editing_by,
        }
    )


SUBSIDY_FORM_ID = "subsidy-data-form"


def _subsidy_form_outside_fields(form):
    """T-428：「汰舊與舊車資料」卡移到補助自動儲存表單外（卡裡有各文件的上傳、刪除表單，不能巢狀），
    卡裡的補助欄位以 form 屬性歸回原表單；存檔內容、稽核與版本檢查都不變。"""
    for field in form.fields.values():
        field.widget.attrs["form"] = SUBSIDY_FORM_ID
    return form


def _tradein_card_documents(order, rows, documents, evidence):
    """T-428（使用者 2026-12-04）：文件和它對應的文字放在同一列，左圖右文。

    回傳（卡片裡各列的圖片側, 留在「補助文件」清單的列）。只搬顯示位置：上傳類型、
    「已上傳 n／m」件數與附件分頁的文件格都照 subsidy_document_rows，不受影響。
    - 有汰舊、新舊車主不同人：舊車主證件正反面、存摺、新車主存摺、行照、報廢證明、回收管制聯都搬進卡片，清單只剩聲明書。
    - 有汰舊、同一人：新舊存摺合成一列（顯示順序 舊車主存摺 → 新車主存摺 → 下訂附件，按「拍照／上傳」存成
      舊車主存摺封面，跟現行件數規則一致）；舊車主證件正反面照舊留在清單（沿用下訂附件）。
    - 沒有汰舊：只有新車主存摺封面搬進卡片，其他照舊。
    """
    T = SubsidyDocument.DocumentType
    by_type = {row["type"]: row for row in rows}
    if not order.can_manage_subsidy:
        return {}, rows

    def side(document_type, title, *, document=None, found=None, reused_label="", inactive=False):
        if inactive:
            return {"type": document_type, "title": title, "inactive": True}
        row = by_type.get(document_type, {})
        document = document if document is not None else row.get("document")
        found = None if document else (found if found is not None else row.get("existing_evidence"))
        return {"type": document_type, "title": title, "document": document, "evidence": found,
                "reused_label": reused_label if found else "", "inactive": False}

    if not order.is_trade_in_subsidy:
        cards = {T.NEW_OWNER_BANKBOOK: side(T.NEW_OWNER_BANKBOOK, "新車主存摺封面（選填）", reused_label="車主存摺封面")}
    elif order.old_owner_same_as_owner:
        merged = documents.get(T.OLD_OWNER_BANKBOOK) or documents.get(T.NEW_OWNER_BANKBOOK)
        cards = {
            T.OLD_OWNER_ID_FRONT: side(T.OLD_OWNER_ID_FRONT, "身分證正面", inactive=True),
            T.OLD_OWNER_ID_BACK: side(T.OLD_OWNER_ID_BACK, "身分證反面", inactive=True),
            T.OLD_OWNER_BANKBOOK: side(T.OLD_OWNER_BANKBOOK, "存摺封面（新舊車主同一人）", document=merged,
                                       found=evidence.get(T.OLD_OWNER_BANKBOOK), reused_label="車主存摺封面"),
            T.NEW_OWNER_BANKBOOK: side(T.NEW_OWNER_BANKBOOK, "新車主存摺封面（選填）", inactive=True),
        }
    else:
        cards = {
            T.OLD_OWNER_ID_FRONT: side(T.OLD_OWNER_ID_FRONT, "身分證正面", reused_label="舊車主證件正面"),
            T.OLD_OWNER_ID_BACK: side(T.OLD_OWNER_ID_BACK, "身分證反面", reused_label="舊車主證件反面"),
            T.OLD_OWNER_BANKBOOK: side(T.OLD_OWNER_BANKBOOK, "存摺封面", reused_label="舊車主存摺封面"),
            # T-428 追加（使用者 2026-12-04 選 B）：撥款帳戶（新車主）搬到這一列，標題不再寫「選填」。
            T.NEW_OWNER_BANKBOOK: side(T.NEW_OWNER_BANKBOOK, "新車主存摺封面", reused_label="車主存摺封面"),
        }
    if order.is_trade_in_subsidy:
        for document_type in (T.OLD_VEHICLE_REGISTRATION, T.SCRAP_CERTIFICATE, T.RECYCLING_RECEIPT):
            cards[document_type] = side(document_type, T(document_type).label)
    moved = {key for key, card in cards.items() if not card["inactive"]} | (
        {T.NEW_OWNER_BANKBOOK} if order.is_trade_in_subsidy else set())
    return {str(key): card for key, card in cards.items()}, [row for row in rows if row["type"] not in moved]


@login_required
def order_detail(request, pk, *, commission_form=None, workspace_context_only=False):
    from sales.services import historical_delivery
    from sales.services.profit_access import profit_is_unlocked
    from sales.services.order_intake import scoped_orders
    order = get_object_or_404(
        SalesOrder.objects.select_related(
            "source",
            "commission_recipient",
            "vehicle_model",
            "color",
            "allocated_vehicle",
            "allocated_vehicle__location_store",
            "allocated_vehicle__current_dealer",
            "delivery_record",
            "operations",
        ).prefetch_related(
            "accessories",
            "other_fees",
            "events",
            "changes",
            "registration_documents",
            "subsidy_documents",
            "subsidy_items",
            "payment_records",
        ),
        pk=pk,
    )
    registration_documents = {
        document.document_type: document
        for document in order.registration_documents.all()
        if document.document_type
        not in RegistrationDocument.multi_document_types()
    }
    required_types = order.required_registration_document_types()
    registration_document_rows = [
        {
            "type": document_type,
            "label": RegistrationDocument.DocumentType(document_type).label,
            "required": document_type in required_types,
            "document": registration_documents.get(document_type),
        }
        for document_type in RegistrationDocument.active_fixed_document_types()
    ]
    subsidy_documents = {
        document.document_type: document
        for document in order.subsidy_documents.all()
    }
    subsidy_required_types = order.required_subsidy_document_types()
    subsidy_evidence = order.subsidy_intake_evidence()
    subsidy_required_types_when_enabled = (
        order.subsidy_document_types_when_enabled()
    )
    subsidy_document_rows = [
        {
            "type": document_type,
            "label": label,
            "required": document_type in subsidy_required_types,
            "required_when_enabled": (
                document_type in subsidy_required_types_when_enabled
            ),
            "document": subsidy_documents.get(document_type),
            "existing_evidence": subsidy_evidence.get(document_type),
        }
        for document_type, label in SubsidyDocument.DocumentType.choices
        if document_type != SubsidyDocument.DocumentType.OTHER
        and (
            document_type
            not in {
                SubsidyDocument.DocumentType.OWNER_DECLARATION,
                SubsidyDocument.DocumentType.OLD_OWNER_BANKBOOK,
            }
            or document_type in subsidy_required_types
            or document_type in subsidy_required_types_when_enabled
            or document_type in subsidy_documents
        )
    ]
    tradein_docs, subsidy_list_rows = _tradein_card_documents(
        order, subsidy_document_rows, subsidy_documents, subsidy_evidence,
    )
    slot_groups = group_slots(document_slots(
        order, request, registration_document_rows, subsidy_document_rows,
    ))
    other_attachments = list(order.other_attachments.all())
    for attachment in other_attachments:
        # 「歸類到…」只列目前開放、且這個檔案格式能放的文件格。
        attachment.classify_groups = [
            (group["title"], options)
            for group in slot_groups
            if (options := [slot for slot in group["slots"] if slot.open and slot.accepts(attachment.name)])
        ]
    operations_profile = getattr(order, "operations", None)
    # 與「確認領牌完成」同一判斷；自動儲存回應的成本卡用同一份（T-331）。
    cost_card = vehicle_cost_card_context(order, operations_profile)
    vehicle_cost_is_manual = cost_card["vehicle_cost_is_manual"]
    settlement_cost_rule_missing = cost_card["settlement_cost_rule_missing"]
    balance_payment = next(
        (
            payment
            for payment in order.payment_records.all()
            if payment.system_key == "balance"
        ),
        None,
    )
    # 打開頁面只讀不寫（使用者 2026-11-06 T-114 方案 B）：沒有尾款列（例如已取消的單）就照沒有處理，
    # 應收當場以 payment_summary 計算；需要補建時用 resync_order_operations 指令。
    from .services.dealer_credit import credit_overview
    from .services.order_exception import exception_close_blockers
    detail_summary = payment_summary(order)
    from .services.order_intake import can_edit_finance
    # 交車時可在同一表單收尾款；尾款阻擋改在送出時連同收款一起驗證（與自動儲存回應共用同一判斷）。
    collect_balance, delivery_blockers = order_workspace.delivery_gate(request, order, detail_summary, balance_payment)
    deposit_payment = next((p for p in order.payment_records.all() if p.system_key == "deposit"), None)
    deposit_payment_form = None
    if (deposit_payment is not None or not order.is_cancelled_sale) and can_edit_finance(request.user):
        deposit_payment_form = DepositStepForm(prefix="deposit", order=order, payment=deposit_payment)
    exception_close_ready = (
        order.is_registration_complete and not order.is_delivered and not order.is_cancelled_sale
    )
    registration_missing = order.missing_registration_requirements()
    # Excel 匯入單不追蹤補助缺件（T-276）：不顯示「補助資料尚缺」，也不因此預設打開補助分頁。
    legacy_history = hasattr(order, "legacy_snapshot")
    subsidy_missing = [] if legacy_history else order.missing_subsidy_requirements()
    next_actions = build_order_next_actions(
        order,
        registration_missing=registration_missing,
        subsidy_missing=subsidy_missing,
    )
    from .services.order_steps import build_order_steps
    step_context = build_order_steps(
        order, next_actions=next_actions, requested=request.GET.get("tab", ""), summary=detail_summary
    )
    # 預設分頁＝目前步驟（下一步判斷只用來決定左側步驟的目前步驟，畫面不再另列建議區塊，使用者 2026-10-20）。
    active_tab = step_context["open_step"]
    commission_block_reason = order.commission_attribution_block_reason
    if commission_form is None and not commission_block_reason:
        commission_form = OrderCommissionAttributionForm(order=order, prefix="attribution")
    from sales.access.services import policy_for
    inline_order_context = {}
    if (not workspace_context_only and order.can_edit_content and can_edit_finance(request.user)
            and policy_for(request).route("order_edit", "POST", kwargs={"pk": order.pk})):
        # 沒有修改權限的人仍看唯讀摘要，不顯示會一直存不進去的表單。
        inline_order_context = _inline_order_form_context(request, order)
    dealer_rewards = order_dealer_rewards(order)
    dealer_commission = order_commission_display(order, operations_profile)
    response = TemplateResponse(
        request,
        "sales/order_detail.html",
        {
            **order_workspace.finance_context(request, order),
            **order_workspace.payout_summary_context(request, order),
            "order_workspace": True,
            "order": order,
            "historical_delivery_pending": historical_delivery.can_complete(order),
            **step_context,
            **inline_order_context,
            "deposit_payment": deposit_payment,
            "deposit_payment_form": deposit_payment_form,
            "collect_balance": collect_balance,
            "commission_form": commission_form,
            "commission_block_reason": commission_block_reason,
            "contract_form": SignedContractForm(instance=order),
            "privacy_consent_form": PrivacyConsentForm(instance=order),
            "tax_consent_form": TaxConsentForm(instance=order),
            "allocation_form": AllocationForm(order),
            "reallocation_form": ReallocationForm(order),
            # 訂單表單也在同頁（含隱藏的領牌日），領牌表單改用 reg_ 前綴避免欄位 id 重複。
            "registration_form": RegistrationStageForm(instance=order, auto_id="reg_%s"),
            # 同一格的發票號碼與發票日期（T-388），讀寫營運資料既有欄位。
            "registration_invoice_form": RegistrationInvoiceForm(instance=operations_profile, auto_id="reg_%s"),
            "registration_document_rows": registration_document_rows,
            "order_file_groups": collect_order_file_groups(order, request),
            "document_slot_groups": slot_groups,
            "other_attachments": other_attachments,
            "order_attachment_limit": OrderAttachment.MAX_PER_ORDER,
            "other_insurance_documents": order.registration_documents.filter(
                document_type=RegistrationDocument.DocumentType.OTHER_INSURANCE
            ),
            "other_registration_documents": order.registration_documents.filter(
                document_type=RegistrationDocument.DocumentType.OTHER
            ).order_by("created_at", "pk"),
            "registration_missing": registration_missing,
            # 必備文件都已上傳時，儲存領牌資料會直接完成領牌，按鈕改名並先確認。
            "registration_docs_ready": not [
                item for item in registration_missing if item not in {"完成配車", "實際領牌日期", "車牌號碼"}
            ],
            "subsidy_document_rows": subsidy_document_rows,
            "subsidy_list_rows": subsidy_list_rows,
            "tradein_docs": tradein_docs,
            "other_subsidy_documents": order.subsidy_documents.filter(
                document_type=SubsidyDocument.DocumentType.OTHER
            ),
            "subsidy_missing": subsidy_missing,
            "legacy_history": legacy_history,
            "subsidy_document_progress": order.subsidy_document_progress(),
            "subsidy_form": _subsidy_form_outside_fields(SubsidyDataForm(instance=order, auto_id="subsidy_%s")),
            "subsidy_item_formset": SubsidyItemFormSet(instance=order, prefix="subsidy_items"),
            "subsidy_name_suggestions": subsidy_name_suggestions(),
            "change_cards": build_order_change_cards(order.changes.all(), profit_unlocked=profit_is_unlocked(request)),
            "operations_profile": operations_profile,
            # 原廠獎勵活動明細與車行獎勵明細（T-149），唯讀。
            "incentive_applications": (
                list(operations_profile.incentive_applications.all()) if operations_profile else []
            ),
            "dealer_rewards": dealer_rewards,
            # 車行獎勵卡第一列的傭金（T-258），與收入與支出同一欄。
            "dealer_commission": dealer_commission,
            # T-315：卡片逐項列與給付頁同一筆的已給付狀態；能打開訂單頁就能勾（使用者 2026-11-24）。
            "order_payouts": (
                order_payout_card(order, dealer_commission, dealer_rewards)
                if dealer_commission or dealer_rewards["lines"] else None
            ),
            "can_operate_payouts": policy_for(request).route(
                "order_dealer_payout_update", "POST", kwargs={"pk": order.pk}),
            "can_view_payouts": policy_for(request).screen("dealer_payouts", "view"),
            "vehicle_cost_is_manual": vehicle_cost_is_manual,
            "settlement_cost_rule_missing": settlement_cost_rule_missing,
            "vehicle_cost_reset_rule": cost_card["vehicle_cost_reset_rule"],
            "active_tab": active_tab,
            "delivery_record": getattr(order, "delivery_record", None),
            "delivery_form": DeliveryCompletionForm(order),
            "balance_payment": balance_payment,
            "balance_payment_form": (
                _delivery_balance_form(balance_payment, detail_summary["delivery_due"])
                if collect_balance
                else None
            ),
            # 尾款應收的計算式（使用者 2026-10-22 T-73），與交車判斷同一份 payment_summary。
            "balance_breakdown": order_workspace.delivery_breakdown(order, detail_summary, collect_balance),
            # T-399 A-05：頁首「收款：應收・已收・尚欠」，與收入與支出步驟副標同一份 payment_summary；取消類的單不列。
            "hero_receipt": None if order.is_cancelled_sale else detail_summary,
            "delivery_blockers": delivery_blockers,
            "dealer_credit": credit_overview(order, detail_summary) if not order.is_delivered else None,
            "exception_close_form": ExceptionCloseForm(order) if exception_close_ready else None,
            "exception_close_blockers": exception_close_blockers(order) if exception_close_ready else [],
            "cancellation_form": CancellationRequestForm(auto_id="cancel_%s"),
            "refund_form": RefundCompletionForm(order) if order.status == SalesOrder.Status.CANCEL_REFUND_PENDING else None,
            "positioned_templates": PositionedPrintTemplate.objects.filter(active=True).order_by(
                "document_type", "-version"
            ),
        },
        status=400 if commission_form is not None and commission_form.is_bound and commission_form.errors else 200,
    )
    # 訂單頁表單的 widget 用快速輸出，HTML 與內建模板逐字相同（T-281 h）。
    from .form_rendering import use_fast_widgets
    use_fast_widgets(response.context_data)
    return response.context_data if workspace_context_only else response


@login_required
@require_http_methods(["POST"])
def order_commission_attribution_update(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_related("source"), pk=pk)
    destination = f"{reverse('order_detail', args=[pk])}#commission-attribution"
    if order.commission_attribution_block_reason:
        messages.error(request, order.commission_attribution_block_reason)
        return redirect(destination)
    form = OrderCommissionAttributionForm(request.POST, order=order, prefix="attribution")
    if form.is_valid():
        recipient = form.cleaned_data["commission_recipient"]
        try:
            changed = change_order_commission_recipient(
                order_id=pk, recipient_id=recipient.pk if recipient else None,
                expected_revision=form.cleaned_data["order_revision"],
                actor_name=_editing_name(request.user), editing_session=request.session.session_key,
                presence_timeout=ORDER_PRESENCE_TIMEOUT,
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            if changed:
                messages.success(request, "台數與傭金歸屬已更新；原訂單內容與金額不變。")
            else:
                messages.info(request, "歸屬未變更，沒有新增調整紀錄。")
            return redirect(destination)
    return order_detail(request, pk, commission_form=form)


def _operations_snapshot(profile):
    values = {}
    for field in profile._meta.fields:
        if field.name in {
            "id", "order", "created_at", "updated_at", "updated_by",
            "manual_financial_fields",
            "vehicle_control_password_encrypted", "battery_password_encrypted",
        }:
            continue
        value = getattr(profile, field.name)
        values[field.name] = "" if value is None else str(value)
    values["payment_records"] = [
        {name: "" if value is None else str(value) for name, value in row.items()}
        for row in profile.order.payment_records.order_by("pk").values(
            "pk", "item_name", "receipt_kind", "expected_amount", "expected_amount_override_reason",
            "received_amount", "received_on", "confirmed", "confirmed_by", "confirmed_at",
            "payment_method", "receiving_account", "card_principal", "card_fee_charged",
            "bank_card_fee", "note", "proof",
        )
    ]
    return values


def _payment_deletion_snapshot(payment):
    """刪除收款前的內容快照（處理紀錄用）：項目、分類、應收、實收、日期、方式、確認狀態與備註。"""
    parts = [
        payment.item_name or "收款",
        payment.receipt_kind_label,
        f"實收 ${payment.received_amount or 0:,.0f}",
        f"應收 ${payment.expected_amount or 0:,.0f}",
    ]
    if payment.received_on:
        parts.append(f"{payment.received_on:%Y/%m/%d}")
    if payment.payment_method:
        parts.append(payment.payment_method)
    if payment.confirmed and payment.confirmed_at:
        parts.append(f"已確認（{payment.confirmed_by or '未記錄'} · {timezone.localtime(payment.confirmed_at):%Y/%m/%d %H:%M}）")
    else:
        parts.append("已確認" if payment.confirmed else "未確認")
    if payment.note:
        parts.append(f"備註：{payment.note}")
    return {"item_name": payment.item_name or "收款", "text": "；".join(parts)[:480]}


def _delivery_balance_form(balance_payment, due):
    """交車表單的尾款欄位（使用者 2026-10-22 T-73）：區塊放在交車步驟最上方、交車表單外，以 form 屬性併入交車表單送出。"""
    form = DeliveryPaymentForm(instance=balance_payment, prefix="balance", due=due)
    for field in form.fields.values():
        field.widget.attrs["form"] = "delivery-completion-form"
    return form


def _record_duplicate_acknowledgements(order, forms, user):
    for form in forms:
        duplicate = getattr(form, "duplicate_of", None)
        if duplicate is not None and form.cleaned_data.get("duplicate_confirmed"):
            OrderEvent.objects.create(
                order=order,
                event_type="duplicate_payment_confirmed",
                description=(
                    f"確認 {form.instance.item_name} 與 {duplicate.item_name} 同日同額"
                    f"（{duplicate.received_amount:,.0f} 元）為不同筆收款。"
                ),
                actor_name=_editing_name(user),
            )


def _record_settlement_gap(order, before, user):
    """已交付訂單的應收或實收異動後，留下補收／退差待辦的起點紀錄。"""
    after = settlement_gap(order)
    if after == before or not after:
        return
    parts = []
    if after["due"]:
        parts.append(f"待補收 {after['due']:,.0f} 元")
    if after["overpaid"]:
        parts.append(f"溢收待退 {after['overpaid']:,.0f} 元")
    OrderEvent.objects.create(
        order=order,
        event_type="settlement_gap",
        description="交付後金額異動：" + "、".join(parts) + "。",
        actor_name=_editing_name(user),
    )
    from .services.notifications import notify
    notify("settlement_gap", order, f"訂單 {order.number} 交付後有帳務差額", "、".join(parts) + "。",
           dedupe_suffix=f"{after['due']}:{after['overpaid']}")


@login_required
@transaction.atomic
def order_operations(request, pk):
    order = get_object_or_404(
        SalesOrder.objects.select_for_update(of=("self",)).select_related(
            "vehicle_model", "color", "allocated_vehicle"
        ),
        pk=pk,
    )
    # GET 只顯示已存的收支，不再同步寫入（T-114 方案 B）；送出時下面的儲存流程照舊同步。
    profile = OrderOperationsProfile.objects.filter(order=order).first()
    if profile is None:
        if request.method == "POST":
            sync_order_operations(order.pk)
            profile = OrderOperationsProfile.objects.get(order=order)
        else:
            # 還沒有收支資料的舊單：先以空白收支顯示，不存檔；第一次送出時才建立。
            profile = OrderOperationsProfile(order=order)
    baseline = order_save.operations_baseline(order, profile)
    # 工作台各步驟只送出自己的區段；未指定時（獨立營運頁）維持整張表單。
    section = request.POST.get("_section") if request.method == "POST" else None
    if section not in {"finance", "subsidy", "old_vehicle", "fulfillment"}:
        section = None if order_workspace.is_workspace_save(request) else "standalone"
    form = OrderOperationsForm(
        request.POST or None,
        instance=profile,
        prefix="operations",
        section=section,
    )
    if order_workspace.is_workspace_save(request):
        for name in ("subsidy_amount", "subsidy_applied_on"):
            if name in form.fields:
                form.fields[name].disabled = True
    payment_formset = order_workspace.payment_formset_for(
        order,
        request.POST or None,
        request.FILES or None,
    ) if section in {None, "finance", "standalone"} else None
    if request.method == "POST" and form.is_valid() and (payment_formset is None or payment_formset.is_valid()):
        order_save.save_operations(order, profile, form, payment_formset, baseline, user=request.user)
        if order_workspace.is_workspace_save(request):
            return order_workspace.saved(request, order, form=form, formsets=tuple(f for f in (payment_formset,) if f is not None))
        messages.success(request, "營運、收款及損益資料已更新。")
        return redirect("order_operations", pk=order.pk)
    # ModelForm 驗證會改動 instance；未儲存的輸入不得冒充已入帳的摘要。
    if request.method == "POST":
        profile.refresh_from_db()
        if order_workspace.is_workspace_save(request):
            if form.stale_revision:
                return order_workspace.save_error(form.STALE_REVISION_MESSAGE, status=409)
            # 畫面上的收款列已被系統刪掉或換掉（例如改了訂單來源、付款方式後同步重建）：錯誤落在隱藏的列編號，
            # 畫面沒有紅字可看，改成明確請使用者重新整理（使用者 2026-11-07 UAT p2，SO20261107-91529C）。
            if payment_formset is not None and any("id" in row.errors for row in payment_formset.forms):
                return order_workspace.save_error(order_workspace.STALE_PAYMENT_ROWS_MESSAGE, status=409)
            message = " ".join(["收支資料未儲存，請修正下列欄位。", *(payment_formset.non_form_errors() if payment_formset is not None else [])])
            return order_workspace.save_error(message, forms=(form, *(payment_formset.forms if payment_formset is not None else ())))
    return render(
        request,
        "sales/order_operations.html",
        {
            "order": order,
            "profile": profile,
            "form": form,
            "payment_formset": payment_formset,
            "receipt_summary": payment_summary(order),
            **order_workspace.payment_ledger_context(order),
            **order_workspace.finance_overview_context(form, profile, order),
            "manual_financial_fields": profile.manual_financial_fields or [],
            "is_electric": order.vehicle_model.energy_type
            != VehicleModel.EnergyType.GAS,
            "discount_request_form": DiscountRequestForm(
                initial={"amount": order.discount_requested_amount or None}
            ),
            "discount_decision_form": DiscountDecisionForm(initial={"decision": "approve"}),
        },
    )


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def order_discount_note(request, pk):
    """T-257：訂單頁內部折扣卡的優惠備註（內部，不印訂購單），只接受訂單頁的自動儲存。"""
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if not order_workspace.is_workspace_save(request):
        return redirect("order_detail", pk=pk)
    return order_workspace.save_discount_note(request, order, DiscountNoteForm(request.POST))


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def order_vehicle_cost_reset(request, pk):
    """T-338：收支「改回依規則計算」，只接受訂單頁的自動儲存。"""
    order = get_object_or_404(SalesOrder.objects.select_for_update(of=("self",)), pk=pk)
    if not order_workspace.is_workspace_save(request):
        return redirect("order_detail", pk=pk)
    return order_workspace.reset_vehicle_cost(request, order)


@login_required
@transaction.atomic
def order_discount_request(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method == "POST" and order_workspace.is_workspace_save(request):
        return order_workspace.apply_inline_discount(request, order, DiscountRequestForm(request.POST, total=order.pre_discount_total))
    if request.method != "POST" or not order.is_editable:
        messages.error(request, "已交付、完成或取消的訂單不可再申請折扣。")
        return redirect("order_operations", pk=pk)
    form = DiscountRequestForm(request.POST, total=order.pre_discount_total)
    if not form.is_valid():
        messages.error(request, "折扣申請未送出：" + " ".join(error for errors in form.errors.values() for error in errors))
        return redirect("order_operations", pk=pk)
    from sales.access.services import policy_for
    from sales.services.order_intake import can_edit_finance
    if can_edit_finance(request.user) and policy_for(request).route("order_discount_decide", "POST"):
        # 有核定權限的人送出即生效，與金額收支頁、下單優惠一致；不再留下沒有畫面可核准、會擋交車的待確認申請。
        from sales.services.order_discount import approve_discount_now
        before = order.approved_discount_amount
        approve_discount_now(order, amount=form.cleaned_data["amount"], reason="",
                             actor_name=_editing_name(request.user), note="申請人具核定權限，送出即生效")
        order.save()
        sync_order_operations(order.pk, update_receivables=True)
        OrderChange.objects.create(order=order, actor_name=_editing_name(request.user),
            reason=discount_summary(before, order.approved_discount_amount),
            changes={"approved_discount_amount": {"before": str(before), "after": str(order.approved_discount_amount)}})
        OrderEvent.objects.create(order=order, actor_name=_editing_name(request.user), event_type="discount_decided",
            description=f"直接核定折扣 {order.approved_discount_amount:,.0f} 元。未變更分期撥款、成本與佣金。")
        messages.success(request, "折扣已套用並重算應收。")
        return redirect("order_operations", pk=pk)
    order.discount_requested_amount = form.cleaned_data["amount"]
    order.discount_basis_total = order.pre_discount_total
    discount_detail = (f"總價 {order.pre_discount_total:,.0f} 元 × {form.cleaned_data['rate']} 折；" if form.cleaned_data.get("mode") == "rate" else f"總價 {order.pre_discount_total:,.0f} 元減少 {form.cleaned_data['amount']:,.0f} 元；")
    order.discount_reason = ""
    order.discount_status = SalesOrder.DiscountStatus.PENDING
    order.discount_requested_at = timezone.now()
    order.discount_requested_by = _editing_name(request.user)
    order.discount_decided_at = None
    order.discount_decided_by = ""
    order.discount_decision_note = ""
    order.save(
        update_fields=[
            "discount_requested_amount", "discount_basis_total", "discount_reason", "discount_status",
            "discount_requested_at", "discount_requested_by", "discount_decided_at",
            "discount_decided_by", "discount_decision_note", "updated_at",
        ]
    )
    OrderEvent.objects.create(
        order=order,
        event_type="discount_requested",
        description=discount_detail.rstrip("；"),
        actor_name=_editing_name(request.user),
    )
    messages.success(request, "折扣申請已送出；核准前不會改變應收金額。")
    return redirect("order_operations", pk=pk)


@login_required
@transaction.atomic
def order_discount_decide(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST" or order.discount_status != SalesOrder.DiscountStatus.PENDING:
        messages.error(request, "目前沒有待確認的折扣申請。")
        return redirect("order_operations", pk=pk)
    form = DiscountDecisionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "折扣確認失敗，請重新選擇處理結果。")
        return redirect("order_operations", pk=pk)
    old_calculated = order.calculated_balance
    old_expected = order.calculate_balance()
    was_automatic = order.actual_balance in {old_calculated, old_expected}
    approved = form.cleaned_data["decision"] == "approve"
    if approved and (not order.is_editable or (order.discount_basis_total is not None and order.discount_basis_total != order.pre_discount_total)):
        messages.error(request, "訂單狀態或折扣前總價已變更，請重新確認並申請折扣。")
        return redirect("order_operations", pk=pk)
    if approved and order.discount_requested_amount > order.pre_discount_total:
        messages.error(request, "訂單總價已變更，原優惠超過目前總價，請重新申請。")
        return redirect("order_operations", pk=pk)
    before_amount = order.approved_discount_amount
    order.approved_discount_amount = order.discount_requested_amount if approved else before_amount
    order.discount_status = SalesOrder.DiscountStatus.APPROVED if approved else SalesOrder.DiscountStatus.REJECTED
    order.discount_decided_at = timezone.now()
    order.discount_decided_by = _editing_name(request.user)
    order.discount_decision_note = form.cleaned_data["note"]
    order.calculated_balance = order.calculate_balance()
    if was_automatic:
        order.actual_balance = order.calculated_balance
    elif order.actual_balance != order.calculated_balance:
        order.balance_adjustment_reason = (
            f"{order.balance_adjustment_reason}；" if order.balance_adjustment_reason else ""
        ) + "折扣核准後保留原人工尾款"
    order.save(
        update_fields=[
            "approved_discount_amount", "discount_status", "discount_decided_at",
            "discount_decided_by", "discount_decision_note", "calculated_balance",
            "actual_balance", "updated_at",
            "balance_adjustment_reason",
        ]
    )
    sync_order_operations(order.pk)
    OrderChange.objects.create(
        order=order,
        reason=f"折扣申請{'核准' if approved else '不採用'}",
        changes={
            "approved_discount_amount": {
                "before": str(before_amount),
                "after": str(order.approved_discount_amount),
            }
        },
        actor_name=_editing_name(request.user),
    )
    OrderEvent.objects.create(
        order=order,
        event_type="discount_decided",
        description=f"折扣申請{'已核准並套用' if approved else '未採用'}：{order.discount_requested_amount:,.0f} 元",
        actor_name=_editing_name(request.user),
    )
    messages.success(request, "折扣已核准並重算應收。" if approved else "折扣申請已標記為不採用。")
    return redirect("order_operations", pk=pk)


@login_required
def order_secret_reveal(request, pk):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "僅接受 POST。"}, status=405)
    order = get_object_or_404(SalesOrder, pk=pk)
    profile = get_object_or_404(OrderOperationsProfile, order=order)
    field = request.POST.get("field")
    encrypted_fields = {
        "vehicle_control_password": profile.vehicle_control_password_encrypted,
        "battery_password": profile.battery_password_encrypted,
    }
    if field not in encrypted_fields:
        return JsonResponse({"ok": False, "error": "不支援的欄位。"}, status=400)
    value = decrypt_secret(encrypted_fields[field])
    OrderEvent.objects.create(
        order=order,
        event_type="secret_viewed",
        description=f"查看{'車控' if field == 'vehicle_control_password' else '電池合約'}密碼",
        actor_name=_editing_name(request.user),
    )
    return JsonResponse({"ok": True, "value": value})


@login_required
def order_payout_reveal(request, pk):
    """顯示完整匯款帳戶；只接受 POST，每次查看都寫入訂單紀錄。"""
    from sales.services.order_intake import scoped_orders
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "僅接受 POST。"}, status=405)
    order = get_object_or_404(scoped_orders(request.user), pk=pk)
    profile = get_object_or_404(OrderOperationsProfile, order=order)
    OrderEvent.objects.create(
        order=order,
        event_type="payout_account_viewed",
        description="查看補助撥款匯款帳戶",
        actor_name=_editing_name(request.user),
    )
    return JsonResponse({"ok": True, "value": profile.remittance_account})


def _order_snapshot(order):
    excluded = {
        "id",
        "created_at",
        "updated_at",
        "revision",
        "editing_session",
        "editing_by",
        "editing_at",
        "calculated_balance",
        "old_owner_ocr_name",
        "old_owner_ocr_id_number",
        "id_front_crop",
        "id_back_crop",
    }
    snapshot = {}
    for field in order._meta.concrete_fields:
        if field.name in excluded:
            continue
        value = field.value_from_object(order)
        if field.name == "payment_splits":
            # 付款方式明細以「現金 $20,000＋分期 $59,800」記錄，異動歷程才看得懂。
            value = "＋".join(f"{row['label']} ${int(row['amount']):,}" for row in order.payment_split_rows)
        snapshot[field.verbose_name] = str(value or "")
    if order.source_type in {SalesOrder.SourceType.DEALER, SalesOrder.SourceType.STORE}:
        snapshot["台數與傭金歸屬車行"] = str(order.effective_commission_recipient or "")
    snapshot["配件"] = [
        {
            "名稱": line.name,
            "數量": line.quantity,
            "類型": "配件金" if line.is_credit else line.get_line_type_display(),
            "售價": str(line.amount),
            "工資": str(line.labor_fee),
            "總價": str(line.display_total),
            "備註": line.note,
        }
        for line in order.accessories.all()
    ]
    snapshot["其他費用"] = [
        {"項目": line.name, "金額": str(line.amount)}
        for line in order.other_fees.all()
    ]
    return snapshot


def _snapshot_changes(before, after):
    return {
        key: {"before": before.get(key), "after": after.get(key)}
        for key in sorted(set(before) | set(after))
        if before.get(key) != after.get(key)
    }


def _schedule_replaced_identity_file_cleanup(order, previous_names):
    """Delete replaced identity photos only after the order transaction commits."""
    current_names = {
        field_name: getattr(getattr(order, field_name), "name", "")
        for field_name in ("id_front", "id_back")
    }
    for field_name, previous_name in previous_names.items():
        if not previous_name or previous_name == current_names.get(field_name):
            continue
        storage = SalesOrder._meta.get_field(field_name).storage

        def delete_if_unreferenced(name=previous_name, file_storage=storage):
            order_reference = SalesOrder.objects.filter(
                Q(id_front=name) | Q(id_back=name)
            ).exists()
            draft_reference = OrderDraft.objects.filter(
                Q(id_front=name) | Q(id_back=name)
            ).exists()
            if not order_reference and not draft_reference:
                file_storage.delete(name)

        transaction.on_commit(delete_if_unreferenced)


def _schedule_model_file_cleanup(model, field_name, previous_name):
    """Delete a replaced file after commit when no row still references it."""
    if not previous_name:
        return
    storage = model._meta.get_field(field_name).storage

    def delete_if_unreferenced():
        if not model._default_manager.filter(
            **{field_name: previous_name}
        ).exists():
            storage.delete(previous_name)

    transaction.on_commit(delete_if_unreferenced)


def _inline_order_form_context(request, order, form=None, formset=None, fee_formset=None):
    """訂單頁「訂車與配件」步驟內的訂單表單；儲存走 order_edit 的自動儲存。"""
    from sales.access.services import policy_for
    form = form or OrderEditForm(instance=order)
    for field in ("is_trade_in_subsidy", "old_owner_different"):
        form.fields.pop(field, None)
    # 訂單來源改在頁首右上角的小卡編輯（使用者 2026-10-21）：欄位放在表單外，以 form 屬性併入同一張訂單表單自動儲存。
    for field in ("source_type", "source"):
        if field in form.fields:
            form.fields[field].widget.attrs["form"] = "order-form"
    return {
        "form": form,
        # 既有列的配件名稱下拉共用新增列範本的清單（T-281 h）。
        "formset": formset or OrderPageAccessoryFormSet(instance=order, form_kwargs={"allow_manual": True, "purchase_only": not policy_for(request).screen("order_gift", "operate")}).share_product_options(),
        "fee_formset": fee_formset or OrderPageOtherFeeFormSet(instance=order, prefix="other_fees"),
        "inline_order_form": True,
        "document_source": order,
        "document_model": "order",
        "vehicle_rate_data": _vehicle_rate_data(),
        "accessory_product_data": _accessory_product_data(),
    }


@login_required
@transaction.atomic
def order_edit(request, pk):
    from sales.access.services import policy_for
    order = get_object_or_404(
        SalesOrder.objects.select_for_update(),
        pk=pk,
    )
    if not order.can_edit_content:
        locked_message = (
            "此訂單已取消，內容已鎖定。" if order.status == SalesOrder.Status.CANCELLED
            else "此訂單已進入取消流程，內容已鎖定；請完成退款結算。"
        )
        if order_workspace.is_workspace_save(request):
            return order_workspace.save_error(locked_message, status=409)
        messages.error(request, locked_message)
        return redirect("order_detail", pk=pk)
    if request.method != "POST":
        # 不再有獨立的編輯頁：訂單內容直接在訂單頁「訂車與配件」修改並自動儲存。
        return redirect(order_step_url(pk, "order"))
    # 訂單頁自動儲存不獨佔編輯：同時開啟的人都能改，靠版本號避免互相覆蓋。
    if not order_workspace.is_workspace_save(request) and not _claim_edit_lock(order, request, ORDER_PRESENCE_TIMEOUT):
        messages.error(
            request,
            f"此訂單目前由 {order.editing_by or '其他人員'} 編輯，暫時只能查看。",
        )
        return redirect("order_detail", pk=pk)

    if request.method == "POST":
        try:
            submitted_revision = int(request.POST.get("_order_revision", 0))
        except (TypeError, ValueError):
            submitted_revision = 0
        if submitted_revision != order.revision:
            if order_workspace.is_workspace_save(request):
                return order_workspace.save_error("此訂單已更新，請先核對最新資料；本次未覆寫，您的輸入仍保留。", status=409)
            messages.error(request, "此訂單已被其他人更新，請重新載入後再修改。")
            return redirect("order_edit", pk=pk)

        baseline = order_save.content_baseline(order)
        completed_correction = baseline.completed_correction
        form = OrderEditForm(request.POST, request.FILES, instance=order)
        if order_workspace.is_workspace_save(request) or request.POST.get("_workspace") == "1":
            for field in ("is_trade_in_subsidy", "old_owner_different"):
                form.fields.pop(field, None)
        formset = OrderPageAccessoryFormSet(request.POST, instance=order, form_kwargs={"allow_manual": True, "purchase_only": not policy_for(request).screen("order_gift", "operate")})
        fee_formset = OrderPageOtherFeeFormSet(
            request.POST, instance=order, prefix="other_fees"
        )
        if form.is_valid() and formset.is_valid() and fee_formset.is_valid():
            result = order_save.save_order_content(order, form, formset, fee_formset, baseline, user=request.user, posted=request.POST)
            order, learned_accessories = result.order, result.learned_accessories
            if order_workspace.is_workspace_save(request):
                # 改了車型／車色（含 T-122 換車）：頁首車輛資料與配車候選清單都要跟著換，整頁重新載入。
                # 未配車時也一樣，否則畫面仍顯示舊車色、配車清單仍是舊車色庫存（UAT 2026-11-07 T-129）。
                vehicle_changed = (baseline.previous_vehicle_model_id, baseline.previous_color_id) != (order.vehicle_model_id, order.color_id)
                extra = {"reload": True} if vehicle_changed or form.unallocate_requested else {}
                # 新加進主檔的配件名稱交給畫面放進名稱選單，下一列不必重新整理就選得到（T-177）。
                extra.update(_learned_accessory_payload(learned_accessories))
                return order_workspace.saved(request, order, form=form, formsets=(formset, fee_formset), extra=extra or None)
            messages.success(request, "訂單內容已更新，變更紀錄已保存。")
            if completed_correction:
                messages.info(request, "完成後修正已保存，交付狀態不變；如有調整金額，請至訂單作業確認應收差額。")
            return redirect("order_detail", pk=pk)
    else:
        form = OrderEditForm(instance=order)
        formset = OrderPageAccessoryFormSet(instance=order, form_kwargs={"allow_manual": True, "purchase_only": not policy_for(request).screen("order_gift", "operate")})
        fee_formset = OrderPageOtherFeeFormSet(instance=order, prefix="other_fees")

    if request.method == "POST" and order_workspace.is_workspace_save(request):
        return order_workspace.save_error("訂單內容未儲存，請修正下列欄位。", forms=(form, *formset.forms, *fee_formset.forms))
    context = order_detail(request, pk, workspace_context_only=True)
    for field in ("is_trade_in_subsidy", "old_owner_different"):
        form.fields.pop(field, None)
    from .form_rendering import use_fast_widgets
    return render(
        request,
        "sales/order_detail.html",
        use_fast_widgets({
            **context,
            "form": form,
            "formset": formset,
            "fee_formset": fee_formset,
            "editing_order": order,
            "document_source": order,
            "document_model": "order",
            "vehicle_rate_data": _vehicle_rate_data(),
            "accessory_product_data": _accessory_product_data(),
        }),
    )


@login_required
@transaction.atomic
def order_edit_presence(request, pk):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "僅接受 POST。"}, status=405)
    if not request.session.session_key:
        request.session.create()
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    session_key = request.session.session_key
    now = timezone.now()
    mine = order.editing_session == session_key
    active = bool(
        order.editing_session
        and order.editing_at
        and order.editing_at >= now - ORDER_PRESENCE_TIMEOUT
    )
    if request.POST.get("action") == "release":
        if mine:
            order.editing_session = ""
            order.editing_by = ""
            order.editing_at = None
            SalesOrder.objects.filter(pk=order.pk).update(
                editing_session="", editing_by="", editing_at=None
            )
        return JsonResponse({"ok": True, "active": False})
    if active and not mine:
        return JsonResponse(
            {
                "ok": True,
                "active": True,
                "mine": False,
                "editing_by": order.editing_by or "其他人員",
            }
        )
    editing_by = _editing_name(request.user)
    SalesOrder.objects.filter(pk=order.pk).update(
        editing_session=session_key, editing_by=editing_by, editing_at=now
    )
    return JsonResponse(
        {"ok": True, "active": True, "mine": True, "editing_by": editing_by}
    )


@login_required
def contract_print(request, pk):
    order = get_object_or_404(
        SalesOrder.objects.select_related(
            "source", "vehicle_model", "color"
        ).prefetch_related("accessories", "other_fees"),
        pk=pk,
    )
    from sales.services.print_company import ensure_order_company
    ensure_order_company(order)
    try:
        pdf = build_order_contract_pdf(order)
    except ValidationError:
        from sales.print_company_views import print_company_missing
        return _protect_private_response(print_company_missing(request, order))
    response = FileResponse(
        BytesIO(pdf),
        content_type="application/pdf",
        filename=f"{order.number}.pdf",
    )
    response["Content-Disposition"] = (
        f'inline; filename="{order.number}.pdf"; '
        f"filename*=UTF-8''{order.number}%E8%A8%82%E8%B3%BC%E5%96%AE.pdf"
    )
    return _protect_private_response(response)


@login_required
def privacy_consent_print(request, pk):
    order = get_object_or_404(SalesOrder, pk=pk)
    from sales.services.print_company import ensure_order_company
    ensure_order_company(order)
    try:
        pdf = build_privacy_consent_pdf(order)
    except ValidationError:
        from sales.print_company_views import print_company_missing
        return _protect_private_response(print_company_missing(request, order))
    response = FileResponse(
        BytesIO(pdf),
        content_type="application/pdf",
    )
    response["Content-Disposition"] = (
        f'inline; filename="{order.number}-privacy-consent.pdf"; '
        f"filename*=UTF-8''{order.number}%E5%80%8B%E8%B3%87%E5%90%8C%E6%84%8F%E6%9B%B8.pdf"
    )
    return _protect_private_response(response)


@login_required
def order_documents_print(request, pk):
    order = get_object_or_404(
        SalesOrder.objects.select_related(
            "source", "vehicle_model", "color"
        ).prefetch_related("accessories", "other_fees"),
        pk=pk,
    )
    from sales.services.print_company import ensure_order_company, validate_header
    ensure_order_company(order)
    try:
        validate_header(order.print_company_snapshot)
    except ValidationError:
        from sales.print_company_views import print_company_missing
        return _protect_private_response(print_company_missing(request, order))
    # 勾選面板以 POST 送出（T-158）；「列印全部客戶簽署文件」等連結仍是 GET。
    requested = (request.POST if request.method == "POST" else request.GET).getlist("part")
    parts = [part for part in PRINT_PARTS if part in requested] if requested else list(PRINT_PARTS)
    # T-158：SUZUKI 油車且有汰舊，欣鈴退稅同意書和訂購單、個資同意書一起印（紙本簽名，不屬於電子簽署文件）。
    from sales.services.tax_consent_pdf import append_tax_consent, needs_tax_consent, payout_account_text
    with_tax_consent = needs_tax_consent(order) and (not requested or "tax_consent" in requested)
    if not parts and not with_tax_consent:
        messages.error(request, "請至少勾選一份要列印的文件。")
        return redirect(_order_detail_section_url(pk, "signed-documents"))
    pdf = build_selected_pdf(order, parts) if parts else None
    if with_tax_consent and order.tax_consent_is_electronic:
        # T-174：已電子簽署就印含簽名的檔案（帳號欄依簽署時留白），不另帶入帳戶。
        with order.tax_consent.open("rb") as handle:
            pdf = append_tax_consent(pdf, order, consent=handle.read())
    elif with_tax_consent:
        # 只有 POST 才帶入補助撥款帳戶並留查看紀錄；GET 只讀（T-114），帳號留白手寫。
        account = payout_account_text(order) if request.method == "POST" else ""
        pdf = append_tax_consent(pdf, order, account=account)
        if account:
            # 印出完整補助撥款帳戶，比照「查看完整帳號」留紀錄。
            OrderEvent.objects.create(
                order=order,
                event_type="payout_account_viewed",
                description="列印退稅同意書（含補助撥款帳戶）",
                actor_name=_editing_name(request.user),
            )
    response = FileResponse(BytesIO(pdf), content_type="application/pdf")
    response["Content-Disposition"] = (
        f'inline; filename="{order.number}-documents.pdf"; '
        f"filename*=UTF-8''{order.number}%E7%B0%BD%E7%BD%B2%E6%96%87%E4%BB%B6.pdf"
    )
    return _protect_private_response(response)


@login_required
@require_http_methods(["POST"])
def order_tax_consent_preview(request, pk):
    """訂單頁列印前預覽欣鈴退稅同意書（T-158）：使用者要預覽就能核對補助撥款帳戶，
    所以只接受 POST，帶入帳戶時記一筆 payout_account_viewed；畫面與列印的是同一份 PDF。"""
    from sales.services.form_print_preview import render_pages
    from sales.services.tax_consent_pdf import build_tax_consent_pdf, needs_tax_consent, payout_account_text
    order = get_object_or_404(SalesOrder.objects.select_related("vehicle_model"), pk=pk)
    if not needs_tax_consent(order):
        raise Http404
    account = payout_account_text(order)
    pages = render_pages(build_tax_consent_pdf(order, account=account))
    if account:
        OrderEvent.objects.create(
            order=order,
            event_type="payout_account_viewed",
            description="預覽退稅同意書（含補助撥款帳戶）",
            actor_name=_editing_name(request.user),
        )
    response = render(request, "sales/order_tax_consent_preview.html", {"order": order, "pages": pages, "account": account})
    response["Cache-Control"] = "private, no-store, max-age=0"
    return _protect_private_response(response)


def _signing_client_ip(request):
    # 僅供稽核參考；經反向代理時以代理轉送的來源為準。
    return (
        request.META.get("HTTP_CF_CONNECTING_IP")
        or request.META.get("HTTP_X_REAL_IP")
        or request.META.get("REMOTE_ADDR", "")
    )[:64]


def _signing_documents_context(order):
    documents = []
    for key in applicable_documents(order):
        meta = SIGNING_DOCUMENTS[key]
        state = document_state(order, key)
        pdf = build_document_pdf(order, key)
        documents.append({
            "key": key,
            "label": meta["label"],
            "state": state,
            "fingerprint": order.document_fingerprint(key),
            "checked": state == "missing",
            "previews": [
                "data:image/png;base64," + base64.b64encode(png).decode("ascii")
                for png in render_first_copy_previews(pdf, key)
            ],
        })
    if not any(item["checked"] for item in documents):
        for item in documents:
            item["checked"] = True
    return documents


@login_required
def order_sign(request, pk):
    order = get_object_or_404(
        SalesOrder.objects.select_related(
            "source", "vehicle_model", "color"
        ).prefetch_related("accessories", "other_fees"),
        pk=pk,
    )
    from sales.services.print_company import ensure_order_company, validate_header
    ensure_order_company(order)
    try:
        validate_header(order.print_company_snapshot)
    except ValidationError:
        from sales.print_company_views import print_company_missing
        return _protect_private_response(print_company_missing(request, order))
    errors = []
    signer_name = order.owner_name
    selected = None
    if request.method == "POST":
        signer_name = request.POST.get("signer_name", "").strip()[:160]
        selected = [key for key in applicable_documents(order) if key in request.POST.getlist("documents")]
        if not selected:
            errors.append("請至少勾選一份要簽署的文件。")
        if not signer_name:
            errors.append("請填寫簽署人姓名。")
        if request.POST.get("agree") != "1":
            errors.append("請先勾選同意以電子方式簽署。")
        changed = [
            SIGNING_DOCUMENTS[key]["label"] for key in selected
            if request.POST.get(f"fingerprint_{key}") != order.document_fingerprint(key)
        ]
        if changed:
            errors.append("、".join(changed) + " 內容剛被修改，請重新確認內容後再簽署。")
        signature_png = None
        if not errors:
            try:
                signature_png = decode_signature(request.POST.get("signature", ""))
            except ValidationError as exc:
                errors.extend(exc.messages)
        if not errors:
            user = request.user
            order, replaced = sign_documents(
                order,
                documents=selected,
                signature_png=signature_png,
                signer_name=signer_name,
                staff_name=(user.get_full_name() or user.get_username())[:60],
                actor=user.get_username(),
                client_ip=_signing_client_ip(request),
                user_agent=request.META.get("HTTP_USER_AGENT", ""),
            )
            for field, previous in replaced.items():
                _schedule_model_file_cleanup(SalesOrder, field, previous)
            return redirect("order_sign_done", pk=pk)
    documents = _signing_documents_context(order)
    if selected is not None:
        for item in documents:
            item["checked"] = item["key"] in selected
    response = render(
        request,
        "sales/order_sign.html",
        {"order": order, "documents": documents, "signer_name": signer_name, "errors": errors},
        status=400 if errors else 200,
    )
    return _protect_private_response(response)


@login_required
def order_sign_done(request, pk):
    order = get_object_or_404(SalesOrder, pk=pk)
    return render(request, "sales/order_sign_done.html", {
        "order": order,
        "contract_state": document_state(order, "contract"),
        "privacy_state": document_state(order, "privacy"),
        "tax_consent_state": document_state(order, "tax_consent") if order.needs_tax_consent else None,
    })


@login_required
def identity_documents_print(request, pk):
    order = get_object_or_404(SalesOrder, pk=pk)
    if request.method != "POST":
        return redirect(order_step_url(pk, "order"))
    purpose = request.POST.get("purpose", "")
    requested_sides = set(request.POST.getlist("sides"))
    side_fields = [
        field_name
        for field_name in ("id_front", "id_back")
        if field_name in requested_sides
    ]
    try:
        pdf = build_identity_document_pdf(
            order,
            purpose,
            side_fields,
            timezone.localdate(),
        )
    except (OSError, ValueError) as exc:
        messages.error(request, f"證件文件未產生：{exc}")
        return redirect(order_step_url(pk, "order"))

    purpose_label = IDENTITY_DOCUMENT_PURPOSES[purpose]
    side_labels = ["正面" if value == "id_front" else "反面" for value in side_fields]
    OrderEvent.objects.create(
        order=order,
        event_type="identity_document_printed",
        description=f"已產生證件浮水印文件：{purpose_label}（{'、'.join(side_labels)}）。",
        actor_name=_editing_name(request.user),
    )
    response = FileResponse(BytesIO(pdf), content_type="application/pdf")
    response["Content-Disposition"] = (
        f'inline; filename="{order.number}-identity.pdf"; '
        f"filename*=UTF-8''{order.number}%E8%AD%89%E4%BB%B6%E5%BD%B1%E6%9C%AC.pdf"
    )
    return _protect_private_response(response)


@login_required
@transaction.atomic
def contract_upload(request, pk):
    order = get_object_or_404(SalesOrder, pk=pk)
    signed_documents_url = _order_detail_section_url(pk, "signed-documents")
    if request.method != "POST":
        return redirect(signed_documents_url)
    previous_file = getattr(order.signed_contract, "name", "")
    form = SignedContractForm(request.POST, request.FILES, instance=order)
    form_is_valid = form.is_valid()
    if "signed_contract" not in request.FILES:
        form.add_error("signed_contract", "請先選擇要上傳的合約檔案。")
        form_is_valid = False
    if form_is_valid:
        order = form.save(commit=False)
        order.signed_contract_uploaded_at = timezone.now()
        record_paper_upload(order, "contract")
        order.save()
        _schedule_model_file_cleanup(
            SalesOrder,
            "signed_contract",
            previous_file,
        )
        OrderEvent.objects.create(
            order=order,
            event_type="contract_uploaded",
            description="已上傳訂購合約附件。",
            actor_name=request.user.get_username(),
        )
        return _document_upload_response(
            request,
            order_pk=pk,
            tab="documents",
            section="signed-documents",
            ok=True,
            message="訂購合約附件已上傳。",
        )
    return _document_upload_response(
        request,
        order_pk=pk,
        tab="documents",
        section="signed-documents",
        ok=False,
        message="合約上傳失敗："
        + (_form_error_text(form) or "請重新選擇檔案。"),
        status=400,
    )


@login_required
@transaction.atomic
def privacy_consent_upload(request, pk):
    order = get_object_or_404(SalesOrder, pk=pk)
    signed_documents_url = _order_detail_section_url(pk, "signed-documents")
    if request.method != "POST":
        return redirect(signed_documents_url)
    previous_file = getattr(order.privacy_consent, "name", "")
    form = PrivacyConsentForm(request.POST, request.FILES, instance=order)
    form_is_valid = form.is_valid()
    if "privacy_consent" not in request.FILES:
        form.add_error("privacy_consent", "請先選擇要上傳的同意書檔案。")
        form_is_valid = False
    if form_is_valid:
        order = form.save(commit=False)
        order.privacy_consent_uploaded_at = timezone.now()
        record_paper_upload(order, "privacy")
        order.save()
        _schedule_model_file_cleanup(
            SalesOrder,
            "privacy_consent",
            previous_file,
        )
        OrderEvent.objects.create(
            order=order,
            event_type="privacy_consent_uploaded",
            description="已上傳個資同意書附件。",
            actor_name=request.user.get_username(),
        )
        return _document_upload_response(
            request,
            order_pk=pk,
            tab="documents",
            section="signed-documents",
            ok=True,
            message="個資同意書附件已上傳。",
        )
    return _document_upload_response(
        request,
        order_pk=pk,
        tab="documents",
        section="signed-documents",
        ok=False,
        message="個資同意書上傳失敗："
        + (_form_error_text(form) or "請重新選擇檔案。"),
        status=400,
    )


@login_required
@transaction.atomic
def tax_consent_upload(request, pk):
    """欣鈴退稅同意書紙本上傳（T-174），比照個資同意書；只有 SUZUKI 油車＋汰舊的訂單可上傳。"""
    order = get_object_or_404(SalesOrder.objects.select_related("vehicle_model"), pk=pk)
    signed_documents_url = _order_detail_section_url(pk, "signed-documents")
    if request.method != "POST":
        return redirect(signed_documents_url)
    if not order.needs_tax_consent:
        raise Http404
    previous_file = getattr(order.tax_consent, "name", "")
    form = TaxConsentForm(request.POST, request.FILES, instance=order)
    form_is_valid = form.is_valid()
    if "tax_consent" not in request.FILES:
        form.add_error("tax_consent", "請先選擇要上傳的同意書檔案。")
        form_is_valid = False
    if form_is_valid:
        order = form.save(commit=False)
        order.tax_consent_uploaded_at = timezone.now()
        record_paper_upload(order, "tax_consent")
        order.save()
        _schedule_model_file_cleanup(SalesOrder, "tax_consent", previous_file)
        OrderEvent.objects.create(
            order=order,
            event_type="tax_consent_uploaded",
            description="已上傳欣鈴退稅同意書附件。",
            actor_name=request.user.get_username(),
        )
        return _document_upload_response(
            request, order_pk=pk, tab="documents", section="signed-documents",
            ok=True, message="退稅同意書附件已上傳。",
        )
    return _document_upload_response(
        request, order_pk=pk, tab="documents", section="signed-documents", ok=False,
        message="退稅同意書上傳失敗：" + (_form_error_text(form) or "請重新選擇檔案。"),
        status=400,
    )


@login_required
@transaction.atomic
def allocate_vehicle(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect("order_detail", pk=pk)
    form = AllocationForm(order, request.POST)
    if form.is_valid():
        skip_notes = "；".join(form.cleaned_data.get("skip_notes") or [])
        try:
            order.allocate(
                form.cleaned_data["vehicle"], actor_name=_editing_name(request.user),
                skip_reason=f"系統摘要：{skip_notes}" if skip_notes else "",
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            description = f"已配車：{order.allocated_vehicle}"
            if skip_notes:
                description += f"（{skip_notes}）"
            OrderEvent.objects.create(
                order=order,
                event_type="allocated",
                description=description,
                actor_name=request.user.get_username(),
            )
            messages.success(request, "配車完成，實體車輛已鎖定。")
    else:
        messages.error(request, "配車未完成：" + _form_error_text(form))
    return redirect("order_detail", pk=pk)


@login_required
@transaction.atomic
def reallocate_vehicle(request, pk):
    order = get_object_or_404(
        SalesOrder.objects.select_for_update(),
        pk=pk,
    )
    detail_url = order_step_url(pk, "allocation")
    if request.method != "POST":
        return redirect(detail_url)
    if order.has_registration_started:
        messages.error(
            request,
            "已有車牌號碼、領牌完成紀錄或領牌文件，為避免車輛與文件對錯，無法直接改配。",
        )
        return redirect(detail_url)

    form = ReallocationForm(order, request.POST)
    if not form.is_valid():
        messages.error(
            request,
            "改配未完成：" + " ".join(
                error
                for errors in form.errors.values()
                for error in errors
            ),
        )
        return redirect(detail_url)
    try:
        original, replacement = order.reallocate(
            form.cleaned_data["vehicle"],
            actor_name=_editing_name(request.user),
            reason=form.cleaned_data["reason"],
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(detail_url)

    note = form.cleaned_data["reason"]
    OrderChange.objects.create(
        order=order,
        reason=note_or_summary(note, f"改配車輛 {original} → {replacement}"),
        changes={
            "已配車輛": {
                "before": str(original),
                "after": str(replacement),
            }
        },
        actor_name=_editing_name(request.user),
    )
    OrderEvent.objects.create(
        order=order,
        event_type="reallocated",
        description=with_note(f"改配車輛：{original} → {replacement}", note and f"備註：{note}"),
        actor_name=_editing_name(request.user),
    )
    messages.success(request, f"改配完成，新配車輛為 {replacement}。")
    return redirect(detail_url)


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def unallocate_vehicle(request, pk):
    """取消配車（使用者 2026-11-06 T-122 方案 A）：按下前前端先確認。"""
    order = get_object_or_404(SalesOrder.objects.select_for_update(of=("self",)), pk=pk)
    detail_url = order_step_url(pk, "allocation")
    try:
        vehicle = order.unallocate(actor_name=_editing_name(request.user), reason=request.POST.get("reason", ""))
    except ValidationError as exc:
        messages.error(request, "取消配車未完成：" + " ".join(exc.messages))
        return redirect(detail_url)
    messages.success(request, f"已取消配車：{vehicle} 回到可銷售，訂單回到待配車。")
    return redirect(detail_url)


def _save_registration_form(request, form, invoice_form=None):
    """儲存已驗證的領牌資料並連動重算（T-147）；存檔不完成領牌，要按「確認完成」（T-172 A′）。
    同一格的發票號碼與發票日期（T-388）一起存，不參與重算。
    回傳 ([(訊息等級, 文字)], 本次是否完成領牌＝一律 False)。"""
    before_date, before_plate = form.previous_registration_date, form.previous_plate_number
    order = form.save()
    actor = _editing_name(request.user)
    result = apply_registration_edit(order, actor_name=actor, before_date=before_date, before_plate=before_plate)
    invoice_text = ""
    if invoice_form is not None:
        changed = save_registration_invoice(order, invoice_form, actor_name=actor)
        # 沒填過發票的單不在每筆處理紀錄後面多掛「發票 未填」；有值或這次有改才列。
        if changed or any(invoice_form.cleaned_data[name] for name in invoice_form.fields):
            invoice_text = "".join(
                f"／{invoice_form.fields[name].label} {invoice_form.cleaned_data[name] or '未填'}"
                for name in invoice_form.fields
            )
    OrderEvent.objects.create(
        order=order,
        event_type="registration_data_updated",
        description=f"已更新領牌資料：{'實際' if order.registration_completed_at else '預計'}領牌日 "
                    f"{order.registration_date or '未填'}／車牌 {order.final_plate_number or '未填'}{invoice_text}",
        actor_name=actor,
    )
    if result["notes"]:
        return result["notes"], result["completed"]
    cost_profile = OrderOperationsProfile.objects.filter(order=order).first()
    if cost_profile and cost_profile.vehicle_cost_rule_id and not cost_profile.vehicle_cost_manual:
        return [("success", f"領牌資料已保存，車輛結算成本 ${cost_profile.vehicle_cost:,.0f}。")], False
    if cost_profile and resolve_settlement_cost(order.vehicle_model_id, order.registration_date):
        return [("success", f"領牌資料已保存；車輛成本為人工輸入的 ${cost_profile.vehicle_cost:,.0f}，不依成本規則覆蓋。")], False
    if not order.registration_date:
        return [("success", "領牌資料已保存。")], False
    return [("warning", "領牌資料已保存，但目前找不到適用的車輛結算成本規則；請先至車型資料的成本規則補建，否則無法確認完成。")], False


@login_required
@transaction.atomic
def registration_save(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect("order_detail", pk=pk)
    workspace = order_workspace.is_workspace_save(request)
    # 領牌完成後仍可修改日期與車牌，任何訂單狀態都可以（使用者 2026-11-11 T-147）；第一次領牌才需要先配車。
    if not order.allocated_vehicle_id and not order.is_registration_complete:
        if workspace:
            return order_workspace.save_error("請先完成配車，再填寫領牌資料。", status=409)
        messages.error(request, "請先完成配車，再填寫領牌資料。")
        return redirect("order_detail", pk=pk)
    form = RegistrationStageForm(request.POST, instance=order)
    invoice_form = RegistrationInvoiceForm(
        request.POST, instance=OrderOperationsProfile.objects.filter(order=order).first()
    )
    if workspace:
        # 兩個表單都驗證，錯誤一起回傳（不短路），發票日期格式錯也標在欄位上。
        if not all([form.is_valid(), invoice_form.is_valid()]):
            return order_workspace.save_error("領牌資料未保存。", forms=(form, invoice_form))
        notes, completed = _save_registration_form(request, form, invoice_form)
        order.refresh_from_db()
        # 回傳完整同步資料：領牌日會帶入預估成本與傭金，收支區塊的版本號要跟著更新；
        # 確認區塊（含確認卡要列的值）一起換掉，按「確認完成」時列的就是剛存下的值（T-172 A′）。
        return order_workspace.saved(request, order, extra={
            "message": notes[0][1] if notes else "領牌資料已保存。",
            "reload": completed,
            "registration_html": render_to_string(
                "sales/_registration_completion.html",
                {"order": order, "registration_missing": order.missing_registration_requirements()}, request=request,
            ),
        })
    if all([form.is_valid(), invoice_form.is_valid()]):
        notes, _completed = _save_registration_form(request, form, invoice_form)
        for level, text in notes:
            getattr(messages, level)(request, text)
    else:
        messages.error(
            request,
            "領牌資料未保存：" + " ".join(
                error
                for errors in (*form.errors.values(), *invoice_form.errors.values())
                for error in errors
            ),
        )
    return redirect(order_step_url(pk, "registration"))


@login_required
@transaction.atomic
def registration_document_upload(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect("order_detail", pk=pk)
    if not order.allocated_vehicle_id:
        return _document_upload_response(
            request,
            order_pk=pk,
            tab="registration",
            ok=False,
            message="請先完成配車，再上傳領牌文件。",
            status=400,
        )
    if order.status == SalesOrder.Status.CANCELLED:
        return _document_upload_response(
            request,
            order_pk=pk,
            tab="registration",
            ok=False,
            message="此訂單已取消，無法修改文件。",
            status=409,
        )
    uploads = request.FILES.getlist("file")
    if len(uploads) > 1 and request.POST.get("document_type") in RegistrationDocument.multi_document_types():
        return _upload_multiple_registration_documents(request, order, uploads)
    response, document = _store_registration_document(request, order, request.FILES)
    if response is not None:
        return response
    # 領牌文件全部選填（2026-11-11 T-145）：上傳不會完成領牌，也不會跳出鎖定確認卡。
    return _document_upload_response(
        request,
        order_pk=pk,
        tab="registration",
        ok=True,
        message=f"{document.display_name}已上傳。",
    )


def _upload_multiple_registration_documents(request, order, uploads):
    """可多筆的領牌文件一次選多個檔案（使用者 2026-10-22 T-100 其他保險單）：每個檔案各存一筆、各自檢查，
    一個失敗不影響其他檔案。畫面上由 other-subsidy-upload.js 逐檔送出以顯示進度；這裡是一次送出多檔時的備援。"""
    label = RegistrationDocument.DocumentType(request.POST.get("document_type")).label
    saved, failures = 0, []
    for upload in uploads:
        with transaction.atomic():
            response, _document = _store_registration_document(request, order, MultiValueDict({"file": [upload]}))
        if response is None:
            saved += 1
        elif isinstance(response, JsonResponse):
            failures.append(f"{upload.name}：{json.loads(response.content)['message']}")
    message = (f"已上傳 {saved} 份{label}。" if saved else f"{label}都沒有上傳成功。") + (
        f"未上傳：{'；'.join(failures)}" if failures else "")
    return _document_upload_response(request, order_pk=order.pk, tab="registration", ok=bool(saved), message=message,
                                     status=200 if saved else 400)


def _store_registration_document(request, order, files):
    """回傳（錯誤回應, None）或（None, 已保存的文件）。"""
    pk = order.pk
    form = RegistrationDocumentUploadForm(request.POST, files)
    if not form.is_valid():
        return _document_upload_response(
            request,
            order_pk=pk,
            tab="registration",
            ok=False,
            message="文件上傳失敗：" + " ".join(
                error
                for errors in form.errors.values()
                for error in errors
            ),
            status=400,
        ), None
    # 傳錯的檔案隨時可替換（使用者 2026-11-06 T-121「每個上傳的位置都要能刪」，取代 2026-10-15 領牌後鎖定）：
    # 只有例外結案後鎖定（取消已在上方擋下）；領牌完成狀態與已鎖定的成本、獎勵不受影響。
    if order.status == SalesOrder.Status.EXCEPTION_CLOSED:
        return _document_upload_response(
            request,
            order_pk=pk,
            tab="registration",
            ok=False,
            message="此訂單已例外結案，無法修改文件。",
            status=409,
        ), None

    document = form.save(commit=False)
    document.order = order
    document.uploaded_by = _editing_name(request.user)
    if document.document_type not in RegistrationDocument.multi_document_types():
        existing = order.registration_documents.filter(
            document_type=document.document_type
        ).first()
        if existing:
            previous_file = getattr(existing.file, "name", "")
            existing.name = document.name
            existing.file = document.file
            existing.uploaded_by = document.uploaded_by
            existing.save(
                update_fields=["name", "file", "uploaded_by", "updated_at"]
            )
            _schedule_model_file_cleanup(
                RegistrationDocument,
                "file",
                previous_file,
            )
            document = existing
        else:
            document.save()
    else:
        document.save()
    OrderEvent.objects.create(
        order=order,
        event_type="registration_document_uploaded",
        description=f"已上傳領牌文件：{document.display_name}",
        actor_name=_editing_name(request.user),
    )
    return None, document


@login_required
@transaction.atomic
def registration_document_rename(request, pk, document_pk):
    """可多筆的領牌文件改名（使用者 2026-10-22 T-100 其他保險單）：上傳時自動帶檔名，之後在清單上直接改；留空就顯示類型名稱。"""
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect("order_detail", pk=pk)
    target = order_step_url(pk, "registration")
    if order.status == SalesOrder.Status.CANCELLED:
        messages.error(request, "此訂單已取消，無法修改文件。")
        return redirect(target)
    document = get_object_or_404(
        RegistrationDocument, pk=document_pk, order=order,
        document_type__in=RegistrationDocument.multi_document_types(),
    )
    name = (request.POST.get("name") or "").strip()[:RegistrationDocument._meta.get_field("name").max_length]
    if name != document.name:
        previous = document.display_name
        document.name = name
        document.save(update_fields=["name", "updated_at"])
        OrderEvent.objects.create(
            order=order,
            event_type="registration_document_renamed",
            description=f"{document.get_document_type_display()}改名：{previous} → {document.display_name}",
            actor_name=_editing_name(request.user),
        )
        messages.success(request, f"已改名為「{document.display_name}」。")
    return redirect(target)


@login_required
@transaction.atomic
def registration_document_delete(request, pk, document_pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect("order_detail", pk=pk)
    document = get_object_or_404(
        RegistrationDocument,
        pk=document_pk,
        order=order,
    )
    # 領牌文件都可刪除傳錯的檔案（使用者 2026-11-06 T-121）：只有取消或例外結案後鎖定；
    # 刪除不會讓領牌回到未完成，已鎖定的成本、獎勵與傭金也不變（上傳一律選填，不擋流程）。
    if order.status in {SalesOrder.Status.CANCELLED, SalesOrder.Status.EXCEPTION_CLOSED}:
        messages.error(request, "此訂單已取消或例外結案，無法刪除文件。")
        return redirect("order_detail", pk=pk)
    display_name = document.display_name
    previous_file = getattr(document.file, "name", "")
    document.delete()
    _schedule_model_file_cleanup(
        RegistrationDocument,
        "file",
        previous_file,
    )
    OrderEvent.objects.create(
        order=order,
        event_type="registration_document_deleted",
        description=f"已刪除領牌文件：{display_name}",
        actor_name=_editing_name(request.user),
    )
    messages.success(request, f"{display_name}已刪除。")
    return redirect("order_detail", pk=pk)


@login_required
@transaction.atomic
def registration_complete(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect("order_detail", pk=pk)
    # 「確認完成」（使用者 2026-11-14 T-172 A′）：按下才算實際領牌日，鎖定成本、獎勵與傭金。
    # 畫面先跳確認卡列出日期、車牌、規費明細與獎勵變化；原地送出後重新載入回到原位置；沒有 JavaScript 時也回到領牌步驟。
    step_url = order_step_url(pk, "registration")
    if order.is_registration_complete:
        messages.info(request, "此訂單已完成領牌。")
        return redirect(step_url)
    ok, message = finish_registration(order, _editing_name(request.user))
    (messages.success if ok else messages.error)(request, message)
    return redirect(step_url)


@login_required
@transaction.atomic
def delivery_complete(request, pk):
    # PostgreSQL 不允許 FOR UPDATE 套在 nullable OUTER JOIN；只鎖訂單本身，
    # 實體車輛會在 SalesOrder.complete_delivery() 內另行鎖定。
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    detail_url = order_step_url(pk, "delivery")
    if request.method != "POST":
        return redirect(detail_url)
    if order.is_delivered or DeliveryRecord.objects.filter(order=order).exists():
        messages.info(request, "此訂單已完成交付，不需要重複送出。")
        return redirect(detail_url)
    form = DeliveryCompletionForm(order, request.POST, request.FILES)
    if not form.is_valid():
        messages.error(
            request,
            "交付未完成：" + " ".join(
                error
                for errors in form.errors.values()
                for error in errors
            ),
        )
        return redirect(detail_url)
    balance_form = None
    due = payment_summary(order)["delivery_due"] if order.source_type != SalesOrder.SourceType.DEALER else Decimal("0")
    received_text = request.POST.get("balance-received_amount", "").strip()
    if due > 0 and not received_text:
        # 應收大於 0 時實收必填（使用者 2026-10-22 T-75）。
        messages.error(request, f"交付未完成：應收 {due:,.0f} 元，請填寫實收金額。")
        return redirect(detail_url)
    if due <= 0 and received_text.replace(",", "").strip("0.") == "":
        # 應收 0 時實收不必填，填 0 也當作沒填，不記一筆 0 元收款（使用者 2026-11-13 T-156）。
        received_text = ""
    if received_text:
        # 交車同時收尾款：尾款與交付在同一交易，任一失敗全部不寫入。
        # 交車收尾款看交車權限（UAT U-03，使用者 2026-11-06 選 A），與交車按鈕同一權限。
        balance = PaymentRecord.objects.select_for_update().filter(order=order, system_key="balance").first()
        if balance is None or balance.confirmed or not order_workspace.can_collect_balance(request):
            messages.error(request, "交付未完成：尾款已入帳或沒有收款權限，請重新整理後再試。")
            return redirect(detail_url)
        data = request.POST.copy()
        data["balance-confirmed"] = "on"
        balance_form = DeliveryPaymentForm(data, request.FILES, instance=balance, prefix="balance", due=due)
        if not balance_form.is_valid():
            messages.error(request, "交付未完成：" + _form_error_text(balance_form))
            return redirect(detail_url)
    try:
        with transaction.atomic():
            if balance_form is not None:
                payment = balance_form.save(_editing_name(request.user))
                _record_duplicate_acknowledgements(order, [balance_form], request.user)
                OrderEvent.objects.create(
                    order=order, event_type="delivery_payment_updated", actor_name=_editing_name(request.user),
                    description=f"交車時收尾款 ${payment.received_amount:,.0f}（{payment.payment_method}）",
                )
            order, record = form.save(_editing_name(request.user))
    except ValidationError as exc:
        messages.error(request, "交付未完成：" + " ".join(exc.messages))
        return redirect(detail_url)

    OrderEvent.objects.create(
        order=order,
        event_type="delivery_completed",
        description=(
            f"完成交付：{order.get_delivery_method_display()}／"
            f"{record.handover_location}／收車人 {record.recipient_name}"
            + (f"／車行未付 {record.on_account_amount:,.0f} 元" if record.on_account_amount else "")
        ),
        actor_name=_editing_name(request.user),
    )
    # 交車只進入「已交車／待結案」，結案要人員另按（T-397 A-01）；提示照實際狀態寫。
    if order.awaiting_close:
        messages.success(request, _message_with_link(
            "車輛交付完成，訂單進入「已交車／待結案」；補助與文件處理完，再到「結案」按「確認結案」。",
            order_step_url(order.pk, "closing"), "前往結案",
        ))
    else:
        messages.success(request, f"車輛交付完成，訂單目前為「{order.display_status}」。")
    return redirect(detail_url)


@login_required
@transaction.atomic
def deposit_payment_update(request, pk):
    """訂金步驟自動儲存（使用者 2026-10-20 T-29 方案 A）：訂金只有一個數字，「已收妥」開關＝確認入帳／取消已確認。"""
    from .services.deposit_step import deposit_state, save_deposit_step
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    detail_url = order_step_url(pk, "deposit")
    workspace = order_workspace.is_workspace_save(request)
    if request.method != "POST":
        return redirect(detail_url)

    def fail(message, form=None):
        if workspace:
            return order_workspace.save_error(message, forms=(form,) if form is not None else ())
        messages.error(request, message)
        return redirect(detail_url)

    if order.is_cancelled_sale:
        return fail("此訂單已進入取消或結案流程，不能修改訂金。")
    sync_order_operations(order.pk)
    # 沒有訂金的單沒有訂金列（T-125），填了訂金才由服務建立。
    payment = PaymentRecord.objects.select_for_update().filter(order=order, system_key="deposit").first()
    form = DepositStepForm(request.POST, prefix="deposit", order=order, payment=payment)
    if not form.is_valid():
        return fail("訂金未儲存：" + _form_error_text(form), form)
    actor = _editing_name(request.user)
    try:
        description = save_deposit_step(order, payment, form.cleaned_data, actor)
    except ValidationError as error:
        return fail(" ".join(error.messages))
    if description:
        OrderEvent.objects.create(order=order, event_type="deposit_payment_updated", actor_name=actor, description=description)
    order = SalesOrder.objects.prefetch_related("payment_records").get(pk=pk)
    if workspace:
        # 同頁即時更新：開關與欄位鎖定、步驟摘要與側欄狀態，不必重新載入。
        from .services.order_steps import build_order_steps
        step = build_order_steps(order, next_actions=build_order_next_actions(order))["steps"]["deposit"]
        state = {**deposit_state(order), "step_state": step["state"], "step_state_label": step["state_label"],
                 "step_marker_html": render_to_string("sales/_order_step_marker.html", {"step": step})}
        return order_workspace.saved(request, order, extra={"deposit": state})
    messages.success(request, description or "訂金沒有變更。")
    return redirect(detail_url)


@login_required
@transaction.atomic
def delivery_payment_update(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    detail_url = order_step_url(pk, "finance")
    if request.method != "POST":
        return redirect(detail_url)
    if order.is_cancelled_sale:
        messages.error(request, "此訂單已進入取消或結案流程，不能登記尾款。")
        return redirect(detail_url)
    if order.is_delivered and order.source_type != SalesOrder.SourceType.DEALER:
        messages.error(request, "一般訂單交付後，請至營運與對帳進行收款更正。")
        return redirect(detail_url)

    sync_order_operations(order.pk)
    payment = get_object_or_404(
        PaymentRecord.objects.select_for_update(),
        order=order,
        system_key="balance",
    )
    previous_proof = getattr(payment.proof, "name", "")
    before = {
        "received_amount": payment.received_amount,
        "received_on": payment.received_on,
        "payment_method": payment.payment_method,
        "receiving_account": payment.receiving_account,
        "confirmed": payment.confirmed,
        "note": payment.note,
        "proof": previous_proof,
    }
    form = DeliveryPaymentForm(request.POST, request.FILES, instance=payment)
    if not form.is_valid():
        messages.error(
            request,
            "尾款資料未保存："
            + " ".join(
                error for errors in form.errors.values() for error in errors
            ),
        )
        return redirect(detail_url)

    payment = form.save(_editing_name(request.user))
    _record_duplicate_acknowledgements(order, [form], request.user)
    current_proof = getattr(payment.proof, "name", "")
    if previous_proof and previous_proof != current_proof:
        _schedule_model_file_cleanup(PaymentRecord, "proof", previous_proof)
    after = {
        "received_amount": payment.received_amount,
        "received_on": payment.received_on,
        "payment_method": payment.payment_method,
        "receiving_account": payment.receiving_account,
        "confirmed": payment.confirmed,
        "note": payment.note,
        "proof": current_proof,
    }
    changed_labels = {
        "received_amount": "實收金額",
        "received_on": "收款日期",
        "payment_method": "收款方式",
        "receiving_account": "收款帳戶",
        "confirmed": "收款確認",
        "note": "收款備註",
        "proof": "收款證明",
    }
    changes = {
        changed_labels[key]: {
            "before": str(before[key] or ""),
            "after": str(value or ""),
        }
        for key, value in after.items()
        if before[key] != value
    }
    if changes:
        OrderChange.objects.create(
            order=order,
            reason="更新交付尾款",
            changes=changes,
            actor_name=_editing_name(request.user),
        )
    OrderEvent.objects.create(
        order=order,
        event_type="delivery_payment_updated",
        description=(
            f"更新{payment.item_name}：實收 ${payment.received_amount:,.0f}／"
            f"{'已確認收清' if payment.is_settled else '尚未收清'}"
        ),
        actor_name=_editing_name(request.user),
    )
    if payment.is_settled:
        messages.success(request, f"{payment.item_name}已確認收清，可以繼續交付。")
    elif payment.received_amount:
        messages.warning(
            request,
            f"已保存部分收款，尚差 {payment.outstanding_amount:,.0f} 元。",
        )
    else:
        messages.success(request, "尾款資料已保存。")
    return redirect(detail_url)


@login_required
@transaction.atomic
def cancellation_request(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    detail_url = order_step_url(pk, "closing")
    if request.method != "POST":
        return redirect(detail_url)
    form = CancellationRequestForm(request.POST)
    if not form.is_valid():
        messages.error(
            request,
            "取消未登記：" + " ".join(
                error for errors in form.errors.values() for error in errors
            ),
        )
        return redirect(detail_url)
    released_identifier = (
        order.allocated_vehicle.identifier if order.allocated_vehicle_id else ""
    )
    try:
        order.request_cancellation(_editing_name(request.user), form.cleaned_data["reason"])
    except ValidationError as exc:
        messages.error(request, "取消未登記：" + " ".join(exc.messages))
        return redirect(detail_url)
    description = with_note("登記取消", form.cleaned_data["reason"], "：")
    if released_identifier:
        description += f"；已解除配車 {released_identifier}"
    if order.status == SalesOrder.Status.CANCELLED:
        description += "；本單沒有已確認實收，已完成取消"
    OrderEvent.objects.create(
        order=order,
        event_type="cancellation_requested",
        description=description,
        actor_name=_editing_name(request.user),
    )
    if order.status == SalesOrder.Status.CANCEL_REFUND_PENDING:
        from .services.payment_ledger import ledger_totals
        received = ledger_totals(order)["customer"]["net"]
        messages.warning(
            request,
            f"已登記取消；已收 ${received:,.0f}，請填寫沒收金額並完成退款結算後才會完成取消。",
        )
    else:
        messages.success(request, "訂單已取消。")
    return redirect(detail_url)


@login_required
@transaction.atomic
def refund_complete(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    detail_url = order_step_url(pk, "closing")
    if request.method != "POST":
        return redirect(detail_url)
    form = RefundCompletionForm(order, request.POST, request.FILES)
    if not form.is_valid():
        messages.error(
            request,
            "退款未完成：" + " ".join(
                error for errors in form.errors.values() for error in errors
            ),
        )
        return redirect(detail_url)
    try:
        order.complete_refund(
            _editing_name(request.user),
            form.cleaned_data["forfeited_amount"],
            form.cleaned_data["completed_on"],
            form.cleaned_data["method"],
            form.cleaned_data["reference"],
            form.cleaned_data.get("proof"),
            forfeit_reason=form.cleaned_data["forfeit_reason"],
        )
    except ValidationError as exc:
        messages.error(request, "退款未完成：" + " ".join(exc.messages))
        return redirect(detail_url)
    messages.success(
        request,
        f"取消結算完成：退款 ${order.refund_amount:,.0f}、沒收 ${order.forfeited_amount:,.0f}，訂單已取消。",
    )
    return redirect(detail_url)


@login_required
@transaction.atomic
def cancellation_withdraw(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    detail_url = order_step_url(pk, "closing")
    if request.method != "POST":
        return redirect(detail_url)
    try:
        order.withdraw_cancellation(_editing_name(request.user), request.POST.get("reason", ""))
    except ValidationError as exc:
        messages.error(request, "撤銷取消未完成：" + " ".join(exc.messages))
        return redirect(detail_url)
    messages.success(request, "已撤銷取消，訂單回到待處理；原配車已釋回，請重新配車。")
    return redirect(detail_url)


def _finance_redirect(request, order):
    if request.POST.get("return_to") == "operations":
        return redirect("order_operations", pk=order.pk)
    return redirect(order_step_url(order.pk, "finance"))


@login_required
@transaction.atomic
def payment_reverse(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return _finance_redirect(request, order)
    form = PaymentReversalForm(order, request.POST)
    if not form.is_valid():
        messages.error(request, "沖銷未完成：" + _form_error_text(form))
        return _finance_redirect(request, order)
    try:
        reverse_payment(
            order_id=order.pk, payment_id=form.cleaned_data["payment"].pk,
            actor_name=_editing_name(request.user), reason=form.cleaned_data["reason"],
        )
    except ValidationError as exc:
        messages.error(request, "沖銷未完成：" + " ".join(exc.messages))
        return _finance_redirect(request, order)
    messages.success(request, "已沖銷該筆收款；如需更正，請重新登記正確的收款。")
    return _finance_redirect(request, order)


@login_required
@transaction.atomic
def payment_overpayment_refund(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return _finance_redirect(request, order)
    form = OverpaymentRefundForm(order, payment_summary(order), request.POST)
    if not form.is_valid():
        messages.error(request, "退款未完成：" + _form_error_text(form))
        return _finance_redirect(request, order)
    data = form.cleaned_data
    try:
        refund_overpayment(
            order_id=order.pk, kind=data["kind"], amount=data["amount"],
            actor_name=_editing_name(request.user), reason=data["reason"],
            method_label=dict(SalesOrder.PaymentMethod.choices)[data["method"]],
            refunded_on=data["refunded_on"], reference=data["reference"],
        )
    except ValidationError as exc:
        messages.error(request, "退款未完成：" + " ".join(exc.messages))
        return _finance_redirect(request, order)
    messages.success(request, f"已登記退還溢收 ${data['amount']:,.0f}。")
    return _finance_redirect(request, order)


@login_required
def notification_list(request):
    from .models import Notification

    inbox = Notification.objects.filter(recipient=request.user, channel=Notification.Channel.IN_APP).select_related("order")
    if request.method == "POST":
        if request.POST.get("action") == "resend" and request.user.is_superuser:
            from .services.notifications import resend_pending
            count = resend_pending()
            messages.success(request, f"已重新處理 {count} 筆 Email 通知。")
        else:
            inbox.filter(read_at__isnull=True).update(read_at=timezone.now())
            messages.success(request, "已全部標示為已讀。")
        return redirect("notification_list")
    email_issues = (
        Notification.objects.filter(channel=Notification.Channel.EMAIL, status__in=[
            Notification.Status.FAILED, Notification.Status.PENDING,
        ]).select_related("recipient")[:50]
        if request.user.is_superuser else []
    )
    return render(request, "sales/notification_list.html", {
        "notifications": inbox[:100],
        "unread_count": inbox.filter(read_at__isnull=True).count(),
        "email_issues": email_issues,
    })


@login_required
@transaction.atomic
def installment_decision_update(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    detail_url = order_step_url(pk, "delivery")
    if request.method != "POST":
        return redirect(detail_url)
    if order.payment_type != SalesOrder.PaymentType.INSTALLMENT:
        messages.error(request, "此訂單不是分期付款。")
        return redirect(detail_url)
    if not order.is_editable:
        messages.error(request, "已交付、完成或進入取消流程的訂單不能再變更分期核貸結果。")
        return redirect(detail_url)
    before = {
        "分期狀態": order.get_installment_status_display(),
        "分期申請日期": str(order.installment_applied_on or ""),
        "核准／拒絕日期": str(order.installment_decided_on or ""),
    }
    form = InstallmentDecisionForm(request.POST, instance=order)
    if not form.is_valid():
        messages.error(request, "分期核貸未更新：" + _form_error_text(form))
        return redirect(detail_url)
    order = form.save(commit=False)
    order.save(update_fields=["installment_status", "installment_applied_on", "installment_decided_on", "updated_at"])
    after = {
        "分期狀態": order.get_installment_status_display(),
        "分期申請日期": str(order.installment_applied_on or ""),
        "核准／拒絕日期": str(order.installment_decided_on or ""),
    }
    changes = {key: {"before": before[key], "after": value} for key, value in after.items() if before[key] != value}
    note = form.cleaned_data["note"].strip()
    if changes:
        OrderChange.objects.create(order=order, reason=note or "更新分期核貸結果", changes=changes,
                                   actor_name=_editing_name(request.user))
    OrderEvent.objects.create(
        order=order, event_type="installment_decision",
        description=f"分期核貸：{order.get_installment_status_display()}" + (f"；{note}" if note else ""),
        actor_name=_editing_name(request.user),
    )
    from .services.notifications import notify
    notify("installment_decision", order, f"訂單 {order.number} 分期狀態：{order.get_installment_status_display()}",
           note or "", dedupe_suffix=f"{order.installment_status}:{order.installment_decided_on}")
    messages.success(request, f"分期狀態已更新為「{order.get_installment_status_display()}」。")
    return redirect(detail_url)


@login_required
def order_close(request, pk):
    """已交車→已結案由人員確認；不檢查文件或補助（使用者 2026-10-15）。"""
    order = get_object_or_404(SalesOrder, pk=pk)
    detail_url = order_step_url(pk, "closing")
    if request.method != "POST":
        return redirect(detail_url)
    try:
        if request.POST.get("action") == "reopen":
            order.reopen_closed(_editing_name(request.user))
            messages.success(request, "已撤回結案，訂單回到「已交車」。")
        else:
            order.mark_closed(_editing_name(request.user))
            messages.success(request, "已確認結案，訂單移到「已結案」。")
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect(detail_url)


@login_required
@transaction.atomic
def order_exception_close(request, pk):
    from .services.order_exception import close_after_registration

    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    detail_url = order_step_url(pk, "closing")
    if request.method != "POST":
        return redirect(detail_url)
    form = ExceptionCloseForm(order, request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "例外結案未完成：" + _form_error_text(form))
        return redirect(detail_url)
    data = form.cleaned_data
    try:
        order = close_after_registration(
            order.pk, actor_name=_editing_name(request.user), reason=data["reason"],
            forfeited_amount=data["forfeited_amount"], forfeit_reason=data["forfeit_reason"],
            resale_price=data["resale_price"], completed_on=data["completed_on"], method=data["method"],
            reference=data["reference"], proof=data.get("proof"),
        )
    except ValidationError as exc:
        messages.error(request, "例外結案未完成：" + " ".join(exc.messages))
        return redirect(detail_url)
    messages.success(
        request,
        f"已例外結案：退款 ${order.refund_amount:,.0f}、沒收 ${order.forfeited_amount:,.0f}；車輛已以已領牌車釋回庫存。",
    )
    return redirect(detail_url)


def _attachment_original_name(upload):
    name = Path(upload.name or "").name.strip() or "附件"
    if len(name) > 200:
        suffix = Path(name).suffix[:20]
        name = Path(name).stem[: 200 - len(suffix)] + suffix
    return name


def _attachment_storage_name(original):
    # 儲存檔名用亂數，避免特殊字元與過長檔名；原始檔名另存於 name 供下載使用。
    suffix = Path(original).suffix.lower()
    safe = 2 <= len(suffix) <= 11 and suffix[1:].isascii() and suffix[1:].isalnum()
    return uuid.uuid4().hex + (suffix if safe else "")


@login_required
@transaction.atomic
def order_attachment_upload(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect(order_step_url(pk, "attachments"))
    uploads = request.FILES.getlist("files")

    def fail(message, status=400):
        return _document_upload_response(
            request, order_pk=pk, tab="attachments", ok=False, message=message, status=status,
        )

    if not uploads:
        return fail("請選擇要上傳的檔案。")
    existing = order.other_attachments.count()
    if existing + len(uploads) > OrderAttachment.MAX_PER_ORDER:
        remaining = max(OrderAttachment.MAX_PER_ORDER - existing, 0)
        return fail(
            f"每張訂單最多 {OrderAttachment.MAX_PER_ORDER} 個其他附件，目前已有 {existing} 個，"
            f"這次最多還能上傳 {remaining} 個。",
        )
    note = (request.POST.get("note") or "").strip()[:250]
    for upload in uploads:
        try:
            validate_order_attachment(upload)
        except ValidationError as exc:
            return fail(f"「{_attachment_original_name(upload)}」上傳失敗：" + " ".join(exc.messages))
    actor = _editing_name(request.user)
    names = []
    for upload in uploads:
        original = _attachment_original_name(upload)
        upload.name = _attachment_storage_name(original)
        OrderAttachment.objects.create(
            order=order, name=original, note=note, file=upload, uploaded_by=actor,
        )
        names.append(original)
    OrderEvent.objects.create(
        order=order,
        event_type="order_attachment_uploaded",
        description="已上傳其他附件：" + "、".join(names),
        actor_name=actor,
    )
    return _document_upload_response(
        request, order_pk=pk, tab="attachments", ok=True,
        message=f"已上傳 {len(names)} 個附件。",
    )


# 訂單上的簽署檔欄位：刪除時一併清掉簽署方式、指紋與上傳時間。
SIGNED_FILE_LABELS = {
    "signed_contract": "訂購合約簽署檔",
    "privacy_consent": "個資同意書簽署檔",
    "tax_consent": "退稅同意書簽署檔",
}

@login_required
@transaction.atomic
def order_file_delete(request, pk, kind, item_pk=None):
    """刪除訂單上的單一檔案欄位（退款證明、舊交車照片；T-126 起含車主證件照片與收款證明）：
    比照其他上傳，先確認、留處理紀錄、清掉實體檔；不以訂單狀態鎖定，只看權限。"""
    from sales.models import DeliveryRecord

    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect(order_step_url(pk, "attachments"))
    if kind == "refund_proof":
        owner, model, label = order, SalesOrder, "退款證明"
    elif kind == "handover_photo":
        owner = get_object_or_404(DeliveryRecord, order=order)
        model, label = DeliveryRecord, "交車照片"
    elif kind in {"id_front", "id_back"}:
        owner, model, label = order, SalesOrder, "車主證件正面" if kind == "id_front" else "車主證件反面"
    elif kind in SIGNED_FILE_LABELS:
        # 簽署檔也可刪（使用者 2026-11-06「全部都改成可以刪除修改」）：簽署方式、指紋、上傳時間一起清掉，訂單回到未簽署。
        owner, model, label = order, SalesOrder, SIGNED_FILE_LABELS[kind]
    elif kind == "payment_proof" and item_pk:
        owner = get_object_or_404(PaymentRecord, pk=item_pk, order=order)
        model, label = PaymentRecord, f"收款證明（{owner.item_name or '收款'}）"
    else:
        raise Http404
    field_name = "proof" if kind == "payment_proof" else kind
    previous_file = getattr(getattr(owner, field_name), "name", "")
    if not previous_file:
        messages.info(request, f"{label}已經刪除。")
        return redirect(order_step_url(pk, "attachments"))
    setattr(owner, field_name, "")
    cleared = [field_name, "updated_at"]
    if kind in id_card_crop.CROP_FIELDS:
        setattr(owner, id_card_crop.CROP_FIELDS[kind], None)
        cleared.append(id_card_crop.CROP_FIELDS[kind])
    if kind in SIGNED_FILE_LABELS:
        for suffix, empty in (("_uploaded_at", None), ("_method", ""), ("_fingerprint", "")):
            setattr(owner, f"{kind}{suffix}", empty)
            cleared.append(f"{kind}{suffix}")
    owner.save(update_fields=cleared)
    _schedule_model_file_cleanup(model, field_name, previous_file)
    OrderEvent.objects.create(
        order=order,
        event_type=f"{kind}_deleted",
        description=f"已刪除{label}：{Path(previous_file).name}",
        actor_name=_editing_name(request.user),
    )
    messages.success(request, f"{label}已刪除。")
    return redirect(order_step_url(pk, "attachments"))


@login_required
@transaction.atomic
def order_intake_attachment_delete(request, pk, attachment_pk):
    """刪除下訂時上傳的附件（使用者 2026-11-06 T-121）：傳錯檔可刪；留處理紀錄並清掉實體檔，取消的訂單鎖定。"""
    from sales.models import OrderIntakeAttachment

    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect(order_step_url(pk, "attachments"))
    if order.status == SalesOrder.Status.CANCELLED:
        messages.error(request, "已取消訂單無法刪除附件。")
        return redirect(order_step_url(pk, "attachments"))
    attachment = get_object_or_404(OrderIntakeAttachment, pk=attachment_pk, order=order)
    label = f"{attachment.get_kind_display()}「{attachment.name}」"
    previous_file = getattr(attachment.file, "name", "")
    attachment.delete()
    _schedule_model_file_cleanup(OrderIntakeAttachment, "file", previous_file)
    OrderEvent.objects.create(
        order=order,
        event_type="order_intake_attachment_deleted",
        description=f"已刪除下訂附件：{label}",
        actor_name=_editing_name(request.user),
    )
    messages.success(request, f"{label}已刪除。")
    return redirect(order_step_url(pk, "attachments"))


@login_required
@transaction.atomic
def order_attachment_delete(request, pk, attachment_pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect(order_step_url(pk, "attachments"))
    attachment = get_object_or_404(OrderAttachment, pk=attachment_pk, order=order)
    name = attachment.name
    previous_file = getattr(attachment.file, "name", "")
    attachment.delete()
    # 刪除時一併清掉實體檔（使用者 2026-11-06 T-121）；交易完成後才刪，沒有其他列引用時才清。
    _schedule_model_file_cleanup(OrderAttachment, "file", previous_file)
    OrderEvent.objects.create(
        order=order,
        event_type="order_attachment_deleted",
        description=f"已刪除其他附件：{name}",
        actor_name=_editing_name(request.user),
    )
    messages.success(request, f"{name}已刪除。")
    return redirect(order_step_url(pk, "attachments"))


@login_required
def order_attachment_file(request, attachment_pk):
    from sales.services.order_intake import scoped_orders
    attachment = get_object_or_404(OrderAttachment, pk=attachment_pk)
    get_object_or_404(scoped_orders(request.user), pk=attachment.order_id)
    if not attachment.file:
        raise Http404
    # 只有圖片與 PDF 可在網頁內開啟；其他任何檔案一律下載，避免瀏覽器直接執行。
    if Path(attachment.name).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".pdf"}:
        try:
            stream = attachment.file.open("rb")
        except FileNotFoundError:
            raise Http404 from None
        return _protect_private_response(
            FileResponse(stream, as_attachment=True, filename=attachment.name)
        )
    return _private_file_response(request, attachment.file, attachment.name)


@login_required
@require_http_methods(["GET"])
def order_attachments_zip(request, pk):
    """附件分頁的「全部下載」：把這張訂單所有可開啟的檔案打包成一個 ZIP。"""
    from sales.services.order_intake import scoped_orders
    order = get_object_or_404(scoped_orders(request.user), pk=pk)
    # 先寫到磁碟暫存檔再傳送，避免大量附件占用記憶體；關閉回應時自動刪除。
    stream = tempfile.TemporaryFile()
    if not write_order_files_zip(order, request, stream):
        stream.close()
        messages.info(request, "這張訂單目前沒有可下載的檔案。")
        return redirect(order_step_url(pk, "attachments"))
    stream.seek(0)
    return _protect_private_response(
        FileResponse(stream, as_attachment=True, filename=f"{order.number}_附件.zip", content_type="application/zip")
    )


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def order_attachment_classify(request, pk, attachment_pk):
    """把其他附件歸類到某一步驟的文件格：交給該步驟原本的上傳處理，成功後才移除這筆其他附件。"""
    import copy

    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.http import QueryDict
    from django.utils.datastructures import MultiValueDict

    from .access.services import policy_for

    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    attachment = get_object_or_404(OrderAttachment, pk=attachment_pk, order=order)
    back = order_step_url(pk, "attachments", "other-attachments")
    target = (request.POST.get("target") or "").strip()
    resolved = classify_route(target)
    if not resolved:
        messages.error(request, "請選擇要歸類到哪一項文件。")
        return redirect(back)
    route, field_name, document_type, slot_label = resolved
    if not policy_for(request).route(route, kwargs={"pk": pk}):
        raise PermissionDenied
    try:
        with attachment.file.storage.open(attachment.file.name, "rb") as source:
            content = source.read()
    except (FileNotFoundError, OSError):
        messages.error(request, f"找不到「{attachment.name}」的檔案，無法歸類。")
        return redirect(back)
    # 宣告類型交給內容檢查判斷：作業系統對副檔名的對應不一（例如 Windows 把 .csv 當 Excel）。
    content_type = "application/octet-stream"

    # 以同一位使用者重送到原步驟的上傳處理，取得 JSON 結果；不另寫一套驗證。
    inner = copy.copy(request)
    inner.__dict__.pop("headers", None)
    inner.META = {
        **request.META,
        "HTTP_ACCEPT": "application/json",
        "HTTP_X_REQUESTED_WITH": "XMLHttpRequest",
    }
    inner.method = "POST"
    post = QueryDict(mutable=True)
    if document_type:
        post["document_type"] = document_type
    post["name"] = ""
    inner._post = post
    inner._files = MultiValueDict(
        {field_name: [SimpleUploadedFile(attachment.name, content, content_type=content_type)]}
    )
    handler = {
        "contract_upload": contract_upload,
        "privacy_consent_upload": privacy_consent_upload,
        "tax_consent_upload": tax_consent_upload,
        "registration_document_upload": registration_document_upload,
        "subsidy_document_upload": subsidy_document_upload,
    }[route]
    response = handler(inner, pk)
    try:
        payload = json.loads(response.content)
    except (AttributeError, ValueError):
        payload = {}
    if not payload.get("ok"):
        messages.error(request, f"「{attachment.name}」無法歸類：" + (payload.get("message") or "請到原步驟確認後再試。"))
        return redirect(back)
    name = attachment.name
    attachment.delete()
    OrderEvent.objects.create(
        order=order,
        event_type="order_attachment_classified",
        description=f"已將其他附件「{name}」歸類為 {slot_label}",
        actor_name=_editing_name(request.user),
    )
    messages.success(request, f"「{name}」已歸類為 {slot_label}。")
    return redirect(order_step_url(pk, "attachments", "required-documents"))


@login_required
def registration_document_file(request, document_pk):
    from sales.services.order_intake import scoped_orders
    document = get_object_or_404(RegistrationDocument, pk=document_pk)
    get_object_or_404(scoped_orders(request.user), pk=document.order_id)
    if not document.file:
        raise Http404
    return _private_file_response(request, document.file)


def _recognize_old_owner_documents(order_pk, actor_name):
    """舊車主證件 OCR：辨識時不持有訂單鎖（外部服務可能要數十秒），辨識完才短暫鎖住訂單寫回結果。"""
    documents = {
        document.document_type: document
        for document in SubsidyDocument.objects.filter(
            order_id=order_pk,
            document_type__in={
                SubsidyDocument.DocumentType.OLD_OWNER_ID_FRONT,
                SubsidyDocument.DocumentType.OLD_OWNER_ID_BACK,
            }
        )
    }
    front = documents.get(SubsidyDocument.DocumentType.OLD_OWNER_ID_FRONT)
    back = documents.get(SubsidyDocument.DocumentType.OLD_OWNER_ID_BACK)
    if not front or not back:
        return None
    image_extensions = {".jpg", ".jpeg", ".png", ".webp"}
    if (
        Path(front.file.name).suffix.lower() not in image_extensions
        or Path(back.file.name).suffix.lower() not in image_extensions
    ):
        return "證件已保存；OCR 僅支援 JPG、PNG 或 WebP，請人工填寫舊車主資料。"

    try:
        with front.file.open("rb") as front_file, back.file.open("rb") as back_file:
            result = recognize_id_card(front_file.read(), back_file.read())
    except IdOcrError as exc:
        return f"證件已保存；OCR 未完成：{exc}"
    except Exception:
        logger.exception("舊車主身分證 OCR 發生未預期錯誤")
        return "證件已保存；辨識服務暫時無法使用，請稍後重傳或人工填寫。"
    with transaction.atomic():
        order = SalesOrder.objects.select_for_update().get(pk=order_pk)
        return _apply_old_owner_ocr(order, result, actor_name)


def _apply_old_owner_ocr(order, result, actor_name):
    fields = result.get("fields", {})
    recognized_name = (fields.get("name") or "").strip()
    recognized_id = (fields.get("id_number") or "").strip().upper()
    before = _order_snapshot(order)
    conflicts = []
    changed_fields = []
    for field_name, candidate_field, recognized_value in (
        ("old_owner_name", "old_owner_ocr_name", recognized_name),
        ("old_owner_id_number", "old_owner_ocr_id_number", recognized_id),
    ):
        current_value = getattr(order, field_name)
        if not recognized_value:
            continue
        if not current_value:
            setattr(order, field_name, recognized_value)
            setattr(order, candidate_field, "")
            changed_fields.extend([field_name, candidate_field])
        elif current_value != recognized_value:
            setattr(order, candidate_field, recognized_value)
            changed_fields.append(candidate_field)
            conflicts.append(field_name)
        elif getattr(order, candidate_field):
            setattr(order, candidate_field, "")
            changed_fields.append(candidate_field)

    if changed_fields:
        order.revision += 1
        order.save(
            update_fields=[*set(changed_fields), "revision", "updated_at"]
        )
        changes = _snapshot_changes(before, _order_snapshot(order))
        if changes:
            OrderChange.objects.create(
                order=order,
                reason="舊車主證件 OCR 自動辨識",
                changes=changes,
                actor_name=actor_name,
            )
    warning_text = " ".join(result.get("warnings", []))
    if conflicts:
        return "辨識完成，但結果與目前資料不同，請選擇要採用的內容。"
    if recognized_name or recognized_id:
        return f"已自動帶入舊車主姓名與身分證字號。{warning_text}".strip()
    return f"未辨識到舊車主姓名或身分證字號，請人工填寫。{warning_text}".strip()


@login_required
@transaction.atomic
def subsidy_toggle(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "僅接受 POST。"}, status=405)
    if not order.can_manage_subsidy:
        return JsonResponse(
            {"ok": False, "error": "已取消訂單無法修改補助資料。"},
            status=409,
        )
    enabled_value = request.POST.get("enabled")
    if enabled_value not in {"0", "1"}:
        return JsonResponse(
            {"ok": False, "error": "補助狀態格式不正確。"}, status=400
        )
    try:
        submitted_revision = int(request.POST.get("_order_revision", 0))
    except (TypeError, ValueError):
        submitted_revision = 0
    if submitted_revision != order.revision:
        return JsonResponse(
            {
                "ok": False,
                "conflict": True,
                "revision": order.revision,
                "error": "此訂單已被其他人更新，請重新載入後再操作補助。",
            },
            status=409,
        )

    enabled = enabled_value == "1"
    message = (
        "補助申請已啟用，可以直接上傳文件。"
        if enabled
        else "補助申請已關閉，既有文件仍會保留。"
    )
    if order.is_trade_in_subsidy == enabled:
        return JsonResponse(
            {
                "ok": True,
                "enabled": enabled,
                "revision": order.revision,
                "message": message,
            }
        )

    before = _order_snapshot(order)
    order.is_trade_in_subsidy = enabled
    order.revision += 1
    order.save(update_fields=["is_trade_in_subsidy", "revision", "updated_at"])
    reason = "啟用補助申請" if enabled else "關閉補助申請"
    changes = _snapshot_changes(before, _order_snapshot(order))
    OrderChange.objects.create(
        order=order,
        reason=reason,
        changes=changes,
        actor_name=_editing_name(request.user),
    )
    OrderEvent.objects.create(
        order=order,
        event_type="subsidy_enabled" if enabled else "subsidy_disabled",
        description=reason,
        actor_name=_editing_name(request.user),
    )
    return JsonResponse(
        {
            "ok": True,
            "enabled": enabled,
            "revision": order.revision,
            "message": message,
        }
    )


@login_required
def subsidy_document_upload(request, pk):
    uploads = request.FILES.getlist("file")
    if (request.method == "POST" and len(uploads) > 1
            and request.POST.get("document_type") == SubsidyDocument.DocumentType.OTHER):
        return _upload_other_subsidy_documents(request, pk, uploads)
    # 先在交易內保存文件並放開訂單鎖，再做舊車主證件 OCR；辨識期間同一張訂單的自動儲存不必排隊等。
    with transaction.atomic():
        response, document = _store_subsidy_document(request, pk)
    if response is not None:
        return response
    ocr_message = None
    if document.document_type in {
        SubsidyDocument.DocumentType.OLD_OWNER_ID_FRONT,
        SubsidyDocument.DocumentType.OLD_OWNER_ID_BACK,
    }:
        ocr_message = _recognize_old_owner_documents(
            pk, _editing_name(request.user)
        )
    return _document_upload_response(
        request,
        order_pk=pk,
        tab="subsidy",
        ok=True,
        message=(
            ocr_message
            or f"{document.name or document.get_document_type_display()}已上傳。"
        ),
    )


def _upload_other_subsidy_documents(request, pk, uploads):
    """其他補助文件一次選多個檔案（使用者 2026-10-22 T-94）：每個檔案各存一筆、各自檢查，
    一個檔案失敗不影響其他檔案。畫面上由 other-subsidy-upload.js 逐檔送出以顯示進度；這裡是一次送出多檔時的備援。"""
    saved, failures = 0, []
    for upload in uploads:
        with transaction.atomic():
            response, _document = _store_subsidy_document(request, pk, files=MultiValueDict({"file": [upload]}))
        if response is None:
            saved += 1
        elif isinstance(response, JsonResponse):
            failures.append(f"{upload.name}：{json.loads(response.content)['message']}")
    message = (f"已上傳 {saved} 份其他補助文件。" if saved else "其他補助文件都沒有上傳成功。") + (
        f"未上傳：{'；'.join(failures)}" if failures else "")
    return _document_upload_response(request, order_pk=pk, tab="subsidy", ok=bool(saved), message=message,
                                     status=200 if saved else 400)


def _store_subsidy_document(request, pk, files=None):
    """回傳（錯誤回應, None）或（None, 已保存的文件）。"""
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect("order_detail", pk=pk), None
    if not order.can_manage_subsidy:
        return _document_upload_response(
            request,
            order_pk=pk,
            tab="subsidy",
            ok=False,
            message="已取消訂單無法修改補助文件。",
            status=409,
        ), None
    # 補助文件一律可上傳（使用者 2026-11-07 T-128）：沒有汰舊時也能傳選填或「目前不需要」的文件，例如新車主存摺封面；
    # 上傳不改變汰舊流程與完成條件。
    form = SubsidyDocumentUploadForm(request.POST, request.FILES if files is None else files)
    if not form.is_valid():
        return _document_upload_response(
            request,
            order_pk=pk,
            tab="subsidy",
            ok=False,
            message="補助文件上傳失敗：" + " ".join(
                error
                for errors in form.errors.values()
                for error in errors
            ),
            status=400,
        ), None

    document = form.save(commit=False)
    document.order = order
    document.uploaded_by = _editing_name(request.user)
    existing = None
    if document.document_type != SubsidyDocument.DocumentType.OTHER:
        existing = order.subsidy_documents.filter(
            document_type=document.document_type
        ).first()
    if existing:
        previous_file = getattr(existing.file, "name", "")
        existing.file = document.file
        existing.name = document.name
        existing.note = document.note
        existing.uploaded_by = document.uploaded_by
        existing.save(
            update_fields=[
                "file",
                "name",
                "note",
                "uploaded_by",
                "updated_at",
            ]
        )
        _schedule_model_file_cleanup(
            SubsidyDocument,
            "file",
            previous_file,
        )
        document = existing
    else:
        document.save()
    OrderEvent.objects.create(
        order=order,
        event_type="subsidy_document_uploaded",
        description=(
            f"已上傳補助文件："
            f"{document.name or document.get_document_type_display()}"
        ),
        actor_name=_editing_name(request.user),
    )
    return None, document


@login_required
@transaction.atomic
def subsidy_document_delete(request, pk, document_pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    if request.method != "POST":
        return redirect("order_detail", pk=pk)
    if not order.can_manage_subsidy:
        messages.error(request, "已取消訂單無法修改補助文件。")
        return redirect("order_detail", pk=pk)
    document = get_object_or_404(
        SubsidyDocument,
        pk=document_pk,
        order=order,
    )
    display_name = document.name or document.get_document_type_display()
    previous_file = getattr(document.file, "name", "")
    document.delete()
    _schedule_model_file_cleanup(
        SubsidyDocument,
        "file",
        previous_file,
    )
    OrderEvent.objects.create(
        order=order,
        event_type="subsidy_document_deleted",
        description=f"已刪除補助文件：{display_name}",
        actor_name=_editing_name(request.user),
    )
    messages.success(request, f"{display_name}已刪除。")
    return redirect("order_detail", pk=pk)


@login_required
def subsidy_document_file(request, document_pk):
    from sales.services.order_intake import scoped_orders
    document = get_object_or_404(SubsidyDocument, pk=document_pk)
    get_object_or_404(scoped_orders(request.user), pk=document.order_id)
    if not document.file:
        raise Http404
    return _private_file_response(request, document.file)


@login_required
@transaction.atomic
def subsidy_data_update(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    detail_url = order_step_url(pk, "subsidy")
    if request.method != "POST":
        return redirect(detail_url)
    if not order.can_manage_subsidy:
        if order_workspace.is_workspace_save(request):
            return order_workspace.save_error("已取消訂單無法修改補助資料。", status=409)
        messages.error(request, "已取消訂單無法修改補助資料。")
        return redirect(detail_url)
    try:
        submitted_revision = int(request.POST.get("_order_revision", 0))
    except (TypeError, ValueError):
        submitted_revision = 0
    if submitted_revision != order.revision:
        if order_workspace.is_workspace_save(request):
            return order_workspace.save_error("訂單已更新，請先核對最新資料；補助輸入仍保留。", status=409)
        messages.error(request, "此訂單已被其他人更新，請重新確認補助資料。")
        return redirect(detail_url)

    baseline = order_save.subsidy_baseline(order)
    form = SubsidyDataForm(request.POST, instance=order)
    items_submitted = "subsidy_items-TOTAL_FORMS" in request.POST
    item_formset = SubsidyItemFormSet(
        request.POST if items_submitted else None,
        instance=order,
        prefix="subsidy_items",
    )
    if not form.is_valid() or (items_submitted and not item_formset.is_valid()):
        if order_workspace.is_workspace_save(request):
            return order_workspace.save_error("補助資料未儲存，請修正下列欄位。", forms=(form, *item_formset.forms))
        error_messages = [str(error) for errors in form.errors.values() for error in errors]
        if items_submitted:
            error_messages.extend(str(error) for error in item_formset.non_form_errors())
            for row_errors in item_formset.errors:
                error_messages.extend(
                    str(error) for errors in row_errors.values() for error in errors
                )
        messages.error(
            request,
            "補助資料未保存：" + " ".join(error_messages),
        )
        return redirect(detail_url)

    order = order_save.save_subsidy_data(order, form, item_formset, baseline, items_submitted=items_submitted, user=request.user)
    if order_workspace.is_workspace_save(request):
        return order_workspace.saved(request, order, form=form, formsets=(item_formset,), extra={"subsidy_trade_in": order.is_trade_in_subsidy})
    messages.success(request, "補助資料已更新，尾款與變更紀錄已同步。")
    return redirect(detail_url)


@login_required
@transaction.atomic
def subsidy_ocr_decision(request, pk):
    order = get_object_or_404(SalesOrder.objects.select_for_update(), pk=pk)
    detail_url = order_step_url(pk, "subsidy")
    if request.method != "POST" or not order.can_manage_subsidy:
        return redirect(detail_url)
    decision = request.POST.get("decision")
    if decision not in {"apply", "keep"}:
        messages.error(request, "無效的 OCR 資料處理方式。")
        return redirect(detail_url)

    before = _order_snapshot(order)
    if decision == "apply":
        if order.old_owner_ocr_name:
            order.old_owner_name = order.old_owner_ocr_name
        if order.old_owner_ocr_id_number:
            order.old_owner_id_number = order.old_owner_ocr_id_number
    order.old_owner_ocr_name = ""
    order.old_owner_ocr_id_number = ""
    order.revision += 1
    order.save(
        update_fields=[
            "old_owner_name",
            "old_owner_id_number",
            "old_owner_ocr_name",
            "old_owner_ocr_id_number",
            "revision",
            "updated_at",
        ]
    )
    changes = _snapshot_changes(before, _order_snapshot(order))
    reason = (
        "採用舊車主證件 OCR 結果"
        if decision == "apply"
        else "保留人工輸入的舊車主資料"
    )
    if changes:
        OrderChange.objects.create(
            order=order,
            reason=reason,
            changes=changes,
            actor_name=_editing_name(request.user),
        )
    OrderEvent.objects.create(
        order=order,
        event_type="old_owner_ocr_decided",
        description=reason,
        actor_name=_editing_name(request.user),
    )
    messages.success(
        request,
        "已採用辨識結果。" if decision == "apply" else "已保留目前內容。",
    )
    return redirect(detail_url)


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
    models = VehicleModel.objects.filter(active=status == "active").annotate(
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
        "inactive": VehicleModel.objects.filter(active=False).count(),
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


def _accessory_product_form_view(request, instance=None):
    form = AccessoryProductForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        product = form.save()
        messages.success(
            request,
            f"已{'更新' if instance else '新增'}配件：{product.name}。",
        )
        return redirect("accessory_product_list")
    return render(
        request,
        "sales/accessory_product_form.html",
        {
            "form": form,
            "editing_product": instance,
            "merge_form": AccessoryProductMergeForm(source=instance) if instance and instance.active else None,
        },
    )


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def accessory_product_merge(request, pk):
    """合併重複或打錯的配件（使用者 2026-11-09 T-138）：訂單上的配件名稱、數量與金額都不變，
    只把掛在原項目的訂單配件改掛到保留的那一項；原項目停用並註記，不刪除。"""
    source = get_object_or_404(AccessoryProduct.objects.select_for_update(), pk=pk)
    form = AccessoryProductMergeForm(request.POST, source=source)
    if not source.active or not form.is_valid():
        messages.error(request, "請選擇要保留的啟用中配件。")
        return redirect("accessory_product_edit", pk=source.pk)
    target = form.cleaned_data["target"]
    moved = AccessoryLine.objects.filter(accessory_product=source).update(accessory_product=target)
    source.active = False
    source.note = f"已合併到「{target.name}」{('；' + source.note) if source.note else ''}"[:250]
    source.save(update_fields=["active", "note", "updated_at"])
    messages.success(request, f"已把「{source.name}」併入「{target.name}」，{moved} 筆訂單配件改掛到「{target.name}」（訂單上的名稱與金額不變），原項目已停用。")
    return redirect("accessory_product_list")


@login_required
@require_http_methods(["GET", "POST"])
def accessory_category_list(request):
    """配件類別（使用者 2026-11-14 T-179 恢復 T-138 的管理）：新增、改名、排序、停用；只能刪沒有配件的類別。
    送出需要「配件與工資」的操作權限；新增、修改、刪除寫進 Django admin LogEntry。"""
    from django.contrib.admin.models import ADDITION, CHANGE, DELETION
    editing = get_object_or_404(AccessoryCategory, pk=request.GET["edit"]) if request.GET.get("edit", "").isdigit() else None
    if request.method == "POST" and request.POST.get("action") == "delete":
        with transaction.atomic():
            category = get_object_or_404(AccessoryCategory.objects.select_for_update(), pk=request.POST.get("category_id"))
            if category.category_products.exists():
                messages.error(request, f"無法刪除「{category.name}」：還有配件在這個類別。可以改成停用，或先把配件移出這個類別。")
            else:
                _log_accessory_category(request, category, DELETION, f"刪除配件類別（沒有配件）：排序 {category.sort_order}")
                label = category.name
                category.delete()
                messages.success(request, f"已刪除配件類別：{label}。")
        return redirect(keep_status(reverse("accessory_category_list"), request))
    form = AccessoryCategoryForm(request.POST or None, instance=editing)
    if request.method == "POST" and form.is_valid():
        created = form.instance.pk is None
        changed = list(form.changed_data)
        category = form.save()
        _log_accessory_category(request, category, ADDITION if created else CHANGE,
                                "新增配件類別" if created else "修改配件類別：" + "、".join(form.fields[name].label for name in changed))
        messages.success(request, f"已{'新增' if created else '儲存'}配件類別：{category.name}。")
        return redirect(keep_status(reverse("accessory_category_list"), request))
    # 分組查詢不會套用模型預設排序，要明確指定，否則改名後的類別會照 id 排。
    categories = AccessoryCategory.objects.annotate(product_count=Count("category_products", distinct=True)).order_by("sort_order", "name")
    status = requested_status(request.GET)
    tabs = status_tabs(request, status, queryset_status_counts(AccessoryCategory.objects.all()))
    categories = categories.filter(active=status == "active")
    return render(request, "sales/accessory_category_list.html", {"form": form, "categories": categories, "editing": editing,
                                                                  "status_tabs": tabs},
                  status=400 if request.method == "POST" else 200)


def _log_accessory_category(request, category, flag, message):
    from django.contrib.admin.models import LogEntry
    from django.contrib.contenttypes.models import ContentType
    LogEntry.objects.create(
        user_id=request.user.pk, content_type=ContentType.objects.get_for_model(AccessoryCategory),
        object_id=str(category.pk), object_repr=category.name[:200], action_flag=flag, change_message=message,
    )


@login_required
def accessory_product_create(request):
    return _accessory_product_form_view(request)


@login_required
def accessory_product_edit(request, pk):
    return _accessory_product_form_view(
        request,
        get_object_or_404(AccessoryProduct, pk=pk),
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


@login_required
def settlement_cost_rule_list(request):
    keyword = request.GET.get("q", "").strip()
    status = requested_status(request.GET)
    rules = VehicleSettlementCostRule.objects.select_related("vehicle_model").filter(active=status == "active")
    if keyword:
        rules = rules.filter(
            vehicle_brand_search_q(keyword, "vehicle_model__brand")
            | Q(vehicle_model__family__name__icontains=keyword)
            | Q(vehicle_model__name__icontains=keyword)
            | Q(vehicle_model__model_number__icontains=keyword)
            | Q(vehicle_model__factory_model_codes__code__icontains=keyword)
            | Q(note__icontains=keyword)
        ).distinct()
    rules = rules.order_by(
        "vehicle_model__brand",
        "vehicle_model__name",
        "-effective_from",
    )
    paginator = Paginator(rules, 100)
    page = paginator.get_page(request.GET.get("page"))
    from .access.services import policy_for
    policy = policy_for(request)
    return render(
        request,
        "sales/settlement_cost_rule_list.html",
        {
            "rules": page.object_list,
            "page_obj": page,
            "selected": {"q": keyword, "status": status},
            "status_tabs": status_tabs(request, status, queryset_status_counts(VehicleSettlementCostRule.objects.all())),
            "today": timezone.localdate(),
            # T-205：比照「機種與售價」的批次按鈕，另需能操作結算成本才顯示。
            "can_batch_costs": policy.route("vehicle_model_batch", "POST") and policy.screen("costs", "operate"),
        },
    )


def _settlement_cost_rule_form_view(request, instance=None):
    initial, prefill_version, prefill_costs = None, None, None
    if instance is None:
        # T-286：新增時帶入機種目前的成本（停用機種也帶）；?model= 進來開頁就帶好，選單切換由前端依 prefill_costs 帶入。
        model_pk = request.GET.get("model", "") if request.method != "POST" else ""
        if model_pk.isascii() and model_pk.isdigit() and VehicleModel.objects.filter(pk=model_pk).exists():
            model_pk = int(model_pk)
            initial, prefill_version = vehicle_model_copy.prefill_initial("cost", model_pk)
            initial["vehicle_model"] = model_pk
    form = VehicleSettlementCostRuleForm(request.POST or None, instance=instance, initial=initial)
    if request.method == "POST" and form.is_valid():
        rule = form.save()
        messages.success(
            request,
            f"已{'更新' if instance else '建立'}成本規則：{rule}",
        )
        return redirect("settlement_cost_rule_list")
    if instance is None:
        prefill_costs = {
            str(model_id): {"amount": int(version.amount), "from": f"{version.effective_from:%Y/%m/%d}"}
            for model_id, version in vehicle_model_copy.prefill_cost_sources(
                VehicleModel.objects.values_list("pk", flat=True)
            ).items()
        }
    return render(
        request,
        "sales/settlement_cost_rule_form.html",
        {
            "form": form,
            "rule": instance,
            "is_editing": instance is not None,
            "prefill_version": prefill_version,
            "prefill_costs": prefill_costs,
        },
    )


@login_required
def settlement_cost_rule_create(request):
    return _settlement_cost_rule_form_view(request)


@login_required
def settlement_cost_rule_edit(request, pk):
    return _settlement_cost_rule_form_view(
        request,
        get_object_or_404(VehicleSettlementCostRule, pk=pk),
    )


@login_required
@transaction.atomic
def settlement_cost_rule_delete(request, pk):
    if request.method != "POST":
        return redirect("settlement_cost_rule_list")
    _delete_settlement_cost_rule(request, VehicleSettlementCostRule.objects.all(), pk)
    return redirect("settlement_cost_rule_list")


def _delete_settlement_cost_rule(request, rules, pk):
    """在呼叫端的交易內鎖定並刪除；已被訂單採用的版本只提示停用。"""
    rule = get_object_or_404(rules.select_for_update(), pk=pk)
    if rule.order_snapshots.exists():
        messages.error(
            request,
            "此成本規則已被領牌訂單採用，為保留財務依據不能刪除；"
            "請改為停用。",
        )
    else:
        label = str(rule)
        rule.delete()
        messages.success(request, f"已刪除未使用的成本規則：{label}")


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


def bad_request(request, exception=None):
    return render(request, "errors/400.html", status=400)


def permission_denied(request, exception=None):
    return render(request, "errors/403.html", status=403)


def page_not_found(request, exception=None):
    return render(request, "errors/404.html", status=404)


def csrf_failure(request, reason=""):
    """表單安全碼過期（頁面停太久才送出）：中文說明與返回按鈕，取代 Django 英文 403（T-202）。"""
    return render(request, "errors/csrf.html", status=403)


def server_error(request):
    return render(
        request,
        "errors/500.html",
        {"request_id": getattr(request, "request_id", "")},
        status=500,
    )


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


@login_required
def vehicle_colors(request):
    model_id = request.GET.get("model")
    colors = VehicleColor.objects.filter(
        vehicle_model_id=model_id, active=True
    ).order_by("name", "pk")
    # 下拉選單顯示「名稱 色碼」（T-223）；前端只讀 id 與 name。
    return JsonResponse(
        {"results": [{"id": color.pk, "name": color.label} for color in colors]}
    )


@login_required
def sales_sources(request):
    source_type = request.GET.get("type")
    sources = SalesSource.objects.filter(
        source_type=source_type, active=True
    ).values("id", "name")
    return JsonResponse({"results": list(sources)})


@login_required
def installment_plan_options(request, reception=False):
    if reception and request.GET.get("order_id"):
        raise PermissionDenied("接待模式僅能查詢對客方案。")
    from sales.services.order_intake import can_edit_finance
    finance_editable = not reception and can_edit_finance(request.user)
    model_id = request.GET.get("vehicle_model")
    raw_date = request.GET.get("order_date")
    order_id = request.GET.get("order_id")
    if order_id:
        from .access.services import policy_for
        if not policy_for(request).screen("orders"):
            raise PermissionDenied
        if not str(order_id).isdigit():
            return JsonResponse({"error": "訂單編號格式錯誤。"}, status=400)
        original_order = get_object_or_404(SalesOrder, pk=order_id)
        raw_date = original_order.order_date.isoformat()
    try:
        order_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except ValueError:
        return JsonResponse({"error": "訂單日期格式錯誤。"}, status=400)
    if not model_id or not str(model_id).isdigit():
        return JsonResponse({"options": [], "order_date": order_date.isoformat()})
    version = resolve_installment_plan_version(int(model_id), order_date)
    if not version:
        return JsonResponse({"options": [], "order_date": order_date.isoformat()})
    return JsonResponse(
        {
            "order_date": order_date.isoformat(),
            "version": {
                "id": version.pk,
                "effective_from": version.effective_from.isoformat(),
                "effective_to": (
                    version.effective_to.isoformat() if version.effective_to else None
                ),
            },
            "options": [
                {key: value for key, value in installment_option_payload(option).items() if finance_editable or key in {"id", "periods", "monthly_amount", "company_id", "company", "customer_service_phone", "opening_fee", "effective_from", "effective_to"}}
                for option in version.options.select_related("company").all()
            ],
        }
    )


@login_required
def vehicle_price_options(request, reception=False):
    if reception and request.GET.get("order_id"):
        raise PermissionDenied("接待模式僅能查詢對客售價。")
    model_id = request.GET.get("vehicle_model")
    order_id = request.GET.get("order_id")
    payment_type = request.GET.get("payment_type") or SalesOrder.PaymentType.CASH
    raw_date = request.GET.get("order_date")
    try:
        order_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except ValueError:
        return JsonResponse({"error": "訂單日期格式錯誤。"}, status=400)
    if not model_id or not str(model_id).isdigit():
        return JsonResponse({"version": None, "recommended_price": None})
    valid_payment_types = {value for value, _label in SalesOrder.PaymentType.choices}
    if payment_type not in valid_payment_types:
        return JsonResponse({"error": "付款方式無效。"}, status=400)
    existing_order = None
    if order_id and str(order_id).isdigit():
        existing_order = SalesOrder.objects.filter(pk=order_id).first()
        if existing_order and not raw_date:
            order_date = existing_order.order_date
    if (
        existing_order
        and existing_order.vehicle_model_id == int(model_id)
        and existing_order.price_snapshot
    ):
        snapshot = existing_order.price_snapshot
        recommended_price, recommended_label = recommended_price_from_snapshot(
            snapshot,
            payment_type,
        )
        return JsonResponse(
            {
                "version": {
                    "id": snapshot.get("version_id"),
                    "effective_from": snapshot.get("effective_from"),
                    "effective_to": snapshot.get("effective_to") or None,
                    "suggested_price": snapshot.get("suggested_price") or None,
                    "suggested_price_includes_registration": snapshot.get(
                        "suggested_price_includes_registration", True
                    ),
                    "cash_price": snapshot.get("cash_price") or None,
                    "is_snapshot": True,
                },
                "recommended_price": (
                    str(recommended_price) if recommended_price is not None else None
                ),
                "recommended_label": recommended_label,
            }
        )
    version = resolve_vehicle_price_version(int(model_id), order_date)
    recommended_price, recommended_label = recommended_vehicle_price(
        version,
        payment_type,
    )
    if not version:
        return JsonResponse({"version": None, "recommended_price": None})
    return JsonResponse(
        {
            "version": {
                "id": version.pk,
                "effective_from": version.effective_from.isoformat(),
                "effective_to": (
                    version.effective_to.isoformat() if version.effective_to else None
                ),
                "suggested_price": (
                    str(version.suggested_price)
                    if version.suggested_price is not None
                    else None
                ),
                "suggested_price_includes_registration": (
                    version.suggested_price_includes_registration
                ),
                "cash_price": (
                    str(version.cash_price)
                    if version.cash_price is not None
                    else None
                ),
            },
            "recommended_price": (
                str(recommended_price) if recommended_price is not None else None
            ),
            "recommended_label": recommended_label,
        }
    )


def _id_photo_source(request):
    """source＝draft:<uuid> 或 order:<pk>：讀取權限範圍內已存的證件照片（T-190 重新辨識、自動偵測用）。"""
    from sales.services.order_intake import scoped_drafts, scoped_orders

    kind, _, pk = request.POST.get("source", "").partition(":")
    if kind == "draft":
        try:
            uuid.UUID(pk)
        except ValueError:
            return None
        return scoped_drafts(request.user).filter(pk=pk).first()
    if kind == "order" and pk.isdigit():
        return scoped_orders(request.user).filter(pk=int(pk)).first()
    return None


def _stored_photo(source, field_name):
    file_field = getattr(source, field_name, None) if source else None
    if not file_field:
        return None
    try:
        with file_field.open("rb") as handle:
            return ContentFile(handle.read(), name=Path(file_field.name).name)
    except OSError:
        return None


@login_required
def id_card_ocr(request):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "僅接受 POST。"}, status=405)
    front = request.FILES.get("front")
    back = request.FILES.get("back")
    if (not front or not back) and request.POST.get("source"):
        source = _id_photo_source(request)
        front = front or _stored_photo(source, "id_front")
        back = back or _stored_photo(source, "id_back")
    if not front or not back:
        return JsonResponse(
            {"ok": False, "error": "請先拍攝證件正面與反面。"},
            status=400,
        )
    document_type = request.POST.get(
        "document_type", IdOcrJob.DocumentType.NATIONAL_ID
    )
    valid_document_types = {value for value, _label in IdOcrJob.DocumentType.choices}
    if document_type not in valid_document_types:
        return JsonResponse(
            {"ok": False, "error": "不支援的證件類型。"},
            status=400,
        )
    try:
        validate_image_upload(front)
        validate_image_upload(back)
    except ValidationError as exc:
        return JsonResponse(
            {"ok": False, "error": " ".join(exc.messages)},
            status=400,
        )
    queue = django_rq.get_queue("ocr")
    if queue.count >= 10:
        return JsonResponse(
            {"ok": False, "error": "目前辨識工作較多，請稍候再試。"},
            status=429,
        )
    photo_token = request.POST.get("photo_token") or uuid.uuid4().hex
    job = IdOcrJob.objects.create(
        created_by=request.user,
        front=front,
        back=back,
        document_type=document_type,
        photo_token=photo_token,
    )
    crops = {
        side: request.POST.get(f"{side}_crop", "")[:2000]
        for side in ("front", "back")
        if request.POST.get(f"{side}_crop")
    }
    try:
        queue.enqueue(
            run_id_ocr_job,
            str(job.pk),
            crops or None,
            job_timeout=45,
            retry=Retry(max=2, interval=[2, 5]),
            result_ttl=300,
            failure_ttl=86400,
        )
    except Exception:
        logger.exception("無法加入身分證 OCR 背景佇列")
        job.status = IdOcrJob.Status.FAILED
        job.error = "辨識工作無法排入佇列，請稍後再試。"
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "error", "finished_at", "updated_at"])
        delete_id_ocr_job_files(job)
        return JsonResponse({"ok": False, "error": job.error}, status=503)
    return JsonResponse(
        {
            "ok": True,
            "job_id": str(job.pk),
            "photo_token": photo_token,
            "document_type": job.document_type,
            "status": job.status,
        },
        status=202,
    )


@login_required
def id_card_crop_detect(request):
    """調整視窗的「自動偵測」：上傳的照片（image）或已存的照片（source＋side）→ 裁切參數。只讀不寫。"""
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "僅接受 POST。"}, status=405)
    side = request.POST.get("side", "")
    if side not in {"front", "back"}:
        return JsonResponse({"ok": False, "error": "請指定正面或反面。"}, status=400)
    upload = request.FILES.get("image")
    if upload:
        try:
            validate_image_upload(upload)
        except ValidationError as exc:
            return JsonResponse({"ok": False, "error": " ".join(exc.messages)}, status=400)
    else:
        upload = _stored_photo(_id_photo_source(request), f"id_{side}")
    if not upload:
        return JsonResponse({"ok": False, "error": "找不到這張證件照片。"}, status=404)
    try:
        upload.seek(0)
        image = id_card_crop.open_oriented(upload.read())
        # 居留證版面不同：只轉成橫式，上下由使用者調整。
        card_side = side if request.POST.get("document_type", "national_id") == "national_id" else None
        params = id_card_crop.auto_params(image, card_side)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    except Exception:  # noqa: BLE001  OpenCV 對異常影像的錯誤不外露，改請使用者手動調整。
        logger.exception("證件自動偵測失敗")
        return JsonResponse({"ok": False, "error": "自動偵測失敗，請手動拖曳四角。"}, status=400)
    return JsonResponse({"ok": True, "crop": params})


@login_required
def id_card_ocr_status(request, job_id):
    job = get_object_or_404(IdOcrJob, pk=job_id, created_by=request.user)
    payload = {
        "ok": True,
        "job_id": str(job.pk),
        "photo_token": job.photo_token,
        "status": job.status,
    }
    if job.status == IdOcrJob.Status.SUCCEEDED:
        payload.update(job.result)
    elif job.status == IdOcrJob.Status.FAILED:
        payload["error"] = job.error
    return JsonResponse(payload)


@login_required
def id_card_ocr_invalidate(request, job_id):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "僅接受 POST。"}, status=405)
    job = get_object_or_404(IdOcrJob, pk=job_id, created_by=request.user)
    if job.status != IdOcrJob.Status.INVALIDATED:
        job.status = IdOcrJob.Status.INVALIDATED
        job.result = {}
        job.error = ""
        job.finished_at = timezone.now()
        job.save(
            update_fields=[
                "status",
                "result",
                "error",
                "finished_at",
                "updated_at",
            ]
        )
        delete_id_ocr_job_files(job)
    return JsonResponse({"ok": True, "status": job.status})


@login_required
def protected_media(request, model_name, pk, field_name):
    from sales.services.order_intake import scoped_orders, scoped_drafts
    allowed = {
        "order": (
            SalesOrder,
            {
                "id_front",
                "id_back",
                "signed_contract",
                "privacy_consent",
                "tax_consent",
                "refund_proof",
            },
        ),
        "draft": (OrderDraft, {"id_front", "id_back"}),
        "vehicle": (VehicleInventory, {"condition_photo"}),
        "transfer_signoff": (VehicleTransferSignoff, {"signature_image"}),
        "vehicle_history": (
            VehicleInventoryHistory,
            {"condition_photo_snapshot"},
        ),
        "payment": (PaymentRecord, {"proof"}),
        "delivery": (DeliveryRecord, {"handover_photo"}),
    }
    if model_name not in allowed or field_name not in allowed[model_name][1]:
        raise Http404
    model = allowed[model_name][0]
    queryset = scoped_orders(request.user) if model_name == "order" else scoped_drafts(request.user) if model_name == "draft" else model.objects.all()
    instance = get_object_or_404(queryset, pk=pk)
    if model_name in {"payment", "delivery"} and not scoped_orders(request.user).filter(pk=instance.order_id).exists():
        raise Http404
    file_field = getattr(instance, field_name)
    if not file_field:
        raise Http404
    if request.GET.get("card") == "1" and model_name in {"order", "draft"} and field_name in id_card_crop.CROP_FIELDS:
        return _id_card_response(instance, model_name, field_name, file_field)
    if request.GET.get("size") == "view" and model_name in {"order", "draft"} and field_name in id_card_crop.CROP_FIELDS:
        return _id_photo_view_response(request, file_field)
    return _private_file_response(request, file_field)


def _id_photo_view_response(request, file_field):
    """證件預覽縮圖（T-423）：同一個受保護路徑加 ?size=view，權限檢查與原圖完全相同。

    長邊 2000、已轉正、不帶 EXIF；原圖不比 2000 大或讀不到時照舊給原圖。
    """
    from sales.services import id_photo_preview

    data = id_photo_preview.preview_bytes(file_field)
    if not data:
        return _private_file_response(request, file_field)
    response = HttpResponse(data, content_type="image/jpeg")
    response["Content-Disposition"] = f'inline; filename="{Path(file_field.name).stem}_view.jpg"'
    return _protect_private_response(response)


def _id_card_response(instance, model_name, field_name, file_field):
    """證件裁切後的卡片（T-199）：同一個受保護路徑加 ?card=1，權限檢查與原圖完全相同。

    有存的裁切參數就用存的；沒有就自動偵測（快取，不寫回）。照片讀不到時改回原圖。
    """
    owner_type = instance.owner_type if model_name == "order" else (instance.data or {}).get("owner_type", "local")
    side = "front" if field_name == "id_front" else "back"
    try:
        params, image = id_card_crop.stored_or_auto_params(
            file_field, getattr(instance, id_card_crop.CROP_FIELDS[field_name]),
            id_card_crop.card_side_for(owner_type, side),
        )
        if image is None:
            with file_field.open("rb") as handle:
                image = id_card_crop.open_oriented(handle.read())
        output = BytesIO()
        id_card_crop.apply_crop(image, params).save(output, format="JPEG", quality=90)
    except Exception:  # noqa: BLE001  壞檔或格式問題：照舊給原圖，不讓頁面缺圖。
        logger.exception("證件卡片產生失敗，改回原圖")
        return _protect_private_response(FileResponse(file_field.open("rb"), as_attachment=False,
                                                      filename=Path(file_field.name).name))
    response = HttpResponse(output.getvalue(), content_type="image/jpeg")
    response["Content-Disposition"] = 'inline; filename="id_card.jpg"'
    return _protect_private_response(response)
