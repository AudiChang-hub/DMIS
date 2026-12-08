"""T-382（使用者 2026-12-01）：全部訂單的階段卡最前面加「全部」，對資料時不用因為階段不同來回切換。"""
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import SalesOrder, VehicleColor, VehicleModel


class OrderListAllTabTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser("all-tab-admin", password="test-only")
        model = VehicleModel.objects.create(brand="測試", name="全部頁籤機種", energy_type="gas")
        color = VehicleColor.objects.create(vehicle_model=model, name="白")

        def make(name, **fields):
            return SalesOrder.objects.create(
                owner_name=name, owner_phone="0912345678", owner_address="合成測試地址",
                owner_id_number="A123456789", vehicle_model=model, color=color, **fields)

        cls.open_a = make("AllTabOpenA")
        cls.open_b = make("AllTabOpenB")
        cls.delivered = make("AllTabDelivered")
        cls.closed = make("AllTabClosed")
        cls.cancelled = make("AllTabCancelled")
        SalesOrder.objects.filter(pk__in=[cls.delivered.pk, cls.closed.pk]).update(status=SalesOrder.Status.COMPLETED)
        SalesOrder.objects.filter(pk=cls.closed.pk).update(closed_at=timezone.now(), closed_by="tester")
        SalesOrder.objects.filter(pk=cls.cancelled.pk).update(status=SalesOrder.Status.CANCELLED)

    def setUp(self):
        self.client.force_login(self.user)

    @staticmethod
    def tabs(response):
        return response.context["order_tabs"]

    def test_all_tab_is_first_and_counts_every_stage(self):
        response = self.client.get(reverse("order_list"), {"tab": "all"})
        tabs = self.tabs(response)
        self.assertEqual([tab["key"] for tab in tabs], ["all", "open", "delivered", "closed", "cancelled"])
        first = tabs[0]
        self.assertEqual((first["label"], first["hint"]), ("全部", "所有階段"))
        self.assertEqual(first["count"], 5)
        self.assertEqual(first["count"], sum(tab["count"] for tab in tabs[1:]))
        # T-387（使用者 2026-12-02）：沒帶頁籤時預設改回「進行中」；這裡驗點了「全部」的畫面。
        self.assertEqual(response.context["order_tab"], "all")
        self.assertTrue(first["active"])
        self.assertFalse(any(tab["active"] for tab in tabs[1:]))
        self.assertEqual(response.context["page_obj"].paginator.count, 5)
        self.assertContains(response, "共 5 張訂單")
        self.assertContains(response, "依目前搜尋與篩選列出全部符合的訂單")
        html = response.content.decode()
        nav = html.split('aria-label="訂單分類">', 1)[1].split("</nav>", 1)[0]
        cards = re.findall(r"<a class=\"inventory-scope-tab[^\"]*\" href=\"[^\"]+\"[^>]*>\s*<span><strong>([^<]+)</strong>", nav)
        self.assertEqual(cards, ["全部", "進行中", "已交車", "已結案", "已取消", "草稿"])  # T-453：最後一格是草稿頁籤
        self.assertRegex(nav, r'<a class="inventory-scope-tab is-active" href="[^"]*tab=all[^"]*" aria-current="page">\s*'
                              r'<span><strong>全部</strong>')
        self.assertEqual(nav.count('aria-current="page"'), 1)
        # 其他頁籤照舊：明確帶 tab=open 只列進行中。
        open_tab = self.client.get(reverse("order_list"), {"tab": "open"})
        self.assertEqual(open_tab.context["order_tab"], "open")
        self.assertEqual({o.pk for o in open_tab.context["orders"]}, {self.open_a.pk, self.open_b.pk})
        # T-387：沒帶頁籤時換筆數停在預設「進行中」。
        again = self.client.get(reverse("order_list"), {"per_page": 25})
        self.assertEqual(again.context["order_tab"], "open")

    def test_explicit_all_lists_every_stage_and_is_active(self):
        response = self.client.get(reverse("order_list"), {"tab": "all"})
        self.assertEqual(response.context["order_tab"], "all")
        self.assertEqual(response.context["page_obj"].paginator.count, 5)
        self.assertEqual(self.tabs(response)[0]["count"], response.context["page_obj"].paginator.count)
        self.assertContains(response, "共 5 張訂單")
        html = response.content.decode()
        self.assertRegex(html, r'<a class="inventory-scope-tab is-active" href="[^"]*tab=all[^"]*" aria-current="page">\s*'
                               r'<span><strong>全部</strong><small>所有階段</small></span>')
        nav = html.split('aria-label="訂單分類">', 1)[1].split("</nav>", 1)[0]
        self.assertEqual(nav.count('aria-current="page"'), 1)
        # 每頁筆數表單要帶著 tab=all，否則沒有篩選時換筆數會退回「進行中」。
        page_size_form = html.split('<form class="order-page-size-form"', 1)[1].split("</form>", 1)[0]
        self.assertIn('<input type="hidden" name="tab" value="all">', page_size_form)
        again = self.client.get(reverse("order_list"), {"tab": "all", "per_page": 25})
        self.assertEqual(again.context["order_tab"], "all")
        self.assertEqual(again.context["page_obj"].paginator.count, 5)

    def test_all_is_active_when_filtered_without_tab(self):
        response = self.client.get(reverse("order_list"), {"q": "AllTab"})
        self.assertEqual(response.context["order_tab"], "all")
        first = self.tabs(response)[0]
        self.assertTrue(first["active"])
        self.assertEqual(first["count"], response.context["page_obj"].paginator.count)
        self.assertContains(response, f"共 {first['count']} 張訂單")
        # 沒帶 tab 的「全部」不額外加 tab 參數到每頁筆數表單（維持原本行為）。
        page_size_form = response.content.decode().split('<form class="order-page-size-form"', 1)[1].split("</form>", 1)[0]
        self.assertNotIn('name="tab"', page_size_form)

    def test_count_matches_list_under_search(self):
        for query, expected in (("AllTabOpen", 2), ("AllTabClosed", 1), ("不存在的合成名稱", 0)):
            with self.subTest(query=query):
                for tab in ("open", "delivered", "all"):
                    response = self.client.get(reverse("order_list"), {"q": query, "tab": tab})
                    self.assertEqual(self.tabs(response)[0]["count"], expected)
                all_response = self.client.get(reverse("order_list"), {"q": query, "tab": "all"})
                self.assertEqual(all_response.context["page_obj"].paginator.count, expected)
                self.assertContains(all_response, f"共 {expected} 張訂單")

    def test_other_tab_keeps_all_inactive_and_link_keeps_conditions(self):
        params = {"q": "AllTab", "tab": "delivered", "sort": "-owner_name", "per_page": 25, "page": 1}
        response = self.client.get(reverse("order_list"), params)
        first = self.tabs(response)[0]
        self.assertFalse(first["active"])
        self.assertTrue(self.tabs(response)[2]["active"])
        html = response.content.decode()
        self.assertNotRegex(html, r'<a class="inventory-scope-tab is-active"[^>]*>\s*<span><strong>全部</strong>')
        query = parse_qs(urlsplit(first["url"]).query)
        self.assertEqual(query["tab"], ["all"])
        self.assertEqual(query["q"], ["AllTab"])
        self.assertEqual(query["sort"], ["-owner_name"])
        self.assertEqual(query["per_page"], ["25"])
        self.assertNotIn("page", query)
        back = self.client.get(first["url"])
        self.assertEqual(back.context["order_tab"], "all")
        self.assertEqual(back.context["sort_value"], "-owner_name")
        self.assertEqual(back.context["page_obj"].paginator.count, 5)
        self.assertTrue(self.tabs(back)[0]["active"])

    def test_default_without_tab_is_all_sorted_by_version_date(self):
        # T-387（使用者 2026-12-02）：沒帶頁籤停在「進行中」，預設排序改為領牌日期由新到舊；2.47.8 版本說明是當時的紀錄，不改。
        response = self.client.get(reverse("order_list"))
        self.assertEqual(response.context["order_tab"], "open")
        self.assertEqual(response.context["sort_value"], "")
        self.assertEqual(response.context["default_sort_label"], "領牌日期由新到舊 → 訂單成立日期由新到舊")
        self.assertContains(response, "目前排序：預設（領牌日期由新到舊 → 訂單成立日期由新到舊）")
        from config.release_notes import RELEASES
        note = next(release for release in RELEASES if release["version"] == "2.47.8")["changes"][0]["items"][0]
        self.assertIn("打開全部訂單時預設就停在「全部」", note)
        self.assertIn("依訂單版本日期由新到舊排列", note)

    def test_export_link_matches_list_default(self):
        # T-387：列表沒帶頁籤時停在「進行中」，和匯出頁自己的預設相同，匯出連結不再補 tab=all。
        def export_href(params):
            html = self.client.get(reverse("order_list"), params).content.decode()
            return re.search(r'href="([^"]+)" data-order-export-link', html).group(1).replace("&amp;", "&")

        export = reverse("order_export")
        self.assertEqual(export_href({}), f"{export}?")
        self.assertEqual(self.client.get(export_href({})).context["current_tab"], "open")
        # 只有排序、每頁筆數（不算篩選）時也不補，匯出頁同樣是進行中。
        query = parse_qs(urlsplit(export_href({"sort": "-owner_name", "per_page": 25})).query)
        self.assertEqual((query.get("tab"), query["sort"]), (None, ["-owner_name"]))
        # 有搜尋篩選時匯出頁本來就列全部，連結維持原樣（不加 tab）。
        filtered = export_href({"q": "AllTab"})
        self.assertNotIn("tab", parse_qs(urlsplit(filtered).query))
        self.assertEqual(self.client.get(filtered).context["current_tab"], "all")
        self.assertEqual(parse_qs(urlsplit(export_href({"tab": "all"})).query)["tab"], ["all"])
        self.assertEqual(parse_qs(urlsplit(export_href({"tab": "open"})).query)["tab"], ["open"])
        # 匯出頁本身的預設不變：直接打開（沒帶參數）仍是進行中。
        self.assertEqual(self.client.get(export).context["current_tab"], "open")
        # 局部切換後由 order-tabs.js 更新匯出連結，T-387 起網址沒帶頁籤時不再補 tab=all。
        js = Path("static/js/order-tabs.js").read_text(encoding="utf-8")
        self.assertNotIn('if (!target.searchParams.get("tab")) target.searchParams.set("tab", "all");', js)

    def test_all_link_drops_status_like_other_tabs(self):
        response = self.client.get(reverse("order_list"), {"status": "completed", "tab": "open"})
        for tab in self.tabs(response):
            self.assertNotIn("status=", tab["url"])


class OrderListAllTabCssScopeTests(SimpleTestCase):
    """五張卡的版面只調整全部訂單頁；.inventory-scope-tab(s) 是庫存、配件、原廠代墊共用的樣式，不可改到。"""

    def test_layout_rules_are_scoped_to_order_list(self):
        css = Path("static/css/app.css").read_text(encoding="utf-8")
        block = css[css.index("/* T-382"):]
        block = block[:block.index("\n", block.index("@media (min-width: 600.02px) and (max-width: 1199px)"))]
        self.assertIn("@media (min-width: 860.02px) { .order-results .order-scope-tabs { grid-template-columns: none; "
                      "grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); } }", block)
        self.assertIn("@media (min-width: 600.02px) and (max-width: 1199px) { .order-results .order-scope-tabs "
                      ".inventory-scope-tab small { display: none; } }", block)
        for line in block.splitlines()[1:]:
            self.assertIn(".order-results .order-scope-tabs", line)
