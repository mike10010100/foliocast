"""Pluggable FolioCast v2 feed providers returning uniform Observation[T] envelopes."""

from __future__ import annotations

import datetime
import gzip
import io
import os
import re
import urllib.parse
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any

from observations import Observation
from site_config import SiteConfig

_ENV_INTERP_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


def load_env_file(env_file: str) -> None:
    """Minimal .env parser used when python-dotenv is unavailable."""
    if not os.path.exists(env_file):
        return
    with open(env_file, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                if k not in os.environ:
                    os.environ[k] = v


def load_dotenv_once() -> None:
    """Loads repo/server .env if present (non-overriding)."""
    server_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    local_env = os.path.join(server_dir, ".env")
    parent_env = os.path.join(os.path.dirname(server_dir), ".env")
    env_file = local_env if os.path.exists(local_env) else parent_env
    try:
        from dotenv import load_dotenv

        if os.path.exists(env_file):
            load_dotenv(env_file)
        else:
            load_dotenv()
    except ImportError:  # pragma: no cover
        load_env_file(env_file)


def resolve_env_string(value: str) -> str:
    """Interpolates ${ENV_VAR} references (exact or embedded) in a string."""
    return _ENV_INTERP_RE.sub(lambda m: os.environ.get(m.group(1), ""), str(value))


def resolve_env_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Interpolates ${ENV_VAR} references across HTTP headers."""
    return {str(k): resolve_env_string(str(v)) for k, v in headers.items()}


def is_valid_http_url(url: str) -> bool:
    """True only for http:// or https:// URLs with a non-empty host."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def read_bounded_bytes(resp: Any, max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES) -> bytes:
    """Reads up to max_bytes from an HTTP response, handling optional gzip encoding."""
    raw = resp.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"HTTP response exceeded {max_bytes} bytes")
    headers = getattr(resp, "headers", None)
    encoding = str(headers.get("Content-Encoding", "")).lower() if headers else ""
    if "gzip" in encoding and raw[:2] == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
            decompressed = gz.read(max_bytes + 1)
        if len(decompressed) > max_bytes:
            raise ValueError(f"Decompressed HTTP response exceeded {max_bytes} bytes")
        return decompressed
    return bytes(raw)


def create_retry_session() -> Any:
    """Returns a requests.Session configured with bounded retries on 502/503/504."""
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    session = requests.Session()
    retry = Retry(
        total=2,
        connect=2,
        read=1,
        backoff_factor=0.3,
        status_forcelist=(502, 503, 504),
        allowed_methods=frozenset(["GET", "POST"]),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


class FeedProvider(ABC):
    """Abstract base class for every FolioCast v2 feed provider."""

    feed_type: str = "generic"

    def __init__(self, feed_id: str) -> None:
        self.feed_id = feed_id

    @abstractmethod
    def fetch(
        self,
        site: SiteConfig,
        *,
        is_mock: bool = False,
        allow_realtime: bool = True,
        now: datetime.datetime | None = None,
    ) -> Observation[Any]:
        """Fetches the current observation for this feed."""

    def invalidate(self) -> None:  # noqa: B027
        """Clears internal caches after site or feed configuration changes."""

    def warm_up(self, site: SiteConfig) -> None:  # noqa: B027
        """Optional background warm-up hook called on server startup."""

    def close(self) -> None:  # noqa: B027
        """Releases any underlying HTTP sessions or resources when provider is replaced."""
