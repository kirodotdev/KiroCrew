"""``goal_read`` and the Goals tab build the scrubbed view of every reading off the event loop.

The view runs each reading through the credential and exfiltration-URL scrubbers
(``member_goals.scrub_text``). A Bot's record holds up to ``MAX_READINGS`` readings per
key result, up to the record's size cap, so the view is the most expensive part of
either read. Counted by where each scrub runs: a call made with a running event loop
in its thread is a call on the gateway's loop.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from guide_route_helpers import FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    READ,
    _call,
    _owner,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
    _thread,
)

from kiro_crew import member_goals
from kiro_crew.agent_files import ASSISTANT_MEMBER_NAME

NOW = 1_790_000_000.0
KEY_RESULTS = 5


def _record_with_readings(per_key_result: int) -> tuple[FakeState, Any, str]:
    _seed()
    state = FakeState()
    slot = _thread(state, ASSISTANT_MEMBER_NAME, user_sent=False)
    slug = _slug(ASSISTANT_MEMBER_NAME)
    member_goals.set_goal(slug, ASSISTANT_MEMBER_NAME, "Ship", by="user")
    member_goals.set_key_results(
        slug,
        ASSISTANT_MEMBER_NAME,
        [{"text": f"Merged PRs, lane {n}", "target": "40"} for n in range(KEY_RESULTS)],
    )

    def fill(rec: dict[str, Any]) -> None:
        for kr in rec["key_results"]:
            kr["readings"] = [
                {"value": f"{n} merged (main {n}, apps 3), 12 in review", "at": NOW + n}
                for n in range(per_key_result)
            ]

    member_goals._mutate(slug, ASSISTANT_MEMBER_NAME, fill)
    return state, slot, slug


def _count_scrubs(monkeypatch) -> dict[str, int]:
    real = member_goals.scrub_text
    seen = {"loop": 0, "off_loop": 0}

    def counted(text: Any) -> str:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            seen["off_loop"] += 1
        else:
            seen["loop"] += 1
        return real(text)

    monkeypatch.setattr(member_goals, "scrub_text", counted)
    return seen


@pytest.mark.parametrize("per_key_result", [1, member_goals.MAX_READINGS])
def test_goal_read_scrubs_no_reading_on_the_event_loop(monkeypatch, per_key_result) -> None:
    state, slot, _slug_ = _record_with_readings(per_key_result)
    seen = _count_scrubs(monkeypatch)
    status, view = _call(state, READ, {}, slot.key)
    assert status == 200, view
    readings = sum(len(kr["readings"]) for kr in view["key_results"])
    assert readings > 0 and seen["off_loop"] >= readings
    assert seen["loop"] == 0, f"goal_read scrubbed {seen['loop']} strings on the event loop"


@pytest.mark.parametrize("per_key_result", [1, member_goals.MAX_READINGS])
def test_the_goals_tab_read_scrubs_no_reading_on_the_event_loop(
    monkeypatch, per_key_result
) -> None:
    state, _slot, slug = _record_with_readings(per_key_result)
    seen = _count_scrubs(monkeypatch)
    status, view = _owner(state, "GET", f"/api/members/{slug}/goals?member={ASSISTANT_MEMBER_NAME}")
    assert status == 200, view
    readings = sum(len(kr["readings"]) for kr in view["key_results"])
    assert readings > 0 and seen["off_loop"] >= readings
    assert (
        seen["loop"] == 0
    ), f"the Goals tab read scrubbed {seen['loop']} strings on the event loop"


def test_goal_read_on_an_unreadable_record_answers_goals_unreadable() -> None:
    _seed()
    state = FakeState()
    slot = _thread(state, ASSISTANT_MEMBER_NAME, user_sent=False)
    path = member_goals.member_goals_path(_slug(ASSISTANT_MEMBER_NAME))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    status, body = _call(state, READ, {}, slot.key)
    assert (status, body["code"]) == (500, "goals_unreadable")
