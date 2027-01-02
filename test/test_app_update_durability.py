"""An installed or updated app is on disk before its record says it is there.

A power cut before the kernel wrote the copied files back leaves them named and empty.
``os.fsync`` is spied: a file counts when its device and inode were synced, since a
rename keeps both.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture
from app_manager_helpers import _make_app_source

from kiro_crew.apps import manager, protected_app_state, protected_app_ui
from kiro_crew.apps.manager import _read_installed, app_dir, install_app, update_app
from kiro_crew.platform_compat import IS_WINDOWS

Identity = tuple[int, int]


def _source(root: Path, version: str) -> Path:
    src = _make_app_source(root, version=version)
    (src / "backend" / "deep").mkdir(parents=True)
    (src / "backend" / "deep" / "main.py").write_text(f"V = {version!r}\n", encoding="utf-8")
    (src / "ui").mkdir()
    (src / "ui" / "index.html").write_text(f"<p>{version}</p>", encoding="utf-8")
    (src / "ui" / "app.js").write_text(f"v = {version!r}", encoding="utf-8")
    return src


def _identity(path: Path) -> Identity:
    st = os.stat(path)
    return st.st_dev, st.st_ino


def _tree(root: Path) -> tuple[set[str], set[str]]:
    """The shipped files and folders under *root*, relative to it."""
    files, folders = set(), {"."}
    for path in root.rglob("*"):
        (folders if path.is_dir() else files).add(str(path.relative_to(root)))
    return files, folders


@pytest.fixture
def synced(monkeypatch: pytest.MonkeyPatch) -> set[Identity]:
    seen: set[Identity] = set()
    real_fsync = os.fsync

    def _spy(fd: int) -> None:
        real_fsync(fd)
        st = os.fstat(fd)
        seen.add((st.st_dev, st.st_ino))

    monkeypatch.setattr(os, "fsync", _spy)
    return seen


@pytest.mark.parametrize("operation", ["install", "update"])
def test_an_app_is_on_disk_before_its_record_is_written(
    operation: str,
    tmp_path: Path,
    app_home: Path,
    synced: set[Identity],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, source = install_app, _source(tmp_path, "1.0.0")
    if operation == "update":
        assert install_app(source).ok
        run, source = update_app, _source(tmp_path / "v2", "2.0.0")
        synced.clear()
    files, folders = _tree(source)
    dest = app_dir("test-app")
    record = dest / "installed.json"
    at_record: list[set[Identity]] = []
    real_write = manager.atomic_write

    def _write(path: Path, *args: object, **kwargs: object) -> None:
        if Path(path) == record:
            at_record.append(set(synced))
        real_write(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(manager, "atomic_write", _write)

    result = run(source)

    assert result.ok, result.error
    before = at_record[0]
    scripts = protected_app_ui.copy_root("test-app")
    grants = protected_app_state.grants_path("test-app")
    assert sorted(f for f in files if _identity(dest / f) not in before) == []
    assert _identity(scripts / "app.js") in before
    assert _identity(grants) in before
    assert _identity(record) in synced
    secret = protected_app_state.secret_path("test-app")
    if operation == "install":
        assert _identity(secret) in before
    if not IS_WINDOWS:  # Windows has no directory descriptor to sync.
        # The root folder is the installed one, synced once the record is in it.
        assert sorted(d for d in folders - {"."} if _identity(dest / d) not in before) == []
        assert _identity(dest) in synced
        for folder in (scripts, scripts.parent, scripts.parent.parent, grants.parent):
            assert _identity(folder) in before
        if operation == "install":
            assert _identity(secret.parent) in before


def test_a_replaced_legacy_secret_is_on_disk_before_the_old_file_goes(
    app_home: Path, synced: set[Identity], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.token_auth import replace_legacy_app_secret

    legacy = app_dir("test-app") / ".app_secret"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("old", encoding="utf-8")
    at_unlink: list[set[Identity]] = []
    real_unlink = Path.unlink

    def _unlink(self: Path, missing_ok: bool = False) -> None:
        if self == legacy:
            at_unlink.append(set(synced))
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _unlink)

    assert replace_legacy_app_secret("test-app")

    secret = protected_app_state.secret_path("test-app")
    assert _identity(secret) in at_unlink[0]
    if not IS_WINDOWS:
        assert {_identity(secret.parent), _identity(secret.parent.parent)} <= at_unlink[0]


def test_a_dropped_startup_approval_is_gone_from_disk(
    tmp_path: Path, app_home: Path, synced: set[Identity], monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_app_state.write_startup_text("test-app", "{}")
    folder = protected_app_state._record_path(
        protected_app_state.APP_STARTUP_KIND, "test-app", ".json"
    ).parent
    synced.clear()

    assert install_app(_source(tmp_path, "1.0.0")).ok

    assert protected_app_state.read_startup_text("test-app") is None
    assert IS_WINDOWS or _identity(folder) in synced


def test_a_secret_that_cannot_be_read_stops_the_install_and_stays(
    tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_app_state.write_secret("test-app", "kept-secret")
    real_read = protected_app_state.read_secret

    def _refuse(name: str) -> str:
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(protected_app_state, "read_secret", _refuse)

    assert not install_app(_source(tmp_path, "1.0.0")).ok
    assert real_read("test-app") == "kept-secret"


def _refuse_file_syncs_of(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    from kiro_crew.apps import tree_sync

    real = tree_sync._sync_file

    def _sync(path: str) -> None:
        if Path(path).name == name:
            raise OSError(errno.EIO, "disk refused the write")
        real(path)

    monkeypatch.setattr(tree_sync, "_sync_file", _sync)


def test_a_disk_that_refuses_the_sync_installs_nothing(
    tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse_file_syncs_of(monkeypatch, "main.py")

    result = install_app(_source(tmp_path, "1.0.0"))

    assert not result.ok
    assert "disk refused the write" in result.error
    assert _read_installed("test-app") is None
    assert not app_dir("test-app").exists()


@pytest.mark.parametrize("prior", [None, "kept-secret"])
def test_a_failed_record_write_puts_the_earlier_secret_back(
    prior: str | None, tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if prior:
        protected_app_state.write_secret("test-app", prior)
    record = app_dir("test-app") / "installed.json"
    seen: list[str | None] = []
    real_write = manager.atomic_write

    def _refuse(path: Path, *args: object, **kwargs: object) -> None:
        if Path(path) == record:
            seen.append(protected_app_state.read_secret("test-app"))
            raise OSError(errno.ENOSPC, "No space left on device")
        real_write(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(manager, "atomic_write", _refuse)

    assert not install_app(_source(tmp_path, "1.0.0")).ok
    assert seen and seen[0] and seen[0] != prior
    assert protected_app_state.read_secret("test-app") == prior


def test_a_disk_that_refuses_the_sync_keeps_the_old_version(
    tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert install_app(_source(tmp_path, "1.0.0")).ok
    _refuse_file_syncs_of(monkeypatch, "main.py")

    result = update_app(_source(tmp_path / "v2", "2.0.0"))

    assert not result.ok
    record = _read_installed("test-app")
    assert record is not None and record.version == "1.0.0"
    main = app_dir("test-app") / "backend" / "deep" / "main.py"
    assert main.read_text(encoding="utf-8") == "V = '1.0.0'\n"


def test_a_folder_that_refuses_the_sync_after_the_record_rolls_the_update_back(
    tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert install_app(_source(tmp_path, "1.0.0")).ok
    real = manager.fsync_dir
    refused: list[Path] = []

    def _sync(path: Path, **kwargs: bool) -> None:
        if not refused:
            refused.append(Path(path))
            raise OSError(errno.EIO, "disk refused the write")
        real(path, **kwargs)

    monkeypatch.setattr(manager, "fsync_dir", _sync)

    result = update_app(_source(tmp_path / "v2", "2.0.0"))

    assert refused == [app_dir("test-app")]
    assert not result.ok
    record = _read_installed("test-app")
    assert record is not None and record.version == "1.0.0"


def test_a_tree_larger_than_one_batch_is_synced_whole_and_never_queued_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import tree_sync

    monkeypatch.setattr(tree_sync, "_BATCH", 4)
    root = tmp_path / "tree"
    listed = 0
    done: list[str] = []
    ahead: list[int] = []
    real_jobs = tree_sync._jobs

    def _count(folder: str) -> Iterator[tuple[Callable[[str], None], str]]:
        nonlocal listed
        for job in real_jobs(folder):
            if folder == str(root):  # the walk calls itself for each folder
                listed += 1
                ahead.append(listed - len(done))
            yield job

    monkeypatch.setattr(tree_sync, "_sync_file", done.append)
    monkeypatch.setattr(tree_sync, "fsync_dir", lambda path: done.append(str(path)))
    monkeypatch.setattr(tree_sync, "_jobs", _count)
    for n in range(3):
        (root / f"d{n}").mkdir(parents=True)
        for m in range(5):
            (root / f"d{n}" / f"f{m}").write_text("x", encoding="utf-8")

    tree_sync.sync_tree(root)

    expected = {str(root.parent), str(root), *(str(p) for p in root.rglob("*"))}
    assert sorted(done) == sorted(expected)
    assert max(ahead) <= 4


@pytest.mark.real_disk_sync(reason="the platform must accept a sync of a read-only file")
def test_a_read_only_file_is_synced_and_stays_read_only(
    tmp_path: Path, synced: set[Identity]
) -> None:
    from kiro_crew.apps import tree_sync

    path = tmp_path / "tree" / "asset.bin"
    path.parent.mkdir()
    path.write_text("x", encoding="utf-8")
    path.chmod(stat.S_IREAD)
    try:
        tree_sync.sync_tree(path.parent)
        assert _identity(path) in synced
        assert not path.stat().st_mode & stat.S_IWRITE
    finally:
        path.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_workers_that_cannot_start_are_a_disk_error_the_update_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import tree_sync

    class _NoThreads(ThreadPoolExecutor):
        def submit(self, *_a: object, **_kw: object):  # type: ignore[no-untyped-def, override]
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(tree_sync, "ThreadPoolExecutor", _NoThreads)

    with pytest.raises(OSError, match="can't start new thread"):
        tree_sync.sync_tree(tmp_path)


@pytest.mark.parametrize("name", ["EINVAL", "ENOTSUP", "EOPNOTSUPP", "EIO", "ENOSPC"])
def test_a_file_system_without_a_sync_is_no_failure_and_a_failing_disk_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from kiro_crew.apps import tree_sync

    (tmp_path / "tree").mkdir()
    (tmp_path / "tree" / "file").write_text("x", encoding="utf-8")
    code = getattr(errno, name)

    def _refuse(_fd: int) -> None:
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, "fsync", _refuse)
    if name in ("EIO", "ENOSPC"):
        with pytest.raises(OSError) as caught:
            tree_sync.sync_tree(tmp_path / "tree")
        assert caught.value.errno == code
    else:
        tree_sync.sync_tree(tmp_path / "tree")
