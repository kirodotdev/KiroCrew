"""The start pass passes the conductor's tool gate only where the real decider would.

``work_dispatch_batch._tool_gate_refusal`` stands in for the conductor's own
``work_dispatch`` call with ``retry_unbound``. Each case builds one approval state and
sends the same event through main's real decider (``_decide_permission_request`` on a
turn fixture) and through the pass, and asserts the pass starts nothing the decider
would not approve with no card.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import mate_held_rules, person_ask
from kiro_crew.acp.types import AcpEvent
from kiro_crew.dashboard import chat_runner  # noqa: F401 - composes tool_approval's names
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.chat_turn import tool_approval
from kiro_crew.hooks import (
    HOOK_EVENT_POST_TOOL_USE,
    TOOL_DENY,
    HookManager,
    HooksConfig,
    ToolHookResult,
)
from kiro_crew.platform import governance_profiles
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SK = "dashboard:chat-1-lead"
#: A KAS-style ``_meta.kiro.toolId``: any non-empty id gives a spec hook's matcher
#: kiro-cli's kind names (``@mcp``, ``@<server>``) on the real ``_fire``.
TOOL_ID = "kirocrew-dashboard___work_dispatch"


@pytest.fixture(autouse=True)
def _no_spec_hooks(_floor_monkeypatch):
    """A KAS session whose user-level spec has no hooks, no user hook files, and a
    turn that runs the slot's own agent."""
    from kiro_crew import session_agent_selection
    from kiro_crew.agent_sdk import agent_specs, spec_hooks
    from kiro_crew.dashboard import chat_handlers

    def runs(resolver, cfg, sk, agent, *project, agent_kind=""):
        return SimpleNamespace(kiro_agent=agent)

    _floor_monkeypatch.setattr(session_agent_selection, "resolve_session_agent_bindings", runs)

    _floor_monkeypatch.setattr(spec_hooks, "crew_fired_spec_hooks", lambda *a, **k: ([], [], 0))
    _floor_monkeypatch.setattr(spec_hooks, "user_hook_files", lambda: [])
    _floor_monkeypatch.setattr(
        chat_handlers, "configured_backend_for_session", lambda sk, cfg: "kas"
    )
    _floor_monkeypatch.setattr(agent_specs, "agent_spec_absent", lambda agents_dir, agent: False)


def _state(
    store_dir, *, yolo: bool = False, reaches: bool = True, hooks=None, store: object = ...
) -> SimpleNamespace:
    from kiro_crew.hook_runtime.script_hooks import ScriptHookStore

    builder = SimpleNamespace(hooks=hooks or HookManager(HooksConfig()))
    return SimpleNamespace(
        context_builder=builder,
        is_yolo_active=lambda: yolo,
        yolo_reaches=lambda slot, channel_origin=False: reaches,
        broadcast_ws=lambda *a, **k: None,
        _hook_store=ScriptHookStore(store_dir, load=False) if store is ... else store,
    )


def _slot(*, trusted: bool = False, app: str = "") -> MagicMock:
    slot = MagicMock(key="chat-1-lead", agent="kirocrew-conductor", _app=app, _trust=trusted)
    slot.project, slot.agent_kind = "", ""
    slot._trust_reads = False
    slot._trust_scope = ""
    slot.linked_session_key = ""
    # The conductor's chat is a person's, not an app's unattended slot.
    slot.unattended = False
    return slot


def _decider_approves(state, slot, *, spec_unreadable: bool = False, spec=()) -> bool:
    """Main's decider on the conductor's own call: approved with no card."""
    client = MagicMock()
    client.approve_tool = AsyncMock(return_value=True)
    client.reject_tool = AsyncMock(return_value=True)
    turn = MagicMock(client=client, slot=slot, state=state, session_key=SK)
    turn._native_tracker, turn._native_child_tc = {}, set()
    turn._refusal_notices, turn._refusal_reasons = [], []
    turn._wt_pending_coding, turn.assistant_text = set(), ""
    turn._card_origin = False
    turn._directive_self_wake = None
    turn._directive_channel_origin = False
    # The turn's spec hooks as admission reads them (none, or unreadable), so the
    # decider's real ``_fire`` runs on this state's store.
    turn._spec_hooks, turn._spec_hooks_cwd = list(spec), None
    turn._spec_hooks_unreadable = spec_unreadable
    turn._pre_tool_hooks_fired = False
    client.session_id = ""
    # The same fields as the pass's event, as the ACP type main's decider receives.
    event = AcpEvent(**vars(batch._dispatch_event()), harness_tool_id=TOOL_ID)
    names = {
        "sel": MagicMock(),
        "_broadcast_auto_tool": lambda *a: "work_dispatch",
    }
    decide = tool_approval._decide_permission_request
    with patch.dict(decide.__globals__, names):
        asyncio.run(decide(turn, event))
    return client.approve_tool.await_count == 1


def _pass_passes(state, slot) -> bool:
    return asyncio.run(batch._tool_gate_refusal(state, slot, SK)) == ""


def _deny_hooks() -> SimpleNamespace:
    return SimpleNamespace(
        on_tool_call=lambda *a, **k: ToolHookResult(action=TOOL_DENY, reason="no"),
        auto_approve_subagent_tools=False,
    )


def _governance_deny(monkeypatch) -> None:
    from kiro_crew.platform.governance import MODE_DENY, Profile, ScopedRuleset

    rules = ScopedRuleset(MODE_DENY, deny=("@kirocrew-dashboard/work_dispatch",), matcher="mcp")
    monkeypatch.setattr(
        governance_profiles,
        "resolve_active_scope",
        lambda *a, **k: Profile(name="p", controls={"mcp": rules}),
    )


def _governance_error(monkeypatch) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("profile store unreadable")

    monkeypatch.setattr(governance_profiles, "resolve_active_scope", boom)


def _held(monkeypatch) -> None:
    monkeypatch.setattr(mate_held_rules, "held_for", lambda event, **k: ["no dispatch"])


def _profile_denying_for(monkeypatch, *, session_key: str = "", app: str = "") -> None:
    """A profile that denies the call only for one session or one app."""
    from kiro_crew.platform.governance import MODE_DENY, Profile, ScopedRuleset

    rules = ScopedRuleset(MODE_DENY, deny=("@kirocrew-dashboard/work_dispatch",), matcher="mcp")

    def chosen(sk="", agent="", app_name="", **k):
        app_given = k.get("app", app_name)
        if (session_key and sk == session_key) or (app and app_given == app):
            return Profile(name="p", controls={"mcp": rules})
        return None

    monkeypatch.setattr(governance_profiles, "resolve_active_scope", chosen)


def _hook(matcher: str = "*", **kw):
    from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook

    fields = {"id": "h1", "event": HOOK_EVENT_PRE_TOOL_USE, "matcher": matcher, "command": "exit 2"}
    return ScriptHook(**{**fields, **kw})


def _blocking_hook(matcher: str, **kw):
    def add(state) -> None:
        hook = _hook(matcher, **kw)
        state._hook_store._hooks[hook.id] = hook

    return add


def _needs_person(monkeypatch) -> None:
    async def term(event, *, soft_confirm: bool = False, allowed=frozenset()) -> str:
        return "aws"

    monkeypatch.setattr(person_ask, "needs_person", term)


def _soft_confirm_holds(monkeypatch) -> None:
    """A person-only term only a caller that asks ``soft_confirm`` hears."""
    from kiro_crew.security import soft_confirm

    async def held(event, allowed=frozenset()) -> str:
        return soft_confirm.TERM

    monkeypatch.setattr(soft_confirm, "held", held)


CASES = {
    # case: (state kwargs, slot kwargs, setup, decider approves, pass passes)
    "default slot": ({}, {}, None, False, False),
    "trusted slot": ({}, {"trusted": True}, None, True, True),
    "yolo that reaches the slot": ({"yolo": True}, {}, None, True, True),
    "yolo that does not reach it": ({"yolo": True, "reaches": False}, {}, None, False, False),
    "hook deny": ({"hooks": "deny"}, {"trusted": True}, None, False, False),
    "governance deny": ({}, {"trusted": True}, _governance_deny, False, False),
    # The decider's person turn reads an evaluation error as no opinion and Trust then
    # approves; the pass asks as an unattended turn, which refuses: stricter, never looser.
    "governance error": ({}, {"trusted": True}, _governance_error, True, False),
    "a held rule": ({}, {"trusted": True}, _held, False, False),
    "needs a person": ({}, {"trusted": True}, _needs_person, False, False),
    # The person's turn asks the irreversible-command source too; so must the pass.
    "a soft-confirm hold": ({}, {"trusted": True}, _soft_confirm_holds, False, False),
    # Main's own PreToolUse step, run for real by the decider; the pass never runs one.
    "a hook that matches every tool": ({}, {"trusted": True}, "hook:*", False, False),
    "a hook that names the call": (
        {"yolo": True},
        {},
        "hook:@kirocrew-dashboard/work_dispatch",
        False,
        False,
    ),
    # The pass keeps no matcher: any enabled PreToolUse hook refuses, so where the
    # decider's matcher misses (another tool) the pass is stricter.
    "a hook for another tool": ({}, {"trusted": True}, "hook:fs_write", True, False),
    "a hook with an empty matcher": ({}, {"trusted": True}, "hook:", False, False),
    "a disabled hook": ({}, {"trusted": True}, ("store", {"enabled": False}), True, True),
    "a PostToolUse hook": (
        {},
        {"trusted": True},
        ("store", {"event": HOOK_EVENT_POST_TOOL_USE}),
        True,
        True,
    ),
    "a spec hook that matches": ({}, {"trusted": True}, ("spec", {}), False, False),
    # kiro-cli's kind names, which the decider's ``_fire`` gives a spec hook once the
    # request carries a toolId.
    "a spec hook on @mcp": ({}, {"trusted": True}, ("spec", {"matcher": "@mcp"}), False, False),
    "a spec hook on the server": (
        {},
        {"trusted": True},
        ("spec", {"matcher": "@kirocrew-dashboard"}),
        False,
        False,
    ),
    "a spec hook on the exact tool": (
        {},
        {"trusted": True},
        ("spec", {"matcher": "@kirocrew-dashboard/work_dispatch"}),
        False,
        False,
    ),
    "a spec hook for another tool": (
        {},
        {"trusted": True},
        ("spec", {"matcher": "fs_write"}),
        True,
        False,
    ),
    "a disabled spec hook": ({}, {"trusted": True}, ("spec", {"enabled": False}), True, True),
    "a PostToolUse spec hook": (
        {},
        {"trusted": True},
        ("spec", {"event": HOOK_EVENT_POST_TOOL_USE}),
        True,
        True,
    ),
    "a user hook file that matches": ({}, {"trusted": True}, ("user", {}), False, False),
    "a user hook file on @mcp": (
        {},
        {"trusted": True},
        ("user", {"matcher": "@mcp"}),
        False,
        False,
    ),
    # A crewmate's worker: its merged session spec, read by the session's key.
    "a crewmate's session spec hook": ({}, {"trusted": True}, ("session", {}), False, False),
    # The turn resolves the slot to another agent, whose spec the pass did not read.
    "a turn that runs another agent": ({}, {"trusted": True}, ("agent", {}), True, False),
    # Sources the decider reads through the session (``_prepare_spec_hooks``): a
    # project spec on a backend that reads one, and a KAS session folder's hooks for
    # an agent with no user-level spec. The pass cannot read them and refuses.
    "a project spec's hook": ({}, {"trusted": True}, ("project", {}), False, False),
    "a session folder's hook": ({}, {"trusted": True}, ("folder", {}), False, False),
    "no hook store": ({"store": None}, {"trusted": True}, None, False, False),
    "spec hooks unreadable": ({}, {"trusted": True}, "spec-unreadable", False, False),
    "a profile chosen by the session": (
        {},
        {"trusted": True},
        lambda mp: _profile_denying_for(mp, session_key=SK),
        False,
        False,
    ),
    "a profile chosen by the app": (
        {},
        {"trusted": True, "app": "bench"},
        lambda mp: _profile_denying_for(mp, app="bench"),
        False,
        False,
    ),
}


@pytest.mark.parametrize("case", list(CASES))
def test_the_pass_passes_only_where_the_real_decider_approves(case, monkeypatch, tmp_path) -> None:
    state_kw, slot_kw, setup, approves, passes = CASES[case]
    if state_kw.get("hooks") == "deny":
        state_kw = {**state_kw, "hooks": _deny_hooks()}
    spec_unreadable = setup == "spec-unreadable"
    if spec_unreadable:
        from kiro_crew.agent_sdk import spec_hooks

        def unreadable(*_a, **_k):
            raise ValueError("spec unreadable")

        monkeypatch.setattr(spec_hooks, "crew_fired_spec_hooks", unreadable)
    elif callable(setup):
        setup(monkeypatch)
    state, slot = _state(tmp_path, **state_kw), _slot(**slot_kw)
    spec = []
    if isinstance(setup, str) and setup.startswith("hook:"):
        _blocking_hook(setup.removeprefix("hook:"))(state)
    elif isinstance(setup, tuple):
        where, kw = setup
        if where == "store":
            _blocking_hook("*", **kw)(state)
        else:
            # The decider's turn carries the spec's hooks and the user's hook files
            # folded in (KAS); the pass reads each from its own source.
            from kiro_crew import session_agent_selection
            from kiro_crew.agent_sdk import agent_specs, spec_hooks
            from kiro_crew.dashboard import chat_handlers

            # No ``spec_origin``: with no OS sandbox here the hook cannot run, and a
            # stored hook's failure blocks where a spec hook's would not.
            spec = [_hook(**kw)]
            if where == "spec":
                monkeypatch.setattr(
                    spec_hooks, "crew_fired_spec_hooks", lambda *a, **k: (spec, [], 0)
                )
            elif where == "session":
                hooks = spec

                def by_session(agent, project_dir=None, *, session_key="", **_k):
                    return (hooks if session_key == SK else [], [], 0)

                monkeypatch.setattr(spec_hooks, "crew_fired_spec_hooks", by_session)
            elif where == "user":
                monkeypatch.setattr(spec_hooks, "user_hook_files", lambda: spec)
            elif where == "agent":
                spec = []

                def other(resolver, cfg, sk, agent, *project, agent_kind=""):
                    return SimpleNamespace(kiro_agent="kirocrew")

                monkeypatch.setattr(
                    session_agent_selection, "resolve_session_agent_bindings", other
                )
            elif where == "project":
                monkeypatch.setattr(
                    chat_handlers, "configured_backend_for_session", lambda *a: "goose"
                )
            else:
                monkeypatch.setattr(agent_specs, "agent_spec_absent", lambda *a: True)
    assert _decider_approves(state, slot, spec_unreadable=spec_unreadable, spec=spec) is approves
    assert _pass_passes(state, slot) is passes
    assert not passes or approves


def test_a_slot_with_no_agent_or_a_raising_decider_passes_nothing(monkeypatch, tmp_path) -> None:
    state = _state(tmp_path, yolo=True)
    assert asyncio.run(batch._tool_gate_refusal(state, _slot(trusted=True), SK)) == ""
    nameless = _slot(trusted=True)
    nameless.agent = ""
    assert asyncio.run(batch._tool_gate_refusal(state, nameless, SK)) == "no agent"

    def broken(*_a, **_k):
        raise RuntimeError("gate down")

    state.context_builder = SimpleNamespace(hooks=SimpleNamespace(on_tool_call=broken))
    assert asyncio.run(batch._tool_gate_refusal(state, _slot(trusted=True), SK)) == "gate error"


#: Each input the turn hands its agent resolve (``turn_admission``), as the pass must.
_RESOLVE_INPUTS = {
    "resolver": lambda c: c["resolver"] is _resolve_agent_bindings(),
    "config": lambda c: type(c["config"]).__name__ == "KiroCrewConfig",
    "session key": lambda c: c["sk"] == SK,
    "agent": lambda c: c["agent"] == "kirocrew-conductor",
    "project": lambda c: c["project"] == ("/work/proj",),
    "agent kind": lambda c: c["agent_kind"] == "member",
}


def _resolve_agent_bindings():
    from kiro_crew.config.loader_agents import resolve_agent_bindings

    return resolve_agent_bindings


@pytest.mark.parametrize("given", list(_RESOLVE_INPUTS))
def test_the_pass_resolves_the_agent_from_the_turns_own_inputs(given, monkeypatch, tmp_path):
    """A member's conductor gets its agent from its session's record, read by the
    session key, project and kind: the stand-in names another agent only when it
    receives that input as the turn passes it, so the pass refuses only then."""
    from kiro_crew import session_agent_selection

    def resolve(resolver, config, sk, agent, *project, agent_kind=""):
        call = dict(resolver=resolver, config=config, sk=sk, agent=agent)
        call.update(project=project, agent_kind=agent_kind)
        right = _RESOLVE_INPUTS[given](call)
        return SimpleNamespace(kiro_agent="kirocrew-member" if right else agent)

    monkeypatch.setattr(session_agent_selection, "resolve_session_agent_bindings", resolve)
    slot = _slot(trusted=True)
    slot.project, slot.agent_kind = "/work/proj", "member"
    assert asyncio.run(batch._tool_gate_refusal(_state(tmp_path), slot, SK)) == "hook"


def test_the_trust_check_the_pass_calls_still_exists() -> None:
    """The pass calls the decider's private Trust check; a rename must go red here."""
    assert callable(tool_approval._slot_is_trusted)


def test_the_restart_check_is_its_own_sel_row_and_no_gate_decision_of_the_conductor(
    monkeypatch, tmp_path
) -> None:
    """The pass asks the gate for a call nobody made: uncounted, and one row of its own."""
    from kiro_crew import hooks, sel

    asked: list[bool] = []
    rows: list[dict] = []
    base = HookManager(HooksConfig())

    def gate(title, **kwargs):
        asked.append(hooks._GATE_UNCOUNTED.get())
        return base.on_tool_call(title, **kwargs)

    log = SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    monkeypatch.setattr(sel, "sel", lambda: log)
    state = _state(tmp_path, hooks=SimpleNamespace(on_tool_call=gate))
    assert asyncio.run(batch._restart_gate_refusal(state, _slot(trusted=True), SK)) == ""
    assert asked == [True], "the gate is consulted uncounted"
    assert [(r["operation"], r["outcome"], r["caller"]) for r in rows] == [
        ("work_dispatch.restart_check", "allowed", SK)
    ]
    assert "agent=kirocrew-conductor" in rows[0]["resources"]

    rows.clear()
    deny = SimpleNamespace(
        on_tool_call=lambda title, **kw: ToolHookResult(
            TOOL_DENY, "Blocked by governance policy: x"
        )
    )
    state = _state(tmp_path, hooks=deny)
    assert asyncio.run(batch._restart_gate_refusal(state, _slot(trusted=True), SK)) == "denied"
    assert rows[0]["outcome"] == "denied"
    assert rows[0]["error"] == "denied: Blocked by governance policy: x", "the gate's own reason"


def test_a_raising_audit_write_never_turns_an_allowed_start_into_none(monkeypatch, tmp_path):
    from kiro_crew import sel

    def boom():
        raise OSError("disk full")

    monkeypatch.setattr(sel, "sel", boom)
    base = HookManager(HooksConfig())
    state = _state(tmp_path, hooks=SimpleNamespace(on_tool_call=base.on_tool_call))
    assert asyncio.run(batch._restart_gate_refusal(state, _slot(trusted=True), SK)) == ""


def _restart_row(monkeypatch, tmp_path, answer, *, trusted: bool) -> tuple[str, dict]:
    """Run the restart check once against a gate that answers *answer*; its verdict and SEL row."""
    from kiro_crew import sel

    rows: list[dict] = []
    monkeypatch.setattr(
        sel, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    state = _state(tmp_path, hooks=SimpleNamespace(on_tool_call=lambda title, **kw: answer))
    why = asyncio.run(batch._restart_gate_refusal(state, _slot(trusted=trusted), SK))
    assert len(rows) == 1
    return why, rows[0]


def test_the_restart_row_carries_the_gates_reason_only_on_a_denial(monkeypatch, tmp_path) -> None:
    """A refusal that is not the gate's own deny names itself alone, whatever the gate said."""
    allowed = ToolHookResult("allow", "allowed by the owner's rule")
    why, row = _restart_row(monkeypatch, tmp_path, allowed, trusted=False)
    assert why == "needs a person"
    assert row["outcome"] == "denied"
    assert row["error"] == "needs a person"


def test_the_restart_row_bounds_the_gates_reason_at_300_characters(monkeypatch, tmp_path) -> None:
    long_reason = "Blocked by governance policy: " + "x" * 400
    why, row = _restart_row(
        monkeypatch, tmp_path, ToolHookResult(TOOL_DENY, long_reason), trusted=True
    )
    assert why == "denied"
    assert row["error"] == f"denied: {long_reason[:300]}"
    assert len(row["error"]) == len("denied: ") + 300


@pytest.mark.asyncio
async def test_the_pass_holds_a_plan_handoff_for_a_person(monkeypatch, tmp_path) -> None:
    """A plan handoff in place of the dispatch event: the real ``person_ask`` holds it
    for a person before the PreToolUse gate is asked."""
    from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST

    plan = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="rq1",
        title="Approve the workflow plan",
        harness_tool_id="update_workflow",
        kas_builtin_ids=True,
    )
    monkeypatch.setattr(batch, "_dispatch_event", lambda: plan)
    gate = MagicMock(side_effect=AssertionError("the PreToolUse gate was asked"))
    state = _state(tmp_path, hooks=SimpleNamespace(on_tool_call=gate))
    answer = await asyncio.wait_for(
        batch._tool_gate_refusal(state, _slot(), SK), timeout=FALLBACK_TIMEOUT_SECS
    )
    assert answer == "needs a person"
    gate.assert_not_called()
