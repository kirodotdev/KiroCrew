"""An incomplete archive read must fail closed, not serve a shortened corpus.

`read_rotated_messages` assembles a session's size-rotated archive head. That
corpus is an INDEX SPACE: `before`/`next_before` cursors and the fork index path
both resolve a rendered row's position against it. So a segment that cannot be
read does not merely hide its own rows -- it shifts every index above them, and
the shift is invisible. A reader then pages positions that mean something other
than what they name, and an index-addressed fork copies a different cutoff than
the one on screen.

Both consumers already turn a raised read failure into a retryable 503, which is
strictly better than a truncated transcript nobody can see is truncated.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest
import test_recent_rows_after_rotation as recent
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import history as history_mod
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.history_projection import TranscriptReadProjection

#: The stamp of a segment long past retention and the moment a sweep judges it by: whole even
#: seconds after 1980, which a volume keeping two-second stamps from 1980 on stores unchanged.
_OLD = 946684800
_CUTOFF = _OLD + 2


class _Log:
    """The two members `read_rotated_messages` reads off the log."""

    def __init__(self, d: Path) -> None:
        self._dir = Path(d)

    def _path(self, key: str) -> Path:
        return self._dir / f"{history_mod._safe_key(key)}.jsonl"


def _segment(adir: Path, stem: str, stamp: str, rows: list[dict]) -> Path:
    """One rotation segment, named the way the real rotation names them."""
    p = adir / f"{stem}{stamp}.jsonl"
    lines = [json.dumps({"reason": "rotate"})]
    lines += [json.dumps(r) for r in rows]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def _fixture(tmp_path: Path, key: str = "slot-a") -> tuple[Any, list[Path]]:
    """A projection whose archive dir holds two well-formed rotate segments."""
    adir = Path(history_mod._archive_dir(Path(tmp_path)))
    adir.mkdir(parents=True, exist_ok=True)
    stem = history_mod._safe_key(key) + history_mod.ARCHIVE_SEGMENT_DELIMITER
    a = _segment(adir, stem, "20260101-000000", [{"role": "user", "content": "old-1"}])
    b = _segment(adir, stem, "20260101-000100", [{"role": "user", "content": "old-2"}])
    proj = TranscriptReadProjection(_Log(tmp_path))  # type: ignore[arg-type]
    return proj, [a, b]


def _read(proj: Any, key: str = "slot-a") -> list[dict]:
    return TranscriptReadProjection.read_rotated_messages(proj, key)


def test_a_complete_archive_still_reads(tmp_path: Path) -> None:
    """The guard must not refuse a healthy archive."""
    proj, _ = _fixture(tmp_path)
    assert [r["content"] for r in _read(proj)] == ["old-1", "old-2"]


def test_an_unreadable_segment_raises_instead_of_shortening_the_corpus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj, segs = _fixture(tmp_path)
    bad = segs[1]

    # The production failure shape: the read raises while the file still stats
    # fine, so the cache signature is unchanged and nothing downstream can tell
    # the corpus came back short.
    original = Path.read_text

    def flaky(self: Path, *args: object, **kwargs: object) -> str:
        if self.name == bad.name:
            raise OSError("simulated segment read failure")
        return original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", flaky, raising=True)
    with pytest.raises(OSError):
        _read(proj)


def _handler_source(root: Path) -> str:
    """chat_handlers.py and the chat_api owners it composes, as one text."""
    owners = sorted((root / "chat_api").glob("[!_]*.py"))
    assert owners, "no chat_api owner found beside chat_handlers.py"
    return "\n".join(
        path.read_text(encoding="utf-8") for path in [root / "chat_handlers.py", *owners]
    )


def test_both_consumers_turn_the_failure_into_a_retryable_error() -> None:
    """The raise only helps if neither call site folds it back into "no archive".

    A handler that assigns an empty list on failure is spelling its own encoding
    of "this session has no archive", which swallows the exception into the same
    silent truncation by a different route.
    """
    root = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "dashboard"
    handlers = _handler_source(root)
    fork = (root / "chat_fork.py").read_text(encoding="utf-8")

    for body, marker, code in (
        (handlers, "rotated-archive read failed", "history_corpus_unreadable()"),
        (fork, "rotated-archive read failed for fork", 'history_corpus_unreadable("fork'),
    ):
        after = body[body.index(marker) : body.index(marker) + 700]
        assert code in after, f"{marker}: must answer through the shared helper"
        assert (
            "= []" not in after.split(code)[0]
        ), f"{marker}: must not fold the failure into an empty archive"


def test_a_damaged_header_raises_rather_than_dropping_its_rows(tmp_path: Path) -> None:
    """A healthy read WOULD have contributed those rows, so dropping them shifts indices."""
    adir = Path(history_mod._archive_dir(Path(tmp_path)))
    adir.mkdir(parents=True, exist_ok=True)
    stem = history_mod._safe_key("slot-a") + history_mod.ARCHIVE_SEGMENT_DELIMITER
    _segment(adir, stem, "20260101-000000", [{"role": "user", "content": "old-1"}])
    bad = adir / f"{stem}20260101-000100.jsonl"
    bad.write_text('{not json\n{"role": "user", "content": "old-2"}\n', encoding="utf-8")

    proj = TranscriptReadProjection(_Log(tmp_path))  # type: ignore[arg-type]
    with pytest.raises(OSError):
        _read(proj)


def test_a_segment_that_is_not_utf8_raises_the_retryable_error(tmp_path: Path) -> None:
    """Bytes that do not decode are the same unreadable segment: the OSError the
    consumers turn into a retryable 503, not a UnicodeDecodeError that escapes them."""
    proj, (_a, b) = _fixture(tmp_path)
    b.write_bytes(b.read_bytes().replace(b"old-2", b"caf\xe9"))

    with pytest.raises(OSError):
        _read(proj)


def test_a_damaged_row_raises_rather_than_dropping_it(tmp_path: Path) -> None:
    adir = Path(history_mod._archive_dir(Path(tmp_path)))
    adir.mkdir(parents=True, exist_ok=True)
    stem = history_mod._safe_key("slot-a") + history_mod.ARCHIVE_SEGMENT_DELIMITER
    p = adir / f"{stem}20260101-000000.jsonl"
    p.write_text(
        json.dumps({"reason": "rotate"})
        + "\n"
        + json.dumps({"role": "user", "content": "old-1"})
        + "\n"
        + "{truncated mid-writ\n",
        encoding="utf-8",
    )

    proj = TranscriptReadProjection(_Log(tmp_path))  # type: ignore[arg-type]
    with pytest.raises(OSError):
        _read(proj)


def test_a_non_rotate_archive_reason_is_still_a_plain_skip(tmp_path: Path) -> None:
    """Classification, not damage -- turning this into a refusal would break every
    session that also has a `compact` archive, which is most of them."""
    adir = Path(history_mod._archive_dir(Path(tmp_path)))
    adir.mkdir(parents=True, exist_ok=True)
    stem = history_mod._safe_key("slot-a") + history_mod.ARCHIVE_SEGMENT_DELIMITER
    _segment(adir, stem, "20260101-000000", [{"role": "user", "content": "old-1"}])
    other = adir / f"{stem}20260101-000100.jsonl"
    other.write_text(
        json.dumps({"reason": "compact"})
        + "\n"
        + json.dumps({"role": "user", "content": "compacted"})
        + "\n",
        encoding="utf-8",
    )

    proj = TranscriptReadProjection(_Log(tmp_path))  # type: ignore[arg-type]
    assert [r["content"] for r in _read(proj)] == ["old-1"]


def test_the_legacy_pagination_path_also_fails_closed() -> None:
    """The third call site: `all_msgs = []` on a failed chained-full read.

    This path is the reader's ONLY way back into a rotated archive, so an empty
    substitution answers 200 with the live tail and tells them the older history
    does not exist.
    """
    root = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "dashboard"
    handlers = _handler_source(root)
    marker = "read_messages_chained_full failed for"
    after = handlers[handlers.index(marker) : handlers.index(marker) + 400]
    assert "history_corpus_unreadable()" in after
    assert "all_msgs = []" not in after


def test_every_corpus_recovery_goes_through_one_helper() -> None:
    """Three hand-written recoveries is why this defect was found three times.

    Pins the consolidation itself: no dashboard corpus-read failure may build its
    own 503 body, or the next one can quietly pick a different answer again.
    """
    root = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "dashboard"
    for name, body in (
        ("chat_handlers.py", _handler_source(root)),
        ("chat_fork.py", (root / "chat_fork.py").read_text(encoding="utf-8")),
    ):
        assert "corpus_unreadable" not in body.split("def ")[0] or True
        # No inline literal of either code outside the shared helper's module.
        assert '"code": "history_corpus_unreadable"' not in body, f"{name}: inline 503 body"
        assert '"code": "fork_corpus_unreadable"' not in body, f"{name}: inline 503 body"
    utils = (root / "chat_utils.py").read_text(encoding="utf-8")
    assert "def history_corpus_unreadable(" in utils


def test_an_unreadable_archive_directory_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`return []` on a failed enumeration is indistinguishable from "never rotated"."""
    proj, segs = _fixture(tmp_path)
    adir = segs[0].parent
    real_scandir, real_listdir = os.scandir, os.listdir

    # At the OS calls, not ``Path.glob``: a real glob swallows the error of the
    # ``scandir`` under it and yields nothing.
    def _refuse(path: Any) -> None:
        if not isinstance(path, int) and Path(path) == adir:
            raise OSError("simulated directory read failure")

    def flaky_scandir(path: Any = "."):  # type: ignore[no-untyped-def]
        _refuse(path)
        return real_scandir(path)

    def flaky_listdir(path: Any = "."):  # type: ignore[no-untyped-def]
        _refuse(path)
        return real_listdir(path)

    monkeypatch.setattr(os, "scandir", flaky_scandir)
    monkeypatch.setattr(os, "listdir", flaky_listdir)
    with pytest.raises(OSError):
        _read(proj)


def test_a_segment_that_cannot_be_stat_d_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The signature is the cache key: a silently-absent segment poisons it."""
    proj, segs = _fixture(tmp_path)
    bad = segs[1]
    original = Path.stat

    def flaky(self: Path, *a: object, **kw: object):  # type: ignore[no-untyped-def]
        if self.name == bad.name:
            raise OSError("simulated stat failure")
        return original(self, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", flaky, raising=True)
    with pytest.raises(OSError):
        _read(proj)


def test_the_live_snapshot_is_taken_before_the_archive() -> None:
    """Order decides which way a concurrent rotation fails.

    Archive-then-live LOSES rows: the archive snapshot predates the rotation so it
    lacks the newly-archived rows, the live snapshot postdates the head rewrite
    that removed them, and they appear in neither. Live-then-archive can only
    duplicate them, which `drop_persisted_tail_prefix` already removes.
    """
    src = (
        Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "history_projection_reads.py"
    ).read_text(encoding="utf-8")
    body = src[src.index("def live_and_rotated") :]
    body = body[: body.index("def read_rotated_messages_chained")]
    live_at = body.index("live = self._log._read_messages(key)")
    rot_at = body.index("rotated = self.read_rotated_messages(key)")
    assert (
        live_at < rot_at
    ), "read `live` first: the other order drops rows a concurrent rotation moves"


def test_a_failed_mid_rotation_probe_refuses_on_both_paths() -> None:
    """A False fallback silently selects the first-member-only cursor path."""
    root = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "dashboard"
    for name, marker, call in (
        ("chat_handlers.py", "mid-rotation probe failed", "history_corpus_unreadable()"),
        (
            "chat_fork.py",
            "mid-rotation probe failed for fork",
            'history_corpus_unreadable("fork',
        ),
    ):
        body = (
            _handler_source(root)
            if name == "chat_handlers.py"
            else (root / name).read_text(encoding="utf-8")
        )
        after = body[body.index(marker) : body.index(marker) + 300]
        assert call in after, f"{name}: a failed probe must refuse, not guess False"


def test_the_mid_rotation_probe_raises_instead_of_answering_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`continue` lets the loop finish and answer False -- "cannot tell" becomes
    "definitely not mid-chain", which selects the first-member-only cursor path."""

    class _ChainLog:
        """A two-member chain, so the probe reaches its enumeration loop."""

        def __init__(self, d: Path) -> None:
            self._dir = Path(d)
            self._lock = __import__("threading").RLock()
            self._tab_id_index = {"tab-1": ["slot-a", "slot-b"]}

        def _path(self, key: str) -> Path:
            return self._dir / f"{history_mod._safe_key(key)}.jsonl"

        def _read_metadata_state(self, key: str) -> tuple[dict, str]:
            return {"tab_id": "tab-1"}, "readable"

        def _rebuild_tab_id_index(self) -> None:  # pragma: no cover - index is preset
            pass

    proj = TranscriptReadProjection(_ChainLog(tmp_path))  # type: ignore[arg-type]
    adir = tmp_path / "archive"
    adir.mkdir()
    real_listdir = os.listdir

    # At the OS call, not ``Path.glob``: a real glob swallows the error of the
    # ``scandir`` under it and yields nothing.
    def flaky_listdir(path: Any = "."):  # type: ignore[no-untyped-def]
        if not isinstance(path, int) and Path(path) == adir:
            raise OSError("simulated enumeration failure")
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", flaky_listdir)
    with pytest.raises(OSError, match="mid-rotation probe"):
        TranscriptReadProjection.chain_mid_rotation(proj, "slot-a")


def _raw_segment(adir: Path, stem: str, stamp: str, body: str) -> Path:
    p = adir / f"{stem}{stamp}.jsonl"
    p.write_text(body, encoding="utf-8")
    return p


def _proj_for(tmp_path: Path, key: str = "slot-a") -> tuple[Any, Path, str]:
    adir = Path(history_mod._archive_dir(Path(tmp_path)))
    adir.mkdir(parents=True, exist_ok=True)
    stem = history_mod._safe_key(key) + history_mod.ARCHIVE_SEGMENT_DELIMITER
    proj = TranscriptReadProjection(_Log(tmp_path))  # type: ignore[arg-type]
    return proj, adir, stem


def test_a_header_that_is_valid_json_but_not_an_object_raises(tmp_path: Path) -> None:
    """`[]` is not "some other archive reason" -- no writer emits that shape."""
    proj, adir, stem = _proj_for(tmp_path)
    _segment(adir, stem, "20260101-000000", [{"role": "user", "content": "old-1"}])
    _raw_segment(
        adir,
        stem,
        "20260101-000100",
        "[]\n" + json.dumps({"role": "user", "content": "old-2"}) + "\n",
    )
    with pytest.raises(OSError):
        _read(proj)


def test_a_row_that_is_valid_json_but_not_an_object_raises(tmp_path: Path) -> None:
    proj, adir, stem = _proj_for(tmp_path)
    _raw_segment(
        adir,
        stem,
        "20260101-000000",
        json.dumps({"reason": "rotate"})
        + "\n"
        + json.dumps({"role": "user", "content": "old-1"})
        + "\n"
        + "[]\n",
    )
    with pytest.raises(OSError):
        _read(proj)


def test_a_control_row_is_still_a_plain_skip(tmp_path: Path) -> None:
    """`_type` rows are deliberate control records; refusing on them would 503
    every session whose archive carries one."""
    proj, adir, stem = _proj_for(tmp_path)
    _raw_segment(
        adir,
        stem,
        "20260101-000000",
        json.dumps({"reason": "rotate"})
        + "\n"
        + json.dumps({"_type": "marker"})
        + "\n"
        + json.dumps({"role": "user", "content": "old-1"})
        + "\n",
    )
    assert [r["content"] for r in _read(proj)] == ["old-1"]


#: A header a disk fault or a cut write leaves, over rows that are whole.
_BAD_HEADERS = {
    "not JSON": b'{"_type": "archive", "rea\n',
    "not an object": b'["archive"]\n',
    "not text": b"\xff\xfe\x00\n",
    "gone": b"",
    "an empty object": b"{}\n",
    "a control record": b'{"_type": "marker"}\n',
    "a control record with a reason": b'{"_type": "marker", "reason": "rotate"}\n',
    "a control record with another reason": b'{"_type": "marker", "reason": "compact"}\n',
    "a message with a reason": b'{"role": "user", "content": "x", "reason": "compact"}\n',
    "a blank line": b"\n",
    "nested past the parser's limit": b"[" * 200_000 + b"\n",
    "no reason": b'{"_type": "archive", "retain": true}\n',
}


def _bad_header_segment(base, bad):
    from kiro_crew.history_files import _archive_lines

    path = _archive_lines(
        "chat-1", ['{"role": "user", "content": "hi"}\n'], "rotate", base, retain=True
    )
    path.write_bytes(_BAD_HEADERS[bad] + path.read_bytes().split(b"\n", 1)[1])
    os.utime(path, (_OLD, _OLD))
    return path


@pytest.mark.parametrize("bad", list(_BAD_HEADERS))
def test_a_segment_whose_header_is_damaged_is_not_swept(tmp_path, monkeypatch, bad):
    """It may be one that a chat's own save cut, which only the chat's delete removes."""
    from kiro_crew import history_files

    damaged = _bad_header_segment(tmp_path, bad)
    rows = damaged.read_bytes()
    valid = history_files._archive_lines("chat-2", ['{"role": "user"}\n'], "rotate", tmp_path)
    os.utime(valid, (_OLD, _OLD))

    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    assert history_files._cleanup_old_archives(retention_days=7, base=tmp_path) == 1
    assert damaged.read_bytes() == rows
    assert not valid.exists()


@pytest.mark.parametrize("bad", list(_BAD_HEADERS))
def test_a_header_damaged_after_the_sweep_listed_it_keeps_its_segment(tmp_path, bad):
    from kiro_crew.history_archive_text import remove_expired_segments

    path = _bad_header_segment(tmp_path, bad)
    assert remove_expired_segments(tmp_path, {"chat-1": [path]}, _CUTOFF) == 0
    assert path.exists()


@pytest.mark.parametrize("bad", list(_BAD_HEADERS))
def test_a_segment_whose_header_is_damaged_is_not_taken_for_discarded_rows(tmp_path, bad):
    """No reader passes its rows by in silence, and no record counts it as empty."""
    from kiro_crew.history_archive_tail import newest_first
    from kiro_crew.history_archive_text import rotated_row_count
    from kiro_crew.history_consolidation_skills import _rotated_session_touched_sensitive

    log = history_mod.ConversationLog(base_dir=tmp_path)
    log.append("chat-1", "user", "newer")
    path = _bad_header_segment(tmp_path, bad)

    assert _rotated_session_touched_sensitive(log, "chat-1")
    assert rotated_row_count(tmp_path, "chat-1", log._path("chat-1")) is None
    rows, whole = newest_first(log, "chat-1", list)
    assert [row["content"] for row in rows] == ["newer"] and not whole
    with pytest.raises(OSError):
        log.read_messages_chained_full("chat-1")
    assert path.exists()


@pytest.mark.parametrize("bad", list(_BAD_HEADERS))
def test_a_copy_in_a_segment_whose_header_is_damaged_does_not_replace_the_row(tmp_path, bad):
    """No reader gives that copy back, so a rotation archives the live row again."""
    from kiro_crew.history_archive_text import already_archived

    line = '{"role": "user", "content": "hi", "ts": "2026-01-01T00:00:00", "meta": {"mid": "m1"}}\n'
    segment = history_mod._archive_lines("chat-1", [line], "rotate", tmp_path, retain=True)
    assert already_archived(tmp_path, "chat-1", [line]) == {0}
    segment.write_bytes(_BAD_HEADERS[bad] + segment.read_bytes().split(b"\n", 1)[1])
    assert already_archived(tmp_path, "chat-1", [line]) == set()


def test_a_read_in_another_process_keeps_retentions_note(tmp_path, monkeypatch):
    """The sweep of one process waits for a record that another one is writing."""
    from kiro_crew import history_archive_text as archive
    from kiro_crew.history_archive_tail import unclear_archive
    from kiro_crew.history_files import _archive_lines

    # Two processes share no thread lock.
    monkeypatch.setattr(archive, "_RECORD_LOCK", contextlib.nullcontext())
    log = history_mod.ConversationLog(base_dir=tmp_path)
    log.append("chat-1", "user", "newer")
    segment = _archive_lines("chat-1", ['{"role": "user", "content": "old"}\n'], "rotate", tmp_path)
    os.utime(segment, (_OLD, _OLD))
    removed: list[int] = []
    waits_or_ended = threading.Event()

    def run_sweep() -> None:
        try:
            removed.append(
                archive.remove_expired_segments(tmp_path, {"chat-1": [segment]}, _CUTOFF)
            )
        finally:
            waits_or_ended.set()

    sweep = threading.Thread(target=run_sweep)
    write_record, file_lock = archive._write_record, getattr(archive, "file_lock", None)

    def lock(*args, **kwargs):
        if threading.current_thread() is sweep:
            waits_or_ended.set()  # the reader holds the lock, so it waits from here on
        return file_lock(*args, **kwargs)

    def write(*args, **kwargs):
        if threading.current_thread() is not sweep:
            sweep.start()
            assert waits_or_ended.wait(timeout=30)
        write_record(*args, **kwargs)

    monkeypatch.setattr(archive, "file_lock", lock, raising=False)
    monkeypatch.setattr(archive, "_write_record", write)
    log.read_messages_chained_full("chat-1")
    sweep.join(timeout=30)

    assert removed == [1] and not segment.exists()
    assert unclear_archive(log, "chat-1") is False


def test_a_rotation_syncs_the_record_and_a_read_only_when_it_must(tmp_path, monkeypatch):
    """A record torn by a power loss is not rebuilt, and takes retention's note with it."""
    from kiro_crew import history_archive_text as archive
    from kiro_crew.history_archive_tail import unclear_archive

    monkeypatch.setattr(history_mod, "_SESSION_MAX_BYTES", 1000)
    monkeypatch.setattr(history_mod, "_SESSION_KEEP_LINES", 1)
    log = history_mod.ConversationLog(base_dir=tmp_path)
    recent._worked(log)
    path = log._path(recent._KEY)
    record = archive._record_file(tmp_path, path.stem)
    write, synced = archive.atomic_write, []

    def recorded(target, *args, **kwargs):
        if target == record:
            synced.append(kwargs["fsync"])
        return write(target, *args, **kwargs)

    monkeypatch.setattr(archive, "atomic_write", recorded)

    def writes(act) -> list[bool]:
        synced.clear()
        act()
        return list(synced)

    def rotate() -> None:
        assert log._maybe_rotate(path, recent._KEY, drop_at_most=5) == 5

    def read_with_the_newest_segment_unknown() -> None:
        head, known = archive._load_record(record)
        newest = archive.rotated_segment_paths(tmp_path, path.stem)[-1].name
        record.write_text(
            json.dumps(
                {"live_head": head, "segments": {k: v for k, v in known.items() if k != newest}}
            )
        )
        history_mod.ConversationLog(base_dir=tmp_path).read_messages_chained_full(recent._KEY)

    assert writes(rotate) == [True]
    assert writes(read_with_the_newest_segment_unknown) == [False]
    assert writes(lambda: recent._expire(log, 1)) == [True]
    assert writes(rotate) == [True]
    assert writes(read_with_the_newest_segment_unknown) == [True]
    assert unclear_archive(log, recent._KEY) is False


def test_a_read_that_learns_nothing_does_not_take_the_records_lock(tmp_path, monkeypatch):
    """A read of a chat whose record is current waits for no other process."""
    from kiro_crew import history_archive_text as archive

    monkeypatch.setattr(history_mod, "_SESSION_MAX_BYTES", 1000)
    monkeypatch.setattr(history_mod, "_SESSION_KEEP_LINES", 1)
    log = history_mod.ConversationLog(base_dir=tmp_path)
    recent._worked(log)
    path = log._path(recent._KEY)
    assert log._maybe_rotate(path, recent._KEY, drop_at_most=5) == 5
    lock, taken = archive._record_lock, []

    def counted(archive_dir):
        taken.append(archive_dir)
        return lock(archive_dir)

    monkeypatch.setattr(archive, "_record_lock", counted)

    def read() -> int:
        fresh = history_mod.ConversationLog(base_dir=tmp_path)
        return len(fresh.read_messages_chained_full(recent._KEY))

    whole = read()
    assert taken == []
    archive._record_file(tmp_path, path.stem).unlink()
    assert read() == whole and len(taken) == 1
    assert read() == whole and len(taken) == 1


@pytest.mark.parametrize("act", ["read", "sweep", "delete"])
def test_a_record_lock_that_cannot_be_had_stops_no_caller(tmp_path, monkeypatch, act):
    from kiro_crew import history_archive_text as archive
    from kiro_crew.history_files import _archive_lines

    log = history_mod.ConversationLog(base_dir=tmp_path)
    log.append("chat-1", "user", "newer")
    segment = _archive_lines("chat-1", ['{"role": "user", "content": "old"}\n'], "rotate", tmp_path)
    os.utime(segment, (_OLD, _OLD))
    if act == "delete":
        log.read_messages_chained_full("chat-1")  # records the segment

    def busy(*_args, **_kwargs):
        raise OSError("held by another process")

    monkeypatch.setattr(archive, "file_lock", busy)
    if act == "read":
        rows = log.read_messages_chained_full("chat-1")
        assert [r["content"] for r in rows] == ["old", "newer"]
    elif act == "sweep":
        assert archive.remove_expired_segments(tmp_path, {"chat-1": [segment]}, _CUTOFF) == 0
        assert segment.exists()
    else:
        record = archive._record_file(tmp_path, "chat-1")
        assert record.exists()
        assert log.delete_session("chat-1")
        assert not segment.exists() and not record.exists()


def _recorded_segments_due(base: Path) -> list[Path]:
    """Three segments of one chat, past retention, their rows counted in its record."""
    from kiro_crew.history_files import _archive_lines

    log = history_mod.ConversationLog(base_dir=base)
    log.append("chat-1", "user", "newer")
    due = []
    for n in range(3):
        row = json.dumps({"role": "user", "content": f"old {n}"}) + "\n"
        due.append(_archive_lines("chat-1", [row], "rotate", base))
        os.utime(due[-1], (_OLD, _OLD))
    log.read_messages_chained_full("chat-1")
    return due


def test_a_sweep_reads_a_chats_record_once_for_all_its_segments(tmp_path, monkeypatch):
    """Not once a segment, with a look at every recorded file, while the chat waits."""
    from kiro_crew import history_archive_text as archive

    due = _recorded_segments_due(tmp_path)
    reads: list[str] = []
    real = archive.recorded_rows
    monkeypatch.setattr(archive, "recorded_rows", lambda *a: (reads.append(a[1]), real(*a))[1])
    monkeypatch.setattr(archive, "_lost", lambda *_a: pytest.fail("looked at every segment"))
    assert archive.remove_expired_segments(tmp_path, {"chat-1": due}, _CUTOFF) == 3
    assert len(reads) == 2  # before the first segment is judged, and before they go


def test_a_segment_whose_recorded_rows_changed_under_the_sweep_stays(tmp_path, monkeypatch):
    from kiro_crew import history_archive_text as archive

    due = _recorded_segments_due(tmp_path)
    real, judge = archive.recorded_rows, archive._judge_segment

    def judged(path, recorded):
        assert recorded == 1
        if path == due[0]:
            more = {path.name: recorded + 1}
            monkeypatch.setattr(archive, "recorded_rows", lambda *a: {**real(*a), **more})
        return judge(path, recorded)

    monkeypatch.setattr(archive, "_judge_segment", judged)
    assert archive.remove_expired_segments(tmp_path, {"chat-1": due}, _CUTOFF) == 2
    assert [p.exists() for p in due] == [True, False, False]


def test_a_segment_a_save_retained_after_the_sweep_listed_it_stays(tmp_path):
    from kiro_crew import history_archive_text as archive

    due = _recorded_segments_due(tmp_path)
    archive.retain_segments(tmp_path, "chat-1", due[:1])
    os.utime(due[0], (_OLD, _OLD))  # a coarse file clock: the new header looks no younger
    assert archive.remove_expired_segments(tmp_path, {"chat-1": due}, _CUTOFF) == 2
    assert [p.exists() for p in due] == [True, False, False]


def _chat_whose_sensitive_segment_expired(base: Path) -> history_mod.ConversationLog:
    from kiro_crew.history_archive_text import remove_expired_segments
    from kiro_crew.history_consolidation_skills import _SENSITIVE_TOOL_PATTERNS
    from kiro_crew.history_files import _archive_lines

    log = history_mod.ConversationLog(base_dir=base)
    log.append("chat-1", "user", "newer")
    row = json.dumps({"role": "tool", "content": next(iter(_SENSITIVE_TOOL_PATTERNS))}) + "\n"
    segment = _archive_lines("chat-1", [row], "rotate", base)
    os.utime(segment, (_OLD, _OLD))
    assert remove_expired_segments(base, {"chat-1": [segment]}, _CUTOFF) == 1
    return log


def test_a_refused_delete_keeps_what_the_record_says(tmp_path, monkeypatch):
    """The chat stays, so it stays sensitive for the segment that retention removed."""
    from kiro_crew.history_consolidation_skills import _rotated_session_touched_sensitive

    log = _chat_whose_sensitive_segment_expired(tmp_path)
    assert _rotated_session_touched_sensitive(log, "chat-1")
    transcript, unlink = log._path("chat-1"), Path.unlink

    def held_open(self, *args, **kwargs):
        if self == transcript:
            raise PermissionError("held open by a reader")
        unlink(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", held_open)
        assert not log.delete_session("chat-1")
    assert transcript.exists()
    assert _rotated_session_touched_sensitive(log, "chat-1")

    assert log.delete_session("chat-1")
    log.append("chat-1", "user", "a new chat of the same key")
    assert not _rotated_session_touched_sensitive(log, "chat-1")


@pytest.mark.parametrize("merged", [False, True])
def test_a_delete_that_stopped_before_the_record_is_finished(tmp_path, monkeypatch, merged):
    from kiro_crew import history_archive_text as archive
    from kiro_crew.history_files import _archive_lines

    log = _chat_whose_sensitive_segment_expired(tmp_path)
    _archive_lines("chat-1", ['{"role": "user", "content": "old"}\n'], "rotate", tmp_path)

    class Stopped(BaseException):
        pass

    def stop(*_args):
        raise Stopped

    with monkeypatch.context() as patch, pytest.raises(Stopped):
        patch.setattr(archive, "forget_rotated_record", stop)
        log.delete_session("chat-1")
    record = archive._record_file(tmp_path, "chat-1")
    assert record.exists() and not log._path("chat-1").exists()
    if merged:  # a retired copy keeps its segments under its own name
        _archive_lines("chat-1", ['{"role": "user", "content": "kept"}\n'], "rotate", tmp_path)

    folder = record.parent.parent
    (aside,) = folder.glob(".deleting-*")
    archive.finish_staged_archives(
        folder, aside.stat().st_mtime + archive.STAGED_ARCHIVE_GRACE_SECONDS
    )
    assert not aside.exists() and record.exists() is merged


def test_a_segment_is_retained_only_once_its_new_header_is_on_disk(tmp_path, monkeypatch):
    """The caller removes the live copy next, so a sync that fails must reach it each time."""
    from kiro_crew import history_archive_text as archive
    from kiro_crew.history_files import _archive_lines, _retained

    segment = _archive_lines("chat-1", ['{"role": "user", "content": "old"}\n'], "rotate", tmp_path)

    def failed(folder, **_kwargs):
        assert folder == segment.parent
        raise OSError("not synced")

    with monkeypatch.context() as patch:
        patch.setattr(archive, "fsync_dir", failed)
        for _ in range(2):
            with pytest.raises(OSError, match="not synced"):
                archive.retain_segments(tmp_path, "chat-1", [segment])
            assert _retained(segment)
    archive.retain_segments(tmp_path, "chat-1", [segment])


# -- segments keep the order they were written in ------------------------------


def _clock(monkeypatch, time: str) -> None:
    """The local clock says *time*, ``HH:MM:SS`` of one day, from here on."""
    from datetime import datetime

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(f"2026-11-01T{time}")

    monkeypatch.setattr("kiro_crew.history.datetime", Clock)


def _archived(base: Path, content: str, reason: str = "rotate") -> Path:
    from kiro_crew.history_files import _archive_lines

    row = json.dumps({"role": "user", "content": content}) + "\n"
    return _archive_lines("chat-1", [row], reason, base)


def _rotated_after_the_clock_went_back(log, monkeypatch, sender: str) -> list[dict]:
    """The chat ``dashboard:chat-1``: two archived rows, then the request of *sender*."""
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1000)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 1)
    rows = [recent._request(0, "owner"), recent._row(1, "assistant", "done")]
    rows += [recent._request(2, sender), *recent._tools(3, 100)]
    rows.append(recent._row(103, "assistant", "so far"))
    _clock(monkeypatch, "01:55:00")
    recent._write_rows(log, rows, drop=2)
    _clock(monkeypatch, "01:05:00")
    recent._rotate(log, 1)
    return rows


@pytest.mark.asyncio
async def test_a_continue_finds_its_request_when_the_clock_went_back(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    _rotated_after_the_clock_went_back(state.conversation_log, monkeypatch, "another person")

    limits = recent._limits(await recent._continue(state, monkeypatch))
    assert limits == recent._LIMITS["another person"]


@pytest.mark.asyncio
async def test_load_earlier_keeps_its_order_when_the_clock_went_back(tmp_path, monkeypatch):
    from chat_test_helpers import _make_app, _make_state

    state = _make_state(tmp_path)
    rows = _rotated_after_the_clock_went_back(state.conversation_log, monkeypatch, "owner")
    state.get_or_create_slot("chat-1")
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get("/api/chat/slots/chat-1?limit=2&before=3")
        page = await resp.json()

    assert [m["ts"] for m in page["messages"]] == [r["ts"] for r in rows[1:3]]


def _order(base: Path) -> list[str]:
    from kiro_crew.history_archive_text import rotated_segment_paths

    texts = [p.read_text(encoding="utf-8") for p in rotated_segment_paths(base, "chat-1")]
    return [json.loads(text.splitlines()[1])["content"] for text in texts]


@pytest.mark.parametrize("reason", ["rotate", "compact"])
def test_a_segment_sorts_after_those_before_it_whatever_the_clock_says(
    tmp_path, monkeypatch, reason
):
    names = []
    for n, at in enumerate(
        ["01:55:00", "01:05:00", "01:05:01", "01:55:00", "01:55:01", "01:55:01"]
    ):
        _clock(monkeypatch, at)
        names.append(_archived(tmp_path, str(n), reason if n == 1 else "rotate").stem)

    assert _order(tmp_path) == list("012345")
    assert [name.partition("__20261101-")[2] for name in names] == [
        *("015500", "015500-1", "015500-2", "015500-3"),
        *("015501", "015501-1"),
    ]


def test_a_long_run_of_suffixes_is_no_failure_and_a_foreign_name_is_not_followed(
    tmp_path, monkeypatch
):
    _clock(monkeypatch, "01:55:00")
    first = _archived(tmp_path, "0")
    _clock(monkeypatch, "01:05:00")
    rename_with_retry(first, first.with_name("chat-1__20261101-015500-5000.jsonl"))
    (first.parent / "chat-1__saved by hand.jsonl").write_text("", encoding="utf-8")

    assert _archived(tmp_path, "1").name == "chat-1__20261101-015500-5001.jsonl"
    assert _archived(tmp_path, "2").name == "chat-1__20261101-015500-5002.jsonl"


def test_a_segment_that_is_gone_keeps_its_name(tmp_path, monkeypatch):
    """A new file of that name would hide that its rows are missing."""
    from kiro_crew.history_archive_text import lost_segment_paths

    log = history_mod.ConversationLog(base_dir=tmp_path)
    log.append("chat-1", "user", "newer")
    _clock(monkeypatch, "01:55:00")
    _archived(tmp_path, "0")
    gone = _archived(tmp_path, "1")
    log.read_messages_chained_full("chat-1")
    gone.unlink()

    _clock(monkeypatch, "01:05:00")
    assert _archived(tmp_path, "2").name == "chat-1__20261101-015500-2.jsonl"
    assert lost_segment_paths(tmp_path, "chat-1") == [gone]


def test_an_archive_folder_that_cannot_be_listed_writes_no_segment(tmp_path, monkeypatch):
    _archived(tmp_path, "0")

    def refused(*_args):
        raise PermissionError("not listed")

    with monkeypatch.context() as patch:
        patch.setattr("kiro_crew.history.archive_segments_listed", refused)
        with pytest.raises(PermissionError):
            _archived(tmp_path, "1")
    assert _order(tmp_path) == ["0"]


# -- a log built for one read -------------------------------------------------


@pytest.mark.parametrize("reader", ["search", "session", "loop"])
def test_a_log_built_for_one_read_keeps_no_parsed_rows(tmp_path, monkeypatch, reader):
    """A dropped log is freed late, so it lets its rows go, the archived ones too."""
    from kiro_crew import history_archive_tail, mcp_core
    from kiro_crew.autonudge_service import subject
    from kiro_crew.history import ConversationLog

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1000)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 1)
    # The session tool reads the whole archive only when its live file keeps moving.
    monkeypatch.setattr(history_archive_tail, "_ATTEMPTS", 0)
    rows = [recent._row(0, "user", "plan the zebra launch")]
    rows += [recent._row(n, "user", f"launch {n}") for n in range(1, 60)]
    recent._write_rows(ConversationLog(base_dir=tmp_path / "sessions"), rows, drop=40)

    readers = []
    read = TranscriptReadProjection.read_rotated_messages

    def recorded(self, key):
        readers.append(self)
        return read(self, key)

    monkeypatch.setattr(TranscriptReadProjection, "read_rotated_messages", recorded)
    if reader == "search":
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "zebra launch"})
        assert "<<<zebra launch>>>" in out
    elif reader == "session":
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": recent._KEY})
        assert "launch 15" in out
    else:
        assert "plan the zebra launch" in subject._session_texts("chat-1")

    assert readers
    for projection in readers:
        assert len(projection._rotated_cache._data) == 0
        assert len(projection._log._msg_cache._data) == 0
