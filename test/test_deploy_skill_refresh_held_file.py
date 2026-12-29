"""The deploy-skill refresh on Windows, where another process can hold a file in the copy.

Windows refuses to delete an open file, and to rename a folder with an open file in it.
The refresh runs at every gateway start, so a hold must neither end the start nor cost
the copy its managed marker: an unmarked copy reads as user-placed and is never refreshed.

On Windows the hold is a real handle. Elsewhere ``_Hold`` makes ``os.rename`` and
``os.unlink`` refuse as Windows does, and every test reads ``IS_WINDOWS`` as there.
"""

from __future__ import annotations

import errno
import logging
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import atomic_write, deploy, platform_compat, skills
from kiro_crew.skills_discovery import _iter_skill_files
from kiro_crew.skills_uninstalled import mark_uninstalled, read_uninstalled


def _spy_on_renames(
    monkeypatch: pytest.MonkeyPatch, folder: Path, spy: Callable[[Path, Path], None]
) -> None:
    """Send renames of entries in *folder* to *spy*. Every other rename in the process is real."""
    rename = os.rename

    def _rename(src, dst, **kwargs):  # type: ignore[no-untyped-def]
        if Path(os.fsdecode(src)).parent == folder:
            spy(Path(src), Path(dst))
        else:
            rename(src, dst, **kwargs)

    monkeypatch.setattr(os, "rename", _rename)


class _Hold:
    """An open handle on *path*, closed by itself after *refusals* refused renames."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, path: Path, refusals: int | None = None
    ) -> None:
        self._handle = open(path, "rb")
        self.refused = 0
        rename, unlink = os.rename, os.unlink

        def _rename(src: Path, dst: Path) -> None:
            try:
                if os.name != "nt" and not self._handle.closed and src in path.parents:
                    raise PermissionError(errno.EACCES, "simulated [WinError 5]", str(src))
                rename(src, dst)
            except PermissionError:
                self.refused += 1
                if self.refused == refusals:
                    self.close()
                raise

        def _unlink(name, **kwargs):  # type: ignore[no-untyped-def]
            # rmtree passes a bare name and a folder descriptor.
            if not self._handle.closed and os.path.samestat(
                os.stat(name, **kwargs), os.fstat(self._handle.fileno())
            ):
                raise PermissionError(errno.EACCES, "simulated [WinError 32]", str(name))
            unlink(name, **kwargs)

        folder = next(parent for parent in path.parents if parent.name == "skills")
        _spy_on_renames(monkeypatch, folder, _rename)
        if os.name != "nt":
            monkeypatch.setattr(os, "unlink", _unlink)

    def close(self) -> None:
        self._handle.close()


@pytest.fixture()
def copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An installed copy one release behind the package."""
    packaged = tmp_path / "packaged" / "artifact-deploy"
    (packaged / "scripts").mkdir(parents=True)
    for name in ("SKILL.md", "scripts/deploy.sh", "scripts/gone.sh"):
        (packaged / name).write_text("old", encoding="utf-8")
    home = tmp_path / "home"
    monkeypatch.setattr(deploy, "config_dir", lambda: home)
    monkeypatch.setattr(deploy, "_SKILLS_DIR", packaged.parent)
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    deploy._register_core_skills()
    (packaged / "SKILL.md").write_text("new", encoding="utf-8")
    (packaged / "scripts" / "deploy.sh").write_text("new", encoding="utf-8")
    (packaged / "scripts" / "gone.sh").unlink()
    return home / "skills" / "artifact-deploy"


LOCK = ".inject-switch.lock"
OLD = {
    deploy._MANAGED_MARKER: "",
    "SKILL.md": "old",
    "scripts/deploy.sh": "old",
    "scripts/gone.sh": "old",
}
NEW = {
    deploy._MANAGED_MARKER: "artifact-deploy",
    "SKILL.md": "new",
    "scripts/deploy.sh": "new",
}
#: What an install straight to an empty name leaves, on every platform.
INSTALLED = {**NEW, deploy._MANAGED_MARKER: ""}


def _tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in root.rglob("*")
        if path.is_file()
    }


def _assert_only(copy: Path, tree: dict[str, str]) -> None:
    """*copy* holds *tree*, and nothing else is left in ``skills`` or beside it."""
    assert _tree(copy) == tree
    assert sorted(os.listdir(copy.parent)) == [LOCK, copy.name]
    assert os.listdir(copy.parent.parent) == ["skills"]


def _fill_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    def _full(_src, dst, **_kwargs):  # type: ignore[no-untyped-def]
        Path(dst).mkdir(exist_ok=True)
        (Path(dst) / "SKILL.md").write_text("pa", encoding="utf-8")
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(deploy, "shutil", SimpleNamespace(copytree=_full))


@pytest.mark.parametrize("name", ["SKILL.md", "scripts/deploy.sh", deploy._MANAGED_MARKER])
def test_a_long_hold_keeps_the_whole_copy_and_a_later_start_refreshes_it(
    copy: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    hold = _Hold(monkeypatch, copy / name)
    try:
        with caplog.at_level(logging.WARNING, logger=deploy.logger.name):
            deploy._register_core_skills()  # must not raise: the gateway start awaits it
        assert hold.refused == atomic_write._REPLACE_MAX_ATTEMPTS
        _assert_only(copy, OLD)
        assert "Did not refresh deploy skill artifact-deploy" in caplog.text
    finally:
        hold.close()

    deploy._register_core_skills()

    _assert_only(copy, NEW)


def test_a_restore_reports_a_hold_and_keeps_the_copy(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold = _Hold(monkeypatch, copy / "SKILL.md")
    try:
        with pytest.raises(PermissionError):
            deploy._register_core_skills(only=copy.name)
        _assert_only(copy, OLD)
    finally:
        hold.close()


def test_a_brief_hold_only_delays_the_refresh(copy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hold = _Hold(monkeypatch, copy / "SKILL.md", refusals=2)
    try:
        deploy._register_core_skills()
    finally:
        hold.close()

    assert hold.refused == 2
    _assert_only(copy, NEW)


def test_a_hold_on_a_copy_with_no_skill_file_ends_the_start(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (copy / "SKILL.md").unlink()
    hold = _Hold(monkeypatch, copy / "scripts" / "deploy.sh")
    try:
        with pytest.raises(PermissionError):
            deploy._register_core_skills()
    finally:
        hold.close()

    _assert_only(copy, {name: text for name, text in OLD.items() if name != "SKILL.md"})


def test_a_name_that_is_taken_is_left_alone(copy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = [copy.with_name(".old-aaaa"), copy.with_name(".new-bbbb")]
    for folder in kept:
        shutil.copytree(copy, folder)
    names = iter(["aaaa", "bbbb", "cccc"])
    monkeypatch.setattr(deploy, "secrets", SimpleNamespace(token_hex=lambda _size: next(names)))

    deploy._register_core_skills()

    assert _tree(copy) == NEW
    assert [_tree(folder) for folder in kept] == [OLD, OLD]
    assert sorted(os.listdir(copy.parent)) == sorted([LOCK, copy.name, *(f.name for f in kept)])


def test_any_other_rename_error_ends_the_start_and_changes_nothing(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _broken(_src: Path, _dst: Path) -> None:
        raise OSError(errno.EIO, "bad disk")

    _spy_on_renames(monkeypatch, copy.parent, _broken)

    with pytest.raises(OSError, match="bad disk"):
        deploy._register_core_skills()

    _assert_only(copy, OLD)


def test_a_failed_copy_leaves_the_old_one_in_place(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fill_disk(monkeypatch)

    with pytest.raises(OSError, match="disk full"):
        deploy._register_core_skills()

    _assert_only(copy, OLD)


def _refuse_renames_onto(monkeypatch: pytest.MonkeyPatch, copy: Path, sources: str) -> None:
    rename = os.rename

    def _rename(src: Path, dst: Path) -> None:
        if dst == copy and src.name.startswith(sources):
            raise PermissionError(errno.EACCES, "refused", str(src))
        rename(src, dst)

    _spy_on_renames(monkeypatch, copy.parent, _rename)


def test_a_start_with_no_hold_warns_about_nothing(
    copy: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        deploy._register_core_skills()

    _assert_only(copy, NEW)
    assert [r.getMessage() for r in caplog.records if str(copy.parent) in r.getMessage()] == []


def test_a_new_copy_that_vanished_puts_the_old_one_back(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rename = os.rename

    def _vanished(src: Path, dst: Path) -> None:
        if src.name.startswith(".new-"):
            shutil.rmtree(src)
        rename(src, dst)

    _spy_on_renames(monkeypatch, copy.parent, _vanished)

    with pytest.raises(FileNotFoundError):
        deploy._register_core_skills()

    _assert_only(copy, OLD)


def test_a_new_copy_that_cannot_take_the_name_leaves_the_old_one_in_use(
    copy: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _refuse_renames_onto(monkeypatch, copy, ".new-")

    with caplog.at_level(logging.WARNING, logger=deploy.logger.name):
        deploy._register_core_skills()

    _assert_only(copy, OLD)
    assert "Did not refresh deploy skill artifact-deploy" in caplog.text


def test_an_old_copy_that_cannot_go_back_is_named_and_the_next_start_recovers(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        _refuse_renames_onto(patch, copy, ".")
        with pytest.raises(OSError, match="could not move") as caught:
            deploy._register_core_skills()

    (aside,) = copy.parent.glob(".old-*")
    assert str(aside) in str(caught.value)
    assert _tree(aside) == OLD
    assert not copy.exists()

    with monkeypatch.context() as patch:
        _fill_disk(patch)  # so only the finished copy can fill the name
        deploy._register_core_skills()
    assert _tree(copy) == NEW


def _put_users_folder_at(copy: Path) -> None:
    copy.mkdir()
    (copy / "SKILL.md").write_text("mine", encoding="utf-8")


@pytest.mark.parametrize("error", [OSError(errno.EIO, "bad disk"), PermissionError("bad disk")])
@pytest.mark.parametrize("only", [None, "artifact-deploy"])
def test_a_marker_that_cannot_be_looked_up_is_an_error_and_the_copy_goes_back(
    copy: Path, monkeypatch: pytest.MonkeyPatch, only: str | None, error: OSError
) -> None:
    """A restore must not report success, nor a start call the managed copy user-placed."""
    stat = os.stat

    def _broken(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if str(path).endswith(deploy._MANAGED_MARKER) and ".old-" in str(path):
            raise error
        return stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", _broken)
        with pytest.raises(OSError, match="bad disk"):
            deploy._register_core_skills(only=only)

    _assert_only(copy, OLD)


def _swap_in_a_users_folder(
    monkeypatch: pytest.MonkeyPatch, copy: Path, aside: Path, *, put_back: bool = True
) -> None:
    """Refuse the first rename, and let a user's folder replace *copy* before the retry.

    Without *put_back* every rename onto *copy* is refused as well.
    """
    rename = os.rename
    calls = []

    def _swapped(src: Path, dst: Path) -> None:
        calls.append(src)
        if len(calls) == 1:
            rename(copy, aside)
            _put_users_folder_at(copy)
            raise PermissionError(errno.EACCES, "refused", str(src))
        if dst == copy and not put_back:
            raise PermissionError(errno.EACCES, "refused", str(src))
        rename(src, dst)

    _spy_on_renames(monkeypatch, copy.parent, _swapped)


def test_a_users_folder_swapped_in_during_the_retry_is_put_back(
    copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _swap_in_a_users_folder(monkeypatch, copy, tmp_path / "managed")

    with caplog.at_level(logging.WARNING, logger=deploy.logger.name):
        deploy._register_core_skills()

    _assert_only(copy, {"SKILL.md": "mine"})
    assert "Skipping deploy skill artifact-deploy: user-placed" in caplog.text


def test_a_users_folder_that_cannot_be_put_back_goes_back_at_the_next_start(
    copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        _swap_in_a_users_folder(patch, copy, tmp_path / "managed", put_back=False)
        with pytest.raises(OSError, match="could not move"):
            deploy._register_core_skills()
    assert not copy.exists()

    deploy._register_core_skills()

    assert _tree(copy) == {"SKILL.md": "mine"}
    assert list(copy.parent.glob(".old-*")) == []


def test_a_restore_that_meets_a_users_folder_fails_and_keeps_the_deleted_entry(
    copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mark_uninstalled(copy.parent, copy.name)
    monkeypatch.setattr(skills, "config_dir", deploy.config_dir)
    loader = skills.SkillsLoader(skills_path=copy.parent, install_builtins=False)
    _swap_in_a_users_folder(monkeypatch, copy, tmp_path / "managed")

    with pytest.raises(OSError, match="user-placed"):
        loader.restore_builtin(copy.name)

    assert _tree(copy) == {"SKILL.md": "mine"}
    assert list(copy.parent.glob(".new-*")) + list(copy.parent.glob(".old-*")) == []
    assert read_uninstalled(copy.parent) == {copy.name}


def _killed_between_the_renames(copy: Path) -> Path:
    """Leave *copy* as such a kill does. Returns the complete new copy."""
    shutil.move(copy, copy.with_name(".old-aaaa"))
    new = copy.with_name(".new-aaaa")
    for name, text in {**NEW, "SKILL.md": "from the killed start"}.items():
        (new / name).parent.mkdir(parents=True, exist_ok=True)
        (new / name).write_text(text, encoding="utf-8")
    return new


def test_a_full_disk_after_a_kill_between_the_renames_leaves_a_managed_copy(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    finished = _tree(_killed_between_the_renames(copy))
    with monkeypatch.context() as patch:
        _fill_disk(patch)
        with pytest.raises(OSError, match="disk full"):
            deploy._register_core_skills()
    assert _tree(copy) == finished

    deploy._register_core_skills()

    assert _tree(copy) == NEW
    assert sorted(os.listdir(copy.parent)) == [LOCK, ".old-aaaa", copy.name]


def test_a_finished_copy_that_cannot_be_moved_does_not_end_the_start(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new = _killed_between_the_renames(copy)
    finished = _tree(new)
    hold = _Hold(monkeypatch, new / "SKILL.md")
    try:
        deploy._register_core_skills()
    finally:
        hold.close()

    assert hold.refused == atomic_write._REPLACE_MAX_ATTEMPTS
    assert _tree(copy) == INSTALLED
    assert _tree(new) == finished


@pytest.mark.parametrize(
    "change",
    [
        lambda new: (new / deploy._MANAGED_MARKER).unlink(),
        lambda new: (new / deploy._MANAGED_MARKER).write_bytes(b""),
        lambda new: (new / deploy._MANAGED_MARKER).write_bytes(b"deploy-web"),
        lambda new: (new / deploy._MANAGED_MARKER).write_bytes(b"\xff"),
        lambda new: (new / "SKILL.md").unlink(),
        lambda new: shutil.rmtree(new.with_name(".old-aaaa")),
    ],
    ids=["no-marker", "empty-marker", "other-skill", "not-text", "no-skill-file", "no-old-folder"],
)
def test_only_a_complete_copy_of_the_same_skill_is_reused(
    copy: Path, change: Callable[[Path], object]
) -> None:
    new = _killed_between_the_renames(copy)
    change(new)
    left = sorted(new.rglob("*"))

    deploy._register_core_skills()

    assert _tree(copy) == INSTALLED
    assert sorted(new.rglob("*")) == left


def test_a_finished_copy_of_a_deleted_skill_is_not_brought_back(copy: Path) -> None:
    new = _killed_between_the_renames(copy)
    mark_uninstalled(copy.parent, copy.name)

    deploy._register_core_skills()

    assert not copy.exists()
    assert new.is_dir()


def test_a_restore_installs_the_packaged_copy_and_not_a_finished_one(copy: Path) -> None:
    new = _killed_between_the_renames(copy)

    deploy._register_core_skills(only=copy.name)

    assert _tree(copy) == INSTALLED
    assert new.is_dir()


def test_a_users_folder_that_a_killed_start_moved_goes_back(copy: Path) -> None:
    new = _killed_between_the_renames(copy)
    aside = new.with_name(".old-aaaa")
    shutil.rmtree(aside)
    _put_users_folder_at(aside)

    deploy._register_core_skills()

    assert _tree(copy) == {"SKILL.md": "mine"}
    assert not aside.exists()
    assert new.is_dir()


def test_a_held_users_folder_keeps_its_name_free_until_a_start_can_move_it_back(
    copy: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    aside = _killed_between_the_renames(copy).with_name(".old-aaaa")
    shutil.rmtree(aside)
    _put_users_folder_at(aside)
    other = deploy._SKILLS_DIR / "deploy-web"
    other.mkdir()
    (other / "SKILL.md").write_text("other", encoding="utf-8")
    hold = _Hold(monkeypatch, aside / "SKILL.md")
    try:
        with caplog.at_level(logging.WARNING, logger=deploy.logger.name):
            deploy._register_core_skills()  # must not raise, and installs the other skill
    finally:
        hold.close()

    assert hold.refused == atomic_write._REPLACE_MAX_ATTEMPTS
    assert not copy.exists()
    assert _tree(aside) == {"SKILL.md": "mine"}
    assert (copy.parent / "deploy-web" / "SKILL.md").is_file()
    assert str(aside) in caplog.text

    deploy._register_core_skills()

    assert _tree(copy) == {"SKILL.md": "mine"}
    assert not aside.exists()


@pytest.mark.parametrize("users", [True, False])
def test_an_unreadable_marker_keeps_the_name_free_only_for_a_users_folder(
    copy: Path, monkeypatch: pytest.MonkeyPatch, users: bool
) -> None:
    new = _killed_between_the_renames(copy)
    aside = new.with_name(".old-aaaa")
    if users:
        shutil.rmtree(aside)
        _put_users_folder_at(aside)
    read_bytes = Path.read_bytes

    def _denied(path: Path) -> bytes:
        if path == new / deploy._MANAGED_MARKER:
            raise PermissionError(errno.EACCES, "refused", str(path))
        return read_bytes(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", _denied)
        deploy._register_core_skills()
    assert copy.exists() is not users

    deploy._register_core_skills()

    assert _tree(copy) == ({"SKILL.md": "mine"} if users else INSTALLED)


@pytest.mark.parametrize("name", [deploy._MANAGED_MARKER, "SKILL.md"])
def test_a_denied_lookup_in_the_new_copy_keeps_a_users_name_free(
    copy: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """``Path.is_file`` answers False for a denied lookup on Python 3.14, as ``isfile`` does."""
    new = _killed_between_the_renames(copy)
    aside = new.with_name(".old-aaaa")
    shutil.rmtree(aside)
    _put_users_folder_at(aside)
    stat = os.stat

    def _denied(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if path == new / name:
            raise PermissionError(errno.EACCES, "refused", str(path))
        return stat(path, *args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", _denied)
        patch.setattr(Path, "is_file", lambda path: os.path.isfile(path))
        deploy._register_core_skills()
    assert not copy.exists()

    deploy._register_core_skills()

    assert _tree(copy) == {"SKILL.md": "mine"}


def test_a_backup_named_in_capitals_is_left_alone(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows matches names without regard to case, so the search can return this folder."""
    deploy._register_core_skills()  # its marker holds the skill's name
    backup = copy.with_name(".OLD-aaaa")
    shutil.move(copy, backup)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "glob", lambda _folder, _pattern: iter([backup]))
        deploy._register_core_skills()

    assert _tree(copy) == INSTALLED
    assert _tree(backup) == NEW


def test_a_folder_that_takes_the_name_between_the_renames_is_not_removed(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rename = os.rename

    def _late(src: Path, dst: Path) -> None:
        rename(src, dst)
        if src == copy:
            _put_users_folder_at(copy)

    _spy_on_renames(monkeypatch, copy.parent, _late)

    with pytest.raises(OSError, match="could not move"):
        deploy._register_core_skills()

    assert _tree(copy) == {"SKILL.md": "mine"}
    (aside,) = copy.parent.glob(".old-*")
    assert _tree(aside) == OLD


def test_a_kill_at_any_step_leaves_a_folder_the_next_start_refreshes(
    copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A kill leaves what is on disk at that moment, so each step's state is kept and reused.

    The next start may fail too, on a full disk; the one after must recover.
    """
    copytree = shutil.copytree
    stops: list[Path] = []
    recording = True

    def _stop_here() -> None:
        nonlocal recording
        if recording:
            recording = False  # this copy goes through the wrapped function too
            stops.append(tmp_path / f"stop-{len(stops)}")
            copytree(copy.parent.parent, stops[-1])
            recording = True

    def _stop_before(owner, name: str) -> None:  # type: ignore[no-untyped-def]
        step = getattr(owner, name)

        def _wrapped(*args, **kwargs):  # type: ignore[no-untyped-def]
            if any(copy.parent in Path(os.fsdecode(arg)).parents for arg in args[:2]):
                _stop_here()
            return step(*args, **kwargs)

        monkeypatch.setattr(owner, name, _wrapped)

    _stop_before(shutil, "copytree")  # also before the subfolder, so part way
    _stop_before(deploy, "ensure_owner_rwx_dirs")
    _stop_before(os, "rename")
    _stop_before(deploy, "rmtree_force")
    deploy._register_core_skills()
    recording = False

    _assert_only(copy, NEW)
    for home in stops:
        live = home / "skills" / copy.name
        monkeypatch.setattr(deploy, "config_dir", lambda home=home: home)
        assert not live.exists() or _tree(live) in (OLD, NEW)
        with monkeypatch.context() as patch:
            _fill_disk(patch)
            try:
                deploy._register_core_skills()
            except OSError as failed:
                assert "disk full" in str(failed)
            else:
                assert _tree(live) == NEW  # already there, or a finished copy took the name
        assert _tree(live) in (OLD, NEW)
        deploy._register_core_skills()
        assert _tree(live) == NEW
    # Two for the copy, one for its modes, two renames and a removal.
    assert len(stops) >= 6


def test_an_old_copy_that_cannot_be_removed_does_not_end_the_start(
    copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deploy, "rmtree_force", lambda _path: False)

    deploy._register_core_skills()

    assert _tree(copy) == NEW
    (aside,) = copy.parent.glob(".old-*")
    assert _tree(aside) == OLD
    assert [name for name, _ in _iter_skill_files(copy.parent)] == [copy.name]
    packaged = Path(deploy.__file__).with_name("skills")
    assert len(aside.name) <= min(len(skill.name) for skill in packaged.iterdir())


def test_a_linked_skills_folder_is_refreshed_inside_that_folder(
    copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder that holds the real ``skills`` may be one this account cannot change."""
    volume = tmp_path / "volume"
    volume.mkdir()
    real = volume / "skills"
    shutil.move(copy.parent, real)
    platform_compat.symlink_or_junction(str(real), str(copy.parent))
    moved_to = []
    rename, mkdir = os.rename, os.mkdir

    def _record(src: Path, dst: Path) -> None:
        moved_to.append(dst.parent.resolve())
        rename(src, dst)

    def _denied_beside(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if Path(path).parent.resolve() == volume.resolve() and not os.path.lexists(path):
            raise PermissionError(errno.EACCES, "denied", str(path))
        mkdir(path, *args, **kwargs)

    _spy_on_renames(monkeypatch, copy.parent, _record)
    monkeypatch.setattr(os, "mkdir", _denied_beside)

    deploy._register_core_skills()

    assert moved_to == [real.resolve()] * 2
    assert os.listdir(volume) == ["skills"]
    _assert_only(copy, NEW)
