"""Why a grant's turn was stopped is kept, however the turn ends, and ticked Bots that
cannot be read are not taken for a Bot the owner unticked.

The turn runs on the real routes behind the real token auth, under a real grant record.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import test_crew_api_installed_grant_routes as _routes
from test_crew_api_app_credential import _bearer
from test_crew_api_installed_grant_routes import APP, _on, _tok
from test_crew_api_response_withdrawal import (
    ASKED,
    CANCELLED,
    UNVERIFIED,
    _background,
    _lease_checked,
    _withdraw,
)

from kiro_crew.apps import bot_grant_store, bot_grants, manager
from kiro_crew.dashboard import crew_api_response_background as backgrounds
from kiro_crew.dashboard import crew_api_response_cancel as cancel
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import local_authorization as la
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
#: The real function: a fixture of the routes' tests puts a stand-in in its place.
_GRANTED = bot_grants.app_granted_bots


@pytest.fixture(autouse=True)
def _soon(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(  # flake-ok: a pause, no deadline
        cancel, "STOP_RETRY_SECS", 0.01, raising=False
    )
    _floor_monkeypatch.setattr(backgrounds, "UNSETTLED_PAUSE_SECS", 0)


def _stop_makes_it_raise(real) -> None:
    """The stop ends the turn, and the turn ends by raising."""

    async def _stop_turn(_key: str, **_kwargs: Any) -> str:
        real.turn.raises = RuntimeError("the engine is gone")
        real.turn.release.set()
        return "soft"

    real.state.sessions.stop_turn = _stop_turn
    real.state.sessions.compaction_in_flight = lambda _key: False


# -- a turn that ends by raising -------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_background_turn_that_raises_as_it_is_stopped_keeps_the_reason(
    real, store, monkeypatch
) -> None:
    async with _background(real, store, monkeypatch) as turn:
        _stop_makes_it_raise(real)
        await _withdraw("responses_write", monkeypatch, store, turn.grant_id)
        assert await stop_ended_grant_turns(real.state) == 1
        await async_wait_until(lambda: turn.kept)
        assert (turn.kept, turn.announced) == ([UNVERIFIED], ["incomplete"])


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed", [False, True])
async def test_a_waiting_turn_that_raises_as_it_is_stopped_keeps_the_reason(
    real, store, monkeypatch, streamed
) -> None:
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    grant_id = _on(store)
    checked = _lease_checked(monkeypatch)
    real.turn.release = asyncio.Event()
    asked = {"model": "alpha", "input": "Wait", "stream": streamed}
    asking = asyncio.ensure_future(real.post(PATH, headers=_bearer(_tok(store)), json=asked))
    await await_until(real.turn.started, what="the turn")
    await async_wait_until(lambda: real.app[STORE_KEY].live)
    (response_id,) = real.app[STORE_KEY].live
    await await_until(checked, what="the lease's first check")
    _stop_makes_it_raise(real)
    await _withdraw("responses_write", monkeypatch, store, grant_id)
    assert await stop_ended_grant_turns(real.state) == 1
    answer = await await_until(asking, what="the answer")
    assert answer.status == 200
    said = await answer.text()
    if not streamed:
        # The turn ran: a refusal would make the app send it again.
        body = json.loads(said)
        assert (body["id"], body["status"], body["output"]) == (response_id, "incomplete", [])
    await async_wait_until(lambda: not real.app[STORE_KEY].live)
    record = await asyncio.to_thread(real.app[STORE_KEY].load, response_id)
    assert record is not None, "the record is not one a read believes"
    kept = record["response"]
    assert (kept["status"], kept["incomplete_details"]) == UNVERIFIED
    assert kept["error"] is None


def _events(said: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in said.splitlines() if line.startswith("data: {")]


@pytest.mark.asyncio
async def test_a_stream_that_raises_as_it_is_stopped_ends_as_its_record_reads(
    real, store, monkeypatch
) -> None:
    """The live stream closes on the end its record keeps, not on an ``error`` event."""
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    grant_id = _on(store)
    real.turn.release = asyncio.Event()
    asked = {"model": "alpha", "input": "Wait", "stream": True}
    asking = asyncio.ensure_future(real.post(PATH, headers=_bearer(_tok(store)), json=asked))
    await await_until(real.turn.started, what="the turn")
    await async_wait_until(lambda: real.app[STORE_KEY].live)
    (response_id,) = real.app[STORE_KEY].live
    real.turn.entered[-1]["slot"].append("chunk", "said before the stop", "chunk")
    answer = await await_until(asking, what="the stream")
    said = ""
    while "response.in_progress" not in said:
        said += (await await_until(asyncio.ensure_future(answer.content.readline()))).decode()
    stopped = asyncio.Event()

    async def _stop_turn(_key: str, **_kwargs: Any) -> str:
        stopped.set()
        return "soft"

    real.state.sessions.stop_turn = _stop_turn
    real.state.sessions.compaction_in_flight = lambda _key: False
    # Stopped as unverified, as a lease that could not read the grant stops it; the app's
    # access holds, so its writes are let out.
    entry = real.app[STORE_KEY].live[response_id]
    stopping = asyncio.ensure_future(
        backgrounds.stop_unverified(real.state, real.app[STORE_KEY], grant_id, [entry])
    )
    await await_until(stopped, what="the stop")
    real.turn.raises = RuntimeError("the engine is gone")
    real.turn.release.set()
    assert await await_until(stopping, what="the stop's wait") == 1
    live = _events(said + await answer.text())[-1]
    assert live["type"] == "response.incomplete", live
    read = await real.get(f"{PATH}/{response_id}", headers=_bearer(_tok(store)))
    kept = await read.json()
    replay = await real.get(
        f"{PATH}/{response_id}", params={"stream": "true"}, headers=_bearer(_tok(store))
    )
    again = _events(await replay.text())[-1]
    for ended in (live["response"], kept, again["response"]):
        assert (ended["status"], ended["incomplete_details"], ended["error"]) == (
            *UNVERIFIED,
            None,
        )
    texts = [
        [part["text"] for item in ended["output"] for part in item.get("content", ())]
        for ended in (live["response"], kept, again["response"])
    ]
    assert texts == [["said before the stop"]] * 3


@pytest.mark.asyncio
async def test_a_turn_that_raises_with_its_grant_whole_still_reads_failed(
    real, store, monkeypatch
) -> None:
    async with _background(real, store, monkeypatch) as turn:
        real.turn.raises = RuntimeError("the engine is gone")
        real.turn.release.set()
        await async_wait_until(lambda: turn.kept)
        assert turn.kept == [("failed", None)]


@pytest.mark.asyncio
async def test_the_short_record_of_a_stopped_turn_keeps_the_reason(
    real, store, monkeypatch
) -> None:
    """Its own record cannot be written: the short one in its place says the same."""
    async with _background(real, store, monkeypatch) as turn:
        record = responses._record
        written: list[str] = []

        async def _first_fails(to: Any, response: dict[str, Any], *args: Any) -> bool:
            written.append(response["status"])
            return len(written) > 1 and await record(to, response, *args)

        monkeypatch.setattr(responses, "_record", _first_fails)
        await _withdraw("responses_write", monkeypatch, store, turn.grant_id)
        assert await stop_ended_grant_turns(real.state) == 1
        await async_wait_until(lambda: turn.kept)
        assert (written, turn.kept) == (["incomplete", "incomplete"], [UNVERIFIED])


@pytest.mark.asyncio
async def test_a_turn_that_cannot_be_read_to_its_end_keeps_the_reason(
    real, store, monkeypatch
) -> None:
    answer_turn = responses._answer_turn

    async def _fails(*args: Any) -> Any:
        await answer_turn(*args)
        raise RuntimeError("the reply cannot be read")

    monkeypatch.setattr(responses, "_answer_turn", _fails)
    async with _background(real, store, monkeypatch) as turn:
        await _withdraw("responses_write", monkeypatch, store, turn.grant_id)
        assert await stop_ended_grant_turns(real.state) == 1
        await async_wait_until(lambda: turn.kept)
        assert (turn.kept, turn.announced) == ([UNVERIFIED], ["incomplete"])


# -- the whole way ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["lease", "sweep"])
async def test_a_lease_stops_a_turn_that_ignores_the_first_stop_and_the_app_is_told_why(
    real, store, monkeypatch, by
) -> None:
    """The route, the lease or the sweep, a stop with no effect, the next one, the kept
    record and the end on the app's own event stream."""
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    monkeypatch.setattr(  # flake-ok: no wait is the case; the turn ends only when stopped
        cancel, "native_cancel_ack_timeout_secs", lambda: 0
    )
    # The sweep's case: the lease asks once at the start and not again in the test.
    lease = 0.01 if by == "lease" else 3600.0
    monkeypatch.setattr(backgrounds, "LEASE_SECS", lease)  # flake-ok: a pause, no deadline
    grant_id = _on(store)
    checked = _lease_checked(monkeypatch)
    forced: list[bool] = []

    async def _stop_turn(_key: str, *, force: bool = False, **kwargs: Any) -> str:
        forced.append(force)
        if len(forced) == 1:
            await kwargs["on_soft"]()  # taken, and the turn runs on
        else:
            real.turn.entered[0]["slot"].task.cancel()
        return "soft"

    real.state.sessions.stop_turn = _stop_turn
    real.state.sessions.compaction_in_flight = lambda _key: False
    real.turn.release = asyncio.Event()  # never set: only a stop ends the turn
    headers = _bearer(_tok(store))
    answer = await real.post(PATH, headers=headers, json=ASKED)
    body = await answer.json()
    assert (answer.status, body["status"]) == (200, "queued"), body
    await await_until(real.turn.started, what="the turn")
    await await_until(checked, what="the lease's first check")

    await _withdraw("responses_write", monkeypatch, store, grant_id)
    if by == "sweep":
        assert await stop_ended_grant_turns(real.state) == 1
    page = await real.get(
        "/v1/crew/events", params={"since": "0", "wait": "30"}, headers=_bearer(_tok(store))
    )
    (event,) = (await page.json())["events"]
    assert (event["type"], event["response"]) == ("response.incomplete", body["id"])
    assert event["data"] == {"status": "incomplete"}
    read = await (await real.get(f"{PATH}/{body['id']}", headers=_bearer(_tok(store)))).json()
    assert (read["status"], read["incomplete_details"]) == UNVERIFIED
    # Asked again, and not forced: the session escalates a stop it is not told of.
    assert forced == [False, False]


# -- ticked Bots that cannot be read ---------------------------------------------------------


@pytest.fixture
def ticks(monkeypatch) -> list[Any]:
    """What the next reads of the App's ticked Bots give, the last one from then on. An
    exception is a list that cannot be read."""
    reads: list[Any] = [("m-alpha",)]

    def _read(_app: str) -> tuple[str, ...]:
        found = reads.pop(0) if len(reads) > 1 else reads[0]
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setattr(bot_grants, "read_app_granted_bots", _read)
    monkeypatch.setattr(bot_grants, "app_granted_bots", _GRANTED)
    return reads


UNREAD = OSError("the ticked Bots cannot be read")


@pytest.mark.asyncio
async def test_ticks_that_can_be_read_again_leave_the_turn_running(
    real, store, monkeypatch, ticks
) -> None:
    async with _background(real, store, monkeypatch) as turn:
        judged: list[bool | None] = []
        told = backgrounds._may_continue

        def _told(asked_of: Any) -> bool | None:
            judged.append(told(asked_of))
            return judged[-1]

        monkeypatch.setattr(backgrounds, "_may_continue", _told)
        ticks[:] = [*[UNREAD] * 7, ("m-alpha",)]
        assert await stop_ended_grant_turns(real.state) == 0
        await async_wait_until(lambda: True in judged)
        assert None in judged and False not in judged
        assert turn.running


@pytest.mark.asyncio
async def test_ticks_that_stay_unread_stop_the_turn_soon_after_the_sweep(
    real, store, monkeypatch, ticks
) -> None:
    async with _background(real, store, monkeypatch) as turn:
        ticks[:] = [UNREAD]
        # Not called taken away, and not left for the next lease either.
        assert await stop_ended_grant_turns(real.state) == 0
        await async_wait_until(lambda: turn.kept)
        assert (turn.kept, turn.announced) == ([UNVERIFIED], ["incomplete"])


@pytest.mark.asyncio
async def test_a_bot_the_owner_unticked_stops_the_turn_at_once(
    real, store, monkeypatch, ticks
) -> None:
    async with _background(real, store, monkeypatch) as turn:
        ticks[:] = [()]
        assert await stop_ended_grant_turns(real.state) == 1
        await async_wait_until(lambda: turn.kept)
        assert turn.kept == [UNVERIFIED]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind, ended",
    [
        ("bots_chat", UNVERIFIED),
        ("responses_write", UNVERIFIED),
        ("bot_deleted", UNVERIFIED),
        ("app_off", CANCELLED),
        ("revoked", CANCELLED),
    ],
)
async def test_what_the_owner_did_take_away_is_not_waited_for_when_the_ticks_are_unread(
    real, store, monkeypatch, ticks, kind, ended
) -> None:
    async with _background(real, store, monkeypatch) as turn:
        ticks[:] = [UNREAD]
        await _withdraw(kind, monkeypatch, store, turn.grant_id)
        assert await stop_ended_grant_turns(real.state) == 1
        await async_wait_until(lambda: turn.kept)
        assert turn.kept == [ended]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "found, model, refused",
    [
        (UNREAD, "alpha", (503, "instance_unavailable")),
        # The same for a name nobody has: the answer says nothing of any Bot.
        (UNREAD, "nobody", (503, "instance_unavailable")),
        ((), "alpha", (404, "model_not_found")),
    ],
)
async def test_unread_ticks_start_no_turn_and_do_not_say_the_bot_is_gone(
    real, store, monkeypatch, ticks, found, model, refused
) -> None:
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    _on(store)
    ticks[:] = [found]
    asked = {"model": model, "input": "Go"}
    answer = await real.post(PATH, headers=_bearer(_tok(store)), json=asked)
    assert (answer.status, (await answer.json())["error"]["code"]) == refused
    assert real.turn.entered == []


@pytest.mark.asyncio
async def test_a_stream_is_told_the_ticks_are_unread_and_not_that_its_bot_is_gone(
    real, store, monkeypatch, ticks
) -> None:
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    _on(store)
    checked = _lease_checked(monkeypatch)
    _stop_makes_it_raise(real)
    real.turn.release = asyncio.Event()
    asked = {"model": "alpha", "input": "Go", "stream": True}
    answer = await real.post(PATH, headers=_bearer(_tok(store)), json=asked)
    await await_until(real.turn.started, what="the turn")
    await await_until(checked, what="the lease's first check")
    ticks[:] = [UNREAD]
    real.turn.entered[-1]["slot"].append("chunk", "not to be sent", "chunk")
    said = await await_until(asyncio.ensure_future(answer.text()), what="the end")
    events = [json.loads(line[6:]) for line in said.splitlines() if line.startswith("data: {")]
    assert (events[-1]["type"], events[-1]["code"]) == ("error", "instance_unavailable")
    assert "not to be sent" not in said


def test_the_strict_read_raises_for_what_is_there_and_cannot_be_read() -> None:
    app = manager.app_dir(APP)
    installed_json = app / manager.INSTALLED_META_FILENAME
    assert bot_grants.read_app_granted_bots(APP) == ()  # not installed: nothing is ticked
    installed_json.write_text("{", encoding="utf-8")
    with pytest.raises(OSError):
        bot_grants.read_app_granted_bots(APP)
    assert _GRANTED(APP) == ()
    meta = {"name": APP, "version": "1.0.0", "enabled": True, "installedAt": "2026-01-01"}
    installed_json.write_text(json.dumps(meta), encoding="utf-8")
    assert bot_grants.read_app_granted_bots(APP) == ()
    assert bot_grants.set_app_granted_bots(APP, ["m-alpha"]) == ["m-alpha"]
    assert bot_grants.read_app_granted_bots(APP) == ("m-alpha",)
    bot_grant_store.grants_path(APP).write_text("{", encoding="utf-8")
    with pytest.raises(ValueError):
        bot_grants.read_app_granted_bots(APP)
    assert _GRANTED(APP) == ()


@pytest.mark.parametrize("bots", [None, "m-alpha", {"m-alpha": True}])
def test_a_current_record_without_a_list_of_bots_cannot_be_read(bots: Any) -> None:
    meta = {"name": APP, "version": "1.0.0", "enabled": True, "installedAt": "2026-01-01"}
    (manager.app_dir(APP) / manager.INSTALLED_META_FILENAME).write_text(
        json.dumps(meta), encoding="utf-8"
    )
    record = {"app": APP, "installedAt": "2026-01-01"}
    if bots is not None:
        record["bots"] = bots
    bot_grant_store.grants_path(APP).parent.mkdir(parents=True, exist_ok=True)
    bot_grant_store.grants_path(APP).write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError):
        bot_grants.read_app_granted_bots(APP)
    assert _GRANTED(APP) == ()
    # Another install's record still reads as none.
    record["installedAt"] = "2025-01-01"
    bot_grant_store.grants_path(APP).write_text(json.dumps(record), encoding="utf-8")
    assert bot_grants.read_app_granted_bots(APP) == ()
