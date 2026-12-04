# FolioCast (E-Ink Dashboard & Kindle Paperwhite Client)

**FolioCast** is a self-hosted, low-power e-ink dashboard server and native Go client built for jailbroken Amazon Kindle devices (**Kindle Paperwhite 5 / PW5**) and modern web browsers.

Out of the box, it renders real-time transit, micro-mobility, and local weather dashboards (defaulting to Hoboken City Hall, NJ, and fully customizable to your address):
- **NJ Transit Route 126** NYC-bound departures via GTFS-BUS static + GTFS-RT feeds (with BUSDV2 JSON and public GraphQL fallbacks) and automatic dual-corridor Washington St / Clinton St stop selection.
- **Citi Bike** live dock & e-bike availability via GBFS feeds with automatic nearest-station discovery and pedestrian walk-time calculation.
- **Local Weather & 4-Day Forecast** via Open-Meteo (zero API keys required) with precipitation probability radar cards.
- **Modular Custom Dashboards** built with a declarative JSON layout DSL (`config/dashboards/`), supporting external HTTP/JSON sources such as Home Assistant.

---

## Quick Start (< 2 Minutes)

Run the FolioCast server on any Linux host, macOS machine, or Raspberry Pi:

### Option A: Docker Compose (Recommended)

```bash
# 1. Clone the repository
git clone https://github.com/mike10010100/foliocast.git
cd foliocast

# 2. (Optional) Copy environment template and configure NJT credentials / location
cp .env.example .env
chmod 600 .env

# 3. Start the server (unsigned dev build)
docker compose up -d
```

For production deployments with cryptographically signed Kindle OTA updates:

```bash
make keygen      # Generates secrets/ota_ed25519.key once (back it up!)
make deploy      # Builds signed foliocast:vX.Y.Z + latest and runs healthchecks
```

### Option B: Local Python Server

```bash
# 1. Install dependencies (or run 'mise install' to install Go 1.27, Python 3.14 & linters)
python3 -m pip install -r requirements.txt

# 2. Start the server
python3 server/server.py
```

> [!NOTE]
> If deploying to a Kindle using Option B, compile the static ARMv7 client first via `make build` (or `ALLOW_UNSIGNED=1 make build` for unsigned local testing) so `tracker-arm` is served at `/foliocast-arm` and `/tracker-arm`. Option A (Docker Compose) compiles and signs the binary automatically.

### View in Your Browser

Once started, open these URLs in your web browser:
- **Live Web Dashboard, Fleet & Schedule Manager**: [`http://localhost:8000`](http://localhost:8000)
- **Rendered Kindle PW5 E-Ink Image (Landscape)**: [`http://localhost:8000/dashboard.png?kindle=pw5&rotate=0`](http://localhost:8000/dashboard.png?kindle=pw5&rotate=0)
- **Standard 800×480 Preview**: [`http://localhost:8000/dashboard.png`](http://localhost:8000/dashboard.png)
- **Health Check**: [`http://localhost:8000/healthz`](http://localhost:8000/healthz)

---

## Dashboard Views & User Interface

The dashboard automatically adapts its layout to the time of day and active schedule phase:

```text
+-------------------------------------------------------------------------+
| [CITI BIKE] HOBOKEN MORNING DOCKS          87% [⚡]  (☼)    8:15 AM     |
|             HOBOKEN CITY HALL • E-BIKE PRIORITY            Thu, Dec 3   |
+------------------------------------+------------------------------------+
|  CITI BIKE DOCKS (MORNING HERO)    |  NJ TRANSIT ROUTE 126 BUSES        |
|  Washington & 1st:  12 bikes [6 ⚡] |  Washington & 1st: 3 min, 11 min   |
|  Clinton & 1st:      8 bikes [4 ⚡] |  Clinton & 1st:    6 min, 18 min   |
|  Hudson & 1st:       4 bikes [2 ⚡] |  Badges: WALK NOW / ON TIME        |
+------------------------------------+------------------------------------+
| [ ● BUSES ]     [ CITI BIKE ]     [ WEATHER ]     [ ↻ REFRESH ]         |
+-------------------------------------------------------------------------+
```

- **Morning View (5:00 AM – 12:00 PM)**: Prioritizes Citi Bike dock availability and e-bike counts with a compact Route 126 departure bar (or expands bus cards to full height when micro-mobility is disabled/out of coverage).
- **Evening View (12:00 PM – 5:00 AM)**: Prioritizes NJ Transit Route 126 departures with live countdowns (switching to clock times such as `4:09 PM` when departures are 60+ minutes out), honest `ON TIME` vs `SCHEDULED` badges, and a Citi Bike summary bar.
- **Weather View**: Local conditions, 3-column telemetry grid (feels-like, humidity, wind), precipitation probability gauge, and 4-day forecast strip.
- **Modular Dashboards**: Custom views defined via JSON in `config/dashboards/` (e.g. `weather.json`, with reference templates in [`config/dashboards.example/`](config/dashboards.example/README.md)).
- **Auto-Switching & Non-Destructive Web UI**: Automatically selects the right view by schedule window/hour, with in-place web dashboard preview refresh, inline accessible diagnostics modal, and live schedule editor.

---

## Kindle Paperwhite 5 Setup

Turn a jailbroken Kindle Paperwhite 5 into an ultra-low-power, wall-mounted e-ink dashboard:

### Option 1: Automated USB Installer (Recommended)

Connect your Kindle over USB and run:

```bash
./scripts/install_kindle_usb.sh
```

The installer detects your Kindle mount (or guides you through mounting/permissions), cross-compiles the static ARMv7 `foliocast-arm` binary with your version and Ed25519 release public key, installs `FolioCast.sh` (plus a `TransitTracker.sh` compatibility copy), and stages `foliocast-arm` and `foliocast_backup` in `/documents/` for immediate offline boot. You can also pass a custom mount path and optional server URL:

```bash
./scripts/install_kindle_usb.sh /media/$USER/Kindle http://192.168.1.100:8000
```

### Option 2: Manual Launcher Copy

1. Connect the Kindle over USB.
2. Copy the launcher script to the Kindle's `documents/` folder:
   ```bash
   cp client-go/launcher/FolioCast.sh /Volumes/Kindle/documents/
   ```
3. Safely eject the Kindle, open your Library, and tap **"FolioCast"**.

### Zero-Configuration Discovery

On first launch, `FolioCast.sh` probes `foliocast.local` via mDNS, the default gateway and ARP neighbors, and a batched `/24` subnet sweep, verifying the server via `/identity` and `/healthz`. Once running, the Go client also supports UDP broadcast discovery (`FOLIOCAST_DISCOVER` on port 8001) and `/24` subnet sweeps with cryptographic server verification.

*(Optional manual override: Create `foliocast_server.txt` — or legacy `tracker_server.txt` — in the Kindle's `documents/` directory containing your server URL, e.g. `http://192.168.1.100:8000`.)*

> [!TIP]
> For Kindle jailbreak prerequisites, evdev mapping, power management, and exiting instructions, see the **[Hardware & Kindle Paperwhite Guide](docs/hardware_kindle.md)**.

---

## Touch Controls & Hardware Gestures

When running interactively on a Kindle Paperwhite:

| Input / Gesture | Location | Action |
|---|---|---|
| **BUSES** | Bottom button bar | Switches to Route 126 Bus departures view (`evening`). |
| **CITI BIKE** | Bottom button bar | Switches to Citi Bike availability view (`morning`). |
| **WEATHER** | Bottom button bar | Switches to local weather and 4-day forecast view (`weather`). |
| **↻ REFRESH** | Bottom button bar | Forces an immediate data refresh. |
| **Brightness (☼)** | Top-right header | Cycles frontlight: **Off (0)** → **Cozy (8, warmth 12)** → **Bright (18, warmth 8)** → **Off (0)**. |
| **Single Tap** | Main content area | Extends an active interaction session without altering the view or frontlight. |
| **Double Tap** | Main content area (< 380ms) | Forces an immediate refresh (deliberately does not exit). |
| **Top-Left / Top-Right Tap** | Top corners | Forces an immediate refresh. |
| **Bottom-Left Tap** | Bottom-left corner | Cycles across active dashboard views. |
| **Power Button** | Hardware button | **Sleep/suspend mode (default)**: wakes suspended device into a 90s interactive session (ignored while awake). **Resident mode**: cleanly exits back to Kindle Home. |

> [!NOTE]
> In dedicated low-power mode (`sleep-suspend`, the Docker default), exit cleanly to Kindle Home from the Web UI (**Stop Kindle Tracker** / `POST /stop`, which sends HTTP `205 Reset Content`).

---

## Schedule & Power Management

FolioCast uses a two-layer state machine to conserve battery while keeping commute windows responsive:

- **Peak Phases (Weekdays 7:30–9:30 AM, 4:30–7:00 PM)**: 60-second polling cadence, interactive display, and cozy frontlight illumination (no kernel suspend).
- **Off-Peak Phase**: 10-minute polling interval with frontlight off and suspend-to-RAM enabled (inert bottom status strip).
- **Overnight Phase (10:00 PM – 6:00 AM)**: Deep low-power sleep with 60-minute polling (static schedule only, no GTFS-RT polling). Kernel suspend-to-RAM uses hardware RTC wakealarms clamped to the next phase boundary, while keeping `preventScreenSaver=1` asserted so Amazon's `powerd` never hijacks the device into deep hibernation.

### Customizing the Schedule

Customize the schedule via `config/schedule.json` or live in the browser at `http://localhost:8000`:
- **Web UI Editor**: View active windows, inspect the next 24 hours of transitions, apply temporary phase/fast-poll overrides, or edit and validate schedule JSON live.
- **Hot-Reloading**: Changes to `config/schedule.json` reload automatically via file stat checks without restarting the server.
- See the **[Schedule State Machine Documentation](docs/architecture.md#24-schedule-state-machine-serverstate_machinepy-serverschedulepy)** for full syntax and behavior.

---

## Location Auto-Discovery & Customization

FolioCast automatically selects transit stops and bike docks for your coordinates:
- **Dual-Corridor Bus Selection**: Pairs the closest inbound **Washington Street** stop with the closest inbound **Clinton Street** stop along NJ Transit Route 126 using pedestrian walking distance (1.25× urban circuity, 80 m/min).
- **Citi Bike Auto-Discovery**: Queries live GBFS feeds with a 6-tier fallback (in-memory → 24-hour disk cache → live GBFS → stale cache → bundled 2,519-station offline seed → defaults).
- **Adaptive Display**: Outside Citi Bike coverage or when micro-mobility is disabled, the morning view dynamically expands bus departure cards to full height with zero dead space.

### Configuring Your Location

By default, FolioCast uses **Hoboken City Hall, Hoboken, NJ** (`40.7371, -74.0305`). Customize your location in three ways:

#### 1. Configuration File (`config/location.json`)

```bash
cp config/location.example.json config/location.json
```

```json
{
  "version": 1,
  "latitude": 40.7371,
  "longitude": -74.0305,
  "location_name": "Hoboken City Hall",
  "address": "94 Washington St",
  "city": "Hoboken",
  "state": "NJ",
  "route": "126",
  "destination": "NYC PORT AUTHORITY",
  "enable_micromobility": true,
  "max_walk_minutes": 15,
  "citibike_max_stations": 6,
  "stops_override": null
}
```
*Changes to `config/location.json` hot-reload automatically without restarting the server.*

#### 2. Environment Variables

Configure overrides in `.env` or container environment (precedence over `config/location.json`):

```bash
TRACKER_LATITUDE=40.7371
TRACKER_LONGITUDE=-74.0305
TRACKER_LOCATION_NAME="Hoboken City Hall"
TRACKER_ENABLE_MICROMOBILITY=true
TRACKER_MAX_WALK_MINUTES=15
```

#### 3. Live REST API

- **Inspect**: `curl http://localhost:8000/api/location`
- **Update**: `curl -X POST -H "X-Tracker-Token: $TRACKER_CONTROL_TOKEN" -H "Content-Type: application/json" -d '{"config": {"latitude": 40.7371, "longitude": -74.0305}}' http://localhost:8000/api/location`
- See the **[HTTP API Reference](docs/api.md#5-location-configuration--auto-discovery-api)** for full schema details.

---

## Architecture Overview

```mermaid
flowchart TD
    subgraph Cloud["External Telemetry Feeds"]
        direction LR
        GTFS["NJ Transit GTFS-BUS (Static + GTFS-RT)"]
        NJT["NJ Transit BUSDV2 & GraphQL Fallback"]
        GBFS["Citi Bike GBFS Live Feed"]
        METEO["Open-Meteo Weather API"]
    end

    subgraph Host["Host Python Server (server/)"]
        Ingest["Telemetry Ingestion (gtfs_bus.py, bus_tracker.py, citibike.py, weather.py)"]
        Canvas["Native Canvas & DSL Renderer (render_dashboard.py, dashboard_dsl.py)"]
        HttpServer["HTTP, Discovery & OTA Server (server.py :8000, discovery.py :8001/mDNS)"]
        Ingest --> Canvas --> HttpServer
    end

    subgraph Kindle["Kindle Paperwhite 5 (client-go/ & launcher/)"]
        Client["foliocast-arm Native Go Client (Conditional Polling, Policy & OTA)"]
        Pipeline["E-Ink Framebuffer, Touch Gestures & RTC Power Subsystems"]
        Hardware["Kindle Hardware (/dev/fb0, /dev/input/*, /sys/class/rtc/rtc0)"]
        Client --> Pipeline --> Hardware
    end

    GTFS --> Ingest
    NJT --> Ingest
    GBFS --> Ingest
    METEO --> Ingest
    HttpServer ==>|"HTTP Polling (ETag 304) & Signed OTA"| Client
```

- **Multi-Tier Arrival Engine**: Queries NJ Transit GTFS-BUS static schedules merged with GTFS-RT protobuf trip updates & vehicle occupancy first, falling back seamlessly to DepartureVision BUSDV2 JSON and NJ Transit's public GraphQL API.
- **Native Resolution Rasterization**: Renders directly at the Kindle PW5's native 1648×1236 panel resolution via `ScaledDraw` rather than upscaling low-resolution bitmaps.
- **Zero-Transfer 304 Not Modified**: Conditional HTTP requests (`ETag` / `If-None-Match`) prevent redundant e-ink refreshes when dashboard pixels haven't changed.
- **Zero External Go Dependencies**: The Kindle client uses 100% Go standard library for minimal footprint, static compilation, and embedded reliability.

---

## Security & Cryptographic Trust

- **Ed25519 Root of Trust**: OTA binary updates and per-build server identity certificates are signed with an Ed25519 root release key (`secrets/ota_ed25519.key`, never committed or baked into Docker layers).
- **Compile-Time Pinning**: The base64 release public key is embedded into the Go client at compile time; untrusted manifests, downgrades, or tampered binaries are rejected.
- **Per-Response Authentication**: Dashboard and `/identity` responses are signed (`X-Tracker-Auth` + `X-Tracker-Cert`) over a fresh client nonce (`X-Tracker-Nonce`), status, body SHA-256, and control headers.
- **Zero-Bypass Control Plane**: Administrative endpoints (`/schedule`, `POST /api/location`, `POST /dashboards`, `/devices`, `/action`, `/mode`, `/diag`, `/diag/request`, `/stop`, `/resume`) strictly enforce constant-time `X-Tracker-Token` verification with no loopback bypass.
- See the **[Security Specification & Cryptographic Model](docs/security.md)** for full details.

---

## Technical Documentation Index

Explore the [`docs/`](docs/) directory for complete specifications:

| Document | Focus & Audience | Key Contents |
|---|---|---|
| **[Documentation Hub](docs/README.md)** | All Users & Developers | Onboarding guide by persona, key concepts, and troubleshooting FAQ. |
| **[Architecture & Design](docs/architecture.md)** | Systems Engineers | System topology, arrival engine, modular DSL, schedule state machine, fleet registry, and location discovery. |
| **[Hardware & Kindle Guide](docs/hardware_kindle.md)** | Kindle Users & Deployers | PW5 specs, USB installer, bootstrap launcher, touch controls, `lipc` power management, and FAQ. |
| **[HTTP API & Protocol](docs/api.md)** | Integrators & Developers | Endpoint reference, query parameters, headers, JSON schemas, and control plane commands. |
| **[Security Specification](docs/security.md)** | Security Auditors | Ed25519 trust chain, OTA manifests, authenticated responses, constant-time checks, CSP, and container hardening. |
| **[Developer Guide](docs/development.md)** | Contributors & Maintainers | `mise` setup (Go 1.27 / Python 3.14), Makefile targets, fuzzing/mutation testing, coverage gates, and CI/CD. |

---

## Developer Verification & Testing

Run the full verification pipeline across all stacks with `mise` and the unified `Makefile`:

```bash
# 1. Install pinned runtimes & development dependencies
mise install
python3 -m pip install -r requirements-dev.txt

# 2. Run the complete quality verification pipeline
make check

# Or run individual verification suites:
make fmt-check    # Check Go and Python formatting
make lint         # Run all linters (go vet, golangci-lint, mypy, ruff, shellcheck, check-mermaid)
make test         # Run all unit & integration tests (Go -race, Python unittest, Shell)
make coverage     # Enforce coverage gates (Go >= 93%, Python >= 92%)
make fuzz         # Run 6 Go native fuzz targets (smoke test)
make mutate-py    # Run targeted mutmut mutation testing on server/identity.py
```

### Verification Status
- **Go Client**: `93.5%` statement coverage (gate: `93%`, tested with `-race` + 6 native fuzz targets).
- **Python Server**: `93%` branch coverage across `698` tests in 29 test files covering `27` server modules (gate: `92%`, plus Hypothesis property tests and `mutmut` mutation testing).
- **Shell Launcher & Release Gates**: `10/10` launcher integration tests + SemVer/CHANGELOG verification tests passing with ShellCheck compliance.

---

## License

This project is open-source under the [MIT License](LICENSE).
