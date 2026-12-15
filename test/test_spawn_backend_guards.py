"""A delegated session on a backend that does not run its agent's own guards.

``subagent_backend_guards``: what a backend loses of an agent file's guards, the
backends configuration gives, the spawn gate's ladder under the hold (no automatic
rung starts the run, a person is asked, and with nobody to ask it is refused), the
judgement where a sub-agent run and a workflow step really obtain their session,
the line said once, and the run-time failover hop. Agent files are written into the
per-test agents dir the conftest pins. No test asserts user-facing words.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import acp_failover_chain, mate_held_rules
from kiro_crew import subagent_backend_guards as guards
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS,
    ACP_BACKENDS_KNOWN,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import paths
from kiro_crew.subagent_backend_guards import (
    GUARD_FILES,
    GUARD_HOOK,
    GUARD_SHELL,
    GUARD_UNREADABLE,
    GUARD_WEB,
    REFUSED_REASON,
    BackendGuardHold,
    lost_guards,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.usefixtures(
    "healthy_host_memory", "ample_host_free_memory", "close_subagent_managers"
)

_PARENT = "dashboard:chat-guard-parent"
#: A bot's own chat: configuration gives it ``agent.member_acp_backend``.
_MEMBER_CHAT = "dashboard:member-alice"
_HOOKED = "guard-hooked"
_SHELL_LIMITED = "guard-shell"
_UNGUARDED = "guard-none"
#: A backend that runs neither the hook nor the shell limit, and that the test
#: configuration does not give (its default is KAS).
_OFF = "codex"
_PRE_TOOL_USE = {"preToolUse": [{"matcher": "*", "command": "true"}]}


def _write_agent(name: str, spec: dict, root: Path | None = None) -> None:
    agents = root if root is not None else paths.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    (agents / f"{name}.json").write_text(json.dumps({"name": name, **spec}))


@pytest.fixture(autouse=True)
def dash(tmp_path, _floor_monkeypatch):
    """A real dashboard state holding ``_PARENT`` as a person's own tab."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.state import SlotOrigin
    from kiro_crew.slack import handler

    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = ""
    state.get_or_create_slot(_PARENT.removeprefix("dashboard:"), origin=SlotOrigin.USER)
    _floor_monkeypatch.setattr(handler, "get_dashboard_state", lambda: state)
    return state


@pytest.fixture(autouse=True)
def picks(_floor_monkeypatch) -> None:
    from kiro_crew import acp_failover_chain
    from kiro_crew.members_parts import member_sessions

    _floor_monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {})
    # No probe of this machine: the line names no other harness.
    _floor_monkeypatch.setattr(acp_failover_chain, "_available_backends", lambda: [])


@pytest.fixture
def agents() -> None:
    _write_agent(_HOOKED, {"hooks": _PRE_TOOL_USE})
    _write_agent(
        _SHELL_LIMITED,
        {"toolsSettings": {"shell": {"allowedCommands": ["ls"], "denyByDefault": True}}},
    )
    _write_agent(_UNGUARDED, {"description": "no guards"})


def _configure(monkeypatch, **agent: Any) -> Any:
    """Load a configuration whose ``agent`` section has *agent*; returned for changes."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.loader import AgentConfig

    cfg = KiroCrewConfig(agent=AgentConfig(**agent))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda c, *_a, **_k: cfg))
    return cfg


@pytest.fixture
def origin_on_off(monkeypatch) -> Any:
    """Configuration gives ``_PARENT`` ``_OFF``: it is the configured default backend."""
    return _configure(monkeypatch, acp_backend=_OFF)


def _loses_hook(backend: str) -> bool:
    return not (backend == ACP_BACKEND_KIRO or capabilities_for(backend).crew_fires_spec_hooks)


def _loses_shell_allowlist(backend: str) -> bool:
    carried = {ACP_BACKEND_KIRO, ACP_BACKEND_KAS} | set(
        ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS
    )
    return backend not in carried


# --- 1. What is lost, per backend ---------------------------------------------------


@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_the_guards_each_backend_does_not_run(backend):
    assert lost_guards(_HOOKED, "", backend) == ((GUARD_HOOK,) if _loses_hook(backend) else ())
    assert lost_guards(_SHELL_LIMITED, "", backend) == (
        (GUARD_SHELL,) if _loses_shell_allowlist(backend) else ()
    )
    assert lost_guards(_UNGUARDED, "", backend) == ()
    assert lost_guards("guard-absent", "", backend) == ()


def test_kiro_cli_reads_nothing(monkeypatch):
    from kiro_crew.agent_sdk import spec_hooks

    def _never(*_a: object, **_k: object) -> dict:
        raise AssertionError("read on Kiro CLI")

    monkeypatch.setattr(spec_hooks, "_agent_spec", _never)
    assert lost_guards(_HOOKED, "", ACP_BACKEND_KIRO) == ()


def test_an_unreadable_agent_file_is_a_loss_with_no_guard_names():
    (paths.kiro_agents_dir()).mkdir(parents=True, exist_ok=True)
    (paths.kiro_agents_dir() / "guard-broken.json").write_text("{not json")
    assert lost_guards("guard-broken", "", _OFF) == (GUARD_UNREADABLE,)


_GRANTS = {
    "commands": {"shell": {"allowedCommands": ["ls"]}},
    "read-only": {"shell": {"autoAllowReadonly": True}},
    "write-paths": {"write": {"allowedPaths": ["/srv"]}},
    "read-paths": {"read": {"allowedPaths": ["/srv"]}},
    "grep-paths": {"grep": {"allowedPaths": ["/srv"]}},
    "glob-paths": {"glob": {"allowedPaths": ["/srv"]}},
    "web-trusted": {"web_fetch": {"trusted": ["https://example.com/.*"]}},
    "trusted-agents": {"subagent": {"trustedAgents": ["helper"]}},
}


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
@pytest.mark.parametrize("grant", sorted(_GRANTS))
def test_a_file_that_only_grants_loses_nothing_anywhere(backend, grant):
    _write_agent("guard-grant", {"toolsSettings": _GRANTS[grant]})
    assert lost_guards("guard-grant", "", backend) == ()


@pytest.mark.parametrize(
    "settings, guard",
    [
        ({"shell": {"allowedCommands": ["ls"], "denyByDefault": True}}, GUARD_SHELL),
        ({"write": {"allowedPaths": ["/srv"], "fallbackAction": "deny"}}, GUARD_FILES),
    ],
    ids=["commands-beside-deny-by-default", "paths-beside-fallback-deny"],
)
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_a_grant_beside_its_deny_switch_is_a_limit_where_the_switch_does_not_run(
    settings, guard, backend
):
    _write_agent("guard-grant-deny", {"toolsSettings": settings})
    expected = (guard,) if _loses_shell_allowlist(backend) else ()
    assert lost_guards("guard-grant-deny", "", backend) == expected


def _past_the_cap(form: str) -> dict:
    from kiro_crew.agent_sdk.spec_hooks import _MAX_SPEC_HOOKS

    if form == "object":
        observers = [{"command": f"echo {i}"} for i in range(_MAX_SPEC_HOOKS)]
        return {"hooks": {"postToolUse": observers, "preToolUse": [{"command": "true"}]}}
    docs: list[dict] = [
        {"trigger": "PostToolUse", "action": {"type": "command", "command": f"echo {i}"}}
        for i in range(_MAX_SPEC_HOOKS)
    ]
    docs.append({"trigger": "PreToolUse", "action": {"type": "command", "command": "true"}})
    return {"hooks": docs}


@pytest.mark.parametrize("form", ["object", "documents"])
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_a_hook_past_the_readers_cap_counts_only_where_no_hook_runs(form, backend):
    _write_agent("guard-capped", _past_the_cap(form))
    assert lost_guards("guard-capped", "", backend) == (
        (GUARD_HOOK,) if _loses_hook(backend) else ()
    )


#: A ``web_fetch.blocked`` entry KAS's translation cannot carry (a regex alternation).
_UNCARRIED_BLOCK = {
    "toolsSettings": {"web_fetch": {"blocked": ["^https://(a|b)\\.example\\.com/x$"]}}
}


@pytest.mark.parametrize("fails_closed", [False, True])
def test_kas_failing_closed_on_an_uncarried_block_loses_no_web_limit(monkeypatch, fails_closed):
    from kiro_crew.acp import kas_unread_commands

    monkeypatch.setattr(
        kas_unread_commands, "fails_closed_on_uncarried_blocked", lambda: fails_closed
    )
    _write_agent("guard-web", _UNCARRIED_BLOCK)
    assert lost_guards("guard-web", "", ACP_BACKEND_KAS) == (() if fails_closed else (GUARD_WEB,))


def test_the_project_file_is_read_through_the_sessions_own_trust_decision(tmp_path):
    """The project-scope reader is the one the session uses, unstubbed: an untrusted
    checkout's own file is not the one the session runs, the user-level one is."""
    backend = "goose"  # resolves a project spec first, and runs no ``deniedCommands``
    limit = {"toolsSettings": {"shell": {"deniedCommands": ["rm .*"]}}}
    project = tmp_path / "proj"
    _write_agent("guard-project", limit, project / ".kiro" / "agents")
    assert lost_guards("guard-project", str(project), backend) == ()
    _write_agent("guard-project", limit)
    assert lost_guards("guard-project", str(project), backend) == (GUARD_SHELL,)


def test_a_bots_worker_is_read_as_its_sessions_merged_spec(monkeypatch):
    from kiro_crew import agent_files, mate_worker

    worker = "guard-worker"
    _write_agent(worker, {"description": "the file on disk has no guards"})
    monkeypatch.setattr(agent_files, "is_mate_service_agent", lambda name: name == worker)
    merged = {"name": worker, "hooks": _PRE_TOOL_USE}
    monkeypatch.setattr(
        mate_worker,
        "mate_service_scope_spec",
        lambda name, key: (merged, Path("/merged")) if key == "subagent:w1" else None,
    )
    assert lost_guards(worker, "", _OFF, "subagent:w1") == (GUARD_HOOK,)
    assert lost_guards(worker, "", _OFF, "") == ()


# --- 2. What configuration gives ----------------------------------------------------


def test_select_provider_backend_keeps_its_parameters():
    """A new source of a backend inside the selection gate arrives as a parameter;
    the configured set (``configured_backends``) must be reviewed when one does."""
    from kiro_crew.members import select_provider_backend

    assert list(inspect.signature(select_provider_backend).parameters) == [
        "session_key",
        "member_backend",
        "configured_default",
        "backend_override",
        "crew_backend",
        # A required run's confirmed pick comes from the call's ``require``, not from
        # configuration, so ``configured_backends`` does not count it.
        "required_pick",
    ]


def test_a_workflow_steps_key_reads_its_runs_origin(dash, monkeypatch):
    """The run's origin is a bot's chat, which the member route gives ``_OFF``; the
    configured default stays KAS."""
    from kiro_crew.execution_context import execution_for_store

    config = _configure(monkeypatch, acp_backend=ACP_BACKEND_KAS, member_acp_backend=_OFF)
    registry = MagicMock()
    registry.get = MagicMock(return_value=SimpleNamespace(session_key=_MEMBER_CHAT))
    dash.workflow_service = SimpleNamespace(registry=registry)
    execution = execution_for_store("")
    assert _OFF in guards.configured_backends("wf:run1:0", execution, config)
    registry.get = MagicMock(return_value=None)
    assert _OFF not in guards.configured_backends("wf:run1:0", execution, config)


# --- 3. The spawn gate's ladder ----------------------------------------------------


class _AskedPerson:
    """An approval callback a person answers with *answer* once ``gate`` is set."""

    def __init__(self, answer: bool = False) -> None:
        self.gate = asyncio.Event()
        self.answer = answer
        self.request_ids: list[str] = []
        self.descriptions: list[str] = []
        self.held: list[bool] = []

    async def __call__(self, request_id: str, desc: str, _parent: str = "") -> bool:
        self.request_ids.append(request_id)
        self.descriptions.append(desc)
        self.held.append(mate_held_rules.call_is_held())
        await asyncio.wait_for(self.gate.wait(), default_timeout())
        return self.answer


def _manager(rung: str, approval, **kw):  # type: ignore[no-untyped-def]
    """A manager whose one auto-approve *rung* is on; ``_run`` records each start."""
    from kiro_crew.subagent import SubagentManager

    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_provider = MagicMock(return_value=None)
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.get_approval_policy = MagicMock(return_value="auto" if rung == "trust" else "ask")
    sessions._pool_cwd = ""
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("built_message", None))
    ctx.hooks.auto_approve_subagent_spawn = rung == "hook"
    mgr = SubagentManager(
        sessions=sessions,
        ctx_builder=ctx,
        on_spawn_approval=approval,
        is_yolo=lambda: rung == "yolo",
        **kw,
    )
    mgr._run = MagicMock(side_effect=lambda info: _a_run())  # type: ignore[method-assign]
    mgr._write_state_off_loop = AsyncMock(return_value=True)  # type: ignore[method-assign]
    return mgr


async def _a_run() -> None:
    """The started run: recorded by ``_run``'s call, nothing to do."""


_RUNGS = ["yolo", "auto", "trust", "hook"]


async def _spawn(mgr, rung: str, entry: str, **kwargs):  # type: ignore[no-untyped-def]
    kwargs.setdefault("parent_session_key", _PARENT)
    if rung == "auto":
        kwargs["approval_mode"] = "auto"
    if entry in ("async", "durable"):
        await mgr.wait_taskq_ready()
    if entry == "async":
        mgr._taskq = None
    if entry in ("async", "durable"):
        return await mgr.spawn_async("Return only the result of 1+1", **kwargs)
    return mgr.spawn("Return only the result of 1+1", **kwargs)


@pytest.fixture
def sel_calls(monkeypatch) -> list[dict]:
    import kiro_crew.subagent as subagent_mod
    from kiro_crew import sel as sel_module

    calls: list[dict] = []
    recorder = MagicMock()
    recorder.log_tool_invocation = MagicMock(side_effect=lambda **kw: calls.append(kw))
    recorder.log_api_access = MagicMock(side_effect=lambda **kw: calls.append(kw))
    monkeypatch.setattr(subagent_mod, "sel", lambda: recorder)
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)
    return calls


def _reasons(calls: list[dict]) -> list[str]:
    return [str((c.get("metadata") or {}).get("reason")) for c in calls]


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("entry", ["sync", "async", "durable"])
@pytest.mark.parametrize("rung", _RUNGS)
async def test_no_automatic_rung_starts_a_guarded_agent_on_an_unconfigured_backend(rung, entry):
    from kiro_crew.testing.wait import async_wait_until

    asked = _AskedPerson()
    mgr = _manager(rung, asked)

    info = await _spawn(mgr, rung, entry, agent=_HOOKED, backend=_OFF)

    assert info is not None and not info.done
    await async_wait_until(
        timeout=default_timeout(),
        predicate=lambda: asked.request_ids,
        describe=lambda: (info.done, info.error),
    )
    assert asked.request_ids == [f"spawn:{info.id}"]
    assert asked.held == [True]
    assert mgr._run.call_count == 0
    asked.gate.set()


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("answer", [True, False])
async def test_the_persons_answer_decides_and_an_approval_is_recorded(answer):
    from kiro_crew.testing.wait import async_wait_until

    asked = _AskedPerson(answer=answer)
    mgr = _manager("yolo", asked)

    info = await _spawn(mgr, "yolo", "sync", agent=_HOOKED, backend=_OFF)
    await async_wait_until(
        timeout=default_timeout(),
        predicate=lambda: asked.request_ids,
        describe=lambda: asked.request_ids,
    )
    asked.gate.set()
    await async_wait_until(
        timeout=default_timeout(),
        predicate=lambda: mgr._run.call_count if answer else info.done,
        describe=lambda: info.error,
    )
    assert mgr._run.call_count == (1 if answer else 0)
    assert (info.guard_consent == (_HOOKED, _OFF, (GUARD_HOOK,))) is answer
    written = [c.kwargs.get("guard_consent") for c in mgr._write_state_off_loop.await_args_list]
    assert ([_HOOKED, _OFF, [GUARD_HOOK]] in written) is answer


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("agent, reason", [(_HOOKED, True), (_UNGUARDED, False)])
async def test_the_prompt_keeps_the_task_last_after_any_reason(agent, reason):
    """The dashboard reads the task as the text after the first ``spawn_run(``."""
    from kiro_crew.testing.wait import async_wait_until

    asked = _AskedPerson()
    mgr = _manager("none", asked)

    await _spawn(mgr, "none", "sync", agent=agent, backend=_OFF)
    await async_wait_until(
        timeout=default_timeout(),
        predicate=lambda: asked.descriptions,
        describe=lambda: asked.request_ids,
    )
    assert len(asked.descriptions) == 1
    # Held for a person exactly when the agent loses a guard there.
    assert asked.held == [reason]
    asked.gate.set()


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("rung", [*_RUNGS, "none"])
async def test_with_nobody_to_ask_the_start_is_refused(sel_calls, rung):
    mgr = _manager(rung, None)

    info = await _spawn(mgr, rung, "sync", agent=_HOOKED, backend=_OFF)

    assert info is not None and info.done
    assert mgr._run.call_count == 0
    assert REFUSED_REASON in _reasons(sel_calls)


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("by", ["unreachable", "host", "timeout", "person"])
async def test_a_held_prompt_is_refused_only_when_nobody_could_be_asked(sel_calls, by):
    """A shown prompt whose window closed ends as an unheld timed-out prompt does."""
    from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT
    from kiro_crew.subagent import SpawnApprovalUnreachable
    from kiro_crew.subagent_host_decision import HostSpawnDecision
    from kiro_crew.testing.wait import async_wait_until

    async def _answer(*_a: object):  # type: ignore[no-untyped-def]
        if by == "unreachable":
            raise SpawnApprovalUnreachable()
        if by == "timeout":
            return HostSpawnDecision(False, DENY_CAUSE_APPROVAL_TIMEOUT)
        return HostSpawnDecision(False, "") if by == "host" else False

    mgr = _manager("yolo", _answer)

    info = await _spawn(mgr, "yolo", "sync", agent=_HOOKED, backend=_OFF)
    await async_wait_until(
        timeout=default_timeout(), predicate=lambda: info.done, describe=lambda: info.error
    )

    assert mgr._run.call_count == 0
    assert (REFUSED_REASON in _reasons(sel_calls)) is (by in ("unreachable", "host"))
    if by == "timeout":
        assert [c["metadata"] for c in sel_calls] == [{"subagent_id": info.id}]


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "origin_on_off")
@pytest.mark.parametrize("nobody", [False, True], ids=["a-person", "nobody-to-ask"])
@pytest.mark.parametrize("rung", _RUNGS)
async def test_a_configured_backend_is_never_asked_about(rung, nobody):
    asked = _AskedPerson()
    mgr = _manager(rung, None if nobody else asked)

    info = await _spawn(mgr, rung, "sync", agent=_HOOKED, backend=_OFF)

    assert info is not None and not info.done
    assert mgr._run.call_count == 1
    assert asked.request_ids == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize(
    "named, held",
    [("deepseek", True), (_OFF, False), ("claude", False)],
    ids=["neither", "the-chats", "the-runs-default"],
)
async def test_a_named_backend_is_held_unless_it_is_the_chats_or_the_runs_default(
    monkeypatch, named, held
):
    """A bot's chat, which the member route gives ``_OFF``; with no backend named the
    run starts on the configured default ``claude``. The hook is lost on all three."""
    from kiro_crew.testing.wait import async_wait_until

    assert all(_loses_hook(b) for b in ("deepseek", _OFF, "claude"))
    _configure(monkeypatch, acp_backend="claude", member_acp_backend=_OFF)
    asked = _AskedPerson()
    mgr = _manager("none", asked)

    await _spawn(mgr, "none", "sync", agent=_HOOKED, backend=named, parent_session_key=_MEMBER_CHAT)
    await async_wait_until(
        timeout=default_timeout(),
        predicate=lambda: asked.descriptions,
        describe=lambda: asked.request_ids,
    )
    assert asked.held == [held]
    asked.gate.set()


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "origin_on_off")
async def test_a_configured_backend_under_no_rung_gets_the_plain_prompt():
    from kiro_crew.testing.wait import async_wait_until

    asked = _AskedPerson()
    mgr = _manager("none", asked)

    await _spawn(mgr, "none", "sync", agent=_HOOKED, backend=_OFF)
    await async_wait_until(
        timeout=default_timeout(),
        predicate=lambda: asked.descriptions,
        describe=lambda: asked.request_ids,
    )
    assert len(asked.descriptions) == 1
    assert asked.held == [False]
    asked.gate.set()


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("agent", [_UNGUARDED, ""], ids=["no-guards", "default-agent"])
async def test_an_agent_without_guards_starts_as_before(agent):
    asked = _AskedPerson()
    mgr = _manager("yolo", asked)

    info = await _spawn(mgr, "yolo", "sync", agent=agent, backend=_OFF)

    assert info is not None and not info.done
    assert mgr._run.call_count == 1
    assert asked.request_ids == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize(
    "consent, asks",
    [
        ((_HOOKED, _OFF, (GUARD_HOOK,)), False),
        ((_HOOKED, "claude", (GUARD_HOOK,)), True),
        ((_UNGUARDED, _OFF, (GUARD_HOOK,)), True),
        ((_HOOKED, _OFF, (GUARD_SHELL,)), True),
    ],
    ids=["same", "other-backend", "other-agent", "other-guards"],
)
async def test_a_carried_consent_covers_only_what_was_approved(consent, asks):
    from kiro_crew.testing.wait import async_wait_until

    asked = _AskedPerson()
    mgr = _manager("yolo", asked)

    info = await _spawn(mgr, "yolo", "sync", agent=_HOOKED, backend=_OFF, _guard_consent=consent)

    assert info is not None and not info.done
    if asks:
        await async_wait_until(
            timeout=default_timeout(),
            predicate=lambda: asked.request_ids,
            describe=lambda: info.error,
        )
        asked.gate.set()
    assert mgr._run.call_count == (0 if asks else 1)


def test_a_durable_row_does_not_carry_a_consent():
    from kiro_crew.subagent_manager.admission.taskq_bridge_accept import taskq_build_record

    bridge = SimpleNamespace(taskq_parent_id_for=lambda _key: None)
    record = taskq_build_record(
        bridge,  # type: ignore[arg-type]
        "a1",
        {"task": "t", "_guard_consent": (_HOOKED, _OFF, (GUARD_HOOK,))},
        parent_session_key="",
        memory_store="",
        app="",
        model=None,
        allowed_tools=None,
        approval_mode=None,
    )
    assert "_guard_consent" not in record.params


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "trust"])
@pytest.mark.parametrize("answer", [True, False])
async def test_a_held_spawn_prompt_waits_through_a_bulk_mode_change(dash, mode, answer):
    """The real host callback and the real dashboard registry: a YOLO or an
    all-chats Trust sweep is not an answer, and a person's decision still is."""
    from test_aws_vend_person_only import _switch_on, _until
    from test_background_approval_routing import _make_gateway

    from kiro_crew.providers.base import LLMEvent

    gateway = _make_gateway()
    gateway.dashboard_state = dash
    hold = BackendGuardHold(_HOOKED, _OFF, (GUARD_HOOK,))
    event = LLMEvent(
        kind="permission_request", request_id="spawn:held1", title=f"{hold} spawn_run(x)"
    )

    async def _ask() -> bool:
        with mate_held_rules.held_call([hold]):
            return bool(await gateway._interactive_approval("subagent")(event, _PARENT))

    asking = asyncio.ensure_future(_ask())
    try:
        await asyncio.wait_for(
            _until(lambda: "spawn:held1" in dash._approval_futures), default_timeout()
        )
        await _switch_on(dash, mode)
        pending = dash._approval_futures.get("spawn:held1")
        assert pending is not None and not pending.done()
        dash.resolve_approval("spawn:held1", answer)
        assert await asyncio.wait_for(asking, default_timeout()) is answer
    finally:
        if not asking.done():
            dash.resolve_approval("spawn:held1", False)
            await asyncio.wait_for(asking, default_timeout())


# --- 4. Where the session is really obtained (the canary) --------------------------


def _expected_loss(agent: str, backend: str) -> frozenset[str]:
    """What the canary expects each test agent to lose on *backend*: its own table,
    read from the backend capabilities, never from ``lost_guards``."""
    if agent == _HOOKED:
        return frozenset({GUARD_HOOK}) if _loses_hook(backend) else frozenset()
    if agent == _SHELL_LIMITED:
        return frozenset({GUARD_SHELL}) if _loses_shell_allowlist(backend) else frozenset()
    return frozenset()


class _Canary:
    """A fake session layer: each session opened and each prompt sent, by backend.

    A prompt to a session of an agent that loses a guard on its backend
    (:func:`_expected_loss`), on a backend configuration does not give, with no
    consent whose agent and backend match and whose approved guards cover the loss,
    is a violation.
    """

    def __init__(
        self,
        configured: set[str],
        consented: set[tuple[str, str, tuple[str, ...]]] = frozenset(),
        resumable: frozenset[str] = frozenset(),
    ):
        self.opened: list[tuple[str, str, str]] = []
        self.prompts: list[tuple[str, str]] = []
        self.configured = configured
        self.consented = set(consented)
        self.resumable = resumable

    def client(self, key: str, agent: str, backend: str) -> Any:
        from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent

        self.opened.append((key, agent, backend))
        client = MagicMock()
        client.capabilities = capabilities_for(backend)
        client.cwd = ""
        client.kas_projected_agent = ""

        async def _stream(_msg: object, *_a: object, **_k: object):
            self.prompts.append((agent, backend))
            yield LLMEvent(kind=EVENT_COMPLETE)

        client.stream = _stream
        return client

    def violations(self) -> list[tuple[str, str]]:
        def covered(agent: str, backend: str, loss: frozenset[str]) -> bool:
            return any((a, b) == (agent, backend) and loss <= set(g) for a, b, g in self.consented)

        return [
            (agent, backend)
            for agent, backend in self.prompts
            if (loss := _expected_loss(agent, backend))
            and backend not in self.configured
            and not covered(agent, backend, loss)
        ]


@pytest.fixture
def canary(request):
    made: list[_Canary] = []

    def _make(configured: set[str], consented=frozenset(), resumable=frozenset()) -> _Canary:
        layer = _Canary(configured, consented, resumable)
        made.append(layer)
        return layer

    yield _make
    for layer in made:
        assert layer.violations() == [], f"a prompt reached an unconfirmed session: {layer.prompts}"


def _run_manager(
    layer: _Canary, *, factory_backend: str | None = None, parent_client=None, **kw: Any
):
    """A real manager whose session layer is *layer*: ``get_or_create`` opens a
    session on the backend the factory would select (or *factory_backend*), resumed
    when its key is one of the layer's ``resumable`` conversations."""
    from kiro_crew.subagent import SubagentManager

    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_approval_policy = MagicMock(return_value="")
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.get_provider = MagicMock(return_value=parent_client)
    sessions._pool_cwd = ""

    async def _get_or_create(key, agent=None, approval_policy="", **kwargs):
        backend = kwargs.get("backend_override")
        chosen = factory_backend if factory_backend is not None else (backend or ACP_BACKEND_KAS)
        return layer.client(key, agent or "", chosen), True, key in layer.resumable

    sessions.get_or_create = _get_or_create
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("msg", None))
    ctx.hooks.auto_approve_subagent_tools = False
    ctx.hooks.auto_approve_subagent_spawn = False
    return SubagentManager(sessions=sessions, ctx_builder=ctx, **kw)


def _run_info(agent: str, backend: str | None, **kw: Any):  # type: ignore[no-untyped-def]
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo

    info = SubagentInfo(
        execution_context=execution_for_store(""),
        id=kw.pop("id", "g1"),
        task="test",
        parent_session_key=kw.pop("parent", _PARENT),
        agent=agent,
        backend=backend,
        **kw,
    )
    info.root_session_key = info.parent_session_key
    return info


def _drive(mgr, info, **agent: Any) -> BaseException | None:  # type: ignore[no-untyped-def]
    """Run *info* to its end under a configuration whose ``agent`` section has *agent*."""
    from kiro_crew.config.loader import AgentConfig, KiroCrewConfig

    cfg = KiroCrewConfig(agent=AgentConfig(session_sharing=False, **agent))
    mgr._log_spawned(info)
    with patch("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda c: cfg)):
        try:
            asyncio.run(
                asyncio.wait_for(mgr._run_inner(info, f"subagent:{info.id}"), default_timeout())
            )
        except Exception as exc:  # noqa: BLE001 - the refusal is what some tests read
            return exc
    return None


@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("consent", [False, True])
def test_a_dedicated_start_without_consent_opens_no_session(canary, consent):
    layer = canary({ACP_BACKEND_KAS}, {(_HOOKED, _OFF, (GUARD_HOOK,))} if consent else set())
    mgr = _run_manager(layer)
    info = _run_info(_HOOKED, _OFF)
    if consent:
        info.guard_consent = (_HOOKED, _OFF, (GUARD_HOOK,))

    raised = _drive(mgr, info)

    assert (isinstance(raised, RuntimeError)) is not consent
    assert len(layer.opened) == (1 if consent else 0)
    assert len(layer.prompts) == (1 if consent else 0)


@pytest.mark.usefixtures("agents")
def test_a_selector_nobody_has_seen_is_judged_on_the_session_it_gave(canary):
    """Nothing named ``_OFF``; the factory still opened the session there. The
    session that came back is judged before its first prompt."""
    layer = canary({ACP_BACKEND_KAS})
    mgr = _run_manager(layer, factory_backend=_OFF)

    raised = _drive(mgr, _run_info(_HOOKED, None))

    assert isinstance(raised, RuntimeError)
    assert len(layer.opened) == 1 and layer.prompts == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
async def test_a_shared_start_on_a_parents_unconfigured_process_is_refused_first(canary):
    from kiro_crew.subagent_manager import turn_session

    layer = canary({ACP_BACKEND_KAS})
    host = layer.client(_PARENT, "", _OFF)
    mgr = _run_manager(layer, parent_client=host)
    mgr._create_shared_session = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda info, key, agent: layer.client(key, agent, _OFF)
    )
    info = _run_info(_HOOKED, None)
    coord = SimpleNamespace(_manager=mgr)

    with pytest.raises(RuntimeError):
        await turn_session.acquire_session(
            coord,  # type: ignore[arg-type]
            info,
            "subagent:g1",
            _HOOKED,
            parent_policy="",
            extra_kwargs={},
            use_session_sharing=True,
        )
    mgr._create_shared_session.assert_not_awaited()
    assert [o for o in layer.opened if o[0] != _PARENT] == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
async def test_the_shared_arms_fallback_is_judged_on_its_own_backend(canary, sel_calls):
    from kiro_crew.subagent_manager import turn_session

    layer = canary({ACP_BACKEND_KAS})
    host = layer.client(_PARENT, "", ACP_BACKEND_KAS)
    mgr = _run_manager(layer, parent_client=host)
    mgr._create_shared_session = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeError("runtime dead")
    )
    mgr._ensure_dedicated_start_priced = AsyncMock()  # type: ignore[method-assign]
    info = _run_info(_HOOKED, _OFF)
    coord = SimpleNamespace(_manager=mgr)

    with pytest.raises(RuntimeError) as raised:
        await turn_session.acquire_session(
            coord,  # type: ignore[arg-type]
            info,
            "subagent:g1",
            _HOOKED,
            parent_policy="",
            extra_kwargs={"backend_override": _OFF},
            use_session_sharing=True,
        )
    assert raised.value is not mgr._create_shared_session.side_effect
    assert _reasons(sel_calls) == [REFUSED_REASON]
    mgr._create_shared_session.assert_awaited_once()
    assert [o for o in layer.opened if o[0] != _PARENT] == []


_APPROVED = (_HOOKED, _OFF, (GUARD_HOOK,))


async def _until_prompt_or_end(layer: _Canary, info: Any) -> None:
    from kiro_crew.testing.wait import async_wait_until

    await async_wait_until(
        timeout=default_timeout(),
        predicate=lambda: layer.prompts or info.done,
        describe=lambda: (info.done, info.error, layer.opened),
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("consent", [True, False])
async def test_a_continuation_reaches_its_first_prompt_only_under_its_consent(canary, consent):
    """``continue_conversation`` re-enters admission and the run's own start, with the
    consent its conversation's record carries, through to the session's first prompt."""
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_persistence import create_agent_folder

    layer = canary(
        {ACP_BACKEND_KAS}, {_APPROVED} if consent else set(), frozenset({"subagent:conv1"})
    )
    mgr = _run_manager(layer, is_yolo=lambda: True)
    run = SubagentInfo(id="conv1", task="t", parent_session_key=_PARENT, backend=_OFF, done=True)
    run.keep = True
    run.agent = _HOOKED
    run.root_session_key = _PARENT
    run.execution_context = execution_for_store("default", template_id=_HOOKED)
    run.guard_consent = _APPROVED if consent else None
    mgr._agents[run.id] = run
    create_agent_folder(
        run.id,
        task="t",
        agent=_HOOKED,
        parent_session=_PARENT,
        execution_context=run.execution_context,
        backend=_OFF,
    )
    mgr._sessions.resumable_sid = MagicMock(return_value="sid-conv1")
    mgr._promote_conversation = MagicMock(return_value=None)

    info = mgr.continue_conversation("conv1", "next", parent_session_key=_PARENT)
    assert info is not None
    await _until_prompt_or_end(layer, info)

    assert len(layer.prompts) == (1 if consent else 0)
    await asyncio.wait_for(mgr.cancel_all(), default_timeout())


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("consent", [True, False])
async def test_the_retry_handler_reaches_the_first_prompt_only_under_the_old_consent(
    canary, consent, monkeypatch, sel_calls
):
    import kiro_crew.dashboard.handlers.messaging  # noqa: F401 - binds the handler globals
    from kiro_crew.dashboard.messaging_api import run_control
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo

    monkeypatch.setattr(run_control, "warm_project_agents_for_spawn", AsyncMock(), raising=False)
    layer = canary({ACP_BACKEND_KAS}, {_APPROVED} if consent else set())
    mgr = _run_manager(layer, is_yolo=lambda: True)
    old = SubagentInfo(
        id="old1", task="t", parent_session_key=_PARENT, backend=_OFF, agent=_HOOKED, error="boom"
    )
    old.done = True
    old.root_session_key = _PARENT
    old.execution_context = execution_for_store("")
    old.guard_consent = _APPROVED if consent else None
    mgr._agents[old.id] = old

    state = SimpleNamespace(subagents=mgr, sessions=mgr._sessions)
    response = await run_control._retry_failed_run(state, old.id, old)
    if consent:
        assert response.status == 200
        new = mgr._agents[json.loads(response.body)["id"]]
        await _until_prompt_or_end(layer, new)
    assert len(layer.prompts) == (1 if consent else 0)
    assert (REFUSED_REASON in _reasons(sel_calls)) is not consent
    await asyncio.wait_for(mgr.cancel_all(), default_timeout())


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("consent", [True, False])
async def test_a_queued_row_replayed_through_the_pump_reaches_its_prompt_only_when_approved(
    canary, consent
):
    """A durable row does not carry consent, so a replayed one faces the hold again:
    with a person to ask it waits, approved it runs to its first prompt."""
    asked = _AskedPerson(answer=consent)
    layer = canary({ACP_BACKEND_KAS}, {_APPROVED} if consent else set())
    mgr = _run_manager(layer, is_yolo=lambda: True, on_spawn_approval=asked)
    await mgr.wait_taskq_ready()
    params = {
        "task": "t",
        "parent_session_key": _PARENT,
        "agent": _HOOKED,
        "backend": _OFF,
        "_guard_consent": _APPROVED,
        "_preassigned_id": "row1",
    }
    record = mgr._admission.taskq_build_record(
        "row1",
        params,
        parent_session_key=_PARENT,
        memory_store="",
        app="",
        model="",
        allowed_tools=None,
        approval_mode=None,
    )
    assert mgr._admission.taskq_accept_record(record) is None

    info = await mgr._dispatch_async(dict(record.params))
    assert info is not None
    from kiro_crew.testing.wait import async_wait_until

    await async_wait_until(
        timeout=default_timeout(), predicate=lambda: asked.request_ids, describe=lambda: info.error
    )
    assert layer.prompts == []
    asked.gate.set()
    await _until_prompt_or_end(layer, info)
    assert len(layer.prompts) == (1 if consent else 0)
    await asyncio.wait_for(mgr.cancel_all(), default_timeout())


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("agent, lands", [(_HOOKED, "opencode"), (_UNGUARDED, _OFF)])
async def test_the_respawn_after_a_failover_hop_reaches_its_prompt_on_a_guarded_member(
    canary, monkeypatch, agent, lands
):
    """The hop the recovery takes, then the run body the respawn runs, to the prompt."""
    monkeypatch.setattr(
        acp_failover_chain,
        "_failover_block",
        lambda: {"enabled": True, "chain": ["claude", _OFF, "opencode"]},
    )
    monkeypatch.setattr(acp_failover_chain, "_available_backends", lambda: [_OFF, "opencode"])
    layer = canary({ACP_BACKEND_KAS})
    mgr = _run_manager(layer)
    mgr._write_state_off_loop = AsyncMock(return_value=True)  # type: ignore[method-assign]
    info = _run_info(agent, "claude")
    info._failover_verdict = "usage_limit"

    await acp_failover_chain.take_runtime_hop(info, mgr)
    assert info.backend == lands
    mgr._log_spawned(info)
    await asyncio.wait_for(mgr._run_inner(info, "subagent:g1"), default_timeout())

    assert layer.prompts == [(agent, lands)]


@pytest.mark.usefixtures("said_file")
@pytest.mark.parametrize("on_file", [True, False], ids=["merged-guard", "plain-file"])
def test_a_bots_worker_start_is_judged_on_its_sessions_merged_spec(canary, monkeypatch, on_file):
    """A run that reaches its start with no hold (here admission is skipped) is judged
    there on the session's merged spec, not the plain file on disk, and refused. A
    spawn is held at admission on that same spec (``test_spawn_backend_guards_sessions``)."""
    from kiro_crew import agent_files, mate_worker

    worker = "guard-worker"
    _write_agent(worker, {"description": "no guards on disk"})
    monkeypatch.setattr(agent_files, "is_mate_service_agent", lambda name: name == worker)
    merged = {"name": worker, "hooks": _PRE_TOOL_USE} if on_file else {"name": worker}
    monkeypatch.setattr(
        mate_worker,
        "mate_service_scope_spec",
        lambda name, key: (merged, Path("/merged")) if key == "subagent:g1" else None,
    )
    layer = canary({ACP_BACKEND_KAS})
    mgr = _run_manager(layer)

    raised = _drive(mgr, _run_info(worker, _OFF))

    assert isinstance(raised, RuntimeError) is on_file
    assert len(layer.prompts) == (0 if on_file else 1)


# --- 5. Workflow steps -------------------------------------------------------------


class _StepSessions:
    """A workflow session layer over a :class:`_Canary`."""

    def __init__(self, layer: _Canary, *, backend: str = ACP_BACKEND_KAS, pool_agent: str = ""):
        self.layer = layer
        self.backend = backend
        self.pool_agent = pool_agent
        self.destroyed: list[str] = []
        self._pool_agent = ""
        self._pool_size = 0

    async def get_or_create(self, key, agent=None, **kw):  # type: ignore[no-untyped-def]
        backend = kw.get("backend_override") or self.backend
        return self.layer.client(key, agent or self.pool_agent, backend), True, False

    def get_agent(self, key: str) -> str:
        return self.pool_agent

    def release(self, key, *, cleanup=False):  # type: ignore[no-untyped-def]
        """Nothing to release."""

    async def destroy(self, key):  # type: ignore[no-untyped-def]
        self.destroyed.append(key)

    def get_provider(self, _key):  # type: ignore[no-untyped-def]
        return None


@pytest.fixture
def quiet_step(monkeypatch):
    from kiro_crew.workflows import agent_exec, agent_pool

    async def _stream(provider, message, **_kw):  # type: ignore[no-untyped-def]
        async for _event in provider.stream(message):
            pass
        return "ok"

    for module in (agent_exec, agent_pool):
        monkeypatch.setattr(module, "stream_and_collect", _stream)
        monkeypatch.setattr(module, "wait_for_declared_mcp", AsyncMock())
    monkeypatch.setattr(agent_pool, "publish_turn_identity", AsyncMock())
    monkeypatch.setattr("kiro_crew.messaging.identity.publish_turn_identity", AsyncMock())


_STEP_CASES = [
    ({"agent": _HOOKED, "backend": "codex"}, "", True),
    ({"agent": _UNGUARDED, "backend": "codex"}, "", False),
    ({"agent": _HOOKED}, "", False),
    ({}, _HOOKED, True),
]
_STEP_IDS = ["guarded-unconfigured", "no-guards", "configured-default", "unnamed-on-pool-agent"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step")
@pytest.mark.parametrize("opts, pool_agent, refused", _STEP_CASES, ids=_STEP_IDS)
@pytest.mark.parametrize("leg", ["dedicated", "pooled", "unpooled-named"])
async def test_each_workflow_leg_judges_the_session_it_obtained(
    canary, leg, opts, pool_agent, refused
):
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused, build_agent_fn
    from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

    layer = canary({ACP_BACKEND_KAS})
    backend = "codex" if pool_agent else ACP_BACKEND_KAS
    sessions = _StepSessions(layer, backend=backend, pool_agent=pool_agent)
    pool = None
    if leg == "dedicated":
        fn = build_agent_fn(sessions, run_id="wf_g", session_key=_PARENT)
    else:
        fn, pool = build_pooled_agent_fn(sessions, run_id="wf_g", session_key=_PARENT)
    step = dict(opts, **({"session": "chain"} if leg == "unpooled-named" else {}))
    try:
        if refused:
            with pytest.raises(WorkflowSpawnRefused):
                await asyncio.wait_for(fn("p", step), default_timeout())
            assert layer.prompts == []
            # Judged on the session it obtained. The step's own session is closed; a
            # named one only has its lease returned.
            assert bool(sessions.destroyed) is (leg != "unpooled-named")
        else:
            assert await asyncio.wait_for(fn("p", step), default_timeout()) == "ok"
            assert len(layer.prompts) == 1
    finally:
        if pool is not None:
            await asyncio.wait_for(pool.shutdown(), default_timeout())


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step")
async def test_a_step_on_its_chats_process_is_judged_on_that_process(canary, monkeypatch):
    from kiro_crew.workflows import shared_nodes

    layer = canary({ACP_BACKEND_KAS})
    sessions = _StepSessions(layer)
    host_runtime = SimpleNamespace(acp_backend=_OFF, pid=UNALLOCATABLE_PID)
    monkeypatch.setattr(shared_nodes, "shared_host", lambda *_a, **_k: host_runtime)

    async def _open(parent, key, *, agent, cwd, runtime):  # type: ignore[no-untyped-def]
        client = layer.client(key, agent, _OFF)
        client._runtime = runtime
        return client, True, False

    sessions.open_task_session = _open  # type: ignore[attr-defined]
    monkeypatch.setattr(shared_nodes, "_apply_model", AsyncMock())
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused

    with pytest.raises(WorkflowSpawnRefused):
        await shared_nodes.acquire_step_session(
            sessions, "wf:r:0", parent_session_key=_PARENT, agent=_HOOKED, model=None, cwd=None
        )
    assert sessions.destroyed == ["wf:r:0"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step", "said_file", "origin_on_off")
async def test_a_step_on_a_configured_backend_runs_and_says_so_once(canary):
    from kiro_crew.workflows.agent_exec import build_agent_fn

    layer = canary({ACP_BACKEND_KAS, _OFF})
    sessions = _StepSessions(layer, backend=_OFF)
    lines: list[str] = []
    # A chat with no tab: the run's log takes the line. The origin is the cron's, on
    # the configured default ``_OFF``.
    fn = build_agent_fn(sessions, run_id="wf_c", session_key="cron:job-1")
    for _ in range(2):
        step = fn("p", {"agent": _HOOKED, "_on_notice": lines.append})
        assert await asyncio.wait_for(step, default_timeout()) == "ok"
    assert len(layer.prompts) == 2
    assert len(lines) == 1


# --- 6. The line, said once ---------------------------------------------------------


@pytest.fixture
def said_file(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "subagents" / "guard-lines.json"
    monkeypatch.setattr(guards, "_said_path", lambda: path)
    return path


@pytest.mark.asyncio
@pytest.mark.usefixtures("said_file")
async def test_the_line_is_said_once_per_set(sel_calls):
    lines: list[str] = []
    for lost, backend in [
        ((GUARD_HOOK,), _OFF),
        ((GUARD_HOOK,), _OFF),
        ((GUARD_HOOK, GUARD_SHELL), _OFF),
        ((GUARD_HOOK,), "claude"),
    ]:
        await guards.say_once(_HOOKED, backend, lost, "", on_notice=lines.append)
    assert len(lines) == 3
    logged = [c for c in sel_calls if c.get("operation") == "subagent.backend_guards_unapplied"]
    assert len(logged) == 3


@pytest.mark.asyncio
async def test_a_line_that_was_not_written_is_not_marked(said_file):
    def _broken(_text: str) -> None:
        raise OSError("no place to write")

    await guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), "", on_notice=_broken)
    assert not said_file.exists()
    lines: list[str] = []
    await guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), "", on_notice=lines.append)
    assert len(lines) == 1 and said_file.exists()


@pytest.mark.asyncio
async def test_a_record_that_cannot_be_read_says_the_line_again(said_file):
    said_file.parent.mkdir(parents=True)
    said_file.write_text("{broken")
    lines: list[str] = []
    await guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), "", on_notice=lines.append)
    assert len(lines) == 1


@pytest.mark.asyncio
async def test_the_record_stays_bounded(said_file, monkeypatch):
    monkeypatch.setattr(guards, "_SAID_CAP", 4)
    for i in range(10):
        await guards.say_once(f"a{i}", _OFF, (GUARD_HOOK,), "", on_notice=lambda _t: None)
    assert len(json.loads(said_file.read_text())["said"]) == 4


@pytest.mark.asyncio
@pytest.mark.usefixtures("said_file", "origin_on_off")
async def test_a_dashboard_origin_gets_a_notice_row(dash):
    slot = dash.get_slot(_PARENT.removeprefix("dashboard:"))
    before = len(slot.messages)
    await guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), _PARENT)
    await guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), _PARENT)
    assert len(slot.messages) == before + 1


@pytest.mark.usefixtures("agents", "said_file")
def test_an_unattended_origin_on_a_configured_backend_runs_and_carries_the_line(canary):
    """The cron's chat is on the configured default ``_OFF``."""
    layer = canary({ACP_BACKEND_KAS, _OFF})
    mgr = _run_manager(layer)
    info = _run_info(_HOOKED, _OFF, parent="cron:job-2")

    raised = _drive(mgr, info, acp_backend=_OFF)

    assert raised is None
    assert len(layer.prompts) == 1
    assert info.guard_note


# --- 7. agent.acp_failover ---------------------------------------------------------


@pytest.fixture
def chain(monkeypatch):
    current: dict = {"value": {"enabled": True, "chain": ["claude", _OFF, "opencode"]}}
    monkeypatch.setattr(acp_failover_chain, "_failover_block", lambda: current["value"])
    return lambda value: current.update(value=value)


def _refused_run(agent: str):  # type: ignore[no-untyped-def]
    from kiro_crew.subagent import SubagentInfo

    info = SubagentInfo(id="hop", task="t", parent_session_key="", backend="claude", agent=agent)
    info._failover_verdict = "usage_limit"
    return info


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("agent, lands", [(_HOOKED, "opencode"), (_UNGUARDED, _OFF)])
async def test_a_run_time_hop_passes_over_a_member_without_the_guards(
    chain, monkeypatch, agent, lands
):
    monkeypatch.setattr(acp_failover_chain, "_available_backends", lambda: [_OFF, "opencode"])
    manager = SimpleNamespace(_write_state_off_loop=AsyncMock(return_value=True))
    info = _refused_run(agent)

    await acp_failover_chain.take_runtime_hop(info, manager)

    assert (info.backend, info.failover_from) == (lands, "claude")


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "origin_on_off")
async def test_a_run_time_hop_may_land_on_a_configured_member(chain, monkeypatch):
    monkeypatch.setattr(acp_failover_chain, "_available_backends", lambda: [_OFF, "opencode"])
    manager = SimpleNamespace(_write_state_off_loop=AsyncMock(return_value=True))
    info = _refused_run(_HOOKED)
    info.root_session_key = _PARENT

    await acp_failover_chain.take_runtime_hop(info, manager)

    assert info.backend == _OFF


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
async def test_a_run_time_hop_with_no_member_left_ends_the_recovery(chain, monkeypatch):
    chain({"enabled": True, "chain": ["claude", _OFF]})
    monkeypatch.setattr(acp_failover_chain, "_available_backends", lambda: [_OFF])
    manager = SimpleNamespace(_write_state_off_loop=AsyncMock(return_value=True))
    info = _refused_run(_HOOKED)

    with pytest.raises(RuntimeError):
        await acp_failover_chain.take_runtime_hop(info, manager)

    assert info.backend == "claude"
    manager._write_state_off_loop.assert_not_awaited()


# --- 8. The position table ---------------------------------------------------------

#: The primitives that decide a backend or obtain a session.
_PRIMITIVES = frozenset(
    {
        "select_provider_backend",
        "subagent_start_backend",
        "get_or_create",
        "_create_shared_session",
        "open_task_session",
        "new_conversation",
    }
)

CHECKED = "delegated, checked"
OUTSIDE = "chat start, outside the rule"
READER = "reader only"
INTERNAL = "session layer itself"

#: Every call site of a primitive in ``src/kiro_crew``, by file and enclosing function.
_POSITIONS: dict[tuple[str, str, str], str] = {
    # Delegated sessions: judged where they are obtained.
    ("subagent_manager/turn_session.py", "_start_session", "_create_shared_session"): CHECKED,
    ("subagent_manager/turn_session.py", "_start_session._claim", "get_or_create"): CHECKED,
    ("subagent_manager/turn_session.py", "_start_session._fallback_claim", "get_or_create"): (
        CHECKED
    ),
    ("workflows/shared_nodes.py", "_acquire_step_session", "get_or_create"): CHECKED,
    ("workflows/shared_nodes.py", "_acquire_step_session", "open_task_session"): CHECKED,
    ("workflows/agent_pool.py", "build_pooled_agent_fn._run_unpooled", "get_or_create"): CHECKED,
    # A warm worker's fresh conversation: judged before its first prompt.
    ("workflows/agent_pool.py", "_WorkflowSessionWorker.reset", "new_conversation"): CHECKED,
    # Reads of what a start would select, deciding nothing themselves.
    ("subagent_backend_guards.py", "_dedicated_backend", "subagent_start_backend"): READER,
    ("subagent_backend_guards.py", "configured_backends", "subagent_start_backend"): READER,
    ("subagent_backend_guards.py", "_configured_for", "select_provider_backend"): READER,
    ("subagent_manager/run_turn.py", "_run_inner_impl", "subagent_start_backend"): READER,
    (
        "dashboard/chat_api/slot_effort.py",
        "configured_backend_for_session",
        "select_provider_backend",
    ): READER,  # noqa: E501
    (
        "dashboard/chat_api/slot_model.py",
        "_model_rejected_reason._backend_of",
        "select_provider_backend",
    ): READER,  # noqa: E501
    (
        "dashboard/chat_api/slot_settings.py",
        "_slot_harness_managed_backend",
        "select_provider_backend",
    ): READER,  # noqa: E501
    (
        "dashboard/agent_admin/crew_records.py",
        "api_kirocrew_agent_resolved_model._crew_harness_readout",
        "select_provider_backend",
    ): READER,  # noqa: E501
    (
        "dashboard/chat_turn/turn_failures.py",
        "_chat_harness_name",
        "select_provider_backend",
    ): READER,
    (
        "dashboard/chat_turn/slash_commands.py",
        "_slash_command_backend",
        "select_provider_backend",
    ): READER,  # noqa: E501
    (
        "dashboard/chat_turn/slash_commands.py",
        "_turn_slash_gate",
        "select_provider_backend",
    ): READER,
    (
        "dashboard/handlers/template_server_request.py",
        "_caller_backend",
        "select_provider_backend",
    ): READER,  # noqa: E501
    ("dashboard/member_harness_notice.py", "harnesses_apart", "select_provider_backend"): READER,
    (
        "dashboard/session_control_parts/model_switch.py",
        "set_model_target",
        "select_provider_backend",
    ): READER,  # noqa: E501
    ("dashboard/session_transfer_layers.py", "_slot_starts_on", "select_provider_backend"): READER,
    (
        "session_allocation_parts/scratch_cwd.py",
        "_stored_cwd_is_hidden_scratch",
        "select_provider_backend",
    ): READER,  # noqa: E501
    ("session_parts/policy.py", "_session_model", "select_provider_backend"): READER,
    ("workflows/shared_nodes.py", "_dedicated_start_is_kas", "select_provider_backend"): READER,
    ("apps/agent_launch.py", "app_agent_turn_backend", "select_provider_backend"): READER,
    # The factory every start goes through; the delegated callers above judge it.
    (
        "config/loader_config.py",
        "KiroCrewConfig.create_provider_factory._acp",
        "select_provider_backend",
    ): INTERNAL,  # noqa: E501
    ("session_parts/claims.py", "get_or_create", "get_or_create"): INTERNAL,
    ("session_allocation_parts/get_or_create.py", "_get_or_create_impl", "get_or_create"): INTERNAL,
    (
        "session_allocation.py",
        "SessionAllocationService.open_task_session",
        "get_or_create",
    ): INTERNAL,  # noqa: E501
    (
        "session_allocation.py",
        "SessionAllocationService.open_task_session",
        "open_task_session",
    ): INTERNAL,  # noqa: E501
    ("session_parts/runtimes.py", "open_task_session", "open_task_session"): INTERNAL,
    ("providers/acp.py", "AcpProvider.new_conversation", "new_conversation"): INTERNAL,
    ("session_lifecycle_parts/teardown.py", "swap_conversation", "new_conversation"): INTERNAL,
    # A knowledge pool worker's empty session on the process it already runs.
    ("knowledge/llm_pool_reset.py", "reset_conversation", "new_conversation"): INTERNAL,
    ("agent_sdk/spec_hooks_reproject.py", "acquire_with_token", "get_or_create"): INTERNAL,
    ("session_compaction.py", "CompactionCoordinator._restart_held", "get_or_create"): INTERNAL,
    (
        "session_lifecycle_parts/parked_queue.py",
        "hand_queue_to_successor",
        "get_or_create",
    ): INTERNAL,  # noqa: E501
    ("session_lifecycle_parts/turn_stop.py", "_eager_respawn", "get_or_create"): INTERNAL,
    ("session_lifecycle_parts/turn_stop.py", "_respawn_as", "get_or_create"): INTERNAL,
    ("mcp_gateway/gatewayd.py", "_acquire_backend", "get_or_create"): INTERNAL,
    # A chat, channel, cron, app, hook or task-runner turn: not a delegated run.
    ("apps/agent_turn_sdk.py", "AgentTurnSDK._gated_turn", "get_or_create"): OUTSIDE,
    ("apps/agent_turn_sdk.py", "AgentTurnSDK.run_member_turn", "get_or_create"): OUTSIDE,
    ("apps/agent_turn_sdk.py", "AgentTurnSDK.run_oneshot._call", "get_or_create"): OUTSIDE,
    (
        "apps/builtins/auto_improvement/spine/crew_runner.py",
        "MemberSessionRunner._assignment",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    ("channel.py", "_reacquire_cleared_session", "get_or_create"): OUTSIDE,
    ("channel.py", "_reset_busy_session", "get_or_create"): OUTSIDE,
    ("channel.py", "run_channel_agent", "get_or_create"): OUTSIDE,
    ("dashboard/chat_threads.py", "_thread_turn_body", "get_or_create"): OUTSIDE,
    (
        "dashboard/chat_turn/eager_spawn.py",
        "_slot_session_start",
        "select_provider_backend",
    ): OUTSIDE,
    ("dashboard/chat_turn/eager_spawn.py", "_spawn_admitted_prefetch", "get_or_create"): OUTSIDE,
    (
        "dashboard/chat_turn/turn_admission.py",
        "_turn_admit._claim_session",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    ("dashboard/handlers/hooks.py", "_run_hook_inner", "get_or_create"): OUTSIDE,
    ("dashboard/handlers/kas_workflows.py", "_claim_chat_session", "get_or_create"): OUTSIDE,
    ("dashboard/handlers/member_export.py", "_draft_turn", "get_or_create"): OUTSIDE,
    ("dashboard/handlers/optimizer.py", "handle_optimize", "get_or_create"): OUTSIDE,
    ("dashboard/handlers/side.py", "_run_side_turn", "get_or_create"): OUTSIDE,
    ("dashboard/handlers/taskrunner.py", "_run_refine", "get_or_create"): OUTSIDE,
    ("decisions/impl_llm.py", "_call_on_own_session", "get_or_create"): OUTSIDE,
    ("llm_helpers_parts/background_turns.py", "background_turn", "get_or_create"): OUTSIDE,
    (
        "llm_helpers_parts/background_turns.py",
        "_fresh_member_conversation",
        "new_conversation",
    ): OUTSIDE,
    (
        "llm_helpers_parts/background_turns.py",
        "_start_fresh_conversation",
        "new_conversation",
    ): OUTSIDE,
    (
        "slack/gateway_runtime/cron_fire.py",
        "_acquire_with_model_fallback",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    (
        "slack/gateway_runtime/heartbeat_turns.py",
        "_init_heartbeat._heartbeat_task",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    (
        "slack/gateway_runtime/nudge_channel_fire.py",
        "_fire_slack_inner_nudge",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    ("slack/gateway_runtime/runtime_charge.py", "_inject_with_retry", "get_or_create"): OUTSIDE,
    (
        "slack/gateway_runtime/subagent_injection.py",
        "_finish_subagent_cron_or_notify",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    (
        "slack/gateway_runtime/subagent_injection.py",
        "_inject_subagent_into_channel_parent",
        "get_or_create",
    ): OUTSIDE,  # noqa: E501
    ("slack/handler_runtime/turn.py", "_run_turn", "get_or_create"): OUTSIDE,
    ("task_executor.py", "execute_task._claim", "open_task_session"): OUTSIDE,
    ("task_executor.py", "self_review", "open_task_session"): OUTSIDE,
    ("task_planner.py", "decompose", "open_task_session"): OUTSIDE,
    ("taskrunner_parts/run_reporting.py", "_call_llm_for_lesson", "get_or_create"): OUTSIDE,
    ("taskrunner_parts/run_reporting.py", "_call_llm_for_lesson", "open_task_session"): OUTSIDE,
    ("workflows/service.py", "WorkflowService.author", "get_or_create"): OUTSIDE,
} | __import__("runtime_fabric_backend_sites").FABRIC_SITES


def _call_sites() -> set[tuple[str, str, str]]:
    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    sites: set[tuple[str, str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if "/tests/" in f"/{rel}" or path.name.startswith("test_"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        stack: list[str] = []

        class _Visit(ast.NodeVisitor):
            def _scoped(self, node: Any) -> None:
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scoped

            def visit_Call(self, node: ast.Call) -> None:
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
                if name in _PRIMITIVES:
                    sites.add((rel, ".".join(stack) or "<module>", name))
                self.generic_visit(node)

        _Visit().visit(tree)
    return sites


def test_every_site_that_decides_a_backend_or_obtains_a_session_has_a_disposition():
    found = _call_sites()
    assert sorted(found - set(_POSITIONS)) == [], "a new site needs a row in _POSITIONS"
    assert sorted(set(_POSITIONS) - found) == [], "a row names a site that is gone"


# --- 9. Repair 1 -------------------------------------------------------------------


def _long_command() -> str:
    from kiro_crew.agent_sdk.spec_hooks import _MAX_COMMAND_LEN

    return "true " + "x" * (_MAX_COMMAND_LEN + 1)


def _doc(trigger: str, command: str = "true", **extra: Any) -> dict:
    return {"trigger": trigger, "action": {"type": "command", "command": command}, **extra}


#: Hook declarations Kiro Crew's own conversion drops or never sees, but that the
#: file declares; on a backend that runs none of the file's hooks each is lost.
_DECLARED = {
    "object-long-command": {"preToolUse": [{"command": _long_command()}]},
    "object-refused-matcher": {"preToolUse": [{"matcher": 123, "command": "true"}]},
    "document-long-command": [_doc("PreToolUse", _long_command())],
    "document-confirm": [_doc("PreToolUse", confirm=True)],
    "document-refused-matcher": [_doc("PreToolUse", matcher=123)],
    "document-mixed-case": [_doc("pReToOlUsE")],
}
#: Entries that declare no ``preToolUse`` hook.
_NOT_DECLARED = {
    "object-no-command": {"preToolUse": [{"matcher": "*"}]},
    "object-other-event": {"postToolUse": [{"command": "true"}]},
    "document-disabled": [_doc("PreToolUse", enabled=False)],
    "document-no-command": [{"trigger": "PreToolUse", "action": {"type": "command"}}],
    "document-other-event": [_doc("PostToolUse")],
}
#: A backend from the capability set that runs none of the file's hooks.
_NO_HOOKS = next(b for b in sorted(ACP_BACKENDS_KNOWN) if b and _loses_hook(b))


@pytest.mark.parametrize("form", sorted(_DECLARED))
def test_a_declared_hook_is_read_from_the_declaration(form):
    _write_agent("guard-declared", {"hooks": _DECLARED[form]})
    assert lost_guards("guard-declared", "", _NO_HOOKS) == (GUARD_HOOK,)


@pytest.mark.parametrize("form", sorted(_NOT_DECLARED))
def test_an_entry_that_declares_no_pre_tool_use_hook_is_not_a_loss(form):
    _write_agent("guard-undeclared", {"hooks": _NOT_DECLARED[form]})
    assert lost_guards("guard-undeclared", "", _NO_HOOKS) == ()


@pytest.mark.parametrize(
    "settings",
    [
        {"shell": {"denyByDefault": False}},
        {"shell": {"deniedCommands": []}},
        {"write": {"deniedPaths": []}},
        {"web_fetch": {"blocked": []}},
        {"shell": {"denyByDefault": False, "deniedCommands": {}}},
    ],
    ids=["switch-off", "empty-deny-list", "empty-path-list", "empty-block-list", "empty-object"],
)
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_a_switch_that_switches_nothing_on_is_not_a_limit(settings, backend):
    _write_agent("guard-inactive", {"toolsSettings": settings})
    assert lost_guards("guard-inactive", "", backend) == ()


def test_an_active_deny_list_beside_an_inactive_switch_still_counts():
    _write_agent(
        "guard-active",
        {"toolsSettings": {"shell": {"denyByDefault": False, "deniedCommands": ["rm .*"]}}},
    )
    assert lost_guards("guard-active", "", "codex") == (GUARD_SHELL,)


def _unnamed_client(layer: _Canary, key: str, agent: str) -> Any:
    """A session whose provider names no backend (no capability record)."""
    client = layer.client(key, agent, ACP_BACKEND_KAS)
    client.capabilities = MagicMock()
    layer.opened[-1] = (key, agent, "?")
    return client


@pytest.mark.usefixtures("agents", "said_file")
@pytest.mark.parametrize("configured", [False, True])
def test_a_session_that_names_no_backend_is_judged_on_its_planned_one(canary, dash, configured):
    """The run planned ``_OFF``; its session names no backend. Not configured: refused
    before the first prompt. Configured (``_OFF`` is the configured default): it runs and
    the line is written."""
    layer = canary({ACP_BACKEND_KAS} | ({_OFF} if configured else set()))
    mgr = _run_manager(layer)

    async def _get_or_create(key, agent=None, approval_policy="", **kwargs):
        return _unnamed_client(layer, key, agent or ""), True, False

    mgr._sessions.get_or_create = _get_or_create
    info = _run_info(_HOOKED, _OFF)
    slot = dash.get_slot(_PARENT.removeprefix("dashboard:"))
    before = len(slot.messages)

    raised = _drive(mgr, info, **({"acp_backend": _OFF} if configured else {}))

    assert isinstance(raised, RuntimeError) is not configured
    assert len(layer.prompts) == (1 if configured else 0)
    # The origin has a tab: a configured start's line is a row there.
    assert (len(slot.messages) == before + 1) is configured


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step", "said_file")
async def test_a_step_session_that_names_no_backend_is_judged_on_the_gates_pick(
    canary, monkeypatch, dash
):
    """An unnamed step on a warm process of a guarded pool agent, whose session names
    no backend: judged on what the gate gives its key, which is a configured one,
    so it runs and the line is said once."""
    from kiro_crew.workflows.agent_exec import build_agent_fn

    monkeypatch.setattr(guards, "_configured_for", lambda key, config: _OFF)
    layer = canary({ACP_BACKEND_KAS, _OFF})
    sessions = _StepSessions(layer, pool_agent=_HOOKED)

    async def _get_or_create(key, agent=None, **kw):  # type: ignore[no-untyped-def]
        return _unnamed_client(layer, key, agent or _HOOKED), True, False

    sessions.get_or_create = _get_or_create  # type: ignore[method-assign]
    lines: list[str] = []
    slot = dash.get_slot(_PARENT.removeprefix("dashboard:"))
    before = len(slot.messages)
    fn = build_agent_fn(sessions, run_id="wf_n", session_key=_PARENT)
    for _ in range(2):
        step = fn("p", {"_on_notice": lines.append})
        assert await asyncio.wait_for(step, default_timeout()) == "ok"
    # The chat has a tab, so the line went there once; the run's log took none.
    assert lines == []
    assert len(slot.messages) == before + 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
async def test_a_host_approval_of_a_guard_held_prompt_is_a_refusal(sel_calls):
    from kiro_crew.subagent_host_decision import HostSpawnDecision
    from kiro_crew.testing.wait import async_wait_until

    async def _host_yes(*_a: object):  # type: ignore[no-untyped-def]
        return HostSpawnDecision(True, "")

    mgr = _manager("yolo", _host_yes)

    info = await _spawn(mgr, "yolo", "sync", agent=_HOOKED, backend=_OFF)
    await async_wait_until(
        timeout=default_timeout(), predicate=lambda: info.done, describe=lambda: info.error
    )

    assert mgr._run.call_count == 0
    assert info.guard_consent is None
    assert REFUSED_REASON in _reasons(sel_calls)


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
async def test_a_host_approval_of_a_prompt_held_for_nothing_still_starts():
    from kiro_crew.subagent_host_decision import HostSpawnDecision
    from kiro_crew.testing.wait import async_wait_until

    async def _host_yes(*_a: object):  # type: ignore[no-untyped-def]
        return HostSpawnDecision(True, "")

    mgr = _manager("none", _host_yes)

    await _spawn(mgr, "none", "sync", agent=_UNGUARDED, backend=_OFF)
    await async_wait_until(
        timeout=default_timeout(),
        predicate=lambda: mgr._run.call_count,
        describe=lambda: mgr._run.call_count,
    )


class _RaisingRelease(_StepSessions):
    """A step session layer whose ``release`` fails."""

    def __init__(self, *a: Any, new: bool = True, **k: Any) -> None:
        super().__init__(*a, **k)
        self.new = new
        self.released: list[tuple[str, bool]] = []

    async def get_or_create(self, key, agent=None, **kw):  # type: ignore[no-untyped-def]
        backend = kw.get("backend_override") or self.backend
        return self.layer.client(key, agent or self.pool_agent, backend), self.new, False

    def release(self, key, *, cleanup=False):  # type: ignore[no-untyped-def]
        self.released.append((key, cleanup))
        raise RuntimeError("release failed")


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step")
async def test_a_refused_step_closes_its_session_even_when_release_fails(canary):
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused, build_agent_fn

    layer = canary({ACP_BACKEND_KAS})
    sessions = _RaisingRelease(layer, backend="codex", pool_agent=_HOOKED)
    fn = build_agent_fn(sessions, run_id="wf_r", session_key=_PARENT)

    with pytest.raises(WorkflowSpawnRefused):
        await asyncio.wait_for(fn("p", {}), default_timeout())
    assert sessions.destroyed == ["wf:wf_r:0"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step")
async def test_a_refused_step_leaves_a_reused_named_session_open(canary):
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused
    from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

    layer = canary({ACP_BACKEND_KAS})
    sessions = _RaisingRelease(layer, backend="codex", pool_agent=_HOOKED, new=False)
    fn, pool = build_pooled_agent_fn(sessions, run_id="wf_s", session_key=_PARENT)
    try:
        with pytest.raises(WorkflowSpawnRefused):
            await asyncio.wait_for(fn("p", {"session": "chain"}), default_timeout())
        assert sessions.destroyed == []
        assert sessions.released == [("chain", False)]
    finally:
        await asyncio.wait_for(pool.shutdown(), default_timeout())


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step")
async def test_a_step_cancelled_while_it_is_judged_closes_its_session(canary, monkeypatch):
    from kiro_crew.workflows.agent_exec import build_agent_fn

    entered = threading.Event()
    release = threading.Event()

    def _slow(*_a: object) -> tuple[tuple[str, ...], bool]:
        entered.set()
        release.wait(default_timeout())
        return (), False

    monkeypatch.setattr(guards, "_step_verdict", _slow)
    layer = canary({ACP_BACKEND_KAS})
    sessions = _StepSessions(layer, pool_agent=_HOOKED)
    fn = build_agent_fn(sessions, run_id="wf_c", session_key=_PARENT)

    from kiro_crew.testing.wait import async_wait_until

    step = asyncio.ensure_future(fn("p", {}))
    await async_wait_until(
        timeout=default_timeout(), predicate=entered.is_set, describe=lambda: step.done()
    )
    step.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(step, default_timeout())
    assert sessions.destroyed == ["wf:wf_c:0"]


@pytest.mark.asyncio
async def test_a_batch_of_the_same_set_writes_one_line(said_file):
    lines: list[str] = []
    await asyncio.wait_for(
        asyncio.gather(
            *(
                guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), "", on_notice=lines.append)
                for _ in range(5)
            )
        ),
        default_timeout(),
    )
    assert len(lines) == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("said_file", "origin_on_off")
async def test_a_note_on_a_result_does_not_stop_a_later_chat_row(dash):
    notes: list[str] = []
    slot = dash.get_slot(_PARENT.removeprefix("dashboard:"))
    before = len(slot.messages)
    await guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), "cron:job-9", on_notice=notes.append)
    await guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), "cron:job-9", on_notice=notes.append)
    await guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), _PARENT)
    await guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), _PARENT)
    await guards.say_once(_HOOKED, _OFF, (GUARD_HOOK,), "cron:job-9", on_notice=notes.append)
    assert len(notes) == 1
    assert len(slot.messages) == before + 1


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", [None, "/", "/.", "/subagent_keep1"])
async def test_spawn_holds_and_admission_holds_read_the_same_reading(monkeypatch, tmp_path, suffix):
    """The gate takes the off-loop reading: no second read for the same placement."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo, validate_cwd

    loop_thread = threading.get_ident()
    reads = []

    def read(agent, folder, backend, *_args):
        assert threading.get_ident() != loop_thread
        reads.append((agent, folder, backend))
        return (GUARD_HOOK,)

    monkeypatch.setattr(guards, "lost_guards", read)
    cfg = KiroCrewConfig()
    cfg.agent.subagent_cwd_allowed_roots = [str(tmp_path)]
    monkeypatch.setattr(guards, "_config_or_none", lambda: cfg)
    mgr = SimpleNamespace(_sessions=MagicMock(), _agents={})
    mgr._sessions.get_agent.return_value = "parent-agent"
    mgr._sessions.get_provider.return_value = None
    mgr._sessions._pool_cwd = str(tmp_path)
    execution = execution_for_store("")
    raw = str(tmp_path) + suffix if suffix is not None else ""
    params = {"backend": _OFF, "_execution_context": execution.to_record(), "cwd": raw}
    if suffix == "/subagent_keep1":
        from kiro_crew.session_work_dir import conversation_run_dir

        monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path))
        cfg.agent.subagent_cwd_allowed_roots = []
        Path(raw).mkdir()
        assert validate_cwd(raw, [])[1]
        params["conversation_key"] = "subagent:keep1"
        admitted = conversation_run_dir(raw, "subagent:keep1")
        assert admitted == str(Path(raw).resolve())
    else:
        admitted, error = validate_cwd(raw, cfg.agent.subagent_cwd_allowed_roots)
        assert not error
    held = await asyncio.wait_for(
        asyncio.to_thread(guards.spawn_holds, mgr, _PARENT, "", params), default_timeout()
    )
    info = SubagentInfo(id="h1", task="t", parent_session_key=_PARENT, backend=_OFF, cwd=admitted)
    info.execution_context = execution
    hold = guards.guard_hold_in(guards.admission_holds(mgr, info, False, held, "", cfg))
    assert hold is not None and hold.consent == (reads[0][0], _OFF, (GUARD_HOOK,))
    assert reads == [(hold.consent[0], admitted or str(tmp_path), _OFF)]


@pytest.mark.parametrize("hold", ["guard", "bot"])
def test_a_telegram_trust_control_is_withheld_only_for_a_guard_hold(hold):
    """A guard hold: approve or deny only, and a Trust press approves once. A bot's
    held limit keeps the Trust control and its standing grant."""
    from test_spawn_approval_delivery import _press
    from test_telegram import _dispatcher

    from kiro_crew.messaging.session_trust import is_session_trusted, remove_trusted_session
    from kiro_crew.testing.wait import async_wait_until

    d, cli, _sess = _dispatcher({7})
    session_key = d._session_key(("direct", "7"))
    # The grant is process-wide: this test starts and ends with none on its session.
    remove_trusted_session(session_key)
    phrases = [BackendGuardHold(_HOOKED, _OFF, (GUARD_HOOK,))] if hold == "guard" else ["held"]

    async def _go() -> tuple[bool, list[str]]:
        with mate_held_rules.held_call(phrases):
            task = asyncio.ensure_future(
                d.deliver_spawn_approval("spawn:held", "spawn_run(build)", session_key)
            )
        await async_wait_until(lambda: cli.sent)
        _text, markup = cli.sent[0]
        flags = [b["callback_data"].rsplit(":", 1)[1] for r in markup["inline_keyboard"] for b in r]
        await _press(d, session_key, "spawn:held", "t")
        return await asyncio.wait_for(task, default_timeout()), sorted(flags)

    try:
        approved, flags = asyncio.run(_go())
        trusted = is_session_trusted(session_key)
    finally:
        remove_trusted_session(session_key)
    assert approved is True
    assert flags == (["0", "1"] if hold == "guard" else ["0", "1", "t"])
    assert trusted is (hold == "bot")


@pytest.mark.asyncio
@pytest.mark.parametrize("one_time", [True, False], ids=["guard", "bot"])
async def test_a_trust_click_on_a_held_slack_prompt_grants_only_off_a_guard_hold(
    monkeypatch, one_time
):
    """``one_time`` is what the owner card sets for a guard hold only."""
    from kiro_crew.slack import handler as sh

    monkeypatch.setattr(sh, "is_allowed_user", lambda uid: uid == "U1")
    saved = dict(sh._pending_approvals)
    saved_trust = dict(sh._trusted_sessions)
    sh._pending_approvals.clear()
    sh._trusted_sessions.clear()
    try:
        prompt = sh._PendingApproval(None, "req-1", "slack:th1", one_time=one_time)  # type: ignore[arg-type]
        sh._pending_approvals["D1:m1"] = prompt
        await sh.handle_interaction(
            "D1",
            "m1",
            "trust_tool",
            user_id="U1",
            thread_ts="th1",
            slack=MagicMock(),
            sessions=MagicMock(),
        )
        assert prompt.future.result() != sh._OUTCOME_REJECTED
        assert ("slack:th1" in sh._trusted_sessions) is not one_time
    finally:
        sh._pending_approvals.clear()
        sh._pending_approvals.update(saved)
        sh._trusted_sessions.clear()
        sh._trusted_sessions.update(saved_trust)
