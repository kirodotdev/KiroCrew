"""The startup restore sends the session list in paced batches while it runs."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from chat_test_helpers import _make_state
from open_slots_persistence_helpers import _seed_session

from kiro_crew.dashboard import chat_persistence

NAMES = ["chat-1-a", "chat-2-b", "chat-9-c"]


def _restoring_state(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    for name in NAMES:
        _seed_session(seed, name)
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": NAMES, "focus": NAMES[0]}))
    return _make_state(tmp_path / "sessions")


def _slot_frames(state, monkeypatch) -> list[dict]:
    frames: list[dict] = []

    def _record(note):
        if note.get("_type") == "slots":
            frames.append(note)

    monkeypatch.setattr(state, "_broadcast", _record)
    return frames


def _keys(frame: dict) -> list[str]:
    return [row["key"] for row in json.loads(frame["slots"])]


def test_each_restored_chat_can_be_sent_with_the_count(tmp_path, monkeypatch):
    state = _restoring_state(tmp_path, monkeypatch)
    frames = _slot_frames(state, monkeypatch)
    counters: list[int] = []

    async def _publish(_key: str) -> None:
        assert state.publish_restored_slots() is True
        counters.append(state._slot_counter)

    async def _restore() -> None:
        state.begin_slot_list_rebuild()
        with state.suspend_slots_push():
            await chat_persistence.restore_open_slots_async(state, on_restored=_publish)

    asyncio.run(_restore())

    sent = frames[:3]
    assert [len(_keys(f)) for f in sent] == [1, 2, 3]
    assert _keys(sent[0]) == [NAMES[0]]
    assert [tuple(f["slotsRestoring"]) for f in sent] == [(1, 3), (2, 3), (3, 3)]
    assert all(f["slotsPartial"] is True for f in sent)
    # The first list already counts past the tab still owed: a chat made now cannot
    # take its number.
    assert counters[0] >= 9
    # The block's own push still goes out, and names no count.
    assert len(frames) == 4
    assert frames[3].get("slotsRestoring") is None


def test_a_chat_that_cannot_be_read_does_not_keep_the_restore_open(tmp_path, monkeypatch):
    state = _restoring_state(tmp_path, monkeypatch)
    frames = _slot_frames(state, monkeypatch)
    real = chat_persistence._apply_restored_open_slot

    def _apply(state, key, **kwargs):
        if key == NAMES[-1]:
            raise OSError("unreadable")
        return real(state, key, **kwargs)

    monkeypatch.setattr(chat_persistence, "_apply_restored_open_slot", _apply)

    async def _restore() -> None:
        state.begin_slot_list_rebuild()
        with state.suspend_slots_push():
            await chat_persistence.restore_open_slots_async(state)
        state.replace_channel_slot_holds((), hold_channels=False)
        state.finish_slot_list_rebuild()
        state._do_slots_broadcast()

    asyncio.run(_restore())
    # The unread dot of the missing chat keeps the list partial. The channel hold is off,
    # and a page shows its loading note only while that hold is on.
    last = frames[-1]
    assert _keys(last) == NAMES[:2]
    assert last["slotsPartial"] is True
    assert last["slotsHeldKeys"] == [NAMES[-1]]
    assert not last.get("slotsHoldChannels")
    assert last.get("slotsRestoring") is None


def test_another_open_block_holds_the_batch(tmp_path, monkeypatch):
    # A create or fork in flight holds a half-built slot in its own block.
    state = _restoring_state(tmp_path, monkeypatch)
    frames = _slot_frames(state, monkeypatch)
    assert state.publish_restored_slots() is False
    with state.suspend_slots_push():
        with state.suspend_slots_push():
            assert state.publish_restored_slots() is False
        assert frames == []
        assert state.publish_restored_slots() is True
    assert len(frames) == 1


def _paced(monkeypatch, *, build_s: float, chats: int, chat_s: float) -> list[float]:
    """When the list goes out, for *chats* chats that each take *chat_s* to restore."""
    from kiro_crew.dashboard import restore_batches

    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(restore_batches, "time", SimpleNamespace(monotonic=lambda: clock.now))
    sent: list[float] = []

    def _send() -> bool:
        sent.append(clock.now)
        clock.now += build_s
        return True

    publish = restore_batches.restored_slots_publisher(
        SimpleNamespace(publish_restored_slots=_send)  # type: ignore[arg-type]
    )
    for _ in range(chats):
        clock.now += chat_s
        publish()
    return sent


def test_the_first_chat_is_sent_at_once_and_later_lists_go_farther_apart(monkeypatch):
    sent = _paced(monkeypatch, build_s=0.0, chats=240, chat_s=0.25)
    assert sent == [0.25, 2.25, 6.25, 14.25, 29.25, 44.25, 59.25]


def test_a_list_that_is_slow_to_build_is_sent_less_often(monkeypatch):
    from kiro_crew.dashboard import restore_batches

    sent = _paced(monkeypatch, build_s=1.0, chats=400, chat_s=0.25)
    # 400 chats take 100 s to restore; the lists add no more than a twentieth.
    assert len(sent) * 1.0 <= 100 / restore_batches.COST_FACTOR + 1.0


def test_a_batch_that_could_not_go_is_tried_at_the_next_chat():
    from kiro_crew.dashboard import restore_batches

    answers = iter([False, True])
    calls: list[bool] = []

    def _send() -> bool:
        calls.append(next(answers))
        return calls[-1]

    publish = restore_batches.restored_slots_publisher(
        SimpleNamespace(publish_restored_slots=_send)  # type: ignore[arg-type]
    )
    publish()
    publish()
    publish()
    assert calls == [False, True]
