"""A probe's answer carries only its own error, never the cached one before it.

``list_servers`` rehydrates each row from the probe cache, error included, and the
probe routes run on that row. A probe that then succeeds must answer ``ok`` with an
empty error, on the stdio and the remote path alike, and the cache it writes (what
``GET /api/mcp`` serves) must hold no error either. A probe that fails still writes
its own new error.
"""

from __future__ import annotations

import contextlib
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _clear_cache,
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)

from kiro_crew.mcp_discovery import McpServerInfo, _probe_cache, _probe_remote, probe_server

pytestmark = pytest.mark.xdist_group(name="mcp_probe_stdio_children")

_OLD = "the server stopped before it answered (exit code 1)\nstderr: not signed in"

_GOOD_SERVER = (
    "import json, sys\n"
    "for line in sys.stdin:\n"
    "    request = json.loads(line)\n"
    "    if request.get('method') == 'initialize':\n"
    "        result = {}\n"
    "    elif request.get('method') == 'tools/list':\n"
    "        result = {'tools': [{'name': 'ping'}]}\n"
    "    else:\n"
    "        continue\n"
    "    reply = {'jsonrpc': '2.0', 'id': request['id'], 'result': result}\n"
    "    print(json.dumps(reply), flush=True)\n"
)

_FAILING_SERVER = "import sys\nsys.stderr.write('still broken\\n')\nsys.exit(3)\n"


@contextlib.contextmanager
def _probe_timeout(secs: int = 5):
    with patch("kiro_crew.config.loader.KiroCrewConfig") as cls:
        cls.load.return_value.dashboard.mcp_probe_timeout_secs = secs
        yield


def _cached_error(name: str) -> str:
    return _probe_cache[name].error


@pytest.fixture(autouse=True)
def _empty_cache():
    _clear_cache()
    yield
    _clear_cache()


@pytest.mark.asyncio
async def test_a_good_stdio_probe_drops_the_cached_error(tmp_path) -> None:
    stub = tmp_path / "good.py"
    stub.write_text(_GOOD_SERVER, encoding="utf-8")
    # The row as list_servers builds it from a cached failure.
    server = McpServerInfo(name="flaky", command=sys.executable, args=[str(stub)])
    server.status, server.error = "error", _OLD

    with _probe_timeout():
        result = await probe_server(server)

    assert result.status == "ok", result.error
    assert result.tools == ["ping"]
    assert result.error == ""
    assert _cached_error("flaky") == ""


@pytest.mark.asyncio
async def test_a_failing_stdio_probe_writes_its_own_error(tmp_path) -> None:
    stub = tmp_path / "bad.py"
    stub.write_text(_FAILING_SERVER, encoding="utf-8")
    server = McpServerInfo(name="flaky", command=sys.executable, args=[str(stub)])
    server.status, server.error = "error", "timeout"

    with _probe_timeout():
        result = await probe_server(server)

    assert result.status == "error"
    assert "exit code 3" in result.error
    assert "still broken" in result.error
    assert "timeout" not in result.error


def _resp(status: int, payload: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status = status
    resp.content_type = "application/json"
    resp.headers = {}
    resp.json = AsyncMock(return_value=payload or {})
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


@pytest.mark.asyncio
async def test_a_good_remote_probe_drops_the_cached_error() -> None:
    server = McpServerInfo(name="remote", url="https://example.com/mcp")
    server.status, server.error = "error", "HTTP 500"

    session = MagicMock()
    session.post = MagicMock(
        side_effect=[
            _resp(200, {"jsonrpc": "2.0", "id": 1, "result": {}}),
            _resp(202),
            _resp(200, {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "search"}]}}),
        ]
    )
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)

    with patch("kiro_crew.mcp_discovery.aiohttp.ClientSession", return_value=session):
        result = await _probe_remote(server)

    assert result.status == "ok"
    assert result.tools == ["search"]
    assert result.error == ""
    assert _cached_error("remote") == ""
