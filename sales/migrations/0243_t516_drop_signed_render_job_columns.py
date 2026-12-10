"""T-516 第二步（使用者 2026-12-10 選 A「保留快照唯讀，只收掉轉檔」，分兩版）：刪除背景轉檔留下的 7 個資料庫欄位與狀態索引。

0242（2.63.0）已把嘗試次數、最後錯誤、PDF SHA-256、開始／完成時間、PDF 標題／作者從 model 狀態移除，
pdf_title／pdf_author 也補了 db_default；上一版程式完全不讀寫這 7 欄，舊版上線時先刪欄位也不會出錯。
signed_render_status_idx（status, created_at）原本給背景轉檔挑待產生的紀錄用，2.63.0 起沒有任何查詢會用到，一併移除。
每欄一句 DROP COLUMN（CI 的 SQLite 不接受一句刪多欄）。不寫任何資料。
回復時補回欄位並帶原本的預設值（舊值不還原，部署前備份保有原資料）。
"""
from django.db import migrations

TABLE = '"sales_signeddocumentrender"'

# (欄位, 回復時 ADD COLUMN 的型別與預設值)；比照 0241 建立、0242 補 db_default 後的定義。
DROPPED_COLUMNS = (
    ("attempts", 'smallint DEFAULT 0 NOT NULL CHECK ("attempts" >= 0)'),
    ("last_error", "varchar(500) DEFAULT '' NOT NULL"),
    ("pdf_sha256", "varchar(64) DEFAULT '' NOT NULL"),
    ("started_at", "timestamp with time zone NULL"),
    ("finished_at", "timestamp with time zone NULL"),
    ("pdf_title", "varchar(200) DEFAULT '' NOT NULL"),
    ("pdf_author", "varchar(200) DEFAULT '' NOT NULL"),
)


class Migration(migrations.Migration):
    # 已確認上一版（含 0242）程式與 model 都不再使用這 7 欄與這個索引。
    zero_downtime_safe = True

    dependencies = [("sales", "0242_t516_remove_signed_render_job_state")]

    operations = [
        migrations.RemoveIndex(model_name="signeddocumentrender", name="signed_render_status_idx"),
        *[
            migrations.RunSQL(
                sql=f'ALTER TABLE {TABLE} DROP COLUMN "{column}";',
                reverse_sql=f'ALTER TABLE {TABLE} ADD COLUMN "{column}" {definition};',
            )
            for column, definition in DROPPED_COLUMNS
        ],
    ]
