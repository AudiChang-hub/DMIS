"""T-516 第一步（使用者 2026-12-10 選 A「保留快照唯讀，只收掉轉檔」，分兩版）：背景轉檔用的 7 個欄位先從程式狀態移除。

依「先擴充、後收斂」：這一版程式已不讀寫嘗試次數、最後錯誤、PDF SHA-256、開始／完成時間、PDF 標題／作者，
但部署切換的幾秒內舊版仍在跑、仍會讀寫它們，所以資料庫欄位保留。
pdf_title／pdf_author 原本是必填又沒有資料庫預設值，這裡補 db_default=""，新版新增資料時不會因必填欄位失敗；
其他 5 欄本來就可空或有 db_default，資料庫不動。不寫任何資料。下一版（0243）才真正刪除資料庫欄位。
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sales", "0241_t506_signed_document_render")]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.AlterField(
                    model_name="signeddocumentrender", name="pdf_title",
                    field=models.CharField("PDF 標題", max_length=200, db_default=""),
                ),
                migrations.AlterField(
                    model_name="signeddocumentrender", name="pdf_author",
                    field=models.CharField("PDF 作者", max_length=200, db_default=""),
                ),
            ],
            state_operations=[
                migrations.RemoveField(model_name="signeddocumentrender", name="attempts"),
                migrations.RemoveField(model_name="signeddocumentrender", name="last_error"),
                migrations.RemoveField(model_name="signeddocumentrender", name="pdf_sha256"),
                migrations.RemoveField(model_name="signeddocumentrender", name="started_at"),
                migrations.RemoveField(model_name="signeddocumentrender", name="finished_at"),
                migrations.RemoveField(model_name="signeddocumentrender", name="pdf_title"),
                migrations.RemoveField(model_name="signeddocumentrender", name="pdf_author"),
            ],
        ),
    ]
