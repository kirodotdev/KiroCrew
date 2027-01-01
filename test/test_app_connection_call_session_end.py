"""How a Connection call ends: its audit row when cancelled, and the provider's session.

A call cancelled before its ``tools/call`` left is audited as not sent. The session a
provider issued is ended apart from the call, so a slow or refused ``DELETE`` never
changes the call's result or its deadline.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import aiohttp
import pytest
from test_app_connection_calls import (  # noqa: F401
    RESULT,
    FakeMcp,
    FakeSeams,
    _call,
    approved,
    mcp,
    rows,
)

from kiro_crew.apps import connection_calls as calls


@pytest.fixture(autouse=True)
def warm_log(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # A warm log takes each row at once, so the row is there when the call ends.
    _floor_monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: True)


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_call_cancelled_before_it_was_sent_is_audited_as_not_sent(
    mcp: tuple[FakeMcp, FakeSeams],  # noqa: F811
    rows: list[tuple[str, str]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake, _seams = mcp
    asked, release = asyncio.Event(), asyncio.Event()

    async def _hangs(_slug: str, _refused: str | None) -> tuple[str, str, str]:
        asked.set()
        await release.wait()
        raise AssertionError("the cancelled call never gets its token")

    hung = dataclasses.replace(calls.DEFAULT_SEAMS, access_token=_hangs)
    monkeypatch.setattr(calls, "DEFAULT_SEAMS", hung)
    task = asyncio.ensure_future(_call())
    try:
        await asyncio.wait_for(asked.wait(), timeout=30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=30)
    finally:
        release.set()
    assert rows == [("cancelled", "not sent")] and calls._in_flight == {}
    assert fake.seen == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_each_call_ends_the_session_the_provider_issued(
    mcp: tuple[FakeMcp, FakeSeams],  # noqa: F811
) -> None:
    fake, _seams = mcp
    assert await _call() == RESULT
    fake.error = {"code": -32000, "message": "the tool failed"}
    with pytest.raises(calls.ConnectionCallError):
        await _call()
    await asyncio.wait_for(asyncio.gather(*calls._session_ends), timeout=30)
    assert fake.ended == ["sess-1", "sess-1"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_session_end_that_hangs_never_holds_the_result(
    mcp: tuple[FakeMcp, FakeSeams],  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.end_hold = asyncio.Event()  # never set before the call returns
    try:
        assert await asyncio.wait_for(_call(), timeout=30) == RESULT
        assert fake.ended == [] and len(calls._session_ends) == 1
    finally:
        fake.end_hold.set()
    await asyncio.wait_for(asyncio.gather(*calls._session_ends), timeout=30)
    assert fake.ended == ["sess-1"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_session_end_the_provider_refuses_leaves_the_result(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    fake, _seams = mcp

    def _refused(*_a: Any, **_k: Any) -> Any:
        raise aiohttp.ClientConnectionError("the provider dropped the line")

    monkeypatch.setattr(aiohttp.ClientSession, "delete", _refused)
    assert await _call() == RESULT
    assert fake.methods().count("tools/call") == 1
