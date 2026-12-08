"""僅提供管理者頁面使用的還原演練摘要，不傳回原始紀錄。"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.conf import settings


def restore_drill_status():
    fallback = {"label": "尚無有效演練紀錄", "success": False}
    path = settings.RESTORE_DRILL_STATUS_PATH
    if not path:
        return fallback
    try:
        with Path(path).open(encoding="utf-8") as stream:
            raw = json.loads(stream.read(8192))
        when = datetime.fromisoformat(raw["checked_at"])
        age = datetime.now(timezone.utc) - when
        status = raw["status"]
        labels = {"success": "隔離還原演練通過", "failed": "還原演練失敗，請管理者檢查", "running": "還原演練進行中"}
        if status not in labels or age < timedelta(0):
            return fallback
        stale = age > (timedelta(hours=1) if status == "running" else timedelta(days=8))
        result = {"label": "演練紀錄逾期，請檢查排程" if stale else labels[status],
                  "success": status == "success" and not stale, "checked_at": when}
        if status == "success":
            for key in ("tables", "rows", "media_files", "duration_seconds"):
                value = raw[key]
                if type(value) is not int or value < 0:
                    return fallback
                result[key] = value
        return result
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return fallback


BACKUP_STATUS_FILENAME = "backup-latest.json"
BACKUP_STALE_AFTER = timedelta(hours=36)


def backup_status():
    """最近一次每日備份完成時間（T-398）。

    狀態檔由 scripts/backup_django_data.sh 在備份成功後寫在演練狀態同一目錄（容器內唯讀掛載），
    只含時間，不含路徑或檔名。未設定狀態路徑（本機、測試）時傳回 None；讀不到或格式不對視為沒有紀錄。
    """
    path = settings.RESTORE_DRILL_STATUS_PATH
    if not path:
        return None
    try:
        with Path(path).with_name(BACKUP_STATUS_FILENAME).open(encoding="utf-8") as stream:
            raw = json.loads(stream.read(1024))
        when = datetime.fromisoformat(raw["backup_at"])
        if when.tzinfo is None:
            raise ValueError("缺少時區")
        return {"backup_at": when, "stale": datetime.now(timezone.utc) - when > BACKUP_STALE_AFTER}
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return {"backup_at": None, "stale": True}


OFFSITE_BACKUP_STATUS_FILENAME = "offsite-backup-latest.json"
OFFSITE_BACKUP_STALE_AFTER = timedelta(hours=2)
OFFSITE_DRILL_STATUS_FILENAME = "offsite-drill-latest.json"
OFFSITE_DRILL_STALE_AFTER = timedelta(days=40)


def _aware(value):
    when = datetime.fromisoformat(value)
    if when.tzinfo is None:
        raise ValueError("缺少時區")
    return when


def _read_offsite(filename):
    """讀異地備份（T-406）狀態檔；檔案不存在代表還沒啟用異地備份，傳回 None。"""
    path = settings.RESTORE_DRILL_STATUS_PATH
    if not path:
        return None
    try:
        with Path(path).with_name(filename).open(encoding="utf-8") as stream:
            raw = json.loads(stream.read(2048))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def offsite_backup_status():
    """每小時異地備份（scripts/offsite_backup.sh 寫的狀態檔）。

    傳回 None（未啟用）或 {"problem": None／"failed"／"stale"／"invalid", "backup_at": 最近一次成功時間}。
    """
    raw = _read_offsite(OFFSITE_BACKUP_STATUS_FILENAME)
    if raw is None:
        return None
    try:
        status = raw["status"]
        backup_at = None if raw.get("backup_at") is None else _aware(raw["backup_at"])
        if status not in ("success", "failed"):
            raise ValueError("未知狀態")
    except (KeyError, ValueError, TypeError, OverflowError):
        return {"problem": "invalid", "backup_at": None, **_NO_MAINTENANCE_INFO}
    maintenance = _maintenance_info(raw)
    if status == "failed":
        return {"problem": "failed", "backup_at": backup_at, **maintenance}
    if backup_at is None or datetime.now(timezone.utc) - backup_at > OFFSITE_BACKUP_STALE_AFTER:
        return {"problem": "stale", "backup_at": backup_at, **maintenance}
    return {"problem": None, "backup_at": backup_at, **maintenance}


OFFSITE_MAINTENANCE_STALE_AFTER = timedelta(days=40)
_NO_MAINTENANCE_INFO = {"maintenance_problem": None, "maintenance_at": None}


def _maintenance_info(raw):
    """QNAP 每月自動清理（T-406）：正式主機每小時從異地倉庫讀到的維護紀錄。

    舊格式沒有這兩個欄位時不判斷；有欄位時，失敗、找不到紀錄或超過 40 天都算問題。
    """
    if "maintenance_status" not in raw and "maintenance_at" not in raw:
        return dict(_NO_MAINTENANCE_INFO)
    try:
        status = raw.get("maintenance_status")
        when = None if raw.get("maintenance_at") is None else _aware(raw["maintenance_at"])
        if status not in (None, "success", "failed"):
            raise ValueError("未知狀態")
    except (ValueError, TypeError, OverflowError):
        return {"maintenance_problem": "invalid", "maintenance_at": None}
    if status == "failed":
        problem = "failed"
    elif when is None:
        problem = "missing"
    elif datetime.now(timezone.utc) - when > OFFSITE_MAINTENANCE_STALE_AFTER:
        problem = "stale"
    else:
        problem = None
    return {"maintenance_problem": problem, "maintenance_at": when}


def offsite_drill_status():
    """每月異地還原演練（scripts/offsite_restore_drill.py）；格式同上，進行中不算問題。"""
    raw = _read_offsite(OFFSITE_DRILL_STATUS_FILENAME)
    if raw is None:
        return None
    try:
        status = raw["status"]
        checked_at = _aware(raw["checked_at"])
        if status not in ("success", "failed", "running"):
            raise ValueError("未知狀態")
    except (KeyError, ValueError, TypeError, OverflowError):
        return {"problem": "invalid", "checked_at": None}
    if status == "failed":
        return {"problem": "failed", "checked_at": checked_at}
    age = datetime.now(timezone.utc) - checked_at
    if age > (timedelta(hours=1) if status == "running" else OFFSITE_DRILL_STALE_AFTER):
        return {"problem": "stale", "checked_at": checked_at}
    return {"problem": None, "checked_at": checked_at}
