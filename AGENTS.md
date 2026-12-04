# Agent Coding & Engineering Handover Guide

Welcome, Agent! This document is designed for AI coding assistants (Antigravity, Claude, Cursor, Copilot, etc.) working on the **FolioCast** repository.

---

## Repository Standards & Engineering Architecture

**FolioCast** implements a low-power e-ink dashboard ecosystem composed of:
1. **Kindle ARM Client (`client-go/`)**: Static Go binary (`foliocast-arm`, with `/tracker-arm` route compatibility) cross-compiled for Linux ARMv7 (Kindle Paperwhite 5), interfacing directly with framebuffer (`eips`), evdev touch/power events, frontlight (`lipc`), and kernel power management (`/sys/class/rtc/rtc0/wakealarm`, `/sys/power/state`, `powerd`).
2. **Backend Server (`server/`, 27 modules)**: Python application serving native-resolution e-ink PNG dashboards, NJ Transit GTFS-BUS + BUSDV2/GraphQL arrival predictions, Citi Bike GBFS auto-discovery, Open-Meteo weather, modular Dashboard DSL layouts, declarative schedule state machine, location configuration, fleet telemetry, and signed OTA updates.
3. **Deployment & Provisioning Stack**: Multi-architecture Docker image (`foliocast`), idempotent deployment script (`scripts/deploy.sh`), automated Kindle USB installer (`scripts/install_kindle_usb.sh`), POSIX bootstrap launcher (`client-go/launcher/FolioCast.sh` with `TransitTracker.sh` compatibility symlink), and zero-config mDNS (`_foliocast._tcp.local.`) / UDP (`FOLIOCAST_DISCOVER`) discovery.

When working in this repository:
- Treat all safety gates, linters, and verification checks as strict non-negotiable requirements.
- Never lower coverage gates (Go **93%**, Python **92%**), weaken lint rules, or bypass defensive error handling.
- Preserve documentation integrity and update `docs/` alongside any architectural or behavioral changes.

---

## Core Non-Negotiable Invariants

### 1. Zero External Dependencies for Go Client
- The Kindle client (`client-go/`) uses **100% Go standard library** (plus internal cryptographic signing packages in `client-go/internal/otasig`).
- Never introduce third-party Go dependencies to keep the binary small, static, memory-efficient, and secure on embedded hardware.

### 2. Cryptographic OTA & Server Identity Integrity
- All Over-The-Air (OTA) client updates and server identity certificates must be cryptographically signed using Ed25519 (`client-go/cmd/otasign`).
- Client binaries verify SHA-256 hashes, strict SemVer increments, exact byte size, and signature validity before staging updates and calling `syscall.Exec`.
- Per-response authentication binds client nonce (`X-Tracker-Nonce`), path, status, body SHA-256, and signed control headers (`transit-tracker-resp-v2` with `v1` fallback).

### 3. Defensive Concurrency, Gestures, & Power Management
- **Non-blocking Event Pump**: Input loops and gesture detection must never block on network I/O or long-running mutexes.
- **Race Safety**: Run tests with `-race` (`make test-go`) to guarantee zero data races.
- **Debounced Interaction**: Physical buttons and touch gestures must implement debouncing to prevent event queue flooding.
- **Hibernation Safety**: Keep `com.lab126.powerd` `preventScreenSaver=1` asserted across direct `/sys/power/state` kernel suspends and re-assert after post-resume network stabilization so `powerd`'s userland timer never hijacks the device into deep hibernation.

### 4. Robust Fallbacks & Graceful Degradation
- **Bus Arrivals**: Primary NJ Transit GTFS-BUS static + GTFS-RT protobuf (`server/gtfs_bus.py`), falling back to DepartureVision BUSDV2 JSON and public GraphQL (`server/bus_tracker.py`).
- **Citi Bike Discovery**: 6-tier station catalog fallback (`server/citibike_discovery.py`) including 24h disk cache and a bundled 2,519-station offline seed (`server/data/citibike_stations_seed.json`).
- **LAN Discovery**: Launcher cascades Tier 1 mDNS (`foliocast.local`) → Tier 2 default gateway & ARP table → Tier 3 batched `/24` subnet sweep; Go client probes UDP `FOLIOCAST_DISCOVER` (port 8001) → `/24` subnet sweep, rejecting non-private and loopback addresses.
- **Test Isolation**: Tests must never read or mutate host `config/location.json` or `config/schedule.json` (`tests/__init__.py` redirects `LOCATION_CONFIG` to a temp directory; use `IsolatedLocationMixin`).

### 5. Semantic Versioning, CHANGELOG & Automated Release Invariants
- **Manual CHANGELOG Curation Required**: Contributors and AI agents are strictly required to curate all changes for every PR in [`CHANGELOG.md`](CHANGELOG.md) under `## [X.Y.Z] - YYYY-MM-DD` following [Keep a Changelog](https://keepachangelog.com/).
- **Semantic Versioning Bumps**: Every Pull Request modifying application code, features, or bug fixes **must bump the version in [`VERSION`](VERSION)** according to [Semantic Versioning (SemVer 2.0.0)](https://semver.org/):
  - **Patch** (`1.42.x` → `1.42.y`): Backward-compatible bug fixes, security patches, docs updates, performance tuning, and minor refactors.
  - **Minor** (`1.x.0` → `1.y.0`): New dashboard modes, hardware support, or significant new features.
  - **Major** (`x.0.0` → `y.0.0`): Breaking architectural overhauls or wire protocol changes.
- **Automated Version & CHANGELOG Verification**: `./scripts/check_version_bump.sh` is enforced in CI on every PR. CI fails closed if `VERSION` is not incremented or if a matching `CHANGELOG.md` entry is missing.
- **Automated GitHub Release Lifecycle on Merge**: When a PR is merged into `main`, GitHub Actions automatically:
  1. Runs and requires 100% pass rate across all verification gates (`go-client`, `python-server`, `shell`, `docker`).
  2. Verifies release tag uniqueness.
  3. Automatically creates the GitHub Release tag `vX.Y.Z` titled `vX.Y.Z - Production Release` populated from [`CHANGELOG.md`](CHANGELOG.md).

---

## Toolchain & Environment (`mise`)

This repository uses **[`mise`](https://mise.jdx.dev/)** ([`.mise.toml`](.mise.toml)) as the single source of truth for developer runtimes and linters:
- **Pinned Tools**: `go = "1.27"`, `python = "3.14"`, `golangci-lint = "latest"`, `shellcheck = "latest"`, `hadolint = "latest"`.
- **Python Dev Dependencies**: All test, lint, typecheck, property-testing, and mutation-testing packages (`ruff`, `mypy`, `coverage`, `hypothesis`, `mutmut`, `pip-audit`, type stubs) live in [`requirements-dev.txt`](requirements-dev.txt).
- Whenever `mise` installs or upgrades the Python runtime (or on a fresh environment), ensure dev dependencies are installed via `python3 -m pip install -r requirements-dev.txt` (configured automatically via the `[hooks] postinstall` hook in [`.mise.toml`](.mise.toml)).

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

# 4. Enforce strict coverage gates (Go >= 93%, Python >= 92%)
make coverage

# 5. Verify Semantic Version bump & CHANGELOG entry
./scripts/check_version_bump.sh
```
