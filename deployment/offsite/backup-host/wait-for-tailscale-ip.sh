#!/usr/bin/env bash
# T-406：等 Tailscale 介面出現 100.64.0.0/10 的位址（安裝到 /usr/local/libexec/dmis-wait-tailscale-ip）。
# docker.service 的 ExecStartPre 呼叫：等到了才啟動 Docker；逾時就失敗，Docker 不啟動、正式主機的備份會失敗並在首頁提示。
set -Eeuo pipefail

INTERFACE=${DMIS_TAILSCALE_INTERFACE:-tailscale0}
TIMEOUT=${DMIS_TAILSCALE_WAIT_SECONDS:-180}
INTERVAL=${DMIS_TAILSCALE_WAIT_INTERVAL:-2}

[[ "$TIMEOUT" =~ ^[0-9]+$ && "$INTERVAL" =~ ^[0-9]+$ ]] || {
    echo "ERROR: 等待秒數必須是正整數" >&2
    exit 2
}

# Tailscale 位址在 100.64.0.0/10（100.64.x.x～100.127.x.x）。
pattern=' inet 100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.'
deadline=$((SECONDS + TIMEOUT))
while :; do
    if ip -4 -o addr show dev "$INTERFACE" 2>/dev/null | grep -Eq "$pattern"; then
        exit 0
    fi
    if ((SECONDS >= deadline)); then
        echo "ERROR: ${TIMEOUT} 秒內 ${INTERFACE} 沒有出現 Tailscale 位址，Docker 不啟動" >&2
        exit 1
    fi
    sleep "$INTERVAL"
done
