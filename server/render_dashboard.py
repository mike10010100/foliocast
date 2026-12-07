"""Unified FolioCast v2 dashboard rendering entry point."""

from __future__ import annotations

import datetime
import sys
from typing import Any

from canvas import HEIGHT, WIDTH, ScaledDraw
from dashboard_dsl import RenderContext, TextNoticeWidget
from dashboards import REGISTRY, DashboardRegistry
from feeds import FEED_MANAGER, FeedManager
from observations import Observation
from PIL import Image, ImageDraw
from site_config import SITE_STORE, SiteConfig, site_now


def resolve_view(
    view: str = "auto",
    hour: int | None = None,
    registry: DashboardRegistry | None = None,
) -> str:
    """Resolves a requested view against registered dashboards or time-of-day default."""
    reg = registry or REGISTRY
    v = (view or "auto").strip().lower()
    if v and v != "auto" and reg.get(v) is not None:
        return v
    h = site_now().hour if hour is None else hour
    if 5 <= h < 12:
        return "micromobility"
    if 22 <= h or h < 5:
        return "weather"
    return "transit_bus"


def render_dashboard_image(
    view: str = "auto",
    *,
    site: SiteConfig | None = None,
    observations: dict[str, Observation[Any]] | None = None,
    feed_manager: FeedManager | None = None,
    registry: DashboardRegistry | None = None,
    is_mock: bool = False,
    allow_realtime: bool = True,
    batt_level: int | None = None,
    is_charging: bool = False,
    width: int = WIDTH,
    height: int = HEIGHT,
    scale: float = 1.0,
    presentation: str = "interactive",
    status_note: str = "",
    available_views: list[str] | None = None,
    now: datetime.datetime | None = None,
) -> tuple[Image.Image, str, dict[str, Observation[Any]]]:
    """Renders a dashboard into a PIL Image, fetching only referenced feeds on demand."""
    reg = registry or REGISTRY
    fm = feed_manager or FEED_MANAGER
    active_site = site or SITE_STORE.get()
    dt = now or site_now(active_site)
    active_view = resolve_view(view, hour=dt.hour, registry=reg)
    spec = reg.get(active_view)

    if observations is not None:
        obs_map = dict(observations)
    elif spec is not None:
        obs_map = fm.fetch_many(
            spec.referenced_feeds(),
            active_site,
            is_mock=is_mock,
            allow_realtime=allow_realtime,
            now=dt,
        )
    else:
        obs_map = {}

    if "system" in obs_map:
        sys_obs = obs_map["system"]
        sys_raw = sys_obs.data
        if isinstance(sys_raw, dict):
            sys_data = dict(sys_raw)
            if batt_level is not None:
                sys_data["batt_level"] = batt_level
            if not is_mock:
                sys_data["is_charging"] = is_charging
            obs_map["system"] = Observation(
                data=sys_data,
                status=sys_obs.status,
                as_of=sys_obs.as_of,
                source=sys_obs.source,
                is_live=sys_obs.is_live,
                is_mock=sys_obs.is_mock,
                error=sys_obs.error,
            )

    native_w = max(1, int(round(width * scale)))
    native_h = max(1, int(round(height * scale)))
    img = Image.new("RGB", (native_w, native_h), color="white")
    draw = ScaledDraw(ImageDraw.Draw(img), scale)

    ctx = RenderContext(
        now=dt,
        site=active_site,
        observations=obs_map,
        batt_level=batt_level,
        is_charging=is_charging,
        presentation=presentation,
        status_note=status_note,
        active_view=active_view,
        available_views=list(
            available_views
            or ["transit_bus", "transit_rail", "micromobility", "weather"]
        ),
        view_labels=reg.view_labels(),
        is_mock=is_mock,
        width=width,
        height=height,
    )

    if not reg.render(active_view, draw, ctx):
        from dashboard_dsl import Rect

        TextNoticeWidget(
            title="Unknown Dashboard",
            body=f"Dashboard {active_view!r} is not registered.",
            badge="404",
        ).render(draw, Rect(24, 24, width - 24, height - 24), ctx)

    return img, active_view, obs_map


def render_dashboard(
    view: str = "auto",
    output_path: Any = "dashboard.png",
    **kwargs: Any,
) -> Any:
    """Renders a dashboard and saves PNG bytes to output_path (path or BytesIO)."""
    img, active_view, _ = render_dashboard_image(view=view, **kwargs)
    img.save(output_path, "PNG")
    return output_path


if __name__ == "__main__":  # pragma: no cover
    use_mock = "--mock" in sys.argv
    view_arg = "auto"
    for arg in sys.argv[1:]:
        if arg.startswith("--view="):
            view_arg = arg.split("=", 1)[1]
    out = render_dashboard(view=view_arg, output_path="dashboard.png", is_mock=use_mock)
    print(f"Rendered {view_arg} -> {out}")
