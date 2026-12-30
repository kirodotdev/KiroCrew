"""A step's cloud command that cannot be undone follows the chat that started its run.

Under the chat's Trust it asks once per CLI and service (``gcloud compute``) for the
chat's session, as the chat's own turn does (``security.soft_confirm``), and both read
the same record of what the owner allowed (``dashboard.session_approvals``). That
record is in memory, so after a gateway restart the first such command asks again.
A run a monitor's or loop's wake started asks again too, once per service for that run:
Crew does not record who set a monitor, so the chat's yes does not count for it and its
own adds nothing to the chat's.
YOLO, and an app's chat no person has opened, ask nothing. In every other mode the step
waits on its own permission request, as any call of it does.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
from test_kas_workflows_step_gate import PERM, _no_name_refusal, _sent, _shell
from test_soft_confirm import _off

from kiro_crew import mate_held_rules
from kiro_crew.dashboard import session_approvals
from kiro_crew.dashboard.chat_turn.kas_step_mode import _kas_turn_channel_reader
from kiro_crew.kas_workflows import router_gate, wire
from kiro_crew.kas_workflows.router_base import ChatModeReader, HeldOrigin, RunOrigin
from kiro_crew.security import soft_confirm
from kiro_crew.testing.wait import async_wait_until

_VM = "gcloud compute instances delete vm-1"
_DISK = "gcloud compute disks delete disk-1"  # the same service as _VM
_DB = "gcloud sql instances delete db-1"  # another service of the same CLI


@pytest.fixture(autouse=True)
def _every_row_on():
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        yield


class _Run:
    """Run w0 of chat-1 with step ``a`` working, in a chat whose mode *mode* names."""

    def __init__(
        self,
        mode: str,
        *,
        origin: RunOrigin | HeldOrigin | None = RunOrigin.CHAT,
        unattended: bool = False,
        chat: Any = None,
    ) -> None:
        self.mode = mode
        self.chat = chat or SimpleNamespace(_session_approvals=set())
        self.router = make_router(audit=lambda **_kw: None, name_grant=_no_name_refusal)
        name_chat_session(self.router)
        self.router.note_chat_session(
            "chat-1",
            None,
            mode=ChatModeReader(self._read_mode, self.chat),
            identity=lambda: ("", "", "dashboard:chat-1"),
            turn_channel=lambda: origin if origin is not None else RunOrigin.CHANNEL,
            unattended=lambda: unattended,
        )
        self.rt = FakeRuntime()
        self.sink = self.router.sink_for(self.rt)
        self.sink.on_notification(
            wire.NOTIFY_RUN_START,
            {"workflowId": "w0", "parentSessionId": "acp-parent", "nodeTree": []},
        )
        for node, session in (("a", "s0"), ("b", "s1")):
            self.sink.on_notification(
                wire.NOTIFY_NODE_START,
                {"workflowId": "w0", "nodeId": node, "type": "step", "sessionId": session},
            )
        self._asked = 0

    def _read_mode(self, _from_channel: bool) -> tuple[str, str]:
        return ("normal", "") if self.mode == "normal" else ("trust", self.mode)

    async def asks(self, command: str, session: str = "s0") -> None:
        """The step in *session* asks to run *command*; returns once it is judged."""
        self._asked += 1
        params = _shell(command)
        params["sessionId"] = session
        params["toolCall"]["toolCallId"] = f"tc-{self._asked}"
        before = len(self.router.approvals()) + len(self.rt.responses)
        self.sink.on_step_request(self._asked, session, PERM, params)
        await async_wait_until(
            lambda: len(self.router.approvals()) + len(self.rt.responses) > before
        )

    @property
    def cards(self) -> list[dict[str, Any]]:
        return self.router.approvals()

    async def answers(self, option: str = "yes", **kwargs: Any) -> None:
        await self.router.answer(self.cards[0]["key"], option, **kwargs)


@pytest.mark.asyncio
async def test_under_trust_a_steps_cloud_command_asks_once_per_service():
    # Given: the chat's Trust, and a step's command that deletes a cloud VM
    run = _Run("trust")
    await run.asks(_VM)

    # Then: it waits for the person, and each allow says it covers the service for the session
    [card] = run.cards
    assert _sent(run.rt) == []
    for option in card["options"]:
        named = option["grant"].get("sessionLimits")
        allows = option["kind"].startswith("allow")
        assert named == (["gcloud compute commands that cannot be undone"] if allows else None)

    # When: the person allows it
    await run.answers()

    # Then: another command of that service runs, and one of another service asks
    await run.asks(_DISK)
    assert _sent(run.rt) == ["yes", "yes"] and run.cards == []
    await run.asks(_DB)
    assert _sent(run.rt) == ["yes", "yes"] and len(run.cards) == 1


@pytest.mark.asyncio
async def test_a_chat_and_its_steps_share_what_the_owner_allowed_in_the_session():
    # Given: the owner allowed ``gcloud compute`` on the chat's own card
    chat = SimpleNamespace(_session_approvals={session_approvals.cloud_kind("gcloud compute")})
    run = _Run("trust", chat=chat)

    # When: a step runs a command of that service, then one of another is allowed on its card
    await run.asks(_VM)
    assert _sent(run.rt) == ["yes"] and run.cards == []
    await run.asks(_DB)
    await run.answers()

    # Then: the chat's own turn does not ask about that one either
    assert session_approvals.cloud_services(chat) == {"gcloud compute", "gcloud sql"}


@pytest.mark.asyncio
async def test_another_session_and_a_restarted_gateway_ask_again():
    # Given: the owner allowed a service in one chat's session
    first = _Run("trust")
    await first.asks(_VM)
    await first.answers()

    # When: a step of another session, whose record starts empty as after a gateway
    # restart, runs the same command
    other = _Run("trust")
    await other.asks(_VM)

    # Then: it asks
    assert _sent(other.rt) == [] and len(other.cards) == 1


def _origin_of_a_run(*, loop_opened: bool) -> RunOrigin | HeldOrigin:
    """What the chat's reader answers for a run started on its running turn, which a
    monitor's wake opened (*loop_opened*) or a person did."""
    slot = SimpleNamespace(
        key="chat-1",
        _app="",
        turn_running=True,
        running=True,
        _turn_mode_opener=True,
        _running_turn=SimpleNamespace(_loop_opened=loop_opened),
    )
    return _kas_turn_channel_reader(slot)()


def _allowed(*services: str) -> SimpleNamespace:
    """A chat whose owner allowed *services* for its session."""
    return SimpleNamespace(_session_approvals={*map(session_approvals.cloud_kind, services)})


@pytest.mark.asyncio
async def test_a_run_a_monitors_wake_started_asks_again_and_its_yes_stays_in_the_run():
    # Given: the owner allowed ``gcloud compute`` in the chat, and a monitor's wake started a run
    chat = _allowed("gcloud compute")
    run = _Run("trust", origin=_origin_of_a_run(loop_opened=True), chat=chat)

    # When: its step runs a command of that service
    await run.asks(_VM)

    # Then: it asks, and each allow says it covers the service for this run, not the session
    [card] = run.cards
    assert _sent(run.rt) == []
    for option in card["options"]:
        grant = option["grant"]
        allows = option["kind"].startswith("allow")
        assert "sessionLimits" not in grant and grant["scope"] != "session"
        assert grant.get("runLimits") == (
            ["gcloud compute commands that cannot be undone"] if allows else None
        )
    [once] = [o["grant"] for o in card["options"] if o["kind"] == "allow_once"]
    assert once["scope"] == "run"

    # When: the person allows it, and the run's other step runs another of that service
    await run.answers()
    await run.asks(_DISK, "s1")

    # Then: that one runs, one of another service asks, and the chat's record is unchanged
    assert _sent(run.rt) == ["yes", "yes"] and run.cards == []
    await run.asks(_DB)
    await run.answers()
    assert session_approvals.cloud_services(chat) == {"gcloud compute"}

    # And: the monitor's next run asks again
    later = _Run("trust", origin=_origin_of_a_run(loop_opened=True), chat=chat)
    await later.asks(_VM)
    assert _sent(later.rt) == [] and len(later.cards) == 1


@pytest.mark.asyncio
async def test_a_run_a_persons_turn_started_keeps_the_chats_yes():
    # Given: the owner allowed ``gcloud compute``, and a person's turn started the run
    origin = _origin_of_a_run(loop_opened=False)
    assert origin is RunOrigin.CHAT
    run = _Run("trust", origin=origin, chat=_allowed("gcloud compute"))

    # When / Then: its step's command of that service runs with nobody asked
    await run.asks(_VM)
    assert _sent(run.rt) == ["yes"] and run.cards == []


@pytest.mark.parametrize("mode, command", [("trust", "npm test"), ("yolo", _VM)])
@pytest.mark.asyncio
async def test_a_monitors_run_follows_the_chats_mode_in_everything_else(mode, command):
    # Given: a run a monitor's wake started, in a chat on Trust or YOLO
    run = _Run(mode, origin=_origin_of_a_run(loop_opened=True))

    # When / Then: Trust answers its ordinary command, and YOLO its cloud command
    await run.asks(command)
    assert _sent(run.rt) == ["yes"] and run.cards == []


@pytest.mark.asyncio
async def test_a_press_that_may_not_last_covers_one_command_of_a_monitors_run_too():
    # Given: a monitor's run with a cloud command waiting
    run = _Run("trust", origin=_origin_of_a_run(loop_opened=True))
    await run.asks(_VM)

    # When: it is allowed by a press that gives no standing answer
    await run.answers(standing=False)

    # Then: the next command of that service asks again
    await run.asks(_DISK)
    assert _sent(run.rt) == ["yes"] and len(run.cards) == 1


@pytest.mark.asyncio
async def test_one_yes_answers_the_parallel_steps_of_a_monitors_run():
    # Given: two steps of a monitor's run that wait on one service, one on another as well
    run = _Run("trust", origin=_origin_of_a_run(loop_opened=True))
    await run.asks(_VM, "s0")
    await run.asks(_DISK, "s1")
    await run.asks(f"{_VM} && {_DB}", "s1")
    assert len(run.cards) == 3

    # When: the person allows the first
    await run.answers()

    # Then: the second goes ahead too, and the third keeps waiting on the other service
    await async_wait_until(lambda: len(run.rt.responses) == 2)
    assert _sent(run.rt) == ["yes", "yes"]
    assert [card["command"] for card in run.cards] == [f"{_VM} && {_DB}"]


@pytest.mark.asyncio
async def test_a_held_limit_of_a_monitors_run_still_goes_by_the_session(monkeypatch):
    # Given: a moved Bot's held limit that covers the command of a monitor's run
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: ["ask before any shell"])
    run = _Run("trust", origin=_origin_of_a_run(loop_opened=True))
    await run.asks(_VM)
    grant = run.cards[0]["options"][0]["grant"]
    assert grant["scope"] == "session"
    assert grant["sessionLimits"] == ["ask before any shell"]
    assert grant["runLimits"] == ["gcloud compute commands that cannot be undone"]

    # When: the person allows it
    await run.answers()

    # Then: the chat keeps the limit alone, and the run does not ask about either again
    assert run.chat._session_approvals == {"limit:ask before any shell"}
    await run.asks(_DISK)
    assert _sent(run.rt) == ["yes", "yes"] and run.cards == []


@pytest.mark.parametrize("origin", [RunOrigin.CHANNEL, None])
@pytest.mark.asyncio
async def test_a_run_not_known_to_be_the_chats_own_asks_about_each_command(origin):
    # Given: a run a channel message started, or one whose start no record names, under Trust
    chat = SimpleNamespace(_session_approvals={session_approvals.cloud_kind("gcloud compute")})
    run = _Run("trust", origin=origin, chat=chat)

    # When: its step's cloud command is allowed, and it runs another of that service
    await run.asks(_VM)
    assert "sessionLimits" not in run.cards[0]["options"][0]["grant"]
    await run.answers()
    await run.asks(_DISK)

    # Then: that one asks too, as the channel's own turn would, and neither yes is kept
    assert _sent(run.rt) == ["yes"] and len(run.cards) == 1
    assert session_approvals.cloud_services(chat) == {"gcloud compute"}


@pytest.mark.parametrize("mode, unattended", [("yolo", False), ("trust_scope", True)])
@pytest.mark.asyncio
async def test_where_the_chats_own_turn_would_not_ask_its_step_does_not(mode, unattended):
    # Given: YOLO, or an app's chat no person has opened, under the app's Trust
    run = _Run(mode, unattended=unattended)

    # When: a step runs a cloud command that cannot be undone
    await run.asks(_VM)

    # Then: it runs with nobody asked
    assert _sent(run.rt) == ["yes"] and run.cards == []


@pytest.mark.asyncio
async def test_a_yes_that_may_not_last_covers_the_one_cloud_command():
    # Given: a step's cloud command waiting under Trust
    run = _Run("trust")
    await run.asks(_VM)

    # When: it is allowed by a press that gives no standing answer (an app's, a relayed pane's)
    await run.answers(standing=False)

    # Then: the next command of that service asks again
    await run.asks(_DISK)
    assert _sent(run.rt) == ["yes"] and len(run.cards) == 1


@pytest.mark.asyncio
async def test_one_yes_answers_the_parallel_steps_waiting_on_the_same_service():
    # Given: two steps that wait on one service, and one of them on another as well
    run = _Run("trust")
    await run.asks(_VM, "s0")
    await run.asks(_DISK, "s1")
    await run.asks(f"{_VM} && {_DB}", "s1")
    assert len(run.cards) == 3

    # When: the person allows the first
    await run.answers()

    # Then: the second goes ahead too, and the third keeps waiting on the other service
    await async_wait_until(lambda: len(run.rt.responses) == 2)
    assert _sent(run.rt) == ["yes", "yes"]
    assert [card["command"] for card in run.cards] == [f"{_VM} && {_DB}"]


@pytest.mark.asyncio
async def test_in_normal_the_steps_own_permission_request_is_the_question():
    # Given: a Normal chat's step that waits to run a cloud command
    run = _Run("normal")
    await run.asks(_VM)
    [card] = run.cards

    # Then: it offers what any command's request does, and names no session
    grants = {option["kind"]: option["grant"] for option in card["options"]}
    assert grants["allow_once"] == {"scope": "once", "match": None}
    assert grants["allow_always"] == {"scope": "step", "match": "command"}

    # When: the person picks Always allow, and the step runs the same command again
    await run.answers("always")
    await run.asks(_VM)

    # Then: the step's grant answers it, and the chat's session record is unchanged
    assert _sent(run.rt) == ["yes", "yes"] and run.chat._session_approvals == set()


@pytest.mark.parametrize(("switch_to", "runs"), [("trust", False), ("yolo", True)])
@pytest.mark.asyncio
async def test_a_waiting_cloud_command_is_judged_by_the_mode_the_chat_moves_to(switch_to, runs):
    # Given: a Normal chat's step that waits to run a cloud command
    run = _Run("normal")
    await run.asks(_VM)

    # When: the owner sets the chat to Trust or YOLO
    run.mode = switch_to
    await run.router.recheck_pending({"chat-1"})

    # Then: YOLO runs it, and Trust leaves it to the person
    assert _sent(run.rt) == (["yes"] if runs else [])
    assert len(run.cards) == (0 if runs else 1)


@pytest.mark.asyncio
async def test_a_held_limit_and_a_cloud_service_are_both_named_and_remembered(monkeypatch):
    # Given: a moved Bot's held limit that covers the same command, under Trust
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: ["ask before any shell"])
    run = _Run("trust")
    await run.asks(_VM)
    [card] = run.cards
    assert card["options"][0]["grant"]["sessionLimits"] == [
        "gcloud compute commands that cannot be undone",
        "ask before any shell",
    ]

    # When: the person allows it
    await run.answers()

    # Then: both are kept, so the same question is not asked twice
    assert run.chat._session_approvals == {"cloud:gcloud compute", "limit:ask before any shell"}
    await run.asks(_DISK)
    assert _sent(run.rt) == ["yes", "yes"] and run.cards == []


@pytest.mark.asyncio
async def test_a_chat_whose_unattended_state_cannot_be_read_asks():
    run = _Run("trust")

    def _unreadable() -> bool:
        raise RuntimeError("slot gone")

    run.router._slot_unattended["chat-1"] = _unreadable
    assert router_gate._asks_cloud(run.router, "w0", ("trust", "trust")) is True
