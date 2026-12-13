"""A grant whose answer never came is revoked as well as one that was answered.

gatewayd may apply a grant (and open its per-chat copies) after the gateway stopped
waiting for the answer: the wait timed out, or the session start was cancelled
during it. The start notes the grant before the answer, so a start that then fails,
or is cancelled, revokes it; a revoke of a grant gatewayd never applied drops
nothing. A re-grant whose session ended while it was on the wire is revoked again.

gatewayd's grant answer and revoke are fakes, as in ``test_mcp_http_grant_lifecycle``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_mcp_http_grant_lifecycle import (  # noqa: F401 -- fixtures register by import
    _SOCK,
    ME,
    _front,
    _grant,
    start_grants,
)

from kiro_crew.mcp_gateway import http_front as hf
from kiro_crew.mcp_gateway import http_session
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_ARGS = ["-m", http_session.STUB_MODULE, "--server", "kirocrew-core", "--agent", "kirocrew"]


def _stub_entry() -> dict[str, Any]:
    return {"name": "kirocrew-core", "command": "python3", "args": list(_ARGS), "env": []}


def _unanswered(monkeypatch: pytest.MonkeyPatch, started: asyncio.Event) -> None:
    """gatewayd took the grant and has not answered it yet."""

    async def _slow(socket_path: str, frame: dict[str, Any]) -> tuple:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("never answered")

    monkeypatch.setattr(http_session, "_grant", _slow)


@pytest.mark.asyncio
async def test_a_grant_that_times_out_is_revoked_when_its_start_fails(
    start_grants, monkeypatch  # noqa: F811 -- the fixture imported above
):
    _unanswered(monkeypatch, asyncio.Event())
    # The grant never answers, so any wait times out.
    monkeypatch.setattr(http_session, "_GRANT_TIMEOUT_SECS", 0.05)  # flake-ok: never answered
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)
    kept: list[Any] = []

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> None:
        entries = [_stub_entry()]
        out = await http_session.serve_over_http(_SOCK, ME, "dashboard:t", "stub-t", entries)
        kept.extend(out)
        raise RuntimeError("session/new refused")

    with pytest.raises(RuntimeError):
        await start(runtime)
    await finished(start_grants.revoked.wait(), "the timed-out grant's revoke")
    assert kept == [_stub_entry()]  # the session kept its stub
    assert start_grants.sent == ["stub-t"]


@pytest.mark.asyncio
async def test_a_start_cancelled_during_the_grant_revokes_it(
    start_grants, monkeypatch  # noqa: F811 -- the fixture imported above
):
    started = asyncio.Event()
    _unanswered(monkeypatch, started)
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> None:
        await http_session.serve_over_http(_SOCK, ME, "dashboard:c", "stub-c", [_stub_entry()])

    task = asyncio.ensure_future(start(runtime))
    await finished(started.wait(), "the grant on the wire")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await finished(start_grants.revoked.wait(), "the cancelled start's revoke")
    assert start_grants.sent == ["stub-c"]


@pytest.mark.asyncio
async def test_a_good_grant_of_a_start_that_succeeds_is_not_revoked(
    start_grants,  # noqa: F811 -- the fixture imported above
):
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> None:
        out = await http_session.serve_over_http(
            _SOCK, ME, "dashboard:g", "stub-g", [_stub_entry()]
        )
        assert out[0]["type"] == "http"
        http_session.note_http_session(rt, "sid-g", "stub-g")

    await start(runtime)
    assert not http_session._REVOKES and start_grants.sent == []
    assert "stub-g" in http_session._GRANTED


def test_a_revoke_of_a_grant_never_applied_drops_nothing() -> None:
    live = _grant("dashboard:live", "stub-live")

    answer = hf.apply_revoke({"stub_session_token": "stub-never-applied"}, ME, ME)

    assert answer == {"type": "http-revoked"}
    assert list(hf._GRANTS) == [live]


@pytest.mark.asyncio
async def test_a_regrant_whose_session_ended_on_the_wire_is_revoked_again(
    start_grants, monkeypatch  # noqa: F811 -- the fixture imported above
):
    record = http_session._Granted(_SOCK, {"pid": ME, "servers": {}}, 4242, 1)
    http_session._GRANTED["stub-r"] = record

    async def _answer_after_the_end(socket_path: str, frame: dict[str, Any]) -> tuple:
        http_session._GRANTED.pop("stub-r")  # the session ended meanwhile
        return 4242, 77, [], []

    monkeypatch.setattr(http_session, "_grant", _answer_after_the_end)
    monkeypatch.setattr(http_session, "_PASS_TOLD", {_SOCK: 77})

    assert await http_session.regrant_after_restart(_SOCK, 77) == 0
    await finished(start_grants.revoked.wait(), "the re-grant's revoke")
    assert start_grants.sent == ["stub-r"]
