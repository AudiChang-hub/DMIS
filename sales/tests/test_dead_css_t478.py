"""T-478 第二步：app.css 刪掉的死碼不可以「只有樣式、沒有畫面在用」地加回來。

刪除時確認過這些 class 在模板、JS（含字串拼接）、Python 輸出、說明頁與 tools 截圖腳本都找不到。
之後若真的有畫面要用同名 class，只要模板／JS／程式裡有用到，app.css 就可以再加；
只有「app.css 有、卻沒有任何地方用」才會失敗。
"""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

ROOT = Path(settings.BASE_DIR)
APP_CSS = ROOT / "static" / "css" / "app.css"

# 第一批：9-3 移除舊 Excel 匯入後留下的 import-* 樣式，以及 T-480 改用共用空狀態後留下的三條舊空狀態。
REMOVED_IMPORT_AND_EMPTY = (
    "import-batch-table", "import-comparison-changed", "import-comparison-table", "import-conflict-group",
    "import-conflict-row", "import-conflict-row__title", "import-conflict-rows", "import-correction-fields",
    "import-correction-form", "import-correction-history", "import-decision-field", "import-detail-hero",
    "import-file-errors", "import-hero-actions", "import-issue-workspace", "import-list-heading",
    "import-master-dialog--wide", "import-master-dialog-preview", "import-master-example",
    "import-master-example-list", "import-master-example__heading", "import-master-examples",
    "import-master-form-grid", "import-master-group", "import-master-group__bulk", "import-master-group__heading",
    "import-master-ignored", "import-master-item", "import-master-item__actions", "import-master-item__body",
    "import-master-item__content", "import-master-items", "import-master-workspace",
    "import-master-workspace__header", "import-order-comparison", "import-order-review", "import-order-review-card",
    "import-order-review-card--identifier_taken", "import-order-review-card--same_owner",
    "import-order-review-card__head", "import-order-review-card__row", "import-order-review-decision",
    "import-order-review-kind", "import-order-review-note", "import-order-review-order",
    "import-order-review-order__title", "import-order-review-other", "import-order-review-pending",
    "import-order-review-reason", "import-order-review-table", "import-order-review__intro", "import-original-data",
    "import-overview", "import-overview__heading", "import-overview__ready", "import-overview__warning",
    "import-page-hero", "import-preview-heading", "import-preview-panel", "import-preview-search",
    "import-preview-table", "import-progress-card", "import-progress-card__heading", "import-progress-track",
    "import-review-field", "import-review-field--highlight", "import-review-note", "import-review-summary",
    "import-row-actions", "import-row-editor", "import-row-message", "import-selected-sheets", "import-source-note",
    "import-status-tabs", "import-upload-form", "import-validation-action", "import-validation-grid",
    "import-validation-panel", "import-validation-single",
    "subsidy-items__empty", "order-files__empty",
)

# 第二批：其他確認沒有任何畫面在用的樣式（家族裡只要有一個 class 被測試、文件、動態組字提到就不刪，不在此列）。
REMOVED_OTHER_DEAD = (
    "account-field-grid", "account-permissions", "account-person", "account-person-flags", "account-security",
    "account-step", "balance-equation__header", "balance-equation__terms", "command-chart-grid",
    "command-data-quality", "command-history", "command-kpis", "commission-editor-card__field", "dashboard-section",
    "dashboard-section__heading", "delivery-checklist-head", "delivery-condition-options", "edit-reason-section",
    "empty-table-message", "financial-pair-field", "financial-pair-grid", "financial-pair-head",
    "financial-pair-label", "installment-card-empty", "installment-card-option", "installment-card-option--future",
    "installment-card-options", "installment-card-status", "installment-card-status--future", "intake-receipt",
    "manual-adjusted-badge", "payout-summary__action", "performance-grid", "price-snapshot-summary",
    "read-only-value", "receipt-expectation-row", "registration-fee-details", "subsidy-change-reason",
    "table-actions-cell", "table-actions-heading", "vehicle-business-card", "vehicle-business-card--primary",
    "vehicle-business-card__top", "vehicle-business-card__value", "vehicle-business-card__value--missing",
    "vehicle-business-grid", "vehicle-business-note", "vehicle-business-settings",
    "vehicle-business-settings__heading",
)


def _used_words():
    """畫面可能輸出 class 的地方：模板、前端 JS、Python 程式（views、templatetags、forms、說明頁）、tools 腳本。
    回傳出現過的所有「字」（含連字號），用集合查比逐一跑正規式快得多。"""
    parts = []
    for base, pattern in (("templates", "*.html"), ("static/js", "*.js"), ("sales", "*.py"),
                          ("config", "*.py"), ("tools", "*.py"), ("tools", "*.js")):
        for path in (ROOT / base).rglob(pattern):
            if "tests" in path.relative_to(ROOT).parts:
                continue
            parts.append(path.read_text(encoding="utf-8", errors="ignore"))
    return set(re.findall(r"[A-Za-z_][\w-]*", "\n".join(parts)))


def _selector_text():
    """app.css 去掉註解與宣告區塊，只留選擇器與 @ 規則前導。"""
    text = re.sub(r"/\*.*?\*/", "", APP_CSS.read_text(encoding="utf-8"), flags=re.S)
    while True:
        stripped = re.sub(r"\{[^{}]*\}", "\n", text)
        if stripped == text:
            return text
        text = stripped


class DeadCssStaysRemovedTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.used = _used_words()
        cls.selectors = _selector_text()

    def assert_not_styled_without_usage(self, names):
        offenders = [name for name in names
                     if re.search(r"\." + re.escape(name) + r"(?![\w-])", self.selectors)
                     and name not in self.used]
        self.assertEqual(offenders, [], "app.css 有這些 class 的樣式，但沒有任何模板／JS／程式在用")

    def test_import_and_old_empty_state_styles_stay_removed(self):
        self.assert_not_styled_without_usage(REMOVED_IMPORT_AND_EMPTY)

    def test_other_dead_styles_stay_removed(self):
        self.assert_not_styled_without_usage(REMOVED_OTHER_DEAD)

    def test_every_import_class_left_in_app_css_is_used(self):
        """舊匯入的樣式已全部刪除；還留在 app.css 的 import-* 都必須有畫面在用（目前只有分期公司對話框）。"""
        names = sorted(set(re.findall(r"\.(import-[\w-]+)", self.selectors)))
        self.assertEqual([name for name in names if name not in self.used], [])
        self.assertIn("import-master-dialog", names)
