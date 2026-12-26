"""``mate_config.write_mate_config(only_if_absent=True)``: the no-replace publish.

The staged file is moved onto the name with ``os.rename`` on Windows (which refuses an
existing destination there), else with an atomic no-replace rename where the platform
has one, with a hard link where it does not, and with an exclusive create of the name
on a filesystem without hard links; every way, an entry already at the path is never
replaced.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from conftest import requires_symlinks
from kiro_crew import mate_config, platform_compat
from kiro_crew.atomic_write import text_bytes
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: Windows publishes with ``os.rename`` (its own tests below); the link and
#: exclusive-create fallbacks and POSIX modes run everywhere else.
posix_publish_only = pytest.mark.skipif(
    platform_compat.IS_WINDOWS, reason="Windows publishes a Bot file with os.rename"
)


@pytest.fixture
def kiro(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "kiro"
    (home / "agents").mkdir(parents=True)
    monkeypatch.setenv("KIRO_HOME", str(home))
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: home)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: home / "agents")
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return home


def _no_rename(*_a: object, **_k: object) -> None:
    raise NotImplementedError("atomic no-replace rename is unavailable")


@pytest.mark.parametrize("rename_available", [True, False])
def test_absent_file_is_written_by_either_publish(
    kiro: Path, monkeypatch: pytest.MonkeyPatch, rename_available: bool
) -> None:
    if not rename_available:
        monkeypatch.setattr(platform_compat, "rename_noreplace", _no_rename)
    path = mate_config.write_mate_config("Ana", only_if_absent=True)
    assert path == mate_config.mate_config_path("Ana")
    assert json.loads(path.read_text(encoding="utf-8")) == mate_config.minimal_mate_spec("Ana")
    leftovers = [p.name for p in path.parent.iterdir() if p.name != path.name]
    assert all(not name.startswith("Ana.json.") for name in leftovers), leftovers


@pytest.mark.parametrize("rename_available", [True, False])
def test_an_entry_that_appears_before_the_publish_is_kept(
    kiro: Path, monkeypatch: pytest.MonkeyPatch, rename_available: bool
) -> None:
    target = mate_config.mate_config_path("Ana")
    real_stage = mate_config._stage_spec

    def stage_then_race(path: Path, text: str) -> str:
        staged = real_stage(path, text)
        target.write_bytes(b'{"owner": "someone else"}')
        return staged

    monkeypatch.setattr(mate_config, "_stage_spec", stage_then_race)
    if not rename_available:
        monkeypatch.setattr(platform_compat, "rename_noreplace", _no_rename)
    assert mate_config.write_mate_config("Ana", only_if_absent=True) is None
    assert target.read_bytes() == b'{"owner": "someone else"}'


def _windows_rename(
    monkeypatch: pytest.MonkeyPatch, sharing_violations: int = 0
) -> list[tuple[str, str]]:
    """Windows' publish on this host: ``os.rename`` with its refusal of an existing name,
    the first *sharing_violations* calls failing as a sharing violation (``PermissionError``).
    """
    import os

    calls: list[tuple[str, str]] = []
    real_rename = os.rename

    def rename(src: object, dst: object, *a: object, **k: object) -> None:
        calls.append((str(src), str(dst)))
        if len(calls) <= sharing_violations:
            raise PermissionError(13, "The process cannot access the file: it is in use")
        if os.path.lexists(str(dst)):
            raise FileExistsError(17, "Cannot create a file when that file already exists")
        real_rename(src, dst, *a, **k)

    def no_link(*_a: object, **_k: object) -> None:
        raise AssertionError("the Windows publish never hard-links")

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(os, "link", no_link)
    monkeypatch.setattr(platform_compat, "rename_noreplace", _no_rename)
    return calls


def test_on_windows_the_publish_is_a_rename(kiro: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _windows_rename(monkeypatch)

    path = mate_config.write_mate_config("Ana", only_if_absent=True)

    assert path == mate_config.mate_config_path("Ana")
    assert [dst for _src, dst in calls] == [str(path)]
    assert json.loads(path.read_text(encoding="utf-8")) == mate_config.minimal_mate_spec("Ana")
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_on_windows_an_entry_that_appears_before_the_publish_is_kept(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = mate_config.mate_config_path("Ana")
    real_stage = mate_config._stage_spec

    def stage_then_race(path: Path, text: str) -> str:
        staged = real_stage(path, text)
        target.write_bytes(b'{"owner": "someone else"}')
        return staged

    monkeypatch.setattr(mate_config, "_stage_spec", stage_then_race)
    calls = _windows_rename(monkeypatch)

    assert mate_config.write_mate_config("Ana", only_if_absent=True) is None
    assert [dst for _src, dst in calls] == [str(target)]
    assert target.read_bytes() == b'{"owner": "someone else"}'
    assert [p.name for p in target.parent.iterdir()] == [target.name]


def test_on_windows_the_publish_retries_a_sharing_violation(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another process holding the staged file open fails the rename with a sharing
    # violation; the publish retries it and the file is written.
    calls = _windows_rename(monkeypatch, sharing_violations=2)

    path = mate_config.write_mate_config("Ana", only_if_absent=True)

    assert path == mate_config.mate_config_path("Ana")
    assert [dst for _src, dst in calls] == [str(path)] * 3
    assert json.loads(path.read_text(encoding="utf-8")) == mate_config.minimal_mate_spec("Ana")
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_on_windows_a_retried_publish_still_keeps_an_entry_that_appeared(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = mate_config.mate_config_path("Ana")
    real_stage = mate_config._stage_spec

    def stage_then_race(path: Path, text: str) -> str:
        staged = real_stage(path, text)
        target.write_bytes(b'{"owner": "someone else"}')
        return staged

    monkeypatch.setattr(mate_config, "_stage_spec", stage_then_race)
    calls = _windows_rename(monkeypatch, sharing_violations=1)

    assert mate_config.write_mate_config("Ana", only_if_absent=True) is None
    assert [dst for _src, dst in calls] == [str(target)] * 2
    assert target.read_bytes() == b'{"owner": "someone else"}'
    assert [p.name for p in target.parent.iterdir()] == [target.name]


def _no_hard_links(monkeypatch: pytest.MonkeyPatch) -> None:
    """A filesystem with neither a no-replace rename nor hard links."""
    import errno
    import os

    def no_link(*_a: object, **_k: object) -> None:
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(platform_compat, "rename_noreplace", _no_rename)
    monkeypatch.setattr(os, "link", no_link)


@posix_publish_only
def test_without_hard_links_the_publish_is_an_exclusive_create(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_hard_links(monkeypatch)

    path = mate_config.write_mate_config("Ana", only_if_absent=True)

    assert path == mate_config.mate_config_path("Ana")
    assert json.loads(path.read_text(encoding="utf-8")) == mate_config.minimal_mate_spec("Ana")
    assert not path.is_symlink()
    assert path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_without_hard_links_an_entry_that_appears_before_the_publish_is_kept(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = mate_config.mate_config_path("Ana")
    real_stage = mate_config._stage_spec

    def stage_then_race(path: Path, text: str) -> str:
        staged = real_stage(path, text)
        target.write_bytes(b'{"owner": "someone else"}')
        return staged

    monkeypatch.setattr(mate_config, "_stage_spec", stage_then_race)
    _no_hard_links(monkeypatch)

    assert mate_config.write_mate_config("Ana", only_if_absent=True) is None
    assert target.read_bytes() == b'{"owner": "someone else"}'
    assert [p.name for p in target.parent.iterdir()] == [target.name]


@posix_publish_only
def test_without_hard_links_a_link_planted_at_the_name_is_never_followed(
    kiro: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = mate_config.mate_config_path("Ana")
    outside = tmp_path / "outside.json"
    real_stage = mate_config._stage_spec

    def stage_then_link(path: Path, text: str) -> str:
        staged = real_stage(path, text)
        target.symlink_to(outside)
        return staged

    monkeypatch.setattr(mate_config, "_stage_spec", stage_then_link)
    _no_hard_links(monkeypatch)

    assert mate_config.write_mate_config("Ana", only_if_absent=True) is None
    assert target.is_symlink() and not outside.exists()


@posix_publish_only
def test_a_link_error_other_than_no_hard_links_is_not_turned_into_a_create(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import os

    def full_disk(*_a: object, **_k: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(platform_compat, "rename_noreplace", _no_rename)
    monkeypatch.setattr(os, "link", full_disk)

    with pytest.raises(mate_config.MateConfigError):
        mate_config.write_mate_config("Ana", only_if_absent=True)
    assert not os.path.lexists(mate_config.mate_config_path("Ana"))


@posix_publish_only
def test_the_exclusive_create_is_the_shared_pinned_one(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import pinned_fs

    calls: list[tuple[str, int, bool]] = []
    real = pinned_fs.write_new_file_pinned

    def spy(dir_fd: int, name: str, data: bytes, *, mode: int, fsync: bool = False) -> None:
        calls.append((name, mode, fsync))
        real(dir_fd, name, data, mode=mode, fsync=fsync)

    monkeypatch.setattr(pinned_fs, "write_new_file_pinned", spy)
    _no_hard_links(monkeypatch)

    path = mate_config.write_mate_config("Ana", only_if_absent=True)

    assert calls == [(path.name, 0o600, True)]
    assert json.loads(path.read_text(encoding="utf-8")) == mate_config.minimal_mate_spec("Ana")


@posix_publish_only
def test_an_exclusive_create_that_fails_mid_write_leaves_no_file(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import os

    real_write = os.write
    target = mate_config.mate_config_path("Ana")

    def full_disk(fd: int, data: bytes) -> int:
        if os.fstat(fd).st_ino == _inode(target):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_write(fd, data)

    _no_hard_links(monkeypatch)
    monkeypatch.setattr(os, "write", full_disk)

    with pytest.raises(mate_config.MateConfigError):
        mate_config.write_mate_config("Ana", only_if_absent=True)
    assert not os.path.lexists(target)


def _inode(path: Path) -> int:
    import os

    try:
        return os.lstat(path).st_ino
    except OSError:
        return -1


@requires_symlinks
def test_the_owner_record_link_is_never_followed(kiro: Path, tmp_path: Path) -> None:
    # A40: the owner record is read through pinned_fs.read_file_pinned, so a link at
    # its name is never followed. The harness has no privilege-free FILE link, so
    # this half keeps the capability guard.
    assert mate_config._read_owners() == {}
    mate_config.write_mate_config("Ana", only_if_absent=True)
    owners = mate_config._owners_path()
    assert mate_config._read_owners().get("Ana")
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(json.dumps({"Ana": "/somewhere/else"}), encoding="utf-8")
    owners.unlink()
    owners.symlink_to(elsewhere)
    with pytest.raises(mate_config.MateConfigError):
        mate_config._read_owners()


def test_an_oversized_owner_record_is_unreadable(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A record past MAX_OWNERS_BYTES never reads as a record (its JSON is cut off).
    mate_config.write_mate_config("Ana", only_if_absent=True)
    owners = mate_config._owners_path()
    assert mate_config._read_owners().get("Ana")
    monkeypatch.setattr(mate_config, "MAX_OWNERS_BYTES", 8)
    owners.write_text(json.dumps({"Ana": "/a/long/enough/home"}), encoding="utf-8")
    with pytest.raises(mate_config.MateConfigError):
        mate_config._read_owners()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="os.mkfifo is POSIX only")
def test_a_fifo_at_the_owner_record_is_unreadable_without_blocking(kiro: Path) -> None:
    # The import decides from the owner record whether an existing crewmate file with
    # grants is a Bot's own; a FIFO at the record's name must fail the read at once,
    # never wait for a writer and hang an import whose data home is already written.
    mate_config.write_mate_config("Ana", only_if_absent=True)
    owners = mate_config._owners_path()
    owners.unlink()
    os.mkfifo(owners)
    raised: list[BaseException] = []

    def read() -> None:
        try:
            mate_config._read_owners()
        except BaseException as exc:  # noqa: BLE001 - the thread hands it to the test
            raised.append(exc)

    # A daemon thread: a reader stuck in open() would not hold the process at exit.
    reader = threading.Thread(target=read, daemon=True)
    try:
        reader.start()
        reader.join(FALLBACK_TIMEOUT_SECS)
        assert not reader.is_alive(), "the owner-record read blocked on a FIFO"
        assert len(raised) == 1
        assert isinstance(raised[0], mate_config.MateConfigError), raised
    finally:
        # Release a reader still blocked in open(); no reader waiting is ENXIO.
        try:
            fd = os.open(owners, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            pass
        else:
            os.close(fd)


@pytest.mark.parametrize(
    "raw",
    [
        b'{"Ana": "/home/\xff/crew"}',
        # An encoded surrogate: json.loads of bytes would take it, strict UTF-8 does not.
        b'{"Ana": "/home/\xed\xa0\x80/crew"}',
        '{"Ana": "/srv/a/crew"}'.encode("utf-16"),
    ],
)
def test_an_owner_record_that_is_not_utf8_is_unreadable(kiro: Path, raw: bytes) -> None:
    # A44: the record is decoded as strict UTF-8 before it is parsed, as it was
    # before the pinned read: an invalid byte inside a string is an unreadable record.
    mate_config.write_mate_config("Ana", only_if_absent=True)
    mate_config._owners_path().write_bytes(raw)
    with pytest.raises(mate_config.MateConfigError):
        mate_config._read_owners()


def _stored(owners: dict[str, str]) -> bytes:
    """The bytes a writer stores for *owners*: its text, as ``atomic_write`` encodes text."""
    return text_bytes(json.dumps(owners, indent=2, sort_keys=True) + "\n")


def _as_crlf(content: str) -> bytes:
    """``text_bytes`` where text mode writes CRLF for each line feed (Windows)."""
    return content.encode("utf-8").replace(b"\n", b"\r\n")


def test_an_owner_that_would_pass_the_limit_is_refused_and_nothing_changes(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No writer publishes an owner record that its reader refuses: the write that
    # would take the record past MAX_OWNERS_BYTES is refused before any file changes.
    mate_config.write_mate_config("Ana")
    record = mate_config._owners_path()
    owners, before = mate_config._read_owners(), record.read_bytes()
    grown = _stored({**owners, "New": mate_config._this_home()})
    monkeypatch.setattr(mate_config, "MAX_OWNERS_BYTES", len(grown) - 1)
    with pytest.raises(mate_config.MateConfigError):
        mate_config.write_mate_config("New")
    assert not os.path.lexists(mate_config.mate_config_path("New"))
    assert record.read_bytes() == before
    assert mate_config._read_owners() == owners


def test_the_writers_bound_is_the_readers_bound(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A record whose stored bytes are exactly the limit is written and read; one byte
    # more is refused. Sized with text_bytes, so it holds where text mode writes CRLF.
    mate_config.write_mate_config("Ana")
    record = mate_config._owners_path()
    owners, home = mate_config._read_owners(), mate_config._this_home()
    exact = _stored({**owners, "Bea": home})
    monkeypatch.setattr(mate_config, "MAX_OWNERS_BYTES", len(exact))
    mate_config.write_mate_config("Bea")
    assert record.read_bytes() == exact
    assert mate_config._read_owners() == {**owners, "Bea": home}
    over = _stored({**owners, "Bea": home, "Cy": home})
    monkeypatch.setattr(mate_config, "MAX_OWNERS_BYTES", len(over) - 1)
    with pytest.raises(mate_config.MateConfigError):
        mate_config.write_mate_config("Cy")
    assert not os.path.lexists(mate_config.mate_config_path("Cy"))
    assert record.read_bytes() == exact
    assert mate_config._read_owners() == {**owners, "Bea": home}


def test_the_bound_counts_the_stored_bytes_not_the_text(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The reader bounds the stored file. Where text mode writes CRLF the stored record
    # is one byte longer per line than its text, so the writer measures the bytes it
    # stores. The line endings are planted here, so every platform runs the CRLF case.
    monkeypatch.setattr(mate_config, "text_bytes", _as_crlf)
    mate_config.write_mate_config("Ana")
    record = mate_config._owners_path()
    owners, before = mate_config._read_owners(), record.read_bytes()
    home = mate_config._this_home()
    text = json.dumps({**owners, "New": home}, indent=2, sort_keys=True) + "\n"
    stored = _as_crlf(text)
    # Under the limit as text, one byte over it as stored: refused, nothing changes.
    monkeypatch.setattr(mate_config, "MAX_OWNERS_BYTES", len(stored) - 1)
    assert len(text.encode("utf-8")) < len(stored) - 1
    with pytest.raises(mate_config.MateConfigError):
        mate_config.write_mate_config("New")
    assert not os.path.lexists(mate_config.mate_config_path("New"))
    assert record.read_bytes() == before
    assert mate_config._read_owners() == owners
    # Exactly the limit as stored: written, and the file holds the measured bytes.
    monkeypatch.setattr(mate_config, "MAX_OWNERS_BYTES", len(stored))
    mate_config.write_mate_config("New")
    assert record.read_bytes() == stored
    assert mate_config._read_owners() == {**owners, "New": home}


def test_a_write_that_adds_no_owner_is_not_refused_at_the_limit(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only a write that would grow the record past the limit is refused.
    mate_config.write_mate_config("Ana")
    record = mate_config._owners_path()
    before = record.read_bytes()
    kept = mate_config.mate_config_path("Old")
    kept.write_text(json.dumps({"name": "Old"}), encoding="utf-8")
    monkeypatch.setattr(mate_config, "MAX_OWNERS_BYTES", len(before))
    # A rewrite of the file of a Bot already on record adds nothing to the record.
    assert mate_config.write_mate_config("Ana") == mate_config.mate_config_path("Ana")
    # only_if_absent on an existing file returns before the record is touched.
    assert mate_config.write_mate_config("Old", only_if_absent=True) is None
    assert json.loads(kept.read_text(encoding="utf-8")) == {"name": "Old"}
    assert record.read_bytes() == before
    assert mate_config._read_owners() == {"Ana": mate_config._this_home()}


def test_recording_an_unowned_file_past_the_limit_answers_false_and_leaves_the_record(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A file that predates the record stays unowned this pass, as after a failed write.
    mate_config.write_mate_config("Ana")
    record = mate_config._owners_path()
    owners, before = mate_config._read_owners(), record.read_bytes()
    mate_config.mate_config_path("Old").write_text(json.dumps({"name": "Old"}), encoding="utf-8")
    grown = _stored({**owners, "Old": mate_config._this_home()})
    monkeypatch.setattr(mate_config, "MAX_OWNERS_BYTES", len(grown) - 1)
    assert mate_config._record_unowned_file("Old") is False
    assert record.read_bytes() == before
    assert mate_config._read_owners() == owners


def test_a_restore_that_would_pass_the_limit_leaves_the_file_and_the_record(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # restore_mate_config builds the record's bytes before it puts any part back, so
    # a put-back that would pass the limit changes neither the file nor the record.
    mate_config.write_mate_config("Ana")
    record = mate_config._owners_path()
    owners, before = mate_config._read_owners(), record.read_bytes()
    home = mate_config._this_home()
    path = mate_config.mate_config_path("Cleo")
    path.write_text(json.dumps({"name": "Cleo", "prompt": "later"}), encoding="utf-8")
    later = path.read_bytes()
    prior = {"bytes": b'{"name": "Cleo"}', "owner": home, "published": False}
    # No config binds the name: the roster check is not what is under test.
    monkeypatch.setattr(mate_config, "_is_bound", lambda _mate_id: False)
    grown = _stored({**owners, "Cleo": home})
    monkeypatch.setattr(mate_config, "MAX_OWNERS_BYTES", len(grown) - 1)
    mate_config.restore_mate_config("Cleo", prior)
    assert mate_config._read_owners() == owners
    assert record.read_bytes() == before
    assert path.read_bytes() == later
