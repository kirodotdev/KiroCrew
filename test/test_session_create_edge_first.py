"""A created child's creating edge reaches the crew log before its birth record.

The birth record carries ``created_by``, which a restart and a revive keep only when the
crew log's creation records confirm it. Written edge-first, a gateway killed at any
point after the birth record still finds the edge, so the child comes back under its
creator and takes the creator's kept mode again: exactly what it held before the kill,
and nothing its creator does not hold.
"""

from __future__ import annotations

import asyncio
import json
import logging
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew.config.loader import config_dir
from kiro_crew.crew_log import emit
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.dashboard import chat_trust_restart
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat import restore_open_slots, save_all_slots_to_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.testing.wait import async_wait_until, await_until

CREATOR_SID = "acp-sess-creator"


@pytest.fixture(autouse=True)
def _crew_log_on(tmp_path, _floor_monkeypatch):
    """A crew log for this home, its tree seeded, no write armed on the real pool."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crewhome"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    _floor_monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: type("_NoPool", (), {"submit": staticmethod(lambda *a, **k: None)}),
    )
    stp.reset_for_tests()
    stp.projection().ensure_seeded()
    yield
    stp.reset_for_tests()
    emit.reset_caches()


def _creator(state, *, trust: bool):
    """A creator with a live ACP session, whose crew log is open, holding *trust*."""
    caller = _slot(state, "chat-1")
    caller.agent = "researcher"
    client = MagicMock()
    client.session_id = CREATOR_SID
    caller._acp_client = client
    caller._trust = trust
    emit.on_session_opened(
        CREATOR_SID, agent="researcher", slot=caller.key, model="m", cwd="/w", owner="o"
    )
    emit.flush()
    return caller


def _create(state, caller) -> str:
    return asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))["target"]


class _Kill(BaseException):
    """The gateway dying: nothing after it runs, no handler sees it."""


def _create_killed_at_birth(state, caller, monkeypatch) -> str:
    """A create the gateway is killed in the instant its birth record lands."""
    real = state.conversation_log.update_metadata
    born: list[str] = []

    def _birth(session_key, metadata):
        real(session_key, metadata)
        if metadata.get("created_by") == caller.key:
            born.append(session_key.removeprefix("dashboard:"))
            raise _Kill

    monkeypatch.setattr(state.conversation_log, "update_metadata", _birth)
    with pytest.raises(_Kill):
        _create(state, caller)
    monkeypatch.setattr(state.conversation_log, "update_metadata", real)
    emit.flush()
    return born[0]


def _crash(state, tmp_path, keep: list[str]):
    """A gateway SIGKILL: memory gone, the disk as it was, *keep* in open_slots.json.

    Returns the new process's state with the open tabs restored from that file, the way
    a boot restores them, and the session tree seeded again from disk.
    """
    for key in keep:
        slot = state.get_slot(key)
        slot.append("user", "the conversation so far", "msg msg-u")
        slot._dirty = True
    save_all_slots_to_history(state)
    (config_dir() / "open_slots.json").write_text(json.dumps({"keys": keep}), encoding="utf-8")
    stp.reset_for_tests()
    emit.reset_caches()
    stp.projection().ensure_seeded()
    restarted = _make_state(tmp_path)
    restarted.conversation_log = state.conversation_log
    restore_open_slots(restarted)
    return restarted


def _kept(caller_key: str, restarted, mode: str = "trust") -> tuple:
    session = slot_history_key(restarted.get_slot(caller_key))
    return (chat_trust_restart.HeldMode(caller_key, mode, session, True),)


@pytest.mark.usefixtures("runtime_fabric_on")  # edge-first is the fabric's order
def test_the_edge_names_the_creator_when_the_birth_record_is_written(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    seen: dict[str, str] = {}
    real = state.conversation_log.update_metadata

    def _birth(session_key, metadata):
        if metadata.get("created_by") == caller.key:
            child = session_key.removeprefix("dashboard:")
            seen[child] = stp.creator_of(child)
        return real(session_key, metadata)

    monkeypatch.setattr(state.conversation_log, "update_metadata", _birth)
    child = _create(state, caller)
    assert seen == {child: caller.key}


@pytest.mark.usefixtures("runtime_fabric_on")  # edge-first is the fabric's order
def test_a_restored_child_takes_its_creators_kept_trust_again(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    child = _create_killed_at_birth(state, caller, monkeypatch)
    assert state.get_slot(child)._trust is True

    restarted = _crash(state, tmp_path, keep=[caller.key, child])
    restored = restarted.get_slot(child)
    assert restored is not None and restored._trust is False
    asyncio.run(chat_trust_restart.restore_or_report(restarted, _kept(caller.key, restarted)))
    assert restored._created_by == caller.key
    assert restored._trust is True


@pytest.mark.usefixtures("runtime_fabric_on")  # edge-first is the fabric's order
def test_a_child_its_creator_revives_after_a_crash_takes_its_trust_again(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    child = _create_killed_at_birth(state, caller, monkeypatch)

    # Not in open_slots.json yet when the kill lands: only the creator comes back.
    restarted = _crash(state, tmp_path, keep=[caller.key])
    assert restarted.get_slot(child) is None
    asyncio.run(chat_trust_restart.restore_or_report(restarted, _kept(caller.key, restarted)))
    creator = restarted.get_slot(caller.key)
    assert creator._trust is True
    asyncio.run(
        sc.revive_session(restarted, caller_session_key=slot_history_key(creator), target=child)
    )
    revived = restarted.get_slot(child)
    assert revived._created_by == caller.key
    assert revived._trust is True


@pytest.mark.parametrize("revive", [False, True])
def test_a_child_gets_nothing_its_creator_does_not_hold(tmp_path, monkeypatch, revive):
    """The bound: after the crash the creator holds no kept mode, so neither does the
    child, restored or revived."""
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    child = _create_killed_at_birth(state, caller, monkeypatch)

    restarted = _crash(state, tmp_path, keep=[caller.key] if revive else [caller.key, child])
    asyncio.run(chat_trust_restart.restore_or_report(restarted, ()))
    creator = restarted.get_slot(caller.key)
    assert creator._trust is False
    if revive:
        asyncio.run(
            sc.revive_session(restarted, caller_session_key=slot_history_key(creator), target=child)
        )
    got = restarted.get_slot(child)
    assert got._trust is False and got._trust_reads is False


@pytest.mark.usefixtures("runtime_fabric_on")  # edge-first is the fabric's order
def test_a_cancel_during_the_edge_wait_leaves_a_created_unseeded_child(tmp_path, monkeypatch):
    """A cancelled caller gets the cancel; the child its edge was queued for is created,
    persisted and unseeded, as a cancel during the edge wait left it before."""
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    before = set(state._slots)
    held: dict = {}
    real_spawned = emit.on_session_spawned

    def _hold(creator_sid, **kw):
        held["settle"] = kw.pop("on_settled")
        held["args"] = (creator_sid, kw)

    monkeypatch.setattr(emit, "on_session_spawned", _hold)

    async def _run():
        task = asyncio.create_task(sc.create_session(state, caller_session_key=_key(caller)))
        await async_wait_until(lambda: "settle" in held or task.done(), describe=held.keys)
        assert "settle" in held, task.result()
        task.cancel()
        await asyncio.sleep(0)
        creator_sid, kw = held["args"]
        real_spawned(creator_sid, on_settled=held["settle"], **kw)
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the cancelled call")

    asyncio.run(_run())
    (child,) = set(state._slots) - before
    slot = state.get_slot(child)
    assert not slot.messages and not slot.running
    meta = state.conversation_log.get_metadata(slot_history_key(slot))
    assert meta.get("created_by") == caller.key
    assert stp.creator_of(child) == caller.key


def _reseed() -> None:
    """The session tree of a new process, read from the disk."""
    stp.reset_for_tests()
    emit.reset_caches()
    stp.projection().ensure_seeded()


def _drawn_workers(creator) -> list[str]:
    """The workers *creator*'s log alone draws, folded afresh as a new process folds it."""
    from kiro_crew.crew_log import projection
    from kiro_crew.crew_log import projection_workers as pw

    emit.flush()
    projection.forget_slot_folds()
    own = projection.fold_slot_warm("workers", (CREATOR_SID,), slot=creator.key).state
    return [row["slot"] for row in pw.merge_render(own, creator.key, {})["items"]]


@pytest.mark.usefixtures("runtime_fabric_on")  # edge-first is the fabric's order
def test_a_fork_withdrawn_after_its_edge_takes_the_edge_back(tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_fork

    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    caller.messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )
    before = set(state._slots)
    drawn: list[list[str]] = []

    async def _save(state_, slot, *a, **kw):
        if slot is not caller and getattr(slot, "_lineage_minted", False):
            drawn.append(_drawn_workers(caller))
            raise OSError("disk full")
        return True

    monkeypatch.setattr(chat_fork, "save_slot_off_loop", _save)
    with pytest.raises(OSError, match="disk full"):
        asyncio.run(sc.fork_session(state, caller_session_key=_key(caller), source=caller.key))
    assert set(state._slots) == before
    assert len(drawn) == 1 and len(drawn[0]) == 1  # the edge was on disk before the save
    assert _drawn_workers(caller) == [] and stp.created_children(caller.key) == ()
    _reseed()
    assert stp.created_children(caller.key) == ()


@pytest.mark.usefixtures("runtime_fabric_on")  # edge-first is the fabric's order
def test_a_birth_write_that_fails_after_the_edge_takes_the_edge_back(tmp_path, monkeypatch, caplog):
    """The creator's tree and its workers panel drop the child, a slot no session has,
    and so does a gateway that reads the log afresh."""
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    before = set(state._slots)
    born: list[str] = []

    def _boom(session_key, metadata):
        born.append(session_key.removeprefix("dashboard:"))
        raise OSError("disk full")

    monkeypatch.setattr(state.conversation_log, "update_metadata", _boom)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.session_control"):
        with pytest.raises(OSError):
            _create(state, caller)
    assert set(state._slots) == before
    emit.flush()
    assert len(born) == 1 and stp.created_children(caller.key) == ()
    assert any("withdrawn after its edge" in r.getMessage() for r in caplog.records)
    assert _drawn_workers(caller) == []
    _reseed()
    assert stp.created_children(caller.key) == () and stp.creator_of(born[0]) == ""
    # A revive by its creator finds no transcript for it.
    with pytest.raises(sc.SessionControlError):
        asyncio.run(sc.revive_session(state, caller_session_key=_key(caller), target=born[0]))


def test_a_refused_birth_writes_no_edge(tmp_path, monkeypatch):
    """The birth's own refusals are asked before the edge, so they leave none."""
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    from kiro_crew.dashboard.session_control_parts import session_create as scc

    before = set(state._slots)
    real = scc.read_session_execution

    def _moved(key):
        # The caller's memory identity changes once the child is minted.
        if key == _key(caller) and set(state._slots) - before:
            return object()
        return real(key)

    monkeypatch.setattr(scc, "read_session_execution", _moved)
    with pytest.raises(sc.SessionControlError) as refused:
        _create(state, caller)
    assert refused.value.code == "caller_memory_changed"
    assert stp.created_children(caller.key) == ()


@pytest.mark.usefixtures("runtime_fabric_on")  # edge-first is the fabric's order
def test_a_forks_edge_names_its_creator_when_its_birth_save_runs(tmp_path, monkeypatch):
    """``session_fork`` orders its edge the same way, through ``fork_slot``."""
    from kiro_crew.dashboard import chat_fork

    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    caller.messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )
    seen: dict[str, str] = {}
    real = chat_fork.save_slot_off_loop

    async def _save(state_, slot, *a, **kw):
        if slot is not caller and getattr(slot, "_lineage_minted", False):
            seen[slot.key] = stp.creator_of(slot.key)
        return await real(state_, slot, *a, **kw)

    monkeypatch.setattr(chat_fork, "save_slot_off_loop", _save)
    fork = asyncio.run(sc.fork_session(state, caller_session_key=_key(caller), source=caller.key))[
        "target"
    ]
    assert seen == {fork: caller.key}
    assert state.get_slot(fork)._trust is True


def _between_turns(state, caller, mapped: str) -> None:
    """*caller*'s turn has ended: its live handle is dropped, its session map entry stays."""
    caller._acp_client = None
    key = slot_history_key(caller)
    state.sessions.mapped_sid = MagicMock(side_effect=lambda k: mapped if k == key else "")


def _audited(monkeypatch) -> list[dict]:
    rows: list[dict] = []
    real = sc._audit

    def _capture(**kw):
        rows.append(kw)
        return real(**kw)

    monkeypatch.setattr(sc, "_audit", _capture)
    return rows


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_child_minted_after_its_creators_turn_ended_keeps_its_trust(tmp_path, monkeypatch):
    """A batch dispatch starts its workers after the conductor's turn returned: the edge
    is written under the creator's mapped session, so a crash before the worker's
    first turn still brings it back under its creator with the creator's kept Trust."""
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    _between_turns(state, caller, CREATOR_SID)
    rows = _audited(monkeypatch)
    child = _create(state, caller)
    assert state.get_slot(child)._trust is True
    assert stp.creator_of(child) == caller.key
    (row,) = [r for r in rows if r.get("operation") == "create"]
    assert row["detail"]["lineage_recorded"] == "true"

    restarted = _crash(state, tmp_path, keep=[caller.key, child])
    asyncio.run(chat_trust_restart.restore_or_report(restarted, _kept(caller.key, restarted)))
    restored = restarted.get_slot(child)
    assert restored._created_by == caller.key
    assert restored._trust is True


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_creator_with_no_session_id_records_no_edge_and_says_so(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    _between_turns(state, caller, "")
    rows = _audited(monkeypatch)
    child = _create(state, caller)
    assert stp.created_children(caller.key) == ()
    (row,) = [r for r in rows if r.get("operation") == "create"]
    assert row["detail"]["lineage_recorded"] == "false"
    # The child itself is as before: created, attributed, holding its creator's posture.
    slot = state.get_slot(child)
    assert slot._created_by == caller.key and slot._trust is True


def _made_by(state, caller, child: str, lineage: set[str]) -> bool:
    """Main's starter fence for *child*, asked by *caller* holding *lineage*."""
    from kiro_crew.dashboard.handlers.pinned_memory import _made_by as fence

    return fence(child, state.get_slot(child), caller.key, frozenset(lineage))


def test_off_a_mint_between_turns_stamps_no_creator_session_as_main(tmp_path, monkeypatch):
    """With the Runtime Fabric off no map is read: the stamp is main's empty one, so
    the starter fence answers as main and refuses."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    _between_turns(state, caller, CREATOR_SID)
    child = _create(state, caller)
    assert state.get_slot(child)._created_by_sid == ""
    state.sessions.mapped_sid.assert_not_called()
    assert _made_by(state, caller, child, {CREATOR_SID}) is False


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_mint_between_turns_stamps_the_mapped_session_and_fences_by_it(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    _between_turns(state, caller, CREATOR_SID)
    child = _create(state, caller)
    assert state.get_slot(child)._created_by_sid == CREATOR_SID
    assert _made_by(state, caller, child, {CREATOR_SID}) is True
    assert _made_by(state, caller, child, {"acp-sess-other"}) is False


def test_an_in_turn_mint_uses_the_live_handles_session(tmp_path, monkeypatch):
    """While the creator's turn runs its handle names the log; the map is not read."""
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    state.sessions.mapped_sid = MagicMock(return_value="acp-sess-elsewhere")
    child = _create(state, caller)
    assert state.get_slot(child)._created_by_sid == CREATOR_SID
    assert stp.creator_of(child) == caller.key
    state.sessions.mapped_sid.assert_not_called()


def _forkable(state, caller) -> None:
    caller.messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )


def _fork(state, caller) -> str:
    return asyncio.run(sc.fork_session(state, caller_session_key=_key(caller), source=caller.key))[
        "target"
    ]


@pytest.mark.usefixtures("runtime_fabric_on")  # edge-first is the fabric's order
def test_a_cancel_during_a_forks_edge_wait_still_saves_the_fork(tmp_path, monkeypatch):
    """The edge and the fork's birth save are one unit: a cancel waits for both, so the
    child whose edge landed has its transcript on disk."""
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    _forkable(state, caller)
    before = set(state._slots)
    held: dict = {}
    real_spawned = emit.on_session_spawned

    def _hold(creator_sid, **kw):
        held["settle"] = kw.pop("on_settled")
        held["args"] = (creator_sid, kw)

    monkeypatch.setattr(emit, "on_session_spawned", _hold)

    async def _run():
        task = asyncio.create_task(
            sc.fork_session(state, caller_session_key=_key(caller), source=caller.key)
        )
        await async_wait_until(lambda: "settle" in held or task.done(), describe=held.keys)
        assert "settle" in held, task.result()
        task.cancel()
        await asyncio.sleep(0)
        creator_sid, kw = held["args"]
        real_spawned(creator_sid, on_settled=held["settle"], **kw)
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the cancelled call")

    asyncio.run(_run())
    (child,) = set(state._slots) - before
    assert stp.creator_of(child) == caller.key
    meta = state.conversation_log.get_metadata(f"dashboard:{child}")
    assert meta.get("created_by") == caller.key


@pytest.mark.parametrize("mapped", [CREATOR_SID, ""])
@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_fork_between_its_creators_turns_records_its_edge(tmp_path, monkeypatch, mapped):
    """A fork made while the creator is between turns takes the mapped session, as a
    create does; with none, no edge, and the fork's audit row says false."""
    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    _forkable(state, caller)
    _between_turns(state, caller, mapped)
    rows = _audited(monkeypatch)
    fork = _fork(state, caller)
    (row,) = [r for r in rows if r.get("operation") == "fork"]
    if mapped:
        assert stp.creator_of(fork) == caller.key
        assert row["detail"]["lineage_recorded"] == "true"
    else:
        assert stp.created_children(caller.key) == ()
        assert row["detail"]["lineage_recorded"] == "false"
    assert state.get_slot(fork)._trust is True


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_child_is_restored_with_its_creator_beside_an_over_cap_unit(tmp_path, monkeypatch):
    """Another creator's unit past the spawn cap does not touch this child's lineage:
    after the restart it is restored with its creator and takes the kept Trust again."""
    from kiro_crew.crew_log.session_tree import SPAWNED_PER_UNIT_CAP

    state = _make_state(tmp_path)
    caller = _creator(state, trust=True)
    _agent_resolves(monkeypatch, "default")
    child = _create(state, caller)
    emit.on_session_opened(
        "acp-sess-busy", agent="kirocrew", slot="chat-busy", model="m", cwd="/w", owner="o"
    )
    for i in range(SPAWNED_PER_UNIT_CAP + 6):
        emit.on_session_spawned("acp-sess-busy", creator_slot="chat-busy", child_slot=f"n{i}")
    emit.flush()

    restarted = _crash(state, tmp_path, keep=[caller.key, child])
    # Every spawn there is a child's only edge, so the read past the per-unit cap cuts none.
    assert not stp.projection().reading().incomplete
    assert stp.creator_of("n0") == "chat-busy"
    asyncio.run(chat_trust_restart.restore_or_report(restarted, _kept(caller.key, restarted)))
    restored = restarted.get_slot(child)
    assert restored._created_by == caller.key
    assert restored._trust is True
