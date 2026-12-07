"""Declarative Dashboard Registry & Parser for FolioCast v2.

All built-in and custom dashboards share one unified declarative DSL tree:
- `transit_bus`: Bus hero + nearby micromobility bar (example: NJ Transit Bus 126).
- `transit_rail`: Train/Rail departure board (example: NJ Transit Rail).
- `micromobility`: Bikeshare e-bike grid + transit summary bar (example: Citi Bike).
- `weather`: Current conditions + precipitation gauge + 4-day outlook.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import re
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

from dashboard_dsl import (
    Box,
    ButtonBarWidget,
    EntityListWidget,
    HeaderWidget,
    HStack,
    LayoutNode,
    MetricCardWidget,
    MicromobilityWidget,
    PrecipCardWidget,
    Rect,
    RenderContext,
    TextNoticeWidget,
    TransitDeparturesWidget,
    VStack,
    WeatherForecastWidget,
    WeatherHeroWidget,
    Widget,
    WidgetNode,
)
from paths import resolve_dashboards_dir, resolve_dashboards_fallback_dir

logger = logging.getLogger("dashboards")

DASHBOARD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
RESERVED_DASHBOARD_IDS = frozenset({"auto", "refresh"})
CONFIG_VERSION = 2
MAX_LAYOUT_DEPTH = 16


class DashboardError(ValueError):
    """Raised when a dashboard specification fails validation."""


def _is_read_only_error(err: OSError) -> bool:
    if isinstance(err, PermissionError):
        return True
    if err.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return True
    msg = str(err).lower()
    return "read-only" in msg or "permission denied" in msg


@dataclass
class DashboardSpec:
    """Validated declarative dashboard specification."""

    id: str
    title: str
    button_label: str = ""
    description: str = ""
    version: int = CONFIG_VERSION
    layout_data: dict[str, Any] = field(default_factory=dict)
    explicit_feeds: tuple[str, ...] = ()
    is_builtin: bool = False
    file_path: str | None = None
    file_mtime: float = 0.0

    def __post_init__(self) -> None:
        if not self.button_label:
            self.button_label = self.id.replace("_", " ").upper()[:12]

    def referenced_feeds(self) -> tuple[str, ...]:
        """Returns sorted unique feed IDs referenced by this dashboard's widgets."""
        feeds: set[str] = set(self.explicit_feeds)
        if self.layout_data:
            root = parse_layout_node(self.layout_data)
            feeds |= root.referenced_feeds()
        return tuple(sorted(feeds))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "button_label": self.button_label,
            "description": self.description,
            "version": self.version,
            "layout": self.layout_data,
            "feeds": list(self.referenced_feeds()),
            "is_builtin": self.is_builtin,
        }


def parse_widget(data: dict[str, Any]) -> Widget:
    """Instantiates a FolioCast v2 Widget from JSON."""
    wtype = str(data.get("type") or "").strip().lower()
    try:
        if wtype == "header":
            return HeaderWidget(
                badge=str(data.get("badge", "FOLIOCAST")),
                title=str(data.get("title", "{site.name}")),
                subtitle=str(data.get("subtitle", "{site.region}")),
                show_time=bool(data.get("show_time", True)),
                show_battery=bool(data.get("show_battery", True)),
                show_date=bool(data.get("show_date", True)),
                show_brightness=bool(data.get("show_brightness", True)),
                show_refresh=bool(data.get("show_refresh", True)),
                show_divider=bool(data.get("show_divider", True)),
            )
        if wtype in ("transit_departures", "transit_hero", "transit_bar"):
            default_style = "bar" if wtype == "transit_bar" else "hero"
            return TransitDeparturesWidget(
                feed=str(data.get("feed", "njt_bus")),
                style=str(data.get("style", default_style)),
                title=str(data.get("title", "")),
                max_stops=int(data.get("max_stops", 2)),
                max_departures=int(data.get("max_departures", 5)),
            )
        if wtype in ("micromobility", "micromobility_hero", "micromobility_bar"):
            default_style = "bar" if wtype == "micromobility_bar" else "hero"
            return MicromobilityWidget(
                feed=str(data.get("feed", "citibike")),
                style=str(data.get("style", default_style)),
                title=str(data.get("title", "")),
                max_stations=(
                    int(data["max_stations"])
                    if data.get("max_stations") is not None
                    else None
                ),
            )
        if wtype == "weather_hero":
            return WeatherHeroWidget(
                feed=str(data.get("feed", "weather")),
                show_details=bool(data.get("show_details", True)),
                border=bool(data.get("border", True)),
            )
        if wtype == "precip_card":
            return PrecipCardWidget(
                feed=str(data.get("feed", "weather")),
                title=str(data.get("title", "PRECIPITATION")),
                subtitle=str(data.get("subtitle", "Rain probability today")),
                badge=str(data.get("badge", "TODAY")),
                border=bool(data.get("border", True)),
            )
        if wtype == "weather_forecast":
            return WeatherForecastWidget(
                feed=str(data.get("feed", "weather")),
                days=int(data.get("days", 4)),
                border=bool(data.get("border", True)),
            )
        if wtype == "metric_card":
            return MetricCardWidget(
                title=str(data.get("title", "METRIC")),
                value=data.get("value"),
                feed=data.get("feed"),
                path=str(data.get("path", "")),
                source=data.get("source"),
                unit=str(data.get("unit", "")),
                subtitle=str(data.get("subtitle", "")),
                badge=data.get("badge"),
                border=bool(data.get("border", True)),
            )
        if wtype == "entity_list":
            raw_entities = data.get("entities") or []
            if not isinstance(raw_entities, list) or not all(
                isinstance(e, dict) for e in raw_entities
            ):
                raise DashboardError("entity_list.entities must be a list of objects")
            return EntityListWidget(
                entities=list(raw_entities),
                feed=data.get("feed"),
                title=str(data.get("title", "")),
                border=bool(data.get("border", True)),
            )
        if wtype == "text_notice":
            return TextNoticeWidget(
                title=str(data.get("title", "NOTICE")),
                body=str(data.get("body", "")),
                border=bool(data.get("border", True)),
                badge=data.get("badge", "NOTICE"),
            )
        if wtype == "button_bar":
            raw_btns = data.get("buttons")
            btns: list[tuple[str, str]] | None = None
            if isinstance(raw_btns, list):
                btns = []
                for idx, b in enumerate(raw_btns):
                    if not isinstance(b, (list, tuple)) or len(b) < 2:
                        raise DashboardError(
                            f"button_bar.buttons[{idx}] must be a [label, view] pair"
                        )
                    btns.append((str(b[0]), str(b[1])))
            elif raw_btns is not None:
                raise DashboardError("button_bar.buttons must be a list")
            return ButtonBarWidget(buttons=btns)
    except DashboardError:
        raise
    except (TypeError, ValueError, IndexError) as e:
        raise DashboardError(f"Invalid {wtype!r} widget configuration: {e}") from e
    raise DashboardError(f"Unknown widget type: {wtype!r}")


def parse_layout_node(data: dict[str, Any], _depth: int = 0) -> LayoutNode:
    """Recursively builds a layout tree with explicit axis-specific sizing."""
    if _depth > MAX_LAYOUT_DEPTH:
        raise DashboardError(f"Layout nesting exceeds maximum depth {MAX_LAYOUT_DEPTH}")
    if not isinstance(data, dict):
        raise DashboardError("Layout node must be a JSON object")

    node_type = str(data.get("type") or "").strip().lower()
    try:
        flex = float(data.get("flex", 1.0))
        fixed_width = int(data["width"]) if data.get("width") is not None else None
        fixed_height = int(data["height"]) if data.get("height") is not None else None
        has_padding = "padding" in data
        padding = int(data["padding"]) if has_padding else 0
        padding_x = int(data["padding_x"]) if "padding_x" in data else None
        padding_y = int(data["padding_y"]) if "padding_y" in data else None
        gap = int(data.get("gap", 0))
    except (TypeError, ValueError) as e:
        raise DashboardError(f"Invalid layout dimensions on {node_type!r}: {e}") from e

    if node_type == "vstack":
        raw_children = data.get("children", [])
        if not isinstance(raw_children, list):
            raise DashboardError("vstack.children must be a list")
        children = [parse_layout_node(c, _depth + 1) for c in raw_children]
        return VStack(
            children=children,
            flex=flex,
            fixed_width=fixed_width,
            fixed_height=fixed_height,
            padding=padding,
            padding_x=padding_x,
            padding_y=padding_y,
            gap=gap,
        )
    if node_type == "hstack":
        raw_children = data.get("children", [])
        if not isinstance(raw_children, list):
            raise DashboardError("hstack.children must be a list")
        children = [parse_layout_node(c, _depth + 1) for c in raw_children]
        return HStack(
            children=children,
            flex=flex,
            fixed_width=fixed_width,
            fixed_height=fixed_height,
            padding=padding,
            padding_x=padding_x,
            padding_y=padding_y,
            gap=gap,
        )
    if node_type in ("box", "card"):
        child_raw = data.get("child")
        if not child_raw and "children" in data:
            child_raw = {"type": "vstack", "children": data["children"]}
        if not child_raw:
            raise DashboardError("Box container must have 'child' or 'children'")
        try:
            box_pad = int(data["padding"]) if has_padding else 8
            radius = int(data.get("radius", 6))
        except (TypeError, ValueError) as e:
            raise DashboardError(f"Invalid box properties: {e}") from e
        return Box(
            child=parse_layout_node(child_raw, _depth + 1),
            border=bool(data.get("border", True)),
            fill=data.get("fill"),
            radius=radius,
            padding=box_pad,
            padding_x=padding_x,
            padding_y=padding_y,
            flex=flex,
            fixed_width=fixed_width,
            fixed_height=fixed_height,
        )

    return WidgetNode(
        widget=parse_widget(data),
        flex=flex,
        fixed_width=fixed_width,
        fixed_height=fixed_height,
        padding=padding,
        padding_x=padding_x,
        padding_y=padding_y,
    )


def validate_dashboard_spec(data: Any) -> DashboardSpec:
    """Validates raw v2 dashboard JSON and returns a DashboardSpec."""
    if not isinstance(data, dict):
        raise DashboardError("Dashboard specification must be a JSON object")
    version = data.get("version", CONFIG_VERSION)
    if isinstance(version, bool) or version != CONFIG_VERSION:
        raise DashboardError(
            f"Dashboard version: only version {CONFIG_VERSION} is supported"
        )
    did = str(data.get("id") or "").strip().lower()
    if not did or not DASHBOARD_ID_RE.match(did):
        raise DashboardError(
            f"Invalid dashboard id {did!r}: must match [a-z0-9][a-z0-9_-]{{0,31}}"
        )
    if did in RESERVED_DASHBOARD_IDS:
        raise DashboardError(f"Dashboard id {did!r} is reserved")
    title = str(data.get("title") or "").strip()
    if not title:
        raise DashboardError("Dashboard specification missing required 'title'")
    layout_data = data.get("layout")
    if not isinstance(layout_data, dict) or not layout_data:
        raise DashboardError("Dashboard specification missing required 'layout' object")
    _ = parse_layout_node(layout_data)

    raw_feeds = data.get("feeds") or []
    explicit_feeds = (
        tuple(str(f).strip() for f in raw_feeds if str(f).strip())
        if isinstance(raw_feeds, list)
        else ()
    )
    return DashboardSpec(
        id=did,
        title=title,
        button_label=str(data.get("button_label") or "").strip(),
        description=str(data.get("description") or "").strip(),
        version=CONFIG_VERSION,
        layout_data=layout_data,
        explicit_feeds=explicit_feeds,
    )


# ---------------------------------------------------------------------------
# Built-in Declarative Dashboard Specs
# ---------------------------------------------------------------------------


def _builtin_transit_bus_spec() -> DashboardSpec:
    return DashboardSpec(
        id="transit_bus",
        title="Transit Bus Departures",
        button_label="BUS",
        description="Live bus countdown cards with compact nearby bikeshare strip",
        is_builtin=True,
        layout_data={
            "type": "vstack",
            "padding_x": 20,
            "padding_y": 8,
            "gap": 10,
            "children": [
                {
                    "type": "header",
                    "badge": "BUS",
                    "title": "{site.name}",
                    "subtitle": "{site.region} • Live Bus Departures",
                    "height": 60,
                },
                {
                    "type": "transit_departures",
                    "feed": "njt_bus",
                    "style": "hero",
                    "flex": 3.0,
                },
                {
                    "type": "micromobility",
                    "feed": "citibike",
                    "style": "bar",
                    "height": 68,
                },
                {"type": "button_bar", "height": 38},
            ],
        },
    )


def _builtin_transit_rail_spec() -> DashboardSpec:
    return DashboardSpec(
        id="transit_rail",
        title="Transit Rail Departures",
        button_label="RAIL",
        description="Live rail/train departure board with tracks, train IDs, and status",
        is_builtin=True,
        layout_data={
            "type": "vstack",
            "padding_x": 20,
            "padding_y": 8,
            "gap": 10,
            "children": [
                {
                    "type": "header",
                    "badge": "RAIL",
                    "title": "{site.name}",
                    "subtitle": "{site.region} • Train Departure Board",
                    "height": 60,
                },
                {
                    "type": "transit_departures",
                    "feed": "njt_rail",
                    "style": "hero",
                    "max_departures": 7,
                    "flex": 1.0,
                },
                {"type": "button_bar", "height": 38},
            ],
        },
    )


def _builtin_transit_path_spec() -> DashboardSpec:
    return DashboardSpec(
        id="transit_path",
        title="PATH Rapid Transit",
        button_label="PATH",
        description="Live PATH rapid-transit arrivals grouped by direction with nearby bikeshare strip",
        is_builtin=True,
        layout_data={
            "type": "vstack",
            "padding_x": 20,
            "padding_y": 8,
            "gap": 10,
            "children": [
                {
                    "type": "header",
                    "badge": "PATH",
                    "title": "{site.name}",
                    "subtitle": "{site.region} • Live PATH Trains",
                    "height": 60,
                },
                {
                    "type": "transit_departures",
                    "feed": "path_rail",
                    "style": "hero",
                    "max_stops": 2,
                    "max_departures": 5,
                    "flex": 3.0,
                },
                {
                    "type": "micromobility",
                    "feed": "citibike",
                    "style": "bar",
                    "max_stations": 3,
                    "height": 68,
                },
                {"type": "button_bar", "height": 38},
            ],
        },
    )


def _builtin_micromobility_spec() -> DashboardSpec:
    return DashboardSpec(
        id="micromobility",
        title="Micromobility & Bikeshare",
        button_label="BIKES",
        description="Nearby e-bike & dock inventory with compact transit departure strip",
        is_builtin=True,
        layout_data={
            "type": "vstack",
            "padding_x": 20,
            "padding_y": 8,
            "gap": 10,
            "children": [
                {
                    "type": "header",
                    "badge": "BIKES",
                    "title": "{site.name}",
                    "subtitle": "{site.region} • Live Docks & E-Bikes",
                    "height": 60,
                },
                {
                    "type": "micromobility",
                    "feed": "citibike",
                    "style": "hero",
                    "flex": 3.0,
                },
                {
                    "type": "transit_departures",
                    "feed": "njt_bus",
                    "style": "bar",
                    "height": 68,
                },
                {"type": "button_bar", "height": 38},
            ],
        },
    )


def _builtin_weather_spec() -> DashboardSpec:
    return DashboardSpec(
        id="weather",
        title="Local Weather & Forecast",
        button_label="WEATHER",
        description="Current conditions, precipitation radar gauge, and 4-day outlook",
        is_builtin=True,
        layout_data={
            "type": "vstack",
            "padding_x": 20,
            "padding_y": 8,
            "gap": 10,
            "children": [
                {
                    "type": "header",
                    "badge": "WEATHER",
                    "title": "{site.name}",
                    "subtitle": "{site.region} • Local Weather",
                    "height": 60,
                },
                {
                    "type": "hstack",
                    "flex": 1.7,
                    "gap": 14,
                    "children": [
                        {
                            "type": "weather_hero",
                            "feed": "weather",
                            "flex": 2.1,
                            "show_details": True,
                        },
                        {
                            "type": "precip_card",
                            "feed": "weather",
                            "flex": 1.0,
                        },
                    ],
                },
                {
                    "type": "weather_forecast",
                    "feed": "weather",
                    "flex": 1.0,
                    "days": 4,
                },
                {"type": "button_bar", "height": 38},
            ],
        },
    )


class DashboardRegistry:
    """Thread-safe registry for built-in and hot-reloaded custom v2 dashboards."""

    def __init__(self, dashboards_dir: str | None = None) -> None:
        self._explicit_dir = dashboards_dir is not None
        self.dashboards_dir = dashboards_dir or resolve_dashboards_dir()
        self._dashboards: dict[str, DashboardSpec] = {}
        self._lock = threading.RLock()
        self._init_builtins()
        self.reload_custom_dashboards()

    def _search_dirs(self) -> list[str]:
        dirs: list[str] = []
        if self.dashboards_dir:
            dirs.append(self.dashboards_dir)
        if not self._explicit_dir:
            fb = resolve_dashboards_fallback_dir()
            if fb and os.path.abspath(fb) not in {os.path.abspath(d) for d in dirs}:
                dirs.append(fb)
        return dirs

    def _builtin_map(self) -> dict[str, DashboardSpec]:
        return {
            spec.id: spec
            for spec in (
                _builtin_transit_bus_spec(),
                _builtin_transit_rail_spec(),
                _builtin_transit_path_spec(),
                _builtin_micromobility_spec(),
                _builtin_weather_spec(),
            )
        }

    def _init_builtins(self) -> None:
        self._dashboards.update(self._builtin_map())

    def list_ids(self) -> list[str]:
        self.reload_custom_dashboards()
        with self._lock:
            return list(self._dashboards.keys())

    def view_labels(self) -> dict[str, str]:
        with self._lock:
            return {did: spec.button_label for did, spec in self._dashboards.items()}

    def get(self, dashboard_id: str) -> DashboardSpec | None:
        did = (dashboard_id or "").strip().lower()
        if not did:
            return None
        need_reload = False
        with self._lock:
            spec = self._dashboards.get(did)
            if spec is None:
                need_reload = True
            elif spec.file_path:
                if not os.path.exists(spec.file_path):
                    need_reload = True
                else:
                    try:
                        mtime = os.path.getmtime(spec.file_path)
                        if mtime > spec.file_mtime:
                            with open(spec.file_path, encoding="utf-8") as f:
                                updated = validate_dashboard_spec(json.load(f))
                            updated.file_path = spec.file_path
                            updated.file_mtime = mtime
                            if updated.id != did:
                                self._dashboards.pop(did, None)
                            self._dashboards[updated.id] = updated
                            return updated if updated.id == did else None
                    except Exception as e:
                        logger.warning("Hot-reload error for dashboard %s: %s", did, e)
            if not need_reload:
                return spec
        self.reload_custom_dashboards()
        with self._lock:
            return self._dashboards.get(did)

    def list_all(self) -> list[DashboardSpec]:
        self.reload_custom_dashboards()
        with self._lock:
            return list(self._dashboards.values())

    def register(self, spec: DashboardSpec) -> None:
        with self._lock:
            self._dashboards[spec.id] = spec

    def save_custom_dashboard(self, data: dict[str, Any]) -> DashboardSpec:
        spec = validate_dashboard_spec(data)

        def _write_in_dir(target_dir: str) -> str:
            os.makedirs(target_dir, exist_ok=True)
            file_path = os.path.join(target_dir, f"{spec.id}.json")
            tmp = f"{file_path}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(spec.to_dict(), f, indent=2)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass
                os.replace(tmp, file_path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            return file_path

        try:
            file_path = _write_in_dir(self.dashboards_dir)
        except OSError as err:
            if not _is_read_only_error(err):
                raise DashboardError(
                    f"Failed to save dashboard {spec.id}: {err}"
                ) from err
            fallback_dir = resolve_dashboards_fallback_dir()
            if os.path.abspath(fallback_dir) == os.path.abspath(self.dashboards_dir):
                raise DashboardError(
                    f"Failed to save dashboard {spec.id}: {err}"
                ) from err
            try:
                file_path = _write_in_dir(fallback_dir)
                logger.info(
                    "Dashboards dir %s not writable (%s); saved %s to %s",
                    self.dashboards_dir,
                    err,
                    spec.id,
                    file_path,
                )
            except OSError as ferr:
                raise DashboardError(
                    f"Failed to save dashboard {spec.id} to {self.dashboards_dir} ({err}) and {fallback_dir} ({ferr})"
                ) from ferr

        spec.file_path = file_path
        spec.file_mtime = os.path.getmtime(file_path)
        self.register(spec)
        return spec

    def delete_custom_dashboard(self, dashboard_id: str) -> None:
        """Deletes a custom dashboard JSON file and restores built-in spec if overridden."""
        did = (dashboard_id or "").strip().lower()
        if not did or not DASHBOARD_ID_RE.match(did):
            raise DashboardError(f"Invalid dashboard id {did!r}")
        spec = self.get(did)
        if spec is None:
            raise DashboardError(f"Unknown dashboard {did!r}")
        if spec.is_builtin or not spec.file_path:
            raise DashboardError(f"Cannot delete built-in dashboard {did!r}")
        file_path = spec.file_path
        try:
            if os.path.exists(file_path):
                os.remove(file_path)
        except OSError as err:
            raise DashboardError(f"Failed to delete dashboard {did}: {err}") from err
        with self._lock:
            builtins = self._builtin_map()
            if did in builtins:
                self._dashboards[did] = builtins[did]
            else:
                self._dashboards.pop(did, None)

    def reload_custom_dashboards(self) -> None:
        search_dirs = [d for d in self._search_dirs() if os.path.isdir(d)]
        seen_paths: set[str] = set()
        for dpath in search_dirs:
            for fname in sorted(os.listdir(dpath)):
                if not fname.endswith(".json"):
                    continue
                path = os.path.join(dpath, fname)
                seen_paths.add(path)
                try:
                    mtime = os.path.getmtime(path)
                    with self._lock:
                        existing = next(
                            (
                                s
                                for s in self._dashboards.values()
                                if s.file_path == path
                            ),
                            None,
                        )
                        if existing and existing.file_mtime >= mtime:
                            continue
                    with open(path, encoding="utf-8") as f:
                        spec = validate_dashboard_spec(json.load(f))
                    spec.file_path = path
                    spec.file_mtime = mtime
                    self.register(spec)
                except Exception as e:
                    logger.warning("Failed to load dashboard from %s: %s", path, e)
        with self._lock:
            builtins = self._builtin_map()
            stale_ids = [
                did
                for did, spec in self._dashboards.items()
                if spec.file_path and spec.file_path not in seen_paths
            ]
            for did in stale_ids:
                if did in builtins:
                    self._dashboards[did] = builtins[did]
                else:
                    self._dashboards.pop(did, None)

    def render(self, dashboard_id: str, draw: Any, ctx: RenderContext) -> bool:
        """Renders the declarative dashboard tree onto draw; draws honest error card on failure."""
        spec = self.get(dashboard_id)
        if spec is None:
            return False
        canvas_rect = Rect(0, 0, ctx.width, ctx.height)
        try:
            root = parse_layout_node(spec.layout_data)
            root.layout_and_render(draw, canvas_rect, ctx)
            if ctx.presentation != "interactive" and not root.has_button_bar():
                ButtonBarWidget().render(
                    draw,
                    Rect(20, max(0, ctx.height - 46), ctx.width - 20, ctx.height - 6),
                    ctx,
                )
            return True
        except Exception as e:
            logger.error("Error rendering dashboard %s: %s", dashboard_id, e)
            TextNoticeWidget(
                title=f"Dashboard Render Error ({dashboard_id})",
                body=f"Could not render layout: {e}",
                badge="ERROR",
            ).render(draw, canvas_rect.inset(24), ctx)
            return True


REGISTRY = DashboardRegistry()
