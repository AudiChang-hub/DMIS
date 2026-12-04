"""T-430（T-400 線①）營運總表：即時區塊標籤與非本月提醒（C-05）、上月的比較基準說法（C-18）。只改顯示，數字不變。"""
import re
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import OrderOperationsProfile, SalesOrder, VehicleColor, VehicleModel
from sales.services import operations_cockpit

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))
SCOPE = "今天 12/4 的即時數字・不跟期間切換"
LIVE_SECTIONS = ("ops-attention-title", "ops-flow-title", "ops-money-title", "ops-stock-title", "ops-bonus-title",
                 "ops-campaign-title")
PERIOD_SECTIONS = ("ops-energy-title", "ops-mix-title", "ops-movers-title")


@patch("django.utils.timezone.now", return_value=NOW)
class LiveScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = get_user_model().objects.create_superuser("admin", password="test-only")
        cls.model = VehicleModel.objects.create(brand="測試", name="T430機種", energy_type="gas")
        cls.color = VehicleColor.objects.create(vehicle_model=cls.model, name="白")

    def setUp(self):
        cache.clear()
        self.client.force_login(self.root)

    def make_order(self, day):
        order = SalesOrder.objects.create(
            owner_name="T430合成測試", owner_phone="0912345678", owner_address="合成地址", owner_id_number="A123456789",
            vehicle_model=self.model, color=self.color, registration_date=day, established_on=day, status="completed",
            vehicle_price=80000, registration_completed_at=timezone.now())
        OrderOperationsProfile.objects.filter(order=order).update(
            actual_disbursement=80000, vehicle_cost=60000, legacy_finance_reconciliation={})
        return order

    def page(self, period):
        return self.client.get(reverse("operations_report"), {"period": period}).content.decode()

    def test_live_sections_carry_today_tag_in_every_period(self, _now):
        for period in ("month", "last_month", "ytd"):
            html = self.page(period)
            for section in LIVE_SECTIONS:
                self.assertRegex(html, rf'id="{section}">[^<]*</h2>\s*<small class="ops-scope">{SCOPE}</small>',
                                 f"{period} {section}")
            for section in PERIOD_SECTIONS:   # 跟著期間走的區塊不加
                self.assertNotRegex(html, rf'id="{section}">[^<]*</h2>\s*<small class="ops-scope">', f"{period} {section}")
            self.assertEqual(html.count('class="ops-scope"'), len(LIVE_SECTIONS), period)

    def test_period_notice_only_when_not_this_month(self, _now):
        self.assertNotIn("data-ops-period-notice", self.page("month"))
        html = self.page("last_month")
        notice = re.search(r"<p class=\"ops-period-notice\"[^>]*data-ops-period-notice[^>]*>(.*?)</p>", html, re.S)
        self.assertIsNotNone(notice)
        text = re.sub(r"<[^>]+>", "", notice.group(1))
        self.assertIn("你在看 2026 年 11 月。", text)
        self.assertIn("上面四張卡是 11 月的數字", text)
        self.assertIn("不是 11 月底的數字", text)
        self.assertIn("今天 12/4", text)
        # 提醒在「需要處理」卡片裡、標題之前
        self.assertLess(html.index("data-ops-period-notice"), html.index('id="ops-attention-title"'))
        self.assertGreater(html.index("data-ops-period-notice"), html.index('aria-labelledby="ops-attention-title"'))
        ytd = re.sub(r"<[^>]+>", "", self.page("ytd"))
        self.assertIn("你在看今年至今（2026 年 1 月 1 日–12 月 4 日）。", ytd)
        self.assertIn("上面四張卡是這段期間的數字", ytd)

    # ── C-18 ──

    def test_last_month_comparison_wording(self, _now):
        self.make_order(date(2026, 11, 5))
        self.make_order(date(2026, 10, 7))
        self.make_order(date(2025, 11, 9))
        cockpit = self.client.get(reverse("operations_report"), {"period": "last_month"}).context["cockpit"]
        chips = cockpit["pulse"]["count"]["chips"]
        self.assertEqual([(chip["key"], chip["label"]) for chip in chips],
                         [("previous", "前一個月（10 月）"), ("last_year", "去年同月（2025/11）")])
        headline = "".join(part["text"] for part in cockpit["headline"])
        self.assertIn("比前一個月（10 月）持平、比去年同月（2025/11）持平", headline)
        html = self.page("last_month")
        self.assertNotIn("上月同期", html)
        self.assertNotIn("去年同期 ", html.split('id="ops-mix-title"')[0])   # 頁首與四張卡不再說「去年同期」

    def test_month_and_ytd_keep_existing_wording(self, _now):
        self.make_order(date(2026, 12, 2))
        self.make_order(date(2026, 11, 2))
        cockpit = self.client.get(reverse("operations_report"), {"period": "month"}).context["cockpit"]
        self.assertEqual([(chip["key"], chip["label"]) for chip in cockpit["pulse"]["count"]["chips"]],
                         [("previous", "上月同期"), ("last_year", "去年同期")])
        self.assertIn("比上月同期", "".join(part["text"] for part in cockpit["headline"]))
        cockpit = self.client.get(reverse("operations_report"), {"period": "ytd"}).context["cockpit"]
        self.assertEqual([(chip["key"], chip["label"]) for chip in cockpit["pulse"]["count"]["chips"]],
                         [("last_year", "去年同期")])

    def test_home_summary_finds_previous_chip_by_key(self, _now):
        view = {"pulse": {"count": {"value": 3, "chips": [{"key": "previous", "label": "前一個月（10 月）"}]},
                          "sales": {"value": 1, "chips": []}},
                "attention": [], "windows": {}, "generated_at": NOW, "flags": {"operations": True}}
        summary = operations_cockpit.home_summary(view)
        self.assertEqual(summary["count"]["chip"]["label"], "前一個月（10 月）")
        self.assertIsNone(summary["sales"]["chip"])
