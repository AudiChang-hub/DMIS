#!/usr/bin/env bash
# T-406：正式主機第一次接上 QNAP 異地倉庫時用的設定步驟（一次性，要 sudo）。
#
#   connect       由使用者本人執行：輸入在 QNAP 上設定的 rest-server 密碼（畫面不顯示），
#                 寫成 root 專用的倉庫位址檔。需要 DMIS_OFFSITE_REST_URL、DMIS_OFFSITE_REST_USER。
#   init          可由 PM 代做：產生本機專用的 restic 金鑰（不顯示、只存 root 專用檔），並初始化倉庫。
#   recovery-key  由使用者本人執行：產生救援密碼，只顯示在使用者自己的螢幕上，
#                 確認抄好後加進倉庫。救援密碼不存在正式主機上（密碼管理器＋紙本＋救援隨身碟）。
#
# 任何 secret 都不放在指令列參數或環境變數，也不寫進 log。
set -Eeuo pipefail
umask 077

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/offsite_common.sh
source "$SCRIPT_DIR/offsite_common.sh"

SECRET_DIR=${DMIS_OFFSITE_SECRET_DIR:-/etc/dmis-next/offsite}
REPOSITORY_FILE=${DMIS_OFFSITE_REPOSITORY_FILE:-${SECRET_DIR}/repository}
PASSWORD_FILE=${DMIS_OFFSITE_PASSWORD_FILE:-${SECRET_DIR}/password}
RESTIC_BIN=${DMIS_OFFSITE_RESTIC:-restic}
REST_URL=${DMIS_OFFSITE_REST_URL:-}
REST_USER=${DMIS_OFFSITE_REST_USER:-}

usage() {
    echo "用法：sudo [DMIS_OFFSITE_REST_URL=http://<QNAP 的 Tailscale 名稱>:8000 DMIS_OFFSITE_REST_USER=<帳號>] $0 connect|init|recovery-key" >&2
}

command_name=${1:-}
case "$command_name" in
    connect | init | recovery-key) ;;
    *)
        usage
        exit 2
        ;;
esac

clear_restic_env

if [[ "$command_name" == "connect" ]]; then
    # 只接受 scheme://主機[:埠]，帳密另外輸入，避免出現在指令列或 shell 歷史。
    if [[ ! "$REST_URL" =~ ^(https?)://([A-Za-z0-9.-]+(:[0-9]{1,5})?)/?$ ]]; then
        log "ERROR: DMIS_OFFSITE_REST_URL 格式要像 http://<QNAP 的 Tailscale 名稱>:8000，不可包含帳號密碼或路徑"
        exit 2
    fi
    scheme=${BASH_REMATCH[1]}
    host_port=${BASH_REMATCH[2]}
    require_label "$REST_USER" "rest-server 帳號（DMIS_OFFSITE_REST_USER）" || exit 2
fi

if [[ ${EUID} -ne 0 ]]; then
    echo "ERROR: 請使用 sudo 執行。" >&2
    exit 1
fi
command -v "$RESTIC_BIN" >/dev/null || {
    log "ERROR: 找不到 restic，請先安裝（apt install restic）"
    exit 1
}
install -d -m 0700 "$SECRET_DIR"

restic_with_host_key() {
    "$RESTIC_BIN" --repository-file "$REPOSITORY_FILE" --password-file "$PASSWORD_FILE" "$@" 2>&1 | redact
}

clear_screen() {
    clear 2>/dev/null || printf '\033[2J\033[H'
}

# 寫入 secret 檔：先寫同目錄暫存檔（0600），再改名，避免留下半份檔案。
write_secret() {
    local target=$1 value=$2 temporary
    temporary=$(mktemp "${target}.XXXXXX")
    printf '%s\n' "$value" >"$temporary"
    chmod 0600 "$temporary"
    mv -f "$temporary" "$target"
}

case "$command_name" in
    connect)
        if [[ -e "$REPOSITORY_FILE" ]]; then
            log "ERROR: 倉庫位址檔已存在：$REPOSITORY_FILE。要換密碼請先由 PM 確認後移除舊檔再執行。"
            exit 1
        fi
        [[ -t 0 ]] || {
            log "ERROR: 這一步要在終端機上由使用者本人輸入密碼"
            exit 1
        }
        read -r -s -p "請輸入在 QNAP 為「$REST_USER」設定的 rest-server 密碼（畫面不會顯示）：" first
        echo
        read -r -s -p "再輸入一次確認：" second
        echo
        if [[ -z "$first" || "$first" != "$second" ]]; then
            log "ERROR: 兩次輸入不同或是空的，沒有寫入任何檔案"
            exit 1
        fi
        if [[ "$first" =~ [[:space:]@/:%] ]]; then
            log "ERROR: 密碼不可包含空白、@、/、:、%，請在 QNAP 重設後再執行"
            exit 1
        fi
        write_secret "$REPOSITORY_FILE" "rest:${scheme}://${REST_USER}:${first}@${host_port}/${REST_USER}/"
        unset first second
        check_secret_file "$REPOSITORY_FILE" "restic 倉庫位址"
        log "已寫入倉庫位址檔：$REPOSITORY_FILE（root 專用）"
        ;;
    init)
        check_secret_file "$REPOSITORY_FILE" "restic 倉庫位址（先由使用者執行 connect）"
        if [[ ! -e "$PASSWORD_FILE" ]]; then
            # 64 個十六進位字元（256 bits），只存檔、不顯示。
            write_secret "$PASSWORD_FILE" "$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')"
            log "已產生本機專用 restic 金鑰：$PASSWORD_FILE（root 專用，不顯示內容）"
        fi
        check_secret_file "$PASSWORD_FILE" "restic 金鑰"
        if "$RESTIC_BIN" --repository-file "$REPOSITORY_FILE" --password-file "$PASSWORD_FILE" \
            cat config </dev/null >/dev/null 2>&1; then
            log "異地倉庫已初始化，略過"
        else
            log "初始化異地倉庫"
            restic_with_host_key init </dev/null
        fi
        ;;
    recovery-key)
        check_secret_file "$REPOSITORY_FILE" "restic 倉庫位址"
        check_secret_file "$PASSWORD_FILE" "restic 金鑰（先執行 init）"
        [[ -t 0 ]] || {
            log "ERROR: 這一步要在終端機上由使用者本人操作"
            exit 1
        }
        # 去掉容易看錯的字（0／O、1／I／L），8 組各 4 字，約 160 bits。
        raw=$(head -c 4096 /dev/urandom | tr -dc 'ABCDEFGHJKMNPQRSTUVWXYZ23456789' | cut -c1-32)
        if [[ ${#raw} -ne 32 ]]; then
            log "ERROR: 無法產生救援密碼"
            exit 1
        fi
        recovery=$(printf '%s' "$raw" | sed -E 's/(.{4})/\1-/g; s/-$//')
        unset raw
        clear_screen
        echo "================ DMIS 異地備份救援密碼 ================"
        echo
        echo "    $recovery"
        echo
        echo "請抄在紙上、存進密碼管理器，再寫進救援隨身碟的密碼檔。"
        echo "這組密碼不會存在正式主機上，畫面清除後就看不到了。"
        echo "======================================================="
        read -r -s -p "抄好後，請把密碼完整輸入一次確認（含減號，畫面不顯示）：" typed
        echo
        if [[ "$typed" != "$recovery" ]]; then
            unset typed recovery
            clear_screen
            log "ERROR: 輸入的和畫面上的不同，沒有加入倉庫；請重新執行 recovery-key"
            exit 1
        fi
        clear_screen
        new_password_file=$(mktemp "$SECRET_DIR/.recovery.XXXXXX")
        trap 'rm -f -- "$new_password_file"' EXIT
        printf '%s\n' "$recovery" >"$new_password_file"
        unset typed recovery
        restic_with_host_key key add --new-password-file "$new_password_file" </dev/null
        rm -f -- "$new_password_file"
        log "救援密碼已加入異地倉庫；正式主機上沒有保存這組密碼"
        ;;
esac
