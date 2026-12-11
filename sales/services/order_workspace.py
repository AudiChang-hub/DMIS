"""訂單工作區共用呈現；不新增第二份帳務，也不改既有計算。"""
from django.http import JsonResponse
from django.template.loader import render_to_string

from sales.access.services import policy_for
from sales.forms import OrderOperationsForm, PaymentRecordFormSet, DiscountRequestForm, DiscountDecisionForm, DiscountNoteForm, OrderEditForm, SubsidyDataForm, YearMonthDateInput
from sales.models import OrderOperationsProfile, SalesOrder
from sales.services.audit_note import discount_summary
from sales.services.order_filters import plate_fee_variance_q
from sales.services.order_intake import can_edit_finance
from sales.services.order_origin import current_order_origin
from sales.services.payment_summary import payment_summary
from sales.services.settlement_cost import reset_vehicle_cost_to_rule, vehicle_cost_card_context


def is_workspace_save(request):
    return request.headers.get('X-Order-Workspace') == '1'


def finance_allowed(request):
    policy = policy_for(request)
    return policy.screen('order_finance') and policy.route('order_operations')


def mask_account(account):
    """帳號只露出末四碼；前面固定四個圓點，不洩漏帳號長度。"""
    digits = str(account or "").strip()
    if not digits:
        return ""
    return "●●●●" + digits[-4:] if len(digits) > 4 else "●●●●"


def payout_summary_context(request, order):
    """沒有財務授權、但可操作訂單作業的人員，在補助步驟唯讀查看撥款銀行與匯款帳戶（1.62.4 起完整顯示，使用者 2026-10-10）。"""
    policy = policy_for(request)
    if finance_allowed(request) or not policy.screen('work', 'operate'):
        return {}
    profile = OrderOperationsProfile.objects.filter(order=order).first()
    account = profile.remittance_account if profile else ''
    return {'payout_summary': {
        'bank_name': profile.bank_name if profile else '',
        'account': account,
        'account_masked': mask_account(account),
        'has_account': bool(account),
        # T-428（使用者 2026-12-04 選 B）：新舊車主不同人時的舊車主銀行與帳號，同一套權限、完整顯示；選填，空白不提醒。
        'old_owner_bank_name': profile.old_owner_bank_name if profile else '',
        'old_owner_account': profile.old_owner_remittance_account if profile else '',
    }}


def payment_ledger_context(order, summary=None):
    """帳本調整紀錄與沖銷／退還溢收入口；已取消訂單只保留唯讀紀錄。"""
    from sales.forms import OverpaymentRefundForm, PaymentReversalForm
    from sales.models import PaymentRecord
    from sales.services.payment_ledger import settlement_gap

    summary = summary or payment_summary(order)
    active = not order.is_cancelled_sale
    reversal_form = PaymentReversalForm(order) if not order.is_settled_closed else None
    refund_form = OverpaymentRefundForm(order, summary) if active else None
    return {
        'ledger_adjustments': list(order.payment_records.exclude(entry_type=PaymentRecord.EntryType.RECEIPT).select_related('reverses').order_by('pk')),
        'payment_reversal_form': reversal_form if reversal_form and reversal_form.has_choices else None,
        'overpayment_refund_form': refund_form if refund_form and refund_form.has_overpayment else None,
        'settlement_gap': settlement_gap(order, summary),
        'payments_read_only': order.is_settled_closed,
        'receipt_status': receipt_status(order, summary),
    }


def receipt_status(order, summary):
    """收款狀態（使用者 2026-11-03 簡報 p3）：「確認收款」由系統依 payment_summary 的 settled 判斷，不能手動勾。
    畫面改寫成「已收清／還差什麼、去哪裡處理」，不再只寫「由訂單或收款紀錄自動同步」。判斷規則不變。"""
    from django.urls import reverse
    from sales.services.order_steps import order_step_url

    items = []
    customer_due = summary['customer_due']
    if customer_due > 0:
        dealer = order.source_type == order.SourceType.DEALER
        if not dealer and not order.is_delivered:
            items.append({'text': f'客戶尾款還差 {customer_due:,.0f} 元', 'action': '到「交車與收尾款」收款',
                          'href': order_step_url(order.pk, 'delivery')})
        else:
            # 車行未付已扣傭金，與車行結算卡同一個金額（T-120 p16；用語 T-288 改「車行未付」）。
            items.append({'text': f'{"車行未付（已扣傭金）" if dealer else "客戶尾款"}還差 {customer_due:,.0f} 元',
                          'action': f'收到{"車行" if dealer else "客戶"}付款後，按下方「＋新增收款」登記並勾「已確認」',
                          'href': '#add-payment'})
    if summary['lender_due'] > 0:
        items.append({'text': f'分期公司撥款還差 {summary["lender_due"]:,.0f} 元', 'action': '到「統一撥款對帳」入帳',
                      'href': reverse('reconciliation_list')})
    if summary['unconfirmed_received'] > 0:
        items.append({'text': f'有 {summary["unconfirmed_received"]:,.0f} 元已填實收、還沒勾「已確認」',
                      'action': '在下方收款列勾「已確認」', 'href': '#finance-receipts'})
    if not summary['legacy_settled']:
        items.append({'text': '舊資料的應收列還沒收清', 'action': '在下方收款列核對實收', 'href': '#finance-receipts'})
    if not summary['settled'] and not items:
        items.append({'text': '這張單目前沒有應收金額，所以不會標成已收清', 'action': '', 'href': ''})
    # 多收（T-509，使用者 2026-12-09：該寫退就寫退）：另列一行「應退 −$X」，收清與否（settled）的判斷不變。
    refund = None
    overpaid = summary['customer_overpaid']
    if overpaid > 0:
        dealer = order.source_type == order.SourceType.DEALER
        refund = {'text': f'多收，應退{"車行" if dealer else "客人"} −${overpaid:,.0f}', 'action': '', 'href': ''}
        if not dealer:
            refund.update(action='退還後到「交車與收尾款」勾「已退客人」',
                          href=order_step_url(order.pk, 'delivery', 'delivery-balance'))
    return {'settled': summary['settled'], 'items': items, 'refund': refund}


def payment_formset_for(order, data=None, files=None):
    return PaymentRecordFormSet(
        data, files, instance=order, prefix='payments',
        form_kwargs={'read_only': order.is_settled_closed},
    )


def finance_context(request, order):
    if not finance_allowed(request):
        return {}
    profile = OrderOperationsProfile.objects.filter(order=order).first()
    if profile is None:
        return {}
    operations_form = OrderOperationsForm(instance=profile, prefix='operations')
    for name in ('subsidy_amount', 'subsidy_applied_on'):
        operations_form.fields[name].disabled = True
    # 補助追蹤與車控贈品在各自步驟以獨立表單送出；auto_id 區隔避免同頁欄位 id 重複。
    subsidy_form = OrderOperationsForm(instance=profile, prefix='operations', section='subsidy', auto_id='ops_subsidy_%s')
    for name in ('subsidy_amount', 'subsidy_applied_on'):
        subsidy_form.fields[name].disabled = True
    old_vehicle_form = OrderOperationsForm(instance=profile, prefix='operations', section='old_vehicle', auto_id='ops_old_vehicle_%s')
    fulfillment_form = OrderOperationsForm(instance=profile, prefix='operations', section='fulfillment', auto_id='ops_fulfillment_%s')
    # 補助步驟（使用者 2026-10-22 T-81、T-82）：銀行與帳戶放在補助申請項目標題列、舊車報廢欄位併入汰舊卡，
    # 用 form 屬性歸回各自的營運空殼表單；沒有修改權限時直接停用（不在空殼表單的 fieldset 內）。
    finance_editable = can_edit_finance(request.user) and policy_for(request).route('order_operations', 'POST')
    for section_form, form_id in ((subsidy_form, 'ops-subsidy-form'), (old_vehicle_form, 'ops-old-vehicle-form')):
        for name, field in section_form.fields.items():
            if name == 'financial_revision':
                continue
            field.widget.attrs['form'] = form_id
            if not finance_editable:
                field.disabled = True
    summary = payment_summary(order)
    return {
        **payment_ledger_context(order, summary),
        **finance_overview_context(operations_form, profile, order),
        'workspace_finance': True,
        'workspace_finance_editable': finance_editable,
        'workspace_discount_editable': discount_editable(request),
        'profile': profile,
        'operations_form': operations_form,
        'operations_subsidy_form': subsidy_form,
        'operations_old_vehicle_form': old_vehicle_form,
        'operations_fulfillment_form': fulfillment_form,
        'payment_formset': payment_formset_for(order),
        'receipt_summary': summary,
        'manual_financial_fields': profile.manual_financial_fields or [],
        # 只給車控與電池合約區塊用；微電車沒有車控與電池合約（T-522）。
        'is_electric': order.needs_vehicle_control_contract,
        'discount_request_form': DiscountRequestForm(initial={'amount': order.discount_requested_amount or None}),
        'discount_decision_form': DiscountDecisionForm(initial={'decision': 'approve'}),
        'discount_note_form': DiscountNoteForm(initial={'discount_internal_note': order.discount_internal_note}),
    }


def finance_overview_context(form, profile, order):
    """收入／支出兩欄的分組、合計與車行結算；只呈現，不寫入。"""
    from sales.services.dealer_settlement import dealer_settlement
    from sales.services.finance_ledger import finance_ledger, finance_totals

    from sales.services.compulsory_gift import plate_fee_reference

    plate_variance = None
    calculated = order.registration_calculated_total
    if order.pk and SalesOrder.objects.filter(plate_fee_variance_q(), pk=order.pk).exists():
        # 送強制險時比較的系統金額是試算合計－強制險（T-309）；沒送時就是試算合計。
        reference = plate_fee_reference(order)
        plate_variance = {
            'calculated': reference,
            'actual': order.plate_insurance_fee,
            'difference': order.plate_insurance_fee - reference,
            'difference_abs': abs(order.plate_insurance_fee - reference),
            'confirmed': bool(
                order.registration_fee_variance_confirmed_at
                and order.registration_fee_variance_confirmed_calculated_total == calculated
                and order.registration_fee_variance_confirmed_actual_total == order.plate_insurance_fee
            ),
        }
    return {
        'finance_ledger': finance_ledger(form, profile),
        'finance_totals': finance_totals(profile),
        'dealer_settlement': dealer_settlement(order, profile),
        'plate_variance': plate_variance,
        'volume_bonus_estimate': unsettled_volume_bonus(order),
    }


def unsettled_volume_bonus(order):
    """還沒結算的台數獎金試算（T-203）：不計入淨利，只在淨利旁灰字提示。匯入單與非車行獎金單為 0。"""
    from django.db.models import Sum

    from sales.models import OrderVolumeBonus

    if not order.pk:
        return 0
    return OrderVolumeBonus.objects.filter(order=order, posted_at__isnull=True, amount__gt=0).aggregate(
        total=Sum("amount"))["total"] or 0


def discount_editable(request):
    """可調整內部折扣（含優惠備註）的人：財務編輯＋折扣核定權限。"""
    return can_edit_finance(request.user) and policy_for(request).route('order_discount_decide', 'POST')


def apply_inline_discount(request, order, form):
    """已授權人員在同頁直接核定，保留樂觀鎖與前後稽核。"""
    from django.core.exceptions import PermissionDenied
    from sales.models import OrderChange, OrderEvent
    from sales.services.operations_sync import sync_order_operations
    if not discount_editable(request):
        raise PermissionDenied
    if str(order.revision) != request.POST.get('_order_revision'):
        return save_error('訂單已更新，請重新載入再調整折扣。', status=409)
    if not order.is_editable:
        return save_error('此訂單狀態不可調整折扣（已交付、完成或進入取消流程）。')
    if not form.is_valid():
        return save_error('折扣未儲存，請修正欄位。', forms=(form,))
    from sales.services.order_discount import approve_discount_now
    before = order.approved_discount_amount
    approve_discount_now(order, amount=form.cleaned_data['amount'], reason='',
                         actor_name=request.user.get_username(), note='金額收支頁直接核定')
    order.save()
    sync_order_operations(order.pk, update_receivables=True)
    OrderChange.objects.create(order=order, actor_name=request.user.get_username(),
        reason=discount_summary(before, order.approved_discount_amount),
        changes={'approved_discount_amount': {'before': str(before), 'after': str(order.approved_discount_amount)}})
    OrderEvent.objects.create(order=order, actor_name=request.user.get_username(), event_type='discount_decided', description='在金額收支頁核定折扣，未變更分期撥款、成本與佣金。')
    return saved(request, order)


def save_discount_note(request, order, form):
    """T-257：內部折扣卡的優惠備註自動儲存；權限與折扣相同，只寫 discount_internal_note 並留修改紀錄。"""
    from django.core.exceptions import PermissionDenied
    from sales.models import OrderChange
    if not discount_editable(request):
        raise PermissionDenied
    if str(order.revision) != request.POST.get('_order_revision'):
        return save_error('訂單已更新，請重新載入再修改優惠備註。', status=409)
    if not order.is_editable:
        return save_error('此訂單狀態不可修改優惠備註（已交付、完成或進入取消流程）。')
    if not form.is_valid():
        return save_error('優惠備註未儲存，請修正欄位。', forms=(form,))
    before, after = order.discount_internal_note, form.cleaned_data['discount_internal_note']
    if before != after:
        order.discount_internal_note = after
        order.save(update_fields=['discount_internal_note', 'updated_at'])
        OrderChange.objects.create(order=order, actor_name=request.user.get_username(), reason='修改優惠備註（內部）',
                                   changes={'discount_internal_note': {'before': before, 'after': after}})
    return saved(request, order)


STALE_PAYMENT_ROWS_MESSAGE = "收款明細剛被系統更新（例如改了訂單來源或付款方式），這次輸入還沒存。請重新整理頁面後再輸入一次。"


def save_error(message, *, status=400, forms=()):
    errors = {}
    for form in forms:
        for name, values in form.errors.items():
            errors[form.add_prefix(name)] = [str(value) for value in values]
    return JsonResponse({'ok': False, 'error': message, 'errors': errors}, status=status)


def delivery_gate(request, order, summary=None, balance=None):
    """交車頁與自動儲存回應共用的交車判斷（使用者 2026-10-21 T-56）。

    尾款可在交車表單一併登記時（一般單、系統尾款列未收妥、仍有尾款、有交車權限），尾款不列為阻擋，
    送出時連同收款一起驗證。回傳 (是否在交車表單收尾款, 阻擋原因)。"""
    if order.is_delivered:
        return False, []
    summary = summary or payment_summary(order)
    if balance is None:
        balance = next((p for p in order.payment_records.all() if p.system_key == "balance"), None)
    collect = bool(
        order.source_type != order.SourceType.DEALER and balance is not None and not balance.confirmed
        and summary["delivery_due"] > 0 and can_collect_balance(request)
    )
    return collect, order.delivery_blockers(summary, ignore_balance=collect, include_prep=False,
                                            balance_hint=balance_hint(request))


def delivery_breakdown(order, summary, collect_balance):
    """交車頁的應收計算式：在交車表單收尾款時一定有；不收時（應收 0、已交車、沒有交車權限）也列出應收，含 0 元
    （使用者 2026-11-05 p15）。車行單的掛帳另由車行結算處理、已取消類訂單沒有交車，都不列。"""
    from sales.services.payment_summary import balance_breakdown
    if not collect_balance and (order.source_type == order.SourceType.DEALER or order.is_cancelled_sale):
        return None
    return balance_breakdown(order, summary)


def delivery_balance_payload(request, order, summary, collect_balance):
    """收款列自動儲存後，交車頁的應收計算式與金額跟著換新（使用者 2026-11-05 p10：加了分批匯款，應收卻只扣訂金）。"""
    breakdown = delivery_breakdown(order, summary, collect_balance)
    if breakdown is None:
        return {}
    context = {'order': order, 'balance_breakdown': breakdown,
               'overpaid_refund': overpaid_refund_context(request, order, breakdown, summary)}
    return {
        'delivery_due': str(breakdown['due']),
        # T-492：現金單多收應退的金額（只給尾款區顯示負數與「應退客人」用，delivery_due 的意義不變）。
        'delivery_overpaid': str(breakdown['overpaid']),
        'delivery_ledger_html': render_to_string('sales/_delivery_balance_ledger.html', context, request=request),
        'delivery_overview_html': render_to_string('sales/_delivery_due_overview.html', context, request=request),
    }


def overpaid_refund_context(request, order, breakdown, summary):
    """交車頁尾款區的「已退客人」（T-495，使用者 2026-12-09 選 A）：多收（T-492 的 overpaid）或已登記退還溢收時才顯示。

    沿用退還溢收（payment_overpayment_refund）的權限：訂單作業操作＋財務編輯；沒權限只看已退紀錄。取消類訂單由取消結算處理，不列。"""
    from sales.forms import OverpaymentRefundForm

    if breakdown is None or order.is_cancelled_sale or not (breakdown['overpaid'] or breakdown.get('refund_rows')):
        return None
    can_edit = bool(can_edit_finance(request.user)
                    and policy_for(request).route('payment_overpayment_refund', 'POST', kwargs={'pk': order.pk}))
    form = (OverpaymentRefundForm(order, summary, user=request.user, auto_id='overpaid_refund_%s')
            if can_edit and breakdown['overpaid'] else None)
    return {'form': form, 'rows': breakdown.get('refund_rows', []), 'can_edit': can_edit}


def can_collect_balance(request):
    """交車時收尾款看交車（訂單作業 work）權限，與交車按鈕同一權限（UAT U-03，使用者 2026-11-06 選 A）。"""
    return policy_for(request).route('delivery_complete', 'POST')


def balance_hint(request, *, reload=False):
    """尾款擋交車時告訴這個人能去哪裡處理：只寫他看得到的入口，看不到就說請誰處理。"""
    if not can_collect_balance(request):
        return "請有交車權限的人員（店長或業務）在「交車與收尾款」收款後再交車。"
    if reload:
        return "請重新整理頁面，在下方交車表單填實收金額。"
    if can_edit_finance(request.user):
        return "請在交車表單一併登記尾款，或到「收入與支出」確認收款。"
    return "請在交車表單一併登記尾款；已收過的款項請有財務權限的人員到「收入與支出」確認。"


def _vehicle_cost_card_html(request, order):
    """與訂單頁同一份 partial；用剛存好的收支資料重畫。"""
    profile = OrderOperationsProfile.objects.filter(order=order).first()
    return render_to_string('sales/_order_vehicle_cost_card.html', {
        'order': order, 'operations_profile': profile, **vehicle_cost_card_context(order, profile),
    }, request=request)


def _vehicle_cost_extras_html(request, order):
    """T-338：成本卡下方的黃色提示、收支「改回依規則計算」，與訂單頁同一份 partial、同一組判斷。"""
    profile = OrderOperationsProfile.objects.filter(order=order).first()
    context = {'order': order, 'operations_profile': profile, **vehicle_cost_card_context(order, profile)}
    return {
        'vehicle_cost_warning_html': render_to_string('sales/_order_vehicle_cost_warning.html', context, request=request),
        'vehicle_cost_reset_html': render_to_string('sales/_finance_vehicle_cost_reset.html', context, request=request),
    }


def reset_vehicle_cost(request, order):
    """T-338：收支「改回依規則計算」。權限與收支編輯相同；版本號過期就擋下，不覆寫別人剛存的收支。"""
    from django.core.exceptions import PermissionDenied
    from sales.models import OrderChange
    if not (can_edit_finance(request.user) and policy_for(request).route('order_operations', 'POST')):
        raise PermissionDenied
    profile = OrderOperationsProfile.objects.filter(order=order).first()
    if (str(order.revision) != request.POST.get('_order_revision') or profile is None
            or request.POST.get('operations-financial_revision') != profile.updated_at.isoformat()):
        return save_error('收支剛被更新，請重新載入後再改回依規則計算。', status=409)
    before = reset_vehicle_cost_to_rule(order, request.user.get_username())
    if before is None:
        return save_error('這筆車輛成本目前沒有可套用的成本規則，無法改回依規則計算。')
    profile.refresh_from_db()
    OrderChange.objects.create(order=order, actor_name=request.user.get_username(), reason='車輛成本改回依規則計算',
                               changes={'vehicle_cost': {'before': str(before), 'after': str(profile.vehicle_cost)}})
    return saved(request, order, extra={'message': f'已改回依規則計算，車輛成本 ${profile.vehicle_cost:,.0f}。'})


def saved(request, order, *, form=None, formsets=(), extra=None):
    """只回傳已保存資料；維持欄位 index，讓新增的明細可再次編輯。"""
    order.refresh_from_db()
    values = {}
    for formset in formsets:
        for row in formset.forms:
            if row.instance.pk and not row.cleaned_data.get('DELETE'):
                values[row.add_prefix('id')] = str(row.instance.pk)
    context = finance_context(request, order)
    profile = context.get('profile')
    def field_values(current):
        # 6 碼年月欄位回傳畫面上的 YYYYMM（T-121）：原本送回日期物件，存好後輸入框被換成「2012-02-01」。
        def shown(field):
            value = field.value()
            widget = field.field.widget
            return widget.format_value(value) if isinstance(widget, YearMonthDateInput) else value
        return {field.html_name: shown(field) for field in current
                if getattr(field.field.widget, 'input_type', '') not in ('file', 'password')}
    sync = {'subsidy': field_values(SubsidyDataForm(instance=order))}
    if policy_for(request).route('order_edit', kwargs={'pk': order.pk}) and can_edit_finance(request.user):
        sync['order'] = field_values(OrderEditForm(instance=order))
    if profile:
        sync['operations'] = field_values(context['operations_form'])
    payment_values = {}
    if profile:
        from sales.forms import PaymentRecordForm
        for payment in order.payment_records.filter(entry_type='receipt'):
            payment_values[str(payment.pk)] = field_values(PaymentRecordForm(instance=payment))
    summary = payment_summary(order)
    collect_balance, delivery_blockers = delivery_gate(request, order, summary)
    # 頁面載入時沒有尾款欄位（當時尾款已收妥）就不能在交車表單收尾款，畫面改用含尾款的判斷。
    strict_blockers = (order.delivery_blockers(summary, include_prep=False, balance_hint=balance_hint(request, reload=True))
                       if collect_balance else delivery_blockers)
    locked_payments = [str(pk) for pk in order.payment_records.filter(entry_type='receipt', confirmed=True).values_list('pk', flat=True)] if profile else []
    return JsonResponse({
        'ok': True, 'message': '已儲存，修改紀錄已保留。', 'revision': order.revision,
        'financial_revision': profile.updated_at.isoformat() if profile else None,
        'values': values,
        'sync': sync,
        'payment_values': payment_values,
        'locked_payments': locked_payments,
        'customer_balance_due': str(order.customer_balance_due) if profile else None,
        'customer_receivable_total': str(order.customer_receivable_total) if profile else None,
        'discount': {'before': str(order.pre_discount_total), 'amount': str(order.approved_discount_amount), 'after': str(order.discounted_total)},
        'delivery_ready': not delivery_blockers,
        'delivery_blocker': delivery_blockers[0] if delivery_blockers else '',
        'delivery_blockers': delivery_blockers,
        'delivery_collect_balance': collect_balance,
        'delivery_blockers_strict': strict_blockers,
        'receipt_summary': {key: str(value) for key, value in summary.items()},
        **delivery_balance_payload(request, order, summary, collect_balance),
        'summary_html': render_to_string('sales/_workspace_finance_summary.html', {**context, 'order': order}, request=request) if profile else '',
        # 收入與支出最上面的 ①成交與車行結算（使用者 2026-11-09 p7 從總覽拆出），一樣原地換新。
        'settlement_html': render_to_string('sales/_workspace_finance_settlement.html', {**context, 'order': order}, request=request) if profile else '',
        # 收入與支出的「領牌試算」卡：訂單頁改了強制險期間（T-333）等計費條件，試算明細與年期原地換新。
        'finance_registration_html': render_to_string('sales/_finance_registration.html', {'order': order, 'order_workspace': True, 'hide_variance_action': True}, request=request) if profile else '',
        'receipt_status_html': render_to_string('sales/_receipt_status.html', {'order': order, 'receipt_status': receipt_status(order, summary)}, request=request) if profile else '',
        'subsidy_summary_html': render_to_string('sales/_subsidy_agency_summary.html', {'order': order}, request=request) if profile else '',
        # 匯入單第一次存檔後，訂單編號下方的來源標記即時改為「Excel 匯入已修改」（services/order_origin.py）。
        'origin_html': {variant: render_to_string('sales/_order_origin.html', {'origin': origin, 'detail': variant == 'detail'})
                        for origin in (current_order_origin(order),) for variant in ('compact', 'detail')},
        # 頁首便條（T-175）：訂單頁改了備註，頁首跟著換新（order-hero-note.js）。
        'hero_note_html': render_to_string('sales/_order_hero_note.html', {'order': order}),
        # 領牌步驟的「車輛結算成本」卡（T-331）：收支改了成本，存好就換新金額、標籤與說明，不必重新整理。
        'vehicle_cost_card_html': _vehicle_cost_card_html(request, order),
        # 黃色提示與「改回依規則計算」（T-338）：同一機制原地換新。
        **_vehicle_cost_extras_html(request, order),
        **(extra or {}),
    })
