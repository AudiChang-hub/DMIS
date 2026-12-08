#!/usr/bin/env python3
"""T-406：從 QNAP 異地倉庫取回最新 restic 快照，在隔離容器還原並檢查；不寫入正式資料庫。

隔離還原與 Django 檢查沿用 restore_drill.py（restore_and_smoke、cleanup_isolation）。
結果寫到 restore-drills/offsite-drill-latest.json，格式比照每週演練的 latest.json。
restic 的輸出一律不寫進 log 或狀態檔；secret 只以 --repository-file／--password-file 的路徑傳遞。
"""
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent))
import restore_drill  # noqa: E402

STATUS_NAME = "offsite-drill-latest.json"
LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")


class ConfigError(Exception):
    pass


def check_secret_file(path, label):
    """一般檔案、非空、屬於執行者、群組與其他人無權限；只看屬性不讀內容。"""
    if not path:
        raise ConfigError(f"未設定{label}檔案路徑")
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ConfigError(f"找不到{label}檔案：{path}")
    info = path.stat()
    if info.st_size == 0:
        raise ConfigError(f"{label}檔案是空的：{path}")
    if info.st_uid != os.geteuid():
        raise ConfigError(f"{label}檔案的擁有者不是執行帳號：{path}")
    if info.st_mode & 0o077:
        raise ConfigError(f"{label}檔案權限太寬，群組與其他人不可讀：{path}")
    return path


def load_config(environ):
    secret_dir = environ.get("DMIS_OFFSITE_SECRET_DIR", "/etc/dmis-next/offsite")
    config = {
        "data": Path(environ.get("DMIS_DATA_ROOT", "/srv/dmis-data/dmis-next")),
        "restic": environ.get("DMIS_OFFSITE_RESTIC", "restic"),
        "repository_file": environ.get("DMIS_OFFSITE_REPOSITORY_FILE", secret_dir + "/repository"),
        "password_file": environ.get("DMIS_OFFSITE_PASSWORD_FILE", secret_dir + "/password"),
        "host": environ.get("DMIS_OFFSITE_HOST_LABEL", "dmis-next"),
        "tag": environ.get("DMIS_OFFSITE_TAG", "dmis-next"),
        "max_age_hours": environ.get("DMIS_OFFSITE_DRILL_MAX_AGE_HOURS", "3"),
        # 不讓呼叫端的 RESTIC_* 環境變數（例如 RESTIC_PASSWORD）蓋過檔案設定。
        "env": {key: value for key, value in environ.items() if not key.startswith("RESTIC_")},
    }
    config["status_dir"] = Path(environ.get("DMIS_OFFSITE_STATUS_DIR", str(config["data"] / "restore-drills")))
    return config


def validate(config):
    check_secret_file(config["repository_file"], "restic 倉庫位址")
    check_secret_file(config["password_file"], "restic 金鑰")
    for key in ("host", "tag"):
        if not LABEL_PATTERN.match(config[key]):
            raise ConfigError(f"{key} 只能用英數字、點、底線、減號")
    if not config["max_age_hours"].isdigit() or int(config["max_age_hours"]) < 1:
        raise ConfigError("DMIS_OFFSITE_DRILL_MAX_AGE_HOURS 必須是正整數")


def restic(config, *args, capture=False):
    """執行 restic；secret 只以檔案路徑傳遞，輸出不記錄。"""
    command = [config["restic"], "--repository-file", str(config["repository_file"]),
               "--password-file", str(config["password_file"]), *args]
    return subprocess.run(command, check=True, timeout=1800, env=config["env"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, text=capture)


def parse_restic_time(value):
    """restic 時間有奈秒和 Z；Python 只吃到微秒。"""
    value = value.replace("Z", "+00:00")
    value = re.sub(r"(\.\d{6})\d+", r"\1", value)
    when = datetime.fromisoformat(value)
    if when.tzinfo is None:
        raise ValueError("快照時間缺少時區")
    return when


def latest_snapshot(config):
    output = restic(config, "snapshots", "--json", "--host", config["host"], "--tag", config["tag"],
                    "latest", capture=True).stdout
    snapshots = json.loads(output)
    if not isinstance(snapshots, list) or not snapshots:
        raise ValueError("異地倉庫沒有快照")
    snapshot = max(snapshots, key=lambda item: parse_restic_time(item["time"]))
    if not re.fullmatch(r"[0-9a-f]{8,64}", snapshot.get("id", "")):
        raise ValueError("快照編號格式不正確")
    return snapshot["id"], parse_restic_time(snapshot["time"])


def verify_config(manifest, restored_root):
    """核對還原出來的設定包：每一項都在，權限、uid、gid 與備份當下相同（權限沒有變寬）。

    傳回核對的項目數；不一致時丟出不含路徑的錯誤（設定包路徑本身不寫進狀態檔或 log）。
    """
    count = 0
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        mode, uid, gid, kind, original = line.split("\t", 4)
        if not original.startswith("/") or "/../" in original:
            raise ValueError("設定包權限清單格式不正確")
        restored = restored_root / original.lstrip("/")
        if not os.path.lexists(restored):
            raise ValueError("設定包有項目沒有還原")
        info = restored.lstat()
        if kind != "l" and (stat.S_IMODE(info.st_mode) != int(mode, 8)
                            or info.st_uid != int(uid) or info.st_gid != int(gid)):
            raise ValueError("設定包權限與備份當下不一致")
        count += 1
    if count == 0:
        raise ValueError("設定包權限清單是空的")
    return count


def single(paths, kind):
    paths = list(paths)
    if len(paths) != 1:
        raise ValueError(f"快照裡應該剛好有一份{kind}，實際 {len(paths)} 份")
    return paths[0]


def main(environ=None):
    environ = os.environ if environ is None else environ
    os.umask(0o077)
    config = load_config(environ)
    status_dir = config["status_dir"]
    status_dir.mkdir(parents=True, exist_ok=True)
    # 與每週本機演練共用鎖，避免兩個演練同時佔用記憶體。
    lock = (status_dir / ".lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0
    started = time.monotonic()
    result = {"status": "running", "checked_at": datetime.now(timezone.utc).isoformat()}

    def publish():
        target = status_dir / STATUS_NAME
        temporary = status_dir / (STATUS_NAME + ".tmp")
        temporary.write_text(json.dumps(result), encoding="utf-8")
        temporary.chmod(0o644)
        temporary.replace(target)

    def interrupted(signum, frame):
        raise RuntimeError("演練中斷")

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    publish()
    token = "dmis-drill-" + uuid.uuid4().hex[:12]
    network, database, app = token, token + "-db", token + "-app"
    work = Path(tempfile.mkdtemp(prefix="dmis-drill-", dir=status_dir))
    stage = "config"
    try:
        validate(config)
        stage = "snapshot"
        snapshot_id, snapshot_at = latest_snapshot(config)
        result["backup_at"] = snapshot_at.astimezone(timezone.utc).isoformat()
        if datetime.now(timezone.utc) - snapshot_at > timedelta(hours=int(config["max_age_hours"])):
            raise ValueError("最新異地快照超過允許時間")
        stage = "restore"
        # --verify：還原後逐檔比對快照裡記錄的內容雜湊。
        restic(config, "restore", snapshot_id, "--target", str(work / "offsite"), "--verify")
        stage = "media"
        dump = single((work / "offsite").glob("**/upload/database.sql.gz"), "資料庫 dump")
        media = single((path for path in (work / "offsite").glob("**/media-current") if path.is_dir()), "媒體資料夾")
        media_files = len(restore_drill.file_hashes(media))
        stage = "config"
        manifest = single((work / "offsite").glob("**/upload/config-manifest.tsv"), "設定包權限清單")
        config_entries = verify_config(manifest, work / "offsite")

        def mark(name):
            nonlocal stage
            stage = name

        expected = restore_drill.restore_and_smoke(dump, work, network, database, app, mark)
        result.update(status="success", tables=len(expected), rows=sum(expected.values()),
                      media_files=media_files, config_entries=config_entries)
    except Exception:
        result.update(status="failed", failed_stage=stage)
    finally:
        if not restore_drill.cleanup_isolation(app, database, network, work, status_dir):
            result.update(status="failed", failed_stage="cleanup")
        result.update(duration_seconds=round(time.monotonic() - started),
                      checked_at=datetime.now(timezone.utc).isoformat())
        history = status_dir / ("offsite-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
                                + "-" + token + ".json")
        history.write_text(json.dumps(result), encoding="utf-8")
        publish()
    return 0 if result["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
