"""Full HTTP integration, Web UI, CRUD, and concurrency tests for server.py & web_ui.py."""

import concurrent.futures
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from unittest.mock import patch

import web_ui
from device_registry import get_device_registry

import server
from server import DashboardHandler
from tests import IsolatedConfigMixin, http_get, http_request


class TestServerHTTPV2(IsolatedConfigMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._orig_token = server.CONTROL_TOKEN
        server.CONTROL_TOKEN = "http-test-tok"
        server.invalidate_render_cache()
        self.httpd = server.FolioCastHTTPServer(("127.0.0.1", 0), DashboardHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        server.CONTROL_TOKEN = self._orig_token
        server.invalidate_render_cache()
        super().tearDown()

    def _auth_hdrs(self, extra=None):
        h = {"X-FolioCast-Token": "http-test-tok", "Content-Type": "application/json"}
        if extra:
            h.update(extra)
        return h

    def test_helpers_token_and_diag_parsers(self):
        self.assertEqual(
            server.parse_diag_battery("battery_level=72 charging=true"), (72, True)
        )
        self.assertEqual(
            server.parse_diag_battery("battery_level=45 charging=false"), (45, False)
        )
        self.assertEqual(server.parse_diag_battery("no battery"), (None, None))
        self.assertEqual(
            server.parse_diag_versions(
                "=== DIAGNOSTICS v2.0.0 ===\n  /etc/prettyversion.txt:\n    Kindle 5.16.2"
            ),
            ("2.0.0", "Kindle 5.16.2"),
        )

        with patch.dict("os.environ", {"FOLIOCAST_CONTROL_TOKEN": "env-tok-1"}):
            self.assertEqual(server.init_control_token(), "env-tok-1")
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(
                "os.environ", {"FOLIOCAST_CONTROL_TOKEN": "", "CACHE_DIR": td}
            ):
                tok1 = server.init_control_token()
                tok2 = server.init_control_token()
                self.assertEqual(tok1, tok2)
                self.assertTrue(os.path.exists(os.path.join(td, "control_token")))

    def test_web_ui_and_healthz_and_404s(self):
        st, hdrs, body = http_get(self.port, "/")
        self.assertEqual(st, 200)
        html = body.decode("utf-8")
        self.assertIn("FolioCast", html)
        self.assertIn("X-FolioCast-Token", html)
        self.assertIn(
            f'<link rel="icon" type="image/svg+xml" href="{web_ui.FAVICON_DATA_URI}">',
            html,
        )
        decoded_svg = urllib.parse.unquote(
            web_ui.FAVICON_DATA_URI.removeprefix("data:image/svg+xml,")
        )
        self.assertEqual(decoded_svg, web_ui.FAVICON_SVG)
        self.assertTrue(decoded_svg.startswith("<svg "))
        self.assertTrue(decoded_svg.endswith("</svg>"))
        self.assertIn("Content-Security-Policy", hdrs)
        self.assertIn("img-src 'self' data:", hdrs["Content-Security-Policy"])

        st_h, _, body_h = http_get(self.port, "/healthz")
        self.assertEqual(st_h, 200)
        hz = json.loads(body_h)
        self.assertEqual(hz["status"], "ok")
        self.assertEqual(hz["service"], "foliocast")

        self.assertEqual(http_get(self.port, "/unknown-route")[0], 404)
        self.assertEqual(
            http_request("POST", self.port, "/unknown-route", body=b"{}")[0], 404
        )
        self.assertEqual(http_request("DELETE", self.port, "/unknown-route")[0], 404)

        # Unauthorized 403 checks across all control endpoints
        for method, path, payload in (
            ("GET", "/devices", None),
            ("GET", "/mode", None),
            ("GET", "/action", None),
            ("GET", "/diag", None),
            ("DELETE", "/api/feeds/weather", None),
            ("POST", "/api/site", b"{}"),
            ("POST", "/api/feeds", b"{}"),
            ("POST", "/mode", b'{"mode":"sleep"}'),
            ("POST", "/action", b'{"action":"restart"}'),
            ("POST", "/diag/request", b'{"level":"1"}'),
            ("POST", "/diag/probe", b'{"probe":"probe-lipc"}'),
            ("POST", "/schedule", b'{"action":"reset"}'),
            ("POST", "/dashboards", b"{}"),
        ):
            st_u, _, _ = http_request(method, self.port, path, body=payload)
            self.assertEqual(st_u, 403, f"expected 403 for {method} {path}")

        # Missing diagnostics / binary / manifest -> 404
        self.assertEqual(
            http_get(self.port, "/diag", headers=self._auth_hdrs())[0], 404
        )
        with patch("server.get_valid_manifest", return_value=None):
            self.assertEqual(http_get(self.port, "/foliocast-arm.manifest")[0], 404)
        with patch("server.load_binary", return_value=None):
            self.assertEqual(http_get(self.port, "/foliocast-arm")[0], 404)

    def test_site_feeds_schedule_and_dashboards_crud(self):
        # GET /api/site
        st, _, body = http_get(self.port, "/api/site")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["site"]["version"], 2)

        # POST /api/site (update to Zürich metric, then reset)
        zu_payload = json.dumps(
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
        ).encode("utf-8")
        st_p, _, body_p = http_request(
            "POST", self.port, "/api/site", headers=self._auth_hdrs(), body=zu_payload
        )
        self.assertEqual(st_p, 200)
        self.assertEqual(json.loads(body_p)["site"]["city"], "Zürich")

        st_srst, _, _ = http_request(
            "POST",
            self.port,
            "/api/site",
            headers=self._auth_hdrs(),
            body=b'{"action":"reset"}',
        )
        self.assertEqual(st_srst, 200)

        # Invalid JSON & invalid config -> 400
        self.assertEqual(
            http_request(
                "POST", self.port, "/api/site", headers=self._auth_hdrs(), body=b"{bad"
            )[0],
            400,
        )
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/api/site",
                headers=self._auth_hdrs(),
                body=b'{"latitude": 999}',
            )[0],
            400,
        )
        self.assertEqual(
            http_request(
                "POST", self.port, "/api/site", headers=self._auth_hdrs(), body=b"[]"
            )[0],
            400,
        )

        # GET /api/feeds & GET /api/feeds/<id>
        st_f, _, body_f = http_get(self.port, "/api/feeds")
        self.assertEqual(st_f, 200)
        self.assertIn("njt_rail", json.loads(body_f)["feeds"])

        st_f1, _, body_f1 = http_get(self.port, "/api/feeds/weather?mock=1")
        self.assertEqual(st_f1, 200)
        self.assertEqual(json.loads(body_f1)["id"], "weather")
        self.assertEqual(http_get(self.port, "/api/feeds/nope")[0], 404)

        # POST /api/feeds/<id> upsert + DELETE /api/feeds/<id>
        st_up, _, _ = http_request(
            "POST",
            self.port,
            "/api/feeds/office_sensor",
            headers=self._auth_hdrs(),
            body=json.dumps({"type": "static", "data": {"temp": "71"}}).encode("utf-8"),
        )
        self.assertEqual(st_up, 200)
        st_del, _, _ = http_request(
            "DELETE", self.port, "/api/feeds/office_sensor", headers=self._auth_hdrs()
        )
        self.assertEqual(st_del, 200)
        self.assertEqual(
            http_request(
                "DELETE",
                self.port,
                "/api/feeds/office_sensor",
                headers=self._auth_hdrs(),
            )[0],
            400,
        )

        # POST /api/feeds bulk save + invalid feed 400
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/api/feeds",
                headers=self._auth_hdrs(),
                body=json.dumps(
                    {"version": 2, "feeds": {"weather": {"type": "open_meteo"}}}
                ).encode(),
            )[0],
            200,
        )
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/api/feeds",
                headers=self._auth_hdrs(),
                body=b'{"version": 1, "feeds": {}}',
            )[0],
            400,
        )

        # Schedule GET + POST override/clear/reset/save/error
        self.assertEqual(http_get(self.port, "/schedule")[0], 403)
        st_sc, _, body_sc = http_get(self.port, "/schedule", headers=self._auth_hdrs())
        self.assertEqual(st_sc, 200)
        sched_doc = json.loads(body_sc)
        self.assertIn("policy_header", sched_doc)

        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/schedule",
                headers=self._auth_hdrs(),
                body=json.dumps(
                    {"action": "save", "config": sched_doc["config"]}
                ).encode(),
            )[0],
            200,
        )
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/schedule",
                headers=self._auth_hdrs(),
                body=b'{"action":"save","config":{"version":1}}',
            )[0],
            400,
        )

        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/schedule",
                headers=self._auth_hdrs(),
                body=b'{"action":"override","force_phase":"peak","force_fast_poll":"true"}',
            )[0],
            200,
        )
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/schedule",
                headers=self._auth_hdrs(),
                body=b'{"action":"clear_override"}',
            )[0],
            200,
        )
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/schedule",
                headers=self._auth_hdrs(),
                body=b'{"action":"reset"}',
            )[0],
            200,
        )
        self.assertEqual(
            http_request(
                "POST", self.port, "/schedule", headers=self._auth_hdrs(), body=b"{}"
            )[0],
            400,
        )

        # Dashboards GET / POST / data / PNG
        st_ds, _, body_ds = http_get(self.port, "/dashboards")
        self.assertEqual(st_ds, 200)
        ids = [d["id"] for d in json.loads(body_ds)["dashboards"]]
        self.assertIn("transit_bus", ids)
        self.assertIn("transit_rail", ids)

        self.assertEqual(http_get(self.port, "/dashboards/transit_rail")[0], 200)
        st_png, hdrs_png, body_png = http_get(
            self.port, "/dashboards/transit_rail.png?mock=1&w=800&h=600"
        )
        self.assertEqual(st_png, 200)
        self.assertEqual(hdrs_png.get("Content-Type"), "image/png")
        self.assertTrue(body_png.startswith(b"\x89PNG"))

        st_data, _, body_data = http_get(
            self.port, "/dashboards/transit_rail/data?mock=1"
        )
        self.assertEqual(st_data, 200)
        payload = json.loads(body_data)
        self.assertEqual(payload["id"], "transit_rail")
        self.assertIn("njt_rail", payload["observations"])

        self.assertEqual(
            http_get(self.port, "/dashboards/does_not_exist.png?mock=1")[0], 404
        )
        self.assertEqual(http_get(self.port, "/dashboards/does_not_exist")[0], 404)
        self.assertEqual(
            http_get(self.port, "/dashboards/transit_rail/unknown")[0], 404
        )

        # POST /dashboards/<id> creates custom dashboard
        custom_dash = {
            "title": "Test Note",
            "layout": {"type": "text_notice", "title": "Hi", "body": "World"},
        }
        st_cd, _, _ = http_request(
            "POST",
            self.port,
            "/dashboards/test_note_view",
            headers=self._auth_hdrs(),
            body=json.dumps(custom_dash).encode("utf-8"),
        )
        self.assertEqual(st_cd, 200)
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/dashboards/bad/nested",
                headers=self._auth_hdrs(),
                body=b"{}",
            )[0],
            404,
        )
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/dashboards/auto",
                headers=self._auth_hdrs(),
                body=json.dumps(custom_dash).encode("utf-8"),
            )[0],
            400,
        )
        # HEAD /dashboard.png & dormant + rotate=90
        self.assertEqual(
            http_request(
                "HEAD",
                self.port,
                "/dashboard.png?mock=1&kindle=pw5&rotate=90&present=dormant",
            )[0],
            200,
        )

    def test_browser_preview_does_not_pop_device_action_and_client_does(self):
        get_device_registry().update_telemetry("kindle-a", battery=90)
        http_request(
            "POST",
            self.port,
            "/action",
            headers=self._auth_hdrs(),
            body=b'{"action":"restart","client_id":"kindle-a"}',
        )
        http_request(
            "POST",
            self.port,
            "/diag/probe",
            headers=self._auth_hdrs(),
            body=b'{"probe":"probe-lipc","client_id":"kindle-a"}',
        )

        # Browser preview MUST NOT pop kindle-a's action/diag
        st_b, hdrs_b, _ = http_get(self.port, "/dashboard.png?mock=1&view=transit_bus")
        self.assertEqual(st_b, 200)
        self.assertNotIn("X-FolioCast-Action", hdrs_b)
        self.assertEqual(
            get_device_registry().get_pending_action("kindle-a"), "restart"
        )

        # Real device poll DOES pop action and diag once
        st_c, hdrs_c, _ = http_get(
            self.port,
            "/dashboard.png?mock=1&kindle=pw5&batt=88&charging=1&w=1648&h=1236",
            headers={
                "X-FolioCast-Client-ID": "kindle-a",
                "X-FolioCast-Client-Version": "2.0.0",
                "X-FolioCast-Firmware": "5.16.2",
                "X-FolioCast-Mode": "sleep-suspend",
            },
        )
        self.assertEqual(st_c, 200)
        self.assertEqual(hdrs_c.get("X-FolioCast-Action"), "restart")
        self.assertEqual(hdrs_c.get("X-FolioCast-Diag"), "probe:probe-lipc")
        self.assertEqual(get_device_registry().get_pending_action("kindle-a"), "")

        # Diagnostics JSON upload + GET /diag (text & json) + plain-text upload
        diag_json = json.dumps(
            {
                "client_version": "2.0.0",
                "firmware_version": "5.16.2",
                "mode": "sleep-suspend",
                "battery": 84,
                "charging": False,
                "panel_width": 1648,
                "panel_height": 1236,
                "report": "=== DIAGNOSTICS v2.0.0 ===\nbattery_level=84 charging=false\n",
            }
        ).encode("utf-8")
        st_d, _, _ = http_request(
            "POST",
            self.port,
            "/diag",
            headers={
                "Content-Type": "application/json",
                "X-FolioCast-Client-ID": "kindle-a",
            },
            body=diag_json,
        )
        self.assertEqual(st_d, 200)

        st_gd, _, body_gd = http_get(
            self.port, "/diag?client_id=kindle-a", headers=self._auth_hdrs()
        )
        self.assertEqual(st_gd, 200)
        self.assertIn(b"DIAGNOSTICS v2.0.0", body_gd)

        st_gdj, _, body_gdj = http_get(
            self.port, "/diag?client_id=kindle-a&format=json", headers=self._auth_hdrs()
        )
        self.assertEqual(st_gdj, 200)
        self.assertEqual(json.loads(body_gdj)["diagnostics"]["battery"], 84)

        # Plain-text diagnostics fallback
        st_dp, _, _ = http_request(
            "POST",
            self.port,
            "/diag",
            headers={"Content-Type": "text/plain", "X-FolioCast-Client-ID": "kindle-b"},
            body=b"=== DIAGNOSTICS v2.0.0 ===\nbattery_level=61 charging=true\n",
        )
        self.assertEqual(st_dp, 200)

        st_devs, _, body_devs = http_get(
            self.port, "/devices", headers=self._auth_hdrs()
        )
        self.assertEqual(st_devs, 200)
        devs = {d["client_id"]: d for d in json.loads(body_devs)["devices"]}
        self.assertEqual(devs["kindle-a"]["battery"], 84)
        self.assertEqual(devs["kindle-b"]["battery"], 61)

        # POST /log + POST /stop + POST /resume
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/log",
                headers={"X-FolioCast-Client-ID": "kindle-a"},
                body=b"boot ok\n",
            )[0],
            200,
        )
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/stop",
                headers=self._auth_hdrs(),
                body=b'{"client_id":"kindle-a"}',
            )[0],
            200,
        )
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/resume",
                headers=self._auth_hdrs(),
                body=b'{"client_id":"kindle-a"}',
            )[0],
            200,
        )

    def test_concurrent_dashboard_requests(self):
        def fetch_one(i):
            view = ("transit_bus", "transit_rail", "micromobility", "weather")[i % 4]
            return http_get(
                self.port,
                f"/dashboard.png?mock=1&view={view}&present=interactive",
                headers={"X-FolioCast-Client-ID": f"conc-{i}"},
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(fetch_one, range(12)))
        for st, _, body in results:
            self.assertEqual(st, 200)
            self.assertTrue(body.startswith(b"\x89PNG"))

    def test_favicon_ico_log_filtering_and_sigterm_handler(self):
        st, hdrs, body = http_get(self.port, "/favicon.ico")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Content-Type"), "image/svg+xml")
        self.assertEqual(body.decode("utf-8"), web_ui.FAVICON_SVG)

        # Verify log_message quiets 200 /healthz and idle keep-alive timeouts,
        # preserves status codes, and redacts query tokens.
        logged: list[str] = []

        class _DummyHandler:
            def address_string(self):
                return "127.0.0.1"

        dummy = _DummyHandler()
        with patch("builtins.print", side_effect=lambda s: logged.append(s)):
            DashboardHandler.log_message(
                dummy, '"%s" %s %s', "GET /healthz HTTP/1.1", "200", "42"
            )
            DashboardHandler.log_message(dummy, "Request timed out: %r", TimeoutError())
            DashboardHandler.log_message(
                dummy,
                '"%s" %s %s',
                "GET /dashboard.png?token=supersecret HTTP/1.1",
                "200",
                "1234",
            )
            DashboardHandler.log_message(
                dummy, '"%s" %s %s', "GET /healthz HTTP/1.1", "500", "0"
            )
        self.assertEqual(len(logged), 2)
        self.assertIn("200", logged[0])
        self.assertNotIn("supersecret", logged[0])
        self.assertIn("500", logged[1])

        # Verify SIGTERM installer wires clean shutdown
        import signal as _sig

        registered = {}
        with patch(
            "signal.signal", side_effect=lambda s, fn: registered.__setitem__(s, fn)
        ):
            server._install_shutdown_signals(self.httpd)
        self.assertIn(_sig.SIGTERM, registered)
        called = threading.Event()

        class _FakeHTTPD:
            def shutdown(self):
                called.set()

        with patch(
            "signal.signal", side_effect=lambda s, fn: registered.__setitem__(s, fn)
        ):
            server._install_shutdown_signals(_FakeHTTPD())
        registered[_sig.SIGTERM](_sig.SIGTERM, None)
        self.assertTrue(called.wait(timeout=2.0))

    def test_pr2_http_hardening_head_auth_redaction_and_validation(self):
        # 1. Unauthenticated POST MUST NOT register spoofed client_ids
        st_unauth, _, _ = http_request(
            "POST",
            self.port,
            "/stop",
            headers={"X-FolioCast-Client-ID": "spoofed-attacker"},
            body=b"{}",
        )
        self.assertEqual(st_unauth, 403)
        self.assertIsNone(get_device_registry().get_device("spoofed-attacker"))

        # 2. HEAD /dashboard.png MUST NOT pop queued action/diag
        http_request(
            "POST",
            self.port,
            "/action",
            headers=self._auth_hdrs(),
            body=b'{"action":"restart","client_id":"head-kindle"}',
        )
        http_request(
            "POST",
            self.port,
            "/diag/request",
            headers=self._auth_hdrs(),
            body=b'{"level":"quick","client_id":"head-kindle"}',
        )
        st_head, hdrs_head, _ = http_request(
            "HEAD",
            self.port,
            "/dashboard.png?mock=1",
            headers={"X-FolioCast-Client-ID": "head-kindle"},
        )
        self.assertEqual(st_head, 200)
        self.assertNotIn("X-FolioCast-Action", hdrs_head)
        self.assertEqual(
            get_device_registry().get_pending_action("head-kindle"), "restart"
        )

        # 3. POST /log redacts secrets and strips ANSI escapes before storing
        st_log, _, _ = http_request(
            "POST",
            self.port,
            "/log",
            headers={"X-FolioCast-Client-ID": "head-kindle"},
            body=b"\x1b[31merr token=secret123 Bearer abcdef123\x1b[0m\n",
        )
        self.assertEqual(st_log, 200)
        rec = get_device_registry().get_device("head-kindle")
        assert rec is not None
        joined = "\n".join(rec.recent_logs)
        self.assertNotIn("secret123", joined)
        self.assertNotIn("abcdef123", joined)
        self.assertNotIn("\x1b", joined)

        # 4. POST /diag rejects boolean/out-of-range battery; GET /dashboard.png rejects Unicode digit batt
        st_diag, _, _ = http_request(
            "POST",
            self.port,
            "/diag",
            headers={
                "Content-Type": "application/json",
                "X-FolioCast-Client-ID": "diag-bool",
            },
            body=b'{"battery":true,"charging":false}',
        )
        self.assertEqual(st_diag, 200)
        self.assertIsNone(get_device_registry().get_device("diag-bool").battery)

        st_uni, _, _ = http_get(
            self.port, "/dashboard.png?mock=1&batt=%C2%B2"
        )  # U+00B2 superscript 2
        self.assertEqual(st_uni, 200)

        # 5. POST /schedule non-string force_phase -> 400; GET /schedule exposes overrides
        st_bad_sched, _, _ = http_request(
            "POST",
            self.port,
            "/schedule",
            headers=self._auth_hdrs(),
            body=b'{"force_phase":123}',
        )
        self.assertEqual(st_bad_sched, 400)
        st_sched, _, body_sched = http_get(
            self.port, "/schedule", headers=self._auth_hdrs()
        )
        self.assertEqual(st_sched, 200)
        self.assertIn("overrides", json.loads(body_sched))

        # 6. DELETE /api/feeds/<id> returns 500 on FeedStorageError
        with patch.object(
            server.FEED_STORE,
            "delete_feed",
            side_effect=server.FeedStorageError("disk full"),
        ):
            st_del500, _, _ = http_request(
                "DELETE",
                self.port,
                "/api/feeds/weather",
                headers=self._auth_hdrs(),
            )
            self.assertEqual(st_del500, 500)

    def test_pr3_web_ui_auth_parity_csp_and_delete_dashboards(self):
        # 1. Auth parity: registered device serial/IP MUST NOT leak in unauthenticated GET /
        get_device_registry().update_telemetry(
            "G001SECRET999",
            remote_ip="10.99.88.77",
            battery=73,
            client_version="2.4.0",
        )
        st, hdrs, body = http_get(self.port, "/?screen=scribe&present=idle")
        self.assertEqual(st, 200)
        page = body.decode("utf-8")
        self.assertNotIn("G001SECRET999", page)
        self.assertNotIn("10.99.88.77", page)
        self.assertIn("w=2480&h=1860", page)
        self.assertIn('id="diagDialog"', page)
        self.assertIn('id="feedTestDialog"', page)

        # Strict CSP & security headers on both HTML and JSON responses
        csp = hdrs.get("Content-Security-Policy", "")
        for directive in (
            "frame-ancestors 'none'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'self'",
            "img-src 'self' data:",
        ):
            self.assertIn(directive, csp)
        st_j, hdrs_j, _ = http_get(self.port, "/healthz")
        self.assertEqual(st_j, 200)
        self.assertEqual(hdrs_j.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(hdrs_j.get("X-Frame-Options"), "DENY")

        # Browser screen mode (800x480) + stopped notice + config error banner
        get_device_registry().set_stopped("all", True)
        with patch.object(server.SITE_STORE, "error", "invalid test site"):
            st_b, _, body_b = http_get(self.port, "/?screen=browser")
        self.assertEqual(st_b, 200)
        page_b = body_b.decode("utf-8")
        self.assertIn("stoppedNotice", page_b)
        self.assertIn("invalid test site", page_b)
        self.assertNotIn("kindle=", page_b.split('id="previewImg"', 1)[1][:120])
        get_device_registry().set_stopped("all", False)

        # 2. DELETE /dashboards/<id> auth, validation, and custom CRUD lifecycle
        self.assertEqual(
            http_request("DELETE", self.port, "/dashboards/transit_bus")[0], 403
        )
        self.assertEqual(
            http_request(
                "DELETE",
                self.port,
                "/dashboards/transit_bus",
                headers=self._auth_hdrs(),
            )[0],
            400,
        )
        self.assertEqual(
            http_request(
                "DELETE",
                self.port,
                "/dashboards/nonexistent",
                headers=self._auth_hdrs(),
            )[0],
            400,
        )
        self.assertEqual(
            http_request(
                "DELETE",
                self.port,
                "/dashboards/bad/nested",
                headers=self._auth_hdrs(),
            )[0],
            404,
        )

        custom_doc = json.dumps(
            {
                "version": 2,
                "id": "ephemeral_ui",
                "title": "Ephemeral UI",
                "button_label": "EPH",
                "layout": {"type": "text_notice", "title": "Hi", "body": "Delete me"},
            }
        ).encode("utf-8")
        self.assertEqual(
            http_request(
                "POST",
                self.port,
                "/dashboards/ephemeral_ui",
                headers=self._auth_hdrs(),
                body=custom_doc,
            )[0],
            200,
        )
        self.assertEqual(http_get(self.port, "/dashboards/ephemeral_ui")[0], 200)
        st_del, _, body_del = http_request(
            "DELETE",
            self.port,
            "/dashboards/ephemeral_ui",
            headers=self._auth_hdrs(),
        )
        self.assertEqual(st_del, 200)
        self.assertEqual(json.loads(body_del)["status"], "deleted")
        self.assertEqual(http_get(self.port, "/dashboards/ephemeral_ui")[0], 404)

    def test_http_server_suppresses_benign_disconnect_tracebacks(self):
        err_buf = io.StringIO()
        with patch("sys.stderr", err_buf):
            for exc_cls in (
                ConnectionResetError,
                BrokenPipeError,
                ConnectionAbortedError,
                TimeoutError,
            ):
                try:
                    raise exc_cls("client went away")
                except exc_cls:
                    self.httpd.handle_error(None, ("127.0.0.1", 12345))
        self.assertEqual(err_buf.getvalue(), "")

        err_buf2 = io.StringIO()
        with patch("sys.stderr", err_buf2):
            try:
                raise RuntimeError("unexpected server boom")
            except RuntimeError:
                self.httpd.handle_error(None, ("127.0.0.1", 12345))
        self.assertIn("unexpected server boom", err_buf2.getvalue())

    def test_expanded_and_jailed_readonly_probes(self):
        # 1. All 4 new allowlisted system probes queue cleanly via POST /diag/probe
        for pname in ("probe-power", "probe-net", "probe-procs", "probe-display"):
            st, _, body = http_request(
                "POST",
                self.port,
                "/diag/probe",
                headers=self._auth_hdrs(),
                body=json.dumps({"probe": pname, "client_id": "all"}).encode(),
            )
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["requested"], f"probe:{pname}")

        # 2. Parameterized sysfs/proc & lipc-get probes preserve case
        for raw, expected in (
            ("sysfs:/sys/class/power_supply/", "probe:sysfs:/sys/class/power_supply"),
            (
                "sysfs:/sys/devices/Platform/EPDC",
                "probe:sysfs:/sys/devices/Platform/EPDC",
            ),
            ("sysfs:/proc/net/wireless", "probe:sysfs:/proc/net/wireless"),
            ("sysfs:/proc/uptime", "probe:sysfs:/proc/uptime"),
            (
                "lipc-get:com.lab126.powerd:flIntensity",
                "probe:lipc-get:com.lab126.powerd:flIntensity",
            ),
        ):
            st, _, body = http_request(
                "POST",
                self.port,
                "/diag/probe",
                headers=self._auth_hdrs(),
                body=json.dumps({"probe": raw, "client_id": "all"}).encode(),
            )
            self.assertEqual(st, 200, f"failed for {raw!r}: {body}")
            self.assertEqual(json.loads(body)["requested"], expected)

        # 3. Jail escapes, shell injection, CR/LF, and leading flags are rejected (400)
        for bad in (
            "",
            "sysfs:/etc/passwd",
            "sysfs:/proc/1/environ",
            "sysfs:/sys/../etc/passwd",
            "sysfs:/sys/./class",
            "sysfs:/sys/power;id",
            "lipc-get:com.lab126.powerd",
            "lipc-get:-flag:prop",
            "lipc-get:com.lab126.powerd:-flag",
            "lipc-get:com.lab126.powerd:a;id",
            "probe-power\r\nX-Evil: 1",
        ):
            st, _, _ = http_request(
                "POST",
                self.port,
                "/diag/probe",
                headers=self._auth_hdrs(),
                body=json.dumps({"probe": bad, "client_id": "all"}).encode(),
            )
            self.assertEqual(st, 400, f"expected 400 for {bad!r}")

        # 4. Web UI renders the new probes and read-only inspector controls
        st, _, html_bytes = http_get(self.port, "/")
        self.assertEqual(st, 200)
        html = html_bytes.decode("utf-8")
        self.assertIn("probe-power", html)
        self.assertIn("probe-net", html)
        self.assertIn("probe-procs", html)
        self.assertIn("probe-display", html)
        self.assertIn("customProbeKind", html)


if __name__ == "__main__":
    unittest.main()
