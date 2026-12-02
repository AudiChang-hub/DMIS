"""T-398 O5：備份超過 36 小時沒更新或還原演練沒通過時，admin 首頁顯示提示；備份腳本寫出狀態檔。"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from sales.services.restore_drill_status import backup_status
from sales.services.system_integrity import backup_health_alerts


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _iso(**ago):
    return (datetime.now(timezone.utc) - timedelta(**ago)).isoformat()


class _StatusFolderMixin:
    """在暫存資料夾放演練狀態（latest.json）與備份狀態（backup-latest.json）。"""

    def status_folder(self, *, backup=None, drill=None):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        if backup is not None:
            (folder / "backup-latest.json").write_text(json.dumps(backup), encoding="utf-8")
        if drill is not None:
            (folder / "latest.json").write_text(json.dumps(drill), encoding="utf-8")
        return override_settings(RESTORE_DRILL_STATUS_PATH=str(folder / "latest.json"))

    @staticmethod
    def drill(**changes):
        return {"status": "success", "checked_at": _iso(days=1), "tables": 2, "rows": 20,
                "media_files": 3, "duration_seconds": 8, **changes}


class BackupHealthAlertTests(_StatusFolderMixin, SimpleTestCase):
    def test_no_status_path_means_no_alert(self):
        with override_settings(RESTORE_DRILL_STATUS_PATH=""):
            self.assertIsNone(backup_status())
            self.assertEqual(backup_health_alerts(), [])

    def test_recent_backup_and_passing_drill_have_no_alert(self):
        with self.status_folder(backup={"backup_at": _iso(hours=35)}, drill=self.drill()):
            self.assertFalse(backup_status()["stale"])
            self.assertEqual(backup_health_alerts(), [])

    def test_backup_older_than_36_hours_is_reported_with_time(self):
        with self.status_folder(backup={"backup_at": _iso(hours=37)}, drill=self.drill()):
            alerts = backup_health_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertRegex(alerts[0], r"資料庫備份最近一次在 \d{4}/\d{2}/\d{2} \d{2}:\d{2}，已超過 36 小時沒有更新。")

    def test_missing_or_malformed_backup_record_is_reported(self):
        for backup in (None, {}, {"backup_at": "not-a-date"}, {"backup_at": "2026-12-01T10:00:00"}, []):
            with self.subTest(backup=backup), self.status_folder(backup=backup, drill=self.drill()):
                alerts = backup_health_alerts()
                self.assertEqual(len(alerts), 1)
                self.assertIn("找不到資料庫備份完成紀錄", alerts[0])

    def test_failed_or_overdue_drill_is_reported_but_running_is_not(self):
        backup = {"backup_at": _iso(hours=1)}
        cases = (
            (self.drill(status="failed"), "還原演練失敗，請管理者檢查。"),
            (self.drill(checked_at=_iso(days=9)), "演練紀錄逾期，請檢查排程。"),
        )
        for drill, expected in cases:
            with self.subTest(drill=drill["status"]), self.status_folder(backup=backup, drill=drill):
                self.assertEqual(backup_health_alerts(), [expected])
        with self.status_folder(backup=backup, drill={"status": "running", "checked_at": _iso(minutes=5)}):
            self.assertEqual(backup_health_alerts(), [])

    def test_both_problems_are_listed_together(self):
        with self.status_folder(backup={"backup_at": _iso(days=3)}, drill=self.drill(status="failed")):
            self.assertEqual(len(backup_health_alerts()), 2)


class DashboardBackupAlertTests(_StatusFolderMixin, TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("t398-root", password="unused-pass-398")
        self.staff = get_user_model().objects.create_user("t398-sales", password="unused-pass-398")

    def test_superuser_sees_alert_linking_to_integrity_report(self):
        self.client.force_login(self.admin)
        with self.status_folder(backup={"backup_at": _iso(days=2)}, drill=self.drill(status="failed")):
            response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "data-backup-alert")
        self.assertContains(response, 'class="callout callout--danger home-backup-alert"')
        self.assertContains(response, "已超過 36 小時沒有更新")
        self.assertContains(response, "還原演練失敗，請管理者檢查。")
        self.assertContains(response, f'href="{reverse("system_integrity_report")}"')

    def test_healthy_backup_shows_no_alert(self):
        self.client.force_login(self.admin)
        with self.status_folder(backup={"backup_at": _iso(hours=2)}, drill=self.drill()):
            response = self.client.get(reverse("dashboard"))
        self.assertNotContains(response, "data-backup-alert")

    def test_non_superuser_never_sees_alert(self):
        self.client.force_login(self.staff)
        with self.status_folder(backup={"backup_at": _iso(days=2)}, drill=self.drill(status="failed")):
            response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "data-backup-alert")


class CloudflaredImagePinTests(SimpleTestCase):
    def test_production_tunnel_image_is_pinned_to_a_release(self):
        compose = (PROJECT_ROOT / "docker-compose.django.prod.yml").read_text(encoding="utf-8")
        self.assertNotIn("cloudflared:latest", compose)
        self.assertRegex(compose, r"image: cloudflare/cloudflared:\d{4}\.\d+\.\d+\s")


@unittest.skipIf(os.name == "nt" or not all(shutil.which(tool) for tool in ("bash", "flock", "rsync", "gzip", "tar")),
                 "需要 Linux 的 bash、flock、rsync")
class BackupScriptStatusFileTests(SimpleTestCase):
    """實際執行備份腳本（假 docker）：成功後寫出只含時間、0644 的狀態檔；寫不進去也不讓備份失敗。"""

    def run_backup(self, status_dir):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / "project" / ".git").mkdir(parents=True)
        (root / "media").mkdir()
        (root / "media" / "a.txt").write_text("media", encoding="utf-8")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        (bin_dir / "docker").write_text("#!/usr/bin/env bash\necho 'SELECT 1;'\n", encoding="utf-8")
        (bin_dir / "docker").chmod(0o755)
        env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
               "DMIS_NEXT_PROJECT_DIR": str(root / "project"), "DJANGO_MEDIA_PATH": str(root / "media"),
               "DMIS_DATA_ROOT": str(root), "DMIS_BACKUP_ROOT": str(root / "backups"),
               "DMIS_BACKUP_LOCK_FILE": str(root / ".lock"), "DMIS_BACKUP_SKIP_PRUNE": "1",
               "DMIS_BACKUP_DAILY_ONLY": "1", "DMIS_BACKUP_STATUS_DIR": str(status_dir(root))}
        script = PROJECT_ROOT / "scripts" / "backup_django_data.sh"
        result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return root, result.stdout + result.stderr

    def test_successful_backup_publishes_readable_timestamp(self):
        def status_dir(root):
            (root / "restore-drills").mkdir()
            return root / "restore-drills"

        root, _ = self.run_backup(status_dir)
        target = root / "restore-drills" / "backup-latest.json"
        record = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(set(record), {"backup_at"})
        written = datetime.fromisoformat(record["backup_at"])
        self.assertLess(abs(datetime.now(timezone.utc) - written), timedelta(minutes=5))
        self.assertEqual(target.stat().st_mode & 0o777, 0o644)
        self.assertFalse((root / "restore-drills" / "backup-latest.json.tmp").exists())
        with override_settings(RESTORE_DRILL_STATUS_PATH=str(root / "restore-drills" / "latest.json")):
            self.assertFalse(backup_status()["stale"])

    def test_unwritable_status_folder_only_warns(self):
        _, output = self.run_backup(lambda root: root / "missing-folder")
        self.assertIn("WARNING: 無法更新備份狀態檔", output)
        self.assertTrue(re.search(r"備份完成：", output))
