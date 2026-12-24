"""The gateway's own Node repair runs no mise from the home; nvm still repairs Node.

The gateway runs ``ensure-node.sh`` outside the sandbox at start (and in the update
child it starts). mise's default install is ``~/.local/bin/mise``, a file an agent
writes, so the gateway's run sets ``KIROCREW_NODE_REPAIR_NO_MISE`` and the script
skips every mise step. A run from a terminal keeps them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_crew import cli, platform_compat
from kiro_crew.env_mise import NODE_REPAIR_NO_MISE_ENV
from kiro_crew.testing.wait import default_timeout

SCRIPT = Path(__file__).resolve().parent.parent / "ensure-node.sh"

pytestmark = pytest.mark.skipif(
    platform_compat.IS_WINDOWS or shutil.which("bash") is None,
    reason="ensure-node.sh is a POSIX bash script",
)


def _stub(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _run_script(
    tmp_path: Path,
    extra_env: dict[str, str],
    *,
    node: str = "v24.18.0",
    script: Path = SCRIPT,
) -> tuple[str, str]:
    """Run the real script in a throwaway home; return (mise log, nvm log)."""
    home = tmp_path / "home"
    mise_log = tmp_path / "mise.log"
    nvm_log = tmp_path / "nvm.log"
    _stub(home / ".local" / "bin" / "mise", f'echo "$*" >> "{mise_log}"\n')
    nvm_sh = home / ".nvm" / "nvm.sh"
    nvm_sh.parent.mkdir(parents=True)
    # A stand-in nvm: sourcing it logs, and ``nvm install`` logs too.
    nvm_sh.write_text(
        f'echo sourced >> "{nvm_log}"\n' f'nvm() {{ echo "nvm $*" >> "{nvm_log}"; }}\n',
        encoding="utf-8",
    )
    # The node on PATH: a supported one stops the script after its source steps.
    _stub(tmp_path / "bin" / "node", f'echo "{node}"\n')
    env = {
        "HOME": str(home),
        # Not the host's: the stand-in nvm under the throwaway home.
        "NVM_DIR": str(home / ".nvm"),
        "PATH": os.pathsep.join([str(tmp_path / "bin"), "/usr/bin", "/bin"]),
        "KIROCREW_HOME": str(tmp_path / "data"),
        **extra_env,
    }
    subprocess.run(
        ["bash", str(script)],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        timeout=default_timeout(),
        check=False,
    )
    read = lambda p: p.read_text(encoding="utf-8") if p.exists() else ""  # noqa: E731
    return read(mise_log), read(nvm_log)


def test_the_gateway_repair_runs_no_home_mise_and_still_sources_nvm(tmp_path):
    mise_calls, nvm_calls = _run_script(tmp_path, {NODE_REPAIR_NO_MISE_ENV: "1"})
    assert mise_calls == ""
    assert "sourced" in nvm_calls


def test_a_terminal_run_still_uses_mise(tmp_path):
    mise_calls, nvm_calls = _run_script(tmp_path, {})
    assert "activate" in mise_calls
    assert "sourced" in nvm_calls


def test_the_gateway_call_sets_the_switch(monkeypatch, tmp_path):
    seen: dict = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0)

    (tmp_path / "ensure-node.sh").write_text("", encoding="utf-8")
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "run_stopping_own_tree_on_timeout", fake_run)
    assert cli._ensure_node(str(tmp_path), skip_mise=True) is True
    assert seen["env"][NODE_REPAIR_NO_MISE_ENV] == "1"
    assert cli._ensure_node(str(tmp_path)) is True
    assert seen["env"] is None


@pytest.mark.parametrize("platform", ["mac", "al2023"])
def test_the_gateway_repair_falls_back_to_an_existing_nvm(tmp_path, platform):
    """macOS and AL2023 install Node through mise; with mise off, an nvm does it."""
    uname = "Darwin" if platform == "mac" else "Linux"
    _stub(tmp_path / "bin" / "uname", f'echo "{uname}"\n')
    release = tmp_path / "system-release"
    release.write_text("Amazon Linux release 2023\n", encoding="utf-8")
    script = SCRIPT.read_text(encoding="utf-8").replace("/etc/system-release", str(release))
    copy = tmp_path / "ensure-node.sh"
    copy.write_text(script, encoding="utf-8")
    mise_calls, nvm_calls = _run_script(
        tmp_path, {NODE_REPAIR_NO_MISE_ENV: "1"}, node="v18.0.0", script=copy
    )
    assert mise_calls == ""
    assert "nvm install" in nvm_calls
