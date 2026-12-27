"""The backend-guard judgement on a reused or warm workflow session, and its reads.

A second step on a live named session, a warm pooled worker's fresh conversation,
a configuration that cannot be read, the judgement's own teardown, and the Slack
owner card under a held call. The layers, fixtures and test agents are those of
``test_spawn_backend_guards``. No test asserts user-facing words.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import source_corpus
from test_spawn_backend_guards import (  # noqa: F401 - fixtures are found by name
    _HOOKED,
    _OFF,
    _PARENT,
    _PRE_TOOL_USE,
    _UNGUARDED,
    _AskedPerson,
    _Canary,
    _manager,
    _reasons,
    _refused_run,
    _run_manager,
    _spawn,
    _StepSessions,
    _unnamed_client,
    _until_prompt_or_end,
    _write_agent,
    agents,
    canary,
    dash,
    origin_on_off,
    picks,
    quiet_step,
    said_file,
    sel_calls,
)

from kiro_crew import mate_held_rules
from kiro_crew import subagent_backend_guards as guards
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_KNOWN,
    resolve_selected_backend,
)
from kiro_crew.subagent_backend_guards import GUARD_HOOK, REFUSED_REASON, BackendGuardHold
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.usefixtures(
    "healthy_host_memory", "ample_host_free_memory", "close_subagent_managers"
)


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
@pytest.mark.parametrize(
    "tool, settings, restricts",
    [
        ("use_aws", {"allowedServices": ["s3"]}, False),
        ("use_aws", {"autoAllowReadonly": True}, False),
        ("useAws", {"allowedServices": ["s3"]}, False),
        ("aws", {"autoAllowReadonly": True}, False),
        ("aws", {"allowedServices": ["s3"], "deniedServices": ["iam"]}, True),
        ("use_aws", {"autoAllowReadonly": "invalid"}, True),
        ("grep", {"allowReadOnly": True}, False),
    ],
)
def test_only_limits_count_as_lost_guards(backend, tool, settings, restricts):
    _write_agent("guard-settings", {"toolsSettings": {tool: settings}})
    expected = (guards.GUARD_OTHER,) if restricts and backend != ACP_BACKEND_KIRO else ()
    assert guards.lost_guards("guard-settings", "", backend) == expected


@pytest.mark.asyncio
async def test_record_consent_keeps_approval_when_state_write_fails():
    hold = BackendGuardHold(_HOOKED, _OFF, (GUARD_HOOK,))
    info = SimpleNamespace(guard_consent=None)
    manager = SimpleNamespace(_write_state_off_loop=AsyncMock(side_effect=OSError))
    await guards.record_consent(manager, info, [hold])
    manager._write_state_off_loop.assert_awaited_once()
    assert info.guard_consent == hold.consent


class _LiveStepSessions(_StepSessions):
    """Named sessions that stay live under their key: a second claim gets the same one."""

    def __init__(self, layer: _Canary, **kw: Any):
        super().__init__(layer, **kw)
        self.live: dict[str, Any] = {}
        self.agents: dict[str, str] = {}

    async def get_or_create(self, key, agent=None, **kw):  # type: ignore[no-untyped-def]
        if key in self.live:
            return self.live[key], False, False
        client, _new, _resumed = await super().get_or_create(key, agent, **kw)
        self.live[key] = client
        self.agents[key] = agent or self.pool_agent
        return client, True, False

    def get_agent(self, key: str) -> str:
        return self.agents.get(key, "")

    def get_provider(self, key):  # type: ignore[no-untyped-def]
        return self.live.get(key)


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step")
@pytest.mark.parametrize("leg", ["dedicated", "unpooled-named"])
async def test_a_second_step_on_a_live_named_session_reaches_the_same_session(
    canary, monkeypatch, leg  # noqa: F811
):
    """The second step names a backend and no agent; the default agent would lose a
    guard there, but the live session runs an agent with none, and it is judged as
    that agent."""
    from kiro_crew.workflows import shared_nodes
    from kiro_crew.workflows.agent_exec import build_agent_fn
    from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

    monkeypatch.setattr(shared_nodes, "_DEDICATED_DEFAULT_AGENT", _HOOKED)
    layer = canary({ACP_BACKEND_KAS})
    sessions = _LiveStepSessions(layer)
    pool = None
    if leg == "dedicated":
        fn = build_agent_fn(sessions, run_id="wf_l", session_key=_PARENT)
    else:
        fn, pool = build_pooled_agent_fn(sessions, run_id="wf_l", session_key=_PARENT)
    try:
        first = {"session": "chain", "agent": _UNGUARDED, "backend": _OFF}
        assert await asyncio.wait_for(fn("p", first), default_timeout()) == "ok"
        second = {"session": "chain", "backend": _OFF}
        assert await asyncio.wait_for(fn("p", second), default_timeout()) == "ok"
    finally:
        if pool is not None:
            await asyncio.wait_for(pool.shutdown(), default_timeout())
    assert len(layer.opened) == 1
    assert layer.prompts == [(_UNGUARDED, _OFF), (_UNGUARDED, _OFF)]
    assert sessions.destroyed == []


@pytest.fixture
def unreadable_config(monkeypatch) -> None:
    from kiro_crew.config import KiroCrewConfig

    def _unreadable(*_a: object, **_k: object) -> Any:
        raise OSError("config unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_unreadable))


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "unreadable_config")
async def test_an_unreadable_config_fails_no_agent_without_guards(canary):  # noqa: F811
    layer = canary({ACP_BACKEND_KAS})
    sessions = _StepSessions(layer)

    unnamed = _unnamed_client(layer, "wf:r:1", _UNGUARDED)
    await guards.judge_step_session(
        sessions, "wf:r:1", unnamed, agent=_UNGUARDED, cwd=None, origin_key=_PARENT, opened=True
    )
    on_off = layer.client("wf:r:2", _UNGUARDED, _OFF)
    await guards.judge_step_session(
        sessions, "wf:r:2", on_off, agent=_UNGUARDED, cwd=None, origin_key=_PARENT, opened=True
    )
    assert sessions.destroyed == []
    assert guards.failover_members(_refused_run(_UNGUARDED), ["claude", _OFF]) == ["claude", _OFF]


@pytest.mark.usefixtures("agents")
def test_an_unreadable_config_holds_no_spawn_of_an_agent_without_guards(request):
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo

    mgr = SimpleNamespace(_sessions=MagicMock(), _agents={})
    mgr._sessions.get_agent = MagicMock(return_value="")
    mgr._sessions.get_provider = MagicMock(return_value=None)
    mgr._sessions._pool_cwd = ""
    execution = execution_for_store("")
    info = SubagentInfo(id="h2", task="t", parent_session_key=_PARENT, agent=_UNGUARDED)
    info.execution_context = execution
    params = {"agent": _UNGUARDED, "_execution_context": execution.to_record()}
    request.getfixturevalue("unreadable_config")
    held = guards.spawn_holds(mgr, _PARENT, "", params)
    assert guards.admission_holds(mgr, info, False, held, "", None) == ()


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "unreadable_config")
async def test_a_lost_guard_under_an_unreadable_config_is_judged_not_configured(
    canary,  # noqa: F811
):
    """With no configuration to read, no backend is a configured one: the step is refused."""
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused

    layer = canary({ACP_BACKEND_KAS})
    sessions = _StepSessions(layer)
    provider = layer.client("wf:r:1", _HOOKED, _OFF)
    with pytest.raises(WorkflowSpawnRefused):
        await guards.judge_step_session(
            sessions, "wf:r:1", provider, agent=_HOOKED, cwd=None, origin_key=_PARENT, opened=True
        )
    assert sessions.destroyed == ["wf:r:1"]


class _WarmStepSessions(_StepSessions):
    """A step layer whose sessions start a fresh conversation on the same process."""

    def __init__(self, layer: _Canary, **kw: Any):
        super().__init__(layer, **kw)
        self.fresh = 0

    async def get_or_create(self, key, agent=None, **kw):  # type: ignore[no-untyped-def]
        client, is_new, resumed = await super().get_or_create(key, agent, **kw)

        async def _new_conversation() -> None:
            self.fresh += 1

        client.new_conversation = _new_conversation
        return client, is_new, resumed

    async def run_identity_check(self) -> None:
        """No account to check."""

    def is_retiring(self, _key: str) -> bool:
        return False

    async def end_children_for(self, _key: str) -> None:
        """No children."""

    async def recycle_if_sandbox_tightened(self, _key: str) -> bool:
        return False


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step", "said_file")
@pytest.mark.parametrize("changed", [False, True])
async def test_a_warm_workers_fresh_conversation_is_judged_on_the_config_as_it_is_now(
    canary, sel_calls, origin_on_off, changed  # noqa: F811
):
    """Two steps on one warm worker on ``_OFF``, the configured default; between them
    the default may change to KAS, after which ``_OFF`` is no backend configuration
    gives."""
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused
    from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

    layer = canary({ACP_BACKEND_KAS, _OFF})
    sessions = _WarmStepSessions(layer, backend=_OFF, pool_agent=_HOOKED)
    fn, pool = build_pooled_agent_fn(sessions, run_id="wf_w", session_key=_PARENT)
    try:
        assert await asyncio.wait_for(fn("p", {}), default_timeout()) == "ok"
        if changed:
            origin_on_off.agent.acp_backend = ACP_BACKEND_KAS
            with pytest.raises(WorkflowSpawnRefused):
                await asyncio.wait_for(fn("p", {}), default_timeout())
        else:
            assert await asyncio.wait_for(fn("p", {}), default_timeout()) == "ok"
    finally:
        await asyncio.wait_for(pool.shutdown(), default_timeout())
    assert sessions.fresh == 1
    assert len(layer.opened) == 1
    assert len(layer.prompts) == (1 if changed else 2)
    said = [c for c in sel_calls if c.get("operation") == "subagent.backend_guards_unapplied"]
    assert len(said) == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "said_file", "origin_on_off")
@pytest.mark.parametrize("requested", [None, _HOOKED], ids=["warm-unnamed", "cold-named"])
async def test_step_checks_guards_of_the_agent_that_launched(
    canary, sel_calls, requested  # noqa: F811
):
    layer = canary({ACP_BACKEND_KAS, _OFF})
    sessions = _StepSessions(layer, pool_agent=requested or "")
    key = "wf:r:chain"
    provider = layer.client(key, _HOOKED, _OFF)
    provider.client._agent = _HOOKED
    await guards.judge_step_session(
        sessions, key, provider, agent=requested, cwd=None, origin_key=_PARENT, opened=False
    )
    assert sum(c.get("operation") == "subagent.backend_guards_unapplied" for c in sel_calls) == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
async def test_shared_run_checks_the_named_child_instead_of_the_launch_agent(
    canary, sel_calls  # noqa: F811
):
    provider = canary({ACP_BACKEND_KAS}).client("subagent:child", _HOOKED, _OFF)
    provider.client._agent = _UNGUARDED
    info = _refused_run(_HOOKED)
    info._session_sharing = True
    coord = SimpleNamespace(_manager=SimpleNamespace(_sessions=SimpleNamespace(_pool_cwd="")))
    with pytest.raises(RuntimeError):
        await guards.check_started(coord, info, "subagent:child", _HOOKED, provider)
    assert REFUSED_REASON in _reasons(sel_calls)


class _CheckedAgent(_StepSessions):
    def get_agent(self, key: str) -> str:
        raise RuntimeError("registry gone")


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
async def test_a_lookup_that_fails_while_a_step_is_judged_closes_its_session(
    canary,  # noqa: F811
):
    layer = canary({ACP_BACKEND_KAS})
    sessions = _CheckedAgent(layer)
    provider = layer.client("wf:r:0", _HOOKED, _OFF)
    with pytest.raises(RuntimeError):
        await guards.judge_step_session(
            sessions, "wf:r:0", provider, agent=_HOOKED, cwd=None, origin_key=_PARENT, opened=True
        )
    assert sessions.destroyed == ["wf:r:0"]


class _SlowDestroy(_StepSessions):
    def __init__(self, layer: _Canary, **kw: Any):
        super().__init__(layer, **kw)
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()

    async def destroy(self, key):  # type: ignore[no-untyped-def]
        self.entered.set()
        await self.gate.wait()
        self.destroyed.append(key)


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
async def test_a_refusal_cancelled_during_its_teardown_still_closes_the_session(
    canary,  # noqa: F811
):
    from kiro_crew.testing.wait import async_wait_until

    layer = canary({ACP_BACKEND_KAS})
    sessions = _SlowDestroy(layer)
    provider = layer.client("wf:r:0", _HOOKED, _OFF)
    judged = asyncio.ensure_future(
        guards.judge_step_session(
            sessions, "wf:r:0", provider, agent=_HOOKED, cwd=None, origin_key=_PARENT, opened=True
        )
    )
    await asyncio.wait_for(sessions.entered.wait(), default_timeout())
    judged.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(judged, default_timeout())
    sessions.gate.set()
    await async_wait_until(
        timeout=default_timeout(),
        predicate=lambda: sessions.destroyed,
        describe=lambda: sessions.destroyed,
    )
    assert sessions.destroyed == ["wf:r:0"]


class _ClaimantSessions(_StepSessions):
    """Records the task each release runs in, and which keys were closed."""

    def __init__(self, layer: _Canary, **kw: Any):
        super().__init__(layer, **kw)
        self.released_in: list[tuple[str, Any]] = []

    def release(self, key, *, cleanup=False):  # type: ignore[no-untyped-def]
        self.released_in.append((key, asyncio.current_task()))


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("opened", [True, False], ids=["opened", "reused-named"])
@pytest.mark.parametrize("path", ["refusal", "lookup-error"])
async def test_a_refused_step_releases_in_the_claimants_task(
    canary, monkeypatch, opened, path  # noqa: F811
):
    """The task that claimed the session gives its lease back; only what it opened is closed."""
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused

    layer = canary({ACP_BACKEND_KAS})
    sessions = _ClaimantSessions(layer)
    if path == "lookup-error":

        def _gone(_key: str) -> str:
            raise RuntimeError("registry gone")

        monkeypatch.setattr(sessions, "get_agent", _gone)
    provider = layer.client("wf:r:0", _HOOKED, _OFF)

    async def _claimant() -> Any:
        with pytest.raises((WorkflowSpawnRefused, RuntimeError)):
            await guards.judge_step_session(
                sessions,
                "wf:r:0",
                provider,
                agent=_HOOKED,
                cwd=None,
                origin_key=_PARENT,
                opened=opened,
            )
        return asyncio.current_task()

    claimant = asyncio.ensure_future(_claimant())
    task = await asyncio.wait_for(claimant, default_timeout())
    assert sessions.released_in == [("wf:r:0", task)]
    assert sessions.destroyed == (["wf:r:0"] if opened else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["none", "bot", "guard"])
async def test_the_slack_owner_card_withholds_trust_only_for_a_guard_hold(hold):
    from test_approval_threading import _make_event, _make_gateway, _pre_approved_pending

    from kiro_crew.slack.handler import _ACTION_TRUST

    gateway = _make_gateway()
    gateway.slack.open_dm = AsyncMock(return_value="D_DM")
    gateway.slack.post_blocks = AsyncMock(return_value="approval_ts")
    gateway.slack.update_message = AsyncMock()
    phrases = {
        "none": [],
        "bot": ["held"],
        "guard": [BackendGuardHold(_HOOKED, _OFF, (GUARD_HOOK,))],
    }[hold]
    with (
        patch("kiro_crew.slack.handler.is_yolo_mode", return_value=False),
        patch(
            "kiro_crew.slack.handler._PendingApproval", return_value=_pre_approved_pending()
        ) as pending,
        mate_held_rules.held_call(phrases),
    ):
        approve_fn = gateway._interactive_approval("subagent")
        await approve_fn(_make_event(), "")

    blocks = gateway.slack.post_blocks.call_args.args[1]
    actions = [
        el.get("action_id") for b in blocks if b.get("type") == "actions" for el in b["elements"]
    ]
    assert actions
    assert (_ACTION_TRUST in actions) is (hold != "guard")
    assert pending.call_args.kwargs["one_time"] is (hold == "guard")


class _RecordedNamedSessions(_LiveStepSessions):
    """Named sessions with a resume record, as the allocator keeps them.

    A claim on a key with no live process opens one and answers ``is_new`` true,
    and ``resumed`` true when the key has a record. A live session is handed back
    as it is, with the agent it started with, whatever the claim names. ``destroy``
    removes the record; :meth:`recycle` (an idle expiry) stops the process and
    keeps it.
    """

    def __init__(self, layer: _Canary, **kw: Any):
        super().__init__(layer, **kw)
        self.records: dict[str, str] = {}
        self.claims: list[tuple[str, bool, bool]] = []

    async def get_or_create(self, key, agent=None, **kw):  # type: ignore[no-untyped-def]
        if key in self.live:
            self.claims.append((key, False, False))
            return self.live[key], False, False
        resumed = key in self.records
        client, _new, _resumed = await _StepSessions.get_or_create(self, key, agent, **kw)
        self.live[key] = client
        self.agents[key] = agent or self.pool_agent
        self.records.setdefault(key, f"sid-{len(self.records)}")
        self.claims.append((key, True, resumed))
        return client, True, resumed

    async def destroy(self, key):  # type: ignore[no-untyped-def]
        await super().destroy(key)
        self.live.pop(key, None)
        self.records.pop(key, None)

    def recycle(self, key: str) -> None:
        self.live.pop(key, None)


def _named_step_fn(sessions: Any, leg: str) -> tuple[Any, Any]:
    from kiro_crew.workflows.agent_exec import build_agent_fn
    from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

    if leg == "dedicated":
        return build_agent_fn(sessions, run_id="wf_n", session_key=_PARENT), None
    return build_pooled_agent_fn(sessions, run_id="wf_n", session_key=_PARENT)


_NAMED_LEGS = ["dedicated", "unpooled-named"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step")
@pytest.mark.parametrize("leg", _NAMED_LEGS)
async def test_a_refused_step_keeps_a_named_sessions_resume_record(canary, leg):  # noqa: F811
    """A named session re-attached after its process was recycled, then refused for a
    lost guard, keeps its record, and a later step resumes it."""
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused

    layer = canary({ACP_BACKEND_KAS})
    sessions = _RecordedNamedSessions(layer)
    fn, pool = _named_step_fn(sessions, leg)
    unguarded = {"session": "chain", "agent": _UNGUARDED, "backend": _OFF}
    try:
        assert await asyncio.wait_for(fn("p", unguarded), default_timeout()) == "ok"
        (key,) = sessions.records
        record = sessions.records[key]
        sessions.recycle(key)
        with pytest.raises(WorkflowSpawnRefused):
            await asyncio.wait_for(
                fn("p", {"session": "chain", "agent": _HOOKED, "backend": _OFF}), default_timeout()
            )
        assert sessions.claims[-1] == (key, True, True)
        assert sessions.destroyed == []
        assert sessions.records == {key: record}
        sessions.recycle(key)
        assert await asyncio.wait_for(fn("p", unguarded), default_timeout()) == "ok"
    finally:
        if pool is not None:
            await asyncio.wait_for(pool.shutdown(), default_timeout())
    assert sessions.claims[-1] == (key, True, True)
    assert sessions.records == {key: record}
    assert layer.prompts == [(_UNGUARDED, _OFF), (_UNGUARDED, _OFF)]


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step")
@pytest.mark.parametrize("leg", _NAMED_LEGS)
@pytest.mark.parametrize("next_agent", [_HOOKED, _UNGUARDED], ids=["same-agent", "another-agent"])
async def test_the_step_after_a_refused_named_step_is_judged_again(
    canary, leg, next_agent  # noqa: F811
):
    """The refused step's process stays live under the name, never prompted. The next
    step on that name reaches it as a session that is not new, and is judged as the
    agent that process runs, whichever agent the step names."""
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused

    layer = canary({ACP_BACKEND_KAS})
    sessions = _RecordedNamedSessions(layer)
    fn, pool = _named_step_fn(sessions, leg)
    try:
        with pytest.raises(WorkflowSpawnRefused):
            await asyncio.wait_for(
                fn("p", {"session": "chain", "agent": _HOOKED, "backend": _OFF}), default_timeout()
            )
        (key,) = sessions.live
        with pytest.raises(WorkflowSpawnRefused):
            await asyncio.wait_for(
                fn("p", {"session": "chain", "agent": next_agent, "backend": _OFF}),
                default_timeout(),
            )
    finally:
        if pool is not None:
            await asyncio.wait_for(pool.shutdown(), default_timeout())
    assert sessions.claims == [(key, True, False), (key, False, False)]
    assert len(layer.opened) == 1
    assert layer.prompts == []
    assert sessions.destroyed == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step", "said_file", "origin_on_off")
@pytest.mark.parametrize("leg", _NAMED_LEGS)
async def test_a_live_named_session_on_a_configured_backend_is_judged_at_each_step(
    canary, monkeypatch, sel_calls, leg  # noqa: F811
):
    """Two steps on one live named session on the configured default backend:
    both are judged, both reach their prompt, and the line is said once."""
    layer = canary({ACP_BACKEND_KAS, _OFF})
    sessions = _RecordedNamedSessions(layer)
    judged: list[tuple[str, str]] = []
    read = guards.lost_guards

    def _read(agent: str, folder: str, backend: str, session_key: str = "") -> tuple[str, ...]:
        judged.append((agent, backend))
        return read(agent, folder, backend, session_key)

    monkeypatch.setattr(guards, "lost_guards", _read)
    fn, pool = _named_step_fn(sessions, leg)
    step = {"session": "chain", "agent": _HOOKED, "backend": _OFF}
    try:
        assert await asyncio.wait_for(fn("p", step), default_timeout()) == "ok"
        assert await asyncio.wait_for(fn("p", step), default_timeout()) == "ok"
    finally:
        if pool is not None:
            await asyncio.wait_for(pool.shutdown(), default_timeout())
    assert [claim[1] for claim in sessions.claims] == [True, False]
    assert judged == [(_HOOKED, _OFF), (_HOOKED, _OFF)]
    assert layer.prompts == [(_HOOKED, _OFF), (_HOOKED, _OFF)]
    said = [c for c in sel_calls if c.get("operation") == "subagent.backend_guards_unapplied"]
    assert len(said) == 1


# --- A chat's own backend pick is not a configured backend ------------------------


@pytest.fixture
def chat_picked_off():
    """``_PARENT`` was created on ``_OFF`` by the caller that created it: its pick."""
    from kiro_crew.members_parts import member_sessions

    member_sessions.note_session_backend_pick(_PARENT, _OFF)


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "chat_picked_off", "said_file")
@pytest.mark.parametrize("nobody", [False, True], ids=["a-person", "nobody-to-ask"])
async def test_a_run_on_its_chats_picked_backend_is_held_or_refused(
    sel_calls, nobody  # noqa: F811
):
    """A run that names no backend inherits its chat's pick, as ``spawn_run`` does. The
    pick is not configuration: a person is asked, and with nobody to ask the run is
    refused. Neither path starts the run or writes the line."""
    from kiro_crew.dashboard.messaging_api.spawn import _inherited_backend_name
    from kiro_crew.testing.wait import async_wait_until

    inherited = _inherited_backend_name(_PARENT, member=False)
    assert inherited == _OFF
    asked = _AskedPerson()
    mgr = _manager("yolo", None if nobody else asked)

    info = await _spawn(mgr, "yolo", "sync", agent=_HOOKED, backend=inherited)

    if nobody:
        assert info is not None and info.done
        assert REFUSED_REASON in _reasons(sel_calls)
    else:
        await async_wait_until(
            timeout=default_timeout(),
            predicate=lambda: asked.descriptions,
            describe=lambda: asked.request_ids,
        )
        assert asked.held == [True]
        assert asked.descriptions[0].index("spawn_run(") > 0
        asked.gate.set()
    assert mgr._run.call_count == 0
    said = [c for c in sel_calls if c.get("operation") == "subagent.backend_guards_unapplied"]
    assert said == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("agents", "quiet_step", "chat_picked_off", "said_file")
async def test_a_step_of_a_run_from_a_chat_with_a_pick_is_refused_on_that_backend(
    canary,  # noqa: F811
):
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused, build_agent_fn

    layer = canary({ACP_BACKEND_KAS})
    sessions = _StepSessions(layer, backend=_OFF)
    lines: list[str] = []
    fn = build_agent_fn(sessions, run_id="wf_p", session_key=_PARENT)

    with pytest.raises(WorkflowSpawnRefused):
        await asyncio.wait_for(
            fn("p", {"agent": _HOOKED, "backend": _OFF, "_on_notice": lines.append}),
            default_timeout(),
        )
    assert layer.prompts == []
    assert lines == []
    assert sessions.destroyed


# --- A bot's own worker is judged at admission as it will start -----------------

_MEMBER = "pixel"


@pytest.fixture
def bot_worker(monkeypatch) -> Any:
    """A bot's own worker execution: its stock file sets no hook, its merged spec does.

    The merged spec is the one ``mate_service_scope_spec`` gives the member before
    its session exists and the session once it does.
    """
    from pathlib import Path

    from kiro_crew import mate_worker
    from kiro_crew.config import paths
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    worker = mate_worker.MATE_WORKER_AGENT
    _write_agent(worker, {"description": "the stock worker: no guards"}, paths.mate_agents_dir())
    merged = {"name": worker, "hooks": _PRE_TOOL_USE}

    def _scope(agent: str, key: str, *, member_id: str | None = None) -> Any:
        if agent != worker or not (member_id == _MEMBER or (member_id is None and key)):
            return None
        return merged, Path("/merged")

    monkeypatch.setattr(mate_worker, "mate_service_scope_spec", _scope)
    store = MemoryStoreRef(f"member-{_MEMBER}", _MEMBER)
    return ExecutionContext(_MEMBER, store, "template", worker, selection_name=worker)


@pytest.mark.asyncio
@pytest.mark.usefixtures("said_file")
async def test_a_bots_worker_on_an_unconfigured_backend_is_held_at_admission(
    canary, bot_worker  # noqa: F811
):
    """A person is asked before the run starts; approved, it reaches its first prompt
    with the consent recorded, which the start's merged-spec read accepts."""
    from kiro_crew.mate_worker import MATE_WORKER_AGENT
    from kiro_crew.testing.wait import async_wait_until

    asked = _AskedPerson(answer=True)
    layer = canary({ACP_BACKEND_KAS})
    mgr = _run_manager(layer, is_yolo=lambda: True, on_spawn_approval=asked)
    info = mgr.spawn(
        "t", parent_session_key=_PARENT, backend=_OFF, _execution_context=bot_worker.to_record()
    )
    assert info is not None
    await async_wait_until(
        timeout=default_timeout(),
        predicate=lambda: asked.request_ids or info.done,
        describe=lambda: (info.done, info.error),
    )
    assert asked.request_ids == [f"spawn:{info.id}"] and asked.held == [True]
    assert layer.opened == []
    asked.gate.set()
    await _until_prompt_or_end(layer, info)
    assert info.guard_consent == (MATE_WORKER_AGENT, _OFF, (GUARD_HOOK,))
    assert layer.prompts == [(MATE_WORKER_AGENT, _OFF)]
    await asyncio.wait_for(mgr.cancel_all(), default_timeout())


@pytest.mark.usefixtures("said_file")
def test_a_bots_worker_with_nobody_to_ask_is_refused_at_admission(
    bot_worker, sel_calls  # noqa: F811
):
    mgr = _manager("yolo", None)

    info = mgr.spawn(
        "t", parent_session_key=_PARENT, backend=_OFF, _execution_context=bot_worker.to_record()
    )

    assert info is not None and info.done
    assert REFUSED_REASON in _reasons(sel_calls)
    assert mgr._run.call_count == 0


# --- Every start is judged through the one resolver ------------------------------

#: The places a start is judged, by file and function; each reaches ``start_guards``.
_JUDGED_AT = {
    ("subagent_backend_guards.py", "spawn_holds"),
    ("subagent_backend_guards.py", "admission_holds"),
    ("subagent_backend_guards.py", "failover_members"),
    ("subagent_backend_guards.py", "check_start"),
    ("subagent_backend_guards.py", "check_started"),
    ("subagent_backend_guards.py", "judge_step_session"),
    ("dashboard/session_control_parts/session_create_guards.py", "_judge"),
}
_READERS = {"lost_guards", "worker_lost_guards"}


def _module_facts(path: Any) -> tuple[dict[str, set[str]], list[tuple[str, str]]]:
    """Per top-level function, every name it calls; and each reader reference, by function."""
    import ast

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    calls: dict[str, set[str]] = {}
    refs: list[tuple[str, str]] = []
    for top in tree.body:
        owner = top.name if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)) else ""
        for node in ast.walk(top):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                calls.setdefault(owner, set()).add(name)
            used = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
            if isinstance(node, (ast.Name, ast.Attribute)) and used in _READERS:
                refs.append((owner, used))
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                refs.extend((owner, a.name) for a in node.names if a.name in _READERS)
    return calls, refs


def _reaches(calls: dict[str, set[str]], start: str, target: str) -> bool:
    seen, todo = set(), [start]
    while todo:
        name = todo.pop()
        if name == target:
            return True
        if name not in seen:
            seen.add(name)
            todo.extend(calls.get(name, ()))
    return False


def test_only_the_resolver_reads_an_agents_guards_and_every_start_goes_through_it():
    from pathlib import Path

    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    # A file naming neither can hold no reader reference and reach no resolver.
    files = [
        path
        for path, _text in source_corpus.iter_candidate_sources(
            require_any=("lost_guards", "start_guards")
        )
    ]
    assert files
    outside: list[tuple[str, str, str]] = []
    reached: set[tuple[str, str]] = set()
    for path in files:
        rel = path.relative_to(root).as_posix()
        calls, refs = _module_facts(path)
        for owner, name in refs:
            if not (rel == "subagent_backend_guards.py" and owner == "start_guards"):
                outside.append((rel, owner, name))
        reached |= {
            (f, fn) for f, fn in _JUDGED_AT if f == rel and _reaches(calls, fn, "start_guards")
        }
    assert outside == [], "only start_guards may call or import lost_guards/worker_lost_guards"
    assert reached == _JUDGED_AT, "a place that judges a start no longer goes through start_guards"


@pytest.mark.parametrize(
    "lost", [(GUARD_HOOK,), (GUARD_HOOK, guards.GUARD_SHELL), (guards.GUARD_UNREADABLE,)]
)
def test_a_prompt_and_the_line_open_alike_and_each_ends_with_its_own_way_forward(lost):
    """What does not run is said the same way on a prompt and on the line said once,
    with the agent's guards as the subject; the line then says where to switch, the
    prompt alone ends with what approving does, and a hold reads as its prompt. An
    unreadable file names no other harness."""
    other = guards._label(ACP_BACKEND_KAS)
    said = guards.guard_sentence(_HOOKED, lost, _OFF)
    prompt = guards.guard_prompt(_HOOKED, lost, _OFF, other)
    line = guards.guard_notice(_HOOKED, lost, _OFF, other)

    allow = guards._approving(lost)
    assert prompt.startswith(said) and line.startswith(said)
    assert prompt.endswith(f" {allow}") and "Approving" not in line
    assert said.startswith(f"{_HOOKED}'s ") and said.index(guards._label(_OFF)) > len(_HOOKED)
    if guards.GUARD_UNREADABLE in lost:
        assert prompt == f"{said} {allow}" and other not in line and len(line) > len(said)
    else:
        named = prompt.removesuffix(f" {allow}")
        assert other in named.removeprefix(said) and line.startswith(named)
        assert guards.PLACE_SETTINGS in line.removeprefix(named)
    assert str(BackendGuardHold(_HOOKED, _OFF, lost, other)) == prompt
    # A person reads what the hook does, not its agent-file name.
    assert GUARD_HOOK not in said


def _installed(monkeypatch, backends: list[str]) -> None:
    from kiro_crew import acp_failover_chain

    monkeypatch.setattr(acp_failover_chain, "_available_backends", lambda: list(backends))


def _runs(lost: tuple[str, ...], backend: str) -> bool:
    if lost == (GUARD_HOOK,):
        return guards._runs_spec_hooks(backend)
    return backend == ACP_BACKEND_KIRO


@pytest.mark.parametrize("lost", [(GUARD_HOOK,), (GUARD_HOOK, guards.GUARD_SHELL)])
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_the_named_harness_runs_what_is_lost_and_is_never_the_one_that_loses_it(
    monkeypatch, lost, backend
):
    _installed(monkeypatch, sorted(ACP_BACKENDS_KNOWN))
    cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend=backend))
    # ``""`` runs KAS, so the two are one harness and neither is the other's way out.
    same = resolve_selected_backend(backend)
    qualifying = {
        guards._label(b)
        for b in ACP_BACKENDS_KNOWN
        if resolve_selected_backend(b) != same and _runs(lost, b)
    }

    other = guards.harness_that_runs(lost, backend, cfg)

    none_found = "" if lost == (GUARD_HOOK,) else None
    assert other in qualifying if qualifying else other == none_found
    assert other != guards._label(backend)


@pytest.mark.parametrize("kiro_installed", [True, False])
def test_a_lost_limit_names_kiro_cli_only_when_it_is_installed(monkeypatch, kiro_installed):
    """Only Kiro CLI is checked for a lost limit, so without it the answer is not
    known and the prompt is the guard sentence and what approving does."""
    others = [b for b in sorted(ACP_BACKENDS_KNOWN) if b not in (_OFF, ACP_BACKEND_KIRO)]
    _installed(monkeypatch, others + [_OFF] + ([ACP_BACKEND_KIRO] if kiro_installed else []))
    lost = (GUARD_HOOK, guards.GUARD_SHELL)

    other = guards.harness_that_runs(lost, _OFF, None)

    if kiro_installed:
        assert other == guards._label(ACP_BACKEND_KIRO)
    else:
        assert other is None
        assert guards.guard_prompt(_HOOKED, lost, _OFF, other) == (
            f"{guards.guard_sentence(_HOOKED, lost, _OFF)} {guards._approving(lost)}"
        )


def test_the_install_default_is_named_first_then_kiro_agent(monkeypatch):
    hook = (GUARD_HOOK,)
    runners = sorted(b for b in ACP_BACKENDS_KNOWN if b != _OFF and _runs(hook, b))
    default = next(b for b in runners if b != ACP_BACKEND_KAS)
    _installed(monkeypatch, runners + [_OFF])

    def named(acp_backend: str) -> str | None:
        cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend=acp_backend))
        return guards.harness_that_runs(hook, _OFF, cfg)

    assert named(default) == guards._label(default)
    assert named(_OFF) == guards._label(ACP_BACKEND_KAS)


def test_nothing_installed_names_no_harness_and_no_place(monkeypatch):
    _installed(monkeypatch, [_OFF])
    lost = (GUARD_HOOK,)

    other = guards.harness_that_runs(lost, _OFF, None)

    assert other == ""
    assert guards.guard_notice(_HOOKED, lost, _OFF, other) == guards.guard_notice(
        _HOOKED, lost, _OFF, other, place=""
    )
    assert len(guards.guard_prompt(_HOOKED, lost, _OFF, other)) > len(
        guards.guard_sentence(_HOOKED, lost, _OFF)
    )


def test_a_hold_built_without_a_name_names_no_harness_and_copies_whole():
    import copy

    lost = (GUARD_HOOK,)
    bare = BackendGuardHold(_HOOKED, _OFF, lost)
    named = BackendGuardHold(_HOOKED, _OFF, lost, guards._label(ACP_BACKEND_KAS))

    assert str(bare) == f"{guards.guard_sentence(_HOOKED, lost, _OFF)} {guards._approving(lost)}"
    assert len(named) > len(bare) and bare.consent == named.consent == (_HOOKED, _OFF, lost)
    for hold in (bare, named):
        for made in (copy.copy(hold), copy.deepcopy(hold)):
            assert isinstance(made, BackendGuardHold) and str(made) == str(hold)
            assert (made.consent, made.other, made.refusal) == (
                hold.consent,
                hold.other,
                hold.refusal,
            )


@pytest.mark.asyncio
async def test_the_name_is_read_with_the_reading_off_the_loop_and_not_when_read_inline(
    monkeypatch,
):
    """``spawn_holds`` names the harness on its worker thread and the hold carries it;
    an admission that reads inline names none and calls nothing that probes."""
    import threading

    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo

    loop_thread = threading.get_ident()
    named: list[str] = []

    def runs(lost, backend, _config):  # type: ignore[no-untyped-def]
        assert threading.get_ident() != loop_thread
        named.append(backend)
        return guards._label(ACP_BACKEND_KAS)

    monkeypatch.setattr(guards, "lost_guards", lambda *_a: (GUARD_HOOK,))
    monkeypatch.setattr(guards, "harness_that_runs", runs)
    cfg = KiroCrewConfig()
    monkeypatch.setattr(guards, "_config_or_none", lambda: cfg)
    mgr = SimpleNamespace(_sessions=MagicMock(), _agents={})
    mgr._sessions.get_agent.return_value = "parent-agent"
    mgr._sessions.get_provider.return_value = None
    mgr._sessions._pool_cwd = ""
    execution = execution_for_store("")
    params = {"backend": _OFF, "_execution_context": execution.to_record(), "cwd": ""}
    held = await asyncio.wait_for(
        asyncio.to_thread(guards.spawn_holds, mgr, _PARENT, "", params), default_timeout()
    )
    info = SubagentInfo(id="h1", task="t", parent_session_key=_PARENT, backend=_OFF, cwd="")
    info.execution_context = execution

    stored = guards.guard_hold_in(guards.admission_holds(mgr, info, False, held, "", cfg))
    inline = guards.guard_hold_in(guards.admission_holds(mgr, info, False, None, "", cfg))

    assert stored is not None and stored.other == guards._label(ACP_BACKEND_KAS)
    assert inline is not None and inline.other is None
    assert str(inline) == (
        f"{guards.guard_sentence(inline.consent[0], (GUARD_HOOK,), _OFF)} "
        f"{guards._approving((GUARD_HOOK,))}"
    )
    assert named == [_OFF]


@pytest.mark.asyncio
@pytest.mark.usefixtures("said_file", "origin_on_off")
@pytest.mark.parametrize("case", ["named", "none installed", "bot's own harness"])
async def test_the_notice_row_links_to_the_place_exactly_when_it_names_settings(
    dash, monkeypatch, case  # noqa: F811
):
    from kiro_crew import crewmate_harness
    from kiro_crew.dashboard import state as dashboard_state

    _installed(monkeypatch, [_OFF] if case == "none installed" else [ACP_BACKEND_KAS, _OFF])
    if case == "bot's own harness":
        monkeypatch.setattr(crewmate_harness, "crewmate_backend_pin", lambda *_a: object())
    rows: list[tuple[str, dict]] = []

    def append(_state, _slot, _role, content, _cls="", *, meta=None, **_kw):  # type: ignore[no-untyped-def]
        rows.append((content, dict(meta or {})))

    monkeypatch.setattr(dashboard_state, "append_and_surface", append)
    lost = (GUARD_HOOK,)

    await guards.say_once(_HOOKED, _OFF, lost, _PARENT)

    other = "" if case == "none installed" else guards._label(ACP_BACKEND_KAS)
    place = guards.PLACE_BOT if case == "bot's own harness" else guards.PLACE_SETTINGS
    [(content, meta)] = rows
    assert content == guards.guard_notice(_HOOKED, lost, _OFF, other, place)
    if case == "named":
        assert meta["kind"] == guards.NOTICE_KIND
        assert meta["place"] == guards.NOTICE_PLACE_SETTINGS
        assert meta["copy"] == guards.guard_notice(_HOOKED, lost, _OFF, other, place="")
        assert content.startswith(meta["copy"]) and content != meta["copy"]
    else:
        assert meta.get("kind") != guards.NOTICE_KIND and "copy" not in meta


@pytest.mark.asyncio
@pytest.mark.usefixtures("said_file", "origin_on_off")
async def test_a_line_with_no_link_names_the_place_in_words(monkeypatch):
    _installed(monkeypatch, [ACP_BACKEND_KAS, _OFF])
    notes: list[str] = []
    lost = (GUARD_HOOK,)

    await guards.say_once(_HOOKED, _OFF, lost, "cron:job-1", on_notice=notes.append)

    assert notes == [guards.guard_notice(_HOOKED, lost, _OFF, guards._label(ACP_BACKEND_KAS))]
    assert guards.PLACE_SETTINGS in notes[0]
