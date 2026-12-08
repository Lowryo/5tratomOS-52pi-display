# 5tratumOS OLED Display

A status display for a Raspberry Pi running 5tratumOS, driven by a small 128x64 SSD1306 OLED such as the one in the 52Pi mini tower case.

It rotates through these pages every 8 seconds:

| Main | Network |
|---|---|
| ![Main page](docs/page-main.png) | ![Network page](docs/page-network.png) |
| Date, time and which pools have miners connected | IP address, Wi-Fi signal, link speed and network name |

| Mining (one per active pool) | Mux attack |
|---|---|
| ![Mining page](docs/page-mining.png) | ![Mux attack page](docs/page-mux.png) |
| Hashrate, workers, last share, best share, network difficulty | Takes over the screen while a 5tratMux attack is running |

The images above are rendered from the script with sample data.

A mining page only appears while that pool has at least one worker connected. The display dims between 23:00 and 07:00.

## What you need

- A Raspberry Pi running 5tratumOS (Raspberry Pi OS based), with internet access for the install
- A 128x64 **SSD1306** I2C OLED at address `0x3C` on I2C bus 1
- A normal user account with `sudo`

Wiring, if your display is not already fitted to the case:

| OLED pin | Raspberry Pi pin |
|---|---|
| VCC | 3.3V (pin 1) |
| GND | Ground (pin 6) |
| SDA | GPIO 2 / SDA (pin 3) |
| SCL | GPIO 3 / SCL (pin 5) |

Check your module's own markings first. An SH1106 panel (common on 1.3" modules) is not supported by this script.

## Install

Open a terminal on the Pi as your normal user and run:

```bash
curl -fsSL https://raw.githubusercontent.com/Lowryo/5tratomOS-52pi-display/main/install.sh | bash
```

That installs release `v1.1.0`. The installer downloads the program files from one fixed commit and checks them against SHA-256 values built into it, so nothing is installed if a file does not match.

Or download the repository and run the installer from it:

```bash
git clone https://github.com/Lowryo/5tratomOS-52pi-display.git
cd 5tratomOS-52pi-display
./install.sh
```

The installer:

1. installs the system packages it needs (`python3-venv`, `python3-pil`, `fonts-dejavu-core`, `iw`, `i2c-tools`)
2. enables I2C if it is not already on
3. puts `oled.py` in `/opt/5tratum-oled` with its own Python environment, so your system Python packages are left alone
4. installs and starts `5tratum-oled.service`, running as your user
5. checks that the service stays running and whether the panel answers at `0x3C`, and tells you the result

If the new version does not stay running, the installer puts back whatever was there before (or removes what it added on a first install) and exits with an error.

If I2C had to be enabled, reboot once when the installer tells you to.

The install folder must be one only root can change, because the installer runs Python from it with `sudo`. The default is fine. To use another folder, set `OLED_INSTALL_DIR=/some/root-owned/folder` before the command; the installer refuses a folder, or an existing Python environment, that another account could have altered. It also refuses a `venv` folder it did not create itself. If an earlier version of this installer made it, add `OLED_ADOPT_VENV=1` to take it over (the same setting lets the uninstaller remove it).

If another display service is running or enabled (`oled.service` or the older `5tratom-display.service`), the installer stops and tells you how to disable it first. Two programs must not write to the same panel, so the installed service is also set to conflict with those two: starting one stops the other.

## Check it is running

```bash
systemctl status 5tratum-oled.service --no-pager
journalctl -u 5tratum-oled.service -n 20 --no-pager
```

The script only writes to the log when something goes wrong, so an empty log is normal.

To confirm the Pi can see the panel (you should see `3c` in the grid):

```bash
i2cdetect -y 1
```

## Settings

The settings are constants at the top of `/opt/5tratum-oled/oled.py`:

| Setting | Default | Meaning |
|---|---|---|
| `I2C_ADDR` | `0x3C` | I2C address of the panel |
| `PAGE_SECONDS` | `8.0` | Seconds each page is shown |
| `NIGHT_START_HOUR` / `NIGHT_END_HOUR` | `23` / `7` | Hours between which the display is dimmed (the range may cross midnight; equal values turn dimming off) |
| `COINS` | BCH2, BCH, BTC, DGB, PPC, 5TRAT | Pools to poll and their local API addresses (numeric IP addresses only, see below) |
| `TITLE` | `5TRATUMOS` | Heading on the main page |

Every address in `COINS` (and the 5tratMux address) must be a numeric IP address such as `127.0.0.1`, not a host name such as `localhost` or `pool.local`. The display never looks a name up, so a slow or broken name service cannot hold it up; a pool given by name is shown as not answering. Versions before v1.1.0 accepted names, so check this if you copy settings over from an older install.

After editing, restart the service:

```bash
sudo systemctl restart 5tratum-oled.service
```

Then check that the pools still answer: a running service does not mean every pool was reached. From v1.1.0 the display itself is the check. On the main page, `ACTIVE: n` counts the pools with miners connected, and `(k n/a)` after it means `k` pools gave no reply the display could use. If `(k n/a)` appears, look at each `COINS` entry: a pool written as a host name instead of a numeric address is never asked, and a pool whose API is down, at another port, or answering with something other than its usual reply counts as not answering.

Versions before v1.1.0 (v1.0.1, for example, if an install was rolled back to it) do not show `(k n/a)`, so there a missing count proves nothing. Check each pool directly instead, on the Pi itself and with each `COINS` address exactly as written there (the defaults are loopback addresses, which only the Pi can reach), for example:

```bash
curl -fsS --noproxy '*' -m 2 http://127.0.0.1:21212/api/pool; echo
```

`--noproxy '*'` makes the request go straight to the pool, as the display's does, `-m 2` gives up after two seconds as the display does, and `-fsS` prints an error for a refused connection or an HTTP error. Expect a short JSON reply with a `workers` number. This shows that the pool answers; it does not prove the older version accepts the reply.

The 5tratMux address (`MUX_STATUS_URL` in `oled.py`) also has to be a numeric IP address from v1.1.0. From the next release, the main page shows `NO MUX` after the date when 5tratMux has not given a reply the display could use for 30 seconds (counted from start-up until the first one): while it shows, an attack could not reach the screen. The journal says when that starts and when 5tratMux is being read again. In earlier versions the display looks the same with 5tratMux unreachable as with 5tratMux reachable and no attack running. Check it on the Pi with its address as written, for example:

```bash
MUX_REPLY="$(curl -fsS --noproxy '*' -m 15 'http://127.0.0.1:21222/api/status?compact=1')" && printf '%s' "$MUX_REPLY" | python3 -c 'import json, sys; d = json.load(sys.stdin); print("aiAttack:", d.get("aiAttack") if isinstance(d, dict) else "reply is JSON but not an object, so the display cannot use it")'
```

An error from `curl` means either no answer (it names the connection problem) or an HTTP error such as 404, which usually means a wrong address or path; the reply is then not checked further. An error from `python3` means 5tratMux answered but the reply is not JSON; JSON that is not an object (a list, say) is reported as such. Otherwise the line shows the `aiAttack` part of the reply, which is the part the display reads: an object (with `"active": false` when no attack is running) is what the display expects, and `None` means that part is missing. Like the pool check, this shows what 5tratMux sends; it is not the display's own verdict.

The main page appears within a minute of a restart once the panel is ready, with two exceptions. If the panel does not answer on the I2C bus, the service keeps trying for up to five minutes before starting again, and nothing is shown meanwhile: that is a display or wiring problem, not a pool one (`journalctl -u 5tratum-oled.service` says "display not answering"). And an attack page can hold the screen: one 5tratMux reported as running, or one it has since stopped confirming (marked `NO UPDATE`), until the attack's end time or until 5tratMux says no attack is running. Read the pool count once the main page is back, and only after any install, rollback or edit has finished and the service has restarted.

Running the installer again replaces `oled.py`, so keep a note of any changes you make.

## Uninstall

```bash
curl -fsSL https://raw.githubusercontent.com/Lowryo/5tratomOS-52pi-display/main/uninstall.sh | bash
```

or `./uninstall.sh` from a downloaded copy. This removes the service and the files the installer put in `/opt/5tratum-oled`. I2C is left enabled.

## Troubleshooting

| Symptom | Things to check |
|---|---|
| Blank screen | `i2cdetect -y 1` shows `3c`; wiring; reboot if I2C was only just enabled |
| Garbled or shifted picture | The panel is probably an SH1106, not an SSD1306 |
| Log says `display not answering at 0x3C` | The Pi cannot reach the panel. The script keeps checking for 5 minutes, then the service starts it again, so the display comes up by itself once the panel is reachable |
| Log says `display write failed` | The panel dropped off the bus while running. The script exits and the service restarts it 5 seconds later with a fresh panel setup |
| Service shows `failed` | It crashed 10 times within a minute and systemd stopped retrying. Read the log, fix the cause, then `sudo systemctl restart 5tratum-oled.service` |
| No mining pages | A pool page only shows while that pool reports at least one worker |
| Wi-Fi shows `--` | The Pi is on Ethernet, or `iw` could not read the link |

## Files

| File | Purpose |
|---|---|
| `oled.py` | The display program |
| `5tratum-oled.service` | systemd unit template used by the installer |
| `install.sh` | Installer |
| `uninstall.sh` | Uninstaller |
| `tools/update-checksums.sh` | Maintainer script that keeps the installer's checksums in step |

## Releasing (maintainers)

`install.sh` downloads `oled.py` and `5tratum-oled.service` from the commit named in `PINNED_COMMIT` and checks them against the SHA-256 values it carries. A release is therefore two steps:

1. Merge the change to `oled.py` or `5tratum-oled.service`, and note the resulting commit on `main`.
2. In a second change, set `PINNED_COMMIT` in `install.sh` to that commit, update `RELEASE` and the version named in this README, run `tools/update-checksums.sh`, and merge.

`tools/update-checksums.sh --check` exits non-zero if the checksums do not match the local files or the pinned commit. Tagging the second commit with the release name is good practice but the installer does not depend on it.
