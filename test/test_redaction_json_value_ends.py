"""A named value of a JSON member is masked to the quote that closes it, its length counted
as JSON decodes it, and a ``curl -u`` password is masked in a command that a quote starts."""

from __future__ import annotations

import json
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
    "quote and comma": f'{_HEAD}", "{_TAIL}',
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
    "said": 'the "curl" tool takes -u bob:xyz',
    "n": 12345,
}


def _event(data: Any) -> str:
    return mcp_event_text("gh", {"eventId": "e1", "name": "push", "data": data})


_HELD = {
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


@pytest.mark.parametrize("held", _HELD.values(), ids=_HELD)
@pytest.mark.parametrize("value", _VALUES.values(), ids=_VALUES)
def test_a_named_value_is_masked_to_the_quote_that_closes_it(value: str, held: Any) -> None:
    text = held({"password": value, **_KEPT})
    want = held({"password": _TAG, **_KEPT})
    assert redact(text) == want
    for step in (1, 7, 4096):
        assert _in_steps(text, step) == want, step


@pytest.mark.parametrize("name", ["password", "api_key", "client_secret", "DB_PASSWORD"])
def test_a_stream_cut_anywhere_in_a_named_value_masks_it_whole(name: str) -> None:
    text = json.dumps({name: _VALUES["backslash and quote"], "n": 1})
    for cut in range(1, len(text)):
        stream = StreamRedactor()
        shown = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
        assert shown == json.dumps({name: _TAG, "n": 1}), cut


@pytest.mark.parametrize("held", _HELD.values(), ids=_HELD)
@pytest.mark.parametrize(
    "command",
    [
        "curl -u bob:{} https://x.example",
        '"curl -u bob:{} https://x.example"',
        'run "curl -u bob:{} https://x.example"',
        'one two three four "curl -u bob:{} https://x.example"',
        'run"curl -u bob:{} https://x.example',
        "run 'curl -u bob:{} https://x.example'",
        "run \"curl -u 'bob:{}' https://x.example\"",
    ],
)
def test_a_curl_password_is_masked_in_a_command_a_quote_starts(command: str, held: Any) -> None:
    text = held({"cmd": command.format(_TAIL), **_KEPT})
    want = held({"cmd": command.format(_TAG), **_KEPT})
    assert redact(text) == want
    for step in (1, 7, 4096):
        assert _in_steps(text, step) == want, step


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
        json.dumps({"a": "curl -s https://x.example", "b": f"-u bob:{_TAIL}"}),
        f'"curl -s https://x.example" and then -u bob:{_TAIL}',
        "\"curl\" is a tool, and 'mysql' takes -u bob:" + _TAIL,
    ],
)
def test_words_a_mask_and_an_open_string_stay_as_they_are(text: str) -> None:
    assert redact(text) == text
    assert _in_steps(text, 1) == text


def test_a_masked_text_is_left_alone() -> None:
    for value in _VALUES.values():
        shown = redact(json.dumps({"password": value, **_KEPT}))
        assert redact(shown) == shown


@pytest.mark.parametrize("rest", ["' ; ls -l ; echo '", "$(id)", "`id`"])
def test_a_command_past_a_quote_in_a_value_stays_visible(rest: str) -> None:
    text = f"""echo '{{"password": "{_TAIL}\\"{rest}"}}'"""
    assert redact(text) == text.replace(_TAIL + "\\", _TAG)


@pytest.mark.parametrize("value", [f"{_HEAD}\"it's{_TAIL}", f"{_HEAD}'\"a & b{_TAIL}"])
def test_an_apostrophe_alone_does_not_end_a_value(value: str) -> None:
    assert redact(json.dumps({"password": value})) == json.dumps({"password": _TAG})
