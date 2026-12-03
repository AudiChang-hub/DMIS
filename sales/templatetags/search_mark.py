"""T-402 B-09：全部訂單結果列上已顯示的欄位符合搜尋時，標出符合的字並寫「符合：欄位」。

只有 views.order_list 搜尋時才會在訂單上放 search_row_hits／search_mark_terms；沒有時原樣輸出文字。
"""
from django import template
from django.utils.html import format_html

from sales.services.order_search import mark_span

register = template.Library()


@register.simple_tag
def search_hit(order, value, label, note=""):
    """value：畫面上顯示的文字；label：搜尋符合清單的欄位標籤；note：小字要寫的欄位名稱（空白＝不寫）。"""
    text = "" if value is None else str(value)
    hits = getattr(order, "search_row_hits", None)
    if not text or not hits or label not in hits:
        return text
    span = mark_span(text, getattr(order, "search_mark_terms", []))
    if span is None:
        return text
    start, end = span
    marked = format_html("{}<mark>{}</mark>{}", text[:start], text[start:end], text[end:])
    if not note:
        return marked
    return format_html('{}<span class="search-hit-note">符合：{}</span>', marked, note)
