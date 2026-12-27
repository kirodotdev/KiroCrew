"""Where the host job finds a host's tools: the fixed PATH and the user's login PATH.

What is pinned: a tool a per-user version manager put on the login ``PATH`` alone is found
(the login shell prints its ``PATH`` with no terminal, within its time); the fixed ``PATH``
keeps first claim on every name; the newest Node.js wins, the first of major 20 or later
first, and its folder leads the ``PATH`` the job's children get; the preflight reads the
login ``PATH`` afresh and keeps it for the verbs after it, which never start the shell; a
job hands what it read to the jobs it starts; and the preflight says which ``PATH`` each
tool came from.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from kiro_crew.apps import hosts_attach as ha
from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_env as job_env

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")


def _exe(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _login_shell(tmp_path: Path, login_dir: Path, *, count: Path | None = None) -> Path:
    """A login shell whose profile puts *login_dir* on ``PATH``: ``$SHELL -l -c CMD`` runs it."""
    tally = f'echo x >> "{count}"\n' if count else ""
    return _exe(
        tmp_path / "shells" / "fake-login",
        "#!/bin/sh\n"
        + tally
        + f'[ "$1" = "-l" ] || exit 9\n[ -t 0 ] && exit 8\nPATH="{login_dir}:$PATH"\n'
        'export PATH\nshift\nexec /bin/sh "$@"\n',
    )


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """A home whose fixed PATH holds an old Node.js, and whose login PATH a newer one."""
    home = tmp_path / "home"
    base = tmp_path / "base-bin"
    login = home / ".version-manager" / "bin"
    _exe(base / "node", "#!/bin/sh\necho v16.20.2\n")
    _exe(login / "node", "#!/bin/sh\necho v22.12.0\n")
    _exe(login / "npm", "#!/bin/sh\necho 10.2.4\n")
    _exe(login / "only-on-login", "#!/bin/sh\nexit 0\n")
    count = tmp_path / "logins"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", str(_login_shell(tmp_path, login, count=count)))
    monkeypatch.delenv(job_env.LOGIN_PATH_ENV, raising=False)
    monkeypatch.setattr(job_env, "BASE_DIRS", (str(base),))
    monkeypatch.setattr(job_env, "_READ", {})
    root = home / "kirocrew-host-pods"
    monkeypatch.setattr(job_mod, "ROOT", str(root))
    return {"home": home, "base": base, "login": login, "count": count, "root": root}


def _logins(host: dict) -> int:
    path = host["count"]
    return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0


def test_a_tool_on_the_login_path_alone_is_found_and_says_so(host) -> None:
    found = job_env.which("only-on-login", str(host["root"]))
    assert found == str(host["login"] / "only-on-login")
    assert job_env.origin(found, str(host["root"])) == job_env.LOGIN
    assert job_env.origin(str(host["base"] / "node"), str(host["root"])) == job_env.NON_LOGIN
    assert job_env.which("no-such-tool", str(host["root"])) == ""


def test_the_fixed_path_keeps_first_claim_and_the_newer_node_is_chosen(host) -> None:
    root = str(host["root"])
    assert job_env.which_all("node", root) == [
        str(host["base"] / "node"),
        str(host["login"] / "node"),
    ]
    assert job_env.best_node(root) == str(host["login"] / "node")
    assert job_mod.env()["PATH"].split(os.pathsep)[:2] == [str(host["login"]), str(host["base"])]


def test_a_node_below_the_floor_is_passed_over_for_a_later_one(host) -> None:
    _exe(host["base"] / "node", "#!/bin/sh\necho v20.19.0\n")
    assert job_env.best_node(str(host["root"])) == str(host["login"] / "node")


def test_the_newest_node_wins_when_none_is_new_enough(host) -> None:
    _exe(host["login"] / "node", "#!/bin/sh\necho v18.19.0\n")
    assert job_env.best_node(str(host["root"])) == str(host["login"] / "node")


def test_the_login_shell_runs_with_no_terminal_once_and_its_answer_is_kept(host) -> None:
    root = str(host["root"])
    job_env.refresh(root)
    assert _logins(host) == 1
    kept = json.loads((host["root"] / job_env.CACHE_NAME).read_text(encoding="utf-8"))
    assert str(host["login"]) in kept["path"].split(os.pathsep)
    # A later verb is a new process: it reads what the preflight kept, starting no shell.
    job_env._READ.clear()
    assert job_env.login_dirs(root) == [str(host["login"])]
    assert _logins(host) == 1
    # A job hands what it read to the jobs it starts.
    assert job_env.handed_env(root) == {job_env.LOGIN_PATH_ENV: str(host["login"])}


def test_a_handed_login_path_wins_and_starts_no_shell(host, monkeypatch) -> None:
    monkeypatch.setenv(job_env.LOGIN_PATH_ENV, "")
    assert job_env.login_dirs(str(host["root"])) == []
    assert _logins(host) == 0 and job_env.which("only-on-login", str(host["root"])) == ""


def test_a_login_shell_that_hangs_or_fails_reads_no_login_path(tmp_path, host, monkeypatch) -> None:
    monkeypatch.setattr(job_env, "LOGIN_SECS", 1)  # flake-ok: the bound being tested
    monkeypatch.setenv("SHELL", str(_exe(tmp_path / "slow-shell", "#!/bin/sh\nsleep 30\n")))
    assert job_env.read_login_path() == ""
    monkeypatch.setenv("SHELL", str(tmp_path / "missing-shell"))
    assert job_env._shell() == "/bin/sh"


def test_the_preflight_finds_python_and_node_on_the_login_path_and_names_where(
    tmp_path, host
) -> None:
    """The run-2 host: an old Python and no new Node.js on the fixed PATH, newer ones on the
    login PATH alone. The driver is the bootstrap, not ``none``."""
    from test_host_pod_driver import _UNIT_HOST, _on_host

    _exe(host["base"] / "python3", "#!/bin/sh\nexit 1\n")
    (host["base"] / "git").symlink_to("/usr/bin/git")
    (host["login"] / "python3.12").symlink_to(sys.executable)
    body = f"""
    j.job_env.BASE_DIRS = ({str(host["base"])!r},)
    real = j.run
    def _run(argv, **kw):
        if "ls-remote" in argv:
            return subprocess.CompletedProcess(argv, 0, "", "")
        return real(argv, **kw)
    j.run = _run
    print(json.dumps(j.probe("https://github.com/kirodotdev/KiroCrew.git")))
    """
    shell = os.environ["SHELL"]
    facts = _on_host(tmp_path, "", body, python="", extra_env={"SHELL": shell, **_UNIT_HOST})
    assert facts["driver"] == "bootstrap", facts["driver_reason"]
    assert facts["node"] == "v22.12.0" and facts["npm"] is True
    assert facts["tool_paths"] == {
        "git": "non_login",
        "node": "login",
        "npm": "login",
        "kirocrew": "",
        "python": "login",
    }
    seen = ha.read_preflight(facts)
    assert seen["ok"] and seen["tool_paths"]["python"] == "login"


def test_a_public_repository_check_that_times_out_reads_no_egress(tmp_path, host) -> None:
    """A firewall that drops the public check is a warning, as a refused connection is."""
    from test_host_pod_driver import _UNIT_HOST, _on_host

    (host["base"] / "git").symlink_to("/usr/bin/git")
    (host["login"] / "python3.12").symlink_to(sys.executable)
    body = f"""
    j.job_env.BASE_DIRS = ({str(host["base"])!r},)
    real = j.run
    def _run(argv, **kw):
        if "ls-remote" in argv:
            raise j.JobError("timed_out")
        return real(argv, **kw)
    j.run = _run
    print(json.dumps(j.probe("https://github.com/kirodotdev/KiroCrew.git")))
    """
    on = {"SHELL": os.environ["SHELL"], **_UNIT_HOST}
    facts = _on_host(tmp_path, "", body, python="", extra_env=on)
    assert facts["egress"] is False and facts["node"] == "v22.12.0"
    seen = ha.read_preflight(facts)
    assert seen["ok"] and seen["warnings"]


def test_the_provisioner_builds_with_the_node_the_preflight_read(host, monkeypatch) -> None:
    """A version manager's older Node under ``~`` would lead the provisioner's own search;
    the job names the Node it checked (``KIROCREW_NODE_BIN_DIR``), which comes first."""
    _exe(host["home"] / ".nvm" / "versions" / "node" / "v18.19.0" / "bin" / "node", "#!/bin/sh\n")
    env = job_mod.pod_env()
    assert env["KIROCREW_NODE_BIN_DIR"] == str(host["login"])
    from kiro_crew.env import node_bin_dirs

    monkeypatch.setenv("KIROCREW_NODE_BIN_DIR", env["KIROCREW_NODE_BIN_DIR"])
    node_bin_dirs.cache_clear()  # read once a process; this test's environment is its own
    try:
        assert node_bin_dirs()[0] == str(host["login"])
    finally:
        node_bin_dirs.cache_clear()
