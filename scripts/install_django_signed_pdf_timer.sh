#!/usr/bin/env bash
# T-506：簽署快照轉存檔 PDF 的補排（每 10 分鐘 --sweep）與每日重試（03:55 --retry）；部署後用 sudo 安裝一次。
set -Eeuo pipefail

PROJECT_DIR=${DMIS_NEXT_PROJECT_DIR:-/home/audi/project/DMIS-next}
SYSTEMD_DIR=/etc/systemd/system

if [[ ${EUID} -ne 0 ]]; then
    echo "ERROR: 請使用 sudo 執行。" >&2
    exit 1
fi

for unit in dmis-next-signed-pdf-sweep dmis-next-signed-pdf-retry; do
    install -m 0644 "$PROJECT_DIR/deployment/systemd/$unit.service" "$SYSTEMD_DIR/$unit.service"
    install -m 0644 "$PROJECT_DIR/deployment/systemd/$unit.timer" "$SYSTEMD_DIR/$unit.timer"
done
systemctl daemon-reload
systemctl enable --now dmis-next-signed-pdf-sweep.timer dmis-next-signed-pdf-retry.timer
systemctl status dmis-next-signed-pdf-sweep.timer dmis-next-signed-pdf-retry.timer --no-pager
