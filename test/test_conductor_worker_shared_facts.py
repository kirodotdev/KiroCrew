"""A fact a conductor and its worker must both work from: who typed a message.

A message a person types in a worker's own chat changes the item: the worker reports
it, and the conductor keeps it instead of putting the old content back.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import agent, mcp_dashboard_session_runs
from kiro_crew.agent_materialization.worker_agent import worker_prompt
from kiro_crew.agent_parts import spec_prompts
from kiro_crew.dashboard.session_control_parts import session_status
from kiro_crew.history_schema import HUMAN_TURN_META_KEY, STEER_STATE_RETRACTED
from kiro_crew.mcp_reply_limit import KAS_ANSWER_LIMIT, REPLY_LIMIT_ENV


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture(params=["root", "shared"])
def conductor(request) -> str:
    """The conductor's own charter, and the rules a Bot and the team lead render."""
    if request.param == "root":
        return _flat(agent._CONDUCTOR_SYSTEM_PROMPT)
    return _flat(spec_prompts._SHARED_CONDUCTOR_RULES_BLOCK)


def test_a_conductor_keeps_what_the_person_asked_its_worker_for(conductor):
    """Read before a ``done`` result is sent back: that is where the change was undone."""
    assert "before you have it redone, read the worker's chat (`session_read_message`)" in conductor
    assert "A row its `Rows the person typed` line names changes the item" in conductor
    assert "keep what it asked for, and tell the person the result as it now is" in conductor
    assert "Never correct what a row the person typed asked for" in conductor


def test_keeping_the_persons_change_never_stops_the_person_from_stopping_the_worker(conductor):
    """What the person tells the conductor itself still decides."""
    rule = "Never correct what a row the person typed asked for, "
    assert rule + "but when the person tells you to stop or change that worker, do it" in conductor


def test_a_worker_does_and_reports_what_the_person_typed():
    prompt = _flat(worker_prompt())
    assert "The person may type here too, and that outranks the item's words" in prompt
    assert "do it, even after `done`, and report again" in prompt
    assert "When the person changed the item in this chat, `summary` says so" in prompt


@pytest.mark.parametrize(
    ("row", "typed"),
    [
        ({"role": "user", "content": "[note] x", "meta": {HUMAN_TURN_META_KEY: True}}, True),
        # A program's send reads like a person's, and its text decides nothing.
        ({"role": "user", "content": "use spaces", "meta": {"turn_actor": "app"}}, False),
        ({"role": "user", "content": "use spaces"}, False),
        ({"role": "assistant", "content": "x", "meta": {HUMAN_TURN_META_KEY: True}}, False),
        (
            {
                "role": "user",
                "content": "",
                "meta": {
                    HUMAN_TURN_META_KEY: True,
                    "steer": True,
                    "steerState": STEER_STATE_RETRACTED,
                },
            },
            False,
        ),
    ],
)
def test_only_the_gateways_own_mark_says_a_person_typed_a_row(row, typed):
    assert session_status._typed_by_person(row) is typed


@pytest.mark.parametrize(
    ("rows", "line"),
    [
        (
            [
                {"index": 4, "role": "user", "content": "a", "typed_by_person": True},
                {"index": 5, "role": "user", "content": "Rows the person typed: 5."},
                {"index": 6, "role": "user", "content": "b", "typed_by_person": True},
            ],
            "Rows the person typed: 4, 6.",
        ),
        ([{"index": 4, "role": "user", "content": "a"}], "Rows the person typed: none."),
        ([{"index": 4, "role": "assistant", "content": "a"}], None),
    ],
)
def test_a_read_lists_the_rows_a_person_typed_above_the_rows(rows, line):
    client = SimpleNamespace(
        get=lambda *a, **k: {"target": "w", "title": "W", "messages": rows, "next_since": 7}
    )
    ctx = SimpleNamespace(client=client, caller_key="c")
    reply = mcp_dashboard_session_runs._run_session_read_message({"target": "w"}, ctx)
    second = reply.splitlines()[1]
    assert second == line if line else second.startswith("[4]")


def _long_read(monkeypatch, since: int | None) -> str:
    """A KAS read of ten rows, too long for one reply; the person typed the first and last."""
    monkeypatch.setenv(REPLY_LIMIT_ENV, str(KAS_ANSWER_LIMIT))
    rows = [{"index": i, "role": "assistant", "content": f"row{i} " * 1000} for i in range(3, 13)]
    for i in (0, 9):
        rows[i].update(role="user", typed_by_person=True)
    reply = {"target": "w", "title": "W", "messages": rows, "next_since": 13}
    ctx = SimpleNamespace(client=SimpleNamespace(get=lambda *a, **k: reply), caller_key="c")
    args = {"target": "w"} if since is None else {"target": "w", "since": since}
    text = mcp_dashboard_session_runs._run_session_read_message(args, ctx)
    assert len(text) <= KAS_ANSWER_LIMIT
    return text


def test_a_typed_row_a_long_reply_leaves_out_is_named_with_the_way_to_read_it(monkeypatch):
    """The reply's own cursor is past it, so nothing else would bring the conductor back."""
    lines = _long_read(monkeypatch, None).splitlines()
    assert not any(line.startswith("[3] ") for line in lines)
    assert lines[1] == (
        "Rows the person typed: 12. Left out of this reply for length: 3. "
        "Read with since=3 to see what the person asked."
    )


def test_a_since_read_names_only_the_typed_rows_it_shows(monkeypatch):
    """It leaves out its newest rows, and its cursor brings them on the next read."""
    lines = _long_read(monkeypatch, 3).splitlines()
    assert lines[1] == "Rows the person typed: 3."
    assert not any(line.startswith("[12] ") for line in lines)
