"""A timed-out node probe at gateway start ends everything it started.

``cli._node_ok`` and the doctor's node row (``node -v``), ``cli._ensure_node`` and
``env.ensure_node`` (``bash ensure-node.sh``) keep their child in the caller's process
group, so a terminal's
Ctrl-C and hang-up still reach it. A timeout must still stop the child's
descendants, not only the child. Each stand-in here forks a long-lived child (a
wrapper that does not ``exec``), and the timeout is forced only once both pids of
that child are on disk, so the outcome never depends on how fast the runner is.
A cancelled gateway start (its first Ctrl-C) stops the probe's tree the same way.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from spawn_test_helpers import LONG_CHILD_WITH_GRANDCHILD, await_gone, await_pids, kill_leftovers

from kiro_crew import cli as kc_cli
from kiro_crew import cli_doctor, cli_server
from kiro_crew import env as env_mod
from kiro_crew import platform_compat
from kiro_crew.testing.wait import default_timeout
from kiro_crew.usage_limit_dev_fakes import ENV_FAKE_USAGE_FILE

pytestmark = [
    pytest.mark.skipif(
        not platform_compat.IS_POSIX,
        reason="POSIX shell stand-ins; Windows ends the tree by taskkill",
    ),
    # Every case starts its own interpreter tree; one worker runs them in turn.
    pytest.mark.xdist_group(name="node_probe_real_tree"),
]

#: :data:`LONG_CHILD_WITH_GRANDCHILD` with both sleeps cut to 40 s: an install that
#: ends on its own well inside the suite's 120 s timeout yet outlasts the checks
#: that follow a cancel.
_SELF_ENDING_CHILD_WITH_GRANDCHILD = (
    "import os, subprocess, sys, time\n"
    "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(40)'])\n"
    "tmp = sys.argv[1] + '.tmp'\n"
    "open(tmp, 'w').write(f'{os.getpid()} {kid.pid}')\n"
    "os.replace(tmp, sys.argv[1])\n"
    "time.sleep(40)\n"
)


def _with_start_ids(pids: Sequence[int]) -> list[tuple[int, str | None]]:
    """Each pid with its start id, read while the process is known to be running."""
    return [(pid, platform_compat.get_process_start_id(pid)) for pid in pids]


def _kill_unchanged(pinned: Sequence[tuple[int, str | None]]) -> None:
    """:func:`kill_leftovers` on each pid that still has the start id read for it."""
    kill_leftovers(
        [
            pid
            for pid, start_id in pinned
            if start_id is not None and platform_compat.get_process_start_id(pid) == start_id
        ]
    )


def _force_first_timed_wait(
    monkeypatch: pytest.MonkeyPatch, pidfile: Path
) -> list[tuple[int, str | None]]:
    """Make this thread's first timed ``communicate`` time out, once *pidfile* names both pids.

    Returns those pids with their start ids, filled in before the timeout is forced.
    """
    real_communicate = subprocess.Popen.communicate
    pending = [True]
    pinned: list[tuple[int, str | None]] = []
    # The patch is class-wide: a timed wait on another thread must not use it up.
    probe_thread = threading.get_ident()

    def communicate(self: Any, input: Any = None, timeout: float | None = None) -> Any:
        if timeout is not None and pending and threading.get_ident() == probe_thread:
            pending.clear()
            pinned.extend(_with_start_ids(await_pids(pidfile)))
            timeout = 0.01
        return real_communicate(self, input, timeout)

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    return pinned


def _write_forking_script(
    path: Path, pidfile: Path, child_source: str = LONG_CHILD_WITH_GRANDCHILD
) -> None:
    # ``&`` then ``wait``: the shell cannot turn its last command into an exec, so the
    # long-lived child is the script's descendant, as behind a launcher that forks.
    child = shlex.join([sys.executable, "-c", child_source, str(pidfile)])
    path.write_text(f"#!/bin/sh\n{child} &\nwait\n", encoding="utf-8")
    path.chmod(0o755)


def _pin_bash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a test-owned ``bash`` first on PATH: the installers run ``bash <script>`` by name."""
    shell_bin = tmp_path / "shell-bin"
    shell_bin.mkdir()
    bash = shell_bin / "bash"
    bash.write_text('#!/bin/sh\nexec /bin/sh "$@"\n', encoding="utf-8")
    bash.chmod(0o755)
    inherited = os.environ.get("PATH", "")
    monkeypatch.setenv("PATH", os.pathsep.join(p for p in (str(shell_bin), inherited) if p))


def _node_ok(tmp_path: Path, pidfile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_forking_script(bin_dir / "node", pidfile)
    monkeypatch.setenv("PATH", str(bin_dir))
    assert kc_cli._node_ok() is False


def _doctor_node_row(tmp_path: Path, pidfile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_forking_script(bin_dir / "node", pidfile)
    monkeypatch.setenv("PATH", str(bin_dir))
    cli_doctor._report_node([])


def _ensure_node(tmp_path: Path, pidfile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_forking_script(tmp_path / "ensure-node.sh", pidfile)
    _pin_bash(tmp_path, monkeypatch)
    # The fallback probe after the timeout; this case is about the script's tree.
    monkeypatch.setattr(kc_cli, "_node_ok", lambda **_: False)
    assert kc_cli._ensure_node(str(tmp_path)) is False


def _env_ensure_node(tmp_path: Path, pidfile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "ensure-node.sh"
    _write_forking_script(script, pidfile)
    _pin_bash(tmp_path, monkeypatch)
    monkeypatch.setattr(env_mod, "find_node_tool", lambda name, base=None: None)
    monkeypatch.setattr(env_mod, "_ensure_node_script", lambda: script)
    assert env_mod.ensure_node() is None


@pytest.mark.parametrize(
    "probe",
    [_node_ok, _doctor_node_row, _ensure_node, _env_ensure_node],
    ids=["node-ok", "doctor", "ensure-node", "env"],
)
def test_a_timed_out_node_probe_is_stopped_with_everything_it_started(
    probe: Callable[[Path, Path, pytest.MonkeyPatch], None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pidfile = tmp_path / "pids"
    pinned = _force_first_timed_wait(monkeypatch, pidfile)
    try:
        probe(tmp_path, pidfile, monkeypatch)
        pids = await_pids(pidfile)
        alive = [pid for pid in pids if not await_gone(pid)]
        assert alive == [], f"the probe's timeout left {alive} of {pids} running"
    finally:
        _kill_unchanged(pinned)


def test_a_node_that_answers_is_read_from_the_callers_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    group_file = tmp_path / "pgid"
    answer = (
        "import os, sys\n" "open(sys.argv[1], 'w').write(str(os.getpgrp()))\n" "print('v24.19.0')\n"
    )
    node = bin_dir / "node"
    node.write_text(
        f"#!/bin/sh\nexec {shlex.join([sys.executable, '-c', answer, str(group_file)])}\n",
        encoding="utf-8",
    )
    node.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    assert kc_cli._node_ok() is True
    # Not a session of its own: a terminal's Ctrl-C and hang-up still reach the probe.
    assert int(group_file.read_text(encoding="utf-8")) == os.getpgrp()


def _past_the_node_probe() -> bool:
    raise AssertionError("the cancelled gateway start went on past its node probe")


def test_a_cancelled_gateway_start_stops_the_node_install_it_waits_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled await does not reach the worker running ``ensure-node.sh``; ``stop`` does.

    Left waiting, the worker sits out the script's 120 s timeout, and the
    interpreter's exit waits for it, so a second Ctrl-C does not end the start.
    The stand-in install ends on its own, so a start that runs it on the loop
    thread fails here by assertion, not by the suite's timeout.
    """
    pidfile = tmp_path / "pids"
    _write_forking_script(tmp_path / "ensure-node.sh", pidfile, _SELF_ENDING_CHILD_WITH_GRANDCHILD)
    _pin_bash(tmp_path, monkeypatch)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
    # Off: ``_gateway`` installs the developer usage fake when set, and nothing undoes it.
    monkeypatch.delenv(ENV_FAKE_USAGE_FILE, raising=False)
    monkeypatch.setattr(cli_server, "activate_mise", lambda: [])
    probes: list[object] = []
    monkeypatch.setattr(kc_cli, "_node_ok", lambda **kw: probes.append(kw) or False)
    monkeypatch.setattr(cli_server, "_should_reconcile_launchd_launcher", _past_the_node_probe)

    async def cancel_once_the_script_runs() -> tuple[bool, list[int]]:
        gateway = asyncio.create_task(cli_server._gateway(no_dashboard=True))
        pinned: list[tuple[int, str | None]] = []
        try:
            pinned = _with_start_ids(await asyncio.to_thread(await_pids, pidfile))
            gateway.cancel()
            await asyncio.wait([gateway], timeout=default_timeout())
            assert gateway.done(), "the cancelled gateway start never finished: it hung"
            alive = [pid for pid, _ in pinned if not await asyncio.to_thread(await_gone, pid)]
            return gateway.cancelled(), alive
        finally:
            # Before ``asyncio.run`` joins the worker, which waits on these pids.
            _kill_unchanged(pinned)

    cancelled, alive = asyncio.run(cancel_once_the_script_runs())
    assert cancelled, (
        "the gateway start ran past its node probe instead of being cancelled while"
        " the install ran: the install blocked the event loop"
    )
    assert alive == [], f"the cancelled start left {alive} of the install running"
    assert len(probes) == 1, "a stopped install must not probe node again"
