# T-451（使用者 2026-12-08 選 B 案）：補助文件與沿用的下訂附件可裁切／旋轉，只存參數、原檔不改。
# 只新增可空欄位（先擴充）：舊版程式不讀這兩欄，部署期間照常運作；既有資料不回填，NULL＝沒調整過。

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales", "0237_t445_help_seen"),
    ]

    operations = [
        migrations.AddField(
            model_name="subsidydocument",
            name="crop",
            field=models.JSONField(blank=True, null=True, verbose_name="裁切"),
        ),
        migrations.AddField(
            model_name="orderintakeattachment",
            name="crop",
            field=models.JSONField(blank=True, null=True, verbose_name="裁切"),
        ),
    ]
