"""Unit tests for canvas.py, dashboard_dsl.py, dashboards.py, render_dashboard.py, kindle_image.py."""

import json
import os
import tempfile
import unittest
import unittest.mock
from datetime import datetime
from zoneinfo import ZoneInfo

import canvas
import dashboard_dsl
import dashboards
import kindle_image
import observations
import render_dashboard
import site_config
from PIL import Image, ImageDraw
from providers.weather_openmeteo import build_mock_weather

from tests import IsolatedConfigMixin

NY = ZoneInfo("America/New_York")


class _ExplodingWidget(dashboard_dsl.Widget):
    def render(self, draw, rect, ctx):
        raise RuntimeError("boom widget")


class TestCanvasAndKindleImage(unittest.TestCase):
    def test_eta_and_badge_helpers(self):
        self.assertEqual(canvas.parse_minutes("5 MIN"), 5)
        self.assertEqual(canvas.parse_minutes("NOW"), 0)
        self.assertEqual(canvas.parse_minutes("APPROACHING"), 0)
        self.assertEqual(canvas.parse_minutes("DUE"), 0)
        self.assertIsNone(canvas.parse_minutes("12m sched"))
        self.assertIsNone(canvas.parse_minutes("08:30 AM"))

        d5 = observations.Departure(
            route="126",
            headsign="NYC",
            stop_id="S1",
            eta_text="5 MIN",
            minutes=5,
            is_live=True,
        )
        d0 = observations.Departure(
            route="126",
            headsign="NYC",
            stop_id="S1",
            eta_text="NOW",
            minutes=0,
            is_live=True,
        )
        d90 = observations.Departure(
            route="126",
            headsign="NYC",
            stop_id="S1",
            eta_text="90 MIN",
            minutes=90,
            is_live=True,
        )
        d120 = observations.Departure(
            route="126",
            headsign="NYC",
            stop_id="S1",
            eta_text="120 MIN",
            minutes=120,
            epoch=1760270400.0,
            is_live=True,
        )
        dc = observations.Departure(
            route="126",
            headsign="NYC",
            stop_id="S1",
            eta_text="08:30 AM",
            minutes=None,
            is_live=False,
        )
        dcanc = observations.Departure(
            route="126",
            headsign="NYC",
            stop_id="S1",
            eta_text="",
            status_text="CANCELLED",
            minutes=None,
            is_live=True,
        )
        ddel = observations.Departure(
            route="126",
            headsign="NYC",
            stop_id="S1",
            eta_text="",
            status_text="DELAYED 5m",
            minutes=None,
            is_live=True,
        )
        dsch = observations.Departure(
            route="126",
            headsign="NYC",
            stop_id="S1",
            eta_text="",
            status_text="SCHED",
            minutes=None,
            is_live=False,
        )
        self.assertEqual(canvas.format_hero_eta(d5), ("5", "MIN"))
        self.assertEqual(canvas.format_hero_eta(d0), ("DUE", ""))
        self.assertEqual(canvas.format_hero_eta(d90), ("1h 30m", ""))
        self.assertIn(canvas.format_hero_eta(d120)[1], ("AM", "PM"))
        self.assertEqual(canvas.format_hero_eta(dc), ("08:30", "AM"))
        self.assertEqual(canvas.format_hero_eta(dcanc), ("CANC", ""))
        self.assertEqual(canvas.format_hero_eta(ddel), ("DELAY", ""))
        self.assertEqual(canvas.format_hero_eta(dsch), ("SCHED", ""))

        self.assertEqual(canvas.resolve_departure_badge(dcanc, 3)[0], "CANCELLED")
        self.assertEqual(canvas.resolve_departure_badge(ddel, 3)[0], "DELAYED 5M")
        self.assertEqual(
            canvas.resolve_departure_badge(
                observations.Departure(
                    route="M&E",
                    headsign="Dover",
                    stop_id="HB",
                    eta_text="1 MIN",
                    status_text="BOARDING",
                    minutes=1,
                    is_live=True,
                ),
                3,
            )[0],
            "BOARDING",
        )
        self.assertEqual(
            canvas.resolve_departure_badge(
                observations.Departure(
                    route="M&E",
                    headsign="Dover",
                    stop_id="HB",
                    eta_text="",
                    status_text="CUSTOM",
                    minutes=None,
                    is_live=True,
                ),
                3,
            )[0],
            "CUSTOM",
        )
        self.assertEqual(
            canvas.format_hero_eta(
                observations.Departure(
                    route="126",
                    headsign="NYC",
                    stop_id="S1",
                    eta_text="",
                    status_text="",
                    minutes=None,
                    is_live=False,
                )
            ),
            ("--", ""),
        )
        self.assertEqual(canvas.resolve_departure_badge(d0, 3, compact=True)[0], "RUN!")
        self.assertEqual(canvas.resolve_departure_badge(d5, 3)[0], "WALK NOW")
        self.assertEqual(
            canvas.resolve_departure_badge(
                observations.Departure(
                    route="126",
                    headsign="NYC",
                    stop_id="S1",
                    eta_text="9 MIN",
                    minutes=9,
                    is_live=True,
                ),
                3,
            )[0],
            "GET READY",
        )
        self.assertEqual(canvas.resolve_departure_badge(d90, 3)[0], "ON TIME")
        self.assertEqual(
            canvas.resolve_departure_badge(
                observations.Departure(
                    route="126",
                    headsign="NYC",
                    stop_id="S1",
                    eta_text="20 MIN",
                    minutes=20,
                    is_live=False,
                ),
                3,
            )[0],
            "SCHEDULED",
        )
        self.assertIsNone(canvas.resolve_departure_badge(dc, 3))

    def test_scaled_draw_and_primitives(self):
        img = Image.new("L", (1600, 1200), 255)
        sd = canvas.ScaledDraw(ImageDraw.Draw(img), scale=2.0)
        font = canvas.get_font(16, bold=True)
        sd.text((20, 20), "Hello", font=font, fill=0)
        self.assertGreater(sd.textlength("Hello", font=font), 0)
        self.assertIsNotNone(sd.textbbox((20, 20), "Hello", font=font))
        sd.line([(0, 0), (100, 100)], fill=0, width=2)
        sd.rectangle([10, 10, 50, 50], outline=0, width=1)
        sd.rounded_rectangle([60, 10, 120, 50], radius=6, outline=0, width=2)
        sd.polygon([(10, 60), (30, 60), (20, 80)], fill=0)
        sd.ellipse([10, 90, 40, 120], outline=0)
        sd.arc([50, 90, 80, 120], 0, 180, fill=0)
        sd.pieslice([90, 90, 120, 120], 0, 90, fill=0)
        sd.chord([130, 90, 160, 120], 0, 180, fill=0)

        self.assertEqual(canvas.ellipsize_to_width(sd, "Short", font, 200), "Short")
        self.assertTrue(
            canvas.ellipsize_to_width(
                sd, "A very long station name indeed", font, 60
            ).endswith("…")
        )
        self.assertEqual(canvas.ellipsize_to_width(sd, "Hello", font, 1), "")
        canvas.draw_header_badge(sd, 100, 100, "LIVE", font)
        self.assertGreater(canvas.mock_badge_width(sd, font), 0)
        canvas.draw_mock_badge(sd, 300, 100, font)
        canvas.draw_battery_indicator(sd, 400, 100, 85, True)
        canvas.draw_battery_indicator(sd, 440, 100, 50, False)
        canvas.draw_battery_indicator(sd, 480, 100, 5, False)
        canvas.draw_battery_indicator(sd, 520, 100, None, False)
        canvas.draw_brightness_button(sd, 580, 10, 34)
        canvas.draw_refresh_button(sd, 620, 10, 34)
        canvas.draw_vector_bolt(sd, 100, 140, 18, fill="black")
        canvas.draw_centered_text(sd, 100, 160, 220, 190, "CENTER", font, fill="black")
        canvas.draw_bottom_button_bar(
            sd,
            20,
            550,
            780,
            590,
            [
                ("transit_bus", "BUS"),
                ("transit_rail", "RAIL"),
                ("micromobility", "BIKES"),
                ("weather", "WEATHER"),
            ],
            active_view="transit_bus",
        )
        canvas.draw_bottom_button_bar(
            sd, 20, 550, 780, 590, [], active_view="transit_bus"
        )
        canvas.draw_status_strip(sd, 20, 550, 780, 590, "Dormant until 07:00")

    def test_kindle_image_scaling_and_rotation(self):
        self.assertEqual(kindle_image.sanitize_kindle_panel(1648, 1236), (1648, 1236))
        self.assertEqual(kindle_image.sanitize_kindle_panel(1200, 900), (1200, 900))
        self.assertEqual(
            kindle_image.sanitize_kindle_panel("bad", "vals"),
            kindle_image.PW5_LANDSCAPE,
        )
        self.assertEqual(
            kindle_image.sanitize_kindle_panel(50, 50), kindle_image.PW5_LANDSCAPE
        )
        self.assertGreater(kindle_image.native_render_scale(1648, 800), 2.0)

        img = Image.new("RGB", (800, 600), (255, 255, 255))
        for deg, expected in (
            (270, (1236, 1648)),
            (90, (1236, 1648)),
            (180, (1648, 1236)),
            (0, (1648, 1236)),
        ):
            out = kindle_image.format_for_kindle(
                img, orientation="landscape", rotation=deg, target=(1648, 1236)
            )
            self.assertEqual(out.size, expected)
            self.assertEqual(out.mode, "L")
        out_p = kindle_image.format_for_kindle(
            img, orientation="portrait", rotation=0, target=(1236, 1648)
        )
        self.assertEqual(out_p.mode, "L")


class TestDashboardDSLAndWidgets(IsolatedConfigMixin, unittest.TestCase):
    def _make_ctx(
        self, site=None, obs=None, presentation="interactive", active_view="transit_bus"
    ):
        return dashboard_dsl.RenderContext(
            now=datetime(2026, 10, 12, 8, 30, tzinfo=NY),
            site=site or site_config.default_site_config(),
            observations=obs or {},
            is_mock=True,
            batt_level=80,
            is_charging=False,
            active_view=active_view,
            presentation=presentation,
            status_note="Sleeping until 07:00",
            available_views=("transit_bus", "micromobility", "weather"),
            view_labels={
                "transit_bus": "BUS",
                "micromobility": "BIKES",
                "weather": "WEATHER",
            },
        )

    def test_layout_axis_allocation_and_last_child_preservation(self):
        n1 = dashboard_dsl.WidgetNode(
            dashboard_dsl.TextNoticeWidget("T", "Top"), fixed_height=50
        )
        n2 = dashboard_dsl.WidgetNode(
            dashboard_dsl.TextNoticeWidget("M", "Mid"), flex=1.0
        )
        n3 = dashboard_dsl.WidgetNode(
            dashboard_dsl.TextNoticeWidget("B", "Bot"), fixed_height=40
        )
        sizes = dashboard_dsl._allocate_axis([n1, n2, n3], total=600, gap=10, axis="y")
        self.assertEqual(sizes[0], 50)
        self.assertEqual(sizes[2], 40)
        self.assertEqual(sizes[1], 600 - 50 - 40 - 20)

        h_sizes = dashboard_dsl._allocate_axis(
            [
                dashboard_dsl.WidgetNode(
                    dashboard_dsl.TextNoticeWidget("L", "Left"), fixed_width=100
                ),
                dashboard_dsl.WidgetNode(
                    dashboard_dsl.TextNoticeWidget("R", "Right"), flex=1.0
                ),
            ],
            total=500,
            gap=10,
            axis="x",
        )
        self.assertEqual(h_sizes, [100, 390])
        self.assertEqual(
            dashboard_dsl._allocate_axis([], total=100, gap=5, axis="y"), []
        )

    def test_all_builtin_dashboards_render_cleanly_including_metric_europe(self):
        for view_id in (
            "transit_bus",
            "transit_rail",
            "transit_path",
            "micromobility",
            "weather",
        ):
            for h in (600, 480):
                for pres in ("interactive", "idle", "dormant"):
                    img, resolved, obs_map = render_dashboard.render_dashboard_image(
                        view=view_id,
                        is_mock=True,
                        presentation=pres,
                        status_note="Test status note",
                        batt_level=72,
                        is_charging=(pres == "interactive"),
                        width=800,
                        height=h,
                        scale=1.0,
                    )
                    self.assertEqual(resolved, view_id)
                    self.assertEqual(img.size, (800, h))
                    self.assertTrue(len(obs_map) >= 1)
                    self.assertLess(
                        img.convert("L").getextrema()[0],
                        100,
                        f"{view_id}/{h}/{pres} rendered blank",
                    )

        # Exercise headsign cleanup, clock formatting, and weather thermal/KPI branches
        self.assertEqual(
            dashboard_dsl._clean_headsign("126", "126 NEW YORK"), "NEW YORK"
        )
        self.assertEqual(
            dashboard_dsl._clean_headsign("126", "126 - Port Authority"),
            "Port Authority",
        )
        self.assertEqual(dashboard_dsl._clean_headsign("126", "New York"), "New York")
        self.assertEqual(
            dashboard_dsl._format_dep_clock(
                observations.Departure(
                    route="126",
                    headsign="NYC",
                    stop_id="S1",
                    eta_text="5 MIN",
                    minutes=5,
                    epoch=datetime(2026, 12, 4, 8, 5, tzinfo=NY).timestamp(),
                    is_live=True,
                ),
                site_config.default_site_config(),
            ),
            "8:05 AM",
        )
        self.assertEqual(
            dashboard_dsl._format_dep_clock(
                observations.Departure(
                    route="126",
                    headsign="NYC",
                    stop_id="S1",
                    eta_text="9:15 AM",
                    minutes=None,
                    epoch=None,
                    is_live=False,
                ),
                site_config.default_site_config(),
            ),
            "9:15 AM",
        )
        from dataclasses import replace as _dc_replace

        base_w = build_mock_weather(site_config.default_site_config())
        img_w = Image.new("L", (800, 600), 255)
        draw_w = canvas.ScaledDraw(ImageDraw.Draw(img_w), 1.0)
        for temp, feels, hum, wind, precip in (
            (28, 20, 25, 22, 65),
            (44, 48, 82, 14, 30),
            (55, 55, 50, 3, 10),
            (85, 92, 75, 10, 0),
        ):
            w_var = _dc_replace(
                base_w,
                temp=temp,
                apparent_temp=feels,
                humidity=hum,
                wind_speed=wind,
                precip_prob=precip,
            )
            ctx_w = self._make_ctx(
                obs={
                    "weather": observations.Observation(
                        data=w_var, status=observations.STATUS_OK
                    )
                },
                active_view="weather",
            )
            dashboard_dsl.WeatherHeroWidget(feed="weather").render(
                draw_w, dashboard_dsl.Rect(20, 80, 520, 360), ctx_w
            )
            dashboard_dsl.PrecipCardWidget(feed="weather").render(
                draw_w, dashboard_dsl.Rect(534, 80, 780, 360), ctx_w
            )

        # Subway/rapid-transit hero widget with circle bullets (A, 1), pills (33RD), urgent & empty cards
        subway_snap = observations.TransitSnapshot(
            agency="MTA Subway",
            mode="subway",
            title="14th St Subway",
            stops=(
                observations.TransitStopSchedule(
                    stop=observations.TransitStop(
                        id="A31N",
                        name="14th St • Uptown",
                        subtitle="8th Ave (A/C/E) & 7th Ave (1/2/3)",
                        walk_min=3,
                        mode="subway",
                    ),
                    departures=(
                        observations.Departure(
                            route="A",
                            headsign="Inwood - 207 St",
                            stop_id="A31N",
                            eta_text="0 MIN",
                            minutes=0,
                            epoch=datetime(2026, 12, 4, 8, 30, tzinfo=NY).timestamp(),
                            status_text="ARRIVING",
                            is_live=True,
                            mode="subway",
                        ),
                        observations.Departure(
                            route="1",
                            headsign="Van Cortlandt Pk - 242 St",
                            stop_id="A31N",
                            eta_text="5 MIN",
                            minutes=5,
                            epoch=datetime(2026, 12, 4, 8, 35, tzinfo=NY).timestamp(),
                            is_live=True,
                            mode="subway",
                        ),
                        observations.Departure(
                            route="33RD",
                            headsign="33rd Street",
                            stop_id="A31N",
                            eta_text="11 MIN",
                            minutes=11,
                            epoch=datetime(2026, 12, 4, 8, 41, tzinfo=NY).timestamp(),
                            is_live=False,
                            mode="subway",
                        ),
                    ),
                ),
                observations.TransitStopSchedule(
                    stop=observations.TransitStop(
                        id="A31S",
                        name="14th St • Downtown",
                        subtitle="8th Ave (A/C/E)",
                        walk_min=0,
                        mode="subway",
                    ),
                    departures=(),
                ),
            ),
        )
        ctx_sub = self._make_ctx(
            obs={
                "mta_subway": observations.Observation(
                    data=subway_snap,
                    status=observations.STATUS_STALE,
                    as_of=1700000000.0,
                )
            }
        )
        dashboard_dsl.TransitDeparturesWidget(feed="mta_subway", style="hero").render(
            draw_w, dashboard_dsl.Rect(20, 80, 780, 480), ctx_sub
        )
        dashboard_dsl.TransitDeparturesWidget(feed="mta_subway", style="hero").render(
            draw_w, dashboard_dsl.Rect(20, 80, 780, 320), ctx_sub
        )

        # Size-adaptive MicromobilityWidget grid solver, status pills, and all 4 visual tiers
        self.assertEqual(dashboard_dsl._dock_grid_rows(0), [])
        self.assertEqual(dashboard_dsl._dock_grid_rows(1), [1])
        self.assertEqual(dashboard_dsl._dock_grid_rows(3), [3])
        self.assertEqual(dashboard_dsl._dock_grid_rows(4), [2, 2])
        self.assertEqual(dashboard_dsl._dock_grid_rows(5), [2, 3])
        self.assertEqual(dashboard_dsl._dock_grid_rows(6), [2, 2, 2])
        self.assertEqual(dashboard_dsl._dock_grid_rows(9), [3, 3, 3])
        self.assertEqual(dashboard_dsl._dock_grid_rows(12), [3, 3, 3, 3])

        self.assertEqual(
            dashboard_dsl._dock_status_pill(
                observations.MicromobilityStation(
                    id="a", name="A", full_name="A", is_offline=True
                )
            )[0],
            "OFFLINE",
        )
        self.assertEqual(
            dashboard_dsl._dock_status_pill(
                observations.MicromobilityStation(
                    id="b", name="B", full_name="B", ebikes=4
                )
            )[0],
            "E-BIKES READY",
        )
        self.assertEqual(
            dashboard_dsl._dock_status_pill(
                observations.MicromobilityStation(
                    id="c", name="C", full_name="C", ebikes=1
                )
            )[0],
            "LOW E-BIKES",
        )
        self.assertEqual(
            dashboard_dsl._dock_status_pill(
                observations.MicromobilityStation(
                    id="d", name="D", full_name="D", classic_bikes=5
                )
            )[0],
            "CLASSIC ONLY",
        )
        self.assertEqual(
            dashboard_dsl._dock_status_pill(
                observations.MicromobilityStation(
                    id="e", name="E", full_name="E", docks=8
                )
            )[0],
            "DOCKS ONLY",
        )
        self.assertEqual(
            dashboard_dsl._dock_status_pill(
                observations.MicromobilityStation(id="f", name="F", full_name="F")
            )[0],
            "EMPTY",
        )

        # Render 1, 2, 3, 4, 5, 6, 9, 12 docks (exercising Hero, Feature, Standard, Compact + offline)
        sample_docks = tuple(
            observations.MicromobilityStation(
                id=f"s{i}",
                name=f"Station {i} & Ave",
                full_name=f"Station {i} & Ave",
                ebikes=0 if i % 4 == 3 else (5 - (i % 4)),
                classic_bikes=6 + i,
                total_bikes=10 + i,
                docks=8,
                walk_min=2 + (i % 6),
                distance_m=180 + i * 50,
                is_offline=(i == 11),
                is_unknown=(i == 11),
            )
            for i in range(12)
        )
        for n_docks, rect_box in (
            (1, dashboard_dsl.Rect(20, 80, 780, 460)),
            (2, dashboard_dsl.Rect(20, 80, 780, 460)),
            (3, dashboard_dsl.Rect(20, 80, 780, 460)),
            (4, dashboard_dsl.Rect(20, 80, 780, 460)),
            (5, dashboard_dsl.Rect(20, 80, 780, 460)),
            (6, dashboard_dsl.Rect(20, 80, 780, 460)),
            (9, dashboard_dsl.Rect(20, 80, 780, 460)),
            (12, dashboard_dsl.Rect(20, 80, 780, 460)),
            (6, dashboard_dsl.Rect(20, 80, 780, 340)),
        ):
            snap_n = observations.MicromobilitySnapshot(
                network="Citi Bike", stations=sample_docks[:n_docks]
            )
            ctx_n = self._make_ctx(
                obs={
                    "citibike": observations.Observation(
                        data=snap_n, status=observations.STATUS_OK
                    )
                }
            )
            dashboard_dsl.MicromobilityWidget(
                feed="citibike", style="hero", max_stations=None
            ).render(draw_w, rect_box, ctx_n)

        # Offline dock in each size tier
        off_dock = observations.MicromobilityStation(
            id="off", name="Offline Dock", full_name="Offline Dock", is_offline=True
        )
        off_ctx = self._make_ctx(
            obs={
                "citibike": observations.Observation(
                    data=observations.MicromobilitySnapshot(
                        network="Citi Bike", stations=(off_dock,)
                    ),
                    status=observations.STATUS_OK,
                )
            }
        )
        for r_off in (
            dashboard_dsl.Rect(20, 80, 780, 380),
            dashboard_dsl.Rect(20, 80, 400, 260),
            dashboard_dsl.Rect(20, 80, 400, 195),
            dashboard_dsl.Rect(20, 80, 260, 150),
        ):
            dashboard_dsl.MicromobilityWidget(feed="citibike", style="hero").render(
                draw_w, r_off, off_ctx
            )

        # Non-Hoboken European metric site (Zürich) with 100% precipitation containment check
        zu = site_config.parse_site_config(
            {
                "version": 2,
                "name": "Zürich HB",
                "city": "Zürich",
                "state": "",
                "country": "CH",
                "latitude": 47.3779,
                "longitude": 8.5402,
                "timezone": "Europe/Zurich",
                "units": "metric",
            }
        )
        from dataclasses import replace

        w = replace(build_mock_weather(zu), precip_prob=100)
        obs = {
            "weather": observations.Observation(
                data=w, status=observations.STATUS_OK, source="mock"
            )
        }
        ctx = self._make_ctx(site=zu, obs=obs, active_view="weather")
        img = Image.new("L", (800, 600), 255)
        draw = canvas.ScaledDraw(ImageDraw.Draw(img), 1.0)
        spec = dashboards.REGISTRY.get("weather")
        assert spec is not None
        dashboards.parse_layout_node(spec.layout_data).layout_and_render(
            draw, dashboard_dsl.Rect(0, 0, 800, 600), ctx
        )
        right_col_min = min(img.getpixel((798, y)) for y in range(600))
        self.assertEqual(right_col_min, 255)

    def test_widget_error_empty_stale_and_generic_widgets(self):
        img = Image.new("L", (800, 600), 255)
        draw = canvas.ScaledDraw(ImageDraw.Draw(img), 1.0)
        rect = dashboard_dsl.Rect(20, 20, 780, 580)
        bar_rect = dashboard_dsl.Rect(20, 480, 780, 540)

        err_obs = {
            "njt_bus": observations.Observation(
                data=None,
                status=observations.STATUS_ERROR,
                source="gtfs",
                error="Feed offline",
            ),
            "citibike": observations.Observation(
                data=None, status=observations.STATUS_EMPTY, source="gbfs"
            ),
            "weather": observations.Observation(
                data=None,
                status=observations.STATUS_ERROR,
                source="open-meteo",
                error="Timeout",
            ),
            "ha": observations.Observation(
                data={"temp": "71", "humidity": "44%"},
                status=observations.STATUS_OK,
                source="http",
            ),
            "ha_stale": observations.Observation(
                data={"temp": "70"},
                status=observations.STATUS_STALE,
                as_of=1700000000.0,
                source="cache",
            ),
            "ha_err": observations.Observation(
                data=None,
                status=observations.STATUS_ERROR,
                source="http",
                error="Unreachable",
            ),
        }
        ctx = self._make_ctx(obs=err_obs)
        dashboard_dsl.TransitDeparturesWidget(feed="njt_bus", style="hero").render(
            draw, rect, ctx
        )
        dashboard_dsl.TransitDeparturesWidget(feed="njt_bus", style="bar").render(
            draw, bar_rect, ctx
        )
        dashboard_dsl.MicromobilityWidget(feed="citibike", style="hero").render(
            draw, rect, ctx
        )
        dashboard_dsl.MicromobilityWidget(feed="citibike", style="bar").render(
            draw, bar_rect, ctx
        )
        dashboard_dsl.WeatherHeroWidget(feed="weather").render(draw, rect, ctx)
        dashboard_dsl.PrecipCardWidget(feed="weather").render(draw, rect, ctx)
        dashboard_dsl.WeatherForecastWidget(feed="weather").render(draw, rect, ctx)
        dashboard_dsl.MetricCardWidget(
            title="HOME TEMP", feed="ha", path="temp", unit="°F", subtitle="Living room"
        ).render(draw, rect, ctx)
        dashboard_dsl.MetricCardWidget(
            title="STALE TEMP", feed="ha_stale", path="temp", unit="°F"
        ).render(draw, rect, ctx)
        dashboard_dsl.MetricCardWidget(
            title="ERR TEMP", feed="ha_err", path="temp", unit="°F"
        ).render(draw, rect, ctx)
        dashboard_dsl.MetricCardWidget(title="STATIC", value="42", badge="OK").render(
            draw, rect, ctx
        )
        dashboard_dsl.EntityListWidget(
            entities=[
                {"label": "Temp", "path": "temp", "unit": "°F"},
                {"label": "Humidity", "path": "humidity"},
            ],
            feed="ha",
            title="SENSORS",
        ).render(draw, rect, ctx)
        dashboard_dsl.EntityListWidget(
            entities=[{"label": "Temp", "path": "temp"}], feed="ha_err", title="BROKEN"
        ).render(draw, rect, ctx)
        dashboard_dsl.TextNoticeWidget(title="Notice", body="Hello {site.city}").render(
            draw, rect, ctx
        )

        w_stale = build_mock_weather(site_config.default_site_config())
        rail_snap = observations.TransitSnapshot(
            agency="NJT Rail",
            mode="rail",
            title="Hoboken Rail",
            stops=[
                observations.TransitStopSchedule(
                    stop=observations.TransitStop("HB", "Hoboken Terminal"),
                    departures=[
                        observations.Departure(
                            route="M&E",
                            headsign="Dover",
                            stop_id="HB",
                            eta_text="4 MIN",
                            minutes=4,
                            is_live=True,
                            track="5",
                            train_id="6615",
                            status_text="Boarding",
                            mode="rail",
                        )
                    ],
                )
            ],
        )
        single_bus = observations.TransitSnapshot(
            agency="MBTA",
            mode="bus",
            title="Route 1",
            stops=[
                observations.TransitStopSchedule(
                    stop=observations.TransitStop("S1", "Harvard Sq", walk_min=2),
                    departures=[],
                )
            ],
        )
        stale_bikes = observations.MicromobilitySnapshot(
            network="Bluebikes",
            stations=[
                observations.MicromobilityStation(
                    id="1",
                    name="Dock A",
                    full_name="Dock A",
                    ebikes=0,
                    classic_bikes=0,
                    total_bikes=0,
                    docks=10,
                    walk_min=2,
                ),
                observations.MicromobilityStation(
                    id="2",
                    name="Dock B",
                    full_name="Dock B",
                    ebikes=2,
                    classic_bikes=3,
                    total_bikes=5,
                    docks=4,
                    walk_min=4,
                ),
            ],
        )
        ctx_rich = self._make_ctx(
            obs={
                "njt_rail": observations.Observation(
                    data=rail_snap,
                    status=observations.STATUS_OK,
                    as_of=1700000000.0,
                    source="raildata",
                ),
                "single_bus": observations.Observation(
                    data=single_bus,
                    status=observations.STATUS_STALE,
                    as_of=1700000000.0,
                    source="cache",
                ),
                "citibike": observations.Observation(
                    data=stale_bikes,
                    status=observations.STATUS_STALE,
                    as_of=1700000000.0,
                    source="cache",
                ),
                "weather": observations.Observation(
                    data=w_stale,
                    status=observations.STATUS_STALE,
                    as_of=1700000000.0,
                    source="cache",
                ),
            }
        )
        dashboard_dsl.TransitDeparturesWidget(feed="njt_rail", style="bar").render(
            draw, bar_rect, ctx_rich
        )
        dashboard_dsl.TransitDeparturesWidget(feed="njt_rail", style="hero").render(
            draw, rect, ctx_rich
        )
        dashboard_dsl.TransitDeparturesWidget(feed="single_bus", style="hero").render(
            draw, rect, ctx_rich
        )
        dashboard_dsl.MicromobilityWidget(feed="citibike", style="hero").render(
            draw, rect, ctx_rich
        )
        dashboard_dsl.MicromobilityWidget(feed="citibike", style="bar").render(
            draw, bar_rect, ctx_rich
        )
        dashboard_dsl.WeatherHeroWidget(feed="weather").render(draw, rect, ctx_rich)
        dashboard_dsl.PrecipCardWidget(feed="weather").render(draw, rect, ctx_rich)
        # Test additional DSL branches: resolve_text, Box fill/no-border, Header toggles,
        # empty rail/bus/forecast/entity lists, offline/unknown micromobility stations
        self.assertEqual(
            ctx_rich.resolve_text("{site.name}|{site.city}|{site.region}"),
            f"{ctx_rich.site.name}|{ctx_rich.site.city}|{ctx_rich.site.display_region}",
        )
        dashboard_dsl.HeaderWidget(
            badge="",
            title="{site.name}",
            subtitle="",
            show_time=False,
            show_battery=False,
            show_date=False,
            show_brightness=False,
            show_divider=False,
        ).render(draw, dashboard_dsl.Rect(0, 0, 800, 60), ctx_rich)
        dashboard_dsl.Box(
            child=dashboard_dsl.WidgetNode(
                dashboard_dsl.TextNoticeWidget(
                    "Filled", "Body", border=False, badge=None
                )
            ),
            border=False,
            fill="#f0f0f0",
            padding=8,
        ).layout_and_render(draw, rect, ctx_rich)
        dashboard_dsl.VStack(children=[]).layout_and_render(draw, rect, ctx_rich)
        dashboard_dsl.HStack(children=[]).layout_and_render(draw, rect, ctx_rich)

        # Offline & unknown micromobility stations + empty rail board + empty forecast
        off_bikes = observations.MicromobilitySnapshot(
            network="Net",
            stations=[
                observations.MicromobilityStation(
                    id="1", name="Off", full_name="Off", walk_min=2, is_offline=True
                ),
                observations.MicromobilityStation(
                    id="2", name="Unk", full_name="Unk", walk_min=3, is_unknown=True
                ),
            ],
        )
        empty_rail = observations.TransitSnapshot(
            agency="Rail",
            mode="rail",
            title="Empty Rail",
            stops=[
                observations.TransitStopSchedule(
                    stop=observations.TransitStop("HB", "Hoboken"), departures=[]
                )
            ],
        )
        from dataclasses import replace

        w_nofc = replace(
            build_mock_weather(site_config.default_site_config()), forecast=()
        )
        ctx_edge = self._make_ctx(
            obs={
                "off_bikes": observations.Observation(
                    data=off_bikes, status=observations.STATUS_OK
                ),
                "empty_rail": observations.Observation(
                    data=empty_rail, status=observations.STATUS_OK
                ),
                "w_nofc": observations.Observation(
                    data=w_nofc, status=observations.STATUS_OK
                ),
            }
        )
        dashboard_dsl.MicromobilityWidget(feed="off_bikes", style="hero").render(
            draw, rect, ctx_edge
        )
        dashboard_dsl.MicromobilityWidget(feed="off_bikes", style="bar").render(
            draw, bar_rect, ctx_edge
        )
        dashboard_dsl.TransitDeparturesWidget(feed="empty_rail", style="hero").render(
            draw, rect, ctx_edge
        )
        dashboard_dsl.TransitDeparturesWidget(feed="empty_rail", style="bar").render(
            draw, bar_rect, ctx_edge
        )
        dashboard_dsl.WeatherForecastWidget(feed="w_nofc").render(draw, rect, ctx_edge)
        dashboard_dsl.EntityListWidget(
            entities=[], feed="missing_feed", title="NONE"
        ).render(draw, rect, ctx_edge)
        dashboard_dsl.MetricCardWidget(
            title="MISSING", feed="missing_feed", path="x"
        ).render(draw, rect, ctx_edge)
        dashboard_dsl.MetricCardWidget(
            title="EMPTY VAL", value=None, subtitle="", badge=None, border=False
        ).render(draw, rect, ctx_edge)
        dashboard_dsl.EntityListWidget(
            entities=[
                {"label": "Static A", "value": "ON"},
                {"label": "Static B", "value": "OFF"},
            ],
            feed=None,
            title="STATIC LIST",
            border=False,
        ).render(draw, rect, ctx_edge)

        multi_rail = observations.TransitSnapshot(
            agency="NJT Rail",
            mode="rail",
            title="Hoboken Rail",
            stops=[
                observations.TransitStopSchedule(
                    stop=observations.TransitStop("HB", "Hoboken Terminal", walk_min=5),
                    departures=tuple(
                        observations.Departure(
                            route=r,
                            headsign=dst,
                            stop_id="HB",
                            eta_text=eta,
                            minutes=m,
                            is_live=live,
                            track=trk,
                            train_id=tid,
                            status_text=st_txt,
                            mode="rail",
                        )
                        for r, dst, eta, m, live, trk, tid, st_txt in (
                            (
                                "M&E",
                                "Dover",
                                "2 MIN",
                                2,
                                True,
                                "Trk 4",
                                "#6615",
                                "BOARDING",
                            ),
                            (
                                "MAIN",
                                "Suffern",
                                "7 MIN",
                                7,
                                True,
                                "Trk 9",
                                "#1163",
                                "DELAYED 5m",
                            ),
                            (
                                "PVL",
                                "Spring Valley",
                                "12 MIN",
                                12,
                                True,
                                "",
                                "#1621",
                                "CANCELLED",
                            ),
                            (
                                "BC",
                                "Waldwick",
                                "18 MIN",
                                18,
                                True,
                                "Trk 2",
                                "#1261",
                                "ON TIME",
                            ),
                            (
                                "MCL",
                                "Montclair",
                                "25 MIN",
                                25,
                                False,
                                "Trk 12",
                                "#1007",
                                "SCHED",
                            ),
                            (
                                "M&E",
                                "Summit",
                                "32 MIN",
                                32,
                                False,
                                "Trk 5",
                                "#6619",
                                "SCHED",
                            ),
                        )
                    ),
                )
            ],
        )
        ctx_more = self._make_ctx(
            obs={
                "multi_rail": observations.Observation(
                    data=multi_rail,
                    status=observations.STATUS_STALE,
                    as_of=1700000000.0,
                ),
                "err_bikes": observations.Observation(
                    data=None, status=observations.STATUS_ERROR, error="GBFS down"
                ),
                "empty_weather": observations.Observation(
                    data=None, status=observations.STATUS_EMPTY
                ),
                "empty_bus": observations.Observation(
                    data=None, status=observations.STATUS_EMPTY
                ),
            }
        )
        dashboard_dsl.TransitDeparturesWidget(feed="multi_rail", style="hero").render(
            draw, rect, ctx_more
        )
        dashboard_dsl.TransitDeparturesWidget(feed="multi_rail", style="bar").render(
            draw, bar_rect, ctx_more
        )
        dashboard_dsl.TransitDeparturesWidget(feed="empty_bus", style="hero").render(
            draw, rect, ctx_more
        )
        dashboard_dsl.TransitDeparturesWidget(feed="empty_bus", style="bar").render(
            draw, bar_rect, ctx_more
        )
        dashboard_dsl.MicromobilityWidget(feed="err_bikes", style="hero").render(
            draw, rect, ctx_more
        )
        dashboard_dsl.MicromobilityWidget(feed="err_bikes", style="bar").render(
            draw, bar_rect, ctx_more
        )
        dashboard_dsl.WeatherHeroWidget(feed="empty_weather").render(
            draw, rect, ctx_more
        )
        dashboard_dsl.PrecipCardWidget(feed="empty_weather").render(
            draw, rect, ctx_more
        )
        dashboard_dsl.WeatherForecastWidget(feed="empty_weather").render(
            draw, rect, ctx_more
        )

    def test_registry_custom_save_reload_reserved_id_and_render_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            reg = dashboards.DashboardRegistry(dashboards_dir=td)
            self.assertIn("transit_bus", reg.list_ids())
            self.assertIn("transit_rail", reg.list_ids())
            self.assertIn("micromobility", reg.list_ids())
            self.assertIn("weather", reg.list_ids())

            for bad_id in ("auto", "refresh", "BAD ID!"):
                with self.assertRaises(dashboards.DashboardError):
                    dashboards.validate_dashboard_spec(
                        {
                            "id": bad_id,
                            "title": "Bad",
                            "layout": {
                                "type": "text_notice",
                                "title": "x",
                                "body": "y",
                            },
                        }
                    )

            with self.assertRaises(dashboards.DashboardError):
                dashboards.validate_dashboard_spec({"id": "no_title", "layout": {}})
            with self.assertRaises(dashboards.DashboardError):
                dashboards.parse_layout_node({"type": "unknown_widget_xyz"})

            custom_payload = {
                "id": "home_status",
                "title": "Home Status",
                "button_label": "HOME",
                "layout": {
                    "type": "vstack",
                    "padding": 12,
                    "gap": 10,
                    "children": [
                        {"type": "header", "title": "{site.name}", "fixed_height": 56},
                        {
                            "type": "hstack",
                            "flex": 1.0,
                            "gap": 12,
                            "children": [
                                {
                                    "type": "box",
                                    "border": True,
                                    "radius": 10,
                                    "flex": 1.0,
                                    "child": {
                                        "type": "metric_card",
                                        "title": "BATTERY",
                                        "feed": "system",
                                        "path": "batt_level",
                                        "unit": "%",
                                    },
                                },
                                {
                                    "type": "entity_list",
                                    "feed": "static_demo",
                                    "title": "ITEMS",
                                    "entities": [{"label": "Room", "path": "room"}],
                                    "flex": 1.0,
                                },
                            ],
                        },
                        {"type": "button_bar", "fixed_height": 40},
                    ],
                },
            }
            spec = reg.save_custom_dashboard(custom_payload)
            self.assertEqual(spec.id, "home_status")
            self.assertIn("system", spec.referenced_feeds())
            self.assertIn("static_demo", spec.referenced_feeds())
            self.assertTrue(
                dashboards.parse_layout_node(spec.layout_data).has_button_bar()
            )

            # Hot-reload after editing JSON file on disk (bump mtime so reload detects change)
            path = os.path.join(td, "home_status.json")
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            raw["title"] = "Home Updated"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(raw, f)
            st = os.stat(path)
            os.utime(path, (st.st_atime + 5, st.st_mtime + 5))
            reg.reload_custom_dashboards()
            updated = reg.get("home_status")
            assert updated is not None
            self.assertEqual(updated.title, "Home Updated")

            # Deleting a custom file unregisters it on reload
            os.remove(path)
            reg.reload_custom_dashboards()
            self.assertIsNone(reg.get("home_status"))
            self.assertIn("transit_bus", reg.view_labels())
            self.assertTrue(len(reg.list_all()) >= 4)

            # Additional parser validation errors
            for bad_node in (
                "not-dict",
                {"type": "vstack", "children": "not-list"},
                {"type": "hstack", "children": "not-list"},
                {"type": "box"},
                {"type": "box", "child": "not-dict"},
                {"type": "unknown_widget"},
            ):
                with self.assertRaises(dashboards.DashboardError):
                    dashboards.parse_layout_node(bad_node)  # type: ignore[arg-type]

            # Direct reg.render() paths: missing -> False, non-interactive without button_bar, exploding -> error card
            img_r = Image.new("L", (800, 480), 255)
            draw_r = canvas.ScaledDraw(ImageDraw.Draw(img_r), 1.0)
            self.assertFalse(reg.render("nonexistent", draw_r, self._make_ctx()))

            reg.register(
                dashboards.DashboardSpec(
                    id="bare_notice",
                    title="Bare",
                    layout_data={
                        "type": "text_notice",
                        "title": "Bare",
                        "body": "No bar",
                    },
                )
            )
            self.assertTrue(
                reg.render(
                    "bare_notice", draw_r, self._make_ctx(presentation="dormant")
                )
            )

            reg.register(
                dashboards.DashboardSpec(
                    id="exploding",
                    title="Boom",
                    layout_data={"type": "text_notice", "title": "x", "body": "y"},
                )
            )
            with unittest.mock.patch(
                "dashboards.parse_layout_node",
                return_value=dashboard_dsl.WidgetNode(_ExplodingWidget()),
            ):
                self.assertTrue(reg.render("exploding", draw_r, self._make_ctx()))

            # render_dashboard_image with view="auto", explicit observations, unknown view, and file output
            img_auto, res_auto, _ = render_dashboard.render_dashboard_image(
                view="auto",
                is_mock=True,
                available_views=["transit_bus", "transit_rail"],
            )
            self.assertEqual(img_auto.size[0], 800)
            self.assertIn(res_auto, dashboards.REGISTRY.list_ids())

            img_obs, res_obs, _ = render_dashboard.render_dashboard_image(
                view="weather",
                observations={
                    "weather": observations.Observation(
                        data=build_mock_weather(site_config.default_site_config()),
                        status=observations.STATUS_OK,
                    )
                },
                is_mock=True,
            )
            self.assertEqual(res_obs, "weather")
            self.assertEqual(img_obs.size[0], 800)

            with open(os.path.join(td, "readme.txt"), "w", encoding="utf-8") as f:
                f.write("ignore me")
            reg.reload_custom_dashboards()
            dashboards.DashboardRegistry(
                dashboards_dir=os.path.join(td, "nonexistent_dir")
            ).reload_custom_dashboards()

            out_png = os.path.join(td, "out.png")
            render_dashboard.render_dashboard(
                view="transit_rail", output_path=out_png, is_mock=True
            )
            self.assertTrue(os.path.exists(out_png))
            self.assertEqual(
                render_dashboard.resolve_view("auto", hour=8),
                "micromobility",
            )
            self.assertEqual(
                render_dashboard.resolve_view("auto", hour=15),
                "transit_bus",
            )
            self.assertEqual(
                render_dashboard.resolve_view("auto", hour=23),
                "weather",
            )
            self.assertEqual(
                render_dashboard.resolve_view("weather", hour=8),
                "weather",
            )
            self.assertEqual(
                render_dashboard.resolve_view("unknown_xyz", hour=15),
                "transit_bus",
            )
            # Empty registry triggers the 404 Unknown Dashboard fallback notice cleanly
            empty_reg = dashboards.DashboardRegistry(dashboards_dir=td)
            empty_reg._dashboards.clear()
            img_missing, _, _ = render_dashboard.render_dashboard_image(
                view="transit_bus", registry=empty_reg, is_mock=True
            )
            self.assertEqual(img_missing.size[0], 800)

    def test_dashboards_readonly_primary_and_cache_fallback(self):
        import errno as _errno
        from unittest.mock import patch

        import paths as _paths

        with tempfile.TemporaryDirectory() as td:
            ro_cfg = os.path.join(td, "config")
            ro_dash = os.path.join(ro_cfg, "dashboards")
            cache_dir = os.path.join(td, "cache")
            os.makedirs(ro_dash, exist_ok=True)
            os.makedirs(cache_dir, exist_ok=True)

            # Pre-seed a read-only custom dashboard on the host config dir
            host_spec = {
                "id": "host_custom",
                "title": "Host Custom",
                "layout": {"type": "text_notice", "title": "Hi", "body": "Host"},
            }
            with open(
                os.path.join(ro_dash, "host_custom.json"), "w", encoding="utf-8"
            ) as f:
                json.dump(host_spec, f)

            with patch.dict(
                os.environ,
                {"CONFIG_DIR": ro_cfg, "CACHE_DIR": cache_dir, "DASHBOARDS_DIR": ""},
            ):
                # resolve_dashboards_dir must return existing ro_dash even when W_OK is False
                with patch("os.access", return_value=False):
                    self.assertEqual(_paths.resolve_dashboards_dir(), ro_dash)

                reg = dashboards.DashboardRegistry()
                self.assertIsNotNone(reg.get("host_custom"))

                # Simulate PermissionError when writing to ro_dash -> falls back to cache/dashboards
                real_open = open

                def _fail_ro_open(path, *args, **kwargs):
                    mode = args[0] if args else kwargs.get("mode", "r")
                    if "w" in str(mode) and str(path).startswith(ro_dash):
                        raise PermissionError(_errno.EACCES, "read-only", path)
                    return real_open(path, *args, **kwargs)

                ui_spec = {
                    "id": "ui_saved",
                    "title": "UI Saved",
                    "layout": {"type": "text_notice", "title": "UI", "body": "Saved"},
                }
                with patch("builtins.open", side_effect=_fail_ro_open):
                    saved = reg.save_custom_dashboard(ui_spec)
                self.assertTrue(
                    saved.file_path is not None
                    and saved.file_path.startswith(
                        os.path.join(cache_dir, "dashboards")
                    )
                )

                # Fresh registry loads BOTH host_custom (from config) and ui_saved (from cache)
                reg2 = dashboards.DashboardRegistry()
                self.assertIsNotNone(reg2.get("host_custom"))
                self.assertIsNotNone(reg2.get("ui_saved"))

    def test_pr2_rendering_cache_scribe_logsafe_and_dashboard_validation(self):
        from zoneinfo import ZoneInfo

        import logsafe

        # 1. logsafe.redact covers query params, dict/JSON keys, Bearer, Basic auth, and URL userinfo
        s = logsafe.redact(
            "https://alice:pw123@api.example/x?api_key=k1&password=p2 "
            "{'UserToken': 'tok3', \"secret\": \"s4\"} Bearer btok5 Authorization: Basic dXNlcjpwYXNz"
        )
        for leaked in ("pw123", "k1", "p2", "tok3", "s4", "btok5", "dXNlcjpwYXNz"):
            self.assertNotIn(leaked, s)

        # 2. Observation.to_dict handles non-dataclass objects cleanly
        class _CustomObj:
            def __str__(self):
                return "custom-val"

        self.assertEqual(
            observations.Observation(data=_CustomObj()).to_dict()["data"], "custom-val"
        )

        # 3. Canvas: Kindle Scribe panel, ellipsize max_width<=0, ScaledDraw._outline(0), format_hero_eta tz
        self.assertEqual(kindle_image.sanitize_kindle_panel(2480, 1860), (2480, 1860))
        img = Image.new("RGB", (800, 480), "white")
        sd = canvas.ScaledDraw(ImageDraw.Draw(img), 2.0)
        self.assertEqual(sd._outline(0), 0)
        self.assertEqual(
            canvas.ellipsize_to_width(sd, "hello", canvas.get_font(12), 0), ""
        )
        dep_far = observations.Departure(
            route="S1",
            headsign="Zurich",
            stop_id="1",
            eta_text="",
            minutes=120,
            epoch=datetime(2026, 6, 15, 10, 0, tzinfo=ZoneInfo("UTC")).timestamp(),
        )
        clock_d, clock_u = canvas.format_hero_eta(dep_far, tz=ZoneInfo("Europe/Zurich"))
        self.assertEqual((clock_d, clock_u), ("12:00", "PM"))

        # 4. Layout & widget edge cases: inverted rects, 12-dock stale tiny rect, bar max_stations, border=False metric
        ctx = self._make_ctx(
            obs={
                "many_docks": observations.Observation(
                    data=observations.MicromobilitySnapshot(
                        network="TestBike",
                        stations=tuple(
                            observations.MicromobilityStation(
                                id=f"s{i}",
                                name=f"Station {i}",
                                walk_min=i + 1,
                                ebikes=2,
                                classic_bikes=3,
                                docks=5,
                            )
                            for i in range(12)
                        ),
                    ),
                    status=observations.STATUS_STALE,
                    as_of=1700000000.0,
                ),
                "wide_bus": observations.Observation(
                    data=observations.TransitSnapshot(
                        agency="Bus",
                        mode="bus",
                        stops=(
                            observations.TransitStopSchedule(
                                stop=observations.TransitStop(
                                    id="1", name="Stop 1", walk_min=3
                                ),
                                departures=(dep_far,),
                            ),
                        ),
                    ),
                    status=observations.STATUS_OK,
                ),
            }
        )
        # Tiny rect with 12 docks + stale banner must not raise ValueError
        dashboard_dsl.MicromobilityWidget(feed="many_docks", style="hero").render(
            sd, dashboard_dsl.Rect(0, 0, 300, 120), ctx
        )
        dashboard_dsl.MicromobilityWidget(
            feed="many_docks", style="bar", max_stations=2
        ).render(sd, dashboard_dsl.Rect(0, 0, 600, 68), ctx)
        # Wide clock hero on narrow card shrinks font cleanly
        dashboard_dsl.TransitDeparturesWidget(feed="wide_bus", style="hero").render(
            sd, dashboard_dsl.Rect(0, 0, 260, 220), ctx
        )
        # Borderless MetricCardWidget + VStack/HStack with 0-height child
        dashboard_dsl.VStack(
            children=[
                dashboard_dsl.WidgetNode(
                    dashboard_dsl.MetricCardWidget(
                        title="CPU", value="999999999999", unit="%", border=False
                    ),
                    fixed_height=90,
                ),
                dashboard_dsl.HStack(
                    children=[
                        dashboard_dsl.WidgetNode(
                            dashboard_dsl.TextNoticeWidget(title="A", body="B"),
                            fixed_width=0,
                        )
                    ],
                    fixed_height=0,
                ),
            ]
        ).layout_and_render(sd, dashboard_dsl.Rect(0, 0, 140, 100), ctx)

        # 5. DashboardRegistry.get picks up new files and removes deleted ones; strict validation
        with tempfile.TemporaryDirectory() as td:
            reg = dashboards.DashboardRegistry(dashboards_dir=td)
            new_path = os.path.join(td, "dropped.json")
            with open(new_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "version": 2,
                        "id": "dropped",
                        "title": "Dropped Live",
                        "layout": {"type": "text_notice", "title": "T", "body": "B"},
                    },
                    f,
                )
            self.assertIsNotNone(reg.get("dropped"))
            os.remove(new_path)
            self.assertIsNone(reg.get("dropped"))

            # Reject bad version, bad widget types, and deep nesting
            with self.assertRaises(dashboards.DashboardError):
                dashboards.validate_dashboard_spec(
                    {
                        "version": 99,
                        "id": "badv",
                        "title": "Bad",
                        "layout": {"type": "text_notice", "title": "T", "body": "B"},
                    }
                )
            with self.assertRaises(dashboards.DashboardError):
                dashboards.parse_layout_node(
                    {"type": "metric_card", "width": "not-an-int"}
                )
            nested: dict = {"type": "text_notice", "title": "T", "body": "B"}
            for _ in range(20):
                nested = {"type": "box", "child": nested}
            with self.assertRaises(dashboards.DashboardError):
                dashboards.parse_layout_node(nested)

            # delete_custom_dashboard removes custom files and restores built-in overrides
            reg.save_custom_dashboard(
                {
                    "version": 2,
                    "id": "temp_board",
                    "title": "Temp Board",
                    "layout": {"type": "text_notice", "title": "T", "body": "B"},
                }
            )
            self.assertIsNotNone(reg.get("temp_board"))
            reg.delete_custom_dashboard("temp_board")
            self.assertIsNone(reg.get("temp_board"))
            with self.assertRaises(dashboards.DashboardError):
                reg.delete_custom_dashboard("transit_bus")
            with self.assertRaises(dashboards.DashboardError):
                reg.delete_custom_dashboard("bad id!")
            # Overriding a built-in and deleting the override restores the built-in spec
            reg.save_custom_dashboard(
                {
                    "version": 2,
                    "id": "weather",
                    "title": "Custom Weather Override",
                    "layout": {"type": "text_notice", "title": "W", "body": "Custom"},
                }
            )
            self.assertEqual(reg.get("weather").title, "Custom Weather Override")
            reg.delete_custom_dashboard("weather")
            self.assertTrue(reg.get("weather").is_builtin)

        # 6. Per-request battery/charging overlay on system feed observation
        with tempfile.TemporaryDirectory() as td:
            reg = dashboards.DashboardRegistry(dashboards_dir=td)
            reg.save_custom_dashboard(
                {
                    "version": 2,
                    "id": "sys_batt",
                    "title": "Sys Batt",
                    "layout": {
                        "type": "metric_card",
                        "title": "BATT",
                        "feed": "system",
                        "path": "batt_level",
                        "unit": "%",
                    },
                }
            )
            _, _, obs_map = render_dashboard.render_dashboard_image(
                view="sys_batt",
                registry=reg,
                batt_level=64,
                is_charging=True,
                is_mock=False,
            )
            self.assertEqual(obs_map["system"].data["batt_level"], 64)
            self.assertTrue(obs_map["system"].data["is_charging"])


if __name__ == "__main__":
    unittest.main()
