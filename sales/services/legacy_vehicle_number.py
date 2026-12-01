"""T-380：Excel 匯入單沒配車時，機種下方改顯示匯入快照的引擎／車身號碼（只改顯示）。

- 只讀 `LegacySalesSnapshot.import_row.mapped_data`：`identifier_raw`（Excel 原樣，空格照原樣），沒有才用 `identifier`。
- 不寫資料、不設 `allocated_vehicle`；已配車的單照舊顯示配到車的號碼（`_order_vehicle_number.html`）。
- 用子查詢加在訂單查詢上（`legacy_vehicle_number`），列表不逐張查詢，也不把整份匯入原始資料載入記憶體。
"""
from django.db.models import OuterRef, Subquery, TextField, Value
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Coalesce, NullIf

from sales.models import LegacySalesSnapshot


def with_legacy_vehicle_number(orders):
    """替訂單查詢加上 legacy_vehicle_number（匯入快照的號碼；手動單或沒號碼為 None）。"""
    mapped = "import_row__mapped_data"
    number = Coalesce(
        NullIf(KeyTextTransform("identifier_raw", mapped), Value("", output_field=TextField())),
        NullIf(KeyTextTransform("identifier", mapped), Value("", output_field=TextField())),
        output_field=TextField(),
    )
    snapshot = LegacySalesSnapshot.objects.filter(order=OuterRef("pk")).annotate(number=number)
    return orders.annotate(legacy_vehicle_number=Subquery(snapshot.values("number")[:1]))
