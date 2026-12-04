"""T-434（T-404 B-12，使用者 2026-12-04 選 A）：手機版車輛庫存比照全部訂單（T-252）整頁收合，第一台車進第一屏。

- 頁首只留「＋ 快速進車」與「更多 ▾」，其他按鈕收進「更多」：選單裡就是同一組連結（字只寫一次，T-430 改名時跟著變）。
- 分頁一列小標籤：庫存頁自己的 class（inventory-list-tabs），不改共用的 .inventory-scope-tabs（全部訂單、原廠代墊也用）。
- 搜尋常駐；其他篩選收進底部面板，按「套用」才查（11-27 規則），套用中的條件以小標籤列出。
- 兩段說明併成一行「ⓘ 優先配車規則・實際位置怎麼改」，內容就是電腦版那兩段（同一處產生），電腦版照舊攤開。
- 只在 ≤860px 生效；全部訂單的 order-list-filters.js 不動，庫存頁另寫 inventory-list-mobile.js。
"""
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from sales.models import SalesSource, Store, VehicleColor, VehicleInventory, VehicleModel

STATIC = Path(settings.BASE_DIR) / "static"
TEMPLATE = Path(settings.BASE_DIR) / "templates" / "sales" / "inventory_list.html"


def css():
    return "".join((STATIC / "css" / name).read_text(encoding="utf-8") for name in ("app.css", "inventory-list.css"))


def mobile_blocks(text):
    return "".join(block.group(1) for block in re.finditer(r"@media \(max-width: 860px\) \{(.*?)\n\}", text, re.S))


def outside_media(text):
    return re.sub(r"@media[^{]*\{.*?\n\}", "", text, flags=re.S)


class InventoryListMobilePageTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", password="Local-t434-553!"))
        store = Store.objects.create(name="馭盛", code="HQ")
        SalesSource.objects.create(name="示範車行甲", source_type=SalesSource.SourceType.DEALER)
        model = VehicleModel.objects.create(brand="SYM", name="JET SL 125", model_number="T434",
                                            energy_type=VehicleModel.EnergyType.GAS, displacement_cc=125)
        color = VehicleColor.objects.create(vehicle_model=model, name="消光黑")
        VehicleInventory.objects.create(vehicle_model=model, color=color, engine_number="T434-0001",
                                        ownership_store=store, location_store=store)

    def page(self, **params):
        response = self.client.get(reverse("inventory_list"), params)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    @staticmethod
    def between(html, start, end):
        return html[html.index(start):html.index(end, html.index(start))]

    def test_header_keeps_quick_create_and_more_menu_reuses_the_same_links(self):
        html = self.page()
        hero = self.between(html, '<section class="hero-row compact-hero inventory-list-hero"', "</section>")
        self.assertIn('<button type="button" class="button ghost inventory-more-toggle" data-inventory-more-toggle '
                      'aria-expanded="false" aria-controls="inventory-more-actions">更多<span class="ui-chevron" aria-hidden="true"></span></button>', hero)
        menu = self.between(hero, '<div class="inventory-more-menu" id="inventory-more-actions"', "</div>")
        for name in ("inventory_stock_count", "inventory_receipt_list", "transfer_signoff_list", "inventory_create"):
            with self.subTest(name=name):
                self.assertIn(f'href="{reverse(name)}"', menu)
                # 同一組連結：整個頁首只出現一次，選單文字和電腦版按鈕是同一份。
                self.assertEqual(hero.count(f'href="{reverse(name)}"'), 1)
        self.assertNotIn(reverse("inventory_quick_create"), menu)
        self.assertIn(f'<a class="button primary" href="{reverse("inventory_quick_create")}">＋ 快速進車</a>', hero)

    def test_scope_tabs_get_an_inventory_only_class(self):
        html = self.page()
        self.assertIn('<nav class="inventory-scope-tabs inventory-list-tabs" aria-label="車輛庫存範圍">', html)

    def test_search_stays_out_of_the_sheet_and_filters_move_into_it(self):
        for scope, names in (("current", ("brand", "vehicle_family", "color", "location")),
                             ("sold", ("brand", "vehicle_family", "color", "location", "disposition", "disposition_dealer"))):
            with self.subTest(scope=scope):
                html = self.page(scope=scope)
                form = self.between(html, '<form method="get" class="inventory-filters', "</form>")
                sheet = self.between(form, '<dialog class="inventory-filter-sheet"', "</dialog>")
                self.assertIn('id="inventory-filter-sheet" aria-labelledby="inventory-filter-sheet-title" data-inventory-filter-sheet', sheet)
                for name in names:
                    self.assertIn(f'name="{name}"', sheet)
                self.assertNotIn('name="q"', sheet)
                self.assertIn('name="q"', form)
                self.assertIn('<button type="button" class="button ghost inventory-filter-open" data-inventory-filter-open '
                              'aria-haspopup="dialog" aria-controls="inventory-filter-sheet">篩選<span data-inventory-filter-count></span></button>', form)
                self.assertIn('<div class="inventory-filter-chips" data-inventory-filter-chips aria-label="套用中的篩選" hidden></div>', form)
                self.assertIn('<button type="button" class="button ghost" data-inventory-filter-clear>清除</button>', sheet)
                self.assertIn('<button type="submit" class="button primary" data-inventory-filter-apply>套用</button>', sheet)
                # 電腦版的清除／套用照舊在原位。
                self.assertIn('<div class="inventory-filter-actions">', form)

    def test_two_explanations_collapse_into_one_toggle_built_from_the_same_text(self):
        html = self.page()
        help_block = self.between(html, '<div class="inventory-help" data-inventory-help>', "</aside>")
        self.assertIn('<button type="button" class="inventory-help__toggle" data-inventory-help-toggle aria-expanded="false" '
                      'aria-controls="inventory-help-body"><span>ⓘ 優先配車規則・實際位置怎麼改</span>'
                      '<small>位置可在列表直接改，選了就存</small></button>', help_block)
        body = self.between(html, '<div class="inventory-help__body" id="inventory-help-body">', "<label class=\"inventory-select-all\"")
        # 內容就是電腦版那兩段，整頁只出現一次。
        self.assertIn('<aside class="inventory-priority-rule" aria-label="優先配車規則">', body)
        self.assertIn('<p class="inventory-location-hint"><strong>實際位置</strong>', body)
        self.assertEqual(html.count("inventory-priority-rule\" aria-label"), 1)
        self.assertEqual(html.count("<p class=\"inventory-location-hint\">"), 1)

    def test_scopes_without_explanations_have_no_toggle(self):
        for scope in ("history", "sold"):
            with self.subTest(scope=scope):
                self.assertNotIn("data-inventory-help", self.page(scope=scope))

    def test_select_all_and_transfer_out_stay(self):
        html = self.page()
        self.assertIn('data-transfer-out-all data-transfer-out-all-mobile', html)
        self.assertIn("js/inventory-list-mobile.js", html)


class InventoryListMobileStyleTests(SimpleTestCase):
    def test_new_controls_are_hidden_or_transparent_on_desktop(self):
        desktop = outside_media(css())
        self.assertIn(".inventory-more-toggle, .inventory-filter-open, .inventory-filter-chips, .inventory-filter-sheet__head, "
                      ".inventory-filter-sheet__actions, .inventory-help__toggle { display: none; }", desktop)
        self.assertIn(".inventory-more-menu, .inventory-filters .inventory-filter-sheet, .inventory-help, .inventory-help__body "
                      "{ display: contents; color: inherit; }", desktop)

    def test_mobile_rules_scope_tabs_with_the_inventory_class_only(self):
        mobile = mobile_blocks(css())
        self.assertRegex(mobile, r"\.inventory-list-tabs \{[^}]*display: flex;[^}]*overflow-x: auto;")
        self.assertIn(".inventory-list-tabs .inventory-scope-tab {", mobile)
        # 共用 class 本身不加新規則。
        self.assertNotRegex(mobile, r"(^|\n)\s*\.inventory-scope-tabs \{")

    def test_mobile_sheet_more_menu_and_help(self):
        mobile = mobile_blocks(css())
        for selector in (".inventory-more-toggle {", ".inventory-list-hero .inventory-more-menu {",
                         ".inventory-list-hero.is-actions-open .inventory-more-menu { display: flex; }",
                         ".inventory-filters .inventory-filter-sheet[open] {", ".inventory-filter-open {",
                         ".inventory-help:not(.is-open) .inventory-help__body { display: none; }",
                         ".inventory-filters--stock > .inventory-filter-actions { display: none; }"):
            with self.subTest(selector=selector):
                self.assertIn(selector, mobile)
        self.assertRegex(css(), r"@media \(prefers-reduced-motion: reduce\) \{[^}]*\.inventory-filters \.inventory-filter-sheet\[open\]")

    def test_order_list_script_is_untouched_and_inventory_has_its_own(self):
        script = (STATIC / "js" / "inventory-list-mobile.js").read_text(encoding="utf-8")
        self.assertIn('window.matchMedia("(max-width: 860px)")', script)
        self.assertIn("[data-inventory-filter-sheet]", script)
        self.assertIn("showModal", script)
        self.assertNotIn("inventory", (STATIC / "js" / "order-list-filters.js").read_text(encoding="utf-8"))
        self.assertNotIn("inventory-list-mobile.js", TEMPLATE.parent.joinpath("order_list.html").read_text(encoding="utf-8"))
