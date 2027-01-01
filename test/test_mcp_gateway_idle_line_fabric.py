"""A chat's connection to an MCP server holds nothing of its last message while it waits.

A chat keeps one connection for each of its servers, and most of them are idle most of the
time. The last message an idle one carried is mostly the largest it ever does: the server's
tool list. What a waiting loop still holds of it is paid once for every chat and server.

The connection here is the real one from end to end: the front's session
(``http_front._VirtualSession``), its socket pair, the daemon's handler
(``gatewayd._handle_connection``), its writer (``_drain_inbox_to_stub``) and the ``Backend``.
Only the server's process is a stand-in. Each test sends one message far larger than all a
connection needs for itself, lets its receiver drop it, and waits for the bytes that
``tracemalloc`` still counts to go too. Nothing else is ever sent on the connection, so a
loop that holds the message holds it until the wait fails.
"""

from __future__ import annotations

import asyncio
import gc
import itertools
import json
import tracemalloc
from types import SimpleNamespace
from typing import Any, AsyncIterator, Callable, Iterator, Optional

import pytest
import pytest_asyncio
from mcp_gateway_backend_coverage_helpers import _make_backend

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import backend as backend_mod
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_front, http_rule
from kiro_crew.mcp_gateway.daemon import session_describe
from kiro_crew.mcp_gateway.hashing import hash_effective_env
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = [pytest.mark.xdist_group("mcp_gateway"), pytest.mark.usefixtures("runtime_fabric_on")]

#: The text in the one large message. The bounds below are far from it on both sides.
_SIZE = 4 << 20
_SERVER = "example-mcp"


class _Line:
    """One open connection of one chat, and the server's process at its far end."""

    def __init__(self) -> None:
        self.backend = _make_backend()
        self.backend.stdin = self  # type: ignore[assignment]
        self.session: Any = None
        #: What the server answers every request with.
        self.result: dict[str, Any] = {}
        self._ids = itertools.count(1)

    # -- the process: what the backend calls on its stdin ---------------------------
    def write(self, data: bytes) -> None:
        for ask in map(json.loads, data.splitlines()):
            if "id" in ask and "method" in ask:
                self._say(id=ask["id"], result=self.result)

    async def drain(self) -> None:
        return None

    def is_closing(self) -> bool:
        return False

    def _say(self, **frame: Any) -> None:
        line = json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n"
        self.saying = asyncio.ensure_future(self.backend._handle_stdout_line(line))

    # -- the chat -------------------------------------------------------------------
    async def ask(self, method: str, params: Optional[dict[str, Any]] = None) -> Any:
        """The result of one request of the chat's."""
        frame = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        answer = await finished(self.session.request(frame), f"the answer to {method}")
        return answer["result"]

    async def asked(self, text: str) -> Any:
        """The params of one request of the server's own, off the chat's event stream."""
        params = {"systemPrompt": text}
        self._say(id=next(self._ids), method="sampling/createMessage", params=params)
        request = await finished(self.session.events.take(), "the server's own request")
        return request["params"]


@pytest_asyncio.fixture
async def line(tmp_path, monkeypatch) -> AsyncIterator[_Line]:
    opened = _Line()

    async def acquire(*_what: Any, **_how: Any) -> Any:
        return opened.backend, True

    async def nothing(*_what: Any, **_how: Any) -> None:
        return None

    monkeypatch.setattr(gw, "_acquire_backend", acquire)
    # A longer line passes through a worker pool, and the test floor keeps every call of a
    # pool, its line included, until the test ends.
    monkeypatch.setattr(backend_mod, "RESPONSE_SPILL_THRESHOLD_BYTES", 2 * _SIZE)
    pool: Any = SimpleNamespace(
        get=nothing,
        release_exclusive=nothing,
        unreserve=lambda _key: None,
        dropped_servers=frozenset(),
    )

    async def serve(reader: Any, writer: Any, identity: Any) -> None:
        try:
            await gw._handle_connection(
                reader,
                writer,
                pool,
                lambda key: ("true", [], {}, key.work_dir),
                tmp_path / "gatewayd.sock",
                virtual=identity,
            )
        finally:
            writer.close()

    register = {
        "type": "register",
        "server_name": _SERVER,
        "command_args_hash": "c" * 16,
        "effective_env_hash": hash_effective_env({}, identity_keys=()),
        "work_dir": str(tmp_path),
        "binary_version": "1",
        "os_uid": 1000,
        "poolable": True,
        "ancestor_pids": [UNALLOCATABLE_PID],
    }
    grant = http_front._Grant(
        CallerContext(session_key="dashboard:idle", from_gateway=True),
        UNALLOCATABLE_PID,
        None,
        "t" * 64,
        {_SERVER: register},
    )
    grant.rule = http_rule.NOT_IN_FORCE
    session = opened.session = http_front._VirtualSession(grant, _SERVER)
    try:
        await finished(session.open(serve), "the connection to open")
        # What the path imports and builds on its first message is there before a measure.
        await opened.ask("tools/list")
        await opened.asked("ready")
        yield opened
    finally:
        session.close()
        ended = asyncio.gather(*session.tasks, return_exceptions=True)
        await finished(ended, "the connection to close")
        for table in (gw._CONN_INDEX, gw._STUB_PROBES, session_describe._LIVE_CONNS):
            table.clear()


@pytest.fixture
def held() -> Iterator[Callable[[], int]]:
    """Bytes allocated since the first reading and not freed."""
    started = not tracemalloc.is_tracing()
    if started:
        tracemalloc.start()
    readings: list[int] = []

    def read() -> int:
        gc.collect()
        readings.append(tracemalloc.get_traced_memory()[0])
        return readings[-1] - readings[0]

    try:
        yield read
    finally:
        if started:
            tracemalloc.stop()


async def _let_go(held: Callable[[], int]) -> None:
    await async_wait_until(
        lambda: held() < _SIZE // 4,
        describe=lambda: f"{held() / _SIZE:.1f} times the message is still held",
    )


@pytest.mark.asyncio
async def test_an_answer_is_gone_once_the_chat_has_dropped_it(line, held):
    line.result = {"tools": [{"name": "t", "description": "x" * _SIZE, "inputSchema": {}}]}
    held()
    result = await line.ask("tools/list")
    assert len(result["tools"][0]["description"]) == _SIZE
    assert held() > _SIZE // 2, "the reading does not see a message that is held"
    del result
    await _let_go(held)


@pytest.mark.asyncio
async def test_a_servers_own_request_is_gone_once_the_chat_has_dropped_it(line, held):
    text = "x" * _SIZE
    held()
    params = await line.asked(text)
    assert params["systemPrompt"] == text
    assert held() > _SIZE // 2, "the reading does not see a message that is held"
    del params
    await _let_go(held)


@pytest.mark.asyncio
async def test_a_request_is_gone_once_the_server_has_answered_it(line, held):
    arguments = {"text": "x" * _SIZE}
    held()
    await line.ask("tools/call", {"name": "t", "arguments": arguments})
    await _let_go(held)
