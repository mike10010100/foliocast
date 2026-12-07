"""Generic GBFS v2/v3 micromobility provider for any bikeshare network worldwide."""

from __future__ import annotations

import datetime
import json
import logging
import math
import os
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any

from geo import (
    CIRCUITY_MULTIPLIER,
    WALK_SPEED_M_PER_MIN,
    calculate_walk_minutes,
    pedestrian_distance,
)
from logsafe import redact
from observations import (
    STATUS_EMPTY,
    STATUS_ERROR,
    STATUS_OK,
    STATUS_STALE,
    MicromobilitySnapshot,
    MicromobilityStation,
    Observation,
)
from paths import resolve_cache_dir
from site_config import SiteConfig
from version import VERSION

from providers import (
    FeedProvider,
    is_valid_http_url,
    read_bounded_bytes,
    resolve_env_headers,
)

logger = logging.getLogger("providers.gbfs")

DEFAULT_STATUS_TTL = 30
DEFAULT_CATALOG_TTL = 86400
MAX_STALE_SECS = 15 * 60


def sort_stations_by_ebike_priority(
    stations: list[MicromobilityStation],
) -> list[MicromobilityStation]:
    """Prioritizes online stations with e-bikes by walk time, then count desc."""

    def key(s: MicromobilityStation) -> tuple[int, int, int, int]:
        offline = 1 if s.is_offline else 0
        no_ebikes = 0 if (s.ebikes > 0 and not s.is_offline) else 1
        return (offline, no_ebikes, s.walk_min, -s.ebikes)

    return sorted(stations, key=key)


def extract_gbfs_stations(doc: Any) -> list[dict[str, Any]]:
    """Extracts station list from raw GBFS or compact disk cache format."""
    if isinstance(doc, dict):
        if isinstance(doc.get("stations"), list):
            return doc["stations"]
        data = doc.get("data")
        if isinstance(data, dict) and isinstance(data.get("stations"), list):
            return data["stations"]
    return []


def compact_gbfs_station(raw: dict[str, Any]) -> dict[str, Any] | None:
    sid = raw.get("station_id")
    name = raw.get("name")
    lat = raw.get("lat")
    lon = raw.get("lon")
    if sid is None or name is None or lat is None or lon is None:
        return None
    try:
        lat_f = round(float(lat), 6)
        lon_f = round(float(lon), 6)
        cap = int(raw.get("capacity", 0) or 0)
    except TypeError, ValueError:
        return None
    # GBFS v3 names can be localized lists [{"text": "...", "language": "en"}]
    if isinstance(name, list) and name and isinstance(name[0], dict):
        name_str = str(name[0].get("text") or "")
    else:
        name_str = str(name)
    return {
        "station_id": str(sid),
        "name": name_str,
        "lat": lat_f,
        "lon": lon_f,
        "capacity": cap,
    }


def _atomic_write_json(path: str, data: dict[str, Any]) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}"
    try:
        with open(tmp, "wb") as f:
            f.write(json.dumps(data, separators=(",", ":")).encode("utf-8"))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _compute_bbox_deltas(user_lat: float, max_walk_min: int) -> tuple[float, float]:
    max_ped_m = (max_walk_min + 0.5) * WALK_SPEED_M_PER_MIN
    margin_m = (max_ped_m / CIRCUITY_MULTIPLIER) * 1.20
    delta_lat = margin_m / 111_139.0
    cos_lat = max(0.1, math.cos(math.radians(user_lat)))
    return delta_lat, margin_m / (111_139.0 * cos_lat)


DEFAULT_MAX_STATIONS = 4
MAX_STATIONS_LIMIT = 12


def select_closest_gbfs_stations(
    catalog: list[dict[str, Any]],
    lat: float,
    lon: float,
    max_walk_minutes: int = 15,
    max_stations: int = DEFAULT_MAX_STATIONS,
    name_cleaner: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    if not catalog or max_stations <= 0 or max_walk_minutes <= 0:
        return []
    d_lat, d_lon = _compute_bbox_deltas(lat, max_walk_minutes)
    candidates: list[tuple[int, int, str, dict[str, Any]]] = []
    for s in catalog:
        try:
            slat = float(s["lat"])
            slon = float(s["lon"])
        except KeyError, TypeError, ValueError:
            continue
        if abs(slat - lat) > d_lat or abs(slon - lon) > d_lon:
            continue
        dist_m = pedestrian_distance(lat, lon, slat, slon)
        walk_min = calculate_walk_minutes(dist_m)
        if walk_min <= max_walk_minutes:
            sid = str(s.get("station_id") or "")
            full_name = str(s.get("name") or sid)
            short_name = name_cleaner(full_name) if name_cleaner else full_name
            candidates.append(
                (
                    dist_m,
                    walk_min,
                    sid,
                    {
                        "id": sid,
                        "name": short_name or full_name,
                        "full_name": full_name,
                        "walk_min": walk_min,
                        "distance_m": dist_m,
                    },
                )
            )
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return [c[3] for c in candidates[:max_stations]]


class GenericGBFSProvider(FeedProvider):
    """Works with any GBFS v2/v3 bikeshare/micromobility network worldwide."""

    feed_type = "gbfs"

    def __init__(
        self,
        feed_id: str,
        network: str = "Bikeshare",
        gbfs_url: str = "",
        station_information_url: str = "",
        station_status_url: str = "",
        headers: dict[str, str] | None = None,
        stations: list[dict[str, Any]] | None = None,
        max_stations: int = DEFAULT_MAX_STATIONS,
        max_walk_minutes: int = 15,
        cache_ttl: int = DEFAULT_STATUS_TTL,
        catalog_ttl: int = DEFAULT_CATALOG_TTL,
        timeout: float = 5.0,
        cache_dir: str | None = None,
        seed_path: str | None = None,
        bounds: tuple[float, float, float, float] | None = None,
        name_cleaner: Callable[[str], str] | None = None,
    ) -> None:
        super().__init__(feed_id)
        self.network = network
        self.gbfs_url = gbfs_url.strip()
        self._info_url = station_information_url.strip()
        self._status_url = station_status_url.strip()
        self.headers = dict(headers or {})
        self.pinned_stations = list(stations or [])
        self.max_stations = max(1, min(MAX_STATIONS_LIMIT, int(max_stations)))
        self.max_walk_minutes = max(1, int(max_walk_minutes))
        self.cache_ttl = max(1, int(cache_ttl))
        self.catalog_ttl = max(60, int(catalog_ttl))
        self.timeout = float(timeout)
        self.cache_dir = cache_dir or resolve_cache_dir()
        self.seed_path = seed_path
        self.bounds = bounds
        self.name_cleaner = name_cleaner

        self._lock = threading.Lock()
        self._catalog: list[dict[str, Any]] | None = None
        self._catalog_at: float = 0.0
        self._catalog_ttl_cur: float = 0.0
        self._last_catalog_error: str | None = None
        self._status_cache: MicromobilitySnapshot | None = None
        self._status_at: float = 0.0
        self._status_site_key: tuple[float, float] | None = None

    @property
    def _catalog_cache_path(self) -> str:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in self.feed_id)
        return os.path.join(self.cache_dir, f"gbfs_{safe}_stations.json")

    def invalidate(self) -> None:
        with self._lock:
            self._status_cache = None
            self._status_at = 0.0
            self._status_site_key = None
            self._last_catalog_error = None

    def _http_get_json(self, url: str) -> Any:
        if not is_valid_http_url(url):
            raise ValueError(f"Invalid GBFS URL: {redact(url)!r}")
        hdrs = {
            "User-Agent": f"FolioCast/{VERSION}",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        }
        hdrs.update(resolve_env_headers(self.headers))
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(read_bounded_bytes(resp).decode("utf-8"))

    def _discover_endpoints(self) -> tuple[str, str]:
        with self._lock:
            info_u, status_u = self._info_url, self._status_url
        if info_u and status_u:
            return info_u, status_u
        if not self.gbfs_url:
            return info_u, status_u
        doc = self._http_get_json(self.gbfs_url)
        data = doc.get("data") or {}
        feeds: list[dict[str, Any]] = []
        if isinstance(data.get("feeds"), list):
            # GBFS v3 root manifest
            feeds = data["feeds"]
        elif isinstance(data, dict):
            # GBFS v2 localized feeds: pick "en" or first available language
            lang_block: Any = data.get("en") or next(iter(data.values()), {})
            if isinstance(lang_block, dict) and isinstance(
                lang_block.get("feeds"), list
            ):
                feeds = lang_block["feeds"]
        disc_info = ""
        disc_status = ""
        for item in feeds:
            name = item.get("name")
            url = str(item.get("url") or "").strip()
            if name == "station_information" and url and not disc_info:
                disc_info = url
            elif name == "station_status" and url and not disc_status:
                disc_status = url
        with self._lock:
            if disc_info and not self._info_url:
                self._info_url = disc_info
            if disc_status and not self._status_url:
                self._status_url = disc_status
            return self._info_url, self._status_url

    def _source_key(self) -> str:
        return self.gbfs_url or self._info_url

    def _read_station_file(
        self, path: str, *, expected_source: str = ""
    ) -> list[dict[str, Any]] | None:
        if not path or not os.path.exists(path):
            return None
        try:
            with open(path, "rb") as f:
                doc = json.loads(f.read().decode("utf-8"))
            if (
                expected_source
                and isinstance(doc, dict)
                and doc.get("source_url")
                and doc.get("source_url") != expected_source
            ):
                return None
            stations = extract_gbfs_stations(doc)
            return stations if stations else None
        except OSError, ValueError, UnicodeDecodeError:
            return None

    def _get_catalog(
        self, now_ts: float, *, allow_network: bool = True
    ) -> list[dict[str, Any]]:
        with self._lock:
            if (
                self._catalog is not None
                and (now_ts - self._catalog_at) < self._catalog_ttl_cur
            ):
                return self._catalog

        cache_path = self._catalog_cache_path
        src_key = self._source_key()
        # Fresh disk cache
        try:
            st = os.stat(cache_path)
            if (now_ts - st.st_mtime) < self.catalog_ttl:
                disk = self._read_station_file(cache_path, expected_source=src_key)
                if disk:
                    with self._lock:
                        self._catalog = disk
                        self._catalog_at = st.st_mtime
                        self._catalog_ttl_cur = float(self.catalog_ttl)
                        self._last_catalog_error = None
                    return disk
        except OSError:
            pass

        # Live fetch (never performed in mock/offline preview mode)
        if allow_network:
            try:
                info_url, _ = self._discover_endpoints()
                if info_url:
                    raw = self._http_get_json(info_url)
                    compact = [
                        c
                        for c in (
                            compact_gbfs_station(s) for s in extract_gbfs_stations(raw)
                        )
                        if c is not None
                    ]
                    if compact:
                        compact.sort(key=lambda x: x["station_id"])
                        try:
                            _atomic_write_json(
                                cache_path,
                                {
                                    "version": 2,
                                    "source_url": src_key,
                                    "last_updated": int(now_ts),
                                    "stations": compact,
                                },
                            )
                        except OSError:
                            pass
                        with self._lock:
                            self._catalog = compact
                            self._catalog_at = now_ts
                            self._catalog_ttl_cur = float(self.catalog_ttl)
                            self._last_catalog_error = None
                        return compact
            except Exception as e:
                safe_err = redact(e)
                logger.warning(
                    "GenericGBFSProvider[%s] catalog fetch failed: %s",
                    self.feed_id,
                    safe_err,
                )
                with self._lock:
                    self._last_catalog_error = safe_err

        fallback_ttl = float(min(self.catalog_ttl, 300))
        for path, exp_src in ((cache_path, src_key), (self.seed_path or "", "")):
            stations = self._read_station_file(path, expected_source=exp_src)
            if stations:
                with self._lock:
                    self._catalog = stations
                    self._catalog_at = now_ts
                    self._catalog_ttl_cur = fallback_ttl
                    self._last_catalog_error = None
                return stations
        return []

    def _resolve_targets(
        self, site: SiteConfig, now_ts: float, *, allow_network: bool = True
    ) -> list[dict[str, Any]]:
        if self.pinned_stations:
            resolved: list[dict[str, Any]] = []
            for s in self.pinned_stations:
                sid = str(s.get("id") or s.get("station_id") or "").strip()
                if not sid:
                    continue
                full_name = str(s.get("full_name") or s.get("name") or sid)
                short_name = str(s.get("name") or full_name)
                if "walk_min" in s:
                    walk_min = int(s["walk_min"])
                    dist_m = int(
                        s.get("distance_m", walk_min * int(WALK_SPEED_M_PER_MIN))
                    )
                elif "lat" in s and "lon" in s:
                    dist_m = pedestrian_distance(
                        site.latitude, site.longitude, float(s["lat"]), float(s["lon"])
                    )
                    walk_min = calculate_walk_minutes(dist_m)
                else:
                    walk_min = 5
                    dist_m = 400
                resolved.append(
                    {
                        "id": sid,
                        "name": short_name,
                        "full_name": full_name,
                        "walk_min": walk_min,
                        "distance_m": dist_m,
                    }
                )
            return resolved

        if self.bounds is not None:
            lat_min, lat_max, lon_min, lon_max = self.bounds
            if not (
                lat_min <= site.latitude <= lat_max
                and lon_min <= site.longitude <= lon_max
            ):
                return []

        catalog = self._get_catalog(now_ts, allow_network=allow_network)
        return select_closest_gbfs_stations(
            catalog,
            site.latitude,
            site.longitude,
            max_walk_minutes=self.max_walk_minutes,
            max_stations=self.max_stations,
            name_cleaner=self.name_cleaner,
        )

    def _parse_station_counts(self, raw: dict[str, Any]) -> tuple[int, int, int, int]:
        """Extracts (ebikes, classic_bikes, total_bikes, docks) across GBFS v2 & v3."""
        raw_total = raw.get("num_bikes_available")
        if raw_total is None:
            raw_total = raw.get("num_vehicles_available")
        total = int(raw_total or 0)
        ebikes = int(raw.get("num_ebikes_available", 0) or 0)
        if ebikes == 0 and isinstance(raw.get("vehicle_types_available"), list):
            for vt in raw["vehicle_types_available"]:
                vtid = str(vt.get("vehicle_type_id", "")).lower()
                if (
                    "ebike" in vtid
                    or "e-bike" in vtid
                    or "electric" in vtid
                    or vtid == "2"
                ):
                    ebikes += int(vt.get("count", 0) or 0)
        classic = max(0, total - ebikes)
        docks = int(raw.get("num_docks_available", 0) or 0)
        return ebikes, classic, total, docks

    def _build_mock_snapshot(
        self, site: SiteConfig, now_ts: float
    ) -> MicromobilitySnapshot:
        targets = self._resolve_targets(site, now_ts, allow_network=False)
        if not targets:
            compass = (
                ("North", 3, 240),
                ("East", 4, 320),
                ("South", 5, 400),
                ("West", 6, 480),
                ("Plaza", 7, 560),
                ("Park", 8, 640),
                ("Station", 9, 720),
                ("Square", 10, 800),
                ("Pier", 11, 880),
                ("Midtown", 12, 960),
                ("Uptown", 13, 1040),
                ("Downtown", 14, 1120),
            )
            targets = [
                {
                    "id": f"mock-{i + 1}",
                    "name": f"{site.name} {label}",
                    "full_name": f"{site.name} {label}",
                    "walk_min": walk_m,
                    "distance_m": dist_m,
                }
                for i, (label, walk_m, dist_m) in enumerate(
                    compass[: self.max_stations]
                )
            ]
        sample_counts = [
            (5, 12, 9),
            (2, 16, 6),
            (4, 3, 8),
            (0, 14, 7),
            (3, 5, 10),
            (1, 4, 13),
            (6, 8, 4),
            (2, 11, 12),
            (0, 9, 15),
            (4, 6, 8),
            (3, 10, 5),
            (1, 7, 14),
        ]
        stations = []
        for i, t in enumerate(targets):
            eb, cl, dk = sample_counts[i % len(sample_counts)]
            stations.append(
                MicromobilityStation(
                    id=t["id"],
                    name=t["name"],
                    full_name=t["full_name"],
                    walk_min=t["walk_min"],
                    distance_m=t["distance_m"],
                    ebikes=eb,
                    classic_bikes=cl,
                    total_bikes=eb + cl,
                    docks=dk,
                    is_offline=False,
                    is_returning=True,
                    is_unknown=False,
                    network=self.network,
                )
            )
        return MicromobilitySnapshot(
            network=self.network,
            stations=tuple(sort_stations_by_ebike_priority(stations)),
        )

    def fetch(
        self,
        site: SiteConfig,
        *,
        is_mock: bool = False,
        allow_realtime: bool = True,
        now: datetime.datetime | None = None,
    ) -> Observation[MicromobilitySnapshot]:
        ts = now.timestamp() if now is not None else time.time()
        if is_mock:
            return Observation(
                data=self._build_mock_snapshot(site, ts),
                status=STATUS_OK,
                as_of=ts,
                source=f"gbfs:{self.feed_id}",
                is_live=False,
                is_mock=True,
            )

        site_key = (round(site.latitude, 4), round(site.longitude, 4))
        with self._lock:
            if (
                self._status_cache is not None
                and self._status_site_key == site_key
                and (ts - self._status_at) < self.cache_ttl
            ):
                status = STATUS_OK if self._status_cache.stations else STATUS_EMPTY
                return Observation(
                    data=self._status_cache,
                    status=status,
                    as_of=self._status_at,
                    source=f"gbfs:{self.feed_id}",
                    is_live=True,
                )

        targets = self._resolve_targets(site, ts)
        if not targets:
            with self._lock:
                cat_err = self._last_catalog_error
            if cat_err:
                return Observation(
                    data=None,
                    status=STATUS_ERROR,
                    as_of=None,
                    source=f"gbfs:{self.feed_id}",
                    is_live=False,
                    error=cat_err,
                )
            snap = MicromobilitySnapshot(network=self.network, stations=())
            with self._lock:
                self._status_cache = snap
                self._status_at = ts
                self._status_site_key = site_key
            return Observation(
                data=snap,
                status=STATUS_EMPTY,
                as_of=ts,
                source=f"gbfs:{self.feed_id}",
                is_live=True,
            )

        try:
            _, status_url = self._discover_endpoints()
            if not status_url:
                raise RuntimeError("Missing GBFS station_status URL")
            payload = self._http_get_json(status_url)
            raw_list = extract_gbfs_stations(payload)
            by_id = {str(s["station_id"]): s for s in raw_list if "station_id" in s}

            resolved: list[MicromobilityStation] = []
            for t in targets:
                raw_info = by_id.get(t["id"])
                is_unknown = raw_info is None
                info = raw_info or {}
                eb, cl, tot, docks = self._parse_station_counts(info)
                is_renting = (not is_unknown) and bool(info.get("is_renting", True))
                is_returning = (not is_unknown) and bool(info.get("is_returning", True))
                resolved.append(
                    MicromobilityStation(
                        id=t["id"],
                        name=t["name"],
                        full_name=t["full_name"],
                        walk_min=t["walk_min"],
                        distance_m=t["distance_m"],
                        ebikes=eb,
                        classic_bikes=cl,
                        total_bikes=tot,
                        docks=docks,
                        is_offline=not is_renting,
                        is_returning=is_returning,
                        is_unknown=is_unknown,
                        network=self.network,
                    )
                )
            snap = MicromobilitySnapshot(
                network=self.network,
                stations=tuple(sort_stations_by_ebike_priority(resolved)),
            )
            with self._lock:
                self._status_cache = snap
                self._status_at = ts
                self._status_site_key = site_key
            return Observation(
                data=snap,
                status=STATUS_OK,
                as_of=ts,
                source=f"gbfs:{self.feed_id}",
                is_live=True,
            )
        except Exception as e:
            safe_err = redact(e)
            logger.warning(
                "GenericGBFSProvider[%s] status failed: %s", self.feed_id, safe_err
            )
            with self._lock:
                if (
                    self._status_cache is not None
                    and self._status_site_key == site_key
                    and (ts - self._status_at) <= MAX_STALE_SECS
                ):
                    return Observation(
                        data=self._status_cache,
                        status=STATUS_STALE,
                        as_of=self._status_at,
                        source=f"gbfs:{self.feed_id}",
                        is_live=False,
                        error=safe_err,
                    )
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"gbfs:{self.feed_id}",
                is_live=False,
                error=safe_err,
            )
