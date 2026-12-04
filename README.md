# FolioCast (General-Purpose E-Ink Dashboard & Kindle Paperwhite Client)

**FolioCast** is a self-hosted, low-power e-ink dashboard engine and native Go client built for jailbroken Amazon Kindle devices (**Kindle Paperwhite 5 / PW5**) and modern web browsers.

FolioCast separates **where you are** (`config/site.json`), **what data feeds you poll** (`config/feeds.json`), **when phases switch** (`config/schedule.json`), and **how dashboards lay out widgets** (`config/dashboards/*.json`). It works for **arbitrary transit agencies, cities, and smart-home setups worldwide**:

- **Worldwide Generic Providers**:
  - **GTFS Static + GTFS-Realtime (`gtfs`)**: Any transit agency worldwide — supports static+RT hybrid, realtime-only multi-feed protobufs (`trip_updates_urls`, e.g. NYC MTA Subway `A/C/E` + `1/2/3`), `parent_station` child-platform expansion, multi-platform directional cards (`ids`), and `${ENV_VAR}` interpolation in headers and URLs.
  - **GBFS v2/v3 Micromobility (`gbfs`)**: Any bikeshare network publishing `gbfs.json` or station status/information feeds, with automatic proximity selection and e-bike priority sorting.
  - **Open-Meteo Weather (`open_meteo`)**: Imperial (`°F`, `mph`) or metric (`°C`, `km/h`) conditions, precipitation radar gauge, and 4-day outlook keyed to `site.json` coordinates & IANA timezone (zero API keys).
  - **Generic HTTP/JSON & Static Feeds (`http_json`, `static`, `system`)**: Bind arbitrary REST APIs (Home Assistant, IoT sensors, homelab metrics) to declarative KPI cards and entity lists.
- **First-Party Example Providers & Config Packs ([`config/examples/`](config/examples/README.md))**:
  - **NJ Transit Bus (`njt_bus`)**: Route 126 Hoboken corridor (GTFS-BUS + BUSDV2 + public GraphQL fallback).
  - **NJ Transit Rail (`njt_rail`)**: DepartureVision train board (`transit_rail` view) with train numbers, track assignments, destinations, and live status badges.
  - **PATH Rapid Transit (`path_rail`)**: Live keyless RidePATH arrivals (`transit_path` view) across all 13 PATH stations grouped by direction (`To New York` / `To New Jersey`).
  - **Citi Bike NYC/NJ (`citibike_nyc`)**: Built on `GenericGBFSProvider` with bundled 2,519-station offline seed.
  - Plus ready-to-copy packs for **NYC MTA Subway (`A/C/E` + `1/2/3` + PATH)**, **Hoboken 5-Tab (`BUS | RAIL | PATH | BIKES | WEATHER`)**, **Boston (MBTA + Bluebikes)**, **Zürich (metric SBB/VBZ + PubliBike)**, and **Home Assistant**.

---

## Quick Start (< 2 Minutes)

Run the FolioCast server on any Linux host, macOS machine, or Raspberry Pi:

### Option A: Docker Compose (Recommended)

```bash
# 1. Clone the repository
git clone https://github.com/mike10010100/foliocast.git
cd foliocast

# 2. (Optional) Copy templates or an example pack from config/examples/
cp .env.example .env && chmod 600 .env
cp config/site.example.json config/site.json
cp config/feeds.example.json config/feeds.json
cp config/schedule.example.json config/schedule.json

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
> If deploying to a Kindle using Option B, compile the static ARMv7 client first via `make build` (or `ALLOW_UNSIGNED=1 make build` for unsigned local testing) so `foliocast-arm` is served at `/foliocast-arm`. Option A (Docker Compose) compiles and signs the binary automatically.

### View in Your Browser

Once started, open these URLs in your web browser:
- **Live Web Dashboard, Site, Feeds, Fleet & Schedule Manager**: [`http://localhost:8000`](http://localhost:8000)
- **Rendered Kindle PW5 E-Ink Image (Landscape)**: [`http://localhost:8000/dashboard.png?kindle=pw5&rotate=0`](http://localhost:8000/dashboard.png?kindle=pw5&rotate=0)
- **Built-in Views**: [`transit_bus`](http://localhost:8000/dashboards/transit_bus.png?kindle=pw5&rotate=0), [`transit_rail`](http://localhost:8000/dashboards/transit_rail.png?kindle=pw5&rotate=0), [`transit_path`](http://localhost:8000/dashboards/transit_path.png?kindle=pw5&rotate=0), [`micromobility`](http://localhost:8000/dashboards/micromobility.png?kindle=pw5&rotate=0), [`weather`](http://localhost:8000/dashboards/weather.png?kindle=pw5&rotate=0)
- **Health Check**: [`http://localhost:8000/healthz`](http://localhost:8000/healthz)

---

## Dashboard Views & Declarative Engine

All built-in and custom views share one unified rect-bound declarative DSL (`server/dashboard_dsl.py`, `server/dashboards.py`):

```text
+-------------------------------------------------------------------------+
| [BUS]   HOBOKEN CITY HALL             87% [⚡] [☼] [↻]       8:15 AM    |
|         Hoboken, NJ • Live Bus Departures                  Friday, Dec 4|
+------------------------------------+------------------------------------+
|  WASHINGTON & 9TH     [3 MIN WALK] |  CLINTON & 9TH        [3 MIN WALK] |
|  4 MIN                [WALK NOW]   |  7 MIN                [GET READY]  |
|  ● 12 MIN            8:27 AM  LIVE |  ○ 19 MIN            8:34 AM SCHED |
+------------------------------------+------------------------------------+
|  CITI BIKE NEARBY DOCKS: Clinton & 9th (3m) ⚡ 5 e-bikes • 9 docks ...  |
+-------------------------------------------------------------------------+
| [ ● BUS ]         [ RAIL ]          [ BIKES ]          [ WEATHER ]      |
+-------------------------------------------------------------------------+
```

- **`transit_bus`**: Live bus countdown hero with compact nearby micromobility strip.
- **`transit_rail`**: Full train departure board with train numbers, track badges, destinations, and live status (`BOARDING`, `DELAYED`, `ON TIME`, `CANCELLED`).
- **`transit_path`**: Directional PATH rapid-transit board (`To New York` / `To New Jersey`) using the rapid-transit/subway layout with nearby bikeshare strip.
- **`micromobility`**: E-bike-prioritized nearby bikeshare grid (configurable `1`–`12` docks via `max_stations` in `feeds.json`, default `4`) with size-adaptive dock card layouts and compact transit strip.
- **`weather`**: Current conditions, feels-like/humidity/wind telemetry, precipitation radar gauge, and 4-day forecast (imperial or metric via `site.json`).
- **Custom Dashboards (`config/dashboards/*.json`)**: Compose `vstack`, `hstack`, `box`, `header`, `transit_departures`, `micromobility`, `weather_hero`, `precip_card`, `weather_forecast`, `metric_card`, `entity_list`, `text_notice`, and `button_bar` widgets bound to any configured feed. Demand-driven fetching queries only feeds referenced by the rendered dashboard.

---

## Kindle Paperwhite 5 Setup

Turn a jailbroken Kindle Paperwhite 5 into an ultra-low-power, wall-mounted e-ink dashboard:

### Option 1: Automated USB Installer (Recommended)

Connect your Kindle over USB and run:

```bash
./scripts/install_kindle_usb.sh
```

The installer detects your Kindle mount, cross-compiles the static ARMv7 `foliocast-arm` binary with your version and Ed25519 release public key (failing closed if `secrets/ota_ed25519.key` is absent unless `ALLOW_UNSIGNED_OTA=1`), installs `FolioCast.sh`, and stages `foliocast-arm` and `foliocast_backup` in `/documents/` for immediate offline boot. You can also pass a custom mount path and server URL:

```bash
./scripts/install_kindle_usb.sh /media/$USER/Kindle http://192.168.1.100:8000
```

### Option 2: Manual Launcher Copy

1. Connect the Kindle over USB and copy the launcher script:
   ```bash
   cp client-go/launcher/FolioCast.sh /Volumes/Kindle/documents/
   ```
2. Safely eject the Kindle, open your Library, and tap **"FolioCast"**.

### Zero-Configuration Discovery

On first launch, `FolioCast.sh` probes `foliocast.local` via mDNS, the default gateway and ARP neighbors, and a batched `/24` subnet sweep, verifying `"service": "foliocast"` via `/identity` and `/healthz`. Once running, `foliocast-arm` supports UDP broadcast discovery (`FOLIOCAST_DISCOVER` on port 8001) and `/24` subnet sweeps with Ed25519 `/identity` authentication.

*(Optional manual override: Create `foliocast_server.txt` in the Kindle's `documents/` directory containing your server URL, e.g. `http://192.168.1.100:8000`.)*

> [!TIP]
> For Kindle jailbreak prerequisites, evdev mapping, power management, and exiting instructions, see the **[Hardware & Kindle Paperwhite Guide](docs/hardware_kindle.md)**.

---

## Touch Controls & Hardware Gestures

When running interactively on a Kindle Paperwhite, bottom-bar touch zones map dynamically to the `views=<v1..v5>` list sent in `X-FolioCast-Policy`:

| Input / Gesture | Location | Action |
|---|---|---|
| **View Tabs (1–5)** | Bottom button bar | Switches to the policy's configured views (default: `BUS`, `RAIL`, `BIKES`, `WEATHER`; up to 5 views including custom dashboard IDs) and arms manual hold. |
| **Brightness (☼)** | Top-right header (`x: 556..604`) | Cycles frontlight: **Off (0)** → **Cozy (8, warmth 12)** → **Bright (18, warmth 8)** → **Off (0)**. |
| **Refresh (↻) / Clock** | Top-right header (`x: 605..800`) | Forces an immediate data refresh (tapping the `[↻]` icon or forgivingly tapping the clock/date beside it). |
| **Single Tap** | Main content area | Extends an active interaction session without altering the view or frontlight. |
| **Double Tap** | Main content area (< 380ms) | Forces an immediate refresh (deliberately does not exit). |
| **Top-Left Tap** | Top-left header (`x < 160, y <= 72`) | Forces an immediate refresh. |
| **Power Button** | Hardware button | **Sleep/suspend mode (default)**: wakes suspended device into a 90s interactive session (ignored while awake). **Resident mode**: cleanly exits back to Kindle Home. |

> [!NOTE]
> In dedicated low-power mode (`sleep-suspend`, the Docker default), exit cleanly to Kindle Home from the Web UI (**Stop Kindle Tracker** / `POST /stop`, which sends HTTP `205 Reset Content`).

---

## Configuration: Site, Feeds, and Schedule

FolioCast v2 splits configuration cleanly into three hot-reloading JSON files under `config/`:

1. **`config/site.json`** (`version: 2`, template [`config/site.example.json`](config/site.example.json)): Pure geographic identity (`name`, `address`, `city`, `state`, `country`, `latitude`, `longitude`, `units`: `imperial`|`metric`, `timezone`: IANA zone). Overridable via `FOLIOCAST_SITE_*` env vars or `POST /api/site`.
2. **`config/feeds.json`** (`version: 2`, template [`config/feeds.example.json`](config/feeds.example.json)): Feed registry mapping arbitrary IDs to `gtfs`, `gbfs`, `open_meteo`, `njt_bus`, `njt_rail`, `path_rail`, `citibike_nyc`, `http_json`, `static`, or `system` providers. Editable live via `/api/feeds`.
3. **`config/schedule.json`** (`version: 2`, template [`config/schedule.example.json`](config/schedule.example.json)): Two-layer power and phase governor (`peak`, `offpeak`, `overnight` by default) controlling poll intervals, frontlight lighting, kernel suspend, button views (`views`), and wake views (`interaction_view`). Editable live via `/schedule`.

See **[`config/examples/`](config/examples/README.md)** for ready-to-use packs covering Hoboken Bus, Hoboken Rail, Boston (MBTA + Bluebikes), Zürich (metric SBB/VBZ + PubliBike), and Home Assistant.

---

## Architecture Overview

```mermaid
flowchart TD
    subgraph Cloud["External Data Feeds"]
        direction LR
        GTFS["Generic GTFS Static + RT & NJT Bus / Rail"]
        GBFS["Generic GBFS v2/v3 & Citi Bike"]
        METEO["Open-Meteo Weather API"]
        JSON["Arbitrary HTTP/JSON & Home Assistant"]
    end

    subgraph Host["Host Python Server (server/)"]
        Config["Site, Feeds & Schedule Stores (site_config.py, feeds.py, state_machine.py)"]
        Providers["FeedManager & Providers (server/providers/*.py -> Observation envelopes)"]
        Canvas["Declarative DSL & Native Canvas (dashboards.py, dashboard_dsl.py, canvas.py)"]
        HttpServer["HTTP, Web UI, Discovery & OTA (server.py :8000, discovery.py :8001/mDNS)"]
        Config --> Providers --> Canvas --> HttpServer
    end

    subgraph Kindle["Kindle Paperwhite 5 (client-go/ & launcher/)"]
        Client["foliocast-arm Native Go Client (foliocast-resp-v2, Policy v2 & OTA)"]
        Pipeline["E-Ink Framebuffer, Touch Gestures & RTC Power Subsystems"]
        Hardware["Kindle Hardware (/dev/fb0, /dev/input/*, /sys/class/rtc/rtc0)"]
        Client --> Pipeline --> Hardware
    end

    GTFS --> Providers
    GBFS --> Providers
    METEO --> Providers
    JSON --> Providers
    HttpServer ==>|"X-FolioCast-* Polling (ETag 304) & Signed OTA"| Client
```

- **Typed `Observation[T]` Envelopes**: Every provider returns `(data, status, as_of, source, is_live, is_mock, error)` so widgets render honest stale/empty/error states instead of masking outages as zeros.
- **Native Resolution Rasterization**: Renders directly at the Kindle PW5's native 1648×1236 panel resolution via `ScaledDraw` rather than upscaling low-resolution bitmaps.
- **Zero-Transfer 304 Not Modified**: Conditional HTTP requests (`ETag` / `If-None-Match`) prevent redundant e-ink flashes when pixels haven't changed while still propagating frontlight, policy, and OTA updates.
- **Zero External Go Dependencies**: The Kindle client uses 100% Go standard library for minimal footprint, static compilation, and embedded reliability.

---

## Security & Cryptographic Trust

- **Ed25519 Root of Trust**: OTA binary updates (`foliocast-ota-v2`) and per-build server identity certificates (`foliocast-server-v2`) are signed with an Ed25519 root release key (`secrets/ota_ed25519.key`, never committed or baked into Docker layers).
- **Compile-Time Pinning**: The base64 release public key is embedded into `foliocast-arm` at compile time; untrusted manifests, downgrades, or tampered binaries are rejected.
- **Strict v2 Response Authentication**: Dashboard and `/identity` responses are signed under `foliocast-resp-v2` (`X-FolioCast-Auth` + `X-FolioCast-Cert`) over a fresh client nonce (`X-FolioCast-Nonce`), path, HTTP status, body SHA-256, and all 13 control headers including `X-FolioCast-Policy`.
- **Zero-Bypass POST-Only Control Plane**: Administrative mutations strictly require `POST` (or `DELETE /api/feeds/<id>`) with constant-time `X-FolioCast-Token` verification and no loopback bypass. Hardware diagnostic probes are quarantined under `POST /diag/probe`.
- See the **[Security Specification & Cryptographic Model](docs/security.md)** for full details.

---

## Technical Documentation Index

| Document | Focus & Audience | Key Contents |
|---|---|---|
| **[Documentation Hub](docs/README.md)** | All Users & Developers | Onboarding guide by persona, key concepts, and FAQ. |
| **[Architecture & Design](docs/architecture.md)** | Systems Engineers | System topology, providers & observations, declarative DSL, schedule v2, fleet registry, and Go client. |
| **[Hardware & Kindle Guide](docs/hardware_kindle.md)** | Kindle Users & Deployers | PW5 specs, USB installer, bootstrap launcher, touch controls, `lipc` power management, and FAQ. |
| **[HTTP API & Protocol](docs/api.md)** | Integrators & Developers | Endpoint reference, `X-FolioCast-*` headers, JSON schemas, Site/Feeds/Schedule APIs, and control plane. |
| **[Security Specification](docs/security.md)** | Security Auditors | Ed25519 trust chain, `foliocast-*-v2` signing formats, constant-time checks, CSP, and container hardening. |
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
make coverage     # Enforce coverage gates (Go >= 93%, Python >= 92% branch)
make fuzz         # Run 6 Go native fuzz targets (smoke test)
make mutate-py    # Run targeted mutmut mutation testing on server/identity.py
```

---

## License

This project is open-source under the [MIT License](LICENSE).
