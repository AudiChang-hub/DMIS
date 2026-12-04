"""使用者 2026-12-04 T-437（A'）：配件比照快速進車，一頁填多列、一次建立。

- 一開始 5 列、最多 100 列；完全空白（只動了類別或工資預設 0）的列忽略。
- 全部正確才寫入；任一列有錯就一筆都不寫，已填的值保留，錯的列標紅、頂端總結第幾列要修正。
- 同一批重名、和系統已有（啟用中或已停用）的重名都是錯誤；比對時合併多餘空白、不分大小寫、全形半形相同。
- 每建一項寫一筆 LogEntry ADDITION，不寫內部備註；唯讀帳號看不到入口，直接開網址 403。
"""
from decimal import Decimal
from unittest import mock

from django.contrib.admin.models import ADDITION, LogEntry
from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import AccessoryCategory, AccessoryProduct

PREFIX = "accessories"


class AccessoryQuickEntryT437Tests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="t437", password="test-pass-123")
        self.client.force_login(self.user)
        self.url = reverse("accessory_quick_create")
        self.sui, _ = AccessoryCategory.objects.get_or_create(name="SUI 專用（測試）", defaults={"sort_order": 5})
        self.helmet, _ = AccessoryCategory.objects.get_or_create(name="安全帽")
        self.existing = AccessoryProduct.objects.create(name="SUI 腳踏墊", sale_price=Decimal("300"))
        self.existing.categories.set([self.sui])
        self.retired = AccessoryProduct.objects.create(name="舊款風鏡", sale_price=Decimal("500"), active=False)

    @staticmethod
    def payload(rows, total=None):
        data = {
            f"{PREFIX}-TOTAL_FORMS": str(total if total is not None else len(rows)),
            f"{PREFIX}-INITIAL_FORMS": "0",
            f"{PREFIX}-MIN_NUM_FORMS": "0",
            f"{PREFIX}-MAX_NUM_FORMS": "100",
        }
        for index, row in enumerate(rows):
            values = {"name": "", "category": "", "sale_price": "", "labor_fee": "0", "cost": ""}
            values.update(row)
            for key, value in values.items():
                if value is not None:
                    data[f"{PREFIX}-{index}-{key}"] = value
        return data

    def post(self, rows, **kwargs):
        return self.client.post(self.url, self.payload(rows, **kwargs))

    # ---- 頁面與入口 ----
    def test_page_starts_with_five_rows_and_labor_defaults_to_zero(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertEqual(page.count("data-accessory-quick-row"), 6)  # 5 列＋新增列範本
        self.assertIn(f'name="{PREFIX}-0-labor_fee" value="0"', page)
        self.assertIn("建立全部配件", page)
        self.assertIn("css/accessory-quick-entry.css", page)
        self.assertIn("js/accessory-quick-entry.js", page)
        self.assertIn('<option value="" selected>未分類</option>', page)
        self.assertIn(f'<option value="{self.sui.pk}">SUI 專用（測試）</option>', page)

    def test_list_hero_links_to_quick_entry_for_operators(self):
        page = self.client.get(reverse("accessory_product_list")).content.decode()
        self.assertIn(f'<a class="button secondary" href="{self.url}">＋ 快速新增</a>', page)
        self.assertLess(page.index(self.url), page.index(reverse("accessory_product_create")))

    def test_view_only_user_sees_no_entry_and_gets_403(self):
        viewer = get_user_model().objects.create_user(username="viewer", password="test-pass-123")
        ScreenAccessGrant.objects.create(user=viewer, screen_key="accessories", view=True)
        UserAccessState.objects.update_or_create(user=viewer, defaults={"configured": True})
        self.client.force_login(viewer)
        listing = self.client.get(reverse("accessory_product_list"))
        self.assertEqual(listing.status_code, 200)
        self.assertNotContains(listing, self.url)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post([{"name": "偷建配件", "sale_price": "100"}]).status_code, 403)
        self.assertFalse(AccessoryProduct.objects.filter(name="偷建配件").exists())

    def test_operator_with_accessory_operate_can_open(self):
        operator = get_user_model().objects.create_user(username="operator", password="test-pass-123")
        ScreenAccessGrant.objects.create(user=operator, screen_key="accessories", view=True, operate=True)
        UserAccessState.objects.update_or_create(user=operator, defaults={"configured": True})
        self.client.force_login(operator)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    # ---- 建立 ----
    def test_creates_all_rows_skips_blank_rows_and_logs_each(self):
        response = self.post([
            {"name": "  SUI   前土除 ", "category": str(self.sui.pk), "sale_price": "1200", "labor_fee": "300", "cost": "700"},
            {"name": "", "category": str(self.sui.pk), "labor_fee": "0"},  # 只沿用了類別：空白列
            {"name": "SUI 後扶手", "category": str(self.sui.pk), "sale_price": "1800", "labor_fee": "400"},
            {"name": "置物掛勾", "category": "", "sale_price": "150"},
            {},
        ])
        self.assertRedirects(response, reverse("accessory_product_list"), fetch_redirect_response=False)
        created = {product.name: product for product in AccessoryProduct.objects.exclude(pk__in=[self.existing.pk, self.retired.pk])}
        self.assertEqual(set(created), {"SUI 前土除", "SUI 後扶手", "置物掛勾"})
        front = created["SUI 前土除"]
        self.assertEqual((front.sale_price, front.labor_fee, front.cost), (Decimal("1200"), Decimal("300"), Decimal("700")))
        self.assertEqual(list(front.categories.all()), [self.sui])
        self.assertTrue(front.active)
        self.assertEqual(front.kind, AccessoryProduct.Kind.ACCESSORY)
        self.assertEqual(front.note, "")
        hook = created["置物掛勾"]
        self.assertEqual((hook.labor_fee, hook.cost), (Decimal("0"), None))
        self.assertEqual(list(hook.categories.all()), [])
        logs = LogEntry.objects.filter(action_flag=ADDITION).order_by("id")
        self.assertEqual(logs.count(), 3)
        self.assertEqual({log.object_repr for log in logs}, set(created))
        self.assertTrue(all(log.change_message.startswith("快速新增配件") for log in logs))
        self.assertTrue(all(log.user_id == self.user.pk for log in logs))
        follow = self.client.get(reverse("accessory_product_list"))
        self.assertContains(follow, "已完成快速新增，共建立 3 項配件")

    def test_deleted_rows_are_ignored(self):
        response = self.post([
            {"name": "保留這列", "sale_price": "100"},
            {"name": "刪掉這列", "sale_price": "abc", "DELETE": "on"},
        ])
        self.assertEqual(response.status_code, 302)
        self.assertTrue(AccessoryProduct.objects.filter(name="保留這列").exists())
        self.assertFalse(AccessoryProduct.objects.filter(name="刪掉這列").exists())

    def test_all_blank_is_rejected(self):
        response = self.post([{}, {"category": str(self.sui.pk)}])
        self.assertContains(response, "請至少填寫一項配件")
        self.assertEqual(AccessoryProduct.objects.count(), 2)

    def test_more_than_100_rows_is_rejected(self):
        rows = [{"name": f"配件 {index}", "sale_price": "10"} for index in range(101)]
        response = self.post(rows)
        self.assertContains(response, "一次最多 100 列")
        self.assertEqual(AccessoryProduct.objects.count(), 2)

    # ---- 錯誤：整批不寫、標紅、保留已填、頂端總結 ----
    def test_any_error_writes_nothing_keeps_values_and_summarises_rows(self):
        response = self.post([
            {"name": "SUI 前土除", "category": str(self.sui.pk), "sale_price": "1200", "labor_fee": "300", "cost": "700"},
            {"name": "SUI 風鏡", "category": str(self.sui.pk), "sale_price": "一千二", "labor_fee": "200"},
            {"name": "負數工資", "sale_price": "100", "labor_fee": "-1"},
            {"name": "", "category": str(self.sui.pk)},
            {"name": "小數售價", "sale_price": "12.5"},
            {"name": "沒填售價"},
        ])
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertEqual(AccessoryProduct.objects.count(), 2)
        self.assertFalse(LogEntry.objects.exists())
        self.assertIn("有 4 列要修正（第 2、3、5、6 列，已標紅）", page)
        self.assertIn("請輸入整數，例如 1200。", page)
        self.assertIn("金額不可小於零。", page)
        self.assertEqual(page.count("accessory-quick-row has-error"), 4)
        self.assertIn(f'name="{PREFIX}-0-name" value="SUI 前土除"', page)
        self.assertIn(f'name="{PREFIX}-1-sale_price" value="一千二"', page)
        self.assertIn(f'name="{PREFIX}-0-cost" value="700"', page)

    def test_summary_row_numbers_skip_deleted_rows(self):
        response = self.post([
            {"name": "刪掉", "sale_price": "1", "DELETE": "on"},
            {"name": "好的", "sale_price": "1"},
            {"name": "壞的", "sale_price": "x"},
        ])
        page = response.content.decode()
        self.assertIn("有 1 列要修正（第 2 列，已標紅）", page)
        self.assertIn(f'data-accessory-quick-row hidden', page)

    # ---- 重名 ----
    def test_duplicate_names_in_same_batch_ignore_space_case_and_width(self):
        response = self.post([
            {"name": "SUI 置物掛勾", "sale_price": "150"},
            {"name": "ｓｕｉ　 置物掛勾", "sale_price": "150"},
            {"name": "Sui 置物掛勾 ", "sale_price": "150"},
        ])
        page = response.content.decode()
        self.assertEqual(page.count("與第 1 列重複（空白、大小寫、全形半形不影響比對）。"), 2)
        self.assertIn("有 2 列要修正（第 2、3 列，已標紅）", page)
        self.assertEqual(AccessoryProduct.objects.count(), 2)

    def test_names_matching_existing_active_or_inactive_products_are_errors(self):
        response = self.post([
            {"name": "sui  腳踏墊", "sale_price": "300"},
            {"name": "舊款風鏡", "sale_price": "500"},
            {"name": "全新的", "sale_price": "500"},
        ])
        page = response.content.decode()
        self.assertIn("已有同名配件「SUI 腳踏墊」（SUI 專用（測試）・售價 $300・啟用中），請改名或刪除此列。", page)
        self.assertIn("已有同名配件「舊款風鏡」（未分類・售價 $500・已停用），請改名或刪除此列。", page)
        self.assertEqual(AccessoryProduct.objects.count(), 2)

    def test_integrity_error_during_save_shows_changed_message(self):
        with mock.patch("sales.accessory_views.AccessoryProduct.objects.create", side_effect=IntegrityError):
            response = self.post([{"name": "剛好有人建了", "sale_price": "100"}])
        self.assertContains(response, "資料在送出期間發生變動，可能已有同名配件，請檢查標示內容後再試一次。")
        self.assertFalse(AccessoryProduct.objects.filter(name="剛好有人建了").exists())
        self.assertFalse(LogEntry.objects.exists())

    def test_name_too_long_is_rejected(self):
        response = self.post([{"name": "長" * 161, "sale_price": "1"}])
        self.assertContains(response, "有 1 列要修正")
        self.assertEqual(AccessoryProduct.objects.count(), 2)

    # ---- 不影響既有流程 ----
    def test_route_is_in_data_maintenance_and_accessories_operate(self):
        from config.context_processors import DATA_MAINTENANCE_ROUTES
        from sales.access.registry import ROUTES
        self.assertIn("accessory_quick_create", DATA_MAINTENANCE_ROUTES)
        self.assertEqual(ROUTES["accessory_quick_create"][0], "accessories")
        self.assertEqual(ROUTES["accessory_quick_create"], ROUTES["accessory_product_create"])
