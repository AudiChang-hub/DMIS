"""T-430 C-09（使用者 2026-12-04 決定）：訂單狀態站名統一「待配車／待領牌／待交車」，只改顯示與連結。

1. 列表標籤的「已配車」顯示成「待領牌」；營運總表「待交付」改「待交車」。不改 Status.choices、不加 migration。
2. 狀態下拉用 optgroup 分組（流程／結果／其他），拿掉重複項；舊網址 registration_pending、unregistered、in_progress 照用。
3. 營運總表「全部進行中」連 ?tab=open；下拉的「進行中」和頁籤同口徑（含待配車）。
"""
import re

from django.urls import reverse

from sales.models import SalesOrder
from sales.order_exchange.scope import scope_labels
from sales.tests.test_money_card_t278 import MoneyCardTestBase


def options(html):
    """狀態下拉：[(組名或 None, value, 文字, 是否選取)]。"""
    select = re.search(r'<select name="status">(.*?)</select>', html, re.S).group(1)
    rows, group = [], None
    for token in re.finditer(r'<optgroup label="([^"]+)">|</optgroup>|<option value="([^"]*)"([^>]*)>([^<]*)</option>', select):
        if token.group(0).startswith("<optgroup"):
            group = token.group(1)
        elif token.group(0) == "</optgroup>":
            group = None
        else:
            rows.append((group, token.group(2), token.group(4).strip(), "selected" in token.group(3)))
    return rows


class StatusWordingTests(MoneyCardTestBase):
    def setUp(self):
        super().setUp()
        self.waiting = self.order("allocation_pending")
        self.allocated = self.order("allocated")
        self.delivery = self.order("delivery_pending")
        self.done = self.order("completed")

    def page(self, **params):
        response = self.client.get(reverse("order_list"), params)
        self.assertEqual(response.status_code, 200)
        return response

    # ── 1. 站名 ──

    def test_allocated_shows_as_waiting_for_registration(self):
        self.assertEqual(self.allocated.display_status, "待領牌")
        self.assertEqual(self.allocated.get_status_display(), "已配車")   # 狀態本身不改（PDF、異動紀錄照舊）
        self.assertEqual(self.waiting.display_status, "待配車")
        self.assertEqual(self.delivery.display_status, "待交車")
        html = self.page(tab="open").content.decode()
        self.assertIn(">待領牌</span>", html)
        self.assertNotIn(">已配車</span>", html)

    def test_cockpit_flow_uses_the_same_station_names(self):
        response, cockpit = self.cockpit()
        self.assertEqual([stage["label"] for stage in cockpit["flow"]["stages"]], ["待配車", "待領牌", "待交車"])
        html = response.content.decode()
        self.assertIn("待配車 3 天、待領牌 30 天、待交車 7 天", html)
        self.assertNotIn("待交付", html)

    # ── 2. 下拉分組 ──

    def test_status_dropdown_is_grouped_without_duplicates(self):
        rows = options(self.page().content.decode())
        self.assertEqual(rows[0], (None, "", "全部狀態", False))
        self.assertEqual([(group, value, label) for group, value, label, _selected in rows[1:]], [
            ("流程", "in_progress", "進行中（待配車＋待領牌＋待交車）"),
            ("流程", "allocation_pending", "待配車"),
            ("流程", "allocated", "待領牌"),
            ("流程", "delivery_pending", "待交車"),
            ("結果", "completed", "已完成"),
            ("結果", "cancel_refund_pending", "取消待退款"),
            ("結果", "cancelled", "已取消／已退款"),
            ("結果", "exception_closed", "例外結案（領牌後棄單）"),
            ("其他", "urgent", "需要優先處理"),
            ("其他", "deletion_pending", "刪除確認中"),
        ])

    def test_legacy_statuses_only_listed_when_orders_exist(self):
        self.order("delivered_docs_pending")
        values = [value for _group, value, _label, _selected in options(self.page().content.decode())]
        self.assertIn("delivered_docs_pending", values)
        self.assertNotIn("draft", values)

    def test_old_urls_keep_working(self):
        response = self.page(status="registration_pending")
        self.assertEqual(self.order_ids(response), {self.allocated.pk})
        selected = [row for row in options(response.content.decode()) if row[3]]
        self.assertEqual(selected, [("流程", "allocated", "待領牌", True)])   # 同一批單，選單直接選「待領牌」

        response = self.page(status="unregistered")
        self.assertEqual(self.order_ids(response), {self.waiting.pk, self.allocated.pk})
        selected = [row for row in options(response.content.decode()) if row[3]]
        self.assertEqual(selected, [(None, "unregistered", "未領牌（待配車＋待領牌，從營運總表帶入）", True)])
        self.assertNotIn("unregistered", [row[1] for row in options(self.page().content.decode())])

    # ── 3. 進行中 ──

    def test_in_progress_matches_the_open_tab_and_includes_allocation_pending(self):
        in_progress = self.order_ids(self.page(status="in_progress"))
        self.assertEqual(in_progress, {self.waiting.pk, self.allocated.pk, self.delivery.pk})
        self.assertEqual(in_progress, self.order_ids(self.page(tab="open")))

    def test_cockpit_all_in_progress_links_to_open_tab(self):
        response, cockpit = self.cockpit()
        html = response.content.decode()
        self.assertIn(f'<a href="{reverse("order_list")}?tab=open">全部進行中 →</a>', html)
        self.assertNotIn("status=in_progress", html)
        open_count = len(self.order_ids(self.page(tab="open")))
        self.assertEqual(open_count, sum(stage["count"] for stage in cockpit["flow"]["stages"]))

    def test_export_scope_uses_the_same_names(self):
        self.assertIn(("狀態", "待領牌"), scope_labels({"status": "allocated"}, "all"))
        self.assertIn(("狀態", "待領牌"), scope_labels({"status": "registration_pending"}, "all"))
        self.assertIn(("狀態", "進行中（待配車＋待領牌＋待交車）"), scope_labels({"status": "in_progress"}, "all"))
        self.assertIn(("狀態", "未領牌（待配車＋待領牌）"), scope_labels({"status": "unregistered"}, "all"))
        self.assertEqual(SalesOrder.Status.ALLOCATED.label, "已配車")
