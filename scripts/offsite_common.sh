# shellcheck shell=bash
# T-406 異地備份共用函式：由 offsite_backup*.sh 以 source 載入，不單獨執行。
#
# secret（restic 金鑰、rest-server 帳密）只放在 root 專用檔案裡，
# 以 --password-file／--repository-file 傳給 restic：不放指令列、不放環境變數、不寫進 log。

log() {
    printf '%s %s\n' "$(date --iso-8601=seconds)" "$*"
}

# 遮掉網址裡的帳密（scheme://帳號:密碼@主機 → scheme://***@主機），restic 錯誤訊息可能帶出倉庫位址。
redact() {
    sed -u -E 's#(://)[^/@[:space:]]+@#\1***@#g'
}

# 不讓呼叫端殘留的 RESTIC_* 變數蓋過檔案設定，也避免密碼經由環境變數傳遞。
clear_restic_env() {
    unset RESTIC_PASSWORD RESTIC_PASSWORD_COMMAND RESTIC_PASSWORD_FILE \
        RESTIC_REPOSITORY RESTIC_REPOSITORY_FILE RESTIC_KEY_HINT \
        RESTIC_REST_USERNAME RESTIC_REST_PASSWORD
}

# secret 檔必須是一般檔案（不可為符號連結）、非空、屬於執行者（正式為 root）、群組與其他人無任何權限。
# 只檢查檔案屬性，不讀內容。
check_secret_file() {
    local path=$1 label=$2 mode owner
    if [[ -z "$path" ]]; then
        log "ERROR: 未設定${label}檔案路徑"
        return 1
    fi
    if [[ -L "$path" || ! -f "$path" ]]; then
        log "ERROR: 找不到${label}檔案：$path（請依安裝說明建立，owner root、權限 0600）"
        return 1
    fi
    if [[ ! -s "$path" ]]; then
        log "ERROR: ${label}檔案是空的：$path"
        return 1
    fi
    owner=$(stat -c %u "$path")
    if [[ "$owner" != "$EUID" ]]; then
        log "ERROR: ${label}檔案的擁有者不是執行帳號（uid $EUID）：$path"
        return 1
    fi
    mode=$(stat -c %a "$path")
    if (((8#$mode & 8#077) != 0)); then
        log "ERROR: ${label}檔案權限太寬（$mode），群組與其他人不可讀：$path（請執行 chmod 600）"
        return 1
    fi
}

require_number() {
    local value=$1 label=$2
    if [[ ! "$value" =~ ^[0-9]+$ ]]; then
        log "ERROR: ${label}必須是正整數：$value"
        return 1
    fi
}

require_label() {
    local value=$1 label=$2
    if [[ ! "$value" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$ ]]; then
        log "ERROR: ${label}只能用英數字、點、底線、減號：$value"
        return 1
    fi
}
