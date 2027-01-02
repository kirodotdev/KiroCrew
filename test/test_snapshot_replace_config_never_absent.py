"""A replace restore never leaves ``config.json`` missing or half written.

A load that finds no ``config.json`` starts with no Bots, and the dashboard's Replace import runs
inside the gateway. So every step that can change a name is watched, on the way in and on the way
back: the file reads as the old settings or as the archive's before it and after it, which is also
what a process killed at that step leaves behind.
"""

from __future__ import annotations

import json
import os
import shutil
import tarfile
from pathlib import Path

import pytest
from snapshot_helpers import unpinnable_argv

from kiro_crew import pinned_fs, platform_compat
from kiro_crew import snapshot as snap
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.paths import config_dir

NAMES = ("config.json", "config.local.json")
OLD = {"agents": {"kept": {}}, "note": "old"}
NEW = {"agents": {"restored": {}}, "note": "new"}


@pytest.fixture
def settings_swap():
    # Imported here, so the restore tests also run on a tree without the module, and fail there.
    from kiro_crew import settings_swap

    return settings_swap


@pytest.fixture(params=["pinned", "by_name"])
def home(request, monkeypatch) -> Path:
    if request.param == "pinned" and unpinnable_argv():
        pytest.skip("no pinned staging on this platform")
    if request.param == "by_name":
        monkeypatch.setattr(snap, "_staging_is_pinned", lambda **_k: False)
    monkeypatch.setattr(snap, "_is_gateway_running", lambda: False)
    home = config_dir()
    home.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        (home / name).write_text(json.dumps(OLD), encoding="utf-8")
        (home / name).chmod(0o600)  # as every save leaves it
    return home


@pytest.fixture
def bundle(tmp_path) -> Path:
    payload = tmp_path / "kirocrew-snapshot-20260101T000000Z"
    payload.mkdir()
    for name in NAMES:
        (payload / name).write_text(json.dumps(NEW), encoding="utf-8")
    (payload / "MANIFEST.json").write_text(
        json.dumps({"version": 3, "components": {"config": "unresolved"}}), encoding="utf-8"
    )
    bundle = tmp_path / "b.tar.gz"
    with tarfile.open(bundle, "w:gz") as tf:
        tf.add(str(payload), arcname=payload.name)
    return bundle


def _replace(bundle: Path) -> int:
    argv = [str(bundle), "--mode", "replace", "--force", "--include-config"]
    return snap.restore_main([*argv, *unpinnable_argv()])


def _says(path: Path) -> object:
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        return repr(exc)


@pytest.fixture
def steps(home, monkeypatch) -> list[tuple[str, str, object]]:
    """What each document says before and after every call that can change a name or a file."""
    seen: list[tuple[str, str, object]] = []

    def watch(module, call: str) -> None:
        real = getattr(module, call)

        def watched(*args, **kwargs):
            seen.extend((f"before {call}", name, _says(home / name)) for name in NAMES)
            try:
                return real(*args, **kwargs)
            finally:
                seen.extend((f"after {call}", name, _says(home / name)) for name in NAMES)

        monkeypatch.setattr(module, call, watched)
        if real in os.supports_dir_fd:
            monkeypatch.setattr(os, "supports_dir_fd", {*os.supports_dir_fd, watched})

    for call in ("rename", "replace", "unlink", "link", "symlink", "ftruncate", "write", "close"):
        watch(os, call)
    for call in ("move", "copyfileobj"):
        watch(shutil, call)
    return seen


def _fail_late(monkeypatch) -> None:
    """The endorsement of the second document fails, once both have been replaced."""

    def endorse(live: Path, _content: bytes) -> None:
        if live.name == NAMES[1]:
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(lp, "endorse_installed", endorse)


@pytest.mark.parametrize("fails", [False, True], ids=["lands", "rolls_back"])
def test_every_step_leaves_a_whole_document(home, bundle, steps, monkeypatch, capsys, fails):
    if fails:
        _fail_late(monkeypatch)

    assert _replace(bundle) == (1 if fails else 0), capsys.readouterr().out

    assert [step for step in steps if step[2] not in (OLD, NEW)] == []
    assert any(says == NEW for _call, _name, says in steps), "nothing was watched"
    for name in NAMES:
        assert _says(home / name) == (OLD if fails else NEW)


def test_the_old_documents_are_in_the_backup_folder(home, bundle, capsys):
    before = {name: (home / name).read_bytes() for name in NAMES}

    assert _replace(bundle) == 0, capsys.readouterr().out

    (backup,) = home.glob("pre-restore-*")
    assert {name: (backup / name).read_bytes() for name in NAMES} == before


@pytest.mark.parametrize("fails", [False, True], ids=["lands", "rolls_back"])
@pytest.mark.parametrize("was", ["link", "two names", "no room for a copy"])
def test_a_document_that_cannot_be_copied_still_never_leaves(
    home, bundle, steps, monkeypatch, capsys, tmp_path, was, fails
):
    live, other = home / NAMES[0], tmp_path / "other.json"
    if was == "link":
        shutil.copy(live, other)
        live.unlink()
        try:
            live.symlink_to(other)
        except OSError:
            pytest.skip("this account may not make a link")
    elif was == "two names":
        os.link(live, other)
    else:

        def full(*_args):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("kiro_crew.settings_swap._copy_old", full)
    if fails:
        _fail_late(monkeypatch)
    steps.clear()

    assert _replace(bundle) == (1 if fails else 0), capsys.readouterr().out

    assert [step for step in steps if step[2] not in (OLD, NEW)] == []
    assert _says(live) == (OLD if fails else NEW)
    assert live.is_symlink() == (was == "link" and fails)
    if was != "no room for a copy":
        assert _says(other) == OLD, "the restore wrote through to the other name"


def test_the_saved_copy_is_on_the_disk_before_the_rename(home, bundle, monkeypatch, capsys):
    """Or a power loss right after the rename could take the only copy of the old file."""
    synced: dict[int, object] = {}
    real = os.fsync

    def sync(fd):
        synced.setdefault(os.fstat(fd).st_ino, _says(home / NAMES[0]))
        real(fd)

    monkeypatch.setattr(os, "fsync", sync)

    assert _replace(bundle) == 0, capsys.readouterr().out

    (backup,) = home.glob("pre-restore-*")
    assert synced.get((backup / NAMES[0]).stat().st_ino) == OLD


def test_what_another_program_writes_meanwhile_is_kept(
    home, bundle, settings_swap, monkeypatch, capsys
):
    live = home / NAMES[0]
    real = settings_swap._save_old

    def save_then_edit(name, *args):
        copied = real(name, *args)
        if Path(name).name == NAMES[0]:
            edited = home / "edited"
            edited.write_text('{"note": "edited"}', encoding="utf-8")
            replace_with_retry(edited, live)
        return copied

    monkeypatch.setattr(settings_swap, "_save_old", save_then_edit)

    assert _replace(bundle) == 1

    assert "another program wrote it" in " ".join(capsys.readouterr())
    assert _says(live) == {"note": "edited"}


def test_a_link_into_a_folder_that_takes_no_files_is_replaced(home, bundle, tmp_path, capsys):
    live, folder = home / NAMES[0], tmp_path / "read_only"
    folder.mkdir()
    shutil.copy(live, folder / "c.json")
    live.unlink()
    try:
        live.symlink_to(folder / "c.json")
    except OSError:
        pytest.skip("this account may not make a link")
    folder.chmod(0o500)
    try:
        assert _replace(bundle) == 0, capsys.readouterr().out
        assert [p.name for p in folder.iterdir()] == ["c.json"] or os.access(folder, os.W_OK)
    finally:
        folder.chmod(0o700)

    assert _says(live) == NEW and not live.is_symlink()
    assert _says(folder / "c.json") == OLD


def test_a_document_that_cannot_be_saved_is_kept_and_named(home, bundle, monkeypatch, capsys):
    def no(*_args):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr("kiro_crew.settings_swap._save_old", no)

    assert _replace(bundle) == 1

    assert "Move it to another folder and re-run" in " ".join(capsys.readouterr())
    assert [_says(home / name) for name in NAMES] == [OLD, OLD]


def test_a_folder_at_the_name_is_refused_and_kept(home, bundle, capsys):
    live = home / NAMES[0]
    live.unlink()
    live.mkdir()
    (live / "mine").write_text("x", encoding="utf-8")

    assert _replace(bundle) == 1, capsys.readouterr().out

    assert (live / "mine").read_text(encoding="utf-8") == "x"


def test_a_save_waits_for_the_swap(home, bundle, settings_swap, monkeypatch, capsys):
    """The config lock is held from the copy of the old file to the rename over it."""
    from kiro_crew.config.loader_document import _held_lock_paths

    held: list[bool] = []
    real = settings_swap._save_old

    def save(*args):
        held.append(bool(_held_lock_paths()))
        return real(*args)

    monkeypatch.setattr(settings_swap, "_save_old", save)

    assert _replace(bundle) == 0, capsys.readouterr().out

    assert held == [True, True]


def test_an_edit_of_the_same_length_and_time_is_kept(
    home, bundle, settings_swap, monkeypatch, capsys
):
    """A disk with coarse times shows no change, so the bytes are compared too."""
    live = home / NAMES[0]
    real = settings_swap._save_old
    edited = json.dumps(OLD).replace("old", "own")

    def save_then_edit(name, *args):
        copied = real(name, *args)
        if Path(name).name == NAMES[0]:
            was = live.stat()
            live.write_text(edited, encoding="utf-8")
            os.utime(live, ns=(was.st_atime_ns, was.st_mtime_ns))
        return copied

    monkeypatch.setattr(settings_swap, "_save_old", save_then_edit)

    assert _replace(bundle) == 1

    assert "another program wrote it" in " ".join(capsys.readouterr())
    assert live.read_text(encoding="utf-8") == edited


def _fds(home: Path, backup: Path, pinned: bool):
    return (os.open(home, os.O_RDONLY), os.open(backup, os.O_RDONLY)) if pinned else None


@pytest.fixture(params=["pinned", "by_name"])
def install(request, settings_swap):
    """``install_settings_file`` on one name, on each path."""
    if request.param == "pinned" and unpinnable_argv():
        pytest.skip("no pinned staging on this platform")
    home = config_dir()
    backup = home / "pre-restore-x"
    backup.mkdir(parents=True)
    live = home / NAMES[0]
    fds = _fds(home, backup, request.param == "pinned")
    reached: list[int] = []

    def run(fill: bool = False) -> list[int]:
        settings_swap.install_settings_file(
            live,
            backup / live.name,
            json.dumps(NEW).encode(),
            fds=fds,
            fill=fill,
            reached=lambda: reached.append(1),
        )
        return reached

    run.live, run.saved = live, backup / live.name
    yield run
    for fd in fds or ():
        os.close(fd)


@pytest.fixture(params=["rename", "link"])
def publishes_by(request, settings_swap, monkeypatch) -> None:
    if request.param == "link":

        def unavailable(*_args, **_kwargs):
            raise NotImplementedError

        monkeypatch.setattr(settings_swap.platform_compat, "rename_noreplace", unavailable)


def test_a_fill_never_takes_the_place_of_a_file_made_meanwhile(
    install, publishes_by, settings_swap, monkeypatch
):
    """The setup of a pod writes its settings without the config lock."""
    real = settings_swap._publish_new

    def made_meanwhile(*args):
        install.live.write_text('{"note": "theirs"}', encoding="utf-8")
        return real(*args)

    monkeypatch.setattr(settings_swap, "_publish_new", made_meanwhile)

    assert install(fill=True) == []

    assert _says(install.live) == {"note": "theirs"}
    assert os.listdir(install.saved.parent) == []


def test_a_fill_puts_a_whole_file_at_a_free_name(install, publishes_by):
    assert install(fill=True) == [1]

    assert _says(install.live) == NEW and install.live.stat().st_nlink == 1
    assert os.listdir(install.saved.parent) == []


def test_a_fill_that_the_disk_cannot_do_safely_is_refused(install, settings_swap, monkeypatch):
    def no(*_args, **_kwargs):
        raise OSError(95, "Operation not supported")

    monkeypatch.setattr(settings_swap.platform_compat, "rename_noreplace", no)
    monkeypatch.setattr(settings_swap, "rename_with_retry", no)

    with pytest.raises(pinned_fs.PinnedPathRefusal, match="--include-config"):
        install(fill=True)

    assert not install.live.exists() and os.listdir(install.saved.parent) == []


def test_a_rollback_goes_on_when_the_replaced_file_cannot_be_kept(
    install, settings_swap, monkeypatch, capsys
):
    install.live.write_text(json.dumps(OLD), encoding="utf-8")
    install()

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "link", full)
    monkeypatch.setattr(settings_swap, "_write", full)

    settings_swap.put_back_settings_file(install.saved, install.live)

    assert _says(install.live) == OLD and "Could not keep" in capsys.readouterr().out


def test_a_link_whose_lock_file_is_a_link_too_does_not_lock_twice(install, tmp_path):
    other = tmp_path / "other.json"
    other.write_text(json.dumps(OLD), encoding="utf-8")
    lock = tmp_path / "other.json.lock"
    lock.touch()
    try:
        install.live.symlink_to(other)
        install.live.with_name("config.json.lock").symlink_to(lock)
    except OSError:
        pytest.skip("this account may not make a link")

    assert install() == [1]

    assert _says(install.live) == NEW and _says(other) == OLD


@pytest.mark.parametrize("before", [OLD, None], ids=["a file before", "none before"])
def test_a_save_after_the_swap_is_in_the_backup_after_a_rollback(
    install, settings_swap, before, capsys
):
    if before is not None:
        install.live.write_text(json.dumps(before), encoding="utf-8")
    install()
    install.live.write_text('{"note": "saved since"}', encoding="utf-8")

    settings_swap.put_back_settings_file(install.saved, install.live)

    assert _says(install.live) == before if before else not install.live.exists()
    kept = install.saved.with_name("config.json.replaced")
    assert _says(kept) == {"note": "saved since"} and str(kept) in capsys.readouterr().out


def test_a_rollback_of_a_swap_that_did_not_land_keeps_no_second_copy(install, settings_swap):
    install.live.write_text(json.dumps(OLD), encoding="utf-8")
    shutil.copy(install.live, install.saved)

    settings_swap.put_back_settings_file(install.saved, install.live)

    assert _says(install.live) == OLD and os.listdir(install.saved.parent) == []


def test_the_folders_are_synced_between_the_save_and_the_rename(
    install, settings_swap, monkeypatch
):
    install.live.write_text(json.dumps(OLD), encoding="utf-8")
    synced: list[tuple[str, bool, object]] = []

    def note(_target, path):
        synced.append((Path(path).name, install.saved.exists(), _says(install.live)))

    monkeypatch.setattr(settings_swap, "_sync_folder", note)

    install()

    folders = [install.saved.parent.name, install.live.parent.name]
    assert synced == [(name, True, OLD) for name in folders]


def test_the_new_file_is_staged_before_the_old_one_is_copied(install, settings_swap, monkeypatch):
    """So the copy is what fails on a disk with room for one, and it needs none."""
    install.live.write_text(json.dumps(OLD), encoding="utf-8")

    def full(*_args):
        (staged,) = (p for p in install.live.parent.iterdir() if p.name.endswith(".tmp"))
        assert _says(staged) == NEW
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(settings_swap, "_copy_old", full)

    assert install() == [1]

    assert (_says(install.saved), _says(install.live)) == (OLD, NEW)


@pytest.mark.parametrize("mode", [0o600, 0o640], ids=["private", "shared"])
def test_the_old_file_comes_back_with_its_mode_and_attributes(install, settings_swap, mode):
    install.live.write_text(json.dumps(OLD), encoding="utf-8")
    install.live.chmod(mode)
    marked = hasattr(os, "setxattr")
    if marked:
        try:
            os.setxattr(install.live, "user.mark", b"mine")
        except OSError:
            marked = False
    before = install.live.stat()

    install()
    settings_swap.put_back_settings_file(install.saved, install.live)

    assert install.live.stat().st_mode == before.st_mode
    if marked:
        assert os.getxattr(install.live, "user.mark") == b"mine"


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX modes and groups")
def test_a_file_that_others_may_read_is_saved_as_itself(install):
    """A copy would take this account's own group, and give that group the bits of another."""
    install.live.write_text(json.dumps(OLD), encoding="utf-8")
    install.live.chmod(0o640)
    before = install.live.stat()

    install()

    assert os.path.samestat(install.saved.stat(), before)
    assert _says(install.live) == NEW


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX modes and groups")
def test_a_shared_file_that_takes_no_second_name_is_refused_and_kept(
    install, settings_swap, monkeypatch
):
    install.live.write_text(json.dumps(OLD), encoding="utf-8")
    install.live.chmod(0o640)
    before = install.live.stat()

    def no(*_args, **_kwargs):
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(settings_swap.os, "link", no)

    with pytest.raises(pinned_fs.PinnedPathRefusal, match="Move it to another folder"):
        install()

    assert os.path.samestat(install.live.stat(), before) and _says(install.live) == OLD
    assert not install.saved.exists()


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="opens a folder")
@pytest.mark.parametrize("by_path", [False, True], ids=["folder handle", "folder path"])
def test_on_macos_the_backup_folder_hands_no_access_to_the_copy(
    install, settings_swap, monkeypatch, by_path
):
    install.live.write_text(json.dumps(OLD), encoding="utf-8")
    install.live.chmod(0o600)
    folder, order = install.saved.parent.stat(), []

    def clear(fd):
        assert os.path.samestat(os.fstat(fd), folder)
        order.append("cleared")

    def copy(*args):
        order.append("copied")
        return b""

    monkeypatch.setattr(settings_swap.platform_compat, "IS_MACOS", True)
    monkeypatch.setattr(settings_swap.macos_acl, "has_extended_acl", lambda _fd: True)
    monkeypatch.setattr(settings_swap.macos_acl, "clear_extended_acl", clear)
    monkeypatch.setattr(settings_swap, "_copy_old", copy)
    pinned = os.open(install.saved.parent, os.O_RDONLY)
    try:
        settings_swap._save_old(
            str(install.live),
            str(install.saved),
            os.lstat(install.live),
            None,
            None if by_path else pinned,
        )
    finally:
        os.close(pinned)

    assert order == ["cleared", "copied"]


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX modes and groups")
def test_a_refused_swap_leaves_a_shared_file_with_one_name(install, settings_swap, monkeypatch):
    install.live.write_text(json.dumps(OLD), encoding="utf-8")
    install.live.chmod(0o640)
    real = settings_swap._save_old

    def save_then_edit(*args):
        copied = real(*args)
        install.live.write_text(json.dumps({"note": "edited in place"}), encoding="utf-8")
        return copied

    monkeypatch.setattr(settings_swap, "_save_old", save_then_edit)

    with pytest.raises(pinned_fs.PinnedPathRefusal):
        install()

    assert _says(install.live) == {"note": "edited in place"}
    assert install.live.stat().st_nlink == 1


def test_on_windows_the_copy_takes_the_access_list_and_read_only_mark_of_the_old_file(
    install, settings_swap, monkeypatch
):
    install.live.write_text(json.dumps(OLD), encoding="utf-8")
    install.live.chmod(0o400)
    given: list[tuple[str, bytes, object]] = []
    monkeypatch.setattr(settings_swap.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(settings_swap.sys, "platform", "win32")
    monkeypatch.setattr(settings_swap, "_write", lambda p, _fd, c: Path(p).write_bytes(c))
    monkeypatch.setattr(settings_swap.windows_acl, "read_carried_dacl", lambda p: p.encode())
    monkeypatch.setattr(
        settings_swap.windows_acl,
        "apply_carried_dacl",
        lambda p, dacl: given.append((p, dacl, _says(Path(p)))),
    )

    settings_swap._copy_old(
        str(install.live), str(install.saved), os.lstat(install.live), None, None
    )

    assert given == [(str(install.saved), str(install.live).encode(), OLD)]
    assert not install.saved.stat().st_mode & 0o200


def test_on_windows_a_copy_that_cannot_take_the_access_list_is_not_left_behind(
    install, settings_swap, monkeypatch
):
    install.live.write_text(json.dumps(OLD), encoding="utf-8")

    def no(*_args):
        raise OSError("SetFileSecurityW failed")

    monkeypatch.setattr(settings_swap.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(settings_swap.sys, "platform", "win32")
    monkeypatch.setattr(settings_swap, "_write", lambda p, _fd, c: Path(p).write_bytes(c))
    monkeypatch.setattr(settings_swap.windows_acl, "read_carried_dacl", lambda _p: b"list")
    monkeypatch.setattr(settings_swap.windows_acl, "apply_carried_dacl", no)

    saved = settings_swap._save_old(
        str(install.live), str(install.saved), os.lstat(install.live), None, None
    )

    assert saved is None and os.path.samefile(install.live, install.saved)


def test_on_windows_the_copy_is_locked_to_its_owner_before_it_holds_a_byte(
    install, settings_swap, monkeypatch
):
    install.live.write_text(json.dumps(OLD), encoding="utf-8")
    asked: list[dict] = []
    monkeypatch.setattr(settings_swap.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(settings_swap.windows_acl, "read_carried_dacl", lambda _p: None)
    monkeypatch.setattr(
        settings_swap, "atomic_write", lambda _p, _c, **options: asked.append(options)
    )

    settings_swap._copy_old(
        str(install.live), str(install.saved), os.lstat(install.live), None, None
    )

    assert [options["restrict_to_owner"] for options in asked] == [True]


def test_a_folder_link_is_moved_aside_and_back(
    home, bundle, settings_swap, monkeypatch, tmp_path, capsys
):
    """Windows puts no file over a junction or a folder link, so it cannot stay at the name."""
    live, folder = home / NAMES[0], tmp_path / "folder"
    folder.mkdir()
    live.unlink()
    try:
        live.symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make a link")
    folder_link = os.lstat(live).st_ino
    monkeypatch.setattr(settings_swap, "_is_folder_link", lambda found: found.st_ino == folder_link)
    monkeypatch.setattr(snap, "_staging_is_pinned", lambda **_k: False)

    assert _replace(bundle) == 0, capsys.readouterr().out

    (backup,) = home.glob("pre-restore-*")
    assert _says(live) == NEW and not live.is_symlink() and (backup / NAMES[0]).is_symlink()

    settings_swap.put_back_settings_file(backup / NAMES[0], live)

    assert live.is_symlink() and list(folder.iterdir()) == []


@pytest.mark.parametrize("writer", ["update", "save", "restore"])
def test_a_save_that_waited_for_a_swap_writes_the_file_in_effect(tmp_path, monkeypatch, writer):
    """It found a link before it waited; the swap put a file there."""
    from kiro_crew.config import KiroCrewConfig, config_history_writes, loader, loader_document

    live, other = config_dir() / NAMES[0], tmp_path / "other.json"
    live.parent.mkdir(parents=True, exist_ok=True)
    other.write_text(json.dumps(OLD), encoding="utf-8")
    try:
        live.symlink_to(other)
    except OSError:
        pytest.skip("this account may not make a link")
    cfg = KiroCrewConfig.load()
    loaded = _says(other)
    real = loader_document._config_write_lock
    swapped: list[int] = []

    def swap_first(path, **kwargs):
        if not swapped:
            swapped.append(1)
            live.unlink()
            live.write_text(json.dumps({**OLD, "note": "new"}), encoding="utf-8")
            lp.endorse_installed(live, live.read_bytes())
        return real(path, **kwargs)

    monkeypatch.setattr(loader_document, "_config_write_lock", swap_first)

    if writer == "update":
        loader.update_config_locked(mutate=lambda data: {**data, "mark": 1})
        assert _says(live)["mark"] == 1 and _says(live)["note"] == "new"
    elif writer == "save":
        cfg.save()
        assert "meta" in _says(live)
    else:
        with config_history_writes.replacing_config():
            held = loader_document._held_lock_paths()
            assert str(live) + ".lock" in held

    assert swapped and _says(other) == loaded
