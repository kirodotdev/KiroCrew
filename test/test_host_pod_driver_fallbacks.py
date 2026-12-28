"""The host job's driver choice and bootstrap when one of several tools is broken or stale.

What is pinned: a Python that cannot start is passed over for the next one; a Python whose
``venv`` fails is replaced by the next one; a stale first install does not hide an able one;
a host whose runner cannot run there reads ``none`` with its reason.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import _process_group_supervisor
from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_up as job_up

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")


def _script(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_a_python_that_cannot_start_is_passed_over(tmp_path, monkeypatch) -> None:
    """An executable whose own ``#!`` interpreter is gone raises in ``run``; the next
    candidate is still asked."""
    broken = _script(tmp_path / "a" / "python3", "#!/no/such/interpreter\n")
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "root"))
    monkeypatch.setattr(job_mod, "installed_kirocrew", lambda: "")
    pythons = {"python3": [broken, sys.executable]}
    monkeypatch.setattr(job_mod.job_env, "which_all", lambda n, _f="": pythons.get(n, []))
    monkeypatch.setattr(job_mod.job_env, "_READ", {"dirs": [], "node": ""})
    assert job_mod.bootstrap_python() == sys.executable


def test_a_python_whose_venv_fails_is_replaced_by_the_next(tmp_path, monkeypatch) -> None:
    """The first Python passes the check but cannot make a venv; the next one makes it."""
    tree = tmp_path / "wt"
    (tree / "src" / "kiro_crew" / "pod").mkdir(parents=True)
    (tree / "src" / "kiro_crew" / "pod" / "detached.py").write_text("", encoding="utf-8")
    (tree / "pyproject.toml").write_text("deps = []\n", encoding="utf-8")
    venv = tree / ".venv"
    order = ["/opt/broken/python3", "/usr/bin/python3"]

    def _python(skip: tuple = ()) -> str:
        return next((p for p in order if p not in skip), "")

    ran: list = []

    def _must(argv: list, code: str, **_k: Any) -> str:
        ran.append(argv)
        if argv[1:3] == ["-m", "venv"]:
            if argv[0] == order[0]:
                raise job_mod.JobError(code, "Error: no ensurepip", quoted=True)
            for name in ("python", "kirocrew"):
                _script(venv / "bin" / name, "#!/bin/sh\n")
        return ""

    monkeypatch.setattr(job_mod, "pod_runner", lambda: "detached")
    monkeypatch.setattr(job_mod, "bootstrap_python", _python)
    monkeypatch.setattr(job_mod, "must", _must)
    bin_ = job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600)
    assert bin_ == os.path.join(str(venv), "bin", "kirocrew")
    makes = [a for a in ran if a[1:3] == ["-m", "venv"]]
    assert makes == [
        [order[0], "-m", "venv", str(venv)],
        [order[1], "-m", "venv", "--clear", str(venv)],
    ]


def test_no_python_that_can_make_a_venv_names_the_last_failure(tmp_path, monkeypatch) -> None:
    tree = tmp_path / "wt"
    (tree / "src" / "kiro_crew" / "pod").mkdir(parents=True)
    (tree / "src" / "kiro_crew" / "pod" / "detached.py").write_text("", encoding="utf-8")

    def _must(argv: list, code: str, **_k: Any) -> str:
        raise job_mod.JobError(code, "Error: %s has no ensurepip" % argv[0], quoted=True)

    monkeypatch.setattr(job_mod, "pod_runner", lambda: "detached")
    monkeypatch.setattr(job_mod, "bootstrap_python", lambda skip=(): "" if skip else "/p/py3")
    monkeypatch.setattr(job_mod, "must", _must)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600)
    assert caught.value.code == "bootstrap_failed" and "/p/py3" in caught.value.detail


def test_a_stale_first_install_does_not_hide_an_able_one(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    stale = _script(home / ".local" / "bin" / "kirocrew", "#!/bin/sh\n")
    good = _script(home / ".kirocrew-app" / ".venv" / "bin" / "kirocrew", "#!/bin/sh\n")
    # A second name for the stale one is the same install, not another to try.
    (tmp_path / "path").mkdir()
    again = str(tmp_path / "path" / "kirocrew")
    os.symlink(stale, again)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "root"))
    monkeypatch.setattr(job_mod.job_env, "which_all", lambda n, _f="": [again])
    assert job_mod.installed_kirocrews() == [stale, good]
    asked: list = []

    def _able(launcher: str, runner: str) -> str:
        asked.append(launcher)
        return "" if launcher == good else "no pod api"

    monkeypatch.setattr(job_mod, "able", _able)
    monkeypatch.setattr(job_mod, "pod_runner", lambda: "detached")
    monkeypatch.setattr(job_mod, "SYSTEMD_MARK", str(tmp_path / "no-systemd"))
    monkeypatch.delenv(job_mod.BACKEND_ENV, raising=False)
    choice = job_mod.choose_driver()
    assert choice["driver"] == "installed" and choice["bin"] == good
    assert asked == [stale, good]


def _runner_job(runner: str, answers: dict, **kw: Any) -> SimpleNamespace:
    """A job module whose ``run`` answers each command by its first word (*answers*)."""

    def _run(argv: list, **_k: Any) -> Any:
        code, out = answers[argv[0]]
        return subprocess.CompletedProcess(argv, code, out, "")

    base = dict(
        JobError=job_mod.JobError,
        BACKEND_ENV=job_mod.BACKEND_ENV,
        SYSTEMD_MARK="/nonexistent-systemd-mark",
        CHECKOUT_RUNNERS=job_mod.CHECKOUT_RUNNERS,
        BOOTSTRAP_PYTHON=job_mod.BOOTSTRAP_PYTHON,
        pod_runner=lambda: runner,
        installed_kirocrew=lambda: "",
        installed_kirocrews=lambda: [],
        bootstrap_python=lambda: "/usr/bin/python3",
        launcher_python=lambda launcher: "/usr/bin/python3",
        able=lambda launcher, runner: "",
        run=_run,
    )
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("installed", ["", "/opt/kirocrew"])
def test_a_systemd_host_without_a_user_manager_reads_none(monkeypatch, installed) -> None:
    monkeypatch.delenv(job_mod.BACKEND_ENV, raising=False)
    j = _runner_job(
        "systemd", {"systemctl": (0, "not-found\n")}, installed_kirocrew=lambda: installed
    )
    choice = job_up.choose_driver(j)
    assert choice["driver"] == "none" and "no systemd user manager" in choice["reason"]
    j = _runner_job("systemd", {"systemctl": (0, "loaded\n")}, installed_kirocrew=lambda: installed)
    assert job_up.choose_driver(j)["driver"] == ("installed" if installed else "bootstrap")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="detached pods are Linux only")
def test_a_kernel_that_cannot_stop_a_pod_by_identity_reads_none(monkeypatch) -> None:
    monkeypatch.delenv(job_mod.BACKEND_ENV, raising=False)
    j = _runner_job("detached", {"/usr/bin/python3": (1, "")})
    choice = job_up.choose_driver(j)
    assert choice["driver"] == "none" and "pidfd" in choice["reason"]
    assert (
        job_up.choose_driver(_runner_job("detached", {"/usr/bin/python3": (0, "")}))["driver"]
        == "bootstrap"
    )


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="detached pods are Linux only")
@pytest.mark.skipif(not _process_group_supervisor.can_reap(), reason="needs a kernel with pidfd")
def test_the_pidfd_probe_passes_on_this_kernel() -> None:
    """The probe text runs as it stands on a Linux kernel with pidfd (5.3 or later)."""
    probe = [sys.executable, "-c", job_up.PIDFD_PROBE]
    done = subprocess.run(probe, timeout=30)  # flake-ok: a bound on one short child
    assert done.returncode == 0


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="detached pods are Linux only")
@pytest.mark.skipif(not _process_group_supervisor.can_reap(), reason="needs a kernel with pidfd")
def test_the_pidfd_probe_passes_on_a_python_without_the_pidfd_functions() -> None:
    """Some Python builds lack them on a kernel that has pidfd, and pods run there."""
    strip = "import os, signal; vars(os).pop('pidfd_open', None); "
    strip += "vars(signal).pop('pidfd_send_signal', None)\n"
    probe = [sys.executable, "-c", strip + job_up.PIDFD_PROBE]
    done = subprocess.run(probe, timeout=30)  # flake-ok: a bound on one short child
    assert done.returncode == 0


@pytest.mark.parametrize(("selected", "lack"), [(1, job_up.DETACHED_LACK), (0, "")])
def test_a_forced_detached_runner_on_systemd_takes_a_driver_only_if_it_runs_detached(
    tmp_path, monkeypatch, selected, lack
) -> None:
    """A pod CLI that reads ``KIROCREW_POD_BACKEND=detached`` as unknown runs a unit on a
    systemd boot, so the job would track a pod the CLI never made."""
    monkeypatch.delenv(job_mod.job_env.CONFINE_ENV, raising=False)
    answers = {
        ("pod", "up", "--help"): " ".join(job_mod.UP_OPTIONS),
        ("pod", "--help"): " ".join(job_mod.POD_VERBS),
        ("pod", "token", "--help"): "--expect-checkout",
    }

    def _run(argv: list, **_k: Any) -> Any:
        if tuple(argv[1:]) in answers:
            return subprocess.CompletedProcess(argv, 0, answers[tuple(argv[1:])], "")
        code = selected if argv[2] == job_up.DETACHED_PROBE else 0
        return subprocess.CompletedProcess(argv, code, "", "")

    j = SimpleNamespace(
        run=_run,
        JobError=job_mod.JobError,
        job_env=job_mod.job_env,
        UP_OPTIONS=job_mod.UP_OPTIONS,
        CONFINED_UP_OPTIONS=job_mod.CONFINED_UP_OPTIONS,
        POD_VERBS=job_mod.POD_VERBS,
        RUNNER_MODULES=job_mod.RUNNER_MODULES,
        _MODULE_PROBE=job_mod._MODULE_PROBE,
        SYSTEMD_MARK=str(tmp_path),
        launcher_python=lambda launcher: "/usr/bin/python3",
    )
    assert job_up.able(j, "/opt/kirocrew", "detached") == lack


def _helped(pin: int, **kw: Any) -> SimpleNamespace:
    """A job module whose driver has every option and verb, and answers the data-home
    probe with *pin*."""
    answers = {
        ("pod", "up", "--help"): " ".join(job_mod.UP_OPTIONS + job_mod.CONFINED_UP_OPTIONS),
        ("pod", "--help"): " ".join(job_mod.POD_VERBS),
        ("pod", "token", "--help"): "--expect-checkout",
    }

    def _run(argv: list, **_k: Any) -> Any:
        if tuple(argv[1:]) in answers:
            return subprocess.CompletedProcess(argv, 0, answers[tuple(argv[1:])], "")
        code = pin if argv[2:3] == [job_up.HOME_PIN_PROBE] else 0
        return subprocess.CompletedProcess(argv, code, "", "")

    base = dict(
        run=_run,
        JobError=job_mod.JobError,
        job_env=job_mod.job_env,
        UP_OPTIONS=job_mod.UP_OPTIONS,
        CONFINED_UP_OPTIONS=job_mod.CONFINED_UP_OPTIONS,
        POD_VERBS=job_mod.POD_VERBS,
        RUNNER_MODULES=job_mod.RUNNER_MODULES,
        _MODULE_PROBE=job_mod._MODULE_PROBE,
        SYSTEMD_MARK="/nonexistent-systemd-mark",
        launcher_python=lambda launcher: "/usr/bin/python3",
    )
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(("pin", "lack"), [(1, job_up.HOME_PIN_LACK), (0, "")])
def test_an_attached_host_takes_a_driver_only_if_its_pod_service_keeps_the_data_home(
    monkeypatch, pin, lack
) -> None:
    """A driver whose service definition has no ``KIROCREW_HOME`` boots the pod under the
    default data home, outside the job's folder."""
    monkeypatch.setenv(job_mod.job_env.CONFINE_ENV, "1")
    assert job_up.able(_helped(pin), "/opt/kirocrew", "detached") == lack
    monkeypatch.delenv(job_mod.job_env.CONFINE_ENV)
    assert job_up.able(_helped(1), "/opt/kirocrew", "detached") == ""


def test_an_attached_host_refuses_a_sent_commit_whose_pod_service_drops_the_data_home(
    tmp_path, monkeypatch
) -> None:
    import hashlib

    tree = tmp_path / "wt"
    (tree / "src" / "kiro_crew" / "pod").mkdir(parents=True)
    (tree / "src" / "kiro_crew" / "pod" / "detached.py").write_text("", encoding="utf-8")
    (tree / "pyproject.toml").write_text("deps = []\n", encoding="utf-8")
    for name in ("python", "kirocrew"):
        _script(tree / ".venv" / "bin" / name, "#!/bin/sh\n")
    mark = tree / ".venv" / job_mod.INSTALLED_MARK
    mark.write_text(hashlib.sha256(b"deps = []\n").hexdigest(), encoding="utf-8")
    monkeypatch.setattr(job_mod, "pod_runner", lambda: "detached")
    monkeypatch.setenv(job_mod.job_env.CONFINE_ENV, "1")
    monkeypatch.setattr(job_mod, "run", _helped(1).run)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600)
    assert caught.value.code == "driver_unsupported" and "KIROCREW_HOME" in caught.value.detail
    monkeypatch.setattr(job_mod, "run", _helped(0).run)
    assert job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600).endswith("/kirocrew")


def test_check_reads_node_and_npm_where_the_dashboard_build_runs_them(tmp_path) -> None:
    """A HOME-keyed shim that works for the job's own login but not in the pod CLI's
    environment (HOME and XDG moved) reads as no Node.js, as the build would find it."""
    from kiro_crew.cloud import host_pod_job_probe as job_probe

    def _run(argv: list, **kw: Any) -> Any:
        if argv[0].endswith(("/node", "/npm")):
            failing = kw.get("pod", False)
            return subprocess.CompletedProcess(argv, 1 if failing else 0, "v22.12.0\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    env = SimpleNamespace(
        refresh=lambda root: None,
        which=lambda name, root: "/shims/" + name,
        best_git=lambda root: "/shims/git",
        best_node=lambda root: "/shims/node",
        origin=lambda value, root: "login" if value else "",
        NON_LOGIN="non_login",
    )
    j = SimpleNamespace(
        check=job_mod.check,
        REPO_RE=job_mod.REPO_RE,
        ROOT=str(tmp_path),
        job_env=env,
        run=_run,
        installed_kirocrew=lambda: "",
        JobError=job_mod.JobError,
        SYSTEMD_MARK=str(tmp_path / "no-systemd"),
        choose_driver=lambda: {"driver": "bootstrap", "reason": "why"},
        bootstrap_python=lambda: "/usr/bin/python3",
        _linger_now=lambda: True,
        backend=lambda: "detached",
        pod_runner=lambda: "detached",
    )
    found = job_probe.probe(j, "https://github.com/kirodotdev/KiroCrew.git")
    assert found["node"] == "" and found["npm"] is False


def test_a_node_only_a_version_manager_knows_is_the_one_used(tmp_path, monkeypatch) -> None:
    """The pod's provisioner finds an nvm Node that neither PATH names; Check does too, and
    the job hands that one to the build (``KIROCREW_NODE_BIN_DIR``)."""
    home = tmp_path / "home"
    node = _script(
        home / ".nvm" / "versions" / "node" / "v22.12.0" / "bin" / "node",
        "#!/bin/sh\necho v22.12.0\n",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(job_mod.job_env, "which_all", lambda n, _f="": [])
    monkeypatch.setattr(job_mod.job_env, "_READ", {})
    assert job_mod.job_env.best_node(str(tmp_path / "root")) == node
