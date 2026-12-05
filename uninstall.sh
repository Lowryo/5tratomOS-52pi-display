#!/usr/bin/env bash
# uninstall.sh - remove the 5tratumOS OLED display service and its files.
set -euo pipefail

APP="5tratum-oled"
SERVICE="${APP}.service"
INSTALL_DIR="${OLED_INSTALL_DIR:-/opt/${APP}}"
UNIT_DIR="${OLED_UNIT_DIR:-/etc/systemd/system}"

echo "[${APP}] Stopping and removing ${SERVICE}..."
sudo systemctl disable --now "${SERVICE}" 2>/dev/null || true
sudo rm -f "${UNIT_DIR}/${SERVICE}" "/etc/modules-load.d/${APP}.conf"
sudo systemctl daemon-reload

# Remove only what the installer put there, then the folder itself if it is empty.
sudo rm -f "${INSTALL_DIR}/oled.py"
if [[ -f "${INSTALL_DIR}/venv/pyvenv.cfg" ]]; then
  sudo rm -rf "${INSTALL_DIR}/venv"
fi
if [[ -d "${INSTALL_DIR}/__pycache__" ]]; then
  sudo rm -f "${INSTALL_DIR}/__pycache__"/oled.*.pyc
  sudo rmdir "${INSTALL_DIR}/__pycache__" 2>/dev/null || true
fi
if [[ -d "${INSTALL_DIR}" ]]; then
  if sudo rmdir "${INSTALL_DIR}" 2>/dev/null; then
    echo "[${APP}] Removed ${INSTALL_DIR}."
  else
    echo "[${APP}] ${INSTALL_DIR} still has other files in it, so it was left in place."
  fi
fi
echo "[${APP}] Done. I2C was left enabled."
