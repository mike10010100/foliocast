#!/usr/bin/env python3
"""Generate publication-grade architectural, security, and touch-zone diagrams for docs.

Uses 2x supersampled Pillow rendering on a matte-slate + warm e-paper palette so
every diagram renders razor-sharp on both GitHub Light Mode and GitHub Dark Mode
without Mermaid layout spaghetti.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
# Guarantee host config/*.json files are never loaded
os.environ["SITE_CONFIG"] = str(REPO_ROOT / "config" / "site.example.json")
os.environ["FEEDS_CONFIG"] = str(REPO_ROOT / "config" / "feeds.example.json")
os.environ["SCHEDULE_CONFIG"] = str(REPO_ROOT / "config" / "schedule.example.json")

SERVER_DIR = REPO_ROOT / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

OUT_DIR = REPO_ROOT / "docs" / "images"

# Supersampling factor for smooth curves, chevrons, and anti-aliased lines
S = 2

# Palette: Editorial matte-slate + warm e-paper + disciplined semantic accents
BG_PANEL = (22, 24, 29, 255)
BORDER_PANEL = (52, 57, 68, 255)

ZONE_BG = (30, 33, 41, 255)
ZONE_BORDER = (58, 65, 79, 255)

PAPER_BG = (244, 243, 238, 255)
PAPER_BORDER = (212, 209, 200, 255)
PAPER_SUBTLE = (232, 230, 222, 255)
INK_DARK = (20, 22, 26, 255)
INK_MUTED = (82, 88, 100, 255)

SLATE_BG = (39, 43, 53, 255)
SLATE_BORDER = (68, 76, 92, 255)
TEXT_LIGHT = (241, 244, 249, 255)
TEXT_MUTED = (154, 163, 178, 255)

CYAN = (56, 189, 248, 255)
CYAN_DARK = (14, 116, 144, 255)
CYAN_SOFT = (23, 52, 68, 255)

AMBER = (245, 158, 11, 255)
AMBER_DARK = (180, 83, 9, 255)
AMBER_SOFT = (61, 43, 18, 255)

EMERALD = (52, 211, 153, 255)
EMERALD_DARK = (4, 120, 87, 255)
EMERALD_SOFT = (18, 56, 46, 255)


def _font(
    size: int, bold: bool = False, mono: bool = False
) -> ImageFont.FreeTypeFont | Any:
    px = int(round(size * S))
    if mono:
        paths = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
            if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf"
            if bold
            else "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
        ]
    elif bold:
        paths = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
    else:
        paths = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    for p in paths:
        if os.path.exists(p):
            return ImageFont.truetype(p, px)
    return ImageFont.load_default()


def _rrect(
    draw: ImageDraw.ImageDraw,
    box: tuple[float, float, float, float],
    radius: float,
    fill: tuple[int, int, int, int] | None = None,
    outline: tuple[int, int, int, int] | None = None,
    width: float = 1.0,
) -> None:
    x0, y0, x1, y1 = box
    draw.rounded_rectangle(
        [x0 * S, y0 * S, x1 * S, y1 * S],
        radius=radius * S,
        fill=fill,
        outline=outline,
        width=max(1, int(round(width * S))),
    )


def _text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    *,
    fill: tuple[int, int, int, int],
    font: Any,
    anchor: str = "la",
) -> None:
    draw.text((xy[0] * S, xy[1] * S), text, fill=fill, font=font, anchor=anchor)


def _line(
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    *,
    fill: tuple[int, int, int, int],
    width: float = 2.0,
) -> None:
    scaled = [(x * S, y * S) for x, y in pts]
    draw.line(scaled, fill=fill, width=max(1, int(round(width * S))), joint="curve")


def _arrow_head(
    draw: ImageDraw.ImageDraw,
    tip: tuple[float, float],
    direction: str,
    *,
    fill: tuple[int, int, int, int],
    size: float = 7.0,
) -> None:
    tx, ty = tip
    sz = size
    if direction == "right":
        poly = [
            (tx, ty),
            (tx - sz * 1.35, ty - sz * 0.72),
            (tx - sz * 1.35, ty + sz * 0.72),
        ]
    elif direction == "left":
        poly = [
            (tx, ty),
            (tx + sz * 1.35, ty - sz * 0.72),
            (tx + sz * 1.35, ty + sz * 0.72),
        ]
    elif direction == "down":
        poly = [
            (tx, ty),
            (tx - sz * 0.72, ty - sz * 1.35),
            (tx + sz * 0.72, ty - sz * 1.35),
        ]
    else:  # up
        poly = [
            (tx, ty),
            (tx - sz * 0.72, ty + sz * 1.35),
            (tx + sz * 0.72, ty + sz * 1.35),
        ]
    draw.polygon([(x * S, y * S) for x, y in poly], fill=fill)


def _pill(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    *,
    bg: tuple[int, int, int, int],
    fg: tuple[int, int, int, int],
    border: tuple[int, int, int, int] | None = None,
    font_size: int = 10,
    pad_x: float = 9,
    pad_y: float = 4,
    mono: bool = True,
    center_x: bool = False,
) -> float:
    f = _font(font_size, bold=True, mono=mono)
    bbox = draw.textbbox((0, 0), text, font=f)
    tw = (bbox[2] - bbox[0]) / S
    th = (bbox[3] - bbox[1]) / S
    w = tw + pad_x * 2
    h = th + pad_y * 2 + 2
    x0 = xy[0] - w / 2 if center_x else xy[0]
    y0 = xy[1]
    _rrect(
        draw, (x0, y0, x0 + w, y0 + h), radius=h / 2, fill=bg, outline=border, width=1.0
    )
    _text(draw, (x0 + w / 2, y0 + h / 2), text, fill=fg, font=f, anchor="mm")
    return w


def _new_panel(
    width: int, height: int, pad: int = 16
) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    """Creates a supersampled transparent canvas with a soft-shadowed matte-slate panel."""
    total_w = (width + pad * 2) * S
    total_h = (height + pad * 2) * S
    canvas = Image.new("RGBA", (total_w, total_h), (0, 0, 0, 0))

    shadow = Image.new("RGBA", (total_w, total_h), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle(
        [pad * S, (pad + 4) * S, (pad + width) * S, (pad + height + 4) * S],
        radius=22 * S,
        fill=(8, 10, 14, 90),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=9 * S))
    canvas.alpha_composite(shadow)

    draw = ImageDraw.Draw(canvas)
    _rrect(
        draw,
        (pad, pad, pad + width, pad + height),
        radius=20,
        fill=BG_PANEL,
        outline=BORDER_PANEL,
        width=1.5,
    )
    return canvas, draw


def _save_supersampled(img: Image.Image, path: Path) -> None:
    final = img.resize((img.width // S, img.height // S), Image.Resampling.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    final.save(path, format="PNG", optimize=True)
    size_kb = path.stat().st_size / 1024.0
    print(
        f"wrote {path.relative_to(REPO_ROOT)} ({final.width}x{final.height}, {size_kb:.1f} KB)"
    )


# ---------------------------------------------------------------------------
# Diagram 1: System Architecture Overview
# ---------------------------------------------------------------------------


def build_architecture_diagram() -> Image.Image:
    w, h, pad = 1480, 690, 16
    img, draw = _new_panel(w, h, pad=pad)
    ox, oy = pad, pad

    # Header bar
    _pill(
        draw,
        (ox + 28, oy + 24),
        "FOLIOCAST v2",
        bg=PAPER_BG,
        fg=INK_DARK,
        font_size=11,
        pad_x=11,
        pad_y=5,
        mono=False,
    )
    _text(
        draw,
        (ox + 158, oy + 36),
        "System Architecture & Data Flow",
        fill=TEXT_LIGHT,
        font=_font(20, bold=True),
        anchor="lm",
    )

    # Legend pills on top right
    lx = ox + w - 410
    for dot_col, label in [
        (CYAN, "Data & HTTP"),
        (AMBER, "Signed Policy / OTA"),
        (EMERALD, "Hardware I/O"),
    ]:
        draw.ellipse(
            [(lx) * S, (oy + 31) * S, (lx + 10) * S, (oy + 41) * S],
            fill=dot_col,
        )
        _text(
            draw,
            (lx + 16, oy + 36),
            label,
            fill=TEXT_MUTED,
            font=_font(11),
            anchor="lm",
        )
        lx += 134

    # Subtle header divider
    _line(
        draw,
        [(ox + 28, oy + 68), (ox + w - 28, oy + 68)],
        fill=(45, 50, 61, 255),
        width=1.0,
    )

    # 3 Column Zone Bounds
    zy0, zy1 = oy + 86, oy + h - 26
    z1 = (ox + 28, zy0, ox + 340, zy1)  # External Feeds (312w)
    z2 = (ox + 404, zy0, ox + 944, zy1)  # Host Server (540w)
    z3 = (ox + 1066, zy0, ox + w - 28, zy1)  # Kindle PW5 (386w)

    for zbox, title, accent in [
        (z1, "1  EXTERNAL FEEDS", CYAN),
        (z2, "2  HOST SERVER  ·  PYTHON 3.14 (29 MODULES)", CYAN),
        (z3, "3  KINDLE PW5  ·  GO 1.27 ARMv7", EMERALD),
    ]:
        _rrect(draw, zbox, radius=14, fill=ZONE_BG, outline=ZONE_BORDER, width=1.2)
        _text(
            draw,
            (zbox[0] + 18, zbox[1] + 22),
            title,
            fill=accent,
            font=_font(11, bold=True, mono=True),
            anchor="lm",
        )

    # --- Column 1: External Feeds (4 crisp warm e-paper cards) ---
    feeds = [
        ("GTFS Static + RT", "Any transit agency worldwide", "PROTOBUF · MULTI-FEED"),
        ("GBFS v2 / v3", "Citi Bike · Bluebikes · PubliBike", "E-BIKE PRIORITY"),
        ("Open-Meteo", "Global weather & 4-day outlook", "KEYLESS · °F / °C"),
        ("HTTP / JSON", "Home Assistant · IoT · Homelab", "${ENV_VAR} AUTH"),
    ]
    fx0, fx1 = z1[0] + 16, z1[2] - 16
    fy = zy0 + 46
    fh, fgap = 114, 18
    feed_rights: list[tuple[float, float]] = []
    for title, sub, tag in feeds:
        _rrect(
            draw,
            (fx0, fy, fx1, fy + fh),
            radius=10,
            fill=PAPER_BG,
            outline=PAPER_BORDER,
        )
        _text(
            draw,
            (fx0 + 16, fy + 24),
            title,
            fill=INK_DARK,
            font=_font(14, bold=True),
            anchor="lm",
        )
        _text(
            draw, (fx0 + 16, fy + 50), sub, fill=INK_MUTED, font=_font(11), anchor="lm"
        )
        _pill(
            draw,
            (fx0 + 16, fy + 74),
            tag,
            bg=PAPER_SUBTLE,
            fg=CYAN_DARK,
            font_size=9,
            pad_x=8,
            pad_y=4,
        )
        feed_rights.append((fx1, fy + fh / 2))
        fy += fh + fgap

    # --- Column 2: Host Server (structured vertical pipeline, zero crossing edges) ---
    sx0, sx1 = z2[0] + 18, z2[2] - 18
    mid_gap = 14
    half_w = (sx1 - sx0 - mid_gap) / 2

    # Row 1: Config Stores + Schedule v2 & Fleet
    r1y0, r1y1 = zy0 + 46, zy0 + 132
    cfg_box = (sx0, r1y0, sx0 + half_w, r1y1)
    sch_box = (sx0 + half_w + mid_gap, r1y0, sx1, r1y1)

    _rrect(draw, cfg_box, radius=10, fill=SLATE_BG, outline=SLATE_BORDER, width=1.2)
    _text(
        draw,
        (cfg_box[0] + 14, r1y0 + 24),
        "Config Stores",
        fill=TEXT_LIGHT,
        font=_font(13, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (cfg_box[0] + 14, r1y0 + 48),
        "site.json · feeds.json",
        fill=TEXT_MUTED,
        font=_font(10, mono=True),
        anchor="lm",
    )
    _text(
        draw,
        (cfg_box[0] + 14, r1y0 + 66),
        "Hot-reload + cache invalidation",
        fill=TEXT_MUTED,
        font=_font(10),
        anchor="lm",
    )

    _rrect(draw, sch_box, radius=10, fill=SLATE_BG, outline=SLATE_BORDER, width=1.2)
    _text(
        draw,
        (sch_box[0] + 14, r1y0 + 24),
        "Schedule v2 & Fleet",
        fill=TEXT_LIGHT,
        font=_font(13, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (sch_box[0] + 14, r1y0 + 48),
        "state_machine · device_registry",
        fill=TEXT_MUTED,
        font=_font(10, mono=True),
        anchor="lm",
    )
    _text(
        draw,
        (sch_box[0] + 14, r1y0 + 66),
        "Phases, policy v2 & device queues",
        fill=TEXT_MUTED,
        font=_font(10),
        anchor="lm",
    )

    # Row 2: FeedManager & Providers (narrowed slightly on right to leave clean rail for Schedule->HTTP)
    pipe_x1 = sx1 - 24
    r2y0, r2y1 = r1y1 + 30, r1y1 + 138
    _rrect(
        draw, (sx0, r2y0, pipe_x1, r2y1), radius=10, fill=PAPER_BG, outline=PAPER_BORDER
    )
    _text(
        draw,
        (sx0 + 16, r2y0 + 24),
        "FeedManager & Pluggable Providers",
        fill=INK_DARK,
        font=_font(14, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (sx0 + 16, r2y0 + 50),
        "Demand-driven fetch_many()  →  Typed Observation[T] envelopes",
        fill=INK_MUTED,
        font=_font(11),
        anchor="lm",
    )
    px = sx0 + 16
    for ptag in ["NJT BUS/RAIL", "PATH", "GTFS", "GBFS", "OPEN-METEO", "HTTP"]:
        pw = _pill(
            draw,
            (px, r2y0 + 72),
            ptag,
            bg=PAPER_SUBTLE,
            fg=INK_DARK,
            font_size=9,
            pad_x=7,
            pad_y=3,
        )
        px += pw + 6

    # Row 3: Declarative DSL & Native Canvas
    r3y0, r3y1 = r2y1 + 30, r2y1 + 138
    _rrect(
        draw, (sx0, r3y0, pipe_x1, r3y1), radius=10, fill=PAPER_BG, outline=PAPER_BORDER
    )
    _text(
        draw,
        (sx0 + 16, r3y0 + 24),
        "Declarative DSL & Native Canvas",
        fill=INK_DARK,
        font=_font(14, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (sx0 + 16, r3y0 + 50),
        "Rect-bound widget tree  →  ScaledDraw @ 1648×1236 (300 PPI)",
        fill=INK_MUTED,
        font=_font(11),
        anchor="lm",
    )
    px = sx0 + 16
    for ptag in ["BUS", "RAIL", "PATH", "BIKES (1-12)", "WEATHER", "CUSTOM JSON"]:
        pw = _pill(
            draw,
            (px, r3y0 + 72),
            ptag,
            bg=PAPER_SUBTLE,
            fg=CYAN_DARK,
            font_size=9,
            pad_x=7,
            pad_y=3,
        )
        px += pw + 6

    # Row 4: HTTP Server, Web UI, Signing & Discovery
    r4y0, r4y1 = r3y1 + 30, zy1 - 18
    _rrect(
        draw, (sx0, r4y0, sx1, r4y1), radius=10, fill=CYAN_SOFT, outline=CYAN, width=1.4
    )
    _text(
        draw,
        (sx0 + 16, r4y0 + 24),
        "HTTP Server, Web UI, OTA & Discovery",
        fill=TEXT_LIGHT,
        font=_font(14, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (sx0 + 16, r4y0 + 50),
        "server.py :8000  ·  web_ui · ota · identity  ·  UDP :8001 / mDNS",
        fill=(186, 230, 253, 255),
        font=_font(10, mono=True),
        anchor="lm",
    )
    px = sx0 + 16
    for ptag, bg, fg in [
        ("ETAG 304", SLATE_BG, CYAN),
        ("FOLIOCAST-RESP-V2", AMBER_SOFT, AMBER),
        ("POST CONTROL PLANE", SLATE_BG, TEXT_LIGHT),
    ]:
        pw = _pill(
            draw, (px, r4y0 + 74), ptag, bg=bg, fg=fg, font_size=9, pad_x=8, pad_y=4
        )
        px += pw + 8

    # Internal Host Arrows (completely orthogonal, zero crossings)
    pipe_cx = (sx0 + pipe_x1) / 2
    # Config -> FeedManager
    cfg_cx = (cfg_box[0] + cfg_box[2]) / 2
    _line(draw, [(cfg_cx, r1y1), (cfg_cx, r2y0 - 4)], fill=CYAN, width=2.0)
    _arrow_head(draw, (cfg_cx, r2y0), "down", fill=CYAN, size=6.0)

    # FeedManager -> DSL
    _line(draw, [(pipe_cx, r2y1), (pipe_cx, r3y0 - 4)], fill=CYAN, width=2.0)
    _arrow_head(draw, (pipe_cx, r3y0), "down", fill=CYAN, size=6.0)

    # DSL -> HTTP Server
    _line(draw, [(pipe_cx, r3y1), (pipe_cx, r4y0 - 4)], fill=CYAN, width=2.0)
    _arrow_head(draw, (pipe_cx, r4y0), "down", fill=CYAN, size=6.0)

    # Schedule & Fleet -> HTTP Server cleanly along the dedicated right gutter
    rail_x = sx1 - 10
    _line(draw, [(rail_x, r1y1), (rail_x, r4y0 - 4)], fill=AMBER, width=2.0)
    _arrow_head(draw, (rail_x, r4y0), "down", fill=AMBER, size=6.0)

    # --- Bus Bridge 1: External Feeds -> FeedManager ---
    bus_x = (z1[2] + z2[0]) / 2
    target_y = (r2y0 + r2y1) / 2
    for rx, ry in feed_rights:
        _line(draw, [(rx, ry), (bus_x, ry)], fill=CYAN, width=1.8)
    _line(
        draw,
        [(bus_x, feed_rights[0][1]), (bus_x, feed_rights[-1][1])],
        fill=CYAN,
        width=1.8,
    )
    _line(draw, [(bus_x, target_y), (sx0 - 4, target_y)], fill=CYAN, width=2.2)
    _arrow_head(draw, (sx0, target_y), "right", fill=CYAN, size=6.5)

    # --- Column 3: Kindle Paperwhite 5 ---
    kx0, kx1 = z3[0] + 18, z3[2] - 18

    # Bootstrap Launcher
    k1y0, k1y1 = zy0 + 46, zy0 + 124
    _rrect(
        draw,
        (kx0, k1y0, kx1, k1y1),
        radius=10,
        fill=SLATE_BG,
        outline=SLATE_BORDER,
        width=1.2,
    )
    _text(
        draw,
        (kx0 + 14, k1y0 + 24),
        "FolioCast.sh Bootstrap",
        fill=TEXT_LIGHT,
        font=_font(13, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (kx0 + 14, k1y0 + 49),
        "Cascading LAN discovery · ELF/SHA-256 backup",
        fill=TEXT_MUTED,
        font=_font(10),
        anchor="lm",
    )

    # Native Go Client (Warm E-Paper hero with 2x2 micro-grid)
    k2y0, k2y1 = k1y1 + 28, k1y1 + 242
    _rrect(draw, (kx0, k2y0, kx1, k2y1), radius=10, fill=PAPER_BG, outline=PAPER_BORDER)
    _text(
        draw,
        (kx0 + 16, k2y0 + 24),
        "foliocast-arm Go Client",
        fill=INK_DARK,
        font=_font(14, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (kx0 + 16, k2y0 + 46),
        "Static ARMv7 binary · Zero external Go deps",
        fill=INK_MUTED,
        font=_font(10),
        anchor="lm",
    )

    micro = [
        ("Sync & OTA", "ETag 304 · syscall.Exec"),
        ("Ed25519 Trust", "Pinned key · Nonce auth"),
        ("Touch & Policy", "evdev · 1-5 dynamic tabs"),
        ("RTC Power Loop", "Clamped wake · Suspend"),
    ]
    mw = (kx1 - kx0 - 32 - 10) / 2
    mh = 60
    for idx, (mt, ms) in enumerate(micro):
        mr, mc = divmod(idx, 2)
        mx0 = kx0 + 16 + mc * (mw + 10)
        my0 = k2y0 + 66 + mr * (mh + 10)
        _rrect(
            draw,
            (mx0, my0, mx0 + mw, my0 + mh),
            radius=7,
            fill=PAPER_SUBTLE,
            outline=PAPER_BORDER,
        )
        _text(
            draw,
            (mx0 + 10, my0 + 20),
            mt,
            fill=INK_DARK,
            font=_font(11, bold=True),
            anchor="lm",
        )
        _text(
            draw, (mx0 + 10, my0 + 42), ms, fill=INK_MUTED, font=_font(9.5), anchor="lm"
        )

    # Kindle Hardware Chassis
    k3y0, k3y1 = k2y1 + 28, zy1 - 18
    _rrect(
        draw,
        (kx0, k3y0, kx1, k3y1),
        radius=10,
        fill=EMERALD_SOFT,
        outline=EMERALD,
        width=1.4,
    )
    _text(
        draw,
        (kx0 + 16, k3y0 + 24),
        "Kindle Paperwhite 5 Hardware",
        fill=TEXT_LIGHT,
        font=_font(13, bold=True),
        anchor="lm",
    )
    hw_items = [
        ("E-Ink", '/dev/fb0 · 6.8" 300 PPI Carta 1200'),
        ("Input", "/dev/input/event* · Touch + Power Key"),
        ("Light", "lipc / powerd · 17-LED Warm & Cool"),
        ("Sleep", "/sys/class/rtc/rtc0 + /sys/power/state"),
    ]
    hy = k3y0 + 50
    for hkey, hval in hw_items:
        _pill(
            draw,
            (kx0 + 16, hy - 9),
            hkey,
            bg=SLATE_BG,
            fg=EMERALD,
            font_size=9,
            pad_x=7,
            pad_y=2,
        )
        _text(
            draw,
            (kx0 + 78, hy),
            hval,
            fill=(209, 250, 229, 255),
            font=_font(10, mono=True),
            anchor="lm",
        )
        hy += 27

    # Kindle vertical arrows
    kcx = (kx0 + kx1) / 2
    _line(draw, [(kcx, k1y1), (kcx, k2y0 - 4)], fill=TEXT_MUTED, width=2.0)
    _arrow_head(draw, (kcx, k2y0), "down", fill=TEXT_MUTED, size=6.0)
    _line(draw, [(kcx, k2y1), (kcx, k3y0 - 4)], fill=EMERALD, width=2.2)
    _arrow_head(draw, (kcx, k3y0), "down", fill=EMERALD, size=6.5)

    # --- Protocol Bridge 2: Host HTTP Server <-> Kindle Go Client ---
    bx0, bx1 = z2[2] + 4, z3[0] - 4
    bmid = (bx0 + bx1) / 2
    # Clean orthogonal elbow from HTTP Server right side up to Go Client left side
    hy_out = (r4y0 + r4y1) / 2
    ky_in = (k2y0 + k2y1) / 2
    _line(
        draw,
        [(sx1, hy_out), (bmid, hy_out), (bmid, ky_in), (kx0 - 4, ky_in)],
        fill=AMBER,
        width=2.4,
    )
    _arrow_head(draw, (kx0, ky_in), "right", fill=AMBER, size=7.0)
    _arrow_head(draw, (sx1 + 1, hy_out), "left", fill=AMBER, size=6.0)

    # Stacked protocol badges centered cleanly on the vertical bridge rail
    badge_specs = [
        ("ETag 304", SLATE_BG, CYAN),
        ("Ed25519 v2", AMBER_SOFT, AMBER),
        ("Policy v2", SLATE_BG, TEXT_LIGHT),
        ("Signed OTA", AMBER_SOFT, AMBER),
    ]
    step_y = 32
    block_h = (len(badge_specs) - 1) * step_y + 20
    py_start = (ky_in + hy_out) / 2 - block_h / 2
    for badge_txt, bg, fg in badge_specs:
        _pill(
            draw,
            (bmid, py_start),
            badge_txt,
            bg=bg,
            fg=fg,
            border=(66, 72, 86, 255),
            font_size=9,
            pad_x=8,
            pad_y=4,
            center_x=True,
        )
        py_start += step_y

    return img


# ---------------------------------------------------------------------------
# Diagram 2: Security Cryptographic Trust Chain
# ---------------------------------------------------------------------------


def build_security_diagram() -> Image.Image:
    w, h, pad = 1480, 650, 16
    img, draw = _new_panel(w, h, pad=pad)
    ox, oy = pad, pad

    # Header
    _pill(
        draw,
        (ox + 28, oy + 24),
        "FOLIOCAST-*-v2",
        bg=AMBER_SOFT,
        fg=AMBER,
        border=AMBER,
        font_size=11,
        pad_x=11,
        pad_y=5,
    )
    _text(
        draw,
        (ox + 178, oy + 36),
        "End-to-End Ed25519 Cryptographic Trust Chain",
        fill=TEXT_LIGHT,
        font=_font(20, bold=True),
        anchor="lm",
    )
    _line(
        draw,
        [(ox + 28, oy + 68), (ox + w - 28, oy + 68)],
        fill=(45, 50, 61, 255),
        width=1.0,
    )

    # Top gutter reserved for clean compile-time pin rail (Zone 1 -> Zone 3, zero crossings)
    zy0, zy1 = oy + 116, oy + h - 26
    z1 = (ox + 28, zy0, ox + 408, zy1)  # Build Host (380w)
    z2 = (ox + 498, zy0, ox + 962, zy1)  # Runtime Server (464w)
    z3 = (ox + 1052, zy0, ox + w - 28, zy1)  # Kindle Client (400w)

    for zbox, title, accent in [
        (z1, "1  BUILD HOST  ·  OFFLINE ROOT", AMBER),
        (z2, "2  RUNTIME SERVER  ·  NO ROOT KEY", CYAN),
        (z3, "3  KINDLE PW5  ·  PINNED TRUST", EMERALD),
    ]:
        _rrect(draw, zbox, radius=14, fill=ZONE_BG, outline=ZONE_BORDER, width=1.2)
        _text(
            draw,
            (zbox[0] + 18, zbox[1] + 22),
            title,
            fill=accent,
            font=_font(11, bold=True, mono=True),
            anchor="lm",
        )

    # --- Zone 1: Offline Root Key ---
    r1x0, r1x1 = z1[0] + 18, z1[2] - 18
    root_y0, root_y1 = zy0 + 52, zy0 + 258
    _rrect(
        draw,
        (r1x0, root_y0, r1x1, root_y1),
        radius=12,
        fill=AMBER_SOFT,
        outline=AMBER,
        width=1.6,
    )
    _pill(
        draw,
        (r1x0 + 16, root_y0 + 16),
        "ED25519 ROOT KEY",
        bg=AMBER,
        fg=INK_DARK,
        font_size=9,
        pad_x=8,
        pad_y=3,
    )
    _text(
        draw,
        (r1x0 + 16, root_y0 + 60),
        "Release Private Key",
        fill=TEXT_LIGHT,
        font=_font(16, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (r1x0 + 16, root_y0 + 86),
        "secrets/ota_ed25519.key  (0600)",
        fill=(253, 230, 138, 255),
        font=_font(11, mono=True),
        anchor="lm",
    )
    _line(
        draw,
        [(r1x0 + 16, root_y0 + 108), (r1x1 - 16, root_y0 + 108)],
        fill=(120, 82, 24, 255),
        width=1.0,
    )
    for idx, line in enumerate(
        [
            "• Never committed to git",
            "• Never baked into Docker layers",
            "• Passed via BuildKit secret only",
        ]
    ):
        _text(
            draw,
            (r1x0 + 16, root_y0 + 130 + idx * 23),
            line,
            fill=(254, 243, 199, 255),
            font=_font(11),
            anchor="lm",
        )

    # Bottom build note in Zone 1
    _rrect(
        draw,
        (r1x0, root_y1 + 24, r1x1, zy1 - 18),
        radius=10,
        fill=SLATE_BG,
        outline=SLATE_BORDER,
    )
    _text(
        draw,
        (r1x0 + 14, root_y1 + 52),
        "Fail-Closed Build Pipeline",
        fill=TEXT_LIGHT,
        font=_font(12.5, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (r1x0 + 14, root_y1 + 80),
        "Makefile, Dockerfile & USB installer",
        fill=TEXT_MUTED,
        font=_font(10.5),
        anchor="lm",
    )
    _text(
        draw,
        (r1x0 + 14, root_y1 + 100),
        "refuse unsigned releases by default",
        fill=TEXT_MUTED,
        font=_font(10.5),
        anchor="lm",
    )
    _text(
        draw,
        (r1x0 + 14, root_y1 + 126),
        "Empty OTAPublicKey disables OTA",
        fill=(253, 230, 138, 255),
        font=_font(10, mono=True),
        anchor="lm",
    )

    # --- Zone 2: Runtime Server Artifacts (aligned 1:1 horizontally with Zone 3 gates!) ---
    s2x0, s2x1 = z2[0] + 18, z2[2] - 18

    # Runtime isolation banner at top of Zone 2 (matches Zone 3 Pinned Key card height)
    _rrect(
        draw,
        (s2x0, zy0 + 44, s2x1, zy0 + 118),
        radius=10,
        fill=SLATE_BG,
        outline=SLATE_BORDER,
    )
    _text(
        draw,
        (s2x0 + 14, zy0 + 68),
        "Root private key is NEVER mounted at runtime",
        fill=TEXT_LIGHT,
        font=_font(11.5, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (s2x0 + 14, zy0 + 93),
        "Compromising host server cannot forge OTA binaries",
        fill=TEXT_MUTED,
        font=_font(10.5),
        anchor="lm",
    )

    # Zone 3 vertical anchor points (shared across Zone 2 & Zone 3 for laser-straight horizontal arrows)
    pk_y0, pk_y1 = zy0 + 44, zy0 + 118
    vg_y0 = pk_y1 + 18

    # 3 equally spaced horizontal lanes starting cleanly below the "Fail-Closed Verification Gates" heading
    lane_h = 84
    lane_gap = 16
    lane1_y0 = vg_y0 + 42
    lane2_y0 = lane1_y0 + lane_h + lane_gap
    lane3_y0 = lane2_y0 + lane_h + lane_gap

    # Card 1: Signed OTA Manifest
    m_y0, m_y1 = lane1_y0, lane1_y0 + lane_h
    _rrect(
        draw, (s2x0, m_y0, s2x1, m_y1), radius=10, fill=PAPER_BG, outline=PAPER_BORDER
    )
    _text(
        draw,
        (s2x0 + 16, m_y0 + 21),
        "Signed OTA Release Manifest",
        fill=INK_DARK,
        font=_font(13, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (s2x0 + 16, m_y0 + 42),
        "foliocast-arm.manifest.json  +  foliocast-arm",
        fill=INK_MUTED,
        font=_font(10, mono=True),
        anchor="lm",
    )
    _pill(
        draw,
        (s2x0 + 16, m_y0 + 57),
        "foliocast-ota-v2 · TOCTOU-SAFE SHA-256",
        bg=PAPER_SUBTLE,
        fg=AMBER_DARK,
        font_size=8.5,
        pad_x=7,
        pad_y=2,
    )

    # Card 2: Server Identity Key & Cert
    c_y0, c_y1 = lane2_y0, lane2_y0 + lane_h
    _rrect(
        draw, (s2x0, c_y0, s2x1, c_y1), radius=10, fill=PAPER_BG, outline=PAPER_BORDER
    )
    _text(
        draw,
        (s2x0 + 16, c_y0 + 21),
        "Server Identity Key & Certificate",
        fill=INK_DARK,
        font=_font(13, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (s2x0 + 16, c_y0 + 42),
        "server_identity.key (0400)  +  .cert.json",
        fill=INK_MUTED,
        font=_font(10, mono=True),
        anchor="lm",
    )
    _pill(
        draw,
        (s2x0 + 16, c_y0 + 57),
        "foliocast-server-v2 · PER-BUILD EPHEMERAL",
        bg=PAPER_SUBTLE,
        fg=CYAN_DARK,
        font_size=8.5,
        pad_x=7,
        pad_y=2,
    )

    # Card 3: Signed HTTP Responses
    resp_y0, resp_y1 = lane3_y0, lane3_y0 + lane_h
    _rrect(
        draw,
        (s2x0, resp_y0, s2x1, resp_y1),
        radius=10,
        fill=CYAN_SOFT,
        outline=CYAN,
        width=1.4,
    )
    _text(
        draw,
        (s2x0 + 16, resp_y0 + 21),
        "Signed HTTP Responses (Every Poll)",
        fill=TEXT_LIGHT,
        font=_font(13, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (s2x0 + 16, resp_y0 + 44),
        "X-FolioCast-Auth  +  X-FolioCast-Cert",
        fill=(186, 230, 253, 255),
        font=_font(10, mono=True),
        anchor="lm",
    )
    _text(
        draw,
        (s2x0 + 16, resp_y0 + 66),
        "Signs: 32-hex Nonce · Path · Status · Body SHA-256 · 13 Headers",
        fill=TEXT_MUTED,
        font=_font(9.5),
        anchor="lm",
    )

    # Internal Zone 2 arrow: Server Identity -> Signed HTTP Responses
    s2_cx = (s2x0 + s2x1) / 2
    _line(draw, [(s2_cx, c_y1), (s2_cx, resp_y0 - 4)], fill=CYAN, width=2.2)
    _arrow_head(draw, (s2_cx, resp_y0), "down", fill=CYAN, size=5.5)

    # --- Zone 3: Kindle Pinned Trust ---
    k3x0, k3x1 = z3[0] + 18, z3[2] - 18

    # Pinned Pubkey Card
    _rrect(
        draw,
        (k3x0, pk_y0, k3x1, pk_y1),
        radius=10,
        fill=EMERALD_SOFT,
        outline=EMERALD,
        width=1.5,
    )
    _text(
        draw,
        (k3x0 + 16, pk_y0 + 23),
        "Pinned Release Public Key",
        fill=TEXT_LIGHT,
        font=_font(13.5, bold=True),
        anchor="lm",
    )
    _text(
        draw,
        (k3x0 + 16, pk_y0 + 48),
        "main.OTAPublicKey (Base64 in binary)",
        fill=(167, 243, 208, 255),
        font=_font(10, mono=True),
        anchor="lm",
    )

    # Verification Gates Container Card
    _rrect(
        draw,
        (k3x0, vg_y0, k3x1, resp_y1 + 14),
        radius=10,
        fill=PAPER_BG,
        outline=PAPER_BORDER,
    )
    _text(
        draw,
        (k3x0 + 16, vg_y0 + 22),
        "Fail-Closed Verification Gates",
        fill=INK_DARK,
        font=_font(13, bold=True),
        anchor="lm",
    )

    gate_boxes = [
        (
            m_y0 + 6,
            m_y1 - 6,
            "1. OTA Binary Gate",
            "Ed25519 sig · SemVer > current · exact SHA-256",
        ),
        (
            c_y0 + 6,
            c_y1 - 6,
            "2. Server Cert Gate",
            "Cert chain signed by pinned OTAPublicKey",
        ),
        (
            resp_y0 + 6,
            resp_y1 - 6,
            "3. Response Gate",
            "Fresh nonce · 13 control headers · body SHA-256",
        ),
    ]
    gate_mids: list[float] = []
    for gy0, gy1, gt, gd in gate_boxes:
        _rrect(
            draw,
            (k3x0 + 14, gy0, k3x1 - 14, gy1),
            radius=8,
            fill=PAPER_SUBTLE,
            outline=PAPER_BORDER,
        )
        gh = gy1 - gy0
        _text(
            draw,
            (k3x0 + 26, gy0 + gh * 0.34),
            f"✓  {gt}",
            fill=EMERALD_DARK,
            font=_font(11.5, bold=True),
            anchor="lm",
        )
        _text(
            draw,
            (k3x0 + 26, gy0 + gh * 0.70),
            gd,
            fill=INK_MUTED,
            font=_font(9.5),
            anchor="lm",
        )
        gate_mids.append((gy0 + gy1) / 2)

    # Arrow Pinned Key -> Gates
    k3_cx = (k3x0 + k3x1) / 2
    _line(draw, [(k3_cx, pk_y1), (k3_cx, vg_y0 - 4)], fill=EMERALD, width=2.2)
    _arrow_head(draw, (k3_cx, vg_y0), "down", fill=EMERALD, size=5.5)

    # --- Top Compile-Time Pin Rail (vertical legs clear of zone header labels!) ---
    pin_y = oy + 90
    pin_left_x = r1x1 - 28
    pin_right_x = k3x1 - 28
    _line(
        draw,
        [
            (pin_left_x, root_y0),
            (pin_left_x, pin_y),
            (pin_right_x, pin_y),
            (pin_right_x, pk_y0 - 4),
        ],
        fill=AMBER,
        width=2.0,
    )
    _arrow_head(draw, (pin_right_x, pk_y0), "down", fill=AMBER, size=6.0)
    _pill(
        draw,
        ((pin_left_x + pin_right_x) / 2, pin_y - 11),
        "Compile-Time Pin  (-ldflags -X main.OTAPublicKey=...)",
        bg=AMBER_SOFT,
        fg=AMBER,
        border=AMBER,
        font_size=9.5,
        pad_x=10,
        pad_y=3,
        center_x=True,
    )

    # --- Clean Horizontal Cross-Zone Arrows (ZERO crossings anywhere!) ---
    g1_mid = (z1[2] + z2[0]) / 2
    m_mid = (m_y0 + m_y1) / 2
    c_mid = (c_y0 + c_y1) / 2
    resp_mid = (resp_y0 + resp_y1) / 2

    # RootKey -> Manifest (straight horizontal!)
    _line(draw, [(r1x1, m_mid), (s2x0 - 4, m_mid)], fill=AMBER, width=2.2)
    _arrow_head(draw, (s2x0, m_mid), "right", fill=AMBER, size=6.5)
    _pill(
        draw,
        (g1_mid, m_mid - 26),
        "Signs",
        bg=AMBER_SOFT,
        fg=AMBER,
        font_size=9,
        pad_x=7,
        pad_y=2,
        center_x=True,
    )

    # RootKey -> Server Cert
    _line(
        draw,
        [
            (r1x1, root_y1 - 18),
            (g1_mid, root_y1 - 18),
            (g1_mid, c_mid),
            (s2x0 - 4, c_mid),
        ],
        fill=AMBER,
        width=2.2,
    )
    _arrow_head(draw, (s2x0, c_mid), "right", fill=AMBER, size=6.5)
    _pill(
        draw,
        (g1_mid, c_mid + 8),
        "Mints",
        bg=AMBER_SOFT,
        fg=AMBER,
        font_size=9,
        pad_x=7,
        pad_y=2,
        center_x=True,
    )

    # Zone 2 -> Zone 3: Three laser-straight parallel horizontal arrows!
    for y_pos, col in [
        (m_mid, AMBER),
        (c_mid, CYAN),
        (resp_mid, EMERALD),
    ]:
        _line(draw, [(s2x1, y_pos), (k3x0 - 4, y_pos)], fill=col, width=2.2)
        _arrow_head(draw, (k3x0, y_pos), "right", fill=col, size=6.5)

    return img


# ---------------------------------------------------------------------------
# Diagram 3: Annotated Kindle Paperwhite 5 Touch Zones
# ---------------------------------------------------------------------------


def build_touch_zones_diagram() -> Image.Image:
    """Overlays crisp, architectural touch-zone annotations on our anonymized PW5 render."""
    # Reuse the existing anonymized screenshot generator's rendering pipeline
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import generate_readme_screenshots as gen  # noqa: E402

    registry = gen.DashboardRegistry(dashboards_dir=None)
    five_tabs = [
        "transit_bus",
        "transit_rail",
        "transit_path",
        "micromobility",
        "weather",
    ]
    ctx = gen.RenderContext(
        now=gen.DEMO_NOW,
        site=gen.SITE_HOBOKEN,
        observations={
            "njt_bus": gen._hoboken_bus_obs(),
            "citibike": gen._hoboken_bikes_obs(4),
        },
        batt_level=87,
        active_view="transit_bus",
        available_views=five_tabs,
        view_labels=registry.view_labels(),
        width=800,
        height=600,
    )
    # Render 800x600 design space at scale=1.0 -> 800x600 logical, or 2x = 1600x1200 for supersampled placement!
    screen_gray = gen._render_raw_screen(registry, "transit_bus", ctx, scale=1.0 * S)
    screen_rgb = gen._apply_eink_paper_tone(screen_gray).convert("RGBA")

    # Overall panel layout: left = PW5 screen (800x600 logical), right = clean Gesture Legend (480w)
    w, h, pad = 1360, 740, 16
    img, draw = _new_panel(w, h, pad=pad)
    ox, oy = pad, pad

    # Header
    _pill(
        draw,
        (ox + 28, oy + 22),
        "800×600 DESIGN SPACE",
        bg=SLATE_BG,
        fg=CYAN,
        border=CYAN,
        font_size=10,
        pad_x=10,
        pad_y=4,
    )
    _text(
        draw,
        (ox + 204, oy + 34),
        "Kindle Paperwhite 5 Touch Zones & Hardware Controls",
        fill=TEXT_LIGHT,
        font=_font(19, bold=True),
        anchor="lm",
    )
    _line(
        draw,
        [(ox + 28, oy + 64), (ox + w - 28, oy + 64)],
        fill=(45, 50, 61, 255),
        width=1.0,
    )

    # Device frame containing 800x600 logical screen (placed at sx0, sy0)
    sx0, sy0 = ox + 42, oy + 96
    sw, sh = 800, 600
    _rrect(
        draw,
        (sx0 - 16, sy0 - 16, sx0 + sw + 16, sy0 + sh + 16),
        radius=18,
        fill=(18, 19, 22, 255),
        outline=(68, 72, 82, 255),
        width=1.5,
    )
    img.paste(screen_rgb, (int(sx0 * S), int(sy0 * S)))

    # Translucent zone highlight overlays drawn onto an RGBA overlay layer
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    zones = [
        # (num, x0, y0, x1, y1, color_rgba_fill, color_border, title, coords, desc)
        (
            "1",
            0,
            0,
            160,
            72,
            (56, 189, 248, 52),
            CYAN,
            "Top-Left Refresh",
            "x: 0..160, y ≤ 72",
            "Forces immediate data refresh",
        ),
        (
            "2",
            556,
            0,
            604,
            72,
            (245, 158, 11, 68),
            AMBER,
            "Frontlight Cycle (☼)",
            "x: 556..604, y ≤ 72",
            "Off (0) → Cozy (8/12) → Bright (18/8)",
        ),
        (
            "3",
            605,
            0,
            800,
            72,
            (52, 211, 153, 56),
            EMERALD,
            "Refresh (↻) + Forgiving Clock",
            "x: 605..800, y ≤ 72",
            "Tap [↻] or clock/date to force refresh",
        ),
        (
            "4",
            16,
            80,
            784,
            544,
            (148, 163, 184, 24),
            (148, 163, 184, 210),
            "Main Content Area",
            "y: 73..551",
            "Single tap: extend session · Double tap: refresh",
        ),
        (
            "5",
            16,
            552,
            784,
            596,
            (56, 189, 248, 56),
            CYAN,
            "Dynamic Policy Tabs (1–5)",
            "y ≥ 552 (equal slots)",
            "Maps 1:1 to X-FolioCast-Policy views & arms hold",
        ),
    ]

    for num, x0, y0, x1, y1, fill_rgba, border_col, _, _, _ in zones:
        _rrect(
            odraw,
            (sx0 + x0, sy0 + y0, sx0 + x1, sy0 + y1),
            radius=6,
            fill=fill_rgba,
            outline=border_col,
            width=2.2,
        )
        # Numbered pin badge placed cleanly off text
        bx = sx0 + x0 + 16
        by = sy0 + y0 - 2
        if num == "2":
            bx = sx0 + (x0 + x1) / 2
            by = sy0 + y0 - 2
        elif num == "3":
            bx = sx0 + x1 - 14
            by = sy0 + y0 - 2
        elif num == "4":
            bx = sx0 + x1 - 24
            by = sy0 + 382
        elif num == "5":
            bx = sx0 + x1 - 12
            by = sy0 + y0 - 2

        odraw.ellipse(
            [(bx - 12) * S, (by - 12) * S, (bx + 12) * S, (by + 12) * S],
            fill=border_col,
            outline=BG_PANEL,
            width=2 * S,
        )
        _text(
            odraw, (bx, by), num, fill=INK_DARK, font=_font(12, bold=True), anchor="mm"
        )

    img.alpha_composite(overlay)
    draw = ImageDraw.Draw(img)

    # Right-side Gesture Reference Cards
    lx0, lx1 = sx0 + sw + 44, ox + w - 28
    ly = sy0 - 16
    _text(
        draw,
        (lx0, ly + 10),
        "INTERACTIVE TOUCH & HARDWARE MAP",
        fill=CYAN,
        font=_font(11, bold=True, mono=True),
        anchor="lm",
    )
    ly += 30

    legend_entries = [
        (num, col, title, coords, desc)
        for num, _, _, _, _, _, col, title, coords, desc in zones
    ] + [
        (
            "6",
            AMBER,
            "Physical Power Button",
            "/dev/input/event0 (KEY_POWER)",
            "Sleep mode: wakes 90s session · Resident: exits",
        )
    ]

    card_h = 84
    card_gap = 12
    for num, col, title, coords, desc in legend_entries:
        _rrect(
            draw,
            (lx0, ly, lx1, ly + card_h),
            radius=10,
            fill=ZONE_BG,
            outline=ZONE_BORDER,
            width=1.2,
        )
        # Number circle
        cx, cy = lx0 + 24, ly + 26
        draw.ellipse(
            [(cx - 12) * S, (cy - 12) * S, (cx + 12) * S, (cy + 12) * S], fill=col
        )
        _text(
            draw, (cx, cy), num, fill=INK_DARK, font=_font(12, bold=True), anchor="mm"
        )

        _text(
            draw,
            (lx0 + 46, ly + 22),
            title,
            fill=TEXT_LIGHT,
            font=_font(13, bold=True),
            anchor="lm",
        )
        _text(
            draw,
            (lx0 + 46, ly + 44),
            coords,
            fill=col,
            font=_font(10, mono=True),
            anchor="lm",
        )
        _text(
            draw,
            (lx0 + 46, ly + 66),
            desc,
            fill=TEXT_MUTED,
            font=_font(10.5),
            anchor="lm",
        )
        ly += card_h + card_gap

    return img


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    _save_supersampled(
        build_architecture_diagram(), OUT_DIR / "architecture-overview.png"
    )
    _save_supersampled(build_security_diagram(), OUT_DIR / "security-trust-chain.png")
    _save_supersampled(build_touch_zones_diagram(), OUT_DIR / "kindle-touch-zones.png")


if __name__ == "__main__":
    main()
