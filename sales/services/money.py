"""金額的轉換與顯示（T-405 S4）：各模組原本各寫一份 `_money`／`money()`，寫法收斂到這裡。

只收斂寫法、不改結果（使用者 2026-12-06 題 3 選 A）：
- 捨入沿用各處原本的方式：`whole` 用 Decimal context 的預設捨入（銀行家捨入），`fmt` 的 `:,.0f` 由 Python 依型別處理
  （int 會先轉成 float，Decimal 用 context 的捨入）。統一捨入屬於商業規則變更，要另開工作項目。
- None、0、空字串各處原本的處理不同，用 `missing` 參數保留原本的語意：
  - `None`：不檢查，原值照常處理（遇到 None 照原本拋例外）
  - `"none"`：只有 None 算沒填（`value is None`）
  - `"blank"`：None 或空字串（`value in (None, "")`）
  - `"falsy"`：`value or …` 的語意，None、空字串、0 都算沒填
- 各模組保留原本的函式名稱當薄包裝，參數寫在包裝裡；對照測試在 `sales/tests/test_money_parity_t405.py`。
"""
from decimal import Decimal, InvalidOperation

ZERO = Decimal("0")
ONE = Decimal("1")

MISSING_MODES = (None, "none", "blank", "falsy")


def is_missing(value, missing):
    if missing is None:
        return False
    if missing == "none":
        return value is None
    if missing == "blank":
        return value in (None, "")
    if missing == "falsy":
        return not value
    raise ValueError(f"missing 只能是 {MISSING_MODES}：{missing!r}")


def or_default(value, default=ZERO, *, missing="none"):
    """沒填時回 `default`，其餘原值照回、不轉型。"""
    return default if is_missing(value, missing) else value


def to_decimal(value, *, missing="none", default=ZERO, from_str=True):
    """轉成 Decimal；沒填時回 `default`。`from_str=True` 是 `Decimal(str(value))`，False 是 `Decimal(value)`（float 取精確二進位值）。"""
    if is_missing(value, missing):
        return default
    return Decimal(str(value)) if from_str else Decimal(value)


def whole(value, *, missing="falsy", from_str=False):
    """轉成整數元的 Decimal，用 context 的預設捨入（銀行家捨入），不指定捨入方式。"""
    return to_decimal(value, missing=missing, from_str=from_str).quantize(ONE)


def fmt(value, *, missing=None, blank="", default=None, convert=None, invalid=None, prefix="", grouping=True):
    """金額文字 `{prefix}{value:,.0f}`。

    - `missing`／`blank`／`default`：沒填時，`default` 是 None 就回 `blank` 這段文字；否則改用 `default` 照格式輸出。
    - `convert`：None 原值直接格式化；`"decimal"` 先 `Decimal(value)`；`"str"` 先 `Decimal(str(value))`。
    - `invalid`：轉換失敗時，None 照拋例外；`"text"` 回原值的 `str()`。
    - `grouping=False` 不加千分位（`.0f`）。
    """
    if is_missing(value, missing):
        if default is None:
            return blank
        value = default
    if convert is not None:
        try:
            amount = Decimal(str(value)) if convert == "str" else Decimal(value)
        except (InvalidOperation, TypeError, ValueError):
            if invalid == "text":
                return str(value)
            raise
        value = amount
    spec = ",.0f" if grouping else ".0f"
    return f"{prefix}{value:{spec}}"
