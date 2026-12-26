"""When a question may open with no dashboard: only while the machine owner was sent the
whole pending list, in the answer of one ``GET``, in the last 60 seconds. A read of one
chat or of a page, a ``HEAD``, a refused read and an answer whose client left before all of
it was sent do not count, nor does an event stream or another caller's request. A form and
a link wait whatever was read.

``clock`` is the clock of the 60 seconds alone. A card's own deadline has another one.
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any

import pytest
import test_crew_api_questions as kit
from test_crew_api_approvals import AS_OWNER, CALLERS

from kiro_crew.dashboard import crew_api_events as events
from kiro_crew.dashboard import crew_api_question_index as index
from kiro_crew.dashboard import crew_api_questions as routes
from kiro_crew.dashboard import interaction_coordinator as coordinator
from kiro_crew.dashboard.handlers import browser_card_ask
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.testing.wait import async_wait_until, await_until

client = kit.client  # the route fixture of the question routes
_hermetic_home = kit._hermetic_home

HOUR = 3600.0


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(index, "monotonic", clock)
    return clock


async def _open(state: Any) -> int | None:
    return await state.open_agent_ask("a1", kit.SLOT, kit.SESSION, kit.ASKED)


async def _opens_no_card(client) -> None:
    """The tool is told at once that nobody can answer, and nothing waits."""
    assert await _open(client.state) == 0
    assert client.state._agent_asks == {}
    assert await client.state.wait_agent_ask("a1", kit.SESSION, 0) is None


async def _opens_a_card(client) -> None:
    assert await _open(client.state) == 1
    outcome = await client.state.wait_agent_ask("a1", kit.SESSION, 0)
    assert outcome["status"] == "pending"


async def _read(client, clock: _Clock, how: str) -> None:
    """What the owner's client did before the question is asked."""
    if how == "never":
        return
    if how == "chat-only":
        await kit._listed(client, chat=await kit._chat_of(client))
        return
    await kit._listed(client)
    if how == "restart":
        # The index is kept in memory only.
        del client.state.__dict__["_crew_api_question_index"]
    elif how != "just-read":
        clock.now += float(how)


def _dashboard(client, monkeypatch) -> None:
    async def reached(_kind: str, _payload: Any) -> int:
        return 1

    monkeypatch.setattr(client.state, "deliver_ws_owners", reached)


def _served(monkeypatch, module: Any, check: str) -> list[tuple[Any, Any]]:
    """Each request *module* judges with its owner check, and the task that serves it."""
    real, served = getattr(module, check), []

    async def noted(request: Any, operation: str) -> Any:
        served.append((request, request.task))
        return await real(request, operation)

    monkeypatch.setattr(module, check, noted)
    return served


def _keep_handlers_running(client) -> None:
    """Let a handler go on after its client left, as the gateway's own server does."""
    client.server.runner.server.handler_cancellation = False


async def _leave(held: asyncio.Future[Any], request: Any) -> None:
    """The client of *held* disconnects, and the server has seen it."""
    held.cancel()
    await await_until(asyncio.gather(held, return_exceptions=True), what="the client's request")
    await async_wait_until(lambda: request.transport is None)


class _SlowConnection:
    """The connection of *request*, which holds every byte written until :meth:`take`. It
    makes the writer wait past the limit set on it, as a real transport does."""

    def __init__(self, request: Any, monkeypatch) -> None:
        self.request, self.task = request, request.task
        self.held, self.send = b"", request.transport.write
        self.limit()
        monkeypatch.setattr(request.transport, "write", self.write)
        monkeypatch.setattr(request.transport, "set_write_buffer_limits", self.limit)

    def limit(self, high: int | None = None, low: int | None = None) -> None:
        self.high = 64 * 1024 if high is None else high

    def write(self, data: bytes) -> None:
        self.held += data
        if len(self.held) > self.high:
            self.request.protocol.pause_writing()

    def take(self) -> None:
        self.send(self.held)
        self.request.protocol.resume_writing()


async def _many_forms(client, count: int) -> None:
    await asyncio.gather(*(kit._elicit(client, f"rid-{number}") for number in range(count)))


# -- T1: a dashboard is open -----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["never", "just-read", "59", "61", "chat-only", "restart"])
async def test_on_a_dashboard_a_card_opens_and_no_read_is_asked_for(
    client, clock, monkeypatch, how
):
    async def asked(*_args: Any) -> bool:
        raise AssertionError("the owner's read was judged with a dashboard open")

    await _read(client, clock, how)
    _dashboard(client, monkeypatch)
    monkeypatch.setattr(coordinator, "owner_read_covers", asked)
    await _opens_a_card(client)


# -- T2: how long one read counts ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("how", "opens"),
    [("never", False), ("just-read", True), ("59", True), ("60", True), ("61", False)],
)
async def test_a_read_of_the_whole_list_counts_for_sixty_seconds(client, clock, how, opens):
    await _read(client, clock, how)
    await (_opens_a_card if opens else _opens_no_card)(client)


@pytest.mark.asyncio
async def test_a_read_opens_a_question_and_never_a_browser_steps_card(client, clock):
    await _read(client, clock, "just-read")
    step = {"method": "Storage.getCookies"}
    refused = await browser_card_ask.open_card(client.state, kit.SESSION, "cdp", step)
    assert refused["code"] == "needs_person"
    assert client.state._agent_asks == {}
    assert index.gateway_question_index(client.state).questions() == []
    await _opens_a_card(client)
    [row] = await kit._listed(client)
    assert row["questions"][0]["question"] == kit.ASKED[0]["question"]


# -- T3 to T5: which read is one of the whole list ---------------------------------------------


# Each is answered 200, with nothing waiting. The tests below have the reads that need a
# waiting question, a client that leaves, a refusal or another caller.
READS = [
    pytest.param("GET", {}, True, id="get"),
    pytest.param("GET", {"state": "pending"}, True, id="get-pending"),
    pytest.param("GET", {"limit": "100"}, True, id="get-limit-100"),
    pytest.param("GET", {"chat": ""}, False, id="get-empty-chat"),
    pytest.param("GET", {"state": "declined"}, False, id="get-declined"),
    pytest.param("GET", {"state": "expired"}, False, id="get-expired"),
    pytest.param("GET", {"state": "withdrawn"}, False, id="get-withdrawn"),
    pytest.param("HEAD", {}, False, id="head"),
    pytest.param("HEAD", {"state": "pending"}, False, id="head-pending"),
    pytest.param("HEAD", {"limit": "100"}, False, id="head-limit-100"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "params", "opens"), READS)
async def test_one_get_of_the_whole_pending_list_counts(client, method, params, opens):
    response = await client.request(method, kit.LIST, params=params, headers=AS_OWNER)
    assert response.status == 200
    await (_opens_a_card if opens else _opens_no_card)(client)


@pytest.mark.asyncio
async def test_the_read_that_counts_is_answered_as_any_other(client):
    counts = await client.get(kit.LIST, headers=AS_OWNER)
    other = await client.get(kit.LIST, params={"chat": ""}, headers=AS_OWNER)
    assert counts.headers["Content-Type"] == other.headers["Content-Type"]
    assert counts.headers["Cache-Control"] == other.headers["Cache-Control"] == "no-store"
    assert await counts.read() == await other.read()


@pytest.mark.asyncio
async def test_a_client_that_pages_counts_on_no_page_and_one_read_of_both_does(client):
    await _many_forms(client, 2)
    _status, page = await kit._get(client, limit="1")
    assert page["has_more"] is True
    await _opens_no_card(client)
    _status, page = await kit._get(client, limit="1", after=page["last_id"])
    assert page["has_more"] is False
    await _opens_no_card(client)
    _status, page = await kit._get(client, limit="2")
    assert page["has_more"] is False
    await _opens_a_card(client)


@pytest.mark.asyncio
async def test_a_list_of_exactly_the_highest_limit_counts_in_one_read(client):
    await _many_forms(client, routes.LIMIT_MAX)
    _status, page = await kit._get(client, limit=str(routes.LIMIT_MAX))
    assert (len(page["data"]), page["has_more"]) == (routes.LIMIT_MAX, False)
    await _opens_a_card(client)


@pytest.mark.asyncio
async def test_past_the_highest_limit_no_card_opens_and_the_waiting_ones_are_untouched(client):
    await _many_forms(client, routes.LIMIT_MAX + 1)
    limit = str(routes.LIMIT_MAX)
    _status, first = await kit._get(client, limit=limit)
    _status, last = await kit._get(client, limit=limit, after=first["last_id"])
    assert (first["has_more"], last["has_more"]) == (True, False)
    await _opens_no_card(client)
    rows = [*first["data"], *last["data"]]
    waiting = index.gateway_question_index(client.state).waiting()
    assert len(waiting) == routes.LIMIT_MAX + 1
    assert [row["id"] for row in rows] == [question.id for question in waiting]
    assert {row["state"] for row in rows} == {index.PENDING}
    answered = await kit._answer(client, rows[-1]["id"], kit.ACCEPT[index.FORM])
    assert answered[0] == 200


@pytest.mark.asyncio
async def test_a_client_gone_before_its_read_is_answered_does_not_count(client, monkeypatch):
    _keep_handlers_running(client)
    served = _served(monkeypatch, routes, "_host_owner_refusal")
    real, reading, release = index.owner_chats, asyncio.Event(), asyncio.Event()

    async def held_read(state: Any) -> Any:
        chats = await real(state)
        reading.set()
        await release.wait()
        return chats

    with monkeypatch.context() as patch:
        patch.setattr(index, "owner_chats", held_read)
        held = asyncio.ensure_future(client.get(kit.LIST, headers=AS_OWNER))
        await await_until(reading, what="the read of the chat list")
        [(request, task)] = served
        await _leave(held, request)
        release.set()
        await async_wait_until(task.done)
    await _opens_no_card(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["write-fails", "closed-while-written"])
async def test_a_client_gone_while_its_read_is_written_does_not_count(client, monkeypatch, how):
    _keep_handlers_running(client)
    real, tasks = routes._host_owner_refusal, []

    async def broken(request: Any, operation: str) -> Any:
        async def fails(*_args: Any) -> None:
            raise ConnectionResetError("the client left")

        async def closes() -> None:
            request.transport.abort()

        if how == "write-fails":
            request.writer.write_eof = fails
        else:
            request.writer.drain = closes
        tasks.append(request.task)
        return await real(request, operation)

    monkeypatch.setattr(routes, "_host_owner_refusal", broken)
    read = asyncio.ensure_future(client.get(kit.LIST, headers=AS_OWNER))
    await await_until(asyncio.gather(read, return_exceptions=True), what="the client's request")
    assert tasks
    await async_wait_until(lambda: all(task.done() for task in tasks))
    await _opens_no_card(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("leaves", [False, True], ids=["taken", "client-left"])
async def test_a_read_counts_only_once_its_last_byte_is_sent(client, monkeypatch, leaves):
    _keep_handlers_running(client)
    real, slow = routes._host_owner_refusal, []

    async def slowed(request: Any, operation: str) -> Any:
        slow.append(_SlowConnection(request, monkeypatch))
        return await real(request, operation)

    monkeypatch.setattr(routes, "_host_owner_refusal", slowed)
    read = asyncio.ensure_future(client.get(kit.LIST, headers=AS_OWNER))
    await async_wait_until(lambda: read.done() or (slow and slow[0].held))
    [connection] = slow
    await _opens_no_card(client)
    if leaves:
        await _leave(read, connection.request)
        await async_wait_until(connection.task.done)
        await _opens_no_card(client)
    else:
        connection.take()
        assert (await await_until(read, what="the answer")).status == 200
        await _opens_a_card(client)


@pytest.mark.asyncio
async def test_a_read_of_one_chat_does_not_count_for_that_chat(client):
    await kit._listed(client, chat=await kit._chat_of(client))
    await _opens_no_card(client)


@pytest.mark.asyncio
async def test_a_read_of_ended_questions_or_of_one_question_does_not_count(client):
    await kit._elicit(client)
    [question] = index.gateway_question_index(client.state).questions()
    assert (await kit._get(client, f"{kit.LIST}/{question.id}"))[0] == 200
    await kit._listed(client, state="answered")
    await _opens_no_card(client)


# -- T6: a restart -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_read_from_before_a_restart_does_not_count(client, tmp_path, monkeypatch):
    await kit._listed(client)
    after = kit._state(tmp_path, monkeypatch)
    after.get_or_create_slot(kit.SLOT, origin=SlotOrigin.USER)
    assert await _open(after) == 0
    assert after._agent_asks == {}
    await _opens_a_card(client)


# -- T7: an event stream -----------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", ["sse-open", "wait-open", "wait-left"])
async def test_an_event_stream_or_a_wait_opens_no_card(client, monkeypatch, stream):
    _keep_handlers_running(client)
    served = _served(monkeypatch, events, "refused")
    headers = dict(AS_OWNER)
    if stream == "sse-open":
        headers["Accept"] = events.SSE
    held = asyncio.ensure_future(
        client.get(
            events.PATH,
            params={"questions": "true", "since": "0", "wait": str(events.WAIT_MAX_SECS)},
            headers=headers,
        )
    )
    waits = client.server.app[events.CONVERSATIONS_KEY].events.waits
    await async_wait_until(lambda: waits.get(events.OWNER_COUNT) == 1 or held.done())
    assert waits == {events.OWNER_COUNT: 1}
    [(request, _task)] = served
    if stream == "wait-left":
        await _leave(held, request)
    try:
        await _opens_no_card(client)
    finally:
        if stream == "sse-open":
            (await await_until(held, what="the stream's headers")).close()
        held.cancel()
        await await_until(asyncio.gather(held, return_exceptions=True), what="the stream's end")


# -- T8: many chats ----------------------------------------------------------------------------


async def _read_many_chats(client) -> None:
    for number in range(50):
        assert await kit._listed(client, chat=f"chat_{number:032x}") == []
    await kit._listed(client, chat=await kit._chat_of(client))


def _kept(state: Any) -> tuple[set[str], dict[str, Any]]:
    """What the gateway holds: the names of its parts, and the question index's values."""
    of_index = vars(index.gateway_question_index(state))
    values = {name: value for name, value in of_index.items() if name != "on_end"}
    return set(vars(state)), copy.deepcopy(values)


@pytest.mark.asyncio
async def test_reads_of_many_chats_leave_nothing_kept(client):
    # A read that never counts, so whatever a first request sets up is there.
    await kit._listed(client, state="answered")
    before = _kept(client.state)
    await _read_many_chats(client)
    assert _kept(client.state) == before


@pytest.mark.asyncio
async def test_reads_of_many_chats_open_no_card(client):
    await _read_many_chats(client)
    await _opens_no_card(client)


# -- T9: another caller, or a refused request ---------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("caller", CALLERS)
async def test_another_callers_read_does_not_count(client, monkeypatch, caller, method):
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    assert (await client.request(method, kit.LIST, headers=caller)).status == 403
    await _opens_no_card(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [{"state": "open"}, {"limit": "0"}, {"after": "que_unknown"}])
async def test_a_refused_read_of_the_owner_does_not_count(client, params):
    assert (await kit._get(client, **params))[0] == 400
    await _opens_no_card(client)


@pytest.mark.asyncio
async def test_a_read_that_could_not_be_answered_does_not_count(client, monkeypatch):
    async def unreadable(_state: Any) -> Any:
        raise OSError("disk")

    with monkeypatch.context() as patch:
        patch.setattr(index, "owner_chats", unreadable)
        assert (await kit._get(client))[0] == 503
    await _opens_no_card(client)


# -- T10: a card that is open -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_open_card_waits_on_when_the_client_reads_no_more(client, clock):
    question = await kit._ask(client, index.CHOICE)
    clock.now += HOUR
    outcome = await client.state.wait_agent_ask("a1", kit.SESSION, 0)
    assert outcome["status"] == "pending"
    assert (await kit._answer(client, question, kit.ACCEPT[index.CHOICE]))[0] == 200
    assert (await client.state.wait_agent_ask("a1", kit.SESSION, 0))["status"] == "answered"


# -- T11: something changes while the read is judged ---------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["read-expires", "chat-hidden"])
async def test_no_card_opens_when_what_was_judged_changes_meanwhile(
    client, clock, monkeypatch, change
):
    await kit._listed(client)
    clock.now += 59
    real, ran = index.owner_chats, []

    async def interrupted(state: Any) -> Any:
        chats = await real(state)
        ran.append(change)
        if change == "read-expires":
            clock.now += 2
        else:
            kit._hide(state._slots[kit.SLOT], "incognito")
        return chats

    monkeypatch.setattr(index, "owner_chats", interrupted)
    await _opens_no_card(client)
    assert ran == [change]


@pytest.mark.asyncio
@pytest.mark.parametrize("covers", [True, False])
async def test_a_card_withdrawn_while_the_read_is_judged_is_not_shown(client, monkeypatch, covers):
    async def withdrawn(state: Any, *_args: Any) -> bool:
        assert state.withdraw_agent_ask("a1", kit.SESSION) is True
        return covers

    monkeypatch.setattr(coordinator, "owner_read_covers", withdrawn)
    await _opens_no_card(client)
    assert index.gateway_question_index(client.state).questions() == []


@pytest.mark.asyncio
async def test_a_chat_list_that_cannot_be_read_opens_no_card(client, monkeypatch, caplog):
    async def unreadable(_state: Any) -> Any:
        raise OSError("a path on this disk")

    await kit._listed(client)
    monkeypatch.setattr(index, "owner_chats", unreadable)
    await _opens_no_card(client)
    assert "OSError" in caplog.text and "a path on this disk" not in caplog.text


# -- T12: a form or a link ------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("dashboard", [False, True], ids=["no-dashboard", "dashboard"])
@pytest.mark.parametrize("how", ["never", "just-read", "61", "chat-only", "restart"])
@pytest.mark.parametrize("kind", [index.FORM, index.LINK])
async def test_a_form_or_a_link_waits_whatever_was_read(
    client, clock, monkeypatch, kind, how, dashboard
):
    await _read(client, clock, how)
    if dashboard:
        _dashboard(client, monkeypatch)
    waiting = await kit._elicit(client, link=kind == index.LINK)
    clock.now += HOUR
    assert not waiting.done()
    [row] = await kit._listed(client)
    assert (row["kind"], row["state"]) == (kind, index.PENDING)
    assert (await kit._answer(client, row["id"], kit.ACCEPT[kind]))[0] == 200
    await await_until(waiting, what="the answered ask")
