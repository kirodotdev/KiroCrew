"""A host connection whose hand-offs keep failing checks the web server and gives up.

A failed hand-off ends only its own stream, so without this a Crew whose loopback
listener is gone stays connected to the relay and answers every viewer request
with ``crew_unreachable``. These tests pin what counts as a failure, when the
listener is checked, and what a check that fails or passes does.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest
from relay_client_helpers import OWNER, TOKEN, valid_message

from kiro_crew.dashboard.kiro_relay.caller import CrewKind, HostBinding
from kiro_crew.dashboard.kiro_relay.ingress import RelayIngress
from kiro_crew.relay_client.connection import HostConnection, RelayTimings
from kiro_crew.relay_client.handoff_watch import (
    HANDOFF_FAILURE_THRESHOLD,
    HANDOFF_PROBE_INTERVAL_SECONDS,
    HandoffWatch,
)
from kiro_crew.relay_client.ingress import (
    IngressForbidden,
    IngressUnavailable,
    IngressUnreachable,
    LoopbackIngress,
)
from kiro_crew.relay_client.streams import HttpStream
from kiro_crew.relay_client.token_source import HostCredential
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.asyncio

_REFUSED = IngressUnreachable("the Crew's web server could not be reached (ClientConnectorError)")


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Harness:
    """A watch whose check answers *reason*, recording every check and every close."""

    def __init__(self, reason: Optional[str]) -> None:
        self.reason = reason
        self.probes = 0
        self.closed: List[str] = []
        self.clock = _Clock()
        self.watch = HandoffWatch(probe=self._probe, on_dead=self._on_dead, monotonic=self.clock)

    async def _probe(self) -> Optional[str]:
        self.probes += 1
        return self.reason

    async def _on_dead(self, reason: str) -> None:
        self.closed.append(reason)

    def fail(self, times: int, exc: BaseException = _REFUSED) -> None:
        for _ in range(times):
            self.watch.record(exc)

    async def settle(self) -> None:
        task = self.watch._task
        if task is not None:
            await await_until(task, what="the hand-off check")


async def test_the_listener_is_checked_only_at_the_threshold() -> None:
    harness = _Harness(reason=None)
    harness.fail(HANDOFF_FAILURE_THRESHOLD - 1)
    await harness.settle()
    assert harness.probes == 0
    harness.fail(1)
    await harness.settle()
    assert harness.probes == 1


async def test_an_unbound_hand_off_counts_as_a_local_failure() -> None:
    harness = _Harness(reason=None)
    harness.fail(HANDOFF_FAILURE_THRESHOLD, IngressUnavailable("no host connection is bound"))
    await harness.settle()
    assert harness.probes == 1


async def test_a_hand_off_that_answers_resets_the_count() -> None:
    harness = _Harness(reason=None)
    harness.fail(HANDOFF_FAILURE_THRESHOLD - 1)
    harness.watch.record(None)
    harness.fail(HANDOFF_FAILURE_THRESHOLD - 1)
    await harness.settle()
    assert (harness.probes, harness.watch.failures) == (0, HANDOFF_FAILURE_THRESHOLD - 1)


async def test_a_refused_access_token_is_not_counted() -> None:
    harness = _Harness(reason="unused")
    harness.fail(HANDOFF_FAILURE_THRESHOLD * 3, IngressForbidden("expired"))
    await harness.settle()
    assert (harness.probes, harness.watch.failures) == (0, 0)


async def test_a_check_that_fails_closes_the_connection() -> None:
    harness = _Harness(reason="the Crew's web server did not accept a connection")
    harness.fail(HANDOFF_FAILURE_THRESHOLD)
    await harness.settle()
    assert harness.closed == ["the Crew's web server did not accept a connection"]


async def test_a_check_that_passes_resets_the_count_and_keeps_the_connection() -> None:
    harness = _Harness(reason=None)
    harness.fail(HANDOFF_FAILURE_THRESHOLD)
    await harness.settle()
    assert (harness.closed, harness.watch.failures) == ([], 0)


async def test_checks_are_rate_limited() -> None:
    harness = _Harness(reason=None)
    harness.fail(HANDOFF_FAILURE_THRESHOLD)
    await harness.settle()
    harness.clock.now += HANDOFF_PROBE_INTERVAL_SECONDS - 1
    harness.fail(HANDOFF_FAILURE_THRESHOLD * 2)
    await harness.settle()
    assert harness.probes == 1
    harness.clock.now += 1
    harness.fail(1)
    await harness.settle()
    assert harness.probes == 2


async def test_an_http_stream_reports_each_hand_off() -> None:
    outcomes: List[Optional[BaseException]] = []

    class _Unreachable:
        async def open_http(self, request: Any, body: Any) -> Any:
            raise _REFUSED

    async def send(frame: Dict[str, Any]) -> None:
        return None

    stream = HttpStream(
        valid_message("frames/request", 0),
        send=send,
        ingress=_Unreachable(),  # type: ignore[arg-type]
        on_done=lambda _sid: None,
        credit=None,
        first_byte_seconds=50.0,
        on_handoff=outcomes.append,
    )
    stream.start()
    await await_until(asyncio.ensure_future(stream.wait()), what="the stream")
    assert outcomes == [_REFUSED]


class _DeadIngress:
    async def probe(self, timeout: float) -> Optional[str]:
        return "the Crew's web server did not accept a connection (ConnectionRefusedError)"


async def test_a_connection_whose_listener_is_gone_closes_itself() -> None:
    conn = HostConnection(
        session=MagicMock(),
        url="ws://127.0.0.1:9/v1/host",
        credential=HostCredential(TOKEN, crew_kind="personal", owner_user_id=OWNER),
        ingress=_DeadIngress(),  # type: ignore[arg-type]
        binding=("personal", OWNER),
        client_version="0.0.0-test",
        timings=RelayTimings(),
    )
    for _ in range(HANDOFF_FAILURE_THRESHOLD):
        conn.handoff.record(_REFUSED)
    task = conn.handoff._task
    assert task is not None
    await await_until(task, what="the hand-off check")
    assert conn.closed_by_client


def _bound_ingress(port: int, *, bind: bool = True) -> LoopbackIngress:
    gateway = RelayIngress(enabled=True)
    if bind:
        gateway.bind_host(HostBinding(crew_kind=CrewKind.PERSONAL, owner_user_id=OWNER))
    return LoopbackIngress("127.0.0.1", port, gateway=gateway, max_ws_message_bytes=1)


async def test_the_loopback_probe_passes_on_a_listener() -> None:
    server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
    try:
        port = server.sockets[0].getsockname()[1]
        assert await _bound_ingress(port).probe(5.0) is None
    finally:
        server.close()
        await server.wait_closed()


async def test_the_loopback_probe_fails_with_nothing_listening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise ConnectionRefusedError("nothing listens")

    monkeypatch.setattr(asyncio, "open_connection", refused)
    reason = await _bound_ingress(9).probe(5.0)
    assert reason == ("the Crew's web server did not accept a connection (ConnectionRefusedError)")


async def test_the_loopback_probe_fails_when_the_hand_off_is_unbound() -> None:
    reason = await _bound_ingress(9, bind=False).probe(5.0)
    assert reason == "no host connection is bound to the hand-off"
