"""A workflow step's tool gate judges the chat turn's identity, then the step's agent.

The chat turn passes its agent and app to the tool gate and its agent to a moved
Bot's held rules (``dashboard/chat_turn/tool_approval.py``). ``policy.step_gate``
judges a step's call with the owning chat's ``(agent, app)``, read from the reader
its turn gave ``note_chat_session``, then with the step's agent and no app: either
refusal refuses, either hold holds, and a chat with no reader is refused. The
inputs are the table "The step gate's inputs" in
``docs/system-specs/modules/kas-workflows.md``.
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

KEY = "chat-1"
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


def _edit_event() -> Any:
    from kiro_crew.kas_workflows.step_identity import StepToolCalls

    calls = StepToolCalls()
    calls.observe("s0", _EDIT_FRAME)
    event, why = calls.event_for(_EDIT_REQ)
    assert why is None
    return event


async def _judge(event: Any) -> policy.StepGate:
    return await policy.step_gate(
        event,
        KEY,
        provider=None,
        agent=STEP_AGENT,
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
    # The stricter of the chat turn's verdict and the step agent's alone.
    assert (await _judge(event)).refusal == (chat or step)
    assert ((chat or step) is None) == (bind is None), "only the bound profile refuses"


@pytest.mark.parametrize("bot", [CHAT_AGENT, STEP_AGENT])
@pytest.mark.asyncio
async def test_a_bots_held_rule_on_either_agent_holds_the_step(tmp_path, monkeypatch, bot):
    from kiro_crew import mate_held_rules
    from kiro_crew.config import paths as paths_mod

    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: tmp_path / "mates")
    rules = {bot: {"rules": [{"text": "ask before a write", "capability": "fs_write"}]}}
    (tmp_path / "migrated.json").write_text(json.dumps({mate_held_rules.HELD_KEY: rules}))
    event = _edit_event()
    assert mate_held_rules.held_for(event, session_key=KEY, agent=bot), "a turn of it is held"
    assert await _judge(event) == policy.StepGate(held=True)


def _started(router) -> tuple[FakeRuntime, Any]:
    # The run's chat, with the reader its own note_chat_session gave, if any.
    router._parent_slot["acp-parent"] = KEY
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    tree = [{"type": "step", "id": "a", "label": "Do"}]
    start = {"workflowId": "w0", "parentSessionId": "acp-parent", "nodeTree": tree}
    sink.on_notification(wire.NOTIFY_RUN_START, start)
    node = {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"}
    sink.on_notification(wire.NOTIFY_NODE_START, node)
    return rt, sink


def _unreadable() -> tuple[str, str]:
    raise RuntimeError("the chat is gone")


@pytest.mark.parametrize("reader", [None, _unreadable])
@pytest.mark.asyncio
async def test_a_step_whose_chats_agent_and_app_cannot_be_read_is_refused(reader):
    audits: list[dict[str, Any]] = []
    router = make_router(audit=lambda **kw: audits.append(kw))
    if reader is not None:
        router.note_chat_session(KEY, None, mode=lambda: ("trust", "trust"), identity=reader)
    rt, sink = _started(router)
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert _sent(rt) == ["no"] and router.approvals() == []
    assert audits[-1]["metadata"]["reason"] == f"tool gate: {policy.REASON_NO_CHAT_IDENTITY}"


@pytest.mark.asyncio
async def test_the_chats_agent_and_app_are_read_when_its_step_asks():
    seen: list[Any] = []

    async def _gate(_event, _key, **kwargs):
        seen.append(kwargs["chat"])
        return policy.StepGate()

    router = make_router(gate=_gate)
    now = [CHAT_AGENT, ""]
    router.note_chat_session(
        KEY, None, mode=lambda: ("normal", "normal"), identity=lambda: (now[0], now[1])
    )
    rt, sink = _started(router)
    now[1] = CHAT_APP  # the chat moved into an app after its turn
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert seen == [(CHAT_AGENT, CHAT_APP)]


def _keywords(path: Path, name: str) -> list[set[str]]:
    """The keywords of each call in *path* to *name*, or handing *name* on first."""

    def named(node: ast.AST) -> str:
        node = node.func if isinstance(node, ast.Call) else node
        return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")

    return [
        {kw.arg or f"**{named(kw.value)}" for kw in node.keywords}
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and name in (named(node.func), *map(named, node.args[:1]))
    ]


def test_every_input_of_the_chat_turns_gate_has_a_row_and_the_step_gate_passes_its_identity():
    turn = _ROOT / "src/kiro_crew/dashboard/chat_turn/tool_approval.py"
    calls = _keywords(turn, "on_tool_call") + _keywords(turn, "held_for")
    assert len(calls) == 3, f"the chat turn's gate calls moved; read them against {_WHERE}"
    missing = set().union(*calls) - TABLE_ROWS.keys()
    assert not missing, f"the chat turn's gate passes {sorted(missing)}: add its row to {_WHERE}"
    spec = (_ROOT / "docs/system-specs/modules/kas-workflows.md").read_text(encoding="utf-8")
    table = spec.split("#### The step gate's inputs")[1].split("\n### ")[0]
    assert all(f"| {row} |" in table for row in TABLE_ROWS.values()), f"a row left {_WHERE}"
    step = _ROOT / "src/kiro_crew/kas_workflows/policy.py"
    for name, owed in (("refusal_for", {"agent", "app"}), ("held_for", {"agent"})):
        found = _keywords(step, name)
        assert found and all(owed <= kws for kws in found), f"policy.py {name}: {found}; {_WHERE}"
