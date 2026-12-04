# FolioCast Documentation Hub

Welcome to the **FolioCast** technical documentation. This hub covers quick local exploration, Kindle Paperwhite 5 deployment, system architecture, HTTP APIs, cryptographic security, and developer quality gates.

---

## Documentation Directory

| Document | Target Audience | Primary Focus |
|---|---|---|
| **[Architecture & System Design](architecture.md)** | System Engineers & Maintainers | System topology, multi-tier arrival engine, native canvas rendering, modular DSL, schedule governor, location discovery, and fleet registry. |
| **[Hardware & Kindle Paperwhite Guide](hardware_kindle.md)** | Kindle Deployers & Hardware Users | PW5 hardware specs, jailbreak prerequisites, automated USB installer, bootstrap launcher, touch controls, `lipc` power management, and FAQ. |
| **[HTTP API & Protocol Reference](api.md)** | Developers & Integrators | Rendering endpoints, telemetry headers, JSON schemas, OTA distribution, schedule & location APIs, custom dashboards, and control plane commands. |
| **[Security Specification & Cryptographic Model](security.md)** | Security Auditors & Developers | Ed25519 root trust chain, signed OTA manifests, server identity certificates, constant-time verification, control-plane auth, CSP, and container hardening. |
| **[Developer Guide & Quality Verification](development.md)** | Contributors & CI/CD Engineers | `mise` toolchain (Go 1.27, Python 3.14), Makefile targets, linters, fuzzing & mutation testing, coverage gates, and CI/CD release pipelines. |

---

## Navigating by Persona

### "I just want to run the dashboard and see it working."
1. Follow the **[Quick Start Guide](../README.md#quick-start--2-minutes)** to launch FolioCast via Docker Compose or Python.
2. Open [`http://localhost:8000`](http://localhost:8000) in your web browser to view the interactive dashboard, fleet table, and schedule editor.
3. Open [`http://localhost:8000/dashboard.png?kindle=pw5&rotate=0`](http://localhost:8000/dashboard.png?kindle=pw5&rotate=0) to inspect the native 300 PPI Kindle PW5 e-ink rendering in landscape orientation.

### "I have a Kindle Paperwhite and want to set it up."
1. Ensure your device is jailbroken (e.g. **WinterBreak** or **LanguageBreak** on FW 5.14.x–5.18.x).
2. Follow the automated USB installer or manual setup in **[Kindle Installation](hardware_kindle.md#3-installation)**.
3. Review the **[Touch Gestures & Button Zones](hardware_kindle.md#4-touch-gestures--button-zones)** to learn about the bottom button bar, brightness toggle, and hardware power button behavior.
4. If your Kindle cannot locate the server automatically or you need to exit dedicated sleep mode, consult **[Troubleshooting & FAQ](hardware_kindle.md#7-troubleshooting--faq)**.

### "I want to adjust commute hours, screen dimming, or poll rates."
1. Open the Web UI at `http://localhost:8000` and scroll to **State Machine Schedule**.
2. Use the in-browser JSON editor to customize phases and time windows, then click **Save & Apply Schedule** (non-destructive auto-refresh pauses page reloads while editing).
3. For file-based configuration, copy `config/schedule.example.json` to `config/schedule.json` and edit it directly (hot-reloads automatically).
4. Detailed state machine behavior is documented in **[Schedule State Machine](architecture.md#24-schedule-state-machine-serverstate_machinepy-serverschedulepy)**.

### "I want to customize my home location, bus stops, or Citi Bike stations."
1. Copy `config/location.example.json` to `config/location.json` and set your coordinates, address, and transit preferences (or set `TRACKER_*` env vars in `.env`).
2. FolioCast automatically discovers the nearest Citi Bike stations and pairs the closest inbound Washington St and Clinton St Route 126 stops.
3. For runtime inspection and updates, call `GET /api/location` or `POST /api/location` (documented in **[Location Configuration & Auto-Discovery API](api.md#5-location-configuration--auto-discovery-api)**).
4. See **[Location Configuration & Multi-Modal Transit Auto-Discovery](architecture.md#26-location-configuration--multi-modal-transit-auto-discovery-serverlocationpy-servercitibike_discoverypy-servertransit_providerpy-servertransit_catalogpy)** for the provider design and pedestrian geometry model.

### "I want to inspect or audit the security model."
1. Read the **[Cryptographic Trust Chain](security.md#1-cryptographic-trust-chain)** to understand how Ed25519 keys authenticate OTA updates and server responses.
2. Review **[Constant-Time Timing Attack Defenses](security.md#4-constant-time-timing-attack-defenses)** to verify timing side-channel mitigations.
3. Inspect **[Control Plane Authentication & Web UI Hardening](security.md#5-control-plane-authentication--web-ui-hardening)** governing administrative tokens and Content Security Policy (CSP).

### "I want to contribute code or run verification tests."
1. Read **[Prerequisites](development.md#1-prerequisites)** to set up `mise` (Go 1.27, Python 3.14, linters).
2. Run `make check` to execute format checks, linters, Mermaid validation, tests, audits, and coverage gates across all stacks.
3. Review the non-negotiable engineering invariants in [`AGENTS.md`](../AGENTS.md).

---

## Key Concepts & Terminology

- **Multi-Tier Arrival Engine**: Queries NJ Transit's GTFS-BUS static schedule merged with GTFS-RT protobuf trip updates and vehicle occupancy first; if unavailable, falls back to NJ Transit DepartureVision (BUSDV2 JSON) and NJ Transit's public GraphQL API without interrupting the display.
- **Multi-Corridor Transit Auto-Discovery**: Evaluates user coordinates against a curated 14-stop Route 126 catalog to pair the closest inbound Washington St stop with the closest inbound Clinton St stop using pedestrian walking distance (1.25× urban circuity, 80 m/min).
- **Adaptive Layout Engine**: When coordinates fall outside Citi Bike coverage or micro-mobility is disabled, the morning layout dynamically expands bus departure cards to full height with zero dead space.
- **Hero Presentation Views**:
  - `morning` (5:00 AM – 12:00 PM): Citi Bike dock & e-bike hero with compact Route 126 bus bar.
  - `evening` (12:00 PM – 5:00 AM): Route 126 departure hero (showing live minute countdowns, clock times for 60+ min horizons, and honest `ON TIME` vs `SCHEDULED` badges) with Citi Bike summary bar.
  - `weather`: Current conditions, 3-column telemetry grid, precipitation probability gauge, and 4-day forecast strip.
- **Conditional Polling (ETag 304)**: The Kindle client requests images with `If-None-Match`. When rendered pixels have not changed, the server returns `304 Not Modified`, conserving Wi-Fi radio power and preventing unnecessary e-ink screen flashes.
- **Cascading Discovery**:
  - **Bootstrap Launcher (`FolioCast.sh`)**: Tier 1 mDNS (`foliocast.local`) → Tier 2 default gateway & ARP neighbors → Tier 3 batched `/24` subnet sweep, verified against `/identity` and `/healthz`.
  - **Go Client (`client-go/discovery.go`)**: UDP broadcast (`FOLIOCAST_DISCOVER` / `FOLIOCAST_OFFER` on port 8001) → parallel `/24` subnet sweep, authenticated via signed `/identity` responses.
- **Interaction Overlay**: Client-side state machine (`idle` → `session` → `hold`) coordinating frontlight illumination, manual view holds, and temporary fast-polling on physical device interaction.

---

## Frequently Asked Questions

### Do I need a Kindle to use FolioCast?
No. You can view and manage FolioCast in any desktop or mobile browser at `http://localhost:8000`, or embed `/dashboard.png` (or `/dashboards/<id>.png`) into Home Assistant or any e-ink / smart display.

### Where is the control token stored?
If `TRACKER_CONTROL_TOKEN` is not explicitly set in `.env` or container environment variables, the server generates a cryptographically random 128-bit hex token on first start, logs it to stdout, and persists it with `0600` permissions at `<CACHE_DIR>/control_token` (`/app/cache/control_token` in Docker, or `cache/control_token` locally).

### What Kindle models are supported?
The client is built and tested for **Kindle Paperwhite 5 (11th Gen, 2021)** running 32-bit Linux ARMv7 (`GOARM=7`). The server dynamically detects panel geometry from client `w` and `h` query parameters and supports both standard 800×480 displays and native 1648×1236 PW5 panels.

### How does the Kindle update itself?
The Go binary reads `X-Tracker-Version` and `X-Tracker-SHA256` headers on authenticated dashboard polls. When a newer signed release is available, it fetches the signed manifest and binary, verifies the Ed25519 signature, strict SemVer increase, exact byte size, and SHA-256 digest, updates the on-device backup, and hot-reloads via `syscall.Exec`. It also embeds `FolioCast.sh` via `//go:embed` and atomically self-updates the launcher script on disk.
