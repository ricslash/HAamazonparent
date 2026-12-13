"""Bonus-time bookkeeping for Amazon Parent Dashboard.

Amazon only reports how many bonus minutes a child has been allotted today, so
the integration tracks the rest locally: minutes granted today and an
estimated expiry for the current bonus window.

This module has no Home Assistant imports so it can be unit tested on its own
(see tests/test_bonus.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

# get-bonus-time is polled every this many update cycles while no bonus is
# active (every cycle while one is), to keep request volume down.
BONUS_POLL_EVERY_N_CYCLES = 10


@dataclass
class BonusState:
    """Per-child bonus counters for today."""

    allotted: dict[str, int] = field(default_factory=dict)
    given_today: dict[str, int] = field(default_factory=dict)
    expires_at: dict[str, datetime | None] = field(default_factory=dict)
    tracking_date: str | None = None

    def roll_over(self, today_str: str) -> None:
        """Clear today's counters when the local date changes.

        Clears in place: the coordinator exposes these dicts to sensors.
        """
        if self.tracking_date is not None and self.tracking_date != today_str:
            self.allotted.clear()
            self.given_today.clear()
            self.expires_at.clear()
        self.tracking_date = today_str

    def is_active(self, child_id: str, now: datetime) -> bool:
        """Return True while the estimated bonus window is still open."""
        exp = self.expires_at.get(child_id)
        return exp is not None and exp > now

    def should_poll(self, child_id: str, cycle: int, now: datetime) -> bool:
        """Return True if get-bonus-time should be fetched for this child now."""
        return (
            child_id not in self.allotted
            or self.is_active(child_id, now)
            or cycle % BONUS_POLL_EVERY_N_CYCLES == 0
        )

    def remaining_minutes(self, child_id: str, now: datetime) -> float:
        """Return estimated minutes left on the current bonus window."""
        exp = self.expires_at.get(child_id)
        if exp is None or exp <= now:
            return 0.0
        return round((exp - now).total_seconds() / 60, 1)

    def _drop_unused(self, child_id: str, now: datetime) -> None:
        """Subtract unused minutes of an active window and close it."""
        exp = self.expires_at.get(child_id)
        if exp is not None and exp > now:
            unused = round((exp - now).total_seconds() / 60)
            have = self.given_today.get(child_id, 0)
            self.given_today[child_id] = max(0, have - unused)
        self.expires_at[child_id] = None

    def _extend(self, child_id: str, minutes: int, now: datetime) -> None:
        """Add minutes to today's total and extend (or open) the window."""
        self.given_today[child_id] = self.given_today.get(child_id, 0) + minutes
        exp = self.expires_at.get(child_id)
        base = exp if (exp is not None and exp > now) else now
        self.expires_at[child_id] = base + timedelta(minutes=minutes)

    def reconcile(self, child_id: str, allotted: int, now: datetime) -> None:
        """Sync local counters with Amazon's allotted value from a poll.

        - allotted 0: bonus was cleared (here or in the Amazon app); unused
          minutes of an open window come off today's total.
        - allotted grew: someone granted more (e.g. in the Amazon app).
        - first poll after a restart: seed today's total from Amazon unless a
          restored value is already there.
        """
        prev = self.allotted.get(child_id)
        self.allotted[child_id] = allotted

        if allotted <= 0:
            if self.expires_at.get(child_id) is not None:
                self._drop_unused(child_id, now)
            return

        if prev is not None and allotted > prev:
            self._extend(child_id, allotted - prev, now)
        elif self.given_today.get(child_id, 0) == 0:
            self.given_today[child_id] = allotted

    def record_grant(self, child_id: str, minutes: int, now: datetime) -> None:
        """Record a grant this integration just made via set-bonus-time."""
        if self.tracking_date is None:
            self.tracking_date = now.strftime("%Y-%m-%d")
        self._extend(child_id, minutes, now)
        # Expect Amazon's allotted value to grow by the same amount, so the
        # next poll doesn't count this grant again.
        self.allotted[child_id] = self.allotted.get(child_id, 0) + minutes

    def record_clear(self, child_id: str, now: datetime) -> None:
        """Record a clear this integration just made via delete-bonus-time."""
        self._drop_unused(child_id, now)
        self.allotted[child_id] = 0
