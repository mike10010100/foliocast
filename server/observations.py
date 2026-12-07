"""Canonical domain models and epistemic Observation envelope for FolioCast v2."""

from dataclasses import asdict, dataclass, is_dataclass
from typing import Any, Generic, Optional, TypeVar

T = TypeVar("T")

STATUS_OK = "ok"
STATUS_STALE = "stale"
STATUS_EMPTY = "empty"
STATUS_ERROR = "error"


@dataclass(frozen=True)
class Observation(Generic[T]):
    """
    Uniform epistemic wrapper for every feed snapshot.

    Invariants:
    - status == STATUS_ERROR must never carry fabricated mock data (data is None).
    - status == STATUS_STALE preserves the original as_of timestamp of the cached fetch.
    - is_mock == True marks synthetic preview payloads explicitly.
    """

    data: Optional[T]
    status: str = STATUS_OK
    as_of: Optional[float] = None
    source: str = ""
    is_live: bool = False
    is_mock: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload: Any
        if self.data is None:
            payload = None
        elif hasattr(self.data, "to_dict"):
            payload = self.data.to_dict()  # type: ignore[union-attr]
        elif isinstance(self.data, (dict, list, str, int, float, bool)):
            payload = self.data
        elif is_dataclass(self.data) and not isinstance(self.data, type):
            payload = asdict(self.data)
        else:
            payload = str(self.data)
        return {
            "status": self.status,
            "as_of": self.as_of,
            "source": self.source,
            "is_live": self.is_live,
            "is_mock": self.is_mock,
            "error": self.error,
            "data": payload,
        }


@dataclass(frozen=True)
class TransitStop:
    """A transit stop, station, or platform (bus, rail, subway, ferry, tram)."""

    id: str
    name: str
    subtitle: str = ""
    walk_min: int = 0
    distance_m: int = 0
    routes: tuple[str, ...] = ()
    mode: str = "bus"
    direction: str = ""
    corridor: str = ""
    lat: Optional[float] = None
    lon: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "subtitle": self.subtitle,
            "walk_min": self.walk_min,
            "distance_m": self.distance_m,
            "routes": list(self.routes),
            "mode": self.mode,
            "direction": self.direction,
            "corridor": self.corridor,
            "lat": self.lat,
            "lon": self.lon,
        }


@dataclass(frozen=True)
class Departure:
    """A single transit departure across any mode (bus, rail, subway, ferry)."""

    route: str
    headsign: str
    stop_id: str
    eta_text: str
    minutes: Optional[int] = None
    epoch: Optional[float] = None
    track: str = ""
    train_id: str = ""
    status_text: str = ""
    occupancy: str = ""
    vehicle_id: str = ""
    is_live: bool = False
    mode: str = "bus"

    def to_dict(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "headsign": self.headsign,
            "stop_id": self.stop_id,
            "eta_text": self.eta_text,
            "minutes": self.minutes,
            "epoch": self.epoch,
            "track": self.track,
            "train_id": self.train_id,
            "status_text": self.status_text,
            "occupancy": self.occupancy,
            "vehicle_id": self.vehicle_id,
            "is_live": self.is_live,
            "mode": self.mode,
        }


@dataclass(frozen=True)
class TransitStopSchedule:
    """Resolved departures and fetch status for a single stop or station."""

    stop: TransitStop
    departures: tuple[Departure, ...] = ()
    status: str = STATUS_OK
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "stop": self.stop.to_dict(),
            "departures": [d.to_dict() for d in self.departures],
            "status": self.status,
            "error": self.error,
        }


@dataclass(frozen=True)
class TransitSnapshot:
    """Multi-stop departure board produced by any transit agency feed."""

    agency: str
    mode: str
    stops: tuple[TransitStopSchedule, ...]
    title: str = ""
    subtitle: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "agency": self.agency,
            "mode": self.mode,
            "title": self.title,
            "subtitle": self.subtitle,
            "stops": [s.to_dict() for s in self.stops],
        }


@dataclass(frozen=True)
class MicromobilityStation:
    """Live availability for a single GBFS bikeshare/scooter station."""

    id: str
    name: str
    full_name: str = ""
    walk_min: int = 0
    distance_m: int = 0
    ebikes: int = 0
    classic_bikes: int = 0
    total_bikes: int = 0
    docks: int = 0
    is_offline: bool = False
    is_returning: bool = True
    is_unknown: bool = False
    network: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "full_name": self.full_name or self.name,
            "walk_min": self.walk_min,
            "distance_m": self.distance_m,
            "ebikes": self.ebikes,
            "classic_bikes": self.classic_bikes,
            "total_bikes": self.total_bikes,
            "docks": self.docks,
            "is_offline": self.is_offline,
            "is_returning": self.is_returning,
            "is_unknown": self.is_unknown,
            "network": self.network,
        }


@dataclass(frozen=True)
class MicromobilitySnapshot:
    """Availability snapshot for any GBFS micromobility network."""

    network: str
    stations: tuple[MicromobilityStation, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "network": self.network,
            "stations": [s.to_dict() for s in self.stations],
        }


@dataclass(frozen=True)
class DailyForecast:
    """Single day forecast in a weather outlook."""

    date: str
    day: str
    temp_max: int
    temp_min: int
    condition: str
    condition_glyph: str
    precip_prob: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "day": self.day,
            "temp_max": self.temp_max,
            "temp_min": self.temp_min,
            "condition": self.condition,
            "condition_glyph": self.condition_glyph,
            "precip_prob": self.precip_prob,
        }


@dataclass(frozen=True)
class WeatherData:
    """Location-agnostic weather telemetry with explicit unit system."""

    temp: int
    apparent_temp: int
    condition: str
    condition_glyph: str
    temp_max: int
    temp_min: int
    humidity: int
    wind_speed: int
    precip_prob: int
    forecast: tuple[DailyForecast, ...]
    location_name: str
    units: str = "imperial"

    @property
    def temp_unit(self) -> str:
        return "°C" if self.units == "metric" else "°F"

    @property
    def speed_unit(self) -> str:
        return "km/h" if self.units == "metric" else "mph"

    def to_dict(self) -> dict[str, Any]:
        return {
            "temp": self.temp,
            "apparent_temp": self.apparent_temp,
            "condition": self.condition,
            "condition_glyph": self.condition_glyph,
            "temp_max": self.temp_max,
            "temp_min": self.temp_min,
            "humidity": self.humidity,
            "wind_speed": self.wind_speed,
            "precip_prob": self.precip_prob,
            "location_name": self.location_name,
            "units": self.units,
            "temp_unit": self.temp_unit,
            "speed_unit": self.speed_unit,
            "forecast": [f.to_dict() for f in self.forecast],
        }
