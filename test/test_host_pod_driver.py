"""Which pod driver a host uses, the attach preflight, and an attached host's runner.

What is pinned: the host's installed ``kirocrew`` drives pods only when it is able (every
option and verb the job passes, and the runner this host needs, probed by asking it and
never by its version); otherwise the sent checkout's own install (the bootstrap) is used
when a new enough Python is there, and ``none`` otherwise, each with its reason; an
installed driver that fails naming a missing option or runner falls back once, and the
state says so; the bootstrap refuses a sent commit without the runner the host needs; an
attached host's job never runs ``sudo``, so it uses a systemd unit only when lingering is
already on; and the gateway reads the preflight into missing sentences and a driver.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, Optional

import pytest
from fake_pod_lane import pass_the_kernel_probe

from kiro_crew.apps import hosts_attach as ha
from kiro_crew.cloud import host_pod_job as job_mod

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")

HELP_UP = "usage: kirocrew pod up NAME --checkout DIR --provision --json --no-token"
HELP_POD = "verbs: up status url api token down logs restart --expect-checkout"


def _launcher(
    tmp_path: Path,
    *,
    up_help: str = HELP_UP,
    runners=("unit", "detached"),
    pod_help: str = HELP_POD,
) -> Path:
    """A ``kirocrew`` whose help says *up_help*, and a Python site holding *runners*."""
    site = tmp_path / "site" / "kiro_crew" / "pod"
    site.mkdir(parents=True)
    for init in (site.parent / "__init__.py", site / "__init__.py"):
        init.write_text("", encoding="utf-8")
    for runner in runners:
        (site / f"{runner}.py").write_text("", encoding="utf-8")
    bin_dir = tmp_path / "home" / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    path = bin_dir / "kirocrew"
    body = (
        "import sys\n"
        "a = sys.argv[1:]\n"
        "if a == ['--version']: print('kirocrew 0.1.0'); sys.exit(0)\n"
        f"if a[-1:] == ['--help'] and a[:2] == ['pod', 'up']: print({up_help!r}); sys.exit(0)\n"
        f"if a[-1:] == ['--help']: print({pod_help!r}); sys.exit(0)\n"
        "sys.exit(2)\n"
    )
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    pass_the_kernel_probe(tmp_path / "site")
    return tmp_path / "site"


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "home" / "kirocrew-host-pods"))
    monkeypatch.setattr(job_mod, "SYSTEMD_MARK", str(tmp_path / "not-booted-with-systemd"))
    monkeypatch.setattr(job_mod, "bootstrap_python", lambda: sys.executable)
    # The runner a detached Linux host needs, on a Mac runner too (which reads ``launchd``).
    monkeypatch.setattr(job_mod, "pod_runner", lambda: "detached")
    return tmp_path


def _on_host(
    host: Path,
    site: str,
    body: str,
    *,
    python: str = "sys.executable",
    extra_env: Optional[dict] = None,
) -> Any:
    """Run *body* in a child, as the host job would: its own process, the host's HOME.

    The driver probe asks the installed ``kirocrew`` for its help, which this suite's
    service floor refuses in the test process; on a host the job runs in its own process.
    """
    code = (
        textwrap.dedent(f"""
        import json, sys, subprocess
        sys.path.insert(0, {str(Path(job_mod.__file__).parent)!r})
        import host_pod_job as j
        j.ROOT = {str(host / "home" / "kirocrew-host-pods")!r}
        j.SYSTEMD_MARK = {str(host / "not-booted-with-systemd")!r}
        # The runner a Linux host needs, on a Mac runner too (which reads ``launchd``):
        # the fixture's patch of ``pod_runner`` does not reach this child process.
        j.pod_runner = lambda: "systemd" if j.backend() == "systemd" else "detached"
        """)
        + (f"j.bootstrap_python = lambda: {python}\n" if python else "")
        + textwrap.dedent(body)
    )
    env = {
        "HOME": str(host / "home"),
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": site,
        job_mod.BACKEND_ENV: "detached",
        "KCHP_LOGIN_PATH": "",
        **(extra_env or {}),
    }
    done = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        cwd=str(host),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,  # flake-ok: a bound on a child that runs three short probes
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


_CHOOSE = "print(json.dumps(j.choose_driver()))\n"


def test_an_able_installed_kirocrew_is_the_driver(host) -> None:
    choice = _on_host(host, str(_launcher(host)), _CHOOSE)
    assert choice["driver"] == "installed" and choice["bin"].endswith("/kirocrew")
    assert "detached runner" in choice["reason"]


_UNIT_HOST = {job_mod.BACKEND_ENV: "systemd"}


def test_an_installed_kirocrew_without_this_hosts_runner_is_not_used(host) -> None:
    site = str(_launcher(host, runners=("detached",)))
    choice = _on_host(host, site, _CHOOSE, extra_env=_UNIT_HOST)
    assert choice["driver"] == "bootstrap" and "no systemd runner" in choice["reason"]


def test_a_linux_host_without_systemd_bootstraps_the_detached_runner(host) -> None:
    """A sent checkout carries the detached runner, so such a host needs only a Python."""
    site = str(_launcher(host, runners=("unit",)))
    choice = _on_host(host, site, _CHOOSE)
    assert choice["driver"] == "bootstrap" and "no detached runner" in choice["reason"]
    choice = _on_host(host, site, _CHOOSE, python='""')
    assert choice["driver"] == "none" and "no Python 3.12 or newer" in choice["reason"]


def test_a_systemd_host_without_lingering_reads_none_and_says_to_turn_it_on(host) -> None:
    """The pod CLI there runs a pod as a user unit, which stops with the last session."""
    mark = host / "run-systemd-system"
    mark.mkdir()
    body = f"""
    j.SYSTEMD_MARK = {str(mark)!r}
    j._linger_now = lambda: False
    print(json.dumps({{"runner": j.pod_runner(), "choice": j.choose_driver()}}))
    """
    controls = {job_mod.SUDO_ENV: "no", job_mod.BACKEND_ENV: ""}
    seen = _on_host(host, str(_launcher(host)), body, extra_env=controls)
    assert seen["runner"] == "detached" and seen["choice"]["driver"] == "none"
    facts = _facts(driver=seen["choice"]["driver"], systemd=True, pod_runner="detached")
    assert any("loginctl enable-linger" in line for line in ha.read_preflight(facts)["missing"])


def test_an_installed_kirocrew_that_cannot_start_falls_through_to_the_bootstrap(host) -> None:
    """A launcher whose interpreter is gone reads as no version, and the probe goes on."""
    launcher = host / "home" / ".local" / "bin" / "kirocrew"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/no/such/python3\n", encoding="utf-8")
    launcher.chmod(0o755)
    body = """
    real_run = j.run
    def _run(argv, **kw):
        if argv[1:2] == ["ls-remote"]:
            return subprocess.CompletedProcess(argv, 2, "", "")
        return real_run(argv, **kw)
    j.run = _run
    seen = j.probe("https://github.com/kirodotdev/KiroCrew.git")
    print(json.dumps({"kirocrew": seen["kirocrew"], "driver": seen["driver"],
                      "reason": seen["driver_reason"]}))
    """
    pass_the_kernel_probe(host / "probe-site")
    seen = _on_host(host, str(host / "probe-site"), body, extra_env={"SHELL": "/bin/sh"})
    assert seen["kirocrew"] == "" and seen["driver"] == "bootstrap"
    assert "cannot run" in seen["reason"]


def test_an_installed_kirocrew_without_an_option_the_job_passes_is_not_used(host) -> None:
    site = _launcher(host, up_help="usage: kirocrew pod up NAME --checkout DIR --json")
    choice = _on_host(host, str(site), _CHOOSE, extra_env=_UNIT_HOST)
    assert choice["driver"] == "bootstrap" and "--provision, --no-token" in choice["reason"]


def test_an_installed_kirocrew_whose_verbs_take_no_expected_checkout_is_not_used(host) -> None:
    """Every verb that acts by name runs guarded; a driver without the guard is replaced."""
    site = _launcher(host, pod_help="verbs: up status url api token down logs restart")
    choice = _on_host(host, str(site), _CHOOSE, extra_env=_UNIT_HOST)
    assert choice["driver"] == "bootstrap" and "--expect-checkout" in choice["reason"]


def test_no_installed_kirocrew_and_no_python_is_none(host) -> None:
    choice = _on_host(host, "", _CHOOSE, python='""', extra_env=_UNIT_HOST)
    assert choice["driver"] == "none" and "no Kiro Crew is installed" in choice["reason"]
    assert _on_host(host, "", _CHOOSE, extra_env=_UNIT_HOST)["driver"] == "bootstrap"


def test_a_failing_installed_driver_falls_back_once_and_says_so(host) -> None:
    (host / "wt").mkdir()
    body = f"""
    calls = []
    real_run = j.run
    def _run(argv, **kw):
        if argv[1:3] == ["pod", "up"] and argv[3] != "--help":
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 2, "", "error: unrecognized arguments")
        return real_run(argv, **kw)
    j.run = _run
    j.bootstrap = lambda tree, deadline: "/boot/kirocrew"
    real_able = j.able
    j.able = lambda b, r: "" if b == "/boot/kirocrew" else real_able(b, r)
    j.must = lambda argv, code, **k: '{{"status": "up"}}'
    out = j.up_pod("pod-a", {str(host / "wt")!r}, j.time.monotonic() + 600)
    print(json.dumps({{"out": out, "calls": len(calls), "state": j.read_state("pod-a")}}))
    """
    seen = _on_host(host, str(_launcher(host)), body)
    assert seen["out"] == '{"status": "up"}' and seen["calls"] == 1
    state = seen["state"]
    assert state["driver"] == "bootstrap" and state["driver_bin"] == "/boot/kirocrew"
    assert "could not run this pod (unrecognized arguments)" in state["driver_reason"]


_UP_RECORDING = """
ups = []
real_run = j.run
def _run(argv, **kw):
    if argv[1:3] == ["pod", "up"] and "--help" not in argv:
        ups.append(j.pod_env().get("KIROCREW_POD_BIN", ""))
        return subprocess.CompletedProcess(argv, 0, '{"status": "up"}', "")
    return real_run(argv, **kw)
j.run = _run
def _up(tree):
    try:
        out = {"out": j.up_pod("pod-a", tree, j.time.monotonic() + 600)}
    except j.JobError as exc:
        out = {"code": exc.code, "detail": exc.detail}
    out.update(ups=ups, state=j.read_state("pod-a"))
    print(json.dumps(out))
"""


def _tree(host: Path, *, sign_in: bool) -> Path:
    tree = host / "wt"
    (tree / "src" / "kiro_crew" / "pod").mkdir(parents=True)
    if sign_in:
        (tree / "src" / "kiro_crew" / "pod" / "sign_in.py").write_text("", encoding="utf-8")
    return tree


def test_an_attached_host_refuses_a_commit_whose_boot_cannot_sign_out(host) -> None:
    """The boot runs the sent checkout's code, which applies ``--sign-in`` only with
    ``pod/sign_in.py``: without it the pod would take the machine user's own sign-in."""
    tree = _tree(host, sign_in=False)
    body = (
        _UP_RECORDING
        + 'j.choose_driver = lambda: {"driver": "installed", "reason": "r", "bin": "/k/kirocrew"}\n'
        + f"_up({str(tree)!r})\n"
    )
    seen = _on_host(host, "", body, extra_env={"KCHP_CONFINE": "1"})
    assert seen["code"] == "driver_unsupported" and "signed out" in seen["detail"]
    assert seen["ups"] == [] and seen["state"].get("pod_up_ran") is not True


def test_a_macos_pod_boots_the_driver_its_up_verified(host) -> None:
    """The plist boots ``KIROCREW_POD_BIN``, so the up hands it the driver it chose."""
    tree = _tree(host, sign_in=True)
    body = (
        _UP_RECORDING
        + 'j.pod_runner = lambda: "launchd"\n'
        + 'j.choose_driver = lambda: {"driver": "installed", "reason": "r", "bin": "/k/kirocrew"}\n'
        + f"_up({str(tree)!r})\n"
    )
    seen = _on_host(host, "", body, extra_env={"KCHP_CONFINE": "1"})
    assert seen["out"] == '{"status": "up"}' and seen["ups"] == ["/k/kirocrew"]


def test_a_bootstrap_of_a_commit_without_the_checkout_guard_starts_no_pod(host) -> None:
    """A sent commit whose own ``kirocrew`` predates ``--expect-checkout`` would boot a pod
    that no guarded read, restart or ``down`` could act on: it is refused before the boot."""
    tree = _tree(host, sign_in=True)
    body = (
        _UP_RECORDING
        + 'j.choose_driver = lambda: {"driver": "bootstrap", "reason": "r", "bin": ""}\n'
        + 'j.bootstrap = lambda tree, deadline: "/boot/kirocrew"\n'
        + 'j.able = lambda b, r: "no --expect-checkout on pod token"\n'
        + f"_up({str(tree)!r})\n"
    )
    seen = _on_host(host, "", body)
    assert seen["code"] == "driver_unsupported", seen
    assert "--expect-checkout" in seen["detail"]
    assert seen["ups"] == [] and seen["state"].get("pod_up_ran") is not True


def test_the_bootstrap_refuses_a_commit_without_the_runner_this_host_needs(host) -> None:
    tree = host / "wt"
    (tree / "src" / "kiro_crew" / "pod").mkdir(parents=True)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600)
    assert caught.value.code == "driver_unsupported" and "detached" in caught.value.detail


def _installed_tree(host: Path, project: str) -> Path:
    """A checkout with the runner, a ``pyproject.toml`` and a venv installed from *project*."""
    import hashlib

    tree = host / "wt"
    (tree / "src" / "kiro_crew" / "pod").mkdir(parents=True)
    (tree / "src" / "kiro_crew" / "pod" / "detached.py").write_text("", encoding="utf-8")
    (tree / "pyproject.toml").write_text("deps = ['a']\n", encoding="utf-8")
    for name in ("kirocrew", "python"):
        path = tree / ".venv" / "bin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n", encoding="utf-8")
        path.chmod(0o755)
    mark = tree / ".venv" / job_mod.INSTALLED_MARK
    mark.write_text(hashlib.sha256(project.encode()).hexdigest(), encoding="utf-8")
    return tree


def _installs(monkeypatch, *, cwds: Optional[list] = None) -> list:
    """Record each venv and pip step of a bootstrap, as ``run`` and ``must`` see them, and
    into *cwds* the folder each install of the checkout runs in."""
    ran: list = []

    def _note(argv: list, kwargs: dict) -> None:
        ran.append(argv)
        if cwds is not None and "-e" in argv:
            cwds.append(kwargs.get("cwd", ""))

    def _run(argv: list, **k: Any) -> Any:
        _note(argv, k)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(job_mod, "run", _run)
    monkeypatch.setattr(job_mod, "must", lambda argv, *a, **k: _note(argv, k) or "")
    return ran


def _pip_installs(ran: list) -> list:
    """The ``pip install`` of the checkout in *ran*, each from ``-e`` on."""
    return [a[a.index("-e") :] for a in ran if "-e" in a]


def test_the_bootstrap_reuses_a_venv_the_checkout_already_has(host, monkeypatch) -> None:
    tree = _installed_tree(host, "deps = ['a']\n")
    monkeypatch.setattr(job_mod, "run", lambda *a, **k: pytest.fail("installed again"))
    monkeypatch.setattr(job_mod, "must", lambda *a, **k: pytest.fail("installed again"))
    bin_ = tree / ".venv" / "bin" / "kirocrew"
    assert job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600) == str(bin_)


def test_a_rebuild_whose_dependencies_changed_installs_them_again(host, monkeypatch) -> None:
    tree = _installed_tree(host, "deps = ['old']\n")
    ran = _installs(monkeypatch)
    assert job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600).endswith("/kirocrew")
    assert _pip_installs(ran) == [["-e", str(tree)]]
    again = (tree / ".venv" / job_mod.INSTALLED_MARK).read_text(encoding="utf-8")
    assert job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600)
    assert len(_pip_installs(ran)) == 1 and again == job_mod._project_hash(str(tree))


def test_a_rebuild_whose_setup_cfg_changed_installs_again(host, monkeypatch) -> None:
    """The dependencies live in ``setup.cfg``, so a change there alone installs again."""
    tree = _installed_tree(host, "deps = ['a']\n")
    ran = _installs(monkeypatch)
    job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600)
    (tree / "setup.cfg").write_text("[options]\ninstall_requires = b\n", encoding="utf-8")
    job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600)
    assert _pip_installs(ran) == [["-e", str(tree)]]


def test_a_failed_install_leaves_no_mark_to_reuse(host, monkeypatch) -> None:
    """A failed install of B leaves no mark, so a retry of A installs A again."""
    tree = _installed_tree(host, "deps = ['a']\n")
    (tree / "pyproject.toml").write_text("deps = ['b']\n", encoding="utf-8")
    ran = _installs(monkeypatch)

    def _broken(argv: list, *a: Any, **k: Any) -> str:
        raise job_mod.JobError("bootstrap_failed", "pip failed")

    monkeypatch.setattr(job_mod, "must", _broken)
    with pytest.raises(job_mod.JobError):
        job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600)
    assert not (tree / ".venv" / job_mod.INSTALLED_MARK).exists()
    (tree / "pyproject.toml").write_text("deps = ['a']\n", encoding="utf-8")
    ran = _installs(monkeypatch)
    job_mod.bootstrap(str(tree), job_mod.time.monotonic() + 600)
    assert _pip_installs(ran) == [["-e", str(tree)]]


def test_a_macos_restart_boots_the_pods_own_driver(host, monkeypatch) -> None:
    """A restart writes the plist again, which boots ``KIROCREW_POD_BIN``: the recorded driver."""
    driver = host / "wt" / ".venv" / "bin" / "kirocrew"
    driver.parent.mkdir(parents=True)
    driver.write_text("#!/bin/sh\n", encoding="utf-8")
    driver.chmod(0o755)
    monkeypatch.setenv(job_mod.job_up.POD_BIN_ENV, "")
    monkeypatch.setattr(job_mod, "pod_runner", lambda: "launchd")
    job_mod.write_state("pod-a", driver_bin=str(driver))
    seen: list = []

    def _own(bin_: str, verb: str, *_a: Any, **_k: Any) -> dict:
        seen.append((bin_, verb, os.environ.get(job_mod.job_up.POD_BIN_ENV)))
        return {"status": "up"}

    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    monkeypatch.setattr(job_mod, "own_json", _own)
    monkeypatch.setattr(job_mod, "pod_json", lambda *a, **k: {"health": 200})
    monkeypatch.setattr(job_mod, "pinned_here", lambda *a: True)
    job_mod.restart("pod-a")
    assert seen == [(str(driver), "restart", str(driver))]


@pytest.mark.parametrize(("domain", "driver"), [(0, "installed"), (113, "none")])
def test_a_mac_without_the_users_desktop_session_reads_none(
    host, monkeypatch, domain, driver
) -> None:
    """A launchd pod runs in ``gui/<uid>``, there only while that user is logged in."""
    import pwd

    def _run(argv: list, **_k: Any) -> Any:
        assert argv[0] == "launchctl"
        return subprocess.CompletedProcess(argv, domain, "", "")

    monkeypatch.setattr(job_mod, "run", _run)
    monkeypatch.setattr(job_mod, "pod_runner", lambda: "launchd")
    monkeypatch.setattr(job_mod, "installed_kirocrew", lambda: str(host / "kirocrew"))
    monkeypatch.setattr(job_mod, "able", lambda b, r: "")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("a child started"))
    seen = job_mod.choose_driver()
    assert seen["driver"] == driver
    if driver == "none":
        user = pwd.getpwuid(os.getuid()).pw_name
        assert user in seen["reason"] and "logged in to the desktop" in seen["reason"]
        assert seen["desktop_session"] is False


def test_the_bootstrap_python_is_one_that_can_make_a_venv(tmp_path, monkeypatch) -> None:
    """A Python new enough but without ``ensurepip`` (a distribution's split venv package)
    is passed over for the next one."""
    real = sys.executable
    bad = tmp_path / "a" / "python3"
    good = tmp_path / "b" / "python3"
    for path, guard in ((bad, 'case "$2" in *ensurepip*) exit 1;; esac\n'), (good, "")):
        path.parent.mkdir(parents=True)
        path.write_text(
            "#!/bin/sh\n" + guard + "exec " + shlex.quote(real) + ' "$@"\n', encoding="utf-8"
        )
        path.chmod(0o755)
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "root"))
    monkeypatch.setattr(job_mod, "installed_kirocrew", lambda: "")
    pythons = {"python3": [str(bad), str(good)]}
    monkeypatch.setattr(job_mod.job_env, "which_all", lambda n, _f="": pythons.get(n, []))
    monkeypatch.setattr(job_mod.job_env, "_READ", {"dirs": [], "node": ""})
    assert job_mod.bootstrap_python() == str(good)


# ── an attached host never runs sudo ──


@pytest.mark.parametrize(("linger", "expected"), [(False, "detached"), (True, "systemd")])
def test_an_attached_hosts_job_uses_a_unit_only_where_lingering_is_on(
    tmp_path, monkeypatch, linger, expected
) -> None:
    mark = tmp_path / "systemd"
    mark.mkdir()
    monkeypatch.setattr(job_mod, "SYSTEMD_MARK", str(mark))
    monkeypatch.delenv(job_mod.BACKEND_ENV, raising=False)
    monkeypatch.setenv(job_mod.SUDO_ENV, "no")
    monkeypatch.setattr(job_mod, "_DECIDED", {})
    monkeypatch.setattr(job_mod, "_linger_now", lambda: linger)
    assert job_mod.backend() == expected
    monkeypatch.setenv(job_mod.SUDO_ENV, "")
    assert job_mod.backend() == "systemd"


def test_an_attached_hosts_job_never_runs_sudo_for_lingering(monkeypatch) -> None:
    ran: list[list[str]] = []

    def _run(argv: list, **_k: Any) -> Any:
        ran.append(argv)
        out = "u\n" if argv[0] == "id" else "Linger=no\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(job_mod, "run", _run)
    monkeypatch.setenv(job_mod.SUDO_ENV, "no")
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.ensure_linger()
    assert caught.value.code == "no_linger" and not any(a[0] == "sudo" for a in ran)


# ── the gateway's reading of the preflight ──


def _facts(**over: Any) -> dict:
    base = {
        "platform": "Linux",
        "arch": "x86_64",
        "systemd": False,
        "linger": False,
        "runner": "detached",
        "pod_runner": "detached",
        "git": "git version 2.39.2",
        "python": "3.9",
        "node": "v22.12.0",
        "npm": True,
        "kirocrew": "kirocrew 0.1.0",
        "driver": "bootstrap",
        "driver_reason": "the installed Kiro Crew has no detached runner; the sent checkout is used",
        "egress": True,
        "free_bytes": 40 * 1024**3,
    }
    base.update(over)
    return base


def test_a_ready_host_reads_ok_with_its_driver() -> None:
    seen = ha.read_preflight(_facts())
    assert seen["ok"] and seen["missing"] == [] and seen["driver"] == "bootstrap"
    assert "no detached runner" in seen["driver_reason"] and seen["free_gib"] == 40.0


@pytest.mark.parametrize(
    ("over", "words"),
    [
        ({"platform": "FreeBSD"}, "pods run on Linux and macOS hosts"),
        ({"git": "git version 2.20.1"}, "git 2.25"),
        ({"driver": "none", "pod_runner": "systemd"}, "Python 3.12"),
        ({"driver": "none", "systemd": True}, "loginctl enable-linger"),
        ({"driver": "none"}, "the detached runner"),
        (
            {
                "driver": "none",
                "pod_runner": "launchd",
                "desktop_session": False,
                "driver_reason": "this Mac has no launchd session for ann (gui/501), where a "
                "pod runs: ann must be logged in to the desktop",
            },
            "Log in to the desktop on this Mac: this Mac has no launchd session for ann",
        ),
        ({"node": ""}, "Node.js"),
        ({"free_bytes": 1024**3}, "GiB free"),
    ],
)
def test_each_lack_is_one_sentence(over, words) -> None:
    seen = ha.read_preflight(_facts(**over))
    assert not seen["ok"] and len(seen["missing"]) == 1 and words in seen["missing"][0]


@pytest.mark.parametrize("node", ["v18.19.0", "v20.11.0", "v22.11.0"])
def test_a_node_below_the_dashboards_floor_is_named_with_the_floor(node) -> None:
    seen = ha.read_preflight(_facts(node=node))
    assert not seen["ok"] and seen["missing"] == [
        f"Install Node.js 22.12.0 or newer with npm (this host has {node}): a pod builds its "
        "dashboard there."
    ]


def test_the_host_jobs_node_floor_is_the_gateways() -> None:
    from kiro_crew.cloud import host_pod_job_env
    from kiro_crew.constants import MIN_NODE_VERSION

    assert host_pod_job_env.NODE_MIN == MIN_NODE_VERSION


def test_no_egress_is_a_warning_not_a_refusal() -> None:
    seen = ha.read_preflight(_facts(egress=False))
    assert seen["ok"] and seen["warnings"]


def test_the_probe_verb_is_a_fixed_script() -> None:
    from kiro_crew.cloud import ec2
    from kiro_crew.cloud import host_pod_scripts as hps

    assert (
        hps.script("probe", ec2.PUBLIC_REPO_URL)
        .rstrip()
        .endswith("probe https://github.com/kirodotdev/KiroCrew.git")
    )
    with pytest.raises(hps.ScriptRefused):
        hps.script("probe", "file:///etc")


# ── the pod runs the way its job does ──


_UNIT_WRITING_POD_UP = """
import os, sys
if os.environ.get("KIROCREW_POD_BACKEND") != "detached":
    units = os.path.join(os.path.expanduser("~"), ".config", "systemd", "user")
    os.makedirs(units, exist_ok=True)
    open(os.path.join(units, "kirocrew-pod@.service"), "w").close()
print('{"status": "up", "port": 1, "health": 200}')
"""


@pytest.mark.parametrize(("linger", "unit"), [(False, False), (True, True)])
def test_a_pod_on_a_host_without_lingering_runs_detached_and_writes_no_unit(
    tmp_path, linger, unit
) -> None:
    """A systemd host reached with no sudo: without lingering the job runs detached, and the
    pod CLI it starts is told to as well, so systemd cannot stop the pod with the last
    session. With lingering on, a unit is allowed for both."""
    mark = tmp_path / "run-systemd-system"
    mark.mkdir()
    (tmp_path / "home").mkdir()
    stub = tmp_path / "pod-cli"
    stub.write_text(f"#!{sys.executable}\n{_UNIT_WRITING_POD_UP}", encoding="utf-8")
    stub.chmod(0o755)
    body = f"""
    j.SYSTEMD_MARK = {str(mark)!r}
    j._linger_now = lambda: {linger}
    out = j.run([{str(stub)!r}, "pod", "up", "x"], timeout=60).stdout
    print(json.dumps({{"backend": j.backend(), "runner": j.pod_runner(),
                       "pod_env": j.env().get(j.BACKEND_ENV, ""), "out": out}}))
    """
    seen = _on_host(tmp_path, "", body, extra_env={job_mod.SUDO_ENV: "no", job_mod.BACKEND_ENV: ""})
    assert seen["backend"] == seen["runner"] == ("systemd" if linger else "detached")
    assert seen["pod_env"] == ("" if linger else "detached")
    units = tmp_path / "home" / ".config" / "systemd" / "user"
    assert units.exists() is unit
