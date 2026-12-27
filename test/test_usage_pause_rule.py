"""The usage pause: agent work waits once a usage window reaches the share the user picked.

Spec: ``docs/system-specs/common/error-handling.md``, "Usage pause at a chosen percent".
Pinned here, against the real reading store and the real live config snapshot:

* below, at and above the share; the latest reset when several windows reach it;
* off by default, so a window at 100% alone still holds nothing;
* turning it off, a higher share, the reset passing and another account each end the
  pause at once;
* background passes (``hold_until``) and scheduled agent jobs wait for the reset, while
  command, script and one-shot jobs do not;
* the two config keys: defaults, the loader's clamp, the PATCH route's validation and a
  value that survives a reload.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from _hot_reload_helpers import prime_live, prime_raw_section
from aiohttp.test_utils import TestClient, TestServer
from test_config_patch import _make_app_with_state, _patch, tmp_config  # noqa: F401

from kiro_crew import usage_limit_pause, usage_pause_rule
from kiro_crew.config import KiroCrewConfig, live
from kiro_crew.cron import CronJob, CronSchedule
from kiro_crew.cron_service.model import usage_pause_ends
from kiro_crew.cron_service.schedule import is_due
from kiro_crew.usage_limit_contract import UsageWindowReading

#: A fixed clock, and resets well after it: no test here reads the wall clock for its
#: judgement, and the cron tests' resets stay ahead of the real one as well.
NOW = 1_900_000_000.0
FIVE_HOUR_RESET = 4_102_444_800.0  # 2100-01-01
WEEKLY_RESET = FIVE_HOUR_RESET + 5 * 86400.0


@pytest.fixture(autouse=True)
def _fresh_pause_state():
    usage_limit_pause.reset_state()
    yield
    usage_limit_pause.reset_state()


def _reading(five_hour: float, weekly: float = 40.0) -> None:
    """One usage reading, as the dashboard's publish notes it."""
    usage_limit_pause.note_usage_windows(
        [
            UsageWindowReading("5-hour limit", five_hour, FIVE_HOUR_RESET),
            UsageWindowReading("Weekly limit", weekly, WEEKLY_RESET),
        ]
    )


def _arm(percent: int = 85, *, enabled: bool = True) -> None:
    prime_live("agent", usage_pause_enabled=enabled, usage_pause_percent=percent)


class TestTheShare:
    def test_below_it_nothing_pauses(self) -> None:
        _arm(85)
        _reading(84.0)
        assert usage_pause_rule.paused_until(NOW) is None
        assert usage_limit_pause.hold_in_force(NOW) is False
        assert usage_pause_rule.status(NOW) == {"enabled": True, "percent": 85}

    @pytest.mark.parametrize("used", [85.0, 92.0, 100.0])
    def test_at_or_above_it_work_waits_for_that_windows_reset(self, used: float) -> None:
        _arm(85)
        _reading(used)
        assert usage_pause_rule.paused_until(NOW) == FIVE_HOUR_RESET
        assert usage_limit_pause.hold_until(NOW) == FIVE_HOUR_RESET
        assert usage_pause_rule.status(NOW) == {
            "enabled": True,
            "percent": 85,
            "paused_until": FIVE_HOUR_RESET,
            "window": "5-hour limit",
        }

    def test_with_two_windows_past_it_work_waits_for_the_later_reset(self) -> None:
        _arm(85)
        _reading(90.0, weekly=95.0)
        assert usage_pause_rule.paused_until(NOW) == WEEKLY_RESET
        assert usage_pause_rule.status(NOW)["window"] == "Weekly limit"

    def test_a_window_that_is_not_running_pauses_nothing(self) -> None:
        window = UsageWindowReading("5-hour limit", 0.0, None)
        assert usage_pause_rule.reached([window], 0.0, NOW) is None

    def test_a_reading_with_no_windows_pauses_nothing(self) -> None:
        _arm(1)
        usage_limit_pause.note_usage_windows([])
        assert usage_pause_rule.paused_until(NOW) is None


class TestOffByDefault:
    def test_the_defaults_hold_nothing_even_at_100_percent(self) -> None:
        live.watch().prime(KiroCrewConfig())
        _reading(100.0, weekly=100.0)
        assert usage_pause_rule.armed_percent() is None
        assert usage_limit_pause.hold_in_force(NOW) is False
        assert usage_pause_rule.status(NOW) == {"enabled": False, "percent": 90}

    def test_a_process_with_no_config_watcher_reads_it_as_off(self) -> None:
        live.reset_for_tests()
        _reading(100.0)
        assert usage_pause_rule.armed_percent() is None
        assert usage_pause_rule.paused_until(NOW) is None

    @pytest.mark.parametrize(("stored", "read"), [(0, 1), (150, 100), (True, 90), ("85", 90)])
    def test_an_out_of_range_snapshot_value_is_bounded(self, stored: Any, read: int) -> None:
        prime_raw_section("agent", usage_pause_enabled=True, usage_pause_percent=stored)
        assert usage_pause_rule.armed_percent() == read


class TestThePauseEnds:
    def test_turning_it_off_ends_it_at_once(self) -> None:
        _arm(85)
        _reading(92.0)
        assert usage_limit_pause.hold_in_force(NOW)
        _arm(85, enabled=False)
        assert usage_limit_pause.hold_in_force(NOW) is False
        assert usage_pause_rule.status(NOW) == {"enabled": False, "percent": 85}

    def test_a_higher_share_ends_it_at_once(self) -> None:
        _arm(85)
        _reading(88.0)
        assert usage_pause_rule.paused_until(NOW) == FIVE_HOUR_RESET
        _arm(90)
        assert usage_pause_rule.paused_until(NOW) is None

    def test_the_reset_ends_it_and_work_resumes(self) -> None:
        _arm(85)
        _reading(92.0)
        assert usage_limit_pause.hold_in_force(FIVE_HOUR_RESET - 1)
        assert usage_limit_pause.hold_in_force(FIVE_HOUR_RESET) is False
        # The next reading shows the new window, below the share: nothing pauses.
        _reading(3.0)
        assert usage_pause_rule.paused_until(NOW) is None

    def test_another_account_ends_it(self) -> None:
        _arm(85)
        _reading(92.0)
        usage_limit_pause.forget_account()
        assert usage_pause_rule.paused_until(NOW) is None

    def test_a_spent_limits_later_hold_still_counts(self) -> None:
        _arm(85)
        _reading(92.0)
        usage_limit_pause.note_hold(WEEKLY_RESET)
        assert usage_limit_pause.hold_until(NOW) == WEEKLY_RESET
        _arm(85, enabled=False)
        assert usage_limit_pause.hold_until(NOW) == WEEKLY_RESET

    def test_a_reading_from_the_previous_account_does_not_pause_the_new_one(self) -> None:
        generation = [1]
        usage_limit_pause.set_account_generation_reader(lambda: generation[0])
        _arm(85)
        _reading(92.0)
        assert usage_pause_rule.paused_until(NOW) == FIVE_HOUR_RESET

        generation[0] = 2
        assert usage_limit_pause.reading_windows() == ()
        assert usage_pause_rule.paused_until(NOW) is None


def _job(**kwargs: Any) -> CronJob:
    fields: dict[str, Any] = {
        "id": "j",
        "name": "watcher",
        "message": "m",
        "schedule": CronSchedule(kind="every", every_secs=300),
        "last_run_ts": NOW - 3600,
    }
    fields.update(kwargs)
    return CronJob(**fields)


class TestScheduledJobs:
    def test_boot_check_holds_a_recurring_agent_job_for_at_most_180_seconds(self) -> None:
        job = _job()
        _arm(85)
        usage_limit_pause.begin_initial_read(NOW)

        deadline = NOW + usage_limit_pause.INITIAL_READ_MAX_SECS
        assert usage_pause_ends(job) == deadline
        assert not is_due(job, NOW)
        assert usage_limit_pause.threshold_hold_until(deadline) is None

        usage_limit_pause.finish_initial_read()
        assert usage_pause_ends(job) == 0.0
        assert is_due(job, NOW)

    def test_an_agent_job_waits_for_the_reset(self) -> None:
        job = _job()
        assert is_due(job, NOW)
        _arm(85)
        _reading(92.0)
        assert usage_pause_ends(job) == FIVE_HOUR_RESET
        assert job.failure_backoff_until(NOW) == FIVE_HOUR_RESET
        assert not is_due(job, NOW)
        # It is no failure: the board's failure-backoff note leaves it out.
        assert job.failure_backoff_until(NOW, hold=False) is None

    def test_turning_it_off_lets_the_job_run(self) -> None:
        job = _job()
        _arm(85)
        _reading(92.0)
        assert not is_due(job, NOW)
        _arm(85, enabled=False)
        assert is_due(job, NOW)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"command": "echo hi"},
            {"script": "/tmp/probe.py:run"},  # noqa: S108 - a name, never run
            {"notify_only": True},
            {"delete_after_run": True},
            {"schedule": CronSchedule(kind="at", at_ts=NOW - 60)},
        ],
    )
    def test_command_script_reminder_and_one_shot_jobs_do_not_wait(
        self, kwargs: dict[str, Any]
    ) -> None:
        _arm(85)
        usage_limit_pause.begin_initial_read(NOW)
        _reading(92.0)
        assert usage_pause_ends(_job(**kwargs)) == 0.0

    def test_a_paused_job_waits_for_neither(self) -> None:
        _arm(85)
        _reading(92.0)
        assert _job(enabled=False).failure_backoff_until(NOW) is None


KEYS = ("agent.usage_pause_enabled", "agent.usage_pause_percent")


class TestTheSettings:
    def test_defaults(self, tmp_config) -> None:  # noqa: F811
        loaded = KiroCrewConfig.load().agent
        assert (loaded.usage_pause_enabled, loaded.usage_pause_percent) == (False, 90)

    @pytest.mark.parametrize(
        ("stored", "read"),
        [({"usage_pause_enabled": "yes"}, (False, 90)), ({"usage_pause_percent": 0}, (False, 1))],
    )
    def test_the_loader_bounds_a_hand_edit(
        self, tmp_config, stored: dict[str, Any], read: tuple[bool, int]  # noqa: F811
    ) -> None:
        tmp_config.write_text(json.dumps({"agent": stored}), encoding="utf-8")
        loaded = KiroCrewConfig.load().agent
        assert (loaded.usage_pause_enabled, loaded.usage_pause_percent) == read

    @pytest.mark.asyncio
    async def test_patch_keeps_a_valid_share_and_refuses_the_rest(
        self, tmp_config  # noqa: F811
    ) -> None:
        app, _ = _make_app_with_state()
        async with TestClient(TestServer(app)) as client:
            for bad in (0, 101, -5, "eighty", None):
                assert (await _patch(client, KEYS[1], bad)).status == 400, bad
            assert (await _patch(client, KEYS[0], "true")).status == 400
            assert (await _patch(client, KEYS[1], 85)).status == 200
            assert (await _patch(client, KEYS[0], True)).status == 200
        stored = json.loads(tmp_config.read_text(encoding="utf-8"))["agent"]
        assert (stored["usage_pause_enabled"], stored["usage_pause_percent"]) == (True, 85)
        loaded = KiroCrewConfig.load().agent
        assert (loaded.usage_pause_enabled, loaded.usage_pause_percent) == (True, 85)

    def test_in_generated_schema(self) -> None:
        from kiro_crew.config.schema import JSON_SCHEMA

        agent = JSON_SCHEMA["properties"]["agent"]["properties"]
        assert agent["usage_pause_enabled"]["default"] is False
        assert agent["usage_pause_percent"]["default"] == 90
        for key in ("usage_pause_enabled", "usage_pause_percent"):
            assert agent[key]["x-meta"]["label"]
            assert agent[key]["x-meta"]["help"]
