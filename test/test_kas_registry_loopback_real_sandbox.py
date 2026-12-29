"""The loopback site's server reads what its engine's own sandbox lets it, no more.

Linux needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides and the shard runners do not, so there these tests skip with that reason. A Mac
runs them under Seatbelt. Windows has no sandbox of Crew's, so there the server starts as
its engine does.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import chat_sandbox_floor
from kiro_crew import kas_registry_loopback as reg
from kiro_crew import platform_compat, sandbox
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import registry_loopback_site as site
from kiro_crew.sandbox_rewrap import SandboxCommand
from kiro_crew.testing.wait import async_wait_until, default_timeout

pytestmark = pytest.mark.xdist_group(name="kas_registry_loopback_live")


def _require_backend() -> None:
    if sys.platform == "darwin":
        probe = subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
            capture_output=True,
            timeout=default_timeout(),
        )
        if probe.returncode != 0:
            pytest.skip("already inside a sandbox: sandbox_apply is refused")
    elif not sandbox.userns_available():
        pytest.skip(
            "this host cannot build the namespace sandbox (no unprivileged user and mount "
            "namespaces)"
        )


_READER = textwrap.dedent("""
    import json, os, sys
    for line in sys.stdin:
        try:
            with open(json.loads(line)["path"]) as fh:
                said = fh.read()
        except OSError as exc:
            said = type(exc).__name__
        print(json.dumps({"method": "said", "params": {
            "said": said, "pid": os.getpid(), "imports": os.environ.get("PYTHONPATH")}}))
        sys.stdout.flush()
    """)


async def _read(bridge: site._Bridge, folder: Path) -> dict:
    await bridge.send({"path": str(folder / "notes.txt")})
    await async_wait_until(lambda: bool(bridge.backlog), describe=lambda: "no answer")
    return bridge.backlog.pop()["params"]


async def _close(bridge: site._Bridge, server_pid: int) -> None:
    await asyncio.wait_for(bridge.close(), default_timeout())
    await async_wait_until(
        lambda: not server_pid
        or not platform_compat.pid_exists(server_pid)
        or platform_compat.pid_is_zombie(server_pid) is True,
        describe=lambda: "the server outlived its session",
    )


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no sandbox of Crew's")
@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["standard", "strict"])
async def test_the_server_reads_its_own_chats_files_and_no_other_chats(
    tier: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """``strict`` is a chat an app opened at that tier on a gateway set to ``standard``."""
    _require_backend()
    root = tmp_path.resolve()
    home, crew, mine, other = (root / n for n in ("home", "crew", "mine", "other"))
    kube = home / ".kube"  # readable at ``standard``, hidden at ``strict``
    for folder in (home, crew, mine, other, kube):
        folder.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    texts = {mine: "own", other: "another chat's", home: "the owner's", kube: "kube"}
    for folder, text in texts.items():
        (folder / "notes.txt").write_text(text, encoding="utf-8")
    sandbox.reset_backend()
    cfg = KiroCrewConfig()
    cfg.agent.sandbox = "standard"
    if tier == "strict":
        chat_sandbox_floor.note_floor("dashboard:chat", tier)
    mode = cfg.create_provider_factory()(session_key="dashboard:chat").sandbox_mode

    # The engine's own wrap, as the spawn records it.
    wrap = functools.partial(
        sandbox.wrap_argv_async, strip_python_env=True, extra_hidden_dirs=(str(other),)
    )
    applied: list[str] = []
    argv, launcher = await wrap(
        [sys.executable, "-c", _READER], mode=mode, applied_tier_out=applied
    )
    asked = "".join(json.dumps({"path": str(f / "notes.txt")}) + "\n" for f in texts)
    said = await asyncio.to_thread(
        subprocess.run, argv, input=asked, capture_output=True, text=True, timeout=default_timeout()
    )
    engine_reads = [json.loads(line)["params"]["said"] for line in said.stdout.splitlines()]
    assert applied == [tier] and len(engine_reads) == len(texts), said.stderr
    engine = SimpleNamespace(
        _sandbox_wrapped_by_crew=True, _spawn_sandbox_tier="", _applied_sandbox_tier=applied[-1]
    )
    command = SandboxCommand.of(engine, wrap, False)
    # Long before a later session's server starts: the hourly sweep, and a settings save
    # that puts a new file where a masked one was.
    assert launcher is not None
    os.unlink(launcher)
    (crew / "new.env").write_text("SAVED=1", encoding="utf-8")
    replace_with_retry(crew / "new.env", crew / ".env")
    env = (("PYTHONPATH", str(mine)),)
    launch = reg.Launch(sys.executable, ("-c", _READER), env, str(mine), "tok", command)
    bridge = site._Bridge("kirocrew-core", os.getpid(), launch)

    pid = 0
    try:
        await bridge.start()
        own = await _read(bridge, mine)
        pid = own["pid"]
        assert (own["said"], own["imports"]) == ("own", str(mine))
        assert (await _read(bridge, home))["said"] == "the owner's"
        assert (await _read(bridge, other))["said"] in ("FileNotFoundError", "PermissionError")
        assert ((await _read(bridge, kube))["said"] == "kube") is (tier == "standard")
        # The same answers as the chat's own engine gets, so never more than it reads.
        assert [(await _read(bridge, folder))["said"] for folder in texts] == engine_reads
        assert bridge.sandbox_file is not None and os.path.exists(bridge.sandbox_file)
    finally:
        await _close(bridge, pid)
        sandbox.reset_backend()
    assert not os.path.exists(bridge.sandbox_file)


@pytest.mark.skipif(sys.platform != "win32", reason="the host with no sandbox of Crew's")
@pytest.mark.asyncio
async def test_on_windows_the_server_starts_as_its_engine_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    (tmp_path / "notes.txt").write_text("own", encoding="utf-8")
    argv, file = await sandbox.wrap_argv_async(["engine.exe"], mode="standard", is_kiro_cli=True)
    engine = SimpleNamespace(_sandbox_wrapped_by_crew=sandbox.wrapped_by_crew_sandbox(argv))
    command = SandboxCommand.of(engine, sandbox.wrap_argv_async, False)
    assert file is None and command == SandboxCommand()
    launch = reg.Launch(sys.executable, ("-c", _READER), (), str(tmp_path), "tok", command)
    bridge = site._Bridge("kirocrew-core", os.getpid(), launch)
    pid = 0
    try:
        await bridge.start()
        own = await _read(bridge, tmp_path)
        pid = own["pid"]
        assert own["said"] == "own" and bridge.sandbox_file is None
    finally:
        await _close(bridge, pid)
