"""T-453（使用者選 C）：全部訂單的草稿入口改成頁籤列最後一格「草稿」。

原本有兩個重複入口：篩選下方的「未完成草稿」小按鈕，和有草稿時整張「未完成草稿 · N 筆／查看草稿」卡片（桌機約 200px 高）。
改成頁籤列最後一格「草稿」：顯示草稿筆數（draft_count，不受訂單篩選與頁籤影響）、沒有草稿時顯示 0；
點了展開草稿區，網址與原「查看草稿」相同（?drafts=1#drafts）。草稿不是訂單狀態，頁籤用琥珀色系和訂單頁籤區隔。
"""
import re
from datetime import date
from pathlib import Path

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from sales.models import OrderDraft
from sales.tests import test_command_center

STATIC = Path(settings.BASE_DIR) / "static"


def tabs_nav(response):
    html = response.content.decode()
    return html.split('<nav class="inventory-scope-tabs order-scope-tabs"', 1)[1].split("</nav>", 1)[0]


def draft_tab(response):
    match = re.search(r'<a class="inventory-scope-tab order-scope-tab--drafts[^"]*"[^>]*>.*?</a>', tabs_nav(response), re.S)
    return match.group(0) if match else ""


class OrderListDraftTabT453Tests(TestCase):
    make_order = test_command_center.CommandCenterTests.make_order

    @classmethod
    def setUpTestData(cls):
        test_command_center.CommandCenterTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.client.force_login(self.user)
        self.make_order(date(2026, 9, 10), status="allocation_pending")
        self.make_order(date(2026, 9, 12), status="completed")

    def add_draft(self, name="合成草稿車主"):
        return OrderDraft.objects.create(owner_account=self.user, data={"owner_name": name}, created_by=self.user.username)

    def test_draft_tab_is_last_tab_with_count_and_drafts_link(self):
        self.add_draft()
        self.add_draft("合成草稿車主二")
        response = self.client.get(reverse("order_list"))
        tab = draft_tab(response)
        self.assertTrue(tab, "頁籤列應有「草稿」頁籤")
        self.assertIn(f'href="{reverse("order_list")}?drafts=1"', tab)  # T-460：不帶 #drafts，和其他頁籤一樣只換列表區
        self.assertIn("data-order-drafts-tab", tab)
        self.assertIn("<strong>草稿</strong>", tab)
        self.assertIn("<small>尚未送出的下單資料</small>", tab)
        self.assertIn("<b>2</b>", tab)
        self.assertNotIn("is-active", tab)
        self.assertNotIn("aria-current", tab)
        # 在頁籤列最後一格。
        self.assertTrue(tabs_nav(response).rstrip().endswith(tab))

    def test_summary_card_and_duplicate_button_removed(self):
        self.add_draft()
        html = self.client.get(reverse("order_list")).content.decode()
        self.assertNotIn("order-draft-summary", html)
        self.assertNotIn("查看草稿", html)
        self.assertNotIn("order-drilldown__drafts", html)
        self.assertNotIn("未完成草稿 · 1 筆", html)

    def test_no_drafts_shows_zero(self):
        response = self.client.get(reverse("order_list"))
        self.assertEqual(response.context["draft_count"], 0)
        tab = draft_tab(response)
        self.assertTrue(tab, "沒有草稿時頁籤照樣在，讓人知道入口在哪")
        self.assertIn("<b>0</b>", tab)

    def test_count_ignores_order_filters_and_tabs(self):
        self.add_draft()
        for params in ({}, {"tab": "closed"}, {"tab": "all"}, {"payment_status": "pending"}, {"status": "completed"},
                       {"date_from": "2000-01-01", "date_to": "2000-01-02"}):
            response = self.client.get(reverse("order_list"), params)
            self.assertIn("<b>1</b>", draft_tab(response), params)

    def test_order_tab_counts_unchanged_by_drafts(self):
        before = [(tab["label"], tab["count"]) for tab in self.client.get(reverse("order_list")).context["order_tabs"]]
        self.add_draft()
        response = self.client.get(reverse("order_list"))
        self.assertEqual([(tab["label"], tab["count"]) for tab in response.context["order_tabs"]], before)
        self.assertEqual(tabs_nav(response).count('class="inventory-scope-tab'), len(before) + 1)

    def test_drafts_param_marks_draft_tab_and_opens_section(self):
        self.add_draft()
        response = self.client.get(reverse("order_list"), {"drafts": "1"})
        self.assertTrue(response.context["show_drafts"])
        self.assertContains(response, 'id="drafts"')
        self.assertContains(response, "合成草稿車主")
        tab = draft_tab(response)
        self.assertIn("order-scope-tab--drafts is-active", tab)
        self.assertIn('aria-current="page"', tab)
        # T-460：草稿是真正的頁籤，整列只有它是 aria-current="page"。
        self.assertEqual(tabs_nav(response).count('aria-current="page"'), 1)

    def test_drilldown_empty_without_filters_and_hidden(self):
        html = self.client.get(reverse("order_list")).content.decode()
        self.assertIn('<div class="order-drilldown"></div>', html)
        css = (STATIC / "css" / "order-list.css").read_text(encoding="utf-8")
        self.assertIn(".order-drilldown:empty { display: none; }", css)


class OrderListDraftTabStyleT453Tests(TestCase):
    def test_draft_tab_uses_amber_tokens_and_distinct_active_state(self):
        css = (STATIC / "css" / "order-list.css").read_text(encoding="utf-8")
        block = css[css.index("/* T-453"):]
        self.assertIn(".order-scope-tabs .order-scope-tab--drafts { color: var(--amber-ink); background: var(--amber-soft);", block)
        self.assertIn(".order-scope-tabs .order-scope-tab--drafts.is-active { color: var(--amber-soft); background: var(--amber-ink);", block)
        self.assertNotRegex(block, r"#[0-9a-fA-F]{3,8}\b", "只用既有色彩 token，不寫死色碼")

    def test_six_tabs_stay_one_row_on_phone(self):
        css = (STATIC / "css" / "order-list.css").read_text(encoding="utf-8")
        block = css[css.index("/* T-453"):]
        six = ".order-results .order-scope-tabs:has(> :nth-child(6)):not(:has(> :nth-child(7)))"
        self.assertIn(six + " { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr);", block)
        self.assertIn(six + " .inventory-scope-tab { flex-direction: column;", block)

    def test_desktop_filter_bar_gap_matches_stack_gap(self):
        css = (STATIC / "css" / "order-list.css").read_text(encoding="utf-8")
        block = css[css.index("/* T-453"):]
        self.assertIn("@media (min-width: 860.02px) { .order-filter-bar { margin-bottom: var(--stack-gap); } }", block)
