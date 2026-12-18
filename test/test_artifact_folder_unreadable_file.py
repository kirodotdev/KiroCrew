"""A folder file that could not be read is not replaced by a write.

Every way the read can end:

* the file is absent: the store starts empty and the first write creates it;
* the file exists but cannot be read: the store starts empty, and every write
  reads the file again before it changes anything. While the file still cannot be
  read the write raises ``OSError`` and leaves the file and the tree as they were;
  once it reads, the write works on the folders the file holds;
* the file reads but its content is damaged: the store starts empty and the next
  write replaces it.
"""

import json
import os

import pytest

from kiro_crew.artifact_store import folders as folders_mod
from kiro_crew.artifact_store.folders import ArtifactFolderStore
from kiro_crew.artifact_store.model import ArtifactNotFoundError
from kiro_crew.artifacts import ArtifactStore

_POSIX_READ_FAULT = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="a mode-000 file is still readable on Windows and as root",
)

_ROOT = "aaaaaaaaaaaa"
_CHILD = "bbbbbbbbbbbb"
_EARLIER = [
    {"id": _ROOT, "name": "Reports", "order": 0, "parent_id": ""},
    {"id": _CHILD, "name": "Plans", "order": 1, "parent_id": _ROOT},
]


def _names(path):
    return sorted(f["name"] for f in json.loads(path.read_text(encoding="utf-8")))


def _records(path):
    return {f["id"]: f for f in json.loads(path.read_text(encoding="utf-8"))}


@pytest.fixture
def folder_file(tmp_path):
    path = tmp_path / "artifact_folders.json"
    path.write_text(json.dumps(_EARLIER), encoding="utf-8")
    yield path
    path.chmod(0o600)


@pytest.fixture
def faulted(folder_file):
    """A store built while the file cannot be read; the file stays unreadable."""
    folder_file.chmod(0)
    store = ArtifactFolderStore(folder_file)
    assert store.list() == []
    return store, folder_file


def _clear(path):
    path.chmod(0o600)


def _delete(store, folder_id, tmp_path):
    store.delete(folder_id, delete_contents=False, artifact_store=ArtifactStore(tmp_path / "a"))


# Each write on an id of the file, and what it does to that file's record.
_ON_DISK_WRITES = {
    "create": (lambda s, t: s.create("New"), None),
    "rename": (lambda s, t: s.rename(_CHILD, "Renamed"), lambda r: r[_CHILD]["name"] == "Renamed"),
    "reparent": (lambda s, t: s.reparent(_CHILD, ""), lambda r: r[_CHILD]["parent_id"] == ""),
    "set_icon": (lambda s, t: s.set_icon(_CHILD, "x"), lambda r: r[_CHILD]["icon"] == "x"),
    "set_color": (
        lambda s, t: s.set_color(_CHILD, "#ff0000"),
        lambda r: r[_CHILD]["color"] == "#ff0000",
    ),
    "reorder": (
        lambda s, t: s.reorder([{"id": _CHILD, "order": 7}]),
        lambda r: r[_CHILD]["order"] == 7,
    ),
    "generated_icon": (
        lambda s, t: s.set_icon_if_epoch(_CHILD, "y", expected_epoch=0),
        lambda r: r[_CHILD]["icon"] == "y",
    ),
    "resolve_path": (lambda s, t: s.resolve_path("Made/Fresh", create_missing=True), None),
    "delete": (lambda s, t: _delete(s, _CHILD, t), lambda r: _CHILD not in r),
}


@_POSIX_READ_FAULT
@pytest.mark.parametrize("op", sorted(_ON_DISK_WRITES))
def test_a_write_refuses_while_the_file_cannot_be_read(faulted, tmp_path, op):
    store, path = faulted
    _clear(path)
    before = path.read_bytes()
    path.chmod(0)

    with pytest.raises(OSError):
        _ON_DISK_WRITES[op][0](store, tmp_path)

    _clear(path)
    assert path.read_bytes() == before
    assert store.list() == []
    assert [p.name for p in path.parent.iterdir() if p.name != "a"] == [path.name]


@_POSIX_READ_FAULT
@pytest.mark.parametrize(
    "op", sorted(name for name, (_, check) in _ON_DISK_WRITES.items() if check is not None)
)
def test_a_write_on_a_folder_of_the_file_succeeds_once_the_file_reads(faulted, tmp_path, op):
    store, path = faulted
    with pytest.raises(OSError):
        _ON_DISK_WRITES[op][0](store, tmp_path)

    _clear(path)
    _ON_DISK_WRITES[op][0](store, tmp_path)

    records = _records(path)
    assert _ROOT in records
    assert _ON_DISK_WRITES[op][1](records)
    assert {f["id"] for f in store.list()} == set(records)


@_POSIX_READ_FAULT
def test_create_keeps_the_folders_of_the_file_and_orders_after_them(faulted):
    store, path = faulted
    with pytest.raises(OSError):
        store.create("New")

    _clear(path)
    created = store.create("New")

    assert _names(path) == ["New", "Plans", "Reports"]
    assert created["order"] > max(f["order"] for f in _EARLIER)


@_POSIX_READ_FAULT
def test_a_path_through_an_existing_name_is_made_under_the_existing_folder(faulted):
    store, path = faulted
    with pytest.raises(OSError):
        store.resolve_path("Reports/2026", create_missing=True)

    _clear(path)
    leaf = store.resolve_path("Reports/2026", create_missing=True)

    records = _records(path)
    assert records[leaf]["name"] == "2026"
    assert records[leaf]["parent_id"] == _ROOT
    assert sorted(f["name"] for f in records.values() if f["parent_id"] == "") == ["Reports"]


@_POSIX_READ_FAULT
@pytest.mark.parametrize("path_ref", ["Reports/2026", "Made/Fresh"])
def test_a_write_whose_save_fails_after_the_file_reads_leaves_both_as_they_were(
    faulted, monkeypatch, path_ref
):
    store, path = faulted
    _clear(path)
    before = path.read_bytes()

    def refuse(src, dst):
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(folders_mod, "replace_with_retry", refuse)
        with pytest.raises(OSError):
            store.resolve_path(path_ref, create_missing=True)

    assert path.read_bytes() == before
    assert sorted(f["name"] for f in store.list()) == ["Plans", "Reports"]
    store.create("Kept")
    assert _names(path) == ["Kept", "Plans", "Reports"]


@_POSIX_READ_FAULT
def test_lookups_read_nothing_from_the_file_after_a_fault(faulted, monkeypatch):
    store, path = faulted
    _clear(path)
    reads = []
    real = getattr(folders_mod, "read_bytes_with_retry", None)

    def counting(target, **kwargs):
        reads.append(target)
        return real(target, **kwargs)

    monkeypatch.setattr(folders_mod, "read_bytes_with_retry", counting, raising=False)

    assert store.resolve_path("") == ""
    with pytest.raises(ArtifactNotFoundError):
        store.resolve_path("Reports")
    assert store.list() == []
    assert store.get(_ROOT) is None
    assert not store.exists(_ROOT)
    assert store.subtree_ids(_ROOT) == set()
    assert store.breadcrumbs() == {}
    assert reads == []


@_POSIX_READ_FAULT
def test_a_write_that_read_the_file_reads_it_no_more(faulted, monkeypatch):
    store, path = faulted
    _clear(path)
    store.create("First")
    reads = []
    real = getattr(folders_mod, "read_bytes_with_retry", None)

    def counting(target, **kwargs):
        reads.append(target)
        return real(target, **kwargs)

    monkeypatch.setattr(folders_mod, "read_bytes_with_retry", counting, raising=False)
    path.chmod(0)

    store.create("Second")

    _clear(path)
    assert reads == []
    assert _names(path) == ["First", "Plans", "Reports", "Second"]


def test_an_absent_file_starts_empty_and_the_first_write_creates_it(tmp_path):
    path = tmp_path / "artifact_folders.json"

    store = ArtifactFolderStore(path)
    assert store.list() == []
    store.create("New")

    assert _names(path) == ["New"]


@pytest.mark.parametrize("content", [b"{not json", b"\xff\xfe\x00", b'{"a": 1}'])
def test_a_file_with_damaged_content_starts_empty_and_the_next_write_replaces_it(tmp_path, content):
    path = tmp_path / "artifact_folders.json"
    path.write_bytes(content)

    store = ArtifactFolderStore(path)
    assert store.list() == []
    store.create("New")

    assert _names(path) == ["New"]


@_POSIX_READ_FAULT
def test_a_file_that_turns_damaged_after_the_fault_is_replaced_like_one_damaged_at_start(faulted):
    store, path = faulted
    _clear(path)
    path.write_text("{not json", encoding="utf-8")

    store.create("New")

    assert _names(path) == ["New"]


@_POSIX_READ_FAULT
def test_a_file_that_goes_missing_after_the_fault_is_created_by_the_next_write(faulted):
    store, path = faulted
    _clear(path)
    path.unlink()

    store.create("New")

    assert _names(path) == ["New"]


def test_a_read_that_raises_at_start_keeps_the_file_on_every_platform(tmp_path, monkeypatch):
    """The fault is the read itself raising, so this case also runs on Windows and as root."""
    path = tmp_path / "artifact_folders.json"
    path.write_text(json.dumps(_EARLIER), encoding="utf-8")
    real = getattr(folders_mod, "read_bytes_with_retry", None)
    held = [True]

    def reader(target, *args, **kwargs):
        if held[0]:
            raise PermissionError(13, "the file is held without read sharing", str(target))
        return real(target, *args, **kwargs)

    monkeypatch.setattr(folders_mod, "read_bytes_with_retry", reader, raising=False)
    store = ArtifactFolderStore(path)
    assert store.list() == []
    before = path.read_bytes()

    with pytest.raises(OSError):
        store.create("New")
    assert path.read_bytes() == before
    assert store.list() == []

    held[0] = False
    store.create("New")
    assert _names(path) == ["New", "Plans", "Reports"]
