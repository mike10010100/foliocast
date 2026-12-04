# Hardware & Kindle Paperwhite Guide

This guide covers deployment, hardware interfacing, touch controls, frontlight/power management, and troubleshooting for **FolioCast** on jailbroken Amazon Kindle devices, focusing on the **Kindle Paperwhite 5 (PW5, 11th Generation)**.

---

## 1. Hardware Specifications

| Specification | Kindle Paperwhite 5 (PW5) | Standard Kindle (PW3 / PW4) |
|---|---|---|
| **SoC Architecture** | NXP i.MX7Dual (ARM Cortex-A7, 32-bit ARMv7) | NXP i.MX6SoloLite / i.MX6SLL |
| **Panel Size** | 6.8" E-Ink Carta 1200 | 6.0" E-Ink Carta |
| **Panel Resolution** | 1236 × 1648 (Portrait) / 1648 × 1236 (Landscape) | 1072 × 1448 or 600 × 800 |
| **Pixel Density** | 300 PPI | 212–300 PPI |
| **Digitizer** | FocalTech / Parade `pt_mt` Multi-Touch (`/dev/input/event1`) | Neonode zForce IR or Synaptics |
| **Power Key** | ROHM BD71828 PMIC Key (`/dev/input/event0`) | GPIO / PMIC Key (`/dev/input/event0`) |
| **Frontlight** | 17 LEDs (White `flIntensity` + Amber `schedAmberLevel`) via `lipc` | Single White Channel |
| **OS Environment** | Custom Linux 4.9.x kernel with Lab126 userland | Linux 3.x / 4.x |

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
3. Cross-compiles `client-go` for `linux/arm` (`GOARM=7`) with `VERSION` and the Ed25519 release public key from `secrets/ota_ed25519.key` (if present) into `build/foliocast-arm`.
4. Copies [`client-go/launcher/FolioCast.sh`](../client-go/launcher/FolioCast.sh) to `documents/FolioCast.sh` (plus a `documents/TransitTracker.sh` compatibility copy).
5. Stages `build/foliocast-arm` to both `documents/foliocast-arm` and `documents/foliocast_backup` for immediate offline boot, and optionally writes `documents/foliocast_server.txt` when a second argument is supplied:
   ```bash
   ./scripts/install_kindle_usb.sh /media/$USER/Kindle http://192.168.1.100:8000
   ```
6. Flushes USB disk buffers (`sync`). Safely eject, unplug, and tap **"FolioCast"** in your Kindle Library.

### 3.2 Option B: Manual Launcher Copy

The POSIX bootstrap script [`client-go/launcher/FolioCast.sh`](../client-go/launcher/FolioCast.sh) supports zero-touch network onboarding on its own:

1. Connect the Kindle to your computer over USB.
2. Copy the launcher script to the documents directory:
   ```bash
   cp client-go/launcher/FolioCast.sh /Volumes/Kindle/documents/
   ```
3. Safely eject the Kindle and unplug USB.
4. Open your Kindle Library and tap **"FolioCast"**.

### 3.3 First-Run Boot Sequence

```mermaid
sequenceDiagram
    participant K as Launcher (FolioCast.sh)
    participant W as Kindle Wi-Fi
    participant S as FolioCast Server
    participant B as foliocast-arm Binary

    K->>W: Wait for network route / interface (up to 15s)
    K->>S: Cascading LAN Discovery (foliocast.local mDNS -> Gateway & ARP -> /24 Sweep)
    S-->>K: 200 OK (Verified service=foliocast via /identity or /healthz)
    K->>S: Fetch /foliocast-arm.manifest (fallback /tracker-arm.manifest)
    K->>S: Download /foliocast-arm (verify ELF magic, size >= 1000B, SHA-256)
    K->>K: Save /mnt/us/documents/foliocast_backup & foliocast_server.txt
    K->>K: Symlink /tmp/tracker -> /tmp/foliocast-arm
    K->>B: exec /tmp/foliocast-arm -server http://... -launcher FolioCast.sh
```

Once running, `foliocast-arm` also embeds `FolioCast.sh` via `//go:embed` (`client-go/launcher.go`) and atomically self-updates the launcher script on disk whenever an OTA binary ships a newer launcher (including upgrading legacy `TransitTracker.sh` files).

---

## 4. Touch Gestures & Button Zones

The Go client reads raw Linux evdev input streams across `/dev/input/event*` (`client-go/input.go`, `client-go/events.go`) and transforms raw portrait coordinates into the renderer's 800px landscape design space (`client-go/kindle.go`, `client-go/gesture.go`).

### 4.1 On-Screen Tactile Button Bar

During interactive phases or power-button sessions, four touch zones span the bottom edge of the landscape display (`y >= 556` on a 600-tall design layout):

| Button | Action | Behavior |
|---|---|---|
| **BUSES** | Switch View | Activates Route 126 Bus departures view (`evening`) and arms manual view/fast-poll hold. |
| **CITI BIKE** | Switch View | Activates Citi Bike dock & e-bike availability view (`morning`) and arms hold. |
| **WEATHER** | Switch View | Activates local weather & 4-day forecast view (`weather`) and arms hold. |
| **↻ REFRESH** | Immediate Fetch | Bypasses remaining poll countdown and forces an immediate refresh. |

*(During non-interactive `idle` or `dormant` phases, the server replaces the button bar with an inert status strip—e.g. `PRESS POWER BUTTON TO INTERACT`—because touch rails are powered off during kernel suspend.)*

### 4.2 Top-Right Brightness Toggle & Content / Corner Gestures

- **Top-Right Brightness Button (☼)**: Situated immediately left of the clock and date (`x: 580..660, y <= 70`), tapping cycles frontlight intensity and warmth:
  - **Off**: `flIntensity = 0`, `schedAmberLevel = 0`
  - **Cozy**: `flIntensity = 8`, `schedAmberLevel = 12`
  - **Bright**: `flIntensity = 18`, `schedAmberLevel = 8`
  - Loops back to **Off**.
  *(Screen-only action: keeps an active session alive without arming fast-poll hold.)*
- **Single Tap (Main Content Area)**: Deliberately inert visually; acknowledges touch to reset the active interaction session timeout.
- **Double Tap (< 380ms)**: Forces an immediate data refresh (deliberately does **not** exit to avoid accidental exits).
- **Top-Left Corner Tap** (`x < 160, y < 120`): Forces an immediate refresh.
- **Top-Right Corner Tap** (`x > 660, y < 120`): Forces an immediate refresh.
- **Bottom-Left Corner Tap** (`x < 160, y > 480`): Cycles across assigned policy views (or toggles between `morning` and `evening`).

### 4.3 Hardware Power Button

Pressing the physical Kindle power button emits `KEY_POWER` (`116`) on `/dev/input/event0`:
- **In Dedicated Low-Power Mode (`sleep` / `sleep-suspend`, the Docker default)**:
  - **While suspended**: Wakes the SoC (detected via a still-armed RTC wakealarm) and starts a 90-second interactive session with session lighting and live touch buttons.
  - **While already awake**: Ignored (`exitOnPowerKey = false`) so pressing power to check the dashboard never accidentally kills the wall monitor.
- **In `resident` Mode**: Pressing the power button cleanly exits FolioCast, restarts `lab126_gui`, and returns to Kindle Home.

---

## 5. Frontlight & Power Management

### 5.1 Hardware `lipc` Commands

The Go client communicates with the Kindle power daemon (`powerd`) and wireless controller over `lipc`:

```bash
# Query current battery percentage (0-100)
lipc-get-prop com.lab126.powerd battLevel

# Query charging state (1 = charging, 0 = discharging)
lipc-get-prop com.lab126.powerd isCharging

# Set frontlight intensity (0 to 24)
lipc-set-prop -i com.lab126.powerd flIntensity 8

# Set frontlight amber color warmth (0 = cool white, 24 = deep amber)
lipc-set-prop -i com.lab126.powerd schedAmberLevel 12

# Inhibit powerd userland screensaver / deep hibernation timer
lipc-set-prop -i com.lab126.powerd preventScreenSaver 1

# Toggle Wi-Fi radio (disabled prior to /sys/power/state suspend to avoid EBUSY)
lipc-set-prop -i com.lab126.cmd wirelessEnable 0
```

### 5.2 Kernel Suspend, RTC Wakealarms & `powerd` Hibernation Safety

In `sleep-suspend` mode (`client-go/power.go`):
1. Stops `lab126_gui` and unloads `blanket` screensaver/splash overlays once so Amazon UI never paints over the dashboard.
2. Clamps the sleep duration to the next schedule phase boundary (`min(poll_interval, until - now)`). Intervals under `minSuspendInterval` (120s) stay awake on wall-clock timers.
3. Clears and arms `/sys/class/rtc/rtc0/wakealarm` (`0` then `+<seconds>`), disables Wi-Fi (`wirelessEnable 0`), settles for 2s, and writes `mem` to `/sys/power/state`.
4. Keeps `preventScreenSaver=1` asserted across kernel suspends (it holds no kernel wakelock) and re-asserts it after post-resume `waitForNetwork`, preventing `powerd`'s 10-minute inactivity timer from hijacking the device into native screensaver sleep and deep hibernation.

### 5.3 Bounded Timeouts & Persistent Device Identity

- Every `lipc` call is bounded by a **2-second timeout** (`lipcCallTimeout`), killing stalled child processes so a sluggish `powerd` after resume never freezes touch input.
- If `lipc` serial lookup (`com.lab126.system serialNumber`) is unavailable, the client persists an RFC 4122 v4 UUID at `/mnt/us/documents/.tracker_client_id.txt` (hidden dotfile ignored by Kindle's library indexer, migrating legacy unhidden files automatically).

---

## 6. E-Ink Framebuffer Pipeline

1. **Resolution Detection (`client-go/panel.go`)**: Reads `/sys/class/graphics/fb0/modes` first, then falls back to `/sys/class/graphics/fb0/virtual_size`, and finally defaults to PW5 landscape `1648×1236`.
2. **Server-Side Native Rendering**: The client reports `w` and `h` on `/dashboard.png?kindle=pw5&w=1648&h=1236...`. The server renders natively at full panel resolution via `ScaledDraw` and rotates 90° counter-clockwise for the portrait framebuffer.
3. **Atomic Staging & Hardware Waveform Render (`client-go/dashboard.go`)**:
   - The PNG is written atomically into the private `0700` directory `/tmp/transit-tracker/dashboard.png`.
   - Rendered via Kindle's native `eips` full-flash waveform command to eliminate e-ink ghosting:
     ```bash
     eips -f -g /tmp/transit-tracker/dashboard.png
     ```
   - The client commits `ETag` only after `eips` returns exit status `0`.

---

## 7. Troubleshooting & FAQ

### The Kindle cannot locate the server automatically
If mDNS, gateway/ARP probing, UDP discovery, and `/24` subnet sweeps fail (e.g. AP client isolation or separate VLANs):
1. Connect the Kindle over USB.
2. Create `/Volumes/Kindle/documents/foliocast_server.txt` (or `/media/$USER/Kindle/documents/foliocast_server.txt` on Linux; legacy `tracker_server.txt` is also read).
3. Write your server URL on a single line:
   ```text
   http://192.168.1.100:8000
   ```
4. Safely eject the Kindle and tap **"FolioCast"** again.

### The screen does not flash every minute
This is intentional. The client sends `If-None-Match` with the last rendered `ETag`. When dashboard pixels haven't changed, the server returns `304 Not Modified` and the client skips `eips` to preserve battery and avoid unnecessary e-ink flashing (while still applying policy updates, control commands, and OTA checks).

### How do I exit FolioCast and return to Kindle Home?
Behavior depends on the active run mode:
- **In `sleep` / `sleep-suspend` mode (Docker default)**: Open the FolioCast Web UI (`http://<server>:8000`), enter your control token, and click **Stop Kindle Tracker** (or send `POST /stop` with `X-Tracker-Token`). On the device's next poll (press the power button if it is currently suspended to trigger an immediate poll), the server replies `205 Reset Content`, and FolioCast cleanly restarts `lab126_gui` and returns to Kindle Home. *(Click **Resume Tracker** before relaunching FolioCast.)*
- **In `resident` mode**: Press the physical **power button** once to exit cleanly back to Kindle Home.
- **Emergency recovery**: Hold the physical power button for ~15 seconds to force a hardware reboot, or switch the device to `resident` mode / queue `start-framework` or `reboot` from the Web UI fleet table.
