"""Unit tests for Amazon Parent Dashboard schedule-building helpers.

Run with: python -m unittest discover -s tests
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import unittest

PKG = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "amazonparent"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"amazonparent_{name}", PKG / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


models = _load("models")
schedule = _load("schedule")

NOW_MS = 1797547612000


def _sample_schedule():
    days = []
    for name in schedule.VALID_DAYS:
        days.append(
            models.DaySchedule(
                type="DayOfWeek",
                name=name,
                enabled=True,
                curfew_config_list=[
                    models.CurfewConfig(start="09:00", end="19:00", enabled=True, type=None)
                ],
                time_limits=models.TimeLimits(
                    content_time_limits_enabled=True,
                    content_time_limits={"ALL": 60},
                ),
                goals_config=models.GoalsConfig(
                    content_goals={"category_BOOK": 15} if name == "Monday" else {},
                    learn_first_enabled=(name == "Monday"),
                ),
                time=1000,
            )
        )
    return models.ChildSchedule(child_directed_id="amzn1.account.child", period_configurations=days)


def _by_name(configs):
    return {cfg["name"]: cfg for cfg in configs}


class ScheduleBuilderTest(unittest.TestCase):
    def test_updates_all_days_when_days_omitted(self) -> None:
        result = _by_name(
            schedule.build_period_configurations(
                _sample_schedule(),
                NOW_MS,
                minutes=360,
                start_time="09:00:00",
                end_time="23:00:00",
            )
        )
        self.assertEqual(len(result), 7)
        for name, cfg in result.items():
            self.assertEqual(cfg["timeLimits"]["contentTimeLimits"], {"ALL": 360})
            self.assertTrue(cfg["timeLimits"]["contentTimeLimitsEnabled"])
            self.assertTrue(cfg["enabled"])
            self.assertEqual(
                cfg["curfewConfigList"],
                [{"start": "09:00", "end": "23:00", "type": None, "enabled": True}],
            )
            self.assertEqual(cfg["time"], NOW_MS)
        # Existing goals preserved
        self.assertEqual(result["Monday"]["goalsConfig"], {"contentGoals": {"category_BOOK": 15}, "learnFirstEnabled": True})

    def test_updates_only_selected_days(self) -> None:
        result = _by_name(
            schedule.build_period_configurations(
                _sample_schedule(),
                NOW_MS,
                days=["friday", "SATURDAY"],
                minutes=180,
                start_time="09:00",
                end_time="23:00",
            )
        )
        self.assertEqual(result["Friday"]["timeLimits"]["contentTimeLimits"], {"ALL": 180})
        self.assertEqual(result["Friday"]["curfewConfigList"][0]["end"], "23:00")
        self.assertEqual(result["Saturday"]["timeLimits"]["contentTimeLimits"], {"ALL": 180})
        self.assertEqual(result["Monday"]["timeLimits"]["contentTimeLimits"], {"ALL": 60})
        self.assertEqual(result["Monday"]["curfewConfigList"][0]["end"], "19:00")

    def test_updates_hours_without_changing_minutes(self) -> None:
        result = _by_name(
            schedule.build_period_configurations(
                _sample_schedule(),
                NOW_MS,
                days="sunday",
                start_time="10:00",
                end_time="20:00",
            )
        )
        self.assertEqual(result["Sunday"]["timeLimits"]["contentTimeLimits"], {"ALL": 60})
        self.assertEqual(result["Sunday"]["curfewConfigList"][0]["start"], "10:00")
        self.assertEqual(result["Sunday"]["curfewConfigList"][0]["end"], "20:00")

    def test_toggle_curfew_only(self) -> None:
        result = _by_name(
            schedule.build_period_configurations(
                _sample_schedule(),
                NOW_MS,
                days=["monday"],
                curfew_enabled=False,
            )
        )
        self.assertFalse(result["Monday"]["curfewConfigList"][0]["enabled"])
        self.assertEqual(result["Monday"]["curfewConfigList"][0]["start"], "09:00")
        self.assertTrue(result["Tuesday"]["curfewConfigList"][0]["enabled"])

    def test_rejects_invalid_inputs(self) -> None:
        base = _sample_schedule()
        with self.assertRaises(ValueError):
            schedule.build_period_configurations(base, NOW_MS)
        with self.assertRaises(ValueError):
            schedule.build_period_configurations(base, NOW_MS, start_time="09:00")
        with self.assertRaises(ValueError):
            schedule.build_period_configurations(base, NOW_MS, end_time="19:00")
        with self.assertRaises(ValueError):
            schedule.build_period_configurations(base, NOW_MS, start_time="19:00", end_time="09:00")
        with self.assertRaises(ValueError):
            schedule.build_period_configurations(base, NOW_MS, start_time="09:00:30", end_time="19:00:00")
        with self.assertRaises(ValueError):
            schedule.build_period_configurations(base, NOW_MS, days=["funday"], minutes=60)
        with self.assertRaises(ValueError):
            schedule.build_period_configurations(base, NOW_MS, days=[], minutes=60)
        with self.assertRaises(ValueError):
            schedule.build_period_configurations(base, NOW_MS, minutes=1441)
        with self.assertRaises(ValueError):
            schedule.build_period_configurations(base, NOW_MS, minutes=True)


if __name__ == "__main__":
    unittest.main()
