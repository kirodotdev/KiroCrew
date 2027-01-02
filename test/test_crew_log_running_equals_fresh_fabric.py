"""Whatever happened to the logs, a running process answers as a fresh one does.

Seeded sequences over one store: turns and records, a burst longer than a savepoint,
sessions that follow one another with carried state, takeovers, closed, deleted and
restored chats, a second process that writes the same logs, restarts after a clean stop and
after a kill, and a dashboard tab that is open for part of the time. After each stretch the
tab shows what the process holds, and that equals, value for value, what is folded with the
fabric off from a copy of the logs that has no savepoint and no checkpoint.
"""

from __future__ import annotations

import copy
import itertools
import json
import random
import shutil
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from crew_log_drain import assert_drained, settle, unsync_appends
from test_crew_log_types import CANONICAL

from kiro_crew import edition_locks
from kiro_crew.config.paths import data_home
from kiro_crew.crew_log import (
    KIND_SESSION,
    CrewLog,
    bus,
    crew_log_dir,
    crew_log_root,
    eager,
    emit,
    emit_runtime,
)
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import (
    read_budget,
)
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import (
    store,
    store_units,
    unwatched_folds_fabric,
)
from kiro_crew.crew_log.checkpoint import MIN_ADVANCE_ENTRIES
from kiro_crew.crew_log.lease import LEASE_FILE
from kiro_crew.crew_log.store_paths import _LOCK_FILE
from kiro_crew.testing.wait import default_timeout

#: Every entry type a turn or a tool may write on any session.
ANY_TYPE = sorted(t for t in CANONICAL if not t.startswith(("session/", "work/", "ledger/")))

#: The folds of a chat's own logs whose publish carries the whole value.
PUSHED = ("ledger", "panel", "mistakes", "workstreams", "goal", "waiting", "custom")

ACTIONS = ("create", "create", "close", "bind", "decide", "verdict", "accept", "retire", "goal")


class _Process:
    """The process that runs over the store, and the steps a day brings it."""

    def __init__(self, seed: int) -> None:
        self.chance = random.Random(seed)
        self.numbers = itertools.count(1)
        self.chats: "dict[str, list[str]]" = {}  # the open ones, each with its sessions
        self.every: "list[str]" = []  # and every one there has been
        self.tied: "set[str]" = set()  # the ones the tree has a record about: never carried
        self.claimed: "set[str]" = set()
        self.mapped: "dict[str, str]" = {}
        self.shown: "dict[tuple[str, str], Any]" = {}  # what the open tab has on its boards
        self.unsubscribe: "Callable[[], None] | None" = None
        self.did: "Counter[str]" = Counter()

    # Steps

    def a_chat_opens(self) -> None:
        self._new_chat(self._chat() if self.chats and self.chance.random() < 0.6 else "")

    def a_turn(self) -> None:
        sid = self._session(self._chat())
        emit.on_message_received(sid, 1, role="user", text="do it", source="dashboard")
        emit.on_turn_started(sid, 1, "user")
        for _ in range(self.chance.randrange(1, 6)):
            self._write(sid, self.chance.choice(ANY_TYPE))
        emit.on_turn_completed(sid, 1, stop_reason="end_turn", output_tokens=9, duration_ms=700)

    def records(self) -> None:
        slot = self._chat()
        for _ in range(self.chance.randrange(1, 6)):
            data = self._board_record(slot)
            assert emit.on_work_recorded(self._session(slot), data, timeout=default_timeout())
        event = {"slot": slot, "event": f"e{self.chance.randrange(9)}", "event_kind": "note"}
        emit.on_ledger_recorded(self._session(slot), event, slot=slot)

    def a_burst(self) -> None:
        sid = self._session(self._chat())
        for _ in range(MIN_ADVANCE_ENTRIES + self.chance.randrange(1, 60)):
            self._write(sid, self.chance.choice(("step/completed", "tool/called", "message/sent")))

    def the_next_session(self) -> None:
        """The chat goes on in a new session; most often its state is carried there."""
        slot = self._chat() if self.chance.random() < 0.3 else self._untied_chat()
        old = self._session(slot)
        assert emit.on_work_recorded(old, self._board_record(slot), timeout=default_timeout())
        self._before_a_close()
        if self.chance.random() < 0.5:
            emit.on_session_closed(old, "reset")
        del self.mapped[old]  # the chat's key maps the new session from here on
        if self.chance.random() < 0.3:
            self.mapped[old] = "dashboard:imported-copy"  # so this one is never closed
        self._open(slot, previous_sid=old)

    def a_takeover(self) -> None:
        slot, parent = self._chat(), self._chat()
        sid = self._session(slot)
        self.tied |= {slot, parent}
        if slot != parent:
            parents = {"parent_slot": parent, "parent_sid": self._session(parent)}
            emit.on_session_adopted(sid, slot=slot, **parents)
        else:
            emit.on_session_released(sid, slot=slot)

    def a_chat_closes(self) -> None:
        slot = self._chat()
        sid = self._session(slot)
        self._before_a_close()
        emit.on_session_closed(sid, "destroyed")
        del self.chats[slot]

    def a_chat_is_deleted(self) -> None:
        slot = self._chat()
        for sid in self._left(slot):
            assert store.remove_unit(KIND_SESSION, sid, guard=lambda directory: True)
        del self.chats[slot]

    def a_deletion_is_undone(self) -> None:
        slot = self._chat()
        staged = []
        for sid in self._left(slot):
            batch = store.crew_log_trash_root() / f"b{next(self.numbers)}"
            batch.mkdir(parents=True)
            staged.append(batch / crew_log_dir(KIND_SESSION, sid).name)
            store.stage_unit(KIND_SESSION, sid, staged[-1])
        if self.chance.random() < 0.5:
            crew_log.read_slot_projection(slot, "work")
        for directory in staged:
            assert store.restore_staged_unit(KIND_SESSION, directory)

    def another_process_writes(self) -> None:
        """It tells this one nothing: what it wrote is there for the next read."""
        slot = self._chat()
        sid = self._session(slot)
        self._let_go(sid)
        log = CrewLog.open(KIND_SESSION, sid)
        try:
            for _ in range(self.chance.randrange(1, 9)):
                log.append("work/recorded", self._board_record(slot), src="gateway")
                kind = self.chance.choice(ANY_TYPE)
                log.append(kind, copy.deepcopy(CANONICAL[kind]), src="gateway")
        finally:
            log.release_ownership()

    def a_tab_opens(self) -> None:
        self.close_the_tab()
        self.settle()
        for slot in self.every:
            self._look_at(slot)
        self.unsubscribe = bus.subscribe(bus.FOLD_ADVANCED, self._push, scope="slot")

    def a_restart(self) -> None:
        self.close_the_tab()
        if self.chance.random() < 0.5:
            assert emit.drain_for_shutdown(default_timeout())
        else:
            assert_drained()  # a kill: every entry landed, folds and checkpoint may be behind
        _forget_everything()
        self.claimed.clear()
        stp.projection().ensure_seeded()

    STEPS = (
        a_chat_opens,
        a_turn,
        records,
        a_burst,
        the_next_session,
        a_takeover,
        a_chat_closes,
        a_chat_is_deleted,
        a_deletion_is_undone,
        another_process_writes,
        a_tab_opens,
        a_restart,
    )
    USUAL = (a_chat_opens, a_turn, a_turn, records, records, the_next_session, a_takeover)

    # What the steps are made of

    def _new_chat(self, creator: str = "") -> str:
        slot = f"chat-{next(self.numbers)}"
        parents = {}
        if creator:
            self.tied |= {creator, slot}
            parents = {"parent_slot": creator, "parent_sid": self._session(creator)}
            emit.on_session_spawned(parents["parent_sid"], creator_slot=creator, child_slot=slot)
        self.chats[slot] = []
        self.every.append(slot)
        if self.unsubscribe is not None:
            self._look_at(slot)
        self._open(slot, **parents)
        return slot

    def _chat(self) -> str:
        while len(self.chats) < 2:
            self._new_chat()
        return self.chance.choice(sorted(self.chats))

    def _untied_chat(self) -> str:
        untied = sorted(self.chats.keys() - self.tied)
        return self.chance.choice(untied) if untied else self._new_chat()

    def _open(self, slot: str, **opening: Any) -> None:
        sid = f"acp-{next(self.numbers)}"
        self.chats[slot].append(sid)
        self._claim(slot, sid, **opening)

    def _claim(self, slot: str, sid: str, **opening: Any) -> None:
        self.claimed.add(sid)
        self.mapped[sid] = f"dashboard:{slot}"
        emit.on_session_opened(
            sid, agent="kirocrew", slot=slot, session_key=f"dashboard:{slot}", **opening
        )

    def _session(self, slot: str) -> str:
        """The chat's newest session, claimed first as a gateway does at each turn."""
        sid = self.chats[slot][-1]
        if sid not in self.claimed:
            self._claim(slot, sid, resumed=True)
        return sid

    def _before_a_close(self) -> None:
        """The folder comes up to here: what it folds in one batch with the closer is not
        pushed, and a carry goes on from the savepoint it wrote."""
        self.settle()

    def _let_go(self, sid: str) -> None:
        """No session of this process serves *sid* any more, so another writer may."""
        self.close_the_tab()
        self.settle()
        self.claimed.discard(sid)
        emit_runtime._release_landed_handle(sid, True)

    def _left(self, slot: str) -> "list[str]":
        for sid in self.chats[slot]:
            emit.on_session_closed(sid, "destroyed")
            self._let_go(sid)
        return self.chats[slot]

    def _write(self, sid: str, kind: str) -> None:
        emit._write(sid, kind, copy.deepcopy(CANONICAL[kind]))

    def _board_record(self, slot: str) -> "dict[str, Any]":
        pick = self.chance.choice
        return {
            "slot": slot,
            "actor": "conductor",
            "by": slot,
            "action": pick(ACTIONS),
            "item_id": f"it_{self.chance.randrange(12):08x}",
            "title": pick("ab"),
            "state": pick(("accepted", "rejected", "abandoned")),
            "decision": pick(("go", "stop")),
            "round": self.chance.randrange(3),
            "verdict": pick(("pending", "pass", "fail")),
        }

    def _look_at(self, slot: str) -> None:
        """A tab reads each board of a chat once; what moves one from there on is pushed."""
        for name in PUSHED:
            self.shown[slot, name] = _plain(crew_log.read_slot_projection(slot, name).value)

    def _push(self, event: Any) -> None:
        if event.fold in PUSHED:
            self.did["a value was pushed"] += 1
            self.shown[event.key, event.fold] = _plain(event.value)

    def close_the_tab(self) -> None:
        self.shown.clear()
        if self.unsubscribe is not None:
            self.unsubscribe()
            self.unsubscribe = None

    # What is compared

    def settle(self) -> None:
        assert_drained()
        assert eager.drain(default_timeout())

    def check(self, fresh_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.settle()
        units = store.session_units_by_slot()
        held = _values(units, self.every)
        for (slot, name), value in self.shown.items():
            assert value == held["slots"][slot][name], (slot, name)

        logs = crew_log_root(KIND_SESSION).relative_to(data_home())
        for log in (data_home() / logs).glob("*/log.jsonl"):
            self.did["a state was carried"] += log.read_bytes().count(b'"type":"session/carried"')
        # Without a savepoint or a checkpoint, and without the files this process holds locked.
        left = shutil.ignore_patterns("projections", "slot-projections", _LOCK_FILE, LEASE_FILE)
        shutil.copytree(data_home() / logs, fresh_home / logs, ignore=left)
        with monkeypatch.context() as fresh:
            fresh.setenv("KIROCREW_HOME", str(fresh_home))
            fresh.setenv("KIROCREW_RUNTIME_FABRIC", "0")
            fresh.setattr(stp, "_projection", None)
            stp.projection().ensure_seeded()
            folded = _values(units, self.every)
        for kind, values in folded.items():
            for name, value in values.items():
                assert held[kind][name] == value, (kind, name)
        assert held == folded


def _plain(value: Any) -> Any:
    return json.loads(json.dumps(value, sort_keys=True, default=str))


def _values(units: "dict[str, tuple[str, ...]]", slots: "list[str]") -> "dict[str, Any]":
    """What this process answers for every session, every chat and the session tree."""
    sessions = {}
    for sid in (sid for ids in units.values() for sid in ids):
        folds = crew_log.fold_session_warm(sid)
        sessions[sid] = {name: folds.projection(name).value for name in folds.revisions}
    tree = stp.projection()
    return _plain(
        {
            "sessions": sessions,
            "slots": {
                slot: {
                    name: crew_log.read_slot_projection(slot, name).value
                    for name in crew_log.SLOT_PROJECTION_NAMES
                }
                for slot in slots
            },
            "tree": {
                "opened": {
                    sid: [r.slot, r.parent_slot, r.previous_sid, r.created_at]
                    for sid, r in tree._records.items()
                },
                "decisions": {str(k): [e.parent_slot, e.seq] for k, e in tree._edges.items()},
                "spawns": {str(k): [e.parent_slot, e.seq] for k, e in tree._spawned.items()},
                "nodes": {slot: repr(node) for slot, node in tree.nodes().items()},
            },
        }
    )


def _forget_everything() -> None:
    """What ends with a process: every warm cell, listing, handle and the tree."""
    eager.stop_for_tests()
    emit.reset_caches()
    stp.reset_for_tests()
    crew_log.forget_slot_folds()
    crew_log.forget_session_folds()
    store._slot_index = None
    store_units._SLOT_INDEX_TRUST[0] = None
    store_units._PROVED_ROWS[0] = None


@pytest.fixture
def process(tmp_path, _floor_monkeypatch, monkeypatch, request):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    unsync_appends(monkeypatch)
    _forget_everything()
    # A carry is folded before its next step, as it is once a gateway's pool gets to it.
    monkeypatch.setattr(emit, "_submit_carry_fold", lambda job: job())
    # As the dashboard's publisher has it with no tab open.
    bus.reset_for_tests()
    bus.set_slot_folds_on_demand(True)
    if edition_locks.runtime_fabric_on():
        unwatched_folds_fabric.set_unwatched(True)
    else:
        bus.subscribe(bus.FOLD_ADVANCED, lambda event: None, scope="slot")
    process = _Process(request.param)
    emit.set_session_key_probe(process.mapped.get)
    stp.projection().ensure_seeded()
    try:
        yield process
    finally:
        emit.set_session_key_probe(None)
        bus.reset_for_tests()
        settle()
        _forget_everything()
        # A fresh process, and a carry from a session longer than the budget, read from the
        # start on purpose.
        read_budget.reset_for_tests()


def _live(process: _Process, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    steps = [*process.STEPS, *process.chance.choices(process.USUAL, k=20)]
    # A start goes on from the positions in the tree's checkpoint only after an earlier start.
    steps.append(process.a_restart.__func__)
    process.chance.shuffle(steps)
    steps += [process.a_tab_opens.__func__, *process.USUAL]
    for at, step in enumerate(steps, 1):
        step(process)
        if at % 11 == 0 or at == len(steps):
            process.check(tmp_path / f"fresh-{at}", monkeypatch)
    assert process.did["a value was pushed"]
    assert process.did["a state was carried"]


@pytest.mark.parametrize("process", range(3), indirect=True)
def test_a_running_process_answers_as_a_fresh_one(
    runtime_fabric_on, process, tmp_path, monkeypatch
) -> None:
    _live(process, tmp_path, monkeypatch)


@pytest.mark.parametrize("process", [0], indirect=True)
def test_so_it_does_with_the_fabric_off(runtime_fabric_off, process, tmp_path, monkeypatch) -> None:
    _live(process, tmp_path, monkeypatch)
