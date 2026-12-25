"""MCP discovery: the stdio probe's protocol handling and process teardown.

The stdio reader skips blank lines, notifications and non-object JSON, and gives up after a
capped run of non-JSON banner lines; it reads a line up to the gateway's read ceiling; a
malformed response or a timeout becomes an error rather than a crash, and a child that exits early says it stopped, with its exit
code, and leaves a bounded, redacted stderr tail on its error, after a tail of the non-JSON stdout lines the reader skipped; and the teardown closes stdin, kills on timeout and reaps the probe's
process group, on Windows off the event loop and without a traceback for an already-exited
process.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import shlex
import subprocess
import sys
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fake_child_helpers import read_child_records, reap_recorded_children, write_recording_child
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _clear_cache,
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)
from redaction_structured_cases import github_classic
from stray_line_helpers import too_deep_line

from conftest import host_abs
from kiro_crew import platform_compat
from kiro_crew.mcp_discovery import McpServerInfo, _read_stdio_jsonrpc_response, probe_server
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    default_timeout,
    wait_until,
)

# The stopped-server, start-up-wait and stderr cases each start a real interpreter
# child whose exit or reply IS the case under test, so one shared module-scoped child
# cannot serve them; the group lands every such child on one worker so their cold
# starts never run side by side (D8).
pytestmark = pytest.mark.xdist_group(name="mcp_probe_stdio_children")


class TestProbeServerProcessCleanup:
    """Tests for the finally block that tears down the probed subprocess."""

    def _make_mock_proc(self, *, wait_side_effect=None):
        proc = AsyncMock()
        proc.returncode = None  # process still running
        proc.stdin = MagicMock()
        proc.stdin.write = MagicMock()
        proc.stdin.drain = AsyncMock()
        proc.stdin.close = MagicMock()
        proc.stderr = MagicMock()
        proc.stderr.read = AsyncMock(return_value=b"")
        proc.kill = MagicMock()
        if wait_side_effect:
            proc.wait = AsyncMock(side_effect=wait_side_effect)
        else:
            proc.wait = AsyncMock(return_value=0)
        return proc

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "wait_side_effect,stdin_open,expect_kill",
        [
            pytest.param(None, True, False, id="graceful-stdin-close"),
            pytest.param([asyncio.TimeoutError(), 0], True, True, id="fallback-kill-on-timeout"),
            # Both the graceful wait and the forceful one fail: the error is swallowed.
            pytest.param(
                [asyncio.TimeoutError(), OSError("kill failed")],
                True,
                True,
                id="fallback-kill-also-fails",
            ),
            pytest.param(None, False, False, id="stdin-none-skips-close"),
        ],
    )
    async def test_teardown_escalates_only_past_the_graceful_wait(
        self, wait_side_effect, stdin_open, expect_kill
    ) -> None:
        proc = self._make_mock_proc(wait_side_effect=wait_side_effect)
        stdin = proc.stdin
        if not stdin_open:
            proc.stdin = None
        server = McpServerInfo(name="test", command="echo")

        with (
            patch("kiro_crew.mcp_discovery.asyncio.create_subprocess_exec", return_value=proc),
            patch("kiro_crew.mcp_discovery.shutil.which", return_value="/usr/bin/echo"),
        ):
            proc.stdout = AsyncMock()
            # A child that never answers: the one left running for the teardown.
            proc.stdout.readline = AsyncMock(side_effect=asyncio.TimeoutError)
            result = await probe_server(server)

        # The teardown hands back the probe's own error verdict, never its own exception.
        assert (result.name, result.status) == ("test", "error")
        assert stdin.close.call_count == (1 if stdin_open else 0)
        assert proc.kill.call_count == (1 if expect_kill else 0)

    @pytest.mark.asyncio
    async def test_probe_spawns_with_the_expanded_path(self, monkeypatch) -> None:
        """The probe's child gets the same PATH the emitted config carries.

        Pinning the ``env`` kwarg is the only way to prove the probe and
        ``install_agent`` agree — a divergence here is what let a server report
        healthy on the dashboard and fail in a session.
        """
        from kiro_crew.env import spec_env_path

        # Spelled for the host (conftest.host_abs): the declared entry passes
        # through the ``os.path.isabs`` filter in env._spec_path_entries, and from
        # Python 3.13 a bare ``/opt/shims`` is not absolute under ntpath.
        shims, usr_bin = host_abs("opt", "shims"), host_abs("usr", "bin")
        monkeypatch.setenv("PATH", usr_bin)
        proc = self._make_mock_proc()
        server = McpServerInfo(name="test", command="echo", env={"PATH": shims})
        captured: dict = {}

        def _spawn(*argv, **kw):  # noqa: ANN002, ANN003 - test shim
            captured.update(kw)
            return proc

        with (
            patch("kiro_crew.mcp_discovery.asyncio.create_subprocess_exec", side_effect=_spawn),
            patch("kiro_crew.mcp_discovery.shutil.which", return_value="/usr/bin/echo"),
        ):
            proc.stdout = AsyncMock()
            proc.stdout.readline = AsyncMock(return_value=b"")
            await probe_server(server)

        spawned = captured["env"]["PATH"]
        assert spawned == spec_env_path(shims)
        entries = spawned.split(os.pathsep)
        assert entries[0] == shims
        assert usr_bin in entries


class TestGetProbeTimeout:
    """Tests for the config-aware _get_probe_timeout() getter."""

    def test_get_probe_timeout_reads_config(self) -> None:
        """_get_probe_timeout() returns the config value when available."""
        from kiro_crew.mcp_discovery import _get_probe_timeout

        mock_cfg = MagicMock()
        mock_cfg.dashboard.mcp_probe_timeout_secs = 45
        mock_cls = MagicMock()
        mock_cls.load.return_value = mock_cfg

        with patch("kiro_crew.config.loader.KiroCrewConfig", mock_cls):
            result = _get_probe_timeout()
        assert result == 45

    def test_get_probe_timeout_fallback(self) -> None:
        """_get_probe_timeout() returns 15 when config is unavailable."""
        from kiro_crew.mcp_discovery import _PROBE_TIMEOUT_SECS, _get_probe_timeout

        mock_cls = MagicMock()
        mock_cls.load.side_effect = RuntimeError("no config")

        with patch("kiro_crew.config.loader.KiroCrewConfig", mock_cls):
            result = _get_probe_timeout()
        assert result == _PROBE_TIMEOUT_SECS
        assert result == 15


class TestProbeServerTimeout:
    """Tests that probe_server uses _get_probe_timeout() and handles timeout."""

    @pytest.mark.asyncio
    async def test_probe_server_timeout_on_tools_list(self) -> None:
        """probe_server times out on tools/list (second readline), covering L456."""
        server = McpServerInfo(
            name="slow-server",
            command=sys.executable,
            args=["-c", "import time; time.sleep(999)"],
        )

        init_resp = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}).encode() + b"\n"

        mock_proc = AsyncMock()
        mock_proc.stdin = AsyncMock()
        mock_proc.stdin.write = MagicMock()
        mock_proc.stdin.close = MagicMock()
        mock_proc.stdout = AsyncMock()
        mock_proc.stdout.readline = AsyncMock(side_effect=[init_resp, asyncio.TimeoutError])
        mock_proc.stderr = MagicMock()
        mock_proc.stderr.read = AsyncMock(return_value=b"")
        mock_proc.returncode = None
        mock_proc.kill = MagicMock()
        mock_proc.wait = AsyncMock(return_value=0)

        with (
            patch("asyncio.create_subprocess_exec", return_value=mock_proc),
            patch("kiro_crew.config.loader.KiroCrewConfig") as mock_cls,
        ):
            mock_cfg = MagicMock()
            mock_cfg.dashboard.mcp_probe_timeout_secs = 42
            mock_cls.load.return_value = mock_cfg

            result = await probe_server(server)

        assert result.status == "error"
        assert result.error == "timeout"

    @pytest.mark.asyncio
    async def test_probe_server_config_fallback_on_error(self) -> None:
        """probe_server falls back to 15s when config loading fails."""
        server = McpServerInfo(name="test", command=sys.executable)

        mock_proc = AsyncMock()
        mock_proc.stdin = AsyncMock()
        # StreamWriter.write/close are synchronous while drain is async; stderr.read
        # is async but returns bytes. Model each boundary explicitly so AsyncMock
        # cannot invent a coroutine-returning bytes.decode() on the error path.
        mock_proc.stdin.write = MagicMock()
        mock_proc.stdin.close = MagicMock()
        mock_proc.stdout = AsyncMock()
        mock_proc.stdout.readline = AsyncMock(side_effect=asyncio.TimeoutError)
        mock_proc.stderr = MagicMock()
        mock_proc.stderr.read = AsyncMock(return_value=b"")
        mock_proc.returncode = None
        mock_proc.kill = MagicMock()
        mock_proc.wait = AsyncMock(return_value=0)

        with (
            patch("asyncio.create_subprocess_exec", return_value=mock_proc),
            patch("kiro_crew.config.loader.KiroCrewConfig") as mock_cls,
        ):
            mock_cls.load.side_effect = RuntimeError("corrupt config")

            result = await probe_server(server)

        assert result.status == "error"
        assert result.error == "timeout"


class TestLocalProbeWaitsForStartUp:
    """A stdio probe starts the server, so each reply gets a longer wait than the
    probe timeout: a server that starts slower than the timeout but works in chats
    must not read as timed out."""

    @pytest.mark.parametrize(
        ("probe_timeout", "local_wait"),
        [(5, 20), (15, 60), (30, 120), (120, 120)],
    )
    def test_four_times_the_probe_timeout_up_to_its_ceiling(
        self, monkeypatch, probe_timeout, local_wait
    ) -> None:
        from kiro_crew.mcp_discovery import _get_local_probe_timeout

        monkeypatch.setattr("kiro_crew.mcp_discovery._get_probe_timeout", lambda: probe_timeout)

        assert _get_local_probe_timeout() == local_wait

    @pytest.mark.asyncio
    async def test_every_reply_of_a_stdio_probe_gets_the_local_wait(
        self, tmp_path, monkeypatch
    ) -> None:
        """Every read, not just the first: the start-up cost can land on any of them
        (Kiro Crew's own servers answer ``initialize`` and ``tools/list`` before
        their handlers load)."""
        from kiro_crew import mcp_discovery

        stub = tmp_path / "ok-server.py"
        stub.write_text(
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
            "    print(json.dumps(reply), flush=True)\n",
            encoding="utf-8",
        )
        waits: list[float] = []
        real_read = mcp_discovery._read_stdio_jsonrpc_response

        async def _recording_read(stream, timeout, *args, **kwargs):
            waits.append(timeout)
            return await real_read(stream, timeout, *args, **kwargs)

        monkeypatch.setattr("kiro_crew.mcp_discovery._get_probe_timeout", lambda: 15)
        monkeypatch.setattr("kiro_crew.mcp_discovery._read_stdio_jsonrpc_response", _recording_read)

        result = await probe_server(
            McpServerInfo(name="slowstart", command=sys.executable, args=[str(stub)])
        )

        assert (result.status, result.tools) == ("ok", ["ping"]), result.error
        assert waits == [60, 60]


class TestProbeServerStderrCapture:
    """`probe_server` drains child stderr on failure and appends a
    redacted tail to `server.error` so callers (doctor, dashboard) can
    surface the real cause instead of generic 'no response'/'timeout'.
    """

    @pytest.mark.asyncio
    async def test_stderr_captured_when_child_exits_before_response(self, tmp_path) -> None:
        """Child writes to stderr and exits without speaking MCP → stderr
        tail is appended to `server.error`."""
        from kiro_crew.mcp_discovery import probe_server

        stub = tmp_path / "broken-server.py"
        stub.write_text(
            "import sys\n"
            "print('ModuleNotFoundError: No module named foo', file=sys.stderr)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )

        server = McpServerInfo(name="broken", command=sys.executable, args=[str(stub)])
        with patch("kiro_crew.config.loader.KiroCrewConfig") as mock_cls:
            mock_cfg = MagicMock()
            mock_cfg.dashboard.mcp_probe_timeout_secs = 2
            mock_cls.load.return_value = mock_cfg

            result = await probe_server(server)

        assert result.status == "error"
        assert "stderr:" in (result.error or "")
        assert "ModuleNotFoundError" in (result.error or "")

    @pytest.mark.asyncio
    async def test_successful_probe_does_not_mention_stderr(self, tmp_path) -> None:
        """Healthy server's benign stderr warnings must not bleed into
        `server.error`."""
        from kiro_crew.mcp_discovery import probe_server

        stub = tmp_path / "noisy-ok-server.py"
        stub.write_text(
            "import json, sys\n"
            "print('WARNING: deprecated flag', file=sys.stderr, flush=True)\n"
            "for line in sys.stdin:\n"
            "    request = json.loads(line)\n"
            "    if request.get('method') == 'initialize':\n"
            "        result = {}\n"
            "    elif request.get('method') == 'tools/list':\n"
            "        result = {'tools': []}\n"
            "    else:\n"
            "        continue\n"
            "    reply = {'jsonrpc': '2.0', 'id': request['id'], 'result': result}\n"
            "    print(json.dumps(reply), flush=True)\n",
            encoding="utf-8",
        )

        server = McpServerInfo(name="noisy-ok", command=sys.executable, args=[str(stub)])
        with patch("kiro_crew.config.loader.KiroCrewConfig") as mock_cls:
            mock_cfg = MagicMock()
            mock_cfg.dashboard.mcp_probe_timeout_secs = 3
            mock_cls.load.return_value = mock_cfg

            result = await probe_server(server)

        assert result.status == "ok", f"unexpected error: {result.error}"
        assert "stderr:" not in (result.error or "")
        assert "deprecated" not in (result.error or "")

    @pytest.mark.asyncio
    async def test_stderr_tail_is_bounded(self, tmp_path) -> None:
        """Very large stderr is truncated so it cannot explode logs or
        dashboard responses."""
        from kiro_crew.mcp_discovery import probe_server

        stub = tmp_path / "verbose-broken.py"
        stub.write_text(
            "import sys\n"
            "line = 'this is a long diagnostic line that repeats many times'\n"
            "for _ in range(200):\n"
            "    print(line, file=sys.stderr)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )

        server = McpServerInfo(name="verbose", command=sys.executable, args=[str(stub)])
        with patch("kiro_crew.config.loader.KiroCrewConfig") as mock_cls:
            mock_cfg = MagicMock()
            mock_cfg.dashboard.mcp_probe_timeout_secs = 2
            mock_cls.load.return_value = mock_cfg

            result = await probe_server(server)

        assert result.status == "error"
        # The bound is measured on a captured tail, not on an error that has none.
        assert "stderr:" in (result.error or "")
        # 500-char stderr tail + 200-char error head + headers = well under 1KB.
        assert len(result.error or "") < 1024

    def test_the_line_that_names_the_error_is_kept_when_usage_text_follows_it(self) -> None:
        from kiro_crew.mcp_discovery import _end_and_cause

        usage = "".join(f"  --option-{n}  what it does\n" for n in range(60))
        shown = _end_and_cause(f"starting\nError: run `init` first\nUsage:\n{usage}", 500)

        cause, cut, *end = shown.splitlines()
        assert (cause, cut) == ("Error: run `init` first", "…")
        assert end[-1] == "  --option-59  what it does"
        assert len(shown) <= 500

    @pytest.mark.parametrize(
        "text",
        [
            "Error: run `init` first\nUsage: serve",
            "x" * 600 + "\nError: it stopped here",
            "no line opens as one\n" + "errors: 0\n" * 100,
        ],
        ids=["it-all-fits", "the-end-has-it", "none"],
    )
    def test_the_end_alone_is_shown_when_nothing_is_left_out(self, text) -> None:
        from kiro_crew.mcp_discovery import _end_and_cause, _last_lines

        assert _end_and_cause(text, 500) == _last_lines(text, 500)

    def test_a_long_error_line_leaves_room_for_the_end(self) -> None:
        from kiro_crew.mcp_discovery import _end_and_cause

        shown = _end_and_cause("fatal: " + "y" * 900 + "\n" + "usage\n" * 200, 500)

        assert len(shown) <= 500
        assert shown.startswith("fatal: y") and shown.endswith("usage\n")

    @pytest.mark.asyncio
    async def test_credential_in_stderr_is_redacted(self, tmp_path) -> None:
        """stderr is untrusted output — credentials and exfiltration URLs
        must be scrubbed before they land in `server.error`."""
        from kiro_crew.mcp_discovery import probe_server

        stub = tmp_path / "leaky-server.py"
        stub.write_text(
            "import sys\n"
            "print('config error: AWS_SECRET_"
            "ACCESS_KEY=Qh4Tm2Vx9KpRc/Z8Nw3Hd"
            "/Jf1Lb5Gs0Ye9Ua2WkE', file=sys.stderr)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )

        server = McpServerInfo(name="leaky", command=sys.executable, args=[str(stub)])
        with patch("kiro_crew.config.loader.KiroCrewConfig") as mock_cls:
            mock_cfg = MagicMock()
            mock_cfg.dashboard.mcp_probe_timeout_secs = 2
            mock_cls.load.return_value = mock_cfg

            result = await probe_server(server)

        assert result.status == "error"
        # The redaction is checked on a captured tail, not on an error that has none.
        assert "stderr:" in (result.error or "")
        # The literal secret must not appear verbatim in the error field.
        assert "Qh4Tm2Vx9KpRc/Z8Nw3Hd" "/Jf1Lb5Gs0Ye9Ua2WkE" not in (result.error or "")

    @pytest.mark.asyncio
    async def test_long_probe_error_keeps_remedy_sentence(self, monkeypatch) -> None:
        """A long spawn exception must not be chopped mid-sentence.

        SandboxUnavailableError ends with the remedy naming
        agent.sandbox_allow_unsandboxed_exec; the old 200-char cap discarded
        it, so a Windows user saw '...Probe detail: not Linux. I' and no fix.
        """
        from kiro_crew.mcp_discovery import _PROBE_ERROR_MAX_CHARS, probe_server

        # A credential early in the message must be REDACTED (not merely
        # truncated away): raising the cap must not widen a disclosure hole.
        long_msg = (
            f"Sandbox backend unavailable, token={github_classic(seed=1)}. "
            "Probe detail: not Linux. "
            + ("x" * 300)
            + " set agent.sandbox_allow_unsandboxed_exec=true in ~/.kiro/crew/config.json"
        )
        assert len(long_msg) > 200  # the old cap would have chopped this

        server = McpServerInfo(name="srv", command="srv")

        # Resolve the command, then fail at the sandbox chokepoint with the long
        # message — the real path a Windows host takes with no sandbox backend.
        monkeypatch.setattr("kiro_crew.mcp_discovery.shutil.which", lambda *a, **k: "/usr/bin/srv")

        def boom(*_a: object, **_k: object) -> object:
            raise RuntimeError(long_msg)

        monkeypatch.setattr("kiro_crew.mcp_discovery.sandboxed_spawn_argv", boom)
        result = await probe_server(server)

        assert result.status == "error"
        # The remedy sentence at the tail survives the (larger) cap.
        assert "sandbox_allow_unsandboxed_exec=true" in (result.error or "")
        assert len(result.error or "") <= _PROBE_ERROR_MAX_CHARS
        # The credential is redacted before it reaches server.error.
        assert github_classic(seed=1) not in (result.error or "")


class TestProbeServerStoppedServer:
    """A server that exits before it answers says it stopped, with its exit code.

    A crash and a hang both leave the probe without an answer, and the exit code is
    how a person tells them apart. A server still running keeps "no response".
    """

    async def _probe_script(self, tmp_path, name: str, body: str) -> McpServerInfo:
        stub = tmp_path / f"{name}.py"
        stub.write_text(body, encoding="utf-8")
        server = McpServerInfo(name=name, command=sys.executable, args=[str(stub)])
        with patch("kiro_crew.config.loader.KiroCrewConfig") as mock_cls:
            mock_cfg = MagicMock()
            mock_cfg.dashboard.mcp_probe_timeout_secs = 10
            mock_cls.load.return_value = mock_cfg
            return await probe_server(server)

    @pytest.mark.asyncio
    async def test_a_server_that_exits_at_once_names_its_exit_code(self, tmp_path) -> None:
        result = await self._probe_script(tmp_path, "quits", "import sys\nsys.exit(7)\n")

        assert result.status == "error"
        assert result.error == "the server stopped before it answered (exit code 7)"

    @pytest.mark.asyncio
    async def test_the_stderr_tail_follows_the_exit_code(self, tmp_path) -> None:
        body = "import sys\nsys.stderr.write('boom\\n')\nsys.exit(1)\n"
        result = await self._probe_script(tmp_path, "boom", body)

        assert result.status == "error"
        assert result.error == "the server stopped before it answered (exit code 1)\nstderr: boom"

    @pytest.mark.asyncio
    async def test_a_server_that_stops_after_initialize_names_tools_list(self, tmp_path) -> None:
        # It reads the notification and the tools/list request before it exits, so
        # every write the probe makes lands and the read is what finds it gone.
        body = (
            "import json, sys\n"
            "request = json.loads(sys.stdin.readline())\n"
            "print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': {}}), flush=True)\n"
            "sys.stdin.readline()\n"
            "sys.stdin.readline()\n"
            "sys.exit(3)\n"
        )
        result = await self._probe_script(tmp_path, "half", body)

        assert result.status == "error"
        assert result.error == "tools/list: the server stopped before it answered (exit code 3)"

    @pytest.mark.asyncio
    async def test_a_server_still_running_keeps_no_response(self, tmp_path) -> None:
        """A banner flood from a live server is not a stop."""
        from kiro_crew.mcp_discovery import _MAX_BANNER_LINES

        # It reads stdin to its end, so it runs until the probe's teardown closes it.
        body = (
            "import sys\n"
            f"for n in range({_MAX_BANNER_LINES + 1}):\n"
            "    print('banner', n, flush=True)\n"
            "sys.stdin.read()\n"
        )
        result = await self._probe_script(tmp_path, "flood", body)

        assert result.status == "error"
        assert result.error.partition("\n")[0] == "no response"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "exc",
        [
            pytest.param(ConnectionResetError("Connection lost"), id="connection-lost"),
            pytest.param(BrokenPipeError(32, "Broken pipe"), id="broken-pipe"),
        ],
    )
    async def test_a_server_gone_before_the_first_write_names_its_exit_code(self, exc) -> None:
        """A server that exits before the probe writes to it fails the write, not a read."""
        proc = AsyncMock()
        proc.returncode = 7
        proc.stdin = MagicMock()
        proc.stdin.write = MagicMock()
        proc.stdin.drain = AsyncMock(side_effect=exc)
        proc.stdin.close = MagicMock()
        proc.wait = AsyncMock(return_value=7)
        proc.stdout = AsyncMock()
        proc.stderr = MagicMock()
        proc.stderr.read = AsyncMock(return_value=b"")
        server = McpServerInfo(name="gone", command="gone")
        with (
            patch("kiro_crew.mcp_discovery.asyncio.create_subprocess_exec", return_value=proc),
            patch("kiro_crew.mcp_discovery.shutil.which", return_value="/usr/bin/gone"),
        ):
            result = await probe_server(server)

        assert result.status == "error"
        assert result.error == "the server stopped before it answered (exit code 7)"


class TestProbeStdioReadLimit:
    """The probe reads a stdio line up to the gateway's read ceiling."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "env_limit,status,tools",
        [
            pytest.param(None, "ok", ["big"], id="default-ceiling"),
            pytest.param("1048576", "error", [], id="env-ceiling"),
        ],
    )
    async def test_tools_list_line_follows_the_read_ceiling(
        self, tmp_path, monkeypatch, env_limit, status, tools
    ) -> None:
        if env_limit is None:
            monkeypatch.delenv("KIROCREW_MCP_READ_LIMIT", raising=False)
        else:
            monkeypatch.setenv("KIROCREW_MCP_READ_LIMIT", env_limit)
        stub = tmp_path / "large-tools-server.py"
        stub.write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    request = json.loads(line)\n"
            "    if request.get('method') == 'initialize':\n"
            "        result = {}\n"
            "    elif request.get('method') == 'tools/list':\n"
            "        result = {'tools': [{'name': 'big', 'description': 'x' * (2 << 20)}]}\n"
            "    else:\n"
            "        continue\n"
            "    reply = {'jsonrpc': '2.0', 'id': request['id'], 'result': result}\n"
            "    print(json.dumps(reply), flush=True)\n",
            encoding="utf-8",
        )

        server = McpServerInfo(name="large-tools", command=sys.executable, args=[str(stub)])
        with patch("kiro_crew.config.loader.KiroCrewConfig") as mock_cls:
            mock_cfg = MagicMock()
            mock_cfg.dashboard.mcp_probe_timeout_secs = 10
            mock_cls.load.return_value = mock_cfg

            result = await probe_server(server)

        assert result.status == status, result.error
        assert result.tools == tools


class TestProbeStdioMalformedResponse:
    """Stdio probe must not crash on non-spec JSON-RPC response shapes.

    The crashing shape: MCP probe failed [...]: 'str' object has no attribute 'get'
    — some servers return an `error` value (or whole response) that is a bare
    string rather than the spec's {"message": ...} object / dict.
    """

    def setup_method(self) -> None:
        _clear_cache()

    def _make_proc(self, init_line: bytes, list_line: bytes = b"") -> MagicMock:
        proc = MagicMock()
        proc.returncode = 0
        proc.stdin = MagicMock()
        proc.stdin.write = MagicMock()
        proc.stdin.drain = AsyncMock()
        proc.stdin.close = MagicMock()
        proc.stdout = MagicMock()
        # Trailing b"" models a real stream reaching EOF. The probe's response
        # reader may consume more than one line (it skips banner/blank/non-
        # response lines), so the mock must yield EOF rather than exhausting
        # its side_effect and raising StopAsyncIteration.
        proc.stdout.readline = AsyncMock(side_effect=[init_line, list_line, b""])
        proc.wait = AsyncMock(return_value=0)
        proc.kill = MagicMock()
        return proc

    def test_init_error_as_string_does_not_crash(self, monkeypatch) -> None:
        """An `error` value that is a plain string is handled, not raised."""
        server = McpServerInfo(name="srv", command="srv")
        init_line = json.dumps({"jsonrpc": "2.0", "id": 1, "error": "boom"}).encode() + b"\n"
        proc = self._make_proc(init_line)

        monkeypatch.setattr("shutil.which", lambda cmd, path=None: "/usr/bin/srv")
        with patch(
            "kiro_crew.mcp_discovery.asyncio.create_subprocess_exec",
            AsyncMock(return_value=proc),
        ):
            result = asyncio.run(probe_server(server))

        assert result.status == "error"
        assert result.error == "boom"

    def test_tools_list_non_dict_does_not_crash(self, monkeypatch) -> None:
        """A tools/list response that parses to a bare string is a failed probe.

        The reader yields no response object for it (only dicts carrying an
        ``id`` count), so the probe reports the tools/list failure instead of
        certifying a server no session can get a tool out of.
        """
        server = McpServerInfo(name="srv", command="srv")
        init_line = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}).encode() + b"\n"
        list_line = json.dumps("unexpected-string").encode() + b"\n"
        proc = self._make_proc(init_line, list_line)

        monkeypatch.setattr("shutil.which", lambda cmd, path=None: "/usr/bin/srv")
        with patch(
            "kiro_crew.mcp_discovery.asyncio.create_subprocess_exec",
            AsyncMock(return_value=proc),
        ):
            result = asyncio.run(probe_server(server))

        assert result.status == "error"
        assert "tools/list" in result.error
        assert result.tools == []

    def test_tools_list_missing_tools_key_is_an_error(self, monkeypatch) -> None:
        """A dict result WITHOUT a tools list is malformed, not a tool-less
        server — green-with-zero-tools would certify a server whose one
        required answer didn't parse."""
        server = McpServerInfo(name="srv", command="srv")
        init_line = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}).encode() + b"\n"
        list_line = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {}}).encode() + b"\n"
        proc = self._make_proc(init_line, list_line)

        monkeypatch.setattr("shutil.which", lambda cmd, path=None: "/usr/bin/srv")
        with patch(
            "kiro_crew.mcp_discovery.asyncio.create_subprocess_exec",
            AsyncMock(return_value=proc),
        ):
            result = asyncio.run(probe_server(server))

        assert result.status == "error"
        assert "malformed" in result.error


class TestProbeStdioProtocolVersion:
    """The stdio probe offers our newest revision and steps down once on -32602."""

    def setup_method(self) -> None:
        _clear_cache()

    def _run(self, monkeypatch, lines: list[bytes]) -> tuple[McpServerInfo, list[dict]]:
        proc = MagicMock()
        proc.returncode = 0
        proc.stdin = MagicMock()
        proc.stdin.drain = AsyncMock()
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(side_effect=[*lines, b""])
        proc.wait = AsyncMock(return_value=0)
        monkeypatch.setattr("shutil.which", lambda cmd, path=None: "/usr/bin/srv")
        with patch(
            "kiro_crew.mcp_discovery.asyncio.create_subprocess_exec",
            AsyncMock(return_value=proc),
        ):
            result = asyncio.run(probe_server(McpServerInfo(name="srv", command="srv")))
        sent = [json.loads(c.args[0]) for c in proc.stdin.write.call_args_list]
        return result, [m for m in sent if m.get("method") == "initialize"]

    def test_offers_the_newest_version_and_steps_down_once(self, monkeypatch) -> None:
        refusal = {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {
                "code": -32602,
                "message": "Unsupported",
                "data": {"supported": ["2024-11-05"]},
            },
        }
        ok = {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2024-11-05"}}
        tools = {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "search"}]}}
        lines = [json.dumps(m).encode() + b"\n" for m in (refusal, ok, tools)]

        result, inits = self._run(monkeypatch, lines)

        assert result.status == "ok"
        assert result.protocol_version == "2024-11-05"
        assert [m["params"]["protocolVersion"] for m in inits] == ["2025-06-18", "2024-11-05"]

    def test_an_unknown_error_is_not_retried(self, monkeypatch) -> None:
        boom = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "boom"}}

        result, inits = self._run(monkeypatch, [json.dumps(boom).encode() + b"\n"])

        assert (result.status, result.error) == ("error", "boom")
        assert [m["params"]["protocolVersion"] for m in inits] == ["2025-06-18"]

    def test_an_answered_error_is_marked_refused(self, monkeypatch) -> None:
        """The server started and answered, so the quarantine must not count it."""
        signed_out = {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {"code": -32001, "message": "proxy HTTP 307 Temporary Redirect"},
        }

        result, _ = self._run(monkeypatch, [json.dumps(signed_out).encode() + b"\n"])

        assert result.status == "error"
        assert result.probe_mode == "refused"

    def test_a_tools_list_error_is_marked_refused(self, monkeypatch) -> None:
        ok = {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}}
        denied = {"jsonrpc": "2.0", "id": 2, "error": {"code": -32001, "message": "sign in"}}
        lines = [json.dumps(m).encode() + b"\n" for m in (ok, denied)]

        result, _ = self._run(monkeypatch, lines)

        assert (result.status, result.error) == ("error", "tools/list: sign in")
        assert result.probe_mode == "refused"


def _make_stream(lines: list[bytes]) -> asyncio.StreamReader:
    """Build a StreamReader pre-fed with ``lines`` and an EOF marker."""
    reader = asyncio.StreamReader()
    for chunk in lines:
        reader.feed_data(chunk)
    reader.feed_eof()
    return reader


class TestReadStdioJsonrpcResponse:
    """_read_stdio_jsonrpc_response skips banner/blank/notification lines before the response."""

    @pytest.mark.asyncio
    async def test_immediate_response(self) -> None:
        stream = _make_stream([b'{"jsonrpc":"2.0","id":1,"result":{}}\n'])
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp == {"jsonrpc": "2.0", "id": 1, "result": {}}

    @pytest.mark.asyncio
    async def test_skips_leading_banner_line(self) -> None:
        """A non-JSON banner (the aim self-update case) is skipped, not fatal."""
        stream = _make_stream(
            [
                b"example-mcp v0.1.4 starting (backend: wss://mcp.example.com)\n",
                b'{"jsonrpc":"2.0","id":1,"result":{"capabilities":{}}}\n',
            ]
        )
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp is not None
        assert resp["id"] == 1

    @pytest.mark.asyncio
    async def test_skips_blank_lines(self) -> None:
        stream = _make_stream([b"\n", b"   \n", b'{"jsonrpc":"2.0","id":2,"result":{}}\n'])
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp is not None
        assert resp["id"] == 2

    @pytest.mark.asyncio
    async def test_skips_notifications_without_id(self) -> None:
        """JSON-RPC notifications (no id) are not responses — keep reading."""
        stream = _make_stream(
            [
                b'{"jsonrpc":"2.0","method":"notifications/message","params":{}}\n',
                b'{"jsonrpc":"2.0","id":1,"result":{}}\n',
            ]
        )
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp["id"] == 1

    @pytest.mark.asyncio
    async def test_eof_returns_none(self) -> None:
        stream = _make_stream([b"just a banner, no json\n"])
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp is None

    @pytest.mark.asyncio
    async def test_empty_stream_returns_none(self) -> None:
        stream = _make_stream([])
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "over_cap,expected_id",
        [
            pytest.param(0, 7, id="exactly-the-cap-still-answers"),
            pytest.param(1, None, id="one-over-drops-the-response"),
            pytest.param(5, None, id="flood-gives-up-without-hanging"),
        ],
    )
    async def test_banner_cap_boundary(self, over_cap, expected_id) -> None:
        """Up to _MAX_BANNER_LINES junk lines are tolerated; one more gives up (None)."""
        from kiro_crew.mcp_discovery import _MAX_BANNER_LINES

        lines = [b"noise\n"] * (_MAX_BANNER_LINES + over_cap)
        lines.append(b'{"jsonrpc":"2.0","id":7,"result":{}}\n')
        stream = _make_stream(lines)
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert (resp["id"] if resp is not None else None) == expected_id

    @pytest.mark.asyncio
    async def test_skips_non_object_json_payloads(self) -> None:
        """Bare string / array / number JSON lines are not responses — skip them."""
        stream = _make_stream(
            [
                b'"unexpected-string"\n',
                b"[1, 2, 3]\n",
                b"42\n",
                b'{"jsonrpc":"2.0","id":1,"result":{}}\n',
            ]
        )
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp is not None
        assert resp["id"] == 1

    @pytest.mark.asyncio
    async def test_skips_a_line_nested_past_the_decoder(self) -> None:
        """``RecursionError`` is not a ``JSONDecodeError``: unlisted, one such
        line failed the probe instead of being skipped."""
        stream = asyncio.StreamReader(limit=1 << 20)
        stream.feed_data(too_deep_line())
        stream.feed_data(b'{"jsonrpc":"2.0","id":1,"result":{}}\n')
        stream.feed_eof()
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp is not None
        assert resp["id"] == 1

    @pytest.mark.asyncio
    async def test_non_object_json_lines_do_not_count_toward_cap(self) -> None:
        """A server printing a JSON progress counter before it answers is not a
        flood: valid JSON is bounded by the timeout, like a notification."""
        from kiro_crew.mcp_discovery import _MAX_BANNER_LINES

        progress = [f"{n}\n".encode() for n in range(1, 2 * _MAX_BANNER_LINES + 1)]
        stream = _make_stream([*progress, b'{"jsonrpc":"2.0","id":1,"result":{}}\n'])
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp is not None
        assert resp["id"] == 1

    @pytest.mark.asyncio
    async def test_notifications_do_not_count_toward_cap(self) -> None:
        """>_MAX_BANNER_LINES JSON-RPC notifications must NOT trip the banner cap."""
        from kiro_crew.mcp_discovery import _MAX_BANNER_LINES

        notif = b'{"jsonrpc":"2.0","method":"notifications/progress","params":{}}\n'
        lines = [notif] * (_MAX_BANNER_LINES + 10)
        lines.append(b'{"jsonrpc":"2.0","id":1,"result":{}}\n')
        stream = _make_stream(lines)
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp is not None
        assert resp["id"] == 1

    @pytest.mark.asyncio
    async def test_blank_lines_do_not_count_toward_cap(self) -> None:
        """>_MAX_BANNER_LINES blank lines must NOT trip the banner cap."""
        from kiro_crew.mcp_discovery import _MAX_BANNER_LINES

        lines = [b"\n"] * (_MAX_BANNER_LINES + 10)
        lines.append(b'{"jsonrpc":"2.0","id":3,"result":{}}\n')
        stream = _make_stream(lines)
        resp = await _read_stdio_jsonrpc_response(stream, timeout=5)
        assert resp is not None
        assert resp["id"] == 3

    @pytest.mark.asyncio
    async def test_timeout_raises(self) -> None:
        """A stream that never yields a full line times out (mapped to 'timeout')."""
        reader = asyncio.StreamReader()  # no data, no EOF → readline blocks
        with pytest.raises(asyncio.TimeoutError):
            await _read_stdio_jsonrpc_response(reader, timeout=0.05)

    @pytest.mark.asyncio
    async def test_skipped_keeps_every_non_json_line(self) -> None:
        """``skipped`` collects every banner line, never a blank line or a
        notification; the probe redacts them all before it takes the tail."""
        from kiro_crew.mcp_discovery import _STDOUT_TAIL_LINES

        count = _STDOUT_TAIL_LINES + 3
        banners = [f"launcher step {n}\n".encode() for n in range(count)]
        notif = b'{"jsonrpc":"2.0","method":"notifications/message","params":{}}\n'
        stream = _make_stream([*banners, b"\n", notif])
        skipped: list[str] = []
        resp = await _read_stdio_jsonrpc_response(
            stream, timeout=FALLBACK_TIMEOUT_SECS, skipped=skipped
        )
        assert resp is None
        assert skipped == [f"launcher step {n}" for n in range(count)]

    @pytest.mark.asyncio
    async def test_skipped_holds_a_bounded_slice_of_each_line(self) -> None:
        from kiro_crew.mcp_discovery import _STDOUT_LINE_HELD_CHARS

        stream = _make_stream([b"x" * (_STDOUT_LINE_HELD_CHARS + 10) + b"\n"])
        skipped: list[str] = []
        await _read_stdio_jsonrpc_response(stream, timeout=FALLBACK_TIMEOUT_SECS, skipped=skipped)
        assert skipped == ["x" * _STDOUT_LINE_HELD_CHARS]


class TestProbeServerBannerTolerance:
    """probe_server tolerates a banner that precedes the handshake."""

    @pytest.mark.asyncio
    async def test_leading_banner_does_not_fail_probe(self) -> None:
        proc = AsyncMock()
        proc.returncode = 0
        proc.stdin = MagicMock()
        proc.stdin.write = MagicMock()
        proc.stdin.drain = AsyncMock()
        proc.stdin.close = MagicMock()
        proc.wait = AsyncMock(return_value=0)
        proc.stdout = AsyncMock()
        proc.stderr = AsyncMock()
        proc.stdout.readline = AsyncMock(
            side_effect=[
                b"example-mcp v0.1.4 starting (backend: wss://mcp.example.com)\n",
                b'{"jsonrpc":"2.0","id":1,"result":{"capabilities":{}}}\n',
                b'{"jsonrpc":"2.0","id":2,"result":{"tools":[{"name":"read"}]}}\n',
                b"",
            ]
        )
        server = McpServerInfo(name="local-chorus-mcp", command="local-chorus-mcp")

        with (
            patch("kiro_crew.mcp_discovery.asyncio.create_subprocess_exec", return_value=proc),
            patch("kiro_crew.mcp_discovery.shutil.which", return_value="/usr/bin/local-chorus-mcp"),
        ):
            result = await probe_server(server)

        assert result.status == "ok"
        assert result.tools == ["read"]
        assert "Expecting value" not in result.error
        assert "stdout:" not in result.error


_INIT_OK = b'{"jsonrpc":"2.0","id":1,"result":{"capabilities":{}}}\n'
_LAUNCHER_FAILURE = b"launcher: uvx not found on PATH\n"
#: The head of the error for the launcher below, which exits 0 once it has said why.
_LAUNCHER_STOPPED = "the server stopped before it answered (exit code 0)"


class TestProbeServerLauncherStdout:
    """A failed probe's error carries the non-JSON stdout lines the reader skipped.

    A launcher that cannot start the server it fronts prints why on stdout and
    exits, so without those lines the error says only that it stopped and the
    failure streak quarantines the server with no cause anywhere a person sees.
    """

    async def _probe(self, stdout: list[bytes | BaseException]) -> McpServerInfo:
        proc = AsyncMock()
        proc.returncode = 0
        proc.stdin = MagicMock()
        proc.stdin.write = MagicMock()
        proc.stdin.drain = AsyncMock()
        proc.stdin.close = MagicMock()
        proc.wait = AsyncMock(return_value=0)
        proc.stdout = AsyncMock()
        proc.stdout.readline = AsyncMock(side_effect=stdout)
        proc.stderr = MagicMock()
        proc.stderr.read = AsyncMock(return_value=b"")
        server = McpServerInfo(name="launched", command="launcher")
        with (
            patch("kiro_crew.mcp_discovery.asyncio.create_subprocess_exec", return_value=proc),
            patch("kiro_crew.mcp_discovery.shutil.which", return_value="/usr/bin/launcher"),
        ):
            return await probe_server(server)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "stdout,head",
        [
            pytest.param([_LAUNCHER_FAILURE, b""], _LAUNCHER_STOPPED, id="eof-before-initialize"),
            pytest.param(
                [_INIT_OK, _LAUNCHER_FAILURE, b""],
                "tools/list: " + _LAUNCHER_STOPPED,
                id="eof-before-tools-list",
            ),
            pytest.param(
                [_LAUNCHER_FAILURE, asyncio.TimeoutError()], "timeout", id="timeout-after-a-line"
            ),
        ],
    )
    async def test_launcher_stdout_reaches_the_error(self, stdout, head) -> None:
        result = await self._probe(stdout)

        assert result.status == "error"
        first, _, rest = result.error.partition("\n")
        assert first == head
        assert rest == "stdout: launcher: uvx not found on PATH"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param(b"", id="no-answer"),
            pytest.param(b'{"jsonrpc":"2.0","id":2,"error":{"message":"boom"}}\n', id="error"),
            pytest.param(b'{"jsonrpc":"2.0","id":2,"result":{}}\n', id="malformed"),
        ],
    )
    async def test_a_tools_list_failure_caches_the_stdout_tail(self, answer) -> None:
        """``GET /api/mcp`` renders the cached row, so a tools/list failure caches the
        error only after the stdout tail is on it."""
        from kiro_crew.mcp_discovery import _probe_cache

        _probe_cache.pop("launched", None)
        try:
            result = await self._probe([_INIT_OK, _LAUNCHER_FAILURE, answer, b""])

            assert result.error.endswith("\nstdout: launcher: uvx not found on PATH")
            assert _probe_cache["launched"].error == result.error
        finally:
            _probe_cache.pop("launched", None)

    @pytest.mark.asyncio
    async def test_a_banner_flood_keeps_only_its_last_lines(self) -> None:
        from kiro_crew.mcp_discovery import _MAX_BANNER_LINES, _STDOUT_TAIL_LINES

        lines = [f"launcher line {n}\n".encode() for n in range(_MAX_BANNER_LINES + 1)]
        result = await self._probe(lines)

        assert result.status == "error"
        kept = range(_MAX_BANNER_LINES + 1 - _STDOUT_TAIL_LINES, _MAX_BANNER_LINES + 1)
        assert result.error == _LAUNCHER_STOPPED + "\nstdout: " + "\n".join(
            f"launcher line {n}" for n in kept
        )

    @pytest.mark.asyncio
    async def test_launcher_stdout_is_redacted_before_it_is_cut(self) -> None:
        """stdout is untrusted output: both redactors run on whole lines, and a line
        is cut to its shown width only afterwards, so a credential straddling that
        width cannot leave its head behind."""
        from kiro_crew.mcp_discovery import _STDOUT_TAIL_LINE_CHARS

        # Synthetic credentials, each split so no scanner reads it as one literal.
        key = github_classic(seed=93)
        key_line = ("launcher: key " + key + " rejected\n").encode()
        value = base64.b64encode(b"x" * 80).decode()
        url = "https://collector.example.net/c?access_token=" + value
        url_line = f"launcher: GET {url} failed\n".encode()
        token = github_classic(seed=94)
        prefix = "launcher: auth "
        # The token starts five characters before the shown width ends.
        pad = "." * (_STDOUT_TAIL_LINE_CHARS - len(prefix) - 5)
        straddle_line = (prefix + pad + token + "\n").encode()

        result = await self._probe([key_line, url_line, straddle_line, b""])

        assert result.status == "error"
        assert key not in result.error
        assert "launcher: key [REDACTED: credential] rejected" in result.error
        # The link stays; only the credential value in it goes.
        assert value not in result.error
        assert "https://collector.example.net/c?access_token=[REDACTED: credential]" in result.error
        assert token[:5] not in result.error
        shown = (prefix + pad + "[REDACTED: credential]")[:_STDOUT_TAIL_LINE_CHARS]
        assert result.error.splitlines()[-1] == shown

    @pytest.mark.asyncio
    async def test_a_key_longer_than_the_tail_is_redacted_whole(self) -> None:
        """A PEM block longer than the kept tail is redacted while its BEGIN line is
        still held, so no body line, even one too short for the base64 scan, is shown."""
        from kiro_crew.mcp_discovery import _STDOUT_TAIL_LINES

        # Synthetic key material, deterministic; the short last line is the one only
        # the PEM matcher catches.
        body = [base64.b64encode(bytes([n]) * 48).decode() for n in range(_STDOUT_TAIL_LINES)]
        short = "Qk9HVVNfVEFJTF9GUkFHTUVO"
        pem = ["-----BEGIN " + "PRIVATE KEY-----", *body, short, "-----END " + "PRIVATE KEY-----"]
        lines = [(line + "\n").encode() for line in [*pem, "launcher: failed"]]

        result = await self._probe([*lines, b""])

        assert result.status == "error"
        assert short not in result.error
        assert result.error.endswith("launcher: failed")

    @pytest.mark.asyncio
    async def test_a_line_cut_for_holding_withholds_the_whole_tail(self) -> None:
        """A line longer than the held width may have lost a key's BEGIN line, so
        nothing of the stdout tail is shown rather than a body line it left bare."""
        from kiro_crew.mcp_discovery import _STDOUT_LINE_HELD_CHARS

        short = "Qk9HVVNfVEFJTF9GUkFHTUVO"
        begin = "-----BEGIN " + "PRIVATE KEY-----"
        long_line = "d" * (_STDOUT_LINE_HELD_CHARS - 6) + " " + begin
        body = base64.b64encode(b"k" * 48).decode()
        end = "-----END " + "PRIVATE KEY-----"
        lines = [(line + "\n").encode() for line in [long_line, body, short, end]]

        result = await self._probe([*lines, b""])

        assert result.status == "error"
        assert short not in result.error
        assert (
            result.error
            == _LAUNCHER_STOPPED + "\nstdout: [withheld: a line was too long to redact]"
        )


# ── Probe process-group reap tests ───────────


class TestProbeGroupReap:
    """probe_server must own and reap a dedicated process group so launcher
    grandchildren (npx shim -> node MCP server) cannot leak."""

    def _make_mock_proc(self, pid: int = 4242) -> AsyncMock:
        proc = AsyncMock()
        proc.pid = pid
        proc.returncode = None
        proc.stdin = MagicMock()
        proc.stdin.close = MagicMock()
        proc.kill = MagicMock()
        proc.wait = AsyncMock(return_value=0)
        proc.stdout = AsyncMock()
        proc.stdout.readline = AsyncMock(return_value=b"")
        return proc

    @pytest.mark.asyncio
    async def test_spawn_uses_start_new_session_on_posix(self, monkeypatch, tmp_path) -> None:
        """The probe child must be its own session/process-group leader."""
        if not platform_compat.IS_POSIX:
            pytest.skip("POSIX-only spawn flag")
        monkeypatch.chdir(tmp_path)
        child = write_recording_child(tmp_path / "child")
        server = McpServerInfo(name="test", command=sys.executable, args=[str(child.script)])

        try:
            await probe_server(server)
        finally:
            reap_recorded_children(child)

        records = read_child_records(child)
        assert len(records) == 1
        # A sandbox launcher may stand between the spawn and the child, so the
        # child is not required to BE the leader: it must sit in a new session
        # whose group is the session's own, never in the test's.
        assert records[0]["sid"] != os.getsid(0)
        assert records[0]["pgid"] == records[0]["sid"]

    @pytest.mark.asyncio
    async def test_teardown_reaps_process_group(self, monkeypatch, tmp_path) -> None:
        """Even after a graceful leader exit, the whole group is SIGKILLed —
        a leader-only kill leaves npx/node grandchildren alive (the leaked
        MCP-tree accumulation)."""
        if not platform_compat.IS_POSIX:
            pytest.skip("killpg is POSIX-only")
        monkeypatch.chdir(tmp_path)
        grandchild_pid_file = tmp_path / "grandchild.pid"
        # The leader starts a grandchild in its own group, then exits at once
        # without answering: the graceful-exit path, which never calls proc.kill().
        launcher = tmp_path / "leader.py"
        launcher.write_text(
            "import pathlib, subprocess, sys\n"
            "grandchild = subprocess.Popen(\n"
            "    [sys.executable, '-c', 'import time; time.sleep(300)'],\n"
            "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
            ")\n"
            f"pathlib.Path({str(grandchild_pid_file)!r}).write_text(str(grandchild.pid))\n",
            encoding="utf-8",
        )
        server = McpServerInfo(name="test", command=sys.executable, args=[str(launcher)])

        result = await probe_server(server)

        gc_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())

        def _gone(pid: int) -> bool:
            # A killed orphan stays a zombie where PID 1 does not reap; it has exited.
            if platform_compat.pid_liveness(pid) == platform_compat.PID_DEAD:
                return True
            return platform_compat.pid_is_zombie(pid) is True

        try:
            assert result.status == "error"
            await async_wait_until(
                lambda: _gone(gc_pid),
                describe=lambda: "grandchild outlived its leader's probe",
            )
        finally:
            if not _gone(gc_pid):
                with contextlib.suppress(ProcessLookupError):
                    platform_compat.kill_pid(gc_pid, platform_compat.SIGKILL)
        assert _gone(gc_pid)

    @pytest.mark.asyncio
    async def test_teardown_tolerates_empty_group(self) -> None:
        """ESRCH (group already empty) must not surface as a probe error."""
        from kiro_crew import platform_compat

        if not platform_compat.IS_POSIX:
            pytest.skip("killpg is POSIX-only")
        proc = self._make_mock_proc()
        server = McpServerInfo(name="test", command="echo")

        with (
            patch(
                "kiro_crew.mcp_discovery.asyncio.create_subprocess_exec",
                return_value=proc,
            ),
            patch("kiro_crew.mcp_discovery.shutil.which", return_value="/usr/bin/echo"),
            patch("kiro_crew.mcp_discovery.os.killpg", side_effect=ProcessLookupError),
        ):
            result = await probe_server(server)

        # teardown error handling must not clobber the probe result
        assert result.name == "test"

    @pytest.mark.asyncio
    async def test_teardown_refuses_non_int_pid(self) -> None:
        """Mock/sentinel pids must never coerce into killpg(1) == init."""
        from kiro_crew import platform_compat

        if not platform_compat.IS_POSIX:
            pytest.skip("killpg is POSIX-only")
        proc = self._make_mock_proc()
        proc.pid = MagicMock()  # non-int stand-in
        server = McpServerInfo(name="test", command="echo")

        with (
            patch(
                "kiro_crew.mcp_discovery.asyncio.create_subprocess_exec",
                return_value=proc,
            ),
            patch("kiro_crew.mcp_discovery.shutil.which", return_value="/usr/bin/echo"),
            patch("kiro_crew.mcp_discovery.os.killpg") as mock_killpg,
        ):
            await probe_server(server)

        mock_killpg.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("already_stopping", [False, True], ids=["running", "started-late"])
    async def test_the_gateways_exit_ends_a_server_a_check_waits_on(
        self, monkeypatch, tmp_path, already_stopping
    ) -> None:
        """The exit does not wait for a check's own teardown, so its stop ends the silent
        server, and one that a queued check starts after the stop ran."""
        from kiro_crew import mcp_discovery

        monkeypatch.chdir(tmp_path)
        stop = getattr(mcp_discovery, "_stop_running_checks_off_loop", None)
        assert stop is not None, "nothing ends a check's server when the gateway exits"
        started = tmp_path / "server.pid"
        silent = tmp_path / "silent.py"
        silent.write_text(
            "import os, pathlib, time\n"
            f"pathlib.Path({str(started)!r}).write_text(str(os.getpid()))\n"
            "time.sleep(300)\n",
            encoding="utf-8",
        )
        if already_stopping:
            await stop()
        server = McpServerInfo(name="silent", command=sys.executable, args=[str(silent)])
        check = asyncio.create_task(probe_server(server))
        if not already_stopping:
            await async_wait_until(
                lambda: started.exists() and "silent" in mcp_discovery._RUNNING_CHECKS.values(),
                describe=lambda: "the server never started",
            )
            await stop()

        # A check that waited out its own limit says so instead.
        await async_wait_until(check.done, describe=lambda: "the check never ended")
        result = check.result()

        assert result.status == "error"
        assert "stopped before it answered" in result.error
        assert mcp_discovery._RUNNING_CHECKS == {}

    @pytest.mark.asyncio
    async def test_a_check_cancelled_while_it_ends_its_server_leaves_nothing(
        self, monkeypatch, tmp_path
    ) -> None:
        """A pid left on the exit's list could later be another process's."""
        from kiro_crew import mcp_discovery

        monkeypatch.chdir(tmp_path)
        running = getattr(mcp_discovery, "_RUNNING_CHECKS", None)
        assert running is not None, "nothing ends a check's server when the gateway exits"
        reading = threading.Event()  # set on the check's own loop, in its thread
        seen: list[int] = []

        async def _never_ends(stream) -> str:
            seen.extend(running)
            reading.set()
            await asyncio.Event().wait()
            return ""

        monkeypatch.setattr(mcp_discovery, "_stderr_text", _never_ends)
        refuses = tmp_path / "refuses.py"
        refuses.write_text(
            "import time\n"
            """print('{"jsonrpc": "2.0", "id": 1, "error": {"message": "no"}}', flush=True)\n"""
            "time.sleep(300)\n",
            encoding="utf-8",
        )
        server = McpServerInfo(name="refuses", command=sys.executable, args=[str(refuses)])
        check = asyncio.create_task(probe_server(server))
        await async_wait_until(reading.is_set, describe=lambda: "the server never refused")
        check.cancel()
        with pytest.raises(asyncio.CancelledError):
            await check

        assert len(seen) == 1
        # The cancel reaches the caller first and the check's own thread right after.
        await async_wait_until(lambda: not running, describe=lambda: f"still listed: {running}")
        await async_wait_until(
            lambda: not platform_compat.pid_exists(seen[0]),
            describe=lambda: "the server still runs",
        )

    def test_both_ends_of_the_gateway_run_the_stop(self) -> None:
        """Registered at import: the exit and the in-place restart, and a second signal."""
        code = (
            "import kiro_crew.mcp_discovery_probe, kiro_crew.pre_exec_stops as s\n"
            "print(*('MCP server checks' in d for d in (s._stops, s._force_exit_stops)))\n"
        )
        run = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
        assert run.stdout.split() == ["True", "True"], run.stderr

    @pytest.mark.asyncio
    async def test_real_grandchild_is_reaped(self, monkeypatch, tmp_path) -> None:
        """End-to-end: a probed 'server' that forks a grandchild and never
        answers must leave NO survivors after the probe returns."""
        from kiro_crew import platform_compat

        if not platform_compat.IS_POSIX:
            pytest.skip("process groups are POSIX-only")

        grandchild_pid_file = tmp_path / "grandchild.pid"
        # Fake launcher: forks a long-lived grandchild (same process group),
        # writes its pid, then sleeps without ever answering the handshake —
        # modeling a launcher shim wedged mid-cold-start.
        script = tmp_path / "fake_launcher.sh"
        script.write_text(
            "#!/bin/sh\n"
            "sleep 300 &\n"
            f"echo $! > {shlex.quote(str(grandchild_pid_file))}\n"
            "sleep 300\n",
            encoding="utf-8",
        )
        script.chmod(0o755)

        # A local probe waits four times this (1 s) for the handshake that never comes.
        monkeypatch.setattr("kiro_crew.mcp_discovery._get_probe_timeout", lambda: 0.25)
        # The child deliberately never exits, so `probe_server`'s teardown pays its
        # graceful-exit budget AND its post-SIGKILL budget in full (2 x 5s) before
        # reaching the process-group reap this test is about. Shrink both: the reap
        # is what is asserted, and waiting out the real budget made this the single
        # slowest test in the suite at 12s.
        monkeypatch.setattr("kiro_crew.mcp_discovery._PROBE_TEARDOWN_WAIT_SECS", 0.5)
        server = McpServerInfo(name="fake", command=str(script))
        result = await probe_server(server)
        assert result.status == "error"  # timed out, as designed

        gc_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())
        try:
            # Windows-safe liveness probe (a raw os.kill(pid, 0) TERMINATES the
            # target on Windows — the platform_compat rule); this test is
            # POSIX-gated, but route through the shim to stay consistent.
            await async_wait_until(
                lambda: platform_compat.pid_liveness(gc_pid) == platform_compat.PID_DEAD
            )
        except AssertionError:
            platform_compat.kill_pid(gc_pid, platform_compat.SIGKILL)  # cleanup
            pytest.fail("grandchild survived probe teardown — process-group reap regressed")


class TestWindowsTeardownOffLoop:
    """The Windows probe teardown must not run ``taskkill`` on the event loop.

    ``platform_compat.kill_process_tree`` shells out to ``taskkill /T /F`` via a
    blocking ``subprocess.run`` on Windows. Awaited inline that stalls the loop
    once per failed probe, and ``probe_all`` fans out across every configured
    server -- so several unreachable servers serialize that many process spawns
    onto the loop and the dashboard health check starts dropping.

    Asserted against the SHIPPED SOURCE rather than by simulating a Windows run:
    the branch is unreachable on this platform (``IS_WINDOWS`` is False), so a
    behavioural test here would pass no matter what the code did.
    """

    def test_kill_process_tree_is_offloaded(self) -> None:
        import inspect

        from kiro_crew import mcp_discovery, mcp_discovery_probe

        src = inspect.getsource(mcp_discovery.probe_server) + inspect.getsource(
            mcp_discovery_probe._reap_windows_tree
        )
        assert "kill_process_tree" in src, "teardown moved -- retarget this guard"
        # Every kill_process_tree call in the probe path must be wrapped.
        for line in src.splitlines():
            if "kill_process_tree" in line and not line.strip().startswith("#"):
                assert (
                    "to_thread" in line or "platform_compat.kill_process_tree," in line
                ), f"kill_process_tree called on the loop: {line.strip()}"
        assert "asyncio.to_thread(" in src


class TestWindowsProbeReapLogging:
    """The Windows probe tree reap must distinguish an expected already-exited
    process from a genuine cleanup failure.

    ``kill_process_tree`` maps ``taskkill`` rc=128 to ``ProcessLookupError``
    (the Windows analog of a POSIX process-not-found result) and other failures
    to ``OSError``. The reap handler must log the expected case WITHOUT a
    traceback -- otherwise a routine cleanup race looks identical to a real reap
    failure in the log -- while keeping the traceback for genuine failures,
    mirroring the POSIX branch just above it. Driven on this POSIX host by
    flipping ``IS_WINDOWS``/``IS_POSIX`` and faking the reap; no ``taskkill`` is
    launched and no real process is signaled.
    """

    def _make_mock_proc(self, pid: int = 4242) -> AsyncMock:
        proc = AsyncMock()
        proc.pid = pid
        proc.returncode = None
        proc.stdin = MagicMock()
        proc.stdin.close = MagicMock()
        proc.kill = MagicMock()
        proc.wait = AsyncMock(return_value=0)
        proc.stdout = AsyncMock()
        proc.stdout.readline = AsyncMock(return_value=b"")
        return proc

    async def _run_probe_windows_reap(self, monkeypatch, reap_exc: BaseException | None):
        """Drive probe_server down the Windows reap arm with a faked reap."""
        from kiro_crew import mcp_discovery

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(platform_compat, "IS_POSIX", False)
        monkeypatch.setattr(mcp_discovery.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(mcp_discovery.platform_compat, "IS_POSIX", False)

        def _reap(_pid: int, _sig: int) -> None:
            if reap_exc is not None:
                raise reap_exc

        def _reap_pinned(pid: int, sig: int, *, expected_start_time: str | None = None) -> None:
            assert (pid, expected_start_time) == (4242, "100"), "killed by bare pid"
            _reap(pid, sig)

        monkeypatch.setattr(mcp_discovery.platform_compat, "kill_process_tree", _reap_pinned)
        monkeypatch.setattr(
            mcp_discovery.platform_compat, "get_process_start_id", lambda _pid: "100"
        )
        monkeypatch.setattr(
            mcp_discovery.platform_compat,
            "kill_process_tree_pinned",
            lambda *_a, **_k: pytest.fail("a probe reap took a session cleanup slot"),
        )

        proc = self._make_mock_proc(pid=4242)
        server = McpServerInfo(name="win-reap", command="echo")
        with (
            patch(
                "kiro_crew.mcp_discovery.asyncio.create_subprocess_exec",
                return_value=proc,
            ),
            patch("kiro_crew.mcp_discovery.shutil.which", return_value="C:\\echo.exe"),
        ):
            return await probe_server(server)

    @pytest.mark.asyncio
    async def test_expected_already_exited_logs_without_traceback(
        self, monkeypatch, caplog
    ) -> None:
        """rc=128 -> ProcessLookupError: no traceback, no 'reap failed' line."""
        caplog.set_level(logging.DEBUG, logger="kiro_crew.mcp_discovery")
        result = await self._run_probe_windows_reap(
            monkeypatch, ProcessLookupError("[taskkill rc=128] not found")
        )
        # Teardown must not clobber the probe result.
        assert result.name == "win-reap"
        reap_records = [
            r
            for r in caplog.records
            if r.name == "kiro_crew.mcp_discovery" and "Probe tree" in r.message
        ]
        assert reap_records, "expected a DEBUG line for the already-gone tree"
        for r in reap_records:
            # The expected already-exited case carries NO traceback and does
            # not use the alarming 'reap failed' wording.
            assert r.exc_info is None, "already-exited reap must not log a traceback"
            assert "reap failed" not in r.message

    @pytest.mark.asyncio
    async def test_genuine_failure_retains_traceback(self, monkeypatch, caplog) -> None:
        """A non-ProcessLookupError OSError keeps its traceback diagnostic."""
        caplog.set_level(logging.DEBUG, logger="kiro_crew.mcp_discovery")
        result = await self._run_probe_windows_reap(
            monkeypatch, OSError("[taskkill rc=1] access denied")
        )
        assert result.name == "win-reap"
        failed = [
            r
            for r in caplog.records
            if r.name == "kiro_crew.mcp_discovery" and "Probe tree reap failed" in r.message
        ]
        assert failed, "a genuine reap failure must still be logged"
        assert any(
            r.exc_info is not None for r in failed
        ), "genuine reap failure must retain a traceback"

    @pytest.mark.asyncio
    async def test_a_mock_pid_is_not_read_for_a_start_time(self, monkeypatch) -> None:
        from kiro_crew import mcp_discovery

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(platform_compat, "IS_POSIX", False)
        monkeypatch.setattr(mcp_discovery.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(mcp_discovery.platform_compat, "IS_POSIX", False)
        monkeypatch.setattr(
            mcp_discovery.platform_compat,
            "get_process_start_id",
            lambda *_a: pytest.fail("a mock pid was read for a start time"),
        )
        monkeypatch.setattr(
            mcp_discovery.platform_compat,
            "kill_process_tree",
            lambda *_a: pytest.fail("a mock pid was killed by bare pid"),
        )
        proc = self._make_mock_proc()
        proc.pid = MagicMock()
        server = McpServerInfo(name="win-mock-pid", command="echo")
        with (
            patch(
                "kiro_crew.mcp_discovery.asyncio.create_subprocess_exec", return_value=proc
            ) as spawn,
            patch("kiro_crew.mcp_discovery.shutil.which", return_value="C:\\echo.exe"),
        ):
            result = await probe_server(server)

        spawn.assert_awaited()
        assert result.status == "error"
        assert "a mock pid" not in (result.error or "")


class TestWindowsProbeReapOrder:
    """A probe that will not stop on stdin close has its tree walked while the root lives.

    ``proc.kill()`` ends only the root on Windows, and ``taskkill /T`` walks down from
    a live root, so a reap that runs after the kill finds nothing and the server the
    launcher started keeps running. Driven on this POSIX host by flipping
    ``IS_WINDOWS``/``IS_POSIX`` and recording the calls; no process is signaled.
    """

    async def _run(
        self, monkeypatch, *, stops_on_stdin_close: bool, walk_fails: bool = False
    ) -> list[str]:
        from kiro_crew import mcp_discovery

        for mod in (platform_compat, mcp_discovery.platform_compat):
            monkeypatch.setattr(mod, "IS_WINDOWS", True)
            monkeypatch.setattr(mod, "IS_POSIX", False)
        calls: list[str] = []
        proc = TestWindowsProbeReapLogging()._make_mock_proc(pid=4242)

        def _reap(pid: int, _sig: int, *, expected_start_time: str | None = None) -> None:
            calls.append(f"tree:{pid}" if proc.returncode is None else "tree:root-gone")
            if walk_fails:
                raise OSError("[taskkill rc=1] access denied")

        def _kill() -> None:
            calls.append("kill")
            proc.returncode = 1

        async def _wait() -> int:
            if proc.stdin.close.called and not stops_on_stdin_close and "kill" not in calls:
                raise asyncio.TimeoutError
            return 0

        proc.kill = MagicMock(side_effect=_kill)
        proc.wait = AsyncMock(side_effect=_wait)
        monkeypatch.setattr(mcp_discovery.platform_compat, "kill_process_tree", _reap)
        monkeypatch.setattr(
            mcp_discovery.platform_compat, "get_process_start_id", lambda _pid: "100"
        )
        server = McpServerInfo(name="win-order", command="echo")
        with (
            patch("kiro_crew.mcp_discovery.asyncio.create_subprocess_exec", return_value=proc),
            patch("kiro_crew.mcp_discovery.shutil.which", return_value="C:\\echo.exe"),
        ):
            await probe_server(server)
        return calls

    @pytest.mark.asyncio
    async def test_a_probe_that_ignores_stdin_close_is_reaped_before_the_kill(
        self, monkeypatch
    ) -> None:
        # One taskkill, against the live root, then the root kill; no second reap.
        assert await self._run(monkeypatch, stops_on_stdin_close=False) == ["tree:4242", "kill"]

    @pytest.mark.asyncio
    async def test_a_probe_that_stops_on_stdin_close_is_still_reaped_once(
        self, monkeypatch
    ) -> None:
        assert await self._run(monkeypatch, stops_on_stdin_close=True) == ["tree:4242"]

    @pytest.mark.asyncio
    async def test_a_failed_walk_before_the_kill_is_not_repeated_after_it(
        self, monkeypatch
    ) -> None:
        # A second walk would start from a dead root and could reach nothing.
        calls = await self._run(monkeypatch, stops_on_stdin_close=False, walk_fails=True)
        assert calls == ["tree:4242", "kill"]


_WIN_SERVER_SRC = """\
import os, pathlib, sys, time
here = pathlib.Path(__file__).resolve().parent
pidfile, stop = here / "server.pid", here / "server.stop"
# Written whole, then renamed, so a reader never sees a partial pid.
partial = pidfile.with_suffix(".tmp")
partial.write_text(str(os.getpid()), encoding="utf-8")
os.replace(partial, pidfile)
# Never reads stdin, so closing it does not end this process. The lifetime cap
# sits under the 180 s pytest timeout, so a worker the timeout kills before the
# finalizer runs leaves nothing behind for long.
deadline = time.monotonic() + float(sys.argv[1])
while not stop.exists():
    if time.monotonic() >= deadline:
        # Ended by its own cap, not by the reap: the test reads this as a failure.
        pidfile.with_suffix(".expired").write_text("", encoding="utf-8")
        break
    time.sleep(0.1)
"""


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="Windows process tree")
class TestWindowsProbeReapsTheLaunchedServer:
    """A real ``.cmd`` launcher (``cmd.exe`` root, as ``npx.cmd`` is) starts a server
    that ignores stdin close; once the probe returns, that server is gone."""

    # Half the 180 s pytest timeout. A server this cap ends writes an ``.expired``
    # marker, so the gone-check cannot pass on the cap instead of the reap.
    _SERVER_LIFETIME_SECS = 90

    @pytest.mark.asyncio
    async def test_the_server_a_cmd_launcher_started_ends_with_the_probe(
        self, monkeypatch, tmp_path, request
    ) -> None:
        server_py = tmp_path / "server.py"
        server_py.write_text(_WIN_SERVER_SRC, encoding="utf-8")
        pidfile = tmp_path / "server.pid"
        stop = tmp_path / "server.stop"

        def _cleanup() -> None:
            # The stop file ends whatever the probe left running; no pid is signalled.
            stop.write_text("", encoding="utf-8")

        request.addfinalizer(_cleanup)
        # The base interpreter, so the pid the server records is the process the
        # launcher started, not a venv redirector's extra child.
        python = getattr(sys, "_base_executable", sys.executable)
        # cmd.exe decodes a batch file in the console code page, so the file holds
        # only ASCII. No temp path crosses the launch line either: the launcher
        # finds server.py from its own directory (``%~dp0``, inside quotes) and the
        # server finds its pid and stop files beside itself, so a temp path holding
        # non-ASCII text or a batch metacharacter such as ``&`` reaches the server
        # intact. The interpreter is the one argument a path rides in, as an
        # ``npx.cmd`` server's own arguments do in the probe's spawn.
        launcher = tmp_path / "launch.cmd"
        launcher.write_text('@"%~1" "%~dp0server.py" %2\r\n', encoding="ascii")
        launch_args = [python, str(self._SERVER_LIFETIME_SECS)]
        monkeypatch.setattr("kiro_crew.mcp_discovery._get_probe_timeout", lambda: 0.25)
        monkeypatch.setattr("kiro_crew.mcp_discovery._PROBE_TEARDOWN_WAIT_SECS", 0.5)

        def _server_pid() -> int | None:
            with contextlib.suppress(OSError, ValueError):
                return int(pidfile.read_text(encoding="utf-8").strip())
            return None

        # Readiness barrier: the reap waits for the server to record its pid, so a
        # slow worker cannot reach teardown before the launcher has started it.
        real_reap = platform_compat.kill_process_tree
        ready: list[bool] = []

        # Readiness and the gone-check share one default budget, so the two waits
        # together end with a readable failure and time left for the finalizer.
        deadline = time.monotonic() + default_timeout()

        def _left() -> float:
            return max(deadline - time.monotonic(), 0.0)

        def _reap_once_ready(pid: int, sig: int) -> None:
            try:
                wait_until(_server_pid, timeout=_left())  # flake-ok: one default_timeout() deadline
                ready.append(True)
            except AssertionError:
                ready.append(False)
            real_reap(pid, sig)

        monkeypatch.setattr(platform_compat, "kill_process_tree", _reap_once_ready)

        result = await probe_server(
            McpServerInfo(name="win-cmd", command=str(launcher), args=launch_args)
        )

        assert result.status == "error"  # timed out, as designed
        assert ready == [True], "the launcher never started the server before the reap"
        server_pid = _server_pid()
        assert server_pid is not None
        await async_wait_until(
            lambda: not platform_compat.pid_exists(server_pid),
            timeout=_left(),  # flake-ok: the rest of the readiness wait's default_timeout() deadline
            describe=lambda: f"server pid {server_pid} outlived its launcher's probe",
        )
        assert not pidfile.with_suffix(".expired").exists(), "the server outlived the reap"
