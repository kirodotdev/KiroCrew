"""``mate_config.write_mate_config(only_if_absent=True)``: the no-replace publish.

The staged file is published by ``owner_only_files.publish_staged_once``, the tree's one
stage-then-link publish: an entry already at the path is never replaced, and on a
filesystem it has no publish for the write is refused and leaves nothing.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
from portability_bot_helpers import NO_PUBLISH, without_a_publish
from test_portability_bot_stores import hold_files

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from conftest import requires_symlinks
from kiro_crew import mate_config, owner_only_files
from kiro_crew.atomic_write import text_bytes
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture
def kiro(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "kiro"
    (home / "agents").mkdir(parents=True)
    monkeypatch.setenv("KIRO_HOME", str(home))
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: home)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: home / "agents")
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return home


def _publishes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, Path]]:
    """The staged and final path of each publish through the shared function."""
    calls: list[tuple[Path, Path]] = []
    real = owner_only_files.publish_staged_once

    def spy(staged: str, dest: Path) -> bool:
        calls.append((Path(staged), Path(dest)))
        return real(staged, dest)

    monkeypatch.setattr(mate_config, "publish_staged_once", spy)
    return calls


def test_an_absent_file_is_published_by_the_shared_stage_then_link(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _publishes(monkeypatch)

    path = mate_config.write_mate_config("Ana", only_if_absent=True)

    assert path == mate_config.mate_config_path("Ana")
    [(staged, dest)] = calls
    assert dest == path and staged.parent == path.parent and staged != path
    assert json.loads(path.read_text(encoding="utf-8")) == mate_config.minimal_mate_spec("Ana")
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in path.parent.iterdir()] == [path.name]


@pytest.mark.parametrize("kind", ["file", pytest.param("link", marks=requires_symlinks)])
def test_an_entry_that_appears_before_the_publish_is_kept(
    kiro: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    target = mate_config.mate_config_path("Ana")
    outside = tmp_path / "outside.json"
    real_stage = mate_config._stage_spec

    def stage_then_race(path: Path, text: str) -> str:
        staged = real_stage(path, text)
        if kind == "link":
            target.symlink_to(outside)
        else:
            target.write_bytes(b'{"owner": "someone else"}')
        return staged

    monkeypatch.setattr(mate_config, "_stage_spec", stage_then_race)

    assert mate_config.write_mate_config("Ana", only_if_absent=True) is None
    if kind == "link":
        assert target.is_symlink() and not outside.exists()
    else:
        assert target.read_bytes() == b'{"owner": "someone else"}'
    assert [p.name for p in target.parent.iterdir()] == [target.name]


def test_the_staged_name_goes_although_another_program_holds_it_for_a_moment(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows refuses to remove a name of a file that a scanner has open, and a crewmate
    # file with a second name is one the spec reader refuses.
    tried = hold_files(monkeypatch, times=2, only=lambda path: path.suffix == ".tmp")

    path = mate_config.write_mate_config("Ana", only_if_absent=True)

    assert path is not None and [p.name for p in path.parent.iterdir()] == [path.name]
    assert path.stat().st_nlink == 1
    assert set(tried.values()) == {3}


@pytest.mark.parametrize("case", NO_PUBLISH)
def test_a_filesystem_without_that_publish_refuses_and_leaves_nothing(
    kiro: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    target = mate_config.mate_config_path("Ana")
    without_a_publish(monkeypatch, case)

    with pytest.raises(mate_config.MateConfigError):
        mate_config.write_mate_config("Ana", only_if_absent=True)

    assert list(target.parent.iterdir()) == []
    assert not mate_config.crewmate_file_on_record("Ana")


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
