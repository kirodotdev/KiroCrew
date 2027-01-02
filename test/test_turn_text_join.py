"""A turn that reads its text in joined pieces does what it does piece by piece.

The turns run against a real ACP session (``engine_wire_turn``) on virtual time, so the join
in the session's frame queue (``acp.text_join``) is the production one. The joiner itself is
tested in ``test_acp_text_join``; here are the budget of a reply of 100 pieces, the text that
waits when a turn stops, and one turn run both ways (``KIROCREW_TEXT_JOIN=0``): whatever reads
the text must not depend on where it is cut.
"""

from __future__ import annotations

import random
from collections import Counter
from typing import Any

import pytest
from engine_wire_turn import (
    Answered,
    Dies,
    Ends,
    EngineTurn,
    Fails,
    Meanwhile,
    Tab,
    ask,
    reach_tabs,
    say,
    think,
    tool_call,
    tool_end,
)
from turn_harness import APPROVED, Do, TurnContext, TurnRecord, TurnScript, Wait, run_turn

from kiro_crew.acp.text_join import JOIN_SECS, TEXT_JOIN_ENV
from kiro_crew.dashboard import chat_persistence
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.synthetic_credentials import github_classic

KEY = "chat-1"
#: How a model writes: groups of this many pieces, this far apart.
_GROUP = 8
_BETWEEN_PIECES = JOIN_SECS / 20
_BETWEEN_GROUPS = JOIN_SECS * 30


def _words(first: int, last: int) -> str:
    return "".join(f"w{i} " for i in range(first, last))


def _groups(first: int, last: int) -> list[Any]:
    """The engine writes the words *first* up to *last*, a piece each, as a model does."""
    steps: list[Any] = []
    for i in range(first, last):
        steps += [say(f"w{i} "), Wait(_BETWEEN_PIECES)]
        if (i - first + 1) % _GROUP == 0:
            steps.append(Wait(_BETWEEN_GROUPS))
    return steps


async def _turn(*steps: Any, **rest: Any) -> TurnRecord:
    return await run_turn(TurnScript(events=steps, provider=EngineTurn, **rest))


def _rows(record: TurnRecord) -> list[tuple[str, str]]:
    return [(row["role"], row["content"]) for row in record.history_rows]


# ── the budget ───────────────────────────────────────────────────────────────

#: What a turn sends beside its text, however long the reply is. A heartbeat is not in it:
#: how many there are depends on the wall clock.
_BESIDES = {
    "activity_event": 3,
    "refresh": 2,
    "chat_status": 1,
    "chat_message": 1,
    "context_usage": 1,
    "chat.turn.completed": 1,
    "chat_done": 1,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [False, True], ids=["nobody shows it", "a tab shows it"])
async def test_the_budget_of_a_reply_of_100_pieces(monkeypatch, shown: bool) -> None:
    rows: Counter[str] = Counter()
    saves: list[Any] = []
    append, save = _ChatSlot.append, chat_persistence._save_slot_to_history

    def counted_append(slot: Any, role: str, *args: Any, **kwargs: Any) -> Any:
        rows[role] += 1
        return append(slot, role, *args, **kwargs)

    def counted_save(*args: Any, **kwargs: Any) -> Any:
        saves.append(args)
        return save(*args, **kwargs)

    monkeypatch.setattr(_ChatSlot, "append", counted_append)
    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", counted_save)
    tab = Tab()

    def connect(ctx: TurnContext) -> None:
        reach_tabs(ctx)
        tab.connects(ctx.state).shows(ctx.state, *([KEY] if shown else []))

    record = await _turn(*_groups(0, 100), setup=connect)
    frames = Counter(frame.kind for frame in record.ws_frames if frame.kind != "heartbeat")
    groups = [_words(at, min(at + _GROUP, 100)) for at in range(0, 100, _GROUP)]
    assert [frame.payload["content"] for frame in record.frames("chat_chunk")] == groups
    assert rows == {"user": 1, "chunk": len(groups), "assistant": 1, "done": 1}
    assert frames == {**_BESIDES, "chat_chunk": len(groups)}
    assert len(saves) == 2  # the person's message, and the whole turn at its end
    # A tab that shows something else gets one word about the chat and none of its text.
    assert [chunk["content"] for chunk in tab.frames("chat_chunk")] == (groups if shown else [])
    assert len(tab.frames("chat_phase")) == (0 if shown else 1)
    assert _rows(record) == [("user", "hello"), ("assistant", _words(0, 100))]


# ── a turn that stops while text waits ───────────────────────────────────────


async def _stops_the_session(ctx: TurnContext) -> None:
    await ctx.provider.session.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("groups", [0, 2], ids=["at its first text", "later"])
@pytest.mark.parametrize(
    "stop",
    [
        Ends(),
        Fails(),
        Dies(),
        Do(lambda ctx: ctx.slot.task.cancel()),
        Meanwhile(_stops_the_session),
    ],
    ids=["it ends", "it fails", "the engine dies", "the turn is cancelled", "the session is"],
)
async def test_a_turn_that_stops_while_text_waits_keeps_it(stop: Any, groups: int) -> None:
    last = groups * _GROUP + 3
    record = await _turn(*_groups(0, last), stop)
    # The stop came before the last three pieces were due.
    assert _rows(record)[1] == ("assistant", _words(0, last))
    assert len(record.frames("chat_chunk")) == groups + 1


# ── a whole turn, both ways ──────────────────────────────────────────────────


def _told(record: TurnRecord) -> list[list[Any]]:
    """The frames in order, a stream between two others as one entry with its whole text."""
    told: list[list[Any]] = []
    for frame in record.ws_frames:
        if frame.kind == "heartbeat":  # sent by the real clock
            continue
        streams = frame.kind in ("chat_chunk", "chat_thinking")
        if streams and told and told[-1][0] == frame.kind:
            told[-1][1] += frame.payload["content"]
        else:
            told.append([frame.kind, frame.payload["content"] if streams else None])
    return told


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(4))
async def test_a_turn_does_the_same_piece_by_piece(seed: int, monkeypatch) -> None:
    """The reply holds a credential, Markdown and other scripts, cut at random places."""
    rng = random.Random(seed)

    def writes(message: str) -> list[Any]:
        steps, left = [], f"so **two** `three` {github_classic()} 日本語 🙂 \n\n- four " * 3
        while left:
            cut = rng.randint(1, 12)
            steps += [say(left[:cut], message), Wait(rng.choice((0, _BETWEEN_PIECES, JOIN_SECS)))]
            left = left[cut:]
        return steps

    steps = [think("hm "), think("well "), *writes("m-1"), tool_call("c-1"), ask(7, "c-1")]
    steps += [Answered(7), tool_end("c-1"), *writes("m-2"), *writes("m-3")]
    joined = await _turn(*steps, answers={"7": APPROVED})
    monkeypatch.setenv(TEXT_JOIN_ENV, "0")
    alone = await _turn(*steps, answers={"7": APPROVED})
    assert _rows(joined) == _rows(alone)
    assert _told(joined) == _told(alone)
    assert [(c.name, c.args) for c in joined.provider_calls] == [
        (c.name, c.args) for c in alone.provider_calls
    ]
    assert len(joined.frames("chat_chunk")) < len(alone.frames("chat_chunk"))
