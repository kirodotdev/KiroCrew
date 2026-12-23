"""``kirocrew server runner-fork``: stopping a sandbox to copy it, and cleaning the copy.

Runs on real processes and folders of the test's own: ``others`` lists only the
children a test started, where the command itself takes every process of its user.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterator

import pytest

from kiro_crew import cli_kirocrew_server, platform_compat
from kiro_crew.kirocrew_server.sandboxes import fork_prepare
from kiro_crew.kirocrew_server.sandboxes.fork_prepare import ForkPrepare, PrepareError
from kiro_crew.kirocrew_server.sandboxes.lease_secrets import LeaseSecrets
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import LeaseWorkspaces
from kiro_crew.testing.wait import wait_until

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="cloud sandboxes run Linux")

SOURCE = "l-" + "a" * 16
LEASE = "l-" + "b" * 16
NEXT = "l-" + "c" * 16


@pytest.fixture
def child() -> Iterator[Callable[[], "subprocess.Popen[bytes]"]]:
    made: list[subprocess.Popen[bytes]] = []

    def start() -> "subprocess.Popen[bytes]":
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True
        )
        made.append(proc)
        return proc

    yield start
    for proc in made:
        platform_compat.kill_popen_tree(proc)
        proc.wait()


def _state(proc: "subprocess.Popen[bytes]") -> str:
    stat = platform_compat.read_proc_stat(proc.pid)
    return str(stat.state) if stat is not None else ""


def _stopped(proc: "subprocess.Popen[bytes]") -> bool:
    return _state(proc) == "T"


def _workspace(state: Path, lease: str) -> Path:
    work = state / "leases" / lease / "work"
    work.mkdir(parents=True)
    return work


# -- the source ---------------------------------------------------------------------------


def test_freeze_stops_the_processes_and_thaw_resumes_them(tmp_path: Path, child) -> None:
    proc = child()
    prepare = ForkPrepare(tmp_path, others=lambda: [proc.pid])
    prepare.freeze()
    wait_until(lambda: _stopped(proc))
    # Asked for again (the first copy did not come): still stopped, still resumed.
    prepare.freeze()
    assert _stopped(proc)
    prepare.thaw()
    wait_until(lambda: not _stopped(proc))
    assert not prepare.frozen.exists()


def test_the_watchdog_resumes_what_the_server_did_not(tmp_path: Path, child) -> None:
    proc = child()
    prepare = ForkPrepare(tmp_path, others=lambda: [proc.pid])
    prepare.freeze(seconds=0.2)
    wait_until(lambda: not prepare.frozen.exists() and not _stopped(proc))


def test_an_old_watchdog_leaves_a_newer_freeze_alone(tmp_path: Path, child) -> None:
    proc = child()
    prepare = ForkPrepare(tmp_path, others=lambda: [proc.pid])
    prepare.freeze()
    prepare.thaw(mark="an earlier freeze's")
    wait_until(lambda: _stopped(proc))
    prepare.thaw()


def test_a_process_its_owner_stopped_stays_stopped(tmp_path: Path, child) -> None:
    import signal

    proc = child()
    platform_compat.kill_pid(proc.pid, signal.SIGSTOP)
    wait_until(lambda: _stopped(proc))
    prepare = ForkPrepare(tmp_path, others=lambda: [proc.pid])
    prepare.freeze()
    prepare.thaw()
    assert _stopped(proc)


# -- the copy -----------------------------------------------------------------------------


def test_adopt_keeps_the_work_and_drops_what_is_the_sources_own(tmp_path: Path, child) -> None:
    proc = child()
    state, log = tmp_path / "state", tmp_path / "runner.log"
    work = _workspace(state, SOURCE)
    (work / "repo").mkdir()
    (work / "repo" / "app.py").write_text("print()", encoding="utf-8")
    (work / ".kirocrew-host" / "crew").mkdir(parents=True)
    (work / ".kirocrew-host" / "crew" / ".local_secret").write_text("s", encoding="utf-8")
    LeaseSecrets(work).apply(
        [{"kind": "file", "fields": {"path": "~/.npmrc", "content": "a member's secret"}}]
    )
    assert (work / ".npmrc").is_symlink()
    (state / "leases" / SOURCE / "tmp").mkdir()
    (state / "runner.json").write_text("{}", encoding="utf-8")
    (state / "snapshots").mkdir()
    _workspace(state, NEXT)
    log.write_text("log", encoding="utf-8")

    prepare = ForkPrepare(state, others=lambda: [proc.pid] if proc.poll() is None else [], log=log)
    prepare.adopt(SOURCE, LEASE)

    assert proc.poll() is not None
    new = state / "leases" / LEASE / "work"
    assert sorted(p.name for p in new.iterdir()) == ["repo"]
    assert [p.name for p in new.parent.iterdir()] == ["work"]
    assert [p.name for p in state.iterdir()] == ["leases"] and not log.exists()
    # Installed tools keep the path they were installed at; the runner sees one lease.
    assert (work / "repo" / "app.py").read_text(encoding="utf-8") == "print()"
    assert LeaseWorkspaces(state).live() == {LEASE}
    # Again, after a stop half way.
    prepare.adopt(SOURCE, LEASE)
    assert (new / "repo" / "app.py").exists()

    # A copy of the copy still answers to the first path.
    ForkPrepare(state, others=lambda: [], log=log).adopt(LEASE, NEXT)
    assert os.path.samefile(work, state / "leases" / NEXT / "work")
    assert LeaseWorkspaces(state).live() == {NEXT}


def test_adopt_refuses_a_copy_with_no_such_workspace(tmp_path: Path) -> None:
    prepare = ForkPrepare(tmp_path, others=lambda: [], log=tmp_path / "log")
    with pytest.raises(PrepareError):
        prepare.adopt("../x", LEASE)
    with pytest.raises(PrepareError, match="no workspace"):
        prepare.adopt(SOURCE, LEASE)


def test_a_process_that_will_not_end_fails_the_copy(
    tmp_path: Path, child, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = child()
    monkeypatch.setattr(fork_prepare, "END_SECONDS", 0.0)
    monkeypatch.setattr(platform_compat, "terminate_pids_pinned", lambda *_a, **_k: 0)
    _workspace(tmp_path, SOURCE)
    with pytest.raises(PrepareError, match="did not end"):
        ForkPrepare(tmp_path, others=lambda: [proc.pid]).adopt(SOURCE, LEASE)


def test_the_processes_it_acts_on_are_not_its_own(child) -> None:
    proc = child()
    others = fork_prepare.other_processes()
    assert proc.pid in others
    assert not {os.getpid(), os.getppid(), 1} & set(others)


def test_the_command_reaches_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[tuple[str, str]] = []
    monkeypatch.setattr(ForkPrepare, "adopt", lambda _self, a, b: called.append((a, b)))
    args = ["--state-dir", str(tmp_path), "adopt", "--from", SOURCE, "--to", LEASE]
    assert cli_kirocrew_server.delegate(cli_kirocrew_server.RUNNER_FORK_MODULE, args) == 0
    assert called == [(SOURCE, LEASE)]
