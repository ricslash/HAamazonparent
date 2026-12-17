"""Schedule-building helpers for Amazon Parent Dashboard.

Kept free of Home Assistant imports so it can be unit tested on its own
(see tests/test_schedule.py), matching ``bonus.py``.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .models import ChildSchedule

VALID_DAYS: tuple[str, ...] = (
    "Sunday",
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
)
_DAYS_BY_LOWER: dict[str, str] = {day.lower(): day for day in VALID_DAYS}
_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*$")


def normalize_days(days: Sequence[str] | None) -> set[str] | None:
    """Return canonical weekday names, or None when omitted (meaning all days)."""
    if days is None:
        return None
    if isinstance(days, str):
        days = [days]
    if not days:
        raise ValueError("days must contain at least one weekday")
    normalized: set[str] = set()
    for raw in days:
        canonical = _DAYS_BY_LOWER.get(str(raw).strip().lower())
        if canonical is None:
            raise ValueError(
                f"Invalid weekday {raw!r}; expected one of {', '.join(VALID_DAYS)}"
            )
        normalized.add(canonical)
    return normalized


def normalize_hhmm(value: str) -> tuple[str, int]:
    """Validate 'HH:MM' or 'HH:MM:SS' and return ('HH:MM', minutes_since_midnight)."""
    match = _TIME_RE.fullmatch(str(value))
    if not match:
        raise ValueError(f"Invalid time {value!r}; expected 'HH:MM' (e.g. '09:00')")
    hour = int(match.group(1))
    minute = int(match.group(2))
    second = int(match.group(3)) if match.group(3) is not None else 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and second == 0):
        raise ValueError(
            f"Invalid time {value!r}; expected 24-hour 'HH:MM' between 00:00 and 23:59"
        )
    return f"{hour:02d}:{minute:02d}", hour * 60 + minute


def build_period_configurations(
    schedule: ChildSchedule,
    now_ms: int,
    *,
    days: Sequence[str] | None = None,
    minutes: int | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    curfew_enabled: bool | None = None,
    enabled: bool | None = None,
) -> list[dict[str, Any]]:
    """Build the full ``periodConfigurations`` list for ``PUT /set-time-limit-v2``.

    Only days in ``days`` (or every day when ``days`` is None) are modified;
    all other days and unspecified fields (goals, untouched category limits,
    existing curfew type) are preserved.
    """
    if (start_time is None) != (end_time is None):
        raise ValueError("Provide both start_time and end_time together")
    if (
        minutes is None
        and start_time is None
        and curfew_enabled is None
        and enabled is None
    ):
        raise ValueError(
            "Provide at least one of minutes, start_time/end_time, curfew_enabled, or enabled"
        )

    target_days = normalize_days(days)

    parsed_window: tuple[str, str] | None = None
    if start_time is not None and end_time is not None:
        start_hhmm, start_total = normalize_hhmm(start_time)
        end_hhmm, end_total = normalize_hhmm(end_time)
        if end_total <= start_total:
            raise ValueError(
                f"end_time ({end_hhmm}) must be after start_time ({start_hhmm})"
            )
        parsed_window = (start_hhmm, end_hhmm)

    if minutes is not None:
        if isinstance(minutes, bool) or not 0 <= int(minutes) <= 1440:
            raise ValueError("minutes must be between 0 and 1440")
        minutes = int(minutes)

    period_configs: list[dict[str, Any]] = []
    for day in schedule.period_configurations:
        curfews = [
            {
                "start": c.start,
                "end": c.end,
                "type": c.type,
                "enabled": c.enabled,
            }
            for c in day.curfew_config_list
        ]
        day_enabled = day.enabled
        limits_enabled = day.time_limits.content_time_limits_enabled
        limits = dict(day.time_limits.content_time_limits)

        if target_days is None or day.name in target_days:
            if enabled is not None:
                day_enabled = bool(enabled)
                limits_enabled = bool(enabled)
            if minutes is not None:
                limits = {"ALL": minutes}
                if enabled is None:
                    limits_enabled = True
                    day_enabled = True
            if parsed_window is not None:
                existing_type = curfews[0]["type"] if curfews else None
                window_enabled = True if curfew_enabled is None else bool(curfew_enabled)
                curfews = [
                    {
                        "start": parsed_window[0],
                        "end": parsed_window[1],
                        "type": existing_type,
                        "enabled": window_enabled,
                    }
                ]
            elif curfew_enabled is not None:
                for curfew in curfews:
                    curfew["enabled"] = bool(curfew_enabled)

        period_configs.append(
            {
                "type": day.type,
                "name": day.name,
                "enabled": day_enabled,
                "curfewConfigList": curfews,
                "time": now_ms,
                "timeLimits": {
                    "contentTimeLimitsEnabled": limits_enabled,
                    "contentTimeLimits": limits,
                },
                "goalsConfig": {
                    "contentGoals": dict(day.goals_config.content_goals),
                    "learnFirstEnabled": day.goals_config.learn_first_enabled,
                },
                "dreamSleepEnabledDevices": None,
            }
        )

    return period_configs
