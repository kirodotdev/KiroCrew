"""The host job's helper modules, called in process with a stand-in for the job module.

``host_pod_job_probe``, ``_token``, ``_up`` and ``_env`` take the job module as ``j`` and
read every helper from it, so each answer here comes from a ``SimpleNamespace`` that
records what was asked. What is pinned:

* the preflight ``probe`` reads a launcher that cannot start, and a ``git ls-remote`` that
  times out, as no version and no egress;
* a pod read asks only for a read the job answers, and a request line that is not a JSON
  object of strings is ``invalid_argument``; a read's own refusal is its answer;
* a ``serve`` refuses a port outside 1024-65535 and says why its job failed, and a read
  never stops another read that still holds its port;
* the driver choice says what an installed ``kirocrew`` lacks, and ``pod up`` refuses a
  host with no driver and reports a failure that names no missing option;
* the login shell falls back to ``/bin/sh``, and a launcher's Python is its ``#!`` line or
  one beside it.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_env as job_env
from kiro_crew.cloud import host_pod_job_probe as job_probe
from kiro_crew.cloud import host_pod_job_token as job_token
from kiro_crew.cloud import host_pod_job_up as job_up
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")

JobError = job_mod.JobError
REPO = "https://github.com/kirodotdev/KiroCrew.git"


def _done(rc: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], rc, out, err)


# --- host_pod_job_probe ---------------------------------------------------------------


def _probe_job(tmp_path: Path, run: Any) -> SimpleNamespace:
    env = SimpleNamespace(
        refresh=lambda root: None,
        which=lambda name, root: "/usr/bin/" + name,
        best_git=lambda root: "/usr/bin/git",
        best_node=lambda root: "",
        NON_LOGIN=job_env.NON_LOGIN,
        origin=lambda value, root: "login" if value else "",
    )
    return SimpleNamespace(
        check=job_mod.check,
        REPO_RE=job_mod.REPO_RE,
        ROOT=str(tmp_path),
        job_env=env,
        run=run,
        installed_kirocrew=lambda: "/opt/kirocrew",
        JobError=JobError,
        SYSTEMD_MARK=str(tmp_path / "no-systemd"),
        choose_driver=lambda: {"driver": "bootstrap", "reason": "why"},
        bootstrap_python=lambda: "/usr/bin/python3",
        _linger_now=lambda: True,
        backend=lambda: "detached",
        pod_runner=lambda: "detached",
    )


def test_the_probe_reads_a_launcher_that_cannot_start_and_a_timeout_as_nothing(tmp_path) -> None:
    def run(argv, **_kw):
        if argv[0] == "/opt/kirocrew" or "ls-remote" in argv:
            raise JobError("timeout", "")
        return _done(0, "git version 2.50.0\n")

    found = job_probe.probe(_probe_job(tmp_path, run), REPO)
    assert found["kirocrew"] == "" and found["egress"] is False
    assert found["git"] == "git version 2.50.0" and found["node"] == "" and found["npm"] is True
    assert found["systemd"] is False and found["linger"] is False
    assert found["desktop_session"] is True and found["tool_paths"]["node"] == ""


def test_the_probe_reads_the_installed_version_and_egress(tmp_path) -> None:
    def run(argv, **_kw):
        return _done(0, "kirocrew 9.9.9\n" if argv[0] == "/opt/kirocrew" else "")

    found = job_probe.probe(_probe_job(tmp_path, run), REPO)
    assert found["kirocrew"] == "kirocrew 9.9.9" and found["egress"] is True


def test_the_boot_id_is_empty_where_the_host_cannot_say(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(job_probe, "BOOT_ID_FILE", str(tmp_path / "none"))
    assert job_probe.boot_id() == ""


def test_a_commit_only_this_pod_is_receiving_is_not_in_flight(tmp_path) -> None:
    pod = tmp_path / "pods" / "me"
    pod.mkdir(parents=True)
    (pod / "state.json").write_text(json.dumps({"commit": "c1", "phase": "receiving"}))
    j = SimpleNamespace(ROOT=str(tmp_path), read_json=lambda p: json.loads(Path(p).read_text()))
    j.unit_active = lambda name: True
    assert job_probe.in_flight(j, "c1", "me") is False
    assert job_probe.in_flight(j, "c1", "other") is True


# --- host_pod_job_token ---------------------------------------------------------------


def _token_job(**kw: Any) -> SimpleNamespace:
    base = dict(JobError=JobError, ANSWERS=job_mod.ANSWERS, TAIL=job_mod.TAIL, check=job_mod.check)
    base.update(kw)
    return SimpleNamespace(**base)


def test_a_read_the_job_does_not_answer_is_refused() -> None:
    with pytest.raises(JobError) as exc:
        job_token.answer(_token_job(), "pod", "4000", "0" * 64, "token")
    assert exc.value.code == "invalid_argument"


@pytest.mark.parametrize("line", [b"not json\n", b"[1]\n", b'{"arg": 3}\n', b'{"path": ["x"]}\n'])
def test_a_request_line_that_is_not_an_object_of_strings_is_refused(line: bytes) -> None:
    a, b = socket.socketpair()
    with a, b:
        b.sendall(line)
        b.shutdown(socket.SHUT_WR)
        with pytest.raises(JobError) as exc:
            job_token.read_request(_token_job(), a)
    assert exc.value.code == "invalid_argument"


def test_a_request_line_sent_in_pieces_is_read_whole() -> None:
    a, b = socket.socketpair()
    with a, b:
        b.sendall(b'{"arg": "5"')
        b.sendall(b', "path": "/api/x"}\n')
        assert job_token.read_request(_token_job(), a, b"") == ("5", "/api/x")


def test_each_read_answers_or_returns_its_refusal() -> None:
    def api(name, arg, path):
        raise JobError("api_failed", "x" * (job_mod.TAIL + 10))

    j = _token_job(status=lambda name: {"phase": "up"}, logs=lambda name, n: {"lines": n}, api=api)
    assert job_token.answer_of(j, "p", "status", "-", "-") == {"ok": True, "phase": "up"}
    assert job_token.answer_of(j, "p", "logs", "12", "-") == {"ok": True, "lines": 12}
    refused = job_token.answer_of(j, "p", "api", "GET", "/x")
    assert refused["code"] == "api_failed" and len(refused["detail"]) == job_mod.TAIL
    bad = job_token.answer_of(j, "p", "logs", "many", "-")
    assert bad == {"ok": False, "code": "invalid_argument", "detail": "lines"}


def test_a_logs_read_whose_job_raises_a_value_error_names_it() -> None:
    def logs(name, n):
        raise IndexError("no line")

    j = _token_job(logs=logs)
    assert job_token.answer_of(j, "p", "logs", "3", "-") == {
        "ok": False,
        "code": "invalid_argument",
        "detail": "IndexError",
    }


def test_a_serve_refuses_a_port_outside_the_user_range() -> None:
    j = _token_job(SHA_RE=job_mod.SHA_RE, token_unit=lambda name: "u")
    with pytest.raises(JobError) as exc:
        job_token.handout(j, "pod", "80", "0" * 64)
    assert exc.value.code == "invalid_argument" and exc.value.detail == "port"


def test_a_read_never_stops_another_read_that_still_holds_its_port() -> None:
    stopped: list = []
    j = _token_job(
        SHA_RE=job_mod.SHA_RE,
        answer_unit=lambda name, port: "a",
        prepare=lambda: None,
        answers_lock=lambda *a: contextlib.nullcontext(),
        GRACE_SECS=1,  # flake-ok: a stub job, no lock is ever waited for
        runner_of=lambda unit, name: "detached",
        detached_info=lambda unit, name: {"alive": True},
        job_alive=lambda info: True,
        stop_job=lambda *a: stopped.append(a),
    )
    with pytest.raises(JobError) as exc:
        job_token.answer(j, "pod", "4000", "0" * 64, "status")
    assert exc.value.code == "port_busy" and stopped == []


def _failed_serve_job(tmp_path, error: str) -> SimpleNamespace:
    phases = iter([{"phase": "failed", "error": error}] * 2)
    return _token_job(
        SHA_RE=job_mod.SHA_RE,
        token_unit=lambda name: "t",
        prepare=lambda: None,
        stop_job=lambda *a: None,
        reset_job=lambda *a: None,
        port_free=lambda port: None,
        pod_dir=lambda name: str(tmp_path),
        write_json=lambda path, value: None,
        HANDOUT_SECS=1,
        ANSWER_WORK_SECS=1,
        TOKEN_MINT_SECS=1,
        launch=lambda *a: None,
        read_json=lambda path: next(phases),
    )


def test_a_serve_whose_job_fails_says_why(tmp_path) -> None:
    with pytest.raises(JobError) as exc:
        job_token.handout(_failed_serve_job(tmp_path, "no_taker"), "pod", "4000", "0" * 64)
    assert exc.value.code == "handout_failed" and exc.value.detail == "no_taker"


def test_a_port_taken_before_serve_binds_it_is_refused_port_busy(tmp_path) -> None:
    # The gateway retries only `port_busy` on another port (`_listen_then_take`).
    with pytest.raises(JobError) as exc:
        job_token.handout(_failed_serve_job(tmp_path, "port_busy"), "pod", "4000", "0" * 64)
    assert exc.value.code == "port_busy" and exc.value.detail == "4000"


def test_the_job_run_as_a_script_names_its_python_beside_itself_once(tmp_path) -> None:
    """The owner's recovery command reads it (``hosts_attach.recover_down``)."""
    from kiro_crew.cloud import host_pod_scripts as hps

    folder = tmp_path / "job-x"
    folder.mkdir()
    for name in hps.JOB_FILES:
        (folder / name).write_bytes((Path(job_mod.__file__).parent / name).read_bytes())
    done = subprocess.run(
        [sys.executable, str(folder / "host_pod_job.py")],
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        cwd=str(tmp_path),
    )
    assert done.returncode == 2, done.stderr
    noted = folder / job_probe.PYTHON_FILE
    assert noted.read_text(encoding="utf-8") == sys.executable
    noted.write_text("/the/first", encoding="utf-8")
    job_probe.note_python(str(folder / "host_pod_job.py"))
    assert noted.read_text(encoding="utf-8") == "/the/first"
    # A run from a source tree writes nothing beside the source.
    job_probe.note_python(job_mod.__file__)
    assert not (Path(job_mod.__file__).parent / job_probe.PYTHON_FILE).exists()


# --- host_pod_job_up ------------------------------------------------------------------


def _up_job(run: Any, **kw: Any) -> SimpleNamespace:
    base = dict(
        run=run,
        JobError=JobError,
        job_env=job_env,
        UP_OPTIONS=job_mod.UP_OPTIONS,
        CONFINED_UP_OPTIONS=job_mod.CONFINED_UP_OPTIONS,
        POD_VERBS=job_mod.POD_VERBS,
        RUNNER_MODULES=job_mod.RUNNER_MODULES,
        _MODULE_PROBE=job_mod._MODULE_PROBE,
        launcher_python=lambda launcher: "/usr/bin/python3",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _help(verbs: str = " ".join(job_mod.POD_VERBS), token: str = "--expect-checkout"):
    def run(argv, **_kw):
        if argv[1:] == ["pod", "up", "--help"]:
            return _done(0, " ".join(job_mod.UP_OPTIONS))
        if argv[1:] == ["pod", "--help"]:
            return _done(0, verbs)
        if argv[1:] == ["pod", "token", "--help"]:
            return _done(0, token)
        return _done(1)

    return run


def test_an_installed_kirocrew_says_what_it_lacks(monkeypatch) -> None:
    monkeypatch.delenv(job_env.CONFINE_ENV, raising=False)
    assert job_up.able(_up_job(_help(verbs="status url")), "k", "systemd").startswith("no pod api")
    no_python = _up_job(_help(), launcher_python=lambda launcher: "")
    assert job_up.able(no_python, "k", "systemd") == "no Python of its own to look into"
    assert job_up.able(_up_job(_help()), "k", "systemd") == "no systemd runner"


def _unasked(argv, **_kw):
    raise JobError("command_failed", "%s: not here" % argv[0])


def _driver_job(monkeypatch, **kw: Any) -> SimpleNamespace:
    monkeypatch.delenv(job_mod.BACKEND_ENV, raising=False)
    base = dict(
        JobError=JobError,
        pod_runner=lambda: "systemd",
        BACKEND_ENV=job_mod.BACKEND_ENV,
        SYSTEMD_MARK="/nonexistent-systemd-mark",
        installed_kirocrew=lambda: "",
        installed_kirocrews=lambda: [],
        run=_unasked,
        launcher_python=lambda launcher: "/usr/bin/python3",
        CHECKOUT_RUNNERS=job_mod.CHECKOUT_RUNNERS,
        bootstrap_python=lambda: "",
        BOOTSTRAP_PYTHON=job_mod.BOOTSTRAP_PYTHON,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_no_installed_kirocrew_and_no_python_names_both(monkeypatch) -> None:
    choice = job_up.choose_driver(_driver_job(monkeypatch))
    assert choice["driver"] == "none"
    assert choice["reason"].startswith("no Kiro Crew is installed for this user, and there is")


def test_an_installed_kirocrew_that_cannot_start_falls_to_the_checkout(monkeypatch) -> None:
    def able(launcher, runner):
        raise JobError("exec_failed", "its interpreter is gone")

    j = _driver_job(
        monkeypatch,
        installed_kirocrew=lambda: "/opt/k",
        able=able,
        bootstrap_python=lambda: "/usr/bin/python3",
    )
    choice = job_up.choose_driver(j)
    assert choice["driver"] == "bootstrap"
    assert "cannot run: its interpreter is gone" in choice["reason"]


def test_a_runner_no_checkout_has_reads_none(monkeypatch) -> None:
    j = _driver_job(monkeypatch, pod_runner=lambda: "other")
    choice = job_up.choose_driver(j)
    assert (
        choice["driver"] == "none" and "no sent checkout has the other runner" in choice["reason"]
    )


def test_a_forced_detached_runner_on_systemd_reads_none(monkeypatch, tmp_path) -> None:
    """A sent checkout's pod CLI reads ``detached`` as unknown and runs a unit there."""
    j = _driver_job(
        monkeypatch,
        pod_runner=lambda: "detached",
        SYSTEMD_MARK=str(tmp_path),
        bootstrap_python=lambda: "/usr/bin/python3",
    )
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    choice = job_up.choose_driver(j)
    assert choice["driver"] == "none" and "not detached" in choice["reason"]


def test_a_mac_whose_launchctl_cannot_run_names_the_user(monkeypatch) -> None:
    def run(argv, **_kw):
        raise JobError("not_found", "launchctl")

    assert "must be logged in to the desktop" in job_up.gui_domain_missing(_up_job(run))


def test_pod_up_refuses_a_host_with_no_driver_and_reports_a_plain_failure(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.delenv(job_env.CONFINE_ENV, raising=False)
    none = SimpleNamespace(
        JobError=JobError, choose_driver=lambda: {"driver": "none", "reason": "no driver"}
    )
    with pytest.raises(JobError) as exc:
        job_up.up_pod(none, "p", str(tmp_path), 0.0)
    assert exc.value.code == "driver_unsupported" and exc.value.detail == "no driver"

    j = SimpleNamespace(
        JobError=JobError,
        job_env=job_env,
        choose_driver=lambda: {"driver": "installed", "reason": "r", "bin": "/opt/k"},
        write_state=lambda name, **kw: None,
        pod_runner=lambda: "systemd",
        left=lambda deadline, what: 60,
        run=lambda argv, **kw: _done(1, "", "the pod would not start"),
        INCAPABLE_RE=job_mod.INCAPABLE_RE,
        TAIL=job_mod.TAIL,
        job_key=None,
    )
    with pytest.raises(JobError) as exc:
        job_up.up_pod(j, "p", str(tmp_path), 0.0)
    assert exc.value.code == "pod_up_failed" and exc.value.quoted


# --- host_pod_job_env -----------------------------------------------------------------


def test_the_login_shell_falls_back_to_bin_sh(monkeypatch) -> None:
    monkeypatch.setenv("SHELL", "relative-shell")
    assert job_env._shell() == "/bin/sh"
    monkeypatch.delenv("SHELL")
    shell = job_env._shell()
    assert os.path.isabs(shell)


def test_a_launchers_python_is_its_shebang_or_one_beside_it(tmp_path) -> None:
    py = tmp_path / "venv" / "python3"
    py.parent.mkdir()
    py.write_text("#!/bin/sh\n")
    py.chmod(0o755)
    launcher = tmp_path / "kirocrew"
    launcher.write_text("#!%s -E\nimport x\n" % py)
    assert job_env.launcher_python(str(launcher)) == str(py)
    beside = tmp_path / "venv" / "kirocrew"
    beside.write_text("#!/bin/sh\n")
    assert job_env.launcher_python(str(beside)) == str(py)
    lone = tmp_path / "lone" / "kirocrew"
    lone.parent.mkdir()
    assert job_env.launcher_python(str(lone)) == ""
