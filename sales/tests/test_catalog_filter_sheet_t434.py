"""T-434（T-404 A-35，使用者 2026-12-04 選 A）：手機版型錄的四個篩選收成「篩選車款 ▾」，點開從底部升起面板。

- 面板裡照舊選了就自動更新結果（11-27：型錄維持自動查），沒有「套用」，只有「看結果」關閉面板；底部顯示「共 N 款」。
- 有條件時按鈕寫「篩選車款・N」；「清除篩選」只在有條件時出現；Esc 關閉。
- `_catalog_filters.html` 不改（型錄管理共用）；樣式只寫在型錄頁的 .catalog-filter；只在 ≤860px 生效，電腦版不動。
"""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from sales.models import VehicleCatalogEntry, VehicleColor, VehicleModel

STATIC = Path(settings.BASE_DIR) / "static"
TEMPLATES = Path(settings.BASE_DIR) / "templates" / "sales"


def app_css():
    return (STATIC / "css" / "app.css").read_text(encoding="utf-8")


def mobile_blocks(text):
    return "".join(block.group(1) for block in re.finditer(r"@media \(max-width: 860px\) \{(.*?)\n\}", text, re.S))


class CatalogFilterSheetPageTests(TestCase):
    def setUp(self):
        for brand, name in (("SYM", "JET SL 125"), ("SUZUKI", "SUI 125")):
            model = VehicleModel.objects.create(brand=brand, name=name, model_number=f"T434{brand}", active=True,
                                                energy_type=VehicleModel.EnergyType.GAS, displacement_cc=125)
            VehicleCatalogEntry.objects.update_or_create(vehicle_model=model, defaults={"published": True})
            VehicleColor.objects.create(vehicle_model=model, name="消光黑", active=True)

    def form(self, **params):
        page = self.client.get(reverse("catalog"), params).content.decode()
        return page, page.split("data-catalog-filters", 1)[1].split("</form>", 1)[0]

    def test_filters_live_in_a_bottom_sheet_with_see_results_instead_of_apply(self):
        page, form = self.form()
        self.assertIn('<button type="button" class="button ghost catalog-filter-open" data-catalog-filter-open aria-haspopup="dialog" '
                      'aria-controls="catalog-filter-sheet"><span data-catalog-filter-label>篩選車款</span>'
                      '<span class="ui-chevron" aria-hidden="true"></span></button>', form)
        sheet = form[form.index('<dialog class="catalog-filter-sheet"'):form.index("</dialog>")]
        self.assertIn('id="catalog-filter-sheet" aria-labelledby="catalog-filter-sheet-title" data-catalog-filter-sheet', sheet)
        for name in ("brand", "model_name", "model_number", "energy"):
            self.assertIn(f'name="{name}"', sheet)
        self.assertIn('class="help-text"', sheet)
        self.assertIn('<p class="catalog-filter-sheet__total" role="status" data-catalog-filter-total>共 2 款</p>', sheet)
        self.assertIn('<button type="button" class="button primary" data-catalog-filter-done>看結果</button>', sheet)
        self.assertNotIn("套用", sheet)
        # 清除篩選與沒有 JavaScript 時的套用鈕照舊在面板外。
        self.assertIn("data-catalog-clear", form[form.index("</dialog>"):])
        # 「共 N 款」跟著結果區更新：結果區的款數寫在 data 屬性上。
        self.assertIn('<p data-catalog-model-count="2">共 2 款車型', page)
        self.assertIn("js/catalog-filter-sheet.js", page)

    def test_catalog_manage_shares_the_filter_include_but_not_the_sheet(self):
        # 型錄管理（catalog_manage.html，舊入口已導向機種列表）也 include 同一份篩選；面板只加在型錄頁。
        manage = (TEMPLATES / "catalog_manage.html").read_text(encoding="utf-8")
        self.assertIn("{% include 'sales/_catalog_filters.html' %}", manage)
        self.assertNotIn("catalog-filter-sheet", manage)
        # 手機樣式只掛在型錄頁表單的 .catalog-filter class，型錄管理的表單沒有這個 class。
        self.assertNotRegex(manage, r'class="[^"]*\bcatalog-filter\b')


class CatalogFilterSheetSourceTests(SimpleTestCase):
    def test_shared_filter_include_is_untouched(self):
        include = (TEMPLATES / "_catalog_filters.html").read_text(encoding="utf-8")
        self.assertNotIn("sheet", include)
        self.assertNotIn("dialog", include)

    def test_desktop_hides_new_controls_and_lays_the_sheet_flat(self):
        css = app_css()
        self.assertIn(".catalog-filter-open, .catalog-filter-sheet__head, .catalog-filter-sheet__foot { display: none; }", css)
        self.assertIn(".catalog-filter .catalog-filter-sheet { display: contents; color: inherit; }", css)

    def test_mobile_rules_are_scoped_to_the_catalog_filter(self):
        mobile = mobile_blocks(app_css())
        for selector in (".catalog-filter .catalog-filter-sheet[open] {", ".catalog-filter .catalog-filter-sheet:not([open]) { display: none; }",
                         ".catalog-filter:not(.has-catalog-filters) [data-catalog-clear] { display: none; }", ".catalog-filter-open {"):
            with self.subTest(selector=selector):
                self.assertIn(selector, mobile)
        self.assertRegex(app_css(), r"@media \(prefers-reduced-motion: reduce\) \{[^}]*\.catalog-filter \.catalog-filter-sheet\[open\]")

    def test_script_counts_filters_updates_total_and_closes_on_escape(self):
        script = (STATIC / "js" / "catalog-filter-sheet.js").read_text(encoding="utf-8")
        self.assertIn('window.matchMedia("(max-width: 860px)")', script)
        self.assertIn("`篩選車款・${count}`", script)
        self.assertIn('classList.toggle("has-catalog-filters"', script)
        self.assertIn("data-catalog-model-count", script)
        self.assertIn('addEventListener("cancel"', script)
        # 自動更新照舊交給 catalog-manage.js，這支不送出表單。
        self.assertNotIn("requestSubmit", script)
        self.assertNotIn("submit()", script)
