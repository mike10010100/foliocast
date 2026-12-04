**[← Home](../README.md)** · **Docs Hub** · [Architecture](architecture.md) · [Kindle Hardware](hardware_kindle.md) · [HTTP API](api.md) · [Security](security.md) · [Development](development.md)

---

# FolioCast Documentation Hub

Welcome to the **FolioCast v2** technical documentation. This hub covers quick local exploration, worldwide transit/IoT feed configuration, Kindle Paperwhite 5 deployment, system architecture, HTTP APIs, cryptographic security, and developer quality gates.

<p align="center">
  <img src="images/architecture-overview.png" alt="FolioCast v2 system architecture overview" width="100%" />
</p>

---

## Documentation Directory

| Document | Target Audience | Primary Focus |
|---|---|---|
| **[Architecture & System Design](architecture.md)** | System Engineers & Maintainers | System topology, site/feed/observation model, worldwide GTFS/GBFS/weather providers, declarative DSL, schedule v2, fleet registry, and Go client. |
| **[Hardware & Kindle Paperwhite Guide](hardware_kindle.md)** | Kindle Deployers & Hardware Users | PW5 hardware specs, jailbreak prerequisites, automated USB installer, `FolioCast.sh` launcher, dynamic touch zones, `lipc` power management, and FAQ. |
| **[HTTP API & Protocol Reference](api.md)** | Developers & Integrators | Rendering endpoints, `X-FolioCast-*` telemetry headers, Site/Feeds/Schedule APIs, OTA distribution, custom dashboards, and POST-only control plane. |
| **[Security Specification & Cryptographic Model](security.md)** | Security Auditors & Developers | Ed25519 trust chain, `foliocast-*-v2` signing formats, constant-time verification, control-plane auth, probe quarantine, CSP, and container hardening. |
| **[Developer Guide & Quality Verification](development.md)** | Contributors & CI/CD Engineers | `mise` toolchain (Go 1.27, Python 3.14), Makefile targets, linters, fuzzing & mutation testing, coverage gates, and CI/CD release pipelines. |

---

## Navigating by Persona

### "I just want to run the dashboard and see it working."
1. Follow the **[Quick Start Guide](../README.md#quick-start--2-minutes)** to launch FolioCast via Docker Compose or Python.
2. Open [`http://localhost:8000`](http://localhost:8000) in your web browser to view the live dashboard preview, Site/Feeds/Schedule editors, and fleet manager.
3. Preview any built-in view at native Kindle PW5 landscape resolution: [`transit_bus`](http://localhost:8000/dashboards/transit_bus.png?kindle=pw5&rotate=0), [`transit_rail`](http://localhost:8000/dashboards/transit_rail.png?kindle=pw5&rotate=0), [`transit_path`](http://localhost:8000/dashboards/transit_path.png?kindle=pw5&rotate=0), [`micromobility`](http://localhost:8000/dashboards/micromobility.png?kindle=pw5&rotate=0), or [`weather`](http://localhost:8000/dashboards/weather.png?kindle=pw5&rotate=0).

### "I want to configure FolioCast for my city, transit agency, or smart home."
1. Browse **[`config/examples/`](../config/examples/README.md)** for ready-to-copy packs:
   - `njt_bus_hoboken/` — NJ Transit Bus Route 126 + Citi Bike (Hoboken, NJ)
   - `njt_rail_hoboken/` — NJ Transit Rail DepartureVision (`transit_rail`)
   - `path_hoboken/` — 5-tab Hoboken commuter pack (`BUS | RAIL | PATH | BIKES | WEATHER`)
   - `nyc_mta_subway/` — Multi-division RT-only MTA Subway (`A/C/E` + `1/2/3`) + PATH + Citi Bike
   - `generic_gtfs_boston/` — Generic GTFS Static+RT (MBTA) + Generic GBFS (Bluebikes)
   - `zurich_metric/` — Metric European setup (`°C`, `km/h`, `Europe/Zurich`)
   - `home_assistant/` — Non-transit smart-home dashboard (`http_json` with `${HA_TOKEN}`)
2. Customize `config/site.json` (coordinates, units, timezone) and `config/feeds.json` (data providers), or edit them live in the Web UI / via `POST /api/site` and `POST /api/feeds`.
3. See **[Site, Feed & Provider Architecture](architecture.md#21-site-configuration-feed-registry--typed-observations)** and **[Site & Feeds Configuration API](api.md#5-site--feeds-configuration-api)**.

### "I have a Kindle Paperwhite and want to set it up."
1. Ensure your device is jailbroken (e.g. **WinterBreak** or **LanguageBreak** on FW 5.14.x–5.18.x).
2. Run `./scripts/install_kindle_usb.sh` or copy `FolioCast.sh` manually as described in **[Kindle Installation](hardware_kindle.md#3-installation)**.
3. Review **[Touch Gestures & Button Zones](hardware_kindle.md#4-touch-gestures--button-zones)** and **[Troubleshooting & FAQ](hardware_kindle.md#7-troubleshooting--faq)**.

### "I want to adjust commute hours, screen dimming, or poll rates."
1. Open the Web UI at `http://localhost:8000` and edit **Schedule State Machine**, or copy `config/schedule.example.json` to `config/schedule.json` (hot-reloads automatically).
2. See **[Schedule State Machine](architecture.md#23-schedule-state-machine-serverstate_machinepy)** for `version: 2` phase, window, `views`, and `interaction_view` behavior.

### "I want to inspect or audit the security model."
1. Read **[Cryptographic Trust Chain](security.md#1-cryptographic-trust-chain)** for Ed25519 root keys, `foliocast-ota-v2`, `foliocast-server-v2`, and `foliocast-resp-v2`.
2. Review **[Constant-Time Timing Attack Defenses](security.md#4-constant-time-timing-attack-defenses)** and **[Control Plane Authentication & Probe Quarantine](security.md#5-control-plane-authentication--web-ui-hardening)**.

### "I want to contribute code or run verification tests."
1. Read **[Prerequisites](development.md#1-prerequisites)** to set up `mise` (Go 1.27, Python 3.14, linters).
2. Run `make check` and review the invariants in [`AGENTS.md`](../AGENTS.md).

---

## Key Concepts & Terminology

- **Site vs. Feeds Separation**: `config/site.json` stores pure geographic identity (coordinates, city, units, timezone); `config/feeds.json` binds arbitrary feed IDs to pluggable providers (`gtfs`, `gbfs`, `open_meteo`, `njt_bus`, `njt_rail`, `path_rail`, `citibike_nyc`, `http_json`, `static`, `system`).
- **Typed `Observation[T]` Envelopes**: Every provider returns an `Observation` carrying `status` (`ok`, `stale`, `empty`, `error`), `as_of`, `source`, `is_live`, `is_mock`, and `error`, allowing widgets to render honest stale or outage cards without fabricating data.
- **Demand-Driven `FeedManager`**: Only queries feeds referenced by the rendered dashboard (`DashboardSpec.referenced_feeds()`), and automatically invalidates cached provider state whenever `site.json` or `feeds.json` changes.
- **Unified Declarative Views**: Built-in views (`transit_bus`, `transit_rail`, `transit_path`, `micromobility`, `weather`) and custom `config/dashboards/*.json` layouts all render through the same rect-bound DSL (`server/dashboard_dsl.py`).
- **Dynamic Policy Touch Zones (`X-FolioCast-Policy` `v=2`)**: The server sends `views=<v1..v5>` (4 tabs by default, up to 5) inside the signed policy header so the Kindle client dynamically maps bottom-bar buttons without hardcoding view names.
- **Conditional Polling (ETag 304)**: The Kindle sends `If-None-Match`; unchanged renders return `304 Not Modified` (still carrying frontlight, policy, action, and OTA headers) so the panel skips unnecessary e-ink refreshes.

---

## Frequently Asked Questions

### Do I need a Kindle to use FolioCast?
No. View and manage FolioCast in any browser at `http://localhost:8000`, or embed `/dashboard.png` / `/dashboards/<id>.png` in Home Assistant or any e-ink display.

### Where is the control token stored?
If `FOLIOCAST_CONTROL_TOKEN` is unset in `.env` or container environment variables, the server generates a cryptographically random 128-bit hex token on first start, logs it to stdout, and saves it (`0600`) at `<CACHE_DIR>/control_token` (`/app/cache/control_token` in Docker, or `cache/control_token` locally).

### Can Kindles running v1.x auto-OTA to v2.0.0?
No. `v2.0.0` is a clean breaking protocol release (`X-FolioCast-*` headers, `foliocast-*-v2` signing formats, `foliocast-arm` binary). Re-flash existing Kindles over USB once with `./scripts/install_kindle_usb.sh`; all subsequent `v2.x` releases update seamlessly over the air.

### How does the Kindle update itself on v2.x?
`foliocast-arm` checks `X-FolioCast-Version` and `X-FolioCast-SHA256` on authenticated polls, downloads `/foliocast-arm.manifest` and `/foliocast-arm`, verifies the `foliocast-ota-v2` Ed25519 signature, strict SemVer increase, exact byte size, and constant-time SHA-256 digest, updates `/mnt/us/documents/foliocast_backup`, and hot-reloads via `syscall.Exec`. It also embeds `FolioCast.sh` via `//go:embed` to self-update the launcher script on disk.

> [!TIP]
> Looking for ready-to-copy city or smart-home configs? Start with **[`config/examples/`](../config/examples/README.md)** for Hoboken (Bus/Rail/PATH), NYC MTA Subway, Boston MBTA, Zürich Metric, and Home Assistant packs.
