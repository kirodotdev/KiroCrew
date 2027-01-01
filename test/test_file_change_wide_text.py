"""UTF-16 and UTF-32 text on a file-change entry is stored as the text it holds, masked.

A stored side is the read's UTF-8 text, in which wide text sits between NULs and
the credential pass matches nothing. These tests pin that the entry of a wide
file is the entry of the same text saved as UTF-8 (each encoding, with and
without a mark, for ASCII, accented, Greek, Cyrillic, kana, CJK and Hangul text
before, between and after the keys); that an entry which cannot be stored
without what the pass masks keeps its path and loses its content; that a file
with nothing to mask is stored as read; and that a flush whose wait ends while
wide text is still being read attaches the entries it has, never none.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import copy
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from file_change_snapshots_helpers import short_tmp_dir_fixture  # noqa: F401
from test_flush_file_changes_off_loop import _await_abandoned_flush, _SkippableLoopClock
from turn_harness import Raise, SlotSpec, TurnContext, TurnScript, run_turn

from kiro_crew.acp.types import EVENT_TOOL_CALL, EVENT_TOOL_RESULT, AcpEvent
from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard.chat_api.slot_lifecycle import _drain_file_changes_flush
from kiro_crew.dashboard.file_diff import blob_store
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import aws_secret, github_classic, synth

_KEY_A = github_classic(seed=31)
_KEY_B = github_classic(seed=32)
_KEY_C = aws_secret(seed=3)
_KEYS = (_KEY_A, _KEY_B, _KEY_C)
_WIDE = ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be")
_MARKS = {
    "utf-8": b"\xef\xbb\xbf",
    "utf-16-le": b"\xff\xfe",
    "utf-16-be": b"\xfe\xff",
    "utf-32-le": b"\xff\xfe\x00\x00",
    "utf-32-be": b"\x00\x00\xfe\xff",
}
#: Text of each kind. The Hangul and the CJK hold characters whose UTF-16 bytes
#: are an unfinished UTF-8 sequence, which a read as UTF-8 shortens by a byte.
_FILLERS = {
    "ascii": "plain words on a line",
    "accented": "caf\u00e9 se\u00f1or \u00fcber na\u00efve",
    "greek": "\u03ba\u03bb\u03b5\u03b9\u03b4\u03af \u03a9\u03bc\u03ad\u03b3\u03b1",
    "cyrillic": "\u043f\u0430\u0440\u043e\u043b\u044c \u043a\u043b\u044e\u0447",
    "kana": "\u304b\u306a \u30ab\u30ca \u30c6\u30b9\u30c8",
    "cjk": "\u4e2d\u6587 \u8a9e\u8a00 \u5bc6\u94a5 \u8ae0",
    "hangul": "\uace0 \ub8e4 \ube44\ubc00 \ud0a4",
}
#: A ceiling that only names a hang: a parked worker is released by the test's
#: ``finally`` too, so a wait that ends here fails by name.
_LOST_RUN_CEILING_SECS = 30.0


def _texts(filler: str, place: str) -> tuple[str, str]:
    """``(before, after)`` text: three keys, with *filler* before, between or after them."""
    secret = f"aws_secret_access_key = {_KEY_C}\n"
    if place == "before":
        head = f"# {filler}\na = {_KEY_A}\n{secret}"
        return head, f"{head}b = {_KEY_B}\n"
    if place == "between":
        head = f"a = {_KEY_A}\n# {filler}\n{secret}"
        return head, f"{head}# {filler}\nb = {_KEY_B}\n"
    return (
        f"a = {_KEY_A}\n{secret}# {filler}\n",
        f"a = {_KEY_A}\n{secret}b = {_KEY_B}\n# {filler}\n",
    )


def _got_back(text: str, key: str) -> bool:
    """Whether *key* can be read out of the stored side *text* by any reading of it."""
    if key in text.replace("\x00", ""):
        return True
    if key in "".join(chr(ord(c) >> 8) for c in text):
        return True
    if key in "".join(chr(ord(c) & 0xFF) for c in text):
        return True
    stored = text.encode("utf-8", "surrogatepass")
    for codec in _WIDE:
        for shift in range(4):
            if key in stored[shift:].decode(codec, "replace").replace("\x00", ""):
                return True
        written = text.encode(codec, "surrogatepass")
        if any(key.encode(form) in written for form in ("utf-8", *_WIDE)):
            return True
    return False


def _slot_for(
    path: Path, before: bytes | None, after: bytes, block: str | None = None
) -> _ChatSlot:
    """A slot whose turn wrote *after* over *before* (None: a new file).

    The before is read from disk as a permission wait reads it, or is *block*,
    the text a content block carries.
    """
    slot = _ChatSlot("wide-text")
    slot.append("assistant", "done.", "msg msg-a", broadcast=False)
    params = {"command": "create", "path": str(path)}
    if before is None:
        path.write_bytes(after)
        snapshot = cr._snapshot_write_target(params, "", str(path))
    elif block is not None:
        path.write_bytes(after)
        snapshot = cr._snapshot_write_target(params, block, str(path))
    else:
        path.write_bytes(before)
        snapshot = cr._snapshot_write_target(params, None, str(path))
        path.write_bytes(after)
    assert snapshot is not None
    # As the tool-call handler does: a side past the cut is also stored whole.
    snapshot = cr._snapshot_before_blob(snapshot, params, block)
    cr._record_turn_snapshot(slot, snapshot, "writer")
    return slot


def _entry(path: Path, before: bytes | None, after: bytes, block: str | None = None) -> dict:
    """The stored entry of that turn, from the worker half of the flush."""
    slot = _slot_for(path, before, after, block)
    meta, _demoted, _dropped = cr._read_and_prepare_file_changes(list(slot._file_changes), False)
    (entry,) = meta["file_changes"]
    return {key: value for key, value in entry.items() if key != "path"}


def _as_read(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


# ── the entry of a wide file is the entry of its UTF-8 copy ──────────────────


@pytest.mark.parametrize("codec", _WIDE)
@pytest.mark.parametrize("marked", [False, True], ids=["no-mark", "mark"])
@pytest.mark.parametrize("kind", sorted(_FILLERS))
@pytest.mark.parametrize("place", ["before", "between", "after"])
def test_a_wide_file_is_stored_as_its_utf8_copy_is(
    short_tmp_dir: Path, codec: str, marked: bool, kind: str, place: str
) -> None:
    before, after = _texts(_FILLERS[kind], place)
    mark, utf8_mark = (_MARKS[codec], _MARKS["utf-8"]) if marked else (b"", b"")
    target = short_tmp_dir / "settings.txt"
    wide = _entry(target, mark + before.encode(codec), mark + after.encode(codec))
    utf8 = _entry(target, utf8_mark + before.encode(), utf8_mark + after.encode())
    for key in _KEYS:
        assert key not in utf8["before"] + utf8["after"], "the UTF-8 copy masks every key"
    assert wide == utf8


@pytest.mark.parametrize("codec", _WIDE)
def test_a_wide_file_with_crlf_line_ends_is_stored_as_its_utf8_copy_is(
    short_tmp_dir: Path, codec: str
) -> None:
    before, after = (text.replace("\n", "\r\n") for text in _texts(_FILLERS["hangul"], "between"))
    target = short_tmp_dir / "settings.txt"
    wide = _entry(target, _MARKS[codec] + before.encode(codec), _MARKS[codec] + after.encode(codec))
    utf8 = _entry(target, _MARKS["utf-8"] + before.encode(), _MARKS["utf-8"] + after.encode())
    assert wide == utf8
    assert wide["after"].count("[REDACTED") == 3


@pytest.mark.parametrize("codec", _WIDE)
@pytest.mark.parametrize("kind", sorted(_FILLERS))
def test_a_wide_file_with_nothing_to_mask_is_stored_as_read(
    short_tmp_dir: Path, codec: str, kind: str
) -> None:
    before = f"# notes {_FILLERS[kind]}\r\nname = demo\r\n".encode(codec)
    after = before + "added = 1\r\n".encode(codec)
    entry = _entry(short_tmp_dir / "notes.txt", _MARKS[codec] + before, _MARKS[codec] + after)
    assert entry["before"] == _as_read(_MARKS[codec] + before)
    assert entry["after"] == _as_read(_MARKS[codec] + after)
    assert "content_omitted" not in entry


def test_a_utf8_read_keeps_no_bytes_and_a_read_that_may_be_wide_text_keeps_its_own(
    short_tmp_dir: Path,
) -> None:
    target = short_tmp_dir / "f.txt"
    target.write_bytes(b"plain text\n")
    assert cr._safe_read_snapshot(str(target)).raw is None
    wide = "plain text\n".encode("utf-16-le")
    target.write_bytes(wide)
    assert cr._safe_read_snapshot(str(target)).raw == wide
    assert cr._safe_read_file_text(str(target), whole=True).raw == wide
    no_nul = "\u4e2d\u6587\n".encode("utf-16-le")  # wide text with no ASCII in it
    assert b"\x00" not in no_nul[:4]
    target.write_bytes(no_nul[:4])
    assert cr._safe_read_snapshot(str(target)).raw == no_nul[:4]
    target.write_bytes("a replacement character, \ufffd, in UTF-8\n".encode("utf-8"))
    assert cr._safe_read_snapshot(str(target)).raw is None


def test_a_side_with_no_nul_in_it_is_read_the_way_the_other_side_is(short_tmp_dir: Path) -> None:
    """Two sides are one file: a before of CJK text alone has no NUL to find it by."""
    before = "\u4e2d\u6587\u8bed\u5bc6\u94a5".encode("utf-16-le")
    assert b"\x00" not in before
    after = before + f"\nk = {_KEY_A}\n".encode("utf-16-le")
    entry = _entry(short_tmp_dir / "cjk.txt", before, after)
    assert entry["before"] == "\u4e2d\u6587\u8bed\u5bc6\u94a5"
    assert entry["after"] == "\u4e2d\u6587\u8bed\u5bc6\u94a5\nk = [REDACTED: credential]\n"


# ── what cannot be stored without what the pass masks loses its content ──────


def _assert_no_content(entry: dict) -> None:
    assert entry["before"] == "" and entry["after"] == ""
    assert entry["content_omitted"] is True and entry["truncated"] is True
    assert entry["omitted_reason"] == "wide_text"
    assert "excerpt" not in entry and "snapshot_limit_chars" not in entry


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
def test_a_utf8_key_beside_a_wide_key_leaves_no_content(short_tmp_dir: Path, codec: str) -> None:
    after = f"a = {_KEY_A}\n".encode() + f"b = {_KEY_B}\n".encode(codec)
    _assert_no_content(_entry(short_tmp_dir / "mixed.txt", None, after))


@pytest.mark.parametrize("codec", _WIDE)
def test_two_wide_keys_no_one_reading_holds_are_not_given_back(
    short_tmp_dir: Path, codec: str
) -> None:
    """One stray byte puts the second key at another offset: in UTF-16 it reads
    as other characters that still spell it, in UTF-32 as no character at all."""
    after = f"a = {_KEY_A}\n".encode(codec) + b"z" + f"b = {_KEY_B}\n".encode(codec)
    entry = _entry(short_tmp_dir / "shifted.txt", None, after)
    if codec.startswith("utf-16"):
        _assert_no_content(entry)
    assert not any(_got_back(entry["after"], key) for key in _KEYS)


@pytest.mark.parametrize("codec", _WIDE)
def test_a_content_block_before_with_replaced_characters_gives_no_key_back(
    short_tmp_dir: Path, codec: str
) -> None:
    """A content block's text has no bytes behind it: where a character was
    replaced, the text after it reads at another offset."""
    before, after = _texts(_FILLERS["hangul"], "between")
    entry = _entry(
        short_tmp_dir / "block.txt",
        before.encode(codec),
        after.encode(codec),
        block=_as_read(before.encode(codec)),
    )
    for side in ("before", "after"):
        assert not any(_got_back(entry[side], key) for key in _KEYS)


@pytest.fixture()
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "file-snapshots"
    monkeypatch.setattr(blob_store, "store_dir", lambda: root)
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: 256 * 1024 * 1024)
    yield root
    assert blob_store.wait_idle(60)


_LINE = "value = some ordinary words on a line, number 12345\n"


def test_windows_of_a_large_wide_file_that_hold_a_key_leave_no_content(
    store: Path, short_tmp_dir: Path
) -> None:
    """The windows around a large file's edit are cut from the text as read."""
    body = _LINE * 3000 + f"a = {_KEY_A}\n"
    entry = _entry(
        short_tmp_dir / "large.txt",
        body.encode("utf-16-le"),
        (body + "added = 1\n").encode("utf-16-le"),
    )
    _assert_no_content(entry)
    assert entry["before_blob"] and entry["after_blob"], "the stored whole sides stay named"


def test_wide_text_that_reads_as_utf8_is_read_the_way_the_file_it_starts_is(
    short_tmp_dir: Path,
) -> None:
    """Kana alone in UTF-16 is ASCII bytes: the before keeps none, and is the after's start."""
    before = "\u304b\u306a".encode("utf-16-le")
    assert before.decode("utf-8") == "K0j0"
    after = before + f"\nk = {_KEY_A}\n".encode("utf-16-le")
    entry = _entry(short_tmp_dir / "kana.txt", before, after)
    assert entry["before"] == "\u304b\u306a"
    assert entry["after"] == "\u304b\u306a\nk = [REDACTED: credential]\n"


@pytest.mark.parametrize(
    "before",
    [b"error: \xef\xbf\xbd\n", b"K0j0 is a name\n", b"k", b"caf\xe9 se\xf1or\n"],
    ids=["replacement-character", "ascii", "one-byte", "latin-1"],
)
def test_a_side_that_is_not_the_wide_files_start_stays_as_read(
    short_tmp_dir: Path, before: bytes
) -> None:
    """UTF-8 text, a replacement character the file itself holds and Latin-1 text
    have no wide run and are not the first bytes of the wide after."""
    after = f"k = {_KEY_A}\n".encode("utf-16-le")
    entry = _entry(short_tmp_dir / "converted.txt", before, after)
    assert entry["before"] == _as_read(before)
    assert entry["after"] == "k = [REDACTED: credential]\n"


def _block() -> str:
    """A synthetic private-key block: the pass masks it only with both delimiters in view."""
    name = "RSA PRIVATE " + "KEY-----"
    body = "\n".join(synth(64, seed=70 + line) for line in range(40))
    return f"-----BEGIN {name}\n{body}\n-----END {name}\n"


def test_windows_cut_inside_a_block_the_pass_sees_only_whole_leave_no_content(
    store: Path, short_tmp_dir: Path
) -> None:
    """The edit is 30 lines into the block: its window starts below the BEGIN line."""
    block = _block()
    assert redact(block) != block
    lines = block.split("\n")
    edited = "\n".join([*lines[:30], synth(64, seed=199), *lines[31:]])
    assert redact("\n".join(edited.split("\n")[9:])) == "\n".join(edited.split("\n")[9:])
    entry = _entry(
        short_tmp_dir / "block.txt",
        (_LINE * 4000 + block + _LINE * 100).encode("utf-16-le"),
        (_LINE * 4000 + edited + _LINE * 100).encode("utf-16-le"),
    )
    _assert_no_content(entry)


def test_windows_of_a_large_wide_file_with_nothing_to_mask_are_stored_as_read(
    store: Path, short_tmp_dir: Path
) -> None:
    body = _LINE * 4000
    path, before, after = short_tmp_dir / "plain.txt", body, body + "added = 1\n"
    wide = _entry(path, before.encode("utf-16-le"), after.encode("utf-16-le"))
    assert wide["excerpt"] is True and "content_omitted" not in wide
    assert "\x00" in wide["after"] and "a\x00d\x00d\x00e\x00d" in wide["after"]


def _drop_after_bytes(reads: dict, _held: list, key: str) -> None:
    """As ``_hold_after_bytes`` does to a read once later reads pass the turn's bound."""
    snapshot, whole = reads[key]
    reads[key] = (snapshot._replace(raw=None), whole)


def test_windows_whose_read_lost_its_bytes_are_checked_against_the_file_read_again(
    store: Path, short_tmp_dir: Path
) -> None:
    """The whole after is what is checked. Here the windows are cut from a pair
    without the key the turn added, as if the pass needed more than a window holds."""
    body = _LINE * 4000

    def drop_and_cut_elsewhere(reads: dict, held: list, key: str) -> None:
        snapshot, _whole = reads[key]
        reads[key] = (
            snapshot._replace(raw=None),
            (_as_read(wide(body)), _as_read(wide(body + "added = 1\n"))),
        )

    def wide(text: str) -> bytes:
        return text.encode("utf-16-le")

    with patch.object(cr, "_hold_after_bytes", drop_and_cut_elsewhere):
        entry = _entry(
            short_tmp_dir / "large.txt",
            wide(body),
            wide(f"a = {_KEY_A}\n" + body + "added = 1\n"),
        )
    _assert_no_content(entry)


def test_a_later_revision_of_the_file_does_not_decide_an_earlier_turns_windows(
    store: Path, short_tmp_dir: Path
) -> None:
    target = short_tmp_dir / "large.txt"
    body = _LINE * 4000

    def drop_and_change(reads: dict, held: list, key: str) -> None:
        _drop_after_bytes(reads, held, key)
        # A save after the turn-end read: the key is in no revision the turn saw.
        target.write_bytes((f"a = {_KEY_A}\n" + body).encode("utf-16-le"))

    with patch.object(cr, "_hold_after_bytes", drop_and_change):
        entry = _entry(target, body.encode("utf-16-le"), (body + "added = 1\n").encode("utf-16-le"))
    assert entry["excerpt"] is True and "content_omitted" not in entry


def test_windows_whose_read_lost_its_bytes_are_still_checked_when_the_file_changed(
    store: Path, short_tmp_dir: Path
) -> None:
    """The window holds the key the turn added; a later save took it out of the file."""
    target = short_tmp_dir / "large.txt"
    body = _LINE * 4000

    def drop_and_change(reads: dict, held: list, key: str) -> None:
        _drop_after_bytes(reads, held, key)
        target.write_bytes(body.encode("utf-16-le"))

    with patch.object(cr, "_hold_after_bytes", drop_and_change):
        entry = _entry(
            target, body.encode("utf-16-le"), (body + f"a = {_KEY_A}\n").encode("utf-16-le")
        )
    _assert_no_content(entry)


def test_windows_whose_read_lost_its_bytes_are_stored_as_read_with_nothing_to_mask(
    store: Path, short_tmp_dir: Path
) -> None:
    body = _LINE * 4000
    with patch.object(cr, "_hold_after_bytes", _drop_after_bytes):
        entry = _entry(
            short_tmp_dir / "plain.txt",
            body.encode("utf-16-le"),
            (body + "added = 1\n").encode("utf-16-le"),
        )
    assert entry["excerpt"] is True and "content_omitted" not in entry
    assert "a\x00d\x00d\x00e\x00d" in entry["after"]


def test_an_edit_that_closes_a_block_leaves_no_content_when_its_read_lost_its_bytes(
    store: Path, short_tmp_dir: Path
) -> None:
    """The pass masks a block from its BEGIN line on, and the whole before holds that line."""
    block = _block()
    open_block = block[: block.index("-----END")]
    with patch.object(cr, "_hold_after_bytes", _drop_after_bytes):
        entry = _entry(
            short_tmp_dir / "closed.txt",
            (_LINE * 4000 + open_block + _LINE * 100).encode("utf-16-le"),
            (_LINE * 4000 + block + _LINE * 100).encode("utf-16-le"),
        )
    _assert_no_content(entry)


def test_a_large_wide_file_a_turn_left_unchanged_stays_a_no_change_entry(
    store: Path, short_tmp_dir: Path
) -> None:
    """Whole sides proven equal store no text: there is nothing to read or to flag."""
    raw = (f"a = {_KEY_A}\n" + _LINE * 4000).encode("utf-16-le")
    entry = _entry(short_tmp_dir / "same.txt", raw, raw)
    assert entry["before"] == "" and entry["after"] == ""
    assert not entry.get("truncated") and "content_omitted" not in entry
    assert "omitted_reason" not in entry


def test_a_cut_side_of_a_large_wide_file_is_masked_and_keeps_its_marker(
    store: Path, short_tmp_dir: Path
) -> None:
    body = f"a = {_KEY_A}\n" + _LINE * 12000  # past the whole-read bound: both sides are cut
    target = short_tmp_dir / "larger.txt"
    slot = _ChatSlot("wide-text")
    target.write_bytes((body + "added = 1\n").encode("utf-16-le"))
    params = {"command": "insert", "path": str(target), "insertLine": 1, "content": "x"}
    snapshot = cr._snapshot_write_target(params, "x", str(target))
    cr._record_turn_snapshot(slot, snapshot, "writer")
    meta, _demoted, _dropped = cr._read_and_prepare_file_changes(list(slot._file_changes), False)
    (entry,) = meta["file_changes"]
    assert entry["truncated"] is True
    assert entry["after"].startswith("a = [REDACTED")
    assert entry["after"].endswith(cr._SNAPSHOT_TRUNCATION_MARKER)
    assert "\x00" not in entry["after"] and not _got_back(entry["after"], _KEY_A)


# ── the bytes a turn keeps are bounded ───────────────────────────────────────


def test_the_before_bytes_a_turn_keeps_are_bounded_newest_first(
    short_tmp_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wide = ("x" * 400).encode("utf-16-le")  # 800 bytes a file
    monkeypatch.setattr(cr, "_MAX_TURN_FULL_CONTENT_CHARS", 2000)
    slot = _ChatSlot("wide-text")
    for index in range(4):
        target = short_tmp_dir / f"f{index}.txt"
        target.write_bytes(wide)
        snapshot = cr._snapshot_write_target({"command": "create", "path": str(target)}, None)
        cr._record_turn_snapshot(slot, snapshot, f"writer-{index}")
    assert ["content_raw" in held for held in slot._file_changes] == [False, False, True, True]


def test_the_after_bytes_a_flush_keeps_are_dropped_as_it_reads(
    short_tmp_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wide = ("x" * 400).encode("utf-16-le")
    monkeypatch.setattr(cr, "_MAX_TURN_FULL_CONTENT_CHARS", 2000)
    changes = []
    for index in range(4):
        target = short_tmp_dir / f"f{index}.txt"
        target.write_bytes(wide)
        changes.append({"path": str(target), "canonical_path": str(target), "content": ""})
    held: list[int] = []
    real = cr._hold_after_bytes

    def hold(reads: dict, order: list, key: str) -> None:
        real(reads, order, key)
        held.append(sum(len(after.raw or b"") for after, _ in reads.values() if after))

    with patch.object(cr, "_hold_after_bytes", hold):
        result = cr._read_turn_afters(changes, False)
    assert len(held) == 4 and max(held) <= 2000, "past the bound the oldest read drops its bytes"
    assert [after.raw is not None for after, _ in result.values()] == [False, False, True, True]


# ── a wait that ends while wide text is being read attaches what is ready ────


class _HeldWideRead:
    """``_read_wide_entry`` parked on its *park_on*-th call until a loop task releases it."""

    def __init__(self, park_on: int = 1) -> None:
        self._real = cr._read_wide_entry
        self._park_on = park_on
        self._calls = 0
        self.release = threading.Event()
        self._started: concurrent.futures.Future[None] = concurrent.futures.Future()

    def __call__(self, *args: object) -> dict:
        self._calls += 1
        if self._calls == self._park_on:
            self._started.set_result(None)
            self.release.wait(_LOST_RUN_CEILING_SECS)
        return self._real(*args)

    async def wait_started(self) -> None:
        try:
            await asyncio.wait_for(asyncio.wrap_future(self._started), _LOST_RUN_CEILING_SECS)
        except TimeoutError:
            raise AssertionError("the wide read was never started") from None


def _keyed_slot(short_tmp_dir: Path, files: int = 1) -> tuple[_ChatSlot, list[bytes]]:
    """A slot whose turn wrote *files* new UTF-16 files, each holding a key."""
    slot = _ChatSlot("wide-text-flush")
    slot.append("assistant", "done.", "msg msg-a", broadcast=False)
    written = []
    for index in range(files):
        target = short_tmp_dir / f"keyed-{index}.txt"
        raw = f"# \uace0 \ub8e4\nk{index} = {github_classic(seed=60 + index)}\n".encode("utf-16-le")
        target.write_bytes(raw)
        snapshot = cr._snapshot_write_target({"command": "create", "path": str(target)}, "")
        cr._record_turn_snapshot(slot, snapshot, f"writer-{index}")
        written.append(raw)
    return slot, written


def _chips(slot: _ChatSlot) -> list[dict]:
    return slot.messages[-1]["meta"]["file_changes"]


@pytest.mark.asyncio
async def test_a_flush_that_ends_in_time_attaches_the_masked_entry(short_tmp_dir: Path) -> None:
    slot, _written = _keyed_slot(short_tmp_dir)
    await cr._flush_file_changes_off_loop(slot, turn_boundary=0, turn_start_mid="")
    (entry,) = _chips(slot)
    assert entry["after"] == "# \uace0 \ub8e4\nk0 = [REDACTED: credential]\n"


@pytest.mark.asyncio
async def test_the_deadline_during_a_wide_read_attaches_the_entries_as_read(
    short_tmp_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The reads, the redaction and the budget are done when wide text is read:
    a wait that ends there keeps the turn's chips, each entry as it was read."""
    held = _HeldWideRead()
    slot, (raw,) = _keyed_slot(short_tmp_dir)
    try:
        with (
            patch.object(cr, "_read_wide_entry", held),
            _SkippableLoopClock(asyncio.get_running_loop()) as clock,
            caplog.at_level("WARNING", logger=cr.logger.name),
        ):
            outer = asyncio.create_task(
                cr._flush_file_changes_off_loop(slot, turn_boundary=0, turn_start_mid="")
            )
            await held.wait_started()
            flush = slot._file_changes_flush
            assert flush is not None and not flush.done()
            clock.skip(cr._FILE_CHANGES_FLUSH_SECS + 1.0)
            await asyncio.wait_for(outer, _LOST_RUN_CEILING_SECS)
            attached = copy.deepcopy(_chips(slot))
            held.release.set()
            await _await_abandoned_flush(flush)
    finally:
        held.release.set()
    (entry,) = attached
    assert entry["after"] == _as_read(raw)
    assert "content_omitted" not in entry
    # The worker finished its entry after the attach: what was attached is unchanged,
    # and its late result is not attached over it.
    assert _chips(slot) == attached
    assert slot._file_changes == [] and slot._file_changes_flush is None and slot._dirty is True
    warnings = [record.getMessage() for record in caplog.records]
    assert not any("without its file-change chips" in message for message in warnings)
    (told,) = [message for message in warnings if "wide text" in message]
    assert slot.key in told
    assert str(short_tmp_dir) not in told and "keyed-0" not in told and "ghp_" not in told


@pytest.mark.asyncio
async def test_a_cut_keeps_the_entries_already_read_masked(short_tmp_dir: Path) -> None:
    held = _HeldWideRead(park_on=2)
    slot, written = _keyed_slot(short_tmp_dir, files=2)
    try:
        with (
            patch.object(cr, "_read_wide_entry", held),
            _SkippableLoopClock(asyncio.get_running_loop()) as clock,
        ):
            outer = asyncio.create_task(
                cr._flush_file_changes_off_loop(slot, turn_boundary=0, turn_start_mid="")
            )
            await held.wait_started()
            flush = slot._file_changes_flush
            assert flush is not None
            clock.skip(cr._FILE_CHANGES_FLUSH_SECS + 1.0)
            await asyncio.wait_for(outer, _LOST_RUN_CEILING_SECS)
            attached = copy.deepcopy(_chips(slot))
            held.release.set()
            await _await_abandoned_flush(flush)
    finally:
        held.release.set()
    first, second = attached
    assert first["after"] == "# \uace0 \ub8e4\nk0 = [REDACTED: credential]\n"
    assert second["after"] == _as_read(written[1])
    assert _chips(slot) == attached


@pytest.mark.asyncio
async def test_a_cancel_during_a_wide_read_attaches_the_entries_and_is_re_raised(
    short_tmp_dir: Path,
) -> None:
    """A Stop that lands while only wide text is still being read is not deferred:
    the chips are attached at once, as read, and the cancellation goes on."""
    held = _HeldWideRead()
    slot, (raw,) = _keyed_slot(short_tmp_dir)
    try:
        with patch.object(cr, "_read_wide_entry", held):
            task = asyncio.create_task(
                cr._flush_file_changes_off_loop(slot, turn_boundary=0, turn_start_mid="")
            )
            await held.wait_started()
            flush = slot._file_changes_flush
            assert flush is not None
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, _LOST_RUN_CEILING_SECS)
            assert not flush.done(), "the cancel waited for the wide read"
            attached = copy.deepcopy(_chips(slot))
            held.release.set()
            await _await_abandoned_flush(flush)
    finally:
        held.release.set()
    (entry,) = attached
    assert entry["after"] == _as_read(raw)
    assert _chips(slot) == attached
    assert slot._file_changes == [] and slot._file_changes_flush is None


@pytest.mark.asyncio
async def test_a_close_during_a_wide_read_finds_the_chips_on_the_row(short_tmp_dir: Path) -> None:
    """``_close_slot`` cancels the turn, then drains the flush before it archives."""
    held = _HeldWideRead()
    slot, (raw,) = _keyed_slot(short_tmp_dir)
    try:
        with patch.object(cr, "_read_wide_entry", held):
            turn = asyncio.create_task(
                cr._flush_file_changes_off_loop(slot, turn_boundary=0, turn_start_mid="")
            )
            await held.wait_started()
            flush = slot._file_changes_flush
            assert flush is not None
            turn.cancel()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            await _drain_file_changes_flush(slot)
            # The archive that follows the drain reads the row here.
            (entry,) = copy.deepcopy(_chips(slot))
            with pytest.raises(asyncio.CancelledError):
                await turn
            held.release.set()
            await _await_abandoned_flush(flush)
    finally:
        held.release.set()
    assert entry["after"] == _as_read(raw)
    assert _chips(slot) == [entry]


@pytest.mark.asyncio
async def test_a_stop_during_the_wide_read_of_a_turns_last_flush_ends_the_turn_with_its_chips(
    short_tmp_dir: Path,
) -> None:
    """The ``finally``'s flush is its first await. A Stop landing while it reads
    wide text does not wait for that read: the permit is released, the queue is
    handed off, and the chips are in the window as they were read."""
    target = short_tmp_dir / "keyed.txt"
    raw = f"k = {_KEY_A}\n".encode("utf-16-le")
    target.write_bytes(raw)
    held = _HeldWideRead()
    stalls: list[str] = []

    async def stop_mid_wide_read(ctx: TurnContext) -> None:
        await held.wait_started()
        ctx.slot.task.cancel()
        # The worker stays parked until the flush has stopped waiting for it, so a
        # flush that deferred the Stop would stall here and say so.
        give_up_at = time.monotonic() + _LOST_RUN_CEILING_SECS
        while getattr(ctx.slot, "_file_changes_flush", None) is not None:
            if time.monotonic() >= give_up_at:
                stalls.append("the flush waited for the wide read after the Stop")
                break
            await asyncio.sleep(0)
        held.release.set()

    def setup(ctx: TurnContext) -> None:
        ctx.slot.queue_insert(0, "next please")
        asyncio.get_running_loop().create_task(stop_mid_wide_read(ctx))

    events = [
        AcpEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id="call-w",
            tool_name="fs_write",
            tool_kind="edit",
            title="Write",
            raw_tool_params={"command": "create", "path": str(target)},
            diff_old_text="",
            diff_path=str(target),
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="call-w",
            tool_output="ok",
            tool_final=True,
            tool_status="completed",
        ),
        Raise(RuntimeError("boom")),
    ]
    seeded = [("user", "earlier"), ("assistant", "earlier answer")]
    try:
        with patch.object(cr, "_read_wide_entry", held):
            record = await run_turn(
                TurnScript(events=events, setup=setup), slot=SlotSpec(rows=seeded)
            )
    finally:
        held.release.set()

    assert not stalls, stalls[0]
    assert [call for call in record.session_calls if call.name == "release"]
    [successor] = record.successors
    assert successor.args[0] == "next please"
    chips = [
        row["meta"]["file_changes"]
        for row in record.window
        if row.get("role") == "assistant" and (row.get("meta") or {}).get("file_changes")
    ]
    assert chips and chips[-1][0]["after"] == _as_read(raw)
