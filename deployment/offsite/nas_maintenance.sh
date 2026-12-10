#!/bin/sh
# T-406：Ubuntu 備份主機上的異地倉庫自動維護（在 restic 容器裡執行，POSIX sh／BusyBox）。
# 原本為 QNAP 寫的，容器內容與主機系統無關，所以原樣沿用（檔名保留）。
#
# 直接讀寫備份主機本機的倉庫資料夾（不經過 rest-server、容器不接網路），用備份主機專用的維護金鑰：
#   run          依保留策略 forget --prune，再 check --read-data-subset。結果另存一份「維護紀錄快照」
#                （host=dmis-nas-maintenance、tag=dmis-maintenance，失敗時多一個 failed 標籤），
#                正式主機每小時備份時只讀這份紀錄，就知道最後清理時間與成敗；備份主機不寫正式主機任何檔案。
#   daemon       容器常駐：寫入 crontab，每月自動執行 run（預設每月 1 日 03:30），再交給 crond。
#   enroll       第一次設定：產生維護金鑰（只存在備份主機的維護資料夾），由使用者在容器終端機輸入救援密碼授權加入，
#                接著馬上跑一次 run。
#   list-keys    列出倉庫的所有金鑰（只有編號、建立時間、使用者／主機標記，沒有密碼）。
#   revoke-key   作廢一把金鑰（例如換新主機後的舊主機金鑰）。正式主機連的服務是 append-only，只能在這裡作廢。
#
# 正式主機仍然只能新增、不能刪除：清理只在備份主機本機執行。
set -eu
umask 077

REPOSITORY=${DMIS_NAS_REPOSITORY:-/data/dmis-prod}
MAINT_DIR=${DMIS_NAS_MAINT_DIR:-/maint}
KEY_FILE=${DMIS_NAS_KEY_FILE:-$MAINT_DIR/maintenance-key}
RESULT_FILE=${DMIS_NAS_RESULT_FILE:-$MAINT_DIR/last-maintenance.json}
CACHE_DIR=${DMIS_NAS_CACHE_DIR:-$MAINT_DIR/cache}
CRONTAB_DIR=${DMIS_NAS_CRONTAB_DIR:-/etc/crontabs}
RESTIC=${DMIS_NAS_RESTIC:-restic}
SCHEDULE=${DMIS_NAS_SCHEDULE:-30 3 1 * *}
HOST_LABEL=${DMIS_OFFSITE_HOST_LABEL:-dmis-next}
TAG=${DMIS_OFFSITE_TAG:-dmis-next}
MAINT_HOST=${DMIS_OFFSITE_MAINT_HOST_LABEL:-dmis-nas-maintenance}
MAINT_TAG=${DMIS_OFFSITE_MAINT_TAG:-dmis-maintenance}
# 保留：每小時 48 份、每日 14、每週 8、每月 12（T-406 提案第五節）；維護紀錄快照保留最近 6 份。
KEEP_HOURLY=${DMIS_OFFSITE_KEEP_HOURLY:-48}
KEEP_DAILY=${DMIS_OFFSITE_KEEP_DAILY:-14}
KEEP_WEEKLY=${DMIS_OFFSITE_KEEP_WEEKLY:-8}
KEEP_MONTHLY=${DMIS_OFFSITE_KEEP_MONTHLY:-12}
KEEP_RECORDS=${DMIS_NAS_KEEP_RECORDS:-6}
CHECK_SUBSET=${DMIS_NAS_CHECK_SUBSET:-5%}
RETRY_LOCK=${DMIS_NAS_RETRY_LOCK:-30m}

unset RESTIC_PASSWORD RESTIC_PASSWORD_COMMAND RESTIC_PASSWORD_FILE RESTIC_REPOSITORY RESTIC_REPOSITORY_FILE

log() {
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

die() {
    log "ERROR: $*"
    exit 1
}

check_key_file() {
    [ -n "$KEY_FILE" ] || die "未設定維護金鑰檔路徑"
    if [ -L "$KEY_FILE" ] || [ ! -f "$KEY_FILE" ]; then
        die "找不到維護金鑰檔：$KEY_FILE（請先執行 enroll）"
    fi
    [ -s "$KEY_FILE" ] || die "維護金鑰檔是空的：$KEY_FILE"
    [ "$(stat -c %u "$KEY_FILE")" = "$(id -u)" ] || die "維護金鑰檔的擁有者不是執行帳號：$KEY_FILE"
    mode=$(stat -c %a "$KEY_FILE")
    case "$mode" in
        *00) ;;
        *) die "維護金鑰檔權限太寬（$mode），群組與其他人不可讀：$KEY_FILE（chmod 600）" ;;
    esac
}

check_repository() {
    [ -f "$REPOSITORY/config" ] || die "找不到倉庫：$REPOSITORY（確認共用資料夾已掛載到 /data）"
}

check_numbers() {
    for value in "$KEEP_HOURLY" "$KEEP_DAILY" "$KEEP_WEEKLY" "$KEEP_MONTHLY" "$KEEP_RECORDS"; do
        case "$value" in
            '' | *[!0-9]*) die "保留份數必須是正整數：$value" ;;
        esac
    done
}

restic_key() {
    "$RESTIC" --repo "$REPOSITORY" --password-file "$KEY_FILE" --cache-dir "$CACHE_DIR" "$@" </dev/null
}

write_result() {
    # $1=success|failed $2=失敗步驟 $3=倉庫大小（bytes，取不到為 null）
    printf '{"status": "%s", "finished_at": "%s", "failed_step": %s, "repository_bytes": %s}\n' \
        "$1" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$2" "$3" >"$RESULT_FILE.tmp"
    mv -f "$RESULT_FILE.tmp" "$RESULT_FILE"
}

# 把結果存成維護紀錄快照，正式主機只讀得到這份紀錄；這一步失敗也只記在容器 log。
record_snapshot() {
    if [ "$1" = "failed" ]; then
        set -- --tag "$MAINT_TAG" --tag failed
    else
        set -- --tag "$MAINT_TAG"
    fi
    if ! restic_key backup --retry-lock "$RETRY_LOCK" --host "$MAINT_HOST" "$@" "$RESULT_FILE"; then
        log "ERROR: 無法寫入維護紀錄快照；正式主機端會在 40 天後顯示清理逾期"
        return 1
    fi
}

run_maintenance() {
    check_key_file
    check_repository
    check_numbers
    mkdir -p "$CACHE_DIR"
    step=forget
    log "依保留策略清除過期快照並回收空間"
    if restic_key forget --retry-lock "$RETRY_LOCK" --prune --tag "$TAG" --host "$HOST_LABEL" --group-by host,tags \
        --keep-hourly "$KEEP_HOURLY" --keep-daily "$KEEP_DAILY" \
        --keep-weekly "$KEEP_WEEKLY" --keep-monthly "$KEEP_MONTHLY"; then
        step=records
        if restic_key forget --retry-lock "$RETRY_LOCK" --tag "$MAINT_TAG" --host "$MAINT_HOST" \
            --keep-last "$KEEP_RECORDS"; then
            step=check
            log "檢查倉庫完整性（隨機讀回 $CHECK_SUBSET 資料）"
            if restic_key check --retry-lock "$RETRY_LOCK" --read-data-subset="$CHECK_SUBSET"; then
                step=""
            fi
        fi
    fi
    size=$(du -sk "$REPOSITORY" 2>/dev/null | cut -f1)
    case "$size" in
        '' | *[!0-9]*) bytes=null ;;
        *) bytes=$((size * 1024)) ;;
    esac
    if [ -n "$step" ]; then
        write_result failed "\"$step\"" "$bytes"
        record_snapshot failed || true
        die "自動清理失敗（步驟：$step）"
    fi
    write_result success null "$bytes"
    record_snapshot success
    log "自動清理完成，倉庫大小 ${bytes} bytes"
}

command_name=${1:-}
case "$command_name" in
    run)
        run_maintenance
        ;;
    daemon)
        # 還沒 enroll（或倉庫還沒建立）時不要讓容器反覆重啟，否則無法打開終端機設定：先等待。
        while [ ! -f "$KEY_FILE" ] || [ ! -f "$REPOSITORY/config" ]; do
            log "等待設定：請在這個容器的終端機執行 sh $0 enroll（倉庫要先由正式主機建立）"
            sleep "${DMIS_NAS_WAIT_SECONDS:-300}"
        done
        check_key_file
        check_repository
        printf '%s' "$SCHEDULE" | grep -Eq '^[0-9*/,-]+( [0-9*/,-]+){4}$' || die "排程格式不正確：$SCHEDULE"
        mkdir -p "$CRONTAB_DIR"
        printf '%s /bin/sh %s run >>%s/maintenance.log 2>&1\n' "$SCHEDULE" "$0" "$MAINT_DIR" >"$CRONTAB_DIR/root"
        log "已設定自動清理排程：$SCHEDULE（時區 ${TZ:-UTC}）"
        exec crond -f -l 8
        ;;
    enroll)
        [ -t 0 ] || die "這一步要在容器終端機上由使用者本人輸入救援密碼"
        [ ! -e "$KEY_FILE" ] || die "維護金鑰檔已存在：$KEY_FILE，不需要再設定"
        check_repository
        mkdir -p "$MAINT_DIR"
        temporary="$KEY_FILE.tmp"
        # 64 個十六進位字元（256 bits），只存檔、不顯示。
        head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' >"$temporary"
        chmod 600 "$temporary"
        log "請輸入「救援密碼」授權備份主機的維護金鑰（畫面不會顯示）"
        # 不帶 --password-file：restic 會從終端機讀救援密碼並關閉回顯。
        if ! "$RESTIC" --repo "$REPOSITORY" --cache-dir "$CACHE_DIR" key add \
            --user maintenance --host "$MAINT_HOST" --new-password-file "$temporary"; then
            rm -f "$temporary"
            die "加入維護金鑰失敗，沒有留下任何檔案"
        fi
        mv -f "$temporary" "$KEY_FILE"
        log "已加入備份主機的維護金鑰，先執行一次清理"
        run_maintenance
        ;;
    list-keys)
        check_key_file
        check_repository
        restic_key key list
        ;;
    revoke-key)
        key_id=${2:-}
        case "$key_id" in
            '' | *[!0-9a-f]*) die "請給要作廢的金鑰編號（list-keys 第一欄的英數字）" ;;
        esac
        check_key_file
        check_repository
        restic_key key remove "$key_id"
        log "已作廢金鑰 $key_id"
        ;;
    *)
        echo "用法：$0 run|daemon|enroll|list-keys|revoke-key <金鑰編號>" >&2
        exit 2
        ;;
esac
