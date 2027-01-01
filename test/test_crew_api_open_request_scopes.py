"""What an app's open request may still be sent, and may still change, once the owner takes
away what it was let in for.

The requests run on the real routes behind the real token auth, under a real grant record.
Each withdrawal is made on that record while the request is open: while a turn's caller
reads or waits, while a finished turn's stream is read back, while a read builds its answer, and
while a request's body is still on its way.
"""

from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import Future
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_installed_grant_routes as _routes
from aiohttp import web
from test_crew_api_app_credential import _bearer
from test_crew_api_installed_grant_routes import ALL, APP, OTHER_APP, OWNER, _on, _tok
from test_crew_api_response_withdrawal import (
    UNVERIFIED,
    WITHDRAWN,
    _change,
    _lease_checked,
    _withdraw,
)

from kiro_crew.dashboard import crew_api_auth, crew_api_grant_turn, crew_api_owner
from kiro_crew.dashboard import crew_api_response_background as backgrounds
from kiro_crew.dashboard import crew_api_response_reads as reads
from kiro_crew.dashboard import crew_api_response_stream as events_of
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY
from kiro_crew.dashboard.crew_api_file_records import STORE_KEY as FILES_STORE
from kiro_crew.dashboard.crew_api_idempotency import STORE_KEY as KEYS_STORE
from kiro_crew.dashboard.crew_api_response_cancel import stop_ended_grant_turns
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.testing.wait import async_wait_until, await_until

_hermetic_home = _routes._hermetic_home
_a_real_install_of_each_app = _routes._a_real_install_of_each_app
audit = _routes.audit
clear_nonces = _routes.clear_nonces
clock = _routes.clock
enabled = _routes.enabled
real = _routes.real
rows = _routes.rows
store = _routes.store

PATH = "/v1/responses"
ASKED = {"model": "alpha", "input": "Tell me"}
#: What the caller's stream ends on for each withdrawal: its next request's own refusal.
REFUSED = {
    "bots_chat": "insufficient_scope",
    "responses_write": "insufficient_scope",
    "only_this_bot": "model_not_found",
    "bot_deleted": "model_not_found",
    "app_off": "grant_paused",
    "revoked": "token_revoked",
}


@pytest.fixture
def grant_id(real, store, monkeypatch) -> str:
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    monkeypatch.setattr(backgrounds, "UNSETTLED_PAUSE_SECS", 0)

    async def _stop_turn(key: str, **_kwargs: Any) -> str:
        for entered in real.turn.entered:
            if entered["slot"].key in key or key in entered["slot"].key:
                entered["slot"].task.cancel()
        return "soft"

    real.state.sessions.stop_turn = _stop_turn
    real.state.sessions.compaction_in_flight = lambda _key: False
    return _on(store)


def _events(text: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]


async def _next(answer: Any) -> dict[str, Any]:
    """The next event of a stream still being sent."""
    while True:
        line = (
            await await_until(asyncio.ensure_future(answer.content.readline()), what="an event")
        ).decode()
        assert line, "the stream ended"
        if line.startswith("data: {"):
            return json.loads(line[6:])


def _live(real) -> dict[str, dict[str, Any]]:
    return real.state._crew_api_response_store.live


async def _kept(real, response_id: str) -> dict[str, Any]:
    await async_wait_until(lambda: response_id not in _live(real))
    record = await asyncio.to_thread(real.app[STORE_KEY].load, response_id)
    assert record is not None
    return record["response"]


def _say(real, text: str) -> None:
    real.turn.entered[-1]["slot"].append("chunk", text, "chunk")


# -- a turn whose caller waits ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [kind for kind, _ended in WITHDRAWN])
async def test_a_stream_ends_with_the_refusal_and_its_turn_stops(
    real, store, monkeypatch, grant_id, kind
) -> None:
    real.turn.release = asyncio.Event()  # never set: only a stop ends the turn
    answer = await real.post(PATH, headers=_bearer(_tok(store)), json={**ASKED, "stream": True})
    assert answer.status == 200
    response_id = (await _next(answer))["response"]["id"]
    assert (await _next(answer))["type"] == "response.in_progress"
    await await_until(real.turn.started, what="the turn")

    await _withdraw(kind, monkeypatch, store, grant_id)
    _say(real, "text the owner no longer gives. ")
    rest = _events(
        (await await_until(asyncio.ensure_future(answer.read()), what="the end")).decode()
    )

    assert [event["type"] for event in rest] == ["error"]
    assert (rest[0]["code"], rest[0]["sequence_number"]) == (REFUSED[kind], 2)
    kept = await _kept(real, response_id)
    assert (kept["status"], kept["incomplete_details"]) == UNVERIFIED


@pytest.mark.asyncio
async def test_a_reader_that_leaves_on_the_refusal_keeps_the_turns_end(
    real, store, monkeypatch, grant_id
) -> None:
    """Closing on an ``error`` event is what a client does: the turn was still taken away."""
    write = responses.write_sse_or_abort

    async def _write(request: web.Request, resp: web.StreamResponse, frame: bytes) -> None:
        await write(request, resp, frame)
        if b'"type": "error"' in frame or b'"type":"error"' in frame:
            raise ConnectionResetError

    monkeypatch.setattr(responses, "write_sse_or_abort", _write)
    real.turn.release = asyncio.Event()  # never set: only a stop ends the turn
    answer = await real.post(PATH, headers=_bearer(_tok(store)), json={**ASKED, "stream": True})
    response_id = (await _next(answer))["response"]["id"]
    await await_until(real.turn.started, what="the turn")
    await _withdraw("only_this_bot", monkeypatch, store, grant_id)
    _say(real, "text the owner no longer gives. ")
    await await_until(asyncio.ensure_future(answer.read()), what="the end")
    kept = await _kept(real, response_id)
    assert (kept["status"], kept["incomplete_details"]) == UNVERIFIED


@pytest.mark.asyncio
async def test_what_a_stream_sent_before_the_withdrawal_stays_sent(
    real, store, monkeypatch, grant_id
) -> None:
    real.turn.release = asyncio.Event()
    answer = await real.post(PATH, headers=_bearer(_tok(store)), json={**ASKED, "stream": True})
    await await_until(real.turn.started, what="the turn")
    _say(real, "The first line is long enough to leave the redactor.\n" * 8)
    seen = []
    while not seen or seen[-1]["type"] != "response.output_text.delta":
        seen.append(await _next(answer))
    await _withdraw("responses_write", monkeypatch, store, grant_id)
    _say(real, "SECOND " * 80)
    rest = _events(
        (await await_until(asyncio.ensure_future(answer.read()), what="the end")).decode()
    )
    assert rest[-1]["type"] == "error"
    assert "SECOND" not in json.dumps(rest)
    assert "response.completed" not in [event["type"] for event in rest]


def _line(n: int) -> str:
    return f"Line {n} of the reply. " + "word " * 40 + "\n"


DELTA = b"event: response.output_text.delta"


@pytest.mark.asyncio
async def test_what_one_wake_finds_ready_is_judged_and_written_once(
    real, store, monkeypatch, grant_id
) -> None:
    """Every write has its one judgement, and nothing waits for more events to come."""
    from kiro_crew.dashboard.crew_api_turn_withdrawal import TurnHold

    sent: list[bytes] = []
    judged: list[int] = []
    write, ask = responses.write_sse_or_abort, TurnHold.error_now

    async def _write(request: web.Request, resp: web.StreamResponse, frame: bytes) -> None:
        sent.append(frame)
        await write(request, resp, frame)

    async def _ask(self: TurnHold) -> dict[str, str] | None:
        judged.append(len(sent))
        return await ask(self)

    monkeypatch.setattr(responses, "write_sse_or_abort", _write)
    monkeypatch.setattr(TurnHold, "error_now", _ask)
    real.turn.release = asyncio.Event()
    answer = await real.post(PATH, headers=_bearer(_tok(store)), json={**ASKED, "stream": True})
    await await_until(real.turn.started, what="the turn")
    # One row alone is sent, with none to follow it.
    _say(real, _line(0))
    got = [await _next(answer)]
    while got[-1]["type"] != "response.output_text.delta":
        got.append(await _next(answer))
    before = len(sent)
    for n in range(1, 101):
        _say(real, _line(n))
    while "Line 100 " not in "".join(e.get("delta", "") for e in got):
        got.append(await _next(answer))
    together = sent[before:]
    assert len(together) == 1, [len(frame) for frame in together]
    assert together[0].count(DELTA) == 100
    real.turn.release.set()
    text = (await await_until(asyncio.ensure_future(answer.read()), what="the end")).decode()
    got += _events(text)
    assert got[-1]["type"] == "response.completed"
    assert [event["sequence_number"] for event in got] == list(range(len(got)))
    # A judgement before each write, and no other.
    assert judged == list(range(len(sent)))


def test_a_write_holds_whole_frames_up_to_its_bound(monkeypatch) -> None:
    frames = [b"a" * 4, b"b" * 4, b"c" * 20, b"d" * 4, b"e" * 6]
    held = list(events_of.writes(frames, 10))
    assert held == [(0, 2, b"aaaabbbb"), (2, 3, b"c" * 20), (3, 5, b"ddddeeeeee")]
    assert [part for _first, _end, part in events_of.writes(frames, 0)] == frames
    assert list(events_of.writes([])) == []
    monkeypatch.setattr(events_of, "WRITE_BYTES", 10)
    assert list(events_of.writes(frames)) == held


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [kind for kind, _ended in WITHDRAWN])
async def test_a_json_answer_keeps_its_id_and_not_the_output(
    real, store, monkeypatch, grant_id, kind
) -> None:
    """The turn ran: its caller is told so, or it would send the request again."""
    checked = _lease_checked(monkeypatch)
    real.turn.release = asyncio.Event()
    asking = asyncio.ensure_future(
        real.post(PATH, headers=_bearer(_tok(store)), json={**ASKED, "metadata": {"k": "v"}})
    )
    await await_until(real.turn.started, what="the turn")
    # The lease's first check is over: one that read the change would stop the turn.
    await await_until(checked, what="the lease's first check")
    await _withdraw(kind, monkeypatch, store, grant_id)
    real.turn.release.set()
    answer = await await_until(asking, what="the answer")
    body = await answer.json()
    assert answer.status == 200, body
    assert (body["status"], body["incomplete_details"]) == UNVERIFIED
    assert (body["output"], body["metadata"]) == ([], {"k": "v"})
    # The record is what the turn was, for a caller that is given the grant back.
    kept = await _kept(real, body["id"])
    assert (kept["status"], kept["output"][0]["content"][0]["text"]) == ("completed", "Done.")


@pytest.mark.asyncio
async def test_a_token_that_ran_out_during_its_turn_takes_nothing_away(
    real, store, clock, grant_id
) -> None:
    real.turn.release = asyncio.Event()
    asking = asyncio.ensure_future(real.post(PATH, headers=_bearer(_tok(store)), json=ASKED))
    await await_until(real.turn.started, what="the turn")
    clock.now += la.ACCESS_TTL_SECS + 1
    real.turn.release.set()
    body = await (await await_until(asking, what="the answer")).json()
    assert (body["status"], body["output"][0]["content"][0]["text"]) == ("completed", "Done.")


@pytest.mark.asyncio
async def test_a_turn_is_not_refused_while_its_app_is_being_updated(
    real, store, monkeypatch, grant_id
) -> None:
    from kiro_crew.apps import crew_api_grant

    real.turn.release = asyncio.Event()
    asking = asyncio.ensure_future(real.post(PATH, headers=_bearer(_tok(store)), json=ASKED))
    await await_until(real.turn.started, what="the turn")
    unreadable = [None] * 6
    approved = crew_api_grant._approved_now
    monkeypatch.setattr(
        crew_api_grant,
        "_approved_now",
        lambda name: unreadable.pop() if unreadable else approved(name),
    )
    real.turn.release.set()
    body = await (await await_until(asking, what="the answer")).json()
    assert body["status"] == "completed", body
    assert not unreadable


@pytest.mark.asyncio
async def test_a_read_is_not_refused_while_its_app_is_being_updated(
    real, store, monkeypatch, grant_id
) -> None:
    from kiro_crew.apps import crew_api_grant

    token = _tok(store)
    done = await (await real.post(PATH, headers=_bearer(token), json=ASKED)).json()
    unreadable: list[None] = []
    approved = crew_api_grant._approved_now
    monkeypatch.setattr(
        crew_api_grant,
        "_approved_now",
        lambda name: unreadable.pop() if unreadable else approved(name),
    )
    judge = crew_api_owner.route_refusal_now

    async def _update_first(*args: Any, **kwargs: Any) -> web.Response | None:
        unreadable.extend([None] * 6)
        return await judge(*args, **kwargs)

    monkeypatch.setattr(crew_api_owner, "route_refusal_now", _update_first)
    read = await real.get(f"{PATH}/{done['id']}", headers=_bearer(token))
    assert (read.status, await read.json()) == (200, done)
    assert not unreadable


def test_a_no_read_while_an_update_was_ending_is_asked_again(monkeypatch) -> None:
    """The first read met the files mid-swap; the update ended before the second."""
    said = [False, True]
    monkeypatch.setattr(backgrounds, "_approval_settled", lambda _grant: True)
    assert backgrounds.told_once_settled(lambda: said.pop(0), "grt_a") is True
    assert backgrounds.told_once_settled(lambda: False, "grt_a") is False
    monkeypatch.setattr(backgrounds, "_approval_settled", lambda _grant: False)
    assert backgrounds.told_once_settled(lambda: False, "grt_a") is None


def test_a_turn_refused_between_two_attempts_starts_no_other() -> None:
    from kiro_crew.dashboard.crew_api_grant_turn import GrantTurn
    from kiro_crew.dashboard.crew_api_turn_withdrawal import TurnHold

    entry: dict[str, Any] = {}
    hold = TurnHold({}, None, None, GrantTurn("grt_a", "m-alpha", "read"), entry)  # type: ignore[arg-type]
    hold.stop(running=False)
    # ``STOP_ASKED`` is what the second attempt asks before it starts.
    assert entry == {backgrounds.STOP_ASKED: True, backgrounds.LEASE_LOST: True}
    kept = {"status": "cancelled", "incomplete_details": None}
    hold.mark(kept)
    assert kept == {"status": "incomplete", "incomplete_details": {"reason": "grant_unverified"}}


@pytest.mark.asyncio
async def test_the_owners_change_stops_that_grants_waiting_turn_alone(
    real, store, monkeypatch, grant_id
) -> None:
    checked = _lease_checked(monkeypatch)

    async def _held(headers: dict[str, str]) -> "asyncio.Future[Any]":
        ran = len(real.turn.entered)
        checked.clear()
        asked = asyncio.ensure_future(real.post(PATH, headers=headers, json=ASKED))
        await async_wait_until(lambda: len(real.turn.entered) > ran)
        await await_until(checked, what="the lease's first check")
        return asked

    real.turn.release = asyncio.Event()
    other_grant = _on(store, OTHER_APP)
    mine = await _held(_bearer(_tok(store)))
    theirs = await _held(_bearer(_tok(store, OTHER_APP)))
    # Every lease is past its first check: only the owner's change is left to stop a turn.
    asked_of: list[str] = []
    may_continue = backgrounds._may_continue
    monkeypatch.setattr(
        backgrounds,
        "_may_continue",
        lambda turn: asked_of.append(turn.grant_id) or may_continue(turn),
    )
    assert await stop_ended_grant_turns(real.state) == 0
    await _withdraw("responses_write", monkeypatch, store, grant_id)
    assert await stop_ended_grant_turns(real.state) == 1
    body = await (await await_until(mine, what="the stopped turn")).json()
    assert (body["status"], body["output"]) == ("incomplete", [])
    assert not theirs.done()
    assert [entry[backgrounds.LEASED].grant_id for entry in _live(real).values()] == [other_grant]
    real.turn.release.set()
    body = await (await await_until(theirs, what="the other app's turn")).json()
    assert body["status"] == "completed"


# -- a finished turn sent again ------------------------------------------------------------


def _narrow(store, grant_id: str, left: list[str]) -> None:
    """Leave the app's grant *left*, and see that it is what the record now gives."""
    installed.narrow(store, APP, left, caller="app_lifecycle")
    assert set((store.grant(grant_id) or {"scopes": []})["scopes"]) == set(left)


def _off_the_loop(change: Any, *args: Any, **kwargs: Any) -> Any:
    """Make the owner's *change* from a hook that cannot await: on the event loop the
    grant record refuses a change while another thread holds it."""
    done: Future[Any] = Future()

    def _make() -> None:
        try:
            done.set_result(change(*args, **kwargs))
        except BaseException as exc:
            done.set_exception(exc)

    threading.Thread(target=_make, daemon=True).start()
    return done.result(timeout=30)


def _withdraw_after_a_frame(monkeypatch, store, grant_id: str, *kinds: str) -> None:
    sent = reads.write_sse_or_abort

    async def _write(request: Any, resp: Any, frame: bytes) -> None:
        await sent(request, resp, frame)
        if kinds:
            left, taken = [s for s in ALL if s not in kinds], tuple(kinds)
            if taken == ("revoked",):
                await asyncio.to_thread(store.revoke_grant, grant_id, caller=OWNER)
            else:
                await asyncio.to_thread(_narrow, store, grant_id, left)

    monkeypatch.setattr(reads, "write_sse_or_abort", _write)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "taken, code",
    [
        (("responses:write",), ""),  # ``conversations:read`` still reads the turn
        (("conversations:read",), ""),  # and so does ``responses:write``
        (("responses:write", "conversations:read"), "insufficient_scope"),
        (("revoked",), "token_revoked"),
    ],
)
async def test_a_replay_stops_at_the_event_after_the_withdrawal(
    real, store, monkeypatch, grant_id, taken, code
) -> None:
    headers = _bearer(_tok(store))
    made = await (await real.post(PATH, headers=headers, json=ASKED)).json()
    whole = _events(
        await (await real.get(f"{PATH}/{made['id']}?stream=true", headers=headers)).text()
    )
    # One event a write: this asks where the stream stops, not how many events share one.
    monkeypatch.setattr(events_of, "WRITE_BYTES", 1, raising=False)
    _withdraw_after_a_frame(monkeypatch, store, grant_id, *taken)
    answer = await real.get(f"{PATH}/{made['id']}?stream=true&starting_after=1", headers=headers)
    got = _events(await answer.text())
    if not code:
        assert got == whole[2:]
        return
    assert got[0] == whole[2]
    assert [(e["type"], e.get("code"), e["sequence_number"]) for e in got[1:]] == [
        ("error", code, 3)
    ]


@pytest.mark.asyncio
async def test_a_long_replay_is_judged_once_per_bounded_write(
    real, store, monkeypatch, grant_id
) -> None:
    real.turn.rows = [("chunk", _line(n), None) for n in range(600)]
    headers = _bearer(_tok(store))
    answer = await real.post(PATH, headers=headers, json={**ASKED, "stream": True})
    first = _events(await answer.text())
    sent: list[bytes] = []
    judged: list[int] = []
    write, refusal = reads.write_sse_or_abort, reads._refusal_of

    async def _write(request: Any, resp: Any, frame: bytes) -> None:
        sent.append(frame)
        await write(request, resp, frame)

    async def _refusal(*args: Any) -> web.Response | None:
        judged.append(len(sent))
        return await refusal(*args)

    monkeypatch.setattr(reads, "write_sse_or_abort", _write)
    monkeypatch.setattr(reads, "_refusal_of", _refusal)
    path = f"{PATH}/{first[0]['response']['id']}?stream=true"
    again = _events(await (await real.get(path, headers=headers)).text())
    assert again == first
    assert judged == list(range(len(sent)))
    assert 4 <= len(sent) < len(first) / 10
    for frame in sent:
        assert len(frame) <= 64 * 1024 or frame.count(b"\n\n") == 1


# -- a stop its caller waits on --------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["", "responses_write", "revoked"])
async def test_a_cancel_says_the_turn_stopped_without_its_output(
    real, store, monkeypatch, grant_id, kind
) -> None:
    real.turn.release = asyncio.Event()
    asking = asyncio.ensure_future(real.post(PATH, headers=_bearer(_tok(store)), json=ASKED))
    await await_until(real.turn.started, what="the turn")
    _say(real, "said before the stop")
    ((response_id, _entry),) = _live(real).items()
    stop_turn = real.state.sessions.stop_turn

    async def _stop_and_withdraw(key: str, **kwargs: Any) -> str:
        if kind:
            await _withdraw(kind, monkeypatch, store, grant_id)
        return await stop_turn(key, **kwargs)

    real.state.sessions.stop_turn = _stop_and_withdraw
    answer = await real.post(f"{PATH}/{response_id}/cancel", headers=_bearer(_tok(store)))
    body = await answer.json()
    assert (answer.status, body["id"], body["status"]) == (200, response_id, "cancelled"), body
    assert bool(body["output"]) is not bool(kind)
    await await_until(asking, what="the turn's own answer")


# -- a read, judged before its answer leaves ---------------------------------------------------


READS = [
    ("/v1/models", ALL),
    ("/v1/conversations", ["conversations:read"]),
    ("/v1/conversations/{conv}", ["conversations:read"]),
    ("/v1/conversations/{conv}/items", ["conversations:read"]),
    ("/v1/responses/{resp}", ["conversations:read", "responses:write"]),
    ("/v1/responses/{resp}/input_items", ["conversations:read"]),
    ("/v1/crew/info", ALL),
]


async def _things(real, store) -> dict[str, str]:
    made = await (await real.post(PATH, headers=_bearer(_tok(store)), json=ASKED)).json()
    return {"resp": made["id"], "conv": made["conversation"]["id"]}


def _withdraw_while_answering(monkeypatch, withdraw: Any) -> None:
    """The owner's change lands once the handler has read everything and builds its answer."""
    build = web.json_response

    def _build(*args: Any, **kwargs: Any) -> web.Response:
        _off_the_loop(withdraw)
        return build(*args, **kwargs)

    monkeypatch.setattr(web, "json_response", _build)


@pytest.mark.asyncio
@pytest.mark.parametrize("path, needs", READS)
@pytest.mark.parametrize("how", ["scopes", "one scope", "revoked"])
async def test_a_read_is_judged_again_before_it_is_answered(
    real, store, monkeypatch, grant_id, path, needs, how
) -> None:
    things = await _things(real, store)
    headers = _bearer(_tok(store))
    taken = {"scopes": needs, "one scope": needs[:1], "revoked": []}[how]

    def _taken() -> None:
        if how == "revoked":
            store.revoke_grant(grant_id, caller=OWNER)
        else:
            left = [scope for scope in ALL if scope not in taken]
            _narrow(store, grant_id, left)

    _withdraw_while_answering(monkeypatch, _taken)
    answer = await real.get(path.format(**things), headers=headers)
    body = await answer.json()
    if how == "one scope" and len(needs) > 1:
        # Any one of the route's scopes is enough, as when the request was let in.
        assert answer.status == 200, body
    elif how == "revoked" or needs is ALL:
        assert (answer.status, body["error"]["code"]) == (401, "token_revoked"), body
    else:
        assert (answer.status, body["error"]["code"]) == (403, "insufficient_scope"), body


@pytest.mark.asyncio
async def test_a_read_that_finds_nothing_tells_a_revoked_app_only_that(
    real, store, monkeypatch, grant_id
) -> None:
    """That a thing does not exist is an answer too."""
    path = "/v1/conversations/conv_" + "0" * 32
    headers = _bearer(_tok(store))
    assert (await real.get(path, headers=headers)).status == 404
    load = real.app[CONVERSATIONS_KEY].load

    def _revoked_meanwhile(*args: Any) -> dict[str, Any] | None:
        _off_the_loop(store.revoke_grant, grant_id, caller=OWNER)
        return load(*args)

    monkeypatch.setattr(real.app[CONVERSATIONS_KEY], "load", _revoked_meanwhile)
    answer = await real.get(path, headers=headers)
    assert (answer.status, (await answer.json())["error"]["code"]) == (401, "token_revoked")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [None, "only_this_bot", "bot_deleted", "bots_chat"])
async def test_a_turn_refused_for_another_reason_is_judged_by_its_bot_too(
    real, store, monkeypatch, grant_id, kind
) -> None:
    """The conversation has a turn running, and by then the app may not run this Bot."""
    asked = {**ASKED, "conversation": (await _things(real, store))["conv"]}
    headers = _bearer(_tok(store))
    ran = len(real.turn.entered)

    def _taken_then_busy(_conversation_id: str) -> bool:
        if kind is not None:
            _off_the_loop(_change, kind, monkeypatch, store, grant_id)
        return False

    monkeypatch.setattr(real.app[CONVERSATIONS_KEY], "claim", _taken_then_busy)
    answer = await real.post(PATH, headers=headers, json=asked)
    code = "response_in_progress" if kind is None else REFUSED[kind]
    assert (await answer.json())["error"]["code"] == code
    assert len(real.turn.entered) == ran


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["only_this_bot", "bot_deleted", "app_off"])
async def test_a_turn_whose_bot_went_while_its_body_came_leaves_one_denied_row(
    real, store, audit, monkeypatch, grant_id, kind
) -> None:
    """The Bot is first asked for once the body is read."""
    admit = crew_api_grant_turn.admit_response

    def _taken_then_asked(*args: Any) -> Any:
        _change(kind, monkeypatch, store, grant_id)
        return admit(*args)

    monkeypatch.setattr(crew_api_grant_turn, "admit_response", _taken_then_asked)
    answer = await real.post(PATH, headers=_bearer(_tok(store)), json=ASKED)
    assert (await answer.json())["error"]["code"] == REFUSED[kind]
    assert real.turn.entered == []
    seen = [call.kwargs for call in audit.log_api_access.call_args_list]
    assert [row["error"] for row in seen if row["outcome"] == "denied"] == [REFUSED[kind]]


def test_every_app_route_is_a_read_or_a_change() -> None:
    """A route that only reads is judged before its answer; every other before it changes
    anything. A new route that is a ``POST`` read has to be named."""
    by_post = {key for key in crew_api_auth.APP_SERVED_ROUTES if key[0] != "GET"}
    assert {key for key in by_post if crew_api_auth.only_reads(key)} == {
        ("POST", "/v1/crew/memory/recall"),
        ("POST", "/v1/crew/knowledge/search"),
    }
    assert all(map(crew_api_auth.only_reads, crew_api_auth.APP_SERVED_ROUTES - by_post))


# -- a change, judged before it is made ----------------------------------------------------------


MULTIPART = (
    b'--b\r\nContent-Disposition: form-data; name="purpose"\r\n\r\nuser_data\r\n'
    b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n'
    b"Content-Type: text/plain\r\n\r\nhello\r\n--b--\r\n"
)
CHANGES = [
    ("POST", "/v1/conversations", b'{"metadata": {"k": "new"}}', "application/json"),
    ("POST", "/v1/conversations/{conv}", b'{"metadata": {"k": "new"}}', "application/json"),
    ("POST", "/v1/files", MULTIPART, "multipart/form-data; boundary=b"),
    ("POST", PATH, json.dumps(ASKED).encode(), "application/json"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("method, path, body, kind", CHANGES)
@pytest.mark.parametrize("lost", [True, False])
async def test_a_slow_body_is_judged_again_before_anything_changes(
    real, store, monkeypatch, grant_id, method, path, body, kind, lost
) -> None:
    things = await _things(real, store)
    headers = _bearer(_tok(store))
    before = await (await real.get("/v1/conversations", headers=headers)).json()
    ran = len(real.turn.entered)
    let_in = asyncio.Event()
    verify, loop = store.verify, asyncio.get_running_loop()

    def _verify(*args: Any, **kwargs: Any) -> Any:
        found = verify(*args, **kwargs)
        loop.call_soon_threadsafe(let_in.set)
        return found

    monkeypatch.setattr(store, "verify", _verify)

    async def _slowly():
        yield body[:5]
        await await_until(let_in, what="the request to be let in")
        if lost:
            await _withdraw("responses_write", monkeypatch, store, grant_id)
        yield body[5:]

    answer = await real.request(
        method,
        path.format(**things),
        headers={**headers, "Content-Type": kind, "Content-Length": str(len(body))},
        data=_slowly(),
    )
    said = await answer.json()
    if not lost:
        assert answer.status in (200, 201), said
        return
    assert (answer.status, said["error"]["code"]) == (403, "insufficient_scope"), said
    after = await (await real.get("/v1/conversations", headers=headers)).json()
    assert after == before
    assert len(real.turn.entered) == ran


STREAMED = ("POST", PATH, json.dumps({**ASKED, "stream": True}).encode(), "application/json")


class _Keyed:
    """One keyed change, sent as often as asked, and what the gateway made of it."""

    def __init__(self, real, store, change: tuple[str, str, bytes, str], things: dict) -> None:
        method, path, self.body, kind = change
        self.real, self.store, self.asked = real, store, (method, path.format(**things))
        self.headers = {**_bearer(_tok(store)), "Idempotency-Key": "keyed-1", "Content-Type": kind}

    async def send(self) -> tuple[int, Any]:
        answer = await self.real.request(*self.asked, headers=self.headers, data=self.body)
        if answer.content_type == "text/event-stream":
            return answer.status, _events(await answer.text())
        return answer.status, await answer.json()

    async def made(self) -> tuple[int, list[str], Any]:
        """The turns that ran, the files kept and the conversations, as they are now."""
        listed = await self.real.get("/v1/conversations", headers=_bearer(_tok(self.store)))
        kept = self.real.app[FILES_STORE]._dir()
        files = sorted(path.name for path in kept.iterdir()) if kept.exists() else []
        return len(self.real.turn.entered), files, await listed.json()


def _withdraw_at_the_key(monkeypatch, real, withdraw: Any) -> None:
    """The owner's change lands while the next request looks its key up."""
    keys, waiting = real.app[KEYS_STORE], [True]
    load = keys.load

    def _load(caller: str, key: str) -> Any:
        if waiting:
            waiting.clear()
            withdraw()
        return load(caller, key)

    monkeypatch.setattr(keys, "load", _load)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [*CHANGES, STREAMED], ids=lambda c: f"{c[1]} {len(c[2])}")
async def test_a_keyed_change_is_judged_again_once_it_holds_its_key(
    real, store, monkeypatch, grant_id, change
) -> None:
    """Refused there, it made nothing and kept nothing: given the access back, the app
    sends the same key and the change is made, once."""
    keyed = _Keyed(real, store, change, await _things(real, store))
    before = await keyed.made()
    _withdraw_at_the_key(
        monkeypatch, real, lambda: _change("app_off", monkeypatch, store, grant_id)
    )
    status, said = await keyed.send()
    assert (status, said["error"]["code"]) == (403, "grant_paused"), said
    assert real.app[KEYS_STORE].claims == {}
    assert _on(store) == grant_id
    assert await keyed.made() == before
    made = await keyed.send()
    assert made[0] in (200, 201), made
    after = await keyed.made()
    assert after != before
    assert await keyed.send() == made
    assert await keyed.made() == after


@pytest.mark.asyncio
async def test_a_change_without_a_key_is_judged_just_before_its_work(monkeypatch) -> None:
    """What the handler waited for after the body was read is a wait as well."""
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard import crew_api_idempotency
    from kiro_crew.dashboard.crew_api_scopes import JUDGE_AGAIN_KEY, LAST_CHECK_KEY

    said, worked = {}, []

    def _asked(name: str) -> Any:
        async def _judge() -> web.Response | None:
            return web.Response(status=403, reason=name) if said.get(name) else None

        return _judge

    async def _work() -> web.Response:
        worked.append(True)
        return web.json_response({})

    async def _send() -> web.StreamResponse:
        request = make_mocked_request("POST", "/v1/crew/artifacts")
        request[JUDGE_AGAIN_KEY], request[LAST_CHECK_KEY] = _asked("row"), _asked("bot")
        return await crew_api_idempotency.run_once(request, {}, _work)

    for name in ("row", "bot"):
        said[name] = True
        answer = await _send()
        assert (answer.status, answer.reason, worked) == (403, name, [])
        said.clear()
    assert ((await _send()).status, worked) == (200, [True])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["only_this_bot", "bot_deleted"])
async def test_a_keyed_turn_is_judged_by_its_bot_once_it_holds_its_key(
    real, store, monkeypatch, grant_id, kind
) -> None:
    keyed = _Keyed(real, store, ("POST", PATH, json.dumps(ASKED).encode(), "application/json"), {})
    before = await keyed.made()
    _withdraw_at_the_key(monkeypatch, real, lambda: _change(kind, monkeypatch, store, grant_id))
    status, said = await keyed.send()
    assert (status, said["error"]["code"]) == (404, "model_not_found"), said
    assert real.app[KEYS_STORE].claims == {}
    assert await keyed.made() == before


BOT_LISTS = ["/v1/models", "/v1/crew/capabilities", "/v1/crew/bots", "/v1/crew/bots?limit=1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", BOT_LISTS)
@pytest.mark.parametrize("kind", ["only_this_bot", "revoked", None])
async def test_a_list_of_bots_is_that_of_the_moment_it_is_judged(
    real, store, monkeypatch, grant_id, path, kind
) -> None:
    """The owner takes a Bot, or the grant, away while the credential is checked again:
    the answer is the next request's, the page's cursor and ``has_more`` included."""
    from test_crew_api_bots import _bot, _cfg

    from kiro_crew.dashboard import crew_api_bots

    roster = _cfg(alpha=_bot("alpha"), beta=_bot("beta"))
    monkeypatch.setattr(crew_api_bots, "KiroCrewConfig", SimpleNamespace(load=lambda: roster))
    monkeypatch.setattr(crew_api_bots, "_bot_identities", lambda _cfg: dict(_routes.ROSTER))
    headers = _bearer(_tok(store))
    whole = await (await real.get(path, headers=headers)).json()
    assert "alpha" in json.dumps(whole)
    judge, asked = crew_api_owner.route_refusal_now, []

    async def _judged_then_taken(*args: Any, **kwargs: Any) -> web.Response | None:
        denied = await judge(*args, **kwargs)
        asked.append(denied)
        if kind is not None and len(asked) == 1:
            await _withdraw(kind, monkeypatch, store, grant_id)
        return denied

    monkeypatch.setattr(crew_api_owner, "route_refusal_now", _judged_then_taken)
    answer = await real.get(path, headers=headers)
    body = await answer.json()
    after = await real.get(path, headers=headers)
    then = await after.json()
    if kind == "revoked":
        assert (answer.status, body["error"]["code"]) == (401, "token_revoked"), body
        return
    assert (answer.status, body) == (after.status, then)
    if kind is None:
        # Nothing changed: read twice, judged once.
        assert (body, len(asked)) == (whole, 2)
    else:
        assert "alpha" not in json.dumps(body) and "beta" in json.dumps(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", BOT_LISTS)
@pytest.mark.parametrize("read", [1, 2])
@pytest.mark.parametrize(
    "how, code", [("paused", "grant_paused"), ("revoked", "token_revoked"), ("scopes", "")]
)
async def test_a_grant_stopped_while_its_bots_are_read_gets_the_refusal(
    real, store, monkeypatch, grant_id, path, read, how, code
) -> None:
    """A paused grant keeps its Bots, so the list alone reads the same."""
    from test_crew_api_bots import _bot, _cfg

    from kiro_crew.dashboard import crew_api_bots

    roster, reads = _cfg(alpha=_bot("alpha"), beta=_bot("beta")), []
    monkeypatch.setattr(crew_api_bots, "KiroCrewConfig", SimpleNamespace(load=lambda: roster))
    monkeypatch.setattr(crew_api_bots, "_bot_identities", lambda _cfg: dict(_routes.ROSTER))
    headers = _bearer(_tok(store))
    build = web.json_response

    def _stopped_as_it_is_built(*args: Any, **kwargs: Any) -> web.Response:
        reads.append(1)
        if len(reads) == read:
            if how == "paused":
                paused = {"pause": True, "bots": None, "caller": OWNER}
                assert _off_the_loop(store.update, grant_id, **paused) is not None
            elif how == "revoked":
                _off_the_loop(store.revoke_grant, grant_id, caller=OWNER)
            else:
                left = [scope for scope in ALL if not scope.startswith("bots:")]
                _off_the_loop(_narrow, store, grant_id, left)
        return build(*args, **kwargs)

    monkeypatch.setattr(web, "json_response", _stopped_as_it_is_built)
    answer = await real.get(path, headers=headers)
    body = await answer.json()
    if how == "scopes":
        # The other two ask for no scope: they answer as the next request is answered.
        after = await real.get(path, headers=headers)
        assert (answer.status, _said(body)) == (after.status, _said(await after.json()))
        assert "crew/bots" not in path or answer.status == 403, body
        return
    assert (answer.status, body.get("error", {}).get("code")) == (
        403 if how == "paused" else 401,
        code,
    ), body


@pytest.mark.asyncio
@pytest.mark.parametrize("path", BOT_LISTS)
async def test_a_grant_that_cannot_be_read_ends_its_bot_list_as_unavailable(
    real, store, monkeypatch, grant_id, path
) -> None:
    """Once, and not read again without end."""
    reads = []

    def _unreadable(_grant_id: str) -> Any:
        reads.append(1)
        assert len(reads) < 5, "the list is read without end"
        raise KeyError("namespace")

    monkeypatch.setattr(store, "grant", _unreadable)
    answer = await real.get(path, headers=_bearer(_tok(store)))
    assert (answer.status, (await answer.json())["error"]["code"]) == (503, "instance_unavailable")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", BOT_LISTS[:3])
@pytest.mark.parametrize(
    "whose, change, refusal",
    [
        ("other", {"namespace": None}, None),
        ("other", {"created_at": None}, None),
        # When it began is only shown.
        ("own", {"created_at": None}, None),
        # The credential itself cannot be verified.
        ("own", {"bots": ["alpha"]}, (401, "invalid_token")),
        ("own", {"namespace": None}, (401, "invalid_token")),
        ("file", {}, (401, "invalid_token")),
    ],
)
async def test_a_malformed_row_ends_the_bot_lists_of_its_own_app_alone(
    real, store, clock, monkeypatch, grant_id, path, whose, change, refusal
) -> None:
    from test_crew_api_bots import _bot, _cfg, _grant
    from test_local_authorization import _spoil

    from kiro_crew.dashboard import crew_api_bots

    roster = _cfg(alpha=_bot("alpha"), beta=_bot("beta"))
    monkeypatch.setattr(crew_api_bots, "KiroCrewConfig", SimpleNamespace(load=lambda: roster))
    monkeypatch.setattr(crew_api_bots, "_bot_identities", lambda _cfg: dict(_routes.ROSTER))
    own = _grant(store, clock, ["alpha"], " ".join(ALL), identities=dict(_routes.ROSTER))
    headers = _bearer(own["access_token"])
    good = await real.get(path, headers=headers)
    whole = await good.json()
    assert good.status == 200 and "alpha" in json.dumps(whole), whole

    if whose == "file":
        store._path.write_text("{not json", encoding="utf-8")
    else:
        _spoil(store, own["grant_id"] if whose == "own" else grant_id, change)
    answer = await real.get(path, headers=headers)
    assert answer.status == (refusal[0] if refusal else 200), await answer.text()
    body = await answer.json()
    if refusal is None:
        assert body == whole
    else:
        assert body["error"]["code"] == refusal[1]


def _said(body: dict[str, Any]) -> dict[str, Any]:
    error = body.get("error")
    return body if error is None else {k: v for k, v in error.items() if k != "request_id"}


@pytest.mark.asyncio
async def test_a_bot_that_turns_busy_and_idle_does_not_hold_its_list_back(
    real, store, monkeypatch, grant_id
) -> None:
    """Whether a Bot is busy is no access: the list is not read again for it."""
    from test_crew_api_bots import _bot, _cfg

    from kiro_crew.dashboard import crew_api_bots

    roster, reads = _cfg(alpha=_bot("alpha"), beta=_bot("beta")), []
    monkeypatch.setattr(crew_api_bots, "KiroCrewConfig", SimpleNamespace(load=lambda: roster))
    monkeypatch.setattr(crew_api_bots, "_bot_identities", lambda _cfg: dict(_routes.ROSTER))

    def _busy_every_other_read() -> set[str]:
        reads.append(1)
        assert len(reads) < 10, "the list is read again for ever"
        return set(_routes.ROSTER.values()) if len(reads) % 2 else set()

    monkeypatch.setattr(
        crew_api_bots.running_bot_turns, "running_member_ids", _busy_every_other_read
    )
    answer = await real.get("/v1/crew/bots", headers=_bearer(_tok(store)))
    assert (answer.status, len(reads)) == (200, 2)
    assert {row["status"] for row in (await answer.json())["data"]} == {"busy"}


def test_the_bot_lists_are_read_only_routes_an_app_can_call() -> None:
    assert crew_api_owner._BOT_LISTS == {("GET", path) for path in BOT_LISTS[:3]}
    assert crew_api_owner._BOT_LISTS <= set(crew_api_auth.APP_SERVED_ROUTES)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["responses_write", "revoked"])
async def test_a_change_that_was_made_is_answered_as_made(
    real, store, monkeypatch, grant_id, how
) -> None:
    """A refusal would tell the app nothing was done, and it would do it again."""
    headers = _bearer(_tok(store))
    _withdraw_while_answering(monkeypatch, lambda: _change(how, monkeypatch, store, grant_id))
    answer = await real.post("/v1/conversations", headers=headers, json={})
    body = await answer.json()
    assert (answer.status, body["id"][:5]) == (200, "conv_"), body


@pytest.mark.asyncio
@pytest.mark.parametrize("key", sorted(crew_api_auth.APP_SERVED_ROUTES), ids=" ".join)
async def test_each_app_route_is_judged_where_it_reads_or_before_it_changes(
    monkeypatch, key
) -> None:
    """The wrapper's own rule, asked with the key of every row of the table. The routes
    that judge themselves have their own tests."""
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard import crew_api_owner
    from kiro_crew.dashboard.crew_api_errors import contract_error
    from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY

    taken, changed = [], []

    async def _judged(_request: Any, asked: tuple[str, str], **_kw: Any) -> Any:
        assert asked == key
        return contract_error(403, "insufficient_scope", "gone", "req_1") if taken else None

    monkeypatch.setattr(crew_api_owner, "require_scope", lambda *_args: None)
    monkeypatch.setattr(crew_api_owner, "route_refusal_now", _judged)

    async def _same_access(_request: web.Request) -> object:
        return "the same"

    monkeypatch.setattr(crew_api_owner, "_access_now", _same_access)

    def _asking() -> web.Request:
        request = make_mocked_request(*key)
        request._read_bytes = b"{}"
        request[CREDENTIAL_KEY] = object()
        return request

    async def _taken_after_the_work(_request: web.Request) -> web.Response:
        taken.append(True)
        return web.json_response({})

    async def _taken_while_the_body_comes(request: web.Request) -> web.Response:
        taken.append(True)
        await request.json()
        changed.append(True)
        return web.json_response({})

    def _taken_then(status: int) -> Any:
        async def _fail(_request: web.Request) -> web.Response:
            taken.append(True)
            if status == 404:
                raise web.HTTPNotFound(reason="no such thing")
            return contract_error(status, "some_code", "what the thing is", "req_2")

        return _fail

    answer = await crew_api_owner.owner_route(_taken_after_the_work, "op", app_route=key)(_asking())
    assert answer.status == (403 if crew_api_auth.only_reads(key) else 200)
    # A failure tells what exists: a read's is judged whatever it is, and a change's when
    # it says that nothing was done. A change's 5xx may stand for one that was made.
    for status in (404, 409, 503):
        taken.clear()
        answer = await crew_api_owner.owner_route(_taken_then(status), "op", app_route=key)(
            _asking()
        )
        told = crew_api_auth.only_reads(key) or status < 500
        assert answer.status == (403 if told else status)
    taken.clear()
    answer = await crew_api_owner.owner_route(_taken_while_the_body_comes, "op", app_route=key)(
        _asking()
    )
    assert (answer.status, changed) == (403, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("key", sorted(crew_api_auth.APP_SERVED_ROUTES), ids=" ".join)
async def test_a_token_that_ran_out_while_the_body_came_refuses_a_change_alone(
    store, clock, monkeypatch, grant_id, key
) -> None:
    """Nobody took a read's access away, so it is answered. A change is not yet made."""
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard import crew_api_scopes

    monkeypatch.setattr(crew_api_owner, "require_scope", lambda *_args: None)
    monkeypatch.setattr(crew_api_scopes, "refusal_for", lambda *_args: None)
    token = _tok(store)
    request = make_mocked_request(*key, headers=_bearer(token))
    request[crew_api_scopes.CREDENTIAL_KEY] = store.verify(token)
    request._read_bytes = b"{}"
    acted = []

    async def _handler(request: web.Request) -> web.Response:
        clock.now += la.ACCESS_TTL_SECS + 1
        await request.json()
        acted.append(True)
        return web.json_response({"found": 1})

    answer = await crew_api_owner.owner_route(_handler, "op", app_route=key)(request)
    if crew_api_auth.only_reads(key):
        assert (answer.status, set(acted)) == (200, {True})
    else:
        assert (answer.status, acted) == (401, [])
        assert json.loads(answer.text or "")["error"]["code"] == "invalid_token"
