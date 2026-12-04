import atexit
import http.client
import os
import sys
import tempfile

_SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)

_TESTS_DIR = os.path.dirname(__file__)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

# Divert runtime configs and cache to an isolated temporary directory so tests
# never touch or read live host config/cache files.
_global_test_dir = tempfile.TemporaryDirectory()
os.environ["CACHE_DIR"] = os.path.join(_global_test_dir.name, "cache")
os.environ["SITE_CONFIG"] = os.path.join(_global_test_dir.name, "site.json")
os.environ["FEEDS_CONFIG"] = os.path.join(_global_test_dir.name, "feeds.json")
os.environ["SCHEDULE_CONFIG"] = os.path.join(_global_test_dir.name, "schedule.json")
os.environ["DASHBOARDS_DIR"] = os.path.join(_global_test_dir.name, "dashboards")
os.makedirs(os.environ["CACHE_DIR"], exist_ok=True)
os.makedirs(os.environ["DASHBOARDS_DIR"], exist_ok=True)
atexit.register(_global_test_dir.cleanup)

import dashboards  # noqa: E402
import device_registry  # noqa: E402
import feeds  # noqa: E402
import site_config  # noqa: E402
import state_machine  # noqa: E402


def http_request(
    method: str,
    port: int,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def http_get(
    port: int,
    path: str,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    return http_request("GET", port, path, headers=headers)


class IsolatedConfigMixin:
    """Isolates SiteConfigStore, FeedConfigStore, FeedManager, schedule, and registry per test."""

    def setUp(self):
        super().setUp()
        self._cfg_temp_dir = tempfile.TemporaryDirectory()
        td = self._cfg_temp_dir.name
        self._orig_env = {
            k: os.environ.get(k)
            for k in (
                "CACHE_DIR",
                "SITE_CONFIG",
                "FEEDS_CONFIG",
                "SCHEDULE_CONFIG",
                "DASHBOARDS_DIR",
            )
        }
        cache_dir = os.path.join(td, "cache")
        dash_dir = os.path.join(td, "dashboards")
        os.makedirs(cache_dir, exist_ok=True)
        os.makedirs(dash_dir, exist_ok=True)
        os.environ["CACHE_DIR"] = cache_dir
        os.environ["SITE_CONFIG"] = os.path.join(td, "site.json")
        os.environ["FEEDS_CONFIG"] = os.path.join(td, "feeds.json")
        os.environ["SCHEDULE_CONFIG"] = os.path.join(td, "schedule.json")
        os.environ["DASHBOARDS_DIR"] = dash_dir

        self._orig_dashboards_dir = dashboards.REGISTRY.dashboards_dir
        dashboards.REGISTRY.dashboards_dir = dash_dir
        with dashboards.REGISTRY._lock:
            dashboards.REGISTRY._dashboards.clear()
            dashboards.REGISTRY._init_builtins()
        dashboards.REGISTRY.reload_custom_dashboards()

        self._orig_site_primary = site_config.SITE_STORE.primary_path
        self._orig_site_path = site_config.SITE_STORE.path
        site_config.SITE_STORE.primary_path = os.environ["SITE_CONFIG"]
        site_config.SITE_STORE.path = os.environ["SITE_CONFIG"]
        site_config.SITE_STORE.reset()

        self._orig_feeds_primary = feeds.FEED_STORE.primary_path
        self._orig_feeds_path = feeds.FEED_STORE.path
        feeds.FEED_STORE.primary_path = os.environ["FEEDS_CONFIG"]
        feeds.FEED_STORE.path = os.environ["FEEDS_CONFIG"]
        feeds.FEED_STORE._stamp = object()
        feeds.FEED_STORE.get()
        with feeds.FEED_MANAGER._lock:
            feeds.FEED_MANAGER._providers.clear()
            feeds.FEED_MANAGER._specs_sig.clear()
            feeds.FEED_MANAGER._seen_feeds_gen = -1
            feeds.FEED_MANAGER._seen_site_gen = -1

        self._orig_sched_path = state_machine.STORE.path
        state_machine.STORE.path = os.environ["SCHEDULE_CONFIG"]
        state_machine.STORE._stamp = object()
        state_machine.STORE.clear_override()
        state_machine.STORE.get()

        device_registry.get_device_registry().clear()

    def tearDown(self):
        for k, val in self._orig_env.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        site_config.SITE_STORE.primary_path = self._orig_site_primary
        site_config.SITE_STORE.path = self._orig_site_path
        site_config.SITE_STORE.reset()

        feeds.FEED_STORE.primary_path = self._orig_feeds_primary
        feeds.FEED_STORE.path = self._orig_feeds_path
        feeds.FEED_STORE._stamp = object()
        feeds.FEED_STORE.get()
        with feeds.FEED_MANAGER._lock:
            feeds.FEED_MANAGER._providers.clear()
            feeds.FEED_MANAGER._specs_sig.clear()
            feeds.FEED_MANAGER._seen_feeds_gen = -1
            feeds.FEED_MANAGER._seen_site_gen = -1

        state_machine.STORE.path = self._orig_sched_path
        state_machine.STORE._stamp = object()
        state_machine.STORE.clear_override()
        state_machine.STORE.get()

        device_registry.get_device_registry().clear()
        dashboards.REGISTRY.dashboards_dir = self._orig_dashboards_dir
        with dashboards.REGISTRY._lock:
            dashboards.REGISTRY._dashboards.clear()
            dashboards.REGISTRY._init_builtins()
        dashboards.REGISTRY.reload_custom_dashboards()
        self._cfg_temp_dir.cleanup()
        super().tearDown()
