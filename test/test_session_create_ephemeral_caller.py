"""An incognito or temporary chat may create a session at least as private as itself.

Pinned here:

* a temporary caller gets a temporary child, an incognito caller an incognito one,
  with the restricted marker set at mint and the memory gates the mode implies;
* no path hands a private caller a looser child: a resolution that loosens it is
  refused (dry run included), a caller turned stricter after resolution is
  refused, and the check fails closed on an unknown mode;
* a persistent caller creates as before;
* the child is still ``ephemeral_target`` to everyone, its creator included, apart
  from the one seed message the create delivers;
* the seed reaches the child once, and the child is listed in the sidebar.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
)

from kiro_crew import autonudge, autonudge_authz
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import slot_list_pass
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.dashboard.session_control_parts import session_create as create_part
from kiro_crew.dashboard.session_control_parts.target_authorization import (
    EPHEMERAL_SEED_ATTR,
    refuse_looser_child,
)
from kiro_crew.execution_context import ExecutionContext

PRIVATE = ["incognito", "temporary"]


@pytest.fixture(autouse=True)
def _env(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setattr(
        autonudge_authz, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **kw: None)
    )
    _floor_monkeypatch.setattr(autonudge, "get_instance", lambda: None)
    _floor_monkeypatch.setattr(
        handlers_sc, "_caller_auto_approvals", lambda *_a: set(), raising=False
    )


@pytest.fixture
def turns(monkeypatch) -> list[tuple[str, str]]:
    """Every turn a delivery started, as (slot key, prompt)."""
    seen: list[tuple[str, str]] = []

    async def _fake_run_chat(_state, slot, prompt, **_kwargs):
        seen.append((slot.key, prompt))

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat)
    return seen


def _create(state, caller, **kwargs: Any) -> dict:
    return asyncio.run(sc.create_session(state, caller_session_key=_key(caller), **kwargs))


def _refused(state, caller, **kwargs: Any) -> sc.SessionControlError:
    with pytest.raises(sc.SessionControlError) as exc:
        _create(state, caller, **kwargs)
    return exc.value


def _request(state, caller, body: dict[str, Any]) -> MagicMock:
    request = MagicMock()
    request.app = {"state": state}
    request.path = "/api/session-control/create"
    request.method = "POST"
    request.headers = {"X-Session-Key": slot_history_key(caller)}
    request.get = lambda key, default=None: (
        True if key in ("internal_auth", "peer_verified") else default
    )

    async def _json():
        return body

    request.json = _json
    return request


def _route_create(state, caller, body: dict[str, Any]) -> tuple[int, dict]:
    async def _go():
        resp = await handlers_sc.api_session_control_create(_request(state, caller, body))
        target = json.loads(resp.body.decode()).get("target")
        slot = state.get_slot(target) if target else None
        task = getattr(slot, "task", None)
        if task is not None:
            await asyncio.wait_for(task, timeout=30)
        return resp

    resp = asyncio.run(_go())
    return resp.status, json.loads(resp.body.decode())


def _loosen_with_mode(monkeypatch) -> None:
    """Make every ``with_mode`` loosen, as a resolution bug would."""
    monkeypatch.setattr(
        ExecutionContext,
        "with_mode",
        lambda self, _mode: create_part.replace(self, memory_mode="persistent"),
    )


# --- the child inherits the caller's mode -------------------------------------------


@pytest.mark.parametrize("mode", PRIVATE)
def test_a_private_caller_creates_a_child_as_private(tmp_path, mode):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode=mode)

    child = state.get_slot(_create(state, caller)["target"])

    assert child.memory_mode == mode
    assert child.is_restricted is True
    assert child.blocks_reads is (mode == "temporary")
    assert f"dashboard:{child.key}" in state._restricted_keys
    assert child._created_by == caller.key


@pytest.mark.parametrize("mode", PRIVATE)
def test_a_private_record_on_a_persistent_slot_makes_a_private_child(tmp_path, mode):
    """The stricter of the caller's slot and execution record decides."""
    from kiro_crew.execution_context import (
        MemoryStoreRef,
        bind_session_execution,
        read_session_execution,
    )

    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    bind_session_execution(
        slot_history_key(caller),
        ExecutionContext(None, MemoryStoreRef("default"), "template", "", mode),
        replace_existing=True,
    )

    child = state.get_slot(_create(state, caller)["target"])

    assert child.memory_mode == mode
    assert read_session_execution(slot_history_key(child)).memory_mode == mode


def test_an_incognito_caller_with_a_temporary_record_makes_a_temporary_child(tmp_path):
    from kiro_crew.execution_context import MemoryStoreRef, bind_session_execution

    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode="incognito")
    bind_session_execution(
        slot_history_key(caller),
        ExecutionContext(None, MemoryStoreRef("default"), "template", "", "temporary"),
        replace_existing=True,
    )

    child = state.get_slot(_create(state, caller)["target"])

    assert child.memory_mode == "temporary"


def test_a_persistent_caller_creates_as_before(tmp_path):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")

    child = state.get_slot(_create(state, caller)["target"])

    assert child.memory_mode == "persistent"
    assert f"dashboard:{child.key}" not in state._restricted_keys
    assert getattr(child, EPHEMERAL_SEED_ATTR) == ""


# --- no path hands a private caller a looser child ----------------------------------


@pytest.mark.parametrize("mode", PRIVATE)
def test_a_resolution_that_loosens_the_child_is_refused(tmp_path, monkeypatch, mode):
    from kiro_crew.execution_context import MemoryStoreRef, bind_session_execution

    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode=mode)
    bind_session_execution(
        slot_history_key(caller),
        ExecutionContext(None, MemoryStoreRef("default"), "template", "", mode),
        replace_existing=True,
    )
    _loosen_with_mode(monkeypatch)
    before = state.live_slot_count()

    assert _refused(state, caller).code == "ephemeral_caller"
    assert _refused(state, caller, dry_run=True).code == "ephemeral_caller"
    assert state.live_slot_count() == before
    assert state.creator_slot_count(caller.key) == 0


@pytest.mark.parametrize("mode", PRIVATE)
def test_a_template_branch_that_loosens_the_child_is_refused(tmp_path, monkeypatch, mode):
    """The no-record branch builds the context from the slot; force it persistent."""
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode=mode)
    real = create_part.ExecutionContext

    def _persistent(*args, **kwargs):
        built = real(*args, **kwargs)
        return create_part.replace(built, memory_mode="persistent")

    monkeypatch.setattr(create_part, "ExecutionContext", _persistent)

    assert _refused(state, caller).code == "ephemeral_caller"
    assert state.creator_slot_count(caller.key) == 0


def test_a_caller_turned_stricter_after_resolution_is_refused(tmp_path, monkeypatch):
    """Incognito at resolution, temporary at allocation: the incognito child is refused."""
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode="incognito")
    real = create_part.trigger_skills_for_child

    async def _tighten(*args, **kwargs):
        caller.memory_mode = "temporary"
        return await real(*args, **kwargs)

    monkeypatch.setattr(create_part, "trigger_skills_for_child", _tighten)

    assert _refused(state, caller).code == "ephemeral_caller"
    assert state.creator_slot_count(caller.key) == 0


def test_a_caller_turned_private_before_resolution_gets_a_private_child(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    real = create_part.read_session_execution

    def _tighten(*args, **kwargs):
        caller.memory_mode = "incognito"
        return real(*args, **kwargs)

    monkeypatch.setattr(create_part, "read_session_execution", _tighten)

    child = state.get_slot(_create(state, caller)["target"])

    assert child.memory_mode == "incognito"


@pytest.mark.parametrize(
    "caller_mode, child_mode, admitted",
    [
        ("persistent", "persistent", True),
        ("persistent", "temporary", True),
        ("incognito", "incognito", True),
        ("incognito", "temporary", True),
        ("incognito", "persistent", False),
        ("temporary", "temporary", True),
        ("temporary", "incognito", False),
        ("temporary", "persistent", False),
        ("incognito", None, False),
        ("temporary", "", False),
        ("incognito", "secret", False),
    ],
)
def test_the_child_must_be_at_least_as_private(caller_mode, child_mode, admitted):
    if admitted:
        refuse_looser_child(caller_mode, child_mode)
        return
    with pytest.raises(sc.SessionControlError) as exc:
        refuse_looser_child(caller_mode, child_mode)
    assert exc.value.code == "ephemeral_caller"


def test_an_unknown_caller_mode_fails_closed(tmp_path):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    caller.memory_mode = "secret"

    assert _refused(state, caller).code == "memory_unavailable"
    assert state.creator_slot_count(caller.key) == 0


@pytest.mark.parametrize("mode", PRIVATE)
def test_a_private_caller_still_cannot_fork(tmp_path, mode):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode=mode)

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(sc.fork_session(state, caller_session_key=_key(caller)))

    assert exc.value.code == "ephemeral_caller"


# --- the child stays unaddressable, apart from its one seed -------------------------


@pytest.mark.parametrize("mode", PRIVATE)
def test_the_child_is_unaddressable_without_the_seed(tmp_path, turns, mode):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode=mode)
    child = state.get_slot(_create(state, caller)["target"])
    peer = state.get_or_create_slot("chat-peer")

    for sender in (caller, peer):
        with pytest.raises(sc.SessionControlError) as exc:
            asyncio.run(
                sc.send_to_target(
                    state, caller_session_key=_key(sender), target=child.key, message="hi"
                )
            )
        assert exc.value.code == "ephemeral_target"
    with pytest.raises(sc.SessionControlError) as exc:
        sc.authorize_target(
            state, caller_session_key=_key(caller), target=child.key, operation="read"
        )
    assert exc.value.code == "ephemeral_target"
    assert turns == []


def test_a_seed_from_anyone_but_the_creator_is_refused(tmp_path, turns):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode="temporary")
    child = state.get_slot(_create(state, caller)["target"])
    other = state.get_or_create_slot("chat-2", memory_mode="temporary")

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.send_to_target(
                state, caller_session_key=_key(other), target=child.key, message="hi", seed=True
            )
        )

    assert exc.value.code == "ephemeral_target"
    assert getattr(child, EPHEMERAL_SEED_ATTR) == caller.key
    assert turns == []


def test_a_seed_into_a_child_looser_than_its_creator_now_is_refused(tmp_path, turns):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode="incognito")
    child = state.get_slot(_create(state, caller)["target"])
    caller.memory_mode = "temporary"

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.send_to_target(
                state, caller_session_key=_key(caller), target=child.key, message="hi", seed=True
            )
        )

    assert exc.value.code == "ephemeral_caller"
    assert turns == []


@pytest.mark.parametrize("mode", PRIVATE)
def test_the_create_route_delivers_the_seed_once(tmp_path, turns, mode):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode=mode)

    status, body = _route_create(state, caller, {"title": "worker", "message": "do the thing"})

    assert status == 200, body
    target = body["target"]
    assert "delivery_error" not in body, body
    assert body["delivery"]["ok"] is True
    assert len(turns) == 1
    assert turns[0][0] == target
    assert turns[0][1].rstrip().endswith("do the thing")
    child = state.get_slot(target)
    assert child.memory_mode == mode
    assert child.is_restricted is True
    assert child.blocks_reads is (mode == "temporary")
    assert getattr(child, EPHEMERAL_SEED_ATTR) == ""
    # The seed is spent: the creator's next send meets the usual refusal.
    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.send_to_target(
                state, caller_session_key=_key(caller), target=target, message="more", seed=True
            )
        )
    assert exc.value.code == "ephemeral_target"
    assert len(turns) == 1


@pytest.mark.parametrize("mode", PRIVATE)
def test_the_child_is_listed_in_the_sidebar(tmp_path, mode):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1", memory_mode=mode)
    child = state.get_slot(_create(state, caller)["target"])

    rows = asyncio.run(slot_list_pass.shared_slot_list(state))

    assert child.key in {row["key"] for row in rows}
