# Architecture & System Design

**FolioCast v2** is a general-purpose, worldwide e-ink dashboard engine engineered to deliver real-time transit, micromobility, weather, and custom HTTP/JSON telemetry to ultra-low-power displays (jailbroken Amazon Kindle Paperwhite 5 devices) and web browsers with minimal energy consumption and end-to-end Ed25519 verification.

---

## 1. System Topology

```mermaid
flowchart TD
    subgraph External["External Data Feeds"]
        GTFS["Generic GTFS Static + GTFS-RT (Any Agency Worldwide)"]
        NJT["First-Party Examples: NJ Transit Bus & NJ Transit Rail"]
        GBFS["Generic GBFS v2/v3 & Citi Bike NYC/NJ"]
        METEO["Open-Meteo Weather API (Metric & Imperial)"]
        HTTP_SRC["Arbitrary HTTP/JSON & Home Assistant"]
    end

    subgraph Server["Host Server (server/, 28 Modules)"]
        direction TB
        SiteStore["Site Configuration Store (site_config.py, geo.py)"]
        FeedMgr["Feed Registry & Demand-Driven Manager (feeds.py, observations.py)"]
        Providers["Pluggable Providers (server/providers/*.py)"]
        DashEngine["Unified Declarative DSL & Renderer (dashboards.py, dashboard_dsl.py, canvas.py, render_dashboard.py)"]
        ScheduleEngine["Schedule State Machine v2 (state_machine.py)"]
        FleetReg["Device Registry (device_registry.py)"]
        WebUI["Web UI & API Server (server.py :8000, web_ui.py, ota.py, identity.py)"]
        DiscoveryResp["Discovery Responder (discovery.py :8001 / mDNS _foliocast._tcp.local.)"]

        SiteStore --> FeedMgr
        FeedMgr --> Providers
        Providers --> DashEngine
        DashEngine --> WebUI
        ScheduleEngine --> WebUI
        FleetReg --> WebUI
    end

    subgraph Client["Kindle Paperwhite Client (client-go/)"]
        direction TB
        Bootstrap["FolioCast.sh (Cascading LAN Discovery & Supervisor)"]
        GoBinary["foliocast-arm Native Go Binary"]

        subgraph Subsystems["foliocast-arm Subsystems"]
            Disc["discovery.go (UDP 8001 FOLIOCAST_DISCOVER & /24 Sweep)"]
            Http["dashboard.go (ETag 304 Polling, foliocast-resp-v2 & OTA)"]
            Sec["security.go & internal/otasig (Ed25519 & Constant-Time SHA-256)"]
            Ev["input.go & gesture.go (Evdev Touch & Dynamic Policy Button Bar)"]
            Overlay["interaction.go (Interaction Overlay & Policy v2 Parser)"]
            Disp["kindle.go & panel.go (Framebuffer Geometry, eips & Frontlight)"]
            PwrMgmt["power.go (Clamped RTC Wakealarm & Kernel Suspend)"]
            Act["actions.go & launcher.go (Lifecycle Actions, Probes & Launcher Sync)"]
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

    External --> Providers
    WebUI -->|"dashboard.png, Signed OTA, X-FolioCast-Policy"| Http
    Disc --> DiscoveryResp
    Disp --> FB
    Touch --> Ev
    Pwr --> Ev
    Http --> Light
    PwrMgmt --> RTC
```

---

## 2. Server Architecture (`server/`)

The server comprises **29 Python modules** running on **Python 3.14** (matching `.mise.toml`, `Dockerfile`, and CI; compatible with Python 3.11+).

### 2.1 Site Configuration, Feed Registry & Typed Observations

FolioCast v2 cleanly separates physical location from data sources and standardizes all provider output into typed observation envelopes:

- **Pure Geographic Site (`server/site_config.py`, `server/geo.py`)**:
  - `SiteConfig` holds `name`, `address`, `city`, `state`, `country`, `latitude`, `longitude`, `units` (`imperial` | `metric`), and `timezone` (validated against `zoneinfo.ZoneInfo`).
  - `display_region` renders `"City, State"` (e.g. `"Hoboken, NJ"`) or `"City, Country"` when `state` is empty (e.g. `"Zürich, CH"`).
  - `SiteConfigStore` hot-reloads `config/site.json` (`$SITE_CONFIG`), applies `FOLIOCAST_SITE_*` environment overrides, writes atomically with read-only fallback to `<CACHE_DIR>/site.json`, and increments a monotonic `generation` counter on every change.
  - `server/geo.py` provides shared Haversine distance and pedestrian walk-time calculations (1.25× urban circuity at 80 m/min).
- **Typed `Observation[T]` Envelopes (`server/observations.py`)**:
  - Every provider returns `Observation(data, status, as_of, source, is_live, is_mock, error)` where `status` is `ok`, `stale`, `empty`, or `error`.
  - Domain dataclasses (`TransitSnapshot`, `TransitStop`, `TransitStopSchedule`, `Departure`, `MicromobilitySnapshot`, `MicromobilityStation`, `WeatherData`, `WeatherForecastDay`) decouple widgets from provider specifics and eliminate silent zero-value error masking.
- **Pluggable Providers (`server/providers/`)**:
  - **`gtfs` (`gtfs_generic.py`)**: Generic GTFS Static zip + GTFS-Realtime protobuf (`TripUpdates`, `VehiclePositions`) provider for any transit agency worldwide, supporting static+RT hybrid and realtime-only modes, multi-feed `trip_updates_urls` / `vehicle_positions_urls`, `parent_station` child-platform expansion, multi-platform stop grouping (`ids`), `headsigns` terminal maps, DST-safe service-day parsing, and `${ENV_VAR}` interpolation in headers and URLs.
  - **`gbfs` (`gbfs_generic.py`)**: Generic GBFS v2/v3 bikeshare provider supporting `gbfs.json` auto-discovery or direct `station_information_url` / `station_status_url`, bounded disk caching, proximity station selection, and e-bike priority sorting.
  - **`open_meteo` (`weather_openmeteo.py`)**: Worldwide weather and 4-day forecast synced to `SiteConfig` coordinates, `units` (`imperial`/`metric`), and `timezone`, with 15-minute TTL caching and vector icons (`server/weather_icons.py`).
  - **`http_json`, `static`, `system` (`http_json.py`)**: Arbitrary REST JSON endpoints (with `${ENV_VAR}` header interpolation, TTL cache, stale fallback, and dot/bracket path extraction), static key-value maps, and live clock/battery/phase telemetry.
  - **First-Party Examples**:
    - **`njt_bus` (`njt_bus.py`)**: NJ Transit Bus Route 126 example layering GTFS-BUS static+RT (via `GenericGTFSProvider`) → BUSDV2 JSON → public NJT GraphQL fallback, with dual-corridor Washington St / Clinton St auto-selection in Hoboken.
    - **`njt_rail` (`njt_rail.py`)**: NJ Transit Rail DepartureVision example (RAILDATA + public NJT GraphQL fallback) with train numbers, tracks, destinations, line names, and status badges (`BOARDING`, `DELAYED`, `ON TIME`, `CANCELLED`).
    - **`path_rail` (`path_rail.py`)**: Live Port Authority RidePATH rapid-transit provider covering all 13 PATH stations grouped by direction (`To New York` / `To New Jersey`), zero API keys.
    - **`citibike_nyc` (`citibike_nyc.py`)**: Thin specialization of `GenericGBFSProvider` pointing at Citi Bike NYC/NJ GBFS with a bundled 2,519-station offline seed (`server/data/citibike_stations_seed.json`).
- **Demand-Driven `FeedManager` (`server/feeds.py`)**:
  - Single lifecycle owner of all live cached `FeedProvider` instances, backed by hot-reloading `FeedConfigStore` (`config/feeds.json`).
  - `fetch_many(spec.referenced_feeds(), ...)` queries only feeds actually referenced by the rendered dashboard and catches provider exceptions into `Observation(status="error")`.
  - Automatically invalidates all provider caches whenever `SiteConfigStore.generation` or `FeedConfigStore.generation` increments.

### 2.2 Unified Declarative Dashboard Engine (`server/dashboard_dsl.py`, `server/dashboards.py`, `server/canvas.py`, `server/render_dashboard.py`)

All built-in views and custom JSON dashboards render through one shared rect-bound layout tree:

- **Native Resolution Canvas (`server/canvas.py`, `server/kindle_image.py`)**: Renders directly at native panel resolution (default 1648×1236 landscape for PW5 via `ScaledDraw`, rotated 90° counter-clockwise for the portrait framebuffer). Enforces strict text ellipsization (`ellipsize_to_width`), honest `ON TIME` vs `SCHEDULED` badges, and readable off-peak clock formatting.
- **Layout Nodes (`server/dashboard_dsl.py`)**: `VStack`, `HStack`, and `Box` (`card`) with explicit axis-specific sizing (`width`, `height`, `flex`, `padding`, `padding_x`, `padding_y`, `gap`). Every widget renders strictly inside its allocated `Rect`.
- **Widget Library**:
  - `header`: Badge, `{site.name}` / `{site.region}` template interpolation, live clock/date, fixed-coordinate brightness (`☼`) and refresh (`↻`) buttons, and battery gauge.
  - `transit_departures` (`style: "hero" | "bar"`): Renders any `TransitSnapshot` — dual-stop bus countdown cards, commuter-rail departure boards with tracks/train IDs, or directional rapid-transit/subway cards (`mode: "subway"`) with circular subway bullets and line pills — and renders honest stale/error/empty cards when upstream feeds degrade.
  - `micromobility` (`style: "hero" | "bar"`): Renders any `MicromobilitySnapshot` using a row-balanced grid (configurable `1`–`12` docks via feed `max_stations`, default `4`) with 4 size-adaptive card tiers (Hero Showcase, Feature, Standard KPI, Compact Density) or a compact 3-station footer strip.
  - `weather_hero`, `precip_card`, `weather_forecast`: Metric/imperial weather hero, precipitation probability bar, and 4-day outlook.
  - `metric_card`, `entity_list`, `text_notice`: General-purpose KPI tiles, entity state pills, and notice banners for Home Assistant / IoT / custom feeds.
  - `button_bar`: Interactive bottom navigation bar aligned 1:1 with dynamic policy touch zones on Kindle and button tabs on Web UI.
- **Built-In Semantic Views (`server/dashboards.py`)**:
  - `transit_bus` (Bus hero + nearby micromobility bar)
  - `transit_rail` (Full train/rail departure board)
  - `transit_path` (Directional PATH rapid-transit board + nearby bikeshare strip)
  - `micromobility` (E-bike-prioritized bikeshare grid + compact transit strip)
  - `weather` (Current conditions + precip radar + 4-day forecast)
- **Custom Dashboards (`config/dashboards/*.json`)**: Hot-reloaded on disk modification; deleted JSON files are automatically pruned on reload. See [`config/examples/`](../config/examples/README.md) for Hoboken Bus/Rail/PATH, NYC MTA Subway, Boston, Zürich, and Home Assistant examples.

### 2.3 Schedule State Machine (`server/state_machine.py`)

The schedule is a configurable two-layer state machine (`version: 2`). The server owns **layer 1** (time-driven *phase*), and the client owns **layer 2** (event-driven *interaction overlay*: `idle` → `session` → `hold`).

```mermaid
stateDiagram-v2
    direction LR
    offpeak --> peak: window start
    peak --> offpeak: window end
    offpeak --> overnight: window start
    overnight --> offpeak: window end
```

Each phase defines presentation, cadence, lighting, telemetry, suspend, and view behavior:

| Phase key | Meaning | Default `peak` | Default `offpeak` | Default `overnight` |
|---|---|---|---|---|
| `poll_interval` | `X-FolioCast-Poll-Interval` (30–7200 s) | `60` | `600` | `3600` |
| `presentation` | `interactive` / `idle` / `dormant` | `interactive` | `idle` | `dormant` |
| `status_note` | Bottom-strip text when non-interactive (`{until}` expanded) | `""` | `"PRESS POWER BUTTON TO INTERACT"` | `"SLEEPING — back at {until} · press power to interact"` |
| `lighting` | Frontlight `brightness` / `warmth` (0–24) | `8` / `12` | `0` / `0` | `0` / `0` |
| `realtime` | Allow GTFS-RT live feeds (else static schedule only) | `true` | `true` | `false` |
| `suspend` | Client may deep-suspend to RAM between polls | `false` | `true` | `true` |
| `view` | Default dashboard ID for this phase (overridable per window) | *(window-driven)* | *(unset)* | `weather` |
| `views` | Up to 5 dashboard IDs displayed in bottom button bar & policy | `["transit_bus", "transit_rail", "micromobility", "weather"]` | `["transit_bus", "transit_rail", "micromobility", "weather"]` | `["transit_bus", "transit_rail", "micromobility", "weather"]` |
| `interaction_view` | Dashboard ID forced when woken into an interactive session | *(unset)* | *(unset)* | `transit_bus` |

**Signed Policy Header (`v=2`, max 512 bytes)**:
```http
X-FolioCast-Policy: v=2;phase=peak;until=1760103000;suspend=0;session=90;fast=600;hold=2700;sl=8,12;views=transit_bus,transit_rail,micromobility,weather
```

### 2.4 Multi-Device Fleet Registry & Web UI (`server/device_registry.py`, `server/web_ui.py`)
- **Auto-Registration & Bounded Memory**: Requests carrying Kindle client headers (`X-FolioCast-Client-ID`, etc.) auto-register up to `FOLIOCAST_MAX_DEVICES` (default `64`), evicting the oldest offline device when full. Browser previews never register phantom devices or dequeue client commands.
- **Per-Device Telemetry & Queues**: Tracks IP, battery, charging, client/firmware versions, online cutoff (`max(120s, 2.5 * poll_interval)`), one-shot action/diag queues, sticky target mode, and per-device disk logs/diagnostics (`<CACHE_DIR>/devices/<client_id>/`, capped at 512 KiB).
- **Web UI (`server/web_ui.py`)**: Serves the live dashboard preview, Site / Feeds / Schedule editors, fleet table, and diagnostics viewer with nonce-based CSP and non-destructive preview refresh.

---

## 3. Client Architecture (`client-go/`)

The Kindle client is a statically linked **Go 1.27** binary (`foliocast-arm`) compiled for Linux ARMv7 (`CGO_ENABLED=0 GOOS=linux GOARCH=arm GOARM=7`) with **zero external Go dependencies**.

### 3.1 Subsystems Breakdown

| Subsystem | Source File(s) | Responsibility |
|---|---|---|
| **Entrypoint & Lifecycle** | `client-go/main.go`, `client-go/config.go`, `client-go/runtime.go` | CLI flag/env resolution, run modes (`resident`, `oneshot`, `sleep`, `sleep-suspend`), private `/tmp/foliocast` (`0700`), signal handling, and log rotation. |
| **Discovery** | `client-go/discovery.go` | LAN auto-discovery via UDP broadcast (`FOLIOCAST_DISCOVER` / `FOLIOCAST_OFFER` on port 8001) and parallel `/24` subnet sweep, authenticated via signed `/identity`. |
| **Security & Crypto** | `client-go/security.go`, `client-go/internal/otasig` | Private LAN IP filtering (`IsAdoptableIP`), constant-time `VerifySHA256`, and strict `foliocast-{ota,server,resp}-v2` Ed25519 verification. |
| **HTTP & OTA Engine** | `client-go/dashboard.go` | Conditional polling (`If-None-Match` / `ETag`), `foliocast-resp-v2` verification, HTTP `205` remote stop, SemVer OTA verification of `/foliocast-arm.manifest` & `/foliocast-arm` with backoff, and `syscall.Exec` hot-reload. |
| **Input & Gestures** | `client-go/input.go`, `client-go/events.go`, `client-go/gesture.go` | Non-blocking evdev reader across `/dev/input/event*`, coordinate transform to 800px design space, multitouch tap recovery, dynamic policy button-bar mapping, and power-key routing. |
| **Interaction Overlay** | `client-go/interaction.go`, `client-go/schedule.go` | Strict `X-FolioCast-Policy` (`v=2`) parser, `idle → session → hold` state machine, boundary clamping, fast-poll hold, and session lighting control. |
| **Power Management** | `client-go/power.go` | Low-power sleep loop, Wi-Fi radio toggling (`wirelessEnable`), boundary-clamped `/sys/class/rtc/rtc0/wakealarm`, `/sys/power/state` suspend-to-RAM, power-button wake detection, and `powerd` hibernation inhibition. |
| **Display & Lighting** | `client-go/kindle.go`, `client-go/panel.go`, `client-go/lighting.go` | Framebuffer geometry detection, `eips -f -g /tmp/foliocast/dashboard.png` rendering, bounded-timeout `lipc` helpers, and frontlight cycling (`flIntensity` + `schedAmberLevel`). |
| **Device Identity & Battery** | `client-go/client_id.go`, `client-go/battery.go` | Hardware serial via `lipc` with hidden UUID fallback (`/mnt/us/documents/.foliocast_client_id.txt`); battery & charging via `lipc` / sysfs. |
| **Diagnostics & Logging** | `client-go/diagnostics.go`, `client-go/client_log.go` | Passive & active device diagnostics (capped at 60,000 bytes) and serialized `/log` streaming. |
| **Actions, Probes & Launcher Sync** | `client-go/actions.go`, `client-go/launcher.go` | Allowlisted lifecycle actions (`restart`, `reboot`, `update`, `clear_backup`), quarantined diagnostic probes (`X-FolioCast-Diag: probe:<name>`), and `//go:embed` atomic self-update of `FolioCast.sh`. |

### 3.2 Interaction Overlay & Low-Power Sleep Machine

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

- **`idle`**: Server schedule phase applies unchanged.
- **`session`**: Active power-button interaction session (`present=interactive`), illuminates panel to `session_lighting`, resets 90s timeout on touch, and clears session frontlight cleanly upon exit.
- **`hold`**: Manual view/light overrides persist for `hold` (45m) and fast-poll for `fast_poll_hold` (10m) until a phase transition resets to `idle`.
- **Boundary-Clamped RTC Wakes**: Both sleep and awake branches clamp durations to `until - now`; `preventScreenSaver=1` remains asserted across `/sys/power/state` suspends and post-resume network recovery so `powerd` never hijacks the device into deep hibernation.

---

## 4. Bootstrap Launcher (`client-go/launcher/FolioCast.sh`)

POSIX `/bin/sh` (`set -eu`) supervisor script installed on the Kindle:
1. Reads `/mnt/us/documents/foliocast_server.txt` (or waits up to 15s for Wi-Fi routes).
2. Runs cascading LAN discovery when unconfigured: Tier 1 mDNS (`foliocast.local`) → Tier 2 gateway & ARP neighbors → Tier 3 batched `/24` subnet sweep, verifying `"service": "foliocast"` via `/identity` or `/healthz`.
3. Restores `/mnt/us/documents/foliocast_backup` if valid, or downloads `/foliocast-arm.manifest` (`foliocast-ota-v2`) and `/foliocast-arm`, verifying ELF magic bytes (`\x7fELF`), bounds (`1000 B` – `32 MiB`), and SHA-256 checksum before atomically saving `foliocast_backup` and `foliocast_server.txt`, then executes `exec /tmp/foliocast-arm -server <url> -launcher <script>`.
