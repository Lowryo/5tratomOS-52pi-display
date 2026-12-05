#!/usr/bin/env bash
# uninstall.sh - remove the 5tratumOS OLED display service and its files.
set -euo pipefail

APP="5tratum-oled"
SERVICE="${APP}.service"
INSTALL_DIR="${OLED_INSTALL_DIR:-/opt/${APP}}"
UNIT_DIR="${OLED_UNIT_DIR:-/etc/systemd/system}"

case "${INSTALL_DIR}" in
  ""|"/"|"/opt"|"/home"|"/usr"|"/etc") echo "[${APP}] ERROR: refusing to remove '${INSTALL_DIR}'." >&2; exit 1 ;;
esac

echo "[${APP}] Stopping and removing ${SERVICE}..."
sudo systemctl disable --now "${SERVICE}" 2>/dev/null || true
sudo rm -f "${UNIT_DIR}/${SERVICE}" "/etc/modules-load.d/${APP}.conf"
sudo systemctl daemon-reload
if [[ -f "${INSTALL_DIR}/oled.py" ]]; then
  sudo rm -rf "${INSTALL_DIR}"
fi
echo "[${APP}] Removed. I2C was left enabled."
