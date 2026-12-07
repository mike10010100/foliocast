"""Declarative E-Ink Design Language & Rect-Bound Widget Engine for FolioCast v2.

Every widget renders strictly inside its allocated `Rect`, consumes typed
`Observation[T]` envelopes from `RenderContext.observations`, and carries zero
hardcoded city, agency, or coordinate assumptions.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

from canvas import (
    HEIGHT,
    WIDTH,
    draw_battery_indicator,
    draw_bottom_button_bar,
    draw_brightness_button,
    draw_centered_text,
    draw_header_badge,
    draw_mock_badge,
    draw_refresh_button,
    draw_status_strip,
    draw_vector_bolt,
    ellipsize_to_width,
    format_hero_eta,
    get_font,
    mock_badge_width,
    resolve_departure_badge,
)
from observations import (
    STATUS_EMPTY,
    STATUS_ERROR,
    STATUS_STALE,
    MicromobilitySnapshot,
    Observation,
    TransitSnapshot,
    TransitStopSchedule,
    WeatherData,
)
from providers.http_json import resolve_field_path
from site_config import SiteConfig, default_site_config, site_timezone
from weather_icons import draw_weather_icon


@dataclass(frozen=True)
class Rect:
    """Bounding rectangle in logical design coordinates."""

    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def w(self) -> int:
        return max(0, self.x1 - self.x0)

    @property
    def h(self) -> int:
        return max(0, self.y1 - self.y0)

    def inset(self, pad_x: int, pad_y: int | None = None) -> Rect:
        py = pad_x if pad_y is None else pad_y
        return Rect(
            x0=self.x0 + pad_x,
            y0=self.y0 + py,
            x1=max(self.x0 + pad_x, self.x1 - pad_x),
            y1=max(self.y0 + py, self.y1 - py),
        )


@dataclass
class RenderContext:
    """All site identity, feed observations, and presentation state for rendering."""

    now: datetime.datetime
    site: SiteConfig = field(default_factory=default_site_config)
    observations: dict[str, Observation[Any]] = field(default_factory=dict)
    batt_level: int | None = None
    is_charging: bool = False
    presentation: str = "interactive"
    status_note: str = ""
    active_view: str = "transit_bus"
    available_views: list[str] = field(default_factory=list)
    view_labels: dict[str, str] = field(default_factory=dict)
    is_mock: bool = False
    width: int = WIDTH
    height: int = HEIGHT

    def get_obs(self, feed_id: str) -> Observation[Any] | None:
        return self.observations.get(feed_id)

    def resolve_text(self, template: str) -> str:
        """Expands {site.name}, {site.city}, {site.state}, {site.region} placeholders."""
        if "{" not in template:
            return template
        return (
            template.replace("{site.name}", self.site.name)
            .replace("{site.city}", self.site.city)
            .replace("{site.state}", self.site.state)
            .replace("{site.country}", self.site.country)
            .replace("{site.region}", self.site.display_region)
        )


class Widget:
    """Base class for all FolioCast v2 dashboard widgets."""

    def referenced_feeds(self) -> set[str]:
        return set()

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Layout Containers
# ---------------------------------------------------------------------------


class LayoutNode:
    """A node in the declarative layout tree with axis-specific sizing."""

    def __init__(
        self,
        flex: float = 1.0,
        fixed_width: int | None = None,
        fixed_height: int | None = None,
        padding: int = 0,
        gap: int = 0,
        padding_x: int | None = None,
        padding_y: int | None = None,
    ) -> None:
        self.flex = flex
        self.fixed_width = fixed_width
        self.fixed_height = fixed_height
        self.padding = padding
        self.gap = gap
        self.padding_x = padding if padding_x is None else padding_x
        self.padding_y = padding if padding_y is None else padding_y

    def get_inner_rect(self, rect: Rect) -> Rect:
        if self.padding_x > 0 or self.padding_y > 0:
            return rect.inset(self.padding_x, self.padding_y)
        return rect

    def referenced_feeds(self) -> set[str]:
        return set()

    def has_button_bar(self) -> bool:
        return False

    def layout_and_render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        raise NotImplementedError


class WidgetNode(LayoutNode):
    """Leaf layout node wrapping a Widget."""

    def __init__(
        self,
        widget: Widget,
        flex: float = 1.0,
        fixed_width: int | None = None,
        fixed_height: int | None = None,
        padding: int = 0,
        padding_x: int | None = None,
        padding_y: int | None = None,
    ) -> None:
        super().__init__(
            flex=flex,
            fixed_width=fixed_width,
            fixed_height=fixed_height,
            padding=padding,
            padding_x=padding_x,
            padding_y=padding_y,
        )
        self.widget = widget

    def referenced_feeds(self) -> set[str]:
        return self.widget.referenced_feeds()

    def has_button_bar(self) -> bool:
        return isinstance(self.widget, ButtonBarWidget)

    def layout_and_render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        self.widget.render(draw, self.get_inner_rect(rect), ctx)


def _allocate_axis(
    children: list[LayoutNode], total: int, gap: int, axis: str
) -> list[int]:
    """Allocates sizes along main axis respecting explicit fixed sizes without clobbering."""
    if not children:
        return []
    avail = max(0, total - (len(children) - 1) * gap)
    fixed_sizes = [c.fixed_height if axis == "y" else c.fixed_width for c in children]
    fixed_sum = sum(s for s in fixed_sizes if s is not None)
    flex_avail = max(0, avail - fixed_sum)
    flex_indices = [
        i
        for i, (c, fs) in enumerate(zip(children, fixed_sizes, strict=True))
        if fs is None and c.flex > 0
    ]
    flex_sum = sum(children[i].flex for i in flex_indices) or 1.0

    sizes = [0] * len(children)
    used_flex = 0
    for i, (c, fs) in enumerate(zip(children, fixed_sizes, strict=True)):
        if fs is not None:
            sizes[i] = max(0, fs)
        elif i in flex_indices:
            if i == flex_indices[-1]:
                sizes[i] = max(0, flex_avail - used_flex)
            else:
                alloc = int(round((c.flex / flex_sum) * flex_avail))
                sizes[i] = max(0, alloc)
                used_flex += sizes[i]
    return sizes


class VStack(LayoutNode):
    """Vertical stack dividing height among children."""

    def __init__(
        self,
        children: list[LayoutNode] | None = None,
        flex: float = 1.0,
        fixed_width: int | None = None,
        fixed_height: int | None = None,
        padding: int = 0,
        gap: int = 0,
        padding_x: int | None = None,
        padding_y: int | None = None,
    ) -> None:
        super().__init__(
            flex=flex,
            fixed_width=fixed_width,
            fixed_height=fixed_height,
            padding=padding,
            gap=gap,
            padding_x=padding_x,
            padding_y=padding_y,
        )
        self.children = list(children or [])

    def referenced_feeds(self) -> set[str]:
        out: set[str] = set()
        for c in self.children:
            out |= c.referenced_feeds()
        return out

    def has_button_bar(self) -> bool:
        return any(c.has_button_bar() for c in self.children)

    def layout_and_render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        if not self.children:
            return
        r = self.get_inner_rect(rect)
        if r.w <= 0 or r.h <= 0:
            return
        sizes = _allocate_axis(self.children, r.h, self.gap, "y")
        curr_y = r.y0
        for child, child_h in zip(self.children, sizes, strict=True):
            y1 = min(r.y1, curr_y + child_h)
            if y1 > curr_y:
                child_rect = Rect(r.x0, curr_y, r.x1, y1)
                child.layout_and_render(draw, child_rect, ctx)
            curr_y += child_h + self.gap


class HStack(LayoutNode):
    """Horizontal stack dividing width among children."""

    def __init__(
        self,
        children: list[LayoutNode] | None = None,
        flex: float = 1.0,
        fixed_width: int | None = None,
        fixed_height: int | None = None,
        padding: int = 0,
        gap: int = 0,
        padding_x: int | None = None,
        padding_y: int | None = None,
    ) -> None:
        super().__init__(
            flex=flex,
            fixed_width=fixed_width,
            fixed_height=fixed_height,
            padding=padding,
            gap=gap,
            padding_x=padding_x,
            padding_y=padding_y,
        )
        self.children = list(children or [])

    def referenced_feeds(self) -> set[str]:
        out: set[str] = set()
        for c in self.children:
            out |= c.referenced_feeds()
        return out

    def has_button_bar(self) -> bool:
        return any(c.has_button_bar() for c in self.children)

    def layout_and_render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        if not self.children:
            return
        r = self.get_inner_rect(rect)
        if r.w <= 0 or r.h <= 0:
            return
        sizes = _allocate_axis(self.children, r.w, self.gap, "x")
        curr_x = r.x0
        for child, child_w in zip(self.children, sizes, strict=True):
            x1 = min(r.x1, curr_x + child_w)
            if x1 > curr_x:
                child_rect = Rect(curr_x, r.y0, x1, r.y1)
                child.layout_and_render(draw, child_rect, ctx)
            curr_x += child_w + self.gap


class Box(LayoutNode):
    """Bordered card container."""

    def __init__(
        self,
        child: LayoutNode,
        border: bool = True,
        fill: str | None = None,
        radius: int = 6,
        border_width: int = 1,
        padding: int = 8,
        padding_x: int | None = None,
        padding_y: int | None = None,
        flex: float = 1.0,
        fixed_width: int | None = None,
        fixed_height: int | None = None,
    ) -> None:
        super().__init__(
            flex=flex,
            fixed_width=fixed_width,
            fixed_height=fixed_height,
            padding=padding,
            padding_x=padding_x,
            padding_y=padding_y,
        )
        self.child = child
        self.border = border
        self.fill = fill
        self.radius = radius
        self.border_width = border_width

    def referenced_feeds(self) -> set[str]:
        return self.child.referenced_feeds()

    def has_button_bar(self) -> bool:
        return self.child.has_button_bar()

    def layout_and_render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        if self.fill or self.border:
            draw.rounded_rectangle(
                [rect.x0, rect.y0, rect.x1, rect.y1],
                radius=self.radius,
                fill=self.fill or "white",
                outline="black" if self.border else None,
                width=self.border_width if self.border else 0,
            )
        self.child.layout_and_render(draw, self.get_inner_rect(rect), ctx)


# ---------------------------------------------------------------------------
# Chrome & Utility Widgets
# ---------------------------------------------------------------------------


def _draw_card_frame(
    draw: Any, rect: Rect, title: str, badge: str = "", header_h: int = 36
) -> int:
    """Draws a crisp bordered e-ink card with shaded title header and returns body y0."""
    draw.rounded_rectangle(
        [rect.x0, rect.y0, rect.x1, rect.y1],
        radius=10,
        fill="white",
        outline="black",
        width=2,
    )
    draw.rounded_rectangle(
        [rect.x0, rect.y0, rect.x1, rect.y0 + header_h],
        radius=10,
        fill="#f2f2f2",
        outline="black",
        width=2,
    )
    draw.rectangle(
        [rect.x0 + 1, rect.y0 + header_h - 10, rect.x1 - 1, rect.y0 + header_h],
        fill="#f2f2f2",
    )
    draw.line(
        [(rect.x0, rect.y0 + header_h), (rect.x1, rect.y0 + header_h)],
        fill="black",
        width=2,
    )
    badge_w = 0
    if badge:
        font_badge = get_font(11, bold=True)
        bb = draw.textbbox((0, 0), badge, font=font_badge)
        bw = int(round(bb[2] - bb[0]))
        bx0 = rect.x1 - bw - 22
        by0 = rect.y0 + 7
        by1 = rect.y0 + header_h - 7
        draw.rounded_rectangle(
            [bx0, by0, rect.x1 - 10, by1],
            radius=4,
            fill="black",
        )
        draw_centered_text(
            draw, bx0, by0, rect.x1 - 10, by1, badge, font_badge, "white"
        )
        badge_w = bw + 28
    font_title = get_font(14 if header_h >= 34 else 12, bold=True)
    fit_title = ellipsize_to_width(
        draw, title, font_title, max(40, rect.w - 28 - badge_w)
    )
    tb = draw.textbbox((0, 0), fit_title, font=font_title)
    ty = rect.y0 + (header_h - (tb[3] - tb[1])) / 2.0 - tb[1]
    draw.text(
        (rect.x0 + 14, ty),
        fit_title,
        fill="black",
        font=font_title,
    )
    return rect.y0 + header_h


_CLOCK_EXTRACT_RE = re.compile(r"\b(\d{1,2}:\d{2}\s*[AP]M)\b", re.IGNORECASE)


def _format_dep_clock(dep: Any, site: SiteConfig) -> str:
    """Returns a concise local departure clock string ('12:35 AM') when available."""
    if dep.epoch is not None:
        try:
            tz = ZoneInfo(site.timezone)
        except Exception:
            tz = None
        dt = (
            datetime.datetime.fromtimestamp(float(dep.epoch), tz=tz)
            if tz is not None
            else datetime.datetime.fromtimestamp(float(dep.epoch))
        )
        return dt.strftime("%I:%M %p").lstrip("0")
    m = _CLOCK_EXTRACT_RE.search(dep.eta_text or "")
    return m.group(1).upper() if m else ""


def _clean_headsign(route: str, headsign: str) -> str:
    """Strips a duplicated leading route prefix from a departure headsign."""
    hs = (headsign or "").strip()
    rt = (route or "").strip()
    if rt and hs.upper().startswith(rt.upper() + " "):
        trimmed = hs[len(rt) :].strip(" -•:")
        if trimmed:
            return trimmed
    return hs


def _format_as_of(as_of: float | None, tz: datetime.tzinfo | None = None) -> str:
    if not as_of:
        return "STALE"
    dt = (
        datetime.datetime.fromtimestamp(as_of, tz=tz)
        if tz is not None
        else datetime.datetime.fromtimestamp(as_of)
    )
    return f"AS OF {dt.strftime('%I:%M %p').lstrip('0')}"


class HeaderWidget(Widget):
    """Standard dashboard header with fixed-coordinate action cluster."""

    def __init__(
        self,
        badge: str = "FOLIOCAST",
        title: str = "{site.name}",
        subtitle: str = "{site.region}",
        show_time: bool = True,
        show_battery: bool = True,
        show_date: bool = True,
        show_brightness: bool = True,
        show_refresh: bool = True,
        show_divider: bool = True,
    ) -> None:
        self.badge = badge
        self.title = title
        self.subtitle = subtitle
        self.show_time = show_time
        self.show_battery = show_battery
        self.show_date = show_date
        self.show_brightness = show_brightness
        self.show_refresh = show_refresh
        self.show_divider = show_divider

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        font_title = get_font(20, bold=True)
        font_sub = get_font(12, bold=False)
        font_time = get_font(18, bold=True)

        time_str = ctx.now.strftime("%-I:%M %p")
        date_str = ctx.now.strftime("%A, %b %-d")

        btn_size = 34
        y_btn = rect.y0 + max(2, (rect.h - btn_size) // 2)
        y_top = y_btn - 1
        y_sub = y_top + 23

        time_x = rect.x1
        if self.show_time:
            tb = draw.textbbox((0, 0), time_str, font=font_time)
            time_x = int(round(rect.x1 - (tb[2] - tb[0])))
            draw.text((time_x, y_top), time_str, fill="black", font=font_time)

        date_x = rect.x1
        if self.show_date:
            db = draw.textbbox((0, 0), date_str, font=font_sub)
            date_x = int(round(rect.x1 - (db[2] - db[0])))
            draw.text((date_x, y_sub), date_str, fill="#555555", font=font_sub)

        # Fixed-coordinate action cluster immune to clock/date width jitter
        # Clock column reserves rect.x1 - 124 .. rect.x1 (656..780 on 800px canvas)
        right_boundary = min(time_x, date_x)
        if ctx.presentation == "interactive":
            if self.show_refresh:
                refresh_x0 = rect.x1 - 170  # 610..644 when rect.x1=780
                draw_refresh_button(draw, refresh_x0, y_btn, size=btn_size)
                right_boundary = refresh_x0
            if self.show_brightness:
                bright_x0 = rect.x1 - 216  # 564..598 when rect.x1=780 (fixed Go hitbox)
                draw_brightness_button(draw, bright_x0, y_btn, size=btn_size)
                right_boundary = bright_x0

        batt_x = right_boundary
        if self.show_battery and ctx.batt_level is not None:
            font_batt = get_font(13, bold=True)
            label = f"{ctx.batt_level}%"
            bb = draw.textbbox((0, 0), label, font=font_batt)
            bolt_w = 13 if ctx.is_charging else 0
            total_w = int(round(bolt_w + (bb[2] - bb[0]) + 6 + 31))
            batt_x = right_boundary - total_w - 12
            y_batt = rect.y0 + (rect.h - 16) // 2
            draw_battery_indicator(
                draw,
                batt_x,
                y_batt,
                ctx.batt_level,
                is_charging=ctx.is_charging,
                font=font_batt,
            )
            right_boundary = batt_x

        if ctx.is_mock:
            font_mock = get_font(10, bold=True)
            mw = mock_badge_width(draw, font_mock)
            mock_x = right_boundary - mw - 10
            y_mock = rect.y0 + (rect.h - 20) // 2
            draw_mock_badge(draw, mock_x, y_mock, font=font_mock)
            right_boundary = mock_x

        badge_text = ctx.resolve_text(self.badge)
        bx1 = draw_header_badge(draw, rect.x0, y_btn, badge_text, font_title, pad_x=12)
        avail_w = max(40, right_boundary - bx1 - 16)
        title_text = ellipsize_to_width(
            draw, ctx.resolve_text(self.title), font_title, avail_w
        )
        draw.text((bx1 + 12, y_top), title_text, fill="black", font=font_title)
        sub_text = ellipsize_to_width(
            draw, ctx.resolve_text(self.subtitle), font_sub, avail_w
        )
        draw.text((bx1 + 12, y_sub), sub_text, fill="#555555", font=font_sub)

        if self.show_divider:
            draw.line([(rect.x0, rect.y1), (rect.x1, rect.y1)], fill="black", width=2)


class ButtonBarWidget(Widget):
    """Dynamic bottom view-switcher bar (or inert status strip when non-interactive)."""

    def __init__(self, buttons: list[tuple[str, str]] | None = None) -> None:
        self.custom_buttons = buttons

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        if ctx.presentation != "interactive":
            draw_status_strip(
                draw, rect.x0, rect.y0, rect.x1, rect.y1, note=ctx.status_note
            )
            return

        if self.custom_buttons:
            btn_list = list(self.custom_buttons)
        else:
            views = list(ctx.available_views[:5]) or [
                "transit_bus",
                "transit_rail",
                "micromobility",
                "weather",
            ]
            btn_list = [
                (ctx.view_labels.get(v, v.replace("_", " ").upper()), v) for v in views
            ]

        draw_bottom_button_bar(
            draw,
            rect.x0,
            rect.y0,
            rect.x1,
            rect.y1,
            buttons=btn_list,
            active_view=ctx.active_view,
        )


# ---------------------------------------------------------------------------
# Generic Data Widgets
# ---------------------------------------------------------------------------


class MetricCardWidget(Widget):
    """Pure generic KPI card binding to any feed field or static value."""

    def __init__(
        self,
        title: str,
        value: Any = None,
        feed: str | None = None,
        path: str = "",
        source: str | None = None,
        unit: str = "",
        subtitle: str = "",
        badge: str | None = None,
        border: bool = True,
    ) -> None:
        self.title = title
        self.value = value
        self.feed = feed
        self.path = path
        self.source = source
        self.unit = unit
        self.subtitle = subtitle
        self.badge = badge
        self.border = border

    def referenced_feeds(self) -> set[str]:
        feeds: set[str] = set()
        if self.feed:
            feeds.add(self.feed)
        elif self.source and "." in self.source:
            feeds.add(self.source.split(".", 1)[0])
        return feeds

    def _resolve_value(self, ctx: RenderContext) -> str:
        if self.feed:
            obs = ctx.get_obs(self.feed)
            if obs and obs.data is not None:
                raw = obs.data.to_dict() if hasattr(obs.data, "to_dict") else obs.data
                val = resolve_field_path(raw, self.path) if self.path else raw
                if val is not None:
                    return str(val)
        elif self.source:
            if self.source in ("battery", "battery_level"):
                return str(ctx.batt_level if ctx.batt_level is not None else "--")
            if "." in self.source:
                fid, field_path = self.source.split(".", 1)
                obs = ctx.get_obs(fid)
                if obs and obs.data is not None:
                    raw = (
                        obs.data.to_dict() if hasattr(obs.data, "to_dict") else obs.data
                    )
                    val = resolve_field_path(raw, field_path)
                    if val is not None:
                        return str(val)
        return str(self.value) if self.value is not None else "--"

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        pad = 12
        if self.border:
            body_y0 = _draw_card_frame(
                draw,
                rect,
                ctx.resolve_text(self.title).upper(),
                badge=self.badge or "",
                header_h=34 if rect.h >= 120 else 28,
            )
        else:
            font_title = get_font(12, bold=True)
            fit_t = ellipsize_to_width(
                draw, ctx.resolve_text(self.title).upper(), font_title, rect.w - pad * 2
            )
            draw.text(
                (rect.x0 + pad, rect.y0 + 4), fit_t, fill="#555555", font=font_title
            )
            body_y0 = rect.y0 + 22

        val_str = self._resolve_value(ctx)
        font_val = get_font(44 if rect.h >= 130 else 32, bold=True)
        font_unit = get_font(18, bold=True)
        font_sub = get_font(12, bold=False)

        unit_w = 0
        if self.unit:
            ub = draw.textbbox((0, 0), self.unit, font=font_unit)
            unit_w = int(round((ub[2] - ub[0]) + 8))
        val_fit = ellipsize_to_width(
            draw, val_str, font_val, max(24, rect.w - pad * 2 - unit_w)
        )
        draw.text((rect.x0 + pad, body_y0 + 10), val_fit, fill="black", font=font_val)
        if self.unit:
            vb = draw.textbbox((0, 0), val_fit, font=font_val)
            draw.text(
                (rect.x0 + pad + (vb[2] - vb[0]) + 4, body_y0 + 24),
                self.unit,
                fill="#444444",
                font=font_unit,
            )
        if self.subtitle:
            sub = ellipsize_to_width(
                draw, ctx.resolve_text(self.subtitle), font_sub, rect.w - pad * 2
            )
            draw.text((rect.x0 + pad, rect.y1 - 24), sub, fill="#555555", font=font_sub)


class EntityListWidget(Widget):
    """Vertical list of labeled state rows (Home Assistant, IoT, system status)."""

    def __init__(
        self,
        entities: list[dict[str, Any]],
        feed: str | None = None,
        title: str = "",
        border: bool = True,
    ) -> None:
        self.entities = entities
        self.feed = feed
        self.title = title
        self.border = border

    def referenced_feeds(self) -> set[str]:
        feeds: set[str] = set()
        if self.feed:
            feeds.add(self.feed)
        for ent in self.entities:
            if ent.get("feed"):
                feeds.add(str(ent["feed"]))
            elif ent.get("source") and "." in str(ent["source"]):
                feeds.add(str(ent["source"]).split(".", 1)[0])
        return feeds

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        if self.border and self.title:
            body_y0 = _draw_card_frame(draw, rect, ctx.resolve_text(self.title).upper())
        elif self.border:
            draw.rounded_rectangle(
                [rect.x0, rect.y0, rect.x1, rect.y1],
                radius=8,
                fill="white",
                outline="black",
                width=2,
            )
            body_y0 = rect.y0
        else:
            body_y0 = rect.y0

        if not self.entities:
            return

        pad = 12
        avail_h = max(24, rect.y1 - body_y0 - pad)
        row_h = max(28, avail_h // len(self.entities))
        font_name = get_font(13, bold=True)
        font_state = get_font(12, bold=True)
        font_sub = get_font(10, bold=False)

        for i, ent in enumerate(self.entities):
            y0 = body_y0 + 6 + i * row_h
            if y0 + 22 > rect.y1:
                break
            if i > 0:
                draw.line(
                    [(rect.x0 + pad, y0 - 2), (rect.x1 - pad, y0 - 2)],
                    fill="#e0e0e0",
                    width=1,
                )
            raw_state = ent.get("state")
            if raw_state is None:
                fid = ent.get("feed") or self.feed
                path = ent.get("path", "")
                source = ent.get("source", "")
                if not fid and "." in source:
                    fid, path = source.split(".", 1)
                if fid:
                    obs = ctx.get_obs(str(fid))
                    if obs and obs.data is not None:
                        data = (
                            obs.data.to_dict()
                            if hasattr(obs.data, "to_dict")
                            else obs.data
                        )
                        raw_state = resolve_field_path(data, path) if path else data
            state_str = str(raw_state if raw_state is not None else "--").upper()
            max_state_text_w = max(24, int(rect.w * 0.45) - 16)
            state_fit = ellipsize_to_width(
                draw, state_str, font_state, max_state_text_w
            )
            sb = draw.textbbox((0, 0), state_fit, font=font_state)
            sw = int(round((sb[2] - sb[0]) + 16))
            sx0 = max(rect.x0 + pad + 44, rect.x1 - pad - sw)
            is_active = state_str in ("ON", "OPEN", "ACTIVE", "RUNNING", "HOME", "OK")
            draw.rounded_rectangle(
                [sx0, y0 + 4, rect.x1 - pad, y0 + 24],
                radius=4,
                fill="black" if is_active else "#f0f0f0",
                outline="black" if is_active else "#cccccc",
                width=1,
            )
            draw.text(
                (sx0 + 8, y0 + 7),
                state_fit,
                fill="white" if is_active else "black",
                font=font_state,
            )

            name_w = max(40, sx0 - (rect.x0 + pad) - 10)
            name = ellipsize_to_width(
                draw, str(ent.get("name", "Unknown")), font_name, name_w
            )
            draw.text((rect.x0 + pad, y0 + 3), name, fill="black", font=font_name)
            sub = str(ent.get("subtitle") or "")
            if sub and row_h >= 36:
                draw.text(
                    (rect.x0 + pad, y0 + 20),
                    ellipsize_to_width(draw, sub, font_sub, name_w),
                    fill="#666666",
                    font=font_sub,
                )


class TextNoticeWidget(Widget):
    """Clean notice / alert / error card with simple word-wrapping inside rect."""

    def __init__(
        self,
        title: str,
        body: str,
        border: bool = True,
        badge: str | None = "NOTICE",
    ) -> None:
        self.title = title
        self.body = body
        self.border = border
        self.badge = badge

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        if self.border:
            body_y0 = _draw_card_frame(
                draw, rect, ctx.resolve_text(self.title).upper(), badge=self.badge or ""
            )
        else:
            body_y0 = rect.y0 + 4

        pad = 14
        font_body = get_font(13, bold=False)
        max_w = max(40, rect.w - pad * 2)
        words = ctx.resolve_text(self.body).split()
        lines: list[str] = []
        curr = ""
        for w in words:
            trial = f"{curr} {w}".strip()
            if draw.textbbox((0, 0), trial, font=font_body)[2] <= max_w:
                curr = trial
            else:
                if curr:
                    lines.append(curr)
                curr = w
        if curr:
            lines.append(curr)

        y = body_y0 + 12
        for line in lines:
            if y + 18 > rect.y1 - 8:
                break
            draw.text(
                (rect.x0 + pad, y),
                ellipsize_to_width(draw, line, font_body, max_w),
                fill="#222222",
                font=font_body,
            )
            y += 20


# ---------------------------------------------------------------------------
# Weather & Precipitation Widgets
# ---------------------------------------------------------------------------


class WeatherHeroWidget(Widget):
    """Location- and unit-agnostic current weather conditions hero card."""

    def __init__(
        self, feed: str = "weather", show_details: bool = True, border: bool = True
    ) -> None:
        self.feed = feed
        self.show_details = show_details
        self.border = border

    def referenced_feeds(self) -> set[str]:
        return {self.feed}

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        obs = ctx.get_obs(self.feed)
        wx: WeatherData | None = (
            obs.data
            if (obs is not None and isinstance(obs.data, WeatherData))
            else None
        )
        badge_text = (
            _format_as_of(obs.as_of, tz=site_timezone(ctx.site))
            if (obs is not None and obs.status == STATUS_STALE)
            else ""
        )
        body_y0 = (
            _draw_card_frame(
                draw, rect, "CURRENT CONDITIONS", badge=badge_text, header_h=40
            )
            if self.border
            else rect.y0
        )
        if wx is None:
            draw.text(
                (rect.x0 + 16, body_y0 + 24),
                "Weather telemetry unavailable — retrying",
                fill="black",
                font=get_font(15, bold=True),
            )
            return

        is_tall = rect.h >= 240
        body_top = body_y0 + (16 if is_tall else 10)
        icon_size = 82 if is_tall else (66 if rect.h >= 180 else 48)
        draw_weather_icon(
            draw, rect.x0 + 16, body_top, size=icon_size, glyph=wx.condition_glyph
        )

        font_temp = get_font(68 if is_tall else 52, bold=True)
        font_deg = get_font(26 if is_tall else 22, bold=True)
        temp_x = rect.x0 + icon_size + 26
        temp_str = str(wx.temp)
        draw.text((temp_x, body_top - 4), temp_str, fill="black", font=font_temp)
        tb = draw.textbbox((0, 0), temp_str, font=font_temp)
        tw = int(round(tb[2] - tb[0]))
        draw.text(
            (temp_x + tw + 2, body_top + 4), wx.temp_unit, fill="black", font=font_deg
        )

        hl_x = temp_x + tw + 46
        max_cond_w = max(40, (rect.x1 - 14) - hl_x)
        font_cond = get_font(20 if is_tall else 17, bold=True)
        font_hl = get_font(13, bold=True)
        draw.text(
            (hl_x, body_top + 6),
            ellipsize_to_width(draw, wx.condition, font_cond, max_cond_w),
            fill="black",
            font=font_cond,
        )
        draw.text(
            (hl_x, body_top + (34 if is_tall else 28)),
            ellipsize_to_width(
                draw, f"High: {wx.temp_max}° • Low: {wx.temp_min}°", font_hl, max_cond_w
            ),
            fill="#333333",
            font=font_hl,
        )

        metric = wx.units == "metric"
        if self.show_details and is_tall:
            div_y = body_top + icon_size + 14
            draw.line(
                [(rect.x0 + 16, div_y), (rect.x1 - 16, div_y)], fill="#e0e0e0", width=1
            )
            stat_y = div_y + 14
            col_w = (rect.w - 32) // 3
            diff = wx.apparent_temp - wx.temp
            feels_sub = "Matches actual" if diff == 0 else f"{diff:+d}° vs actual"
            hum_sub = (
                "Humid air"
                if wx.humidity >= 75
                else ("Dry air" if wx.humidity < 35 else "Comfortable")
            )
            wind_val = wx.wind_speed
            wind_sub = (
                "Windy"
                if wind_val >= (32 if metric else 20)
                else (
                    "Breezy"
                    if wind_val >= (18 if metric else 11)
                    else (
                        "Light breeze" if wind_val >= (6 if metric else 4) else "Calm"
                    )
                )
            )
            cols = [
                ("FEELS LIKE", f"{wx.apparent_temp}°", feels_sub),
                ("HUMIDITY", f"{wx.humidity}%", hum_sub),
                ("WIND", f"{wx.wind_speed} {wx.speed_unit}", wind_sub),
            ]
            font_lbl = get_font(11, bold=True)
            font_val = get_font(26, bold=True)
            font_sub = get_font(11, bold=False)
            for idx, (lbl, val, sub) in enumerate(cols):
                cx = rect.x0 + 16 + idx * col_w
                if idx > 0:
                    draw.line(
                        [(cx - 6, div_y + 10), (cx - 6, div_y + 78)],
                        fill="#e8e8e8",
                        width=1,
                    )
                draw.text((cx + 4, stat_y), lbl, fill="#666666", font=font_lbl)
                draw.text((cx + 4, stat_y + 18), val, fill="black", font=font_val)
                draw.text(
                    (cx + 4, stat_y + 52),
                    ellipsize_to_width(draw, sub, font_sub, col_w - 12),
                    fill="#666666",
                    font=font_sub,
                )
        elif self.show_details:
            metrics_str = f"Feels like {wx.apparent_temp}° • Humidity {wx.humidity}% • Wind {wx.wind_speed} {wx.speed_unit}"
            draw.text(
                (rect.x0 + 16, body_top + icon_size + 10),
                ellipsize_to_width(
                    draw, metrics_str, get_font(12, bold=False), rect.w - 32
                ),
                fill="#444444",
                font=get_font(12, bold=False),
            )

        if rect.h >= 190:
            bot_y0, bot_y1 = rect.y1 - 36, rect.y1 - 10
            draw.rounded_rectangle(
                [rect.x0 + 14, bot_y0, rect.x1 - 14, bot_y1],
                radius=6,
                fill="#f4f4f4",
                outline="black",
                width=1,
            )
            freezing = wx.apparent_temp <= (0 if metric else 32)
            chilly = wx.apparent_temp <= (10 if metric else 50)
            hot = wx.apparent_temp >= (29 if metric else 85)
            breezy = wx.wind_speed >= (24 if metric else 15)
            if freezing:
                advisory = "● FREEZING • HEAVY WINTER COAT"
            elif hot:
                advisory = "● HIGH HEAT • STAY HYDRATED"
            elif breezy and chilly:
                advisory = "● CHILLY & BREEZY • LAYER UP"
            elif chilly:
                advisory = "● COOL OUTDOORS • JACKET RECOMMENDED"
            elif breezy:
                advisory = "● BREEZY CONDITIONS • LIGHT WINDBREAKER"
            else:
                advisory = "● MILD TEMPERATURES • COMFORTABLE OUTDOORS"
            font_adv = get_font(11, bold=True)
            draw_centered_text(
                draw, rect.x0 + 14, bot_y0, rect.x1 - 14, bot_y1, advisory, font_adv
            )


class PrecipCardWidget(Widget):
    """Dedicated precipitation probability card with umbrella icon and gauge bar."""

    def __init__(
        self,
        feed: str = "weather",
        title: str = "PRECIPITATION",
        subtitle: str = "Rain probability today",
        badge: str = "TODAY",
        border: bool = True,
    ) -> None:
        self.feed = feed
        self.title = title
        self.subtitle = subtitle
        self.badge = badge
        self.border = border

    def referenced_feeds(self) -> set[str]:
        return {self.feed}

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        body_y0 = (
            _draw_card_frame(
                draw, rect, self.title.upper(), badge=self.badge, header_h=40
            )
            if self.border
            else rect.y0
        )
        obs = ctx.get_obs(self.feed)
        wx: WeatherData | None = (
            obs.data
            if (obs is not None and isinstance(obs.data, WeatherData))
            else None
        )
        if wx is None:
            draw.text(
                (rect.x0 + 16, body_y0 + 24),
                "--",
                fill="black",
                font=get_font(44, bold=True),
            )
            return

        prob = max(0, min(100, int(wx.precip_prob)))
        body_top = body_y0 + 14
        icon_s = 56 if rect.h >= 220 else 44
        draw_weather_icon(draw, rect.x0 + 14, body_top, size=icon_s, glyph="UMBRELLA")

        pval_str = f"{prob}%"
        text_x = rect.x0 + icon_s + 22
        max_w = max(30, (rect.x1 - 14) - text_x)
        fsize = 48 if rect.h >= 220 else 38
        font_val = get_font(fsize, bold=True)
        while draw.textbbox((0, 0), pval_str, font=font_val)[2] > max_w and fsize > 20:
            fsize -= 2
            font_val = get_font(fsize, bold=True)
        draw.text((text_x, body_top), pval_str, fill="black", font=font_val)

        draw.text(
            (rect.x0 + 16, body_top + icon_s + 10),
            ellipsize_to_width(draw, self.subtitle, get_font(12), rect.w - 32),
            fill="#555555",
            font=get_font(12),
        )

        mx0, mx1 = rect.x0 + 16, rect.x1 - 16
        meter_y0 = body_top + icon_s + 34
        meter_h = 14
        if meter_y0 + meter_h + 44 <= rect.y1:
            draw.rounded_rectangle(
                [mx0, meter_y0, mx1, meter_y0 + meter_h],
                radius=4,
                fill="#eeeeee",
                outline="black",
                width=1,
            )
            fill_w = int(round((mx1 - mx0) * (prob / 100.0)))
            if fill_w > 0:
                draw.rounded_rectangle(
                    [mx0, meter_y0, mx0 + fill_w, meter_y0 + meter_h],
                    radius=4,
                    fill="black",
                )
            f_m = get_font(10)
            draw.text((mx0, meter_y0 + meter_h + 4), "0%", fill="#777777", font=f_m)
            b100 = draw.textbbox((0, 0), "100%", font=f_m)
            draw.text(
                (mx1 - (b100[2] - b100[0]), meter_y0 + meter_h + 4),
                "100%",
                fill="#777777",
                font=f_m,
            )

        bot_y0, bot_y1 = rect.y1 - 36, rect.y1 - 10
        if prob >= 60:
            p_text, bg, fg = "RAIN EXPECTED • UMBRELLA", "black", "white"
        elif prob >= 20:
            p_text, bg, fg = "CHANCE OF RAIN", "#f4f4f4", "black"
        else:
            p_text, bg, fg = "DRY CONDITIONS", "#f4f4f4", "black"
        draw.rounded_rectangle(
            [rect.x0 + 14, bot_y0, rect.x1 - 14, bot_y1],
            radius=6,
            fill=bg,
            outline="black",
            width=1,
        )
        font_pill = get_font(11, bold=True)
        fit_pill = ellipsize_to_width(draw, p_text, font_pill, rect.w - 36)
        draw_centered_text(
            draw, rect.x0 + 14, bot_y0, rect.x1 - 14, bot_y1, fit_pill, font_pill, fg
        )


class WeatherForecastWidget(Widget):
    """Multi-day horizontal forecast strip bound to any weather feed."""

    def __init__(
        self, feed: str = "weather", days: int = 4, border: bool = True
    ) -> None:
        self.feed = feed
        self.days = max(1, int(days))
        self.border = border

    def referenced_feeds(self) -> set[str]:
        return {self.feed}

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        banner = f"{self.days}-DAY OUTLOOK"
        body_y0 = (
            _draw_card_frame(draw, rect, banner, header_h=30)
            if self.border
            else rect.y0
        )
        obs = ctx.get_obs(self.feed)
        wx: WeatherData | None = (
            obs.data
            if (obs is not None and isinstance(obs.data, WeatherData))
            else None
        )
        if not wx or not wx.forecast:
            draw.text(
                (rect.x0 + 16, body_y0 + 20),
                "Forecast unavailable",
                fill="#555555",
                font=get_font(13),
            )
            return

        items = list(wx.forecast[: self.days])
        col_w = rect.w // len(items)
        body_h = rect.y1 - body_y0
        is_tall = body_h >= 105
        font_day = get_font(13, bold=True)
        font_hl = get_font(16 if is_tall else 13, bold=True)
        font_cond = get_font(11)
        font_rain = get_font(11, bold=True)

        content_h = 92 if is_tall else 72
        top_y = body_y0 + max(8, (body_h - content_h) // 2)

        for i, f in enumerate(items):
            cx0 = rect.x0 + i * col_w
            cx1 = rect.x1 if i == len(items) - 1 else cx0 + col_w
            if i > 0:
                draw.line(
                    [(cx0, body_y0 + 8), (cx0, rect.y1 - 8)], fill="#dddddd", width=1
                )
            draw.text((cx0 + 12, top_y), f.day.upper(), fill="black", font=font_day)
            icon_s = 50 if is_tall else 38
            draw_weather_icon(
                draw, cx0 + 10, top_y + 22, size=icon_s, glyph=f.condition_glyph
            )
            tx = cx0 + icon_s + 18
            tw = max(30, (cx1 - cx0) - icon_s - 28)
            draw.text(
                (tx, top_y + 22),
                ellipsize_to_width(draw, f"{f.temp_max}° / {f.temp_min}°", font_hl, tw),
                fill="black",
                font=font_hl,
            )
            draw.text(
                (tx, top_y + (44 if is_tall else 40)),
                ellipsize_to_width(draw, f.condition, font_cond, tw),
                fill="#555555",
                font=font_cond,
            )
            draw.text(
                (tx, top_y + (61 if is_tall else 56)),
                ellipsize_to_width(draw, f"{f.precip_prob}% rain", font_rain, tw),
                fill="#111111",
                font=font_rain,
            )
            if is_tall:
                bar_y = top_y + 84
                bx0, bx1 = cx0 + 12, cx1 - 12
                if bar_y + 5 < rect.y1 - 4 and bx1 > bx0 + 10:
                    draw.rounded_rectangle(
                        [bx0, bar_y, bx1, bar_y + 5],
                        radius=2,
                        fill="#eeeeee",
                        outline="#cccccc",
                        width=1,
                    )
                    prob = max(0, min(100, int(f.precip_prob)))
                    fw = int(round((bx1 - bx0) * (prob / 100.0)))
                    if fw > 0:
                        draw.rounded_rectangle(
                            [bx0, bar_y, bx0 + fw, bar_y + 5], radius=2, fill="black"
                        )


# ---------------------------------------------------------------------------
# Universal Transit & Micromobility Widgets
# ---------------------------------------------------------------------------


class TransitDeparturesWidget(Widget):
    """Universal rect-bound departure widget for bus, rail, subway, and ferry feeds."""

    def __init__(
        self,
        feed: str = "njt_bus",
        style: str = "hero",
        title: str = "",
        max_stops: int = 2,
        max_departures: int = 5,
    ) -> None:
        self.feed = feed
        self.style = style.lower()
        self.title = title
        self.max_stops = max(1, int(max_stops))
        self.max_departures = max(1, int(max_departures))

    def referenced_feeds(self) -> set[str]:
        return {self.feed}

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        obs = ctx.get_obs(self.feed)
        snap: TransitSnapshot | None = (
            obs.data
            if (obs is not None and isinstance(obs.data, TransitSnapshot))
            else None
        )
        if self.style == "bar":
            self._render_bar(draw, rect, obs, snap, ctx)
            return

        if obs is None or obs.status == STATUS_ERROR or snap is None:
            err_msg = (
                obs.error
                if (obs and obs.error)
                else "Live transit telemetry unavailable — retrying"
            )
            body_y0 = _draw_card_frame(
                draw, rect, (self.title or self.feed).upper(), badge="OFFLINE"
            )
            draw.text(
                (rect.x0 + 18, body_y0 + 28),
                ellipsize_to_width(draw, err_msg, get_font(15, bold=True), rect.w - 36),
                fill="black",
                font=get_font(15, bold=True),
            )
            return

        if not snap.stops:
            body_y0 = _draw_card_frame(
                draw,
                rect,
                (self.title or snap.title or snap.agency).upper(),
                badge="EMPTY",
            )
            draw.text(
                (rect.x0 + 18, body_y0 + 28),
                "No stops configured or within service area for this site.",
                fill="#444444",
                font=get_font(14),
            )
            return

        if snap.mode == "rail":
            self._render_rail_board(draw, rect, obs, snap, ctx)
        elif snap.mode in ("subway", "metro", "rapid_transit"):
            self._render_subway_cards(draw, rect, obs, snap, ctx)
        else:
            self._render_stop_cards(draw, rect, obs, snap, ctx)

    def _render_rail_board(
        self,
        draw: Any,
        rect: Rect,
        obs: Observation[Any],
        snap: TransitSnapshot,
        ctx: RenderContext,
    ) -> None:
        site_tz = site_timezone(ctx.site)
        primary = snap.stops[0]
        badge = (
            _format_as_of(obs.as_of, tz=site_tz)
            if obs.status == STATUS_STALE
            else (
                f"{primary.stop.walk_min} MIN WALK"
                if primary.stop.walk_min
                else snap.agency.upper()
            )
        )
        header_title = f"{primary.stop.name} • {snap.agency}".upper()
        body_y0 = _draw_card_frame(draw, rect, header_title, badge=badge, header_h=38)

        if primary.status == STATUS_ERROR:
            draw.text(
                (rect.x0 + 18, body_y0 + 24),
                "Rail departure board unavailable — retrying",
                fill="black",
                font=get_font(15, bold=True),
            )
            return
        if not primary.departures:
            draw.text(
                (rect.x0 + 18, body_y0 + 24),
                "No upcoming train departures reported.",
                fill="#555555",
                font=get_font(15),
            )
            return

        pad = 14
        col_y = body_y0 + 8
        font_hdr = get_font(11, bold=True)
        w = rect.w - pad * 2
        x_line = rect.x0 + pad
        line_pill_w = 62
        x_dest = x_line + line_pill_w + 12
        x_train = x_line + int(w * 0.48)
        x_trk = x_line + int(w * 0.60)
        x_stat = x_line + int(w * 0.71)
        x_eta = rect.x1 - pad

        for x, lbl in (
            (x_line, "LINE"),
            (x_dest, "DESTINATION"),
            (x_train, "TRAIN"),
            (x_trk, "TRACK"),
            (x_stat, "STATUS"),
        ):
            draw.text((x, col_y), lbl, fill="#666666", font=font_hdr)
        eb = draw.textbbox((0, 0), "DEPARTS", font=font_hdr)
        draw.text(
            (x_eta - (eb[2] - eb[0]), col_y), "DEPARTS", fill="#666666", font=font_hdr
        )
        draw.line(
            [(rect.x0 + pad, col_y + 18), (rect.x1 - pad, col_y + 18)],
            fill="black",
            width=1,
        )

        deps = list(primary.departures[: self.max_departures])
        rows_top = col_y + 22
        row_h = max(36, (rect.y1 - rows_top - 6) // max(1, len(deps)))
        font_line = get_font(12, bold=True)
        font_dest = get_font(16, bold=True)
        font_meta = get_font(13)
        font_trk = get_font(13, bold=True)
        font_eta = get_font(17, bold=True)
        font_eta_sub = get_font(10)

        for i, dep in enumerate(deps):
            ry = rows_top + i * row_h
            if ry + 26 > rect.y1:
                break
            if i > 0:
                draw.line(
                    [(rect.x0 + pad, ry - 2), (rect.x1 - pad, ry - 2)],
                    fill="#e4e4e4",
                    width=1,
                )
            pill_h = 24
            mid_y = ry + max(2, (row_h - pill_h) // 2)

            # Centered compact Line badge
            draw.rounded_rectangle(
                [x_line, mid_y, x_line + line_pill_w, mid_y + pill_h],
                radius=4,
                fill="#eeeeee",
                outline="black",
                width=1,
            )
            line_fit = ellipsize_to_width(draw, dep.route, font_line, line_pill_w - 8)
            draw_centered_text(
                draw,
                x_line,
                mid_y,
                x_line + line_pill_w,
                mid_y + pill_h,
                line_fit,
                font_line,
            )

            # Destination (vertically aligned with pill center)
            dest_fit = ellipsize_to_width(
                draw, dep.headsign, font_dest, (x_train - x_dest) - 10
            )
            db = draw.textbbox((0, 0), dest_fit, font=font_dest)
            draw.text(
                (x_dest, mid_y + (pill_h - (db[3] - db[1])) / 2.0 - db[1]),
                dest_fit,
                fill="black",
                font=font_dest,
            )

            # Train ID
            tid = dep.train_id or "--"
            tb = draw.textbbox((0, 0), tid, font=font_meta)
            draw.text(
                (x_train, mid_y + (pill_h - (tb[3] - tb[1])) / 2.0 - tb[1]),
                tid,
                fill="#555555",
                font=font_meta,
            )

            # Track (bold black when assigned, muted gray for TBD)
            trk_text = dep.track or "TBD"
            is_tbd = trk_text.upper() == "TBD"
            trk_font = font_meta if is_tbd else font_trk
            trkb = draw.textbbox((0, 0), trk_text, font=trk_font)
            draw.text(
                (x_trk, mid_y + (pill_h - (trkb[3] - trkb[1])) / 2.0 - trkb[1]),
                trk_text,
                fill="#888888" if is_tbd else "black",
                font=trk_font,
            )

            # Status pill (optically centered)
            st = (dep.status_text or ("LIVE" if dep.is_live else "SCHED"))[:11]
            is_urgent = any(k in st for k in ("BOARD", "DELAY", "CANCEL"))
            sb = draw.textbbox((0, 0), st, font=font_hdr)
            sw = int(round((sb[2] - sb[0]) + 14))
            draw.rounded_rectangle(
                [x_stat, mid_y + 1, x_stat + sw, mid_y + pill_h - 1],
                radius=4,
                fill="black" if is_urgent else "#f2f2f2",
                outline="black",
                width=1,
            )
            draw_centered_text(
                draw,
                x_stat,
                mid_y + 1,
                x_stat + sw,
                mid_y + pill_h - 1,
                st,
                font_hdr,
                fill="white" if is_urgent else "black",
            )

            # Countdown / clock (with subtle clock sub-label when showing minutes)
            cd, unit = format_hero_eta(dep, tz=site_tz)
            eta_disp = f"{cd} {unit}".strip()
            etb = draw.textbbox((0, 0), eta_disp, font=font_eta)
            clock_sub = (
                _format_dep_clock(dep, ctx.site)
                if unit in ("MIN", "") and cd != "--" and row_h >= 46
                else ""
            )
            if clock_sub and clock_sub != eta_disp:
                eta_y = ry + max(2, (row_h - 32) // 2)
                draw.text(
                    (x_eta - (etb[2] - etb[0]), eta_y),
                    eta_disp,
                    fill="black",
                    font=font_eta,
                )
                csb = draw.textbbox((0, 0), clock_sub, font=font_eta_sub)
                draw.text(
                    (x_eta - (csb[2] - csb[0]), eta_y + 20),
                    clock_sub,
                    fill="#666666",
                    font=font_eta_sub,
                )
            else:
                draw.text(
                    (
                        x_eta - (etb[2] - etb[0]),
                        mid_y + (pill_h - (etb[3] - etb[1])) / 2.0 - etb[1],
                    ),
                    eta_disp,
                    fill="black",
                    font=font_eta,
                )

    def _draw_subway_route_badge(
        self,
        draw: Any,
        x0: float,
        y0: float,
        route: str,
        *,
        large: bool = False,
        filled: bool = True,
    ) -> float:
        """Draws a crisp e-ink subway circle bullet (1-2 chars) or rapid-transit pill."""
        label = (route or "?").strip().upper()[:5]
        is_bullet = len(label) <= 2
        if is_bullet:
            diam = 36 if large else 22
            draw.ellipse(
                [x0, y0, x0 + diam, y0 + diam],
                fill="black" if filled else "#eeeeee",
                outline="black",
                width=1,
            )
            font = get_font(19 if large else 12, bold=True)
            draw_centered_text(
                draw,
                x0,
                y0,
                x0 + diam,
                y0 + diam,
                label,
                font,
                fill="white" if filled else "black",
            )
            return x0 + diam
        pill_w = 56 if large else 46
        pill_h = 32 if large else 22
        draw.rounded_rectangle(
            [x0, y0, x0 + pill_w, y0 + pill_h],
            radius=6 if large else 4,
            fill="black" if filled else "#eeeeee",
            outline="black",
            width=1,
        )
        font = get_font(14 if large else 11, bold=True)
        fit = ellipsize_to_width(draw, label, font, pill_w - 8)
        draw_centered_text(
            draw,
            x0,
            y0,
            x0 + pill_w,
            y0 + pill_h,
            fit,
            font,
            fill="white" if filled else "black",
        )
        return x0 + pill_w

    def _render_subway_cards(
        self,
        draw: Any,
        rect: Rect,
        obs: Observation[Any],
        snap: TransitSnapshot,
        ctx: RenderContext,
    ) -> None:
        stops = list(snap.stops[: self.max_stops])
        gap = 14
        card_w = (rect.w - (len(stops) - 1) * gap) // len(stops)
        for i, sched in enumerate(stops):
            cx0 = rect.x0 + i * (card_w + gap)
            cx1 = rect.x1 if i == len(stops) - 1 else cx0 + card_w
            self._render_single_subway_card(
                draw,
                Rect(cx0, rect.y0, cx1, rect.y1),
                sched,
                snap.agency,
                obs.status == STATUS_STALE,
                obs.as_of,
                ctx,
            )

    def _render_single_subway_card(
        self,
        draw: Any,
        rect: Rect,
        sched: TransitStopSchedule,
        agency: str,
        is_stale: bool,
        as_of: float | None,
        ctx: RenderContext,
    ) -> None:
        site_tz = site_timezone(ctx.site)
        badge = (
            _format_as_of(as_of, tz=site_tz)
            if is_stale
            else (
                f"{sched.stop.walk_min} MIN WALK"
                if sched.stop.walk_min
                else agency.upper()
            )
        )
        body_y0 = _draw_card_frame(
            draw, rect, sched.stop.name.upper(), badge=badge, header_h=38
        )
        is_tall = rect.h >= 340
        footer_h = 26 if (sched.stop.subtitle and rect.h >= 240) else 0
        body_y1 = rect.y1 - footer_h

        if footer_h > 0:
            draw.line(
                [(rect.x0 + 14, body_y1), (rect.x1 - 14, body_y1)],
                fill="#eeeeee",
                width=1,
            )
            font_foot = get_font(11)
            foot_txt = ellipsize_to_width(
                draw, sched.stop.subtitle, font_foot, rect.w - 28
            )
            fb = draw.textbbox((0, 0), foot_txt, font=font_foot)
            draw.text(
                (rect.x0 + 14, body_y1 + (footer_h - (fb[3] - fb[1])) / 2.0 - fb[1]),
                foot_txt,
                fill="#666666",
                font=font_foot,
            )

        if not sched.departures:
            font_empty = get_font(15, bold=True)
            draw_centered_text(
                draw,
                rect.x0 + 14,
                body_y0 + 10,
                rect.x1 - 14,
                body_y1 - 10,
                "NO UPCOMING TRAINS",
                font_empty,
                fill="#555555",
            )
            return

        primary = sched.departures[0]
        pad = 14
        hero_top = body_y0 + (12 if is_tall else 8)
        badge_h = 36 if len((primary.route or "?").strip()) <= 2 else 32
        badge_right = self._draw_subway_route_badge(
            draw, rect.x0 + pad, hero_top + 4, primary.route, large=True, filled=True
        )

        # Primary countdown beside bullet/pill
        cd_text, unit_text = format_hero_eta(primary, tz=site_tz)
        font_cd = get_font(
            48 if (is_tall and len(cd_text) <= 2) else (38 if is_tall else 32),
            bold=True,
        )
        font_unit = get_font(16 if is_tall else 14, bold=True)
        cd_x = badge_right + 12
        cd_b = draw.textbbox((0, 0), cd_text, font=font_cd)
        cd_h = cd_b[3] - cd_b[1]
        cd_y = hero_top + (44 - cd_h) / 2.0 - cd_b[1]
        draw.text((cd_x, cd_y), cd_text, fill="black", font=font_cd)
        if unit_text:
            cd_w = cd_b[2] - cd_b[0]
            ub = draw.textbbox((0, 0), unit_text, font=font_unit)
            unit_y = (cd_y + cd_b[3]) - ub[3]
            draw.text(
                (cd_x + cd_w + 5, unit_y), unit_text, fill="#222222", font=font_unit
            )

        # Right-side status pill + departure clock
        st_label = (primary.status_text or ("LIVE" if primary.is_live else "SCHED"))[
            :10
        ]
        is_urgent = any(k in st_label.upper() for k in ("BOARD", "ARRIV", "DELAY"))
        font_pill = get_font(11, bold=True)
        pb = draw.textbbox((0, 0), st_label, font=font_pill)
        pill_w = max(56, int(round((pb[2] - pb[0]) + 18)))
        pill_h = 22
        px0 = rect.x1 - pad - pill_w
        py0 = hero_top + 4
        draw.rounded_rectangle(
            [px0, py0, px0 + pill_w, py0 + pill_h],
            radius=5,
            fill="black" if is_urgent else "#f2f2f2",
            outline="black",
            width=1,
        )
        draw_centered_text(
            draw,
            px0,
            py0,
            px0 + pill_w,
            py0 + pill_h,
            st_label,
            font_pill,
            fill="white" if is_urgent else "black",
        )
        clock_str = _format_dep_clock(primary, ctx.site)
        if clock_str:
            font_clk = get_font(12, bold=True)
            clk_txt = f"Departs {clock_str}"
            cb = draw.textbbox((0, 0), clk_txt, font=font_clk)
            draw.text(
                (rect.x1 - pad - (cb[2] - cb[0]), py0 + pill_h + 6),
                clk_txt,
                fill="#444444",
                font=font_clk,
            )

        # Primary destination line
        dest_y = hero_top + max(48, badge_h + 14)
        font_sub = get_font(13 if is_tall else 12, bold=True)
        dot = "●" if primary.is_live else "○"
        sub_txt = ellipsize_to_width(
            draw, f"{dot} {primary.headsign}", font_sub, rect.w - pad * 2
        )
        draw.text((rect.x0 + pad, dest_y), sub_txt, fill="#222222", font=font_sub)

        list_y = dest_y + (24 if is_tall else 20)
        draw.line(
            [(rect.x0 + pad, list_y), (rect.x1 - pad, list_y)],
            fill="#d8d8d8",
            width=1,
        )

        upcoming = list(sched.departures[1 : self.max_departures])
        if not upcoming:
            return
        avail_h = max(28, body_y1 - list_y - 8)
        row_h = min(46, max(28, avail_h // len(upcoming))) if is_tall else 28
        font_dest = get_font(13 if is_tall else 12, bold=True)
        font_eta = get_font(14 if is_tall else 12, bold=True)
        font_eta_clk = get_font(11)

        for idx, dep in enumerate(upcoming):
            ry0 = list_y + 4 + idx * row_h
            if ry0 + 24 > body_y1 - 2:
                break
            if idx > 0:
                draw.line(
                    [(rect.x0 + pad, ry0), (rect.x1 - pad, ry0)],
                    fill="#eeeeee",
                    width=1,
                )
            b_y = ry0 + max(2, (row_h - 22) // 2)
            b_right = self._draw_subway_route_badge(
                draw,
                rect.x0 + pad,
                b_y,
                dep.route,
                large=False,
                filled=(len((dep.route or "").strip()) <= 2),
            )

            # Right-aligned countdown + optional clock
            rcd, runit = format_hero_eta(dep, tz=site_tz)
            eta_s = f"{rcd} {runit}".strip()
            etb = draw.textbbox((0, 0), eta_s, font=font_eta)
            eta_w = etb[2] - etb[0]
            dep_clk = _format_dep_clock(dep, ctx.site)
            show_clk = bool(dep_clk and dep_clk != eta_s and row_h >= 34)
            if show_clk:
                top_y = ry0 + max(2, (row_h - 28) // 2)
                draw.text(
                    (rect.x1 - pad - eta_w, top_y), eta_s, fill="black", font=font_eta
                )
                ckb = draw.textbbox((0, 0), dep_clk, font=font_eta_clk)
                draw.text(
                    (rect.x1 - pad - (ckb[2] - ckb[0]), top_y + 16),
                    dep_clk,
                    fill="#666666",
                    font=font_eta_clk,
                )
                right_limit = rect.x1 - pad - max(eta_w, ckb[2] - ckb[0]) - 10
            else:
                draw.text(
                    (
                        rect.x1 - pad - eta_w,
                        ry0 + (row_h - (etb[3] - etb[1])) / 2.0 - etb[1],
                    ),
                    eta_s,
                    fill="black",
                    font=font_eta,
                )
                right_limit = rect.x1 - pad - eta_w - 10

            # Destination label between badge and countdown
            dest_x = b_right + 10
            dest_max_w = max(30, right_limit - dest_x)
            dest_fit = ellipsize_to_width(draw, dep.headsign, font_dest, dest_max_w)
            db = draw.textbbox((0, 0), dest_fit, font=font_dest)
            draw.text(
                (dest_x, ry0 + (row_h - (db[3] - db[1])) / 2.0 - db[1]),
                dest_fit,
                fill="#111111",
                font=font_dest,
            )

    def _render_stop_cards(
        self,
        draw: Any,
        rect: Rect,
        obs: Observation[Any],
        snap: TransitSnapshot,
        ctx: RenderContext,
    ) -> None:
        stops = list(snap.stops[: self.max_stops])
        gap = 14
        card_w = (rect.w - (len(stops) - 1) * gap) // len(stops)
        for i, sched in enumerate(stops):
            cx0 = rect.x0 + i * (card_w + gap)
            cx1 = rect.x1 if i == len(stops) - 1 else cx0 + card_w
            self._render_single_stop_card(
                draw,
                Rect(cx0, rect.y0, cx1, rect.y1),
                sched,
                obs.status == STATUS_STALE,
                obs.as_of,
                ctx,
            )

    def _render_single_stop_card(
        self,
        draw: Any,
        rect: Rect,
        sched: TransitStopSchedule,
        is_stale: bool,
        as_of: float | None,
        ctx: RenderContext,
    ) -> None:
        site_tz = site_timezone(ctx.site)
        badge = (
            _format_as_of(as_of, tz=site_tz)
            if is_stale
            else (
                f"{sched.stop.walk_min} MIN WALK"
                if sched.stop.walk_min
                else f"#{sched.stop.id}"
            )
        )
        body_y0 = _draw_card_frame(
            draw, rect, sched.stop.name.upper(), badge=badge, header_h=38
        )
        is_tall = rect.h >= 240
        footer_h = 26 if (is_tall and sched.stop.subtitle) else 0
        body_y1 = rect.y1 - footer_h

        if footer_h:
            draw.line(
                [(rect.x0 + 1, body_y1), (rect.x1 - 1, body_y1)],
                fill="#dddddd",
                width=1,
            )
            font_foot = get_font(11)
            foot_txt = ellipsize_to_width(
                draw, sched.stop.subtitle, font_foot, rect.w - 28
            )
            fb = draw.textbbox((0, 0), foot_txt, font=font_foot)
            draw.text(
                (rect.x0 + 14, body_y1 + (footer_h - (fb[3] - fb[1])) / 2.0 - fb[1]),
                foot_txt,
                fill="#666666",
                font=font_foot,
            )

        if sched.status == STATUS_ERROR:
            draw_centered_text(
                draw,
                rect.x0 + 16,
                body_y0 + 12,
                rect.x1 - 16,
                body_y1 - 12,
                "Live arrivals unavailable — retrying",
                get_font(14, bold=True),
            )
            return
        if not sched.departures:
            cy = body_y0 + (body_y1 - body_y0) // 2
            draw_centered_text(
                draw,
                rect.x0 + 16,
                cy - 22,
                rect.x1 - 16,
                cy,
                "NO UPCOMING SERVICE",
                get_font(14, bold=True),
                fill="#444444",
            )
            draw_centered_text(
                draw,
                rect.x0 + 16,
                cy + 2,
                rect.x1 - 16,
                cy + 22,
                "No departures scheduled in next hour",
                get_font(12),
                fill="#777777",
            )
            return

        first = sched.departures[0]
        digits, unit = format_hero_eta(first, tz=site_tz)
        y_hero = body_y0 + (12 if is_tall else 8)

        pill = resolve_departure_badge(
            first, sched.stop.walk_min, compact=(rect.w < 360)
        )
        pill_y1 = y_hero + 24
        pill_x0 = rect.x1 - 14
        if pill:
            p_lbl, p_bg, p_fg = pill
            font_p = get_font(11, bold=True)
            pb = draw.textbbox((0, 0), p_lbl, font=font_p)
            pw = int(round((pb[2] - pb[0]) + 16))
            pill_x0 = rect.x1 - 14 - pw
            py0, py1 = y_hero + 2, y_hero + 24
            draw.rounded_rectangle(
                [pill_x0, py0, rect.x1 - 14, py1],
                radius=4,
                fill=p_bg,
                outline="black",
                width=1,
            )
            draw_centered_text(
                draw, pill_x0, py0, rect.x1 - 14, py1, p_lbl, font_p, p_fg
            )
            pill_y1 = py1

        hero_max_w = max(80, (pill_x0 - 8) - (rect.x0 + 16))
        big_size = 74 if is_tall else 50
        unit_size = 22 if is_tall else 18
        while big_size > 28:
            font_big = get_font(big_size, bold=True)
            font_unit = get_font(unit_size, bold=True)
            db = draw.textbbox((0, 0), digits, font=font_big)
            dw = int(round(db[2] - db[0]))
            uw = 0
            if unit:
                ub = draw.textbbox((0, 0), unit, font=font_unit)
                uw = int(round(ub[2] - ub[0])) + 6
            if dw + uw <= hero_max_w:
                break
            big_size -= 6
            unit_size = max(12, unit_size - 2)
        else:
            font_big = get_font(big_size, bold=True)
            font_unit = get_font(unit_size, bold=True)
            db = draw.textbbox((0, 0), digits, font=font_big)
            dw = int(round(db[2] - db[0]))

        dh = int(round(db[3] - db[1]))
        draw.text(
            (rect.x0 + 16 - db[0], y_hero - db[1]), digits, fill="black", font=font_big
        )
        if unit:
            ub = draw.textbbox((0, 0), unit, font=font_unit)
            uh = ub[3] - ub[1]
            # Optically align unit baseline with hero digits baseline
            draw.text(
                (rect.x0 + 22 + dw, y_hero + dh - uh - ub[1]),
                unit,
                fill="#222222",
                font=font_unit,
            )

        hero_clock = _format_dep_clock(first, ctx.site)
        if hero_clock and unit in ("MIN", ""):
            font_hc = get_font(12, bold=True)
            hc_txt = f"Departs {hero_clock}"
            hcb = draw.textbbox((0, 0), hc_txt, font=font_hc)
            draw.text(
                (rect.x1 - 14 - (hcb[2] - hcb[0]), pill_y1 + 8),
                hc_txt,
                fill="#444444",
                font=font_hc,
            )

        meta_y = y_hero + dh + (14 if is_tall else 10)
        mark = "● LIVE" if first.is_live else "○ SCHED"
        clean_hs = _clean_headsign(first.route, first.headsign)
        meta = (
            f"{mark} • Route {first.route} → {clean_hs}"
            if clean_hs
            else f"{mark} • Route {first.route}"
        )
        draw.text(
            (rect.x0 + 16, meta_y),
            ellipsize_to_width(draw, meta, get_font(12, bold=True), rect.w - 32),
            fill="#333333",
            font=get_font(12, bold=True),
        )

        # Upcoming departures list — adaptive row height, zero duplicated dots/minutes
        list_y = meta_y + (24 if is_tall else 20)
        draw.line(
            [(rect.x0 + 14, list_y), (rect.x1 - 14, list_y)], fill="#dddddd", width=1
        )
        upcoming = list(sched.departures[1 : self.max_departures])
        if not upcoming:
            return
        avail_h = max(24, body_y1 - list_y - 10)
        row_h = min(40, max(24, avail_h // len(upcoming))) if is_tall else 24
        font_row = get_font(14 if is_tall else 13, bold=True)
        font_row_clock = get_font(13 if is_tall else 12)
        font_tag = get_font(10, bold=True)

        for idx, dep in enumerate(upcoming):
            ry0 = list_y + 4 + idx * row_h
            if ry0 + 20 > body_y1 - 4:
                break
            if idx > 0:
                draw.line(
                    [(rect.x0 + 16, ry0), (rect.x1 - 16, ry0)],
                    fill="#eeeeee",
                    width=1,
                )
            cd, un = format_hero_eta(dep, tz=site_tz)
            lhs = f"{'●' if dep.is_live else '○'} {cd} {un}".strip()
            lb = draw.textbbox((0, 0), lhs, font=font_row)
            draw.text(
                (rect.x0 + 16, ry0 + (row_h - (lb[3] - lb[1])) / 2.0 - lb[1]),
                lhs,
                fill="black",
                font=font_row,
            )

            # Right side: concise departure clock + subtle live/sched tag
            clock_str = _format_dep_clock(dep, ctx.site)
            tag_str = "LIVE" if dep.is_live else "SCHED"
            tb = draw.textbbox((0, 0), tag_str, font=font_tag)
            tw = int(round((tb[2] - tb[0]) + 10))
            tx0 = rect.x1 - 14 - tw
            ty0 = ry0 + (row_h - 18) // 2
            draw.rounded_rectangle(
                [tx0, ty0, rect.x1 - 14, ty0 + 18],
                radius=3,
                fill="#111111" if dep.is_live else "#f2f2f2",
                outline="#111111" if dep.is_live else "#cccccc",
                width=1,
            )
            draw_centered_text(
                draw,
                tx0,
                ty0,
                rect.x1 - 14,
                ty0 + 18,
                tag_str,
                font_tag,
                fill="white" if dep.is_live else "#555555",
            )
            if clock_str and clock_str != f"{cd} {un}".strip():
                cb = draw.textbbox((0, 0), clock_str, font=font_row_clock)
                draw.text(
                    (
                        tx0 - 10 - (cb[2] - cb[0]),
                        ry0 + (row_h - (cb[3] - cb[1])) / 2.0 - cb[1],
                    ),
                    clock_str,
                    fill="#444444",
                    font=font_row_clock,
                )

    def _render_bar(
        self,
        draw: Any,
        rect: Rect,
        obs: Observation[Any] | None,
        snap: TransitSnapshot | None,
        ctx: RenderContext,
    ) -> None:
        site_tz = site_timezone(ctx.site)
        draw.rounded_rectangle(
            [rect.x0, rect.y0, rect.x1, rect.y1],
            radius=8,
            fill="#f9f9f9",
            outline="black",
            width=1,
        )
        pad = 10
        header = (self.title or (snap.title if snap else "") or self.feed).upper()
        draw.text(
            (rect.x0 + pad, rect.y0 + 6),
            header,
            fill="#555555",
            font=get_font(11, bold=True),
        )

        if obs is None or obs.status == STATUS_ERROR or snap is None:
            draw.text(
                (rect.x0 + pad, rect.y0 + 26),
                "Transit telemetry unavailable",
                fill="black",
                font=get_font(13, bold=True),
            )
            return

        if not snap.stops:
            draw.text(
                (rect.x0 + pad, rect.y0 + 26),
                "No stops in range",
                fill="#555555",
                font=get_font(13),
            )
            return

        stops = list(snap.stops[: self.max_stops])
        col_w = max(80, (rect.w - pad * 2) // len(stops))
        font_name = get_font(13, bold=True)
        font_eta = get_font(13)
        for i, sched in enumerate(stops):
            cx0 = rect.x0 + pad + i * col_w
            if i > 0:
                draw.line(
                    [(cx0 - 6, rect.y0 + 24), (cx0 - 6, rect.y1 - 8)],
                    fill="#dddddd",
                    width=1,
                )
            walk_suffix = f" ({sched.stop.walk_min}m)" if sched.stop.walk_min else ""
            draw.text(
                (cx0, rect.y0 + 23),
                ellipsize_to_width(
                    draw, f"{sched.stop.name}{walk_suffix}", font_name, col_w - 10
                ),
                fill="black",
                font=font_name,
            )
            if sched.status == STATUS_ERROR:
                eta = "Unavailable"
            elif not sched.departures:
                eta = "No departures"
            else:
                eta = "  •  ".join(
                    f"{'●' if d.is_live else '○'} {format_hero_eta(d, tz=site_tz)[0]} {format_hero_eta(d, tz=site_tz)[1]}".strip()
                    for d in sched.departures[:2]
                )
            draw.text(
                (cx0, rect.y0 + 42),
                ellipsize_to_width(draw, eta, font_eta, col_w - 10),
                fill="#222222",
                font=font_eta,
            )


def _dock_grid_rows(n: int) -> list[int]:
    """Splits n dock cards into balanced rows with larger/wider cards on top rows."""
    if n <= 0:
        return []
    if n <= 3:
        rows = 1
    elif n <= 5:
        rows = 2
    elif n <= 9:
        rows = 3
    else:
        rows = max(4, (n + 2) // 3)
    base, rem = divmod(n, rows)
    return [base] * (rows - rem) + [base + 1] * rem


def _dock_status_pill(st: Any) -> tuple[str, str, str]:
    """Returns (label, fill, text_fill) describing dock availability."""
    if st.is_offline:
        return "OFFLINE", "#e8e8e8", "#555555"
    if st.ebikes >= 3:
        return "E-BIKES READY", "black", "white"
    if st.ebikes > 0:
        return "LOW E-BIKES", "#f0f0f0", "black"
    if st.classic_bikes > 0:
        return "CLASSIC ONLY", "#f0f0f0", "#444444"
    if st.docks > 0:
        return "DOCKS ONLY", "#f4f4f4", "#555555"
    return "EMPTY", "#f4f4f4", "#666666"


def _draw_dock_capacity_bar(
    draw: Any, x0: float, y0: float, x1: float, bar_h: int, st: Any
) -> None:
    """Draws a 3-segment capacity bar (black=e-bikes, gray=classic, white=open docks)."""
    if x1 <= x0 + 8 or bar_h < 3:
        return
    radius = max(1, bar_h // 2)
    total_cap = max(1, st.ebikes + st.classic_bikes + st.docks)
    bar_w = x1 - x0
    draw.rounded_rectangle(
        [x0, y0, x1, y0 + bar_h],
        radius=radius,
        fill="white",
        outline="#bbbbbb",
        width=1,
    )
    eb_w = int(round(bar_w * (st.ebikes / total_cap)))
    cl_w = int(round(bar_w * (st.classic_bikes / total_cap)))
    if eb_w > 0:
        draw.rounded_rectangle(
            [x0, y0, min(x1, x0 + eb_w), y0 + bar_h],
            radius=radius,
            fill="black",
        )
    if cl_w > 0:
        cl_x0 = min(x1, x0 + eb_w)
        cl_x1 = min(x1, cl_x0 + cl_w)
        if cl_x1 > cl_x0:
            draw.rectangle(
                [cl_x0, y0 + 1, cl_x1, y0 + max(2, bar_h - 1)], fill="#999999"
            )


class MicromobilityWidget(Widget):
    """Universal rect-bound GBFS bikeshare/micromobility widget (adaptive grid or bar)."""

    def __init__(
        self,
        feed: str = "citibike",
        style: str = "hero",
        title: str = "",
        max_stations: int | None = None,
    ) -> None:
        self.feed = feed
        self.style = style.lower()
        self.title = title
        self.max_stations = (
            max(1, min(12, int(max_stations))) if max_stations is not None else None
        )

    def referenced_feeds(self) -> set[str]:
        return {self.feed}

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        obs = ctx.get_obs(self.feed)
        snap: MicromobilitySnapshot | None = (
            obs.data
            if (obs is not None and isinstance(obs.data, MicromobilitySnapshot))
            else None
        )
        if self.style == "bar":
            self._render_bar(draw, rect, obs, snap, ctx)
            return

        if obs is None or obs.status == STATUS_ERROR or snap is None:
            body_y0 = _draw_card_frame(
                draw, rect, (self.title or self.feed).upper(), badge="OFFLINE"
            )
            draw.text(
                (rect.x0 + 18, body_y0 + 28),
                "Micromobility feed unavailable — retrying",
                fill="black",
                font=get_font(15, bold=True),
            )
            return

        if not snap.stations or obs.status == STATUS_EMPTY:
            body_y0 = _draw_card_frame(
                draw, rect, (self.title or snap.network).upper(), badge="NONE NEARBY"
            )
            draw.text(
                (rect.x0 + 18, body_y0 + 28),
                f"No {snap.network} stations within walking distance of {ctx.site.name}.",
                fill="#444444",
                font=get_font(14),
            )
            return

        limit = self.max_stations if self.max_stations is not None else 12
        stations = list(snap.stations[:limit])
        row_counts = _dock_grid_rows(len(stations))
        rows = len(row_counts)
        gap_x, gap_y = 12, 10
        stale_h = 22 if obs.status == STATUS_STALE else 0
        if stale_h:
            draw.rounded_rectangle(
                [rect.x0, rect.y0, rect.x1, rect.y0 + stale_h - 2],
                radius=4,
                fill="#eeeeee",
                outline="black",
                width=1,
            )
            draw.text(
                (rect.x0 + 10, rect.y0 + 3),
                f"STALE DATA ({_format_as_of(obs.as_of, tz=site_timezone(ctx.site))}) — RETRYING LIVE FEED",
                fill="black",
                font=get_font(11, bold=True),
            )

        grid_y0 = rect.y0 + stale_h
        avail_h = max(24, rect.y1 - grid_y0)
        row_h = max(20, (avail_h - (rows - 1) * gap_y) // rows)

        idx = 0
        for r_idx, cols in enumerate(row_counts):
            y0 = grid_y0 + r_idx * (row_h + gap_y)
            y1 = rect.y1 if r_idx == rows - 1 else min(rect.y1, y0 + row_h)
            if y0 + 16 > y1:
                break
            card_w = (rect.w - (cols - 1) * gap_x) // cols
            for c_idx in range(cols):
                st = stations[idx]
                idx += 1
                x0 = rect.x0 + c_idx * (card_w + gap_x)
                x1 = rect.x1 if c_idx == cols - 1 else x0 + card_w
                if x1 > x0 + 10:
                    self._render_dock_card(draw, Rect(x0, y0, x1, y1), st)

    def _draw_card_header_band(
        self,
        draw: Any,
        rect: Rect,
        st: Any,
        *,
        header_h: int,
        walk_full: bool = True,
    ) -> int:
        """Draws a shaded header strip inside a framed Hero/Feature dock card."""
        has_ebikes = st.ebikes > 0 and not st.is_offline
        draw.rounded_rectangle(
            [rect.x0, rect.y0, rect.x1, rect.y1],
            radius=10,
            fill="#f6f6f6" if st.is_offline else "white",
            outline="black" if has_ebikes else "#888888",
            width=2 if has_ebikes else 1,
        )
        draw.rounded_rectangle(
            [rect.x0 + 1, rect.y0 + 1, rect.x1 - 1, rect.y0 + header_h],
            radius=9,
            fill="#f4f4f4",
        )
        draw.rectangle(
            [rect.x0 + 1, rect.y0 + header_h - 8, rect.x1 - 1, rect.y0 + header_h],
            fill="#f4f4f4",
        )
        draw.line(
            [(rect.x0, rect.y0 + header_h), (rect.x1, rect.y0 + header_h)],
            fill="black" if has_ebikes else "#888888",
            width=1,
        )
        font_walk = get_font(11 if rect.w >= 280 else 10, bold=True)
        if st.is_offline:
            walk_lbl = "OFFLINE"
        elif walk_full and rect.w >= 300:
            walk_lbl = f"{st.walk_min} MIN WALK"
        elif rect.w < 280:
            walk_lbl = f"{st.walk_min}m"
        else:
            walk_lbl = f"{st.walk_min} MIN"
        wb = draw.textbbox((0, 0), walk_lbl, font=font_walk)
        pill_h = 22 if header_h >= 36 else 20
        ww = int(round((wb[2] - wb[0]) + (14 if rect.w >= 280 else 10)))
        wx0 = rect.x1 - 12 - ww
        wy0 = rect.y0 + (header_h - pill_h) // 2
        draw.rounded_rectangle(
            [wx0, wy0, rect.x1 - 12, wy0 + pill_h],
            radius=4,
            fill="black" if has_ebikes else "#e4e4e4",
        )
        draw_centered_text(
            draw,
            wx0,
            wy0,
            rect.x1 - 12,
            wy0 + pill_h,
            walk_lbl,
            font_walk,
            fill="white" if has_ebikes else "#444444",
        )
        font_name = get_font(
            15 if (header_h >= 38 and rect.w >= 280) else (14 if rect.w >= 280 else 12),
            bold=True,
        )
        name_fit = ellipsize_to_width(
            draw, st.name.upper(), font_name, (wx0 - rect.x0) - 20
        )
        nb = draw.textbbox((0, 0), name_fit, font=font_name)
        draw.text(
            (rect.x0 + 12, rect.y0 + (header_h - (nb[3] - nb[1])) / 2.0 - nb[1]),
            name_fit,
            fill="black" if not st.is_offline else "#666666",
            font=font_name,
        )
        return rect.y0 + header_h

    def _render_dock_card(self, draw: Any, rect: Rect, st: Any) -> None:
        """Selects a visual card tier dynamically based on allocated (w, h)."""
        if rect.h >= 240:
            self._render_dock_hero(draw, rect, st)
        elif rect.h >= 150:
            self._render_dock_feature(draw, rect, st)
        elif rect.h >= 96:
            self._render_dock_standard(draw, rect, st)
        else:
            self._render_dock_compact(draw, rect, st)

    def _render_dock_hero(self, draw: Any, rect: Rect, st: Any) -> None:
        """Tier 1 (card_h >= 240): Full-height Showcase / Tall Hero dock card (1-3 docks)."""
        header_h = 40 if rect.w >= 300 else 36
        body_y0 = self._draw_card_header_band(draw, rect, st, header_h=header_h)
        if st.is_offline:
            msg = "STATUS UNKNOWN" if st.is_unknown else "STATION OFFLINE"
            draw_centered_text(
                draw,
                rect.x0 + 14,
                body_y0 + 10,
                rect.x1 - 14,
                rect.y1 - 10,
                msg,
                get_font(15, bold=True),
                fill="#555555",
            )
            return

        has_ebikes = st.ebikes > 0
        eb_fill = "black" if has_ebikes else "#888888"
        total_cap = max(1, st.ebikes + st.classic_bikes + st.docks)
        pct_bikes = int(round(100.0 * (st.ebikes + st.classic_bikes) / total_cap))
        pad = 16
        st_lbl, st_bg, st_fg = _dock_status_pill(st)

        if rect.w >= 500:
            # Single-dock full-width showcase (N = 1)
            hero_y = body_y0 + 18
            bw = draw_vector_bolt(
                draw, rect.x0 + pad, hero_y + 10, height=48.0, fill=eb_fill
            )
            font_hero = get_font(74, bold=True)
            eb_str = str(st.ebikes)
            ebb = draw.textbbox((0, 0), eb_str, font=font_hero)
            ex = rect.x0 + pad + bw + 12
            ey = hero_y - ebb[1]
            draw.text((ex, ey), eb_str, fill=eb_fill, font=font_hero)
            font_unit = get_font(20, bold=True)
            ub = draw.textbbox((0, 0), "E-BIKES", font=font_unit)
            draw.text(
                (ex + (ebb[2] - ebb[0]) + 10, ey + ebb[3] - ub[3] - 4),
                "E-BIKES",
                fill="#333333",
                font=font_unit,
            )

            # Right-side status pill + walk distance
            font_p = get_font(12, bold=True)
            pb = draw.textbbox((0, 0), st_lbl, font=font_p)
            pw = max(116, int(round((pb[2] - pb[0]) + 22)))
            px0 = rect.x1 - pad - pw
            draw.rounded_rectangle(
                [px0, hero_y + 6, rect.x1 - pad, hero_y + 34],
                radius=6,
                fill=st_bg,
                outline="black",
                width=1,
            )
            draw_centered_text(
                draw, px0, hero_y + 6, rect.x1 - pad, hero_y + 34, st_lbl, font_p, st_fg
            )
            dist_txt = (
                f"~{st.distance_m} m  •  {st.walk_min} min walk"
                if st.distance_m
                else f"{st.walk_min} min walk"
            )
            db = draw.textbbox((0, 0), dist_txt, font=get_font(13, bold=True))
            draw.text(
                (rect.x1 - pad - (db[2] - db[0]), hero_y + 44),
                dist_txt,
                fill="#444444",
                font=get_font(13, bold=True),
            )

            # 3 bordered telemetry tiles
            tile_y0 = hero_y + 92
            tile_h = min(92, max(62, (rect.y1 - 54) - tile_y0))
            tgap = 12
            tw = (rect.w - pad * 2 - tgap * 2) // 3
            for i, (lbl, val, sub) in enumerate(
                (
                    ("E-BIKES", str(st.ebikes), "Electric assist"),
                    ("CLASSIC BIKES", str(st.classic_bikes), "Standard pedal"),
                    ("OPEN DOCKS", str(st.docks), f"of {total_cap} total"),
                )
            ):
                tx0 = rect.x0 + pad + i * (tw + tgap)
                tx1 = rect.x1 - pad if i == 2 else tx0 + tw
                draw.rounded_rectangle(
                    [tx0, tile_y0, tx1, tile_y0 + tile_h],
                    radius=8,
                    fill="#f8f8f8",
                    outline="#cccccc",
                    width=1,
                )
                draw.text(
                    (tx0 + 12, tile_y0 + 10),
                    lbl,
                    fill="#666666",
                    font=get_font(10, bold=True),
                )
                draw.text(
                    (tx0 + 12, tile_y0 + 26),
                    val,
                    fill="black",
                    font=get_font(28, bold=True),
                )
                if tile_h >= 78:
                    draw.text(
                        (tx0 + 12, tile_y0 + tile_h - 20),
                        sub,
                        fill="#555555",
                        font=get_font(11),
                    )

            # Bottom labeled capacity bar
            bar_y0 = rect.y1 - 24
            cap_txt = f"DOCK UTILIZATION  •  {pct_bikes}% BIKES ({st.ebikes + st.classic_bikes}/{total_cap})"
            draw.text(
                (rect.x0 + pad, bar_y0 - 16),
                cap_txt,
                fill="#555555",
                font=get_font(10, bold=True),
            )
            _draw_dock_capacity_bar(draw, rect.x0 + pad, bar_y0, rect.x1 - pad, 10, st)
            return

        # Tall Hero (N = 2 or 3 cards side-by-side)
        is_wide = rect.w >= 300
        hero_y = body_y0 + (18 if rect.h >= 300 else 12)
        bolt_h = 40.0 if is_wide else 30.0
        font_hero = get_font(62 if is_wide else 48, bold=True)
        eb_str = str(st.ebikes)
        ebb = draw.textbbox((0, 0), eb_str, font=font_hero)
        bw = draw_vector_bolt(
            draw, rect.x0 + pad, hero_y + 8, height=bolt_h, fill=eb_fill
        )
        ex = rect.x0 + pad + bw + 8
        ey = hero_y - ebb[1]
        draw.text((ex, ey), eb_str, fill=eb_fill, font=font_hero)
        font_unit = get_font(15 if is_wide else 12, bold=True)
        ub = draw.textbbox((0, 0), "E-BIKES", font=font_unit)
        draw.text(
            (ex + (ebb[2] - ebb[0]) + 6, ey + ebb[3] - ub[3] - 3),
            "E-BIKES",
            fill="#333333",
            font=font_unit,
        )

        # Status pill below hero number
        pill_y = hero_y + (ebb[3] - ebb[1]) + 14
        font_p = get_font(11, bold=True)
        pb = draw.textbbox((0, 0), st_lbl, font=font_p)
        pw = min(rect.w - pad * 2, max(96, int(round((pb[2] - pb[0]) + 18))))
        draw.rounded_rectangle(
            [rect.x0 + pad, pill_y, rect.x0 + pad + pw, pill_y + 24],
            radius=5,
            fill=st_bg,
            outline="black",
            width=1,
        )
        draw_centered_text(
            draw,
            rect.x0 + pad,
            pill_y,
            rect.x0 + pad + pw,
            pill_y + 24,
            st_lbl,
            font_p,
            st_fg,
        )

        # 2 bordered Classic / Open Docks tiles
        bar_y0 = rect.y1 - (34 if rect.h >= 320 else 20)
        tile_y0 = pill_y + 38
        tile_h = min(104, max(62, (bar_y0 - 28) - tile_y0))
        tgap = 10
        tw = (rect.w - pad * 2 - tgap) // 2
        font_sub_v = get_font(30 if is_wide else 24, bold=True)
        font_sub_l = get_font(10 if is_wide else 9, bold=True)
        for i, (val, lbl, sub) in enumerate(
            (
                (str(st.classic_bikes), "CLASSIC", "Pedal bikes"),
                (str(st.docks), "OPEN DOCKS", f"of {total_cap} total"),
            )
        ):
            tx0 = rect.x0 + pad + i * (tw + tgap)
            tx1 = rect.x1 - pad if i == 1 else tx0 + tw
            draw.rounded_rectangle(
                [tx0, tile_y0, tx1, tile_y0 + tile_h],
                radius=8,
                fill="#f8f8f8",
                outline="#cccccc",
                width=1,
            )
            draw.text(
                (tx0 + 10, tile_y0 + 10),
                ellipsize_to_width(draw, lbl, font_sub_l, tw - 16),
                fill="#666666",
                font=font_sub_l,
            )
            vb = draw.textbbox((0, 0), val, font=font_sub_v)
            draw.text(
                (tx0 + 10, tile_y0 + 28 - vb[1]), val, fill="black", font=font_sub_v
            )
            if tile_h >= 82:
                draw.text(
                    (tx0 + 10, tile_y0 + tile_h - 20),
                    ellipsize_to_width(draw, sub, get_font(10), tw - 16),
                    fill="#666666",
                    font=get_font(10),
                )

        # Bottom labeled capacity bar + optional distance footer
        cap_lbl = f"{pct_bikes}% bikes  •  {total_cap} docks"
        draw.text(
            (rect.x0 + pad, bar_y0 - 15),
            ellipsize_to_width(
                draw, cap_lbl, get_font(10, bold=True), rect.w - pad * 2
            ),
            fill="#555555",
            font=get_font(10, bold=True),
        )
        _draw_dock_capacity_bar(draw, rect.x0 + pad, bar_y0, rect.x1 - pad, 8, st)
        if rect.h >= 320 and st.distance_m:
            draw.text(
                (rect.x0 + pad, rect.y1 - 18),
                f"~{st.distance_m} m walk",
                fill="#777777",
                font=get_font(10),
            )

    def _render_dock_feature(self, draw: Any, rect: Rect, st: Any) -> None:
        """Tier 2 (150 <= card_h < 240): Feature Card (default 4-dock 2x2 PW5 layout)."""
        body_y0 = self._draw_card_header_band(draw, rect, st, header_h=34)
        if st.is_offline:
            msg = "Status unknown" if st.is_unknown else "Station offline"
            draw_centered_text(
                draw,
                rect.x0 + 12,
                body_y0 + 8,
                rect.x1 - 12,
                rect.y1 - 8,
                msg,
                get_font(14, bold=True),
                fill="#666666",
            )
            return

        has_ebikes = st.ebikes > 0
        eb_fill = "black" if has_ebikes else "#888888"
        total_cap = max(1, st.ebikes + st.classic_bikes + st.docks)
        pad = 14
        bar_y0 = rect.y1 - 18
        st_lbl, st_bg, st_fg = _dock_status_pill(st)

        if rect.w >= 300:
            # Wide Feature (e.g. default 4-dock 374x186 PW5 card)
            split_x = rect.x0 + int(rect.w * 0.48)
            kpi_top = body_y0 + 14

            # Left: big vector bolt + 48pt e-bike hero + E-BIKES caption
            eb_str = str(st.ebikes)
            font_hero = get_font(48, bold=True)
            ebb = draw.textbbox((0, 0), eb_str, font=font_hero)
            bw = draw_vector_bolt(
                draw, rect.x0 + pad, kpi_top + 6, height=34.0, fill=eb_fill
            )
            draw.text(
                (rect.x0 + pad + bw + 8, kpi_top - ebb[1]),
                eb_str,
                fill=eb_fill,
                font=font_hero,
            )
            draw.text(
                (rect.x0 + pad, kpi_top + (ebb[3] - ebb[1]) + 10),
                "E-BIKES",
                fill="#555555",
                font=get_font(11, bold=True),
            )

            # Vertical divider
            draw.line(
                [(split_x, kpi_top + 2), (split_x, bar_y0 - 24)],
                fill="#e0e0e0",
                width=1,
            )

            # Right: 2 bold metrics (CLASSIC | DOCKS) + status pill underneath
            rx0 = split_x + 12
            rw = (rect.x1 - pad) - rx0
            half_rw = rw // 2
            font_sub_v = get_font(24, bold=True)
            font_sub_l = get_font(10, bold=True)
            for i, (val, lbl) in enumerate(
                ((str(st.classic_bikes), "CLASSIC"), (str(st.docks), "DOCKS"))
            ):
                cx = rx0 + i * half_rw
                vb = draw.textbbox((0, 0), val, font=font_sub_v)
                draw.text(
                    (cx, kpi_top - vb[1] + 2), val, fill="#111111", font=font_sub_v
                )
                draw.text((cx, kpi_top + 28), lbl, fill="#666666", font=font_sub_l)

            pill_y0 = kpi_top + 48
            pill_y1 = pill_y0 + 22
            if pill_y1 <= bar_y0 - 20:
                draw.rounded_rectangle(
                    [rx0, pill_y0, rect.x1 - pad, pill_y1],
                    radius=5,
                    fill=st_bg,
                    outline="black",
                    width=1,
                )
                font_p = get_font(10, bold=True)
                draw_centered_text(
                    draw,
                    rx0,
                    pill_y0,
                    rect.x1 - pad,
                    pill_y1,
                    ellipsize_to_width(draw, st_lbl, font_p, rw - 8),
                    font_p,
                    st_fg,
                )

            # Capacity caption + 8px 3-segment bar
            font_cap = get_font(10, bold=True)
            draw.text(
                (rect.x0 + pad, bar_y0 - 15),
                "DOCKS",
                fill="#777777",
                font=font_cap,
            )
            cap_right = (
                f"{st.ebikes + st.classic_bikes}/{total_cap} bikes • {st.docks} open"
            )
            crb = draw.textbbox((0, 0), cap_right, font=font_cap)
            draw.text(
                (rect.x1 - pad - (crb[2] - crb[0]), bar_y0 - 15),
                cap_right,
                fill="#555555",
                font=font_cap,
            )
            _draw_dock_capacity_bar(draw, rect.x0 + pad, bar_y0, rect.x1 - pad, 8, st)
            return

        # Narrow Feature (e.g. bottom 3 of 5-dock 245x186 PW5 card)
        hero_y = body_y0 + 10
        eb_str = str(st.ebikes)
        font_hero = get_font(38, bold=True)
        ebb = draw.textbbox((0, 0), eb_str, font=font_hero)
        bw = draw_vector_bolt(
            draw, rect.x0 + pad, hero_y + 4, height=26.0, fill=eb_fill
        )
        ex = rect.x0 + pad + bw + 6
        ey = hero_y - ebb[1]
        draw.text((ex, ey), eb_str, fill=eb_fill, font=font_hero)
        font_u = get_font(11, bold=True)
        ub = draw.textbbox((0, 0), "E-BIKES", font=font_u)
        draw.text(
            (ex + (ebb[2] - ebb[0]) + 6, ey + ebb[3] - ub[3] - 2),
            "E-BIKES",
            fill="#555555",
            font=font_u,
        )

        div_y = hero_y + (ebb[3] - ebb[1]) + 14
        draw.line(
            [(rect.x0 + pad, div_y), (rect.x1 - pad, div_y)], fill="#e4e4e4", width=1
        )
        sub_y = div_y + 8
        half_w = (rect.w - pad * 2) // 2
        font_mv = get_font(19, bold=True)
        font_ml = get_font(9, bold=True)
        for i, (val, lbl) in enumerate(
            ((str(st.classic_bikes), "CLASSIC"), (str(st.docks), "DOCKS"))
        ):
            sx = rect.x0 + pad + i * half_w
            if i == 1:
                draw.line(
                    [(sx - 4, sub_y), (sx - 4, sub_y + 32)], fill="#e4e4e4", width=1
                )
            vb = draw.textbbox((0, 0), val, font=font_mv)
            draw.text(
                (sx + (4 if i == 1 else 0), sub_y - vb[1]),
                val,
                fill="#222222",
                font=font_mv,
            )
            draw.text(
                (sx + (4 if i == 1 else 0), sub_y + 22),
                lbl,
                fill="#666666",
                font=font_ml,
            )
        np_y0 = sub_y + 38
        np_y1 = np_y0 + 18
        if np_y1 <= rect.y1 - 20:
            draw.rounded_rectangle(
                [rect.x0 + pad, np_y0, rect.x1 - pad, np_y1],
                radius=4,
                fill=st_bg,
                outline="black",
                width=1,
            )
            font_np = get_font(9, bold=True)
            draw_centered_text(
                draw,
                rect.x0 + pad,
                np_y0,
                rect.x1 - pad,
                np_y1,
                ellipsize_to_width(draw, st_lbl, font_np, rect.w - pad * 2 - 8),
                font_np,
                st_fg,
            )
        _draw_dock_capacity_bar(draw, rect.x0 + pad, rect.y1 - 15, rect.x1 - pad, 7, st)

    def _render_dock_standard(self, draw: Any, rect: Rect, st: Any) -> None:
        """Tier 3 (96 <= card_h < 150): Standard 3-column KPI card (6-9 docks PW5, 4 docks 480p)."""
        has_ebikes = st.ebikes > 0 and not st.is_offline
        is_wide = rect.w >= 300
        draw.rounded_rectangle(
            [rect.x0, rect.y0, rect.x1, rect.y1],
            radius=8,
            fill="#f6f6f6" if st.is_offline else "white",
            outline="black" if has_ebikes else "#888888",
            width=2 if has_ebikes else 1,
        )
        font_walk = get_font(11 if is_wide else 10, bold=True)
        walk_lbl = (
            "OFFLINE"
            if st.is_offline
            else (f"{st.walk_min} MIN" if is_wide else f"{st.walk_min}m")
        )
        wb = draw.textbbox((0, 0), walk_lbl, font=font_walk)
        ww = int(round((wb[2] - wb[0]) + (14 if is_wide else 10)))
        wx0 = rect.x1 - 10 - ww
        wy0, wy1 = rect.y0 + 8, rect.y0 + 26
        draw.rounded_rectangle(
            [wx0, wy0, rect.x1 - 10, wy1],
            radius=4,
            fill="black" if has_ebikes else "#e8e8e8",
        )
        draw_centered_text(
            draw,
            wx0,
            wy0,
            rect.x1 - 10,
            wy1,
            walk_lbl,
            font_walk,
            fill="white" if has_ebikes else "#444444",
        )
        font_name = get_font(14 if is_wide else 13, bold=True)
        name_fit = ellipsize_to_width(draw, st.name, font_name, (wx0 - rect.x0) - 16)
        nb = draw.textbbox((0, 0), name_fit, font=font_name)
        draw.text(
            (rect.x0 + 12, wy0 + (18 - (nb[3] - nb[1])) / 2.0 - nb[1]),
            name_fit,
            fill="black" if not st.is_offline else "#666666",
            font=font_name,
        )

        if st.is_offline:
            msg = "Status unknown" if st.is_unknown else "Station offline"
            draw.text(
                (rect.x0 + 12, rect.y0 + 40), msg, fill="#666666", font=get_font(12)
            )
            return

        kpi_top = rect.y0 + 36
        bar_y0 = rect.y1 - 14
        inner_w = rect.w - 24
        col1_w = int(inner_w * 0.42)
        col2_w = int(inner_w * 0.29)
        c1_x = rect.x0 + 12
        c2_x = c1_x + col1_w
        c3_x = c2_x + col2_w

        eb_fill = "black" if has_ebikes else "#888888"
        font_big = get_font(28 if is_wide else 22, bold=True)
        font_mid = get_font(20 if is_wide else 16, bold=True)
        font_lbl = get_font(9 if is_wide else 8, bold=True)

        bw_bolt = draw_vector_bolt(
            draw, c1_x, kpi_top + 4, height=22.0 if is_wide else 17.0, fill=eb_fill
        )
        eb_str = str(st.ebikes)
        ebb = draw.textbbox((0, 0), eb_str, font=font_big)
        draw.text(
            (c1_x + bw_bolt + 5, kpi_top - ebb[1] + 2),
            eb_str,
            fill=eb_fill,
            font=font_big,
        )
        lbl_y = kpi_top + (34 if is_wide else 28)
        draw.text((c1_x, lbl_y), "E-BIKES", fill="#666666", font=font_lbl)

        for cx, val, lbl in (
            (c2_x, str(st.classic_bikes), "CLASSIC"),
            (c3_x, str(st.docks), "DOCKS"),
        ):
            draw.line(
                [(cx - 5, kpi_top + 2), (cx - 5, lbl_y + 10)],
                fill="#e4e4e4",
                width=1,
            )
            vb = draw.textbbox((0, 0), val, font=font_mid)
            draw.text(
                (cx + 2, kpi_top + (8 if is_wide else 6) - vb[1]),
                val,
                fill="#222222",
                font=font_mid,
            )
            draw.text((cx + 2, lbl_y), lbl, fill="#666666", font=font_lbl)

        _draw_dock_capacity_bar(draw, rect.x0 + 12, bar_y0, rect.x1 - 12, 6, st)

    def _render_dock_compact(self, draw: Any, rect: Rect, st: Any) -> None:
        """Tier 4 (card_h < 96): Compact density strip card (10-12 docks PW5, 6-12 docks 480p)."""
        has_ebikes = st.ebikes > 0 and not st.is_offline
        is_wide = rect.w >= 300
        draw.rounded_rectangle(
            [rect.x0, rect.y0, rect.x1, rect.y1],
            radius=7,
            fill="#f6f6f6" if st.is_offline else "white",
            outline="black" if has_ebikes else "#888888",
            width=2 if has_ebikes else 1,
        )
        font_walk = get_font(10 if is_wide else 9, bold=True)
        walk_lbl = (
            "OFF"
            if (st.is_offline and not is_wide)
            else (
                "OFFLINE"
                if st.is_offline
                else (f"{st.walk_min} MIN" if is_wide else f"{st.walk_min}m")
            )
        )
        wb = draw.textbbox((0, 0), walk_lbl, font=font_walk)
        ww = int(round((wb[2] - wb[0]) + (12 if is_wide else 8)))
        wx0 = rect.x1 - 8 - ww
        wy0, wy1 = rect.y0 + 6, rect.y0 + 22
        draw.rounded_rectangle(
            [wx0, wy0, rect.x1 - 8, wy1],
            radius=4,
            fill="black" if has_ebikes else "#e8e8e8",
        )
        draw_centered_text(
            draw,
            wx0,
            wy0,
            rect.x1 - 8,
            wy1,
            walk_lbl,
            font_walk,
            fill="white" if has_ebikes else "#444444",
        )
        font_name = get_font(13 if is_wide else 11, bold=True)
        name_fit = ellipsize_to_width(draw, st.name, font_name, (wx0 - rect.x0) - 14)
        nb = draw.textbbox((0, 0), name_fit, font=font_name)
        draw.text(
            (rect.x0 + 10, wy0 + (16 - (nb[3] - nb[1])) / 2.0 - nb[1]),
            name_fit,
            fill="black" if not st.is_offline else "#666666",
            font=font_name,
        )

        row_y = rect.y0 + (30 if rect.h >= 70 else 26)
        if st.is_offline:
            msg = "Unknown" if st.is_unknown else "Offline"
            draw.text((rect.x0 + 10, row_y + 4), msg, fill="#666666", font=get_font(11))
            return

        eb_fill = "black" if has_ebikes else "#888888"
        font_big = get_font(22 if is_wide else 18, bold=True)
        font_sub = get_font(12 if is_wide else 10, bold=False)
        bw_bolt = draw_vector_bolt(
            draw,
            rect.x0 + 10,
            row_y + 4,
            height=17.0 if is_wide else 13.0,
            fill=eb_fill,
        )
        eb_txt = str(st.ebikes)
        ebb = draw.textbbox((0, 0), eb_txt, font=font_big)
        draw.text(
            (rect.x0 + 14 + bw_bolt, row_y - ebb[1] + 2),
            eb_txt,
            fill=eb_fill,
            font=font_big,
        )
        eb_w = int(round(ebb[2] - ebb[0]))
        detail = (
            f"e-bikes  •  {st.classic_bikes} classic  •  {st.docks} docks"
            if is_wide
            else f"• {st.classic_bikes} bike • {st.docks} dock"
        )
        sub_x = rect.x0 + 20 + bw_bolt + eb_w
        db = draw.textbbox((0, 0), detail, font=font_sub)
        draw.text(
            (sub_x, row_y + ((ebb[3] - ebb[1]) - (db[3] - db[1])) / 2.0 - db[1] + 2),
            ellipsize_to_width(draw, detail, font_sub, int((rect.x1 - 8) - sub_x)),
            fill="#333333",
            font=font_sub,
        )
        if rect.h >= 72:
            _draw_dock_capacity_bar(
                draw, rect.x0 + 10, rect.y1 - 10, rect.x1 - 10, 4, st
            )

    def _render_bar(
        self,
        draw: Any,
        rect: Rect,
        obs: Observation[Any] | None,
        snap: MicromobilitySnapshot | None,
        ctx: RenderContext,
    ) -> None:
        draw.rounded_rectangle(
            [rect.x0, rect.y0, rect.x1, rect.y1],
            radius=8,
            fill="#f9f9f9",
            outline="black",
            width=1,
        )
        pad = 10
        net = snap.network if snap else self.feed
        stale_suffix = (
            f" • {_format_as_of(obs.as_of, tz=site_timezone(ctx.site))}"
            if (obs and obs.status == STATUS_STALE)
            else ""
        )
        header = f"{(self.title or net).upper()} NEARBY DOCKS{stale_suffix}"
        draw.text(
            (rect.x0 + pad, rect.y0 + 6),
            header,
            fill="#555555",
            font=get_font(11, bold=True),
        )

        if obs is None or obs.status == STATUS_ERROR or snap is None:
            draw.text(
                (rect.x0 + pad, rect.y0 + 26),
                "Micromobility feed unavailable",
                fill="black",
                font=get_font(13, bold=True),
            )
            return

        if not snap.stations:
            draw.text(
                (rect.x0 + pad, rect.y0 + 26),
                "No nearby stations",
                fill="#555555",
                font=get_font(13),
            )
            return

        bar_limit = self.max_stations if self.max_stations is not None else 3
        stations = list(snap.stations[:bar_limit])
        col_w = max(80, (rect.w - pad * 2) // len(stations))
        font_name = get_font(12, bold=True)
        font_stat = get_font(12)
        for i, st in enumerate(stations):
            cx0 = rect.x0 + pad + i * col_w
            if i > 0:
                draw.line(
                    [(cx0 - 6, rect.y0 + 24), (cx0 - 6, rect.y1 - 8)],
                    fill="#dddddd",
                    width=1,
                )
            walk_suffix = f" ({st.walk_min}m)" if st.walk_min else ""
            draw.text(
                (cx0, rect.y0 + 23),
                ellipsize_to_width(
                    draw, f"{st.name}{walk_suffix}", font_name, col_w - 10
                ),
                fill="black",
                font=font_name,
            )
            if st.is_offline:
                draw.text(
                    (cx0, rect.y0 + 42), "Offline", fill="#666666", font=font_stat
                )
            else:
                bw_bolt = draw_vector_bolt(
                    draw,
                    cx0,
                    rect.y0 + 43,
                    height=12.0,
                    fill="black" if st.ebikes > 0 else "#888888",
                )
                stat_txt = f"{st.ebikes} e-bikes • {st.docks} docks"
                draw.text(
                    (cx0 + bw_bolt + 4, rect.y0 + 42),
                    ellipsize_to_width(
                        draw, stat_txt, font_stat, col_w - int(bw_bolt) - 14
                    ),
                    fill="#222222",
                    font=font_stat,
                )
