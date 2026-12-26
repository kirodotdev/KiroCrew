"""A JSON string reads alike however its structural characters are written.

The decoded reading (``readings.json_reading``) reads a member name's closing quote, the
blanks and ``:`` or ``=`` after it and the quote that opens its value as they decode. So
each spelling a JSON string allows for one of those characters (as itself, a short escape
such as ``\\"``, or ``\\uXXXX`` in either case) gives the verdict its usual spelling gives:
what ``json.loads`` reads is what decides.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.acp._dispatch_parts.session_update_parser import _build_tool_call_event
from kiro_crew.acp._dispatch_parts.surfaced_text import derive_edit_diff
from kiro_crew.cron_script_context import _scanned_tool_args
from kiro_crew.history_append import _redact_at_write_boundary
from kiro_crew.onboarding_scan import _refuses_text
from kiro_crew.security import mcp_body_fields
from kiro_crew.security import redact as redact_text
from kiro_crew.security.exfil import refuses
from kiro_crew.security.redaction import redact_credentials
from kiro_crew.security.redaction_structured import StreamRedactor, redact
from kiro_crew.security.text_redaction import StreamRedactor as LiveStreamRedactor
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

_KEY = synth(32, ALNUM, 91)
#: Each character the decoded reading tests, and every way a JSON string writes it, the
#: way ``json.dumps`` writes it first.
_SPELLINGS = {
    '"': ['\\"', "\\u0022"],
    "'": ["'", "\\u0027"],
    ":": [":", "\\u003a", "\\u003A"],
    "=": ["=", "\\u003d", "\\u003D"],
    " ": [" ", "\\u0020"],
    "\t": ["\\t", "\\u0009"],
    "{": ["{", "\\u007b", "\\u007B"],
    "}": ["}", "\\u007d", "\\u007D"],
    "[": ["[", "\\u005b", "\\u005B"],
    "]": ["]", "\\u005d", "\\u005D"],
    ",": [",", "\\u002c", "\\u002C"],
    "\n": ["\\n", "\\u000a", "\\u000A"],
    "\\": ["\\\\", "\\u005c", "\\u005C"],
    "/": ["/", "\\/", "\\u002f", "\\u002F"],
}
#: Decoded texts, and whether the text masks a value. Code after a header name in double
#: quotes stays, as it does written with ``\\"``; a quoted value is masked. A name in
#: single quotes is read as such a name is when written plainly: masked, code included.
_TEXTS = {
    "code": ('h = {"X-API-Key": config.primary_key}, [x]', False),
    "code_environ": ('get(u, headers={"X-API-Key": os.environ["API_KEY"]})', False),
    "code_tabs_equals": ('{"X-Auth-Token"\t=\tself.api_key}', False),
    "code_on_a_later_line": ('line1\nh = {"X-API-Key" : settings.API_KEY}\n', False),
    "quoted": ('{"X-API-Key": "' + _KEY + '", "n": [1]}', True),
    "quoted_after_tab": ('{"X-API-Key":\t"' + _KEY + '"}', True),
    "single_quoted": ('{"X-API-Key": \'' + _KEY + "'}", True),
    "quoted_beside_a_path": ('{"X-API-Key": "' + _KEY + '", "dir": "C:\\\\b/o"}', True),
    "single_quoted_name": ("{'X-API-Key': config.primary_key}", True),
}


def _written(inner: str, char: str, spelling: str) -> str:
    """*inner* as a JSON member's string value, each *char* in it written as *spelling*
    and every other character as ``json.dumps`` writes it."""
    body = "".join(spelling if c == char else json.dumps(c)[1:-1] for c in inner)
    return '{"content": "' + body + '"}'


def _escaped(inner: str) -> str:
    """*inner* as a JSON member's string value, every character a ``\\uXXXX`` escape."""
    return '{"content": "' + "".join(f"\\u{ord(c):04x}" for c in inner) + '"}'


_CASES = [
    pytest.param(name, char, spelling, id=f"{name}-{ord(char):02x}-{k}")
    for name, (inner, _masked) in _TEXTS.items()
    for char, spellings in _SPELLINGS.items()
    if char in inner
    for k, spelling in enumerate(spellings)
]


def _decoded_output(text: str) -> str:
    out = redact(text)[0]
    assert redact_credentials(text)[0] == out
    for w in (1, 7):
        for stream in (StreamRedactor(), LiveStreamRedactor()):
            fed = "".join(stream.feed(text[k : k + w]) for k in range(0, len(text), w))
            assert fed + stream.flush() == out, (type(stream).__module__, w)
    return json.loads(out)["content"]


@pytest.mark.parametrize(("name", "char", "spelling"), _CASES)
def test_each_spelling_of_a_structural_character_reads_as_the_text_it_decodes_to(
    name: str, char: str, spelling: str
) -> None:
    inner, masked = _TEXTS[name]
    text = _written(inner, char, spelling)
    assert json.loads(text)["content"] == inner
    usual = _decoded_output(_written(inner, char, _SPELLINGS[char][0]))
    assert (usual != inner) is masked
    assert _decoded_output(text) == usual


@pytest.mark.parametrize("name", list(_TEXTS))
def test_a_string_written_all_in_unicode_escapes_reads_as_the_text_it_decodes_to(
    name: str,
) -> None:
    inner, masked = _TEXTS[name]
    usual = _decoded_output(json.dumps({"content": inner}))
    assert (usual != inner) is masked
    assert _decoded_output(_escaped(inner)) == usual


_NAMED = "{\\u0022X-API-Key\\u0022: "


def test_an_edit_under_a_name_in_unicode_escaped_quotes_keeps_its_diff() -> None:
    old, new = _NAMED + "config.primary_key}", _NAMED + "config.backup_key}"
    assert redact(old)[0] == old
    diff = derive_edit_diff({"command": "strReplace", "path": "a.py", "oldStr": old, "newStr": new})
    assert diff == f"--- a.py\n+++ a.py\n@@ -1 +1 @@\n-{old}\n+{new}"


#: Points that store, send or show caller text, each with its answer for text it lets
#: through unchanged.
_POINTS = {
    "refusal gates": lambda text: not refuses(text, redact_text),
    "MCP body field": lambda text: not mcp_body_fields._has_credential(text),
    "import screen": lambda text: not _refuses_text(text),
    "transcript row": lambda text: _redact_at_write_boundary("assistant", text) == text,
    "cron tool call": lambda text: _scanned_tool_args("srv", "create_page", {"content": text})
    == {"content": text},
    "tool call card": lambda text: not _build_tool_call_event(
        {"title": "t", "kind": "other", "toolCallId": "c1", "rawInput": text}, {}
    ).tool_input_redacted,
}


@pytest.mark.parametrize("point", list(_POINTS.values()), ids=list(_POINTS))
@pytest.mark.parametrize("quote", ['\\"', "\\u0022"], ids=["backslash", "unicode"])
def test_code_after_a_header_name_in_escaped_quotes_passes_every_point(point, quote) -> None:
    text = "Build the request headers as {%sX-API-Key%s: config.primary_key}" % (quote, quote)
    assert point(text)
