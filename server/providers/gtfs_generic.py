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
from site_config import SiteConfig, site_now, site_timezone

from providers import (
    FeedProvider,
    create_retry_session,
    is_valid_http_url,
    resolve_env_headers,
    resolve_env_string,
)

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
RT_STALE_MAX_AGE = 600
RT_NEGATIVE_TTL = 15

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
        elif candidate.timestamp() > now_ts + 18 * 3600:
            candidate -= datetime.timedelta(days=1)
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
        trip_updates_urls: list[str] | None = None,
        vehicle_positions_url: str = "",
        vehicle_positions_urls: list[str] | None = None,
        headers: dict[str, str] | None = None,
        routes: list[str] | None = None,
        stops: list[dict[str, Any]] | None = None,
        headsigns: dict[str, str] | None = None,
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
        tu_urls: list[str] = []
        for u in [trip_updates_url, *(trip_updates_urls or [])]:
            su = str(u or "").strip()
            if su and su not in tu_urls:
                tu_urls.append(su)
        self.trip_updates_urls = tu_urls
        self.trip_updates_url = tu_urls[0] if tu_urls else ""

        vp_urls: list[str] = []
        for u in [vehicle_positions_url, *(vehicle_positions_urls or [])]:
            su = str(u or "").strip()
            if su and su not in vp_urls:
                vp_urls.append(su)
        self.vehicle_positions_urls = vp_urls
        self.vehicle_positions_url = vp_urls[0] if vp_urls else ""

        self.headers = dict(headers or {})
        self.routes = [str(r).strip() for r in (routes or []) if str(r).strip()]
        self.stop_configs = [dict(s) for s in (stops or [])]
        self.headsigns = {
            str(k).strip(): str(v).strip()
            for k, v in (headsigns or {}).items()
            if str(k).strip() and str(v).strip()
        }
        self.title = title or f"{agency} {mode.title()}"
        self.subtitle = subtitle
        self.limit = max(1, int(limit))
        self.static_ttl = max(60, int(static_ttl))
        self.realtime_ttl = max(1, int(realtime_ttl))
        self.cache_dir = cache_dir or resolve_cache_dir()
        self.session = session or create_retry_session()
        self._static_session = session or create_retry_session()
        self.tz = tz

        self._session_lock = threading.RLock()
        self._static_session_lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._build_lock = threading.Lock()
        self._realtime_lock = threading.Lock()

        self._index: dict[str, Any] | None = None
        self._last_failure: float = 0.0
        self._build_thread: threading.Thread | None = None
        self._realtime: dict[str, dict[str, Any]] | None = None
        self._realtime_at: float = 0.0
        self._realtime_ok: bool = False
        self._rt_last_fail: float = 0.0
        self._occupancy: dict[str, dict[str, Any]] | None = None

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass
        if self._static_session is not self.session:
            try:
                self._static_session.close()
            except Exception:
                pass

    @property
    def _index_path(self) -> str:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in self.feed_id)
        return os.path.join(self.cache_dir, f"gtfs_{safe}_index.json")

    @staticmethod
    def _member_stop_ids(stop_cfg: dict[str, Any]) -> list[str]:
        out: list[str] = []
        primary = str(stop_cfg.get("id") or "").strip()
        if primary:
            out.append(primary)
        raw_ids = stop_cfg.get("ids") or stop_cfg.get("stop_ids") or []
        if isinstance(raw_ids, list):
            for x in raw_ids:
                sx = str(x or "").strip()
                if sx and sx not in out:
                    out.append(sx)
        return out

    def _stop_ids(self, site: SiteConfig | None = None) -> list[str]:
        out: list[str] = []
        for s in list(self.stop_configs):
            for sid in self._member_stop_ids(s):
                if sid not in out:
                    out.append(sid)
        return out

    def invalidate(self) -> None:
        with self._realtime_lock:
            self._realtime = None
            self._realtime_at = 0.0
            self._rt_last_fail = 0.0
            self._occupancy = None

    def _index_is_fresh(
        self,
        index: dict[str, Any],
        stop_ids: list[str],
        tz: datetime.tzinfo | None = None,
    ) -> bool:
        if not index:
            return False
        if index.get("routes") != self.routes or index.get("stops") != stop_ids:
            return False
        if index.get("static_url") and index.get("static_url") != self.static_url:
            return False
        if time.time() - index.get("built_at", 0) > self.static_ttl:
            return False
        valid_until = index.get("valid_until", "")
        if not valid_until:
            return True
        eff_tz = tz or self.tz
        today = (
            datetime.datetime.now(eff_tz).date()
            if eff_tz is not None
            else datetime.date.today()
        )
        return today.strftime("%Y%m%d") <= valid_until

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
        tmp = f"{self._index_path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(index, f)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            os.replace(tmp, self._index_path)
        except Exception:
            pass
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def _download_static_zip(self) -> bytes:
        resolved = resolve_env_string(self.static_url)
        if not is_valid_http_url(resolved):
            raise ValueError(f"Invalid GTFS static URL: {redact(self.static_url)!r}")
        with self._static_session_lock:
            resp = self._static_session.get(
                resolved,
                headers=resolve_env_headers(self.headers),
                timeout=180,
            )
            resp.raise_for_status()
            return resp.content

    def _download_rt_bytes(self, url: str, timeout: int) -> bytes:
        resolved = resolve_env_string(url)
        if not is_valid_http_url(resolved):
            raise ValueError(f"Invalid GTFS-RT URL: {redact(url)!r}")
        with self._session_lock:
            resp = self.session.get(
                resolved,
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
            children_map: dict[str, list[str]] = {sid: [sid] for sid in stop_ids}
            reverse_stop_map: dict[str, list[str]] = {sid: [sid] for sid in stop_ids}
            try:
                with z.open("stops.txt") as f:
                    for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")):
                        sid = (r.get("stop_id") or "").strip()
                        parent = (r.get("parent_station") or "").strip()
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
                        if parent and parent in stop_set and sid:
                            if sid not in children_map[parent]:
                                children_map[parent].append(sid)
                            reverse_stop_map.setdefault(sid, [])
                            if parent not in reverse_stop_map[sid]:
                                reverse_stop_map[sid].append(parent)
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
                            "route_id": rid,
                            "headsign": (r.get("trip_headsign") or "").strip(),
                            "service_id": r.get("service_id", ""),
                            "direction": r.get("direction_id", ""),
                        }

            deps: dict[str, list[dict[str, Any]]] = {sid: [] for sid in stop_ids}
            used_trips: set[str] = set()
            with z.open("stop_times.txt") as f:
                for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")):
                    tid = r["trip_id"]
                    sid = r["stop_id"]
                    if tid in trips and sid in reverse_stop_map:
                        secs = hms_to_secs(
                            r.get("departure_time") or r.get("arrival_time") or ""
                        )
                        if secs >= 0:
                            used_trips.add(tid)
                            for bucket in reverse_stop_map[sid]:
                                deps[bucket].append(
                                    {"trip_id": tid, "secs": secs, "stop_id": sid}
                                )
            for sid in deps:
                deps[sid].sort(key=lambda d: d["secs"])
            trips = {tid: trips[tid] for tid in used_trips if tid in trips}

            end_dates = [s["end"] for s in services.values() if s.get("end")]
            if not end_dates and exceptions:
                end_dates = list(exceptions.keys())
            valid_until = max(end_dates, default="")

            return {
                "routes": list(self.routes),
                "stops": list(stop_ids),
                "static_url": self.static_url,
                "route_names": route_names,
                "built_at": time.time(),
                "valid_until": valid_until,
                "stop_meta": stop_meta,
                "children_map": children_map,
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
        self, stop_ids: list[str], known_trips: dict[str, Any] | None = None
    ) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        with self._realtime_lock:
            now_mono = time.time()
            if (
                self._realtime is not None
                and now_mono - self._realtime_at < self.realtime_ttl
            ):
                return self._realtime, self._occupancy or {}
            if self._rt_last_fail and (
                now_mono - self._rt_last_fail < min(self.realtime_ttl, RT_NEGATIVE_TTL)
            ):
                if (
                    self._realtime is not None
                    and (now_mono - self._realtime_at) <= RT_STALE_MAX_AGE
                ):
                    return self._realtime, self._occupancy or {}
                return {}, {}

            rt: dict[str, dict[str, Any]] = {}
            occ: dict[str, dict[str, Any]] = {}
            stop_set = set(stop_ids)
            route_filter = set(self.routes)
            any_tu_ok = False

            if REALTIME_AVAILABLE and self.trip_updates_urls:
                for url in self.trip_updates_urls:
                    try:
                        raw = self._download_rt_bytes(url, timeout=30)
                        feed = gtfs_realtime_pb2.FeedMessage()
                        feed.ParseFromString(raw)
                        any_tu_ok = True
                        for entity in feed.entity:
                            if not entity.HasField("trip_update"):
                                continue
                            tu = entity.trip_update
                            tid = tu.trip.trip_id or entity.id
                            if tu.trip.schedule_relationship == 3:
                                rt.setdefault(tid, {})["__canceled__"] = True
                                continue
                            rid = (tu.trip.route_id or "").strip()
                            if (
                                route_filter
                                and rid
                                and rid not in route_filter
                                and (not known_trips or tid not in known_trips)
                            ):
                                continue
                            vid = (
                                tu.vehicle.id
                                if tu.HasField("vehicle") and tu.vehicle.id
                                else ""
                            )
                            last_stop = (
                                tu.stop_time_update[-1].stop_id
                                if tu.stop_time_update
                                else ""
                            )
                            dir_id = (
                                str(tu.trip.direction_id)
                                if tu.trip.HasField("direction_id")
                                else ""
                            )
                            for stu in tu.stop_time_update:
                                sid = stu.stop_id
                                if stop_set and sid not in stop_set:
                                    continue
                                if stu.schedule_relationship == 1:
                                    rt.setdefault(tid, {})[sid] = {"skipped": True}
                                    continue
                                when = None
                                delay = None
                                if stu.HasField("departure"):
                                    if (
                                        stu.departure.HasField("time")
                                        and stu.departure.time > 0
                                    ):
                                        when = stu.departure.time
                                    if stu.departure.HasField("delay"):
                                        delay = stu.departure.delay
                                if when is None and stu.HasField("arrival"):
                                    if (
                                        stu.arrival.HasField("time")
                                        and stu.arrival.time > 0
                                    ):
                                        when = stu.arrival.time
                                    if delay is None and stu.arrival.HasField("delay"):
                                        delay = stu.arrival.delay
                                rt.setdefault(tid, {})[sid] = {
                                    "time": when,
                                    "delay": delay,
                                    "vehicle_id": vid,
                                    "route_id": rid,
                                    "direction_id": dir_id,
                                    "last_stop_id": last_stop,
                                }
                    except Exception as e:
                        print(
                            f"[GTFS:{self.feed_id}] realtime unavailable ({redact(e)})"
                        )

            if REALTIME_AVAILABLE and self.vehicle_positions_urls:
                for url in self.vehicle_positions_urls:
                    try:
                        raw = self._download_rt_bytes(url, timeout=20)
                        feed = gtfs_realtime_pb2.FeedMessage()
                        feed.ParseFromString(raw)
                        for entity in feed.entity:
                            if not entity.HasField("vehicle"):
                                continue
                            v = entity.vehicle
                            tid = v.trip.trip_id
                            if not tid:
                                continue
                            occ[tid] = {
                                "occupancy": _OCCUPANCY.get(v.occupancy_status, ""),
                                "vehicle_id": v.vehicle.id or "",
                            }
                    except Exception as e:
                        print(
                            f"[GTFS:{self.feed_id}] vehicles unavailable ({redact(e)})"
                        )

            if self.trip_updates_urls and not any_tu_ok:
                self._rt_last_fail = time.time()
                self._realtime_ok = False
                if (
                    self._realtime is not None
                    and (self._rt_last_fail - self._realtime_at) <= RT_STALE_MAX_AGE
                ):
                    return self._realtime, self._occupancy or {}
                self._realtime = None
                self._occupancy = None
                return {}, {}

            self._realtime = rt
            self._occupancy = occ
            self._realtime_at = time.time()
            self._rt_last_fail = 0.0
            self._realtime_ok = any_tu_ok or not self.trip_updates_urls
            return rt, occ

    def _resolve_stops(
        self, site: SiteConfig, stop_meta: dict[str, Any] | None = None
    ) -> list[TransitStop]:
        meta = stop_meta or {}
        out: list[TransitStop] = []
        for s in list(self.stop_configs):
            members = self._member_stop_ids(s)
            if not members:
                continue
            sid = members[0]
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

    def _expand_stop_members(
        self,
        stop_cfg: dict[str, Any],
        children_map: dict[str, list[str]] | None = None,
    ) -> list[str]:
        cmap = children_map or {}
        expanded: list[str] = []
        for mid in self._member_stop_ids(stop_cfg):
            if mid not in expanded:
                expanded.append(mid)
            for child in cmap.get(mid, ()):
                if child not in expanded:
                    expanded.append(child)
        return expanded

    def _compute_departures(
        self,
        index: dict[str, Any] | None,
        stop_id: str,
        now_dt: datetime.datetime,
        realtime: dict[str, dict[str, Any]],
        occupancy: dict[str, dict[str, Any]],
        *,
        member_ids: list[str] | None = None,
        stop_cfg: dict[str, Any] | None = None,
        site: SiteConfig | None = None,
    ) -> list[Departure]:
        now_epoch = now_dt.timestamp()
        tz = (
            now_dt.tzinfo
            or self.tz
            or (site_timezone(site) if site is not None else None)
        )
        today = (
            now_dt.astimezone(tz).date()
            if (tz is not None and now_dt.tzinfo is not None)
            else now_dt.date()
        )
        cfg = stop_cfg or {}
        stop_route_filter = {
            str(r).strip() for r in (cfg.get("routes") or self.routes) if str(r).strip()
        }
        children_map = (index or {}).get("children_map", {})
        route_names = (index or {}).get("route_names", {})
        lookup_ids = list(member_ids or [stop_id])
        expanded_rt_ids: set[str] = set()
        for mid in lookup_ids:
            expanded_rt_ids.add(mid)
            expanded_rt_ids.update(children_map.get(mid, ()))

        by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
        matched_rt_keys: set[tuple[str, str]] = set()

        if index:
            service_days = [
                (
                    self.active_services(index, d),
                    service_day_origin(d, tz),
                )
                for d in (
                    today - datetime.timedelta(days=1),
                    today,
                    today + datetime.timedelta(days=1),
                )
            ]
            for active, origin in service_days:
                for bucket_id in lookup_ids:
                    for d in index.get("deps", {}).get(bucket_id, []):
                        trip = index.get("trips", {}).get(d["trip_id"])
                        if not trip or trip["service_id"] not in active:
                            continue
                        route_name = trip.get("route") or (
                            self.routes[0] if self.routes else ""
                        )
                        route_id = str(trip.get("route_id") or "")
                        if (
                            stop_route_filter
                            and route_name not in stop_route_filter
                            and route_id not in stop_route_filter
                        ):
                            continue
                        sched_epoch = origin + d["secs"]
                        if (
                            sched_epoch < now_epoch - DELAY_PREFILTER_LOOKBACK_SECS
                            or sched_epoch > now_epoch + LOOKAHEAD_SECS
                        ):
                            continue
                        child_sid = d.get("stop_id") or bucket_id
                        trip_rt = realtime.get(d["trip_id"]) or {}
                        if trip_rt.get("__canceled__"):
                            continue
                        pred = trip_rt.get(child_sid) or trip_rt.get(bucket_id)
                        if isinstance(pred, dict):
                            matched_rt_keys.add((d["trip_id"], child_sid))
                            matched_rt_keys.add((d["trip_id"], bucket_id))
                            if pred.get("skipped"):
                                continue
                        else:
                            pred = None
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

                        key: tuple[Any, ...] = (
                            int(sched_epoch // 60),
                            route_name,
                            trip["headsign"],
                            trip["direction"],
                        )
                        row = {
                            "route": route_name,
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

        # Merge RT-only and unscheduled/dynamic GTFS-RT trips (e.g. MTA Subway, added trains)
        static_trips = (index or {}).get("trips", {})
        for tid, stop_preds in realtime.items():
            if stop_preds.get("__canceled__"):
                continue
            for sid, pred in stop_preds.items():
                if (
                    sid == "__canceled__"
                    or not isinstance(pred, dict)
                    or pred.get("skipped")
                    or sid not in expanded_rt_ids
                    or (tid, sid) in matched_rt_keys
                ):
                    continue
                when = pred.get("time")
                if not when:
                    continue
                epoch = float(when)
                if (
                    epoch < now_epoch - LOOKBACK_SECS
                    or epoch > now_epoch + LOOKAHEAD_SECS
                ):
                    continue
                st_trip = static_trips.get(tid) or {}
                raw_rid = str(
                    pred.get("route_id") or st_trip.get("route_id") or ""
                ).strip()
                route_name = str(
                    route_names.get(raw_rid) or st_trip.get("route") or raw_rid or ""
                ).strip() or (self.routes[0] if self.routes else "")
                if (
                    stop_route_filter
                    and route_name not in stop_route_filter
                    and raw_rid not in stop_route_filter
                ):
                    continue
                last_sid = str(pred.get("last_stop_id") or "")
                headsign = (
                    st_trip.get("headsign")
                    or self.headsigns.get(last_sid)
                    or self.headsigns.get(route_name)
                    or str(cfg.get("headsign") or cfg.get("direction") or "").strip()
                )
                veh = occupancy.get(tid) or {}
                rt_key: tuple[Any, ...] = (
                    "rt",
                    tid,
                    sid,
                )
                by_key[rt_key] = {
                    "route": route_name,
                    "headsign": headsign,
                    "epoch": epoch,
                    "live": True,
                    "vehicle_id": pred.get("vehicle_id") or veh.get("vehicle_id") or "",
                    "occupancy": veh.get("occupancy") or "",
                }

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
                r_code = (
                    st.routes[j % len(st.routes)]
                    if st.routes
                    else (self.routes[j % len(self.routes)] if self.routes else route)
                )
                deps.append(
                    Departure(
                        route=r_code,
                        headsign=st.direction
                        or (
                            f"{self.agency} Express"
                            if j == 0
                            else f"{self.agency} Local"
                        ),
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
        now_dt = now or site_now(site)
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

        index: dict[str, Any] | None = None
        if self.static_url:
            index = self.ensure_index(stop_ids, wait=False)
            if not index and not self.trip_updates_urls:
                return Observation(
                    data=None,
                    status=STATUS_ERROR,
                    as_of=None,
                    source=f"gtfs:{self.feed_id}",
                    error="Static GTFS schedule not yet available",
                )
        elif not self.trip_updates_urls:
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"gtfs:{self.feed_id}",
                error="Neither static_url nor trip_updates_url configured",
            )

        stop_configs_snap = list(self.stop_configs)
        expanded_all: list[str] = []
        children_map = (index or {}).get("children_map", {})
        for s_cfg in stop_configs_snap:
            for sid in self._expand_stop_members(s_cfg, children_map):
                if sid not in expanded_all:
                    expanded_all.append(sid)

        realtime: dict[str, dict[str, Any]] = {}
        occupancy: dict[str, dict[str, Any]] = {}
        if allow_realtime and (self.trip_updates_urls or self.vehicle_positions_urls):
            realtime, occupancy = self._fetch_realtime(
                expanded_all or stop_ids, (index or {}).get("trips")
            )

        if not index and not self._realtime_ok and not realtime:
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"gtfs:{self.feed_id}",
                error="Realtime GTFS feed unavailable",
            )

        stops = self._resolve_stops(site, (index or {}).get("stop_meta"))
        cfg_by_id = {
            self._member_stop_ids(s)[0]: s
            for s in stop_configs_snap
            if self._member_stop_ids(s)
        }
        schedules: list[TransitStopSchedule] = []
        any_live = False
        any_deps = False
        for st in stops:
            s_cfg = cfg_by_id.get(st.id, {})
            members = self._member_stop_ids(s_cfg) or [st.id]
            deps = self._compute_departures(
                index,
                st.id,
                now_dt,
                realtime,
                occupancy,
                member_ids=members,
                stop_cfg=s_cfg,
                site=site,
            )
            any_live = any_live or any(d.is_live for d in deps)
            any_deps = any_deps or bool(deps)
            schedules.append(
                TransitStopSchedule(
                    stop=st,
                    departures=tuple(deps),
                    status=STATUS_OK if deps else STATUS_EMPTY,
                )
            )

        eff_tz = now_dt.tzinfo or self.tz or site_timezone(site)
        stale = (
            index is not None and not self._index_is_fresh(index, stop_ids, tz=eff_tz)
        ) or (index is None and not self._realtime_ok)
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
            as_of=self._realtime_at
            if (not index and self._realtime_at)
            else now_dt.timestamp(),
            source=f"gtfs:{self.feed_id}",
            is_live=any_live,
        )
