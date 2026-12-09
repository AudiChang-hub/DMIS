"""T-481 中古車單殘留字樣與例外結案（使用者 2026-12-09 決定 Q1=B、Q2=A、Q3 改、Q4 另開 T-482）。

1. 取消區塊條件標籤：中古車「僅限尚未過戶、尚未交付」。
2. 抬頭：中古車沒有庫存車、沒填引擎／車身號碼時寫「未填」，不寫「配車後顯示」。
3. 交車步驟：中古車「過戶階段已完成，可進行後續收款與車輛交付作業。」（新 site_text 鍵，原鍵不動）。
4. 收支「獎勵與補助」：中古車整組保留（強制險傭金照列），說明改寫，不列原廠活動判斷那行。
5. 訂車步驟與建立訂單頁：中古車「過戶日期另行記錄」；建立訂單頁依交易類型切換，伺服器輸出初始文字。
6. 沒有庫存車的中古車已過戶、未交車：不建例外結案表單，改顯示說明區塊；配過庫存車的中古車與新車照舊。
每段都對照新車的原文字。
"""
import hashlib
import re
import uuid

from django.urls import reverse
from django.utils import timezone

from sales.models import OrderDraft, SalesOrder, Store, VehicleInventory
from sales.services.registration_edit import finish_registration
from sales.services.site_copy import catalog
from sales.services.used_vehicle import confirm_used_vehicle
from sales.tests.test_used_receipts_t464 import DocumentPageBase
from sales.tests.test_used_transaction_t443 import REGULAR, TODAY, USED

PENDING = 'order-hero-facts__pending">'


def hero_facts(page):
    return re.search(r'<ul class="order-hero-facts".*?</ul>', page, re.S).group(0)


class T481Base(DocumentPageBase):
    def response(self, order, tab):
        return self.client.get(reverse("order_detail", args=[order.pk]), {"tab": tab})

    def stock_vehicle(self, order):
        store = Store.objects.get_or_create(name="T481 示範店", code="T481")[0]
        return VehicleInventory.objects.create(vehicle_model=self.model, color=self.color,
                                               engine_number=f"ENG-T481-{order.pk}",
                                               ownership_store=store, location_store=store)

    def finished(self, order):
        self.assertTrue(finish_registration(order, "測試")[0])
        return SalesOrder.objects.get(pk=order.pk)


class CancellationConditionTests(T481Base):
    def test_used_condition_says_transfer(self):
        page = self.page(self.create_used(), "closing")
        self.assertIn('cancellation-disclosure__condition">僅限尚未過戶、尚未交付<', page)
        self.assertNotIn("僅限尚未領牌", page)

    def test_regular_condition_unchanged(self):
        page = self.page(self.make_order(REGULAR), "closing")
        self.assertIn('cancellation-disclosure__condition">僅限尚未領牌、尚未交付<', page)
        self.assertNotIn("僅限尚未過戶", page)


class HeroIdentifierTests(T481Base):
    def test_used_without_plate_or_identifier_says_not_filled(self):
        facts = hero_facts(self.page(self.create_used(), "allocation"))
        self.assertIn(f"<span>車牌號碼・引擎號碼／車身號碼</span><strong class=\"{PENDING}未填</strong>", facts)
        self.assertNotIn("配車後顯示", facts)

    def test_used_with_plate_only_says_not_filled(self):
        order = self.create_used(used_plate_number="ABC-1234")
        confirm_used_vehicle(order.pk, identifier="", actor_name="測試")
        facts = hero_facts(self.page(SalesOrder.objects.get(pk=order.pk), "allocation"))
        self.assertIn(f"<span>引擎號碼／車身號碼</span><strong class=\"{PENDING}未填</strong>", facts)
        self.assertNotIn("配車後顯示", facts)

    def test_used_identifier_still_shown(self):
        order = self.create_used()
        confirm_used_vehicle(order.pk, identifier="ABC-7654321", actor_name="測試")
        facts = hero_facts(self.page(SalesOrder.objects.get(pk=order.pk), "allocation"))
        self.assertIn(">ABC-7654321</strong>", facts)
        self.assertNotIn("未填", facts)

    def test_regular_unallocated_and_plate_only_unchanged(self):
        order = self.make_order(REGULAR)
        facts = hero_facts(self.page(order, "allocation"))
        self.assertIn(f"<span>車牌號碼・引擎號碼／車身號碼</span><strong class=\"{PENDING}配車後顯示</strong>", facts)
        SalesOrder.objects.filter(pk=order.pk).update(final_plate_number="NEW-0001")
        facts = hero_facts(self.page(SalesOrder.objects.get(pk=order.pk), "allocation"))
        self.assertIn(f"<span>引擎號碼／車身號碼</span><strong class=\"{PENDING}配車後顯示</strong>", facts)
        self.assertNotIn("未填", facts)


class RegistrationDoneNoteTests(T481Base):
    USED_TEXT = "過戶階段已完成，可進行後續收款與車輛交付作業。"
    REGULAR_TEXT = "領牌階段已完成，可進行後續收款與車輛交付作業。"

    def test_delivery_note_follows_the_step_name(self):
        used = self.finished(self.used_ready())
        regular = self.finished(self.regular_ready())
        self.assertTrue(used.can_deliver)
        self.assertTrue(regular.can_deliver)
        used_page, regular_page = self.page(used, "delivery"), self.page(regular, "delivery")
        self.assertIn(f"<p>{self.USED_TEXT}</p>", used_page)
        self.assertNotIn(self.REGULAR_TEXT, used_page)
        self.assertIn(f"<p>{self.REGULAR_TEXT}</p>", regular_page)
        self.assertNotIn(self.USED_TEXT, regular_page)

    def test_catalog_keys(self):
        key = "order_detail." + hashlib.sha256(self.USED_TEXT.encode()).hexdigest()[:12]
        self.assertEqual(key, "order_detail.cde060a50a17")
        self.assertEqual(catalog()[key]["default"], self.USED_TEXT)
        self.assertEqual(catalog()["order_detail.63bfa0623e10"]["default"], self.REGULAR_TEXT)


class IncentiveGroupTests(T481Base):
    USED_HINT = "中古車沒有原廠獎勵活動；強制險傭金不自動帶入，有代辦強制險再填"  # T-482 Q2=B 改規則（PM 同意）
    REGULAR_HINT = "依實際領牌日期套用車型版本"
    NOTES = ("沒有符合領牌日期的版本", "訂單成立日沒有符合的活動", "確認領牌時依實際領牌日重新判斷", "預先觸發（預估）")

    def group(self, page):
        return re.search(r'<div class="ledger-group ledger-group--incentive".*?<div class="ledger-rows">', page, re.S).group(0)

    def test_used_group_kept_with_new_hint_and_no_rule_note(self):
        for registered in (False, True):
            with self.subTest(registered=registered):
                order = self.used_ready()
                if registered:
                    order = self.finished(order)
                page = self.page(order, "finance")
                group = self.group(page)
                self.assertIn(f"獎勵與補助<small>{self.USED_HINT}</small>", group)
                self.assertNotIn(self.REGULAR_HINT, page)
                for note in self.NOTES:
                    self.assertNotIn(note, group)
                # 強制險傭金等列照常顯示、可以輸入
                for name in ("sales_bonus", "promotion_subsidy", "installment_interest_subsidy",
                             "insurance_commission", "credit_card_commission"):
                    self.assertIn(f'name="operations-{name}"', page)
                self.assertNotIn('class="ledger-group ledger-group--incentive" data-ledger-group hidden', page)

    def check_regular(self, registered):
        order = self.regular_ready()  # 每個測試只能建一次（示範店代碼唯一）
        if registered:
            order = self.finished(order)
        group = self.group(self.page(order, "finance"))
        self.assertIn(f"獎勵與補助<small>{self.REGULAR_HINT}</small>", group)
        self.assertIn('<p class="ledger-group__note">', group)
        self.assertIn("沒有符合領牌日期的版本" if registered else "訂單成立日沒有符合的活動", group)
        self.assertNotIn(self.USED_HINT, group)

    def test_regular_group_unchanged_before_registration(self):
        self.check_regular(registered=False)

    def test_regular_group_unchanged_after_registration(self):
        self.check_regular(registered=True)


class EstablishedNoteTests(T481Base):
    def test_order_step_note_follows_the_step_name(self):
        used_page = self.page(self.create_used(), "order")
        regular_page = self.page(self.make_order(REGULAR), "order")
        self.assertRegex(used_page, r'<p class="muted">訂單成立日期：[^<]*；過戶日期另行記錄。</p>')
        self.assertNotIn("領牌日期另行記錄", used_page)
        self.assertRegex(regular_page, r'<p class="muted">訂單成立日期：[^<]*；領牌日期另行記錄。</p>')
        self.assertNotIn("過戶日期另行記錄", regular_page)

    NEW = ('訂單成立日期：首次儲存成立當日；<span data-conditional="new-vehicle">領牌</span>'
           '<span data-conditional="used-vehicle" hidden>過戶</span>日期另行記錄。')
    USED = ('訂單成立日期：首次儲存成立當日；<span data-conditional="new-vehicle" hidden>領牌</span>'
            '<span data-conditional="used-vehicle">過戶</span>日期另行記錄。')

    def test_create_page_defaults_to_new_car_wording(self):
        page = self.client.get(reverse("order_create"), {"classic": "1"}).content.decode()
        self.assertIn(self.NEW, page)
        page = self.client.get(reverse("order_create")).content.decode()  # 精靈
        self.assertIn(self.NEW, page)

    def test_create_page_redisplayed_as_used_renders_transfer_wording(self):
        data = self.used_data(owner_name="", _submission_key=str(uuid.uuid4()))
        response = self.client.post(reverse("order_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(SalesOrder.objects.exists())
        page = response.content.decode()
        self.assertIn(self.USED, page)
        self.assertNotIn(self.NEW, page)

    def test_wizard_draft_of_used_order_renders_transfer_wording(self):
        draft = OrderDraft.objects.create(owner_account=self.admin, data={"transaction_type": USED},
                                          created_by="admin", updated_by="admin")
        page = self.client.get(reverse("order_create"), {"draft": str(draft.pk)}).content.decode()
        self.assertIn(self.USED, page)
        draft = OrderDraft.objects.create(owner_account=self.admin, data={"transaction_type": REGULAR},
                                          created_by="admin", updated_by="admin")
        page = self.client.get(reverse("order_create"), {"draft": str(draft.pk)}).content.decode()
        self.assertIn(self.NEW, page)


class ExceptionCloseTests(T481Base):
    NOTE_ID = 'id="used-after-transfer-note"'
    NOTE = ("中古車已過戶，系統沒有對應的結案流程：沒有庫存車可以釋回，不能用「例外結案」；"
            "過戶後也不能登記取消。遇到這種情況請洽 admin。")

    def test_used_without_stock_vehicle_shows_note_instead_of_dead_end(self):
        order = self.finished(self.used_ready())
        response = self.response(order, "closing")
        self.assertIsNone(response.context["exception_close_form"])
        self.assertEqual(response.context["exception_close_blockers"], [])
        page = response.content.decode()
        self.assertIn(self.NOTE_ID, page)
        self.assertIn("<h2>過戶後客戶不再交車</h2>", page)
        self.assertIn(f"<p>{self.NOTE}</p>", page)
        self.assertNotIn('id="exception-close"', page)
        self.assertNotIn("領牌後棄單（例外結案）", page)

    def test_used_with_stock_vehicle_and_regular_keep_exception_close(self):
        regular = self.finished(self.regular_ready())
        old_used = self.make_order(REGULAR)
        old_used.allocate(self.stock_vehicle(old_used))
        SalesOrder.objects.filter(pk=old_used.pk).update(transaction_type=USED, registration_date=TODAY,
                                                          final_plate_number="OLD-0001")
        old_used = self.finished(SalesOrder.objects.get(pk=old_used.pk))
        self.assertFalse(old_used.skips_inventory_allocation)
        for order in (regular, old_used):
            with self.subTest(order=order.transaction_type):
                response = self.response(order, "closing")
                self.assertIsNotNone(response.context["exception_close_form"])
                page = response.content.decode()
                self.assertIn('id="exception-close"', page)
                self.assertIn("領牌後棄單（例外結案）", page)
                self.assertNotIn(self.NOTE_ID, page)

    def test_note_only_after_transfer_and_before_delivery(self):
        before_transfer = self.page(self.used_ready(), "closing")
        self.assertNotIn(self.NOTE_ID, before_transfer)
        self.assertIn("訂單取消與退款", before_transfer)
        delivered = self.finished(self.used_ready())
        SalesOrder.objects.filter(pk=delivered.pk).update(status=SalesOrder.Status.COMPLETED,
                                                           delivered_at=timezone.now())
        page = self.page(SalesOrder.objects.get(pk=delivered.pk), "closing")
        self.assertNotIn(self.NOTE_ID, page)
        self.assertIn("確認結案", page)
