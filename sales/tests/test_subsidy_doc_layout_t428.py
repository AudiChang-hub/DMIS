"""T-428 補助頁舊車主證件、存摺、舊車文件改成左圖右文（使用者 2026-12-04）。

- 版型 A：一張圖一列。舊車主身分證正面｜姓名、證號；反面｜電話；存摺封面｜撥款銀行與匯款帳戶。
- 舊車資料跟著文件走：行照｜車牌、引擎號碼、廠牌、排氣量、出廠年月；報廢證明｜報廢日期；回收管制聯｜回收日期。
- 撥款欄位「搬」到存摺旁（不是重複）：同一頁只輸出一組，權限不變；「補助申請項目」標題列不再放。
- 題 4 b＝B：新車主存摺封面一律搬進卡片；同一人時新舊兩本合成一列（舊 → 新 → 下訂附件）。
- 上傳類型與「已上傳 n／m」件數不變；卡片移到補助自動儲存表單外，欄位用 form 屬性歸回原表單。
示範資料都是假的。
"""
import hashlib
import re
import tempfile
from html.parser import HTMLParser
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import override_settings
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import OrderIntakeAttachment, OrderOperationsProfile, SalesOrder, SubsidyDocument
from sales.tests.test_subsidy_layout_t85_88 import SubsidyPageHelpers
from sales.tests.order_form_page import order_form_text

CARD_TYPES_DIFFERENT = [
    "old_owner_id_front", "old_owner_id_back", "old_owner_bankbook", "new_owner_bankbook",
    "old_vehicle_registration", "scrap_certificate", "recycling_receipt",
]
FORM_ID = "subsidy-data-form"


class FormNesting(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.max_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "form":
            self.depth += 1
            self.max_depth = max(self.max_depth, self.depth)

    def handle_endtag(self, tag):
        if tag == "form":
            self.depth -= 1


class T428Helpers(SubsidyPageHelpers):
    def setUp(self):
        super().setUp()
        media = tempfile.TemporaryDirectory()
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(media.cleanup)

    def trade_in_order(self, *, different, trade_in=True):
        order, _vehicle = self.make_order()
        values = {"is_trade_in_subsidy": trade_in, "old_owner_same_as_owner": not different}
        if different:
            values.update(old_owner_name="陳樣本", old_owner_id_number="Z900000002", old_owner_phone="0900000002")
        SalesOrder.objects.filter(pk=order.pk).update(**values)
        OrderOperationsProfile.objects.filter(order=order).update(bank_name="示範銀行測試分行", remittance_account="000000000111")
        order.refresh_from_db()
        return order

    def add_document(self, order, document_type, name=None):
        name = name or f"{document_type}.png"
        document = SubsidyDocument(order=order, document_type=document_type, name=name, uploaded_by="示範")
        document.file.save(name, ContentFile(b"\x89PNG-demo-" + document_type.encode()), save=False)
        document.save()
        return document

    def add_intake(self, order, kind):
        data = b"demo-" + kind.encode()
        attachment = OrderIntakeAttachment(order=order, kind=kind, uploaded_by=self.user, name=f"{kind}.png", checksum=hashlib.sha256(data).hexdigest())
        attachment.file.save(f"{kind}.png", ContentFile(data), save=False)
        attachment.save()
        return attachment

    def card(self, html):
        self.assertIn("data-tradein-card", html)
        return html.split("data-tradein-card", 1)[1].split('id="subsidy-documents"', 1)[0]

    def doc_list(self, html):
        return html.split('id="subsidy-documents"', 1)[1].split("other-subsidy-documents", 1)[0]

    def pair(self, html, document_type):
        card = self.card(html)
        marker = f'data-tradein-doc="{document_type}"'
        self.assertIn(marker, card, document_type)
        chunk = card.split(marker, 1)[1]
        return re.split(r'data-tradein-doc="|</section>', chunk, maxsplit=1)[0]

    def card_types(self, html):
        return re.findall(r'data-tradein-doc="([a-z_]+)"', self.card(html))

    def list_types(self, html):
        return re.findall(r'name="document_type" value="([a-z_]+)"', self.doc_list(html))


class DifferentOwnerLayoutTests(T428Helpers):
    def test_seven_documents_pair_with_their_text_in_the_card(self):
        self.login_admin()
        order = self.trade_in_order(different=True)
        html = self.page(order)
        # T-447（使用者 2026-12-07）：卡片分兩區，新車主區（身分證預覽、新車主存摺）在上，舊車主與舊車在下。
        self.assertEqual(self.card_types(html), ["new_owner_id_front", "new_owner_id_back", "new_owner_bankbook",
                                                 "old_owner_id_front", "old_owner_id_back", "old_owner_bankbook",
                                                 "old_vehicle_registration", "scrap_certificate", "recycling_receipt"])
        front = self.pair(html, "old_owner_id_front")
        self.assertIn('name="old_owner_name"', front)
        self.assertIn('name="old_owner_id_number"', front)
        self.assertNotIn('name="old_owner_phone"', front)
        self.assertIn('name="old_owner_phone"', self.pair(html, "old_owner_id_back"))
        # 追加（使用者 2026-12-04 選 B）：不同人時撥款帳戶是新車主的，搬到新車主存摺封面旁；舊車主存摺旁是舊車主銀行與帳號。
        bankbook = self.pair(html, "new_owner_bankbook")
        self.assertIn("撥款銀行與匯款帳戶", bankbook)
        self.assertIn('name="operations-bank_name"', bankbook)
        self.assertIn('name="operations-remittance_account"', bankbook)
        self.assertIn("新車主存摺封面", bankbook)
        self.assertNotIn('name="operations-bank_name"', self.pair(html, "old_owner_bankbook"))
        registration = self.pair(html, "old_vehicle_registration")
        names = re.findall(r'name="(trade_in_plate|operations-[a-z_]+)"', registration)
        self.assertEqual(names, ["trade_in_plate", "operations-old_vehicle_engine_number", "operations-old_vehicle_brand",
                                 "operations-old_vehicle_displacement_cc", "operations-old_vehicle_manufactured_on"])
        self.assertEqual(re.findall(r'name="(operations-[a-z_]+)"', self.pair(html, "scrap_certificate")), ["operations-scrapped_on"])
        self.assertEqual(re.findall(r'name="(operations-[a-z_]+)"', self.pair(html, "recycling_receipt")), ["operations-recycled_on"])

    def test_list_keeps_only_declaration_and_upload_types_unchanged(self):
        self.login_admin()
        order = self.trade_in_order(different=True)
        html = self.page(order)
        self.assertEqual(self.list_types(html), ["owner_declaration"])
        for document_type in CARD_TYPES_DIFFERENT:
            self.assertIn(f'name="document_type" value="{document_type}"', self.pair(html, document_type))
        uploaded, expected = order.subsidy_document_progress()
        self.assertIn(f"補助文件已上傳 {uploaded}／{expected}", html)
        self.assertEqual(expected, 7)

    def test_uploaded_document_shows_preview_delete_and_replace_in_card(self):
        self.login_admin()
        order = self.trade_in_order(different=True)
        document = self.add_document(order, "old_owner_id_front")
        front = self.pair(self.page(order), "old_owner_id_front")
        self.assertIn(f"/{document.pk}/", front)
        self.assertIn("data-preview-name", front)
        self.assertIn("確定刪除這份補助文件嗎？", front)
        self.assertIn("替換", front)
        self.assertIn('id="tradein-doc-old_owner_id_front"', front)
        self.assertIn("data-inplace-region", front)

    def test_reused_intake_bankbook_tagged(self):
        self.login_admin()
        order = self.trade_in_order(different=True)
        self.add_intake(order, "old_bankbook")
        bankbook = self.pair(self.page(order), "old_owner_bankbook")
        self.assertIn("沿用下訂附件", bankbook)
        self.assertIn("建立訂單時上傳的「舊車主存摺封面」；按「拍照／上傳」可另傳一份取代", bankbook)


class SameOwnerLayoutTests(T428Helpers):
    def test_merged_bankbook_row_and_list_drops_reused_id_cards(self):
        self.login_admin()
        order = self.trade_in_order(different=False)
        self.add_intake(order, "owner_bankbook")
        html = self.page(order)
        bankbook = self.pair(html, "old_owner_bankbook")
        self.assertIn("存摺封面（新舊車主同一人）", bankbook)
        self.assertIn("沿用下訂附件", bankbook)
        self.assertIn("建立訂單時上傳的「車主存摺封面」；按「拍照／上傳」可另傳一份取代", bankbook)
        self.assertIn('name="operations-bank_name"', bankbook)
        # 按「拍照／上傳」存成舊車主存摺封面：件數照現行規則（同一人時應備的是舊車主存摺封面）。
        self.assertIn('name="document_type" value="old_owner_bankbook"', bankbook)
        # T-466：同一人時沿用的舊車主身分證就是新車主區的車主身分證，清單不再重複列（原本留這兩格）。
        self.assertEqual(self.list_types(html), [])
        self.assertNotIn("new_owner_bankbook", self.doc_list(html))
        uploaded, expected = order.subsidy_document_progress()
        self.assertIn(f"補助文件已上傳 {uploaded}／{expected}", html)
        self.assertEqual(expected, 6)

    def test_merged_row_display_order_old_then_new_then_intake(self):
        self.login_admin()
        order = self.trade_in_order(different=False)
        self.add_intake(order, "owner_bankbook")
        new = self.add_document(order, "new_owner_bankbook", "new_book.png")
        bankbook = self.pair(self.page(order), "old_owner_bankbook")
        self.assertIn("new_book.png", bankbook)
        self.assertNotIn("沿用下訂附件", bankbook)
        self.assertIn(f"/{new.pk}/", bankbook)
        self.add_document(order, "old_owner_bankbook", "old_book.png")
        bankbook = self.pair(self.page(order), "old_owner_bankbook")
        self.assertIn("old_book.png", bankbook)
        self.assertNotIn("new_book.png", bankbook)

    def test_different_only_rows_are_hidden_without_duplicate_upload_forms(self):
        self.login_admin()
        order = self.trade_in_order(different=False)
        html = self.page(order)
        for document_type in ("old_owner_id_front", "old_owner_id_back", "new_owner_bankbook"):
            row = re.search(rf'<div class="tradein-doc"[^>]*data-tradein-doc="{document_type}"[^>]*>', html).group(0)
            self.assertIn("data-old-owner-field hidden", row)
            self.assertNotIn("name=\"document_type\"", self.pair(html, document_type))
        # 補助步驟裡每種文件類型只有一個上傳表單（附件分頁的文件格另計，不在這次範圍）。
        panel = html.split('id="panel-subsidy"', 1)[1].split('<section class="order-step', 1)[0]
        self.assertEqual(panel.count('name="document_type" value="old_owner_bankbook"'), 1)
        # T-466：同一人時舊車主身分證正反面不再列在清單，補助步驟裡沒有它們的上傳表單（勾「不同人」存好後卡片原地換新才出現）。
        for document_type in ("old_owner_id_front", "old_owner_id_back"):
            self.assertEqual(panel.count(f'name="document_type" value="{document_type}"'), 0, document_type)


class NoTradeInLayoutTests(T428Helpers):
    def test_new_owner_bankbook_moves_into_card_with_payout(self):
        self.login_admin()
        order = self.trade_in_order(different=False, trade_in=False)
        self.add_intake(order, "owner_bankbook")
        html = self.page(order)
        self.assertIn("沒有汰舊類時，舊車主與舊車可以留空；撥款帳戶照常填寫", html)
        self.assertNotIn("補助項目沒有汰舊類時，這裡可以留空", order_form_text(html))
        # T-447（使用者 2026-12-07）：沒有汰舊時也分兩區、左圖右文；舊車主各列收起（同一人），舊車文件三列搬進卡片。
        self.assertEqual(self.card_types(html), ["new_owner_id_front", "new_owner_id_back", "new_owner_bankbook",
                                                 "old_owner_id_front", "old_owner_id_back",
                                                 "old_vehicle_registration", "scrap_certificate", "recycling_receipt"])
        bankbook = self.pair(html, "new_owner_bankbook")
        self.assertIn("新車主存摺封面（選填）", bankbook)
        self.assertIn("沿用下訂附件", bankbook)
        self.assertIn('name="operations-bank_name"', bankbook)
        self.assertIn('name="document_type" value="new_owner_bankbook"', bankbook)
        self.assertNotIn("new_owner_bankbook", self.list_types(html))
        # 清單空了：舊車主證件、存摺的「沿用」是新車主的下訂附件，不再列；舊車文件在卡片裡。
        self.assertEqual(self.list_types(html), [])
        # 舊車與報廢不再是四欄格，跟著行照、報廢證明、回收管制聯排。
        self.assertNotIn("tradein-card__vehicle", html)
        self.assertIn('name="trade_in_plate"', self.pair(html, "old_vehicle_registration"))


class PayoutAndFormOwnershipTests(T428Helpers):
    def assert_single_payout(self, html):
        self.assertEqual(html.count('name="operations-bank_name"'), 1)
        self.assertEqual(html.count('name="operations-remittance_account"'), 1)
        head = html.split('<div class="subsidy-items__head">', 1)[1].split("data-form-list", 1)[0]
        self.assertNotIn("subsidy-payout", head)
        self.assertNotIn("operations-bank_name", head)

    def test_payout_output_once_in_every_case(self):
        self.login_admin()
        for different, trade_in in ((True, True), (False, True), (False, False)):
            with self.subTest(different=different, trade_in=trade_in):
                self.assert_single_payout(self.page(self.trade_in_order(different=different, trade_in=trade_in)))

    def test_card_is_outside_subsidy_form_and_fields_belong_to_it(self):
        self.login_admin()
        for different, trade_in in ((True, True), (False, True), (False, False)):
            with self.subTest(different=different, trade_in=trade_in):
                html = self.page(self.trade_in_order(different=different, trade_in=trade_in))
                parser = FormNesting()
                parser.feed(html)
                self.assertEqual(parser.max_depth, 1)
                self.assertRegex(html, rf'<form id="{FORM_ID}" data-workspace-save="subsidy"')
                form_body = html.split(f'<form id="{FORM_ID}"', 1)[1].split("</form>", 1)[0]
                self.assertNotIn("data-tradein-card", form_body)
                names = ["trade_in_plate", "old_owner_name", "old_owner_id_number", "old_owner_phone"]
                if trade_in:
                    names.append("old_owner_different")
                for name in names:
                    tag = re.search(rf'<input[^>]*name="{name}"[^>]*>', html).group(0)
                    self.assertIn(f'form="{FORM_ID}"', tag, name)

    def test_subsidy_scripts_find_fields_outside_the_form(self):
        script = Path("static/js/subsidy-items.js").read_text(encoding="utf-8")
        self.assertNotIn("subsidyForm.contains(active)", script)
        self.assertIn('active.form !== subsidyForm && !active.closest("[data-tradein-card]")', script)
        self.assertNotIn("subsidyForm.querySelectorAll('[data-old-owner-field]')", script)
        self.assertNotIn("subsidyForm?.querySelector('[name=\"old_owner_different\"]')", script)


class PermissionLayoutTests(T428Helpers):
    def make_user(self, name, **grants):
        user = get_user_model().objects.create_user(name, password="Test-Only-428")
        UserAccessState.objects.create(user=user, configured=True)
        for key, (view, operate) in grants.items():
            ScreenAccessGrant.objects.create(user=user, screen_key=key, view=view, operate=operate)
        return user

    def worker_page(self, order, **grants):
        self.client.force_login(self.make_user(f"worker{len(grants)}", **grants))
        response = self.client.get(reverse("order_detail", args=[order.pk]), {"tab": "subsidy"})
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_order_worker_sees_read_only_payout_beside_bankbook(self):
        order = self.trade_in_order(different=True)
        html = self.worker_page(order, orders=(True, True), work=(True, True))
        bankbook = self.pair(html, "new_owner_bankbook")  # 不同人時撥款帳戶在新車主存摺旁（12-04 選 B）
        self.assertIn('class="subsidy-payout is-readonly"', bankbook)
        self.assertIn("000000000111", bankbook)
        self.assertNotIn('name="operations-bank_name"', html)
        self.assertEqual(html.count("subsidy-payout is-readonly"), 1)
        # 沒有財務權限：行照旁只有車牌，報廢、回收只放說明。
        self.assertEqual(re.findall(r'name="(trade_in_plate|operations-[a-z_]+)"', self.pair(html, "old_vehicle_registration")),
                         ["trade_in_plate"])
        for document_type in ("scrap_certificate", "recycling_receipt"):
            self.assertIn("報廢與回收日期由有財務權限的人員填寫", self.pair(html, document_type))

    def test_no_payout_permission_shows_note_only(self):
        order = self.trade_in_order(different=True)
        html = self.worker_page(order, orders=(True, True))
        bankbook = self.pair(html, "new_owner_bankbook")  # 不同人時撥款帳戶在新車主存摺旁（12-04 選 B）
        self.assertIn("撥款銀行與匯款帳戶由財務人員登記。", bankbook)
        self.assertNotIn("000000000111", html)
        self.assertNotIn("示範銀行測試分行", html)
