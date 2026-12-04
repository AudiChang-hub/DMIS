"""T-430 C-10（使用者 2026-12-04 選 A：只改標示，數字不變）。

- 「需要處理」的分期／平台撥款待入帳列，多一行組成小字，用現成的 card_terms 依卡片分組加總（不另算）。
- 「錢」的「已交車待撥款」卡寫明只算已交車、客人已收清的單。
"""
from decimal import Decimal
import re

from django.utils import timezone

from sales.models import OrderOperationsProfile
from sales.tests.test_money_card_t278 import MoneyCardTestBase


class PayoutPartsTests(MoneyCardTestBase):
    def installment(self, status, amount, settle=False):
        order = self.order(status, timezone.now() if status == "completed" else None, source_type="store",
                           source=self.staff, payment_type="installment")
        self.lender_pending(order, amount)
        return self.settle(order) if settle else order

    def platform_order(self, status, estimate):
        order = self.order(status, timezone.now() if status == "completed" else None, source_type="platform",
                           source=self.platform, vehicle_price=Decimal("0"))
        self.settle(order)
        OrderOperationsProfile.objects.filter(order=order).update(actual_disbursement=estimate)
        return order

    def attention_item(self, cockpit, key):
        return next(item for item in cockpit["attention"] if item["key"] == key)

    def test_reconciliation_rows_spell_out_their_parts(self):
        self.installment("completed", 86136, settle=True)       # 已交車待撥款
        self.installment("completed", 50000, settle=True)       # 已交車待撥款
        self.installment("delivery_pending", 188160)            # 未交車
        self.installment("completed", 70000)                    # 交車後未結清（客人也還欠）
        self.platform_order("completed", Decimal("61277"))      # 已交車待撥款・平台
        response, cockpit = self.cockpit()
        installment = self.attention_item(cockpit, "reconciliation_installment")
        self.assertEqual(installment["value"], 4)
        self.assertEqual(installment["parts"], "未交車 1＋已交車待撥款 2＋交車後未結清 1")
        platform = self.attention_item(cockpit, "reconciliation_platform")
        self.assertEqual(platform["parts"], "已交車待撥款 1")
        # 組成加總＝這一列的張數（同一份 card_terms，不另算）
        channels = {row["key"]: row for row in cockpit["reconciliation"]["channels"]}
        self.assertEqual(sum(term["count"] for term in channels["installment"]["card_terms"]), installment["value"])
        html = response.content.decode()
        row = re.search(r'data-attention-key="reconciliation_installment".*?</li>', html, re.S).group(0)
        self.assertIn('<small class="ops-todo__parts">未交車 1＋已交車待撥款 2＋交車後未結清 1</small>', row)
        self.assertIn("<small>預計金額</small>", row)   # 原本的小字照舊

    def test_awaiting_card_says_it_only_counts_delivered_and_settled(self):
        self.installment("completed", 86136, settle=True)
        response, _cockpit = self.cockpit()
        html = response.content.decode()
        card = re.search(r'ops-money__card--awaiting"><h3 class="ops-money__label"><span>已交車待撥款</span></h3>'
                         r'<p class="ops-money__sum[^"]*">(.*?)</p>', html, re.S).group(1)
        self.assertTrue(card.startswith('<small class="ops-money__label-note">只算已交車、客人已收清的單</small>'))
        for other in ("before", "unsettled"):
            body = re.search(rf'ops-money__card--{other}">(.*?)</p>', html, re.S).group(1)
            self.assertNotIn("ops-money__label-note", body)
