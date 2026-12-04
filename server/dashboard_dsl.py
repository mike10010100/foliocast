"""Declarative E-Ink Design Language & Rect-Bound Widget Engine for FolioCast v2.

Every widget renders strictly inside its allocated `Rect`, consumes typed
`Observation[T]` envelopes from `RenderContext.observations`, and carries zero
hardcoded city, agency, or coordinate assumptions.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Any

from canvas import (
    HEIGHT,
    WIDTH,
    draw_battery_indicator,
    draw_bottom_button_bar,
    draw_brightness_button,
    draw_header_badge,
    draw_mock_badge,
    draw_status_strip,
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
from site_config import SiteConfig, default_site_config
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
        for i, (c, fs) in enumerate(zip(children, fixed_sizes))
        if fs is None and c.flex > 0
    ]
    flex_sum = sum(children[i].flex for i in flex_indices) or 1.0

    sizes = [0] * len(children)
    used_flex = 0
    for i, (c, fs) in enumerate(zip(children, fixed_sizes)):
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
        sizes = _allocate_axis(self.children, r.h, self.gap, "y")
        curr_y = r.y0
        for child, child_h in zip(self.children, sizes):
            child_rect = Rect(r.x0, curr_y, r.x1, min(r.y1, curr_y + child_h))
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
        sizes = _allocate_axis(self.children, r.w, self.gap, "x")
        curr_x = r.x0
        for child, child_w in zip(self.children, sizes):
            child_rect = Rect(curr_x, r.y0, min(r.x1, curr_x + child_w), r.y1)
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
        draw.rounded_rectangle(
            [bx0, rect.y0 + 7, rect.x1 - 10, rect.y0 + header_h - 7],
            radius=4,
            fill="black",
        )
        draw.text(
            (bx0 + 6, rect.y0 + (header_h - 14) // 2),
            badge,
            fill="white",
            font=font_badge,
        )
        badge_w = bw + 28
    font_title = get_font(14 if header_h >= 34 else 12, bold=True)
    fit_title = ellipsize_to_width(
        draw, title, font_title, max(40, rect.w - 28 - badge_w)
    )
    draw.text(
        (rect.x0 + 14, rect.y0 + (header_h - 16) // 2),
        fit_title,
        fill="black",
        font=font_title,
    )
    return rect.y0 + header_h


def _format_as_of(as_of: float | None) -> str:
    if not as_of:
        return "STALE"
    dt = datetime.datetime.fromtimestamp(as_of)
    return f"AS OF {dt.strftime('%I:%M %p').lstrip('0')}"


class HeaderWidget(Widget):
    """Standard dashboard header supporting {site.*} templates."""

    def __init__(
        self,
        badge: str = "FOLIOCAST",
        title: str = "{site.name}",
        subtitle: str = "{site.region}",
        show_time: bool = True,
        show_battery: bool = True,
        show_date: bool = True,
        show_brightness: bool = True,
        show_divider: bool = True,
    ) -> None:
        self.badge = badge
        self.title = title
        self.subtitle = subtitle
        self.show_time = show_time
        self.show_battery = show_battery
        self.show_date = show_date
        self.show_brightness = show_brightness
        self.show_divider = show_divider

    def render(self, draw: Any, rect: Rect, ctx: RenderContext) -> None:
        font_title = get_font(20, bold=True)
        font_sub = get_font(12, bold=False)
        font_time = get_font(18, bold=True)

        time_str = ctx.now.strftime("%-I:%M %p")
        date_str = ctx.now.strftime("%A, %b %-d")

        y_top = rect.y0 + (12 if rect.h >= 54 else max(2, (rect.h - 38) // 2))
        y_sub = y_top + 24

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

        right_boundary = min(time_x, date_x)
        if self.show_brightness and ctx.presentation == "interactive":
            bright_x0 = right_boundary - 30 - 10
            draw_brightness_button(draw, bright_x0, y_top + 2, size=30)
            right_boundary = bright_x0

        if ctx.is_mock:
            font_mock = get_font(11, bold=True)
            mw = mock_badge_width(draw, font_mock)
            mock_x = right_boundary - mw - 10
            draw_mock_badge(draw, mock_x, y_top + 6, font=font_mock)
            right_boundary = mock_x

        batt_x = right_boundary
        if self.show_battery and ctx.batt_level is not None:
            font_batt = get_font(13, bold=True)
            label = f"{ctx.batt_level}%"
            bb = draw.textbbox((0, 0), label, font=font_batt)
            bolt_w = 12 if ctx.is_charging else 0
            total_w = int(round(bolt_w + (bb[2] - bb[0]) + 6 + 31))
            batt_x = right_boundary - total_w - 12
            draw_battery_indicator(
                draw,
                batt_x,
                y_top + 4,
                ctx.batt_level,
                is_charging=ctx.is_charging,
                font=font_batt,
            )

        badge_text = ctx.resolve_text(self.badge)
        bx1 = draw_header_badge(draw, rect.x0, y_top, badge_text, font_title, pad_x=12)
        avail_w = max(40, batt_x - bx1 - 16)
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
    """Dynamic bottom button bar (or inert status strip when non-interactive)."""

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
            views = list(ctx.available_views[:3]) or [
                "transit_bus",
                "micromobility",
                "weather",
            ]
            btn_list = [
                (ctx.view_labels.get(v, v.replace("_", " ").upper()), v) for v in views
            ]
            btn_list.append(("↻ REFRESH", "refresh"))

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
        if self.border:
            body_y0 = _draw_card_frame(
                draw,
                rect,
                ctx.resolve_text(self.title).upper(),
                badge=self.badge or "",
                header_h=34 if rect.h >= 120 else 28,
            )
        else:
            body_y0 = rect.y0 + 6

        val_str = self._resolve_value(ctx)
        pad = 12
        font_val = get_font(44 if rect.h >= 130 else 32, bold=True)
        font_unit = get_font(18, bold=True)
        font_sub = get_font(12, bold=False)

        draw.text((rect.x0 + pad, body_y0 + 10), val_str, fill="black", font=font_val)
        if self.unit:
            vb = draw.textbbox((0, 0), val_str, font=font_val)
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

            sb = draw.textbbox((0, 0), state_str, font=font_state)
            sw = int(round((sb[2] - sb[0]) + 16))
            sx0 = rect.x1 - pad - sw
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
                state_str,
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
            _format_as_of(obs.as_of)
            if (obs is not None and obs.status == STATUS_STALE)
            else (wx.location_name if wx else ctx.site.display_region).upper()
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
        body_top = body_y0 + (14 if is_tall else 10)
        icon_size = 80 if is_tall else (66 if rect.h >= 180 else 48)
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
            (temp_x + tw + 2, body_top + 2), wx.temp_unit, fill="black", font=font_deg
        )

        hl_x = temp_x + tw + 46
        max_cond_w = max(40, (rect.x1 - 14) - hl_x)
        font_cond = get_font(20 if is_tall else 17, bold=True)
        font_hl = get_font(13, bold=True)
        draw.text(
            (hl_x, body_top + 4),
            ellipsize_to_width(draw, wx.condition, font_cond, max_cond_w),
            fill="black",
            font=font_cond,
        )
        draw.text(
            (hl_x, body_top + (32 if is_tall else 26)),
            ellipsize_to_width(
                draw, f"High: {wx.temp_max}° • Low: {wx.temp_min}°", font_hl, max_cond_w
            ),
            fill="#333333",
            font=font_hl,
        )

        if self.show_details and is_tall:
            div_y = body_top + icon_size + 14
            draw.line(
                [(rect.x0 + 16, div_y), (rect.x1 - 16, div_y)], fill="#e0e0e0", width=1
            )
            stat_y = div_y + 12
            col_w = (rect.w - 32) // 3
            cols = [
                (
                    "FEELS LIKE",
                    f"{wx.apparent_temp}°",
                    f"Range {wx.temp_min}°–{wx.temp_max}°",
                ),
                ("HUMIDITY", f"{wx.humidity}%", "Relative moisture"),
                ("WIND", f"{wx.wind_speed} {wx.speed_unit}", "Surface wind"),
            ]
            font_lbl = get_font(11, bold=True)
            font_val = get_font(26, bold=True)
            font_sub = get_font(11, bold=False)
            for idx, (lbl, val, sub) in enumerate(cols):
                cx = rect.x0 + 16 + idx * col_w
                if idx > 0:
                    draw.line(
                        [(cx - 6, div_y + 10), (cx - 6, div_y + 74)],
                        fill="#e8e8e8",
                        width=1,
                    )
                draw.text((cx + 4, stat_y), lbl, fill="#666666", font=font_lbl)
                draw.text((cx + 4, stat_y + 18), val, fill="black", font=font_val)
                draw.text(
                    (cx + 4, stat_y + 52),
                    ellipsize_to_width(draw, sub, font_sub, col_w - 12),
                    fill="#777777",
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
            metric = wx.units == "metric"
            chilly = wx.temp <= (3 if metric else 38)
            hot = wx.temp >= (29 if metric else 85)
            breezy = wx.wind_speed >= (24 if metric else 15)
            if wx.precip_prob >= 50:
                advisory = "▲ RAIN EXPECTED TODAY • CARRY UMBRELLA"
            elif breezy:
                advisory = "● BREEZY CONDITIONS • DRESS ACCORDINGLY"
            elif chilly:
                advisory = "● CHILLY COMMUTE • WARM COAT RECOMMENDED"
            elif hot:
                advisory = "● HIGH HEAT • STAY HYDRATED"
            else:
                advisory = "● FAVORABLE OUTDOOR CONDITIONS"
            font_adv = get_font(11, bold=True)
            ab = draw.textbbox((0, 0), advisory, font=font_adv)
            draw.text(
                (rect.x0 + 14 + (rect.w - 28 - (ab[2] - ab[0])) // 2, bot_y0 + 7),
                advisory,
                fill="black",
                font=font_adv,
            )


class PrecipCardWidget(Widget):
    """Dedicated precipitation probability card with umbrella icon and gauge bar."""

    def __init__(
        self,
        feed: str = "weather",
        title: str = "PRECIPITATION",
        subtitle: str = "Rain probability today",
        badge: str = "RADAR",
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
        body_top = body_y0 + 12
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
            (rect.x0 + 16, body_top + icon_s + 8),
            ellipsize_to_width(draw, self.subtitle, get_font(12), rect.w - 32),
            fill="#555555",
            font=get_font(12),
        )

        mx0, mx1 = rect.x0 + 16, rect.x1 - 16
        meter_y0 = body_top + icon_s + 32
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
            draw.text((mx0, meter_y0 + meter_h + 3), "0%", fill="#777777", font=f_m)
            draw.text(
                (mx1 - 26, meter_y0 + meter_h + 3), "100%", fill="#777777", font=f_m
            )

        bot_y0, bot_y1 = rect.y1 - 36, rect.y1 - 10
        if prob >= 60:
            p_text, bg, fg = "RAIN EXPECTED", "black", "white"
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
        pb = draw.textbbox((0, 0), p_text, font=font_pill)
        draw.text(
            (rect.x0 + 14 + (rect.w - 28 - (pb[2] - pb[0])) // 2, bot_y0 + 7),
            p_text,
            fill=fg,
            font=font_pill,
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
        banner = f"{self.days}-DAY OUTLOOK • {ctx.site.display_region.upper()}"
        body_y0 = (
            _draw_card_frame(draw, rect, banner, header_h=28)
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
        is_tall = rect.h >= 140
        font_day = get_font(13, bold=True)
        font_hl = get_font(15 if is_tall else 13, bold=True)
        font_cond = get_font(11)
        font_rain = get_font(11, bold=True)

        for i, f in enumerate(items):
            cx0 = rect.x0 + i * col_w
            if i > 0:
                draw.line(
                    [(cx0, body_y0 + 6), (cx0, rect.y1 - 6)], fill="#dddddd", width=1
                )
            draw.text(
                (cx0 + 12, body_y0 + 8), f.day.upper(), fill="black", font=font_day
            )
            icon_s = 48 if is_tall else 38
            draw_weather_icon(
                draw, cx0 + 10, body_y0 + 28, size=icon_s, glyph=f.condition_glyph
            )
            tx = cx0 + icon_s + 18
            tw = max(30, col_w - icon_s - 24)
            draw.text(
                (tx, body_y0 + 28),
                f"{f.temp_max}° / {f.temp_min}°",
                fill="black",
                font=font_hl,
            )
            draw.text(
                (tx, body_y0 + 48),
                ellipsize_to_width(draw, f.condition, font_cond, tw),
                fill="#555555",
                font=font_cond,
            )
            draw.text(
                (tx, body_y0 + 66),
                f"{f.precip_prob}% rain",
                fill="#111111",
                font=font_rain,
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
            self._render_bar(draw, rect, obs, snap)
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
            self._render_rail_board(draw, rect, obs, snap)
        else:
            self._render_stop_cards(draw, rect, obs, snap)

    def _render_rail_board(
        self, draw: Any, rect: Rect, obs: Observation[Any], snap: TransitSnapshot
    ) -> None:
        primary = snap.stops[0]
        badge = (
            _format_as_of(obs.as_of)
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
        x_dest = x_line + int(w * 0.14)
        x_train = x_line + int(w * 0.46)
        x_trk = x_line + int(w * 0.59)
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
        rows_top = col_y + 24
        row_h = max(36, (rect.y1 - rows_top - 8) // max(1, len(deps)))
        font_line = get_font(13, bold=True)
        font_dest = get_font(16, bold=True)
        font_meta = get_font(13)
        font_trk = get_font(13, bold=True)
        font_eta = get_font(17, bold=True)

        for i, dep in enumerate(deps):
            ry = rows_top + i * row_h
            if ry + 26 > rect.y1:
                break
            if i > 0:
                draw.line(
                    [(rect.x0 + pad, ry - 3), (rect.x1 - pad, ry - 3)],
                    fill="#e0e0e0",
                    width=1,
                )
            mid_y = ry + max(2, (row_h - 24) // 2)

            # Line badge
            draw.rounded_rectangle(
                [x_line, mid_y, x_dest - 10, mid_y + 24],
                radius=4,
                fill="#eeeeee",
                outline="black",
                width=1,
            )
            line_fit = ellipsize_to_width(
                draw, dep.route, font_line, (x_dest - x_line) - 18
            )
            draw.text((x_line + 6, mid_y + 4), line_fit, fill="black", font=font_line)

            # Destination
            dest_fit = ellipsize_to_width(
                draw, dep.headsign, font_dest, (x_train - x_dest) - 10
            )
            draw.text((x_dest, mid_y + 2), dest_fit, fill="black", font=font_dest)

            # Train ID
            draw.text(
                (x_train, mid_y + 4),
                dep.train_id or "--",
                fill="#444444",
                font=font_meta,
            )

            # Track
            trk_text = dep.track or "TBD"
            draw.text((x_trk, mid_y + 4), trk_text, fill="black", font=font_trk)

            # Status pill
            st = (dep.status_text or ("LIVE" if dep.is_live else "SCHED"))[:11]
            is_urgent = any(k in st for k in ("BOARD", "DELAY", "CANCEL"))
            sb = draw.textbbox((0, 0), st, font=font_hdr)
            sw = int(round((sb[2] - sb[0]) + 12))
            draw.rounded_rectangle(
                [x_stat, mid_y + 2, x_stat + sw, mid_y + 22],
                radius=4,
                fill="black" if is_urgent else "#f0f0f0",
                outline="black",
                width=1,
            )
            draw.text(
                (x_stat + 6, mid_y + 5),
                st,
                fill="white" if is_urgent else "black",
                font=font_hdr,
            )

            # Countdown / clock
            cd, unit = format_hero_eta(dep)
            eta_disp = f"{cd} {unit}".strip()
            etb = draw.textbbox((0, 0), eta_disp, font=font_eta)
            draw.text(
                (x_eta - (etb[2] - etb[0]), mid_y + 1),
                eta_disp,
                fill="black",
                font=font_eta,
            )

    def _render_stop_cards(
        self, draw: Any, rect: Rect, obs: Observation[Any], snap: TransitSnapshot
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
            )

    def _render_single_stop_card(
        self,
        draw: Any,
        rect: Rect,
        sched: TransitStopSchedule,
        is_stale: bool,
        as_of: float | None,
    ) -> None:
        badge = (
            _format_as_of(as_of)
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

        if sched.status == STATUS_ERROR:
            draw.text(
                (rect.x0 + 16, body_y0 + 28),
                "Live arrivals unavailable — retrying",
                fill="black",
                font=get_font(14, bold=True),
            )
            return
        if not sched.departures:
            draw.text(
                (rect.x0 + 16, body_y0 + 28),
                "No departures tracked in next hour",
                fill="#555555",
                font=get_font(14),
            )
            return

        first = sched.departures[0]
        digits, unit = format_hero_eta(first)
        is_tall = rect.h >= 240
        font_big = get_font(62 if is_tall else 48, bold=True)
        font_unit = get_font(22 if is_tall else 18, bold=True)

        y_hero = body_y0 + 10
        draw.text((rect.x0 + 16, y_hero), digits, fill="black", font=font_big)
        db = draw.textbbox((0, 0), digits, font=font_big)
        dw = int(round(db[2] - db[0]))
        if unit:
            draw.text(
                (rect.x0 + 22 + dw, y_hero + 10), unit, fill="black", font=font_unit
            )

        pill = resolve_departure_badge(
            first, sched.stop.walk_min, compact=(rect.w < 360)
        )
        if pill:
            p_lbl, p_bg, p_fg = pill
            font_p = get_font(11, bold=True)
            pb = draw.textbbox((0, 0), p_lbl, font=font_p)
            pw = int(round((pb[2] - pb[0]) + 14))
            px0 = rect.x1 - 14 - pw
            draw.rounded_rectangle(
                [px0, y_hero + 8, rect.x1 - 14, y_hero + 30],
                radius=4,
                fill=p_bg,
                outline="black",
                width=1,
            )
            draw.text((px0 + 7, y_hero + 12), p_lbl, fill=p_fg, font=font_p)

        meta_y = y_hero + (72 if is_tall else 58)
        mark = "● LIVE" if first.is_live else "○ SCHED"
        meta = f"{mark} • Route {first.route} → {first.headsign}"
        draw.text(
            (rect.x0 + 16, meta_y),
            ellipsize_to_width(draw, meta, get_font(12, bold=True), rect.w - 32),
            fill="#333333",
            font=get_font(12, bold=True),
        )

        # Upcoming departures list
        list_y = meta_y + 24
        draw.line(
            [(rect.x0 + 14, list_y), (rect.x1 - 14, list_y)], fill="#dddddd", width=1
        )
        row_y = list_y + 8
        font_row = get_font(13, bold=True)
        font_row_sub = get_font(12)
        for dep in sched.departures[1 : self.max_departures]:
            if row_y + 22 > rect.y1 - 8:
                break
            cd, un = format_hero_eta(dep)
            lhs = f"{'●' if dep.is_live else '○'} {cd} {un}".strip()
            draw.text((rect.x0 + 16, row_y), lhs, fill="black", font=font_row)
            rhs = ellipsize_to_width(
                draw, dep.eta_text, font_row_sub, max(40, rect.w - 130)
            )
            rb = draw.textbbox((0, 0), rhs, font=font_row_sub)
            draw.text(
                (rect.x1 - 16 - (rb[2] - rb[0]), row_y + 1),
                rhs,
                fill="#444444",
                font=font_row_sub,
            )
            row_y += 24

    def _render_bar(
        self,
        draw: Any,
        rect: Rect,
        obs: Observation[Any] | None,
        snap: TransitSnapshot | None,
    ) -> None:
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
            draw.text(
                (cx0, rect.y0 + 24),
                ellipsize_to_width(draw, sched.stop.name, font_name, col_w - 10),
                fill="black",
                font=font_name,
            )
            if sched.status == STATUS_ERROR:
                eta = "Unavailable"
            elif not sched.departures:
                eta = "No departures"
            else:
                eta = " • ".join(
                    f"{format_hero_eta(d)[0]} {format_hero_eta(d)[1]}".strip()
                    for d in sched.departures[:2]
                )
            draw.text(
                (cx0, rect.y0 + 42),
                ellipsize_to_width(draw, eta, font_eta, col_w - 10),
                fill="#222222",
                font=font_eta,
            )


class MicromobilityWidget(Widget):
    """Universal rect-bound GBFS bikeshare/micromobility widget (hero grid or bar)."""

    def __init__(
        self,
        feed: str = "citibike",
        style: str = "hero",
        title: str = "",
        max_stations: int = 6,
    ) -> None:
        self.feed = feed
        self.style = style.lower()
        self.title = title
        self.max_stations = max(1, int(max_stations))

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
            self._render_bar(draw, rect, obs, snap)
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

        stations = list(snap.stations[: self.max_stations])
        cols = 2
        rows = (len(stations) + cols - 1) // cols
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
                f"STALE DATA ({_format_as_of(obs.as_of)}) — RETRYING LIVE FEED",
                fill="black",
                font=get_font(11, bold=True),
            )

        grid_y0 = rect.y0 + stale_h
        card_w = (rect.w - (cols - 1) * gap_x) // cols
        card_h = max(62, (rect.y1 - grid_y0 - (rows - 1) * gap_y) // rows)

        font_name = get_font(14, bold=True)
        font_walk = get_font(11, bold=True)
        font_big = get_font(28 if card_h >= 82 else 22, bold=True)
        font_sub = get_font(12, bold=False)

        for idx, st in enumerate(stations):
            r_idx, c_idx = divmod(idx, cols)
            x0 = rect.x0 + c_idx * (card_w + gap_x)
            x1 = rect.x1 if c_idx == cols - 1 else x0 + card_w
            y0 = grid_y0 + r_idx * (card_h + gap_y)
            y1 = min(rect.y1, y0 + card_h)

            draw.rounded_rectangle(
                [x0, y0, x1, y1],
                radius=8,
                fill="#f6f6f6" if st.is_offline else "white",
                outline="black",
                width=2 if (st.ebikes > 0 and not st.is_offline) else 1,
            )
            walk_lbl = "OFFLINE" if st.is_offline else f"{st.walk_min} MIN"
            wb = draw.textbbox((0, 0), walk_lbl, font=font_walk)
            ww = int(round((wb[2] - wb[0]) + 12))
            wx0 = x1 - 10 - ww
            draw.rounded_rectangle(
                [wx0, y0 + 8, x1 - 10, y0 + 26],
                radius=4,
                fill="black" if (st.ebikes > 0 and not st.is_offline) else "#e8e8e8",
            )
            draw.text(
                (wx0 + 6, y0 + 10),
                walk_lbl,
                fill="white" if (st.ebikes > 0 and not st.is_offline) else "black",
                font=font_walk,
            )

            name_fit = ellipsize_to_width(draw, st.name, font_name, (wx0 - x0) - 18)
            draw.text((x0 + 12, y0 + 9), name_fit, fill="black", font=font_name)

            if st.is_offline:
                msg = "Status unknown" if st.is_unknown else "Station offline"
                draw.text((x0 + 12, y0 + 36), msg, fill="#666666", font=font_sub)
            else:
                eb_txt = f"⚡ {st.ebikes}"
                draw.text((x0 + 12, y0 + 32), eb_txt, fill="black", font=font_big)
                eb_w = int(round(draw.textbbox((0, 0), eb_txt, font=font_big)[2]))
                detail = f"e-bikes  •  {st.classic_bikes} classic  •  {st.docks} docks"
                draw.text(
                    (x0 + 20 + eb_w, y0 + (42 if card_h >= 82 else 37)),
                    ellipsize_to_width(draw, detail, font_sub, (x1 - x0) - eb_w - 28),
                    fill="#333333",
                    font=font_sub,
                )

    def _render_bar(
        self,
        draw: Any,
        rect: Rect,
        obs: Observation[Any] | None,
        snap: MicromobilitySnapshot | None,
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
            f" • {_format_as_of(obs.as_of)}"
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

        stations = list(snap.stations[:3])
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
            draw.text(
                (cx0, rect.y0 + 24),
                ellipsize_to_width(draw, st.name, font_name, col_w - 10),
                fill="black",
                font=font_name,
            )
            stat_txt = (
                "Offline"
                if st.is_offline
                else f"⚡ {st.ebikes} e-bikes • {st.docks} docks"
            )
            draw.text(
                (cx0, rect.y0 + 42),
                ellipsize_to_width(draw, stat_txt, font_stat, col_w - 10),
                fill="#222222",
                font=font_stat,
            )
