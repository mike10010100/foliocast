"""Unit tests for feeds.py (FeedConfigStore, FeedManager, validation, sanitization)."""

import errno
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import feeds
import observations
import site_config
from providers import FeedProvider

from tests import IsolatedConfigMixin


class _BoomProvider(FeedProvider):
    def fetch(self, site, *, is_mock=False, allow_realtime=True, now=None):
        raise RuntimeError("provider exploded")

    def warm_up(self, site):
        raise RuntimeError("warmup exploded")


class TestFeedsConfigAndManager(IsolatedConfigMixin, unittest.TestCase):
    def test_default_and_validate_feeds_config(self):
        cfg = feeds.default_feeds_config()
        self.assertEqual(cfg["version"], 2)
        for fid in (
            "njt_bus",
            "njt_rail",
            "path_rail",
            "citibike",
            "weather",
            "system",
        ):
            self.assertIn(fid, cfg["feeds"])

        for bad in (
            "not-dict",
            {"version": 1, "feeds": {}},
            {"version": 2, "feeds": []},
            {"version": 2, "feeds": {"BAD ID!": {"type": "static"}}},
            {"version": 2, "feeds": {"x": "not-dict"}},
            {"version": 2, "feeds": {"x": {"type": "unknown_kind"}}},
            {
                "version": 2,
                "feeds": {"x": {"type": "http_json", "url": "file:///etc/passwd"}},
            },
            {"version": 2, "feeds": {"x": {"type": "gtfs", "static_url": "ftp://bad"}}},
            {
                "version": 2,
                "feeds": {"x": {"type": "gtfs", "trip_updates_urls": "not-a-list"}},
            },
            {
                "version": 2,
                "feeds": {"x": {"type": "gtfs", "trip_updates_urls": ["file:///bad"]}},
            },
            {"version": 2, "feeds": {"x": {"type": "path_rail", "url": "ftp://bad"}}},
            {"version": 2, "feeds": {"x": {"type": "citibike_nyc", "max_stations": 0}}},
            {
                "version": 2,
                "feeds": {"x": {"type": "citibike_nyc", "max_stations": 13}},
            },
            {
                "version": 2,
                "feeds": {"x": {"type": "citibike_nyc", "max_stations": True}},
            },
            {"version": 2, "feeds": {"x": {"type": "gbfs"}}},
        ):
            with self.assertRaises(feeds.FeedConfigError, msg=f"bad={bad!r}"):
                feeds.validate_feeds_config(bad)  # type: ignore[arg-type]

        self.assertEqual(cfg["feeds"]["citibike"]["max_stations"], 4)

    def test_sanitize_feed_spec_masks_secrets(self):
        spec = {
            "type": "http_json",
            "url": "https://api.example.com",
            "password": "secret",
            "headers": {
                "Authorization": "Bearer live-secret",
                "Accept": "application/json",
            },
        }
        clean = feeds.sanitize_feed_spec(spec)
        self.assertEqual(clean["password"], "***")
        self.assertEqual(clean["headers"]["Authorization"], "***")
        self.assertEqual(clean["headers"]["Accept"], "application/json")

    def test_instantiate_all_provider_types(self):
        self.assertEqual(
            feeds.instantiate_provider(
                "mbta",
                {
                    "type": "gtfs",
                    "agency": "MBTA",
                    "static_url": "https://mbta.com/gtfs.zip",
                    "trip_updates_url": "https://mbta.com/tu.pb",
                    "routes": ["1"],
                    "stops": [{"id": "S1", "name": "Harvard"}],
                },
            ).feed_id,
            "mbta",
        )
        self.assertEqual(
            feeds.instantiate_provider(
                "bb",
                {
                    "type": "gbfs",
                    "network": "Bluebikes",
                    "gbfs_url": "https://bb/gbfs.json",
                    "max_stations": 4,
                },
            ).feed_id,
            "bb",
        )
        self.assertEqual(
            feeds.instantiate_provider(
                "w", {"type": "open_meteo", "units": "metric"}
            ).feed_id,
            "w",
        )
        self.assertEqual(
            feeds.instantiate_provider(
                "h",
                {"type": "http_json", "url": "https://x.test/a", "fields": {"v": "a"}},
            ).feed_id,
            "h",
        )
        self.assertEqual(
            feeds.instantiate_provider(
                "st", {"type": "static", "data": {"k": 1}}
            ).feed_id,
            "st",
        )
        self.assertEqual(
            feeds.instantiate_provider("sys", {"type": "system"}).feed_id,
            "sys",
        )
        self.assertEqual(
            feeds.instantiate_provider(
                "nb", {"type": "njt_bus", "route": "126"}
            ).feed_id,
            "nb",
        )
        self.assertEqual(
            feeds.instantiate_provider(
                "nr",
                {
                    "type": "njt_rail",
                    "stations": [{"code": "HB", "name": "Hoboken"}],
                    "lines": ["M&E"],
                },
            ).feed_id,
            "nr",
        )
        self.assertEqual(
            feeds.instantiate_provider(
                "cb", {"type": "citibike_nyc", "max_stations": 4}
            ).feed_id,
            "cb",
        )
        self.assertEqual(
            feeds.instantiate_provider(
                "pr", {"type": "path_rail", "station": "HOB", "directions": ["ToNY"]}
            ).feed_id,
            "pr",
        )
        self.assertEqual(
            feeds.instantiate_provider(
                "mta",
                {
                    "type": "gtfs",
                    "agency": "MTA Subway",
                    "mode": "subway",
                    "trip_updates_urls": ["https://mta.example/ace"],
                    "headsigns": {"A02N": "Inwood - 207 St"},
                },
            ).feed_id,
            "mta",
        )
        with self.assertRaises(feeds.FeedConfigError):
            feeds.instantiate_provider("bad", {"type": "nope"})

    def test_all_example_packs_validate(self):
        import glob

        import dashboards
        import state_machine

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        packs = sorted(
            d
            for d in glob.glob(os.path.join(root, "config", "examples", "*"))
            if os.path.isdir(d)
        )
        self.assertGreaterEqual(len(packs), 7)
        for pack in packs:
            site_p = os.path.join(pack, "site.json")
            if os.path.exists(site_p):
                with open(site_p, encoding="utf-8") as f:
                    site_config.parse_site_config(json.load(f))
            feeds_p = os.path.join(pack, "feeds.json")
            if os.path.exists(feeds_p):
                with open(feeds_p, encoding="utf-8") as f:
                    feeds.validate_feeds_config(json.load(f))
            reg = dashboards.DashboardRegistry(
                dashboards_dir=os.path.join(pack, "dashboards")
            )
            sched_p = os.path.join(pack, "schedule.json")
            if os.path.exists(sched_p):
                with (
                    open(sched_p, encoding="utf-8") as f,
                    patch.object(
                        state_machine,
                        "_known_views",
                        return_value=set(state_machine.BUILTIN_VIEWS)
                        | set(reg.list_ids()),
                    ),
                ):
                    state_machine.parse_config(json.load(f))

    def test_store_crud_hot_reload_and_manager_lifecycle(self):
        with tempfile.TemporaryDirectory() as td:
            feeds_path = os.path.join(td, "feeds.json")
            site_path = os.path.join(td, "site.json")
            sstore = site_config.SiteConfigStore(path=site_path, env={})
            fstore = feeds.FeedConfigStore(path=feeds_path)
            mgr = feeds.FeedManager(store=fstore, site_store=sstore)

            # Demand-driven fetch_many
            obs_map = mgr.fetch_many(
                ["weather", "njt_rail", "njt_bus", "citibike"], is_mock=True
            )
            self.assertEqual(obs_map["weather"].status, observations.STATUS_OK)
            self.assertEqual(obs_map["njt_rail"].status, observations.STATUS_OK)
            self.assertEqual(obs_map["njt_bus"].status, observations.STATUS_OK)
            self.assertEqual(obs_map["citibike"].status, observations.STATUS_OK)

            # Unknown feed returns STATUS_ERROR cleanly
            missing = mgr.fetch("does_not_exist", is_mock=True)
            self.assertEqual(missing.status, observations.STATUS_ERROR)

            # Upsert custom static feed & get_provider
            fstore.upsert_feed(
                "custom_note", {"type": "static", "data": {"label": "Home"}}
            )
            self.assertIsNotNone(mgr.get_provider("custom_note"))
            obs_c = mgr.fetch("custom_note")
            self.assertEqual(obs_c.status, observations.STATUS_OK)
            self.assertEqual(obs_c.data["label"], "Home")

            # Hot-reload after external file edit & corrupt file recovery
            with open(feeds_path, encoding="utf-8") as f:
                raw = json.load(f)
            raw["feeds"]["custom_note"]["data"]["label"] = "Office"
            with open(feeds_path, "w", encoding="utf-8") as f:
                json.dump(raw, f)
            fstore._stamp = object()
            self.assertEqual(mgr.fetch("custom_note").data["label"], "Office")

            with open(feeds_path, "w", encoding="utf-8") as f:
                f.write("{corrupt")
            fstore._stamp = object()
            self.assertIn("weather", fstore.get()["feeds"])
            self.assertTrue(bool(fstore.error))

            # Re-save cleanly
            fstore.save_config(feeds.default_feeds_config())
            fstore.upsert_feed(
                "custom_note", {"type": "static", "data": {"label": "Home"}}
            )

            # Site generation bump invalidates existing providers
            sstore.save_config(
                {
                    "version": 2,
                    "name": "Zurich",
                    "city": "Zurich",
                    "state": "",
                    "country": "CH",
                    "latitude": 47.37,
                    "longitude": 8.54,
                    "timezone": "Europe/Zurich",
                    "units": "metric",
                }
            )
            obs_w = mgr.fetch("weather", is_mock=True)
            self.assertEqual(obs_w.data.units, "metric")

            # Custom provider exception safety in fetch & warm_up
            mgr.register_provider("boom", _BoomProvider("boom"))
            boom_obs = mgr.fetch("boom")
            self.assertEqual(boom_obs.status, observations.STATUS_ERROR)
            mgr.warm_up()

            # Delete custom feed & reject built-in system deletion
            fstore.delete_feed("custom_note")
            self.assertNotIn("custom_note", mgr.list_feeds())
            with self.assertRaises(feeds.FeedConfigError):
                fstore.delete_feed("nonexistent")
            with self.assertRaises(feeds.FeedConfigError):
                fstore.delete_feed("system")

            # Read-only fallback + ENOSPC FeedStorageError
            ro_store = feeds.FeedConfigStore(path=os.path.join(td, "ro", "feeds.json"))
            orig_open = open

            def fake_open(p, *a, **kw):
                mode = str(a[0]) if a else str(kw.get("mode", ""))
                if "/ro/" in str(p) and "w" in mode:
                    raise OSError(errno.EROFS, "ro")
                return orig_open(p, *a, **kw)

            with patch("builtins.open", side_effect=fake_open):
                ro_store.save_config(feeds.default_feeds_config())
            self.assertEqual(
                ro_store.path, os.path.join(os.environ["CACHE_DIR"], "feeds.json")
            )

            with patch("builtins.open", side_effect=OSError(errno.ENOSPC, "full")):
                with self.assertRaises(feeds.FeedStorageError):
                    fstore.save_config(feeds.default_feeds_config())

    def test_secret_preservation_strict_validation_close_and_parallel_fetch(self):
        with tempfile.TemporaryDirectory() as td:
            fstore = feeds.FeedConfigStore(path=os.path.join(td, "feeds.json"))
            sstore = site_config.SiteConfigStore(path=os.path.join(td, "site.json"))
            mgr = feeds.FeedManager(store=fstore, site_store=sstore)

            # Save a feed with secrets in top-level field, headers, and URL query
            fstore.upsert_feed(
                "secret_api",
                {
                    "type": "http_json",
                    "url": "https://api.example/v1?api_key=real_url_key",
                    "password": "real_password",
                    "headers": {
                        "Authorization": "Bearer real_tok",
                        "Cookie": "sid=real_cookie",
                        "X-Custom": "plain",
                    },
                },
            )
            listed = mgr.list_feeds()["secret_api"]
            self.assertEqual(listed["password"], "***")
            self.assertEqual(listed["headers"]["Authorization"], "***")
            self.assertEqual(listed["headers"]["Cookie"], "***")
            self.assertEqual(listed["headers"]["X-Custom"], "plain")
            self.assertNotIn("real_url_key", listed["url"])
            self.assertIn("REDACTED", listed["url"])

            # Round-tripping the sanitized spec via save_config preserves real secrets!
            roundtrip = {"version": 2, "feeds": mgr.list_feeds()}
            roundtrip["feeds"]["secret_api"]["cache_ttl"] = 120
            fstore.save_config(roundtrip)
            stored = fstore.get()["feeds"]["secret_api"]
            self.assertEqual(stored["password"], "real_password")
            self.assertEqual(stored["headers"]["Authorization"], "Bearer real_tok")
            self.assertEqual(stored["headers"]["Cookie"], "sid=real_cookie")
            self.assertEqual(
                stored["url"], "https://api.example/v1?api_key=real_url_key"
            )

            # Strict numeric/type validation rejects bad fields before persistence
            for bad_field in (
                {"cache_ttl": True},
                {"cache_ttl": "fast"},
                {"cache_ttl": 0},
                {"timeout": float("nan")},
                {"timeout": 999},
                {"latitude": 120.0},
                {"headers": ["not-a-dict"]},
                {"stops": ["not-a-dict-item"]},
                {"routes": "not-a-list"},
            ):
                bad_spec = {
                    "type": "http_json",
                    "url": "https://a.example",
                    **bad_field,
                }
                with self.assertRaises(feeds.FeedConfigError):
                    feeds.validate_feeds_config(
                        {"version": 2, "feeds": {"bad": bad_spec}}
                    )

            # Replaced/removed providers have close() invoked
            closed = []

            class _CloseTrackProvider(feeds.FeedProvider):
                def fetch(self, site, **kw):
                    return observations.Observation(
                        data={"ok": True}, status=observations.STATUS_OK
                    )

                def close(self):
                    closed.append(self.feed_id)

            p1 = _CloseTrackProvider("t1")
            p2 = _CloseTrackProvider("t2")
            mgr.register_provider("t1", p1)
            mgr.register_provider("t2", p2)
            # Parallel fetch_many executes multiple feeds cleanly
            res = mgr.fetch_many(["t1", "t2"])
            self.assertEqual(res["t1"].status, observations.STATUS_OK)
            self.assertEqual(res["t2"].status, observations.STATUS_OK)
            # Bumping feeds generation drops custom providers not in config and calls close()
            fstore.upsert_feed("extra", {"type": "static", "data": {"x": 1}})
            mgr.list_feeds()
            self.assertIn("t1", closed)
            self.assertIn("t2", closed)


if __name__ == "__main__":
    unittest.main()
