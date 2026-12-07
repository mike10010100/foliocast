"""Unit tests for observations.py and all FolioCast v2 feed providers."""

import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
import zipfile
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import observations
import providers
import site_config
from google.transit import gtfs_realtime_pb2
from providers.citibike_nyc import CitiBikeNYCProvider, clean_nyc_station_name
from providers.gbfs_generic import (
    GenericGBFSProvider,
    compact_gbfs_station,
    extract_gbfs_stations,
    select_closest_gbfs_stations,
    sort_stations_by_ebike_priority,
)
from providers.gtfs_generic import (
    GenericGTFSProvider,
    estimate_departure_epoch,
    format_clock,
    format_eta,
    hms_to_secs,
)
from providers.http_json import (
    HttpJsonFeedProvider,
    StaticFeedProvider,
    SystemFeedProvider,
    resolve_field_path,
)
from providers.njt_bus import NJTransitBusProvider, select_hoboken_126_stops
from providers.njt_rail import (
    NJTransitRailProvider,
    _normalize_rail_item,
    select_nearest_rail_station,
)
from providers.path_rail import (
    PATHRailProvider,
    _normalize_path_message,
    select_nearest_path_station,
)
from providers.weather_openmeteo import (
    OpenMeteoWeatherProvider,
    build_mock_weather,
    interpret_wmo_code,
)

NY_TZ = ZoneInfo("America/New_York")


class _FakeURLResp:
    def __init__(self, payload: object) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self, n: int = -1) -> bytes:
        return self._raw if n < 0 else self._raw[:n]

    def __enter__(self) -> "_FakeURLResp":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _make_sample_gtfs_zip(*, use_calendar_dates_only: bool = False) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "routes.txt",
            "route_id,route_short_name,route_long_name\nR1,126,Hoboken - NYC\n",
        )
        zf.writestr(
            "trips.txt",
            "route_id,service_id,trip_id,trip_headsign\nR1,SVC1,T1,Port Authority\nR1,SVC1,T2,Midtown Express\n",
        )
        zf.writestr(
            "stops.txt",
            "stop_id,stop_code,stop_name,stop_lat,stop_lon\nS1,1001,Willow Ave & 11th St,40.7501,-74.0321\n",
        )
        zf.writestr(
            "stop_times.txt",
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            "T1,08:05:00,08:05:00,S1,1\n"
            "T2,08:15:00,08:15:00,S1,1\n",
        )
        if use_calendar_dates_only:
            zf.writestr(
                "calendar_dates.txt",
                "service_id,date,exception_type\nSVC1,20261012,1\n",
            )
        else:
            zf.writestr(
                "calendar.txt",
                "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                "SVC1,1,1,1,1,1,1,1,20260101,20261231\n",
            )
            zf.writestr(
                "calendar_dates.txt",
                "service_id,date,exception_type\nSVC1,20261013,2\n",
            )
    return buf.getvalue()


def _make_rt_trip_updates_bytes(trip_id: str, stop_id: str, delay_sec: int) -> bytes:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    ent = feed.entity.add()
    ent.id = "e1"
    ent.trip_update.trip.trip_id = trip_id
    stu = ent.trip_update.stop_time_update.add()
    stu.stop_id = stop_id
    stu.departure.delay = delay_sec
    return feed.SerializeToString()


def _make_rt_vehicle_positions_bytes(trip_id: str, occupancy_status: int) -> bytes:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    ent = feed.entity.add()
    ent.id = "v1"
    ent.vehicle.trip.trip_id = trip_id
    ent.vehicle.occupancy_status = occupancy_status
    return feed.SerializeToString()


class TestObservationsAndProviderBase(unittest.TestCase):
    def test_observations_to_dict_and_statuses(self):
        dep = observations.Departure(
            route="126",
            headsign="Port Authority",
            stop_id="S1",
            eta_text="5 MIN",
            minutes=5,
            epoch=1700000300.0,
            track="3",
            train_id="1152",
            status_text="On Time",
            occupancy="MANY_SEATS_AVAILABLE",
            is_live=True,
            mode="bus",
        )
        stop = observations.TransitStop(
            id="S1",
            name="Willow & 11th",
            walk_min=3,
            direction="NYC",
            lat=40.75,
            lon=-74.03,
        )
        sched = observations.TransitStopSchedule(stop=stop, departures=[dep])
        snap = observations.TransitSnapshot(
            agency="NJT",
            mode="bus",
            title="Route 126",
            subtitle="Hoboken",
            stops=[sched],
        )
        obs = observations.Observation(
            data=snap,
            status=observations.STATUS_OK,
            as_of=1700000000.0,
            source="gtfs-rt",
            is_live=True,
        )
        self.assertEqual(obs.status, observations.STATUS_OK)
        d = obs.to_dict()
        self.assertEqual(d["status"], "ok")
        self.assertEqual(d["data"]["stops"][0]["departures"][0]["route"], "126")
        self.assertEqual(d["data"]["stops"][0]["departures"][0]["track"], "3")

        stale_obs = observations.Observation(
            data=snap,
            status=observations.STATUS_STALE,
            as_of=1700000000.0,
            source="cache",
        )
        self.assertEqual(stale_obs.status, observations.STATUS_STALE)

        err_obs = observations.Observation(
            data=None, status=observations.STATUS_ERROR, error="down"
        )
        self.assertEqual(err_obs.status, observations.STATUS_ERROR)
        self.assertIsNone(err_obs.to_dict()["data"])

        ms = observations.MicromobilitySnapshot(
            network="Citi Bike",
            stations=[
                observations.MicromobilityStation(
                    id="st1",
                    name="11th & Willow",
                    full_name="11th & Willow",
                    ebikes=4,
                    classic_bikes=3,
                    total_bikes=7,
                    docks=8,
                    walk_min=2,
                    distance_m=160,
                    is_returning=True,
                )
            ],
        )
        self.assertEqual(ms.to_dict()["stations"][0]["ebikes"], 4)

        w_imp = build_mock_weather(site_config.default_site_config())
        self.assertEqual(w_imp.temp_unit, "°F")
        self.assertEqual(w_imp.speed_unit, "mph")
        self.assertEqual(w_imp.to_dict()["temp_unit"], "°F")

        zu = site_config.parse_site_config(
            {
                "version": 2,
                "name": "Zürich HB",
                "city": "Zürich",
                "state": "",
                "country": "CH",
                "latitude": 47.37,
                "longitude": 8.54,
                "timezone": "Europe/Zurich",
                "units": "metric",
            }
        )
        w_met = build_mock_weather(zu)
        self.assertEqual(w_met.temp_unit, "°C")
        self.assertEqual(w_met.speed_unit, "km/h")

    def test_provider_env_and_url_helpers(self):
        with tempfile.TemporaryDirectory() as td:
            env_path = os.path.join(td, ".env")
            with open(env_path, "w", encoding="utf-8") as f:
                f.write('# comment\nBADLINE\nTEST_FC_KEY="hello"\nTEST_FC_KEY2=world\n')
            with patch.dict("os.environ", {}, clear=False):
                os.environ.pop("TEST_FC_KEY", None)
                os.environ.pop("TEST_FC_KEY2", None)
                providers.load_env_file(env_path)
                providers.load_env_file(os.path.join(td, "missing.env"))
                self.assertEqual(os.environ.get("TEST_FC_KEY"), "hello")
                self.assertEqual(os.environ.get("TEST_FC_KEY2"), "world")
                self.assertEqual(
                    providers.resolve_env_string("Bearer ${TEST_FC_KEY}"),
                    "Bearer hello",
                )
                self.assertEqual(
                    providers.resolve_env_headers(
                        {"Authorization": "Bearer ${TEST_FC_KEY}"}
                    ),
                    {"Authorization": "Bearer hello"},
                )
                self.assertEqual(providers.resolve_env_headers({}), {})
                os.environ.pop("TEST_FC_KEY", None)
                os.environ.pop("TEST_FC_KEY2", None)

        self.assertTrue(providers.is_valid_http_url("https://api.example.com/feed"))
        self.assertTrue(providers.is_valid_http_url("http://192.168.1.5:8123/api"))
        self.assertFalse(providers.is_valid_http_url("file:///etc/passwd"))
        self.assertFalse(providers.is_valid_http_url("ftp://example.com"))
        self.assertFalse(providers.is_valid_http_url(""))


class TestGenericGTFSProvider(unittest.TestCase):
    def setUp(self):
        self.site = site_config.default_site_config()
        self._td = tempfile.TemporaryDirectory()

    def tearDown(self):
        self._td.cleanup()

    def test_time_helpers(self):
        self.assertEqual(hms_to_secs("08:05:30"), 8 * 3600 + 5 * 60 + 30)
        self.assertEqual(hms_to_secs("25:10:00"), 25 * 3600 + 10 * 60)
        self.assertEqual(hms_to_secs("bad"), -1)
        dt = datetime(2026, 10, 12, 8, 0, tzinfo=NY_TZ)
        self.assertIn("AM", format_clock(dt.timestamp(), NY_TZ))
        self.assertEqual(
            format_eta(dt.timestamp() + 30, dt.timestamp(), True, NY_TZ)[0], 0
        )
        self.assertEqual(
            format_eta(dt.timestamp() + 300, dt.timestamp(), True, NY_TZ)[0], 5
        )
        self.assertIn(
            "○", format_eta(dt.timestamp() + 300, dt.timestamp(), False, NY_TZ)[1]
        )
        self.assertIn(
            "AM", format_eta(dt.timestamp() + 5000, dt.timestamp(), True, NY_TZ)[1]
        )
        self.assertGreater(
            estimate_departure_epoch("5 MIN", "", dt.timestamp()), dt.timestamp()
        )
        self.assertGreaterEqual(
            estimate_departure_epoch("APPROACHING", "", dt.timestamp()), dt.timestamp()
        )
        self.assertGreater(
            estimate_departure_epoch("", "08:30 AM", dt.timestamp(), tz=NY_TZ),
            dt.timestamp(),
        )
        self.assertIsNone(estimate_departure_epoch("", "", dt.timestamp(), tz=NY_TZ))
        self.assertIsNotNone(
            estimate_departure_epoch("DUE", "", dt.timestamp(), tz=NY_TZ)
        )
        self.assertIsNotNone(
            estimate_departure_epoch(
                "2026-10-12 08:30:00", "", dt.timestamp(), tz=NY_TZ
            )
        )
        # Regression: timestamps with seconds + AM/PM (e.g. NJT RAILDATA after midnight)
        dt_mid = datetime(2026, 12, 4, 0, 32, tzinfo=NY_TZ)
        ep_am = estimate_departure_epoch(
            "", "04-Dec-2026 12:39:00 AM", dt_mid.timestamp(), tz=NY_TZ
        )
        self.assertIsNotNone(ep_am)
        assert ep_am is not None
        self.assertEqual(round((ep_am - dt_mid.timestamp()) / 60), 7)

        dt_noon = datetime(2026, 12, 4, 12, 0, tzinfo=NY_TZ)
        ep_pm = estimate_departure_epoch(
            "", "04-Dec-2026 12:15:00 PM", dt_noon.timestamp(), tz=NY_TZ
        )
        self.assertIsNotNone(ep_pm)
        assert ep_pm is not None
        self.assertEqual(round((ep_pm - dt_noon.timestamp()) / 60), 15)

    def test_static_index_rt_protobuf_delay_before_lookback_and_errors(self):
        zip_bytes = _make_sample_gtfs_zip(use_calendar_dates_only=False)
        tu_bytes = _make_rt_trip_updates_bytes("T1", "S1", 360)  # +6 min delay -> 08:11
        vp_bytes = _make_rt_vehicle_positions_bytes("T1", 2)  # MANY_SEATS_AVAILABLE

        prov = GenericGTFSProvider(
            feed_id="gtfs_test",
            agency="MBTA",
            mode="bus",
            static_url="https://example.com/gtfs.zip",
            trip_updates_url="https://example.com/tu.pb",
            vehicle_positions_url="https://example.com/vp.pb",
            routes=["126"],
            stops=[{"id": "S1"}],
            cache_dir=self._td.name,
            tz=NY_TZ,
        )

        idx = prov.build_index(zip_bytes, ["S1"])
        self.assertIn("S1", idx["stops"])
        self.assertIn("S1", idx["stop_meta"])
        self.assertIn(
            "SVC1",
            prov.active_services(
                idx, datetime(2026, 10, 12, 8, 0, tzinfo=NY_TZ).date()
            ),
        )
        self.assertNotIn(
            "SVC1",
            prov.active_services(
                idx, datetime(2026, 10, 13, 8, 0, tzinfo=NY_TZ).date()
            ),
        )

        idx2 = prov.build_index(
            _make_sample_gtfs_zip(use_calendar_dates_only=True), ["S1"]
        )
        self.assertIn(
            "SVC1",
            prov.active_services(
                idx2, datetime(2026, 10, 12, 8, 0, tzinfo=NY_TZ).date()
            ),
        )
        self.assertNotIn(
            "SVC1",
            prov.active_services(
                idx2, datetime(2026, 10, 14, 8, 0, tzinfo=NY_TZ).date()
            ),
        )

        now = datetime(2026, 10, 12, 8, 0, tzinfo=NY_TZ)
        mock_obs = prov.fetch(self.site, is_mock=True, now=now)
        self.assertEqual(mock_obs.status, observations.STATUS_OK)
        self.assertTrue(mock_obs.data.stops[0].departures)

        now_late = datetime(2026, 10, 12, 8, 8, tzinfo=NY_TZ)

        def fake_get(url, **kwargs):
            r = MagicMock()
            r.raise_for_status.return_value = None
            if "gtfs.zip" in url:
                r.content = zip_bytes
            elif "tu.pb" in url:
                r.content = tu_bytes
            else:
                r.content = vp_bytes
            return r

        with (
            patch.object(prov.session, "get", side_effect=fake_get),
            patch.object(prov._static_session, "get", side_effect=fake_get),
        ):
            prov.rebuild_index(["S1"])
            obs = prov.fetch(
                self.site, is_mock=False, allow_realtime=True, now=now_late
            )
        self.assertEqual(obs.status, observations.STATUS_OK)
        deps = obs.data.stops[0].departures
        self.assertTrue(any(d.is_live and d.minutes == 3 for d in deps))
        self.assertEqual(obs.data.stops[0].stop.name, "Willow Ave & 11th St")

        # Cached disk index reused + ensure_index(wait=True) + RT failure resilience
        prov.invalidate()
        with patch.object(
            prov, "_download_static_zip", side_effect=RuntimeError("net down")
        ):
            self.assertIsNotNone(prov.ensure_index(["S1"], wait=True))
            obs2 = prov.fetch(self.site, is_mock=False, allow_realtime=False, now=now)
            self.assertEqual(obs2.status, observations.STATUS_OK)
            prov.warm_up(self.site)
        with patch.object(prov.session, "get", side_effect=RuntimeError("rt fail")):
            prov._realtime_at = 0.0
            obs_rt_fail = prov.fetch(
                self.site, is_mock=False, allow_realtime=True, now=now
            )
            self.assertEqual(obs_rt_fail.status, observations.STATUS_OK)

        prov_auto = GenericGTFSProvider(
            feed_id="gtfs_auto",
            agency="MBTA",
            static_url="https://example.com/gtfs.zip",
            routes=["126"],
            stops=[{"id": "S1", "lat": 40.7501, "lon": -74.0321}],
            cache_dir=os.path.join(self._td.name, "auto"),
            tz=NY_TZ,
        )
        with patch.object(prov_auto, "_download_static_zip", return_value=zip_bytes):
            prov_auto.rebuild_index(["S1"])
            obs_auto = prov_auto.fetch(
                self.site, is_mock=False, allow_realtime=False, now=now
            )
        self.assertEqual(obs_auto.status, observations.STATUS_OK)

        # Additional RT TripUpdate arrival-time branch + bad-zip guard
        feed_arr = gtfs_realtime_pb2.FeedMessage()
        feed_arr.header.gtfs_realtime_version = "2.0"
        ent_a = feed_arr.entity.add()
        ent_a.id = "e2"
        ent_a.trip_update.trip.trip_id = "T2"
        stu_a = ent_a.trip_update.stop_time_update.add()
        stu_a.stop_id = "S1"
        stu_a.arrival.time = int(now_late.timestamp() + 420)
        with patch.object(
            prov,
            "_download_rt_bytes",
            side_effect=[feed_arr.SerializeToString(), b"not-protobuf"],
        ):
            prov.invalidate()
            rt_map, occ_map = prov._fetch_realtime(["S1"], {"T2"})
            self.assertIn("T2", rt_map)
            self.assertIn("S1", rt_map["T2"])
            self.assertEqual(occ_map, {})
        # Off-hours fetch (03:00 AM) returns STATUS_EMPTY cleanly
        obs_night = prov.fetch(
            self.site,
            is_mock=False,
            allow_realtime=False,
            now=datetime(2026, 10, 12, 3, 0, tzinfo=NY_TZ),
        )
        self.assertEqual(obs_night.status, observations.STATUS_EMPTY)
        # Corrupt cached index on disk is ignored safely
        with open(prov._index_path, "w", encoding="utf-8") as f:
            f.write("{corrupt")
        self.assertIsNone(prov._load_cached_index(["S1"]))
        prov_bad_url = GenericGTFSProvider(
            feed_id="bad_u", agency="X", static_url="file:///bad"
        )
        with self.assertRaises(ValueError):
            prov_bad_url._download_static_zip()

        prov_err = GenericGTFSProvider(
            feed_id="gtfs_err",
            agency="MBTA",
            static_url="https://example.com/fail.zip",
            stops=[{"id": "S1"}],
            cache_dir=os.path.join(self._td.name, "empty"),
            tz=NY_TZ,
        )
        with patch.object(
            prov_err, "_download_static_zip", side_effect=RuntimeError("boom")
        ):
            err_obs = prov_err.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(err_obs.status, observations.STATUS_ERROR)
        self.assertIsNone(err_obs.data)

    def test_rt_only_multi_feed_parent_station_and_env_url(self):
        now = datetime(2026, 12, 4, 8, 0, tzinfo=NY_TZ)
        now_ts = int(now.timestamp())

        # 1. Parent station resolution in build_index + unscheduled RT trip merge
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("routes.txt", "route_id,route_short_name\nRed,Red\n")
            zf.writestr(
                "trips.txt",
                "route_id,service_id,trip_id,trip_headsign\nRed,SVC,T_STAT,Alewife\n",
            )
            zf.writestr(
                "stops.txt",
                "stop_id,stop_name,parent_station,stop_lat,stop_lon\n"
                "place-sstat,South Station,,42.3519,-71.0552\n"
                "70080,South Station Platform,place-sstat,42.3519,-71.0552\n",
            )
            zf.writestr(
                "stop_times.txt",
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "T_STAT,08:10:00,08:10:00,70080,1\n",
            )
            zf.writestr(
                "calendar.txt",
                "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                "SVC,1,1,1,1,1,1,1,20260101,20261231\n",
            )
        parent_zip = buf.getvalue()

        # RT feed with dynamic/unscheduled trip_id not in trips.txt
        feed_dyn = gtfs_realtime_pb2.FeedMessage()
        feed_dyn.header.gtfs_realtime_version = "2.0"
        ent = feed_dyn.entity.add()
        ent.id = "dyn1"
        ent.trip_update.trip.trip_id = "DYN_99"
        ent.trip_update.trip.route_id = "Red"
        stu = ent.trip_update.stop_time_update.add()
        stu.stop_id = "70080"
        stu.departure.time = now_ts + 300
        # Canceled trip + skipped stop must be ignored
        ent_c = feed_dyn.entity.add()
        ent_c.id = "canc"
        ent_c.trip_update.trip.trip_id = "CANC_1"
        ent_c.trip_update.trip.route_id = "Red"
        ent_c.trip_update.trip.schedule_relationship = 3
        ent_sk = feed_dyn.entity.add()
        ent_sk.id = "skip"
        ent_sk.trip_update.trip.trip_id = "SKIP_1"
        ent_sk.trip_update.trip.route_id = "Red"
        stu_sk = ent_sk.trip_update.stop_time_update.add()
        stu_sk.stop_id = "70080"
        stu_sk.schedule_relationship = 1
        stu_sk.departure.time = now_ts + 120

        prov_parent = GenericGTFSProvider(
            feed_id="mbta_parent",
            agency="MBTA",
            mode="subway",
            static_url="https://example.com/mbta.zip",
            trip_updates_url="https://example.com/rt.pb",
            routes=["Red"],
            stops=[
                {"id": "place-sstat", "name": "South Station", "direction": "Alewife"}
            ],
            cache_dir=os.path.join(self._td.name, "parent"),
            tz=NY_TZ,
        )
        with (
            patch.object(prov_parent, "_download_static_zip", return_value=parent_zip),
            patch.object(
                prov_parent,
                "_download_rt_bytes",
                return_value=feed_dyn.SerializeToString(),
            ),
        ):
            prov_parent.rebuild_index(["place-sstat"])
            obs_p = prov_parent.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs_p.status, observations.STATUS_OK)
        deps_p = obs_p.data.stops[0].departures
        self.assertEqual(len(deps_p), 2)
        self.assertTrue(deps_p[0].is_live and deps_p[0].minutes == 5)
        self.assertFalse(deps_p[1].is_live)

        # 2. RT-only multi-feed MTA Subway style (no static_url, multiple trip_updates_urls, multi-platform ids, headsigns)
        feed_ace = gtfs_realtime_pb2.FeedMessage()
        feed_ace.header.gtfs_realtime_version = "2.0"
        e_a = feed_ace.entity.add()
        e_a.id = "ea1"
        e_a.trip_update.trip.trip_id = "0800_A..N"
        e_a.trip_update.trip.route_id = "A"
        s1 = e_a.trip_update.stop_time_update.add()
        s1.stop_id = "A31N"
        s1.arrival.time = now_ts + 240
        s2 = e_a.trip_update.stop_time_update.add()
        s2.stop_id = "A02N"
        s2.arrival.time = now_ts + 1800

        feed_irt = gtfs_realtime_pb2.FeedMessage()
        feed_irt.header.gtfs_realtime_version = "2.0"
        e_1 = feed_irt.entity.add()
        e_1.id = "e1"
        e_1.trip_update.trip.trip_id = "0801_1..N"
        e_1.trip_update.trip.route_id = "1"
        st1 = e_1.trip_update.stop_time_update.add()
        st1.stop_id = "132N"
        st1.departure.time = now_ts + 420
        st2 = e_1.trip_update.stop_time_update.add()
        st2.stop_id = "101N"
        st2.departure.time = now_ts + 2400

        prov_mta = GenericGTFSProvider(
            feed_id="mta_rt",
            agency="MTA Subway",
            mode="subway",
            trip_updates_urls=[
                "https://mta.example/ace?key=${TEST_MTA_KEY}",
                "https://mta.example/irt?key=${TEST_MTA_KEY}",
            ],
            routes=["A", "1"],
            stops=[
                {
                    "id": "A31N",
                    "ids": ["A31N", "132N"],
                    "name": "14th St • Uptown",
                    "direction": "Uptown",
                    "walk_min": 3,
                }
            ],
            headsigns={"A02N": "Inwood - 207 St", "101N": "Van Cortlandt Pk"},
            cache_dir=os.path.join(self._td.name, "mta"),
            tz=NY_TZ,
        )
        seen_urls: list[str] = []

        def fake_get(url, **kwargs):
            seen_urls.append(url)
            r = MagicMock()
            r.raise_for_status.return_value = None
            r.content = (
                feed_ace.SerializeToString()
                if "/ace" in url
                else feed_irt.SerializeToString()
            )
            return r

        with (
            patch.dict("os.environ", {"TEST_MTA_KEY": "secret-k"}, clear=False),
            patch.object(prov_mta.session, "get", side_effect=fake_get),
        ):
            obs_mta = prov_mta.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs_mta.status, observations.STATUS_OK)
        self.assertTrue(obs_mta.is_live)
        self.assertTrue(all("secret-k" in u for u in seen_urls))
        deps_mta = obs_mta.data.stops[0].departures
        self.assertEqual(
            [(d.route, d.headsign) for d in deps_mta],
            [
                ("A", "Inwood - 207 St"),
                ("1", "Van Cortlandt Pk"),
            ],
        )

        # Transient RT failure serves previous RT snapshot as STATUS_STALE
        prov_mta._realtime_at = time.time() - 60
        prov_mta._rt_last_fail = 0.0
        with patch.object(prov_mta.session, "get", side_effect=RuntimeError("rt down")):
            obs_stale = prov_mta.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs_stale.status, observations.STATUS_STALE)

        # Expired RT cache (> RT_STALE_MAX_AGE) drops stale ghost predictions -> STATUS_ERROR
        prov_mta._realtime_at = time.time() - 900
        prov_mta._rt_last_fail = 0.0
        with patch.object(prov_mta.session, "get", side_effect=RuntimeError("rt down")):
            obs_expired = prov_mta.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs_expired.status, observations.STATUS_ERROR)

        # Cold RT failure returns STATUS_ERROR; unconfigured feed returns STATUS_ERROR
        prov_cold = GenericGTFSProvider(
            feed_id="mta_cold",
            agency="MTA",
            mode="subway",
            trip_updates_url="https://mta.example/fail",
            stops=[{"id": "A31N"}],
        )
        with patch.object(prov_cold.session, "get", side_effect=RuntimeError("down")):
            self.assertEqual(
                prov_cold.fetch(self.site, is_mock=False, now=now).status,
                observations.STATUS_ERROR,
            )
        prov_empty_cfg = GenericGTFSProvider(
            feed_id="empty_gtfs", agency="X", stops=[{"id": "S1"}]
        )
        self.assertEqual(
            prov_empty_cfg.fetch(self.site, is_mock=False, now=now).status,
            observations.STATUS_ERROR,
        )


class TestGenericGBFSAndCitiBike(unittest.TestCase):
    def setUp(self):
        self.site = site_config.default_site_config()
        self._td = tempfile.TemporaryDirectory()

    def tearDown(self):
        self._td.cleanup()

    def test_nyc_name_cleaner_sorting_and_v3(self):
        self.assertEqual(
            clean_nyc_station_name("11 St & Washington St"), "Washington & 11th"
        )
        self.assertEqual(clean_nyc_station_name("Clinton St & 7 St"), "Clinton & 7th")
        self.assertEqual(
            clean_nyc_station_name("Hoboken Terminal - River St"), "Hoboken Terminal"
        )
        self.assertEqual(clean_nyc_station_name("1 St & 2 St"), "1st & 2nd")
        self.assertEqual(clean_nyc_station_name("3 St & 13 St"), "3rd & 13th")

        s1 = observations.MicromobilityStation(
            id="1",
            name="A",
            full_name="A",
            ebikes=0,
            classic_bikes=5,
            total_bikes=5,
            docks=5,
            walk_min=1,
        )
        s2 = observations.MicromobilityStation(
            id="2",
            name="B",
            full_name="B",
            ebikes=3,
            classic_bikes=1,
            total_bikes=4,
            docks=5,
            walk_min=3,
        )
        s3 = observations.MicromobilityStation(
            id="3",
            name="C",
            full_name="C",
            ebikes=0,
            classic_bikes=0,
            total_bikes=0,
            docks=5,
            walk_min=2,
        )
        ordered = sort_stations_by_ebike_priority([s3, s1, s2])
        self.assertEqual([s.id for s in ordered], ["2", "1", "3"])

        v3_raw = {
            "station_id": "s9",
            "name": [{"text": "Main St", "language": "en"}],
            "lat": 40.75,
            "lon": -74.03,
        }
        self.assertEqual(compact_gbfs_station(v3_raw)["name"], "Main St")
        self.assertEqual(
            len(extract_gbfs_stations({"data": {"stations": [v3_raw]}})), 1
        )
        self.assertEqual(extract_gbfs_stations({}), [])

    def test_gbfs_autodiscovery_v2_v3_pinned_live_stale_and_error(self):
        gbfs_doc = {
            "data": {
                "en": {
                    "feeds": [
                        {
                            "name": "station_information",
                            "url": "https://gbfs.example/info.json",
                        },
                        {
                            "name": "station_status",
                            "url": "https://gbfs.example/status.json",
                        },
                    ]
                }
            }
        }
        info_doc = {
            "data": {
                "stations": [
                    {
                        "station_id": "st1",
                        "name": "1 St & Washington St",
                        "lat": 40.7375,
                        "lon": -74.0305,
                    },
                    {
                        "station_id": "st2",
                        "name": "2 St & Hudson St",
                        "lat": 40.7385,
                        "lon": -74.0295,
                    },
                ]
            }
        }
        status_doc = {
            "data": {
                "stations": [
                    {
                        "station_id": "st1",
                        "num_ebikes_available": 4,
                        "num_bikes_available": 7,
                        "num_docks_available": 10,
                        "is_renting": 1,
                        "is_returning": 1,
                    },
                    {
                        "station_id": "st2",
                        "num_vehicles_available": 3,
                        "vehicle_types_available": [
                            {"vehicle_type_id": "ebike_1", "count": 2}
                        ],
                        "num_docks_available": 5,
                        "is_renting": True,
                        "is_returning": True,
                    },
                ]
            }
        }

        def fake_urlopen(req, timeout=8):
            u = req.full_url if hasattr(req, "full_url") else str(req)
            if "gbfs.json" in u:
                return _FakeURLResp(gbfs_doc)
            if "info.json" in u:
                return _FakeURLResp(info_doc)
            return _FakeURLResp(status_doc)

        prov = GenericGBFSProvider(
            feed_id="bikes_test",
            network="Bluebikes",
            gbfs_url="https://gbfs.example/gbfs.json",
            cache_dir=self._td.name,
            cache_ttl=60,
        )
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            obs = prov.fetch(self.site, is_mock=False)
        self.assertEqual(obs.status, observations.STATUS_OK)
        self.assertEqual(len(obs.data.stations), 2)
        self.assertEqual(obs.data.stations[0].ebikes, 4)

        self.assertEqual(
            prov.fetch(self.site, is_mock=False).status, observations.STATUS_OK
        )

        prov._status_at -= 120
        with patch(
            "urllib.request.urlopen", side_effect=urllib.error.URLError("offline")
        ):
            obs_stale = prov.fetch(self.site, is_mock=False)
        self.assertEqual(obs_stale.status, observations.STATUS_STALE)

        gbfs_v3 = {
            "data": {
                "feeds": [
                    {
                        "name": "station_information",
                        "url": "https://gbfs.example/info.json",
                    },
                    {
                        "name": "station_status",
                        "url": "https://gbfs.example/status.json",
                    },
                ]
            }
        }
        prov_pinned = GenericGBFSProvider(
            feed_id="pinned",
            network="V3Bikes",
            gbfs_url="https://gbfs.example/v3.json",
            stations=[{"id": "st1", "name": "My Dock", "walk_min": 2}],
            cache_dir=self._td.name,
        )
        with patch.object(
            prov_pinned,
            "_http_get_json",
            side_effect=lambda u: gbfs_v3 if "v3.json" in u else status_doc,
        ):
            obs_pin = prov_pinned.fetch(self.site, is_mock=False)
        self.assertEqual(obs_pin.status, observations.STATUS_OK)
        self.assertEqual(obs_pin.data.stations[0].name, "My Dock")

        prov2 = GenericGBFSProvider(
            feed_id="bikes_err",
            network="FailBikes",
            gbfs_url="https://gbfs.example/gbfs.json",
            cache_dir=os.path.join(self._td.name, "empty2"),
        )
        with patch.object(prov2, "_http_get_json", side_effect=RuntimeError("down")):
            obs_err = prov2.fetch(self.site, is_mock=False)
        self.assertEqual(obs_err.status, observations.STATUS_ERROR)
        self.assertIsNone(obs_err.data)

        cb = CitiBikeNYCProvider(cache_dir=self._td.name)
        cb_mock = cb.fetch(self.site, is_mock=True)
        self.assertEqual(cb_mock.status, observations.STATUS_OK)
        self.assertGreater(len(cb_mock.data.stations), 0)

        # Disk catalog cache hit + seed fallback + far-away site STATUS_EMPTY + invalid URL guard
        with self.assertRaises(ValueError):
            prov._http_get_json("file:///etc/passwd")
        prov._catalog = None
        prov._catalog_at = 0.0
        # Reads fresh disk cache written during earlier live fetch
        cat_disk = prov._get_catalog(
            datetime(2026, 10, 12, 8, 0, tzinfo=NY_TZ).timestamp()
        )
        self.assertTrue(len(cat_disk) >= 1)

        tokyo = site_config.parse_site_config(
            {
                "version": 2,
                "name": "Tokyo",
                "city": "Tokyo",
                "state": "",
                "country": "JP",
                "latitude": 35.68,
                "longitude": 139.76,
                "timezone": "Asia/Tokyo",
                "units": "metric",
            }
        )
        obs_empty = prov.fetch(tokyo, is_mock=False)
        self.assertEqual(obs_empty.status, observations.STATUS_EMPTY)

        # Seed file fallback when live fetch fails and disk cache absent
        seed_file = os.path.join(self._td.name, "seed.json")
        with open(seed_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "stations": [
                        {
                            "station_id": "s1",
                            "name": "1st & Wash",
                            "lat": 40.7375,
                            "lon": -74.0305,
                        }
                    ]
                },
                f,
            )
        prov_seed = GenericGBFSProvider(
            feed_id="seed_test",
            network="SeedNet",
            station_information_url="https://gbfs.example/info.json",
            station_status_url="https://gbfs.example/status.json",
            seed_path=seed_file,
            cache_dir=os.path.join(self._td.name, "seed_cache"),
        )
        with patch.object(
            prov_seed,
            "_http_get_json",
            side_effect=[RuntimeError("info down"), status_doc],
        ):
            obs_seed = prov_seed.fetch(self.site, is_mock=False)
        self.assertEqual(obs_seed.status, observations.STATUS_OK)

        closest = select_closest_gbfs_stations(
            [{"id": "s1", "name": "Near", "lat": 40.75, "lon": -74.03}],
            40.75,
            -74.03,
            max_walk_minutes=15,
            max_stations=2,
        )
        self.assertEqual(len(closest), 1)


class TestWeatherAndHttpProviders(unittest.TestCase):
    def setUp(self):
        self.site = site_config.default_site_config()

    def test_wmo_codes_and_openmeteo_live_cache_stale_error(self):
        self.assertEqual(interpret_wmo_code(0), ("Clear sky", "SUN"))
        self.assertEqual(interpret_wmo_code(95), ("Thunderstorm", "THUNDER"))
        self.assertEqual(interpret_wmo_code(999), ("Unknown", "CLOUD"))

        payload = {
            "current": {
                "temperature_2m": 65.4,
                "apparent_temperature": 64.0,
                "weather_code": 2,
                "wind_speed_10m": 8.2,
                "relative_humidity_2m": 55,
            },
            "daily": {
                "time": ["2026-10-12", "2026-10-13"],
                "weather_code": [2, 61],
                "temperature_2m_max": [70.0, 62.0],
                "temperature_2m_min": [54.0, 50.0],
                "precipitation_probability_max": [20, 80],
            },
            "hourly": {
                "time": ["2026-10-12T08:00", "2026-10-12T09:00"],
                "precipitation_probability": [15, 25],
            },
        }

        prov = OpenMeteoWeatherProvider(cache_ttl=60)
        with patch("urllib.request.urlopen", return_value=_FakeURLResp(payload)):
            obs = prov.fetch(self.site, is_mock=False)
        self.assertEqual(obs.status, observations.STATUS_OK)
        self.assertEqual(obs.data.temp, 65)
        self.assertEqual(obs.data.units, "imperial")

        prov_met = OpenMeteoWeatherProvider(units="metric", location_name="Zürich")
        with patch(
            "urllib.request.urlopen", return_value=_FakeURLResp(payload)
        ) as mopen:
            obs_m = prov_met.fetch(self.site, is_mock=False)
            self.assertEqual(obs_m.data.units, "metric")
            req_url = mopen.call_args[0][0].full_url
            self.assertIn("temperature_unit=celsius", req_url)

        self.assertEqual(
            prov.fetch(self.site, is_mock=False).status, observations.STATUS_OK
        )

        prov._cache_time -= 120
        with patch(
            "urllib.request.urlopen", side_effect=urllib.error.URLError("timeout")
        ):
            obs_stale = prov.fetch(self.site, is_mock=False)
        self.assertEqual(obs_stale.status, observations.STATUS_STALE)

        prov.invalidate()
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            obs_err = prov.fetch(self.site, is_mock=False)
        self.assertEqual(obs_err.status, observations.STATUS_ERROR)
        self.assertIsNone(obs_err.data)

    def test_http_json_static_and_system_providers(self):
        self.assertEqual(resolve_field_path({"a": {"b": [10, 20]}}, "a.b.1"), 20)
        self.assertIsNone(resolve_field_path({"a": 1}, "a.missing"))
        self.assertEqual(resolve_field_path({"a": 1}, ""), {"a": 1})

        sys_p = SystemFeedProvider()
        sys_p.update_state(batt_level=77, is_charging=True, phase="peak")
        sys_obs = sys_p.fetch(self.site)
        self.assertEqual(sys_obs.data["batt_level"], 77)
        self.assertEqual(sys_obs.data["phase"], "peak")

        st_p = StaticFeedProvider("notes", {"msg": "Hello"})
        self.assertEqual(st_p.fetch(self.site).data["msg"], "Hello")

        bad_http = HttpJsonFeedProvider("bad", "file:///etc/passwd")
        self.assertEqual(bad_http.fetch(self.site).status, observations.STATUS_ERROR)

        raw_doc = {"state": "72.5", "attributes": {"unit": "F"}}
        hp = HttpJsonFeedProvider(
            "ha_temp",
            url="http://ha.local:8123/api/states/sensor.temp",
            headers={"Authorization": "Bearer ${HA_TEST_TOK}"},
            fields={"temp": "state", "unit": "attributes.unit"},
            cache_ttl=60,
            mock_data={"temp": "70"},
        )
        self.assertEqual(hp.fetch(self.site, is_mock=True).data["temp"], "70")
        with patch.dict("os.environ", {"HA_TEST_TOK": "secret123"}):
            with patch(
                "urllib.request.urlopen", return_value=_FakeURLResp(raw_doc)
            ) as mopen:
                obs = hp.fetch(self.site, is_mock=False)
                self.assertEqual(obs.status, observations.STATUS_OK)
                self.assertEqual(obs.data["temp"], "72.5")
                req = mopen.call_args[0][0]
                self.assertEqual(req.get_header("Authorization"), "Bearer secret123")
                self.assertEqual(
                    hp.fetch(self.site, is_mock=False).status, observations.STATUS_OK
                )

        hp._cache_time -= 120
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("err")):
            self.assertEqual(hp.fetch(self.site).status, observations.STATUS_STALE)
        hp.invalidate()
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("err")):
            self.assertEqual(hp.fetch(self.site).status, observations.STATUS_ERROR)

        hp_raw = HttpJsonFeedProvider("raw", url="http://ha.local:8123/api/raw")
        with patch("urllib.request.urlopen", return_value=_FakeURLResp(raw_doc)):
            obs_raw = hp_raw.fetch(self.site)
            self.assertEqual(obs_raw.data["state"], "72.5")


class TestNJTBusAndRailExamples(unittest.TestCase):
    def setUp(self):
        self.site = site_config.default_site_config()
        self._td = tempfile.TemporaryDirectory()

    def tearDown(self):
        self._td.cleanup()

    def test_njt_bus_hoboken_selection_mock_busdv_and_graphql(self):
        stops = select_hoboken_126_stops(40.7501, -74.0321)
        self.assertEqual(len(stops), 2)
        self.assertTrue(all(s.walk_min >= 1 for s in stops))

        prov = NJTransitBusProvider(cache_dir=self._td.name)
        mock_obs = prov.fetch(self.site, is_mock=True)
        self.assertEqual(mock_obs.status, observations.STATUS_OK)
        self.assertEqual(len(mock_obs.data.stops), 2)

        now = datetime(2026, 10, 12, 8, 0, tzinfo=NY_TZ)

        prov_dv = NJTransitBusProvider(
            username="u", password="p", cache_dir=os.path.join(self._td.name, "dv")
        )
        tok_r = MagicMock()
        tok_r.status_code = 200
        tok_r.json.return_value = {"Authenticated": "True", "UserToken": "tok-bus"}
        dv_r = MagicMock()
        dv_r.status_code = 200
        dv_r.json.return_value = {
            "DVTrip": [
                {
                    "public_route": "126",
                    "header": "126 NEW YORK",
                    "departuretime": "08:07 AM",
                    "departurestatus": "7 MIN",
                    "vehicle_id": "5510",
                }
            ]
        }
        with patch.object(
            prov_dv._gtfs,
            "fetch",
            return_value=observations.Observation(
                data=None, status=observations.STATUS_ERROR
            ),
        ):
            with patch.object(prov_dv.session, "post", side_effect=[tok_r, dv_r, dv_r]):
                obs_dv = prov_dv.fetch(
                    self.site, is_mock=False, allow_realtime=True, now=now
                )
        self.assertEqual(obs_dv.status, observations.STATUS_OK)

        gql_resp = MagicMock()
        gql_resp.status_code = 200
        gql_resp.json.return_value = {
            "data": {
                "getBusArrivalsByStopID": [
                    {
                        "publicRoute": "126",
                        "header": "126 New York",
                        "departuretime": "08:10 AM",
                        "departurestatus": "10 MIN",
                        "vehicleId": "5520",
                        "passload": "Light",
                    }
                ]
            }
        }
        with patch.object(prov.session, "post", return_value=gql_resp):
            obs = prov.fetch(self.site, is_mock=False, allow_realtime=True, now=now)
        self.assertEqual(obs.status, observations.STATUS_OK)
        self.assertTrue(len(obs.data.stops[0].departures) >= 1)

        # Explicit stop config + _NJTGTFSBackend token/download + warm_up + cache hit + stale fallback
        prov_explicit = NJTransitBusProvider(
            stops=[
                {"id": "20496", "name": "Willow & 11th", "walk_min": 2},
                {"id": "20512"},
            ],
            username="u",
            password="p",
            cache_dir=os.path.join(self._td.name, "exp"),
        )
        self.assertEqual(len(prov_explicit.resolve_stops(self.site)), 2)
        gtfs_tok = MagicMock()
        gtfs_tok.raise_for_status.return_value = None
        gtfs_tok.json.return_value = {"Authenticated": "True", "UserToken": "gtfs-tok"}
        gtfs_zip_r = MagicMock()
        gtfs_zip_r.raise_for_status.return_value = None
        gtfs_zip_r.content = _make_sample_gtfs_zip()
        gtfs_rt_r = MagicMock()
        gtfs_rt_r.raise_for_status.return_value = None
        gtfs_rt_r.content = b""
        with (
            patch.object(prov_explicit._gtfs.session, "post", return_value=gtfs_tok),
            patch.object(
                prov_explicit._gtfs._static_session, "get", return_value=gtfs_zip_r
            ),
        ):
            self.assertEqual(prov_explicit._gtfs._get_token(), "gtfs-tok")
            self.assertTrue(len(prov_explicit._gtfs._download_static_zip()) > 0)
        with patch.object(prov_explicit._gtfs.session, "get", return_value=gtfs_rt_r):
            self.assertEqual(
                prov_explicit._gtfs._download_rt_bytes("https://njt/rt", 5), b""
            )
        # Auth failure branch on _NJTGTFSBackend
        bad_tok = MagicMock()
        bad_tok.raise_for_status.return_value = None
        bad_tok.json.return_value = {"Authenticated": "False"}
        prov_explicit._gtfs._token = None
        with patch.object(prov_explicit._gtfs.session, "post", return_value=bad_tok):
            with self.assertRaises(RuntimeError):
                prov_explicit._gtfs._get_token()
        # GTFS primary success short-circuit on NJTransitBusProvider.fetch
        gtfs_ok = observations.Observation(
            data=observations.TransitSnapshot(
                agency="NJ Transit",
                mode="bus",
                title="126",
                stops=(
                    observations.TransitStopSchedule(
                        stop=observations.TransitStop("20496", "Willow & 11th"),
                        departures=(
                            observations.Departure(
                                route="126",
                                headsign="NYC",
                                stop_id="20496",
                                eta_text="4 MIN",
                                minutes=4,
                                is_live=True,
                            ),
                        ),
                    ),
                ),
            ),
            status=observations.STATUS_OK,
            as_of=now.timestamp(),
            source="gtfs:njt_bus",
            is_live=True,
        )
        with patch.object(prov_explicit._gtfs, "fetch", return_value=gtfs_ok):
            self.assertEqual(
                prov_explicit.fetch(self.site, is_mock=False, now=now).status,
                observations.STATUS_OK,
            )
        with patch.object(prov_explicit._gtfs, "warm_up"):
            prov_explicit.warm_up(self.site)

        # Cache hit then STATUS_STALE within MAX_STALE_SECS, then honest STATUS_ERROR once expired
        self.assertEqual(
            prov_dv.fetch(self.site, is_mock=False, now=now).status,
            observations.STATUS_OK,
        )
        prov_dv._cache_at -= 120
        prov_dv._last_ok_at -= 120
        with patch.object(
            prov_dv._gtfs,
            "fetch",
            return_value=observations.Observation(
                data=None, status=observations.STATUS_ERROR
            ),
        ):
            with patch.object(
                prov_dv.session, "post", side_effect=RuntimeError("all down")
            ):
                obs_stale_dv = prov_dv.fetch(self.site, is_mock=False, now=now)
                self.assertEqual(obs_stale_dv.status, observations.STATUS_STALE)
                prov_dv._last_ok_at -= 700
                obs_err_dv = prov_dv.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs_err_dv.status, observations.STATUS_ERROR)
        self.assertIsNone(obs_err_dv.data)

        prov.invalidate()
        with patch.object(prov.session, "post", side_effect=RuntimeError("gql down")):
            obs_err = prov.fetch(self.site, is_mock=False, allow_realtime=True, now=now)
        self.assertEqual(obs_err.status, observations.STATUS_ERROR)

    def test_njt_rail_station_selection_mock_raildata_and_graphql(self):
        nearest = select_nearest_rail_station(40.7353, -74.0294)
        self.assertEqual(nearest[0].id, "HB")

        dep = _normalize_rail_item(
            {
                "LINEABBREVIATION": "M&E",
                "DESTINATION": "Dover",
                "SCHED_DEP_DATE": "08:15 AM",
                "STATUS": "Boarding",
                "TRACK": "4",
                "TRAIN_ID": "6615",
            },
            "HB",
            datetime(2026, 10, 12, 8, 5, tzinfo=NY_TZ).timestamp(),
        )
        self.assertIsNotNone(dep)
        assert dep is not None
        self.assertEqual(dep.route, "M&E")
        self.assertEqual(dep.track, "Trk 4")
        self.assertEqual(dep.train_id, "#6615")

        prov = NJTransitRailProvider(
            stations=[{"code": "HB", "name": "Hoboken Terminal"}],
            lines=["M&E", "MCL", "PVL", "BC"],
        )
        mock_obs = prov.fetch(self.site, is_mock=True)
        self.assertEqual(mock_obs.status, observations.STATUS_OK)
        self.assertEqual(mock_obs.data.mode, "rail")
        self.assertTrue(any(d.track for d in mock_obs.data.stops[0].departures))

        prov_live = NJTransitRailProvider(
            stations=[{"code": "HB", "name": "Hoboken Terminal"}],
            lines=["M&E"],
            username="u",
            password="p",
        )
        tok_resp = MagicMock()
        tok_resp.status_code = 200
        tok_resp.json.return_value = {
            "Authenticated": "True",
            "UserToken": "tok-rail-1",
        }
        rail_resp = MagicMock()
        rail_resp.status_code = 200
        rail_resp.json.return_value = {
            "ITEMS": [
                {
                    "LINEABBREVIATION": "M&E",
                    "DESTINATION": "Summit",
                    "SCHED_DEP_DATE": "08:22 AM",
                    "STATUS": "On Time",
                    "TRACK": "6",
                    "TRAIN_ID": "6617",
                },
                {
                    "LINEABBREVIATION": "PVL",
                    "DESTINATION": "Spring Valley",
                    "SCHED_DEP_DATE": "08:30 AM",
                    "STATUS": "On Time",
                    "TRACK": "2",
                    "TRAIN_ID": "1611",
                },
            ]
        }
        now = datetime(2026, 10, 12, 8, 0, tzinfo=NY_TZ)
        with patch.object(prov_live.session, "post", side_effect=[tok_resp, rail_resp]):
            obs = prov_live.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs.status, observations.STATUS_OK)
        self.assertEqual(len(obs.data.stops[0].departures), 1)
        self.assertEqual(obs.data.stops[0].departures[0].route, "M&E")

        prov_gql = NJTransitRailProvider(stations=[{"code": "HB"}])
        gql_resp = MagicMock()
        gql_resp.status_code = 200
        gql_resp.json.return_value = {
            "data": {
                "getTrainStationSchedule": {
                    "ITEMS": [
                        {
                            "LINEABBREVIATION": "MOBO",
                            "DESTINATION": "Montclair",
                            "SCHED_DEP_DATE": "08:20 AM",
                            "STATUS": "On Time",
                            "TRACK": "7",
                            "TRAIN_ID": "1005",
                        }
                    ]
                }
            }
        }
        with patch.object(prov_gql.session, "post", return_value=gql_resp):
            obs_gql = prov_gql.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs_gql.status, observations.STATUS_OK)
        self.assertEqual(obs_gql.data.stops[0].departures[0].route, "MOBO")

        # Cache hit + error after expiry + auto nearest station resolution + unknown code + empty stations
        self.assertEqual(
            prov_live.fetch(self.site, is_mock=False, now=now).status,
            observations.STATUS_OK,
        )
        prov_live._cache_at -= 120
        prov_live._last_ok_at -= 120
        with patch.object(
            prov_live.session, "post", side_effect=RuntimeError("rail down")
        ):
            self.assertEqual(
                prov_live.fetch(self.site, is_mock=False, now=now).status,
                observations.STATUS_STALE,
            )
            prov_live._last_ok_at -= 700
            obs_rail_err = prov_live.fetch(self.site, is_mock=False, now=now)
            self.assertEqual(obs_rail_err.status, observations.STATUS_ERROR)
            self.assertIsNone(obs_rail_err.data)
        # RAILDATA null ITEMS raises and falls back to GraphQL
        null_items = MagicMock()
        null_items.raise_for_status.return_value = None
        null_items.json.return_value = {"ITEMS": None}
        empty_gql = MagicMock()
        empty_gql.raise_for_status.return_value = None
        empty_gql.json.return_value = {
            "data": {"getTrainStationSchedule": {"ITEMS": []}}
        }
        prov_live._cache_at = 0.0
        with patch.object(
            prov_live.session, "post", side_effect=[null_items, empty_gql]
        ):
            self.assertEqual(
                prov_live.fetch(self.site, is_mock=False, now=now).status,
                observations.STATUS_EMPTY,
            )
        prov_auto_rail = NJTransitRailProvider(stations=[])
        self.assertEqual(prov_auto_rail.resolve_stations(self.site)[0].id, "HB")
        prov_custom_rail = NJTransitRailProvider(
            stations=[{"code": ""}, {"code": "ZZ", "walk_min": 5}, {"code": "XX"}]
        )
        self.assertEqual(len(prov_custom_rail.resolve_stations(self.site)), 2)
        with patch.object(prov_auto_rail, "resolve_stations", return_value=[]):
            self.assertEqual(
                prov_auto_rail.fetch(self.site, is_mock=False, now=now).status,
                observations.STATUS_EMPTY,
            )
            self.assertEqual(
                prov_auto_rail.fetch(self.site, is_mock=True, now=now).status,
                observations.STATUS_OK,
            )

        prov_gql.invalidate()
        with patch.object(prov_gql.session, "post", side_effect=RuntimeError("down")):
            obs_fail = prov_gql.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs_fail.status, observations.STATUS_ERROR)


class TestPATHRailProvider(unittest.TestCase):
    def setUp(self):
        self.site = site_config.default_site_config()

    def test_station_selection_normalization_live_cache_stale_and_error(self):
        code, name, walk_min, dist_m = select_nearest_path_station(40.73766, -74.03095)
        self.assertEqual(code, "HOB")
        self.assertEqual(name, "Hoboken")
        self.assertGreater(walk_min, 0)
        self.assertGreater(dist_m, 0)

        now = datetime(2026, 12, 4, 8, 0, tzinfo=NY_TZ)
        now_iso = now.isoformat()
        # Regression: "50 min" must NOT match "0 min" -> ARRIVING
        d50 = _normalize_path_message(
            {
                "target": "33S",
                "secondsToArrival": "3000",
                "arrivalTimeMessage": "50 min",
                "headSign": "33rd Street via Hoboken",
                "lastUpdated": now_iso,
            },
            "HOB:ToNY",
            now.timestamp(),
            NY_TZ,
        )
        assert d50 is not None
        self.assertEqual(d50.route, "33RD")
        self.assertEqual(d50.status_text, "")
        self.assertEqual(d50.minutes, 50)

        d_arr = _normalize_path_message(
            {
                "target": "WTC",
                "secondsToArrival": "20",
                "arrivalTimeMessage": "Arriving",
                "headSign": "World Trade Center",
                "lastUpdated": now_iso,
            },
            "HOB:ToNY",
            now.timestamp(),
            NY_TZ,
        )
        assert d_arr is not None
        self.assertEqual(d_arr.status_text, "ARRIVING")

        d_del = _normalize_path_message(
            {
                "target": "JSQ",
                "secondsToArrival": "",
                "arrivalTimeMessage": "Delayed",
                "headSign": "Journal Square",
                "lastUpdated": "not-iso",
            },
            "HOB:ToNJ",
            now.timestamp(),
            NY_TZ,
        )
        assert d_del is not None
        self.assertEqual(d_del.status_text, "DELAYED")
        self.assertIsNone(
            _normalize_path_message({}, "HOB:ToNY", now.timestamp(), NY_TZ)
        )
        # Past-cutoff stale train dropped
        self.assertIsNone(
            _normalize_path_message(
                {
                    "target": "WTC",
                    "secondsToArrival": "-300",
                    "arrivalTimeMessage": "0 min",
                    "headSign": "WTC",
                    "lastUpdated": now_iso,
                },
                "HOB:ToNY",
                now.timestamp(),
                NY_TZ,
            )
        )

        prov = PATHRailProvider(station="HOB", cache_ttl=30)
        mock_obs = prov.fetch(self.site, is_mock=True, now=now)
        self.assertEqual(mock_obs.status, observations.STATUS_OK)
        self.assertEqual(mock_obs.data.mode, "subway")
        self.assertEqual(len(mock_obs.data.stops), 2)

        ridepath_payload = {
            "results": [
                {
                    "consideredStation": "HOB",
                    "destinations": [
                        {
                            "label": "ToNJ",
                            "messages": [
                                {
                                    "target": "JSQ",
                                    "secondsToArrival": "420",
                                    "arrivalTimeMessage": "7 min",
                                    "headSign": "Journal Square via Hoboken",
                                    "lastUpdated": now_iso,
                                }
                            ],
                        },
                        {
                            "label": "ToNY",
                            "messages": [
                                {
                                    "target": "WTC",
                                    "secondsToArrival": "180",
                                    "arrivalTimeMessage": "3 min",
                                    "headSign": "World Trade Center",
                                    "lastUpdated": now_iso,
                                },
                                {
                                    "target": "33S",
                                    "secondsToArrival": "600",
                                    "arrivalTimeMessage": "10 min",
                                    "headSign": "33rd Street",
                                    "lastUpdated": now_iso,
                                },
                            ],
                        },
                    ],
                }
            ]
        }
        with patch(
            "urllib.request.urlopen", return_value=_FakeURLResp(ridepath_payload)
        ):
            obs_live = prov.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs_live.status, observations.STATUS_OK)
        self.assertTrue(obs_live.is_live)
        # ToNY ordered before ToNJ
        self.assertEqual(obs_live.data.stops[0].stop.name, "TO NEW YORK")
        self.assertEqual(obs_live.data.stops[1].stop.name, "TO NEW JERSEY")
        self.assertEqual(obs_live.data.stops[0].departures[0].route, "WTC")

        # Cache hit
        self.assertEqual(
            prov.fetch(self.site, is_mock=False, now=now).status,
            observations.STATUS_OK,
        )

        # Transient error falls back to STATUS_STALE
        prov._cache_at -= 120
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            obs_stale = prov.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs_stale.status, observations.STATUS_STALE)

        # Invalidate + cold error -> STATUS_ERROR
        prov.invalidate()
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            obs_err = prov.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(obs_err.status, observations.STATUS_ERROR)

        # Direction filter + auto station + unknown station + invalid URL
        prov_ny_only = PATHRailProvider(directions=["ToNY"])
        with patch(
            "urllib.request.urlopen", return_value=_FakeURLResp(ridepath_payload)
        ):
            obs_ny = prov_ny_only.fetch(self.site, is_mock=False, now=now)
        self.assertEqual(len(obs_ny.data.stops), 1)
        self.assertEqual(obs_ny.data.stops[0].stop.name, "TO NEW YORK")

        prov_custom = PATHRailProvider(station="ZZZ")
        with patch(
            "urllib.request.urlopen", return_value=_FakeURLResp(ridepath_payload)
        ):
            self.assertEqual(
                prov_custom.fetch(self.site, is_mock=False, now=now).status,
                observations.STATUS_EMPTY,
            )

        prov_bad = PATHRailProvider(url="file:///etc/passwd")
        self.assertEqual(
            prov_bad.fetch(self.site, is_mock=False, now=now).status,
            observations.STATUS_ERROR,
        )

    def test_pr2_provider_resilience_regressions(self):
        import gzip as _gzip

        now = datetime(2026, 10, 12, 23, 45, tzinfo=NY_TZ)

        # 1. estimate_departure_epoch backward midnight rollback (00:05 with 23:55 -> -10m)
        just_after_midnight = datetime(2026, 10, 13, 0, 5, tzinfo=NY_TZ)
        ep_back = estimate_departure_epoch(
            "", "11:55 PM", now=just_after_midnight.timestamp(), tz=NY_TZ
        )
        self.assertIsNotNone(ep_back)
        assert ep_back is not None
        self.assertAlmostEqual(
            ep_back - just_after_midnight.timestamp(), -600.0, delta=5.0
        )

        # 2. GTFS route_id vs route_short_name, CANCELED/SKIPPED RT, and midnight tomorrow lookahead
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(
                "calendar.txt",
                "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                "WK,1,1,1,1,1,1,1,20260101,20271231\n",
            )
            z.writestr(
                "stops.txt",
                "stop_id,stop_name,stop_lat,stop_lon\n70067,Harvard,42.3733,-71.1189\n",
            )
            z.writestr(
                "routes.txt",
                "route_id,route_short_name,route_long_name\nRed,,Red Line\n",
            )
            z.writestr(
                "trips.txt",
                "route_id,service_id,trip_id,trip_headsign,direction_id\n"
                "Red,WK,T_CANC,Alewife,1\n"
                "Red,WK,T_SKIP,Alewife,1\n"
                "Red,WK,T_NEXTDAY,Alewife,1\n"
                "Red,WK,T_UNUSED,Braintree,0\n",
            )
            z.writestr(
                "stop_times.txt",
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "T_CANC,23:50:00,23:50:00,70067,1\n"
                "T_SKIP,23:55:00,23:55:00,70067,1\n"
                "T_NEXTDAY,00:10:00,00:10:00,70067,1\n",
            )
        with tempfile.TemporaryDirectory() as td:
            prov_mbta = GenericGTFSProvider(
                feed_id="mbta_test",
                agency="MBTA",
                mode="subway",
                static_url="https://mbta.example/gtfs.zip",
                trip_updates_url="https://mbta.example/tu.pb",
                routes=["Red"],
                stops=[{"id": "70067", "name": "Harvard"}],
                cache_dir=td,
                tz=NY_TZ,
            )
            idx = prov_mbta.build_index(buf.getvalue(), ["70067"])
            self.assertNotIn("T_UNUSED", idx["trips"])
            self.assertEqual(idx["trips"]["T_NEXTDAY"]["route_id"], "Red")
            self.assertEqual(idx["trips"]["T_NEXTDAY"]["route"], "Red Line")

            # Build GTFS-RT canceling T_CANC and skipping 70067 on T_SKIP
            from google.transit import gtfs_realtime_pb2

            feed = gtfs_realtime_pb2.FeedMessage()
            feed.header.gtfs_realtime_version = "2.0"
            e1 = feed.entity.add()
            e1.id = "1"
            e1.trip_update.trip.trip_id = "T_CANC"
            e1.trip_update.trip.schedule_relationship = 3  # CANCELED
            e2 = feed.entity.add()
            e2.id = "2"
            e2.trip_update.trip.trip_id = "T_SKIP"
            stu = e2.trip_update.stop_time_update.add()
            stu.stop_id = "70067"
            stu.schedule_relationship = 1  # SKIPPED

            rt_resp = MagicMock()
            rt_resp.raise_for_status.return_value = None
            rt_resp.content = feed.SerializeToString()
            prov_mbta._index = idx
            with patch.object(prov_mbta.session, "get", return_value=rt_resp):
                obs_mbta = prov_mbta.fetch(self.site, now=now)
            self.assertEqual(obs_mbta.status, observations.STATUS_OK)
            deps = obs_mbta.data.stops[0].departures
            # Both T_CANC and T_SKIP omitted; tomorrow's 00:10 T_NEXTDAY included!
            self.assertEqual(len(deps), 1)
            self.assertEqual(deps[0].minutes, 25)
            prov_mbta.close()

        # 3. NJT Rail: no sec_late double-count on relative status, bad SEC_LATE, departed filter
        now_rail = datetime(2026, 10, 12, 8, 0, tzinfo=NY_TZ).timestamp()
        dep_rel = _normalize_rail_item(
            {
                "LINEABBREVIATION": "M&E",
                "DESTINATION": "Dover",
                "SCHED_DEP_DATE": "08:00 AM",
                "STATUS": "DELAYED 10 MIN",
                "SEC_LATE": "600",
            },
            "HB",
            now_rail,
        )
        assert dep_rel is not None
        self.assertEqual(dep_rel.minutes, 10)  # NOT 20!

        dep_bad_sec = _normalize_rail_item(
            {
                "LINEABBREVIATION": "M&E",
                "DESTINATION": "Dover",
                "SCHED_DEP_DATE": "08:15 AM",
                "STATUS": "On Time",
                "SEC_LATE": "N/A",
            },
            "HB",
            now_rail,
        )
        assert dep_bad_sec is not None
        self.assertEqual(dep_bad_sec.minutes, 15)

        dep_past = _normalize_rail_item(
            {
                "LINEABBREVIATION": "M&E",
                "DESTINATION": "Dover",
                "SCHED_DEP_DATE": "07:50 AM",
                "STATUS": "Departed",
            },
            "HB",
            now_rail,
        )
        self.assertIsNone(dep_past)

        # 4. NJT Bus: allow_realtime=False skips live DV/GraphQL fallback; 401 token refresh retries
        prov_bus = NJTransitBusProvider(username="u", password="p")
        with patch.object(prov_bus.session, "post") as mock_post:
            with patch.object(
                prov_bus._gtfs,
                "fetch",
                return_value=observations.Observation(
                    data=None, status=observations.STATUS_ERROR
                ),
            ):
                obs_noreal = prov_bus.fetch(self.site, allow_realtime=False, now=now)
            self.assertEqual(obs_noreal.status, observations.STATUS_EMPTY)
            mock_post.assert_not_called()

        tok1 = MagicMock(status_code=200)
        tok1.json.return_value = {"Authenticated": "True", "UserToken": "tok-old"}
        unauth = MagicMock(status_code=401)
        tok2 = MagicMock(status_code=200)
        tok2.json.return_value = {"Authenticated": "True", "UserToken": "tok-new"}
        ok_dv = MagicMock(status_code=200)
        ok_dv.json.return_value = {"DVTrip": []}
        with patch.object(
            prov_bus.session, "post", side_effect=[tok1, unauth, tok2, ok_dv]
        ):
            self.assertEqual(prov_bus._fetch_busdv("20512"), [])
        prov_bus.close()

        # 5. GBFS: hyphenated e-bike, null num_bikes_available, mock skips HTTP, source_url check
        with tempfile.TemporaryDirectory() as td:
            gbfs_p = GenericGBFSProvider(
                feed_id="publibike",
                network="PubliBike",
                gbfs_url="https://publibike.example/gbfs.json",
                cache_dir=td,
            )
            eb, cl, tot, dk = gbfs_p._parse_station_counts(
                {
                    "num_bikes_available": None,
                    "num_vehicles_available": 7,
                    "vehicle_types_available": [
                        {"vehicle_type_id": "E-Bike", "count": 4},
                        {"vehicle_type_id": "Bike", "count": 3},
                    ],
                    "num_docks_available": 5,
                }
            )
            self.assertEqual((eb, cl, tot, dk), (4, 3, 7, 5))

            with patch("urllib.request.urlopen") as mock_open:
                obs_m = gbfs_p.fetch(self.site, is_mock=True)
            self.assertEqual(obs_m.status, observations.STATUS_OK)
            mock_open.assert_not_called()

            # Write cache with a different source_url -> must not be reused
            with open(gbfs_p._catalog_cache_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "source_url": "https://other-network.example/gbfs.json",
                        "stations": [
                            {
                                "station_id": "1",
                                "name": "Old",
                                "lat": 40.737,
                                "lon": -74.03,
                            }
                        ],
                    },
                    f,
                )
            self.assertIsNone(
                gbfs_p._read_station_file(
                    gbfs_p._catalog_cache_path, expected_source=gbfs_p._source_key()
                )
            )

        # 6. PATH: out-of-bounds site with auto station returns STATUS_EMPTY; mock has is_live=False
        zurich_site = site_config.SiteConfig(
            name="Zurich HB",
            city="Zurich",
            country="CH",
            latitude=47.3779,
            longitude=8.5402,
            units="metric",
            timezone="Europe/Zurich",
        )
        path_auto = PATHRailProvider(station="")
        obs_oob = path_auto.fetch(zurich_site, is_mock=False)
        self.assertEqual(obs_oob.status, observations.STATUS_EMPTY)
        self.assertEqual(obs_oob.data.stops, ())
        obs_path_mock = path_auto.fetch(self.site, is_mock=True)
        self.assertFalse(obs_path_mock.is_live)

        # 7. Open-Meteo: JSON null values handled cleanly + mock honors explicit units/name
        wx_p = OpenMeteoWeatherProvider(units="metric", location_name="Alpine Base")
        wx_mock = wx_p.fetch(self.site, is_mock=True)
        self.assertEqual(wx_mock.data.units, "metric")
        self.assertEqual(wx_mock.data.location_name, "Alpine Base")

        null_payload = {
            "current": {
                "temperature_2m": 15.2,
                "apparent_temperature": None,
                "relative_humidity_2m": None,
                "weather_code": None,
                "wind_speed_10m": 8.4,
            },
            "daily": {
                "time": ["2026-10-12", "2026-10-13"],
                "weather_code": [None, 2],
                "temperature_2m_max": [18.0, None],
                "temperature_2m_min": [None, 10.0],
                "precipitation_probability_max": [None, 40],
            },
        }
        with patch("urllib.request.urlopen", return_value=_FakeURLResp(null_payload)):
            obs_null = wx_p.fetch(self.site, is_mock=False)
        self.assertEqual(obs_null.status, observations.STATUS_OK)
        self.assertEqual(obs_null.data.precip_prob, 0)
        self.assertEqual(obs_null.data.apparent_temp, 15)

        # 8. HttpJson: ${ENV_VAR} interpolation in URL + gzip decompression + bounded read
        class _GzipResp:
            headers = {"Content-Encoding": "gzip"}

            def __init__(self, payload: bytes) -> None:
                self._raw = _gzip.compress(payload)

            def read(self, n: int = -1) -> bytes:
                return self._raw if n < 0 else self._raw[:n]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

        hp = HttpJsonFeedProvider(
            feed_id="ha",
            url="https://api.example/status?api_key=${TEST_HA_KEY}",
            fields={"temp": "state.temp"},
        )
        seen_req = []

        def fake_urlopen(req, timeout=5):
            seen_req.append(req.full_url)
            return _GzipResp(b'{"state":{"temp":21}}')

        with (
            patch.dict("os.environ", {"TEST_HA_KEY": "mysecret99"}, clear=False),
            patch("urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            obs_hp = hp.fetch(self.site)
        self.assertEqual(obs_hp.status, observations.STATUS_OK)
        self.assertEqual(obs_hp.data["temp"], 21)
        self.assertIn("mysecret99", seen_req[0])

        # Error messages redact query secrets
        hp.invalidate()
        with (
            patch.dict("os.environ", {"TEST_HA_KEY": "mysecret99"}, clear=False),
            patch(
                "urllib.request.urlopen",
                side_effect=RuntimeError("boom api_key=mysecret99"),
            ),
        ):
            obs_hp_err = hp.fetch(self.site)
        self.assertEqual(obs_hp_err.status, observations.STATUS_ERROR)
        self.assertNotIn("mysecret99", obs_hp_err.error)


if __name__ == "__main__":
    unittest.main()
