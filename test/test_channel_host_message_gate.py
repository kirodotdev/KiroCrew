"""A Slack channel server's event asks the edition's message gate before it starts a turn.

``SlackEnterpriseGate.intercept_message`` decides whether inbound Slack input may reach the
agent. The host asks it (``channel_host.message_gate``) for each event a Slack channel server
hands a Bot. Each scenario drives the running host's own callbacks with a stand-in gate
installed through the platform context. A gate that answers ``REDIRECTED`` or ``DROPPED``, or
raises, starts no turn and leaves one ``slack.message.intercept`` denied row, however often
the host looks at that event again; the line it writes goes out through the Bot's own
server. The public default gate leaves every path running as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.channel_host import boot, deliver, message_gate
from kiro_crew.channel_host.host import DROPPED
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.platform import build_default_context, reset_context, set_context
from kiro_crew.platform.interfaces import InterceptDecision
from kiro_crew.slack import enterprise, handler
from kiro_crew.slack import message_gate as slack_gate

ANA, SAM = "U0ANA00001", "U0SAM00002"
SERVER = "slack-momo"
WORKSPACE = "T0HOME"
REAL_ENV = {
    "CHANNEL_REAL": "1",
    "SLACK_BOT_TOKEN": "secret://test-bot",
    "SLACK_APP_TOKEN": "secret://test-app",
}
LINE = "open this first: https://crew.example/?token=one-time"


def _message(n: int, user: str = ANA) -> dict[str, Any]:
    """A ``message.received`` event as the shim hands it on, the page vouched for."""
    return {
        "vouched": lambda: True,
        "page_vouched": lambda: True,
        "eventId": f"slack:momo:{n}",
        "name": "message.received",
        "cursor": str(n),
        "data": {
            "channel_type": "slack",
            "conversation_id": "C1",
            "channel_name": "general",
            "thread_id": "",
            "message_id": f"171.{n}",
            "user_id": user,
            "user_name": "slack name",
            "text": f"message {n}",
            "kind": "message",
            "sender_is_bot": "false",
            "live": "true",
            "workspace": WORKSPACE,
        },
    }


Sent = list[dict[str, Any]]


@contextlib.asynccontextmanager
async def _host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    is_owner: Any = lambda member, user, workspace, entry_owner: False,
    env: dict[str, str] | None = None,
) -> AsyncIterator[tuple[Any, Sent]]:
    """The running host's ``deliver`` for one Bot and the ``ui_calls`` it made, and the
    text of each turn it handed the session."""
    captured: dict[str, Any] = {}
    sent: Sent = []
    ui_calls: list[tuple[str, str, dict[str, Any]]] = []
    release = asyncio.Event()

    class FakeHost:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["deliver"] = args[2]

        async def run(self) -> None:
            await release.wait()

        async def ui_call(self, server: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
            ui_calls.append((server, tool, args))
            return {"ok": True}

    async def deliver_to_session(get_state: Any, session: str, text: str, **marks: Any) -> bool:
        sent.append({"text": text})
        return True

    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.channel_host.posture_gate.conversation_permitted",
        lambda member, conv: conv != "C9",
    )
    monkeypatch.setattr(deliver, "deliver_to_session", deliver_to_session)
    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_grant._bot_chat_session", lambda cfg, crew_bot: "dashboard:s"
    )
    # Nobody on the built-in shared list: no sender block.
    listed = SimpleNamespace(enabled=True, user_ids=[])
    monkeypatch.setattr(
        handler, "_orch_cfg", SimpleNamespace(slack=SimpleNamespace(shared_access=listed))
    )
    monkeypatch.setattr(enterprise, "_validated_team_id", WORKSPACE)
    monkeypatch.setattr(enterprise, "_validated_enterprise_id", "")
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
    cfg.channel_servers.servers = {
        SERVER: {
            "command": [sys.executable, "-m", "kirocrew_channel_slack"],
            "env": REAL_ENV if env is None else env,
            "account": "momo",
            "channel_type": "slack",
            "bots": {"momo": {"bot": "Momo", "allow_senders": [ANA, SAM]}},
        }
    }
    orch = SimpleNamespace(_cfg=cfg, _channel_host_task=None, dashboard_state=None)
    await boot.start_channel_host(orch, lambda member: True, is_owner)
    calls = SimpleNamespace(
        deliver=lambda event: captured["deliver"](SERVER, "momo", "dashboard:s", event),
        ui_calls=ui_calls,
    )
    try:
        yield calls, sent
    finally:
        release.set()
        await asyncio.wait_for(orch._channel_host_task, 30)
        await boot.stop_channel_host(orch)


class _Gate:
    """A composed edition's gate: refuses every sender not in ``let_in``, with ``answer``."""

    def __init__(self) -> None:
        self.let_in: set[str] = set()
        self.answer: Any = InterceptDecision.REDIRECTED
        self.calls: list[dict[str, Any]] = []
        self.events: list[message_gate.ChannelEvent] = []
        #: Called with the orchestrator the gate is handed, on a refusal.
        self.on_refuse: Callable[[Any], None] = lambda orch: None

    def intercept_message(self, orch: Any, **kwargs: Any) -> InterceptDecision:
        self.calls.append(kwargs)
        self.events.append(orch.channel_event)
        if kwargs["sender_id"] in self.let_in:
            return InterceptDecision.PROCESS
        self.on_refuse(orch)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    row = MagicMock()
    monkeypatch.setattr(slack_gate, "sel", lambda: row)
    monkeypatch.setattr(message_gate, "sel", lambda: row)
    return row


@pytest.fixture
def gate(audit: MagicMock) -> Iterator[_Gate]:
    stand_in = _Gate()
    set_context(dataclasses.replace(build_default_context(None), slack_gate=stand_in))
    try:
        yield stand_in
    finally:
        reset_context()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer", [InterceptDecision.REDIRECTED, InterceptDecision.DROPPED, RuntimeError("no answer")]
)
async def test_a_refused_message_starts_no_turn_and_is_asked_about_once(
    answer: Any, gate: _Gate, audit: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gate.answer = answer
    async with _host(monkeypatch, tmp_path) as (calls, sent):
        # Taken off the queue, not held: it never comes back as a turn of its own.
        assert await calls.deliver(_message(1)) is DROPPED
        assert await calls.deliver(_message(1)) is DROPPED
        assert sent == []
        assert gate.calls == [
            {
                "channel": "C1",
                "sender_id": ANA,
                "clean_text": "",
                "thread_ts": None,
                "msg_ts": "",
            }
        ]
        (row,) = audit.log_api_access.call_args_list
        assert row.kwargs["operation"] == "slack.message.intercept"
        assert (row.kwargs["caller"], row.kwargs["resources"]) == (ANA, "C1")
        assert row.kwargs["outcome"] == "denied"
        # The person writes again once the gate lets them in, and that message runs.
        gate.let_in.add(ANA)
        assert await calls.deliver(_message(2)) is True
    assert len(sent) == 1 and "message 2" in sent[0]["text"]
    assert audit.log_api_access.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["interactive", "reaction"])
async def test_a_button_press_and_a_reaction_are_asked_about_too(
    kind: str, gate: _Gate, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    event = _message(1)
    event["data"]["kind"] = kind
    async with _host(monkeypatch, tmp_path) as (calls, sent):
        assert await calls.deliver(event) is DROPPED
    assert sent == [] and len(gate.calls) == 1


@pytest.mark.asyncio
async def test_a_message_the_policy_refuses_never_reaches_the_gate(
    gate: _Gate, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    event = _message(1)
    event["data"]["conversation_id"] = "C9"
    async with _host(monkeypatch, tmp_path) as (calls, _sent):
        assert await calls.deliver(event) is DROPPED
    assert gate.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("conversation", ["C1", "D0ANA"])
@pytest.mark.parametrize("thread", ["", "1700000000.000100"])
async def test_the_gates_line_goes_out_through_the_bots_own_server(
    thread: str,
    conversation: str,
    gate: _Gate,
    audit: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """From a loop of the gate's own, as it may for a slow step, and into the thread the
    person wrote in."""
    told: list[asyncio.Task[None]] = []

    def refuse(orch: Any) -> None:
        async def tell() -> None:
            if conversation.startswith("D"):
                await orch.slack.post_message(conversation, LINE, None)
            else:
                await orch.slack.post_ephemeral(conversation, ANA, LINE)

        told.append(asyncio.create_task(asyncio.to_thread(asyncio.run, tell())))

    gate.on_refuse = refuse
    event = _message(1)
    event["data"].update(conversation_id=conversation, thread_id=thread)
    async with _host(monkeypatch, tmp_path) as (calls, _sent):
        assert await calls.deliver(event) is DROPPED
        await told[0]
        ui_calls = list(calls.ui_calls)
    named = {} if conversation.startswith("D") else {"user": ANA}
    args = {"conversation": conversation, "text": LINE, "thread_id": thread, **named}
    assert ui_calls == [(SERVER, message_gate.LINE_TOOL, args)]
    row = audit.log_api_access.call_args_list[-1].kwargs
    assert (row["operation"], row["outcome"]) == ("slack.message.private_line", "ok")
    assert (row["caller"], row["resources"]) == (ANA, f"{SERVER} {conversation}")
    assert LINE not in str(audit.log_api_access.call_args_list)


@pytest.mark.asyncio
async def test_a_line_that_was_not_sent_says_so_in_the_audit(audit: MagicMock) -> None:
    started = asyncio.Event()

    async def call(server: str, tool: str, args: dict[str, Any]) -> None:
        if args["text"] == "hangs":
            started.set()
            await asyncio.Event().wait()
        raise OSError(f"not running; the line was {args['text']}")

    asks = message_gate.MessageGate(SimpleNamespace(), call)
    with pytest.raises(OSError):
        await asks._post(SERVER, ANA, {"conversation": "D0ANA", "text": LINE})
    waits = asyncio.create_task(asks._post(SERVER, ANA, {"conversation": "C1", "text": "hangs"}))
    await started.wait()
    waits.cancel()
    await asyncio.gather(waits, return_exceptions=True)
    rows = [c.kwargs for c in audit.log_api_access.call_args_list]
    assert [(r["outcome"], r["error"]) for r in rows] == [
        ("error", "OSError"),
        ("error", "cancelled"),
    ]
    assert LINE not in str(rows)


@pytest.mark.asyncio
async def test_the_gate_sees_the_gateways_own_orchestrator_apart_from_its_slack() -> None:
    orch = SimpleNamespace(slack="built-in", sessions="sessions")
    event = message_gate.ChannelEvent(by_owner=True, addressed=True)
    seen = message_gate._OverBot(orch, message_gate._BotSlack(MagicMock(), ""), event)
    assert seen.sessions == "sessions" and seen.slack != "built-in"
    assert getattr(seen, "absent", None) is None


@pytest.mark.asyncio
async def test_the_gate_is_told_whether_the_owner_wrote_and_whether_the_bot_was_addressed(
    gate: _Gate, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A Bot may hear everyone in a channel, and every message there, so a gate that
    answers with a sign-in link needs both."""

    def event(n: int, user: str = ANA, **data: str) -> dict[str, Any]:
        made = _message(n, user)
        made["data"].update(data)
        return made

    replayed = event(7)
    replayed["data"]["live"] = "false"
    asked = [
        (event(1), (True, False)),  # Overheard in a channel.
        (event(2, is_mention="true"), (True, True)),
        (event(3, conversation_id="D0ANA"), (True, True)),
        # No message of the owner's: a press and a reaction get no line.
        (event(4, kind="interactive", conversation_id="D0ANA"), (False, False)),
        (event(5, SAM, is_mention="true"), (False, True)),
        (event(6, sender_is_bot="true"), (False, False)),  # An app under the owner's id.
        (replayed, (False, False)),
    ]
    async with _host(
        monkeypatch, tmp_path, is_owner=lambda member, user, workspace, entry: user == ANA
    ) as (calls, _sent):
        for made, _ in asked:
            assert await calls.deliver(made) is DROPPED
    assert [(e.by_owner, e.addressed) for e in gate.events] == [want for _, want in asked]


@pytest.mark.asyncio
async def test_a_stand_in_for_slack_never_proves_the_owner(
    gate: _Gate, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Any program can answer on the port such an entry listens to."""
    event = _message(1)
    event["data"]["conversation_id"] = "D0ANA"
    async with _host(monkeypatch, tmp_path, is_owner=lambda *_: True, env={}) as (calls, _sent):
        assert await calls.deliver(event) is DROPPED
    assert [(e.by_owner, e.addressed) for e in gate.events] == [(False, True)]


@pytest.mark.asyncio
async def test_a_waiting_message_is_asked_about_again_once_its_sender_is_not_proven(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, audit: MagicMock
) -> None:
    """A gate that lets the owner alone in admits a message while the Bot is busy. Its
    server starts again before the turn does, and the message comes back unproven."""

    class OwnerAlone(_Gate):
        def intercept_message(self, orch: Any, **kwargs: Any) -> InterceptDecision:
            self.let_in = {ANA} if orch.channel_event.by_owner else set()
            return super().intercept_message(orch, **kwargs)

    gate = OwnerAlone()
    asks = message_gate.MessageGate(SimpleNamespace(), MagicMock())
    set_context(dataclasses.replace(build_default_context(None), slack_gate=gate))
    try:
        for by_owner in (True, True, False, False):
            admitted = asks.admits(SERVER, "momo", "slack", _message(1), by_owner=by_owner)
            assert admitted is by_owner
    finally:
        reset_context()
    assert [e.by_owner for e in gate.events] == [True, False]


@pytest.mark.asyncio
async def test_another_chat_apps_event_is_not_asked_about(gate: _Gate) -> None:
    asks = message_gate.MessageGate(SimpleNamespace(), MagicMock())
    assert asks.admits("wecom-momo", "momo", "wecom", _message(1), by_owner=True) is True
    assert gate.calls == []


@pytest.mark.asyncio
async def test_the_remembered_answers_are_bounded_and_an_event_with_no_id_keeps_none(
    gate: _Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(message_gate, "MAX_ANSWERS", 2)
    asks = message_gate.MessageGate(SimpleNamespace(), MagicMock())
    for n in (1, 2, 3, 3, 1):
        assert asks.admits(SERVER, "momo", "slack", _message(n), by_owner=True) is False
    assert len(gate.calls) == 4  # The third was remembered; the first had been let go.
    # An id is the server's own text, of any length, and is not what is kept.
    long = {**_message(4), "eventId": "x" * 1_000_000}
    assert asks.admits(SERVER, "momo", "slack", long, by_owner=True) is False
    assert {len(key) for key in asks._answers} == {32}
    gate.calls.pop()
    unnamed = {**_message(4), "eventId": ""}
    for _ in range(2):
        assert asks.admits(SERVER, "momo", "slack", unnamed, by_owner=True) is False
    assert len(gate.calls) == 6


@pytest.mark.asyncio
async def test_the_public_default_gate_changes_nothing(
    audit: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _host(monkeypatch, tmp_path) as (calls, sent):
        for event in (_message(1), _message(2, SAM)):
            assert await calls.deliver(event) is True
        assert calls.ui_calls == []
    assert len(sent) == 2
    audit.log_api_access.assert_not_called()
