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

If I2C had to be enabled, reboot once when the installer tells you to.

If another display service is running or enabled (`oled.service` or the older `5tratom-display.service`), the installer stops and tells you how to disable it first. Two programs must not write to the same panel.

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
| `COINS` | BCH2, BCH, BTC, DGB, PPC, 5TRAT | Pools to poll and their local API addresses |
| `TITLE` | `5TRATUMOS` | Heading on the main page |

After editing, restart the service:

```bash
sudo systemctl restart 5tratum-oled.service
```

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
