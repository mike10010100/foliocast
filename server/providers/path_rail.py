"""PATH Rapid Transit provider backed by Port Authority RidePATH live JSON."""

from __future__ import annotations

import datetime
import json
import threading
import urllib.request
from typing import Any
from zoneinfo import ZoneInfo

from geo import calculate_walk_minutes, pedestrian_distance
from logsafe import redact
from observations import (
    STATUS_EMPTY,
    STATUS_ERROR,
    STATUS_OK,
    STATUS_STALE,
    Departure,
    Observation,
    TransitSnapshot,
    TransitStop,
    TransitStopSchedule,
)
from site_config import SiteConfig, site_now
from version import VERSION

from providers import FeedProvider, is_valid_http_url, read_bounded_bytes
from providers.gtfs_generic import format_eta

RIDEPATH_URL = "https://www.panynj.gov/bin/portauthority/ridepath.json"
DEFAULT_CACHE_TTL = 20
STALE_MAX_AGE = 600
PATH_METRO_BOUNDS = (40.55, 40.95, -74.35, -73.85)

# All 13 PATH stations: code -> (display_name, lat, lon)
PATH_STATIONS: dict[str, tuple[str, float, float]] = {
    "HOB": ("Hoboken", 40.73586, -74.02922),
    "NEW": ("Newport", 40.72699, -74.03383),
    "EXP": ("Exchange Place", 40.71676, -74.03238),
    "GRV": ("Grove Street", 40.71966, -74.04309),
    "JSQ": ("Journal Square", 40.73301, -74.06289),
    "HAR": ("Harrison", 40.73942, -74.15587),
    "NWK": ("Newark Penn", 40.73454, -74.16375),
    "WTC": ("World Trade Center", 40.71271, -74.00978),
    "CHR": ("Christopher St", 40.73295, -74.00707),
    "09S": ("9th Street", 40.73424, -73.99910),
    "14S": ("14th Street", 40.73735, -73.99684),
    "23S": ("23rd Street", 40.74290, -73.99278),
    "33S": ("33rd Street", 40.74912, -73.98827),
}

_TARGET_BADGE: dict[str, str] = {
    "WTC": "WTC",
    "33S": "33RD",
    "JSQ": "JSQ",
    "NWK": "NWK",
    "HOB": "HOB",
    "EXP": "EXP",
    "NEW": "NEW",
    "GRV": "GRV",
    "HAR": "HAR",
}

_DIRECTION_LABEL: dict[str, str] = {
    "ToNY": "To New York",
    "ToNJ": "To New Jersey",
}

_DIRECTION_ORDER: dict[str, int] = {
    "ToNY": 0,
    "ToNJ": 1,
}


def select_nearest_path_station(lat: float, lon: float) -> tuple[str, str, int, int]:
    """Returns (code, name, walk_min, distance_m) for the nearest PATH station."""
    dist_m, code, name = min(
        (pedestrian_distance(lat, lon, slat, slon), code, name)
        for code, (name, slat, slon) in PATH_STATIONS.items()
    )
    return code, name, calculate_walk_minutes(dist_m), dist_m


def _parse_iso_epoch(raw: str, fallback: float) -> float:
    txt = (raw or "").strip()
    if not txt:
        return fallback
    try:
        return datetime.datetime.fromisoformat(txt).timestamp()
    except ValueError:
        return fallback


def _normalize_path_message(
    msg: dict[str, Any],
    stop_id: str,
    now_epoch: float,
    tz: datetime.tzinfo | None,
) -> Departure | None:
    headsign = str(msg.get("headSign") or "").strip()
    target = str(msg.get("target") or "").strip().upper()
    arr_msg = str(msg.get("arrivalTimeMessage") or "").strip()
    if not headsign and not target:
        return None

    updated_epoch = _parse_iso_epoch(str(msg.get("lastUpdated") or ""), now_epoch)
    secs_raw = msg.get("secondsToArrival")
    epoch: float | None = None
    if secs_raw is not None and str(secs_raw).strip() != "":
        try:
            epoch = updated_epoch + int(float(str(secs_raw).strip()))
        except ValueError:
            epoch = None

    low_msg = arr_msg.lower()
    status_text = ""
    if "delay" in low_msg:
        status_text = "DELAYED"
    elif "board" in low_msg:
        status_text = "BOARDING"
    elif "arriv" in low_msg or low_msg in ("0 min", "due", "now"):
        status_text = "ARRIVING"

    if epoch is None:
        mins = 0 if status_text in ("BOARDING", "ARRIVING") else None
        eta_text = arr_msg or status_text or "--"
    else:
        if epoch < now_epoch - 90:
            return None
        mins, eta_text = format_eta(epoch, now_epoch, live=True, tz=tz)

    route = _TARGET_BADGE.get(target, target or "PATH")
    return Departure(
        route=route,
        headsign=headsign or route,
        stop_id=stop_id,
        eta_text=eta_text,
        minutes=mins,
        epoch=epoch,
        status_text=status_text,
        is_live=True,
        mode="subway",
    )


class PATHRailProvider(FeedProvider):
    """Live PATH train arrivals via Port Authority RidePATH JSON (no API key)."""

    feed_type = "path_rail"

    def __init__(
        self,
        feed_id: str = "path_rail",
        station: str = "",
        directions: list[str] | None = None,
        limit: int = 5,
        title: str = "PATH Rail",
        subtitle: str = "Live Rapid Transit",
        url: str = RIDEPATH_URL,
        cache_ttl: int = DEFAULT_CACHE_TTL,
        timeout: float = 8.0,
    ) -> None:
        super().__init__(feed_id)
        self.station = (station or "").strip().upper()
        self.directions = [str(d).strip() for d in (directions or []) if str(d).strip()]
        self.limit = max(1, int(limit))
        self.title = title or "PATH Rail"
        self.subtitle = subtitle
        self.url = (url or RIDEPATH_URL).strip()
        self.cache_ttl = max(5, int(cache_ttl))
        self.timeout = max(1.0, float(timeout))

        self._lock = threading.Lock()
        self._cache: TransitSnapshot | None = None
        self._cache_at: float = 0.0
        self._cache_key: tuple[str, float, float] | None = None

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None
            self._cache_at = 0.0
            self._cache_key = None

    def _resolve_station(
        self, site: SiteConfig, *, allow_out_of_bounds: bool = False
    ) -> tuple[str, str, int, int] | None:
        if self.station and self.station in PATH_STATIONS:
            name, slat, slon = PATH_STATIONS[self.station]
            dist = pedestrian_distance(site.latitude, site.longitude, slat, slon)
            return self.station, name, calculate_walk_minutes(dist), dist
        if self.station:
            return self.station, f"PATH {self.station}", 0, 0
        lat_min, lat_max, lon_min, lon_max = PATH_METRO_BOUNDS
        if not allow_out_of_bounds and not (
            lat_min <= site.latitude <= lat_max and lon_min <= site.longitude <= lon_max
        ):
            return None
        return select_nearest_path_station(site.latitude, site.longitude)

    def _http_get_json(self) -> dict[str, Any]:
        if not is_valid_http_url(self.url):
            raise ValueError(f"Invalid RidePATH URL: {redact(self.url)!r}")
        req = urllib.request.Request(
            self.url,
            headers={
                "User-Agent": f"FolioCast/{VERSION}",
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(read_bounded_bytes(resp).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("RidePATH response must be a JSON object")
        return data

    def _build_mock(
        self, site: SiteConfig, now_dt: datetime.datetime
    ) -> Observation[TransitSnapshot]:
        resolved = self._resolve_station(site, allow_out_of_bounds=True)
        code, name, walk_min, dist_m = resolved or ("HOB", "Hoboken", 8, 640)
        now_epoch = now_dt.timestamp()
        tz = now_dt.tzinfo or ZoneInfo(site.timezone)
        ny_stop = TransitStop(
            id=f"{code}:ToNY",
            name="TO NEW YORK",
            subtitle=f"{name} ({code})",
            walk_min=walk_min,
            distance_m=dist_m,
            mode="subway",
            direction="To New York",
        )
        nj_stop = TransitStop(
            id=f"{code}:ToNJ",
            name="TO NEW JERSEY",
            subtitle=f"{name} ({code})",
            walk_min=walk_min,
            distance_m=dist_m,
            mode="subway",
            direction="To New Jersey",
        )
        ny_deps = tuple(
            Departure(
                route=r,
                headsign=hs,
                stop_id=ny_stop.id,
                eta_text=format_eta(now_epoch + m * 60, now_epoch, live=True, tz=tz)[1],
                minutes=m,
                epoch=now_epoch + m * 60,
                status_text=st,
                is_live=True,
                mode="subway",
            )
            for r, hs, m, st in (
                ("WTC", "World Trade Center", 3, ""),
                ("33RD", "33rd Street", 7, ""),
                ("WTC", "World Trade Center", 13, ""),
                ("33RD", "33rd Street", 19, ""),
            )
        )
        nj_deps = tuple(
            Departure(
                route=r,
                headsign=hs,
                stop_id=nj_stop.id,
                eta_text=format_eta(now_epoch + m * 60, now_epoch, live=True, tz=tz)[1],
                minutes=m,
                epoch=now_epoch + m * 60,
                status_text=st,
                is_live=True,
                mode="subway",
            )
            for r, hs, m, st in (
                ("JSQ", "Journal Square via Hoboken", 5, ""),
                ("NWK", "Newark Penn", 14, ""),
                ("JSQ", "Journal Square via Hoboken", 25, ""),
            )
        )
        return Observation(
            data=TransitSnapshot(
                agency="PATH",
                mode="subway",
                stops=(
                    TransitStopSchedule(stop=ny_stop, departures=ny_deps),
                    TransitStopSchedule(stop=nj_stop, departures=nj_deps),
                ),
                title=f"{name} • PATH",
                subtitle=self.subtitle,
            ),
            status=STATUS_OK,
            as_of=now_epoch,
            source=f"path_rail:{self.feed_id}",
            is_live=False,
            is_mock=True,
        )

    def fetch(
        self,
        site: SiteConfig,
        *,
        is_mock: bool = False,
        allow_realtime: bool = True,
        now: datetime.datetime | None = None,
    ) -> Observation[TransitSnapshot]:
        now_dt = now or site_now(site)
        if is_mock:
            return self._build_mock(site, now_dt)

        now_epoch = now_dt.timestamp()
        tz = now_dt.tzinfo or ZoneInfo(site.timezone)
        resolved = self._resolve_station(site)
        if resolved is None:
            return Observation(
                data=TransitSnapshot(
                    agency="PATH",
                    mode="subway",
                    stops=(),
                    title=self.title,
                    subtitle=self.subtitle,
                ),
                status=STATUS_EMPTY,
                as_of=now_epoch,
                source=f"path_rail:{self.feed_id}",
                is_live=False,
            )

        code, name, walk_min, dist_m = resolved
        cache_key = (code, round(site.latitude, 4), round(site.longitude, 4))
        with self._lock:
            if (
                self._cache is not None
                and self._cache_key == cache_key
                and (now_epoch - self._cache_at) < self.cache_ttl
            ):
                has_deps = any(bool(s.departures) for s in self._cache.stops)
                return Observation(
                    data=self._cache,
                    status=STATUS_OK if has_deps else STATUS_EMPTY,
                    as_of=self._cache_at,
                    source=f"path_rail:{self.feed_id}",
                    is_live=has_deps,
                )

        try:
            payload = self._http_get_json()
        except Exception as e:
            safe_err = redact(e)
            print(f"[PATH:{self.feed_id}] fetch failed ({safe_err})")
            with self._lock:
                if (
                    self._cache is not None
                    and self._cache_key == cache_key
                    and (now_epoch - self._cache_at) < STALE_MAX_AGE
                ):
                    return Observation(
                        data=self._cache,
                        status=STATUS_STALE,
                        as_of=self._cache_at,
                        source=f"path_rail:{self.feed_id}",
                        is_live=False,
                        error=safe_err,
                    )
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"path_rail:{self.feed_id}",
                error=f"RidePATH unavailable: {safe_err}",
            )

        results = payload.get("results") or []
        entry = next(
            (
                r
                for r in results
                if isinstance(r, dict)
                and str(r.get("consideredStation") or "").strip().upper() == code
            ),
            None,
        )
        destinations = entry.get("destinations") if isinstance(entry, dict) else []
        if not isinstance(destinations, list):
            destinations = []

        # Order ToNY before ToNJ for consistent left/right directional layout
        sorted_dests = sorted(
            (d for d in destinations if isinstance(d, dict)),
            key=lambda d: _DIRECTION_ORDER.get(str(d.get("label") or ""), 99),
        )
        dir_filter = {d.lower() for d in self.directions}

        schedules: list[TransitStopSchedule] = []
        any_deps = False
        for dest in sorted_dests:
            raw_label = str(dest.get("label") or "").strip()
            pretty_dir = _DIRECTION_LABEL.get(raw_label, raw_label or "Departures")
            if (
                dir_filter
                and raw_label.lower() not in dir_filter
                and pretty_dir.lower() not in dir_filter
            ):
                continue
            stop_id = f"{code}:{raw_label or 'all'}"
            raw_msgs = dest.get("messages") or []
            deps: list[Departure] = []
            if isinstance(raw_msgs, list):
                for m in raw_msgs:
                    if not isinstance(m, dict):
                        continue
                    dep = _normalize_path_message(m, stop_id, now_epoch, tz)
                    if dep is not None:
                        deps.append(dep)
            deps.sort(key=lambda d: (d.epoch is None, d.epoch or 0.0))
            deps = deps[: self.limit]
            any_deps = any_deps or bool(deps)
            st = TransitStop(
                id=stop_id,
                name=pretty_dir.upper(),
                subtitle=f"{name} ({code})",
                walk_min=walk_min,
                distance_m=dist_m,
                mode="subway",
                direction=pretty_dir,
            )
            schedules.append(
                TransitStopSchedule(
                    stop=st,
                    departures=tuple(deps),
                    status=STATUS_OK if deps else STATUS_EMPTY,
                )
            )

        snap = TransitSnapshot(
            agency="PATH",
            mode="subway",
            stops=tuple(schedules),
            title=f"{name} • PATH",
            subtitle=self.subtitle,
        )
        with self._lock:
            self._cache = snap
            self._cache_at = now_epoch
            self._cache_key = cache_key

        return Observation(
            data=snap,
            status=STATUS_OK if any_deps else STATUS_EMPTY,
            as_of=now_epoch,
            source=f"path_rail:{self.feed_id}",
            is_live=any_deps,
        )
