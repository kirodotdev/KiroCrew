"""How a stub that held its connect for the next gatewayd takes what that one answers.

``test_mcp_stub_connect_across_restart`` runs the real stub through the ordinary way.
Here the handshake is a stand-in, one answer per attempt, and no attempt waits.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew.mcp_gateway import stub, stub_bridge, stub_connect_fabric, stub_link
from kiro_crew.testing.wait import finished

_CAPS = ["ensure_backend", "spawn_queue", "poolable_ack", "tenant_nonce"]


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Any:
    """``hold_connect`` against *answers*, and the writers it closed."""
    closed: list[Any] = []

    async def no_wait(stop: Any, delay: float) -> bool:
        return True

    async def close(writer: Any) -> None:
        closed.append(writer)

    monkeypatch.setattr(stub, "_reconnect_wait", no_wait)
    monkeypatch.setattr(stub, "_reconnect_now", lambda: 0.0)
    monkeypatch.setattr(stub, "_safe_close", close)

    async def run(
        answers: list[Any],
        outcomes: tuple[Any, ...] = (),
        poolable: bool = True,
        launches: Any = None,
    ) -> Any:
        said, verdicts = iter(answers), iter(outcomes)

        async def handshake(path: str, payload: dict[str, Any]) -> Any:
            answer = next(said)
            sent.append(payload.get("env"))
            if isinstance(answer, Exception):
                raise answer
            name = f"writer-{payload['stub_uuid']}"
            return "reader", name, payload["stub_uuid"], {"capabilities": answer}

        async def admitted(reader: Any, writer: Any, **kwargs: Any) -> Any:
            return next(verdicts)

        monkeypatch.setattr(stub, "handshake", handshake)
        monkeypatch.setattr(stub, "_ensure_backend_admitted", admitted)
        hold = stub_connect_fabric.hold_connect(
            "sock",
            {"env": "at the start"},
            asyncio.Event(),
            poolable=poolable,
            server="notes",
            pool_label="notes",
            read_launch=launches,
        )
        return await finished(hold, "the held connect"), closed

    sent: list[Any] = []
    run.sent = sent  # type: ignore[attr-defined]
    return run


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refusal",
    [
        stub_link.StaleGenerationError("another generation"),
        stub_link.FallbackRequestedError("confined", reject_class="isolation"),
    ],
    ids=["another code generation", "a refused caller"],
)
async def test_a_gatewayd_that_can_never_serve_this_stub_ends_the_hold(held, refusal) -> None:
    connection, _closed = await held([refusal])
    assert connection is None


@pytest.mark.asyncio
async def test_an_outage_and_a_connection_closed_with_no_verdict_are_tried_again(held) -> None:
    ready = (stub_link._ADMIT_READY, {"type": "ready"})
    connection, closed = await held(
        [stub_link.FallbackRequestedError("starting"), _CAPS, _CAPS],
        ((stub_link._ADMIT_CLOSED, None), ready),
    )
    assert (connection.outcome, connection.verdict) == ready
    assert len(closed) == 1 and connection.writer not in closed


@pytest.mark.asyncio
async def test_each_attempt_registers_the_launch_the_server_has_now(held) -> None:
    """An edit of the server's env restarts the gatewayd: the next one starts only the edited
    launch. While the file cannot be read, the launch last read is sent."""
    reads = iter([{"env": "edited"}, OSError("being written"), {"env": "edited again"}])

    async def read() -> dict[str, str]:
        launch = next(reads)
        if isinstance(launch, Exception):
            raise launch
        return launch

    starting = stub_link.FallbackRequestedError("starting")
    await held([starting, starting, ["poolable_ack", "tenant_nonce"]], launches=read)
    assert held.sent == ["edited", "edited", "edited again"]


@pytest.mark.asyncio
async def test_a_private_server_is_never_left_to_a_gatewayd_that_may_pool_it(held) -> None:
    connection, closed = await held([["ensure_backend"]], poolable=False)
    assert connection is None and len(closed) == 1


@pytest.mark.asyncio
async def test_a_gatewayd_with_no_admission_step_serves_at_once(held) -> None:
    connection, closed = await held([["poolable_ack", "tenant_nonce"]])
    assert connection.outcome == stub_link._ADMIT_READY and connection.verdict is None
    assert closed == []


def test_a_list_is_kept_until_it_is_answered_or_cancelled() -> None:
    session = stub_connect_fabric.ConnectSession(asyncio.Event())
    for req_id, method in ((1, "tools/list"), (2, "prompts/list"), (3, "tools/call")):
        session.note_outbound(b"line", {"id": req_id, "method": method, "params": {}})
    assert list(session.unanswered_lists) == [1, 2]
    cancel = {"method": "notifications/cancelled", "params": {"requestId": 2}}
    session.note_outbound(b"line", cancel)
    session.granted_tools_list_line(b"{}", {"id": 1, "result": {}})
    assert session.unanswered_lists == {}
    assert stub_connect_fabric.resend_lists(stub_bridge.StubSession(), [1]) == [1]
