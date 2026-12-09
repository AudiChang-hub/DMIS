"""T-506：簽署快照轉存檔 PDF 的補排、重試與核對（sales/services/signed_pdf.py）。

- --sweep：補排 pending 超過 2 分鐘而佇列裡沒有、或 running 超過 5 分鐘（worker 被中斷）的；timer 每 10 分鐘跑一次。
- --retry：失敗的改回 pending 重排；timer 每天 03:55 跑一次。
- --verify：重算每份快照的 SHA-256（目前有效且已產生 PDF 的另核對 PDF），不符時 exit code 1；只讀。
"""
from django.core.management.base import BaseCommand, CommandError

from sales.services import signed_pdf


class Command(BaseCommand):
    help = "簽署快照轉存檔 PDF：補排遺失或卡住的（--sweep）、重試失敗的（--retry）、核對雜湊（--verify）。"

    def add_arguments(self, parser):
        parser.add_argument("--sweep", action="store_true", help="補排遺失或卡住的轉檔")
        parser.add_argument("--retry", action="store_true", help="重試產生失敗的")
        parser.add_argument("--verify", action="store_true", help="只核對快照與 PDF 的 SHA-256，不寫入")

    def handle(self, *args, sweep, retry, verify, **options):
        if not (sweep or retry or verify):
            raise CommandError("請指定 --sweep、--retry 或 --verify。")
        if sweep:
            result = signed_pdf.sweep()
            self.stdout.write(f"補排：卡住改回等待 {result['stuck']} 筆；重新排入 {result['queued']} 筆。")
        if retry:
            result = signed_pdf.retry_failed()
            self.stdout.write(f"重試失敗的：{result['retried']} 筆。")
        if verify:
            result = signed_pdf.verify()
            for problem in result["problems"]:
                self.stdout.write(f"不符：{problem}")
            self.stdout.write(f"核對 {result['checked']} 份簽署快照；不符 {len(result['problems'])} 份。")
            if result["problems"]:
                raise CommandError("簽署快照或存檔 PDF 的 SHA-256 與紀錄不符，見上方清單。")
