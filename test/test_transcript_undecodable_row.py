"""A transcript row holding bytes that are not UTF-8 costs only that row.

Every whole-file reader (the full read, its streamed form, the message count,
the page index, compaction and rotation) decodes with ``errors="replace"``, as
the tail read always has: a bad byte inside a JSON string reads as U+FFFD, and
one that breaks the JSON makes the row skip like any other malformed row. So the
other rows still read, count, page and rewrite, and every reader agrees.

A rewrite that writes U+FFFD back first keeps the file's original bytes in a
copy in the chat's attachments folder, which a delete and a move to trash
already take with the chat. A metadata-line write carries the rows through
unchanged.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.chat_attachments import attachments_dir
from kiro_crew.history import ConversationLog

#: ``history_rewrite.UNDECODABLE_COPY_INFIX``, spelled out so the module imports
#: on a tree without it and each test fails on its own assertion.
UNDECODABLE_COPY_INFIX = ".undecodable-"

_NL = b"\n"
_META = json.dumps({"_type": "metadata", "created_at": "2026-01-01T00:00:00+00:00"}).encode()


def _row(role: str, text: str, i: int) -> bytes:
    return json.dumps(
        {"role": role, "content": text, "ts": f"2026-01-01T00:00:0{i}+00:00"}
    ).encode()


def _bad_middle_row(log: ConversationLog, key: str) -> Path:
    path = log._path(key)
    path.write_bytes(
        _META
        + _NL
        + _row("user", "one", 0)
        + _NL
        + _row("assistant", "aXb", 1).replace(b"aXb", b"a\xffb")
        + _NL
        + _row("user", "two", 2)
        + _NL
    )
    return path


def _cut_last_row_then_append(log: ConversationLog, key: str) -> Path:
    path = log._path(key)
    path.write_bytes(
        _META
        + _NL
        + _row("user", "q1", 0)
        + _NL
        + _row("assistant", "a1", 1)
        + _NL
        + b'{"role": "user", "content": "x\xe4'
    )
    log.append(key, "assistant", "a2")
    log._invalidate_cache(key)
    return path


def _contents(rows: list[dict]) -> list[str]:
    return [row["content"] for row in rows]


def _copies(path: Path) -> list[Path]:
    adir = attachments_dir(path.parent, path.stem)
    return sorted(adir.glob(f"transcript{UNDECODABLE_COPY_INFIX}*"))


def test_a_bad_byte_in_a_row_reads_as_a_replacement_and_the_rest_read(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _bad_middle_row(log, "dashboard:t1")

    full = _contents(log._read_messages("dashboard:t1"))
    assert full == ["one", "a\ufffdb", "two"]
    assert _contents(log._read_tail_messages(log._path("dashboard:t1"), 5, None)) == full
    assert log._count_messages("dashboard:t1") == 3
    page = log.read_messages_chained_page("dashboard:t1", limit=2)
    assert (page.total, _contents(page.messages)) == (3, ["a\ufffdb", "two"])
    assert _contents(log.read_messages_chained("dashboard:t1")) == full


def test_rewrite_session_repairs_a_file_with_a_bad_byte(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = _bad_middle_row(log, "dashboard:t1")
    original = path.read_bytes()
    rows = log._read_messages("dashboard:t1")

    with caplog.at_level(logging.WARNING, logger="kiro_crew.history"):
        log.rewrite_session("dashboard:t1", rows)

    data = path.read_bytes()
    assert b"\xff" not in data
    data.decode("utf-8")
    assert _contents(log._read_messages("dashboard:t1")) == ["one", "a\ufffdb", "two"]
    # The file's original bytes are kept, byte for byte, and the warning names the copy.
    [copy] = _copies(path)
    assert copy.read_bytes() == original
    assert any(
        "dashboard:t1" in record.getMessage() and copy.name in record.getMessage()
        for record in caplog.records
    )
    # The copy is not a transcript, and a second rewrite of the repaired file
    # keeps no further copy.
    assert copy.suffix != ".jsonl"
    log.rewrite_session("dashboard:t1", log._read_messages("dashboard:t1"))
    assert _copies(path) == [copy]


def test_a_failed_rewrite_leaves_no_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import history_rewrite

    log = ConversationLog(base_dir=tmp_path)
    path = _bad_middle_row(log, "dashboard:t1")
    original = path.read_bytes()

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(history_rewrite, "rewrite_transcript", refuse)
    with pytest.raises(OSError, match="disk full"):
        log.rewrite_session("dashboard:t1", log._read_messages("dashboard:t1"))
    assert path.read_bytes() == original
    assert _copies(path) == []


def test_a_row_cut_inside_a_character_costs_only_itself(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _cut_last_row_then_append(log, "dashboard:t2")

    # The cut row is not JSON once the next append joins it, so it is skipped
    # like any malformed row; the rows around it still read.
    assert _contents(log._read_messages("dashboard:t2")) == ["q1", "a1", "a2"]
    assert log._count_messages("dashboard:t2") == 3
    assert log.append_if_absent("dashboard:t2", "user", "q3") is True
    assert _contents(log._read_messages("dashboard:t2")) == ["q1", "a1", "a2", "q3"]


def test_rewrite_session_archives_the_cut_row_it_drops(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = _cut_last_row_then_append(log, "dashboard:t2")
    original = path.read_bytes()
    rows = log._read_messages("dashboard:t2")

    log.rewrite_session("dashboard:t2", rows)

    assert [copy.read_bytes() for copy in _copies(path)] == [original]
    path.read_bytes().decode("utf-8")
    assert _contents(log._read_messages("dashboard:t2")) == ["q1", "a1", "a2"]
    archived = b"".join(p.read_bytes() for p in (tmp_path / "archive").glob("*.jsonl"))
    # The damaged row is not in the new file, so its text is kept in the archive.
    assert b'"content": "x' in archived


def test_rotation_of_a_file_with_a_bad_byte_runs_and_keeps_the_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
    log = ConversationLog(base_dir=tmp_path)
    path = _bad_middle_row(log, "dashboard:t3")
    original = path.read_bytes()

    for i in range(4):
        log.append("dashboard:t3", "user", f"more-{i}")

    data = path.read_bytes()
    data.decode("utf-8")
    assert len(data) <= 400
    assert _contents(log._read_messages("dashboard:t3"))[-1] == "more-3"
    copies = _copies(path)
    assert copies and copies[0].read_bytes().startswith(original)
    archived = b"".join(p.read_bytes() for p in (tmp_path / "archive").glob("*.jsonl"))
    assert b'"content": "one"' in archived


def test_a_metadata_write_keeps_a_bad_row_byte_for_byte(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = _bad_middle_row(log, "dashboard:t4")
    rows_before = path.read_bytes().split(b"\n", 1)[1]

    log.set_title("dashboard:t4", "Renamed")

    head, rows_after = path.read_bytes().split(b"\n", 1)
    assert json.loads(head)["title"] == "Renamed"
    assert rows_after == rows_before
    assert log.get_metadata("dashboard:t4")["title"] == "Renamed"
    assert _copies(path) == []


def test_a_metadata_write_keeps_a_title_holding_a_line_separator(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = log._path("dashboard:ls")
    head = json.dumps(
        {"_type": "metadata", "created_at": "2026-01-01T00:00:00+00:00", "title": "a\u2028b"},
        ensure_ascii=False,
    ).encode()
    rows = _row("user", "aXb", 0).replace(b"aXb", b"a\xffb") + _NL
    path.write_bytes(head + _NL + rows)

    log.update_metadata("dashboard:ls", {"pinned": True})

    meta = log.get_metadata("dashboard:ls")
    assert (meta["title"], meta["created_at"], meta["pinned"]) == (
        "a\u2028b",
        "2026-01-01T00:00:00+00:00",
        True,
    )
    assert path.read_bytes().split(_NL, 1)[1] == rows


def test_a_metadata_write_keeps_crlf_rows_byte_for_byte(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = log._path("dashboard:crlf")
    rows = (
        _row("user", "one", 0)
        + b"\r\n"
        + _row("user", "aXb", 1).replace(b"aXb", b"a\xffb")
        + b"\r\n"
    )
    path.write_bytes(_META + b"\r\n" + rows)

    log.set_title("dashboard:crlf", "Renamed")

    head, rows_after = path.read_bytes().split(b"\n", 1)
    assert json.loads(head)["title"] == "Renamed"
    assert rows_after == rows


def test_deleting_the_chat_removes_its_copies(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = _bad_middle_row(log, "dashboard:t5")
    log.rewrite_session("dashboard:t5", log._read_messages("dashboard:t5"))
    assert _copies(path)

    assert log.delete_session("dashboard:t5")

    assert not path.exists()
    assert _copies(path) == []


def test_a_refused_delete_keeps_the_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = _bad_middle_row(log, "dashboard:t10")
    log.rewrite_session("dashboard:t10", log._read_messages("dashboard:t10"))
    [copy] = _copies(path)
    kept = copy.read_bytes()
    real_unlink = Path.unlink

    def refuse(self: Path, missing_ok: bool = False) -> None:
        if self == path:
            raise PermissionError("held open")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)
    assert not log.delete_session("dashboard:t10")
    assert path.exists()
    assert copy.read_bytes() == kept


def test_the_copies_move_with_the_session_to_the_trash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import session_storage

    log = ConversationLog(base_dir=tmp_path)
    path = _bad_middle_row(log, "dashboard:t7")
    log.rewrite_session("dashboard:t7", log._read_messages("dashboard:t7"))
    [copy] = _copies(path)
    monkeypatch.setattr(session_storage, "_crew_sessions_dir", lambda: tmp_path)

    listed = dict(session_storage._unit_paths("", (path.stem,), archives={}, cli_files={}))

    assert session_storage._canonical_origin(listed[copy]) == copy


def test_a_bad_byte_in_the_metadata_line_refuses_compaction_and_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A rewrite carries memory_mode into the new line, so a header it cannot
    # read whole must not be rebuilt as a persistent one.
    log = ConversationLog(base_dir=tmp_path)
    path = log._path("dashboard:t8")
    head = json.dumps({"_type": "metadata", "memory_mode": "incognito", "title": "aXb"}).encode()
    path.write_bytes(head.replace(b"aXb", b"a\xffb") + _NL + _row("user", "secret", 0) + _NL)
    original = path.read_bytes()

    with pytest.raises(ValueError):
        log.rewrite_session("dashboard:t8", log._read_messages("dashboard:t8"))
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 100)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 1)
    log.append("dashboard:t8", "user", "more")

    assert path.read_bytes().startswith(original)
    assert _copies(path) == []


@pytest.mark.parametrize(
    "head",
    [
        # A bare "\r" joins the private metadata line to the next row.
        json.dumps({"_type": "metadata", "memory_mode": "incognito"}).encode()
        + b"\r"
        + _row("user", "one", 0),
        # A cut metadata line.
        b'{"_type": "metadata", "memory_mode": "incogn',
        # A legacy file whose line 0 is a damaged row.
        _row("user", "aXb", 0).replace(b"aXb", b"a\xffb"),
        # A blank line ahead of the private metadata record.
        b"\n" + json.dumps({"_type": "metadata", "memory_mode": "incognito"}).encode(),
    ],
    ids=["cr-joined", "cut", "legacy-row", "blank-first"],
)
def test_a_metadata_line_that_cannot_be_read_refuses_compaction(
    tmp_path: Path, head: bytes
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = log._path("dashboard:t13")
    path.write_bytes(head + _NL + _row("user", "aXb", 1).replace(b"aXb", b"a\xffb") + _NL)
    original = path.read_bytes()

    with pytest.raises(ValueError):
        log.rewrite_session("dashboard:t13", log._read_messages("dashboard:t13"))
    with pytest.raises(ValueError):
        log.set_title("dashboard:t13", "Renamed")

    assert path.read_bytes() == original
    assert _copies(path) == []


def test_a_linked_chat_folder_refuses_the_copy_and_the_rewrite(tmp_path: Path) -> None:
    (tmp_path / "sessions").mkdir()
    log = ConversationLog(base_dir=tmp_path / "sessions")
    path = _bad_middle_row(log, "dashboard:t14")
    original = path.read_bytes()
    outside = tmp_path / "outside"
    outside.mkdir()
    platform_compat.symlink_or_junction(outside, attachments_dir(path.parent, path.stem))

    with pytest.raises(OSError):
        log.rewrite_session("dashboard:t14", log._read_messages("dashboard:t14"))

    assert path.read_bytes() == original
    assert list(outside.iterdir()) == []


def test_the_files_tab_keeps_a_change_in_a_damaged_row(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = log._path("dashboard:t15")
    row = json.dumps(
        {"role": "assistant", "content": "aXb", "meta": {"file_changes": [{"path": "/x.py"}]}}
    ).encode()
    path.write_bytes(_META + _NL + row.replace(b"aXb", b"a\xffb") + _NL)

    rows = log.read_file_change_messages("dashboard:t15")

    assert [c["path"] for r in rows for c in r["meta"]["file_changes"]] == ["/x.py"]


@pytest.mark.parametrize("sep", [b"\n", b"\r"])
def test_a_private_chat_with_a_bad_header_byte_stays_out_of_recent_context(
    tmp_path: Path, sep: bytes
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    head = json.dumps({"_type": "metadata", "memory_mode": "incognito"}).encode()
    log._path("dashboard:priv").write_bytes(
        head.replace(b"incognito", b"incogn\xffto") + sep + _row("user", "secret", 0) + _NL
    )
    log._path("dashboard:priv2").write_bytes(head + b"\r" + _row("user", "secret2", 0) + _NL)
    ls_head = json.dumps(
        {"_type": "metadata", "memory_mode": "incognito", "title": "a\u2028b"}, ensure_ascii=False
    ).encode()
    log._path("dashboard:priv3").write_bytes(ls_head + _NL + _row("user", "secret3", 0) + _NL)
    log._path("dashboard:open").write_bytes(_META + _NL + _row("user", "public", 0) + _NL)

    texts = [m.get("content") for m in log.recent_from_source("dashboard:", max_messages=50)]

    assert "public" in texts
    assert not {"secret", "secret2", "secret3"} & set(texts)


@pytest.mark.parametrize("damage", ["bad_byte", "kept_copy"])
def test_channel_migration_leaves_a_damaged_transcript_unmerged(
    tmp_path: Path, damage: str
) -> None:
    from kiro_crew.channel_transcript_migration import migrate_channel_transcripts

    log = ConversationLog(base_dir=tmp_path)
    channel = tmp_path / "slack_1785370133.085469.jsonl"
    orphan = tmp_path / "dashboard_slack_1785370133.085469.jsonl"
    channel.write_bytes(_META + _NL + _row("user", "from slack", 0) + _NL)
    orphan.write_bytes(_META + _NL + _row("user", "aXb", 1).replace(b"aXb", b"a\xffb") + _NL)
    if damage == "kept_copy":
        log.rewrite_session(orphan.stem, log._read_messages(orphan.stem))
        assert _copies(orphan)
    before = (channel.read_bytes(), orphan.read_bytes())

    assert migrate_channel_transcripts(log) == 0

    assert (channel.read_bytes(), orphan.read_bytes()) == before


def test_a_copy_on_the_channel_does_not_stop_the_merge(tmp_path: Path) -> None:
    from kiro_crew.channel_transcript_migration import migrate_channel_transcripts

    log = ConversationLog(base_dir=tmp_path)
    channel = tmp_path / "slack_1785370133.085469.jsonl"
    orphan = tmp_path / "dashboard_slack_1785370133.085469.jsonl"
    channel.write_bytes(_META + _NL + _row("user", "aXb", 0).replace(b"aXb", b"a\xffb") + _NL)
    log.rewrite_session(channel.stem, log._read_messages(channel.stem))
    assert _copies(channel)
    orphan.write_bytes(_META + _NL + _row("user", "typed in the tab", 1) + _NL)

    assert migrate_channel_transcripts(log) == 1

    assert "typed in the tab" in _contents(log.read_messages(channel.stem))
    assert _copies(channel)


def test_clear_closed_keeps_a_bad_row_byte_for_byte(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = log._path("dashboard:t16")
    head = json.dumps({"_type": "metadata", "closed": True, "closed_id": "c1"}).encode()
    rows = _row("user", "aXb", 0).replace(b"aXb", b"a\xffb") + _NL
    path.write_bytes(head + _NL + rows)

    log.clear_closed("dashboard:t16", only_if_closed_id="c1")

    assert "closed" not in log.get_metadata("dashboard:t16")
    assert path.read_bytes().split(_NL, 1)[1] == rows


def test_rotation_keeps_a_metadata_record_holding_a_line_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 2)
    log = ConversationLog(base_dir=tmp_path)
    path = log._path("dashboard:t17")
    head = json.dumps(
        {"_type": "metadata", "memory_mode": "incognito", "title": "a\u2028b"}, ensure_ascii=False
    ).encode()
    path.write_bytes(head + _NL + _row("user", "aXb", 0).replace(b"aXb", b"a\xffb") + _NL)

    with caplog.at_level(logging.WARNING):
        for i in range(4):
            log.append("dashboard:t17", "user", f"more-{i}")

    assert not [r for r in caplog.records if "Rotating" in r.getMessage()]

    assert len(path.read_bytes()) <= 400 and _copies(path)
    meta = log.get_metadata("dashboard:t17")
    assert (meta["memory_mode"], meta["title"]) == ("incognito", "a\u2028b")
    assert _contents(log._read_messages("dashboard:t17"))[-1] == "more-3"


def test_a_bad_byte_past_the_privacy_lines_keeps_an_open_chat_in_recent_context(
    tmp_path: Path,
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    rows = b"".join(_row("user", f"r{i}", i) + _NL for i in range(6))
    bad = _row("user", "aXb", 7).replace(b"aXb", b"a\xffb") + _NL
    log._path("dashboard:open").write_bytes(_META + _NL + rows + bad)

    texts = [m.get("content") for m in log.recent_from_source("dashboard:", max_messages=50)]

    assert "r0" in texts


def test_a_long_chat_name_still_gets_its_copy(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    key = "dashboard:" + "x" * 200
    path = _bad_middle_row(log, key)

    log.rewrite_session(key, log._read_messages(key))

    [copy] = _copies(path)
    assert len(copy.name) < 64


def test_rotation_leaves_a_broken_row_out_of_the_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 2)
    log = ConversationLog(base_dir=tmp_path)
    path = _cut_last_row_then_append(log, "dashboard:t18")
    original = path.read_bytes()

    for i in range(4):
        log.append("dashboard:t18", "user", f"more-{i}")

    archived = _contents(log.read_rotated_messages(path.stem))
    assert archived[:2] == ["q1", "a1"]
    assert copy_holds(path, original)


def copy_holds(path: Path, original: bytes) -> bool:
    return any(c.read_bytes().startswith(original) for c in _copies(path))


def test_the_first_line_reads_whole_past_a_later_bad_byte(tmp_path: Path) -> None:
    from kiro_crew.history_rewrite import _first_line

    path = tmp_path / "t.jsonl"
    path.write_bytes(_META + _NL + _row("user", "aXb", 0).replace(b"aXb", b"a\xffb") + _NL)

    assert _first_line(path) == _META.decode() + "\n"
