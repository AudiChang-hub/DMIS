"""營運總表側邊明細（T-363）：把卡片上「完整頁」的網址換成對應的側邊明細片段網址。

用法：`<a href="{{ url }}"{% drawer_attrs url "標題" show="profit" %}>`。href 照舊是完整頁（沒有 JavaScript、
Ctrl／⌘ 點擊都照常換頁）；對得到側邊明細的才輸出 data-drawer-open／data-drawer-title，對不到的（例如對帳頁，
T-363 使用者定為例外）什麼都不輸出，點了照常換頁。
"""
from urllib.parse import parse_qsl, urlencode, urlsplit

from django import template
from django.urls import Resolver404, resolve, reverse
from django.utils.html import format_html

register = template.Library()

# 完整頁 url name → (側邊明細 url name, 額外參數)
DRAWER_ROUTES = {
    "order_list": ("ops_drawer_orders", {}),
    "inventory_list": ("ops_drawer_inventory", {}),
    "inventory_shortage": ("ops_drawer_inventory", {"view": "shortage"}),
    "dealer_payout_list": ("ops_drawer_payouts", {}),
    "operations_dealer_credit": ("ops_drawer_dealer_credit", {}),
    "incentive_rule_list": ("ops_drawer_campaigns", {}),
    "dealer_volume_bonus_list": ("ops_drawer_volume_bonus", {}),
}


def drawer_url(url, **extra):
    """完整頁網址 → 側邊明細網址（保留原本的查詢條件）；對不到回空字串。"""
    if not url:
        return ""
    parts = urlsplit(str(url))
    try:
        match = resolve(parts.path)
    except Resolver404:
        return ""
    route = DRAWER_ROUTES.get(match.url_name)
    if not route:
        return ""
    name, fixed = route
    params = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
              if key not in fixed and key not in extra]
    params += list(fixed.items()) + [(key, value) for key, value in extra.items() if value not in (None, "")]
    query = urlencode(params)
    return f"{reverse(name)}{'?' + query if query else ''}"


@register.filter(name="drawer_url")
def drawer_url_filter(url):
    """模板判斷用：這個完整頁有沒有側邊明細（對帳頁沒有，T-363 例外，標「整頁 ↗」）。"""
    return drawer_url(url)


@register.simple_tag
def drawer_attrs(url, title="", eyebrow="", **extra):
    target = drawer_url(url, **extra)
    if not target:
        return ""
    if eyebrow:
        return format_html(' data-drawer-open="{}" data-drawer-title="{}" data-drawer-eyebrow="{}" aria-haspopup="dialog"',
                           target, title, eyebrow)
    return format_html(' data-drawer-open="{}" data-drawer-title="{}" aria-haspopup="dialog"', target, title)
