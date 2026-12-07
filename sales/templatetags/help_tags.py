"""使用說明文字標記：[[按鈕名稱]] → 畫面字樣，**重點** → 粗體；其餘一律跳脫。"""
import re

from django import template
from django.templatetags.static import static
from django.utils.html import escape
from django.utils.safestring import mark_safe

from sales.help.schema import SCREEN_DIR

register = template.Library()

UI = re.compile(r"\[\[(.+?)\]\]")
BOLD = re.compile(r"\*\*(.+?)\*\*")


@register.filter
def help_markup(value):
    text = escape(value or "")
    text = UI.sub(r'<span class="help-ui">\1</span>', text)
    text = BOLD.sub(r"<b>\1</b>", text)
    return mark_safe(text)


@register.simple_tag
def help_screen(figure):
    return static(f"{SCREEN_DIR}/{figure.src}")


@register.inclusion_tag("help/_page_tip.html", takes_context=True)
def help_page_tip(context):
    """功能頁頁首的「這頁做什麼、下一步去哪」（T-201 c）；只在 PAGE_TIPS 列的頁面出現。"""
    from sales.access.services import policy_for
    from sales.help import page_tip
    request = context.get("request")
    match = getattr(request, "resolver_match", None)
    return {"page_tip": page_tip(policy_for(request), match.url_name) if match else None}


@register.inclusion_tag("help/_tour.html", takes_context=True)
def help_tour(context):
    """首頁新手導覽（T-445）：只放在首頁。非 admin 沒看過才自動跑；?tour=1 由說明首頁「重新開始導覽」帶來。"""
    from django.urls import reverse
    from sales.access.services import policy_for
    from sales.help.tour import TOUR_KEY, should_autostart, tour_steps
    request = context.get("request")
    if not request or not request.user.is_authenticated:
        return {"tour": None}
    forced = request.GET.get("tour") == "1"
    if not forced and not should_autostart(request.user, policy_for(request)):
        return {"tour": None}
    steps = tour_steps(context)
    if not steps:
        return {"tour": None}
    return {"tour": {"key": TOUR_KEY, "steps": steps, "seenUrl": reverse("help_seen"), "forced": forced,
                     "csrf": str(context.get("csrf_token") or "")}}
