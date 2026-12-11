**[← Home](../README.md)** · [Docs Hub](README.md) · [Architecture](architecture.md) · **Kindle Hardware** · [HTTP API](api.md) · [Security](security.md) · [Development](development.md)

---

# Hardware & Kindle Paperwhite Guide

This guide covers deployment, hardware interfacing, touch controls, frontlight/power management, and troubleshooting for **FolioCast v2** on jailbroken Amazon Kindle devices, focusing on the **Kindle Paperwhite 5 (PW5, 11th Generation)**.

---

## 1. Hardware Specifications

| Specification | Kindle Paperwhite 5 (PW5) | Kindle Scribe | Standard Kindle (PW3 / PW4) |
|---|---|---|---|
| **SoC Architecture** | MediaTek MT8113 / MT8512 (ARMv7 userspace, `hwtcon_v2`) | MediaTek MT8113 (ARMv7 userspace) | NXP i.MX6SoloLite / i.MX6SLL |
| **Panel Size** | 6.8" E-Ink Carta 1200 | 10.2" E-Ink Carta 1200 | 6.0" E-Ink Carta |
| **Panel Resolution** | 1236 × 1648 (Portrait) / 1648 × 1236 (Landscape) | 1860 × 2480 (Portrait) / 2480 × 1860 (Landscape) | 1072 × 1448 or 600 × 800 |
| **Pixel Density** | 300 PPI | 300 PPI | 212–300 PPI |
| **Digitizer** | FocalTech / Parade `pt_mt` Multi-Touch (`/dev/input/event1`) | Multi-Touch + Wacom EMR | Neonode zForce IR or Synaptics |
| **Power Key** | ROHM BD71828 PMIC Key (`/dev/input/event0`) | PMIC Key (`/dev/input/event0`) | GPIO / PMIC Key (`/dev/input/event0`) |
| **Frontlight** | 17 LEDs (White `flIntensity` + Amber `schedAmberLevel`) via `lipc` | 35 LEDs (White + Amber) via `lipc` | Single White Channel |
| **OS Environment** | Custom Linux 4.9.x kernel with Lab126 userland | Custom Linux 4.14+ with Lab126 userland | Linux 3.x / 4.x |

---

## 2. Jailbreak Prerequisites

Before deploying FolioCast to a Kindle Paperwhite:
1. **Software Jailbreak**: The Kindle must have a working jailbreak (e.g. **WinterBreak** or **LanguageBreak** on FW 5.14.x–5.18.x).
2. **Developer Keys / Script Execution**: Hotfix/developer keystores (or KUAL/scriptlet support) must be installed so shell scripts can launch from `/mnt/us/documents/`.
3. **Local Wi-Fi**: The Kindle must be connected to the same Wi-Fi network or subnet as the FolioCast server.

---

## 3. Installation

### 3.1 Option A: Automated USB Installer (Recommended)

Connect your Kindle over USB and run:

```bash
./scripts/install_kindle_usb.sh
```

What the installer does automatically:
1. Detects the Kindle USB block device (`/dev/disk/by-label/Kindle` or `usb-Kindle*`), checks active mounts (`findmnt` and common Linux/macOS mount points), and attempts `udisksctl mount` if unmounted.
2. Verifies write permissions on `<KINDLE_DIR>/documents` (providing exact FAT32 `uid`/`gid` remount commands if mounted root-only).
3. Fails closed if `secrets/ota_ed25519.key` is absent (unless `ALLOW_UNSIGNED_OTA=1` is passed), then cross-compiles `client-go` for `linux/arm` (`GOARM=7`) with `VERSION` and the base64 Ed25519 release public key into `build/foliocast-arm`.
4. Copies [`client-go/launcher/FolioCast.sh`](../client-go/launcher/FolioCast.sh) to `documents/FolioCast.sh`.
5. Stages `build/foliocast-arm` to `documents/foliocast_backup` for immediate offline boot (the launcher copies it to `/tmp/foliocast-arm` on launch), and optionally writes `documents/foliocast_server.txt` when a second argument is supplied:
   ```bash
   ./scripts/install_kindle_usb.sh /media/$USER/Kindle http://192.168.1.100:8000
   ```
6. Flushes USB disk buffers (`sync`). Safely eject, unplug, and tap **"FolioCast"** in your Kindle Library.

### 3.2 Option B: Manual Launcher Copy

1. Connect the Kindle over USB and copy the launcher script:
   ```bash
   cp client-go/launcher/FolioCast.sh /Volumes/Kindle/documents/
   ```
2. Safely eject the Kindle, unplug USB, open your Library, and tap **"FolioCast"**.

### 3.3 First-Run Boot Sequence

```mermaid
sequenceDiagram
    autonumber
    participant K as FolioCast.sh
    participant W as Kindle Wi-Fi
    participant S as FolioCast Server
    participant B as foliocast-arm

    K->>W: Wait for LAN route (<= 15s)
    K->>S: Discover (mDNS -> Gateway/ARP -> /24)
    S-->>K: 200 OK (/identity service=foliocast)
    K->>S: GET /foliocast-arm.manifest (ota-v2)
    K->>S: GET /foliocast-arm (verify ELF + SHA-256)
    K->>K: Save backup & server URL to /documents
    K->>B: exec /tmp/foliocast-arm
```

Once running, `foliocast-arm` embeds `FolioCast.sh` via `//go:embed` (`client-go/launcher.go`) and atomically self-updates the launcher script on disk whenever an OTA binary ships a newer launcher.

---

## 4. Touch Gestures & Button Zones

<p align="center">
  <img src="images/kindle-touch-zones.png" alt="Annotated Kindle Paperwhite 5 touch zones and hardware controls in 800x600 design space" width="100%" />
</p>

The Go client reads raw Linux evdev input streams across `/dev/input/event*` (`client-go/input.go`, `client-go/events.go`) and transforms raw portrait coordinates into the renderer's 800px landscape design space (`client-go/kindle.go`, `client-go/gesture.go`).

### 4.1 Dynamic On-Screen Tactile Button Bar

During interactive phases or power-button sessions, bottom-edge touch zones (`y >= 552` on a 600-tall design layout) map dynamically to the `views=<v1..v5>` list sent in `X-FolioCast-Policy`:

| Button | Action | Behavior |
|---|---|---|
| **View Slot 1–5** | Switch View | Activates the corresponding dashboard ID from `X-FolioCast-Policy` (default: `transit_bus`, `transit_rail`, `micromobility`, `weather`; up to 5 slots including custom dashboard IDs) and arms manual view/fast-poll hold. |

*(During non-interactive `idle` or `dormant` phases, the server replaces the button bar with an inert status strip—e.g. `PRESS POWER BUTTON TO INTERACT`—and hides the header action buttons because touch rails are powered off during kernel suspend.)*

### 4.2 Header Action Cluster (`☼` & `↻`) & Content Gestures

- **Header Brightness Button (`☼`)**: Fixed-coordinate button left of Refresh (`x: 556..604, y <= 72`, unaffected by clock width or `MOCK` badges). Tapping cycles frontlight intensity and warmth:
  - **Off**: `flIntensity = 0`, `schedAmberLevel = 0`
  - **Cozy**: `flIntensity = 8`, `schedAmberLevel = 12`
  - **Bright**: `flIntensity = 18`, `schedAmberLevel = 8`
  - Loops back to **Off**.
- **Header Refresh Button (`↻`) & Forgiving Clock/Date**: Fixed-coordinate button right of Brightness (`x: 605..652, y <= 72`). Tapping `[↻]`—or forgivingly tapping the clock/date immediately to its right (`x > 652, y <= 72`)—bypasses remaining poll countdown and forces an immediate refresh.
- **Top-Left Header Tap** (`x < 160, y <= 72`): Forces an immediate refresh.
- **Single Tap (Main Content Area)**: Acknowledges touch to reset the active interaction session timeout without altering the view or frontlight.
- **Double Tap (< 380ms)**: Forces an immediate data refresh (deliberately does **not** exit).

### 4.3 Hardware Power Button

Pressing the physical Kindle power button emits `KEY_POWER` (`116`) on `/dev/input/event0`:
- **In Dedicated Low-Power Mode (`sleep` / `sleep-suspend`, the Docker default)**:
  - **While suspended or on an idle/dormant screen**: Wakes the SoC (verified via a still-armed RTC wakealarm paired with a physical power-button/cover `/proc/interrupts` IRQ or `KEY_POWER` event, so internal OS `alarmtimer` wakes stay dark and immediately re-suspend) or handles `KEY_POWER` while awake to start a 90-second interactive session with session lighting and live touch buttons (switching to `interaction_view`, e.g. `transit_bus`, if configured on overnight/dormant phases).
  - **During an active interactive session**: Pressing power exits the interactive session early and returns to idle/suspend (never killing the wall monitor).
- **In `resident` Mode**: Pressing the power button cleanly exits FolioCast, restarts `lab126_gui`, and returns to Kindle Home.

---

## 5. Frontlight & Power Management

### 5.1 Hardware `lipc` Commands

```bash
# Query current battery percentage (0-100) and charging state (1/0)
lipc-get-prop com.lab126.powerd battLevel
lipc-get-prop com.lab126.powerd isCharging

# Set frontlight intensity (0 to 24) and amber warmth (0 to 24)
lipc-set-prop -i com.lab126.powerd flIntensity 8
lipc-set-prop -i com.lab126.powerd schedAmberLevel 12

# Inhibit powerd userland screensaver / deep hibernation timer
lipc-set-prop -i com.lab126.powerd preventScreenSaver 1

# Toggle Wi-Fi radio (disabled prior to /sys/power/state suspend to avoid EBUSY)
lipc-set-prop -i com.lab126.cmd wirelessEnable 0
```

### 5.2 Kernel Suspend, RTC Wakealarms & `powerd` Hibernation Safety

In `sleep-suspend` mode (`client-go/power.go`):
1. Offlines secondary CPU cores (`/sys/devices/system/cpu/cpu[1-9]*/online` -> `0`) to eliminate idle timer wakeups and core leakage while keeping dynamic CPU frequency scaling (`ondemand`) so active 60s `peak` fetch/render bursts race to idle cleanly, disables idle Bluetooth via `com.lab126.btfd` (`BTenable 0:1` when no device is connected), and stops `lab126_gui` + unloads `blanket` screensaver overlays right after the first render (all restored cleanly in `cleanup()`).
2. Reads battery telemetry directly from Linux sysfs (`/sys/class/power_supply/bd71827_bat/` on PW5, with `lipc` fallback) and clamps sleep/awake durations to the next schedule phase boundary (`min(poll_interval, until - now)`). Intervals under `minSuspendInterval` (120s) stay awake on wall-clock timers.
3. Clears and arms `/sys/class/rtc/rtc0/wakealarm` (`0` then `+<seconds>`), disables Wi-Fi (`wirelessEnable 0`), settles for 2s, snapshots physical power-button/cover IRQ counts in `/proc/interrupts`, and writes `mem` to `/sys/power/state`. Transient early kernel rejects retry up to 2× with Wi-Fi still off; spurious internal OS wakes (still-armed RTC with zero power-button IRQ delta) stay dark and immediately re-suspend for the remaining interval.
4. Keeps `preventScreenSaver=1` asserted across kernel suspends and re-asserts it after post-resume `waitForNetwork` (which polls `/proc/net/route` directly at 150ms intervals with zero subprocess forks), preventing `powerd`'s inactivity timer from hijacking the device into deep hibernation.

### 5.3 Bounded Timeouts & Persistent Device Identity

- Every `lipc` call is bounded by a **2-second timeout** (`lipcCallTimeout`).
- If `lipc` serial lookup (`com.lab126.system serialNumber`) is unavailable, the client persists an RFC 4122 v4 UUID at `/mnt/us/documents/.foliocast_client_id.txt` (hidden dotfile ignored by Kindle's library indexer).

---

## 6. E-Ink Framebuffer Pipeline

1. **Resolution Detection (`client-go/panel.go`)**: Reads `/sys/class/graphics/fb0/modes`, falls back to `/sys/class/graphics/fb0/virtual_size`, and defaults to PW5 landscape `1648×1236`.
2. **Server-Side Native Rendering**: The client reports `w` and `h` on `/dashboard.png?kindle=pw5&w=1648&h=1236...`. The server renders natively via `ScaledDraw` and rotates 90° counter-clockwise for the portrait framebuffer.
3. **Atomic Staging & Hardware Waveform Render (`client-go/dashboard.go`)**:
   - The PNG is written atomically into the private `0700` directory `/tmp/foliocast/dashboard.png`.
   - Rendered via Kindle's native framebuffer tool: partial non-flashing updates (`eips -g /tmp/foliocast/dashboard.png`) on consecutive same-view awake polls, with automatic full-flash refreshes (`eips -f -g /tmp/foliocast/dashboard.png`) on every 6th render, on view/presentation switches, and after waking from suspend to prevent e-ink ghosting.
   - `ETag` is committed only after `eips` exits `0`.

---

## 7. Troubleshooting & FAQ

### The Kindle cannot locate the server automatically
If mDNS, gateway/ARP probing, UDP discovery, and `/24` subnet sweeps fail (e.g. AP client isolation or separate VLANs):
1. Connect the Kindle over USB.
2. Create `documents/foliocast_server.txt` containing your server URL on a single line (e.g. `http://192.168.1.100:8000`).
3. Safely eject and tap **"FolioCast"** again.

### The screen does not flash every minute
This is intentional. The client sends `If-None-Match` with the last rendered `ETag`. When dashboard pixels haven't changed, the server returns `304 Not Modified` and the client skips `eips` while still applying lighting, policy, command, and OTA headers.

### How do I exit FolioCast and return to Kindle Home?

> [!IMPORTANT]
> In dedicated low-power mode (`sleep-suspend`, the Docker default), pressing the physical power button wakes an interactive session rather than exiting. Use the Web UI **Stop Kindle Tracker** button (`POST /stop`) to exit cleanly back to Kindle Home.

- **In `sleep` / `sleep-suspend` mode (Docker default)**: Open the Web UI (`http://<server>:8000`), enter `FOLIOCAST_CONTROL_TOKEN`, and click **Stop Kindle Tracker** (or send `POST /stop` with `X-FolioCast-Token`). On the next poll (press the power button if suspended), the server replies `205 Reset Content` and FolioCast cleanly restarts `lab126_gui`. *(Click **Resume** before relaunching FolioCast.)*
- **In `resident` mode**: Press the physical **power button** once to exit cleanly back to Kindle Home.
- **Emergency recovery**: Hold the physical power button for ~15 seconds to force a hardware reboot.
