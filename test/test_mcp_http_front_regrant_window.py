"""The re-grant window follows the gateway's pass, on an injected clock.

A restarted daemon holds requests of tokens it does not know while the gateway grants
every live session again, one frame after another; at many sessions that pass outlasts
one grant frame's timeout. Each re-grant the daemon takes moves the window's end to
that timeout from now, so the window closes at the pass's end (the marker) or that long
after its last re-grant. A first grant, or a frame the owner check refuses, does not.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_http_front_helpers import release, start_front

from kiro_crew.mcp_gateway import http_front, http_session

ME = os.getpid()
BOUND = http_session._GRANT_TIMEOUT_SECS


@pytest.fixture
def clock(monkeypatch):
    """The front's clock, moved by the test: ``clock.now`` seconds."""
    fake = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(http_front, "time", SimpleNamespace(monotonic=lambda: fake.now))
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    yield fake
    release()
    http_front._GRANTS.clear()


async def _daemon(reader: Any, writer: Any, identity: Any) -> None:
    await reader.readline()


def _frame(n: int, *, regrant: bool) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "type": "http_grant",
        "token": f"{n:064d}",
        "pid": ME,
        "pid_start_id": None,
        "stub_session_token": f"stub-{n}",
        "caller": {"session_key": f"dashboard:chat-{n}", "session_type": "dashboard"},
        "servers": {"kirocrew-core": []},
    }
    if regrant:
        frame["regrant"] = True
    return frame


def _take(n: int, *, regrant: bool = True, peer: int = ME) -> str:
    return http_front.apply_grant(_frame(n, regrant=regrant), peer, ME)["type"]


def _open_at(clock: Any, t: float) -> bool:
    clock.now = t
    return http_front._in_regrant_window()


@pytest.mark.asyncio
async def test_each_re_grant_moves_the_end_to_one_grant_timeout_from_then(clock):
    await start_front(_daemon, regrant_pending=True)
    try:
        start = clock.now
        clock.now = start + BOUND - 1
        assert _take(1) == "http-granted"
        assert _open_at(clock, start + BOUND + 1)
        assert not _open_at(clock, start + 2 * BOUND - 1)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_with_no_marker_it_ends_one_grant_timeout_after_the_last_re_grant(clock):
    await start_front(_daemon, regrant_pending=True)
    try:
        last = clock.now
        for n in range(1, 4):
            last = clock.now = last + BOUND * 0.8
            assert _take(n) == "http-granted"
        assert _open_at(clock, last + BOUND - 0.001)
        assert not _open_at(clock, last + BOUND)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_rf_row_61_re_grants_never_keep_it_open_past_its_total_bound(clock):
    await start_front(_daemon, regrant_pending=True)
    try:
        last = clock.now + http_front._REGRANT_WINDOW_MAX_SECS
        n = 0
        while clock.now + BOUND / 2 < last:
            clock.now += BOUND / 2
            n += 1
            assert _take(n) == "http-granted"
            assert _open_at(clock, clock.now)
        assert _open_at(clock, last - 0.001)
        clock.now = last
        assert _take(n + 1) == "http-granted"  # still granted, and it reopens nothing
        assert not _open_at(clock, last)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_first_grant_does_not_move_it(clock):
    await start_front(_daemon, regrant_pending=True)
    try:
        start = clock.now
        clock.now = start + BOUND - 1
        assert _take(1, regrant=False) == "http-granted"
        assert not _open_at(clock, start + BOUND)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_frame_the_owner_check_refuses_does_not_move_it(clock):
    await start_front(_daemon, regrant_pending=True)
    try:
        start = clock.now
        clock.now = start + BOUND - 1
        assert _take(1, peer=ME + 1) == "http-refused"
        assert not _open_at(clock, start + BOUND)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_the_marker_still_ends_it(clock):
    await start_front(_daemon, regrant_pending=True)
    try:
        clock.now += 1
        assert _take(1) == "http-granted"
        assert http_front.apply_grant({"regrant_done": True}, ME, ME)["type"] == (
            "http-regrant-done"
        )
        assert not _open_at(clock, clock.now)
        # A re-grant after the pass's end (a retried record) opens nothing again.
        assert _take(2) == "http-granted"
        assert not http_front._in_regrant_window()
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_re_grant_the_daemon_already_has_does_not_move_it(clock):
    await start_front(_daemon, regrant_pending=True)
    try:
        first = clock.now = clock.now + 1
        assert _take(1) == "http-granted"
        clock.now = first + BOUND - 1
        assert _take(1) == "http-granted"  # the same grant again: its sessions kept
        assert not _open_at(clock, first + BOUND)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_re_grant_refused_as_full_does_not_move_it(clock, monkeypatch):
    await start_front(_daemon, regrant_pending=True)
    try:
        start = clock.now
        monkeypatch.setattr(http_front, "_MAX_GRANTS", 0)
        monkeypatch.setattr(http_front, "_make_room", lambda: False)
        clock.now = start + BOUND - 1
        answer = http_front.apply_grant(_frame(1, regrant=True), ME, ME)
        assert answer == {"type": "http-refused", "reason": "full"}
        assert not _open_at(clock, start + BOUND)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_re_grant_with_nothing_to_serve_does_not_move_it(clock):
    await start_front(_daemon, regrant_pending=True)
    try:
        start = clock.now
        clock.now = start + BOUND - 1
        # Its one server is named per chat with no launch: not served at all.
        frame = dict(_frame(1, regrant=True), per_chat_names=["kirocrew-core"])
        answer = http_front.apply_grant(frame, ME, ME)
        assert answer["type"] == "http-granted" and answer["served"] == []
        assert not _open_at(clock, start + BOUND)
    finally:
        await http_front.stop()
