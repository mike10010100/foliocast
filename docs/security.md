# Security Specification & Cryptographic Model

**FolioCast** implements an end-to-end cryptographic trust architecture to protect embedded Kindle devices and the host server from rogue firmware injection, LAN spoofing, unauthorized control operations, timing side-channels, and container privilege escalation.

> [!NOTE]
> Wire-level cryptographic format labels (`transit-tracker-ota-v1`, `transit-tracker-server-v1`, `transit-tracker-resp-v2`, `transit-tracker-resp-v1`) and HTTP header names (`X-Tracker-*`) are preserved across the FolioCast migration for seamless OTA backward compatibility with deployed devices.

---

## 1. Cryptographic Trust Chain

All device trust is anchored in a single **Ed25519 Root Release Key** held exclusively on the operator's build host (never committed to git, never baked into container images, and never present on the runtime server).

```mermaid
flowchart TD
    RootKey["Release Private Key\n(secrets/ota_ed25519.key)"]
    PubKey["Public Release Key\n(Base64 embedded in foliocast-arm at compile time)"]

    Manifest["Signed Release Manifest\n(foliocast-arm.manifest.json / tracker-arm.manifest.json)"]
    ServerCert["Server Identity Certificate\n(server_identity.cert.json)"]
    ServerKey["Server Identity Key\n(server_identity.key, mode 0400/0600)"]

    Responses["Signed Server Responses\n(X-Tracker-Auth / X-Tracker-Cert)"]

    RootKey -->|"make build / Docker BuildKit secret"| PubKey
    RootKey -->|Signs| Manifest
    RootKey -->|Mints| ServerCert
    ServerKey -->|"Signs Response + Nonce"| Responses

    PubKey -->|Verifies Manifest| Manifest
    PubKey -->|Verifies Server Cert| ServerCert
    ServerCert -->|Verifies Response Signature| Responses
```

### 1.1 Root Release Key
- **Algorithm**: Ed25519 (PKCS#8 PEM private key).
- **Generation**: `make keygen` (invoking `client-go/cmd/otasign keygen -out secrets/ota_ed25519.key`), which creates the file exclusively (`O_EXCL`) with mode `0600` and refuses to overwrite an existing key.
- **Isolation**: Excluded from git (`.gitignore`) and Docker build contexts (`.dockerignore`). Passed to Docker builds exclusively via BuildKit secret mounts (`--mount=type=secret,id=ota_signing_key`).
- **Compile-Time Pinning**: `Makefile` and `Dockerfile` inject the standard **base64**-encoded raw 32-byte public key at compile time:
  ```bash
  -ldflags="-s -w -X main.Version=${VERSION} -X main.OTAPublicKey=${PUB}"
  ```
  When `OTAPublicKey` is empty (unsigned dev builds via `ALLOW_UNSIGNED=1` / `ALLOW_UNSIGNED_OTA=1`), OTA self-updates are completely disabled.

---

## 2. Over-The-Air (OTA) Release Verification

Devices only execute an OTA update when cryptographically proven to be signed by the root release key (`client-go/dashboard.go`, `client-go/internal/otasig/otasig.go`, `server/ota.py`).

### 2.1 Manifest Structure (`tracker-arm.manifest.json` / `foliocast-arm.manifest.json`)
```json
{
  "format": "transit-tracker-ota-v1",
  "version": "1.42.11",
  "sha256": "0109ef3df247a368977e1d8fcb307788578ae3b7a7c2edd1b1642fc6f9fa5429",
  "size": 6750370,
  "signature": "<base64-ed25519-signature>"
}
```

The Ed25519 signature covers a canonical newline-delimited UTF-8 message rebuilt from the parsed fields (independent of JSON key ordering):
```text
transit-tracker-ota-v1
version=<MAJOR.MINOR.PATCH>
sha256=<64-lowercase-hex>
size=<decimal-bytes>
```

### 2.2 Server-Side & Client-Side Verification Rules
- **Server-Side TOCTOU Elimination (`server/ota.py`)**: Reads the binary once per `(device, inode, mtime_ns, size)` into memory, computes SHA-256 over those exact bytes, and verifies the manifest's format, `sha256`, and `size` match before advertising `X-Tracker-Version` / `X-Tracker-SHA256` or serving `/foliocast-arm.manifest` (`/tracker-arm.manifest`).
- **Client-Side Enforcement (`client-go/dashboard.go`)**: Before `chmod 0755`, atomic rename, backup update, and `syscall.Exec`:
  1. **Bounded Reads**: Caps manifest reads at **4 KiB** (`MaxManifestSize`) and binary downloads at **32 MiB** (`MaxBinarySize`). HTTP redirects are disabled (`http.ErrUseLastResponse`).
  2. **Signature Validity**: Verifies the Ed25519 signature over the canonical manifest message against the compile-time `OTAPublicKey`.
  3. **Strict SemVer Progression**: Requires `manifest.Version > running Version` (`otasig.IsNewer`, three numeric components only), preventing rollback/downgrade attacks.
  4. **Exact Size & SHA-256 Digest**: Streams the download through `io.LimitReader(body, manifest.Size+1)` and `sha256.New()`, requiring both `written == manifest.Size` and exact digest equality.
  5. **Failure Backoff**: Failed OTA attempts back off exponentially per SHA-256 (5 minutes → 6 hours) to avoid battery drain on broken artifacts.

---

## 3. Server Identity & Authenticated Responses

To prevent rogue LAN hosts from spoofing transit data, draining batteries with malicious poll intervals, or injecting `X-Tracker-Action` commands, server responses are cryptographically authenticated.

### 3.1 Server Identity Certificate (`server_identity.cert.json`)
Minted per build by `otasign server-cert` and signed by the root release key:
```json
{
  "format": "transit-tracker-server-v1",
  "public_key": "<base64-server-ed25519-public-key>",
  "issued_at": 1791653581,
  "signature": "<base64-root-ed25519-signature>"
}
```

The root signature covers:
```text
transit-tracker-server-v1
public_key=<base64-server-public-key>
issued_at=<unix-epoch>
```

### 3.2 Nonce Challenge & Anti-Replay
1. On every `GET /dashboard.png` and `GET /identity` request, the client generates a fresh 16-byte cryptographic random nonce encoded as 32 lowercase hex characters (`otasig.NewNonce()`):
   ```http
   X-Tracker-Nonce: a1b2c3d4e5f60718293a4b5c6d7e8f90
   ```
2. The server signs a newline-delimited message binding format version, nonce, request path, HTTP status code, `body-sha256`, and all signed control headers (rejecting any CR/LF characters) using `server_identity.key`:
   ```http
   X-Tracker-Resp-Format: transit-tracker-resp-v2
   X-Tracker-Cert: <base64-encoded-server-identity-cert-json>
   X-Tracker-Auth: <base64-ed25519-response-signature>
   ```
3. The client verifies:
   - `X-Tracker-Cert` decodes as strict base64 JSON and verifies against the embedded `OTAPublicKey` (verified server keys are cached in memory by raw cert header).
   - `X-Tracker-Auth` verifies against the delegated server public key over the exact client nonce, path, HTTP status, SHA-256 of response body bytes, and response headers.
   - Any verification failure discards the response untouched, logs a rate-limited warning, and triggers failure/rediscovery logic.

### 3.3 Dual-Format Signed Responses (`v2` and `v1`)
The server supports dual-format response signing to protect modern schedule policies while allowing legacy Kindle clients to authenticate and OTA-upgrade:

| Format Version | Signed Header Scope (13 / 12 headers) | Supported Clients |
|---|---|---|
| `transit-tracker-resp-v2` | `etag`, `x-kindle-poll-interval`, `x-tracker-presentation`, `x-tracker-mode`, `x-tracker-action`, `x-tracker-diag`, `x-kindle-brightness`, `x-kindle-warmth`, `x-tracker-version`, `x-tracker-sha256`, `x-resolved-view`, `x-tracker-view`, `x-tracker-policy` | Modern clients (>= v1.36.0) |
| `transit-tracker-resp-v1` | Same 12 headers omitting `x-tracker-policy` | Legacy clients (< v1.36.0) |

Modern clients verify `v2` first and fall back to `v1` when talking to older servers; the server selects `v1` automatically if `X-Tracker-Client-Version < 1.36.0` or `X-Tracker-Resp-Format: transit-tracker-resp-v1` is requested.

---

## 4. Constant-Time Timing Attack Defenses

- **Go Client (`client-go/security.go`)**: `VerifySHA256` fails closed on empty or length-mismatched strings and compares lowercased byte slices with `crypto/subtle.ConstantTimeCompare`:
  ```go
  func VerifySHA256(actualHex, expectedHex string) bool {
      if expectedHex == "" || actualHex == "" || len(actualHex) != len(expectedHex) {
          return false
      }
      return subtle.ConstantTimeCompare([]byte(strings.ToLower(actualHex)), []byte(strings.ToLower(expectedHex))) == 1
  }
  ```
- **Python Server (`server/server.py`)**: `check_control_auth` validates `X-Tracker-Token` using `hmac.compare_digest(supplied, CONTROL_TOKEN)`.
- **Security Regression & Mutation Testing**: `tests/test_security_spec.py` validates Python signing against shared cross-language test vectors (`client-go/internal/otasig/testdata/vectors.json`), and CI runs targeted `mutmut` mutation testing (`make mutate-py`) against `server/identity.py`.

---

## 5. Control Plane Authentication & Web UI Hardening

All state-mutating and administrative endpoints require authentication: `GET`/`POST /schedule`, `POST /api/location`, `POST /dashboards` & `/dashboards/<id>`, `GET /devices`, `GET`/`POST /action`, `GET`/`POST /mode`, `GET /diag`, `POST /diag/request`, `POST /stop`, and `POST /resume` (`/start`).

### 5.1 Zero-Bypass Policy
- **Header-Only Authentication**: Every gated endpoint requires `X-Tracker-Token: <token>`.
- **No Loopback or LAN Bypass**: `127.0.0.1` / `::1` and private LAN peers undergo identical token checks.
- **No Query-Parameter Tokens**: Tokens in query strings (`?token=...`) are never accepted, preventing leakage via logs or `Referer` headers.
- **Automatic Token Generation**: When `TRACKER_CONTROL_TOKEN` is unset, `init_control_token()` generates a cryptographically random 128-bit hex token (`secrets.token_hex(16)`), saves it with `0600` permissions at `<CACHE_DIR>/control_token`, and prints it once at startup.
- **Strict Body & Method Limits**: POST handlers require `Content-Length` (`411` if missing) and enforce strict byte caps (`4096` bytes for control commands, `65536` bytes for schedule/location/dashboards/logs/diagnostics, returning `413` on overflow). `/stop`, `/resume`, and `/start` are POST-only (`405` on `GET`).

### 5.2 Content Security Policy (CSP) & Web Sanitization
- The Web UI at `GET /` emits a per-request nonce-based CSP along with clickjacking and MIME-sniffing protections:
  ```http
  Content-Security-Policy: default-src 'self'; img-src 'self' data:; script-src 'self' 'nonce-<nonce>'; style-src 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'
  X-Frame-Options: DENY
  X-Content-Type-Options: nosniff
  ```
- All dynamic values (device IDs, IPs, firmware versions, schedule strings) are escaped with `html.escape` before HTML interpolation; incoming logs and diagnostics are stripped of control characters and secrets via `server/logsafe.py`.
- The browser stores the control token in `localStorage` and sends it solely via `fetch()` headers (`X-Tracker-Token`); it is never injected into server-rendered HTML.

---

## 6. Network Discovery Filtering

Auto-discovery enforces strict LAN boundaries (`client-go/security.go`, `client-go/discovery.go`):
- **Private LAN Unicast Only (`IsAdoptableIP`)**: Only RFC 1918 private addresses (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, IPv6 ULA) and link-local unicast (`169.254.0.0/16`, `fe80::/10`) are adopted.
- **Explicit Rejections**: **Loopback (`127.0.0.0/8`, `::1`), unspecified (`0.0.0.0`, `::`), multicast, and public internet IPs are explicitly rejected** from network discovery.
- **Hostname Resolution Enforcement**: Hostnames in discovery URLs must resolve within 2 seconds, and **every** resolved IP address must satisfy `IsAdoptableIP`.
- **UDP Sender IP Binding**: Offers returned to `FOLIOCAST_DISCOVER` must match the UDP packet's source IP; mismatched hosts are replaced with `http://<senderIP>:8000` and verified via authenticated `GET /identity`.

---

## 7. Container Least Privilege & Local FS Isolation

- **Unprivileged Container User (`Dockerfile`)**: Creates dedicated system user/group `foliocast:foliocast`, chowns `server_identity.key` to `0400`, and drops root immediately at container start via:
  ```sh
  exec setpriv --reuid=foliocast --regid=foliocast --init-groups python3 server.py
  ```
- **BuildKit Secret Mounts**: The Ed25519 root release key is mounted ephemerally at `/run/secrets/ota_signing_key` during Stage 1 (`builder`) only and never enters any image layer or build cache.
- **Private Client Temp Directory (`client-go/main.go`)**: The Go client enforces `/tmp/transit-tracker` as a non-symlink directory owned by the running UID with mode `0700` before staging PNGs, OTA downloads, or stderr logs.
