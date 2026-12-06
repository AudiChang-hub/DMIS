"""T-435（使用者 2026-12-06 選 A）：型錄電腦版篩選框，說明文字與「清除篩選」中間多出 53px 空白。

- 電腦版（>860px）「清除篩選」併到說明文字那一列靠右；沒選條件時不顯示（同手機 T-434）。
- 伺服器端也輸出 has-catalog-filters，沒有 JavaScript 時有條件照樣看得到「清除篩選」。
- 只寫在型錄頁的 .catalog-filter；型錄管理（共用 _catalog_filters.html）與手機版規則不動。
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


def desktop_block(text):
    match = re.search(r"@media \(min-width: 860\.02px\) \{\n(  \.catalog-filter.*?)\n\}", text, re.S)
    return match.group(1) if match else ""


class CatalogFilterDesktopPageTests(TestCase):
    def setUp(self):
        model = VehicleModel.objects.create(brand="SUZUKI", name="SUI 125", model_number="T435SUI", active=True,
                                            energy_type=VehicleModel.EnergyType.GAS, displacement_cc=125)
        VehicleCatalogEntry.objects.update_or_create(vehicle_model=model, defaults={"published": True})
        VehicleColor.objects.create(vehicle_model=model, name="消光黑", active=True)

    def form_tag(self, **params):
        page = self.client.get(reverse("catalog"), params).content.decode()
        return re.search(r'<form method="get" class="([^"]*)" data-catalog-filters data-auto-submit>', page)

    def test_server_marks_the_form_when_any_filter_is_chosen(self):
        for params in ({"brand": "SUZUKI"}, {"model_name": "SUI 125"}, {"model_number": "T435SUI"}, {"energy": "gas"}):
            with self.subTest(params=params):
                tag = self.form_tag(**params)
                self.assertIsNotNone(tag)
                self.assertEqual(tag.group(1), "card stacked-form catalog-filter has-catalog-filters")

    def test_no_filter_or_blank_or_keyword_only_is_not_marked(self):
        # 關鍵字 q 不算（catalog-filter-sheet.js 也只數四個篩選）；空白值不算。
        for params in ({}, {"brand": "  "}, {"q": "SUI"}):
            with self.subTest(params=params):
                self.assertEqual(self.form_tag(**params).group(1), "card stacked-form catalog-filter")

    def test_catalog_manage_form_is_untouched(self):
        manage = (TEMPLATES / "catalog_manage.html").read_text(encoding="utf-8")
        self.assertNotIn("has-catalog-filters", manage)


class CatalogFilterDesktopCssTests(SimpleTestCase):
    def test_desktop_rules_put_clear_beside_the_help_text(self):
        block = desktop_block(app_css())
        self.assertTrue(block, "要有只寫 .catalog-filter 的電腦版（min-width: 860.02px）區塊")
        for rule in (
            ".catalog-filter { grid-template-columns: minmax(0, 1fr) auto; align-items: center; column-gap: var(--stack-gap); }",
            ".catalog-filter .catalog-manage-filters { grid-column: 1 / -1; }",
            ".catalog-filter .help-text { margin: 0; }",
            ".catalog-filter .catalog-manage-actions { margin: 0; }",
            ".catalog-filter:not(.has-catalog-filters) [data-catalog-clear] { display: none; }",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, block)

    def test_desktop_block_only_touches_the_catalog_page_form(self):
        block = desktop_block(app_css())
        selectors = [line.split("{", 1)[0].strip() for line in block.splitlines() if "{" in line]
        self.assertTrue(selectors)
        for selector in selectors:
            with self.subTest(selector=selector):
                for part in selector.split(","):
                    self.assertTrue(part.strip().startswith(".catalog-filter"), part)
        # 共用的 .catalog-manage-actions／.help-text 沒有在型錄頁以外被改。
        self.assertNotRegex(block, r"(^|\n)\s*\.(catalog-manage-actions|help-text|catalog-manage-filters)\b")
