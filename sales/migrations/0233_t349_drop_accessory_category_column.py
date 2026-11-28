"""T-349（T-344 第二步，使用者 2026-11-28 選 B「拆兩版」）：刪除配件舊的單一類別（category）資料庫欄位。

0232（2.45.2）已把欄位從 model 狀態移除、拿掉同步訊號，並在資料庫拿掉這一欄的外鍵約束與索引；
上一版程式完全不讀寫，舊版上線時先刪欄位也不會出錯。配件類別一律存在多對多 categories。
回復時補回可空欄位（原為 ForeignKey 的 bigint，0232 起已無約束與索引；舊值不還原，部署前備份保有原資料）。
"""
from django.db import migrations


class Migration(migrations.Migration):
    # 已確認上一版（含 0232）程式與 model 都不再使用這個欄位。
    zero_downtime_safe = True

    dependencies = [("sales", "0232_t344_remove_accessory_category_state")]

    operations = [
        migrations.RunSQL(
            sql='ALTER TABLE "sales_accessoryproduct" DROP COLUMN "category_id";',
            reverse_sql='ALTER TABLE "sales_accessoryproduct" ADD COLUMN "category_id" bigint NULL;',
        ),
    ]
