"""Regenerate targets the reply the dashboard shows, not a hidden row after it.

The dashboard puts Regenerate on the newest assistant row it draws
(``isHiddenReplyAt``). A row it draws as nothing -- a bare zero-width reply, or a
reply that is only a ``[STEERING …]`` note in a turn with a tool-blocked inject --
must not be what the server regenerates: the swap keeps only the target as the
earlier variant, so the reply on screen would leave the transcript and the
variant history.

Nothing is removed when Regenerate is pressed: the rows after the request become
the turn's target, replaced only once the new turn produces a reply.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard.chat_turn.agent_started import AGENT_ORIGIN_META_KEY, AGENT_STARTED_ACTOR
from kiro_crew.dashboard.chat_utils import variant_from_row
from kiro_crew.dashboard.engine_subagent_record import RECORD_META_KEY
from kiro_crew.dashboard.hidden_reply import is_hidden_reply_at, reply_turn_stats
from kiro_crew.dashboard.state_parts.injected_turns import REFUSAL_INBAND_RECOVERY_PREFIX
from kiro_crew.dashboard.wire_rows import WireRows

_PROMPT = "draft the rollout plan"
_REPLY = "Stage one ships to beta on Monday."
_BLOCK = f"{REFUSAL_INBAND_RECOVERY_PREFIX} The command was denied by policy."
_NOTE = "[STEERING steer-0a1b2c3d: Stopped retrying the blocked command.]"
_ZWSP = "\u200b"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


async def _regenerate(state, slot):
    """POST regenerate with the turn stubbed out.

    Returns the status, the body, the stubbed turn, the variants it was handed and
    the rows it was armed to replace, both read while the turn "runs": the turn's
    done callback clears them once it ends.
    """
    variants: list[dict] = []
    armed: list[tuple[str, str]] = []

    def _turn(*_a, **_kw):
        variants.extend(slot._pending_variants)
        armed.extend((m["role"], m["content"]) for m in slot._regenerate_target.rows)

    run_chat = AsyncMock(side_effect=_turn)
    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(f"/api/chat/slots/{slot.key}/regenerate")
            body = await resp.json()
            await asyncio.sleep(0)
    return resp.status, body, run_chat, variants, armed


def _transcript(slot) -> list[tuple[str, str]]:
    return [(m["role"], m["content"]) for m in slot.messages]


def _s1(slot) -> None:
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.append("inject", _BLOCK, "msg msg-inject")
    slot.append("assistant", _NOTE)


@pytest.mark.asyncio
async def test_a_steering_note_after_a_policy_block_is_not_the_target(state):
    slot = state.get_or_create_slot("s1")
    _s1(slot)
    slot.drain()
    before = _transcript(slot)

    status, body, run_chat, variants, armed = await _regenerate(state, slot)

    assert status == 200, body
    assert run_chat.call_args.args[2] == _PROMPT
    assert [v["content"] for v in variants] == [_REPLY]
    assert armed == before[1:]
    assert _transcript(slot) == before


_NOTE_STATS = {"elapsed_ms": 1200, "ttft_ms": 400}
_OWN_STATS = {"elapsed_ms": 900, "ttft_ms": 300}


def _s1_stamped(slot, *, own: dict | None = None) -> dict:
    """``_s1`` with the turn's stats on the note, where the runner stamps a
    policy-block turn's last reply. Returns the shown reply's stored row."""
    slot.append("user", _PROMPT)
    shown = slot.append("assistant", _REPLY, meta={"turn_stats": dict(own)} if own else None)
    slot.append("inject", _BLOCK, "msg msg-inject")
    slot.append("assistant", _NOTE, meta={"turn_stats": dict(_NOTE_STATS)})
    return shown


@pytest.mark.asyncio
async def test_the_kept_reply_carries_the_stats_the_page_showed_under_it(state):
    # The dashboard draws the note's stats under the reply above it
    # (``replyTurnStats``); the swap removes the note, so the kept version takes them.
    slot = state.get_or_create_slot("s1")
    shown = _s1_stamped(slot)
    slot.drain()

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == [_REPLY]
    assert variants[0]["turn_stats"] == _NOTE_STATS
    # The stored row is not stamped: the stats travel only with the kept version.
    assert "turn_stats" not in (shown.get("meta") or {})


@pytest.mark.asyncio
async def test_the_kept_reply_carries_the_notes_sub_agent_record(state):
    # The runner stamps the engine sub-agent record beside the stats on the
    # turn's last reply; the swap removes the note, so the record goes with them.
    slot = state.get_or_create_slot("s1")
    _s1_stamped(slot)
    record = {"runs": [{"id": "sub-1"}]}
    slot.messages[-1]["meta"][RECORD_META_KEY] = record
    slot.drain()

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == [_REPLY]
    assert variants[0]["turn_stats"] == _NOTE_STATS
    assert variants[0][RECORD_META_KEY] == record


@pytest.mark.asyncio
async def test_a_reply_with_no_meta_keeps_the_notes_stats_and_record(state):
    # A transcript line read back without a ``meta`` dict restores a reply with no
    # ``meta`` key; the note's stats and record must still go with the kept version.
    slot = state.get_or_create_slot("s1")
    shown = _s1_stamped(slot)
    record = {"runs": [{"id": "sub-1"}]}
    slot.messages[-1]["meta"][RECORD_META_KEY] = record
    shown.pop("meta", None)
    slot.drain()

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == [_REPLY]
    assert variants[0]["turn_stats"] == _NOTE_STATS
    assert variants[0][RECORD_META_KEY] == record
    assert "meta" not in shown


_SHOWN_RECORD = {"runs": [{"id": "sub-shown"}]}
_OWN_RECORD = {"runs": [{"id": "sub-own"}]}


@pytest.mark.parametrize(
    "row",
    [
        {"role": "assistant", "content": _REPLY},
        {"role": "assistant", "content": _REPLY, "meta": []},
    ],
    ids=["no_meta", "list_meta"],
)
def test_a_row_without_a_meta_dict_keeps_the_shown_stats_and_record(row: dict) -> None:
    entry = variant_from_row(
        row, shown_turn_stats=dict(_NOTE_STATS), shown_subagents=dict(_SHOWN_RECORD)
    )

    assert entry["turn_stats"] == _NOTE_STATS
    assert entry[RECORD_META_KEY] == _SHOWN_RECORD
    assert "mid" not in entry


def test_a_rows_own_stats_and_record_win_over_the_shown_ones() -> None:
    row = {
        "role": "assistant",
        "content": _REPLY,
        "meta": {"turn_stats": dict(_OWN_STATS), RECORD_META_KEY: dict(_OWN_RECORD)},
    }

    entry = variant_from_row(
        row, shown_turn_stats=dict(_NOTE_STATS), shown_subagents=dict(_SHOWN_RECORD)
    )

    assert entry["turn_stats"] == _OWN_STATS
    assert entry[RECORD_META_KEY] == _OWN_RECORD


def test_a_row_without_a_meta_dict_takes_no_non_dict_shown_values() -> None:
    entry = variant_from_row(
        {"role": "assistant", "content": _REPLY}, shown_turn_stats=[1], shown_subagents="runs"
    )

    assert "turn_stats" not in entry
    assert RECORD_META_KEY not in entry


@pytest.mark.asyncio
async def test_a_reply_with_its_own_stats_keeps_them(state):
    slot = state.get_or_create_slot("s1")
    _s1_stamped(slot, own=_OWN_STATS)
    slot.drain()

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert variants[0]["turn_stats"] == _OWN_STATS


@pytest.mark.asyncio
async def test_a_zero_width_reply_is_not_the_target(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.append("assistant", _ZWSP)
    slot.drain()
    before = _transcript(slot)

    status, body, _run_chat, variants, armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == [_REPLY]
    assert armed == before[1:]


@pytest.mark.asyncio
async def test_a_reply_with_no_content_is_judged_as_the_dashboard_receives_it(state):
    # The wire sends ``None`` content as "", which the dashboard hides.
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.append("assistant", "")
    slot.messages[-1]["content"] = None
    slot.drain()

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == [_REPLY]


def _note_without_block(slot) -> str:
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.append("assistant", _NOTE)
    return _NOTE


def _note_after_person_steer(slot) -> str:
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.append("inject", _BLOCK, "msg msg-inject")
    slot.append("user", "only cover the EU stage", "msg msg-u", meta={"steer": True})
    slot.append("assistant", _NOTE)
    return _NOTE


def _invisible_with_file_changes(slot) -> str:
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.append("assistant", _ZWSP, meta={"file_changes": [{"path": "notes.md"}]})
    return _ZWSP


def _invisible_with_visible_variant(slot) -> str:
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    row = slot.append("assistant", _ZWSP)
    row["variants"] = [{"content": "An earlier answer."}, {"content": _ZWSP}]
    row["variant_idx"] = 1
    return _ZWSP


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "build",
    [
        _note_without_block,
        _note_after_person_steer,
        _invisible_with_file_changes,
        _invisible_with_visible_variant,
    ],
)
async def test_a_row_the_dashboard_draws_stays_the_target(state, build):
    slot = state.get_or_create_slot("s1")
    target = build(slot)
    slot.drain()

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert target in [v["content"] for v in variants]
    assert _REPLY not in [v["content"] for v in variants]


@pytest.mark.asyncio
async def test_a_turn_holding_only_hidden_replies_is_refused(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", "an earlier request")
    slot.append("assistant", "the earlier reply")
    slot.append("user", _PROMPT)
    slot.append("assistant", _ZWSP)
    slot.drain()
    before = _transcript(slot)

    status, body, run_chat, _variants, _armed = await _regenerate(state, slot)

    assert (status, body["code"]) == (400, "no_assistant_message")
    assert _transcript(slot) == before
    run_chat.assert_not_called()


@pytest.mark.asyncio
async def test_a_live_workflow_refusal_outranks_the_hidden_only_refusal(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    slot.append("assistant", _ZWSP)
    slot.drain()
    refusal = {"error": "a workflow started here is running", "runs": [{"id": "run-1"}]}

    with patch("kiro_crew.dashboard.chat_regenerate.kas_chat.rewind_refusal", return_value=refusal):
        status, body, run_chat, _variants, _armed = await _regenerate(state, slot)

    assert (status, body["code"]) == (409, "rewind_workflow_running")
    assert body["runs"] == [{"id": "run-1"}]
    run_chat.assert_not_called()


def _lone_hidden_reply(slot) -> None:
    slot.append("assistant", _ZWSP)


def _cron_opener(slot) -> None:
    slot.append(
        "inject",
        '[Cron notification from "nightly"] done',
        "msg msg-inject",
        meta={"injectKind": "cron"},
    )
    slot.append("assistant", _ZWSP)


def _agent_started_hidden_reply(slot) -> None:
    slot.append("user", _PROMPT)
    slot.append("assistant", _ZWSP, meta={AGENT_ORIGIN_META_KEY: {"kind": AGENT_STARTED_ACTOR}})


def _empty_request(slot) -> None:
    slot.append("user", "")
    slot.append("assistant", _ZWSP)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("build", "code"),
    [
        (_lone_hidden_reply, "no_user_message"),
        (_cron_opener, "automated_turn_reply"),
        (_agent_started_hidden_reply, "agent_started_reply"),
        (_empty_request, "empty_user_message"),
    ],
)
async def test_every_earlier_refusal_still_answers_first(state, build, code):
    slot = state.get_or_create_slot("s1")
    build(slot)
    slot.drain()
    before = _transcript(slot)

    status, body, run_chat, _variants, _armed = await _regenerate(state, slot)

    assert (status, body["code"]) == (400, code)
    assert _transcript(slot) == before
    run_chat.assert_not_called()


@pytest.mark.asyncio
async def test_the_shown_reply_survives_the_swap_as_a_variant(state):
    slot = state.get_or_create_slot("s1")
    _s1(slot)
    slot.drain()
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

    await asyncio.to_thread(_save_slot_to_history, state, slot)

    async def _turn(*a, **kw):
        # A reply the turn recorded, then the turn's own append-only save.
        chat_runner._append_command_reply(slot, "Stage one ships to beta on Tuesday.")
        await asyncio.to_thread(_save_slot_to_history, state, slot)
        await chat_runner.settle_regenerate(state, slot)

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_turn):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(f"/api/chat/slots/{slot.key}/regenerate")
            assert resp.status == 200
            await slot.task
    new = "Stage one ships to beta on Tuesday."
    assert [m["content"] for m in slot.messages] == [_PROMPT, new]
    assert [v["content"] for v in slot.messages[-1]["variants"]] == [_REPLY, new]
    assert slot.messages[-1]["variant_idx"] == 1
    persisted = state.conversation_log.read_messages(_history_key_for(slot.key))
    assert [m.get("content") for m in persisted] == [_PROMPT, new]


@pytest.mark.asyncio
async def test_switching_back_shows_the_kept_replys_stats(state):
    slot = state.get_or_create_slot("s1")
    _s1_stamped(slot)
    slot.drain()
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

    await asyncio.to_thread(_save_slot_to_history, state, slot)
    new = "Stage one ships to beta on Tuesday."
    new_stats = {"elapsed_ms": 1500, "ttft_ms": 500}

    async def _turn(*a, **kw):
        chat_runner._append_command_reply(slot, new)
        # The runner's attach stamps the new turn's reply before the swap settles.
        slot.messages[-1].setdefault("meta", {})["turn_stats"] = dict(new_stats)
        await asyncio.to_thread(_save_slot_to_history, state, slot)
        await chat_runner.settle_regenerate(state, slot)

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_turn):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(f"/api/chat/slots/{slot.key}/regenerate")
            assert resp.status == 200
            await slot.task
            persisted = state.conversation_log.read_messages(_history_key_for(slot.key))
            assert [v.get("turn_stats") for v in persisted[-1]["variants"]] == [
                _NOTE_STATS,
                new_stats,
            ]

            resp = await client.post(
                f"/api/chat/slots/{slot.key}/switch-variant", json={"index": 0}
            )
            assert resp.status == 200, await resp.text()
            assert slot.messages[-1]["content"] == _REPLY
            assert slot.messages[-1]["meta"]["turn_stats"] == _NOTE_STATS

            resp = await client.post(
                f"/api/chat/slots/{slot.key}/switch-variant", json={"index": 1}
            )
            assert resp.status == 200, await resp.text()
            assert slot.messages[-1]["content"] == new
            assert slot.messages[-1]["meta"]["turn_stats"] == new_stats


# A re-run that is blocked again writes a reply R2, a tool-blocked inject and a
# steering note N2, which the runner stamps. The versions must go on a row the
# page draws (``regenerate_swap._versions_row``), judged on the window the swap
# leaves.

_NEW = "Stage one ships to beta on Tuesday."
_NOTE2 = "[STEERING steer-4e5f6a7b: Stopped retrying the blocked command again.]"
_S2 = {"elapsed_ms": 2100, "ttft_ms": 700}
_RECORD2 = {"runs": [{"id": "sub-2"}]}


def _rerun_reply(slot, text: str, meta: dict | None = None) -> dict:
    """A reply row of the re-run, recorded the way a model segment records it."""
    from kiro_crew.dashboard import chat_runner

    row = slot.append("assistant", text, "msg msg-a", meta=meta)
    chat_runner._note_reply_row(slot, row)
    return row


def _blocked_again(slot) -> None:
    _rerun_reply(slot, _NEW)
    slot.append("inject", _BLOCK, "msg msg-inject")
    _rerun_reply(slot, _NOTE2, {"turn_stats": dict(_S2), RECORD_META_KEY: dict(_RECORD2)})


def _note_only(slot) -> None:
    slot.append("inject", _BLOCK, "msg msg-inject")
    _rerun_reply(slot, _NOTE2, {"turn_stats": dict(_S2)})


def _taken_back_steer(state, slot) -> dict:
    """A steer sent into the turn, then taken back (``steer_retract._mark_retracted``)."""
    from kiro_crew.dashboard import steer_retract
    from kiro_crew.dashboard.chat_delivery import STEER_RETRACTABLE_META, STEER_STATE_WRITTEN

    text = "only cover the EU stage"
    row = slot.append(
        "user",
        text,
        "msg msg-u",
        meta={"steer": True, "steerState": STEER_STATE_WRITTEN, STEER_RETRACTABLE_META: True},
    )
    steer_retract._mark_retracted(
        state,
        slot,
        steer_retract.SteerRetract(
            message=text, mid=row["meta"]["mid"], action=steer_retract.RETRACT_UNSEND
        ),
    )
    assert row["content"] == ""
    return row


async def _press_and_rerun(state, slot, rerun, then=None) -> list[dict]:
    """Press Regenerate; the turn writes *rerun*'s rows, saves and settles.

    Returns the variants stashed at the press. *then* runs with the client once
    the turn has ended.
    """
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _save_slot_to_history

    await asyncio.to_thread(_save_slot_to_history, state, slot)
    stash: list[dict] = []

    async def _turn(*_a, **_kw):
        stash.extend(dict(v) for v in slot._pending_variants)
        rerun(slot)
        await asyncio.to_thread(_save_slot_to_history, state, slot)
        await chat_runner.settle_regenerate(state, slot)

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_turn):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(f"/api/chat/slots/{slot.key}/regenerate")
            assert resp.status == 200, await resp.text()
            await slot.task
            if then is not None:
                await then(client)
    return stash


async def _switch(client, slot, index: int) -> None:
    resp = await client.post(f"/api/chat/slots/{slot.key}/switch-variant", json={"index": index})
    assert resp.status == 200, await resp.text()


def _hidden(slot, row: dict) -> bool:
    index = next(i for i, m in enumerate(slot.messages) if m is row)
    return is_hidden_reply_at(WireRows(slot.messages), index)


def _newest_drawn(slot) -> dict | None:
    wire = WireRows(slot.messages)
    for i in range(len(slot.messages) - 1, -1, -1):
        if slot.messages[i].get("role") == "assistant" and not is_hidden_reply_at(wire, i):
            return slot.messages[i]
    return None


def _disk_contents(state, slot) -> list:
    from kiro_crew.dashboard.chat import _history_key_for

    return [
        m.get("content") for m in state.conversation_log.read_messages(_history_key_for(slot.key))
    ]


@pytest.mark.asyncio
async def test_a_rerun_blocked_again_keeps_its_versions_on_the_drawn_reply(state):
    slot = state.get_or_create_slot("s1")
    _s1_stamped(slot)
    slot.drain()

    async def _check_then_switch(client):
        assert _transcript(slot) == [
            ("user", _PROMPT),
            ("assistant", _NEW),
            ("inject", _BLOCK),
            ("assistant", _NOTE2),
        ]
        r2, n2 = slot.messages[1], slot.messages[3]
        assert [v["content"] for v in r2["variants"]] == [_REPLY, _NEW]
        assert r2["variants"][0]["turn_stats"] == _NOTE_STATS
        assert "turn_stats" not in r2["variants"][1]
        assert "variants" not in n2 and _hidden(slot, n2)
        assert _newest_drawn(slot) is r2
        assert reply_turn_stats(WireRows(slot.messages), 1) == _S2
        # Neither switch stamps R2: the turn keeps one stamp, on N2.
        for index in (0, 1):
            await _switch(client, slot, index)
            assert "turn_stats" not in (r2.get("meta") or {})
            assert n2["meta"]["turn_stats"] == _S2

    await _press_and_rerun(state, slot, _blocked_again, then=_check_then_switch)


@pytest.mark.asyncio
async def test_a_new_note_drawn_after_the_swap_takes_the_versions(state):
    # No block and no steer in the new turn, so the page draws N2 once the old
    # turn's tool-blocked inject is gone; on the window as it stands that inject
    # still hides it.
    slot = state.get_or_create_slot("s1")
    _s1(slot)
    slot.drain()

    def _rerun(slot) -> None:
        _rerun_reply(slot, _NEW)
        _rerun_reply(slot, _NOTE2, {"turn_stats": dict(_S2)})

    await _press_and_rerun(state, slot, _rerun)

    assert _transcript(slot) == [("user", _PROMPT), ("assistant", _NEW), ("assistant", _NOTE2)]
    assert [v["content"] for v in slot.messages[2]["variants"]] == [_REPLY, _NOTE2]
    assert "variants" not in slot.messages[1]


@pytest.mark.asyncio
async def test_a_taken_back_steer_in_the_old_turn_does_not_draw_the_new_note(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.append("inject", _BLOCK, "msg msg-inject")
    _taken_back_steer(state, slot)
    slot.append("assistant", _NOTE, meta={"turn_stats": dict(_NOTE_STATS)})
    slot.drain()

    stash = await _press_and_rerun(state, slot, _blocked_again)

    # N1's policy walk steps past the taken-back steer, which the turn never
    # read, so the page hides N1 and the press targets V, with N1's stats.
    assert [v["content"] for v in stash] == [_REPLY]
    assert stash[0]["turn_stats"] == _NOTE_STATS
    assert [m["content"] for m in slot.messages] == [_PROMPT, _NEW, _BLOCK, _NOTE2]
    r2, n2 = slot.messages[1], slot.messages[3]
    assert [v["content"] for v in r2["variants"]] == [_REPLY, _NEW]
    assert "variants" not in n2 and _hidden(slot, n2)


@pytest.mark.asyncio
async def test_a_rerun_with_no_drawn_reply_keeps_the_previous_reply(state):
    slot = state.get_or_create_slot("s1")
    shown = _s1_stamped(slot)
    slot.drain()

    await _press_and_rerun(state, slot, _note_only)

    kept = [_PROMPT, _REPLY, _BLOCK, _NOTE, _BLOCK, _NOTE2]
    assert [m["content"] for m in slot.messages] == kept
    assert _disk_contents(state, slot) == kept
    assert not any(m.get("variants") for m in slot.messages)
    assert slot._pending_variants == []
    assert _newest_drawn(slot) is shown
    assert reply_turn_stats(WireRows(slot.messages), 1) == _NOTE_STATS


@pytest.mark.asyncio
async def test_a_rerun_blocked_again_after_a_taken_back_steer_keeps_the_previous_reply(state):
    # Old turn [P, V, inject, S, N1]: N1's walk steps past S, so the page hides
    # N1 and the press targets V. The re-run's N2 is hidden on both windows, so
    # nothing is swapped and V stays.
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    shown = slot.append("assistant", _REPLY)
    slot.append("inject", _BLOCK, "msg msg-inject")
    _taken_back_steer(state, slot)
    note = slot.append("assistant", _NOTE, meta={"turn_stats": dict(_NOTE_STATS)})
    slot.drain()

    stash = await _press_and_rerun(state, slot, _note_only)

    assert [v["content"] for v in stash] == [_REPLY]
    kept = [_PROMPT, _REPLY, _BLOCK, "", _NOTE, _BLOCK, _NOTE2]
    assert [m["content"] for m in slot.messages] == kept
    assert _disk_contents(state, slot) == kept
    assert not any(m.get("variants") for m in slot.messages)
    assert not _hidden(slot, shown)
    assert _hidden(slot, note) and _hidden(slot, slot.messages[-1])


@pytest.mark.asyncio
async def test_a_taken_back_steer_after_the_note_keeps_the_previous_reply(state):
    # Old turn [P, V, inject, N1, S]: the press targets V. N2's walk steps past S
    # to the old turn's inject, so N2 is hidden on both windows: nothing is
    # swapped and V stays, as in the same turn without S.
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    shown = slot.append("assistant", _REPLY)
    slot.append("inject", _BLOCK, "msg msg-inject")
    slot.append("assistant", _NOTE, meta={"turn_stats": dict(_NOTE_STATS)})
    _taken_back_steer(state, slot)
    slot.drain()

    stash = await _press_and_rerun(state, slot, _note_only)

    assert [v["content"] for v in stash] == [_REPLY]
    assert stash[0]["turn_stats"] == _NOTE_STATS
    kept = [_PROMPT, _REPLY, _BLOCK, _NOTE, "", _BLOCK, _NOTE2]
    assert [m["content"] for m in slot.messages] == kept
    assert _disk_contents(state, slot) == kept
    assert not any(m.get("variants") for m in slot.messages)
    assert not _hidden(slot, shown)
    assert _hidden(slot, slot.messages[-1])


def _reply_then_note_after_a_taken_back_steer(state, slot) -> None:
    slot.append("assistant", _REPLY)
    slot.append("inject", _BLOCK, "msg msg-inject")
    _taken_back_steer(state, slot)
    slot.append("assistant", _NOTE, meta={"turn_stats": dict(_NOTE_STATS)})


def _note_after_a_taken_back_steer(state, slot) -> None:
    _taken_back_steer(state, slot)
    slot.append("assistant", _NOTE, meta={"turn_stats": dict(_NOTE_STATS)})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "old_turn",
    [_reply_then_note_after_a_taken_back_steer, _note_after_a_taken_back_steer],
    ids=["reply-then-note", "note-only"],
)
async def test_a_second_regenerate_keeps_the_reply_pressed_first(state, old_turn):
    # The first re-run is blocked again and writes only a block and a note, so
    # the previous reply stays. The second re-run answers. The reply the first
    # press kept must still be on screen, or a version of a reply on screen.
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    old_turn(state, slot)
    slot.drain()

    first = await _press_and_rerun(state, slot, _note_only)
    pressed_first = first[-1]["content"]

    def _answer(slot) -> None:
        _rerun_reply(slot, _NEW, {"turn_stats": dict(_OWN_STATS)})

    await _press_and_rerun(state, slot, _answer)

    wire = WireRows(slot.messages)
    drawn = [
        m
        for i, m in enumerate(slot.messages)
        if m.get("role") == "assistant" and not is_hidden_reply_at(wire, i)
    ]
    kept = [m["content"] for m in drawn] + [
        v.get("content") for m in drawn for v in (m.get("variants") or [])
    ]
    assert pressed_first in kept, f"{pressed_first!r} is lost; on screen: {kept}"
    assert _transcript(slot) == [("user", _PROMPT), ("assistant", _NEW)]
    assert [v["content"] for v in slot.messages[-1]["variants"]] == [pressed_first, _NEW]


@pytest.mark.asyncio
async def test_the_next_regenerate_fills_the_newest_version(state):
    slot = state.get_or_create_slot("s1")
    _s1_stamped(slot)
    slot.drain()
    await _press_and_rerun(state, slot, _blocked_again)

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == [_REPLY, _NEW]
    assert variants[0]["turn_stats"] == _NOTE_STATS
    assert variants[1]["turn_stats"] == _S2
    assert variants[1][RECORD_META_KEY] == _RECORD2
    # The fill wrote a copy: the stored row's newest version is as the swap left it.
    stored = slot.messages[1]["variants"][1]
    assert "turn_stats" not in stored and RECORD_META_KEY not in stored


@pytest.mark.asyncio
async def test_the_fill_takes_the_record_of_the_row_it_takes_the_stats_from(state):
    # V carries its own record here, and shown at the press its row holds it; the
    # newest version still takes N2's record, the row its stats come from.
    slot = state.get_or_create_slot("s1")
    _s1_stamped(slot)
    record1 = {"runs": [{"id": "sub-1"}]}
    slot.messages[-1]["meta"][RECORD_META_KEY] = record1
    slot.drain()

    async def _show_v(client):
        await _switch(client, slot, 0)
        assert slot.messages[1]["content"] == _REPLY

    await _press_and_rerun(state, slot, _blocked_again, then=_show_v)

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == [_REPLY, _NEW]
    assert variants[0][RECORD_META_KEY] == record1
    assert variants[1]["turn_stats"] == _S2
    assert variants[1][RECORD_META_KEY] == _RECORD2


@pytest.mark.asyncio
async def test_a_newest_version_with_its_own_stats_takes_no_record(state):
    # A note left by a re-run that kept the previous reply sits after a reply
    # whose newest version has its own stats: that version takes neither the
    # note's stats nor its record, which belong to another run.
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", _REPLY)
    row["variants"] = [
        {"content": _REPLY, "ts": ""},
        {"content": _NEW, "ts": "", "turn_stats": dict(_OWN_STATS)},
    ]
    row["variant_idx"] = 0
    slot.append("inject", _BLOCK, "msg msg-inject")
    slot.append(
        "assistant", _NOTE2, meta={"turn_stats": dict(_S2), RECORD_META_KEY: dict(_RECORD2)}
    )
    slot.drain()

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == [_REPLY, _NEW]
    assert variants[1]["turn_stats"] == _OWN_STATS
    assert RECORD_META_KEY not in variants[1]


@pytest.mark.asyncio
async def test_a_press_on_an_older_version_fills_only_the_newest(state):
    # V has no stats of its own here. Shown at the press, it gets none: the stats
    # the page lifts from N2 are the newest run's.
    slot = state.get_or_create_slot("s1")
    _s1(slot)
    slot.drain()

    async def _show_v(client):
        await _switch(client, slot, 0)
        assert slot.messages[1]["content"] == _REPLY

    await _press_and_rerun(state, slot, _blocked_again, then=_show_v)

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == [_REPLY, _NEW]
    assert "turn_stats" not in variants[0] and RECORD_META_KEY not in variants[0]
    assert variants[1]["turn_stats"] == _S2
    assert variants[1][RECORD_META_KEY] == _RECORD2


@pytest.mark.asyncio
async def test_a_reply_with_its_own_stats_fills_no_version(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "B", meta={"turn_stats": dict(_OWN_STATS)})
    row["variants"] = [{"content": "A", "ts": ""}, {"content": "B", "ts": ""}]
    row["variant_idx"] = 1
    slot.drain()

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == ["A", "B"]
    assert not any("turn_stats" in v for v in variants)


@pytest.mark.asyncio
async def test_a_version_with_stats_keeps_its_own(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    r2 = slot.append("assistant", _NEW)
    r2["variants"] = [
        {"content": _REPLY, "ts": "", "turn_stats": dict(_NOTE_STATS)},
        {"content": _NEW, "ts": "", "turn_stats": dict(_OWN_STATS)},
    ]
    r2["variant_idx"] = 1
    slot.append("inject", _BLOCK, "msg msg-inject")
    slot.append("assistant", _NOTE2, meta={"turn_stats": dict(_S2)})
    slot.drain()

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v.get("turn_stats") for v in variants] == [_NOTE_STATS, _OWN_STATS]


@pytest.mark.asyncio
async def test_an_ordinary_rerun_builds_the_same_version_as_before(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.drain()
    expected: dict = {}

    def _rerun(slot) -> None:
        expected.update(variant_from_row(_rerun_reply(slot, _NEW, {"turn_stats": dict(_S2)})))

    await _press_and_rerun(state, slot, _rerun)

    assert _transcript(slot) == [("user", _PROMPT), ("assistant", _NEW)]
    assert [v["content"] for v in slot.messages[-1]["variants"]] == [_REPLY, _NEW]
    assert slot.messages[-1]["variants"][-1] == expected


@pytest.mark.asyncio
async def test_a_press_that_names_another_row_changes_nothing(state):
    slot = state.get_or_create_slot("s1")
    _s1(slot)
    slot.drain()
    before = _transcript(slot)
    run_chat = AsyncMock()

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                f"/api/chat/slots/{slot.key}/regenerate",
                json={"mid": slot.messages[-1]["meta"]["mid"]},
            )
            body = await resp.json()

    assert resp.status == 409, body
    assert body == {
        "error": (
            "The chat and this page disagree about which reply is the newest. "
            "Check for a new reply or load earlier messages, then press Regenerate again."
        ),
        "code": "reply_moved",
    }
    assert _transcript(slot) == before
    run_chat.assert_not_called()


@pytest.mark.asyncio
async def test_regenerate_from_first_old_version_keeps_files_on_newest(state):
    files = [{"path": "notes.md", "before": "old", "after": "new"}]
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", _REPLY, meta={"file_changes": files})
    row["variants"] = [{"content": _REPLY}, {"content": _NEW}]
    row["variant_idx"] = 0
    slot.drain()

    status, body, _run_chat, variants, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert [v["content"] for v in variants] == [_REPLY, _NEW]
    assert "file_changes" not in variants[0]
    assert variants[1]["file_changes"] == files
    # Preparing a Regenerate never normalizes the live row before a swap commits.
    assert row["meta"]["file_changes"] == files
    assert not any("file_changes" in version for version in row["variants"])


@pytest.mark.asyncio
async def test_twenty_file_versions_share_one_turn_budget_and_keep_shown_text(state):
    from kiro_crew.dashboard.chat_runner import _MAX_TURN_SNAPSHOT_CHARS

    side = "x" * (_MAX_TURN_SNAPSHOT_CHARS // 2)
    versions = [
        {
            "content": f"v{i}",
            "file_changes": [{"path": f"file-{i}.txt", "before": side, "after": side + "y"}],
            "file_changes_omitted_files": i + 1,
        }
        for i in range(20)
    ]
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append(
        "assistant",
        "v0",
        meta={
            "file_changes": versions[0]["file_changes"],
            "file_changes_omitted_files": 1,
        },
    )
    row["variants"] = versions
    row["variant_idx"] = 0
    slot.drain()

    status, body, _run_chat, kept, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert len(kept) == 20
    assert kept[0]["file_changes"][0]["before"] == side
    assert [v["file_changes"][0]["path"] for v in kept] == [f"file-{i}.txt" for i in range(20)]
    assert [v["file_changes_omitted_files"] for v in kept] == list(range(1, 21))
    stored = sum(
        len(entry.get("path", "")) + len(entry.get("before", "")) + len(entry.get("after", ""))
        for version in kept
        for entry in version.get("file_changes", [])
    )
    shown = sum(
        len(entry.get("path", "")) + len(entry.get("before", "")) + len(entry.get("after", ""))
        for entry in kept[0]["file_changes"]
    )
    assert stored <= _MAX_TURN_SNAPSHOT_CHARS + shown


@pytest.mark.asyncio
async def test_file_versions_under_the_turn_budget_lose_nothing(state):
    versions = [
        {"content": "v0", "file_changes": [{"path": "a.txt", "before": "a", "after": "b"}]},
        {"content": "v1", "file_changes": [{"path": "b.txt", "before": "c", "after": "d"}]},
    ]
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v1", meta={"file_changes": versions[1]["file_changes"]})
    row["variants"] = versions
    row["variant_idx"] = 1
    slot.drain()

    status, body, _run_chat, kept, _armed = await _regenerate(state, slot)

    assert status == 200, body
    assert kept == versions


def test_the_version_cap_keeps_a_textless_shown_version_by_position():
    from kiro_crew.dashboard.chat_regenerate import _MAX_VARIANTS, _cap_keeping_shown

    shown = {"file_changes": [{"path": "shown.txt"}]}
    other_textless = {"file_changes": [{"path": "other.txt"}]}
    variants = [shown, other_textless, *({"content": f"v{i}"} for i in range(_MAX_VARIANTS))]

    kept = _cap_keeping_shown(variants, "", 0)

    assert len(kept) == _MAX_VARIANTS
    assert shown in kept
    assert other_textless not in kept


def test_variant_wire_rows_never_carry_file_texts():
    from kiro_crew.dashboard.chat_utils_display import _variant_for_emit

    shown = _variant_for_emit(
        {
            "content": "done",
            "file_changes": [{"path": "notes.md", "before": "old", "after": "new"}],
            "file_changes_omitted_files": 2,
        }
    )

    assert "file_changes" not in shown
    assert "file_changes_omitted_files" not in shown


@pytest.mark.asyncio
async def test_version_files_survive_store_restart_and_switch(state):
    from kiro_crew.dashboard.chat_persistence import (
        _rehydrate_slot_from_history,
        _save_slot_to_history,
    )

    old_files = [{"path": "old.txt", "before": "one", "after": "two"}]
    new_files = [{"path": "new.txt", "before": "three", "after": "four"}]
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", _NEW, meta={"file_changes": new_files})
    row["variants"] = [
        {"content": _REPLY, "file_changes": old_files},
        {"content": _NEW, "file_changes": new_files},
    ]
    row["variant_idx"] = 1
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.pop("s1")
    restored = _rehydrate_slot_from_history(state, "s1")
    assert restored is not None

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 0})

    assert resp.status == 200, await resp.text()
    assert restored.messages[-1]["meta"]["file_changes"] == old_files


def _version_file_chars(versions: list[dict]) -> int:
    return sum(
        len(entry.get("path", "")) + len(entry.get("before", "")) + len(entry.get("after", ""))
        for version in versions
        for entry in version.get("file_changes", [])
    )


def test_variant_budget_does_not_redact_on_the_event_loop(monkeypatch):
    from kiro_crew.dashboard.chat_utils_display import budget_variant_file_changes

    def refused_redaction(_value):
        raise AssertionError("budgeting must not redact")

    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_display._redact_value", refused_redaction)
    versions = [
        {"content": "v0", "file_changes": [{"path": "a.txt", "before": "a", "after": "b"}]},
        {"content": "v1", "file_changes": [{"path": "b.txt", "before": "c", "after": "d"}]},
    ]

    kept = budget_variant_file_changes(versions, 1)

    assert [version["file_changes"] for version in kept] == [
        version["file_changes"] for version in versions
    ]


@pytest.mark.asyncio
async def test_disk_loaded_variant_file_fields_are_redacted_before_budget(state):
    from kiro_crew.dashboard.chat_persistence import (
        _rehydrate_slot_from_history,
        _save_slot_to_history,
    )

    planted_secret = "Qh4Tm2Vx9KpRc/Z8Nw3Hd/" + "Jf1Lb5Gs0Ye9Ua2WkE"
    planted = "aws_secret_access_key=" + planted_secret
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v1")
    row["variants"] = [
        {
            "content": "v0",
            "file_changes": [{"path": "fake.txt", "before": planted, "after": "safe"}],
        },
        {"content": "v1"},
    ]
    row["variant_idx"] = 1
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.pop("s1")

    restored = _rehydrate_slot_from_history(state, "s1")

    assert restored is not None
    before = restored.messages[-1]["variants"][0]["file_changes"][0]["before"]
    assert planted_secret not in before
    assert "[REDACTED" in before


@pytest.mark.asyncio
async def test_switching_to_first_already_shown_old_version_shows_no_files(state):
    files = [
        {"path": "first.txt", "before": "one", "after": "two"},
        {"path": "second.txt", "before": "three", "after": "four"},
    ]
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v0", meta={"file_changes": files})
    row["variants"] = [{"content": "v0"}, {"content": "v1"}]
    row["variant_idx"] = 0
    slot.drain()

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 0})

    assert resp.status == 200, await resp.text()
    assert "file_changes" not in row.get("meta", {})
    assert "file_changes" not in row["variants"][0]
    assert row["variants"][1]["file_changes"] == files


@pytest.mark.asyncio
async def test_switching_from_first_to_second_old_version_shows_newest_files(state):
    files = [{"path": "newest.txt", "before": "one", "after": "two"}]
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v0", meta={"file_changes": files})
    row["variants"] = [{"content": "v0"}, {"content": "v1"}]
    row["variant_idx"] = 0
    slot.drain()

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 1})

    assert resp.status == 200, await resp.text()
    assert row["content"] == "v1"
    assert row["meta"]["file_changes"] == files
    assert "file_changes" not in row["variants"][0]
    assert row["variants"][1]["file_changes"] == files


@pytest.mark.asyncio
async def test_second_already_shown_old_version_keeps_its_visible_files(state):
    files = [{"path": "newest.txt", "before": "one", "after": "two"}]
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v1", meta={"file_changes": files})
    row["variants"] = [{"content": "v0"}, {"content": "v1"}]
    row["variant_idx"] = 1
    slot.drain()

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 1})

    assert resp.status == 200, await resp.text()
    assert row["content"] == "v1"
    assert row["meta"]["file_changes"] == files
    assert "file_changes" not in row["variants"][0]
    assert row["variants"][1]["file_changes"] == files


@pytest.mark.asyncio
async def test_empty_regenerate_of_first_old_version_leaves_live_row_unchanged(state):
    from copy import deepcopy

    files = [{"path": "newest.txt", "before": "one", "after": "two"}]
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v0", meta={"file_changes": files})
    row["variants"] = [{"content": "v0"}, {"content": "v1"}]
    row["variant_idx"] = 0
    slot.drain()
    before = deepcopy(row)
    from kiro_crew.dashboard import chat_runner

    async def _empty(*_args, **_kwargs):
        await chat_runner.settle_regenerate(state, slot)

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_empty):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/regenerate")
            await slot.task

    assert resp.status == 200, await resp.text()
    assert row == before


@pytest.mark.asyncio
async def test_switch_rebudgets_all_version_files_and_keeps_the_chosen_texts(state):
    from kiro_crew.dashboard.chat_runner import _MAX_TURN_SNAPSHOT_CHARS

    side = "x" * (_MAX_TURN_SNAPSHOT_CHARS // 2)

    def files(index: int) -> list[dict]:
        return [
            {
                "path": f"file-{index}.txt",
                "before": side,
                "after": side + "y",
            }
        ]

    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v0", meta={"file_changes": files(0)})
    row["variants"] = [
        {"content": "v0"},
        {"content": "v1", "file_changes": files(1)},
        {"content": "v2", "file_changes": files(2)},
    ]
    row["variant_idx"] = 0
    slot.drain()

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 1})

    assert resp.status == 200, await resp.text()
    versions = row["variants"]
    chosen_chars = _version_file_chars([versions[1]])
    assert _version_file_chars(versions) <= _MAX_TURN_SNAPSHOT_CHARS + chosen_chars
    assert versions[1]["file_changes"][0]["before"] == side
    assert versions[1]["file_changes"][0]["after"] == side + "y"
    assert row["meta"]["file_changes"][0]["path"] == "file-1.txt"


@pytest.mark.asyncio
async def test_refused_switch_restores_row_and_versions_exactly(state):
    from copy import deepcopy

    files = [{"path": "shown.txt", "before": "old", "after": "new"}]
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v0", meta={"file_changes": files})
    row["variants"] = [{"content": "v0"}, {"content": "v1", "file_changes": files}]
    row["variant_idx"] = 0
    slot.drain()
    before = deepcopy(row)

    refused = AsyncMock(return_value=False)
    with patch("kiro_crew.dashboard.chat_regenerate.save_slot_off_loop", new=refused):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 1})
            body = await resp.json()

    assert resp.status == 409, body
    assert body["code"] == "switch_variant_save_refused"
    assert row == before


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"{", b"[]"], ids=["malformed", "array"])
async def test_regenerate_rejects_invalid_json_bodies_without_changing_the_chat(state, body):
    from copy import deepcopy

    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.drain()
    before = deepcopy(slot.messages)
    run_chat = AsyncMock()

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/s1/regenerate",
                data=body,
                headers={"Content-Type": "application/json"},
            )
            result = await resp.json()
            await asyncio.sleep(0)

    assert resp.status == 400, result
    assert result == {"error": "invalid JSON", "code": "invalid_json"}
    assert slot.messages == before
    assert getattr(slot, "_regenerate_target", None) is None
    run_chat.assert_not_called()


@pytest.mark.asyncio
async def test_regenerate_without_a_body_still_runs(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.drain()
    run_chat = AsyncMock()

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/regenerate")
            await asyncio.sleep(0)

    assert resp.status == 200, await resp.text()
    run_chat.assert_called_once()


@pytest.mark.asyncio
async def test_regenerate_accepts_the_row_mid_after_a_variant_switch(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v1")
    row["variants"] = [{"content": "v0"}, {"content": "v1"}]
    row["variant_idx"] = 1
    slot.drain()

    async with TestClient(TestServer(_make_app(state))) as client:
        await _switch(client, slot, 0)
        pressed_mid = row["meta"]["mid"]
        run_chat = AsyncMock()
        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
            resp = await client.post(
                "/api/chat/slots/s1/regenerate",
                json={"mid": pressed_mid},
            )
            await asyncio.sleep(0)

    assert resp.status == 200, await resp.text()
    assert row["meta"]["mid"] == pressed_mid
    run_chat.assert_called_once()


@pytest.mark.asyncio
async def test_regenerate_accepts_the_new_row_mid_after_the_rerun_settles(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    slot.append("assistant", _REPLY)
    slot.drain()

    def _rerun(slot) -> None:
        _rerun_reply(slot, _NEW)

    await _press_and_rerun(state, slot, _rerun)
    new_row = slot.messages[-1]
    pressed_mid = new_row["meta"]["mid"]
    run_chat = AsyncMock()

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/s1/regenerate",
                json={"mid": pressed_mid},
            )
            await asyncio.sleep(0)

    assert resp.status == 200, await resp.text()
    assert new_row["meta"]["mid"] == pressed_mid
    run_chat.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [5, True], ids=["number", "true"])
async def test_a_version_side_that_is_not_text_still_restores(state, bad):
    from kiro_crew.dashboard.chat_persistence import (
        _rehydrate_slot_from_history,
        _save_slot_to_history,
    )

    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v1")
    row["variants"] = [
        {"content": "v0", "file_changes": [{"path": "a.txt", "before": bad, "after": bad}]},
        {"content": "v1", "file_changes": [{"path": "b.txt", "before": "old", "after": "new"}]},
    ]
    row["variant_idx"] = 1
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.pop("s1")

    restored = _rehydrate_slot_from_history(state, "s1")

    assert restored is not None
    entry = restored.messages[-1]["variants"][0]["file_changes"][0]
    assert (entry["path"], entry["before"], entry["after"]) == ("a.txt", "", "")


@pytest.mark.asyncio
async def test_a_switch_to_a_version_with_a_side_that_is_not_text_is_whole(state):
    files = [{"path": "shown.txt", "before": "old", "after": "new"}]
    slot = state.get_or_create_slot("s1")
    slot.append("user", _PROMPT)
    row = slot.append("assistant", "v1", meta={"file_changes": files})
    row["variants"] = [
        {
            "content": "v0",
            "file_changes": [
                {"path": "a.txt", "before": 5},
                {"path": "c.txt", "before": "x", "after": "y"},
            ],
        },
        {"content": "v1", "file_changes": files},
    ]
    row["variant_idx"] = 1
    slot.drain()

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 0})

    assert resp.status == 200, await resp.text()
    assert (row["content"], row["variant_idx"]) == ("v0", 0)
    assert {c["path"] for c in row["meta"]["file_changes"]} == {"a.txt", "c.txt"}
    version = {c["path"]: c for c in row["variants"][0]["file_changes"]}
    assert set(version) == {"a.txt", "c.txt"}
    assert version["a.txt"]["before"] == ""
    assert [c["path"] for c in row["variants"][1]["file_changes"]] == ["shown.txt"]
