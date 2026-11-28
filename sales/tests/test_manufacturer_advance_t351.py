"""T-351：營運總表側邊明細的原廠代墊／代轉卡片排版。

卡片不顯示訂單號；第一行依序客戶 → 品牌與車種 → 領牌日，「等 N 天」保留；引擎號碼有值才另起一行。
追蹤頁整頁的表格不跟著改。測試資料一律明顯虛構。
"""
import re
from datetime import date

from django.urls import reverse

from sales.models import Store, VehicleInventory
from sales.tests.test_manufacturer_advance_t334 import AdvanceTestBase

ENGINE = "TEST351-000123"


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

    def card(self, item):
        html = self.client.get(reverse("manufacturer_advance_list") + "?tab=reimburse&fragment=panel").content.decode()
        match = re.search(rf'<li class="advance-row advance-cards__item[^"]*" data-advance-item="{item.pk}".*?</li>', html, re.S)
        self.assertIsNotNone(match, "側邊明細找不到這張卡片")
        return match.group(0)

    def test_card_hides_order_number_and_orders_first_line(self):
        order, item = self.make_item(engine_number=ENGINE)
        card = self.card(item)
        self.assertNotIn(order.number, card)
        top = re.search(r'<p class="advance-cards__top">(.*?)</p>', card, re.S).group(1)
        texts = [re.sub(r"<[^>]+>", "", part).strip() for part in re.findall(r"<(?:a|span)\b[^>]*>.*?</(?:a|span)>", top, re.S)]
        self.assertEqual(texts, ["客人 虛構客人丁", "SUZUKI", "虛構車型甲", "領牌 2026/07/14", texts[-1]])
        self.assertRegex(texts[-1], r"^等 \d+ 天$")
        # 客戶名字就是到訂單頁的入口（原本在訂單號上）。
        self.assertIn(f'href="{reverse("order_detail", args=[order.pk])}?tab=finance">客人 虛構客人丁</a>', top)

    def test_engine_number_on_its_own_line_below(self):
        _, item = self.make_item(engine_number=ENGINE)
        card = self.card(item)
        engine_line = re.search(r'<p class="advance-cards__sub advance-cards__engine">(.*?)</p>', card, re.S)
        self.assertIsNotNone(engine_line)
        self.assertIn(ENGINE, engine_line.group(1))
        self.assertNotIn(ENGINE, re.search(r'<p class="advance-cards__top">.*?</p>', card, re.S).group(0))
        # 順序：第一行 → 活動與金額 → 引擎號碼 → 兩個勾選。
        positions = [card.index(marker) for marker in
                     ("advance-cards__top", "advance-cards__what", "advance-cards__engine", "advance-item__checks")]
        self.assertEqual(positions, sorted(positions))

    def test_no_engine_number_leaves_no_empty_line(self):
        _, item = self.make_item()
        card = self.card(item)
        self.assertNotIn("advance-cards__engine", card)
        self.assertNotIn("引擎號碼", card)
        self.assertNotIn("advance-cards__sub", card)

    def test_rest_of_card_unchanged(self):
        _, item = self.make_item(engine_number=ENGINE)
        card = self.card(item)
        self.assertIn("<strong>虛構加碼回饋</strong><b>$3,000</b>", card)
        self.assertIn('data-advance-toggle="reimbursed"', card)
        self.assertIn('data-advance-toggle="handed_over"', card)
        html = self.client.get(reverse("manufacturer_advance_list") + "?tab=reimburse&fragment=panel").content.decode()
        self.assertIn("查看全部", html)

    def test_tracking_page_table_still_shows_order_number(self):
        order, item = self.make_item(engine_number=ENGINE)
        html = self.client.get(reverse("manufacturer_advance_list") + "?tab=reimburse").content.decode()
        self.assertIn(f'?tab=finance">{order.number}</a>', html)
        self.assertNotIn("advance-cards__item", html)
        self.assertNotIn(ENGINE, html)
