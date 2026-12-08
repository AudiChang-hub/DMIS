"""T-406：每小時異地備份、維護、設定與安裝腳本的行為（以假的 restic 與假的本機備份腳本執行）。"""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
REST_SECRET = "rest-secret-T406"
KEY_SECRET = "restic-key-secret-T406"

FAKE_RESTIC = textwrap.dedent("""\
    #!/usr/bin/env bash
    # 假 restic：記錄參數與 RESTIC_* 環境變數，依 FAKE_RESTIC_MODE 決定成敗。
    printf '%s\\n' "$*" >>"$FAKE_RESTIC_LOG"
    env | grep '^RESTIC_' >>"$FAKE_RESTIC_ENV" || true
    if [[ "${FAKE_RESTIC_MODE:-ok}" == "fail" ]]; then
        repository=""
        while [[ $# -gt 0 ]]; do
            if [[ "$1" == "--repository-file" ]]; then repository=$(cat "$2"); fi
            shift
        done
        echo "Fatal: unable to open repository at ${repository#rest:}: connection refused" >&2
        exit 1
    fi
    echo "snapshot 1234abcd saved"
    """)

FAKE_BACKUP = textwrap.dedent("""\
    #!/usr/bin/env bash
    set -euo pipefail
    # 假 backup_django_data.sh：照真腳本的輸出位置寫 dump 與媒體鏡像。
    echo "fake backup $DMIS_BACKUP_DAILY_ONLY $DMIS_BACKUP_SKIP_PRUNE" >>"$FAKE_BACKUP_LOG"
    echo "status-dir $DMIS_BACKUP_STATUS_DIR" >>"$FAKE_BACKUP_LOG"
    if [[ "${FAKE_BACKUP_MODE:-ok}" == "fail" ]]; then exit 1; fi
    if [[ "${FAKE_BACKUP_MODE:-ok}" == "locked" ]]; then echo "已有備份程序執行中，本輪略過"; exit 0; fi
    mkdir -p "$DMIS_BACKUP_ROOT/postgres/daily" "$DMIS_BACKUP_ROOT/media-current"
    name="$DMIS_BACKUP_ROOT/postgres/daily/dmis_$(date +%Y%m%d_%H%M%S%N).sql.gz"
    echo dump | gzip -c >"$name"
    echo photo >"$DMIS_BACKUP_ROOT/media-current/a.jpg"
    """)


def write_executable(path, content):
    path.write_text(content, encoding="utf-8", newline="\n")
    path.chmod(0o755)


@unittest.skipIf(sys.platform == "win32", "正式腳本使用 Linux flock、GNU find／stat")
class OffsiteBackupScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = self.tmp / "data"
        (self.data / "restore-drills").mkdir(parents=True)
        self.secrets = self.tmp / "secrets"
        self.secrets.mkdir(mode=0o700)
        self.repository = self.secrets / "repository"
        self.password = self.secrets / "password"
        self.repository.write_text(f"rest:http://dmis-prod:{REST_SECRET}@nas.example.invalid:8000/dmis-prod/\n")
        self.password.write_text(KEY_SECRET + "\n")
        self.repository.chmod(0o600)
        self.password.chmod(0o600)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        write_executable(self.bin / "restic", FAKE_RESTIC)
        self.backup = self.tmp / "fake_backup.sh"
        write_executable(self.backup, FAKE_BACKUP)
        self.restic_log = self.tmp / "restic.log"
        self.restic_env = self.tmp / "restic.env"
        self.backup_log = self.tmp / "backup.log"
        self.status = self.data / "restore-drills" / "offsite-backup-latest.json"

    def env(self, **changes):
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.tmp),
            "DMIS_DATA_ROOT": str(self.data),
            "DMIS_OFFSITE_SECRET_DIR": str(self.secrets),
            "DMIS_OFFSITE_BACKUP_SCRIPT": str(self.backup),
            "FAKE_RESTIC_LOG": str(self.restic_log),
            "FAKE_RESTIC_ENV": str(self.restic_env),
            "FAKE_BACKUP_LOG": str(self.backup_log),
            # 呼叫端殘留的 RESTIC_* 不可被帶進 restic。
            "RESTIC_PASSWORD": "leaked-from-caller",
            "RESTIC_REPOSITORY": "rest:http://caller:leak@elsewhere.invalid/",
        }
        env.update(changes)
        return env

    def run_backup(self, **changes):
        return subprocess.run(["bash", str(SCRIPTS / "offsite_backup.sh")], env=self.env(**changes),
                              capture_output=True, text=True, timeout=60)

    def read_status(self):
        return json.loads(self.status.read_text(encoding="utf-8"))

    def assert_no_secret(self, *texts):
        for text in texts:
            self.assertNotIn(REST_SECRET, text)
            self.assertNotIn(KEY_SECRET, text)

    def test_success_uploads_dump_and_media_with_secret_files_only(self):
        result = self.run_backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        status = self.read_status()
        self.assertEqual(status["status"], "success")
        self.assertIsNotNone(status["backup_at"])
        self.assertIsNone(status["failed_stage"])
        self.assertEqual(oct(self.status.stat().st_mode & 0o777), "0o644")
        args = self.restic_log.read_text()
        self.assertIn(f"--repository-file {self.repository}", args)
        self.assertIn(f"--password-file {self.password}", args)
        self.assertIn("backup --tag dmis-next --host dmis-next --limit-upload 3000", args)
        self.assertIn("upload/database.sql.gz", args)
        self.assertIn("local/media-current", args)
        # append-only：正式主機不做任何刪除類操作。
        for forbidden in ("forget", "prune", "key remove"):
            self.assertNotIn(forbidden, args)
        self.assertEqual(self.restic_env.read_text(), "")
        self.assert_no_secret(args, result.stdout, result.stderr, self.status.read_text())
        # 本機備份腳本以「只做每日、不清理」模式執行，狀態寫在暫存區，不動首頁的每日備份時間。
        backup_log = self.backup_log.read_text()
        self.assertIn("fake backup 1 1", backup_log)
        self.assertIn("offsite-staging/status", backup_log)
        self.assertFalse((self.data / "restore-drills" / "backup-latest.json").exists())

    def test_missing_secret_file_fails_with_clear_message(self):
        self.password.unlink()
        result = self.run_backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("找不到restic 金鑰檔案", result.stdout)
        status = self.read_status()
        self.assertEqual((status["status"], status["failed_stage"]), ("failed", "config"))
        self.assertFalse(self.restic_log.exists())

    def test_secret_file_readable_by_others_is_rejected(self):
        self.repository.chmod(0o644)
        result = self.run_backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("權限太寬", result.stdout)
        self.assertEqual(self.read_status()["failed_stage"], "config")
        self.assertFalse(self.restic_log.exists())

    def test_symlinked_or_empty_secret_is_rejected(self):
        self.password.unlink()
        self.password.symlink_to(self.repository)
        self.assertNotEqual(self.run_backup().returncode, 0)
        self.password.unlink()
        self.password.write_text("")
        self.password.chmod(0o600)
        result = self.run_backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("是空的", result.stdout)

    def test_invalid_settings_are_rejected(self):
        for name, value in (("DMIS_OFFSITE_LIMIT_UPLOAD_KIB", "fast"), ("DMIS_OFFSITE_HOST_LABEL", "a b"),
                            ("DMIS_OFFSITE_KEEP_LOCAL_DUMPS", "0")):
            with self.subTest(name=name):
                result = self.run_backup(**{name: value})
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.read_status()["failed_stage"], "config")

    def test_upload_failure_is_reported_and_credentials_are_masked(self):
        self.assertEqual(self.run_backup().returncode, 0)
        last_success = self.read_status()["backup_at"]
        result = self.run_backup(FAKE_RESTIC_MODE="fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ERROR: 異地備份失敗（階段：upload）", result.stdout)
        self.assertIn("http://***@nas.example.invalid", result.stdout)
        self.assert_no_secret(result.stdout, result.stderr)
        status = self.read_status()
        self.assertEqual((status["status"], status["failed_stage"]), ("failed", "upload"))
        # 失敗時保留上一次成功時間，首頁才能判斷已經多久沒有成功。
        self.assertEqual(status["backup_at"], last_success)

    def test_local_dump_failure_is_reported(self):
        result = self.run_backup(FAKE_BACKUP_MODE="fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read_status()["failed_stage"], "dump")
        self.assertFalse(self.restic_log.exists())

    def test_busy_local_backup_skips_without_marking_failure(self):
        result = self.run_backup(FAKE_BACKUP_MODE="locked")
        self.assertEqual(result.returncode, 0)
        self.assertIn("略過異地備份", result.stdout)
        self.assertFalse(self.status.exists())
        self.assertFalse(self.restic_log.exists())

    def test_concurrent_run_is_skipped(self):
        lock = self.data / ".offsite-backup.lock"
        holder = subprocess.Popen(["flock", str(lock), "sleep", "5"])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        for _ in range(50):
            if subprocess.run(["flock", "-n", str(lock), "true"]).returncode != 0:
                break
            subprocess.run(["sleep", "0.1"])
        result = self.run_backup()
        self.assertEqual(result.returncode, 0)
        self.assertIn("本輪略過", result.stdout)
        self.assertFalse(self.backup_log.exists())

    def test_only_recent_staging_dumps_are_kept(self):
        for _ in range(4):
            self.assertEqual(self.run_backup(DMIS_OFFSITE_KEEP_LOCAL_DUMPS="2").returncode, 0)
        dumps = list((self.data / "offsite-staging/local/postgres/daily").glob("dmis_*.sql.gz"))
        self.assertEqual(len(dumps), 2)
        self.assertTrue((self.data / "offsite-staging/upload/database.sql.gz").exists())

    def test_unwritable_status_dir_only_warns(self):
        result = self.run_backup(DMIS_OFFSITE_STATUS_DIR=str(self.tmp / "missing" / "dir"))
        self.assertEqual(result.returncode, 0)
        self.assertIn("WARNING: 無法更新異地備份狀態檔", result.stdout)


@unittest.skipIf(sys.platform == "win32", "正式腳本使用 GNU stat")
class OffsiteMaintenanceScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        write_executable(self.bin / "restic", FAKE_RESTIC)
        self.repository = self.tmp / "maint-repository"
        self.repository.write_text(f"rest:http://dmis-prod:{REST_SECRET}@nas.example.invalid:8001/dmis-prod/\n")
        self.repository.chmod(0o600)
        self.password = self.tmp / "maint-password"
        self.password.write_text(KEY_SECRET)
        self.password.chmod(0o600)
        self.restic_log = self.tmp / "restic.log"

    def run_maintenance(self, *args, **changes):
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.tmp),
            "FAKE_RESTIC_LOG": str(self.restic_log),
            "FAKE_RESTIC_ENV": str(self.tmp / "restic.env"),
            "DMIS_OFFSITE_MAINT_REPOSITORY_FILE": str(self.repository),
            "DMIS_OFFSITE_MAINT_PASSWORD_FILE": str(self.password),
            "DMIS_OFFSITE_REPOSITORY_FILE": str(self.tmp / "production-repository"),
        }
        env.update(changes)
        return subprocess.run(["bash", str(SCRIPTS / "offsite_backup_maintenance.sh"), *args], env=env,
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)

    def test_default_is_dry_run_with_retention_policy(self):
        result = self.run_maintenance()
        self.assertEqual(result.returncode, 0, result.stdout)
        args = self.restic_log.read_text()
        self.assertIn("forget --dry-run --tag dmis-next --host dmis-next --group-by host,tags "
                      "--keep-hourly 48 --keep-daily 14 --keep-weekly 8 --keep-monthly 12", args)
        self.assertNotIn("--prune", args)

    def test_apply_prunes_and_checks(self):
        result = self.run_maintenance("--apply")
        self.assertEqual(result.returncode, 0, result.stdout)
        args = self.restic_log.read_text()
        self.assertIn("forget --prune", args)
        self.assertIn("check --read-data-subset=5%", args)
        self.assertNotIn(REST_SECRET, args + result.stdout + result.stderr)
        self.assertNotIn(KEY_SECRET, args + result.stdout + result.stderr)

    def test_requires_explicit_maintenance_repository(self):
        result = self.run_maintenance(DMIS_OFFSITE_MAINT_REPOSITORY_FILE="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("未設定維護用倉庫位址", result.stdout)
        self.assertFalse(self.restic_log.exists())

    def test_refuses_production_repository_file(self):
        result = self.run_maintenance(DMIS_OFFSITE_REPOSITORY_FILE=str(self.repository))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("維護不能用正式主機的倉庫位址檔", result.stdout)
        self.assertFalse(self.restic_log.exists())

    def test_failure_masks_credentials(self):
        result = self.run_maintenance("--apply", FAKE_RESTIC_MODE="fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("***@nas.example.invalid", result.stdout)
        self.assertNotIn(REST_SECRET, result.stdout + result.stderr)

    def test_unknown_argument_is_rejected(self):
        self.assertEqual(self.run_maintenance("--force").returncode, 2)


@unittest.skipIf(sys.platform == "win32", "正式腳本使用 Linux")
class OffsiteSetupAndInstallTests(unittest.TestCase):
    def run_script(self, name, *args, **env):
        full_env = {"PATH": os.environ["PATH"], "HOME": tempfile.gettempdir(), **env}
        return subprocess.run(["bash", str(SCRIPTS / name), *args], env=full_env, capture_output=True,
                              text=True, timeout=30, stdin=subprocess.DEVNULL)

    def test_setup_rejects_unknown_command(self):
        self.assertEqual(self.run_script("offsite_backup_setup.sh", "wipe").returncode, 2)

    def test_connect_rejects_credentials_or_paths_in_url(self):
        for url in ("", "http://user:pass@nas:8000", "http://nas:8000/dmis-prod/", "ftp://nas:8000"):
            with self.subTest(url=url):
                result = self.run_script("offsite_backup_setup.sh", "connect",
                                         DMIS_OFFSITE_REST_URL=url, DMIS_OFFSITE_REST_USER="dmis-prod")
                self.assertEqual(result.returncode, 2)
                self.assertIn("DMIS_OFFSITE_REST_URL 格式", result.stdout)

    def test_connect_rejects_bad_user(self):
        result = self.run_script("offsite_backup_setup.sh", "connect",
                                 DMIS_OFFSITE_REST_URL="http://nas:8000", DMIS_OFFSITE_REST_USER="a b")
        self.assertEqual(result.returncode, 2)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "以 root 執行時無法測試拒絕非 root")
    def test_setup_and_installer_require_root(self):
        result = self.run_script("offsite_backup_setup.sh", "init")
        self.assertEqual(result.returncode, 1)
        self.assertIn("請使用 sudo 執行", result.stderr)
        result = self.run_script("install_django_offsite_backup_timer.sh")
        self.assertEqual(result.returncode, 1)
        self.assertIn("請使用 sudo 執行", result.stderr)


class OffsiteUnitTemplateTests(unittest.TestCase):
    SYSTEMD = ROOT / "deployment" / "systemd"

    def read(self, name):
        return (self.SYSTEMD / name).read_text(encoding="utf-8")

    def test_hourly_timer_and_monthly_drill(self):
        self.assertIn("OnCalendar=*-*-* *:15:00", self.read("dmis-next-offsite-backup.timer"))
        self.assertIn("Persistent=true", self.read("dmis-next-offsite-backup.timer"))
        self.assertIn("OnCalendar=*-*-01 06:30:00", self.read("dmis-next-offsite-restore-drill.timer"))

    def test_services_use_project_placeholder_and_no_secrets(self):
        for name in ("dmis-next-offsite-backup.service", "dmis-next-offsite-restore-drill.service"):
            with self.subTest(name=name):
                text = self.read(name)
                self.assertIn("ExecStart=", text)
                self.assertIn("@PROJECT_DIR@/scripts/", text)
                self.assertNotIn("/home/", text)
                self.assertNotRegex(text.lower(), r"password=|restic_password|repository=")

    def test_rest_server_is_append_only_private_and_tailnet_bound(self):
        compose = (ROOT / "deployment/offsite/qnap-rest-server.compose.yml").read_text(encoding="utf-8")
        self.assertIn("--append-only", compose)
        self.assertIn("--private-repos", compose)
        self.assertIn("--max-size", compose)
        self.assertIn('"QNAP_TAILSCALE_IP:8000:8000"', compose)
        self.assertRegex(compose, r"image: restic/rest-server:\d+\.\d+\.\d+")
        maintenance = (ROOT / "deployment/offsite/qnap-rest-server-maintenance.compose.yml").read_text(encoding="utf-8")
        self.assertNotIn("--append-only", maintenance.split("services:")[1])
        self.assertIn(".htpasswd-maintenance", maintenance)
        self.assertIn('restart: "no"', maintenance)

    def test_scripts_do_not_pass_secrets_on_command_line(self):
        for name in ("offsite_backup.sh", "offsite_backup_maintenance.sh", "offsite_backup_setup.sh",
                     "offsite_restore_drill.py"):
            with self.subTest(name=name):
                text = (SCRIPTS / name).read_text(encoding="utf-8")
                self.assertNotRegex(text, r"--password[ =]|RESTIC_PASSWORD=|export RESTIC_")
                self.assertNotIn("set -x", text)


if __name__ == "__main__":
    unittest.main()
