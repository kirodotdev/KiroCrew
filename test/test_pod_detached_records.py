"""The detached backend's record and identity reads, on any Linux kernel.

The lifecycle tests in ``test_pod_detached.py`` need pidfd, because ``pod up`` refuses
without it. What decides whether a pod runs does not: reading the run record, matching
the recorded process by its incarnation and its exec-time run id, and finding every
process of a run. These tests drive those reads against a plain ``sleep`` child that
carries a run id, so they run on a CI kernel without pidfd too.
"""

from __future__ import annotations

import dataclasses
import json
import os
import secrets
import select
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew import platform_compat
from kiro_crew.pod import detached
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.wait import default_timeout, wait_until

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="detached is Linux")

NAME = "rec"
VALID_RUN_ID = NAME + ":" + "0" * 32


@pytest.fixture
def cfg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> PodConfig:
    monkeypatch.setenv(detached.BACKEND_ENV, "auto")
    # A host not booted with systemd, the one host that runs detached pods.
    monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "not-booted")
    c = PodConfig.load()
    c.pods_dir.mkdir(parents=True, exist_ok=True)
    return c


def _run_id(name: str = NAME) -> str:
    return f"{name}:{secrets.token_hex(16)}"


@pytest.fixture
def child(tmp_path: Path) -> Iterator[tuple[subprocess.Popen[bytes], str]]:
    """A ``sleep`` that carries a run id and names a path under *tmp_path* in its argv."""
    run_id = _run_id()
    env = _child_env(run_id)
    marker = tmp_path / "home" / "marker"
    with unblocked_signals():
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)", str(marker)], env=env
        )
    try:
        # Its exec goes on for a moment after ``Popen`` returns, with no environment to read.
        wait_until(lambda: detached._environ_carries(proc.pid, run_id))
        yield proc, run_id
    finally:
        proc.kill()
        proc.wait()


def _child_env(run_id: str) -> dict[str, str]:
    """A small environment, so the backend's bounded environ read always reaches the id."""
    return {"PATH": os.environ.get("PATH", ""), detached.RUN_ID_ENV: run_id}


class _ModuleProxy:
    """A module with some names replaced, bound into ``detached`` only."""

    def __init__(self, module: object, **names: object) -> None:
        self._module = module
        self.__dict__.update(names)

    def __getattr__(self, name: str) -> object:
        return getattr(self._module, name)


def _signals_to(monkeypatch: pytest.MonkeyPatch, proc: subprocess.Popen[bytes]) -> list[int]:
    """Replace the pinned signal senders (pidfd) with ones that reach *proc* only.

    The sender checks the pid and start id the backend passes, as the pinned one does,
    and records each signal, so the tests run on a kernel without pidfd.
    """
    start_id = platform_compat.get_process_start_id(proc.pid)
    sent: list[int] = []

    def signal_pid_pinned(pid: int, start: str, sig: int) -> bool:
        assert (pid, start) == (proc.pid, start_id)
        sent.append(sig)
        proc.send_signal(sig)
        return True

    def terminate_pids_pinned(pids: list[tuple[int, str]], grace_secs: float) -> None:
        for pid, start in pids:
            signal_pid_pinned(pid, start, signal.SIGKILL)

    monkeypatch.setattr(
        detached,
        "platform_compat",
        _ModuleProxy(
            platform_compat,
            signal_pid_pinned=signal_pid_pinned,
            terminate_pids_pinned=terminate_pids_pinned,
        ),
    )
    return sent


def _write(cfg: PodConfig, name: str, data: object) -> None:
    detached.record_path(cfg, name).write_text(
        data if isinstance(data, str) else json.dumps(data), encoding="utf-8"
    )


def _record_of(proc: subprocess.Popen[bytes], run_id: str, name: str = NAME) -> dict:
    return {
        "version": 1,
        "name": name,
        "pid": proc.pid,
        "start_id": platform_compat.get_process_start_id(proc.pid),
        "incarnation": platform_compat.process_incarnation_id(proc.pid),
        "run_id": run_id,
    }


# --- the run record ------------------------------------------------------------------


class TestReadRecord:
    def test_no_file_is_no_record(self, cfg: PodConfig) -> None:
        assert detached.read_record(cfg, NAME) is None

    def test_a_valid_record_reads_back(self, cfg: PodConfig) -> None:
        run_id = _run_id()
        _write(
            cfg,
            NAME,
            {"name": NAME, "pid": 4242, "start_id": "1", "incarnation": "x", "run_id": run_id},
        )
        assert detached.read_record(cfg, NAME) == detached.RunRecord(4242, "1", "x", run_id)

    @pytest.mark.parametrize(
        "data, why",
        [
            ("{not json", "not a run record"),
            ("[]", "not a run record"),
            ({"name": "other", "pid": 4242}, "it names another pod"),
            ({"name": NAME, "pid": 4242}, "not a run record"),
            (
                {
                    "name": NAME,
                    "pid": 1,
                    "start_id": "1",
                    "incarnation": "x",
                    "run_id": VALID_RUN_ID,
                },
                "not a run record",
            ),
            (
                {
                    "name": NAME,
                    "pid": 4242,
                    "start_id": "",
                    "incarnation": "x",
                    "run_id": VALID_RUN_ID,
                },
                "not a run record",
            ),
            (
                {
                    "name": NAME,
                    "pid": 4242,
                    "start_id": "1",
                    "incarnation": "x",
                    "run_id": "other:" + "0" * 32,
                },
                "not a run record",
            ),
            (
                {
                    "name": NAME,
                    "pid": 4242,
                    "start_id": "1",
                    "incarnation": "x",
                    "run_id": NAME + ":ab",
                },
                "not a run record",
            ),
        ],
    )
    def test_a_bad_record_is_unreadable_never_absent(
        self, cfg: PodConfig, data: object, why: str
    ) -> None:
        _write(cfg, NAME, data)
        with pytest.raises(rt.PodError, match=why) as refused:
            detached.read_record(cfg, NAME)
        assert "Delete the file only once no process of that pod is left" in str(refused.value)

    def test_a_record_that_cannot_be_opened_is_unreadable(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*_a: object, **_k: object) -> str:
            raise PermissionError("denied")

        monkeypatch.setattr(detached.pinned_fs, "read_file_pinned", refuse)
        with pytest.raises(rt.PodError, match="denied"):
            detached.read_record(cfg, NAME)
        assert detached.unit_state(cfg, NAME) == ("unknown", 0)
        assert detached.process_state(cfg, NAME) == detached.PROCESS_UNKNOWN


# --- the leader and the run's processes ------------------------------------------------


class TestIdentity:
    def test_the_recorded_child_is_the_live_leader(
        self, cfg: PodConfig, child: tuple[subprocess.Popen[bytes], str]
    ) -> None:
        proc, run_id = child
        _write(cfg, NAME, _record_of(proc, run_id))
        assert detached.is_active(cfg, NAME) is True
        assert detached.main_pid(cfg, NAME) == proc.pid
        assert detached.unit_state(cfg, NAME) == ("active", 0)
        assert detached.process_state(cfg, NAME) == detached.PROCESS_RUNNING
        assert detached.active_names(cfg) == {NAME}

    def test_another_incarnation_or_run_id_is_not_the_leader(
        self, cfg: PodConfig, child: tuple[subprocess.Popen[bytes], str]
    ) -> None:
        proc, run_id = child
        record = _record_of(proc, run_id)
        _write(cfg, NAME, {**record, "incarnation": "not-this-one"})
        assert detached.is_active(cfg, NAME) is False
        assert detached.main_pid(cfg, NAME) is None
        assert detached.unit_state(cfg, NAME) == ("failed", 0)
        assert detached.process_state(cfg, NAME) == detached.PROCESS_DIED
        _write(cfg, NAME, {**record, "run_id": _run_id()})
        assert detached.is_active(cfg, NAME) is False

    def test_no_record_reads_as_inactive(self, cfg: PodConfig) -> None:
        assert detached.unit_state(cfg, NAME) == ("inactive", 0)
        assert detached.process_state(cfg, NAME) == detached.PROCESS_NONE
        assert detached.main_pid(cfg, NAME) is None

    def test_the_run_id_is_read_from_the_exec_environment(
        self, child: tuple[subprocess.Popen[bytes], str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proc, run_id = child
        assert detached._environ_carries(proc.pid, run_id) is True
        assert detached._environ_carries(proc.pid, _run_id()) is False
        monkeypatch.setattr(detached, "_ENVIRON_MAX_BYTES", 1)
        assert detached._environ_carries(proc.pid, run_id) is None  # past the bound: unread

    def test_an_unreadable_environment_is_none_not_false(self) -> None:
        assert detached._environ_carries(2**22 + 7, _run_id()) is None

    def test_a_leader_in_its_exec_is_read_again_not_dropped(
        self,
        cfg: PodConfig,
        child: tuple[subprocess.Popen[bytes], str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The boot becomes the gateway by an exec, in which the kernel shows an empty
        environment: that is no other run's, so the pod is still this one."""
        proc, run_id = child
        _write(cfg, NAME, _record_of(proc, run_id))
        in_its_exec = [b"", b""]
        real = detached.bounded_read
        monkeypatch.setattr(
            detached,
            "bounded_read",
            lambda fh, size: in_its_exec.pop() if in_its_exec else real(fh, size),
        )
        assert detached.main_pid(cfg, NAME) == proc.pid
        assert in_its_exec == []

    def test_a_live_leader_whose_environment_stays_unreadable_is_refused_not_dropped(
        self,
        cfg: PodConfig,
        child: tuple[subprocess.Popen[bytes], str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Alive as recorded, unreadable past the grace: "cannot tell", so nothing changes."""
        proc, run_id = child
        _write(cfg, NAME, _record_of(proc, run_id))
        monkeypatch.setattr(detached, "_environ_carries", lambda _pid, _run: None)
        monkeypatch.setattr(detached, "_SWEEP_GRACE_SECS", 0.3)  # flake-ok: the bound under test

        with pytest.raises(rt.PodError, match=detached.IDENTITY_UNREADABLE):
            detached.is_active(cfg, NAME)
        assert detached.unit_state(cfg, NAME) == ("unknown", 0)
        done = detached.stop(cfg, NAME)

        assert done.returncode != 0 and detached.IDENTITY_UNREADABLE in done.stderr
        assert detached.record_path(cfg, NAME).exists()
        assert proc.poll() is None

    def test_a_process_state_that_cannot_be_read_is_not_read_as_gone(
        self,
        cfg: PodConfig,
        child: tuple[subprocess.Popen[bytes], str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An unreadable stat of a pid that still exists proves neither alive nor gone."""
        proc, run_id = child
        _write(cfg, NAME, _record_of(proc, run_id))
        monkeypatch.setattr(detached.platform_compat, "process_incarnation_id", lambda _pid: None)
        monkeypatch.setattr(detached, "_SWEEP_GRACE_SECS", 0.3)  # flake-ok: the bound under test

        done = detached.stop(cfg, NAME)

        assert done.returncode != 0 and detached.IDENTITY_UNREADABLE in done.stderr
        assert detached.record_path(cfg, NAME).exists()
        assert proc.poll() is None
        record = detached.read_record(cfg, NAME)
        assert record is not None
        real_getuid = os.getuid
        monkeypatch.setattr(detached.os, "getuid", lambda: real_getuid() + 1)
        assert detached._gone(record) is True  # another user's pid is not the pod's

    def test_a_start_over_an_unreadable_live_run_refuses_and_keeps_it(
        self,
        cfg: PodConfig,
        child: tuple[subprocess.Popen[bytes], str],
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        proc, run_id = child
        checkout = tmp_path / "checkout"
        (checkout / detached.DETACHED_BOOT_FILE).parent.mkdir(parents=True)
        (checkout / detached.DETACHED_BOOT_FILE).write_text("")
        rt.pin_checkout(cfg, NAME, checkout)
        _write(cfg, NAME, _record_of(proc, run_id))
        monkeypatch.setattr(detached, "_environ_carries", lambda _pid, _run: None)
        monkeypatch.setattr(detached, "_SWEEP_GRACE_SECS", 0.3)  # flake-ok: the bound under test
        monkeypatch.setattr(detached, "_spawn", lambda *_a, **_k: pytest.fail("no new run"))

        done = detached.start(cfg, NAME)

        assert done.returncode != 0 and detached.IDENTITY_UNREADABLE in done.stderr
        assert detached.record_path(cfg, NAME).exists()
        assert proc.poll() is None

    def test_an_unreadable_leader_that_then_exits_reads_as_gone(
        self,
        cfg: PodConfig,
        child: tuple[subprocess.Popen[bytes], str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An exiting process loses its environment before it is a zombie: wait, not refuse."""
        proc, run_id = child
        data = _record_of(proc, run_id)
        record = detached.RunRecord(
            pid=data["pid"],
            start_id=data["start_id"],
            incarnation=data["incarnation"],
            run_id=run_id,
        )
        monkeypatch.setattr(detached, "_environ_carries", lambda _pid, _run: None)
        reads: list[int] = []
        real_gone = detached._gone

        def gone(rec: detached.RunRecord) -> bool:
            reads.append(1)
            if len(reads) == 3:
                proc.kill()
                proc.wait()
            return real_gone(rec)

        monkeypatch.setattr(detached, "_gone", gone)

        assert detached._leader(record) is False
        assert len(reads) >= 3

    def test_the_argv_names_the_pods_home(
        self, tmp_path: Path, child: tuple[subprocess.Popen[bytes], str]
    ) -> None:
        proc, _run = child
        assert detached._argv_names_home(proc.pid, tmp_path / "home") is True
        assert detached._argv_names_home(proc.pid, tmp_path / "hom") is False
        assert detached._argv_names_home(proc.pid, None) is False
        assert detached._argv_names_home(2**22 + 7, tmp_path / "home") is False

    def test_the_carriers_are_the_runs_processes(
        self,
        tmp_path: Path,
        child: tuple[subprocess.Popen[bytes], str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        proc, run_id = child
        start_id = platform_compat.get_process_start_id(proc.pid)
        assert detached._carriers(run_id) == [(proc.pid, start_id)]
        assert detached._carriers(_run_id()) == []
        # A process whose environment cannot be read is reported only when its command
        # line names a path in the pod's home.
        assert detached._carriers(run_id, tmp_path / "home", unreadable=True) == []
        monkeypatch.setattr(
            detached,
            "_environ_carries",
            lambda pid, rid: None if pid == proc.pid else False,
        )
        assert detached._carriers(run_id, tmp_path / "home", unreadable=True) == [
            (proc.pid, start_id)
        ]
        assert detached._carriers(run_id, tmp_path / "elsewhere", unreadable=True) == []

    def test_no_proc_listing_is_a_refusal_never_no_carriers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(_path: str) -> list[str]:
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(detached, "os", _ModuleProxy(os, listdir=refuse))
        with pytest.raises(rt.PodError, match="process list in /proc cannot be read"):
            detached._carriers(_run_id())


# --- listing the pods that run ----------------------------------------------------------


class TestActiveNames:
    def test_no_records_directory_is_no_pods(self, cfg: PodConfig, tmp_path: Path) -> None:
        assert (
            detached.active_names(dataclasses.replace(cfg, pods_dir=tmp_path / "absent")) == set()
        )

    def test_an_unlistable_records_directory_refuses(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(_path: object) -> list[str]:
            raise PermissionError("denied")

        monkeypatch.setattr(detached, "os", _ModuleProxy(os, listdir=refuse))
        with pytest.raises(rt.PodError, match="cannot list pod run records"):
            detached.active_names(cfg)

    def test_other_files_and_bad_names_are_skipped(
        self, cfg: PodConfig, child: tuple[subprocess.Popen[bytes], str]
    ) -> None:
        proc, run_id = child
        _write(cfg, NAME, _record_of(proc, run_id))
        (cfg.pods_dir / "unrelated.txt").write_text("x", encoding="utf-8")
        (cfg.pods_dir / f"{cfg.unit_prefix}.Bad Name{detached._RECORD_SUFFIX}").write_text(
            "{}", encoding="utf-8"
        )
        dead = _run_id("gone")
        _write(
            cfg,
            "gone",
            {"name": "gone", "pid": 2**22 + 7, "start_id": "1", "incarnation": "x", "run_id": dead},
        )
        assert detached.active_names(cfg) == {NAME}


# --- stop -------------------------------------------------------------------------------


class TestStop:
    def test_stop_ends_the_recorded_run_and_drops_its_record(
        self,
        cfg: PodConfig,
        child: tuple[subprocess.Popen[bytes], str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        proc, run_id = child
        sent = _signals_to(monkeypatch, proc)
        monkeypatch.setattr(detached, "POD_STOP_TIMEOUT_SECS", default_timeout())
        _write(cfg, NAME, _record_of(proc, run_id))
        done = detached.stop(cfg, NAME)
        assert done.returncode == 0, done.stderr
        assert sent == [signal.SIGTERM]
        assert proc.wait(timeout=default_timeout()) == -signal.SIGTERM
        assert not detached.record_path(cfg, NAME).exists()

    def test_a_run_that_ignores_sigterm_is_killed(
        self, cfg: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run_id = _run_id()
        with unblocked_signals():
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
                    " sys.stdout.write('ready\\n'); sys.stdout.flush(); time.sleep(120)",
                ],
                env=_child_env(run_id),
                stdout=subprocess.PIPE,
            )
        try:
            assert proc.stdout is not None
            ready, _w, _x = select.select([proc.stdout], [], [], default_timeout())
            assert ready and proc.stdout.readline() == b"ready\n"
            sent = _signals_to(monkeypatch, proc)
            monkeypatch.setattr(
                detached, "POD_STOP_TIMEOUT_SECS", 0.3
            )  # flake-ok: the budget must run out so the kill path runs
            _write(cfg, NAME, _record_of(proc, run_id))
            assert detached.stop(cfg, NAME).returncode == 0
            assert sent == [signal.SIGTERM, signal.SIGKILL]
            assert proc.wait(timeout=default_timeout()) == -signal.SIGKILL
        finally:
            proc.kill()
            proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()

    def test_a_process_list_that_cannot_be_read_keeps_the_record(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A gateway gone with its helpers unknown: the record they are found by stays."""
        _write(
            cfg,
            NAME,
            {"name": NAME, "pid": 4242, "start_id": "1", "incarnation": "x", "run_id": _run_id()},
        )
        monkeypatch.setattr(detached, "_leader", lambda record: False)

        def refuse(_path: str) -> list[str]:
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(detached, "os", _ModuleProxy(os, listdir=refuse))
        refused = detached.stop(cfg, NAME)
        assert refused.returncode != 0
        assert "process list in /proc cannot be read" in refused.stderr
        assert detached.record_path(cfg, NAME).exists()

    def test_no_record_is_nothing_to_stop(self, cfg: PodConfig) -> None:
        assert detached.stop(cfg, NAME).returncode == 0

    def test_an_unreadable_record_is_not_stopped_or_dropped(self, cfg: PodConfig) -> None:
        _write(cfg, NAME, "{not json")
        refused = detached.stop(cfg, NAME)
        assert refused.returncode != 0
        assert "not a run record" in refused.stderr
        assert detached.record_path(cfg, NAME).exists()

    def test_survivors_keep_the_record_and_are_named(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write(
            cfg,
            NAME,
            {"name": NAME, "pid": 4242, "start_id": "1", "incarnation": "x", "run_id": _run_id()},
        )
        monkeypatch.setattr(detached, "_stop_run", lambda record, home: [(4242, "1"), (4243, "2")])
        refused = detached.stop(cfg, NAME)
        assert refused.returncode != 0
        assert "2 process(es) of pod 'rec' are still running (pid 4242, 4243)" in refused.stderr
        assert detached.record_path(cfg, NAME).exists()

    def test_a_killed_process_that_is_still_ending_is_not_a_survivor(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SIGKILL returns before the process is gone, and later on a busy host."""
        run_id = _run_id()
        _write(
            cfg,
            NAME,
            {"name": NAME, "pid": 4242, "start_id": "1", "incarnation": "x", "run_id": run_id},
        )
        monkeypatch.setattr(detached, "_leader", lambda record: False)
        killed: list[tuple[int, str]] = []
        reads_until_gone = [2]

        def carriers(
            _run: str, _home: Path | None = None, *, unreadable: bool = False
        ) -> list[tuple[int, str]]:
            if unreadable:
                return []
            if killed:
                reads_until_gone[0] -= 1
            return [(4243, "2")] if reads_until_gone[0] >= 0 else []

        def terminate(pids: list[tuple[int, str]], grace_secs: float) -> None:
            killed.extend(pids)

        monkeypatch.setattr(detached, "_carriers", carriers)
        monkeypatch.setattr(
            detached,
            "platform_compat",
            _ModuleProxy(platform_compat, terminate_pids_pinned=terminate),
        )
        done = detached.stop(cfg, NAME)
        assert (done.returncode, done.stderr) == (0, "")
        assert killed == [(4243, "2")]
        assert not detached.record_path(cfg, NAME).exists()

    def test_a_record_that_cannot_be_removed_says_so(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write(
            cfg,
            NAME,
            {"name": NAME, "pid": 4242, "start_id": "1", "incarnation": "x", "run_id": _run_id()},
        )
        monkeypatch.setattr(detached, "_stop_run", lambda record, home: [])

        def refuse(*_a: object, **_k: object) -> None:
            raise PermissionError("denied")

        monkeypatch.setattr(detached.pinned_fs, "unlink_pinned", refuse)
        refused = detached.stop(cfg, NAME)
        assert refused.returncode != 0
        assert "stopped, but its run record could not be removed" in refused.stderr


# --- the boot's output ------------------------------------------------------------------


def _module_dup2(monkeypatch: pytest.MonkeyPatch, dup2: object) -> None:
    monkeypatch.setattr(detached, "os", _ModuleProxy(os, dup2=dup2))


class TestAttachInProcess:
    """``attach_gateway_output`` without moving this process's own fds 1 and 2.

    The subprocess tests in ``test_pod_detached.py`` prove the real redirect; these
    replace ``os.dup2`` as the module sees it (pytest's own capture uses the real one),
    so every branch also runs in the measured process.
    """

    @pytest.fixture
    def dups(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
        calls: list[tuple[int, int]] = []
        _module_dup2(monkeypatch, lambda fd, to: calls.append((fd, to)))
        return calls

    def test_a_regular_log_takes_both_streams_and_the_run_id(
        self,
        tmp_path: Path,
        dups: list[tuple[int, int]],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv(detached.RUN_ID_ENV, "rec:" + "a" * 32)
        env: dict[str, str] = {}
        detached.attach_gateway_output(tmp_path, env)
        assert env == {detached.RUN_ID_ENV: "rec:" + "a" * 32}
        assert [to for _fd, to in dups] == [1, 2]
        assert (tmp_path / "gateway.log").is_file()
        assert "gateway output goes to" in capsys.readouterr().out

    def test_a_missing_home_keeps_the_boot_log(
        self, tmp_path: Path, dups: list[tuple[int, int]], capsys: pytest.CaptureFixture[str]
    ) -> None:
        detached.attach_gateway_output(tmp_path / "absent", {})
        assert dups == []
        assert "gateway output stays in the boot log" in capsys.readouterr().out

    def test_a_fifo_with_a_reader_is_not_a_log(
        self, tmp_path: Path, dups: list[tuple[int, int]], capsys: pytest.CaptureFixture[str]
    ) -> None:
        fifo = tmp_path / "gateway.log"
        os.mkfifo(fifo)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        try:
            detached.attach_gateway_output(tmp_path, {})
        finally:
            os.close(reader)
        assert dups == []
        assert "is not a regular file" in capsys.readouterr().out

    def test_a_failed_redirect_keeps_the_boot_log(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        def refuse(_fd: int, _to: int) -> None:
            raise OSError("EBADF")

        _module_dup2(monkeypatch, refuse)
        detached.attach_gateway_output(tmp_path, {})
        assert "could not send output to" in capsys.readouterr().out
