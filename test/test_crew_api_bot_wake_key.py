# SPDX-License-Identifier: Apache-2.0
"""The ``Idempotency-Key`` of ``POST /v1/crew/bots/{bot_id}/wake`` when a write fails or
the gateway stops.

One key runs at most one turn, after a gateway restart too. A request that starts and
queues nothing frees its key.
"""

from __future__ import annotations

import asyncio
import errno
import os
import stat
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import test_crew_api_bot_wake as wake_tests
from test_crew_api_bot_wake import (  # noqa: F401 -- autouse fixtures
    _hermetic_home,
    clear_nonces,
    published_credential_holds,
)

from kiro_crew import member_records
from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_bot_wake as bot_wake
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.testing.wait import async_wait_until, await_until

client, grants = wake_tests.client, wake_tests.grants
_error, _keyed, _wake = wake_tests._error, wake_tests._keyed, wake_tests._wake
pytestmark = pytest.mark.asyncio

KEY = _keyed("k-1")


def _restart(client: Any) -> None:
    """What a restart leaves of the keys: the records on disk, nothing in memory."""
    client.app[idempotency.STORE_KEY] = idempotency.IdempotencyStore()


def _fail_saves(monkeypatch: Any, *, unfinished: bool) -> None:
    """The write of an unfinished record fails, or else that of an answer."""
    save = idempotency.IdempotencyStore.save

    def failing(self: Any, caller: str, key: str, record: dict[str, Any]) -> None:
        if (record["kind"] == idempotency.UNFINISHED) is unfinished:
            raise OSError("disk")
        save(self, caller, key, record)

    monkeypatch.setattr(idempotency.IdempotencyStore, "save", failing)


async def _turns_over(client: Any) -> None:
    if client.turn.release is not None:
        client.turn.release.set()
    await async_wait_until(lambda: not bot_wake.wakes_of(client.state).pairs)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("queued", [False, True])
async def test_an_answer_that_could_not_be_kept_never_runs_the_wake_again(
    client, monkeypatch, queued, restart
) -> None:
    client.turn.release = asyncio.Event()
    if queued:
        await _wake(client, body={"ref": "m0"})
    _fail_saves(monkeypatch, unfinished=False)
    response, first = await _wake(client, headers=KEY)
    assert (response.status, first["status"]) == (202, "queued" if queued else "started")
    await _turns_over(client)
    turns = len(client.turn.entered)
    assert turns == 1 + queued
    if restart:
        _restart(client)

    response, body = await _wake(client, headers=KEY)

    if restart:
        _error(response, body, 404, "idempotency_result_gone")
    else:
        assert (response.status, body) == (202, first)
    await _turns_over(client)
    assert len(client.turn.entered) == turns


def _fail_sync(monkeypatch: Any, nth: int | None) -> None:
    """The *nth* folder sync that must succeed fails, as on a disk error; ``None``: all do."""
    synced = []

    def failing(path: Any, *, best_effort: bool = False) -> None:
        if not best_effort:
            synced.append(path)
            if nth in (None, len(synced)):
                raise OSError("disk")

    monkeypatch.setattr(idempotency, "fsync_dir", failing)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("broken_step", ["file", "folder 1", "folder 2", "folder 3", "folder 4"])
async def test_a_key_that_cannot_be_recorded_wakes_nothing_and_stays_free(
    client, monkeypatch, broken_step, restart
) -> None:
    with monkeypatch.context() as broken:
        if broken_step == "file":
            _fail_saves(broken, unfinished=True)
        else:
            _fail_sync(broken, int(broken_step[-1]))
        response, body = await _wake(client, headers=KEY)
    _error(response, body, 500, "internal_error")
    wakes = bot_wake.wakes_of(client.state)
    assert (wakes.pairs, any(wakes.counts.values()), client.turn.entered) == ({}, False, [])
    if restart:
        _restart(client)

    response, body = await _wake(client, headers=KEY)

    assert (response.status, body["usage"]["bot_wakes_this_hour"]) == (202, 1)
    await _turns_over(client)
    assert len(client.turn.entered) == 1


@pytest.mark.parametrize("queued", [False, True])
@pytest.mark.parametrize(
    "gone,status,code",
    [
        ("token expired", 401, "invalid_token"),
        ("scope taken away", 403, "insufficient_scope"),
        ("grant paused", 404, "not_found"),
        ("grant revoked", 404, "not_found"),
        ("bot out of range", 404, "not_found"),
        ("grant unreadable", 503, "instance_unavailable"),
        ("owner's bot deleted", 404, "not_found"),
        ("owner's roster unreadable", 503, "instance_unavailable"),
        ("stopping", 503, "instance_unavailable"),
        ("hour", 429, "rate_limited"),
    ],
)
async def test_a_wake_refused_while_its_key_is_recorded_frees_it(
    client, monkeypatch, gone, status, code, queued
) -> None:
    """Each check holds after the wait for the key's write, for a wake that would start
    and for one that would queue: it runs nothing, counts nothing and keeps no key."""
    owner = gone.startswith("owner")
    headers = {**wake_tests.AS_OWNER, "Idempotency-Key": "k-1"} if owner else KEY
    wakes = bot_wake.wakes_of(client.state)
    client.turn.release = asyncio.Event()
    if queued:
        await _wake(client, body={"ref": "m0"}, headers=wake_tests.AS_OWNER if owner else None)
        await async_wait_until(lambda: client.turn.entered)
    counted = {key: len(times) for key, times in wakes.counts.items()}
    save = idempotency.IdempotencyStore.save
    saved = []

    def unreadable(*_args: Any) -> Any:
        raise OSError("private detail")

    with monkeypatch.context() as meanwhile:

        def then_gone(self: Any, caller: str, key: str, record: dict[str, Any]) -> None:
            save(self, caller, key, record)
            saved.append(record["kind"])
            if gone in ("grant paused", "grant revoked"):
                row = client.grants.rows[wake_tests.GRANT]
                state = wake_tests.la.PAUSED if gone == "grant paused" else "revoked"
                meanwhile.setitem(row, "status", state)
            elif gone in ("token expired", "scope taken away"):

                async def refusal(
                    request: Any, _judge: Any, *, expired_ok: bool, **_kw: Any
                ) -> Any:
                    # Work already done may outlast the token, so only a wake to come asks.
                    if gone == "token expired" and expired_ok:
                        return None
                    return contract_error(status, code, "no", request_id_for(request))

                meanwhile.setattr(crew_api_auth, "credential_refusal", refusal)
            elif gone == "bot out of range":
                meanwhile.setattr(client.grants, "bots_in_range", lambda *_args: [])
            elif gone == "grant unreadable":
                meanwhile.setattr(client.grants, "bots_in_range", unreadable)
            elif gone == "owner's bot deleted":
                meanwhile.setattr(bot_wake, "bot_names", lambda *_args: [])
            elif gone == "owner's roster unreadable":
                meanwhile.setattr(bot_wake, "bot_names", unreadable)
            elif gone == "stopping":
                meanwhile.setattr(wakes, "stopping", True)
            else:
                meanwhile.setattr(bot_wake, "BOT_WAKES_PER_HOUR", 0)

        meanwhile.setattr(idempotency.IdempotencyStore, "save", then_gone)
        response, body = await _wake(client, headers=headers)
        _error(response, body, status, code)
        assert saved == [idempotency.UNFINISHED]
        assert {key: len(times) for key, times in wakes.counts.items() if times} == counted
        assert all(pair.waiting is None for pair in wakes.pairs.values())
        assert len(client.turn.entered) == queued
    _restart(client)

    response, _ = await _wake(client, headers=headers)

    assert response.status == 202
    await _turns_over(client)
    assert len(client.turn.entered) == 1 + queued


@pytest.mark.parametrize("owner", [False, True])
async def test_only_a_wake_with_a_key_is_checked_once_more(client, monkeypatch, owner) -> None:
    """Without a key nothing is written, so there is no wait to check after."""
    checked = []
    refusal = bot_wake._bot_refusal

    async def counted(*args: Any) -> Any:
        checked.append(args[1])
        return await refusal(*args)

    monkeypatch.setattr(bot_wake, "_bot_refusal", counted)
    plain = wake_tests.AS_OWNER if owner else wake_tests._as_grant()
    seen = []
    for headers in (plain, {**plain, "Idempotency-Key": "k-1"}):
        checked.clear()
        response, _ = await _wake(client, headers=headers)
        assert response.status == 202
        seen.append(len(checked))
        await _turns_over(client)

    assert seen[1] == seen[0] + 1


async def test_a_disk_that_cannot_sync_folders_still_takes_keyed_wakes(client, monkeypatch) -> None:
    """Such a disk is not a failing one: refusing would refuse every keyed wake on it."""
    sync = os.fsync

    def files_alone(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not supported")
        sync(fd)

    monkeypatch.setattr(os, "fsync", files_alone)

    first = await _wake(client, headers=KEY)
    again = await _wake(client, headers=KEY)

    assert (first[0].status, again[0].status, again[1]) == (202, 202, first[1])
    await _turns_over(client)
    assert len(client.turn.entered) == 1


async def test_every_folder_up_to_the_data_home_is_synced_before_the_wake(
    client, monkeypatch
) -> None:
    """Any of them may be new, and a power cut can lose the name of a new one."""
    synced = []

    def sync(path: Any, *, best_effort: bool = False) -> None:
        if not best_effort:
            assert not bot_wake.wakes_of(client.state).pairs
            synced.append(Path(path))

    monkeypatch.setattr(idempotency, "fsync_dir", sync)

    response, _ = await _wake(client, headers=KEY)

    assert response.status == 202
    store = member_records.records_dir(idempotency.IDEMPOTENCY_KIND)
    assert synced[1:] == [store, store.parent, member_records.records_root().parent]
    assert synced[0].parent == store
    await _turns_over(client)


@pytest.mark.parametrize("whose", ["another caller's", "the caller's own"])
async def test_an_unreadable_folder_in_the_hourly_sweep_fails_no_wake(
    client, monkeypatch, whose
) -> None:
    """The sweep runs after the key is safely on disk, so it cannot undo that."""
    await _wake(client, headers={**wake_tests.AS_OWNER, "Idempotency-Key": "k-1"})
    await _turns_over(client)
    _restart(client)
    turns = len(client.turn.entered)
    (owners,) = member_records.records_dir(idempotency.IDEMPOTENCY_KIND).iterdir()
    ages, sweep = idempotency.IdempotencyStore._ages, idempotency.IdempotencyStore.sweep
    sweeping = []

    def unreadable(self: Any, caller: str) -> Any:
        if sweeping and (caller == owners.name) is (whose == "another caller's"):
            raise PermissionError("private detail")
        return ages(self, caller)

    def swept(self: Any) -> int:
        sweeping.append(1)
        return sweep(self)

    monkeypatch.setattr(idempotency.IdempotencyStore, "_ages", unreadable)
    monkeypatch.setattr(idempotency.IdempotencyStore, "sweep", swept)

    first = await _wake(client, headers=KEY)
    again = await _wake(client, headers=KEY)

    assert (first[0].status, again[0].status, again[1]) == (202, 202, first[1])
    await _turns_over(client)
    assert len(client.turn.entered) == turns + 1


async def test_a_started_wake_is_answered_202_when_its_key_cannot_be_read_back(
    client, monkeypatch
) -> None:
    """The answer cannot be written and the disk fails the look at the key's file too: the
    turn runs, so the answer is not the 500 that says nothing started."""
    save, exists = idempotency.IdempotencyStore.save, Path.exists
    with monkeypatch.context() as broken:

        def unreadable(path: Path, **kwargs: Any) -> bool:
            if path.suffix == ".json" and idempotency.IDEMPOTENCY_KIND in path.parts:
                raise PermissionError("private detail")
            return exists(path, **kwargs)

        def failing(self: Any, caller: str, key: str, record: dict[str, Any]) -> None:
            if record["kind"] != idempotency.UNFINISHED:
                broken.setattr(Path, "exists", unreadable)
                raise OSError("disk")
            save(self, caller, key, record)

        broken.setattr(idempotency.IdempotencyStore, "save", failing)
        first = await _wake(client, headers=KEY)

    again = await _wake(client, headers=KEY)

    assert (first[0].status, again[0].status, again[1]) == (202, 202, first[1])
    await _turns_over(client)
    assert len(client.turn.entered) == 1


async def test_a_refused_wake_frees_its_key_without_reading_it(client, monkeypatch) -> None:
    save = idempotency.IdempotencyStore.save
    with monkeypatch.context() as meanwhile:

        def unreadable(*_args: Any, **_kwargs: Any) -> bytes:
            raise OSError(errno.EIO, "private detail")

        def then_full(self: Any, *args: Any) -> None:
            save(self, *args)
            meanwhile.setattr(bot_wake, "BOT_WAKES_PER_HOUR", 0)
            meanwhile.setattr(idempotency, "read_bytes_with_retry", unreadable)

        meanwhile.setattr(idempotency.IdempotencyStore, "save", then_full)
        response, body = await _wake(client, headers=KEY)
        _error(response, body, 429, "rate_limited")
    _restart(client)

    response, _ = await _wake(client, headers=KEY)

    assert response.status == 202
    await _turns_over(client)
    assert len(client.turn.entered) == 1


async def test_a_wake_whose_key_is_neither_recorded_nor_removed_is_404_on_a_retry(
    client, monkeypatch
) -> None:
    with monkeypatch.context() as broken:
        _fail_sync(broken, None)
        response, body = await _wake(client, headers=KEY)
        _error(response, body, 500, "internal_error")

    response, body = await _wake(client, headers=KEY)

    _error(response, body, 404, "idempotency_result_gone")
    assert (bot_wake.wakes_of(client.state).pairs, client.turn.entered) == ({}, [])


@pytest.mark.parametrize("fails", ["the removal", "its sync"])
async def test_a_refused_wake_whose_key_cannot_be_removed_is_404_on_a_retry(
    client, monkeypatch, fails
) -> None:
    """The removal of the key is synced before the refusal leaves. When that fails, a power
    cut may bring the key back, so it answers as one that was not removed."""
    wakes = bot_wake.wakes_of(client.state)
    save = idempotency.IdempotencyStore.save

    def stuck(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("private detail")

    with monkeypatch.context() as meanwhile:

        def then_full(self: Any, *args: Any) -> None:
            save(self, *args)
            meanwhile.setattr(bot_wake, "BOT_WAKES_PER_HOUR", 0)
            if fails == "its sync":
                _fail_sync(meanwhile, 1)
            else:
                meanwhile.setattr(Path, "unlink", stuck)

        meanwhile.setattr(idempotency.IdempotencyStore, "save", then_full)
        response, body = await _wake(client, headers=KEY)
        _error(response, body, 429, "rate_limited")

    response, body = await _wake(client, headers=KEY)

    _error(response, body, 404, "idempotency_result_gone")
    assert (wakes.pairs, client.turn.entered) == ({}, [])
    response, _ = await _wake(client, headers=_keyed("k-2"))
    assert response.status == 202
    await _turns_over(client)


@pytest.mark.parametrize("refusal", ["stopping", "hour", "sessions"])
async def test_a_wake_with_no_room_writes_no_key(client, monkeypatch, refusal) -> None:
    wakes = bot_wake.wakes_of(client.state)
    # A write would answer 500 here.
    _fail_saves(monkeypatch, unfinished=True)
    if refusal == "stopping":
        monkeypatch.setattr(wakes, "stopping", True)
    elif refusal == "hour":
        monkeypatch.setattr(bot_wake, "BOT_WAKES_PER_HOUR", 0)
    else:
        monkeypatch.setattr(bot_wake, "MAX_LIVE_SLOTS", 0)

    response, _ = await _wake(client, headers=KEY)

    assert response.status == {"stopping": 503, "hour": 429, "sessions": 429}[refusal]
    assert (wakes.pairs, client.turn.entered) == ({}, [])


async def test_a_gateway_that_stops_before_it_answers_never_runs_the_wake_again(
    client, monkeypatch
) -> None:
    async def stopped(*_args: Any) -> None:
        raise asyncio.CancelledError

    with monkeypatch.context() as stopping:
        stopping.setattr(bot_wake, "_audit", stopped)
        with pytest.raises(aiohttp.ClientError):
            await _wake(client, headers=KEY)
    await _turns_over(client)
    assert len(client.turn.entered) == 1
    _restart(client)

    response, body = await _wake(client, headers=KEY)

    _error(response, body, 404, "idempotency_result_gone")
    assert len(client.turn.entered) == 1


async def test_two_keyed_wakes_at_once_take_the_last_wake_of_the_hour_once(
    client, monkeypatch
) -> None:
    """The limits are judged after the wait for the key's record, not before it."""
    monkeypatch.setattr(bot_wake, "BOT_WAKES_PER_HOUR", 1)

    answers = await await_until(
        asyncio.gather(*(_wake(client, headers=_keyed(key)) for key in ("k-1", "k-2"))),
        what="both keyed wakes answering",
    )

    assert sorted(response.status for response, _ in answers) == [202, 429]
    await _turns_over(client)
    assert len(client.turn.entered) == 1
