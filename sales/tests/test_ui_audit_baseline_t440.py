"""T-440：CI 瀏覽器檢查（tools/ui_audit）基準檔裡的無障礙／版面問題修正後，原始碼層面的回歸檢查。

瀏覽器層面的回歸由 CI「瀏覽器版面與無障礙檢查」負責：修好的指紋已從 ui_baseline.json 移除，再出現就會失敗。
"""
import re
from pathlib import Path

from django.test import SimpleTestCase


def read(path):
    return Path(path).read_text(encoding="utf-8")


def css_list(source, name):
    match = re.search(name + r'\s*=\s*"([^"]+)"', source)
    assert match, name
    return [item.strip() for item in match.group(1).split(",")]


class StructureAndLabelTests(SimpleTestCase):
    """第 1 批：dl 結構、欄位標籤、角色、可捲動區域可聚焦、檢查工具的搜尋外框清單。"""

    def test_dealer_payout_facts_only_hold_dt_and_dd(self):
        template = read("templates/sales/reporting/dealer_payouts.html")
        facts = template.split('<dl class="payout-summary__facts">', 1)[1].split("</dl>", 1)[0]
        self.assertNotIn("<small", facts)
        self.assertIn('<dd class="payout-summary__note">', facts)
        css = read("static/css/dealer-payouts.css")
        self.assertIn(".payout-summary__facts dd.payout-summary__note {", css)

    def test_order_finance_cards_do_not_use_definition_lists_without_terms(self):
        for path in ("templates/sales/_finance_balance.html", "templates/sales/_finance_registration.html"):
            with self.subTest(path=path):
                template = read(path)
                self.assertNotIn("<dl", template)
                self.assertNotIn("<dt", template)
        self.assertIn('<h3 class="registration-breakdown__title">領牌試算</h3>',
                      read("templates/sales/_finance_registration.html"))
        self.assertIn(".registration-breakdown__title {", read("static/css/app.css"))

    def test_order_page_unlabelled_controls_have_labels(self):
        template = read("templates/sales/order_detail.html")
        for field in ("allocation_form.vehicle", "contract_form.signed_contract",
                      "privacy_consent_form.privacy_consent", "tax_consent_form.tax_consent"):
            with self.subTest(field=field):
                self.assertIn(f'<label class="visually-hidden" for="{{{{ {field}.id_for_label }}}}">', template)

    def test_photo_drop_target_is_a_named_button(self):
        template = read("templates/sales/catalog_photo_board.html")
        self.assertIn('<div class="photo-cell__media" role="button" tabindex="0" data-photo-drop aria-label=', template)

    def test_scroll_only_model_tabs_become_keyboard_focusable(self):
        script = read("static/js/vehicle-model-workspace.js")
        self.assertIn('const scrollOnly = max > 2 && !list.querySelector("a");', script)
        self.assertIn('list.setAttribute("tabindex", "0")', script)
        self.assertIn('list.removeAttribute("tabindex")', script)
        self.assertIn(".model-workspace-tabs__list[tabindex]:focus-visible {", read("static/css/vehicle-model-workspace.css"))

    def test_text_audit_uses_same_caption_boxes_as_phone_full_text(self):
        self.assertEqual(css_list(read("tools/ui_audit/mobile_text_audit.js"), "const BOXES"),
                         css_list(read("static/js/phone-full-text.js"), "const BOXES"))
