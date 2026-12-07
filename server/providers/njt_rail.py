"""First-party NJ Transit Rail (Train) example provider (RAILDATA + public GraphQL)."""

from __future__ import annotations

import datetime
import os
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

import requests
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

from providers import FeedProvider, create_retry_session, load_dotenv_once
from providers.gtfs_generic import (
    _DUE_RE,
    _MINS_RE,
    estimate_departure_epoch,
    format_clock,
)

load_dotenv_once()

_NJT_TZ = ZoneInfo("America/New_York")
MAX_STALE_SECS = 600
NJ_RAIL_BOUNDS = (39.30, 41.35, -75.20, -73.85)

# Curated major NJ Transit Rail stations (2-letter DepartureVision station codes).
NJT_RAIL_STATIONS: tuple[dict[str, Any], ...] = (
    {
        "code": "HB",
        "name": "Hoboken Terminal",
        "subtitle": "NJT Rail • Hoboken",
        "lat": 40.7351,
        "lon": -74.0292,
    },
    {
        "code": "SE",
        "name": "Secaucus Junction",
        "subtitle": "NJT Rail • Transfer Hub",
        "lat": 40.7614,
        "lon": -74.0757,
    },
    {
        "code": "NY",
        "name": "New York Penn",
        "subtitle": "NJT Rail • Midtown NYC",
        "lat": 40.7506,
        "lon": -73.9935,
    },
    {
        "code": "NP",
        "name": "Newark Penn",
        "subtitle": "NJT Rail • Newark",
        "lat": 40.7347,
        "lon": -74.1641,
    },
    {
        "code": "NB",
        "name": "Newark Broad St",
        "subtitle": "NJT Rail • M&E / Montclair",
        "lat": 40.7476,
        "lon": -74.1719,
    },
    {
        "code": "SU",
        "name": "Summit",
        "subtitle": "NJT Rail • Morris & Essex",
        "lat": 40.7166,
        "lon": -74.3578,
    },
    {
        "code": "MS",
        "name": "Montclair State",
        "subtitle": "NJT Rail • Montclair-Boonton",
        "lat": 40.8691,
        "lon": -74.1981,
    },
    {
        "code": "RW",
        "name": "Ridgewood",
        "subtitle": "NJT Rail • Main / Bergen",
        "lat": 40.9801,
        "lon": -74.1204,
    },
    {
        "code": "PR",
        "name": "Princeton Jct",
        "subtitle": "NJT Rail • Northeast Corridor",
        "lat": 40.3164,
        "lon": -74.6234,
    },
    {
        "code": "TR",
        "name": "Trenton Transit",
        "subtitle": "NJT Rail • Northeast Corridor",
        "lat": 40.2188,
        "lon": -74.7544,
    },
    {
        "code": "DO",
        "name": "Dover",
        "subtitle": "NJT Rail • Morris & Essex",
        "lat": 40.8872,
        "lon": -74.5559,
    },
    {
        "code": "RB",
        "name": "Red Bank",
        "subtitle": "NJT Rail • North Jersey Coast",
        "lat": 40.3484,
        "lon": -74.0746,
    },
    {
        "code": "LB",
        "name": "Long Branch",
        "subtitle": "NJT Rail • North Jersey Coast",
        "lat": 40.2975,
        "lon": -73.9888,
    },
)

_RAIL_BY_CODE = {s["code"]: s for s in NJT_RAIL_STATIONS}

GRAPHQL_URL = "https://www.njtransit.com/api/graphql/graphql"
GRAPHQL_RAIL_QUERY = """
query TrainStationSchedule($station: String!) {
  getTrainStationSchedule(station: $station) {
    ITEMS {
      SCHED_DEP_DATE
      DESTINATION
      TRACK
      LINE
      LINEABBREVIATION
      TRAIN_ID
      STATUS
      SEC_LATE
    }
  }
}
"""


def select_nearest_rail_station(lat: float, lon: float) -> list[TransitStop]:
    lat_min, lat_max, lon_min, lon_max = NJ_RAIL_BOUNDS
    if not (lat_min <= lat <= lat_max and lon_min <= lon <= lon_max):
        return []
    best = min(
        NJT_RAIL_STATIONS,
        key=lambda s: (pedestrian_distance(lat, lon, s["lat"], s["lon"]), s["code"]),
    )
    dist_m = pedestrian_distance(lat, lon, best["lat"], best["lon"])
    return [
        TransitStop(
            id=best["code"],
            name=best["name"],
            subtitle=best["subtitle"],
            walk_min=calculate_walk_minutes(dist_m),
            distance_m=dist_m,
            mode="rail",
            lat=best["lat"],
            lon=best["lon"],
        )
    ]


def _normalize_rail_item(
    item: dict[str, Any], station_code: str, now_ts: float
) -> Departure | None:
    sched = str(item.get("SCHED_DEP_DATE") or item.get("DEP_TIME") or "").strip()
    dest = str(item.get("DESTINATION") or "").strip()
    line = str(item.get("LINEABBREVIATION") or item.get("LINE") or "RAIL").strip()
    train_id = str(item.get("TRAIN_ID") or "").strip()
    raw_track = str(item.get("TRACK") or "").strip()
    track = (
        f"Trk {raw_track}"
        if raw_track and not raw_track.lower().startswith("t")
        else raw_track
    )
    status = str(item.get("STATUS") or "").strip()
    try:
        sec_late = int(float(item.get("SEC_LATE") or 0))
    except (TypeError, ValueError):
        sec_late = 0

    status_has_relative_eta = bool(
        status and (_MINS_RE.search(status) or _DUE_RE.search(status))
    )
    epoch = estimate_departure_epoch(status, sched, now=now_ts, tz=_NJT_TZ)
    if epoch is not None and sec_late > 60 and not status_has_relative_eta:
        epoch += sec_late
    if epoch is not None and epoch < now_ts - 90:
        return None
    mins = max(0, int(round((epoch - now_ts) / 60.0))) if epoch is not None else None
    clock_str = format_clock(epoch, tz=_NJT_TZ) if epoch is not None else sched
    if mins is not None:
        eta_text = f"in {mins} mins ({clock_str})"
    else:
        eta_text = clock_str or status or "Scheduled"
    is_live = bool(status or raw_track or sec_late)
    return Departure(
        route=line,
        headsign=dest or "Train",
        stop_id=station_code,
        eta_text=eta_text,
        minutes=mins,
        epoch=epoch,
        track=track,
        train_id=f"#{train_id}"
        if train_id and not train_id.startswith("#")
        else train_id,
        status_text=status.upper() if status else ("ON TIME" if is_live else "SCHED"),
        is_live=is_live,
        mode="rail",
    )


class NJTransitRailProvider(FeedProvider):
    """First-party NJ Transit Rail (Train) example provider."""

    feed_type = "njt_rail"

    def __init__(
        self,
        feed_id: str = "njt_rail",
        stations: list[dict[str, Any]] | None = None,
        lines: list[str] | None = None,
        limit: int = 6,
        title: str = "NJ Transit Rail",
        subtitle: str = "DepartureVision • Trains",
        username: str | None = None,
        password: str | None = None,
        base_url: str | None = None,
        cache_ttl: int = 30,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(feed_id)
        raw_user = (
            username
            or os.environ.get("NJT_RAIL_USERNAME")
            or os.environ.get("NJT_USERNAME")
            or ""
        )
        self.username = raw_user.split("@")[0] if "@" in raw_user else raw_user
        self.password = (
            password
            or os.environ.get("NJT_RAIL_PASSWORD")
            or os.environ.get("NJT_PASSWORD")
            or ""
        )
        self.base_url = (
            base_url
            or os.environ.get("NJT_RAIL_BASE_URL")
            or "https://raildata.njtransit.com"
        ).rstrip("/")
        self.explicit_stations = [dict(s) for s in (stations or [])]
        self.lines = {str(x).strip().upper() for x in (lines or []) if str(x).strip()}
        self.limit = max(1, int(limit))
        self.title = title
        self.subtitle = subtitle
        self.cache_ttl = max(1, int(cache_ttl))
        self.session = session or create_retry_session()

        self._lock = threading.RLock()
        self._token: str | None = None
        self._token_expiry: float = 0.0
        self._cache: Observation[TransitSnapshot] | None = None
        self._cache_at: float = 0.0
        self._cache_key: tuple[float, float] | None = None
        self._last_ok_snap: TransitSnapshot | None = None
        self._last_ok_at: float = 0.0
        self._last_ok_key: tuple[float, float] | None = None

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None
            self._cache_at = 0.0
            self._cache_key = None
            self._last_ok_snap = None
            self._last_ok_at = 0.0
            self._last_ok_key = None

    def resolve_stations(self, site: SiteConfig) -> list[TransitStop]:
        if self.explicit_stations:
            out: list[TransitStop] = []
            for s in self.explicit_stations:
                code = str(s.get("code") or s.get("id") or "").strip().upper()
                if not code:
                    continue
                cat = _RAIL_BY_CODE.get(code, {})
                lat = s.get("lat", cat.get("lat"))
                lon = s.get("lon", cat.get("lon"))
                if "walk_min" in s:
                    walk_min = int(s["walk_min"])
                    dist_m = int(s.get("distance_m", walk_min * 80))
                elif lat is not None and lon is not None:
                    dist_m = pedestrian_distance(
                        site.latitude, site.longitude, float(lat), float(lon)
                    )
                    walk_min = calculate_walk_minutes(dist_m)
                else:
                    walk_min = 0
                    dist_m = 0
                out.append(
                    TransitStop(
                        id=code,
                        name=str(s.get("name") or cat.get("name") or f"Station {code}"),
                        subtitle=str(
                            s.get("subtitle")
                            or cat.get("subtitle")
                            or f"NJT Rail • {code}"
                        ),
                        walk_min=walk_min,
                        distance_m=dist_m,
                        mode="rail",
                        lat=float(lat) if lat is not None else None,
                        lon=float(lon) if lon is not None else None,
                    )
                )
            return out
        return select_nearest_rail_station(site.latitude, site.longitude)

    def _get_token(self) -> str:
        with self._lock:
            if self._token and time.time() < self._token_expiry:
                return self._token
            if not self.username or not self.password:
                raise ValueError("Missing NJT rail credentials")
            resp = self.session.post(
                f"{self.base_url}/api/TrainData/getToken",
                data={"username": self.username, "password": self.password},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            if str(data.get("Authenticated")).lower() == "true" and data.get(
                "UserToken"
            ):
                self._token = str(data["UserToken"])
                self._token_expiry = time.time() + 82800
                return self._token
            raise RuntimeError(f"NJ Transit Rail auth failed: {redact(data)}")

    def _fetch_raildata(self, station_code: str) -> list[dict[str, Any]]:
        for attempt in range(2):
            token = self._get_token()
            with self._lock:
                resp = self.session.post(
                    f"{self.base_url}/api/TrainData/getTrainSchedule19Rec",
                    data={"token": token, "station": station_code, "NJT_Only": "Y"},
                    timeout=10,
                )
            if getattr(resp, "status_code", None) in (401, 403) and attempt == 0:
                with self._lock:
                    self._token = None
                    self._token_expiry = 0.0
                continue
            resp.raise_for_status()
            data = resp.json()
            items = data.get("ITEMS")
            if items is None:
                err_msg = str(
                    data.get("errorMessage") or data.get("message") or ""
                ).lower()
                if attempt == 0 and any(
                    k in err_msg for k in ("token", "unauth", "invalid", "expired")
                ):
                    with self._lock:
                        self._token = None
                        self._token_expiry = 0.0
                    continue
                raise RuntimeError("RAILDATA returned null ITEMS")
            return items
        raise RuntimeError("RAILDATA unauthorized")

    def _fetch_graphql(self, station_code: str) -> list[dict[str, Any]]:
        with self._lock:
            resp = self.session.post(
                GRAPHQL_URL,
                json={
                    "operationName": "TrainStationSchedule",
                    "variables": {"station": station_code},
                    "query": GRAPHQL_RAIL_QUERY,
                },
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=10,
            )
            resp.raise_for_status()
            payload = resp.json()
        sched = (payload.get("data") or {}).get("getTrainStationSchedule") or {}
        return list(sched.get("ITEMS") or [])

    def _fetch_station(
        self, station_code: str, now_ts: float
    ) -> tuple[str, list[Departure]]:
        items: list[dict[str, Any]]
        try:
            items = self._fetch_raildata(station_code)
        except Exception as e:
            try:
                items = self._fetch_graphql(station_code)
            except Exception as e2:
                print(
                    f"[NJTRail] Both RAILDATA ({redact(e)}) and GraphQL ({redact(e2)}) failed."
                )
                return STATUS_ERROR, []

        deps: list[Departure] = []
        for item in items:
            dep = _normalize_rail_item(item, station_code, now_ts)
            if dep is None:
                continue
            if self.lines and dep.route.upper() not in self.lines:
                continue
            deps.append(dep)
            if len(deps) >= self.limit:
                break
        return (STATUS_OK if deps else STATUS_EMPTY), deps

    def _build_mock(
        self, site: SiteConfig, now_dt: datetime.datetime
    ) -> Observation[TransitSnapshot]:
        stations = self.resolve_stations(site)
        if not stations:
            stations = [
                TransitStop(
                    id="HB",
                    name="Hoboken Terminal",
                    subtitle="NJT Rail • Hoboken",
                    walk_min=11,
                    distance_m=880,
                    mode="rail",
                )
            ]
        now_ts = now_dt.timestamp()
        sample_trains = [
            ("MAIN", "Suffern", "#1163", "Trk 4", "BOARDING", 3),
            ("M&E", "Dover", "#6634", "Trk 9", "ON TIME", 9),
            ("PVL", "Spring Valley", "#1621", "Trk 2", "ON TIME", 16),
            ("BNTN", "Montclair State", "#1007", "Trk 12", "DELAYED 6m", 24),
            ("BC", "Waldwick", "#1261", "", "ON TIME", 33),
        ]
        schedules: list[TransitStopSchedule] = []
        for st in stations:
            deps = []
            for line, dest, tid, trk, status_text, mins_off in sample_trains[
                : self.limit
            ]:
                ep = now_ts + mins_off * 60
                deps.append(
                    Departure(
                        route=line,
                        headsign=dest,
                        stop_id=st.id,
                        eta_text=f"in {mins_off} mins ({format_clock(ep, tz=_NJT_TZ)})",
                        minutes=mins_off,
                        epoch=ep,
                        track=trk,
                        train_id=tid,
                        status_text=status_text,
                        is_live=True,
                        mode="rail",
                    )
                )
            schedules.append(
                TransitStopSchedule(stop=st, departures=tuple(deps), status=STATUS_OK)
            )
        return Observation(
            data=TransitSnapshot(
                agency="NJ Transit Rail",
                mode="rail",
                stops=tuple(schedules),
                title=self.title,
                subtitle=self.subtitle,
            ),
            status=STATUS_OK,
            as_of=now_ts,
            source=f"njt_rail:{self.feed_id}",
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
        now_ts = now_dt.timestamp()
        if is_mock:
            return self._build_mock(site, now_dt)

        site_key = (round(site.latitude, 4), round(site.longitude, 4))
        with self._lock:
            if (
                self._cache is not None
                and self._cache_key == site_key
                and (now_ts - self._cache_at) < self.cache_ttl
            ):
                return self._cache

        stations = self.resolve_stations(site)
        if not stations:
            obs = Observation(
                data=TransitSnapshot(
                    agency="NJ Transit Rail",
                    mode="rail",
                    stops=(),
                    title=self.title,
                    subtitle=self.subtitle,
                ),
                status=STATUS_EMPTY,
                as_of=now_ts,
                source=f"njt_rail:{self.feed_id}",
            )
            with self._lock:
                self._cache, self._cache_at, self._cache_key = obs, now_ts, site_key
            return obs

        schedules: list[TransitStopSchedule] = []
        any_ok = False
        any_err = False
        any_live = False
        for st in stations:
            status, deps = self._fetch_station(st.id, now_ts)
            if status == STATUS_OK:
                any_ok = True
                any_live = any_live or any(d.is_live for d in deps)
            elif status == STATUS_ERROR:
                any_err = True
            schedules.append(
                TransitStopSchedule(
                    stop=st,
                    departures=tuple(deps),
                    status=status,
                    error="Rail feed unavailable" if status == STATUS_ERROR else "",
                )
            )

        if any_ok:
            overall = STATUS_OK
        elif any_err and all(s.status == STATUS_ERROR for s in schedules):
            overall = STATUS_ERROR
        else:
            overall = STATUS_EMPTY

        if overall == STATUS_ERROR:
            with self._lock:
                if (
                    self._last_ok_snap is not None
                    and self._last_ok_key == site_key
                    and (now_ts - self._last_ok_at) <= MAX_STALE_SECS
                ):
                    return Observation(
                        data=self._last_ok_snap,
                        status=STATUS_STALE,
                        as_of=self._last_ok_at,
                        source=f"njt_rail:{self.feed_id}",
                        is_live=False,
                        error="NJ Transit rail feed unavailable",
                    )
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"njt_rail:{self.feed_id}",
                is_live=False,
                error="NJ Transit rail feed unavailable",
            )

        snap = TransitSnapshot(
            agency="NJ Transit Rail",
            mode="rail",
            stops=tuple(schedules),
            title=self.title,
            subtitle=self.subtitle,
        )
        obs = Observation(
            data=snap,
            status=overall,
            as_of=now_ts,
            source=f"njt_rail:{self.feed_id}",
            is_live=any_live,
        )
        with self._lock:
            self._cache, self._cache_at, self._cache_key = obs, now_ts, site_key
            if overall == STATUS_OK:
                self._last_ok_snap = snap
                self._last_ok_at = now_ts
                self._last_ok_key = site_key
        return obs
