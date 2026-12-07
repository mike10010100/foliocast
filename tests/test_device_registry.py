"""Unit tests for device_registry.py."""

import os
import tempfile
import unittest
from unittest.mock import patch

import device_registry
from device_registry import (
    DeviceRegistry,
    get_device_registry,
    reset_device_registry,
    sanitize_client_id,
)


class TestDeviceRegistry(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.reg = DeviceRegistry(max_devices=4)

    def tearDown(self):
        self._td.cleanup()

    def test_sanitize_client_id(self):
        self.assertEqual(sanitize_client_id(None), "default")
        self.assertEqual(sanitize_client_id("  "), "default")
        self.assertEqual(sanitize_client_id("../evil/path"), "evilpath")
        self.assertEqual(sanitize_client_id("kindle-pw5_01"), "kindle-pw5_01")
        self.assertEqual(sanitize_client_id("$$$"), "default")
        self.assertEqual(len(sanitize_client_id("a" * 100)), 64)

    def test_telemetry_online_and_canonical_to_dict(self):
        rec = self.reg.update_telemetry(
            "kindle-1",
            battery=82,
            charging=True,
            client_version="2.0.0",
            firmware_version="5.16.2",
            client_mode="sleep-suspend",
            remote_ip="192.168.1.50",
            panel_width=1648,
            panel_height=1236,
            poll_interval=60,
        )
        with patch("time.time", return_value=rec.last_seen + 30):
            self.assertTrue(rec.is_online(poll_interval=60))
        with patch("time.time", return_value=rec.last_seen + 1000):
            self.assertFalse(rec.is_online(poll_interval=60))
        with patch("time.time", return_value=rec.last_seen + 10):
            d = rec.to_dict(poll_interval=60)
        self.assertEqual(d["client_id"], "kindle-1")
        self.assertEqual(d["battery"], 82)
        self.assertTrue(d["charging"])
        self.assertEqual(d["panel_width"], 1648)
        self.assertEqual(d["panel_height"], 1236)
        self.assertTrue(d["online"])
        self.assertNotIn("battery_pct", d)
        self.assertNotIn("firmware", d)
        self.assertNotIn("is_online", d)

    def test_per_device_stop_action_diag_mode(self):
        self.reg.get_or_register("dev-a")
        self.reg.get_or_register("dev-b")

        self.reg.set_stopped("dev-a", True)
        self.assertTrue(self.reg.is_stopped("dev-a"))
        self.assertFalse(self.reg.is_stopped("dev-b"))

        self.reg.set_stopped("all", True)
        self.assertTrue(self.reg.is_stopped("dev-b"))
        self.assertTrue(self.reg.is_stopped("dev-c"))
        self.reg.set_stopped("all", False)
        self.assertFalse(self.reg.is_stopped("dev-a"))

        self.reg.set_action("dev-a", "restart")
        self.assertEqual(self.reg.get_pending_action("dev-a"), "restart")
        self.assertEqual(self.reg.pop_action("dev-a"), "restart")
        self.assertEqual(self.reg.pop_action("dev-a"), "")
        self.assertEqual(self.reg.pop_action("dev-b"), "")

        self.reg.set_action("all", "reboot")
        self.assertEqual(self.reg.get_pending_action("all"), "reboot")
        self.assertEqual(self.reg.pop_action("dev-a"), "reboot")
        self.assertEqual(self.reg.pop_action("dev-b"), "reboot")

        self.reg.set_diag("dev-b", "probe:probe-lipc")
        self.assertEqual(self.reg.pop_diag("dev-b"), "probe:probe-lipc")
        self.assertEqual(self.reg.pop_diag("dev-a"), "")
        self.reg.set_diag("all", "full")
        self.assertEqual(self.reg.pop_diag("dev-a"), "full")

        self.reg.set_mode("dev-a", "sleep")
        self.assertEqual(self.reg.get_pending_mode("dev-a"), "sleep")
        self.assertEqual(
            self.reg.get_pending_mode("dev-b"), self.reg.default_target_mode
        )
        self.reg.set_mode("all", "oneshot")
        self.assertEqual(self.reg.get_pending_mode("all"), "oneshot")
        self.assertEqual(self.reg.get_pending_mode("dev-b"), "oneshot")
        self.assertEqual(self.reg.get_pending_mode("unknown-dev"), "")

        # Targeted ops auto-register unknown clients cleanly
        self.reg.set_stopped("dev-new", True)
        self.assertTrue(self.reg.is_stopped("dev-new"))
        self.assertIsNone(self.reg.get_device("never-registered"))

    def test_eviction_uses_poll_interval_liveness_and_lru_fallback(self):
        for i in range(4):
            rec = self.reg.get_or_register(f"dev-{i}", poll_interval=60)
            rec.last_seen = 100.0 + i

        d0 = self.reg.get_device("dev-0")
        assert d0 is not None
        d0.last_seen = 950.0
        d1 = self.reg.get_device("dev-1")
        assert d1 is not None
        d1.last_seen = 1.0  # clearly offline

        with patch("time.time", return_value=1000.0):
            self.reg.get_or_register("dev-new", poll_interval=60)

        self.assertIsNotNone(self.reg.get_device("dev-0"))
        self.assertIsNone(self.reg.get_device("dev-1"))
        self.assertIsNotNone(self.reg.get_device("dev-new"))

        # When ALL devices are online, evict the oldest last_seen
        for idx, rec in enumerate(self.reg.list_devices()):
            rec.last_seen = 990.0 + idx
        with patch("time.time", return_value=1000.0):
            self.reg.get_or_register("dev-all-online", poll_interval=300)
        self.assertEqual(len(self.reg.list_devices()), 4)

    def test_diagnostics_persistence_and_logs(self):
        self.reg.save_diagnostics(
            "dev-a",
            "=== DIAGNOSTICS ===",
            self._td.name,
            structured={"battery": 75, "mode": "sleep"},
        )
        text, structured, ts = self.reg.get_latest_diagnostics("dev-a")
        self.assertEqual(text, "=== DIAGNOSTICS ===")
        self.assertEqual(structured["battery"], 75)
        self.assertGreater(ts, 0)
        self.assertTrue(
            os.path.exists(
                os.path.join(self._td.name, "devices", "dev-a", "diagnostics.txt")
            )
        )
        self.assertTrue(
            os.path.exists(
                os.path.join(self._td.name, "devices", "dev-a", "diagnostics.json")
            )
        )

        # Default fallback picks most recently seen device with diagnostics
        text_any, _, _ = self.reg.get_latest_diagnostics()
        self.assertEqual(text_any, "=== DIAGNOSTICS ===")
        text_none, struct_none, ts_none = self.reg.get_latest_diagnostics("nonexistent")
        self.assertEqual((text_none, struct_none, ts_none), ("", {}, 0.0))

        # Oversized diag text gets truncated safely
        self.reg.save_diagnostics(
            "dev-a", "X" * (device_registry.MAX_DIAG_FILE_SIZE + 50), self._td.name
        )

        # Log appending & in-place tail truncation when exceeding MAX_LOG_FILE_SIZE
        self.reg.append_log("dev-a", "line 1\nline 2", self._td.name)
        log_path = os.path.join(self._td.name, "devices", "dev-a", "client.log")
        self.assertTrue(os.path.exists(log_path))
        with patch.object(device_registry, "MAX_LOG_FILE_SIZE", 10):
            self.reg.append_log("dev-a", "a\nb\nc\nd\ne\n", self._td.name)
            self.assertTrue(os.path.exists(log_path))

        # I/O failure does not raise
        with patch("os.makedirs", side_effect=OSError("ro")):
            self.reg.append_log("dev-a", "ignored", "/nonexistent/ro")
            self.reg.save_diagnostics("dev-a", "ignored", "/nonexistent/ro")

        self.assertEqual(len(self.reg.list_devices()), 1)
        self.reg.clear()
        self.assertEqual(self.reg.list_devices(), [])

    def test_pr2_resume_after_global_stop_liveness_snapshot_and_disk_diag_reload(self):
        # Per-device resume works even while global_stopped is True
        self.reg.get_or_register("k1")
        self.reg.get_or_register("k2")
        self.reg.set_stopped("all", True)
        self.assertTrue(self.reg.is_stopped("k1"))
        self.assertTrue(self.reg.is_stopped("k2"))
        self.assertTrue(self.reg.is_stopped("k-new"))

        self.reg.set_stopped("k1", False)
        self.assertFalse(self.reg.is_stopped("k1"))
        self.assertTrue(self.reg.is_stopped("k2"))
        self.assertTrue(self.reg.is_stopped("k-new"))

        # Newly registered device while global_stopped inherits stopped=True
        rec_new = self.reg.get_or_register("k-new")
        self.assertTrue(rec_new.stopped)
        self.assertTrue(self.reg.is_stopped("k-new"))

        # Liveness uses max(poll_interval, last_poll_interval) across offpeak->peak transitions
        rec = self.reg.update_telemetry("k1", poll_interval=600)
        with patch("time.time", return_value=rec.last_seen + 500):
            # Current schedule is peak (60s), but device slept for 600s -> still online!
            self.assertTrue(rec.is_online(poll_interval=60))

        # Thread-safe snapshot dicts
        snaps = self.reg.list_devices_dicts(poll_interval=60)
        self.assertTrue(any(d["client_id"] == "k1" for d in snaps))

        # Persisted diagnostics survive registry restart via cache_dir fallback
        self.reg.save_diagnostics(
            "k1",
            "=== PERSISTED ===",
            self._td.name,
            structured={"battery": 91},
        )
        fresh = DeviceRegistry(max_devices=2)
        txt, data, ts = fresh.get_latest_diagnostics("k1", cache_dir=self._td.name)
        self.assertEqual(txt, "=== PERSISTED ===")
        self.assertEqual(data["battery"], 91)
        self.assertGreater(ts, 0)
        txt_any, _, _ = fresh.get_latest_diagnostics("", cache_dir=self._td.name)
        self.assertEqual(txt_any, "=== PERSISTED ===")

        # Eviction removes stale on-disk device directory when cache_dir is known
        fresh.save_diagnostics("d1", "diag1", self._td.name)
        fresh.save_diagnostics("d2", "diag2", self._td.name)
        d1 = fresh.get_device("d1")
        assert d1 is not None
        d1.last_seen = 1.0
        d2 = fresh.get_device("d2")
        assert d2 is not None
        d2.last_seen = 9999999999.0
        fresh.get_or_register("d3", poll_interval=60)
        self.assertFalse(os.path.exists(os.path.join(self._td.name, "devices", "d1")))

    def test_singleton_lifecycle(self):
        r1 = get_device_registry()
        r2 = get_device_registry()
        self.assertIs(r1, r2)
        r3 = reset_device_registry()
        self.assertIsNot(r1, r3)


if __name__ == "__main__":
    unittest.main()
