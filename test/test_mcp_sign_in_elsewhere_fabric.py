"""An MCP sign-in on an engine many chats share, seen from the chats that wait for it.

With the runtime fabric on, up to 64 chats share one engine. Pinned here, against a real
``AcpRuntime`` whose engine answers are played by the test:

- row 32: a second explicit sign-in waits for the engine's one slot and starts when it is
  free (main refuses it); a chat that waits for a sign-in another chat shows gets one row
  naming that chat; a card whose failure closed the engine to new chats says "new chat";
- row 58: a worker's sign-in is named in its conductor's chat, and a grant of a server
  nobody signed in to says so.

Which chat is shown the link is ``test_kas_mcp_lazy_sign_in_fabric.py``'s.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import work_ledger
from kiro_crew.acp import kas_mcp_lazy_sign_in as lazy
from kiro_crew.acp import kas_mcp_lazy_sign_in_fabric as lazy_fabric
from kiro_crew.acp import kas_mcp_open_calls_fabric as open_calls
from kiro_crew.acp import kas_mcp_sign_in_line_fabric as line
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.agent_sdk import mcp_sign_in_fabric as engine
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import mcp_sign_in_elsewhere_fabric as rows
from kiro_crew.dashboard.chat_turn import mcp_session
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_URL = "https://auth.example.com/authorize?state=1"


def _runtime(**servers: dict[str, str]) -> AcpRuntime:
    """A live KAS engine: one session per keyword, holding ``{server: "connected"|"unsigned"}``."""
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._process = SimpleNamespace(returncode=None, pid=UNALLOCATABLE_PID)
    for session_id, held in servers.items():
        runtime._session_queues[session_id] = asyncio.Queue()
        runtime._open_mcp_report(session_id, [{"name": name} for name in held])
        _status(runtime, session_id, held)
    return runtime


def _status(runtime: AcpRuntime, session_id: str, held: dict[str, str]) -> None:
    entries: list[dict[str, Any]] = [
        (
            {"name": name, "status": "connected"}
            if state == "connected"
            else {"name": name, "status": "failed", "failedAuthorization": True}
        )
        for name, state in held.items()
    ]
    runtime._fold_mcp_frame(
        session_id,
        JsonRpcMessage(
            method=METHOD_KAS_MCP_STATUS, params={"sessionId": session_id, "servers": entries}
        ),
    )


class _Resets:
    """The engine's answers to ``_kiro/mcp/resetServer``: each waits until the test gives it."""

    def __init__(self, runtime: AcpRuntime, monkeypatch) -> None:
        self.runtime = runtime
        self.sent: list[tuple[str, str, bool]] = []
        self.answers: list[asyncio.Future[Any]] = []
        monkeypatch.setattr(runtime, "_send_and_await", self._send)

    async def _send(self, method: str, params: dict[str, Any], timeout: float = 0) -> Any:
        self.sent.append((params["sessionId"], params["serverName"], params["startOAuth"]))
        answer: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.answers.append(answer)
        return await answer

    async def started(self) -> list[tuple[str, str, bool]]:
        """What was sent, once every task the last answer woke has run."""
        for _ in range(5):
            await asyncio.sleep(0)
        return self.sent

    async def answer(self, index: int, success: bool) -> list[tuple[str, str, bool]]:
        self.answers[index].set_result({"success": success})
        return await self.started()

    async def close(self) -> None:
        for task in list(self.runtime._answer_tasks):
            task.cancel()
        await asyncio.gather(*self.runtime._answer_tasks, return_exceptions=True)


# ── row 32: the line ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rf_row_32_a_second_sign_in_starts_when_the_first_ends(
    runtime_fabric_on, monkeypatch
):
    runtime = _runtime(s1={"a": "unsigned"}, s2={"b": "unsigned"})
    resets = _Resets(runtime, monkeypatch)
    assert runtime.begin_mcp_sign_in("s1", "a") is True

    assert runtime.begin_mcp_sign_in("s2", "b") is True

    assert await resets.started() == [("s1", "a", True)]
    assert runtime._mcp_sign_in == ("s1", "a")
    assert runtime.mcp_sign_in_holds("s2", "b"), "a waiting sign-in is not asked for twice"
    assert runtime.begin_mcp_sign_in("s2", "b") is True
    assert await resets.answer(0, success=False) == [("s1", "a", True), ("s2", "b", True)]
    assert runtime._mcp_sign_in == ("s2", "b")
    await resets.answer(1, success=True)
    assert runtime._mcp_sign_in is None and not runtime.mcp_sign_in_holds("s2", "b")
    assert len(resets.sent) == 2
    await resets.close()


@pytest.mark.asyncio
async def test_rf_row_32_off_a_second_sign_in_is_refused_as_on_main(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    runtime = _runtime(s1={"a": "unsigned"}, s2={"b": "unsigned"})
    resets = _Resets(runtime, monkeypatch)
    assert runtime.begin_mcp_sign_in("s1", "a") is True

    assert runtime.begin_mcp_sign_in("s2", "b") is False

    assert not runtime.mcp_sign_in_holds("s2", "b")
    await resets.started()
    assert await resets.answer(0, success=True) == [("s1", "a", True)]
    await resets.close()


@pytest.mark.asyncio
async def test_rf_row_32_waiters_for_the_server_just_signed_in_reconnect_without_a_new_one(
    runtime_fabric_on, monkeypatch
):
    """A second ``startOAuth`` reset would drop the grant the first sign-in just got. A
    sign-in of another server behind them starts once their reconnects are answered."""
    runtime = _runtime(s1={"a": "unsigned"}, s2={"a": "unsigned"}, s3={"b": "unsigned"})
    resets = _Resets(runtime, monkeypatch)
    for session_id, server in (("s1", "a"), ("s2", "a"), ("s3", "b")):
        assert runtime.begin_mcp_sign_in(session_id, server) is True
    await resets.started()

    _status(runtime, "s1", {"a": "connected"})
    sent = await resets.answer(0, success=True)

    assert sent[1:] == [("s2", "a", False)]
    sent = await resets.answer(1, success=True)
    assert sent[2:] == [("s3", "b", True)]
    await resets.close()


@pytest.mark.asyncio
async def test_rf_row_32_a_waiter_reconnects_after_the_sign_in_that_ran_meanwhile(
    runtime_fabric_on, monkeypatch
):
    """The person finished while another server's sign-in held the slot: the chat in line is
    reconnected when that one ends, before the next sign-in, and is never signed in anew."""
    monkeypatch.setattr(line, "_CONSENT_POLL_SECS", 0)
    held = {"s1": "a", "s2": "a", "s3": "b", "s4": "c"}
    runtime = _runtime(**{session_id: {name: "unsigned"} for session_id, name in held.items()})
    resets = _Resets(runtime, monkeypatch)
    for session_id, server in held.items():
        assert runtime.begin_mcp_sign_in(session_id, server) is True
    await resets.started()
    assert (await resets.answer(0, success=True))[1:] == [("s3", "b", True)]

    _status(runtime, "s1", {"a": "connected"})
    assert (await resets.started())[2:] == [], "b's sign-in holds the slot"
    assert runtime.mcp_sign_in_holds("s2", "a")

    assert (await resets.answer(1, success=False))[2:] == [("s2", "a", False)]
    assert (await resets.answer(2, success=True))[3:] == [("s4", "c", True)]
    await resets.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["left", "replaced", "signed-in"])
async def test_rf_row_32_a_place_nobody_wants_is_given_up(runtime_fabric_on, monkeypatch, why):
    runtime = _runtime(s1={"a": "unsigned"}, s2={"b": "unsigned"}, s3={"c": "unsigned"})
    resets = _Resets(runtime, monkeypatch)
    for session_id, server in (("s1", "a"), ("s2", "b"), ("s3", "c")):
        assert runtime.begin_mcp_sign_in(session_id, server) is True
    await resets.started()
    if why == "left":
        runtime.unregister_session("s2")
    elif why == "replaced":
        runtime._session_queues["s2"] = asyncio.Queue()
    else:
        _status(runtime, "s2", {"b": "connected"})

    sent = await resets.answer(0, success=False)

    assert sent[1:] == [("s3", "c", True)]
    await resets.close()


@pytest.mark.asyncio
async def test_rf_row_32_a_sign_in_waits_out_a_re_attempt(runtime_fabric_on, monkeypatch):
    runtime = _runtime(s1={"a": "unsigned"}, s2={"b": "unsigned"})
    resets = _Resets(runtime, monkeypatch)
    monkeypatch.setattr(AcpRuntime, "reattempts_mcp_servers", property(lambda self: True))
    assert runtime.begin_mcp_reattempt("s1", "a") is True

    assert runtime.begin_mcp_sign_in("s2", "b") is True

    await resets.started()
    assert await resets.answer(0, success=True) == [("s1", "a", False), ("s2", "b", True)]
    await resets.close()


@pytest.mark.asyncio
async def test_rf_row_32_a_dead_engine_starts_nothing_more(runtime_fabric_on, monkeypatch):
    runtime = _runtime(s1={"a": "unsigned"}, s2={"b": "unsigned"})
    resets = _Resets(runtime, monkeypatch)
    assert runtime.begin_mcp_sign_in("s1", "a") and runtime.begin_mcp_sign_in("s2", "b")
    await resets.started()
    runtime._dead = True

    assert await resets.answer(0, success=False) == [("s1", "a", True)]
    assert not runtime.mcp_sign_in_holds("s2", "b")
    await resets.close()


# ── the chats that wait ─────────────────────────────────────────────────────


class _World:
    """A dashboard whose open chats run on *runtime*, one session each."""

    def __init__(self, runtime: AcpRuntime, monkeypatch, **chats: str) -> None:
        self.runtime = runtime
        self._slots: dict[str, _ChatSlot] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._mcp_sign_in_notice_servers: set[str] = set()
        self._providers: dict[str, Any] = {}
        self.sessions = SimpleNamespace(get_provider=self._providers.get)
        found = {
            id(provider): (runtime, session_id)
            for session_id, provider in ((sid, SimpleNamespace(session_id=sid)) for sid in chats)
            if self._open(session_id, chats[session_id], provider)
        }
        monkeypatch.setattr(engine, "session_of", lambda provider: found.get(id(provider)))
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: slot.key
        )

    def _open(self, session_id: str, title: str, provider: Any) -> bool:
        slot = _ChatSlot(f"chat-{session_id}")
        slot.title, slot._titled = title, True
        self._slots[slot.key] = slot
        self._providers[slot.key] = provider
        return True

    def get_slot(self, key: str) -> _ChatSlot | None:
        return self._slots.get(key)

    def broadcast_ws(self, *_args: Any, **_kw: Any) -> None:
        pass

    def slot(self, session_id: str) -> _ChatSlot:
        return self._slots[f"chat-{session_id}"]

    def provider(self, session_id: str) -> Any:
        return self._providers[f"chat-{session_id}"]

    def running(self, session_id: str, req_id: int) -> None:
        self.runtime._routed_requests[req_id] = session_id
        self.runtime._prompt_request_ids.add(req_id)

    async def show(self, session_id: str, server: str, flow: str = "flow-1") -> None:
        """The engine opened a mid-session sign-in and *session_id*'s chat drew its card."""
        self.runtime._mcp_lazy_sign_in_flows = lazy.OrderedDict(
            {
                flow: lazy.LazySignInFlow(
                    session_id, server, "", self.runtime._session_queues[session_id], True
                )
            }
        )
        slot = self.slot(session_id)
        slot.append("mcp_oauth", "sign in", "", meta={"server_name": server, "oauth_url": _URL})
        await rows.card_drawn(self, slot, self.provider(session_id), server)  # type: ignore[arg-type]

    def calls(self, session_id: str) -> None:
        """The engine announced a call of *session_id*'s turn to ``remote``."""
        update = {
            "sessionUpdate": "tool_call",
            "toolCallId": "call-1",
            "status": "in_progress",
            "_meta": {"kiro": {"serverName": "remote"}},
        }
        open_calls.note_frame(self.runtime, session_id, {"update": update})

    async def link(self, flow: str) -> None:
        """The engine opened a mid-session sign-in: the chat its link reached draws the card."""
        params = {
            "serverName": "remote",
            "oauthCompletion": "notification",
            "oauthFlowId": flow,
        }
        assert await lazy.deliver_mid_session_consent(self.runtime, params, _URL) == ""
        session_id = self.runtime._mcp_lazy_sign_in_flows[flow].session_id
        slot = self.slot(session_id)
        slot.append("mcp_oauth", "sign in", "", meta={"server_name": "remote", "oauth_url": _URL})
        await rows.card_drawn(self, slot, self.provider(session_id), "remote")  # type: ignore[arg-type]

    async def settled(self) -> None:
        await asyncio.gather(*self._background_tasks)

    def cards(self) -> list[str]:
        """The sessions whose chat shows a card."""
        return [
            session_id
            for session_id in self.runtime._session_queues
            if any(row["role"] == "mcp_oauth" for row in self.slot(session_id).messages)
        ]

    def told(self, session_id: str) -> list[dict[str, Any]]:
        return [
            {**row["meta"]["notice_args"], "notice": row["meta"]["notice"]}
            for row in self.slot(session_id).messages
            if (row.get("meta") or {}).get("kind") == rows.MCP_SIGN_IN_ELSEWHERE_KIND
        ]


def _elsewhere(chat: str, server: str = "remote") -> dict[str, Any]:
    return {"notice": "mcp_sign_in_elsewhere", "server": server, "chat": chat, "other": ""}


def _worker_row(chat: str, server: str = "remote") -> dict[str, Any]:
    return {"notice": "mcp_sign_in_worker", "server": server, "chat": chat, "other": ""}


_ON = {"remote": "connected"}


@pytest.fixture
def one_connection(monkeypatch):
    """The chats share the engine's connection to ``remote``: it keeps no session."""
    from kiro_crew.acp import kas_mcp_session_scope

    monkeypatch.setattr(kas_mcp_session_scope, "_SHARED_REMOTES", {"remote"})


async def _two_chats_with_a_connection_each(monkeypatch, *callers: str) -> _World:
    """Both chats run a turn that holds ``remote``; *callers* call it, and the engine's first
    link for it is routed and drawn."""
    monkeypatch.setattr(lazy_fabric, "one_pool", lambda _runtime: True)
    monkeypatch.setattr(rows, "_OWN_CARD_SECS", 0.0)
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Release notes", s2="Bug triage")
    for n, session_id in enumerate(("s1", "s2"), 1):
        world.running(session_id, n)
        world.runtime.set_mcp_consent_hook(session_id, lambda _frame: False)
    for session_id in callers:
        world.calls(session_id)
    await world.link("flow-1")
    return world


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["s1", "s2"])
async def test_the_chat_whose_call_met_the_401_draws_the_card_and_no_row_is_added(
    runtime_fabric_on, monkeypatch, caller
):
    """Each chat has a connection of its own. The call that waits is the caller's, so its chat
    has the card; the other chat waits for nothing, also when its next turn starts."""
    world = await _two_chats_with_a_connection_each(monkeypatch, caller)
    other = {"s1": "s2", "s2": "s1"}[caller]
    await world.settled()
    rows.turn_admitted(world, world.slot(other), world.provider(other), person=True)  # type: ignore[arg-type]

    assert world.cards() == [caller]
    assert world.told("s1") == world.told("s2") == []


@pytest.mark.asyncio
async def test_two_chats_that_call_at_once_draw_a_card_each_and_no_row(
    runtime_fabric_on, monkeypatch
):
    world = await _two_chats_with_a_connection_each(monkeypatch, "s1", "s2")

    await world.link("flow-2")
    await world.settled()

    assert world.cards() == ["s1", "s2"]
    assert world.told("s1") == world.told("s2") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("callers", [("s1", "s2"), ()], ids=["both-called", "call-not-named"])
async def test_a_chat_the_card_may_be_for_is_told_where_it_is(
    runtime_fabric_on, monkeypatch, callers
):
    """The engine opened one link and either chat's call may have met the 401: the one with no
    card of its own names the chat that has it, so no call waits with nothing said."""
    world = await _two_chats_with_a_connection_each(monkeypatch, *callers)

    await world.settled()

    assert world.cards() == ["s1"]
    assert world.told("s2") == [_elsewhere("Release notes")]
    assert world.told("s1") == []


@pytest.mark.asyncio
async def test_rf_row_32_a_running_chat_is_told_which_chat_holds_the_card(
    runtime_fabric_on, monkeypatch, one_connection
):
    """Two turns met the 401. The other one's call hangs: its chat names the card's chat.
    An idle chat and one without the server are told nothing."""
    world = _World(
        _runtime(s1=_ON, s2=_ON, s3=_ON, s4={"other": "connected"}),
        monkeypatch,
        s1="Release notes",
        s2="Bug triage",
        s3="Idle",
        s4="No such server",
    )
    for n, session_id in enumerate(("s1", "s2", "s4"), 1):
        world.running(session_id, n)

    await world.show("s1", "remote")

    assert world.told("s2") == [_elsewhere("Release notes")]
    assert world.told("s1") == world.told("s3") == world.told("s4") == []
    text = world.slot("s2").messages[-1]["content"]
    assert "Release notes" in text and "remote" in text


@pytest.mark.asyncio
async def test_rf_row_32_a_chat_whose_turn_starts_later_is_told_once(
    runtime_fabric_on, monkeypatch, one_connection
):
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Release notes", s2="Bug triage")
    world.running("s1", 1)
    await world.show("s1", "remote")

    for _turn in range(2):
        rows.turn_admitted(world, world.slot("s2"), world.provider("s2"), person=True)  # type: ignore[arg-type]
    rows.turn_admitted(world, world.slot("s1"), world.provider("s1"), person=True)  # type: ignore[arg-type]

    assert world.told("s2") == [_elsewhere("Release notes")]
    assert world.told("s1") == []


@pytest.mark.asyncio
async def test_rf_row_32_a_link_the_engine_sends_again_is_told_once(
    runtime_fabric_on, monkeypatch, bound, one_connection
):
    """The engine opened a second link within the same second: its card replaces the first
    in the holder's chat, and nobody is told twice. A sign-in after that one ended is new."""
    world = _World(
        _runtime(s1=_ON, s2=_ON, s3=_ON), monkeypatch, s1="Plan", s2="Fix the parser", s3="Other"
    )
    world.running("s3", 1)
    await world.show("s2", "remote")
    first = world.slot("s2").messages[-1]["meta"]
    first["superseded"] = True
    first.pop("oauth_url")

    await world.show("s2", "remote", "flow-2")

    assert world.told("s1") == [_worker_row("Fix the parser")]
    assert world.told("s3") == [_elsewhere("Fix the parser")]
    world.slot("s2").messages[-1]["meta"]["completed"] = True
    await world.show("s2", "remote", "flow-3")
    assert len(world.told("s1")) == len(world.told("s3")) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["completed", "failed", "superseded", "expired", "card_owned"])
async def test_rf_row_32_no_row_names_a_card_that_is_not_open(
    runtime_fabric_on, monkeypatch, ended
):
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Release notes", s2="Bug triage")
    await world.show("s1", "remote")
    world.slot("s1").messages[-1]["meta"][ended] = True

    rows.turn_admitted(world, world.slot("s2"), world.provider("s2"), person=True)  # type: ignore[arg-type]

    assert world.told("s2") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("server", ["b", "a"], ids=["another-server", "the-same-server"])
async def test_rf_row_32_a_sign_in_in_line_names_the_one_it_waits_for(
    runtime_fabric_on, monkeypatch, server
):
    runtime = _runtime(s1={"a": "unsigned"}, s2={server: "unsigned"})
    resets = _Resets(runtime, monkeypatch)
    world = _World(runtime, monkeypatch, s1="Release notes", s2="Bug triage")
    rows.turn_admitted(world, world.slot("s2"), world.provider("s2"), person=True)  # type: ignore[arg-type]
    assert runtime.begin_mcp_sign_in("s1", "a") is True

    assert runtime.begin_mcp_sign_in("s2", server) is True

    token = "mcp_sign_in_in_line" if server == "b" else "mcp_sign_in_elsewhere"
    assert world.told("s2") == [
        {"notice": token, "server": server, "chat": "Release notes", "other": "a"}
    ]
    await resets.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", ["left", "re-attempt"])
async def test_rf_row_32_a_sign_in_in_line_behind_no_open_chat_says_so(
    runtime_fabric_on, monkeypatch, busy
):
    runtime = _runtime(s1={"a": "unsigned"}, s2={"b": "unsigned"})
    resets = _Resets(runtime, monkeypatch)
    monkeypatch.setattr(AcpRuntime, "reattempts_mcp_servers", property(lambda self: True))
    world = _World(runtime, monkeypatch, s1="Release notes", s2="Bug triage")
    rows.turn_admitted(world, world.slot("s2"), world.provider("s2"), person=True)  # type: ignore[arg-type]
    if busy == "left":
        assert runtime.begin_mcp_sign_in("s1", "a") is True
        del world._slots["chat-s1"]
    else:
        assert runtime.begin_mcp_reattempt("s1", "a") is True

    assert runtime.begin_mcp_sign_in("s2", "b") is True

    [row] = world.told("s2")
    assert row == {"notice": "mcp_sign_in_queued", "server": "b", "chat": "", "other": ""}
    await resets.close()


@pytest.mark.asyncio
async def test_rf_row_32_a_turn_admitted_before_the_card_is_told_though_its_prompt_is_not_sent(
    runtime_fabric_on, monkeypatch, one_connection
):
    """Admission found no card yet, and the engine owes this chat no answer yet."""
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Release notes", s2="Bug triage")
    world.running("s1", 1)
    turn = asyncio.get_running_loop().create_future()
    world.slot("s2").task = turn  # type: ignore[assignment]
    rows.turn_admitted(world, world.slot("s2"), world.provider("s2"), person=True)  # type: ignore[arg-type]
    assert world.told("s2") == []

    await world.show("s1", "remote")

    assert world.told("s2") == [_elsewhere("Release notes")]
    turn.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False], ids=["signed-in", "failed"])
async def test_rf_row_32_an_idle_chats_card_closes_when_its_sign_in_ends(
    runtime_fabric_on, monkeypatch, success
):
    """No turn reads the idle chat's queue, and its next turn drops what waits there."""
    world = _World(_runtime(s1=_ON), monkeypatch, s1="Release notes")
    rows.turn_admitted(world, world.slot("s1"), world.provider("s1"), person=True)  # type: ignore[arg-type]
    await world.show("s1", "remote")

    await lazy.settle_mid_session_sign_in(
        world.runtime, {"serverName": "remote", "success": success, "oauthFlowId": "flow-1"}
    )

    meta = world.slot("s1").messages[-1]["meta"]
    assert (bool(meta.get("completed")), bool(meta.get("failed"))) == (success, not success)
    assert world.runtime._session_queues["s1"].qsize() == 1, "a running turn still reads it"


@pytest.mark.asyncio
async def test_rf_row_32_off_the_end_goes_to_the_queue_alone(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    world = _World(_runtime(s1=_ON), monkeypatch, s1="Release notes")
    rows.turn_admitted(world, world.slot("s1"), world.provider("s1"), person=True)  # type: ignore[arg-type]
    await world.show("s1", "remote")

    await lazy.settle_mid_session_sign_in(
        world.runtime, {"serverName": "remote", "success": True, "oauthFlowId": "flow-1"}
    )

    assert "completed" not in world.slot("s1").messages[-1]["meta"]
    assert world.runtime._session_queues["s1"].qsize() == 1


# ── row 58: the conductor ───────────────────────────────────────────────────


@pytest.fixture
def bound(monkeypatch):
    """Worker chat ``chat-s2`` is bound to an item of conductor ``chat-s1``."""
    monkeypatch.setattr(
        work_ledger,
        "read_binding",
        lambda key, **_kw: ("chat-s1", "it_1") if key == "chat-s2" else None,
    )


@pytest.mark.asyncio
async def test_rf_row_58_a_workers_sign_in_is_named_in_its_conductors_chat(
    runtime_fabric_on, monkeypatch, bound
):
    """One row, though the conductor's own running turn holds the server too."""
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Plan", s2="Fix the parser")
    world.running("s1", 1)
    world.running("s2", 2)

    await world.show("s2", "remote")

    assert world.told("s1") == [_worker_row("Fix the parser")]
    assert "Fix the parser" in world.slot("s1").messages[-1]["content"]
    assert world.slot("s1")._queue == [], "a row for the person, never a turn for the model"


@pytest.mark.asyncio
async def test_rf_row_58_a_chat_an_agent_opened_tells_the_chat_that_opened_it(
    runtime_fabric_on, monkeypatch
):
    monkeypatch.setattr(work_ledger, "read_binding", lambda key, **_kw: None)
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Plan", s2="Helper")
    world.slot("s2")._created_by = "chat-s1"

    await world.show("s2", "remote")

    assert world.told("s1") == [_worker_row("Helper")]


def _publish(world: _World, session_id: str, monkeypatch, *waiting: str) -> None:
    """*session_id*'s chat publishes its session's MCP report, as at each turn's admission."""
    monkeypatch.setattr(
        chat_runner,
        "_session_mcp_report",
        lambda _p: SimpleNamespace(payload=lambda: {"awaiting_auth": list(waiting)}),
    )
    provider = world.provider(session_id)
    provider.capabilities = capabilities_for(ACP_BACKEND_KAS)
    mcp_session._publish_session_mcp_report(world, world.slot(session_id), provider)  # type: ignore[arg-type]


def _kinds(world: _World, session_id: str) -> list[str]:
    return [m["meta"]["kind"] for m in world.slot(session_id).messages]


@pytest.mark.asyncio
@pytest.mark.parametrize("named_before", [False, True], ids=["first", "after-a-persons-chat"])
async def test_rf_row_58_a_worker_that_starts_unsigned_is_named_to_its_conductor(
    runtime_fabric_on, monkeypatch, bound, named_before
):
    """One line in the conductor's chat however often the worker publishes, and one in the
    worker's own saying how: also once a person's plain chat named the server, after which
    main names it in no other chat of the run."""
    world = _World(
        _runtime(s1=_ON, s2=_ON, s4=_ON), monkeypatch, s1="Plan", s2="Fix the parser", s4="Mine"
    )
    if named_before:
        world.slot("s4")._origin = "user"
        _publish(world, "s4", monkeypatch, "remote")
        await asyncio.gather(*world._background_tasks)
        assert _kinds(world, "s4") == ["mcp_sign_in_needed"]
        assert world._mcp_sign_in_notice_servers == {"remote"}

    for _publishes in range(3):
        _publish(world, "s2", monkeypatch, "remote")
        await asyncio.gather(*world._background_tasks)

    assert world.told("s1") == [_worker_row("Fix the parser")]
    assert _kinds(world, "s2") == ["mcp_sign_in_needed"]
    assert world.slot("s2").messages[0]["meta"]["servers"] == ["remote"]


@pytest.mark.asyncio
async def test_rf_row_58_each_worker_and_each_server_is_named(runtime_fabric_on, monkeypatch):
    """A second worker on the same server, and a second server of a worker already named."""
    monkeypatch.setattr(work_ledger, "read_binding", lambda _key, **_kw: ("chat-s1", "it_1"))
    world = _World(_runtime(s1=_ON, s2=_ON, s3=_ON), monkeypatch, s1="Plan", s2="A", s3="B")

    for session_id, waiting in (("s2", ["remote"]), ("s3", ["remote"]), ("s2", ["remote", "x"])):
        _publish(world, session_id, monkeypatch, *waiting)
        await asyncio.gather(*world._background_tasks)

    assert world.told("s1") == [_worker_row("A"), _worker_row("B"), _worker_row("A", "x")]


@pytest.mark.asyncio
async def test_rf_row_58_a_card_and_an_unsigned_report_are_one_row(
    runtime_fabric_on, monkeypatch, bound
):
    """The server of an open card reads as waiting for a sign-in too, before and after it ends."""
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Plan", s2="Fix the parser")
    await world.show("s2", "remote")
    _publish(world, "s2", monkeypatch, "remote")
    assert not world._background_tasks
    world.runtime._mcp_lazy_sign_in_flows.clear()  # type: ignore[union-attr]

    _publish(world, "s2", monkeypatch, "remote")
    await asyncio.gather(*world._background_tasks)

    assert world.told("s1") == [_worker_row("Fix the parser")]


@pytest.mark.asyncio
async def test_rf_row_58_off_a_worker_that_starts_unsigned_tells_nobody_else(monkeypatch, bound):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Plan", s2="Fix the parser")

    _publish(world, "s2", monkeypatch, "remote")

    assert _kinds(world, "s2") == ["mcp_sign_in_needed"]
    assert not world._background_tasks and world.slot("s1").messages == []


# ── the failed card ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("fabric", ["1", "0"], ids=["on", "off"])
def test_rf_row_32_a_card_whose_engine_closed_says_open_a_new_chat(monkeypatch, fabric):
    """On, the engine's own words for it set ``new_chat``; another failure does not. Off,
    the engine never sends those words and nothing reads them."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    state = SimpleNamespace(broadcast_ws=lambda *_a: None)
    for error, new_chat in ((engine.new_chat_error(), fabric == "1"), ("denied", False)):
        slot = _ChatSlot("s1")
        slot.append("mcp_oauth", "sign in", "", meta={"server_name": "remote", "oauth_url": _URL})

        mcp_session._mark_mcp_oauth_completed(state, slot, "remote", success=False, error=error)  # type: ignore[arg-type]

        meta = slot.messages[0]["meta"]
        assert (meta["failed"], meta["error"]) == (True, error)
        assert meta.get("new_chat", False) is new_chat


@pytest.mark.asyncio
async def test_a_conductors_pending_window_is_loaded_before_its_row(
    runtime_fabric_on, monkeypatch, bound
):
    """A restored conductor's rows are still on disk: the read stays off the loop."""
    from kiro_crew.dashboard import state as dashboard_state

    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Plan", s2="Fix the parser")
    loaded: list[tuple[str, int]] = []

    async def load(slot: Any) -> None:
        loaded.append((slot.key, len(slot.messages)))

    monkeypatch.setattr(dashboard_state, "load_window_off_loop", load)
    world.running("s2", 2)
    await world.show("s2", "remote")

    assert loaded == [("chat-s1", 0)] and world.told("s1") == [_worker_row("Fix the parser")]


@pytest.mark.asyncio
@pytest.mark.parametrize("holder_app", ["", "other-app", "own-app"])
async def test_an_apps_chat_is_not_told_the_title_of_a_chat_it_may_not_read(
    runtime_fabric_on, monkeypatch, one_connection, holder_app
):
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Private plan", s2="Mine")
    world.slot("s1")._app, world.slot("s2")._app = holder_app, "own-app"
    world.running("s1", 1)
    world.running("s2", 2)

    await world.show("s1", "remote")

    (told,) = world.told("s2")
    text = world.slot("s2").messages[-1]["content"]
    if holder_app == "own-app":
        assert told["chat"] == "Private plan"
    else:
        assert (told["notice"], told["chat"]) == ("mcp_sign_in_unnamed", "")
        assert "Private plan" not in text and "another chat" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", [("their-app", "app"), ("", "cron")], ids=["app", "gateway"])
@pytest.mark.parametrize("in_line", [False, True])
async def test_a_persons_chat_names_no_chat_an_app_that_reads_it_may_not(
    runtime_fabric_on, monkeypatch, one_connection, holder, in_line
):
    """An app granted ``slots:user`` reads a person's chat, its rows' ``meta`` included."""
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Private plan", s2="Mine")
    world.slot("s1")._app, world.slot("s1")._origin = holder
    world.slot("s2")._origin = "user"

    if in_line:
        rows._in_line(world, world.slot("s2"), "b", "s1", "private-server")  # type: ignore[arg-type]
    else:
        world.running("s1", 1)
        await world.show("s1", "remote")
        rows.turn_admitted(world, world.slot("s2"), world.provider("s2"), person=True)  # type: ignore[arg-type]

    token, server = ("mcp_sign_in_queued", "b") if in_line else ("mcp_sign_in_unnamed", "remote")
    assert world.told("s2") == [{"notice": token, "server": server, "chat": "", "other": ""}]
    assert "rivate" not in repr(world.slot("s2").messages[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [True, False])
async def test_a_connections_card_stands_for_the_chats_only_while_connections_is_shown(
    runtime_fabric_on, monkeypatch, bound, shown
):
    from kiro_crew.config import live

    monkeypatch.setattr(live, "adopted", lambda: SimpleNamespace(connections_ui=shown))
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Plan", s2="Fix the parser")
    world.running("s2", 2)
    drawn = rows.card_drawn

    async def card_drawn(state: Any, slot: Any, client: Any, server: str) -> None:
        slot.messages[-1]["meta"]["card_owned"] = True
        await drawn(state, slot, client, server)

    monkeypatch.setattr(rows, "card_drawn", card_drawn)
    await world.show("s2", "remote")

    assert world.told("s1") == ([] if shown else [_worker_row("Fix the parser")])


@pytest.mark.asyncio
async def test_a_channel_conductor_is_told_of_its_workers_sign_in(runtime_fabric_on, monkeypatch):
    """Its board is under its channel key; its tab has another name."""
    monkeypatch.setattr(
        work_ledger,
        "read_binding",
        lambda key, **_kw: ("slack:D1:1.5", "it_1") if key == "chat-s2" else None,
    )
    world = _World(_runtime(s1=_ON, s2=_ON), monkeypatch, s1="Lead", s2="Fix the parser")
    lead = world.slot("s1")
    world._providers["slack:D1:1.5"] = world.provider("s1")
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key",
        lambda slot: "slack:D1:1.5" if slot is lead else slot.key,
    )
    world.running("s2", 2)

    await world.show("s2", "remote")

    assert world.told("s1") == [_worker_row("Fix the parser")]
