"""T-484：RQ worker 每個 job 前後關掉資料庫連線。

SimpleWorker 在同一個程序裡跑 job；Django 只在 request 開始／結束時關連線，worker 沒有 request，
第一個 job 開的連線會一直留著。資料庫重啟或連線被 idle 逾時關掉後，之後每個 job 都會失敗，直到 worker 重啟。
worker 不開連線池、CONN_MAX_AGE 是 0，所以前後各呼叫一次 close_old_connections，就等於每個 job 用新連線。
"""

from django.db import close_old_connections
from rq.worker import SimpleWorker


class DjangoSimpleWorker(SimpleWorker):
    # rq 3 起多傳 execution（perform_job(job, queue, execution)）；其餘參數原樣轉傳，避免版本差異讓每個 job 都 TypeError。
    def perform_job(self, job, queue, *args, **kwargs):
        close_old_connections()
        try:
            return super().perform_job(job, queue, *args, **kwargs)
        finally:
            close_old_connections()
