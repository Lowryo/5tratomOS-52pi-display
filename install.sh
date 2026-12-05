#!/usr/bin/env bash
###############################################################################
# install.sh - installer for the 5tratumOS OLED display (oled.py)
#
# Two ways to run it:
#   A) From a downloaded copy of this repository:   ./install.sh
#   B) Straight from GitHub:
#        curl -fsSL https://raw.githubusercontent.com/Lowryo/5tratomOS-52pi-display/main/install.sh | bash
#
# Run it as your normal user (it uses sudo where needed), not as root.
###############################################################################

set -euo pipefail

APP="5tratum-oled"
SERVICE="${APP}.service"
DEFAULT_INSTALL_DIR="/opt/${APP}"
INSTALL_DIR="${OLED_INSTALL_DIR:-${DEFAULT_INSTALL_DIR}}"
UNIT_DIR="${OLED_UNIT_DIR:-/etc/systemd/system}"
REPO_RAW="${OLED_REPO_RAW:-https://raw.githubusercontent.com/Lowryo/5tratomOS-52pi-display/main}"
FILES=(oled.py "${SERVICE}")

say()  { echo "[${APP}] $*"; }
fail() { echo "[${APP}] ERROR: $*" >&2; exit 1; }

# Paths end up inside a systemd unit, so keep them to plain characters.
SAFE_PATH='^/[A-Za-z0-9._/ -]*[A-Za-z0-9._-]$'
[[ "${INSTALL_DIR}" =~ ${SAFE_PATH} ]] \
  || fail "Install folder '${INSTALL_DIR}' must be an absolute path using only letters, digits, spaces and . _ - /"
[[ "${UNIT_DIR}" =~ ${SAFE_PATH} ]] \
  || fail "Unit folder '${UNIT_DIR}' must be an absolute path using only letters, digits, spaces and . _ - /"

VENV="${INSTALL_DIR}/venv"
VENV_MARK="${VENV}/.created-by-${APP}"

# ---------------------------------------------------------------------------
# Who will the display run as?
# ---------------------------------------------------------------------------
RUN_USER="${OLED_USER:-${SUDO_USER:-$(id -un)}}"
if [[ "${RUN_USER}" == "root" ]]; then
  fail "Run this as your normal user, not root (or set OLED_USER=<user>)."
fi
[[ "${RUN_USER}" =~ ^[A-Za-z0-9._-]+$ ]] \
  || fail "User name '${RUN_USER}' has characters this installer does not accept."
id "${RUN_USER}" >/dev/null 2>&1 || fail "User '${RUN_USER}' does not exist."

# ---------------------------------------------------------------------------
# Refuse to run alongside another display service on the same panel
# (running now, or enabled and so able to start again later or at boot)
# ---------------------------------------------------------------------------
for other in oled.service 5tratom-display.service; do
  if systemctl is-active --quiet "${other}" 2>/dev/null \
     || systemctl is-enabled --quiet "${other}" 2>/dev/null; then
    fail "${other} is set up to drive the display. Turn it off first:
    sudo systemctl disable --now ${other}
  then run this installer again."
  fi
done

# ---------------------------------------------------------------------------
# Never take over a Python environment this installer did not create
# ---------------------------------------------------------------------------
if [[ -e "${VENV}" && ! -f "${VENV_MARK}" && "${INSTALL_DIR}" != "${DEFAULT_INSTALL_DIR}" ]]; then
  fail "${VENV} already exists and was not created by this installer.
  Choose a different folder with OLED_INSTALL_DIR=<folder>."
fi

# ---------------------------------------------------------------------------
# Step 1: collect the files into a staging folder (nothing is installed yet)
# ---------------------------------------------------------------------------
STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE:?}"' EXIT

SRC_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [[ -n "${SRC_DIR}" && -f "${SRC_DIR}/oled.py" && -f "${SRC_DIR}/${SERVICE}" ]]; then
  say "Using the files next to install.sh (${SRC_DIR})"
  for f in "${FILES[@]}"; do cp "${SRC_DIR}/${f}" "${STAGE}/${f}"; done
else
  say "Downloading files from GitHub..."
  command -v curl >/dev/null 2>&1 || fail "curl is not installed (sudo apt-get install curl)."
  for f in "${FILES[@]}"; do
    curl -fsSL "${REPO_RAW}/${f}" -o "${STAGE}/${f}" || fail "Could not download ${f}."
    [[ -s "${STAGE}/${f}" ]] || fail "Downloaded ${f} is empty."
  done
fi

# ---------------------------------------------------------------------------
# Step 2: system packages
# ---------------------------------------------------------------------------
say "Installing system packages..."
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  python3 python3-venv python3-pil fonts-dejavu-core iw iproute2 i2c-tools

python3 -m py_compile "${STAGE}/oled.py" || fail "oled.py failed its syntax check; nothing was installed."

# ---------------------------------------------------------------------------
# Step 3: enable I2C
# ---------------------------------------------------------------------------
# True when config.txt switches I2C on in a part of the file that always applies
# (before any [section], or under [all]). A line inside another section, such
# as [none] or a model filter, does not count.
i2c_on_in_config() {
  awk '
    BEGIN { section = "all" }
    /^[[:space:]]*\[/ {
      line = $0; gsub(/[[:space:]]/, "", line)
      section = tolower(substr(line, 2, length(line) - 2)); next
    }
    section == "all" && /^[[:space:]]*dtparam=([^#]*,)?i2c_arm=on/ { found = 1 }
    END { exit found ? 0 : 1 }
  ' "$1"
}

REBOOT_NEEDED=false
if [[ -e /dev/i2c-1 ]]; then
  say "I2C is already enabled."
elif command -v raspi-config >/dev/null 2>&1; then
  say "Enabling I2C with raspi-config..."
  sudo raspi-config nonint do_i2c 0
else
  CONFIG=""
  for c in /boot/firmware/config.txt /boot/config.txt; do
    if [[ -f "${c}" ]]; then CONFIG="${c}"; break; fi
  done
  if [[ -z "${CONFIG}" ]]; then
    say "WARNING: no boot config.txt found. Enable I2C manually, then restart ${SERVICE}."
  else
    if ! i2c_on_in_config "${CONFIG}"; then
      say "Enabling I2C in ${CONFIG}..."
      # Written under [all] so an earlier [section] in the file cannot switch it off.
      printf '\n[all]\ndtparam=i2c_arm=on\n' | sudo tee -a "${CONFIG}" >/dev/null
    fi
    echo "i2c-dev" | sudo tee "/etc/modules-load.d/${APP}.conf" >/dev/null
    sudo modprobe i2c-dev 2>/dev/null || true
  fi
fi
if [[ ! -e /dev/i2c-1 ]]; then
  REBOOT_NEEDED=true
fi
getent group i2c >/dev/null 2>&1 || sudo groupadd --system i2c

# ---------------------------------------------------------------------------
# Step 4: install the program and its Python environment
# ---------------------------------------------------------------------------
say "Installing to ${INSTALL_DIR}..."
sudo mkdir -p "${INSTALL_DIR}"
if [[ ! -x "${VENV}/bin/python" ]]; then
  sudo python3 -m venv --system-site-packages "${VENV}"
fi
sudo touch "${VENV_MARK}"
sudo "${VENV}/bin/python" -m pip install --quiet --disable-pip-version-check 'luma.oled>=3.13,<4'
sudo "${VENV}/bin/python" -c 'import PIL, luma.oled.device' \
  || fail "The Python environment is missing the display libraries."

sudo install -m 0755 "${STAGE}/oled.py" "${INSTALL_DIR}/oled.py"

# INSTALL_DIR and RUN_USER were checked above, so they are safe to substitute.
sed -e "s|__INSTALL_DIR__|${INSTALL_DIR}|g" -e "s|__USER__|${RUN_USER}|g" \
  "${STAGE}/${SERVICE}" > "${STAGE}/${SERVICE}.out"
sudo install -m 0644 "${STAGE}/${SERVICE}.out" "${UNIT_DIR}/${SERVICE}"

# ---------------------------------------------------------------------------
# Step 5: start it
# ---------------------------------------------------------------------------
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE}"
sudo systemctl restart "${SERVICE}"

say "Installed. The display runs as user '${RUN_USER}'."
say "Status:  systemctl status ${SERVICE} --no-pager"
say "Logs:    journalctl -u ${SERVICE} -n 20 --no-pager"
if [[ "${REBOOT_NEEDED}" == "true" ]]; then
  say "I2C was just enabled and is not active yet. Reboot to bring the display up:"
  say "  sudo reboot"
fi
