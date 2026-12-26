"""A steer that ran as its own turn is ONE user turn in the summarizer's input.

A steer the backend accepted is written as a ``user`` row at once. When the turn
ends before ``steering_consumed``, the teardown requeues the text, the drain runs
it as its own turn and writes a fresh ``user`` row with the same text, and the old
row is retired as ``steerState: superseded`` ("the client does not draw it
again", ``chat_delivery.STEER_STATE_SUPERSEDED``). The person typed once and sees
one bubble, so the summary reads one turn.

The first test builds the rows with the real steer, requeue and drain code
(``steer_into_running_turn``, ``_requeue_unconsumed_steers``,
``_start_next_queued_turn``); the rest pin the other steer states on plain rows.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import steer_requeue_helpers
from chat_test_helpers import _make_state
from steer_requeue_helpers import _running_slot

from kiro_crew import session_summary
from kiro_crew.session_summary import (
    count_user_turns,
    count_user_turns_in_records,
    extract_turns,
    render_input,
)

_patch_sel = steer_requeue_helpers._patch_sel


async def _session_with_requeued_steers(tmp_path, monkeypatch, steers: int):
    """One typed request, then *steers* steers that each ended up running as their own turn."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.subagents = None
    slot = _running_slot(state)
    slot.append("user", "fix the login bug")
    slot.append("assistant", "Looking at the login handler now.")

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_delivery import steer_into_running_turn
    from kiro_crew.dashboard.chat_runner import _requeue_unconsumed_steers

    for n in range(steers):
        text = f"also check the session cookie, case {n}"
        task = MagicMock()
        task.done.return_value = False
        slot.task = task
        client = MagicMock()
        client.supports_steer = True
        client.steer = AsyncMock(return_value=True)
        slot._acp_client = client
        await steer_into_running_turn(state, slot, text, send_id=f"s-a-{n}", user_origin=True)
        # The turn ends before the backend echoes steering_consumed.
        slot.append("assistant", f"Login handler fixed ({n}).")
        _requeue_unconsumed_steers(state, slot)
        slot.task = None
        with (
            patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
            patch.object(chat_runner, "_run_chat", MagicMock()),
        ):
            assert await chat_runner._start_next_queued_turn(state, slot) is True
        slot.append("assistant", f"Cookie checked ({n}).")
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize("steers", [1, 3, 10])
async def test_a_superseded_steer_is_one_user_turn(tmp_path, monkeypatch, _patch_sel, steers):
    slot = await _session_with_requeued_steers(tmp_path, monkeypatch, steers)
    records = [dict(m) for m in slot.messages]
    superseded = [m for m in records if (m.get("meta") or {}).get("steerState") == "superseded"]
    assert len(superseded) == steers, "the real drain retires each old steer row"
    assert all(m["meta"].get("supersededBy") for m in superseded), "and names its successor"

    turns = extract_turns(records)
    rendered = render_input(turns)

    # The person typed 1 + steers messages and the chat draws 1 + steers bubbles.
    assert count_user_turns(turns) == 1 + steers
    assert count_user_turns_in_records(records) == 1 + steers
    assert [t.user_turn for t in turns if t.role == "user"] == list(range(1, steers + 2))
    # The turn that actually ran the steer is not "a resend, not a new request".
    assert rendered.count("[resend of turn") == 0
    for n in range(steers):
        assert rendered.count(f"also check the session cookie, case {n}") == 1


def _user(text, **meta):
    rec = {"role": "user", "content": text}
    if meta:
        rec["meta"] = meta
    return rec


def _reply(text="ok"):
    return {"role": "assistant", "content": text}


def _both_counts(records):
    return count_user_turns(extract_turns(records)), count_user_turns_in_records(records)


@pytest.mark.parametrize("state", ["consumed", "requeued", "written"])
def test_a_steer_that_was_not_superseded_is_one_user_turn(state):
    # consumed: the turn read it; requeued: it waits in the queue and has not run yet.
    records = [
        _user("fix the login bug"),
        _reply(),
        _user("also check the cookie", steer=True, steerState=state),
        _reply(),
    ]
    assert _both_counts(records) == (2, 2)


def test_a_retracted_steer_stays_dropped():
    records = [
        _user("fix the login bug"),
        _reply(),
        _user("", steer=True, steerState="retracted"),
        _reply(),
    ]
    assert _both_counts(records) == (1, 1)


def _superseded(text, successor="m-next"):
    return _user(text, mid="m-old", steer=True, steerState="superseded", supersededBy=successor)


def test_a_real_resend_after_a_requeued_steer_is_still_labelled():
    records = [
        _user("fix the login bug"),
        _reply(),
        _superseded("also check the cookie"),
        _reply(),
        _user("also check the cookie", mid="m-next"),
        _reply(),
        _user("also check the cookie", mid="m-typed"),
        _reply(),
    ]
    turns = extract_turns(records)
    users = [t for t in turns if t.role == "user"]
    assert [(t.user_turn, t.repeat_of) for t in users] == [(1, None), (2, None), (3, 2)]
    assert count_user_turns_in_records(records) == 3
    assert render_input(turns).count("[resend of turn 2, not a new request]") == 1


@pytest.mark.parametrize("steer", [None, False, "true"])
def test_the_skip_keys_on_the_steer_mark_not_the_state_word(steer):
    meta = {"mid": "m-old", "steerState": "superseded", "supersededBy": "m-next"}
    if steer is not None:
        meta["steer"] = steer
    records = [
        _user("fix the login bug"),
        _reply(),
        _user("next step", **meta),
        _reply(),
        _user("next step", mid="m-next"),
        _reply(),
    ]
    assert _both_counts(records) == (3, 3)


@pytest.mark.parametrize(
    "successor_row",
    [
        _user("also check the cookie", mid="m-next"),
        # A live tab's rebuilt row has no mid until a refresh.
        _user("also check the cookie"),
    ],
)
def test_a_superseded_steer_with_its_successor_in_view_is_skipped(successor_row):
    records = [_user("fix the login bug"), _reply(), _superseded("also check the cookie")]
    records += [_reply(), successor_row, _reply()]
    assert _both_counts(records) == (2, 2)


@pytest.mark.parametrize(
    "tail",
    [
        # A fork made above the successor: the old row is the only copy.
        [],
        # Another row with the same text is not the successor the steer names.
        [_user("also check the cookie", mid="m-other")],
        # A steer row is never a successor.
        [_user("also check the cookie", mid="m-next", steer=True, steerState="consumed")],
    ],
)
def test_a_superseded_steer_without_its_successor_in_view_is_read(tail):
    records = [_user("fix the login bug"), _reply(), _superseded("also check the cookie"), _reply()]
    records += tail
    turns = extract_turns(records)
    assert "also check the cookie" in render_input(turns)
    assert _both_counts(records) == (2 + len(tail), 2 + len(tail))


def test_odd_rows_neither_raise_nor_stand_in_as_a_successor():
    # The steer's text is a string; the rows below it that name or match it are
    # not, so none of them is its successor and the steer is read.
    odd = [None, "x", {"role": "user", "meta": "m"}, {"role": "user", "content": ["a"]}]
    steer = _user("a", mid="m-old", steer=True, steerState="superseded", supersededBy="m-n")
    records = [steer, {"role": "user", "content": ["a"], "meta": {"mid": "m-n"}}, *odd]
    assert session_summary._hidden_superseded_steers(records) == set()
    assert count_user_turns_in_records(records) == 1
    list_steer = _user(["a"], mid="m-old", steer=True, steerState="superseded", supersededBy="m-n")
    assert session_summary._hidden_superseded_steers([list_steer, *odd]) == set()


def test_a_superseded_steer_without_a_successor_name_is_read():
    # The chat draws both rows when the retire could not name the successor.
    records = [
        _user("fix the login bug"),
        _reply(),
        _user("also check the cookie", steer=True, steerState="superseded"),
        _reply(),
        _user("also check the cookie"),
    ]
    assert _both_counts(records) == (3, 3)


def test_the_state_word_matches_the_dashboard_constant():
    from kiro_crew.dashboard.chat_delivery import STEER_STATE_SUPERSEDED

    assert session_summary._STEER_STATE_SUPERSEDED == STEER_STATE_SUPERSEDED
