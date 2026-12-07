# syntax=docker/dockerfile:1.7
# Multi-architecture Dockerfile for FolioCast v2 Server
# Supports linux/amd64 (x86_64 PC/servers) and linux/arm64 (Raspberry Pi 3/4/5, Apple Silicon)

# Stage 1: Compile + sign the static Kindle ARM client (foliocast-arm)
#
# The release signing key is provided as a BuildKit secret (never a build arg,
# never copied into a layer). Its public half is embedded in the binary, the
# binary is signed (foliocast-arm.manifest.json), and a per-build server identity
# certificate is minted so devices can authenticate this server's responses.
FROM golang:1.27-alpine AS builder
ARG ALLOW_UNSIGNED_OTA=0
WORKDIR /build
COPY client-go/ .
COPY VERSION .
RUN --mount=type=secret,id=ota_signing_key \
    set -eu; \
    VERSION="$(tr -d '[:space:]' < VERSION)"; \
    KEY=/run/secrets/ota_signing_key; \
    mkdir -p /out; \
    PUB=""; \
    if [ -s "$KEY" ]; then \
        PUB="$(go run ./cmd/otasign pubkey -key "$KEY")"; \
    elif [ "$ALLOW_UNSIGNED_OTA" = "1" ]; then \
        echo "WARNING: building UNSIGNED Kindle binary; OTA is disabled and devices will not be offered it."; \
    else \
        echo "ERROR: no OTA signing key secret. Run 'make keygen' on the host (or set ALLOW_UNSIGNED_OTA=1)." >&2; \
        exit 1; \
    fi; \
    CGO_ENABLED=0 GOOS=linux GOARCH=arm GOARM=7 \
        go build -ldflags="-s -w -X main.Version=${VERSION} -X main.OTAPublicKey=${PUB}" -o /out/foliocast-arm .; \
    if [ -n "$PUB" ]; then \
        go run ./cmd/otasign sign -key "$KEY" -version "$VERSION" -in /out/foliocast-arm -out /out/foliocast-arm.manifest.json; \
        go run ./cmd/otasign server-cert -key "$KEY" -out-key /out/server_identity.key -out-cert /out/server_identity.cert.json; \
        go run ./cmd/otasign verify -pub "$PUB" -manifest /out/foliocast-arm.manifest.json -in /out/foliocast-arm; \
    fi

# Stage 2: Runtime image
FROM python:3.15-slim

# Install system fonts and curl for container health checks
RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-dejavu-core \
    tzdata \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Set default timezone (override via TZ env var or site.json)
ENV TZ=America/New_York
RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

# Unprivileged runtime user. The container uses host networking, so the server
# process should not hold root.
RUN groupadd --system foliocast && useradd --system --gid foliocast --home-dir /app --no-create-home foliocast

WORKDIR /app

# Install Python requirements
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy server, providers, and bundled data files.
# VERSION must be present at runtime: server.py reports it to clients.
COPY VERSION .
COPY server/ ./

# Signed Kindle client, its release manifest and (when signed) the server
# identity key + certificate from the builder stage.
COPY --from=builder /out/ ./

# The identity key must be readable only by the runtime user. The cache dir is
# a named volume; volumes created by older (root) images are re-owned at start.
RUN mkdir -p /app/cache \
    && chown -R foliocast:foliocast /app/cache \
    && if [ -f server_identity.key ]; then chown foliocast:foliocast server_identity.key && chmod 0400 server_identity.key; fi

# Expose HTTP port and Auto-Discovery UDP port
EXPOSE 8000/tcp
EXPOSE 8001/udp
EXPOSE 5353/udp

ENV PYTHONUNBUFFERED=1
ENV PORT=8000
ENV CACHE_DIR=/app/cache

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS -o /dev/null "http://localhost:${PORT:-8000}/healthz" || exit 1

# Start as root only long enough to fix ownership of a pre-existing cache
# volume, then drop to the unprivileged user for the server itself.
CMD ["sh", "-c", "chown -R foliocast:foliocast /app/cache 2>/dev/null || true; exec setpriv --reuid=foliocast --regid=foliocast --init-groups python3 server.py"]
