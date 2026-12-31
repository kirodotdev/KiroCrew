"""With the Runtime Fabric off, a create and a fork write as main does.

Main saves the child's birth record first and its creating edge after, and a cancel of
the request cancels the birth save. The fabric's edge-first order, in one unit a cancel
waits for, lives in ``session_create_fabric``; with the switch on it applies.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
from types import SimpleNamespace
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

from kiro_crew.dashboard import chat_fork
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.session_control_parts import session_create, session_tree
from kiro_crew.testing.wait import await_until

_FABRIC = "kiro_crew.fabric_session_create"


def _caller(state):
    caller = _slot(state, "chat-1")
    caller.agent = "researcher"
    client = MagicMock()
    client.session_id = "acp-sess-creator"
    caller._acp_client = client
    return caller


def _record(monkeypatch, module, order: list[str]) -> None:
    async def _edge(caller_key, child):
        order.append("edge")
        return True

    monkeypatch.setattr(module, "_record_spawn", _edge)


def _create_order(tmp_path, monkeypatch) -> list[str]:
    state = _make_state(tmp_path)
    caller = _caller(state)
    _agent_resolves(monkeypatch, "default")
    order: list[str] = []
    _record(monkeypatch, session_create, order)
    _record(monkeypatch, sc, order)  # the switch on reads it on the facade
    real = state.conversation_log.update_metadata

    def _birth(session_key, metadata):
        if metadata.get("created_by") == caller.key:
            order.append("birth")
        return real(session_key, metadata)

    monkeypatch.setattr(state.conversation_log, "update_metadata", _birth)
    asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))
    return order


def _fork_order(tmp_path, monkeypatch) -> list[str]:
    state = _make_state(tmp_path)
    caller = _caller(state)
    _agent_resolves(monkeypatch, "default")
    caller.messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )
    order: list[str] = []
    _record(monkeypatch, session_tree, order)
    _record(monkeypatch, sc, order)  # the switch on reads it on the facade
    real = chat_fork.save_slot_off_loop

    async def _save(state_, slot, *a, **kw):
        if slot is not caller and getattr(slot, "_lineage_minted", False):
            order.append("birth")
        return await real(state_, slot, *a, **kw)

    monkeypatch.setattr(chat_fork, "save_slot_off_loop", _save)
    asyncio.run(sc.fork_session(state, caller_session_key=_key(caller), source=caller.key))
    return order


def test_off_a_create_saves_its_birth_before_its_edge(tmp_path, monkeypatch):
    # Unload the fabric module (another test in this worker may have loaded it), so
    # that a create which imports it, either spelling, puts it back.
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import kiro_crew

    monkeypatch.delitem(sys.modules, _FABRIC, raising=False)
    monkeypatch.delattr(kiro_crew, "fabric_session_create", raising=False)
    assert _create_order(tmp_path, monkeypatch) == ["birth", "edge"]
    assert _FABRIC not in sys.modules, "off, a create loads no fabric module"


def test_off_a_fork_saves_its_birth_before_its_edge(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert _fork_order(tmp_path, monkeypatch) == ["birth", "edge"]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_create_writes_its_edge_first(tmp_path, monkeypatch):
    import kiro_crew.fabric_session_create  # noqa: F401

    assert _create_order(tmp_path, monkeypatch) == ["edge", "birth"]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_fork_writes_its_edge_first(tmp_path, monkeypatch):
    import kiro_crew.fabric_session_create  # noqa: F401

    assert _fork_order(tmp_path, monkeypatch) == ["edge", "birth"]


def test_off_a_cancel_during_a_forks_birth_save_cancels_it(tmp_path, monkeypatch):
    """Main's fork birth save is a plain await: a cancel of the request cancels it."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    state = _make_state(tmp_path)
    caller = _caller(state)
    _agent_resolves(monkeypatch, "default")
    caller.messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )
    saving, saw = asyncio.Event(), []

    async def _save(state_, slot, *a, **kw):
        if slot is not caller and getattr(slot, "_lineage_minted", False):
            saving.set()
            try:
                await asyncio.Event().wait()  # cancelled; nothing sets it
            except asyncio.CancelledError:
                saw.append("cancelled")
                raise
            saw.append("finished")

    monkeypatch.setattr(chat_fork, "save_slot_off_loop", _save)

    async def _run():
        task = asyncio.ensure_future(
            sc.fork_session(state, caller_session_key=_key(caller), source=caller.key)
        )
        await await_until(saving, what="the fork's birth save")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the cancelled fork")

    asyncio.run(_run())
    assert saw == ["cancelled"]


def _withdrawn_logs(caplog) -> list[str]:
    mine = [r for r in caplog.records if r.name == "kiro_crew.dashboard.session_control"]
    return [r.getMessage() for r in mine if "withdrawn" in r.getMessage()]


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("kept", [False, True], ids=["retracted", "slot_kept"])
def test_on_a_failed_birth_logs_the_child_only_when_it_is_retracted(
    tmp_path, monkeypatch, caplog, kept
):
    """The on log: the slot key, and only for a slot really retracted."""
    state = _make_state(tmp_path)
    caller = _caller(state)
    _agent_resolves(monkeypatch, "default")
    before = set(state._slots)
    real = state.conversation_log.update_metadata

    def _boom(session_key, metadata):
        if metadata.get("created_by") != caller.key:
            return real(session_key, metadata)
        if kept:  # a message landed meanwhile: the slot stays
            (child,) = set(state._slots) - before
            state._slots[child].messages.append({"role": "user", "content": "hi"})
        raise OSError("disk full")

    monkeypatch.setattr(state.conversation_log, "update_metadata", _boom)
    keys: list[str] = []
    real_record = sc._record_spawn

    async def _edge(caller_key, child):
        keys.append(child.key)
        return await real_record(caller_key, child)

    monkeypatch.setattr(sc, "_record_spawn", _edge)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.session_control"):
        with pytest.raises(OSError):
            asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))
    want = [] if kept else [f"create_session: {keys[0]} withdrawn after its edge"]
    assert _withdrawn_logs(caplog) == want


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_failed_fork_birth_logs_no_withdrawal(tmp_path, monkeypatch, caplog):
    """The base's fork wrote no such log; the withdrawal is ``_withdraw_fork_child``'s."""
    state = _make_state(tmp_path)
    caller = _caller(state)
    _agent_resolves(monkeypatch, "default")
    caller.messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )

    async def _save(state_, slot, *a, **kw):
        if slot is not caller and getattr(slot, "_lineage_minted", False):
            raise OSError("disk full")
        return True

    monkeypatch.setattr(chat_fork, "save_slot_off_loop", _save)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.session_control"):
        with pytest.raises(OSError, match="disk full"):
            asyncio.run(sc.fork_session(state, caller_session_key=_key(caller), source=caller.key))
    assert _withdrawn_logs(caplog) == []


def test_the_fabric_birth_refusals_copy_mains_check_lines():
    """``session_create_fabric.birth_refusals`` copies the first two checks of main's
    ``create_session._persist_birth``; both sides are read live, so a change to one
    that the other does not follow goes red here."""
    import ast
    import inspect
    import textwrap

    from kiro_crew import fabric_session_create as fab

    tree = ast.parse(textwrap.dedent(inspect.getsource(session_create.create_session)))
    persist = next(
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_persist_birth"
    )
    main = "\n".join(ast.unparse(s) for s in [s for s in persist.body if isinstance(s, ast.If)][:2])
    copy = ast.parse(textwrap.dedent(inspect.getsource(fab.birth_refusals))).body[0]
    body = "\n".join(ast.unparse(s) for s in copy.body if isinstance(s, ast.If))
    body = body.replace("sc.read_session_execution", "read_session_execution").replace(
        "caller_history_key", "caller_memory_identity[0]"
    )
    assert main and body == main


@pytest.mark.asyncio
async def test_the_fabric_edge_does_not_keep_a_patch_from_its_first_import(monkeypatch):
    """The module is imported lazily, so a test's patch may be in place when it first loads."""
    calls: list[str] = []

    def _answers(name: str):
        async def _edge(caller_key, child):
            calls.append(name)
            return True

        return _edge

    spec = importlib.util.find_spec(_FABRIC)
    fresh = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sc, "_record_spawn", _answers("at import"))
    spec.loader.exec_module(fresh)
    monkeypatch.setattr(sc, "_record_spawn", _answers("now"))
    assert await fresh.record_spawn("chat-1", SimpleNamespace(key="chat-2")) is True
    assert calls == ["now"]
