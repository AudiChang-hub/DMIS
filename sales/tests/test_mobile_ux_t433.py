"""T-433（T-404 線①，使用者 2026-12-04 決定）：手機版（≤860px）訂單頁、建單精靈、全部訂單分類頁籤。

- A-14：手機訂單頁把精簡列（客戶名＋狀態＋換步驟）排到頁首前面；只用 order-workspace.css 的 flex order，模板與電腦版不動。
- A-15：手機精靈的兩段固定說明收成「ⓘ 填單說明」；草稿狀態與「目前由你編輯」縮成小字（別人編輯、儲存失敗照原樣）；
  「刪除草稿」移到頁面最底下的紅色文字鈕「刪除這份草稿」，操作列只剩上一步｜下一步；兩顆刪除鈕同步出現、停用與換字。
  舊的非精靈建單表單不動。
- C-26：手機全部訂單的分類頁籤五個一列放滿（名稱上、數字下）；超過五個自動回到 T-252 的橫滑。
"""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from sales.tests import test_order_wizard as wizard_tests
from sales.tests.order_form_page import order_form_text

STATIC = Path(settings.BASE_DIR) / "static"
TEMPLATES = Path(settings.BASE_DIR) / "templates"


def read(path):
    return (STATIC / path).read_text(encoding="utf-8")


def block_after(css, marker):
    """說明註解加上緊接的 @media 區塊（到區塊結尾的「\\n}」為止）。"""
    css = css.replace("\r\n", "\n")
    start = css.index(marker)
    end = css.index("\n}", css.index("@media", start))
    return css[start:end + 2]


class OrderPageCompactFirstTests(SimpleTestCase):
    """A-14：只在手機版、只在有精簡列的訂單頁（非編輯模式）重排。"""

    def test_mobile_moves_compact_bar_before_hero_with_flex_order(self):
        block = block_after(read("css/order-workspace.css"), "/* T-433 A-14")
        self.assertIn("@media (max-width: 860px) {", block)
        self.assertRegex(block, r"\.workspace-order:has\(> \.order-compact-anchor\) \{ display: flex; flex-direction: column; \}")
        # 頁首和它後面的區塊排到後面；返回列與精簡列維持原本順序留在前面。
        self.assertIn(".workspace-order:has(> .order-compact-anchor) > .order-hero,", block)
        self.assertIn(".workspace-order:has(> .order-compact-anchor) > .order-hero ~ :not(.order-compact-anchor) { order: 1; }", block)

    def test_template_order_unchanged(self):
        page = (TEMPLATES / "sales/order_detail.html").read_text(encoding="utf-8")
        # 模板不動：頁首仍在精簡列定位點前面（電腦版與讀屏順序不變）。
        self.assertLess(page.index("data-order-hero>"), page.index("data-order-compact-anchor>"))

    def test_rules_live_before_t251_block(self):
        css = read("css/order-workspace.css")
        # T-251 測試檢查其後整段不得出現 commission-attribution 等字；A-14 放在 T-251 前面。
        self.assertLess(css.index("/* T-433 A-14"), css.index("/* T-251"))


@override_settings(MEDIA_ROOT=wizard_tests.MEDIA)
class WizardMobileTidyPageTests(TestCase):
    setUp = wizard_tests.OrderWizardTests.setUp
    image = wizard_tests.OrderWizardTests.image
    complete_data = wizard_tests.OrderWizardTests.complete_data
    post = wizard_tests.OrderWizardTests.post
    draft = wizard_tests.OrderWizardTests.draft
    walk_to = wizard_tests.OrderWizardTests.walk_to

    def step_page(self, step):
        draft = self.walk_to(step)
        response = self.client.get(reverse("order_create") + f"?draft={draft.pk}&step={step}")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_heading_has_help_toggle_without_duplicating_text(self):
        page = self.step_page("owner")
        heading = page.split('class="hero-row compact-hero form-heading"', 1)[1].split("</section>", 1)[0]
        self.assertRegex(heading, r'<details class="form-heading__help"><summary><span class="form-heading__help-icon" aria-hidden="true">ⓘ</span>填單說明</summary></details>')
        # 說明文字只有一份：收合只是手機版隱藏原本兩段。
        self.assertEqual(page.count("每一步都會存成草稿"), 1)
        self.assertEqual(page.count("訂單成立日期：首次儲存成立當日"), 1)

    def test_page_bottom_delete_button_after_form_in_sync_with_nav_button(self):
        page = self.step_page("owner")
        after_form = page.split('id="order-form"', 1)[1].split("</form>", 1)[1]
        button = re.search(r'<button class="button danger-outline draft-delete-button draft-delete-button--page" type="submit" form="draft-delete-form"( hidden)?>刪除這份草稿</button>', after_form)
        self.assertIsNotNone(button)
        self.assertIsNone(button.group(1))  # 已有草稿就顯示
        self.assertLess(after_form.index("draft-delete-button--page"), after_form.index('id="draft-delete-form"'))
        # 操作列那顆照舊（電腦版用），手機由 CSS 收起。
        nav = page.split('class="mobile-submit wizard-nav"', 1)[1].split("</div>", 1)[0]
        self.assertIn('id="draft-delete-button"', nav)
        self.assertIn(">刪除草稿</button>", nav)

    def test_scripts_handle_both_delete_buttons(self):
        page = order_form_text(self.step_page("owner"))
        self.assertIn('const draftDeleteButtons = [...document.querySelectorAll(".draft-delete-button")];', page)
        enable = page.split("function enableDraftDelete(draftPk) {", 1)[1].split("\n  }\n", 1)[0]
        self.assertIn("draftDeleteButtons.forEach(button => { button.hidden = false; });", enable)
        submit = page.split('draftDeleteForm?.addEventListener("submit"', 1)[1].split("function setExclusiveEditingLocked", 1)[0]
        self.assertIn('if (!confirm("確定刪除這份草稿及暫存的證件照片嗎？刪除後無法復原。")) return;', submit)
        self.assertIn('button.textContent = "刪除中…";', submit)
        self.assertIn("button.textContent = button.dataset.label;", submit)
        self.assertNotIn('draftDeleteButton.textContent = "刪除草稿";', submit)
        lock = page.split("function setExclusiveEditingLocked(locked) {", 1)[1].split("\n  }\n", 1)[0]
        self.assertIn("...draftDeleteButtons", lock)


class WizardMobileTidyAssetTests(SimpleTestCase):
    def test_mobile_css_scoped_to_wizard(self):
        block = block_after(read("css/order-wizard.css"), "/* T-433 A-15")
        self.assertIn("@media (max-width: 860px) {", block)
        # 電腦版：新加的兩個元件不顯示。
        self.assertIn(".form-heading__help, .button.draft-delete-button--page { display: none; }", block)
        # 只在精靈（有 .wizard-nav 的表單）生效，舊的非精靈表單不受影響。
        self.assertIn("#order-form:has(.wizard-nav)", block)
        self.assertIn(".form-heading:not(:has(.form-heading__help[open])) > div > p.muted { display: none; }", block)
        self.assertIn(".wizard-nav .draft-delete-button { display: none; }", block)
        self.assertIn(".draft-status:not(.error)", block)
        self.assertIn(".editing-presence.mine", block)
        self.assertNotIn(".editing-presence.warning", block)
        self.assertNotIn("field-conflict", block)

    def test_old_form_keeps_single_delete_button(self):
        content = (TEMPLATES / "sales/_order_form_content.html").read_text(encoding="utf-8")
        old = content.split("{% elif not editing_order %}", 1)[1].split("</form>", 1)[0]
        self.assertIn(">刪除草稿</button>", old)
        self.assertNotIn("draft-delete-button--page", old)
        # 頁底那顆與說明切換只在精靈出現。
        self.assertIn('{% if wizard %}<button class="button danger-outline draft-delete-button draft-delete-button--page"', content)
        self.assertIn('{% if wizard %}<details class="form-heading__help">', content)


class OrderScopeTabsOneRowTests(SimpleTestCase):
    """C-26：只改全部訂單 .order-results .order-scope-tabs 的手機樣式；共用 .inventory-scope-tabs 不動。"""

    def test_five_tabs_fill_one_row_name_over_count(self):
        block = block_after(read("css/app.css"), "/* T-433 C-26")
        self.assertIn("@media (max-width: 860px) {", block)
        five = ".order-results .order-scope-tabs:not(:has(> :nth-child(6)))"
        self.assertRegex(block, re.escape(five) + r" \{ display: grid; grid-auto-flow: column; grid-auto-columns: minmax\(0, 1fr\);[^}]*overflow: visible;")
        self.assertRegex(block, re.escape(five) + r" \.inventory-scope-tab \{ flex-direction: column;[^}]*min-height: 56px;")
        for line in block.splitlines():
            if "{" in line and "@media" not in line:
                self.assertIn(".order-results .order-scope-tabs", line)

    def test_more_than_five_falls_back_to_t252_scroll(self):
        css = read("css/app.css")
        t252 = css[css.index("/* T-252 擴大範圍"):]
        self.assertRegex(t252, r"\.order-results \.order-scope-tabs \{\s*display: flex;[^}]*overflow-x: auto;")
