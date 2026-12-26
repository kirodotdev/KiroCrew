"""The credential plan reads the JSON of an MCP event line with its escapes decoded."""

from __future__ import annotations

import itertools
import json
from typing import Any

import pytest

from kiro_crew import redaction_seams
from kiro_crew.channel_host.deliver import mcp_event_text
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

_EVENT_LINES = "kiro_crew.security.redaction_structured.event_lines"
_TOKEN = "hf_" + synth(34, ALNUM)
_TAG = "[REDACTED: credential]"
_PEM_BODY = [synth(64, ALNUM, 3), synth(64, ALNUM, 4)]
_PEM = ["-----BEGIN RSA " + "PRIVATE KEY-----", *_PEM_BODY, "-----END RSA " + "PRIVATE KEY-----"]
_SECRETS = {
    "token": (_TOKEN, _TOKEN),
    "assignment": ("password=" + synth(20), synth(20)),
    "bearer": ("Authorization: Bearer " + synth(40), synth(40)),
    "curl": ("curl -u bob:" + synth(16) + " https://x.example", synth(16)),
    "private key": ("\n".join(_PEM), _PEM_BODY[1]),
}
_BEFORE = ("", "\n", "\r\n", "\t", "\x1b", "é", '"', "\\", " ")
_AFTER = ("", "\n", " end", '"')
#: Text a reader must get back exactly: brackets, escapes, numbers, names.
_REST = {"path": "results[0].id", "s": 'a\nb\t"c" \\ é 😀', "n": 12345, "t": True, "z": None}
_HOLDERS = {
    "string": lambda s: {"a": s},
    "nested": lambda s: {"o": {"p": [{"q": s}]}},
    "name": lambda s: {s: "v"},
    "JSON text": lambda s: {"raw": json.dumps({"a": s, "b": 1})},
}


def _line(data: Any) -> str:
    return mcp_event_text("gh", {"eventId": "e1", "name": "push", "data": data})


def _data(line: str) -> str:
    return line.partition("[event e1] ")[2]


@pytest.mark.parametrize("holder", _HOLDERS.values(), ids=_HOLDERS)
@pytest.mark.parametrize("said, secret", _SECRETS.values(), ids=_SECRETS)
def test_an_escape_hides_no_credential_and_nothing_else_changes(
    holder: Any, said: str, secret: str
) -> None:
    for before, after in itertools.product(_BEFORE, _AFTER):
        text = f"word{before}{said}{after}"
        if secret in redact(text):
            continue  # Shown in a plain row too, so this is not about the line.
        line = _line({**holder(text), "rest": _REST})
        shown = redact(line)
        assert secret not in shown, (before, after)
        got = json.loads(_data(shown))
        assert got["rest"] == _REST
        assert redact(shown) == shown


@pytest.mark.parametrize("before", _BEFORE[1:])
def test_only_the_value_is_replaced(before: str) -> None:
    line = _line({"a": f"x{before}{_TOKEN}\ny", "b": 1})
    assert redact(line) == line.replace(_TOKEN, _TAG)


def test_a_named_value_is_masked_to_the_quote_that_closes_it() -> None:
    secret = 'ab"cdefgh\\123xyz'
    shown = redact(_line({"password": secret, "next": "keep [me]"}))
    assert json.loads(_data(shown)) == {"password": _TAG, "next": "keep [me]"}


def test_a_key_sent_as_a_list_of_lines_is_masked_in_each() -> None:
    shown = json.loads(_data(redact(_line({"key": _PEM, "next": "keep"}))))
    assert shown == {"key": [_PEM[0], _TAG, _TAG, _PEM[-1]], "next": "keep"}


def test_a_key_line_that_ends_its_string_leaves_the_json_closed() -> None:
    line = _line({"a": f"x\n{_PEM[0]}"})
    assert redact(line) == line


def test_a_private_key_with_no_end_masks_what_follows_and_stays_json() -> None:
    shown = redact(_line({"key": "\n".join(_PEM[:-1]), "next": "after", "n": 7}))
    assert not any(part in shown for part in _PEM_BODY)
    assert json.loads(_data(shown))


@pytest.mark.parametrize("data", [f"a\n{_TOKEN}", [f"a\n{_TOKEN}", 1]], ids=["string", "list"])
def test_data_that_is_no_object_is_read(data: Any) -> None:
    line = _line(data)
    assert redact(line) == line.replace(_TOKEN, _TAG)


def test_a_line_cut_inside_its_json_is_read_to_the_cut() -> None:
    line = _line({"a": f"x\n{_TOKEN} " + "word\n" * 3000})
    assert not line.endswith("}")
    for end in ("", "\\", "\\u", "\\u00"):
        assert redact(line + end) == (line + end).replace(_TOKEN, _TAG)


def test_a_line_written_into_json_again_is_read() -> None:
    row = {"role": "user", "content": _line({"a": f"x\n{_TOKEN}"}), "ts": "t"}
    for _ in range(2):
        shown = redact(json.dumps(row))
        want = {**row, "content": str(row["content"]).replace(_TOKEN, _TAG)}
        assert json.loads(shown) == want
        row = {"content": json.dumps(row)}


def test_the_other_lines_and_a_text_without_the_frame_are_read_as_before() -> None:
    line = _line({"a": f"x\n{_TOKEN}"})
    data = _data(line)
    assert redact(data) == data
    assert redact(f"{data}\n{line}\n{data}") == f"{data}\n{redact(line)}\n{data}"
    path = f"C:\\n{_TOKEN}"
    assert redact(path) == path


def test_plain_text_after_the_frame_is_read_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    texts = [
        f'he said "x" and password={synth(20)} "y"',
        f'{{"a" see {_PEM[0]} "b" {_PEM_BODY[0]} "c" {_PEM_BODY[1]}',
    ]
    lines = [_line({"text": text}) for text in texts]
    shown = [redact(line) for line in lines]
    monkeypatch.setattr(f"{_EVENT_LINES}.holds_event_line", lambda _text: False)
    assert shown == [redact(line) for line in lines]


def test_off_the_line_is_shown_as_sent() -> None:
    line = _line({"a": f"x\n{_TOKEN}", "password": "plain-words-here-123"})
    before = redaction_seams.published_off()
    redaction_seams.publish(True)
    try:
        with redaction_seams.output_seam(redaction_seams.TRANSCRIPT):
            assert redact(line) == line
    finally:
        redaction_seams.publish(before)


def test_a_reading_that_fails_masks_the_data(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(_text: str) -> Any:
        raise RuntimeError

    monkeypatch.setattr(f"{_EVENT_LINES}._strings", _boom)
    shown = redact(f"before\n{_line({'a': _TOKEN})}\nafter")
    assert shown == (
        "before\n[MCP event, untrusted] [gh push] [event e1] "
        "[REDACTED: redaction unavailable]\nafter"
    )


def test_many_event_lines_join_the_plan_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.security import redaction

    real = redaction._with_view_plan
    joined: list[int] = []

    def _count(text: str, *rest: Any, **named: Any) -> Any:
        joined.append(len(text))
        return real(text, *rest, **named)

    monkeypatch.setattr("kiro_crew.security.redaction._with_view_plan", _count)
    counts = []
    for lines in (2, 40):
        text = "\n".join(_line({"a": f"x\n{_TOKEN}", "n": i}) for i in range(lines))
        joined.clear()
        shown = redact(text)
        assert shown == text.replace(_TOKEN, _TAG)
        counts.append(joined.count(len(text)))
    assert counts[0] == counts[1] > 0


def test_an_event_after_a_plain_one_in_one_written_row_is_read() -> None:
    row = json.dumps({"content": _line({"text": "hello"}) + "\n" + _line({"a": f"x\n{_TOKEN}"})})
    shown = redact(row)
    assert _TOKEN not in shown
    assert json.loads(shown) == json.loads(row.replace(_TOKEN, _TAG))


@pytest.mark.parametrize("first", [{"a": "x"}, {}, [1, 2], {"n": 1}, {"text": "hi"}, {"a": _TOKEN}])
@pytest.mark.parametrize("wraps", [1, 2])
def test_each_event_of_rows_written_on_one_line_is_read(first: Any, wraps: int) -> None:
    rows = [
        _line(first),
        "typed",
        _line({"a": f"x\n{_TOKEN}", **_REST}),
        _line({"b": f"\t{_TOKEN}"}),
    ]
    text = json.dumps({"rows": [{"content": row} for row in rows]})
    want = text.replace(_TOKEN, _TAG)
    if wraps == 2:
        text, want = json.dumps({"out": text}), json.dumps({"out": want})
    assert redact(text) == want
