"""The orphan sweep ends the test runs a dead agent left, and nothing else.

Each run here is a real process tree this file starts: a stand-in agent carrying the
spawn marks starts a script named ``pytest``, then exits. The sweep's process table is
cut down to those pids, so no test reads or signals anything else on the machine.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from pid_lifecycle_helpers import session_pid_file_fixture  # noqa: F401 -- requested by name
from runtime_reconcile_helpers import _cleanup

from kiro_crew import session_pid as sp
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.paths import data_home
from kiro_crew.constants import (
    KIROCREW_SPAWN_HOME_ENV,
    KIROCREW_SPAWN_INSTANCE_ENV,
    KIROCREW_SPAWN_OWNER_ENV,
    KIROCREW_SPAWNED_ENV,
    KIROCREW_SPAWNED_VALUE,
)
from kiro_crew.session import SessionManager
from kiro_crew.session_parts import sweeps
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished, wait_until

_INSTANCE = "instance-of-the-dead-agent"

#: A child that ends itself long after any test, so a failed cleanup is bounded too.
_SLEEP = "import signal; signal.alarm(120); signal.pause()"

#: Starts what ``kids`` names, writes every pid it knows, then waits. A file named
#: ``pytest`` gives it the runner's argv shape; a file named ``server.py`` does not.
_RUN = """
import fcntl, json, os, signal, subprocess, sys, termios
signal.alarm(120)
record, kids, tty = sys.argv[1], json.loads(sys.argv[2]), sys.argv[3]
if tty != "no-tty":
    fcntl.ioctl(os.open(tty, os.O_RDWR), termios.TIOCSCTTY, 0)
sleep = [sys.executable, "-c", "import signal; signal.alarm(120); signal.pause()"]
pids = {"run": os.getpid()}
for kind in kids:
    env = dict(os.environ)
    if kind == "other-agent":
        env["KIROCREW_SPAWN_INSTANCE"] = "another-instance"
    if kind == "below-a-shell":
        script = '"$@" & echo $!; wait'
        shell = subprocess.Popen(["/bin/sh", "-c", script, "sh", *sleep], stdout=subprocess.PIPE)
        pids[kind] = int(shell.stdout.readline())
        continue
    argv = ["bash", "-c", "read x"] if kind == "shell-kid" else sleep
    pids[kind] = subprocess.Popen(argv, env=env, start_new_session=kind == "own-session").pid
with open(record + ".part", "w") as handle:
    json.dump(pids, handle)
os.rename(record + ".part", record)
signal.pause()
"""

#: Runs the command it is given, waits for the record, then exits or stays.
_AGENT = """
import json, os, subprocess, sys, time, signal
signal.alarm(120)
argv, record, own_session, stay = json.loads(sys.argv[1])
subprocess.Popen(argv, start_new_session=own_session)
while not os.path.exists(record):
    time.sleep(0.01)
if stay:
    print("up", flush=True)
    signal.pause()
"""


#: Names a process that is gone: no system hands out a pid this high.
_GONE_OWNER = "99999901:1"

#: A second Kiro Crew process on the same data home, as ``kirocrew run`` is, looking for
#: leftovers. Its table and its reapers are the test's; what it reads of a pid is real.
_SECOND_LOOK = """
import json, sys
from pathlib import Path
from kiro_crew import session_pid as sp
home, instance, pids, reapers = json.loads(sys.argv[1])
rows = sp._own_ps_rows() if sys.platform == "darwin" else {p: sp._proc_row(p) for p in pids}
sp._accepted_subreaper_pids = lambda: set(reapers)
sp._ended_spawn_instances.add(instance)
table = {p: rows[p] for p in pids if rows.get(p)}
assert len(table) == len(pids)
print(json.dumps(sp.find_leftover_test_runs(set(), Path(home), table)))
"""


def _marks(
    home: str | None = None, instance: str = _INSTANCE, owner: str = _GONE_OWNER
) -> dict[str, str]:
    return {
        KIROCREW_SPAWNED_ENV: KIROCREW_SPAWNED_VALUE,
        KIROCREW_SPAWN_HOME_ENV: home or str(data_home()),
        KIROCREW_SPAWN_INSTANCE_ENV: instance,
        KIROCREW_SPAWN_OWNER_ENV: owner,
    }


def _stamp_of(pid: int) -> str:
    return f"{pid}:{sp._pid_start_token(pid)}"


def _plain_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("KIROCREW_", "PYTEST_"))}


class _Runs:
    """Starts stand-ins, and is the only process table the sweep sees."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp_path = tmp_path
        self.pids: dict[str, int] = {}
        self.reapers = {1}
        self.signalled: list[int] = []
        self._own: list[subprocess.Popen[bytes]] = []
        self._tokens: dict[int, str | None] = {}
        self._send = sp._signal_pid_by_identity

        def recording(pid: int, sig: int, start: str) -> bool:
            assert pid in self.pids.values(), f"signalled {pid}, which this test did not start"
            self.signalled.append(pid)
            return self._send(pid, sig, start)

        monkeypatch.setattr(sp, "_signal_pid_by_identity", recording)
        monkeypatch.setattr(sp, "_own_processes", self.table)
        monkeypatch.setattr(sp, "_accepted_subreaper_pids", lambda: self.reapers)
        monkeypatch.setattr(sp, "_ended_spawn_instances", {_INSTANCE})

    def table(self) -> dict[int, Any]:
        if sys.platform == "darwin":
            rows = sp._own_ps_rows()
        else:
            rows = {pid: row for pid in self.pids.values() if (row := sp._proc_row(pid))}
        return {pid: rows[pid] for pid in self.pids.values() if pid in rows}

    def spawn(self, name: str, argv: list[str], env: dict[str, str], **kwargs: Any) -> int:
        """A direct child of this test, up once it has printed a line."""
        proc = subprocess.Popen(
            argv,
            env={**_plain_env(), **env},
            cwd=self.tmp_path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            start_new_session=True,
            **kwargs,
        )
        self._own.append(proc)
        self.know(name, proc.pid)
        return proc.pid

    def know(self, name: str, pid: int) -> None:
        self.pids[name] = pid
        self._tokens[pid] = sp._pid_start_token(pid)

    def start(
        self,
        *,
        env: dict[str, str] | None = None,
        script: str = "pytest",
        kids: tuple[str, ...] = ("worker",),
        shell: bool = False,
        own_session: bool = False,
        tty: str = "no-tty",
        stay: bool = False,
        more_args: tuple[str, ...] = (),
    ) -> int:
        """Start one run below a stand-in agent, and return once that agent has exited."""
        path = self.tmp_path / script
        path.write_text(_RUN, encoding="utf-8")
        record = self.tmp_path / "record.json"
        argv = [sys.executable, str(path), str(record), json.dumps(kids), tty, *more_args]
        if shell:
            quoted = " ".join(f"'{part}'" for part in argv)
            argv = [
                "bash",
                "-c",
                f"echo $$ > shell.pid; cd . && {quoted} 2>&1"
                " | sh -c 'echo $$ > tail.pid; exec tail -n 5'",
            ]
        spec = json.dumps([argv, str(record), own_session, stay])
        self.spawn("agent", [sys.executable, "-c", _AGENT, spec], _marks() if env is None else env)
        wait_until(lambda: record.read_text(encoding="utf-8"), ignoring=(FileNotFoundError,))
        for name, pid in json.loads(record.read_text(encoding="utf-8")).items():
            self.know(name, pid)
        if shell:
            for name in ("shell", "tail"):
                pid_file = self.tmp_path / f"{name}.pid"
                wait_until(lambda: pid_file.read_text().strip(), ignoring=(FileNotFoundError,))
                self.know(name, int(pid_file.read_text()))
        agent_proc = self._own[-1]
        if stay:
            assert agent_proc.stdout is not None and agent_proc.stdout.readline() == b"up\n"
            self.reapers.add(os.getpid())
        else:
            agent_proc.wait(timeout=30)
            del self.pids["agent"]
            # Whatever adopts orphans here: init, or a subreaper this suite runs under.
            self.reapers.add(sp.platform_compat.get_ppid(self.pids["shell" if shell else "run"]))
        return self.pids["run"]

    def gone(self, name: str) -> bool:
        return not sp._argv_bytes(self.pids[name])  # empty for a zombie too

    def close(self) -> None:
        for pid, token in self._tokens.items():  # init may have reaped one: never by number alone
            with contextlib.suppress(OSError):
                if token:
                    self._send(pid, signal.SIGKILL, token)
        for proc in self._own:
            proc.wait(timeout=30)
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    stream.close()


@pytest.fixture
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Runs]:
    started = _Runs(tmp_path, monkeypatch)
    try:
        yield started
    finally:
        started.close()


_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="the orphan sweep is POSIX-only")


@_POSIX_ONLY
@pytest.mark.xdist_group(name="subprocess_spawn")
class TestALeftoverRunIsEnded:
    @pytest.mark.parametrize(
        "how",
        [{}, {"shell": True}, {"own_session": True}, {"shell": True, "own_session": True}],
        ids=["direct", "below-a-shell", "session-of-its-own", "shell-session-of-its-own"],
    )
    def test_the_run_and_its_worker_end(self, runs: _Runs, how: dict[str, bool]) -> None:
        run = runs.start(**how)

        found = sp.find_leftover_test_runs(set())
        assert found == [run]
        assert sp.kill_orphan_mcps(found) == 2

        assert runs.signalled == [runs.pids["worker"], run], "children before the runner"
        for name in runs.pids:  # a shell and its ``tail`` end by themselves
            wait_until(lambda: runs.gone(name))

    def test_an_old_run_needs_no_record_of_its_agent(
        self, runs: _Runs, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sp, "_ended_spawn_instances", set())
        run = runs.start()
        assert sp.find_leftover_test_runs(set()) == [], "younger than the floor"
        monkeypatch.setattr(sp, "_ORPHAN_WORK_MIN_AGE_SECONDS", 0)
        assert sp.find_leftover_test_runs(set()) == [run]

    def test_only_what_belongs_to_the_run_is_ended_with_it(self, runs: _Runs) -> None:
        run = runs.start(kids=("worker", "own-session", "other-agent"))
        assert sp.kill_orphan_mcps([run]) == 2
        assert runs.signalled == [runs.pids["worker"], run]
        assert not runs.gone("own-session") and not runs.gone("other-agent")

    def test_a_shell_the_run_started_is_never_signalled(self, runs: _Runs) -> None:
        run = runs.start(kids=("shell-kid",))
        assert sp.kill_orphan_mcps([run]) == 1
        assert runs.signalled == [run]

    @pytest.mark.parametrize("hidden", [False, True], ids=["readable", "hidden"])
    def test_a_worker_below_a_shell_ends_and_the_shell_is_not_signalled(
        self, runs: _Runs, hidden: bool
    ) -> None:
        """macOS hides the environment of its own ``/bin/sh``."""
        run = runs.start(kids=("below-a-shell",))
        shell = sp.platform_compat.get_ppid(runs.pids["below-a-shell"])
        runs.know("the-shell", shell)
        read = sp._env_entries
        with patch.object(
            sp, "_env_entries", lambda pid: None if hidden and pid == shell else read(pid)
        ):
            assert sp.kill_orphan_mcps([run]) == 2
        assert runs.signalled == [runs.pids["below-a-shell"], run]
        wait_until(lambda: runs.gone("the-shell"))

    def test_a_spent_budget_leaves_the_runner_to_find_the_rest_by(
        self, runs: _Runs, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = runs.start(kids=("worker", "second"))
        monkeypatch.setattr(sp, "_ORPHAN_SWEEP_MAX_KILLS", 1)
        assert sp.kill_orphan_mcps([run]) == 1
        assert not runs.gone("run")
        wait_until(lambda: runs.gone("worker") or runs.gone("second"))
        monkeypatch.setattr(sp, "_ORPHAN_SWEEP_MAX_KILLS", 30)
        # A look that cannot read the run for sure ends nothing, and the next tick looks
        # again. The first round that ends anything has to end all that is left.
        ended = wait_until(lambda: sp.kill_orphan_mcps(sp.find_leftover_test_runs(set())))
        assert ended == 2


@_POSIX_ONLY
@pytest.mark.xdist_group(name="subprocess_spawn")
class TestEverythingElseLives:
    @staticmethod
    def _assert_left_alone(runs: _Runs) -> None:
        assert sp.find_leftover_test_runs(set()) == []
        # The kill phase decides for itself: a wrong candidate is refused there too.
        assert sp.end_leftover_test_runs(runs.pids.values(), set(), budget=30) == 0
        assert runs.signalled == []
        assert not any(runs.gone(name) for name in runs.pids)

    @pytest.mark.parametrize(
        "how",
        [
            pytest.param(lambda: {"env": {}}, id="no-marks"),
            pytest.param(lambda: {"env": _marks(home="/another/home")}, id="another-data-home"),
            pytest.param(
                lambda: {"env": {k: v for k, v in _marks().items() if "INSTANCE" not in k}},
                id="no-instance",
            ),
            pytest.param(lambda: {"script": "server.py"}, id="a-dev-server"),
            pytest.param(
                lambda: {"script": "holder.py", "more_args": ("-m", "pytest"), "own_session": True},
                id="a-terminal-session-handed-a-pytest-command",
            ),
            pytest.param(lambda: {"stay": True}, id="below-something-that-waits-for-it"),
            pytest.param(lambda: {"more_args": ("-f",)}, id="a-pytest-that-watches-files"),
            pytest.param(
                lambda: {"env": {**_marks(), "PYTEST_ADDOPTS": "-f"}},
                id="a-pytest-told-to-watch-by-its-environment",
            ),
        ],
    )
    def test_a_run_that_is_not_a_leftover(
        self, runs: _Runs, how: Callable[[], dict[str, Any]]
    ) -> None:
        runs.start(**how())
        self._assert_left_alone(runs)

    @pytest.mark.parametrize("shell", [False, True], ids=["direct", "below-a-shell"])
    def test_a_detached_run_of_a_live_gateway_whose_agent_was_replaced(
        self, runs: _Runs, shell: bool
    ) -> None:
        """The chat goes on with a new runtime, and may still read the run's result."""
        run = runs.start(own_session=True, shell=shell, env=_marks(owner=_stamp_of(os.getpid())))
        self._assert_left_alone(runs)
        # ``kirocrew run`` on the same data home must leave it alone as well.
        assert self._second_look(runs) == []
        with patch.object(sp, "spawn_owner_is_gone", lambda stamp: True):
            assert sp.find_leftover_test_runs(set()) == [run], "nothing else protects it"

    def test_a_detached_run_of_another_kiro_crew_on_the_same_data_home(self, runs: _Runs) -> None:
        other = runs.spawn("other-crew", [sys.executable, "-c", _SLEEP], {})
        run = runs.start(own_session=True, env=_marks(owner=_stamp_of(other)))
        self._assert_left_alone(runs)
        # Once that process is gone nobody can ask for the run, in either process.
        proc = next(p for p in runs._own if p.pid == other)
        proc.kill()
        proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
        del runs.pids["other-crew"]
        assert self._second_look(runs) == [run]
        assert sp.kill_orphan_mcps(sp.find_leftover_test_runs(set())) == 2

    @pytest.mark.parametrize("owner", [None, "", "99999901", "nobody:1"])
    def test_a_detached_run_whose_owner_cannot_be_told(
        self, runs: _Runs, owner: str | None
    ) -> None:
        env = _marks()
        del env[KIROCREW_SPAWN_OWNER_ENV]
        runs.start(
            own_session=True, env=env if owner is None else {**env, KIROCREW_SPAWN_OWNER_ENV: owner}
        )
        self._assert_left_alone(runs)

    @staticmethod
    def _second_look(runs: _Runs) -> list[int]:
        spec = [_home(), _INSTANCE, list(runs.pids.values()), list(runs.reapers)]
        out = subprocess.run(
            [sys.executable, "-c", _SECOND_LOOK, json.dumps(spec)],
            env={**_plain_env(), "KIROCREW_HOME": _home()},
            stdout=subprocess.PIPE,
            check=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout
        return json.loads(out.splitlines()[-1])

    def test_a_run_whose_parent_is_unknown(self, runs: _Runs) -> None:
        runs.start()
        runs.reapers.clear()
        self._assert_left_alone(runs)

    def test_a_run_in_a_terminal(self, runs: _Runs) -> None:
        ours, theirs = os.openpty()
        try:
            runs.start(own_session=True, tty=os.ttyname(theirs))
            assert runs.table()[runs.pids["run"]].has_tty
            self._assert_left_alone(runs)
        finally:
            os.close(ours)
            os.close(theirs)

    def test_a_run_whose_agent_is_alive(self, runs: _Runs) -> None:
        runs.start()
        # Orphaned as the run is, so only being an agent makes it the owner. macOS hides
        # the environment of its own bash, so there it may own any run.
        runs.reapers.add(os.getpid())
        runs.spawn("runtime", ["kiro-cli", "-c", "read x"], _marks(), executable="/bin/bash")
        wait_until(lambda: runs.table()[runs.pids["runtime"]].cmdline.startswith(b"kiro-cli"))
        self._assert_left_alone(runs)

    def test_a_run_whose_agent_still_has_work_below_a_gateway(self, runs: _Runs) -> None:
        runs.start()
        runs.reapers.add(os.getpid())
        gateway = (
            "import signal, subprocess, sys; signal.alarm(120);"
            f"print(subprocess.Popen([sys.executable, '-c', {_SLEEP!r}]).pid, flush=True);"
            "signal.pause()"
        )
        runs.spawn("gateway", [sys.executable, "-c", gateway, "kiro_crew.cli"], _marks())
        out = runs._own[-1].stdout
        assert out is not None
        runs.know("below-the-gateway", int(out.readline()))
        self._assert_left_alone(runs)

    def test_a_run_whose_agent_started_a_gateway_that_is_alive(self, runs: _Runs) -> None:
        run = runs.start()
        runs.reapers.add(os.getpid())
        sleep = [sys.executable, "-c", _SLEEP]
        runs.spawn("mcp-server", [*sleep, "kiro_crew", "mcp-core"], _marks())
        assert sp.find_leftover_test_runs(set()) == [run], "a leftover server owns nothing"
        runs.spawn("gateway", [*sleep, "kiro_crew", "gateway"], _marks())
        self._assert_left_alone(runs)

    def test_a_run_whose_session_leader_is_alive(self, runs: _Runs) -> None:
        """The shell a person or an agent works in, still there after what it started ended."""
        runs.start()
        run = runs.pids["run"]
        leader = runs.spawn("leader", ["bash", "-c", "read x"], {})
        for answer in ({"return_value": leader}, {"side_effect": ProcessLookupError}):
            with patch.object(sp.os, "getsid", **answer):
                assert (
                    sp._abandoned_instance(run, runs.table(), runs.reapers, set(), _home()) is None
                )
        assert sp._abandoned_instance(run, runs.table(), runs.reapers, set(), _home()) == _INSTANCE

    def test_a_run_this_gateway_counts_as_active(self, runs: _Runs) -> None:
        run = runs.start()
        assert sp.find_leftover_test_runs({run}) == []
        assert sp.kill_orphan_mcps([run], {run}) == 0
        assert runs.signalled == [] and not runs.gone("run")

    def test_a_run_whose_owner_only_the_active_pids_name(self, runs: _Runs) -> None:
        """Nothing in the owner's command line says agent, so the kill phase is told."""
        run = runs.start()
        runs.reapers.add(os.getpid())
        owner = runs.spawn("owner", [sys.executable, "-c", _SLEEP], _marks())
        assert sp.find_leftover_test_runs(set()) == [run], "a candidate from the find phase"
        assert sp.kill_orphan_mcps([run], {owner}) == 0
        assert runs.signalled == [] and not runs.gone("run") and not runs.gone("worker")

    def test_a_child_in_the_active_pids_outlives_its_run(self, runs: _Runs) -> None:
        run = runs.start(kids=("worker", "second"))
        table, second = runs.table(), runs.pids["second"]
        members = sp._members_to_end(run, table, {second})
        assert [pid for pid, _ in members] == [runs.pids["worker"]]

    def test_a_pid_that_changed_hands(self, runs: _Runs, monkeypatch: pytest.MonkeyPatch) -> None:
        run = runs.start(kids=())
        monkeypatch.setattr(sp, "_pid_start_token", lambda pid: "an-earlier-process")
        assert sp.end_leftover_test_runs([run], set(), budget=30) == 0
        assert runs.signalled == [run], "asked for, and refused on the start identity"
        assert not runs.gone("run")

    def test_a_gateway_whose_environment_cannot_be_read_may_own_any_run(self, runs: _Runs) -> None:
        run = runs.start()
        runs.reapers.add(os.getpid())
        argv = [sys.executable, "-c", _SLEEP, "kiro_crew", "gateway"]
        gateway = runs.spawn("gateway", argv, {})
        wait_until(lambda: sp._runs_a_gateway(runs.table()[gateway].cmdline))
        assert sp.find_leftover_test_runs(set()) == [run], "readable, and another agent's"
        read = sp._env_entries
        with patch.object(sp, "_env_entries", lambda pid: None if pid == gateway else read(pid)):
            assert sp.find_leftover_test_runs(set()) == []


def test_a_macos_runner_below_a_folder_with_a_space_is_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    argv = {4242: ["/Users/a b/venv/bin/python", "-m", "pytest"], 4241: ["/bin/zsh", "-c", "x"]}
    env = [f"{key}={value}".encode() for key, value in _marks().items()]
    monkeypatch.setattr(sp, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(sp.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(sp.platform_compat, "darwin_process_argv", lambda pid, **_: argv.get(pid))
    monkeypatch.setattr(sp.platform_compat, "darwin_process_environ", lambda pid: env)
    monkeypatch.setattr(sp, "_accepted_subreaper_pids", lambda: {1})
    monkeypatch.setattr(sp.os, "getsid", lambda pid: pid, raising=False)
    table = {
        pid: sp._PsRow(ppid, False, 9e9, " ".join(argv[pid]).encode())
        for pid, ppid in ((4241, 1), (4242, 4241))
    }
    assert sp.find_leftover_test_runs(set(), None, table) == [4242]


@pytest.mark.parametrize(
    ("runner", "above", "ends"),
    [
        (["pytest"], ["/bin/zsh", "-c", "a\nb"], True),
        (["/work/pytest tools/worker"], ["/bin/zsh", "-c", "x"], False),
        (["python", "-W", "", "pytest", "-q"], ["/bin/zsh", "-c", "x"], False),
        (["python", "-m", "pytest", "-k", "a\nb"], ["/bin/zsh", "-c", "x"], False),
        (None, ["/bin/zsh", "-c", "x"], False),
        (["pytest"], ["/work/bash tools/server"], False),
        (["pytest"], None, False),
    ],
)
def test_a_macos_run_ends_only_when_every_command_line_is_read_for_sure(
    monkeypatch: pytest.MonkeyPatch,
    runner: list[str] | None,
    above: list[str] | None,
    ends: bool,
) -> None:
    argv = {4242: runner, 4241: above}
    env = [f"{key}={value}".encode() for key, value in _marks().items()]
    monkeypatch.setattr(sp, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(sp.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(
        sp.platform_compat, "darwin_process_argv", lambda pid, *, keep_empty: argv.get(pid)
    )
    monkeypatch.setattr(sp.platform_compat, "darwin_process_environ", lambda pid: env)
    monkeypatch.setattr(sp, "_accepted_subreaper_pids", lambda: {1})
    monkeypatch.setattr(sp.os, "getsid", lambda pid: pid, raising=False)
    table = {
        4241: sp._PsRow(1, False, 9e9, " ".join(above or ["/bin/zsh", "tools"]).encode()),
        4242: sp._PsRow(4241, False, 9e9, " ".join(runner or ["pytest", "tools"]).encode()),
    }
    assert sp.find_leftover_test_runs(set(), None, table) == ([4242] if ends else [])


def test_a_macos_program_with_a_space_in_its_path_is_one_word(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sp, "sys", SimpleNamespace(platform="darwin"))
    argv = {4242: ["/work/pytest tools/worker"], 4243: ["/work/my tools/pytest"], 4244: []}
    monkeypatch.setattr(sp.platform_compat, "darwin_process_argv", lambda pid, **_: argv.get(pid))
    assert not sp._runs_a_test_runner(sp._argv_bytes(4242))
    assert sp._runs_a_test_runner(sp._argv_bytes(4243))
    assert sp._argv_bytes(4244) == sp._argv_bytes(4245) == b""


def _home() -> str:
    return str(data_home())


def test_a_macos_agent_below_a_folder_with_a_space_owns_its_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = "/Users/a b/bin/kiro-cli"
    env = [f"{key}={value}".encode() for key, value in _marks().items()]
    monkeypatch.setattr(sp, "sys", SimpleNamespace(platform="darwin"))
    argv = {4242: [path, "acp"], 4243: ["python", "-m", "pytest"]}
    monkeypatch.setattr(sp.platform_compat, "darwin_process_argv", lambda pid, **_: argv.get(pid))
    monkeypatch.setattr(sp.platform_compat, "darwin_process_environ", lambda pid: env)
    monkeypatch.setattr(sp.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(sp, "_accepted_subreaper_pids", lambda: {1})
    monkeypatch.setattr(sp.os, "getsid", lambda pid: pid, raising=False)
    run = sp._PsRow(1, False, 9e9, b"python -m pytest")
    assert sp.find_leftover_test_runs(set(), None, {4243: run}) == [4243]
    table = {4242: sp._PsRow(1, False, 9e9, f"{path} acp".encode()), 4243: run}
    assert sp.find_leftover_test_runs(set(), None, table) == []


@pytest.mark.parametrize(
    ("argv", "starts_commands"),
    [
        (b"bash\0-c\0cd x && pytest", True),
        (b"-zsh\0", True),
        (b"bash", False),
        (b"/work/bash tools/server", False),
        (b"/work/bash tools/server\0", False),
        (b"\0bash\0", False),
        (b"/usr/bin/timeout\x00600\0pytest", True),
        (b"uv\0run\0pytest", True),
        (b"npm run test", False),
        (b"node\0/usr/lib/node_modules/npm/bin/npm-cli.js\0test", False),
        (b"node\0/work/server.js", False),
        (b"make\0test", False),
        (b"python3\0run_all.py", False),
        (b"", False),
    ],
)
def test_what_may_stand_above_a_run(argv: bytes, starts_commands: bool) -> None:
    assert sp._only_starts_commands(argv) is starts_commands


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q",
        "/venv/bin/pytest -q",
        "/venv/bin/py.test",
        "python3 -m pytest -q",
        "python3.12 -B -u -m pytest",
        "python3 -W error -X dev -m pytest",
        "python3 /venv/bin/pytest -q",
        "/Python.app/Contents/MacOS/Python /venv/bin/pytest",
        "python3 -m coverage run -m pytest",
        "python3 -m coverage run --branch --source src --rcfile=x -m pytest -q",
        "python3 /venv/bin/coverage run -p -m pytest",
        "pytest test/test_a.py::test_b[c-d] -vv -x -s -l",
        "pytest -n4 --dist loadgroup --max-worker-restart=2",
        "pytest -n auto -qn 4",
        "pytest -k name -m slow -rf -rA -W error",
        "pytest -p no:cacheprovider -pno:randomly -o addopts= -o log_cli=true",
        "pytest --override-ini=addopts= --timeout=60 --timeout 60 --tb=short --maxfail 1",
        "pytest --cov --cov=src --cov-report term --junitxml=out.xml test/",
    ],
)
def test_a_test_runner_is_known(command: str) -> None:
    assert sp._runs_a_test_runner(b"\0".join(command.encode().split()) + b"\0")


def test_an_xdist_worker_is_a_test_runner() -> None:
    assert sp._runs_a_test_runner(b"\0".join([b"python3", b"-u", b"-c", sp._XDIST_BOOTSTRAP, b""]))


@pytest.mark.parametrize(
    "command",
    [
        "python3 -m coverage run server.py -m pytest",
        "python3 -m coverage run --branch server.py -m pytest",
        "python3 -m coverage run --source pytest server.py",
        "python3 -m coverage run --unknown -m pytest",
        "python3 -m coverage run -m server -m pytest",
        "python3 -m coverage run -m",
        "python3 -m coverage html -m pytest",
        "python3 /venv/bin/coverage run server.py -m pytest",
        "/venv/bin/coverage run server.py -m pytest",
        "python3 server.py -m pytest",
        "python3 server.py pytest",
        "python3 -m http.server pytest",
        "python3 -m uvicorn app:pytest",
        "python3 -m pytest_watch",
        "python3 - pytest",
        "python3 -i",
        "python3 -Ic run() pytest",
        "python3 -c serve() -m pytest",
        "python3 --unknown pytest server.py",
        "python3 -m debugpy --listen 5678 -m pytest",
        "python3 -m pdb -m pytest",
        "python-language-server -m pytest",
        "python3",
        "gunicorn pytest:app",
        "ptw -- -m pytest",
        "watchexec -e py -- python3 -m pytest",
        "watchmedo shell-command --command pytest",
        "entr python3 -m pytest",
        "nodemon --exec jest",
        "node server.js jest",
        "node server.js /w/node_modules/.bin/vitest",
        "node --unknown jest server.js",
        "node --title jest server.js",
        "node -e serve() jest",
        "node --watch /w/node_modules/.bin/jest",
        "node /w/node_modules/jest-worker/build/index.js",
        "node /w/node_modules/.bin/vite --config vitest.config.ts",
        "node --inspect-brk=9229 /w/node_modules/.bin/jest",
        "jest --ci",
        "jest --watchAll",
        "vitest run",
        "vitest --ui",
        "python3 -i -m pytest",
        "python3 -im pytest",
        "vim /w/test/pytest",
        "emacs pytest.ini",
        "code --wait /w/pytest",
        "less /tmp/pytest",
        "grep -r pytest .",
        "rg -m pytest",
        "tail -f pytest.log",
        "tail -f /tmp/pytest",
        "docker run image python3 -m pytest",
        "docker exec box pytest",
        "kubectl exec pod -- pytest",
        "ssh host python3 -m pytest",
        "ssh host pytest",
        "make pytest",
        "make -C dir pytest",
        "just jest",
        "screen -dmS t python3 -m pytest",
        "tmux new -d python3 -m pytest",
        "script -q /dev/null pytest",
        "bash -c pytest",
        "timeout 600 pytest",
        "npm run jest",
        "uv run pytest",
        "git commit -m pytest",
        "gdb --args python3 -m pytest",
        "strace -f pytest",
        "claude -p pytest",
    ],
)
def test_a_program_that_only_names_a_test_runner_is_left_alone(command: str) -> None:
    argv = command.encode().split()
    assert not sp._runs_a_test_runner(b"\0".join(argv) + b"\0")
    assert not sp._runs_a_test_runner(b" ".join(argv)), "as ``ps`` shows it"


@pytest.mark.parametrize(
    "option",
    [
        "-f",
        "-xf",
        "-qf",
        "--looponfail",
        "--pdb",
        "--trace",
        "--pdbcls=IPython.terminal.debugger:Pdb",
        "--unknown",
        "--unknown=1",
        "--qui",
        "-h",
        "-c other.ini",
        "-p my_server_plugin",
        "-pmy_server_plugin",
        "-p=my_server_plugin",
        "-o addopts=-f",
        "-oaddopts=-f",
        "-o=addopts=-f",
        "--override-ini addopts=--pdb",
        "--override-ini=addopts=--pdb",
        "-q test/ -k name --pdb",
        "-k -f",
        "--tb -f",
        "--",
        "-",
        "@more_arguments.txt",
        "-k @more_arguments.txt",
        "-n @more_arguments.txt",
        "--tb @more_arguments.txt",
    ],
)
def test_a_pytest_with_an_option_not_known_to_be_plain_is_left_alone(option: str) -> None:
    for run in ("pytest", "python3 -m pytest", "python3 -m coverage run -m pytest"):
        argv = f"{run} {option}".encode().split()
        assert not sp._runs_a_test_runner(b"\0".join(argv) + b"\0")
        assert not sp._runs_a_test_runner(b" ".join(argv)), "as ``ps`` shows it"
    assert not sp._adds_no_other_option([b"A=1", b"PYTEST_ADDOPTS=" + option.encode()])


@pytest.mark.parametrize(
    ("variable", "plain"),
    [
        ("PYTEST_ADDOPTS=", True),
        ("PYTEST_ADDOPTS=-q -n 4", True),
        ("PYTEST_ADDOPTS='-f'", False),
        ('PYTEST_ADDOPTS=-q "--pdb"', False),
        ("PYTEST_ADDOPTS=\\-f", False),
        ("PYTEST_PLUGINS=", True),
        ("PYTEST_PLUGINS=my_server_plugin", False),
        ("MY_PYTEST_ADDOPTS=-f", True),
    ],
)
def test_what_the_environment_may_add_to_a_run(variable: str, plain: bool) -> None:
    assert sp._adds_no_other_option([b"A=1", variable.encode()]) is plain


def test_an_empty_value_hides_no_option_behind_it() -> None:
    assert sp._runs_a_test_runner(b"pytest\0-k\0name\0-q\0")
    assert not sp._runs_a_test_runner(b"pytest\0-k\0\0-f\0")
    assert not sp._runs_a_test_runner(b"python3\0-W\0\0-i\0-m\0pytest\0")


@pytest.mark.parametrize(
    "cmdline",
    [
        b"\0pytest\0-q\0",
        b"python3\0\0-m\0pytest\0",
        b"python3\0-W\0\0server.py\0-m\0pytest\0",
        b"python3\0-m\0coverage\0run\0--source\0\0server.py\0-m\0pytest\0",
        b"pytest\0-p\0\0no:x\0",
        b"pytest\0-k\0\0",
        b"pytest\0-k\0a\nb\0",
        b"pytest\n\0-q\0",
        b"pytest",
        b"pytest -q",
        b"\0",
    ],
)
def test_a_command_line_not_read_for_sure_is_no_run(cmdline: bytes) -> None:
    """An empty word, a word of several lines, and text whose words are a guess."""
    assert not sp._runs_a_test_runner(cmdline)


def test_an_option_whose_value_is_missing_is_not_plain() -> None:
    """``PYTEST_ADDOPTS=-p`` takes its plugin from the command line behind it."""
    assert not sp._adds_no_other_option([b"PYTEST_ADDOPTS=-p"])
    assert not sp._adds_no_other_option([b"PYTEST_ADDOPTS=-q -k"])
    assert not sp._runs_a_test_runner(b"pytest\0-k\0")


def test_an_argument_with_a_space_in_it_is_one_word() -> None:
    assert not sp._runs_a_test_runner(b"python3\0-m pytest\0-q\0")
    assert not sp._runs_a_test_runner(b"/Users/a b/bin/pytest"), "not known for sure"
    assert not sp._runs_a_test_runner(b"")


class TestTheEndedAgentIsRemembered:
    """A run left by an agent this gateway just ended need not wait out the age floor."""

    @pytest.fixture(autouse=True)
    def _one_ended_root(self, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
        compat = sp.platform_compat
        _floor_monkeypatch.setattr(sp, "_env_spawn_instance", lambda pid: _INSTANCE)
        _floor_monkeypatch.setattr(sp, "_is_managed_agent_process", lambda pid: True)
        _floor_monkeypatch.setattr(sp, "_pid_in_spawn_grace", lambda pid: False)
        _floor_monkeypatch.setattr(sp, "_pid_start_token", lambda pid: "77")
        _floor_monkeypatch.setattr(
            compat,
            "pid_liveness",
            lambda pid: compat.PID_DEAD if pid == 99999901 else compat.PID_ALIVE,
        )

    @pytest.mark.parametrize("ended", [True, False])
    def test_by_the_start_sweep(self, monkeypatch: pytest.MonkeyPatch, ended: bool) -> None:
        monkeypatch.setattr(sp, "_kill_pid_tree", lambda pid: (int(ended), ended))
        sp._sweep_pid_entries(
            ["99999901:99999902:77"],
            should_skip_tagged=lambda gateway, pid: False,
            should_skip_bare=lambda pid: False,
        )
        assert sp._ended_spawn_instances == ({_INSTANCE} if ended else set())

    def test_by_the_periodic_sweep(
        self, monkeypatch: pytest.MonkeyPatch, session_pid_file: Path  # noqa: F811
    ) -> None:
        session_pid_file.write_text("99999901:99999902:77\n", encoding="utf-8")
        monkeypatch.setattr(sp, "_kill_pid_tree", lambda pid: (1, True))
        assert sp.cleanup_orphaned_session_roots() == 1
        assert sp._ended_spawn_instances == {_INSTANCE}


@pytest.mark.asyncio
async def test_the_first_pass_starts_with_the_loop_and_does_not_hold_it() -> None:
    looked = asyncio.Event()
    ticking = threading.Event()
    saw_the_ticks: list[bool] = []
    loop = asyncio.get_running_loop()
    cleanup, _ = _cleanup(candidates=[])

    def find(active: set[int]) -> list[int]:
        saw_the_ticks.append(ticking.wait(timeout=10))
        loop.call_soon_threadsafe(looked.set)
        return []

    async def ticks(interval: float) -> None:
        ticking.set()
        await finished(looked.wait(), "the first look for leftover test runs")

    cleanup._deps = replace(cleanup._deps, find_leftover_test_runs=find)
    with patch.object(cleanup, "_run_cleanup_ticks", ticks):
        await cleanup._cleanup_loop()
    assert saw_the_ticks == [True], "the ticks started while the look was still running"


@pytest.mark.asyncio
@pytest.mark.parametrize("pids", [[], [4242]], ids=["no-session", "one-session"])
async def test_a_healthy_start_logs_no_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pids: list[int]
) -> None:
    looked = asyncio.Event()
    loop = asyncio.get_running_loop()
    seen: list[set[int]] = []

    def find(active: set[int], home: Path | None = None) -> list[int]:
        seen.append(set(active))
        found = sp.find_leftover_test_runs(active, home, {})
        loop.call_soon_threadsafe(looked.set)
        return found

    monkeypatch.setattr(sweeps, "find_leftover_test_runs", find)
    manager = SessionManager(KiroCrewConfig())
    for pid in pids:
        provider = SimpleNamespace(client=SimpleNamespace(_pid=pid))
        manager._sessions[f"dashboard:{pid}"] = SimpleNamespace(provider=provider)
    try:
        manager._ensure_cleanup_task()
        await finished(looked.wait(), "the first look for leftover test runs")
    finally:
        manager._sessions.clear()
        await manager.close_all()
    assert len(seen) == 1 and set(pids) <= seen[0]
    ours = [r for r in caplog.records if r.name.startswith("kiro_crew.session")]
    assert [r.getMessage() for r in ours if r.levelno >= logging.WARNING] == []


def test_the_finder_keeps_the_data_home_its_manager_started_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A pass still queued when the home changes must not look in the new one."""
    row = sp._PsRow(1, False, 9e9, b"/venv/bin/pytest\0-q")
    env = [f"{key}={value}".encode() for key, value in _marks(home=str(tmp_path)).items()]
    monkeypatch.setattr(sp, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(sp.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(sp, "_env_entries", lambda pid: env)
    monkeypatch.setattr(sp, "_accepted_subreaper_pids", lambda: {1})
    monkeypatch.setattr(sp.os, "getsid", lambda pid: pid, raising=False)
    assert sp.find_leftover_test_runs(set(), tmp_path, {4242: row}) == [4242]
    assert sp.find_leftover_test_runs(set(), None, {4242: row}) == []


@_POSIX_ONLY
def test_the_whole_macos_find_phase_runs_ps_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """One ``ps`` for every process, however many orphans there are."""
    spawned: list[list[str]] = []

    def check_output(cmd: list[str], **_kwargs: object) -> bytes:
        spawned.append(cmd)
        return (
            b"  501     1 ??        02:00:00 python3 /x/kirocrew_sandbox_a.py\n"
            b"  502     1 ??        02:00:00 /venv/bin/python -m pytest -q\n"
            b"  503     1 ttys001   02:00:00 /venv/bin/python -m pytest -q\n"
            b"  504   700 ??        02:00:00 /usr/bin/ssh host\n"
            b"  505     1 ??        02:00:00 /x/python -m pytest -q\n"
        )

    def argv(pid: int, **_: bool) -> list[str]:
        # 505 was given one argument with a space in it, which ``ps`` cannot show.
        return ["/x/python", "-m pytest", "-q"] if pid == 505 else ["python", "-m", "pytest"]

    env = [f"{key}={value}".encode() for key, value in _marks().items()]
    monkeypatch.setattr(sp, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(
        sp,
        "subprocess",
        SimpleNamespace(
            check_output=check_output, DEVNULL=-3, SubprocessError=subprocess.SubprocessError
        ),
    )
    monkeypatch.setattr(
        sp.platform_compat, "darwin_process_environ", lambda pid: [] if pid == 504 else env
    )
    monkeypatch.setattr(sp.platform_compat, "darwin_process_argv", argv)
    monkeypatch.setattr(sp.os, "getsid", lambda pid: pid)
    monkeypatch.setattr(sp, "_tracked_agent_pids", set)
    assert sp.find_orphan_candidates(set()) == [501, 502]
    assert len(spawned) == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the real macOS kernel")
@pytest.mark.xdist_group(name="subprocess_spawn")
def test_macos_reads_every_mark_of_a_real_process() -> None:
    """Without this read no leftover test run is ever found on a Mac."""
    child = subprocess.Popen(
        [sys.executable, "-c", f"print('up', flush=True); {_SLEEP}"],
        env={**_plain_env(), **_marks()},
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        assert child.stdout is not None and child.stdout.readline() == b"up\n"
        entries = sp._env_entries(child.pid)
        assert entries is not None
        assert sp._spawn_marks(entries) == (True, _home(), _INSTANCE, _GONE_OWNER)
        assert sp._env_spawn_home(child.pid) == _home()
        assert sp._env_spawn_instance(child.pid) == _INSTANCE
        assert sp._argv_bytes(child.pid).split(b"\0")[1] == b"-c"
        row = sp._own_ps_rows()[child.pid]
        assert row.ppid == os.getpid() and not row.has_tty
    finally:
        child.kill()
        child.wait(timeout=30)
        assert child.stdout is not None
        child.stdout.close()
