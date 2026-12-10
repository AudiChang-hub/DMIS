"""T-406：每小時異地備份、備份主機自動維護、設定與安裝腳本的行為（以假的 restic 與假的本機備份腳本執行）。"""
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
CONFIG_SECRET = "config-secret-T406"

FAKE_RESTIC = textwrap.dedent("""\
    #!/usr/bin/env bash
    # 假 restic：記錄參數與 RESTIC_* 環境變數，依 FAKE_RESTIC_MODE 決定成敗。
    printf '%s\\n' "$*" >>"$FAKE_RESTIC_LOG"
    env | grep '^RESTIC_' >>"$FAKE_RESTIC_ENV" || true
    if [[ " $* " == *" snapshots "* ]]; then
        # 讀備份主機的維護紀錄快照。
        if [[ "${FAKE_SNAPSHOTS_MODE:-ok}" == "fail" ]]; then exit 1; fi
        printf '%s\\n' "${FAKE_MAINT_JSON:-[]}"
        exit 0
    fi
    if [[ -n "${FAKE_LEAK_PATH:-}" ]]; then
        echo "error: open ${FAKE_LEAK_PATH}: permission denied" >&2
    fi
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
        # 設定包：.env（0644）、.env.django（0600）、secrets/（0700，內含 0600 權杖）。
        self.project = self.tmp / "project"
        (self.project / "secrets").mkdir(parents=True)
        (self.project / ".env").write_text("DATA_PATH=/srv/example\n")
        (self.project / ".env").chmod(0o644)
        (self.project / ".env.django").write_text(f"SECRET_KEY={CONFIG_SECRET}\n")
        (self.project / ".env.django").chmod(0o600)
        (self.project / "secrets").chmod(0o700)
        (self.project / "secrets" / "tunnel.token").write_text(CONFIG_SECRET)
        (self.project / "secrets" / "tunnel.token").chmod(0o600)
        self.config_paths = [self.project / ".env", self.project / ".env.django", self.project / "secrets"]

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
            "DMIS_OFFSITE_CONFIG_PATHS": ":".join(str(path) for path in self.config_paths),
            "DMIS_OFFSITE_CONFIG_OPTIONAL_PATHS": str(self.data / "deployed-sha"),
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

    # ---- 設定包 ----

    def test_config_bundle_is_uploaded_with_permission_manifest(self):
        result = self.run_backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = self.restic_log.read_text()
        for path in self.config_paths:
            self.assertIn(str(path), args)
        self.assertIn("upload/config-manifest.tsv", args)
        manifest = self.data / "offsite-staging/upload/config-manifest.tsv"
        self.assertEqual(oct(manifest.stat().st_mode & 0o777), "0o600")
        rows = {line.split("\t")[4]: line.split("\t")[0] for line in manifest.read_text().splitlines()}
        self.assertEqual(rows[str(self.project / ".env.django")], "600")
        self.assertEqual(rows[str(self.project / ".env")], "644")
        self.assertEqual(rows[str(self.project / "secrets")], "700")
        self.assertEqual(rows[str(self.project / "secrets" / "tunnel.token")], "600")
        # 備份不改動原檔權限。
        self.assertEqual(oct((self.project / ".env.django").stat().st_mode & 0o777), "0o600")
        # log 與狀態檔不出現設定包的路徑或內容。
        logged = result.stdout + result.stderr + self.status.read_text()
        self.assertNotIn(str(self.project), logged)
        self.assertNotIn(CONFIG_SECRET, logged)
        self.assertIn("設定包 3 項", result.stdout)

    def test_optional_config_is_included_only_when_present(self):
        self.assertEqual(self.run_backup().returncode, 0)
        self.assertNotIn("deployed-sha", self.restic_log.read_text())
        (self.data / "deployed-sha").write_text("abc123\n")
        self.assertEqual(self.run_backup().returncode, 0)
        self.assertIn(str(self.data / "deployed-sha"), self.restic_log.read_text())

    def test_missing_required_config_fails_without_printing_path(self):
        (self.project / ".env.django").unlink()
        result = self.run_backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("找不到設定包 DMIS_OFFSITE_CONFIG_PATHS 第 2 項", result.stdout)
        self.assertNotIn(str(self.project), result.stdout + result.stderr)
        self.assertEqual(self.read_status()["failed_stage"], "config")
        self.assertFalse(self.restic_log.exists())

    def test_relative_or_unsafe_config_path_is_rejected(self):
        for value in ("relative/.env", "/tmp/with space", "/tmp/../etc/shadow"):
            with self.subTest(value=value):
                result = self.run_backup(DMIS_OFFSITE_CONFIG_PATHS=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("不是允許的絕對路徑", result.stdout)
                self.assertNotIn(value, result.stdout)

    def test_restic_error_mentioning_config_path_is_masked(self):
        leaked = str(self.project / "secrets" / "tunnel.token")
        result = self.run_backup(FAKE_RESTIC_MODE="fail", FAKE_LEAK_PATH=leaked)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("open <設定包>: permission denied", result.stdout)
        self.assertNotIn(str(self.project), result.stdout + result.stderr)

    # ---- 備份主機維護紀錄 ----

    def maintenance_json(self, *, hours_ago=2, failed=False):
        from datetime import datetime, timedelta, timezone
        when = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
        tags = ["dmis-maintenance"] + (["failed"] if failed else [])
        return json.dumps([{"id": "cd" * 32, "time": when, "tags": tags}])

    def test_maintenance_record_is_read_from_snapshot(self):
        result = self.run_backup(FAKE_MAINT_JSON=self.maintenance_json())
        self.assertEqual(result.returncode, 0, result.stdout)
        status = self.read_status()
        self.assertEqual(status["maintenance_status"], "success")
        self.assertRegex(status["maintenance_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
        self.assertIn("snapshots --json --host dmis-nas-maintenance --tag dmis-maintenance latest",
                      self.restic_log.read_text())
        self.assertIn("--retry-lock 15m", self.restic_log.read_text())

    def test_failed_or_missing_maintenance_is_recorded(self):
        result = self.run_backup(FAKE_MAINT_JSON=self.maintenance_json(failed=True))
        self.assertEqual(result.returncode, 0)
        self.assertIn("QNAP 最近一次自動清理失敗", result.stdout)
        self.assertEqual(self.read_status()["maintenance_status"], "failed")
        self.status.unlink()
        result = self.run_backup(FAKE_MAINT_JSON="[]")
        self.assertIn("還沒有 QNAP 維護紀錄", result.stdout)
        status = self.read_status()
        self.assertIsNone(status["maintenance_at"])
        self.assertIsNone(status["maintenance_status"])

    def test_unreadable_maintenance_record_keeps_previous_value(self):
        self.assertEqual(self.run_backup(FAKE_MAINT_JSON=self.maintenance_json()).returncode, 0)
        previous = self.read_status()["maintenance_at"]
        for changes in ({"FAKE_SNAPSHOTS_MODE": "fail"}, {"FAKE_MAINT_JSON": "not json"}):
            with self.subTest(changes=changes):
                result = self.run_backup(**changes)
                self.assertEqual(result.returncode, 0)
                self.assertIn("WARNING", result.stdout)
                self.assertEqual(self.read_status()["maintenance_at"], previous)
        # 備份失敗時也保留維護紀錄。
        self.assertNotEqual(self.run_backup(FAKE_RESTIC_MODE="fail").returncode, 0)
        self.assertEqual(self.read_status()["maintenance_at"], previous)


FAKE_NAS_RESTIC = textwrap.dedent("""\
    #!/usr/bin/env bash
    # 假 restic（備份主機維護容器用）：記錄參數；FAKE_FAIL_ON 指定的子指令失敗。
    printf '%s\\n' "$*" >>"$FAKE_RESTIC_LOG"
    for word in "$@"; do
        if [[ -n "${FAKE_FAIL_ON:-}" && "$word" == "$FAKE_FAIL_ON" ]]; then
            echo "Fatal: $FAKE_FAIL_ON failed" >&2
            exit 1
        fi
    done
    exit 0
    """)


@unittest.skipIf(sys.platform == "win32", "NAS 維護腳本在 Linux 容器（BusyBox sh）執行")
class NasMaintenanceScriptTests(unittest.TestCase):
    SCRIPT = ROOT / "deployment" / "offsite" / "nas_maintenance.sh"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repository = self.tmp / "data" / "dmis-prod"
        self.repository.mkdir(parents=True)
        (self.repository / "config").write_text("encrypted")
        self.maint = self.tmp / "maint"
        self.maint.mkdir()
        self.key = self.maint / "maintenance-key"
        self.key.write_text(KEY_SECRET)
        self.key.chmod(0o600)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        write_executable(self.bin / "restic", FAKE_NAS_RESTIC)
        write_executable(self.bin / "crond", "#!/bin/sh\necho \"crond $*\"\n")
        self.restic_log = self.tmp / "restic.log"

    def run_nas(self, *args, timeout=60, **changes):
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.tmp),
            "DMIS_NAS_REPOSITORY": str(self.repository),
            "DMIS_NAS_MAINT_DIR": str(self.maint),
            "DMIS_NAS_CRONTAB_DIR": str(self.tmp / "crontabs"),
            "FAKE_RESTIC_LOG": str(self.restic_log),
            "RESTIC_PASSWORD": "leaked-from-caller",
        }
        env.update(changes)
        return subprocess.run(["sh", str(self.SCRIPT), *args], env=env, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)

    def result(self):
        return json.loads((self.maint / "last-maintenance.json").read_text())

    def test_run_prunes_with_policy_checks_and_records_success(self):
        result = self.run_nas("run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log = self.restic_log.read_text()
        self.assertIn(f"--repo {self.repository} --password-file {self.key}", log)
        self.assertIn("forget --retry-lock 30m --prune --tag dmis-next --host dmis-next --group-by host,tags "
                      "--keep-hourly 48 --keep-daily 14 --keep-weekly 8 --keep-monthly 12", log)
        self.assertIn("forget --retry-lock 30m --tag dmis-maintenance --host dmis-nas-maintenance --keep-last 6", log)
        self.assertIn("check --retry-lock 30m --read-data-subset=5%", log)
        self.assertIn(f"backup --retry-lock 30m --host dmis-nas-maintenance --tag dmis-maintenance "
                      f"{self.maint / 'last-maintenance.json'}", log)
        self.assertNotIn("--tag failed", log)
        record = self.result()
        self.assertEqual(record["status"], "success")
        self.assertIsNone(record["failed_step"])
        self.assertIsInstance(record["repository_bytes"], int)
        self.assertNotIn(KEY_SECRET, result.stdout + result.stderr + log)

    def test_failed_check_is_recorded_as_failed_snapshot(self):
        result = self.run_nas("run", FAKE_FAIL_ON="check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("自動清理失敗（步驟：check）", result.stdout)
        self.assertEqual((self.result()["status"], self.result()["failed_step"]), ("failed", "check"))
        self.assertIn("--tag dmis-maintenance --tag failed", self.restic_log.read_text())

    def test_failed_forget_skips_check(self):
        result = self.run_nas("run", FAKE_FAIL_ON="--prune")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.result()["failed_step"], "forget")
        self.assertNotIn("check --retry-lock", self.restic_log.read_text())

    def test_key_file_problems_stop_before_restic(self):
        self.key.chmod(0o644)
        result = self.run_nas("run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("權限太寬", result.stdout)
        self.key.unlink()
        result = self.run_nas("run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("請先執行 enroll", result.stdout)
        self.assertFalse(self.restic_log.exists())

    def test_missing_repository_is_reported(self):
        (self.repository / "config").unlink()
        result = self.run_nas("run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("找不到倉庫", result.stdout)

    def test_enroll_requires_terminal(self):
        self.key.unlink()
        result = self.run_nas("enroll")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("由使用者本人輸入救援密碼", result.stdout)
        self.assertFalse(self.key.exists())

    def test_daemon_installs_monthly_schedule(self):
        result = self.run_nas("daemon")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        crontab = (self.tmp / "crontabs" / "root").read_text()
        self.assertTrue(crontab.startswith("30 3 1 * * /bin/sh "))
        self.assertIn("nas_maintenance.sh run", crontab)
        self.assertIn("crond -f -l 8", result.stdout)
        result = self.run_nas("daemon", DMIS_NAS_SCHEDULE="30 3 1 * *; rm -rf /")
        self.assertNotEqual(result.returncode, 0)

    def test_daemon_waits_for_enroll_instead_of_crashing(self):
        self.key.unlink()
        with self.assertRaises(subprocess.TimeoutExpired) as raised:
            self.run_nas("daemon", timeout=2, DMIS_NAS_WAIT_SECONDS="1")
        self.assertIn("等待設定", raised.exception.stdout.decode() if isinstance(raised.exception.stdout, bytes)
                      else (raised.exception.stdout or ""))

    def test_revoke_key_validates_id(self):
        self.assertNotEqual(self.run_nas("revoke-key", "abc;rm").returncode, 0)
        self.assertNotEqual(self.run_nas("revoke-key").returncode, 0)
        result = self.run_nas("revoke-key", "0a1b2c3d")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("key remove 0a1b2c3d", self.restic_log.read_text())

    def test_unknown_command(self):
        self.assertEqual(self.run_nas("prune-everything").returncode, 2)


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

    def test_restore_latest_requires_safe_absolute_target(self):
        for target in ("", "relative", "/", "/srv/../etc", "/srv/a b"):
            with self.subTest(target=target):
                result = self.run_script("offsite_backup_setup.sh", "restore-latest", target)
                self.assertEqual(result.returncode, 2)

    def test_interactive_steps_read_passwords_only_from_terminal(self):
        text = (SCRIPTS / "offsite_backup_setup.sh").read_text(encoding="utf-8")
        # 密碼一律經過 read_secret（/dev/tty、關閉回顯）；restic 自己的密碼提示也接在終端機上。
        self.assertNotRegex(text, r"\bread -r -s -p\b")
        self.assertEqual(text.count("read_secret "), 5)
        self.assertIn("2>/dev/tty </dev/tty | redact", text)
        # 救援密碼只寫到終端機，畫面與捲動紀錄都會清掉。
        self.assertIn("\\033[3J", text)
        self.assertIn("} >/dev/tty", text)


@unittest.skipIf(sys.platform == "win32", "需要 Linux 虛擬終端機（pty）")
class HiddenInputOverPseudoTerminalTests(unittest.TestCase):
    """ssh -t 連進正式主機時，遠端拿到的是虛擬終端機（pty）；這裡用 pty 模擬，確認輸入的密碼不會回顯。"""

    SECRET = "Typed-Secret-T406"

    def run_in_pty(self, snippet):
        import pty
        import select
        import time
        common = SCRIPTS / "offsite_common.sh"
        pid, master = pty.fork()
        if pid == 0:  # 子行程：pty 是它的控制終端機，/dev/tty 就是這個 pty
            os.execvp("bash", ["bash", "-c", f"source '{common}'; {snippet}"])
        output = b""
        deadline = time.time() + 10
        sent = False
        try:
            while time.time() < deadline:
                ready, _, _ = select.select([master], [], [], 0.2)
                if ready:
                    try:
                        chunk = os.read(master, 1024)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output += chunk
                if not sent and "請輸入".encode() in output:
                    os.write(master, (self.SECRET + "\n").encode())
                    sent = True
        finally:
            os.close(master)
            _, status = os.waitpid(pid, 0)
        return output.decode("utf-8", "replace"), os.waitstatus_to_exitcode(status)

    def test_read_secret_does_not_echo_over_pty(self):
        output, code = self.run_in_pty('read_secret "請輸入密碼：" value; echo "length=${#value}"')
        self.assertEqual(code, 0, output)
        self.assertIn("請輸入密碼：", output)
        self.assertIn(f"length={len(self.SECRET)}", output)
        self.assertNotIn(self.SECRET, output)

    def test_control_plain_read_would_echo(self):
        # 對照組：不用 read_secret 時，同樣的 pty 會把輸入回顯出來，證明上面的測試有效。
        output, code = self.run_in_pty('printf "請輸入：" >/dev/tty; read -r value </dev/tty; echo done')
        self.assertEqual(code, 0, output)
        self.assertIn(self.SECRET, output)

    def test_has_tty_is_false_without_terminal(self):
        result = subprocess.run(["bash", "-c", f"source '{SCRIPTS / 'offsite_common.sh'}'; has_tty"],
                                stdin=subprocess.DEVNULL, capture_output=True, start_new_session=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)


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
        compose = (ROOT / "deployment/offsite/backup-host-rest-server.compose.yml").read_text(encoding="utf-8")
        self.assertIn("--append-only", compose)
        self.assertIn("--private-repos", compose)
        self.assertIn("--max-size", compose)
        self.assertIn('"${BACKUP_HOST_TAILSCALE_IP:?', compose)
        self.assertIn('}:8000:8000"', compose)
        self.assertRegex(compose, r"image: restic/rest-server:\d+\.\d+\.\d+")
        # 清理由備份主機本機的維護容器執行：不接網路、直接讀本機倉庫，不再有不加 append-only 的第二個 rest-server。
        maintenance = (ROOT / "deployment/offsite/backup-host-maintenance.compose.yml").read_text(encoding="utf-8")
        self.assertIn("network_mode: none", maintenance)
        self.assertIn("nas_maintenance.sh", maintenance)
        self.assertRegex(maintenance, r"image: restic/restic:\d+\.\d+\.\d+")
        self.assertFalse((ROOT / "deployment/offsite/qnap-rest-server-maintenance.compose.yml").exists())
        # 兩個容器都掛加密碟上的資料夾，維護資料夾不掛進 rest-server。
        self.assertIn("/srv/dmis-backup/repo:/data", compose)
        self.assertNotIn("/srv/dmis-backup/maint", compose)
        self.assertIn("/srv/dmis-backup/maint:/maint", maintenance)

    def test_scripts_do_not_pass_secrets_on_command_line(self):
        for path in (SCRIPTS / "offsite_backup.sh", SCRIPTS / "offsite_backup_setup.sh",
                     SCRIPTS / "offsite_restore_drill.py", ROOT / "deployment/offsite/nas_maintenance.sh"):
            with self.subTest(name=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"--password[ =]|RESTIC_PASSWORD=|export RESTIC_")
                self.assertNotIn("set -x", text)


if __name__ == "__main__":
    unittest.main()
