"""Pure domain helpers for active/AFK duration, cross-midnight clipping, and live counter snapshots."""

from __future__ import annotations

import time
from datetime import date as date_cls
from datetime import datetime, timedelta, tzinfo
from typing import Any, Iterable, Optional


def _default_tz() -> tzinfo:
    return datetime.now().astimezone().tzinfo or datetime.now().tzinfo  # type: ignore[return-value]


def parse_iso_dt(ts: str | None, fallback_tz: tzinfo | None = None) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp into a timezone-aware datetime."""
    raw = (ts or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        tz = fallback_tz if fallback_tz is not None else _default_tz()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(tz)
    except ValueError:
        return None


def resolve_day_bounds(
    start_date: str,
    end_date: str,
    *,
    tz: tzinfo | None = None,
) -> tuple[datetime, datetime]:
    """Return half-open ``[range_start, range_end)`` local datetimes for ``[start_date, end_date]``."""
    resolved_tz = tz if tz is not None else _default_tz()
    s_str = (start_date or "").strip()[:10]
    e_str = (end_date or "").strip()[:10] or s_str
    s_day = date_cls.fromisoformat(s_str)
    e_day = date_cls.fromisoformat(e_str)
    if e_day < s_day:
        e_day = s_day
    range_start = datetime(s_day.year, s_day.month, s_day.day, 0, 0, 0, tzinfo=resolved_tz)
    next_day = e_day + timedelta(days=1)
    range_end = datetime(next_day.year, next_day.month, next_day.day, 0, 0, 0, tzinfo=resolved_tz)
    return range_start, range_end


def clip_interval_to_range(
    start_dt: datetime,
    end_dt: datetime,
    range_start: datetime,
    range_end: datetime,
) -> float:
    """Return overlap duration in seconds between ``[start_dt, end_dt]`` and ``[range_start, range_end]``."""
    if end_dt <= start_dt or range_end <= range_start:
        return 0.0
    clipped_start = max(start_dt, range_start)
    clipped_end = min(end_dt, range_end)
    if clipped_end <= clipped_start:
        return 0.0
    return (clipped_end - clipped_start).total_seconds()


def compute_event_clipped_duration(
    ev: dict[str, Any],
    range_start: datetime,
    range_end: datetime,
    *,
    fallback_tz: tzinfo | None = None,
) -> float:
    """Compute an event's duration in seconds clipped strictly to ``[range_start, range_end]``."""
    s = parse_iso_dt(str(ev.get("started_at") or ""), fallback_tz=fallback_tz)
    e = parse_iso_dt(str(ev.get("ended_at") or ""), fallback_tz=fallback_tz)
    if s is not None and e is not None:
        return clip_interval_to_range(s, e, range_start, range_end)
    dur = float(ev.get("duration_sec") or 0.0)
    return max(0.0, dur)


def format_duration_compact(seconds: float) -> str:
    """Format duration compactly (e.g. ``1h 20m``, ``5m 10s``, ``0s``)."""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s" if secs else f"{minutes}m"
    return f"{secs}s"


def format_duration_hms(seconds: float) -> str:
    """Format duration to second-level precision (``Xh Ym Zs``)."""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}h {minutes}m {secs}s"


def compute_duration_totals(
    events: Iterable[dict[str, Any]],
    start_date: str,
    end_date: str,
    *,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    """Sum active and AFK durations clipped to ``[start_date, end_date]`` without bridging gaps."""
    resolved_tz = tz if tz is not None else _default_tz()
    range_start, range_end = resolve_day_bounds(start_date, end_date, tz=resolved_tz)

    active_sec = 0.0
    afk_sec = 0.0
    for ev in events:
        dur = compute_event_clipped_duration(ev, range_start, range_end, fallback_tz=resolved_tz)
        if dur <= 0.0:
            continue
        if bool(ev.get("is_afk")):
            afk_sec += dur
        else:
            active_sec += dur

    return {
        "total_active_sec": round(active_sec, 1),
        "total_afk_sec": round(afk_sec, 1),
        "total_active_formatted": format_duration_compact(active_sec),
        "total_afk_formatted": format_duration_compact(afk_sec),
        "total_active_hms": format_duration_hms(active_sec),
        "total_afk_hms": format_duration_hms(afk_sec),
    }


def build_live_duration_snapshot(
    *,
    total_active_sec: float,
    total_afk_sec: float,
    server_ts: float | None = None,
    current_idle_sec: float = 0.0,
    is_paused: bool = False,
    is_locked: bool = False,
    afk_threshold_sec: float = 180.0,
    is_today: bool = True,
    has_active_collectors: bool = True,
) -> dict[str, Any]:
    """Build the standardized ``live_duration`` snapshot consumed by the Dashboard ticking counter."""
    ts = float(server_ts) if server_ts is not None else time.time()
    idle = max(0.0, float(current_idle_sec or 0.0))
    threshold = max(0.0, float(afk_threshold_sec or 0.0))
    locked = bool(is_locked)
    today_flag = bool(is_today)

    if is_paused:
        state = "paused"
    elif not today_flag or not has_active_collectors:
        state = "idle"
    elif locked or (threshold > 0.0 and idle >= threshold):
        state = "afk"
    else:
        state = "active"

    return {
        "state": state,
        "server_ts": ts,
        "total_active_sec": round(max(0.0, float(total_active_sec or 0.0)), 1),
        "total_afk_sec": round(max(0.0, float(total_afk_sec or 0.0)), 1),
        "current_idle_sec": round(idle, 1),
        "is_locked": locked,
        "afk_threshold_sec": threshold,
        "is_today": today_flag,
    }
