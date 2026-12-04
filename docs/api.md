# HTTP API & Protocol Reference

This document specifies all HTTP endpoints exposed by the **FolioCast Server** (`server/server.py`).

> [!NOTE]
> Wire-level header names (`X-Tracker-*`, `X-Kindle-*`) and cryptographic format strings (`transit-tracker-*-v*`) are intentionally preserved for zero-downtime backward compatibility with deployed Kindle clients.

---

## 1. Client Telemetry & Rendering Endpoints

### 1.1 `GET /dashboard.png` (alias `GET /bus.png`)
Renders and delivers the dashboard PNG image tailored to the requesting display or browser. Supports `HEAD` requests.

#### Query Parameters
| Parameter | Type | Default | Description |
|---|---|---|---|
| `kindle` | `string` | *(omitted)* | When omitted, renders standard `800×480` browser PNG. When set (e.g. `kindle=pw5`), renders at native Kindle landscape resolution (`1648×1236` default, scaled natively via `ScaledDraw`) and applies `rotate`. |
| `w`, `h` | `int` | `1648`, `1236` | Explicit Kindle landscape panel dimensions (used when `kindle` is set; sanitized by `sanitize_kindle_panel`). |
| `rotate` | `int` | `90` | Image rotation in degrees when `kindle` is set: `0`, `90`, `180`, `270`. Pass `rotate=0` for upright landscape browser preview. |
| `view` | `string` | `"auto"` | View selection: `auto`, built-ins (`morning`, `evening`, `weather`), aliases (`bus_focus`/`buses`/`bus`/`pm` → `evening`; `citibike_focus`/`bikes`/`citi`/`am` → `morning`), or any registered custom dashboard ID. |
| `mock` | `flag` | *(omitted)* | Any presence (`?mock=1`) renders synthetic mock transit, Citi Bike, and weather data without poisoning live caches. |
| `present` | `string` | `""` | Set `present=interactive` to force interactive rendering during a Kindle power-button session (suppressing non-interactive status strip). |
| `batt` / `battery` | `int` | *(omitted)* | Battery percentage (`0`–`100`), fallback to `X-Kindle-Battery` header. |
| `charging` | `bool` | *(omitted)* | Charging state (`1`/`true`/`yes`), fallback to `X-Kindle-Charging` header. |
| `client_id` / `id` | `string` | `"default"` | Optional query fallback for `X-Tracker-Client-ID`. |

#### Request Headers
| Header | Example | Description |
|---|---|---|
| `If-None-Match` | `"d41d8cd98f00b204"` | ETag from previous poll for conditional `304 Not Modified` caching. |
| `X-Tracker-Client-ID` | `G001LG0123456789` | Unique Kindle hardware serial or persistent UUID (auto-registers device in fleet). |
| `X-Tracker-Client-Version` | `1.42.11` | Running Go client SemVer (used for telemetry and v1/v2 response-signing negotiation). |
| `X-Tracker-Firmware` | `Kindle 5.16.2.1` | Kindle OS firmware version read from `/etc/prettyversion.txt` or `/etc/version`. |
| `X-Kindle-Battery` | `87` | Battery percentage (`0`–`100`) reported via Kindle `lipc` or sysfs. |
| `X-Kindle-Charging` | `1` | Charging status (`1` = charging, `0` = battery). |
| `X-Tracker-Mode` | `sleep-suspend` | Current client execution mode (`resident`, `sleep`, `sleep-suspend`, `oneshot`). |
| `X-Tracker-View` | `morning` | Explicit client view mode requested by button tap (fallback when `view` query param is omitted). |
| `X-Tracker-Nonce` | `a1b2c3d4...` | 32-character lowercase hex cryptographic challenge (16 random bytes) for response signing. |
| `X-Tracker-Resp-Format` | `transit-tracker-resp-v2` | Optional explicit response signing format (`transit-tracker-resp-v1` or `transit-tracker-resp-v2`). |

#### Response Headers
| Header | Description |
|---|---|
| `ETag` | Quoted 16-character SHA-256 hex prefix of the rendered PNG bytes. |
| `X-Kindle-Poll-Interval` | Recommended interval in seconds until next poll (e.g. `60`, `600`, `3600`). |
| `X-Kindle-Brightness` | Recommended frontlight intensity (`0`–`24`, returned on `200 OK`). |
| `X-Kindle-Warmth` | Recommended frontlight amber warmth (`0`–`24`, returned on `200 OK`). |
| `X-Tracker-Presentation` | Active presentation state: `interactive`, `idle`, or `dormant`. |
| `X-Tracker-Policy` | Signed schedule & interaction policy as `;`-separated `key=value` pairs: `v`, `phase`, optional `until` (epoch seconds), `suspend` (`0`/`1`), `session`, `fast`, `hold` (seconds), `sl` (`brightness,warmth`), and optional `views` (comma-separated view IDs). |
| `X-Tracker-Server` | Advertised server base URL (`http://<local_ip>:<port>`). |
| `X-Resolved-View` | Resolved view actually rendered (`morning`, `evening`, `weather`, or custom ID). |
| `X-Tracker-View` | Requested view parameter (`auto` or explicit view ID). |
| `X-Tracker-Version` | Signed OTA release version (omitted if no valid signed manifest matches the binary). |
| `X-Tracker-SHA256` | Lowercase hex SHA-256 digest of the signed OTA binary (omitted if unsigned). |
| `X-Tracker-Mode` | Sticky target run mode directive when different from the client's reported mode. |
| `X-Tracker-Action` | One-shot queued maintenance action popped for this client (`restart`, `reboot`, `update`, etc.). |
| `X-Tracker-Diag` | One-shot diagnostics dump request popped for this client (`1`, `quick`, or `full`). |
| `X-Tracker-Resp-Format` | Signing format used (`transit-tracker-resp-v2` or `transit-tracker-resp-v1`). |
| `X-Tracker-Cert` | Base64-encoded JSON server identity certificate (when valid nonce provided and signing active). |
| `X-Tracker-Auth` | Base64 Ed25519 signature over nonce, path, status, body SHA-256, and signed headers. |

#### Status Codes
- `200 OK`: New dashboard PNG rendered and returned (`image/png`).
- `304 Not Modified`: Rendered image matches `If-None-Match`; returns control/policy/OTA headers with `Content-Length: 0` so the Kindle skips e-ink refresh while still processing commands and updates.
- `205 Reset Content`: Server is paused (`POST /stop`); instructs the Kindle client to exit cleanly and restore Kindle Home (signed when a valid `X-Tracker-Nonce` is present).
- `400 Bad Request`: Invalid `rotate` value.

---

### 1.2 `POST /diag` and `GET /diag`
- **`POST /diag`**: Accepts plaintext diagnostics uploaded by a Kindle client (max body **64 KiB**; client caps uploads at 60,000 bytes). Requires `Content-Length`. Parses battery level, charging state, client version, and firmware version into the fleet registry, and writes `<CACHE_DIR>/devices/<client_id>/diagnostics.txt` (capped at 512 KiB). Returns `200 OK`.
- **`GET /diag`**: Retrieves the most recent sanitized diagnostics dump (`text/plain; charset=utf-8`, or `404` if none uploaded yet). **Requires `X-Tracker-Token`.** Supports query params `client_id` (or `id`) and optional `request=quick|full|1` to queue a new dump.

---

### 1.3 `POST /log`
Receives streaming UTF-8 runtime log lines from a Kindle client (max body **64 KiB**, requires `Content-Length`). Appends to the device's in-memory ring buffer (200 lines) and `<CACHE_DIR>/devices/<client_id>/client.log` (auto-trimmed at 512 KiB), and logs sanitized lines to server stdout. Returns `200 OK`.

---

## 2. Discovery & System Information

### 2.1 `GET /healthz` (alias `GET /health`)
Health check endpoint used by Docker healthchecks and launcher discovery probes.

#### Response (`200 OK`, `application/json`)
```json
{
  "status": "ok",
  "version": "1.42.11",
  "stopped": false
}
```

### 2.2 `GET /identity`
Returns FolioCast's service identifier and version for LAN discovery verification. When called with a valid 32-char lowercase hex `X-Tracker-Nonce` header and server signing is active, returns `X-Tracker-Resp-Format`, `X-Tracker-Cert` (base64 JSON certificate), and `X-Tracker-Auth` (Ed25519 response signature) in the response headers.

#### Response (`200 OK`, `application/json`)
```json
{
  "service": "foliocast",
  "version": "1.42.11"
}
```

---

## 3. OTA Firmware Distribution

### 3.1 `GET /foliocast-arm` (legacy alias `GET /tracker-arm`)
Delivers the cross-compiled static ARMv7 Go binary for Kindle Paperwhite (`application/octet-stream`).
- Supports `HEAD` requests and conditional `If-Modified-Since` (`304 Not Modified`).
- Returns headers `Last-Modified`, `X-Tracker-Version`, `X-Tracker-Server`, `X-Tracker-SHA256`, and `Cache-Control: no-cache`.
- Bytes and SHA-256 are loaded once per `(inode, mtime, size)` into memory to eliminate TOCTOU races.

### 3.2 `GET /foliocast-arm.manifest` (legacy alias `GET /tracker-arm.manifest`)
Returns the signed Ed25519 release manifest verbatim from disk (stored alongside the binary as `tracker-arm.manifest.json` / `foliocast-arm.manifest.json`), or `404` if unsigned or mismatched with the binary.

```json
{
  "format": "transit-tracker-ota-v1",
  "version": "1.42.11",
  "sha256": "0109ef3df247a368977e1d8fcb307788578ae3b7a7c2edd1b1642fc6f9fa5429",
  "size": 6750370,
  "signature": "<base64-ed25519-signature>"
}
```

---

## 4. Schedule State Machine Endpoints

Both schedule endpoints require authentication via the `X-Tracker-Token` header.

### 4.1 `GET /schedule`
Returns the active schedule state machine configuration, resolved current phase, upcoming 24-hour transitions, and active overrides.

#### Request
```bash
curl -H "X-Tracker-Token: $TRACKER_CONTROL_TOKEN" http://localhost:8000/schedule
```

#### Response (`200 OK`, `application/json`)
```json
{
  "source": "/app/config/schedule.json",
  "path": "/app/config/schedule.json",
  "error": null,
  "now": "2026-12-03T08:15:00",
  "current": {
    "phase": "peak",
    "presentation": "interactive",
    "status_note": "",
    "poll_interval": 60,
    "lighting": {"brightness": 8, "warmth": 12},
    "realtime": true,
    "suspend": false,
    "view": "morning",
    "views": [],
    "interaction_view": null,
    "until": "2026-12-03T09:30:00"
  },
  "transitions": [
    {"at": "2026-12-03T09:30:00", "phase": "offpeak"},
    {"at": "2026-12-03T16:30:00", "phase": "peak"},
    {"at": "2026-12-03T19:00:00", "phase": "offpeak"},
    {"at": "2026-12-03T22:00:00", "phase": "overnight"}
  ],
  "config": {
    "version": 1,
    "default_phase": "offpeak",
    "phases": {},
    "windows": [],
    "interaction": {
      "session_timeout": 90,
      "session_lighting": {"brightness": 8, "warmth": 12},
      "fast_poll_hold": 600,
      "hold": 2700
    }
  },
  "overrides": {
    "force_phase": null,
    "force_fast_poll": false
  }
}
```

### 4.2 `POST /schedule`
Mutates schedule configuration or runtime overrides (accepts JSON or `application/x-www-form-urlencoded`, max 64 KiB):

- **Set Phase / Fast-Poll Override**:
  ```bash
  curl -X POST -H "X-Tracker-Token: $TRACKER_CONTROL_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"action": "override", "force_phase": "peak", "force_fast_poll": true}' \
    http://localhost:8000/schedule
  ```
  *(Pass `force_phase` as `""`, `"auto"`, `"none"`, or `"clear"` to clear the phase override.)*

- **Clear All Overrides**:
  ```bash
  curl -X POST -H "X-Tracker-Token: $TRACKER_CONTROL_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"action": "clear_override"}' \
    http://localhost:8000/schedule
  ```

- **Save Configuration**:
  ```bash
  curl -X POST -H "X-Tracker-Token: $TRACKER_CONTROL_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"action": "save", "config": { ... }}' \
    http://localhost:8000/schedule
  ```
  *(Atomically persists to `config/schedule.json`, falling back to `<CACHE_DIR>/schedule.json` if read-only.)*

- **Reset to Built-In Defaults**:
  ```bash
  curl -X POST -H "X-Tracker-Token: $TRACKER_CONTROL_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"action": "reset"}' \
    http://localhost:8000/schedule
  ```

---

## 5. Location Configuration & Auto-Discovery API

### 5.1 `GET /api/location`
Retrieves the active location configuration and automatically resolved bus stops and Citi Bike stations (open read-only endpoint).

#### Response (`200 OK`, `application/json`)
```json
{
  "status": "ok",
  "location": {
    "latitude": 40.7371,
    "longitude": -74.0305,
    "location_name": "Hoboken City Hall",
    "name": "Hoboken City Hall",
    "address": "94 Washington St",
    "city": "Hoboken",
    "state": "NJ",
    "route": "126",
    "transit_route": "126",
    "transit_provider": "njtransit",
    "destination": "NYC PORT AUTHORITY",
    "citibike_enabled": true,
    "enable_micromobility": true,
    "max_walk_minutes": 15,
    "max_walk_distance_m": 1200,
    "citibike_max_stations": 6,
    "stops_override": null
  },
  "resolved_bus_stops": [
    {
      "id": "20508",
      "name": "Washington & 1st",
      "subtitle": "Stop #20508 • via Washington St",
      "walk_min": 0,
      "distance_m": 0,
      "line": "126",
      "direction": "inbound",
      "corridor": "washington",
      "lat": 40.7371,
      "lon": -74.0305
    },
    {
      "id": "20491",
      "name": "Clinton & 1st",
      "subtitle": "Stop #20491 • via Clinton Ave",
      "walk_min": 6,
      "distance_m": 518,
      "line": "126",
      "direction": "inbound",
      "corridor": "clinton",
      "lat": 40.7386,
      "lon": -74.0351
    }
  ],
  "resolved_citibike_stations": [
    {
      "id": "66dc048b-0aca-11e7-82f6-3863bb44ef7c",
      "name": "Hoboken Terminal",
      "full_name": "Hoboken Terminal - Hudson St & Hudson Pl",
      "walk_min": 1,
      "distance_m": 85
    }
  ]
}
```
*(The response also includes top-level convenience aliases `latitude`, `longitude`, `location_name`, `name`, `address`, `city`, `state`, `citibike_enabled`, `transit_route`, `transit_provider`, `stops`, and `citibike_stations`.)*

### 5.2 `POST /api/location`
Updates or resets location configuration at runtime. **Requires `X-Tracker-Token`.** Accepts JSON (nested under `"config"` or top-level keys) or `application/x-www-form-urlencoded` (max 64 KiB). Atomically persists to `config/location.json` (or `<CACHE_DIR>/location.json` fallback), invalidates transit/weather/render caches, re-resolves stops and Citi Bike docks, and returns the updated payload.

- **Update Location**:
  ```bash
  curl -X POST -H "X-Tracker-Token: $TRACKER_CONTROL_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{
      "config": {
        "latitude": 40.7371,
        "longitude": -74.0305,
        "location_name": "Hoboken City Hall",
        "address": "94 Washington St",
        "city": "Hoboken",
        "state": "NJ",
        "route": "126",
        "enable_micromobility": true,
        "max_walk_minutes": 15,
        "citibike_max_stations": 6
      }
    }' \
    http://localhost:8000/api/location
  ```

- **Reset to Hoboken City Hall Defaults**:
  ```bash
  curl -X POST -H "X-Tracker-Token: $TRACKER_CONTROL_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"action": "reset"}' \
    http://localhost:8000/api/location
  ```

---

## 6. Control Plane & Fleet Administration

All endpoints below require authentication with `X-Tracker-Token`.

### 6.1 `GET /devices`
Lists all registered devices sorted by `last_seen` descending.

#### Response (`200 OK`, `application/json`)
```json
{
  "devices": [
    {
      "client_id": "G001LG0123456789",
      "remote_ip": "192.168.1.142",
      "ip": "192.168.1.142",
      "last_seen": 1791653580.4,
      "battery": 87.0,
      "charging": true,
      "client_mode": "sleep-suspend",
      "client_version": "1.42.11",
      "firmware_version": "Kindle 5.16.2.1",
      "pending_action": "",
      "pending_diag": "",
      "target_mode": "",
      "recent_logs": [],
      "last_diagnostics_text": "",
      "last_diagnostics_time": 0.0,
      "is_online": true,
      "online": true,
      "status": "online"
    }
  ]
}
```

### 6.2 `POST /action` (also accepts authenticated `GET /action?do=...`)
Queues an allowlisted maintenance action for a specific client or `all`. All hyphenated actions also accept underscore variants.

#### Supported Actions (`action` or `do`)
- `restart`: Exits the Go client process cleanly after 500ms so supervisor/launcher restarts it.
- `reboot`: Reboots the Kindle OS via `reboot || shutdown -r now`.
- `update`: Removes `/tmp/tracker-arm` and `/tmp/tracker` and exits so the launcher re-bootstraps.
- `clear_backup`: Removes `/mnt/us/documents/tracker_backup` and `/tmp/tracker_backup*`.
- `disable-ads`: Disables Amazon Special Offers (`adunit.viewable=false` if `sqlite3` present, removes `/var/local/adunits` and `/mnt/us/.assets`).
- `stop-framework`: Stops Amazon UI framework (`lab126_gui` / `framework`).
- `start-framework`: Restarts `lab126_gui`.
- `framework-state`: Reports running Lab126/powerd processes, `/sys/power/wake_lock`, and `wakeup_count`.
- `sleep-test`: Read-only snapshot of wakelocks, framework processes, RTC alarm, and ads state.
- `rtc-suspend`: Runs a single 90-second RTC suspend/resume validation cycle (5m action timeout).
- `input-wake-probe`: Enumerates `/sys/class/input/event*` and ancestor `power/wakeup` attributes.
- `touch-wake-probe`: Inspects touch I2C device (`2-0024`), interrupts, debugfs `wakeup_sources`, and `dmesg`.
- `touch-wake-test`: Interactive suspend test with 300s RTC safety net and frontlight blink cue (7m timeout).

#### Example
```bash
curl -X POST -H "X-Tracker-Token: $TRACKER_CONTROL_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"action": "restart", "client_id": "all"}' \
  http://localhost:8000/action
```

### 6.3 `POST /mode` (also accepts authenticated `GET /mode?set=...`)
Sets the sticky target execution mode (`mode` or `set`) for `client_id` or `all`:
- `resident`: Runs continuously in memory; power button exits back to Kindle Home.
- `sleep`: Low-power loop using wall-clock sleeps (no kernel suspend).
- `sleep-suspend`: Deep low-power loop using RTC wakealarms and `/sys/power/state` suspend-to-RAM (Docker default via `TRACKER_DEFAULT_MODE`).
- `oneshot`: Renders once and exits without clearing the screen.

### 6.4 `POST /diag/request`
Queues a diagnostic dump request for `client_id` (or `all`). Accepts `level` (or `mode`): `1` / `quick` (passive device report) or `full` (includes active capability probe).

### 6.5 `POST /stop` and `POST /resume` (alias `POST /start`)
POST-only (`GET` returns `405 Method Not Allowed`). `POST /stop` causes `/dashboard.png` polls to return HTTP `205 Reset Content`, cleanly exiting Kindle clients back to Kindle Home; `POST /resume` re-enables normal serving.

---

## 7. Modular Dashboards & Layout Management Endpoints

### 7.1 `GET /dashboards`
Lists all registered dashboards (built-in presets `morning`, `evening`, `weather` plus any custom JSON dashboards loaded from `config/dashboards/`).

#### Response (`200 OK`, `application/json`)
```json
{
  "dashboards": [
    {
      "id": "morning",
      "title": "Morning (Citi Bike Hero)",
      "description": "Citi Bike dock hero with compact bus departure bar",
      "version": 1,
      "layout": {},
      "data_sources": {},
      "is_builtin": true
    },
    {
      "id": "weather",
      "title": "Hoboken Weather & Forecast",
      "description": "Current conditions, temperature hero, and upcoming 4-day forecast",
      "version": 1,
      "layout": { "type": "vstack", "children": [] },
      "data_sources": {},
      "is_builtin": true
    }
  ]
}
```

### 7.2 `GET /dashboards/<id>`
Retrieves the full specification JSON for dashboard `<id>` (supports aliases `bus_focus`/`buses` → `evening` and `citibike_focus`/`bikes` → `morning`).

### 7.3 `GET /dashboards/<id>.png`
Directly renders and streams the PNG image for dashboard `<id>`. Supports the same query parameters and conditional/signing headers as `GET /dashboard.png` (`kindle`, `w`, `h`, `rotate`, `mock`, `present`, `batt`/`battery`, `charging`, `client_id`/`id`).

```bash
curl -o weather.png "http://localhost:8000/dashboards/weather.png?kindle=pw5&rotate=0"
```

### 7.4 `GET /dashboards/<id>/data`
Returns live (or mock with `?mock=1`) telemetry for all standard feeds and any custom `data_sources` declared on dashboard `<id>`.

```json
{
  "id": "weather",
  "title": "Hoboken Weather & Forecast",
  "timestamp": 1791653800.0,
  "stops": {},
  "stop_status": {},
  "citibike": [],
  "weather": {
    "temp": 63,
    "apparent_temp": 62,
    "condition": "Partly cloudy",
    "humidity": 58,
    "wind_speed": 8,
    "precip_prob": 15,
    "forecast": []
  },
  "custom": {}
}
```

### 7.5 `POST /dashboards/<id>` (and `POST /dashboards`)
Creates or updates a custom dashboard layout. **Requires `X-Tracker-Token`** (see [Control Plane Authentication](security.md#5-control-plane-authentication--web-ui-hardening)). When posting to `POST /dashboards`, include `"id"` (matching `^[a-z0-9_-]{1,32}$`) in the JSON body.

#### Request Body
```json
{
  "title": "My Home Assistant Dashboard",
  "layout": {
    "type": "vstack",
    "children": [
      {
        "type": "header",
        "title": "HOME TELEMETRY"
      },
      {
        "type": "metric_card",
        "title": "LIVING ROOM TEMP",
        "source": "ha.state",
        "unit": "°F"
      }
    ]
  },
  "data_sources": {
    "ha": {
      "type": "http_json",
      "url": "http://homeassistant.local:8123/api/states/sensor.living_room_temperature",
      "headers": {
        "Authorization": "${HASS_AUTH_HEADER}"
      },
      "cache_ttl": 60
    }
  }
}
```
*(Note: `${ENV_VAR}` header substitution expands when the entire header value is `${ENV_VAR}`.)*

#### Responses
- `200 OK`: Dashboard validated, atomically persisted to `config/dashboards/<id>.json`, and registered.
- `400 Bad Request`: Schema or layout validation error (`DashboardError`).
- `403 Forbidden`: Invalid or missing `X-Tracker-Token`.
