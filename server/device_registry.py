"""Fleet device registry and per-device command queue for FolioCast v2."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from collections import deque
from typing import Any

logger = logging.getLogger(__name__)

MAX_REGISTERED_DEVICES = int(os.environ.get("FOLIOCAST_MAX_DEVICES", "64"))
MAX_LOG_FILE_SIZE = 512 * 1024
MAX_DIAG_FILE_SIZE = 512 * 1024


def sanitize_client_id(client_id: Any) -> str:
    """Sanitizes client_id to [a-zA-Z0-9_-]{1,64}, falling back to 'default'."""
    if client_id is None:
        return "default"
    cleaned = re.sub(r"[^a-zA-Z0-9_\-]", "", str(client_id).strip())
    return cleaned[:64] if cleaned else "default"


class DeviceRecord:
    """Single source of truth for one registered FolioCast e-ink device."""

    def __init__(
        self,
        client_id: str,
        remote_ip: str = "",
        last_seen: float = 0.0,
        battery: float | None = None,
        charging: bool | None = None,
        client_mode: str = "",
        client_version: str = "",
        firmware_version: str = "",
        panel_width: int = 0,
        panel_height: int = 0,
        pending_action: str = "",
        pending_diag: str = "",
        target_mode: str = "",
        stopped: bool = False,
        recent_logs: deque[str] | None = None,
        last_diagnostics_text: str = "",
        last_diagnostics_data: dict[str, Any] | None = None,
        last_diagnostics_time: float = 0.0,
        last_poll_interval: float = 0.0,
    ) -> None:
        self.client_id = sanitize_client_id(client_id)
        self.remote_ip = remote_ip
        self.last_seen = float(last_seen)
        self.battery = float(battery) if battery is not None else None
        self.charging = bool(charging) if charging is not None else None
        self.client_mode = client_mode
        self.client_version = client_version
        self.firmware_version = firmware_version
        self.panel_width = int(panel_width)
        self.panel_height = int(panel_height)
        self.pending_action = pending_action
        self.pending_diag = pending_diag
        self.target_mode = target_mode
        self.stopped = bool(stopped)
        self.recent_logs: deque[str] = (
            recent_logs if recent_logs is not None else deque(maxlen=200)
        )
        self.last_diagnostics_text = last_diagnostics_text
        self.last_diagnostics_data: dict[str, Any] = dict(last_diagnostics_data or {})
        self.last_diagnostics_time = float(last_diagnostics_time)
        self.last_poll_interval = float(last_poll_interval)

    def is_online(self, poll_interval: float = 60.0) -> bool:
        if self.last_seen <= 0.0:
            return False
        effective = max(float(poll_interval), self.last_poll_interval)
        cutoff = max(120.0, 2.5 * effective)
        return (time.time() - self.last_seen) < cutoff

    def to_dict(self, poll_interval: float = 60.0) -> dict[str, Any]:
        online = self.is_online(poll_interval=poll_interval)
        return {
            "client_id": self.client_id,
            "remote_ip": self.remote_ip,
            "last_seen": self.last_seen,
            "battery": self.battery,
            "charging": self.charging,
            "client_mode": self.client_mode,
            "client_version": self.client_version,
            "firmware_version": self.firmware_version,
            "panel_width": self.panel_width,
            "panel_height": self.panel_height,
            "pending_action": self.pending_action,
            "pending_diag": self.pending_diag,
            "target_mode": self.target_mode,
            "stopped": self.stopped,
            "recent_logs": list(self.recent_logs),
            "last_diagnostics_text": self.last_diagnostics_text,
            "last_diagnostics_data": dict(self.last_diagnostics_data),
            "last_diagnostics_time": self.last_diagnostics_time,
            "online": online,
            "status": "online" if online else "offline",
        }


class DeviceRegistry:
    """Thread-safe fleet registry and per-device command queue manager."""

    def __init__(
        self,
        max_devices: int = MAX_REGISTERED_DEVICES,
        default_mode: str = "",
    ) -> None:
        self._lock = threading.RLock()
        self._io_lock = threading.Lock()
        self._devices: dict[str, DeviceRecord] = {}
        self.max_devices = max(1, max_devices)
        self.default_target_mode = default_mode
        self.global_stopped = False
        self._cache_dir = ""

    def _evict_one_locked(self, poll_interval: float = 60.0) -> str:
        offline = [
            d
            for d in self._devices.values()
            if d.client_id != "default" and not d.is_online(poll_interval)
        ]
        pool = offline or [
            d for d in self._devices.values() if d.client_id != "default"
        ]
        if pool:
            evict = min(pool, key=lambda d: d.last_seen)
            del self._devices[evict.client_id]
            logger.info(
                "Evicted device %s (limit %d)", evict.client_id, self.max_devices
            )
            return evict.client_id
        return ""

    def get_or_register(
        self,
        client_id: str,
        remote_ip: str = "",
        poll_interval: float = 60.0,
    ) -> DeviceRecord:
        safe_id = sanitize_client_id(client_id)
        evicted_id = ""
        cache_dir = ""
        with self._lock:
            if safe_id not in self._devices:
                if len(self._devices) >= self.max_devices:
                    evicted_id = self._evict_one_locked(poll_interval=poll_interval)
                    cache_dir = self._cache_dir
                self._devices[safe_id] = DeviceRecord(
                    client_id=safe_id,
                    remote_ip=remote_ip,
                    target_mode=self.default_target_mode,
                    stopped=self.global_stopped,
                )
            elif remote_ip:
                self._devices[safe_id].remote_ip = remote_ip
            rec = self._devices[safe_id]
        if evicted_id and cache_dir:
            with self._io_lock:
                shutil.rmtree(
                    os.path.join(cache_dir, "devices", evicted_id), ignore_errors=True
                )
        return rec

    def get_device(self, client_id: str) -> DeviceRecord | None:
        safe_id = sanitize_client_id(client_id)
        with self._lock:
            return self._devices.get(safe_id)

    def is_stopped(self, client_id: str) -> bool:
        with self._lock:
            rec = self._devices.get(sanitize_client_id(client_id))
            if rec is not None:
                return rec.stopped
            return self.global_stopped

    def set_stopped(self, client_id_or_all: str, stopped: bool) -> None:
        with self._lock:
            target = (client_id_or_all or "").strip()
            if not target or target.lower() == "all":
                self.global_stopped = stopped
                for rec in self._devices.values():
                    rec.stopped = stopped
            else:
                rec = self.get_or_register(target)
                rec.stopped = stopped

    def update_telemetry(
        self,
        client_id: str,
        remote_ip: str = "",
        battery: float | None = None,
        charging: bool | str | None = None,
        client_mode: str = "",
        client_version: str = "",
        firmware_version: str = "",
        panel_width: int = 0,
        panel_height: int = 0,
        poll_interval: float = 60.0,
    ) -> DeviceRecord:
        safe_id = sanitize_client_id(client_id)
        with self._lock:
            rec = self.get_or_register(
                safe_id, remote_ip=remote_ip, poll_interval=poll_interval
            )
            rec.last_seen = time.time()
            if poll_interval > 0:
                rec.last_poll_interval = float(poll_interval)
            if remote_ip:
                rec.remote_ip = remote_ip
            if battery is not None:
                try:
                    rec.battery = float(battery)
                except (ValueError, TypeError):
                    pass
            if charging is not None:
                if isinstance(charging, str):
                    rec.charging = charging.lower() in ("1", "true", "yes")
                else:
                    rec.charging = bool(charging)
            if client_mode:
                rec.client_mode = client_mode
            if client_version:
                rec.client_version = client_version
            if firmware_version:
                rec.firmware_version = firmware_version
            if panel_width > 0:
                rec.panel_width = int(panel_width)
            if panel_height > 0:
                rec.panel_height = int(panel_height)
            return rec

    def _targets_locked(self, client_id_or_all: str) -> list[DeviceRecord]:
        target = (client_id_or_all or "").strip()
        if not target or target.lower() == "all":
            if not self._devices:
                return [self.get_or_register("default")]
            return list(self._devices.values())
        return [self.get_or_register(target)]

    def set_action(self, client_id_or_all: str, action: str) -> None:
        with self._lock:
            for rec in self._targets_locked(client_id_or_all):
                rec.pending_action = action

    def pop_action(self, client_id: str) -> str:
        safe_id = sanitize_client_id(client_id)
        with self._lock:
            rec = self._devices.get(safe_id)
            if rec is None:
                return ""
            action = rec.pending_action
            rec.pending_action = ""
            return action

    def set_diag(self, client_id_or_all: str, diag_mode: str) -> None:
        with self._lock:
            for rec in self._targets_locked(client_id_or_all):
                rec.pending_diag = diag_mode

    def pop_diag(self, client_id: str) -> str:
        safe_id = sanitize_client_id(client_id)
        with self._lock:
            rec = self._devices.get(safe_id)
            if rec is None:
                return ""
            diag = rec.pending_diag
            rec.pending_diag = ""
            return diag

    def set_mode(self, client_id_or_all: str, mode: str) -> None:
        with self._lock:
            target = (client_id_or_all or "").strip()
            if not target or target.lower() == "all":
                self.default_target_mode = mode
            for rec in self._targets_locked(client_id_or_all):
                rec.target_mode = mode

    def get_pending_mode(self, client_id_or_all: str) -> str:
        with self._lock:
            target = (client_id_or_all or "").strip()
            if not target or target.lower() == "all":
                return self.default_target_mode
            rec = self._devices.get(sanitize_client_id(target))
            return rec.target_mode if rec else ""

    def get_pending_action(self, client_id_or_all: str) -> str:
        with self._lock:
            target = (client_id_or_all or "").strip()
            if not target or target.lower() == "all":
                for d in self._devices.values():
                    if d.pending_action:
                        return d.pending_action
                return ""
            rec = self._devices.get(sanitize_client_id(target))
            return rec.pending_action if rec else ""

    def save_diagnostics(
        self,
        client_id: str,
        text: str,
        cache_dir: str,
        structured: dict[str, Any] | None = None,
    ) -> None:
        safe_id = sanitize_client_id(client_id)
        bounded = text[:MAX_DIAG_FILE_SIZE]
        struct_copy = dict(structured or {})
        now = time.time()
        with self._lock:
            self._cache_dir = cache_dir
            rec = self.get_or_register(safe_id)
            rec.last_diagnostics_text = bounded
            rec.last_diagnostics_data = struct_copy
            rec.last_diagnostics_time = now
        with self._io_lock:
            try:
                dev_dir = os.path.join(cache_dir, "devices", safe_id)
                os.makedirs(dev_dir, exist_ok=True)
                with open(
                    os.path.join(dev_dir, "diagnostics.txt"), "w", encoding="utf-8"
                ) as f:
                    f.write(bounded)
                if struct_copy:
                    with open(
                        os.path.join(dev_dir, "diagnostics.json"), "w", encoding="utf-8"
                    ) as f:
                        json.dump(struct_copy, f, indent=2)
            except OSError as e:
                logger.warning("Failed to save diagnostics for %s: %s", safe_id, e)

    @staticmethod
    def _read_persisted_diag(dev_dir: str) -> tuple[str, dict[str, Any], float]:
        txt_path = os.path.join(dev_dir, "diagnostics.txt")
        if not os.path.isfile(txt_path):
            return "", {}, 0.0
        try:
            mtime = os.path.getmtime(txt_path)
            with open(txt_path, encoding="utf-8", errors="replace") as f:
                text = f.read(MAX_DIAG_FILE_SIZE)
        except OSError:
            return "", {}, 0.0
        structured: dict[str, Any] = {}
        json_path = os.path.join(dev_dir, "diagnostics.json")
        if os.path.isfile(json_path):
            try:
                with open(json_path, encoding="utf-8") as f:
                    parsed = json.load(f)
                if isinstance(parsed, dict):
                    structured = parsed
            except (OSError, ValueError):
                pass
        return text, structured, mtime

    def get_latest_diagnostics(
        self, client_id: str = "", cache_dir: str = ""
    ) -> tuple[str, dict[str, Any], float]:
        target = client_id.strip()
        with self._lock:
            effective_cache = cache_dir or self._cache_dir
            if target and target.lower() != "all":
                rec = self._devices.get(sanitize_client_id(target))
                if rec and rec.last_diagnostics_text:
                    return (
                        rec.last_diagnostics_text,
                        dict(rec.last_diagnostics_data),
                        rec.last_diagnostics_time,
                    )
            else:
                with_diag = [
                    d for d in self._devices.values() if d.last_diagnostics_text
                ]
                if with_diag:
                    latest = max(with_diag, key=lambda d: d.last_diagnostics_time)
                    return (
                        latest.last_diagnostics_text,
                        dict(latest.last_diagnostics_data),
                        latest.last_diagnostics_time,
                    )

        if not effective_cache:
            return "", {}, 0.0
        devices_root = os.path.join(effective_cache, "devices")
        if not os.path.isdir(devices_root):
            return "", {}, 0.0
        with self._io_lock:
            if target and target.lower() != "all":
                return self._read_persisted_diag(
                    os.path.join(devices_root, sanitize_client_id(target))
                )
            best: tuple[str, dict[str, Any], float] = ("", {}, 0.0)
            try:
                entries = sorted(os.listdir(devices_root))
            except OSError:
                return "", {}, 0.0
            for entry in entries:
                cand = self._read_persisted_diag(os.path.join(devices_root, entry))
                if cand[0] and cand[2] > best[2]:
                    best = cand
            return best

    def append_log(self, client_id: str, text: str, cache_dir: str) -> None:
        safe_id = sanitize_client_id(client_id)
        bounded = text[:65536]
        with self._lock:
            self._cache_dir = cache_dir
            rec = self.get_or_register(safe_id)
            rec.last_seen = time.time()
            lines = bounded.splitlines() or ([bounded] if bounded else [])
            for line in lines:
                rec.recent_logs.append(line)
        with self._io_lock:
            try:
                dev_dir = os.path.join(cache_dir, "devices", safe_id)
                os.makedirs(dev_dir, exist_ok=True)
                log_path = os.path.join(dev_dir, "client.log")
                if (
                    os.path.isfile(log_path)
                    and os.path.getsize(log_path) > MAX_LOG_FILE_SIZE
                ):
                    keep = MAX_LOG_FILE_SIZE // 2
                    with open(log_path, "rb") as f:
                        f.seek(-keep, os.SEEK_END)
                        tail = f.read()
                    nl = tail.find(b"\n")
                    if nl != -1:
                        tail = tail[nl + 1 :]
                    with open(log_path, "wb") as f:
                        f.write(tail)
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(bounded if bounded.endswith("\n") else bounded + "\n")
            except OSError as e:
                logger.warning("Failed to append log for %s: %s", safe_id, e)

    def list_devices(self) -> list[DeviceRecord]:
        with self._lock:
            return sorted(
                self._devices.values(), key=lambda d: d.last_seen, reverse=True
            )

    def list_devices_dicts(self, poll_interval: float = 60.0) -> list[dict[str, Any]]:
        """Thread-safe snapshot of all registered devices as JSON-ready dicts."""
        with self._lock:
            ordered = sorted(
                self._devices.values(), key=lambda d: d.last_seen, reverse=True
            )
            return [d.to_dict(poll_interval=poll_interval) for d in ordered]

    def clear(self) -> None:
        with self._lock:
            self._devices.clear()
            self.global_stopped = False
            self.default_target_mode = ""


_global_registry: DeviceRegistry | None = None
_registry_lock = threading.Lock()


def get_device_registry() -> DeviceRegistry:
    global _global_registry
    if _global_registry is None:
        with _registry_lock:
            if _global_registry is None:
                _global_registry = DeviceRegistry()
    return _global_registry


def reset_device_registry() -> DeviceRegistry:
    global _global_registry
    with _registry_lock:
        _global_registry = DeviceRegistry()
        return _global_registry
