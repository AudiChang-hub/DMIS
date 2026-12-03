"""訂單列表唯讀排序；欄位白名單與既有財務公式。"""
from django.db.models import Case, CharField, DecimalField, F, Func, Q, Value, When
from django.db.models.functions import Coalesce, NullIf

from sales.models import OrderOperationsProfile, SalesOrder


COLUMNS = (
    ('established_on', '訂單成立日期'), ('registration_date', '領牌日期'), ('plate', '車號'),
    ('owner_name', '姓名'), ('number', '訂單編號'), ('machine', '機種'), ('color', '顏色'),
    ('source', '車行／平台'), ('status', '狀態'), ('stage_age', '停留天數'), ('note', '備註'), ('profit', '淨利'),
)
FIELDS = dict(owner_name='owner_name', number='number', machine='_sort_machine',
              color='color__name', registration_date='registration_date',
              established_on='established_on', plate='final_plate_number',
              profit='_sort_profit', source='_sort_source', status='_sort_status', note='note',
              stage_age='_sort_stage_start')
# T-399 C-11：停留天數＝今天－起算日，天數由少到多就是起算日由新到舊，所以排序方向和起算日相反。
REVERSED_KEYS = ('stage_age',)


# 沒指定排序時的預設（T-204，使用者 2026-11-17）：先依領牌日期新→舊
# （未領牌排最前，同使用者點選的規則），再依訂單成立日期新→舊。
# T-387（使用者 2026-12-02）：全部訂單五個頁籤（含全部、已取消）都用這個預設；其他頁籤值維持訂單版本日期。
# 營運總表側邊明細不走這裡，固定用訂單版本日期（ops_drawer_views.ops_drawer_orders）。
DATE_DEFAULT_TABS = ('all', 'open', 'delivered', 'closed', 'cancelled')
DATE_DEFAULT_TOKENS = ('-registration_date', '-established_on')


def default_sort(tab):
    """回傳 (排序 tokens, 提示文字)；tokens 只用來排序，不寫進網址與排序標籤。"""
    if tab in DATE_DEFAULT_TABS:
        return list(DATE_DEFAULT_TOKENS), '領牌日期由新到舊 → 訂單成立日期由新到舊'
    return [], '訂單版本日期由新到舊'


def parse_sort(raw):
    result, seen = [], set()
    for token in raw[:500].split(','):
        key = token.lstrip('-')
        if token not in (key, '-' + key) or key not in FIELDS or key in seen:
            continue
        seen.add(key)
        result.append(token)
    return result


def sort_orders(orders, tokens):
    if not tokens:
        return orders.order_by('-order_date', '-created_at', '-pk')
    keys = {token.lstrip('-') for token in tokens}
    annotations = {}
    if 'machine' in keys:
        annotations['_sort_machine'] = Coalesce(NullIf('vehicle_model__family__name', Value('')), 'vehicle_model__name')
    if 'source' in keys:
        annotations['_sort_source'] = Case(
            When(Q(source_type='store') & (Q(source__isnull=True) | Q(source__name__in=['', '本店'])), then=Value('馭盛')),
            default=Coalesce(NullIf('source__name', Value('')), Case(
                *[When(source_type=value, then=Value(label)) for value, label in SalesOrder.SourceType.choices], output_field=CharField())))
    if 'status' in keys:
        annotations['_sort_status'] = Case(*[When(status=value, then=Value(label)) for value, label in SalesOrder.Status.choices], output_field=CharField())
    if 'profit' in keys:
        money = DecimalField(max_digits=20, decimal_places=4)
        def amount(field):
            return Coalesce(F('operations__' + field), Value(0), output_field=money)
        # 平坦加總避免舊版 SQLite 對數十層括號的 parser stack 限制。
        profit = Func(amount('actual_disbursement'), -amount('vehicle_cost'),
                      *[-amount(f) for f in OrderOperationsProfile.EXPENSE_FIELDS],
                      *[amount(f) for f in (*OrderOperationsProfile.INCOME_FIELDS, *OrderOperationsProfile.INCENTIVE_FIELDS)],
                      template='(%(expressions)s)', arg_joiner=' + ', output_field=money)
        annotations['_sort_profit'] = Case(
            When(status__in=['cancelled', 'cancel_refund_pending', 'exception_closed'], then=Value(None)),
            When(operations__isnull=False, then=profit), output_field=money)
    if 'stage_age' in keys:
        from sales.services.order_list_stage import stage_start_expression
        annotations['_sort_stage_start'] = stage_start_expression()
    orders = orders.annotate(**annotations)
    ordering = []
    for token in tokens:
        key = token.lstrip('-')
        field = F(FIELDS[key])
        if key in REVERSED_KEYS:
            # 沒有停留天數（不在待配車、待領牌、待交付）的單兩個方向都排最後。
            ordering.append(field.asc(nulls_last=True) if token.startswith('-') else field.desc(nulls_last=True))
        elif token.startswith('-'):
            # 未領牌視為日期遞減的最前端；不改變其他欄位的空值規則。
            ordering.append(field.desc(nulls_first=True) if key == 'registration_date' else field.desc(nulls_last=True))
        else:
            ordering.append(field.asc(nulls_last=True))
    return orders.order_by(*ordering, '-pk')


def sort_context(params, tokens, *, profit_unlocked=True):
    columns = []
    def url_for(values):
        query = params.copy()
        query.pop('page', None)
        query['sort'] = ','.join(values)
        return '?' + query.urlencode()
    active = {token.lstrip('-'): (i + 1, token.startswith('-')) for i, token in enumerate(tokens)}
    for key, label in COLUMNS:
        rank, descending = active.get(key, (None, False))
        query = params.copy()
        query.pop('page', None)
        next_token = key if descending else '-' + key if rank else key
        next_tokens = [next_token if token.lstrip('-') == key else token for token in tokens] if rank else [*tokens, key]
        query['sort'] = ','.join(next_tokens)
        directions = (('舊→新', '新→舊') if key in ('registration_date', 'established_on') else ('小→大', '大→小') if key == 'profit'
                      else ('少→多', '多→少') if key == 'stage_age' else ('正序', '反序'))
        position = (rank or 1) - 1
        before, after = list(tokens), list(tokens)
        if rank and position > 0:
            before[position-1], before[position] = before[position], before[position-1]
        if rank and position < len(tokens)-1:
            after[position+1], after[position] = after[position], after[position+1]
        columns.append({'key':key, 'label':label, 'locked': key == 'profit' and not profit_unlocked, 'rank':rank, 'direction':'▼' if descending else '▲',
                        'direction_label': directions[int(descending)],
                        'remove_url': url_for([t for t in tokens if t.lstrip('-') != key]),
                        'up_url': url_for(before) if rank and position > 0 else '',
                        'down_url': url_for(after) if rank and position < len(tokens)-1 else '',
                        'aria_sort':('descending' if descending else 'ascending') if rank == 1 else 'none', 'url':'?' + query.urlencode()})
    return {'sort_value':','.join(tokens), 'sort_columns':columns,
            'sort_number_column':next(column for column in columns if column['key'] == 'number'),
            # T-265：電腦版表格沒有獨立的顏色欄，顏色排序掛在機種表頭下方，同訂單編號排序的做法。
            'sort_color_column':next(column for column in columns if column['key'] == 'color'),
            # T-399 C-11：停留天數不獨立成欄，排序掛在狀態表頭下方。
            'sort_stage_column':next(column for column in columns if column['key'] == 'stage_age'),
            'sort_active':sorted((column for column in columns if column['rank']), key=lambda column:column['rank'])}
