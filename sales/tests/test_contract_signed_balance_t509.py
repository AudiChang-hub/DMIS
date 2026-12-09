"""T-509 D10（使用者 2026-12-09：這次一起統一）：訂購單與建單確認頁的尾款，分期訂金超過客人應付時印負數並註明應退。

分期外應收－已收訂金＝尾款照樣對得上；一般訂單不變。合成資料同 test_installment_overpaid_t509。
"""
from sales.services.contract_ledger import contract_ledger
from sales.services.order_contract_pdf import contract_payment_amounts
from sales.services.order_document import payment_fields
from sales.tests import test_installment_display_t431 as t431
from sales.tests import test_installment_overpaid_t509 as t509


class ContractSignedBalanceT509Tests(t431.InstallmentFixtures):
    installment = t509.InstallmentOverpaidT509Tests.installment
    deposit_over = t509.InstallmentOverpaidT509Tests.deposit_over

    def test_contract_balance_signed_and_adds_up(self):
        order = self.deposit_over()
        amounts = contract_payment_amounts(order)
        self.assertEqual(amounts["receivable"] - amounts["deposit"], amounts["balance"])
        self.assertLess(amounts["balance"], 0)
        due = contract_ledger(order)[-1]
        self.assertEqual((due.label, due.amount), ("尾款", amounts["balance"]))
        self.assertIn("多收，應退", due.hint)
        field = next(f for f in payment_fields(order) if f.label == "尾款")
        self.assertTrue(field.lines[0].startswith("−$"), field)
        self.assertIn("（應退）", field.lines[0])

    def test_contract_balance_normal_order_unchanged(self):
        order = self.installment(deposit="1000")
        amounts = contract_payment_amounts(order)
        self.assertEqual(amounts["balance"], order.customer_balance_due - amounts["hidden_plate"])
        self.assertNotIn("應退", contract_ledger(order)[-1].hint)
