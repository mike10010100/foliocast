"""Pure e-ink drawing primitives, typography, and layout chrome for FolioCast v2."""

from __future__ import annotations

import datetime
import functools
import math
import os
import re
from typing import Any

from observations import Departure
from PIL import ImageDraw, ImageFont

# Design-space canvas dimensions. All layout math is expressed in this logical
# 800px-wide coordinate space; ScaledDraw translates it to native panel pixels.
WIDTH = 800
HEIGHT = 480


class ScaledDraw:
    """Transparent ImageDraw proxy rendering logical coordinates onto native pixels."""

    def __init__(self, draw: ImageDraw.ImageDraw, scale: float = 1.0) -> None:
        self._d = draw
        self._s = float(scale)
        self._font_cache: dict[tuple[str, int], Any] = {}

    def _pt(self, p: Any) -> tuple[float, float]:
        return (p[0] * self._s, p[1] * self._s)

    def _box(self, xy: Any) -> Any:
        if len(xy) == 4 and not hasattr(xy[0], "__len__"):
            return [
                xy[0] * self._s,
                xy[1] * self._s,
                xy[2] * self._s,
                xy[3] * self._s,
            ]
        return [self._pt(xy[0]), self._pt(xy[1])]

    def _outline(self, w: float | None) -> Any:
        if w is None:
            return None
        if w <= 0:
            return 0
        return max(1, int(round(w * self._s)))

    def _font(self, font: Any) -> Any:
        if font is None or self._s == 1.0:
            return font
        path = getattr(font, "_foliocast_path", None)
        size = getattr(font, "_foliocast_size", None)
        if path is None or size is None:
            return font
        key = (path, size)
        cached = self._font_cache.get(key)
        if cached is not None:
            return cached
        scaled_size = max(1, int(round(size * self._s)))
        scaled = _load_truetype_font(path, scaled_size)
        if scaled is None:
            scaled = font
        self._font_cache[key] = scaled
        return scaled

    def text(
        self, xy: Any, text: str, fill: Any = None, font: Any = None, **kwargs: Any
    ) -> None:
        self._d.text(self._pt(xy), text, fill=fill, font=self._font(font), **kwargs)

    def textbbox(
        self, xy: Any, text: str, font: Any = None, **kwargs: Any
    ) -> tuple[float, float, float, float]:
        bbox = self._d.textbbox(self._pt(xy), text, font=self._font(font), **kwargs)
        return tuple(v / self._s for v in bbox)  # type: ignore[return-value]

    def textlength(self, text: str, font: Any = None, **kwargs: Any) -> float:
        return self._d.textlength(text, font=self._font(font), **kwargs) / self._s

    def line(self, xy: Any, fill: Any = None, width: float = 1, **kwargs: Any) -> None:
        self._d.line(
            [self._pt(p) for p in xy], fill=fill, width=self._outline(width), **kwargs
        )

    def rectangle(
        self,
        xy: Any,
        fill: Any = None,
        outline: Any = None,
        width: float = 1,
        **kwargs: Any,
    ) -> None:
        self._d.rectangle(
            self._box(xy),
            fill=fill,
            outline=outline,
            width=self._outline(width),
            **kwargs,
        )

    def rounded_rectangle(
        self,
        xy: Any,
        radius: float = 0,
        fill: Any = None,
        outline: Any = None,
        width: float = 1,
        **kwargs: Any,
    ) -> None:
        self._d.rounded_rectangle(
            self._box(xy),
            radius=max(0, int(round(radius * self._s))),
            fill=fill,
            outline=outline,
            width=self._outline(width),
            **kwargs,
        )

    def polygon(
        self,
        xy: Any,
        fill: Any = None,
        outline: Any = None,
        width: float = 1,
        **kwargs: Any,
    ) -> None:
        self._d.polygon(
            [self._pt(p) for p in xy],
            fill=fill,
            outline=outline,
            width=self._outline(width),
            **kwargs,
        )

    def ellipse(
        self,
        xy: Any,
        fill: Any = None,
        outline: Any = None,
        width: float = 1,
        **kwargs: Any,
    ) -> None:
        self._d.ellipse(
            self._box(xy),
            fill=fill,
            outline=outline,
            width=self._outline(width),
            **kwargs,
        )

    def arc(
        self,
        xy: Any,
        start: float,
        end: float,
        fill: Any = None,
        width: float = 1,
        **kwargs: Any,
    ) -> None:
        self._d.arc(
            self._box(xy),
            start=start,
            end=end,
            fill=fill,
            width=self._outline(width),
            **kwargs,
        )

    def pieslice(
        self,
        xy: Any,
        start: float,
        end: float,
        fill: Any = None,
        outline: Any = None,
        width: float = 1,
        **kwargs: Any,
    ) -> None:
        self._d.pieslice(
            self._box(xy),
            start=start,
            end=end,
            fill=fill,
            outline=outline,
            width=self._outline(width),
            **kwargs,
        )

    def chord(
        self,
        xy: Any,
        start: float,
        end: float,
        fill: Any = None,
        outline: Any = None,
        width: float = 1,
        **kwargs: Any,
    ) -> None:
        self._d.chord(
            self._box(xy),
            start=start,
            end=end,
            fill=fill,
            outline=outline,
            width=self._outline(width),
            **kwargs,
        )


@functools.lru_cache(maxsize=128)
def _load_truetype_font(path: str, size: int) -> Any:
    try:
        font: Any = ImageFont.truetype(path, size)
        font._foliocast_path = path
        font._foliocast_size = size
        return font
    except Exception:
        return None


@functools.lru_cache(maxsize=64)
def get_font(size: int, bold: bool = False) -> Any:
    """Loads and caches a crisp sans-serif system font, tagging it for ScaledDraw."""
    font_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"
        if bold
        else "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
        if bold
        else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for p in font_paths:
        if os.path.exists(p):
            font = _load_truetype_font(p, size)
            if font is not None:
                return font
    default_font: Any = ImageFont.load_default()
    try:
        default_font._foliocast_path = getattr(default_font, "path", None)
        default_font._foliocast_size = size
    except Exception:
        pass
    return default_font


_DUE_WORDS_RE = re.compile(r"\b(approach\w*|due|now|all aboard|board|boarding)\b")


def parse_minutes(eta_text: str | None) -> int | None:
    """Extracts minute countdown from ETA strings ('in 5 mins', 'DUE', 'BOARDING')."""
    if not eta_text:
        return None
    text = eta_text.lower()
    if _DUE_WORDS_RE.search(text):
        return 0
    match = re.search(r"\b(\d+)\s*min", text)
    return int(match.group(1)) if match else None


def format_hero_eta(
    dep: Departure, tz: datetime.tzinfo | None = None
) -> tuple[str, str]:
    """Formats hero countdown digits and unit ('5', 'MIN'), ('DUE', ''), or ('4:09', 'PM')."""
    mins = dep.minutes if dep.minutes is not None else parse_minutes(dep.eta_text)
    if mins is not None:
        if mins == 0:
            return "DUE", ""
        if mins < 60:
            return str(mins), "MIN"
        if dep.epoch is not None:
            dt = (
                datetime.datetime.fromtimestamp(float(dep.epoch), tz=tz)
                if tz is not None
                else datetime.datetime.fromtimestamp(float(dep.epoch))
            )
            return dt.strftime("%I:%M").lstrip("0"), dt.strftime("%p")
        h, m = divmod(mins, 60)
        return (f"{h}h {m:02d}m" if m else f"{h}h"), ""

    time_match = re.search(
        r"\b(\d{1,2}:\d{2})\s*([AP]M)?\b", dep.eta_text or "", re.IGNORECASE
    )
    if time_match:
        return time_match.group(1), (time_match.group(2) or "").upper()
    raw = (dep.status_text or dep.eta_text or "--").strip().upper()
    if raw.startswith("CANCEL"):
        return "CANC", ""
    if raw.startswith("DELAY"):
        return "DELAY", ""
    if raw.startswith("SCHED"):
        return "SCHED", ""
    return (raw[:7] or "--"), ""


def resolve_departure_badge(
    dep: Departure, walk_min: int, compact: bool = False
) -> tuple[str, str, str] | None:
    """Returns (label, bg, fg) urgency or status pill for a departure."""
    status_up = (dep.status_text or "").upper()
    if "CANCEL" in status_up:
        return "CANCELLED", "black", "white"
    if "BOARD" in status_up or "ALL ABOARD" in status_up:
        return "BOARDING", "black", "white"
    if "DELAY" in status_up:
        return status_up[:14], "black", "white"

    mins = dep.minutes if dep.minutes is not None else parse_minutes(dep.eta_text)
    if mins is None:
        return (status_up[:14], "#f0f0f0", "black") if status_up else None

    if mins <= walk_min:
        return ("RUN!" if compact else "RUN! LEAVING SOON"), "black", "white"
    if mins <= walk_min + 3:
        return "WALK NOW", "black", "white"
    if mins <= walk_min + 7:
        return "GET READY", "#f0f0f0", "black"
    if dep.is_live:
        return "ON TIME", "#f0f0f0", "black"
    return "SCHEDULED", "#f0f0f0", "black"


def draw_centered_text(
    draw: Any,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    text: str,
    font: Any,
    fill: str = "black",
) -> None:
    """Draws text optically centered inside [x0, y0, x1, y1] using true bbox ascent."""
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = x0 + ((x1 - x0) - tw) / 2.0 - bbox[0]
    ty = y0 + ((y1 - y0) - th) / 2.0 - bbox[1]
    draw.text((tx, ty), text, fill=fill, font=font)


def draw_vector_bolt(
    draw: Any,
    x: float,
    y: float,
    height: float = 14.0,
    fill: str = "black",
) -> float:
    """Draws a crisp solid e-ink lightning bolt polygon and returns its width."""
    w = height * 0.62
    pts = [
        (x + w * 0.58, y),
        (x + w * 0.08, y + height * 0.54),
        (x + w * 0.46, y + height * 0.54),
        (x + w * 0.24, y + height),
        (x + w * 0.92, y + height * 0.42),
        (x + w * 0.52, y + height * 0.42),
    ]
    draw.polygon(pts, fill=fill)
    return w


def draw_header_badge(
    draw: Any,
    x0: int,
    y0: int,
    text: str,
    font: Any,
    pad_x: int = 12,
    radius: int = 6,
) -> int:
    """Draws an inverted black badge with white text and returns its right edge."""
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    box_w = tw + 2 * pad_x
    box_h = 34
    box_x1 = int(round(x0 + box_w))
    draw.rounded_rectangle([x0, y0, box_x1, y0 + box_h], radius=radius, fill="black")
    draw_centered_text(draw, x0, y0, box_x1, y0 + box_h, text, font, fill="white")
    return box_x1


def ellipsize_to_width(draw: Any, text: str, font: Any, max_width: int) -> str:
    """Truncates text with a trailing ellipsis so its width fits max_width."""
    if not text:
        return text
    if max_width <= 0:
        return ""
    if draw.textbbox((0, 0), text, font=font)[2] <= max_width:
        return text
    ellipsis = "…"
    if draw.textbbox((0, 0), ellipsis, font=font)[2] > max_width:
        return ""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textbbox((0, 0), text[:mid] + ellipsis, font=font)[2] <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ellipsis


def mock_badge_width(draw: Any, font: Any) -> int:
    bbox = draw.textbbox((0, 0), "MOCK", font=font)
    return int(round((bbox[2] - bbox[0]) + 14))


def draw_mock_badge(draw: Any, x: int, y: int, font: Any = None) -> int:
    if font is None:
        font = get_font(10, bold=True)
    text = "MOCK"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    box_h = 20
    x1 = int(round(x + tw + 14))
    draw.rounded_rectangle([x, y, x1, y + box_h], radius=4, fill="black")
    draw_centered_text(draw, x, y, x1, y + box_h, text, font, fill="white")
    return x1


def draw_battery_indicator(
    draw: Any,
    x: int,
    y: int,
    level: int | None,
    is_charging: bool = False,
    font: Any = None,
) -> int:
    """Draws a high-contrast e-ink battery icon with percentage and optional bolt."""
    if level is None or level < 0:
        return 0
    curr_x = x
    if is_charging:
        bw_bolt = draw_vector_bolt(draw, curr_x, y + 1, height=14.0, fill="black")
        curr_x += int(round(bw_bolt)) + 4

    label = f"{level}%"
    if font:
        bbox = draw.textbbox((0, 0), label, font=font)
        lw = int(round(bbox[2] - bbox[0]))
        draw_centered_text(draw, curr_x, y, curr_x + lw, y + 16, label, font)
        curr_x += lw + 6
    else:
        curr_x += 6

    bw, bh = 28, 14
    term_w, term_h = 3, 6
    icon_x, icon_y = curr_x, y + 1
    draw.rounded_rectangle(
        [icon_x, icon_y, icon_x + bw, icon_y + bh], radius=3, outline="black", width=2
    )
    term_y = icon_y + (bh - term_h) // 2
    draw.rounded_rectangle(
        [icon_x + bw, term_y, icon_x + bw + term_w, term_y + term_h],
        radius=1,
        fill="black",
    )
    inner_pad = 3
    max_fill_w = bw - (inner_pad * 2) - 1
    fill_w = max(2, int(max_fill_w * (min(level, 100) / 100.0)))
    draw.rectangle(
        [
            icon_x + inner_pad,
            icon_y + inner_pad,
            icon_x + inner_pad + fill_w,
            icon_y + bh - inner_pad,
        ],
        fill="black",
    )
    return int(round((icon_x + bw + term_w) - x))


def draw_brightness_button(
    draw: Any, x: int, y: int, size: int = 34
) -> tuple[int, int]:
    """Renders a tactile brightness toggle icon button."""
    x0, y0 = x, y
    x1, y1 = x + size, y + size
    draw.rounded_rectangle(
        [x0, y0, x1, y1], radius=6, fill="#f4f4f4", outline="black", width=2
    )
    cx, cy = x0 + size / 2.0, y0 + size / 2.0
    r_core = max(4.0, size * 0.14)
    r_in = r_core + 2.5
    r_out = r_core + 6.0
    draw.ellipse([cx - r_core, cy - r_core, cx + r_core, cy + r_core], fill="black")
    for deg in (0, 45, 90, 135, 180, 225, 270, 315):
        rad = math.radians(deg)
        draw.line(
            [
                (cx + math.cos(rad) * r_in, cy + math.sin(rad) * r_in),
                (cx + math.cos(rad) * r_out, cy + math.sin(rad) * r_out),
            ],
            fill="black",
            width=2,
        )
    return x0, x1


def draw_refresh_button(draw: Any, x: int, y: int, size: int = 34) -> tuple[int, int]:
    """Renders a matched vector circular-arrow refresh icon button."""
    x0, y0 = x, y
    x1, y1 = x + size, y + size
    draw.rounded_rectangle(
        [x0, y0, x1, y1], radius=6, fill="#f4f4f4", outline="black", width=2
    )
    cx, cy = x0 + size / 2.0, y0 + size / 2.0
    r = size * 0.27
    # Draw clockwise ~280° arc leaving an opening at upper-right for the arrowhead
    draw.arc([cx - r, cy - r, cx + r, cy + r], start=35, end=325, fill="black", width=2)
    # Crisp triangular arrowhead pointing clockwise at ~325° (upper-right)
    tip_rad = math.radians(332)
    tip_x = cx + math.cos(tip_rad) * (r + 0.5)
    tip_y = cy + math.sin(tip_rad) * (r + 0.5)
    arrow_pts = [
        (tip_x + 1.5, tip_y + 1.5),
        (tip_x - 6.0, tip_y - 1.5),
        (tip_x - 0.5, tip_y - 6.5),
    ]
    draw.polygon(arrow_pts, fill="black")
    return x0, x1


def draw_bottom_button_bar(
    draw: Any,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    buttons: list[tuple[str, str]],
    active_view: str = "",
    font: Any = None,
) -> None:
    """Renders dynamic equal-width view tabs inside [x0, y0, x1, y1]."""
    if not buttons:
        return
    if font is None:
        font = get_font(12, bold=True)
    draw.line([(x0, y0), (x1, y0)], fill="#cccccc", width=1)
    btn_y0 = y0 + 6
    btn_y1 = max(btn_y0 + 22, y1 - 1)
    gap = 10
    total_w = x1 - x0
    col_w = max(20, (total_w - (len(buttons) - 1) * gap) // len(buttons))

    for i, (label, target_view) in enumerate(buttons):
        is_active = bool(target_view and target_view == active_view)
        display_label = f"● {label}" if is_active else label
        bx0 = x0 + i * (col_w + gap)
        bx1 = x1 if i == len(buttons) - 1 else bx0 + col_w
        bg = "black" if is_active else "#f4f4f4"
        fg = "white" if is_active else "black"
        draw.rounded_rectangle(
            [bx0, btn_y0, bx1, btn_y1], radius=6, fill=bg, outline="black", width=2
        )
        fit_label = ellipsize_to_width(draw, display_label, font, (bx1 - bx0) - 12)
        draw_centered_text(draw, bx0, btn_y0, bx1, btn_y1, fit_label, font, fill=fg)


def draw_status_strip(
    draw: Any,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    note: str = "",
) -> None:
    """Renders an inert non-interactive status strip inside [x0, y0, x1, y1]."""
    draw.rectangle([x0, y0, x1, y1], fill="white")
    draw.line([(x0, y0), (x1, y0)], fill="#dddddd", width=1)
    btn_y0 = y0 + 6
    btn_y1 = max(btn_y0 + 22, y1 - 1)
    label = note or "PRESS POWER BUTTON TO INTERACT"
    font = get_font(12, bold=True)
    draw.rounded_rectangle(
        [x0, btn_y0, x1, btn_y1],
        radius=6,
        fill="#f2f2f2",
        outline="#999999",
        width=2,
    )
    fit = ellipsize_to_width(draw, label, font, (x1 - x0) - 20)
    draw_centered_text(draw, x0, btn_y0, x1, btn_y1, fit, font, fill="#666666")
