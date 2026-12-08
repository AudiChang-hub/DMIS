#!/usr/bin/env bash
# T-406：安裝每小時異地備份與每月異地還原演練的 systemd timer。
# 先確認 restic 已安裝、secret 檔已由 offsite_backup_setup.sh 建好，否則不啟用排程。
set -Eeuo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/offsite_common.sh
source "$SCRIPT_DIR/offsite_common.sh"

PROJECT_DIR=${DMIS_NEXT_PROJECT_DIR:-$(dirname "$SCRIPT_DIR")}
SYSTEMD_DIR=/etc/systemd/system
SECRET_DIR=${DMIS_OFFSITE_SECRET_DIR:-/etc/dmis-next/offsite}
REPOSITORY_FILE=${DMIS_OFFSITE_REPOSITORY_FILE:-${SECRET_DIR}/repository}
PASSWORD_FILE=${DMIS_OFFSITE_PASSWORD_FILE:-${SECRET_DIR}/password}

if [[ ${EUID} -ne 0 ]]; then
    echo "ERROR: 請使用 sudo 執行。" >&2
    exit 1
fi
if [[ ! "$PROJECT_DIR" =~ ^/[A-Za-z0-9._/-]+$ ]]; then
    echo "ERROR: 專案路徑只能包含英數字、點、底線、減號與斜線：$PROJECT_DIR" >&2
    exit 1
fi
command -v restic >/dev/null || {
    echo "ERROR: 找不到 restic，請先安裝（apt install restic）。" >&2
    exit 1
}
check_secret_file "$REPOSITORY_FILE" "restic 倉庫位址（先執行 offsite_backup_setup.sh connect）"
check_secret_file "$PASSWORD_FILE" "restic 金鑰（先執行 offsite_backup_setup.sh init）"

for unit in dmis-next-offsite-backup.service dmis-next-offsite-backup.timer \
    dmis-next-offsite-restore-drill.service dmis-next-offsite-restore-drill.timer; do
    sed "s|@PROJECT_DIR@|$PROJECT_DIR|g" "$PROJECT_DIR/deployment/systemd/$unit" >"$SYSTEMD_DIR/$unit.tmp"
    chmod 0644 "$SYSTEMD_DIR/$unit.tmp"
    mv -f "$SYSTEMD_DIR/$unit.tmp" "$SYSTEMD_DIR/$unit"
done
systemctl daemon-reload
systemctl enable --now dmis-next-offsite-backup.timer dmis-next-offsite-restore-drill.timer
systemctl status dmis-next-offsite-backup.timer dmis-next-offsite-restore-drill.timer --no-pager
