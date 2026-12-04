"""FeedConfigStore and demand-driven FeedManager for FolioCast v2.

Single owner of all stateful feed provider instances across the server:
- Loads & hot-reloads config/feeds.json (version 2) with atomic save + read-only fallback.
- Provides first-party default feeds (NJ Transit Bus, NJ Transit Rail, Citi Bike, Open-Meteo, System)
  when feeds.json is absent, while supporting arbitrary external GTFS, GBFS, HTTP/JSON, and static feeds.
- Demand-driven fetching: only queries feeds referenced by the rendered dashboard.
- Auto-invalidates caches whenever SiteConfigStore or FeedConfigStore generation increments.
"""

from __future__ import annotations

import datetime
import errno
import json
import os
import re
import threading
import uuid
from typing import Any

from observations import STATUS_ERROR, Observation
from paths import resolve_cache_dir, resolve_feeds_config_path
from providers import FeedProvider, is_valid_http_url
from providers.citibike_nyc import CitiBikeNYCProvider
from providers.gbfs_generic import GenericGBFSProvider
from providers.gtfs_generic import GenericGTFSProvider
from providers.http_json import (
    HttpJsonFeedProvider,
    StaticFeedProvider,
    SystemFeedProvider,
)
from providers.njt_bus import NJTransitBusProvider
from providers.njt_rail import NJTransitRailProvider
from providers.path_rail import PATHRailProvider
from providers.weather_openmeteo import OpenMeteoWeatherProvider
from site_config import SITE_STORE, SiteConfig

CONFIG_VERSION = 2
MAX_CONFIG_BYTES = 256 * 1024
_FEED_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")

SUPPORTED_FEED_TYPES = (
    "gtfs",
    "gbfs",
    "open_meteo",
    "njt_bus",
    "njt_rail",
    "path_rail",
    "citibike_nyc",
    "http_json",
    "static",
    "system",
)


class FeedConfigError(ValueError):
    """Raised when a feeds.json document is malformed."""


class FeedStorageError(FeedConfigError):
    """Raised when saving feeds.json fails."""


def _is_read_only_error(err: OSError) -> bool:
    if isinstance(err, PermissionError):
        return True
    if err.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return True
    msg = str(err).lower()
    return "read-only" in msg or "permission denied" in msg


def default_feeds_config() -> dict[str, Any]:
    """Built-in example feeds: NJ Transit Bus, NJ Transit Rail, Citi Bike, Open-Meteo, System."""
    return {
        "version": CONFIG_VERSION,
        "feeds": {
            "njt_bus": {
                "type": "njt_bus",
                "route": "126",
                "title": "NJ Transit Bus 126",
                "subtitle": "NYC Port Authority Corridor",
            },
            "njt_rail": {
                "type": "njt_rail",
                "stations": [{"code": "HB", "name": "Hoboken Terminal"}],
                "title": "NJ Transit Rail",
                "subtitle": "Hoboken Terminal • DepartureVision",
            },
            "path_rail": {
                "type": "path_rail",
                "station": "HOB",
                "title": "Hoboken PATH",
                "subtitle": "Live Rapid Transit • RidePATH",
            },
            "citibike": {
                "type": "citibike_nyc",
                "max_stations": 4,
                "max_walk_minutes": 15,
            },
            "weather": {
                "type": "open_meteo",
            },
            "system": {
                "type": "system",
            },
        },
    }


def validate_feeds_config(data: Any) -> dict[str, Any]:
    """Validates a v2 feeds configuration document."""
    if not isinstance(data, dict):
        raise FeedConfigError("feeds config: expected a JSON object")
    version = data.get("version", CONFIG_VERSION)
    if isinstance(version, bool) or version != CONFIG_VERSION:
        raise FeedConfigError(
            f"feeds.version: only version {CONFIG_VERSION} is supported"
        )
    feeds = data.get("feeds")
    if not isinstance(feeds, dict):
        raise FeedConfigError(
            "feeds.feeds: expected a JSON object mapping feed_id -> spec"
        )
    cleaned: dict[str, dict[str, Any]] = {}
    for fid, spec in feeds.items():
        if not isinstance(fid, str) or not _FEED_ID_RE.match(fid):
            raise FeedConfigError(f"invalid feed id {fid!r}")
        if not isinstance(spec, dict):
            raise FeedConfigError(f"feeds.{fid}: expected a JSON object")
        ftype = str(spec.get("type") or "").strip().lower()
        if ftype not in SUPPORTED_FEED_TYPES:
            raise FeedConfigError(
                f"feeds.{fid}.type: unsupported type {ftype!r} (valid: {', '.join(SUPPORTED_FEED_TYPES)})"
            )
        entry = dict(spec)
        entry["type"] = ftype
        if ftype == "http_json":
            if not is_valid_http_url(str(entry.get("url") or "")):
                raise FeedConfigError(f"feeds.{fid}.url: must be a valid http(s) URL")
        elif ftype == "gtfs":
            for url_key in ("static_url", "trip_updates_url", "vehicle_positions_url"):
                uval = str(entry.get(url_key) or "").strip()
                if uval and not is_valid_http_url(uval):
                    raise FeedConfigError(
                        f"feeds.{fid}.{url_key}: must be a valid http(s) URL"
                    )
            for list_key in ("trip_updates_urls", "vehicle_positions_urls"):
                if list_key in entry and entry[list_key] is not None:
                    if not isinstance(entry[list_key], list):
                        raise FeedConfigError(
                            f"feeds.{fid}.{list_key}: expected a list of http(s) URLs"
                        )
                    for idx, item in enumerate(entry[list_key]):
                        uval = str(item or "").strip()
                        if not is_valid_http_url(uval):
                            raise FeedConfigError(
                                f"feeds.{fid}.{list_key}[{idx}]: must be a valid http(s) URL"
                            )
        elif ftype == "path_rail":
            uval = str(entry.get("url") or "").strip()
            if uval and not is_valid_http_url(uval):
                raise FeedConfigError(f"feeds.{fid}.url: must be a valid http(s) URL")
        elif ftype == "gbfs":
            gbfs_u = str(entry.get("gbfs_url") or "").strip()
            stat_u = str(entry.get("station_status_url") or "").strip()
            info_u = str(entry.get("station_information_url") or "").strip()
            if not (gbfs_u or stat_u):
                raise FeedConfigError(
                    f"feeds.{fid}: gbfs feed requires 'gbfs_url' or 'station_status_url'"
                )
            for url_key, uval in (
                ("gbfs_url", gbfs_u),
                ("station_status_url", stat_u),
                ("station_information_url", info_u),
            ):
                if uval and not is_valid_http_url(uval):
                    raise FeedConfigError(
                        f"feeds.{fid}.{url_key}: must be a valid http(s) URL"
                    )
        if ftype in ("gbfs", "citibike_nyc") and "max_stations" in entry:
            ms = entry["max_stations"]
            if isinstance(ms, bool) or not isinstance(ms, int) or not 1 <= ms <= 12:
                raise FeedConfigError(
                    f"feeds.{fid}.max_stations: expected an integer between 1 and 12"
                )
        cleaned[fid] = entry
    if "system" not in cleaned:
        cleaned["system"] = {"type": "system"}
    return {"version": CONFIG_VERSION, "feeds": cleaned}


def sanitize_feed_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Redacts potentially sensitive header/password fields for public API output."""
    out: dict[str, Any] = {}
    for k, v in spec.items():
        low = k.lower()
        if low in ("password", "token", "secret", "api_key"):
            out[k] = "***"
        elif low == "headers" and isinstance(v, dict):
            out[k] = {
                hk: (
                    "***"
                    if any(s in hk.lower() for s in ("auth", "token", "key"))
                    else hv
                )
                for hk, hv in v.items()
            }
        else:
            out[k] = v
    return out


def instantiate_provider(feed_id: str, spec: dict[str, Any]) -> FeedProvider:
    """Instantiates a FeedProvider from a validated feed spec."""
    ftype = str(spec.get("type") or "").strip().lower()
    if ftype == "gtfs":
        return GenericGTFSProvider(
            feed_id=feed_id,
            agency=str(spec.get("agency") or feed_id),
            mode=str(spec.get("mode") or "bus"),
            static_url=str(spec.get("static_url") or ""),
            trip_updates_url=str(spec.get("trip_updates_url") or ""),
            trip_updates_urls=spec.get("trip_updates_urls"),
            vehicle_positions_url=str(spec.get("vehicle_positions_url") or ""),
            vehicle_positions_urls=spec.get("vehicle_positions_urls"),
            headers=spec.get("headers"),
            routes=spec.get("routes"),
            stops=spec.get("stops"),
            headsigns=spec.get("headsigns"),
            title=str(spec.get("title") or ""),
            subtitle=str(spec.get("subtitle") or ""),
            limit=int(spec.get("limit", 4)),
            static_ttl=int(spec.get("static_ttl", 20 * 3600)),
            realtime_ttl=int(spec.get("realtime_ttl", 15)),
        )
    if ftype == "gbfs":
        return GenericGBFSProvider(
            feed_id=feed_id,
            network=str(spec.get("network") or feed_id),
            gbfs_url=str(spec.get("gbfs_url") or ""),
            station_information_url=str(spec.get("station_information_url") or ""),
            station_status_url=str(spec.get("station_status_url") or ""),
            headers=spec.get("headers"),
            stations=spec.get("stations"),
            max_stations=int(spec.get("max_stations", 4)),
            max_walk_minutes=int(spec.get("max_walk_minutes", 15)),
            cache_ttl=int(spec.get("cache_ttl", 30)),
            catalog_ttl=int(spec.get("catalog_ttl", 86400)),
        )
    if ftype == "open_meteo":
        return OpenMeteoWeatherProvider(
            feed_id=feed_id,
            cache_ttl=int(spec.get("cache_ttl", 900)),
            timeout=float(spec.get("timeout", 5.0)),
            latitude=spec.get("latitude"),
            longitude=spec.get("longitude"),
            units=spec.get("units"),
            location_name=spec.get("location_name"),
        )
    if ftype == "njt_bus":
        return NJTransitBusProvider(
            feed_id=feed_id,
            route=str(spec.get("route") or "126"),
            stops=spec.get("stops"),
            title=str(spec.get("title") or ""),
            subtitle=str(spec.get("subtitle") or ""),
            cache_ttl=int(spec.get("cache_ttl", 30)),
        )
    if ftype == "njt_rail":
        return NJTransitRailProvider(
            feed_id=feed_id,
            stations=spec.get("stations"),
            lines=spec.get("lines"),
            limit=int(spec.get("limit", 6)),
            title=str(spec.get("title") or "NJ Transit Rail"),
            subtitle=str(spec.get("subtitle") or "DepartureVision • Trains"),
            cache_ttl=int(spec.get("cache_ttl", 30)),
        )
    if ftype == "path_rail":
        return PATHRailProvider(
            feed_id=feed_id,
            station=str(spec.get("station") or ""),
            directions=spec.get("directions"),
            limit=int(spec.get("limit", 5)),
            title=str(spec.get("title") or "PATH Rail"),
            subtitle=str(spec.get("subtitle") or "Live Rapid Transit"),
            url=str(spec.get("url") or "")
            or "https://www.panynj.gov/bin/portauthority/ridepath.json",
            cache_ttl=int(spec.get("cache_ttl", 20)),
        )
    if ftype == "citibike_nyc":
        return CitiBikeNYCProvider(
            feed_id=feed_id,
            stations=spec.get("stations"),
            max_stations=int(spec.get("max_stations", 4)),
            max_walk_minutes=int(spec.get("max_walk_minutes", 15)),
            cache_ttl=int(spec.get("cache_ttl", 30)),
            catalog_ttl=int(spec.get("catalog_ttl", 86400)),
        )
    if ftype == "http_json":
        return HttpJsonFeedProvider(
            feed_id=feed_id,
            url=str(spec.get("url") or ""),
            headers=spec.get("headers"),
            fields=spec.get("fields"),
            cache_ttl=int(spec.get("cache_ttl", 60)),
            timeout=float(spec.get("timeout", 5.0)),
            mock_data=spec.get("mock_data"),
        )
    if ftype == "static":
        return StaticFeedProvider(feed_id=feed_id, data=spec.get("data"))
    if ftype == "system":
        return SystemFeedProvider(feed_id=feed_id)
    raise FeedConfigError(f"Unsupported feed type: {ftype!r}")


class FeedConfigStore:
    """Thread-safe hot-reloading store for config/feeds.json."""

    def __init__(self, path: str | None = None, log: Any = print) -> None:
        self.primary_path = path or resolve_feeds_config_path()
        self.path = self.primary_path
        self._log = log
        self._lock = threading.RLock()
        self._stamp: Any = object()
        self._config: dict[str, Any] = default_feeds_config()
        self.source = "built-in defaults"
        self.error = ""
        self.generation = 0
        self.get()

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            st = os.stat(self.path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def get(self) -> dict[str, Any]:
        stamp = self._file_stamp()
        with self._lock:
            if stamp == self._stamp:
                return self._config
            self._stamp = stamp
            if stamp is None:
                self._config = default_feeds_config()
                self.source = "built-in defaults"
                self.error = ""
                self.generation += 1
                return self._config
            try:
                with open(self.path, "rb") as f:
                    raw = f.read(MAX_CONFIG_BYTES + 1)
                if len(raw) > MAX_CONFIG_BYTES:
                    raise FeedConfigError(
                        f"{self.path} is larger than {MAX_CONFIG_BYTES} bytes"
                    )
                parsed = validate_feeds_config(json.loads(raw.decode("utf-8")))
            except (OSError, ValueError, UnicodeDecodeError, FeedConfigError) as e:
                self.error = str(e)
                self._log(f"[Feeds] rejected {self.path}: {e}; keeping {self.source}.")
                return self._config
            self._config = parsed
            self.source = self.path
            self.error = ""
            self.generation += 1
            self._log(
                f"[Feeds] loaded {len(parsed['feeds'])} feed(s) from {self.source}."
            )
            return self._config

    def save_config(
        self, data: dict[str, Any], target_path: str | None = None
    ) -> dict[str, Any]:
        with self._lock:
            validated = validate_feeds_config(data)
            raw = json.dumps(validated, indent=2).encode("utf-8") + b"\n"
            target = target_path or self.path
            written = target

            def _atomic(dest: str) -> None:
                os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
                tmp = f"{dest}.tmp.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}"
                try:
                    with open(tmp, "wb") as f:
                        f.write(raw)
                        f.flush()
                    os.replace(tmp, dest)
                finally:
                    if os.path.exists(tmp):
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass

            try:
                _atomic(target)
            except OSError as err:
                if not _is_read_only_error(err):
                    raise FeedStorageError(
                        f"failed to write feeds config to {target}: {err}"
                    ) from err
                fallback = os.path.join(resolve_cache_dir(), "feeds.json")
                if os.path.abspath(fallback) == os.path.abspath(target):
                    raise FeedStorageError(
                        f"failed to write feeds config to {target}: {err}"
                    ) from err
                try:
                    _atomic(fallback)
                    written = fallback
                except OSError as ferr:
                    raise FeedStorageError(
                        f"failed to write feeds config to {target} ({err}) and {fallback} ({ferr})"
                    ) from ferr

            self.path = written
            self.source = written
            self.error = ""
            self._stamp = self._file_stamp()
            self._config = validated
            self.generation += 1
            return self._config

    def upsert_feed(self, feed_id: str, spec: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cur = dict(self.get())
            feeds = dict(cur["feeds"])
            feeds[feed_id] = dict(spec)
            return self.save_config({"version": CONFIG_VERSION, "feeds": feeds})

    def delete_feed(self, feed_id: str) -> dict[str, Any]:
        with self._lock:
            if feed_id == "system":
                raise FeedConfigError("Cannot delete built-in 'system' feed")
            cur = dict(self.get())
            feeds = dict(cur["feeds"])
            if feed_id not in feeds:
                raise FeedConfigError(f"Unknown feed id {feed_id!r}")
            del feeds[feed_id]
            return self.save_config({"version": CONFIG_VERSION, "feeds": feeds})


class FeedManager:
    """Single lifecycle owner for all live cached FeedProvider instances."""

    def __init__(
        self,
        store: FeedConfigStore | None = None,
        site_store: Any = None,
    ) -> None:
        self.store = store or FeedConfigStore()
        self.site_store = site_store or SITE_STORE
        self._lock = threading.RLock()
        self._providers: dict[str, FeedProvider] = {}
        self._specs_sig: dict[str, str] = {}
        self._seen_feeds_gen: int = -1
        self._seen_site_gen: int = -1

    def _sync_locked(self) -> None:
        cfg = self.store.get()
        site = self.site_store.get()
        _ = site
        fgen = self.store.generation
        sgen = self.site_store.generation

        if fgen != self._seen_feeds_gen:
            feeds_cfg: dict[str, dict[str, Any]] = cfg["feeds"]
            # Drop removed feeds
            for fid in list(self._providers):
                if fid not in feeds_cfg:
                    self._providers.pop(fid, None)
                    self._specs_sig.pop(fid, None)
            # Create or replace modified feeds
            for fid, spec in feeds_cfg.items():
                sig = json.dumps(spec, sort_keys=True, separators=(",", ":"))
                if self._specs_sig.get(fid) != sig:
                    self._providers[fid] = instantiate_provider(fid, spec)
                    self._specs_sig[fid] = sig
            self._seen_feeds_gen = fgen

        if sgen != self._seen_site_gen:
            for prov in self._providers.values():
                prov.invalidate()
            self._seen_site_gen = sgen

    def get_provider(self, feed_id: str) -> FeedProvider | None:
        with self._lock:
            self._sync_locked()
            return self._providers.get(feed_id)

    def register_provider(self, feed_id: str, provider: FeedProvider) -> None:
        """Explicit registration hook for tests or custom embedded providers."""
        with self._lock:
            self._sync_locked()
            self._providers[feed_id] = provider
            self._specs_sig[feed_id] = f"custom:{id(provider)}"

    def list_feeds(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._sync_locked()
            cfg = self.store.get()
            return {fid: sanitize_feed_spec(spec) for fid, spec in cfg["feeds"].items()}

    def fetch(
        self,
        feed_id: str,
        site: SiteConfig | None = None,
        *,
        is_mock: bool = False,
        allow_realtime: bool = True,
        now: datetime.datetime | None = None,
    ) -> Observation[Any]:
        active_site = site or self.site_store.get()
        prov = self.get_provider(feed_id)
        if prov is None:
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"missing:{feed_id}",
                error=f"Feed {feed_id!r} is not configured",
            )
        try:
            return prov.fetch(
                active_site, is_mock=is_mock, allow_realtime=allow_realtime, now=now
            )
        except Exception as e:
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"error:{feed_id}",
                error=str(e),
            )

    def fetch_many(
        self,
        feed_ids: list[str] | tuple[str, ...] | set[str],
        site: SiteConfig | None = None,
        *,
        is_mock: bool = False,
        allow_realtime: bool = True,
        now: datetime.datetime | None = None,
    ) -> dict[str, Observation[Any]]:
        """Demand-driven fetch: queries only the exact feeds needed by a dashboard."""
        active_site = site or self.site_store.get()
        results: dict[str, Observation[Any]] = {}
        for fid in dict.fromkeys(feed_ids):
            results[fid] = self.fetch(
                fid,
                active_site,
                is_mock=is_mock,
                allow_realtime=allow_realtime,
                now=now,
            )
        return results

    def warm_up(self, site: SiteConfig | None = None) -> None:
        active_site = site or self.site_store.get()
        with self._lock:
            self._sync_locked()
            providers = list(self._providers.values())
        for prov in providers:
            try:
                prov.warm_up(active_site)
            except Exception as e:
                print(f"[Feeds] warm_up failed for {prov.feed_id}: {e}")


FEED_STORE = FeedConfigStore()
FEED_MANAGER = FeedManager(store=FEED_STORE, site_store=SITE_STORE)
