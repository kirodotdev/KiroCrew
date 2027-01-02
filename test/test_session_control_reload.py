"""``session_reload``: relaunch a created session's agent process from another session.

The verb shares ``chat_handlers.reload_slot_session`` with the tab menu's Reload
session route. These tests cover the verb's own gate (created-by, self, remote,
busy, queued, sub-agents, the usual containment), that the transcript is left as
it was plus one notice naming the caller, the SEL trail, the HTTP route and the
MCP tool's rendering.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from session_helpers import _mock_provider_factory, cfg_fixture  # noqa: F401

from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.mcp_dashboard import TABLE
from kiro_crew.mcp_tools.dashboard_client import DashboardRequest, InMemoryDashboardClient
from kiro_crew.mcp_tools.table import Caller, ToolContext
from kiro_crew.testing.wait import until_parked


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)


@pytest.fixture
def eager(monkeypatch):
    spawn = MagicMock(return_value=None)
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", spawn)
    return spawn


@pytest.fixture
def audits(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(sc, "_audit", lambda **kw: calls.append(kw))
    return calls


def _key(slot) -> str:
    return slot_history_key(slot)


def _idle_provider():
    provider = MagicMock()
    provider.has_active_turn = MagicMock(return_value=False)
    return provider


def _world(tmp_path, *, created: bool = True):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    target = state.get_or_create_slot("chat-2")
    if created:
        target._created_by = caller.key
    state.sessions.get_provider = MagicMock(return_value=_idle_provider())
    state.sessions.reset = AsyncMock(return_value=True)
    return state, caller, target


def _reload(state, caller, target: str = "chat-2") -> dict:
    return asyncio.run(sc.reload_target(state, caller_session_key=_key(caller), target=target))


def _refused(state, caller, target: str = "chat-2") -> sc.SessionControlError:
    with pytest.raises(sc.SessionControlError) as exc:
        _reload(state, caller, target)
    return exc.value


def _nothing_happened(state, target, before: list, eager) -> None:
    state.sessions.reset.assert_not_awaited()
    assert target.messages == before
    eager.assert_not_called()


# ── Happy path ───────────────────────────────────────────────────────────────


def test_a_created_idle_session_is_reset_and_respawned(tmp_path, eager, audits):
    state, caller, target = _world(tmp_path)

    out = _reload(state, caller)

    assert out == {"ok": True, "target": "chat-2"}
    state.sessions.reset.assert_awaited_once_with(
        "dashboard:chat-2", skip_if_busy=True, forget_unused_start=True
    )
    eager.assert_called_once()
    assert eager.call_args.kwargs.get("allow_resume") is True
    assert audits[-1]["operation"] == "reload"
    assert audits[-1]["outcome"] == "allowed"
    assert audits[-1]["caller_session_key"] == _key(caller)
    assert audits[-1]["slot_key"] == "chat-2"


def test_a_reload_whose_reset_dropped_an_unused_start_respawns_fresh(tmp_path, eager, audits):
    """A start no turn prompted loses its resume pointer in the reset, so the
    respawn is a fresh eager start: a resume prefetch would find no pointer and
    start nothing."""
    state, caller, _target = _world(tmp_path)
    state.sessions.fresh_start_unclaimed = MagicMock(return_value=True)

    _reload(state, caller)

    eager.assert_called_once()
    assert eager.call_args.kwargs.get("allow_resume") is False


def test_a_reload_of_a_session_a_turn_claimed_still_resumes(tmp_path, eager, audits):
    state, caller, _target = _world(tmp_path)
    state.sessions.fresh_start_unclaimed = MagicMock(return_value=False)

    _reload(state, caller)

    assert eager.call_args.kwargs.get("allow_resume") is True


def test_the_transcript_is_untouched_except_one_notice_naming_the_caller(tmp_path, eager):
    """Mutation guard: a reload that rewrote or dropped history, or appended an
    unattributed notice, fails here. The one row after the notice says how the
    respawn ended (here: eager spawn is off, so nothing was scheduled)."""
    state, caller, target = _world(tmp_path)
    state.sessions.has_session = MagicMock(return_value=False)
    target.append("user", "hello", "msg msg-u")
    target.append("assistant", "hi there", "msg msg-a")
    before = [dict(m) for m in target.messages]

    _reload(state, caller)

    assert target.messages[: len(before)] == before
    assert len(target.messages) == len(before) + 2
    outcome = target.messages[-1]
    assert outcome["meta"]["kind"] == "session_reload"
    assert outcome["content"] == "The reloaded agent starts with the next message."
    notice = target.messages[-2]
    assert notice["role"] == "assistant"
    assert notice["meta"]["kind"] == "session_reload"
    assert notice["meta"]["kind"] == "session_reload"
    assert "reloaded_by" not in notice["meta"]
    assert "Reloading session" in notice["content"]
    assert "`chat-1`" in notice["content"]


def test_the_agent_model_and_workspace_are_kept(tmp_path, eager):
    state, caller, target = _world(tmp_path)
    target.model = "some-model"
    before = (target.agent, target.model, target.workspace)

    _reload(state, caller)

    assert (target.agent, target.model, target.workspace) == before


# ── Scope ────────────────────────────────────────────────────────────────────


def test_a_session_the_caller_did_not_create_is_refused(tmp_path, eager, audits):
    """The owner's own tab is reachable by session_stop, but not by reload."""
    state, caller, target = _world(tmp_path, created=False)
    before = list(target.messages)

    err = _refused(state, caller)

    assert err.code == "not_creator"
    _nothing_happened(state, target, before, eager)
    assert audits[-1]["outcome"] == "denied"
    assert audits[-1]["detail"] == {"code": "not_creator"}


def test_a_session_created_by_someone_else_is_refused(tmp_path, eager):
    state, caller, target = _world(tmp_path, created=False)
    target._created_by = "chat-9"

    assert _refused(state, caller).code == "not_creator"
    state.sessions.reset.assert_not_awaited()


def test_self_reload_is_refused(tmp_path, eager):
    state, caller, _target = _world(tmp_path)
    before = list(caller.messages)

    err = _refused(state, caller, target="chat-1")

    assert err.code == "self_target"
    _nothing_happened(state, caller, before, eager)


def test_a_channel_linked_target_is_refused(tmp_path, eager):
    state, caller, target = _world(tmp_path)
    target.linked_session_key = "slack:1786300000.000100"

    assert _refused(state, caller).code == "linked_session_target"
    state.sessions.reset.assert_not_awaited()


def test_an_incognito_target_is_refused(tmp_path, eager):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    hidden = state.get_or_create_slot("chat-hidden", memory_mode="incognito")
    hidden._created_by = caller.key
    state.sessions.reset = AsyncMock(return_value=True)

    assert _refused(state, caller, target="chat-hidden").code == "ephemeral_target"
    state.sessions.reset.assert_not_awaited()


def test_a_remote_crew_target_is_refused(tmp_path, eager):
    state, caller, target = _world(tmp_path)
    target.executor = "remote"

    assert _refused(state, caller).code == "relay_archive_read_only"
    state.sessions.reset.assert_not_awaited()


# ── Busy ─────────────────────────────────────────────────────────────────────


def _running(slot):
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    return slot


def test_a_running_turn_is_refused(tmp_path, eager):
    state, caller, target = _world(tmp_path)
    _running(target)
    before = list(target.messages)

    err = _refused(state, caller)

    assert err.code == "target_busy"
    _nothing_happened(state, target, before, eager)


def test_a_turn_the_provider_reports_is_refused(tmp_path, eager):
    from kiro_crew.providers.base import LLMProvider

    state, caller, target = _world(tmp_path)
    busy = MagicMock(spec=LLMProvider)
    busy.has_active_turn = MagicMock(return_value=True)
    state.sessions.get_provider = MagicMock(return_value=busy)

    assert _refused(state, caller).code == "target_busy"
    state.sessions.reset.assert_not_awaited()


def test_queued_messages_are_refused(tmp_path, eager):
    """A queue about to drain is work the caller would pull the process out from under."""
    state, caller, target = _world(tmp_path)
    target._queue.append({"id": "q1", "content": "next"})

    assert _refused(state, caller).code == "target_busy"
    state.sessions.reset.assert_not_awaited()
    assert target._queue == [{"id": "q1", "content": "next"}]


def test_attached_subagents_are_refused(tmp_path, monkeypatch, eager):
    state, caller, target = _world(tmp_path)

    async def _children(*_a, **_kw):
        return chat_handlers.web.json_response(
            {"error": "sub-agents are running", "code": "slot_subagents_running"}, status=409
        )

    monkeypatch.setattr(chat_handlers, "_subagents_attached_response", _children)
    before = list(target.messages)

    assert _refused(state, caller).code == "target_busy"
    _nothing_happened(state, target, before, eager)


_RELOAD_BUSY = (
    "session busy, not reloaded: it has a turn, queued messages or sub-agents in flight. "
    "Wait until it is idle and retry."
)


@pytest.mark.parametrize(
    ("detail", "named"),
    [
        (
            {
                "runs": [{"id": "r1", "state": "stalled"}],
                "queued": [{"id": "q1", "state": "retry_wait"}],
                "queued_partial": False,
            },
            "Still running or queued: r1 (stalled), q1 (retry_wait).",
        ),
        (
            {"runs": None, "queued": [], "queued_partial": False},
            "Some sub-agents could not be checked.",
        ),
        (
            {"runs": [], "queued": [{"id": "q1", "state": "queued"}], "queued_partial": True},
            "Still running or queued: q1 (queued). Some sub-agents could not be checked.",
        ),
    ],
    ids=["named", "unchecked", "partial"],
)
def test_a_subagent_refusal_names_what_keeps_the_target_attached(
    tmp_path, monkeypatch, eager, detail, named
):
    """Both busy paths, the verb's own probe and the teardown's 409, name the
    runs and queued spawns the 409 carries, and say when some could not be checked."""
    state, caller, _target = _world(tmp_path)
    body = {"error": "sub-agents are running", "code": "slot_subagents_running", **detail}

    async def _children(*_a, **_kw):
        return chat_handlers.web.json_response(body, status=409)

    monkeypatch.setattr(chat_handlers, "_subagents_attached_response", _children)

    assert _refused(state, caller).message == f"{_RELOAD_BUSY} {named}"
    assert sc._reload_route_refusal(409, body).message == f"{_RELOAD_BUSY} {named}"


def test_a_turn_starting_inside_the_locks_is_refused(tmp_path, monkeypatch, eager):
    """The busy probe runs again inside the teardown's locks. Mutation guard:
    passing the route's provider-only probe would miss a cold-starting turn."""
    state, caller, target = _world(tmp_path)
    # The first probe is the verb's own, before any lock; a turn dispatched
    # after it is visible only to the probe the teardown runs under its locks.
    original_lock = chat_handlers._slot_switch_session_lock

    def _lock_then_start(session_key):
        _running(target)
        return original_lock(session_key)

    monkeypatch.setattr(chat_handlers, "_slot_switch_session_lock", _lock_then_start)

    assert _refused(state, caller).code == "target_busy"
    state.sessions.reset.assert_not_awaited()


def test_a_declined_reset_under_a_racing_turn_is_busy(tmp_path, eager):
    """The shared teardown's post-reset re-check reports its own 409 as target_busy."""
    state, caller, target = _world(tmp_path)
    idle = _idle_provider()
    busy = MagicMock()
    busy.has_active_turn = MagicMock(return_value=True)
    probes = iter([idle, idle, idle])
    state.sessions.get_provider = MagicMock(side_effect=lambda _k: next(probes, busy))
    state.sessions.reset = AsyncMock(return_value=False)
    before = list(target.messages)

    assert _refused(state, caller).code == "target_busy"
    assert target.messages == before
    eager.assert_not_called()


# ── Re-authorization inside the locks ────────────────────────────────────────


async def _queued_on(lock: asyncio.Lock) -> None:
    """Yield until a waiter is parked on *lock*, so the verb has passed its first gate."""
    await until_parked(lock, describe=lambda: "the reload never queued on the slot lock")


def test_a_target_linked_while_queued_on_its_lock_is_refused(tmp_path, eager):
    """The gate re-runs after the slot-lock await. Mutation guard: authorizing
    once before the lock lets the teardown land on a channel-backed session."""
    state, caller, target = _world(tmp_path)

    async def _run():
        await target._lock.acquire()
        job = asyncio.create_task(
            sc.reload_target(state, caller_session_key=_key(caller), target="chat-2")
        )
        await _queued_on(target._lock)
        target.linked_session_key = "slack:1786300000.000100"
        target._lock.release()
        return await job

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(_run())

    assert exc.value.code == "linked_session_target"
    state.sessions.reset.assert_not_awaited()
    eager.assert_not_called()


def test_a_target_replaced_while_queued_on_its_lock_is_refused(tmp_path, eager):
    state, caller, target = _world(tmp_path)

    async def _run():
        await target._lock.acquire()
        job = asyncio.create_task(
            sc.reload_target(state, caller_session_key=_key(caller), target="chat-2")
        )
        await _queued_on(target._lock)
        replacement = MagicMock()
        state._slots["chat-2"] = replacement
        target._lock.release()
        return await job

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(_run())

    assert exc.value.code == "target_replaced"
    state.sessions.reset.assert_not_awaited()


def test_a_target_linked_during_the_reset_is_reported_and_audited(tmp_path, eager, audits):
    """The post-reset gate refusal must not escape as a plain refusal. Mutation
    guard: letting it propagate reports linked_session_target ("nothing
    happened") for a process that is already gone, and skips the audit."""
    state, caller, target = _world(tmp_path)
    before = list(target.messages)

    async def _reset_then_link(_session_key, **_kw):
        target.linked_session_key = "slack:1786300000.000100"
        return True

    state.sessions.reset = AsyncMock(side_effect=_reset_then_link)

    err = _refused(state, caller)

    assert err.code == "target_changed_during_reload"
    assert "linked_session_target" in str(err)
    state.sessions.reset.assert_awaited_once()
    assert target.messages == before
    eager.assert_not_called()
    assert audits[-1]["outcome"] == "denied"
    assert audits[-1]["detail"]["code"] == "target_changed_during_reload"
    assert audits[-1]["detail"]["gate_code"] == "linked_session_target"


def test_a_target_linked_during_the_children_probe_is_refused(tmp_path, monkeypatch, eager):
    """The gate re-runs after the in-lock children probe, which is an await.
    Mutation guard: without that re-check a channel link landing during the
    probe reaches the teardown on authorization read before it."""
    state, caller, target = _world(tmp_path)
    calls = []

    async def _link_on_second_probe(*_a, **_kw):
        # The first call is the verb's own pre-lock probe; the second is the
        # teardown's, inside both locks.
        calls.append(1)
        if len(calls) == 2:
            target.linked_session_key = "slack:1786300000.000100"
        return None

    monkeypatch.setattr(chat_handlers, "_subagents_attached_response", _link_on_second_probe)
    before = list(target.messages)

    err = _refused(state, caller)

    assert len(calls) == 2
    assert err.code == "linked_session_target"
    state.sessions.reset.assert_not_awaited()
    assert target.messages == before
    eager.assert_not_called()


def test_a_target_replaced_during_the_reset_is_reported_and_audited(tmp_path, eager, audits):
    """A slot swap after the reset is the same "process gone, no notice" state
    as a post-reset gate refusal. Mutation guard: answering target_replaced
    ("not reloaded") misreports a torn-down process and audits the wrong code."""
    state, caller, target = _world(tmp_path)
    before = list(target.messages)

    async def _reset_then_replace(_session_key, **_kw):
        state._slots["chat-2"] = MagicMock()
        return True

    state.sessions.reset = AsyncMock(side_effect=_reset_then_replace)

    err = _refused(state, caller)

    assert err.code == "target_changed_during_reload"
    state.sessions.reset.assert_awaited_once()
    assert target.messages == before
    eager.assert_not_called()
    assert audits[-1]["detail"]["code"] == "target_changed_during_reload"
    assert audits[-1]["detail"]["gate_code"] == "slot_replaced"


# ── Teardown failures ────────────────────────────────────────────────────────


def test_a_shutdown_raise_after_the_pop_still_completes_the_reload(tmp_path, eager, audits):
    """SessionManager.reset pops the session before its shutdown can raise.
    Mutation guard: letting that raise escape answers 500 with no notice, no
    respawn and no audit for a process that is already gone."""
    state, caller, target = _world(tmp_path)

    async def _pop_then_raise(_session_key, **_kw):
        state.sessions.get_provider = MagicMock(return_value=None)
        raise RuntimeError("provider shutdown failed")

    state.sessions.reset = AsyncMock(side_effect=_pop_then_raise)

    out = _reload(state, caller)

    assert out["ok"] is True
    assert out["warning"] == chat_handlers._TEARDOWN_INCOMPLETE_WARNING
    assert target.messages[-1].get("meta", {}).get("kind") == chat_handlers.SESSION_RELOAD_KIND
    eager.assert_called_once()
    assert audits[-1]["outcome"] == "allowed"
    assert audits[-1]["detail"]["warning"] == chat_handlers._TEARDOWN_INCOMPLETE_WARNING


def test_a_raise_before_the_pop_is_reported_and_audited(tmp_path, eager, audits):
    """The same provider still registered means nothing was torn down.
    Mutation guard: an uncaught raise is a bare 500 with no audit."""
    state, caller, target = _world(tmp_path)
    before = list(target.messages)
    state.sessions.reset = AsyncMock(side_effect=RuntimeError("unblock failed"))

    err = _refused(state, caller)

    assert err.code == "reload_failed"
    assert err.status == 500
    assert target.messages == before
    eager.assert_not_called()
    assert audits[-1]["outcome"] == "denied"
    assert audits[-1]["detail"]["code"] == "reload_failed"


# ── Route ────────────────────────────────────────────────────────────────────


def _request(state, caller, *, internal: bool, body: dict):
    request = MagicMock()
    request.app = {"state": state}
    request.path = "/api/session-control/reload"
    request.method = "POST"
    request.headers = {"X-Session-Key": _key(caller)}
    request.query = {}
    request.get = lambda key, default=None: (
        True if (key in ("internal_auth", "peer_verified") and internal) else default
    )

    async def _json():
        return body

    request.json = _json
    return request


def test_route_without_the_secret_is_forbidden(tmp_path, eager):
    state, caller, _target = _world(tmp_path)
    req = _request(state, caller, internal=False, body={"target": "chat-2"})

    resp = asyncio.run(handlers_sc.api_session_control_reload(req))

    assert resp.status == 403
    state.sessions.reset.assert_not_awaited()


def test_route_reloads_and_answers_the_target(tmp_path, eager):
    state, caller, _target = _world(tmp_path)
    req = _request(state, caller, internal=True, body={"target": "chat-2"})

    resp = asyncio.run(handlers_sc.api_session_control_reload(req))

    assert resp.status == 200
    assert json.loads(resp.body) == {"ok": True, "target": "chat-2"}


def test_route_renders_busy_as_409(tmp_path, eager):
    state, caller, target = _world(tmp_path)
    _running(target)
    req = _request(state, caller, internal=True, body={"target": "chat-2"})

    resp = asyncio.run(handlers_sc.api_session_control_reload(req))

    assert resp.status == 409
    assert json.loads(resp.body)["code"] == "target_busy"


def test_the_route_is_in_the_strict_internal_set():
    """Off this set the caller's X-Internal-Secret is ignored and the tool is
    unreachable in production."""
    from kiro_crew.dashboard.server import _STRICT_INTERNAL_API_PATHS

    assert "/api/session-control/reload" in _STRICT_INTERNAL_API_PATHS


# ── MCP tool ─────────────────────────────────────────────────────────────────

_VERIFIED = "dashboard:chat-verified"


def _tool(name: str, args: dict, route: str, reply: dict) -> tuple[str, list[DashboardRequest]]:
    """One frame of ``name`` as the verified caller, against one dashboard route."""
    dash = InMemoryDashboardClient({route: reply})
    out = TABLE.call(name, args, ToolContext(dash, Caller.strict(_VERIFIED)))
    return out, dash.requests


def test_tool_carries_the_verified_key_and_reports_the_reload():
    out, (post,) = _tool(
        "session_reload",
        {"target": "chat-2"},
        "POST /api/session-control/reload",
        {"ok": True, "target": "chat-2"},
    )
    assert post.path == "/api/session-control/reload"
    assert post.body == {"target": "chat-2"}
    assert post.session_key == _VERIFIED
    assert "`chat-2` is relaunching its agent process" in out


def test_tool_reports_a_busy_refusal_as_an_error():
    out, _ = _tool(
        "session_reload",
        {"target": "chat-2"},
        "POST /api/session-control/reload",
        {"error": "session busy, not reloaded"},
    )
    assert out.startswith("Error:")
    assert "session busy, not reloaded" in out


def test_tool_reports_a_changed_target_as_reset_not_refused():
    """Mutation guard: the generic error branch tells the agent the reload
    did not happen for a process that was already torn down."""
    out, _ = _tool(
        "session_reload",
        {"target": "chat-2"},
        "POST /api/session-control/reload",
        {
            "error": "session changed during the reload",
            "code": "target_changed_during_reload",
        },
    )
    assert "could not reload" not in out
    assert "was reset" in out


def test_tool_reads_the_changed_target_code_before_any_error():
    """The code decides even on a reply with no ``error`` beside it.

    Mutation guard: checking the error first answers this as a plain reload.
    """
    out, _ = _tool(
        "session_reload",
        {"target": "chat-2"},
        "POST /api/session-control/reload",
        {"ok": True, "code": "target_changed_during_reload"},
    )
    assert "was reset" in out and "is relaunching" not in out


def test_tool_reports_a_degraded_teardown_as_a_completed_reload():
    out, _ = _tool(
        "session_reload",
        {"target": "chat-2"},
        "POST /api/session-control/reload",
        {
            "ok": True,
            "target": "chat-2",
            "warning": "old session teardown incomplete",
        },
    )
    assert "is relaunching" in out
    assert "old session teardown incomplete" in out


def test_tool_takes_no_agent_model_or_workspace():
    from kiro_crew.mcp_dashboard import _tool_definitions

    (tool,) = [t for t in _tool_definitions() if t["name"] == "session_reload"]
    assert set(tool["inputSchema"]["properties"]) == {"target"}


def _payer_world(tmp_path, cfg, monkeypatch):
    """The channel host's payer on the real reload, reset and registry, for ``chat-1``:
    ``ask`` is one ask of the payer, ``owe`` leaves another caller's reload owed."""
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.channel_host import boot
    from kiro_crew.dashboard import crewmate_worker_reload as reloads
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.session import SessionManager

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    mgr = state.sessions = SessionManager(cfg, provider_factory=_mock_provider_factory())
    monkeypatch.setattr(bt, "provider_session", lambda provider: ("sid-a", bt.BACKEND_KAS))
    monkeypatch.setattr(reloads, "RETRY_SECS", 0)
    w = SimpleNamespace(state=state, slot=slot, mgr=mgr, bt=bt, reloads=reloads, ran=[], turn=False)
    w.key = effective_session_key(slot)
    w.record = lambda: bt.STORE.upsert("sid-a", bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
    w.host = lambda: w.ran.append("host")
    w.ask = lambda: boot._reload_unheld(SimpleNamespace(dashboard_state=state), w.key, w.host)

    async def start(owed: bool) -> None:
        w.provider, _, _ = await mgr.get_or_create(w.key)
        w.provider.agent_turn_pending = lambda: False
        w.provider.has_active_turn = lambda: w.turn
        if owed:  # asked for mid-turn by another caller, with its own notice and callback
            w.turn = True
            await reloads.reload_if_idle(
                state, slot, notice="first", on_reloaded=lambda: w.ran.append("first")
            )
            w.turn = False

    async def turn_ends() -> None:
        reloads.note_turn_end(state, slot)
        await asyncio.gather(*getattr(state, "_crewmate_reload_tasks", ()))

    w.start, w.turn_ends = start, turn_ends
    return w


_JOB_AT = ("first look", "reload:pre_reset", "reset:pre_pop", "registry", "retry")
_HOLDS = [("turn", "first look"), ("turn", "reload:pre_reset"), ("sub-agent", "first look")]


@pytest.mark.parametrize("owed", [False, True])
@pytest.mark.parametrize(
    ("what", "where"), [*(("job", at) for at in _JOB_AT), *_HOLDS, ("reload", "first look")]
)
def test_issue_56763_the_host_s_payer_resets_no_chat_that_a_turn_a_sub_agent_or_a_job_holds(
    tmp_path, eager, cfg, monkeypatch, what, where, owed
):
    """*what* comes to hold the chat at *where* on the way to the session pop.
    ``registry``: while the reset queues on the registry's own lock, held here.
    ``retry``: by a turn that held the first pop off and then ended. ``reload``: the
    slot's lock is held. *owed*: another caller's reload is owed, and stays as it was."""
    w = _payer_world(tmp_path, cfg, monkeypatch)
    mgr, reloads = w.mgr, w.reloads
    reached: list[tuple] = []  # each reset that got as far as its pop
    monkeypatch.setattr(chat_handlers, "_unblock_pending_waits", lambda *a, **_k: reached.append(a))

    async def attached(*a, **k):
        return chat_handlers.web.json_response({"code": "slot_subagents_running"}, status=409)

    def hold() -> None:
        if what == "job":
            w.record()
        elif what == "sub-agent":
            monkeypatch.setattr(chat_handlers, "_subagents_attached_response", attached)
        w.turn = what == "turn"

    async def at(point: str) -> None:
        if point == where or (point, where) == ("reset:post_pop", "retry"):
            hold()
            mgr.release(w.key)  # ``retry``: the turn ends, its job running

    async def run():
        await w.start(owed)
        reloads.also_on_reloaded(w.state, w.slot, w.host)  # as an earlier ask left it
        if where != "retry":
            mgr.release(w.key)
        monkeypatch.setattr(chat_handlers, "_test_interleave", at)
        entry = reloads._owed(w.state).get(w.slot.key)
        if where == "first look":
            hold()
        if what == "reload":
            await w.slot._lock.acquire()
        await mgr._lock.acquire()
        asked = asyncio.ensure_future(w.ask())
        if where == "registry":
            await _queued_on(mgr._lock)
            hold()
        mgr._lock.release()
        return await asked, entry

    outcome, entry = asyncio.run(run())
    assert outcome == reloads.BUSY and mgr.has_session(w.key)
    w.provider.shutdown.assert_not_awaited()
    assert reloads._owed(w.state).get(w.slot.key) == entry and (entry is None) != owed
    assert w.ran == [] and (what != "job" or w.bt.STORE.running("sid-a"))
    if what == "job":
        assert bool(reached) == (where not in ("first look", "reload:pre_reset"))


@pytest.mark.parametrize("racer", ["no turn end", "a turn end"])
def test_issue_56763_the_host_s_payer_runs_a_reload_another_caller_left_owed_once(
    tmp_path, eager, cfg, monkeypatch, racer
):
    """Another caller's reload is owed and its turn-end tries ran out while the chat
    was busy. Once the chat is free the payer claims that reload and runs it: one
    reset, the first notice, each callback once. ``a turn end``: its retry races."""
    w = _payer_world(tmp_path, cfg, monkeypatch)

    async def run():
        await w.start(True)
        w.mgr.release(w.key)
        w.turn = True
        assert await w.ask() == w.reloads.BUSY  # busy: left to the turn end
        await w.turn_ends()  # every try finds the chat busy
        assert w.reloads.is_owed(w.state, w.slot) and w.ran == []
        w.turn = False
        if racer == "a turn end":
            await asyncio.gather(w.turn_ends(), w.ask())
        else:
            assert await w.ask() != w.reloads.BUSY

    asyncio.run(run())
    w.provider.shutdown.assert_awaited_once()
    assert w.ran == ["first", "host"] and not w.reloads.is_owed(w.state, w.slot)
    assert [m["content"] for m in w.slot.messages if m["content"] == "first"] == ["first"]


@pytest.mark.parametrize("ends", [True, False], ids=["job ends", "job runs"])
def test_a_reload_keeps_the_result_of_a_job_that_ends_while_it_waits_for_the_registry(
    tmp_path, eager, cfg, monkeypatch, ends
):
    """The turn that reads the result is still to start, and goes with the session. A job
    that still runs is stopped: its owner's change applies now."""
    w = _payer_world(tmp_path, cfg, monkeypatch)

    async def run():
        await w.start(False)
        w.record()
        w.mgr.release(w.key)
        await w.mgr._lock.acquire()
        asked = asyncio.ensure_future(w.reloads.reload_if_idle(w.state, w.slot))
        await _queued_on(w.mgr._lock)
        if ends:
            w.bt.STORE.upsert("sid-a", w.bt.BACKEND_KAS, "job-1", status=w.bt.STATUS_COMPLETED)
        w.mgr._lock.release()
        return await asked

    assert asyncio.run(run()) == (w.reloads.BUSY if ends else w.reloads.RELOADED)
    assert w.provider.shutdown.await_count == (0 if ends else 1)
    assert w.reloads.is_owed(w.state, w.slot) is ends


def test_issue_56763_only_the_worker_reloads_ask_the_reload_for_a_refusal():
    """Every other caller of ``reload_slot_session`` leaves ``refuse_if`` out: its
    reset is called as before."""
    import ast
    from pathlib import Path

    asks = sorted(
        (path.name, any(k.arg == "refuse_if" for k in node.keywords))
        for path in Path(chat_handlers.__file__).parents[1].rglob("*.py")
        if "reload_slot_session(" in (text := path.read_text(encoding="utf-8"))
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "reload_slot_session"
    )
    # Bot restart, crew update, tab menu, repair, session control, two worker reloads
    assert len(asks) == 7
    assert [name for name, passed in asks if passed] == ["crewmate_worker_reload.py"] * 2
