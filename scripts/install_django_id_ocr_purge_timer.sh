#!/usr/bin/env bash
# T-498：證件辨識暫存每日清理（02:10，排在 02:30 備份之前）；部署後用 sudo 安裝一次。
set -Eeuo pipefail

PROJECT_DIR=${DMIS_NEXT_PROJECT_DIR:-/home/audi/project/DMIS-next}
SYSTEMD_DIR=/etc/systemd/system
UNIT=dmis-next-id-ocr-purge

if [[ ${EUID} -ne 0 ]]; then
    echo "ERROR: 請使用 sudo 執行。" >&2
    exit 1
fi

install -m 0644 "$PROJECT_DIR/deployment/systemd/$UNIT.service" "$SYSTEMD_DIR/$UNIT.service"
install -m 0644 "$PROJECT_DIR/deployment/systemd/$UNIT.timer" "$SYSTEMD_DIR/$UNIT.timer"
systemctl daemon-reload
systemctl enable --now "$UNIT.timer"
systemctl status "$UNIT.timer" --no-pager
