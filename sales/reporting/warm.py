"""報表中心預熱（T-374，T-371 方案 B）：3 個常用頁的預設篩選先算好放進快取。

- 常用頁：總車輛銷售、電動車銷售統計、油車銷售統計（依讀者頁標題對應，找不到的略過）。
- 預熱內容：圖卡結果、明細（第 1 頁）、圖卡區 HTML（以 admin 的權限渲染；其他權限的使用者第一次開仍要渲染片段，
  但圖卡與明細可以直接用）。
- 觸發：報表發布、分類規則發布、每天第一次開報表中心、資料指紋改變後第一次開報表中心。
- 只用既有的背景機制：排進既有的 django-rq「search」佇列（search-worker 處理），沒有新增容器、排程或服務。
  沒有設定 Redis（本機、測試）時不排，快取在各自的程序裡，預熱沒有意義。
"""
import logging

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.http import HttpRequest, QueryDict
from django.utils import timezone

logger = logging.getLogger(__name__)

COMMON_TITLES = ("總車輛銷售", "電動車銷售統計", "油車銷售統計")
QUEUE = "search"
MARKER_SECONDS = 2 * 86400


def common_reports():
    from .models import ReportDefinition
    from .views import reader_title
    found = {}
    for report in ReportDefinition.objects.filter(published__isnull=False).order_by("pk"):
        found.setdefault(reader_title(report.published), report)
    return [found[title] for title in COMMON_TITLES if title in found]


def _reader_request(user):
    request = HttpRequest()
    request.method = "GET"
    request.GET = QueryDict("")
    request.user = user
    return request


def warm_report(report, user):
    from .cache import page_scope
    from .views import reader_data, reader_form, reader_grid
    request = _reader_request(user)
    with page_scope():
        form = reader_form(request, report)
        _, per_model, items, _, error = reader_data(request, report, form)
        if user.is_authenticated:
            reader_grid(request, report, form, items, per_model, error)


def warm_common_reports():
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import AnonymousUser
    admin = get_user_model().objects.filter(username="admin", is_superuser=True, is_active=True).first() or AnonymousUser()
    for report in common_reports():
        try:
            warm_report(report, admin)
        except Exception:
            logger.exception("報表預熱失敗", extra={"report_id": report.pk})


def schedule_warm():
    """交易提交後排入既有背景佇列；佇列不可用時略過（只是少了預熱，讀者頁照常計算）。"""
    if not settings.REDIS_URL:
        return

    def enqueue():
        try:
            import django_rq
            from sales.jobs import run_report_warm_job
            django_rq.get_queue(QUEUE).enqueue(run_report_warm_job, job_timeout=300, result_ttl=300, failure_ttl=86400)
        except Exception:
            logger.exception("報表預熱無法排入背景佇列，略過")

    transaction.on_commit(enqueue)


def note_page_view():
    """讀者頁每次載入時呼叫：今天第一次、或資料指紋和上次不同時排一次預熱（同一指紋同一天只排一次）。"""
    if not settings.REDIS_URL:
        return
    from config.app_version import get_app_version
    from .cache import current_version
    try:
        version = current_version("cards")
        if version and cache.add(f"report-warm:{get_app_version()}:{timezone.localdate()}:{version}", 1, MARKER_SECONDS):
            schedule_warm()
    except Exception:
        logger.exception("報表預熱判斷失敗，略過")
