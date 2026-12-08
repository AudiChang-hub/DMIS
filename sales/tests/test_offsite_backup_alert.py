"""T-406：異地備份（QNAP）失敗或超過 2 小時沒成功、異地還原演練失敗／逾期時，admin 首頁提示。"""

import json
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from sales.services.restore_drill_status import offsite_backup_status, offsite_drill_status
from sales.services.system_integrity import backup_health_alerts, offsite_backup_alerts


def _iso(**ago):
    return (datetime.now(timezone.utc) - timedelta(**ago)).isoformat()


class _OffsiteFolderMixin:
    """暫存狀態資料夾：本機每日備份與每週演練都正常，只變動異地兩個檔。"""

    def status_folder(self, *, backup=None, drill=None, raw_backup=None):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "backup-latest.json").write_text(json.dumps({"backup_at": _iso(hours=1)}), encoding="utf-8")
        (folder / "latest.json").write_text(json.dumps({
            "status": "success", "checked_at": _iso(days=1), "tables": 2, "rows": 20,
            "media_files": 3, "duration_seconds": 8}), encoding="utf-8")
        if raw_backup is not None:
            (folder / "offsite-backup-latest.json").write_text(raw_backup, encoding="utf-8")
        elif backup is not None:
            (folder / "offsite-backup-latest.json").write_text(json.dumps(backup), encoding="utf-8")
        if drill is not None:
            (folder / "offsite-drill-latest.json").write_text(json.dumps(drill), encoding="utf-8")
        return override_settings(RESTORE_DRILL_STATUS_PATH=str(folder / "latest.json"))

    @staticmethod
    def backup(**changes):
        return {"status": "success", "checked_at": _iso(minutes=10), "backup_at": _iso(minutes=10),
                "failed_stage": None, **changes}


class OffsiteBackupAlertTests(_OffsiteFolderMixin, SimpleTestCase):
    def test_not_set_up_yet_means_no_alert(self):
        with self.status_folder():
            self.assertIsNone(offsite_backup_status())
            self.assertIsNone(offsite_drill_status())
            self.assertEqual(backup_health_alerts(), [])
        with override_settings(RESTORE_DRILL_STATUS_PATH=""):
            self.assertEqual(offsite_backup_alerts(), [])

    def test_recent_success_has_no_alert(self):
        with self.status_folder(backup=self.backup(backup_at=_iso(minutes=110)),
                                drill={"status": "success", "checked_at": _iso(days=20)}):
            self.assertEqual(backup_health_alerts(), [])

    def test_success_older_than_two_hours_is_reported_with_time(self):
        with self.status_folder(backup=self.backup(backup_at=_iso(minutes=130))):
            alerts = backup_health_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertRegex(alerts[0], r"^異地備份（QNAP）最近一次成功在 \d{4}/\d{2}/\d{2} \d{2}:\d{2}，已超過 2 小時沒有更新。$")

    def test_failure_is_reported_immediately_with_last_success(self):
        with self.status_folder(backup=self.backup(status="failed", failed_stage="upload")):
            alerts = backup_health_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertRegex(alerts[0], r"^異地備份（QNAP）最近一次執行失敗，最近一次成功在 .+。$")
        with self.status_folder(backup=self.backup(status="failed", backup_at=None)):
            self.assertEqual(backup_health_alerts(), ["異地備份（QNAP）最近一次執行失敗，還沒有成功紀錄。"])

    def test_malformed_record_is_reported(self):
        cases = ("not json", "[]", json.dumps({"status": "odd"}), json.dumps(self.backup(backup_at="2026-12-01T10:00:00")))
        for raw in cases:
            with self.subTest(raw=raw), self.status_folder(raw_backup=raw):
                self.assertEqual(backup_health_alerts(), ["異地備份（QNAP）狀態紀錄無法讀取，請管理者檢查。"])

    def test_offsite_drill_failed_overdue_or_running(self):
        cases = (
            ({"status": "failed", "checked_at": _iso(days=1)}, ["異地還原演練失敗，請管理者檢查。"]),
            ({"status": "success", "checked_at": _iso(days=41)}, ["異地還原演練紀錄逾期，請檢查排程。"]),
            ({"status": "running", "checked_at": _iso(minutes=5)}, []),
            ({"status": "running", "checked_at": _iso(hours=2)}, ["異地還原演練紀錄逾期，請檢查排程。"]),
            ({"status": "success"}, ["異地還原演練紀錄無法讀取，請管理者檢查。"]),
        )
        for drill, expected in cases:
            with self.subTest(drill=drill), self.status_folder(backup=self.backup(), drill=drill):
                self.assertEqual(backup_health_alerts(), expected)

    def test_local_and_offsite_problems_are_listed_together(self):
        # 本機每日備份與演練紀錄都不存在，異地備份失敗：三項依序列出。
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "offsite-backup-latest.json").write_text(json.dumps(self.backup(status="failed")), encoding="utf-8")
        with override_settings(RESTORE_DRILL_STATUS_PATH=str(folder / "latest.json")):
            alerts = backup_health_alerts()
        self.assertEqual(len(alerts), 3)
        self.assertIn("異地備份（QNAP）最近一次執行失敗", alerts[2])


class DashboardOffsiteAlertTests(_OffsiteFolderMixin, TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("t406-root", password="unused-pass-406")
        self.staff = get_user_model().objects.create_user("t406-sales", password="unused-pass-406")

    def test_superuser_sees_offsite_failure_and_staff_does_not(self):
        with self.status_folder(backup=self.backup(status="failed")):
            self.client.force_login(self.admin)
            response = self.client.get(reverse("dashboard"))
            self.assertContains(response, "data-backup-alert")
            self.assertContains(response, "異地備份（QNAP）最近一次執行失敗")
            self.client.force_login(self.staff)
            response = self.client.get(reverse("dashboard"))
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, "data-backup-alert")
