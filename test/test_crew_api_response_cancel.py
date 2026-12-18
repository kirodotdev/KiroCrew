"""``POST /v1/responses/{response_id}/cancel``: a running turn stopped by its owner.

The route runs around the same stand-in for ``_run_chat`` as ``test_crew_api_responses.py``.
``stop_slot_turn`` is the real one; only the session manager's ``stop_turn`` is a
stand-in, which cancels the turn's task or leaves it, as a test says.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import yaml
from test_crew_api_approvals import _background
from test_crew_api_approvals import _cancel as _end_tasks
from test_crew_api_approvals import _native
from test_crew_api_response_stream import _ask_stream
from test_crew_api_responses import _hermetic_home  # noqa: F401  (autouse: its own data home)
from test_crew_api_responses import (
    AS_OWNER,
    CALLERS,
    PATH,
    SPEC_DIR,
    _ask,
    _no_slot_left,
    _valid,
)
from test_crew_api_responses import client as _responses_client

from kiro_crew.acp.types import STOP_REASON_END_TURN
from kiro_crew.dashboard import crew_api_approval_records as approval_records
from kiro_crew.dashboard import crew_api_approvals as approvals
from kiro_crew.dashboard import crew_api_response_cancel as cancel
from kiro_crew.dashboard import crew_api_response_reads as reads
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.chat_api.turn_stop import stop_slot_turn
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.testing.wait import async_wait_until, await_until

client = _responses_client  # the route fixture of the POST tests
OPERATION = yaml.safe_load((SPEC_DIR / "crew-public.yaml").read_text(encoding="utf-8"))["paths"][
    cancel.CANCEL_PATH
]["post"]
DOCUMENTED = {int(status) for status in OPERATION["responses"]}
UNKNOWN = "resp_" + "0" * 32
APPROVALS = "/v1/crew/owner/approvals"


def _path(response_id: str) -> str:
    return f"{PATH}/{response_id}/cancel"


async def _cancel(client, response_id: str, headers: dict[str, str] | None = None):
    response = await client.post(
        _path(response_id), headers=AS_OWNER if headers is None else headers
    )
    return response, await response.json()


async def _cancelled(client, response_id: str) -> dict[str, Any]:
    response, body = await _cancel(client, response_id)
    assert response.status == 200, body
    assert 200 in DOCUMENTED
    _valid("Response", body)
    assert response.headers["X-Request-Id"].startswith("req_")
    assert response.headers["Crew-API-Version"] == "1.0"
    return body


def _refused(response, body: Any, status: int, code: str) -> None:
    assert response.status == status, body
    assert status in DOCUMENTED
    _valid("Error", body)
    assert body["error"]["code"] == code
    assert body["error"]["request_id"] == response.headers["X-Request-Id"]


async def _read(client, response_id: str) -> dict[str, Any]:
    response = await client.get(f"{PATH}/{response_id}", headers=AS_OWNER)
    assert response.status == 200
    return await response.json()


class _Running:
    """A turn that waits until it is released or stopped, and the engine's stop."""

    def __init__(self, client, asking: asyncio.Future, slot: Any, response_id: str) -> None:
        self.client = client
        self.asking = asking
        self.slot = slot
        self.id = response_id
        #: What the engine's stop saw when it was reached.
        self.stops: list[Any] = []

    def engine(self, outcome: str = "soft", *, cancels: bool = True, at_stop: Any = None) -> None:
        """What the session manager's ``stop_turn`` does when the stop reaches it."""

        async def _stop_turn(_key: str, **_kwargs: Any) -> str:
            self.stops.append(await at_stop() if at_stop is not None else None)
            if cancels:
                self.slot.task.cancel()
            return outcome

        self.client.state.sessions.stop_turn = _stop_turn
        self.client.state.sessions.compaction_in_flight = lambda _key: False

    async def answer(self) -> dict[str, Any]:
        """What the request that runs the turn was answered with."""
        answered = await await_until(self.asking, what="the answer")
        _response, body = answered
        # A stream's answer is its events; the last one carries the ``Response``.
        return body[-1]["response"] if isinstance(body, list) else body

    async def release(self) -> dict[str, Any]:
        self.client.turn.release.set()
        return await self.answer()


async def _running(client, ask: Any = None) -> _Running:
    client.turn.release = asyncio.Event()
    client.turn.started = asyncio.Event()
    asking = asyncio.ensure_future((ask or _ask)(client))
    await await_until(client.turn.started, what="the turn to start")
    (response_id,) = client.app[STORE_KEY].live
    running = _Running(client, asking, client.turn.entered[-1]["slot"], response_id)
    running.engine()
    return running


def _stops_asked(client) -> list[dict[str, Any]]:
    """Each engine stop's arguments, from here on."""
    sessions = client.state.sessions
    asked: list[dict[str, Any]] = []
    engine_stop = sessions.stop_turn

    async def _stop_turn(key: str, **kwargs: Any) -> str:
        asked.append(kwargs)
        return await engine_stop(key, **kwargs)

    sessions.stop_turn = _stop_turn
    return asked


def _compacting(client) -> list[dict[str, Any]]:
    """The running turn's session compacts from here on; each engine stop's arguments."""
    sessions = client.state.sessions
    sessions.is_compacting = lambda _key: True
    sessions.compaction_waits_for_turn = lambda _key: False
    return _stops_asked(client)


async def _approval(client, running: _Running, request_id: str = "rid") -> tuple[Any, str]:
    """A tool prompt the running turn waits on: its future and its ``apr_`` id."""
    future = _native(client.state, request_id, slot_key=running.slot.key)
    listed = await client.get(
        APPROVALS, params={"conversation": running.slot.key}, headers=AS_OWNER
    )
    (row,) = (await listed.json())["data"]
    return future, row["id"]


async def _approval_read(client, approval_id: str) -> tuple[str, Any, Any]:
    read = await client.get(f"{APPROVALS}/{approval_id}", headers=AS_OWNER)
    body = await read.json()
    assert read.status == 200, body
    return body["state"], body["expired_reason"], body["decided_by"]


async def _allow(client, approval_id: str) -> tuple[int, str]:
    answered = await client.post(
        f"{APPROVALS}/{approval_id}/decision", json={"decision": "allow"}, headers=AS_OWNER
    )
    body = await answered.json()
    return answered.status, body.get("error", {}).get("code", "")


def _on_disk(tmp_path) -> dict[str, tuple[str, Any]]:
    path = tmp_path / "member-records" / approval_records.APPROVALS_KIND / "state.json"
    rows = json.loads(path.read_text(encoding="utf-8"))["approvals"]
    return {row["id"]: (row["state"], row["expired_reason"]) for row in rows}


# -- the four answers ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_running_turn_is_stopped_and_answers_cancelled(client) -> None:
    running = await _running(client)
    body = await _cancelled(client, running.id)
    assert (body["id"], body["status"], body["output"]) == (running.id, "cancelled", [])
    assert len(running.stops) == 1
    # The request that ran the turn, a read and a second call all answer the same.
    assert await running.answer() == body
    assert await _read(client, running.id) == body
    assert await _cancelled(client, running.id) == body
    assert len(running.stops) == 1
    _no_slot_left(client)


@pytest.mark.parametrize("handed", ["before", "during"])
@pytest.mark.asyncio
async def test_cancel_stops_the_recovery_that_took_over_a_requests_own_session(
    client, monkeypatch, handed
) -> None:
    # A request's own session runs no other turn: the task that holds it, here a
    # recovery the turn handed itself to, is that turn's, and the cancel stops it.
    running = await _running(client)
    original = running.slot.task
    recovery = asyncio.ensure_future(asyncio.Event().wait())
    future, _approval_id = await _approval(client, running)
    index = approvals.gateway_approval_index(client.state)
    load = index.load

    async def _load_then_handoff():
        await load()
        running.slot.task = recovery

    if handed == "before":
        running.slot.task = recovery
    else:
        monkeypatch.setattr(index, "load", _load_then_handoff)
    monkeypatch.setattr(  # flake-ok: no wait is the case; the stop is checked, not its end
        cancel, "native_cancel_ack_timeout_secs", lambda: 0
    )
    try:
        await _cancelled(client, running.id)
        assert running.stops == [None]
        await await_until(asyncio.ensure_future(asyncio.wait({recovery})), what="the stop")
        assert recovery.cancelled()
        assert future.done()
    finally:
        running.slot.task = original
        future.cancel()
        recovery.cancel()
        await asyncio.gather(recovery, return_exceptions=True)
        await running.release()


@pytest.mark.asyncio
async def test_a_streamed_turn_is_stopped_and_its_stream_ends(client) -> None:
    running = await _running(client, _ask_stream)
    body = await _cancelled(client, running.id)
    assert body["status"] == "cancelled"
    assert await running.answer() == body
    conversation = body["conversation"]["id"]
    events = await client.get(
        "/v1/crew/events", params={"conversation": conversation, "since": 0}, headers=AS_OWNER
    )
    page = await events.json()
    # The one message is the turn's input: a cancelled turn has no reply to list.
    assert [event["type"] for event in page["events"]] == [
        "turn.started",
        "message.created",
        "turn.completed",
    ]
    last = page["events"][-1]
    assert (last["response"], last["data"]) == (running.id, {"result": "cancelled"})


@pytest.mark.asyncio
async def test_a_turn_that_had_ended_answers_its_state_unchanged(client) -> None:
    _response, answered = await _ask(client)
    client.state.sessions.stop_turn = None  # any stop would raise
    assert await _cancelled(client, answered["id"]) == answered
    assert await _cancelled(client, answered["id"]) == answered
    assert await _read(client, answered["id"]) == answered


@pytest.mark.asyncio
async def test_a_turn_that_ends_by_itself_as_the_stop_arrives_keeps_its_own_ending(client) -> None:
    running = await _running(client)
    client.turn.stop_reason = STOP_REASON_END_TURN

    async def _ends_meanwhile() -> None:
        client.turn.release.set()

    # The engine had no turn left to cancel: the answer was finished.
    running.engine("idle", cancels=False, at_stop=_ends_meanwhile)
    body = await _cancelled(client, running.id)
    assert body["status"] == "completed"
    assert body["output"][0]["content"][0]["text"] == "Done."
    assert await running.answer() == body


@pytest.mark.asyncio
@pytest.mark.parametrize("response_id", [UNKNOWN, "resp_1", "nope", "conv_" + "0" * 32])
async def test_an_id_that_names_no_turn_is_not_found(client, response_id) -> None:
    response, body = await _cancel(client, response_id)
    _refused(response, body, 404, "not_found")


@pytest.mark.asyncio
async def test_a_running_turn_that_is_not_kept_is_not_found_and_not_stopped(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(responses, "MAX_REQUEST_BYTES", 1)
    client.turn.release = asyncio.Event()
    asking = asyncio.ensure_future(_ask(client))
    await await_until(client.turn.started, what="the turn to start")
    slot = client.turn.entered[-1]["slot"]
    response, body = await _cancel(client, "resp_" + slot.key.removeprefix("resp-"))
    _refused(response, body, 404, "not_found")
    assert slot._stop_state == "idle"
    client.turn.release.set()
    _response, answered = await await_until(asking, what="the answer")
    assert answered["status"] == "completed"


@pytest.mark.asyncio
async def test_two_calls_at_once_answer_the_same(client) -> None:
    running = await _running(client)
    first, second = await asyncio.gather(
        _cancelled(client, running.id), _cancelled(client, running.id)
    )
    assert first == second == await running.answer()
    assert first["status"] == "cancelled"
    assert len(running.stops) == 1


@pytest.mark.asyncio
async def test_a_turn_not_ended_within_the_limit_answers_in_progress(client, monkeypatch) -> None:
    running = await _running(client)
    # The engine declines the stop: the session is compacting.
    running.engine("compacting", cancels=False)
    monkeypatch.setattr(  # flake-ok: no wait is the case; the turn ends only when released
        cancel, "native_cancel_ack_timeout_secs", lambda: 0
    )
    body = await _cancelled(client, running.id)
    assert (body["id"], body["status"], body["output"]) == (running.id, "in_progress", [])
    assert len(running.stops) == 1
    answered = await running.release()
    assert answered["status"] == "completed"
    assert await _cancelled(client, running.id) == answered


# -- who may call it -------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", CALLERS)
async def test_only_the_machine_owner_cancels_and_nothing_is_read_for_another(
    client, monkeypatch, caller
) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    running = await _running(client)
    store = client.app[STORE_KEY]
    reads: list[str] = []
    with monkeypatch.context() as patched:
        patched.setattr(store, "load", reads.append)
        for response_id in (running.id, UNKNOWN):
            response, body = await _cancel(client, response_id, headers=caller)
            _refused(response, body, 403, "owner_only")
    assert reads == [] and running.stops == []
    assert running.slot._stop_state == "idle"
    assert (await running.release())["status"] == "completed"


@pytest.mark.asyncio
async def test_the_spec_says_what_is_served_and_what_is_not(client) -> None:
    assert OPERATION["x-crew-status"] == "available"
    assert OPERATION["x-crew-available-to"] == ["owner", "app"]
    assert OPERATION["x-crew-stability"] == "preview"
    mark = OPERATION["x-crew-not-served-yet"]
    assert set(mark) == {"request-headers", "response-headers"}
    _response, answered = await _ask(client)
    # A key sent twice, and a body, change nothing: neither is read.
    keyed = {**AS_OWNER, "Idempotency-Key": "k1"}
    first = await client.post(_path(answered["id"]), headers=keyed, data=b"{not json")
    second = await client.post(_path(answered["id"]), headers=keyed)
    assert await first.json() == await second.json() == answered
    assert mark["request-headers"] == ["Idempotency-Key"]
    declared = set(OPERATION["responses"]["200"]["headers"])
    sent = {name for name in declared if name in first.headers}
    assert declared - sent == set(mark["response-headers"])
    assert mark["response-headers"] == sorted(mark["response-headers"])


def test_the_route_is_registered_as_the_owners_preview_route() -> None:
    operation = OWNER_ONLY_PUBLIC_ROUTES[cancel.CANCEL_PATH]
    assert operation == "crew_api.responses.cancel"
    access = route_access.ROUTES["POST", cancel.CANCEL_PATH]
    assert (access.action, access.tier) == (operation, route_access.PREVIEW)


@pytest.mark.asyncio
async def test_one_audit_row_names_the_turn(client, monkeypatch) -> None:
    monkeypatch.setattr(reads, "sel", lambda: client.audit)
    running = await _running(client)
    await _cancelled(client, running.id)
    await _cancel(client, UNKNOWN)
    rows = [
        call.kwargs["resources"]
        for call in client.audit.log_api_access.call_args_list
        if call.kwargs["operation"] == "crew_api.responses.cancel"
    ]
    assert rows == [f"response={running.id} found=yes", f"response={UNKNOWN} found=no"]


# -- the approval the turn waits on ----------------------------------------------------


@pytest.mark.asyncio
async def test_a_waiting_approval_reads_turn_cancelled_and_a_stopped_one_denied(
    client, tmp_path
) -> None:
    running = await _running(client)
    future, approval_id = await _approval(client, running)
    # Another session's prompt and a background request naming this session.
    other = _native(client.state, "rid", slot_key="other")
    background = await _background(client.state, "rid-bg", slot=running.slot.key)
    try:
        body = await _cancelled(client, running.id)
        assert body["status"] == "cancelled"
        assert await _approval_read(client, approval_id) == ("expired", "turn_cancelled", None)
        assert future.result() == "rejected_once"
        assert _on_disk(tmp_path)[approval_id] == ("expired", "turn_cancelled")
        assert not other.done() and not background.done()
    finally:
        await _end_tasks(background)
        other.cancel()
    await running.answer()

    # The dashboard's Stop on a turn that waits the same way.
    stopped = await _running(client)
    stopped_future, stopped_id = await _approval(client, stopped)
    await stop_slot_turn(client.state, stopped.slot)
    assert (await stopped.answer())["status"] == "cancelled"
    assert stopped_future.result() == "rejected"
    assert await _approval_read(client, stopped_id) == ("denied", None, None)
    assert await _approval_read(client, approval_id) == ("expired", "turn_cancelled", None)


@pytest.mark.asyncio
async def test_an_approval_the_cancel_ended_cannot_be_allowed_before_the_stop_lands(
    client,
) -> None:
    running = await _running(client)
    future, approval_id = await _approval(client, running)

    async def _answers_meanwhile() -> dict[str, Any]:
        # The stop has reached the engine and has not cancelled the turn yet.
        return {
            "refused": future.done() and future.result(),
            "record": await _approval_read(client, approval_id),
            "dashboard": client.state.resolve_approval("rid", True),
            "slot": client.state.resolve_slot_approval(
                running.slot, "rid", True, expected_future=future
            ),
            "owner": await _allow(client, approval_id),
        }

    running.engine(at_stop=_answers_meanwhile)
    await _cancelled(client, running.id)
    assert running.stops == [
        {
            "refused": "rejected_once",
            "record": ("expired", "turn_cancelled", None),
            "dashboard": False,
            "slot": False,
            "owner": (409, "approval_already_resolved"),
        }
    ]
    assert future.result() == "rejected_once"
    assert await _allow(client, approval_id) == (409, "approval_already_resolved")
    assert await _approval_read(client, approval_id) == ("expired", "turn_cancelled", None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "status"),
    [(None, "completed"), ([("error", "the model is unavailable", None)], "failed")],
)
async def test_a_turn_that_ends_by_itself_after_the_cancel_keeps_the_approvals_reading(
    client, monkeypatch, rows, status
) -> None:
    """The stop did not take: the turn goes on without the tool and ends by itself."""
    if rows is not None:
        client.turn.rows = rows
    running = await _running(client)
    future, approval_id = await _approval(client, running)
    running.engine("compacting", cancels=False)
    monkeypatch.setattr(  # flake-ok: no wait is the case; the turn ends only when released
        cancel, "native_cancel_ack_timeout_secs", lambda: 0
    )
    assert (await _cancelled(client, running.id))["status"] == "in_progress"
    assert (await running.release())["status"] == status
    assert (await _read(client, running.id))["status"] == status
    # The cancel refused the tool, so the approval reads as the cancel ended it.
    assert future.result() == "rejected_once"
    assert await _approval_read(client, approval_id) == ("expired", "turn_cancelled", None)
    assert await _allow(client, approval_id) == (409, "approval_already_resolved")


@pytest.mark.asyncio
async def test_an_approval_answered_before_the_cancel_keeps_its_answer(client) -> None:
    running = await _running(client)
    future, approval_id = await _approval(client, running)
    assert await _allow(client, approval_id) == (200, "")
    await _cancelled(client, running.id)
    assert future.result() == "approved"
    state, reason, decided_by = await _approval_read(client, approval_id)
    assert (state, reason, decided_by["via"]) == ("allowed", None, "api")


@pytest.mark.asyncio
async def test_with_the_approval_records_unreadable_the_turn_is_still_stopped(
    client, monkeypatch
) -> None:
    running = await _running(client)
    future = _native(client.state, "rid", slot_key=running.slot.key)

    def _unreadable(_path: Any) -> Any:
        raise OSError("the record file cannot be read")

    monkeypatch.setattr(approval_records, "load", _unreadable)
    body = await _cancelled(client, running.id)
    assert body["status"] == "cancelled"
    # Ended by the stop itself, as for any other caller.
    assert future.result() == "rejected"
    assert approvals.gateway_approval_index(client.state)._records == {}


@pytest.mark.asyncio
async def test_the_stop_is_the_one_a_caller_that_left_sends(client, monkeypatch) -> None:
    stops: list[dict[str, Any]] = []

    async def _stop(state: Any, slot: Any, **kwargs: Any) -> dict[str, Any]:
        stops.append(kwargs)
        return await stop_slot_turn(state, slot, **kwargs)

    monkeypatch.setattr(cancel, "stop_slot_turn", _stop)
    running = await _running(client)
    await _cancelled(client, running.id)
    assert stops == [{"source": "crew_api", "escalate": False}]


@pytest.mark.asyncio
async def test_the_approval_is_refused_before_the_stop_and_its_record_written_after(
    client, tmp_path, monkeypatch
) -> None:
    running = await _running(client)
    future, approval_id = await _approval(client, running)
    save = approval_records.save
    held: list[Any] = []

    async def _refused_and_not_yet_written() -> tuple[Any, Any, Any]:
        # A process that ended here: what the file holds, and what the next one reads.
        restarted = approvals.ApprovalIndex()
        await restarted.load()
        row = restarted._records[approval_id]
        return (
            future.done() and future.result(),
            _on_disk(tmp_path)[approval_id],
            (row["state"], row["expired_reason"]),
        )

    running.engine(at_stop=_refused_and_not_yet_written)
    with monkeypatch.context() as patched:
        # No write lands until the cancel has answered: each is kept for after it.
        patched.setattr(approval_records, "save", lambda path, rows: held.append((path, rows)))
        await _cancelled(client, running.id)
    assert running.stops == [("rejected_once", ("pending", None), ("expired", "gateway_restart"))]
    save(*held[-1])
    assert _on_disk(tmp_path)[approval_id] == ("expired", "turn_cancelled")


@pytest.mark.asyncio
async def test_the_conversations_stream_says_the_approval_ended_with_the_cancel(client) -> None:
    running = await _running(client)
    future = _native(client.state, "rid", slot_key=running.slot.key)
    records = approvals.gateway_approval_index(client.state)._records
    # The turn read its own prompt and gave it a record, which it then announces.
    await async_wait_until(
        lambda: any(r["slot"] == running.slot.key for r in records.values()),
        describe=lambda: "the turn never recorded its own prompt",
    )
    body = await _cancelled(client, running.id)
    await running.answer()
    assert future.result() == "rejected_once"
    events = await client.get(
        "/v1/crew/events",
        params={"conversation": body["conversation"]["id"], "since": 0},
        headers=AS_OWNER,
    )
    page = await events.json()
    kinds = [event["type"] for event in page["events"]]
    assert kinds == [
        "turn.started",
        "approval.requested",
        "approval.decided",
        "message.created",
        "turn.completed",
    ]
    requested, decided = page["events"][1], page["events"][2]
    assert decided["data"] == {
        "approval_id": requested["data"]["approval_id"],
        "state": "expired",
        "expired_reason": "turn_cancelled",
    }
    assert page["events"][-1]["data"] == {"result": "cancelled"}


@pytest.mark.asyncio
async def test_an_approval_the_turn_had_not_announced_is_announced_by_the_cancel(
    client, monkeypatch
) -> None:
    announce = responses._TurnStream.approvals_raised
    refused = asyncio.Event()
    reads: list[str] = []

    async def _the_turn_comes_late(stream: Any, state: Any, slot_key: str, asked) -> None:
        # The turn's own read of its prompt, held until the cancel has refused it.
        reads.append(slot_key)
        await refused.wait()
        await announce(stream, state, slot_key, asked)

    async def _the_stop_is_reached() -> None:
        refused.set()

    monkeypatch.setattr(responses._TurnStream, "approvals_raised", _the_turn_comes_late)
    running = await _running(client)
    running.engine(at_stop=_the_stop_is_reached)
    future = _native(client.state, "rid", slot_key=running.slot.key)
    await async_wait_until(lambda: bool(reads), describe=lambda: "the turn never read its prompt")
    body = await _cancelled(client, running.id)
    await running.answer()
    assert future.result() == "rejected_once"
    events = await client.get(
        "/v1/crew/events",
        params={"conversation": body["conversation"]["id"], "since": 0},
        headers=AS_OWNER,
    )
    page = await events.json()
    assert [event["type"] for event in page["events"]][:3] == [
        "turn.started",
        "approval.requested",
        "approval.decided",
    ]
    assert page["events"][2]["data"]["expired_reason"] == "turn_cancelled"
