"""A lesson shown through its trigger's notice stamps its store for Dreaming.

``retire_unused`` proposes retiring an experience that no injection receipt of its
store named for 30 days, unless an unreceipted stamp of the store falls in that span.
With ``memory.lesson_triggers: enforce`` a lesson that carries a trigger is steered
into the turn at a matching tool call. A steer has no receipt, so a notice that was
delivered stamps the store the session reads its lessons from.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from kiro_crew import injection_receipts
from kiro_crew import lesson_triggers as lt
from kiro_crew import lesson_triggers_runtime as ltr
from kiro_crew import memory_dream
from kiro_crew.dashboard import chat_runner as gate
from kiro_crew.memory_dream import Row
from kiro_crew.memory_dream_retire import HOLD_NO_COVERAGE, read_usage, retire_hold

KEY = "lesson.k1"
RULE = "When the build log is long, keep stderr in its own file beside it"


@pytest.fixture
def receipts(tmp_path, monkeypatch):
    folder = tmp_path / "injections"
    monkeypatch.setattr(injection_receipts, "_receipt_dir", lambda: folder)
    monkeypatch.setattr(memory_dream, "configured_mode", lambda: memory_dream.MODE_PROPOSE)
    return folder


def _stamps(folder) -> set[str]:
    root = folder / "unreceipted"
    return {p.name for p in root.iterdir()} if root.is_dir() else set()


async def _shell_call(
    monkeypatch,
    *,
    store: str = "",
    mode: str = ltr.MODE_ENFORCE,
    can_steer: bool = True,
    sent: bool = True,
    command: str = "make 2>&1",
) -> list[str]:
    """Run the lesson check for one shell call; the notices the client was steered with."""
    lessons = [(KEY, RULE, {"trigger": {"tool": "shell", "command": "2>&1"}})]
    monkeypatch.setattr(ltr, "configured_mode", lambda: mode)
    monkeypatch.setattr(ltr, "triggered_lessons", lambda vector_store: lessons)
    monkeypatch.setattr(ltr, "record", lambda vector_store, decision: None)
    monkeypatch.setattr(gate, "_session_lesson_store", lambda state, key: (store, object()))
    lt.WARN_LEDGER.clear()
    steered: list[str] = []

    async def _steer(text, origin=None):
        steered.append(text)
        return sent

    client = SimpleNamespace(supports_refusal_steer=can_steer, steer=_steer)
    turn = SimpleNamespace(session_key="s1", slot=SimpleNamespace(), state=None, client=client)
    event = SimpleNamespace(
        title="make",
        tool_name="shell",
        mcp_server_name="",
        harness_tool_id="",
        raw_tool_params=None,
        tool_input='{"command": "%s"}' % command,
    )
    await gate._lesson_triggers_advise(turn, event)
    return steered


@pytest.mark.asyncio
async def test_a_delivered_trigger_notice_stamps_the_chats_store(monkeypatch, receipts):
    steered = await _shell_call(monkeypatch)
    assert len(steered) == 1 and RULE in steered[0], "no notice was sent; the fixture is wrong"
    assert _stamps(receipts) == {"default"}


@pytest.mark.asyncio
async def test_a_bot_chat_stamps_its_own_store(monkeypatch, receipts):
    steered = await _shell_call(monkeypatch, store="member-alice")
    assert len(steered) == 1 and RULE in steered[0]
    assert _stamps(receipts) == {"member-alice"}


@pytest.mark.asyncio
async def test_a_lesson_shown_by_its_trigger_is_held_from_retire_unused(monkeypatch, receipts):
    await _shell_call(monkeypatch)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=60)).isoformat()
    receipts.mkdir(parents=True, exist_ok=True)
    # One shard from before the span: the receipts reach back far enough to judge use.
    (receipts / f"{(now - timedelta(days=40)).date().isoformat()}.jsonl").write_text(
        "", encoding="utf-8"
    )
    row = Row(
        key=KEY,
        value={"rule": RULE, "applies": "on_topic", "category": "x", "negative": ""},
        source="consolidation",
        blob=None,
        updated_at=old,
        created_at=old,
    )
    usage = read_usage(receipts, "default", now)
    assert KEY not in usage.used, "a receipt names the lesson; the fixture is wrong"
    assert retire_hold(row, usage, now) == HOLD_NO_COVERAGE
    assert retire_hold(row, read_usage(receipts, "never-steered", now), now) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("can_steer, sent", [(False, False), (True, False)])
async def test_a_notice_that_is_not_delivered_does_not_stamp(
    monkeypatch, receipts, can_steer, sent
):
    steered = await _shell_call(monkeypatch, can_steer=can_steer, sent=sent)
    assert bool(steered) == can_steer
    assert _stamps(receipts) == set()


@pytest.mark.asyncio
async def test_a_call_no_trigger_matches_does_not_stamp(monkeypatch, receipts):
    assert await _shell_call(monkeypatch, command="make") == []
    assert _stamps(receipts) == set()


@pytest.mark.asyncio
async def test_shadow_mode_shows_nothing_and_does_not_stamp(monkeypatch, receipts):
    assert await _shell_call(monkeypatch, mode=ltr.MODE_SHADOW) == []
    assert _stamps(receipts) == set()


@pytest.mark.asyncio
async def test_dreaming_off_does_not_stamp(monkeypatch, receipts):
    monkeypatch.setattr(memory_dream, "configured_mode", lambda: memory_dream.MODE_OFF)
    steered = await _shell_call(monkeypatch)
    assert len(steered) == 1 and RULE in steered[0]
    assert _stamps(receipts) == set()


@pytest.mark.asyncio
async def test_a_failing_stamp_leaves_the_notice_delivered_and_the_lesson_shown(
    monkeypatch, receipts
):
    calls: list[object] = []

    def refuse(store):
        calls.append(store)
        raise RuntimeError("stamp failed")

    monkeypatch.setattr(injection_receipts, "stamp_unreceipted", refuse)
    steered = await _shell_call(monkeypatch)
    assert len(steered) == 1 and RULE in steered[0]
    assert calls == [None]
    assert lt.WARN_LEDGER.first("s1", KEY) is False
