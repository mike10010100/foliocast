"""Configurable schedule state machine for FolioCast v2.

Divides the day into named phases (`peak`, `offpeak`, `overnight` by default)
selected by ordered time windows, emits signed `X-FolioCast-Policy` headers
(`v=2`), and hot-reloads `config/schedule.json` with atomic save and read-only
fallback to `<CACHE_DIR>/schedule.json`.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from paths import resolve_cache_dir, resolve_schedule_config_path
from site_config import site_now

CONFIG_VERSION = 2
POLICY_VERSION = 2
MAX_CONFIG_BYTES = 64 * 1024
MAX_POLICY_LEN = 512

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
PRESENTATIONS = ("interactive", "idle", "dormant")
BUILTIN_VIEWS: tuple[str, ...] = (
    "transit_bus",
    "transit_rail",
    "transit_path",
    "micromobility",
    "weather",
)
MAX_BUTTON_VIEWS = 5
DEFAULT_BUTTON_VIEWS: tuple[str, ...] = (
    "transit_bus",
    "transit_rail",
    "micromobility",
    "weather",
)

MIN_POLL_INTERVAL = 30
MAX_POLL_INTERVAL = 7200
LIGHT_MAX = 24
MAX_PHASES = 16
MAX_WINDOWS = 64
MAX_NOTE_LEN = 120

SESSION_TIMEOUT_RANGE = (10, 1800)
FAST_POLL_HOLD_RANGE = (0, 7200)
HOLD_RANGE = (0, 14400)
TRANSITION_HORIZON_DAYS = 8

_PHASE_NAME_RE = re.compile(r"\A[a-z][a-z0-9_-]{0,23}\Z")
_TIME_RE = re.compile(r"\A([01]\d|2[0-4]):([0-5]\d)\Z")
_VIEW_NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,31}\Z")


class ConfigError(ValueError):
    """Raised when a schedule configuration is invalid."""


@dataclass(frozen=True)
class Lighting:
    brightness: int = 0
    warmth: int = 0


@dataclass(frozen=True)
class PhaseConfig:
    name: str
    poll_interval: int = 600
    presentation: str = "idle"
    status_note: str = ""
    lighting: Lighting = field(default_factory=Lighting)
    realtime: bool = True
    suspend: bool = True
    view: str | None = None
    views: tuple[str, ...] = DEFAULT_BUTTON_VIEWS
    interaction_view: str | None = None


@dataclass(frozen=True)
class Window:
    """Time window selecting `phase`. Wraps past midnight when start > end."""

    phase: str
    start: int
    end: int
    days: frozenset[int] = frozenset(range(7))
    view: str | None = None
    views: tuple[str, ...] = ()
    interaction_view: str | None = None

    def matches(self, dt: datetime) -> bool:
        minute = dt.hour * 60 + dt.minute
        weekday = dt.weekday()
        if self.start < self.end:
            return weekday in self.days and self.start <= minute < self.end
        if weekday in self.days and minute >= self.start:
            return True
        return (weekday - 1) % 7 in self.days and minute < self.end


@dataclass(frozen=True)
class InteractionConfig:
    session_timeout: int = 90
    session_lighting: Lighting = field(default_factory=lambda: Lighting(8, 12))
    fast_poll_hold: int = 600
    hold: int = 2700


@dataclass(frozen=True)
class ScheduleConfig:
    phases: Mapping[str, PhaseConfig]
    windows: tuple[Window, ...]
    default_phase: str
    interaction: InteractionConfig = field(default_factory=InteractionConfig)
    force_phase: str = ""
    force_fast_poll: bool = False

    def to_dict(self) -> dict[str, Any]:
        out_phases: dict[str, Any] = {}
        for name, p in self.phases.items():
            pd: dict[str, Any] = {
                "poll_interval": p.poll_interval,
                "presentation": p.presentation,
                "status_note": p.status_note,
                "lighting": {
                    "brightness": p.lighting.brightness,
                    "warmth": p.lighting.warmth,
                },
                "realtime": p.realtime,
                "suspend": p.suspend,
            }
            if p.view:
                pd["view"] = p.view
            if p.views:
                pd["views"] = list(p.views)
            if p.interaction_view:
                pd["interaction_view"] = p.interaction_view
            out_phases[name] = pd

        return {
            "version": CONFIG_VERSION,
            "default_phase": self.default_phase,
            "phases": out_phases,
            "windows": [_window_to_dict(w) for w in self.windows],
            "interaction": {
                "session_timeout": self.interaction.session_timeout,
                "session_lighting": {
                    "brightness": self.interaction.session_lighting.brightness,
                    "warmth": self.interaction.session_lighting.warmth,
                },
                "fast_poll_hold": self.interaction.fast_poll_hold,
                "hold": self.interaction.hold,
            },
        }


@dataclass(frozen=True)
class ResolvedState:
    phase: str
    poll_interval: int
    presentation: str
    status_note: str
    lighting: Lighting
    realtime: bool
    suspend: bool
    view: str | None
    until: datetime | None
    views: tuple[str, ...] = DEFAULT_BUTTON_VIEWS
    interaction_view: str | None = None


def _fmt_minutes(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _window_to_dict(w: Window) -> dict[str, Any]:
    out: dict[str, Any] = {
        "phase": w.phase,
        "start": _fmt_minutes(w.start),
        "end": _fmt_minutes(w.end),
        "days": [DAY_NAMES[d] for d in sorted(w.days)],
    }
    if w.view:
        out["view"] = w.view
    if w.views:
        out["views"] = list(w.views)
    if w.interaction_view:
        out["interaction_view"] = w.interaction_view
    return out


WEEKDAYS = frozenset(range(5))
ALL_DAYS = frozenset(range(7))


def _default_phases() -> dict[str, PhaseConfig]:
    return {
        "peak": PhaseConfig(
            name="peak",
            poll_interval=60,
            presentation="interactive",
            lighting=Lighting(8, 12),
            realtime=True,
            suspend=False,
            views=DEFAULT_BUTTON_VIEWS,
        ),
        "offpeak": PhaseConfig(
            name="offpeak",
            poll_interval=600,
            presentation="idle",
            status_note="PRESS POWER BUTTON TO INTERACT",
            realtime=True,
            suspend=True,
            views=DEFAULT_BUTTON_VIEWS,
        ),
        "overnight": PhaseConfig(
            name="overnight",
            poll_interval=3600,
            presentation="dormant",
            status_note="SLEEPING — back at {until} · press power to interact",
            realtime=False,
            suspend=True,
            view="weather",
            views=DEFAULT_BUTTON_VIEWS,
            interaction_view="transit_bus",
        ),
    }


def _default_windows() -> tuple[Window, ...]:
    return (
        Window(
            "peak",
            450,
            570,
            WEEKDAYS,
            view="micromobility",
            views=("micromobility", "transit_bus", "transit_rail", "weather"),
        ),  # 07:30-09:30
        Window(
            "peak",
            990,
            1140,
            WEEKDAYS,
            view="transit_bus",
            views=("transit_bus", "transit_rail", "micromobility", "weather"),
        ),  # 16:30-19:00
        Window("overnight", 1320, 360, ALL_DAYS, view="weather"),  # 22:00-06:00
    )


def default_config() -> ScheduleConfig:
    return ScheduleConfig(
        phases=_default_phases(),
        windows=_default_windows(),
        default_phase="offpeak",
    )


def _check_keys(obj: Mapping[str, Any], allowed: tuple[str, ...], where: str) -> None:
    unknown = sorted(set(obj) - set(allowed))
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(unknown)}")


def _as_dict(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: expected an object")
    return value


def _as_int(value: Any, lo: int, hi: int, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where}: expected an integer")
    if not lo <= value <= hi:
        raise ConfigError(f"{where}: {value} is outside {lo}..{hi}")
    return value


def _as_bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: expected true or false")
    return value


def _as_choice(value: Any, choices: tuple[str, ...], where: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ConfigError(f"{where}: expected one of {', '.join(choices)}")
    return value


def _as_note(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{where}: expected a string")
    if len(value) > MAX_NOTE_LEN or any(ord(c) < 32 for c in value):
        raise ConfigError(
            f"{where}: must be at most {MAX_NOTE_LEN} printable characters"
        )
    return value


def _parse_time(value: Any, where: str) -> int:
    if not isinstance(value, str):
        raise ConfigError(f'{where}: expected "HH:MM"')
    m = _TIME_RE.match(value)
    if not m:
        raise ConfigError(f'{where}: expected "HH:MM" (00:00-24:00)')
    minutes = int(m.group(1)) * 60 + int(m.group(2))
    if minutes > 1440:
        raise ConfigError(f"{where}: {value} is past 24:00")
    return minutes


def _parse_lighting(value: Any, base: Lighting, where: str) -> Lighting:
    obj = _as_dict(value, where)
    _check_keys(obj, ("brightness", "warmth"), where)
    return Lighting(
        brightness=_as_int(
            obj.get("brightness", base.brightness), 0, LIGHT_MAX, f"{where}.brightness"
        ),
        warmth=_as_int(obj.get("warmth", base.warmth), 0, LIGHT_MAX, f"{where}.warmth"),
    )


def _known_views() -> set[str]:
    views = set(BUILTIN_VIEWS)
    try:
        from dashboards import REGISTRY

        views.update(REGISTRY.list_ids())
    except Exception:
        pass
    return views


def _as_view_name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _VIEW_NAME_RE.match(value):
        raise ConfigError(f"{where}: view name must match [a-z0-9][a-z0-9_-]{{0,31}}")
    if value not in _known_views():
        raise ConfigError(f"{where}: unknown view {value!r}")
    return value


def _as_view_list(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{where}: expected a non-empty list of view names")
    if len(value) > MAX_BUTTON_VIEWS:
        raise ConfigError(
            f"{where}: at most {MAX_BUTTON_VIEWS} button views are allowed"
        )
    return tuple(_as_view_name(v, f"{where}[{i}]") for i, v in enumerate(value))


_PHASE_KEYS = (
    "poll_interval",
    "presentation",
    "status_note",
    "lighting",
    "realtime",
    "suspend",
    "view",
    "views",
    "interaction_view",
)


def _parse_phase(name: str, value: Any, base: PhaseConfig | None) -> PhaseConfig:
    where = f"phases.{name}"
    if not _PHASE_NAME_RE.match(name):
        raise ConfigError(f"{where}: phase names must match [a-z][a-z0-9_-]{{0,23}}")
    obj = _as_dict(value, where)
    _check_keys(obj, _PHASE_KEYS, where)
    p = base if base is not None else PhaseConfig(name=name)

    view = _as_view_name(obj["view"], f"{where}.view") if "view" in obj else p.view
    views = _as_view_list(obj["views"], f"{where}.views") if "views" in obj else p.views
    if "views" in obj and "view" not in obj and views:
        view = views[0]
    inter_view = (
        _as_view_name(obj["interaction_view"], f"{where}.interaction_view")
        if "interaction_view" in obj
        else p.interaction_view
    )
    return PhaseConfig(
        name=name,
        poll_interval=_as_int(
            obj.get("poll_interval", p.poll_interval),
            MIN_POLL_INTERVAL,
            MAX_POLL_INTERVAL,
            f"{where}.poll_interval",
        ),
        presentation=_as_choice(
            obj.get("presentation", p.presentation),
            PRESENTATIONS,
            f"{where}.presentation",
        ),
        status_note=_as_note(
            obj.get("status_note", p.status_note), f"{where}.status_note"
        ),
        lighting=(
            _parse_lighting(obj["lighting"], p.lighting, f"{where}.lighting")
            if "lighting" in obj
            else p.lighting
        ),
        realtime=_as_bool(obj.get("realtime", p.realtime), f"{where}.realtime"),
        suspend=_as_bool(obj.get("suspend", p.suspend), f"{where}.suspend"),
        view=view,
        views=views,
        interaction_view=inter_view,
    )


def _parse_days(value: Any, where: str) -> frozenset[int]:
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{where}: expected a non-empty list of day names")
    return frozenset(
        DAY_NAMES.index(_as_choice(d, DAY_NAMES, f"{where}[{i}]"))
        for i, d in enumerate(value)
    )


def _parse_window(index: int, value: Any) -> Window:
    where = f"windows[{index}]"
    obj = _as_dict(value, where)
    _check_keys(
        obj,
        ("phase", "start", "end", "days", "view", "views", "interaction_view"),
        where,
    )
    for key in ("phase", "start", "end"):
        if key not in obj:
            raise ConfigError(f"{where}: missing required key {key}")
    if not isinstance(obj["phase"], str):
        raise ConfigError(f"{where}.phase: expected a phase name")
    start = _parse_time(obj["start"], f"{where}.start")
    end = _parse_time(obj["end"], f"{where}.end")
    if start == end or start == 1440:
        raise ConfigError(f"{where}: start and end must differ (and start < 24:00)")
    if end == 0:
        end = 1440
    days = _parse_days(obj["days"], f"{where}.days") if "days" in obj else ALL_DAYS
    view = _as_view_name(obj["view"], f"{where}.view") if "view" in obj else None
    views = _as_view_list(obj["views"], f"{where}.views") if "views" in obj else ()
    if "views" in obj and "view" not in obj and views:
        view = views[0]
    inter_view = (
        _as_view_name(obj["interaction_view"], f"{where}.interaction_view")
        if "interaction_view" in obj
        else None
    )
    return Window(obj["phase"], start, end, days, view, views, inter_view)


def _parse_interaction(value: Any, base: InteractionConfig) -> InteractionConfig:
    where = "interaction"
    obj = _as_dict(value, where)
    _check_keys(
        obj, ("session_timeout", "session_lighting", "fast_poll_hold", "hold"), where
    )
    return InteractionConfig(
        session_timeout=_as_int(
            obj.get("session_timeout", base.session_timeout),
            *SESSION_TIMEOUT_RANGE,
            f"{where}.session_timeout",
        ),
        session_lighting=(
            _parse_lighting(
                obj["session_lighting"],
                base.session_lighting,
                f"{where}.session_lighting",
            )
            if "session_lighting" in obj
            else base.session_lighting
        ),
        fast_poll_hold=_as_int(
            obj.get("fast_poll_hold", base.fast_poll_hold),
            *FAST_POLL_HOLD_RANGE,
            f"{where}.fast_poll_hold",
        ),
        hold=_as_int(obj.get("hold", base.hold), *HOLD_RANGE, f"{where}.hold"),
    )


def parse_config(data: Any, base: ScheduleConfig | None = None) -> ScheduleConfig:
    """Validates a v2 schedule document. Explicit 'phases' replaces phases cleanly."""
    base = base or default_config()
    obj = _as_dict(data, "config")
    _check_keys(
        obj, ("version", "default_phase", "phases", "windows", "interaction"), "config"
    )
    version = obj.get("version", CONFIG_VERSION)
    if version != CONFIG_VERSION or isinstance(version, bool):
        raise ConfigError(f"config.version: only version {CONFIG_VERSION} is supported")

    if "phases" in obj:
        raw_phases = _as_dict(obj["phases"], "phases")
        if not raw_phases:
            raise ConfigError("phases: must define at least one phase")
        phases: dict[str, PhaseConfig] = {
            name: _parse_phase(name, spec, base.phases.get(name))
            for name, spec in raw_phases.items()
        }
    else:
        phases = dict(base.phases)
    if len(phases) > MAX_PHASES:
        raise ConfigError(f"phases: at most {MAX_PHASES} phases are allowed")

    windows = base.windows
    if "windows" in obj:
        raw_w = obj["windows"]
        if not isinstance(raw_w, list):
            raise ConfigError("windows: expected a list")
        if len(raw_w) > MAX_WINDOWS:
            raise ConfigError(f"windows: at most {MAX_WINDOWS} windows are allowed")
        windows = tuple(_parse_window(i, w) for i, w in enumerate(raw_w))

    default_phase = obj.get("default_phase", base.default_phase)
    if not isinstance(default_phase, str) or default_phase not in phases:
        raise ConfigError("default_phase: must name a defined phase")
    for i, w in enumerate(windows):
        if w.phase not in phases:
            raise ConfigError(f"windows[{i}].phase: undefined phase {w.phase!r}")

    interaction = (
        _parse_interaction(obj["interaction"], base.interaction)
        if "interaction" in obj
        else base.interaction
    )
    cfg = replace(
        base,
        phases=phases,
        windows=windows,
        default_phase=default_phase,
        interaction=interaction,
    )
    # Validate policy header fits within MAX_POLICY_LEN for every defined phase/window
    for pname, p in cfg.phases.items():
        sample = ResolvedState(
            phase=pname,
            poll_interval=p.poll_interval,
            presentation=p.presentation,
            status_note=p.status_note,
            lighting=p.lighting,
            realtime=p.realtime,
            suspend=p.suspend,
            view=p.view,
            until=datetime(2099, 1, 1, 0, 0),
            views=p.views,
        )
        if len(format_policy_header(sample, cfg)) > MAX_POLICY_LEN:
            raise ConfigError(
                f"phases.{pname}: serialized policy header exceeds {MAX_POLICY_LEN} bytes"
            )
    return cfg


_TRUTHY = ("1", "true", "yes", "on")


def apply_env_overrides(
    cfg: ScheduleConfig, env: Mapping[str, str]
) -> tuple[ScheduleConfig, list[str]]:
    warnings: list[str] = []
    force_phase = str(env.get("FORCE_PHASE", "") or "").strip()
    if force_phase and force_phase not in cfg.phases:
        warnings.append(f"ignoring FORCE_PHASE={force_phase!r}: undefined phase")
        force_phase = ""
    force_fast_poll = (
        str(env.get("FORCE_FAST_POLL", "") or "").strip().lower() in _TRUTHY
    )
    return (
        replace(cfg, force_phase=force_phase, force_fast_poll=force_fast_poll),
        warnings,
    )


def _match(cfg: ScheduleConfig, dt: datetime) -> tuple[str, Window | None]:
    if cfg.force_phase and cfg.force_phase in cfg.phases:
        return cfg.force_phase, None
    for w in cfg.windows:
        if w.matches(dt):
            return w.phase, w
    return cfg.default_phase, None


def _candidate_times(cfg: ScheduleConfig, dt: datetime) -> list[datetime]:
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    offsets = {0}
    for w in cfg.windows:
        offsets.add(w.start)
        offsets.add(w.end)
    out = set()
    for day in range(TRANSITION_HORIZON_DAYS + 1):
        base = midnight + timedelta(days=day)
        for minutes in offsets:
            t = base + timedelta(minutes=minutes)
            if t > dt:
                out.add(t)
    return sorted(out)


def next_transition(cfg: ScheduleConfig, dt: datetime) -> datetime | None:
    if cfg.force_phase:
        return None
    current, _ = _match(cfg, dt)
    for t in _candidate_times(cfg, dt):
        if _match(cfg, t)[0] != current:
            return t
    return None


def format_clock(dt: datetime | None) -> str:
    if dt is None:
        return "later"
    hour12 = dt.hour % 12 or 12
    suffix = "AM" if dt.hour < 12 else "PM"
    return f"{hour12}:{dt.minute:02d} {suffix}"


def render_note(template: str, until: datetime | None) -> str:
    return template.replace("{until}", format_clock(until))


def resolve(
    cfg: ScheduleConfig,
    dt: datetime | None = None,
    interactive: bool = False,
) -> ResolvedState:
    dt = dt or site_now()
    name, matched_window = _match(cfg, dt)
    phase = cfg.phases[name]
    until = next_transition(cfg, dt)
    presentation = "interactive" if interactive else phase.presentation
    poll_interval = phase.poll_interval
    if cfg.force_fast_poll:
        presentation = "interactive"
        poll_interval = 60

    win_view = matched_window.view if matched_window else None
    resolved_views = (
        matched_window.views if matched_window and matched_window.views else phase.views
    ) or DEFAULT_BUTTON_VIEWS
    resolved_inter = (
        matched_window.interaction_view if matched_window else None
    ) or phase.interaction_view
    effective_view = win_view or phase.view
    if (interactive or presentation == "interactive") and resolved_inter:
        effective_view = resolved_inter

    note = (
        "" if presentation == "interactive" else render_note(phase.status_note, until)
    )
    return ResolvedState(
        phase=name,
        poll_interval=poll_interval,
        presentation=presentation,
        status_note=note,
        lighting=phase.lighting,
        realtime=True
        if (interactive or presentation == "interactive" or cfg.force_fast_poll)
        else phase.realtime,
        suspend=phase.suspend and presentation != "interactive",
        view=effective_view,
        until=until,
        views=resolved_views,
        interaction_view=resolved_inter,
    )


def phase_note(cfg: ScheduleConfig, presentation: str, dt: datetime) -> str:
    if presentation == "interactive":
        return ""
    name, _ = _match(cfg, dt)
    if cfg.phases[name].presentation == presentation:
        return render_note(cfg.phases[name].status_note, next_transition(cfg, dt))
    target = next(
        (p for p in cfg.phases.values() if p.presentation == presentation), None
    )
    if target is None:
        return ""
    for t in _candidate_times(cfg, dt):
        if _match(cfg, t)[0] == target.name:
            return render_note(target.status_note, next_transition(cfg, t))
    return render_note(target.status_note, None)


def upcoming_transitions(
    cfg: ScheduleConfig, dt: datetime, horizon: timedelta
) -> list[tuple[datetime, str]]:
    out: list[tuple[datetime, str]] = []
    current, _ = _match(cfg, dt)
    end = dt + horizon
    for t in _candidate_times(cfg, dt):
        if t > end:
            break
        name, _ = _match(cfg, t)
        if name != current:
            out.append((t, name))
            current = name
    return out


def format_policy_header(state: ResolvedState, cfg: ScheduleConfig) -> str:
    ia = cfg.interaction
    parts = [f"v={POLICY_VERSION}", f"phase={state.phase}"]
    if state.until is not None:
        parts.append(f"until={int(state.until.timestamp())}")
    parts.extend(
        [
            f"suspend={1 if state.suspend else 0}",
            f"session={ia.session_timeout}",
            f"fast={ia.fast_poll_hold}",
            f"hold={ia.hold}",
            f"sl={ia.session_lighting.brightness},{ia.session_lighting.warmth}",
        ]
    )
    views = state.views[:MAX_BUTTON_VIEWS] if state.views else DEFAULT_BUTTON_VIEWS
    parts.append(f"views={','.join(views)}")
    return ";".join(parts)


def load_config(
    path: str | None, env: Mapping[str, str]
) -> tuple[ScheduleConfig, list[str]]:
    cfg = default_config()
    if path and os.path.exists(path):
        try:
            with open(path, "rb") as f:
                raw = f.read(MAX_CONFIG_BYTES + 1)
        except OSError as e:
            raise ConfigError(f"cannot read {path}: {e}") from e
        if len(raw) > MAX_CONFIG_BYTES:
            raise ConfigError(f"{path} is larger than {MAX_CONFIG_BYTES} bytes")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise ConfigError(f"{path} is not valid JSON: {e}") from e
        cfg = parse_config(data, cfg)
    return apply_env_overrides(cfg, env)


class ConfigStore:
    """Thread-safe hot-reloading schedule config store."""

    def __init__(
        self,
        path: str | None = None,
        env: Mapping[str, str] | None = None,
        log: Any = print,
    ) -> None:
        self.env: Mapping[str, str] = dict(os.environ if env is None else env)
        if path is None:
            path = (
                str(self.env.get("SCHEDULE_CONFIG", "") or "").strip()
                or resolve_schedule_config_path()
            )
        self.path = path
        self._log = log
        self._lock = threading.RLock()
        self._stamp: Any = object()
        self._config, _ = apply_env_overrides(default_config(), self.env)
        self.source = "built-in defaults"
        self.error = ""
        self._override_phase: str | None = None
        self._override_fast_poll: bool | None = None
        self.get()

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            st = os.stat(self.path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _apply_runtime_overrides(self, cfg: ScheduleConfig) -> ScheduleConfig:
        phase = cfg.force_phase
        if self._override_phase is not None:
            if self._override_phase and self._override_phase not in cfg.phases:
                self._log(
                    f"[Schedule] clearing stale phase override {self._override_phase!r}"
                )
                self._override_phase = None
                phase = ""
            else:
                phase = self._override_phase
        if phase and phase not in cfg.phases:
            phase = ""
        fast_poll = (
            self._override_fast_poll
            if self._override_fast_poll is not None
            else cfg.force_fast_poll
        )
        if phase != cfg.force_phase or fast_poll != cfg.force_fast_poll:
            return replace(cfg, force_phase=phase, force_fast_poll=fast_poll)
        return cfg

    def get(self) -> ScheduleConfig:
        stamp = self._file_stamp()
        with self._lock:
            if stamp == self._stamp:
                return self._apply_runtime_overrides(self._config)
            self._stamp = stamp
            try:
                cfg, warnings = load_config(self.path, self.env)
            except ConfigError as e:
                self.error = str(e)
                self._log(
                    f"[Schedule] rejected {self.path}: {e}; keeping {self.source}."
                )
                return self._apply_runtime_overrides(self._config)
            self._config = cfg
            self.error = ""
            self.source = self.path if stamp is not None else "built-in defaults"
            for w in warnings:
                self._log(f"[Schedule] warning: {w}")
            return self._apply_runtime_overrides(self._config)

    def set_override(
        self,
        force_phase: str | None = None,
        force_fast_poll: bool | None = None,
    ) -> ScheduleConfig:
        with self._lock:
            cfg = self.get()
            if force_phase is not None:
                if not isinstance(force_phase, str):
                    raise ConfigError("force_phase: expected a string")
                clean = force_phase.strip().lower()
                if clean in ("auto", "none", "clear", ""):
                    clean = ""
                elif clean not in cfg.phases:
                    raise ConfigError(f"unknown phase {clean!r}")
                self._override_phase = clean
            if force_fast_poll is not None:
                self._override_fast_poll = bool(force_fast_poll)
            return self._apply_runtime_overrides(self._config)

    def clear_override(self) -> ScheduleConfig:
        with self._lock:
            self._override_phase = ""
            self._override_fast_poll = False
            self._config = replace(self._config, force_phase="", force_fast_poll=False)
            return self._config

    def save_config(
        self, data: dict[str, Any], target_path: str | None = None
    ) -> tuple[ScheduleConfig, list[str]]:
        with self._lock:
            new_cfg = parse_config(data)
            raw = json.dumps(new_cfg.to_dict(), indent=2).encode("utf-8") + b"\n"
            target = target_path or self.path
            written = target

            def _atomic(dest: str) -> None:
                os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
                tmp = f"{dest}.tmp.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}"
                try:
                    with open(tmp, "wb") as f:
                        f.write(raw)
                        f.flush()
                        try:
                            os.fsync(f.fileno())
                        except OSError:
                            pass
                    os.replace(tmp, dest)
                finally:
                    if os.path.exists(tmp):
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass

            try:
                _atomic(target)
            except OSError as err:
                fallback = os.path.join(resolve_cache_dir(), "schedule.json")
                if os.path.abspath(fallback) == os.path.abspath(target):
                    raise ConfigError(
                        f"failed to write schedule to {target}: {err}"
                    ) from err
                try:
                    _atomic(fallback)
                    written = fallback
                except OSError as ferr:
                    raise ConfigError(
                        f"failed to write schedule to {target} ({err}) and {fallback} ({ferr})"
                    ) from ferr

            self.path = written
            self.source = written
            self.error = ""
            self._stamp = self._file_stamp()
            cfg, warnings = apply_env_overrides(new_cfg, self.env)
            self._config = cfg
            return self._apply_runtime_overrides(cfg), warnings

    def reset_to_default(self) -> tuple[ScheduleConfig, list[str]]:
        self.clear_override()
        return self.save_config(default_config().to_dict())

    def resolve(
        self, dt: datetime | None = None, interactive: bool = False
    ) -> ResolvedState:
        return resolve(self.get(), dt, interactive=interactive)


STORE = ConfigStore()


def get_schedule_state(
    dt: datetime | None = None, interactive: bool = False
) -> ResolvedState:
    return STORE.resolve(dt, interactive=interactive)


def get_policy_header(
    state: ResolvedState | None = None, dt: datetime | None = None
) -> str:
    cfg = STORE.get()
    st = state if state is not None else resolve(cfg, dt)
    return format_policy_header(st, cfg)


def get_schedule_report(dt: datetime | None = None) -> dict[str, Any]:
    now = dt or site_now()
    cfg = STORE.get()
    st = resolve(cfg, now)
    upcoming = upcoming_transitions(cfg, now, timedelta(hours=24))
    return {
        "source": STORE.source,
        "error": STORE.error,
        "now": now.isoformat(timespec="seconds"),
        "overrides": {
            "force_phase": cfg.force_phase,
            "force_fast_poll": cfg.force_fast_poll,
        },
        "current": {
            "phase": st.phase,
            "poll_interval": st.poll_interval,
            "presentation": st.presentation,
            "status_note": st.status_note,
            "lighting": {
                "brightness": st.lighting.brightness,
                "warmth": st.lighting.warmth,
            },
            "realtime": st.realtime,
            "suspend": st.suspend,
            "view": st.view,
            "views": list(st.views),
            "until": st.until.isoformat(timespec="seconds") if st.until else None,
        },
        "policy_header": format_policy_header(st, cfg),
        "upcoming": [
            {"at": t.isoformat(timespec="seconds"), "phase": ph} for t, ph in upcoming
        ],
        "config": cfg.to_dict(),
    }
