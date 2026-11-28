"""T-344 第一步（使用者 2026-11-28 選 B「拆兩版」）：配件舊的單一類別（category）先從程式狀態移除，資料庫欄位與現有值保留。

T-179（0210）起配件改用多對多 categories，舊外鍵只靠訊號同步；這一版程式已不讀寫它（同步訊號一併拿掉）。
依「先擴充、後收斂」：部署切換的幾秒內舊版仍在跑、仍會讀寫這一欄，所以欄位本來就可空、保留不刪。

資料庫只拿掉這一欄的外鍵約束與索引：新版不再同步，舊值可能留著指向某個類別；類別沒有配件後被刪除時，
資料庫約束會擋下（Django 已不知道這一欄，不會先清空）。舊版刪類別時在程式端做 SET_NULL，不依賴資料庫約束。
不寫任何資料。下一版才真正刪除資料庫欄位。
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sales", "0231_t337_manufacturer_advance_campaigns")]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.AlterField(
                    model_name="accessoryproduct",
                    name="category",
                    field=models.ForeignKey(
                        blank=True, null=True, on_delete=models.deletion.SET_NULL,
                        db_constraint=False, db_index=False,
                        related_name="products", to="sales.accessorycategory", verbose_name="類別（舊）",
                    ),
                ),
            ],
            state_operations=[
                migrations.RemoveField(model_name="accessoryproduct", name="category"),
            ],
        ),
    ]
