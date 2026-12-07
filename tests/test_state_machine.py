"""Unit tests for state_machine.py (v2 phases, windows, interactive view, policy header)."""

import errno
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import state_machine

from tests import IsolatedConfigMixin

NY = ZoneInfo("America/New_York")


class TestStateMachineV2(IsolatedConfigMixin, unittest.TestCase):
    def test_defaults_and_window_resolution(self):
        cfg = state_machine.default_config()
        self.assertEqual(cfg.to_dict()["version"], 2)
        self.assertEqual(cfg.default_phase, "offpeak")
        self.assertIn("peak", cfg.phases)
        self.assertEqual(
            cfg.phases["peak"].views,
            ("transit_bus", "transit_rail", "micromobility", "weather"),
        )

        # Weekday morning 08:30 -> peak, micromobility
        st_morn = state_machine.resolve(cfg, datetime(2026, 10, 12, 8, 30, tzinfo=NY))
        self.assertEqual(st_morn.phase, "peak")
        self.assertEqual(st_morn.view, "micromobility")
        self.assertEqual(st_morn.presentation, "interactive")
        self.assertFalse(st_morn.suspend)

        # Weekday evening 18:00 -> peak, transit_bus
        st_eve = state_machine.resolve(cfg, datetime(2026, 10, 12, 18, 0, tzinfo=NY))
        self.assertEqual(st_eve.phase, "peak")
        self.assertEqual(st_eve.view, "transit_bus")

        # Weekend daytime 14:00 -> offpeak, idle
        st_wknd = state_machine.resolve(cfg, datetime(2026, 10, 10, 14, 0, tzinfo=NY))
        self.assertEqual(st_wknd.phase, "offpeak")
        self.assertEqual(st_wknd.presentation, "idle")

        # Overnight 02:00 -> overnight, weather, dormant, suspend=True
        st_night = state_machine.resolve(cfg, datetime(2026, 10, 12, 2, 0, tzinfo=NY))
        self.assertEqual(st_night.phase, "overnight")
        self.assertEqual(st_night.view, "weather")
        self.assertEqual(st_night.presentation, "dormant")
        self.assertTrue(st_night.suspend)

        # interactive=True promotes overnight view to interaction_view ("transit_bus")
        # and enables realtime arrivals so waking at night shows live data
        st_night_int = state_machine.resolve(
            cfg, datetime(2026, 10, 12, 2, 0, tzinfo=NY), interactive=True
        )
        self.assertEqual(st_night_int.view, "transit_bus")
        self.assertEqual(st_night_int.presentation, "interactive")
        self.assertTrue(st_night_int.realtime)
        self.assertFalse(st_night_int.suspend)
        self.assertFalse(st_night.realtime)

    def test_policy_header_v2_and_transitions(self):
        cfg = state_machine.default_config()
        now = datetime(2026, 10, 12, 8, 30, tzinfo=NY)
        st = state_machine.resolve(cfg, now)
        hdr = state_machine.format_policy_header(st, cfg)
        self.assertTrue(hdr.startswith("v=2;"))
        self.assertIn("phase=peak", hdr)
        self.assertIn("suspend=0", hdr)
        self.assertIn("views=micromobility,transit_bus,transit_rail,weather", hdr)
        self.assertLessEqual(len(hdr), state_machine.MAX_POLICY_LEN)

        # Up to 5 views are accepted; 6 views are rejected
        with patch.object(
            state_machine,
            "_known_views",
            return_value={
                "transit_bus",
                "transit_rail",
                "micromobility",
                "weather",
                "custom_five",
                "custom_six",
            },
        ):
            cfg_five = state_machine.parse_config(
                {
                    "version": 2,
                    "default_phase": "peak",
                    "windows": [],
                    "phases": {
                        "peak": {
                            "views": [
                                "transit_bus",
                                "transit_rail",
                                "micromobility",
                                "weather",
                                "custom_five",
                            ]
                        }
                    },
                }
            )
            self.assertEqual(len(cfg_five.phases["peak"].views), 5)
            with self.assertRaises(state_machine.ConfigError):
                state_machine.parse_config(
                    {
                        "version": 2,
                        "default_phase": "peak",
                        "windows": [],
                        "phases": {
                            "peak": {
                                "views": [
                                    "transit_bus",
                                    "transit_rail",
                                    "micromobility",
                                    "weather",
                                    "custom_five",
                                    "custom_six",
                                ]
                            }
                        },
                    }
                )

        note = state_machine.phase_note(
            cfg, "idle", datetime(2026, 10, 12, 13, 0, tzinfo=NY)
        )
        self.assertTrue(len(note) > 0)
        note_int = state_machine.phase_note(cfg, "interactive", now)
        self.assertEqual(note_int, "")
        self.assertIn("8:30 AM", state_machine.render_note("Sleeping {until}", now))
        self.assertEqual(
            state_machine.render_note("Sleeping {until}", None), "Sleeping later"
        )

        upcoming = state_machine.upcoming_transitions(
            cfg, now, horizon=timedelta(hours=24)
        )
        self.assertTrue(len(upcoming) >= 1)

    def test_parse_config_validation_and_explicit_phases_replacement(self):
        with self.assertRaises(state_machine.ConfigError):
            state_machine.parse_config({"version": 1})

        # Explicit phases replaces defaults cleanly + midnight wraparound window + explicit days list
        custom = {
            "version": 2,
            "default_phase": "day",
            "phases": {
                "day": {
                    "poll_interval": 120,
                    "presentation": "interactive",
                    "lighting": {"brightness": 4, "warmth": 8},
                    "realtime": True,
                    "suspend": False,
                    "view": "transit_rail",
                    "views": ["transit_rail", "weather"],
                    "status_note": "Day {until}",
                },
                "night": {
                    "poll_interval": 1800,
                    "presentation": "dormant",
                    "lighting": {"brightness": 0, "warmth": 0},
                    "realtime": False,
                    "suspend": True,
                    "view": "weather",
                    "views": ["weather"],
                },
            },
            "windows": [
                {
                    "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                    "start": "22:00",
                    "end": "06:00",
                    "phase": "night",
                },
                {
                    "days": ["mon", "tue", "wed"],
                    "start": "06:00",
                    "end": "22:00",
                    "phase": "day",
                },
            ],
            "interaction": {
                "session_timeout": 60,
                "fast_poll_hold": 300,
                "hold": 1200,
                "session_lighting": {"brightness": 6, "warmth": 10},
            },
        }
        cfg = state_machine.parse_config(custom)
        self.assertEqual(sorted(cfg.phases.keys()), ["day", "night"])
        self.assertEqual(cfg.to_dict()["version"], 2)
        # Midnight wrap window matches 23:00 and 01:00
        self.assertEqual(
            state_machine.resolve(cfg, datetime(2026, 10, 12, 23, 0, tzinfo=NY)).phase,
            "night",
        )
        self.assertEqual(
            state_machine.resolve(cfg, datetime(2026, 10, 13, 1, 0, tzinfo=NY)).phase,
            "night",
        )

        for bad in (
            "not-dict",
            {"version": 2, "unknown": 1},
            {"version": 2, "default_phase": "missing_phase"},
            {"version": 2, "phases": {}},
            {"version": 2, "phases": "not-dict"},
            {"version": 2, "phases": {"BadName": {"poll_interval": 60}}},
            {"version": 2, "phases": {"peak": {"poll_interval": True}}},
            {"version": 2, "phases": {"peak": {"poll_interval": 5}}},
            {"version": 2, "phases": {"peak": {"presentation": "hologram"}}},
            {"version": 2, "phases": {"peak": {"realtime": "yes"}}},
            {"version": 2, "phases": {"peak": {"status_note": "x" * 200}}},
            {"version": 2, "phases": {"peak": {"lighting": {"brightness": 99}}}},
            {"version": 2, "phases": {"peak": {"views": []}}},
            {"version": 2, "phases": {"peak": {"views": ["unknown_v"]}}},
            {"version": 2, "windows": "not-list"},
            {
                "version": 2,
                "windows": [
                    {
                        "days": "funday",
                        "start": "07:00",
                        "end": "09:00",
                        "phase": "peak",
                    }
                ],
            },
            {
                "version": 2,
                "windows": [
                    {"days": [], "start": "07:00", "end": "09:00", "phase": "peak"}
                ],
            },
            {
                "version": 2,
                "windows": [
                    {"days": "mon", "start": "25:00", "end": "09:00", "phase": "peak"}
                ],
            },
            {
                "version": 2,
                "windows": [
                    {"days": "mon", "start": "09:00", "end": "09:00", "phase": "peak"}
                ],
            },
            {
                "version": 2,
                "windows": [
                    {"days": "mon", "start": "07:00", "end": "09:00", "phase": "nope"}
                ],
            },
            {
                "version": 2,
                "windows": [
                    {
                        "days": "mon",
                        "start": "07:00",
                        "end": "09:00",
                        "phase": "peak",
                        "view": "unknown_view",
                    }
                ],
            },
            {"version": 2, "interaction": {"session_timeout": 1}},
            {"version": 2, "interaction": {"fast_poll_hold": 99999}},
            {"version": 2, "interaction": {"hold": 99999}},
            {"version": 2, "interaction": "not-dict"},
            {"version": 2, "phases": {"peak": {"interaction_view": "unknown_view"}}},
            {"version": 2, "phases": {"peak": {"lighting": "not-dict"}}},
            {"version": 2, "phases": {"peak": {"lighting": {"warmth": -1}}}},
            {"version": 2, "phases": {"peak": {"views": "not-list"}}},
            {
                "version": 2,
                "windows": [
                    {
                        "days": ["mon"],
                        "start": "07:00",
                        "end": "09:00",
                        "phase": "peak",
                        "views": ["unknown_v"],
                    }
                ],
            },
            {
                "version": 2,
                "windows": [
                    {
                        "days": ["mon"],
                        "start": "07:00",
                        "end": "09:00",
                        "phase": "peak",
                        "interaction_view": "unknown_v",
                    }
                ],
            },
        ):
            with self.assertRaises(
                state_machine.ConfigError, msg=f"expected error for {bad}"
            ):
                state_machine.parse_config(bad)  # type: ignore[arg-type]

    def test_env_overrides_and_config_store(self):
        base = state_machine.default_config()
        over, warns = state_machine.apply_env_overrides(
            base,
            env={
                "FORCE_PHASE": "peak",
                "FORCE_FAST_POLL": "1",
            },
        )
        self.assertEqual(warns, [])
        self.assertEqual(over.force_phase, "peak")
        self.assertTrue(over.force_fast_poll)

        _, warns2 = state_machine.apply_env_overrides(
            base, env={"FORCE_PHASE": "bogus"}
        )
        self.assertEqual(len(warns2), 1)

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "schedule.json")
            store = state_machine.ConfigStore(path=path, env={})
            st = store.resolve(
                datetime(2026, 10, 12, 2, 0, tzinfo=NY), interactive=True
            )
            self.assertEqual(st.presentation, "interactive")

            store.set_override(force_phase="peak", force_fast_poll=True)
            st_forced = store.resolve(datetime(2026, 10, 12, 2, 0, tzinfo=NY))
            self.assertEqual(st_forced.phase, "peak")
            self.assertEqual(st_forced.poll_interval, 60)
            with self.assertRaises(state_machine.ConfigError):
                store.set_override(force_phase="nonexistent")
            store.clear_override()

            saved, _ = store.save_config(state_machine.default_config().to_dict())
            self.assertEqual(saved.to_dict()["version"], 2)
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["version"], 2)

            # Corrupt file triggers fallback to defaults
            with open(path, "w", encoding="utf-8") as f:
                f.write("{bad")
            store._stamp = object()
            self.assertEqual(store.get().default_phase, "offpeak")
            self.assertTrue(bool(store.error))

            # Reset to default
            store.reset_to_default()

            # Read-only fallback
            ro_store = state_machine.ConfigStore(
                path=os.path.join(td, "ro", "schedule.json"), env={}
            )
            orig_open = open

            def fake_open(p, *a, **kw):
                mode = str(a[0]) if a else str(kw.get("mode", ""))
                if "/ro/" in str(p) and "w" in mode:
                    raise OSError(errno.EROFS, "ro")
                return orig_open(p, *a, **kw)

            with patch("builtins.open", side_effect=fake_open):
                ro_store.save_config(state_machine.default_config().to_dict())
            self.assertEqual(
                ro_store.path, os.path.join(os.environ["CACHE_DIR"], "schedule.json")
            )

            # Clear override via keyword and stale override cleanup
            store.set_override(force_phase="peak")
            store.set_override(force_phase="clear")
            self.assertEqual(store.get().force_phase, "")
            store._override_phase = "removed_phase"
            self.assertEqual(store.get().force_phase, "")

            # phase_note for non-current presentation (dormant note queried during peak)
            cfg_def = state_machine.default_config()
            note_dormant = state_machine.phase_note(
                cfg_def, "dormant", datetime(2026, 10, 12, 8, 30, tzinfo=NY)
            )
            self.assertIn("SLEEPING", note_dormant)
            self.assertEqual(
                state_machine.phase_note(
                    cfg_def, "nonexistent", datetime(2026, 10, 12, 8, 30, tzinfo=NY)
                ),
                "",
            )

        rep = state_machine.get_schedule_report(
            datetime(2026, 10, 12, 8, 30, tzinfo=NY)
        )
        self.assertEqual(rep["current"]["phase"], "peak")
        self.assertTrue(rep["policy_header"].startswith("v=2;"))
        self.assertTrue(state_machine.get_policy_header().startswith("v=2;"))

        # Empty-windows schedule has no transitions
        empty_cfg = state_machine.parse_config(
            {
                "version": 2,
                "default_phase": "offpeak",
                "windows": [],
            }
        )
        self.assertIsNone(
            state_machine.next_transition(
                empty_cfg, datetime(2026, 10, 12, 8, 30, tzinfo=NY)
            )
        )
        self.assertEqual(
            state_machine.upcoming_transitions(
                empty_cfg, datetime(2026, 10, 12, 8, 30, tzinfo=NY), timedelta(hours=24)
            ),
            [],
        )
        # Policy header stays within MAX_POLICY_LEN even with very long views list
        big_st = state_machine.ResolvedState(
            phase="peak",
            poll_interval=60,
            presentation="interactive",
            status_note="",
            lighting=state_machine.Lighting(8, 12),
            realtime=True,
            suspend=False,
            view="transit_bus",
            until=datetime(2026, 10, 12, 9, 30, tzinfo=NY),
            views=tuple(f"custom_dashboard_view_name_{i:02d}" for i in range(30)),
            interaction_view=None,
        )
        big_hdr = state_machine.format_policy_header(big_st, empty_cfg)
        self.assertLessEqual(len(big_hdr), state_machine.MAX_POLICY_LEN)
        self.assertTrue(big_hdr.startswith("v=2;"))

        # load_config error handling on missing & bad file
        with tempfile.TemporaryDirectory() as td2:
            bad_p = os.path.join(td2, "bad.json")
            with open(bad_p, "w", encoding="utf-8") as f:
                f.write('{"version": 1}')
            with self.assertRaises(state_machine.ConfigError):
                state_machine.load_config(bad_p, env={})
            with open(bad_p, "w", encoding="utf-8") as f:
                f.write("{not-json")
            with self.assertRaises(state_machine.ConfigError):
                state_machine.load_config(bad_p, env={})


if __name__ == "__main__":
    unittest.main()
