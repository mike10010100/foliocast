**[← Home](../README.md)** · [Docs Hub](README.md) · [Architecture](architecture.md) · [Kindle Hardware](hardware_kindle.md) · [HTTP API](api.md) · **Security** · [Development](development.md)

---

# Security Specification & Cryptographic Model

**FolioCast v2** implements an end-to-end cryptographic trust architecture (`foliocast-*-v2`) to protect embedded Kindle devices and the host server from rogue firmware injection, LAN spoofing, unauthorized control operations, timing side-channels, and container privilege escalation.

---

## 1. Cryptographic Trust Chain

All device trust is anchored in a single **Ed25519 Root Release Key** held exclusively on the operator's build host (never committed to git, never baked into container images, and never present on the runtime server).

<p align="center">
  <img src="images/security-trust-chain.png" alt="FolioCast v2 end-to-end Ed25519 cryptographic trust chain across build host, runtime server, and Kindle client" width="100%" />
</p>

> [!CAUTION]
> Back up `secrets/ota_ed25519.key` securely offline. Because the corresponding public key is pinned inside `foliocast-arm` at compile time, losing the root key requires re-flashing Kindles over USB once with a newly signed binary.

### 1.1 Root Release Key
- **Algorithm**: Ed25519 (PKCS#8 PEM private key).
- **Generation**: `make keygen` (invoking `client-go/cmd/otasign keygen -out secrets/ota_ed25519.key`), which creates the file exclusively (`O_EXCL`) with mode `0600` and refuses to overwrite an existing key.
- **Isolation**: Excluded from git (`.gitignore`) and Docker build contexts (`.dockerignore`). Passed to Docker builds exclusively via BuildKit secret mounts (`--mount=type=secret,id=ota_signing_key`).
- **Compile-Time Pinning**: `Makefile`, `Dockerfile`, and `scripts/install_kindle_usb.sh` fail closed when `secrets/ota_ed25519.key` is missing (unless `ALLOW_UNSIGNED=1` / `ALLOW_UNSIGNED_OTA=1` is explicitly set) and inject the standard **base64**-encoded raw 32-byte public key at compile time:
  ```text
  -ldflags="-s -w -X main.Version=${VERSION} -X main.OTAPublicKey=${PUB}"
  ```
  When `OTAPublicKey` is empty (unsigned dev builds), OTA self-updates are completely disabled.

---

## 2. Over-The-Air (OTA) Release Verification

Devices only execute an OTA update when cryptographically proven to be signed by the root release key (`client-go/dashboard.go`, `client-go/internal/otasig/otasig.go`, `server/ota.py`).

### 2.1 Manifest Structure (`foliocast-arm.manifest.json`)
```json
{
  "format": "foliocast-ota-v2",
  "version": "2.0.0",
  "sha256": "0109ef3df247a368977e1d8fcb307788578ae3b7a7c2edd1b1642fc6f9fa5429",
  "size": 6750370,
  "signature": "<base64-ed25519-signature>"
}
```

The Ed25519 signature covers a canonical newline-delimited UTF-8 message rebuilt from the parsed fields (independent of JSON key ordering):
```text
foliocast-ota-v2
version=<MAJOR.MINOR.PATCH>
sha256=<64-lowercase-hex>
size=<decimal-bytes>
```

### 2.2 Server-Side & Client-Side Verification Rules
- **Server-Side TOCTOU Elimination (`server/ota.py`)**: Reads `foliocast-arm` once per `(device, inode, mtime_ns, size)` into memory, computes SHA-256 over those exact bytes, and verifies `format == "foliocast-ota-v2"`, `sha256`, and `size` match before advertising `X-FolioCast-Version` / `X-FolioCast-SHA256` or serving `/foliocast-arm.manifest`.
- **Client-Side Enforcement (`client-go/dashboard.go`)**: Before `chmod 0755`, atomic rename, backup update, and `syscall.Exec`:
  1. **Bounded Reads**: Caps manifest reads at **4 KiB** (`MaxManifestSize`) and binary downloads at **32 MiB** (`MaxBinarySize`). HTTP redirects are disabled (`http.ErrUseLastResponse`).
  2. **Signature Validity**: Verifies the Ed25519 signature over the canonical `foliocast-ota-v2` message against the compile-time `OTAPublicKey`.
  3. **Strict SemVer Progression**: Requires `manifest.Version > running Version` (`otasig.IsNewer`, three numeric components only), preventing rollback/downgrade attacks.
  4. **Exact Size & Constant-Time SHA-256**: Streams the download through `io.LimitReader(body, manifest.Size+1)` and `sha256.New()`, requiring `written == manifest.Size` and constant-time `VerifySHA256` equality.
  5. **Failure Backoff**: Failed OTA attempts back off exponentially per SHA-256 (5 minutes → 6 hours) to avoid battery drain on broken artifacts.

---

## 3. Server Identity & Authenticated Responses

To prevent rogue LAN hosts from spoofing dashboard data, draining batteries with malicious poll intervals, or injecting `X-FolioCast-Action` commands, server responses are strictly authenticated under `foliocast-resp-v2` (with no legacy v1 downgrade fallback).

### 3.1 Server Identity Certificate (`server_identity.cert.json`)
Minted per build by `otasign server-cert` and signed by the root release key:
```json
{
  "format": "foliocast-server-v2",
  "public_key": "<base64-server-ed25519-public-key>",
  "issued_at": 1791653581,
  "signature": "<base64-root-ed25519-signature>"
}
```

The root signature covers (rejecting negative `issued_at` timestamps):
```text
foliocast-server-v2
public_key=<base64-server-public-key>
issued_at=<unix-epoch>
```

### 3.2 Nonce Challenge & Strict `foliocast-resp-v2` Signing
1. On every `GET /dashboard.png`, `GET /dashboards/<id>.png`, and `GET /identity` request, the client generates a fresh 16-byte cryptographic random nonce encoded as 32 lowercase hex characters (`otasig.NewNonce()`):
   ```http
   X-FolioCast-Nonce: a1b2c3d4e5f60718293a4b5c6d7e8f90
   ```
2. The server signs a newline-delimited canonical message binding `foliocast-resp-v2`, nonce, request path, HTTP status code, `body-sha256`, and all **13 signed control headers** (rejecting any CR/LF characters) using `server_identity.key`:
   ```text
   etag
   x-foliocast-poll-interval
   x-foliocast-presentation
   x-foliocast-mode
   x-foliocast-action
   x-foliocast-diag
   x-foliocast-brightness
   x-foliocast-warmth
   x-foliocast-version
   x-foliocast-sha256
   x-foliocast-resolved-view
   x-foliocast-view
   x-foliocast-policy
   ```
   Returning:
   ```http
   X-FolioCast-Cert: <base64-encoded-server-identity-cert-json>
   X-FolioCast-Auth: <base64-ed25519-response-signature>
   ```
3. The client verifies `X-FolioCast-Cert` against the embedded `OTAPublicKey` (caching verified server public keys by raw cert header) and `X-FolioCast-Auth` against the delegated server public key. Any verification failure discards the response untouched and triggers failure/rediscovery logic.

---

## 4. Constant-Time Timing Attack Defenses

- **Go Client (`client-go/security.go`)**: `VerifySHA256` fails closed on empty or length-mismatched strings and compares lowercased byte slices with `crypto/subtle.ConstantTimeCompare`.
- **Python Server (`server/server.py`)**: `check_control_auth` validates `X-FolioCast-Token` using `hmac.compare_digest(supplied, CONTROL_TOKEN)`.
- **Cross-Language Vectors & Mutation Testing**: `tests/test_security_spec.py` validates Python signing against shared cross-language test vectors (`client-go/internal/otasig/testdata/vectors.json`), and CI runs targeted `mutmut` mutation testing (`make mutate-py`) against `server/identity.py`.

---

## 5. Control Plane Authentication & Web UI Hardening

All state-mutating and administrative endpoints require authentication: `GET`/`POST /schedule`, `POST /api/site`, `POST /api/feeds`, `POST`/`DELETE /api/feeds/<id>`, `POST`/`DELETE /dashboards/<id>`, `POST /dashboards`, `GET /devices`, `GET`/`POST /action`, `GET`/`POST /mode`, `GET /diag`, `POST /diag/request`, `POST /diag/probe`, `POST /stop`, and `POST /resume`.

### 5.1 Zero-Bypass & POST-Only Mutation Policy
- **Header-Only Authentication**: Every gated endpoint requires `X-FolioCast-Token: <token>`.
- **No Loopback or LAN Bypass**: `127.0.0.1` / `::1` and private LAN peers undergo identical token checks.
- **No Query-Parameter Tokens**: Tokens in query strings (`?token=...`) are never accepted.
- **Strict HTTP Method Semantics**: `/stop`, `/resume`, `/diag/request`, and `/diag/probe` reject `GET` with `405 Method Not Allowed`; `GET /mode` and `GET /action` are strictly read-only queries.
- **Probe Quarantine & Read-Only Jail**: Maintenance actions under `POST /action` are narrowed strictly to lifecycle controls (`restart`, `reboot`, `update`, `clear_backup`). Hardware probes (`probe-frontlight`, `probe-touch`, `probe-touch-raw`, `probe-rtc`, `probe-lipc`, `probe-power`, `probe-net`, `probe-procs`, `probe-display`, `disable-ads`) and strictly read-only parameterized probes (`sysfs:<path>` jailed to `/sys/` and allowlisted `/proc/` diagnostic paths with post-`EvalSymlinks` escape checks and 16 KiB read caps; `lipc-get:<target>:<prop>` invoking `lipc-get-prop` directly without a shell) are quarantined under `POST /diag/probe` (`X-FolioCast-Diag: probe:<spec>`). Arbitrary shell execution is never exposed over the runtime control plane.
- **Automatic Token Generation**: When `FOLIOCAST_CONTROL_TOKEN` is unset, `init_control_token()` generates a cryptographically random 128-bit hex token (`secrets.token_hex(16)`), saves it with `0600` permissions at `<CACHE_DIR>/control_token`, and prints it once at startup.
- **Strict Body Limits & URL Validation**: POST handlers require `Content-Length` (`411` if missing) and enforce strict byte caps (`4 KiB` for commands, `64 KiB` for site/schedule/dashboards/logs/diagnostics, `256 KiB` for feeds, returning `413` on overflow). Feed URLs (`http_json`, `gtfs`, `gbfs`, `path_rail`) are strictly restricted to `http://` and `https://` schemes at both config-save and fetch time; sensitive feed fields (`headers` containing `auth`/`token`/`key`, `password`, `secret`, `api_key`) are redacted in `GET /api/feeds`.

### 5.2 Content Security Policy (CSP), Auth Parity & Web Sanitization
- The Web UI (`server/web_ui.py`) emits a per-request nonce-based CSP along with clickjacking and MIME-sniffing protections (also emitted on JSON API responses):
  ```http
  Content-Security-Policy: default-src 'self'; script-src 'nonce-<nonce>'; style-src 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'
  X-Frame-Options: DENY
  X-Content-Type-Options: nosniff
  ```
- **Auth Parity on `GET /`**: Sensitive fleet telemetry (`/devices`), diagnostics/logs (`/diag`), and schedule configuration (`/schedule`) are never embedded in unauthenticated HTML; they hydrate client-side via authenticated `fetch()` once the operator unlocks the Web UI with `X-FolioCast-Token`.
- Dynamic values are escaped with `html.escape` and URL-encoded with `urllib.parse.quote`; incoming client logs, diagnostics, and provider error messages strip control characters and redact URL userinfo, query parameters, JSON/dict secret fields, and `Bearer`/`Basic` auth headers via `server/logsafe.py`.
- The browser stores the control token in `localStorage` and sends it solely via `fetch()` headers (`X-FolioCast-Token`).

---

## 6. Network Discovery Filtering

Auto-discovery enforces strict LAN boundaries (`client-go/security.go`, `client-go/discovery.go`):
- **Private LAN Unicast Only (`IsAdoptableIP`)**: Only RFC 1918 private addresses (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, IPv6 ULA) and link-local unicast (`169.254.0.0/16`, `fe80::/10`) are adopted.
- **Explicit Rejections**: Loopback (`127.0.0.0/8`, `::1`), unspecified (`0.0.0.0`, `::`), multicast, and public internet IPs are rejected.
- **Hostname Resolution Enforcement**: Hostnames must resolve within 2 seconds, and every resolved IP must satisfy `IsAdoptableIP`.
- **UDP Sender IP Binding**: Offers returned to `FOLIOCAST_DISCOVER` must match the UDP packet's source IP; mismatched hosts are replaced with `http://<senderIP>:8000` and verified via authenticated `GET /identity`.

---

## 7. Container Least Privilege & Local FS Isolation

- **Unprivileged Container User (`Dockerfile`)**: Creates dedicated system user/group `foliocast:foliocast`, chowns `server_identity.key` to `0400`, and drops root immediately at container start via:
  ```sh
  exec setpriv --reuid=foliocast --regid=foliocast --init-groups python3 server.py
  ```
- **BuildKit Secret Mounts**: The Ed25519 root release key is mounted ephemerally at `/run/secrets/ota_signing_key` during Stage 1 (`builder`) only and never enters any image layer or build cache.
- **Private Client Temp Directory (`client-go/main.go`)**: The Go client enforces `/tmp/foliocast` as a non-symlink directory owned by the running UID with mode `0700` before staging PNGs, OTA downloads, or stderr logs.
