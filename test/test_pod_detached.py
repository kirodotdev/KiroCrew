"""The detached pod backend: Linux pods on a host with no ``systemd --user``.

Backend choice, the record a start writes, stop by identity, the sweep of the run's
processes, bounded logs and the words that say what is not enforced. The lifecycle
tests start a small fake gateway (a Python script at the checkout's venv binary
path), never a real pod or service. The floor pins ``KIROCREW_POD_BACKEND=systemd``;
these tests set it back.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import _process_group_supervisor, platform_compat, sandbox_launch_mark
from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import detached
from kiro_crew.pod import provision as prov
from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import runtime_lifecycle as rt_lifecycle
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.wait import default_timeout, wait_until

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="detached is Linux")
needs_pidfd = pytest.mark.skipif(
    not _process_group_supervisor.can_reap(), reason="needs a kernel with pidfd"
)


@pytest.fixture
def cfg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> PodConfig:
    # A host not booted with systemd, the one host that runs detached pods; ``auto``
    # undoes the floor's ``systemd``.
    monkeypatch.setenv(detached.BACKEND_ENV, "auto")
    monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "not-booted")
    return PodConfig.load()


# --- backend choice ------------------------------------------------------------------


@linux_only
class TestSelection:
    def test_the_opt_out_wins_and_nothing_opts_a_systemd_host_in(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No host carries pods of both kinds: only the boot selects detached pods."""
        monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "absent")
        monkeypatch.setenv(detached.BACKEND_ENV, "systemd")
        assert detached.selected() is False
        (tmp_path / "booted").mkdir()
        monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "booted")
        monkeypatch.setenv(detached.BACKEND_ENV, "detached")
        assert detached.selected() is False

    def test_auto_takes_detached_only_on_a_host_not_booted_with_systemd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(detached.BACKEND_ENV, "auto")
        monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "absent")
        assert detached.selected() is True
        (tmp_path / "booted").mkdir()
        monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "booted")
        assert detached.selected() is False

    def test_a_systemd_host_whose_bus_is_unreachable_keeps_the_systemd_refusal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A user manager that is merely down never silently drops the limits."""
        (tmp_path / "booted").mkdir()
        monkeypatch.delenv(detached.BACKEND_ENV, raising=False)
        monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "booted")
        monkeypatch.setattr(rt, "IS_MACOS", False)
        monkeypatch.setattr(rt, "IS_WINDOWS", False)
        monkeypatch.setattr(rt, "has_session_bus", lambda: False)
        monkeypatch.setattr(rt, "user_manager_unit", lambda uid: "user@.service")
        monkeypatch.setattr(rt.shutil, "which", lambda name: "/usr/bin/systemctl")
        monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
        monkeypatch.setattr(detached, "require_backend", _must_not_run)
        with pytest.raises(rt.PodBackendAbsent) as refused:
            rt.require_backend()
        assert "loginctl enable-linger" in str(refused.value)
        assert "KIROCREW_POD_BACKEND" not in str(refused.value)
        assert rt.uses_systemd() is True

    def test_an_unknown_value_warns_once_and_reads_as_auto(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv(detached.BACKEND_ENV, "detatched")
        monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path)
        caplog.set_level("WARNING", logger=detached.logger.name)
        for _ in range(5):
            assert detached.selected() is False
        assert caplog.text.count("not auto or systemd") == 1

    def test_off_linux_it_is_never_selected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(detached.BACKEND_ENV, "auto")
        monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "absent")
        monkeypatch.setattr(rt, "IS_LINUX", False)
        assert detached.selected() is False

    def test_a_systemd_host_never_reaches_the_detached_backend(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "booted").mkdir()
        monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "booted")
        monkeypatch.setenv(detached.BACKEND_ENV, "auto")
        monkeypatch.setattr(rt, "IS_MACOS", False)
        monkeypatch.setattr(rt, "IS_WINDOWS", False)
        for fn in ("is_active", "main_pid", "unit_state", "journal_mark", "active_names"):
            monkeypatch.setattr(detached, fn, _must_not_run)
        calls: list[tuple[str, ...]] = []

        def fake_systemctl(*args: str, timeout: int = 15) -> subprocess.CompletedProcess:
            calls.append(args)
            return subprocess.CompletedProcess(args=[], returncode=3, stdout="MainPID=0\n")

        monkeypatch.setattr(rt, "systemctl", fake_systemctl)
        c = PodConfig.load()
        assert rt.is_active(c, "wt") is False
        assert rt.main_pid(c, "wt") is None
        assert calls[0][0] == "is-active"
        assert "journal_since_usec" in rt.journal_mark(c, "wt")
        assert read_json.backend_limits() == {}


def _must_not_run(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("the detached backend was consulted on a systemd host")


@linux_only
class TestRefusals:
    def test_no_pidfd_refuses_naming_the_kernel(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_process_group_supervisor, "can_reap", lambda: False)
        with pytest.raises(rt.PodBackendAbsent, match="pidfd"):
            rt.require_backend()

    @needs_pidfd
    def test_a_host_that_refuses_pidfd_signals_starts_no_pod(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``pidfd_open`` alone passing would let `pod up` start a pod `pod down` cannot stop."""
        assert detached._can_signal_by_pidfd()

        def refuse(_fd: int, _sig: int) -> None:
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(_process_group_supervisor, "_pidfd_send_signal", refuse)
        with pytest.raises(rt.PodBackendAbsent, match="pidfd_send_signal"):
            detached.require_backend()

    @needs_pidfd
    def test_up_inside_the_sandbox_is_refused_before_anything_starts(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sandbox_launch_mark, "launched_in_sandbox", lambda: True)
        monkeypatch.setattr(detached, "_spawn", _must_not_run)
        with pytest.raises(rt.PodError, match="from a host shell"):
            pod_cli._require_up_user_bus("wt")
        cp = detached.start(cfg, "wt")
        assert cp.returncode == 1 and "sandbox" in cp.stderr

    def test_a_checkout_older_than_detached_pods_is_refused_before_anything_starts(
        self, cfg: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Its boot neither waits for the start gate nor retires an unreaped gateway's record."""
        checkout = tmp_path / "old-checkout"
        binary = prov.venv_bin(checkout)
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        rt.pin_checkout(cfg, "wt", checkout)
        monkeypatch.setattr(detached, "_spawn", _must_not_run)
        monkeypatch.setattr(detached, "_stop_run", _must_not_run)
        cp = detached.start(cfg, "wt")
        assert cp.returncode == 1 and "predates detached pods" in cp.stderr
        assert detached.read_record(cfg, "wt") is None
        # A restart onto such a checkout refuses before its halt, so the pod keeps running.
        monkeypatch.setattr(detached, "selected", lambda: True)
        monkeypatch.setattr(rt_lifecycle, "halt_pod", _must_not_run)
        cp = rt_lifecycle.restart_pod(cfg, "wt")
        assert cp.returncode == 1 and "Nothing was stopped" in cp.stderr

    def test_a_restart_onto_a_checkout_without_its_venv_refuses_before_the_halt(
        self, cfg: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A checkout whose venv entry point is gone cannot boot, so the pod keeps running."""
        checkout = tmp_path / "new-checkout"
        (checkout / detached.DETACHED_BOOT_FILE).parent.mkdir(parents=True)
        (checkout / detached.DETACHED_BOOT_FILE).write_text("")
        rt.pin_checkout(cfg, "wt", checkout)
        assert "has no runnable" in detached.boot_refusal("wt", str(checkout))
        monkeypatch.setattr(detached, "selected", lambda: True)
        monkeypatch.setattr(rt_lifecycle, "halt_pod", _must_not_run)
        cp = rt_lifecycle.restart_pod(cfg, "wt")
        assert cp.returncode == 1 and "has no runnable" in cp.stderr
        assert "Nothing was stopped" in cp.stderr
        binary = prov.venv_bin(checkout)
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o700)
        assert "no built dashboard" in detached.boot_refusal("wt", str(checkout))
        prov.dist_dir(checkout).mkdir(parents=True)
        assert detached.boot_refusal("wt", str(checkout)) == ""

    def test_inside_the_sandbox_identity_reads_refuse_rather_than_read_down(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The sandbox cannot read a pod's environ, so "not running" would be a guess."""
        cfg.make_owner_only_pods_dir()
        detached.record_path(cfg, "wt").write_text(
            json.dumps(
                {
                    "name": "wt",
                    "pid": os.getpid(),
                    "start_id": "1",
                    "incarnation": "1:x",
                    "run_id": "wt:" + "e" * 32,
                }
            )
        )
        monkeypatch.setattr(sandbox_launch_mark, "launched_in_sandbox", lambda: True)
        for read in (rt.is_active, rt.main_pid):
            with pytest.raises(rt.PodError, match="cannot read a detached"):
                read(cfg, "wt")
        with pytest.raises(rt.PodError, match="cannot read a detached"):
            rt.active_names(cfg)
        assert rt.unit_state(cfg, "wt") == ("unknown", 0)
        cp = detached.stop(cfg, "wt")
        assert cp.returncode == 1 and "ctx.pods.cli" in cp.stderr
        assert detached.record_path(cfg, "wt").exists(), "a refused stop keeps the record"

    def test_the_systemd_remedies_offer_no_detached_opt_in(self) -> None:
        """A host booted with systemd keeps its own refusal: nothing opts it into detached."""
        assert "KIROCREW_POD_BACKEND" not in rt._no_user_manager_remedy()

    @needs_pidfd
    def test_install_writes_nothing(self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(rt.unit_mod, "install_unit", _must_not_run)
        message, reload_cp = rt.install_backend(cfg)
        assert reload_cp is None and "nothing to install" in message


# --- what is not enforced --------------------------------------------------------------


@linux_only
def test_status_json_says_what_is_not_enforced(
    cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        pod_cli._status(cfg, argparse.Namespace(name="wt", json=True))
    doc = json.loads(out.getvalue())
    assert doc["backend"] == "detached"
    assert doc["not_enforced"] == ["memory", "cpu", "tasks", "restart"]
    assert doc["status"] == "down"
    assert doc["unit"] == str(detached.record_path(cfg, "wt"))


@linux_only
def test_status_and_ls_json_carry_the_sign_in_and_the_backend(
    cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.pod import sign_in as pod_sign_in

    home = rt.pod_home(cfg, "wt")
    home.mkdir(parents=True)
    pod_sign_in.record_applied(home, "api_key")
    monkeypatch.setattr(rt, "active_names", lambda c: {"wt"})
    monkeypatch.setattr(rt, "health", lambda c, n, p, timeout=3: 0)
    for verb, ns in (
        (pod_cli._status, argparse.Namespace(name="wt", json=True)),
        (pod_cli._ls, argparse.Namespace(json=True)),
    ):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            verb(cfg, ns)
        doc = json.loads(out.getvalue())
        row = doc[0] if isinstance(doc, list) else doc
        assert row["sign_in"] == "api_key"
        assert row["backend"] == "detached"
        assert row["not_enforced"] == ["memory", "cpu", "tasks", "restart"]


@linux_only
@needs_pidfd
def test_status_takes_no_lock_for_a_name_with_no_pod(cfg: PodConfig) -> None:
    """The name lock is shared and never deleted, so a read-only verb must not make one."""
    with contextlib.redirect_stdout(io.StringIO()):
        pod_cli._status(cfg, argparse.Namespace(name="never-made", json=True))
        pod_cli._status(cfg, argparse.Namespace(name="never-made", json=False))
    made = sorted(p.name for p in cfg.pods_dir.glob("*")) if cfg.pods_dir.exists() else []
    assert made == []


@linux_only
def test_up_and_restart_print_the_limits_note(
    cfg: PodConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    pod_cli._limit_updates("wt", argparse.Namespace(memory=None, cpu=None))
    assert "not enforced" in capsys.readouterr().err


# --- logs ------------------------------------------------------------------------------


@linux_only
class TestLogs:
    def test_a_big_boot_log_is_moved_aside_at_the_next_start(self, tmp_path: Path) -> None:
        log = tmp_path / "pod.err.log"
        log.write_bytes(b"x" * (detached._LOG_ROTATE_BYTES + 1))
        os.close(detached._open_log(log))
        assert log.stat().st_size == 0
        assert (tmp_path / "pod.err.log.1").stat().st_size == detached._LOG_ROTATE_BYTES + 1

    def test_a_tail_reads_at_most_the_cap(self, cfg: PodConfig) -> None:
        home = cfg.home_dir("wt")
        home.mkdir(parents=True)
        line = b"y" * 99 + b"\n"
        (home / "gateway.log").write_bytes(line * 20000)  # about 2 MB
        text = detached._read_tail(home / "gateway.log", None, None)
        assert text is not None and len(text) <= detached._LOG_TAIL_BYTES
        assert len(rt.recent_journal(cfg, "wt", 30).splitlines()) <= 31

    def test_pod_logs_reads_only_the_last_256_kib(self, cfg: PodConfig) -> None:
        """Both `pod logs` forms read through the same capped tail."""
        home = cfg.home_dir("wt")
        home.mkdir(parents=True)
        old = b"OLD-LINE\n" * ((3 * detached._LOG_TAIL_BYTES) // 9)
        new = b"NEW-LINE\n" * (detached._LOG_TAIL_BYTES // 18)
        (home / "gateway.log").write_bytes(old + new)
        doc = read_json.logs(cfg, "wt", 1_000_000)
        assert "NEW-LINE" in doc["log"] and "OLD-LINE" in doc["log"]
        kept = doc["log"].split("== gateway.log ==\n", 1)[1]
        assert len(kept.encode()) <= detached._LOG_TAIL_BYTES
        assert kept.count("NEW-LINE") == len(new) // 9

    def test_a_link_at_a_log_name_is_never_read(self, cfg: PodConfig, tmp_path: Path) -> None:
        secret = tmp_path / "secret"
        secret.write_text("TOP-SECRET-VALUE\n")
        home = cfg.home_dir("wt")
        home.mkdir(parents=True)
        (home / "gateway.log").symlink_to(secret)
        assert "TOP-SECRET-VALUE" not in rt.recent_journal(cfg, "wt", 30)

    def test_since_keeps_an_earlier_start_out(self, cfg: PodConfig) -> None:
        out_log, _ = detached.log_paths(cfg, "wt")
        out_log.parent.mkdir(parents=True)
        out_log.write_text("FATAL: earlier start\n")
        mark = rt.journal_mark(cfg, "wt")
        with out_log.open("a") as fh:
            fh.write("this start\n")
        tail = rt.recent_journal(cfg, "wt", 30, since=mark)
        assert "this start" in tail and "earlier start" not in tail

    def test_a_rotated_gateway_log_is_read_whole(self, cfg: PodConfig) -> None:
        home = cfg.home_dir("wt")
        home.mkdir(parents=True)
        log = home / "gateway.log"
        log.write_text("old run " * 100 + "\n")
        mark = rt.journal_mark(cfg, "wt")
        log.rename(home / "gateway.log.1")  # rename-ok: a test file nothing else holds
        log.write_text("new run " * 200 + "\n")
        assert "new run" in rt.recent_journal(cfg, "wt", 30, since=mark)

    def test_boot_hands_the_run_id_on_and_attaches_the_log(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pod_helpers import _ready_worktree

        # A suite run inside a pod inherits its run id; the floor keeps it for pod down.
        monkeypatch.delenv(detached.RUN_ID_ENV, raising=False)
        monkeypatch.setenv(detached.BACKEND_ENV, "systemd")
        c = PodConfig.load()
        rt.pin_checkout(c, "wt", _ready_worktree(tmp_path, "wt"))
        monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
        monkeypatch.setattr(rt, "IS_WINDOWS", False)
        attached: list[Path] = []

        def fake_attach(home: Path, env: dict[str, str]) -> None:
            attached.append(home)
            env[detached.RUN_ID_ENV] = os.environ[detached.RUN_ID_ENV]

        monkeypatch.setattr(detached, "attach_gateway_output", fake_attach)
        seen: list[dict[str, str]] = []
        monkeypatch.setattr(os, "execve", lambda path, argv, e: seen.append(e))
        rt.boot(c, "wt")
        assert attached == [] and detached.RUN_ID_ENV not in seen[0]
        monkeypatch.setenv(detached.RUN_ID_ENV, "a" * 32)
        rt.boot(c, "wt")
        assert attached == [c.home_dir("wt")]
        assert seen[1][detached.RUN_ID_ENV] == "a" * 32

    def test_attach_points_both_streams_at_the_gateway_log(self, tmp_path: Path) -> None:
        """Run in a child interpreter: it rebinds the process's own stdout and stderr."""
        home = tmp_path / "home"
        home.mkdir()
        probe = textwrap.dedent(f"""
            import os, sys
            from pathlib import Path
            from kiro_crew.pod import detached
            env = {{}}
            detached.attach_gateway_output(Path({str(home)!r}), env)
            print("to-stdout", flush=True)
            print("to-stderr", file=sys.stderr, flush=True)
            assert env[detached.RUN_ID_ENV] == "b" * 32
            """)
        env = {**os.environ, detached.RUN_ID_ENV: "b" * 32}
        done = subprocess.run(
            [sys.executable, "-c", probe],
            env=env,
            capture_output=True,
            timeout=default_timeout(),
            encoding="utf-8",
        )
        assert done.returncode == 0, done.stderr
        log = (home / "gateway.log").read_text()
        assert "to-stdout" in log and "to-stderr" in log
        assert oct((home / "gateway.log").stat().st_mode & 0o777) == "0o600"

    def test_a_failed_redirect_never_fails_the_boot(self, tmp_path: Path) -> None:
        """The boot has written the pod's sign-in before this runs: it must not raise."""
        home = tmp_path / "home"
        home.mkdir()
        probe = textwrap.dedent(f"""
            import os
            from pathlib import Path
            from kiro_crew.pod import detached
            def refuse(*_args):
                raise OSError(9, "Bad file descriptor")
            os.dup2 = refuse
            env = {{}}
            detached.attach_gateway_output(Path({str(home)!r}), env)
            assert env[detached.RUN_ID_ENV] == "c" * 32
            """)
        env = {**os.environ, detached.RUN_ID_ENV: "c" * 32}
        done = subprocess.run(
            [sys.executable, "-c", probe],
            env=env,
            capture_output=True,
            timeout=default_timeout(),
            encoding="utf-8",
        )
        assert done.returncode == 0, done.stderr
        assert "stays in the boot log" in done.stdout

    @staticmethod
    def _attach_in_child(home: Path) -> subprocess.CompletedProcess[str]:
        probe = textwrap.dedent(f"""
            from pathlib import Path
            from kiro_crew.pod import detached
            detached.attach_gateway_output(Path({str(home)!r}), {{}})
            print("after-attach", flush=True)
            """)
        return subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            timeout=default_timeout(),
            encoding="utf-8",
        )

    def test_a_log_that_is_not_a_regular_file_says_the_output_stays(self, tmp_path: Path) -> None:
        """A FIFO with a reader opens, is not redirected to, and the boot log says so."""
        home = tmp_path / "home"
        home.mkdir()
        os.mkfifo(home / "gateway.log", 0o600)
        reader = os.open(home / "gateway.log", os.O_RDONLY | os.O_NONBLOCK)
        try:
            done = self._attach_in_child(home)
        finally:
            os.close(reader)
        assert done.returncode == 0, done.stderr
        assert "is not a regular file; gateway output stays in the boot log" in done.stdout
        assert "gateway output goes to" not in done.stdout
        assert "after-attach" in done.stdout

    def test_a_fifo_with_no_reader_never_holds_the_boot(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        home.mkdir()
        os.mkfifo(home / "gateway.log", 0o600)
        done = self._attach_in_child(home)
        assert done.returncode == 0, done.stderr
        assert "could not open" in done.stdout
        assert "gateway output stays in the boot log" in done.stdout
        assert "after-attach" in done.stdout

    def test_a_fifo_at_a_boot_log_is_refused_without_a_wait(self, cfg: PodConfig) -> None:
        out_log, _ = detached.log_paths(cfg, "wt")
        out_log.parent.mkdir(parents=True)
        os.mkfifo(out_log, 0o600)
        with pytest.raises(OSError):
            detached._open_log(out_log)

    def test_a_linked_artifact_directory_is_never_written(
        self, cfg: PodConfig, tmp_path: Path
    ) -> None:
        other = tmp_path / "other"
        other.mkdir()
        (other / "pod.out.log").write_bytes(b"x" * (detached._LOG_ROTATE_BYTES + 1))
        out_log, _ = detached.log_paths(cfg, "wt")
        out_log.parent.parent.mkdir(parents=True, exist_ok=True)
        out_log.parent.symlink_to(other, target_is_directory=True)
        with pytest.raises(OSError):
            detached._open_log(out_log)
        assert sorted(p.name for p in other.iterdir()) == ["pod.out.log"]

    def test_a_linked_pod_directory_is_never_read(self, cfg: PodConfig, tmp_path: Path) -> None:
        other = tmp_path / "other"
        other.mkdir()
        (other / "gateway.log").write_text("TOP-SECRET-VALUE\n")
        home = cfg.home_dir("wt")
        home.parent.mkdir(parents=True, exist_ok=True)
        home.symlink_to(other, target_is_directory=True)
        assert "TOP-SECRET-VALUE" not in rt.recent_journal(cfg, "wt", 30)


class TestStartGate:
    """``pod _run`` boots only once the starter has written the run record."""

    def test_a_boot_no_detached_starter_made_is_open(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(detached.START_GATE_ENV, raising=False)
        assert detached.start_gate_open() is True

    def test_the_go_opens_it_and_the_gateway_never_sees_the_gate(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        r, w = os.pipe()
        os.write(w, b"1")
        os.close(w)
        monkeypatch.setenv(detached.START_GATE_ENV, str(r))
        assert detached.start_gate_open() is True
        assert detached.START_GATE_ENV not in os.environ

    def test_a_starter_gone_before_the_record_keeps_the_pod_from_booting(
        self, cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        r, w = os.pipe()
        os.close(w)
        monkeypatch.setenv(detached.START_GATE_ENV, str(r))
        monkeypatch.setattr(rt, "boot", _must_not_run)
        with pytest.raises(SystemExit) as ended:
            pod_cli._run_internal(cfg, argparse.Namespace(name="wt"))
        assert ended.value.code == 1


# --- lifecycle against a fake gateway --------------------------------------------------

_FAKE_GATEWAY = """\
#!{python}
import os, signal, subprocess, sys, time
STATE = {state!r}
if os.path.exists(os.path.join(STATE, "exit-now")):
    print("FATAL: fake boot failure", flush=True)
    sys.exit(1)
if os.path.exists(os.path.join(STATE, "ignore-term")):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
else:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
child = subprocess.Popen(
    [sys.executable, "-c", "import time\\nwhile True: time.sleep(1)"], start_new_session=True
)
with open("/proc/%d/stat" % child.pid) as fh:
    start = fh.read().rsplit(")", 1)[1].split()[19]
with open(os.path.join(STATE, "start-%d" % os.getpid()), "w") as fh:
    fh.write(start)
with open(os.path.join(STATE, "boot-%d" % os.getpid()), "w") as fh:
    fh.write("%d\\n%s\\n%s\\n" % (child.pid, " ".join(sys.argv[1:]), os.environ.get("SHELL_ONLY", "")))
print("fake gateway up", flush=True)
while True:
    time.sleep(0.2)
"""


@pytest.fixture
def fake_pod(cfg: PodConfig, tmp_path: Path) -> Iterator[tuple[str, Path]]:
    """A pinned pod whose venv binary is the fake gateway; stops whatever it left."""
    checkout = tmp_path / "checkout"
    state = tmp_path / "state"
    state.mkdir()
    binary = prov.venv_bin(checkout)
    binary.parent.mkdir(parents=True)
    binary.write_text(_FAKE_GATEWAY.format(python=sys.executable, state=str(state)))
    binary.chmod(0o755)
    (checkout / detached.DETACHED_BOOT_FILE).parent.mkdir(parents=True)
    (checkout / detached.DETACHED_BOOT_FILE).write_text("")
    prov.dist_dir(checkout).mkdir(parents=True)
    rt.pin_checkout(cfg, "wt", checkout)
    try:
        yield "wt", state
    finally:
        with contextlib.suppress(rt.PodError):
            record = detached.read_record(cfg, "wt")
            if record is not None:
                detached._stop_run(record)
        for path in state.glob("boot-*"):
            pid = int(path.read_text().split()[0])
            # The identity read when the fake made it: a pid reused since is not signalled.
            start = (state / ("start-" + path.name[len("boot-") :])).read_text().strip()
            if start:
                platform_compat.terminate_pids_pinned([(pid, start)], grace_secs=0)
        for proc in list(detached._CHILDREN.values()):
            proc.poll()
        detached._CHILDREN.clear()


def _booted(state: Path, pid: int) -> list[str]:
    """``[grandchild pid, argv, SHELL_ONLY]`` the fake gateway *pid* wrote once booted."""

    def read() -> list[str] | None:
        text = (state / f"boot-{pid}").read_text()
        lines = text.split("\n")
        return lines[:3] if text.endswith("\n") and len(lines) == 4 else None

    return wait_until(read, ignoring=(FileNotFoundError,))


def _alive(pid: int, start_id: str) -> bool:
    return (
        platform_compat.get_process_start_id(pid) == start_id
        and platform_compat.pid_is_zombie(pid) is False
    )


@linux_only
@needs_pidfd
@pytest.mark.xdist_group(name="subprocess_spawn")
class TestLifecycle:
    def test_up_status_restart_down_on_the_detached_backend(
        self,
        cfg: PodConfig,
        fake_pod: tuple[str, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        name, state = fake_pod
        monkeypatch.setenv("SHELL_ONLY", "leaked")
        assert rt.start_pod(cfg, name).returncode == 0
        record = detached.read_record(cfg, name)
        assert record is not None
        child_raw, argv, leaked = _booted(state, record.pid)
        child_pid = int(child_raw)
        assert argv == f"pod _run {name}" and leaked == ""
        assert rt.is_active(cfg, name) and rt.main_pid(cfg, name) == record.pid
        assert rt.unit_state(cfg, name) == ("active", 0)
        assert name in rt.active_names(cfg)
        assert oct(detached.record_path(cfg, name).stat().st_mode & 0o777) == "0o600"

        home = cfg.home_dir(name)
        home.mkdir(parents=True)
        (home / "kept").write_text("state")
        assert rt.restart_pod(cfg, name).returncode == 0
        second = detached.read_record(cfg, name)
        assert second is not None and second.pid != record.pid
        _booted(state, second.pid)
        assert not _alive(record.pid, record.start_id)
        old_child_start = platform_compat.get_process_start_id(child_pid)
        assert old_child_start is None or not _alive(child_pid, old_child_start)
        assert (home / "kept").read_text() == "state"

        new_child = int(_booted(state, second.pid)[0])
        new_child_start = platform_compat.get_process_start_id(new_child)
        assert new_child_start is not None
        cp = rt.stop_pod(cfg, name)
        assert cp.returncode == 0, cp.stderr
        assert not _alive(second.pid, second.start_id)
        assert not _alive(new_child, new_child_start), "the run's own session escaped the sweep"
        assert not detached.record_path(cfg, name).exists()
        assert not home.exists()
        assert detached._carriers(second.run_id) == []
        assert rt.is_active(cfg, name) is False
        assert rt.unit_state(cfg, name) == ("inactive", 0)

    def test_a_gateway_that_ignores_sigterm_is_killed_after_the_budget(
        self, cfg: PodConfig, fake_pod: tuple[str, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        name, state = fake_pod
        (state / "ignore-term").write_text("")
        budget, short = "POD_STOP_TIMEOUT_SECS", 1.0  # the subject: a short SIGTERM budget
        monkeypatch.setattr(detached, budget, short)  # flake-ok: the short budget is the subject
        assert rt.start_pod(cfg, name).returncode == 0
        record = detached.read_record(cfg, name)
        assert record is not None
        _booted(state, record.pid)
        assert rt.stop_pod(cfg, name).returncode == 0
        assert not _alive(record.pid, record.start_id)

    def test_a_crashed_pod_reads_failed_and_its_leftovers_go_at_the_next_up(
        self, cfg: PodConfig, fake_pod: tuple[str, Path]
    ) -> None:
        name, state = fake_pod
        assert rt.start_pod(cfg, name).returncode == 0
        record = detached.read_record(cfg, name)
        assert record is not None
        child = int(_booted(state, record.pid)[0])
        child_start = platform_compat.get_process_start_id(child)
        assert child_start is not None
        assert read_json.process(cfg, name) == {"process": "running"}
        os.kill(record.pid, signal.SIGKILL)  # the crash, sent to this test's own child
        wait_until(lambda: rt.unit_state(cfg, name) == ("failed", 0))
        assert read_json.process(cfg, name) == {"process": "died"}
        assert _alive(child, child_start)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            pod_cli._status(cfg, argparse.Namespace(name=name, json=False))
        assert "down" in out.getvalue() and "its process died" in out.getvalue()
        # As `systemctl start` starts a failed unit: up starts it again, after the sweep.
        assert rt.start_pod(cfg, name).returncode == 0
        assert not _alive(child, child_start)
        assert read_json.process(cfg, name) == {"process": "running"}
        assert rt.stop_pod(cfg, name).returncode == 0
        assert read_json.process(cfg, name) == {"process": "none"}

    def test_a_boot_that_dies_at_once_reads_failed_so_up_fails_fast(
        self, cfg: PodConfig, fake_pod: tuple[str, Path]
    ) -> None:
        name, state = fake_pod
        (state / "exit-now").write_text("")
        mark = rt.journal_mark(cfg, name)
        assert rt.start_pod(cfg, name).returncode == 0
        wait_until(lambda: rt.unit_state(cfg, name) == ("failed", 0))
        assert "FATAL: fake boot failure" in rt.recent_journal(cfg, name, 30, since=mark)

    def test_a_start_moves_a_boot_log_over_one_mib_aside(
        self, cfg: PodConfig, fake_pod: tuple[str, Path]
    ) -> None:
        name, state = fake_pod
        out_log, err_log = detached.log_paths(cfg, name)
        err_log.parent.mkdir(parents=True)
        big = b"old boot\n" * (detached._LOG_ROTATE_BYTES // 9 + 1)
        err_log.write_bytes(big)
        out_log.write_bytes(b"small\n")
        assert rt.start_pod(cfg, name).returncode == 0
        record = detached.read_record(cfg, name)
        assert record is not None
        _booted(state, record.pid)
        assert err_log.with_name("pod.err.log.1").read_bytes() == big
        assert err_log.stat().st_size < detached._LOG_ROTATE_BYTES
        assert not out_log.with_name("pod.out.log.1").exists(), "a small log stays"


@linux_only
@needs_pidfd
@pytest.mark.xdist_group(name="subprocess_spawn")
class TestIdentity:
    @pytest.fixture
    def bystander(self) -> Iterator[subprocess.Popen[bytes]]:
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time\nwhile True: time.sleep(1)"],
            start_new_session=True,
        )
        try:
            wait_until(lambda: platform_compat.get_process_start_id(proc.pid))
            yield proc
        finally:
            platform_compat.kill_popen_tree(proc)
            proc.wait(timeout=default_timeout())

    def _write(self, cfg: PodConfig, **record: object) -> None:
        record.setdefault("name", "wt")
        if isinstance(record.get("run_id"), str) and ":" not in str(record["run_id"]):
            record["run_id"] = f"wt:{record['run_id']}"
        cfg.make_owner_only_pods_dir()
        detached.record_path(cfg, "wt").write_text(json.dumps(record))

    def test_a_recycled_pid_is_never_signalled(
        self, cfg: PodConfig, bystander: subprocess.Popen[bytes], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The record names a pid now held by another process: an older incarnation."""
        start = platform_compat.get_process_start_id(bystander.pid)
        self._write(
            cfg,
            pid=bystander.pid,
            start_id="1",
            incarnation="1:not-this-boot",
            run_id="c" * 32,
        )
        signalled: list[int] = []
        monkeypatch.setattr(
            platform_compat, "signal_pid_pinned", lambda pid, *a: signalled.append(pid)
        )
        assert rt.is_active(cfg, "wt") is False and rt.main_pid(cfg, "wt") is None
        assert rt.stop_pod(cfg, "wt").returncode == 0
        assert signalled == []
        assert start is not None and _alive(bystander.pid, start)

    def test_a_record_naming_another_live_process_is_not_believed(
        self, cfg: PodConfig, bystander: subprocess.Popen[bytes]
    ) -> None:
        """Its real start identity, but not this run's id in its environment."""
        start = platform_compat.get_process_start_id(bystander.pid)
        incarnation = platform_compat.process_incarnation_id(bystander.pid)
        assert start and incarnation
        self._write(
            cfg, pid=bystander.pid, start_id=start, incarnation=incarnation, run_id="d" * 32
        )
        assert rt.is_active(cfg, "wt") is False and rt.main_pid(cfg, "wt") is None
        assert rt.stop_pod(cfg, "wt").returncode == 0
        assert _alive(bystander.pid, start)

    def test_a_record_filed_under_another_name_is_not_believed(
        self, cfg: PodConfig, bystander: subprocess.Popen[bytes], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Another pod's live run, its record put under this name: never this pod's."""
        start = platform_compat.get_process_start_id(bystander.pid)
        incarnation = platform_compat.process_incarnation_id(bystander.pid)
        assert start and incarnation
        self._write(
            cfg,
            name="other",
            pid=bystander.pid,
            start_id=start,
            incarnation=incarnation,
            run_id="e" * 32,
        )
        signalled: list[object] = []
        monkeypatch.setattr(platform_compat, "signal_pid_pinned", lambda *a: signalled.append(a))
        monkeypatch.setattr(
            platform_compat, "terminate_pids_pinned", lambda *a, **k: signalled.append(a)
        )
        with pytest.raises(rt.PodError, match="names another pod"):
            rt.is_active(cfg, "wt")
        assert detached.stop(cfg, "wt").returncode == 1
        assert signalled == [] and _alive(bystander.pid, start)

    def test_a_record_naming_another_pods_run_id_is_not_believed(self, cfg: PodConfig) -> None:
        """Filed under this name, but its run id is another pod's: never stops that pod."""
        self._write(
            cfg, pid=os.getpid(), start_id="1", incarnation="1:x", run_id="other:" + "e" * 32
        )
        with pytest.raises(rt.PodError, match="not a run record"):
            rt.is_active(cfg, "wt")
        assert detached.stop(cfg, "wt").returncode == 1

    def test_a_helper_whose_environment_cannot_be_read_is_reported_by_its_home(
        self, cfg: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A non-dumpable helper (the browser daemon) running from the pod's home keeps the
        stop from completing, without a signal; one running from elsewhere does not."""
        home = cfg.home_dir("wt")
        home.mkdir(parents=True)
        script = "import time\nwhile True: time.sleep(1)"
        ours = subprocess.Popen([sys.executable, "-c", script, str(home / "venv" / "x")])
        other = subprocess.Popen([sys.executable, "-c", script, str(tmp_path / "elsewhere")])
        try:
            for proc in (ours, other):
                wait_until(lambda proc=proc: platform_compat.get_process_start_id(proc.pid))
            hidden = {ours.pid, other.pid}
            real = detached._environ_carries
            monkeypatch.setattr(
                detached,
                "_environ_carries",
                lambda pid, run_id: None if pid in hidden else real(pid, run_id),
            )
            run_id = "wt:" + "a" * 32
            found = [pid for pid, _start in detached._carriers(run_id, home, unreadable=True)]
            assert ours.pid in found and other.pid not in found
            assert detached._carriers(run_id, home) == []
            # Reported as a survivor, so `pod down` keeps the record, but never signalled.
            record = detached.RunRecord(
                pid=999999999, start_id="1", incarnation="1:x", run_id=run_id
            )
            signalled: list[object] = []
            monkeypatch.setattr(
                platform_compat, "terminate_pids_pinned", lambda *a, **k: signalled.append(a)
            )
            survivors = [pid for pid, _start in detached._stop_run(record, home)]
            assert survivors == [ours.pid] and signalled == []
            assert ours.poll() is None
        finally:
            for proc in (ours, other):
                proc.kill()
                proc.wait(timeout=default_timeout())

    def test_an_unreadable_record_is_could_not_ask_never_down(self, cfg: PodConfig) -> None:
        self._write(cfg, pid="not-a-pid")
        with pytest.raises(rt.PodError, match="cannot be read"):
            rt.is_active(cfg, "wt")
        assert detached.stop(cfg, "wt").returncode == 1
