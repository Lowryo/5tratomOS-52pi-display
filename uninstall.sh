#!/usr/bin/env bash
# uninstall.sh - remove the 5tratumOS OLED display service and its files.
set -euo pipefail

APP="5tratum-oled"
SERVICE="${APP}.service"
DEFAULT_INSTALL_DIR="/opt/${APP}"
INSTALL_DIR="${OLED_INSTALL_DIR:-${DEFAULT_INSTALL_DIR}}"
UNIT_DIR="${OLED_UNIT_DIR:-/etc/systemd/system}"
VENV="${INSTALL_DIR}/venv"
VENV_MARK="${VENV}/.created-by-${APP}"

say()  { echo "[${APP}] $*"; }
fail() { echo "[${APP}] ERROR: $*" >&2; exit 1; }

SAFE_PATH='^/[A-Za-z0-9._/ -]*[A-Za-z0-9._-]$'
[[ "${INSTALL_DIR}" =~ ${SAFE_PATH} ]] || fail "Install folder '${INSTALL_DIR}' is not a path this script accepts."
[[ "${UNIT_DIR}" =~ ${SAFE_PATH} ]] || fail "Unit folder '${UNIT_DIR}' is not a path this script accepts."

# Stop the service first, and do not remove anything while it is still running.
if [[ -f "${UNIT_DIR}/${SERVICE}" ]] || systemctl cat "${SERVICE}" >/dev/null 2>&1; then
  say "Stopping ${SERVICE}..."
  sudo systemctl disable --now "${SERVICE}" \
    || say "WARNING: 'systemctl disable --now ${SERVICE}' reported a problem; checking the service state."
  if systemctl is-active --quiet "${SERVICE}"; then
    fail "${SERVICE} is still running, so nothing was removed. Stop it and run this again."
  fi
else
  say "${SERVICE} is not installed; removing any leftover files."
fi

sudo rm -f "${UNIT_DIR:?}/${SERVICE:?}" "/etc/modules-load.d/${APP:?}.conf"
sudo systemctl daemon-reload

# Remove only what the installer put there, then the folder itself if it is empty.
sudo rm -f "${INSTALL_DIR:?}/oled.py"
if [[ -d "${VENV}" ]]; then
  if [[ -f "${VENV_MARK}" || "${INSTALL_DIR}" == "${DEFAULT_INSTALL_DIR}" ]]; then
    sudo rm -rf "${INSTALL_DIR:?}/venv"
  else
    say "${VENV} was not created by the installer, so it was left in place."
  fi
fi
if [[ -d "${INSTALL_DIR}/__pycache__" ]]; then
  sudo rm -f "${INSTALL_DIR:?}/__pycache__"/oled.*.pyc
  sudo rmdir "${INSTALL_DIR}/__pycache__" 2>/dev/null || true
fi
if [[ -d "${INSTALL_DIR}" ]]; then
  if sudo rmdir "${INSTALL_DIR}" 2>/dev/null; then
    say "Removed ${INSTALL_DIR}."
  else
    say "${INSTALL_DIR} still has other files in it, so it was left in place."
  fi
fi
say "Done. I2C was left enabled."
