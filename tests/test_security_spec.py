"""
Comprehensive tests for FolioCast v2 security architecture:
- Ed25519 identity and response signing against vectors.json (foliocast-*-v2)
- Release manifest validation and TOCTOU-safe OTA binary loading
- Control auth (X-FolioCast-Token), POST-only mutations, body caps, input validation
- Paths, log sanitization, and LAN discovery safety
"""

import base64
import hashlib
import json
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch

import discovery
import identity as identity_mod
import ota
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from device_registry import get_device_registry
from identity import (
    AUTH_HEADER,
    CERT_FORMAT,
    CERT_HEADER,
    CERT_NAME,
    KEY_NAME,
    NONCE_HEADER,
    RESP_FORMAT,
    SIGNED_HEADERS,
    IdentityError,
    ServerIdentity,
    b64decode_strict,
    build_response_message,
    cert_message,
    is_valid_nonce,
    load_identity,
    parse_cert,
    verify_cert,
)
from logsafe import redact, safe_log_lines, strip_controls
from paths import (
    artifact_candidates,
    find_artifact,
    resolve_cache_dir,
    resolve_config_dir,
    resolve_dashboards_dir,
    resolve_data_dir,
    resolve_feeds_config_path,
    resolve_schedule_config_path,
    resolve_site_config_path,
)

import server
from server import DashboardHandler
from tests import IsolatedConfigMixin, http_get, http_request


class TestVectorsAndCrypto(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        vec_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "client-go",
            "internal",
            "otasig",
            "testdata",
            "vectors.json",
        )
        with open(vec_path, encoding="utf-8") as f:
            cls.vectors = json.load(f)

    def test_constants_and_signed_headers(self):
        self.assertEqual(KEY_NAME, "server_identity.key")
        self.assertEqual(CERT_NAME, "server_identity.cert.json")
        self.assertEqual(CERT_FORMAT, "foliocast-server-v2")
        self.assertEqual(RESP_FORMAT, "foliocast-resp-v2")
        self.assertEqual(NONCE_HEADER, "X-FolioCast-Nonce")
        self.assertEqual(CERT_HEADER, "X-FolioCast-Cert")
        self.assertEqual(AUTH_HEADER, "X-FolioCast-Auth")
        self.assertEqual(len(SIGNED_HEADERS), 13)
        self.assertEqual(
            SIGNED_HEADERS,
            (
                "etag",
                "x-foliocast-poll-interval",
                "x-foliocast-presentation",
                "x-foliocast-mode",
                "x-foliocast-action",
                "x-foliocast-diag",
                "x-foliocast-brightness",
                "x-foliocast-warmth",
                "x-foliocast-version",
                "x-foliocast-sha256",
                "x-foliocast-resolved-view",
                "x-foliocast-view",
                "x-foliocast-policy",
            ),
        )

    def test_response_message_builder_against_vectors(self):
        vec_resp = self.vectors["response"]
        msg = build_response_message(
            nonce=vec_resp["nonce"],
            path=vec_resp["path"],
            status=vec_resp["status"],
            body=vec_resp["body"].encode("utf-8"),
            headers=vec_resp["headers"],
        )
        self.assertEqual(msg.decode("utf-8"), vec_resp["message"])
        self.assertTrue(vec_resp["message"].startswith("foliocast-resp-v2\n"))
        self.assertTrue(
            vec_resp["message"].endswith(
                "\nx-foliocast-policy=" + vec_resp["headers"]["x-foliocast-policy"]
            )
        )
        priv = Ed25519PrivateKey.from_private_bytes(
            bytes.fromhex(self.vectors["server_seed_hex"])
        )
        self.assertEqual(
            base64.b64encode(priv.sign(msg)).decode("ascii"), vec_resp["signature"]
        )

    def test_response_message_case_insensitive_headers_and_crlf_guards(self):
        nonce = "0123456789abcdef0123456789abcdef"
        msg = build_response_message(
            nonce=nonce,
            path="/dashboard.png",
            status=200,
            body=b"PNG",
            headers={
                "ETag": '"abc"',
                "X-FolioCast-Poll-Interval": "60",
                "X-FolioCast-Policy": "v=2;phase=peak",
            },
        ).decode("utf-8")
        lines = msg.split("\n")
        self.assertEqual(lines[0], "foliocast-resp-v2")
        self.assertEqual(lines[1], f"nonce={nonce}")
        self.assertEqual(lines[2], "path=/dashboard.png")
        self.assertEqual(lines[3], "status=200")
        self.assertEqual(lines[4], f"body-sha256={hashlib.sha256(b'PNG').hexdigest()}")
        self.assertIn('etag="abc"', lines)
        self.assertIn("x-foliocast-poll-interval=60", lines)
        self.assertIn("x-foliocast-policy=v=2;phase=peak", lines)
        self.assertIn("x-foliocast-action=", lines)
        self.assertEqual(len(lines), 5 + 13)

        for bad_nonce in ("abc\rdef", "abc\ndef"):
            with self.assertRaises(IdentityError):
                build_response_message(bad_nonce, "/p", 200, b"", {})
        for bad_path in ("/p\r", "/p\n"):
            with self.assertRaises(IdentityError):
                build_response_message(nonce, bad_path, 200, b"", {})
        for bad_name in ("etag\r", "etag\n"):
            with self.assertRaises(IdentityError):
                build_response_message(nonce, "/p", 200, b"", {bad_name: "v"})
        for bad_val in ("v\r", "v\n"):
            with self.assertRaises(IdentityError):
                build_response_message(nonce, "/p", 200, b"", {"etag": bad_val})

    def test_cert_and_manifest_signatures_against_vectors(self):
        release_pub_bytes = b64decode_strict(self.vectors["release_public_key"])
        release_pub = Ed25519PublicKey.from_public_bytes(release_pub_bytes)

        cert_vec = self.vectors["cert"]
        server_pub_b64 = self.vectors["server_public_key"]
        built = cert_message(server_pub_b64, cert_vec["issued_at"])
        self.assertEqual(built.decode("utf-8"), cert_vec["message"])

        cert_sig = b64decode_strict(cert_vec["signature"])
        release_pub.verify(cert_sig, built)

        cert_obj = {
            "format": CERT_FORMAT,
            "public_key": server_pub_b64,
            "issued_at": cert_vec["issued_at"],
            "signature": cert_vec["signature"],
        }
        parsed = parse_cert(json.dumps(cert_obj).encode("utf-8"))
        self.assertTrue(verify_cert(parsed, self.vectors["release_public_key"]))
        tampered_cert = dict(parsed, issued_at=parsed["issued_at"] + 1)
        self.assertFalse(verify_cert(tampered_cert, self.vectors["release_public_key"]))
        self.assertFalse(verify_cert(parsed, server_pub_b64))

        man_msg = self.vectors["manifest"]["message"].encode("utf-8")
        man_sig = b64decode_strict(self.vectors["manifest"]["signature"])
        release_pub.verify(man_sig, man_msg)

    def test_is_valid_nonce(self):
        self.assertTrue(is_valid_nonce("0123456789abcdef0123456789abcdef"))
        self.assertFalse(is_valid_nonce("0123456789ABCDEF0123456789ABCDEF"))
        self.assertFalse(is_valid_nonce("0123456789abcdef0123456789abcde"))
        self.assertFalse(is_valid_nonce("0123456789abcdef0123456789abcdef0"))
        self.assertFalse(is_valid_nonce("0123456789abcdef0123456789abcdef\n"))
        self.assertFalse(is_valid_nonce("short"))
        self.assertFalse(is_valid_nonce(None))
        self.assertFalse(is_valid_nonce(123))

    def test_b64decode_strict(self):
        good = base64.b64encode(b"hello world").decode("ascii")
        self.assertEqual(b64decode_strict(good), b"hello world")
        for bad in ("", None, 123, "not base64!!!", "éééé", good.rstrip("=")):
            with self.assertRaises(IdentityError):
                b64decode_strict(bad)


class TestIdentityModule(unittest.TestCase):
    def _make_keypair_and_cert(self, release_priv=None):
        if release_priv is None:
            release_priv = Ed25519PrivateKey.generate()
        server_priv = Ed25519PrivateKey.generate()
        pub_b64 = base64.b64encode(server_priv.public_key().public_bytes_raw()).decode(
            "ascii"
        )
        issued_at = 1760000000
        sig = release_priv.sign(cert_message(pub_b64, issued_at))
        cert_dict = {
            "format": CERT_FORMAT,
            "public_key": pub_b64,
            "issued_at": issued_at,
            "signature": base64.b64encode(sig).decode("ascii"),
        }
        return release_priv, server_priv, json.dumps(cert_dict).encode("utf-8")

    def test_server_identity_lifecycle(self):
        _, priv, cert_json = self._make_keypair_and_cert()
        identity = ServerIdentity(priv, b"  " + cert_json + b"\n")
        self.assertEqual(identity.cert_bytes, cert_json)
        self.assertEqual(
            identity.cert_header, base64.b64encode(cert_json).decode("ascii")
        )

        hdrs = dict(
            identity.sign_response(
                nonce="0123456789abcdef0123456789abcdef",
                path="/dashboard.png",
                status=200,
                body=b"TESTPNG",
                headers={"etag": '"xyz"'},
            )
        )
        self.assertIn(CERT_HEADER, hdrs)
        self.assertIn(AUTH_HEADER, hdrs)
        self.assertEqual(hdrs[CERT_HEADER], identity.cert_header)

        auth_bytes = b64decode_strict(hdrs[AUTH_HEADER])
        expected_msg = build_response_message(
            nonce="0123456789abcdef0123456789abcdef",
            path="/dashboard.png",
            status=200,
            body=b"TESTPNG",
            headers={"etag": '"xyz"'},
        )
        priv.public_key().verify(auth_bytes, expected_msg)

    def test_parse_cert_validation_matrix(self):
        good_pub = base64.b64encode(b"\x01" * 32).decode("ascii")
        good_sig = base64.b64encode(b"\x02" * 64).decode("ascii")

        valid = parse_cert(
            json.dumps(
                {
                    "format": CERT_FORMAT,
                    "public_key": good_pub,
                    "issued_at": 0,
                    "signature": good_sig,
                }
            ).encode("utf-8")
        )
        self.assertEqual(valid["issued_at"], 0)

        bad_inputs = [
            b"\xff\xfe",
            b"not-json",
            b"[]",
            b'{"format": "wrong"}',
            json.dumps(
                {
                    "format": CERT_FORMAT,
                    "public_key": base64.b64encode(b"short").decode("ascii"),
                    "issued_at": 1,
                    "signature": good_sig,
                }
            ).encode(),
            json.dumps(
                {
                    "format": CERT_FORMAT,
                    "public_key": good_pub,
                    "issued_at": -1,
                    "signature": good_sig,
                }
            ).encode(),
            json.dumps(
                {
                    "format": CERT_FORMAT,
                    "public_key": good_pub,
                    "issued_at": True,
                    "signature": good_sig,
                }
            ).encode(),
            json.dumps(
                {
                    "format": CERT_FORMAT,
                    "public_key": good_pub,
                    "issued_at": "10",
                    "signature": good_sig,
                }
            ).encode(),
            json.dumps(
                {
                    "format": CERT_FORMAT,
                    "public_key": good_pub,
                    "issued_at": 100,
                    "signature": base64.b64encode(b"short").decode("ascii"),
                }
            ).encode(),
        ]
        for payload in bad_inputs:
            with self.assertRaises(IdentityError):
                parse_cert(payload)

        self.assertFalse(verify_cert({}, good_pub))
        self.assertFalse(verify_cert(valid, "not-valid-base64"))

        priv = Ed25519PrivateKey.generate()
        with self.assertRaises(IdentityError):
            ServerIdentity(
                priv,
                json.dumps(
                    {
                        "format": CERT_FORMAT,
                        "public_key": base64.b64encode(b"\x99" * 32).decode("ascii"),
                        "issued_at": 100,
                        "signature": good_sig,
                    }
                ).encode("utf-8"),
            )

    def test_load_identity_all_branches(self):
        with patch.object(identity_mod, "CRYPTO_AVAILABLE", False):
            ident, status = load_identity()
            self.assertIsNone(ident)
            self.assertIn("cryptography", status)

        with tempfile.TemporaryDirectory() as td:
            key_path = os.path.join(td, "server_identity.key")
            cert_path = os.path.join(td, "server_identity.cert.json")

            with patch.dict(
                "os.environ",
                {"IDENTITY_KEY_PATH": key_path, "IDENTITY_CERT_PATH": cert_path},
                clear=False,
            ):
                ident, status = load_identity()
                self.assertIsNone(ident)
                self.assertIn(KEY_NAME, status)

            release_priv, server_priv, cert_json = self._make_keypair_and_cert()
            key_pem = server_priv.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            with open(key_path, "wb") as f:
                f.write(key_pem)
            os.chmod(key_path, 0o600)

            with patch.dict(
                "os.environ",
                {"IDENTITY_KEY_PATH": key_path, "IDENTITY_CERT_PATH": cert_path},
                clear=False,
            ):
                ident, status = load_identity()
                self.assertIsNone(ident)
                self.assertIn(CERT_NAME, status)

            with open(cert_path, "wb") as f:
                f.write(cert_json)
            release_pub_b64 = base64.b64encode(
                release_priv.public_key().public_bytes_raw()
            ).decode("ascii")
            with patch.dict(
                "os.environ",
                {
                    "IDENTITY_KEY_PATH": key_path,
                    "IDENTITY_CERT_PATH": cert_path,
                    "OTA_PUBLIC_KEY": release_pub_b64,
                },
                clear=False,
            ):
                ident, status = load_identity()
                self.assertIsNotNone(ident)
                self.assertIn(key_path, status)
                self.assertNotIn("WARNING", status)

            os.chmod(key_path, 0o644)
            with patch.dict(
                "os.environ",
                {
                    "IDENTITY_KEY_PATH": key_path,
                    "IDENTITY_CERT_PATH": cert_path,
                    "OTA_PUBLIC_KEY": release_pub_b64,
                },
                clear=False,
            ):
                ident, status = load_identity()
                self.assertIsNotNone(ident)
                self.assertIn("WARNING", status)
            os.chmod(key_path, 0o600)

            wrong_pub = base64.b64encode(b"\x55" * 32).decode("ascii")
            with patch.dict(
                "os.environ",
                {
                    "IDENTITY_KEY_PATH": key_path,
                    "IDENTITY_CERT_PATH": cert_path,
                    "OTA_PUBLIC_KEY": wrong_pub,
                },
                clear=False,
            ):
                ident, status = load_identity()
                self.assertIsNone(ident)
                self.assertIn("OTA_PUBLIC_KEY", status)

            rsa_key = generate_private_key(public_exponent=65537, key_size=2048)
            rsa_pem = rsa_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            rsa_path = os.path.join(td, "rsa.key")
            with open(rsa_path, "wb") as f:
                f.write(rsa_pem)
            ident, status = load_identity(key_path=rsa_path, cert_path=cert_path)
            self.assertIsNone(ident)
            self.assertIn("not an Ed25519 key", status)

            bad_path = os.path.join(td, "bad.key")
            with open(bad_path, "wb") as f:
                f.write(b"NOT A PEM KEY")
            ident, status = load_identity(key_path=bad_path, cert_path=cert_path)
            self.assertIsNone(ident)
            self.assertIn("unusable", status)

            with patch.dict(
                "os.environ",
                {"IDENTITY_KEY_PATH": "", "IDENTITY_CERT_PATH": ""},
                clear=False,
            ):
                with patch.object(identity_mod, "find_artifact", return_value=None):
                    ident, status = load_identity()
                    self.assertIsNone(ident)


class TestOTAManifestAndBinary(unittest.TestCase):
    def setUp(self):
        ota.clear_caches()

    def tearDown(self):
        ota.clear_caches()

    def test_parse_manifest_validation(self):
        valid = {
            "format": "foliocast-ota-v2",
            "version": "2.0.0",
            "sha256": "a" * 64,
            "size": 1024,
            "signature": base64.b64encode(b"\x00" * 64).decode("ascii"),
        }
        info = ota.parse_manifest(json.dumps(valid).encode("utf-8"))
        self.assertEqual(info.version, "2.0.0")
        self.assertEqual(info.sha256, "a" * 64)
        self.assertEqual(info.size, 1024)

        with self.assertRaises(ota.ManifestError):
            ota.parse_manifest(b"{" + b" " * 5000 + b"}")
        with self.assertRaises(ota.ManifestError):
            ota.parse_manifest(b"not json")
        with self.assertRaises(ota.ManifestError):
            ota.parse_manifest(b"[]")
        for mut in (
            {"format": "transit-tracker-ota-v1"},
            {"version": "2.0"},
            {"sha256": "abc"},
            {"size": 0},
            {"size": True},
            {"signature": "short"},
        ):
            bad = dict(valid, **mut)
            with self.assertRaises(ota.ManifestError):
                ota.parse_manifest(json.dumps(bad).encode("utf-8"))

    def test_load_binary_and_manifest_matching(self):
        with tempfile.TemporaryDirectory() as td:
            bin_path = os.path.join(td, "foliocast-arm")
            man_path = os.path.join(td, "foliocast-arm.manifest.json")
            with open(bin_path, "wb") as f:
                f.write(b"REALBINARY")
            real_sha = hashlib.sha256(b"REALBINARY").hexdigest()

            self.assertEqual(ota.sha256_file(bin_path), real_sha)
            self.assertEqual(ota.manifest_path_for(bin_path), man_path)

            man_data = {
                "format": "foliocast-ota-v2",
                "version": "2.0.0",
                "sha256": "f" * 64,
                "size": len(b"REALBINARY"),
                "signature": base64.b64encode(b"\x00" * 64).decode("ascii"),
            }
            with open(man_path, "w") as f:
                json.dump(man_data, f)

            with patch.object(ota, "BINARY_SEARCH_PATHS", [bin_path]):
                self.assertEqual(ota.find_binary_path(), bin_path)
                self.assertIsNone(ota.get_valid_manifest(bin_path))

                # Size mismatch also rejected
                man_data["sha256"] = real_sha
                man_data["size"] = 9999
                with open(man_path, "w") as f:
                    json.dump(man_data, f)
                ota.clear_caches()
                self.assertIsNone(ota.get_valid_manifest(bin_path))

                # Invalid manifest JSON rejected
                with open(man_path, "w") as f:
                    f.write("{bad json")
                ota.clear_caches()
                self.assertIsNone(ota.get_valid_manifest(bin_path))

                # Valid manifest matches and caches
                man_data["size"] = len(b"REALBINARY")
                with open(man_path, "w") as f:
                    json.dump(man_data, f)
                ota.clear_caches()
                val_man = ota.get_valid_manifest(bin_path)
                self.assertIsNotNone(val_man)
                assert val_man is not None
                self.assertEqual(val_man.version, "2.0.0")
                self.assertEqual(ota.get_valid_manifest(bin_path), val_man)

                binfo = ota.get_binary_info(bin_path)
                self.assertTrue(binfo.exists)
                self.assertEqual(binfo.sha256, real_sha)
                # Cached get_binary_info hit
                self.assertEqual(ota.get_binary_info(bin_path), binfo)

    def test_load_binary_oversized_and_missing(self):
        self.assertIsNone(ota.load_binary("/nonexistent/foliocast-arm"))
        self.assertFalse(ota.get_binary_info("/nonexistent/foliocast-arm").exists)
        self.assertIsNone(ota.get_valid_manifest("/nonexistent/foliocast-arm"))
        with tempfile.TemporaryDirectory() as td:
            bin_path = os.path.join(td, "foliocast-arm")
            with open(bin_path, "wb") as f:
                f.write(b"X" * 100)
            with patch("os.fstat") as mock_fstat:
                st = MagicMock()
                st.st_size = 40 * 1024 * 1024
                st.st_mtime = time.time()
                st.st_mode = stat.S_IFREG
                mock_fstat.return_value = st
                self.assertIsNone(ota.load_binary(bin_path))


class TestPathsLogsafeAndDiscovery(unittest.TestCase):
    def test_paths_resolvers(self):
        with patch.dict("os.environ", {"CACHE_DIR": "/custom/cache"}):
            self.assertEqual(resolve_cache_dir(), "/custom/cache")

        with patch.dict("os.environ", {"CACHE_DIR": ""}):
            with patch("os.makedirs"):
                with patch("os.access", return_value=True):
                    self.assertEqual(resolve_cache_dir(), "/app/cache")
                with patch("os.access", return_value=False):
                    self.assertTrue(resolve_cache_dir().endswith("cache"))
            with patch("os.makedirs", side_effect=OSError("ro")):
                self.assertTrue(resolve_cache_dir().endswith("cache"))

        with patch.dict(
            "os.environ",
            {
                "CONFIG_DIR": "/tmp/fc-cfg",
                "DASHBOARDS_DIR": "/tmp/fc-dash",
                "SITE_CONFIG": "/tmp/fc-site.json",
                "FEEDS_CONFIG": "/tmp/fc-feeds.json",
                "SCHEDULE_CONFIG": "/tmp/fc-sched.json",
            },
        ):
            self.assertEqual(resolve_config_dir(), "/tmp/fc-cfg")
            self.assertEqual(resolve_dashboards_dir(), "/tmp/fc-dash")
            self.assertEqual(resolve_site_config_path(), "/tmp/fc-site.json")
            self.assertEqual(resolve_feeds_config_path(), "/tmp/fc-feeds.json")
            self.assertEqual(resolve_schedule_config_path(), "/tmp/fc-sched.json")

        # Default fallbacks when env vars are unset
        with patch.dict(
            "os.environ",
            {
                "CONFIG_DIR": "",
                "DASHBOARDS_DIR": "",
                "SITE_CONFIG": "",
                "FEEDS_CONFIG": "",
                "SCHEDULE_CONFIG": "",
            },
        ):
            self.assertTrue(resolve_config_dir().endswith("config"))
            self.assertTrue(resolve_dashboards_dir().endswith("dashboards"))
            self.assertTrue(resolve_site_config_path().endswith("site.json"))
            self.assertTrue(resolve_feeds_config_path().endswith("feeds.json"))
            self.assertTrue(resolve_schedule_config_path().endswith("schedule.json"))
            with patch(
                "os.path.isdir", side_effect=lambda p: p in ("/app/config", "/app/data")
            ):
                self.assertEqual(resolve_config_dir(), "/app/config")
                self.assertEqual(resolve_data_dir(), "/app/data")
                with patch("os.makedirs"):
                    with patch("os.access", return_value=True):
                        self.assertEqual(
                            resolve_dashboards_dir(), "/app/config/dashboards"
                        )
                    with patch("os.access", return_value=False):
                        self.assertTrue(resolve_dashboards_dir().endswith("dashboards"))
            with patch.dict("os.environ", {"DATA_DIR": "/custom/data"}):
                self.assertEqual(resolve_data_dir(), "/custom/data")
            # Fallback config file in CACHE_DIR when primary is absent
            with tempfile.TemporaryDirectory() as td_fb:
                fb_file = os.path.join(td_fb, "site.json")
                with open(fb_file, "w", encoding="utf-8") as f:
                    f.write("{}")
                with patch.dict(
                    "os.environ",
                    {
                        "CACHE_DIR": td_fb,
                        "CONFIG_DIR": os.path.join(td_fb, "empty_cfg"),
                        "SITE_CONFIG": "",
                    },
                ):
                    self.assertEqual(resolve_site_config_path(), fb_file)

        self.assertTrue(resolve_data_dir().endswith("data"))
        self.assertEqual(len(artifact_candidates("test_art")), 2)
        self.assertIsNone(find_artifact("definitely_does_not_exist_xyz"))
        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "art.bin")
            with open(fp, "wb") as f:
                f.write(b"1")
            with patch("paths.artifact_candidates", return_value=[fp]):
                self.assertEqual(find_artifact("art.bin"), fp)

    def test_logsafe_redact_and_strip(self):
        self.assertEqual(
            redact("GET /stop?token=secret123 HTTP/1.1"),
            "GET /stop?token=REDACTED HTTP/1.1",
        )
        self.assertEqual(
            redact("http://host/?foo=1&token=abc&bar=2"),
            "http://host/?foo=1&token=REDACTED&bar=2",
        )
        dirty = "\x1b[31mRed text\x1b[0m\x07\x08clean"
        clean = strip_controls(dirty)
        self.assertNotIn("\x1b", clean)
        self.assertNotIn("\x07", clean)
        lines = safe_log_lines("a\nb\r\nc\n" + "x\n" * 1500, max_lines=50)
        self.assertLessEqual(len(lines), 51)
        self.assertEqual(safe_log_lines("", max_lines=10), [])
        self.assertEqual(
            safe_log_lines("wlan0\t00000000\t0003\n"), ["wlan0 00000000 0003"]
        )

    def test_discovery_helpers_and_mdns(self):
        self.assertTrue(discovery.is_private_address("127.0.0.1"))
        self.assertTrue(discovery.is_private_address("192.168.1.5"))
        self.assertTrue(discovery.is_private_address("169.254.1.2"))
        self.assertFalse(discovery.is_private_address("8.8.8.8"))
        self.assertFalse(discovery.is_private_address("not-an-ip"))
        self.assertEqual(
            discovery.format_http_url("10.0.0.5", 8000), "http://10.0.0.5:8000"
        )
        self.assertEqual(discovery.format_http_url("::1", 8000), "http://[::1]:8000")
        self.assertIsNone(discovery._usable_ip("0.0.0.0"))
        self.assertIsNone(discovery._usable_ip("224.0.0.1"))
        self.assertIsNone(discovery._usable_ip("bogus"))
        self.assertEqual(discovery.local_ip_for_peer("127.0.0.1"), "127.0.0.1")
        with patch("socket.socket", side_effect=OSError("no net")):
            self.assertIsNone(discovery.get_local_ip())
            self.assertIsNone(discovery.local_ip_for_peer("127.0.0.1"))

        # UDP responder
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        udp_port = s.getsockname()[1]
        s.close()

        discovery.start_discovery_responder(
            http_port=8123, version="2.0.0", port=udp_port
        )
        time.sleep(0.05)
        cli = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        cli.settimeout(2.0)
        try:
            cli.sendto(b"IGNORED_MSG", ("127.0.0.1", udp_port))
            cli.sendto(b"FOLIOCAST_DISCOVER", ("127.0.0.1", udp_port))
            data, _ = cli.recvfrom(1024)
            reply = data.decode("utf-8")
            self.assertIn("FOLIOCAST_OFFER http://127.0.0.1:8123 2.0.0", reply)
        finally:
            cli.close()

        # mDNS paths
        with patch.object(discovery, "ZEROCONF_AVAILABLE", False):
            self.assertEqual(discovery.start_mdns_advertiser(), (None, None))
        with patch.object(discovery, "ZEROCONF_AVAILABLE", True):
            with patch.object(discovery, "get_local_ip", return_value=None):
                self.assertEqual(discovery.start_mdns_advertiser(), (None, None))
            fake_zc = MagicMock()
            fake_si = MagicMock()
            with patch.object(discovery, "get_local_ip", return_value="192.168.1.10"):
                with patch.object(discovery, "Zeroconf", return_value=fake_zc):
                    with patch.object(discovery, "ServiceInfo", return_value=fake_si):
                        zc, info = discovery.start_mdns_advertiser(8000, "2.0.0")
                        self.assertIs(zc, fake_zc)
                        self.assertIs(info, fake_si)
                with patch.object(
                    discovery, "Zeroconf", side_effect=RuntimeError("zc fail")
                ):
                    self.assertEqual(discovery.start_mdns_advertiser(), (None, None))


class TestAuthenticatedEndpoints(IsolatedConfigMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        seed = bytes(range(32))
        priv = Ed25519PrivateKey.from_private_bytes(seed)
        pub_b64 = base64.b64encode(priv.public_key().public_bytes_raw()).decode("ascii")
        cert_dict = {
            "format": CERT_FORMAT,
            "public_key": pub_b64,
            "issued_at": int(time.time()),
            "signature": base64.b64encode(b"\x22" * 64).decode("ascii"),
        }
        self.test_identity = ServerIdentity(priv, json.dumps(cert_dict).encode("utf-8"))
        self._orig_identity = server._identity
        self._orig_token = server.CONTROL_TOKEN
        server._identity = self.test_identity
        server.CONTROL_TOKEN = "sec-tok"
        server.invalidate_render_cache()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), DashboardHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        server._identity = self._orig_identity
        server.CONTROL_TOKEN = self._orig_token
        server.invalidate_render_cache()
        super().tearDown()

    def _verify(self, nonce, path, status, body, headers):
        hdr_map = {k.lower(): v for k, v in headers.items()}
        msg = build_response_message(
            nonce=nonce,
            path=path,
            status=status,
            body=body,
            headers=hdr_map,
        )
        pub = Ed25519PublicKey.from_public_bytes(
            b64decode_strict(self.test_identity.public_key_b64)
        )
        pub.verify(b64decode_strict(headers[AUTH_HEADER]), msg)

    def test_identity_endpoint_signed_and_unsigned(self):
        status, headers, body = http_get(self.port, "/identity")
        self.assertEqual(status, 200)
        self.assertNotIn(AUTH_HEADER, headers)
        data = json.loads(body)
        self.assertEqual(data["service"], "foliocast")
        self.assertEqual(data["version"], server.SERVER_VERSION)

        nonce = "aabbccddeeff00112233445566778899"
        status, headers, body = http_get(
            self.port, "/identity", headers={NONCE_HEADER: nonce}
        )
        self.assertEqual(status, 200)
        self.assertIn(CERT_HEADER, headers)
        self.assertIn(AUTH_HEADER, headers)
        self._verify(nonce, "/identity", 200, body, headers)

    def test_signed_dashboard_200_304_205_and_tamper(self):
        nonce = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
        status, headers, body = http_get(
            self.port,
            "/dashboard.png?mock=1&kindle=pw5",
            headers={NONCE_HEADER: nonce, "X-FolioCast-Client-ID": "sec-kindle-1"},
        )
        self.assertEqual(status, 200)
        self.assertIn("X-FolioCast-Policy", headers)
        self.assertTrue(headers["X-FolioCast-Policy"].startswith("v=2;"))
        self._verify(nonce, "/dashboard.png", 200, body, headers)

        tampered = dict(headers)
        tampered["X-FolioCast-Policy"] = headers["X-FolioCast-Policy"].replace(
            "session=", "session=9"
        )
        with self.assertRaises(InvalidSignature):
            self._verify(nonce, "/dashboard.png", 200, body, tampered)

        nonce304 = "f0e1d2c3b4a5968778695a4b3c2d1e0f"
        status304, headers304, body304 = http_get(
            self.port,
            "/dashboard.png?mock=1&kindle=pw5",
            headers={
                NONCE_HEADER: nonce304,
                "If-None-Match": headers["ETag"],
                "X-FolioCast-Client-ID": "sec-kindle-1",
            },
        )
        self.assertEqual(status304, 304)
        self._verify(nonce304, "/dashboard.png", 304, body304, headers304)

        get_device_registry().set_stopped("sec-kindle-1", True)
        nonce205 = "abcdefabcdefabcdefabcdefabcdefab"
        status205, headers205, body205 = http_get(
            self.port,
            "/dashboard.png?mock=1",
            headers={NONCE_HEADER: nonce205, "X-FolioCast-Client-ID": "sec-kindle-1"},
        )
        self.assertEqual(status205, 205)
        self._verify(nonce205, "/dashboard.png", 205, body205, headers205)

    def test_post_only_mutations_and_strict_validation(self):
        # GET /stop, /resume, /diag/request, /diag/probe return 405
        for path in ("/stop", "/resume", "/diag/request", "/diag/probe"):
            status, _, _ = http_get(
                self.port, path, headers={"X-FolioCast-Token": "sec-tok"}
            )
            self.assertEqual(status, 405)

        # GET /mode?set=sleep and /action?do=reboot are strictly read-only (never mutate!)
        st_m, _, _ = http_get(
            self.port, "/mode?set=oneshot", headers={"X-FolioCast-Token": "sec-tok"}
        )
        self.assertEqual(st_m, 200)
        self.assertNotEqual(get_device_registry().get_pending_mode("all"), "oneshot")

        st_a, _, _ = http_get(
            self.port, "/action?do=reboot", headers={"X-FolioCast-Token": "sec-tok"}
        )
        self.assertEqual(st_a, 200)
        self.assertEqual(get_device_registry().get_pending_action("all"), "")

        # Missing/wrong token returns 403
        status, _, _ = http_request("POST", self.port, "/stop", body=b"{}")
        self.assertEqual(status, 403)
        status, _, _ = http_request(
            "POST",
            self.port,
            "/stop",
            headers={"X-FolioCast-Token": "wrong"},
            body=b"{}",
        )
        self.assertEqual(status, 403)

        tok_hdr = {"X-FolioCast-Token": "sec-tok", "Content-Type": "application/json"}
        for path, payload in (
            ("/mode", b'{"mode":"warp-speed"}'),
            ("/action", b'{"action":"rm-rf"}'),
            ("/action", b'{"action":"probe-lipc"}'),
            ("/diag/request", b'{"level":"invalid"}'),
            ("/diag/probe", b'{"probe":"not-a-probe"}'),
        ):
            status, _, _ = http_request(
                "POST", self.port, path, headers=tok_hdr, body=payload
            )
            self.assertEqual(status, 400, f"expected 400 for {path} {payload}")

        form_hdr = {
            "X-FolioCast-Token": "sec-tok",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        s1, _, _ = http_request(
            "POST", self.port, "/mode", headers=form_hdr, body=b"set=oneshot"
        )
        self.assertEqual(s1, 200)
        s2, _, _ = http_request(
            "POST", self.port, "/action", headers=form_hdr, body=b"do=restart"
        )
        self.assertEqual(s2, 200)
        s3, _, _ = http_request(
            "POST", self.port, "/diag/request", headers=form_hdr, body=b"level=full"
        )
        self.assertEqual(s3, 200)
        s4, _, _ = http_request(
            "POST", self.port, "/diag/probe", headers=form_hdr, body=b"probe=probe-lipc"
        )
        self.assertEqual(s4, 200)

    def test_rotate_validation_view_sanitization_and_body_limits(self):
        status, _, _ = http_get(self.port, "/dashboard.png?mock=1&rotate=45")
        self.assertEqual(status, 400)

        status, headers, _ = http_get(
            self.port, "/dashboard.png?mock=1&view=<script>alert(1)</script>"
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-FolioCast-View"), "auto")

        oversized = b"A" * (65536 + 10)
        for path in ("/log", "/diag"):
            status, _, _ = http_request("POST", self.port, path, body=oversized)
            self.assertEqual(status, 413)

        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.connect(("127.0.0.1", self.port))
        try:
            s.sendall(b"POST /log HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            resp = s.recv(1024)
            self.assertIn(b"411", resp)
        finally:
            s.close()

    def test_foliocast_arm_manifest_and_binary_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            bin_path = os.path.join(td, "foliocast-arm")
            man_path = os.path.join(td, "foliocast-arm.manifest.json")
            with open(bin_path, "wb") as f:
                f.write(b"SAMPLE_ELF")
            sha = hashlib.sha256(b"SAMPLE_ELF").hexdigest()
            man_data = {
                "format": "foliocast-ota-v2",
                "version": "2.0.0",
                "sha256": sha,
                "size": 10,
                "signature": base64.b64encode(b"\x00" * 64).decode("ascii"),
            }
            with open(man_path, "w") as f:
                json.dump(man_data, f)

            with patch.object(ota, "BINARY_SEARCH_PATHS", [bin_path]):
                ota.clear_caches()
                status, headers, body = http_get(self.port, "/foliocast-arm.manifest")
                self.assertEqual(status, 200)
                self.assertEqual(headers.get("Content-Type"), "application/json")
                self.assertEqual(json.loads(body)["version"], "2.0.0")

                status_b, headers_b, body_b = http_get(self.port, "/foliocast-arm")
                self.assertEqual(status_b, 200)
                self.assertEqual(body_b, b"SAMPLE_ELF")
                self.assertEqual(headers_b.get("X-FolioCast-SHA256"), sha)

                # If-Modified-Since -> 304
                status_ims, _, _ = http_get(
                    self.port,
                    "/foliocast-arm",
                    headers={"If-Modified-Since": headers_b["Last-Modified"]},
                )
                self.assertEqual(status_ims, 304)

                status_h, headers_h, _ = http_request(
                    "HEAD", self.port, "/foliocast-arm"
                )
                self.assertEqual(status_h, 200)
                self.assertEqual(headers_h.get("X-FolioCast-SHA256"), sha)


if __name__ == "__main__":
    unittest.main()
