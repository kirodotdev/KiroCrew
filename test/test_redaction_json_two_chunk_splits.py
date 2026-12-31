"""Every two-chunk split of a JSON text streams as the whole text redacts it.

The decoded reading (``readings.json_reading``) decides a few things from the text around
a point: whether a quote starts a line, where an escape ends, whether an escaped quote
closes a member name. A stream window can end anywhere, so each of these must come out the
same at every split, in both stream redactors.
"""

from __future__ import annotations

import json

import pytest
from redaction_structured_cases import (
    aws_key_id,
    escaped_quotes,
    github_classic,
    github_fine_grained,
    synth,
)

from kiro_crew.security.redaction_structured import StreamRedactor, redact
from kiro_crew.security.text_redaction import StreamRedactor as LiveStreamRedactor
from kiro_crew.testing.synthetic_credentials import ALNUM, aws_secret

_KEY = synth(32, ALNUM, 95)
_SEED_COMMAND = 'curl -u "admin:S3cretPass99" https://h/x'
_SEED_TOKEN = github_classic("ghp_", 11)
_KEY_ID, _SECRET, _PAT = aws_key_id(), aws_secret(), github_fine_grained()


def _escaped(text: str) -> str:
    """*text* with every character written as a ``\\uXXXX`` escape."""
    return "".join(f"\\u{ord(c):04x}" for c in text)


# Each seed holds one decision the decoded reading makes from the text around a point (a
# quote after ``:``/``[``/``,``/``{``, an escape at a window end, a surrogate pair, a
# backslash run, an escaped member name and its value, a JSON number). In the first, a
# JSON string first on its line closes far past the end of a window that cuts it.
_TWO_CHUNK_SEEDS = {
    "string_first_on_its_line": (
        '"curl -u \\"foo:documentation\\" https://example.test/' + "a" * 120 + '",\n'
    ),
    "whole_string_text": json.dumps(_SEED_COMMAND),
    "whole_string_in_blanks": "  " + json.dumps(_SEED_COMMAND) + "  ",
    "ndjson_string_line": json.dumps("ok") + "\n" + json.dumps(_SEED_COMMAND) + "\n",
    "value_after_colon": json.dumps({"content": _SEED_COMMAND}),
    "array_pretty": json.dumps(["x", _SEED_COMMAND], indent=2),
    "member_name": json.dumps({_SEED_COMMAND: 1}),
    "token_after_escape": json.dumps({"o": "ok\n" + _SEED_TOKEN + "\nnext"}),
    "escaped_quote_header": json.dumps({"c": f'curl -H "X-API-Key: {_KEY}" https://h'}),
    "escaped_name_code": (
        'python3 -c "print(get(u, headers={\\"X-API-Key\\": os.environ[\\"API_KEY\\"]}))"'
    ),
    "escaped_name_value": 'x {\\"X-API-Key\\":   \\"' + _KEY + '\\"} y',
    "escaped_member_string": '{"X-API-K\\u0065y": "' + _KEY + '", "n": 1}',
    "escaped_member_password": '{"p\\u0061ssword": "S3cretPass99"}',
    "escaped_member_placeholder": '{"p\\u0061ssword": "<your-password>"}',
    "escaped_member_number": '{"X-API-K\\u0065y": 123456789, "z": 0}',
    "plain_member_number_backslashes": '{"X-API-Key": 123456789, "p": "a\\\\b"}',
    "surrogate_before_token": json.dumps({"o": "\U0001f600 " + _SEED_TOKEN}),
    "u_escape_in_value": '{"o": "token: ' + _KEY[:10] + "\\u002B" + _KEY[10:] + '"}',
    "backslash_run": '{"o": "dir C:\\\\build' + "\\" * 63 + 'npassword=S3cretPass99"}',
    "cookie_after_escape": json.dumps(
        {"o": "HTTP/1.1 200 OK\nCookie: a=1; sessionid=" + _KEY + "\r\nnext"}
    ),
    "name_blanks_then_code": (
        'x = {\\"X-API-Key\\"' + " " * 60 + ': os.environ[\\"API_KEY\\"]' + "z" * 80 + "}"
    ),
    "name_colon_blanks_then_value": (
        'x = {\\"X-API-Key\\":' + " " * 60 + '\\"' + _KEY + '\\"}' + "z" * 80
    ),
    # The same decisions with the name's quotes, the blanks, the ``:`` and the value's
    # quote written as ``\\uXXXX`` escapes or a single quote.
    "unicode_name_code": (
        'python3 -c "h={\\u0022X-API-Key\\u0022: os.environ[\\u0022API_KEY\\u0022]}"'
    ),
    "unicode_blanks_colon_then_code": (
        'x = {\\"X-API-Key\\"' + "\\u0020" * 60 + '\\u003a os.environ[\\"K\\"]' + "z" * 80 + "}"
    ),
    "unicode_name_unicode_value": "x {\\u0022X-API-Key\\u0022: \\u0022" + _KEY + "\\u0022} y",
    "name_unicode_value": 'x {\\"X-API-Key\\":' + "\\u0020" * 60 + "\\u0022" + _KEY + "\\u0022}",
    "name_single_quoted_value": 'x {\\"X-API-Key\\": \'' + _KEY + "'} " + "z" * 80,
    "escaped_member_long_value": (
        '{"X-API-K\\u0065y": "' + _KEY * 8 + '", "n": "' + "q" * 120 + '"}'
    ),
    "escaped_member_blanks": (
        '{"p\\u0061ssword":' + " " * 70 + '"S3cretPass99", "n": "' + "q" * 120 + '"}'
    ),
    "number_then_tail": '{"X-API-K\\u0065y": 123456789' + " " * 60 + ', "z": "' + "q" * 120 + '"}',
    "number_not_json_then_tail": '{"X-API-K\\u0065y": 123456789e' + ", " + "q" * 120 + "}",
    "value_after_long_blanks": (
        '{"content":' + " " * 80 + json.dumps(_SEED_COMMAND) + ', "z": "' + "q" * 120 + '"}'
    ),
    # More blanks than the stream's look-behind (``stream.CONTEXT``) holds.
    "value_after_blanks_past_the_look_behind": (
        '{"content":' + " " * 1100 + json.dumps(_SEED_COMMAND) + "}"
    ),
    "whole_string_long": (
        json.dumps(_SEED_COMMAND + " " + "w" * 200) + "\n" + json.dumps("tail" * 30)
    ),
    "surrogate_pair_split": (
        '{"o": "\\ud83d\\ude00' + _SEED_TOKEN + "\\ud83d\\ude00 " + "q" * 120 + '"}'
    ),
    "token_after_u000a_long": '{"o": "ok\\u000a' + _SEED_TOKEN + "\\n" + "q" * 150 + '"}',
    "header_escaped_quotes_long": json.dumps(
        {"c": 'curl -H "Authorization: Bearer ' + _KEY + '" ' + "u" * 150}
    ),
    "string_start_after_escape_in_name": (
        '{"a\\u0062": "curl -u \\"admin:S3cretPass99\\" ' + "q" * 120 + '"}'
    ),
    "quote_mid_line": 'print("auth", "token: not-configured")\nx = "\\n"\n',
    # Every bound a reader measures on the decoded text fits, however its characters are
    # written, in what a stream keeps (``stream.kept_from``): the pairing window and the
    # command word at their bounds, decoded, with 1,080 characters of escapes in each
    # (one character more and the whole text masks neither), a gap of surrogate pairs, a
    # partial anchor, and the shorter bounds that fit as written too.
    "pair_gap_escaped_at_the_window": (
        '{"o": "' + _KEY_ID + " " + "\\u4e2d" * 180 + "\u4e2d" * 118 + " " + _SECRET + '"}'
    ),
    "pair_gap_surrogate_pairs": json.dumps(
        {"o": _KEY_ID + " " + "\U0001f600" * 100 + " " + _SECRET}
    ),
    "command_word_escaped_at_its_bound": (
        '{"c": "docker login --username '
        + "\\u4e2d" * 180
        + "\u4e2d" * 307
        + ' -p S3cretPass99x r"}'
    ),
    "anchor_escaped_after_cjk": (
        '{"o": "' + "\\u4f60" * 30 + _escaped("github_pat_") + _PAT[11:] + ' x"}'
    ),
    "line_lead_escaped_blanks": '{"o": "ok\\n' + "\\u0020" * 60 + 'password=S3cretPass99zz"}',
    "key_name_escaped": '{"o": "ok\\n' + _escaped("AWS_SECRET_ACCESS_KEY") + "=" + _SECRET + '"}',
    "url_scheme_escaped": '{"u": "' + _escaped("https") + '://admin:S3cretPass99@host.example/x"}',
    "header_name_escaped": (
        '{"o": "' + _escaped("Authorization: Bearer") + " " + _SEED_TOKEN + '"}'
    ),
}


def _every_two_chunk_split_streams_like_the_whole_text(text: str) -> None:
    whole = redact(text)[0]
    for cut in range(len(text) + 1):
        for stream in (StreamRedactor(), LiveStreamRedactor()):
            out = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
            assert out == whole, (cut, type(stream).__module__)


@pytest.mark.parametrize("text", list(_TWO_CHUNK_SEEDS.values()), ids=list(_TWO_CHUNK_SEEDS))
def test_every_two_chunk_split_of_a_json_text_streams_like_the_whole_text(text: str) -> None:
    _every_two_chunk_split_streams_like_the_whole_text(text)


def test_every_two_chunk_split_of_a_cron_run_text_streams_like_the_whole_text() -> None:
    # Read as a cron's run text is (``escaped_quotes``): a value that ends in its own
    # backslash before its closing quote, which the decoded reading reads as ``\"``.
    with escaped_quotes():
        _every_two_chunk_split_streams_like_the_whole_text(f'secret="{_KEY}\\"/>text "here"')
