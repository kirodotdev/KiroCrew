"""The credential plan reads past terminal control codes.

A control code is not text a reader sees, so the plan scans a text with its control
codes taken out as well as the text as written, once for each kind of reader: a
terminal, a renderer that knows only the marked seven-bit codes, and a page. A value
found that way is replaced together with the codes inside it; the codes around it and
every other byte stay as written.

A stream reads each of its windows the same way and holds back what those readings
still read as a value's start, so it masks what the whole text masks.
"""

from __future__ import annotations

import base64
import random
import sys
from itertools import pairwise

import pytest
from redaction_structured_cases import PEM_BEGIN, PEM_END
from regex_structure_helpers import unbounded_repeat_bodies

from kiro_crew import terminal_safe
from kiro_crew.security import StreamRedactor, redact
from kiro_crew.security import redaction as redaction_module
from kiro_crew.security import refuses
from kiro_crew.security.redaction import (
    REDACTED_CREDENTIAL_TAG,
    redact_credentials,
    redact_credentials_with_records,
)
from kiro_crew.testing.synthetic_credentials import (
    SAMPLE_AWS_SECRET,
    SAMPLE_SLACK_BOT_TOKEN,
    github_classic,
    synth,
)

ESC = "\x1b"
ST = ESC + "\\"
TAG = REDACTED_CREDENTIAL_TAG
GITHUB = github_classic()
KEY_ID = "AKIA" + synth(16, "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", 3)

#: Control characters a scan reads past, each on its own.
CONTROL_CHARACTERS = {
    "start-of-heading": "\x01",
    "bell": "\x07",
    "backspace": "\x08",
    "vertical-tab": "\x0b",
    "form-feed": "\x0c",
    "shift-out": "\x0e",
    "escape": ESC,
    "unit-separator": "\x1f",
    "delete": "\x7f",
    "c1-low": "\x80",
    "c1-csi": "\x9b",
    "c1-string-terminator": "\x9c",
    "c1-osc": "\x9d",
}

#: Whole control codes as a terminal takes them.
TERMINAL_CODES = {
    "csi-colour": ESC + "[31m",
    "csi-reset": ESC + "[0m",
    "csi-no-parameter": ESC + "[m",
    "csi-256-colour": ESC + "[38;5;196m",
    "csi-truecolour": ESC + "[38;2;255;0;0m",
    "csi-erase-line": ESC + "[K",
    "csi-cursor": ESC + "[10;20H",
    "csi-private-mode": ESC + "[?25l",
    "csi-bracketed-paste": ESC + "[200~",
    "csi-intermediate": ESC + "[1 q",
    "csi-eight-bit": "\x9b31m",
    "csi-holding-a-control": ESC + "[3\x071m",
    "csi-after-a-control-in-the-escape": ESC + "\x01[31m",
    "csi-parameter-after-intermediate": ESC + "[ 1~",
    "csi-cancelled": ESC + "[3\x18",
    "osc-through-bel": ESC + "]0;build host\x07",
    "osc-through-st": ESC + "]8;;https://example.com/a" + ST,
    "osc-eight-bit": "\x9d0;t\x9c",
    "osc-eight-bit-terminator": ESC + "]0;t\x9c",
    "osc-cancelled": ESC + "]0;t\x18",
    "osc-holding-a-control": ESC + "]0;a\x05b\x07",
    "osc-after-a-control-in-the-escape": ESC + "\x7f]0;t\x07",
    "dcs": ESC + "Pq#0;2;0;0;0" + ST,
    "dcs-holding-a-bell": ESC + "Pq\x07more" + ST,
    "dcs-after-a-control-in-the-escape": ESC + "\x01Pqz" + ST,
    "sos": ESC + "Xnote" + ST,
    "pm": ESC + "^note" + ST,
    "apc": ESC + "_Gf=24;x" + ST,
    "apc-eight-bit": "\x9fx\x9c",
    "apc-holding-a-control": ESC + "_a\x05b" + ST,
    "charset": ESC + "(B",
    "save-cursor": ESC + "7",
    "keypad": ESC + "=",
    "reverse-index": ESC + "M",
}

#: Text with control codes and no credential, as tools and terminals write it.
PLAIN_TEXTS = {
    "git-log": f"{ESC}[33mcommit 79c1b60c7a286fa9f796cd1ea2aa75319ced2277{ESC}[m (HEAD)\n",
    "ls": f"{ESC}[0m{ESC}[01;34msrc{ESC}[0m  {ESC}[01;32mrun.sh{ESC}[0m  README.md\n",
    "test-run": f"test_x.py::test_a {ESC}[32mPASSED{ESC}[0m{ESC}[32m [ 50%]{ESC}[0m\n",
    "grep": f"{ESC}[35m{ESC}[Ksrc/app.py{ESC}[m{ESC}[K:def {ESC}[01;31m{ESC}[Kmain{ESC}[m{ESC}[K():\n",
    "diff": f"{ESC}[36m@@ -1,3 +1,3 @@{ESC}[m\n{ESC}[31m-old = 1{ESC}[m\n{ESC}[32m+new = 2{ESC}[m\n",
    "progress": "Downloading 10%\rDownloading 55%\rDownloading 100%\ndone\n",
    "spinner": "|\b/\b-\b\\\b|\bdone\n",
    "manual-page": "N\bNA\bAM\bME\bE\n       ls - list directory contents\n",
    "title-and-link": f"{ESC}]0;user@host: ~/project\x07$ ls\n{ESC}]8;;https://example.com/docs{ST}docs\n",
    "hex-dump": "".join(f"{ESC}[34m{i:02x}{(i * 7) % 256:02x}{ESC}[0m" for i in range(64)) + "\n",
    "stored-note": "note: \x9d my deploy runbook lives here \x9c see also",
    "crlf-prose": "first line\r\nsecond line\r\nthird line\r\n",
    "wide-encoded": "plain words".encode("utf-16-le").decode("latin-1"),
}


_PROSE = "the build host deploy plan review meeting notes server queue cache worker retry "


def _inside(code: str, at: int, token: str = GITHUB) -> str:
    return token[:at] + code + token[at:]


def _text(token: str) -> str:
    return f"token {token} done"


def _redacted(text: str) -> str:
    return redact_credentials(text)[0]


def _shows(out: str, value: str) -> bool:
    """Whether any 8-character piece of *value* is in *out*."""
    return any(value[k : k + 8] in out for k in range(len(value) - 7))


@pytest.mark.parametrize("at", [4, 20], ids=["after-prefix", "mid-value"])
@pytest.mark.parametrize("char", CONTROL_CHARACTERS.values(), ids=CONTROL_CHARACTERS.keys())
def test_a_control_character_is_read_past(char: str, at: int) -> None:
    assert _redacted(_text(_inside(char, at))) == _text(TAG)


@pytest.mark.parametrize("at", [4, 20], ids=["after-prefix", "mid-value"])
@pytest.mark.parametrize("code", TERMINAL_CODES.values(), ids=TERMINAL_CODES.keys())
def test_a_whole_terminal_code_is_read_past(code: str, at: int) -> None:
    out, warnings = redact_credentials(_text(_inside(code, at)))
    assert warnings
    # The value goes with the code inside it, the code's printable characters included.
    assert out == _text(TAG)


def test_a_struck_out_character_is_read_past() -> None:
    assert _redacted(_text(_inside("x\b", 20))) == _text(TAG)


@pytest.mark.parametrize(
    "struck",
    ["".join(c + "\b" + c for c in GITHUB), "".join("_\b" + c for c in GITHUB)],
    ids=["bold", "underline"],
)
def test_a_value_printed_by_overstrike_goes_with_its_struck_out_copies(struck: str) -> None:
    # The copy struck out before the first character read belongs to the value too.
    assert _redacted(_text(struck)) == _text(TAG)
    assert _redacted(f"N\bNA\bAM\bME\bE {struck} done") == f"N\bNA\bAM\bME\bE {TAG} done"


@pytest.mark.parametrize(
    "code",
    [ESC + "[31m", ESC + "]0;t\x07", ESC + "(B"],
    ids=["csi", "osc", "charset"],
)
def test_an_escape_with_no_marked_shape_is_dropped_alone_beside_a_marked_code(code: str) -> None:
    # The renderer's reading: the marked code goes whole, and the other escape character
    # goes alone, the character after it kept.
    assert GITHUB[6].isalpha()
    token = GITHUB[:6] + ESC + GITHUB[6:20] + code + GITHUB[20:]
    assert _redacted(_text(token)) == _text(TAG)


def test_the_printable_characters_after_an_escape_are_read_as_text_too() -> None:
    # The page's reading: only the control character goes. Here the two characters after
    # the escape have the shape of an escape's intermediate and final characters, and
    # they belong to the value.
    at = SAMPLE_AWS_SECRET.index("/")
    assert SAMPLE_AWS_SECRET[at + 1].isalnum()
    text = f"aws_secret_access_key = {_inside(ESC, at, SAMPLE_AWS_SECRET)} end"
    assert _redacted(text) == f"aws_secret_access_key = {TAG} end"


@pytest.mark.parametrize(
    "code", [ESC + "[31m", "\x9b31m", ESC + "]0;t\x07"], ids=["csi", "c1", "osc"]
)
def test_other_credentials_are_read_the_same_way(code: str) -> None:
    slack = _inside(code, len(SAMPLE_SLACK_BOT_TOKEN) // 2, SAMPLE_SLACK_BOT_TOKEN)
    assert _redacted(f"bot token {slack} for the channel") == f"bot token {TAG} for the channel"
    secret = _inside(code, 20, SAMPLE_AWS_SECRET)
    # A key ID is an identifier and stays as written; the secret paired with it goes.
    key_id = _inside(code, 4, KEY_ID)
    assert _redacted(f"keys: {key_id} {secret} done") == f"keys: {key_id} {TAG} done"


def test_codes_around_a_value_are_left_as_written() -> None:
    wrapped = f"{ESC}[01;31m{ESC}[K{GITHUB}{ESC}[m{ESC}[K"
    assert _redacted(_text(wrapped)) == _text(f"{ESC}[01;31m{ESC}[K{TAG}{ESC}[m{ESC}[K")
    # A highlight that ends inside the value: the codes before it stay, the ones inside go.
    highlighted = f"{ESC}[01;31m{ESC}[K{GITHUB[:4]}{ESC}[m{ESC}[K{GITHUB[4:]}"
    assert _redacted(_text(highlighted)) == _text(f"{ESC}[01;31m{ESC}[K{TAG}")
    link = f"{ESC}]8;;https://example.com/a{ST}{GITHUB}{ESC}]8;;{ST}"
    assert _redacted(_text(link)) == _text(f"{ESC}]8;;https://example.com/a{ST}{TAG}{ESC}]8;;{ST}")


def test_spans_and_records_line_up_with_the_text_as_written() -> None:
    inside = _inside(ESC + "[31m", 10)
    text = f"a {inside} b {GITHUB} c\x07"
    clean, _warnings, records = redact_credentials_with_records(text)
    assert clean == f"a {TAG} b {TAG} c\x07"
    assert [record.value for record in records] == [inside, GITHUB]


def test_a_value_is_replaced_once_however_many_readings_find_it() -> None:
    out, warnings = redact_credentials(_text(_inside("\x01", 10)))
    assert out == _text(TAG)
    assert len(warnings) == 1


@pytest.mark.parametrize("text", PLAIN_TEXTS.values(), ids=PLAIN_TEXTS.keys())
def test_text_without_a_credential_keeps_its_bytes(text: str) -> None:
    assert redact_credentials(text) == (text, [])
    assert redact(text) == text
    assert not refuses(text, redact)


def test_a_gate_refuses_a_value_whatever_control_codes_it_holds() -> None:
    assert refuses(_text(GITHUB), redact)
    assert refuses(_text(_inside(ESC + "[31m", 10)), redact)
    assert not refuses(_text(f"{ESC}[31mplain words{ESC}[0m"), redact)


def test_a_text_without_a_control_character_gets_no_control_reading(monkeypatch) -> None:
    from kiro_crew.security.redaction_structured import compat

    plans: list[str] = []
    real = compat.credential_plan

    def counting(text, *args, **kwargs):
        plans.append(text)
        return real(text, *args, **kwargs)

    monkeypatch.setattr(compat, "credential_plan", counting)
    redaction_module.redact_credentials("plain words on\ttwo lines\r\nwith no code in them")
    assert len(plans) == 1
    del plans[:]
    # Coloured text reads the same to the terminal and to the renderer: one more plan for
    # them, and one for the page.
    redaction_module.redact_credentials(PLAIN_TEXTS["test-run"])
    assert len(plans) == 3


def test_the_cheap_checks_answer_as_the_patterns_they_stand_for() -> None:
    # ``holds_control`` is ``CONTROL_RE`` and ``reads_as_written`` is "nothing the scrub
    # could remove", for every character, beside ASCII and beside a character outside it.
    for point in range(sys.maxunicode + 1):
        char = chr(point)
        control = terminal_safe.CONTROL_RE.match(char) is not None
        removable = terminal_safe.strip_control_characters(char) != char or (
            terminal_safe._is_invisible(char)
        )
        if not (control or removable or point < 0x3000):
            continue
        for text in ("a" + char + "b", "\u5bc6" + char + "b"):
            assert terminal_safe.holds_control(text) is control, hex(point)
            assert terminal_safe.reads_as_written(text) is not removable, hex(point)
    assert terminal_safe.reads_as_written("") and not terminal_safe.holds_control("")


def test_text_a_renderer_joins_after_the_scan_is_scanned_again() -> None:
    # A line renderer drops a carriage return, which the scan reads as content.
    from kiro_crew.cli_chat_spec_hooks import _owned_text

    joined = _owned_text(f"agent {GITHUB[:20]}\r{GITHUB[20:]} is ready")
    assert joined == f"agent {TAG} is ready"
    assert _owned_text("agent build-host is ready") == "agent build-host is ready"


@pytest.mark.parametrize("name", ["TERMINAL_CODE_RE", "MARKED_CODE_RE", "CONTROL_RUN_RE"])
def test_no_repeat_sits_inside_another_in_a_code_pattern(name: str) -> None:
    # A repeat inside a repeat is the shape that reads one stretch many times.
    pattern = getattr(terminal_safe, name).pattern
    for body in unbounded_repeat_bodies(pattern):
        assert unbounded_repeat_bodies(body) == [], body


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("A" + ESC + "[31mB", "AB"),
        ("A" + ESC + "[3\x181mB", "A1mB"),
        ("A" + ESC + "[ 1~B", "AB"),
        ("A" + ESC + "[3\x071mB", "AB"),
        ("A" + ESC + "\x07[31mB", "AB"),
        ("A" + ESC + "\x7f]0;t\x07B", "AB"),
        ("A" + ESC + "\x01Pqz" + ST + "B", "AB"),
        ("A" + ESC + "\x01 ]B", "AB"),
        ("A" + ESC + "]0;title\x07B", "AB"),
        ("A" + ESC + "]0;a\x05b" + ST + "B", "AB"),
        ("A" + ESC + "Pq\x07more" + ST + "B", "AB"),
        ("A" + ESC + "Pq\x18B", "AB"),
        ("A\x9b31mB", "AB"),
        ("A" + ESC + "(BB", "AB"),
        ("A" + ESC + "7B", "AB"),
        ("A\x01B", "AB"),
        ("Ax\bB", "AB"),
    ],
    ids=[
        "csi",
        "csi-cancelled",
        "csi-parameter-after-intermediate",
        "csi-holding-a-control",
        "csi-after-a-control-in-the-escape",
        "osc-after-a-control-in-the-escape",
        "dcs-after-a-control-in-the-escape",
        "escape-with-an-intermediate-after-a-control",
        "osc-through-bel",
        "osc-holding-a-control",
        "dcs-holding-a-bell",
        "dcs-cancelled",
        "csi-eight-bit",
        "charset",
        "save-cursor",
        "control-character",
        "struck-out-character",
    ],
)
def test_the_terminal_reading_takes_a_code_as_a_terminal_parser_does(text: str, shown: str) -> None:
    assert terminal_safe.TERMINAL_CODE_RE.sub("", text) == shown


def test_only_the_character_before_a_backspace_is_struck_out() -> None:
    # No cursor is moved: a second backspace strikes out nothing.
    assert terminal_safe.TERMINAL_CODE_RE.sub("", "ab\b\bc") == "ac"
    assert terminal_safe.TERMINAL_CODE_RE.sub("", "line\n\bc") == "line\nc"
    # A blank or a character outside ASCII is not struck out: the claim stops at a word's end.
    assert terminal_safe.TERMINAL_CODE_RE.sub("", "a \bc") == "a c"
    assert terminal_safe.TERMINAL_CODE_RE.sub("", "a\u00e9\bc") == "a\u00e9c"
    assert terminal_safe.TERMINAL_CODE_RE.sub("", "a\u5bc6\bc") == "a\u5bc6c"


@pytest.mark.parametrize("struck", [" ", "\u3000", "\u5bc6"], ids=["blank", "wide-blank", "cjk"])
def test_a_struck_out_word_end_is_read_as_written(struck: str) -> None:
    text = f"{_PROSE}key {GITHUB[:20]}{struck}\b{GITHUB[20:]} {_PROSE}"
    assert redact(text) == text


@pytest.mark.parametrize(
    ("text", "terminal", "marked"),
    [
        (ESC + "]0;a title with no end", "", "]0;a title with no end"),
        ("\x9d a note with no end", "", " a note with no end"),
        (ESC + "P a string with no end", "", "P a string with no end"),
        (ESC + "[38;5;", "", "[38;5;"),
        (ESC + "]0;a title\nthe next line", "\nthe next line", "]0;a title\nthe next line"),
    ],
    ids=["osc", "osc-eight-bit", "dcs", "csi", "osc-ended-by-a-newline"],
)
def test_a_code_with_no_end_runs_on_for_a_terminal_and_loses_its_introducer_otherwise(
    text: str, terminal: str, marked: str
) -> None:
    # A terminal's parser stays in a code until something ends it, and a content
    # character does; the other readers know only complete codes.
    assert terminal_safe.TERMINAL_CODE_RE.sub("", text) == terminal
    assert terminal_safe.MARKED_CODE_RE.sub("", text) == marked
    assert terminal_safe.CONTROL_RUN_RE.sub("", text) == text.replace(ESC, "").replace("\x9d", "")


def test_only_a_struck_out_copy_before_a_value_goes_with_it() -> None:
    # A backspace with nothing to strike out, or after a control character, is a code
    # beside the value like any other.
    assert _redacted(f"key\n\b{GITHUB} done") == f"key\n\b{TAG} done"
    assert _redacted(f"key \x07\b{GITHUB} done") == f"key \x07\b{TAG} done"
    # The character before the backspace ends a code: the code stays whole.
    assert _redacted(f"key {ESC}[3m\b{GITHUB} done") == f"key {ESC}[3m\b{TAG} done"
    assert _redacted(f"key {ESC}B\b{GITHUB} done") == f"key {ESC}B\b{TAG} done"
    # A backspace sent inside an escape belongs to the escape.
    assert _redacted(f"key {ESC}\b{GITHUB} done") == f"key {ESC}\b{TAG} done"
    # Only the copy directly before the value: one another code separates from it stays.
    copy = GITHUB[0] + "\b"
    assert _redacted(f"key {copy}\x07{GITHUB} done") == f"key {copy}\x07{TAG} done"
    assert _redacted(f"key {copy}{ESC}[1m{GITHUB} done") == f"key {copy}{ESC}[1m{TAG} done"


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("A" + ESC + "[\u00e9B", "A\u00e9B"),
        ("A" + ESC + "[1\u00e9B", "A\u00e9B"),
        ("A" + ESC + "\u00e9B", "A\u00e9B"),
        ("A\x9b\u00ffB", "A\u00ffB"),
        ("A" + ESC + "]0;caf\u00e9\x07B", "AB"),
    ],
    ids=["csi", "csi-after-a-parameter", "escape", "csi-eight-bit", "string-payload"],
)
def test_a_character_outside_ascii_ends_a_code_and_is_text(text: str, shown: str) -> None:
    # Only ASCII characters make up a CSI sequence or an escape; a string's payload is
    # whatever its terminator ends.
    assert terminal_safe.TERMINAL_CODE_RE.sub("", text) == shown
    assert _parser_shows(text) == shown


_READERS = (
    terminal_safe.TERMINAL_CODE_RE,
    terminal_safe.MARKED_CODE_RE,
    terminal_safe.CONTROL_RUN_RE,
)


_RELEASES = (None, StreamRedactor.release_at_boundary, StreamRedactor.release_sentence_end)


def _streams_as_the_whole_text(text: str, value: str, splits: list[list[int]]) -> None:
    """Fed at each split's starts, with each release after every feed or none, the stream
    shows no piece of *value* and, with none, gives what the whole text gives."""
    whole = redact(text)
    assert not _shows(whole, value)
    for release in _RELEASES:
        for starts in splits:
            stream = StreamRedactor()
            out = ""
            for start, end in zip(starts, starts[1:] + [len(text)]):
                out += stream.feed(text[start:end])
                out += release(stream) if release else ""
            out += stream.flush()
            # A released tail is read without what follows it, so only the value is pinned.
            if release is None:
                assert out == whole, starts
            for reader in (None, *_READERS):
                assert not _shows(reader.sub("", out) if reader else out, value), starts


def _sized(text: str, sizes) -> list[list[int]]:
    return [list(range(0, len(text), size)) for size in sizes]


@pytest.mark.parametrize(
    "code", [ESC + "[31m", "\x9b31m", "\x01"], ids=["seven-bit", "eight-bit", "control-character"]
)
def test_a_stream_masks_a_value_split_by_a_code_as_the_whole_text_does(code: str) -> None:
    text = f"the key {GITHUB[:14]}{code}{GITHUB[14:]} done. {_PROSE}"
    splits = [[0, at] for at in range(len(text) + 1)] + _sized(text, range(1, 9))
    _streams_as_the_whole_text(text, GITHUB, splits)
    # Coloured text with no credential still streams as it arrives.
    coloured = f"{ESC}[31m{_PROSE}{ESC}[0m {_PROSE}{code}"
    stream = StreamRedactor()
    sent = stream.feed(coloured)
    assert sent and coloured.startswith(sent)
    assert sent + stream.flush() == coloured
    # So does a picture of about 30,000 characters after a line of text, whole, in chunks,
    # or in two feeds that end the first at or inside the picture's code.
    sixels = "".join(map(chr, range(ord("?"), ord("~") + 1))) * 320
    code = f"{ESC}Pq{sixels}{ESC}\\"
    picture = f"Here it is:\n{code}\nafter the picture, more prose.\n{_PROSE}"
    end = picture.index(code) + len(code)
    for starts in ([0], _sized(picture, [4096])[0], [0, end], [0, end - 1]):
        stream = StreamRedactor()
        out = "".join(stream.feed(picture[a:b]) for a, b in zip(starts, starts[1:] + [None]))
        assert out + stream.flush() == picture, starts


@pytest.mark.parametrize(
    "code",
    [ESC + "[2 q", "\x9b31m", "\x01"],
    ids=["seven-bit-with-a-blank", "eight-bit", "control-character"],
)
def test_a_stream_holds_the_code_in_front_of_a_value_with_it(code: str) -> None:
    value = SAMPLE_SLACK_BOT_TOKEN
    text = f"token {code}{value} done"
    splits = [[0, at] for at in range(len(text) + 1)] + _sized(text, range(1, 9))
    _streams_as_the_whole_text(text, value, splits)
    # After a run with no blank longer than the stream's hold, which ends at the code.
    before = "A" * 600 + "="
    text = f"{before}{code}{value} done. {_PROSE}"
    at = len(before)
    splits = [[0, cut] for cut in range(at - 12, at + len(code) + len(value) + 1)]
    _streams_as_the_whole_text(text, value, splits + _sized(text, (7, 64)))
    # Inside a run with no blank, where the stream's floor commits inside or after the code.
    before = "A" * 600 + ","
    text = f"{before}{code}{value},{'B' * 600}"
    at = len(before)
    splits = [[0, at], [0, at + len(code)]]
    _streams_as_the_whole_text(text, value, splits + _sized(text, [8]))
    # A run dropped while it streams reads on through the codes inside it.
    run = base64.b64encode(random.Random(5).randbytes(4500)).decode()
    text = f"session_token={code.join(run[k : k + 200] for k in range(0, len(run), 200))} done."
    stream = StreamRedactor()
    out = "".join(stream.feed(text[k : k + 64]) for k in range(0, len(text), 64))
    out += stream.flush()
    assert out == redact(text) and not _shows(_READERS[0].sub("", out), run)
    # So is one whose label the code splits, fed in two parts that end right after the first
    # code past the value's 4 KiB hold.
    text = f"session{code}{text[len('session') :]}"
    end = text.index(code, 4096) + len(code)
    _streams_as_the_whole_text(text, run, [[0, end]])


@pytest.mark.parametrize(
    "code",
    ["\x90", ESC + "P", "\u200b" * 17000],
    ids=["eight-bit-string-introducer", "seven-bit-string-introducer", "default-ignorable-run"],
)
def test_a_dropped_run_goes_on_after_a_stretch_read_past_inside_it(code: str) -> None:
    run = base64.b64encode(random.Random(6).randbytes(4500)).decode()
    text = f"session_token={run[:4500]}{code}{run[4500:]}\n{_PROSE}"
    # In chunks, and in two feeds that end the first before, at the end of, or right after
    # the stretch.
    at = len("session_token=") + 4500
    for starts in (_sized(text, [64])[0], [0, at], [0, at + len(code)], [0, at + len(code) + 1]):
        stream = StreamRedactor()
        out = "".join(stream.feed(text[a:b]) for a, b in zip(starts, starts[1:] + [None]))
        out += stream.flush()
        assert out == redact(text) and not _shows(_READERS[2].sub("", out), run), starts


@pytest.mark.parametrize("payload", ["text", "binary"])
def test_a_long_string_after_a_word_streams_with_a_bounded_hold(payload: str) -> None:
    data = _PROSE.encode() * 200 if payload == "text" else random.Random(7).randbytes(15000)
    run = base64.b64encode(data).decode()[:20000]
    head, rest = f"copied{ESC}]52;c;", f"\x07 done.\n{_PROSE}"
    text = head + run + rest
    for size in (513, 4096):
        stream, out, peak = StreamRedactor(), "", 0
        for k in range(0, len(text), size):
            out += stream.feed(text[k : k + size])
            peak = max(peak, len(stream.held))
        out += stream.flush()
        # An encoded run of text is dropped past its own 4 KiB hold, and nothing else.
        assert out.startswith(head) and out.endswith(rest) and peak <= 4096 + size, size
        assert out == text if payload == "binary" else not _shows(out, run), size


def test_a_long_string_right_after_a_dropped_run_streams_as_written() -> None:
    from kiro_crew.security.redaction_structured import compat, encoded

    # A run of encoded text past its hold, then in the same feed a picture's string longer
    # than the longest private-key block, which the next feed ends.
    run = base64.b64encode(_PROSE.encode() * 80).decode()[: encoded.TEXT_HOLD_MAX + 904]
    picture = base64.b64encode(random.Random(10).randbytes(compat._longest_block())).decode()
    code, rest = f"{ESC}]1337;File=inline=1:{picture}", f"{picture[:2000]}\x07\nnext line\n"
    text = run + code + rest
    assert redact(text) == text
    stream = StreamRedactor()
    out = stream.feed(run + code) + stream.feed(rest) + stream.flush()
    # The run may be dropped; the string and the next feed stream as written.
    assert out.endswith(code + rest)


def test_a_hash_before_a_long_string_streams_as_written() -> None:
    from kiro_crew.security.redaction_structured import compat

    # A commit hash line, then a picture's string longer than the longest private-key block.
    picture = base64.b64encode(random.Random(11).randbytes(compat._longest_block())).decode()
    head = f"commit {random.Random(12).randbytes(20).hex()}\n"
    text = f"{head}{ESC}]1337;File=inline=1:{picture}\x07\nok\n"
    # In one feed, and in two that end the first right after the hash line.
    for starts in ([0], [0, len(head)]):
        stream = StreamRedactor()
        out = "".join(stream.feed(text[a:b]) for a, b in zip(starts, starts[1:] + [None]))
        assert out + stream.flush() == redact(text), starts


def test_a_hash_and_a_certificate_line_before_a_long_string_stream_as_written() -> None:
    from kiro_crew.security.redaction_structured import compat

    # A commit hash line and a certificate's BEGIN line, then a picture's string longer
    # than the longest private-key block.
    picture = base64.b64encode(random.Random(11).randbytes(compat._longest_block())).decode()
    head = f"commit {random.Random(12).randbytes(20).hex()}\n"
    text = f"{head}-----BEGIN CERTIFICATE-----\n{ESC}]1337;File=inline=1:{picture}\x07\nok\n"
    assert redact(text) == text
    # In one feed, and in two that end the first right after the hash line.
    for starts in ([0], [0, len(head)]):
        stream = StreamRedactor()
        out = "".join(stream.feed(text[a:b]) for a, b in zip(starts, starts[1:] + [None]))
        assert out + stream.flush() == text, starts


def test_a_hash_and_an_empty_key_block_before_a_long_string_stream_as_written() -> None:
    from kiro_crew.security.redaction_structured import compat

    # A commit hash line and a private-key block with no key in it, then a picture's
    # string longer than the longest private-key block.
    picture = base64.b64encode(random.Random(13).randbytes(compat._longest_block())).decode()
    head = f"commit {random.Random(14).randbytes(20).hex()}\n"
    block = f"{PEM_BEGIN}\n{PEM_END}\n"
    text = f"{head}{block}{ESC}]1337;File=inline=1:{picture}\x07\nok\n"
    assert redact(text) == text
    # In one feed, and in two that end the first right after the hash line.
    for starts in ([0], [0, len(head)]):
        stream = StreamRedactor()
        out = "".join(stream.feed(text[a:b]) for a, b in zip(starts, starts[1:] + [None]))
        assert out + stream.flush() == text, starts


def test_an_empty_key_block_a_feed_ends_inside_after_a_long_string_streams_as_written() -> None:
    from kiro_crew.security.redaction_structured import compat

    # A commit hash line, a picture's string longer than the longest private-key block, then
    # a private-key block with no key in it, in two feeds that end the first inside its END line.
    picture = base64.b64encode(random.Random(13).randbytes(compat._longest_block())).decode()
    head = f"commit {random.Random(14).randbytes(20).hex()}\n"
    end = PEM_END
    block = f"{PEM_BEGIN}\n{end}\n"
    text = f"{head}{ESC}]1337;File=inline=1:{picture}\x07\n{block}ok\n"
    assert redact(text) == text
    at = text.index(end)
    for cut in (at + 1, at + 12, at + len(end) - 1):
        stream = StreamRedactor()
        out = stream.feed(text[:cut]) + stream.feed(text[cut:])
        assert out + stream.flush() == text, cut


def test_a_stream_masks_a_value_right_before_a_long_string_a_feed_ends_inside() -> None:
    from kiro_crew.security.redaction_structured import compat

    # A coloured value with no checksum, then a picture's string longer than the look-behind.
    value = f"github_pat_{synth(22, seed=5)}_{synth(59, seed=6)}"
    picture = base64.b64encode(random.Random(13).randbytes(3000)).decode()
    head = f"pat {ESC}[31m{value}"
    text = f"{head}{ESC}_Ga=T,f=100;{picture}{ST}\nok\n"
    # In two feeds, the first ending inside the string more than the look-behind past the value.
    _streams_as_the_whole_text(text, value, [[0, len(head) + compat.stream_context_max() + 76]])


def test_a_stream_pairs_a_value_with_a_key_id_coloured_inside_that_it_has_sent() -> None:
    key_id = f"{ESC}[01;31m{KEY_ID[:4]}{ESC}[m{KEY_ID[4:]}"
    text = f"{key_id} word {SAMPLE_AWS_SECRET} {_PROSE * 4}"
    at = text.index(SAMPLE_AWS_SECRET)
    # The first feed ends after the key ID, the second one character later.
    splits = [[0, a, a + 1] for a in range(len(key_id), at + 1)]
    _streams_as_the_whole_text(text, SAMPLE_AWS_SECRET, splits)


def test_a_line_drop_reads_a_begin_marker_split_by_a_long_code() -> None:
    run = base64.b64encode(random.Random(8).randbytes(3375)).decode()
    body = base64.b64encode(random.Random(9).randbytes(1275)).decode()[:1700]
    block = "\n".join(body[k : k + 64] for k in range(0, len(body), 64))
    code = f"{ESC}[38;2;{';'.join('1' * 18)}m"
    text = (
        f"X-Api-Key: {run} -----BE{code}GIN RSA PRIVATE KEY-----{' ' * 1100}\n{block}\n"
        f"-----END RSA PRIVATE KEY-----\n{_PROSE}"
    )
    assert not _shows(redact(text), body)
    # A line drop is running when one feed ends after ``-----BE`` and the next inside the code.
    at = text.index(code)
    for inside in (1, 21, 42):
        stream = StreamRedactor()
        out = "".join(stream.feed(text[a:b]) for a, b in pairwise([0, 4200, at, at + inside, None]))
        out += stream.flush()
        for reader in (None, *_READERS):
            assert not _shows(reader.sub("", out) if reader else out, body), inside


def test_a_stream_masks_a_key_with_a_short_colour_code_before_each_character() -> None:
    from kiro_crew.security.redaction_structured import compat

    body = base64.b64encode(random.Random(9).randbytes(1275)).decode()[:1700]
    block = "\n".join(body[k : k + 64] for k in range(0, len(body), 64))
    key = f"{PEM_BEGIN}\n{block}\n{PEM_END}"
    text = "".join(f"{ESC}[38;5;{16 + i % 216}m{c}" for i, c in enumerate(key)) + f"{ESC}[0m\nok\n"
    # The codes inside the block add up to more than the longest block.
    assert len(text) - len(key) > compat._longest_block()
    assert not _shows(redact(text), body)
    # A 64-character feed costs milliseconds here: a release gets them through the BEGIN line only.
    split_begin = list(range(0, 384, 64)) + list(range(384, len(text), 513))
    runs = [(None, _sized(text, (64,))[0])]
    runs += [(release, split_begin) for release in _RELEASES if release]
    for release, starts in runs:
        stream = StreamRedactor()
        out = ""
        for start, end in zip(starts, starts[1:] + [len(text)]):
            out += stream.feed(text[start:end]) + (release(stream) if release else "")
        out += stream.flush()
        for reader in (None, *_READERS):
            assert not _shows(reader.sub("", out) if reader else out, body), (release, starts[1])


def test_a_stream_holds_no_more_than_twice_the_longest_block_after_a_key_header() -> None:
    from kiro_crew.security.redaction_structured import compat

    codes = "\x01" * (3 * compat._longest_block())
    bound = 2 * compat._longest_block() + 4096
    # A bare BEGIN lead, then lone control characters three times the longest block.
    text = f"-----BEGIN {codes}ok\n"
    assert redact(text) == text
    stream = StreamRedactor()
    out = ""
    for start in range(0, len(text), 4096):
        out += stream.feed(text[start : start + 4096])
        assert len(stream._buf) <= bound, start
    assert out + stream.flush() == text
    # A private key with as many lone control characters after its first line.
    body = base64.b64encode(random.Random(9).randbytes(1275)).decode()[:1700]
    block = "\n".join(body[k : k + 64] for k in range(0, len(body), 64))
    text = f"{PEM_BEGIN}\n{block[:64]}{codes}\n{block[64:]}\n{PEM_END}\nok\n"
    assert not _shows(redact(text), body)
    stream = StreamRedactor()
    out = ""
    for start in range(0, len(text), 4096):
        out += stream.feed(text[start : start + 4096])
        assert len(stream._buf) <= bound, start
    out += stream.flush()
    for reader in (None, *_READERS):
        assert not _shows(reader.sub("", out) if reader else out, body)


def test_a_stream_holds_an_encoded_run_split_by_lone_control_characters() -> None:
    plain = (_PROSE * 40)[:3138] + GITHUB + " and some trailing words after it."
    run = base64.b64encode((plain + "." * (-len(plain) % 3)).encode()).decode()
    text = f"{run[:2100]}\x01{run[2100:4200]}\x01{run[4200:]}\x01"
    value = run[4 * (3138 // 3) : 4 * -(-(3138 + len(GITHUB)) // 3)]
    # In one feed, and in two that end the first right after the second control.
    _streams_as_the_whole_text(text, value, [[0], [0, 4202]])


def test_a_stream_holds_an_encoded_run_a_string_end_splits_at_a_chunk_end() -> None:
    plain = (_PROSE * 60)[:3200] + GITHUB + " and some trailing words after it."
    run = base64.b64encode((plain + "." * (-len(plain) % 3)).encode()).decode()
    value = run[4 * (3200 // 3) : 4 * -(-(3200 + len(GITHUB)) // 3)]
    at = 4 * (3200 // 3) + len(value) // 2
    text = f"{ESC}]52;c;{run[:at]}\x07{run[at:]}\nnext line\n"
    # In one feed, and in two that end the first right after the bell.
    _streams_as_the_whole_text(text, value, [[0], [0, len(f"{ESC}]52;c;") + at + 1]])


def test_a_reading_maps_its_view_back_onto_the_text() -> None:
    reader = terminal_safe.TERMINAL_CODE_RE
    reading = redaction_module._control_reading(reader, "abc" + ESC + "[31mdef")
    assert reading.view == "abcdef"
    assert [reading.to_text(i) for i in range(6)] == [0, 1, 2, 8, 9, 10]
    # A struck-out pair is one stretch, named by where it ends.
    reading = redaction_module._control_reading(reader, "ax\bb")
    assert (reading.view, reading.struck) == ("ab", {3: 1})
    # Two control characters in a row are no struck-out pair, for any reader.
    for pattern in (reader, terminal_safe.MARKED_CODE_RE, terminal_safe.CONTROL_RUN_RE):
        assert redaction_module._control_reading(pattern, "a\x07\bb").struck == {}


_CONTENT = "\x00\t\n\r"
_ENTERS = {
    0x9B: "csi",
    0x9D: "osc",
    0x90: "string",
    0x98: "string",
    0x9E: "string",
    0x9F: "string",
}
_INVISIBLE = terminal_safe.CONTROL_RUN_RE


def _parser_shows(text: str) -> str:
    """What a terminal's parser prints of *text*, one character and one state at a time.

    The states are the DEC VT500-series parser model's, with the four differences
    ``terminal_safe`` states: a content character ends a code, BEL ends an OSC string, a
    character outside ASCII ends a CSI sequence or an escape and is text, and a backspace
    strikes out only a printable ASCII character other than a blank printed directly
    before it.
    """
    shown: list[str] = []
    state = "ground"
    printed = False  # whether a backspace would strike out the character before this one
    for ch in text:
        code = ord(ch)
        before, printed = printed, False
        if ch in _CONTENT:
            state = "ground"
            shown.append(ch)
            continue
        if code in (0x18, 0x1A) or code == 0x1B or 0x80 <= code <= 0x9F:
            state = "escape" if code == 0x1B else _ENTERS.get(code, "ground")
            continue
        control = ch < " " or ch == "\x7f"
        if state in ("osc", "string"):
            if state == "osc" and ch == "\x07":
                state = "ground"
            continue
        if state != "ground":
            if control:
                continue  # acted on; the escape or the CSI sequence goes on
            if code <= 0x7E:
                if state == "escape" and ch in "[]PX^_":
                    state = {"[": "csi", "]": "osc"}.get(ch, "string")
                elif state != "csi" and ch <= "/":
                    state = "escape-intermediate"
                elif not (state == "csi" and ch <= "?"):
                    state = "ground"  # the final character
                continue
            state = "ground"  # a character outside ASCII ends the code and is text
        if ch == "\b":
            if before:
                shown.pop()
        elif not control and not _INVISIBLE.fullmatch(ch):
            shown.append(ch)
            printed = "!" <= ch <= "~"  # what a backspace strikes out
    return "".join(shown)


def test_the_terminal_reading_agrees_with_a_step_by_step_parser() -> None:
    # Seeded, so the same 6,000 texts every run: introducers, parameters, intermediates,
    # finals, the controls that end, cancel or sit inside a code, content characters and
    # characters outside ASCII.
    alphabet = list("Ab7 /[]P^_Xm;?~\\") + [
        ESC,
        "\x07",
        "\x01",
        "\b",
        "\x18",
        "\x1a",
        "\x7f",
        "\x00",
        "\t",
        "\n",
        "\r",
        "\x85",
        "\x90",
        "\x9b",
        "\x9c",
        "\x9d",
        "\x9f",
        "\u00e9",
        "\u200b",
    ]
    rng = random.Random(12854)
    for _ in range(6000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randrange(1, 16)))
        assert terminal_safe.TERMINAL_CODE_RE.sub("", text) == _parser_shows(text), repr(text)
