**[← Home](../README.md)** · [Docs Hub](README.md) · [Architecture](architecture.md) · [Kindle Hardware](hardware_kindle.md) · **HTTP API** · [Security](security.md) · [Development](development.md)

---

# HTTP API & Protocol Reference

This document specifies all HTTP endpoints exposed by the **FolioCast v2 Server** (`server/server.py`). All protocol headers use `X-FolioCast-*` and all cryptographic signatures use `foliocast-*-v2`.

> [!NOTE]
> Read-only rendering and health endpoints are open on the LAN; every state-mutating or administrative endpoint requires `X-FolioCast-Token` over `POST` (or `DELETE /api/feeds/<id>` and `DELETE /dashboards/<id>`) with zero loopback bypass.

---

## 1. Client Telemetry & Rendering Endpoints

### 1.1 `GET /dashboard.png`
Renders and delivers the active dashboard PNG image tailored to the requesting Kindle display or web browser. Supports `HEAD` requests.

#### Query Parameters
| Parameter | Type | Default | Description |
|---|---|---|---|
| `kindle` | `string` | *(omitted)* | When omitted, renders standard `800×480` browser PNG. When set (e.g. `kindle=pw5`), renders at native Kindle landscape resolution (`1648×1236` default via `ScaledDraw`) and applies `rotate`. |
| `w`, `h` | `int` | `1648`, `1236` | Explicit Kindle landscape panel dimensions (used when `kindle` is set; supports up to `2600×2000`, including Kindle Scribe `2480×1860`). |
| `rotate` | `int` | `90` | Rotation in degrees when `kindle` is set (`0`, `90`, `180`, `270`). Pass `rotate=0` for upright landscape browser preview. |
| `view` | `string` | `"auto"` | View selection: `auto`, built-ins (`transit_bus`, `transit_rail`, `transit_path`, `micromobility`, `weather`), or any custom dashboard ID in `config/dashboards/`. |
| `mock` | `flag` | *(omitted)* | Any presence (`?mock=1`) renders synthetic mock observations without polluting live provider caches. |
| `present` | `string` | `""` | Set `present=interactive` during a Kindle power-button session to force interactive layout and `interaction_view`. |
| `batt` / `battery` | `int` | *(omitted)* | Battery percentage (`0`–`100`), fallback to `X-FolioCast-Battery`. |
| `charging` | `bool` | *(omitted)* | Charging state (`1`/`true`/`yes`), fallback to `X-FolioCast-Charging`. |
| `client_id` / `id` | `string` | `"default"` | Optional query fallback for `X-FolioCast-Client-ID`. |

#### Request Headers
| Header | Example | Description |
|---|---|---|
| `If-None-Match` | `"d41d8cd98f00b204"` | ETag from previous poll for conditional `304 Not Modified` caching. |
| `X-FolioCast-Client-ID` | `G001LG0123456789` | Kindle hardware serial or persistent UUID (registers device in fleet). |
| `X-FolioCast-Client-Version` | `2.0.0` | Running Go client SemVer. |
| `X-FolioCast-Firmware` | `Kindle 5.16.2.1` | Kindle OS firmware version. |
| `X-FolioCast-Battery` | `87` | Battery percentage (`0`–`100`). |
| `X-FolioCast-Charging` | `1` | Charging status (`1` = charging, `0` = battery). |
| `X-FolioCast-Mode` | `sleep-suspend` | Current client execution mode (`resident`, `sleep`, `sleep-suspend`, `oneshot`). |
| `X-FolioCast-View` | `transit_bus` | Requested view mode (fallback when `view` query param is omitted). |
| `X-FolioCast-Nonce` | `a1b2c3d4...` | 32-character lowercase hex cryptographic challenge for `foliocast-resp-v2` signing. |

#### Response Headers
| Header | Description |
|---|---|
| `ETag` | Quoted 16-character SHA-256 hex prefix of the rendered PNG bytes. |
| `X-FolioCast-Poll-Interval` | Recommended interval in seconds until next poll (`30`–`7200`). |
| `X-FolioCast-Brightness` | Recommended frontlight intensity (`0`–`24`), included on both `200 OK` and `304 Not Modified`. |
| `X-FolioCast-Warmth` | Recommended frontlight amber warmth (`0`–`24`), included on both `200 OK` and `304 Not Modified`. |
| `X-FolioCast-Presentation` | Active presentation state: `interactive`, `idle`, or `dormant`. |
| `X-FolioCast-Policy` | Signed v2 schedule & interaction policy (`v=2;phase=...;until=...;suspend=...;session=...;fast=...;hold=...;sl=B,W;views=v1..v5`, max 512 bytes). |
| `X-FolioCast-Server` | Advertised server base URL (`http://<local_ip>:<port>`). |
| `X-FolioCast-Resolved-View` | Resolved dashboard ID actually rendered. |
| `X-FolioCast-View` | Requested view parameter (`auto` or explicit dashboard ID). |
| `X-FolioCast-Version` | Signed OTA release version (omitted if no valid signed `foliocast-ota-v2` manifest matches `foliocast-arm`). |
| `X-FolioCast-SHA256` | Lowercase hex SHA-256 digest of the signed OTA binary. |
| `X-FolioCast-Mode` | Sticky target run mode directive when different from the client's reported mode (Kindle clients only). |
| `X-FolioCast-Action` | One-shot queued lifecycle action popped for this client (Kindle clients only). |
| `X-FolioCast-Diag` | One-shot diagnostics request (`1`/`quick`/`full`) or probe (`probe:<name>`) popped for this client (Kindle clients only). |
| `X-FolioCast-Cert` | Base64-encoded `foliocast-server-v2` JSON certificate (when valid nonce provided and signing active). |
| `X-FolioCast-Auth` | Base64 Ed25519 `foliocast-resp-v2` signature over nonce, path, status, body SHA-256, and all 13 signed headers. |

#### Status Codes
- `200 OK`: Rendered PNG returned (`image/png`).
- `304 Not Modified`: Image matches `If-None-Match`; returns full control/lighting/policy/OTA headers with `Content-Length: 0`.
- `205 Reset Content`: Server is stopped (`POST /stop`); instructs Kindle to exit cleanly and restore Kindle Home (signed when `X-FolioCast-Nonce` is present).
- `400 Bad Request`: Invalid `rotate` value.

### 1.2 `POST /diag` and `GET /diag`
- **`POST /diag`**: Accepts diagnostics uploaded by a Kindle client (plaintext or JSON, max **64 KiB**, requires `Content-Length`). Updates fleet battery/version telemetry and writes `<CACHE_DIR>/devices/<client_id>/diagnostics.txt` (capped at 512 KiB).
- **`GET /diag`**: Retrieves sanitized diagnostics (`text/plain` or `?format=json`, `404` if none uploaded). **Requires `X-FolioCast-Token`.**

### 1.3 `POST /log`
Receives streaming UTF-8 runtime logs from a Kindle client (max **64 KiB**, requires `Content-Length`). Appends to the device's in-memory ring buffer (200 lines) and `<CACHE_DIR>/devices/<client_id>/client.log` (capped at 512 KiB).

---

## 2. Discovery & System Information

### 2.1 `GET /healthz` (alias `GET /health`)
```json
{
  "status": "ok",
  "service": "foliocast",
  "version": "2.0.0",
  "stopped": false
}
```

### 2.2 `GET /identity`
Returns service identity and version. When called with a valid 32-char lowercase hex `X-FolioCast-Nonce` and server signing is active, returns `X-FolioCast-Cert` and `X-FolioCast-Auth`.
```json
{
  "service": "foliocast",
  "version": "2.0.0"
}
```

### 2.3 `GET /favicon.ico`
Serves the FolioCast SVG browser favicon (`image/svg+xml`, `Cache-Control: public, max-age=86400`).

---

## 3. OTA Firmware Distribution

### 3.1 `GET /foliocast-arm`
Streams the cross-compiled static ARMv7 Go binary (`application/octet-stream`), supporting `HEAD` and `If-Modified-Since` (`304`). Returns `Last-Modified`, `X-FolioCast-Version`, `X-FolioCast-Server`, `X-FolioCast-SHA256`, and `Cache-Control: no-cache`.

### 3.2 `GET /foliocast-arm.manifest`
Returns the signed `foliocast-ota-v2` release manifest verbatim from `foliocast-arm.manifest.json`, or `404` if unsigned or mismatched with the binary:
```json
{
  "format": "foliocast-ota-v2",
  "version": "2.0.0",
  "sha256": "0109ef3df247a368977e1d8fcb307788578ae3b7a7c2edd1b1642fc6f9fa5429",
  "size": 6750370,
  "signature": "<base64-ed25519-signature>"
}
```

---

## 4. Schedule State Machine Endpoints

Both schedule endpoints require `X-FolioCast-Token`.

### 4.1 `GET /schedule`
Returns the active v2 schedule config, resolved current phase, active runtime `overrides` (`force_phase`, `force_fast_poll`), and upcoming 24-hour transitions.

### 4.2 `POST /schedule`
Mutates schedule configuration or runtime overrides (JSON or form-encoded, max 64 KiB):
- `{"action": "override", "force_phase": "peak", "force_fast_poll": true}`
- `{"action": "clear_override"}`
- `{"action": "save", "config": { "version": 2, ... }}` (atomically saves `config/schedule.json` with `<CACHE_DIR>/schedule.json` fallback)
- `{"action": "reset"}`

---

## 5. Site & Feeds Configuration API

### 5.1 `GET /api/site`
Open read-only endpoint returning active geographic site identity (`config/site.json` merged with `FOLIOCAST_SITE_*` overrides):
```json
{
  "status": "ok",
  "site": {
    "version": 2,
    "name": "Hoboken City Hall",
    "address": "94 Washington St",
    "city": "Hoboken",
    "state": "NJ",
    "country": "US",
    "latitude": 40.7371,
    "longitude": -74.0305,
    "units": "imperial",
    "timezone": "America/New_York"
  }
}
```

### 5.2 `POST /api/site`
Updates or resets `config/site.json` at runtime, invalidating provider and render caches. **Requires `X-FolioCast-Token`.**
```bash
curl -X POST -H "X-FolioCast-Token: $FOLIOCAST_CONTROL_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"site": {"name": "Zürich HB", "city": "Zürich", "state": "", "country": "CH", "latitude": 47.3779, "longitude": 8.5402, "units": "metric", "timezone": "Europe/Zurich"}}' \
  http://localhost:8000/api/site
```
Pass `{"action": "reset"}` to restore built-in defaults.

### 5.3 `GET /api/feeds` and `GET /api/feeds/<id>`
- **`GET /api/feeds`**: Returns all configured feeds with sensitive headers/passwords redacted.
- **`GET /api/feeds/<id>`**: Fetches and returns the live (or `?mock=1`) `Observation` envelope for `<id>` alongside its sanitized config.

### 5.4 `POST /api/feeds`, `POST /api/feeds/<id>`, and `DELETE /api/feeds/<id>`
All feed mutations require **`X-FolioCast-Token`** (max 256 KiB):
- **`POST /api/feeds`**: Validates and replaces the entire `feeds.json` (`{"version": 2, "feeds": {...}}`).
- **`POST /api/feeds/<id>`**: Validates and upserts a single feed specification (`gtfs`, `gbfs`, `open_meteo`, `njt_bus`, `njt_rail`, `path_rail`, `citibike_nyc`, `http_json`, `static`, `system`).
- **`DELETE /api/feeds/<id>`**: Deletes a feed (refuses deletion of built-in `system`).

---

## 6. Control Plane & Fleet Administration

All endpoints below require `X-FolioCast-Token`.

### 6.1 `GET /devices`
Lists all registered Kindle devices sorted by `last_seen` descending (including online status evaluated against the active schedule `poll_interval`).

### 6.2 `GET /action` and `POST /action`
- **`GET /action`**: Read-only query returning `{"pending": "...", "valid": ["restart", "reboot", "update", "clear_backup"]}`.
- **`POST /action`**: Queues an allowlisted lifecycle action (`restart`, `reboot`, `update`, `clear_backup`) for `client_id` or `all`:
  ```bash
  curl -X POST -H "X-FolioCast-Token: $FOLIOCAST_CONTROL_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"action": "restart", "client_id": "all"}' \
    http://localhost:8000/action
  ```

### 6.3 `GET /mode` and `POST /mode`
- **`GET /mode`**: Read-only query returning `{"pending": "...", "valid": ["resident", "oneshot", "sleep", "sleep-suspend"]}`.
- **`POST /mode`**: Sets sticky target run mode for `client_id` or `all`.

### 6.4 `POST /diag/request` and `POST /diag/probe`
Both endpoints are strictly POST-only (`GET` returns `405 Method Not Allowed`):
- **`POST /diag/request`**: Queues passive/full diagnostic capture (`level`: `1`, `quick`, or `full`).
- **`POST /diag/probe`**: Queues a quarantined Kindle hardware probe (`probe`: `probe-frontlight`, `probe-touch`, `probe-touch-raw`, `probe-rtc`, `probe-lipc`, `probe-power`, `probe-net`, `probe-procs`, `probe-display`, `disable-ads`) or a strictly read-only, non-shell parameterized probe (`sysfs:<path>` jailed to `/sys/` and allowlisted `/proc/` diagnostic paths, or `lipc-get:<target>:<prop>`), delivered via `X-FolioCast-Diag: probe:<spec>`.

### 6.5 `POST /stop` and `POST /resume`
Strictly POST-only (`GET` returns `405 Method Not Allowed`). `POST /stop` causes `/dashboard.png` polls to return HTTP `205 Reset Content` (exiting Kindle clients cleanly back to Kindle Home); `POST /resume` resumes serving.

---

## 7. Modular Dashboards & Layout Endpoints

### 7.1 `GET /dashboards` and `GET /dashboards/<id>`
Lists all registered built-in (`transit_bus`, `transit_rail`, `transit_path`, `micromobility`, `weather`) and custom dashboards (`config/dashboards/*.json`), including `button_label`, `layout`, and auto-discovered `feeds`.

### 7.2 `GET /dashboards/<id>.png`
Renders dashboard `<id>` directly with the same query parameters, `ETag`/`304`, and `foliocast-resp-v2` signing support as `GET /dashboard.png`.

### 7.3 `GET /dashboards/<id>/data`
Executes demand-driven `FEED_MANAGER.fetch_many(spec.referenced_feeds())` and returns live (or `?mock=1`) `Observation` JSON payloads for every feed referenced by `<id>`.

### 7.4 `POST /dashboards`, `POST /dashboards/<id>`, and `DELETE /dashboards/<id>`
- **`POST /dashboards` / `POST /dashboards/<id>`**: Validates and atomically persists a custom v2 dashboard JSON to `config/dashboards/<id>.json` (falling back to `<CACHE_DIR>/dashboards/<id>.json` if read-only). **Requires `X-FolioCast-Token`.**
- **`DELETE /dashboards/<id>`**: Deletes a custom dashboard JSON file (refuses deletion of built-in dashboards; restores the built-in definition if a custom override file is deleted). **Requires `X-FolioCast-Token`.**
```json
{
  "id": "home_status",
  "title": "Home Assistant Status",
  "button_label": "HOME",
  "version": 2,
  "layout": {
    "type": "vstack",
    "padding_x": 20,
    "padding_y": 8,
    "gap": 10,
    "children": [
      { "type": "header", "badge": "HOME", "title": "{site.name}", "height": 60 },
      { "type": "metric_card", "title": "LIVING ROOM", "feed": "ha_living_room", "path": "state", "unit": "°F", "flex": 1.0 },
      { "type": "button_bar", "height": 42 }
    ]
  }
}
```
