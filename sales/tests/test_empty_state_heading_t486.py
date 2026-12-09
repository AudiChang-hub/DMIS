"""T-486 Q5：空狀態標題不能跳級。

{% emptystate %} 沒寫 heading= 時輸出 h3。若同一個模板裡它前面最近的標題是 h1（頁面標題），
讀屏的標題大綱會從 h1 直接跳到 h3，這時要寫 heading=2（頁面層級）或 heading=0（放在沒有標題元素的區塊裡）。
表格內（colspan=）一律輸出 <p>，不檢查。

只看單一模板的文字：partial 與側邊明細（抽屜）的標題在外層或由 side-drawer.js 產生，模板內通常沒有 h1，不會被誤抓；
真的需要例外的模板列在白名單，並寫明原因。
"""
import re
from pathlib import Path

from django.test import SimpleTestCase

TEMPLATES = Path(__file__).resolve().parents[2] / "templates"
TAG = re.compile(r"\{% emptystate [^%]*%\}")
HEADING = re.compile(r"<h([1-6])\b[^>]*>", re.S)

# 例外：模板 → 原因
ALLOWED = {
    # 抽屜片段：外層是 side-drawer.js 產生的 h2 標題，片段裡的 h3 正確。
    "sales/_ops_drawer_campaigns.html": "抽屜片段，外層標題是 h2",
    "sales/_ops_drawer_dealer_credit.html": "抽屜片段，外層標題是 h2",
    "sales/_ops_drawer_drafts.html": "抽屜片段，外層標題是 h2",
    "sales/_ops_drawer_inventory.html": "抽屜片段，外層標題是 h2",
    "sales/_ops_drawer_models.html": "抽屜片段，外層標題是 h2",
    "sales/_ops_drawer_orders.html": "抽屜片段，外層標題是 h2",
    "sales/_ops_drawer_payouts.html": "抽屜片段，外層標題是 h2",
    "sales/_ops_drawer_volume_bonus.html": "抽屜片段，外層標題是 h2",
    "sales/_manufacturer_advance_drawer.html": "抽屜片段，外層標題是 h2",
    # 已沒有頁面使用（入口導向機種列表），由 T-487 刪除。
    "sales/catalog_manage.html": "沒有頁面使用，T-487 刪除",
}


def heading_skips(files=None):
    """files：[(模板名, 內容)]；沒給時掃全部模板。"""
    if files is None:
        files = [(path.relative_to(TEMPLATES).as_posix(), path.read_text(encoding="utf-8")) for path in sorted(TEMPLATES.rglob("*.html"))]
    found = []
    for name, text in files:
        if name.startswith("sales/_empty_state") or name in ALLOWED:
            continue
        for match in TAG.finditer(text):
            tag = match.group(0)
            if "heading=" in tag or "colspan=" in tag or "template=True" in tag:
                continue
            previous = HEADING.findall(text[:match.start()])
            if previous and previous[-1] == "1":
                line = text[:match.start()].count("\n") + 1
                found.append(f"{name}:{line}")
    return found


class EmptyStateHeadingTests(SimpleTestCase):
    def test_empty_state_titles_do_not_skip_heading_levels(self):
        self.assertEqual(heading_skips(), [], "h1 後直接是空狀態的 h3：改寫 heading=2，或放在沒有標題的區塊裡時寫 heading=0")

    def test_detects_skip_and_accepts_fixes(self):
        page = '<h1>頁面</h1>\n{% emptystate "none" title="t" %}{% endemptystate %}'
        self.assertEqual(heading_skips([("sales/x.html", page)]), ["sales/x.html:2"])
        ok = [
            ("sales/a.html", '<h1>頁面</h1>{% emptystate "none" heading=2 title="t" %}{% endemptystate %}'),
            ("sales/b.html", '<h1>頁面</h1><h2>區塊</h2>{% emptystate "none" title="t" %}{% endemptystate %}'),
            ("sales/c.html", '<h1>頁面</h1>{% emptystate "none" title="t" colspan=3 %}{% endemptystate %}'),
            ("sales/_ops_drawer_orders.html", '<h1>x</h1>{% emptystate "none" title="t" %}{% endemptystate %}'),
        ]
        self.assertEqual(heading_skips(ok), [])
