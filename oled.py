#!/usr/bin/env python3
import os
import re
import sys
import time
import json
import datetime
import signal
import subprocess
import threading
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from socket import timeout as SocketTimeout

from PIL import Image, ImageDraw, ImageFont
from luma.core.interface.serial import i2c
from luma.oled.device import ssd1306

I2C_ADDR = 0x3C

PAGE_SECONDS = 8.0
REFRESH_DAY = 0.75
REFRESH_NIGHT = 1.6
NIGHT_START_HOUR = 23
NIGHT_END_HOUR = 7
HTTP_TIMEOUT = 0.5
MINING_POLL_SECONDS = 5.0
NETWORK_POLL_SECONDS = 5.0
INIT_RETRY_SECONDS = 5.0
REINIT_AFTER_FAILS = 20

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
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


FONT = load_font(12)
FONT_S = load_font(10)

_log_last = {}


def log(key, msg, every=60.0):
    """Write to the journal (stderr), at most once per `every` seconds per key."""
    now = time.monotonic()
    if now - _log_last.get(key, -1e9) >= every:
        _log_last[key] = now
        print(f"oled: {msg}", file=sys.stderr, flush=True)


def _on_term(signum, frame):
    # Exit through Python so luma's exit hook blanks the panel on stop/shutdown.
    raise SystemExit(0)


signal.signal(signal.SIGTERM, _on_term)


def init_device():
    """Open the panel, waiting for it instead of crashing if I2C is not ready."""
    while True:
        try:
            return ssd1306(i2c(port=1, address=I2C_ADDR), width=128, height=64)
        except Exception as e:
            log("init", f"display not ready at 0x{I2C_ADDR:02X} on i2c-1 ({e!r}); retrying")
            time.sleep(INIT_RETRY_SECONDS)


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
        m = re.search(r"([0-9]+(?:\.[0-9]+)?)", s2)
        if not m:
            return s2[:max_chars]
        try:
            v = float(m.group(1))
        except Exception:
            return s2[:max_chars]
    try:
        n = float(v)
    except Exception:
        s = str(v).strip()
        return s[:max_chars] if s else "--"
    if n == 0:
        return "0"
    suffixes = [("", 1), ("K", 1e3), ("M", 1e6), ("G", 1e9), ("T", 1e12), ("P", 1e15)]
    sign = "-" if n < 0 else ""
    n = abs(n)
    suf = ""
    scaled = n
    for sfx, mult in suffixes:
        if n >= mult:
            suf = sfx
            scaled = n / mult
    if scaled >= 100:
        out = f"{scaled:.0f}"
    elif scaled >= 10:
        out = f"{scaled:.1f}".rstrip("0").rstrip(".")
    else:
        out = f"{scaled:.2f}".rstrip("0").rstrip(".")
    out = f"{sign}{out}{suf}"
    return out[:max_chars]


_display_fails = 0


def safe_display():
    global device, _display_fails
    try:
        device.display(img)
        _display_fails = 0
    except Exception as e:
        _display_fails += 1
        log("display", f"display write failed ({e!r})")
        time.sleep(0.15)
        if _display_fails >= REINIT_AFTER_FAILS:
            # The panel forgets its setup if it loses power; open it again.
            _display_fails = 0
            device = init_device()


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


_net_cache = {"at": None, "ip": "no-ip", "wifi": (False, None, "", "")}


def get_network_snapshot():
    now = time.monotonic()
    if _net_cache["at"] is None or now - _net_cache["at"] >= NETWORK_POLL_SECONDS:
        _net_cache["ip"] = get_ip()
        _net_cache["wifi"] = get_wifi_info()
        _net_cache["at"] = time.monotonic()
    return _net_cache["ip"], _net_cache["wifi"]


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


def http_get_json(url: str):
    try:
        req = Request(url, headers={"User-Agent": "oled", "Accept": "application/json"})
        with urlopen(req, timeout=HTTP_TIMEOUT) as r:
            raw = r.read().decode("utf-8", errors="ignore")
        return json.loads(raw)
    except (URLError, HTTPError, SocketTimeout, TimeoutError, OSError, json.JSONDecodeError):
        return None
    except Exception:
        return None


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

    try:
        wk = int(wk)
    except Exception:
        wk = 0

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

    # Fallbacks for other APIs, but never use cache_age_s as last share.
    if ls is None and wk > 0:
        if "lastupdate" in obj:
            try:
                ts = float(obj.get("lastupdate"))
                if ts > 1_000_000_000_000:
                    ts /= 1000.0
                if ts > 1_000_000_000:
                    ls = int(max(0, time.time() - ts))
            except Exception:
                pass
        elif "last_share_at" in obj and obj.get("last_share_at"):
            ls = age_from_timestamp(obj.get("last_share_at"))

    return {
        "hr_ths": hr,
        "workers": wk,
        "last_share_s": ls,
        "best_share": bs,
        "net_diff": nd,
    }


def get_active_coins():
    active = []
    for coin in COINS:
        stats = mining_fetch(coin["base"])
        if not stats:
            continue
        if int(stats.get("workers", 0)) > 0:
            active.append({"name": coin["name"], "stats": stats})
    return active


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


def page_main(night, active):
    clear()
    center_text(0, TITLE, FONT)
    center_text(16, now_local().strftime("%d/%m %H:%M"), FONT_S)
    center_text(32, f"ACTIVE: {len(active)}", FONT_S)
    if active:
        names = fit_names([c["name"] for c in active], FONT_S)
        center_text(48, names, FONT_S)
    else:
        center_text(48, "No active miner", FONT_S)


def page_network(night):
    ip, (ok, sig_dbm, rate, ssid) = get_network_snapshot()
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


def fetch_mux_attack():
    """
    Read the authoritative LIVE aiAttack object directly from 5tratMux.

    Returns:
      dict  = active attack
      {}    = valid response, no active attack
      None  = API/network failure
    """
    try:
        req = Request(
            MUX_STATUS_URL,
            headers={
                "User-Agent": "5tratum-oled",
                "Accept": "application/json",
            },
        )

        with urlopen(req, timeout=1.5) as r:
            raw = r.read().decode("utf-8", errors="ignore")

        payload = json.loads(raw)

        if not isinstance(payload, dict):
            return None

        attack = payload.get("aiAttack")

        if not isinstance(attack, dict):
            return {}

        if not attack.get("active"):
            return {}

        return attack

    except Exception:
        return None


def mux_remaining_seconds(attack):
    if not isinstance(attack, dict):
        return 0

    try:
        ends_at = float(attack.get("endsAt") or 0)

        if ends_at > 1_000_000_000_000:
            ends_at /= 1000.0

        if ends_at > 0:
            return max(0, int(ends_at - time.time()))

    except Exception:
        pass

    return 0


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

    workers = attack.get("workerIds") or []

    if isinstance(workers, list):
        worker_count = len(workers)
    else:
        worker_count = 0

    remaining = mux_remaining_seconds(attack)

    # 128x64 OLED layout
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
    """Latest poll results. The poller swaps whole objects in; the render loop only reads."""

    def __init__(self):
        self.active_coins = []
        self.mux_attack = None
        self.ready = threading.Event()


TELEMETRY = Telemetry()


def poller():
    """Poll 5tratMux and the pool APIs off the render loop, so a slow or dead API cannot freeze the display."""
    while True:
        started = time.monotonic()
        try:
            new_mux_attack = fetch_mux_attack()

            # None means communication error:
            # keep the existing cached attack until its timer expires.
            if new_mux_attack is not None:
                TELEMETRY.mux_attack = new_mux_attack if new_mux_attack else None

            TELEMETRY.active_coins = get_active_coins()
        except Exception as e:
            log("poll", f"telemetry poll error ({e!r})")
        TELEMETRY.ready.set()
        time.sleep(max(0.5, MINING_POLL_SECONDS - (time.monotonic() - started)))


def main():
    threading.Thread(target=poller, name="poller", daemon=True).start()
    boot_animation()
    # Give the first poll a moment so the first page is not a false "No active miner".
    TELEMETRY.ready.wait(timeout=4.0)

    page_idx = 0
    page_started = time.monotonic()

    while True:
        try:
            dt = now_local()
            night = is_night(dt)
            safe_contrast(night)

            active_coins = TELEMETRY.active_coins
            mux_attack = TELEMETRY.mux_attack

            # Real MUX attacks temporarily take over the OLED.
            if mux_attack is not None:
                if mux_remaining_seconds(mux_attack) > 0:
                    page_mux_attack(night, mux_attack)
                    safe_display()
                    time.sleep(REFRESH_NIGHT if night else REFRESH_DAY)
                    continue

                # Countdown reached zero locally: drop the cached attack
                # (unless the poller has already replaced it).
                if TELEMETRY.mux_attack is mux_attack:
                    TELEMETRY.mux_attack = None

            all_pages = ["main", "network"] + active_coins

            if page_idx >= len(all_pages):
                page_idx = 0

            if time.monotonic() - page_started >= PAGE_SECONDS:
                page_idx = (page_idx + 1) % len(all_pages)
                page_started = time.monotonic()

            p = all_pages[page_idx]

            if p == "main":
                page_main(night, active_coins)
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
