"""T-484：RQ worker 每個 job 前後關連線；交易閒置逾時（idle_in_transaction_session_timeout）與 PGOPTIONS 合併。"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.utils.module_loading import import_string
from rq.worker import SimpleWorker

from sales.rq_worker import DjangoSimpleWorker

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKER_CLASS = "sales.rq_worker.DjangoSimpleWorker"
WORKERS = ("ocr-worker", "search-worker", "import-worker")
DJANGO_SERVICES = ("web", *WORKERS)
IDLE_KEY = "DJANGO_DB_IDLE_IN_TRANSACTION_TIMEOUT"
POOL_KEYS = ("DJANGO_DB_POOL_MIN_SIZE", "DJANGO_DB_POOL_MAX_SIZE", "DJANGO_DB_POOL_TIMEOUT")
PRINT_OPTIONS = (
    "import json; from config.settings import DATABASES; "
    "print(json.dumps(DATABASES['default'].get('OPTIONS')))"
)


def run_python(code, env, timeout=30):
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def compose_service(compose, name):
    return compose.split(f"\n  {name}:\n", 1)[1].split("\n\n", 1)[0]


class IdleInTransactionSettingsTests(SimpleTestCase):
    def env(self, **extra):
        env = os.environ.copy()
        for key in (*POOL_KEYS, IDLE_KEY, "PGOPTIONS"):
            env.pop(key, None)
        env.update(
            {
                "DJANGO_SETTINGS_MODULE": "config.settings",
                "POSTGRES_HOST": "database.invalid",
                "POSTGRES_DB": "dmis_test",
                "DJANGO_DB_USER": "dmis_app",
                "DJANGO_DB_PASSWORD": "runtime-password-for-test-only",
            }
        )
        env.update(extra)
        return env

    def options(self, **extra):
        result = run_python(PRINT_OPTIONS, self.env(**extra))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_unset_or_zero_adds_no_options(self):
        self.assertIsNone(self.options())
        self.assertIsNone(self.options(**{IDLE_KEY: "0"}))
        self.assertIsNone(self.options(**{IDLE_KEY: "0", "PGOPTIONS": "-c lock_timeout=10s"}))

    def test_timeout_in_seconds_becomes_connection_option(self):
        self.assertEqual(
            self.options(**{IDLE_KEY: "60"}),
            {"options": "-c idle_in_transaction_session_timeout=60s"},
        )

    def test_pgoptions_is_merged_not_dropped(self):
        # libpq 收到 options 參數就不看 PGOPTIONS；部署跑 migration 靠 PGOPTIONS 設 lock_timeout，必須保留。
        self.assertEqual(
            self.options(**{IDLE_KEY: "60", "PGOPTIONS": "-c lock_timeout=10s"}),
            {"options": "-c lock_timeout=10s -c idle_in_transaction_session_timeout=60s"},
        )

    def test_pool_and_idle_timeout_are_both_kept(self):
        self.assertEqual(
            self.options(**{IDLE_KEY: "60", "DJANGO_DB_POOL_MAX_SIZE": "10"}),
            {
                "options": "-c idle_in_transaction_session_timeout=60s",
                "pool": {"min_size": 2, "max_size": 10, "timeout": 10.0},
            },
        )

    def test_invalid_values_are_rejected(self):
        for value in ("abc", "-1", "1.5", "60s", "٦٠"):
            with self.subTest(value=value):
                result = run_python("import config.settings", self.env(**{IDLE_KEY: value}))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn(IDLE_KEY, result.stderr)


class ConnectionGuardDeploymentTests(SimpleTestCase):
    def read(self, *parts):
        return PROJECT_ROOT.joinpath(*parts).read_text(encoding="utf-8")

    def test_every_worker_uses_django_worker_class(self):
        compose = self.read("docker-compose.django.yml")
        for name in WORKERS:
            with self.subTest(name):
                self.assertIn(f"--worker-class {WORKER_CLASS}", compose_service(compose, name))
        self.assertNotIn("rq.worker.SimpleWorker", compose)
        self.assertNotIn("--worker-class", self.read("docker-compose.django.prod.yml"))

    def test_web_and_workers_share_the_same_idle_timeout(self):
        compose = self.read("docker-compose.django.yml")
        for name in DJANGO_SERVICES:
            with self.subTest(name):
                self.assertIn(f'{IDLE_KEY}: "60"', compose_service(compose, name))
        # 正式站覆寫檔不另設，避免兩處數值不同；web 兩色 extends web 會繼承。
        self.assertNotIn(IDLE_KEY, self.read("docker-compose.django.prod.yml"))

    def test_deploy_migration_still_sets_lock_timeout_through_pgoptions(self):
        script = self.read("scripts", "deploy_web_bluegreen.sh")
        self.assertIn("MIGRATE_LOCK_TIMEOUT=${DMIS_MIGRATE_LOCK_TIMEOUT:-10s}", script)
        self.assertIn('-e "PGOPTIONS=-c lock_timeout=$MIGRATE_LOCK_TIMEOUT"', script)


class DjangoSimpleWorkerTests(SimpleTestCase):
    def test_worker_class_path_imports(self):
        # compose 用字串指定類別；打錯字 worker 會一直重啟。
        worker_class = import_string(WORKER_CLASS)
        self.assertIs(worker_class, DjangoSimpleWorker)
        self.assertTrue(issubclass(worker_class, SimpleWorker))

    def run_job(self, side_effect):
        calls = mock.Mock()
        calls.parent.side_effect = side_effect
        worker = object.__new__(DjangoSimpleWorker)
        with mock.patch("sales.rq_worker.close_old_connections", calls.close), mock.patch.object(
            SimpleWorker, "perform_job", calls.parent
        ):
            try:
                result = worker.perform_job("job", "queue")
            except RuntimeError:
                result = "raised"
        return calls, result

    def test_closes_connections_before_and_after_each_job(self):
        calls, result = self.run_job(lambda job, queue: True)
        self.assertIs(result, True)
        self.assertEqual(
            calls.mock_calls,
            [mock.call.close(), mock.call.parent("job", "queue"), mock.call.close()],
        )

    def test_closes_connection_even_when_job_handling_raises(self):
        def boom(job, queue):
            raise RuntimeError("boom")

        calls, result = self.run_job(boom)
        self.assertEqual(result, "raised")
        self.assertEqual(
            calls.mock_calls,
            [mock.call.close(), mock.call.parent("job", "queue"), mock.call.close()],
        )


# 在子程序裡模擬 worker／web：連 PostgreSQL 測試資料庫，結果以 JSON 印出。
POSTGRES_SCENARIOS = r"""
import json, time
import django
django.setup()
import psycopg
from unittest import mock
from django.db import connection, transaction
from rq.worker import SimpleWorker
from sales.rq_worker import DjangoSimpleWorker

def query():
    with connection.cursor() as cursor:
        cursor.execute("select 1")
        return cursor.fetchone()[0]

def show(name):
    with connection.cursor() as cursor:
        cursor.execute(f"show {name}")
        return cursor.fetchone()[0]

def error_name(func):
    try:
        func()
    except Exception as error:
        return type(error).__name__
    return None

def terminate_current_backend():
    params = connection.get_connection_params()
    keys = ("dbname", "user", "password", "host", "port")
    with psycopg.connect(**{k: params[k] for k in keys if params.get(k)}, autocommit=True) as other:
        other.execute("select pg_terminate_backend(%s)", [connection.connection.info.backend_pid])
    time.sleep(0.3)

worker = object.__new__(DjangoSimpleWorker)
def run_job(func):
    with mock.patch.object(SimpleWorker, "perform_job", lambda self, job, queue: job()):
        return worker.perform_job(func, None)

out = {"lock_timeout": show("lock_timeout"), "idle": show("idle_in_transaction_session_timeout")}
if MODE == "worker":
    # 連線被伺服器關掉（如資料庫重啟）後，不經 hook 的查詢會失敗；經 hook 的 job 換新連線照常成功。
    query()
    terminate_current_backend()
    out["without_hook"] = error_name(query)
    connection.close()
    query()
    terminate_current_backend()
    out["jobs"] = [error_name(lambda: run_job(query)) for _ in range(2)]
    out["connection_left_open"] = connection.connection is not None

    def idle_too_long():
        with transaction.atomic():
            query()
            time.sleep(IDLE_SLEEP)
            query()

    out["idle_job"] = error_name(lambda: run_job(idle_too_long))
    out["next_job"] = error_name(lambda: run_job(query))
connection.close()
if connection.settings_dict["OPTIONS"].get("pool"):
    connection.close_pool()
print("RESULT " + json.dumps(out))
"""


@unittest.skipUnless(connection.vendor == "postgresql", "需要 PostgreSQL（CI 的 django-postgres job）")
class PostgresConnectionGuardTests(TestCase):
    def run_scenario(self, mode, **extra):
        env = os.environ.copy()
        for key in (*POOL_KEYS, IDLE_KEY, "PGOPTIONS"):
            env.pop(key, None)
        env.update(
            {
                "DJANGO_SETTINGS_MODULE": "config.settings",
                "POSTGRES_DB": connection.settings_dict["NAME"],
                IDLE_KEY: "1",
                "PGOPTIONS": "-c lock_timeout=10s",
            }
        )
        env.update(extra)
        code = f"MODE = {mode!r}\nIDLE_SLEEP = 1.6\n" + POSTGRES_SCENARIOS
        result = run_python(code, env, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        line = [row for row in result.stdout.splitlines() if row.startswith("RESULT ")][-1]
        return json.loads(line.removeprefix("RESULT "))

    def test_worker_recovers_and_idle_transaction_is_cut(self):
        out = self.run_scenario("worker")
        # PGOPTIONS 的 lock_timeout 與 settings 的閒置逾時同時生效。
        self.assertEqual(out["lock_timeout"], "10s")
        self.assertEqual(out["idle"], "1s")
        # 對照組：沒有 hook 時，已被關掉的連線會讓下一個查詢失敗（T-484 的成因）。
        self.assertEqual(out["without_hook"], "OperationalError")
        self.assertEqual(out["jobs"], [None, None])
        self.assertFalse(out["connection_left_open"])
        # 交易中閒置超過逾時，PostgreSQL 關掉連線，job 失敗；下一個 job 照常。
        # 伺服器以 FATAL 25P03 關連線：客戶端先讀到訊息是 InternalError，socket 先被關則是 OperationalError，依時序而定。
        self.assertIn(out["idle_job"], {"OperationalError", "InternalError"})
        self.assertIsNone(out["next_job"])

    def test_web_pool_connections_get_both_options(self):
        out = self.run_scenario("web", DJANGO_DB_POOL_MIN_SIZE="1", DJANGO_DB_POOL_MAX_SIZE="2")
        self.assertEqual(out["lock_timeout"], "10s")
        self.assertEqual(out["idle"], "1s")
