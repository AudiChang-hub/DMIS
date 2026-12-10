#!/usr/bin/env bash
# T-406：正式主機接上異地備份主機的倉庫、換主機時用的一次性步驟（要 sudo）。
#
# 標「使用者」的步驟由使用者本人在自己 Windows 電腦的終端機用 `ssh -t` 連進正式主機執行：
# PM 先開好終端機分頁、填好指令，密碼只由使用者自己在那個終端機輸入，不經過 PM。
# 密碼一律從 /dev/tty 讀，關閉回顯（ssh -t 的遠端虛擬終端機也一樣不顯示）；顯示給使用者看的內容也只寫到終端機。
#
#   connect          使用者：輸入在備份主機上設定的 rest-server 密碼，寫成 root 專用的倉庫位址檔。
#                    需要 DMIS_OFFSITE_REST_URL、DMIS_OFFSITE_REST_USER。
#   init             PM：產生本機專用的 restic 主機金鑰（不顯示、只存 root 專用檔），並初始化倉庫。
#   recovery-key     使用者：產生救援密碼，只顯示在使用者的終端機上，確認抄好後加進倉庫；主機上不保存。
#   verify-recovery  使用者：輸入救援密碼列出快照清單，確認這組密碼打得開備份。
#   export-config    使用者：輸入「隨身碟密碼」，把設定包加密打包（保留權限），供救援隨身碟保存。
#   restore-latest   使用者（換主機時）：輸入救援密碼，把最新快照還原到指定的空資料夾。
#   adopt            使用者（換主機時）：輸入救援密碼，替新主機產生新的主機金鑰；舊主機金鑰到備份主機作廢。
#
# 任何 secret 都不放在指令列參數或環境變數，也不寫進 log。
set -Eeuo pipefail
umask 077

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/offsite_common.sh
source "$SCRIPT_DIR/offsite_common.sh"

PROJECT_DIR=${DMIS_NEXT_PROJECT_DIR:-$(dirname "$SCRIPT_DIR")}
DATA_ROOT=${DMIS_DATA_ROOT:-/srv/dmis-data/dmis-next}
SECRET_DIR=${DMIS_OFFSITE_SECRET_DIR:-/etc/dmis-next/offsite}
REPOSITORY_FILE=${DMIS_OFFSITE_REPOSITORY_FILE:-${SECRET_DIR}/repository}
PASSWORD_FILE=${DMIS_OFFSITE_PASSWORD_FILE:-${SECRET_DIR}/password}
RESTIC_BIN=${DMIS_OFFSITE_RESTIC:-restic}
REST_URL=${DMIS_OFFSITE_REST_URL:-}
REST_USER=${DMIS_OFFSITE_REST_USER:-}
HOST_LABEL=${DMIS_OFFSITE_HOST_LABEL:-dmis-next}
TAG=${DMIS_OFFSITE_TAG:-dmis-next}

usage() {
    echo "用法：sudo $0 connect|init|recovery-key|verify-recovery|export-config|adopt" >&2
    echo "      sudo $0 restore-latest <空的資料夾絕對路徑>" >&2
    echo "connect 需要 DMIS_OFFSITE_REST_URL=http://<備份主機的 Tailscale 位址>:8000 DMIS_OFFSITE_REST_USER=<帳號>" >&2
}

command_name=${1:-}
case "$command_name" in
    connect | init | recovery-key | verify-recovery | export-config | restore-latest | adopt) ;;
    *)
        usage
        exit 2
        ;;
esac

clear_restic_env

if [[ "$command_name" == "connect" ]]; then
    # 只接受 scheme://主機[:埠]，帳密另外輸入，避免出現在指令列或 shell 歷史。
    if [[ ! "$REST_URL" =~ ^(https?)://([A-Za-z0-9.-]+(:[0-9]{1,5})?)/?$ ]]; then
        log "ERROR: DMIS_OFFSITE_REST_URL 格式要像 http://<備份主機的 Tailscale 位址>:8000，不可包含帳號密碼或路徑"
        exit 2
    fi
    scheme=${BASH_REMATCH[1]}
    host_port=${BASH_REMATCH[2]}
    require_label "$REST_USER" "rest-server 帳號（DMIS_OFFSITE_REST_USER）" || exit 2
fi
if [[ "$command_name" == "restore-latest" ]]; then
    target=${2:-}
    if [[ ! "$target" =~ ^/[A-Za-z0-9._/-]+$ || "$target" == "/" || "$target" == *"/.."* ]]; then
        log "ERROR: 請給一個空的資料夾絕對路徑，例如 /srv/dmis-restore"
        exit 2
    fi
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

require_tty() {
    has_tty || {
        log "ERROR: 這一步要由使用者本人在終端機操作（用 ssh -t 連進來），密碼不經過其他程式"
        exit 1
    }
}

restic_with_host_key() {
    "$RESTIC_BIN" --repository-file "$REPOSITORY_FILE" --password-file "$PASSWORD_FILE" "$@" </dev/null 2>&1 | redact
}

# 不帶 --password-file：restic 會從終端機讀救援密碼並關閉回顯。
# 它的提示寫在 stderr 且沒有換行，經過 sed 會看不到，所以 stderr 直接給終端機；stdout 仍遮掉網址帳密。
restic_with_recovery_prompt() {
    "$RESTIC_BIN" --repository-file "$REPOSITORY_FILE" "$@" 2>/dev/tty </dev/tty | redact
}

# 清除畫面與捲動紀錄（\033[3J），救援密碼不留在終端機的捲動區。
clear_screen() {
    printf '\033[3J\033[2J\033[H' >/dev/tty
}

# 寫入 secret 檔：先寫同目錄暫存檔（0600），再改名，避免留下半份檔案。
write_secret() {
    local target=$1 value=$2 temporary
    temporary=$(mktemp "${target}.XXXXXX")
    printf '%s\n' "$value" >"$temporary"
    chmod 0600 "$temporary"
    mv -f "$temporary" "$target"
}

new_random_key() {
    # 64 個十六進位字元（256 bits）。
    od -An -tx1 -N32 /dev/urandom | tr -d ' \n'
}

case "$command_name" in
    connect)
        if [[ -e "$REPOSITORY_FILE" ]]; then
            log "ERROR: 倉庫位址檔已存在：$REPOSITORY_FILE。要換密碼請先由 PM 確認後移除舊檔再執行。"
            exit 1
        fi
        require_tty
        read_secret "請輸入在備份主機為「$REST_USER」設定的 rest-server 密碼（畫面不會顯示）：" first
        read_secret "再輸入一次確認：" second
        if [[ -z "$first" || "$first" != "$second" ]]; then
            log "ERROR: 兩次輸入不同或是空的，沒有寫入任何檔案"
            exit 1
        fi
        if [[ "$first" =~ [[:space:]@/:%] ]]; then
            log "ERROR: 密碼不可包含空白、@、/、:、%，請在備份主機重設後再執行"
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
            write_secret "$PASSWORD_FILE" "$(new_random_key)"
            log "已產生本機專用 restic 主機金鑰：$PASSWORD_FILE（root 專用，不顯示內容）"
        fi
        check_secret_file "$PASSWORD_FILE" "restic 主機金鑰"
        if "$RESTIC_BIN" --repository-file "$REPOSITORY_FILE" --password-file "$PASSWORD_FILE" \
            cat config </dev/null >/dev/null 2>&1; then
            log "異地倉庫已初始化，略過"
        else
            log "初始化異地倉庫"
            restic_with_host_key init
        fi
        ;;
    recovery-key)
        check_secret_file "$REPOSITORY_FILE" "restic 倉庫位址"
        check_secret_file "$PASSWORD_FILE" "restic 主機金鑰（先執行 init）"
        require_tty
        # 去掉容易看錯的字（0／O、1／I／L），8 組各 4 字，約 160 bits。
        raw=$(head -c 4096 /dev/urandom | tr -dc 'ABCDEFGHJKMNPQRSTUVWXYZ23456789' | cut -c1-32)
        if [[ ${#raw} -ne 32 ]]; then
            log "ERROR: 無法產生救援密碼"
            exit 1
        fi
        recovery=$(printf '%s' "$raw" | sed -E 's/(.{4})/\1-/g; s/-$//')
        unset raw
        clear_screen
        {
            echo "================ DMIS 異地備份救援密碼 ================"
            echo
            echo "    $recovery"
            echo
            echo "請存兩份、分開放：一份寫在紙上（收在保險箱等和正式主機不同的地點），"
            echo "一份存進密碼管理器；救援隨身碟的加密檔裡也放一份。"
            echo "這組密碼不會存在正式主機上。救援密碼不見又遇上主機壞掉，備份就永遠打不開。"
            echo "======================================================="
        } >/dev/tty
        read_secret "抄好後，請把密碼完整輸入一次確認（含減號，畫面不顯示）：" typed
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
        restic_with_host_key key add --user recovery --host dmis-recovery --new-password-file "$new_password_file"
        rm -f -- "$new_password_file"
        log "救援密碼已加入異地倉庫；正式主機上沒有保存這組密碼。請關閉這個終端機分頁。"
        ;;
    verify-recovery)
        check_secret_file "$REPOSITORY_FILE" "restic 倉庫位址"
        require_tty
        log "請輸入救援密碼（畫面不會顯示）；成功會列出備份清單"
        restic_with_recovery_prompt snapshots --host "$HOST_LABEL" --tag "$TAG" --latest 3
        log "救援密碼可以打開異地備份"
        ;;
    export-config)
        require_tty
        collect_all_config
        read_secret "請設定「隨身碟密碼」（12 字以上，畫面不會顯示）：" first
        read_secret "再輸入一次確認：" second
        if [[ ${#first} -lt 12 || "$first" != "$second" ]]; then
            log "ERROR: 兩次輸入不同或少於 12 字，沒有產生檔案"
            exit 1
        fi
        owner=${SUDO_USER:-}
        export_dir=${DMIS_OFFSITE_EXPORT_DIR:-}
        if [[ -z "$export_dir" ]]; then
            [[ -n "$owner" && "$owner" != "root" ]] || {
                log "ERROR: 請用自己的帳號 sudo 執行，檔案會放在該帳號的家目錄"
                exit 1
            }
            export_dir=$(getent passwd "$owner" | cut -d: -f6)
        fi
        output="$export_dir/dmis-config-$(date +%Y%m%d).tar.gz.enc"
        # tar 保留權限與數字 uid／gid（-p --numeric-owner），去掉開頭的 /，還原時用 -C / 解回原位。
        # 密碼經由檔案描述子交給 openssl，不出現在指令列。
        tar -czpf - --numeric-owner "${config_items[@]}" 2> >(redact >&2) |
            openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass fd:3 -out "$output.tmp" 3< <(printf '%s' "$first")
        unset first second
        chmod 0600 "$output.tmp"
        [[ -z "$owner" ]] || chown "$owner" "$output.tmp"
        mv -f "$output.tmp" "$output"
        log "已產生加密設定包：$output（${#config_items[@]} 項，權限 0600）"
        {
            echo "下一步：在你自己的 Windows 終端機把它複製到救援隨身碟，例如："
            echo "    scp <正式主機>:$(basename "$output") E:\\"
            echo "複製完成後告訴 PM，PM 會刪掉正式主機上的這份。"
            echo "還原時：openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -in <檔案> | sudo tar -xzpf - --numeric-owner -C /"
        } >/dev/tty
        ;;
    restore-latest)
        check_secret_file "$REPOSITORY_FILE" "restic 倉庫位址（先執行 connect）"
        require_tty
        if [[ -e "$target" && -n "$(ls -A "$target")" ]]; then
            log "ERROR: 目標資料夾不是空的，沒有還原任何檔案"
            exit 1
        fi
        install -d -m 0700 "$target"
        log "請輸入救援密碼（畫面不會顯示）；會把最新快照還原到 $target，並逐檔核對內容"
        restic_with_recovery_prompt restore latest --host "$HOST_LABEL" --tag "$TAG" --target "$target" --verify
        log "還原完成：$target 底下照原本的完整路徑排列（資料庫在 …/offsite-staging/upload/database.sql.gz，媒體在 …/offsite-staging/local/media-current，設定包在原本的位置；權限已保留）"
        ;;
    adopt)
        check_secret_file "$REPOSITORY_FILE" "restic 倉庫位址（先執行 connect）"
        if [[ -e "$PASSWORD_FILE" ]]; then
            log "ERROR: 這台主機已經有主機金鑰：$PASSWORD_FILE，不需要 adopt"
            exit 1
        fi
        require_tty
        temporary=$(mktemp "$SECRET_DIR/.host-key.XXXXXX")
        trap 'rm -f -- "$temporary"' EXIT
        printf '%s\n' "$(new_random_key)" >"$temporary"
        chmod 0600 "$temporary"
        log "請輸入救援密碼（畫面不會顯示），授權這台新主機的主機金鑰"
        restic_with_recovery_prompt key add --user host-key --host "dmis-prod-$(date +%Y%m%d)" \
            --new-password-file "$temporary"
        mv -f "$temporary" "$PASSWORD_FILE"
        check_secret_file "$PASSWORD_FILE" "restic 主機金鑰"
        log "新主機金鑰已加入。目前倉庫裡的金鑰（不含密碼）："
        restic_with_host_key key list
        {
            echo "保留：使用者 recovery（救援密碼）、maintenance（備份主機維護）、以及剛加入的 dmis-prod-$(date +%Y%m%d)。"
            echo "其他（使用者 root 或較舊日期的 host-key）是舊主機金鑰：請在備份主機上執行"
            echo "    sudo docker exec -it <維護容器> sh /maint/nas_maintenance.sh revoke-key <那一列的 ID>"
        } >/dev/tty
        ;;
esac
