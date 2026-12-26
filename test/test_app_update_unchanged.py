"""An update that changes no installed file says so, instead of "updated v1.0.0 -> v1.0.0".

``update_app`` copies the app's recorded source again, whatever it holds. The comparison is
made on the copy about to be installed, so what only the running app or the gateway added to
the installed folder does not count, and anything the update replaces, adds or removes does.
``test_app_install_git.py`` walks the reported case with a real clone.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from app_manager_helpers import _make_app_source, app_home_fixture  # noqa: F401 - fixture

from kiro_crew import app_lifecycle_client
from kiro_crew.apps import manager
from kiro_crew.apps.git_install import git_checkouts_root
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.shell_quoting import shell_quoted

NAME = "test-app"
UPDATED = f"updated {NAME} v1.0.0 -> v1.0.0"
UNCHANGED = f"{NAME} v1.0.0: nothing changed, the installed files already match its source"


def _source(parent: Path) -> Path:
    src = _make_app_source(parent)
    (src / "backend").mkdir()
    (src / "backend" / "routes.py").write_text("VALUE = 1\n", encoding="utf-8")
    (src / "notes.txt").write_text("notes", encoding="utf-8")
    return src


def _installed(src: Path) -> Path:
    result = manager.install_app(src)
    assert result.ok, result.error
    return manager.app_dir(NAME)


def _update(src: Path) -> str:
    result = manager.update_app(src)
    assert result.ok, result.error
    return result.message


def test_an_update_from_a_source_that_did_not_move_says_nothing_changed(app_home, tmp_path, capsys):
    src = _source(tmp_path)
    _installed(src)
    result = manager.update_app(src)
    assert result.ok
    assert result.message == UNCHANGED
    # What `kirocrew app update` prints is this message.
    assert app_lifecycle_client.print_result("update", NAME, result.to_dict())
    assert capsys.readouterr().out == f"✅ {UNCHANGED}\n"


def test_what_the_running_app_and_the_gateway_add_is_not_a_change(app_home, tmp_path):
    src = _source(tmp_path)
    dest = _installed(src)
    for added in (
        "data/store.db",
        ".app_secret",
        "app-crons.json",
        "backend/__pycache__/routes.cpython-313.pyc",
        ".kirocrew-deps/lib/module.py",
        ".kirocrew-deps-staging-12-0123abcd/lib/module.py",
        "ui/node_modules/left/index.js",
    ):
        if added.startswith("ui/"):
            (src / "ui").mkdir()
            (dest / "ui").mkdir()
        (dest / added).parent.mkdir(parents=True, exist_ok=True)
        (dest / added).write_text("made here", encoding="utf-8")
    assert _update(src) == UNCHANGED
    assert (dest / "data" / "store.db").read_text(encoding="utf-8") == "made here"


def _same_size_and_time(src: Path) -> None:
    """The edit a comparison of sizes and times alone would miss."""
    target = src / "backend" / "routes.py"
    before = target.stat()
    target.write_text("VALUE = 2\n", encoding="utf-8")
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert target.stat().st_size == before.st_size


def _swap_file_for_folder(src: Path) -> None:
    (src / "notes.txt").unlink()
    (src / "notes.txt").mkdir()


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(_same_size_and_time, id="an edit of the same size and time"),
        pytest.param(
            lambda src: (src / "backend" / "extra.py").write_text("", encoding="utf-8"),
            id="a new file",
        ),
        pytest.param(lambda src: (src / "empty").mkdir(), id="a new empty folder"),
        pytest.param(lambda src: (src / "notes.txt").unlink(), id="a removed file"),
        pytest.param(_swap_file_for_folder, id="a file turned into a folder"),
        pytest.param(
            lambda src: (src / "backend" / "routes.py").chmod(0o755),
            id="a file made executable",
            marks=pytest.mark.skipif(IS_WINDOWS, reason="no executable bit on Windows"),
        ),
    ],
)
def test_any_change_in_the_source_is_an_update(app_home, tmp_path, change):
    src = _source(tmp_path)
    _installed(src)
    change(src)
    assert _update(src) == UPDATED
    # It arrived, so the next one has nothing left to bring.
    assert _update(src) == UNCHANGED


@pytest.mark.skipif(IS_WINDOWS, reason="creating a symlink needs a privilege on Windows")
def test_a_link_is_compared_by_where_it_points_and_is_not_followed(app_home, tmp_path):
    src = _source(tmp_path)
    (src / "current").symlink_to("backend", target_is_directory=True)
    _installed(src)
    assert _update(src) == UNCHANGED
    (src / "current").unlink()
    (src / "current").symlink_to("notes.txt")
    assert _update(src) == UPDATED


def test_an_edit_of_the_installed_copy_is_undone_and_counts(app_home, tmp_path):
    src = _source(tmp_path)
    dest = _installed(src)
    (dest / "backend" / "routes.py").write_text("VALUE = 9\n", encoding="utf-8")
    assert _update(src) == UPDATED
    assert (dest / "backend" / "routes.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_a_file_the_app_wrote_beside_its_code_is_removed_and_counts(app_home, tmp_path):
    src = _source(tmp_path)
    dest = _installed(src)
    (dest / "backend" / "cache.json").write_text("{}", encoding="utf-8")
    assert _update(src) == UPDATED
    assert not (dest / "backend" / "cache.json").exists()


def test_a_file_that_cannot_be_read_counts_as_changed_and_never_stops_the_update(
    app_home, tmp_path, monkeypatch
):
    src = _source(tmp_path)
    _installed(src)

    def refuse(path, **_kwargs):
        raise OSError(f"cannot open {path}")

    monkeypatch.setattr("kiro_crew.apps.update_unchanged.open_regular_nofollow", refuse)
    assert _update(src) == UPDATED


def test_a_new_version_is_an_update(app_home, tmp_path):
    _installed(_source(tmp_path))
    newer = _make_app_source(tmp_path / "newer", version="1.1.0")
    assert _update(newer) == f"updated {NAME} v1.0.0 -> v1.1.0"


def test_permissions_still_waiting_are_named_with_nothing_changed(app_home, tmp_path):
    _installed(_source(tmp_path))
    asking = _make_app_source(tmp_path / "asking", permissions={"api": ["/api/chat/*"]})
    waiting = "; this version requests new permissions, which stay off until you approve them on the app page"
    assert _update(asking) == UPDATED + waiting
    assert _update(asking) == UNCHANGED + waiting


# The source of an app installed from a git URL: a clone an update never pulls


@pytest.mark.parametrize(
    ("head", "command"),
    [
        pytest.param("ref: refs/heads/main\n", "git -C {0} pull", id="on a branch"),
        pytest.param(
            "0123456789abcdef0123456789abcdef01234567\n",
            "git -C {0} fetch --depth 1 origin tag <tag>, git -C {0} checkout <tag>",
            id="on a tag",
        ),
    ],
)
@pytest.mark.parametrize("clone", ["plain", "with space"])
def test_an_unmoved_clone_names_the_command_that_brings_newer_files(app_home, clone, head, command):
    checkout = git_checkouts_root() / clone
    src = _source(checkout)
    (checkout / ".git").mkdir()
    (checkout / ".git" / "HEAD").write_text(head, encoding="utf-8")
    _installed(src)
    assert _update(src) == (
        f"{UNCHANGED}. Its source is a git clone, which an update copies but does not pull. "
        f"For newer files, run {command.format(shell_quoted(checkout))}, then update it again"
    )


def test_a_clone_whose_head_cannot_be_read_gets_no_command(app_home):
    src = _source(git_checkouts_root() / "broken")
    _installed(src)
    assert _update(src) == UNCHANGED


@pytest.mark.skipif(IS_WINDOWS, reason="creating a symlink needs a privilege on Windows")
def test_a_checkouts_folder_that_cannot_be_resolved_gets_no_command(app_home, tmp_path):
    """A link loop at the clones folder (``resolve()`` raises RuntimeError on 3.12)."""
    root = git_checkouts_root()
    root.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(root, root)
    src = _source(tmp_path)
    _installed(src)
    assert _update(src) == UNCHANGED


def test_a_repository_that_is_not_one_of_these_clones_gets_no_command(app_home, tmp_path):
    src = _source(tmp_path)
    (src / ".git").mkdir()
    (src / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    _installed(src)
    assert _update(src) == UNCHANGED
