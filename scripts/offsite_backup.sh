#!/usr/bin/env bash
# T-406：每小時把資料庫 dump 與媒體用 restic 加密送到 QNAP 上的 rest-server（--append-only）。
#
# - dump 與媒體鏡像沿用 backup_django_data.sh 產生（只做每日備份、不清理），但寫在獨立的暫存區，
#   不動本機每日備份資料夾與首頁「最近一次備份」時間。
# - 本機只新增快照，不執行 forget／prune：rest-server 是 append-only，主機被入侵也刪不掉 NAS 上的舊備份。
#   過期清理改由另一把有刪除權限的維護憑證執行（scripts/offsite_backup_maintenance.sh）。
# - 結果寫到 restore-drills/offsite-backup-latest.json（0644，web 容器已唯讀掛載），
#   superuser 首頁據此提示「異地備份失敗或超過 2 小時沒更新」。失敗時 exit code 非 0，systemd 也會標成 failed。
set -Eeuo pipefail
umask 077

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/offsite_common.sh
source "$SCRIPT_DIR/offsite_common.sh"

PROJECT_DIR=${DMIS_NEXT_PROJECT_DIR:-$(dirname "$SCRIPT_DIR")}
DATA_ROOT=${DMIS_DATA_ROOT:-/srv/dmis-data/dmis-next}
STATUS_DIR=${DMIS_OFFSITE_STATUS_DIR:-${DATA_ROOT}/restore-drills}
STAGING_DIR=${DMIS_OFFSITE_STAGING_DIR:-${DATA_ROOT}/offsite-staging}
BACKUP_SCRIPT=${DMIS_OFFSITE_BACKUP_SCRIPT:-${PROJECT_DIR}/scripts/backup_django_data.sh}
SECRET_DIR=${DMIS_OFFSITE_SECRET_DIR:-/etc/dmis-next/offsite}
REPOSITORY_FILE=${DMIS_OFFSITE_REPOSITORY_FILE:-${SECRET_DIR}/repository}
PASSWORD_FILE=${DMIS_OFFSITE_PASSWORD_FILE:-${SECRET_DIR}/password}
LOCK_FILE=${DMIS_OFFSITE_LOCK_FILE:-${DATA_ROOT}/.offsite-backup.lock}
CACHE_DIR=${DMIS_OFFSITE_CACHE_DIR:-${STAGING_DIR}/restic-cache}
RESTIC_BIN=${DMIS_OFFSITE_RESTIC:-restic}
# 正式主機的上傳頻寬也供 Cloudflare Tunnel 使用，預設限速 3000 KiB/s。
LIMIT_UPLOAD=${DMIS_OFFSITE_LIMIT_UPLOAD_KIB:-3000}
HOST_LABEL=${DMIS_OFFSITE_HOST_LABEL:-dmis-next}
TAG=${DMIS_OFFSITE_TAG:-dmis-next}
KEEP_LOCAL_DUMPS=${DMIS_OFFSITE_KEEP_LOCAL_DUMPS:-3}
STATUS_FILE="$STATUS_DIR/offsite-backup-latest.json"

clear_restic_env

stage=config
finished=0

# 狀態檔只含狀態、時間與失敗階段，不含路徑、倉庫位址或任何 secret。
publish_status() {
    local status=$1 now last_success="null" failed_stage="null" temporary
    now=$(date --iso-8601=seconds)
    if [[ "$status" == "success" ]]; then
        last_success="\"$now\""
    else
        failed_stage="\"$stage\""
        if [[ -r "$STATUS_FILE" ]]; then
            local previous
            previous=$(sed -nE 's/.*"backup_at": *"([^"]+)".*/\1/p' "$STATUS_FILE" | head -n 1 || true)
            [[ -n "$previous" ]] && last_success="\"$previous\""
        fi
    fi
    temporary="${STATUS_FILE}.tmp"
    if ! {
        printf '{"status": "%s", "checked_at": "%s", "backup_at": %s, "failed_stage": %s}\n' \
            "$status" "$now" "$last_success" "$failed_stage" >"$temporary" &&
            chmod 0644 "$temporary" &&
            mv -f "$temporary" "$STATUS_FILE"
    }; then
        rm -f "$temporary" || true
        log "WARNING: 無法更新異地備份狀態檔 $STATUS_FILE"
    fi
}

on_exit() {
    local code=$?
    if [[ $code -ne 0 && $finished -eq 0 ]]; then
        log "ERROR: 異地備份失敗（階段：$stage），請管理者檢查：journalctl -u dmis-next-offsite-backup.service"
        publish_status failed
    fi
    exit "$code"
}

run_restic() {
    "$RESTIC_BIN" --repository-file "$REPOSITORY_FILE" --password-file "$PASSWORD_FILE" \
        --cache-dir "$CACHE_DIR" "$@" </dev/null 2>&1 | redact
}

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    log "已有異地備份程序執行中，本輪略過"
    exit 0
fi
trap on_exit EXIT

check_secret_file "$REPOSITORY_FILE" "restic 倉庫位址（含 rest-server 帳密）"
check_secret_file "$PASSWORD_FILE" "restic 金鑰"
require_number "$LIMIT_UPLOAD" "上傳限速（DMIS_OFFSITE_LIMIT_UPLOAD_KIB）"
require_number "$KEEP_LOCAL_DUMPS" "本機暫存 dump 份數（DMIS_OFFSITE_KEEP_LOCAL_DUMPS）"
require_label "$HOST_LABEL" "快照主機標籤（DMIS_OFFSITE_HOST_LABEL）"
require_label "$TAG" "快照標籤（DMIS_OFFSITE_TAG）"
((KEEP_LOCAL_DUMPS >= 1)) || {
    log "ERROR: 本機暫存 dump 至少保留 1 份"
    exit 1
}
[[ -f "$BACKUP_SCRIPT" ]] || {
    log "ERROR: 找不到備份腳本：$BACKUP_SCRIPT"
    exit 1
}
command -v "$RESTIC_BIN" >/dev/null || {
    log "ERROR: 找不到 restic，請先安裝（Ubuntu：apt install restic）"
    exit 1
}

stage=dump
local_root="$STAGING_DIR/local"
upload_dir="$STAGING_DIR/upload"
mkdir -p "$local_root" "$upload_dir" "$STAGING_DIR/status" "$CACHE_DIR"
started=$(date +%s)
log "產生資料庫 dump 與媒體鏡像（backup_django_data.sh，只做每日備份）"
DMIS_NEXT_PROJECT_DIR="$PROJECT_DIR" \
    DMIS_DATA_ROOT="$DATA_ROOT" \
    DMIS_BACKUP_ROOT="$local_root" \
    DMIS_BACKUP_STATUS_DIR="$STAGING_DIR/status" \
    DMIS_BACKUP_DAILY_ONLY=1 \
    DMIS_BACKUP_SKIP_PRUNE=1 \
    bash "$BACKUP_SCRIPT"

daily_dir="$local_root/postgres/daily"
latest_dump=$(find "$daily_dir" -maxdepth 1 -type f -name 'dmis_*.sql.gz' -newermt "@$((started - 1))" \
    -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -n 1 | cut -d' ' -f2- || true)
if [[ -z "$latest_dump" ]]; then
    # 備份腳本與每日備份／還原演練共用鎖；對方執行中時它會略過，下一小時再試。
    # 不寫失敗狀態：連續略過超過 2 小時，首頁一樣會提示沒更新。
    log "本機備份程序執行中，本輪沒有新的 dump，略過異地備份"
    finished=1
    exit 0
fi
[[ -d "$local_root/media-current" ]] || {
    log "ERROR: 找不到媒體鏡像：$local_root/media-current"
    exit 1
}
# 固定上傳路徑，restic 才能找到上一份快照做增量。
ln -f "$latest_dump" "$upload_dir/database.sql.gz"

stage=upload
log "上傳加密快照到異地倉庫（限速 ${LIMIT_UPLOAD} KiB/s）"
run_restic backup --tag "$TAG" --host "$HOST_LABEL" --limit-upload "$LIMIT_UPLOAD" \
    "$upload_dir/database.sql.gz" "$local_root/media-current"

stage=cleanup
# 只清本腳本暫存區裡較舊的 dump，不碰本機每日備份資料夾。
find "$daily_dir" -maxdepth 1 -type f -name 'dmis_*.sql.gz' -printf '%T@ %p\n' |
    sort -rn | tail -n +"$((KEEP_LOCAL_DUMPS + 1))" | cut -d' ' -f2- |
    while IFS= read -r old; do
        rm -f -- "$old"
    done

finished=1
publish_status success
log "異地備份完成"
