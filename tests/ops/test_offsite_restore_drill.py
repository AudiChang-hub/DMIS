"""T-406：異地還原演練（offsite_restore_drill.py）與 restore_drill.py 共用段落的行為。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

if sys.platform != "win32":
    from scripts import offsite_restore_drill
    from scripts.restore_drill import cleanup_isolation

ROOT = Path(__file__).resolve().parents[2]
REST_SECRET = "rest-secret-T406"
KEY_SECRET = "restic-key-secret-T406"

FAKE_RESTIC = textwrap.dedent("""\
    #!/usr/bin/env python3
    import gzip, json, os, sys
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    args = sys.argv[1:]
    with open(os.environ["FAKE_RESTIC_LOG"], "a") as log:
        log.write(" ".join(args) + "\\n")
        log.write("ENV " + " ".join(sorted(k for k in os.environ if k.startswith("RESTIC_"))) + "\\n")
    mode = os.environ.get("FAKE_RESTIC_MODE", "ok")
    repository = Path(args[args.index("--repository-file") + 1]).read_text().strip()
    if "snapshots" in args:
        age = float(os.environ.get("FAKE_SNAPSHOT_AGE_HOURS", "0.5"))
        when = datetime.now(timezone.utc) - timedelta(hours=age)
        stamp = when.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
        snapshots = [] if mode == "empty" else [{"id": "ab" * 32, "short_id": "abababab", "time": stamp}]
        print(json.dumps(snapshots))
    elif "restore" in args:
        if mode == "restore-fail":
            print("Fatal: unable to open repository at " + repository, file=sys.stderr)
            sys.exit(1)
        target = Path(args[args.index("--target") + 1])
        staging = target / "srv/dmis-data/dmis-next/offsite-staging"
        (staging / "upload").mkdir(parents=True)
        with gzip.open(staging / "upload/database.sql.gz", "wt") as out:
            out.write("COPY public.sales_salesorder (id) FROM stdin;\\n1\\n2\\n\\\\.\\n")
        media = staging / "local/media-current/orders"
        media.mkdir(parents=True)
        (media / "a.jpg").write_bytes(b"photo")
        (media / "b.jpg").write_bytes(b"photo-2")
        # 設定包：照原本的絕對路徑還原，權限清單記錄備份當下的權限與擁有者。
        if mode != "no-manifest":
            uid, gid = os.getuid(), os.getgid()
            config = target / "home/app/project"
            (config / "secrets").mkdir(parents=True)
            (config / ".env.django").write_text("SECRET_KEY=x")
            (config / ".env.django").chmod(0o644 if mode == "widened" else 0o600)
            (config / "secrets").chmod(0o700)
            rows = [f"600\\t{uid}\\t{gid}\\tf\\t/home/app/project/.env.django",
                    f"700\\t{uid}\\t{gid}\\td\\t/home/app/project/secrets"]
            if mode == "config-missing":
                rows.append(f"600\\t{uid}\\t{gid}\\tf\\t/home/app/project/secrets/gone.json")
            (staging / "upload/config-manifest.tsv").write_text("\\n".join(rows) + "\\n")
    """)


@unittest.skipIf(sys.platform == "win32", "正式演練使用 Linux flock")
class OffsiteRestoreDrillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = self.tmp / "data"
        self.status_dir = self.data / "restore-drills"
        self.status_dir.mkdir(parents=True)
        secrets = self.tmp / "secrets"
        secrets.mkdir(mode=0o700)
        self.repository = secrets / "repository"
        self.password = secrets / "password"
        self.repository.write_text(f"rest:http://dmis-prod:{REST_SECRET}@nas.example.invalid:8000/dmis-prod/\n")
        self.password.write_text(KEY_SECRET)
        self.repository.chmod(0o600)
        self.password.chmod(0o600)
        self.restic = self.tmp / "restic"
        self.restic.write_text(FAKE_RESTIC, encoding="utf-8")
        self.restic.chmod(0o755)
        self.restic_log = self.tmp / "restic.log"

    def environ(self, **changes):
        env = dict(os.environ)
        env.update({
            "DMIS_DATA_ROOT": str(self.data),
            "DMIS_OFFSITE_SECRET_DIR": str(self.repository.parent),
            "DMIS_OFFSITE_RESTIC": str(self.restic),
            "FAKE_RESTIC_LOG": str(self.restic_log),
            "RESTIC_PASSWORD": "leaked-from-caller",
        })
        env.update(changes)
        return env

    def run_drill(self, smoke=None, **changes):
        calls = []

        def fake_smoke(dump, work, network, database, app, mark):
            calls.append(dump)
            mark("database")
            mark("application")
            if smoke:
                smoke()
            return {"sales_salesorder": 2}

        def fake_cleanup(app, database, network, work, status_dir):
            shutil.rmtree(work)
            return True

        env = self.environ(**changes)
        with mock.patch.object(offsite_restore_drill.restore_drill, "restore_and_smoke", fake_smoke), \
                mock.patch.object(offsite_restore_drill.restore_drill, "cleanup_isolation", fake_cleanup), \
                mock.patch("signal.signal"):
            code = offsite_restore_drill.main(env)
        status = json.loads((self.status_dir / offsite_restore_drill.STATUS_NAME).read_text(encoding="utf-8"))
        return code, status, calls

    def test_success_restores_latest_snapshot_and_reports_counts(self):
        code, status, calls = self.run_drill()
        self.assertEqual(code, 0, status)
        self.assertEqual(status["status"], "success")
        self.assertEqual((status["tables"], status["rows"], status["media_files"]), (1, 2, 2))
        self.assertIn("backup_at", status)
        self.assertTrue(calls[0].name == "database.sql.gz")
        log = self.restic_log.read_text()
        self.assertIn(f"--password-file {self.password}", log)
        self.assertIn("snapshots --json --host dmis-next --tag dmis-next latest", log)
        self.assertIn("restore " + "ab" * 32 + " --target", log)
        self.assertIn("--verify", log)
        self.assertNotIn("forget", log)
        # 呼叫端的 RESTIC_* 變數不傳給 restic。
        self.assertNotIn("RESTIC_PASSWORD", log)
        self.assertNotIn(KEY_SECRET, log)
        self.assertFalse(any(self.status_dir.glob("dmis-drill-*")), "暫存資料夾應已清除")
        self.assertEqual(oct((self.status_dir / offsite_restore_drill.STATUS_NAME).stat().st_mode & 0o777), "0o644")
        self.assertEqual(len(list(self.status_dir.glob("offsite-2*-dmis-drill-*.json"))), 1)

    def test_missing_secret_fails_at_config_stage(self):
        self.password.unlink()
        code, status, calls = self.run_drill()
        self.assertEqual(code, 1)
        self.assertEqual((status["status"], status["failed_stage"]), ("failed", "config"))
        self.assertFalse(self.restic_log.exists())
        self.assertEqual(calls, [])

    def test_group_readable_secret_fails_at_config_stage(self):
        self.repository.chmod(0o640)
        code, status, _ = self.run_drill()
        self.assertEqual((code, status["failed_stage"]), (1, "config"))

    def test_stale_or_missing_snapshot_fails(self):
        code, status, calls = self.run_drill(FAKE_SNAPSHOT_AGE_HOURS="5")
        self.assertEqual((code, status["failed_stage"]), (1, "snapshot"))
        self.assertEqual(calls, [])
        code, status, _ = self.run_drill(FAKE_RESTIC_MODE="empty")
        self.assertEqual((code, status["failed_stage"]), (1, "snapshot"))

    def test_restore_failure_is_reported(self):
        code, status, calls = self.run_drill(FAKE_RESTIC_MODE="restore-fail")
        self.assertEqual((code, status["failed_stage"]), (1, "restore"))
        self.assertEqual(calls, [])

    def test_database_check_failure_reports_its_stage(self):
        def broken():
            raise ValueError("還原資料筆數與備份不一致")

        code, status, _ = self.run_drill(smoke=broken)
        self.assertEqual((code, status["failed_stage"]), (1, "application"))

    def test_config_bundle_is_restored_with_same_permissions(self):
        code, status, _ = self.run_drill()
        self.assertEqual(code, 0, status)
        self.assertEqual(status["config_entries"], 2)
        # 狀態檔不帶設定包路徑。
        self.assertNotIn("/home/app/project", json.dumps(status))

    def test_widened_missing_or_absent_config_fails_at_config_stage(self):
        for mode in ("widened", "config-missing", "no-manifest"):
            with self.subTest(mode=mode):
                code, status, calls = self.run_drill(FAKE_RESTIC_MODE=mode)
                self.assertEqual((code, status["failed_stage"]), (1, "config"))
                self.assertEqual(calls, [])

    def test_command_line_run_does_not_print_secrets(self):
        # 假的 docker：清理時查不到容器與網路，結果與 CI 有沒有 docker 無關。
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "docker").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        (bin_dir / "docker").chmod(0o755)
        env = self.environ(FAKE_RESTIC_MODE="restore-fail", PATH=f"{bin_dir}:{os.environ['PATH']}")
        result = subprocess.run([sys.executable, str(ROOT / "scripts/offsite_restore_drill.py")], env=env,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 1)
        combined = result.stdout + result.stderr
        status_text = (self.status_dir / offsite_restore_drill.STATUS_NAME).read_text(encoding="utf-8")
        for secret in (REST_SECRET, KEY_SECRET):
            self.assertNotIn(secret, combined)
            self.assertNotIn(secret, status_text)
        self.assertEqual(json.loads(status_text)["failed_stage"], "restore")


@unittest.skipIf(sys.platform == "win32", "正式演練使用 Linux flock")
class CleanupIsolationTests(unittest.TestCase):
    def test_refuses_to_delete_outside_status_dir(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            status_dir = root / "restore-drills"
            status_dir.mkdir()
            outside = root / "dmis-drill-outside"
            outside.mkdir()
            ok = cleanup_isolation("missing-app", "missing-db", "missing-net", outside, status_dir)
            self.assertFalse(ok)
            self.assertTrue(outside.exists())


if __name__ == "__main__":
    unittest.main()
