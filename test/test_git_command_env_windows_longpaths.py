"""The update's ``git reset --hard`` writes a tracked path past 260 characters.

:func:`git_command_env` drops global git config, so a user's
``core.longpaths=true`` reaches the reset only through the Windows pin. Git for
Windows refuses the path without it; elsewhere the same real reset guards that
the deep checkout still works.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_crew.platform.update_governance import git_command_env
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_TOP = "d" * 40
_DEEP = Path(*([_TOP] * 7), "f.txt")
_ID = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_TEMPLATE_DIR": "",
}


def _long(path: Path) -> str:
    # ``\\?\`` lets Python reach the path whatever the host's registry says.
    return "\\\\?\\" + os.path.abspath(path) if IS_WINDOWS else str(path)


def _git(*args: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def test_the_update_reset_writes_a_path_past_the_260_character_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[core]\n\tlongpaths = true\n", encoding="utf-8")
    # An empty system file, so the host's own system config cannot supply the key.
    system = tmp_path / "system.gitconfig"
    system.write_text("", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(system))
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    plain = {**os.environ, **_ID}

    repo = tmp_path / "r"
    deep = repo / _DEEP
    assert len(os.path.abspath(deep)) > 260
    assert _git("init", "-q", str(repo), cwd=tmp_path, env=plain).returncode == 0
    os.makedirs(_long(deep.parent))
    with open(_long(deep), "w", encoding="utf-8") as handle:
        handle.write("x\n")
    assert _git("add", "-A", cwd=repo, env=plain).returncode == 0
    assert _git("commit", "-qm", "deep", cwd=repo, env=plain).returncode == 0
    head = _git("rev-parse", "HEAD", cwd=repo, env=plain).stdout.strip()
    assert _git("rm", "-rq", "--cached", ".", cwd=repo, env=plain).returncode == 0
    shutil.rmtree(_long(repo / _TOP))
    assert not os.path.exists(_long(deep))

    if IS_WINDOWS:
        read = _git("config", "--get", "core.longpaths", cwd=repo, env=git_command_env())
        assert (read.returncode, read.stdout.strip()) == (0, "true")

    reset = _git("reset", "--hard", head, cwd=repo, env=git_command_env())

    assert reset.returncode == 0, reset.stderr
    assert os.path.isfile(_long(deep))
