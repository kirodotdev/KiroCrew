"""A code channel's commands and plan-canvas comments ask the edition's message gate first.

``SlackEnterpriseGate.intercept_message`` decides whether inbound Slack input may reach the
agent. A message asks it in ``_route_message``; in a code channel, ``/summarize``,
``/wrap-up`` and ``/create-pr`` (typed, or the context bar's Create PR button, which runs
``/create-pr``) and each commenter's new plan-canvas comments ask it through
``slack.message_gate.turn_admitted``. Each scenario drives the real handler with a stand-in
gate installed through the platform context. A gate that answers ``REDIRECTED`` or
``DROPPED``, or raises, stops the action before the wrap-up is armed, any reply is sent or
any turn starts, with one ``slack.message.intercept`` denied row; the same action repeated
once the gate answers ``PROCESS`` runs (a refused canvas comment stays read, so only the
person's next comment is delivered). Every entry hands the gate the gateway's orchestrator,
the canvas poll included. The public default gate leaves each path running as before, and
the context bar's Stop never asks the gate.
"""

from __future__ import annotations

import dataclasses
import itertools
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Iterator

import pytest
from slack_code_channel_surface_helpers import CH, _bind, env_fixture  # noqa: F401
from slack_code_channels_helpers import OWNER

from kiro_crew.platform import build_default_context, reset_context, set_context
from kiro_crew.platform.interfaces import InterceptDecision
from kiro_crew.slack import interactions, message_gate
from kiro_crew.slack.code_channels import actions, commands, comments, routing, wrapup
from kiro_crew.slack.code_channels.surface_store import store as surface_store
from kiro_crew.slack.code_channels.workspace.context_bar import ACTION_CREATE_PR, ACTION_STOP

_COMMAND_OP = "slack.code_channel.command"


class _Gate:
    """A composed edition's Slack gate: answers ``decision`` (or raises it) and records each ask."""

    def __init__(self) -> None:
        self.decision: Any = InterceptDecision.PROCESS
        self.calls: list[dict[str, Any]] = []
        self.orchs: list[Any] = []

    def validate_enterprise(self, *args: Any, **kwargs: Any) -> bool:
        return True

    def check_message_origin(self, *args: Any, **kwargs: Any) -> bool:
        return True

    def heartbeat_safe_tools(self) -> frozenset[str]:
        return frozenset()

    def intercept_message(self, orch: Any, **kwargs: Any) -> InterceptDecision:
        self.calls.append(kwargs)
        self.orchs.append(orch)
        if isinstance(self.decision, Exception):
            raise self.decision
        return self.decision


class _Harness:
    """One bound code channel with a plan canvas, the real handlers, every reply recorded."""

    def __init__(self, env: Any) -> None:
        self.env = env
        self.gate = _Gate()
        self.replies: list[str] = []
        self.ids = itertools.count(1)
        self.threads: list[dict[str, Any]] = []
        self.binding = _bind(env)
        surface_store().update(CH, plan_canvas_id="F1", canvas_baseline="F1")

    async def respond(self, text: str) -> None:
        self.replies.append(text)

    def intercepts(self) -> list[dict[str, Any]]:
        return self.env.sel.ops("slack.message.intercept")

    def nothing_left_behind(self) -> None:
        assert self.env.routed == [], "a refused action started a turn"
        assert self.replies == [] and self.env.slack.ephemerals == []
        assert CH not in wrapup._requests, "a refused /wrap-up was armed"
        assert [r for r in self.env.sel.ops(_COMMAND_OP) if r["outcome"] == "allowed"] == []


@pytest.fixture
def h(env: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Harness]:
    for mod in (actions, comments):
        monkeypatch.setattr(mod, "live_config", env.cfg)
    monkeypatch.setattr(actions, "_seen", None)
    monkeypatch.setattr(comments, "_last_read", {})
    monkeypatch.setattr(comments, "_locks", {})
    monkeypatch.setattr(message_gate, "sel", lambda: env.sel)
    # What the gateway's boot binds (``interactions.init``); the canvas poll reads it there.
    monkeypatch.setattr(interactions, "_orch", env.orch)

    async def able(_binding: Any) -> tuple[bool, str]:
        return True, ""

    monkeypatch.setattr(commands, "pr_capability", able)
    harness = _Harness(env)
    set_context(dataclasses.replace(build_default_context(None), slack_gate=harness.gate))
    yield harness
    reset_context()


# ── the entry points, each driven through its real handler ──


def _command(name: str, text: str) -> Callable[[_Harness], Awaitable[None]]:
    async def drive(h: _Harness) -> None:
        payload = {
            "command": name,
            "text": text,
            "channel_id": CH,
            "user_id": OWNER,
            "team_id": "T1",
            "trigger_id": f"trig-{next(h.ids)}",
        }
        assert await commands.handle_slash(h.env.orch, payload, h.respond)

    return drive


async def _create_pr_button(h: _Harness) -> None:
    event = {"type": actions.EVENT, "channel": CH, "user": OWNER, "action_key": ACTION_CREATE_PR}
    payload = {"type": "event_callback", "team_id": "T1", "event_id": f"Ev{next(h.ids)}"}
    assert await actions.handle(h.env.orch, payload, event) == "create-pr"


async def _canvas_comment(h: _Harness) -> None:
    n = next(h.ids)
    h.threads.append({"id": f"A{n}", "user_id": OWNER, "text": f"comment {n}", "replies": []})
    h.env.api.responses["agents.conversations.getCanvas"] = {
        "ok": True,
        "canvas_id": "F1",
        "content": "# Plan",
        "comments": list(h.threads),
    }
    await comments.read_comments(h.binding)


#: ``(drive, the entry its audit row names)``
_ENTRY_POINTS: dict[str, tuple[Callable[[_Harness], Awaitable[None]], str]] = {
    "summarize": (_command("/summarize", "and the CI"), "/summarize"),
    "wrap_up": (_command("/wrap-up", "ship it"), "/wrap-up"),
    "create_pr": (_command("/create-pr", "Fix login"), "/create-pr"),
    "create_pr_button": (_create_pr_button, "action:create-pr"),
    "canvas_comment": (_canvas_comment, "canvas_comment"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", sorted(_ENTRY_POINTS))
@pytest.mark.parametrize(
    "refusal",
    [InterceptDecision.REDIRECTED, InterceptDecision.DROPPED, RuntimeError("gate unavailable")],
    ids=["redirected", "dropped", "raising"],
)
async def test_a_refusal_stops_the_turn_before_any_side_effect(
    h: _Harness, entry: str, refusal: Any
) -> None:
    drive, label = _ENTRY_POINTS[entry]
    h.gate.decision = refusal
    await drive(h)

    h.nothing_left_behind()
    assert h.gate.calls == [
        {"channel": CH, "sender_id": OWNER, "clean_text": "", "thread_ts": None, "msg_ts": ""}
    ]
    assert len(h.gate.orchs) == 1 and h.gate.orchs[0] is h.env.orch, "not the gateway orch"
    verdict = "redirected" if refusal is InterceptDecision.REDIRECTED else "dropped"
    assert h.intercepts() == [
        {
            "caller": OWNER,
            "operation": "slack.message.intercept",
            "outcome": "denied",
            "source": "slack",
            "resources": CH,
            "error": f"intercept={verdict} entry={label}",
        }
    ]

    # The person passes the edition's step and repeats the action: it runs.
    h.gate.decision = InterceptDecision.PROCESS
    await drive(h)
    assert len(h.env.routed) == 1, f"{entry} did not run once the gate answered PROCESS"
    assert len(h.intercepts()) == 1
    if entry == "canvas_comment":
        # The refused comment stays read: only the repeated one reaches the session.
        text = h.env.routed[0][1]
        assert "comment 2" in text and "comment 1" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", sorted(_ENTRY_POINTS))
async def test_the_public_default_gate_runs_every_entry_as_before(h: _Harness, entry: str) -> None:
    reset_context()
    await _ENTRY_POINTS[entry][0](h)
    assert len(h.env.routed) == 1
    assert h.intercepts() == []


@pytest.mark.asyncio
async def test_the_context_bars_stop_never_asks_the_gate(
    h: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.slack import features
    from kiro_crew.slack.agent_sessions import session_events

    h.gate.decision = InterceptDecision.DROPPED
    monkeypatch.setattr(features, "code_channels_enabled", lambda _cfg: True)
    monkeypatch.setattr("kiro_crew.slack.events.is_owner", lambda u: u == OWNER)
    h.env.orch.sessions = SimpleNamespace()
    session_events.register_channel_stop_handler(routing.handle_session_stopped)
    try:
        event = {"type": actions.EVENT, "channel": CH, "user": OWNER, "action_key": ACTION_STOP}
        payload = {"type": "event_callback", "team_id": "T1", "event_id": "EvStop"}
        assert await actions.handle(h.env.orch, payload, event) == "stop:channel"
    finally:
        session_events.unregister_channel_stop_handler(routing.handle_session_stopped)
    assert h.gate.calls == []
    assert h.intercepts() == []
