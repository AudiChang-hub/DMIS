"""共用空狀態（T-480）。全站「沒有資料」一律用這個標籤，不在模板裡直接寫 class="empty-state"。

用法（區塊標籤，內文是說明，可放變數與 site_text）：

    {% load empty_state %}
    {% emptystate "filtered" title="沒有符合條件的訂單" clear_url=clear_url colspan=9 %}
      找不到含「{{ q }}」的訂單。清除篩選就會看到全部訂單。
    {% endemptystate %}

情境（第一個參數）：
- "filtered"：篩選／搜尋後沒有結果。放大鏡、中性色；有 clear_url（換頁清除）或 clear_for（清空頁面上的搜尋框）時附清除按鈕。
- "none"：真的還沒有資料，或都處理完了（配 icon="check"）。action_url 附下一步按鈕，有沒有權限由呼叫的模板判斷。
參數：
- title（必填）、icon（inbox／search／check／lock／chart／doc／car／plus）、size（""／"small"）
- heading：標題層級 2～4；有 colspan（表格內）時預設 0，改用 <p>
- clear_url／clear_for／clear_label、action_url／action_label／action_style
- colspan：包成 <tr><td colspan>（不帶 class，樣式用 td:has(> [data-empty-state])）
- live：內容會被局部更新或 JS 換掉時加 role="status"
- hidden、hook（輸出 data-<hook>，給既有 JS 找）、extra_class、template（輸出成 <template>，給 empty-state.js 複製）
"""
import re
from urllib.parse import urlencode

from django import template
from django.template.base import token_kwargs
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe

register = template.Library()

KINDS = {"filtered", "none"}
ICONS = {"inbox", "search", "check", "lock", "chart", "doc", "car", "plus"}
DEFAULT_ICON = {"filtered": "search", "none": "inbox"}
PARAMS = {"title", "icon", "size", "heading", "clear_url", "clear_for", "clear_label", "action_url", "action_label",
          "action_style", "colspan", "live", "hidden", "hook", "extra_class", "template"}
HOOK = re.compile(r"^[a-z][a-z0-9-]*$")


class EmptyStateNode(template.Node):
    def __init__(self, kind, kwargs, nodelist):
        self.kind, self.kwargs, self.nodelist = kind, kwargs, nodelist

    def render(self, context):
        kind = self.kind.resolve(context)
        if kind not in KINDS:
            raise template.TemplateSyntaxError(f"emptystate 不認得的情境：{kind}")
        values = {key: value.resolve(context) for key, value in self.kwargs.items()}
        if not values.get("title"):
            raise template.TemplateSyntaxError("emptystate 一定要有 title")
        icon = values.get("icon") or DEFAULT_ICON[kind]
        if icon not in ICONS:
            raise template.TemplateSyntaxError(f"emptystate 不認得的圖示：{icon}")
        hook = values.get("hook") or ""
        if hook and not HOOK.match(hook):
            raise template.TemplateSyntaxError(f"emptystate 的 hook 只能是小寫英數與連字號：{hook}")
        heading = int(values["heading"]) if "heading" in values else (0 if values.get("colspan") else 3)
        if heading not in {0, 2, 3, 4}:
            raise template.TemplateSyntaxError(f"emptystate 的 heading 只能是 0、2、3、4：{heading}")
        body = self.nodelist.render(context).strip()
        return render_to_string("sales/_empty_state.html", {
            **values,
            "kind": kind,
            "icon": icon,
            "hook": hook,
            "heading": heading,
            "text": mark_safe(body),  # 內文由 nodelist 輸出，變數已依自動跳脫處理
            "clear_label": values.get("clear_label") or "清除篩選",
            "action_style": values.get("action_style") or "secondary",
        })


@register.tag("emptystate")
def do_emptystate(parser, token):
    bits = token.split_contents()
    if len(bits) < 2:
        raise template.TemplateSyntaxError('emptystate 要先寫情境，例如 {% emptystate "filtered" title="…" %}')
    kind = parser.compile_filter(bits[1])
    remaining = bits[2:]
    kwargs = token_kwargs(remaining, parser)
    if remaining:
        raise template.TemplateSyntaxError(f"emptystate 參數格式不對：{' '.join(remaining)}")
    unknown = set(kwargs) - PARAMS
    if unknown:
        raise template.TemplateSyntaxError(f"emptystate 不認得的參數：{'、'.join(sorted(unknown))}")
    nodelist = parser.parse(("endemptystate",))
    parser.delete_first_token()
    return EmptyStateNode(kind, kwargs, nodelist)


# 列表頁判斷「篩選後沒結果」與組「清除篩選」網址用。keep：頁籤這類不算篩選、清除時要保留的參數（例如 "status" "tab" "scope"）；
# 分頁與排序一律不算篩選，清除時也拿掉。
NOT_FILTERS = {"page", "sort", "per_page"}


@register.simple_tag(takes_context=True)
def has_filters(context, *keep):
    """目前網址有沒有搜尋或篩選條件（keep 與分頁、排序不算）。用法：{% has_filters "status" as filtered %}"""
    request = context.get("request")
    if request is None:
        return False
    skip = NOT_FILTERS | set(keep)
    return any(value.strip() for key, values in request.GET.lists() if key not in skip for value in values)


@register.simple_tag(takes_context=True)
def clear_filters_url(context, *keep):
    """同一頁、只留下 keep 參數的網址（清除搜尋與篩選）。用法：{% clear_filters_url "status" as clear_url %}"""
    request = context["request"]
    params = [(key, value) for key in keep for value in request.GET.getlist(key) if value]
    return request.path + ("?" + urlencode(params) if params else "")


@register.filter
def paren(value):
    """有值時包成全形括號（標題後綴用，例如「（SUZUKI）」），沒有值時回空字串。"""
    return f"（{value}）" if value else ""
