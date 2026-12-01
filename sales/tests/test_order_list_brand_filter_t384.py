"""T-384（使用者 2026-12-01「訂單要多一個品牌的篩選」）：全部訂單篩選列加「品牌」。

單選下拉加「全部」（同能源別）；選項沿用車型主檔的品牌清單（sales.forms._brand_choices，T-347 同一份），
比對訂單車型的品牌（Excel 匯入單也有車型）；子品牌只算自己。按「套用」才查、條件留在網址，
與搜尋、其他篩選、頁籤、排序、分頁、每頁筆數、匯出一起生效。資料全是合成的虛構名稱。
"""
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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
from sales.tests import test_command_center

STATIC = Path(settings.BASE_DIR) / "static"


def filter_form(response):
    html = response.content.decode()
    return html.split('<form class="filter-bar order-filter-bar"', 1)[1].split("</form>", 1)[0]


class OrderListBrandFilterT384Tests(TestCase):
    base_make_order = test_command_center.CommandCenterTests.make_order

    @classmethod
    def setUpTestData(cls):
        test_command_center.CommandCenterTests.setUpTestData.__func__(cls)
        cls.brand_a = VehicleBrand.objects.create(name="合成甲牌", display_order=1)
        cls.brand_sub = VehicleBrand.objects.create(name="合成甲子牌", parent=cls.brand_a, display_order=1)
        cls.brand_b = VehicleBrand.objects.create(name="合成乙牌", display_order=2)
        cls.brand_off = VehicleBrand.objects.create(name="合成停用牌", display_order=3, active=False)
        cls.models = {}
        for key, brand in (("a", cls.brand_a), ("sub", cls.brand_sub), ("b", cls.brand_b), ("off", cls.brand_off)):
            model = VehicleModel.objects.create(brand=brand.name, name=f"合成{key}機種", energy_type="gas")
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
            "sub": self.make_order("sub"),
            "b": self.make_order("b", status="allocation_pending"),
            "off": self.make_order("off"),
            "imported": self.make_imported("a", 0),
            "imported_b": self.make_imported("b", 1),
        }

    def test_options_come_from_the_shared_brand_list(self):
        _ids, response = self.listed()
        self.assertEqual(response.context["brand_choices"], _brand_choices()[1:])
        values = [value for value, _label in response.context["brand_choices"]]
        self.assertIn("合成甲牌", values)
        self.assertNotIn("合成停用牌", values, "停用品牌照共用清單不列")
        form = filter_form(response)
        select = re.search(r'<select name="brand">(.*?)</select>', form).group(1)
        self.assertTrue(select.startswith('<option value="">全部</option>'))
        # 子品牌照共用清單的寫法顯示所屬主品牌，排在主品牌後面。
        self.assertIn('<option value="合成甲子牌">合成甲牌｜合成甲子牌</option>', select)
        self.assertLess(select.index('value="合成甲牌"'), select.index('value="合成甲子牌"'))
        self.assertNotIn(" selected", select)

    def test_selected_brand_only_lists_its_orders_including_imported(self):
        rows = self.fixture()
        ids, response = self.listed(brand="合成甲牌")
        self.assertEqual(ids, {rows["a_open"].pk, rows["a_done"].pk, rows["a_cancel"].pk, rows["imported"].pk})
        self.assertNotIn(rows["sub"].pk, ids, "子品牌只算自己")
        self.assertEqual(response.context["page_obj"].paginator.count, 4)
        self.assertTrue(next(o for o in response.context["orders"] if o.pk == rows["imported"].pk).origin_imported)
        self.assertEqual(self.listed(brand="合成甲子牌")[0], {rows["sub"].pk})
        self.assertEqual(self.listed(brand="合成乙牌")[0], {rows["b"].pk, rows["imported_b"].pk})
        self.assertIn('<option value="合成甲牌" selected>', filter_form(response))
        self.assertContains(response, "已套用篩選條件")

    def test_brand_outside_the_list_still_filters_and_shows_selected(self):
        rows = self.fixture()
        ids, response = self.listed(brand="合成停用牌")
        self.assertEqual(ids, {rows["off"].pk})
        self.assertIn('<option value="合成停用牌" selected>合成停用牌</option>', filter_form(response))
        # 大小寫不同也算同一個品牌，下拉照樣標出已選。
        latin = VehicleBrand.objects.create(name="SynBrand", display_order=4)
        model = VehicleModel.objects.create(brand=latin.name, name="合成英文機種", energy_type="gas")
        order = self.make_order("a", vehicle_model=model)
        ids, response = self.listed(brand="synbrand")
        self.assertEqual(ids, {order.pk})
        self.assertIn('<option value="SynBrand" selected>', filter_form(response))

    def test_no_selection_leaves_results_unchanged(self):
        self.fixture()
        response = self.client.get(reverse("order_list"))
        baseline = (response.context["page_obj"].paginator.count, [tab["count"] for tab in response.context["order_tabs"]],
                    response.context["order_tab"])
        for params in ({"brand": ""}, {"brand": "  "}):
            with self.subTest(params):
                again = self.client.get(reverse("order_list"), params)
                self.assertEqual((again.context["page_obj"].paginator.count,
                                  [tab["count"] for tab in again.context["order_tabs"]], again.context["order_tab"]), baseline)
        self.assertNotContains(response, "已套用篩選條件")
        self.assertEqual(self.listed(brand="不存在的品牌")[0], set())

    def test_tab_counts_follow_brand_with_search_and_other_filters(self):
        rows = self.fixture()
        from sales.services.order_search import rebuild_order_search_index
        for key in ("a_open", "a_cancel", "b"):
            SalesOrder.all_objects.filter(pk=rows[key].pk).update(owner_name="合成林小華")
            rebuild_order_search_index(rows[key].pk)
        _ids, response = self.listed(brand="合成甲牌")
        counts = {tab["key"]: tab["count"] for tab in response.context["order_tabs"]}
        self.assertEqual(counts, {"all": 4, "open": 1, "delivered": 2, "closed": 0, "cancelled": 1})
        ids, response = self.listed(brand="合成甲牌", q="合成林小華")
        self.assertEqual(ids, {rows["a_open"].pk, rows["a_cancel"].pk})
        counts = {tab["key"]: tab["count"] for tab in response.context["order_tabs"]}
        self.assertEqual(counts, {"all": 2, "open": 1, "delivered": 0, "closed": 0, "cancelled": 1})
        ids, response = self.listed(brand="合成甲牌", q="合成林小華", tab="open")
        self.assertEqual(ids, {rows["a_open"].pk})
        # 和其他篩選一起用：兩個條件都要符合。
        self.assertEqual(self.listed(brand="合成甲牌", status="cancelled")[0], {rows["a_cancel"].pk})
        self.assertEqual(self.listed(brand="合成乙牌", energy_type="gas")[0], {rows["b"].pk, rows["imported_b"].pk})
        self.assertEqual(self.listed(brand="合成乙牌", energy_type="electric")[0], set())

    def test_brand_survives_tabs_sort_page_size_and_export_link(self):
        self.fixture()
        response = self.client.get(reverse("order_list"), {"brand": "合成甲牌", "per_page": 25, "tab": "open"})
        html = response.content.decode().replace("&amp;", "&")
        brand_param = "brand=%E5%90%88%E6%88%90%E7%94%B2%E7%89%8C"
        for tab in response.context["order_tabs"]:
            self.assertIn(brand_param, tab["url"])
        for column in response.context["sort_columns"]:
            if not column["locked"]:
                self.assertIn(brand_param, column["url"])
        page_size_form = html.split('<form class="order-page-size-form"', 1)[1].split("</form>", 1)[0]
        self.assertIn('<input type="hidden" name="brand" value="合成甲牌">', page_size_form)
        self.assertIn(brand_param, re.search(r'href="([^"]+)" data-order-export-link', html).group(1))

    def test_pagination_keeps_the_brand(self):
        for _ in range(27):
            self.make_order("a")
        self.make_order("b")
        response = self.client.get(reverse("order_list"), {"brand": "合成甲牌", "per_page": 25, "tab": "all"})
        self.assertEqual(response.context["page_obj"].paginator.count, 27)
        html = response.content.decode().replace("&amp;", "&")
        self.assertRegex(html, r'href="\?[^"]*brand=%E5%90%88%E6%88%90%E7%94%B2%E7%89%8C[^"]*page=2'
                               r'|href="\?[^"]*page=2[^"]*brand=%E5%90%88%E6%88%90%E7%94%B2%E7%89%8C')
        second = self.client.get(reverse("order_list"), {"brand": "合成甲牌", "per_page": 25, "tab": "all", "page": 2})
        self.assertEqual(len(second.context["orders"]), 2)

    def test_clear_all_removes_the_brand(self):
        self.fixture()
        response = self.client.get(reverse("order_list"), {"brand": "合成甲牌"})
        clear = re.search(r'<a class="button ghost small" href="([^"]+)">清除所有篩選</a>', response.content.decode())
        self.assertIsNotNone(clear)
        self.assertNotIn("brand", clear.group(1))
        # 手機版小標籤與篩選面板的「全部清除／清除」都依 NAMES 清欄位，品牌在其中。
        js = (STATIC / "js/order-list-filters.js").read_text(encoding="utf-8")
        names = re.search(r"const NAMES = \[([^\]]*)\];", js).group(1)
        self.assertIn('"brand"', names)
        # 不自動送出：品牌下拉沒有 onchange，按「套用」才查。
        self.assertNotIn("onchange", re.search(r'<select name="brand"[^>]*>', filter_form(response)).group(0))

    def test_filter_key_constants_include_brand(self):
        from sales.order_exchange.scope import SCOPE_KEYS
        from sales.services.order_filters import FILTER_KEYS, HIDDEN_FILTERS
        from sales.views import ORDER_LIST_FILTER_KEYS
        self.assertIn("brand", FILTER_KEYS)
        self.assertIn("brand", ORDER_LIST_FILTER_KEYS)
        self.assertIn("brand", SCOPE_KEYS)
        self.assertNotIn("brand", HIDDEN_FILTERS, "品牌在畫面上，不另以隱藏欄位帶")

    def test_export_matches_the_list(self):
        rows = self.fixture()
        page = self.client.get(reverse("order_list"), {"brand": "合成甲牌"})
        link = re.search(r'href="([^"]+)" data-order-export-link', page.content.decode()).group(1).replace("&amp;", "&")
        export_page = self.client.get(link)
        self.assertEqual(export_page.status_code, 200)
        # 有篩選時匯出頁自己就列全部（品牌算篩選條件），範圍和列表一致。
        self.assertEqual(export_page.context["current_tab"], "all")
        self.assertEqual(export_page.context["total"], page.context["page_obj"].paginator.count)
        self.assertIn(("品牌", "合成甲牌"), export_page.context["scope_labels"])
        data = {key: values for key, values in parse_qs(urlsplit(link).query).items()}
        data["cols"] = list(DEFAULT_COLUMNS)
        response = self.client.post(reverse("order_export_download"), data)
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content))[SHEET_TITLE]
        exported = {row[0] for row in sheet.iter_rows(min_row=3, values_only=True) if row[0] is not None}
        self.assertEqual(exported, {rows["a_open"].pk, rows["a_done"].pk, rows["a_cancel"].pk, rows["imported"].pk})
