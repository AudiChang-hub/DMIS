from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Q
from django.utils import timezone

from sales.models import (
    InstallmentPlanOption,
    InstallmentPlanVersion,
    OrderOperationsProfile,
    SalesOrder,
)


def resolve_installment_plan_version(vehicle_model_id, order_date):
    if not vehicle_model_id or not order_date:
        return None
    return (
        InstallmentPlanVersion.objects.filter(
            vehicle_model_id=vehicle_model_id,
            active=True,
            effective_from__lte=order_date,
        )
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=order_date))
        .order_by("-effective_from", "-id")
        .first()
    )


def resolve_installment_plan_option(vehicle_model_id, order_date, periods):
    version = resolve_installment_plan_version(vehicle_model_id, order_date)
    if not version or not periods:
        return None
    return version.options.select_related("company").filter(periods=periods).first()


def same_periods_disbursement_rate(order, option=None):
    """自訂分期（或車型沒有該期數方案）時的撥款比例：沿用同期數的車型方案比例（使用者 2026-10-21 T-62）。

    依序找本車型當時方案的同期數、同分期公司同期數、全系統同期數；後兩者只有一種比例時才採用，都沒有就不帶。"""
    rate_method = InstallmentPlanOption.ExpectedDisbursementMethod.RATE
    if option is not None and option.expected_disbursement_method == rate_method and option.expected_disbursement_rate is not None:
        return option.expected_disbursement_rate
    if not order.installment_periods:
        return None
    rates = InstallmentPlanOption.objects.filter(
        periods=order.installment_periods, version__active=True,
        expected_disbursement_method=rate_method, expected_disbursement_rate__isnull=False,
    )
    for scoped in (rates.filter(company__name=order.installment_company), rates):
        found = set(scoped.values_list("expected_disbursement_rate", flat=True))
        if len(found) == 1:
            return found.pop()
        if found:
            return None
    return None


def calculate_base_expected_disbursement(option, vehicle_price):
    if not option:
        return None
    method = option.expected_disbursement_method
    if method == InstallmentPlanOption.ExpectedDisbursementMethod.RATE:
        if option.expected_disbursement_rate is None or vehicle_price is None:
            return None
        return (
            Decimal(vehicle_price)
            * option.expected_disbursement_rate
            / Decimal("100")
        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if method == InstallmentPlanOption.ExpectedDisbursementMethod.FIXED:
        return option.expected_disbursement_fixed_amount
    return None


def calculate_expected_disbursement(option, vehicle_price):
    base_amount = calculate_base_expected_disbursement(option, vehicle_price)
    if base_amount is None:
        return None
    return base_amount + (option.extra_disbursement_bonus or Decimal("0"))


def installment_option_payload(option, vehicle_price=None):
    if not option:
        return None
    base_disbursement = calculate_base_expected_disbursement(option, vehicle_price)
    expected_disbursement = calculate_expected_disbursement(option, vehicle_price)
    return {
        "option_id": option.pk,
        "version_id": option.version_id,
        "periods": option.periods,
        "monthly_amount": int(option.monthly_amount),
        "company_id": option.company_id,
        "company": option.company.name,
        "customer_service_phone": option.company.customer_service_phone,
        "opening_fee": int(option.opening_fee),
        "expected_disbursement_method": option.expected_disbursement_method,
        "expected_disbursement_method_label": (
            option.get_expected_disbursement_method_display()
        ),
        "expected_disbursement_rate": (
            str(option.expected_disbursement_rate)
            if option.expected_disbursement_rate is not None
            else None
        ),
        "expected_disbursement_fixed_amount": (
            int(option.expected_disbursement_fixed_amount)
            if option.expected_disbursement_fixed_amount is not None
            else None
        ),
        "base_expected_disbursement_amount": (
            int(base_disbursement) if base_disbursement is not None else None
        ),
        "extra_disbursement_bonus": int(
            option.extra_disbursement_bonus or Decimal("0")
        ),
        "expected_disbursement_amount": (
            int(expected_disbursement)
            if expected_disbursement is not None else None
        ),
        "effective_from": option.version.effective_from.isoformat(),
        "effective_to": (
            option.version.effective_to.isoformat()
            if option.version.effective_to
            else None
        ),
    }


def apply_order_installment_snapshot(order):
    if order.payment_type != SalesOrder.PaymentType.INSTALLMENT:
        order.installment_company_master = None
        order.installment_plan_option = None
        order.installment_plan_snapshot = {}
        SalesOrder.objects.filter(pk=order.pk).update(
            installment_company_master=None,
            installment_plan_option=None,
            installment_plan_snapshot={},
            updated_at=timezone.now(),
        )
        return None

    option = resolve_installment_plan_option(
        order.vehicle_model_id,
        order.order_date,
        order.installment_periods,
    )
    if not option or order.installment_custom:
        rate = same_periods_disbursement_rate(order, option)
        method_label = f"沿用同期數方案撥款 {rate.normalize():f}%" if rate is not None else "本單另填"
        if order.is_micro_installment:
            # 微電車分期（T-521 方案 A）：客人以含息總額向分期公司申請、分期成本自己付，本店實收＝分期金額全額，
            # 自訂分期或車型沒有該期數方案時預計撥款＝分期金額 × 100%（不沿用同期數比例）。
            rate = Decimal("100")
            method_label = "微電車分期：撥款＝分期金額"
        expected = (
            (order.installment_split_amount * rate / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            if rate is not None else None
        )
        order.installment_company_master = None
        order.installment_plan_option = None
        order.installment_plan_snapshot = {
            "manual_override": True,
            "company": order.installment_company,
            "periods": order.installment_periods,
            "monthly_amount": int(order.installment_monthly or Decimal("0")),
            "opening_fee": int(order.installment_opening_fee or Decimal("0")),
            "expected_disbursement_method": "manual",
            "expected_disbursement_method_label": method_label,
            "expected_disbursement_rate": str(rate) if rate is not None else None,
            "base_expected_disbursement_amount": int(expected) if expected is not None else None,
            "extra_disbursement_bonus": 0,
            "expected_disbursement_amount": int(expected) if expected is not None else None,
            "captured_at": timezone.now().isoformat(),
        }
        SalesOrder.objects.filter(pk=order.pk).update(
            installment_company_master=None,
            installment_plan_option=None,
            installment_plan_snapshot=order.installment_plan_snapshot,
            updated_at=timezone.now(),
        )
        return None

    # 撥款比例只算分期那筆車款；全額分期時等於車價（使用者 2026-10-16 付款方式可多筆）。
    payload = installment_option_payload(option, order.installment_split_amount)
    company_matches = order.installment_company == option.company.name
    if not company_matches and payload["extra_disbursement_bonus"]:
        payload["configured_extra_disbursement_bonus"] = payload[
            "extra_disbursement_bonus"
        ]
        payload["extra_disbursement_bonus"] = 0
        payload["expected_disbursement_amount"] = payload[
            "base_expected_disbursement_amount"
        ]
    payload["manual_override"] = any(
        (
            order.installment_company != option.company.name,
            (order.installment_monthly or Decimal("0")) != option.monthly_amount,
            (order.installment_opening_fee or Decimal("0")) != option.opening_fee,
        )
    )
    payload["captured_at"] = timezone.now().isoformat()
    order.installment_company_master = option.company
    order.installment_plan_option = option
    order.installment_plan_snapshot = payload
    SalesOrder.objects.filter(pk=order.pk).update(
        installment_company_master=option.company,
        installment_plan_option=option,
        installment_plan_snapshot=payload,
        updated_at=timezone.now(),
    )
    profile, _ = OrderOperationsProfile.objects.get_or_create(order=order)
    if not payload["manual_override"] or not profile.customer_service_phone:
        profile.customer_service_phone = option.company.customer_service_phone
        profile.save(update_fields=["customer_service_phone", "updated_at"])
    return option
