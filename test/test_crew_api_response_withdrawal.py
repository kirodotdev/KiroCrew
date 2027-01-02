"""A grant's background turn stops when the owner takes away what it needs.

The turn runs on the real routes behind the real token auth, under a real grant record.
Each withdrawal is made on that record (or on the App's ticked Bots, or the roster) and
the turn must stop at its next lease, and at once when the owner's change runs the
sweep (``crew_api_response_cancel.stop_ended_grant_turns``).
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, AsyncIterator
from unittest.mock import Mock

import pytest
import test_crew_api_installed_grant_routes as _routes
from aiohttp import web
from test_crew_api_app_credential import _bearer
from test_crew_api_installed_grant_routes import ALL, APP, ROSTER, _on, _tok

from kiro_crew.apps import bot_grants
from kiro_crew.dashboard import crew_api_grant_turn
from kiro_crew.dashboard import crew_api_response_background as backgrounds
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.dashboard.crew_api_response_cancel import stop_ended_grant_turns
from kiro_crew.testing.wait import async_wait_until, await_until

# The real routes, grant record and App installs of the installed grant route tests.
_hermetic_home = _routes._hermetic_home
_a_real_install_of_each_app = _routes._a_real_install_of_each_app
audit = _routes.audit
clear_nonces = _routes.clear_nonces
clock = _routes.clock
enabled = _routes.enabled
real = _routes.real
rows = _routes.rows
store = _routes.store

UNVERIFIED = ("incomplete", {"reason": "grant_unverified"})
CANCELLED = ("cancelled", None)

#: Each withdrawal, and how its turn ends when the sweep stops it: a grant that ended
#: cancels its turns, one that works but lost what the turn needs leaves it unverified.
WITHDRAWN = [
    ("bots_chat", UNVERIFIED),
    ("responses_write", UNVERIFIED),
    ("only_this_bot", UNVERIFIED),
    ("bot_deleted", UNVERIFIED),
    ("app_off", CANCELLED),
    ("revoked", CANCELLED),
]


async def _withdraw(kind: str, monkeypatch, store, grant_id: str) -> None:
    """Make the change in a worker thread, as the owner's routes do. On the event loop a
    change of the grant's record is refused while a lease's check reads that record."""
    await asyncio.to_thread(_change, kind, monkeypatch, store, grant_id)


def _change(kind: str, monkeypatch, store, grant_id: str) -> None:
    if kind in ("bots_chat", "responses_write"):
        lost = {"bots_chat": "bots:chat", "responses_write": "responses:write"}[kind]
        installed.narrow(store, APP, [s for s in ALL if s != lost], caller="app_lifecycle")
        assert store.active_now(grant_id)
    elif kind == "only_this_bot":
        monkeypatch.setattr(bot_grants, "app_granted_bots", lambda _name: ("m-beta",))
        assert store.bots_a_turn_may_run(grant_id, ROSTER) == ["beta"]
    elif kind == "bot_deleted":
        monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda _cfg: {"beta": "m-beta"})
        assert store.active_now(grant_id)
    elif kind == "app_off":
        assert installed.turn_off(store, APP, caller="app_disable") == grant_id
    else:
        assert store.revoke_grant(grant_id, caller="U_HOST_OWNER")


#: The background request each turn here is started with, and its key: sent again, it
#: is answered the same turn.
ASKED = {"model": "alpha", "input": "Wait", "background": True}


def _retried(store) -> dict[str, str]:
    return {**_bearer(_tok(store)), "Idempotency-Key": "withdrawal-1"}


class _Background:
    """One background turn held running, how it was kept and the end it announced."""

    def __init__(self, client: Any, grant_id: str) -> None:
        self.client = client
        self.grant_id = grant_id
        self.kept: list[tuple[str, Any]] = []
        self.announced: list[str] = []

    @property
    def running(self) -> bool:
        return not self.kept


def _lease_checked(monkeypatch) -> asyncio.Event:
    """Set once a lease has asked for its grant. Wait for it before a change that a sweep
    must see first: the lease's first check may otherwise stop the turn before the sweep."""
    checked = asyncio.Event()
    loop = asyncio.get_running_loop()
    may_continue = backgrounds._may_continue

    def _checked(asked_of: Any) -> bool:
        answer = may_continue(asked_of)
        loop.call_soon_threadsafe(checked.set)
        return answer

    monkeypatch.setattr(backgrounds, "_may_continue", _checked)
    return checked


@contextlib.asynccontextmanager
async def _background(real, store, monkeypatch) -> AsyncIterator[_Background]:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    grant_id = _on(store)
    turn = _Background(real, grant_id)
    record, announce = responses._record, backgrounds.announce_end

    async def _record(to: Any, response: dict[str, Any], *args: Any) -> bool:
        # The record is written as it is; its end is set once the turn is over.
        ended.append(response)
        return await record(to, response, *args)

    def _announce(caller: Any, conversation: Any, response_id: str, status: str) -> None:
        turn.announced.append(status)
        turn.kept.append((status, ended[-1]["incomplete_details"]))
        announce(caller, conversation, response_id, status)

    ended: list[dict[str, Any]] = []
    monkeypatch.setattr(responses, "_record", _record)
    monkeypatch.setattr(backgrounds, "announce_end", _announce)
    checked = _lease_checked(monkeypatch)

    async def _stop_turn(_key: str, **_kwargs: Any) -> str:
        real.turn.entered[0]["slot"].task.cancel()
        return "soft"

    real.state.sessions.stop_turn = _stop_turn
    real.state.sessions.compaction_in_flight = lambda _key: False
    real.turn.release = asyncio.Event()  # set only at the end: a stop must end the turn
    try:
        answer = await real.post(
            "/v1/responses",
            headers=_retried(store),
            json=ASKED,
        )
        body = await answer.json()
        assert (answer.status, body["status"]) == (200, "queued"), body
        await async_wait_until(lambda: real.turn.entered)
        # The lease's first check is over and held: what follows is the test's change.
        await await_until(checked, what="the lease's first check")
        yield turn
    finally:
        real.turn.release.set()
        await async_wait_until(lambda: turn.kept)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [kind for kind, _ended in WITHDRAWN])
async def test_each_withdrawal_ends_the_turn_at_its_next_lease(
    real, store, monkeypatch, kind
) -> None:
    monkeypatch.setattr(backgrounds, "LEASE_SECS", 0)
    async with _background(real, store, monkeypatch) as turn:
        assert turn.running  # the grant gives all the turn needs, so the lease holds
        await _withdraw(kind, monkeypatch, store, turn.grant_id)
        await async_wait_until(lambda: turn.kept)
        assert (turn.kept, turn.announced) == ([UNVERIFIED], ["incomplete"])


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["bots:chat", "responses:write"])
async def test_a_withdrawal_whose_record_write_is_refused_still_ends_the_turn(
    real, store, monkeypatch, lost
) -> None:
    """A registration on the event loop does not wait for the grant's record: the record
    keeps the scope, and the checks go by what the owner approves now."""
    from kiro_crew.apps import crew_api_grant

    monkeypatch.setattr(backgrounds, "LEASE_SECS", 0)
    narrow = Mock(side_effect=la.RecordBusy("the grant record is in use"))
    monkeypatch.setattr(installed, "narrow", narrow)
    async with _background(real, store, monkeypatch) as turn:
        assert turn.running
        left = [s for s in ALL if s != lost]
        monkeypatch.setattr(crew_api_grant, "_approved_now", lambda name: (left, name))
        crew_api_grant.after_record_write(APP, True)
        narrow.assert_called_once()
        assert lost in store._load()["grants"][turn.grant_id]["scopes"]
        await async_wait_until(lambda: turn.kept)
        assert (turn.kept, turn.announced) == ([UNVERIFIED], ["incomplete"])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind, ended", WITHDRAWN)
async def test_the_sweep_after_a_withdrawal_ends_the_turn_at_once(
    real, store, monkeypatch, kind, ended
) -> None:
    async with _background(real, store, monkeypatch) as turn:
        assert await stop_ended_grant_turns(real.state) == 0
        assert turn.running
        await _withdraw(kind, monkeypatch, store, turn.grant_id)
        assert await stop_ended_grant_turns(real.state) == 1
        await async_wait_until(lambda: turn.kept)
        assert (turn.kept, turn.announced) == ([ended], [ended[0]])


@pytest.mark.asyncio
async def test_the_sweep_leaves_a_turn_it_cannot_judge_to_the_lease(
    real, store, monkeypatch
) -> None:
    async with _background(real, store, monkeypatch) as turn:
        unreadable = Mock(side_effect=OSError("the roster cannot be read"))
        monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", unreadable)
        assert await stop_ended_grant_turns(real.state) == 0
        unreadable.assert_called_once()
        assert turn.running


@pytest.mark.asyncio
async def test_the_sweep_leaves_a_turn_whose_app_is_being_updated_to_the_lease(
    real, store, monkeypatch
) -> None:
    """While an update swaps the App's files its approval cannot be told: the grant's
    scopes read as none, which is no withdrawal. A start and a lease still refuse it."""
    from kiro_crew.apps import crew_api_grant

    async with _background(real, store, monkeypatch) as turn:
        with monkeypatch.context() as swapping:
            swapping.setattr(crew_api_grant, "_approved_now", lambda _name: None)
            assert not store.holds_scope(turn.grant_id, "responses:write")
            leased = next(iter(_live(real).values()))[backgrounds.LEASED]
            assert not backgrounds._may_continue(leased)
            assert await stop_ended_grant_turns(real.state) == 0
            assert turn.running
        # The update is over and took the scope: the next sweep stops the turn at once.
        await _withdraw("responses_write", monkeypatch, store, turn.grant_id)
        assert await stop_ended_grant_turns(real.state) == 1
        await async_wait_until(lambda: turn.kept)
        assert turn.kept == [UNVERIFIED]


def _live(real) -> dict[str, dict[str, Any]]:
    return real.state._crew_api_response_store.live


def _agents_watcher(real, monkeypatch) -> tuple[Any, Any]:
    """The registered callback a removed Bot reaches, and the change it is given."""
    from kiro_crew.config import live
    from kiro_crew.config.live import ConfigChange
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.server import _register_config_watch

    config = KiroCrewConfig()
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: config)
    monkeypatch.setattr(live, "_WATCH", live.ConfigWatch())
    app = web.Application()
    real.state.crons = None
    _register_config_watch(app, real.state, None)
    change = ConfigChange(old=config, new=config, changed=frozenset({"agents.alpha"}))
    (watcher,) = [
        sub
        for sub in app["config_watch_subscriptions"]
        if sub.name == "dashboard.installed_app_crew_api" and "agents" in sub.prefixes
    ]
    return watcher.callback(), change


@pytest.mark.asyncio
async def test_a_deleted_bot_ends_the_turn_through_the_config_watch(
    real, store, monkeypatch
) -> None:
    callback, change = _agents_watcher(real, monkeypatch)
    async with _background(real, store, monkeypatch) as turn:
        await _withdraw("bot_deleted", monkeypatch, store, turn.grant_id)
        await callback(change)
        await async_wait_until(lambda: turn.kept)
        assert turn.kept == [UNVERIFIED]


@pytest.mark.asyncio
async def test_a_sweep_the_config_watch_stops_waiting_for_still_finishes(real, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_response_cancel

    callback, change = _agents_watcher(real, monkeypatch)
    began, go, swept = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def _sweep(_state: Any) -> int:
        began.set()
        await go.wait()
        swept.set()
        return 0

    monkeypatch.setattr(crew_api_response_cancel, "stop_ended_grant_turns", _sweep)
    applying = asyncio.ensure_future(callback(change))
    await await_until(began, what="the sweep to begin")
    applying.cancel()  # what the watcher does at its applier bound
    await asyncio.gather(applying, return_exceptions=True)
    go.set()
    await await_until(swept, what="the sweep to finish")


@pytest.mark.asyncio
async def test_a_start_and_a_lease_ask_the_one_check(real, store, monkeypatch) -> None:
    asked: list[tuple[str, str | None]] = []
    may_run = crew_api_grant_turn._may_run

    def _asked(grant_id: str, needs: str | None = None) -> dict[str, str | None]:
        asked.append((grant_id, needs))
        return may_run(grant_id, needs)

    monkeypatch.setattr(crew_api_grant_turn, "_may_run", _asked)
    async with _background(real, store, monkeypatch) as turn:
        # The route's admission, once more just before the turn, then the lease's first check.
        assert asked == [(turn.grant_id, "responses:write")] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["", "responses_write", "bots_chat", "revoked"])
async def test_a_retry_is_judged_after_the_read_of_its_turn(real, store, monkeypatch, lost) -> None:
    from kiro_crew.dashboard import crew_api_idempotency as idempotency
    from kiro_crew.dashboard import crew_api_response_reads as reads

    find, write_row, write_read = reads._find, idempotency._audit, reads._audit
    rows: list[str] = []
    read_rows: list[bool | None] = []

    async def _row(request: Any, resources: str, error: str = "") -> None:
        rows.append(error or "allowed")
        await write_row(request, resources, error)

    async def _read_row(
        request: Any, operation: str, response_id: str, found: bool | None, denied: str = ""
    ) -> None:
        read_rows.append(found)
        await write_read(request, operation, response_id, found, denied)

    async with _background(real, store, monkeypatch) as turn:
        monkeypatch.setattr(idempotency, "_audit", _row)
        monkeypatch.setattr(reads, "_audit", _read_row)

        async def _found(*args: Any, **kwargs: Any) -> Any:
            built = await find(*args, **kwargs)
            assert built["status"] == "in_progress"
            if lost:
                await _withdraw(lost, monkeypatch, store, turn.grant_id)
            return built

        monkeypatch.setattr(reads, "_find", _found)
        answer = await real.post("/v1/responses", headers=_retried(store), json=ASKED)
        body = await answer.json()
        if not lost:
            assert (answer.status, body["status"]) == (200, "in_progress"), body
            assert (rows, read_rows) == (["allowed"], [True])
            return
        assert (rows, read_rows) == ([], [])  # the refused credential's own row says it was denied
        refused = (401, "token_revoked") if lost == "revoked" else (403, "insufficient_scope")
        assert answer.status == refused[0], body
        assert body["error"]["code"] == refused[1]
        assert "resp_" not in str(body)


@pytest.mark.asyncio
async def test_a_withdrawn_turn_is_kept_with_what_it_used(real, store, monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.acp.types import TurnUsage
    from kiro_crew.dashboard import crew_api_responses as responses
    from kiro_crew.dashboard.turn_billed import _note_turn_billed

    async with _background(real, store, monkeypatch) as turn:
        slot = real.turn.entered[0]["slot"]
        _note_turn_billed(
            SimpleNamespace(slot=slot, _turn_usage_noted=False, turn_exit=SimpleNamespace()),
            TurnUsage(credits=1.5),
        )
        await _withdraw("bots_chat", monkeypatch, store, turn.grant_id)
        assert await stop_ended_grant_turns(real.state) == 1
        await async_wait_until(lambda: turn.kept)
        assert turn.kept == [UNVERIFIED]
        response_id = "resp_" + slot.key.removeprefix("resp-g-")
        record = await asyncio.to_thread(real.app[responses.STORE_KEY].load, response_id)
        assert record["response"]["usage"] == {"credits": 1.5}
