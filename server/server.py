"""FolioCast v2 HTTP Server, Control Plane, and Render Coordinator."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import math
import os
import posixpath
import re
import secrets
import signal
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, NamedTuple

import state_machine
from canvas import HEIGHT, WIDTH
from dashboards import REGISTRY, DashboardError
from device_registry import get_device_registry, sanitize_client_id
from discovery import (
    DISCOVERY_PORT,
    format_http_url,
    get_local_ip,
    is_private_address,
    start_discovery_responder,
    start_mdns_advertiser,
)
from feeds import FEED_MANAGER, FEED_STORE, FeedConfigError, FeedStorageError
from identity import NONCE_HEADER, is_valid_nonce, load_identity
from kindle_image import (
    PW5_LANDSCAPE,
    format_for_kindle,
    native_render_scale,
    sanitize_kindle_panel,
)
from logsafe import redact, safe_log_lines
from ota import get_valid_manifest, load_binary, sha256_file
from paths import resolve_cache_dir
from render_dashboard import render_dashboard_image, resolve_view
from site_config import SITE_STORE, SiteConfigError, SiteStorageError, site_now
from version import VERSION
from web_ui import FAVICON_SVG, render_web_ui

__all__ = [
    "CONTROL_TOKEN",
    "PORT",
    "SERVER_VERSION",
    "VALID_ACTIONS",
    "VALID_DIAG_LEVELS",
    "VALID_PROBES",
    "VALID_RUN_MODES",
    "DashboardHandler",
    "check_control_auth",
    "format_for_kindle",
    "invalidate_render_cache",
    "is_private_address",
    "parse_diag_battery",
    "parse_diag_versions",
    "sha256_file",
    "validate_probe_spec",
]

PORT = int(os.environ.get("PORT", 8000))
SERVER_VERSION = VERSION

VALID_RUN_MODES = ("resident", "oneshot", "sleep", "sleep-suspend")
VALID_ACTIONS = ("restart", "reboot", "update", "clear_backup")
VALID_DIAG_LEVELS = ("1", "quick", "full")
VALID_PROBES = (
    "probe-frontlight",
    "probe-touch",
    "probe-touch-raw",
    "probe-rtc",
    "probe-lipc",
    "probe-power",
    "probe-net",
    "probe-procs",
    "probe-display",
    "disable-ads",
)

_ALLOWED_PROC_FILES = frozenset(
    {
        "/proc/uptime",
        "/proc/loadavg",
        "/proc/meminfo",
        "/proc/stat",
        "/proc/interrupts",
        "/proc/cpuinfo",
        "/proc/version",
        "/proc/cmdline",
        "/proc/mounts",
        "/proc/modules",
        "/proc/devices",
        "/proc/wakelocks",
        "/proc/timer_list",
    }
)
_ALLOWED_PROC_DIRS = (
    "/proc/net",
    "/proc/bus/input",
    "/proc/sys/vm",
    "/proc/sys/net",
)
_SYSFS_PATH_RE = re.compile(r"^/(?:[a-zA-Z0-9._+-]+/)*[a-zA-Z0-9._+-]+$")
_LIPC_IDENT_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")


def validate_probe_spec(raw: str) -> str | None:
    """Validates an allowlisted or jailed read-only probe specification.

    Preserves case on parameterized sysfs/proc paths and LIPC property names.
    """
    spec = (raw or "").strip()
    if not spec or len(spec) > 220 or "\r" in spec or "\n" in spec:
        return None
    low = spec.lower()
    if low in VALID_PROBES:
        return low
    if low.startswith("sysfs:"):
        raw_path = spec[len("sysfs:") :].strip().rstrip("/")
        if not raw_path or len(raw_path) > 200 or not _SYSFS_PATH_RE.match(raw_path):
            return None
        if any(seg in (".", "..") for seg in raw_path.split("/")):
            return None
        clean = posixpath.normpath(raw_path)
        if clean == "/sys" or clean.startswith("/sys/") or clean in _ALLOWED_PROC_FILES:
            return f"sysfs:{clean}"
        if any(clean == d or clean.startswith(d + "/") for d in _ALLOWED_PROC_DIRS):
            return f"sysfs:{clean}"
        return None
    if low.startswith("lipc-get:"):
        rest = spec[len("lipc-get:") :].strip()
        parts = rest.split(":")
        if (
            len(parts) == 2
            and _LIPC_IDENT_RE.match(parts[0])
            and _LIPC_IDENT_RE.match(parts[1])
        ):
            return f"lipc-get:{parts[0]}:{parts[1]}"
        return None
    return None


def init_control_token() -> str:
    env_tok = os.environ.get("FOLIOCAST_CONTROL_TOKEN", "").strip()
    if env_tok:
        return env_tok
    cache_dir = resolve_cache_dir()
    try:
        os.makedirs(cache_dir, exist_ok=True)
    except OSError:
        pass
    token_file = os.path.join(cache_dir, "control_token")
    if os.path.exists(token_file):
        try:
            with open(token_file, encoding="utf-8") as f:
                tok = f.read().strip()
                if tok:
                    return tok
        except OSError:
            pass
    tok = secrets.token_hex(16)
    try:
        fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(tok)
    except OSError:
        pass
    return tok


CONTROL_TOKEN = init_control_token()
_identity, _identity_status = load_identity()

_default_mode = os.environ.get("FOLIOCAST_DEFAULT_MODE", "").strip().lower()
if _default_mode in VALID_RUN_MODES:
    get_device_registry().default_target_mode = _default_mode

_render_cache: dict[Any, tuple[bytes, str]] = {}
_render_lock = threading.Lock()


def invalidate_render_cache() -> None:
    with _render_lock:
        _render_cache.clear()


def check_control_auth(handler: Any) -> bool:
    """Requires matching X-FolioCast-Token header (constant-time comparison)."""
    supplied = handler.headers.get("X-FolioCast-Token", "").strip()
    return bool(CONTROL_TOKEN) and hmac.compare_digest(supplied, CONTROL_TOKEN)


class BatteryDiag(NamedTuple):
    level: int | None
    charging: bool | None


def parse_diag_battery(text: str) -> BatteryDiag:
    m = re.search(r"battery_level=(-?\d+)\s+charging=(true|false)", text)
    if not m:
        return BatteryDiag(None, None)
    level = int(m.group(1))
    return (
        BatteryDiag(None, None)
        if level < 0
        else BatteryDiag(level, m.group(2) == "true")
    )


def parse_diag_versions(text: str) -> tuple[str, str]:
    client_ver, fw_ver = "", ""
    m_ver = re.search(r"^=== DIAGNOSTICS v([^\s=]+) ===", text, re.MULTILINE)
    if m_ver:
        client_ver = m_ver.group(1).strip()
    for pat in (
        r"/etc/prettyversion\.txt:\s*\n\s*([^\n(]+)",
        r"/etc/version:\s*\n\s*([^\n]+)",
    ):
        m_fw = re.search(pat, text)
        if (
            m_fw
            and "<missing>" not in m_fw.group(1)
            and "<directory>" not in m_fw.group(1)
        ):
            fw_ver = m_fw.group(1).strip()
            break
    return client_ver, fw_ver


def render_cached_dashboard(
    *,
    view: str,
    use_mock: bool,
    allow_realtime: bool,
    batt_level: int | None,
    is_charging: bool,
    width: int,
    height: int,
    scale: float,
    presentation: str,
    status_note: str,
    available_views: list[str],
    is_kindle: bool = False,
    panel_size: tuple[int, int] = (0, 0),
    rotation: int = 0,
    now: datetime | None = None,
) -> tuple[bytes, str, str]:
    site = SITE_STORE.get()
    dt = now or site_now(site)
    resolved_view = resolve_view(view, hour=dt.hour, registry=REGISTRY)
    spec = REGISTRY.get(resolved_view)
    obs_map = (
        FEED_MANAGER.fetch_many(
            spec.referenced_feeds(),
            site,
            is_mock=use_mock,
            allow_realtime=allow_realtime,
            now=dt,
        )
        if spec is not None
        else {}
    )
    obs_fp = tuple(
        (fid, o.status, o.is_live, int(o.as_of or 0))
        for fid, o in sorted(obs_map.items())
    )
    cache_key = (
        use_mock,
        resolved_view,
        width,
        height,
        round(scale, 4),
        is_kindle,
        panel_size,
        rotation,
        batt_level,
        is_charging,
        presentation,
        status_note,
        tuple(available_views),
        dt.strftime("%Y-%m-%d %H:%M"),
        SITE_STORE.generation,
        FEED_STORE.generation,
        spec.file_mtime if spec else 0.0,
        obs_fp,
    )
    with _render_lock:
        cached = _render_cache.get(cache_key)
        if cached is not None:
            img_bytes, etag = cached
            return img_bytes, etag, resolved_view

    img, active_view, _ = render_dashboard_image(
        view=resolved_view,
        site=site,
        observations=obs_map,
        is_mock=use_mock,
        allow_realtime=allow_realtime,
        batt_level=batt_level,
        is_charging=is_charging,
        width=width,
        height=height,
        scale=scale,
        presentation=presentation,
        status_note=status_note,
        available_views=available_views,
        now=dt,
    )
    if is_kindle:
        img = format_for_kindle(
            img,
            orientation="landscape",
            rotation=rotation,
            target=panel_size or PW5_LANDSCAPE,
        )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    img_bytes = buf.getvalue()
    etag = f'"{hashlib.sha256(img_bytes).hexdigest()[:16]}"'
    with _render_lock:
        if len(_render_cache) >= 24:
            _render_cache.clear()
        _render_cache[cache_key] = (img_bytes, etag)
    return img_bytes, etag, active_view


class DashboardHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def send_header(self, keyword: str, value: Any) -> None:
        str_val = str(value)
        if "\r" in str_val or "\n" in str_val:
            raise ValueError(f"CR/LF detected in header {keyword}")
        try:
            str_val.encode("latin-1")
        except UnicodeEncodeError as e:
            raise ValueError(f"Non-latin1 character in header {keyword}") from e
        super().send_header(keyword, str_val)

    def _send_forbidden(self) -> None:
        msg = b"<h1>403 Forbidden</h1><p>Control endpoint requires a valid X-FolioCast-Token header.</p>"
        self.close_connection = True
        self.send_response(403)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Connection", "close")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(msg)))
        self.end_headers()
        self._write_body(msg)

    def _send_empty(
        self, code: int, extra_headers: list[tuple[str, str]] | None = None
    ) -> None:
        self.send_response(code)
        if code >= 400:
            self.close_connection = True
            self.send_header("Connection", "close")
        for k, v in extra_headers or ():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_headers(self, status: int, headers: list[tuple[str, str]]) -> None:
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()

    def _write_body(self, data: bytes) -> None:
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except BrokenPipeError, ConnectionResetError, OSError:
                pass

    def _send_json(self, code: int, data: Any) -> None:
        payload = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self._write_body(payload)

    def _read_body(self, max_bytes: int = 65536) -> bytes | None:
        try:
            length_hdrs = self.headers.get_all("Content-Length") or []
            if not length_hdrs:
                self.close_connection = True
                self._send_empty(411)
                return None
            if len({h.strip() for h in length_hdrs}) > 1:
                self.close_connection = True
                self._send_empty(400)
                return None
            length = int(length_hdrs[0].strip())
            if length < 0:
                self.close_connection = True
                self._send_empty(400)
                return None
            if length > max_bytes:
                self.close_connection = True
                self._send_empty(413)
                return None
            chunks: list[bytes] = []
            remaining = length
            while remaining > 0:
                chunk = self.rfile.read(remaining)
                if not chunk:
                    self.close_connection = True
                    self._send_empty(400)
                    return None
                chunks.append(chunk)
                remaining -= len(chunk)
            return b"".join(chunks)
        except ValueError, OSError:
            self.close_connection = True
            self._send_empty(400)
            return None

    def _read_json_or_form(self, max_bytes: int = 65536) -> dict[str, Any] | None:
        body = self._read_body(max_bytes)
        if body is None:
            return None
        if not body.strip():
            return {}
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            ct = self.headers.get("Content-Type", "")
            if "form-urlencoded" in ct and b"=" in body:
                qs = urllib.parse.parse_qs(body.decode("utf-8", errors="ignore"))
                return {k: v[0] if len(v) == 1 else v for k, v in qs.items()}
            self._send_json(400, {"error": f"invalid JSON: {e}"})
            return None
        if not isinstance(data, dict):
            self._send_json(400, {"error": "expected a JSON object"})
            return None
        return data

    def _extract_client_id(self, params: dict[str, list[str]] | None = None) -> str:
        cid = self.headers.get("X-FolioCast-Client-ID", "").strip()
        if not cid and params:
            cid = params.get("client_id", params.get("id", [""]))[0].strip()
        return sanitize_client_id(cid)

    def _is_client_device(self, params: dict[str, list[str]] | None = None) -> bool:
        for hdr in (
            "X-FolioCast-Client-ID",
            "X-FolioCast-Mode",
            "X-FolioCast-Client-Version",
            "X-FolioCast-Firmware",
            "X-FolioCast-Battery",
        ):
            if self.headers.get(hdr):
                return True
        if params and any(k in params for k in ("client_id", "id", "batt", "battery")):
            return True
        return False

    def _remote_ip(self) -> str:
        if hasattr(self, "client_address") and self.client_address:
            return str(self.client_address[0])
        return ""

    def _local_ip(self) -> str:
        try:
            return str(self.connection.getsockname()[0])
        except Exception:
            return get_local_ip() or "127.0.0.1"

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/feeds/"):
            if not check_control_auth(self):
                self._send_forbidden()
                return
            fid = parsed.path[len("/api/feeds/") :].strip()
            try:
                FEED_STORE.delete_feed(fid)
                invalidate_render_cache()
                self._send_json(
                    200,
                    {
                        "status": "deleted",
                        "id": fid,
                        "feeds": FEED_MANAGER.list_feeds(),
                    },
                )
            except FeedStorageError as e:
                self._send_json(500, {"error": str(e)})
            except FeedConfigError as e:
                self._send_json(400, {"error": str(e)})
            return
        if parsed.path.startswith("/dashboards/"):
            if not check_control_auth(self):
                self._send_forbidden()
                return
            did = parsed.path[len("/dashboards/") :].strip().lower()
            if not did or "/" in did:
                self._send_empty(404)
                return
            try:
                REGISTRY.delete_custom_dashboard(did)
                invalidate_render_cache()
                self._send_json(
                    200,
                    {
                        "status": "deleted",
                        "id": did,
                        "dashboards": [d.to_dict() for d in REGISTRY.list_all()],
                    },
                )
            except DashboardError as e:
                self._send_json(400, {"error": str(e)})
            return
        self._send_empty(404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        client_id = self._extract_client_id(params)
        remote_ip = self._remote_ip()
        registry = get_device_registry()
        poll_interval = state_machine.get_schedule_state().poll_interval

        if parsed.path in ("/api/site", "/api/site/"):
            if not check_control_auth(self):
                self._send_forbidden()
                return
            data = self._read_json_or_form(65536)
            if data is None:
                return
            try:
                action = str(data.get("action", "")).strip().lower()
                if action == "reset":
                    cfg, warnings = SITE_STORE.reset_to_default()
                else:
                    cfg_data = data.get("site", data.get("config", data))
                    cfg, warnings = SITE_STORE.save_config(cfg_data)
                invalidate_render_cache()
                self._send_json(
                    200, {"status": "ok", "site": cfg.to_dict(), "warnings": warnings}
                )
            except SiteStorageError as e:
                self._send_json(500, {"error": str(e)})
            except SiteConfigError as e:
                self._send_json(400, {"error": str(e)})
            return

        if parsed.path in ("/api/feeds", "/api/feeds/") or parsed.path.startswith(
            "/api/feeds/"
        ):
            if not check_control_auth(self):
                self._send_forbidden()
                return
            data = self._read_json_or_form(256 * 1024)
            if data is None:
                return
            try:
                if parsed.path.startswith("/api/feeds/") and len(parsed.path) > len(
                    "/api/feeds/"
                ):
                    fid = parsed.path[len("/api/feeds/") :].strip()
                    FEED_STORE.upsert_feed(fid, data)
                else:
                    FEED_STORE.save_config(data)
                invalidate_render_cache()
                self._send_json(
                    200, {"status": "ok", "feeds": FEED_MANAGER.list_feeds()}
                )
            except FeedStorageError as e:
                self._send_json(500, {"error": str(e)})
            except FeedConfigError as e:
                self._send_json(400, {"error": str(e)})
            return

        if parsed.path in ("/stop", "/resume"):
            if not check_control_auth(self):
                self._send_forbidden()
                return
            data = (
                self._read_json_or_form(4096)
                if self.headers.get("Content-Length")
                else {}
            )
            if data is None:
                return
            target = (
                str(data.get("client_id", params.get("client_id", ["all"])[0])).strip()
                or "all"
            )
            stopped = parsed.path == "/stop"
            registry.set_stopped(target, stopped)
            self._send_json(
                200,
                {"status": "stopped" if stopped else "resumed", "target": target},
            )
            return

        if parsed.path == "/mode":
            if not check_control_auth(self):
                self._send_forbidden()
                return
            data = self._read_json_or_form(4096)
            if data is None:
                return
            want = str(data.get("mode", data.get("set", ""))).strip().lower()
            target = (
                str(data.get("client_id", params.get("client_id", ["all"])[0])).strip()
                or "all"
            )
            if want not in VALID_RUN_MODES:
                self._send_json(
                    400,
                    {"error": f"invalid mode {want!r}", "valid": list(VALID_RUN_MODES)},
                )
                return
            registry.set_mode(target, want)
            self._send_json(
                200,
                {
                    "pending": registry.get_pending_mode(target),
                    "target": target,
                    "valid": list(VALID_RUN_MODES),
                },
            )
            return

        if parsed.path == "/action":
            if not check_control_auth(self):
                self._send_forbidden()
                return
            data = self._read_json_or_form(4096)
            if data is None:
                return
            do = str(data.get("action", data.get("do", ""))).strip().lower()
            target = (
                str(data.get("client_id", params.get("client_id", ["all"])[0])).strip()
                or "all"
            )
            if do not in VALID_ACTIONS:
                self._send_json(
                    400,
                    {"error": f"invalid action {do!r}", "valid": list(VALID_ACTIONS)},
                )
                return
            registry.set_action(target, do)
            self._send_json(
                200,
                {"pending": registry.get_pending_action(target), "target": target},
            )
            return

        if parsed.path == "/diag/request":
            if not check_control_auth(self):
                self._send_forbidden()
                return
            data = self._read_json_or_form(4096)
            if data is None:
                return
            level = str(data.get("level", data.get("mode", "1"))).strip().lower()
            target = (
                str(data.get("client_id", params.get("client_id", ["all"])[0])).strip()
                or "all"
            )
            if level not in VALID_DIAG_LEVELS:
                self._send_json(
                    400,
                    {
                        "error": f"invalid diag level {level!r}",
                        "valid": list(VALID_DIAG_LEVELS),
                    },
                )
                return
            registry.set_diag(target, level)
            self._send_json(200, {"requested": level, "target": target})
            return

        if parsed.path == "/diag/probe":
            if not check_control_auth(self):
                self._send_forbidden()
                return
            data = self._read_json_or_form(4096)
            if data is None:
                return
            raw_probe = str(data.get("probe", data.get("name", ""))).strip()
            target = (
                str(data.get("client_id", params.get("client_id", ["all"])[0])).strip()
                or "all"
            )
            probe = validate_probe_spec(raw_probe)
            if probe is None:
                self._send_json(
                    400,
                    {
                        "error": f"invalid probe {raw_probe!r}",
                        "valid": [
                            *VALID_PROBES,
                            "sysfs:<path>",
                            "lipc-get:<target>:<prop>",
                        ],
                    },
                )
                return
            registry.set_diag(target, f"probe:{probe}")
            self._send_json(200, {"requested": f"probe:{probe}", "target": target})
            return

        if parsed.path == "/log":
            body = self._read_body(65536)
            if body is None:
                return
            text = body.decode("utf-8", errors="replace")
            clean_lines = safe_log_lines(redact(text))
            registry.get_or_register(client_id, remote_ip, poll_interval=poll_interval)
            registry.append_log(client_id, "\n".join(clean_lines), resolve_cache_dir())
            for line in clean_lines:
                print(f"[Client Log] {line}")
            self._send_empty(200)
            return

        if parsed.path == "/diag":
            body = self._read_body(65536)
            if body is None:
                return
            raw_text = body.decode("utf-8", errors="replace")
            structured: dict[str, Any] | None = None
            batt_lvl: int | None = None
            charging: bool | None = None
            diag_client_ver, diag_fw_ver = "", ""
            if raw_text.lstrip().startswith("{"):
                try:
                    parsed_doc = json.loads(raw_text)
                    if isinstance(parsed_doc, dict):
                        structured = parsed_doc
                        raw_batt = parsed_doc.get("battery")
                        if not isinstance(raw_batt, bool) and isinstance(
                            raw_batt, (int, float)
                        ):
                            bf = float(raw_batt)
                            if math.isfinite(bf) and 0 <= bf <= 100:
                                batt_lvl = int(round(bf))
                        if isinstance(parsed_doc.get("charging"), bool):
                            charging = parsed_doc["charging"]
                        diag_client_ver = str(parsed_doc.get("client_version") or "")
                        diag_fw_ver = str(parsed_doc.get("firmware_version") or "")
                except ValueError:
                    pass
            if structured is None:
                batt_lvl, charging = parse_diag_battery(raw_text)
                diag_client_ver, diag_fw_ver = parse_diag_versions(raw_text)

            registry.save_diagnostics(
                client_id, raw_text, resolve_cache_dir(), structured=structured
            )
            registry.update_telemetry(
                client_id=client_id,
                remote_ip=remote_ip,
                battery=float(batt_lvl) if batt_lvl is not None else None,
                charging=charging,
                client_mode=self.headers.get("X-FolioCast-Mode", "").strip(),
                client_version=self.headers.get(
                    "X-FolioCast-Client-Version", ""
                ).strip()
                or diag_client_ver,
                firmware_version=self.headers.get("X-FolioCast-Firmware", "").strip()
                or diag_fw_ver,
                poll_interval=poll_interval,
            )
            self._send_empty(200)
            return

        if parsed.path == "/schedule":
            if not check_control_auth(self):
                self._send_forbidden()
                return
            data = self._read_json_or_form(65536)
            if data is None:
                return
            action = str(data.get("action", "")).strip().lower()
            try:
                if action == "reset":
                    state_machine.STORE.reset_to_default()
                elif action == "clear_override":
                    state_machine.STORE.clear_override()
                elif (
                    action == "override"
                    or "force_phase" in data
                    or "force_fast_poll" in data
                ):
                    fp = data.get("force_phase")
                    ff = data.get("force_fast_poll")
                    if isinstance(ff, str):
                        ff = ff.lower() in ("1", "true", "yes", "on")
                    state_machine.STORE.set_override(force_phase=fp, force_fast_poll=ff)
                elif (
                    action == "save"
                    or "config" in data
                    or "phases" in data
                    or "windows" in data
                ):
                    cfg_data = data.get("config", data)
                    state_machine.STORE.save_config(cfg_data)
                else:
                    self._send_json(
                        400, {"error": "no valid schedule action or config provided"}
                    )
                    return
                invalidate_render_cache()
                self._send_json(200, state_machine.get_schedule_report())
            except state_machine.ConfigError as e:
                self._send_json(400, {"error": str(e)})
            return

        if parsed.path == "/dashboards" or parsed.path.startswith("/dashboards/"):
            if not check_control_auth(self):
                self._send_forbidden()
                return
            data = self._read_json_or_form(65536)
            if data is None:
                return
            if parsed.path.startswith("/dashboards/"):
                did = parsed.path[len("/dashboards/") :].strip().lower()
                if "/" in did:
                    self._send_empty(404)
                    return
                if did:
                    data["id"] = did
            try:
                saved = REGISTRY.save_custom_dashboard(data)
                invalidate_render_cache()
                self._send_json(200, saved.to_dict())
            except DashboardError as e:
                self._send_json(400, {"error": str(e)})
            return

        self._send_empty(404)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        client_id = self._extract_client_id(params)
        remote_ip = self._remote_ip()
        registry = get_device_registry()
        poll_interval = state_machine.get_schedule_state().poll_interval

        if parsed.path in ("/stop", "/resume", "/diag/request", "/diag/probe"):
            self._send_empty(405, extra_headers=[("Allow", "POST")])
            return

        if parsed.path in ("/healthz", "/health"):
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "foliocast",
                    "version": SERVER_VERSION,
                    "stopped": registry.global_stopped,
                },
            )
            return

        if parsed.path == "/identity":
            nonce = self.headers.get(NONCE_HEADER, "").strip()
            payload = json.dumps(
                {"service": "foliocast", "version": SERVER_VERSION}
            ).encode("utf-8")
            headers = [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(payload))),
                ("Cache-Control", "no-cache"),
            ]
            if is_valid_nonce(nonce) and _identity is not None:
                headers.extend(
                    _identity.sign_response(
                        nonce=nonce,
                        path="/identity",
                        status=200,
                        body=b"" if self.command == "HEAD" else payload,
                        headers={
                            "content-type": "application/json",
                            "content-length": str(len(payload)),
                        },
                    )
                )
            self._send_headers(200, headers)
            self._write_body(payload)
            return

        if parsed.path in ("/api/site", "/api/site/"):
            self._send_json(200, {"status": "ok", "site": SITE_STORE.get().to_dict()})
            return

        if parsed.path in ("/api/feeds", "/api/feeds/"):
            self._send_json(200, {"status": "ok", "feeds": FEED_MANAGER.list_feeds()})
            return

        if parsed.path.startswith("/api/feeds/"):
            fid = parsed.path[len("/api/feeds/") :].strip()
            feeds = FEED_MANAGER.list_feeds()
            if fid not in feeds:
                self._send_empty(404)
                return
            obs = FEED_MANAGER.fetch(fid, SITE_STORE.get(), is_mock=("mock" in params))
            self._send_json(
                200, {"id": fid, "config": feeds[fid], "observation": obs.to_dict()}
            )
            return

        if parsed.path == "/devices":
            if not check_control_auth(self):
                self._send_forbidden()
                return
            devs = registry.list_devices_dicts(poll_interval=poll_interval)
            self._send_json(200, {"devices": devs})
            return

        if parsed.path == "/schedule":
            if not check_control_auth(self):
                self._send_forbidden()
                return
            self._send_json(200, state_machine.get_schedule_report())
            return

        if parsed.path == "/mode":
            if not check_control_auth(self):
                self._send_forbidden()
                return
            target = (
                params.get("client_id", params.get("id", ["all"]))[0].strip() or "all"
            )
            self._send_json(
                200,
                {
                    "pending": registry.get_pending_mode(target),
                    "valid": list(VALID_RUN_MODES),
                },
            )
            return

        if parsed.path == "/action":
            if not check_control_auth(self):
                self._send_forbidden()
                return
            target = (
                params.get("client_id", params.get("id", ["all"]))[0].strip() or "all"
            )
            self._send_json(
                200,
                {
                    "pending": registry.get_pending_action(target),
                    "valid": list(VALID_ACTIONS),
                },
            )
            return

        if parsed.path == "/diag":
            if not check_control_auth(self):
                self._send_forbidden()
                return
            target = params.get("client_id", params.get("id", [""]))[0].strip()
            text, structured, ts = registry.get_latest_diagnostics(
                target, cache_dir=resolve_cache_dir()
            )
            if not text:
                self._send_empty(404)
                return
            if params.get("format", [""])[0] == "json" and structured:
                self._send_json(200, {"captured_at": ts, "diagnostics": structured})
                return
            safe_text = "\n".join(safe_log_lines(text, max_lines=1000))
            payload = (
                f"# diagnostics captured {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))}\n{safe_text}"
            ).encode()
            self._send_headers(
                200,
                [
                    ("Content-Type", "text/plain; charset=utf-8"),
                    ("Content-Length", str(len(payload))),
                ],
            )
            self._write_body(payload)
            return

        if parsed.path == "/dashboards":
            self._send_json(
                200, {"dashboards": [d.to_dict() for d in REGISTRY.list_all()]}
            )
            return

        if parsed.path.startswith("/dashboards/") and not parsed.path.endswith(".png"):
            sub = parsed.path[len("/dashboards/") :]
            did, action = sub.split("/", 1) if "/" in sub else (sub, "")
            spec = REGISTRY.get(did)
            if spec is None:
                self._send_empty(404)
                return
            if action == "":
                self._send_json(200, spec.to_dict())
                return
            if action == "data":
                obs_map = FEED_MANAGER.fetch_many(
                    spec.referenced_feeds(),
                    SITE_STORE.get(),
                    is_mock=("mock" in params),
                )
                self._send_json(
                    200,
                    {
                        "id": spec.id,
                        "title": spec.title,
                        "site": SITE_STORE.get().to_dict(),
                        "timestamp": time.time(),
                        "observations": {k: v.to_dict() for k, v in obs_map.items()},
                    },
                )
                return
            self._send_empty(404)
            return

        if parsed.path == "/foliocast-arm.manifest":
            info = get_valid_manifest()
            if info is None:
                self._send_empty(404)
                return
            self._send_headers(
                200,
                [
                    ("Content-Type", "application/json"),
                    ("Content-Length", str(len(info.raw))),
                    ("Cache-Control", "no-cache"),
                ],
            )
            self._write_body(info.raw)
            return

        if parsed.path == "/foliocast-arm":
            blob = load_binary()
            if blob is None:
                self._send_empty(404)
                return
            last_mod = time.strftime(
                "%a, %d %b %Y %H:%M:%S GMT", time.gmtime(blob.mtime)
            )
            if self.headers.get("If-Modified-Since") == last_mod:
                self._send_empty(304)
                return
            valid_m = get_valid_manifest()
            ota_ver = valid_m.version if valid_m is not None else SERVER_VERSION
            self._send_headers(
                200,
                [
                    ("Content-Type", "application/octet-stream"),
                    ("Content-Length", str(blob.size)),
                    ("Last-Modified", last_mod),
                    ("X-FolioCast-Version", ota_ver),
                    ("X-FolioCast-Server", format_http_url(self._local_ip(), PORT)),
                    ("X-FolioCast-SHA256", blob.sha256),
                    ("Cache-Control", "no-cache"),
                ],
            )
            self._write_body(blob.data)
            return

        is_dash_png = parsed.path == "/dashboard.png"
        is_custom_png = parsed.path.startswith("/dashboards/") and parsed.path.endswith(
            ".png"
        )
        if is_dash_png or is_custom_png:
            self._handle_dashboard_png(
                parsed, params, client_id, remote_ip, is_custom_png
            )
            return

        if parsed.path == "/favicon.ico":
            svg_bytes = FAVICON_SVG.encode("utf-8")
            self._send_headers(
                200,
                [
                    ("Content-Type", "image/svg+xml"),
                    ("Content-Length", str(len(svg_bytes))),
                    ("Cache-Control", "public, max-age=86400"),
                ],
            )
            self._write_body(svg_bytes)
            return

        if parsed.path in ("/", "/index.html"):
            current_view = params.get("view", ["auto"])[0].strip().lower()
            present = params.get("present", ["interactive"])[0].strip().lower()
            if present not in ("interactive", "idle", "dormant"):
                present = "interactive"
            screen = params.get("screen", ["pw5"])[0].strip().lower()
            if screen not in ("pw5", "scribe", "browser"):
                screen = "pw5"
            sched_state = state_machine.get_schedule_state()
            payload, csp = render_web_ui(
                version=SERVER_VERSION,
                site_dict=SITE_STORE.get().to_dict(),
                feeds_dict=FEED_MANAGER.list_feeds(),
                dashboards=[d.to_dict() for d in REGISTRY.list_all()],
                current_view=current_view,
                presentation=present,
                use_mock=("mock" in params),
                screen=screen,
                stopped=registry.global_stopped,
                phase_name=sched_state.phase,
                poll_interval=sched_state.poll_interval,
                site_error=SITE_STORE.error,
                feeds_error=FEED_STORE.error,
                schedule_error=state_machine.STORE.error,
            )
            self._send_headers(
                200,
                [
                    ("Content-Type", "text/html; charset=utf-8"),
                    ("Content-Security-Policy", csp),
                    ("X-Frame-Options", "DENY"),
                    ("X-Content-Type-Options", "nosniff"),
                    ("Content-Length", str(len(payload))),
                ],
            )
            self._write_body(payload)
            return

        self._send_empty(404)

    def _handle_dashboard_png(
        self,
        parsed: urllib.parse.ParseResult,
        params: dict[str, list[str]],
        client_id: str,
        remote_ip: str,
        is_custom_png: bool,
    ) -> None:
        nonce = self.headers.get(NONCE_HEADER, "").strip()
        registry = get_device_registry()
        is_device = self._is_client_device(params)

        if registry.is_stopped(client_id):
            resp_headers = [("Content-Length", "0")]
            if is_valid_nonce(nonce) and _identity is not None:
                resp_headers.extend(
                    _identity.sign_response(
                        nonce=nonce,
                        path=parsed.path,
                        status=205,
                        body=b"",
                        headers={"content-length": "0"},
                    )
                )
            self._send_headers(205, resp_headers)
            return

        if is_custom_png:
            did = parsed.path[len("/dashboards/") : -4].strip().lower()
            if not did or REGISTRY.get(did) is None:
                self._send_empty(404)
                return
            view_param = did
        else:
            raw_view = (
                params.get("view", [self.headers.get("X-FolioCast-View", "auto")])[0]
                .strip()
                .lower()
            )
            view_param = (
                raw_view
                if (raw_view and REGISTRY.get(raw_view) is not None)
                else "auto"
            )

        rot_str = params.get("rotate", ["90"])[0]
        try:
            rot_val = int(rot_str)
            if rot_val not in (0, 90, 180, 270):
                raise ValueError
        except ValueError:
            self._send_empty(400)
            return

        batt_raw = (
            params.get("batt", [None])[0]
            or params.get("battery", [None])[0]
            or self.headers.get("X-FolioCast-Battery")
        )
        batt_level: int | None = None
        if batt_raw is not None:
            batt_s = str(batt_raw).strip()
            if batt_s.isascii() and batt_s.isdigit():
                v = int(batt_s)
                if 0 <= v <= 100:
                    batt_level = v
        charging_raw = params.get("charging", [None])[0] or self.headers.get(
            "X-FolioCast-Charging"
        )
        is_charging = str(charging_raw).lower() in ("1", "true", "yes")

        present_param = params.get("present", [""])[0].strip().lower()
        interactive_req = present_param == "interactive"
        now = site_now()
        sched_cfg = state_machine.STORE.get()
        sched = state_machine.resolve(sched_cfg, now, interactive=interactive_req)
        is_kindle = "kindle" in params

        if present_param in ("interactive", "idle", "dormant"):
            presentation = present_param
        elif not is_kindle:
            presentation = "interactive"
        else:
            presentation = sched.presentation

        if presentation == "interactive":
            status_note = ""
        elif presentation == sched.presentation and sched.status_note:
            status_note = sched.status_note
        else:
            status_note = state_machine.phase_note(sched_cfg, presentation, now)

        render_view = (
            sched.view if (view_param == "auto" and sched.view) else view_param
        )
        avail_views = list(sched.views)
        use_mock = "mock" in params

        panel_w, panel_h = 0, 0
        if is_kindle:
            land_w, land_h = PW5_LANDSCAPE
            if "w" in params and "h" in params:
                land_w, land_h = sanitize_kindle_panel(params["w"][0], params["h"][0])
            panel_w, panel_h = land_w, land_h
            logical_w = WIDTH
            logical_h = max(1, int(round(logical_w * land_h / land_w)))
            scale = native_render_scale(land_w, land_h, logical_w)
            img_bytes, etag, resolved_view = render_cached_dashboard(
                view=render_view,
                use_mock=use_mock,
                allow_realtime=sched.realtime,
                batt_level=batt_level,
                is_charging=is_charging,
                width=logical_w,
                height=logical_h,
                scale=scale,
                presentation=presentation,
                status_note=status_note,
                available_views=avail_views,
                is_kindle=True,
                panel_size=(land_w, land_h),
                rotation=rot_val,
                now=now,
            )
        else:
            img_bytes, etag, resolved_view = render_cached_dashboard(
                view=render_view,
                use_mock=use_mock,
                allow_realtime=sched.realtime,
                batt_level=batt_level,
                is_charging=is_charging,
                width=WIDTH,
                height=HEIGHT,
                scale=1.0,
                presentation=presentation,
                status_note=status_note,
                available_views=avail_views,
                now=now,
            )

        client_mode = self.headers.get("X-FolioCast-Mode", "").strip()
        if (client_id != "default" or is_device) and self.command != "HEAD":
            registry.update_telemetry(
                client_id=client_id,
                remote_ip=remote_ip,
                battery=float(batt_level) if batt_level is not None else None,
                charging=is_charging if charging_raw is not None else None,
                client_mode=client_mode,
                client_version=self.headers.get(
                    "X-FolioCast-Client-Version", ""
                ).strip(),
                firmware_version=self.headers.get("X-FolioCast-Firmware", "").strip(),
                panel_width=panel_w,
                panel_height=panel_h,
                poll_interval=sched.poll_interval,
            )

        diag_header = ""
        mode_header = ""
        action_header = ""
        if is_device and self.command != "HEAD":
            action_header = registry.pop_action(client_id)
            diag_header = registry.pop_diag(client_id)
            rec = registry.get_device(client_id)
            tgt = (
                rec.target_mode
                if (rec and rec.target_mode)
                else registry.default_target_mode
            )
            if tgt and client_mode != tgt:
                mode_header = tgt

        common_headers: list[tuple[str, str]] = [
            ("ETag", etag),
            ("X-FolioCast-Poll-Interval", str(sched.poll_interval)),
            ("X-FolioCast-Brightness", str(sched.lighting.brightness)),
            ("X-FolioCast-Warmth", str(sched.lighting.warmth)),
            ("X-FolioCast-Presentation", presentation),
            ("X-FolioCast-Server", format_http_url(self._local_ip(), PORT)),
            ("X-FolioCast-Resolved-View", resolved_view),
            ("X-FolioCast-View", view_param),
            (
                "X-FolioCast-Policy",
                state_machine.format_policy_header(sched, sched_cfg),
            ),
        ]
        valid_m = get_valid_manifest()
        if valid_m is not None:
            common_headers.append(("X-FolioCast-Version", valid_m.version))
            common_headers.append(("X-FolioCast-SHA256", valid_m.sha256))
        if diag_header:
            common_headers.append(("X-FolioCast-Diag", diag_header))
        if mode_header:
            common_headers.append(("X-FolioCast-Mode", mode_header))
        if action_header:
            common_headers.append(("X-FolioCast-Action", action_header))

        if self.headers.get("If-None-Match") == etag:
            resp_304 = list(common_headers) + [("Content-Length", "0")]
            if is_valid_nonce(nonce) and _identity is not None:
                resp_304.extend(
                    _identity.sign_response(
                        nonce=nonce,
                        path=parsed.path,
                        status=304,
                        body=b"",
                        headers={k.lower(): v for k, v in resp_304},
                    )
                )
            self._send_headers(304, resp_304)
            return

        full_headers = (
            [("Content-Type", "image/png"), ("Content-Length", str(len(img_bytes)))]
            + common_headers
            + [("Cache-Control", "no-cache, no-store, must-revalidate")]
        )
        if is_valid_nonce(nonce) and _identity is not None:
            full_headers.extend(
                _identity.sign_response(
                    nonce=nonce,
                    path=parsed.path,
                    status=200,
                    body=b"" if self.command == "HEAD" else img_bytes,
                    headers={k.lower(): v for k, v in full_headers},
                )
            )
        self._send_headers(200, full_headers)
        self._write_body(img_bytes)

    def log_message(self, format: str, *args: Any) -> None:
        if "Request timed out" in format:
            return
        try:
            msg = format % args if args else format
        except Exception:
            msg = " ".join(str(a) for a in args) if args else format
        if ("GET /healthz " in msg or "GET /health " in msg) and '" 200 ' in msg:
            return
        safe_lines = safe_log_lines(redact(msg), max_lines=1)
        clean = safe_lines[0] if safe_lines else ""
        print(f"[Server] {self.address_string()} - {clean}")


class FolioCastHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with daemon worker threads for clean SIGTERM shutdown."""

    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(
            exc,
            (
                ConnectionResetError,
                BrokenPipeError,
                ConnectionAbortedError,
                TimeoutError,
            ),
        ):
            return
        super().handle_error(request, client_address)


def _install_shutdown_signals(httpd: ThreadingHTTPServer) -> None:
    """Registers SIGTERM/SIGINT handlers to trigger clean httpd.shutdown()."""

    def _handle_signal(signum: int, _frame: Any) -> None:
        sig_name = (
            signal.Signals(signum).name
            if signum in signal.Signals._value2member_map_
            else str(signum)
        )
        print(f"\nReceived {sig_name}, shutting down server...")
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_signal)


if __name__ == "__main__":  # pragma: no cover
    httpd = FolioCastHTTPServer(("", PORT), DashboardHandler)
    _install_shutdown_signals(httpd)
    local_ip = get_local_ip() or "localhost"
    print("==================================================")
    print(f"  FolioCast Server v{SERVER_VERSION} on Port {PORT}")
    print(f"  Local View:      http://localhost:{PORT}")
    print(f"  Kindle Endpoint: http://{local_ip}:{PORT}/dashboard.png?kindle=pw5")
    print(
        f"  Auto-Discovery:  UDP Port {DISCOVERY_PORT} & mDNS (_foliocast._tcp.local.)"
    )
    print(f"  Identity status: {_identity_status}")
    print(f"  Control token:   {CONTROL_TOKEN}")
    print("==================================================")

    start_discovery_responder(http_port=PORT, version=SERVER_VERSION)
    zc, mdns_info = start_mdns_advertiser(http_port=PORT, version=SERVER_VERSION)
    threading.Thread(target=FEED_MANAGER.warm_up, daemon=True).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
    finally:
        if zc and mdns_info:
            try:
                zc.unregister_service(mdns_info)
                zc.close()
            except Exception:
                pass
        httpd.server_close()
