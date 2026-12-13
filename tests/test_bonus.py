"""Unit tests for bonus-time bookkeeping and the daily limit fallback.

Run with: python -m unittest discover -s tests

The modules under test have no Home Assistant imports, so they are loaded by
file path (importing the package would pull in Home Assistant).
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone

PKG = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "amazonparent"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"amazonparent_{name}", PKG / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses need the module registered
    spec.loader.exec_module(module)
    return module


bonus = _load("bonus")
models = _load("models")

CHILD = "amzn1.account.child"
T0 = datetime(2026, 12, 13, 15, 0, tzinfo=timezone(timedelta(hours=-7)))


def mins(n: float) -> timedelta:
    return timedelta(minutes=n)


class TotalMinutesTest(unittest.TestCase):
    def limits(self, values: dict) -> models.TimeLimits:
        return models.TimeLimits(content_time_limits_enabled=True, content_time_limits=values)

    def test_all_cap_wins(self):
        tl = self.limits({"ALL": 90, "category_VIDEO": 120})
        self.assertTrue(tl.has_overall_limit)
        self.assertEqual(tl.total_minutes, 90)

    def test_falls_back_to_highest_category(self):
        tl = self.limits({"category_VIDEO": 60, "category_APP": 120})
        self.assertFalse(tl.has_overall_limit)
        self.assertEqual(tl.total_minutes, 120)

    def test_null_all_falls_back(self):
        tl = self.limits({"ALL": None, "category_APP": 45, "category_BOOK": None})
        self.assertFalse(tl.has_overall_limit)
        self.assertEqual(tl.total_minutes, 45)

    def test_zero_all_is_a_real_cap(self):
        tl = self.limits({"ALL": 0, "category_APP": 45})
        self.assertTrue(tl.has_overall_limit)
        self.assertEqual(tl.total_minutes, 0)

    def test_empty(self):
        tl = self.limits({})
        self.assertFalse(tl.has_overall_limit)
        self.assertEqual(tl.total_minutes, 0)


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        self.s = bonus.BonusState()
        self.s.roll_over(T0.strftime("%Y-%m-%d"))

    def test_first_poll_with_nothing_allotted(self):
        self.s.reconcile(CHILD, 0, T0)
        self.assertEqual(self.s.given_today.get(CHILD, 0), 0)
        self.assertEqual(self.s.remaining_minutes(CHILD, T0), 0.0)
        self.assertFalse(self.s.is_active(CHILD, T0))

    def test_grant_then_poll_does_not_double_count(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.record_grant(CHILD, 30, T0)
        self.s.reconcile(CHILD, 30, T0 + mins(1))
        self.assertEqual(self.s.given_today[CHILD], 30)
        self.assertEqual(self.s.expires_at[CHILD], T0 + mins(30))
        self.assertEqual(self.s.remaining_minutes(CHILD, T0 + mins(10)), 20.0)

    def test_second_grant_extends_open_window(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.record_grant(CHILD, 30, T0)
        self.s.record_grant(CHILD, 15, T0 + mins(10))
        self.assertEqual(self.s.given_today[CHILD], 45)
        self.assertEqual(self.s.expires_at[CHILD], T0 + mins(45))
        self.assertEqual(self.s.allotted[CHILD], 45)

    def test_grant_after_window_expired_starts_new_window(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.record_grant(CHILD, 10, T0)
        later = T0 + mins(60)
        self.s.record_grant(CHILD, 20, later)
        self.assertEqual(self.s.expires_at[CHILD], later + mins(20))
        self.assertEqual(self.s.given_today[CHILD], 30)

    def test_external_grant_seen_by_poll(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.reconcile(CHILD, 20, T0 + mins(5))
        self.assertEqual(self.s.given_today[CHILD], 20)
        self.assertEqual(self.s.expires_at[CHILD], T0 + mins(25))
        self.assertTrue(self.s.is_active(CHILD, T0 + mins(6)))

    def test_external_grant_on_top_of_ours(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.record_grant(CHILD, 30, T0)
        self.s.reconcile(CHILD, 40, T0 + mins(5))
        self.assertEqual(self.s.given_today[CHILD], 40)
        self.assertEqual(self.s.expires_at[CHILD], T0 + mins(40))

    def test_unchanged_poll_keeps_window(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.record_grant(CHILD, 30, T0)
        self.s.reconcile(CHILD, 30, T0 + mins(5))
        self.s.reconcile(CHILD, 30, T0 + mins(6))
        self.assertEqual(self.s.given_today[CHILD], 30)
        self.assertEqual(self.s.expires_at[CHILD], T0 + mins(30))

    def test_early_clear_from_amazon_app(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.record_grant(CHILD, 30, T0)
        self.s.reconcile(CHILD, 0, T0 + mins(10))
        self.assertEqual(self.s.given_today[CHILD], 10)
        self.assertIsNone(self.s.expires_at[CHILD])
        self.assertEqual(self.s.remaining_minutes(CHILD, T0 + mins(11)), 0.0)

    def test_early_clear_by_us(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.record_grant(CHILD, 30, T0)
        self.s.record_clear(CHILD, T0 + mins(12))
        self.assertEqual(self.s.given_today[CHILD], 12)
        self.assertEqual(self.s.allotted[CHILD], 0)
        self.assertIsNone(self.s.expires_at[CHILD])
        # The next poll agrees with Amazon and changes nothing.
        self.s.reconcile(CHILD, 0, T0 + mins(13))
        self.assertEqual(self.s.given_today[CHILD], 12)

    def test_clear_after_window_ran_out_keeps_total(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.record_grant(CHILD, 30, T0)
        self.s.record_clear(CHILD, T0 + mins(45))
        self.assertEqual(self.s.given_today[CHILD], 30)

    def test_clear_never_goes_negative(self):
        self.s.given_today[CHILD] = 5
        self.s.allotted[CHILD] = 30
        self.s.expires_at[CHILD] = T0 + mins(30)
        self.s.record_clear(CHILD, T0)
        self.assertEqual(self.s.given_today[CHILD], 0)

    def test_midnight_rollover(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.record_grant(CHILD, 30, T0)
        self.s.roll_over(T0.strftime("%Y-%m-%d"))  # same day: no change
        self.assertEqual(self.s.given_today[CHILD], 30)
        tomorrow = T0 + timedelta(days=1)
        given, exp = self.s.given_today, self.s.expires_at
        self.s.roll_over(tomorrow.strftime("%Y-%m-%d"))
        self.assertEqual(self.s.given_today, {})
        self.assertEqual(self.s.expires_at, {})
        self.assertEqual(self.s.allotted, {})
        self.assertIs(self.s.given_today, given)  # cleared in place for sensors
        self.assertIs(self.s.expires_at, exp)
        # Amazon has reset too; the first poll of the day seeds nothing.
        self.s.reconcile(CHILD, 0, tomorrow)
        self.assertEqual(self.s.given_today.get(CHILD, 0), 0)

    def test_restart_seeds_total_from_amazon(self):
        # Fresh state after a restart, nothing restored.
        s = bonus.BonusState()
        s.roll_over(T0.strftime("%Y-%m-%d"))
        s.reconcile(CHILD, 25, T0)
        self.assertEqual(s.given_today[CHILD], 25)
        self.assertEqual(s.allotted[CHILD], 25)
        self.assertIsNone(s.expires_at.get(CHILD))  # unknown until restored

    def test_restart_keeps_restored_total_and_window(self):
        s = bonus.BonusState()
        s.roll_over(T0.strftime("%Y-%m-%d"))
        # What the sensors restore before the first poll.
        s.given_today[CHILD] = 40
        s.expires_at[CHILD] = T0 + mins(15)
        s.reconcile(CHILD, 25, T0)  # Amazon's allotted after an early clear
        self.assertEqual(s.given_today[CHILD], 40)
        self.assertEqual(s.expires_at[CHILD], T0 + mins(15))
        s.reconcile(CHILD, 35, T0 + mins(1))  # then a new external grant
        self.assertEqual(s.given_today[CHILD], 50)
        self.assertEqual(s.expires_at[CHILD], T0 + mins(25))


class ShouldPollTest(unittest.TestCase):
    def setUp(self):
        self.s = bonus.BonusState()
        self.n = bonus.BONUS_POLL_EVERY_N_CYCLES

    def test_polls_unknown_child(self):
        self.assertTrue(self.s.should_poll(CHILD, 3, T0))

    def test_idle_child_polls_every_n_cycles(self):
        self.s.reconcile(CHILD, 0, T0)
        polled = [c for c in range(3 * self.n) if self.s.should_poll(CHILD, c, T0)]
        self.assertEqual(polled, [0, self.n, 2 * self.n])

    def test_active_bonus_polls_every_cycle(self):
        self.s.reconcile(CHILD, 0, T0)
        self.s.record_grant(CHILD, 30, T0)
        self.assertTrue(all(self.s.should_poll(CHILD, c, T0 + mins(1)) for c in range(1, self.n)))
        # Once the window runs out it drops back to every N cycles.
        self.assertFalse(self.s.should_poll(CHILD, 1, T0 + mins(31)))

    def test_rollover_forces_poll(self):
        self.s.roll_over("2026-12-13")
        self.s.reconcile(CHILD, 0, T0)
        self.s.roll_over("2026-12-14")
        self.assertTrue(self.s.should_poll(CHILD, 1, T0))


if __name__ == "__main__":
    unittest.main()
