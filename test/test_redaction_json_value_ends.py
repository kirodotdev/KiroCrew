"""A named value of a JSON member is masked to the quote that closes it, its length counted
as JSON decodes it."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import pytest

from kiro_crew.channel_host.deliver import mcp_event_text
from kiro_crew.security import StreamRedactor, redact
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

_TAG = "[REDACTED: credential]"
_HEAD, _TAIL = synth(6, ALNUM, 5), synth(10, ALNUM, 6)
_VALUES = {
    "quote inside": f'{_HEAD}"{_TAIL}',
    "quote first": f'"{_TAIL}',
    "quote last": f'{_TAIL}"',
    "short before the quote": f'a"{_TAIL}',
    "quote and comma": f'{_HEAD}","{_TAIL}',
    "backslash and quote": f'{_HEAD}\\"{_TAIL}',
    "backslash last": f"{_TAIL}\\",
    "line break and quote": f'{_HEAD}\n"{_TAIL}',
    "Chinese": "密" * 100,
    "longest Chinese": "密" * 512,
    "emoji": "\U0001f600" * 100,
}
#: Text that must stay as it is.
_KEPT = {
    "path": "C:\\npassword=release-notes-only",
    "file": "hf_models\\checkpoints\\model.bin",
    "releaseVersion": "1.2",
    "said": 'the "ls" tool takes -a',
    "n": 12345,
}


def _event(data: Any) -> str:
    return mcp_event_text("gh", {"eventId": "e1", "name": "push", "data": data})


_HELD: dict[str, Any] = {
    "JSON": json.dumps,
    "JSON as UTF-8": lambda data: json.dumps(data, ensure_ascii=False),
    "JSON in JSON": lambda data: json.dumps({"raw": json.dumps(data)}),
    "event": _event,
    "saved event": lambda data: json.dumps({"content": _event(data)}),
}


def _in_steps(text: str, step: int) -> str:
    stream = StreamRedactor()
    shown = "".join(stream.feed(text[i : i + step]) for i in range(0, len(text), step))
    return shown + stream.flush()


def _same(shown: str, want: str) -> None:
    """Fail at the first difference: pytest's own diff of two long lines takes minutes."""
    if shown != want:
        at = len(os.path.commonprefix([shown, want]))
        pytest.fail(f"at {at}: {shown[at : at + 60]!r}, not {want[at : at + 60]!r}")


def _steps(text: str) -> tuple[int, ...]:
    """The stream steps a text is read in: a long one, slow in small steps, in larger ones."""
    return (1, 7, 4096) if len(text) < 1500 else (97, 4096)


@pytest.mark.parametrize("held", _HELD.values(), ids=_HELD)
@pytest.mark.parametrize("value", _VALUES.values(), ids=_VALUES)
def test_a_named_value_is_masked_to_the_quote_that_closes_it(value: str, held: Any) -> None:
    text = held({"password": value, **_KEPT})
    want = held({"password": _TAG, **_KEPT})
    _same(redact(text), want)
    for step in _steps(text):
        _same(_in_steps(text, step), want)


@pytest.mark.parametrize("name", ["password", "api_key", "client_secret", "DB_PASSWORD"])
def test_a_stream_cut_anywhere_in_a_named_value_masks_it_whole(name: str) -> None:
    text = json.dumps({name: _VALUES["backslash and quote"], "n": 1})
    for cut in range(1, len(text)):
        stream = StreamRedactor()
        shown = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
        _same(shown, json.dumps({name: _TAG, "n": 1}))


@pytest.mark.parametrize(
    "text",
    [
        json.dumps({"password": 'your "password" here'}),
        json.dumps({"password": '"', "file": "a.txt"}),
        json.dumps({"password": _TAG, "said": 'a "b" c'}),
        json.dumps({"password": "密" * 513}),
        '{"password": "ab\\"cd',
        json.dumps({"password": '"${DB_PASSWORD}"'}),
        json.dumps({"password": '" + getpass() + "'}),
    ],
)
def test_words_a_mask_and_an_open_string_stay_as_they_are(text: str) -> None:
    _same(redact(text), text)
    _same(_in_steps(text, 1), text)


def test_a_masked_text_is_left_alone() -> None:
    for value in _VALUES.values():
        shown = redact(json.dumps({"password": value, **_KEPT}))
        _same(redact(shown), shown)


#: What a shell runs, or reads as another word, once a quote before it closed its string.
_RUN = [
    " ; id ; ",
    ";id;",
    "|id",
    "&&id",
    ">out",
    "<in",
    " /srv",
    "\t/srv",
    "$(id)",
    "`id`",
    "${x:-y}",
    "$IFS",
    "'$IFS'-o'$IFS'/srv/f'$IFS'",
    "$1",
    "$[1]",
    "%TEMP%",
    "%%TEMP%",
    "%TEMP%%",
    "\\u0024IFS",
    "' ; id ; echo '",
    "\\nid\\n",
    "\\tid",
    "\\x20id",
    "\\40id",
    "\\u0026id",
    "\\\\nid",
]
#: A command line written around JSON, by the quoting the JSON stands in.
_LINES = {
    "single quotes": "echo '{}'",
    "double quotes": 'echo "{}"',
    "no quotes": "echo {}",
    "escapes decoded": "bash -c $'echo {}'",
    "after a comment": '# don\'t\necho "{}"',
    "far before": "echo '" + "x" * 3000 + "{}'",
}


@pytest.mark.parametrize("line", _LINES.values(), ids=_LINES)
@pytest.mark.parametrize("run", _RUN)
def test_a_command_past_a_quote_in_a_value_stays_visible(run: str, line: str) -> None:
    # The JSON's own quotes and one inside its string, plain or escaped for the shell.
    for quote, inner in (('"', '\\"'), ('\\"', '\\\\\\"')):
        for first in (_TAIL, "ab", "a b"):  # a value up to the quote the gate takes, and two not
            body = f"{{{quote}password{quote}: {quote}{first}{inner}{run}{quote}}}"
            text = line.replace("{}", body)
            for shown in (redact(text), *(_in_steps(text, step) for step in _steps(text))):
                _same(shown, text.replace(_TAIL, _TAG))


@pytest.mark.parametrize("line", _LINES.values(), ids=_LINES)
@pytest.mark.parametrize("run", [*_RUN, "\nid\n"])
def test_a_command_held_in_json_keeps_what_it_runs_visible(run: str, line: str) -> None:
    command = line.replace("{}", f'{{"password": "{_TAIL}\\"{run}"}}')
    text = json.dumps({"command": command})
    want = json.dumps({"command": command.replace(_TAIL, _TAG)})
    for shown in (redact(text), *(_in_steps(text, step) for step in _steps(text))):
        _same(shown, want)


def test_a_long_run_of_percent_signs_names_nothing() -> None:
    # 512 characters are masked whole; the long one is over the limit, so it is kept.
    for count, shown in ((509, _TAG), (400_000, None)):
        value = 'ab"' + "%" * count
        _same(redact(json.dumps({"password": value})), json.dumps({"password": shown or value}))


def test_json_stays_valid_where_a_mask_ends_at_the_first_quote() -> None:
    data = {"password": f'{_TAIL}"x ; ls', "n": 1}
    want = {**data, "password": f'{_TAG}"x ; ls'}
    for held in (_HELD["JSON"], _HELD["JSON in JSON"]):
        _same(redact(held(data)), held(want))


def test_a_value_of_escapes_that_decode_to_escapes_is_decoded_a_few_times_only() -> None:
    # Each decoding of ``\\u005cu005c/`` turns one escape into the start of the next.
    for depth, shown in ((3, ""), (1200, '\\"\\' + "u005c" * 1200 + "/")):
        text = f'{{"password": "{_TAIL}\\"\\{"u005c" * depth}/"}}'
        _same(redact(text), f'{{"password": "{_TAG}{shown}"}}')


def _nested(data: Any) -> str:
    return json.dumps({"raw": json.dumps(data), "k": "v"})


_LEVELS = {"level 0": json.dumps, "level 1": _nested}
_RUNS = {f"{n} backslashes": "\\" * n for n in (1, 2, 3, 32)}
_INSIDE = {
    "quote": '"',
    "apostrophe": "'",
    "apostrophe and blank": "' ",
    "quote and apostrophe": "\"it's",
    "blank and quote": ' "',
    **_RUNS,
    **{f"{name} and quote": run + '"' for name, run in _RUNS.items()},
    "\\u text": "\u00e9\u5bc6",
    "\\u text and quote": '\u00e9"\u5bc6',
    "surrogate pair": "\U0001f600",
    "surrogate pair and quote": '\U0001f600"',
}
_FILLS = {"ASCII": "7", "\\u text": "\u5bc6", "surrogate pair": "\U0001f600", "backslash": "\\"}
_TABLE = {
    **{name: _HEAD + inside + _TAIL for name, inside in _INSIDE.items()},
    **{f"{name} last": _HEAD + _TAIL + run for name, run in _RUNS.items()},
    **{f"512 of {name}": _TAIL + fill * (512 - len(_TAIL)) for name, fill in _FILLS.items()},
    "512 with a quote": f'"{_TAIL}' + "\u5bc6" * (511 - len(_TAIL)),
    "499 with 32 backslashes": "Zq8v" * 116 + "Z" + "\\" * 32 + "a1",
    # Over the limit, but the part before the quote is a value: no part of it is left.
    "513 with a quote": f'{_HEAD}"' + "\u5bc6" * (512 - len(_HEAD)),
    "613 with a quote after 512": "\u5bc6" * 512 + '"' + "\u5bc6" * 100,
    "quote before an escaped slash": f'{_HEAD}"x"y\\/{_TAIL}',
    "2 backslashes and quote before an escaped slash": f'{_HEAD}"x\\\\"y\\/{_TAIL}',
    "6 with a quote": 'x7"Q9z',
    "6 with a blank and a quote": 'x "Q9z',
    "6 of \\u text with a quote": 'x"' + "\u5bc6" * 4,
}


@pytest.mark.parametrize("held", _LEVELS.values(), ids=_LEVELS)
@pytest.mark.parametrize("value", _TABLE.values(), ids=_TABLE)
def test_no_part_of_a_json_value_shows(value: str, held: Any) -> None:
    text = held({"user": "bob", "password": value, "n": 1, "path": "a\\b"})
    want = held({"user": "bob", "password": _TAG, "n": 1, "path": "a\\b"})
    _same(redact(text), want)
    _same(redact(want), want)
    for step in _steps(text):
        _same(_in_steps(text, step), want)


@pytest.mark.parametrize("held", _LEVELS.values(), ids=_LEVELS)
@pytest.mark.parametrize("fill", _FILLS.values(), ids=_FILLS)
def test_a_json_value_over_the_limit_is_kept(fill: str, held: Any) -> None:
    # The limit: 513 decoded characters are no written credential.
    text = held({"user": "bob", "password": _TAIL + fill * (513 - len(_TAIL)), "n": 1})
    for shown in (redact(text), *(_in_steps(text, step) for step in _steps(text))):
        _same(shown, text)


@pytest.mark.parametrize("held", _LEVELS.values(), ids=_LEVELS)
@pytest.mark.parametrize(
    "value", ['x7"Q9', 'x "Q9', 'x"' + "\u5bc6" * 3, f'"{_TAIL}' + "\u5bc6" * (512 - len(_TAIL))]
)
def test_a_json_value_with_a_quote_outside_the_limits_is_kept(value: str, held: Any) -> None:
    # The limits: 5 and 513 decoded characters, however many they are written in.
    text = held({"user": "bob", "password": value, "n": 1})
    for shown in (redact(text), *(_in_steps(text, step) for step in _steps(text))):
        _same(shown, text)


@pytest.mark.parametrize("held", _LEVELS.values(), ids=_LEVELS)
@pytest.mark.parametrize("fill", ["7", "\u5bc6", "\U0001f600"], ids=ascii)
@pytest.mark.parametrize("size", [6, 100, 512, 513])
def test_the_part_before_a_command_is_measured_as_json_decodes_it(
    size: int, fill: str, held: Any
) -> None:
    part = "Zq8v" + fill * (size - 4)
    text = held({"user": "bob", "password": f'{part}"x ; ls', "n": 1})
    want = held({"user": "bob", "password": f'{_TAG if size <= 512 else part}"x ; ls', "n": 1})
    for shown in (redact(text), *(_in_steps(text, step) for step in _steps(text))):
        _same(shown, want)


def _u(text: str) -> str:
    return "".join(f"\\u{ord(ch):04x}" for ch in text)


#: The parts of a value before and after its first quote, as JSON writes them: plain, then
#: with ``\u`` escapes. ``\x20`` is no JSON escape, so its backslash stays as it is.
_BEFORE = {
    "short": ("ab", _u("ab")),
    "long enough": ("Zq8vLm5PxR", _u("Zq8vLm5PxR")),
    "over 512 written": ("Zq8v" + "\\/7" * 200, _u("\u5bc6" * 100)),
    "holds a blank": ("a b", _u("a b")),
}
_AFTER = {
    "safe": (_TAIL, _u(_TAIL)),
    "blank": (" /srv", _u(" /srv")),
    "shell sign": (";id", _u(";id")),
    "one percent sign": (f"{_TAIL}%", _u(f"{_TAIL}%")),
    "percent signs last": (f"{_TAIL}%%", _u(f"{_TAIL}%%")),
    "percent signs inside": (f"x%%{_TAIL}", _u(f"x%%{_TAIL}")),
    "percent name": ("%TEMP%id", _u("%TEMP%id")),
    # At its prompt cmd.exe keeps the first sign and expands the rest.
    "percent sign and name": ("%%TEMP%id", _u("%%TEMP%id")),
    "bad escape": ("\\x20id", "\\x20" + _u("id")),
    "another quote": (f'x\\"{_TAIL}', _u(f'x"{_TAIL}')),
    "backslash and slash": (f"y\\\\/{_TAIL}", _u(f"y\\/{_TAIL}")),
}
#: What is masked, plain (in JSON in JSON too) and with ``\u`` escapes: the whole value, the
#: part before the quote, or none. A short part in ``\u`` escapes is long enough as written.
_MASKED = {
    ("short", "safe"): ("whole", "whole"),
    ("short", "blank"): ("none", "before"),
    ("short", "shell sign"): ("none", "before"),
    ("short", "one percent sign"): ("whole", "whole"),
    ("short", "percent signs last"): ("whole", "whole"),
    ("short", "percent signs inside"): ("whole", "whole"),
    ("short", "percent name"): ("none", "before"),
    ("short", "percent sign and name"): ("none", "before"),
    ("short", "bad escape"): ("none", "before"),
    ("short", "another quote"): ("whole", "whole"),
    ("short", "backslash and slash"): ("whole", "whole"),
    ("long enough", "safe"): ("whole", "whole"),
    ("long enough", "blank"): ("before", "before"),
    ("long enough", "shell sign"): ("before", "before"),
    ("long enough", "one percent sign"): ("whole", "whole"),
    ("long enough", "percent signs last"): ("whole", "whole"),
    ("long enough", "percent signs inside"): ("whole", "whole"),
    ("long enough", "percent name"): ("before", "before"),
    ("long enough", "percent sign and name"): ("before", "before"),
    ("long enough", "bad escape"): ("before", "before"),
    ("long enough", "another quote"): ("whole", "whole"),
    ("long enough", "backslash and slash"): ("whole", "whole"),
    ("over 512 written", "safe"): ("whole", "whole"),
    ("over 512 written", "blank"): ("before", "before"),
    ("over 512 written", "shell sign"): ("before", "before"),
    ("over 512 written", "one percent sign"): ("whole", "whole"),
    ("over 512 written", "percent signs last"): ("whole", "whole"),
    ("over 512 written", "percent signs inside"): ("whole", "whole"),
    ("over 512 written", "percent name"): ("before", "before"),
    ("over 512 written", "percent sign and name"): ("before", "before"),
    ("over 512 written", "bad escape"): ("before", "before"),
    ("over 512 written", "another quote"): ("whole", "whole"),
    ("over 512 written", "backslash and slash"): ("whole", "whole"),
    ("holds a blank", "safe"): ("whole", "whole"),
    ("holds a blank", "blank"): ("none", "before"),
    ("holds a blank", "shell sign"): ("none", "before"),
    ("holds a blank", "one percent sign"): ("whole", "whole"),
    ("holds a blank", "percent signs last"): ("whole", "whole"),
    ("holds a blank", "percent signs inside"): ("whole", "whole"),
    ("holds a blank", "percent name"): ("none", "before"),
    ("holds a blank", "percent sign and name"): ("none", "before"),
    ("holds a blank", "bad escape"): ("none", "before"),
    ("holds a blank", "another quote"): ("whole", "whole"),
    ("holds a blank", "backslash and slash"): ("whole", "whole"),
}


@pytest.mark.parametrize("writing", ["plain", "u escapes", "JSON in JSON"])
@pytest.mark.parametrize(("before", "after"), _MASKED, ids=str)
def test_what_is_masked_by_the_parts_around_the_first_quote(
    before: str, after: str, writing: str
) -> None:
    escaped = writing == "u escapes"
    first, rest = _BEFORE[before][escaped], _AFTER[after][escaped]
    shown = {"none": f'{first}\\"{rest}', "before": f'{_TAG}\\"{rest}', "whole": _TAG}

    def held(value: str) -> str:
        text = f'{{"password": "{value}", "n": 1}}'
        return json.dumps({"raw": text}) if writing == "JSON in JSON" else text

    text, want = held(shown["none"]), held(shown[_MASKED[before, after][escaped]])
    for got in (redact(text), *(_in_steps(text, step) for step in _steps(text))):
        _same(got, want)


@pytest.mark.parametrize(
    "text",
    [
        "bash -c $'echo \\'{\"password\": \"\\';w\\\"hoami\" }\\'\\''",
        '{"password": "\';w\\"hoami" }',
        json.dumps({"raw": '{"password": "\';w\\"hoami" }'}),
    ],
)
def test_a_command_that_starts_before_a_quote_and_ends_after_it_stays_visible(text: str) -> None:
    # In the first one bash runs ``w"hoami"``: the ``;`` before the quote starts it.
    _same(redact(text), text)
    _same(_in_steps(text, 1), text)


@pytest.mark.parametrize("held", _LEVELS.values(), ids=_LEVELS)
@pytest.mark.parametrize("inside", _INSIDE.values(), ids=_INSIDE)
def test_a_json_value_cut_before_its_closing_quote(inside: str, held: Any) -> None:
    # The limit: a string that nothing closes is no value, so it is kept; one that holds a
    # quote is a value up to that quote, and what follows the quote is kept.
    whole = held({"user": "bob", "password": _HEAD + inside + _TAIL})
    text = whole[: whole.index(_TAIL) + 6]
    want = text
    if '"' in inside:
        # A run of 63 backslashes or more is read as itself, not as JSON escapes, so there
        # one level of the quote's own escape is masked with the value.
        once = held is json.dumps or "\\" * 63 in text
        quote = '\\"' if once else '\\\\\\"'
        start, end = text.index(_HEAD), text.rindex(quote)
        want = text[:start] + _TAG + text[end:]
    for shown in (redact(text), *(_in_steps(text, step) for step in _steps(text))):
        _same(shown, want)


@pytest.mark.parametrize(
    "value", [_VALUES["quote inside"], f"{_HEAD}\"it's{_TAIL}", "\U0001f600" * 512]
)
def test_json_in_a_json_string_is_masked_in_a_text_read_only_as_written(value: str) -> None:
    async def shown(password: str) -> tuple[str, str]:
        inner = json.dumps({"password": password, "n": 1})
        text = json.dumps({"raw": inner, "pad": "x y " * 70000})
        return text, redact(text)  # on an event loop, a text over 256 KiB

    _same(asyncio.run(shown(value))[1], asyncio.run(shown(_TAG))[0])
