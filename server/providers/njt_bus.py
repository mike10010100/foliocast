"""First-party NJ Transit Bus example provider (GTFSG2 + BUSDV2 + public GraphQL)."""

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
    GenericGTFSProvider,
    estimate_departure_epoch,
    format_eta,
)

load_dotenv_once()

_NJT_TZ = ZoneInfo("America/New_York")
MAX_STALE_SECS = 600
HOBOKEN_BOUNDS = (40.720, 40.770, -74.055, -74.015)

# Curated Hoboken Route 126 inbound stops (Washington St & Clinton St corridors).
HOBOKEN_126_STOPS: tuple[dict[str, Any], ...] = (
    {
        "id": "20508",
        "name": "Washington & 1st",
        "corridor": "washington",
        "subtitle": "Stop #20508 • via Washington St",
        "lat": 40.73710,
        "lon": -74.03050,
    },
    {
        "id": "20509",
        "name": "Washington & 3rd",
        "corridor": "washington",
        "subtitle": "Stop #20509 • via Washington St",
        "lat": 40.73970,
        "lon": -74.02980,
    },
    {
        "id": "20510",
        "name": "Washington & 5th",
        "corridor": "washington",
        "subtitle": "Stop #20510 • via Washington St",
        "lat": 40.74240,
        "lon": -74.02920,
    },
    {
        "id": "20511",
        "name": "Washington & 7th",
        "corridor": "washington",
        "subtitle": "Stop #20511 • via Washington St",
        "lat": 40.74510,
        "lon": -74.02860,
    },
    {
        "id": "20512",
        "name": "Washington & 9th",
        "corridor": "washington",
        "subtitle": "Stop #20512 • via Lincoln Tunnel",
        "lat": 40.74780,
        "lon": -74.02800,
    },
    {
        "id": "20513",
        "name": "Washington & 11th",
        "corridor": "washington",
        "subtitle": "Stop #20513 • via Lincoln Tunnel",
        "lat": 40.75050,
        "lon": -74.02740,
    },
    {
        "id": "20514",
        "name": "Washington & 13th",
        "corridor": "washington",
        "subtitle": "Stop #20514 • via Lincoln Tunnel",
        "lat": 40.75320,
        "lon": -74.02680,
    },
    {
        "id": "20515",
        "name": "Washington & 14th",
        "corridor": "washington",
        "subtitle": "Stop #20515 • via Lincoln Tunnel",
        "lat": 40.75460,
        "lon": -74.02650,
    },
    {
        "id": "20491",
        "name": "Clinton & 1st",
        "corridor": "clinton",
        "subtitle": "Stop #20491 • via Clinton Ave",
        "lat": 40.73790,
        "lon": -74.03530,
    },
    {
        "id": "20492",
        "name": "Clinton & 3rd",
        "corridor": "clinton",
        "subtitle": "Stop #20492 • via Clinton Ave",
        "lat": 40.74060,
        "lon": -74.03470,
    },
    {
        "id": "33053",
        "name": "Clinton & 5th",
        "corridor": "clinton",
        "subtitle": "Stop #33053 • via Clinton Ave",
        "lat": 40.74330,
        "lon": -74.03410,
    },
    {
        "id": "33054",
        "name": "Clinton & 7th",
        "corridor": "clinton",
        "subtitle": "Stop #33054 • via Clinton Ave",
        "lat": 40.74600,
        "lon": -74.03350,
    },
    {
        "id": "20494",
        "name": "Clinton & 9th",
        "corridor": "clinton",
        "subtitle": "Stop #20494 • via Clinton Ave",
        "lat": 40.74870,
        "lon": -74.03290,
    },
    {
        "id": "20495",
        "name": "Clinton & 11th",
        "corridor": "clinton",
        "subtitle": "Stop #20495 • via Clinton Ave",
        "lat": 40.75140,
        "lon": -74.03230,
    },
)

_HOBOKEN_BY_ID = {s["id"]: s for s in HOBOKEN_126_STOPS}

GRAPHQL_URL = "https://www.njtransit.com/api/graphql/graphql"
GRAPHQL_BUS_QUERY = """
query BusArrivalsByStopID($stopID: ID!) {
  getBusArrivalsByStopID(stopID: $stopID) {
    publicRoute
    header
    lanegate
    departuretime
    departurestatus
    schedDepTime
    vehicleId
    passload
  }
}
"""


def select_hoboken_126_stops(lat: float, lon: float) -> list[TransitStop]:
    """Selects nearest Washington St + nearest Clinton St Route 126 stops."""
    lat_min, lat_max, lon_min, lon_max = HOBOKEN_BOUNDS
    if not (lat_min <= lat <= lat_max and lon_min <= lon <= lon_max):
        return []
    out: list[TransitStop] = []
    for corridor in ("washington", "clinton"):
        cands = [s for s in HOBOKEN_126_STOPS if s["corridor"] == corridor]
        best = min(
            cands,
            key=lambda s: (pedestrian_distance(lat, lon, s["lat"], s["lon"]), s["id"]),
        )
        dist_m = pedestrian_distance(lat, lon, best["lat"], best["lon"])
        out.append(
            TransitStop(
                id=best["id"],
                name=best["name"],
                subtitle=best["subtitle"],
                walk_min=calculate_walk_minutes(dist_m),
                distance_m=dist_m,
                routes=("126",),
                mode="bus",
                direction="inbound",
                corridor=corridor,
                lat=best["lat"],
                lon=best["lon"],
            )
        )
    return out


class _NJTGTFSBackend(GenericGTFSProvider):
    """GTFSG2 subclass that injects NJT token auth on static + RT fetches."""

    def __init__(
        self,
        feed_id: str,
        route: str,
        username: str,
        password: str,
        base_url: str,
        cache_dir: str | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self._njt_user = username
        self._njt_pass = password
        self._njt_base = base_url.rstrip("/")
        self._token: str | None = None
        self._token_expiry: float = 0.0
        self._token_lock = threading.Lock()
        super().__init__(
            feed_id=feed_id,
            agency="NJ Transit Bus",
            mode="bus",
            static_url=f"{self._njt_base}/api/GTFSG2/getGTFS",
            trip_updates_url=f"{self._njt_base}/api/GTFSG2/getTripUpdates",
            vehicle_positions_url=f"{self._njt_base}/api/GTFSG2/getVehiclePositions",
            routes=[route] if route else [],
            cache_dir=cache_dir,
            session=session,
            tz=_NJT_TZ,
        )

    def _invalidate_token(self) -> None:
        with self._token_lock:
            self._token = None
            self._token_expiry = 0.0

    def _get_token(self) -> str:
        with self._token_lock:
            if self._token and time.time() < self._token_expiry:
                return self._token
            if not self._njt_user or not self._njt_pass:
                raise ValueError("Missing NJT_USERNAME / NJT_PASSWORD")
            with self._session_lock:
                resp = self.session.post(
                    f"{self._njt_base}/api/GTFSG2/authenticateUser",
                    data={"username": self._njt_user, "password": self._njt_pass},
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
            raise RuntimeError(f"NJ Transit GTFS auth failed: {redact(data)}")

    def _download_static_zip(self) -> bytes:
        for attempt in range(2):
            token = self._get_token()
            with self._static_session_lock:
                resp = self._static_session.get(
                    self.static_url, params={"token": token}, timeout=180
                )
            if getattr(resp, "status_code", None) in (401, 403) and attempt == 0:
                self._invalidate_token()
                continue
            resp.raise_for_status()
            return resp.content
        raise RuntimeError("NJ Transit GTFS static download unauthorized")

    def _download_rt_bytes(self, url: str, timeout: int) -> bytes:
        for attempt in range(2):
            token = self._get_token()
            with self._session_lock:
                resp = self.session.get(url, params={"token": token}, timeout=timeout)
            if getattr(resp, "status_code", None) in (401, 403) and attempt == 0:
                self._invalidate_token()
                continue
            resp.raise_for_status()
            return resp.content
        raise RuntimeError("NJ Transit GTFS realtime download unauthorized")


class NJTransitBusProvider(FeedProvider):
    """First-party NJ Transit Bus example provider."""

    feed_type = "njt_bus"

    def __init__(
        self,
        feed_id: str = "njt_bus",
        route: str = "126",
        stops: list[dict[str, Any]] | None = None,
        title: str = "",
        subtitle: str = "",
        username: str | None = None,
        password: str | None = None,
        base_url: str | None = None,
        cache_dir: str | None = None,
        cache_ttl: int = 30,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(feed_id)
        raw_user = (
            username
            or os.environ.get("NJT_USERNAME")
            or os.environ.get("NJT_API_USERNAME")
            or ""
        )
        self.username = raw_user.split("@")[0] if "@" in raw_user else raw_user
        self.password = (
            password
            or os.environ.get("NJT_PASSWORD")
            or os.environ.get("NJT_API_PASSWORD")
            or ""
        )
        self.base_url = (
            base_url
            or os.environ.get("NJT_BASE_URL")
            or "https://pcsdata.njtransit.com"
        ).rstrip("/")
        self.route = str(route or "126").strip()
        self.explicit_stops = [dict(s) for s in (stops or [])]
        self.title = title or f"NJ Transit Bus {self.route}"
        self.subtitle = subtitle
        self.cache_ttl = max(1, int(cache_ttl))
        self.session = session or create_retry_session()

        self._lock = threading.RLock()
        self._dv_token: str | None = None
        self._dv_token_expiry: float = 0.0
        self._cache: Observation[TransitSnapshot] | None = None
        self._cache_at: float = 0.0
        self._cache_key: tuple[float, float] | None = None
        self._last_ok_snap: TransitSnapshot | None = None
        self._last_ok_at: float = 0.0
        self._last_ok_key: tuple[float, float] | None = None

        self._gtfs = _NJTGTFSBackend(
            feed_id=f"{feed_id}_gtfs",
            route=self.route,
            username=self.username,
            password=self.password,
            base_url=os.environ.get("NJT_GTFS_BASE_URL", self.base_url),
            cache_dir=cache_dir,
            session=session,
        )

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass
        self._gtfs.close()

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None
            self._cache_at = 0.0
            self._cache_key = None
            self._last_ok_snap = None
            self._last_ok_at = 0.0
            self._last_ok_key = None
        self._gtfs.invalidate()

    def resolve_stops(self, site: SiteConfig) -> list[TransitStop]:
        if self.explicit_stops:
            out: list[TransitStop] = []
            for s in self.explicit_stops:
                sid = str(s.get("id") or "").strip()
                if not sid:
                    continue
                cat = _HOBOKEN_BY_ID.get(sid, {})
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
                    walk_min = 5
                    dist_m = 400
                out.append(
                    TransitStop(
                        id=sid,
                        name=str(s.get("name") or cat.get("name") or f"Stop #{sid}"),
                        subtitle=str(
                            s.get("subtitle") or cat.get("subtitle") or f"Stop #{sid}"
                        ),
                        walk_min=walk_min,
                        distance_m=dist_m,
                        routes=(str(s.get("route") or self.route),),
                        mode="bus",
                        direction=str(s.get("direction") or "inbound"),
                        corridor=str(s.get("corridor") or cat.get("corridor") or ""),
                        lat=float(lat) if lat is not None else None,
                        lon=float(lon) if lon is not None else None,
                    )
                )
            return out
        return select_hoboken_126_stops(site.latitude, site.longitude)

    def warm_up(self, site: SiteConfig) -> None:
        if not (self.username and self.password):
            return
        stops = self.resolve_stops(site)
        if stops:
            self._gtfs.stop_configs = [s.to_dict() for s in stops]
            self._gtfs.warm_up(site)

    def _get_busdv_token(self) -> str:
        with self._lock:
            if self._dv_token and time.time() < self._dv_token_expiry:
                return self._dv_token
            if not self.username or not self.password:
                raise ValueError("Missing NJT_USERNAME/NJT_PASSWORD")
            resp = self.session.post(
                f"{self.base_url}/api/BUSDV2/authenticateUser",
                data={"username": self.username, "password": self.password},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            if str(data.get("Authenticated")).lower() == "true" and data.get(
                "UserToken"
            ):
                self._dv_token = str(data["UserToken"])
                self._dv_token_expiry = time.time() + 82800
                return self._dv_token
            raise RuntimeError(f"NJ Transit BUSDV2 auth failed: {redact(data)}")

    def _fetch_graphql(self, stop_id: str) -> list[dict[str, Any]]:
        with self._lock:
            resp = self.session.post(
                GRAPHQL_URL,
                json={
                    "operationName": "BusArrivalsByStopID",
                    "variables": {"stopID": str(stop_id)},
                    "query": GRAPHQL_BUS_QUERY,
                },
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=10,
            )
            resp.raise_for_status()
            payload = resp.json()
        items = (payload.get("data") or {}).get("getBusArrivalsByStopID") or []
        out: list[dict[str, Any]] = []
        for item in items:
            pub_route = (item.get("publicRoute") or "").strip()
            if self.route and pub_route != self.route:
                continue
            out.append(
                {
                    "public_route": pub_route,
                    "header": item.get("header") or "",
                    "departuretime": item.get("departuretime") or "",
                    "departurestatus": item.get("departurestatus") or "",
                    "vehicle_id": item.get("vehicleId") or "",
                    "passload": item.get("passload") or "",
                }
            )
        return out

    def _fetch_busdv(self, stop_id: str) -> list[dict[str, Any]]:
        for attempt in range(2):
            token = self._get_busdv_token()
            with self._lock:
                resp = self.session.post(
                    f"{self.base_url}/api/BUSDV2/getBusDV",
                    data={
                        "token": token,
                        "stop": str(stop_id),
                        "route": self.route,
                        "direction": "",
                        "IP": "",
                    },
                    timeout=8,
                )
            if getattr(resp, "status_code", None) in (401, 403) and attempt == 0:
                with self._lock:
                    self._dv_token = None
                    self._dv_token_expiry = 0.0
                continue
            resp.raise_for_status()
            data = resp.json()
            msg = str(data.get("message") or "")
            raw_trips = data.get("DVTrip")
            if raw_trips is None or msg:
                low_msg = msg.lower()
                if attempt == 0 and any(
                    k in low_msg for k in ("token", "unauth", "invalid", "expired")
                ):
                    with self._lock:
                        self._dv_token = None
                        self._dv_token_expiry = 0.0
                    continue
                raise RuntimeError(f"BUSDV2 unusable ({redact(msg)})")
            return raw_trips
        raise RuntimeError("BUSDV2 unauthorized")

    def _fetch_stop_dv_or_graphql(
        self, stop_id: str, now_ts: float
    ) -> tuple[str, list[Departure]]:
        trips: list[dict[str, Any]]
        try:
            trips = self._fetch_busdv(stop_id)
        except Exception as e:
            try:
                trips = self._fetch_graphql(stop_id)
            except Exception as e2:
                print(
                    f"[NJTBus] Both BUSDV2 ({redact(e)}) and GraphQL ({redact(e2)}) failed."
                )
                return STATUS_ERROR, []

        deps: list[Departure] = []
        for t in trips:
            status = (t.get("departurestatus") or "").strip()
            dep_time = (t.get("departuretime") or "").strip()
            epoch = estimate_departure_epoch(status, dep_time, now=now_ts, tz=_NJT_TZ)
            mins = (
                max(0, int(round((epoch - now_ts) / 60.0)))
                if epoch is not None
                else None
            )
            eta_str = (
                f"{status} ({dep_time})"
                if status and dep_time
                else (status or dep_time or "Scheduled")
            )
            deps.append(
                Departure(
                    route=str(t.get("public_route") or self.route),
                    headsign=(t.get("header") or "").strip() or f"Route {self.route}",
                    stop_id=stop_id,
                    eta_text=eta_str,
                    minutes=mins,
                    epoch=epoch,
                    occupancy=str(t.get("passload") or ""),
                    vehicle_id=str(t.get("vehicle_id") or ""),
                    is_live=True,
                    mode="bus",
                )
            )
        return (STATUS_OK if deps else STATUS_EMPTY), deps

    def _build_mock(
        self, site: SiteConfig, now_dt: datetime.datetime
    ) -> Observation[TransitSnapshot]:
        stops = self.resolve_stops(site)
        if not stops:
            stops = [
                TransitStop(
                    id="20512",
                    name="Washington & 9th",
                    subtitle="Stop #20512 • via Lincoln Tunnel",
                    walk_min=3,
                    distance_m=259,
                    routes=(self.route,),
                    mode="bus",
                    corridor="washington",
                ),
                TransitStop(
                    id="20494",
                    name="Clinton & 9th",
                    subtitle="Stop #20494 • via Clinton Ave",
                    walk_min=3,
                    distance_m=276,
                    routes=(self.route,),
                    mode="bus",
                    corridor="clinton",
                ),
            ]
        now_epoch = now_dt.timestamp()
        schedules: list[TransitStopSchedule] = []
        presets = [
            [
                (4, "126 New York", "FEW_SEATS_AVAILABLE", True),
                (12, "126 New York", "MANY_SEATS_AVAILABLE", True),
                (22, "126 New York", "", False),
            ],
            [
                (7, "126 New York via Clinton", "MANY_SEATS_AVAILABLE", True),
                (19, "126 New York via Clinton", "", False),
                (31, "126 New York via Clinton", "", False),
            ],
        ]
        for idx, st in enumerate(stops):
            deps = []
            for mins_off, headsign, occ, live in presets[idx % len(presets)]:
                ep = now_epoch + mins_off * 60
                mins, eta_text = format_eta(ep, now_epoch, live=live, tz=_NJT_TZ)
                deps.append(
                    Departure(
                        route=self.route,
                        headsign=headsign,
                        stop_id=st.id,
                        eta_text=eta_text,
                        minutes=mins,
                        epoch=ep,
                        occupancy=occ,
                        is_live=live,
                        mode="bus",
                    )
                )
            schedules.append(
                TransitStopSchedule(stop=st, departures=tuple(deps), status=STATUS_OK)
            )
        return Observation(
            data=TransitSnapshot(
                agency="NJ Transit Bus",
                mode="bus",
                stops=tuple(schedules),
                title=self.title,
                subtitle=self.subtitle or f"Route {self.route} • Live Bus",
            ),
            status=STATUS_OK,
            as_of=now_epoch,
            source=f"njt_bus:{self.feed_id}",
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

        stops = self.resolve_stops(site)
        if not stops:
            obs = Observation(
                data=TransitSnapshot(
                    agency="NJ Transit Bus",
                    mode="bus",
                    stops=(),
                    title=self.title,
                    subtitle=self.subtitle,
                ),
                status=STATUS_EMPTY,
                as_of=now_ts,
                source=f"njt_bus:{self.feed_id}",
            )
            with self._lock:
                self._cache, self._cache_at, self._cache_key = obs, now_ts, site_key
            return obs

        # Tier 1: GTFSG2 static+RT if credentials are configured
        gtfs_by_stop: dict[str, TransitStopSchedule] = {}
        gtfs_stale = False
        if self.username and self.password:
            self._gtfs.stop_configs = [s.to_dict() for s in stops]
            gtfs_obs = self._gtfs.fetch(
                site, is_mock=False, allow_realtime=allow_realtime, now=now_dt
            )
            if gtfs_obs.data is not None and gtfs_obs.status in (
                STATUS_OK,
                STATUS_STALE,
                STATUS_EMPTY,
            ):
                gtfs_by_stop = {sc.stop.id: sc for sc in gtfs_obs.data.stops}
                gtfs_stale = gtfs_obs.status == STATUS_STALE

        schedules: list[TransitStopSchedule] = []
        any_ok = False
        any_error = False
        any_live = False
        for st in stops:
            gtfs_sched = gtfs_by_stop.get(st.id)
            if gtfs_sched is not None and gtfs_sched.departures:
                schedules.append(gtfs_sched)
                any_ok = True
                any_live = any_live or any(d.is_live for d in gtfs_sched.departures)
                continue
            if not allow_realtime:
                schedules.append(
                    TransitStopSchedule(
                        stop=st,
                        departures=(),
                        status=STATUS_EMPTY,
                    )
                )
                continue
            status, deps = self._fetch_stop_dv_or_graphql(st.id, now_ts)
            if status == STATUS_OK:
                any_ok = True
                any_live = True
            elif status == STATUS_ERROR:
                any_error = True
            schedules.append(
                TransitStopSchedule(
                    stop=st,
                    departures=tuple(deps),
                    status=status,
                    error="Upstream unavailable" if status == STATUS_ERROR else "",
                )
            )

        if any_ok:
            overall = STATUS_STALE if (gtfs_stale and not any_live) else STATUS_OK
        elif any_error and all(s.status == STATUS_ERROR for s in schedules):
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
                        source=f"njt_bus:{self.feed_id}",
                        is_live=False,
                        error="NJ Transit bus feed unavailable",
                    )
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"njt_bus:{self.feed_id}",
                is_live=False,
                error="NJ Transit bus feed unavailable",
            )

        snap = TransitSnapshot(
            agency="NJ Transit Bus",
            mode="bus",
            stops=tuple(schedules),
            title=self.title,
            subtitle=self.subtitle or f"Route {self.route}",
        )
        obs = Observation(
            data=snap,
            status=overall,
            as_of=now_ts,
            source=f"njt_bus:{self.feed_id}",
            is_live=any_live,
        )
        with self._lock:
            self._cache, self._cache_at, self._cache_key = obs, now_ts, site_key
            if overall == STATUS_OK:
                self._last_ok_snap = snap
                self._last_ok_at = now_ts
                self._last_ok_key = site_key
        return obs
