**[← Home](../README.md)** · [Docs Hub](README.md) · [Architecture](architecture.md) · [Kindle Hardware](hardware_kindle.md) · [HTTP API](api.md) · [Security](security.md) · **Development**

---

# Developer Guide & Quality Verification

This guide outlines developer workflows, toolchain management, static analysis, test suites, fuzzing/mutation gates, release builds, and CI/CD pipelines for **FolioCast v2**.

> [!TIP]
> Run `mise install && make check` to execute the exact formatting, static analysis, Mermaid validation, race-tested Go/Python/Shell suites, vulnerability audits, and coverage gates enforced in CI.

---

## 1. Prerequisites

### 1.1 Fast Setup with `mise` (Recommended)
[`mise`](https://mise.jdx.dev/) is the single source of truth for local runtimes and linters (configured in [`.mise.toml`](../.mise.toml)):
- **Pinned Tools**: `go = "1.27"`, `python = "3.14"`, `golangci-lint = "latest"`, `shellcheck = "latest"`, `hadolint = "latest"`.
- **Environment**: Sets `PYTHONPATH = "server"` and runs a `postinstall` hook to install `requirements-dev.txt`.

```bash
mise install
python3 -m pip install -r requirements-dev.txt
```

### 1.2 Manual Prerequisites
- **Go**: **1.27** (required by [`client-go/go.mod`](../client-go/go.mod)).
- **Python**: **3.14** recommended (used in `Dockerfile` and CI; compatible with 3.11+).
- **Shell**: Bash 4+ and POSIX `/bin/sh`.
- **System Tools**: `make`, `curl`, `openssl`, `shellcheck`, `golangci-lint` (v2), `hadolint`.

---

## 2. Makefile Automation Reference

The unified [`Makefile`](../Makefile) orchestrates verification, signing, builds, and deployment across all stacks:

| Target | Description | Underlying Tools |
|---|---|---|
| `make all` | Runs `make check` followed by `make build`. | Full pipeline + ARMv7 build |
| `make check` | Full verification pipeline: formatting, linters, Mermaid validation, tests, audits, and coverage gates. | `fmt-check`, `lint`, `test`, `audit`, `coverage` |
| `make test` | Runs Go, Python, and Shell test suites. | `test-go`, `test-py`, `test-sh` |
| `make test-go` | Runs Go unit tests with the race detector enabled. | `go test -v -race ./...` |
| `make test-py` | Runs Python unit and HTTP integration tests. | `python3 -m unittest discover` |
| `make test-sh` | Runs the 10-scenario launcher integration suite and SemVer version-bump tests. | `tests/test_launcher.sh`, `tests/test_version_bump.sh` |
| `make fuzz` | Runs 6 Go native fuzz targets (3s smoke pass each). | `go test -fuzz=...` |
| `make mutate-py` | Runs targeted mutation testing against `server/identity.py` via `tests/test_security_spec.py`. | `mutmut run` |
| `make lint` | Runs static analysis across Go, Python, Shell, and Markdown Mermaid diagrams. | `lint-go`, `lint-py`, `check-sh`, `check-mermaid` |
| `make lint-go` | Runs `go vet` and `golangci-lint` (v2). | `go vet`, `golangci-lint run ./...` |
| `make lint-py` | Runs Mypy type checking across all 29 server modules and Ruff lint checks. | `mypy server`, `ruff check server tests scripts` |
| `make check-sh` | Runs Bash/POSIX syntax checks and ShellCheck on all scripts, launcher, and shell tests. | `bash -n`, `sh -n`, `shellcheck` |
| `make check-mermaid` | Validates Mermaid diagram syntax across all tracked Markdown files. | `scripts/check_mermaid.py` |
| `make fmt` | Formats Go and Python codebases in-place. | `gofmt -s -w`, `ruff format` |
| `make fmt-check` | Verifies Go and Python formatting without modifying files. | `gofmt -s -d`, `ruff format --check` |
| `make audit` | Runs Go and Python dependency vulnerability audits. | `govulncheck`, `pip-audit` |
| `make coverage` | Enforces strict coverage gates (Go >= 93%, Python >= 92% branch). | `scripts/check_coverage_go.sh`, `coverage.py` |
| `make keygen` | Generates a new Ed25519 root release key at `secrets/ota_ed25519.key` (`0600`). | `otasign keygen` |
| `make pubkey` | Prints the base64 Ed25519 public key for `secrets/ota_ed25519.key`. | `otasign pubkey` |
| `make build` | Cross-compiles static ARMv7 binary (`foliocast-arm`), signs `foliocast-arm.manifest.json`, and mints server identity cert. | `go build`, `otasign` |
| `make verify-release` | Verifies `foliocast-arm` and `foliocast-arm.manifest.json` against the release public key. | `otasign verify` |
| `make deploy` | Builds signed `foliocast:vX.Y.Z` + `latest` Docker images and launches the stack with healthcheck verification. | `scripts/deploy.sh` |
| `make clean` | Removes build outputs (`foliocast-arm*`, `build/`), server identity artifacts, coverage/mutation caches, and `__pycache__`. | `rm`, `find` |

---

## 3. Code Standards & Linters

### 3.1 Go Tooling
- **Formatting**: `gofmt -s`.
- **Static Analysis**: Configured via [`.golangci.yml`](../.golangci.yml) (`version: "2"` schema) enabling `gocritic` and `revive` alongside defaults (`govet`, `errcheck`, `staticcheck`).
- **Race Safety**: Every Go test runs under `-race`.
- **Zero External Dependencies**: `client-go/` uses 100% Go standard library.

### 3.2 Python Tooling
- **Configuration**: Consolidated in [`pyproject.toml`](../pyproject.toml) (and [`.coveragerc`](../.coveragerc)).
- **Formatting**: `ruff format` (88-character line length across `server/`, `tests/`, `scripts/`).
- **Linting**: `ruff check` enforces Pyflakes (`F`), Pycodestyle (`E`/`W`), isort (`I`), flake8-bugbear (`B`), pyupgrade (`UP`), flake8-comprehensions (`C4`), and flake8-bandit security rules (`S`).
- **Static Typing**: `mypy server` (`python_version = "3.14"`, `check_untyped_defs = true`) checks all **29** server modules.

### 3.3 Shell & Docker Tooling
- **Bootstrap Launcher (`client-go/launcher/FolioCast.sh`)**: Strict POSIX `/bin/sh` (`set -eu`, checked by `sh -n` and `shellcheck -s sh`).
- **Host Scripts (`scripts/*.sh`, `tests/*.sh`)**: Bash (`set -euo pipefail`), checked by `bash -n` and `shellcheck -s bash`.
- **Dockerfile**: Validated in CI with **Hadolint** (`failure-threshold: error`).

---

## 4. Test Suites, Fuzzing & Coverage Gates

### 4.1 Go Statement Coverage Gate (`93%`) & Native Fuzzing
- Evaluated via `scripts/check_coverage_go.sh 93` across `client-go/`, `client-go/cmd/otasign`, and `client-go/internal/otasig`.
- **Native Fuzzing (`make fuzz`)**: Exercises 6 fuzz targets in CI (`FuzzParseInputEvents`, `FuzzParsePolicy`, `FuzzVerifyManifest`, `FuzzVerifyCert`, `FuzzParseSemver`, `FuzzVerifyResponse`).

### 4.2 Python Branch Coverage Gate (`92%`) & Mutation Testing
- Evaluated via `coverage.py` (`branch = true`, `--fail-under=92`) across all **29** server modules.
- **Config Isolation**: `tests/__init__.py` redirects `CACHE_DIR`, `SITE_CONFIG`, `FEEDS_CONFIG`, `SCHEDULE_CONFIG`, and `DASHBOARDS_DIR` into isolated temporary directories (`IsolatedConfigMixin`) so tests never read or modify host configs.
- **Security Mutation Testing (`make mutate-py`)**: Runs `mutmut` against `server/identity.py` using `tests/test_security_spec.py` (enforced in CI).
- **Mermaid Validation**: `tests/test_docs_mermaid.py` and `scripts/check_mermaid.py` enforce valid Mermaid syntax across all tracked Markdown files.

### 4.3 Shell Launcher & Release Gate Tests
- **[`tests/test_launcher.sh`](../tests/test_launcher.sh)**: Exercises 10 integration scenarios on Linux against a local mock HTTP server serving `foliocast-arm` and `foliocast-arm.manifest` (`foliocast-ota-v2`).
- **[`tests/test_version_bump.sh`](../tests/test_version_bump.sh)**: Verifies `scripts/check_version_bump.sh` across main branch checks, valid SemVer PR bumps, unbumped failures, and missing `CHANGELOG.md` entries.

---

## 5. Release Builds & Cryptographic Signing

```bash
# 1. Initialize root Ed25519 key once (0600, back it up securely!)
make keygen

# 2. Cross-compile signed ARMv7 binary + foliocast-arm.manifest.json + server identity cert
make build

# 3. Verify signature and SHA-256
make verify-release

# Unsigned local dev build (OTA disabled):
ALLOW_UNSIGNED=1 make build
```

---

## 6. Continuous Integration & Deployment

- **CI Workflow ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml))**: Uses pinned action SHAs and runs 5 verification jobs:
  1. `version-bump-check` (PRs): Enforces SemVer increment in `VERSION` and matching `CHANGELOG.md` entry.
  2. `go-client` (Go 1.27): `gofmt`, `go vet`, `golangci-lint`, `govulncheck`, `go test -race`, 93% coverage gate, `make fuzz`, and ephemeral signed ARMv7 build + verify.
  3. `shell`: `make check-sh` and `make test-sh`.
  4. `python-server` (Python 3.14): `ruff format --check`, `ruff check`, `make check-mermaid`, `mypy server`, `pip-audit`, `make test-py`, 92% branch coverage gate, and `make mutate-py`.
  5. `docker`: Hadolint, BuildKit secret-mounted signed `foliocast:ci` build, non-root `server.py` check, and live `/healthz`, `/foliocast-arm.manifest`, `/api/site`, and `/api/feeds` smoke tests.
- **Automated Releases (`release` job)**: On pushes to `main`, creates GitHub Release `vX.Y.Z` titled `vX.Y.Z - Production Release` populated from `CHANGELOG.md` once all checks pass.
- **Host Deployment**: Run `make deploy` (`./scripts/deploy.sh`) to build signed `foliocast:vX.Y.Z` + `latest`, recreate the container idempotently via `docker compose up -d foliocast`, and verify healthcheck status.
