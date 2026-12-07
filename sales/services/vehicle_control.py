"""車控帳號的預設值：訂單頁表單預設（T-144）與電車信封列印（T-448）共用同一條規則。"""


def default_vehicle_control_account(email):
    """新車主 Email 第一個 @ 之前的部分（去掉前後空白）；沒有 @ 或前綴是空的回傳空字串。

    長度上限同營運資料的車控帳號欄位，例如 abcd@gnkl.com → abcd。
    """
    local, at, _domain = (email or "").strip().partition("@")
    local = local.strip()
    if not at or not local:
        return ""
    from sales.models import OrderOperationsProfile

    max_length = OrderOperationsProfile._meta.get_field("vehicle_control_account").max_length
    return local[:max_length] if max_length else local
