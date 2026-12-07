"""Generic HTTP/JSON, Static, and System feed providers for FolioCast v2."""

from __future__ import annotations

import datetime
import json
import logging
import threading
import time
import urllib.request
from typing import Any

from logsafe import redact
from observations import STATUS_ERROR, STATUS_OK, STATUS_STALE, Observation
from site_config import SiteConfig, site_now

from providers import (
    FeedProvider,
    is_valid_http_url,
    read_bounded_bytes,
    resolve_env_headers,
    resolve_env_string,
)

logger = logging.getLogger("providers.http_json")

MAX_STALE_SECS = 3600


def resolve_field_path(data: Any, path: str) -> Any:
    """Extracts a nested field using dot/bracket paths (e.g. 'states[0].state')."""
    if not path or data is None:
        return data
    parts = path.replace("[", ".").replace("]", "").split(".")
    curr = data
    for part in parts:
        if not part:
            continue
        if isinstance(curr, dict):
            curr = curr.get(part)
        elif isinstance(curr, (list, tuple)):
            try:
                idx = int(part)
                curr = curr[idx] if 0 <= idx < len(curr) else None
            except ValueError:
                return None
        else:
            return None
        if curr is None:
            return None
    return curr


class SystemFeedProvider(FeedProvider):
    """Provides clock, date, battery, charging state, and schedule phase."""

    feed_type = "system"

    def __init__(self, feed_id: str = "system") -> None:
        super().__init__(feed_id)
        self._lock = threading.Lock()
        self._batt_level: int | None = None
        self._is_charging: bool = False
        self._phase: str = "peak"

    def update_state(
        self,
        batt_level: int | None = None,
        is_charging: bool = False,
        phase: str = "peak",
    ) -> None:
        with self._lock:
            self._batt_level = batt_level
            self._is_charging = is_charging
            self._phase = phase

    def fetch(
        self,
        site: SiteConfig,
        *,
        is_mock: bool = False,
        allow_realtime: bool = True,
        now: datetime.datetime | None = None,
    ) -> Observation[dict[str, Any]]:
        dt = now or site_now(site)
        with self._lock:
            batt = self._batt_level
            charging = self._is_charging
            phase = self._phase
        payload = {
            "time_str": dt.strftime("%-I:%M %p"),
            "date_str": dt.strftime("%A, %b %-d"),
            "batt_level": 85 if (is_mock and batt is None) else batt,
            "is_charging": False if is_mock else charging,
            "phase": phase,
            "site_name": site.name,
            "site_region": site.display_region,
            "is_mock": is_mock,
        }
        return Observation(
            data=payload,
            status=STATUS_OK,
            as_of=dt.timestamp(),
            source="system",
            is_live=not is_mock,
            is_mock=is_mock,
        )


class StaticFeedProvider(FeedProvider):
    """Provides static key-value payloads configured directly in feeds.json."""

    feed_type = "static"

    def __init__(self, feed_id: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(feed_id)
        self.data = dict(data or {})

    def fetch(
        self,
        site: SiteConfig,
        *,
        is_mock: bool = False,
        allow_realtime: bool = True,
        now: datetime.datetime | None = None,
    ) -> Observation[dict[str, Any]]:
        ts = (now or site_now(site)).timestamp()
        return Observation(
            data=dict(self.data),
            status=STATUS_OK,
            as_of=ts,
            source="static",
            is_live=False,
            is_mock=is_mock,
        )


class HttpJsonFeedProvider(FeedProvider):
    """Queries any external HTTP/HTTPS JSON endpoint (Home Assistant, IoT, REST)."""

    feed_type = "http_json"

    def __init__(
        self,
        feed_id: str,
        url: str,
        headers: dict[str, str] | None = None,
        fields: dict[str, str] | None = None,
        cache_ttl: int = 60,
        timeout: float = 5.0,
        mock_data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(feed_id)
        self.url = url
        self.headers = dict(headers or {})
        self.fields = dict(fields or {})
        self.cache_ttl = max(1, int(cache_ttl))
        self.timeout = float(timeout)
        self.mock_data = dict(mock_data) if mock_data else None
        self._lock = threading.Lock()
        self._cache: dict[str, Any] | None = None
        self._cache_time: float = 0.0

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None
            self._cache_time = 0.0

    def fetch(
        self,
        site: SiteConfig,
        *,
        is_mock: bool = False,
        allow_realtime: bool = True,
        now: datetime.datetime | None = None,
    ) -> Observation[dict[str, Any]]:
        ts = now.timestamp() if now is not None else time.time()
        if is_mock:
            data = (
                dict(self.mock_data)
                if self.mock_data is not None
                else {k: f"mock_{k}" for k in self.fields}
            )
            return Observation(
                data=data,
                status=STATUS_OK,
                as_of=ts,
                source=f"http_json:{self.feed_id}",
                is_live=False,
                is_mock=True,
            )

        resolved_url = resolve_env_string(self.url).strip()
        if not is_valid_http_url(resolved_url):
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"http_json:{self.feed_id}",
                error=f"Unsupported or invalid URL: {redact(self.url)!r}",
            )

        with self._lock:
            if self._cache is not None and (ts - self._cache_time) < self.cache_ttl:
                return Observation(
                    data=dict(self._cache),
                    status=STATUS_OK,
                    as_of=self._cache_time,
                    source=f"http_json:{self.feed_id}",
                    is_live=True,
                )

        try:
            hdrs = {"Accept-Encoding": "gzip"}
            hdrs.update(resolve_env_headers(self.headers))
            req = urllib.request.Request(resolved_url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw_json = json.loads(read_bounded_bytes(resp).decode("utf-8"))

            if self.fields:
                extracted: dict[str, Any] = {
                    k: resolve_field_path(raw_json, path)
                    for k, path in self.fields.items()
                }
            else:
                extracted = (
                    raw_json if isinstance(raw_json, dict) else {"data": raw_json}
                )

            with self._lock:
                self._cache = extracted
                self._cache_time = ts
            return Observation(
                data=dict(extracted),
                status=STATUS_OK,
                as_of=ts,
                source=f"http_json:{self.feed_id}",
                is_live=True,
            )
        except Exception as e:
            safe_err = redact(e)
            logger.warning("HttpJsonFeedProvider[%s] error: %s", self.feed_id, safe_err)
            with self._lock:
                if (
                    self._cache is not None
                    and (ts - self._cache_time) <= MAX_STALE_SECS
                ):
                    return Observation(
                        data=dict(self._cache),
                        status=STATUS_STALE,
                        as_of=self._cache_time,
                        source=f"http_json:{self.feed_id}",
                        is_live=False,
                        error=safe_err,
                    )
            return Observation(
                data=None,
                status=STATUS_ERROR,
                as_of=None,
                source=f"http_json:{self.feed_id}",
                is_live=False,
                error=safe_err,
            )
