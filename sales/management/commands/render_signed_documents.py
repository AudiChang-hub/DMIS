"""T-506 簽署快照的雜湊核對（sales/services/signed_pdf.py）。

T-516 收掉背景轉檔，--sweep／--retry 與它們的 timer 一併移除；只留唯讀的 --verify：
重算每份快照的 SHA-256，不符或讀不到時 exit code 1。
"""
from django.core.management.base import BaseCommand, CommandError

from sales.services import signed_pdf


class Command(BaseCommand):
    help = "核對 2.62.x 簽署快照的 SHA-256（--verify，只讀）。"

    def add_arguments(self, parser):
        parser.add_argument("--verify", action="store_true", help="只核對快照的 SHA-256，不寫入")

    def handle(self, *args, verify, **options):
        if not verify:
            raise CommandError("請指定 --verify。")
        result = signed_pdf.verify()
        for problem in result["problems"]:
            self.stdout.write(f"不符：{problem}")
        self.stdout.write(f"核對 {result['checked']} 份簽署快照；不符 {len(result['problems'])} 份。")
        if result["problems"]:
            raise CommandError("簽署快照的 SHA-256 與紀錄不符，見上方清單。")
