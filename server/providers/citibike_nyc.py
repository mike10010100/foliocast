"""First-party Citi Bike NYC/NJ example provider built on GenericGBFSProvider."""

from __future__ import annotations

import html
import os
import re
from typing import Any

from paths import resolve_data_dir

from providers.gbfs_generic import GenericGBFSProvider

CITIBIKE_INFO_URL = "https://gbfs.citibikenyc.com/gbfs/en/station_information.json"
CITIBIKE_STATUS_URL = "https://gbfs.citibikenyc.com/gbfs/en/station_status.json"
CITIBIKE_BOUNDS = (40.50, 41.05, -74.20, -73.65)
SEED_FILENAME = "citibike_stations_seed.json"


def _ordinal(num: int) -> str:
    if 11 <= (num % 100) <= 13:
        return f"{num}th"
    return {1: f"{num}st", 2: f"{num}nd", 3: f"{num}rd"}.get(num % 10, f"{num}th")


def _clean_leg(leg: str) -> tuple[str, bool]:
    s = leg.strip()
    if not s:
        return "", False
    m = re.match(
        r"^(W|E|N|S)?\s*(\d+)(?:st|nd|rd|th)?\s*(?:St|Street|Ave|Avenue|Pl|Place|Ct|Court|Rd|Road|Blvd|Dr|Drive|Way|Ter|Terrace)?$",
        s,
        re.IGNORECASE,
    )
    if m:
        prefix, num = m.group(1), int(m.group(2))
        ord_s = _ordinal(num)
        return (f"{prefix.upper()} {ord_s}" if prefix else ord_s), True
    cleaned = re.sub(
        r"\s+(?:St|Street|Ave|Avenue)$", "", s, flags=re.IGNORECASE
    ).strip()
    return cleaned, False


def clean_nyc_station_name(full_name: str) -> str:
    """Formats verbose NYC/NJ Citi Bike station names into concise intersections."""
    if not full_name:
        return ""
    raw = html.unescape(full_name).strip()
    if " - " in raw:
        left, right = raw.split(" - ", 1)
        if "terminal" in left.lower() or "path" in left.lower():
            raw = left.strip()
        elif "&" in right or "&" not in left:
            raw = right.strip()
        else:
            raw = left.strip()
    if "&" not in raw:
        return re.sub(
            r"\s+(?:St|Street|Ave|Avenue)$", "", raw, flags=re.IGNORECASE
        ).strip()
    left_s, right_s = (p.strip() for p in raw.split("&", 1))
    leg0, is_num0 = _clean_leg(left_s)
    leg1, is_num1 = _clean_leg(right_s)
    if not leg0:
        return leg1
    if not leg1:
        return leg0
    return f"{leg1} & {leg0}" if (is_num0 and not is_num1) else f"{leg0} & {leg1}"


class CitiBikeNYCProvider(GenericGBFSProvider):
    """First-party Citi Bike NYC/NJ micromobility example provider."""

    feed_type = "citibike_nyc"

    def __init__(
        self,
        feed_id: str = "citibike",
        stations: list[dict[str, Any]] | None = None,
        max_stations: int = 4,
        max_walk_minutes: int = 15,
        cache_ttl: int = 30,
        catalog_ttl: int = 86400,
        cache_dir: str | None = None,
        seed_path: str | None = None,
    ) -> None:
        super().__init__(
            feed_id=feed_id,
            network="Citi Bike",
            station_information_url=CITIBIKE_INFO_URL,
            station_status_url=CITIBIKE_STATUS_URL,
            stations=stations,
            max_stations=max_stations,
            max_walk_minutes=max_walk_minutes,
            cache_ttl=cache_ttl,
            catalog_ttl=catalog_ttl,
            cache_dir=cache_dir,
            seed_path=seed_path or os.path.join(resolve_data_dir(), SEED_FILENAME),
            bounds=CITIBIKE_BOUNDS,
            name_cleaner=clean_nyc_station_name,
        )
