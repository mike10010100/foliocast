"""Location- and unit-agnostic Open-Meteo weather provider for FolioCast v2."""

from __future__ import annotations

import datetime
import json
import logging
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from logsafe import redact
from observations import (
    STATUS_ERROR,
    STATUS_OK,
    STATUS_STALE,
    DailyForecast,
    Observation,
    WeatherData,
)
from site_config import SiteConfig, site_now
from version import VERSION

from providers import FeedProvider, read_bounded_bytes

logger = logging.getLogger("providers.weather_openmeteo")

DEFAULT_CACHE_TTL = 900  # 15 minutes
MAX_STALE_SECS = 3600  # 1 hour

WMO_CODE_MAP: dict[int, tuple[str, str]] = {
    0: ("Clear sky", "SUN"),
    1: ("Mainly clear", "MOSTLY_SUN"),
    2: ("Partly cloudy", "PARTLY_CLOUD"),
    3: ("Overcast", "CLOUDY"),
    45: ("Fog", "FOG"),
    48: ("Depositing rime fog", "FOG"),
    51: ("Light drizzle", "DRIZZLE"),
    53: ("Moderate drizzle", "DRIZZLE"),
    55: ("Dense drizzle", "RAIN"),
    56: ("Light freezing drizzle", "FREEZE_RAIN"),
    57: ("Dense freezing drizzle", "FREEZE_RAIN"),
    61: ("Slight rain", "LIGHT_RAIN"),
    63: ("Moderate rain", "RAIN"),
    65: ("Heavy rain", "HEAVY_RAIN"),
    66: ("Light freezing rain", "FREEZE_RAIN"),
    67: ("Heavy freezing rain", "FREEZE_RAIN"),
    71: ("Slight snow fall", "LIGHT_SNOW"),
    73: ("Moderate snow fall", "SNOW"),
    75: ("Heavy snow fall", "HEAVY_SNOW"),
    77: ("Snow grains", "SNOW"),
    80: ("Slight rain showers", "SHOWERS"),
    81: ("Moderate rain showers", "SHOWERS"),
    82: ("Violent rain showers", "HEAVY_RAIN"),
    85: ("Slight snow showers", "SNOW"),
    86: ("Heavy snow showers", "HEAVY_SNOW"),
    95: ("Thunderstorm", "THUNDER"),
    96: ("Thunderstorm with hail", "THUNDER"),
    99: ("Thunderstorm with heavy hail", "THUNDER"),
}


def interpret_wmo_code(code: int) -> tuple[str, str]:
    """Returns (description, condition_glyph_name) for a WMO weather code."""
    return WMO_CODE_MAP.get(code, ("Unknown", "CLOUD"))


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_round(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return default


def build_mock_weather(
    site: SiteConfig,
    now: datetime.datetime | None = None,
    *,
    units: str | None = None,
    location_name: str | None = None,
) -> WeatherData:
    """Synthetic weather payload matching the site's region and unit system."""
    dt = now or site_now(site)
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    today_w = dt.weekday()
    eff_units = units or site.units
    eff_name = location_name or site.display_region
    metric = eff_units == "metric"

    if metric:
        temp, app, hi, lo, wind = 17, 16, 20, 11, 13
        days = [(20, 11), (18, 9), (16, 10), (15, 8)]
    else:
        temp, app, hi, lo, wind = 63, 62, 68, 52, 8
        days = [(68, 52), (64, 48), (61, 50), (59, 46)]

    templates = [
        ("Today", "Partly cloudy", "PARTLY_CLOUD", 15),
        (day_names[(today_w + 1) % 7], "Clear sky", "SUN", 5),
        (day_names[(today_w + 2) % 7], "Slight rain", "LIGHT_RAIN", 65),
        (day_names[(today_w + 3) % 7], "Mainly clear", "MOSTLY_SUN", 10),
    ]
    forecasts = tuple(
        DailyForecast(
            date=(dt.date() + datetime.timedelta(days=i)).isoformat(),
            day=tpl[0],
            temp_max=days[i][0],
            temp_min=days[i][1],
            condition=tpl[1],
            condition_glyph=tpl[2],
            precip_prob=tpl[3],
        )
        for i, tpl in enumerate(templates)
    )
    return WeatherData(
        temp=temp,
        apparent_temp=app,
        condition="Partly cloudy",
        condition_glyph="PARTLY_CLOUD",
        temp_max=hi,
        temp_min=lo,
        humidity=58,
        wind_speed=wind,
        precip_prob=15,
        forecast=forecasts,
        location_name=eff_name,
        units=eff_units,
    )


class OpenMeteoWeatherProvider(FeedProvider):
    """Fetches weather from Open-Meteo (zero API key) for any SiteConfig."""

    feed_type = "open_meteo"

    def __init__(
        self,
        feed_id: str = "weather",
        cache_ttl: int = DEFAULT_CACHE_TTL,
        timeout: float = 5.0,
        latitude: float | None = None,
        longitude: float | None = None,
        units: str | None = None,
        location_name: str | None = None,
    ) -> None:
        super().__init__(feed_id)
        self.cache_ttl = max(1, int(cache_ttl))
        self.timeout = float(timeout)
        self._explicit_lat = latitude
        self._explicit_lon = longitude
        self._explicit_units = units
        self._explicit_name = location_name
        self._lock = threading.Lock()
        self._cache: WeatherData | None = None
        self._cache_time: float = 0.0
        self._cache_key: tuple[float, float, str, str] | None = None

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None
            self._cache_time = 0.0
            self._cache_key = None

    def _effective_params(self, site: SiteConfig) -> tuple[float, float, str, str]:
        lat = self._explicit_lat if self._explicit_lat is not None else site.latitude
        lon = self._explicit_lon if self._explicit_lon is not None else site.longitude
        units = self._explicit_units or site.units
        loc_name = self._explicit_name or site.display_region
        return round(float(lat), 4), round(float(lon), 4), units, loc_name

    def fetch(
        self,
        site: SiteConfig,
        *,
        is_mock: bool = False,
        allow_realtime: bool = True,
        now: datetime.datetime | None = None,
    ) -> Observation[WeatherData]:
        ts = now.timestamp() if now is not None else time.time()
        if is_mock:
            return Observation(
                data=build_mock_weather(
                    site,
                    now=now,
                    units=self._explicit_units,
                    location_name=self._explicit_name,
                ),
                status=STATUS_OK,
                as_of=ts,
                source="open-meteo",
                is_live=False,
                is_mock=True,
            )

        key = self._effective_params(site)
        with self._lock:
            if self._cache_key != key:
                self._cache = None
                self._cache_time = 0.0
                self._cache_key = key
            elif self._cache is not None and (ts - self._cache_time) < self.cache_ttl:
                return Observation(
                    data=self._cache,
                    status=STATUS_OK,
                    as_of=self._cache_time,
                    source="open-meteo",
                    is_live=True,
                )

        try:
            data = self._fetch_live(*key)
            with self._lock:
                self._cache = data
                self._cache_time = ts
                self._cache_key = key
            return Observation(
                data=data,
                status=STATUS_OK,
                as_of=ts,
                source="open-meteo",
                is_live=True,
            )
        except Exception as e:
            safe_err = redact(e)
            logger.warning(
                "OpenMeteoWeatherProvider[%s] failed: %s", self.feed_id, safe_err
            )
            with self._lock:
                if (
                    self._cache is not None
                    and self._cache_key == key
                    and (ts - self._cache_time) <= MAX_STALE_SECS
                ):
                    return Observation(
                        data=self._cache,
                        status=STATUS_STALE,
                        as_of=self._cache_time,
                        source="open-meteo",
                        is_live=False,
                        error=safe_err,
                    )
            # Honest error: never fabricate Hoboken or mock numbers on failure.
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source="open-meteo",
                is_live=False,
                error=safe_err,
            )

    def _fetch_live(
        self, lat: float, lon: float, units: str, location_name: str
    ) -> WeatherData:
        metric = units == "metric"
        params = {
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "temperature_unit": "celsius" if metric else "fahrenheit",
            "wind_speed_unit": "kmh" if metric else "mph",
            "precipitation_unit": "mm" if metric else "inch",
            "timezone": "auto",
        }
        url = f"https://api.open-meteo.com/v1/forecast?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": f"FolioCast/{VERSION}",
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = json.loads(read_bounded_bytes(resp).decode("utf-8"))

        current = raw.get("current") or {}
        daily = raw.get("daily") or {}

        cond_text, cond_glyph = interpret_wmo_code(
            _safe_int(current.get("weather_code"), 0)
        )
        cur_temp = _safe_round(current.get("temperature_2m"), 0)
        app_temp = _safe_round(current.get("apparent_temperature"), cur_temp)
        humidity = _safe_round(current.get("relative_humidity_2m"), 0)
        wind_speed = _safe_round(current.get("wind_speed_10m"), 0)

        times = daily.get("time") or []
        max_temps = daily.get("temperature_2m_max") or []
        min_temps = daily.get("temperature_2m_min") or []
        codes = daily.get("weather_code") or []
        precips = daily.get("precipitation_probability_max") or []

        today_max = _safe_round(max_temps[0], cur_temp) if max_temps else cur_temp
        today_min = _safe_round(min_temps[0], cur_temp) if min_temps else cur_temp
        today_precip = _safe_round(precips[0], 0) if precips else 0

        day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        forecast_list: list[DailyForecast] = []
        for i in range(min(7, len(times))):
            d_str = str(times[i] or "")
            try:
                dt = datetime.datetime.strptime(d_str, "%Y-%m-%d")
                d_name = "Today" if i == 0 else day_names[dt.weekday()]
            except ValueError:
                d_name = d_str
            d_cond, d_glyph = interpret_wmo_code(
                _safe_int(codes[i], 0) if i < len(codes) else 0
            )
            forecast_list.append(
                DailyForecast(
                    date=d_str,
                    day=d_name,
                    temp_max=_safe_round(max_temps[i], 0) if i < len(max_temps) else 0,
                    temp_min=_safe_round(min_temps[i], 0) if i < len(min_temps) else 0,
                    condition=d_cond,
                    condition_glyph=d_glyph,
                    precip_prob=_safe_round(precips[i], 0) if i < len(precips) else 0,
                )
            )

        return WeatherData(
            temp=cur_temp,
            apparent_temp=app_temp,
            condition=cond_text,
            condition_glyph=cond_glyph,
            temp_max=today_max,
            temp_min=today_min,
            humidity=humidity,
            wind_speed=wind_speed,
            precip_prob=today_precip,
            forecast=tuple(forecast_list),
            location_name=location_name,
            units=units,
        )
