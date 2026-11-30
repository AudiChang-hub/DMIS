"""T-358：營運總表原廠代墊／代轉卡片拿掉「還沒撥款」「還沒交付」兩顆按鈕，進度改成只顯示的「幾之幾完成」。

分母＝未結筆數（跟標題「未結 N 筆」一樣，每筆只算一次），分子＝這些未結案件裡已完成該步驟的筆數。
整張卡只留一個「看明細」，「追蹤頁 →」保留；側邊明細的篩選照舊。測試資料一律明顯虛構。
"""
import re

from sales.services import manufacturer_advance as advances
from sales.tests.test_manufacturer_advance_t356 import CaseTestBase


def text_of(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html)).strip()


class ProgressLineTests(CaseTestBase):
    def test_one_case_neither_step_done(self):
        self.add(self.make_order(), amount="1200")
        card = self.card()
        self.assertIn("未結 <b>1</b> 筆", card)
        self.assertIn("原廠撥款 0／1 完成・交給對象 0／1 完成", text_of(card))

    def test_denominator_is_open_cases_and_settled_ones_excluded(self):
        self.add(self.make_order())                                         # 兩步都還沒
        self.tick(self.add(self.make_order()), "reimbursed")                # 已撥、還沒交
        self.tick(self.add(self.make_order()), "handed_over")               # 已交、還沒撥
        self.tick(self.tick(self.add(self.make_order()), "reimbursed"), "handed_over")  # 已結案，不算
        cases = advances.summary(self.admin)["cases"]
        self.assertEqual((cases["count"], cases["reimbursed_done"], cases["handed_over_done"]), (3, 1, 1))
        card = self.card()
        self.assertIn("未結 <b>3</b> 筆", card)
        self.assertIn("原廠撥款 1／3 完成・交給對象 1／3 完成", text_of(card))

    def test_only_one_link_to_drawer_and_progress_not_clickable(self):
        self.tick(self.add(self.make_order()), "reimbursed")
        card = self.card()
        self.assertEqual(re.findall(r'data-advance-open="([^"]+)"', card), ["all"])
        self.assertNotIn("advance-ops__step", card)
        self.assertNotIn("還沒撥款", card)
        self.assertNotIn("還沒交付", card)
        self.assertNotIn("都撥了", card)
        progress = re.search(r'<p class="advance-ops__progress">.*?</p>', card, re.S).group(0)
        self.assertNotIn("<a", progress)
        self.assertIn("追蹤頁 →", card)
        self.assertEqual(card.count("看明細 →"), 1)

    def test_drawer_filters_unchanged(self):
        self.add(self.make_order())
        panel = self.panel("view=all")
        for label in ("全部", "還沒撥款", "還沒交付", "最近完成"):
            self.assertIn(label, panel)
