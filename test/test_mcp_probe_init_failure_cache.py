"""A stdio server that fails ``initialize`` after an ``ok`` probe stops reading ``ok``.

``GET /api/mcp`` renders the cached row, so a failure the probe does not cache leaves
the earlier ``ok`` and tool count in force for the 30-minute cache lifetime. These
cover the two ways a started server can fail ``initialize`` (it exits, or it answers
with an error) beside the ``tools/list`` failure and the pre-flight identity, which
caches nothing.
"""

from __future__ import annotations

import json
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _clear_cache,
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)

from kiro_crew.dashboard.handlers import mcp as mcp_mod
from kiro_crew.mcp_discovery import (
    McpServerInfo,
    _probe_cache,
    list_servers,
    probe_all,
    probe_server,
)

pytestmark = pytest.mark.xdist_group(name="mcp_probe_stdio_children")

# Answers ``initialize`` and ``tools/list`` unless the mode file names a failure: ``crash``
# exits at once, ``refuse`` answers ``initialize`` with an error, ``no-tools`` answers
# ``tools/list`` with an error.
_SERVER = (
    "import json, os, sys\n"
    "FLAG = {flag!r}\n"
    "mode = open(FLAG).read().strip() if os.path.exists(FLAG) else 'ok'\n"
    "if mode == 'crash':\n"
    "    sys.exit(3)\n"
    "for line in sys.stdin:\n"
    "    request = json.loads(line)\n"
    "    method = request.get('method')\n"
    "    if method == 'initialize' and mode == 'refuse':\n"
    "        reply = {{'error': {{'code': -1, 'message': 'refused'}}}}\n"
    "    elif method == 'tools/list' and mode == 'no-tools':\n"
    "        reply = {{'error': {{'code': -1, 'message': 'no list'}}}}\n"
    "    elif method == 'initialize':\n"
    "        reply = {{'result': {{}}}}\n"
    "    elif method == 'tools/list':\n"
    "        reply = {{'result': {{'tools': [{{'name': 'a'}}]}}}}\n"
    "    else:\n"
    "        continue\n"
    "    print(json.dumps({{'jsonrpc': '2.0', 'id': request['id'], **reply}}), flush=True)\n"
)


class TestStdioProbeFailureAfterOk:
    def setup_method(self) -> None:
        _clear_cache()

    def teardown_method(self) -> None:
        _clear_cache()

    @staticmethod
    def _configure(tmp_path, monkeypatch) -> "tuple[object, McpServerInfo]":
        flag = tmp_path / "mode"
        stub = tmp_path / "server.py"
        stub.write_text(_SERVER.format(flag=str(flag)), encoding="utf-8")
        agent_dir = tmp_path / "agents"
        agent_dir.mkdir()
        spec = {"command": sys.executable, "args": [str(stub)]}
        (agent_dir / "defaults.json").write_text(json.dumps({"mcpServers": {"flip": spec}}))
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
        monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (tmp_path / "absent",))
        monkeypatch.setattr("kiro_crew.mcp_discovery.Path.home", lambda: tmp_path)
        return flag, McpServerInfo(name="flip", command=sys.executable, args=[str(stub)])

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "mode,error",
        [
            pytest.param(
                "crash", "the server stopped before it answered (exit code 3)", id="exits"
            ),
            pytest.param("refuse", "refused", id="initialize-error"),
            pytest.param("no-tools", "tools/list: no list", id="tools-list-error"),
        ],
    )
    async def test_the_row_reads_the_failure_not_the_earlier_ok(
        self, tmp_path, monkeypatch, mode, error
    ) -> None:
        flag, _server = self._configure(tmp_path, monkeypatch)
        await probe_all()
        row = {s.name: s for s in list_servers()}["flip"]
        assert (row.status, row.tools) == ("ok", ["a"])

        flag.write_text(mode)
        await probe_all()

        row = {s.name: s for s in list_servers()}["flip"]
        assert (row.status, row.error) == ("error", error)
        assert row.tools == ["a"]  # the last good list is kept beside the failure

    @pytest.mark.asyncio
    async def test_a_preflight_run_under_another_identity_is_not_cached(
        self, tmp_path, monkeypatch
    ) -> None:
        flag, server = self._configure(tmp_path, monkeypatch)
        await probe_all()
        before = _probe_cache["flip"]
        flag.write_text("crash")

        result = await probe_server(server, client_info={"name": "preflight", "version": "1"})

        assert result.status == "error"
        assert _probe_cache["flip"] is before


class _App(dict):
    pass


class _Request(dict):
    def __init__(self, state) -> None:
        super().__init__(user="local-app", app="")
        self.app = _App(state=state)


class _State:
    def __init__(self) -> None:
        self._background_tasks: set = set()
        self.sessions = SimpleNamespace(final_drain_started=False)

    def push_refresh(self, _name: str) -> None:
        pass


class TestMcpServersPageAfterAFailedRound:
    """What ``GET /api/mcp`` says once the background probe round has found the failure."""

    def setup_method(self) -> None:
        _clear_cache()

    def teardown_method(self) -> None:
        _clear_cache()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["crash", "refuse"])
    async def test_the_page_row_reads_error(self, tmp_path, monkeypatch, mode) -> None:
        flag, _server = TestStdioProbeFailureAfterOk._configure(tmp_path, monkeypatch)
        monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", tmp_path / "absent.json")
        monkeypatch.setattr(mcp_mod, "_kirocrew_mcp_json", lambda: tmp_path / "absent-kc.json")
        monkeypatch.setattr(mcp_mod, "_mcp_probe_cache", [])
        monkeypatch.setattr(mcp_mod, "_mcp_probe_in_progress", False)
        monkeypatch.setattr(mcp_mod, "_bg_mcp_probe", AsyncMock(return_value=None))
        # Patched before the first round writes it, so undo restores the pre-test value.
        monkeypatch.setattr(mcp_mod, "_mcp_probe_ts", 0.0)
        state = _State()
        await mcp_mod._run_mcp_probe(state)
        monkeypatch.setattr(mcp_mod, "_mcp_probe_ts", time.time())
        flag.write_text(mode)
        await mcp_mod._run_mcp_probe(state)
        monkeypatch.setattr(mcp_mod, "_mcp_probe_ts", time.time())

        resp = await mcp_mod.api_mcp_servers(_Request(state))

        row = {r["name"]: r for r in json.loads(resp.body)}["flip"]
        assert row["status"] == "error"
