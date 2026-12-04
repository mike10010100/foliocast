"""Generic GTFS Static + GTFS-Realtime transit provider for any agency worldwide."""

from __future__ import annotations

import csv
import datetime
import io
import json
import os
import re
import threading
import time
import zipfile
from typing import Any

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
from paths import resolve_cache_dir
from site_config import SiteConfig

from providers import FeedProvider, is_valid_http_url, resolve_env_headers

try:
    from google.transit import gtfs_realtime_pb2

    REALTIME_AVAILABLE = True
except Exception:  # pragma: no cover
    REALTIME_AVAILABLE = False

_DAY_KEYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)

_OCCUPANCY = {
    0: "EMPTY",
    1: "MANY_SEATS_AVAILABLE",
    2: "FEW_SEATS_AVAILABLE",
    3: "STANDING_ROOM_ONLY",
    4: "CRUSHED_STANDING_ROOM_ONLY",
    5: "FULL",
    6: "NOT_ACCEPTING_PASSENGERS",
    7: "",
}

LIVE_MARK = "\u25cf "
SCHED_MARK = "\u25cb "

STATIC_TTL = 20 * 3600
LOOKBACK_SECS = 120
DELAY_PREFILTER_LOOKBACK_SECS = 3600
LOOKAHEAD_SECS = 3 * 3600
NEGATIVE_TTL = 15 * 60
REALTIME_TTL = 15

_DUE_RE = re.compile(
    r"\b(approach\w*|due|now|arriving|boarding|board|all aboard)\b", re.IGNORECASE
)
_MINS_RE = re.compile(r"\b(\d+)\s*min", re.IGNORECASE)
_CLOCK_RE = re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?(?:\s*([AaPp])\.?[Mm]\.?)?\b")


def hms_to_secs(value: str) -> int:
    """Parses a GTFS HH:MM:SS time (may exceed 24:00:00) into seconds."""
    try:
        h, m, s = (int(x) for x in value.strip().split(":"))
        return h * 3600 + m * 60 + s
    except Exception:
        return -1


def service_day_origin(
    service_date: datetime.date, tz: datetime.tzinfo | None = None
) -> float:
    """DST-safe GTFS service-day origin ('noon minus 12h' local time)."""
    noon = datetime.datetime(
        service_date.year, service_date.month, service_date.day, 12, 0, tzinfo=tz
    )
    return noon.timestamp() - 12 * 3600


def format_clock(epoch: float, tz: datetime.tzinfo | None = None) -> str:
    """Formats a unix epoch as a local 'H:MM AM/PM' clock string."""
    dt = (
        datetime.datetime.fromtimestamp(epoch, tz=tz)
        if tz is not None
        else datetime.datetime.fromtimestamp(epoch)
    )
    return dt.strftime("%I:%M %p").lstrip("0")


def format_eta(
    epoch: float,
    now_epoch: float,
    live: bool = False,
    tz: datetime.tzinfo | None = None,
) -> tuple[int, str]:
    """Returns (minutes, human ETA text) with live/scheduled glyph prefix."""
    mins = max(0, int(round((epoch - now_epoch) / 60.0)))
    mark = LIVE_MARK if live else SCHED_MARK
    return mins, f"{mark}in {mins} mins ({format_clock(epoch, tz=tz)})"


def estimate_departure_epoch(
    status: str,
    dep_time: str,
    now: float | None = None,
    tz: datetime.tzinfo | None = None,
) -> float | None:
    """Estimates unix departure timestamp from relative status or clock time."""
    now_ts = time.time() if now is None else now
    if status:
        m = _MINS_RE.search(status)
        if m:
            return now_ts + int(m.group(1)) * 60
        if _DUE_RE.search(status):
            return now_ts
    for text in (dep_time, status):
        m = _CLOCK_RE.search(text or "")
        if not m:
            continue
        hour, minute = int(m.group(1)), int(m.group(2))
        ampm = (m.group(3) or "").lower()
        if ampm:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if ampm == "p" else 0)
        if hour > 23 or minute > 59:
            continue
        local_now = (
            datetime.datetime.fromtimestamp(now_ts, tz=tz)
            if tz is not None
            else datetime.datetime.fromtimestamp(now_ts)
        )
        candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate.timestamp() < now_ts - 6 * 3600:
            candidate += datetime.timedelta(days=1)
        return candidate.timestamp()
    return None


class GenericGTFSProvider(FeedProvider):
    """Universal GTFS Static + GTFS-RT provider for any agency/mode worldwide."""

    feed_type = "gtfs"

    def __init__(
        self,
        feed_id: str,
        agency: str = "Transit",
        mode: str = "bus",
        static_url: str = "",
        trip_updates_url: str = "",
        vehicle_positions_url: str = "",
        headers: dict[str, str] | None = None,
        routes: list[str] | None = None,
        stops: list[dict[str, Any]] | None = None,
        title: str = "",
        subtitle: str = "",
        limit: int = 4,
        static_ttl: int = STATIC_TTL,
        realtime_ttl: int = REALTIME_TTL,
        cache_dir: str | None = None,
        session: requests.Session | None = None,
        tz: datetime.tzinfo | None = None,
    ) -> None:
        super().__init__(feed_id)
        self.agency = agency
        self.mode = mode
        self.static_url = static_url.strip()
        self.trip_updates_url = trip_updates_url.strip()
        self.vehicle_positions_url = vehicle_positions_url.strip()
        self.headers = dict(headers or {})
        self.routes = [str(r).strip() for r in (routes or []) if str(r).strip()]
        self.stop_configs = [dict(s) for s in (stops or [])]
        self.title = title or f"{agency} {mode.title()}"
        self.subtitle = subtitle
        self.limit = max(1, int(limit))
        self.static_ttl = max(60, int(static_ttl))
        self.realtime_ttl = max(1, int(realtime_ttl))
        self.cache_dir = cache_dir or resolve_cache_dir()
        self.session = session or requests.Session()
        self.tz = tz

        self._session_lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._build_lock = threading.Lock()
        self._realtime_lock = threading.Lock()

        self._index: dict[str, Any] | None = None
        self._last_failure: float = 0.0
        self._build_thread: threading.Thread | None = None
        self._realtime: dict[str, dict[str, Any]] | None = None
        self._realtime_at: float = 0.0
        self._occupancy: dict[str, dict[str, Any]] | None = None

    @property
    def _index_path(self) -> str:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in self.feed_id)
        return os.path.join(self.cache_dir, f"gtfs_{safe}_index.json")

    def _stop_ids(self, site: SiteConfig | None = None) -> list[str]:
        return [
            str(s.get("id") or "").strip()
            for s in self.stop_configs
            if str(s.get("id") or "").strip()
        ]

    def invalidate(self) -> None:
        with self._realtime_lock:
            self._realtime = None
            self._realtime_at = 0.0
            self._occupancy = None

    def _index_is_fresh(self, index: dict[str, Any], stop_ids: list[str]) -> bool:
        if not index:
            return False
        if index.get("routes") != self.routes or index.get("stops") != stop_ids:
            return False
        if time.time() - index.get("built_at", 0) > self.static_ttl:
            return False
        valid_until = index.get("valid_until", "")
        return (
            not valid_until or datetime.date.today().strftime("%Y%m%d") <= valid_until
        )

    def _load_cached_index(self, stop_ids: list[str]) -> dict[str, Any] | None:
        try:
            with open(self._index_path, encoding="utf-8") as f:
                idx = json.load(f)
            if self._index_is_fresh(idx, stop_ids):
                return idx
        except Exception:
            pass
        return None

    def _save_index(self, index: dict[str, Any]) -> None:
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            tmp = f"{self._index_path}.tmp.{os.getpid()}.{threading.get_ident()}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(index, f)
            os.replace(tmp, self._index_path)
        except Exception:
            pass

    def _download_static_zip(self) -> bytes:
        if not is_valid_http_url(self.static_url):
            raise ValueError(f"Invalid GTFS static URL: {self.static_url!r}")
        with self._session_lock:
            resp = self.session.get(
                self.static_url,
                headers=resolve_env_headers(self.headers),
                timeout=180,
            )
            resp.raise_for_status()
            return resp.content

    def _download_rt_bytes(self, url: str, timeout: int) -> bytes:
        if not is_valid_http_url(url):
            raise ValueError(f"Invalid GTFS-RT URL: {url!r}")
        with self._session_lock:
            resp = self.session.get(
                url,
                headers=resolve_env_headers(self.headers),
                timeout=timeout,
            )
            resp.raise_for_status()
            return resp.content

    def build_index(self, zip_bytes: bytes, stop_ids: list[str]) -> dict[str, Any]:
        """Parses standard GTFS zip (supporting calendar.txt and calendar_dates.txt)."""
        stop_set = set(stop_ids)
        route_filter = set(self.routes)
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
            services: dict[str, Any] = {}
            try:
                with z.open("calendar.txt") as f:
                    for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")):
                        services[r["service_id"]] = {
                            "days": [r[k] for k in _DAY_KEYS],
                            "start": r["start_date"],
                            "end": r["end_date"],
                        }
            except KeyError:
                pass

            exceptions: dict[str, dict[str, int]] = {}
            try:
                with z.open("calendar_dates.txt") as f:
                    for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")):
                        exceptions.setdefault(r["date"], {})[r["service_id"]] = int(
                            r["exception_type"]
                        )
            except KeyError:
                pass

            stop_meta: dict[str, dict[str, Any]] = {}
            try:
                with z.open("stops.txt") as f:
                    for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")):
                        sid = r.get("stop_id", "")
                        if sid in stop_set:
                            stop_meta[sid] = {
                                "name": (r.get("stop_name") or "").strip(),
                                "lat": float(r["stop_lat"])
                                if r.get("stop_lat")
                                else None,
                                "lon": float(r["stop_lon"])
                                if r.get("stop_lon")
                                else None,
                            }
            except KeyError:
                pass

            route_names: dict[str, str] = {}
            with z.open("routes.txt") as f:
                for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")):
                    rid = r["route_id"]
                    short = (
                        r.get("route_short_name") or r.get("route_long_name") or rid
                    ).strip()
                    if not route_filter or short in route_filter or rid in route_filter:
                        route_names[rid] = short

            trips: dict[str, Any] = {}
            with z.open("trips.txt") as f:
                for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")):
                    rid = r["route_id"]
                    if rid in route_names:
                        trips[r["trip_id"]] = {
                            "route": route_names[rid],
                            "headsign": (r.get("trip_headsign") or "").strip(),
                            "service_id": r.get("service_id", ""),
                            "direction": r.get("direction_id", ""),
                        }

            deps: dict[str, list[dict[str, Any]]] = {sid: [] for sid in stop_ids}
            with z.open("stop_times.txt") as f:
                for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")):
                    tid = r["trip_id"]
                    sid = r["stop_id"]
                    if tid in trips and sid in deps:
                        secs = hms_to_secs(
                            r.get("departure_time") or r.get("arrival_time") or ""
                        )
                        if secs >= 0:
                            deps[sid].append({"trip_id": tid, "secs": secs})
            for sid in deps:
                deps[sid].sort(key=lambda d: d["secs"])

            end_dates = [s["end"] for s in services.values() if s.get("end")]
            if not end_dates and exceptions:
                end_dates = list(exceptions.keys())
            valid_until = max(end_dates, default="")

            return {
                "routes": list(self.routes),
                "stops": list(stop_ids),
                "built_at": time.time(),
                "valid_until": valid_until,
                "stop_meta": stop_meta,
                "trips": trips,
                "deps": deps,
                "services": services,
                "exceptions": exceptions,
            }

    def active_services(self, index: dict[str, Any], date: datetime.date) -> set[str]:
        ymd = date.strftime("%Y%m%d")
        dow = date.weekday()
        active: set[str] = set()
        for sid, s in index.get("services", {}).items():
            if s["start"] <= ymd <= s["end"] and s["days"][dow] == "1":
                active.add(sid)
        for sid, typ in index.get("exceptions", {}).get(ymd, {}).items():
            if typ == 1:
                active.add(sid)
            elif typ == 2:
                active.discard(sid)
        return active

    def rebuild_index(self, stop_ids: list[str]) -> dict[str, Any] | None:
        with self._build_lock:
            with self._state_lock:
                current = self._index
                neg = bool(self._last_failure) and (
                    time.time() - self._last_failure < NEGATIVE_TTL
                )
            if current is not None and self._index_is_fresh(current, stop_ids):
                return current
            if neg:
                return current
            try:
                index = self.build_index(self._download_static_zip(), stop_ids)
            except Exception as e:
                with self._state_lock:
                    self._last_failure = time.time()
                print(
                    f"[GTFS:{self.feed_id}] static schedule unavailable ({redact(e)}); retrying later"
                )
                return current
            with self._state_lock:
                self._index = index
                self._last_failure = 0.0
            self._save_index(index)
            return index

    def ensure_index(
        self, stop_ids: list[str], wait: bool = False
    ) -> dict[str, Any] | None:
        with self._state_lock:
            current = self._index
        if current is not None and self._index_is_fresh(current, stop_ids):
            return current
        if current is None:
            cached = self._load_cached_index(stop_ids)
            if cached is not None:
                with self._state_lock:
                    self._index = cached
                return cached
        if wait:
            return self.rebuild_index(stop_ids)
        with self._state_lock:
            neg = bool(self._last_failure) and (
                time.time() - self._last_failure < NEGATIVE_TTL
            )
            if not neg and (
                self._build_thread is None or not self._build_thread.is_alive()
            ):
                self._build_thread = threading.Thread(
                    target=self.rebuild_index,
                    args=(list(stop_ids),),
                    daemon=True,
                    name=f"GTFSRebuild-{self.feed_id}",
                )
                self._build_thread.start()
        return current

    def warm_up(self, site: SiteConfig) -> None:
        stop_ids = self._stop_ids(site)
        if stop_ids and self.static_url:
            self.ensure_index(stop_ids, wait=True)

    def _fetch_realtime(
        self, stop_ids: list[str], known_trips: dict[str, Any]
    ) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        with self._realtime_lock:
            if (
                self._realtime is not None
                and time.time() - self._realtime_at < self.realtime_ttl
            ):
                return self._realtime, self._occupancy or {}

            rt: dict[str, dict[str, Any]] = {}
            occ: dict[str, dict[str, Any]] = {}
            if REALTIME_AVAILABLE and self.trip_updates_url:
                try:
                    raw = self._download_rt_bytes(self.trip_updates_url, timeout=30)
                    feed = gtfs_realtime_pb2.FeedMessage()
                    feed.ParseFromString(raw)
                    stop_set = set(stop_ids)
                    for entity in feed.entity:
                        if not entity.HasField("trip_update"):
                            continue
                        tu = entity.trip_update
                        tid = tu.trip.trip_id
                        if known_trips and tid not in known_trips:
                            continue
                        vid = (
                            tu.vehicle.id
                            if tu.HasField("vehicle") and tu.vehicle.id
                            else ""
                        )
                        for stu in tu.stop_time_update:
                            sid = stu.stop_id
                            if stop_set and sid not in stop_set:
                                continue
                            when = None
                            delay = None
                            if stu.HasField("departure"):
                                if stu.departure.HasField("time"):
                                    when = stu.departure.time
                                if stu.departure.HasField("delay"):
                                    delay = stu.departure.delay
                            elif stu.HasField("arrival"):
                                if stu.arrival.HasField("time"):
                                    when = stu.arrival.time
                                if stu.arrival.HasField("delay"):
                                    delay = stu.arrival.delay
                            rt.setdefault(tid, {})[sid] = {
                                "time": when,
                                "delay": delay,
                                "vehicle_id": vid,
                            }
                except Exception as e:
                    print(f"[GTFS:{self.feed_id}] realtime unavailable ({redact(e)})")

            if REALTIME_AVAILABLE and self.vehicle_positions_url:
                try:
                    raw = self._download_rt_bytes(
                        self.vehicle_positions_url, timeout=20
                    )
                    feed = gtfs_realtime_pb2.FeedMessage()
                    feed.ParseFromString(raw)
                    for entity in feed.entity:
                        if not entity.HasField("vehicle"):
                            continue
                        v = entity.vehicle
                        tid = v.trip.trip_id
                        if not tid or (known_trips and tid not in known_trips):
                            continue
                        occ[tid] = {
                            "occupancy": _OCCUPANCY.get(v.occupancy_status, ""),
                            "vehicle_id": v.vehicle.id or "",
                        }
                except Exception as e:
                    print(f"[GTFS:{self.feed_id}] vehicles unavailable ({redact(e)})")

            self._realtime = rt
            self._occupancy = occ
            self._realtime_at = time.time()
            return rt, occ

    def _resolve_stops(
        self, site: SiteConfig, stop_meta: dict[str, Any] | None = None
    ) -> list[TransitStop]:
        meta = stop_meta or {}
        out: list[TransitStop] = []
        for s in self.stop_configs:
            sid = str(s.get("id") or "").strip()
            if not sid:
                continue
            gtfs_info = meta.get(sid, {})
            lat = s.get("lat", gtfs_info.get("lat"))
            lon = s.get("lon", gtfs_info.get("lon"))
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
            name = str(s.get("name") or gtfs_info.get("name") or f"Stop #{sid}")
            subtitle = str(s.get("subtitle") or f"Stop #{sid}")
            routes = tuple(str(r) for r in (s.get("routes") or self.routes))
            out.append(
                TransitStop(
                    id=sid,
                    name=name,
                    subtitle=subtitle,
                    walk_min=walk_min,
                    distance_m=dist_m,
                    routes=routes,
                    mode=str(s.get("mode") or self.mode),
                    direction=str(s.get("direction") or ""),
                    corridor=str(s.get("corridor") or ""),
                    lat=float(lat) if lat is not None else None,
                    lon=float(lon) if lon is not None else None,
                )
            )
        return out

    def _compute_departures(
        self,
        index: dict[str, Any],
        stop_id: str,
        now_dt: datetime.datetime,
        realtime: dict[str, dict[str, Any]],
        occupancy: dict[str, dict[str, Any]],
    ) -> list[Departure]:
        now_epoch = now_dt.timestamp()
        tz = now_dt.tzinfo or self.tz
        today = now_dt.astimezone(tz).date() if tz is not None else now_dt.date()
        service_days = [
            (
                self.active_services(index, d),
                service_day_origin(d, tz),
            )
            for d in (today - datetime.timedelta(days=1), today)
        ]

        by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
        for active, origin in service_days:
            for d in index.get("deps", {}).get(stop_id, []):
                trip = index.get("trips", {}).get(d["trip_id"])
                if not trip or trip["service_id"] not in active:
                    continue
                sched_epoch = origin + d["secs"]
                # Broad pre-filter so delayed departures aren't dropped before applying RT.
                if (
                    sched_epoch < now_epoch - DELAY_PREFILTER_LOOKBACK_SECS
                    or sched_epoch > now_epoch + LOOKAHEAD_SECS
                ):
                    continue
                pred = (realtime.get(d["trip_id"]) or {}).get(stop_id)
                veh = occupancy.get(d["trip_id"]) or {}
                if pred and pred.get("time"):
                    epoch, live = float(pred["time"]), True
                elif pred and pred.get("delay") is not None:
                    epoch, live = sched_epoch + float(pred["delay"]), True
                else:
                    epoch, live = sched_epoch, False

                if (
                    epoch < now_epoch - LOOKBACK_SECS
                    or epoch > now_epoch + LOOKAHEAD_SECS
                ):
                    continue

                key = (
                    int(sched_epoch // 60),
                    trip.get("route", ""),
                    trip["headsign"],
                    trip["direction"],
                )
                row = {
                    "route": trip.get("route")
                    or (self.routes[0] if self.routes else ""),
                    "headsign": trip["headsign"],
                    "epoch": epoch,
                    "live": live,
                    "vehicle_id": (pred or {}).get("vehicle_id")
                    or veh.get("vehicle_id")
                    or "",
                    "occupancy": veh.get("occupancy") or "",
                }
                if key not in by_key or (live and not by_key[key]["live"]):
                    by_key[key] = row

        rows = sorted(by_key.values(), key=lambda r: r["epoch"])[: self.limit]
        departures: list[Departure] = []
        for r in rows:
            mins, eta_text = format_eta(r["epoch"], now_epoch, live=r["live"], tz=tz)
            departures.append(
                Departure(
                    route=str(r["route"]),
                    headsign=r["headsign"] or f"{r['route']} {self.mode}",
                    stop_id=stop_id,
                    eta_text=eta_text,
                    minutes=mins,
                    epoch=r["epoch"],
                    occupancy=r["occupancy"],
                    vehicle_id=r["vehicle_id"],
                    is_live=r["live"],
                    mode=self.mode,
                )
            )
        return departures

    def _build_mock(
        self, site: SiteConfig, now_dt: datetime.datetime
    ) -> Observation[TransitSnapshot]:
        stops = self._resolve_stops(site)
        if not stops:
            stops = [
                TransitStop(
                    id="stop-1",
                    name=f"{site.name} Stop",
                    subtitle=f"{self.agency} {self.mode.title()}",
                    walk_min=4,
                    distance_m=320,
                    routes=tuple(self.routes or ["1"]),
                    mode=self.mode,
                )
            ]
        now_epoch = now_dt.timestamp()
        tz = now_dt.tzinfo or self.tz
        route = self.routes[0] if self.routes else "1"
        schedules: list[TransitStopSchedule] = []
        for idx, st in enumerate(stops):
            offsets = (4 + idx * 2, 13 + idx * 2, 24 + idx * 2)
            deps = []
            for j, mins_off in enumerate(offsets):
                ep = now_epoch + mins_off * 60
                mins, eta_text = format_eta(ep, now_epoch, live=(j < 2), tz=tz)
                deps.append(
                    Departure(
                        route=st.routes[0] if st.routes else route,
                        headsign=f"{self.agency} Express"
                        if j == 0
                        else f"{self.agency} Local",
                        stop_id=st.id,
                        eta_text=eta_text,
                        minutes=mins,
                        epoch=ep,
                        is_live=(j < 2),
                        mode=st.mode,
                    )
                )
            schedules.append(
                TransitStopSchedule(stop=st, departures=tuple(deps), status=STATUS_OK)
            )
        return Observation(
            data=TransitSnapshot(
                agency=self.agency,
                mode=self.mode,
                stops=tuple(schedules),
                title=self.title,
                subtitle=self.subtitle,
            ),
            status=STATUS_OK,
            as_of=now_epoch,
            source=f"gtfs:{self.feed_id}",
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
        now_dt = now or datetime.datetime.now()
        if is_mock:
            return self._build_mock(site, now_dt)

        stop_ids = self._stop_ids(site)
        if not stop_ids:
            return Observation(
                data=TransitSnapshot(
                    agency=self.agency,
                    mode=self.mode,
                    stops=(),
                    title=self.title,
                    subtitle=self.subtitle,
                ),
                status=STATUS_EMPTY,
                as_of=now_dt.timestamp(),
                source=f"gtfs:{self.feed_id}",
            )

        index = self.ensure_index(stop_ids, wait=False)
        if not index:
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"gtfs:{self.feed_id}",
                error="Static GTFS schedule not yet available",
            )

        realtime: dict[str, dict[str, Any]] = {}
        occupancy: dict[str, dict[str, Any]] = {}
        if allow_realtime and (self.trip_updates_url or self.vehicle_positions_url):
            realtime, occupancy = self._fetch_realtime(stop_ids, index.get("trips", {}))

        stops = self._resolve_stops(site, index.get("stop_meta"))
        schedules: list[TransitStopSchedule] = []
        any_live = False
        any_deps = False
        for st in stops:
            deps = self._compute_departures(index, st.id, now_dt, realtime, occupancy)
            any_live = any_live or any(d.is_live for d in deps)
            any_deps = any_deps or bool(deps)
            schedules.append(
                TransitStopSchedule(
                    stop=st,
                    departures=tuple(deps),
                    status=STATUS_OK if deps else STATUS_EMPTY,
                )
            )

        stale = not self._index_is_fresh(index, stop_ids)
        overall_status = (
            STATUS_STALE if stale else (STATUS_OK if any_deps else STATUS_EMPTY)
        )
        return Observation(
            data=TransitSnapshot(
                agency=self.agency,
                mode=self.mode,
                stops=tuple(schedules),
                title=self.title,
                subtitle=self.subtitle,
            ),
            status=overall_status,
            as_of=now_dt.timestamp(),
            source=f"gtfs:{self.feed_id}",
            is_live=any_live,
        )
