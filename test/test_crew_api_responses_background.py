"""``POST /v1/responses`` with ``background: true``: answered ``queued`` at once, the
turn runs on without the request, and its end is one event on the caller's instance
stream."""

from __future__ import annotations

import asyncio
import threading
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_responses import AS_OWNER, ASK, PATH, _ask, _no_slot_left, _valid
from test_crew_api_responses import client as _responses_client

from kiro_crew.dashboard import crew_api_instance_events as instance_events
from kiro_crew.dashboard import crew_api_response_background as backgrounds
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard.crew_api_grant_turn import GrantTurn
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

client = _responses_client  # the route fixture of the POST /v1/responses tests

BACKGROUND = {**ASK, "background": True}


def _ends() -> list[dict[str, Any]]:
    events = instance_events.gateway_instance_log().events_after(
        instance_events.OWNER_STREAM, 0, 100
    )["events"]
    return [event for event in events if event["type"] in instance_events.RESPONSE_ENDS]


async def _read(client, response_id: str) -> dict[str, Any]:
    response = await client.get(f"{PATH}/{response_id}", headers=AS_OWNER)
    assert response.status == 200
    return await response.json()


@pytest.mark.asyncio
async def test_a_background_turn_is_queued_at_once_and_read_until_it_ends(client) -> None:
    client.turn.release = asyncio.Event()
    response, body = await _ask(client, BACKGROUND)
    # Answered while the turn still waits: nobody released it.
    assert response.status == 200, body
    _valid("Response", body)
    assert body["status"] == "queued"
    assert client.turn.started.is_set() and not client.turn.release.is_set()
    running = await _read(client, body["id"])
    assert running["status"] == "in_progress"
    assert _ends() == []

    client.turn.release.set()
    await async_wait_until(_ends, off_loop=True)
    (event,) = _ends()
    assert event["type"] == "response.completed"
    assert event["response"] == body["id"]
    assert event["conversation"] == body["conversation"]["id"]
    assert event["data"] == {"status": "completed"}
    ended = await _read(client, body["id"])
    assert ended["status"] == "completed"
    assert ended["output"][0]["content"][0]["text"] == "Done."
    _no_slot_left(client)


@pytest.mark.asyncio
async def test_a_background_turn_that_fails_ends_with_response_failed(client) -> None:
    client.turn.raises = RuntimeError("engine gone")
    response, body = await _ask(client, BACKGROUND)
    assert response.status == 200, body
    await async_wait_until(_ends, off_loop=True)
    (event,) = _ends()
    assert event["response"] == body["id"]
    assert event["type"] == "response." + event["data"]["status"]
    assert event["data"]["status"] != "completed"
    # The id it was answered with reads as ended, as the event says, never as gone.
    assert (await _read(client, body["id"]))["status"] == event["data"]["status"]


@pytest.mark.asyncio
async def test_a_failed_background_turn_holds_its_conversation_until_it_is_kept(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY

    conversations = client.app[CONVERSATIONS_KEY]
    record = responses._record
    held: list[bool] = []

    async def _watched(store: Any, response: dict[str, Any], *args: Any, **kw: Any) -> bool:
        held.append(conversations.is_busy(response["conversation"]["id"]))
        return await record(store, response, *args, **kw)

    monkeypatch.setattr(responses, "_record", _watched)
    client.turn.raises = RuntimeError("engine gone")
    _response, body = await _ask(client, BACKGROUND)
    await async_wait_until(_ends, off_loop=True)
    # No continuation or delete can take the conversation before the failed turn is kept.
    assert held == [True]
    assert not conversations.is_busy(body["conversation"]["id"])


def test_a_lease_end_is_a_reason_the_record_keeps(client) -> None:
    from kiro_crew.dashboard import crew_api_response_records as records

    response = {
        "id": "resp_" + "0" * 32,
        "object": "response",
        "created_at": 1,
        "status": "cancelled",
        "model": "writer",
        "output": [],
        "error": None,
        "incomplete_details": None,
        "metadata": {},
        "usage": None,
        "crew": {"ignored_parameters": []},
    }
    backgrounds.ended_unverified(response)
    records._check_response(response, response["id"])


def test_an_ended_grant_gets_no_end_event_and_an_unreadable_one_a_loss(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_bot_wake as wake

    log = instance_events.gateway_instance_log()
    lost: list[str] = []
    monkeypatch.setattr(log, "lost", lost.append)
    monkeypatch.setattr(log, "announce", lambda *_a, **_k: pytest.fail("an end was written"))
    monkeypatch.setattr(wake, "_grant_stream_open", lambda _stream: False)
    backgrounds._write_end("grt_" + "a" * 32, None, "resp_" + "0" * 32, "completed")
    assert lost == []
    monkeypatch.setattr(wake, "_grant_stream_open", lambda _stream: None)
    backgrounds._write_end("grt_" + "a" * 32, None, "resp_" + "0" * 32, "completed")
    assert lost == ["grt_" + "a" * 32]


@pytest.mark.asyncio
async def test_a_background_turn_marks_its_stream_before_it_is_queued(client) -> None:
    client.turn.release = asyncio.Event()
    _response, body = await _ask(client, BACKGROUND)
    assert body["status"] == "queued"
    log = instance_events.gateway_instance_log()
    assert log.prepared(instance_events.OWNER_STREAM)
    assert backgrounds._RUNNING[instance_events.OWNER_STREAM] == 1
    client.turn.release.set()
    await async_wait_until(_ends, off_loop=True)
    await async_wait_until(lambda: not backgrounds._RUNNING)


@pytest.mark.asyncio
async def test_a_stop_while_the_stream_is_prepared_refuses_the_turn(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_bot_wake as wake

    preparing, release = threading.Event(), threading.Event()
    prepare = backgrounds._prepare

    def _held(stream: str) -> None:
        prepare(stream)
        preparing.set()
        assert release.wait(default_timeout())

    monkeypatch.setattr(backgrounds, "_prepare", _held)
    asked = asyncio.ensure_future(_ask(client, BACKGROUND))
    try:
        await async_wait_until(preparing.is_set)
        await wake.lose_running_wakes(client.app)
        await backgrounds.lose_running_backgrounds(client.app)
    finally:
        release.set()
    response, body = await await_until(asked, what="the refusal")
    assert response.status == 503, body
    assert body["error"]["code"] == "instance_unavailable"
    assert client.turn.entered == []
    assert not backgrounds._RUNNING


def test_new_turns_are_refused_before_the_running_ones_are_marked_lost() -> None:
    from kiro_crew.dashboard.crew_api_bot_wake import lose_running_wakes
    from kiro_crew.dashboard.crew_api_events import close_event_waits
    from kiro_crew.dashboard.crew_api_response_background import lose_running_backgrounds
    from kiro_crew.dashboard.routes import crew_api

    app = web.Application()
    crew_api.register(app)
    steps = [
        step
        for step in app.on_shutdown
        if step in (lose_running_wakes, lose_running_backgrounds, close_event_waits)
    ]
    assert steps == [lose_running_wakes, lose_running_backgrounds, close_event_waits]


@pytest.mark.parametrize("end", ["announce_end", "lose_end"])
@pytest.mark.asyncio
async def test_a_stop_while_an_end_is_being_written_marks_its_stream_lost(
    client, monkeypatch, end
) -> None:
    from kiro_crew.dashboard import crew_api_bot_wake as wake

    writing, release = threading.Event(), threading.Event()
    lost: list[set[str]] = []

    def _held(*_args: Any) -> None:
        writing.set()
        assert release.wait(default_timeout())

    async def _not_kept(*_args: Any, **_kwargs: Any) -> bool:
        return False

    if end == "announce_end":
        monkeypatch.setattr(backgrounds, "_write_end", _held)
    else:
        monkeypatch.setattr(responses, "_record", _not_kept)
        monkeypatch.setattr(wake, "_lose", _held)
    _response, body = await _ask(client, BACKGROUND)
    assert body["status"] == "queued"
    try:
        await async_wait_until(writing.is_set)
        # The turn's task is over: only the write is left.
        await async_wait_until(lambda: not backgrounds._TURNS)
        monkeypatch.setattr(wake, "_lose", lost.append)
        await backgrounds.lose_running_backgrounds(client.app)
    finally:
        release.set()
    assert lost == [{instance_events.OWNER_STREAM}]
    await async_wait_until(lambda: not backgrounds._RUNNING)


@pytest.mark.asyncio
async def test_a_background_turn_refused_before_it_starts_is_the_requests_answer(
    client,
) -> None:
    response, body = await _ask(client, {**BACKGROUND, "model": "nobody"})
    assert response.status == 404
    assert body["error"]["code"] == "model_not_found"
    assert client.turn.entered == []
    assert _ends() == []


@pytest.mark.asyncio
async def test_background_with_stream_is_not_served(client) -> None:
    response, body = await _ask(client, {**BACKGROUND, "stream": True})
    assert response.status == 422
    assert body["error"]["code"] == "capability_unavailable"
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_second_background_turn_in_a_busy_conversation_is_a_409(client) -> None:
    client.turn.release = asyncio.Event()
    _response, first = await _ask(client, BACKGROUND)
    conversation = first["conversation"]["id"]
    response, body = await _ask(client, {**BACKGROUND, "conversation": conversation})
    assert response.status == 409, body
    assert body["error"]["code"] == "response_in_progress"
    client.turn.release.set()
    await async_wait_until(_ends, off_loop=True)
    # The conversation was let go when the turn ended, not when its request did.
    await async_wait_until(lambda: not backgrounds._TURNS)
    response, body = await _ask(client, {**ASK, "conversation": conversation})
    assert response.status == 200, body


def test_an_end_event_checks_its_own_shape() -> None:
    good = {
        "seq": 1,
        "event_id": "evt_" + "0" * 32,
        "type": "response.cancelled",
        "conversation": None,
        "response": "resp_" + "0" * 32,
        "created_at": 1,
        "data": {"status": "cancelled"},
    }
    assert instance_events._checked(good, 0) == good
    for bad in (
        {"response": None},
        {"data": {"status": "completed"}},
        {"data": {"status": "cancelled", "text": "x"}},
        # A corrupt line is a gap the reader resyncs over, never a crash.
        {"data": {"status": None}},
        {"data": ["status"]},
        # A status no end has, and an id the gateway never gives a response.
        {"type": "response.failed", "data": {"status": "in_progress"}},
        {"response": "resp_"},
    ):
        with pytest.raises(ValueError):
            instance_events._checked({**good, **bad}, 0)
    # Other events still carry no response.
    with pytest.raises(ValueError):
        instance_events._checked(
            {**good, "type": "grant.revoked", "data": {}, "response": "resp_" + "0" * 32}, 0
        )


@pytest.mark.asyncio
async def test_a_retry_of_a_running_background_turn_answers_it_as_it_reads(client) -> None:
    client.turn.release = asyncio.Event()
    keyed = {**AS_OWNER, "Idempotency-Key": "bg-retry-1"}
    _response, first = await _ask(client, BACKGROUND, keyed)
    response, again = await _ask(client, BACKGROUND, keyed)
    assert response.status == 200, again
    assert again["id"] == first["id"]
    assert again["status"] == "in_progress"
    assert len(client.turn.entered) == 1
    client.turn.release.set()
    await async_wait_until(_ends, off_loop=True)


@pytest.mark.asyncio
async def test_a_background_reply_that_cannot_be_kept_ends_once_as_failed(
    client, monkeypatch
) -> None:
    record = responses._record
    tries: list[str] = []
    ends: list[str] = []

    async def _first_refused(store: Any, response: dict[str, Any], *args: Any, **kw: Any) -> bool:
        tries.append(response["status"])
        return len(tries) > 1 and await record(store, response, *args, **kw)

    ended_with = responses._TurnStream.ended_with

    def _counted(self: Any, listed: Any, result: str) -> Any:
        ends.append(result)
        return ended_with(self, listed, result)

    monkeypatch.setattr(responses, "_record", _first_refused)
    monkeypatch.setattr(responses._TurnStream, "ended_with", _counted)
    _response, body = await _ask(client, BACKGROUND)
    await async_wait_until(_ends, off_loop=True)
    (event,) = _ends()
    assert tries == ["completed", "failed"]
    # One end per turn, and it names what a read finds.
    assert ends == ["failed"]
    assert event["data"] == {"status": "failed"}
    assert (await _read(client, body["id"]))["status"] == "failed"


@pytest.mark.asyncio
async def test_a_background_turn_with_no_readable_record_marks_its_stream_lost(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_bot_wake as wake

    async def _not_kept(*_args: Any, **_kwargs: Any) -> bool:
        return False

    lost: list[set[str]] = []
    monkeypatch.setattr(responses, "_record", _not_kept)
    monkeypatch.setattr(wake, "_lose", lost.append)
    await _ask(client, BACKGROUND)
    await async_wait_until(lambda: lost, off_loop=True)
    # No end names a response no read can find: the caller is told to resync.
    assert lost == [{instance_events.OWNER_STREAM}]
    assert _ends() == []


@pytest.mark.asyncio
async def test_a_lease_whose_grant_works_holds_and_one_that_does_not_stops_the_turn(
    monkeypatch,
) -> None:
    from kiro_crew.dashboard import crew_api_response_cancel as cancel

    answers = iter([True, False])
    over = asyncio.Event()
    turn = GrantTurn("grt_a", "member-1", "read")
    asked: list[GrantTurn] = []
    stopped: list[tuple[str, list[dict[str, Any]]]] = []
    finished: list[str] = []

    def _continues(asked_of: GrantTurn) -> bool:
        asked.append(asked_of)
        return next(answers)

    async def _stop(_state: Any, _store: Any, grant_id: str, _request: Any, entries: Any) -> int:
        stopped.append((grant_id, entries))
        over.set()
        await asyncio.sleep(0)  # the turn's end cancels the lease while this stop runs
        finished.append(grant_id)
        return 1

    monkeypatch.setattr(backgrounds, "LEASE_SECS", 0)
    monkeypatch.setattr(backgrounds, "_may_continue", _continues)
    monkeypatch.setattr(cancel, "_stop_turns_of_grant", _stop)
    entry: dict[str, Any] = {}
    lease = backgrounds.hold_lease(None, None, turn, entry)
    await await_until(over, what="the lease's stop")
    lease.cancel()
    await async_wait_until(lambda: finished == ["grt_a"])
    assert asked == [turn, turn]
    assert entry[backgrounds.LEASE_LOST] is True
    assert stopped == [("grt_a", [entry])]
    kept = {"status": "cancelled", "incomplete_details": None}
    backgrounds.ended_unverified(kept)
    assert kept == {"status": "incomplete", "incomplete_details": {"reason": "grant_unverified"}}


WITHHELD_ERROR = "the turn failed; its message is not shown to this caller"


@pytest.mark.parametrize(
    "ended, shown",
    [
        (("completed", None, None), ("incomplete", None, {"reason": "grant_unverified"})),
        (("cancelled", None, None), ("cancelled", None, None)),
        (
            ("incomplete", None, {"reason": "turn_time_limit"}),
            ("incomplete", None, {"reason": "turn_time_limit"}),
        ),
        (
            ("failed", {"code": "server_error", "message": "what the turn said"}, None),
            ("failed", {"code": "server_error", "message": WITHHELD_ERROR}, None),
        ),
    ],
    ids=["completed", "cancelled", "incomplete", "failed"],
)
def test_a_withheld_answer_says_how_the_turn_ended_and_nothing_it_said(ended, shown) -> None:
    said = {"id": "resp_1", "metadata": {"k": "v"}, "output": [{"text": "what the turn said"}]}
    response = {**said, **dict(zip(("status", "error", "incomplete_details"), ended))}
    given = backgrounds.withheld(response)
    assert given == {
        "id": "resp_1",
        "metadata": {"k": "v"},
        "output": [],
        **dict(zip(("status", "error", "incomplete_details"), shown)),
    }
    # The record's own ``Response`` is left as it is.
    assert (response["output"], response["error"]) == (said["output"], ended[1])


@pytest.mark.parametrize("status", ["completed", "failed", "incomplete"])
def test_a_turn_that_ended_by_itself_keeps_that_end_when_a_stop_lands_late(status) -> None:
    kept = {"status": status, "incomplete_details": {"reason": "turn_time_limit"}}
    backgrounds.ended_unverified(kept)
    assert kept == {"status": status, "incomplete_details": {"reason": "turn_time_limit"}}


@pytest.mark.asyncio
async def test_a_turn_its_caller_already_cancels_keeps_that_end(monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_response_cancel as cancel

    stop = AsyncMock(return_value=1)
    monkeypatch.setattr(cancel, "_stop_turns_of_grant", stop)
    entry: dict[str, Any] = {cancel.STOP_ASKED: True}
    assert await backgrounds.stop_unverified(None, None, "grt_a", [entry]) == 1
    stop.assert_awaited_once()
    assert backgrounds.LEASE_LOST not in entry


@pytest.mark.asyncio
@pytest.mark.parametrize("answers, holds", [([None, None, True], True), ([None, False], False)])
async def test_an_approval_being_updated_is_asked_again_before_it_is_believed(
    monkeypatch, answers, holds
) -> None:
    monkeypatch.setattr(backgrounds, "UNSETTLED_PAUSE_SECS", 0)
    left = list(answers)
    assert await backgrounds.holds_once_settled(lambda: left.pop(0)) is holds
    assert left == []


@pytest.mark.asyncio
async def test_an_approval_that_never_settles_does_not_hold(monkeypatch) -> None:
    monkeypatch.setattr(backgrounds, "UNSETTLED_PAUSE_SECS", 0)
    asked: list[None] = []
    assert await backgrounds.holds_once_settled(lambda: asked.append(None)) is False
    assert len(asked) == backgrounds.UNSETTLED_TRIES + 1


def test_a_grant_record_that_cannot_be_read_does_not_hold_the_lease(monkeypatch) -> None:
    from kiro_crew.dashboard import local_authorization

    def _unreadable() -> Any:
        raise OSError("gone")

    monkeypatch.setattr(local_authorization, "gateway_local_authorization", _unreadable)
    assert backgrounds._may_continue(GrantTurn("grt_a", "member-1", "read")) is False


@pytest.mark.asyncio
async def test_a_background_turn_is_stopped_by_cancel(client) -> None:
    client.turn.release = asyncio.Event()  # never set: only the cancel ends this turn
    _response, body = await _ask(client, BACKGROUND)
    slot = client.turn.entered[0]["slot"]

    async def _stop_turn(_key: str, **_kwargs: Any) -> str:
        slot.task.cancel()
        return "soft"

    client.state.sessions.stop_turn = _stop_turn
    client.state.sessions.compaction_in_flight = lambda _key: False
    cancelled = await client.post(f"{PATH}/{body['id']}/cancel", headers=AS_OWNER)
    assert cancelled.status == 200, await cancelled.text()
    await async_wait_until(_ends, off_loop=True)
    (event,) = _ends()
    assert event["response"] == body["id"]
    assert event["data"]["status"] in {"cancelled", "incomplete", "failed"}
    assert (await _read(client, body["id"]))["status"] == event["data"]["status"]


@pytest.mark.asyncio
async def test_a_background_turn_too_large_to_keep_is_refused(client, monkeypatch) -> None:
    monkeypatch.setattr(responses, "MAX_REQUEST_BYTES", 1)
    response, body = await _ask(client, BACKGROUND)
    assert (response.status, body["error"]["code"]) == (413, "payload_too_large")
    assert client.turn.entered == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "works, status, code",
    [(False, 403, "insufficient_scope"), (None, 503, "instance_unavailable")],
)
async def test_a_background_turn_whose_grant_ended_or_cannot_be_read_does_not_start(
    client, monkeypatch, works, status, code
) -> None:
    from kiro_crew.dashboard import crew_api_bot_wake

    monkeypatch.setattr(crew_api_bot_wake, "_grant_stream_open", lambda _stream: works)
    response, body = await _ask(client, BACKGROUND)
    assert (response.status, body["error"]["code"]) == (status, code)
    assert client.turn.entered == []
