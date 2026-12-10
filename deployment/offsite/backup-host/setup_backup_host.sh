#!/usr/bin/env bash
# T-406：把一台全新的 Ubuntu Server 24.04 設成專用異地備份主機（在備份主機上用 sudo 執行一次，可重跑）。
#
# 執行前要先完成（安裝說明有步驟）：LUKS 加密碟已掛在 /srv/dmis-backup、Tailscale 已登入並貼好標籤、
# 自己的 SSH 公鑰已放進 ~/.ssh/authorized_keys 且確認用金鑰登得進來。
#
# 會做的事：
#   1. 安裝 Ubuntu 套件版 Docker（docker.io、docker-compose-v2）
#   2. Docker 等加密碟掛好、Tailscale 位址出現後才啟動（docker.service drop-in）
#   3. 自動更新需要重開機時固定在 04:40
#   4. SSH 只允許金鑰登入、不允許 root 登入（先確認有 authorized_keys，避免把自己鎖在外面）
#   5. ufw 預設拒絕連入，只開 SSH 給 DMIS_BACKUP_SSH_FROM 列的網段
#   6. 停用睡眠、休眠
#   7. 在加密碟上建立 repo、maint 資料夾（root 0700），放入維護腳本；鎖住系統碟上空的掛載點（chattr +i）
#   8. 安裝並啟動 rest-server（append-only）與每月清理兩個容器
#
# 用法：sudo DMIS_BACKUP_SSH_FROM=<區網網段 CIDR>[,<CIDR>...] ./setup_backup_host.sh [--dry-run]
#       --dry-run 只列出會做的事，不改任何東西（不用 root 也能跑）。
set -Eeuo pipefail
umask 022

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
OFFSITE_DIR=$(dirname "$SCRIPT_DIR")
BACKUP_ROOT=${DMIS_BACKUP_HOST_ROOT:-/srv/dmis-backup}
INSTALL_DIR=${DMIS_BACKUP_HOST_INSTALL_DIR:-/opt/dmis-backup}
SSH_FROM=${DMIS_BACKUP_SSH_FROM:-}
PROJECT_NAME=dmis-backup

log() {
    printf '%s %s\n' "$(date --iso-8601=seconds)" "$*"
}

usage() {
    echo "用法：sudo DMIS_BACKUP_SSH_FROM=<區網網段 CIDR>[,<CIDR>...] $0 [--dry-run]" >&2
}

dry_run=0
case "${1:-}" in
    "") ;;
    --dry-run) dry_run=1 ;;
    *)
        usage
        exit 2
        ;;
esac

valid_cidr() {
    local cidr=$1 address prefix octet
    [[ "$cidr" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/([0-9]{1,2})$ ]] || return 1
    address=${cidr%/*}
    prefix=${cidr#*/}
    ((prefix <= 32)) || return 1
    IFS=. read -r -a octets <<<"$address"
    for octet in "${octets[@]}"; do
        ((10#$octet <= 255)) || return 1
    done
}

if [[ -z "$SSH_FROM" ]]; then
    log "ERROR: 請用 DMIS_BACKUP_SSH_FROM 指定允許 SSH 連入的網段（例如備份主機所在的區網），多個用逗號分隔"
    usage
    exit 2
fi
IFS=, read -r -a ssh_cidrs <<<"$SSH_FROM"
for cidr in "${ssh_cidrs[@]}"; do
    if ! valid_cidr "$cidr"; then
        log "ERROR: DMIS_BACKUP_SSH_FROM 裡有不正確的網段：$cidr（格式像 192.0.2.0/24，換成實際網段）"
        exit 2
    fi
done
if [[ ! "$BACKUP_ROOT" =~ ^/[A-Za-z0-9._/-]+$ || ! "$INSTALL_DIR" =~ ^/[A-Za-z0-9._/-]+$ ]]; then
    log "ERROR: 路徑只能包含英數字、點、底線、減號與斜線"
    exit 2
fi
if [[ $dry_run -eq 0 && ${EUID} -ne 0 ]]; then
    echo "ERROR: 請使用 sudo 執行（或先用 --dry-run 看會做什麼）。" >&2
    exit 1
fi

for file in docker-wait.conf 52dmis-unattended-reboot 10-dmis-sshd.conf wait-for-tailscale-ip.sh; do
    [[ -f "$SCRIPT_DIR/$file" ]] || {
        log "ERROR: 找不到 $SCRIPT_DIR/$file"
        exit 1
    }
done
for file in backup-host-rest-server.compose.yml backup-host-maintenance.compose.yml nas_maintenance.sh; do
    [[ -f "$OFFSITE_DIR/$file" ]] || {
        log "ERROR: 找不到 $OFFSITE_DIR/$file"
        exit 1
    }
done

run() {
    if [[ $dry_run -eq 1 ]]; then
        printf 'DRY-RUN: %s\n' "$*"
    else
        "$@"
    fi
}

problems=0
# 前置檢查：正式執行時不符合就停；--dry-run 只提醒。
precheck_failed() {
    if [[ $dry_run -eq 1 ]]; then
        log "WARNING（dry-run）：$*"
    else
        log "ERROR: $*"
        problems=$((problems + 1))
    fi
}

log "前置檢查"
if ! mountpoint -q "$BACKUP_ROOT" 2>/dev/null; then
    precheck_failed "加密碟還沒掛在 $BACKUP_ROOT（先完成 LUKS 與 /etc/fstab 設定）"
fi
tailscale_ip=""
if command -v tailscale >/dev/null 2>&1; then
    tailscale_ip=$(tailscale ip -4 2>/dev/null | head -n 1 || true)
fi
if [[ ! "$tailscale_ip" =~ ^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; then
    precheck_failed "Tailscale 還沒登入或沒有 100.x 位址（先完成 Tailscale 安裝與登入）"
    tailscale_ip="<Tailscale 位址>"
fi
admin_user=${SUDO_USER:-}
admin_home=""
[[ -z "$admin_user" ]] || admin_home=$(getent passwd "$admin_user" | cut -d: -f6 || true)
if [[ -z "$admin_home" || ! -s "$admin_home/.ssh/authorized_keys" ]]; then
    precheck_failed "找不到執行者的 ~/.ssh/authorized_keys；只允許金鑰登入前一定要先放好公鑰，否則會被鎖在外面"
fi
if ! dpkg -s unattended-upgrades >/dev/null 2>&1; then
    precheck_failed "沒有安裝 unattended-upgrades（Ubuntu Server 預設會裝）"
fi
if ((problems > 0)); then
    log "ERROR: 前置檢查有 $problems 項沒通過，沒有做任何變更"
    exit 1
fi

log "1. 安裝 Docker（Ubuntu 套件版）"
run apt-get install -y docker.io docker-compose-v2

log "2. Docker 等加密碟與 Tailscale 位址"
run install -D -m 0755 "$SCRIPT_DIR/wait-for-tailscale-ip.sh" /usr/local/libexec/dmis-wait-tailscale-ip
run install -D -m 0644 "$SCRIPT_DIR/docker-wait.conf" /etc/systemd/system/docker.service.d/10-dmis-wait.conf
run systemctl daemon-reload

log "3. 自動更新重開機固定在 04:40"
run install -D -m 0644 "$SCRIPT_DIR/52dmis-unattended-reboot" /etc/apt/apt.conf.d/52dmis-unattended-reboot

log "4. SSH 只允許金鑰登入、不允許 root 登入"
run install -D -m 0644 "$SCRIPT_DIR/10-dmis-sshd.conf" /etc/ssh/sshd_config.d/10-dmis.conf
run sshd -t
run systemctl reload ssh

log "5. 防火牆：預設拒絕連入，只開 SSH 給指定網段"
run ufw default deny incoming
run ufw default allow outgoing
for cidr in "${ssh_cidrs[@]}"; do
    run ufw allow from "$cidr" to any port 22 proto tcp
done
run ufw --force enable

log "6. 停用睡眠與休眠"
run systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target

log "7. 加密碟上的資料夾與維護腳本"
run install -d -m 0700 "$BACKUP_ROOT/repo" "$BACKUP_ROOT/maint"
run install -m 0600 "$OFFSITE_DIR/nas_maintenance.sh" "$BACKUP_ROOT/maint/nas_maintenance.sh"
# 加密碟沒掛上時，系統碟上的空掛載點設成不可修改，任何程式都寫不進去。
# 掛載中看不到底下的資料夾，所以把上層檔案系統另外綁定一份來設定。
lock_mountpoint() {
    local parent_mount relative bind_dir
    parent_mount=$(findmnt -n -o TARGET --target "$(dirname "$BACKUP_ROOT")")
    relative=${BACKUP_ROOT#"$parent_mount"}
    bind_dir=$(mktemp -d)
    mount --bind "$parent_mount" "$bind_dir"
    chattr +i "$bind_dir/${relative#/}" || {
        umount "$bind_dir"
        rmdir "$bind_dir"
        return 1
    }
    umount "$bind_dir"
    rmdir "$bind_dir"
}
if [[ $dry_run -eq 1 ]]; then
    printf 'DRY-RUN: chattr +i（系統碟上未掛載時的 %s）\n' "$BACKUP_ROOT"
else
    lock_mountpoint
fi

log "8. 安裝並啟動備份接收服務與每月清理容器"
run install -d -m 0700 "$INSTALL_DIR"
run install -m 0644 "$OFFSITE_DIR/backup-host-rest-server.compose.yml" "$INSTALL_DIR/backup-host-rest-server.compose.yml"
run install -m 0644 "$OFFSITE_DIR/backup-host-maintenance.compose.yml" "$INSTALL_DIR/backup-host-maintenance.compose.yml"
if [[ $dry_run -eq 1 ]]; then
    printf 'DRY-RUN: 寫入 %s/.env：BACKUP_HOST_TAILSCALE_IP=%s\n' "$INSTALL_DIR" "$tailscale_ip"
else
    printf 'BACKUP_HOST_TAILSCALE_IP=%s\n' "$tailscale_ip" >"$INSTALL_DIR/.env"
    chmod 0600 "$INSTALL_DIR/.env"
fi
run docker compose --project-name "$PROJECT_NAME" --project-directory "$INSTALL_DIR" \
    --env-file "$INSTALL_DIR/.env" \
    -f "$INSTALL_DIR/backup-host-rest-server.compose.yml" \
    -f "$INSTALL_DIR/backup-host-maintenance.compose.yml" up -d

log "完成。下一步：用 docker exec 在 rest-server 容器建立 dmis-prod 帳號（見安裝說明）"
