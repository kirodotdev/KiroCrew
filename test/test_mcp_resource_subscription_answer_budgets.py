"""Each resource-subscription call answers inside its caller's timeout (RFC Phase 4).

The answer-budget tests of ``test_mcp_resource_subscription_tools.py``, whose
fixtures and helpers they reuse.
Pinned here:

* a subscribe or removal held off by another call's lock is refused inside its
  budget and commits nothing, and the retry succeeds;
* an uncontended subscribe past its budget commits nothing;
* a removal whose holder stalls after the commit still reports the removal;
* each budget plus its margin stays under the timeout its caller gives up at.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
from pathlib import Path
from typing import Any

import pytest
from test_mcp_resource_subscription_tools import (  # noqa: F401 -- fixtures ride along
    CHANNEL,
    OTHER,
    SERVER,
    SESSION,
    URI,
    _call,
    _clean_service,
    _gateway_state,
    _record,
    _subscribe_body,
    recognized,
    switch,
)

from kiro_crew import cli_resource_subs
from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.dashboard.handlers import resource_subscriptions as routes
from kiro_crew.mcp_core_parts import gateway as gateway_verbs
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.mcp_gateway.resource_holder import HolderPaused
from kiro_crew.mcp_gateway.resource_subscription_store import (
    HolderRecord,
    ResourceSubscriptionStore,
)
from kiro_crew.mcp_gateway.resource_subscriptions import ResourceSubscriptionService
from kiro_crew.mcp_tools import resources as tools
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS as _HANG  # names a hang
from kiro_crew.testing.wait import async_wait_until, finished

# -- answer budgets -------------------------------------------------------------


class _NeverReadyHolder:
    """A holder this subscribe started that never connects, and honours its bound."""

    def __init__(self) -> None:
        self.uris: list[str] = []
        self.paused_reason = ""
        self.paused_code = ""
        self.closed = False
        self.waiting = asyncio.Event()

    async def wait_ready(self, timeout: float) -> None:
        self.waiting.set()
        await asyncio.sleep(timeout)
        raise HolderPaused(f"the holder did not connect within {timeout:g}s")

    async def subscribe(self, uri: str) -> dict[str, Any]:
        raise AssertionError("a holder that never connected cannot subscribe")

    async def close(self) -> None:
        self.closed = True


class _StallingHolder:
    """A live holder whose post-commit round trip never answers on its own."""

    def __init__(self, uris: tuple[str, ...]) -> None:
        self._uris = list(uris)
        self.paused_reason = ""
        self.paused_code = ""
        self.ended_session = False
        self.closed = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    @property
    def uris(self) -> list[str]:
        return list(self._uris)

    async def unsubscribe(self, uri: str) -> None:
        # What the real holder does first: it forgets the URI, so a reconnect
        # re-subscribes without it whatever happens to this round trip.
        if uri in self._uris:
            self._uris.remove(uri)
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            # The real holder ends its session here, as it does for one that
            # timed out on the wire, so what the server still holds goes too.
            self.ended_session = True
            raise

    async def close(self) -> None:
        self.entered.set()
        try:
            await self.release.wait()
        finally:
            self.closed = True


def _budgeted_service(
    tmp_path: Path,
    *records: HolderRecord,
    subscribe_budget: float = 1.5,
    commit_reserve: float = 0.1,
    unsubscribe_budget: float = 0.3,
) -> ResourceSubscriptionService:
    """The real service over *records* with budgets small enough to observe."""
    store = ResourceSubscriptionStore(tmp_path / "budget-subs.json")
    for record in records:
        store.put(record)
    settings = McpResourceSubscriptionsConfig(enabled=True)
    service = ResourceSubscriptionService(
        store=store,
        socket_path=lambda: tmp_path / "gateway.sock",
        sink=rs.RecordingSink(),
        settings=lambda: settings,
        subscribe_budget_secs=subscribe_budget,
        subscribe_commit_reserve_secs=commit_reserve,
        unsubscribe_budget_secs=unsubscribe_budget,
    )
    for record in records:
        service._records[record.key] = record
    service._started = True
    rs.set_active_service(service)
    return service


def _describes(monkeypatch: pytest.MonkeyPatch, *, answers: bool) -> None:
    """``describe-session`` that answers at once, or never answers at all."""

    async def _answer(_path: Any, session_key: str, server: str) -> dict[str, Any]:
        if not answers:
            await asyncio.sleep(_HANG)
        return {
            "type": "session-described",
            "channel_id": CHANNEL,
            "register": {"server_name": server, "session_key": session_key},
            "initialize": {"method": "initialize"},
        }

    monkeypatch.setattr(rs, "describe_session", _answer)


def _never_ready(
    monkeypatch: pytest.MonkeyPatch, service: ResourceSubscriptionService
) -> _NeverReadyHolder:
    holder = _NeverReadyHolder()

    def _install(record: HolderRecord, **_kwargs: Any) -> Any:
        service._holders[record.key] = holder  # type: ignore[assignment]
        return holder

    monkeypatch.setattr(service, "_start_holder", _install)
    return holder


@pytest.mark.asyncio
async def test_a_removal_held_off_by_a_subscribe_is_refused_and_keeps_the_subscription(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    switch: dict[str, bool],  # noqa: F811 -- the imported fixture
    recognized: None,  # noqa: F811 -- the imported fixture
) -> None:
    """The reviewer's trigger: the removal answers inside its budget, and commits later."""
    kept = _record(OTHER, (URI,), ("rsub_kept",))
    service = _budgeted_service(tmp_path, kept)
    _describes(monkeypatch, answers=True)
    holder = _never_ready(monkeypatch, service)

    blocked = asyncio.ensure_future(service.subscribe(SESSION, SERVER, URI))
    try:
        await async_wait_until(holder.waiting.is_set, timeout=_HANG, describe=lambda: "lock held")
        got = await finished(
            _call(
                routes.api_resource_unsubscribe,
                "POST",
                "/api/resource-subscriptions/remove",
                sk=OTHER,
                body={"subscription_id": "rsub_kept"},
                state=_gateway_state(),
            ),
            "the held-off removal answered",
            timeout=_HANG,
        )
    finally:
        with pytest.raises(rs.SubscribeRefused):
            await asyncio.wait_for(blocked, timeout=_HANG)

    assert (got["ok"], got["refused"]) == (False, "gateway_unavailable"), got
    assert "still in progress" in got["reason"]
    # Nothing moved: the subscription the caller was told about is still its own.
    assert [r.uris for r in service.records(OTHER)] == [[URI]]
    assert [r.uris for r in service._store.load() if r.session_key == OTHER] == [[URI]]

    # The retry must succeed, so give it a budget no runner pause reaches; 0.3 s is the miss window.
    monkeypatch.setattr(service, "_unsubscribe_budget", _HANG)
    retried = await finished(
        _call(
            routes.api_resource_unsubscribe,
            "POST",
            "/api/resource-subscriptions/remove",
            sk=OTHER,
            body={"subscription_id": "rsub_kept"},
            state=_gateway_state(),
        ),
        "the retried removal answered",
        timeout=_HANG,
    )
    assert retried["ok"] is True and retried["removed"] == "rsub_kept"
    assert service.records(OTHER) == []


@pytest.mark.asyncio
async def test_a_subscribe_held_off_by_another_subscribe_commits_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    switch: dict[str, bool],  # noqa: F811 -- the imported fixture
    recognized: None,  # noqa: F811 -- the imported fixture
) -> None:
    """The held-off subscribe answers inside its budget: no record, no holder, no event."""
    service = _budgeted_service(tmp_path)
    _describes(monkeypatch, answers=True)
    holder = _never_ready(monkeypatch, service)
    sink = service.sink
    assert isinstance(sink, rs.RecordingSink)

    blocked = asyncio.ensure_future(service.subscribe(SESSION, SERVER, URI))
    try:
        await async_wait_until(holder.waiting.is_set, timeout=_HANG, describe=lambda: "lock held")
        got = await asyncio.wait_for(
            _call(
                routes.api_resource_subscribe,
                "POST",
                "/api/resource-subscriptions",
                sk=OTHER,
                body=_subscribe_body(),
                state=_gateway_state(),
            ),
            timeout=_HANG,
        )
    finally:
        with pytest.raises(rs.SubscribeRefused):
            await asyncio.wait_for(blocked, timeout=_HANG)

    assert (got["ok"], got["refused"]) == (False, "gateway_unavailable"), got
    # Whichever bound it hit, the lock wait or what the lock wait left for the
    # handshake, it was refused rather than queued past its caller's timeout.
    assert any(
        words in got["reason"]
        for words in ("still in progress", "reached its bound", "did not connect")
    ), got
    assert service.records(OTHER) == [] and service._store.load() == []
    assert (OTHER, SERVER) not in service._holders
    assert [event.session_key for event in sink.events] == []


@pytest.mark.asyncio
async def test_a_subscribe_that_cannot_take_the_lock_in_time_starts_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    switch: dict[str, bool],  # noqa: F811 -- the imported fixture
    recognized: None,  # noqa: F811 -- the imported fixture
) -> None:
    """The lock wait alone bounds a subscribe, before it describes or starts a holder."""
    service = _budgeted_service(tmp_path, subscribe_budget=0.3)
    _describes(monkeypatch, answers=True)
    holder = _never_ready(monkeypatch, service)
    sink = service.sink
    assert isinstance(sink, rs.RecordingSink)

    # The wait is held here rather than by another subscribe, so only the lock
    # bound can end it: no other call's own refusal can stand in for it.
    await service._lock.acquire()
    try:
        got = await asyncio.wait_for(
            _call(
                routes.api_resource_subscribe,
                "POST",
                "/api/resource-subscriptions",
                sk=OTHER,
                body=_subscribe_body(),
                state=_gateway_state(),
            ),
            timeout=_HANG,
        )
    finally:
        service._lock.release()

    assert (got["ok"], got["refused"]) == (False, "gateway_unavailable"), got
    assert "still in progress" in got["reason"]
    # Refused before anything moved: it never described and never started a holder.
    assert not holder.waiting.is_set() and not holder.closed
    assert service.records(OTHER) == [] and service._store.load() == []
    assert (OTHER, SERVER) not in service._holders
    assert [event.session_key for event in sink.events] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("stalls", ["describe", "handshake"])
async def test_an_uncontended_subscribe_past_its_budget_commits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stalls: str
) -> None:
    service = _budgeted_service(tmp_path, subscribe_budget=0.5)
    _describes(monkeypatch, answers=stalls != "describe")
    holder = _never_ready(monkeypatch, service)

    with pytest.raises(rs.SubscribeRefused) as refused:
        await asyncio.wait_for(service.subscribe(SESSION, SERVER, URI), timeout=_HANG)

    assert refused.value.code == rs.REFUSED_GATEWAY_UNAVAILABLE
    if stalls == "describe":
        assert "did not answer in time" in str(refused.value)
        assert not holder.closed  # no holder was started at all
    else:
        assert "the holder did not connect" in str(refused.value) or "reached its bound" in str(
            refused.value
        )
        assert holder.closed
    assert service.records(SESSION) == [] and service._store.load() == []
    assert (SESSION, SERVER) not in service._holders


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining", [(URI, "crux://reviews/CR-8"), (URI,)])
async def test_a_removal_whose_holder_stalls_still_reports_the_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remaining: tuple[str, ...]
) -> None:
    ids = tuple(f"rsub_{n}" for n in range(len(remaining)))
    record = _record(SESSION, remaining, ids)
    # Only the holder's round trip meets a bound: the steps before the commit get
    # one no stalled runner reaches, the holder the floor a spent budget leaves it.
    service = _budgeted_service(tmp_path, record, unsubscribe_budget=_HANG)
    monkeypatch.setattr(rs._Budget, "holder_call", lambda _budget: rs.HOLDER_CALL_FLOOR_SECS)
    holder = _StallingHolder(remaining)
    service._holders[record.key] = holder  # type: ignore[assignment]

    try:
        # A mutation finishes before it delivers a cancellation, so the ceiling
        # here must report the overrun rather than wait for a cancel to land.
        removed = await finished(
            service.unsubscribe(SESSION, SERVER, URI, expected_subscription_id=ids[0]),
            "the removal answered",
            timeout=_HANG,
        )

        assert removed is True
        assert holder.entered.is_set()
        assert [r.uris for r in service.records(SESSION)] == (
            [] if len(remaining) == 1 else [list(remaining[1:])]
        )
        assert [r.uris for r in service._store.load()] == (
            [] if len(remaining) == 1 else [list(remaining[1:])]
        )
        if len(remaining) == 1:
            # Nothing live was left for it to hold, so it was dropped, not asked.
            assert service._holders.get(record.key) is None
            holder.release.set()
            await async_wait_until(lambda: holder.closed, timeout=_HANG)
            await async_wait_until(lambda: not rs._LATE_HOLDER_CLOSES, timeout=_HANG)
        else:
            assert holder.uris == list(remaining[1:])
            assert holder.ended_session
            assert not rs._LATE_HOLDER_CLOSES
    finally:
        # A stall that outlasts the ceiling above must not leave a shielded close
        # waiting in the process-wide set the other branch asserts on.
        holder.release.set()


def _declared_default(module: Any, function: str, parameter: str) -> float:
    """The default *parameter* of *function*, as its own module declares it.

    Read from the source: the test floor replaces ``mcp_core._post`` with a
    recorder whose signature says nothing about the real caller timeout.
    """
    for node in ast.parse(inspect.getsource(module)).body:
        if isinstance(node, ast.FunctionDef) and node.name == function:
            for name, default in zip(node.args.kwonlyargs, node.args.kw_defaults):
                if name.arg == parameter and default is not None:
                    return float(ast.literal_eval(default))
    raise AssertionError(f"{module.__name__}.{function} declares no {parameter} default")


def test_every_answer_budget_stays_under_its_callers_timeout() -> None:
    """Each budget plus its margin is below the timeout the caller gives up at."""
    post_default = _declared_default(gateway_verbs, "_post", "timeout")
    get_default = _declared_default(gateway_verbs, "_get", "timeout")

    assert rs.SUBSCRIBE_BUDGET_SECS + rs.BUDGET_MARGIN_SECS < tools._SUBSCRIBE_TIMEOUT_S
    assert rs.SUBSCRIBE_COMMIT_RESERVE_SECS < rs.SUBSCRIBE_BUDGET_SECS
    # A removal answers two callers: the tool's POST and the operator CLI.
    removal = rs.UNSUBSCRIBE_BUDGET_SECS + rs.HOLDER_CALL_FLOOR_SECS + rs.BUDGET_MARGIN_SECS
    assert removal < post_default
    assert removal < cli_resource_subs._TIMEOUT_SECS
    # The asks that confirm an offline edit stay inside one ask's own bound.
    confirming = cli_resource_subs._CONFIRM_ASKS * cli_resource_subs._CONFIRM_PAUSE_SECS
    assert confirming < cli_resource_subs._TIMEOUT_SECS
    # The list route holds no lock and awaits nothing on the service, which is
    # why its 10 s caller needs no budget of its own.
    assert get_default > 0
    assert "await service." not in inspect.getsource(routes.api_resource_subscriptions_list)
