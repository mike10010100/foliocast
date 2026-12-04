"""Pluggable FolioCast v2 feed providers returning uniform Observation[T] envelopes."""

from __future__ import annotations

import datetime
import os
import re
import urllib.parse
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any

from observations import Observation
from site_config import SiteConfig

_ENV_INTERP_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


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
