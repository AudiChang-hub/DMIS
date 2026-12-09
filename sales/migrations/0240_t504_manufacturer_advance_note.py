"""T-504：原廠代墊／代轉每筆加「備註」。只新增欄位，資料庫預設空字串（db_default），藍綠部署期間舊版照常寫入。"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales", "0239_t469_legacy_payment_method_labels"),
    ]

    operations = [
        migrations.AddField(
            model_name="manufactureradvance",
            name="note",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                max_length=200,
                verbose_name="備註",
            ),
        ),
    ]
