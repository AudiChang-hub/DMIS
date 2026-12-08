#!/usr/bin/env bash
# T-406：異地倉庫的過期清理（forget＋prune）與完整性檢查。
#
# 正式主機連的 rest-server 是 --append-only，刪不掉任何快照，所以清理不能在每小時備份裡做。
# 這支腳本要連到「有刪除權限」的位址：QNAP 上平常關閉、只在維護時啟動的第二個 rest-server
# （不加 --append-only，另一組維護帳密，Tailscale ACL 只允許管理裝置連線）。詳見安裝說明。
#
# 預設只預覽（forget --dry-run）；加 --apply 才真的刪除並 prune。
# 不讀正式主機的 secret 預設路徑：維護用的倉庫位址檔必須明確指定。
# 沒有指定 DMIS_OFFSITE_MAINT_PASSWORD_FILE 時，restic 會在終端機上請使用者自己輸入救援密碼（不顯示）。
set -Eeuo pipefail
umask 077

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/offsite_common.sh
source "$SCRIPT_DIR/offsite_common.sh"

MAINT_REPOSITORY_FILE=${DMIS_OFFSITE_MAINT_REPOSITORY_FILE:-}
MAINT_PASSWORD_FILE=${DMIS_OFFSITE_MAINT_PASSWORD_FILE:-}
PRODUCTION_REPOSITORY_FILE=${DMIS_OFFSITE_REPOSITORY_FILE:-/etc/dmis-next/offsite/repository}
RESTIC_BIN=${DMIS_OFFSITE_RESTIC:-restic}
HOST_LABEL=${DMIS_OFFSITE_HOST_LABEL:-dmis-next}
TAG=${DMIS_OFFSITE_TAG:-dmis-next}
# 保留：每小時 48 份、每日 14、每週 8、每月 12（T-406 提案第五節）。
KEEP_HOURLY=${DMIS_OFFSITE_KEEP_HOURLY:-48}
KEEP_DAILY=${DMIS_OFFSITE_KEEP_DAILY:-14}
KEEP_WEEKLY=${DMIS_OFFSITE_KEEP_WEEKLY:-8}
KEEP_MONTHLY=${DMIS_OFFSITE_KEEP_MONTHLY:-12}

apply=0
case "${1:-}" in
    "") ;;
    --apply) apply=1 ;;
    *)
        log "ERROR: 不認得的參數：$1（只接受 --apply）"
        exit 2
        ;;
esac

clear_restic_env

check_secret_file "$MAINT_REPOSITORY_FILE" "維護用倉庫位址（DMIS_OFFSITE_MAINT_REPOSITORY_FILE）"
if [[ -e "$PRODUCTION_REPOSITORY_FILE" && "$MAINT_REPOSITORY_FILE" -ef "$PRODUCTION_REPOSITORY_FILE" ]]; then
    log "ERROR: 維護不能用正式主機的倉庫位址檔；正式主機連的是 append-only 服務，請改用維護服務的位址檔"
    exit 1
fi
password_args=()
if [[ -n "$MAINT_PASSWORD_FILE" ]]; then
    check_secret_file "$MAINT_PASSWORD_FILE" "維護用 restic 密碼"
    password_args=(--password-file "$MAINT_PASSWORD_FILE")
fi
for pair in "$KEEP_HOURLY:每小時保留份數" "$KEEP_DAILY:每日保留份數" "$KEEP_WEEKLY:每週保留份數" "$KEEP_MONTHLY:每月保留份數"; do
    require_number "${pair%%:*}" "${pair#*:}"
done
require_label "$HOST_LABEL" "快照主機標籤（DMIS_OFFSITE_HOST_LABEL）"
require_label "$TAG" "快照標籤（DMIS_OFFSITE_TAG）"
command -v "$RESTIC_BIN" >/dev/null || {
    log "ERROR: 找不到 restic"
    exit 1
}

run_restic() {
    if ((${#password_args[@]})); then
        "$RESTIC_BIN" --repository-file "$MAINT_REPOSITORY_FILE" "${password_args[@]}" "$@" </dev/null 2>&1 | redact
    else
        # 要在終端機輸入密碼：restic 的提示寫在 stderr、沒有換行，經過 sed 會看不到，所以 stderr 直接給終端機；
        # stdout 仍遮掉網址帳密。這是使用者自己的終端機，不進 journal。
        "$RESTIC_BIN" --repository-file "$MAINT_REPOSITORY_FILE" "$@" | redact
    fi
}

policy=(--tag "$TAG" --host "$HOST_LABEL" --group-by host,tags
    --keep-hourly "$KEEP_HOURLY" --keep-daily "$KEEP_DAILY"
    --keep-weekly "$KEEP_WEEKLY" --keep-monthly "$KEEP_MONTHLY")

if [[ $apply -eq 0 ]]; then
    log "預覽模式：列出會被清掉的快照，不刪除任何資料（確認後加 --apply 執行）"
    run_restic forget --dry-run "${policy[@]}"
    exit 0
fi

log "依保留策略清除過期快照並回收空間"
run_restic forget --prune "${policy[@]}"
log "檢查倉庫完整性（隨機讀回 5% 資料）"
run_restic check --read-data-subset=5%
log "維護完成"
