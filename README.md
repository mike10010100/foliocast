<div align="center">

# FolioCast

**Self-hosted e-ink dashboard engine & native Go client for jailbroken Amazon Kindle Paperwhite displays and modern web browsers.**

[![CI Verification Suite](https://github.com/mike10010100/foliocast/actions/workflows/ci.yml/badge.svg)](https://github.com/mike10010100/foliocast/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/mike10010100/foliocast?style=flat&color=111827)](https://github.com/mike10010100/foliocast/releases)
[![License: MIT](https://img.shields.io/github/license/mike10010100/foliocast?style=flat&color=374151)](LICENSE)
[![Go 1.27](https://img.shields.io/badge/Go-1.27-00ADD8?style=flat&logo=go&logoColor=white)](client-go/)
[![Python 3.14](https://img.shields.io/badge/Python-3.14-3776AB?style=flat&logo=python&logoColor=white)](server/)
[![Target: Kindle PW5](https://img.shields.io/badge/Target-Kindle_PW5_300_PPI-1f2937?style=flat)](docs/hardware_kindle.md)

[Views Gallery](#dashboard-views) • [Quick Start](#quick-start--2-minutes) • [Kindle Setup](#kindle-paperwhite-5-setup) • [Configuration](#configuration-site-feeds-and-schedule) • [Architecture](#architecture-overview) • [Security](#security--cryptographic-trust) • [Docs](#technical-documentation-index)

<br />

<img src="docs/images/hero-pw5.png" alt="FolioCast live bus departures rendered natively on a Kindle Paperwhite 5" width="760" />

*Native 1648×1236 (300 PPI) Paperwhite 5 render — live bus countdowns, walk-time urgency badges, nearby e-bikes, frontlight & refresh controls, and 5-tab touch navigation.*

</div>

---

## Why FolioCast?

FolioCast separates **where you are** (`config/site.json`), **what data feeds you poll** (`config/feeds.json`), **when power phases switch** (`config/schedule.json`), and **how dashboards compose widgets** (`config/dashboards/*.json`) — turning an idle e-reader into a quiet, glare-free wall display for **any transit agency, city, or smart home worldwide**.

| Capability | What It Does |
| :--- | :--- |
| **Worldwide Agnostic Providers** | Generic **GTFS Static + GTFS-RT** (single/multi-feed protobufs, `parent_station` expansion, `${ENV_VAR}` secrets), **GBFS v2/v3** bikeshare, keyless **Open-Meteo** weather (`°F`/`°C`), arbitrary **HTTP/JSON** (Home Assistant, IoT, homelab), plus first-party NJ Transit, PATH, and Citi Bike providers. |
| **Native 300 PPI Declarative UI** | Unified rect-bound DSL (`server/dashboard_dsl.py`) rendered directly at native Paperwhite 5 panel resolution via `ScaledDraw` — zero bitmap upscaling, crisp grayscale typography, honest stale/error states via typed `Observation[T]` envelopes, and size-adaptive dock cards (`1`–`12` stations). |
| **Ultra-Low-Power RTC Sleep** | Two-layer schedule governor (`peak`, `offpeak`, `overnight`) drives kernel RTC `suspend-to-RAM`, adaptive frontlight warmth, and `ETag` / `304 Not Modified` zero-flash polling from a **zero-dependency static ARMv7 Go client**. |
| **Cryptographically Verified OTA** | Compile-time pinned **Ed25519** root of trust signs both over-the-air Kindle binary releases (`foliocast-ota-v2`) and per-request HTTP dashboard responses (`foliocast-resp-v2`) with anti-replay nonces and a POST-only control plane. |

---

## Dashboard Views

All built-in and custom dashboards share the same declarative layout tree and scale cleanly between Paperwhite 5 (`1648×1236`) and standard web viewports (`800×480`).

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/view-rail.png" alt="NJ Transit Rail DepartureVision board on Kindle Paperwhite 5" width="100%" /><br />
      <strong>Commuter Rail (<code>transit_rail</code>)</strong><br />
      <sub>Live DepartureVision board with line pills, train numbers, tracks, and <code>BOARDING</code> / <code>DELAYED</code> badges.</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/view-bikes.png" alt="Micromobility 4-dock e-bike grid on Kindle Paperwhite 5" width="100%" /><br />
      <strong>E-Bike &amp; Bikeshare (<code>micromobility</code>)</strong><br />
      <sub>E-bike-prioritized nearby docks (configurable <code>1</code>–<code>12</code>, default <code>4</code>) with proportional capacity bars and transit strip.</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/view-weather.png" alt="Local weather and 4-day forecast on Kindle Paperwhite 5" width="100%" /><br />
      <strong>Weather &amp; Outlook (<code>weather</code>)</strong><br />
      <sub>Keyless Open-Meteo conditions, feels-like/humidity/wind metrics, precipitation gauge, and 4-day forecast (<code>°F</code> or <code>°C</code>).</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/view-mta-subway.png" alt="NYC MTA Subway multi-feed GTFS-RT arrivals on Kindle Paperwhite 5" width="100%" /><br />
      <strong>NYC MTA Subway (<code>mta_subway</code> pack)</strong><br />
      <sub>Keyless multi-feed GTFS-RT merging <code>A/C/E</code> + <code>1/2/3</code> divisions into directional rapid-transit cards.</sub>
    </td>
  </tr>
</table>

<details>
<summary><strong>Explore more views: PATH Rapid Transit, Adaptive 1–12 Dock Cards &amp; Home Assistant Smart Home</strong></summary>

<br />

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/view-path.png" alt="PATH rapid transit board on Kindle Paperwhite 5" width="100%" /><br />
      <strong>PATH Rapid Transit (<code>transit_path</code>)</strong><br />
      <sub>Live keyless RidePATH arrivals across all 13 stations grouped by direction (<code>To New York</code> / <code>To New Jersey</code>).</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/view-home-assistant.png" alt="Home Assistant custom smart-home dashboard on Kindle Paperwhite 5" width="100%" /><br />
      <strong>Smart Home DSL (<code>home_status</code> pack)</strong><br />
      <sub>Non-transit custom JSON dashboard binding Home Assistant REST endpoints to <code>metric_card</code> and <code>entity_list</code> widgets.</sub>
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/images/dock-tiers.png" alt="Dynamic e-bike dock card tiers across 2, 4, 6, and 12 stations" width="100%" /><br />
  <strong>Size-Adaptive Dock Cards (1–12 Stations)</strong> — <em>Change <code>max_stations</code> in <code>config/feeds.json</code> and cards automatically switch between Hero Showcase, Feature, Standard KPI, and Compact Density layouts.</em>
</p>

</details>

### Ready-to-Copy Configuration Packs ([`config/examples/`](config/examples/README.md))

| Pack | City / Domain | Providers Demonstrated |
| :--- | :--- | :--- |
| **[`njt_bus_hoboken/`](config/examples/njt_bus_hoboken/)** | Hoboken, NJ (Bus + Bikes) | `njt_bus` (Route 126), `citibike_nyc`, `open_meteo` |
| **[`njt_rail_hoboken/`](config/examples/njt_rail_hoboken/)** | Hoboken, NJ (Rail / Train) | `njt_rail` (DepartureVision), `citibike_nyc`, `open_meteo` |
| **[`path_hoboken/`](config/examples/path_hoboken/)** | Hoboken, NJ (5-Tab + PATH) | `path_rail` (RidePATH), `njt_bus`, `njt_rail`, `citibike_nyc`, `open_meteo` |
| **[`nyc_mta_subway/`](config/examples/nyc_mta_subway/)** | New York, NY (MTA Subway + PATH) | Keyless multi-feed RT-only `gtfs` (`A/C/E` + `1/2/3`), `path_rail`, `citibike_nyc` |
| **[`generic_gtfs_boston/`](config/examples/generic_gtfs_boston/)** | Boston, MA (MBTA + Bluebikes) | Generic `gtfs` (Static+RT + `parent_station`), generic `gbfs`, custom dashboard |
| **[`zurich_metric/`](config/examples/zurich_metric/)** | Zürich, CH (Metric Europe) | Metric `site.json`, authenticated `gtfs`, `gbfs` (PubliBike) |
| **[`home_assistant/`](config/examples/home_assistant/)** | Smart Home (Non-Transit) | `http_json` (`${HA_TOKEN}`), `metric_card`, `entity_list` |

> [!TIP]
> Custom dashboards in `config/dashboards/*.json` can compose `vstack`, `hstack`, `box`, `header`, `transit_departures`, `micromobility`, `weather_hero`, `precip_card`, `weather_forecast`, `metric_card`, `entity_list`, `text_notice`, and `button_bar` widgets bound to any configured feed. Demand-driven fetching queries only feeds referenced by the rendered view.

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

*(To regenerate the anonymized README screenshots after UI changes, run `python3 scripts/generate_readme_screenshots.py`.)*

---

## License

This project is open-source under the [MIT License](LICENSE).
