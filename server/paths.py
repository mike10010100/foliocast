"""Filesystem locations shared by FolioCast v2 server modules.

Release artifacts (the OTA binary, its manifest, and the server identity files)
live next to ``foliocast-arm``: ``server/`` first, then the repository root.
In Docker both resolve to ``/app/``.

Mutable runtime state (feed indices, control token, and read-only config
fallbacks) lives in ``CACHE_DIR``.
"""

import os
from typing import Optional

SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
_PARENT_DIR = os.path.dirname(SERVER_DIR)
REPO_DIR = (
    SERVER_DIR
    if _PARENT_DIR == "/" or os.path.isdir(os.path.join(SERVER_DIR, "config"))
    else _PARENT_DIR
)
DOCKER_CACHE_DIR = "/app/cache"


def artifact_candidates(name: str) -> list[str]:
    """Search order for a release artifact: server/ first, then the repo root."""
    return [os.path.join(SERVER_DIR, name), os.path.join(REPO_DIR, name)]


def find_artifact(name: str) -> Optional[str]:
    """Returns the first existing candidate path for ``name``, or None."""
    for path in artifact_candidates(name):
        if os.path.exists(path):
            return path
    return None


def resolve_cache_dir() -> str:
    """Resolves CACHE_DIR. Never raises."""
    env = os.environ.get("CACHE_DIR", "").strip()
    if env:
        return env
    try:
        os.makedirs(DOCKER_CACHE_DIR, exist_ok=True)
        if os.access(DOCKER_CACHE_DIR, os.W_OK):
            return DOCKER_CACHE_DIR
    except OSError:
        pass
    return os.path.join(REPO_DIR, "cache")


def resolve_config_dir() -> str:
    """Resolves directory for configuration files (config/). Never raises."""
    env = os.environ.get("CONFIG_DIR", "").strip()
    if env:
        return env
    docker_cfg = "/app/config"
    if os.path.isdir(docker_cfg):
        return docker_cfg
    repo_cfg = os.path.join(REPO_DIR, "config")
    try:
        os.makedirs(repo_cfg, exist_ok=True)
    except OSError:
        pass
    return repo_cfg


def resolve_dashboards_dir() -> str:
    """Resolves primary DASHBOARDS_DIR (readable even if mounted read-only). Never raises."""
    env = os.environ.get("DASHBOARDS_DIR", "").strip()
    if env:
        return env
    dash_dir = os.path.join(resolve_config_dir(), "dashboards")
    if os.path.isdir(dash_dir):
        return dash_dir
    try:
        os.makedirs(dash_dir, exist_ok=True)
        return dash_dir
    except OSError:
        pass
    return os.path.join(resolve_cache_dir(), "dashboards")


def resolve_dashboards_fallback_dir() -> str:
    """Writable fallback directory in CACHE_DIR for UI-saved custom dashboards."""
    return os.path.join(resolve_cache_dir(), "dashboards")


def _resolve_config_file(env_name: str, filename: str) -> str:
    """
    Search order for mutable JSON config files (site.json, feeds.json, schedule.json):
    1. Explicit environment variable override.
    2. Primary config path (<config_dir>/<filename>) if writable or already present
       without a newer fallback in CACHE_DIR.
    3. Writable fallback in <CACHE_DIR>/<filename> when present (survives container restarts
       when /app/config is mounted read-only).
    """
    env = os.environ.get(env_name, "").strip()
    if env:
        return env
    primary = os.path.join(resolve_config_dir(), filename)
    fallback = os.path.join(resolve_cache_dir(), filename)
    if os.path.exists(fallback):
        primary_writable = os.access(
            primary if os.path.exists(primary) else os.path.dirname(primary), os.W_OK
        )
        if not os.path.exists(primary) or not primary_writable:
            return fallback
    return primary


def resolve_site_config_path() -> str:
    return _resolve_config_file("SITE_CONFIG", "site.json")


def resolve_feeds_config_path() -> str:
    return _resolve_config_file("FEEDS_CONFIG", "feeds.json")


def resolve_schedule_config_path() -> str:
    return _resolve_config_file("SCHEDULE_CONFIG", "schedule.json")


def resolve_data_dir() -> str:
    """Resolves bundled seed data directory (server/data/). Never raises."""
    env = os.environ.get("DATA_DIR", "").strip()
    if env:
        return env
    docker_data = "/app/data"
    if os.path.isdir(docker_data):
        return docker_data
    server_data = os.path.join(SERVER_DIR, "data")
    try:
        os.makedirs(server_data, exist_ok=True)
    except OSError:
        pass
    return server_data
