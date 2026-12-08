"""A workflow step's tool gate judges the chat turn's identity, then the step's agent.

The chat turn passes its agent and app to the tool gate and its agent to a moved
Bot's held rules (``dashboard/chat_turn/tool_approval.py``). ``policy.step_gate``
judges a step's call with the owning chat's ``(agent, app)``, read from the reader
its turn gave ``note_chat_session``, then, when the step runs another agent with a
profile bound to it, with that agent and no app: either refusal refuses, either hold
holds, and a chat with no reader is refused. The inputs are the table "The step
gate's inputs" in ``docs/system-specs/modules/kas-workflows.md``.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from kas_workflow_helpers import FakeRuntime, make_router
from test_kas_workflows_step_gate import _EDIT_FRAME, _EDIT_REQ, PERM, _sent, _shell

from kiro_crew.kas_workflows import policy, wire
from kiro_crew.testing.wait import async_wait_until

#: The chat's slot, and the session key its turns run on (``effective_session_key``).
SLOT, KEY = "chat-1", "dashboard:chat-1"
CHAT_AGENT, CHAT_APP, STEP_AGENT = "crew-dev", "deploy-web", "wf-coder"
_ROOT = Path(__file__).resolve().parent.parent
_WHERE = 'docs/system-specs/modules/kas-workflows.md, "The step gate\'s inputs"'

#: The first cell of the spec table's row for each keyword the chat turn's two
#: gate calls and its ``held_for`` call pass.
TABLE_ROWS = {
    "on_queue_timeout": "The gate call",
    "session_key": "Title, `hook_gate_kwargs(event)`, `session_key`",
    "**hook_gate_kwargs": "Title, `hook_gate_kwargs(event)`, `session_key`",
    "agent": "`agent`, `app`",
    "app": "`agent`, `app`",
    "resolved_agent": "`resolved_agent`, `trust_reads`, `pre_tool_hooks_fire`",
    "trust_reads": "`resolved_agent`, `trust_reads`, `pre_tool_hooks_fire`",
    "pre_tool_hooks_fire": "`resolved_agent`, `trust_reads`, `pre_tool_hooks_fire`",
    "deny_waivers": "`deny_waivers`",
    "**_deny_waiver_kwargs": "`deny_waivers`",
}
#: The table's rows for what the turn's gate reads besides its calls' keywords.
OTHER_ROWS = ("`unattended_turn`", "`held_for`", "`_operator_confirms_call`")


def _edit_event() -> Any:
    from kiro_crew.kas_workflows.step_identity import StepToolCalls

    calls = StepToolCalls()
    calls.observe("s0", _EDIT_FRAME)
    event, why = calls.event_for(_EDIT_REQ)
    assert why is None
    return event


async def _judge(event: Any, agent: str = STEP_AGENT) -> policy.StepGate:
    return await policy.step_gate(
        event,
        KEY,
        provider=None,
        agent=agent,
        chat=(CHAT_AGENT, CHAT_APP),
        step_session="s0",
        fire_hooks=False,
    )


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    """Writes a profile denying some tools; the session's surface has one denying none."""
    from kiro_crew.platform import governance_profiles as gp

    monkeypatch.setattr(gp, "_PROFILES_DIR", tmp_path)

    def write(name: str, bind: tuple[str, str], deny: list[str]) -> None:
        body = {"name": name, "bind": {"type": bind[0], "id": bind[1]}}
        body["tools"] = {"mode": "deny", "deny": deny}
        (tmp_path / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
        gp.reset_store()

    write("surface", ("surface", gp._infer_surface(KEY)), [])
    yield write
    gp.reset_store()


@pytest.mark.parametrize(
    "bind", [("task", CHAT_AGENT), ("app", CHAT_APP), ("task", STEP_AGENT), None]
)
@pytest.mark.asyncio
async def test_a_step_is_refused_when_its_chats_turn_or_its_own_agent_would_be(profiles, bind):
    from kiro_crew.permission_floor import refusal_for

    if bind is not None:
        profiles("bound", bind, ["write_file"])  # KAS's id for its file write
    event = _edit_event()
    chat = refusal_for(event, session_key=KEY, agent=CHAT_AGENT, app=CHAT_APP, security_only=False)
    step = refusal_for(event, session_key=KEY, agent=STEP_AGENT, security_only=False)
    own = step if bind == ("task", STEP_AGENT) else None
    # The stricter of the chat turn's verdict and the step agent's own profile's.
    assert (await _judge(event)).refusal == (chat or own)
    assert ((chat or step) is None) == (bind is None), "only the bound profile refuses"


@pytest.mark.parametrize(
    "agent, step_bound",
    [(STEP_AGENT, False), (STEP_AGENT, True), (CHAT_AGENT, True)],
)
@pytest.mark.asyncio
async def test_a_step_gets_its_chats_verdict_unless_another_agents_own_profile_refuses(
    profiles, monkeypatch, agent, step_bound
):
    from kiro_crew.permission_floor import refusal_for
    from kiro_crew.platform import governance_profiles as gp

    profiles("surface", ("surface", gp._infer_surface(KEY)), ["write_file"])
    profiles("app", ("app", CHAT_APP), [])  # looser than the surface's
    if step_bound:  # the chat's own call reads its app's profile, never this one
        profiles("step", ("task", agent), ["write_file"])
    refused = step_bound and agent != CHAT_AGENT
    event = _edit_event()
    chat = refusal_for(event, session_key=KEY, agent=CHAT_AGENT, app=CHAT_APP, security_only=False)
    assert chat is None, "the chat's own call is judged by its app's profile"
    rows: list[dict[str, Any]] = []

    class _Sel:
        def log_governance_decision(self, **kw: Any) -> None:
            rows.append(kw)

        def __getattr__(self, _name: str) -> Any:
            return lambda *_a, **_kw: None

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel())
    assert ((await _judge(event, agent)).refusal is None) != refused
    # A refusal by the step agent's own profile writes its row, under that agent.
    assert [row["agent"] for row in rows] == ([agent] if refused else [])


@pytest.mark.parametrize(
    "bot, step_bound, held",
    [(CHAT_AGENT, False, True), (STEP_AGENT, False, False), (STEP_AGENT, True, True)],
)
@pytest.mark.asyncio
async def test_a_bots_held_rule_holds_the_step_on_the_chats_agent_or_a_bound_step_agent(
    tmp_path, monkeypatch, profiles, bot, step_bound, held
):
    # held_for reads the Bot record by the Bot's name, never a profile bind; the
    # step's agent is asked only when a profile is bound to it, as the gate is.
    from kiro_crew import mate_held_rules
    from kiro_crew.config import paths as paths_mod

    bots = tmp_path / "bots"  # apart from the profiles the store reads
    bots.mkdir()
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: bots / "mates")
    rules = {bot: {"rules": [{"text": "ask before a write", "capability": "fs_write"}]}}
    (bots / "migrated.json").write_text(json.dumps({mate_held_rules.HELD_KEY: rules}))
    if step_bound:
        profiles("step", ("task", STEP_AGENT), [])
    event = _edit_event()
    assert mate_held_rules.held_for(event, session_key=KEY, agent=bot), "a turn of it is held"
    assert await _judge(event) == policy.StepGate(held=held)


def _started(router) -> tuple[FakeRuntime, Any]:
    # The run's chat, with the reader its own note_chat_session gave, if any.
    router._parent_slot["acp-parent"] = SLOT
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    tree = [{"type": "step", "id": "a", "label": "Do"}]
    start = {"workflowId": "w0", "parentSessionId": "acp-parent", "nodeTree": tree}
    sink.on_notification(wire.NOTIFY_RUN_START, start)
    node = {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"}
    sink.on_notification(wire.NOTIFY_NODE_START, node)
    return rt, sink


def _unreadable() -> tuple[str, str, str]:
    raise RuntimeError("the chat is gone")


@pytest.mark.parametrize(
    "reader", [None, _unreadable, lambda: (CHAT_AGENT, "", "")], ids=["none", "raises", "no-key"]
)
@pytest.mark.asyncio
async def test_a_step_whose_chats_agent_and_app_cannot_be_read_is_refused(reader):
    audits: list[dict[str, Any]] = []
    router = make_router(audit=lambda **kw: audits.append(kw))
    if reader is not None:
        router.note_chat_session(SLOT, None, mode=lambda _: ("trust", "trust"), identity=reader)
    rt, sink = _started(router)
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert _sent(rt) == ["no"] and router.approvals() == []
    assert audits[-1]["metadata"]["reason"] == f"tool gate: {policy.REASON_NO_CHAT_IDENTITY}"


@pytest.mark.asyncio
async def test_the_chats_agent_app_and_session_key_are_read_when_its_step_asks():
    seen: list[Any] = []

    async def _gate(_event, key, **kwargs):
        seen.append((kwargs["chat"], key))
        return policy.StepGate()

    router = make_router(gate=_gate)
    now = [CHAT_AGENT, "", KEY]
    router.note_chat_session(
        SLOT, None, mode=lambda _: ("normal", "normal"), identity=lambda: (now[0], now[1], now[2])
    )
    rt, sink = _started(router)
    now[1] = CHAT_APP  # the chat moved into an app after its turn
    now[2] = "discord:crew-dev:thread-1"  # and was linked to a channel
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert seen == [((CHAT_AGENT, CHAT_APP), "discord:crew-dev:thread-1")]


def _calls(path: Path, name: str) -> list[tuple[int, set[str]]]:
    """Each call in *path* to *name*, or handing *name* on first: the number of its
    positional arguments after *name*, and its keywords."""

    def named(node: ast.AST) -> str:
        node = node.func if isinstance(node, ast.Call) else node
        return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")

    return [
        (
            len(node.args) - (named(node.func) != name),
            {kw.arg or f"**{named(kw.value)}" for kw in node.keywords},
        )
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and name in (named(node.func), *map(named, node.args[:1]))
    ]


def test_every_input_of_the_chat_turns_gate_has_a_row_and_the_step_gate_passes_its_identity():
    turn = _ROOT / "src/kiro_crew/dashboard/chat_turn/tool_approval.py"
    calls = _calls(turn, "on_tool_call") + _calls(turn, "held_for")
    assert len(calls) == 3, f"the chat turn's gate calls moved; read them against {_WHERE}"
    # The title or the event is the one positional input the table reads.
    assert [n for n, _ in calls] == [1, 1, 1], f"a positional input has no row in {_WHERE}"
    missing = set().union(*(kws for _, kws in calls)) - TABLE_ROWS.keys()
    assert not missing, f"the chat turn's gate passes {sorted(missing)}: add its row to {_WHERE}"
    spec = (_ROOT / "docs/system-specs/modules/kas-workflows.md").read_text(encoding="utf-8")
    table = spec.split("#### The step gate's inputs")[1].split("\n### ")[0]
    rows = (*TABLE_ROWS.values(), *OTHER_ROWS)
    assert all(f"| {row} |" in table for row in rows), f"a row left {_WHERE}"
    step = _ROOT / "src/kiro_crew/kas_workflows/policy.py"
    for name, owed in (("refusal_for", {"agent", "app"}), ("held_for", {"agent"})):
        found = [kws for _, kws in _calls(step, name)]
        assert found and all(owed <= kws for kws in found), f"policy.py {name}: {found}; {_WHERE}"
