# SPDX-License-Identifier: Apache-2.0
"""The ``Idempotency-Key`` of ``POST /v1/crew/owner/bots/{slug}/wake`` when the request fails.

A request that queues no ref frees its key. One that queued the ref never runs it again,
after a gateway restart too.
"""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
import pytest
import test_crew_api_owner_bot_wake as wake_tests
from test_crew_api_owner_bot_wake import _hermetic_home  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_bot_wake as bot_wake
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake

world = wake_tests.world
pytestmark = pytest.mark.asyncio

KEY = {"Idempotency-Key": "k1"}


def _restart(world: Any) -> None:
    """What a restart leaves of the keys: the records on disk, nothing in memory."""
    world.client.app[idempotency.STORE_KEY] = idempotency.IdempotencyStore()


def _fail(monkeypatch: Any, target: Any, name: str, error: BaseException, on: int = 1) -> None:
    """The *on*-th call of ``target.name`` raises *error*; every other one runs."""
    real = getattr(target, name)
    calls = 0

    def check() -> None:
        nonlocal calls
        calls += 1
        if calls == on:
            raise error

    if asyncio.iscoroutinefunction(real):

        async def failing(*args: Any, **kwargs: Any) -> Any:
            check()
            return await real(*args, **kwargs)

    else:

        def failing(*args: Any, **kwargs: Any) -> Any:
            check()
            return real(*args, **kwargs)

    monkeypatch.setattr(target, name, failing)


async def _send(world: Any, headers: Any) -> int | None:
    """The status, or ``None`` when the handler was cancelled and the connection dropped."""
    try:
        return (await world.wake(headers=headers))[0]
    except aiohttp.ClientError:
        return None


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("keyed", [False, True])
@pytest.mark.parametrize(
    "name,error",
    [
        ("_admit", OSError("disk")),
        ("_admit", bot_wake._Unmarked()),
        ("save", OSError("disk")),
    ],
)
async def test_a_failure_before_the_ref_waits_frees_the_key(
    world, monkeypatch, name, error, keyed, restart
) -> None:
    if name == "save" and not keyed:
        pytest.skip("a request without a key writes no record")
    target = idempotency.IdempotencyStore if name == "save" else owner_wake
    _fail(monkeypatch, target, name, error)
    headers = KEY if keyed else {}
    assert await _send(world, headers) == 500
    assert world.turns == [] and world.waiting == []
    if restart:
        _restart(world)
    assert await _send(world, headers) == 202
    await world.started()


@pytest.mark.parametrize("refusal", ["stopping", "changed", "full"])
async def test_a_refusal_after_the_record_is_written_frees_the_key(
    world, monkeypatch, refusal
) -> None:
    admit = owner_wake._admit
    wakes = owner_wake.wakes_of(world.state)
    limit = owner_wake.app_bot_wake.MAX_PENDING_REFS

    def refusing(bot: str, member_id: str) -> bool:
        if refusal == "changed":
            return False
        admit(bot, member_id)
        if refusal == "stopping":
            wakes.stopping = True
        return True

    monkeypatch.setattr(owner_wake, "_admit", refusing)
    if refusal == "full":
        monkeypatch.setattr(owner_wake.app_bot_wake, "MAX_PENDING_REFS", 0)
    assert await _send(world, KEY) == {"stopping": 503, "changed": 409, "full": 429}[refusal]
    assert world.turns == []
    monkeypatch.setattr(owner_wake, "_admit", admit)
    monkeypatch.setattr(owner_wake.app_bot_wake, "MAX_PENDING_REFS", limit)
    wakes.stopping = False
    assert await _send(world, KEY) == 202
    await world.started()


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("keyed", [False, True])
async def test_an_answer_that_could_not_be_kept_never_runs_the_wake_again(
    world, monkeypatch, keyed, restart
) -> None:
    # The first write is the unfinished record, the second the answer.
    _fail(monkeypatch, idempotency.IdempotencyStore, "save", OSError("disk"), on=2)
    headers = KEY if keyed else {}
    assert await _send(world, headers) == 202
    await world.started()
    world.end()
    await world.over()
    if restart:
        _restart(world)
    status, body, _ = await world.wake(headers=headers)
    if not keyed:
        assert status == 202
        await world.started(2)
        return
    assert status == (404 if restart else 202)
    if restart:
        assert body["error"]["code"] == "idempotency_result_gone"
    await world.over()
    assert len(world.turns) == 1


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("queued", [False, True])
async def test_a_request_the_stop_cancelled_is_not_run_again(
    world, monkeypatch, queued, restart
) -> None:
    """Cancelled before the ref waits (``_admit``) and after (the audit row)."""
    name = "_audit_soon" if queued else "_admit"
    _fail(monkeypatch, owner_wake, name, asyncio.CancelledError())
    if queued:
        assert await _send(world, KEY) != 202
        await world.started()
        world.end()
        await world.over()
    else:
        # ``_admit`` runs on a thread, which cannot raise a cancellation into the handler.
        async def cancelled(*args: Any) -> bool:
            raise asyncio.CancelledError

        real = asyncio.to_thread

        async def to_thread(func: Any, *args: Any, **kwargs: Any) -> Any:
            if func is owner_wake._admit:
                return await cancelled()
            return await real(func, *args, **kwargs)

        monkeypatch.setattr(owner_wake.asyncio, "to_thread", to_thread)
        assert await _send(world, KEY) != 202
    if restart:
        _restart(world)
    status, body, _ = await world.wake(headers=KEY)
    assert (status, body["error"]["code"]) == (404, "idempotency_result_gone")
    assert len(world.turns) == int(queued)


async def test_a_stop_before_the_key_is_recorded_leaves_it_free(world, monkeypatch) -> None:
    _fail(monkeypatch, owner_wake, "_open_chat", asyncio.CancelledError())
    assert await _send(world, KEY) != 202
    _restart(world)
    assert await _send(world, KEY) == 202
    await world.started()
