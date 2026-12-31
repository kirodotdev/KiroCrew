"""File diff fix round: absent sides, bounded hunk segments, CSV records, sheet names,
the hex ceiling, a deleted folder, and the no-follow opens of staged and cached files.

Each case runs ``engine.compute`` synchronously in the test's own thread against a
throwaway git repository under ``tmp_path``; the cache lives under the per-test
``KIROCREW_HOME`` the conftest floor pins.
"""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.file_diff import cache, engine, formats_stream, index, sides
from kiro_crew.dashboard.file_diff.formats import normalize_to_file
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_fixture_git_env(),
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "T")
    return root


def _commit(repo: Path, name: str, data: bytes) -> Path:
    f = repo / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", "c")
    return f


def _req(path: Path, **kw) -> engine.DiffRequest:
    return engine.DiffRequest(path=str(path), **kw)


def _all_hunks(diff_id: str) -> list[dict]:
    """Every segment, paged the way the viewer pages: by how many it has loaded."""
    out: list[dict] = []
    while True:
        page = engine.hunks_page(diff_id, len(out), 200)
        assert page is not None
        out.extend(page["hunks"])
        if not page["hunks"] or len(out) >= page["total"]:
            return out


def _notebook(*sources: str) -> bytes:
    cells = [{"cell_type": "code", "source": s, "outputs": []} for s in sources]
    return json.dumps({"nbformat": 4, "cells": cells}).encode()


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


# ── an absent or empty side is the empty text (GPT #2) ──


def test_an_added_notebook_is_all_added(repo: Path) -> None:
    _commit(repo, "seed.txt", b"x\n")
    f = repo / "n.ipynb"
    f.write_bytes(_notebook("print(1)", "print(2)"))

    s = engine.compute(_req(f))

    assert s.get("reason") is None, s
    assert (s["status"], s["kind"], s["view"]) == ("untracked", "notebook", "cells")
    assert s["stats"]["deletions"] == 0 and s["stats"]["additions"] > 0


def test_a_deleted_archive_is_all_removed(repo: Path) -> None:
    f = _commit(repo, "a.zip", _zip({"one.txt": b"1", "two.txt": b"2"}))
    f.unlink()

    s = engine.compute(_req(f))

    assert s.get("reason") is None, s
    assert (s["kind"], s["view"], s["new"]["exists"]) == ("archive", "listing", False)
    assert s["stats"]["additions"] == 0 and s["stats"]["deletions"] == 2


def test_an_empty_committed_notebook_diffs_against_its_filled_copy(repo: Path) -> None:
    f = _commit(repo, "n.ipynb", b"")
    f.write_bytes(_notebook("a = 1"))

    s = engine.compute(_req(f))

    assert s.get("reason") is None, s
    assert (s["status"], s["view"]) == ("modified", "cells")
    assert s["stats"]["deletions"] == 0 and s["stats"]["additions"] > 0


# ── one huge hunk pages in bounded segments (GPT #3) ──


def _side_counts(patch: str) -> tuple[int, int]:
    body = patch.split("\n")[1:]
    olds = sum(1 for line in body if line[:1] in (" ", "-"))
    news = sum(1 for line in body if line[:1] in (" ", "+"))
    return olds, news


def test_one_huge_hunk_pages_as_segments_with_their_own_headers(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index, "SEGMENT_MAX_LINES", 10, raising=False)
    _commit(repo, "seed.txt", b"x\n")
    f = repo / "big.txt"
    f.write_bytes(b"".join(b"line %d\n" % i for i in range(25)))

    s = engine.compute(_req(f))
    hunks = _all_hunks(s["diff_id"])

    assert s["stats"] == {"additions": 25, "deletions": 0, "hunks": 1}
    assert [h["header"] for h in hunks] == [
        "@@ -0,0 +1,10 @@",
        "@@ -0,0 +11,10 @@",
        "@@ -0,0 +21,5 @@",
    ]
    assert [h["index"] for h in hunks] == [0, 1, 2]
    assert hunks[1]["patch"].split("\n")[1] == "+line 10"


def test_segments_of_a_mixed_hunk_carry_coordinates_of_the_lines_they_hold(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index, "SEGMENT_MAX_LINES", 7, raising=False)
    old = b"".join(b"old %d\n" % i for i in range(40))
    f = _commit(repo, "m.txt", old)
    lines = old.split(b"\n")[:-1]
    new = [b"NEW %d" % i if i % 2 == 0 else line for i, line in enumerate(lines)]
    f.write_bytes(b"\n".join(new[5:]) + b"\n")

    s = engine.compute(_req(f))
    hunks = _all_hunks(s["diff_id"])

    assert len(hunks) > 1
    next_old = next_new = None
    for h in hunks:
        olds, news = _side_counts(h["patch"])
        assert (olds, news) == (h["old_lines"], h["new_lines"])
        assert olds + news > 0 and len(h["patch"].split("\n")) - 1 <= 7
        first_old = h["old_start"] if olds else h["old_start"] + 1
        first_new = h["new_start"] if news else h["new_start"] + 1
        if next_old is not None:
            assert (first_old, first_new) == (next_old, next_new)
        next_old, next_new = first_old + olds, first_new + news
    assert sum(_side_counts(h["patch"])[0] for h in hunks) == s["old"]["lines"]


def test_two_different_non_utf8_bytes_are_shown_as_two_different_texts(repo: Path) -> None:
    f = _commit(repo, "latin.txt", b"caf\xe9\n")
    f.write_bytes(b"caf\xe8\n")

    s = engine.compute(_req(f))
    patch = "".join(h["patch"] for h in _all_hunks(s["diff_id"]))

    assert "-caf\\xe9" in patch and "+caf\\xe8" in patch
    assert "\ufffd" not in patch


def test_a_non_utf8_byte_and_the_text_of_its_escape_are_shown_apart(repo: Path) -> None:
    f = _commit(repo, "latin.txt", b"caf\xe9\n")
    f.write_bytes(b"caf\\xe9\n")  # the four characters of the escape

    s = engine.compute(_req(f))
    patch = "".join(h["patch"] for h in _all_hunks(s["diff_id"]))

    assert "-caf\\xe9\n" in patch and "+caf\\\\xe9" in patch


def test_a_non_utf8_byte_and_the_text_of_its_escape_in_two_hunks_are_shown_apart(
    repo: Path,
) -> None:
    # Two hunks far apart are two pieces: one holds the byte, the other only the
    # text of its escape. The diff draws both with one policy, pages and lines alike.
    body = [f"line {n}\n".encode() for n in range(1, 101)]
    f = _commit(repo, "latin.txt", b"".join(body))
    body[0] = b"caf\xe9\n"
    body[89] = b"caf\\xe9\n"  # the four characters of the escape
    f.write_bytes(b"".join(body))

    s = engine.compute(_req(f))
    hunks = _all_hunks(s["diff_id"])
    assert len(hunks) == 2
    added = [line[1:] for h in hunks for line in h["patch"].split("\n") if line.startswith("+")]
    assert added[0] != added[1]
    lines = engine.lines_page(s["diff_id"], "new", 90, 1)
    assert lines is not None and lines["lines"] == [added[1]]


def test_the_one_drawing_policy_is_a_new_page_format_and_old_entries_keep_theirs(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = _commit(repo, "latin.txt", b"caf\xe9\n")
    f.write_bytes(b"caf\\xe9\n")  # the four characters of the escape, valid UTF-8
    s = engine.compute(_req(f))
    entry = cache.entry(s["diff_id"])
    assert entry is not None
    assert json.loads((entry / "meta.json").read_text())["escapes"] is True
    # The entry's id is not the one the earlier page format gave the same pair, so an
    # evicted entry of that format is never rebuilt under its old id.
    with monkeypatch.context() as earlier:
        earlier.setattr(engine, "ENGINE_VERSION", "3")
        assert engine.compute(_req(f))["diff_id"] != s["diff_id"]
    # One policy: the new side's line alone is valid UTF-8, yet it is drawn escaped.
    assert engine.lines_page(s["diff_id"], "new", 1, 1)["lines"] == ["caf\\\\xe9"]
    # An entry whose meta names no policy (the earlier format) draws each piece by itself.
    meta = json.loads((entry / "meta.json").read_text())
    del meta["escapes"]
    (entry / "meta.json").write_text(json.dumps(meta))
    assert engine.lines_page(s["diff_id"], "new", 1, 1)["lines"] == ["caf\\xe9"]


def test_a_backslash_before_a_non_utf8_byte_and_the_text_of_its_escape_are_shown_apart(
    repo: Path,
) -> None:
    f = _commit(repo, "latin.txt", b"\xe8 \\\xe9\n")  # a byte, a backslash, a byte
    f.write_bytes(b"\xe8 \\xe9\n")  # a byte, then the five characters `\xe9`

    s = engine.compute(_req(f))
    patch = "".join(h["patch"] for h in _all_hunks(s["diff_id"]))
    changed = [line[1:] for line in patch.split("\n") if line.startswith(("-", "+"))]
    old_line, new_line = changed[:2]

    assert old_line != new_line


def test_the_drawn_text_of_a_non_utf8_piece_is_linear_and_keeps_valid_text() -> None:
    # A long run of backslashes that leads nowhere is passed over once.
    long_run = b"\\" * 300_000
    shown = index._shown(long_run + b"a\xe9")
    assert shown == "\\" * 300_000 + "a\\xe9"
    # A backslash before a valid character is the file's own text, not an escape.
    assert index._shown("C:\\\u00e9 ".encode() + b"\xe8") == "C:\\\u00e9 \\xe8"
    # A byte after a backslash, and the text of its escape, read differently.
    assert index._shown(b"\xe8 \\\xe9") != index._shown(b"\xe8 \\xe9")


def test_a_backslash_that_is_no_escape_is_drawn_as_it_is_beside_a_non_utf8_byte(repo: Path) -> None:
    f = _commit(repo, "latin.txt", b"caf\xe9\nC:\\temp\n")
    f.write_bytes(b"caf\xe8\nC:\\temp2\n")

    s = engine.compute(_req(f))
    patch = "".join(h["patch"] for h in _all_hunks(s["diff_id"]))

    assert "-C:\\temp\n" in patch and "+C:\\temp2" in patch
    assert "C:\\\\temp" not in patch


def test_a_line_past_the_cut_is_served_cut_with_its_full_length(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index, "LINE_CUT_BYTES", 100, raising=False)
    monkeypatch.setattr(index, "SEGMENT_MAX_BYTES", 100, raising=False)
    _commit(repo, "seed.txt", b"x\n")
    f = repo / "long.txt"
    f.write_bytes(b"short\n" + b"\xc3\xa9" * 500 + b"\nafter\n")

    s = engine.compute(_req(f))
    hunks = _all_hunks(s["diff_id"])

    cut = [h for h in hunks if h.get("line_cut")]
    assert len(cut) == 1
    assert cut[0]["line_bytes"] == 1000
    body = cut[0]["patch"].split("\n", 1)[1]
    assert body.startswith("+\u00e9") and len(body.encode()) <= 101
    assert "\ufffd" not in body
    assert all("line_cut" not in h for h in hunks if h is not cut[0])
    assert s["stats"]["additions"] == 3


def test_an_edit_past_the_cut_of_a_long_line_is_read_by_its_continuation(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One line of 250 bytes edited at byte 200, past a cut of 64: the hunk and the
    # expanded context show identical starts, and the parts from each segment's
    # ``next_offset`` on reach the edit on both sides.
    monkeypatch.setattr(index, "LINE_CUT_BYTES", 64, raising=False)
    monkeypatch.setattr(index, "SEGMENT_MAX_BYTES", 64, raising=False)
    old_line = b"a" * 200 + b"OLD" + b"\xc3\xa9" * 20 + b"b" * 7
    new_line = b"a" * 200 + b"NEW" + b"\xc3\xa9" * 20 + b"b" * 7
    f = _commit(repo, "long.txt", b"x\n" + old_line + b"\ny\n")
    f.write_bytes(b"x\n" + new_line + b"\ny\n")
    s = engine.compute(_req(f))
    cut = [h for h in _all_hunks(s["diff_id"]) if h.get("line_cut")]
    assert [(h["old_lines"], h["new_lines"]) for h in cut] == [(1, 0), (0, 1)]

    def rest(side: str, line: int, offset: int) -> bytes:
        parts = []
        while offset is not None:
            page = engine.lines_page(s["diff_id"], side, line, 1, offset)
            assert page is not None and len(page["lines"]) == 1, page
            parts.append(page["lines"][0])
            assert page["next_offset"] is None or page["next_offset"] > offset
            offset = page["next_offset"]
        return "".join(parts).encode()

    removed, added = cut
    assert removed["line_next_offset"] == added["line_next_offset"] == 64
    first = removed["patch"].split("\n", 1)[1][1:].encode()
    assert first + rest("old", removed["old_start"], 64) == old_line
    assert rest("new", added["new_start"], added["line_next_offset"]) == new_line[64:]
    # The lines page names the same offset for the cut context line it returns.
    page = engine.lines_page(s["diff_id"], "new", 2, 1)
    assert page is not None and page["cut_lines"][0]["next_offset"] == 64
    # An offset past the line's end, or a line the side does not hold, is an empty part.
    for line, offset in ((2, len(new_line) + 1), (9, 0)):
        gone = engine.lines_page(s["diff_id"], "new", line, 1, offset)
        assert gone is not None and gone["lines"] == [] and gone["next_offset"] is None


def test_a_line_part_offset_inside_a_later_line_is_an_empty_part(tmp_path: Path) -> None:
    # Offset 7 of line 1 of ``first\nsecond\n`` lands on line 2's "e", whose byte
    # before ("s") is no newline: the part must not label line 2's bytes as line 1's.
    text, lines_bin = tmp_path / "side.txt", tmp_path / "side.lines.bin"
    text.write_bytes(b"first\nsecond\n")
    assert index.index_lines(text, lines_bin) == 2
    for offset in (6, 7, 12, 100):
        assert index.read_line_part(text, lines_bin, 1, offset) is None, offset
    end = index.read_line_part(text, lines_bin, 1, 5)
    assert end == index.LinePart(text="", next_offset=None)
    assert index.read_line_part(text, lines_bin, 2, 1) == index.LinePart("econd", None)


def test_a_line_part_after_the_last_line_is_no_part_at_any_offset(tmp_path: Path) -> None:
    text, lines_bin = tmp_path / "side.txt", tmp_path / "side.lines.bin"
    text.write_bytes(b"first\n")
    assert index.index_lines(text, lines_bin) == 1
    for offset in (0, 1, 6):
        assert index.read_line_part(text, lines_bin, 2, offset) is None, offset
    assert index.read_line_part(text, lines_bin, 1, 0) == index.LinePart("first", None)


def test_a_hunks_page_stops_at_its_byte_budget(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(index, "SEGMENT_MAX_LINES", 2, raising=False)
    monkeypatch.setattr(engine, "PAGE_MAX_BYTES", 40, raising=False)
    _commit(repo, "seed.txt", b"x\n")
    f = repo / "p.txt"
    f.write_bytes(b"".join(b"line %02d\n" % i for i in range(10)))

    s = engine.compute(_req(f))
    first = engine.hunks_page(s["diff_id"], 0, 200)

    assert first is not None and first["total"] == 5
    assert 1 <= len(first["hunks"]) < 5
    assert len(_all_hunks(s["diff_id"])) == 5


def test_a_long_context_line_reads_back_cut(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(index, "LINE_CUT_BYTES", 64, raising=False)
    f = _commit(repo, "c.txt", b"a\n" + b"z" * 500 + b"\nb\n")
    f.write_bytes(b"A\n" + b"z" * 500 + b"\nb\n")

    s = engine.compute(_req(f))
    page = engine.lines_page(s["diff_id"], "new", 1, 3)

    assert page is not None
    assert page["lines"] == ["A", "z" * 64, "b"]
    # The cut is named with the line's full length, so the viewer does not show
    # the start of the line as the whole of it.
    assert page["cut_lines"] == [{"line": 2, "bytes": 500, "next_offset": 64}]
    whole = engine.lines_page(s["diff_id"], "new", 3, 1)
    assert whole is not None and whole["lines"] == ["b"] and "cut_lines" not in whole
    last = _commit(repo, "d.txt", b"a\n")
    last.write_bytes(b"A\n" + b"y" * 300)  # a cut line with no newline at the end
    tail = engine.lines_page(engine.compute(_req(last))["diff_id"], "new", 2, 1)
    assert tail is not None and tail["cut_lines"] == [{"line": 2, "bytes": 300, "next_offset": 64}]
    # A line of exactly the cut length is whole, with or without a newline after it.
    exact = _commit(repo, "e.txt", b"a\n")
    exact.write_bytes(b"A\n" + b"x" * 64 + b"\n" + b"y" * 64)
    page = engine.lines_page(engine.compute(_req(exact))["diff_id"], "new", 2, 2)
    assert page is not None and page["lines"] == ["x" * 64, "y" * 64]
    assert "cut_lines" not in page


# ── CSV and sheet records, and each segment's sheet (GPT #5) ──


def _norm(kind: str, view: str, src: Path, tmp_path: Path) -> str:
    dst = tmp_path / "out.txt"
    result = normalize_to_file(
        kind, view, src, dst, deadline=math.inf  # flake-ok: an infinite deadline, never a wait
    )
    assert result.ok, result
    return dst.read_text(encoding="utf-8")


def test_csv_cells_writes_one_record_per_line(tmp_path: Path) -> None:
    src = tmp_path / "t.csv"
    src.write_bytes(b'a,"two\r\nlines \\ here",c\r\n1,"say ""hi""",3\r\n')
    out = _norm("csv", "cells", src, tmp_path)
    assert out == 'a,"two\\nlines \\\\ here",c\n1,"say ""hi""",3\n'
    assert _norm("csv", "text", src, tmp_path) == 'a,"two\nlines \\ here",c\n1,"say ""hi""",3\n'


@pytest.mark.parametrize("cut", range(1, 14))
def test_the_record_escaper_carries_its_state_across_chunks(cut: int) -> None:
    text = 'x,"a""b\nc",y\nz\n'
    buf = io.StringIO()
    sink = formats_stream.Sink(buf, math.inf)  # flake-ok: an infinite deadline, never a wait
    escaper = formats_stream.RecordEscaper(sink)
    escaper.write(text[:cut])
    escaper.write(text[cut:])
    escaper.flush()
    assert buf.getvalue() == 'x,"a""b\\nc",y\nz\n'


def _workbook(rows_second: list[list[str]]) -> bytes:
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    first = book.active
    first.title = "First"
    first.append(["multi\nline", "1"])
    second = book.create_sheet("Second")
    for row in rows_second:
        second.append(row)
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


def test_a_sheet_writes_a_multiline_cell_as_one_record(tmp_path: Path) -> None:
    src = tmp_path / "s.xlsx"
    src.write_bytes(_workbook([["a"]]))
    out = _norm("sheet", "cells", src, tmp_path)
    # The second cell is the text "1", which a sheet's cells show with Excel's text mark.
    assert out.startswith('### Sheet: First\n"multi\\nline",\'1\n')


def test_each_cells_segment_names_the_sheet_it_belongs_to(repo: Path) -> None:
    rows = [[f"r{i}", str(i)] for i in range(30)]
    f = _commit(repo, "book.xlsx", _workbook(rows))
    rows[20][1] = "changed"
    f.write_bytes(_workbook(rows))

    s = engine.compute(_req(f))
    hunks = _all_hunks(s["diff_id"])

    assert (s["kind"], s["view"]) == ("sheet", "cells")
    assert [h["sheet"] for h in hunks] == ["Second"]


def test_a_csv_cells_segment_has_no_sheet(repo: Path) -> None:
    f = _commit(repo, "t.csv", b"a,b\n1,2\n")
    f.write_bytes(b"a,b\n1,3\n")

    s = engine.compute(_req(f))
    hunks = _all_hunks(s["diff_id"])

    assert [h.get("sheet", "missing") for h in hunks] == [None]


# ── the hex ceiling (GPT #6) ──


def test_hex_past_its_ceiling_is_too_large(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(formats_stream, "HEX_MAX_BYTES", 32)
    src = tmp_path / "b.bin"
    src.write_bytes(b"\0" * 100)
    dst = tmp_path / "out.txt"
    result = normalize_to_file(
        "binary", "hex", src, dst, deadline=math.inf  # flake-ok: an infinite deadline
    )
    assert (result.ok, result.reason) == (False, "too_large")


def test_a_change_past_the_hex_ceiling_is_too_large_not_clean(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(formats_stream, "HEX_MAX_BYTES", 64)
    f = _commit(repo, "b.bin", b"\0" * 200)
    f.write_bytes(b"\0" * 199 + b"\1")

    s = engine.compute(_req(f))

    assert (s["status"], s["reason"], s["kind"], s["view"]) == (
        "error",
        "too_large",
        "binary",
        "hex",
    )
    assert s["old"]["size"] == 200 and s["new"]["exists"] is True


# ── a file deleted with its folder (GPT #8) ──


def test_a_file_deleted_with_its_folder_shows_the_deletion(repo: Path) -> None:
    f = _commit(repo, "gone/deeper/a.txt", b"one\ntwo\n")
    shutil.rmtree(repo / "gone")

    s = engine.compute(_req(f))

    assert s.get("reason") is None, s
    assert (s["status"], s["old"]["exists"], s["new"]["exists"]) == ("modified", True, False)
    assert s["stats"] == {"additions": 0, "deletions": 2, "hunks": 1}


# ── staged and cached files are opened without following a link (Opus) ──


def test_a_staged_write_replaces_a_planted_link_instead_of_writing_through_it(
    tmp_path: Path,
) -> None:
    target = tmp_path / "keystone.json"
    target.write_text("ceiling", encoding="utf-8")
    planted = tmp_path / "new.raw"
    planted.symlink_to(target)

    sides.stage_text("agent bytes", planted)

    assert target.read_text(encoding="utf-8") == "ceiling"
    assert not planted.is_symlink() and planted.read_bytes() == b"agent bytes"


def test_a_staged_write_never_truncates_a_hard_linked_file(tmp_path: Path) -> None:
    target = tmp_path / "keystone.json"
    target.write_text("ceiling", encoding="utf-8")
    planted = tmp_path / "old.raw"
    os.link(target, planted)

    sides.stage_text("x", planted)

    assert target.read_text(encoding="utf-8") == "ceiling"


def test_a_linked_snapshot_blob_reads_as_expired(tmp_path: Path) -> None:
    secret = tmp_path / "credentials"
    secret.write_text("hidden", encoding="utf-8")
    blob = tmp_path / "blob"
    blob.symlink_to(secret)

    with pytest.raises(sides.DiffRefusal) as refusal:
        sides._stage_snapshot_file(
            blob, tmp_path / "copy.raw", deadline=math.inf  # flake-ok: an infinite deadline
        )

    assert refusal.value.reason == "snapshot_expired"
    assert not (tmp_path / "copy.raw").exists()


def test_a_media_side_that_is_a_link_is_not_served(repo: Path, tmp_path: Path) -> None:
    png = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
    f = _commit(repo, "p.png", png)
    f.write_bytes(png + b"\1")
    s = engine.compute(_req(f))
    entry = cache.entry(s["diff_id"])
    assert entry is not None and engine.media_side(s["diff_id"], "new") is not None
    secret = tmp_path / "credentials"
    secret.write_text("hidden", encoding="utf-8")
    raw = entry / "new.raw"
    raw.unlink()
    raw.symlink_to(secret)

    assert engine.media_side(s["diff_id"], "new") is None


def test_a_linked_cached_text_reads_as_expired(repo: Path, tmp_path: Path) -> None:
    f = _commit(repo, "a.txt", b"one\n")
    f.write_bytes(b"two\n")
    s = engine.compute(_req(f))
    entry = cache.entry(s["diff_id"])
    assert entry is not None
    secret = tmp_path / "credentials"
    secret.write_text("hidden\n", encoding="utf-8")
    txt = entry / "new.txt"
    txt.unlink()
    txt.symlink_to(secret)

    assert engine.lines_page(s["diff_id"], "new", 1, 1) is None
