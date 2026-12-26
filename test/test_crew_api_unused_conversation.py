"""A ``POST /v1/responses`` that ends before its turn, and the conversation it made.

Every cell of: the conversation is made or removed, the request is cancelled never, once
or twice meanwhile, and that write is made or fails. A scheduled run's same cells are in
``test_crew_api_schedule_grant_pause``.
"""

from __future__ import annotations

import asyncio
import gc
import threading
from typing import Any

import aiohttp
import pytest
from test_crew_api_owner_remote import (  # noqa: F401 -- client and held are fixtures
    CREDENTIAL,
    _ask_remote,
    client,
    held,
)
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.testing.wait import default_timeout


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["written", "not written"])
@pytest.mark.parametrize("cancels", [0, 1, 2])
@pytest.mark.parametrize("step", ["create", "delete"])
async def test_a_request_that_ends_before_its_turn_leaves_no_conversation(
    client, held, monkeypatch, caplog, step, cancels, fails  # noqa: F811
) -> None:
    kept = client.app[CONVERSATIONS_KEY]
    loop = asyncio.get_running_loop()
    unhandled: list[str] = []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context["message"]))
    entered: asyncio.Future[None] = loop.create_future()
    ended: asyncio.Future[str] = loop.create_future()
    go_on = threading.Event()
    handlers: list[asyncio.Task[Any]] = []
    made: list[str] = []
    create, delete, run = kept.create, kept.delete, responses._run

    def waits(this: str) -> None:
        if this == step:
            loop.call_soon_threadsafe(entered.set_result, None)
            assert go_on.wait(default_timeout())
            if fails:
                raise OSError("the disk is full")

    def created(*args: Any, conversation_id: str, **kwargs: Any) -> Any:
        made.append(conversation_id)
        # The grant ends meanwhile, so the request is refused once this is done.
        held.stopped.add(CREDENTIAL.grant_id)
        waits("create")
        return create(*args, conversation_id=conversation_id, **kwargs)

    def deleted(*args: Any) -> bool:
        waits("delete")
        return delete(*args)

    async def ran(*args: Any, **kwargs: Any) -> Any:
        task = asyncio.current_task()
        assert task is not None
        handlers.append(task)
        try:
            return await run(*args, **kwargs)
        except BaseException as exc:
            ended.set_result(type(exc).__name__)
            raise

    monkeypatch.setattr(kept, "create", created)
    monkeypatch.setattr(kept, "delete", deleted)
    monkeypatch.setattr(responses, "_run", ran)
    asking = asyncio.create_task(_ask_remote(client))
    try:
        first = asyncio.FIRST_COMPLETED
        await asyncio.wait({entered, ended}, timeout=default_timeout(), return_when=first)
        assert entered.done(), f"the request ended before the {step}"
        for _ in range(cancels):
            handlers[0].cancel()
            for _turn_of_the_loop in range(3):
                await asyncio.sleep(0)
        assert not ended.done()
        assert kept.is_busy(made[0])  # nobody else can take it meanwhile
    finally:
        go_on.set()
    how = await asyncio.wait_for(ended, timeout=default_timeout())
    assert how == ("CancelledError" if cancels else "Refusal")
    [answered] = await asyncio.gather(asking, return_exceptions=True)
    if cancels:
        assert isinstance(answered, aiohttp.ClientConnectionError)  # it gets no answer
    else:
        response, body = answered
        assert (response.status, body["error"]["code"]) == (401, "token_revoked")
    gc.collect()  # asyncio reports an exception nobody read when its task is freed
    assert unhandled == []
    assert client.turn.entered == []
    assert client.app[STORE_KEY].live == {}
    unread = step == "create" and fails and bool(cancels)
    assert ("failed after its caller was cancelled: OSError" in caplog.text) is unread
    stays = step == "delete" and fails
    assert kept._path(made[0]).exists() is stays
    assert ("was not confirmed removed: OSError" in caplog.text) is stays
    assert not kept.is_busy(made[0])
