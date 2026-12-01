"""T-384（使用者 2026-12-01）：全部訂單篩選列加「品牌」多選。

「訂單要多一個品牌的篩選」；「母品牌跟子品牌要可以讓我複選或是只選其中一項，因為需求有時候不同」。
母品牌、子品牌各自一個選項（子品牌列在母品牌下面），選母品牌不帶入子品牌；選項沿用車型主檔的品牌清單
（sales.forms._brand_choices，T-347 同一份）；比對訂單車型的品牌（Excel 匯入單也有車型）。
畫面用車行／平台的多選元件，網址 brand= 逗號分隔，按「套用」才查；與搜尋、其他篩選、頁籤、排序、分頁、
每頁筆數、匯出一起生效。資料全是合成的虛構名稱。
"""
import json
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from sales.forms import _brand_choices
from sales.models import (
    LegacyImportBatch, LegacyImportRow, LegacySalesSnapshot, SalesOrder, VehicleBrand, VehicleColor, VehicleModel,
)
from sales.order_exchange.columns import DEFAULT_COLUMNS
from sales.order_exchange.workbook import SHEET_TITLE
from sales.services.order_brand_filter import brand_options, parse_tokens, summarize
from sales.tests import test_command_center

STATIC = Path(settings.BASE_DIR) / "static"
A, SUB, B, OFF = "合成甲牌", "合成甲子牌", "合成乙牌", "合成停用牌"


def filter_form(response):
    html = response.content.decode()
    return html.split('<form class="filter-bar order-filter-bar"', 1)[1].split("</form>", 1)[0]


def brand_block(response):
    form = filter_form(response)
    return form.split('<div class="order-filter-source order-filter-brand"', 1)[1].split('<label class="order-filter-choice">', 1)[0]


class OrderListBrandFilterT384Tests(TestCase):
    base_make_order = test_command_center.CommandCenterTests.make_order

    @classmethod
    def setUpTestData(cls):
        test_command_center.CommandCenterTests.setUpTestData.__func__(cls)
        cls.brand_a = VehicleBrand.objects.create(name=A, display_order=1)
        VehicleBrand.objects.create(name=SUB, parent=cls.brand_a, display_order=1)
        VehicleBrand.objects.create(name=B, display_order=2)
        VehicleBrand.objects.create(name=OFF, display_order=3, active=False)
        cls.models = {}
        for key, name in (("a", A), ("sub", SUB), ("b", B), ("off", OFF)):
            model = VehicleModel.objects.create(brand=name, name=f"合成{key}機種", energy_type="gas")
            cls.models[key] = (model, VehicleColor.objects.create(vehicle_model=model, name="白"))

    def setUp(self):
        self.client.force_login(self.user)

    def make_order(self, key, status="completed", **changes):
        order = self.base_make_order(timezone.localdate(), status=status)
        model, color = self.models[key]
        SalesOrder.all_objects.filter(pk=order.pk).update(**{"vehicle_model": model, "color": color, **changes})
        return SalesOrder.objects.get(pk=order.pk)

    def make_imported(self, key, index):
        order = self.make_order(key)
        batch = LegacyImportBatch.objects.create(import_type="operations", original_filename="t384.xlsx", file_size=0)
        row = LegacyImportRow.objects.create(batch=batch, sheet_name="銷貨", source_row=index + 1,
                                             fingerprint=f"t384-imported-{index}")
        LegacySalesSnapshot.objects.create(order=order, import_row=row)
        return order

    def listed(self, **params):
        response = self.client.get(reverse("order_list"), {"tab": "all", "per_page": 100, **params})
        self.assertEqual(response.status_code, 200)
        return {order.pk for order in response.context["orders"]}, response

    def fixture(self):
        return {
            "a_open": self.make_order("a", status="allocation_pending"),
            "a_done": self.make_order("a"),
            "a_cancel": self.make_order("a", status="cancelled"),
            "sub_open": self.make_order("sub", status="allocation_pending"),
            "sub_done": self.make_order("sub"),
            "b": self.make_order("b", status="allocation_pending"),
            "off": self.make_order("off"),
            "imported": self.make_imported("a", 0),
            "imported_sub": self.make_imported("sub", 1),
        }

    def ids(self, rows, *keys):
        return {rows[key].pk for key in keys}

    def tab_counts(self, response):
        return {tab["key"]: tab["count"] for tab in response.context["order_tabs"]}

    # ---- 選項 ----
    def test_options_come_from_the_shared_brand_list_with_children_under_parent(self):
        _ids, response = self.listed()
        options = response.context["brand_filter"]["groups"][0]["options"]
        self.assertEqual([option["value"] for option in options], [value for value, _label in _brand_choices()[1:]])
        self.assertNotIn(OFF, [option["value"] for option in options], "停用品牌照共用清單不列")
        values = [option["value"] for option in options]
        self.assertEqual(values.index(SUB), values.index(A) + 1, "子品牌緊接在母品牌下面")
        child = options[values.index(SUB)]
        self.assertEqual(child, {"value": SUB, "label": SUB, "child": True, "tag": f"{A} 子品牌", "search": f"{A} {SUB}"})
        self.assertEqual(options[values.index(A)], {"value": A, "label": A}, "母品牌是自己一項，沒有整組選項")
        self.assertNotIn("all", response.context["brand_filter"]["groups"][0])
        # 頁面上是多選元件（和車行／平台同一套），選項 JSON 給這一份用。
        block = brand_block(response)
        self.assertIn('data-order-source-filter data-options="order-brand-options"', block)
        self.assertIn('<input type="hidden" name="brand" value=""', block)
        self.assertIn('aria-multiselectable="true"', block)
        self.assertIn('id="order-brand-options"', block)
        groups = json.loads(re.search(r'<script id="order-brand-options" type="application/json">(.*?)</script>', block, re.S).group(1))
        self.assertEqual(groups[0]["options"], options)
        self.assertNotIn("<select", block)
        # 模板註解要真的被拿掉：跨行的 {# #} 會變成文字，在篩選格線裡多佔一格、把套用鈕擠到下一列。
        self.assertNotIn("{#", filter_form(response))
        self.assertNotIn("#}", filter_form(response))

    # ---- 篩選 ----
    def test_parent_only_does_not_include_children(self):
        rows = self.fixture()
        ids, response = self.listed(brand=A)
        self.assertEqual(ids, self.ids(rows, "a_open", "a_done", "a_cancel", "imported"))
        self.assertEqual(response.context["page_obj"].paginator.count, 4)
        self.assertTrue(next(o for o in response.context["orders"] if o.pk == rows["imported"].pk).origin_imported)

    def test_child_only(self):
        rows = self.fixture()
        self.assertEqual(self.listed(brand=SUB)[0], self.ids(rows, "sub_open", "sub_done", "imported_sub"))

    def test_parent_and_child_together(self):
        rows = self.fixture()
        ids, response = self.listed(brand=f"{A},{SUB}")
        self.assertEqual(ids, self.ids(rows, "a_open", "a_done", "a_cancel", "imported", "sub_open", "sub_done", "imported_sub"))
        self.assertEqual(response.context["brand_filter"]["summary"], f"{A}、{SUB}")
        self.assertIn(f'name="brand" value="{A},{SUB}"', brand_block(response))
        self.assertIn(f'data-filter-text="{A}、{SUB}"', brand_block(response))

    def test_two_parents(self):
        rows = self.fixture()
        ids, response = self.listed(brand=f"{B},{A}")
        self.assertEqual(ids, self.ids(rows, "a_open", "a_done", "a_cancel", "imported", "b"))
        self.assertNotIn(rows["sub_done"].pk, ids)
        # 值依選項順序整理（母品牌甲在乙前面）。
        self.assertEqual(response.context["brand_filter"]["value"], f"{A},{B}")
        three = self.listed(brand=f"{A},{SUB},{B}")[1]
        self.assertEqual(three.context["brand_filter"]["summary"], f"{A} 等 3 個")

    def test_case_spaces_duplicates_and_brands_outside_the_list(self):
        rows = self.fixture()
        latin = VehicleBrand.objects.create(name="SynBrand", display_order=4)
        model = VehicleModel.objects.create(brand=latin.name, name="合成英文機種", energy_type="gas")
        order = self.make_order("a", vehicle_model=model)
        ids, response = self.listed(brand=" synbrand , SYNBRAND,")
        self.assertEqual(ids, {order.pk})
        self.assertEqual(response.context["brand_filter"]["value"], "SynBrand", "大小寫不同對回選項名稱")
        # 停用品牌不在清單，網址帶了照樣篩、照樣列成選項（同 _brand_choices 帶目前值）。
        ids, response = self.listed(brand=OFF)
        self.assertEqual(ids, {rows["off"].pk})
        self.assertEqual(response.context["brand_filter"]["groups"][0]["options"][-1], {"value": OFF, "label": OFF})
        self.assertEqual(response.context["brand_filter"]["value"], OFF)
        self.assertEqual(self.listed(brand="不存在的品牌")[0], set())

    def test_no_selection_leaves_results_unchanged(self):
        self.fixture()
        response = self.client.get(reverse("order_list"))
        baseline = (response.context["page_obj"].paginator.count, [tab["count"] for tab in response.context["order_tabs"]],
                    response.context["order_tab"])
        for params in ({"brand": ""}, {"brand": "  "}, {"brand": " , ,"}):
            with self.subTest(params):
                again = self.client.get(reverse("order_list"), params)
                self.assertEqual((again.context["page_obj"].paginator.count,
                                  [tab["count"] for tab in again.context["order_tabs"]], again.context["order_tab"]), baseline)
                self.assertNotContains(again, "已套用篩選條件")
        self.assertNotContains(response, "已套用篩選條件")

    # ---- 頁籤數字與其他條件 ----
    def test_tab_counts_follow_brands_with_search_and_other_filters(self):
        rows = self.fixture()
        self.assertEqual(self.tab_counts(self.listed(brand=A)[1]),
                         {"all": 4, "open": 1, "delivered": 2, "closed": 0, "cancelled": 1})
        self.assertEqual(self.tab_counts(self.listed(brand=SUB)[1]),
                         {"all": 3, "open": 1, "delivered": 2, "closed": 0, "cancelled": 0})
        self.assertEqual(self.tab_counts(self.listed(brand=f"{A},{SUB}")[1]),
                         {"all": 7, "open": 2, "delivered": 4, "closed": 0, "cancelled": 1})
        self.assertEqual(self.tab_counts(self.listed(brand=f"{A},{B}")[1]),
                         {"all": 5, "open": 2, "delivered": 2, "closed": 0, "cancelled": 1})
        from sales.services.order_search import rebuild_order_search_index
        for key in ("a_open", "a_cancel", "sub_open", "b"):
            SalesOrder.all_objects.filter(pk=rows[key].pk).update(owner_name="合成林小華")
            rebuild_order_search_index(rows[key].pk)
        ids, response = self.listed(brand=f"{A},{SUB}", q="合成林小華")
        self.assertEqual(ids, self.ids(rows, "a_open", "a_cancel", "sub_open"))
        self.assertEqual(self.tab_counts(response), {"all": 3, "open": 2, "delivered": 0, "closed": 0, "cancelled": 1})
        self.assertEqual(self.listed(brand=f"{A},{SUB}", q="合成林小華", tab="open")[0], self.ids(rows, "a_open", "sub_open"))
        self.assertEqual(self.listed(brand=A, status="cancelled")[0], self.ids(rows, "a_cancel"))
        self.assertEqual(self.listed(brand=f"{B},{SUB}", energy_type="gas")[0], self.ids(rows, "b", "sub_open", "sub_done", "imported_sub"))
        self.assertEqual(self.listed(brand=B, energy_type="electric")[0], set())

    def test_brands_survive_tabs_sort_page_size_and_export_link(self):
        self.fixture()
        response = self.client.get(reverse("order_list"), {"brand": f"{A},{SUB}", "per_page": 25, "tab": "open"})
        html = response.content.decode().replace("&amp;", "&")
        param = "brand=" + quote(f"{A},{SUB}")
        for tab in response.context["order_tabs"]:
            self.assertIn(param, tab["url"])
        for column in response.context["sort_columns"]:
            if not column["locked"]:
                self.assertIn(param, column["url"])
        page_size_form = html.split('<form class="order-page-size-form"', 1)[1].split("</form>", 1)[0]
        self.assertIn(f'<input type="hidden" name="brand" value="{A},{SUB}">', page_size_form)
        self.assertIn(param, re.search(r'href="([^"]+)" data-order-export-link', html).group(1))

    def test_pagination_keeps_the_brands(self):
        for _ in range(26):
            self.make_order("a")
        self.make_order("sub")
        self.make_order("b")
        response = self.client.get(reverse("order_list"), {"brand": f"{A},{SUB}", "per_page": 25, "tab": "all"})
        self.assertEqual(response.context["page_obj"].paginator.count, 27)
        html = response.content.decode().replace("&amp;", "&")
        param = re.escape("brand=" + quote(f"{A},{SUB}"))
        self.assertRegex(html, rf'href="\?[^"]*{param}[^"]*page=2|href="\?[^"]*page=2[^"]*{param}')
        second = self.client.get(reverse("order_list"), {"brand": f"{A},{SUB}", "per_page": 25, "tab": "all", "page": 2})
        self.assertEqual(len(second.context["orders"]), 2)

    # ---- 清除與不自動送出 ----
    def test_clear_all_removes_the_brands(self):
        self.fixture()
        response = self.client.get(reverse("order_list"), {"brand": f"{A},{SUB}"})
        self.assertContains(response, "已套用篩選條件")
        clear = re.search(r'<a class="button ghost small" href="([^"]+)">清除所有篩選</a>', response.content.decode())
        self.assertIsNotNone(clear)
        self.assertNotIn("brand", clear.group(1))
        # 手機版小標籤與篩選面板的「全部清除／清除」都依 NAMES 清欄位，品牌在其中；名稱與顯示文字由 data 屬性提供。
        js = (STATIC / "js/order-list-filters.js").read_text(encoding="utf-8")
        self.assertIn('"brand"', re.search(r"const NAMES = \[([^\]]*)\];", js).group(1))
        self.assertIn('data-filter-label="品牌"', brand_block(response))
        # 選擇器旁的 × 與清單裡的「清除已選」只改隱藏欄位，不送出；整個區塊沒有 onchange。
        self.assertNotIn("onchange", brand_block(response))
        self.assertIn('aria-label="清除品牌的選擇"', brand_block(response))

    def test_filter_key_constants_include_brand(self):
        from sales.order_exchange.scope import SCOPE_KEYS
        from sales.services.order_filters import FILTER_KEYS, HIDDEN_FILTERS
        from sales.views import ORDER_LIST_FILTER_KEYS
        self.assertIn("brand", FILTER_KEYS)
        self.assertIn("brand", ORDER_LIST_FILTER_KEYS)
        self.assertIn("brand", SCOPE_KEYS)
        self.assertNotIn("brand", HIDDEN_FILTERS, "品牌在畫面上，不另以隱藏條件列出")

    # ---- 匯出 ----
    def test_export_matches_the_list_for_multiple_brands(self):
        rows = self.fixture()
        for brand, expected in ((f"{A},{SUB}", ("a_open", "a_done", "a_cancel", "imported", "sub_open", "sub_done", "imported_sub")),
                                (SUB, ("sub_open", "sub_done", "imported_sub"))):
            with self.subTest(brand):
                page = self.client.get(reverse("order_list"), {"brand": brand})
                link = re.search(r'href="([^"]+)" data-order-export-link', page.content.decode()).group(1).replace("&amp;", "&")
                export_page = self.client.get(link)
                self.assertEqual(export_page.status_code, 200)
                # 有篩選時匯出頁自己就列全部（品牌算篩選條件），範圍和列表一致。
                self.assertEqual(export_page.context["current_tab"], "all")
                self.assertEqual(export_page.context["total"], page.context["page_obj"].paginator.count)
                self.assertIn(("品牌", brand.replace(",", "、")), export_page.context["scope_labels"])
                data = {key: values for key, values in parse_qs(urlsplit(link).query).items()}
                data["cols"] = list(DEFAULT_COLUMNS)
                response = self.client.post(reverse("order_export_download"), data)
                self.assertEqual(response.status_code, 200)
                sheet = load_workbook(BytesIO(response.content))[SHEET_TITLE]
                exported = {row[0] for row in sheet.iter_rows(min_row=3, values_only=True) if row[0] is not None}
                self.assertEqual(exported, self.ids(rows, *expected))


class OrderBrandFilterRulesT384Tests(TestCase):
    def test_parse_and_summary(self):
        self.assertEqual(parse_tokens(" SUZUKI, eMOVING,suzuki,,  "), ["SUZUKI", "eMOVING"])
        self.assertEqual(parse_tokens(None), [])
        self.assertEqual(summarize(["示範甲"]), "示範甲")
        self.assertEqual(summarize(["示範甲", "示範乙"]), "示範甲、示範乙")
        self.assertEqual(summarize(["示範甲", "示範乙", "示範丙"]), "示範甲 等 3 個")

    def test_unknown_tokens_appended_once(self):
        options = brand_options(["合成不存在牌", "合成不存在牌"])
        self.assertEqual([option for option in options if option["value"] == "合成不存在牌"], [{"value": "合成不存在牌", "label": "合成不存在牌"}])
