"""T-447 補助卡分「新車主」「舊車主與舊車」兩區（使用者 2026-12-07 選 A 並要求分區）。

- 三種情況（沒有汰舊、有汰舊同一人、有汰舊不同人）用同一套分區，新車主區在上。
- 新車主區：身分證正反面預覽下訂附件（唯讀、不給上傳），右邊是新車主姓名、證號、電話；新車主存摺｜撥款帳戶，同一人時是合併列。
- 舊車主與舊車區：同一人（含沒有汰舊）時開頭只放一行說明；不同人時是舊車主身分證正反面、舊車主存摺｜舊車主銀行與帳號；最後是舊車與報廢三列。
- 沒有汰舊時「補助文件」清單是空的，下面直接接「其他補助文件」。
- 只搬位置：每個欄位整頁一份、照頁面送出的自動儲存不會改到任何資料。
示範資料都是假的。
"""
import re
from html.parser import HTMLParser

from django.core.files.base import ContentFile
from django.urls import reverse

from sales.models import OrderOperationsProfile, SalesOrder, SubsidyItem, SubsidyProgram
from sales.tests.test_subsidy_doc_layout_t428 import T428Helpers

OLD_BANK, OLD_ACCOUNT = "示範舊車主銀行", "000000000222"
NOTE = "舊車主與新車主同一人，證件與存摺見上方「新車主」"
SUBSIDY_FIELDS = ("old_owner_name", "old_owner_id_number", "old_owner_phone", "trade_in_plate")
OPS_FIELDS = ("operations-bank_name", "operations-remittance_account", "operations-old_vehicle_engine_number",
              "operations-old_vehicle_brand", "operations-old_vehicle_displacement_cc",
              "operations-old_vehicle_manufactured_on", "operations-scrapped_on", "operations-recycled_on")


class FormFields(HTMLParser):
    """收集某個表單會送出的欄位：表單裡的欄位，加上用 form 屬性歸到這個表單的欄位（跟瀏覽器一樣）。"""

    def __init__(self, form_id):
        super().__init__()
        self.form_id, self.inside, self.data = form_id, 0, []
        self.select, self.textarea = None, None

    def owned(self, attrs):
        return attrs.get("form") == self.form_id or (self.inside and not attrs.get("form"))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.inside = 1 if attrs.get("id") == self.form_id else 0
        elif tag == "input" and attrs.get("name") and self.owned(attrs) and "disabled" not in attrs:
            kind = attrs.get("type", "text")
            if kind in {"checkbox", "radio"}:
                if "checked" in attrs:
                    self.data.append((attrs["name"], attrs.get("value", "on")))
            elif kind not in {"file", "submit", "button"}:
                self.data.append((attrs["name"], attrs.get("value", "")))
        elif tag == "select" and attrs.get("name") and self.owned(attrs):
            self.select = [attrs["name"], None]
        elif tag == "option" and self.select is not None and ("selected" in attrs or self.select[1] is None):
            self.select[1] = attrs.get("value", "") if "selected" in attrs or self.select[1] is None else self.select[1]
        elif tag == "textarea" and attrs.get("name") and self.owned(attrs):
            self.textarea = [attrs["name"], ""]

    def handle_data(self, data):
        if self.textarea is not None:
            self.textarea[1] += data

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = 0
        elif tag == "select" and self.select is not None:
            self.data.append((self.select[0], self.select[1] or ""))
            self.select = None
        elif tag == "textarea" and self.textarea is not None:
            self.data.append(tuple(self.textarea))
            self.textarea = None


class T447Helpers(T428Helpers):
    CASES = ("none", "same", "different")

    def make_case(self, case):
        order = self.trade_in_order(different=case == "different", trade_in=case != "none")
        OrderOperationsProfile.objects.filter(order=order).update(
            old_owner_bank_name=OLD_BANK, old_owner_remittance_account=OLD_ACCOUNT, old_vehicle_brand="示範廠牌",
            old_vehicle_engine_number="DEMO 0001")
        SalesOrder.objects.filter(pk=order.pk).update(trade_in_plate="ABC-0000")
        if case != "none":
            # 有汰舊類補助項目，存補助資料時才會照常維持「有汰舊」（汰舊由補助推導，T-80／T-81）。
            program, _ = SubsidyProgram.objects.get_or_create(
                name="汰舊換新（示範）", defaults={"category": "environment", "requires_old_vehicle": True})
            SubsidyItem.objects.create(order=order, program=program, category="environment", item_name=program.name,
                                       expected_amount=5000)
        order.refresh_from_db()
        order.id_front.save("front.png", ContentFile(b"\x89PNG-demo-front"), save=True)
        return order

    def group(self, html, name):
        card = self.card(html)
        self.assertIn(f'data-tradein-group="{name}"', card)
        chunk = card.split(f'data-tradein-group="{name}"', 1)[1]
        return chunk.split('data-tradein-group="old"', 1)[0] if name == "new" else chunk

    def row_tag(self, html, document_type):
        return re.search(rf'<div class="tradein-doc"[^>]*data-tradein-doc="{document_type}"[^>]*>', html).group(0)


class SectionLayoutTests(T447Helpers):
    def test_new_owner_section_on_top_in_every_case(self):
        self.login_admin()
        for case in self.CASES:
            with self.subTest(case):
                order = self.make_case(case)
                html = self.page(order)
                card = self.card(html)
                self.assertLess(card.index(">新車主</h4>"), card.index(">舊車主與舊車</h4>"))
                new = self.group(html, "new")
                self.assertEqual(re.findall(r'data-tradein-doc="([a-z_]+)"', new)[:2], ["new_owner_id_front", "new_owner_id_back"])
                # 新車主身分證只預覽下訂附件，不給上傳；右邊是新車主資料（唯讀）。
                front = self.pair(html, "new_owner_id_front")
                self.assertIn(reverse("protected_media", args=["order", order.pk, "id_front"]), front)
                self.assertNotIn('name="document_type"', front)
                self.assertIn("要更換請到「車主與證件」", front)
                self.assertNotIn('name="document_type"', self.pair(html, "new_owner_id_back"))
                # 撥款帳戶在新車主區，整頁一組。
                self.assertIn('name="operations-bank_name"', new)
                self.assertEqual(html.count('name="operations-bank_name"'), 1)
                # 舊車與報廢三列在舊車主與舊車區。
                old = self.group(html, "old")
                for document_type in ("old_vehicle_registration", "scrap_certificate", "recycling_receipt"):
                    self.assertIn(f'data-tradein-doc="{document_type}"', old)
                self.assertIn('name="trade_in_plate"', self.pair(html, "old_vehicle_registration"))

    def test_same_owner_and_no_trade_in_show_one_line_note(self):
        self.login_admin()
        for case in ("none", "same"):
            with self.subTest(case):
                html = self.page(self.make_case(case))
                old = self.group(html, "old")
                self.assertRegex(old, rf"data-old-owner-same><strong>{re.escape(NOTE)}</strong>")
                for document_type in ("old_owner_id_front", "old_owner_id_back"):
                    self.assertIn("data-old-owner-field hidden", self.row_tag(old, document_type))
                self.assertNotIn('name="document_type" value="old_owner_id_front"', self.card(html))

    def test_same_owner_merged_bankbook_in_new_section_and_list_unchanged(self):
        self.login_admin()
        html = self.page(self.make_case("same"))
        new, old = self.group(html, "new"), self.group(html, "old")
        self.assertIn('data-tradein-doc="old_owner_bankbook"', new)
        self.assertNotIn('data-tradein-doc="old_owner_bankbook"', old)
        self.assertIn("存摺封面（新舊車主同一人）", self.pair(html, "old_owner_bankbook"))
        # 清單照 T-428 留舊車主身分證正反面（沿用下訂附件），這次不改。
        self.assertEqual(self.list_types(html), ["old_owner_id_front", "old_owner_id_back"])

    def test_different_owner_rows_in_old_section(self):
        self.login_admin()
        html = self.page(self.make_case("different"))
        new, old = self.group(html, "new"), self.group(html, "old")
        self.assertIn("data-old-owner-same hidden", old)
        self.assertEqual(re.findall(r'data-tradein-doc="(old_owner_[a-z_]+)"', old),
                         ["old_owner_id_front", "old_owner_id_back", "old_owner_bankbook"])
        self.assertNotIn('data-tradein-doc="old_owner_bankbook"', new)
        self.assertIn('data-tradein-doc="new_owner_bankbook"', new)
        self.assertIn('name="operations-old_owner_bank_name"', self.pair(html, "old_owner_bankbook"))
        self.assertIn('name="old_owner_name"', self.pair(html, "old_owner_id_front"))
        self.assertEqual(self.list_types(html), ["owner_declaration"])

    def test_no_trade_in_list_is_empty_but_real_uploads_stay(self):
        self.login_admin()
        order = self.make_case("none")
        html = self.page(order)
        self.assertEqual(self.list_types(html), [])
        self.assertNotIn("old_owner_bank_name", self.card(html))
        # 之前上傳過的舊車主文件不會看不到：留在清單。
        self.add_document(order, "old_owner_id_front")
        self.assertEqual(self.list_types(self.page(order)), ["old_owner_id_front"])

    def test_every_field_once_with_its_value(self):
        self.login_admin()
        for case in self.CASES:
            with self.subTest(case):
                html = self.page(self.make_case(case))
                for name in SUBSIDY_FIELDS + OPS_FIELDS:
                    self.assertEqual(html.count(f'name="{name}"'), 1, name)
                self.assertIn('value="ABC-0000"', re.search(r'<input[^>]*name="trade_in_plate"[^>]*>', html).group(0))
                bank_fields = html.count('name="operations-old_owner_bank_name"')
                self.assertEqual(bank_fields, 0 if case == "none" else 1)

    def test_toggle_script_moves_old_bankbook_row_between_sections(self):
        from pathlib import Path
        script = Path("static/js/subsidy-items.js").read_text(encoding="utf-8")
        self.assertIn('[data-tradein-doc="old_owner_bankbook"]', script)
        self.assertIn("data-tradein-group-docs", script)


class AutosaveKeepsDataTests(T447Helpers):
    """照頁面上的欄位送出自動儲存，資料都不變（有汰舊的單、舊車主資料、舊車主帳號、撥款帳戶、舊車資料）。"""

    def post_page_form(self, order, form_id, url, **changes):
        parser = FormFields(form_id)
        parser.feed(self.page(order))
        data = {}
        for name, value in parser.data:
            data.setdefault(name, []).append(value)
        data.update({name: [value] for name, value in changes.items()})
        response = self.client.post(url, data)
        self.assertLess(response.status_code, 400)
        return data

    def test_subsidy_and_operations_autosave_keep_values(self):
        self.login_admin()
        for case in self.CASES:
            with self.subTest(case):
                order = self.make_case(case)
                before_order = SalesOrder.objects.values(
                    "old_owner_name", "old_owner_id_number", "old_owner_phone", "trade_in_plate",
                    "is_trade_in_subsidy", "old_owner_same_as_owner").get(pk=order.pk)
                before_ops = OrderOperationsProfile.objects.values(
                    "bank_name", "remittance_account", "old_owner_bank_name", "old_owner_remittance_account",
                    "old_vehicle_brand", "old_vehicle_engine_number").get(order=order)
                # 每次各改一個值，確認這次送出真的有存進去（不是驗證失敗沒存），其他值都不能變。
                sent = self.post_page_form(order, "subsidy-data-form", reverse("subsidy_data_update", args=[order.pk]),
                                           trade_in_plate="ABC-0001")
                self.assertIn("old_owner_name", sent)
                order.refresh_from_db()
                self.post_page_form(order, "ops-subsidy-form", reverse("order_operations", args=[order.pk]),
                                    **{"operations-bank_name": "示範銀行改"})
                order.refresh_from_db()
                self.post_page_form(order, "ops-old-vehicle-form", reverse("order_operations", args=[order.pk]),
                                    **{"operations-old_vehicle_brand": "示範廠牌改"})
                before_order["trade_in_plate"] = "ABC-0001"
                before_ops.update(bank_name="示範銀行改", old_vehicle_brand="示範廠牌改")
                after_order = SalesOrder.objects.values(*before_order).get(pk=order.pk)
                after_ops = OrderOperationsProfile.objects.values(*before_ops).get(order=order)
                if case != "different":
                    # 同一人（含沒有汰舊）時舊車主姓名、證號照現行規則帶新車主的（T-84，表單初值），跟 T-447 前一樣。
                    before_order.update(old_owner_name=order.owner_name, old_owner_id_number=order.owner_id_number)
                self.assertEqual(after_order, before_order)
                self.assertEqual(after_ops, before_ops)
