"""T-405 9-4：金額函式收斂成共用模組前後的對照測試。

使用者 2026-12-06 題 3 選 A：只把各處的 `_money`／`money()` 收斂成一個共用模組，每個畫面輸出的金額一個字都不能變
（捨入方式、None／0／空白的處理都照各處原本的寫法）。這裡用重構前的程式，把 18 個金額函式對同一組輸入跑一遍，
結果（回傳值的 repr，或拋出的例外類別）存成基準檔 `fixtures/money_parity_t405.json`；重構後必須逐值完全相同。

重新產生基準檔（只在重構前的程式上做）：`MONEY_PARITY_RECORD=1 python manage.py test sales.tests.test_money_parity_t405`
"""
import importlib
import json
import os
from decimal import Decimal
from pathlib import Path

from django.test import SimpleTestCase

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "money_parity_t405.json"
RECORD = os.environ.get("MONEY_PARITY_RECORD") == "1"

# 18 個金額函式：15 個 `_money`、3 個 `money()`。`order_exchange.columns._money`（欄位定義）與
# `operations_cockpit._money`（營運總表區塊）只是同名，不是金額函式，不在這裡。
FUNCTIONS = (
    "sales.management.commands.convert_proxy_delivery_orders._money",
    "sales.order_exchange.reimport._money",
    "sales.services.accessory_credit._money",
    "sales.services.agency_fee._money",
    "sales.services.audit_note.money",
    "sales.services.compulsory_gift._money",
    "sales.services.dealer_settlement._money",
    "sales.services.form_print._money",
    "sales.services.operations_sync._money",
    "sales.services.order_change_display._money",
    "sales.services.order_contract_pdf.money",
    "sales.services.order_discount._money",
    "sales.services.order_overview._money",
    "sales.services.order_return._money",
    "sales.services.order_steps._money",
    "sales.services.positioned_template_pdf._money",
    "sales.services.vehicle_model_copy.money",
    "sales.templatetags.lock_confirm_tags._money",
)

INPUTS = (
    # 沒填與零
    None, "", " ", 0, 0.0, -0.0, Decimal("0"), Decimal("-0"), Decimal("0.00"), "0", "0.00",
    # 一般正負數
    1, -1, 1234, -1234, 1234.4, -1234.4, Decimal("12.4"), Decimal("-12.4"), Decimal("1234.56"), Decimal("1E+3"),
    # 剛好 .5（銀行家捨入與四捨五入結果不同的地方）
    0.5, 1.5, 2.5, -0.5, -2.5, 1234.5, 1235.5, -1234.5,
    Decimal("0.5"), Decimal("1.5"), Decimal("2.5"), Decimal("-0.5"), Decimal("-2.5"),
    Decimal("1234.5"), Decimal("1235.5"), Decimal("-1235.5"), Decimal("0.49"), Decimal("0.51"),
    # 大數
    1000000, 12345678901234567891, -12345678901234567891, 1e20, 123456789012.5,
    Decimal("12345678901234567891"), Decimal("99999999999.5"), Decimal("100000000000000000000.5"),
    # 字串
    "1234", "-1234", "1234.5", "1235.5", "12.4", " 12 ", "1,234", "abc", "$100", "1e3",
    # 特殊值
    float("nan"), float("inf"), Decimal("NaN"), Decimal("Infinity"), True, False,
)


def _label(value):
    return f"{type(value).__name__}:{value!r}"


def _call(func, value):
    try:
        return repr(func(value))
    except Exception as exc:  # noqa: BLE001 — 例外類別也是基準的一部分
        return f"!{type(exc).__name__}"


def _resolve(path):
    module, name = path.rsplit(".", 1)
    return getattr(importlib.import_module(module), name)


def snapshot():
    return {path: {_label(value): _call(_resolve(path), value) for value in INPUTS} for path in FUNCTIONS}


class MoneyParityTests(SimpleTestCase):
    def test_inputs_have_unique_labels(self):
        self.assertEqual(len({_label(value) for value in INPUTS}), len(INPUTS))

    def test_every_money_function_matches_golden(self):
        actual = snapshot()
        if RECORD:
            GOLDEN.write_text(json.dumps(actual, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
        self.assertEqual(sorted(expected), sorted(FUNCTIONS))
        for path in FUNCTIONS:
            with self.subTest(function=path):
                self.assertEqual(actual[path], expected[path])


class SharedMoneyModuleTests(SimpleTestCase):
    """共用模組本身：參數打錯要報錯，不可默默當成「不檢查」。"""

    def test_unknown_missing_mode_raises(self):
        from sales.services.money import fmt, is_missing, to_decimal

        for call in (lambda: is_missing(None, "null"), lambda: fmt(None, missing="empty"),
                     lambda: to_decimal("", missing="blanks")):
            with self.subTest(call=call), self.assertRaises(ValueError):
                call()

    def test_whole_keeps_context_rounding(self):
        from sales.services.money import whole

        self.assertEqual([whole(Decimal(v)) for v in ("0.5", "1.5", "2.5", "-2.5")],
                         [Decimal("0"), Decimal("2"), Decimal("2"), Decimal("-2")])
