from django.core.management.base import BaseCommand, CommandError

from sales.services.id_ocr_retention import CONTENT_DAYS, ROW_DAYS, purge_id_ocr_jobs


class Command(BaseCommand):
    help = (
        f"清理證件辨識暫存（T-498）：照片與辨識結果保留 {CONTENT_DAYS} 天、資料列 {ROW_DAYS} 天，"
        f"另刪 ocr_jobs/ 下超過 {ROW_DAYS} 天沒有資料列引用的檔案；每日排程。"
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="只計算筆數，不寫入、不刪檔。")

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        counts = purge_id_ocr_jobs(dry_run=dry_run)
        verb = "預計" if dry_run else "已"
        self.stdout.write(
            f"{'（dry-run，未變更）' if dry_run else ''}"
            f"{verb}作廢 {counts['invalidated']} 筆、刪照片 {counts['photos_deleted']} 個、"
            f"清除辨識結果與照片路徑 {counts['rows_cleared']} 筆、刪資料列 {counts['rows_deleted']} 筆、"
            f"刪孤兒檔 {counts['orphans_deleted']} 個；失敗 {counts['errors']} 項。"
        )
        if counts["errors"]:
            raise CommandError("有檔案刪除失敗，詳見記錄；下次排程會再試。")
