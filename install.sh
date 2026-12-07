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

# The release this installer belongs to. In download mode the other files are
# fetched from the exact commit named in PINNED_COMMIT (a commit never changes)
# and must match the checksums below, so everything that gets installed is tied
# to this one script. tools/update-checksums.sh rewrites the two SHA256 lines
# and checks them against that commit.
RELEASE="v1.0.1"
PINNED_COMMIT="a55105ba19d481434a6e7eb0f184ae6834b5ce53"
SHA256_OLED_PY="8bbfd9eb7c0c9a430128fb3d6185b606e6bb9cc8d257baeaf7d221af7e56d12e"
SHA256_SERVICE="49b060dea53f8b3e97d7553b1658666b27e41b92956e038280119b277c1e6bee"

DEFAULT_INSTALL_DIR="/opt/${APP}"
INSTALL_DIR="${OLED_INSTALL_DIR:-${DEFAULT_INSTALL_DIR}}"
UNIT_DIR="${OLED_UNIT_DIR:-/etc/systemd/system}"
REPO_RAW="${OLED_REPO_RAW:-https://raw.githubusercontent.com/Lowryo/5tratomOS-52pi-display/${PINNED_COMMIT}}"
I2C_DEV="${OLED_I2C_DEV:-/dev/i2c-1}"
START_WAIT="${OLED_START_WAIT:-12}"
FILES=(oled.py "${SERVICE}")

say()  { echo "[${APP}] $*"; }
fail() { echo "[${APP}] ERROR: $*" >&2; exit 1; }

# Paths end up inside a systemd unit, so keep them to plain characters.
SAFE_PATH='^/[A-Za-z0-9._/ -]*[A-Za-z0-9._-]$'
[[ "${INSTALL_DIR}" =~ ${SAFE_PATH} ]] \
  || fail "Install folder '${INSTALL_DIR}' must be an absolute path using only letters, digits, spaces and . _ - /"
[[ "${UNIT_DIR}" =~ ${SAFE_PATH} ]] \
  || fail "Unit folder '${UNIT_DIR}' must be an absolute path using only letters, digits, spaces and . _ - /"

[[ "${START_WAIT}" =~ ^[0-9]+$ ]] || fail "OLED_START_WAIT must be a whole number of seconds."

VENV="${INSTALL_DIR}/venv"
VENV_MARK="${VENV}/.created-by-${APP}"

# Succeeds only when the path and every folder above it are real folders (no
# symbolic links) that belong to root and cannot be written by group or others.
# Files in such a place are safe to run with sudo; anywhere else, another
# account could have swapped them. Links are refused because the folders above
# a link's target would otherwise go unchecked.
root_controlled() {
  local p="$1" owner mode
  while :; do
    if [[ -L "${p}" ]]; then
      echo "${p} is a symbolic link (give the real path instead)"; return 1
    fi
    if [[ -e "${p}" ]]; then
      owner="$(stat -c '%u' "${p}")"
      mode="$(stat -c '%a' "${p}")"
      if [[ "${owner}" != "0" ]]; then
        echo "${p} is not owned by root"; return 1
      fi
      if (( (8#${mode} & 8#022) != 0 )); then
        echo "${p} can be written by group or others"; return 1
      fi
    fi
    [[ "${p}" == "/" ]] && break
    p="$(dirname "${p}")"
  done
}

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
# (running now, or enabled and so able to start again later or at boot).
# The installed unit also declares Conflicts= with these, so systemd keeps
# them apart afterwards as well.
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
# Only install into, and only run Python from, a place root controls
# ---------------------------------------------------------------------------
if ! reason="$(root_controlled "${INSTALL_DIR}")"; then
  fail "Cannot install to ${INSTALL_DIR}: ${reason}.
  Use a folder that only root can change, such as the default ${DEFAULT_INSTALL_DIR}."
fi
if ! reason="$(root_controlled "${UNIT_DIR}")"; then
  fail "Cannot install the service into ${UNIT_DIR}: ${reason}."
fi
ADOPT_VENV=false
if [[ -L "${VENV}" ]]; then
  fail "${VENV} is a symbolic link. The Python environment must be a real folder inside ${INSTALL_DIR}."
fi
if [[ -e "${VENV}" ]]; then
  # The marker file is the only proof that this installer made the environment.
  if [[ ! -f "${VENV_MARK}" ]]; then
    if [[ "${OLED_ADOPT_VENV:-0}" == "1" && -f "${VENV}/pyvenv.cfg" ]]; then
      say "Taking over ${VENV} because OLED_ADOPT_VENV=1 says it belongs to this program."
      ADOPT_VENV=true
    else
      fail "${VENV} already exists and carries no marker from this installer.
  If an earlier version of this installer created it, run again with OLED_ADOPT_VENV=1 to take it over.
  Otherwise choose a different folder with OLED_INSTALL_DIR=<folder>."
    fi
  fi
  foreign="$(sudo find "${VENV}" \( ! -user root -o \( ! -type l -perm /022 \) \) -print -quit)"
  if [[ -n "${foreign}" ]]; then
    fail "${VENV} contains files that are not root-only (for example ${foreign}).
  Remove that folder or choose a different one with OLED_INSTALL_DIR=<folder>."
  fi
fi

# ---------------------------------------------------------------------------
# Staging folder, and putting things back if the install fails part-way
# ---------------------------------------------------------------------------
LOCK_DIR="/run/${APP}.lock"
HAVE_LOCK=false
STAGE="$(mktemp -d)"
CHANGED=false
CREATED_DIR=false
CREATED_VENV=false
HAD_OLED=false
HAD_UNIT=false
WAS_ENABLED=false
WAS_ENABLED_RUNTIME=false
WAS_ACTIVE=false

# Ask systemd for one property of the service. An answer is required: a failed
# or empty query is never read as "stopped".
unit_property() {
  local value
  value="$(systemctl show --property="$1" --value "${SERVICE}" 2>/dev/null)" || return 1
  [[ -n "${value}" ]] || return 1
  echo "${value}"
}

service_confirmed_stopped() {
  local state
  state="$(unit_property ActiveState)" || return 1
  [[ "${state}" == "inactive" || "${state}" == "failed" ]]
}

# Undo what this run changed to the program and the service. (System packages
# and the I2C setting are left as installed.) Every step is checked. If a file
# cannot be put back, the service is left alone rather than restarted on a
# half-restored program, and the saved copies are kept.
roll_back() {
  local files_ok=true ok=true
  say "The install did not complete; putting the program and service back as they were..."
  if [[ "${HAD_UNIT}" == "true" ]]; then
    sudo install -m 0644 "${STAGE}/previous.service" "${UNIT_DIR}/${SERVICE}" || files_ok=false
    if [[ "${HAD_OLED}" == "true" ]]; then
      sudo install -m 0755 "${STAGE}/previous-oled.py" "${INSTALL_DIR}/oled.py" || files_ok=false
    else
      sudo rm -f "${INSTALL_DIR:?}/oled.py" || files_ok=false
    fi
    if [[ "${files_ok}" == "true" ]]; then
      sudo systemctl daemon-reload || files_ok=false
    fi
    if [[ "${files_ok}" != "true" ]]; then
      say "WARNING: the previous files could not all be restored, so the service was left as it is."
      ok=false
    else
      # Start from "not enabled", then put back exactly the kind of
      # enablement that was there (persistent, or for this boot only).
      sudo systemctl disable "${SERVICE}" >/dev/null 2>&1 || ok=false
      if [[ "${WAS_ENABLED}" == "true" ]]; then
        sudo systemctl enable "${SERVICE}" >/dev/null 2>&1 || ok=false
      elif [[ "${WAS_ENABLED_RUNTIME}" == "true" ]]; then
        sudo systemctl enable --runtime "${SERVICE}" >/dev/null 2>&1 || ok=false
      fi
      if [[ "${WAS_ACTIVE}" == "true" ]]; then
        sudo systemctl restart "${SERVICE}" || ok=false
      else
        sudo systemctl stop "${SERVICE}" || ok=false
      fi
    fi
  else
    # First install: stop the new service, and remove its files only once
    # systemd positively confirms it is no longer running.
    local disabled=true
    sudo systemctl disable --now "${SERVICE}" >/dev/null 2>&1 || disabled=false
    if ! service_confirmed_stopped; then
      say "WARNING: could not confirm that ${SERVICE} has stopped, so its files were left in place."
      ok=false
    elif [[ "${disabled}" != "true" ]]; then
      say "WARNING: could not switch off start-at-boot for ${SERVICE}, so its files were left in place."
      ok=false
    else
      sudo rm -f "${UNIT_DIR:?}/${SERVICE:?}" || ok=false
      sudo systemctl daemon-reload || ok=false
      if [[ "${HAD_OLED}" == "true" ]]; then
        sudo install -m 0755 "${STAGE}/previous-oled.py" "${INSTALL_DIR}/oled.py" || ok=false
      else
        sudo rm -f "${INSTALL_DIR:?}/oled.py" || ok=false
      fi
      if [[ "${CREATED_VENV}" == "true" ]]; then
        sudo rm -rf "${INSTALL_DIR:?}/venv" || ok=false
      fi
      if [[ "${CREATED_DIR}" == "true" ]]; then
        sudo rmdir "${INSTALL_DIR}" 2>/dev/null || true
      fi
    fi
  fi
  if [[ "${ok}" == "true" ]]; then
    if [[ "${HAD_UNIT}" == "true" ]]; then
      say "The previous program and service are back in place, in the state they were in before."
    else
      say "The program and service from this install were removed."
    fi
    return 0
  fi
  say "WARNING: not everything could be put back."
  return 1
}

finish() {
  local code=$?
  set +e
  local keep_stage=false
  if [[ ${code} -ne 0 && "${CHANGED}" == "true" ]]; then
    roll_back || keep_stage=true
  fi
  if [[ "${keep_stage}" == "true" ]]; then
    say "The saved copies of the previous files were kept in ${STAGE}"
  elif ! rm -rf "${STAGE:?}"; then
    say "WARNING: could not remove the temporary folder ${STAGE}"
    [[ ${code} -eq 0 ]] && code=1
  fi
  if [[ "${HAVE_LOCK}" == "true" ]] && ! sudo rmdir "${LOCK_DIR}"; then
    say "WARNING: could not remove the lock ${LOCK_DIR}; remove it with: sudo rmdir ${LOCK_DIR}"
    [[ ${code} -eq 0 ]] && code=1
  fi
  exit "${code}"
}
trap finish EXIT

# ---------------------------------------------------------------------------
# One install or uninstall at a time
# ---------------------------------------------------------------------------
if sudo mkdir "${LOCK_DIR}" 2>/dev/null; then
  HAVE_LOCK=true
else
  fail "Another install or uninstall of ${APP} is running (${LOCK_DIR} exists).
  If that is not the case, remove it with: sudo rmdir ${LOCK_DIR}"
fi

# ---------------------------------------------------------------------------
# Step 1: collect the files into the staging folder (nothing is installed yet)
# ---------------------------------------------------------------------------
SRC_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [[ -n "${SRC_DIR}" && -f "${SRC_DIR}/oled.py" && -f "${SRC_DIR}/${SERVICE}" ]]; then
  say "Using the files next to install.sh (${SRC_DIR})"
  for f in "${FILES[@]}"; do cp "${SRC_DIR}/${f}" "${STAGE}/${f}"; done
else
  say "Downloading release ${RELEASE} from GitHub..."
  command -v curl >/dev/null 2>&1 || fail "curl is not installed (sudo apt-get install curl)."
  for f in "${FILES[@]}"; do
    curl -fsSL "${REPO_RAW}/${f}" -o "${STAGE}/${f}" || fail "Could not download ${f}."
  done
  printf '%s  %s\n%s  %s\n' \
    "${SHA256_OLED_PY}" "${STAGE}/oled.py" \
    "${SHA256_SERVICE}" "${STAGE}/${SERVICE}" > "${STAGE}/SHA256SUMS"
  sha256sum --check --quiet "${STAGE}/SHA256SUMS" \
    || fail "A downloaded file does not match release ${RELEASE}; nothing was installed."
  say "Downloaded files match release ${RELEASE}."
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

if [[ -e "${I2C_DEV}" ]]; then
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
getent group i2c >/dev/null 2>&1 || sudo groupadd --system i2c

# Is the panel there? (A quick address check; it does not change the display.)
PANEL="unknown"
if [[ ! -e "${I2C_DEV}" ]]; then
  PANEL="no-bus"
elif command -v i2cdetect >/dev/null 2>&1; then
  if sudo i2cdetect -y 1 0x3c 0x3c 2>/dev/null | grep -Eq '^30:.*(3c|UU)'; then
    PANEL="found"
  else
    PANEL="missing"
  fi
fi

# ---------------------------------------------------------------------------
# Step 4: install the program and its Python environment
# ---------------------------------------------------------------------------
say "Installing to ${INSTALL_DIR}..."
if [[ -f "${INSTALL_DIR}/oled.py" ]]; then
  cp "${INSTALL_DIR}/oled.py" "${STAGE}/previous-oled.py"
  HAD_OLED=true
fi
if [[ -e "${UNIT_DIR}/${SERVICE}" || -L "${UNIT_DIR}/${SERVICE}" ]]; then
  # The existing unit is saved so it can be put back if this upgrade fails.
  # Only a plain, root-only file is trusted for that.
  if [[ -L "${UNIT_DIR}/${SERVICE}" || ! -f "${UNIT_DIR}/${SERVICE}" ]] \
     || [[ "$(stat -c '%u' "${UNIT_DIR}/${SERVICE}")" != "0" ]] \
     || (( (8#$(stat -c '%a' "${UNIT_DIR}/${SERVICE}") & 8#022) != 0 )); then
    fail "${UNIT_DIR}/${SERVICE} is not a plain file that only root can change.
  Remove it (sudo systemctl disable --now ${SERVICE}; sudo rm ${UNIT_DIR}/${SERVICE}) and run this again."
  fi
  cp "${UNIT_DIR}/${SERVICE}" "${STAGE}/previous.service"
  HAD_UNIT=true
  # The state to return to if this upgrade fails. It has to be known: a failed
  # query must not be mistaken for "disabled" or "stopped".
  prev_enabled="$(unit_property UnitFileState)" \
    || fail "Could not read the current state of ${SERVICE} from systemd; the program and service were not changed."
  prev_active="$(unit_property ActiveState)" \
    || fail "Could not read the current state of ${SERVICE} from systemd; the program and service were not changed."
  case "${prev_enabled}" in
    enabled) WAS_ENABLED=true ;;
    enabled-runtime) WAS_ENABLED_RUNTIME=true ;;
  esac
  case "${prev_active}" in active|activating|reloading) WAS_ACTIVE=true ;; esac
fi

CHANGED=true
if [[ ! -d "${INSTALL_DIR}" ]]; then
  CREATED_DIR=true
  sudo mkdir -p "${INSTALL_DIR}"
fi
if ! reason="$(root_controlled "${INSTALL_DIR}")"; then
  fail "Cannot install to ${INSTALL_DIR}: ${reason}."
fi
if [[ ! -e "${VENV}" ]]; then
  # A brand-new environment: the marker goes in before it is built, so an
  # interrupted install leaves a folder this installer still recognises.
  CREATED_VENV=true
  sudo mkdir -p "${VENV}"
  sudo touch "${VENV_MARK}"
fi
if [[ ! -x "${VENV}/bin/python" ]]; then
  # Build (or rebuild in place) the environment. One that existed before this
  # run is never deleted by a failed install.
  sudo python3 -m venv --system-site-packages "${VENV}"
fi
sudo "${VENV}/bin/python" -m pip install --quiet --disable-pip-version-check 'luma.oled>=3.13,<4'
sudo "${VENV}/bin/python" -c 'import PIL, luma.oled.device' \
  || fail "The Python environment is missing the display libraries."

sudo install -m 0755 "${STAGE}/oled.py" "${INSTALL_DIR}/oled.py"

# INSTALL_DIR and RUN_USER were checked above, so they are safe to substitute.
sed -e "s|__INSTALL_DIR__|${INSTALL_DIR}|g" -e "s|__USER__|${RUN_USER}|g" \
  "${STAGE}/${SERVICE}" > "${STAGE}/${SERVICE}.out"
sudo install -m 0644 "${STAGE}/${SERVICE}.out" "${UNIT_DIR}/${SERVICE}"

# ---------------------------------------------------------------------------
# Step 5: start it, and make sure it stays up
# ---------------------------------------------------------------------------
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE}"
sudo systemctl restart "${SERVICE}"

# The same process must still be running after the wait: a service that is
# crash-looping can look "active" at any one moment.
say "Checking that the service stays running..."
pid_before="$(unit_property MainPID || echo 0)"
sleep "${START_WAIT}"
pid_after="$(unit_property MainPID || echo 0)"
if ! systemctl is-active --quiet "${SERVICE}" \
   || [[ "${pid_before}" == "0" || "${pid_before}" != "${pid_after}" ]]; then
  sudo journalctl -u "${SERVICE}" -n 15 --no-pager 2>/dev/null || true
  fail "${SERVICE} did not stay running (its last log lines are above)."
fi

if [[ "${ADOPT_VENV}" == "true" ]]; then
  sudo touch "${VENV_MARK}"
fi

say "Installed. The service is running as user '${RUN_USER}'."
case "${PANEL}" in
  found)
    say "The panel answered at 0x3C, so the display should be showing now." ;;
  missing)
    say "WARNING: no panel answered at 0x3C. Check the wiring and that it is an SSD1306."
    say "The service keeps looking for it, so the display will start once the panel is reachable." ;;
  no-bus)
    say "I2C was just enabled and is not active yet. Reboot to bring the display up:"
    say "  sudo reboot" ;;
  *)
    say "Could not check for the panel; look at the display to confirm it is working." ;;
esac
say "Status:  systemctl status ${SERVICE} --no-pager"
say "Logs:    journalctl -u ${SERVICE} -n 20 --no-pager"
