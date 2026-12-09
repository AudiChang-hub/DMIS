"""T-351：營運總表側邊明細的原廠代墊／代轉卡片排版。

卡片不顯示訂單號；由上而下：姓名（「等 N 天」保留）→ 活動名稱與金額 → 車種／引擎號碼／領牌日，
第三行沒值的項目連同分隔符號一起略過。追蹤頁整頁的表格不跟著改。測試資料一律明顯虛構。
"""
import re
from datetime import date

from django.urls import reverse

from sales.models import SalesOrder, Store, VehicleInventory
from sales.tests.test_manufacturer_advance_t334 import AdvanceTestBase

ENGINE = "TEST351-000123"
LINE = re.compile(r'<p class="advance-cards__[a-z]+[^"]*">(.*?)</p>', re.S)
# T-502：號碼沿用全部訂單列表的 <small class="order-vehicle-number">（內含只給螢幕閱讀器的隱藏標籤），擷取要讀得到 <small>、略過隱藏標籤。
PART = re.compile(r"<(a|span|strong|b|small)\b[^>]*>(.*?)</\1>", re.S)
HIDDEN = re.compile(r'<span class="visually-hidden">.*?</span>', re.S)
TAG = re.compile(r"<[^>]+>")


class DrawerCardLayoutTests(AdvanceTestBase):
    def setUp(self):
        super().setUp()
        self.store = Store.objects.create(name="虛構門市", code="T351")

    def make_item(self, *, engine_number=None):
        vehicle = None
        if engine_number:
            vehicle = VehicleInventory.objects.create(vehicle_model=self.model, color=self.color, engine_number=engine_number,
                                                      ownership_store=self.store, location_store=self.store)
        order = self.make_order(owner_name="虛構客人丁",
                                registration_date=date(2026, 7, 14), allocated_vehicle=vehicle)
        return order, self.add(order, campaign_name="虛構加碼回饋", amount="3000")

    def panel(self):
        return self.client.get(reverse("manufacturer_advance_list") + "?tab=reimburse&fragment=panel").content.decode()

    def card(self, item):
        match = re.search(rf'<li class="advance-row advance-cards__item[^"]*" data-advance-item="{item.pk}".*?</li>',
                          self.panel(), re.S)
        self.assertIsNotNone(match, "側邊明細找不到這張卡片")
        return match.group(0)

    def lines(self, card):
        """卡片內勾選框之前的文字行，每行是該行裡各項的文字。"""
        body = card.split('<div class="advance-item__checks">')[0]
        return [[TAG.sub("", HIDDEN.sub("", text)).strip() for _, text in PART.findall(line)] for line in LINE.findall(body)]

    def test_card_hides_order_number_and_shows_three_lines_in_order(self):
        order, item = self.make_item(engine_number=ENGINE)
        card = self.card(item)
        self.assertNotIn(order.number, card)
        rows = self.lines(card)
        # T-502（使用者選方案 A）：號碼／車牌改成獨立的第 4 行，第 3 行只剩車種與領牌日。
        self.assertEqual(len(rows), 4, rows)
        self.assertEqual(rows[0][0], "客人 虛構客人丁")
        self.assertRegex(rows[0][1], r"^等 \d+ 天$")
        self.assertEqual(rows[1], ["虛構加碼回饋", "$3,000"])
        self.assertEqual(rows[2], ["SUZUKI 虛構車型甲", "領牌 2026/07/14"])
        self.assertEqual(rows[3], [ENGINE])
        # 姓名就是到訂單頁的入口（原本在訂單號上）。
        self.assertIn(f'href="{reverse("order_detail", args=[order.pk])}?tab=finance">客人 虛構客人丁</a>', card)

    def test_without_engine_number_skips_it(self):
        _, item = self.make_item()
        card = self.card(item)
        self.assertEqual(self.lines(card)[2], ["SUZUKI 虛構車型甲", "領牌 2026/07/14"])
        self.assertNotIn("advance-cards__engine", card)

    def test_without_registration_date_skips_it(self):
        order, item = self.make_item(engine_number=ENGINE)
        SalesOrder.objects.filter(pk=order.pk).update(registration_date=None)
        card = self.card(item)
        # T-502：號碼在第 4 行；第 3 行沒有領牌日就只剩車種。
        self.assertEqual(self.lines(card)[2:], [["SUZUKI 虛構車型甲"], [ENGINE]])
        self.assertNotIn("還沒領牌", card)

    def test_rest_of_card_unchanged(self):
        _, item = self.make_item(engine_number=ENGINE)
        card = self.card(item)
        self.assertIn("<strong>虛構加碼回饋</strong><b>$3,000</b>", card)
        self.assertIn('data-advance-toggle="reimbursed"', card)
        self.assertIn('data-advance-toggle="handed_over"', card)
        self.assertIn("查看全部", self.panel())

    def test_tracking_page_table_still_shows_order_number(self):
        order, item = self.make_item(engine_number=ENGINE)
        html = self.client.get(reverse("manufacturer_advance_list") + "?tab=reimburse").content.decode()
        self.assertIn(f'?tab=finance">{order.number}</a>', html)
        self.assertNotIn("advance-cards__item", html)
        self.assertNotIn(ENGINE, html)
