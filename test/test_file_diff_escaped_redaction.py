"""A credential the view's own escaping or byte reading would hide is still masked.

The CSV cells view writes a newline inside a quoted field as the two characters
``\\n``, a workbook cell and an archive member's name are escaped the same way, and
the hex view reads bytes as Latin-1. Each would split or change a credential before
the pass after it runs. The owner's own view with a composed policy keeps that
policy's own patterns only, so the core detectors never refuse it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.file_diff import engine, formats_stream, wide_text
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import ALNUM, github_classic, synth
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")

#: Opaque: it matches no token shape, only the ``Authorization: Bearer`` context.
_TOKEN = "q7Zk2Lm9Xp4Rt8Vw3Ny6Hb1Cd5Fg0Js"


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
    f.write_bytes(data)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", "c")
    return f


def _served(s: dict) -> str:
    return repr(s) + repr(engine.hunks_page(s["diff_id"], 0, 50))


def test_a_csv_credential_across_a_newline_inside_a_quoted_field_is_masked(repo: Path) -> None:
    f = _commit(repo, "a.csv", b"id,note\n")
    f.write_text(f'id,note\n1,"Authorization: Bearer\n{_TOKEN}"\n', encoding="utf-8")

    s = engine.compute(engine.DiffRequest(path=str(f), view="cells", redactor=redact))

    assert s.get("reason") is None and s["view"] == "cells", s
    assert s["redacted"] is True
    assert _TOKEN not in _served(s)


def test_a_notebook_row_value_is_masked_before_it_is_quoted(repo: Path) -> None:
    """Quoted, a tab reads ``\\t``: the pass after it does not read the credential."""
    held = f"password:\t{_TOKEN}"
    assert _TOKEN in redact(json.dumps(held)) and _TOKEN not in redact(held)
    outputs = [
        {"output_type": "stream", "name": held, "text": "t"},
        {"output_type": "display_data", "data": {held: "v"}},
    ]
    cells = [
        {"cell_type": "markdown", "source": "x", "attachments": {"ev": {held: "v"}}},
        {"cell_type": held, "source": "run()", "outputs": outputs},
    ]
    f = _commit(repo, "n.ipynb", json.dumps({"nbformat": 4, "cells": []}).encode())
    f.write_text(json.dumps({"nbformat": 4, "cells": cells}), encoding="utf-8")

    s = engine.compute(engine.DiffRequest(path=str(f), view="cells_outputs", redactor=redact))

    assert s.get("reason") is None and s["redacted"] is True, s
    lines = engine.lines_page(s["diff_id"], "new", 1, 50)["lines"]
    assert _TOKEN not in _served(s) + repr(lines)
    assert len([line for line in lines if '"password:\\t[REDACTED' in line]) == 4, lines


@pytest.mark.parametrize("redactor", [None, redact], ids=["owner-view", "credential-pass"])
@pytest.mark.parametrize(
    "name, view, old, new",
    [
        # A Latin-1 file: e-acute becomes e-grave.
        ("a.txt", None, b"caf\xe9\nsame\n", b"caf\xe8\nsame\n"),
        # The byte, and the four characters that spell its escape.
        ("b.txt", None, b"caf\xe9\nsame\n", b"caf\\xe9\nsame\n"),
        ("c.csv", "cells", b"name,city\ncaf\xe9,x\n", b"name,city\ncaf\xe8,x\n"),
        ("d.csv", "cells", b'name,city\n"caf\xe9\nq",x\n', b'name,city\n"caf\xe8\nq",x\n'),
    ],
)
def test_two_sides_that_differ_only_in_a_byte_that_is_not_utf8_show_the_change(
    repo: Path, redactor, name, view, old, new
) -> None:
    f = _commit(repo, name, old)
    f.write_bytes(new)

    s = engine.compute(
        engine.DiffRequest(path=str(f), redactor=redactor, **({"view": view} if view else {}))
    )

    assert s.get("reason") is None and s["status"] == "modified", s
    assert s["stats"] == {"additions": 1, "deletions": 1, "hunks": 1}
    # No inline pair: the viewer would diff it from text in which both bytes read alike.
    assert s.get("small") is None
    page = engine.hunks_page(s["diff_id"], 0, 10)
    assert page is not None and len(page["hunks"]) == 1
    assert "\n-" in page["hunks"][0]["patch"] and "\n+" in page["hunks"][0]["patch"]


@pytest.mark.parametrize(
    "name, view, line",
    [
        ("a.txt", None, b"note \xe9%s end\n"),
        ("b.txt", None, b"\xe9password=%s\n"),
        ("c.txt", None, b"\xff\xfeAuthorization: Bearer %s\xe9\n"),
        ("d.csv", "cells", b"id,note\n1,\xe9%s\n"),
        ("e.csv", "cells", b'id,note\n1,"\xe9password=%s"\n'),
    ],
)
def test_a_credential_beside_a_byte_that_is_not_utf8_is_masked(
    repo: Path, name, view, line
) -> None:
    token = github_classic(seed=7)
    f = _commit(repo, name, b"old\n" if view is None else b"id,note\n")
    f.write_bytes(line % token.encode())
    args = {"view": view} if view else {}

    seen = engine.compute(engine.DiffRequest(path=str(f), redactor=None, **args))
    assert token in _served(seen)  # the owner's own view holds it: the case is live

    s = engine.compute(engine.DiffRequest(path=str(f), redactor=redact, **args))
    assert s.get("reason") is None and s["redacted"] is True, s
    assert token not in _served(s)
    assert "[REDACTED" in _served(s)


@pytest.mark.parametrize(
    "name, view, line",
    [
        ("a.log", None, b"GET https://shop.example/s?stra\xdfe+nr=%d 200\n"),
        ("b.csv", "cells", b"https://shop.example/s?stra\xdfe%%20nr=%d,200\n"),
    ],
)
def test_a_url_key_holding_a_byte_that_is_not_utf8_does_not_fail_the_credential_pass(
    repo: Path, name, view, line
) -> None:
    # A Latin-1 access log. The credential pass decodes a URL's keys; a key
    # holding such a byte must not make it give up on the whole side.
    filler = b"".join(b"line %d\n" % i for i in range(200))
    f = _commit(repo, name, filler + line % 5 + filler)
    f.write_bytes(filler + line % 6 + filler)

    s = engine.compute(
        engine.DiffRequest(path=str(f), redactor=redact, **({"view": view} if view else {}))
    )

    assert s.get("reason") is None and s["status"] == "modified", s
    assert s["stats"] == {"additions": 1, "deletions": 1, "hunks": 1}
    assert "redaction unavailable" not in _served(s)


def test_a_workbook_cell_holding_a_newline_credential_is_masked(repo: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active["A1"] = "x"
    f = repo / "a.xlsx"
    book.save(f)
    _git(repo, "add", "a.xlsx")
    _git(repo, "commit", "-m", "c")
    book.active["A1"] = f"Authorization: Bearer\n{_TOKEN}"
    book.save(f)

    s = engine.compute(engine.DiffRequest(path=str(f), view="cells", redactor=redact))

    assert s.get("reason") is None and s["view"] == "cells", s
    assert _TOKEN not in _served(s)


def test_a_hex_view_refuses_a_utf8_credential_the_byte_pass_cannot_read(repo: Path) -> None:
    head = b"\x00\x01\x02BIN" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    hidden = f"Authorization: Bea\u200brer {_TOKEN}".encode()
    f.write_bytes(head + hidden + b"\n")

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=redact))

    assert (s["status"], s.get("reason"), s.get("reason_detail")) == (
        "error",
        "unsupported",
        "wide_credential_detected",
    ), s


#: ``security.redaction._DECODED_TEXT_MAX``.
_BOUND = 256 * 1024
#: ASCII lines past the bound: one more than it holds, 64 bytes each.
_PAST_BOUND = (b"x" * 63 + b"\n") * (_BOUND // 64 + 1)
#: Binary bytes a hex view is chosen for, 48 of them: three whole dump rows.
_BIN = b"\x00\x01\x02BIN" + bytes(range(6, 48))


def _shared_line(seed: int) -> tuple[str, bytes]:
    """A token only the decoded reading masks: right after a JSON escape."""
    token = "hf_" + synth(34, ALNUM, seed)
    return token, b'{"out": "ok\\n' + token.encode() + b'"}\n'


def _changed(s: dict) -> list[str]:
    page = engine.hunks_page(s["diff_id"], 0, 50)
    assert page is not None
    lines = "\n".join(h["patch"] for h in page["hunks"]).splitlines()
    return [ln[1:] for ln in lines if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]


@pytest.mark.parametrize("grows", [True, False], ids=["working-copy-over", "base-over"])
@pytest.mark.parametrize("past", [True, False], ids=["one-side-over", "both-under"])
def test_a_line_both_sides_hold_reads_alike_on_both(repo: Path, grows: bool, past: bool) -> None:
    # One reading for both sides (``redact_stream.reading``): with either side over the
    # bound both read as written, as on main, and under it both read decoded and mask it.
    token, shared = _shared_line(6)
    short = b"head\n" + shared
    long = short + (_PAST_BOUND if past else b"tail\n")
    f = _commit(repo, "a.log", short if grows else long)
    f.write_bytes(long if grows else short)

    s = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))

    assert s.get("reason") is None and s["status"] == "modified", s
    assert set(_changed(s)) == ({"x" * 63} if past else {"tail"})
    assert past or token not in _served(s)


@pytest.mark.parametrize("grows", [True, False], ids=["working-copy-over", "base-over"])
@pytest.mark.parametrize("past", [True, False], ids=["one-side-over", "both-under"])
def test_a_hex_row_both_sides_hold_reads_alike_on_both(repo: Path, grows: bool, past: bool) -> None:
    # The byte pass, its vet and its read-back (of bytes outside ASCII) read both sides
    # alike, so the rows of the bytes both hold are no change (at most the shorter side's
    # last, partial row is): as written past the bound, masked on both under it.
    _token, shared = _shared_line(7)
    shared = "\u00e9".encode() * 8 + shared + b" " * (-len(shared) % 16)
    short = _BIN + shared  # whole rows: a later byte adds rows
    long = short + (_PAST_BOUND if past else b"tail\n")
    f = _commit(repo, "a.db", short if grows else long)
    f.write_bytes(long if grows else short)

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=redact))

    assert s.get("reason") is None and s["view"] == "hex", s
    assert s["stats"]["deletions" if grows else "additions"] <= 1, s["stats"]
    assert past or s["redacted_count"] > 0


@pytest.mark.parametrize("grows", [True, False], ids=["working-copy-over", "base-over"])
@pytest.mark.parametrize("past", [True, False], ids=["one-side-over", "both-under"])
def test_a_media_pair_is_vetted_in_one_reading(repo: Path, grows: bool, past: bool) -> None:
    # The media checks read both sides as their streams do, in the pool thread too: past
    # the bound as written, so a value only the decoded reading finds refuses neither side,
    # as on main; under it both read decoded and the pair is refused.
    _token, shared = _shared_line(8)
    short = _PNG + shared
    long = short + (_PAST_BOUND if past else b"tail\n")
    f = _commit(repo, "a.png", short if grows else long)
    f.write_bytes(long if grows else short)

    s = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))

    assert s["view"] == "media", s
    assert s.get("reason") == (None if past else "unsupported"), s


def test_the_pass_over_both_views_reads_both_as_written_when_one_is_past_the_bound(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A hex dump is about five times its bytes: both sides are under the bound, so the
    # byte pass reads both decoded, and one dump is past it, so the pass over the dumps
    # reads both as written (``redact_stream.reading``), within the dump's deadline.
    from kiro_crew.dashboard.file_diff import redact_stream
    from kiro_crew.security.redaction_structured.readings import JSON_READING

    seen: list[tuple[str, bool]] = []
    for fn in ("redact_bytes_file", "redact_file"):

        def recorded(*args: Any, _real: Any = getattr(redact_stream, fn), **kwargs: Any) -> Any:
            seen.append((_real.__name__, JSON_READING.get()))
            return _real(*args, **kwargs)

        monkeypatch.setattr(redact_stream, fn, recorded)
    f = _commit(repo, "a.db", _BIN * 16)
    f.write_bytes(_BIN * (_BOUND // 4 // len(_BIN)))

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=redact))

    assert s.get("reason") is None and s["view"] == "hex", s
    assert seen == [("redact_bytes_file", True)] * 2 + [("redact_file", False)] * 2


def test_a_side_over_the_decoded_bound_is_normalized_as_its_stream_reads(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A workbook's cells and an archive's names are masked while a side is normalized
    # (``formats_stream.Sink``): when one side is that long, as written only for both, as
    # their streams are read (``redact_stream.reading``), in the pool thread too.
    from kiro_crew.dashboard.file_diff import formats
    from kiro_crew.security.redaction_structured.readings import JSON_READING

    decoded: list[bool] = []
    normalize = formats.normalize_to_file

    def recorded(*args: Any, **kwargs: Any) -> Any:
        decoded.append(JSON_READING.get())
        return normalize(*args, **kwargs)

    monkeypatch.setattr(formats, "normalize_to_file", recorded)
    f = _commit(repo, "a.csv", b"a,b\nx,y\n")
    f.write_bytes(b"a,b\n" + b"x,z\n" * (_BOUND // 4 + 1))

    s = engine.compute(engine.DiffRequest(path=str(f), view="cells", redactor=redact))

    assert s.get("reason") is None and s["view"] == "cells", s
    assert decoded == [False, False]


_WIDE_CASES = [
    # (file name, view asked for, the old side as text, the new side as text)
    ("keys.txt", "text", "Authorization: token {old}\n", "Authorization: token {new}\n"),
    ("keys.csv", "cells", "name,value\nauth,token {old}\n", "name,value\nauth,token {new}\n"),
    ("keys.jsonl", "pretty", "Authorization: token {old}\n", "Authorization: token {new}\n"),
]


@pytest.mark.parametrize("name, view, old_text, new_text", _WIDE_CASES)
def test_a_text_view_refuses_a_side_saved_as_utf16_that_holds_a_credential(
    repo: Path, name: str, view: str, old_text: str, new_text: str
) -> None:
    # The file was UTF-16 at the last commit and is UTF-8 now. The kind comes
    # from the new side, so the view is text; the old side's characters sit
    # between NUL bytes, where the text pass matches nothing.
    old, new = github_classic(seed=931), github_classic(seed=932)
    f = _commit(repo, name, old_text.format(old=old).encode("utf-16-le"))
    f.write_bytes(new_text.format(new=new).encode())

    s = engine.compute(engine.DiffRequest(path=str(f), view=view, redactor=redact))

    assert (s["status"], s.get("reason"), s.get("reason_detail")) == (
        "error",
        "unsupported",
        "wide_credential_detected",
    ), s
    assert "small" not in s
    shown = repr(s).replace("\\x00", "")
    for i in range(len(old) - 8):
        assert old[i : i + 8] not in shown


_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(17)

#: A credential only its label gives away, with an invisible character inside
#: the label: the pass reads past the character in text it can decode.
_JOINED = f"Authorization: Bea\u200brer {_TOKEN}"
#: The same credential with an invisible character between every two characters,
#: so no two of its characters sit side by side.
_SPREAD = "\u200b".join(f"Authorization: Bearer {_TOKEN}")
_BASE = f"Authorization: Bearer {_TOKEN}"


def _full_width(text: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) if 0x21 <= ord(c) <= 0x7E else c for c in text)


#: Spellings the pass masks once decoded that hold no four ASCII characters in a
#: row: a control between every two characters (C1 ``NEL``, C0, ``DEL``), the
#: full-width forms NFKC folds onto ASCII, and a whole control string, payload
#: included, between every two characters (an OSC, a DCS and an APC string in
#: eight-bit form, an OSC and a DCS string in seven-bit form).
_SPELLINGS = {
    "one-joiner": _JOINED,
    "every-other": _SPREAD,
    "c1-every-other": "\u0085".join(_BASE),
    "c0-every-other": "\x01".join(_BASE),
    "del-every-other": "\x7f".join(_BASE),
    "full-width": _full_width(_BASE),
    "full-width-every-other": "\u200b".join(_full_width(_BASE)),
    "osc8-every-other": "\x9d0;\u4e2d\x07".join(_BASE),
    "dcs8-every-other": "\x90\u4e2d\x9c".join(_BASE),
    "apc8-every-other": "\x9f\u00e9\x9c".join(_BASE),
    "osc7-every-other": "\x1b]\u4e2d\x07".join(_BASE),
    "dcs7-bel-every-other": "\x1bP\u4e2d\x07".join(_BASE),
}
_WIDE_CODECS = ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"]


@pytest.mark.parametrize("spelling", sorted(_SPELLINGS))
def test_every_wide_spelling_is_one_the_pass_masks_once_decoded(spelling: str) -> None:
    # Each case below is a leak only because the decoded text is masked.
    assert redact(_SPELLINGS[spelling]) != _SPELLINGS[spelling]


def test_the_wide_run_sets_are_what_the_credential_pass_reads() -> None:
    import unicodedata

    from kiro_crew.default_ignorable import DEFAULT_IGNORABLE

    shown = set(wide_text.read_as_ascii())
    past = set(wide_text.read_past())
    assert {9, 10, 13, *range(0x20, 0x7F), *range(0xFF01, 0xFF5F), 0x3000, 0xA0} <= shown
    for cp in (*range(0x80), *range(0x80, 0xA0), 0x7F, *DEFAULT_IGNORABLE):
        if cp in (9, 10, 13) or not 0 <= cp <= 0x10FFFF:
            continue
        if unicodedata.category(chr(cp)) in ("Cc", "Cf") or cp in DEFAULT_IGNORABLE:
            assert cp in past, hex(cp)
    assert not shown & past


def test_every_character_a_control_reader_drops_alone_is_in_the_run_sets() -> None:
    from kiro_crew.terminal_safe import CONTROL_RUN_RE

    known = set(wide_text.read_as_ascii()) | set(wide_text.read_past())
    dropped = {cp for cp in range(0x110000) if CONTROL_RUN_RE.fullmatch(chr(cp))}
    assert dropped and dropped <= known


#: What a text hiding a credential from a wide search is built of: characters the
#: pass reads as ASCII, the starts and ends of control codes, a struck-out
#: character's backspace, payload the pass reads as nothing, and line ends.
_PIECES = (
    *"AbZ09:= ",
    "\uff21",
    "\uff42",
    "\u4e2d",
    "\u00e9",
    "\u200b",
    "\x1b",
    "\x1b]",
    "\x1bP",
    "\x1b[",
    "\x1b\\",
    "\x9d",
    "\x90",
    "\x9b",
    "\x9f",
    "\x9c",
    "\x07",
    "\x08",
    "\x18",
    "\x01",
    "\x7f",
    "\x85",
    "\n",
    "\t",
)


def test_a_wide_reading_is_given_whenever_a_control_reader_leaves_a_run() -> None:
    # The rule itself, not a spelling of it: discovery may give a reading the
    # readers would not, never the other way round.
    import random

    rng = random.Random(49067)
    missed = []
    held = 0
    for _ in range(3000):
        text = "".join(rng.choice(_PIECES) for _ in range(rng.randint(4, 40)))
        if not wide_text.left_by_a_control_reader(text):
            continue
        held += 1
        lead = b"\xff" * rng.choice((0, 1, 4))
        for codec in _WIDE_CODECS:
            if not list(wide_text.readings(lead + text.encode(codec))):
                missed.append((codec, text))
    assert held > 500
    assert missed == []


def _shown(s: dict) -> str:
    """Everything the summary and its first pages serve, with the NUL bytes dropped."""
    served = repr(s)
    if s.get("diff_id") and s.get("reason") is None:
        served += repr(engine.hunks_page(s["diff_id"], 0, 50))
    return served.replace("\\x00", "")


@pytest.mark.parametrize("spelling", sorted(_SPELLINGS))
@pytest.mark.parametrize("codec", _WIDE_CODECS)
@pytest.mark.parametrize("wide_side", ["old", "new"])
def test_a_text_view_refuses_a_wide_side_whose_credential_holds_an_invisible_character(
    repo: Path, codec: str, wide_side: str, spelling: str
) -> None:
    # The wide text sits past the first 8 KiB, so the kind stays text whichever
    # side holds it. A detector that lifts each ASCII run alone sees `Bea` and
    # `rer <token>` apart and matches neither.
    lead = "".join(f"line {i}\n" for i in range(1200)).encode()
    assert len(lead) > 8192
    wide = lead + (_SPELLINGS[spelling] + "\n").encode(codec)
    plain = lead + b"Authorization: rotated\n"
    f = _commit(repo, "keys.txt", wide if wide_side == "old" else plain)
    f.write_bytes(plain if wide_side == "old" else wide)

    s = engine.compute(engine.DiffRequest(path=str(f), view="text", redactor=redact))

    assert (s["status"], s.get("reason"), s.get("reason_detail")) == (
        "error",
        "unsupported",
        "wide_credential_detected",
    ), s
    assert _TOKEN not in _shown(s)


@pytest.mark.parametrize("spelling", sorted(_SPELLINGS))
@pytest.mark.parametrize("codec", _WIDE_CODECS)
def test_a_hex_view_refuses_a_wide_credential_that_holds_an_invisible_character(
    repo: Path, codec: str, spelling: str
) -> None:
    head = b"\x00\x01\x02BIN" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    f.write_bytes(head + _SPELLINGS[spelling].encode(codec) + b"\n")

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=redact))

    assert (s["status"], s.get("reason"), s.get("reason_detail")) == (
        "error",
        "unsupported",
        "wide_credential_detected",
    ), s


@pytest.mark.parametrize("spelling", sorted(_SPELLINGS))
@pytest.mark.parametrize("codec", _WIDE_CODECS)
def test_a_media_side_holding_such_a_wide_credential_is_not_served(
    repo: Path, codec: str, spelling: str
) -> None:
    f = _commit(repo, "a.png", _PNG)
    # A newline first, so the label starts a line whatever byte the chunk name ends in.
    f.write_bytes(
        _PNG
        + b"tEXtComment\x00"
        + ("\n" + _SPELLINGS[spelling]).encode(codec)
        + b"\x00\x00\x00\x00"
    )

    s = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))

    assert (s["status"], s.get("reason"), s.get("reason_detail")) == (
        "error",
        "unsupported",
        "media_credential_detected",
    ), s
    assert engine.media_side(s["diff_id"], "new") is None


def test_a_wide_run_is_read_from_where_it_starts() -> None:
    # An odd offset: the reading starts at the run, not at the window.
    window = b"\xff" + "key: value".encode("utf-16-le") + b"\xff\xfe\xfd"
    assert any("key: value" in text for text in wide_text.readings(window))
    assert list(wide_text.readings(b"plain text, and \x00 one NUL")) == []


#: Spellings a step edge cuts: the padding between two characters is wider than
#: the byte overlap, and in UTF-16 its bytes (``0b 20`` for U+200B, ``20 20`` for
#: the dagger in an OSC payload) are bytes that end a run of characters.
_PADDED = {
    "invisible-padding": ("\u200b" * 200).join(_BASE),
    "osc-payload-padding": ("\x9d" + "\u2020" * 200 + "\x07").join(_BASE),
}
_STEP = 64 * 1024


def _across_the_edge(lead: bytes, wide: bytes, cut: int) -> bytes:
    """*lead*, padded so the step edge falls *cut* bytes into *wide*, then *wide* and a tail."""
    pad = _STEP - len(lead) - cut
    assert pad > 0 and len(wide) < _STEP
    return lead + b" " * pad + wide + b" \n" * 32


@pytest.mark.parametrize("spelling", sorted(_PADDED))
@pytest.mark.parametrize("codec", _WIDE_CODECS)
def test_wide_text_across_a_step_edge_is_read_whole_wherever_the_edge_falls(
    codec: str, spelling: str
) -> None:
    wide = ("\n" + _PADDED[spelling] + "\n").encode(codec)
    assert len(wide) > 8 * 1024  # wider than the byte overlap
    for cut in range(1, len(wide), max(1, len(wide) // 13)):
        data = b" " * (_STEP - cut) + wide + b" " * 64
        scan = wide_text.Scan()
        steps = [data[i : i + _STEP] for i in range(0, len(data), _STEP)]
        read = [text for step in steps for text in scan.step(step)]
        assert any(redact(text) != text for text in read), (cut, len(read))


#: A credential the pass masks whose only run of four ASCII characters is short:
#: an edge after ``ssh`` leaves three on one side and ``://`` on the other.
_SPLIT_RUN = "\u4e2d" * 64 + "ssh://\u7528\u6237:\u5bc6\u7801\u79d8\u5bc6\u5bc6\u7801@\u4e3b\u673a"


@pytest.mark.parametrize("codec", _WIDE_CODECS)
def test_a_discovery_run_the_step_edge_splits_is_still_found(codec: str) -> None:
    assert redact(_SPLIT_RUN) != _SPLIT_RUN
    wide = _SPLIT_RUN.encode(codec)
    unit = 2 if codec.startswith("utf-16") else 4
    for cut in range(unit, len(wide), unit):
        data = "\u4e2d".encode(codec) * ((_STEP - cut) // unit) + wide + "\u4e2d".encode(codec) * 8
        scan = wide_text.Scan()
        steps = [data[i : i + _STEP] for i in range(0, len(data), _STEP)]
        read = [text for step in steps for text in scan.step(step)]
        assert any(redact(text) != text for text in read), cut


@pytest.mark.parametrize("codec", _WIDE_CODECS)
@pytest.mark.parametrize("view", ["text", "hex", "media"])
def test_a_view_refuses_a_wide_credential_whose_only_run_the_step_edge_splits(
    repo: Path, monkeypatch: pytest.MonkeyPatch, codec: str, view: str
) -> None:
    monkeypatch.setattr(engine, "_MEDIA_SCAN_CHUNK", _STEP)
    wide = _SPLIT_RUN.encode(codec)
    unit = 2 if codec.startswith("utf-16") else 4
    lead, name, old = {
        "text": (b"plain line\n" * 900, "keys.txt", b"plain line\n"),
        "hex": (b"\x00\x01\x02BIN" + bytes(range(7, 40)), "a.db", b"\x00\x01\x02BIN\n"),
        "media": (_PNG + b"tEXtComment\x00", "a.png", _PNG),
    }[view]
    # The edge falls right after `ssh`, with wide CJK filling the step up to it.
    before = len(_SPLIT_RUN.split("ssh")[0].encode(codec)) + 3 * unit
    filler = _STEP - len(lead) - before
    f = _commit(repo, name, old)
    f.write_bytes(
        lead + b"\x00" * (filler % unit) + "\u4e2d".encode(codec) * (filler // unit) + wide
    )
    args = {} if view == "media" else {"view": view}

    s = engine.compute(engine.DiffRequest(path=str(f), redactor=redact, **args))

    detail = "media_credential_detected" if view == "media" else "wide_credential_detected"
    assert (s["status"], s.get("reason"), s.get("reason_detail")) == (
        "error",
        "unsupported",
        detail,
    ), s


@pytest.mark.parametrize("spelling", sorted(_PADDED))
@pytest.mark.parametrize("codec", _WIDE_CODECS)
@pytest.mark.parametrize("view", ["text", "hex", "media"])
def test_a_view_refuses_a_wide_credential_that_lies_across_a_step_edge(
    repo: Path, monkeypatch: pytest.MonkeyPatch, codec: str, spelling: str, view: str
) -> None:
    # Scaled down: a 64 KiB step. The credential is wider than the 8 KiB byte
    # overlap and its middle sits on the first step's edge, so no single step
    # holds enough of it for the pass to mask.
    monkeypatch.setattr(engine, "_MEDIA_SCAN_CHUNK", _STEP)
    wide = ("\n" + _PADDED[spelling] + "\n").encode(codec)
    lead, name, old = {
        "text": (b"plain line\n" * 900, "keys.txt", b"plain line\n"),
        "hex": (b"\x00\x01\x02BIN" + bytes(range(7, 40)), "a.db", b"\x00\x01\x02BIN\n"),
        "media": (_PNG + b"tEXtComment\x00", "a.png", _PNG),
    }[view]
    f = _commit(repo, name, old)
    f.write_bytes(_across_the_edge(lead, wide, len(wide) // 2))
    args = {} if view == "media" else {"view": view}

    s = engine.compute(engine.DiffRequest(path=str(f), redactor=redact, **args))

    detail = "media_credential_detected" if view == "media" else "wide_credential_detected"
    assert (s["status"], s.get("reason"), s.get("reason_detail")) == (
        "error",
        "unsupported",
        detail,
    ), s
    assert _TOKEN not in _shown(s)


def test_a_utf16_side_with_no_credential_still_shows_in_the_text_view(repo: Path) -> None:
    # The refusal is for a credential, not for the encoding.
    f = _commit(repo, "notes.txt", "release notes, first draft\n".encode("utf-16-le"))
    f.write_bytes(b"release notes, second draft\n")

    s = engine.compute(engine.DiffRequest(path=str(f), view="text", redactor=redact))

    assert s.get("reason") is None and s["status"] == "modified", s


def test_the_owners_view_with_no_pass_still_shows_a_utf16_side(repo: Path) -> None:
    old = github_classic(seed=933)
    f = _commit(repo, "keys.txt", f"Authorization: token {old}\n".encode("utf-16-le"))
    f.write_bytes(b"Authorization: token rotated\n")

    s = engine.compute(engine.DiffRequest(path=str(f), view="text", redactor=None))

    assert s.get("reason") is None and s["redacted"] is False, s


def test_a_hex_side_over_the_dump_cap_is_too_large_before_any_credential_pass(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Past the cap the answer is the same whatever the bytes hold. A pass over
    # them first only spends the deadline, and the reader then sees a timeout
    # with a retry that times out again instead of the download.
    monkeypatch.setattr(formats_stream, "HEX_MAX_BYTES", 64)
    head = b"\x00\x01\x02BIN" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    f.write_bytes(head + bytes(200) + b"\n")
    seen: list[str] = []

    def counting(text: str) -> str:
        seen.append(text)
        return redact(text)

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=counting))

    assert (s["status"], s.get("reason")) == ("error", "too_large"), s
    assert seen == []


def test_a_hex_view_of_binary_bytes_with_a_masked_ascii_token_still_shows(repo: Path) -> None:
    # Non-ASCII bytes beside a credential the byte pass does mask are no refusal.
    head = b"\x00\x01\x02BIN\xc3\xa9\xff" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    f.write_bytes(head + f"Authorization: Bearer {_TOKEN}".encode() + b"\n")

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=redact))

    assert s.get("reason") is None and s["redacted"] is True, s


def test_each_hex_side_goes_through_the_byte_pass_once(repo: Path) -> None:
    # The UTF-8 check reads the byte pass's own output, so no step of a side is
    # put through the byte pass twice.
    head = b"\x00\x01\x02BIN\xc3\xa9\xff" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    f.write_bytes(head + b"changed\n")
    seen: list[str] = []

    def counting(text: str) -> str:
        seen.append(text)
        return redact(text)

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=counting))

    assert s.get("reason") is None and s["view"] == "hex", s
    assert sum(head.decode("latin-1") in text for text in seen) == 2  # one per side


def test_an_archive_member_name_holding_a_newline_credential_is_masked(repo: Path) -> None:
    import zipfile

    f = repo / "a.zip"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("readme.txt", "x")
    _git(repo, "add", "a.zip")
    _git(repo, "commit", "-m", "c")
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("readme.txt", "x")
        z.writestr(f"Authorization: Bearer\n{_TOKEN}", "y")

    s = engine.compute(engine.DiffRequest(path=str(f), view="listing", redactor=redact))

    assert s.get("reason") is None and s["view"] == "listing", s
    assert _TOKEN not in _served(s)


def test_a_refusal_detail_quoting_a_repository_key_is_redacted(repo: Path) -> None:
    # A filter driver named with a token: the refusal quotes the key it found.
    token = github_classic(seed=931)
    f = _commit(repo, "a.txt", b"one\n")
    _git(repo, "config", f"filter.{token}.clean", "cat")
    f.write_bytes(b"two\n")

    shown = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))

    assert shown.get("reason") == "unsafe_repo_driver", shown
    assert token not in repr(shown)
    owner = engine.compute(engine.DiffRequest(path=str(f)))
    assert owner.get("reason") == "unsafe_repo_driver"


def _owner_view_pass(text: str) -> str:
    """A composed policy's owner-view pass with no pattern of its own."""
    return text


_owner_view_pass.redaction_mode = engine.REDACTION_OWNER_VIEW  # type: ignore[attr-defined]


def test_the_owner_view_pass_never_refuses_media_for_the_core_detectors(repo: Path) -> None:
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><desc>a</desc></svg>\n'
    f = _commit(repo, "a.svg", svg)
    f.write_bytes(
        b'<svg xmlns="http://www.w3.org/2000/svg"><desc>Authorization: Bearer '
        + _TOKEN.encode()
        + b"</desc></svg>\n"
    )

    owner = engine.compute(engine.DiffRequest(path=str(f), redactor=_owner_view_pass))
    assert owner["view"] == "media" and owner.get("reason") is None, owner
    others = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))
    assert others.get("reason_detail") == "media_credential_detected", others
