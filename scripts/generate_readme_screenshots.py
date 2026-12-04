#!/usr/bin/env python3
"""Generate anonymized, hardware-framed Kindle Paperwhite 5 screenshots for README.md.

Uses FolioCast's real declarative dashboard engine (server/dashboard_dsl.py) with
purely public landmark locations and deterministic synthetic observations so zero
personal addresses, device IDs, or host configs ever leak into repository assets.
"""

from __future__ import annotations

import datetime
import json
import os
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
# Guarantee host config/*.json files are never even loaded during screenshot generation
os.environ["SITE_CONFIG"] = str(REPO_ROOT / "config" / "site.example.json")
os.environ["FEEDS_CONFIG"] = str(REPO_ROOT / "config" / "feeds.example.json")
os.environ["SCHEDULE_CONFIG"] = str(REPO_ROOT / "config" / "schedule.example.json")
SERVER_DIR = REPO_ROOT / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from canvas import ScaledDraw  # noqa: E402
from dashboard_dsl import RenderContext  # noqa: E402
from dashboards import DashboardRegistry, validate_dashboard_spec  # noqa: E402
from observations import (  # noqa: E402
    STATUS_OK,
    DailyForecast,
    Departure,
    MicromobilitySnapshot,
    MicromobilityStation,
    Observation,
    TransitSnapshot,
    TransitStop,
    TransitStopSchedule,
    WeatherData,
)
from site_config import SiteConfig  # noqa: E402

NY = ZoneInfo("America/New_York")
DEMO_NOW = datetime.datetime(2026, 12, 4, 8, 15, 0, tzinfo=NY)
DEMO_TS = DEMO_NOW.timestamp()

OUT_DIR = REPO_ROOT / "docs" / "images"

# Public landmark sites (strictly anonymized)
SITE_HOBOKEN = SiteConfig(
    name="Hoboken City Hall",
    address="94 Washington St",
    city="Hoboken",
    state="NJ",
    country="US",
    latitude=40.7371,
    longitude=-74.0305,
    units="imperial",
    timezone="America/New_York",
)

SITE_MANHATTAN = SiteConfig(
    name="14th St & 8th Ave",
    address="14th St & 8th Ave",
    city="New York",
    state="NY",
    country="US",
    latitude=40.7399,
    longitude=-74.0022,
    units="imperial",
    timezone="America/New_York",
)

SITE_HOME = SiteConfig(
    name="Maple St Home",
    address="412 Maple St",
    city="Portland",
    state="OR",
    country="US",
    latitude=45.5152,
    longitude=-122.6784,
    units="imperial",
    timezone="America/Los_Angeles",
)


def _hoboken_bus_obs() -> Observation[TransitSnapshot]:
    snap = TransitSnapshot(
        agency="NJ Transit",
        mode="bus",
        title="NJ Transit Bus 126",
        subtitle="NYC Port Authority Corridor",
        stops=(
            TransitStopSchedule(
                stop=TransitStop(
                    id="20510",
                    name="Washington & 1st",
                    subtitle="To Midtown • Port Authority",
                    walk_min=3,
                    routes=("126",),
                    mode="bus",
                ),
                departures=(
                    Departure(
                        route="126",
                        headsign="NYC Port Authority",
                        stop_id="20510",
                        eta_text="4 MIN",
                        minutes=4,
                        epoch=DEMO_TS + 4 * 60,
                        is_live=True,
                        mode="bus",
                    ),
                    Departure(
                        route="126",
                        headsign="NYC Port Authority",
                        stop_id="20510",
                        eta_text="12 MIN",
                        minutes=12,
                        epoch=DEMO_TS + 12 * 60,
                        is_live=True,
                        mode="bus",
                    ),
                    Departure(
                        route="126",
                        headsign="NYC Port Authority",
                        stop_id="20510",
                        eta_text="19 MIN",
                        minutes=19,
                        epoch=DEMO_TS + 19 * 60,
                        is_live=False,
                        mode="bus",
                    ),
                    Departure(
                        route="126",
                        headsign="NYC Port Authority",
                        stop_id="20510",
                        eta_text="27 MIN",
                        minutes=27,
                        epoch=DEMO_TS + 27 * 60,
                        is_live=False,
                        mode="bus",
                    ),
                ),
            ),
            TransitStopSchedule(
                stop=TransitStop(
                    id="20512",
                    name="Newark & River",
                    subtitle="Express via Willow Ave",
                    walk_min=4,
                    routes=("126",),
                    mode="bus",
                ),
                departures=(
                    Departure(
                        route="126",
                        headsign="NYC Port Authority",
                        stop_id="20512",
                        eta_text="9 MIN",
                        minutes=9,
                        epoch=DEMO_TS + 9 * 60,
                        is_live=True,
                        mode="bus",
                    ),
                    Departure(
                        route="126",
                        headsign="NYC Port Authority",
                        stop_id="20512",
                        eta_text="17 MIN",
                        minutes=17,
                        epoch=DEMO_TS + 17 * 60,
                        is_live=True,
                        mode="bus",
                    ),
                    Departure(
                        route="126",
                        headsign="NYC Port Authority",
                        stop_id="20512",
                        eta_text="25 MIN",
                        minutes=25,
                        epoch=DEMO_TS + 25 * 60,
                        is_live=False,
                        mode="bus",
                    ),
                    Departure(
                        route="126",
                        headsign="NYC Port Authority",
                        stop_id="20512",
                        eta_text="33 MIN",
                        minutes=33,
                        epoch=DEMO_TS + 33 * 60,
                        is_live=False,
                        mode="bus",
                    ),
                ),
            ),
        ),
    )
    return Observation(
        data=snap, status=STATUS_OK, as_of=DEMO_TS, source="gtfs:njt_bus", is_live=True
    )


def _hoboken_rail_obs() -> Observation[TransitSnapshot]:
    snap = TransitSnapshot(
        agency="NJ Transit Rail",
        mode="rail",
        title="NJ Transit Rail",
        subtitle="Hoboken Terminal • DepartureVision",
        stops=(
            TransitStopSchedule(
                stop=TransitStop(
                    id="HB",
                    name="Hoboken Terminal",
                    subtitle="Main Concourse • Live Track Board",
                    walk_min=6,
                    routes=("M&E", "MOBO", "MAIN", "PVL"),
                    mode="rail",
                ),
                departures=(
                    Departure(
                        route="M&E",
                        headsign="Dover",
                        stop_id="HB",
                        eta_text="08:19 AM",
                        minutes=4,
                        epoch=DEMO_TS + 4 * 60,
                        track="4",
                        train_id="609",
                        status_text="BOARDING",
                        is_live=True,
                        mode="rail",
                    ),
                    Departure(
                        route="MAIN",
                        headsign="Suffern",
                        stop_id="HB",
                        eta_text="08:26 AM",
                        minutes=11,
                        epoch=DEMO_TS + 11 * 60,
                        track="11",
                        train_id="1153",
                        status_text="ON TIME",
                        is_live=True,
                        mode="rail",
                    ),
                    Departure(
                        route="MOBO",
                        headsign="Montclair State Univ",
                        stop_id="HB",
                        eta_text="08:32 AM",
                        minutes=17,
                        epoch=DEMO_TS + 17 * 60,
                        track="7",
                        train_id="209",
                        status_text="DELAYED 5m",
                        is_live=True,
                        mode="rail",
                    ),
                    Departure(
                        route="M&E",
                        headsign="Gladstone",
                        stop_id="HB",
                        eta_text="08:41 AM",
                        minutes=26,
                        epoch=DEMO_TS + 26 * 60,
                        track="2",
                        train_id="407",
                        status_text="ON TIME",
                        is_live=True,
                        mode="rail",
                    ),
                    Departure(
                        route="PVL",
                        headsign="Spring Valley",
                        stop_id="HB",
                        eta_text="08:52 AM",
                        minutes=37,
                        epoch=DEMO_TS + 37 * 60,
                        track="14",
                        train_id="1605",
                        status_text="ON TIME",
                        is_live=True,
                        mode="rail",
                    ),
                ),
            ),
        ),
    )
    return Observation(
        data=snap, status=STATUS_OK, as_of=DEMO_TS, source="dv:njt_rail", is_live=True
    )


def _hoboken_path_obs() -> Observation[TransitSnapshot]:
    snap = TransitSnapshot(
        agency="PATH",
        mode="subway",
        title="Hoboken PATH",
        subtitle="Live Rapid Transit • RidePATH",
        stops=(
            TransitStopSchedule(
                stop=TransitStop(
                    id="HOB-NY",
                    name="To New York",
                    subtitle="33rd St & World Trade Center",
                    walk_min=6,
                    routes=("33RD", "WTC"),
                    mode="subway",
                    direction="To New York",
                ),
                departures=(
                    Departure(
                        route="33RD",
                        headsign="33rd Street",
                        stop_id="HOB-NY",
                        eta_text="2 MIN",
                        minutes=2,
                        epoch=DEMO_TS + 2 * 60,
                        status_text="ON TIME",
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="WTC",
                        headsign="World Trade Center",
                        stop_id="HOB-NY",
                        eta_text="5 MIN",
                        minutes=5,
                        epoch=DEMO_TS + 5 * 60,
                        status_text="ON TIME",
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="33RD",
                        headsign="33rd Street",
                        stop_id="HOB-NY",
                        eta_text="9 MIN",
                        minutes=9,
                        epoch=DEMO_TS + 9 * 60,
                        status_text="ON TIME",
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="WTC",
                        headsign="World Trade Center",
                        stop_id="HOB-NY",
                        eta_text="13 MIN",
                        minutes=13,
                        epoch=DEMO_TS + 13 * 60,
                        status_text="ON TIME",
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="33RD",
                        headsign="33rd Street",
                        stop_id="HOB-NY",
                        eta_text="18 MIN",
                        minutes=18,
                        epoch=DEMO_TS + 18 * 60,
                        status_text="ON TIME",
                        is_live=True,
                        mode="subway",
                    ),
                ),
            ),
            TransitStopSchedule(
                stop=TransitStop(
                    id="HOB-NJ",
                    name="To New Jersey",
                    subtitle="Journal Square via Newport",
                    walk_min=6,
                    routes=("JSQ",),
                    mode="subway",
                    direction="To New Jersey",
                ),
                departures=(
                    Departure(
                        route="JSQ",
                        headsign="Journal Square",
                        stop_id="HOB-NJ",
                        eta_text="4 MIN",
                        minutes=4,
                        epoch=DEMO_TS + 4 * 60,
                        status_text="ON TIME",
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="JSQ",
                        headsign="Journal Square",
                        stop_id="HOB-NJ",
                        eta_text="12 MIN",
                        minutes=12,
                        epoch=DEMO_TS + 12 * 60,
                        status_text="ON TIME",
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="JSQ",
                        headsign="Journal Square",
                        stop_id="HOB-NJ",
                        eta_text="20 MIN",
                        minutes=20,
                        epoch=DEMO_TS + 20 * 60,
                        status_text="ON TIME",
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="JSQ",
                        headsign="Journal Square",
                        stop_id="HOB-NJ",
                        eta_text="28 MIN",
                        minutes=28,
                        epoch=DEMO_TS + 28 * 60,
                        status_text="ON TIME",
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="JSQ",
                        headsign="Journal Square",
                        stop_id="HOB-NJ",
                        eta_text="36 MIN",
                        minutes=36,
                        epoch=DEMO_TS + 36 * 60,
                        status_text="ON TIME",
                        is_live=True,
                        mode="subway",
                    ),
                ),
            ),
        ),
    )
    return Observation(
        data=snap, status=STATUS_OK, as_of=DEMO_TS, source="ridepath:HOB", is_live=True
    )


def _mta_subway_obs() -> Observation[TransitSnapshot]:
    snap = TransitSnapshot(
        agency="MTA Subway",
        mode="subway",
        title="MTA Subway",
        subtitle="14th St • Live GTFS-RT",
        stops=(
            TransitStopSchedule(
                stop=TransitStop(
                    id="A31N",
                    name="14th St • Uptown",
                    subtitle="8th Ave (A/C/E) & 7th Ave (1/2/3)",
                    walk_min=3,
                    routes=("A", "C", "E", "1", "2", "3"),
                    mode="subway",
                    direction="Uptown & Queens",
                ),
                departures=(
                    Departure(
                        route="A",
                        headsign="Inwood - 207 St",
                        stop_id="A31N",
                        eta_text="2 MIN",
                        minutes=2,
                        epoch=DEMO_TS + 2 * 60,
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="E",
                        headsign="Jamaica Center",
                        stop_id="A31N",
                        eta_text="5 MIN",
                        minutes=5,
                        epoch=DEMO_TS + 5 * 60,
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="1",
                        headsign="Van Cortlandt Pk - 242 St",
                        stop_id="132N",
                        eta_text="6 MIN",
                        minutes=6,
                        epoch=DEMO_TS + 6 * 60,
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="C",
                        headsign="168 St - Wash Hts",
                        stop_id="A31N",
                        eta_text="9 MIN",
                        minutes=9,
                        epoch=DEMO_TS + 9 * 60,
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="2",
                        headsign="Wakefield - 241 St",
                        stop_id="132N",
                        eta_text="11 MIN",
                        minutes=11,
                        epoch=DEMO_TS + 11 * 60,
                        is_live=True,
                        mode="subway",
                    ),
                ),
            ),
            TransitStopSchedule(
                stop=TransitStop(
                    id="A31S",
                    name="14th St • Downtown",
                    subtitle="8th Ave (A/C/E) & 7th Ave (1/2/3)",
                    walk_min=3,
                    routes=("A", "C", "E", "1", "2", "3"),
                    mode="subway",
                    direction="Downtown & Brooklyn",
                ),
                departures=(
                    Departure(
                        route="E",
                        headsign="World Trade Center",
                        stop_id="A31S",
                        eta_text="3 MIN",
                        minutes=3,
                        epoch=DEMO_TS + 3 * 60,
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="A",
                        headsign="Far Rockaway",
                        stop_id="A31S",
                        eta_text="6 MIN",
                        minutes=6,
                        epoch=DEMO_TS + 6 * 60,
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="3",
                        headsign="New Lots Ave",
                        stop_id="132S",
                        eta_text="8 MIN",
                        minutes=8,
                        epoch=DEMO_TS + 8 * 60,
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="C",
                        headsign="Euclid Ave",
                        stop_id="A31S",
                        eta_text="12 MIN",
                        minutes=12,
                        epoch=DEMO_TS + 12 * 60,
                        is_live=True,
                        mode="subway",
                    ),
                    Departure(
                        route="1",
                        headsign="South Ferry",
                        stop_id="132S",
                        eta_text="14 MIN",
                        minutes=14,
                        epoch=DEMO_TS + 14 * 60,
                        is_live=True,
                        mode="subway",
                    ),
                ),
            ),
        ),
    )
    return Observation(
        data=snap, status=STATUS_OK, as_of=DEMO_TS, source="gtfs-rt:mta", is_live=True
    )


def _hoboken_bikes_obs(count: int = 4) -> Observation[MicromobilitySnapshot]:
    pool = [
        MicromobilityStation(
            id="st-1",
            name="City Hall • Wash & 1st",
            walk_min=2,
            ebikes=6,
            classic_bikes=9,
            total_bikes=15,
            docks=12,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-2",
            name="Pier A • Sinatra Dr",
            walk_min=3,
            ebikes=4,
            classic_bikes=7,
            total_bikes=11,
            docks=16,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-3",
            name="Bloomfield & 1st",
            walk_min=4,
            ebikes=1,
            classic_bikes=8,
            total_bikes=9,
            docks=15,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-4",
            name="Hoboken Terminal",
            walk_min=5,
            ebikes=0,
            classic_bikes=11,
            total_bikes=11,
            docks=24,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-5",
            name="Hudson & 2nd",
            walk_min=5,
            ebikes=3,
            classic_bikes=6,
            total_bikes=9,
            docks=14,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-6",
            name="Court & 3rd",
            walk_min=6,
            ebikes=2,
            classic_bikes=5,
            total_bikes=7,
            docks=18,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-7",
            name="Newark & River",
            walk_min=6,
            ebikes=5,
            classic_bikes=4,
            total_bikes=9,
            docks=15,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-8",
            name="Willow & 2nd",
            walk_min=7,
            ebikes=1,
            classic_bikes=6,
            total_bikes=7,
            docks=13,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-9",
            name="Garden & 3rd",
            walk_min=8,
            ebikes=0,
            classic_bikes=9,
            total_bikes=9,
            docks=12,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-10",
            name="Adams & 2nd",
            walk_min=8,
            ebikes=4,
            classic_bikes=7,
            total_bikes=11,
            docks=14,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-11",
            name="Madison & 1st",
            walk_min=9,
            ebikes=2,
            classic_bikes=5,
            total_bikes=7,
            docks=15,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="st-12",
            name="Grand & 3rd",
            walk_min=9,
            ebikes=1,
            classic_bikes=8,
            total_bikes=9,
            docks=11,
            network="Citi Bike",
        ),
    ]
    return Observation(
        data=MicromobilitySnapshot(network="Citi Bike", stations=tuple(pool[:count])),
        status=STATUS_OK,
        as_of=DEMO_TS,
        source="gbfs:citibike",
        is_live=True,
    )


def _manhattan_bikes_obs() -> Observation[MicromobilitySnapshot]:
    stations = (
        MicromobilityStation(
            id="m-1",
            name="W 14 St & 8 Ave",
            walk_min=2,
            ebikes=5,
            classic_bikes=11,
            total_bikes=16,
            docks=18,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="m-2",
            name="W 15 St & 7 Ave",
            walk_min=3,
            ebikes=3,
            classic_bikes=8,
            total_bikes=11,
            docks=14,
            network="Citi Bike",
        ),
        MicromobilityStation(
            id="m-3",
            name="Gansevoort & Hudson",
            walk_min=4,
            ebikes=2,
            classic_bikes=6,
            total_bikes=8,
            docks=19,
            network="Citi Bike",
        ),
    )
    return Observation(
        data=MicromobilitySnapshot(network="Citi Bike", stations=stations),
        status=STATUS_OK,
        as_of=DEMO_TS,
        source="gbfs:citibike",
        is_live=True,
    )


def _weather_obs(site: SiteConfig) -> Observation[WeatherData]:
    data = WeatherData(
        temp=49,
        apparent_temp=45,
        condition="Partly cloudy",
        condition_glyph="PARTLY_CLOUD",
        temp_max=54,
        temp_min=38,
        humidity=56,
        wind_speed=9,
        precip_prob=20,
        forecast=(
            DailyForecast(
                date="2026-12-04",
                day="Today",
                temp_max=54,
                temp_min=38,
                condition="Partly cloudy",
                condition_glyph="PARTLY_CLOUD",
                precip_prob=20,
            ),
            DailyForecast(
                date="2026-12-05",
                day="Sat",
                temp_max=51,
                temp_min=36,
                condition="Clear sky",
                condition_glyph="SUN",
                precip_prob=5,
            ),
            DailyForecast(
                date="2026-12-06",
                day="Sun",
                temp_max=47,
                temp_min=34,
                condition="Light rain",
                condition_glyph="RAIN",
                precip_prob=65,
            ),
            DailyForecast(
                date="2026-12-07",
                day="Mon",
                temp_max=44,
                temp_min=31,
                condition="Mainly clear",
                condition_glyph="SUN",
                precip_prob=10,
            ),
        ),
        location_name=site.display_region,
        units="imperial",
    )
    return Observation(
        data=data, status=STATUS_OK, as_of=DEMO_TS, source="open_meteo", is_live=True
    )


def _render_raw_screen(
    registry: DashboardRegistry,
    dashboard_id: str,
    ctx: RenderContext,
    scale: float,
) -> Image.Image:
    w_px = int(round(ctx.width * scale))
    h_px = int(round(ctx.height * scale))
    img = Image.new("L", (w_px, h_px), 255)
    draw = ScaledDraw(ImageDraw.Draw(img), scale)
    registry.render(dashboard_id, draw, ctx)
    return img


def _apply_eink_paper_tone(gray_img: Image.Image) -> Image.Image:
    """Maps crisp grayscale [0..255] onto authentic warm matte Carta e-ink RGB."""
    rgb = Image.new("RGB", gray_img.size)
    # Linear LUT from ink-black (20, 20, 19) to warm e-paper (244, 243, 238)
    lut_r = [int(round(20 + (244 - 20) * (i / 255.0))) for i in range(256)]
    lut_g = [int(round(20 + (243 - 20) * (i / 255.0))) for i in range(256)]
    lut_b = [int(round(19 + (238 - 19) * (i / 255.0))) for i in range(256)]
    r = gray_img.point(lut_r)
    g = gray_img.point(lut_g)
    b = gray_img.point(lut_b)
    rgb = Image.merge("RGB", (r, g, b))
    return rgb


def _frame_pw5(
    screen_gray: Image.Image,
    *,
    bezel: int = 24,
    grip_extra: int = 18,
    shadow_pad: int = 26,
    outer_radius: int = 34,
) -> Image.Image:
    """Wraps a landscape FolioCast screen in a clean matte Paperwhite 5 bezel.

    Transparent outer margin + soft shadow renders cleanly on both GitHub Light
    and GitHub Dark themes.
    """
    screen_rgb = _apply_eink_paper_tone(screen_gray)
    sw, sh = screen_rgb.size

    bezel_left = bezel + grip_extra
    bezel_right = bezel
    bezel_top = bezel
    bezel_bottom = bezel

    dev_w = sw + bezel_left + bezel_right
    dev_h = sh + bezel_top + bezel_bottom

    canvas_w = dev_w + shadow_pad * 2
    canvas_h = dev_h + shadow_pad * 2

    out = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))

    # Soft diffused ambient drop shadow
    shadow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle(
        [
            shadow_pad,
            shadow_pad + 6,
            shadow_pad + dev_w,
            shadow_pad + dev_h + 6,
        ],
        radius=outer_radius,
        fill=(12, 14, 18, 95),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=12))
    out.alpha_composite(shadow)

    # Matte charcoal Paperwhite body + subtle metallic chamfer
    body = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(body)
    bx0, by0 = shadow_pad, shadow_pad
    bx1, by1 = shadow_pad + dev_w, shadow_pad + dev_h

    # Outer rim highlight (visible cleanly on dark mode)
    bdraw.rounded_rectangle(
        [bx0, by0, bx1, by1],
        radius=outer_radius,
        fill=(27, 29, 33, 255),
        outline=(68, 72, 80, 255),
        width=2,
    )
    # Inner flush-glass bezel face
    bdraw.rounded_rectangle(
        [bx0 + 3, by0 + 3, bx1 - 3, by1 - 3],
        radius=max(6, outer_radius - 3),
        fill=(22, 23, 26, 255),
        outline=(40, 42, 48, 255),
        width=1,
    )

    # Subtle recessed screen well
    sx0 = bx0 + bezel_left
    sy0 = by0 + bezel_top
    sx1 = sx0 + sw
    sy1 = sy0 + sh
    bdraw.rounded_rectangle(
        [sx0 - 2, sy0 - 2, sx1 + 2, sy1 + 2],
        radius=6,
        fill=(10, 10, 12, 255),
    )

    # Subtle minimalist accent pip centered on the grip bezel (zero trademarks)
    pip_x = bx0 + bezel_left // 2
    pip_y = (by0 + by1) // 2
    bdraw.rounded_rectangle(
        [pip_x - 2, pip_y - 16, pip_x + 2, pip_y + 16],
        radius=2,
        fill=(48, 51, 58, 255),
    )

    out.alpha_composite(body)

    # Paste rounded e-ink screen
    mask = Image.new("L", (sw, sh), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([0, 0, sw - 1, sh - 1], radius=4, fill=255)
    out.paste(screen_rgb.convert("RGBA"), (sx0, sy0), mask)

    return out


def _load_ui_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | Any:
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _build_dock_tiers_collage(registry: DashboardRegistry) -> Image.Image:
    """Creates a clean 2x2 showcase comparing 2, 4, 6, and 9 dock card tiers."""
    configs = [
        (2, "2 DOCKS  •  Hero Showcase Tier"),
        (4, "4 DOCKS (Default)  •  Feature Tier"),
        (6, "6 DOCKS  •  Standard KPI Tier"),
        (12, "12 DOCKS  •  Compact Density Tier"),
    ]
    panels: list[tuple[str, Image.Image]] = []
    for count, label in configs:
        ctx = RenderContext(
            now=DEMO_NOW,
            site=SITE_HOBOKEN,
            observations={
                "citibike": _hoboken_bikes_obs(count),
                "njt_bus": _hoboken_bus_obs(),
            },
            batt_level=87,
            active_view="micromobility",
            available_views=[
                "transit_bus",
                "transit_rail",
                "transit_path",
                "micromobility",
                "weather",
            ],
            view_labels=registry.view_labels(),
            width=800,
            height=600,
        )
        raw = _render_raw_screen(registry, "micromobility", ctx, scale=0.8)  # 640x480
        panels.append((label, _apply_eink_paper_tone(raw)))

    pw, ph = panels[0][1].size
    pad = 24
    gap_x = 24
    gap_y = 22
    label_h = 34
    card_pad = 10

    cell_w = pw + card_pad * 2
    cell_h = ph + card_pad * 2 + label_h

    total_w = pad * 2 + cell_w * 2 + gap_x
    total_h = pad * 2 + cell_h * 2 + gap_y

    out = Image.new("RGBA", (total_w, total_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(out)

    # Outer dark slate card backdrop so labels & screens pop on both light/dark GitHub
    draw.rounded_rectangle(
        [0, 0, total_w - 1, total_h - 1],
        radius=20,
        fill=(24, 26, 30, 255),
        outline=(58, 62, 70, 255),
        width=2,
    )

    font = _load_ui_font(17, bold=True)

    for idx, (label, panel_img) in enumerate(panels):
        row, col = divmod(idx, 2)
        x0 = pad + col * (cell_w + gap_x)
        y0 = pad + row * (cell_h + gap_y)

        draw.rounded_rectangle(
            [x0, y0, x0 + cell_w, y0 + cell_h],
            radius=12,
            fill=(34, 37, 43, 255),
            outline=(62, 66, 76, 255),
            width=1,
        )
        draw.text((x0 + 14, y0 + 8), label, fill=(235, 238, 244, 255), font=font)

        sx = x0 + card_pad
        sy = y0 + label_h
        mask = Image.new("L", (pw, ph), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, pw - 1, ph - 1], radius=5, fill=255
        )
        out.paste(panel_img.convert("RGBA"), (sx, sy), mask)

    return out


def _save_png(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG", optimize=True)
    size_kb = path.stat().st_size / 1024.0
    print(
        f"wrote {path.relative_to(REPO_ROOT)} ({img.width}x{img.height}, {size_kb:.1f} KB)"
    )


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Isolated in-memory registry (never touches host config/dashboards)
    registry = DashboardRegistry(dashboards_dir=None)

    mta_spec_path = (
        REPO_ROOT / "config/examples/nyc_mta_subway/dashboards/mta_subway.json"
    )
    home_spec_path = (
        REPO_ROOT / "config/examples/home_assistant/dashboards/home_status.json"
    )
    registry.register(
        validate_dashboard_spec(json.loads(mta_spec_path.read_text("utf-8")))
    )
    registry.register(
        validate_dashboard_spec(json.loads(home_spec_path.read_text("utf-8")))
    )

    five_tabs = [
        "transit_bus",
        "transit_rail",
        "transit_path",
        "micromobility",
        "weather",
    ]
    base_labels = registry.view_labels()

    hoboken_obs: dict[str, Observation[Any]] = {
        "njt_bus": _hoboken_bus_obs(),
        "njt_rail": _hoboken_rail_obs(),
        "path_rail": _hoboken_path_obs(),
        "citibike": _hoboken_bikes_obs(4),
        "weather": _weather_obs(SITE_HOBOKEN),
    }

    # 1. Hero Paperwhite 5 showcase (Transit Bus, large crisp native scale)
    hero_ctx = RenderContext(
        now=DEMO_NOW,
        site=SITE_HOBOKEN,
        observations=hoboken_obs,
        batt_level=87,
        active_view="transit_bus",
        available_views=five_tabs,
        view_labels=base_labels,
        width=800,
        height=600,
    )
    hero_raw = _render_raw_screen(registry, "transit_bus", hero_ctx, scale=1.5)
    _save_png(
        _frame_pw5(hero_raw, bezel=24, grip_extra=20, shadow_pad=24),
        OUT_DIR / "hero-pw5.png",
    )

    # 2. Core gallery cards (1000x750 inner screen, crisp framed)
    gallery_views: list[
        tuple[str, str, SiteConfig, dict[str, Observation[Any]], list[str]]
    ] = [
        ("view-rail.png", "transit_rail", SITE_HOBOKEN, hoboken_obs, five_tabs),
        ("view-bikes.png", "micromobility", SITE_HOBOKEN, hoboken_obs, five_tabs),
        ("view-weather.png", "weather", SITE_HOBOKEN, hoboken_obs, five_tabs),
        (
            "view-mta-subway.png",
            "mta_subway",
            SITE_MANHATTAN,
            {
                "mta_subway": _mta_subway_obs(),
                "citibike": _manhattan_bikes_obs(),
                "weather": _weather_obs(SITE_MANHATTAN),
            },
            ["mta_subway", "transit_path", "micromobility", "weather"],
        ),
        ("view-path.png", "transit_path", SITE_HOBOKEN, hoboken_obs, five_tabs),
        (
            "view-home-assistant.png",
            "home_status",
            SITE_HOME,
            {
                "ha_living_room": Observation(
                    data={"state": "71"},
                    status=STATUS_OK,
                    as_of=DEMO_TS,
                    source="http_json:ha",
                    is_live=True,
                ),
                "ha_front_door": Observation(
                    data={"state": "Closed"},
                    status=STATUS_OK,
                    as_of=DEMO_TS,
                    source="http_json:ha",
                    is_live=True,
                ),
                "ha_thermostat": Observation(
                    data={"state": "Heat • 70°F"},
                    status=STATUS_OK,
                    as_of=DEMO_TS,
                    source="http_json:ha",
                    is_live=True,
                ),
                "weather": _weather_obs(SITE_HOME),
            },
            ["home_status", "weather", "micromobility"],
        ),
    ]

    for filename, view_id, site, obs, tabs in gallery_views:
        ctx = RenderContext(
            now=DEMO_NOW,
            site=site,
            observations=obs,
            batt_level=87,
            active_view=view_id,
            available_views=tabs,
            view_labels=base_labels,
            width=800,
            height=600,
        )
        raw = _render_raw_screen(registry, view_id, ctx, scale=1.15)
        framed = _frame_pw5(
            raw, bezel=18, grip_extra=14, shadow_pad=18, outer_radius=26
        )
        _save_png(framed, OUT_DIR / filename)

    # 3. Dynamic dock density 4-up collage
    _save_png(_build_dock_tiers_collage(registry), OUT_DIR / "dock-tiers.png")


if __name__ == "__main__":
    main()
