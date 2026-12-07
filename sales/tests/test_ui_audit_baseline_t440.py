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


THEMES = ("professional", "night-blue", "system", "deep-blue", "graphite-gold", "bright-indigo", "high-contrast")


def theme_tokens(theme):
    """主題的 token：先取 :root，再用該主題的第一個區塊覆寫（system 是深色媒體查詢裡的區塊）。"""
    css = read("static/css/app.css")

    def block(selector):
        start = css.index(selector)
        body = css[css.index("{", start) + 1:]
        return body[:body.index("}")]

    tokens = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", block(":root {")))
    if theme != "professional":
        tokens.update(re.findall(r"(--[\w-]+):\s*([^;]+);", block(f'html[data-theme="{theme}"] {{')))
    return tokens


def resolve(value, tokens):
    value = value.strip()
    while value.startswith("var("):
        value = tokens[re.match(r"var\((--[\w-]+)", value).group(1)].strip()
    return value.split()[0]


def rgb(hex_color):
    return [int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]


def mix(first, percent, second):
    return "#" + "".join(f"{round(x * percent / 100 + y * (100 - percent) / 100):02x}"
                         for x, y in zip(rgb(first), rgb(second)))


def contrast(first, second):
    def luminance(color):
        linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (c / 255 for c in rgb(color))]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    darker, lighter = sorted((luminance(first), luminance(second)))
    return (lighter + 0.05) / (darker + 0.05)


class ColorContrastTests(SimpleTestCase):
    """第 2 批：「刪除確認中」狀態膠囊與權限頁目前分頁的編號，淺色與深色主題都要過 WCAG AA 4.5:1。"""

    def test_deletion_pending_pill_text_contrast_in_every_theme(self):
        rule = re.search(r"\.status-pill\.status-deletion_pending \{([^}]+)\}", read("static/css/app.css")).group(1)
        background = re.search(r"background:\s*([^;]+);", rule).group(1).strip()
        color = re.search(r"(?<![-\w])color:\s*([^;]+);", rule).group(1).strip()
        mixed = re.fullmatch(r"color-mix\(in srgb, (var\([^)]+\)) (\d+)%, (var\([^)]+\))\)", background)
        self.assertIsNotNone(mixed, background)
        for theme in THEMES:
            with self.subTest(theme=theme):
                tokens = theme_tokens(theme)
                bg = mix(resolve(mixed.group(1), tokens), int(mixed.group(2)), resolve(mixed.group(3), tokens))
                self.assertGreaterEqual(contrast(resolve(color, tokens), bg), 4.5)

    def test_permission_current_tab_number_is_fully_opaque(self):
        self.assertIn(".permission-tabs a[aria-current] span{opacity:1}", read("static/css/permission-workspace.css"))
        # 權限頁把 --primary 設成 --forest、--on-primary 設成 #fff（permission-workspace.css 第 2 行）。
        for theme in THEMES:
            with self.subTest(theme=theme):
                self.assertGreaterEqual(contrast("#ffffff", resolve("var(--forest)", theme_tokens(theme))), 4.5)


class TabletWidthOverflowTests(SimpleTestCase):
    """第 3 批：768 寬（平板）時分期方案期數列、機種顏色列、刪除審核統計卡不再超出畫面。"""

    def test_installment_and_color_rows_collapse_to_two_columns_on_tablet(self):
        css = read("static/css/app.css")
        for rule in ("@media (max-width: 960px) { .installment-option-row { grid-template-columns: repeat(2, minmax(0, 1fr)); } }",
                     "@media (max-width: 960px) { .master-color-row { grid-template-columns: repeat(2, minmax(0, 1fr)); } }"):
            with self.subTest(rule=rule):
                self.assertIn(rule, css)
        # 兩欄規則要排在原本的四欄規則之後、手機一欄規則之前，才不會蓋掉手機版。
        self.assertLess(css.index(".installment-option-row { grid-template-columns: repeat(4"),
                        css.index("{ .installment-option-row { grid-template-columns: repeat(2"))
        self.assertLess(css.index("{ .installment-option-row { grid-template-columns: repeat(2"),
                        css.index(".master-dynamic-row, .installment-option-row { grid-template-columns: 1fr; }"))
        self.assertLess(css.index("{ .master-color-row { grid-template-columns: repeat(2"),
                        css.index(".master-color-row { margin: var(--space-3);"))

    def test_deletion_review_stats_do_not_shrink(self):
        self.assertIn(".deletion-review-stats { display: flex; flex-shrink: 0;", read("static/css/order-deletion-queue.css"))


class FocusRingContrastTests(SimpleTestCase):
    """第 4 批：鍵盤焦點外框對相鄰底色至少 3:1（WCAG 非文字對比）。"""

    SURFACES = ("--surface", "--paper", "--surface-soft", "--surface-tint")

    def test_gold_themes_focus_ring_is_visible_on_light_and_navy_surfaces(self):
        for theme in ("deep-blue", "graphite-gold", "bright-indigo", "high-contrast"):
            tokens = theme_tokens(theme)
            ring = resolve("var(--focus-ring)", tokens)
            for surface in (*self.SURFACES, "--navy"):
                with self.subTest(theme=theme, surface=surface):
                    self.assertGreaterEqual(contrast(ring, resolve(f"var({surface})", tokens)), 3)

    def test_message_close_button_shows_focus_ring(self):
        # 第 5 批：提示訊息的 × 鈕原本鍵盤焦點只換淡底色（outline:none），補上全站一致的焦點外框。
        css = read("static/css/app.css")
        self.assertIn(".message-close:focus-visible { outline: 3px solid var(--focus-ring); outline-offset: -3px; }", css)
        self.assertLess(css.index(".message-close:hover, .message-close:focus-visible {"),
                        css.index(".message-close:focus-visible { outline: 3px solid var(--focus-ring);"))

    def test_other_themes_focus_ring_stays_visible_on_their_surfaces(self):
        for theme in ("professional", "night-blue", "system"):
            tokens = theme_tokens(theme)
            ring = resolve("var(--focus-ring)", tokens)
            for surface in self.SURFACES:
                with self.subTest(theme=theme, surface=surface):
                    self.assertGreaterEqual(contrast(ring, resolve(f"var({surface})", tokens)), 3)
