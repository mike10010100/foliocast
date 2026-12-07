"""Site configuration (pure geographic identity) for FolioCast v2.

Decouples physical location (coordinates, name, city, state, country, units,
timezone) from transit agencies, bus routes, and micromobility feeds.
"""

import errno
import json
import math
import os
import threading
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from paths import resolve_cache_dir, resolve_site_config_path

CONFIG_VERSION = 2
DEFAULT_LATITUDE = 40.7371
DEFAULT_LONGITUDE = -74.0305
DEFAULT_NAME = "Hoboken City Hall"
DEFAULT_ADDRESS = "94 Washington St"
DEFAULT_CITY = "Hoboken"
DEFAULT_STATE = "NJ"
DEFAULT_COUNTRY = "US"
DEFAULT_UNITS = "imperial"
DEFAULT_TIMEZONE = "America/New_York"

VALID_UNITS = ("imperial", "metric")
MAX_CONFIG_BYTES = 64 * 1024
MAX_STR_LEN = 120

_ALLOWED_KEYS = (
    "version",
    "name",
    "address",
    "city",
    "state",
    "country",
    "latitude",
    "longitude",
    "units",
    "timezone",
)


class SiteConfigError(ValueError):
    """Raised when a site configuration document is invalid."""


class SiteStorageError(SiteConfigError):
    """Raised when persisting site configuration fails."""


def _is_read_only_error(err: OSError) -> bool:
    if isinstance(err, PermissionError):
        return True
    if err.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return True
    msg = str(err).lower()
    return "read-only" in msg or "permission denied" in msg


@dataclass(frozen=True)
class SiteConfig:
    """Validated geographic site configuration shared by feeds and widgets."""

    name: str = DEFAULT_NAME
    address: str = DEFAULT_ADDRESS
    city: str = DEFAULT_CITY
    state: str = DEFAULT_STATE
    country: str = DEFAULT_COUNTRY
    latitude: float = DEFAULT_LATITUDE
    longitude: float = DEFAULT_LONGITUDE
    units: str = DEFAULT_UNITS
    timezone: str = DEFAULT_TIMEZONE
    version: int = CONFIG_VERSION

    @property
    def display_region(self) -> str:
        if self.city and self.state:
            return f"{self.city}, {self.state}"
        if self.city and self.country:
            return f"{self.city}, {self.country}"
        if self.city:
            return self.city
        return self.name

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "name": self.name,
            "address": self.address,
            "city": self.city,
            "state": self.state,
            "country": self.country,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "units": self.units,
            "timezone": self.timezone,
        }


def default_site_config() -> SiteConfig:
    return SiteConfig()


def _as_str(value: Any, max_len: int, where: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise SiteConfigError(f"{where}: expected a string")
    stripped = value.strip()
    if not stripped and not allow_empty:
        raise SiteConfigError(f"{where}: must not be empty")
    if len(stripped) > max_len:
        raise SiteConfigError(f"{where}: must be at most {max_len} characters")
    if any(ord(c) < 32 for c in stripped):
        raise SiteConfigError(f"{where}: contains unprintable characters")
    return stripped


def _as_float(value: Any, lo: float, hi: float, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SiteConfigError(f"{where}: expected a number")
    val = float(value)
    if math.isnan(val) or math.isinf(val):
        raise SiteConfigError(f"{where}: must be a finite number")
    if not (lo <= val <= hi):
        raise SiteConfigError(f"{where}: must be between {lo} and {hi}")
    return val


def parse_site_config(data: Any, base: Optional[SiteConfig] = None) -> SiteConfig:
    """Validates a v2 site JSON object and merges onto base."""
    base = base or default_site_config()
    if not isinstance(data, dict):
        raise SiteConfigError("site: expected a JSON object")
    unknown = sorted(set(data) - set(_ALLOWED_KEYS))
    if unknown:
        raise SiteConfigError(f"site: unknown key(s) {', '.join(unknown)}")

    version = data.get("version", CONFIG_VERSION)
    if isinstance(version, bool) or version != CONFIG_VERSION:
        raise SiteConfigError(
            f"site.version: only version {CONFIG_VERSION} is supported"
        )

    name = _as_str(data["name"], MAX_STR_LEN, "name") if "name" in data else base.name
    address = (
        _as_str(data["address"], 200, "address", allow_empty=True)
        if "address" in data
        else base.address
    )
    city = (
        _as_str(data["city"], MAX_STR_LEN, "city", allow_empty=True)
        if "city" in data
        else base.city
    )
    state = (
        _as_str(data["state"], 50, "state", allow_empty=True)
        if "state" in data
        else base.state
    )
    country = (
        _as_str(data["country"], 50, "country", allow_empty=True)
        if "country" in data
        else base.country
    )
    latitude = (
        _as_float(data["latitude"], -90.0, 90.0, "latitude")
        if "latitude" in data
        else base.latitude
    )
    longitude = (
        _as_float(data["longitude"], -180.0, 180.0, "longitude")
        if "longitude" in data
        else base.longitude
    )
    units = base.units
    if "units" in data:
        u = _as_str(data["units"], 16, "units").lower()
        if u not in VALID_UNITS:
            raise SiteConfigError(f"units: expected one of {', '.join(VALID_UNITS)}")
        units = u
    timezone = (
        _as_str(data["timezone"], 64, "timezone")
        if "timezone" in data
        else base.timezone
    )
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as e:
        raise SiteConfigError(f"timezone: invalid IANA timezone {timezone!r}") from e
    return replace(
        base,
        name=name,
        address=address,
        city=city,
        state=state,
        country=country,
        latitude=latitude,
        longitude=longitude,
        units=units,
        timezone=timezone,
        version=CONFIG_VERSION,
    )


def _env(env: Mapping[str, str], name: str) -> str:
    return str(env.get(name, "") or "").strip()


def apply_env_overrides(
    cfg: SiteConfig, env: Mapping[str, str]
) -> tuple[SiteConfig, list[str]]:
    """Applies FOLIOCAST_SITE_* environment overrides onto cfg."""
    warnings: list[str] = []
    updates: dict[str, Any] = {}

    for env_key, field_name, lo, hi in (
        ("FOLIOCAST_SITE_LATITUDE", "latitude", -90.0, 90.0),
        ("FOLIOCAST_SITE_LONGITUDE", "longitude", -180.0, 180.0),
    ):
        raw = _env(env, env_key)
        if not raw:
            continue
        try:
            val = float(raw)
            if math.isnan(val) or math.isinf(val) or not (lo <= val <= hi):
                warnings.append(f"{env_key} {raw!r} outside {lo}..{hi}; ignored")
            else:
                updates[field_name] = val
        except ValueError:
            warnings.append(f"{env_key} {raw!r} not a valid float; ignored")

    for env_key, field_name, limit in (
        ("FOLIOCAST_SITE_NAME", "name", MAX_STR_LEN),
        ("FOLIOCAST_SITE_ADDRESS", "address", 200),
        ("FOLIOCAST_SITE_CITY", "city", MAX_STR_LEN),
        ("FOLIOCAST_SITE_STATE", "state", 50),
        ("FOLIOCAST_SITE_COUNTRY", "country", 50),
    ):
        raw = _env(env, env_key)
        if raw and not any(ord(c) < 32 for c in raw):
            updates[field_name] = raw[:limit]

    tz_raw = _env(env, "FOLIOCAST_SITE_TIMEZONE")
    if tz_raw:
        try:
            ZoneInfo(tz_raw)
            updates["timezone"] = tz_raw
        except (ZoneInfoNotFoundError, KeyError, ValueError):
            warnings.append(f"FOLIOCAST_SITE_TIMEZONE {tz_raw!r} invalid; ignored")

    units_raw = _env(env, "FOLIOCAST_SITE_UNITS").lower()
    if units_raw:
        if units_raw in VALID_UNITS:
            updates["units"] = units_raw
        else:
            warnings.append(f"FOLIOCAST_SITE_UNITS {units_raw!r} invalid; ignored")

    if updates:
        cfg = replace(cfg, **updates)
    return cfg, warnings


def load_site_config(
    path: Optional[str], env: Mapping[str, str]
) -> tuple[SiteConfig, list[str]]:
    cfg = default_site_config()
    if path and os.path.exists(path):
        try:
            with open(path, "rb") as f:
                raw = f.read(MAX_CONFIG_BYTES + 1)
        except OSError as e:
            raise SiteConfigError(f"cannot read {path}: {e}") from e
        if len(raw) > MAX_CONFIG_BYTES:
            raise SiteConfigError(f"{path} is larger than {MAX_CONFIG_BYTES} bytes")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise SiteConfigError(f"{path} is not valid JSON: {e}") from e
        cfg = parse_site_config(data, cfg)
    return apply_env_overrides(cfg, env)


class SiteConfigStore:
    """Thread-safe hot-reloading store for SiteConfig with change generation."""

    def __init__(
        self,
        path: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        log: Any = print,
    ) -> None:
        self.env: Mapping[str, str] = dict(os.environ if env is None else env)
        if path is None:
            path = _env(self.env, "SITE_CONFIG") or resolve_site_config_path()
        self.primary_path = path
        self.path = path
        self._log = log
        self._lock = threading.RLock()
        self._stamp: Any = object()
        self._config, _ = apply_env_overrides(default_site_config(), self.env)
        self.source = "built-in defaults"
        self.error = ""
        self.generation = 0
        self.get()

    def _file_stamp(self) -> Optional[tuple[int, int]]:
        try:
            st = os.stat(self.path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def get(self) -> SiteConfig:
        stamp = self._file_stamp()
        with self._lock:
            if stamp == self._stamp:
                return self._config
            self._stamp = stamp
            if stamp is None:
                self._config, _ = apply_env_overrides(default_site_config(), self.env)
                self.source = "built-in defaults"
                self.error = ""
                self.generation += 1
                return self._config
            try:
                cfg, warnings = load_site_config(self.path, self.env)
            except SiteConfigError as e:
                self.error = str(e)
                self._log(f"[Site] rejected {self.path}: {e}; keeping {self.source}.")
                return self._config
            self._config = cfg
            self.error = ""
            self.source = self.path
            self.generation += 1
            for w in warnings:
                self._log(f"[Site] warning: {w}")
            self._log(f"[Site] loaded site configuration from {self.source}.")
            return self._config

    def save_config(
        self, data: dict[str, Any], target_path: Optional[str] = None
    ) -> tuple[SiteConfig, list[str]]:
        with self._lock:
            new_cfg = parse_site_config(data, base=self._config)
            raw = json.dumps(new_cfg.to_dict(), indent=2).encode("utf-8") + b"\n"
            target = target_path or self.path
            written_path = target

            def _atomic_write(dest: str) -> None:
                parent = os.path.dirname(os.path.abspath(dest))
                os.makedirs(parent, exist_ok=True)
                tmp = (
                    dest
                    + f".tmp.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}"
                )
                try:
                    with open(tmp, "wb") as f:
                        f.write(raw)
                        f.flush()
                        try:
                            os.fsync(f.fileno())
                        except OSError:
                            pass
                    os.replace(tmp, dest)
                finally:
                    if os.path.exists(tmp):
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass

            try:
                _atomic_write(target)
            except OSError as err:
                if not _is_read_only_error(err):
                    raise SiteStorageError(
                        f"failed to write site config to {target}: {err}"
                    ) from err
                fallback = os.path.join(resolve_cache_dir(), "site.json")
                if os.path.abspath(fallback) == os.path.abspath(target):
                    raise SiteStorageError(
                        f"failed to write site config to {target}: {err}"
                    ) from err
                try:
                    _atomic_write(fallback)
                    written_path = fallback
                    self._log(
                        f"[Site] target {target} not writable ({err}); saved to {fallback}"
                    )
                except OSError as fallback_err:
                    raise SiteStorageError(
                        f"failed to write site config to {target} ({err}) and fallback {fallback} ({fallback_err})"
                    ) from fallback_err

            self.path = written_path
            self.source = written_path
            self.error = ""
            self._stamp = self._file_stamp()
            cfg, warnings = apply_env_overrides(new_cfg, self.env)
            self._config = cfg
            self.generation += 1
            for w in warnings:
                self._log(f"[Site] warning: {w}")
            self._log(f"[Site] saved site configuration to {self.source}.")
            return self._config, warnings

    def reset_to_default(self) -> tuple[SiteConfig, list[str]]:
        return self.save_config(default_site_config().to_dict())

    def reset(self) -> None:
        with self._lock:
            self.path = self.primary_path
            self._stamp = object()
            self._config, _ = apply_env_overrides(default_site_config(), self.env)
            self.source = "built-in defaults"
            self.error = ""
            self.generation += 1
        self.get()


SITE_STORE = SiteConfigStore()


def get_site_config() -> SiteConfig:
    return SITE_STORE.get()


def site_timezone(site: Optional[SiteConfig] = None) -> ZoneInfo | None:
    """Returns ZoneInfo for the active site's configured IANA timezone."""
    cfg = site or SITE_STORE.get()
    try:
        return ZoneInfo(cfg.timezone)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return None


def site_now(site: Optional[SiteConfig] = None) -> datetime:
    """Returns the current timezone-aware datetime in the site's configured timezone."""
    tz = site_timezone(site)
    return datetime.now(tz) if tz is not None else datetime.now()


def save_site_config(
    data: dict[str, Any], target_path: Optional[str] = None
) -> SiteConfig:
    cfg, _ = SITE_STORE.save_config(data, target_path=target_path)
    return cfg


def reset_site_config() -> SiteConfig:
    cfg, _ = SITE_STORE.reset_to_default()
    return cfg
