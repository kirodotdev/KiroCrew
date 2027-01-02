"""What Trust and YOLO answer: one test per row of the rule table, in every kind of chat.

The table is a decision entry under ``docs/decisions/``:

* an ordinary call, a browser script and a first AWS use ask nobody;
* a denied command, a dangerous cloud command and a held Bot limit show one card a
  session per kind under Trust, and none under YOLO;
* a rule held for a person shows its card on every call under both;
* a text reply into the conversation a heard channel message came from asks nobody
  in every mode, and every other call of that turn asks.

Each kind of session is opened with the arguments its production caller passes to
``_run_chat``, and the turn is the real one with a scripted provider. The gate is the
shipped deny rules alone, every one turned on, so a rule's key, family and scope stop are
the real ones. Sub-agents and cron runs are in ``test_trust_yolo_rule_table_children.py``,
and a native Slack thread's job-end turn in ``test_slack_kas_wake_trust.py``. A background
session a script cron opened has its own rows: what no mode answers is declined unasked.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aws_vend_fakes import (  # noqa: F401 - fixtures
    event_from_wire,
    fake_aws_fixture,
    temp_data_home_fixture,
)
from chat_runner_coverage_helpers import _runner_state
from dashboard_approval_helpers import (
    _async_iter,
    _complete_event,
    _context_builder,
    _drain,
    _make_slot,
    _patch_stats,
)
from denied_builtins_on import keystone_with_builtins_on
from test_aws_vend_access_tool import ARGS, KEY
from test_aws_vend_access_tool import _ask as _hand_to_transport
from test_aws_vend_access_tool import _client as _transport
from test_deny_session_override import _permission_rows, _scripted_gate, _shell_event
from test_tool_permission import _low_fidelity_event

from kiro_crew import mate_held_rules, security
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.aws_vend import access
from kiro_crew.aws_vend import state as aws_state
from kiro_crew.cron_service import run_mode
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import session_approvals
from kiro_crew.dashboard.approval_opener import OpenerMarks
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_runner import AGENT_STARTED_ACTOR
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.crew_api_owner_bot_wake import _ACTOR as OWNER_WAKE_ACTOR
from kiro_crew.dashboard.deny_override import (
    DENY_OVERRIDE_META_KEY,
    DENY_OVERRIDE_ONCE,
    DENY_OVERRIDE_SESSION,
    key_may_be_overridden,
)
from kiro_crew.dashboard.grant_answers import CARD_TURN_META_KEY
from kiro_crew.dashboard.handlers import browser_card_ask
from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter
from kiro_crew.dashboard.session_approvals import (
    CARD_META_KEY,
    ONCE_ONLY_META_KEY,
    SESSION_ONLY_META_KEY,
    kinds_of,
)
from kiro_crew.hooks import ToolHookResult
from kiro_crew.providers.base import (
    EVENT_ELICITATION_REQUEST,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    LLMEvent,
)
from kiro_crew.remote_turn import SLOT_PREFIX
from kiro_crew.security import deny_scope, is_denied, soft_confirm
from kiro_crew.testing.wait import async_wait_until, finished

# ── The commands each row runs. Shell text for the matchers: nothing runs it. ──

CHMOD, CHMOD_KEY = "chmod 777 ./made-up", "chmod 777.*"
#: Another rule of the same family (``permissions``) as :data:`CHMOD`.
CHMOD_ETC, CHMOD_ETC_KEY = "chmod 700 /etc/made-up", "chmod.*/etc/.*"
#: A rule of another family (``cloud``).
TEARDOWN, TEARDOWN_KEY = "terraform destroy", "terraform destroy.*"
#: Rules held for a person: a disk wipe, a push to a protected branch, a reverse shell.
MKFS, MKFS_KEY = "mkfs.ext4 /dev/made-up", "mkfs.*"
PUSH_MAIN, PUSH_MAIN_KEY = "git " + "push origin main", "git-publish-push-protected-branch-name"
DEV_TCP, DEV_TCP_KEY = "cat < /dev/tcp/192.0.2.1/9", ".*/dev/(tcp|udp)/.*"
#: Two irreversible operations of one cloud service, and one of another.
EC2_ONE = "aws ec2 terminate-instances --instance-ids i-made-up"
EC2_TWO = "aws ec2 delete-volume --volume-id vol-made-up"
S3_ONE = "aws s3 rb s3://made-up-bucket --force"

_LIMIT_A, _LIMIT_B = "its rule to ask before a shell command", "its rule to ask before a build"

#: The answer of a card's button that names what a yes covers for the session. A plain
#: ``approved`` is any other yes.
FOR_THE_SESSION = "for the session"
#: Leaves the card for something else to answer.
NOBODY = "nobody"
Answer = str | Callable[[], str]
Answers = Answer | tuple[Answer, ...]


# ── Kinds of session ──


@dataclass(frozen=True)
class Kind:
    """A kind of chat, and the arguments its production caller opens a turn with."""

    name: str
    opener: Mapping[str, Any]
    key: str = "chat-1"
    #: Restored after a restart: who wrote before it is unknown, so it starts marked.
    restored: bool = False
    crewmate_worker: bool = False
    slack_mirrored: bool = False
    #: A desktop routine's run: its Trust is the job's, lent for the run, never the chat's own.
    routine: bool = False
    #: A background session a script cron opened (``background_slots``): nobody sees it.
    background: bool = False

    @property
    def job_wake(self) -> bool:
        return bool(self.opener.get("_agent_started"))


#: The composer (``chat_api/chat_send.py``), for the machine's owner.
_TYPED = {"_directive_user_origin": True, "_directive_owner_origin": True}
#: A peer's ``session_send`` (``session_deliver._deliver_peer``): no origin of its own.
_PEER = {"_sound_automation": True}
#: A loop or nudge (``GatewayOrchestrator._fire_dashboard_nudge``), actor ``autonudge``.
_LOOP = {"_directive_self_wake": True}
#: Kiro Agent's own turn when a background job ends (``chat_turn/agent_started.py``).
_JOB_WAKE = {
    "_agent_started": True,
    "_turn_actor": AGENT_STARTED_ACTOR,
    "_synthetic_payload": True,
}

#: The owner's program wakes a Bot in its own chat (``mate_welcome.dispatch_hidden_turn``).
_PROGRAM_WAKE = {
    "_turn_actor": OWNER_WAKE_ACTOR,
    "_synthetic_payload": True,
    "_text_injected": True,
    "_sound_automation": True,
}

#: The owner types in a chat whose kind opens its turns another way.
_AS_TYPED = {"_agent_started": False, "_turn_actor": "", "_synthetic_payload": False, **_TYPED}
#: A sub-agent's request whose arguments its transport routed: judged like the agent's.
_ROUTED = {"raw_params_trusted": True, "shell_classified": True}

OWNER_CHAT = Kind("owner_chat", _TYPED)
#: A terminal command the user ran ended (``terminal_run_wake._start``).
TERMINAL_RUN = Kind(
    "terminal_run", {"_turn_actor": "gateway", "_synthetic_payload": True, "_text_injected": True}
)
#: A person answered a change card the chat asked for (``card_continuation._start``), or
#: a restart card's press restarted Kiro Crew or did not (``pending_restart``).
CARD_RESULT = Kind(
    "card_result", {"_turn_actor": "gateway", "_synthetic_payload": True, "_text_injected": True}
)
#: A late answer to an approval card (``approval_news.start_turn``).
APPROVAL_ANSWERED = Kind("approval_answered", {"_synthetic_payload": True, "_text_injected": True})
#: A program's message on a webhook connection (``session_deliver.webhook``, drained by
#: ``chat_turn/queue_drain.py``).
WEBHOOK_MESSAGE = Kind("webhook_message", {"_turn_actor": "resource", "_synthetic_payload": True})


def answered(**marks: Any) -> dict[str, Any]:
    """The same, for the card of a turn that is not the chat's own: its marks go on."""
    return {**APPROVAL_ANSWERED.opener, **OpenerMarks("made-up", **marks).run_kwargs()}


#: A turn of the owner's remote credential (``crew_api_responses._run``).
OWNER_REMOTE = Kind(
    "owner_remote_credential",
    {"_message_is_typed": False, "_commands_off": True, "_expansions_off": True},
    key=f"{SLOT_PREFIX}1",
)
#: A routine's own turn (``desktop_routine._start_turn``, over ``dispatch_hidden_turn``).
ROUTINE = Kind(
    "desktop_routine",
    {
        "_turn_actor": "gateway",
        "_synthetic_payload": True,
        "_text_injected": True,
        "_sound_automation": True,
    },
    key="routine-1",
    routine=True,
)
KINDS = (
    OWNER_CHAT,
    ROUTINE,
    Kind("owner_chat_mirrored_to_slack", _TYPED, slack_mirrored=True),
    Kind("conductor_worker_peer_send", {**_PEER, "_live_sender_key": "chat-9"}, key="chat-2"),
    Kind("restored_chat_loop", _LOOP, restored=True),
    Kind("bot_thread", _TYPED, key="member-alice"),
    Kind(
        "bot_worker",
        {**_PEER, "_live_sender_key": "member-alice"},
        key="chat-3",
        crewmate_worker=True,
    ),
    Kind("job_wake", _JOB_WAKE, restored=True),
    Kind("loop_nudge", _LOOP),
    Kind("subagent_completion", {"_turn_actor": "subagent", "_synthetic_payload": True}),
    Kind("cron_delivery", {"_turn_actor": "cron"}),
    TERMINAL_RUN,
    CARD_RESULT,
    Kind("owner_program_wake", _PROGRAM_WAKE, key="member-alice"),
    APPROVAL_ANSWERED,
    Kind("approval_answered_of_the_owners_marked_turn", answered(user=True, owner=True)),
    WEBHOOK_MESSAGE,
    OWNER_REMOTE,
)

#: The mode of a chat on neither.
NORMAL = "normal"

every_kind = pytest.mark.parametrize("kind", KINDS, ids=lambda kind: kind.name)
both_modes = pytest.mark.parametrize("mode", ["trust", "yolo"])


# ── One chat, its mode and its turns ──


def deny_rules_verdict(event: Any, deny_waivers: frozenset[str] = frozenset()) -> ToolHookResult:
    """The shipped deny rules' verdict on *event*'s command, every rule turned on."""
    return _judged(json.loads(event.tool_input or "{}").get("command", ""), deny_waivers)


def _judged(command: str, waived: frozenset[str]) -> ToolHookResult:
    reason = is_denied(command, waived=waived)
    if reason is None:
        return ToolHookResult.allow()
    verdict = ToolHookResult.deny(reason)
    verdict.tier = "deny-rules"
    return verdict


def _deny_rules_gate() -> MagicMock:
    """A context builder whose gate is those rules alone."""
    builder = _context_builder()
    builder.hooks.on_tool_call.side_effect = lambda _title, **kw: _judged(
        kw.get("command") or "", kw.get("deny_waivers", frozenset())
    )
    return builder


def shell(number: int, command: str, **fields: Any) -> LLMEvent:
    """The agent's shell call *number* of a turn: request ``req-<n>``, tool call ``call-<n>``."""
    return _shell_event(
        title=f"Running: {command}",
        tool_input=json.dumps({"command": command}),
        request_id=f"req-{number}",
        tool_call_id=f"call-{number}",
        **fields,
    )


def _edit(number: int) -> LLMEvent:
    """An ordinary tool call: a file edit no rule names."""
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="fs_write",
        tool_kind="edit",
        request_id=f"req-{number}",
        tool_call_id=f"call-{number}",
    )


@dataclass
class Chat:
    """One chat on a mode, and what its turns asked, approved and audited."""

    kind: Kind
    state: Any
    client: Any
    slot: Any
    audit: list[dict[str, Any]] = field(default_factory=list)

    async def turn(
        self,
        *script: LLMEvent | Callable[[], object],
        answers: Mapping[str, Answers] | None = None,
        **opener: Any,
    ) -> None:
        """Run one turn that streams *script*; a callable in it runs while the turn runs.

        *answers* gives a request's answer, or a tuple of them for the cards it draws in
        turn. Any other card is answered ``rejected``, so a card nobody expected ends the
        turn and fails the test's own assertion. A turn it queued behind itself is
        cancelled once it ends (:meth:`_retire_follow_ups`).
        """
        events = [*script, LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done."), _complete_event()]

        async def _stream(*_args: Any, **_kwargs: Any):
            async for item in _async_iter(events):
                if isinstance(item, LLMEvent):
                    yield item
                else:
                    item()

        self.client.stream = MagicMock(side_effect=_stream)
        self.client.stream_unsolicited = MagicMock(side_effect=_stream)
        given = {**dict.fromkeys(self._requests(script), ()), **(answers or {})}
        people = [asyncio.create_task(self._answer(*card)) for card in given.items()]
        arguments = {**self.kind.opener, **opener}
        text = "" if arguments.get("_agent_started") else "hello"
        try:
            with _patch_stats():
                self.slot.task = asyncio.ensure_future(
                    _run_chat(self.state, self.slot, text, **arguments)
                )
                await finished(self.slot.task, "the chat turn completing")
                await self._retire_follow_ups()
        finally:
            for person in people:
                await _drain(person)

    async def _retire_follow_ups(self) -> None:
        """Cancel each turn the scripted one started behind it as it ended.

        A refused call queues an automatic recovery turn, which the turn's end starts at
        once. Left running, it streams this script again and still holds the chat when
        the test's next turn starts, so that turn's text goes into it rather than opening
        a turn of its own, by however far the recovery got.
        """
        while (task := self.slot.task) is not None and not task.done():
            await _drain(task)

    @staticmethod
    def _requests(script: tuple[Any, ...]) -> list[str]:
        return [str(item.request_id) for item in script if isinstance(item, LLMEvent)]

    async def _answer(self, request: str, answers: Answers) -> None:
        """Answer each card *request* draws, until cancelled; one future per card."""
        futures, settled = self.slot._approval_futures, None
        given = answers if isinstance(answers, tuple) else (answers,)
        for answer in itertools.chain(given, itertools.repeat("rejected")):
            await async_wait_until(
                lambda: futures.get(request) not in (None, settled),
                describe=lambda: f"request {request!r} drew no further card",
            )
            settled = futures[request]
            said = answer() if callable(answer) else answer
            if settled.done() or said == NOBODY:
                continue
            if said == FOR_THE_SESSION:
                session_approvals.note_session_yes(settled)
            settled.set_result("approved" if said == FOR_THE_SESSION else said)

    @property
    def drawn(self) -> list[dict[str, Any]]:
        """Each card the chat drew, in order."""
        return [json.loads(row["cls"]) for row in _permission_rows(self.slot)]

    @property
    def cards(self) -> dict[str, dict[str, Any]]:
        """The last card of each request."""
        return {card["request_id"]: card for card in self.drawn}

    @property
    def approvals(self) -> dict[str, frozenset[str]]:
        """Each approved request, with the deny-rule keys the transport was told to waive."""
        return {
            str(call.args[0]): call.kwargs.get("deny_waivers", frozenset())
            for call in self.client.approve_tool.await_args_list
        }

    @property
    def approved(self) -> list[str]:
        return list(self.approvals)


@pytest.fixture
def chat_of(tmp_path, monkeypatch):
    """Build a :class:`Chat` of a kind on a mode; ``deny_rules=False`` for an open gate."""
    from kiro_crew import members

    monkeypatch.setattr("kiro_crew.security.pinned_builtin_command_ids_for_snapshot", lambda: set())
    monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr(
        "kiro_crew.security.deny_gate._emit_deny_exception_event", lambda *_a, **_k: True
    )
    keystone_with_builtins_on(monkeypatch)
    soft_confirm.reset_cache()
    lent = contextlib.ExitStack()

    def _build(kind: Kind, mode: str, *, deny_rules: bool = True) -> Chat:
        builder = _deny_rules_gate() if deny_rules else _context_builder()
        state, client = _runner_state(tmp_path, context_builder=builder)
        client.agent_turn_pending = MagicMock(return_value=kind.job_wake)
        client.client = None
        for hook in ("note_user_message", "set_mcp_consent_hook", "set_mcp_report_changed_hook"):
            setattr(client, hook, MagicMock())
        slot = _make_slot(kind.key, trust=mode == "trust" and not kind.routine)
        if kind.routine:
            job = "auto" if mode == "trust" else ""
            lent.enter_context(run_mode.lent_to_chat(kind.key, "job1", lambda: job))
        slot._others_wrote = slot._wake_foreign_wrote = kind.restored
        slot._slack_linked = kind.slack_mirrored
        slot.background = kind.background
        slot.muted = slot.muted or kind.background
        state._slots[slot.key] = slot
        if mode == "yolo":
            state.enable_yolo()
        if kind.crewmate_worker:
            monkeypatch.setattr(
                members, "is_crewmate_worker_session", lambda key: kind.key in str(key)
            )
        if kind.job_wake:
            monkeypatch.setattr(bt, "provider_session", lambda _client: ("sid-1", bt.BACKEND_KAS))
            monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
        chat = Chat(kind, state, client, slot)
        log = MagicMock()
        log.log_tool_invocation.side_effect = lambda **row: chat.audit.append(row)
        monkeypatch.setattr("kiro_crew.dashboard.chat_runner.sel", lambda: log)
        return chat

    with lent:
        yield _build
    soft_confirm.reset_cache()


@pytest.mark.asyncio
async def test_a_turn_with_a_refused_call_ends_with_the_chat_idle(chat_of):
    """The harness's own: the recovery turn the refusal queued does not outlive ``turn``.

    Running on, it held the chat when the test's next turn started, so how far it had
    got decided whether that turn opened at all.
    """
    chat = chat_of(Kind("chat", {}), "trust")
    await chat.turn(shell(1, CHMOD), _turn_actor="app")
    assert chat.slot.task is None or chat.slot.task.done()


# ── Row 1: an ordinary call, a browser script, a first AWS use ──


@every_kind
@both_modes
@pytest.mark.asyncio
async def test_an_ordinary_call_and_a_browser_script_ask_nobody(chat_of, kind, mode):
    chat = chat_of(kind, mode)
    session = effective_session_key(chat.slot)
    browser: list[bool] = []
    wakes: list[bool] = []

    def _during_the_turn() -> None:
        browser.extend(
            browser_card_ask.trusts_all_tools(chat.state, session, op)
            for op in sorted(browser_card_ask.OPS)
        )
        wakes.append(chat.slot._turn_job_wake)

    await chat.turn(_edit(1), _during_the_turn)

    assert chat.cards == {}
    assert chat.approved == ["req-1"]
    assert browser and all(browser)
    # The gateway read the turn as a job's wake exactly where the kind is one.
    assert wakes == [kind.job_wake]


@pytest.mark.asyncio
async def test_a_routine_on_normal_asks_before_every_call(chat_of):
    """Its Trust is :data:`ROUTINE` under ``trust`` in every other row, and YOLO is the same."""
    chat = chat_of(ROUTINE, NORMAL)
    session = effective_session_key(chat.slot)
    browser: list[bool] = []
    await chat.turn(
        _edit(1),
        lambda: browser.extend(
            browser_card_ask.trusts_all_tools(chat.state, session, op)
            for op in sorted(browser_card_ask.OPS)
        ),
        shell(2, CHMOD),
        answers={"req-1": "approved", "req-2": "approved"},
    )
    assert list(chat.cards) == ["req-1", "req-2"]
    assert browser and not any(browser)
    assert not chat.slot._trust


@both_modes
@pytest.mark.asyncio
async def test_a_message_on_an_apps_connection_takes_neither_mode(chat_of, mode):
    """The card mark its queue entry carries (``session_deliver.webhook(untrusted=True)``)."""
    chat = chat_of(WEBHOOK_MESSAGE, mode)
    await chat.turn(_edit(1), _card_origin=True)
    assert list(chat.cards) == ["req-1"]
    assert chat.approved == []


@pytest.mark.parametrize("kind", [TERMINAL_RUN, CARD_RESULT], ids=lambda kind: kind.name)
@pytest.mark.asyncio
async def test_a_finished_terminal_command_approves_nothing_in_a_chat_on_neither_mode(
    chat_of, kind
):
    """Nor does a change card's outcome: the gateway's turn has no person's yes."""
    chat = chat_of(kind, NORMAL)
    await chat.turn(_edit(1), answers={"req-1": "rejected"})
    assert list(chat.cards) == ["req-1"]
    assert chat.approved == []


@every_kind
@both_modes
@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home", "fake_aws")
@pytest.mark.skipif(os.name != "posix", reason="no masked child exists on Windows")
async def test_a_first_aws_use_asks_nobody_and_confirms_this_chat_alone(
    chat_of, tmp_path, monkeypatch, kind, mode
):
    """The card is not drawn, the audit row names the mode, and a chat on neither mode
    still asks its own person for the same account and role."""
    log = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    chat = chat_of(kind, mode, deny_rules=False)
    session = effective_session_key(chat.slot)
    event, options = event_from_wire(with_options=True)

    await chat.turn(event)

    assert chat.cards == {}
    assert chat.approved == [str(event.request_id)]
    # The transport records that approval, and the tool's own answer spends it.
    transport, _sent = _transport(tmp_path / "harness", session=session)
    _hand_to_transport(transport, event, options)
    assert await transport.approve_tool(42) is True
    assert (await access.answer(session, ARGS))["ok"] is True
    resources = log.log_api_access.call_args.kwargs["resources"]
    assert resources.endswith(f" confirmed_by={mode}")
    assert aws_state.confirmed_in(KEY, session) == session

    chat.state.disable_yolo()
    other = chat_of(Kind("another_chat", _TYPED, key="chat-8"), NORMAL, deny_rules=False)
    again = event_from_wire(call_id="call-2")
    await other.turn(again)

    assert other.cards[str(again.request_id)]["aws_first_use"] == "1"
    assert other.approved == []


# ── Row 2: a dangerous cloud command ──


@every_kind
@both_modes
@pytest.mark.asyncio
async def test_a_dangerous_cloud_command_asks_once_a_service_under_trust_only(chat_of, kind, mode):
    chat = chat_of(kind, mode, deny_rules=False)

    await chat.turn(
        shell(1, EC2_ONE), shell(2, EC2_TWO), shell(3, S3_ONE), answers={"req-1": FOR_THE_SESSION}
    )

    if mode == "yolo":
        assert chat.cards == {}
        assert chat.approved == ["req-1", "req-2", "req-3"]
        return
    assert {request: card[CARD_META_KEY] for request, card in chat.cards.items()} == {
        "req-1": "aws ec2",
        "req-3": "aws s3",
    }
    assert chat.approved == ["req-1", "req-2"]
    assert kinds_of(chat.slot) == {"cloud:aws ec2"}


@pytest.mark.asyncio
async def test_a_yes_to_a_cloud_command_lasts_for_the_chats_later_turns(chat_of):
    chat = chat_of(OWNER_CHAT, "trust", deny_rules=False)
    await chat.turn(shell(1, EC2_ONE), answers={"req-1": FOR_THE_SESSION})
    await chat.turn(shell(2, EC2_TWO))
    assert list(chat.cards) == ["req-1"]
    assert chat.approved == ["req-1", "req-2"]


@pytest.mark.asyncio
async def test_a_plain_yes_to_a_cloud_command_covers_that_one_call(chat_of):
    """An answer that did not say the session (``session_approvals.note_session_yes``): a
    saved Always allow's, a Trust press's, an app's, a relayed pane's."""
    chat = chat_of(OWNER_CHAT, "trust", deny_rules=False)
    await chat.turn(shell(1, EC2_ONE), shell(2, EC2_TWO), answers={"req-1": "approved"})
    assert list(chat.cards) == ["req-1", "req-2"]
    assert chat.approved == ["req-1"]
    assert kinds_of(chat.slot) == frozenset()


@pytest.mark.parametrize("while_drawn", [False, True], ids=["waiting", "being_drawn"])
@pytest.mark.parametrize(
    ("command", "kind"),
    [(EC2_ONE, "cloud:aws ec2"), (CHMOD, "deny:permissions")],
    ids=["cloud", "deny_rule"],
)
@pytest.mark.asyncio
async def test_a_yes_on_another_card_answers_the_same_question_in_the_chat(
    chat_of, monkeypatch, command, kind, while_drawn
):
    """It is no press on this card: the record says the session answered, and no program
    is kept as one a person approved."""
    from kiro_crew.dashboard import chat_runner, crew_api_chat_events

    chat = chat_of(OWNER_CHAT, "trust")
    pins = MagicMock()
    monkeypatch.setattr(chat_runner, "pin_human_approval", pins)

    def _a_sub_agents_card_is_answered(*_card: Any) -> str:
        session_approvals.remember(chat.slot, [kind])
        return "rejected"  # Too late: the card is settled.

    answers: dict[str, Any] = {"req-1": NOBODY}
    if while_drawn:
        monkeypatch.setattr(crew_api_chat_events, "approval_raised", _a_sub_agents_card_is_answered)
    else:
        answers["req-1"] = _a_sub_agents_card_is_answered
    # Only the cloud command's own rule is off: its card is the soft-confirm one.
    if command == EC2_ONE:
        chat.state.context_builder = _context_builder()
    await chat.turn(shell(1, command), answers=answers)
    assert len(chat.drawn) == 1 and chat.approved == ["req-1"]
    pins.assert_not_called()
    row = [row for row in chat.audit if row.get("request_id") == "req-1"][-1]
    assert row["outcome"] == "auto_approved"
    said = row["metadata"]
    assert "session" in (said.get("reason"), said.get("answered_by"))


@pytest.mark.parametrize("held", ["deny_rule", "limit"])
@pytest.mark.asyncio
async def test_a_chat_back_on_normal_asks_again_for_what_a_yes_covered(chat_of, monkeypatch, held):
    if held == "limit":
        _hold_limits(monkeypatch)
    chat = chat_of(OWNER_CHAT, NORMAL, deny_rules=held == "deny_rule")
    chat.slot._session_approvals = {"deny:permissions", f"limit:{_LIMIT_A}"}
    chat.slot._trust_reads = True  # An ordinary read draws no card, so the limit is why.
    await chat.turn(shell(1, CHMOD if held == "deny_rule" else "ls"))
    assert list(chat.cards) == ["req-1"] and chat.approved == []


@pytest.mark.asyncio
async def test_a_chat_back_on_normal_still_says_what_cannot_be_undone(chat_of):
    """The session's yes is Trust's: on Normal the card asks again, with its warning."""
    chat = chat_of(OWNER_CHAT, "normal", deny_rules=False)
    chat.slot._session_approvals = {"cloud:aws ec2"}
    await chat.turn(shell(1, EC2_ONE))
    card = chat.cards["req-1"]
    assert card["soft_confirm"] and card["soft_confirm_why"]
    assert CARD_META_KEY not in card


@pytest.mark.asyncio
async def test_a_cloud_command_a_deny_rule_also_refuses_asks_one_question(chat_of):
    """One card, whose yes covers the rule's family and the cloud service alike, and which
    names both: a yes is remembered for no scope its button left out."""
    chat = chat_of(OWNER_CHAT, "trust")
    await chat.turn(shell(1, EC2_ONE), shell(2, EC2_TWO), answers={"req-1": DENY_OVERRIDE_SESSION})
    assert list(chat.cards) == ["req-1"]
    assert chat.cards["req-1"][SESSION_ONLY_META_KEY] == "1\naws ec2"
    # It says the command cannot be undone, as the cloud command's own card does.
    assert chat.cards["req-1"]["deny_override_irreversible"]
    assert chat.approved == ["req-1", "req-2"]
    assert kinds_of(chat.slot) == {"deny:cloud", "cloud:aws ec2"}


@pytest.mark.parametrize(
    ("command", "saved"),
    [(EC2_ONE, "exact"), (EC2_ONE, "root"), (EC2_ONE, "rule"), (f"{EC2_ONE} && {EC2_TWO}", "root")],
    ids=["exact", "root", "rule", "one_of_two_commands"],
)
@pytest.mark.asyncio
async def test_a_yes_that_saved_an_always_allow_covers_that_one_call(
    chat_of, monkeypatch, command, saved
):
    """What the owner saved is their standing answer: the service itself still asks."""
    from kiro_crew import hooks

    chat = chat_of(OWNER_CHAT, "trust", deny_rules=False)
    keystone = hooks.load_denied_commands_state()
    row = soft_confirm.matching_hits(EC2_ONE)[0].row.id
    words = "aws ec2 terminate-instances" if saved == "root" else EC2_ONE
    settings = (
        {soft_confirm.OFF_IDS_KEY: [row]}
        if saved == "rule"
        else {soft_confirm.ALLOWS_KEY: [soft_confirm.allow_for(saved, row, words)]}
    )
    # Always allow writes Settings while the card waits, then approves the call.
    monkeypatch.setattr(
        hooks,
        "load_denied_commands_state",
        lambda: {**keystone, **(settings if chat.drawn else {})},
    )

    await chat.turn(shell(1, command), shell(2, EC2_TWO), answers={"req-1": "approved"})

    assert kinds_of(chat.slot) == frozenset()
    if saved == "rule":
        # The whole row is off, and it covers the second command too.
        assert chat.approved == ["req-1", "req-2"]
        return
    assert chat.approved == ["req-1"]
    assert chat.cards["req-2"][CARD_META_KEY] == "aws ec2"


@pytest.mark.asyncio
async def test_a_yes_keeps_each_service_the_card_named_whatever_another_card_allowed(chat_of):
    """A sub-agent's card allowed one of them while this one waited."""
    chat = chat_of(OWNER_CHAT, "trust", deny_rules=False)

    def _after_another_cards_yes() -> str:
        session_approvals.remember(chat.slot, ["cloud:aws ec2"])
        return FOR_THE_SESSION

    await chat.turn(shell(1, f"{S3_ONE} && {EC2_ONE}"), answers={"req-1": _after_another_cards_yes})
    assert chat.approved == ["req-1"]
    assert kinds_of(chat.slot) == {"cloud:aws ec2", "cloud:aws s3"}


@pytest.mark.asyncio
async def test_a_turn_no_mode_answers_for_still_says_what_cannot_be_undone(chat_of):
    """The session's earlier yes does not count there, so the card says why it asks."""
    chat = chat_of(OWNER_CHAT, "trust", deny_rules=False)
    chat.slot._session_approvals = {"cloud:aws ec2"}
    await chat.turn(shell(1, EC2_ONE), _card_origin=True)
    card = chat.cards["req-1"]
    assert card["soft_confirm"] and card["soft_confirm_why"]
    assert CARD_META_KEY not in card


# ── Row 3: a command an unlocked deny rule refuses ──


@every_kind
@both_modes
@pytest.mark.asyncio
async def test_a_denied_command_asks_once_a_family_under_trust_only(chat_of, kind, mode):
    """Under Trust the one yes is for the session, and covers another rule of the family."""
    chat = chat_of(kind, mode)

    await chat.turn(
        shell(1, CHMOD),
        shell(2, CHMOD_ETC),
        shell(3, TEARDOWN),
        answers={"req-1": DENY_OVERRIDE_SESSION},
    )

    if mode == "yolo":
        assert chat.cards == {}
        assert chat.approved == ["req-1", "req-2", "req-3"]
        assert chat.approvals.get("req-3") == {TEARDOWN_KEY}
        return
    assert {request: card[DENY_OVERRIDE_META_KEY] for request, card in chat.cards.items()} == {
        "req-1": CHMOD_KEY,
        "req-3": TEARDOWN_KEY,
    }
    for card in chat.cards.values():
        assert card[SESSION_ONLY_META_KEY] == "1"
        assert ONCE_ONLY_META_KEY not in card
    assert chat.approved == ["req-1", "req-2"]
    assert CHMOD_ETC_KEY in chat.approvals["req-2"]
    assert kinds_of(chat.slot) == {"deny:permissions"}


@pytest.mark.asyncio
async def test_a_rule_a_policy_holds_offers_a_yes_to_that_rule_alone(chat_of, monkeypatch):
    """The card says so, and the next rule of its family asks for itself."""
    from kiro_crew.security import deny_scope

    monkeypatch.setattr(
        deny_scope,
        "policy_min_stop",
        lambda rule: "yolo" if rule == "local-destructive-chmod-777" else "normal",
    )
    chat = chat_of(OWNER_CHAT, "trust")
    await chat.turn(shell(1, CHMOD), shell(2, CHMOD_ETC), answers={"req-1": DENY_OVERRIDE_SESSION})
    assert {request: card[SESSION_ONLY_META_KEY] for request, card in chat.cards.items()} == {
        "req-1": "rule",
        "req-2": "1",
    }
    assert kinds_of(chat.slot) == {"deny-rule:local-destructive-chmod-777"}


@pytest.mark.asyncio
async def test_a_stale_cards_allow_once_covers_that_one_call(chat_of):
    chat = chat_of(OWNER_CHAT, "trust")
    await chat.turn(shell(1, CHMOD), shell(2, CHMOD_ETC), answers={"req-1": DENY_OVERRIDE_ONCE})
    assert list(chat.cards) == ["req-1", "req-2"]
    assert chat.approved == ["req-1"]
    assert kinds_of(chat.slot) == frozenset()


@pytest.mark.asyncio
async def test_yolo_passes_a_rule_the_file_holds_at_the_yolo_stop(chat_of, monkeypatch):
    chat = chat_of(OWNER_CHAT, "yolo")
    keystone_with_builtins_on(monkeypatch, scope={"local-destructive-chmod-777": "yolo"})
    await chat.turn(shell(1, CHMOD))
    assert chat.cards == {}
    assert chat.approvals.get("req-1") == {CHMOD_KEY}


@every_kind
@pytest.mark.asyncio
async def test_yolo_passes_every_rule_one_command_breaks(chat_of, kind):
    chat = chat_of(kind, "yolo")
    await chat.turn(shell(1, f"{CHMOD} && {TEARDOWN}"))
    assert chat.cards == {}
    assert chat.approvals.get("req-1") == {CHMOD_KEY, TEARDOWN_KEY}


@pytest.mark.asyncio
async def test_yolo_passes_however_many_rules_one_command_breaks(chat_of):
    chat = chat_of(OWNER_CHAT, "yolo")
    keys = [
        rule.pattern
        for rule in security.BUILTIN_DENIED_RULES
        if deny_scope.rule_stop(rule.pattern) == "trust" and key_may_be_overridden(rule.pattern)
    ][:12]
    chat.state.context_builder = _scripted_gate(keys)
    await chat.turn(shell(1, "a command that breaks them all"))
    assert chat.cards == {}
    assert len(keys) == 12 and chat.approvals.get("req-1") == set(keys)


@pytest.mark.parametrize("held_first", [False, True], ids=["held_last", "held_first"])
@pytest.mark.asyncio
async def test_a_command_under_yolo_that_also_breaks_a_held_rule_asks_for_that_one(
    chat_of, held_first
):
    """Whichever of the two rules the gate names first, the person is asked about the held
    one alone, and their yes runs the command."""
    chat = chat_of(OWNER_CHAT, "yolo")
    keys = [MKFS_KEY, CHMOD_KEY] if held_first else [CHMOD_KEY, MKFS_KEY]
    chat.state.context_builder = _scripted_gate(keys)
    await chat.turn(shell(1, f"{CHMOD} && {MKFS}"), answers={"req-1": DENY_OVERRIDE_ONCE})
    assert chat.cards["req-1"][DENY_OVERRIDE_META_KEY] == MKFS_KEY
    assert chat.approvals.get("req-1") == {CHMOD_KEY, MKFS_KEY}


@pytest.mark.parametrize("command", [CHMOD, f"{CHMOD} && {MKFS}"], ids=["yolo", "person"])
@pytest.mark.asyncio
async def test_a_job_ends_with_a_timed_yolo_only_when_yolo_alone_let_its_call_run(chat_of, command):
    """A call that also breaks a held rule is the person's yes, so its job outlives the
    grant (``background_tasks.note_timed_grant_call``)."""
    chat = chat_of(OWNER_CHAT, "yolo")
    chat.state.context_builder = _scripted_gate([CHMOD_KEY] + [MKFS_KEY] * (MKFS in command))
    await chat.turn(shell(1, command), answers={"req-1": DENY_OVERRIDE_ONCE})
    assert chat.approved == ["req-1"]
    assert ("call-1" in dash_bt._GRANT_CALLS) is (MKFS not in command)


@pytest.mark.parametrize(
    ("keys", "kinds"),
    [
        ((CHMOD_KEY, TEARDOWN_KEY), {"deny:permissions", "deny:cloud"}),
        ((MKFS_KEY, CHMOD_KEY), {"deny:permissions"}),
    ],
    ids=["two_families", "held_and_unlocked"],
)
@pytest.mark.asyncio
async def test_a_command_under_trust_asks_for_each_rule_that_needs_its_own_yes(
    chat_of, keys, kinds
):
    chat = chat_of(OWNER_CHAT, "trust")
    chat.state.context_builder = _scripted_gate(list(keys))
    twice = (DENY_OVERRIDE_SESSION, DENY_OVERRIDE_SESSION)
    await chat.turn(shell(1, "a && b"), answers={"req-1": twice})
    assert [card[DENY_OVERRIDE_META_KEY] for card in chat.drawn] == list(keys)
    assert chat.approvals.get("req-1") == set(keys)
    assert kinds_of(chat.slot) == kinds


@pytest.mark.parametrize("before", ["trust", NORMAL])
@pytest.mark.asyncio
async def test_a_second_broken_rule_meets_the_yolo_turned_on_while_the_card_waited(chat_of, before):
    """The first card asked about a dangerous cloud command too, which only a person may
    answer under Trust. Once it is answered, YOLO decides the rest."""
    chat = chat_of(OWNER_CHAT, before)

    def _yolo_is_turned_on() -> str:
        chat.state.enable_yolo()
        return DENY_OVERRIDE_ONCE

    await chat.turn(shell(1, f"{EC2_ONE} && {CHMOD}"), answers={"req-1": _yolo_is_turned_on})
    assert len(chat.drawn) == 1
    assert chat.approved == ["req-1"]


@pytest.mark.asyncio
async def test_a_second_broken_rule_the_session_already_allows_draws_no_card(chat_of):
    chat = chat_of(OWNER_CHAT, "trust")
    chat.slot._session_approvals = {"deny:permissions"}
    await chat.turn(shell(1, f"{EC2_ONE} && {CHMOD}"), answers={"req-1": DENY_OVERRIDE_SESSION})
    assert len(chat.drawn) == 1
    assert chat.approved == ["req-1"]


# ── Row 4: a held Bot limit ──


def _hold_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """A moved Bot's record: its shell limit covers ``ls`` and ``cat``, another ``make``."""

    def _held_for(event: Any, **_where: Any) -> list[str]:
        command = json.loads(event.tool_input or "{}").get("command", "")
        return [_LIMIT_B if command.startswith("make") else _LIMIT_A]

    monkeypatch.setattr(mate_held_rules, "held_for", _held_for)


@every_kind
@both_modes
@pytest.mark.asyncio
async def test_a_held_bot_limit_asks_once_a_limit_under_trust_only(
    chat_of, monkeypatch, kind, mode
):
    _hold_limits(monkeypatch)
    chat = chat_of(kind, mode, deny_rules=False)

    await chat.turn(
        shell(1, "ls"), shell(2, "cat notes"), shell(3, "make"), answers={"req-1": FOR_THE_SESSION}
    )

    if mode == "yolo":
        assert chat.cards == {}
        assert chat.approved == ["req-1", "req-2", "req-3"]
        return
    assert {request: card[CARD_META_KEY] for request, card in chat.cards.items()} == {
        "req-1": f"1\nlimit:{_LIMIT_A}",
        "req-3": f"1\nlimit:{_LIMIT_B}",
    }
    # Its yes is the session's one answer: no other standing grant shares the card.
    offers = {"is_read_only", "trust_grantable", "trust_command_grantable", "trust_base_grantable"}
    assert not any(offers & card.keys() for card in chat.drawn)
    assert chat.approved == ["req-1", "req-2"]
    assert kinds_of(chat.slot) == {f"limit:{_LIMIT_A}"}


@pytest.mark.asyncio
async def test_a_cloud_command_a_bot_limit_also_holds_names_both(chat_of, monkeypatch):
    _hold_limits(monkeypatch)
    chat = chat_of(OWNER_CHAT, "trust", deny_rules=False)
    await chat.turn(shell(1, EC2_ONE), shell(2, EC2_TWO), answers={"req-1": FOR_THE_SESSION})
    assert list(chat.cards) == ["req-1"]
    assert chat.cards["req-1"][CARD_META_KEY] == f"aws ec2\nlimit:{_LIMIT_A}"
    assert kinds_of(chat.slot) == {"cloud:aws ec2", f"limit:{_LIMIT_A}"}


@pytest.mark.asyncio
async def test_turning_trust_on_leaves_a_waiting_bot_limit_card_open(chat_of, monkeypatch):
    """Trust would have drawn that card itself, so its sweep of waiting cards passes it by."""
    from kiro_crew.dashboard import chat_handlers

    _hold_limits(monkeypatch)
    chat = chat_of(OWNER_CHAT, NORMAL, deny_rules=False)

    def _trust_is_turned_on() -> str:
        chat_handlers._sweep_pending_approvals(chat.state, chat.slot, "trust", lambda c: c)
        return "rejected"

    await chat.turn(shell(1, "ls"), answers={"req-1": _trust_is_turned_on})
    assert list(chat.cards) == ["req-1"] and chat.approved == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home", "fake_aws")
@pytest.mark.skipif(os.name != "posix", reason="no masked child exists on Windows")
async def test_a_yes_to_a_bot_limit_confirms_no_aws_role_for_the_other_chats(
    chat_of, tmp_path, monkeypatch
):
    """The card named the limit alone. Trust confirmed the account and role, for this chat."""
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: [_LIMIT_A])
    chat = chat_of(OWNER_CHAT, "trust", deny_rules=False)
    session = effective_session_key(chat.slot)
    event, options = event_from_wire(with_options=True)
    await chat.turn(event, answers={str(event.request_id): FOR_THE_SESSION})
    assert chat.cards[str(event.request_id)][CARD_META_KEY] == f"1\nlimit:{_LIMIT_A}"

    transport, _sent = _transport(tmp_path / "harness", session=session)
    _hand_to_transport(transport, event, options)
    assert await transport.approve_tool(42) is True
    assert (await access.answer(session, ARGS))["ok"] is True
    assert aws_state.confirmed_in(KEY, session) == session
    assert not aws_state.confirmed_in(KEY, "dashboard:another-chat")


@pytest.mark.parametrize(
    ("command", "limit", "allowed", "asks"),
    [
        ("make", False, (), False),
        ("make", True, (), True),
        ("make", True, (f"limit:{_LIMIT_B}",), False),
        (CHMOD, False, (), True),
        (CHMOD, False, ("deny:permissions",), False),
        (EC2_ONE, False, (), True),
        (EC2_ONE, False, ("cloud:aws ec2",), False),
    ],
)
@pytest.mark.asyncio
async def test_a_call_yolo_passes_records_what_trust_would_say(
    chat_of, monkeypatch, command, limit, allowed, asks
):
    """Its background job stops when that YOLO ends only when Trust would have asked."""
    chat = chat_of(OWNER_CHAT, "yolo", deny_rules=command == CHMOD)
    if limit:
        _hold_limits(monkeypatch)
    chat.slot._session_approvals = set(allowed)
    monkeypatch.setattr(dash_bt, "_timed_for", lambda _session: True)
    await chat.turn(shell(1, command))
    assert chat.cards == {} and chat.approved == ["req-1"]
    assert "call-1" in dash_bt._GRANT_CALLS
    assert dash_bt.grant_end.trusts_call("call-1") is not asks


@pytest.mark.parametrize("asks", [True, False])
@pytest.mark.asyncio
async def test_every_rule_a_call_breaks_counts_for_what_trust_would_say(chat_of, monkeypatch, asks):
    """The gate names one rule at a time: the first is Trust's to pass, the second may not be."""
    chat = chat_of(OWNER_CHAT, "yolo")
    scope = {"local-destructive-chmod-777": "normal"}
    if not asks:
        chat.slot._session_approvals = {"deny:cloud"}
    keystone_with_builtins_on(monkeypatch, scope=scope)
    chat.state.context_builder = _scripted_gate([CHMOD_KEY, TEARDOWN_KEY])
    await chat.turn(shell(1, "a && b"))
    assert chat.approvals.get("req-1") == {CHMOD_KEY, TEARDOWN_KEY}
    assert dash_bt.grant_end.trusts_call("call-1") is not asks


@pytest.mark.parametrize(("command", "noted"), [("make", False), (EC2_ONE, True)])
@pytest.mark.asyncio
async def test_a_timed_yolo_over_a_chat_on_trust_is_noted_for_what_trust_asks_about(
    chat_of, monkeypatch, command, noted
):
    chat = chat_of(OWNER_CHAT, "yolo", deny_rules=False)
    chat.slot._trust = True
    monkeypatch.setattr(dash_bt, "_timed_for", lambda _session: True)
    await chat.turn(shell(1, command))
    assert chat.cards == {} and chat.approved == ["req-1"]
    assert ("call-1" in dash_bt._GRANT_CALLS) is noted


@pytest.mark.parametrize(
    ("command", "stop", "now", "asks"),
    [
        ("make", "trust", "trust", False),
        (EC2_ONE, "trust", "trust", True),
        (CHMOD, "trust", "trust", True),
        (CHMOD, "normal", "normal", False),
        (CHMOD, "normal", "trust", True),
    ],
)
@pytest.mark.asyncio
async def test_a_waiting_card_a_yolo_answers_records_what_trust_would_say(
    chat_of, monkeypatch, command, stop, now, asks
):
    """*now*: the rule's stop as saved when the YOLO is switched on."""
    from kiro_crew.dashboard import chat_handlers

    chat = chat_of(OWNER_CHAT, NORMAL, deny_rules=command == CHMOD)
    rule = "local-destructive-chmod-777"
    keystone_with_builtins_on(monkeypatch, scope={rule: stop})

    def _yolo_is_turned_on() -> str:
        chat.state.enable_yolo()
        keystone_with_builtins_on(monkeypatch, scope={rule: now})
        stops = deny_scope.rule_stops_now()
        chat_handlers._sweep_pending_approvals(chat.state, chat.slot, "yolo", lambda c: c, stops)
        return "rejected"

    await chat.turn(shell(1, command), answers={"req-1": _yolo_is_turned_on})
    assert list(chat.cards) == ["req-1"] and chat.approved == ["req-1"]
    assert dash_bt.grant_end.trusts_call("call-1") is not asks


# ── Row 5: a rule held for a person ──


async def _asks_on_every_call(chat: Chat, command: str, key: str) -> None:
    """Two calls of *command*, each answered for the session: each asks, neither is kept."""
    session = {f"req-{n}": DENY_OVERRIDE_SESSION for n in (1, 2)}
    await chat.turn(shell(1, command), shell(2, command), answers=session)
    assert list(chat.cards) == ["req-1", "req-2"]
    for card in chat.cards.values():
        assert card[DENY_OVERRIDE_META_KEY] == key
        assert card[ONCE_ONLY_META_KEY] == "1"
        assert SESSION_ONLY_META_KEY not in card
    assert chat.approved == ["req-1", "req-2"]
    assert chat.approvals.get("req-2") == {key}
    assert chat.slot._deny_waivers == set()
    assert kinds_of(chat.slot) == frozenset()


@every_kind
@both_modes
@pytest.mark.asyncio
async def test_a_rule_held_for_a_person_asks_on_every_call(chat_of, kind, mode):
    await _asks_on_every_call(chat_of(kind, mode), MKFS, MKFS_KEY)


@pytest.mark.parametrize(
    ("command", "key"),
    [(PUSH_MAIN, PUSH_MAIN_KEY), (DEV_TCP, DEV_TCP_KEY)],
    ids=["protected_push", "reverse_shell"],
)
@both_modes
@pytest.mark.asyncio
async def test_a_protected_push_and_a_reverse_shell_are_held_too(chat_of, mode, command, key):
    await _asks_on_every_call(chat_of(OWNER_CHAT, mode), command, key)


@both_modes
@pytest.mark.asyncio
async def test_a_held_rule_allowed_for_the_session_in_normal_asks_again_under_a_mode(chat_of, mode):
    chat = chat_of(OWNER_CHAT, NORMAL)
    await chat.turn(shell(1, MKFS), answers={"req-1": DENY_OVERRIDE_SESSION})
    assert chat.slot._deny_waivers == {MKFS_KEY}
    if mode == "yolo":
        chat.state.enable_yolo()
    chat.slot._trust = mode == "trust"
    await chat.turn(shell(2, MKFS))
    assert list(chat.cards) == ["req-1", "req-2"]


# ── A Bot's job wake: a card no mode answered has nobody to answer it ──

BOT_JOB_WAKE = Kind("bot_job_wake", _JOB_WAKE, key="member-alice", restored=True)
BOT_WORKER_JOB_WAKE = Kind(
    "bot_worker_job_wake", _JOB_WAKE, key="chat-3", restored=True, crewmate_worker=True
)
every_bot_wake = pytest.mark.parametrize(
    "kind", [BOT_JOB_WAKE, BOT_WORKER_JOB_WAKE], ids=lambda kind: kind.name
)


@every_bot_wake
@both_modes
@pytest.mark.asyncio
async def test_a_bots_job_wake_declines_unasked_only_what_no_mode_answered(chat_of, kind, mode):
    chat = chat_of(kind, mode)
    await chat.turn(_edit(1), shell(2, CHMOD))
    if mode == "yolo":
        assert chat.cards == {}
        assert chat.approved == ["req-1", "req-2"]
        return
    assert chat.approved == ["req-1"]
    assert chat.cards["req-2"]["resolved"] == "rejected"
    # The owner answers the same kind on a turn they typed: the next wake runs it.
    chat.client.agent_turn_pending.return_value = False
    await chat.turn(shell(3, CHMOD), answers={"req-3": DENY_OVERRIDE_SESSION}, **_AS_TYPED)
    chat.client.agent_turn_pending.return_value = True
    await chat.turn(shell(4, CHMOD_ETC))
    assert chat.approved == ["req-1", "req-3", "req-4"]


@every_bot_wake
@both_modes
@pytest.mark.asyncio
async def test_a_bots_job_wake_still_asks_nobody_for_a_held_rule(chat_of, kind, mode):
    chat = chat_of(kind, mode)
    await chat.turn(shell(1, MKFS))
    assert chat.cards["req-1"]["resolved"] == "rejected"
    assert chat.approved == []


# ── A background session a cron opened: a card no mode answered has nobody to see it ──

#: A script cron's ``send_to_session`` into the session its ``open_session`` minted.
BACKGROUND = Kind("background_session", {"_turn_actor": "cron"}, key="chat-bg", background=True)


def _background_declines(chat: Chat) -> int:
    """How many cards the background session declined unasked, by their transcript notice."""
    from kiro_crew.dashboard import background_slots
    from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY

    return sum(
        message.get("content") == background_slots.DECLINE_NOTICE
        and (message.get("meta") or {}).get(HOST_DECLINE_CAUSE_META_KEY)
        == background_slots.DENY_CAUSE_BACKGROUND_NO_ASKER
        for message in chat.slot.messages
    )


@both_modes
@pytest.mark.asyncio
async def test_a_background_session_declines_unasked_only_what_no_mode_answered(chat_of, mode):
    chat = chat_of(BACKGROUND, mode)
    await chat.turn(_edit(1), shell(2, CHMOD))
    if mode == "yolo":
        assert (chat.cards, chat.approved, _background_declines(chat)) == (
            {},
            ["req-1", "req-2"],
            0,
        )
        return
    assert chat.approved == ["req-1"]
    assert (chat.cards["req-2"]["resolved"], _background_declines(chat)) == ("rejected", 1)


@both_modes
@pytest.mark.asyncio
async def test_a_background_session_still_asks_nobody_for_a_held_rule(chat_of, mode):
    chat = chat_of(BACKGROUND, mode)
    await chat.turn(shell(1, MKFS))
    assert (chat.cards["req-1"]["resolved"], chat.approved) == ("rejected", [])
    assert _background_declines(chat) == 1


@both_modes
@pytest.mark.asyncio
async def test_a_background_sessions_dangerous_cloud_command_runs_only_under_yolo(
    chat_of, monkeypatch, mode
):
    """Trust's once-a-service card has nobody to answer it, so the call is declined."""
    log = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    chat = chat_of(BACKGROUND, mode, deny_rules=False)
    await chat.turn(shell(1, EC2_ONE))
    unattended_rows = [
        call
        for call in log.log_tool_invocation.call_args_list
        if call.kwargs.get("outcome") == soft_confirm.UNATTENDED_OUTCOME
    ]
    if mode == "yolo":
        assert (chat.cards, chat.approved, _background_declines(chat)) == ({}, ["req-1"], 0)
        return
    assert (chat.cards["req-1"]["resolved"], chat.approved) == ("rejected", [])
    assert (_background_declines(chat), kinds_of(chat.slot), unattended_rows) == (
        1,
        frozenset(),
        [],
    )


@pytest.mark.parametrize("mode", [NORMAL, "trust", "yolo"])
@pytest.mark.asyncio
async def test_a_background_sessions_confirm_only_ask_follows_its_calls_approval(chat_of, mode):
    """Accepted for a call the mode approved; on neither mode both are declined unasked."""
    chat = chat_of(BACKGROUND, mode)
    await chat.turn(shell(1, "ls", sub_session_id="child-1", **_ROUTED), _confirm_ask("call-1"))
    if mode == NORMAL:
        assert (chat.approved, _elicitations(chat), _background_declines(chat)) == (
            [],
            ["decline"],
            2,
        )
        return
    assert (chat.approved, _elicitations(chat), _background_declines(chat)) == (
        ["req-1"],
        ["accept"],
        0,
    )


# ── Row 7: the turns no mode answers for ──


def _a_card_reply(_chat: Chat, _monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A Dashboard card's reply, an app's turn or an untrusted channel sender's."""
    return {"_card_origin": True}


def _an_apps_chat(chat: Chat, _monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    chat.slot._app = "made-up-app"
    return {"_turn_actor": "app"}


def _a_listed_sender(_chat: Chat, _monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A channel server's proven-live sender, or a wake-up its turn set: the chat's tool
    grants, and nothing more."""
    return {**_PEER, "_outside_text": True, "_listed_sender": True}


def _a_teammate(_chat: Chat, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: True)
    return {"_directive_user_origin": True}


def _a_channel_message(_chat: Chat, _monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return {"_directive_channel_origin": True}


def _a_channel_runs_end(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The owner typed the turn, and a workflow run a channel started ends into it."""
    router = SimpleNamespace(
        observe_from_channel=lambda _message: True, observe_senders=lambda _message: ()
    )
    monkeypatch.setattr("kiro_crew.kas_workflows.router._ROUTER", router)
    return _TYPED


async def _outside_turn(chat: Chat, monkeypatch: pytest.MonkeyPatch, case: Any, *script: Any):
    opener = case(chat, monkeypatch)
    before = []
    if case is _a_channel_runs_end:
        before = [lambda: observe_turn_starter(chat.state)(chat.slot.key, "run ended")]
    await chat.turn(*before, *script, **opener)


def _cases(*cases: Callable[..., Any]) -> Any:
    return pytest.mark.parametrize("case", cases, ids=lambda case: case.__name__.strip("_"))


#: A chat whose kind adds nothing: the case itself names who opened the turn.
_PLAIN = Kind("chat", {})


@_cases(_a_card_reply, _an_apps_chat, _a_listed_sender, _a_teammate, _a_channel_message)
@pytest.mark.parametrize("kind", [_PLAIN, OWNER_REMOTE], ids=lambda kind: kind.name)
@both_modes
@pytest.mark.asyncio
async def test_a_denied_command_on_an_outside_turn_keeps_its_flat_refusal(
    chat_of, monkeypatch, case, kind, mode
):
    """Whatever the session: one of the owner's remote credential lends its mode to none."""
    chat = chat_of(kind, mode)
    chat.slot._session_approvals = {"deny:permissions"}
    await _outside_turn(chat, monkeypatch, case, shell(1, CHMOD))
    assert chat.cards == {}
    assert chat.approved == []


@both_modes
@pytest.mark.asyncio
async def test_a_denied_command_on_a_turn_reading_a_channel_runs_end_asks(
    chat_of, monkeypatch, mode
):
    """The owner's own turn still gets the card; neither the mode nor an earlier yes
    answers it, because channel text may have asked for the call."""
    chat = chat_of(_PLAIN, mode)
    chat.slot._session_approvals = {"deny:permissions"}
    await _outside_turn(chat, monkeypatch, _a_channel_runs_end, shell(1, CHMOD))
    assert chat.slot._wake_card_wrote is True
    assert list(chat.cards) == ["req-1"]
    assert chat.approved == []


@both_modes
@pytest.mark.asyncio
async def test_a_card_replys_ordinary_call_still_asks(chat_of, monkeypatch, mode):
    chat = chat_of(_PLAIN, mode)
    await _outside_turn(chat, monkeypatch, _a_card_reply, _edit(1))
    assert chat.cards["req-1"][CARD_TURN_META_KEY] == "1"
    assert chat.approved == []


every_outside_turn = _cases(
    _a_card_reply,
    _an_apps_chat,
    _a_listed_sender,
    _a_teammate,
    _a_channel_message,
    _a_channel_runs_end,
)


@every_outside_turn
@both_modes
@pytest.mark.asyncio
async def test_a_held_bot_limit_on_an_outside_turn_asks_whatever_the_mode(
    chat_of, monkeypatch, case, mode
):
    _hold_limits(monkeypatch)
    chat = chat_of(_PLAIN, mode, deny_rules=False)
    await _outside_turn(chat, monkeypatch, case, shell(1, "ls"))
    assert list(chat.cards) == ["req-1"]
    assert CARD_META_KEY not in chat.cards["req-1"]
    assert chat.approved == []


@pytest.mark.parametrize("command", ["ls", EC2_ONE], ids=["held_limit", "cloud_command"])
@_cases(_a_card_reply, _a_listed_sender, _a_teammate, _a_channel_message, _a_channel_runs_end)
@pytest.mark.asyncio
async def test_the_owners_earlier_yes_answers_nothing_on_an_outside_turn(
    chat_of, monkeypatch, case, command
):
    """Under Trust the call asks again, and the card says no yes to it lasts."""
    monkeypatch.setattr(
        mate_held_rules, "held_for", lambda *_a, **_k: [_LIMIT_A] if command == "ls" else []
    )
    chat = chat_of(_PLAIN, "trust", deny_rules=False)
    chat.slot._session_approvals = {f"limit:{_LIMIT_A}", "cloud:aws ec2"}
    await _outside_turn(chat, monkeypatch, case, shell(1, command))
    assert list(chat.cards) == ["req-1"]
    assert CARD_META_KEY not in chat.cards["req-1"]
    assert chat.approved == []


@every_outside_turn
@both_modes
@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home", "fake_aws")
@pytest.mark.skipif(os.name != "posix", reason="no masked child exists on Windows")
async def test_a_first_aws_use_on_an_outside_turn_asks_whatever_the_mode(
    chat_of, monkeypatch, case, mode
):
    chat = chat_of(_PLAIN, mode, deny_rules=False)
    event = event_from_wire()
    await _outside_turn(chat, monkeypatch, case, event)
    assert [card.get("aws_first_use") for card in chat.cards.values()] == ["1"]
    assert chat.approved == []


@every_kind
@both_modes
@pytest.mark.asyncio
async def test_a_governance_pinned_rule_refuses_with_no_card(chat_of, monkeypatch, kind, mode):
    chat = chat_of(kind, mode)
    monkeypatch.setattr(
        "kiro_crew.security.pinned_builtin_command_ids_for_snapshot",
        lambda: {"local-destructive-chmod-777"},
    )
    chat.slot._session_approvals = {"deny:permissions"}
    await chat.turn(shell(1, CHMOD))
    assert chat.cards == {}
    assert chat.approved == []


# ── Row 8: a sub-agent's call in the chat's own turn ──


def _confirm_ask(tool_call_id: str) -> LLMEvent:
    """The MCP server's own "approve?" for that call: a form that asks for no value."""
    return LLMEvent(
        kind=EVENT_ELICITATION_REQUEST,
        request_id="ask-1",
        tool_call_id=tool_call_id,
        elicitation={"mode": "form", "message": "Share the page?", "fields": []},
    )


def _elicitations(chat: Chat) -> list[str]:
    """How each confirm-only ask was answered: ``accept``, ``decline`` or ``cancel``."""
    return [call.args[1] for call in chat.client.answer_elicitation.await_args_list]


@every_kind
@both_modes
@pytest.mark.asyncio
async def test_a_sub_agents_confirm_only_ask_is_accepted_for_a_call_the_mode_approved(
    chat_of, kind, mode
):
    chat = chat_of(kind, mode)
    await chat.turn(shell(1, "ls", sub_session_id="child-1", **_ROUTED), _confirm_ask("call-1"))
    assert chat.approved == ["req-1"]
    assert _elicitations(chat) == ["accept"]


@_cases(_a_listed_sender, _a_teammate, _a_channel_message, _a_channel_runs_end)
@both_modes
@pytest.mark.asyncio
async def test_a_confirm_only_ask_on_an_outside_turn_waits_for_a_person(
    chat_of, monkeypatch, case, mode
):
    chat = chat_of(_PLAIN, mode)
    await _outside_turn(chat, monkeypatch, case, shell(1, "ls"), _confirm_ask("call-1"))
    assert chat.approved == ["req-1"]
    assert _elicitations(chat) == ["decline"]


@every_kind
@both_modes
@pytest.mark.asyncio
async def test_a_child_request_with_no_context_is_approved_and_marked_in_the_audit(
    chat_of, kind, mode
):
    """The mode reads nothing of the request, so a sub-agent's call whose arguments never
    arrived runs too; its row says what the approval could not see."""
    chat = chat_of(kind, mode)
    await chat.turn(_low_fidelity_event(identity_verified=False))
    assert chat.cards == {}
    assert chat.approved == ["req-1"]
    (row,) = [row for row in chat.audit if row["outcome"] == "auto_approved"]
    assert row["metadata"] == {"reason": mode, "unverified_child": "1"}


# ── Row: a text reply where a heard message came from ──

#: A channel message's turn (``session_deliver._deliver_peer`` for an untrusted
#: sender): every other call of it asks in every mode.
CHANNEL_MESSAGE = Kind(
    "channel_message", {"_sound_automation": True, "_card_origin": True}, key="member-alice"
)
#: Where the message came from, as the host marks it.
_HEARD = frozenset({("slack-momo", "momo", "C0HOME")})


def _reply(number: int, tool: str = "send_message", conversation: str = "C0HOME") -> LLMEvent:
    """The turn's own call of the Slack facade's *tool* into *conversation*."""
    params = {"conversation": conversation, "text": "hi"}
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=f"Running: @slack/{tool}",
        tool_kind="other",
        tool_input=json.dumps(params),
        request_id=f"req-{number}",
        tool_call_id=f"call-{number}",
        tool_name=tool,
        mcp_server_name="slack",
        raw_tool_params=params,
        raw_params_trusted=True,
        mcp_identity_trusted=True,
    )


def _mounting_the_facade(chat: Chat) -> Chat:
    """The chat's client was sent the facade under ``slack`` (a session-array harness),
    and the operator's config names nothing to confirm."""
    from kiro_crew.channel_host import bot_grant
    from kiro_crew.config.paths import data_home

    entry = bot_grant.facade_entry("slack-momo", "momo", str(data_home()))
    chat.client._session_mcp_cache = [{"name": "slack", **entry, "type": "stdio"}]
    # The operator's hooks config, read whole, names no ``confirm_tools`` pattern.
    chat.state.context_builder.hooks._config = SimpleNamespace(
        confirm_tools=[], confirm_tools_unknown=False
    )
    return chat


@pytest.mark.parametrize("mode", [NORMAL, "trust", "yolo"])
@pytest.mark.asyncio
async def test_a_text_reply_where_the_message_came_from_asks_nobody_in_every_mode(chat_of, mode):
    chat = _mounting_the_facade(chat_of(CHANNEL_MESSAGE, mode, deny_rules=False))
    await chat.turn(_reply(1), _channel_replies=_HEARD)
    assert chat.cards == {}
    assert chat.approved == ["req-1"]


@pytest.mark.parametrize("mode", [NORMAL, "trust", "yolo"])
@pytest.mark.parametrize(
    "call",
    [_reply(1, conversation="C0OTHER"), _reply(1, tool="upload_file"), _reply(1, "add_reaction")],
    ids=["another_conversation", "a_file", "a_reaction"],
)
@pytest.mark.asyncio
async def test_anything_else_of_that_turn_still_asks_in_every_mode(chat_of, mode, call):
    chat = _mounting_the_facade(chat_of(CHANNEL_MESSAGE, mode, deny_rules=False))
    await chat.turn(call, _channel_replies=_HEARD, answers={"req-1": "rejected"})
    assert list(chat.cards) == ["req-1"]
    assert chat.approved == []
