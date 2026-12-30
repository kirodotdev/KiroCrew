"""``install.sh`` edits shell startup files in place and touches only its own block.

Re-running the installer is the documented update path, so this step meets a
user's ``~/.bashrc``, ``~/.zshrc`` and ``config.fish`` again and again. The tests
lift the step verbatim out of the real script and run it in a scratch ``HOME``.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
from installer_test_helpers import run_bounded

INSTALL_SH = Path(__file__).resolve().parents[1] / "install.sh"

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="POSIX shell installer; not exercised on native Windows"
)

CLONE = "/opt/clone/KiroCrew"
MARKER = "# KiroCrew"  # brand-ok: the marker line install.sh writes
PATH_LINE = 'export PATH="$HOME/.local/bin:$PATH"'
FISH_PATH_LINE = "fish_add_path -g ~/.local/bin"


def _block(clone: str = CLONE) -> str:
    return f'{MARKER}\n{PATH_LINE}\nexport KIROCREW_PROJECT_DIR="{clone}"\n'


def _fish_block(clone: str = CLONE) -> str:
    return f"{MARKER}\n{FISH_PATH_LINE}\nset -gx KIROCREW_PROJECT_DIR {clone}\n"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    return path


def _run_step(
    home: Path, *, clone: str = CLONE, shell: str = "/bin/bash", path_prefix: str = ""
) -> subprocess.CompletedProcess[str]:
    text = INSTALL_SH.read_text(encoding="utf-8")
    start = text.index("# Persist to shell rc files\n")
    end = text.index("# Save project dir for kirocrew to find\n", start)
    script = (
        "set -euo pipefail\n"
        'ok() { echo "OK $1"; }\nwarn() { echo "WARN $1"; }\ndetail() { echo "$1"; }\n'
        + text[start:end]
        + "echo STEP-DONE\n"
    )
    env = {
        "HOME": str(home),
        "PATH": f"{path_prefix}/usr/bin:/bin",
        "SHELL": shell,
        "TMPDIR": str(home.parent),
        "KIROCREW_APP_DIR": clone,
    }
    result = run_bounded(["bash", "-c", script], env, cwd=str(home))
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("STEP-DONE\n")
    return result


@pytest.mark.parametrize(
    ("rc", "shell", "block"),
    [
        (".bashrc", "/bin/bash", _block()),
        (".zshrc", "/bin/zsh", _block()),
        (".config/fish/config.fish", "/usr/bin/fish", _fish_block()),
    ],
    ids=["bash", "zsh", "fish"],
)
def test_a_symlinked_file_stays_a_link_and_keeps_its_mode(
    home: Path, rc: str, shell: str, block: str
) -> None:
    managed = home / "dotfiles" / "managed"
    managed.parent.mkdir()
    managed.write_text("# mine\n", encoding="utf-8")
    managed.chmod(0o644)
    link = home / rc
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(managed)

    # The second and third runs find a block to update; the third moves the clone.
    _run_step(home, shell=shell)
    _run_step(home, shell=shell)
    assert link.is_symlink()
    assert managed.read_text(encoding="utf-8") == f"# mine\n\n{block}"
    _run_step(home, shell=shell, clone="/srv/other")

    assert link.is_symlink()
    assert stat.S_IMODE(managed.stat().st_mode) == 0o644
    assert managed.read_text(encoding="utf-8") == f"# mine\n\n{block}".replace(CLONE, "/srv/other")


def test_user_lines_that_mention_kiro_crew_survive(home: Path) -> None:
    rc = home / ".bashrc"
    user = (
        f"{MARKER} notes: my clone is in ~/src\n"
        "export EDITOR=vim\n"
        "export KIROCREW_PROJECT_DIR_NOTE=keep-me\n"
        "# KIROCREW_PROJECT_DIR is set below\n"
        f"{MARKER}\n"
        "alias crew=kirocrew\n"
    )
    rc.write_text(user, encoding="utf-8")

    _run_step(home)
    _run_step(home)

    assert rc.read_text(encoding="utf-8") == f"{user}\n{_block()}"


def test_user_fish_lines_after_the_block_survive(home: Path) -> None:
    config = home / ".config" / "fish" / "config.fish"
    config.parent.mkdir(parents=True)
    user = "fish_add_path ~/mybin\nset -gx KIROCREW_HOME ~/crew\n"
    config.write_text(_fish_block("/old/clone") + user, encoding="utf-8")

    _run_step(home)

    assert config.read_text(encoding="utf-8") == _fish_block() + user


@pytest.mark.parametrize(
    "written",
    [
        pytest.param(_block("/old/clone"), id="install-sh-block"),
        pytest.param(f"{MARKER}\n{PATH_LINE}\n", id="setup-sh-block"),
        pytest.param(_block("/old/clone") + _block("/older/clone"), id="two-blocks"),
    ],
)
def test_an_earlier_block_is_replaced_where_it_stands(home: Path, written: str) -> None:
    rc = home / ".bashrc"
    rc.write_text(f"alias a=b\n\n{written}alias c=d\n", encoding="utf-8")

    _run_step(home)

    assert rc.read_text(encoding="utf-8") == f"alias a=b\n\n{_block()}alias c=d\n"


def test_the_new_project_line_wins_over_one_left_outside_a_block(home: Path) -> None:
    """setup.sh can take away a block's first two lines and leave the third."""
    rc = home / ".bashrc"
    rc.write_text('export KIROCREW_PROJECT_DIR="/old/clone"\n', encoding="utf-8")

    _run_step(home)

    sourced = run_bounded(
        ["bash", "-c", '. "$HOME/.bashrc"; printf %s "$KIROCREW_PROJECT_DIR"'],
        {"HOME": str(home), "PATH": "/usr/bin:/bin"},
        cwd=str(home),
    )
    assert sourced.stdout == CLONE


def test_odd_bytes_and_a_missing_last_newline_are_kept(home: Path) -> None:
    rc = home / ".bashrc"
    rc.write_bytes(b"# caf\xe9 \\n\nalias a=b")

    _run_step(home, clone="/opt/back\\nslash")

    assert rc.read_bytes() == (
        b"# caf\xe9 \\n\nalias a=b\n\n" + _block("/opt/back\\nslash").encode()
    )


def test_a_missing_file_is_created_for_fish_only(home: Path) -> None:
    _run_step(home, shell="/usr/bin/fish")

    config = home / ".config" / "fish" / "config.fish"
    assert config.read_text(encoding="utf-8") == _fish_block()
    assert not (home / ".bashrc").exists()
    assert not (home / ".zshrc").exists()


@pytest.mark.parametrize("tool", ["mktemp", "cp", "awk", "mv"])
def test_a_failed_edit_is_reported_and_leaves_the_file_alone(home: Path, tool: str) -> None:
    rc = home / ".bashrc"
    rc.write_text("alias a=b\n", encoding="utf-8")
    stubs = home.parent / "stubs"
    stubs.mkdir()
    stub = stubs / tool
    stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    stub.chmod(0o755)

    result = _run_step(home, path_prefix=f"{stubs}:")

    assert f"WARN Could not update {rc}" in result.stdout
    assert PATH_LINE in result.stdout
    assert rc.read_text(encoding="utf-8") == "alias a=b\n"
    assert [p.name for p in home.iterdir()] == [".bashrc"]


@pytest.mark.parametrize(
    ("rc", "shell", "block", "added"),
    [
        (".bashrc", "/bin/bash", _block(), "; alias crewlog='kirocrew logs'"),
        (".config/fish/config.fish", "/usr/bin/fish", _fish_block(), "; set -gx EDITOR vim"),
        (".config/fish/config.fish", "/usr/bin/fish", _fish_block(), " # my clone"),
        (".config/fish/config.fish", "/usr/bin/fish", _fish_block(), "\t# my clone"),
    ],
    ids=["bash", "fish", "fish-comment", "fish-tab-comment"],
)
def test_a_command_added_to_the_project_line_survives(
    home: Path, rc: str, shell: str, block: str, added: str
) -> None:
    path = home / rc
    path.parent.mkdir(parents=True, exist_ok=True)
    edited = block.rstrip("\n") + added + "\n"
    path.write_text(edited, encoding="utf-8")

    _run_step(home, shell=shell)

    assert edited.splitlines()[-1] in path.read_text(encoding="utf-8").splitlines()


def test_a_fish_config_that_cannot_be_created_does_not_stop_the_install(home: Path) -> None:
    (home / ".config").write_text("a file where the folder should be", encoding="utf-8")

    result = _run_step(home, shell="/usr/bin/fish")

    assert "WARN Could not update" in result.stdout
    assert FISH_PATH_LINE in result.stdout


def test_a_hard_linked_file_is_left_alone(home: Path) -> None:
    managed = home / "managed"
    managed.write_text("alias a=b\n", encoding="utf-8")
    rc = home / ".bashrc"
    os.link(managed, rc)

    result = _run_step(home)

    assert f"WARN Could not update {rc}" in result.stdout
    assert rc.samefile(managed)
    assert managed.read_text(encoding="utf-8") == "alias a=b\n"


def test_a_fish_config_linked_to_itself_does_not_hang_the_install(home: Path) -> None:
    config = home / ".config" / "fish" / "config.fish"
    config.parent.mkdir(parents=True)
    config.symlink_to(config)

    result = _run_step(home, shell="/usr/bin/fish")

    assert f"WARN Could not update {config}" in result.stdout
    assert config.is_symlink()


@pytest.mark.parametrize("old", ["/work/crew#2", "/work/my crew"])
def test_an_unusual_old_clone_path_in_fish_is_still_replaced(home: Path, old: str) -> None:
    config = home / ".config" / "fish" / "config.fish"
    config.parent.mkdir(parents=True)
    config.write_text(_fish_block(old), encoding="utf-8")

    _run_step(home)

    assert config.read_text(encoding="utf-8") == _fish_block()


@pytest.mark.skipif(not hasattr(os, "setxattr"), reason="needs Linux extended attributes")
def test_extended_attributes_survive(home: Path) -> None:
    rc = home / ".bashrc"
    rc.write_text("alias a=b\n", encoding="utf-8")
    try:
        os.setxattr(rc, "user.note", b"mine")
    except OSError:
        pytest.skip("this file system has no user extended attributes")

    _run_step(home)

    assert PATH_LINE in rc.read_text(encoding="utf-8")
    assert os.getxattr(rc, "user.note") == b"mine"


@pytest.mark.parametrize(
    ("rc", "shell", "start", "line"),
    [
        (".bashrc", "/bin/bash", PATH_LINE, 'export KIROCREW_PROJECT_DIR="$HOME/src/crew"'),
        (
            ".config/fish/config.fish",
            "/usr/bin/fish",
            FISH_PATH_LINE,
            "set -gx KIROCREW_PROJECT_DIR ~/src/crew",
        ),
    ],
    ids=["bash", "fish"],
)
def test_a_project_line_the_user_wrote_stays_in_effect(
    home: Path, rc: str, shell: str, start: str, line: str
) -> None:
    path = home / rc
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{MARKER}\n{start}\n{line}\n", encoding="utf-8")

    _run_step(home, shell=shell)

    assert path.read_text(encoding="utf-8").splitlines()[-1] == line


def test_blocks_in_different_branches_are_each_updated(home: Path) -> None:
    rc = home / ".bashrc"
    text = 'if [ -n "$WORK" ]; then\n{0}fi\n{0}alias a=b\n'
    rc.write_text(text.format(_block("/old/clone")), encoding="utf-8")

    _run_step(home)

    assert rc.read_text(encoding="utf-8") == text.format(_block())
