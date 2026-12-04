# Architecture & System Design

**FolioCast** is a multi-tier e-ink dashboard system engineered to deliver real-time transit, micro-mobility, weather, and custom telemetry to ultra-low-power displays (specifically jailbroken Amazon Kindle Paperwhite 5 devices) and web browsers with minimal energy consumption and end-to-end cryptographic verification.

---

## 1. System Topology

```mermaid
flowchart TD
    subgraph External["External Telemetry Feeds"]
        GTFS["NJ Transit GTFS-BUS (Static + GTFS-RT)"]
        NJT_DV["NJ Transit DepartureVision (BUSDV2 JSON)"]
        NJT_GQL["NJ Transit GraphQL Public Fallback"]
        GBFS["Citi Bike GBFS Live Feed"]
        METEO["Open-Meteo Weather API"]
        HTTP_SRC["External JSON / Home Assistant"]
    end

    subgraph Server["Host Server (server/)"]
        direction TB
        Ingest["Telemetry Ingestion\n(gtfs_bus.py, bus_tracker.py, citibike.py, weather.py)"]
        LocEngine["Location & Auto-Discovery\n(location.py, citibike_discovery.py, transit_provider.py)"]
        DataSources["Data Sources Engine\n(data_sources.py)"]
        DashRegistry["Dashboard DSL & Registry\n(dashboard_dsl.py, dashboards.py)"]
        Layout["Canvas Rendering Engine\n(canvas.py, morning_view.py, evening_view.py, render_dashboard.py)"]
        ScheduleEngine["Schedule & Lighting Governor\n(state_machine.py, schedule.py)"]
        FleetReg["Device Registry & State Store\n(device_registry.py)"]
        HttpServer["HTTP / Telemetry / OTA Server\n(server.py on Port 8000)"]
        DiscoveryResp["Discovery Responder\n(discovery.py on UDP 8001 / mDNS _foliocast._tcp.local.)"]

        LocEngine --> Ingest
        Ingest --> DataSources
        DataSources --> DashRegistry
        DashRegistry --> Layout
        ScheduleEngine --> HttpServer
        FleetReg --> HttpServer
        Layout --> HttpServer
    end

    subgraph Client["Kindle Paperwhite Client (client-go/)"]
        direction TB
        Bootstrap["FolioCast.sh\n(Cascading LAN Discovery & Supervisor)"]
        GoBinary["foliocast-arm Native Binary"]

        subgraph Subsystems["foliocast-arm Subsystems"]
            Disc["discovery.go (UDP 8001 FOLIOCAST_DISCOVER & /24 Sweep)"]
            Http["dashboard.go (Conditional Polling, ETag Cache & OTA)"]
            Sec["security.go & internal/otasig (Ed25519 & Constant-Time SHA-256)"]
            Ev["input.go & gesture.go (Evdev Touch & Gesture Router)"]
            Overlay["interaction.go (Interaction Overlay & Policy Parser)"]
            Disp["kindle.go & panel.go (Framebuffer Geometry, eips & Frontlight)"]
            PwrMgmt["power.go (Clamped RTC Wakealarm & Kernel Suspend)"]
            Act["actions.go & launcher.go (Allowlisted Actions & Self-Update)"]
        end

        Bootstrap -->|Launch & Recovery| GoBinary
        GoBinary --> Subsystems
    end

    subgraph HW["Kindle Hardware"]
        FB["E-Ink Display (/dev/fb0)"]
        Touch["pt_mt Digitizer (/dev/input/event1)"]
        Pwr["bd71828-pwrkey (/dev/input/event0)"]
        Light["Frontlight Controller (lipc / powerd)"]
        RTC["Hardware RTC (/sys/class/rtc/rtc0/wakealarm)"]
    end

    External --> Ingest
    HttpServer -->|"dashboard.png, Signed OTA, X-Tracker-Policy"| Http
    Disc --> DiscoveryResp
    Disp --> FB
    Touch --> Ev
    Pwr --> Ev
    Http --> Light
    PwrMgmt --> RTC
```

---

## 2. Server Architecture (`server/`)

The server comprises **27 Python modules** running on **Python 3.14** (matching `.mise.toml`, `Dockerfile`, and CI; compatible with Python 3.11+) on Linux, macOS, or Raspberry Pi hosts.

### 2.1 Multi-Tier Arrival & Telemetry Engine
- **Primary Bus Source — GTFS-BUS (`server/gtfs_bus.py`)**: `GTFSBusTracker` downloads and indexes NJ Transit's static GTFS timetable (`getGTFS`, cached as `<CACHE_DIR>/gtfs_index.json` with a 20-hour TTL and background warm-up) and merges live GTFS-RT protobuf trip updates (`getTripUpdates`) and vehicle occupancy (`getVehiclePositions`) when `allow_realtime` is enabled by the active schedule phase.
- **Secondary Bus Fallback — BUSDV2 & GraphQL (`server/bus_tracker.py`)**: If GTFS-BUS yields no arrivals or fails, `NJTransitBusTracker` queries NJ Transit DepartureVision BUSDV2 JSON (`getBusDV`, with automatic 23-hour token minting) and falls back automatically to NJ Transit's public GraphQL endpoint (`BusArrivalsByStopID`, no credentials required).
- **Citi Bike Telemetry (`server/citibike.py`)**: `CitiBikeTracker` consumes live GBFS `station_status.json` feeds with 30-second caching, 15-minute stale-data tolerance (never papering over outages with mock counts), and e-bike-first sorting.
- **Meteorology Telemetry (`server/weather.py`, `server/weather_icons.py`)**: `WeatherTracker` fetches current conditions, humidity, wind, precipitation probability, and multi-day forecasts from Open-Meteo (zero API keys required) synced automatically to the active `LocationConfig` coordinates, with 15-minute TTL caching and vector e-ink weather icons.

### 2.2 Dynamic Layout & Resolution Engine
- **Resolution-Native Rendering (`server/canvas.py`, `server/kindle_image.py`)**: Draws directly at the client's native panel resolution (default 1648×1236 landscape for Kindle PW5, scaled from an 800px logical coordinate space via `ScaledDraw`, then rotated 90° counter-clockwise for the portrait framebuffer) instead of upscaling low-resolution bitmaps.
- **Morning vs. Evening Hero Views (`server/morning_view.py`, `server/evening_view.py`, `server/render_dashboard.py`)**:
  - `morning` (5:00 AM – 12:00 PM): Hero presentation focused on Citi Bike dock & e-bike availability with a compact Route 126 bus bar. Automatically expands bus cards to full height when micro-mobility is disabled or out of coverage.
  - `evening` (12:00 PM – 5:00 AM): Hero presentation prioritizing Route 126 departures with a Citi Bike summary strip.
  - `auto`: Follows the active schedule window's `view` when configured, falling back to the local hour rule (`5 <= hour < 12` → `morning`, else `evening`).
- **Off-Peak Hero Formatting & Badge Honesty (`server/canvas.py`)**:
  - `format_hero_eta` renders live minutes (`5 MIN` / `DUE`) under 60 minutes, switches to readable departure clock times (`4:09 PM`) or `2h 40m` at 60+ minutes, and normalizes unmonitored status labels to canonical abbreviations (`SCHED`, `CANC`, `DELAY`).
  - `resolve_badge` and `is_arrival_live` distinguish live tracked vehicles (`ON TIME`) from unmonitored timetable runs (`SCHEDULED`), alongside actionable commute badges (`ALL ABOARD`, `RUN!`, `WALK NOW`, `GET READY`).
  - `ellipsize_to_width` enforces strict text containment inside cards and headers to prevent glyph collisions.

### 2.3 Modular Dashboard Architecture & Layout DSL (`server/dashboard_dsl.py`, `server/dashboards.py`, `server/data_sources.py`)
- **Declarative Layout Engine**: Flexbox-inspired vertical (`VStack`), horizontal (`HStack`), and styled container (`Box` / `card`) primitives with recursive coordinate computation and bounded canvas rendering.
- **Universal & Transit Component Library**:
  - `HeaderWidget`: Badge, title, ellipsized subtitle, clock, date, brightness button, and live battery indicator.
  - `MetricCardWidget`: Highlighted single-metric cards with dynamic font fitting, units, sub-labels, and proportional precipitation progress gauge (`0%` / `50%` / `100%`) on tall displays.
  - `EntityListWidget`: Multi-row tabular status lists for transit stations, sensor entities, or bus routes.
  - `TextNoticeWidget`: Framed announcement, advisory, or sleep notice banners.
  - `ButtonBarWidget`: Interactive bottom button bar (`BUSES | CITI BIKE | WEATHER | ↻ REFRESH`) aligned 1:1 with Kindle hardware touch zones and desktop web navigation.
  - `WeatherHeroWidget` & `WeatherForecastWidget`: Current weather conditions, 3-column telemetry grid (`FEELS LIKE`, `HUMIDITY`, `WIND SPEED`) on tall displays, vector weather icons, and multi-day forecast strip.
  - `BusHeroWidget` & `BusBarWidget`: Route 126 arrival countdown cards and compact departure bars.
  - `CitiBikeHeroWidget` & `CitiBikeBarWidget`: Citi Bike dock/e-bike availability cards and bars.
- **Pluggable Data Source Engine (`server/data_sources.py`)**:
  - Built-in sources: `SystemDataSource`, `NJTransitDataSource`, `CitiBikeDataSource`, `WeatherDataSource`, `StaticDataSource`.
  - `HttpJsonDataSource`: Queries arbitrary external JSON endpoints (e.g. Home Assistant, IoT sensors) with `${ENV_VAR}` header expansion, TTL caching, and dot/bracket field path extraction (`attributes.temperature`, `states[0].state`).
- **Dashboard Registry & Hot-Reloading (`server/dashboards.py`)**:
  - Built-in presets: `morning`, `evening`, `weather` (with backward-compatible aliases `bus_focus`/`buses` → `evening` and `citibike_focus`/`bikes` → `morning`).
  - Reference DSL templates live in `config/dashboards.example/` (`bus_focus.json`, `citibike_focus.json`, `README.md`).
  - Active custom layouts live in `config/dashboards/<id>.json` (or `$DASHBOARDS_DIR`) and hot-reload on disk modification without restarting the server.

### 2.4 Schedule State Machine (`server/state_machine.py`, `server/schedule.py`)

The schedule is a configurable two-layer state machine. The server owns **layer 1** (the time-driven *phase*), and the client owns **layer 2** (the event-driven *interaction overlay*: `idle` → `session` → `hold`). Overlay parameters are configured on the server and delivered in the signed `X-Tracker-Policy` header.

```mermaid
stateDiagram-v2
    direction LR
    offpeak --> peak: window start
    peak --> offpeak: window end
    offpeak --> overnight: window start
    overnight --> offpeak: window end
```

Each phase defines presentation, cadence, lighting, telemetry, and suspend behavior:

| Phase key | Meaning | Default `peak` | Default `offpeak` | Default `overnight` |
|---|---|---|---|---|
| `poll_interval` | `X-Kindle-Poll-Interval` (30–7200 s) | `60` | `600` | `3600` |
| `presentation` | `interactive` / `idle` / `dormant` | `interactive` | `idle` | `dormant` |
| `status_note` | Bottom-strip text for non-interactive faces (`{until}` replaced with phase end) | `""` | `"PRESS POWER BUTTON TO INTERACT"` | `"SLEEPING — back at {until} · press power to interact"` |
| `lighting` | Frontlight `brightness` / `warmth` (0–24) | `8` / `12` | `0` / `0` | `0` / `0` |
| `realtime` | Allow GTFS-RT live feeds (else static timetable only) | `true` | `true` | `false` |
| `suspend` | Client may deep-suspend to RAM between polls | `false` | `true` | `true` |
| `view` | Optional phase default view (built-in defaults set `view` on peak windows instead: `07:30–09:30` → `morning`, `16:30–19:00` → `evening`) | *(window-driven)* | *(unset)* | *(unset)* |
| `views` | Optional list (up to 8) of view IDs available for manual touch cycling | *(unset)* | *(unset)* | *(unset)* |
| `interaction_view` | Optional view shown when woken into an interactive session | *(unset)* | *(unset)* | *(unset)* |

**Windows** select the active phase in order (**first match wins**). `days` defaults to all 7 days. A window with `start > end` wraps past midnight and belongs to the day it *starts* on. Outside every window, `default_phase` (`offpeak`) applies. Configuration precedence (lowest → highest): built-in defaults → `config/schedule.json` (`$SCHEDULE_CONFIG`) → legacy env vars (`PEAK_AM_START`, etc., when custom windows aren't defined) → runtime overrides (`FORCE_PHASE`, `FORCE_FAST_POLL`, or `POST /schedule`).

**Web Dashboard & Schedule Management (`server/server.py`)**:
- `GET /` serves the live dashboard preview, fleet controls, and an interactive schedule manager with 24-hour transition badges, runtime override controls, and a live JSON editor.
- Smart 30-second auto-refresh updates the preview image in place and skips full page reloads while the schedule editor drawer, input fields, or inline `<dialog id="diagModal">` are active.
- `POST /schedule` validates and atomically persists changes to `$SCHEDULE_CONFIG` (`config/schedule.json`), falling back to `<CACHE_DIR>/schedule.json` if mounted read-only.

**Signed Policy Header**:
```http
X-Tracker-Policy: v=1;phase=peak;until=1760103000;suspend=0;session=90;fast=600;hold=2700;sl=8,12;views=weather,morning,evening
```

### 2.5 Multi-Device Fleet Registry (`server/device_registry.py`)
- **Auto-Registration & Bounded Memory**: Incoming device requests carrying `X-Tracker-Client-ID` (or device telemetry headers/params) auto-register up to `TRACKER_MAX_DEVICES` (default `64`), evicting the oldest offline (or oldest seen) device when full. Browser previews do not register phantom devices.
- **Isolated Per-Device State**:
  - Telemetry: IP address, battery percentage, charging state, client version, Kindle firmware version, current/target run mode, and last-seen timestamp (online cutoff: `max(120s, 2.5 * poll_interval)`).
  - Command Queues: Per-device queues for `X-Tracker-Action`, `X-Tracker-Diag`, and sticky `X-Tracker-Mode`.
  - Disk Persistence: Per-device logs (`client.log`) and diagnostic dumps (`diagnostics.txt`) stored under `<CACHE_DIR>/devices/<client_id>/` (each capped at 512 KiB).

### 2.6 Location Configuration & Multi-Modal Transit Auto-Discovery (`server/location.py`, `server/citibike_discovery.py`, `server/transit_provider.py`, `server/transit_catalog.py`)
- **Location Store & Atomic Persistence (`server/location.py`)**: `LocationConfigStore` manages coordinates, civic metadata, route, and micro-mobility settings with stat-based hot-reloading (`(st_mtime_ns, st_size)`), thread-isolated atomic writes (`.tmp.<pid>.<tid>.<uuid>` + `os.replace`), and read-only fallback to `<CACHE_DIR>/location.json`.
- **Layered Precedence**:
  1. Built-in default: **Hoboken City Hall, Hoboken, NJ** (`40.7371, -74.0305`, `94 Washington St`).
  2. File: `config/location.json` (or `$LOCATION_CONFIG`).
  3. Environment variables: `TRACKER_LATITUDE`, `TRACKER_LONGITUDE`, `TRACKER_LOCATION_NAME`, `TRACKER_ADDRESS`, `TRACKER_CITY`, `TRACKER_STATE`, `TRACKER_ROUTE`, `TRACKER_DESTINATION`, `TRACKER_ENABLE_MICROMOBILITY`, `TRACKER_MAX_WALK_MINUTES`, `TRACKER_CITIBIKE_MAX_STATIONS`.
- **Citi Bike GBFS Auto-Discovery (`server/citibike_discovery.py`)**: `CitiBikeCatalog` implements a 6-tier fallback sequence:
  1. In-memory catalog cache
  2. Fresh disk cache (`<CACHE_DIR>/citibike_stations.json`, 24-hour TTL)
  3. Live GBFS `station_information.json` fetch
  4. Stale disk cache (> 24h)
  5. Bundled offline seed (`server/data/citibike_stations_seed.json`, 2,519 NYC/NJ stations)
  6. Emergency built-in defaults
- **Pedestrian Geometry**: Haversine great-circle distance scaled by an urban circuity factor of 1.25× at 80 m/min walking speed (supporting `walk_min=0` when at/adjacent to a stop).
- **Dual-Corridor Bus Stop Selection (`server/transit_provider.py`, `server/transit_catalog.py`)**: `Hoboken126Provider` evaluates 14 curated Route 126 inbound stops (8 Washington St, 6 Clinton St) to pair the closest Washington St stop (index 0) with the closest Clinton St stop (index 1), or honors explicit `stops_override` entries (up to 16 stops). Additional municipal providers can be registered via `@register_transit_provider(city, route)`.

---

## 3. Client Architecture (`client-go/`)

The Kindle client is a statically linked **Go 1.27** binary compiled for Linux ARMv7 (`CGO_ENABLED=0 GOOS=linux GOARCH=arm GOARM=7`) with **zero external third-party Go dependencies** (100% Go standard library).

### 3.1 Subsystems Breakdown

| Subsystem | Source File(s) | Responsibility |
|---|---|---|
| **Entrypoint & Lifecycle** | `client-go/main.go`, `client-go/config.go`, `client-go/runtime.go` | CLI flag/env resolution, run modes (`resident`, `oneshot`, `sleep`, `sleep-suspend`), private `/tmp/transit-tracker` directory (`0700`), signal handling, and stderr log rotation. |
| **Discovery** | `client-go/discovery.go` | LAN auto-discovery via UDP broadcast (`FOLIOCAST_DISCOVER` / `FOLIOCAST_OFFER` on port 8001) and parallel `/24` subnet sweep, with sender-IP enforcement and authenticated `/identity` verification. |
| **Security & Crypto** | `client-go/security.go`, `client-go/internal/otasig` | Private LAN IP validation (`AdoptableServerURL`, rejecting public & loopback IPs), constant-time `VerifySHA256`, Ed25519 manifest/cert verification, and dual-format response auth (`transit-tracker-resp-v2` with `v1` fallback). |
| **HTTP & OTA Engine** | `client-go/dashboard.go`, `client-go/ota.go` | Conditional polling (`If-None-Match` / `ETag`), response auth verification, HTTP `205` remote stop handling, SemVer OTA checks with exponential backoff (5m → 6h), atomic staging, and `syscall.Exec` hot-reload. |
| **Input & Gestures** | `client-go/input.go`, `client-go/events.go`, `client-go/gesture.go` | Non-blocking evdev reader across `/dev/input/event*` (16/24-byte `input_event` detection), coordinate transform to 800px design space, debounced tap/double-tap/corner/button-bar routing, and power-key handling. |
| **Interaction Overlay** | `client-go/interaction.go`, `client-go/schedule.go` | Strict `X-Tracker-Policy` parser, `idle → session → hold` state machine, boundary clamping, fast-poll hold, and session lighting control. |
| **Power Management** | `client-go/power.go` | Low-power sleep loop, Wi-Fi radio toggling (`wirelessEnable`), boundary-clamped `/sys/class/rtc/rtc0/wakealarm`, `/sys/power/state` suspend-to-RAM, power-button wake detection, and `powerd` hibernation inhibition. |
| **Display & Lighting** | `client-go/kindle.go`, `client-go/panel.go`, `client-go/lighting.go` | Framebuffer geometry detection (`fb0/modes` → `fb0/virtual_size` → PW5 fallback), `eips -f -g` rendering, bounded-timeout `lipc` helpers, and frontlight cycling (`flIntensity` + `schedAmberLevel`). |
| **Device Identity & Battery** | `client-go/client_id.go`, `client-go/battery.go` | Hardware serial via `lipc` (`serialNumber`) with hidden UUID fallback (`/mnt/us/documents/.tracker_client_id.txt`); battery percentage & charging via `lipc` with sysfs fallback. |
| **Diagnostics & Logging** | `client-go/diagnostics.go`, `client-go/client_log.go` | Passive & active device diagnostics (capped at 60,000 bytes for server's 64 KiB limit) and single-goroutine serialized `/log` streaming. |
| **Actions & Launcher Sync** | `client-go/actions.go`, `client-go/launcher.go` | Allowlisted remote maintenance actions (`restart`, `reboot`, `update`, `clear_backup`, `disable-ads`, framework/sleep/wake probes) and `//go:embed` atomic self-update of `FolioCast.sh` (upgrading legacy `TransitTracker.sh`). |

### 3.2 Client Identification
1. Queries Kindle hardware serial via `lipc-get-prop com.lab126.system serialNumber`.
2. Falls back to a persistent RFC 4122 v4 UUID in `/mnt/us/documents/.tracker_client_id.txt` (hidden dotfile so Kindle indexing ignores it, automatically migrating legacy `/mnt/us/documents/tracker_client_id.txt`).
3. Sends `X-Tracker-Client-ID: <id>`, `X-Tracker-Client-Version`, and `X-Tracker-Firmware` on every poll and telemetry upload.

### 3.3 Interaction Overlay & Low-Power Sleep Machine
The client runs an event-driven interaction overlay that coordinates user input with the server's schedule policy:

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Idle
    Idle --> Session: EvPowerWake
    Session --> Session: EvTouch (extends hold)
    Session --> Hold: EvSessionEnd (timeout)
    Idle --> Hold: EvDataTap / EvViewTap / EvLightTap
    Hold --> Session: EvPowerWake
    Hold --> Idle: EvPhaseChanged (clears overrides)
    Hold --> Idle: EvTick (timers expired)
```

1. **Overlay States**:
   - **`idle`**: The server's phase settings apply unchanged.
   - **`session`**: Active power-button interaction session. Requests `present=interactive`, keeps the device awake, illuminates the panel to `session_lighting`, and resets the session timer (default 90s) on every touch.
   - **`hold`**: Manual view and frontlight choices persist for `hold` (default 45m), and resident-mode polling stays fast for `fast_poll_hold` (default 10m). Exiting a `session` clears `LightHeld` so frontlights never stay stuck on overnight. Phase transitions immediately reset `hold` to `idle`.
2. **Boundary-Clamped RTC Wakes & `powerd` Hibernation Inhibition**:
   - In low-power sleep mode (`client-go/power.go`), before writing `mem` to `/sys/power/state`, the RTC alarm is clamped to `min(interval, until - now)` so the device wakes promptly at phase boundaries (e.g. start of morning peak).
   - If the phase boundary or poll interval is shorter than `minSuspendInterval` (120s), the device stays awake on wall-clock sleep instead of paying suspend/resume latency.
   - `preventScreenSaver=1` is kept asserted across direct `/sys/power/state` suspends (it holds no kernel wakelock) and re-asserted after post-resume `waitForNetwork`, preventing Amazon's `powerd` from running its 10-minute inactivity timer and hijacking awake transitions into native screensaver sleep and deep hibernation.

---

## 4. Bootstrap Launcher (`client-go/launcher/FolioCast.sh`)

A POSIX `/bin/sh` (`set -eu`) supervisor script installed on the Kindle (with `client-go/launcher/TransitTracker.sh` maintained as a relative symlink for legacy library shortcuts):

1. **Configuration & Network Init**: Reads `/mnt/us/documents/foliocast_server.txt` (falling back to legacy `/mnt/us/documents/tracker_server.txt`), or waits up to 15s for network routes/interfaces.
2. **Cascading LAN Discovery** (when no server URL is configured):
   - **Tier 1 (mDNS)**: Probes `foliocast.local:8000` (configurable via `MDNS_HOST`, fallback `transittracker.local`).
   - **Tier 2 (Gateway & ARP)**: Probes the default gateway from `/proc/net/route`, primes ARP via broadcast ping, and probes live neighbors in `/proc/net/arp`.
   - **Tier 3 (Subnet Sweep)**: Executes a batched parallel `/24` subnet sweep (25 hosts per batch), verifying candidates strictly against `/identity` (`"service": "foliocast"` or legacy `"transit-tracker"`) and `/healthz`.
3. **Verified Binary Bootstrap & Recovery**:
   - Restores from `/mnt/us/documents/foliocast_backup` if `/tmp/foliocast-arm` is missing or invalid.
   - Otherwise downloads `/foliocast-arm.manifest` and `/foliocast-arm` (with `/tracker-arm*` fallback), enforces ELF magic bytes (`\x7fELF`), minimum size (>= 1000 bytes), maximum size (32 MiB), and SHA-256 checksum verification against the manifest.
   - Atomically persists the verified server URL to `/mnt/us/documents/foliocast_server.txt` and `/tmp/foliocast_server.txt` only after binary validation succeeds, symlinks `/tmp/tracker → /tmp/foliocast-arm`, and executes `exec /tmp/foliocast-arm -server <url> -launcher <script>`.
