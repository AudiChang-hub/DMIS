"""T-477：PostgreSQL 連線池只在設定 DJANGO_DB_POOL_MAX_SIZE 的程序啟用（正式站只有 web 兩色）。"""

import json
import os
import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase

PROJECT_ROOT = Path(__file__).resolve().parents[2]
POOL_KEYS = ("DJANGO_DB_POOL_MIN_SIZE", "DJANGO_DB_POOL_MAX_SIZE", "DJANGO_DB_POOL_TIMEOUT")
PRINT_DB = (
    "import json; from config.settings import DATABASES; db=DATABASES['default']; "
    "print(json.dumps({k: db.get(k) for k in ('CONN_MAX_AGE', 'CONN_HEALTH_CHECKS', 'OPTIONS')}))"
)


class DatabasePoolSettingsTests(SimpleTestCase):
    def env(self, **pool):
        env = os.environ.copy()
        for key in POOL_KEYS:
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
        env.update(pool)
        return env

    def run_python(self, code, env):
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=PROJECT_ROOT,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_pool_is_off_without_max_size(self):
        result = self.run_python(PRINT_DB, self.env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {"CONN_MAX_AGE": None, "CONN_HEALTH_CHECKS": None, "OPTIONS": None},
        )

    def test_pool_settings_from_environment(self):
        env = self.env(
            DJANGO_DB_POOL_MIN_SIZE="2", DJANGO_DB_POOL_MAX_SIZE="10", DJANGO_DB_POOL_TIMEOUT="10"
        )
        result = self.run_python(PRINT_DB, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "CONN_MAX_AGE": 0,
                "CONN_HEALTH_CHECKS": True,
                "OPTIONS": {"pool": {"min_size": 2, "max_size": 10, "timeout": 10.0}},
            },
        )

    def test_min_size_and_timeout_have_defaults(self):
        result = self.run_python(PRINT_DB, self.env(DJANGO_DB_POOL_MAX_SIZE="5"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout)["OPTIONS"],
            {"pool": {"min_size": 2, "max_size": 5, "timeout": 10.0}},
        )

    def test_django_builds_psycopg_pool_without_connecting(self):
        # 驗證 psycopg-pool 已安裝且 Django 接受這組設定；pool 預設不開啟，不會連線。
        code = (
            "import django; django.setup(); from django.db import connection; p = connection.pool; "
            "print(type(p).__name__, p.min_size, p.max_size, p.timeout, p.closed)"
        )
        result = self.run_python(code, self.env(DJANGO_DB_POOL_MAX_SIZE="10"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["ConnectionPool", "2", "10", "10.0", "True"])

    def test_invalid_pool_settings_are_rejected(self):
        unreasonable = "連線池設定不合理"
        cases = {
            "min_above_max": ({"DJANGO_DB_POOL_MIN_SIZE": "11", "DJANGO_DB_POOL_MAX_SIZE": "10"}, unreasonable),
            "zero_max": ({"DJANGO_DB_POOL_MIN_SIZE": "0", "DJANGO_DB_POOL_MAX_SIZE": "0"}, unreasonable),
            "zero_timeout": ({"DJANGO_DB_POOL_MAX_SIZE": "10", "DJANGO_DB_POOL_TIMEOUT": "0"}, unreasonable),
            "not_number": ({"DJANGO_DB_POOL_MAX_SIZE": "ten"}, "DJANGO_DB_POOL_* 必須是數字"),
        }
        for name, (pool, message) in cases.items():
            with self.subTest(name):
                result = self.run_python("import config.settings", self.env(**pool))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn(message, result.stderr)

    def test_production_compose_enables_pool_only_for_web_colors(self):
        compose = (PROJECT_ROOT / "docker-compose.django.prod.yml").read_text(encoding="utf-8")
        web_color, services = compose.split("x-web-color: &web_color\n", 1)[1].split("\nservices:\n", 1)
        self.assertIn('DJANGO_DB_POOL_MIN_SIZE: "2"', web_color)
        self.assertIn('DJANGO_DB_POOL_MAX_SIZE: "10"', web_color)
        self.assertIn('DJANGO_DB_POOL_TIMEOUT: "10"', web_color)
        # worker、管理指令容器（web）、排程指令都不開連線池。
        self.assertNotIn("DJANGO_DB_POOL", services)
        base = (PROJECT_ROOT / "docker-compose.django.yml").read_text(encoding="utf-8")
        self.assertNotIn("DJANGO_DB_POOL", base)
