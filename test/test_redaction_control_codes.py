"""The credential plan reads past terminal control codes.

A control code is not text a reader sees, so the plan scans a text with its control
codes taken out as well as the text as written, once for each kind of reader: a
terminal, a renderer that knows only the marked seven-bit codes, and a page. A value
found that way is replaced together with the codes inside it; the codes around it and
every other byte stay as written.

That is the plan of a whole text. A stream's windows get no such reading.
"""

from __future__ import annotations

import random
import sys

import pytest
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


def test_a_stream_window_gets_no_control_reading(monkeypatch) -> None:
    # A stream reads its windows as written and without default-ignorable characters
    # only, wherever its chunks end and whichever of its methods redacts.
    readings: list[str] = []
    real = redaction_module._control_reading

    def counting(reader, text):
        readings.append(text)
        return real(reader, text)

    monkeypatch.setattr(redaction_module, "_control_reading", counting)
    text = f"{_PROSE}key {GITHUB[:14]}{ESC}[31m{GITHUB[14:]} done. {_PROSE}"
    for at in range(len(text) + 1):
        stream = StreamRedactor()
        stream.feed(text[:at])
        stream.release_at_boundary()
        stream.release_sentence_end()
        stream.feed(text[at:])
        stream.flush()
    assert readings == []
    # The whole text gets them again once the stream's call has returned.
    assert not _shows(redact(text), GITHUB)
    assert readings


def test_every_stream_method_that_redacts_runs_as_a_stream_window() -> None:
    seen: list[bool] = []

    def recording(text: str) -> str:
        seen.append(redaction_module._STREAM_WINDOW.get())
        return text

    stream = StreamRedactor(recording)
    calls = (
        lambda: stream.feed("plain words to send now, "),
        lambda: stream.feed("Done.") + stream.release_sentence_end(),
        lambda: stream.feed("and the last words") + stream.flush(),
    )
    for call, sent in zip(calls, ("plain words to send now, ", "Done.", "and the last words")):
        del seen[:]
        assert call() == sent
        assert seen and all(seen), sent
    assert not redaction_module._STREAM_WINDOW.get()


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
