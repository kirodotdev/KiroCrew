"""An agent spec's own PreToolUse hooks on a native Slack turn's permission requests.

On a backend that never receives the spec's ``hooks`` (KAS here), Crew fires them
itself, and the projection turns every call such a hook covers into a permission
request so the hook can run first. A native Slack turn answers that request in
``_answer_permission_request``: the spec's guard must refuse it before the security
gate's auto-approve, the approval mode, Trust, YOLO or the approval card.

These drive the real ladder with the spec on disk and the real hook store, on a
provider double. The hook process (``run_script_hook``), the hooks' governance
check and the user's own hook files are stubbed out.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_handler_helpers import FakeProvider, FakeSessionManager

import kiro_crew.config.paths as paths_mod
import kiro_crew.hooks as hooks_mod
from conftest import MockSlackClient
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.hooks import TOOL_AUTO_APPROVE, TOOL_DENY, ScriptHookResult, ToolHookResult
from kiro_crew.providers.base import (
    EVENT_AGENT_SWITCHED,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    LLMEvent,
)
from kiro_crew.slack import handler
from kiro_crew.tool_permission import SPEC_HOOKS_UNREADABLE

_AGENT = "kas-slack-agent"


@pytest.fixture(autouse=True)
def _fresh_cache():
    spec_hooks._cache.clear()
    yield
    spec_hooks._cache.clear()


@pytest.fixture
def runs(monkeypatch) -> list[str]:
    """The command of every spec hook run; ``guard`` exits 2."""
    seen: list[str] = []
    monkeypatch.setattr(hooks_mod, "_script_hooks_capability_denied", lambda sk="": None)

    async def run(hook, context="", hook_event=None, **_kwargs):
        seen.append(hook.command)
        code = 2 if hook.command == "guard" else 0
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            exit_code=code,
            stderr="denied by the guard" if code == 2 else "",
        )

    monkeypatch.setattr(hooks_mod, "run_script_hook", run)
    monkeypatch.setattr(spec_hooks, "_user_hooks_dir", lambda: None)
    return seen


@pytest.fixture
def sel_rows(monkeypatch) -> MagicMock:
    sel_mock = MagicMock()
    monkeypatch.setattr(handler, "sel", lambda: sel_mock)

    async def no_card(*_a: Any, **_k: Any) -> str:
        raise AssertionError("the approval card must not open")

    monkeypatch.setattr(handler, "_request_approval", no_card)
    monkeypatch.setattr(handler, "is_yolo_mode", lambda: False)
    return sel_mock


def _write_spec(
    command: str, *, raw: str | None = None, matcher: str = "execute_bash", name: str = _AGENT
) -> None:
    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    hook = {"matcher": matcher, "command": command} if matcher else {"command": command}
    spec = {"name": name, "prompt": "p", "tools": ["*"], "hooks": {"preToolUse": [hook]}}
    (agents / f"{name}.json").write_text(raw or json.dumps(spec), encoding="utf-8")


def _client(tmp_path, backend: str, started: str = _AGENT) -> SimpleNamespace:
    return SimpleNamespace(
        capabilities=capabilities_for(backend),
        cwd=str(tmp_path),
        # Only a KAS session records the agent it runs.
        kas_projected_agent=_AGENT if backend == ACP_BACKEND_KAS else "",
        _agent=started,
        approve_tool=AsyncMock(),
        reject_tool=AsyncMock(),
    )


async def _answer(
    tmp_path,
    backend: str = ACP_BACKEND_KAS,
    *,
    agent: str = _AGENT,
    context_builder: Any = None,
    started: str = _AGENT,
) -> SimpleNamespace:
    """One permission request on an auto-approving native turn running *agent*'s spec."""
    client = _client(tmp_path, backend, started)
    turn = SimpleNamespace(
        slack=MagicMock(),
        channel="D1",
        reply_ts="1700.1",
        approval_mode=handler.APPROVAL_AUTO,
        context_builder=context_builder,
        session_key="slack:spec-hooks",
        _agent=f"{agent}-record",
        spec_agent=agent,
        answer=SimpleNamespace(accumulated=""),
        task=MagicMock(),
    )
    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Say hi",
        tool_kind="execute",
        tool_input=json.dumps({"command": "echo hi"}),
        request_id="r1",
        tool_call_id="t1",
        is_shell=True,
        harness_tool_id="run_command",
    )
    assert await handler._answer_permission_request(turn, client, event) is False
    return client


def _errors(sel_rows: MagicMock) -> list[Any]:
    return [kw.get("error") for _, kw in sel_rows.log_tool_invocation.call_args_list]


@pytest.mark.asyncio
async def test_a_spec_pre_tool_use_deny_refuses_before_auto_approval(tmp_path, runs, sel_rows):
    """The repro: an auto-approving Slack turn must not run a call the spec's guard refuses."""
    _write_spec("guard")
    client = await _answer(tmp_path)
    assert runs == ["guard"]
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()
    assert _errors(sel_rows) == ["spec_hook"]


@pytest.mark.asyncio
async def test_a_call_the_spec_allows_still_reaches_auto_approval(tmp_path, runs, sel_rows):
    _write_spec("allow")
    client = await _answer(tmp_path)
    assert runs == ["allow"]
    client.approve_tool.assert_awaited_once_with("r1")
    client.reject_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_security_gates_auto_approve_does_not_outrank_the_spec(
    tmp_path, runs, sel_rows, monkeypatch
):
    async def grants(*_a: Any, **_k: Any) -> ToolHookResult:
        return ToolHookResult(action=TOOL_AUTO_APPROVE)

    monkeypatch.setattr(handler, "run_in_tool_gate_pool", grants)
    _write_spec("guard")
    client = await _answer(tmp_path, context_builder=SimpleNamespace(hooks=MagicMock()))
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_security_gate_deny_refuses_before_the_spec_hook_runs(
    tmp_path, runs, sel_rows, monkeypatch
):
    async def denies(*_a: Any, **_k: Any) -> ToolHookResult:
        verdict = ToolHookResult(action=TOOL_DENY, reason="blocked by policy")
        verdict.tier = "deny-rules"
        return verdict

    monkeypatch.setattr(handler, "run_in_tool_gate_pool", denies)
    _write_spec("guard")
    client = await _answer(tmp_path, context_builder=SimpleNamespace(hooks=MagicMock()))
    assert runs == []
    client.reject_tool.assert_awaited_once_with("r1")
    assert _errors(sel_rows) == ["hook_deny"]
    (call,) = sel_rows.log_tool_invocation.call_args_list
    assert call.kwargs["metadata"] == {"rule_id": "deny-rules"}


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_CLAUDE])
async def test_a_backend_crew_does_not_gate_reads_no_spec(
    tmp_path, runs, sel_rows, monkeypatch, backend
):
    """kiro-cli runs the spec itself and claude's spec gates nothing: neither is read."""
    read = AsyncMock()
    monkeypatch.setattr(handler, "spec_turn", read)
    _write_spec("guard")
    client = await _answer(tmp_path, backend)
    read.assert_not_awaited()
    assert runs == []
    client.approve_tool.assert_awaited_once_with("r1")


@pytest.mark.asyncio
async def test_an_unreadable_spec_refuses_every_request(tmp_path, runs, sel_rows, monkeypatch):
    steered: list[tuple[str, str]] = []

    async def steer(_provider, _event, reason, *, cause, audited, reason_sent=False):
        steered.append((reason, cause))

    monkeypatch.setattr(handler, "_steer_host_deny", steer)
    _write_spec("guard", raw="{not json")
    client = await _answer(tmp_path)
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()
    assert steered == [(SPEC_HOOKS_UNREADABLE, handler.DENY_CAUSE_POLICY)]
    assert _errors(sel_rows) == ["spec_hook"]


@pytest.mark.asyncio
async def test_a_goose_turn_is_gated_by_its_template_agent_not_its_record_name(
    tmp_path, runs, sel_rows
):
    """A turn's ``_agent`` may be a Crew record's name, which has no spec; a session
    that records no started agent is gated by the turn's template."""
    _write_spec("guard", matcher="")
    client = await _answer(tmp_path, ACP_BACKEND_GOOSE, started="")
    assert runs == ["guard"]
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "backend,started",
    [
        (ACP_BACKEND_GOOSE, _AGENT),
        (ACP_BACKEND_OPENCODE, _AGENT),
        (ACP_BACKEND_STRANDS, _AGENT),
        # A KAS mode switch the session recorded still wins over the started agent.
        (ACP_BACKEND_KAS, "started-before-switch"),
    ],
)
async def test_a_turn_is_gated_by_the_agent_its_session_runs_after_a_default_switch(
    tmp_path, runs, sel_rows, backend, started
):
    """``/agent`` changes the default without a reset: the thread's session keeps its agent."""
    _write_spec("guard", matcher="")
    _write_spec("allow", matcher="", name="new-default")
    client = await _answer(tmp_path, backend, agent="new-default", started=started)
    assert runs == ["guard"]
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_session_started_under_a_crew_bot_name_is_gated_by_its_template(
    tmp_path, runs, sel_rows, monkeypatch
):
    """A linked chat's session may start under a Crew Bot's own name, which has no spec."""
    cfg = KiroCrewConfig.load()
    cfg.agents["crew-bot"] = KiroCrewAgentConfig(kiro_agent=_AGENT)
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    _write_spec("guard", matcher="")
    client = await _answer(tmp_path, ACP_BACKEND_GOOSE, started="crew-bot")
    assert runs == ["guard"]
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_started_name_with_its_own_spec_is_gated_by_it_though_a_bot_shares_it(
    tmp_path, runs, sel_rows, monkeypatch
):
    """A session started under a template keeps it when a Crew Bot has the same key."""
    cfg = KiroCrewConfig.load()
    cfg.agents[_AGENT] = KiroCrewAgentConfig(kiro_agent="unguarded")
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    _write_spec("guard", matcher="")
    _write_spec("allow", matcher="", name="unguarded")
    client = await _answer(tmp_path, ACP_BACKEND_GOOSE)
    assert runs == ["guard"]
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unreadable_started_spec_refuses_though_a_bot_shares_its_name(
    tmp_path, runs, sel_rows, monkeypatch
):
    """A started name's own spec that cannot be read still refuses, whatever Bot shares it."""
    cfg = KiroCrewConfig.load()
    cfg.agents[_AGENT] = KiroCrewAgentConfig(kiro_agent="unguarded")
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    _write_spec("guard", raw="{not json")
    _write_spec("allow", matcher="", name="unguarded")
    client = await _answer(tmp_path, ACP_BACKEND_GOOSE)
    assert runs == []
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()


# ── the spec's other events on a whole native turn ────────────────────────────


def _write_observer_spec() -> None:
    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    hooks = {
        "agentSpawn": [{"command": "spawn"}],
        "userPromptSubmit": [{"command": "prompt"}],
        "postToolUse": [{"matcher": "execute_bash", "command": "post"}],
        "stop": [{"command": "stop"}],
    }
    spec = {"name": _AGENT, "prompt": "p", "tools": ["*"], "hooks": hooks}
    (agents / f"{_AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")


class _KasProvider(FakeProvider):
    """A session running the spec's agent that runs one shell call and replies, on
    KAS unless *backend* names another."""

    capabilities = capabilities_for(ACP_BACKEND_KAS)
    session_id = "acp-1"
    kas_projected_agent = _AGENT
    _agent = _AGENT

    def __init__(self, cwd: str, backend: str = ACP_BACKEND_KAS) -> None:
        super().__init__(
            [
                LLMEvent(
                    kind=EVENT_TOOL_CALL,
                    tool_call_id="t1",
                    title="Running: echo hi",
                    tool_kind="execute",
                    is_shell=True,
                    harness_tool_id="run_command",
                ),
                LLMEvent(
                    kind=EVENT_TOOL_RESULT,
                    tool_call_id="t1",
                    tool_status="completed",
                    tool_output="hi",
                ),
                LLMEvent(kind=EVENT_TEXT_CHUNK, text="Ran it."),
            ]
        )
        self.cwd = cwd
        self.prompts: list[str] = []
        if backend != ACP_BACKEND_KAS:
            self.capabilities = capabilities_for(backend)
            # Only a KAS session records the agent it runs.
            self.kas_projected_agent = ""

    async def stream(self, message, timeout=120.0):
        self.prompts.append(str(message))
        async for event in super().stream(message, timeout):
            yield event


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE])
def test_a_native_turn_fires_the_specs_other_four_events(tmp_path, runs, monkeypatch, backend):
    """The repro: a review-mode channel's turn ran only the spec's preToolUse hooks.
    claude is handed no spec either, so Crew fires the same four events there."""
    monkeypatch.setattr(handler, "is_allowed_user", lambda user: user == "U_OWNER")
    _write_observer_spec()
    provider = _KasProvider(str(tmp_path), backend)
    sessions = FakeSessionManager(provider)

    async def turn(text: str, ts: str) -> None:
        await handler.handle_message(MockSlackClient(), sessions, "C1", text, None, ts, "U_OWNER")

    asyncio.run(turn("run echo hi", "m1"))
    assert runs == ["spawn", "prompt", "post", "stop"]
    assert "run echo hi" in provider.prompts[0]

    # A later message on the same session starts none: no agentSpawn.
    runs.clear()
    asyncio.run(turn("again", "m2"))
    assert runs == ["prompt", "post", "stop"]


def _write_switched_to_spec(name: str) -> None:
    """The agent a mid-turn switch moves the session to: its own postToolUse and stop."""
    hooks = {
        "postToolUse": [{"matcher": "execute_bash", "command": "post-switched"}],
        "stop": [{"command": "stop-switched"}],
    }
    spec = {"name": name, "prompt": "p", "tools": ["*"], "hooks": hooks}
    (paths_mod.kiro_agents_dir() / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


def test_a_mid_turn_agent_switch_fires_the_new_agents_hooks(tmp_path, runs, monkeypatch):
    """A KAS mode switch between a call and its result moves the rest of the turn to
    the new agent's hooks, and the call that started before it still fires
    postToolUse. Fails with the old agent's ``post`` and ``stop`` running instead."""
    monkeypatch.setattr(handler, "is_allowed_user", lambda user: user == "U_OWNER")
    _write_observer_spec()
    _write_switched_to_spec("switched-agent")

    class _Switching(_KasProvider):
        def __init__(self, cwd: str) -> None:
            super().__init__(cwd)
            self._events.insert(1, LLMEvent(kind=EVENT_AGENT_SWITCHED, text="switched-agent"))

        async def stream(self, message, timeout=120.0):
            async for event in super().stream(message, timeout):
                if event.kind == EVENT_AGENT_SWITCHED:
                    # The session handle records the switch before it reports it.
                    self.kas_projected_agent = "switched-agent"
                yield event

    asyncio.run(
        handler.handle_message(
            MockSlackClient(),
            FakeSessionManager(_Switching(str(tmp_path))),
            "C1",
            "run echo hi",
            None,
            "m1",
            "U_OWNER",
        )
    )
    assert runs == ["spawn", "prompt", "post-switched", "stop-switched"]


def test_a_stop_during_the_specs_prompt_hooks_never_opens_the_stream(tmp_path, runs, monkeypatch):
    """A channel turn runs no Hooks-page hook, so the spec's prompt hooks are the only
    await before the stream: a Stop pressed while they run still drops the message."""
    monkeypatch.setattr(handler, "is_allowed_user", lambda user: user == "U_OWNER")
    _write_observer_spec()
    provider = _KasProvider(str(tmp_path))

    class _Sessions(FakeSessionManager):
        stops = 0
        rearmed: list[str] = []

        def stop_generation(self, key):
            return self.stops

        def rearm_first_turn(self, key, provider, *, resumed):
            self.rearmed.append(key)

    sessions = _Sessions(provider)
    sessions.rearmed = []
    hook_run = hooks_mod.run_script_hook

    async def run(hook, context="", hook_event=None, **kwargs):
        if hook.command == "prompt":
            sessions.stops += 1  # the person presses Stop while the hook runs
        return await hook_run(hook, context, hook_event, **kwargs)

    monkeypatch.setattr(hooks_mod, "run_script_hook", run)
    asyncio.run(
        handler.handle_message(
            MockSlackClient(), sessions, "C1", "run echo hi", None, "m1", "U_OWNER"
        )
    )
    assert runs == ["spawn", "prompt"]
    assert provider.prompts == []
    # The new session's first turn never reached the model, so it is handed back.
    assert len(sessions.rearmed) == 1


def test_a_stop_that_cancels_the_task_during_the_prompt_hooks_hands_the_claim_back(
    tmp_path, runs, monkeypatch
):
    """``!stop`` cancels the handler task while the spec's prompt hook runs: the
    prompt never went out, so the new session's first turn is handed back and the
    next message fires agentSpawn. Fails without the CancelledError hand-back."""
    monkeypatch.setattr(handler, "is_allowed_user", lambda user: user == "U_OWNER")
    _write_observer_spec()
    provider = _KasProvider(str(tmp_path))

    class _Sessions(FakeSessionManager):
        rearmed: list[str] = []

        def rearm_first_turn(self, key, provider, *, resumed):
            self.rearmed.append(key)

    sessions = _Sessions(provider)
    sessions.rearmed = []
    hook_run = hooks_mod.run_script_hook

    async def run(hook, context="", hook_event=None, **kwargs):
        result = await hook_run(hook, context, hook_event, **kwargs)
        if hook.command == "prompt":
            asyncio.current_task().cancel()  # the person sends !stop while it runs
            await asyncio.sleep(0)
        return result

    monkeypatch.setattr(hooks_mod, "run_script_hook", run)

    async def turn() -> None:
        await handler.handle_message(
            MockSlackClient(), sessions, "C1", "run echo hi", None, "m1", "U_OWNER"
        )

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(turn())
    assert runs == ["spawn", "prompt"]
    assert provider.prompts == []
    assert len(sessions.rearmed) == 1


def test_an_owner_dm_with_context_building_hands_the_spec_hook_the_senders_text(
    tmp_path, runs, monkeypatch
):
    """The owner's 1:1 DM runs the Hooks page's hooks, which get the sender's text; the
    spec's ``userPromptSubmit`` gets the same text, not the context-built prompt."""
    monkeypatch.setattr(handler, "is_allowed_user", lambda user: user == "U_OWNER")
    _write_observer_spec()
    provider = _KasProvider(str(tmp_path))
    sessions = FakeSessionManager(provider)
    prompts: list[str] = []
    hook_run = hooks_mod.run_script_hook

    async def run(hook, context="", hook_event=None, **kwargs):
        if hook.command == "prompt":
            prompts.append(context)
        return await hook_run(hook, context, hook_event, **kwargs)

    monkeypatch.setattr(hooks_mod, "run_script_hook", run)
    context_builder = MagicMock()
    context_builder.build_message = MagicMock(
        side_effect=lambda text, *_a, **_k: ("[built context]\n\n" + text, MagicMock())
    )
    context_builder.conversation_log = None
    asyncio.run(
        handler.handle_message(
            MockSlackClient(),
            sessions,
            "D1",
            "deploy staging",
            None,
            "m1",
            "U_OWNER",
            context_builder=context_builder,
        )
    )
    assert runs == ["spawn", "prompt", "post", "stop"]
    assert prompts == ["deploy staging"]
    # The backend still gets the built prompt.
    assert "[built context]" in provider.prompts[0]


def test_a_script_that_is_a_saved_hook_and_a_spec_hook_runs_once_on_the_owners_dm(
    tmp_path, runs, monkeypatch
):
    """One userPromptSubmit fire runs the Hooks page's hooks and the spec's, so the same
    command registered both ways runs, and is injected, once."""
    import kiro_crew.messaging.script_hooks as messaging_hooks
    from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT, ScriptHook, ScriptHookStore

    monkeypatch.setattr(handler, "is_allowed_user", lambda user: user == "U_OWNER")
    _write_observer_spec()
    saved = ScriptHookStore(load=False)
    saved._path = tmp_path / "hooks.json"
    saved._hooks = {
        "p": ScriptHook(id="p", name="p", event=HOOK_EVENT_USER_PROMPT_SUBMIT, command="prompt")
    }
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: saved)
    monkeypatch.setattr(messaging_hooks, "get_global_hook_store", lambda: saved)
    hook_run = hooks_mod.run_script_hook

    async def run(hook, context="", hook_event=None, **kwargs):
        result = await hook_run(hook, context, hook_event, **kwargs)
        if hook.command == "prompt":
            # Ran to an exit with output, as a real run records it.
            result.command, result.stdout = hook.command, "PROMPT-HOOK-OUTPUT"
        return result

    monkeypatch.setattr(hooks_mod, "run_script_hook", run)
    provider = _KasProvider(str(tmp_path))
    asyncio.run(
        handler.handle_message(
            MockSlackClient(),
            FakeSessionManager(provider),
            "D1",
            "run echo hi",
            None,
            "m1",
            "U_OWNER",
        )
    )
    assert runs.count("prompt") == 1
    assert provider.prompts[0].count("PROMPT-HOOK-OUTPUT") == 1


def test_a_lost_session_replay_does_not_fire_user_prompt_submit_again(tmp_path, runs, monkeypatch):
    """A backend that lost the session replays the message once on a re-loaded one:
    the replay carries the first attempt's spec turn, so userPromptSubmit fires once."""
    from kiro_crew.acp.client import AcpError

    monkeypatch.setattr(handler, "is_allowed_user", lambda user: user == "U_OWNER")
    _write_observer_spec()

    class _LosesFirst(_KasProvider):
        async def stream(self, message, timeout=120.0):
            self.prompts.append(str(message))
            if len(self.prompts) == 1:
                raise AcpError("Session not found: 3f2a-backend-sid")
            async for event in FakeProvider.stream(self, message, timeout):
                yield event

    provider = _LosesFirst(str(tmp_path))
    asyncio.run(
        handler.handle_message(
            MockSlackClient(),
            FakeSessionManager(provider),
            "C1",
            "run echo hi",
            None,
            "m1",
            "U_OWNER",
        )
    )
    assert len(provider.prompts) == 2
    assert runs.count("prompt") == 1
    assert runs[-2:] == ["post", "stop"]
    assert "run echo hi" in provider.prompts[1]


def test_a_transient_compaction_replay_does_not_fire_user_prompt_submit_again(
    tmp_path, runs, monkeypatch
):
    """A turn abandoned on a transient compaction failure is replayed on a reset
    session: the replay carries the first attempt's spec turn, so userPromptSubmit
    fires once."""
    from kiro_crew.acp.types import STOP_REASON_COMPACTION_FAILED

    monkeypatch.setattr(handler, "is_allowed_user", lambda user: user == "U_OWNER")
    _write_observer_spec()

    class _CompactionFailsFirst(_KasProvider):
        last_compaction_transient = True

        async def stream(self, message, timeout=120.0):
            self.prompts.append(str(message))
            if len(self.prompts) == 1:
                yield LLMEvent(kind="complete", stop_reason=STOP_REASON_COMPACTION_FAILED)
                return
            async for event in FakeProvider.stream(self, message, timeout):
                yield event

    provider = _CompactionFailsFirst(str(tmp_path))
    sessions = FakeSessionManager(provider)
    asyncio.run(
        handler.handle_message(
            MockSlackClient(), sessions, "C1", "run echo hi", None, "m1", "U_OWNER"
        )
    )
    assert len(provider.prompts) == 2
    assert any(r.startswith("reset:") for r in sessions.removed)
    assert runs.count("prompt") == 1
    # The abandoned first attempt did not land, so only the replay fires stop.
    assert runs.count("stop") == 1
    assert runs[-2:] == ["post", "stop"]
    assert "run echo hi" in provider.prompts[1]


def test_a_channel_turn_runs_no_hooks_page_hook_on_the_other_four_events(
    tmp_path, runs, monkeypatch
):
    """A channel turn fires only the spec's hooks: a Hooks page hook saved on the same
    four events stays out of it."""
    from kiro_crew.hooks import (
        HOOK_EVENT_AGENT_SPAWN,
        HOOK_EVENT_POST_TOOL_USE,
        HOOK_EVENT_STOP,
        HOOK_EVENT_USER_PROMPT_SUBMIT,
        ScriptHookStore,
    )

    monkeypatch.setattr(handler, "is_allowed_user", lambda user: user == "U_OWNER")
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    store = ScriptHookStore(hooks_dir)
    for event in (
        HOOK_EVENT_AGENT_SPAWN,
        HOOK_EVENT_USER_PROMPT_SUBMIT,
        HOOK_EVENT_POST_TOOL_USE,
        HOOK_EVENT_STOP,
    ):
        store.create({"name": f"page-{event}", "event": event, "command": f"page-{event}"})
    monkeypatch.setattr(hooks_mod, "_global_script_hook_store", store)
    _write_observer_spec()
    provider = _KasProvider(str(tmp_path))
    sessions = FakeSessionManager(provider)
    asyncio.run(
        handler.handle_message(
            MockSlackClient(), sessions, "C1", "run echo hi", None, "m1", "U_OWNER"
        )
    )
    assert runs == ["spawn", "prompt", "post", "stop"]
