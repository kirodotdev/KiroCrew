"""Each remote runtime's git proxy reports its port to its own tool server only.

Two runtimes can share one guest (a remote session and its subagent). A port
file shared by every proxy would hand the earlier runtime's git traffic to the
later proxy, under the other session's key, and that proxy's exit would delete
the file the earlier runtime still reads.
"""

from __future__ import annotations

import asyncio
import socket
import sys
from pathlib import Path

import pytest
from test_remote_session_launch import _launch, sync

from kiro_crew.remote_session import workspace_tools
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX guest shell")
@sync
async def test_two_launches_in_one_guest_keep_separate_git_proxy_port_files(tmp_path):
    from test_remote_git_proxy import HttpBackendUpstream

    worker_dir = tmp_path / "guest" / ".kirocrew-worker"
    parent, child = _launch(tmp_path, "sess-share"), _launch(tmp_path, "sess-share")
    assert parent.git_proxy_port_file != child.git_proxy_port_file
    await parent.install()
    upstream = HttpBackendUpstream(tmp_path, status=404)

    async def credential(host):
        return "Basic eC1hY2Nlc3MtdG9rZW46dA=="

    async def started(launch) -> Path:
        await launch.start_git_proxy(
            f"dashboard:{id(launch)}",
            credential_source=credential,
            agent="researcher",
            egress_permitted=lambda key, host, agent: True,
            http_session=upstream,
        )
        port_file = worker_dir / launch.git_proxy_port_file
        await async_wait_until(
            port_file.exists, off_loop=True, describe=lambda: "guest proxy port is unpublished"
        )
        return port_file

    try:
        parent_file = await started(parent)
        child_file = await started(child)
        assert parent_file.read_text(encoding="utf-8") != child_file.read_text(encoding="utf-8")
        await child.stop_git_proxy()
        await async_wait_until(
            lambda: not child_file.exists(),
            off_loop=True,
            describe=lambda: "child proxy still owns its port file",
        )
        # The child's exit leaves the parent's proxy reachable to the parent.
        assert parent_file.exists()
        assert workspace_tools.git_proxy_env(str(parent_file), parent.git_proxy_secret)
    finally:
        await child.stop_git_proxy()
        await parent.stop_git_proxy()


def test_the_tool_server_routes_git_through_its_own_port_file(tmp_path, monkeypatch):
    calls = []

    class Popen:
        def __init__(self, argv, **kwargs):
            import io

            calls.append((argv, kwargs))
            assert kwargs["cwd"] == str(tmp_path.resolve())
            self.returncode, self.pid = None, UNALLOCATABLE_PID
            self.stdout = io.BytesIO(b"guest output")

        def wait(self, timeout=None):
            self.returncode = 0
            return 0

        def communicate(self, timeout=None):
            self.returncode = 0
            return b"guest output", None

    monkeypatch.setattr(workspace_tools.subprocess, "Popen", Popen)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        mine, other = tmp_path / "mine.port", tmp_path / "other.port"
        mine.write_text(f"{port}\n", encoding="utf-8")
        (tmp_path / "mine.port.lend").write_text(f"{port} github.com\n", encoding="utf-8")
        ws = workspace_tools.Workspace(str(tmp_path), str(mine), git_proxy_secret="a" * 64)
        assert "guest output" in ws.run_command("env")
        ws = workspace_tools.Workspace(str(tmp_path), str(other))
        assert "guest output" in ws.run_command("env")
    # The command may be wrapped in coreutils `timeout`; the shell call is its tail.
    assert calls[0][0][-3:] == calls[1][0][-3:] == ["/bin/sh", "-c", "env"]

    # The suite's own GIT_CONFIG_* floor comes first, so find the proxy's entry by value.
    def proxied(env):
        return [
            k
            for k, v in env.items()
            if k.startswith("GIT_CONFIG_KEY_") and f"127.0.0.1:{port}" in v
        ]

    assert proxied(calls[0][1]["env"])
    assert not proxied(calls[1][1]["env"])


def test_tool_server_argv_names_the_launch_port_file(tmp_path, monkeypatch):
    launch = _launch(tmp_path, "sess-argv")
    seen: list[list[str]] = []

    class Relay:
        def __init__(self, _launch, argv, *_args, **_kwargs):
            seen.append(list(argv))

        async def start(self):
            return 1

    from kiro_crew.remote_session import relay

    monkeypatch.setattr(relay, "WorkspaceRelay", Relay)

    async def nothing():
        return None

    monkeypatch.setattr(launch, "install", nothing)
    monkeypatch.setattr(launch, "reap_stale_workers", nothing)
    # The guest's working directory is a POSIX path, whatever the host is.
    asyncio.run(launch.workspace_server("/workspace/project"))
    argv = seen[0]
    assert argv[argv.index("--git-proxy-port-file") + 1] == launch.git_proxy_port_file


def test_no_shared_default_port_file_exists_on_either_side():
    """A proxy started without its own port file refuses to start, and a tool
    server given none routes no git: neither falls back to one shared path."""
    from kiro_crew.remote_session import git_proxy

    with pytest.raises(SystemExit) as refused:
        git_proxy.main([])
    assert refused.value.code == 2  # argparse: --port-file is required
    assert not hasattr(git_proxy, "PORT_FILE")
    assert not hasattr(workspace_tools, "GIT_PROXY_PORT_FILE")
    assert workspace_tools.git_proxy_env("", "a" * 64) == {}


def test_clear_port_and_lend_close_file_before_unlink(tmp_path, monkeypatch):
    """Windows rejects os.unlink while the handle from open() is still open."""
    import builtins
    import os

    from kiro_crew.remote_session import git_proxy

    port_file = tmp_path / "git-proxy.port"
    lend_path = Path(git_proxy.lend_file(str(port_file)))
    git_proxy._write_port(54321, str(port_file))
    git_proxy._write_lend(54321, ["github.com"], str(lend_path))

    open_paths: set[str] = set()
    real_open = builtins.open
    real_unlink = os.unlink

    class TrackingHandle:
        def __init__(self, handle, key: str):
            self._handle = handle
            self._key = key

        def read(self, *args, **kwargs):
            return self._handle.read(*args, **kwargs)

        def __enter__(self):
            open_paths.add(self._key)
            self._handle.__enter__()
            return self

        def __exit__(self, *args):
            try:
                return self._handle.__exit__(*args)
            finally:
                open_paths.discard(self._key)

    def tracking_open(file, *args, **kwargs):
        handle = real_open(file, *args, **kwargs)
        key = os.fspath(file)
        if key in (str(port_file), str(lend_path)):
            return TrackingHandle(handle, key)
        return handle

    def windows_like_unlink(path, *args, **kwargs):
        if os.fspath(path) in open_paths:
            raise PermissionError(13, "file still open")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", tracking_open)
    monkeypatch.setattr(git_proxy.os, "unlink", windows_like_unlink)

    git_proxy._clear_port(54321, str(port_file))
    git_proxy._clear_lend(54321, str(lend_path))
    assert not port_file.exists()
    assert not lend_path.exists()

    # A file naming another proxy's port is left untouched.
    git_proxy._write_port(99999, str(port_file))
    git_proxy._write_lend(99999, ["github.com"], str(lend_path))
    git_proxy._clear_port(54321, str(port_file))
    git_proxy._clear_lend(54321, str(lend_path))
    assert port_file.exists()
    assert lend_path.exists()
