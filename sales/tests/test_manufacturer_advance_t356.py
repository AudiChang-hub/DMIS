"""T-356：營運總表的原廠代墊／代轉改成依案件看。

一筆＝一個案件，原廠已撥、已交給對象兩步都完成才算結案。營運總表一張卡片（未結筆數、金額、最久天數每筆只算一次，
兩行進度「還沒撥款」「還沒交付」），側邊明細一份清單（篩選：全部／還沒撥款／還沒交付／最近完成）。
追蹤頁整頁不跟著改。測試資料一律明顯虛構。
"""
import re
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import ManufacturerAdvance
from sales.services import manufacturer_advance as advances
from sales.tests.test_manufacturer_advance_t334 import AdvanceTestBase


def items_in(html):
    return [int(pk) for pk in re.findall(r'<li class="advance-row advance-cards__item[^"]*" data-advance-item="(\d+)"', html)]


class CaseTestBase(AdvanceTestBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        User = get_user_model()
        cls.viewer = User.objects.create_user("viewer356", password="Test-Only-123")
        UserAccessState.objects.create(user=cls.viewer, configured=True)
        for key in ("orders", "work", "dashboard", "operations"):
            ScreenAccessGrant.objects.create(user=cls.viewer, screen_key=key, view=True, operate=True)
        ScreenAccessGrant.objects.create(user=cls.viewer, screen_key="order_finance", view=True, operate=False)

    def panel(self, query="view=all"):
        response = self.client.get(reverse("manufacturer_advance_list") + f"?fragment=panel&{query}")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def card(self):
        return self.client.get(reverse("manufacturer_advance_list") + "?fragment=card").content.decode()

    def li(self, html, item):
        match = re.search(rf'<li class="advance-row advance-cards__item[^"]*" data-advance-item="{item.pk}".*?</li>', html, re.S)
        self.assertIsNotNone(match, "側邊明細找不到這張卡片")
        return match.group(0)

    def tick(self, item, flag, value=True):
        self.assertEqual(self.toggle(item, flag, value=value, expected="0" if value else "1").status_code, 200)
        item.refresh_from_db()
        return item

    def set_flag_at(self, item, flag, when):
        ManufacturerAdvance.objects.filter(pk=item.pk).update(**{f"{flag}_at": when})
        item.refresh_from_db()


class OperationsCardTests(CaseTestBase):
    def test_each_case_counted_once_with_two_progress_lines(self):
        self.add(self.make_order(), amount="1200")                         # 兩步都還沒
        self.tick(self.add(self.make_order(), amount="800"), "reimbursed")  # 只剩交付
        self.tick(self.add(self.make_order(), manufacturer="SYM", kind="gift", gift_name="虛構手套",
                           gift_quantity="3", amount=""), "handed_over")  # 只剩撥款
        done = self.tick(self.tick(self.add(self.make_order(), amount="500"), "reimbursed"), "handed_over")  # 已結案
        self.assertTrue(done.settled)

        cases = advances.summary(self.admin)["cases"]
        self.assertEqual(cases["count"], 3)  # 每筆只算一次：已結案不算，兩步都沒做的也只算一筆
        self.assertEqual(cases["amount"], Decimal("2000"))  # 現金 1200＋800；贈品不算金額
        self.assertEqual(cases["gift_quantity"], 3)
        self.assertEqual((cases["reimburse_count"], cases["handover_count"]), (2, 2))
        self.assertEqual([(row["manufacturer"], row["count"]) for row in cases["brands"]], [("SUZUKI", 2), ("SYM", 1)])

        card = self.card()
        self.assertIn("未結 <b>3</b> 筆", card)
        self.assertIn("$2,000", card)
        self.assertRegex(card, r'data-advance-open="reimburse"[^>]*><span>還沒撥款</span><b>2 筆</b>')
        self.assertRegex(card, r'data-advance-open="handover"[^>]*><span>還沒交付</span><b>2 筆</b>')
        self.assertIn("SUZUKI 2 筆、SYM 1 筆", card)
        self.assertIn("現金 2 筆 $2,000、贈品 1 筆 3 件", card)
        # 整張卡只留一個「看明細」，右上「追蹤頁 →」保留；不再有兩張卡片。
        self.assertEqual(card.count("看明細 →"), 1)
        self.assertEqual(card.count('class="advance-ops__go"'), 1)
        self.assertIn("追蹤頁 →", card)
        self.assertNotIn("等原廠撥款", card)
        self.assertNotIn("等交給對象", card)
        self.assertIn("兩步都完成才算結案", card)

    def test_oldest_takes_longest_pending_step_and_alert_after_seven_days(self):
        order = self.make_order(registration_date=timezone.localdate() - timedelta(days=12))
        item = self.add(order)
        ManufacturerAdvance.objects.filter(pk=item.pk).update(created_at=timezone.now() - timedelta(days=3))
        cases = advances.summary(self.admin)["cases"]
        self.assertEqual((cases["oldest"], cases["alert"]), (12, True))  # 撥款從實際領牌日算
        self.assertIn("最久 12 天", self.card())
        # 原廠撥了：只剩交付，從建立日算 3 天，不到 7 天不標。
        self.tick(item, "reimbursed")
        cases = advances.summary(self.admin)["cases"]
        self.assertEqual((cases["oldest"], cases["alert"]), (3, False))
        self.assertNotIn("advance-ops__alert", self.card())
        self.assertNotIn("最久 3 天", self.card())

    def test_clear_step_shows_done_text_instead_of_link(self):
        self.tick(self.add(self.make_order()), "reimbursed")
        card = self.card()
        self.assertIn("都撥了", card)
        self.assertNotIn('data-advance-open="reimburse"', card)
        self.assertIn('data-advance-open="handover"', card)


class DrawerListTests(CaseTestBase):
    def test_one_list_each_case_once_sorted_by_waiting_days(self):
        newer = self.add(self.make_order())
        older = self.add(self.make_order(registration_date=timezone.localdate() - timedelta(days=9)))
        paid = self.tick(self.add(self.make_order()), "reimbursed")
        html = self.panel()
        self.assertEqual(items_in(html)[0], older.pk)  # 等最久的在最上面
        self.assertEqual(sorted(items_in(html)), sorted([newer.pk, older.pk, paid.pk]))
        self.assertEqual(len(items_in(html)), len(set(items_in(html))))  # 每筆只出現一次
        # 卡片沿用三行排版與兩個勾選框。
        card = self.li(html, older)
        self.assertIn('data-advance-toggle="reimbursed"', card)
        self.assertIn('data-advance-toggle="handed_over"', card)
        self.assertRegex(card, r"等 9 天")

    def test_filters(self):
        neither = self.add(self.make_order())
        paid = self.tick(self.add(self.make_order()), "reimbursed")
        handed = self.tick(self.add(self.make_order()), "handed_over")
        done = self.tick(self.tick(self.add(self.make_order()), "reimbursed"), "handed_over")
        old_done = self.tick(self.tick(self.add(self.make_order()), "reimbursed"), "handed_over")
        long_ago = timezone.now() - timedelta(days=advances.RECENT_DAYS + 1)
        self.set_flag_at(old_done, "reimbursed", long_ago)
        self.set_flag_at(old_done, "handed_over", long_ago)

        self.assertEqual(set(items_in(self.panel("view=all"))), {neither.pk, paid.pk, handed.pk})
        self.assertEqual(set(items_in(self.panel("view=reimburse"))), {neither.pk, handed.pk})
        self.assertEqual(set(items_in(self.panel("view=handover"))), {neither.pk, paid.pk})
        self.assertEqual(items_in(self.panel("view=recent")), [done.pk])  # 30 天以前完成的不列
        html = self.panel()
        counts = dict(re.findall(r'data-advance-view-count="(\w+)">(\d+)<', html))
        self.assertEqual(counts, {"all": "3", "reimburse": "2", "handover": "2", "recent": "1"})
        self.assertRegex(html, r'class="inventory-scope-tab advance-view is-active" data-advance-view-pick="all" aria-pressed="true"')
        # 不認得的篩選當成全部。
        self.assertEqual(set(items_in(self.panel("view=bogus"))), {neither.pk, paid.pk, handed.pk})

    def test_recent_completed_shows_done_line_and_can_restore(self):
        item = self.tick(self.add(self.make_order()), "reimbursed")
        self.tick(item, "handed_over")
        card = self.li(self.panel("view=recent"), item)
        self.assertIn("is-settled", card)
        done = re.search(r'<div class="advance-done" data-advance-done>.*?</div>', card, re.S).group(0)
        self.assertIn("已完成", done)
        self.assertIn(item.handed_over_label, done)  # 後完成那一步的日期與經手人
        self.assertIn('data-advance-reopen="handed_over"', done)
        self.assertNotIn("等 ", card.split('<div class="advance-item__checks">')[0])  # 已完成不顯示等待天數
        # 復原＝取消後完成的那一步：改回未結，離開最近完成。
        self.tick(item, "handed_over", value=False)
        self.assertNotIn(item.pk, items_in(self.panel("view=recent")))
        self.assertIn(item.pk, items_in(self.panel("view=all")))

    def test_ticked_case_stays_in_list_until_reopened(self):
        item = self.add(self.make_order())
        before = self.li(self.panel("view=reimburse"), item)
        self.assertRegex(before, r'<div class="advance-done" data-advance-done hidden>')  # 已完成先藏著，勾完由畫面打開
        # 勾兩步後，回傳的狀態帶「已完成」要顯示的內容（畫面依此在原位標已完成，列不移走）。
        self.tick(item, "reimbursed")
        response = self.toggle(item, "handed_over", expected="0")
        state = response.json()["items"][0]
        item.refresh_from_db()
        self.assertEqual((state["settled"], state["completed_flag"], state["completed_label"]),
                         (True, "handed_over", item.handed_over_label))
        # 下次重新開啟明細才從未結清單移出，改列在最近完成。
        self.assertNotIn(item.pk, items_in(self.panel("view=all")))
        self.assertIn(item.pk, items_in(self.panel("view=recent")))

    def test_completed_flag_is_the_later_step(self):
        item = self.tick(self.tick(self.add(self.make_order()), "handed_over"), "reimbursed")
        self.assertEqual(advances.completed_flag(item), "reimbursed")
        self.assertEqual(advances.item_state(item)["completed_label"], item.reimbursed_label)
        open_item = self.add(self.make_order())
        self.assertEqual(advances.item_state(open_item)["completed_flag"], "")

    def test_batch_payout_only_under_reimburse_filter(self):
        item = self.add(self.make_order())
        reimburse = self.panel("view=reimburse")
        self.assertIn("登記原廠撥款", reimburse)
        self.assertIn("data-advance-pick", self.li(reimburse, item))
        for view in ("all", "handover", "recent"):
            html = self.panel(f"view={view}")
            self.assertNotIn("data-advance-batch-open", html, view)
            self.assertNotIn("data-advance-pick", html, view)
        # 登記後還是同一筆、留在清單裡（標成已撥），重新開啟「還沒撥款」才移出。
        response = self.client.post(reverse("manufacturer_advance_payout"),
                                    {"items": [item.pk], "paid_on": "2026-11-20", "amount": "1000"},
                                    HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(item.pk, items_in(self.panel("view=reimburse")))
        self.assertIn(item.pk, items_in(self.panel("view=all")))

    def test_legacy_tab_parameter_maps_to_filter(self):
        neither = self.add(self.make_order())
        paid = self.tick(self.add(self.make_order()), "reimbursed")
        self.assertEqual(set(items_in(self.panel("tab=reimburse"))), {neither.pk})
        self.assertEqual(set(items_in(self.panel("tab=handover"))), {neither.pk, paid.pk})
        self.assertRegex(self.panel("tab=handover"), r'data-advance-view-pick="handover" aria-pressed="true"')
        self.assertIn("登記原廠撥款", self.panel("tab=reimburse"))
        # 沒帶參數＝全部。
        self.assertEqual(set(items_in(self.panel(""))), {neither.pk, paid.pk})

    def test_manufacturer_filter_kept(self):
        suzuki = self.add(self.make_order())
        sym = self.add(self.make_order(vehicle_model=self.other_model, color=self.other_color), manufacturer="SYM")
        self.assertEqual(items_in(self.panel("view=all&manufacturer=SYM")), [sym.pk])
        self.assertNotIn(suzuki.pk, items_in(self.panel("view=all&manufacturer=SYM")))

    def test_view_only_cannot_tick_or_restore(self):
        item = self.tick(self.tick(self.add(self.make_order()), "reimbursed"), "handed_over")
        self.add(self.make_order())
        self.client.force_login(self.viewer)
        for view in ("all", "recent"):
            html = self.panel(f"view={view}")
            self.assertNotRegex(html, r'data-advance-toggle="(reimbursed|handed_over)"(?![^>]* disabled)[^>]*>')
            self.assertNotIn("data-advance-reopen", html)
            self.assertNotIn("data-advance-pick", html)
        self.assertNotIn("登記原廠撥款", self.panel("view=reimburse"))
        self.assertEqual(self.toggle(item, "handed_over", value=False).status_code, 403)

    def test_tracking_page_unchanged(self):
        item = self.add(self.make_order())
        page = self.client.get(reverse("manufacturer_advance_list") + "?tab=reimburse").content.decode()
        self.assertIn('data-advance-tab="reimburse"', page)
        self.assertIn('data-advance-tab="handover"', page)
        self.assertIn("advance-table", page)
        self.assertNotIn("advance-cards__item", page)
        self.assertNotIn("data-advance-view-pick", page)
        self.assertIn(f'data-advance-item="{item.pk}"', page)
        self.assertIn("登記原廠撥款", page)
