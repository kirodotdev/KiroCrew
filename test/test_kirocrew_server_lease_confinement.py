"""A lease's processes on their person's own computer: in its sandbox, and still theirs."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from kiro_crew import platform_compat, sandbox
from kiro_crew.config.paths import config_dir
from kiro_crew.kirocrew_server.sandboxes import lease_confinement
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import run_lease_command
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="there is no OS sandbox there")
sandboxed = pytest.mark.skipif(
    sandbox.detect_backend() == "none", reason="no OS sandbox on this host"
)


@pytest.fixture
def shell(tmp_path: Path) -> LeaseShell:
    folder = tmp_path / "l-abc" / "work"
    folder.mkdir(parents=True)
    return LeaseShell("l-abc", folder, confine=True)


@pytest.mark.asyncio
@sandboxed
@pytest.mark.parametrize("harness", ["", "claude", "codex"])
async def test_an_agent_on_the_desktop_starts_in_the_sandbox(
    shell: LeaseShell, harness: str
) -> None:
    ceiling = config_dir() / "computer_use.json"
    ceiling.parent.mkdir(parents=True, exist_ok=True)
    ceiling.write_text("{}", encoding="utf-8")
    script = f"echo mine > here; cat here; echo open > '{ceiling}'"
    proc = await shell.start(["/bin/sh", "-c", script], harness=harness)
    out, _err = await asyncio.wait_for(proc.communicate(), 60)
    assert out == b"mine\n"
    assert ceiling.read_text(encoding="utf-8") == "{}"


@pytest.mark.asyncio
@sandboxed
async def test_the_chats_own_variables_reach_it_and_the_computers_do_not(
    shell: LeaseShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AWS_SESSION_TOKEN", "the-computers")
    own = {"AWS_SECRET_ACCESS_KEY": 'a "quoted" $value\nof two lines', "PLAIN": "p"}
    script = "import json, os; print(json.dumps(dict(os.environ)))"
    proc = await shell.start([sys.executable, "-I", "-c", script], own)
    out, err = await asyncio.wait_for(proc.communicate(), 60)
    seen = json.loads(out)
    assert {name: seen.get(name) for name in own} == own, err
    assert "AWS_SESSION_TOKEN" not in seen
    assert not [name for name in seen if name.startswith("KIROCREW_LEASE_VAR_")]


@pytest.mark.asyncio
@sandboxed
async def test_stopping_an_agent_ends_the_program_and_not_only_its_launcher(
    shell: LeaseShell,
) -> None:
    proc = await shell.start(["/bin/sh", "-c", "trap '' TERM; echo up; while :; do sleep 1; done"])
    assert proc.stdout is not None
    assert await asyncio.wait_for(proc.stdout.readline(), 60) == b"up\n"
    await shell.stop(proc, grace=0)
    # The end of its output: nothing that held it runs any more.
    assert await asyncio.wait_for(proc.stdout.read(), 30) == b""
    assert not platform_compat.pid_exists(proc.pid)


@pytest.mark.asyncio
async def test_nothing_runs_when_the_sandbox_cannot_be_used(
    shell: LeaseShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise RuntimeError("no sandbox backend")

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", refuse)
    with pytest.raises(SandboxError, match="no sandbox backend"):
        await shell.start(["/bin/sh", "-c", "touch ran"])
    with pytest.raises(SandboxError, match="no sandbox backend"):
        await run_lease_command(
            "touch ran", shell.folder, timeout=FALLBACK_TIMEOUT_SECS, lease_id="l-abc", confine=True
        )
    assert not (shell.folder / "ran").exists()


@pytest.mark.asyncio
async def test_a_missing_agent_is_said_to_be_missing(shell: LeaseShell) -> None:
    with pytest.raises(FileNotFoundError):
        await shell.start(["no-such-agent-program"])


@pytest.mark.asyncio
async def test_the_sandboxs_own_file_goes_with_the_process(tmp_path: Path) -> None:
    left = tmp_path / "launcher"
    left.write_text("", encoding="utf-8")
    box = lease_confinement.Confined([], {}, str(left))
    proc = await asyncio.create_subprocess_exec("/bin/sh", "-c", "exit 0")
    box.done_after(proc)
    await proc.wait()
    await async_wait_until(lambda: not left.exists())
