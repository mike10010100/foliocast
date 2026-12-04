# Developer Guide & Quality Verification

This guide outlines developer workflows, toolchain management, static analysis, test suites, fuzzing/mutation gates, release builds, and CI/CD pipelines for **FolioCast**.

---

## 1. Prerequisites

### 1.1 Fast Setup with `mise` (Recommended)
[`mise`](https://mise.jdx.dev/) is the single source of truth for local runtimes and linters (configured in [`.mise.toml`](../.mise.toml)):
- **Pinned Tools**: `go = "1.27"`, `python = "3.14"`, `golangci-lint = "latest"`, `shellcheck = "latest"`, `hadolint = "latest"`.
- **Environment**: Automatically sets `PYTHONPATH = "server"` and runs a `postinstall` hook to install `requirements-dev.txt`.

```bash
mise install
python3 -m pip install -r requirements-dev.txt
```

### 1.2 Manual Prerequisites
- **Go**: **1.27** (required by [`client-go/go.mod`](../client-go/go.mod)).
- **Python**: **3.14** recommended (used in `Dockerfile` and CI; compatible with 3.11+).
- **Shell**: Bash 4+ and POSIX `/bin/sh`.
- **System Tools**: `make`, `curl`, `openssl`, `shellcheck`, `golangci-lint` (v2), `hadolint`.

```bash
python3 -m pip install -r requirements-dev.txt
```

---

## 2. Makefile Automation Reference

The unified [`Makefile`](../Makefile) orchestrates verification, signing, builds, and deployment across all stacks:

| Target | Description | Underlying Tools |
|---|---|---|
| `make all` | Runs `make check` followed by `make build`. | Full pipeline + ARMv7 build |
| `make check` | Full verification pipeline: formatting, linters, Mermaid validation, tests, audits, and coverage gates. | `fmt-check`, `lint`, `test`, `audit`, `coverage` |
| `make test` | Runs Go, Python, and Shell test suites. | `test-go`, `test-py`, `test-sh` |
| `make test-go` | Runs Go unit tests with the race detector enabled. | `go test -v -race ./...` |
| `make test-py` | Runs Python unit, HTTP, concurrency, and Hypothesis property tests. | `python3 -m unittest discover` |
| `make test-sh` | Runs the 10-scenario launcher integration suite and SemVer version-bump tests. | `tests/test_launcher.sh`, `tests/test_version_bump.sh` |
| `make fuzz` | Runs 6 Go native fuzz targets (3s smoke pass each). | `go test -fuzz=...` |
| `make mutate-py` | Runs targeted mutation testing against `server/identity.py` via `tests/test_security_spec.py`. | `mutmut run` |
| `make lint` | Runs static analysis across Go, Python, Shell, and Markdown Mermaid diagrams. | `lint-go`, `lint-py`, `check-sh`, `check-mermaid` |
| `make lint-go` | Runs `go vet` and `golangci-lint` (v2). | `go vet`, `golangci-lint run ./...` |
| `make lint-py` | Runs Mypy type checking across all 27 server modules and Ruff lint checks. | `mypy server`, `ruff check server tests scripts` |
| `make check-sh` | Runs Bash/POSIX syntax checks and ShellCheck on all scripts, launcher, and shell tests. | `bash -n`, `sh -n`, `shellcheck` |
| `make check-mermaid` | Validates Mermaid diagram syntax across all tracked Markdown files. | `scripts/check_mermaid.py` |
| `make fmt` | Formats Go and Python codebases in-place. | `gofmt -s -w`, `ruff format` |
| `make fmt-check` | Verifies Go and Python formatting without modifying files. | `gofmt -s -d`, `ruff format --check` |
| `make audit` | Runs Go and Python dependency vulnerability audits. | `govulncheck`, `pip-audit` |
| `make coverage` | Enforces strict coverage gates (Go >= 93%, Python >= 92%). | `scripts/check_coverage_go.sh`, `coverage.py` |
| `make keygen` | Generates a new Ed25519 root release key at `secrets/ota_ed25519.key` (`0600`). | `otasign keygen` |
| `make pubkey` | Prints the base64 Ed25519 public key for `secrets/ota_ed25519.key`. | `otasign pubkey` |
| `make build` | Cross-compiles static ARMv7 binary (`tracker-arm`), signs manifest, and mints server identity cert. | `go build`, `otasign` |
| `make verify-release` | Verifies `tracker-arm` and `tracker-arm.manifest.json` against the release public key. | `otasign verify` |
| `make deploy` | Builds signed `foliocast:vX.Y.Z` + `latest` Docker images and launches the stack with healthcheck verification. | `scripts/deploy.sh` |
| `make clean` | Removes build outputs (`tracker-arm*`, `foliocast-arm*`, `build/`), server identity artifacts, coverage/mutation caches, and `__pycache__`. | `rm`, `find` |

---

## 3. Code Standards & Linters

### 3.1 Go Tooling
- **Formatting**: `gofmt -s` simplifies composite literals and slice expressions.
- **Static Analysis**: Configured via [`.golangci.yml`](../.golangci.yml) (`version: "2"` schema) enabling `gocritic` and `revive` alongside defaults (`govet`, `errcheck`, `staticcheck`, etc.).
- **Race Safety**: Every Go test runs under `-race`. Zero data races are permitted.
- **Zero External Dependencies**: `client-go/` uses 100% Go standard library. Never introduce third-party Go modules.

### 3.2 Python Tooling
- **Configuration**: Consolidated in [`pyproject.toml`](../pyproject.toml) (and [`.coveragerc`](../.coveragerc)).
- **Formatting**: `ruff format` enforces 88-character formatting across `server/`, `tests/`, and `scripts/`.
- **Linting**: `ruff check` enforces Pyflakes (`F`), Pycodestyle (`E`/`W`), isort (`I`), flake8-bugbear (`B`), pyupgrade (`UP`), flake8-comprehensions (`C4`), and flake8-bandit security rules (`S`).
- **Static Typing**: `mypy server` (`python_version = "3.14"`, `check_untyped_defs = true`) checks all **27** server source modules.

### 3.3 Shell & Docker Tooling
- **Bootstrap Launcher (`client-go/launcher/FolioCast.sh`)**: Strict POSIX `/bin/sh` with `set -eu` and no bashisms (checked by `sh -n` and `shellcheck -s sh`).
- **Host Scripts (`scripts/*.sh`, `tests/*.sh`)**: Bash with `set -euo pipefail`, validated by `bash -n` and `shellcheck -s bash` using [`.shellcheckrc`](../.shellcheckrc).
- **Dockerfile**: Validated in CI with **Hadolint** (`failure-threshold: error`).

---

## 4. Test Suites, Fuzzing & Coverage Gates

### 4.1 Go Statement Coverage Gate (`93%`) & Native Fuzzing
- Evaluated via `scripts/check_coverage_go.sh 93` across `client-go/`, `client-go/cmd/otasign`, and `client-go/internal/otasig`.
- Current statement coverage: **93.5%** (gate: **93%**).
- **Native Fuzzing (`make fuzz`)**: Exercises 6 fuzz targets in CI (`FuzzParseInputEvents`, `FuzzParsePolicy`, `FuzzVerifyManifest`, `FuzzVerifyCert`, `FuzzParseSemver`, `FuzzVerifyResponse`).

### 4.2 Python Branch Coverage Gate (`92%`), Property & Mutation Testing
- Evaluated via `coverage.py` (`branch = true`, `--fail-under=92`).
- Current branch coverage: **93%** (6,347 statements, 1,886 branches) across **698** tests in **29** test files covering **27** server modules (gate: **92%**).
- **Config Isolation**: `tests/__init__.py` redirects `LOCATION_CONFIG` into a temporary directory and `IsolatedLocationMixin` prevents tests from touching host `config/location.json`.
- **Property-Based Testing**: `tests/test_properties.py` uses **Hypothesis** (`HYPOTHESIS_PROFILE=ci` in CI) to stress dashboard rendering, identity signing, and schedule invariants.
- **Security Mutation Testing (`make mutate-py`)**: Runs `mutmut` against `server/identity.py` using `tests/test_security_spec.py` (enforced in CI).
- **Mermaid Validation**: `tests/test_docs_mermaid.py` and `scripts/check_mermaid.py` enforce valid Mermaid syntax across all tracked Markdown files.

### 4.3 Shell Launcher & Release Gate Tests
- **[`tests/test_launcher.sh`](../tests/test_launcher.sh)**: Exercises 10 integration scenarios on Linux against a local mock HTTP server and compiled dummy ELF binary:
  1. Tier 1 LAN discovery (mDNS hostname probe).
  2. Tier 2 LAN discovery (Gateway IP probe from `/proc/net/route`).
  3. Preconfigured server URL bypass without discovery latency.
  4. Tier 3 LAN discovery (batched parallel `/24` subnet sweep).
  5. Corrupt / non-ELF payload rejection.
  6. 4-byte pseudo-ELF header rejection and recovery.
  7. Premature persistence rollback on download failure.
  8. Strict service verification rejecting foreign IoT services.
  9. Binary download rejection on SHA-256 checksum mismatch.
  10. Binary download rejection when release manifest is missing.
- **[`tests/test_version_bump.sh`](../tests/test_version_bump.sh)**: Verifies `scripts/check_version_bump.sh` across main branch checks, valid SemVer PR bumps, unbumped failures, and missing `CHANGELOG.md` entries.

---

## 5. Release Builds & Cryptographic Signing

### 5.1 Generating a Production Key
Run once on the build host to initialize the root Ed25519 key:
```bash
make keygen
```
Creates `secrets/ota_ed25519.key` (`0600`). **Back it up securely and never commit it** — losing it requires re-flashing Kindles over USB via `./scripts/install_kindle_usb.sh`.

### 5.2 Compiling a Signed Release Locally
```bash
make build
```
1. Cross-compiles `client-go` for `linux/arm` (`GOARM=7`) with embedded `Version` and base64 `OTAPublicKey`.
2. Signs `tracker-arm.manifest.json` (SHA-256, exact size, Ed25519 signature).
3. Mints `server_identity.key` and `server_identity.cert.json` if absent.
4. Atomically moves staged artifacts into place.

### 5.3 Verifying the Release
```bash
make verify-release
```

### 5.4 Development Builds (Unsigned)
```bash
ALLOW_UNSIGNED=1 make build
```
*(Unsigned binaries have OTA disabled and are never advertised by the server.)*

---

## 6. Pre-Commit Hooks & Continuous Integration

### 6.1 Pre-Commit Hooks
Install hooks locally from [`.pre-commit-config.yaml`](../.pre-commit-config.yaml):
```bash
pre-commit install
```

### 6.2 GitHub Actions CI & Dependabot
- **CI Workflow ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml))**: Uses pinned immutable action SHAs, PR concurrency cancellation, and runs 5 verification jobs:
  1. `version-bump-check` (PRs): Enforces SemVer increment in `VERSION` and matching `CHANGELOG.md` entry via `scripts/check_version_bump.sh`.
  2. `go-client` (Go 1.27): `gofmt`, `go vet`, `golangci-lint`, `govulncheck`, `go test -race`, 93% coverage gate, `make fuzz`, and ephemeral signed ARMv7 cross-compile + verify.
  3. `shell`: `make check-sh` and `make test-sh`.
  4. `python-server` (Python 3.14): `ruff format --check`, `ruff check`, `make check-mermaid`, `mypy server`, `pip-audit`, `make test-py`, 92% branch coverage gate, and `make mutate-py`.
  5. `docker`: Hadolint, BuildKit secret-mounted signed `foliocast:ci` build, non-root `server.py` verification, and `/healthz` + `/tracker-arm.manifest` smoke tests.
- **Automated Releases (`release` job)**: On pushes to `main`, creates GitHub Release `vX.Y.Z` titled `vX.Y.Z - Production Release` populated from `CHANGELOG.md` once all verification jobs pass.
- **Dependabot ([`.github/dependabot.yml`](../.github/dependabot.yml))**: Weekly grouped updates for `github-actions`, `gomod` (`/client-go`), `pip`, and `docker` (`docker-images`).

---

## 7. Release Lifecycle & Continuous Deployment

### 7.1 Semantic Versioning & CHANGELOG
- Every PR modifying code or documentation must bump [`VERSION`](../VERSION) per [SemVer 2.0.0](https://semver.org/) and document changes under `## [X.Y.Z] - YYYY-MM-DD` in [`CHANGELOG.md`](../CHANGELOG.md).
- Verified automatically via [`scripts/check_version_bump.sh`](../scripts/check_version_bump.sh).

### 7.2 Branch Protection on `main`
- Direct pushes to `main` are blocked; changes land via Pull Requests with required CI checks green (`strict: true`) and linear history (squash/rebase).

### 7.3 Host Server & Kindle Deployment
- **Server Deployment**: Run `make deploy` (or `./scripts/deploy.sh`, supporting `--pull` / `PULL_LATEST=1`). Builds version-tagged `foliocast:vX.Y.Z` + `foliocast:latest` with BuildKit secret signing, launches idempotently (`docker compose up -d foliocast`, recreating the container only when image or compose config changes), and waits for the container healthcheck to report `healthy`.
- **Kindle USB Provisioning**: Run `./scripts/install_kindle_usb.sh` to flash `FolioCast.sh` and `foliocast-arm` directly to a USB-attached Kindle Paperwhite 5.
