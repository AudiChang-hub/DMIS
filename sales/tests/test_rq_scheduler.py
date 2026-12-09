"""T-496：worker 要帶 --with-scheduler，排定時間的 job（含 Retry interval 的重試）才會被搬回佇列執行。

rq 的 Retry(interval=...) 失敗後不是直接重排，而是放進 ScheduledJobRegistry；搬回佇列的是 worker 的 scheduler。
沒開 scheduler，這些重試會永遠停在排程區。
"""

import shlex
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase
from django_rq.management.commands.rqworker import Command as RqWorkerCommand
from rq import Retry
from rq.job import Job

from sales.tests.test_database_connection_guards import WORKERS, compose_service

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def worker_command(compose, name):
    for line in compose_service(compose, name).splitlines():
        stripped = line.strip()
        if stripped.startswith("command:"):
            return shlex.split(stripped.split(":", 1)[1])
    raise AssertionError(f"{name} 沒有 command")


class WorkerSchedulerDeploymentTests(SimpleTestCase):
    def test_every_worker_runs_with_scheduler(self):
        compose = (PROJECT_ROOT / "docker-compose.django.yml").read_text(encoding="utf-8")
        parser = RqWorkerCommand().create_parser("manage.py", "rqworker")
        for name in WORKERS:
            with self.subTest(name):
                argv = worker_command(compose, name)
                self.assertEqual(argv[:3], ["python", "manage.py", "rqworker"])
                # 用 django-rq 自己的參數解析確認：拼錯或放錯位置都會在這裡失敗。
                options = parser.parse_args(argv[3:])
                self.assertTrue(options.with_scheduler)

    def test_production_override_keeps_base_worker_command(self):
        # 正式站覆寫檔若另寫 command，就會蓋掉上面的 --with-scheduler。
        prod = (PROJECT_ROOT / "docker-compose.django.prod.yml").read_text(encoding="utf-8")
        for name in WORKERS:
            with self.subTest(name):
                self.assertNotIn("command:", compose_service(prod, name))


class RetryIntervalNeedsSchedulerTests(SimpleTestCase):
    def test_retry_with_interval_goes_to_scheduled_registry(self):
        # OCR 用 Retry(max=2, interval=[2, 5])：重試是排定時間，不是直接回佇列，需要 scheduler 才會執行。
        retry = Retry(max=2, interval=[2, 5])
        job = Job.__new__(Job)
        job._id = "ocr-retry"
        job.retries_left = retry.max
        job.retry_intervals = retry.intervals
        job.set_status = mock.Mock()
        job.log = mock.Mock()
        queue = mock.Mock()
        job.retry(queue, pipeline=mock.Mock())
        queue.schedule_job.assert_called_once()
        queue._enqueue_job.assert_not_called()
