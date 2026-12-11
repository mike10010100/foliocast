# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [2.5.4] - 2026-12-11

### Fixed

- **Spurious OS Early-Wake Filtering (`client-go/power.go`)**:
  - Snapshots physical power-button / magnetic-cover IRQ counts (`gpio_keys`, `bd71828-pwr-*push`, `hall_sensor`, `pwrkey`/`onkey`, explicitly excluding charger `dcin-in`/`dcin-out` IRQs) from `/proc/interrupts` across `/sys/power/state` suspends.
  - When an early resume occurs with `/sys/class/rtc/rtc0/wakealarm` still armed and zero power-button IRQ or `KEY_POWER` delta (such as Lab126's daily `00:09` `alarmtimer`/`AdmDaemon` wake), stays dark with Wi-Fi off and immediately re-suspends for the remaining schedule window instead of falsely turning on the frontlight and launching an interactive session (bounded by `spuriousWakeLimit`, failing open on unfamiliar hardware).
- **OTA Secondary-CPU Cleanup Tracking (`client-go/power.go`)**:
  - Records secondary CPU cores already offlined across an OTA `syscall.Exec` hot-reload in `offlinedCPUs` so `cleanup()` always restores all cores cleanly on exit.

### Changed

- **Dynamic CPU Frequency Scaling With Single-Core Offlining (`client-go/power.go`, `client-go/kindle.go`, `client-go/main.go`, `docs/hardware_kindle.md`)**:
  - Stopped pinning CPU scaling governors to `powersave` (which hurt race-to-idle during 60s active `peak` fetch/render bursts in live PW5 coulomb-counter telemetry) while keeping secondary CPU cores (`cpu1+`) offline.
  - Automatically restores any `powersave`-pinned cores inherited across an OTA hot-reload from `v2.5.1`–`v2.5.3` back to `ondemand` on startup without requiring a reboot.

---

## [2.5.3] - 2026-12-10

### Changed

- **Container Base Image & CI Maintenance**:
  - Upgraded runtime Docker base image from `python:3.14-slim` to `python:3.15-slim` (#32).
  - Exempted Dependabot PRs from the SemVer/CHANGELOG PR gate in `.github/workflows/ci.yml`.

## [2.5.2] - 2026-12-09

### Changed

- **Reversible Secondary-CPU Offlining & Idle Bluetooth Disable (`client-go/power.go`, `client-go/kindle.go`, `client-go/main.go`)**:
  - Offlines secondary CPU cores (`/sys/devices/system/cpu/cpu[1-9]*/online` -> `0`) on `runSleepLoop` startup to eliminate idle timer wakeups and core leakage while awake, restoring all offlined cores (`1`) in `cleanup()`.
  - Disables idle Bluetooth via official LIPC string property (`lipc-set-prop -s com.lab126.btfd BTenable 0:1`) when no Bluetooth peripheral is connected (`BTconnectedDevName` empty), leaving MediaTek WMT / Wi-Fi untouched and re-enabling (`1:1`) in `cleanup()`.
  - Stops `lab126_gui` (`Xorg`/`awesome`/`blanket`) immediately after the first rendered frame in `runSleepLoop` (including during awake `peak` windows) rather than waiting for the first `offpeak` suspend.
  - Cancels `startPowerListener` (`lipc-wait-event`) cleanly before `syscall.Exec` on OTA, mode switch, and restart to prevent orphaned child processes.
  - Updated `docs/hardware_kindle.md`.

---

## [2.5.1] - 2026-12-09

### Changed

- **Paperwhite 5 Sysfs Battery & `powersave` CPU Governor (`client-go/battery.go`, `client-go/power.go`, `client-go/kindle.go`, `client-go/diagnostics.go`)**:
  - Added the real PW5 PMIC sysfs path (`/sys/class/power_supply/bd71827_bat/capacity`) first in `ReadBatteryInfo()` (and passive `GatherDiagnostics()`), enabling true zero-fork battery reads on PW5 hardware.
  - Added best-effort `powersave` CPU scaling governor pinning (`setCPUGovernor("powersave")`) in `runSleepLoop()` to reduce awake `peak` CPU power, with automatic restoration of each core's original governor (`restoreCPUGovernors()`) in `cleanup()`.
- **Userspace Process, Bluetooth & Tabular Log Polish (`client-go/actions.go`, `server/logsafe.py`, `docs/hardware_kindle.md`)**:
  - Filtered kernel threads (`PPID == 2`) out of `probe-procs` so all running userspace Kindle daemons are visible, added Bluetooth inspection (`rfkill`, `hciconfig`, `/sys/class/bluetooth`, `btfd` LIPC) to `probe-net`, and added `current_avg` to `probe-power`.
  - Preserved tabs as spaces in `safe_log_lines()` so tabular kernel/probe outputs remain aligned in logs.
  - Corrected PW5 SoC documentation in `docs/hardware_kindle.md` to MediaTek MT8113/MT8512 (`hwtcon_v2`, `bd71827_bat`).

---

## [2.5.0] - 2026-12-09

### Added

- **Expanded Read-Only Kindle Hardware Probing (`client-go/actions.go`, `server/server.py`, `server/web_ui.py`)**:
  - Added 4 allowlisted read-only system probes to `POST /diag/probe` and the Web UI: `probe-power` (sysfs `power_supply`, `/sys/power`, CPU frequency governors, active wakeup sources), `probe-net` (Wi-Fi power-save, `/proc/net/wireless`, routes, `wifid` state with SSID/BSSID redaction), `probe-procs` (process table, loadavg, meminfo, interrupts, `dmesg` tail), and `probe-display` (`fb0` attributes, EPDC sysfs, `eips` flags).
  - Added 2 strictly read-only, non-shell parameterized probes validated on both server and client:
    - `sysfs:<path>`: pure-Go read-only file/directory inspector jailed to `/sys/` and an allowlisted set of safe `/proc/` diagnostic files/subtrees, enforcing lexical and post-`EvalSymlinks` jail checks, non-regular-file (FIFO/device) rejection, and 16 KiB read caps.
    - `lipc-get:<target>:<prop>`: invokes `lipc-get-prop` directly (no shell) with strict non-flag identifier validation (`^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$`) and case preservation.
  - Added a 32 KiB output cap on probe responses and wired a **Read-Only Inspector** input into the Web Control Plane UI.
  - Synchronized `docs/api.md` and `docs/security.md`.

---

## [2.4.2] - 2026-12-09

### Changed

- **Kindle Battery & Awake-Cycle Efficiency (`client-go/power.go`, `client-go/dashboard.go`, `client-go/battery.go`, `client-go/client_log.go`, `client-go/main.go`, `client-go/kindle.go`, `client-go/schedule.go`)**:
  - **Suspend Retry Before Awake Fallback**: Retries transient early `/sys/power/state` failures (`elapsed < 10s`) up to 2× after a 3s interruptible backoff while keeping Wi-Fi off and re-arming the RTC for the remaining duration, preventing a single kernel reject from leaving the Kindle awake for an entire 10m or 60m cycle.
  - **Partial E-Ink Refresh With Periodic Full Scrub**: Uses non-flashing `eips -g` on routine consecutive same-view, same-presentation awake ticks (cutting full high-voltage EPDC flashes by ~83% during peak), while keeping full-flash `eips -f -g` on startup, view/presentation changes, post-suspend wakes, and every 6th render to clear ghosting.
  - **Zero-Fork `/proc/net/route` Polling & Reduced `lipc` Forks**: Replaced `ip route` subprocess polling in `waitForNetwork()` with pure-Go `/proc/net/route` parsing at 150ms intervals (with `ip route` fallback), switched `ReadBatteryInfo()` to check Linux sysfs first before falling back to `lipc-get-prop`, cached unchanged schedule frontlight targets (`flIntensity`/`schedAmberLevel`, invalidated on taps, sessions, and suspend resumes), and skipped redundant `wirelessEnable`/`preventScreenSaver` `lipc-set-prop` forks across consecutive awake ticks.
  - **Batched & Quiet Remote Logging**: Batched buffered log lines into newline-delimited `POST /log` requests (up to 48 KiB per request) and suppressed repetitive steady-state `"staying awake"` / routine `"suspending"` / on-time `"woke after"` chatter while preserving all phase transitions, clamps, retries, wake anomalies, errors, and power-button wakes.
  - Added `/sys/class/power_supply/*` paths to passive `GatherDiagnostics()` and synced `docs/hardware_kindle.md`.

---

## [2.4.1] - 2026-12-07

### Fixed

- **Kindle Post-Wake & Offline Remote Log Delivery (`client-go/client_log.go`, `client-go/power.go`, `client-go/main.go`)**:
  - Deferred `"Sleep mode: woke after ..."` remote logging until after `waitForNetwork()` completes so post-suspend wake logs are no longer dropped while Wi-Fi is still re-associating.
  - Added a bounded FIFO retry buffer (`maxBufferedLogs = 32`) inside `startLogSender` that preserves remote logs across temporary Wi-Fi/server outages, stops early on the first failed send to avoid offline timeout cascades, and flushes queued entries in order once connectivity returns (including after power-button interactive wakes).
  - Increased `waitForNetwork()` default route headroom from 10s to 15s (`30 × 500ms`) to absorb slower post-suspend Wi-Fi DHCP wakes without delaying normal fast wakes.
- **Benign Client Disconnect Traceback Noise (`server/server.py`)**:
  - Suppressed `ConnectionResetError`, `BrokenPipeError`, `ConnectionAbortedError`, and `TimeoutError` stack traces in `FolioCastHTTPServer.handle_error()` while preserving tracebacks for unexpected server exceptions.

---

## [2.4.0] - 2026-12-07

### Added

- **Full-Featured Web Control Plane UI (`server/web_ui.py`)**:
  - Upgraded the Web UI with per-device fleet targeting (`all` or individual `client_id`), sticky run-mode switching (`POST /mode`), lifecycle action runner (`restart`/`update`/`reboot`/`clear_backup`), diagnostics & hardware probe queuing (`POST /diag/request`, `POST /diag/probe`), and a rich fleet table (online/stopped status, client/firmware versions, pending actions/modes, battery + charging bolt, panel dimensions, relative last-seen age, IP).
  - Added native accessible `<dialog>` modals for inspecting per-device recent logs + `/diag` snapshots and for live/mock testing any configured feed (`GET /api/feeds/<id>`).
  - Added schedule runtime override controls (`force_phase`, `force_fast_poll`, clear override, reset) + upcoming 24-hour transitions view, a custom dashboard list/editor/delete panel, screen resolution selector (`PW5 1648×1236`, `Scribe 2480×1860`, `800×480`), active states across all preview tab bars, config error banners, a stopped-fleet HTTP 205 notice, automatic preview cache-busting after saves, and structured `try/catch` error/success feedback.
- **Custom Dashboard Deletion API (`server/dashboards.py`, `server/server.py`)**:
  - Added `DELETE /dashboards/<id>` (authenticated via `X-FolioCast-Token`) and `DashboardRegistry.delete_custom_dashboard()`, refusing built-in deletions and cleanly restoring built-in specs if a custom override file is deleted.

### Changed

- **Web UI Auth Parity & Strict Security Headers (`server/web_ui.py`, `server/server.py`, `server/render_dashboard.py`)**:
  - Stopped embedding unauthenticated fleet telemetry (`/devices`) and schedule config (`/schedule`) inside `GET /` HTML; sensitive control-plane views now hydrate client-side via authenticated `fetch()` once unlocked with `X-FolioCast-Token`.
  - Tightened Web UI CSP with `frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'`, URL-encoded query links, added `X-Frame-Options: DENY` and `X-Content-Type-Options: nosniff` to JSON responses, and overlaid per-request `batt_level`/`is_charging` cleanly onto `"system"` feed observations.
- **CI Release Notes, Docker Smoke Test & Tooling (`ci.yml`, `pyproject.toml`)**:
  - Updated GitHub Release automation in `.github/workflows/ci.yml` to extract only the matching `## [X.Y.Z]` section from `CHANGELOG.md` instead of posting the full changelog history.
  - Enhanced CI Docker smoke testing to verify valid PNG output from `/dashboard.png?mock=1` and read-only `./config:/app/config:ro` custom dashboard mounting.
  - Aligned `pyproject.toml` `ruff.target-version` to `py314` and restricted `S101` (`assert`) exemption strictly to `tests/*`.
- **v1→v2 Cleanup & Documentation Sync**:
  - Fixed NJT env var documentation in `config/examples/njt_bus_hoboken/README.md`, updated `config/examples/zurich_metric/feeds.json` to the 2026 Swiss GTFS timetable permalink with route filters, cleaned up `scripts/install_kindle_usb.sh` (removed unused duplicate `documents/foliocast-arm` copy, guarded `${USER:-}`, fixed remount device hint), replaced personal LAN subnet defaults in `client-go/config.go` & `client-go/discovery.go`, removed stale v1 comments/`tracker-arm` ignore entries, and synchronized `docs/api.md`, `docs/security.md`, and `docs/hardware_kindle.md`.

---

## [2.3.5] - 2026-12-07

### Fixed

- **Web UI Feed Secret Preservation, Strict Validation & Parallel Fetching (`server/feeds.py`, `server/logsafe.py`)**:
  - Preserved stored secrets (`password`, `token`, `secret`, `api_key`, sensitive HTTP headers, and URL query/userinfo credentials) when saving round-tripped redacted feed specs from the Web UI or API, preventing accidental overwrite with `"***"` or `REDACTED`.
  - Expanded `logsafe.redact()` and `sanitize_feed_spec()` to redact URL query parameters, Basic Auth userinfo, JSON/dict credential values, `Bearer`/`Basic` auth headers, and `Cookie`/`Secret` headers.
  - Added strict type/range/shape validation in `validate_feeds_config()` (rejecting booleans, NaN/Inf, out-of-range TTLs/limits/coordinates, and malformed lists/dicts before saving), `os.fsync()` on atomic saves, provider `close()` lifecycle cleanup when feeds are modified/removed, per-provider init fault isolation, and parallel bounded `ThreadPoolExecutor` fetching in `FeedManager.fetch_many()`.
- **Control-Plane Concurrency, Auth Hardening & `DeviceRegistry` Fixes (`server/device_registry.py`, `server/server.py`, `server/state_machine.py`, `server/dashboards.py`, `server/discovery.py`, `server/observations.py`)**:
  - Added thread-safe `list_devices_dicts()` snapshots so `/devices` and `/` cannot hit `deque mutated during iteration`, moved diagnostics/log disk I/O off `DeviceRegistry._lock`, persisted and reloaded `diagnostics.txt`/`diagnostics.json` across container restarts, cleaned up evicted device directories, preserved per-device `last_poll_interval` across `offpeak → peak` transitions, and fixed per-device `POST /resume` while globally stopped.
  - Stopped `do_POST` from registering unauthenticated client IDs before auth checks, stopped `HEAD /dashboard.png` from consuming queued `pending_action`/`pending_diag` commands, handled `HEAD` response signing cleanly, looped `_read_body()` until full `Content-Length` (rejecting truncated bodies and conflicting duplicate `Content-Length` headers), sanitized/redacted `/log` storage, validated `/diag` battery values and ASCII-only `?batt=`, caught `FeedStorageError` (`500`) on `DELETE /api/feeds/<id>`, bracketed IPv6 in `X-FolioCast-Server`, and aligned `/foliocast-arm` `X-FolioCast-Version` with the OTA manifest.
  - Locked `state_machine.ConfigStore.save_config()` with `os.fsync()`, validated `force_phase` string type, exposed active `overrides` in `GET /schedule`, added immediate hot-reload/deletion detection and strict depth/version/type validation in `DashboardRegistry`, guarded `Observation.to_dict()` for non-dataclass payloads, and added private-network filtering + error backoff + Zeroconf cleanup in `discovery.py`.
- **Site Timezone Consistency & Data Provider Resilience (`server/site_config.py`, `server/providers/`, `server/render_dashboard.py`)**:
  - Added `site_now()` / `site_timezone()` and propagated `site.timezone` consistently across scheduling, dashboard clocks, hero ETAs, stale `AS OF` badges, and transit/weather providers.
  - Added shared retry sessions (`502/503/504`) and bounded gzip-aware HTTP response reading (`read_bounded_bytes`).
  - **GTFS (`gtfs_generic.py`)**: Fixed `route_id` vs `route_short_name` filtering (e.g. MBTA `Red`), honored GTFS-RT `CANCELED` trips and `SKIPPED` stops instead of falling back to static schedules, added `today + 1` service-day lookahead for late-night renders, separated static ZIP download session/lock from foreground RT fetches, pruned unused trips from the static index, invalidated index on `static_url` change, capped stale RT age with negative backoff, and fixed `estimate_departure_epoch` midnight backward rollback.
  - **NJ Transit (`njt_bus.py`, `njt_rail.py`)**: Separated `_NJTGTFSBackend` session from `NJTransitBusProvider`, added automatic 401/403/invalid-token refresh retry, added `STATUS_STALE` fallback (600s) and `Observation` error invariant (`data=None`, never caching errors), honored `allow_realtime=False` on NJT Bus, fixed `SEC_LATE` double-counting on relative rail statuses, guarded malformed `SEC_LATE` / null GraphQL `data`, and dropped already-departed trains.
  - **GBFS / PATH / Open-Meteo / HTTP-JSON**: Matched hyphenated `"e-bike"` vehicle types (e.g. PubliBike Zürich), handled GBFS v3 `"num_bikes_available": null`, kept `is_mock=True` strictly offline, validated GBFS disk catalog `source_url`, added NY/NJ metro bounds for auto-nearest PATH station selection, safely handled Open-Meteo JSON `null` fields and 7-day forecasts, and interpolated `${ENV_VAR}` in `http_json` URLs.
- **Rendering Performance, Layout Safety & Kindle Scribe Support (`server/canvas.py`, `server/server.py`, `server/dashboard_dsl.py`, `server/kindle_image.py`, `client-go/panel.go`)**:
  - Cached parsed TrueType fonts (`@lru_cache`) in `canvas.py` and cached final Kindle-formatted PNG bytes + ETag in `server.py` (skipping PNG re-encoding on cache hits and `304 Not Modified`).
  - Guarded inverted/zero layout rects in `VStack`/`HStack`/`MicromobilityWidget`, prevented hero clock ETA collision with status pills, ellipsized `MetricCardWidget`/`EntityListWidget`/`WeatherForecastWidget` overflow, honored `MicromobilityWidget(style="bar", max_stations=...)`, kept the header brightness button aligned with the Kindle touch hitbox, fixed `ellipsize_to_width(..., 0)` and `ScaledDraw._outline(0)`, and raised panel bounds to `2600x2000` for native Kindle Scribe (`2480x1860`) support.

---

## [2.3.4] - 2026-12-06

### Fixed

- **Wall-Clock Suspend Accounting & Timer Expiry (`client-go/power.go`, `client-go/interaction.go`, `client-go/dashboard.go`, `client-go/main.go`, `client-go/schedule.go`)**:
  - Stripped Go monotonic clock readings (`wallNowFn` / `.Round(0)`) for suspend-spanning timestamps and deadlines so `enterSuspend()` reports real wall-clock sleep duration instead of frozen `CLOCK_MONOTONIC` (`~2s`), and `Overlay` (`HoldUntil` / `FastUntil`), OTA backoff, and LAN rediscovery backoff advance accurately across Linux `mem` suspend-to-RAM.
  - Stopped `runSleepLoop` from calling `getNextPollInterval` on failed fetches so a lingering fast-poll hold never traps sleep mode into 60s awake polling.
- **Pre-Suspend Log Flushing, Dedicated HTTP Transport & Idle Socket Cleanup (`client-go/client_log.go`, `client-go/main.go`, `client-go/power.go`, `client-go/dashboard.go`)**:
  - Added `flushLogs()` and a dedicated `*http.Transport` with `ResponseHeaderTimeout` + `CloseIdleConnections()` before/after disabling Wi-Fi and suspending, eliminating recurring 30s server keep-alive timeouts and delayed/dropped pre-suspend logs.
  - Added final JSON payload size capping in `postDiagnostics` so HTML/quote escaping cannot exceed the server's 64 KiB `/diag` cap.
- **Kindle `sleep-suspend` Control-Plane & Interaction Fixes (`client-go/power.go`, `client-go/actions.go`, `client-go/input.go`, `client-go/gesture.go`, `client-go/kindle.go`, `client-go/config.go`, `client-go/launcher/FolioCast.sh`, `server/state_machine.py`)**:
  - Checked `ctx.Err()` after `fetchAndDrawDashboard` and during suspend settle delay so HTTP `205` Stop / `SIGTERM` exits immediately and runs `cleanup()` instead of suspending for 10–60 minutes.
  - Waited for in-flight diagnostics (`waitPendingDiagnostics`) before arming `/sys/class/rtc/rtc0/wakealarm` so `X-FolioCast-Diag: full` (`probeRTCWake`) can never clear an armed RTC alarm before suspend.
  - Hardened `X-FolioCast-Action: update` / `restart` fallback and `sleep-suspend` → `oneshot` mode switches so `lab126_gui` is restored instead of leaving the Kindle frozen, and fixed `actionDisableAds`'s `sqlite3` check.
  - Enabled physical power-button wake on idle/dormant screens while awake in `-sleep` / non-suspend windows (and early interactive session exit on power press), cleared both frontlight intensity and warmth (`schedAmberLevel`) on session exit, restored pre-session `Suspend` preference if a post-session fetch fails, preserved existing policy on malformed `X-FolioCast-Policy` headers, fixed slow-tap double-firing in `GestureDetector`, promoted `realtime=True` during overnight interactive wakes (`state_machine.py`), skipped redundant OTA manifest fetches when `X-FolioCast-Version` is not newer, stripped trailing `/` in server URLs, and fixed `FolioCast.sh` `wait_for_network` loopback matching.
- **Docker Config Persistence, Custom Dashboards & Clean Shutdown (`server/paths.py`, `server/dashboards.py`, `server/server.py`, `docker-compose.yml`, `Dockerfile`, `scripts/deploy.sh`)**:
  - Fixed `REPO_DIR` in Docker (`/app` instead of `/`) and `resolve_dashboards_dir()` so host-mounted `./config/dashboards/*.json` files always load even when read-only for UID `foliocast`, with writable `/app/cache/dashboards` fallback for UI/API saves.
  - Unset default `SITE_CONFIG` / `FEEDS_CONFIG` / `SCHEDULE_CONFIG` overrides in `docker-compose.yml` so read-only `/app/cache/*.json` fallback configs persist across container restarts, added Docker JSON log rotation, added `HEALTHCHECK` to `Dockerfile`, and forced `ALLOW_UNSIGNED_OTA=0` + fast `unhealthy` failure in `scripts/deploy.sh`.
  - Added `SIGTERM` clean shutdown (`FolioCastHTTPServer` with `daemon_threads=True`) to cleanly unregister mDNS on container stops, served `/favicon.ico`, quieted routine `200 /healthz` and idle keep-alive timeout log noise, and included redacted HTTP status codes in server logs.

---

## [2.3.3] - 2026-12-04

### Added

- **Browser Tab SVG Favicon (`server/web_ui.py`, `tests/test_server_http.py`)**:
  - Added an inline SVG `data:image/svg+xml` browser tab favicon (`FAVICON_SVG` / `FAVICON_DATA_URI`) to the FolioCast web control plane UI matching FolioCast's matte-slate bezel, warm e-paper canvas, modular dashboard cards, and amber status indicator.
  - Added HTTP integration assertions in `tests/test_server_http.py` verifying the `<link rel="icon">` markup, valid SVG XML payload, and `img-src 'self' data:` CSP allowance.

---

## [2.3.2] - 2026-12-04

### Documentation

- **Publication-Grade Architecture, Security & Touch-Zone Diagrams + Docs Polish (`README.md`, `docs/*.md`, `docs/images/*.png`, `scripts/generate_docs_diagrams.py`)**:
  - Replaced cluttered Mermaid flowcharts in `README.md`, `docs/architecture.md` (fixing the stale `28 Modules` topology count → `29 Modules`), and `docs/security.md` with 2× supersampled high-DPI architectural diagrams (`architecture-overview.png`, `security-trust-chain.png`) matching FolioCast's matte-slate + warm e-paper palette across GitHub Light and Dark modes.
  - Added an annotated Kindle Paperwhite 5 touch-zone & hardware control visual map (`kindle-touch-zones.png`) to `docs/hardware_kindle.md` and tightened the remaining Mermaid state and sequence diagrams (`docs/architecture.md`, `docs/hardware_kindle.md`) with concise human-readable labels.
  - Added unified cross-doc navigation headers and GitHub alert callouts across all 6 documentation guides (`docs/README.md`, `docs/architecture.md`, `docs/hardware_kindle.md`, `docs/api.md`, `docs/security.md`, `docs/development.md`), plus reproducible diagram generation via `scripts/generate_docs_diagrams.py`.

---

## [2.3.1] - 2026-12-04

### Documentation

- **README Landing Page Refresh & Anonymized PW5 Screenshots (`README.md`, `docs/images/*.png`, `scripts/generate_readme_screenshots.py`)**:
  - Added centered README hero header with real CI/release/runtime badges, quick-jump links, a high-contrast hardware-framed Paperwhite 5 hero showcase, and a scannable capability table.
  - Replaced the legacy ASCII dashboard sketch with a 2×2 visual gallery (`transit_rail`, `micromobility`, `weather`, and `mta_subway` custom pack) plus an expandable showcase covering `transit_path`, the `home_status` Home Assistant DSL pack, and the `v2.3.0` size-adaptive 2/4/6/12 dock card tiers.
  - Added reproducible, strictly anonymized screenshot generator (`scripts/generate_readme_screenshots.py`) pinned to `config/*.example.json` and public landmark demo data.

---

## [2.3.0] - 2026-12-04

### Changed

- **Configurable E-Bike Dock Count (Default 4, Range 1–12)** (`server/providers/gbfs_generic.py`, `server/providers/citibike_nyc.py`, `server/feeds.py`, `server/dashboards.py`, `config/feeds.example.json`, `config/examples/*/feeds.json`):
  - Changed default `max_stations` for `gbfs` and `citibike_nyc` feeds from `6` to `4` and validated `1 <= max_stations <= 12` in `validate_feeds_config()`.
  - Removed the hardcoded `"max_stations": 6` clamp on the built-in `micromobility` dashboard so `MicromobilityWidget` automatically honors the feed's configured dock count (while still allowing explicit `max_stations` overrides in custom dashboards).
- **Size-Adaptive Dock Cards & Row-Balanced Grid** (`server/dashboard_dsl.py`):
  - Replaced the fixed 2-column grid in `MicromobilityWidget` with a row-balanced layout (`_dock_grid_rows`) that eliminates orphan holes across `1..12` docks and gives higher-priority e-bike docks wider top-row cards when counts aren't evenly divisible (e.g. `2 + 3` for 5 docks).
  - Introduced four distinct card visual tiers selected dynamically from each card's allocated `(width, height)`:
    - **Hero / Showcase** (`card_h >= 240`, 1–3 docks): Shaded header band, giant `48–74pt` e-bike hero with vector bolt, status pill (`E-BIKES READY` / `LOW E-BIKES` / `CLASSIC ONLY`), bordered telemetry tiles, labeled capacity bar, and walk-distance footer.
    - **Feature** (`150 <= card_h < 240`, default 4 docks on PW5 & 5-dock rows): Shaded header band, split `48pt` e-bike hero + Classic/Docks metrics + status pill, and labeled `8px` 3-segment dock capacity bar.
    - **Standard KPI** (`96 <= card_h < 150`, 6–9 docks PW5 & 4 docks `800×480`): Compact header, 3-column `E-BIKES | CLASSIC | DOCKS` KPI strip scaled for wide/narrow columns, and `6px` capacity bar.
    - **Compact Density** (`card_h < 96`, 10–12 docks PW5 & 6–12 docks `800×480`): Tight single-row telemetry strip with optional `4px` bottom capacity accent bar.

---

## [2.2.1] - 2026-12-04

### Documentation

- **Documentation Accuracy Sync (`docs/architecture.md`, `docs/development.md`, `docs/security.md`, `AGENTS.md`)**:
  - Updated the schedule `views` table in `docs/architecture.md` from the legacy 3-view limit/default to up to 5 views (default 4), added header Refresh (`↻`), rapid-transit/subway cards (`mode: "subway"`), RT-only multi-feed GTFS capabilities, and the `nyc_mta_subway` / `path_hoboken` example packs.
  - Updated server module counts (`28` → `29`) across `docs/architecture.md`, `docs/development.md`, and `AGENTS.md`, and documented `path_rail` URL validation and `?key=` / `?api_key=` query-param redaction in `docs/security.md`.

---

## [2.2.0] - 2026-12-04

### Added

- **Generic GTFS-RT Realtime-Only, Multi-Feed & `parent_station` Support** (`server/providers/gtfs_generic.py`, `server/feeds.py`, `server/logsafe.py`):
  - Added realtime-only mode (no mandatory `static_url`) and unscheduled/dynamic GTFS-RT trip merging so agencies like **NYC MTA Subway** and synthetic-trip feeds work without static `trip_id` matching.
  - Added multi-feed `trip_updates_urls` and `vehicle_positions_urls` lists, multi-platform stop aggregation (`ids`), `headsigns` terminal maps, `parent_station` child-platform expansion in `build_index()`, and `${ENV_VAR}` URL interpolation (with `?key=` / `?api_key=` redaction in `logsafe.redact()`).
- **Native PATH Rapid-Transit Provider (`path_rail`) & Built-In `transit_path` Dashboard** (`server/providers/path_rail.py`, `server/dashboards.py`, `server/state_machine.py`, `config/feeds.example.json`):
  - Added `PATHRailProvider` (`type: "path_rail"`) backed by Port Authority's keyless `ridepath.json` live feed covering all 13 PATH stations with nearest-station auto-selection, direction grouping (`To New York` / `To New Jersey`), ISO-8601 countdown calculation, TTL caching, and stale fallback.
  - Registered built-in `transit_path` view (`PATH` tab) pairing directional PATH cards with a compact nearby bikeshare strip.
- **Rapid-Transit / Subway Hero Layout (`mode: "subway"`)** (`server/dashboard_dsl.py`):
  - Added directional rapid-transit cards in `TransitDeparturesWidget` featuring crisp circular e-ink bullets for 1–2 character subway lines (`A`, `C`, `E`, `1`, `2`, `3`) and rounded pills for multi-character rapid-transit codes (`33RD`, `WTC`, `JSQ`, `NWK`), hero countdowns, departure clocks, and multi-line upcoming rows.
- **NYC MTA Subway & Hoboken 5-Tab PATH Example Packs** (`config/examples/nyc_mta_subway/`, `config/examples/path_hoboken/`, `config/examples/README.md`):
  - Added turnkey `nyc_mta_subway` pack (keyless multi-division `A/C/E` + `1/2/3` GTFS-RT + 14th St PATH + Citi Bike, plus LIRR/Metro-North/MTA Bus recipes) and `path_hoboken` 5-tab commuter pack (`BUS | RAIL | PATH | BIKES | WEATHER`), validated continuously in `tests/test_feeds.py`.

---

## [2.1.0] - 2026-12-04

### Changed

- **Header Refresh Relocation & Fixed-Coordinate Touch Cluster** (`server/canvas.py`, `server/dashboard_dsl.py`, `server/dashboards.py`, `client-go/gesture.go`, `client-go/input.go`, `client-go/interaction.go`):
  - Relocated the **Refresh (`↻`)** button out of the bottom navigation bar into the header right beside **Brightness (`☼`)**, freeing ~25% of bottom-bar horizontal space for view tabs.
  - Pinned the `[☼]` (`x: 564..598`, hit box `556..604, y <= 72`) and `[↻]` (`x: 610..644`, hit box `605..652, y <= 72`) header icons to fixed design coordinates immune to variable-width clock/date text and `?mock=1` badges, eliminating prior brightness/refresh touch-zone overlap.
  - Made the clock/date region (`x > 652, y <= 72`) a forgiving secondary Refresh target, tightened top-left header tap strictly to `y <= 72`, and disabled the overlapping bottom-left corner zone by default so card taps never hijack views.
- **4 Default Bottom Tabs & Up to 5 Policy Views** (`server/state_machine.py`, `server/render_dashboard.py`, `config/schedule.example.json`, `client-go/input.go`, `client-go/interaction.go`):
  - Raised `MAX_BUTTON_VIEWS` / `maxButtonViews` from `3` to `5` and updated default schedule `views` to display all four built-in views (`BUS | RAIL | BIKES | WEATHER`) by default.
  - Slimmed the bottom button bar height from `42px` to `38px` (`BottomBarThresholdY: designH - 48`).
- **Page-by-Page E-Ink Visual Polish Across All 4 Dashboards** (`server/canvas.py`, `server/dashboard_dsl.py`, `server/dashboards.py`):
  - Added optical bbox text centering (`draw_centered_text`) and crisp vector icons (`draw_refresh_button`, `draw_vector_bolt`) replacing blurry/boxy fallback glyphs across header badges, pills, battery indicators, and bottom tabs.
  - **Transit Bus (`transit_bus`)**: Enlarged hero countdown to `74pt` with baseline-aligned `MIN`, added `"Departs HH:MM AM"` directly beneath the urgency pill, deduplicated route prefixes in headsigns, replaced duplicated minute/dot strings in upcoming rows with clean clock times + `LIVE`/`SCHED` badges, added subtle stop-code footers, and centered empty-service notices.
  - **Transit Rail (`transit_rail`)**: Expanded departure board to 7 rows on PW5, centered `LINE` and `STATUS` pills, muted `TBD` track cells, and added subtle clock sub-labels beneath `< 60 min` countdowns.
  - **Micromobility (`micromobility`)**: Upgraded PW5 station cards to a 3-column KPI strip (`[bolt] E-BIKES | CLASSIC | DOCKS`) with a bottom 3-segment dock capacity fill bar, muted zero-ebike cards, and added `(Xm)` walk times + live/sched dots to the compact bus strip.
  - **Weather (`weather`)**: Standardized header layout (`{site.name}` + `{site.region} • Local Weather`), dropped redundant live location badge, replaced placeholder KPI sub-labels with live feels-like/humidity/wind descriptors, differentiated left-card thermal advisories from the right-card precipitation pill (renamed `"RADAR"` → `"TODAY"`), and vertically centered the 4-day outlook with per-day mini rain-probability bars.

### Fixed

- **NJ Transit Rail Midnight AM/PM Timestamp Parsing** (`server/providers/gtfs_generic.py`):
  - Updated `_CLOCK_RE` in `estimate_departure_epoch()` to parse optional seconds (`(?::\d{2})?`) before `AM`/`PM`, fixing NJT RAILDATA timestamps like `04-Dec-2026 12:39:00 AM` that previously dropped `AM` and rendered `12:39 PM` after midnight.

---

## [2.0.1] - 2026-12-03

### Fixed

- **Git & Docker Ignore Rules for v2 Runtime Configs & Changelog Redaction** (`.gitignore`, `.dockerignore`, `CHANGELOG.md`):
  - Added local runtime configuration files `config/site.json`, `config/feeds.json`, and `config/dashboards/*.json` alongside `config/schedule.json` so personal coordinates, addresses, and custom dashboards are never tracked by Git or sent into Docker build contexts.
  - Redacted personal address and coordinate literals from the historical `1.42.5` changelog entry.

---

## [2.0.0] - 2026-12-03

> **Breaking Release — Complete Ontological Overhaul**
>
> FolioCast `v2.0.0` decouples the server, renderer, configuration model, and Kindle protocol from Hoboken/NJ Transit assumptions into a general-purpose, worldwide e-ink dashboard engine supporting arbitrary external transit agencies (generic GTFS Static+RT, generic GBFS v2/v3), metric/imperial weather, and arbitrary HTTP/JSON feeds — while shipping **NJ Transit Bus**, **NJ Transit Rail (DepartureVision)**, and **Citi Bike NYC/NJ** as concrete first-party example providers and config packs.

### Breaking Changes

- **Wire Protocol & Cryptographic Domain Separation (`foliocast-*-v2`)**:
  - Standardized all HTTP headers strictly on `X-FolioCast-*` (request: `X-FolioCast-Client-ID`, `X-FolioCast-Client-Version`, `X-FolioCast-Firmware`, `X-FolioCast-Battery`, `X-FolioCast-Charging`, `X-FolioCast-View`, `X-FolioCast-Mode`, `X-FolioCast-Nonce`, `X-FolioCast-Token`; response: `X-FolioCast-Poll-Interval`, `X-FolioCast-Brightness`, `X-FolioCast-Warmth`, `X-FolioCast-Presentation`, `X-FolioCast-Server`, `X-FolioCast-Resolved-View`, `X-FolioCast-View`, `X-FolioCast-Policy`, `X-FolioCast-Version`, `X-FolioCast-SHA256`, `X-FolioCast-Diag`, `X-FolioCast-Mode`, `X-FolioCast-Action`, `X-FolioCast-Cert`, `X-FolioCast-Auth`). All legacy `X-Tracker-*` and `X-Kindle-*` aliases have been removed.
  - Bumped cryptographic signing formats to `foliocast-ota-v2`, `foliocast-server-v2`, and `foliocast-resp-v2` (Ed25519 signing payload covers all 13 control headers including `X-FolioCast-Policy`). Removed legacy `transit-tracker-*-v1/v2` verification fallbacks.
  - Bumped schedule policy header to `v=2` (`MAX_POLICY_LEN=512`), adding `views=<v1,v2,v3>` so the Kindle client dynamically derives bottom-bar touch zones without hardcoding view names.
  - Retired `tracker-arm`, `tracker-arm.manifest.json`, `/tracker-arm`, `/tracker-arm.manifest`, `TransitTracker.sh`, and `/tmp/transit-tracker/` paths in favor of `foliocast-arm`, `foliocast-arm.manifest.json`, `/foliocast-arm`, `/foliocast-arm.manifest`, `FolioCast.sh`, and `/tmp/foliocast/`.
- **Configuration Split (`site.json` + `feeds.json` + `schedule.json` v2)**:
  - Replaced Hoboken-coupled `config/location.json` (`version: 1`) with pure geographic identity `config/site.json` (`version: 2`, env overrides `FOLIOCAST_SITE_*`) and pluggable feed registry `config/feeds.json` (`version: 2`).
  - Upgraded `config/schedule.json` to `version: 2` with semantic view IDs (`transit_bus`, `transit_rail`, `micromobility`, `weather`, or custom dashboard IDs), `views` button lists, and `interaction_view` per phase/window. Retired legacy `morning` and `evening` view aliases.
- **Control Plane HTTP Semantics & Probe Quarantine**:
  - Control mutations (`/stop`, `/resume`, `/mode`, `/action`, `/diag/request`, `/diag/probe`, `/api/site`, `/api/feeds`, `/schedule`, `/dashboards/<id>`) strictly require `POST` (or `DELETE /api/feeds/<id>`) with `X-FolioCast-Token`; `GET` on `/stop`, `/resume`, `/diag/request`, `/diag/probe` returns `405 Method Not Allowed`, and `GET /mode` / `GET /action` are strictly read-only.
  - Quarantined Kindle hardware probes (`probe-frontlight`, `probe-touch`, `probe-touch-raw`, `probe-rtc`, `probe-lipc`, `disable-ads`) under `POST /diag/probe` (`X-FolioCast-Diag: probe:<name>`), narrowing `POST /action` strictly to lifecycle actions (`restart`, `reboot`, `update`, `clear_backup`).
  - Removed legacy `/api/location` endpoint in favor of `/api/site` (reset via `{"action": "reset"}`) and `/api/feeds` (`GET`/`POST`/`DELETE`).

### Added

- **Worldwide Generic Provider Layer (`server/providers/`, `server/observations.py`, `server/feeds.py`, `server/geo.py`)**:
  - `GenericGTFSProvider` (`type: "gtfs"`): Standard GTFS Static zip + GTFS-Realtime `TripUpdates` / `VehiclePositions` with DST-safe service-day parsing, custom auth headers (`${ENV_VAR}` interpolation), and configurable stop/route filtering for any transit agency worldwide.
  - `GenericGBFSProvider` (`type: "gbfs"`): Standard GBFS v2/v3 auto-discovery (`gbfs.json` or direct URLs), proximity station selection, e-bike priority sorting, and bounded disk caching for any bikeshare network worldwide.
  - `OpenMeteoWeatherProvider` (`type: "open_meteo"`): Imperial (`°F`, `mph`) and metric (`°C`, `km/h`) forecasts keyed dynamically to `site.json` coordinates, units, and IANA timezone.
  - `HttpJsonFeedProvider` (`type: "http_json"`), `StaticFeedProvider` (`type: "static"`), and `SystemFeedProvider` (`type: "system"`) under a single demand-driven `FeedManager` with automatic cache invalidation when site or feed configs change.
  - Typed `Observation[T]` envelopes (`status`: `ok` / `stale` / `empty` / `error`, `as_of`, `source`, `is_live`, `is_mock`, `error`) replacing silent zero/empty fallbacks with honest stale/error states.
- **First-Party Concrete Examples (`server/providers/njt_*.py`, `server/providers/citibike_nyc.py`, `config/examples/`)**:
  - **NJ Transit Rail (`njt_rail`)**: New first-party DepartureVision rail provider (RAILDATA + public NJT GraphQL fallback) powering the new built-in `transit_rail` view with train IDs, track badges, destinations, and status tags.
  - **NJ Transit Bus (`njt_bus`)** and **Citi Bike NYC/NJ (`citibike_nyc`)**: Rebuilt cleanly on top of `GenericGTFSProvider` and `GenericGBFSProvider`.
  - Five validated example packs under `config/examples/`: `njt_bus_hoboken`, `njt_rail_hoboken`, `generic_gtfs_boston` (MBTA + Bluebikes), `zurich_metric` (SBB/VBZ + PubliBike in metric units), and `home_assistant` (non-transit smart-home dashboard).
- **Unified Declarative Dashboard Engine (`server/dashboard_dsl.py`, `server/dashboards.py`, `server/render_dashboard.py`)**:
  - Replaced legacy imperative `morning_view.py` and `evening_view.py` with one unified rect-bound declarative DSL (`vstack`, `hstack`, `box`, `header`, `transit_departures`, `micromobility`, `weather_hero`, `precip_card`, `weather_forecast`, `metric_card`, `entity_list`, `text_notice`, `button_bar`) shared by all built-in (`transit_bus`, `transit_rail`, `micromobility`, `weather`) and custom dashboards.
  - Extracted browser preview UI into `server/web_ui.py` with live Site, Feeds, and Schedule configuration panels.

### Fixed

- **Kindle Multitouch Tap Recovery (`client-go/gesture.go`)**: Reset `tapEmitted` when a new non-release multitouch event arrives while touch is inactive, preventing missed taps on Kindle panels that omit `BTN_TOUCH=1`.
- **Site & Feed Validation (`server/site_config.py`, `server/feeds.py`, `server/dashboards.py`)**: Validated IANA timezones via `zoneinfo.ZoneInfo`, rendered `"City, Country"` cleanly when `state` is empty (e.g., `"Zürich, CH"`), rejected non-HTTP(S) feed URLs at config-save time, isolated provider fetch exceptions into `STATUS_ERROR` observations, and pruned deleted custom dashboard JSON files on hot-reload.

### Upgrade Guide (v1.x → v2.0.0)

1. **Kindle Re-Flash Required**: Because `v2.0.0` switches signing formats (`foliocast-*-v2`), headers (`X-FolioCast-*`), and binary name (`foliocast-arm`), Kindles running `v1.x` cannot auto-OTA to `v2.0.0`. Connect your Kindle over USB and re-run `./scripts/install_kindle_usb.sh` (which installs `FolioCast.sh` and `foliocast-arm`).
2. **Configuration Migration**: Copy `config/site.example.json` → `config/site.json`, `config/feeds.example.json` → `config/feeds.json`, and `config/schedule.example.json` → `config/schedule.json` (or copy any pack from `config/examples/`). Existing v1 `config/schedule.json` files are safely rejected with a log warning and fall back to built-in v2 defaults until migrated.
3. **Environment Variables**: Rename `TRACKER_CONTROL_TOKEN` → `FOLIOCAST_CONTROL_TOKEN`, `TRANSIT_DEFAULT_MODE` → `FOLIOCAST_DEFAULT_MODE`, `MAX_DEVICES` → `FOLIOCAST_MAX_DEVICES`, and `LOCATION_*` → `FOLIOCAST_SITE_*` per `.env.example`.

---

## [1.42.13] - 2026-12-03

### Security

- **Prevent V2-to-V1 Policy Downgrade & Hardened Certificate Verification** (`client-go/internal/otasig/otasig.go`, `server/server.py`, `client-go/dashboard.go`):
  - Refused `transit-tracker-resp-v1` fallback in `otasig.VerifyResponse` whenever `X-Tracker-Policy` is present so a LAN MITM cannot force a v1 signature and tamper with unauthenticated policy headers.
  - Prevented untrusted `X-Tracker-Resp-Format: transit-tracker-resp-v1` request headers from downgrading clients reporting version `>= 1.36.0` on the server, and omitted `X-Tracker-Policy` when signing legacy v1 responses.
  - Rejected negative `IssuedAt` timestamps in Go `otasig.VerifyCert` to match `server/identity.py`, switched Go OTA SHA-256 comparison to constant-time `VerifySHA256`, and restricted `HttpJsonDataSource` to `http`/`https` schemes.
- **Fail-Closed Kindle USB Installer** (`scripts/install_kindle_usb.sh`):
  - Refused to compile and flash an unsigned ARM client when `secrets/ota_ed25519.key` is missing or key derivation fails unless `ALLOW_UNSIGNED_OTA=1` is explicitly passed, matching `Makefile` and `scripts/deploy.sh`.

### Fixed

- **OTA Reboot-Downgrade Loop & Path Unification** (`client-go/main.go`, `client-go/dashboard.go`, `client-go/discovery.go`, `client-go/config.go`, `client-go/actions.go`, `server/ota.py`, `Makefile`):
  - Unified Go client `BinaryPath` (`/tmp/foliocast-arm`), `BackupPath` (`/mnt/us/documents/foliocast_backup`), and server URL files (`foliocast_server.txt`) with `FolioCast.sh` (keeping legacy read/sync compatibility for `tracker_backup` and `tracker_server.txt`) so OTA updates persist across Kindle reboots instead of reverting to the initial USB-flashed backup.
  - Updated `client-go` OTA downloads and `server/ota.py` / `Makefile` builds to stage and prefer `foliocast-arm` + `foliocast-arm.manifest.json` with automatic fallback to `tracker-arm`.
- **Browser Preview Silently Consuming Kindle Commands** (`server/server.py`):
  - Gated `X-Tracker-Action`, `X-Tracker-Diag`, and `X-Tracker-Mode` dequeueing strictly on `_is_client_device(params)` instead of `is_kindle`, stopping desktop Web UI previews (`?kindle=pw5&rotate=0`) from popping queued Kindle commands every 30 seconds.
- **Infinite Mode-Switch Re-Exec Loop & Custom View Preservation** (`client-go/dashboard.go`, `client-go/config.go`):
  - Stripped prior mode flags (`-resident`, `-oneshot`, `-sleep`, `-suspend`) via `stripModeFlags` before appending target mode flags on `X-Tracker-Mode` relaunches, eliminating infinite re-exec loops when switching from `sleep-suspend` to `sleep` or out of `oneshot`.
  - Updated `ResolveViewMode` to accept `"auto"` and any valid dashboard ID matching `^[a-z0-9_-]{1,32}$` so `weather` and custom views survive OTA and mode-switch `syscall.Exec`.
- **Broken Server Caches (Weather, Citi Bike, Catalog, Custom HTTP Data Sources)** (`server/render_dashboard.py`, `server/server.py`, `server/citibike.py`, `server/citibike_discovery.py`, `server/data_sources.py`, `server/dashboards.py`):
  - Routed dashboard renders and `/dashboards/<id>/data` through the `WEATHER_TRACKER` singleton instead of throwaway uncached `WeatherTracker()` instances.
  - Preserved `CitiBikeTracker` TTL cache and 15-minute `CB_STATUS_STALE` fallback when `set_stations()` is called with unchanged stations.
  - Bounded `CitiBikeCatalog`'s Tier-1 in-memory cache by its configured TTL (and a 5-minute retry window on degraded fallbacks).
  - Added config-keyed instance caching (`DataSourceRegistry.get_or_create_source`) for `HttpJsonDataSource` and fixed embedded `${ENV_VAR}` interpolation in header values (e.g. `Bearer ${HASS_TOKEN}`).
- **Frontlight Persistence, HTTP 304 Lighting Headers, & Awake Phase Clamping** (`server/server.py`, `client-go/main.go`, `client-go/dashboard.go`, `client-go/power.go`):
  - Included `X-Kindle-Brightness` and `X-Kindle-Warmth` on HTTP `304 Not Modified` responses so lighting transitions apply without requiring an image change, and skipped redundant `lipc-get-prop` forks when both headers are absent.
  - Cleared session frontlight upon `interactionAwake` exit so a failed post-session fetch cannot leave the panel lit across kernel suspend, and applied `policy.clampToBoundary` to the awake branch of `runSleepLoop`.
- **Schedule Override Crash & Fleet Online Cutoff** (`server/state_machine.py`, `server/device_registry.py`, `server/server.py`):
  - Cleared stale `_override_phase` references in `ConfigStore._apply_runtime_overrides` when a saved schedule removes that phase, preventing `KeyError` crashes in `resolve()`.
  - Passed the active schedule `poll_interval` into `DeviceRecord.to_dict()` on `GET /devices` so healthy off-peak and overnight devices report as online.

---

## [1.42.12] - 2026-12-03

### Changed

- **FolioCast Documentation Refresh & Accuracy Sweep** (`README.md`, `AGENTS.md`, `docs/README.md`, `docs/architecture.md`, `docs/api.md`, `docs/hardware_kindle.md`, `docs/security.md`, `docs/development.md`, `config/dashboards.example/README.md`):
  - Standardized project documentation on **FolioCast** branding, repository clone URL (`foliocast.git`), `FolioCast.sh` launcher, `foliocast_server.txt`, `foliocast.local` mDNS, `FOLIOCAST_DISCOVER` UDP discovery, and `foliocast:foliocast` container user.
  - Documented the automated Kindle USB installer (`scripts/install_kindle_usb.sh`), Python 3.14 / Go 1.27 toolchain, Go fuzzing (`make fuzz`), Python mutation testing (`make mutate-py`), and updated test/coverage counts (698 Python tests across 27 modules).
  - Corrected factual drift across technical specifications: GTFS-BUS primary arrival engine priority (before BUSDV2 JSON and GraphQL fallbacks), actual `/healthz`, `/identity`, manifest, and server certificate schemas, `/dashboard.png` `rotate=90` default and `205 Reset Content` status, Kindle `schedAmberLevel` LIPC property, `eips -f -g /tmp/transit-tracker/dashboard.png` invocation, accurate double-tap/power-button and dedicated-mode exit instructions, exact `VerifySHA256` implementation, CSP header, `<CACHE_DIR>/control_token` path, loopback rejection in `IsAdoptableIP`, and fixed broken Markdown heading anchors.
- **Repository Housekeeping & Runtime Polish** (`.env.example`, `.dockerignore`, `Makefile`, `docker-compose.yml`, `scripts/deploy.sh`, `scripts/reproduce_precip_collision.py`, `server/server.py`, `server/discovery.py`, `client-go/launcher/FolioCast.sh`, `tests/test_launcher.sh`):
  - Expanded `.env.example` with location, schedule override, storage, and fleet limit variables; excluded `.agents`, `build`, `client-go/*.out`, and `foliocast-arm*` in `.dockerignore` and `make clean`.
  - Updated `Makefile` `LAUNCHER` and `tests/test_launcher.sh` to reference canonical `client-go/launcher/FolioCast.sh` and added `scripts/check_version_bump.sh` and `tests/test_version_bump.sh` to `make check-sh`.
  - Updated server HTML title, startup banner (`FolioCast Server` / `_foliocast._tcp.local.`), `discovery.py` docstring, `deploy.sh` / `docker-compose.yml` comments, `FolioCast.sh` fallback banner, and replaced the hardcoded personal macOS font path in `scripts/reproduce_precip_collision.py`.

---

## [1.42.11] - 2026-11-07

### Dependencies

- **GitHub Actions**: Bump `actions/setup-python` from 7.0.0 to 7.1.0 in the github-actions group.

---

## [1.42.10] - 2026-10-22

### Changed

- **Idempotent Container Startup in `scripts/deploy.sh`**: Removed `--force-recreate` from `docker compose up -d foliocast` so boot-time and repeat deployments only recreate the container when the built image digest or Compose configuration changes.

---

## [1.42.9] - 2026-10-15

### Fixed

- **Kindle `powerd` Native Sleep & Deep Hibernation Hijack on Phase Transition** (`client-go/power.go`, `client-go/client_log.go`, `client-go/power_test.go`, `client-go/client_log_test.go`, `docs/architecture.md`, `.mise.toml`, `AGENTS.md`):
  - **Continuous `preventScreenSaver=1` Assertion Across Kernel Suspends**: Stopped releasing `com.lab126.powerd` `preventScreenSaver` to `0` before direct `/sys/power/state` suspends in `runSleepLoop` (`client-go/power.go`). Because `preventScreenSaver` is purely a userland `powerd` flag and holds no kernel wakelock, setting it to `0` allowed `powerd`'s 10-minute inactivity timer to accumulate and hijack the device into native sleep and deep hibernation (suspend-to-disk) after waking for `peak` mode.
  - **Post-Resume `preventScreenSaver=1` Re-Assertion**: Re-asserted `preventScreenSaver=1` after `waitForNetwork` in `runSleepLoop` so `powerd` reliably receives the inhibition signal even if the immediate post-thaw LIPC call races with `powerd` resuming.
  - **Bounded Active Diagnostic Payloads**: Capped diagnostic reports in `postDiagnostics` (`client-go/client_log.go`) to `60,000` bytes so full active probes (`X-Tracker-Diag: full`) never exceed the server's 64 KiB body limit.
  - **Regression Coverage**: Added `TestRunSleepLoop_NeverReleasesScreenSaverAcrossSuspendAndPeakTransition` in `client-go/power_test.go` and `TestClientLog_PostDiagnosticsTruncation` in `client-go/client_log_test.go`.
  - **Toolchain Formalization (`mise`)**: Added a `postinstall` hook in `.mise.toml` to automatically install `requirements-dev.txt` when `mise` upgrades Python patch versions, and documented the `mise` workflow in `AGENTS.md`.

---

## [1.42.8] - 2026-10-13

### Changed

- **Toolchain & CI Runtime Alignment (`Go 1.27` & `Python 3.14`)** (`.mise.toml`, `.github/workflows/ci.yml`, `client-go/go.mod`, `pyproject.toml`, `docs/development.md`):
  - Aligned `.mise.toml` local developer toolchain pins (`go = "1.27"`, `python = "3.14"`) and GitHub Actions CI runners (`go-version: '1.27'`, `python-version: '3.14'`) with the multi-stage `Dockerfile` images.
  - Updated `client-go/go.mod` target to `go 1.27`, `pyproject.toml` Mypy `python_version` to `"3.14"`, and developer setup documentation in `docs/development.md`.

---

## [1.42.7] - 2026-10-13

### Changed

- **Docker Runtime Image Upgrade & Dependabot Grouping** (`Dockerfile`, `.github/dependabot.yml`):
  - Upgraded container runtime base image from `python:3.11-slim` to `python:3.14-slim`.
  - Added `docker-images` update group to `.github/dependabot.yml` so multi-stage `Dockerfile` base image updates are batched into a single PR.

---

## [1.42.6] - 2026-10-13

### Changed

- **Docker Builder Image Upgrade** (`Dockerfile`): Upgraded multi-stage Go builder image from `golang:1.26-alpine` to `golang:1.27-alpine` for ARMv7 Kindle client cross-compilation and Ed25519 OTA signing.

---

## [1.42.5] - 2026-10-13

### Fixed

- **Test Suite Location Store Isolation & Local Config Preservation** (`tests/__init__.py`, `tests/test_dashboard_views.py`, `tests/test_server.py`, `tests/test_m4_geometry_adversarial.py`, `tests/test_m4_challenger_http_concurrency.py`, `tests/test_location_config.py`):
  - **Isolated Test Fixtures**: Added `IsolatedLocationMixin` and initialized `_global_test_loc_dir` along with `LOCATION_CONFIG` environment redirection in `tests/__init__.py` so tests always operate in clean temporary isolation and never read or write host configuration files.
  - **Eliminated Config Overwrite Leakage**: Removed rogue `reset_location_config()` calls during test teardown in `tests/test_m4_challenger_http_concurrency.py` and wrapped mutating test cases in `tests/test_dashboard_views.py`, `tests/test_server.py`, and `tests/test_m4_geometry_adversarial.py` with `IsolatedLocationMixin`.
  - **Restored User Location Configuration**: Restored the user's configured location from cache, ensuring the active dashboard and API endpoints immediately reflect the user's config rather than default municipal landmarks.
  - **Regression Coverage**: Added `test_store_reset_preserves_custom_file_on_disk` and `test_repo_config_location_json_never_modified_by_test_operations` in `tests/test_location_config.py` ensuring store resets never mutate existing on-disk location files and test runs never modify repository configuration.

---

## [1.42.4] - 2026-10-12

### Fixed

- **Real-Testing Campaign Invariant Rectifications** (`server/canvas.py`, `server/dashboard_dsl.py`, `server/location.py`, `server/transit_provider.py`, `tests/test_real_testing_regressions.py`):
  - **Status Abbreviation Honesty**: Updated `format_hero_eta` to map unmonitored timetable and status arrivals (`Scheduled`, `Canceled`, `Delayed`) to canonical, readable transit abbreviations (`SCHED`, `CANC`, `DELAY`) instead of raw 7-character slicing that truncated `"Scheduled"` to `"Schedul"`. Updated codified test assertions in `tests/test_hero_eta_and_badges.py`.
  - **Zero-Minute Walk Support**: Allowed `walk_min=0` across `LocationConfig` stops overrides and `Hoboken126Provider.resolve_stops`, supporting users residing directly at or adjacent to transit stops in alignment with `docs/api.md` and transit catalog distance math.
  - **Weather Hero Layout Containment**: Bounded `wx.condition` and daily high/low temperatures against card right boundaries using `ellipsize_to_width`, preventing long descriptions (e.g. WMO 99 `Thunderstorm with heavy hail`) from overflowing card boundaries and colliding with adjacent metric cards.
  - **Header Subtitle Containment**: Constrained `HeaderWidget` subtitles to available left space, preventing visual overlap with battery and time indicators.
  - **Regression Verification Suite**: Added `tests/test_real_testing_regressions.py` preserving failure cases discovered during ground-up real-testing execution.

---

## [1.42.3] - 2026-10-12

### Fixed

- **Off-Peak Transit Countdown, Status Badge, and Horizon Copy Mismatch** (`server/canvas.py`, `server/evening_view.py`, `server/morning_view.py`, `tests/test_hero_eta_and_badges.py`):
  - **Clock Time Hero for Far-Off Departures**: Replaced raw triple-digit minute countdowns (e.g. `160 MIN`) with human-readable departure clock times (e.g. `4:09 PM` or `2h 40m`) when next arrival is 60+ minutes away (`format_hero_eta`), with proportional typography and baseline alignment that eliminates visual glitches.
  - **Badge Telemetry Honesty (`SCHEDULED` vs `ON TIME`)**: Centralized badge resolution (`resolve_badge`, `is_arrival_live`) across morning and evening views. Prevented unmonitored static schedule departures lacking active vehicle telemetry from claiming `ON TIME`; unmonitored trips now accurately display `SCHEDULED`.
  - **Footer Copy Horizon Consistency**: Eliminated contradictory copy where cards with departures beyond the hour reported `"No further buses in next 60 min"`. Updated empty upcoming list copy to `"No other departures scheduled"` when the initial departure is beyond 60 minutes or unmonitored.
  - **Real-Testing Verification & Regression Coverage**: Added end-to-end regression and unit test suite in `tests/test_hero_eta_and_badges.py` validating hero formatting, live status detection, badge resolution, and dashboard image rendering.

---

## [1.42.2] - 2026-10-12

### Changed

- **Streamlined Dashboard Views & Hardware Button Alignment** (`server/dashboards.py`, `server/server.py`, `server/render_dashboard.py`, `config/dashboards/`):
  - Aligned desktop web dashboard navigation 1:1 with Kindle hardware touch buttons: `[ BUSES ]`, `[ CITI BIKE ]`, and `[ WEATHER ]`.
  - Reorganized redundant single-service focus layouts (`bus_focus.json` and `citibike_focus.json`) into `config/dashboards.example/` as custom DSL references with dedicated documentation (`config/dashboards.example/README.md`).
  - Added backward-compatible fallback aliases for `bus_focus` / `buses` -> `evening` and `citibike_focus` / `bikes` -> `morning` in `DashboardRegistry.get()`, `resolve_view()`, and server query routing.
  - Cleaned up example DSL definitions by removing duplicate top header nodes to prevent vertical text collisions when combining hero widgets with full-page displays.

### Fixed

- **Web Dashboard UX Hazards & Accessibility Remediation** (`server/server.py`):
  - **Non-Destructive Auto-Refresh**: Removed the hard 30-second `<meta http-equiv="refresh">` tag that wiped active user input in the Schedule JSON editor and collapsed details drawers. Implemented smart in-place image refresh (`setInterval`) that updates dashboard visuals without page reloads while inputs or editor drawers are active.
  - **Inline Accessible Diagnostics Modal**: Replaced asynchronous `window.open()` popups (frequently blocked by modern browser popup blockers) with an accessible `<dialog id="diagModal">` container and live log viewer.
  - **Unified Non-Blocking Notifications**: Replaced blocking native browser `alert()` dialogs with an animated `#toastNotification` status banner for all token saves, tracker toggles, fleet broadcasts, and device action queues.
  - **Form Semantics & Accessibility Compliance**: Wrapped the control token input and action button in a semantic `<form id="tokenForm">` with `autocomplete="current-password"`, and added standard `name` and `aria-label` attributes to all fleet and schedule `<select>` controls to eliminate browser DOM audit warnings.
  - **Responsive Fleet Table Action Cell**: Added `.device-actions-cell` CSS rule allowing action/diag/mode control groups to wrap cleanly on narrower viewports without horizontal table overflow.

---

## [1.42.1] - 2026-10-12

### Fixed

- **Weather Dashboard Precipitation 100% Boundary Collision** (`server/dashboard_dsl.py`):
  - Fixed an edge case where precipitation probability reaching 100% caused the percentage text (`100%`) to collide with or overflow past the right border of the metric card container across standard (800x480) and tall (800x600) layouts.
  - Implemented dynamic typography fitting to scale down font size when 3-digit percentages exceed available card inner width, maintaining vertical alignment with the umbrella glyph.
  - Right-aligned the progress meter scale `100%` label to prevent horizontal overshoot past the meter bar boundary.
  - Added real-testing reproduction script (`scripts/reproduce_precip_collision.py`) and regression test suites in `tests/test_dashboards.py`, `tests/test_render_dashboard.py`, and `tests/test_server_dashboard_http.py`.

---

## [1.42.0] - 2026-10-12

### Changed

- **FolioCast Clean Slate Protocol & Service Standardization** (`server/discovery.py`, `server/server.py`, `client-go/discovery.go`, `client-go/launcher/`):
  - Standardized UDP discovery protocol strictly on `FOLIOCAST_DISCOVER` and `FOLIOCAST_OFFER`, deprecating legacy transit tracker / bus tracker probe shims.
  - Streamlined mDNS service registration strictly to `_foliocast._tcp.local.`.
  - Standardized `/identity` endpoint response strictly to `{"service": "foliocast", "version": ...}`.
  - Promoted `FolioCast.sh` to primary Kindle launcher script while maintaining `TransitTracker.sh` as a relative symlink for legacy Kindle home screen shortcut compatibility.
  - Standardized client binary cross-compilation target to `foliocast-arm`, staging both `/foliocast-arm` and `/tracker-arm` routes on the server for zero-downtime OTA transitions.

### Added

- **Kindle USB One-Click Installer** (`scripts/install_kindle_usb.sh`):
  - Created automated Kindle Paperwhite installer script to detect USB-mounted Kindle filesystems, deploy `FolioCast.sh` and `TransitTracker.sh` to documents, build and stage `foliocast-arm`, and configure `foliocast_server.txt`.
  - Integrated script validation into `make check-sh`.

---

## [1.41.0] - 2026-10-11

### Changed

- **FolioCast Container Architecture & Stack Rebranding** (`docker-compose.yml`, `Dockerfile`, `scripts/deploy.sh`, `.github/workflows/ci.yml`):
  - Renamed primary Docker service, container name, and image targets to `foliocast` (`foliocast:v1.41.0` and `foliocast:latest`).
  - Migrated Docker Compose project to `foliocast` with dedicated named volume `foliocast-cache`.
  - Updated unprivileged container runtime user and group to `foliocast`.
  - Updated CI workflows and deployment scripts to orchestrate the `foliocast` stack.

- **Dual-Stack Discovery & Identity Backward Compatibility** (`server/discovery.py`, `server/server.py`, `client-go/discovery.go`, `client-go/launcher/TransitTracker.sh`):
  - Enabled dual UDP discovery probes and offers (`FOLIOCAST_DISCOVER` / `FOLIOCAST_OFFER` alongside `TRANSIT_TRACKER_DISCOVER` / `TRANSIT_TRACKER_OFFER`).
  - Added dual mDNS registration for both `_foliocast._tcp.local.` and `_transittracker._tcp.local.`.
  - Updated `/identity` endpoint to report `foliocast` service identity with backwards-compatible `legacy_service: transit-tracker`.
  - Provided `client-go/launcher/FolioCast.sh` launcher entrypoint.
  - Updated Go module path to `github.com/mike10010100/foliocast/client-go`.

---

## [1.40.2] - 2026-10-11

### Changed

- **Mise Toolchain & Linter Modernization** (`.golangci.yml`, `client-go/actions.go`):
  - Migrated `.golangci.yml` to the `version: "2"` configuration schema required by modern `golangci-lint` (v2.14.0+).
  - Modernized `client-go/actions.go` string building to use `fmt.Fprintf` over `b.WriteString(fmt.Sprintf(...))` conforming to `staticcheck` QF1012.
  - Verified end-to-end compatibility across Go 1.26, Python 3.11, shellcheck, and hadolint via local `mise` environment.

---

## [1.40.1] - 2026-10-11

### Changed

- **Scrub Personal Location Defaults & Anonymize Civic Fallbacks** (`server/location.py`, `server/weather.py`, `server/morning_view.py`, `server/evening_view.py`, `config/location.example.json`):
  - Replaced hardcoded personal address defaults with municipal civic landmark: **Hoboken City Hall** (`94 Washington St`, `40.7371, -74.0305`).
  - Anonymized default dashboard header banners to civic labels (`HOBOKEN CITY HALL • E-BIKE PRIORITY & 126 BUS`).
  - Updated all documentation examples, API schemas, and test suites to use public municipal coordinates and stops.

---

## [1.40.0] - 2026-10-11

### Added

- **Location Configuration & Store Architecture** (`server/location.py`, `server/paths.py`, `config/location.example.json`):
  - Added `LocationConfig` dataclass supporting user-configured coordinates, location names, addresses, routes, destinations, and walking distance thresholds.
  - Built thread-safe `LocationConfigStore` supporting stat-based hot reload, atomic temporary-file replacement, and multi-tier configuration precedence (hardcoded defaults -> `config/location.json` / `$LOCATION_CONFIG` -> `TRACKER_*` environment variables).
  - Provided clean out-of-the-box defaults for Hoboken, NJ with Route 126 and Hoboken Citi Bike stations when no config is provided.
  - Committed documented configuration template in `config/location.example.json`.

- **Live Location & Transit Management REST API** (`server/server.py`):
  - Added `GET /api/location` open endpoint providing real-time telemetry inspection of active location parameters, dynamically resolved bus stops, and nearest Citi Bike docks.
  - Added `POST /api/location` control endpoint authenticated via `X-Tracker-Token` (validated using `TRACKER_CONTROL_TOKEN`) for live runtime configuration updates, supporting JSON and form payloads with automatic data cache invalidation and atomic persistence.

- **Citi Bike GBFS Station Auto-Discovery Engine** (`server/citibike_discovery.py`, `server/data/citibike_stations_seed.json`):
  - Integrated live GBFS `station_information.json` resolver with 24-hour disk caching (`cache/citibike_stations.json`) and graceful fallback.
  - Bundled an offline seed cache (`server/data/citibike_stations_seed.json`) with 2,500+ NYC/NJ stations to guarantee deterministic CI execution and fast container initialization.
  - Implemented pedestrian geometry engine computing Haversine great-circle distance with a 1.25 urban circuity factor and 80 m/min walking speed.
  - Implemented station name normalizer converting raw cross-street titles into clean, legible intersection labels.
  - Implemented graceful out-of-coverage handling returning `[]` when coordinates are beyond micro-mobility coverage.

- **Extensible Multi-Modal Transit Stop Provider Interface** (`server/transit_provider.py`, `server/transit_catalog.py`):
  - Architected abstract `TransitStopProvider` interface supporting dynamic registry, decorator-based provider registration, and multi-agency transit extension (Hoboken, Jersey City, NYC MTA).
  - Implemented `Hoboken126Provider` with curated Route 126 catalog for Washington St and Clinton St corridors.
  - Implemented dual-corridor inbound pairing algorithm pairing the closest Washington St stop with the closest Clinton St stop with calculated walking minutes.
  - Added support for explicit custom stop overrides (`stops_override`) bypassing proximity calculations.

- **Dynamic Dashboard Layout Adaptation & Weather Wiring** (`server/weather.py`, `server/morning_view.py`, `server/evening_view.py`, `server/render_dashboard.py`):
  - Connected `WeatherTracker` coordinates and location naming directly to active `LocationConfig`.
  - Added dynamic header badges, route titles, and subheadings across morning and evening dashboard views.
  - Adapted `morning_view.py` layout to automatically expand bus departures into high-visibility hero cards when Citi Bike is absent or micro-mobility is disabled, eliminating empty grids.

- **End-to-End Real-Testing Verification Pipeline** (`.agents/skills/real-testing/`):
  - Integrated `real-testing` behavioral verification methodology exercising live daemon HTTP endpoints (`/api/location`, `/dashboard.png`), varied input matrices, failure injection, and independent system invariants.

### Fixed

- **Citi Bike Empty Station List Fallback Bug** (`server/citibike.py`):
  - Fixed falsy evaluation bug where empty station list `[]` incorrectly triggered `stations or DEFAULT_STATIONS`, ensuring out-of-coverage or disabled micro-mobility cleanly returns zero stations.

- **Location Config Atomic Write Race Condition** (`server/location.py`):
  - Enforced POSIX atomic rename semantics and mutex locking during configuration persistence to prevent partial writes during concurrent requests.

---

## [1.39.5] - 2026-10-11

### Changed

- **Weather Dashboard Dead Space Elimination & Responsive Scaling** (`server/dashboard_dsl.py`, `server/dashboards.py`, `config/dashboards/weather.json`):
  - **Eliminated Dead Space on Native Kindle Paperwhite (800×600 / 1648×1236)**: Synchronized `config/dashboards/weather.json` and `_builtin_weather_spec` with exact fixed heights on header (`62px`) and button bar (`42px`), allocating proportional flex height (`1.7` : `1.0`) between the hero/radar row and the extended forecast strip.
  - **3-Column Telemetry Grid on Weather Hero**: On tall displays (`rect.h >= 240`), upgraded `WeatherHeroWidget` with larger vector iconography (`84px`), larger temperature typography (`72pt`), a horizontal dividing rule, and a dedicated 3-column telemetry grid (`FEELS LIKE`, `HUMIDITY`, `WIND SPEED`) with vertical dividers and daily temperature range context.
  - **Visual Precipitation Gauge on Radar Card**: Enhanced `MetricCardWidget` on tall screens with a proportional e-ink progress gauge (`0%`, `50%`, `100%` scale), larger umbrella glyph (`64px`), 56pt percentage readout, likelihood status description (`Precipitation highly likely`, `Scattered showers possible`, `Dry commute expected`), and horizontally aligned divider rule.
  - **Extended Forecast Breathing Room**: Converted `WeatherForecastWidget` to flex height, allowing the extended forecast strip to expand comfortably (`173px` on PW5 vs `128px` on 480p) with 56px weather icons, 16pt bold temperatures, legible condition text, and dynamic N-day banner headers.
  - **Cross-Platform Tofu Elimination**: Replaced Unicode emoji glyphs in the commute advisory banner with crisp vector/standard geometric glyphs (`▲`, `●`) to guarantee clean, sharp rendering without missing glyph boxes on embedded Linux and e-ink displays.

---

## [1.39.4] - 2026-10-11

### Added

- **Polyglot Runtime & Toolchain Management with mise** (`.mise.toml`): Added configuration pinning Go 1.26, Python 3.11, `golangci-lint`, `shellcheck`, and `hadolint`, with automatic `PYTHONPATH="server"` environment injection.
- **Cross-Platform Launcher Test Support** (`tests/test_launcher.sh`): Made integration tests portable across macOS and Linux by gracefully skipping Linux ELF-only binary executions on non-Linux hosts while remaining 100% enforced in Linux CI.

### Changed

- **Clean-Clone Docker Compose Experience** (`docker-compose.yml`): Defaulted `ALLOW_UNSIGNED_OTA` to `1` and fallback `ota_signing_key` file to `/dev/null` for local development so `docker compose up -d` works immediately on fresh checkouts without requiring host keygen.
- **Documentation & Link Hygiene** (`docs/development.md`, `docs/hardware_kindle.md`, `README.md`):
  - Fixed hardcoded machine paths (`file:///home/mike10010100/...`) into clean relative links.
  - Documented `mise` quick-start instructions in `docs/development.md`.
  - Synchronized `README.md` bottom button bar diagram and touch controls table with the actual 4-button layout (`BUSES`, `CITI BIKE`, `WEATHER`, `↻ REFRESH`) and `(☼)` brightness toggle.
  - Clarified Kindle binary compilation requirements when running under Option B (Local Python server).
- **Modernized Python Tooling Target** (`pyproject.toml`): Updated Mypy target to Python 3.11 to match runtime and eliminate deprecation warnings.
- **Expanded Environment Template** (`.env.example`): Added comprehensive documentation for server port, timezone, control tokens, client modes, schedule configuration, and signing parameters.

---

## [1.39.3] - 2026-10-11

### Changed

- **Desktop Web Dashboard Full-Resolution Kindle Screen by Default** (`server/server.py`):
  - Upgraded the desktop web dashboard view (`GET /` and `GET /index.html`) to default to the native Kindle Paperwhite 5 high-DPI display resolution (1648×1236, `scale=2.06`, `rotate=0`, unrotated landscape) rather than the compact 800×480 screen.
  - Added responsive CSS scaling (`max-height: 82vh`, `max-width: 95vw`, `object-fit: contain`) so the 1648×1236 dashboard comfortably fits laptop and desktop viewports without excessive vertical scrolling while retaining 300 PPI clarity.
  - Added a **Resolution** switcher (`Kindle PW5 Native (1648x1236)` vs `Standard (800x480)`) and direct image links for both native landscape and hardware-rotated portrait buffers.
  - Propagated `screen`, `present`, and `mock` query parameters across the View Mode switcher links (`Auto`, `Morning`, `Evening`, `Weather`, etc.).
  - Preserved browser preview fleet isolation: browser previews fetching full-resolution Kindle images without telemetry do not register dummy devices in the fleet registry.

---

## [1.39.2] - 2026-10-11

### Added

- **Vector Weather Iconography Engine** (`server/weather_icons.py`): Built a dedicated, scalable vector meteorological icon rendering library for e-ink dashboards. Generates crisp, high-contrast black-and-white vector glyphs for all WMO weather interpretation codes (`SUN`, `CLEAR`, `MOSTLY_SUN`, `PARTLY_CLOUD`, `CLOUDY`, `OVERCAST`, `DRIZZLE`, `LIGHT_RAIN`, `RAIN`, `HEAVY_RAIN`, `SHOWERS`, `THUNDER`, `THUNDERSTORM`, `SNOW`, `LIGHT_SNOW`, `HEAVY_SNOW`, `FREEZE_RAIN`, `FOG`, `WIND`, `UMBRELLA`, `PRECIPITATION`).
- **ScaledDraw Vector Curves** (`server/canvas.py`): Added `arc()`, `pieslice()`, and `chord()` proxy methods to `ScaledDraw` to support curved vector weather iconography and high-DPI scaling across native panel resolutions.

### Changed

- **Weather Dashboard Visual Parity & Layout Overhaul** (`server/dashboard_dsl.py`, `server/dashboards.py`): Redesigned the built-in weather dashboard to achieve visual parity with the Morning and Evening transit views:
  - **Header Alignment & Separator Rule**: Enforced 20px page margins, adaptive title sizing, and the iconic 2px black horizontal header divider line (`y = 62`).
  - **Card Pill Banners & 2px Borders**: Upgraded all weather cards (`WeatherHeroWidget`, `MetricCardWidget`, `WeatherForecastWidget`) to use standard 2px black borders (`radius=10`) with `#f2f2f2` pill headers and dividing rules.
  - **Hero Condition & Commute Advisory**: Added prominent 72x72 vector condition iconography, bold temperature typography, and a bottom commute advisory banner (`FAVORABLE COMMUTE CONDITIONS`, `RAIN EXPECTED`, `BREEZY`, `CHILLY`).
  - **Precipitation Card Iconography & Status**: Added 52x52 umbrella/droplet iconography and dynamic status pills (`DRY CONDITIONS`, `CHANCE OF RAIN`, `RAIN EXPECTED`).
  - **4-Day Forecast Strip**: Styled the 4-day outlook to match the bottom bus/citibike transit strips, featuring a `#f4f4f4` section banner, vertical column dividers, per-day vector weather icons, temperatures, and rain probabilities.

---

## [1.39.1] - 2026-10-11

### Changed

- **Top-Right Header Brightness Toggle** (`server/canvas.py`, `server/morning_view.py`, `server/evening_view.py`, `server/dashboard_dsl.py`): Moved frontlight brightness toggle to the top-right header, positioned immediately to the left of the time and date in a compact button with crisp sun-like iconography (central disc and 8 radial rays scaled natively via `ScaledDraw.ellipse`). Supported across morning, evening, and modular DSL dashboards with `show_brightness` toggle.
- **Bottom Bar Weather Dashboard Button** (`server/canvas.py`, `server/dashboard_dsl.py`, `client-go/gesture.go`, `client-go/input.go`): Replaced the bottom button bar's brightness button with a dedicated `WEATHER` view button (`[ BUSES ] [ CITI BIKE ] [ WEATHER ] [ ↻ REFRESH ]`). Active view is highlighted with inverted fill when displaying the weather dashboard.
- **Kindle Gesture Routing for Weather and Brightness** (`client-go/gesture.go`, `client-go/input.go`): Added `OnWeatherTap` to switch to `weather` view upon bottom bar tap, and `OnBrightnessTap` (with `OnLightTap` compatibility) to trigger frontlight cycling upon tapping the top-right brightness button zone.

---

## [1.39.0] - 2026-10-11

### Added

- **Modular Dashboard Architecture & Declarative Layout DSL** (`server/dashboard_dsl.py`, `server/dashboards.py`): Built a flexbox-inspired declarative layout engine (`VStack`, `HStack`, `Box`, `WidgetNode`) supporting universal widgets (`HeaderWidget`, `MetricCardWidget`, `EntityListWidget`, `TextNoticeWidget`, `ButtonBarWidget`) and specialized transit/weather widgets (`BusHeroWidget`, `BusBarWidget`, `CitiBikeHeroWidget`, `CitiBikeBarWidget`, `WeatherHeroWidget`, `WeatherForecastWidget`).
- **Open-Meteo Weather Telemetry Engine** (`server/weather.py`): Integrated Open-Meteo public API telemetry for Hoboken, NJ (zero API keys required) providing live temperature, "feels like", conditions, WMO weather interpretation codes, humidity, precipitation probability, and 4-day daily forecasts with TTL caching and resilient offline fallback.
- **Pluggable Data Sources Engine** (`server/data_sources.py`): Unified data abstraction across `SystemDataSource`, `NJTransitDataSource`, `CitiBikeDataSource`, `WeatherDataSource`, `StaticDataSource`, and `HttpJsonDataSource` (enabling arbitrary external REST/JSON endpoints such as Home Assistant, IoT sensors, and webhooks with `${ENV_VAR}` expansion and JSONPath/dot-path extraction).
- **Dashboard REST & Streaming Endpoints** (`server/server.py`):
  - `GET /dashboards`: Lists all registered built-in and user-defined dashboards.
  - `GET /dashboards/<id>`: Returns specification JSON for a dashboard.
  - `GET /dashboards/<id>.png`: Directly renders and streams PNG image for any dashboard with Kindle PW5 rotation, high-DPI scaling, and conditional ETag 304 caching.
  - `GET /dashboards/<id>/data`: Returns live or mock telemetry JSON payload for a dashboard view.
  - `POST /dashboards/<id>`: Authenticated control endpoint (`X-Tracker-Token`) to dynamically create and persist custom dashboard layouts in `config/dashboards/<id>.json`.
- **Pre-Configured Modular Presets** (`config/dashboards/`): Included out-of-the-box specifications for `weather.json` (Hoboken weather hero and multi-day forecast), `bus_focus.json` (Route 126 departures with stop status), and `citibike_focus.json` (Citi Bike neighborhood docks).
- **Multi-View Schedule State Machine Integration** (`server/state_machine.py`, `server/schedule.py`): Extended schedule phases and windows to support `view`, `views` (tuple of allowed view modes for sequential touch cycling), and `interaction_view` (view displayed on power button wake or screen touch). Shipped in `X-Tracker-Policy` via `views=...`.
- **Kindle Touch Multi-View Cycling** (`client-go/main.go`, `client-go/interaction.go`): Kindle client strictly parses `views=` in `X-Tracker-Policy` and cycles sequentially through all assigned views on touch interaction, with seamless 2-way fallback to `morning`/`evening` when unconfigured.

### Changed

- **Web Dashboard View Switcher** (`server/server.py`): Dynamically lists all registered dashboard views in the web UI header instead of hardcoded 3 links, enabling direct preview of weather, transit focus, and custom user views.

---

## [1.38.1] - 2026-10-10

### Documentation

- **Documentation Rectification Sweep**: Performed an end-to-end rectification sweep across `README.md` and all guides in `docs/` (`README.md`, `architecture.md`, `api.md`, `hardware_kindle.md`, `security.md`, `development.md`).
- **New User Onboarding & Progressive Disclosure**: Restructured root `README.md` with an instant <2-minute Quick Start, visual dashboard preview layout, simplified Kindle setup steps, and progressive disclosure moving deep kernel/cryptographic internals into dedicated topic guides.
- **Documentation Hub**: Transformed `docs/README.md` into an onboarding navigation hub organized by user persona (new users, Kindle deployers, operators/sysadmins, security auditors, and developers) with a terminology glossary and troubleshooting FAQ.
- **Architecture & Client Alignment**: Synchronized `docs/architecture.md` with current codebase changes, documenting hidden dotfile `.tracker_client_id.txt` storage, web dashboard schedule editor and persistence fallback (`ConfigStore`), and updated Go client subsystem responsibilities.
- **API Reference & Example Modernization**: Updated `docs/api.md` with current version tags (`1.38.0`/`1.38.1`), documented all control actions for `POST /action` and execution modes for `POST /mode`, and provided concrete `curl` invocation examples with `X-Tracker-Token`.
- **Security & Dual-Format Signing**: Updated `docs/security.md` to document server dual-format response signing (`transit-tracker-resp-v2` and legacy `transit-tracker-resp-v1`) for backward compatibility, accompanied by plain-English explanations of constant-time side-channel defenses.
- **Hardware & Troubleshooting Guidance**: Enhanced `docs/hardware_kindle.md` with a step-by-step installation walkthrough, tactile button table, and a dedicated troubleshooting section for offline discovery and e-ink conditional refresh behaviors.
- **Developer Guide Metrics**: Aligned `docs/development.md` with current test suite counts (414 Python unit tests, 10-tier launcher tests) and verified Mermaid diagram compliance across all documentation files.

---

## [1.38.0] - 2026-10-10

### Added

- **Web Dashboard State Machine Schedule Management (`GET /`)**: Added an interactive Schedule Management section to the desktop webpage dashboard. Displays active phase, target cadence, commute lighting, schedule source, upcoming 24h transitions timeline, and an active window rules table.
- **Quick Phase & Fast-Poll Override**: Introduced dashboard controls to temporarily override the active phase (`peak`, `offpeak`, `overnight`, etc.) or return to scheduled operation (`auto`), alongside a 60s fast-poll toggle, authenticated via `X-Tracker-Token`.
- **In-Browser Schedule JSON Editor**: Integrated an editable, syntax-checked schedule configuration editor with server-side schema validation, save & apply, reload from server, and reset-to-defaults capabilities.
- **Schedule Mutation API (`POST /schedule`)**: Added authenticated control endpoint for setting runtime overrides, clearing overrides, resetting to defaults, and atomically saving new schedule configurations.
- **Resilient Config Persistence with Read-Only Fallback**: `ConfigStore.save_config` atomically persists schedule changes to `SCHEDULE_CONFIG`, with automatic fallback to `CACHE_DIR/schedule.json` when running in read-only container environments. Updated `docker-compose.yml` to mount `./config` read-write.

---

## [1.37.1] - 2026-10-10

### Fixed

- **Response Signing Backward Compatibility (`transit-tracker-resp-v1` & `v2`)**: Added server-side protocol negotiation and dual signature support in `server/identity.py` and `server/server.py`. Older deployed clients (such as `v1.35.x`) that only know `transit-tracker-resp-v1` (12 signed headers) are authenticated with `v1` signatures rather than rejected, allowing them to render dashboards and receive OTA updates seamlessly.
- **Client Dual Format Verification**: Updated `client-go/internal/otasig/otasig.go` to verify against `transit-tracker-resp-v2` first, gracefully falling back to `transit-tracker-resp-v1` for backward compatibility.
- **Kindle Library File Hiding & Migration**: Migrated Kindle client ID storage in `client-go/client_id.go` to `/mnt/us/documents/.tracker_client_id.txt` (hidden dotfile) so the Kindle ebook indexer no longer indexes the UUID as a document book on the Home/Library screen. Automatically migrates and removes legacy unhidden `/mnt/us/documents/tracker_client_id.txt` on startup.

---

## [1.37.0] - 2026-10-10

### Added

- **Client Interaction State Machine** (`client-go/interaction.go`): Formalized client-side interaction modes into an event-driven overlay state machine (`idle -> session -> hold`). Pure transition function with complete test matrix and 100% statement coverage.
- **Unified Response Format `transit-tracker-resp-v2` Client Verification**: Client verifies response signatures under `transit-tracker-resp-v2`, authenticating all response headers including `X-Tracker-Policy` for end-to-end cryptographic integrity.
- **Strict Policy Parsing & Clamping**: `parsePolicy` decodes `X-Tracker-Policy` with fail-safe bounds clamping on session timeout, fast poll hold, manual hold, and frontlight intensity/warmth. Covered by continuous native Go fuzzing (`FuzzParsePolicy`).
- **Phase-Boundary Clamped RTC Wakes**: In sleep mode (`runSleepLoop`), the hardware RTC wakealarm is clamped to `min(interval, until - now)` based on the active policy's phase transition deadline, ensuring the device wakes promptly when a phase transitions (e.g. morning peak) without oversleeping.
- **Policy-Governed Suspend**: Device suspend-to-RAM in sleep mode is explicitly gated by the server's policy (`suspend=0` stays awake on wall clock).

### Changed

- Refactored scattered interaction flags (`interacting`, `lastDataInteraction`, `manualLightTime`, `manualViewTime`) into the centralized interaction overlay.
- Removed hardcoded commute hours fallback in `client-go/schedule.go` in favor of last-known policy state and exponential backoff retry.
- Session auto-lighting and hold suppression directly integrate with overlay state and policy tunables.

---

## [1.36.0] - 2026-10-10

### Added

- **Configurable Schedule State Machine** (`server/state_machine.py`): the peak/off-peak/overnight schedule is now a declarative state machine. Named phases set the poll interval, presentation, status-strip text (with an `{until}` placeholder), frontlight, realtime feeds and suspend permission. Ordered, day-of-week-aware windows select the phase (first match wins; windows that wrap past midnight belong to the day they start on). Windows can also set the `auto` view.
- **`schedule.json` Configuration**: loaded from `$SCHEDULE_CONFIG` (default `/app/config/schedule.json`) and deep-merged onto the built-in defaults, so only changed keys are needed. It is hot-reloaded when its mtime changes. Validation is strict and fail-safe: an invalid file is rejected as a whole and the last good config stays active. Includes `config/schedule.example.json`.
- **`GET /schedule`** (requires `X-Tracker-Token`): config source, any load error, the current phase and its end, the next 24 h of transitions, and the effective config.
- **Response Format `transit-tracker-resp-v2` and `X-Tracker-Policy`**: responses include a cryptographically signed `X-Tracker-Policy` header carrying the phase, next transition timestamp (`until`), suspend permission, and interaction-overlay timeouts. Shared response test vector updated.
- **`FORCE_PHASE`** testing override to pin a phase.
- Control panel shows the current phase and when it ends.

### Changed

- `server/schedule.py` is now a backward-compatible facade over the state machine. Presentation, poll interval, lighting, status note and realtime gating for a request all come from one resolved state. The `sys.modules["server"]` monkeypatch hooks and the module-level `FORCE_FAST_POLL` / `OVERNIGHT_*` constants are removed.
- `docker-compose.yml` passes the legacy schedule env vars through only when they are set. Previously their hardcoded defaults would have overridden `schedule.json`. The compose file also mounts `./config` read-only.
- The legacy env vars (`PEAK_*`, `OVERNIGHT_*`, `OFFPEAK_INTERVAL`, `OVERNIGHT_INTERVAL`) still work and take precedence over the file. A property test checks them against the historical logic.

---

## [1.35.13] - 2026-10-10

### Fixed

- **Hermetic Multi-Device Web Interface Unit Test**: Fixed a time-of-day flake in `tests/test_server_http.py` (`test_fleet_overview_multi_device_rendering`) where devices seen 1 hour ago were classified as online during overnight hours (22:00–06:00 UTC) due to the dynamic 3600s deep-eco poll interval (2.5x cutoff = 9000s). Devices intended to be offline are now set to 24 hours in the past, ensuring test hermeticity across all timezones and times of day.
- **GTFS Index Rebuild Thread Cleanup in Tests**: In `tests/test_gtfs_bus.py` (`test_ensure_index_branches`), explicitly join the background rebuild thread before temporary directory context cleanup to eliminate directory deletion race conditions.

## [1.35.12] - 2026-10-10

### Changed

- **Architecture Overview Diagram Layout**: Redesigned the Mermaid architecture diagram in `README.md` into a vertically aligned 3-tier structure (External Transit Telemetry -> Host Python Server -> Kindle Paperwhite 5). Eliminates side-by-side subgraph crowding, crooked edges, and overlapping labels for a clean, readable presentation.

---

## [1.35.11] - 2026-10-10

### Added

- **Automated Mermaid Diagram Validation**: Added standalone validator `scripts/check_mermaid.py` and unit test suite `tests/test_docs_mermaid.py` ensuring all Markdown documentation diagrams (`README.md`, `docs/`) conform to Mermaid syntax rules (preventing unquoted delimiters in edge labels, unquoted nested delimiters in node labels, unclosed subgraphs, and mismatched blocks).
- **Mermaid Makefile & CI Quality Gates**: Added `make check-mermaid` target, integrated into `make lint`, and added automated validation step in `.github/workflows/ci.yml`.

### Fixed

- **README Architecture Overview Diagram**: Wrapped edge labels containing parentheses and special characters (`(Signed Binary & Manifest)`) in double quotes, fixing GitHub rich render parser error (`got 'PS'`).
- **Cross-Platform Test Font & Stress Resilience**: Updated font fallback paths in `tests/test_render_dashboard.py` and connection retry backlog handling in `tests/test_challenger_m2_harness.py` for macOS compatibility.

---

## [1.35.10] - 2026-10-10

### Added

- **Client Version & Firmware Telemetry**: Go client now attaches `X-Tracker-Client-Version: <Version>` and `X-Tracker-Firmware: <ReadFirmwareVersion>` headers across all polls, logs, diagnostics, and OTA requests.
- **Diagnostics Version Ingestion Fallback**: Server now extracts client and Kindle OS firmware versions from diagnostic uploads (`/diag`) even when request headers are omitted.

### Fixed

- **Fleet Overview Device Isolation**: Excluded web browser image previews (`/dashboard.png` with no Kindle headers or client parameters) from auto-registering in the device registry as `default`, preventing browser traffic from polluting the fleet overview.
- **Kindle OS Firmware Detection**: Added cached firmware version extraction in `client-go` parsing `/etc/prettyversion.txt` and `/etc/version`, stripping build metadata hashes like `(~~otaVersion~~)`.

## [1.35.9] - 2026-10-10

### Added

- **Go Client Native Fuzzing (`testing.F`)**: Implemented zero-dependency native Go fuzz test suites covering Linux evdev input event decoding (`FuzzParseInputEvents`) and cryptographic OTA signature/manifest/cert/semver validation (`FuzzVerifyManifest`, `FuzzVerifyCert`, `FuzzParseSemver`, `FuzzVerifyResponse`). Added `make fuzz` target and CI smoke test stage.
- **Python Property-Based Testing (`hypothesis`)**: Added randomized property-based test harness (`tests/test_properties.py`) validating dashboard rendering layout invariants, schedule/commute lighting bounds, and nonce/header deterministic protocol envelopes.
- **Targeted Mutation Testing (`mutmut`)**: Integrated scoped mutation testing for the server security and identity layer (`server/identity.py`), achieving high test kill rates with zero mutant survival in nonce validation. Added `make mutate-py` target and CI quality gate.

### Fixed

- **Defensive Evdev Buffer Bounds**: Clamped length bounds in `client-go/events.go` to prevent out-of-bounds slice indexing on malformed or truncated input buffers.
- **Resilient View Field Extraction**: Handled missing `walk_min`, `classic`, `ebikes`, and `docks` station keys gracefully in `server/morning_view.py` and `server/evening_view.py`.
- **CRLF Injection Prevention**: Enforced strict CR and LF rejection in `build_response_message` in `server/identity.py` to match Go client verification and spec §3 requirements.

## [1.35.8] - 2026-10-10

### Changed

- **CI Action Upgrades**: Upgraded `actions/setup-go` to `@b7ad1dad31e06c5925ef5d2fc7ad053ef454303e` (v7.0.0) and `hadolint/hadolint-action` to `@06be81baf89a55ffd0e24b8f04a4185738dd3387` (v3.5.0) via grouped Dependabot update.

## [1.35.7] - 2026-10-10

### Changed

- **CI Workflow Modernization**: Upgraded `actions/checkout` to `@3d3c42e5aac5ba805825da76410c181273ba90b1` (v7.0.1) and `actions/setup-python` to `@5fda3b95a4ea91299a34e894583c3862153e4b97` (v7.0.0), resolving Node.js 20 deprecation warnings on GitHub Actions runners while preserving commit SHA cryptographic pinning.
- **Dependabot Batching & Strategy**: Added update groups (`github-actions`, `go-dependencies`, `python-dependencies`) and `versioning-strategy: increase-if-necessary` to `.github/dependabot.yml` to prevent automated PR spam and eliminate conflicting multi-PR dependency races.

## [1.35.6] - 2026-10-10

### Security

- **Launcher Integrity Verification (SEC-01 / ADV-01)**: Mandated SHA-256 digest validation against `tracker-arm.manifest` before binary execution in `TransitTracker.sh`, rejecting unverified or missing manifests.
- **Control Plane Authentication (SEC-02 / H1)**: Enforced `X-Tracker-Token` authorization check on `GET /devices` endpoint, eliminating unauthenticated fleet telemetry exposure.
- **Dependency Cleansing & Lockfile Purge (SEC-03 / H2)**: Removed unused and vulnerable `requirements.lock` from the repository root.
- **Dependency Vulnerability Audits & govulncheck (SEC-04 / H3)**: Updated Python dependencies to patched minimums, integrated `govulncheck` in Go CI pipeline and `Makefile`, and hardened audit gates.
- **Bounded Registry Memory & Log Storage (SEC-05 / M1 / ADV-03)**: Capped device registry capacity to `MAX_REGISTERED_DEVICES` (64) with oldest-offline eviction, and capped per-device log and diagnostic files with automatic tail-rotation.
- **HTTP Smuggling & Connection Desync Protection (SEC-06 / M2)**: Set explicit `Connection: close` and `close_connection = True` on 4xx/403 errors and body truncation conditions in `server.py`.
- **Default Production BUSDV2 Endpoint (SEC-07 / M3)**: Changed `DEFAULT_BASE_URL` from `testpcsdata.njtransit.com` to production `https://pcsdata.njtransit.com` to prevent credential exposure to test environments.
- **Secure File Permissions (SEC-09 / M5)**: Enforced `chmod 600` for `.env` files and updated setup documentation.
- **Strict Content Security Policy & Security Headers (SEC-12 / L5 / ADV-05)**: Added `frame-ancestors 'none'`, `object-src 'none'`, and `base-uri 'none'` to CSP; enforced `X-Frame-Options: DENY` and `X-Content-Type-Options: nosniff`.
- **Cache Thread Safety (SEC-12 / L1)**: Synchronized `_data_cache["time"]` access under `_data_lock` when constructing render cache keys.

### Added

- **Fleet Maintenance Actions (SEC-11 / ADV-04)**: Implemented `restart`, `reboot`, `update`, and `clear_backup` maintenance actions in Kindle Go client `deviceActions`.

### Changed

- **Non-Blocking GTFS Cold-Start (SEC-10 / M6)**: Updated `ensure_index(wait=False)` to asynchronously trigger background rebuilds rather than blocking incoming HTTP threads on cold start.
- **Commute Lighting on HTTP 304 (SEC-12 / L3)**: Refactored `processControlHeaders` in `client-go` to apply frontlight brightness, warmth, and control commands even when visual dashboard content is unchanged (HTTP 304).
- **API & Architectural Documentation Alignment (SEC-08 / M4)**: Reconciled `README.md` and `docs/api.md` with `/devices` JSON schema, authentication requirements, and available device actions.

## [1.35.5] - 2026-10-10

### Added

- **Unified Verification Pipeline**: Added automated verification scripts and gates across Go (93% statement coverage gate) and Python (92% branch coverage gate).
- **Consolidated Documentation**: Organized full technical documentation architecture under `docs/` (`architecture.md`, `security.md`, `api.md`, `hardware_kindle.md`, `development.md`).
- **Comprehensive Quality Tooling**: Enforced `gofmt`, `go vet`, `golangci-lint`, `mypy`, `ruff`, `shellcheck`, and `hadolint` across all codebases.
- **Armv7 Signed Release Verification**: Cryptographic Ed25519 signing validation pipeline for OTA manifests and server identity certificates.

### Changed

- **CI Workflow Modernization**: Upgraded GitHub Actions verification suite to Go 1.26 toolchain and hardened container smoke tests.
- **Docker Non-Root Hardening**: Runtime execution under unprivileged `tracker` system user and strict format compatibility in `docker top` inspections.
- **Gesture and Power Management Cleanup**: Cleaned up gesture detector callbacks, uptime parsers, and powerd suspend helpers for zero linter warnings.
