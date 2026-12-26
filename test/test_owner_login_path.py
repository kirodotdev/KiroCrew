"""The owner's login ``PATH`` folders reach the attach lane's ssh children, appended only.

Pinned: a ProxyCommand helper that sits only in a login ``PATH`` folder resolves under the
``PATH`` the attach lane's ssh gets; a program of the same name earlier in the ``PATH`` ssh
already had still wins (so the folders are appended, never prepended); no other child of
the gateway gets the longer ``PATH``; and the login shell is read once, with no terminal,
within its time limit.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.cloud import owner_login_path as olp
from kiro_crew.cloud import ssh_pod_transport as st
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")


def _tool(folder: Path, name: str, says: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(f"#!/bin/sh\necho {says}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture()
def spawned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Capture the env the attach lane's ssh would be started with; start nothing."""
    seen: dict[str, Any] = {}
    base = tmp_path / "base"
    base.mkdir()

    def fake_argv_env(argv: list[str]) -> tuple[list[str], dict[str, str]]:
        head = seen.get("head", "/usr/bin/ssh")
        return [head, *argv[1:]], {"PATH": f"{base}:/usr/bin:/bin", "HOME": str(tmp_path)}

    def fake_popen(head: Any, env: dict[str, str], **_k: Any) -> Any:
        seen["env"] = dict(env)
        return None

    monkeypatch.setattr("kiro_crew.instances.token_mint.ssh_spawn_argv_env", fake_argv_env)
    monkeypatch.setattr("kiro_crew.instances.token_mint.popen_one_shot_ssh", fake_popen)
    seen["base"] = base
    return seen


def _resolve(name: str, env: dict[str, str]) -> str:
    """What a ProxyCommand's shell runs for *name* under the ssh child's ``PATH``."""
    done = subprocess.run(
        ["/bin/sh", "-c", f"{name}"],
        env={"PATH": env["PATH"]},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    return done.stdout.strip()


def test_a_helper_only_on_the_login_path_is_found(spawned, monkeypatch, tmp_path) -> None:
    login = tmp_path / "login-bin"
    _tool(login, "proxy-helper", "from-login")
    monkeypatch.setenv(olp.LOGIN_PATH_ENV, f"{login}:/usr/bin")
    st._spawn(["ssh", "-G", "box"])
    env = spawned["env"]
    assert env["PATH"].split(os.pathsep)[-1] == str(login)
    assert _resolve("proxy-helper", env) == "from-login"


def test_a_program_earlier_on_the_base_path_still_wins(spawned, monkeypatch, tmp_path) -> None:
    login = tmp_path / "login-bin"
    _tool(login, "proxy-helper", "from-login")
    _tool(spawned["base"], "proxy-helper", "from-base")
    monkeypatch.setenv(olp.LOGIN_PATH_ENV, str(login))
    st._spawn(["ssh", "-G", "box"])
    env = spawned["env"]
    parts = env["PATH"].split(os.pathsep)
    assert parts.index(str(spawned["base"])) < parts.index(str(login))
    assert _resolve("proxy-helper", env) == "from-base"


def test_a_folder_already_on_the_path_is_not_added_again(monkeypatch, tmp_path) -> None:
    login = tmp_path / "login-bin"
    login.mkdir()
    monkeypatch.setenv(olp.LOGIN_PATH_ENV, f"{login}:/usr/bin")
    assert olp.appended(f"/usr/bin:{login}") == f"/usr/bin:{login}"
    assert olp.appended("/bin") == f"/bin:{login}:/usr/bin"


def test_no_other_child_of_the_gateway_gets_the_longer_path(monkeypatch, tmp_path) -> None:
    from kiro_crew.deploy.engine import tool_spawn_env
    from kiro_crew.instances import token_mint

    login = tmp_path / "login-bin"
    login.mkdir()
    monkeypatch.setenv(olp.LOGIN_PATH_ENV, str(login))
    before = os.environ.get("PATH", "")
    _head, tunnel_env = token_mint.ssh_spawn_argv_env(["ssh", "-V"])
    assert str(login) not in tunnel_env.get("PATH", "").split(os.pathsep)
    assert str(login) not in tool_spawn_env("/bin/sh").get("PATH", "").split(os.pathsep)
    olp.appended(before)
    assert os.environ.get("PATH", "") == before


def test_a_login_folder_the_trust_check_refused_is_not_added(spawned, monkeypatch, tmp_path):
    from kiro_crew.deploy import engine

    refused = tmp_path / "refused-bin"
    _tool(refused, "session-manager-plugin", "refused-copy")
    linked = tmp_path / "linked-bin"
    linked.symlink_to(refused)
    kept = tmp_path / "kept-bin"
    kept.mkdir()
    # A fallback dir the last trust check did not approve, reached by its own name and
    # through a link in the owner's login PATH.
    monkeypatch.setattr(engine, "_aws_bin_dirs", lambda: (str(refused),))
    monkeypatch.setattr(engine, "_TRUSTED_AWS_BIN_DIRS", ())
    monkeypatch.setenv(olp.LOGIN_PATH_ENV, f"{refused}:{linked}:{kept}")
    st._spawn(["ssh", "-G", "box"])
    parts = spawned["env"]["PATH"].split(os.pathsep)
    assert str(refused) not in parts and str(linked) not in parts
    assert parts[-1] == str(kept)
    assert _resolve("session-manager-plugin", spawned["env"]) != "refused-copy"


def test_a_folder_refused_for_one_tool_is_not_added(monkeypatch, tmp_path) -> None:
    from kiro_crew.deploy import engine

    login = tmp_path / "login-bin"
    login.mkdir()
    monkeypatch.setattr(engine, "_aws_bin_dirs", lambda: (str(login),))
    monkeypatch.setattr(engine, "_TRUSTED_AWS_BIN_DIRS", ((str(login), str(login)),))
    monkeypatch.setattr(engine, "_REFUSED_AWS_BIN_DIRS", {("aws", str(login))})
    monkeypatch.setenv(olp.LOGIN_PATH_ENV, str(login))
    assert olp.appended("/bin") == "/bin"


def _fake_shell(tmp_path: Path, body: str) -> Path:
    shell = tmp_path / "loginsh"
    shell.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    shell.chmod(shell.stat().st_mode | stat.S_IXUSR)
    return shell


def test_the_login_shell_is_read_once_with_no_terminal(monkeypatch, tmp_path) -> None:
    calls = tmp_path / "calls"
    folder = tmp_path / "from-profile"
    folder.mkdir()
    shell = _fake_shell(
        tmp_path,
        f'echo x >> "{calls}"\n'
        "[ -t 0 ] && tty=yes || tty=no\n"
        f'printf "noise\\nKC-OWNER-PATH:{folder}:$tty\\n"\n',
    )
    monkeypatch.delenv(olp.LOGIN_PATH_ENV, raising=False)
    monkeypatch.setenv("SHELL", str(shell))
    assert olp.read_login_path() == f"{folder}:no"
    calls.unlink()
    assert olp.login_dirs() == [str(folder)]
    assert olp.login_dirs() == [str(folder)]
    assert calls.read_text(encoding="utf-8").count("x") == 1


def test_a_login_shell_that_hangs_gives_nothing(monkeypatch, tmp_path) -> None:
    shell = _fake_shell(tmp_path, "exec sleep 30\n")
    monkeypatch.delenv(olp.LOGIN_PATH_ENV, raising=False)
    monkeypatch.setenv("SHELL", str(shell))
    monkeypatch.setattr(olp, "LOGIN_SECS", 1)  # flake-ok: the limit under test, not a wait
    assert olp.read_login_path() == ""
