# shellcheck shell=bash
# T-406 異地備份共用函式：由 offsite_backup*.sh 以 source 載入，不單獨執行。
#
# secret（restic 金鑰、rest-server 帳密）只放在 root 專用檔案裡，
# 以 --password-file／--repository-file 傳給 restic：不放指令列、不放環境變數、不寫進 log。

log() {
    printf '%s %s\n' "$(date --iso-8601=seconds)" "$*"
}

# 額外要遮掉的 sed 運算式（例如設定包路徑），由 add_path_redaction 加入。
REDACT_ARGS=()

# 遮掉網址裡的帳密（scheme://帳號:密碼@主機 → scheme://***@主機），restic 錯誤訊息可能帶出倉庫位址；
# 也遮掉設定包路徑（含底下的檔名），避免路徑本身透露 secret。
redact() {
    sed -u -E -e 's#(://)[^/@[:space:]]+@#\1***@#g' "${REDACT_ARGS[@]}"
}

# 之後 redact 輸出中，出現這個路徑（以及接在後面的子路徑）都換成「<設定包>」。
add_path_redaction() {
    local escaped
    escaped=$(printf '%s' "$1" | sed -E 's/[][\\.*^$+?(){}|#]/\\&/g')
    REDACT_ARGS+=(-e "s#${escaped}[^[:space:]\"':,)]*#<設定包>#g")
}

# 設定包（重建主機需要的設定）：冒號分隔的絕對路徑，預設是專案的 .env、.env.django、secrets/ 與部署版本檔。
# 主機上另有的設定（例如 NAS 掛載帳密檔）由 PM 用 systemd drop-in 加進 DMIS_OFFSITE_CONFIG_PATHS，不寫進 repo。
offsite_config_defaults() {
    CONFIG_PATHS=${DMIS_OFFSITE_CONFIG_PATHS:-${PROJECT_DIR}/.env:${PROJECT_DIR}/.env.django:${PROJECT_DIR}/secrets}
    CONFIG_OPTIONAL_PATHS=${DMIS_OFFSITE_CONFIG_OPTIONAL_PATHS:-${DATA_ROOT}/deployed-sha}
}

# 把設定包路徑收進 config_items 陣列並加入遮罩。只接受安全字元的絕對路徑；
# 錯誤訊息只寫變數名稱和第幾項，不寫路徑。必要項目缺少就失敗，選用項目不存在就略過。
collect_config() {
    local list=$1 variable=$2 required=$3 index=0 item
    local -a items=()
    IFS=: read -r -a items <<<"$list"
    for item in "${items[@]}"; do
        index=$((index + 1))
        [[ -n "$item" ]] || continue
        if [[ ! "$item" =~ ^/[A-Za-z0-9._@/-]+$ || "$item" == *"/../"* || "$item" == */.. ]]; then
            log "ERROR: 設定包 ${variable} 第 ${index} 項不是允許的絕對路徑"
            return 1
        fi
        add_path_redaction "$item"
        if [[ -e "$item" || -L "$item" ]]; then
            config_items+=("$item")
        elif [[ "$required" == "1" ]]; then
            log "ERROR: 找不到設定包 ${variable} 第 ${index} 項"
            return 1
        fi
    done
}

collect_all_config() {
    config_items=()
    offsite_config_defaults
    collect_config "$CONFIG_PATHS" DMIS_OFFSITE_CONFIG_PATHS 1
    collect_config "$CONFIG_OPTIONAL_PATHS" DMIS_OFFSITE_CONFIG_OPTIONAL_PATHS 0
    if ((${#config_items[@]} == 0)); then
        log "ERROR: 設定包是空的（DMIS_OFFSITE_CONFIG_PATHS）"
        return 1
    fi
}

# 是否有可用的終端機（本機或 ssh -t 的遠端終端機皆可）。
has_tty() {
    { : </dev/tty; } 2>/dev/null
}

# 從終端機讀一行密碼，關閉回顯（read -s 會把終端機的 echo 關掉，ssh -t 的遠端虛擬終端機也一樣）。
# 提示與換行都只寫到終端機，不進 stdout／log。用法：read_secret "提示" 變數名稱
read_secret() {
    # 區域變數用不會和呼叫端撞名的名稱，否則 printf -v 會寫到區域變數而不是呼叫端的變數。
    local __secret_prompt=$1 __secret_name=$2 __secret_value=""
    IFS= read -r -s -p "$__secret_prompt" __secret_value </dev/tty 2>/dev/tty || true
    printf '\n' >/dev/tty
    printf -v "$__secret_name" '%s' "$__secret_value"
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
