"""A step's cloud command that cannot be undone follows the chat that started its run.

Under the chat's Trust it asks once per CLI and service (``gcloud compute``) for the
chat's session, as the chat's own turn does (``security.soft_confirm``), and both read
the same record of what the owner allowed (``dashboard.session_approvals``). That
record is in memory, so after a gateway restart the first such command asks again. A run
that is not known to be the chat's own neither reads nor adds to it: a yes there covers
that CLI and service for that run.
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
from kiro_crew.kas_workflows import router_gate, wire
from kiro_crew.kas_workflows.router_base import ChatModeReader, RunOrigin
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
        origin: RunOrigin | None = RunOrigin.CHAT,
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
        named = option["grant"].get("sessionServices")
        allows = option["kind"].startswith("allow")
        assert named == (["gcloud compute"] if allows else None)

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


@pytest.mark.asyncio
async def test_a_run_a_monitors_wake_started_asks_as_the_wakes_own_turn_does():
    """A loop's or monitor's wake is the crew's own turn, which follows the chat's Trust: it
    asks once per service, and takes what the owner allowed in the session before."""
    from kiro_crew.dashboard.chat_turn.kas_step_mode import _kas_turn_channel_reader

    # Given: a chat whose running turn is a monitor's wake (``turn_opens_in_chat_mode``)
    slot = SimpleNamespace(
        key="chat-1", _app="", turn_running=True, running=True, _turn_mode_opener=True
    )
    origin = _kas_turn_channel_reader(slot)()
    assert origin is RunOrigin.CHAT

    # When: a run that turn started runs a cloud command, before and after the owner's yes
    run = _Run("trust", origin=origin)
    await run.asks(_VM)
    assert _sent(run.rt) == [] and len(run.cards) == 1
    await run.answers()
    await run.asks(_DISK)

    # Then: it asked once
    assert _sent(run.rt) == ["yes", "yes"] and run.cards == []


_FOR_COMPUTE = ["gcloud compute"]


@pytest.mark.parametrize("origin", [RunOrigin.CHANNEL, None])
@pytest.mark.asyncio
async def test_a_run_not_known_to_be_the_chats_own_asks_once_per_service_for_itself(origin):
    """A listed channel sender's run, and one read again after a restart, whose start no
    record names. The chat's Trust answers their ordinary calls, but the sender's own turn
    may not use what the owner allowed in the session (``grant_answers.takes_answers``)."""
    # Given: such a run, in a chat whose owner allowed the service
    chat = SimpleNamespace(_session_approvals={session_approvals.cloud_kind("gcloud compute")})
    run = _Run("trust", origin=origin, chat=chat)

    # When: its step asks to delete a cloud VM
    await run.asks(_VM)

    # Then: it waits for the person, and each allow says it covers the service for this run
    [card] = run.cards
    grants = {option["kind"]: option["grant"] for option in card["options"]}
    assert _sent(run.rt) == []
    assert grants["allow_once"] == {"scope": "run", "match": None, "runServices": _FOR_COMPUTE}
    assert grants["allow_always"]["runServices"] == _FOR_COMPUTE
    assert not any("sessionServices" in grant for grant in grants.values())
    assert "runServices" not in grants["reject_once"]

    # When: the person allows it, and later a command of another service
    await run.answers()
    await run.asks(_DISK)
    assert _sent(run.rt) == ["yes", "yes"] and run.cards == []
    await run.asks(_DB)
    assert len(run.cards) == 1
    await run.answers()

    # Then: nothing was added to what the chat's session allows
    assert session_approvals.cloud_services(chat) == {"gcloud compute"}


@pytest.mark.asyncio
async def test_a_yes_for_one_run_answers_no_other_run_of_the_chat():
    # Given: two runs a channel message started, each with a step that waits on one service
    run = _Run("trust", origin=RunOrigin.CHANNEL)
    run.sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w1", "parentSessionId": "acp-parent", "nodeTree": []},
    )
    run.sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w1", "nodeId": "a", "type": "step", "sessionId": "s2"},
    )
    await run.asks(_VM, "s0")
    await run.asks(_DISK, "s1")
    await run.asks(_DISK, "s2")
    assert len(run.cards) == 3

    # When: the person allows the first
    await run.answers()

    # Then: that run's parallel step goes ahead too, and the other run keeps waiting
    await async_wait_until(lambda: len(run.rt.responses) >= 2)
    await run.router.recheck_pending({"chat-1"})
    assert _sent(run.rt) == ["yes", "yes"]
    assert [card["workflowId"] for card in run.cards] == ["w1"]


@pytest.mark.asyncio
async def test_a_yes_covers_no_more_than_its_card_said():
    # Given: a channel's run whose card says the yes is for this run
    run = _Run("trust", origin=RunOrigin.CHANNEL)
    await run.asks(_VM)

    # When: the run counts as the chat's own by the time the person allows it
    run.router._run_origins["w0"] = RunOrigin.CHAT
    await run.answers()

    # Then: the chat's session keeps nothing
    assert _sent(run.rt) == ["yes"]
    assert session_approvals.cloud_services(run.chat) == frozenset()


@pytest.mark.asyncio
async def test_a_runs_own_yes_goes_with_the_run():
    # Given: a channel's run whose person allowed a service
    run = _Run("trust", origin=RunOrigin.CHANNEL)
    await run.asks(_VM)
    await run.answers()
    assert set(run.router._run_yes) == {"w0"}

    # When: someone else directs the run from here on
    router_gate._note_outside(run.router, "w0")

    # Then: the yes is gone
    assert run.router._run_yes == {}


@pytest.mark.asyncio
async def test_a_run_no_mode_answers_for_never_uses_the_sessions_yes():
    # Given: a run that works for someone else, in a chat whose owner allowed the service
    chat = SimpleNamespace(_session_approvals={session_approvals.cloud_kind("gcloud compute")})
    run = _Run("trust", origin=RunOrigin.OUTSIDE, chat=chat)

    # When: its step runs a command of that service
    await run.asks(_VM)

    # Then: it waits for the person, whose answer covers that one call
    [card] = run.cards
    assert _sent(run.rt) == [] and "sessionServices" not in card["options"][0]["grant"]


@pytest.mark.asyncio
async def test_a_yes_given_while_a_steps_hooks_run_counts_for_it():
    # Given: a step whose hooks are still running when the owner allows the service
    run = _Run("trust")
    judge = run.router._gate

    async def _slow(event: Any, session_key: str, **kwargs: Any) -> Any:
        session_approvals.remember(run.chat, (session_approvals.cloud_kind("gcloud compute"),))
        return await judge(event, session_key, **kwargs)

    run.router._gate = _slow

    # When: it asks to run a command of that service
    await run.asks(_VM)

    # Then: nobody is asked again
    assert _sent(run.rt) == ["yes"] and run.cards == []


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

    # Then: it says that the command cannot be undone, and its options are any command's,
    # with no session named
    assert card["irreversible"] is True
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
    grant = card["options"][0]["grant"]
    assert grant["sessionServices"] == ["gcloud compute"]
    assert grant["sessionLimits"] == ["ask before any shell"]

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
