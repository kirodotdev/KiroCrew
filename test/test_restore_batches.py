"""The startup restore sends the session list in paced batches while it runs."""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from open_slots_persistence_helpers import _seed_session

from kiro_crew.dashboard import channel_slots, chat_persistence, chat_trust_restart, mode_scope
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.testing.wait import async_wait_until, await_until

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

    def _publish() -> None:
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
    # The block's own push still goes out. The passes after the open tabs still add
    # chats, so it says the restore runs, with no count.
    assert len(frames) == 4
    assert tuple(frames[3]["slotsRestoring"]) == (0, 0)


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
        state.end_restore_progress()
        state._do_slots_broadcast()

    asyncio.run(_restore())
    # The unread dot of the missing chat keeps the list partial, but the restore is
    # through, so a page shows no loading note.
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


# --- When the lists stop saying the restore runs -------------------------------------


@pytest.fixture
def boot_state(monkeypatch, tmp_path) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    monkeypatch.setattr(srv.cautious_boot, "pause_before", AsyncMock(return_value=None))
    monkeypatch.setattr(srv.chat, "restore_recent_sessions_async", AsyncMock(return_value=0))
    monkeypatch.setattr(channel_slots, "RECONCILE_INTERVAL_SECS", 3600)  # flake-ok: never elapses
    # A tab that could not be read keeps ``slotsPartial`` on after the restore.
    state.unrestored_slot_keys = {"chat-2-unreadable"}
    return state


def _boot_cfg(*, surface_channel_sessions: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        dashboard=SimpleNamespace(
            restore_window_minutes=30,
            restore_sessions=True,
            idle_slot_sweep_days=0,
            surface_channel_sessions=surface_channel_sessions,
        )
    )


def _restoring_of(frames: list[dict]) -> list:
    return [f.get("slotsRestoring") for f in frames]


async def _stop(state) -> None:
    task = state._channel_slot_reconciler
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


def test_a_list_sent_before_the_registry_is_read_says_the_restore_runs(boot_state, monkeypatch):
    frames = _slot_frames(boot_state, monkeypatch)
    boot_state.begin_slot_list_rebuild()
    boot_state._do_slots_broadcast()
    assert frames[-1]["slotsPartial"] is True
    assert tuple(frames[-1]["slotsRestoring"]) == (0, 0)


async def _boot_until_first_pass(state, monkeypatch, first_pass) -> list[dict]:
    """Run the restore with *first_pass* as the channel listing; return the lists sent after.

    Only the listing is replaced, so the reconciler's own pass handles what it returns.
    """
    frames = _slot_frames(state, monkeypatch)
    seen: list = []
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _open(st, **_k) -> int:
        seen.append(st.restore_progress)
        return 0

    async def _listing(st, _window):
        seen.append(st.restore_progress)
        entered.set()
        await release.wait()
        return first_pass()

    monkeypatch.setattr(srv.chat, "restore_open_slots_async", _open)
    monkeypatch.setattr(channel_slots, "_reconcile_with_status", _listing)
    state.begin_slot_list_rebuild()
    try:
        await srv._restore_dashboard_sessions(state, _boot_cfg())
        await await_until(entered, what="first channel pass")
        # Between the open tabs and the first channel pass: still restoring, no count.
        assert seen == [(0, 0), (0, 0)]
        state._do_slots_broadcast()
        assert tuple(frames[-1]["slotsRestoring"]) == (0, 0)
        sent = len(frames)
        release.set()
        await async_wait_until(lambda: state.restore_progress is None)
        return frames[sent:]
    finally:
        await _stop(state)


@pytest.mark.asyncio
async def test_a_partial_first_channel_pass_ends_the_restore(boot_state, monkeypatch):
    after = await _boot_until_first_pass(boot_state, monkeypatch, lambda: (0, False))
    # The list that says so goes out though no row changed; the tab still keeps it partial.
    assert after, "no list went out after the restore ended"
    assert after[-1]["slotsPartial"] is True
    assert after[-1].get("slotsRestoring") is None


@pytest.mark.asyncio
async def test_a_first_channel_pass_that_raises_ends_the_restore(boot_state, monkeypatch):
    def _raises():
        raise RuntimeError("cannot list channel sessions")

    after = await _boot_until_first_pass(boot_state, monkeypatch, _raises)
    assert after, "no list went out after the restore ended"
    assert after[-1]["slotsPartial"] is True
    assert after[-1].get("slotsRestoring") is None


@pytest.mark.asyncio
async def test_later_channel_passes_leave_the_restore_ended(boot_state, monkeypatch):
    passes: list = []

    async def _pass(st, _window) -> bool:
        passes.append(st.restore_progress)
        return False

    monkeypatch.setattr(srv.chat, "restore_open_slots_async", AsyncMock(return_value=0))
    monkeypatch.setattr(channel_slots, "_reconcile_pass", _pass)
    monkeypatch.setattr(channel_slots, "RECONCILE_INTERVAL_SECS", 0)
    boot_state.begin_slot_list_rebuild()
    try:
        await srv._restore_dashboard_sessions(boot_state, _boot_cfg())
        await async_wait_until(lambda: len(passes) >= 3)
    finally:
        await _stop(boot_state)
    assert passes[0] == (0, 0)
    assert passes[1:] == [None] * len(passes[1:])


@pytest.mark.asyncio
async def test_without_channel_surfacing_the_restore_ends_with_its_own_pass(
    boot_state, monkeypatch
):
    frames = _slot_frames(boot_state, monkeypatch)
    monkeypatch.setattr(srv.chat, "restore_open_slots_async", AsyncMock(return_value=0))
    boot_state.begin_slot_list_rebuild()
    await srv._restore_dashboard_sessions(boot_state, _boot_cfg(surface_channel_sessions=False))
    assert boot_state.restore_progress is None
    assert boot_state._channel_slot_reconciler is None
    assert frames and frames[-1]["slotsPartial"] is True
    assert frames[-1].get("slotsRestoring") is None


@pytest.mark.asyncio
async def test_a_restore_that_raises_ends_the_restore(boot_state, monkeypatch):
    monkeypatch.setattr(
        srv.chat, "restore_open_slots_async", AsyncMock(side_effect=RuntimeError("died"))
    )
    boot_state.begin_slot_list_rebuild()
    with pytest.raises(RuntimeError):
        await srv._restore_dashboard_sessions(boot_state, _boot_cfg())
    assert boot_state.restore_progress is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_all_chats_is_refused_from_the_first_listed_chat_to_the_end_of_the_restore(
    tmp_path, monkeypatch, fails
):
    state = _restoring_state(tmp_path, monkeypatch)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(srv.cautious_boot, "pause_before", AsyncMock(return_value=None))
    chats_and_running: list[tuple[int, bool]] = []
    answers: list[tuple[int, str]] = []

    def _publish() -> bool:
        chats_and_running.append((len(state._slots), chat_trust_restart.restore_running(state)))
        return False  # tried again at the next chat, so every chat is seen

    async def _recent(st, *_a, **_k) -> int:
        answer = await mode_scope._press_all_chats(st, "trust", None, None)
        answers.append((answer.status, json.loads(answer.text).get("code", "")))
        if fails:
            raise RuntimeError("died")
        return 0

    monkeypatch.setattr(state, "publish_restored_slots", _publish)
    monkeypatch.setattr(srv.chat, "restore_recent_sessions_async", _recent)
    chat_trust_restart.expect_record(state)
    state.begin_slot_list_rebuild()
    with pytest.raises(RuntimeError) if fails else contextlib.nullcontext():
        await srv._restore_dashboard_sessions(state, _boot_cfg(surface_channel_sessions=False))

    assert chats_and_running == [(1, True), (2, True), (3, True)]
    assert answers == [(409, "chats_loading")]
    assert not any(slot._trust for slot in state._slots.values())
    assert chat_trust_restart.restore_running(state) is False


def test_a_call_outside_the_restore_names_no_restore(tmp_path, monkeypatch):
    state = _restoring_state(tmp_path, monkeypatch)
    asyncio.run(chat_persistence.restore_open_slots_async(state))
    assert state.restore_progress is None
