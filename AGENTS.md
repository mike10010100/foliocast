# Agent Coding & Engineering Handover Guide

Welcome, Agent! This document is designed for AI coding assistants working on the **FolioCast** (`v2.0.0+`) repository.

---

## Repository Standards & Engineering Architecture

**FolioCast** is a general-purpose, worldwide e-ink dashboard engine composed of:
1. **Kindle ARM Client (`client-go/`)**: Static Go binary (`foliocast-arm`) cross-compiled for Linux ARMv7 (Kindle Paperwhite 5), interfacing directly with framebuffer (`eips`), evdev touch/power events, frontlight (`lipc`), and kernel power management (`/sys/class/rtc/rtc0/wakealarm`, `/sys/power/state`, `powerd`). Uses strictly `X-FolioCast-*` headers, `foliocast-*-v2` signing formats, and policy `v=2`.
2. **Backend Server (`server/`, 29 modules)**: Python application separating geographic identity (`site_config.py`), pluggable data providers (`feeds.py`, `observations.py`, `providers/*.py` — generic GTFS Static+RT including RT-only multi-feed protobufs and `parent_station` resolution, generic GBFS v2/v3, Open-Meteo metric/imperial weather, HTTP/JSON, plus first-party NJ Transit Bus, NJ Transit Rail, PATH Rapid Transit, and Citi Bike NYC/NJ examples), unified declarative e-ink rendering (`canvas.py`, `dashboard_dsl.py`, `dashboards.py`, `render_dashboard.py`), schedule state machine (`state_machine.py`), Web UI (`web_ui.py`), fleet telemetry (`device_registry.py`), and signed OTA/response auth (`identity.py`, `ota.py`).
3. **Deployment & Provisioning Stack**: Multi-stage Docker image (`foliocast`), idempotent deployment script (`scripts/deploy.sh`), fail-closed Kindle USB installer (`scripts/install_kindle_usb.sh`), POSIX bootstrap launcher (`client-go/launcher/FolioCast.sh`), and zero-config mDNS (`_foliocast._tcp.local.`) / UDP (`FOLIOCAST_DISCOVER`) discovery.

When working in this repository:
- Treat all safety gates, linters, and verification checks as strict non-negotiable requirements.
- Never lower coverage gates (Go **93%**, Python **92%** branch), weaken lint rules, or bypass defensive error handling.
- Never hardcode city, transit agency, or coordinate assumptions into core rendering, layout, or schedule modules; keep NJ Transit / Citi Bike logic strictly inside `server/providers/` and `config/examples/`.
- Preserve documentation integrity and update `docs/` alongside any architectural or behavioral changes.

---

## Core Non-Negotiable Invariants

### 1. Zero External Dependencies for Go Client
- The Kindle client (`client-go/`) uses **100% Go standard library** (plus internal cryptographic signing packages in `client-go/internal/otasig`).
- Never introduce third-party Go dependencies to keep the binary small, static, memory-efficient, and secure on embedded hardware.

### 2. Cryptographic OTA & Server Identity Integrity (`foliocast-*-v2`)
- All OTA client updates (`foliocast-ota-v2`) and server identity certificates (`foliocast-server-v2`) must be cryptographically signed using Ed25519 (`client-go/cmd/otasign`).
- Client binaries verify SHA-256 hashes (constant-time `VerifySHA256`), strict SemVer increments, exact byte size, and signature validity before staging updates and calling `syscall.Exec`.
- Per-response authentication strictly enforces `foliocast-resp-v2` binding `X-FolioCast-Nonce`, path, status, body SHA-256, and all 13 control headers including `X-FolioCast-Policy`.

### 3. Defensive Concurrency, Gestures, & Power Management
- **Non-blocking Event Pump**: Input loops and gesture detection must never block on network I/O or long-running mutexes.
- **Race Safety**: Run tests with `-race` (`make test-go`) to guarantee zero data races.
- **Debounced Interaction**: Physical buttons and touch gestures must implement debouncing and reset `tapEmitted` across multitouch panels that omit `BTN_TOUCH=1`.
- **Hibernation Safety**: Keep `com.lab126.powerd` `preventScreenSaver=1` asserted across direct `/sys/power/state` kernel suspends and re-assert after post-resume network stabilization so `powerd`'s userland timer never hijacks the device into deep hibernation.

### 4. Honest Observations, Fallbacks & Test Isolation
- **Typed `Observation[T]` Envelopes**: Providers return honest `ok` / `stale` / `empty` / `error` status envelopes; never silently fabricate zero counts or mock departures on live failures.
- **Demand-Driven Fetching**: `FeedManager.fetch_many` only queries feeds referenced by the rendered dashboard and auto-invalidates caches whenever `SiteConfigStore` or `FeedConfigStore` generation increments.
- **LAN Discovery**: Launcher cascades Tier 1 mDNS (`foliocast.local`) → Tier 2 default gateway & ARP table → Tier 3 batched `/24` subnet sweep; Go client probes UDP `FOLIOCAST_DISCOVER` (port 8001) → `/24` subnet sweep, rejecting non-private and loopback addresses.
- **Test Isolation**: Tests must never read or mutate host `config/site.json`, `config/feeds.json`, `config/schedule.json`, or `config/dashboards/` (`tests/__init__.py` redirects all config/cache/dashboard paths to temporary directories; use `IsolatedConfigMixin`).

### 5. Semantic Versioning, CHANGELOG & Automated Release Invariants
- **Manual CHANGELOG Curation Required**: Contributors and AI agents are strictly required to curate all changes for every PR in [`CHANGELOG.md`](CHANGELOG.md) under `## [X.Y.Z] - YYYY-MM-DD` following [Keep a Changelog](https://keepachangelog.com/).
- **Semantic Versioning Bumps**: Every Pull Request modifying application code, features, or bug fixes **must bump the version in [`VERSION`](VERSION)** according to [Semantic Versioning (SemVer 2.0.0)](https://semver.org/):
  - **Patch** (`2.0.x` → `2.0.y`): Backward-compatible bug fixes, security patches, docs updates, performance tuning, and minor refactors.
  - **Minor** (`2.x.0` → `2.y.0`): New providers, widgets, hardware support, or significant backward-compatible features.
  - **Major** (`x.0.0` → `y.0.0`): Breaking architectural overhauls or wire protocol changes.
- **Automated Version & CHANGELOG Verification**: `./scripts/check_version_bump.sh` is enforced in CI on every PR. CI fails closed if `VERSION` is not incremented or if a matching `CHANGELOG.md` entry is missing.
- **Automated GitHub Release Lifecycle on Merge**: When a PR is merged into `main`, GitHub Actions automatically verifies all gates (`go-client`, `python-server`, `shell`, `docker`) and creates the GitHub Release tag `vX.Y.Z` titled `vX.Y.Z - Production Release` populated from [`CHANGELOG.md`](CHANGELOG.md).

---

## Toolchain & Environment (`mise`)

This repository uses **[`mise`](https://mise.jdx.dev/)** ([`.mise.toml`](.mise.toml)) as the single source of truth for developer runtimes and linters:
- **Pinned Tools**: `go = "1.27"`, `python = "3.14"`, `golangci-lint = "latest"`, `shellcheck = "latest"`, `hadolint = "latest"`.
- **Python Dev Dependencies**: All test, lint, typecheck, and mutation-testing packages (`ruff`, `mypy`, `coverage`, `hypothesis`, `mutmut`, `pip-audit`, type stubs) live in [`requirements-dev.txt`](requirements-dev.txt).

---

## Mandatory Pre-Completion Checklist

Before reporting any work as complete, you **must execute and pass every step** of this verification pipeline:

```bash
# 0. Ensure mise toolchain & Python dev dependencies are ready
mise install && python3 -m pip install -q -r requirements-dev.txt

# 1. Check code formatting (Go, Python)
make fmt-check

# 2. Run static analysis, linting, and Mermaid validation (go vet, golangci-lint, mypy, ruff, shellcheck, check-mermaid)
make lint

# 3. Run all test suites (Go with -race, Python unittests, Shell launcher & version-bump tests)
make test

# 4. Enforce strict coverage gates (Go >= 93%, Python >= 92% branch)
make coverage

# 5. Verify Semantic Version bump & CHANGELOG entry
./scripts/check_version_bump.sh
```
