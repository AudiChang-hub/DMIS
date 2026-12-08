"""T-469 Q3=A（使用者 2026-12-08 同意修正正式資料）：Excel 匯入「歷史收款」列的收款方式改中文。

舊 Excel 匯入程式（sales/services/legacy_import.py，T-405 9-3 已刪除）建立 legacy_cash／legacy_card 列時
直接寫入英文的 cash／card，畫面其他地方都存中文，所以收款列顯示「cash（原資料）」、搜尋「現金」也找不到。

- 只改 system_key 是 legacy_cash 或 legacy_card、而且值是英文的列：cash → 現金、card → 刷卡（queryset update，
  不經過 PaymentRecord.save 的帳本鎖，也不動 updated_at 與其他欄位）。其他列一律不動。
- 受影響訂單的搜尋索引就地同步：「收款方式」項目改成依收款列重排，再依 payload 重算搜尋文字
  （和 order_search.rebuild_order_search_index 的算法相同；這裡凍結一份，不呼叫目前的服務）。
- 反向：只把這兩個 system_key 的「現金」「刷卡」改回 cash／card，索引同樣重算。
純資料修正，不動 schema；上一版程式讀到中文值也正常（擴充相容）。
"""
from django.db import migrations

FORWARD = {"legacy_cash": ("cash", "現金"), "legacy_card": ("card", "刷卡")}
METHOD_LABEL = "收款方式"


def _normalise(value):
    # 與 sales/services/order_search.py 的 _normalise 相同（凍結於 2026-12-08）。
    return (
        str(value or "").strip().casefold()
        .replace(" ", "").replace("-", "").replace("/", "").replace("／", "")
    )


def _relabel(apps, mapping):
    """mapping：{system_key: (舊值, 新值)}；回傳有改到的訂單 id。"""
    PaymentRecord = apps.get_model("sales", "PaymentRecord")
    order_ids = set()
    for key, (old, new) in mapping.items():
        rows = PaymentRecord.objects.filter(system_key=key, payment_method=old)
        order_ids.update(rows.values_list("order_id", flat=True))
        rows.update(payment_method=new)
    return order_ids


def _with_methods(payload, methods):
    """把 payload 的「收款方式」項目換成 methods（放在原本第一個收款方式項目的位置），其餘項目不動。"""
    payload = list(payload or [])
    position = next((i for i, item in enumerate(payload) if item.get("label") == METHOD_LABEL), None)
    if position is None:
        return payload
    kept = [item for item in payload if item.get("label") != METHOD_LABEL]
    before = sum(1 for item in payload[:position] if item.get("label") != METHOD_LABEL)
    items = [{"label": METHOD_LABEL, "value": value, "sensitive": False} for value in methods]
    return kept[:before] + items + kept[before:]


def _text(payload):
    return "\n".join({_normalise(item["value"]) for item in payload if item.get("value")})


def _refresh_search_index(apps, order_ids):
    if not order_ids:
        return
    PaymentRecord = apps.get_model("sales", "PaymentRecord")
    SalesOrderSearchIndex = apps.get_model("sales", "SalesOrderSearchIndex")
    methods = {}
    rows = PaymentRecord.objects.filter(order_id__in=order_ids).order_by("received_on", "id")
    for order_id, method in rows.values_list("order_id", "payment_method"):
        values = methods.setdefault(order_id, [])
        if method and method not in values:
            values.append(method)
    for index in SalesOrderSearchIndex.objects.filter(order_id__in=order_ids):
        index.match_payload = _with_methods(index.match_payload, methods.get(index.order_id, []))
        index.safe_match_payload = _with_methods(index.safe_match_payload, methods.get(index.order_id, []))
        index.search_text = _text(index.match_payload)
        index.safe_search_text = _text(index.safe_match_payload)
        index.save(update_fields=["match_payload", "safe_match_payload", "search_text", "safe_search_text"])


def relabel_legacy_methods(apps, schema_editor):
    _refresh_search_index(apps, _relabel(apps, FORWARD))


def restore_legacy_methods(apps, schema_editor):
    backward = {key: (new, old) for key, (old, new) in FORWARD.items()}
    _refresh_search_index(apps, _relabel(apps, backward))


class Migration(migrations.Migration):

    dependencies = [
        ("sales", "0238_t451_document_crop"),
    ]

    operations = [
        migrations.RunPython(relabel_legacy_methods, restore_legacy_methods),
    ]
