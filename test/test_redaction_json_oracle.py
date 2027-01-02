"""A JSON text inside a JSON string redacts as the same text written directly.

For a generated JSON text (an object whose members are named by each header name and
label the table lists; values: strings, numbers in every JSON form, literals, nested
objects and arrays, prefixed tokens and empty values; a string may hold an escape, a
quote or a backslash, a labelled credential, source code, a short value its escapes
write longer, or a value that starts or ends with ASCII punctuation or a blank, and
non-ASCII may be written as it is), ``redact(json.dumps(text))`` decoded once is
``redact(text)``, and so is the text two levels deep, by the whole text and by both
streams at every two-chunk split. Two differences are allowed. Source code after an
escaped member name (``{\\"X-API-Key\\": os.environ[...]}``) stays as written, as main
keeps it (``readings._source_expression``). And a mask of the text as written (main's)
stays wherever the decoded reading's own masks do not cover its value
(``engine._decided``): a short value its escapes write longer, or a literal read on
through an escaped line break, after a credential name. So a level masks at least what
main masks there and at least what the text written directly masks, and it decodes
wherever main's output decodes: no value the text as written masks is shown, at any
level, by any reader.

``oracle_text`` and the two checks are also what a longer run on a test machine drives.
"""

from __future__ import annotations

import json
import random
import string
from collections.abc import Callable

import pytest
from redaction_structured_cases import (
    aws_key_id,
    github_fine_grained,
    jwt,
    link_token,
    package_lines,
)

from kiro_crew.security.redaction import redact_credentials
from kiro_crew.security.redaction_structured import SECRET, StreamRedactor, redact
from kiro_crew.security.redaction_structured.table import TABLE
from kiro_crew.security.text_redaction import StreamRedactor as LiveStreamRedactor
from kiro_crew.testing.synthetic_credentials import (
    ALNUM,
    SAMPLE_SLACK_BOT_TOKEN,
    github_classic,
    synth,
)

_LABELS = sorted(
    {n for row in TABLE.headers for n in row.names}
    | {k for row in TABLE.known_keys for k in row.keys}
)
#: Each label, and each header name the way a request writes it (``X-Api-Key``).
NAMES = _LABELS + sorted(
    {"-".join(p.capitalize() for p in n.split("-")) for row in TABLE.headers for n in row.names}
)
NUMBERS = [
    "0", "-0", "7", "123456789", "-12345678", "1.5", "-0.25", "123456789.5",
    "1e9", "1E9", "1e+9", "1E-9", "123456789.5e3", "-1.0E+10",
]  # fmt: skip
LITERALS = ["true", "false", "null"]
EMPTY = ['""', "{}", "[]"]
TOKENS = [
    github_classic("ghp_", 41),
    github_fine_grained(42),
    aws_key_id("AKIA", 43),
    jwt(seed=44),
    link_token(45),
    SAMPLE_SLACK_BOT_TOKEN,
    "sk_live_" + synth(24, ALNUM, 46),
    "glpat-" + synth(20, ALNUM, 47),
]
#: Separators, indent, and whether non-ASCII is written as an escape.
_STYLES = [
    (", ", ": ", None, True),
    (",", ":", None, True),
    (",", ": ", 2, True),
    (", ", ": ", None, False),
]
#: Source code a string may hold as a JSON text's member value.
_CODE = ['os.environ["API_KEY"]', "config.primary_key", "self.api_key", "$API_KEY", "_x123"]
#: Short values whose escapes write them longer.
_SHORT = ["é", "\u2028", "\U0001f600", "\\n", "中"]
#: Each ASCII punctuation character and blank a value may start or end with.
_EDGES = [*string.punctuation, " ", "\t"]
TAG = "[REDACTED: credential]"


def _edge(rng: random.Random) -> str:
    """One or two of :data:`_EDGES`."""
    return "".join(rng.choice(_EDGES) for _ in range(rng.randrange(1, 3)))


def edged(rng: random.Random, word: str) -> str:
    """*word* that starts, ends, or starts and ends with :func:`_edge`."""
    at = rng.randrange(3)
    return (_edge(rng) if at != 1 else "") + word + (_edge(rng) if at != 0 else "")


class _Raw(str):
    """A value written as it is: a number, a literal or an empty container."""


def _string(rng: random.Random, name: str) -> str:
    word = synth(rng.choice([3, 8, 12, 20, 32, 40]), ALNUM, rng.randrange(10**6))
    kind = rng.randrange(9)
    if kind == 0 and "authorization" in name.lower():
        return rng.choice(["Bearer ", "Basic ", "bearer "]) + word
    if kind == 0 and "cookie" in name.lower():
        return "theme=dark; " + rng.choice(["sessionid", "session", "sid"]) + "=" + word
    if kind == 1:
        return word + rng.choice(["é", "中文", "\n", "\t", '"', "\\", "/", "'", " x", "+/="]) + word
    if kind == 2:
        return rng.choice(TOKENS)
    if kind == 3:
        return ""
    if kind == 4:
        value = rng.choice(TOKENS) if rng.random() < 0.5 else word
        return rng.choice(NAMES) + rng.choice(["=", ": "]) + value
    if kind == 5:
        return rng.choice(_SHORT) + synth(rng.randrange(4), ALNUM, rng.randrange(10**6))
    if kind == 6:
        return "{" + json.dumps(rng.choice(NAMES)) + ": " + rng.choice(_CODE) + "}"
    if kind == 7:
        return edged(rng, word)
    return word


def _value(rng: random.Random, name: str, depth: int) -> object:
    kind = rng.randrange(10)
    if kind < 3:
        return _string(rng, name)
    if kind < 5:
        return _Raw(rng.choice(NUMBERS))
    if kind == 5:
        return _Raw(rng.choice(LITERALS))
    if kind == 6:
        return _Raw(rng.choice(EMPTY))
    if kind == 7 and depth < 2:
        return {rng.choice(NAMES): _value(rng, name, depth + 1)}
    if kind == 8 and depth < 2:
        return [_value(rng, name, depth + 1) for _ in range(rng.randrange(1, 3))]
    return rng.choice(TOKENS)


def _dump(value: object, style: tuple[str, str, int | None, bool], level: int = 0) -> str:
    comma, colon, indent, ascii = style
    if isinstance(value, _Raw):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=ascii)
    pad = "" if indent is None else "\n" + " " * (indent * (level + 1))
    end = "" if indent is None else "\n" + " " * (indent * level)
    if isinstance(value, dict):
        items = [
            json.dumps(k, ensure_ascii=ascii) + colon + _dump(v, style, level + 1)
            for k, v in value.items()
        ]
        return "{" + pad + (comma + pad).join(items) + end + "}"
    assert isinstance(value, list)
    return "[" + pad + (comma + pad).join(_dump(v, style, level + 1) for v in value) + end + "]"


def oracle_text(seed: int) -> str:
    """The generated JSON text of *seed*: its first member is named by ``NAMES[seed %
    len(NAMES)]``, so each name leads one text in every ``len(NAMES)`` seeds."""
    rng = random.Random(569300 + seed)
    names = [NAMES[seed % len(NAMES)]] + [rng.choice(NAMES) for _ in range(rng.randrange(3))]
    obj = {n: _value(rng, n, 0) for n in names}
    if rng.random() < 0.3:
        obj["n"] = rng.choice([_Raw("1"), "ok", [_Raw("1"), _Raw("2")], {"a": "b"}])
    return _dump(obj, _STYLES[rng.randrange(len(_STYLES))])


def _levels(text: str) -> list[tuple[str, Callable[[str], str]]]:
    once = json.dumps(text)
    return [
        (once, json.loads),
        (json.dumps(once), lambda s: json.loads(json.loads(s))),
    ]


def _decoded(decode: Callable[[str], str], out: str) -> str | None:
    try:
        return decode(out)
    except ValueError:
        return None


def masks_more(got: str, expected: str) -> bool:
    """Whether *got* is *expected* with more of it masked: each stretch of *got* between
    its tags is in *expected*, in order, the first at its start and the last at its end."""
    pieces = got.split(TAG)
    if len(pieces) == 1 or not (expected.startswith(pieces[0]) and expected.endswith(pieces[-1])):
        return False
    at, stop = len(pieces[0]), len(expected) - len(pieces[-1])
    for piece in pieces[1:-1]:
        at = expected.find(piece, at)
        if at == -1 or at + len(piece) > stop:
            return False
        at += len(piece)
    return at <= stop


def check_masks_main(text: str) -> None:
    """Each Secret span the table masks in *text* read as written only (main's reading) is
    masked read as its JSON strings decode too, but for the quotes, JSON blanks and
    escapes that stand for one that the decoded reading's own masks leave around them
    (``engine._decided``). Imported here, so the module still collects on main."""
    from kiro_crew.security.redaction_structured.engine import _only_json_around
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    with escapes_as_written():
        main = [s for s in redact(text)[1] if s[3] == SECRET]
    spans = sorted(s[:2] for s in redact(text)[1] if s[3] == SECRET)
    for begin, stop, _rule, _tier in main:
        at = begin
        for b, e in spans:
            if b < stop and e > at:
                assert _only_json_around(text, at, max(at, b)), (text[begin:stop], text)
                at = e
        assert at >= stop or _only_json_around(text, at, stop), (text[begin:stop], text)


def check_whole(text: str, expected: str | None = None, known: range = range(0)) -> None:
    """Each level of *text* masks at least what main masks there (:func:`check_masks_main`)
    and, redacted by the table and by ``redact_credentials``, decodes to *expected* when a
    caller names the allowed difference, otherwise to ``redact(text)`` or that with more
    of it masked (:func:`masks_more`). A level in *known* (1, 2) may not decode only where
    the same reader's output there reading the text as written only (main's) does not decode either, or where it masks a
    value main shows (:data:`PARSE_EXCEPTIONS`)."""
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    strict = expected is not None
    expected = redact(text)[0] if expected is None else expected
    for level, (encoded, decode) in enumerate(_levels(text), 1):
        check_masks_main(encoded)
        for name, run in (("table", redact), ("redact_credentials", redact_credentials)):
            out = run(encoded)[0]
            got = _decoded(decode, out)
            if got is None and level in known:
                with escapes_as_written():
                    main = run(encoded)[0]
                assert _decoded(decode, main) is None or masks_more(out, main), (name, encoded)
                continue
            assert got == expected or (
                not strict and got is not None and masks_more(got, expected)
            ), (name, encoded)


def _nested(text: str, level: int) -> str:
    for _ in range(level):
        text = json.dumps(text)
    return text


def _parses(out: str, level: int) -> bool:
    """Whether *out*, a text *level* JSON strings deep, decodes at each level."""
    try:
        for _ in range(level + 1):
            out = json.loads(out)
    except (TypeError, ValueError):
        return False
    return True


def _whole_runs() -> list[tuple[str, Callable[[str], str]]]:
    def stream(make: Callable[[], StreamRedactor | LiveStreamRedactor]) -> Callable[[str], str]:
        def run(text: str) -> str:
            s = make()
            return s.feed(text) + s.flush()

        return run

    return [
        ("table", lambda t: redact(t)[0]),
        ("redact_credentials", lambda t: redact_credentials(t)[0]),
        ("stream", stream(StreamRedactor)),
        ("live_stream", stream(LiveStreamRedactor)),
    ]


def check_parses(text: str, levels: range = range(4), known: frozenset[int] = frozenset()) -> None:
    """*text* (a JSON text) and ``json.dumps`` of it once, twice and three times, redacted
    whole by the table, ``redact_credentials`` and both streams, still decode at each
    level: except at the levels *known* names (:data:`PARSE_EXCEPTIONS`), and there only
    where the same reader's output reading the text as written only (main's) does not
    decode either, or where it masks a value main shows."""
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    for level in levels:
        encoded = _nested(text, level)
        for name, run in _whole_runs():
            out = run(encoded)
            if level in known and not _parses(out, level):
                with escapes_as_written():
                    main = run(encoded)
                assert not _parses(main, level) or masks_more(out, main), (name, level, encoded)
                continue
            assert _parses(out, level), (name, level, encoded)


def check_split_parses(text: str, level: int) -> None:
    """:func:`check_parses` at *level* for both streams, cut in two anywhere."""
    encoded = _nested(text, level)
    for cut in range(len(encoded) + 1):
        for stream in (StreamRedactor(), LiveStreamRedactor()):
            out = stream.feed(encoded[:cut]) + stream.feed(encoded[cut:]) + stream.flush()
            assert _parses(out, level), (cut, type(stream).__module__, encoded)


def check_splits(text: str) -> None:
    """Each level of *text* streams as the whole text redacts it, cut in two anywhere."""
    for encoded, _decode in _levels(text):
        whole = redact(encoded)[0]
        for cut in range(len(encoded) + 1):
            for stream in (StreamRedactor(), LiveStreamRedactor()):
                out = stream.feed(encoded[:cut]) + stream.feed(encoded[cut:]) + stream.flush()
                assert out == whole, (cut, type(stream).__module__, encoded)


@pytest.mark.parametrize("start", range(0, 4 * len(NAMES), len(NAMES)))
def test_a_json_text_inside_a_json_string_redacts_as_the_text_written_directly(start: int) -> None:
    for seed in range(start, start + len(NAMES)):
        check_whole(oracle_text(seed), known=PARSE_EXCEPTIONS.get(seed, (range(0), ""))[0])


@pytest.mark.parametrize("seed", range(24))
def test_a_json_text_inside_a_json_string_streams_as_its_whole_text(seed: int) -> None:
    check_splits(oracle_text(seed))


#: Seeds whose redacted text does not decode, with the levels and why; main's output
#: there does not decode either. A labelled value holding an escaped quote is masked up
#: to that quote's backslash, at each level, as main does at levels 0 and 1. And where
#: the decoded reading's own masks do not cover a value the text as written masks after a
#: credential name, that mask stays as main gives it: a short value its escapes write
#: longer, or a literal or number main reads on through an escaped line break, masked
#: with a part of the escape after it.
PARSE_EXCEPTIONS = {
    11: (range(1, 2), "a literal main reads on through an escaped line break"),
    125: (range(4), "a labelled value holds an escaped quote"),
    200: (range(4), "a labelled value holds an escaped quote"),
    201: (range(4), "a labelled value holds an escaped quote"),
}


@pytest.mark.parametrize("start", range(0, 4 * len(NAMES), len(NAMES)))
def test_a_json_text_still_parses_at_each_level_once_redacted(start: int) -> None:
    for seed in range(start, start + len(NAMES)):
        known = PARSE_EXCEPTIONS.get(seed, (range(0), ""))[0]
        check_parses(oracle_text(seed), known=frozenset(known))


@pytest.mark.parametrize("seed", [20, 27, 54, 88, 99])
def test_a_json_text_three_levels_deep_still_parses_streamed_in_two_chunks(seed: int) -> None:
    check_split_parses(oracle_text(seed), 3)


@pytest.mark.parametrize("number", NUMBERS)
@pytest.mark.parametrize("name", ["X-API-Key", "Private-Token", "api_key", "password"])
def test_a_number_inside_a_json_string_is_masked_as_written_directly(
    name: str, number: str
) -> None:
    text = "{" + json.dumps(name) + ": " + number + "}"
    direct = redact(text)[0]
    assert json.loads(direct)[name] in (json.loads(number), "[REDACTED: credential]")
    check_whole(text)
    check_parses(text)
    log = json.dumps({"log": text})
    for run in (redact, redact_credentials):
        assert json.loads(run(log)[0])["log"] == direct, run.__name__


@pytest.mark.parametrize("escape", ["\t", "\n", "\r", "中文", "é"])
def test_a_secret_after_an_escape_the_json_text_holds_is_masked_two_levels_deep(
    escape: str,
) -> None:
    # Written directly, the text is read decoded too, so the secret access key after its
    # own escape pairs with the key ID; two levels deep that takes a third reading.
    secret = synth(40, ALNUM, 30)
    text = json.dumps({"note": "x" + escape + secret, "id": aws_key_id("AKIA", 43)})
    assert secret not in redact(text)[0]
    check_whole(text)
    check_splits(text)


@pytest.mark.parametrize(
    "value", ["secret_key=" + synth(18, ALNUM, 50), "password: " + synth(20, ALNUM, 51)]
)
@pytest.mark.parametrize("end", ["", '\\"' + synth(5, ALNUM, 52), "\\" + synth(5, ALNUM, 53)])
def test_a_mask_leaves_whole_the_backslashes_that_write_a_closing_quote(
    value: str, end: str
) -> None:
    # Two levels deep the value ends in a run of backslashes and a quote: masked with a
    # part of that run, the quote would close the string a level up once decoded.
    check_whole(json.dumps({"x": value + end}))


@pytest.mark.parametrize("value", [synth(8, ALNUM, 55), synth(14, ALNUM, 56)])
def test_a_line_of_a_json_text_that_is_one_string_keeps_the_mask_it_gets_written_directly(
    value: str,
) -> None:
    # Its value ends in an escaped quote: one level down the mask takes the backslash of
    # that escape and stops inside the run of backslashes before the quote, as main's does.
    line = 'DB_PASSWORD="' + value + '\\"&DKRY"'
    assert value not in redact(json.dumps(line))[0]
    check_whole(line)


@pytest.mark.parametrize("value", [synth(3, ALNUM, 57), synth(14, ALNUM, 58)])
@pytest.mark.parametrize("indent", [None, 2])
@pytest.mark.parametrize("before", ["1", "-2.5e3", "true", "null", "[1]", '{"a": "b"}', '"x"', ""])
def test_a_string_after_any_value_of_an_array_reads_as_written_directly(
    before: str, indent: int | None, value: str
) -> None:
    # Two levels deep, a mask that took a part of the backslashes before the string's
    # closing quote would leave that level a text that does not decode as JSON. A value
    # too short to mask written directly is one main masks there with two of those
    # backslashes, which no decoded mask covers: that mask stays, as on main, and so
    # does the level that does not decode.
    items = [json.loads(before)] if before else []
    text = json.dumps({"a": [*items, "password=" + value]}, indent=indent)
    check_whole(text, known=range(2, 3) if len(value) < 8 else range(0))
    if indent is None:
        check_splits(text)


@pytest.mark.parametrize("value", ["é", "\u2028Ob2", "\U0001f600", "\\nds", "中文"])
@pytest.mark.parametrize("name", ["password", "api_key", "X-API-Key", "github_token"])
def test_a_short_value_its_escapes_write_longer_keeps_the_mask_of_the_text_as_written(
    name: str, value: str
) -> None:
    # Written as it is, the value is too short to mask; its escapes write it longer, and
    # the text as written masks it there. The decoded reading reads the short value after
    # a credential name, which decides nothing, so that mask stays, as on main; each
    # level still decodes. Imported here, so the module still collects on main.
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    text = json.dumps({name: value}, ensure_ascii=False)
    assert redact(text)[0] == text
    for form in (text, json.dumps({name: value})):
        check_whole(form)
        check_parses(form, range(3))
    level = json.dumps(json.dumps({name: value}))
    with escapes_as_written():
        written = redact(level)[0]
    assert (TAG in redact(level)[0]) == (TAG in written)


@pytest.mark.parametrize("code", _CODE)
def test_source_code_in_a_string_leaves_the_members_after_it_read_as_written_directly(
    code: str,
) -> None:
    # The escaped quote that ends the code's member name is a line break only in the
    # reading that decodes it as a quote, never in one that writes it as an escape.
    secret = synth(24, ALNUM, 54)
    text = json.dumps(
        {"a": "{" + json.dumps("m") + ": " + code + "}", "b": "client_secret: é" + secret}
    )
    assert secret not in redact(text)[0]
    check_whole(text)
    for encoded, _decode in _levels(text):
        assert secret not in redact(encoded)[0], encoded


#: The values after an escaped member name the decoded reading reads apart from it
#: (source code, kept as written), and values that look close to code but take the
#: default (a literal, a sign, a bracket, a token the table masks by its shape).
_SOURCE = [
    'os.environ["API_KEY"]', "config.primary_key", "self.api_key", "process.env.API_KEY",
    "$API_KEY", "_api_key", "nullable_key", "true_value", "falsey",
]  # fmt: skip
_DEFAULT = NUMBERS + LITERALS + EMPTY + [
    "-x", '["k"]', '"' + synth(32, ALNUM, 48) + '"', github_classic("ghp_", 49), "null ",
]  # fmt: skip


@pytest.mark.parametrize("value", _SOURCE + _DEFAULT)
def test_source_code_after_an_escaped_member_name_is_the_only_difference(value: str) -> None:
    text = '{"X-API-Key": ' + value + ', "n": 1}'
    check_whole(text, text if value in _SOURCE else None)
    check_splits(text)


@pytest.mark.parametrize("tail", ["\\n  }", ""])
@pytest.mark.parametrize("blank", ["\\t", "\\u0020"])
@pytest.mark.parametrize(
    "value", ["hunter2hunter2", "sk12345678abcdef", "-Secr3tPass99", "false", "123456789012"]
)
def test_a_value_after_a_credential_name_keeps_the_mask_of_the_text_as_written(
    value: str, blank: str, tail: str
) -> None:
    # The decoded reading has no Secret on the value and reads it after a credential
    # name, so it decides nothing: it only adds to what the text as written masks there,
    # a JSON literal or number read on through an escaped line break included. Imported
    # here, so the module still collects on a tree without the switch.
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    text = '{\\"api_key\\":' + blank + value + tail
    with escapes_as_written():
        written = redact(text)[0]
    assert value not in written
    assert redact(text)[0] == written


def _shows(out: str, value: str) -> bool:
    """Whether *out* holds 8 characters of *value* in a row."""
    return any(value[i : i + 8] in out for i in range(len(value) - 7))


def _readers(cuts: list[int]) -> list[tuple[str, Callable[[str], str]]]:
    """The whole-text readers, and both streams fed a text cut at *cuts*."""

    def cut(make: Callable[[], StreamRedactor | LiveStreamRedactor]) -> Callable[[str], str]:
        def run(text: str) -> str:
            s = make()
            at = [0, *(min(c, len(text)) for c in cuts), len(text)]
            return "".join(s.feed(text[a:b]) for a, b in zip(at, at[1:])) + s.flush()

        return run

    return [
        *_whole_runs(),
        ("stream_cut", cut(StreamRedactor)),
        ("live_stream_cut", cut(LiveStreamRedactor)),
    ]


def check_shows_nothing_written_masks(text: str, words: list[str], rng: random.Random) -> None:
    """At levels 0, 1 and 2 of *text*, no reader (:func:`_readers`, the streams cut at two
    points *rng* draws) shows 8 characters of a word in *words* that the same reader
    masks when it reads the text as written only (main's reading)."""
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    for level in range(3):
        encoded = _nested(text, level)
        cuts = sorted(rng.randrange(len(encoded) + 1) for _ in range(2))
        for name, run in _readers(cuts):
            with escapes_as_written():
                written = run(encoded)
            got = run(encoded)
            for word in words:
                assert _shows(written, word) or not _shows(got, word), (name, level, encoded)


@pytest.mark.parametrize("name", NAMES)
def test_a_value_that_starts_or_ends_in_punctuation_shows_nothing_the_text_as_written_masks(
    name: str,
) -> None:
    # A quote's role is read forward, so the quote that opens such a value is never taken
    # for one that closes a member name: the value stays tied to its name.
    rng = random.Random(name)
    for _ in range(4):
        word = synth(rng.choice([12, 20, 32]), ALNUM, rng.randrange(10**6))
        value = edged(rng, word)
        obj = rng.choice([{name: value}, {name: [value]}, {"m": {name: value}, "n": _Raw("1")}])
        check_shows_nothing_written_masks(_dump(obj, rng.choice(_STYLES)), [word], rng)


@pytest.mark.parametrize("lead", ["=", ":", " ="])
@pytest.mark.parametrize("name", ["password", "api_key"])
def test_a_value_after_punctuation_one_level_down_is_masked_by_every_reader(
    name: str, lead: str
) -> None:
    value = "Secr3tPassw0rdXY9"
    text = json.dumps({"log": json.dumps({name: lead + value})})
    for cut in range(len(text) + 1):
        for _name, run in _readers([cut]):
            assert value not in run(text), (_name, cut)


_RUN = '"password":"e{}nhkdbwxrwG8agSDs1y94"'


@pytest.mark.parametrize(
    ("line", "value"),
    [
        pytest.param('{"password":"=Secr3tPassw0rdXY9"}', "Secr3tPassw0rdXY9", id="value-after-="),
        pytest.param(
            '"password":"Secr3tPassw0rdXY9"=done', "Secr3tPassw0rdXY9", id="=-after-quote"
        ),
        pytest.param(
            '"password":"Secr3tPassw0rdXY9":done', "Secr3tPassw0rdXY9", id=":-after-quote"
        ),
        *(
            pytest.param(_RUN.format("\\" * n), "hkdbwxrwG8agSDs1y94", id=f"{n}-backslashes")
            for n in (32, 63, 64, 100)
        ),
    ],
)
def test_a_value_in_one_json_string_is_masked_by_every_reader_at_every_cut(
    line: str, value: str
) -> None:
    # Punctuation right before or after a value's quotes, and a long run of backslashes in
    # the value, leave it masked by every reader.
    text = json.dumps(line)
    for cut in range(len(text) + 1):
        for name, run in _readers([cut]):
            assert not _shows(run(text), value), (name, cut)


def _under(name: str, inner: str, where: str) -> str:
    """The JSON string *inner* as the value of *name*: a JSON member, a member of a
    ``headers`` object, a header line or a YAML line."""
    return {
        "member": json.dumps({name: inner}),
        "headers": json.dumps({"headers": {name: inner}}),
        "line": f"{name}: " + json.dumps(inner),
        "yaml": f"{name.lower()}: " + json.dumps(inner),
    }[where]


@pytest.mark.parametrize("where", ["member", "headers", "line", "yaml"])
@pytest.mark.parametrize("name", ["Cookie", "Set-Cookie"])
def test_a_session_cookie_in_a_json_string_under_a_cookie_name_is_masked_by_every_reader(
    name: str, where: str
) -> None:
    # The decoded reading reads the JSON text inside the string apart from the name around
    # it, so it decides nothing there: the mask the text as written gives stays.
    value = synth(16, ALNUM, 61)
    text = _under(name, json.dumps({"a": f"session={value}; b=1"}), where)
    for cut in range(len(text) + 1):
        for reader, run in _readers([cut]):
            assert value not in run(text), (reader, cut)


def _shaped(rng: random.Random) -> tuple[str, str]:
    """A value shaped like a cookie, a header line, a URL, an env line or a token, and the
    word it hides."""
    word = synth(rng.choice([12, 18, 32]), ALNUM, rng.randrange(10**6))
    return (
        rng.choice(
            [
                f"theme=dark; session={word}; b=1",
                f"sid={word}",
                f"Authorization: Bearer {word}",
                f"X-API-Key: {word}",
                f"https://user:{word}@example.test/p?token={word}",
                f"export API_KEY={word}",
                f"DB_PASSWORD={word}",
                f"password: {word}",
                word,
            ]
        ),
        word,
    )


def nested_text(rng: random.Random) -> tuple[str, list[str]]:
    """A JSON string one to three levels deep, of a generated object whose strings are
    :func:`_shaped`, under a cookie or credential name (:func:`_under`); and the words it
    hides."""
    words: list[str] = []

    def inner(depth: int) -> object:
        if depth == 0:
            value, word = _shaped(rng)
            words.append(word)
            return value
        obj: dict[str, object] = {rng.choice(["a", "x", "msg"] + NAMES): inner(depth - 1)}
        if rng.random() < 0.5:
            obj = {"n": _Raw("1"), **obj}
        dumped = _dump(rng.choice([obj, [obj]]), rng.choice(_STYLES))
        return dumped if depth == 1 else json.dumps(dumped)

    name = rng.choice(["Cookie", "Set-Cookie", "cookie", *_LABELS])
    levels = rng.randrange(1, 4)
    held = inner(levels)
    return (
        _under(
            name,
            held if isinstance(held, str) else json.dumps(held),
            rng.choice(["member", "headers", "line", "yaml"]),
        ),
        words,
    )


@pytest.mark.parametrize("seed", range(8))
def test_a_json_string_under_a_cookie_or_credential_name_shows_nothing_main_masks(
    seed: int,
) -> None:
    rng = random.Random(569400 + seed)
    for _ in range(12):
        text, words = nested_text(rng)
        check_shows_nothing_written_masks(text, words, rng)


@pytest.mark.parametrize(
    "value", ["arn:aws:iam::123456789012:role/Deployer", "s3://example-bucket/path/to/key"]
)
@pytest.mark.parametrize("shape", ["api_key={}", "Authorization: Bearer {}"])
def test_an_identifier_under_a_label_keeps_the_mask_main_gives_it(value: str, shape: str) -> None:
    # The decoded reading reads the value as an Identifier, which drops that reading's own
    # Secret over it: that decides nothing, so main's mask stays where main gives one (two
    # levels down, where main reads the value on into the escape after it).
    rng = random.Random(56501)
    for text in (json.dumps({"a": shape.format(value)}), json.dumps([shape.format(value)])):
        check_shows_nothing_written_masks(text, [value], rng)


_SESSION = "Qx7Lm9Rt2Vw8Zp4K"


def _cookie_lines(n: int) -> str:
    """*n* characters: Cookie lines whose JSON string writes its quotes behind one more odd
    run of backslashes on each line, for half the text, and lines of ``""`` for the rest."""
    lines, size = [], 0
    while size < n // 2:
        q = "\\" * (2 * len(lines) + 1) + '"'
        lines.append(f'Cookie: "{{{q}a {q}:{q}session={_SESSION}; b=1{q}}}"')
        size += len(lines[-1]) + 1
    return _filled("\n".join(lines), n)


def _filled(text: str, n: int) -> str:
    return (text + '\n""' * ((n - len(text)) // 3 + 1))[:n]


def test_a_text_of_many_quote_levels_redacts_in_linear_time() -> None:
    # Each run of backslashes a quote is written behind is one level of JSON text: a read
    # of one pass per level grows with the levels times the quotes.
    work = []
    for n in (25_000, 50_000, 100_000, 200_000):
        text = _cookie_lines(n)
        assert _SESSION in text
        work.append(package_lines(lambda: redact(text)))
        assert _SESSION not in redact(text)[0]
        assert len(work) == 1 or work[-1] <= work[-2] * 5 // 2, work


@pytest.mark.parametrize("before", ["x:", "x[", "x,", "x{"])
def test_an_escaped_name_after_a_string_that_ends_in_a_delimiter_still_parses(
    before: str,
) -> None:
    # The quote that closes the string before the name is read as closing it, whatever
    # character the string ends in, so the masked number is spelled as a JSON string.
    text = '{"a": ' + json.dumps(before) + ', "X-API-K\\u0065y": 123456789}'
    check_parses(text, range(3))
    for level in range(3):
        for name, run in _whole_runs():
            assert "123456789" not in run(_nested(text, level)), (name, level)


#: What joins two labelled values on one JSON string's lines: escapes the decoded reading
#: reads as a line break or a blank, a blank, a comma, and an escaped backslash and ``n``.
_JOINS = ["\n", "\r\n", "\t", "\n\n", " ", ", ", "; ", "\\n"]


@pytest.mark.parametrize("name", ["password", "api_key", "access_token", "client_secret", "token"])
def test_a_value_beside_another_labelled_value_shows_nothing_the_text_as_written_masks(
    name: str,
) -> None:
    # A Secret the decoded reading finds on one value drops the text as written's mask
    # only where it covers all of that mask but quotes, blanks and escapes, so a mask the
    # text as written reads on into another value keeps that value too.
    rng = random.Random(name)
    for _ in range(24):
        first = rng.choice(
            [
                str(rng.randrange(10**11, 10**13)),
                synth(rng.choice([10, 18]), ALNUM, rng.randrange(10**6)),
                edged(rng, synth(18, ALNUM, rng.randrange(10**6))),
            ]
        )
        second = synth(18, ALNUM, rng.randrange(10**6))
        other = rng.choice(
            ["DB_PASSWORD", "password", "token", "secret_key", "AWS_SECRET_ACCESS_KEY"]
        )
        sep = rng.choice([":", ": ", "="])
        join = rng.choice(_JOINS)
        line = rng.choice(
            [
                f'x{join}"{name}"{sep}{first}{rng.choice(_JOINS)}key:{join}{other}={second}',
                f"{name}{sep}{first}{join}{other}{sep}{second}",
            ]
        )
        check_shows_nothing_written_masks(json.dumps({"log": line}), [first, second], rng)


@pytest.mark.parametrize(
    "line",
    [
        'x\r\n"access_token": false\r\nkey:\r\ntoken=KnjiZIRmL3LVFjFh6k',
        'x\t"api_key": null\nkey:\tsecret_key=DIcGDvYl4d3huCz8o6',
        'x\t"token":9161003370953\r\nkey:\r\npassword=EZ38IGqXWrZWxLeltH',
        'x "password":false\\nkey:\tAWS_SECRET_ACCESS_KEY=soaeiYUuXeuEETH4Wi',
    ],
)
def test_a_literal_or_number_before_another_labelled_value_stays_masked(line: str) -> None:
    # The text as written masks from the first value to the end of the string; the
    # decoded reading masks only the second (or only the first), which decides neither
    # the literal nor the rest, so the text as written's mask stays.
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    text = json.dumps({"log": line})
    first = line.split(":", 1)[1].split("\\")[0].split("\r")[0].split("\n")[0].strip()
    second = line[-18:]
    for name, run in _whole_runs():
        out = run(text)
        assert first not in out and not _shows(out, second), (name, out)
    for cut in range(len(text) + 1):
        for name, run in _readers([cut]):
            with escapes_as_written():
                written = run(text)
            got = run(text)
            assert first in written or first not in got, (name, cut, got)
            assert _shows(written, second) or not _shows(got, second), (name, cut, got)


@pytest.mark.parametrize(
    ("gap", "syntax"),
    [
        ("\\u00e9", False),
        ('\\"\\n \\t\\r"', True),
        ('\\\\\\"\\\\n', True),
        ("\\u0022\\u000A\\u0020", True),
        ("\\u0041", False),
        ("\\/", False),
        ("\\b", False),
        ("\\z", False),
        ("\\uzzzz", False),
        ("\\u12g4", False),
        ("\\u   \\z", False),
        ("\\u12", False),
    ],
)
def test_only_an_escape_of_a_quote_or_blank_counts_beside_a_decoded_mask(
    gap: str, syntax: bool
) -> None:
    # Any other escape stands for a character of a value (``\u0041`` is ``A``, and
    # ``\uzzzz`` decodes to itself), which the decoded reading has not decided, so the
    # mask the text as written gives over it stays.
    from kiro_crew.security.redaction_structured.engine import _only_json_around

    assert _only_json_around(gap, 0, len(gap)) is syntax
