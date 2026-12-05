#!/usr/bin/env bash
# uninstall.sh - remove the 5tratumOS OLED display service and its files.
#
# Removes only what install.sh put in place. Nothing is removed unless systemd
# confirms the service is stopped.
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

# Teardown does not write these paths into a unit, so any absolute path that an
# earlier install could have used is accepted; only the filesystem root is not.
[[ "${INSTALL_DIR}" == /* && "${INSTALL_DIR}" != "/" ]] || fail "Install folder '${INSTALL_DIR}' must be an absolute path."
[[ "${UNIT_DIR}" == /* && "${UNIT_DIR}" != "/" ]] || fail "Unit folder '${UNIT_DIR}' must be an absolute path."

# One install or uninstall at a time.
LOCK_DIR="/run/${APP}.lock"
if ! sudo mkdir "${LOCK_DIR}" 2>/dev/null; then
  fail "Another install or uninstall of ${APP} is running (${LOCK_DIR} exists).
  If that is not the case, remove it with: sudo rmdir ${LOCK_DIR}"
fi
trap 'sudo rmdir "${LOCK_DIR}" 2>/dev/null || true' EXIT

# Ask systemd about the service. An answer is required: a failed query is not
# treated as "stopped".
unit_property() {
  local value
  value="$(systemctl show --property="$1" --value "${SERVICE}" 2>/dev/null)" || return 1
  [[ -n "${value}" ]] || return 1
  echo "${value}"
}

load_state="$(unit_property LoadState)" \
  || fail "Could not ask systemd about ${SERVICE}, so nothing was removed."

# Stop first and confirm it, and only then switch off start-at-boot, so a
# refusal here leaves the service exactly as it was found.
if [[ "${load_state}" != "not-found" ]]; then
  say "Stopping ${SERVICE}..."
  sudo systemctl stop "${SERVICE}" \
    || say "WARNING: 'systemctl stop ${SERVICE}' reported a problem; checking the service state."
fi

active_state="$(unit_property ActiveState)" \
  || fail "Could not confirm that ${SERVICE} has stopped, so nothing was changed."
case "${active_state}" in
  inactive|failed) ;;
  *) fail "${SERVICE} is still '${active_state}', so nothing was changed. Stop it and run this again." ;;
esac

if [[ "${load_state}" != "not-found" ]]; then
  sudo systemctl disable "${SERVICE}" \
    || fail "Could not switch off start-at-boot for ${SERVICE}, so no files were removed."
fi

sudo rm -f "${UNIT_DIR:?}/${SERVICE:?}" "/etc/modules-load.d/${APP:?}.conf"
sudo systemctl daemon-reload

# Remove only what the installer put there, then the folder itself if it is empty.
sudo rm -f "${INSTALL_DIR:?}/oled.py"
if [[ -d "${VENV}" ]]; then
  if [[ -f "${VENV_MARK}" ]]; then
    sudo rm -rf "${INSTALL_DIR:?}/venv"
  elif [[ "${OLED_ADOPT_VENV:-0}" == "1" && -f "${VENV}/pyvenv.cfg" ]]; then
    say "Removing ${VENV} because OLED_ADOPT_VENV=1 says it belongs to this program."
    sudo rm -rf "${INSTALL_DIR:?}/venv"
  else
    say "${VENV} carries no marker from the installer, so it was left in place."
    say "If an earlier version of the installer created it, run this again with OLED_ADOPT_VENV=1 to remove it."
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
