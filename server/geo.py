"""Shared pedestrian geometry primitives for transit and micromobility discovery."""

import math

EARTH_RADIUS_M = 6_371_000.0
CIRCUITY_MULTIPLIER = 1.25
WALK_SPEED_M_PER_MIN = 80.0


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Returns great-circle distance in meters between two WGS84 coordinates."""
    if lat1 == lat2 and lon1 == lon2:
        return 0.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_M * c


def pedestrian_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    """Returns estimated street-grid walking distance in rounded meters."""
    return int(round(haversine_distance(lat1, lon1, lat2, lon2) * CIRCUITY_MULTIPLIER))


def calculate_walk_minutes(distance_m: float) -> int:
    """Converts a walking distance in meters to rounded pedestrian minutes (min 1 if >0)."""
    if distance_m <= 0:
        return 0
    return max(1, int(round(distance_m / WALK_SPEED_M_PER_MIN)))
