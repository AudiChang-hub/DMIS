"""T-374：報表中心快取改良（T-371 方案 B，使用者 2026-12-01 選「先 A 再 B」）。

鎖住：
- 第一次計算就存入快取：同一組條件第二次載入不再算圖卡、不再查明細、不再渲染圖卡區。
- 存入時用「計算前」量到的資料指紋：計算途中資料被改，下一次一定重算，不會把舊結果存在新指紋底下。
- 資料改了、分類規則改了：圖卡、明細、圖卡區 HTML 都失效，畫面與不用快取時完全相同。
- 圖卡區片段依使用者權限分開：admin 先載入留下的片段，不會讓只有檢視權的使用者看到編輯／匯出按鈕。
- 預熱：3 個常用頁的預設篩選先算好；報表發布、分類規則發布、每天第一次與資料指紋改變後排入既有背景佇列。
"""
import re
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sales.access.models import ReportAccessGrant, UserAccessState
from sales.models import (
    LegacyImportBatch, LegacyImportRow, LegacySalesSnapshot, ReportClassification, ReportDefinition, SalesOrder, SiteTextOverride,
)
from sales.reporting import cache as report_cache
from sales.reporting import views as report_views
from sales.reporting import warm as report_warm
from sales.reporting.classification import apply_change, impact, preview_token
from sales.reporting.engine import validate_config
from sales.reporting.source_templates import ALL_TEMPLATES
from sales.tests import test_reporting as fixtures

NO_CACHE = override_settings(REPORT_CARD_CACHE_SECONDS=0)
VOLATILE = re.compile(r'name="csrfmiddlewaretoken" value="[^"]+"|\d{1,2}:\d{2}:\d{2}')
COMMON = ("total", "electric", "gasoline")


class ReportPageCacheT374Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.ReportingTests.setUpTestData.__func__(cls)
        batch = LegacyImportBatch.objects.create(import_type="operations", source_file="t374.xlsx", original_filename="t374.xlsx",
                                                 file_sha256="e" * 64, file_size=0, uploaded_by="tester")
        for index, (order, number) in enumerate(zip(SalesOrder.objects.order_by("pk"), ["UQ125DA", "DS250M4", "EV060L"])):
            row = LegacyImportRow.objects.create(batch=batch, sheet_name="銷售", source_row=index + 1, fingerprint=(f"t374{index}" * 13)[:64],
                                                 action="create", mapped_data={"model_number": number})
            LegacySalesSnapshot.objects.create(order=order, import_row=row)
        cls.templates = {}
        for name, factory in ALL_TEMPLATES.items():
            config = validate_config(factory())
            cls.templates[name] = ReportDefinition.objects.create(draft=config, published=config, version=1)
        cls.viewer = get_user_model().objects.create_user("t374-viewer", password="Test-Only-123")
        UserAccessState.objects.create(user=cls.viewer, configured=True)
        ReportAccessGrant.objects.create(user=cls.viewer, report=cls.templates["total"], view=True)

    def setUp(self):
        cache.clear()
        self.client.force_login(self.admin)

    def page(self, report, params=None):
        response = self.client.get(reverse("report_display", args=[report.pk]), params or {})
        self.assertEqual(response.status_code, 200)
        return response

    def fresh(self, report, params=None):
        with NO_CACHE:
            return self.page(report, params)

    @staticmethod
    def html(response):
        return VOLATILE.sub("", response.content.decode())

    def counted(self, report, params=None):
        """載入一次並回傳（圖卡計算、明細查詢、圖卡區渲染）各執行幾次。"""
        with mock.patch.object(report_views, "_results", wraps=report_views._results) as cards, \
                mock.patch.object(report_views, "record_context", wraps=report_views.record_context) as records, \
                mock.patch.object(report_views, "_render_grid", wraps=report_views._render_grid) as grid:
            response = self.page(report, params)
        return response, (cards.call_count, records.call_count, grid.call_count)

    def assert_matches_fresh(self, report, params=None):
        cached = self.page(report, params)
        expected = self.fresh(report, params)
        self.assertEqual(cached.context["results"], expected.context["results"])
        self.assertEqual(self.html(cached), self.html(expected))
        return cached

    def test_first_computation_is_stored(self):
        for name in COMMON:
            with self.subTest(report=name):
                report = self.templates[name]
                _, first = self.counted(report)
                self.assertEqual(first, (1, 1, 1), "第一次載入要算圖卡、查明細、渲染圖卡區")
                second, again = self.counted(report)
                self.assertEqual(again, (0, 0, 0), "第一次算完就存入，第二次直接讀快取")
                self.assertEqual(self.html(second), self.html(self.fresh(report)))

    def test_records_page_and_filters_have_their_own_entries(self):
        report = self.templates["total"]
        self.counted(report)
        _, counts = self.counted(report, {"records_page": "2"})
        self.assertEqual(counts, (0, 1, 0), "換明細頁只重查明細；圖卡與圖卡區不受明細頁數影響")
        narrowed = {"start": "2026-09-01", "end": "2026-09-30"}
        _, counts = self.counted(report, narrowed)
        self.assertEqual(counts, (1, 1, 1), "篩選不同就是另一組快取")
        self.assert_matches_fresh(report, narrowed)

    def test_change_during_computation_is_not_stored_under_new_fingerprint(self):
        report = self.templates["total"]
        first = SalesOrder.objects.order_by("pk").first()
        real = report_views._results

        def change_then_compute(*args, **kwargs):
            items = real(*args, **kwargs)
            SalesOrder.objects.filter(pk=first.pk).update(status="cancelled")  # 算完、存入前資料被改
            return items

        with mock.patch.object(report_views, "_results", side_effect=change_then_compute):
            stale = self.page(report).context["results"]
        _, counts = self.counted(report)
        self.assertEqual(counts[0], 1, "存入的指紋是計算前量的，資料改了下一次必須重算")
        current = self.assert_matches_fresh(report).context["results"]
        self.assertNotEqual(current, stale)

    def test_data_change_invalidates_cards_records_and_grid(self):
        report = self.templates["total"]
        before = self.page(report)
        first = SalesOrder.objects.order_by("pk").first()
        SalesOrder.objects.filter(pk=first.pk).update(registration_date=date(2026, 6, 1))  # 不發訊號、不更新 updated_at
        _, counts = self.counted(report)
        self.assertEqual(counts, (1, 1, 1))
        after = self.assert_matches_fresh(report)
        self.assertNotEqual(self.html(after), self.html(before))

    def test_classification_publish_invalidates(self):
        report = self.templates["total"]
        self.page(report)
        state = ReportClassification.objects.get(pk=1)
        category = next(c for c in state.published["categories"] if c["name"] == "速克達")
        apply_change(state.version, "category", {**category, "name": "T374速克達"}, self.admin)
        state = ReportClassification.objects.get(pk=1)
        apply_change(state.version, "publish", {"token": preview_token(state, self.admin, impact(state.published, state.draft))}, self.admin)
        _, counts = self.counted(report)
        self.assertEqual(counts[0], 1)
        after = self.assert_matches_fresh(report)
        self.assertContains(after, "T374速克達")

    def test_site_text_override_invalidates_grid(self):
        report = self.templates["total"]
        self.page(report)
        SiteTextOverride.objects.create(key="result.de570f7a62b7", text="T374 自訂說明")
        _, counts = self.counted(report)
        self.assertEqual(counts[2], 1, "圖卡區用到的說明文字改了要重新渲染")
        self.assert_matches_fresh(report)

    def test_grid_fragment_is_per_permission(self):
        report = self.templates["total"]
        admin_page = self.page(report)
        self.assertContains(admin_page, "data-report-edit-link")
        self.assertContains(admin_page, "匯出 CSV")
        self.client.force_login(self.viewer)
        viewer_page, counts = self.counted(report)
        self.assertEqual(counts[0], 0, "圖卡結果不分使用者，可以共用")
        self.assertEqual(counts[2], 1, "權限不同，圖卡區片段不能共用")
        self.assertNotContains(viewer_page, "data-report-edit-link")
        self.assertNotContains(viewer_page, "匯出 CSV")
        self.assertNotContains(viewer_page, reverse("report_export", args=[report.pk, 0]))
        self.assertEqual(self.html(viewer_page), self.html(self.fresh(report)))
        _, counts = self.counted(report)
        self.assertEqual(counts, (0, 0, 0), "同一權限第二次直接讀快取")
        self.client.force_login(self.admin)
        again, counts = self.counted(report)
        self.assertEqual(counts[2], 0)
        self.assertContains(again, "匯出 CSV")

    def test_every_access_check_in_grid_templates_is_in_the_key(self):
        from pathlib import Path
        from django.conf import settings
        root = Path(settings.BASE_DIR) / "templates" / "sales" / "reporting"
        pending, seen, routes = ["_report_grid.html"], set(), set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            seen.add(name)
            text = (root / name).read_text(encoding="utf-8")
            routes.update(re.findall(r"\{% (?:if_access|can_access) '(\w+)'", text))
            pending.extend(re.findall(r"\{% include 'sales/reporting/([\w.]+)'", text))
        self.assertIn("result.html", seen)
        self.assertLessEqual(routes, set(report_views.GRID_ACCESS_ROUTES), "圖卡區新增的權限判斷要列入片段快取的 key")

    def test_grant_change_switches_fragment(self):
        report = self.templates["total"]
        self.client.force_login(self.viewer)
        self.assertNotContains(self.page(report), "匯出 CSV")
        ReportAccessGrant.objects.filter(user=self.viewer, report=report).update(export=True)
        self.assertContains(self.page(report), "匯出 CSV")
        ReportAccessGrant.objects.filter(user=self.viewer, report=report).update(export=False)
        self.assertNotContains(self.page(report), "匯出 CSV")

    def test_date_and_version_are_part_of_every_key(self):
        report = self.templates["total"]
        self.page(report)
        with mock.patch("sales.reporting.cache.timezone.localdate", return_value=timezone.localdate() + timedelta(days=1)):
            _, counts = self.counted(report)
        self.assertEqual(counts, (1, 1, 1))
        with mock.patch("config.app_version.get_app_version", return_value="t374-other-build"):
            _, counts = self.counted(report)
        self.assertEqual(counts, (1, 1, 1))

    def test_without_report_id_computes_directly(self):
        # 設計器預覽、指令等沒有 report_id 的呼叫不走快取
        self.assertEqual(report_cache.cached_fragment(None, ["x"], lambda: "a"), "a")
        self.assertEqual(report_cache.cached_fragment(None, ["x"], lambda: "b"), "b")
        self.assertEqual(report_cache.cached_records(None, {}, {}, 1, lambda: {"n": 1}), {"n": 1})
        self.assertEqual(report_cache.cached_records(None, {}, {}, 1, lambda: {"n": 2}), {"n": 2})

    def test_cache_failure_still_renders(self):
        report = self.templates["total"]
        expected = self.html(self.fresh(report))
        with mock.patch.object(report_cache.cache, "get", side_effect=ConnectionError), \
                mock.patch.object(report_cache.cache, "set", side_effect=ConnectionError), \
                mock.patch.object(report_cache.cache, "add", side_effect=ConnectionError):
            for _ in range(2):
                self.assertEqual(self.html(self.page(report)), expected)


class ReportWarmT374Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ReportPageCacheT374Tests.setUpTestData.__func__(cls)

    def setUp(self):
        cache.clear()
        self.client.force_login(self.admin)

    page = ReportPageCacheT374Tests.page
    counted = ReportPageCacheT374Tests.counted

    def test_common_reports_are_the_three_sales_pages(self):
        titles = [report_views.reader_title(report.published) for report in report_warm.common_reports()]
        self.assertEqual(titles, ["總車輛銷售", "電動車銷售統計", "油車銷售統計"])

    def test_warm_prepares_default_filters_of_common_pages(self):
        report_warm.warm_common_reports()
        for name in COMMON:
            with self.subTest(report=name):
                _, counts = self.counted(self.templates[name])
                self.assertEqual(counts, (0, 0, 0), "預熱後 admin 開預設篩選全部命中")
        _, counts = self.counted(self.templates["model-color"])
        self.assertEqual(counts[0], 1, "不在常用清單的頁不預熱")

    def test_warm_job_runs_from_existing_jobs_module(self):
        from sales import jobs
        with mock.patch.object(report_warm, "warm_common_reports") as warm:
            jobs.run_report_warm_job()
        warm.assert_called_once_with()

    @override_settings(REDIS_URL="redis://t374.invalid:6379/0")
    def test_triggers_enqueue_on_existing_search_queue(self):
        queue = mock.Mock()
        with mock.patch("django_rq.get_queue", return_value=queue) as get_queue, self.captureOnCommitCallbacks(execute=True):
            self.page(self.templates["total"])
        get_queue.assert_called_with("search")
        self.assertEqual(queue.enqueue.call_count, 1, "每天第一次開報表中心排一次預熱")
        from sales import jobs
        self.assertIs(queue.enqueue.call_args.args[0], jobs.run_report_warm_job)
        with mock.patch("django_rq.get_queue", return_value=queue), self.captureOnCommitCallbacks(execute=True):
            self.page(self.templates["electric"])
        self.assertEqual(queue.enqueue.call_count, 1, "資料沒變不重複排")
        SalesOrder.objects.filter(pk=SalesOrder.objects.order_by("pk").first().pk).update(registration_date=date(2026, 6, 2))
        with mock.patch("django_rq.get_queue", return_value=queue), self.captureOnCommitCallbacks(execute=True):
            self.page(self.templates["electric"])
        self.assertEqual(queue.enqueue.call_count, 2, "資料指紋改變後再排一次")
        with mock.patch("django_rq.get_queue", return_value=queue), self.captureOnCommitCallbacks(execute=True), \
                mock.patch("sales.reporting.warm.timezone.localdate", return_value=timezone.localdate() + timedelta(days=1)):
            self.page(self.templates["electric"])
        self.assertEqual(queue.enqueue.call_count, 3, "隔天第一次再排一次")

    @override_settings(REDIS_URL="redis://t374.invalid:6379/0")
    def test_report_publish_and_classification_publish_enqueue(self):
        queue = mock.Mock()
        with mock.patch("django_rq.get_queue", return_value=queue), self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("report_edit", args=[self.report.pk]), fixtures.ReportingTests.data(self, self.config, "save"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(queue.enqueue.call_count, 0, "只存草稿不排預熱")
        with mock.patch("django_rq.get_queue", return_value=queue), self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("report_edit", args=[self.report.pk]),
                                        fixtures.ReportingTests.data(self, self.config, "publish", version=2))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(queue.enqueue.call_count, 1, "報表發布後排預熱")
        state = ReportClassification.objects.get(pk=1)
        category = next(c for c in state.published["categories"] if c["name"] == "速克達")
        apply_change(state.version, "category", {**category, "name": "T374發布"}, self.admin)
        state = ReportClassification.objects.get(pk=1)
        token = preview_token(state, self.admin, impact(state.published, state.draft))
        with mock.patch("django_rq.get_queue", return_value=queue), self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("report_classification"), {"action": "publish", "version": state.version,
                                                                             "token": token, "confirm": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(queue.enqueue.call_count, 2, "分類規則發布後排預熱")

    def test_without_redis_nothing_is_enqueued(self):
        with override_settings(REDIS_URL=None), mock.patch("django_rq.get_queue") as get_queue, \
                self.captureOnCommitCallbacks(execute=True):
            self.page(self.templates["total"])
            report_warm.schedule_warm()
        get_queue.assert_not_called()
