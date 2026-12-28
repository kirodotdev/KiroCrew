# SPDX-License-Identifier: Apache-2.0
"""A Weekly report or Monthly review is told how many tasks the Bot really closed.

The report prompts list at most the newest 30 closed work-ledger items of the
period, so the prompt stays short. When the Bot closed more, the prompt says how
many and that only the newest are listed; otherwise the Bot reports the list's
length as everything it finished and leaves out the start of the period. The
check-in runs through the real ``goal_reminder.fire``, ``finished_tasks`` and the
Crew board's reader, with the ledger listing replaced by closed items and the
reminder's clock frozen at one moment.
"""

from __future__ import annotations

import asyncio
import string
from datetime import datetime, timedelta, timezone

import pytest
from guide_route_helpers import FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
    _thread,
)

from kiro_crew import crewmate_prompts, member_goals, work_ledger
from kiro_crew.dashboard import goal_reminder, mate_welcome

#: More closed tasks than the prompt lists (``_MAX_FINISHED_TASKS`` is 30).
CLOSED = 41
#: The one moment the reminder reads as now.
_NOW = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)


class _FrozenClock(datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: D102 - datetime's own contract
        return _NOW.astimezone(tz) if tz is not None else _NOW.replace(tzinfo=None)


def _title(i: int) -> str:
    # Letters only, so no title carries a number the count check could match.
    a, b = divmod(i, 26)
    return f"Ship change {string.ascii_uppercase[a]}{string.ascii_uppercase[b]}"


def _task_section(prompt: str, cadence: str) -> list[str]:
    period = "week" if cadence == "weekly" else "month"
    head = f"Tasks you finished this {period}, from your work ledger:\n"
    assert head in prompt
    return prompt.split(head, 1)[1].split("\n\n", 1)[0].splitlines()


def _tasks(count: int) -> list[dict[str, str]]:
    return [{"title": _title(i), "state": "accepted", "summary": ""} for i in range(count)]


def _record() -> dict:
    rec = member_goals.empty_record()
    rec["long_term"] = "Keep docs current"
    return rec


@pytest.mark.parametrize(("cadence", "days"), [("weekly", 6), ("monthly", 25)])
def test_a_report_prompt_does_not_undercount_the_tasks_closed_in_its_period(
    _floor_monkeypatch, cadence: str, days: int
) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = FakeState()
    slot = _thread(state, ORDINARY)
    slot.task = None
    slot._turn_user_sent = False
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    member_goals.set_schedules(slug, ORDINARY, {cadence: True})

    step = timedelta(days=days) / CLOSED
    items = [
        work_ledger.WorkItem(
            item_id=f"it_{i:08x}",
            title=_title(i),
            state="accepted",
            closed_at=(_NOW - timedelta(days=days) + step * (i + 1)).isoformat(),
        )
        for i in range(CLOSED)
    ]
    listings: list[str] = []

    def listing(key: str) -> list:
        listings.append(key)
        return items

    _floor_monkeypatch.setattr(goal_reminder, "datetime", _FrozenClock)
    _floor_monkeypatch.setattr(work_ledger, "list_work_items", listing)
    sent: list[str] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda _s, _slot, prompt, **_k: sent.append(prompt)
    )

    class Job:
        managed_by = goal_reminder.managed_key(slug, cadence)

    assert asyncio.run(goal_reminder.fire(state, Job())) == "started"
    assert len(listings) == 1
    assert len(sent) == 1
    lines = _task_section(sent[0], cadence)
    listed = [line for line in lines if line.startswith("- [")]
    assert listed == [f"- [accepted] {_title(i)}" for i in range(CLOSED - 30, CLOSED)], lines
    told = [line for line in lines if not line.startswith("- [")]
    assert told == [f"(You closed {CLOSED} tasks in this period; the newest 30 are listed.)"], (
        f"the Bot closed {CLOSED} tasks in its {cadence} period, the prompt lists "
        f"{len(listed)} and does not say there were more: {lines[:2]!r}"
    )


@pytest.mark.parametrize("cadence", ["weekly", "monthly"])
def test_thirty_one_tasks_list_the_newest_thirty_under_the_real_count(cadence: str) -> None:
    lines = _task_section(
        goal_reminder.reminder_prompt(_record(), cadence, finished=_tasks(31)), cadence
    )
    assert lines[0] == "(You closed 31 tasks in this period; the newest 30 are listed.)"
    assert lines[1:] == [f"- [accepted] {_title(i)}" for i in range(1, 31)]


@pytest.mark.parametrize("cadence", ["weekly", "monthly"])
@pytest.mark.parametrize("count", [30, 3])
def test_a_whole_list_prints_every_task_and_no_count_line(cadence: str, count: int) -> None:
    lines = _task_section(
        goal_reminder.reminder_prompt(_record(), cadence, finished=_tasks(count)), cadence
    )
    assert lines == [f"- [accepted] {_title(i)}" for i in range(count)]


@pytest.mark.parametrize("cadence", ["weekly", "monthly"])
def test_no_finished_task_keeps_the_work_log_text(cadence: str) -> None:
    lines = _task_section(goal_reminder.reminder_prompt(_record(), cadence, finished=[]), cadence)
    assert lines == [crewmate_prompts.text("reminder.no_finished_tasks")]
