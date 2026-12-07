"""新版使用說明頁（T-197）。舊版 /help/ 仍由 sales.views.user_guide 提供，全部文章完成後再切換。"""
import re

from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from django.views.decorators.http import require_POST

from config.release_notes import CURRENT_VERSION
from sales.access.services import policy_for
from sales.models import HelpSeen
from sales.services.audience_content import release_context

from . import article_for_legacy_topic, grouped, search_index, start_stops, tips_for, visible_article, visible_articles
from .articles import GROUPS, START_HERE
from .tasks import visible_tasks
from .tour import SEEN_KEYS


def _open_url(route):
    try:
        return reverse(route) if route else ""
    except NoReverseMatch:
        return ""


@login_required
def help_home(request):
    policy = policy_for(request)
    topic = request.GET.get("topic", "")
    if topic:
        # 舊連結 /help/?topic=…：轉到改寫後的文章；看不到或對不到就留在說明首頁。
        article = article_for_legacy_topic(policy, topic)
        if article:
            return redirect("help_article", slug=article.slug)
        return redirect("user_guide")
    articles = visible_articles(policy)
    tasks, admin_tasks = visible_tasks(policy, {article.slug: article.title for article in articles})
    return render(request, "help/home.html", {
        "tasks": tasks,
        "admin_tasks": admin_tasks,
        "news": recent_features(policy),
        "groups": grouped(articles),
        "index": search_index(articles),
        "tips": tips_for(policy),
        "release_version": CURRENT_VERSION,
        "start_visible": any(item["article"] for item in start_stops(policy)),
        "tour_available": policy.route("dashboard"),
    })


def recent_features(policy, limit=3):
    """說明首頁「最近的新功能」（T-445）：沿用版本歷程的受眾過濾，只列這個人看得到的「新增」，每則取第一句。"""
    news = []
    for entry in release_context(policy)["release_history"]:
        for group in entry["changes"]:
            if group["kind"] != "新增":
                continue
            for item in group["items"]:
                news.append({"version": entry["version"], "date": entry["date"], "text": _first_sentence(item)})
        if len(news) >= limit:
            break
    return news[:limit]


def _first_sentence(text):
    head = re.split(r"(?<=。)|[；：]", text, maxsplit=1)[0].strip()
    return head if head.endswith("。") else head + "。"


@login_required
@require_POST
def help_seen(request):
    """記下「看過」（T-445）：只寫目前登入者自己的紀錄；key 必須是程式裡有的導覽，重複送出不出錯。"""
    key = request.POST.get("key", "")
    if key not in SEEN_KEYS:
        return HttpResponseBadRequest("未知的說明項目。")
    try:
        HelpSeen.objects.get_or_create(user=request.user, key=key)
    except IntegrityError:  # 兩個分頁同時送出：另一筆已經寫進去了
        pass
    return JsonResponse({"ok": True, "key": key})


@login_required
def help_legacy(request):
    """舊版說明（/help/legacy/）已由新文章取代：書籤與舊連結轉到對應文章或說明首頁。"""
    article = article_for_legacy_topic(policy_for(request), request.GET.get("topic", ""))
    return redirect("help_article", slug=article.slug) if article else redirect("user_guide")


@login_required
def help_start(request):
    policy = policy_for(request)
    stops = start_stops(policy)
    for item in stops:
        item["open_url"] = _open_url(item["stop"].open_route)
    return render(request, "help/start.html", {"stops": stops})


@login_required
def help_article(request, slug):
    policy = policy_for(request)
    article = visible_article(policy, slug)
    if article is None:
        raise Http404("找不到這篇說明。")
    group = next(group for group in GROUPS if group.key == article.group)
    siblings = [item for item in visible_articles(policy) if item.group == article.group]
    related = [item for item in (visible_article(policy, slug) for slug in article.related) if item]
    next_article = visible_article(policy, article.next_slug) if article.next_slug else None
    in_start = [stop.article for stop in START_HERE]
    return render(request, "help/article.html", {
        "article": article, "group": group, "siblings": siblings, "related": related,
        "next_article": next_article, "open_url": _open_url(article.open_route),
        "start_number": in_start.index(article.slug) + 1 if article.slug in in_start else None,
    })
