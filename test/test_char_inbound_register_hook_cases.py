"""Characterization: the ``register_hook`` cases the case matrix found unpinned.

Event-routing plan, Phase 0, matrix ``inbound.md`` section RH. Each test pins what
``main`` does today for one row (its id opens the docstring): the tool's own
answers and what a callback through ``POST /api/hooks/agent`` gets from the
registration. ``hooks.json`` lives in the per-test data home; no turn runs.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row
from webhooks_api_helpers import wired_fixture  # noqa: F401
from webhooks_api_helpers import _payload, _req

from kiro_crew import execution_context, webhooks
from kiro_crew.dashboard.handlers import hooks as H
from kiro_crew.execution_context import (
    bind_session_execution,
    clear_session_execution,
    execution_for_store,
    execution_from_record,
)
from kiro_crew.mcp_tools import control
from kiro_crew.testing.clock import ManualClock
from kiro_crew.validation import ValidationError


@pytest.fixture
def no_sel():
    with patch.object(control.mcp_core, "sel", return_value=MagicMock()):
        yield


def _hooks_path():
    return control.mcp_core.config_dir() / "hooks.json"


def _bytes():
    path = _hooks_path()
    return path.read_bytes() if path.exists() else None


def _register(hook_id: str, summary: str, caller: str = "") -> str:
    with patch.object(control.mcp_core, "_resolve_session_key_strict", return_value=caller):
        return control.register_hook(
            "register_hook", {"hook_id": hook_id, "context_summary": summary}
        )


def _member_record() -> dict:
    rec = execution_for_store("").to_record()
    rec.update(
        member_id="m1",
        store={"store_id": "m1-store", "member_id": "m1"},
        selection_kind="member",
        template_id="t",
        selection_name="m1",
    )
    return rec


@pytest.mark.parametrize(
    "args, field",
    [
        ({"hook_id": "x" * 501, "context_summary": "c"}, "hook_id"),
        ({"hook_id": "h", "context_summary": "x" * 5001}, "context_summary"),
    ],
)
def test_an_oversize_id_or_summary_is_refused_by_the_schema(no_sel, args, field) -> None:
    """RH-05: ``hook_id`` over 500 or ``context_summary`` over 5,000 characters is a
    ``ValidationError`` and nothing is written."""
    before = _bytes()
    with pytest.raises(ValidationError, match=field):
        control.register_hook("register_hook", args)
    assert _bytes() == before


def test_an_unreadable_caller_identity_writes_nothing(no_sel, monkeypatch) -> None:
    """RH-07: when the caller's execution identity cannot be read the tool answers
    one fixed line and never falls back to Global."""

    def unreadable(key: str):
        raise ValueError("identity store down")

    monkeypatch.setattr(execution_context, "capture_session_execution", unreadable)
    before = _bytes()
    out = _register("h", "c", caller="dashboard:x")
    assert out == "Error: the hook's execution identity is unavailable; Global was not used"
    assert _bytes() == before


def test_registering_the_same_id_again_overwrites_it(no_sel, monkeypatch) -> None:
    """RH-08: a second registration of one id replaces its summary and its time."""
    clock = ManualClock(start=1_700_000_000.0)
    clock.install(monkeypatch, control.mcp_core)
    _register("same", "first")
    clock.advance(60)
    _register("same", "second")
    stored = json.loads(_hooks_path().read_text(encoding="utf-8"))
    assert list(stored) == ["same"]
    assert stored["same"]["context_summary"] == "second"
    assert stored["same"]["registered_at"] == 1_700_000_060.0


def test_an_id_another_member_registered_is_refused(no_sel) -> None:
    """RH-09: a Global caller cannot take over an id a member registered."""
    path = _hooks_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"session_key": "hook:h", "execution_context": _member_record(), "context_summary": "m"}
    path.write_text(json.dumps({"h": row}), encoding="utf-8")
    before = _bytes()
    assert _register("h", "mine now") == "Error: this hook belongs to another member"
    assert _bytes() == before


def test_an_unknown_hook_id_gets_no_context_and_runs_as_its_own_key(wired) -> None:
    """RH-17: a callback for an id with no registration gets no restored context,
    and its identity is captured for the key itself (persistent, Global)."""
    seeded = {"known": {"session_key": "hook:known", "context_summary": "k", "registered_at": 1.0}}
    (wired / "hooks.json").write_text(json.dumps(seeded), encoding="utf-8")
    assert H._load_hook_context("other") == ""
    execution = H._load_hook_execution("hook:other")
    assert execution.memory_mode == "persistent" and execution.member_id is None


def _turn_state() -> MagicMock:
    state = MagicMock(memory_startup_task=None)
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.record_failure = AsyncMock()
    state.slack_client = None
    state.owner_id = None
    state.notify = MagicMock()
    return state


@pytest.mark.asyncio
async def test_a_registration_is_reused_by_every_callback(wired, monkeypatch) -> None:
    """RH-19: a registration is not consumed: two callbacks on the key both get its
    context restored, and the entry stays in ``hooks.json``.

    Finding: the plan's component table calls the ``register_hook`` binding
    "one-shot" and the inventory "one-shot-ish"; the code never removes an entry
    on a callback (inbound-webhooks.md agrees with the code).
    """
    clock = ManualClock(start=1_700_000_000.0)
    clock.install(monkeypatch, webhooks)
    row = {
        "session_key": "hook:loop",
        "context_summary": "step 2 pending",
        "registered_at": clock.time(),
    }
    (wired / "hooks.json").write_text(json.dumps({"loop": row}), encoding="utf-8")
    seen: list[str] = []

    async def inner(state, session_key, message, agent, **kwargs):
        seen.append(message)
        return "ok"

    monkeypatch.setattr(H, "_run_hook_inner", inner)
    for _ in range(2):
        await H._hook_semaphore.acquire()
        await H._run_hook_agent(_turn_state(), "hook:loop", "go", "Loop", None, False, 60)
    assert len(seen) == 2
    assert all(m.startswith("=== Restored Context") and "step 2 pending" in m for m in seen)
    assert "loop" in json.loads((wired / "hooks.json").read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_any_source_that_passes_the_door_resumes_a_registration(wired, monkeypatch) -> None:
    """RH-24: a callback is authorized by the door alone: a second source's token
    resumes a registration it never made, as the identity recorded for it."""
    record = execution_for_store("").to_record()
    row = {"session_key": "hook:deploy", "execution_context": record, "context_summary": "d"}
    (wired / "hooks.json").write_text(json.dumps({"deploy": row}), encoding="utf-8")
    webhooks.token_store().create("Registrar", False)
    other, _secret, _entry = webhooks.token_store().create("Some other source", False)
    got: list = []

    async def run(state, session_key, *args, execution_context=None, **kwargs):
        got.append((session_key, execution_context))
        H._hook_inflight_sessions.discard(session_key)
        H._hook_semaphore.release()
        return ("completed", "")

    monkeypatch.setattr(H, "_run_hook_agent", run)
    req = _req(
        "POST",
        "/api/hooks/agent",
        {"message": "deployed", "sessionKey": "hook:deploy"},
        headers={"Authorization": f"Bearer {other}"},
    )
    req.app["state"]._background_tasks = set()
    resp = await H.api_hooks_agent(req)
    assert resp.status == 200
    task = next(iter(req.app["state"]._background_tasks), None)
    if task is not None:
        await task
    assert got == [("hook:deploy", execution_from_record(row))]


@pytest.mark.asyncio
async def test_a_callback_whose_identity_changed_since_registration_is_refused() -> None:
    """RH-25: when the hook key already carries another identity (here a temporary
    one), the callback turn refuses before it opens any session."""
    key = "hook:char-rh25"
    bind_session_execution(key, execution_for_store("", memory_mode="temporary"))
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(side_effect=AssertionError("no session is opened"))
    state = MagicMock(sessions=sessions)
    try:
        with pytest.raises(ValueError, match="no longer matches its registered execution"):
            await H._run_hook_inner(
                state, key, "go", None, execution_context=execution_for_store("")
            )
    finally:
        clear_session_execution(key)


@pytest.mark.asyncio
async def test_a_corrupt_hooks_file_at_callback_is_a_503(wired) -> None:
    """RH-27: a callback while ``hooks.json`` cannot be parsed is 503
    ``memory_unavailable`` (inferred row confirmed), and claims nothing."""
    (wired / "hooks.json").write_text("{bad", encoding="utf-8")
    raw, _secret, _entry = webhooks.token_store().create("CI", False)
    req = _req(
        "POST",
        "/api/hooks/agent",
        {"message": "hi", "sessionKey": "hook:any"},
        headers={"Authorization": f"Bearer {raw}"},
    )
    resp = await H.api_hooks_agent(req)
    assert resp.status == 503
    assert (await _payload(resp))["code"] == "memory_unavailable"
    assert H._hook_inflight_sessions == set()
