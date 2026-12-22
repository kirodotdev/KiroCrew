"""A pooled backend whose server lost its MCP session is handshaken again.

A pooling multiplexer keeps its thin client's daemon connection up while it
replaces the server process behind it, and the replacement is spawned cold. The gateway sent
``initialize`` once for that backend and answers every later stub from its cache,
so without a second handshake a Python MCP server refuses every request from then
on with ``-32602 Invalid request parameters`` (data ``""``) until the gateway
restarts. These tests pin the recovery: one re-sent handshake, one retry, and the
stub sees only the retry's answer. The replacement counts its request ids from 1 again,
so every question the lost session left open is forgotten before the handshake goes out,
on a forwarded call and on the gateway's own call alike: a chat's late answer to one is
dropped, the replacement's question with the same id waits for its own answer, and no
session is held on the backend for a forgotten question. Only ``_rehandshake_frames``
builds a second ``initialize``, which a source scan pins.
"""

from __future__ import annotations

import ast
import asyncio
import json
import time
from pathlib import Path
from typing import Any, Optional, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew.mcp_gateway import backend as backend_mod
from kiro_crew.mcp_gateway import backend_caller_scope as caller_scope
from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.mcp_gateway.daemon.connection import _holds_answer_off_the_table
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import async_wait_until, finished

LOST_SESSION = {"code": -32602, "message": "Invalid request parameters", "data": ""}
INIT_PARAMS = {
    "protocolVersion": "2025-06-18",
    "capabilities": {"roots": {}},
    "clientInfo": {"name": "kiro-cli", "version": "1.0"},
}
CALL_PARAMS = {"name": "lookup_prefix", "arguments": {"query": "192.0.2.0/24"}}


@pytest.fixture(autouse=True)
def _no_real_metrics_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_mod, "_METRICS_PATH", None)


def _make_backend() -> Backend:
    proc = MagicMock()
    proc.returncode = None
    proc.pid = _UNALLOCATABLE_PID
    proc.wait = AsyncMock(return_value=0)
    stdin = MagicMock()
    stdin.write = MagicMock()
    stdin.drain = AsyncMock()
    now = time.monotonic()
    key = PoolKey(
        server_name="example-mcp",
        command_args_hash="c",
        effective_env_hash="e",
        work_dir="/nonexistent",
        binary_version="1",
        os_uid=1000,
    )
    return Backend(
        pool_key=key,
        process=cast(Any, proc),
        stdin=cast(Any, stdin),
        stdout=cast(Any, MagicMock()),
        created_at=now,
        last_used_at=now,
    )


def _frames(backend: Backend) -> list[dict]:
    out: list[dict] = []
    for call in cast(Any, backend.stdin).write.call_args_list:
        out.extend(json.loads(line) for line in call.args[0].decode().splitlines() if line)
    return out


def _line(obj: Any) -> bytes:
    return (json.dumps(obj) + "\n").encode()


def _inbox_frames(inbox: Any) -> list[dict]:
    out = []
    while not inbox.empty():
        out.append(json.loads(inbox.get_nowait().decode()))
    return out


async def _handshaken(stub: str = "s1") -> tuple[Backend, Any, dict]:
    """A backend that completed its one cached handshake, with ``stub`` attached,
    and the ``initialize`` frame that handshake sent upstream."""
    backend = _make_backend()
    inbox = await backend.attach_stub(stub)
    await backend.forward_from_stub(
        stub, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": INIT_PARAMS}
    )
    first_upstream_init = _frames(backend)[0]
    init_fid = first_upstream_init["id"]
    await backend._route_backend_line(
        _line({"jsonrpc": "2.0", "id": init_fid, "result": {"capabilities": {}}})
    )
    _inbox_frames(inbox)  # the stub's own initialize reply
    cast(Any, backend.stdin).write.reset_mock()
    return backend, inbox, first_upstream_init


async def _call(
    backend: Backend,
    stub: str = "s1",
    rid: int = 7,
    method: str = "tools/call",
    params: Optional[dict] = None,
) -> str:
    await backend.forward_from_stub(
        stub,
        {
            "jsonrpc": "2.0",
            "id": rid,
            "method": method,
            "params": CALL_PARAMS if params is None else params,
        },
    )
    return cast(str, _frames(backend)[-1]["id"])


@pytest.mark.asyncio
async def test_lost_session_is_handshaken_again_and_the_call_retried_once() -> None:
    backend, inbox, first_upstream_init = await _handshaken()
    fid = await _call(backend)
    cast(Any, backend.stdin).write.reset_mock()

    await backend._route_backend_line(_line({"jsonrpc": "2.0", "id": fid, "error": LOST_SESSION}))

    # One write: initialize, initialized, then the same request under a new id.
    assert cast(Any, backend.stdin).write.call_count == 1
    init, initialized, retry = _frames(backend)
    # The very frame the backend was first handshaken with (extensions the
    # gateway injects included), not the stub's raw request.
    assert init["method"] == "initialize"
    assert init["params"] == first_upstream_init["params"]
    assert init["params"]["clientInfo"] == INIT_PARAMS["clientInfo"]
    assert initialized == {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert retry["method"] == "tools/call" and retry["params"] == CALL_PARAMS
    assert retry["id"] not in (fid, init["id"])
    # The refusal never reached the stub.
    assert _inbox_frames(inbox) == []

    # The initialize reply is swallowed; the retry's answer reaches the stub
    # under the stub's own id.
    await backend._route_backend_line(
        _line({"jsonrpc": "2.0", "id": init["id"], "result": {"capabilities": {}}})
    )
    await backend._route_backend_line(
        _line(
            {
                "jsonrpc": "2.0",
                "id": retry["id"],
                "result": {"content": [], "isError": False},
            }
        )
    )
    assert _inbox_frames(inbox) == [
        {"jsonrpc": "2.0", "id": 7, "result": {"content": [], "isError": False}}
    ]
    assert backend._pending_requests == {}


@pytest.mark.asyncio
async def test_a_retry_refused_again_is_delivered_not_retried() -> None:
    backend, inbox, _ = await _handshaken()
    fid = await _call(backend)
    await backend._route_backend_line(_line({"jsonrpc": "2.0", "id": fid, "error": LOST_SESSION}))
    retry_fid = _frames(backend)[-1]["id"]
    cast(Any, backend.stdin).write.reset_mock()

    await backend._route_backend_line(
        _line({"jsonrpc": "2.0", "id": retry_fid, "error": LOST_SESSION})
    )

    assert _frames(backend) == []
    assert _inbox_frames(inbox) == [{"jsonrpc": "2.0", "id": 7, "error": LOST_SESSION}]


@pytest.mark.parametrize(
    "error",
    [
        # A multiplexer's tool-filter gate, and a backend refusing an unknown tool.
        {
            "code": -32602,
            "message": "Tool lookup_prefix not found",
            "data": {"tool": "x"},
        },
        {"code": -32602, "message": "Invalid request parameters", "data": "detail"},
        {"code": -32603, "message": "Invalid request parameters", "data": ""},
    ],
)
@pytest.mark.asyncio
async def test_other_errors_are_delivered_untouched(error: dict) -> None:
    backend, inbox, _ = await _handshaken()
    fid = await _call(backend)
    cast(Any, backend.stdin).write.reset_mock()

    await backend._route_backend_line(_line({"jsonrpc": "2.0", "id": fid, "error": error}))

    assert _frames(backend) == []
    assert _inbox_frames(inbox) == [{"jsonrpc": "2.0", "id": 7, "error": error}]


@pytest.mark.asyncio
async def test_a_method_outside_the_retry_set_is_delivered_untouched() -> None:
    backend, inbox, _ = await _handshaken()
    fid = await _call(backend, method="logging/setLevel", params={"level": "info"})
    cast(Any, backend.stdin).write.reset_mock()

    await backend._route_backend_line(_line({"jsonrpc": "2.0", "id": fid, "error": LOST_SESSION}))

    assert _frames(backend) == []
    assert _inbox_frames(inbox) == [{"jsonrpc": "2.0", "id": 7, "error": LOST_SESSION}]


@pytest.mark.asyncio
async def test_no_retry_for_a_stub_that_has_detached() -> None:
    backend, _inbox, _ = await _handshaken()
    fid = await _call(backend)
    await backend.detach_stub("s1")
    cast(Any, backend.stdin).write.reset_mock()

    await backend._route_backend_line(_line({"jsonrpc": "2.0", "id": fid, "error": LOST_SESSION}))

    assert [f.get("method") for f in _frames(backend)] == []


@pytest.mark.asyncio
async def test_the_retry_carries_the_injected_identity_blocks() -> None:
    """The retry is the frame that went upstream, not the stub's raw frame."""
    backend, _inbox, _ = await _handshaken()
    backend.supports_caller_identity = True
    await backend.forward_from_stub(
        "s1",
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": CALL_PARAMS},
        tenant_nonce="n-1",
    )
    first = _frames(backend)[-1]
    cast(Any, backend.stdin).write.reset_mock()

    await backend._route_backend_line(
        _line({"jsonrpc": "2.0", "id": first["id"], "error": LOST_SESSION})
    )

    retry = _frames(backend)[-1]
    assert retry["params"] == first["params"]
    assert "_meta" in retry["params"]


async def _ask(backend: Backend, inbox: Any, message: str) -> str:
    """The server asks its chat a question under id 1; the gateway id the chat sees."""
    await backend._route_backend_line(
        _line(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "elicitation/create",
                "params": {"message": message},
            }
        )
    )
    (question,) = _inbox_frames(inbox)
    assert question["params"] == {"message": message}
    return cast(str, question["id"])


def _answers(backend: Backend) -> list[dict]:
    return [f for f in _frames(backend) if "method" not in f]


async def _late_then_own_answer(backend: Backend, inbox: Any, seen_old: str) -> None:
    """The replacement session asks id 1; the late answer is dropped, its own goes through."""
    cast(Any, backend.stdin).write.reset_mock()
    seen_new = await _ask(backend, inbox, "B")
    assert seen_new != seen_old

    late = {"jsonrpc": "2.0", "id": seen_old, "result": {"answer": "meant for A"}}
    await backend.forward_from_stub("s1", late)
    assert _answers(backend) == []

    await backend.forward_from_stub(
        "s1", {"jsonrpc": "2.0", "id": seen_new, "result": {"answer": "for B"}}
    )
    assert _answers(backend) == [{"jsonrpc": "2.0", "id": 1, "result": {"answer": "for B"}}]


@pytest.mark.asyncio
async def test_a_late_answer_after_a_forwarded_calls_rehandshake_is_dropped() -> None:
    backend, inbox, _init = await _handshaken()
    seen_old = await _ask(backend, inbox, "A")
    assert _holds_answer_off_the_table(backend, "s1")
    fid = await _call(backend)

    await backend._route_backend_line(_line({"jsonrpc": "2.0", "id": fid, "error": LOST_SESSION}))

    assert [f.get("method") for f in _frames(backend)][-3:-1] == [
        "initialize",
        "notifications/initialized",
    ]
    # Forgotten with the session that asked: nothing is open and no session is held.
    assert backend._open_server_requests == {}
    assert not _holds_answer_off_the_table(backend, "s1")
    await _late_then_own_answer(backend, inbox, seen_old)


@pytest.mark.asyncio
async def test_a_late_answer_after_the_gateways_own_calls_rehandshake_is_dropped() -> None:
    backend, inbox, _init = await _handshaken()
    seen_old = await _ask(backend, inbox, "A")

    call = asyncio.create_task(caller_scope._internal_call(backend, "browser_tabs", {}))

    def _calls() -> list[dict]:
        return [f for f in _frames(backend) if f.get("method") == "tools/call"]

    await async_wait_until(lambda: len(_calls()) == 1)
    await backend._route_backend_line(
        _line({"jsonrpc": "2.0", "id": _calls()[0]["id"], "error": LOST_SESSION})
    )
    await async_wait_until(lambda: len(_calls()) == 2)
    assert [f.get("method") for f in _frames(backend)][-3:-1] == [
        "initialize",
        "notifications/initialized",
    ]
    assert backend._open_server_requests == {}
    assert not _holds_answer_off_the_table(backend, "s1")

    await backend._route_backend_line(
        _line({"jsonrpc": "2.0", "id": _calls()[1]["id"], "result": {"content": []}})
    )
    assert (await finished(call, "the gateway's own call"))["result"] == {"content": []}
    await _late_then_own_answer(backend, inbox, seen_old)


@pytest.mark.asyncio
async def test_a_call_answered_without_a_lost_session_keeps_its_open_question() -> None:
    backend, inbox, _init = await _handshaken()
    seen = await _ask(backend, inbox, "A")
    fid = await _call(backend)
    await backend._route_backend_line(
        _line({"jsonrpc": "2.0", "id": fid, "error": {"code": -32000, "message": "boom"}})
    )
    cast(Any, backend.stdin).write.reset_mock()

    await backend.forward_from_stub("s1", {"jsonrpc": "2.0", "id": seen, "result": {"ok": 1}})
    assert _answers(backend) == [{"jsonrpc": "2.0", "id": 1, "result": {"ok": 1}}]


def _second_initialize_builders(source: str) -> list[str]:
    """Functions in *source* that build a frame from a stored ``initialize`` request."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Dict):
                continue
            for key, value in zip(sub.keys, sub.values):
                name = getattr(value, "attr", getattr(value, "id", ""))
                if key is None and name in ("_upstream_init_frame", "init_frame"):
                    found.append(node.name)
    return found


def test_only_the_shared_helper_builds_a_second_initialize() -> None:
    """A new rehandshake path gets its frames from ``_rehandshake_frames``, which forgets
    the old session's open questions, so it cannot skip that step."""
    package = Path(backend_mod.__file__).parent
    builders = {
        f"{path.name}:{name}"
        for path in sorted(package.rglob("*.py"))
        for name in _second_initialize_builders(path.read_text(encoding="utf-8"))
    }
    assert builders == {"backend_handshake.py:_rehandshake_frames"}


def test_the_second_initialize_scan_can_fail() -> None:
    source = "def other(self, fid):\n    return {**self._upstream_init_frame, 'id': fid}\n"
    assert _second_initialize_builders(source) == ["other"]
