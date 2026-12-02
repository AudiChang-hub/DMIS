"""T-387（使用者 2026-12-02）：全部訂單打開時預設停在「進行中」，五個頁籤的預設排序都是領牌日期由新到舊。

- 反轉 T-382 的「沒帶頁籤停在全部」；「全部」卡保留，點了照常列全部。
- 全部／進行中／已交車／已結案／已取消沒自己點排序時：領牌日期新→舊（未領牌排最前）→ 訂單成立日期新→舊（T-204 規則）。
- 匯出連結、匯出頁預設範圍與排序和列表一致。
- 營運總表側邊明細（ops_drawer_orders）的排序不變：訂單版本日期新→舊。
"""
import re
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.http import QueryDict
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import SalesOrder, VehicleColor, VehicleModel

DATE_LABEL = "領牌日期由新到舊 → 訂單成立日期由新到舊"
TABS = ("all", "open", "delivered", "closed", "cancelled")


class DefaultSortFunctionTests(SimpleTestCase):
    def test_every_order_list_tab_uses_registration_then_established(self):
        from sales.services.order_sorting import default_sort

        for tab in TABS:
            with self.subTest(tab=tab):
                self.assertEqual(default_sort(tab), (["-registration_date", "-established_on"], DATE_LABEL))

    def test_export_link_script_no_longer_forces_all(self):
        js = Path("static/js/order-tabs.js").read_text(encoding="utf-8")
        self.assertNotIn('searchParams.set("tab", "all")', js)
        template = Path("templates/sales/order_list.html").read_text(encoding="utf-8")
        self.assertNotIn("export_needs_all_tab", template)


class OrderListDefaultTabSortTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser("t387-admin", password="test-only")
        model = VehicleModel.objects.create(brand="測試", name="T387機種", energy_type="gas")
        color = VehicleColor.objects.create(vehicle_model=model, name="白")

        def make(name, registered, established, order_day):
            order = SalesOrder.objects.create(
                owner_name=name, owner_phone="0912345678", owner_address="合成測試地址",
                owner_id_number="A123456789", vehicle_model=model, color=color, established_on=established)
            SalesOrder.objects.filter(pk=order.pk).update(registration_date=registered, order_date=order_day)
            return order

        cls.old_reg = make("T387OldReg", date(2026, 1, 5), date(2026, 1, 1), date(2026, 3, 1))
        cls.new_reg = make("T387NewReg", date(2026, 2, 5), date(2025, 12, 1), date(2026, 1, 1))
        cls.no_reg_old = make("T387NoRegOld", None, date(2026, 1, 10), date(2026, 3, 9))
        cls.no_reg_new = make("T387NoRegNew", None, date(2026, 2, 10), date(2026, 1, 9))
        cls.tie = make("T387Tie", date(2026, 2, 5), date(2025, 12, 1), date(2026, 2, 1))
        # 領牌日期新→舊（未領牌最前）→ 訂單成立日期新→舊 → pk 新→舊。
        cls.by_registration = [cls.no_reg_new, cls.no_reg_old, cls.tie, cls.new_reg, cls.old_reg]
        # 訂單版本日期新→舊（側邊明細與 T-387 前的全部／已取消）。
        cls.by_version_date = [cls.no_reg_old, cls.old_reg, cls.tie, cls.no_reg_new, cls.new_reg]

    def setUp(self):
        self.client.force_login(self.user)

    def set_status(self, status, closed_at=None, pks=None):
        rows = SalesOrder.objects.filter(pk__in=pks) if pks else SalesOrder.objects.all()
        rows.update(status=status, closed_at=closed_at)

    # ---- 預設頁籤 ----
    def test_no_tab_or_invalid_tab_lands_on_open(self):
        for params in ({}, {"tab": "bogus"}, {"tab": ""}, {"per_page": 25}, {"brand": "  "}, {"brand": " , ,"}):
            with self.subTest(params=params):
                response = self.client.get(reverse("order_list"), params)
                self.assertEqual(response.context["order_tab"], "open")
                tabs = response.context["order_tabs"]
                self.assertEqual([tab["key"] for tab in tabs], list(TABS))
                self.assertEqual([tab["key"] for tab in tabs if tab["active"]], ["open"])
                self.assertEqual(response.context["page_obj"].paginator.count, 5)
                self.assertNotContains(response, "依目前搜尋與篩選列出全部符合的訂單")
                nav = response.content.decode().split('aria-label="訂單分類">', 1)[1].split("</nav>", 1)[0]
                self.assertRegex(nav, r'<a class="inventory-scope-tab is-active" href="[^"]*tab=open[^"]*" aria-current="page">\s*'
                                      r'<span><strong>進行中</strong>')
                self.assertEqual(nav.count('aria-current="page"'), 1)

    def test_open_default_excludes_other_stages_and_all_card_still_lists_everything(self):
        self.set_status(SalesOrder.Status.CANCELLED, pks=[self.old_reg.pk])
        self.set_status(SalesOrder.Status.COMPLETED, pks=[self.new_reg.pk])
        response = self.client.get(reverse("order_list"))
        self.assertEqual(response.context["order_tab"], "open")
        self.assertEqual({o.pk for o in response.context["orders"]}, {self.no_reg_old.pk, self.no_reg_new.pk, self.tie.pk})
        self.assertContains(response, "共 3 張訂單")
        # 換每頁筆數仍停在進行中（表單帶 tab=open）。
        page_size_form = response.content.decode().split('<form class="order-page-size-form"', 1)[1].split("</form>", 1)[0]
        self.assertIn('<input type="hidden" name="tab" value="open">', page_size_form)
        all_card = response.context["order_tabs"][0]
        self.assertEqual((all_card["key"], all_card["label"], all_card["count"], all_card["active"]), ("all", "全部", 5, False))
        everything = self.client.get(all_card["url"])
        self.assertEqual(everything.context["order_tab"], "all")
        self.assertEqual(everything.context["page_obj"].paginator.count, 5)
        self.assertTrue(everything.context["order_tabs"][0]["active"])

    def test_search_or_filter_without_tab_still_lists_every_stage(self):
        # 從預設「進行中」搜尋（搜尋表單不帶頁籤）或從營運總表帶篩選進來，仍列出全部符合的訂單（T-382 前就是這樣）。
        self.set_status(SalesOrder.Status.CANCELLED, pks=[self.old_reg.pk])
        for params in ({"q": "T387OldReg"}, {"registered": "yes"}, {"status": "cancelled"}):
            with self.subTest(params=params):
                response = self.client.get(reverse("order_list"), params)
                self.assertEqual(response.context["order_tab"], "all")

    # ---- 預設排序 ----
    def assert_default_sorted(self, params, expected):
        response = self.client.get(reverse("order_list"), params)
        self.assertEqual(response.context["sort_value"], "")
        self.assertEqual(response.context["default_sort_label"], DATE_LABEL)
        self.assertContains(response, f"目前排序：預設（{DATE_LABEL}）")
        self.assertEqual(list(response.context["orders"]), expected)
        return response

    def test_five_tabs_default_to_registration_then_established(self):
        self.assertEqual(self.client.get(reverse("order_list")).context["order_tab"], "open")
        self.assert_default_sorted({}, self.by_registration)
        cases = (
            ("open", SalesOrder.Status.ALLOCATION_PENDING, None),
            ("delivered", SalesOrder.Status.COMPLETED, None),
            ("closed", SalesOrder.Status.COMPLETED, timezone.now()),
            ("cancelled", SalesOrder.Status.CANCELLED, None),
        )
        for tab, status, closed_at in cases:
            with self.subTest(tab=tab):
                self.set_status(status, closed_at)
                response = self.assert_default_sorted({"tab": tab}, self.by_registration)
                self.assertEqual(response.context["order_tab"], tab)
                # 「全部」同樣規則，和各頁籤一致。
                self.assert_default_sorted({"tab": "all"}, self.by_registration)
        # 「全部」混合各階段時依同一規則排在一起，不分階段。
        self.set_status(SalesOrder.Status.ALLOCATION_PENDING, pks=[self.no_reg_new.pk])
        self.set_status(SalesOrder.Status.COMPLETED, pks=[self.no_reg_old.pk])
        self.set_status(SalesOrder.Status.COMPLETED, timezone.now(), pks=[self.tie.pk])
        self.set_status(SalesOrder.Status.CANCELLED, pks=[self.new_reg.pk])
        self.assert_default_sorted({"tab": "all"}, self.by_registration)
        # 搜尋時沒帶頁籤（列全部）也一樣。
        self.assert_default_sorted({"q": "T387"}, self.by_registration)

    def test_user_chosen_sort_is_unchanged(self):
        for tab in TABS:
            with self.subTest(tab=tab):
                response = self.client.get(reverse("order_list"), {"tab": tab, "sort": "owner_name"})
                if tab in ("all", "open"):
                    self.assertEqual([o.owner_name for o in response.context["orders"]],
                                     ["T387NewReg", "T387NoRegNew", "T387NoRegOld", "T387OldReg", "T387Tie"])
                self.assertEqual(response.context["sort_value"], "owner_name")
                self.assertNotContains(response, "目前排序：預設")
        ascending = self.client.get(reverse("order_list"), {"sort": "registration_date"})
        self.assertEqual(list(ascending.context["orders"]), [self.old_reg, self.tie, self.new_reg, self.no_reg_new, self.no_reg_old])

    # ---- 匯出 ----
    def export_href(self, params):
        html = self.client.get(reverse("order_list"), params).content.decode()
        return re.search(r'href="([^"]+)" data-order-export-link', html).group(1).replace("&amp;", "&")

    def export_pks(self, params):
        from sales.order_exchange.scope import export_queryset, scope_params

        request = RequestFactory().get("/")
        request.user = self.user
        rows, tab = export_queryset(request, scope_params(QueryDict(urlsplit(params).query if isinstance(params, str) else params)))
        return list(rows.values_list("pk", flat=True)), tab

    def test_export_link_and_scope_match_list_default(self):
        self.set_status(SalesOrder.Status.CANCELLED, pks=[self.old_reg.pk])
        export = reverse("order_export")
        href = self.export_href({})
        self.assertEqual(href, f"{export}?")
        self.assertNotIn("tab", parse_qs(urlsplit(href).query))
        page = self.client.get(href)
        listed = self.client.get(reverse("order_list"))
        self.assertEqual(page.context["current_tab"], "open")
        self.assertEqual(page.context["total"], listed.context["page_obj"].paginator.count)
        pks, tab = self.export_pks(href)
        self.assertEqual(tab, "open")
        self.assertEqual(pks, [o.pk for o in listed.context["orders"]])
        # 只有排序、每頁筆數（不算篩選）時也是進行中，排序照帶。
        href = self.export_href({"sort": "-owner_name", "per_page": 25})
        query = parse_qs(urlsplit(href).query)
        self.assertNotIn("tab", query)
        self.assertEqual(query["sort"], ["-owner_name"])
        self.assertEqual(self.client.get(href).context["current_tab"], "open")
        # 品牌只有空白／逗號不算篩選：列表和匯出都停在進行中。
        for blank in ("  ", " , ,"):
            with self.subTest(brand=blank):
                self.assertEqual(self.client.get(reverse("order_list"), {"brand": blank}).context["order_tab"], "open")
                self.assertEqual(self.export_pks(self.export_href({"brand": blank}))[1], "open")

    def test_export_order_matches_list_for_every_tab(self):
        self.set_status(SalesOrder.Status.ALLOCATION_PENDING, pks=[self.no_reg_new.pk, self.tie.pk])
        self.set_status(SalesOrder.Status.COMPLETED, pks=[self.no_reg_old.pk])
        self.set_status(SalesOrder.Status.CANCELLED, pks=[self.new_reg.pk])
        self.set_status(SalesOrder.Status.COMPLETED, timezone.now(), pks=[self.old_reg.pk])
        for params in ({}, *({"tab": tab} for tab in TABS), {"q": "T387"}, {"tab": "all", "sort": "-owner_name"}):
            with self.subTest(params=params):
                listed = self.client.get(reverse("order_list"), params)
                pks, tab = self.export_pks(self.export_href(params))
                self.assertEqual(tab, listed.context["order_tab"])
                self.assertEqual(pks, [o.pk for o in listed.context["orders"]])

    # ---- 營運總表側邊明細不變 ----
    def test_ops_drawer_keeps_version_date_order(self):
        response = self.client.get(reverse("ops_drawer_orders"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["orders"], self.by_version_date)
        self.set_status(SalesOrder.Status.CANCELLED, pks=[self.old_reg.pk])
        filtered = self.client.get(reverse("ops_drawer_orders"), {"business_only": "1"})
        self.assertEqual(filtered.context["orders"], [self.no_reg_old, self.tie, self.no_reg_new, self.new_reg])
