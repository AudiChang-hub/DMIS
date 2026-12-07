from decimal import Decimal

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Sum
from django.utils import timezone

from sales.models import (
    DealerVolumeBonusAdjustment,
    DealerVolumeBonusAllocation,
    DealerVolumeBonusRule,
    DealerVolumeBonusPeriod,
    DealerVolumeBonusBrand,
    DealerVolumeBonusRuleDealer,
    DealerVolumeBonusSettlement,
    OrderOperationsProfile,
    OrderVolumeBonus,
    SalesOrder,
    SalesSource,
    SalesSourceBrandPolicy,
    VehicleBrand,
    VehicleModel,
)
from sales.services.audit_note import money, note_or_summary


def cooperation_scope_for_vehicle_model(vehicle_model):
    """Map a vehicle model to the dealer cooperation category used by sales."""
    if not vehicle_model:
        return None
    brand = VehicleBrand.objects.filter(name__iexact=vehicle_model.brand).select_related(
        "parent"
    ).first()
    root_name = (brand.parent.name if brand and brand.parent_id else vehicle_model.brand)
    normalized_root = root_name.strip().casefold()
    if normalized_root == "sym":
        return SalesSourceBrandPolicy.CooperationScope.SYM
    if normalized_root == "suzuki":
        if vehicle_model.energy_type == VehicleModel.EnergyType.GAS:
            return SalesSourceBrandPolicy.CooperationScope.SUZUKI_GAS
        return SalesSourceBrandPolicy.CooperationScope.SUZUKI_ELECTRIC
    return None


def resolve_dealer_brand_policy(source_id, vehicle_model, effective_date):
    scope = cooperation_scope_for_vehicle_model(vehicle_model)
    if not source_id or not scope or not effective_date:
        return None
    return (
        SalesSourceBrandPolicy.objects.filter(
            source_id=source_id,
            source__source_type=SalesSource.SourceType.DEALER,
            cooperation_scope=scope,
            cooperates=True,
            effective_from__lte=effective_date,
        )
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=effective_date))
        .order_by("-effective_from", "-id")
        .first()
    )


def posted_volume_bonus(order):
    """依規則自動計算、期間結束已入帳的台數獎金（T-148）。"""
    prefetched = getattr(order, "_prefetched_objects_cache", {}).get("volume_bonuses")
    if prefetched is not None:  # 給付頁整批預取（T-281），結果與下方加總相同
        return sum((bonus.amount for bonus in prefetched if bonus.posted_at is not None), Decimal("0"))
    return OrderVolumeBonus.objects.filter(order=order, posted_at__isnull=False).aggregate(
        total=Sum("amount"))["total"] or Decimal("0")


def dealer_volume_bonus_total(order):
    # 舊「確認結算」分配（2.0.0 起不再建立，下一版收斂）＋自動入帳的台數獎金；匯入單傭金以 Excel 為準。
    legacy_allocations = order.dealer_volume_bonus_allocations.aggregate(total=Sum("amount"))[
        "total"
    ] or Decimal("0")
    if hasattr(order, "legacy_snapshot"):
        return legacy_allocations
    return legacy_allocations + posted_volume_bonus(order)


def commission_volume_bonus(order, profile=None):
    """傭金支出裡含的自動台數獎金；人工傭金、匯入單不含。"""
    if not order.pk or hasattr(order, "legacy_snapshot"):
        return Decimal("0")
    if profile is None:
        profile = OrderOperationsProfile.objects.filter(order=order).first()
    if profile and "dealer_commission_expense" in (profile.manual_financial_fields or []):
        return Decimal("0")
    return posted_volume_bonus(order)


COMMISSION_STATE_LABELS = {"manual": "人工輸入", "locked": "已固定", "estimate": "預估"}


def order_commission_display(order, profile):
    """領牌步驟「車行獎勵」卡的傭金列（T-258）：直接讀收入與支出的同一欄 `dealer_commission_expense`，不重算。

    平台單不列；0 元不列。狀態只看傭金自己：人工輸入、已固定（`dealer_commission_locked_at`）、其餘預估。
    已結算的台數獎金會併入這一欄（T-203），只標註含多少，不另列台數獎金。
    """
    if profile is None or order.source_type == SalesOrder.SourceType.PLATFORM:
        return None
    amount = profile.dealer_commission_expense or Decimal("0")
    if not amount:
        return None
    manual = "dealer_commission_expense" in (profile.manual_financial_fields or [])
    state = "manual" if manual else "locked" if profile.dealer_commission_locked_at else "estimate"
    return {
        "amount": amount,
        "state": state,
        "state_label": COMMISSION_STATE_LABELS[state],
        "volume_bonus": commission_volume_bonus(order, profile),
        "recipient": order.effective_commission_recipient or (order.source if order.source_id else None),
    }


def original_dealer_commission(order):
    """沿用原銷售車行的傭金金額，不因歸屬車行而改套費率。"""
    profile = OrderOperationsProfile.objects.filter(order=order).first()
    if profile and "dealer_commission_expense" in profile.manual_financial_fields:
        # 人工覆寫的是總支出，不能猜測其中的原傭金／獎金拆分。
        return None
    if order.source_type == SalesOrder.SourceType.STORE:
        # 本店指定台數不產生新的機種基礎傭金；保留既有明確的傭金拆分。
        return (profile.dealer_commission_base + profile.dealer_commission_adjustment) if profile else Decimal("0")
    if profile and profile.dealer_commission_locked_at:
        return profile.dealer_commission_base + profile.dealer_commission_adjustment
    policy = resolve_dealer_brand_policy(
        order.source_id, order.vehicle_model, order.registration_date or order.order_date,
    )
    return (order.vehicle_model.base_dealer_commission or Decimal("0")) + (
        policy.commission_adjustment if policy else Decimal("0")
    )


def _apply_bonus_expense(order):
    profile = OrderOperationsProfile.objects.filter(order=order).first()
    if not profile or (not profile.dealer_commission_locked_at and order.source_type != SalesOrder.SourceType.STORE):
        return apply_order_dealer_commission(order)
    if "dealer_commission_expense" not in profile.manual_financial_fields:
        profile.dealer_commission_expense = (
            profile.dealer_commission_base + profile.dealer_commission_adjustment
            + dealer_volume_bonus_total(order)
        )
        profile.save(update_fields=["dealer_commission_expense", "updated_at"])
    return profile


COMMISSION_SNAPSHOT_FIELDS = (
    "dealer_commission_base",
    "dealer_commission_adjustment",
    "dealer_commission_policy",
    "dealer_commission_registration_date",
    "dealer_commission_expense",
    "dealer_commission_locked_at",
)


def _commission_state(profile):
    return {
        name: getattr(profile, "dealer_commission_policy_id" if name == "dealer_commission_policy" else name)
        for name in COMMISSION_SNAPSHOT_FIELDS
    }


def _save_commission(profile, before, created):
    """只在傭金快照實際變動時儲存，避免無變更的同步改到營運表單的版本戳。"""
    after = _commission_state(profile)
    changed = [name for name in COMMISSION_SNAPSHOT_FIELDS if after[name] != before[name]]
    if created:
        profile.save()
    elif changed:
        profile.save(update_fields=[*changed, "updated_at"])
    if "dealer_commission_expense" in changed:
        # 系統建立的車行單掛帳應收扣傭金（現金 T-120 p16、分期 T-154）：傭金變了，系統尾款列（未收款時）跟著重算。
        from sales.services.customer_receivable import dealer_account_due
        if dealer_account_due(profile.order) is not None:
            from sales.services.operations_sync import sync_order_operations
            sync_order_operations(profile.order_id)
    return profile


def store_staff_commission(order):
    """本店人員傭金：本店訂單、來源為本店人員且未指定歸屬車行時，帶入該人員設定的傭金。

    指定給其他車行的本店單沿用既有規則：台數與台數獎金歸該車行，不新增基礎傭金，
    也不再付本店人員傭金。系統建立的代交車、中獎車不計業績，不發本店人員傭金（T-320）；
    Excel 匯入單的傭金不變。
    """
    if order.zero_vehicle_finance or order.applies_used_vehicle_rules:
        # 中古車沒有傭金（T-443 Q9）。
        return Decimal("0")
    if order.source_type != SalesOrder.SourceType.STORE or not order.source_id or order.commission_recipient_id:
        return Decimal("0")
    source = order.source
    if source.source_type != SalesSource.SourceType.STORE:
        return Decimal("0")
    return source.staff_commission or Decimal("0")


def apply_order_dealer_commission(order, *, lock=False):
    profile, created = OrderOperationsProfile.objects.get_or_create(order=order)
    # 領牌後才改成代交車、中獎車（T-320）：已鎖定的本店人員傭金也要歸零，所以這種情況不走鎖定的捷徑。
    drop_locked_staff_commission = order.zero_vehicle_finance and profile.dealer_commission_base
    if profile.dealer_commission_locked_at and not drop_locked_staff_commission:
        return _apply_bonus_expense(order)
    before = _commission_state(profile)
    if order.source_type != SalesOrder.SourceType.DEALER or not order.source_id:
        # 中古車傭金固定 0（T-443 Q9）：未鎖定的單連人工填過的傭金也歸零；已鎖定的舊單不回頭改（上方已返回）。
        if order.applies_used_vehicle_rules or "dealer_commission_expense" not in profile.manual_financial_fields:
            base = store_staff_commission(order)
            profile.dealer_commission_base = base
            profile.dealer_commission_adjustment = 0
            profile.dealer_commission_policy = None
            profile.dealer_commission_registration_date = order.registration_date
            profile.dealer_commission_expense = base + dealer_volume_bonus_total(order)
        if lock and order.source_type == SalesOrder.SourceType.STORE:
            # 領牌完成後固定本店人員傭金，之後調整人員傭金設定不回頭改歷史訂單。
            profile.dealer_commission_locked_at = timezone.now()
        return _save_commission(profile, before, created)

    effective_date = order.registration_date or order.order_date
    policy = resolve_dealer_brand_policy(
        order.source_id, order.vehicle_model, effective_date
    )
    base = order.vehicle_model.base_dealer_commission or Decimal("0")
    adjustment = policy.commission_adjustment if policy else Decimal("0")
    if "dealer_commission_expense" not in profile.manual_financial_fields:
        profile.dealer_commission_base = base
        profile.dealer_commission_adjustment = adjustment
        profile.dealer_commission_policy = policy
        profile.dealer_commission_registration_date = effective_date
        profile.dealer_commission_expense = (
            base + adjustment + dealer_volume_bonus_total(order)
        )
    if lock:
        profile.dealer_commission_locked_at = timezone.now()
    return _save_commission(profile, before, created)


def _filter_bonus_rules_for_vehicle(rules, vehicle_model):
    """品牌、能源別與指定車型條件；Exists 避免多選車型重複列及 PG DISTINCT 列鎖限制。"""
    links = DealerVolumeBonusRule.vehicle_models.through.objects.filter(dealervolumebonusrule_id=OuterRef("pk"))
    brands = DealerVolumeBonusBrand.objects.filter(rule_id=OuterRef("pk"))
    return (rules
        .annotate(has_brands=Exists(brands), matches_brand=Exists(brands.filter(brand__iexact=vehicle_model.brand)))
        .filter(Q(matches_brand=True) | (Q(has_brands=False) & (Q(brand="") | Q(brand__iexact=vehicle_model.brand))))
        .filter(Q(energy_type="") | Q(energy_type=vehicle_model.energy_type))
        .annotate(has_models=Exists(links), matches_model=Exists(links.filter(vehiclemodel_id=vehicle_model.pk)))
        .filter(Q(has_models=False) | Q(matches_model=True)))


def _filter_bonus_rules_for_dealer(rules, dealer_id):
    """適用車行可複選（T-148）；沒有選＝全部車行。"""
    links = DealerVolumeBonusRuleDealer.objects.filter(rule_id=OuterRef("pk"))
    return (rules.annotate(has_dealers=Exists(links), matches_dealer=Exists(links.filter(dealer_id=dealer_id)))
            .filter(Q(has_dealers=False) | Q(matches_dealer=True)))


def rule_dealer_ids(rule):
    return [link.dealer_id for link in rule.dealer_links.all()] if rule.pk else []


def rule_allows_dealer(rule, dealer):
    ids = rule_dealer_ids(rule)
    return not ids or dealer.pk in ids


def rule_single_dealer(rule):
    dealers = rule.dealer_list
    return dealers[0] if len(dealers) == 1 else None


def matching_bonus_rules(order, dealer_id):
    """共用試算與期間鎖的條件。"""
    if not dealer_id or not order.registration_date or not order.vehicle_model_id:
        return DealerVolumeBonusRule.objects.none()
    periods = DealerVolumeBonusPeriod.objects.filter(rule_id=OuterRef('pk'), starts_on__lte=order.registration_date, ends_on__gte=order.registration_date)
    rules = _filter_bonus_rules_for_dealer(
        DealerVolumeBonusRule.objects.annotate(matches_period=Exists(periods)).filter(matches_period=True), dealer_id)
    return _filter_bonus_rules_for_vehicle(rules, order.vehicle_model)


def bonus_rules_for_vehicle_model(vehicle_model):
    """車型本身符合條件的台數獎金規則（不限車行與統計期間），供機種工作區唯讀查看。"""
    return _filter_bonus_rules_for_vehicle(DealerVolumeBonusRule.objects.all(), vehicle_model)


def resolve_bonus_period(rule, period=None):
    if period is not None:
        period_id = getattr(period, 'pk', period)
        selected = rule.periods.filter(pk=period_id).first()
        if not selected:
            raise ValueError("統計期間不屬於此規則。")
        return selected
    periods = list(rule.periods.all())
    if len(periods) != 1:
        raise ValueError("此規則有多個期間，請先選擇本次統計期間。")
    return periods[0]


def eligible_volume_bonus_orders(rule, dealer=None, *, period=None):
    period = resolve_bonus_period(rule, period)
    # 收款對象必須是車行；本店單僅在明確指定車行後列入。
    dealer = dealer or rule_single_dealer(rule)
    if dealer and (dealer.source_type != SalesSource.SourceType.DEALER or not rule_allows_dealer(rule, dealer)):
        return SalesOrder.objects.none()
    orders = (SalesOrder.objects.filter(
        registration_date__range=(period.starts_on, period.ends_on), registration_completed_at__isnull=False,
    ).filter(
        Q(source_type=SalesOrder.SourceType.DEALER, source__source_type=SalesSource.SourceType.DEALER)
        | Q(source_type=SalesOrder.SourceType.STORE, commission_recipient__source_type=SalesSource.SourceType.DEALER)
    ).exclude(status__in=[SalesOrder.Status.CANCELLED, SalesOrder.Status.EXCEPTION_CLOSED])
        # 中古車不算台數（T-443）：不列入台數獎金（含 Excel 匯入的舊中古車單）。
        .exclude(transaction_type=SalesOrder.TransactionType.USED)
        .select_related("vehicle_model", "source", "commission_recipient").order_by("registration_date", "number"))
    if dealer:
        orders = orders.filter(Q(commission_recipient=dealer) | Q(commission_recipient__isnull=True, source=dealer))
    elif rule_dealer_ids(rule):
        ids = rule_dealer_ids(rule)
        orders = orders.filter(Q(commission_recipient_id__in=ids) | Q(commission_recipient__isnull=True, source_id__in=ids))
    if rule.brand_names:
        brand_query = Q()
        for name in rule.brand_names:
            brand_query |= Q(vehicle_model__brand__iexact=name)
        orders = orders.filter(brand_query)
    if rule.energy_type:
        orders = orders.filter(vehicle_model__energy_type=rule.energy_type)
    models = list(rule.vehicle_models.all()) if rule.pk else []
    if models:
        orders = orders.filter(vehicle_model_id__in=[model.pk for model in models])
    return orders


def bonus_rule_dealers(rule, *, period=None):
    period = resolve_bonus_period(rule, period)
    if rule_dealer_ids(rule):
        return [dealer for dealer in rule.dealer_list if dealer.source_type == SalesSource.SourceType.DEALER]
    ids = {order.effective_commission_recipient.pk for order in eligible_volume_bonus_orders(rule, period=period)}
    ids.update(rule.settlements.filter(period=period).values_list("dealer_id", flat=True))
    return list(SalesSource.objects.filter(pk__in=ids, source_type=SalesSource.SourceType.DEALER).order_by("name"))


def preview_volume_bonus(rule, dealer=None, *, period=None, include_combined=False):
    period = resolve_bonus_period(rule, period)
    dealer = dealer or rule_single_dealer(rule)
    if not dealer:
        raise ValueError("請先選擇收款車行，各車行須分開試算。")
    settlement = DealerVolumeBonusSettlement.objects.filter(rule=rule, period=period, dealer=dealer).first()
    if settlement:
        allocations = list(settlement.allocations.select_related("order__source", "order__vehicle_model"))
        orders = [item.order for item in allocations]
        original_amounts = {item.order_id: item.original_commission_amount for item in allocations}
    else:
        orders = list(eligible_volume_bonus_orders(rule, dealer, period=period))
        original_amounts = {o.pk: original_dealer_commission(o) for o in orders}
    preview = _build_volume_bonus_preview(rule, orders, original_amounts, settlement)
    preview.update(dealer=dealer, settlement=settlement, period=period)
    if include_combined:
        add_combined_bonus_details(preview, rule, dealer, period)
    return preview


def add_combined_bonus_details(preview, rule, dealer, period):
    """逐單呈現全部規則，不重複加原傭金；未結算與已入帳清楚區分。"""
    order_ids = {order.pk for order in preview["orders"]}
    details = {pk: [] for pk in order_ids}
    rule_ids = _filter_bonus_rules_for_dealer(DealerVolumeBonusRule.objects.all(), dealer.pk).values("pk")
    candidates = DealerVolumeBonusPeriod.objects.filter(
        rule_id__in=rule_ids, starts_on__lte=period.ends_on, ends_on__gte=period.starts_on,
    ).select_related('rule').prefetch_related('rule__brands', 'rule__vehicle_models', 'rule__tiers').order_by('rule_id', 'starts_on')
    for candidate_period in candidates:
        candidate = candidate_period.rule
        settled = DealerVolumeBonusSettlement.objects.filter(rule=candidate, period=candidate_period, dealer=dealer).first()
        if settled:
            amounts = settled.allocations.filter(order_id__in=order_ids).values_list("order_id", "amount")
        elif candidate.active:
            other = preview_volume_bonus(candidate, dealer, period=candidate_period)
            amounts = [(order.pk, other["bonus_per_vehicle"]) for order in other["orders"] if order.pk in order_ids and other["tier"]]
        else:
            continue
        for pk, amount in amounts:
            details[pk].append({"name": str(candidate), "period_label": candidate_period.label, "amount": amount, "settled": bool(settled), "current": candidate_period.pk == period.pk})
    for order in preview["orders"]:
        order.bonus_details = details[order.pk]
        order.combined_bonus = sum((item["amount"] for item in order.bonus_details), Decimal("0"))
    preview["combined_bonus_total"] = sum((order.combined_bonus for order in preview["orders"]), Decimal("0"))


def _build_volume_bonus_preview(rule, orders, original_amounts, settlement=None):
    for order in orders:
        order.original_commission_amount = original_amounts[order.pk]
    original_total = (None if any(value is None for value in original_amounts.values())
                      else sum(original_amounts.values(), Decimal("0")))
    tier = rule.tiers.filter(minimum_quantity__lte=len(orders)).order_by(
        "-minimum_quantity"
    ).first()
    per_vehicle = settlement.bonus_per_vehicle if settlement else (tier.bonus_per_vehicle if tier else Decimal("0"))
    return {
        "orders": orders,
        "quantity": len(orders),
        "tier": tier,
        "bonus_per_vehicle": per_vehicle,
        "expected_amount": settlement.expected_amount if settlement else per_vehicle * len(orders),
        "original_commission_total": original_total,
        "total_payable": None if original_total is None else original_total + (
            settlement.actual_amount if settlement else per_vehicle * len(orders)
        ),
    }


def _allocation_amounts(total, count):
    total = Decimal(total)
    if not total.is_finite() or total < 0 or total != total.to_integral_value():
        raise ValueError("獎金金額必須為非負整數。")
    if not count:
        return []
    integer_total = int(total)
    base, remainder = divmod(integer_total, count)
    return [Decimal(base + (1 if index < remainder else 0)) for index in range(count)]


@transaction.atomic
def create_volume_bonus_settlement(rule, actor_name, actual_amount=None, reason="", *, dealer=None, period=None):
    try:
        rule = DealerVolumeBonusRule.objects.select_for_update().get(pk=rule.pk)
    except DealerVolumeBonusRule.DoesNotExist as exc:
        raise ValueError("此規則已刪除，未執行結算，請返回規則管理。") from exc
    period = resolve_bonus_period(rule, period)
    dealer = dealer or rule_single_dealer(rule)
    if not dealer or dealer.source_type != SalesSource.SourceType.DEALER or not rule_allows_dealer(rule, dealer):
        raise ValueError("請選擇此規則適用的收款車行。")
    if DealerVolumeBonusSettlement.objects.filter(rule=rule, period=period, dealer=dealer).exists():
        raise ValueError("此規則已完成結算，不可重複建立。")
    if not rule.active:
        raise ValueError("已停用的規則不可結算。")
    # 只結算這次實際鎖定的訂單，不再查一次而混入未鎖定的新單。
    # 訂單變更歸屬使用相同列鎖；固定鎖定順序避免相互等待。
    orders = list(eligible_volume_bonus_orders(rule, dealer, period=period).select_for_update(of=("self",)).order_by("pk"))
    orders.sort(key=lambda order: (order.registration_date, order.number))
    preview = _build_volume_bonus_preview(
        rule, orders, {order.pk: original_dealer_commission(order) for order in orders},
    )
    if not preview["tier"]:
        raise ValueError("目前符合台數尚未達到任何獎金門檻。")
    # 不同規則允許同一訂單累加；同一規則與車行由列鎖及 unique constraint 保護。
    expected = preview["expected_amount"]
    actual = expected if actual_amount is None else Decimal(actual_amount)
    amounts = _allocation_amounts(actual, len(preview["orders"]))
    settlement = DealerVolumeBonusSettlement.objects.create(
        rule=rule,
        period=period,
        dealer=dealer,
        qualified_quantity=preview["quantity"],
        bonus_per_vehicle=preview["bonus_per_vehicle"],
        expected_amount=expected,
        actual_amount=actual,
        adjustment_reason=(note_or_summary(reason, f"實際 {money(actual)}（系統計算 {money(expected)}）")
                           if actual != expected else (reason or "").strip()),
        settled_by=actor_name,
    )
    DealerVolumeBonusAllocation.objects.bulk_create(
        [
            DealerVolumeBonusAllocation(
                settlement=settlement,
                order=order,
                amount=amount,
                original_commission_amount=order.original_commission_amount,
            )
            for order, amount in zip(preview["orders"], amounts)
        ]
    )
    for order in preview["orders"]:
        _apply_bonus_expense(order)
    return settlement


@transaction.atomic
def revise_volume_bonus_settlement(settlement, actor_name, actual_amount, reason):
    settlement = (
        DealerVolumeBonusSettlement.objects.select_for_update()
        .prefetch_related("allocations__order")
        .get(pk=settlement.pk)
    )
    revised = Decimal(actual_amount)
    if revised == settlement.actual_amount:
        raise ValueError("實際金額沒有變更。")

    previous = settlement.actual_amount
    # 不再要求填調整原因（使用者 2026-10-21 T-39），沒填時寫系統摘要。
    reason = note_or_summary(reason, f"台數獎金 {money(previous)} → {money(revised)}")
    allocations = list(settlement.allocations.select_related("order"))
    if not allocations:
        raise ValueError("此結算已無有效訂單，不可調整金額；原紀錄仍保留供稽核。")
    # 與其他規則結算／更正共用訂單列鎖，避免同單加總遺失。
    list(SalesOrder.objects.select_for_update().filter(pk__in=[item.order_id for item in allocations]).order_by("pk"))
    amounts = _allocation_amounts(revised, len(allocations))
    updated_at = timezone.now()
    for allocation, amount in zip(allocations, amounts):
        allocation.amount = amount
        allocation.updated_at = updated_at
    DealerVolumeBonusAllocation.objects.bulk_update(allocations, ["amount", "updated_at"])

    settlement.actual_amount = revised
    settlement.adjustment_reason = reason
    settlement.save(update_fields=["actual_amount", "adjustment_reason", "updated_at"])
    DealerVolumeBonusAdjustment.objects.create(
        settlement=settlement,
        previous_amount=previous,
        revised_amount=revised,
        reason=reason,
        adjusted_by=actor_name,
    )
    for allocation in allocations:
        _apply_bonus_expense(allocation.order)
    return settlement
