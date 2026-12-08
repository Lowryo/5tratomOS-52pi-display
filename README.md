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

Then check that the pools still answer: a running service does not mean every pool was reached. The check below reads the `COINS` list from the program file the running service was started with (taken from the process itself, so folders with spaces and systemd overrides are handled; the service must be running, and `sudo` is used to read the process details), then asks each configured address the way the display does: numeric addresses only, no redirects, half a second per network step, two seconds per pool in all, at most 1 MB read, and the same rule for the worker count (a whole number from 0 to 1,000,000, read exactly). One pool's trouble does not stop the others being checked. It sends nothing to the panel and does not touch the running service.

```bash
OLED_PID="$(systemctl show -p MainPID --value 5tratum-oled.service)"
OLED_PY=""
if [ "${OLED_PID:-0}" -gt 0 ]; then
  # Read with sudo: /proc may hide another user's processes. A relative path is resolved
  # against the service's own working folder, not this shell's.
  OLED_PY="$(sudo cat "/proc/$OLED_PID/cmdline" | tr '\0' '\n' | grep 'oled\.py$' | tail -1)"
  case "$OLED_PY" in
    /*|"") ;;
    *) OLED_PY="$(sudo readlink "/proc/$OLED_PID/cwd")/$OLED_PY" ;;
  esac
fi
if [ -z "$OLED_PY" ]; then
  echo "The display service is not running, or its program could not be read; start it and try again."
else
echo "checking $OLED_PY"
python3 - <(sudo cat "$OLED_PY") <<'PY'
import ast, http.client, ipaddress, json, re, socket, sys, threading, time
from decimal import Decimal
from urllib.parse import urlsplit
tree = ast.parse(open(sys.argv[1]).read())
coins = next(ast.literal_eval(node.value) for node in tree.body
             if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "COINS")

def count(value):
    # Numbers are read exactly, so 2.9999999999999999 is not taken for 3.
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        # Range first: a value written as 1e1000000 is never turned into a huge integer.
        if not (value.is_finite() and 0 <= value <= 1_000_000 and value == value.to_integral_value()):
            return None
        value = int(value)
    elif isinstance(value, str) and re.fullmatch(r"\s*[0-9]{1,64}\s*", value):
        value = int(value)
    return value if isinstance(value, int) and 0 <= value <= 1_000_000 else None

def ask(url):
    started = time.monotonic()      # the clock starts where the display's does, before the address is checked
    parts = urlsplit(url)
    if parts.scheme != "http":
        return "NOT ASKED: only http addresses are read"
    try:
        ipaddress.ip_address(parts.hostname or "")
        port = parts.port or 80
    except ValueError:
        return "NOT ASKED: the address is not a numeric IP and port"
    connection = http.client.HTTPConnection(parts.hostname, port, timeout=0.5)
    cut = threading.Event()
    held = []           # the socket itself, kept here: the connection may let go of it once the reply starts

    def stop():          # the whole request gets 2 seconds, as on the display
        cut.set()
        for sock in held:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
    watchdog = threading.Timer(2.0, stop)
    watchdog.start()
    try:
        connection.connect()
        held.append(connection.sock)
        if cut.is_set():
            stop()
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        connection.request("GET", path, headers={"User-Agent": "oled", "Accept": "application/json", "Connection": "close"})
        reply = connection.getresponse()
        body = b""
        while len(body) <= 1_000_000 and not cut.is_set():
            chunk = reply.read1(65536)
            if not chunk:
                break
            body += chunk
        if reply.length and len(body) <= 1_000_000:     # the reply said how long it was and stopped short
            raise http.client.IncompleteRead(body, reply.length)
    except Exception as error:
        if cut.is_set():
            return "NO ANSWER IN TIME (the display gives a pool 2 s in all)"
        if isinstance(error, TimeoutError):
            return "NO ANSWER IN TIME (the display waits 0.5 s per step)"
        if isinstance(error, http.client.HTTPException):
            return f"ANSWERED, NOT USABLE: broken HTTP reply ({type(error).__name__})"
        return f"NO ANSWER ({type(error).__name__})"
    finally:
        watchdog.cancel()
        connection.close()
    if cut.is_set():
        return "NO ANSWER IN TIME (the display gives a pool 2 s in all)"
    if 300 <= reply.status < 400:
        return f"ANSWERED, NOT USABLE: HTTP {reply.status} redirect (the display does not follow redirects)"
    if reply.status != 200:
        return f"ANSWERED, NOT USABLE: HTTP {reply.status}"
    if len(body) > 1_000_000:
        return "ANSWERED, NOT USABLE: reply larger than 1 MB"
    try:
        data = json.loads(body.decode("utf-8"), parse_float=Decimal, parse_int=int)
    except ValueError:      # not UTF-8, or not JSON: the display rejects both
        return "ANSWERED, NOT USABLE: the reply is not JSON"
    workers = count(data.get("workers")) if isinstance(data, dict) else None
    if time.monotonic() - started > 2.0:     # judged after reading it, as the display does
        return "NO ANSWER IN TIME (the display gives a pool 2 s in all)"
    if workers is None:
        return "ANSWERED, NOT USABLE: no usable worker count"
    return f"OK, workers = {workers}"

for coin in coins:
    url = str(coin.get("base", "")) + "/api/pool"
    try:
        result = ask(url)
    except Exception as error:      # one pool's trouble never stops the others being checked
        result = f"NOT CHECKED ({type(error).__name__})"
    print(f"{coin.get('name', '?'):6} {url}  {result}")
PY
fi
```

`OK` means the reply passed this check's copy of the display's rules: the same request, limits and worker-count rule. `NO ANSWER` means nothing answered at that address, and `NO ANSWER IN TIME` that it did not answer within the display's limits. `ANSWERED, NOT USABLE` and `TOO SLOW` mean something answered but the display counts the pool as not answering. This is a close copy of the display's rules for reading a pool, not the display itself: if it says `OK` and the display still shows the pool as `n/a`, the display's own verdict is the one that counts.

On the display itself, the main page shows `ACTIVE: n`, and `(k n/a)` after the count means `k` pools gave no usable reply. The main page can be held off by an attack page: one 5tratMux reported as running, or one it has since stopped confirming (marked `NO UPDATE`). That page stays until the attack's end time or until 5tratMux says no attack is running, so after a restart the main page may take that long to return. The check above does not wait for it.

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
