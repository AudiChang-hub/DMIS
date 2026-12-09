"""T-501（使用者 2026-12-09 選 A）：全部訂單列表狀態格「經手人 · 時間」顯示最後一個動作的人和時間，不是接單人與接單時間。

重現：接單後由另一位人員按「確認結案」，列表那一行仍是接單人與接單時間（例：接單人 · 11/27 17:06）。
最後一個動作＝接單、處理經過（OrderEvent）、訂單變更紀錄（OrderChange）三者最晚的一筆人員動作；
檢視／列印、沒有變動的自動儲存、系統與匯入寫的紀錄、建立訂單事件不算。只算這一頁，查詢數不隨列數增加。"""
import re
from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from sales.models import OrderChange, OrderEvent, SalesOrder
from sales.tests import test_order_close as close_fixtures

ACCEPTED_AT = timezone.make_aware(datetime(2026, 11, 27, 17, 6))
LATER = ACCEPTED_AT + timedelta(days=3, hours=1, minutes=4)  # 11/30 18:10


def status_line(html, order):
    """桌面表格中這張訂單那一列的狀態格灰字（small.muted）；沒有這一行回傳空字串。"""
    row = next(part for part in html.split("<tr>") if reverse("order_detail", args=[order.pk]) in part)
    found = re.findall(r'<small class="muted">([^<]*)</small>', row)
    return found[0].strip() if found else ""


class OrderListLastActionTests(TestCase):
    # 借用結案測試的建單流程（不繼承，免得把那邊的測試再跑一次）。
    image = close_fixtures.OrderCloseTests.image
    complete_data = close_fixtures.OrderCloseTests.complete_data
    setUp = close_fixtures.OrderCloseTests.setUp
    create_order = close_fixtures.OrderCloseTests.create_order

    def accepted_order(self):
        """接單人「接單人員」、接單時間 11/27 17:06；建立訂單事件在接單之後（同正式流程）。"""
        order = self.create_order()
        SalesOrder.objects.filter(pk=order.pk).update(accepted_at=ACCEPTED_AT, accepted_name="接單人員")
        OrderEvent.objects.filter(order=order).update(created_at=ACCEPTED_AT + timedelta(seconds=1))
        OrderChange.objects.filter(order=order).update(created_at=ACCEPTED_AT + timedelta(seconds=1))
        order.refresh_from_db()
        return order

    def event(self, order, *, at=LATER, event_type="delivery_payment_updated", actor="經手人員", description="登記收款"):
        row = OrderEvent.objects.create(order=order, event_type=event_type, actor_name=actor, description=description)
        OrderEvent.objects.filter(pk=row.pk).update(created_at=at)
        return row

    def change(self, order, *, at=LATER, actor="經手人員", changes=None):
        row = OrderChange.objects.create(order=order, reason="訂金步驟", actor_name=actor,
                                         changes={"deposit_amount": {"before": "0", "after": "3000"}} if changes is None else changes)
        OrderChange.objects.filter(pk=row.pk).update(created_at=at)
        return row

    def line(self, order, tab="all"):
        self.client.force_login(self.root)
        return status_line(self.client.get(reverse("order_list"), {"tab": tab}).content.decode(), order)

    # ── 重現 ────────────────────────────────────────────────
    def closed_by_someone_else(self):
        order = self.create_order()
        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.COMPLETED,
                                                      registration_completed_at=timezone.now(), accepted_at=ACCEPTED_AT)
        closer = get_user_model().objects.create_superuser("closer", password="test-only", first_name="結案人員")
        self.client.force_login(closer)
        self.assertEqual(self.client.post(reverse("order_close", args=[order.pk])).status_code, 302)
        order.refresh_from_db()
        self.assertTrue(order.closed_at)
        return order

    def test_status_line_shows_who_closed_and_when(self):
        order = self.closed_by_someone_else()
        html = self.client.get(reverse("order_list"), {"tab": "closed"}).content.decode()
        closed = timezone.localtime(order.closed_at)
        self.assertEqual(status_line(html, order), f"結案人員 · {closed:%m/%d %H:%M}")

    def test_status_line_no_longer_shows_acceptor_after_a_later_action(self):
        order = self.closed_by_someone_else()
        html = self.client.get(reverse("order_list"), {"tab": "closed"}).content.decode()
        self.assertNotEqual(status_line(html, order), f"{order.accepted_name} · 11/27 17:06")

    # ── 算進來的動作 ────────────────────────────────────────
    def test_without_later_action_line_stays_acceptor(self):
        self.assertEqual(self.line(self.accepted_order()), "接單人員 · 11/27 17:06")

    def test_latest_event_wins(self):
        order = self.accepted_order()
        self.event(order, at=LATER - timedelta(days=1), actor="較早人員")
        self.event(order, actor="經手人員")
        self.assertEqual(self.line(order), "經手人員 · 11/30 18:10")

    def test_change_without_event_counts(self):
        # 訂金步驟、優惠備註等只寫變更紀錄、不寫處理經過。
        order = self.accepted_order()
        self.change(order)
        self.assertEqual(self.line(order), "經手人員 · 11/30 18:10")

    def test_later_of_event_and_change_wins(self):
        order = self.accepted_order()
        self.event(order, at=LATER, actor="事件人員")
        self.change(order, at=LATER + timedelta(minutes=5), actor="變更人員")
        self.assertEqual(self.line(order), "變更人員 · 11/30 18:15")

    def test_account_name_shows_full_name(self):
        # 少數路徑記帳號（get_username），列表一律顯示全名。
        get_user_model().objects.create_user("staff.account", password="test-only", first_name="全名人員")
        order = self.accepted_order()
        self.event(order, actor="staff.account")
        self.assertEqual(self.line(order), "全名人員 · 11/30 18:10")

    # ── 不算的紀錄（每條一個測試）──────────────────────────
    def assert_ignored(self, make):
        order = self.accepted_order()
        make(order)
        self.assertEqual(self.line(order), "接單人員 · 11/27 17:06")

    def test_view_events_do_not_count(self):
        for event_type in ("secret_viewed", "payout_account_viewed"):
            with self.subTest(event_type=event_type):
                self.assert_ignored(lambda order: self.event(order, event_type=event_type, description="查看"))

    def test_print_events_do_not_count(self):
        for event_type in ("identity_document_printed", "identity_copy_printed"):
            with self.subTest(event_type=event_type):
                self.assert_ignored(lambda order: self.event(order, event_type=event_type, description="列印"))

    def test_autosave_without_changes_does_not_count(self):
        def autosave(order):
            self.event(order, event_type="updated", description="修改訂單（0 個項目）")
            self.event(order, event_type="operations_updated", description="更新營運與對帳資料（0 個欄位）")
            self.change(order, changes={})
        self.assert_ignored(autosave)

    def test_autosave_with_changes_counts(self):
        order = self.accepted_order()
        self.event(order, event_type="updated", description="修改訂單（2 個項目）")
        self.assertEqual(self.line(order), "經手人員 · 11/30 18:10")

    def test_system_and_import_records_do_not_count(self):
        for actor in ("", "歷史資料匯入", "歷史財務核對修復", "系統（台數獎金自動計算）",
                      "系統資料整理（resync_order_operations）", "資料整理（依使用者 2026-11-01 指示）"):
            with self.subTest(actor=actor):
                self.assert_ignored(lambda order: (self.event(order, actor=actor), self.change(order, actor=actor)))

    def test_created_event_does_not_count(self):
        # 建立訂單事件與接單同時寫入（記帳號），由接單代表；就算時間晚於接單也不取代接單人。
        self.assert_ignored(lambda order: self.event(order, event_type="created", actor="draft-user",
                                                      description="建立訂單，由 接單人員 接單。"))

    # ── 沒有接單時間（Excel 匯入單）────────────────────────
    def test_no_acceptance_and_no_action_shows_no_line(self):
        order = self.accepted_order()
        SalesOrder.objects.filter(pk=order.pk).update(accepted_at=None, accepted_name="")
        self.event(order, actor="歷史資料匯入", event_type="legacy_import_update")
        self.assertEqual(self.line(order), "")

    def test_no_acceptance_with_human_action_shows_action(self):
        order = self.accepted_order()
        SalesOrder.objects.filter(pk=order.pk).update(accepted_at=None, accepted_name="")
        self.event(order)
        self.assertEqual(self.line(order), "經手人員 · 11/30 18:10")

    # ── 效能：只算這一頁，查詢數不隨列數增加 ──────────────
    def list_queries(self):
        self.client.force_login(self.root)
        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(reverse("order_list"), {"tab": "all"})
        self.assertEqual(response.status_code, 200)
        return len(captured.captured_queries), response.content.decode()

    def test_query_count_does_not_grow_with_rows(self):
        orders = [self.accepted_order() for _ in range(2)]
        for order in orders:
            self.event(order)
            self.change(order)
        few, html = self.list_queries()
        self.assertEqual(status_line(html, orders[0]), "經手人員 · 11/30 18:10")
        for _ in range(4):
            order = self.accepted_order()
            self.event(order)
            self.change(order)
            orders.append(order)
        many, html = self.list_queries()
        self.assertTrue(all(status_line(html, order) == "經手人員 · 11/30 18:10" for order in orders))
        self.assertEqual(many, few)
