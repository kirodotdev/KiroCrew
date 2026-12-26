"""A pinned lesson sent whole after a compaction, or mid-turn, stamps its store for Dreaming.

``retire_unused`` proposes retiring an experience that no injection receipt of its
store named for 30 days, unless an unreceipted stamp of the store falls in that span.
A pinned lesson is sent whole after every compaction (``compaction_send``) and right
after a mid-turn compaction (``midturn_text``). The compaction prompt leaves it out
of the ranked lessons block its receipt names (``exclude_keys``), and the mid-turn
steer has no receipt at all, so the send itself stamps the chat's store.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from test_pinned_memory import _KEY, _pin_now, world  # noqa: F401 -- the module's fixture

from kiro_crew import injection_receipts, memory_dream
from kiro_crew import pinned_memory as pm
from kiro_crew.memory_dream import Row
from kiro_crew.memory_dream_retire import HOLD_NO_COVERAGE, read_usage, retire_hold

FINDING = "When the flywheel canary stalls, re-run the gyroscope telemetry export first"
OTHER = "When the flywheel canary drifts, compare the gyroscope baselines before a rollback"


@pytest.fixture
def receipts(tmp_path, monkeypatch):
    folder = tmp_path / "injections"
    monkeypatch.setattr(injection_receipts, "_receipt_dir", lambda: folder)
    monkeypatch.setattr(memory_dream, "configured_mode", lambda: memory_dream.MODE_PROPOSE)
    return folder


def _stamps(folder) -> set[str]:
    root = folder / "unreceipted"
    return {p.name for p in root.iterdir()} if root.is_dir() else set()


def _pinned_finding(world, store: str = "") -> str:  # noqa: F811
    key = world.store(store).write_lesson(FINDING, applies="on_topic").key
    _pin_now(world, "directive", key, store)
    return key


def test_a_compaction_send_of_a_pinned_lesson_stamps_its_store(world, receipts):  # noqa: F811
    key = _pinned_finding(world)
    block, sent_whole = pm.compaction_send(_KEY)
    assert FINDING in block and key in sent_whole, "nothing was sent; the fixture is wrong"
    assert _stamps(receipts) == {"default"}


def test_a_midturn_send_of_a_pinned_lesson_stamps_its_store(world, receipts):  # noqa: F811
    _pinned_finding(world)
    pm.remember_render(_KEY, frozenset(pm.KINDS))
    assert FINDING in pm.midturn_text(_KEY)
    assert _stamps(receipts) == {"default"}


def test_a_bot_chat_stamps_its_own_store(world, receipts):  # noqa: F811
    world.chat_stores[_KEY] = "member-alice"
    _pinned_finding(world, "member-alice")
    block, _ = pm.compaction_send(_KEY)
    assert FINDING in block
    assert _stamps(receipts) == {"member-alice"}


def test_a_pinned_lesson_the_receipt_leaves_out_is_held_from_retire_unused(
    world, receipts  # noqa: F811
):
    store = world.store("")
    key = _pinned_finding(world)
    other = store.write_lesson(OTHER, applies="on_topic").key
    with injection_receipts.collect() as sink:
        block, sent = pm.compaction_send(_KEY)
        ranked = store.get_lessons_context("flywheel canary", background=True, exclude_keys=sent)
    assert FINDING in block and FINDING not in ranked and OTHER in ranked
    line = injection_receipts.build_line(
        sink,
        session_key=_KEY,
        turn_index=1,
        user_msg_id="",
        model="",
        agent="",
        phase="post_compaction",
        store="",
    )
    assert line is not None
    named = {i for kind in ("lessons", "findings", "turn_lessons") for i in line.get(kind, [])}
    assert named == {other}, "the receipt names the pinned lesson; the fixture is wrong"
    injection_receipts.write_line(line)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=60)).isoformat()
    # One shard from before the span: the receipts reach back far enough to judge use.
    (receipts / f"{(now - timedelta(days=40)).date().isoformat()}.jsonl").write_text(
        "", encoding="utf-8"
    )
    row = Row(
        key=key,
        value={"rule": FINDING, "applies": "on_topic", "category": "x", "negative": ""},
        source="consolidation",
        blob=None,
        updated_at=old,
        created_at=old,
    )
    usage = read_usage(receipts, "default", now)
    assert key not in usage.used
    assert retire_hold(row, usage, now) == HOLD_NO_COVERAGE
    assert retire_hold(row, read_usage(receipts, "never-pinned", now), now) is None


def test_a_send_with_only_a_pinned_fact_does_not_stamp(world, receipts):  # noqa: F811
    store = world.store("")
    assert store.set_semantic("user.target", "staging-2", 1.0, "user_explicit") is None
    _pin_now(world, "fact", "user.target")
    assert "staging-2" in pm.compaction_block(_KEY)
    assert _stamps(receipts) == set()


def test_a_pin_the_size_guard_left_out_does_not_stamp(world, receipts, monkeypatch):  # noqa: F811
    _pinned_finding(world)
    monkeypatch.setattr(pm, "HARD_CHARS", 5)
    block, sent = pm.compaction_send(_KEY)
    assert FINDING not in block and sent == frozenset()
    assert _stamps(receipts) == set()


def test_pinned_memory_off_does_not_stamp(world, receipts, monkeypatch):  # noqa: F811
    _pinned_finding(world)
    monkeypatch.setattr(pm, "configured_mode", lambda: pm.MODE_OFF)
    pm.remember_render(_KEY, frozenset(pm.KINDS))
    assert pm.compaction_send(_KEY) == ("", frozenset())
    assert pm.midturn_text(_KEY) == ""
    assert _stamps(receipts) == set()


def test_dreaming_off_does_not_stamp(world, receipts, monkeypatch):  # noqa: F811
    _pinned_finding(world)
    monkeypatch.setattr(memory_dream, "configured_mode", lambda: memory_dream.MODE_OFF)
    block, _ = pm.compaction_send(_KEY)
    assert FINDING in block
    assert _stamps(receipts) == set()


def test_a_failing_stamp_leaves_the_block_unchanged(world, receipts, monkeypatch):  # noqa: F811
    _pinned_finding(world)
    served = pm.compaction_send(_KEY)
    calls: list[object] = []

    def refuse(store):
        calls.append(store)
        raise RuntimeError("stamp failed")

    monkeypatch.setattr(injection_receipts, "stamp_unreceipted", refuse)
    assert pm.compaction_send(_KEY) == served
    assert len(calls) == 1
