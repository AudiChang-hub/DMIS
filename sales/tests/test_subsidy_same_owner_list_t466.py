"""T-466 補助卡兩處修正（使用者 2026-12-08 同意）。

- 有汰舊、新舊車主同一人：「補助文件」清單不再列「舊車主身分證正反面——沿用下訂附件」兩格
  （沿用的就是上方「新車主」區的車主身分證，重複）；真的上傳過的舊車主證件照舊留在清單，檔案不會看不到。
  不同人時照舊在「舊車主與舊車」區顯示並可上傳。件數「補助文件已上傳 n／m」不變。
- 「新舊車主不同人」勾選說明改指向現在的位置：舊車主證件與存摺在下方各列上傳，只有聲明書到「補助文件」。
示範資料都是假的。
"""
from django.core.files.base import ContentFile

from sales.tests.test_subsidy_sections_t447 import T447Helpers

OLD_HELP = "舊車主存摺封面和簽好的聲明書，到下方「補助文件」上傳"


class SameOwnerListTests(T447Helpers):
    def same_owner_order(self):
        order = self.make_case("same")
        order.id_back.save("back.png", ContentFile(b"\x89PNG-demo-back"), save=True)
        return order

    def test_same_owner_list_has_no_duplicate_old_owner_id_cards(self):
        self.login_admin()
        order = self.same_owner_order()
        html = self.page(order)
        self.assertEqual(self.list_types(html), [])
        self.assertNotIn("已沿用下訂附件", self.doc_list(html))
        # 新車主區照舊預覽車主身分證正反面。
        for field in ("id_front", "id_back"):
            self.assertIn(f'data-tradein-doc="new_owner_{field}"', self.group(html, "new"))
        # 件數照舊（同一人時舊車主證件由下訂附件補足）。
        uploaded, expected = order.subsidy_document_progress()
        self.assertEqual((uploaded, expected), (2, 6))
        self.assertIn(f"補助文件已上傳 {uploaded}／{expected}", html)

    def test_same_owner_real_uploads_stay_in_list_with_actions(self):
        self.login_admin()
        order = self.same_owner_order()
        document = self.add_document(order, "old_owner_id_front", "old_front.png")
        html = self.page(order)
        self.assertEqual(self.list_types(html), ["old_owner_id_front"])
        listed = self.doc_list(html)
        self.assertIn(f"/{document.pk}/", listed)
        self.assertIn("替換", listed)
        self.assertIn("確定刪除這份補助文件嗎？", listed)

    def test_different_owner_id_cards_still_shown_and_uploadable(self):
        self.login_admin()
        order = self.make_case("different")
        html = self.page(order)
        for document_type in ("old_owner_id_front", "old_owner_id_back"):
            row = self.pair(html, document_type)
            self.assertIn(f'name="document_type" value="{document_type}"', row)
            self.assertIn("拍照／上傳", row)
        self.assertEqual(self.list_types(html), ["owner_declaration"])
        self.add_document(order, "old_owner_id_front", "old_front.png")
        front = self.pair(self.page(order), "old_owner_id_front")
        self.assertIn("替換", front)
        self.assertIn("確定刪除這份補助文件嗎？", front)


class OwnerToggleHelpTextTests(T447Helpers):
    def test_help_text_points_to_old_owner_rows(self):
        self.login_admin()
        html = self.page(self.make_case("different"))
        toggle = html.split("subsidy-owner-toggle", 1)[1].split("</label>", 1)[0]
        self.assertNotIn(OLD_HELP, toggle)
        self.assertIn("舊車主身分證正反面和存摺封面在同一列按「拍照／上傳」", toggle)
        # 聲明書仍在「補助文件」清單上傳。
        self.assertIn("到下方「補助文件」上傳，聲明書可按「列印新舊車主不同人聲明書」印出", toggle)
