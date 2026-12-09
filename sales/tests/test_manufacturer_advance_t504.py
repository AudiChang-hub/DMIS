"""T-504：原廠代墊／代轉每筆的「備註」與勾選框對齊（使用者選方案 A＋直接輸入自動儲存）。

- 備註存在 ManufacturerAdvance.note（migration 只 AddField、db_default=""），訂單頁那一列與營運總表側邊卡片讀寫同一個欄位。
- 權限比照兩個勾選框（order_finance operate）；送出帶畫面上次存好的內容，別處剛改過回 409 與最新內容。
- 每次改動記一筆處理紀錄（OrderEvent）；沒有權限的人只看文字，沒有備註時不輸出任何元素。
- 勾選框還沒有日期那一行時只占一列（對齊用的 CSS 規則）。
測試資料一律明顯虛構。
"""
import re
from importlib import import_module
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import ManufacturerAdvance, OrderEvent
from sales.tests.test_manufacturer_advance_t334 import XHR, AdvanceTestBase

NOTE = "虛構備註：原廠說月底一起撥"


class NoteTestBase(AdvanceTestBase):
    def note(self, item, text, expected=None):
        data = {"note": text}
        if expected is not None:
            data["expected"] = expected
        return self.client.post(reverse("manufacturer_advance_note", args=[item.pk]), data, **XHR)

    def item(self):
        return self.add(self.make_order(owner_name="虛構客人庚"), campaign_name="虛構備註活動", amount="1500")

    def drawer(self):
        response = self.client.get(reverse("manufacturer_advance_list") + "?view=all&fragment=panel")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def order_page(self, item):
        response = self.client.get(reverse("order_detail", args=[item.order_id]) + "?tab=finance")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def memo(self, html, item, scope):
        match = re.search(rf'<div class="advance-memo[^"]*" data-advance-memo>\s*<label[^>]*for="advance-note-{scope}-{item.pk}"'
                          rf'.*?</textarea>', html, re.S)
        self.assertIsNotNone(match, f"找不到 {scope} 的備註輸入框")
        return match.group(0)


class NoteWriteTests(NoteTestBase):
    def test_write_saves_and_returns_state(self):
        item = self.item()
        response = self.note(item, f"  {NOTE}\r\n第二行  ", expected="")
        self.assertEqual(response.status_code, 200, response.content.decode())
        payload = response.json()
        self.assertTrue(payload["changed"])
        item.refresh_from_db()
        self.assertEqual(item.note, f"{NOTE}\n第二行")
        self.assertEqual(payload["items"][0]["note"], item.note)

    def test_same_text_is_not_a_change(self):
        item = self.item()
        self.note(item, NOTE, expected="")
        events = OrderEvent.objects.filter(order=item.order).count()
        response = self.note(item, f"{NOTE} ", expected=NOTE)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["changed"])
        self.assertEqual(OrderEvent.objects.filter(order=item.order).count(), events)

    def test_too_long_is_rejected(self):
        item = self.item()
        response = self.note(item, "虛" * 201, expected="")
        self.assertEqual(response.status_code, 400)
        item.refresh_from_db()
        self.assertEqual(item.note, "")

    def test_conflict_returns_latest_note(self):
        item = self.item()
        self.note(item, "別處先寫的內容", expected="")
        response = self.note(item, NOTE, expected="")  # 畫面上次看到的是空白
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["items"][0]["note"], "別處先寫的內容")
        item.refresh_from_db()
        self.assertEqual(item.note, "別處先寫的內容")

    def test_event_records_add_change_and_clear(self):
        item = self.item()
        self.note(item, NOTE, expected="")
        self.note(item, "改過的備註", expected=NOTE)
        self.note(item, "", expected="改過的備註")
        events = list(OrderEvent.objects.filter(order=item.order, event_type="manufacturer_advance")
                      .order_by("created_at", "pk").values_list("description", "actor_name"))[-3:]
        self.assertEqual([text for text, _ in events], [
            f"原廠代墊／代轉「虛構備註活動」新增備註「{NOTE}」",
            f"原廠代墊／代轉「虛構備註活動」備註「{NOTE}」改成「改過的備註」",
            "原廠代墊／代轉「虛構備註活動」清除備註（原為「改過的備註」）",
        ])
        self.assertTrue(all(actor for _, actor in events))

    def test_long_note_is_clipped_in_event(self):
        item = self.item()
        self.note(item, "長" * 120, expected="")
        text = OrderEvent.objects.filter(order=item.order, event_type="manufacturer_advance").latest("pk").description
        self.assertIn("長" * 40 + "…", text)
        self.assertNotIn("長" * 41, text)


class NoteDisplayTests(NoteTestBase):
    def test_both_screens_show_the_same_note(self):
        item = self.item()
        self.note(item, NOTE, expected="")
        url = reverse("manufacturer_advance_note", args=[item.pk])
        drawer_memo = self.memo(self.drawer(), item, "d")
        order_memo = self.memo(self.order_page(item), item, "o")
        for memo in (drawer_memo, order_memo):
            self.assertIn(f">{NOTE}</textarea>", memo)
            self.assertIn(f'data-url="{url}"', memo)
            self.assertIn('maxlength="200"', memo)

    def test_editor_sees_empty_input_with_prompt(self):
        item = self.item()
        memo = self.memo(self.drawer(), item, "d")
        self.assertIn("advance-memo is-empty", memo)
        self.assertIn('placeholder="＋ 新增備註"', memo)

    def test_drawer_query_count_unchanged_by_notes(self):
        first = self.item()
        self.note(first, NOTE, expected="")
        self.drawer()
        with CaptureQueriesContext(connection) as one:
            self.drawer()
        for index in range(4):
            extra = self.item()
            if index % 2:
                self.note(extra, f"虛構備註 {index}", expected="")
        with CaptureQueriesContext(connection) as many:
            html = self.drawer()
        self.assertEqual(html.count("data-advance-memo"), 5)
        self.assertEqual(len(many), len(one), [q["sql"] for q in many.captured_queries])


class NotePermissionTests(NoteTestBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        User = get_user_model()
        cls.viewer = User.objects.create_user("t504-viewer", password="Test-Only-123")
        UserAccessState.objects.create(user=cls.viewer, configured=True)
        for key in ("orders", "work", "dashboard"):
            ScreenAccessGrant.objects.create(user=cls.viewer, screen_key=key, view=True, operate=True)
        ScreenAccessGrant.objects.create(user=cls.viewer, screen_key="order_finance", view=True, operate=False)

    def test_view_only_gets_403_and_cannot_write(self):
        item = self.item()
        self.client.force_login(self.viewer)
        self.assertEqual(self.note(item, NOTE, expected="").status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.note, "")

    def test_view_only_without_note_has_no_element(self):
        item = self.item()
        self.client.force_login(self.viewer)
        for html in (self.drawer(), self.order_page(item)):
            self.assertNotIn("data-advance-memo", html)
            self.assertNotIn("advance-memo", html)
            self.assertNotIn("data-advance-note-input", html)

    def test_view_only_with_note_sees_text_only(self):
        item = self.item()
        ManufacturerAdvance.objects.filter(pk=item.pk).update(note=NOTE)
        self.client.force_login(self.viewer)
        for html in (self.drawer(), self.order_page(item)):
            self.assertIn(f'<span class="advance-memo__text">{NOTE}</span>', html)
            self.assertNotIn("data-advance-note-input", html)


class SchemaAndStyleTests(NoteTestBase):
    def test_migration_only_adds_note_with_db_default(self):
        migration = import_module("sales.migrations.0240_t504_manufacturer_advance_note").Migration
        self.assertEqual([type(op).__name__ for op in migration.operations], ["AddField"])
        field = migration.operations[0].field
        self.assertEqual((migration.operations[0].model_name, migration.operations[0].name), ("manufactureradvance", "note"))
        self.assertEqual(field.db_default, "")
        self.assertEqual(field.max_length, 200)

    def test_checkbox_alignment_rule_exists(self):
        css = (Path(settings.BASE_DIR) / "static/css/manufacturer-advance.css").read_text(encoding="utf-8")
        self.assertIn(".advance-check input[type=checkbox] { grid-row: 1 / span 2;", css)
        self.assertRegex(css, r"\.advance-check:has\(\.advance-check__meta:empty\) input\[type=checkbox\] \{ grid-row: auto; \}")
