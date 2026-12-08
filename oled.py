#!/usr/bin/env python3
import os
import re
import sys
import time
import json
import math
import datetime
import signal
import subprocess
import threading
import queue
import contextlib
import socket
import http.client
import ipaddress
from decimal import Decimal
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont
from luma.core.interface.serial import i2c
from luma.oled.device import ssd1306

I2C_ADDR = 0x3C

PAGE_SECONDS = 8.0
REFRESH_DAY = 0.75
REFRESH_NIGHT = 1.6
NIGHT_START_HOUR = 23
NIGHT_END_HOUR = 7
HTTP_TIMEOUT = 0.5          # per socket operation, pool APIs
HTTP_TOTAL_SECONDS = 2.0    # whole request, pool APIs
HTTP_MAX_BYTES = 1_000_000  # largest reply accepted from a pool
MUX_HTTP_MAX_BYTES = 8_000_000  # 5tratMux only: its status is over 1.5 MB; this leaves room to grow
MUX_ATTACK_FIELDS = ("active", "endsAt", "targetId", "targetName", "awardedHashrate", "compatibleHashrate")
MINING_POLL_SECONDS = 5.0
NETWORK_POLL_SECONDS = 5.0
INIT_RETRY_SECONDS = 5.0
INIT_WAIT_SECONDS = 300.0

TITLE = "5TRATUMOS"

COINS = [
    {"name": "BCH2", "base": "http://127.0.0.1:21223"},
    {"name": "BCH",  "base": "http://127.0.0.1:21212"},
    {"name": "BTC",  "base": "http://127.0.0.1:21215"},
    {"name": "DGB",  "base": "http://127.0.0.1:21213"},
    {"name": "PPC",  "base": "http://127.0.0.1:21220"},
    # 5TRAT / 5tratSmack: polled like every other pool, shown last.
    {"name": "5TRAT", "base": "http://127.0.0.1:21226"},
]

MINING_PATH = "/api/pool"


def load_font(size=12):
    for p in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default()


FONT = load_font(12)
FONT_S = load_font(10)

_log_last = {}


# Journal lines are handed to one writer thread through a small queue, so a
# slow, full or closed journal pipe can never hold up or stop the display. If
# the queue is full the line is dropped. The writer uses the raw descriptor,
# never Python's buffered sys.stderr: nothing is ever left in that buffer, so
# stopping the program never waits on, or fails because of, the journal.
LOG_FD = 2
_log_queue = queue.Queue(maxsize=32)
_log_writer = None
_log_writer_lock = threading.Lock()
_log_written = threading.Condition()
_log_lines_done = 0         # lines the writer has finished with (written or failed)


def _write_log_lines():
    global _log_lines_done
    while True:
        line = _log_queue.get()
        with contextlib.suppress(Exception):    # a journal that cannot be written to is not the display's problem
            data = (line + "\n").encode("utf-8", "replace")
            while data:
                data = data[os.write(LOG_FD, data):]
        with _log_written:
            _log_lines_done += 1
            _log_written.notify_all()


def _start_log_writer():
    """Start the writer once. The reference is kept only after it has started,
    so a failed start is tried again on the next line."""
    global _log_writer
    if _log_writer is not None:
        return
    with _log_writer_lock:
        if _log_writer is None:
            writer = threading.Thread(target=_write_log_lines, name="log-writer", daemon=True)
            writer.start()
            _log_writer = writer


def emit(msg):
    """Queue one journal line without waiting. Never raises."""
    with contextlib.suppress(Exception):
        _start_log_writer()
    with contextlib.suppress(Exception):
        _log_queue.put_nowait(f"oled: {msg}")


def log(key, msg, every=60.0):
    """Write to the journal (stderr), at most once per `every` seconds per key."""
    now = time.monotonic()
    if now - _log_last.get(key, -1e9) >= every:
        _log_last[key] = now
        emit(msg)


def _on_term(signum, frame):
    # Exit through Python so luma's exit hook blanks the panel on stop/shutdown.
    raise SystemExit(0)


signal.signal(signal.SIGTERM, _on_term)
signal.signal(signal.SIGINT, _on_term)


GIVE_UP_LOG_WAIT = 1.0     # seconds the last journal line may take before exiting anyway


def give_up(msg):
    """Log and exit non-zero. The service manager starts a fresh process, which
    is the only way the panel gets its full setup again. The message is best
    effort: the exit happens within GIVE_UP_LOG_WAIT whether or not the journal
    takes it."""
    with contextlib.suppress(Exception):
        with _log_written:
            target = _log_lines_done + _log_queue.qsize() + 1
        emit(msg)
        deadline = time.monotonic() + GIVE_UP_LOG_WAIT
        with _log_written:
            while _log_lines_done < target and time.monotonic() < deadline:
                _log_written.wait(max(0.0, deadline - time.monotonic()))
    raise SystemExit(1)


def init_device():
    """Open the panel, waiting up to INIT_WAIT_SECONDS for it to answer.

    The bus is opened once and probed until the panel responds, and the driver
    object is created only after that, so a missing panel leaves nothing behind
    on each attempt. If the panel never answers, exit and let the service
    restart the process.
    """
    deadline = time.monotonic() + INIT_WAIT_SECONDS
    bus = None
    while True:
        try:
            if bus is None:
                bus = i2c(port=1, address=I2C_ADDR)
            bus.command(0xAE)  # "display off": harmless, and proves the panel answers
            break
        except Exception as e:
            log("init", f"display not answering at 0x{I2C_ADDR:02X} on i2c-1 ({e!r}); waiting")
            if time.monotonic() >= deadline:
                if bus is not None:
                    try:
                        bus.cleanup()
                    except Exception:
                        pass
                give_up(f"no display after {INIT_WAIT_SECONDS:.0f} s; exiting so the service can start again")
            time.sleep(INIT_RETRY_SECONDS)
    try:
        return ssd1306(bus, width=128, height=64)
    except Exception as e:
        give_up(f"display setup failed ({e!r}); exiting so the service can start again")


device = init_device()

img = Image.new("1", (128, 64))
draw = ImageDraw.Draw(img)


def run(cmd: str) -> str:
    try:
        return subprocess.check_output(cmd, shell=True, stderr=subprocess.DEVNULL, timeout=2).decode().strip()
    except Exception:
        return ""


def now_local():
    return datetime.datetime.now()


def is_night(dt=None) -> bool:
    dt = dt or now_local()
    h = dt.hour
    if NIGHT_START_HOUR == NIGHT_END_HOUR:
        return False
    if NIGHT_START_HOUR < NIGHT_END_HOUR:
        return NIGHT_START_HOUR <= h < NIGHT_END_HOUR
    return (h >= NIGHT_START_HOUR) or (h < NIGHT_END_HOUR)


def safe_contrast(night: bool):
    try:
        device.contrast(20 if night else 255)
    except Exception:
        pass


def clear():
    draw.rectangle((0, 0, 127, 63), outline=0, fill=0)


def center_text(y, text, font=FONT):
    w = draw.textlength(text, font=font)
    x = int((128 - w) / 2)
    draw.text((x, y), text, font=font, fill=255)


def wifi_bars_from_dbm(dbm):
    if dbm is None:
        return "--"
    if dbm >= -55:
        return "▂▃▄▆█"
    if dbm >= -65:
        return "▂▃▄▆░"
    if dbm >= -75:
        return "▂▃▄░░"
    if dbm >= -85:
        return "▂▃░░░"
    return "▂░░░░"


def fmt_ths(v):
    try:
        return f"{float(v):0.1f}"
    except Exception:
        return "--.-"


def fmt_ls(seconds):
    if seconds is None:
        return "--"
    try:
        s = int(seconds)
    except Exception:
        return "--"
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s//60}m"
    return f"{s//3600}h"


UNIT_MULTIPLIERS = {"": 1, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15, "E": 1e18}


def compact_num(v, max_chars=6):
    if v is None:
        return "--"
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return "--"
        s2 = s.replace(" ", "").replace("/s", "")
        if any(u in s2.upper() for u in ("K", "M", "G", "T", "P")) and len(s2) <= max_chars:
            return s2[:max_chars]
        try:
            v = float(s2)  # plain or scientific notation
        except ValueError:
            m = re.search(r"([0-9]+(?:\.[0-9]+)?)([KMGTPE])?", s2, re.IGNORECASE)
            if not m:
                return s2[:max_chars]
            try:
                v = float(m.group(1)) * UNIT_MULTIPLIERS[(m.group(2) or "").upper()]
            except Exception:
                return s2[:max_chars]
    try:
        n = float(v)
    except Exception:
        s = str(v).strip()
        return s[:max_chars] if s else "--"
    if not math.isfinite(n):
        return "--"
    if n == 0:
        return "0"
    sign = "-" if n < 0 else ""
    n = abs(n)
    units = list(UNIT_MULTIPLIERS.items())
    idx = 0
    for i, (_, mult) in enumerate(units):
        if n >= mult:
            idx = i
    # 999.96K would round up to "1000K"; show it in the next unit instead.
    if round(n / units[idx][1]) >= 1000 and idx < len(units) - 1:
        idx += 1
    suf, mult = units[idx]
    scaled = n / mult
    # Use as many decimals as fit; drop decimals, never the unit.
    out = ""
    for decimals in (2, 1, 0):
        num = f"{scaled:.{decimals}f}"
        if decimals:
            num = num.rstrip("0").rstrip(".")
        out = f"{sign}{num}{suf}"
        if len(out) <= max_chars:
            return out
    return out


def safe_display():
    try:
        device.display(img)
    except Exception as e:
        # A panel that dropped off the bus comes back switched off and without
        # its setup, and a frame write does not restore either. Start again
        # from a fresh process instead of writing to a blank panel.
        give_up(f"display write failed ({e!r}); exiting so the service can start again")


def icon_ip(x, y):
    draw.rectangle((x, y + 2, x + 10, y + 8), outline=255, fill=0)
    draw.polygon([(x, y + 5), (x + 3, y + 2), (x + 3, y + 8)], outline=255, fill=0)
    draw.point((x + 8, y + 5), fill=255)


def icon_wifi(x, y):
    for i, h in enumerate((2, 4, 6, 8)):
        draw.rectangle((x + i * 3, y + 10 - h, x + i * 3 + 2, y + 10), outline=255, fill=255)


def icon_pick(x, y):
    draw.line((x + 1, y + 9, x + 7, y + 3), fill=255)
    draw.line((x + 6, y + 2, x + 10, y + 6), fill=255)
    draw.line((x + 6, y + 2, x + 2, y + 2), fill=255)


def boot_animation():
    for i in range(0, 101, 10):
        clear()
        center_text(0, TITLE, FONT)
        draw.text((0, 18), "Starting", font=FONT_S, fill=255)
        draw.rectangle((16, 40, 112, 52), outline=255, fill=0)
        fill_w = int(94 * (i / 100.0))
        if fill_w > 0:
            draw.rectangle((17, 41, 17 + fill_w, 51), outline=255, fill=255)
        draw.text((0, 54), f"{i:>3}%", font=FONT_S, fill=255)
        safe_display()
        time.sleep(0.07)
    time.sleep(0.15)


def get_ip():
    for iface in ("eth0", "wlan0"):
        ip = run(f"ip -4 addr show {iface} | awk '/inet /{{print $2}}' | cut -d/ -f1 | head -n1")
        if ip:
            return ip
    ip = run("hostname -I | awk '{print $1}'")
    return ip if ip else "no-ip"


def get_wifi_info():
    iface = run("ls /sys/class/net | grep -E '^wlan' | head -n1")
    if not iface:
        return False, None, "", ""
    out = run(f"iw dev {iface} link 2>/dev/null")
    if not out or "Not connected" in out:
        return False, None, "", ""
    sig_dbm = None
    rate = ""
    ssid = ""
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("SSID:"):
            ssid = line.split("SSID:", 1)[1].strip()
        if line.startswith("signal:"):
            m = re.search(r"(-?\d+)\s*dBm", line)
            if m:
                sig_dbm = int(m.group(1))
        if line.startswith("tx bitrate:"):
            m = re.search(r"([\d.]+)\s*MBit/s", line)
            if m:
                rate = m.group(1).replace(".0", "") + "M"
    return True, sig_dbm, rate, ssid


def age_from_timestamp(v):
    """Seconds since timestamp v (epoch s or ms, or ISO-8601 text); None if unreadable."""
    try:
        if isinstance(v, str) and not re.fullmatch(r"\s*[0-9]+(\.[0-9]+)?\s*", v):
            dt = datetime.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.astimezone()
            ts = dt.timestamp()
        else:
            ts = float(v)
            if ts > 1_000_000_000_000:
                ts /= 1000.0
        if ts > 1_000_000_000:
            return int(max(0, time.time() - ts))
    except Exception:
        pass
    return None


def _cut_connection(sock, cut):
    """Watchdog: end a request that has used up its whole allowance."""
    cut.set()
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def http_get_json(url: str, timeout=HTTP_TIMEOUT, total=HTTP_TOTAL_SECONDS, user_agent="oled",
                  max_bytes=HTTP_MAX_BYTES):
    """GET url and parse the JSON reply; None on any failure.

    `timeout` bounds each socket operation. `total` bounds the whole request:
    connecting, the reply's headers and its body. A watchdog shuts the
    connection at that moment, so a slow server cannot hold a poller longer.
    Only plain http addresses with a numeric IP host are read, so no name
    lookup can add time, and redirects are not followed. A reply with broken
    text is rejected, not repaired.

    What is promised: the network part ends by the deadline, and an answer
    that is only ready after the deadline is thrown away. Turning the bytes
    into JSON is not interruptible; its time is bounded by `max_bytes`, so
    the caller can get its None a little after the deadline, never a late
    answer.
    """
    deadline = time.monotonic() + total
    cut = threading.Event()
    try:
        parts = urlsplit(url)
        port = parts.port or 80
    except ValueError:
        return None
    if parts.scheme != "http" or not parts.hostname:
        return None
    try:
        ipaddress.ip_address(parts.hostname)
    except ValueError:
        return None
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")

    connection = None
    watchdog = None
    try:
        # Built inside the handler: a malformed host name is refused here.
        connection = http.client.HTTPConnection(parts.hostname, port, timeout=min(timeout, total))
        connection.connect()
        watchdog = threading.Timer(max(deadline - time.monotonic(), 0.0), _cut_connection, args=(connection.sock, cut))
        watchdog.daemon = True
        watchdog.start()
        connection.request("GET", path, headers={"User-Agent": user_agent, "Accept": "application/json", "Connection": "close"})
        response = connection.getresponse()
        if response.status != 200:
            return None
        chunks = []
        size = 0
        while True:
            chunk = response.read1(65536)
            if cut.is_set() or time.monotonic() > deadline:
                return None
            if not chunk:
                if getattr(response, "length", None):
                    return None     # the reply promised more than it sent
                break
            size += len(chunk)
            if size > max_bytes:
                return None
            chunks.append(chunk)
        parsed = json.loads(b"".join(chunks).decode("utf-8"), parse_float=json_float)
        if cut.is_set() or time.monotonic() > deadline:
            return None     # a late answer is not used
        return parsed
    except Exception:
        return None
    finally:
        if watchdog is not None:
            watchdog.cancel()
        if connection is not None:
            connection.close()


def parse_hashrate_ths(v):
    if v is None:
        return None
    try:
        if isinstance(v, (int, float)):
            val = float(v)
            if val > 10000:
                return val / 1000.0
            return val
        if isinstance(v, str):
            s = v.strip()
            m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*TH", s, re.IGNORECASE)
            if m:
                return float(m.group(1))
            m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*GH", s, re.IGNORECASE)
            if m:
                return float(m.group(1)) / 1000.0
            m = re.search(r"([0-9]+(?:\.[0-9]+)?)", s)
            if m:
                val = float(m.group(1))
                if val > 10000:
                    return val / 1000.0
                return val
    except Exception:
        pass
    return None


def mining_fetch(base_url):
    obj = http_get_json(base_url + MINING_PATH)
    if not isinstance(obj, dict):
        return None

    hr = parse_hashrate_ths(obj.get("hashrate_ths"))
    wk = obj.get("workers")
    bs = obj.get("best_share_since_block", obj.get("best_share"))
    nd = obj.get("network_difficulty")
    ls = None

    # A reply only counts as an observation of this pool if it says how many
    # workers there are. Without that, "no miners" is not known: the pool is
    # treated as not answered rather than as an empty one.
    # A count is a whole number from 0 to MAX_WORKER_COUNT, however it is
    # written (3, 3.0, "3"). Anything a float could only round to one, any
    # fraction, and anything larger is not a count.
    try:
        if isinstance(wk, (bool, RoundedFloat)):
            return None
        if isinstance(wk, float) and (not math.isfinite(wk) or wk != int(wk)):
            return None
        if isinstance(wk, str):
            wk = wk.strip()
            if not re.fullmatch(r"[0-9]{1,64}", wk):
                return None
            # Leading zeroes do not change the number; the range check
            # below is on the value, not on how long it was written.
            wk = wk.lstrip("0") or "0"
            if len(wk) > 7:
                return None
        elif not isinstance(wk, (int, float)):
            return None
        wk = int(wk)
    except Exception:
        return None
    if not 0 <= wk <= MAX_WORKER_COUNT:
        return None

    wa = obj.get("workers_api", {}) if isinstance(obj.get("workers_api"), dict) else {}

    # Only use real share age for active workers.
    if wk > 0:
        try:
            if "lastshare_ago_s" in wa:
                ls = int(float(wa.get("lastshare_ago_s")))
            elif "lastshare" in wa:
                ts = float(wa.get("lastshare"))
                if ts > 1_000_000_000_000:
                    ts /= 1000.0
                if ts > 1_000_000_000:
                    ls = int(max(0, time.time() - ts))
        except Exception:
            ls = None

    # Other APIs: an explicit last-share time only. A general "last update"
    # time says when the stats were refreshed, not when a share arrived, so
    # it is never shown as one; the page then shows the age as unknown.
    if ls is None and wk > 0 and obj.get("last_share_at"):
        ls = age_from_timestamp(obj.get("last_share_at"))

    return {
        "hr_ths": hr,
        "workers": wk,
        "last_share_s": ls,
        "best_share": bs,
        "net_diff": nd,
    }


class ActiveCoins(list):
    """The pools with a miner on them, plus how many pools did not answer.
    Without that count, "every pool failed" looks the same as "no miners"."""

    def __init__(self, active=(), unanswered=0, total=0, pending=False):
        super().__init__(active)
        self.unanswered = unanswered
        self.total = total
        self.pending = pending      # True until the first round of polls is in


def get_active_coins():
    active, unanswered = [], 0
    for coin in COINS:
        # One pool's unusable reply is that pool's problem only: the round
        # always finishes and is published, with that pool as not answered.
        try:
            stats = mining_fetch(coin["base"])
            if stats and int(stats.get("workers", 0)) > 0:
                active.append({"name": coin["name"], "stats": stats})
        except Exception:
            stats = None
        if not stats:
            unanswered += 1
    return ActiveCoins(active, unanswered, len(COINS))


def fit_names(names, font, max_w=128):
    """Join names with spaces; if they do not fit, show what fits plus '+N'."""
    full = " ".join(names)
    if draw.textlength(full, font=font) <= max_w:
        return full
    for keep in range(len(names) - 1, -1, -1):
        cand = " ".join(names[:keep] + [f"+{len(names) - keep}"])
        if draw.textlength(cand, font=font) <= max_w:
            return cand
    return f"+{len(names)}"


def mux_link_down(now=None):
    """True when 5tratMux has not given a reply the display could use for
    MUX_LINK_SECONDS: then a real attack could not reach the screen. Counted
    from start-up until the first good reply, so a 5tratMux that never
    answers is shown too. Read by the render loop, so a poller that has
    stopped altogether is caught as well."""
    # The clock is read first and the stamp after it, so a poll that lands in
    # between is counted. That stamp can then be newer than the clock: it is
    # still a fresh reply, not a lost link.
    now = time.monotonic() if now is None else now
    last = TELEMETRY.mux_good_at
    since = TELEMETRY.started_at if last is None else last
    return now - since > MUX_LINK_SECONDS


def note_mux_link(down):
    """Log when the 5tratMux link is lost and when it is back, once each."""
    if down != getattr(note_mux_link, "down", False):
        note_mux_link.down = down
        emit("5tratMux has not given a usable reply for "
             f"{MUX_LINK_SECONDS:g} s; new attacks and attack updates cannot reach the screen"
             if down else "5tratMux is being read again")


def page_main(night, active, mux_down=None):
    clear()
    center_text(0, TITLE, FONT)
    stamp = now_local().strftime("%d/%m %H:%M")
    if mux_link_down() if mux_down is None else mux_down:
        # Without 5tratMux an attack cannot reach the screen; say so here,
        # because otherwise the pages look exactly as they do with no attack.
        stamp = f"{stamp} {MUX_LINK_DOWN_MARK}"
    center_text(16, stamp, FONT_S)
    unanswered = getattr(active, "unanswered", 0)
    total = getattr(active, "total", 0)
    if getattr(active, "pending", False):
        center_text(32, "ACTIVE: ...", FONT_S)
        center_text(48, "Checking pools", FONT_S)       # nothing is known yet
        return
    if unanswered:
        center_text(32, f"ACTIVE: {len(active)} ({unanswered} n/a)", FONT_S)
    else:
        center_text(32, f"ACTIVE: {len(active)}", FONT_S)
    if active:
        names = fit_names([c["name"] for c in active], FONT_S)
        center_text(48, names, FONT_S)
    elif unanswered and unanswered >= total:
        center_text(48, "Pools not answering", FONT_S)      # nothing is known
    elif unanswered:
        center_text(48, "None seen (partial)", FONT_S)      # some pools unknown
    else:
        center_text(48, "No active miner", FONT_S)


def page_network(night):
    ip, (ok, sig_dbm, rate, ssid) = TELEMETRY.network
    bars = wifi_bars_from_dbm(sig_dbm)
    clear()
    center_text(0, "NETWORK", FONT)

    icon_ip(0, 18)
    draw.text((14, 18), ip, font=FONT, fill=255)

    icon_wifi(0, 36)
    if not ok:
        draw.text((14, 36), "WiFi: --", font=FONT, fill=255)
    else:
        draw.text((14, 36), f"{bars}  {rate if rate else '--'}", font=FONT, fill=255)

    if ok and ssid:
        ss = ssid[:19] + "…" if len(ssid) > 20 else ssid
        draw.text((0, 52), ss, font=FONT_S, fill=255)



# ----------------------------
# 5tratMux live attack telemetry
# ----------------------------
MUX_STATUS_URL = "http://127.0.0.1:21222/api/status?compact=1"
MUX_POLL_SECONDS = 5.0
MUX_UNCONFIRMED_SECONDS = 20.0      # after this long without a good read, the attack page says so
MUX_UNCONFIRMED_TITLE = "ATTACK (NO UPDATE)"
# With no reply the display could use for this long, the main page says so.
# A poll starts every 5 s and may take up to 15 s, so 30 s is two polls missed.
MUX_LINK_SECONDS = 30.0
MUX_LINK_DOWN_MARK = "NO MUX"
MUX_HTTP_TIMEOUT = 12.0        # 5tratMux can take 9 s or more to start answering
MUX_HTTP_TOTAL_SECONDS = 15.0

MUX_COIN_NAMES = {
    "5tratsmack": "5TRAT",
    "axebch": "BCH",
    "axebc2": "BC2",
    "axebch2": "BCH2",
    "axedgb": "DGB",
    "axedgb-sha256": "DGB",
    "axeppc": "PPC",
    "axebtc": "BTC",
    "axefracattack": "FB",
    "axexec": "XEC",
}


MAX_WORKER_COUNT = 1_000_000


class RoundedFloat(float):
    """A number from a reply that a float could not hold exactly, so its
    value here is only close to what was written. Fine as a measurement;
    never taken as an exact 0 or 1."""


def json_float(text):
    """parse_float hook: an ordinary float when that is exactly what was
    written, otherwise a RoundedFloat. 1e-400 is not zero and
    0.99999999999999999 is not one, though a float rounds them so."""
    number = float(text)
    try:
        exact = Decimal(repr(number)) == Decimal(text)
    except (ArithmeticError, ValueError):
        exact = False
    return number if exact else RoundedFloat(number)


def is_yes(value):
    """True only for a real yes: true, 1, or the words true/1/yes/on. The text
    "false" is not a yes just because it is not empty."""
    if isinstance(value, bool):
        return value
    if isinstance(value, RoundedFloat):
        return False
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return False


def is_no(value):
    """True only for a real no: false, 0, or the words false/0/no/off.
    Anything else, a missing or empty value included, is neither a yes nor
    a no."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, RoundedFloat):
        return False
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        return value.strip().lower() in ("false", "0", "no", "off")
    return False


def fetch_mux_attack():
    """
    Read the authoritative LIVE aiAttack object directly from 5tratMux.

    Returns:
      dict  = active attack
      {}    = valid response that explicitly says no attack is active
      None  = API/network failure, or an "active" value that is neither yes nor no
    """
    payload = http_get_json(
        MUX_STATUS_URL,
        timeout=MUX_HTTP_TIMEOUT,
        total=MUX_HTTP_TOTAL_SECONDS,
        user_agent="5tratum-oled",
        max_bytes=MUX_HTTP_MAX_BYTES,
    )

    if not isinstance(payload, dict):
        return None

    attack = payload.get("aiAttack")

    if not isinstance(attack, dict):
        # No attack object, or something that is not one: this says nothing
        # either way. Only an explicit "not active" ends the attack page
        # early; otherwise a page on show runs to the end of its countdown.
        return None

    if not is_yes(attack.get("active")):
        # A clear no ends the attack page. A value that is neither a yes nor
        # a no (missing, null and empty included) says nothing either way:
        # treat it as a failed read, so an
        # attack already on show is kept (and marked as not updating) rather
        # than cleared on the strength of something unreadable.
        return {} if is_no(attack.get("active")) else None

    if mux_deadline(attack.get("endsAt")) is None:
        # Active, but with no usable end time: it cannot replace an attack
        # already on show, whose countdown is still good.
        return None

    # Keep only what the display shows, as plain small values. The rest of
    # the reply is dropped here, so nothing large or unexpected is cached.
    kept = {}
    for field in MUX_ATTACK_FIELDS:
        value = attack.get(field)
        if isinstance(value, (bool, int, float)):
            kept[field] = value
        elif isinstance(value, str):
            kept[field] = value[:64]
    # The end time is kept as the number that was checked above, in seconds,
    # so the countdown uses exactly what was validated.
    kept["endsAt"] = mux_deadline(attack.get("endsAt"))
    workers = attack.get("workerIds")
    # The display shows how many workers there are, never their names.
    kept["workerCount"] = len(workers) if isinstance(workers, list) else 0
    # When 5tratMux last confirmed this attack. A later failed read keeps the
    # snapshot but not this stamp, so the page can say it is not live.
    kept["confirmedAt"] = time.monotonic()
    return kept


def mux_attack_unconfirmed(attack, now=None):
    """True when the attack on show is a remembered one, not a live reading:
    the latest poll failed, or 5tratMux has not confirmed it for
    MUX_UNCONFIRMED_SECONDS (the poller itself may have stopped)."""
    if not isinstance(attack, dict) or attack.get("unconfirmed"):
        return True
    try:
        confirmed = float(attack.get("confirmedAt"))
    except (AttributeError, TypeError, ValueError):
        return True
    age = (time.monotonic() if now is None else now) - confirmed
    return not (0 <= age <= MUX_UNCONFIRMED_SECONDS)


def mux_deadline(value):
    """When an attack ends, in seconds since the epoch, or None if the value
    is not a usable time (5tratMux may give seconds or milliseconds)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        ends_at = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(ends_at) or ends_at <= 0:
        return None
    return ends_at / 1000.0 if ends_at > 1_000_000_000_000 else ends_at


def mux_time_left(attack):
    """Seconds until a cached attack ends, exactly (may be a fraction, never
    below zero). A cached attack holds endsAt already in seconds, as
    fetch_mux_attack stored it: the unit is worked out once, on the way in."""
    if not isinstance(attack, dict):
        return 0.0
    ends_at = attack.get("endsAt")
    if isinstance(ends_at, bool) or not isinstance(ends_at, (int, float)) or not math.isfinite(ends_at):
        return 0.0
    return max(0.0, ends_at - time.time())


def mux_remaining_seconds(attack):
    """Whole seconds left, for showing the countdown."""
    return int(mux_time_left(attack))


def fmt_mux_time(seconds):
    try:
        seconds = max(0, int(seconds))
    except Exception:
        return "--:--"

    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)

    if hours:
        return f"{hours}:{minutes:02}:{secs:02}"

    return f"{minutes:02}:{secs:02}"


def page_mux_attack(night, attack):
    clear()

    target_id = str(attack.get("targetId") or "")
    target_name = str(attack.get("targetName") or target_id or "UNKNOWN")

    coin = MUX_COIN_NAMES.get(target_id, "")

    try:
        awarded = float(attack.get("awardedHashrate") or 0)
    except Exception:
        awarded = 0.0

    try:
        compatible = float(attack.get("compatibleHashrate") or 0)
    except Exception:
        compatible = 0.0

    ths = awarded / 1_000_000_000_000.0

    if compatible > 0:
        fleet_pct = (awarded / compatible) * 100.0
    else:
        fleet_pct = 0.0

    try:
        worker_count = max(0, int(attack.get("workerCount") or 0))
    except (TypeError, ValueError):
        worker_count = 0

    remaining = mux_remaining_seconds(attack)

    # 128x64 OLED layout
    # A snapshot kept through failed reads is not live: say so in the title.
    if mux_attack_unconfirmed(attack):
        center_text(0, MUX_UNCONFIRMED_TITLE, FONT_S)
    else:
        center_text(0, "MUX  ATTACK", FONT)

    if coin:
        draw.text(
            (0, 15),
            f"TARGET  {coin}",
            font=FONT_S,
            fill=255,
        )
    else:
        draw.text(
            (0, 15),
            f"TARGET {target_name[:12]}",
            font=FONT_S,
            fill=255,
        )

    draw.text(
        (0, 27),
        f"HASH   {ths:0.2f} TH/s",
        font=FONT_S,
        fill=255,
    )

    draw.text(
        (0, 39),
        f"FLEET  {fleet_pct:0.0f}%  W{worker_count}",
        font=FONT_S,
        fill=255,
    )

    draw.text(
        (0, 51),
        f"LEFT   {fmt_mux_time(remaining)}",
        font=FONT_S,
        fill=255,
    )


def page_mining(night, coin_name, mcache):
    clear()
    draw.text((0, 0), f"{coin_name} MINING", font=FONT, fill=255)
    icon_pick(116, -1)

    hr = fmt_ths(mcache.get("hr_ths"))
    wk = mcache.get("workers")
    ls = fmt_ls(mcache.get("last_share_s"))
    bs = compact_num(mcache.get("best_share"), 5)
    nd = compact_num(mcache.get("net_diff"), 5)

    wk_txt = f"{wk}" if wk is not None else "--"

    draw.text((0, 16), f"HR  {hr:>4} TH/s", font=FONT, fill=255)
    draw.text((0, 32), f"WK  {wk_txt:>2}", font=FONT, fill=255)
    draw.text((64, 32), f"LS  {ls:>3}", font=FONT, fill=255)
    draw.text((0, 48), f"BS {bs}", font=FONT, fill=255)
    draw.text((64, 48), f"DI {nd}", font=FONT, fill=255)


class Telemetry:
    """Latest poll results. Each field has exactly one writer (its poller thread),
    which swaps whole objects in; the render loop only reads."""

    def __init__(self):
        self.active_coins = ActiveCoins(pending=True)     # written by poll_pools
        self.network = ("no-ip", (False, None, "", ""))   # written by poll_network
        self.mux_attack = None                            # written by poll_mux
        # When 5tratMux last gave a reply the display could use (an attack, or
        # a clear "no attack"). Written by poll_mux; None until the first one.
        self.mux_good_at = None
        self.started_at = time.monotonic()
        self.pools_ready = threading.Event()
        self.mux_ready = threading.Event()


TELEMETRY = Telemetry()


def poll_mux():
    new_mux_attack = fetch_mux_attack()

    if new_mux_attack and mux_time_left(new_mux_attack) <= 0:
        # "Active", but with an end time already past: a late or inconsistent
        # reply. Decided once, from one reading of the clock, and used for
        # everything below: it is never cached, it does not replace a
        # countdown still running (only an explicit "not active" ends the page
        # early), and it is not a usable reading of the attack state, so it
        # does not hold off NO MUX.
        new_mux_attack = None

    # 5tratMux counts as read only when the display takes the reply: a clear
    # "no attack", or an attack it will show.
    if new_mux_attack is not None:
        TELEMETRY.mux_good_at = time.monotonic()

    # None means communication error:
    # keep the existing cached attack until its timer expires.
    if new_mux_attack is not None:
        TELEMETRY.mux_attack = new_mux_attack if new_mux_attack else None
    elif mux_time_left(TELEMETRY.mux_attack) <= 0:
        TELEMETRY.mux_attack = None
    elif not TELEMETRY.mux_attack.get("unconfirmed"):
        # Kept, but no longer confirmed: say so from the very next frame. A
        # new object is swapped in whole; the one on show is never changed.
        TELEMETRY.mux_attack = dict(TELEMETRY.mux_attack, unconfirmed=True)


def poll_pools():
    TELEMETRY.active_coins = get_active_coins()


def poll_network():
    TELEMETRY.network = (get_ip(), get_wifi_info())


def poll_forever(name, interval, step, ready):
    """Run `step` every `interval` seconds on its own thread. 5tratMux, the pool
    APIs and the local network lookup each get one, so none of them can delay
    another, and none can freeze the display."""
    while True:
        started = time.monotonic()
        try:
            step()
        except Exception as e:
            log(name, f"{name} poll error ({e!r})")
        ready.set()
        time.sleep(max(0.5, interval - (time.monotonic() - started)))


def main():
    threading.Thread(target=poll_forever, name="poll-mux", daemon=True,
                     args=("mux", MUX_POLL_SECONDS, poll_mux, TELEMETRY.mux_ready)).start()
    threading.Thread(target=poll_forever, name="poll-pools", daemon=True,
                     args=("pools", MINING_POLL_SECONDS, poll_pools, TELEMETRY.pools_ready)).start()
    threading.Thread(target=poll_forever, name="poll-network", daemon=True,
                     args=("network", NETWORK_POLL_SECONDS, poll_network, threading.Event())).start()
    boot_animation()
    # Give the first polls a moment so the first page is not a false "No active miner".
    TELEMETRY.pools_ready.wait(timeout=4.0)
    TELEMETRY.mux_ready.wait(timeout=1.0)

    page_idx = 0
    page_started = time.monotonic()

    while True:
        try:
            dt = now_local()
            night = is_night(dt)
            safe_contrast(night)

            active_coins = TELEMETRY.active_coins
            mux_attack = TELEMETRY.mux_attack
            # One decision per frame, for both the journal and the page.
            mux_down = mux_link_down()
            note_mux_link(mux_down)

            # Real MUX attacks temporarily take over the OLED until the
            # countdown reaches zero locally. An expired snapshot is simply
            # skipped here; only the poller threads write TELEMETRY.
            if mux_attack is not None and mux_time_left(mux_attack) > 0:
                page_mux_attack(night, mux_attack)
                safe_display()
                time.sleep(REFRESH_NIGHT if night else REFRESH_DAY)
                continue

            all_pages = ["main", "network"] + active_coins

            if page_idx >= len(all_pages):
                page_idx = 0

            if time.monotonic() - page_started >= PAGE_SECONDS:
                page_idx = (page_idx + 1) % len(all_pages)
                page_started = time.monotonic()

            p = all_pages[page_idx]

            if p == "main":
                page_main(night, active_coins, mux_down)
            elif p == "network":
                page_network(night)
            else:
                page_mining(night, p["name"], p["stats"])

            safe_display()
            time.sleep(REFRESH_NIGHT if night else REFRESH_DAY)

        except Exception as e:
            log("loop", f"render loop error ({e!r})")
            time.sleep(0.2)


if __name__ == "__main__":
    main()
