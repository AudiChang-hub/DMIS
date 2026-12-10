"""T-406：Ubuntu 備份主機的設定檔、等待 Tailscale 位址的腳本與 setup_backup_host.sh。"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HOST_DIR = ROOT / "deployment" / "offsite" / "backup-host"
SETUP = HOST_DIR / "setup_backup_host.sh"
WAIT = HOST_DIR / "wait-for-tailscale-ip.sh"
# 文件專用的測試網段（RFC 5737），不是任何真實網路。
TEST_NET = "192.0.2.0/24"


def read(name):
    return (HOST_DIR / name).read_text(encoding="utf-8")


def directives(text, comment="#"):
    """設定檔去掉註解與空行後的指令。"""
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith(comment)]


class BackupHostConfigTests(unittest.TestCase):
    def test_sshd_allows_only_keys_and_no_root(self):
        lines = directives(read("10-dmis-sshd.conf"))
        for expected in ("PasswordAuthentication no", "KbdInteractiveAuthentication no",
                         "PermitRootLogin no", "AuthenticationMethods publickey", "PubkeyAuthentication yes",
                         "PermitEmptyPasswords no"):
            self.assertIn(expected, lines)
        # 不能有另一行把同一個設定打開。
        self.assertFalse([line for line in lines if re.match(r"(PasswordAuthentication|PermitRootLogin) (yes|prohibit-password|without-password)", line)])

    def test_unattended_reboot_is_fixed_outside_backup_and_cleanup_windows(self):
        lines = directives(read("52dmis-unattended-reboot"), comment="//")
        self.assertIn('Unattended-Upgrade::Automatic-Reboot "true";', lines)
        times = [re.search(r'"(\d{2}):(\d{2})"', line) for line in lines if "Automatic-Reboot-Time" in line]
        self.assertEqual(len(times), 1)
        hour, minute = int(times[0][1]), int(times[0][2])
        self.assertEqual((hour, minute), (4, 40))
        # 每小時 :15 起（含 2 分鐘隨機延遲與上傳）的備份、每月 1 日 03:30 的清理都要避開。
        self.assertFalse(10 <= minute <= 25)
        self.assertNotEqual(hour, 3)

    def test_docker_waits_for_encrypted_disk_and_tailscale(self):
        lines = directives(read("docker-wait.conf"))
        self.assertIn("RequiresMountsFor=/srv/dmis-backup", lines)
        self.assertIn("After=tailscaled.service", lines)
        self.assertIn("ExecStartPre=/usr/local/libexec/dmis-wait-tailscale-ip", lines)
        self.assertEqual(lines[0], "[Unit]")

    def test_setup_installs_each_file_to_its_system_location(self):
        text = SETUP.read_text(encoding="utf-8")
        for source, target in (
            ("wait-for-tailscale-ip.sh", "/usr/local/libexec/dmis-wait-tailscale-ip"),
            ("docker-wait.conf", "/etc/systemd/system/docker.service.d/10-dmis-wait.conf"),
            ("52dmis-unattended-reboot", "/etc/apt/apt.conf.d/52dmis-unattended-reboot"),
            ("10-dmis-sshd.conf", "/etc/ssh/sshd_config.d/10-dmis.conf"),
        ):
            self.assertRegex(text, re.escape(source) + r'" ' + re.escape(target))

    def test_no_private_addresses_in_backup_host_files(self):
        for path in list(HOST_DIR.iterdir()) + [ROOT / "deployment/offsite/backup-host-rest-server.compose.yml",
                                               ROOT / "deployment/offsite/backup-host-maintenance.compose.yml"]:
            with self.subTest(name=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"\b(10|172\.(1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3}\b")
                # Tailscale 網段寫法 100.64.0.0/10 是公開的範圍，不是任何一台主機；其他 100.x 位址都不行。
                self.assertNotRegex(text.replace("100.64.0.0/10", ""), r"\b100\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")


def write_executable(path, content):
    path.write_text(content, encoding="utf-8", newline="\n")
    path.chmod(0o755)


@unittest.skipIf(sys.platform == "win32", "備份主機腳本在 Linux 執行")
class WaitForTailscaleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_wait(self, ip_output, timeout="1"):
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        write_executable(bin_dir / "ip", "#!/bin/sh\nprintf '%s\\n' \"$FAKE_IP_OUTPUT\"\n")
        env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_IP_OUTPUT": ip_output,
               "DMIS_TAILSCALE_WAIT_SECONDS": timeout, "DMIS_TAILSCALE_WAIT_INTERVAL": "1"}
        return subprocess.run(["bash", str(WAIT)], env=env, capture_output=True, text=True, timeout=30)

    def test_returns_once_tailscale_address_is_present(self):
        result = self.run_wait("5: tailscale0    inet 100.101.2.3/32 scope global tailscale0")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_times_out_without_tailscale_address(self):
        for output in ("", "5: tailscale0    inet 192.0.2.10/24 scope global",
                       "5: tailscale0    inet 100.200.1.1/32 scope global"):  # 100.200 不在 100.64.0.0/10
            with self.subTest(output=output):
                result = self.run_wait(output)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Docker 不啟動", result.stderr)

    def test_rejects_bad_timeout(self):
        self.assertEqual(self.run_wait("", timeout="soon").returncode, 2)


@unittest.skipIf(sys.platform == "win32", "備份主機腳本在 Linux 執行")
class SetupBackupHostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.backup_root = self.tmp / "srv" / "dmis-backup"
        self.install_dir = self.tmp / "opt" / "dmis-backup"

    def run_setup(self, *args, **changes):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp),
               "DMIS_BACKUP_HOST_ROOT": str(self.backup_root), "DMIS_BACKUP_HOST_INSTALL_DIR": str(self.install_dir)}
        env.update(changes)
        return subprocess.run(["bash", str(SETUP), *args], env=env, capture_output=True, text=True,
                              timeout=60, stdin=subprocess.DEVNULL)

    def test_requires_ssh_source_network(self):
        result = self.run_setup("--dry-run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("DMIS_BACKUP_SSH_FROM", result.stdout)

    def test_rejects_invalid_networks(self):
        for value in ("any", "300.1.1.0/24", "192.0.2.0/33", "192.0.2.0", f"{TEST_NET};reboot"):
            with self.subTest(value=value):
                result = self.run_setup("--dry-run", DMIS_BACKUP_SSH_FROM=value)
                self.assertEqual(result.returncode, 2)

    def test_rejects_unknown_argument(self):
        self.assertEqual(self.run_setup("--force", DMIS_BACKUP_SSH_FROM=TEST_NET).returncode, 2)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "以 root 執行時無法測試拒絕非 root")
    def test_real_run_requires_root(self):
        result = self.run_setup(DMIS_BACKUP_SSH_FROM=TEST_NET)
        self.assertEqual(result.returncode, 1)
        self.assertIn("請使用 sudo 執行", result.stderr)

    def test_dry_run_lists_every_step_without_changing_anything(self):
        result = self.run_setup("--dry-run", DMIS_BACKUP_SSH_FROM=f"{TEST_NET},198.51.100.0/24")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = result.stdout
        for expected in (
            "DRY-RUN: apt-get install -y docker.io docker-compose-v2",
            "/etc/systemd/system/docker.service.d/10-dmis-wait.conf",
            "/usr/local/libexec/dmis-wait-tailscale-ip",
            "/etc/apt/apt.conf.d/52dmis-unattended-reboot",
            "/etc/ssh/sshd_config.d/10-dmis.conf",
            "DRY-RUN: sshd -t",
            "DRY-RUN: ufw default deny incoming",
            f"DRY-RUN: ufw allow from {TEST_NET} to any port 22 proto tcp",
            "DRY-RUN: ufw allow from 198.51.100.0/24 to any port 22 proto tcp",
            "DRY-RUN: systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target",
            f"DRY-RUN: install -d -m 0700 {self.backup_root}/repo {self.backup_root}/maint",
            "nas_maintenance.sh",
            "DRY-RUN: chattr +i",
            "BACKUP_HOST_TAILSCALE_IP=",
            "up -d",
        ):
            self.assertIn(expected, out)
        # SSH 設定要在 ufw 之前檢查語法；套用只允許金鑰前會先檢查 authorized_keys（dry-run 只提醒）。
        self.assertLess(out.index("DRY-RUN: sshd -t"), out.index("DRY-RUN: systemctl reload ssh"))
        self.assertIn("authorized_keys", out)
        self.assertFalse(self.backup_root.exists())
        self.assertFalse(self.install_dir.exists())


if __name__ == "__main__":
    unittest.main()
