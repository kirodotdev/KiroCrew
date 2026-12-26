"""A JSON text's escapes read alike whole and in both streams, at three seams.

- A control code a JSON string writes as an escape (``\\u001b[31m``) is read past in the
  decoded reading, as one written directly is (``engine._with_control_readings``): the
  token after it is masked whole, in every two-chunk split of both streams, and two
  levels down.
- A value a stream holds past its 4 KiB bound inside a JSON string (an escaped member's
  value, a header after an escaped line break) is dropped to the end of that string or
  of its decoded line (``model.TAIL_STRING``, ``model.TAIL_STRING_LINE``), so both
  streams keep the text after it as the whole text does, each level down to its own
  string's end or line end.
- Inside ``readings.escapes_as_written()`` a run's drop reads the chunk as written, so
  the ``\\/`` after a long session token stays, as the whole text keeps it.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import pytest

from kiro_crew.dashboard.file_diff import redact_stream
from kiro_crew.security import text_redaction
from kiro_crew.security.redaction import redact_credentials
from kiro_crew.security.redaction_structured import StreamRedactor as StructuredStream
from kiro_crew.security.redaction_structured.model import TAG
from kiro_crew.security.text_redaction import StreamRedactor as LiveStream
from kiro_crew.testing.synthetic_credentials import ALNUM, synth


class _Stream(Protocol):
    def feed(self, chunk: str) -> str: ...

    def flush(self) -> str: ...


_STREAMS: list[Callable[[], _Stream]] = [StructuredStream, LiveStream]
_STREAM_IDS = ["structured", "live"]


def _fed(make: Callable[[], _Stream], text: str, cuts: list[int]) -> str:
    stream = make()
    at = [0, *cuts, len(text)]
    return "".join(stream.feed(text[a:b]) for a, b in zip(at, at[1:])) + stream.flush()


def _after(out: str) -> str:
    """What follows the last mask."""
    return out[out.rindex(TAG) + len(TAG) :]


def _shows(value: str, out: str) -> bool:
    """Whether *out* holds any 16 characters of *value* in a row."""
    return any(value[k : k + 16] in out for k in range(len(value) - 15))


_HF = "hf_" + synth(34, ALNUM, 11)
_COLOURED = json.dumps({"out": "\x1b[31m" + _HF + "\x1b[0m"})


def test_a_token_after_an_escaped_colour_code_is_masked_whole_and_two_levels_down() -> None:
    assert "\\u001b[31m" + _HF in _COLOURED
    assert _HF not in redact_credentials(_COLOURED)[0]
    assert _HF not in text_redaction.redact(_COLOURED)
    assert _HF not in redact_credentials(json.dumps(_COLOURED))[0]
    # A text holding a code of its own is read without its codes by the credential plan.
    assert _HF not in redact_credentials("\x1b[0m" + _COLOURED)[0]
    assert _HF not in text_redaction.redact(_COLOURED + "\b")


@pytest.mark.parametrize("make", _STREAMS, ids=_STREAM_IDS)
def test_a_token_after_an_escaped_colour_code_is_masked_at_every_split(
    make: Callable[[], _Stream],
) -> None:
    assert _HF not in _fed(make, _COLOURED, [])
    for k in range(1, len(_COLOURED)):
        assert _HF not in _fed(make, _COLOURED, [k]), k


_VALUE = synth(5000, ALNUM, 12)
_HELD = {
    "escaped-member": '{"api\\u005fkey": "' + _VALUE + '", "status": "ok"}',
    "header-after-escaped-newline": json.dumps(
        {"log": "x\nAuthorization: Bearer " + _VALUE, "status": "ok"}
    ),
}


@pytest.mark.parametrize("make", _STREAMS, ids=_STREAM_IDS)
@pytest.mark.parametrize("name", sorted(_HELD))
@pytest.mark.parametrize("into", [4500, 4990, 5000])
def test_a_value_held_past_its_bound_in_a_json_string_keeps_the_text_after_it(
    make: Callable[[], _Stream], name: str, into: int
) -> None:
    text = _HELD[name]
    whole = redact_credentials(text)[0]
    assert _after(whole) == '", "status": "ok"}'

    out = _fed(make, text, [text.index(_VALUE) + into])

    assert not _shows(_VALUE, out)
    assert _after(out) == _after(whole)


# A header held past its bound inside a JSON string the decoded reading reads, with that
# string closed by a ``\\u0022``: the drop runs past the quote to the end of the string
# the reading decoded, as ``headers._held`` drops the rest of a held value's line. Ending
# it at that quote would keep the next field, but also a later flag the whole text reads
# from the line's ``curl``, which a stream past the bound does not keep: shown.
_PASSWORD = synth(20, ALNUM, 13)
_HELD_IN_A_QUOTE = {
    "next-field": '{"log": "{\\u0022h\\u0022: \\u0022X-API-Key: '
    + _VALUE
    + '\\u0022, \\u0022status\\u0022: \\u0022ok\\u0022}"}',
    "later-flag": '{"log": "curl -H \\u0022X-API-Key: '
    + _VALUE
    + "\\u0022 -u admin:"
    + _PASSWORD
    + ' https://x"}',
}


@pytest.mark.parametrize("make", _STREAMS, ids=_STREAM_IDS)
@pytest.mark.parametrize("name", sorted(_HELD_IN_A_QUOTE))
@pytest.mark.parametrize("into", [4500, 4999, 5000, 5003])
def test_a_header_held_inside_an_escaped_quote_is_dropped_past_that_quote(
    make: Callable[[], _Stream], name: str, into: int
) -> None:
    text = _HELD_IN_A_QUOTE[name]
    whole = redact_credentials(text)[0]
    assert not _shows(_VALUE, whole)
    assert _PASSWORD not in whole

    out = _fed(make, text, [text.index(_VALUE) + into])

    assert not _shows(_VALUE, out)
    assert _PASSWORD not in out
    assert _after(out) == '"}'


_DEEP = json.dumps(
    json.dumps({"log": "x\nAuthorization: Bearer " + _VALUE + "\nnext", "status": "ok"})
)


@pytest.mark.parametrize("make", _STREAMS, ids=_STREAM_IDS)
@pytest.mark.parametrize("past", [0, 1, 2, 3])
def test_a_value_held_two_levels_down_is_dropped_to_its_own_level_s_line_end(
    make: Callable[[], _Stream], past: int
) -> None:
    # The line break after the value is ``\\n``, one only the second reading decodes; a
    # cut inside that run of backslashes still ends the drop there.
    at = _DEEP.index(_VALUE)
    whole = redact_credentials(_DEEP)[0]
    assert _after(whole) == '\\\\nnext\\", \\"status\\": \\"ok\\"}"'

    out = _fed(make, _DEEP, [at + 4500, at + len(_VALUE) + past])

    assert not _shows(_VALUE, out)
    assert _after(out) == _after(whole)


_TAIL = "after-the-run"


@pytest.mark.parametrize("make", _STREAMS, ids=_STREAM_IDS)
@pytest.mark.parametrize("run", [63, 64, 65, 66, 128])
def test_a_cut_inside_a_long_run_of_backslashes_counts_the_run_whole(
    make: Callable[[], _Stream], run: int
) -> None:
    # Past 63 backslashes a reading keeps all but the last as written, so the parity of
    # the whole run decides whether the quote after it ends the value: a cut that left
    # one backslash of 65 for the next chunk read that quote as the value's end.
    text = '{"api\\u005fkey": "' + _VALUE + "\\" * run + '"' + _TAIL + '", "status": "ok"}'
    at = text.index(_VALUE) + len(_VALUE)
    whole = redact_credentials(text)[0]
    assert (_TAIL in whole) == (run % 2 == 0)

    for k in sorted({0, 1, run // 2, run - 2, run - 1, run, run + 1}):
        out = _fed(make, text, [at - 500, at + k])
        assert not _shows(_VALUE, out), k
        assert _after(out) == _after(whole), k


_TOKEN = synth(5000, ALNUM + "+/", 13)
_SESSION = '{"aws_session_token": "'
_AFTER_TOKEN = '\\/docs/report.txt"}'
_PATHED = _SESSION + _TOKEN + _AFTER_TOKEN


@pytest.mark.parametrize("make", _STREAMS, ids=_STREAM_IDS)
@pytest.mark.parametrize("into", [[4500], [4990], [4500, 4990]], ids=str)
def test_a_run_drop_read_as_written_keeps_an_escaped_slash_after_the_run(
    make: Callable[[], _Stream], into: list[int]
) -> None:
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    with escapes_as_written():
        whole = redact_credentials(_PATHED)[0]
        out = _fed(make, _PATHED, [len(_SESSION) + k for k in into])
    assert _after(whole) == _AFTER_TOKEN
    assert not _shows(_TOKEN, out)
    assert _after(out) == _AFTER_TOKEN


def test_a_file_diff_read_as_written_keeps_an_escaped_slash_after_the_run(
    tmp_path: Path,
) -> None:
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    src, dst = tmp_path / "side.json", tmp_path / "side.out"
    src.write_text(_PATHED, encoding="utf-8")
    with escapes_as_written():
        redact_stream.redact_file(
            src,
            dst,
            text_redaction.redact,
            deadline=math.inf,  # flake-ok: an infinite deadline, never a wait
            chunk_chars=len(_SESSION) + 4500,
        )
    out = dst.read_text(encoding="utf-8")
    assert not _shows(_TOKEN, out)
    assert _after(out) == _AFTER_TOKEN


# A code in one field and a token right after a code a level deeper; and a code one level
# up in front of a token only the second reading reads (its ``h`` an escape there).
_TWO_LEVEL_CODES = {
    "beside": json.dumps(
        {"log": "\x1b[32mINFO\x1b[0m start", "transcript": json.dumps({"out": "\x1b[31m" + _HF})}
    ),
    "above": '"{\\"out\\": \\"\\u001b[31m\\\\u0068' + _HF[1:] + '\\"}"',
}


@pytest.mark.parametrize("name", sorted(_TWO_LEVEL_CODES))
def test_a_token_after_a_code_is_masked_when_another_level_holds_a_code(name: str) -> None:
    text = _TWO_LEVEL_CODES[name]
    assert not _shows(_HF, redact_credentials(text)[0])
    assert not _shows(_HF, text_redaction.redact(text))
    for make in _STREAMS:
        for k in range(1, len(text)):
            assert not _shows(_HF, _fed(make, text, [k])), (make, k)
