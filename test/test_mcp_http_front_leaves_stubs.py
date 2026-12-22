"""A chat that met a backend, or the daemon, still down does not run stubs for its life.

The first session that finds a person's backend down keeps its stub, which starts it; a
grant that comes meanwhile waits for that start, at most ``START_WAIT_SECS``. A session
left on stubs moves to the front once, before a later turn, when gatewayd says it would
serve them and the chat holds no live work.
"""

from __future__ import annotations

import asyncio
import math
import os
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from mcp_http_front_helpers import release, start_front

from kiro_crew.acp import front_upgrade_fabric as upgrade
from kiro_crew.mcp_gateway import http_front, http_front_probes, http_session
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import finished

TOKEN = "54" * 32
_NO_WAIT = 0.0


def _argv(server: str) -> list[str]:
    return ["--server", server, "--target-hash", "h", "--work-dir", "/w"]


def _frame(*servers: str, **more: Any) -> dict[str, Any]:
    return {
        "type": "http_grant",
        "token": TOKEN,
        "pid": os.getpid(),
        "stub_session_token": "stub-54",
        "caller": {"session_key": "dashboard:c1"},
        "servers": {name: _argv(name) for name in servers},
        **more,
    }


@pytest_asyncio.fixture
async def up(monkeypatch):
    """A front whose person's backends are up once named in the yielded set."""
    monkeypatch.setattr(
        http_front, "_register_for", lambda name, *_a: {"server_name": name, "poolable": True}
    )
    monkeypatch.setattr(
        PoolKey, "from_register", lambda r: SimpleNamespace(stable_hash=lambda: r["server_name"])
    )
    monkeypatch.setattr(http_front, "_open_ahead", lambda _grant: None)
    running: set[str] = set()
    await start_front(None, backend_up=lambda r: r["server_name"] in running)
    http_front._STATE["retreated"] = lambda _r: False
    yield running
    await http_front.stop()
    release()


async def _served(frame: dict[str, Any]) -> list[str]:
    prepared = await http_front.prepare_per_chat(frame, os.getpid(), os.getpid())
    return http_front.apply_grant(frame, os.getpid(), os.getpid(), prepared)["served"]


@pytest.mark.asyncio
async def test_rf_row_54_a_grant_waits_for_a_backend_another_chat_is_starting(up):
    # The first chat's stub starts it: nothing to wait for.
    assert await finished(_served(_frame("third")), "the first grant") == []
    second = asyncio.ensure_future(_served(_frame("third", token="5" * 64)))
    third = asyncio.ensure_future(_served(_frame("third", token="4" * 64)))
    await asyncio.sleep(0)
    assert not second.done() and not third.done()
    up.add("third")
    assert await finished(second, "the second grant") == ["third"]
    assert await finished(third, "the third grant") == ["third"]


@pytest.mark.asyncio
async def test_rf_row_54_a_backend_that_stays_down_is_waited_for_once(up, monkeypatch):
    monkeypatch.setattr(
        http_front_probes, "START_WAIT_SECS", _NO_WAIT
    )  # flake-ok: none or unbounded
    assert await _served(_frame("third")) == []
    assert await finished(_served(_frame("third", token="5" * 64)), "a bounded wait") == []
    monkeypatch.setattr(
        http_front_probes, "START_WAIT_SECS", math.inf
    )  # flake-ok: none or unbounded
    # Given up on: the next chats do not wait for it again.
    assert await finished(_served(_frame("third", token="4" * 64)), "no wait") == []


@pytest.mark.asyncio
async def test_rf_row_54_a_regrant_and_a_crew_server_wait_for_nothing(up, monkeypatch):
    monkeypatch.setattr(
        http_front_probes, "START_WAIT_SECS", math.inf
    )  # flake-ok: none or unbounded
    assert await _served(_frame("third")) == []
    assert await finished(_served(_frame("kirocrew-core", token="5" * 64)), "a crew grant")
    assert await finished(_served(_frame("third", regrant=True)), "a re-grant") == ["third"]


@pytest.mark.asyncio
async def test_rf_row_54_asking_what_is_ready_grants_nothing(up):
    up.add("third")
    frame = _frame("third", "slow", "kirocrew-core", ready=True)
    del frame["token"]
    prepared = await http_front.prepare_per_chat(frame, os.getpid(), os.getpid())
    answer = http_front.apply_grant(frame, os.getpid(), os.getpid(), prepared)
    assert answer == {"type": "http-ready", "ready": ["third", "kirocrew-core"]}
    assert http_front._GRANTS == {} and http_front_probes._STARTS == {}


def _entries(*names: str) -> list[dict[str, Any]]:
    return [
        {"name": n, "command": "py", "args": ["-m", http_session.STUB_MODULE, *_argv(n)]}
        for n in names
    ]


@pytest.mark.asyncio
async def test_rf_row_54_a_start_notes_the_stubs_the_front_could_serve():
    """No daemon holds a listener for this socket, so every stub stays."""
    entries = _entries("third", "kirocrew-core")
    out = await http_session.serve_over_http("/none", os.getpid(), "dashboard:c1", "tok", entries)
    assert out == entries
    kept = http_session.kept_stubs("tok")
    assert kept is not None and sorted(kept.servers) == ["kirocrew-core", "third"]
    # A confined session's own servers never go on the front.
    await http_session.serve_over_http(
        "/none", os.getpid(), "dashboard:c2", "tok2", _entries("third"), confined=True
    )
    assert http_session.kept_stubs("tok2") is None
    http_session.revoke_http_session(
        SimpleNamespace(_http_grant_stub_tokens={"s": "tok"}, _mcp_gateway_socket=""), "s"
    )
    assert http_session.kept_stubs("tok") is None


class _Provider:
    def __init__(self, key: str = "dashboard:c1") -> None:
        self._session_key = key
        self._handle = SimpleNamespace(session_id="sid", stub_session_token="tok")
        self._mcp_reinject_pending = False

    def mark_mcp_config_changed(self) -> None:
        self._mcp_reinject_pending = True


@pytest.fixture
def chat(monkeypatch):
    """A chat on one stub, and what gatewayd and the gateway answer about it."""
    http_session._KEPT_STUBS["tok"] = http_session.KeptStubs("/s", 4242, {"third": _argv("third")})
    says = SimpleNamespace(ready=["third"], busy=False, asked=0, provider=_Provider())

    async def ready(_kept: Any) -> list[str]:
        says.asked += 1
        return says.ready

    async def must_stay(_key: str) -> bool:
        return says.busy

    monkeypatch.setattr(http_session, "ready_on_front", ready)
    monkeypatch.setattr(upgrade, "_must_stay", must_stay)
    return says


async def _turn(says: Any) -> bool:
    """One turn's start; whether it sends the session's set again."""
    await upgrade.upgrade_at_turn(says.provider)
    marked, says.provider._mcp_reinject_pending = says.provider._mcp_reinject_pending, False
    return marked


@pytest.mark.asyncio
async def test_rf_row_54_a_chat_on_a_stub_moves_once_at_a_later_turn(chat):
    assert not await _turn(chat) and chat.asked == 0  # the start's own turn
    assert await _turn(chat)
    # A set that kept its stub again is not tried again.
    assert not await _turn(chat) and chat.asked == 1


@pytest.mark.asyncio
async def test_rf_row_54_live_work_or_a_backend_still_down_puts_the_move_off(chat):
    await _turn(chat)
    chat.busy = True
    assert not await _turn(chat)
    chat.busy, chat.ready = False, []
    assert not await _turn(chat)
    chat.ready = ["third"]
    assert await _turn(chat)


@pytest.mark.asyncio
async def test_rf_row_54_a_chat_with_no_stub_asks_nothing(chat):
    http_session._KEPT_STUBS.clear()
    assert not await _turn(chat) and not await _turn(chat)
    assert chat.asked == 0
