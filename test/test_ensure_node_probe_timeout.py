"""``ensure-node.sh`` must not wait forever on a ``node -v`` that never answers.

A version-manager shim that cannot resolve its tool can find its own shim again
on ``PATH`` and re-execute itself forever at full CPU. An unbounded probe then
blocks the script, and a caller's timeout that kills only the shell leaves the
probe running with parent pid 1. These tests run the real script against a fake
``node`` that never answers and starts a child of its own, and check that the
script moves on to a working node and that neither process outlives it, both
with ``timeout`` on ``PATH`` and with only ``perl`` (macOS).
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
from pathlib import Path

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

REPO_ROOT = Path(__file__).resolve().parents[1]
ENSURE_NODE = REPO_ROOT / "ensure-node.sh"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX shell script")

# The external commands the script runs on the path these tests take.
_TOOLS = ("bash", "sh", "uname", "grep", "dirname", "mkdir", "ls", "sed", "sort", "cut", "sleep")

_HANGING_NODE = """#!/bin/sh
: > "{started}"
sh -c 'trap "" TERM; sleep 600; :' "$0-child" &
wait
"""


def _live_marked_pids(marker: str) -> list[int]:
    """Pids of live (not zombie) processes whose command line holds *marker*."""
    out = subprocess.run(
        ["ps", "-A", "-o", "pid=", "-o", "stat=", "-o", "args="],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    ).stdout
    pids = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and marker in parts[2] and not parts[1].startswith("Z"):
            pids.append(int(parts[0]))
    return pids


def _tool_dir(tmp_path: Path, extra: tuple[str, ...]) -> Path:
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in _TOOLS + extra:
        real = shutil.which(name)
        if real is None:
            pytest.skip(f"{name} not available")
        (tools / name).symlink_to(real)
    return tools


@pytest.mark.parametrize("limiter", ["timeout", "perl"])
def test_a_node_that_never_answers_is_cut_off_with_its_children(
    tmp_path: Path, limiter: str
) -> None:
    home = tmp_path / "home"
    fake_bin = tmp_path / "shim-bin"
    fake_bin.mkdir(parents=True)
    started = tmp_path / "hanging-node-started"
    hanging = fake_bin / "node"
    hanging.write_text(_HANGING_NODE.format(started=started), encoding="utf-8")
    hanging.chmod(0o755)
    # A working node the script can promote instead: an nvm install.
    good_bin = home / ".nvm" / "versions" / "node" / "v24.1.0" / "bin"
    good_bin.mkdir(parents=True)
    good = good_bin / "node"
    good.write_text("#!/bin/sh\necho v24.1.0\n", encoding="utf-8")
    good.chmod(0o755)
    tools = _tool_dir(tmp_path, (limiter,))
    data_home = tmp_path / "data-home"
    marker = str(fake_bin)
    try:
        result = subprocess.run(
            [str(tools / "bash"), str(ENSURE_NODE)],
            env={
                "HOME": str(home),
                "KIROCREW_HOME": str(data_home),
                "PATH": f"{fake_bin}:{tools}",
                "ENSURE_NODE_PROBE_SECS": "1",
            },
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        # The hanging node really ran, so the absence check below means something.
        assert started.exists(), result.stderr
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stderr.count("did not answer within 1s") == 1, result.stderr
        marker_file = data_home / "node-bin-dir"
        assert marker_file.read_text(encoding="utf-8").strip() == str(good_bin)
        wait_until(
            lambda: not _live_marked_pids(marker), describe=lambda: _live_marked_pids(marker)
        )
    finally:
        for pid in _live_marked_pids(marker):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.parametrize("limiter", ["timeout", "perl"])
def test_ctrl_c_during_a_probe_stops_the_script_and_the_probe(tmp_path: Path, limiter: str) -> None:
    """The probe runs outside the terminal's process group, so the script must
    pass a Ctrl-C on to it and stop, not wait out the probe and carry on."""
    fake_bin = tmp_path / "shim-bin"
    fake_bin.mkdir()
    started = tmp_path / "hanging-node-started"
    hanging = fake_bin / "node"
    hanging.write_text(_HANGING_NODE.format(started=started), encoding="utf-8")
    hanging.chmod(0o755)
    tools = _tool_dir(tmp_path, (limiter,))
    marker = str(fake_bin)
    # Its own session stands in for the terminal's foreground process group.
    with unblocked_signals():
        proc = subprocess.Popen(
            [str(tools / "bash"), str(ENSURE_NODE)],
            env={
                "HOME": str(tmp_path / "home"),
                "KIROCREW_HOME": str(tmp_path / "data-home"),
                "PATH": f"{fake_bin}:{tools}",
                "ENSURE_NODE_PROBE_SECS": "600",
            },
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    try:
        wait_until(started.exists)
        os.killpg(proc.pid, signal.SIGINT)
        assert proc.wait(timeout=FALLBACK_TIMEOUT_SECS) == -signal.SIGINT
        wait_until(
            lambda: not _live_marked_pids(marker), describe=lambda: _live_marked_pids(marker)
        )
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
        for pid in _live_marked_pids(marker):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_a_working_node_on_path_is_used_without_a_warning(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    node = fake_bin / "node"
    node.write_text("#!/bin/sh\necho v24.1.0\n", encoding="utf-8")
    node.chmod(0o755)
    tools = _tool_dir(tmp_path, ("timeout",))
    data_home = tmp_path / "data-home"
    result = subprocess.run(
        [str(tools / "bash"), str(ENSURE_NODE)],
        env={
            "HOME": str(tmp_path / "home"),
            "KIROCREW_HOME": str(data_home),
            "PATH": f"{fake_bin}:{tools}",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "did not answer" not in result.stderr
    assert "node v24.1.0" in result.stdout
    assert (data_home / "node-bin-dir").read_text(encoding="utf-8").strip() == str(fake_bin)
