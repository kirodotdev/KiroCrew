"""A gateway restart while the session tree is still being read.

The seed reads every log's opening record, then reads whole logs. The restore waits only
for the first half, so there is a window in which chats are listed and the tree is not
seeded. These tests hold the seed inside that window, with events and no clock, and pin
what a creator, a stranger and a turn get there, and what a seed with no checkpoint
leaves on disk for the next boot.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from chat_test_helpers import _make_state
from crew_log_drain import assert_drained

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog, emit
from kiro_crew.crew_log import session_tree as stp_session_tree
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import session_tree_projection_seed as seed
from kiro_crew.crew_log import store_retention
from kiro_crew.crew_log.session_tree import SessionTree
from kiro_crew.crew_log.session_tree_projection import SessionTreeProjection
from kiro_crew.crew_log.store_paths import crew_log_root
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.session_ledger import _store_name

GATEWAY = "gateway"
#: Bounds every wait on another thread; a healthy run never comes near it.
WAIT_SECS = 30.0


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    _floor_monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: type("_NoPool", (), {"submit": staticmethod(lambda *a, **k: None)}),
    )
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    stp.reset_for_tests()
    yield
    stp.reset_for_tests()
    emit.reset_caches()


class _HeldRead:
    """Holds the seed at its first whole-log read, after every opening record is read."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.reached = threading.Event()
        self.go_on = threading.Event()
        real = seed._read_unit

        def held(*args: Any) -> Any:
            self.reached.set()
            assert self.go_on.wait(WAIT_SECS), "the held read was never released"
            return real(*args)

        monkeypatch.setattr(seed, "_read_unit", held)

    def finish(self) -> None:
        self.go_on.set()
        stp.projection().ensure_seeded()


@pytest.fixture
def held_read(monkeypatch: pytest.MonkeyPatch) -> Iterator[_HeldRead]:
    held = _HeldRead(monkeypatch)
    yield held
    held.finish()


def _open(sid: str, slot: str, parent: str = "") -> None:
    emit.on_session_opened(
        sid, agent="kirocrew", slot=slot, model="auto", cwd="/w", owner="o", parent_slot=parent
    )


def _gateway_restarts() -> None:
    assert_drained()
    stp.reset_for_tests()
    emit.reset_caches()


def _restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claims: dict[str, str]) -> Any:
    """A state restored from one saved chat per *claims* entry, ``{slot: created_by}``."""
    from kiro_crew.config.paths import config_dir
    from kiro_crew.dashboard.chat import restore_open_slots

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    history = tmp_path / "history"
    history.mkdir()
    for slot, creator in claims.items():
        meta = {"_type": "metadata", "title": slot, **({"created_by": creator} if creator else {})}
        (history / f"dashboard_{slot}.jsonl").write_text(
            json.dumps(meta) + "\n" + json.dumps({"role": "user", "content": "task"}) + "\n",
            encoding="utf-8",
        )
    (config_dir() / "open_slots.json").write_text(
        json.dumps({"keys": list(claims), "ts": 0.0}), encoding="utf-8"
    )
    state = _make_state(history)
    assert restore_open_slots(state) == len(claims)
    return state


def _end_wait(state: Any, caller: str, target: str) -> dict[str, Any]:
    key = slot_history_key(state._slots[caller])
    return asyncio.run(sc.end_wait_target(state, caller_session_key=key, target=target))


def _refusal(state: Any, caller: str, target: str) -> tuple[str, int]:
    with pytest.raises(sc.SessionControlError) as exc:
        _end_wait(state, caller, target)
    return exc.value.code, exc.value.status


# ── the restore waits for the opening records only ─────────────────────────


def test_a_restore_returns_with_its_creators_while_whole_logs_are_still_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    _open("s-l", "chat-l")
    _open("s-w", "chat-w", parent="chat-l")
    _gateway_restarts()

    state = _restore(tmp_path, monkeypatch, {"chat-l": "", "chat-w": "chat-l"})

    assert not stp.projection().seeded, "the restore waited for the whole read"
    assert state._slots["chat-w"]._created_by == "chat-l"
    assert _end_wait(state, "chat-l", "chat-w")["ok"] is True


def test_the_wait_ends_when_the_read_fails_before_the_opening_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("the store is gone")

    monkeypatch.setattr(SessionTreeProjection, "_replay_tail", broken)
    monkeypatch.setattr(SessionTreeProjection, "_arm_seed_retry", lambda *_a: None)
    done = threading.Event()
    waiter = threading.Thread(
        target=lambda: (stp.projection().ensure_creators(), done.set()), daemon=True
    )
    waiter.start()
    assert done.wait(WAIT_SECS), "a restore hung on a read that failed"
    assert stp.creator_of("chat-w") == ""


def test_with_no_thread_to_be_had_the_restore_reads_the_tree_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _open("s-l", "chat-l")
    _open("s-w", "chat-w", parent="chat-l")
    _gateway_restarts()

    class _NoThread(threading.Thread):
        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(seed.threading, "Thread", _NoThread)
    stp.projection().ensure_creators()
    assert stp.projection().seeded
    assert stp.creator_of("chat-w") == "chat-l"


# ── what a caller hears in the window ──────────────────────────────────────


def test_a_creator_hears_still_loading_and_then_reaches_its_own_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    """``chat-w`` never ran a turn, so only its creator's log names who made it. ``chat-x``
    claims the same creator in its own file and no log backs that; ``chat-s`` is a
    stranger to both."""
    _open("s-l", "chat-l")
    emit.on_session_spawned("s-l", creator_slot="chat-l", child_slot="chat-w")
    _gateway_restarts()
    state = _restore(
        tmp_path,
        monkeypatch,
        {"chat-l": "", "chat-s": "", "chat-w": "chat-l", "chat-x": "chat-l"},
    )

    assert _refusal(state, "chat-l", "chat-w") == ("tree_not_ready", 409)
    assert _refusal(state, "chat-l", "chat-x") == ("tree_not_ready", 409)
    assert _refusal(state, "chat-s", "chat-w") == ("not_creator", 403)

    held_read.finish()
    sc.reconfirm_restored_creators(state)

    assert _end_wait(state, "chat-l", "chat-w")["ok"] is True
    assert _refusal(state, "chat-l", "chat-x") == ("not_creator", 403)
    assert _refusal(state, "chat-s", "chat-w") == ("not_creator", 403)


def test_a_false_creator_named_over_a_recorded_one_is_refused_before_and_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    """The saved file says ``chat-s`` made ``chat-w``; the crew log says ``chat-l`` did."""
    _open("s-l", "chat-l")
    _open("s-w", "chat-w", parent="chat-l")
    _gateway_restarts()
    state = _restore(tmp_path, monkeypatch, {"chat-s": "", "chat-w": "chat-s"})

    assert state._slots["chat-w"]._created_by == sc.UNVERIFIED_CREATOR
    assert _refusal(state, "chat-s", "chat-w")[0] in ("tree_not_ready", "not_creator")

    held_read.finish()
    assert sc.reconfirm_restored_creators(state) == 0
    assert _refusal(state, "chat-s", "chat-w") == ("not_creator", 403)


def test_a_fenced_caller_hears_still_loading_from_the_shared_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    """The gate behind read, send, stop and close, for a caller held to its own sessions."""
    _open("s-l", "chat-l")
    emit.on_session_spawned("s-l", creator_slot="chat-l", child_slot="chat-w")
    _gateway_restarts()
    state = _restore(tmp_path, monkeypatch, {"chat-l": "", "chat-w": "chat-l"})
    # Any creator of its own holds a caller to the sessions it created.
    state._slots["chat-l"]._created_by = "chat-top"

    def read() -> Any:
        return sc.authorize_target(
            state,
            caller_session_key=slot_history_key(state._slots["chat-l"]),
            target="chat-w",
            operation="read",
        )

    with pytest.raises(sc.SessionControlError) as exc:
        read()
    assert (exc.value.code, exc.value.status) == ("tree_not_ready", 409)
    assert "retry" in exc.value.message

    held_read.finish()
    sc.reconfirm_restored_creators(state)
    assert read() is state._slots["chat-w"]


def test_no_ownership_check_of_a_call_says_not_yours_in_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    """Every call with an ownership check of its own, beside the shared gate."""
    from kiro_crew.dashboard import session_control_queue as queue
    from kiro_crew.dashboard import session_control_run_queued as run_queued
    from kiro_crew.dashboard.handlers import pinned_memory

    _open("s-l", "chat-l")
    emit.on_session_spawned("s-l", creator_slot="chat-l", child_slot="chat-w")
    _gateway_restarts()
    state = _restore(tmp_path, monkeypatch, {"chat-l": "", "chat-w": "chat-l"})
    key = slot_history_key(state._slots["chat-l"])
    me = {"caller_session_key": key, "target": "chat-w"}
    calls = {
        "generate": lambda: sc.generate_title_target(state, **me),
        "color": lambda: sc.set_color_target(state, color="1", **me),
        "reload": lambda: sc.reload_target(state, **me),
        "queue": lambda: queue.queue_target(state, **me),
        "run_queued": lambda: run_queued.run_queued_target(state, queue_id="q1", **me),
        "handoff": lambda: sc.handoff_target(state, to="chat-l", **me),
        "end_wait": lambda: sc.end_wait_target(state, **me),
    }
    for name, call in calls.items():
        with pytest.raises(sc.SessionControlError) as exc:
            asyncio.run(call())
        assert (exc.value.code, exc.value.status) == ("tree_not_ready", 409), name

    answer = asyncio.run(pinned_memory._worker_of(state, key, "chat-w", "pin"))
    assert answer.status == 409
    assert json.loads(answer.text)["code"] == "tree_not_ready"


def test_a_ledger_bind_of_its_own_worker_hears_still_loading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.handlers.work_ledger_conductor import _refuse_unowned_worker

    _open("s-l", "chat-l")
    emit.on_session_spawned("s-l", creator_slot="chat-l", child_slot="chat-w")
    _gateway_restarts()
    state = _restore(tmp_path, monkeypatch, {"chat-l": "", "chat-s": "", "chat-w": "chat-l"})
    request: Any = SimpleNamespace(app={"state": state})

    def bind(conductor: str) -> tuple[int, str] | None:
        got = _refuse_unowned_worker(request, conductor, "chat-w")
        return None if got is None else (got.status, json.loads(got.text)["code"])

    assert bind("chat-l") == (409, "tree_not_ready")
    assert bind("chat-s") == (403, "worker_not_owned")
    held_read.finish()
    sc.reconfirm_restored_creators(state)
    assert bind("chat-l") is None
    assert bind("chat-s") == (403, "worker_not_owned")


@pytest.mark.parametrize("door", ["start", "press"])
def test_a_code_channel_resume_reads_its_roster_from_the_whole_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead, door: str
) -> None:
    """Its workers come from the tree; reading it early would drop interrupted work."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.slack.code_channels import resume

    _open("s-l", "chat-l")
    emit.on_session_spawned("s-l", creator_slot="chat-l", child_slot="chat-w")
    _gateway_restarts()
    state = _restore(tmp_path, monkeypatch, {"chat-l": "", "chat-w": "chat-l"})
    assert held_read.reached.wait(WAIT_SECS)
    assert resume._own_workers("chat-l") == []
    conductor = state._slots["chat-l"]

    class _RosterRead(Exception):
        pass

    rosters: list[tuple[list[str], bool]] = []
    real = resume._own_workers

    def roster(key: str) -> list[str]:
        found = real(key)
        own = resume._is_own_worker(state, key, state._slots["chat-w"])
        rosters.append((found, own))
        raise _RosterRead

    monkeypatch.setattr(resume, "_own_workers", roster)
    monkeypatch.setattr("kiro_crew.slack.code_channels.binding.bound_slot", lambda *_a: conductor)
    monkeypatch.setattr(resume.thread_runtime, "room_id", lambda _b: "C1")
    monkeypatch.setattr(resume, "_channel_admitted", AsyncMock(return_value=""))
    monkeypatch.setattr(resume, "_resume_slot", AsyncMock())
    monkeypatch.setattr(resume, "_LiveCheck", lambda _b: None)

    async def run() -> None:
        call = (
            resume.resume_channel(state, SimpleNamespace())  # type: ignore[arg-type]
            if door == "start"
            else resume._resume_on_press(state, "C1", conductor, "U1", "r")
        )
        going = asyncio.create_task(call)
        asyncio.get_running_loop().call_soon(held_read.go_on.set)
        with pytest.raises(_RosterRead):
            await asyncio.wait_for(going, WAIT_SECS)

    asyncio.run(run())
    assert rosters == [(["chat-w"], True)]


def test_a_managers_manager_hears_still_loading_with_the_chain_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    from kiro_crew.dashboard.session_control_parts import caller_access

    monkeypatch.setattr(caller_access, "_manager_chain_on", True)
    _open("s-l", "chat-l")
    _open("s-m", "chat-m", parent="chat-l")
    emit.on_session_spawned("s-m", creator_slot="chat-m", child_slot="chat-w")
    _gateway_restarts()
    state = _restore(
        tmp_path, monkeypatch, {"chat-l": "", "chat-s": "", "chat-m": "chat-l", "chat-w": "chat-m"}
    )
    for caller in ("chat-l", "chat-s"):
        state._slots[caller]._created_by = "chat-top"

    def read(caller: str) -> Any:
        key = slot_history_key(state._slots[caller])
        return sc.authorize_target(state, caller_session_key=key, target="chat-w", operation="read")

    def code(caller: str) -> str:
        with pytest.raises(sc.SessionControlError) as exc:
            read(caller)
        return exc.value.code

    assert code("chat-l") == "tree_not_ready"
    assert code("chat-s") == "not_creator"
    held_read.finish()
    sc.reconfirm_restored_creators(state)
    assert read("chat-l") is state._slots["chat-w"]
    assert code("chat-s") == "not_creator"


def _reused_key(first: str, then: str) -> None:
    """``chat-y`` made the first ``chat-w``; a later ``chat-w`` opened a log naming ``chat-x``.

    *first* says how the first one is known: ``spawn`` when it never ran, so only its
    creator's log names it, or ``log`` when it left a log of its own. *then* is the later
    log's creator, ``""`` for a log that names none.
    """
    _open("s-x", "chat-x")
    _open("s-y", "chat-y")
    if first == "spawn":
        emit.on_session_spawned("s-y", creator_slot="chat-y", child_slot="chat-w")
    else:
        _open("s-w0", "chat-w", parent="chat-y")
    assert_drained()
    _open("s-w", "chat-w", parent=then)
    assert_drained()
    # The order is the point, so it is written, not left to the clock.
    for sid, at in (("s-y", b"1000"), ("s-w0", b"1000"), ("s-w", b"2000")):
        path = _log(sid)
        if path.exists():
            data = re.sub(rb'"(time|created_at)":\d+', rb'"\1":' + at, path.read_bytes())
            path.write_bytes(data)


@pytest.mark.parametrize("first", ["spawn", "log"])
@pytest.mark.parametrize("claimed", ["chat-x", "chat-y"])
def test_a_reused_key_has_no_early_creator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    held_read: _HeldRead,
    first: str,
    claimed: str,
) -> None:
    """The saved file can name either; neither reaches the chat until the whole read ends."""
    _reused_key(first, "chat-x")
    _gateway_restarts()
    state = _restore(tmp_path, monkeypatch, {"chat-x": "", "chat-y": "", "chat-w": claimed})
    assert state._slots["chat-w"]._created_by == sc.UNVERIFIED_CREATOR
    assert _refusal(state, claimed, "chat-w") == ("tree_not_ready", 409)

    held_read.finish()
    sc.reconfirm_restored_creators(state)
    assert _refusal(state, "chat-x", "chat-w") == ("not_creator", 403)
    if claimed == "chat-y":
        assert _end_wait(state, "chat-y", "chat-w")["ok"] is True


def test_a_reuse_recorded_after_the_checkpoint_has_no_early_creator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    """The checkpoint covers ``chat-y``'s log up to a point; the spawn came after it."""
    _open("s-y", "chat-y")
    _open("s-w", "chat-w", parent="chat-x")
    _open("s-v", "chat-v", parent="chat-x")
    assert_drained()
    held_read.go_on.set()
    assert _boot().flush_checkpoint() is True
    held_read.go_on.clear()
    emit.on_session_spawned("s-y", creator_slot="chat-y", child_slot="chat-w")
    _gateway_restarts()
    state = _restore(tmp_path, monkeypatch, {"chat-x": "", "chat-w": "chat-x", "chat-v": "chat-x"})
    assert state._slots["chat-w"]._created_by == sc.UNVERIFIED_CREATOR
    assert state._slots["chat-v"]._created_by == "chat-x"


def test_a_spawn_only_the_checkpoint_vouches_for_names_no_early_creator(
    tmp_path: Path,
    _floor_monkeypatch: pytest.MonkeyPatch,
    monkeypatch: pytest.MonkeyPatch,
    held_read: _HeldRead,
) -> None:
    """The whole read keeps a creator's newest spawns only, so it can drop a held one."""
    _open("s-l", "chat-l")
    emit.on_session_spawned("s-l", creator_slot="chat-l", child_slot="chat-w")
    assert_drained()
    held_read.go_on.set()
    assert _boot().flush_checkpoint() is True
    held_read.go_on.clear()
    for child in ("chat-1", "chat-2"):
        emit.on_session_spawned("s-l", creator_slot="chat-l", child_slot=child)
    _gateway_restarts()
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 2)
    state = _restore(tmp_path, monkeypatch, {"chat-l": "", "chat-w": "chat-l"})
    assert _refusal(state, "chat-l", "chat-w") == ("tree_not_ready", 409)

    held_read.finish()
    sc.reconfirm_restored_creators(state)
    assert stp.creator_of("chat-w") == ""
    assert _refusal(state, "chat-l", "chat-w") == ("not_creator", 403)


def test_a_log_whose_children_cannot_be_read_leaves_every_creator_for_the_whole_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    """What the unread log says about any chat is unknown."""
    _open("s-l", "chat-l")
    _open("s-w", "chat-w", parent="chat-l")
    _gateway_restarts()

    def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("the disk did not answer")

    with monkeypatch.context() as patch:
        patch.setattr("kiro_crew.crew_log.store.find_spawned_entries", unreadable)
        state = _restore(tmp_path, monkeypatch, {"chat-l": "", "chat-w": "chat-l"})
    assert _refusal(state, "chat-l", "chat-w") == ("tree_not_ready", 409)
    held_read.finish()
    sc.reconfirm_restored_creators(state)
    assert _end_wait(state, "chat-l", "chat-w")["ok"] is True


def test_the_byte_search_finds_a_match_across_two_blocks() -> None:
    needle = b'"session/spawned"'
    for at in ((1 << 20) - 5, (1 << 20) - len(needle), 1 << 20, 0):
        handle = io.BytesIO(b"x" * at + needle + b"x" * 9)
        assert store_retention._stream_holds(handle, needle), at
        assert handle.tell() == 0
    assert not store_retention._stream_holds(io.BytesIO(b"x" * (1 << 20) + needle[1:]), needle)


def test_a_creator_confirmed_early_is_fenced_when_the_whole_tree_names_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    """The last line of defence: a record the early look did not see, such as one another
    process wrote after it."""
    _reused_key("spawn", "chat-x")
    monkeypatch.setattr(seed, "_unread_spawns", lambda *_a: [])
    _gateway_restarts()
    state = _restore(tmp_path, monkeypatch, {"chat-x": "", "chat-w": "chat-x"})
    slot = state._slots["chat-w"]
    assert slot._created_by == "chat-x"

    held_read.finish()
    assert stp.creator_of("chat-w") == "chat-y"
    assert sc.reconfirm_restored_creators(state) == 0
    assert slot._created_by == sc.UNVERIFIED_CREATOR
    assert _refusal(state, "chat-x", "chat-w") == ("not_creator", 403)


def test_a_creator_confirmed_early_and_named_again_drops_its_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    _open("s-l", "chat-l")
    _open("s-w", "chat-w", parent="chat-l")
    _gateway_restarts()
    state = _restore(tmp_path, monkeypatch, {"chat-l": "", "chat-w": "chat-l"})
    slot = state._slots["chat-w"]
    assert (slot._created_by, slot._unconfirmed_creator) == ("chat-l", "chat-l")
    held_read.finish()
    sc.reconfirm_restored_creators(state)
    assert (slot._created_by, slot._unconfirmed_creator) == ("chat-l", "")


def test_with_the_crew_log_off_nothing_is_still_loading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No read is coming, so "retry" would be a promise nobody keeps."""
    monkeypatch.setenv(emit.CREW_LOG_ENV, "0")
    state = _restore(tmp_path, monkeypatch, {"chat-l": "", "chat-w": "chat-l"})
    assert _refusal(state, "chat-l", "chat-w") == ("not_creator", 403)


# ── a turn waits, on one thread, and is not lost ───────────────────────────


def test_turns_in_the_window_wait_on_one_thread_and_get_their_creator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_read: _HeldRead
) -> None:
    from kiro_crew.dashboard.chat_turn import crew_log_attribution as attribution

    workers = [f"chat-w{i}" for i in range(6)]
    _open("s-l", "chat-l")
    for worker in workers:
        emit.on_session_spawned("s-l", creator_slot="chat-l", child_slot=worker)
    _gateway_restarts()
    state = _restore(tmp_path, monkeypatch, {"chat-l": "", **{w: "chat-l" for w in workers}})
    assert held_read.reached.wait(WAIT_SECS)

    calls: list[int] = []
    real = SessionTreeProjection.ensure_seeded

    async def run() -> list[str]:
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()

        def counted(self: SessionTreeProjection, *args: Any) -> None:
            calls.append(1)
            loop.call_soon_threadsafe(entered.set)
            real(self, *args)

        patch.setattr(SessionTreeProjection, "ensure_seeded", counted)
        turns = [
            asyncio.create_task(attribution._crew_log_seed_tree(state._slots[w])) for w in workers
        ]
        await asyncio.wait_for(entered.wait(), WAIT_SECS)
        # One caller gives up; the others must still be served.
        turns[0].cancel()
        await asyncio.gather(turns[0], return_exceptions=True)
        assert not any(turn.done() for turn in turns[1:]), "a turn ran before the tree was read"
        assert len(calls) == 1, "each waiting turn took a thread of its own"
        held_read.go_on.set()
        await asyncio.wait_for(asyncio.gather(*turns[1:]), WAIT_SECS)
        return [attribution._crew_log_inherited_parent(state._slots[w], "") for w in workers[1:]]

    with monkeypatch.context() as patch:
        assert asyncio.run(run()) == ["chat-l"] * 5


# ── a seed with no checkpoint leaves the next boot nothing to re-read ──────


def _unit(sid: str, slot: str) -> CrewLog:
    handle = CrewLog.create(lg.KIND_SESSION, sid, owner="o", agent="kirocrew", slot=slot)
    data = {
        "agent": "kirocrew",
        "slot": slot,
        "model": "auto",
        "cwd": "/w",
        "owner": "o",
        "resumed": False,
    }
    handle.append("session/opened", data, src=GATEWAY)
    return handle


def _log(sid: str) -> Path:
    return crew_log_root(lg.KIND_SESSION) / _store_name(sid) / "log.jsonl"


def _boot() -> SessionTreeProjection:
    projection = SessionTreeProjection()
    projection.ensure_seeded()
    projection.cancel_pending_checkpoint()
    return projection


def _full_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The units read in full from here on."""
    found: list[str] = []
    real = seed._read_unit

    def counted(sid: str, *rest: Any) -> Any:
        read = real(sid, *rest)
        if read is not None and read.full:
            found.append(sid)
        return read

    monkeypatch.setattr(seed, "_read_unit", counted)
    return found


def _assert_same_as_full_read(projection: SessionTreeProjection) -> None:
    full = SessionTree().reading(with_edges=True)
    assert {s: n.parent_slot for s, n in projection.nodes().items()} == {
        s: n.parent_slot for s, n in full.nodes.items()
    }


def test_the_boot_after_a_cold_one_reads_no_log_in_full(monkeypatch: pytest.MonkeyPatch) -> None:
    creator = _unit("s-a", "slot-a")
    creator.append("session/spawned", {"child": {"slot": "slot-w"}}, src=GATEWAY)
    _unit("s-b", "slot-b").append("session/adopted", {"parent": {"slot": "slot-a"}}, src=GATEWAY)
    reads = _full_reads(monkeypatch)
    assert _boot().flush_checkpoint() is True
    assert sorted(reads) == ["s-a", "s-b"]

    reads.clear()
    second = _boot()
    assert reads == []
    _assert_same_as_full_read(second)
    assert second.nodes()["slot-w"].parent_slot == "slot-a"


def test_a_crash_before_the_write_lands_leaves_no_mark_without_its_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Records and marks are one file, replaced whole. A write that dies leaves the file
    before it, so no boot sees a mark for evidence that was not stored."""
    creator = _unit("s-a", "slot-a")
    assert _boot().flush_checkpoint() is True
    before = stp._checkpoint_path().read_bytes()
    creator.append("session/spawned", {"child": {"slot": "slot-w"}}, src=GATEWAY)

    def dies(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("killed between the write and the rename")

    crashed = _boot()
    with monkeypatch.context() as patch:
        patch.setattr("kiro_crew.atomic_write.atomic_write", dies)
        assert crashed.flush_checkpoint() is False
    assert stp._checkpoint_path().read_bytes() == before

    revived = _boot()
    assert revived.nodes()["slot-w"].parent_slot == "slot-a"
    _assert_same_as_full_read(revived)


def test_a_crash_before_the_first_write_repeats_the_whole_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _unit("s-a", "slot-a")
    reads = _full_reads(monkeypatch)
    _boot()
    assert not stp._checkpoint_path().exists()
    _boot()
    assert reads == ["s-a", "s-a"]


def test_a_changed_older_part_after_a_cold_seed_is_read_in_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    creator = _unit("s-a", "slot-a")
    creator.append("session/spawned", {"child": {"slot": "slot-w"}}, src=GATEWAY)
    _unit("s-b", "slot-b")
    del creator
    emit.reset_caches()
    older = _log("s-a")
    lines = older.read_bytes().splitlines(keepends=True)
    # A newer segment, the shape a rotating writer leaves.
    older.with_name(f"log.{len(lines)}.jsonl").write_bytes(
        lines[0] + b'{"type":"turn/started","seq":%d,"time":1,"src":"gateway",'
        b'"data":{"turn":1,"actor":"user","depth":0}}\n' % len(lines)
    )
    assert _boot().flush_checkpoint() is True
    # A copy without the spawn replaces the older segment; the newest one is untouched.
    copy = older.with_name("log.copy")
    copy.write_bytes(b"".join(line for line in lines if b"slot-w" not in line))
    os.replace(copy, older)

    reads = _full_reads(monkeypatch)
    revived = _boot()
    assert reads == ["s-a"]
    assert "slot-w" not in revived.nodes()
    _assert_same_as_full_read(revived)


def test_a_damaged_record_in_a_cold_seed_leaves_no_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read that skipped a record cannot vouch for the log, so the next boot reads it
    again, and the healthy unit beside it is not read again."""
    creator = _unit("s-a", "slot-a")
    creator.append("session/spawned", {"child": {"slot": "slot-w"}}, src=GATEWAY)
    creator.append("session/spawned", {"child": {"slot": "slot-v"}}, src=GATEWAY)
    _unit("s-b", "slot-b")
    del creator
    emit.reset_caches()
    lines = _log("s-a").read_bytes().split(b"\n")
    lines[2] = b'{"torn'
    _log("s-a").write_bytes(b"\n".join(lines))

    first = _boot()
    assert first.flush_checkpoint() is True
    assert set(first._marks) == {"s-b"}
    _assert_same_as_full_read(first)

    reads = _full_reads(monkeypatch)
    second = _boot()
    assert reads == ["s-a"]
    _assert_same_as_full_read(second)


def test_an_unreadable_announce_record_is_a_gap_as_in_a_full_read() -> None:
    """What it said about its session's creator is unknown, not absent."""
    _unit("s-a", "slot-a")
    _unit("s-b", "slot-b")
    emit.reset_caches()
    path = _log("s-b")
    path.write_bytes(path.read_bytes().split(b"\n", 1)[0] + b"\n{not json\n")
    assert SessionTree().reading().incomplete
    for _ in range(2):
        booted = _boot()
        assert booted.reading().incomplete
        assert booted.flush_checkpoint() is True


def test_a_creator_with_more_spawns_than_the_cap_is_never_marked(
    _floor_monkeypatch: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 2)
    creator = _unit("s-a", "slot-a")
    for child in ("w1", "w2", "w3"):
        creator.append("session/spawned", {"child": {"slot": child}}, src=GATEWAY)
    first = _boot()
    assert first.flush_checkpoint() is True
    assert first._marks == {}
    assert first.reading().incomplete

    reads = _full_reads(monkeypatch)
    _assert_same_as_full_read(_boot())
    assert reads == ["s-a"]


def test_a_store_past_the_unit_cap_marks_only_what_it_holds(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    _floor_monkeypatch.setattr(stp_session_tree, "TREE_UNIT_CAP", 2)
    _floor_monkeypatch.setattr(stp, "TREE_UNIT_CAP", 2)
    for n in range(4):
        _unit(f"s-{n}", f"slot-{n}")
    for _ in range(2):
        booted = _boot()
        assert booted.flush_checkpoint() is True
        assert booted.reading().incomplete
        assert booted.over_cap
        assert booted._marks
        assert set(booted._marks) <= {r.sid for r in booted.reading().records}
        assert len(booted._marks) <= 2
