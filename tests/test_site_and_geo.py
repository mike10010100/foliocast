"""Unit tests for geo.py, site_config.py, and version.py."""

import errno
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import geo
import site_config
import version

from tests import IsolatedConfigMixin


class TestGeoAndVersion(unittest.TestCase):
    def test_geo_calculations(self):
        self.assertAlmostEqual(
            geo.haversine_distance(40.74, -74.03, 40.74, -74.03), 0.0
        )
        d = geo.haversine_distance(40.744, -74.032, 40.750, -74.032)
        self.assertGreater(d, 600)
        self.assertLess(d, 750)
        ped = geo.pedestrian_distance(40.744, -74.032, 40.750, -74.032)
        self.assertEqual(ped, int(round(d * 1.25)))
        self.assertEqual(geo.calculate_walk_minutes(0), 0)
        self.assertEqual(geo.calculate_walk_minutes(10), 1)
        self.assertEqual(geo.calculate_walk_minutes(400), 5)

    def test_version_helper_and_fallback(self):
        self.assertTrue(len(version.get_version()) >= 5)
        with patch("builtins.open", side_effect=OSError("fail")):
            self.assertEqual(version.get_version(), "0.0.0")


class TestSiteConfig(IsolatedConfigMixin, unittest.TestCase):
    def test_default_site_config_and_display_region(self):
        cfg = site_config.default_site_config()
        self.assertEqual(cfg.version, 2)
        self.assertEqual(cfg.units, "imperial")
        self.assertIn(cfg.city, cfg.display_region)
        d = cfg.to_dict()
        self.assertEqual(d["version"], 2)
        self.assertEqual(d["units"], "imperial")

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
        self.assertEqual(zu.display_region, "Zürich, CH")

        only_city = site_config.SiteConfig(
            name="Solo",
            address="",
            city="Reykjavik",
            state="",
            country="",
            latitude=64.1,
            longitude=-21.9,
        )
        self.assertEqual(only_city.display_region, "Reykjavik")
        only_name = site_config.SiteConfig(
            name="Solo",
            address="",
            city="",
            state="",
            country="",
            latitude=64.1,
            longitude=-21.9,
        )
        self.assertEqual(only_name.display_region, "Solo")

    def test_parse_site_config_validation_errors(self):
        for bad in (
            "not-a-dict",
            {"version": 1},
            {"latitude": 99.0},
            {"longitude": -200.0},
            {"latitude": True},
            {"latitude": "nope"},
            {"latitude": float("nan")},
            {"timezone": "Mars/Olympus"},
            {"units": "kelvin"},
            {"name": 123},
            {"name": "   "},
            {"city": "x" * 200},
            {"unknown_field": 1},
        ):
            with self.assertRaises(site_config.SiteConfigError, msg=f"bad={bad!r}"):
                site_config.parse_site_config(bad)  # type: ignore[arg-type]

    def test_env_overrides(self):
        base = site_config.default_site_config()
        overridden, warns = site_config.apply_env_overrides(
            base,
            env={
                "FOLIOCAST_SITE_NAME": "Boston Back Bay",
                "FOLIOCAST_SITE_ADDRESS": "100 Dartmouth St",
                "FOLIOCAST_SITE_CITY": "Boston",
                "FOLIOCAST_SITE_STATE": "MA",
                "FOLIOCAST_SITE_COUNTRY": "US",
                "FOLIOCAST_SITE_LATITUDE": "42.3503",
                "FOLIOCAST_SITE_LONGITUDE": "-71.0765",
                "FOLIOCAST_SITE_TIMEZONE": "America/New_York",
                "FOLIOCAST_SITE_UNITS": "metric",
            },
        )
        self.assertEqual(warns, [])
        self.assertEqual(overridden.name, "Boston Back Bay")
        self.assertEqual(overridden.city, "Boston")
        self.assertEqual(overridden.units, "metric")
        self.assertAlmostEqual(overridden.latitude, 42.3503)
        self.assertAlmostEqual(overridden.longitude, -71.0765)

        _, warns2 = site_config.apply_env_overrides(
            base,
            env={
                "FOLIOCAST_SITE_LATITUDE": "999",
                "FOLIOCAST_SITE_LONGITUDE": "bad",
                "FOLIOCAST_SITE_TIMEZONE": "Mars/Phobos",
                "FOLIOCAST_SITE_UNITS": "furlong",
            },
        )
        self.assertEqual(len(warns2), 4)

    def test_store_save_reload_reset_and_readonly_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "site.json")
            store = site_config.SiteConfigStore(path=path, env={})
            gen0 = store.generation
            self.assertEqual(store.source, "built-in defaults")

            saved, warns = store.save_config(
                {
                    "version": 2,
                    "name": "London King's Cross",
                    "city": "London",
                    "state": "",
                    "country": "GB",
                    "latitude": 51.5308,
                    "longitude": -0.1238,
                    "timezone": "Europe/London",
                    "units": "metric",
                }
            )
            self.assertEqual(warns, [])
            self.assertEqual(saved.city, "London")
            self.assertGreater(store.generation, gen0)

            # Hot-reload on external file change
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            raw["city"] = "Cambridge"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(raw, f)
            store._stamp = object()
            reloaded = store.get()
            self.assertEqual(reloaded.city, "Cambridge")

            # Corrupt file falls back to defaults with error recorded
            with open(path, "w", encoding="utf-8") as f:
                f.write("{corrupt")
            store._stamp = object()
            fallback = store.get()
            self.assertEqual(fallback.version, 2)
            self.assertTrue(bool(store.error))

            # load_site_config directly on invalid JSON raises SiteConfigError
            with self.assertRaises(site_config.SiteConfigError):
                site_config.load_site_config(path, env={})

            # Reset to default
            rst, _ = store.reset_to_default()
            self.assertEqual(rst.city, site_config.default_site_config().city)

            # Read-only primary path falls back to cache dir
            ro_err = OSError(errno.EROFS, "read-only fs")
            ro_store = site_config.SiteConfigStore(
                path=os.path.join(td, "ro", "site.json"), env={}
            )
            orig_open = open

            def fake_open(p, *a, **kw):
                mode = str(a[0]) if a else str(kw.get("mode", ""))
                if "/ro/" in str(p) and "w" in mode:
                    raise ro_err
                return orig_open(p, *a, **kw)

            with patch("builtins.open", side_effect=fake_open):
                ro_store.save_config(site_config.default_site_config().to_dict())
            self.assertEqual(
                ro_store.path, os.path.join(os.environ["CACHE_DIR"], "site.json")
            )

            # Non-RO storage error raises SiteStorageError
            with patch("builtins.open", side_effect=OSError(errno.ENOSPC, "no space")):
                with self.assertRaises(site_config.SiteStorageError):
                    store.save_config(site_config.default_site_config().to_dict())

            self.assertTrue(
                site_config._is_read_only_error(OSError(errno.EACCES, "denied"))
            )
            self.assertFalse(
                site_config._is_read_only_error(OSError(errno.ENOSPC, "full"))
            )

    def test_module_level_wrappers(self):
        cfg = site_config.get_site_config()
        self.assertEqual(cfg.version, 2)
        saved = site_config.save_site_config(
            {
                "version": 2,
                "name": "Paris Gare du Nord",
                "city": "Paris",
                "state": "IDF",
                "country": "FR",
                "latitude": 48.8809,
                "longitude": 2.3553,
                "timezone": "Europe/Paris",
                "units": "metric",
            }
        )
        self.assertEqual(saved.city, "Paris")
        rst = site_config.reset_site_config()
        self.assertEqual(rst.city, site_config.default_site_config().city)


if __name__ == "__main__":
    unittest.main()
