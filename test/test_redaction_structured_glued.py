"""A credential glued to another, or to a JSON string escape, is masked whole."""

from __future__ import annotations

import base64
import json
import string

import pytest
from redaction_structured_cases import (
    aws_key_id,
    aws_secret,
    b64url_json,
    benign_cases,
    github_classic,
    jwe,
    jwt,
    link_token,
    secret_cases,
    synth,
)

from kiro_crew.security.mcp_body_fields import body_field_match_refusal
from kiro_crew.security.redaction import redact_credentials
from kiro_crew.security.redaction_structured import TAG, StreamRedactor, redact
from kiro_crew.security.redaction_structured.model import SECRET
from kiro_crew.security.redaction_structured.table import TABLE, FormatRow
from kiro_crew.security.text_redaction import StreamRedactor as LiveStreamRedactor
from kiro_crew.testing.synthetic_credentials import ALNUM, SAMPLE_AWS_SECRET

ROWS = [row for row in TABLE.formats if row.tier == SECRET]


def _token(row: FormatRow, longest: bool, seed: int) -> str:
    """A format-valid token of ``row``, every part at its shortest or longest length."""
    if row.checksum is not None:
        return github_classic(row.prefixes[0], seed)
    out = row.prefixes[0]
    for k, part in enumerate(row.parts):
        if part.is_literal:
            out += part.literals[0]
            continue
        lengths = sorted(part.lengths) if part.lengths else [part.min, part.max]
        out += synth(lengths[-1] if longest else lengths[0], part.chars, seed + k)
    return out


def _discord(bot_id: str, sig: int, seed: int) -> str:
    head = base64.b64encode(bot_id.encode()).decode().rstrip("=")
    return f"{head}.{synth(6, string.ascii_letters, seed)}.{synth(sig, string.ascii_letters, seed + 1)}"


def _telegram(bot_id: str, seed: int) -> str:
    return f"{bot_id}:{synth(35, string.ascii_letters + string.digits, seed)}"


# The id shapes Discord and Telegram issue: base64 of a 17 to 19 digit snowflake (one
# starting ``13``), and an 8 to 10 digit bot id.
REAL_SHAPES = [
    _discord("13" + "4" * 16, 27, 3),
    _discord("1" * 17, 38, 4),
    _discord("9" * 19, 27, 5),
    _telegram("12345678", 6),
    _telegram("987654321", 7),
    _telegram("5123456789", 8),
]


def _tokens(longest: bool) -> list[str]:
    return [_token(row, longest, k) for k, row in enumerate(ROWS)] + REAL_SHAPES


def _each_masked_alone(tokens: list[str]) -> None:
    for t in tokens:
        assert redact(f"x {t} y")[0] == f"x {TAG} y", t[:12]


def _masked_whole(text: str, lead: str, tail: str) -> bool:
    out = redact(text)[0]
    return (
        out.startswith(lead + TAG)
        and out.endswith(TAG + tail)
        and not out[len(lead) : len(out) - len(tail)].replace(TAG, "")
    )


@pytest.mark.parametrize("longest", [False, True], ids=["shortest", "longest"])
def test_every_ordered_pair_glued_is_masked_whole(longest: bool) -> None:
    tokens = _tokens(longest)
    _each_masked_alone(tokens)
    kept = [
        (a[:12], b[:12])
        for a in tokens
        for b in tokens
        if not _masked_whole(f"x {a}{b} y", "x ", " y")
    ]
    assert not kept


def _run_stream(chunks: list[str]) -> tuple[str, list[tuple[int, int, str, str]]]:
    s = StreamRedactor()
    out = "".join(s.feed(c) for c in chunks) + s.flush()
    return out, s.spans


@pytest.mark.parametrize(
    "k", [pytest.param(k, id=f"pair{k}") for k in range(len(ROWS) + len(REAL_SHAPES))]
)
def test_a_glued_pair_streams_like_the_whole_text(k: int) -> None:
    tokens = _tokens(False)
    text = f"see {tokens[k]}{tokens[(k + 1) % len(tokens)]}, done"
    whole = redact(text)
    for cut in range(len(text) + 1):
        assert _run_stream([text[:cut], text[cut:]]) == whole, f"split at {cut}"
    assert _run_stream(list(text)) == whole


def _chains() -> list[str]:
    letters = string.ascii_letters
    npm_then_telegram = "npm_" + synth(16, letters, 1) + "12345678:" + synth(35, letters, 2)
    return [
        "x " + "".join(github_classic("ghp_", k) for k in range(300)) + " y",
        " " + npm_then_telegram * 200 + " end",
    ]


@pytest.mark.parametrize("text", _chains(), ids=["checksum_tokens", "overlapping_formats"])
def test_a_long_run_of_glued_tokens_holds_a_bounded_amount(text: str) -> None:
    s = StreamRedactor()
    longest = 0
    out = []
    for i in range(0, len(text), 40):
        out.append(s.feed(text[i : i + 40]))
        longest = max(longest, len(s._pending))  # noqa: SLF001
    out.append(s.flush())
    assert "".join(out) == redact(text)[0]
    assert longest < 4096


# A link token, and an AWS secret key paired with a key ID, then a token glued to each.
FIRSTS = [("x ", link_token()), (f"id {aws_key_id()} then ", aws_secret())]


@pytest.mark.parametrize("longest", [False, True], ids=["shortest", "longest"])
@pytest.mark.parametrize("lead,first", FIRSTS, ids=["link_token", "paired_secret"])
def test_a_token_glued_after_a_link_token_or_a_paired_secret_is_masked_whole(
    lead: str, first: str, longest: bool
) -> None:
    tokens = _tokens(longest)
    _each_masked_alone(tokens)
    assert _masked_whole(f"{lead}{first} y", lead, " y")
    kept = [t[:12] for t in tokens if not _masked_whole(f"{lead}{first}{t} y", lead, " y")]
    assert not kept


@pytest.mark.parametrize(
    "k", [pytest.param(k, id=f"token{k}") for k in range(len(ROWS) + len(REAL_SHAPES))]
)
@pytest.mark.parametrize("lead,first", FIRSTS, ids=["link_token", "paired_secret"])
def test_a_token_glued_after_a_link_token_or_a_paired_secret_streams_like_the_whole_text(
    lead: str, first: str, k: int
) -> None:
    text = f"{lead}{first}{_tokens(False)[k]}, done"
    whole = redact(text)
    for cut in range(len(text) + 1):
        assert _run_stream([text[:cut], text[cut:]]) == whole, f"split at {cut}"
    assert _run_stream(list(text)) == whole


# JOSE tokens: a JWT, one whose header holds a nested object (its base64 holds an
# inner ``eyJ``), a JWE with and without its encrypted key, and a dashboard link token.
JOSE = [
    jwt(seed=9),
    jwt({"alg": "ES256", "jwk": {"kty": "EC", "crv": "P-256"}}, seed=11),
    jwe(seed=130),
    jwe(direct=True, seed=140),
    link_token(seed=150),
]


@pytest.mark.parametrize("longest", [False, True], ids=["shortest", "longest"])
def test_every_ordered_pair_with_a_jose_token_glued_is_masked_whole(longest: bool) -> None:
    tokens = _tokens(longest)
    _each_masked_alone(JOSE)
    pairs = [(a, b) for a in tokens + JOSE for b in JOSE] + [(a, b) for a in JOSE for b in tokens]
    kept = [(a[:12], b[:12]) for a, b in pairs if not _masked_whole(f"x {a}{b} y", "x ", " y")]
    assert not kept


def test_a_vendor_token_holding_eyj_glued_to_a_jwt_is_masked_whole() -> None:
    # Three ``eyJ`` inside the key's body come before the real end of the key.
    key = "sk-proj-" + synth(16, ALNUM, 21) + "eyJ" * 3 + synth(8, ALNUM, 22)
    assert _masked_whole(f"x {key}{JOSE[0]} y", "x ", " y")


_BEFORE = ["openai.project_key", "openai.legacy_key", "pypi.token", "discord.bot_token"]
_AFTER = ["sendgrid.key", "hashicorp.vault", "discord.bot_token", "telegram.bot_token"]


def _jose_pairs() -> list[str]:
    """JOSE tokens glued after and before vendor tokens at their longest, and to each other."""
    tokens = {row.id: _token(row, True, k) for k, row in enumerate(ROWS)}
    out = []
    for k, jose in enumerate(JOSE):
        out.append(tokens[_BEFORE[k % len(_BEFORE)]] + jose)
        out.append(jose + tokens[_AFTER[k % len(_AFTER)]])
        out.append(jose + JOSE[(k + 1) % len(JOSE)])
    out.append(REAL_SHAPES[3] + JOSE[0])
    return out


@pytest.mark.parametrize(
    "pair", [pytest.param(p, id=f"jose{k}") for k, p in enumerate(_jose_pairs())]
)
def test_a_glued_pair_with_a_jose_token_streams_like_the_whole_text(pair: str) -> None:
    text = f"see {pair}, done"
    whole = redact(text)
    for cut in range(len(text) + 1):
        assert _run_stream([text[:cut], text[cut:]]) == whole, f"split at {cut}"
    assert _run_stream(list(text)) == whole


def _long_jwt(seed: int) -> str:
    payload = b64url_json({"sub": "user-1", "data": synth(8900, ALNUM, seed)})
    return f"{b64url_json({'alg': 'HS256'})}.{payload}.{synth(2000, ALNUM, seed + 1)}"


def test_two_long_jwts_glued_hold_a_bounded_amount() -> None:
    text = "x " + _long_jwt(1) + _long_jwt(3) + "." * 40_000 + " y"
    s = StreamRedactor()
    longest = 0
    out = []
    for i in range(0, len(text), 512):
        out.append(s.feed(text[i : i + 512]))
        longest = max(longest, len(s._pending))  # noqa: SLF001
    out.append(s.flush())
    assert "".join(out) == redact(text)[0]
    # At most two JWTs at their longest: the second may still be arriving after the first.
    assert longest < 33_000


# JSON string escapes a token can follow (``json.dumps`` writes a line break so), and an
# escape after an escaped backslash.
ESCAPES = ["\\n", "\\t", "\\r\\n", "\\b", "\\f", "\\u000a", "\\u000b", "\\\\\\n"]
ESCAPE_IDS = ["n", "t", "crlf", "b", "f", "u000a", "u000b", "backslash_n"]


@pytest.mark.parametrize("longest", [False, True], ids=["shortest", "longest"])
@pytest.mark.parametrize("escape", ESCAPES, ids=ESCAPE_IDS)
def test_a_token_after_a_json_escape_is_masked(escape: str, longest: bool) -> None:
    tokens = _tokens(longest)
    _each_masked_alone(tokens)
    lead = "" if escape == "\\b" else "a" + escape  # a backspace's struck letter is masked
    kept = [t[:12] for t in tokens if redact(f'"a{escape}{t}"')[0] != f'"{lead}{TAG}"']
    assert not kept


def test_a_token_on_its_own_line_of_a_json_tool_result_is_masked() -> None:
    def record(value: str) -> str:
        return json.dumps({"role": "tool", "content": f"Run output:\n{value}\ndone"})

    tokens = _tokens(False)
    real = [t[:12] for t in tokens if redact(f"out:\n{t}\ndone")[0] != f"out:\n{TAG}\ndone"]
    assert not real
    assert not [t[:12] for t in tokens if redact(record(t))[0] != record(TAG)]


def test_a_letter_after_an_escaped_backslash_is_still_a_word_the_token_is_glued_to() -> None:
    for t in _tokens(False):
        assert redact(f'"a\\\\n{t}"')[0] == '"a\\\\' + redact(f"n{t}")[0] + '"', t[:12]


@pytest.mark.parametrize("placeholder", ["sk_live_" + "x" * 16, "xoxb-your-bot-token"])
def test_a_documented_placeholder_after_a_json_escape_stays(placeholder: str) -> None:
    text = json.dumps(f"a\n{placeholder}")
    assert redact(text)[0] == text


@pytest.mark.parametrize(
    "k", [pytest.param(k, id=f"token{k}") for k in range(len(ROWS) + len(REAL_SHAPES))]
)
def test_a_token_after_a_json_escape_streams_like_the_whole_text(k: int) -> None:
    t = _tokens(False)[k]
    text = json.dumps(f"out:\n{t}\tx\r\n{t}") + f' "a\\u000a{t}"'
    whole = redact(text)
    assert t not in whole[0]
    for cut in range(len(text) + 1):
        assert _run_stream([text[:cut], text[cut:]]) == whole, f"split at {cut}"
    assert _run_stream(list(text)) == whole


@pytest.mark.parametrize("run", [1500, 1501])
def test_a_long_run_of_backslashes_before_an_escape_streams_like_the_whole_text(run: int) -> None:
    hf = next(t for t in _tokens(False) if t.startswith("hf_"))
    text = "x " + "\\" * run + "n" + hf + " y"
    whole = redact(text)
    assert whole[0].endswith(f"n{TAG} y")
    assert _run_stream([text[i : i + 40] for i in range(0, len(text), 40)]) == whole


# The line breaks and the blank a JSON encoder writes as an escape, before a case's text.
LEADS = ["\\n", "\\r\\n", "\\t", "\\u000a"]
LEAD_IDS = ["n", "crlf", "t", "u000a"]


def _secret_ids(text: str) -> set[str]:
    return {span[2] for span in redact(text)[1] if span[3] == SECRET}


def _json_after(lead: str, text: str) -> str:
    """``text`` JSON-encoded, after ``out:`` and ``lead`` written as JSON writes it."""
    return '"out:' + lead + json.dumps(text)[1:]


@pytest.mark.parametrize("lead", LEADS, ids=LEAD_IDS)
def test_every_secret_case_after_a_json_escape_is_read_as_after_a_blank(lead: str) -> None:
    lost = [
        name
        for name, text, _, ids in secret_cases()
        if ids and _secret_ids(_json_after(" ", text)) - _secret_ids(_json_after(lead, text))
    ]
    assert not lost


@pytest.mark.parametrize("lead", LEADS, ids=LEAD_IDS)
def test_no_benign_case_after_a_json_escape_reads_more_than_after_a_blank(lead: str) -> None:
    added = [
        name
        for name, text in benign_cases()
        if _secret_ids(_json_after(lead, text)) - _secret_ids(_json_after(" ", text))
    ]
    assert not added


def test_a_key_pair_value_after_one_backslash_is_still_read_as_written() -> None:
    # Outside JSON a backslash and ``n`` can be a path: a value that pairs as written,
    # ``n`` included, is masked as written.
    value = "n" + aws_secret()[1:]
    text = f"id {aws_key_id()} path C:\\{value} end"
    assert redact(text)[0] == f"id {aws_key_id()} path C:\\{TAG} end"


def test_a_label_after_an_escaped_backslash_and_n_is_read_as_written() -> None:
    text = json.dumps("a\\npassword=" + synth(18, ALNUM, 61))
    assert redact(text)[0] == text


_V = synth(18, ALNUM, 62)
_HELD = f"DB_PASSWORD={_V}\n".encode()
_B64 = base64.b64encode(_HELD).decode().rstrip("=")
_PERCENT = "".join(f"%{b:02X}" for b in _HELD)
# Each text with the credential it holds.
STREAMED = {
    "jwt": (f"out:\n{jwt(seed=9)}\ndone", jwt(seed=9)),
    "jwe": (f"out:\n{jwe(seed=130)}", jwe(seed=130)),
    "link_token": (f"out:\n{link_token(seed=150)}", link_token(seed=150)),
    "aws_pair": (f"id {aws_key_id()}\n{aws_secret()}", aws_secret()),
    "labelled": (f"out:\nDB_PASSWORD={_V}\nnext", _V),
    "labelled_yaml": (f"out:\r\n  password: {_V}\tx", _V),
    "bearer": (f"out:\nAuthorization: Bearer {_V}\ndone", _V),
    "curl_user": (f"out:\ncurl -u bob:{_V} https://h.example.test\n", _V),
    "docker_login": (f"out:\ndocker login -u kcbot -p {_V} registry.example.test", _V),
    "netrc": (f"x\nmachine h.example.test\n  login u\n  password {_V}\n", _V),
    "base64": (f"out:\n{_B64}\ndone", _B64),
    "hex": (f"out:\f{_HELD.hex()}", _HELD.hex()),
    "percent": (f"out:\n{_PERCENT}", _PERCENT),
}


@pytest.mark.parametrize("name", list(STREAMED))
def test_a_credential_after_a_json_escape_streams_like_the_whole_text(name: str) -> None:
    line, credential = STREAMED[name]
    text = json.dumps(line)
    whole = redact(text)
    assert credential not in whole[0] and json.loads(whole[0])
    for cut in range(len(text) + 1):
        assert _run_stream([text[:cut], text[cut:]]) == whole, f"split at {cut}"
    assert _run_stream(list(text)) == whole


def _html_safe(text: str) -> str:
    """``text`` JSON-encoded as an HTML-safe encoder writes it (Go's ``encoding/json``)."""
    return json.dumps(text).replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


_A, _B = synth(8, ALNUM, 63), synth(9, ALNUM, 64)
# A value holding a character an encoder writes as an escape, each with the parts the
# result must not hold and whether it decodes to the plain text's result: ``é`` as
# ``json.dumps`` and an HTML-safe encoder write it, ``&`` (where the plain text's mask
# stops too), ``+`` and a quote as .NET writes them, and a value right after an escape,
# whose mask takes the whole escape.
ESCAPED_IN_VALUE = {
    "e_acute": (json.dumps(f"out:\npassword={_A}\u00e9{_B}\nnext"), (_A, _B), True),
    "e_acute_html_safe": (_html_safe(f"out:\npassword={_A}\u00e9{_B}\nnext"), (_A, _B), True),
    "amp_html_safe": (_html_safe(f"out:\npassword={_A}&{_B}\nnext"), (_A,), True),
    "plus_dotnet": (
        json.dumps(f"out:\npassword={_A}+{_B}\nnext").replace("+", "\\u002B"),
        (_A, _B),
        True,
    ),
    "quote_dotnet": (
        json.dumps(f'out:\nDB_PASSWORD="{_A}{_B}"\nnext').replace('\\"', "\\u0022"),
        (_A + _B,),
        True,
    ),
    "after_escaped_gt": (f'"out:\\n<password\\u003e{_A}{_B}</password>\\nnext"', (_A + _B,), False),
}


@pytest.mark.parametrize("name", list(ESCAPED_IN_VALUE))
def test_a_value_holding_an_escaped_character_is_masked_as_its_decoded_text_is(name: str) -> None:
    text, parts, as_plain = ESCAPED_IN_VALUE[name]
    out = redact(text)[0]
    assert not [part for part in parts if part in out]
    decoded = json.loads(out)
    if as_plain:
        assert decoded == redact(json.loads(text))[0]


@pytest.mark.parametrize("earlier", ["\\u00e9", "\\n"], ids=["u00e9", "n"])
@pytest.mark.parametrize("escape", ["\\u002B", "\\u002F"], ids=["u002B", "u002F"])
@pytest.mark.parametrize("label", ["X-API-Key: ", "Authorization: Bearer "], ids=["key", "bearer"])
def test_a_header_value_holding_an_escape_after_an_escaped_json_field_is_masked_whole(
    label: str, escape: str, earlier: str
) -> None:
    # The quote that ends the earlier field starts no line, and the header after it is
    # read whole through the escape in its value, as with no earlier field.
    value = synth(10, ALNUM, 81) + escape + synth(22, ALNUM, 82)
    text = '{"a": "caf' + earlier + '", "h": "' + label + value + '"}'
    out = redact_credentials(text)[0]
    assert not [k for k in range(len(value) - 7) if value[k : k + 8] in out]
    assert json.loads(out)["a"] == json.loads(text)["a"]


_HEADER_VALUE = synth(4500, ALNUM, 65)
_TOKEN_HEAD, _TOKEN_TAIL = synth(5000, ALNUM, 66), synth(40, ALNUM, 67)
# A session token held past ``known_key.SESSION_FAIL_CLOSED``, with a ``+`` .NET writes
# as ``\u002B`` after the cut, and where the middle chunk ends inside that escape.
HELD_TOKEN_SPLITS = [None, *range(1, 6)]
HELD_TOKEN_IDS = ["one_cut", *(f"escape_split{k}" for k in range(1, 6))]


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("inside", HELD_TOKEN_SPLITS, ids=HELD_TOKEN_IDS)
def test_a_held_session_token_streams_through_an_escaped_character_of_its_run(
    inside: int | None, live: bool
) -> None:
    value = f"{_TOKEN_HEAD}+{_TOKEN_TAIL}"
    text = json.dumps({"text": f"line one\naws_session_token={value}\nnext line\n"})
    text = text.replace("+", "\\u002B")
    cut = text.index(_TOKEN_HEAD) + 4200
    chunks = [text[:cut], text[cut:]]
    if inside is not None:
        end = text.index("\\u002B", cut) + inside
        chunks = [text[:cut], text[cut:end], text[end:]]
    whole = redact(text)
    assert _TOKEN_TAIL not in whole[0]
    stream = LiveStreamRedactor() if live else StreamRedactor()
    out = "".join(stream.feed(c) for c in chunks) + stream.flush()
    assert _TOKEN_HEAD[:40] not in out and _TOKEN_TAIL not in out
    assert json.loads(out)["text"].endswith("\nnext line\n")
    if not live:
        assert (out, stream.spans) == whole


_SHORT_HEAD = synth(99, ALNUM, 68)


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("inside", range(1, 6), ids=[f"escape_split{k}" for k in range(1, 6)])
def test_a_session_token_cut_inside_an_escaped_character_of_its_run_is_held(
    inside: int, live: bool
) -> None:
    # A session token with ``\u002B`` under 100 characters in, the chunk ending inside it:
    # the window's views end before what may still become an escape, so the run is held
    # rather than read as ending there.
    text = '{"text": "line one\\naws_session_token=' + _SHORT_HEAD + "\\u002B" + _TOKEN_TAIL
    text += '\\nnext line\\n"}'
    end = text.index("\\u002B") + inside
    whole = redact(text)
    assert _SHORT_HEAD[:20] not in whole[0] and _TOKEN_TAIL not in whole[0]
    stream = LiveStreamRedactor() if live else StreamRedactor()
    out = stream.feed(text[:end]) + stream.feed(text[end:]) + stream.flush()
    assert _SHORT_HEAD[:20] not in out and _TOKEN_TAIL not in out
    assert json.loads(out)["text"].endswith("\nnext line\n")
    if not live:
        assert (out, stream.spans) == whole


@pytest.mark.parametrize("escape, run", [("u005c", 59), ("uff3c", 64)], ids=["backslash", "wide"])
def test_an_escape_a_view_writes_as_backslashes_is_not_read_again_in_that_view(
    escape: str, run: int
) -> None:
    # The character view writes ``\u005c`` as backslashes (``\uff3c`` as its full-width
    # form, which the fold reads as one), so after a long backslash run each next one
    # starts an escape again in that view: it is read once, not once more per escape,
    # and the text around it is kept.
    text = json.dumps("build log ok") + "\\" * run + escape * 600 + json.dumps("all tests passed")
    assert redact(text)[0] == text


_OBJECT_NAME = "9fceb02d0ae598e95dc970b74767f19372d61af8"


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("escape", ["\\n", "\\u000a", "\\t"], ids=["n", "u000a", "t"])
def test_a_git_object_name_after_a_json_escape_stays_beside_an_aws_key_id(
    escape: str, live: bool
) -> None:
    # As after a blank, a git object name right after an escape is a whole token, which
    # stays as written, not an AWS secret access key beside the key ID.
    plain = f"$ echo $AWS_ACCESS_KEY_ID\n{aws_key_id()}\n$ git rev-parse HEAD\n{_OBJECT_NAME}\n"
    text = json.dumps({"content": plain}).replace("\\n" + _OBJECT_NAME, escape + _OBJECT_NAME)
    whole = redact(text)
    assert _OBJECT_NAME in whole[0]
    assert "git.object_name" in {span[2] for span in whole[1]}
    for cut in range(len(text) + 1):
        if live:
            stream = LiveStreamRedactor()
            out = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
            assert out == whole[0], f"split at {cut}"
        else:
            assert _run_stream([text[:cut], text[cut:]]) == whole, f"split at {cut}"


# A value written as 3,000 escapes of a character of it (``\u0041``, 18,000 characters).
_ESCAPED_VALUE = "\\u0041" * 3000


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("lead", ["X-API-Key: ", "aws_session_token="], ids=["header", "session"])
def test_a_held_value_with_each_window_ending_inside_an_escape_is_dropped_past_its_bound(
    lead: str, live: bool
) -> None:
    head = synth(40, ALNUM, 69)
    text = '{"text": "line one\\n' + lead + head + _ESCAPED_VALUE + '\\nnext line\\n"}'
    start = text.index(head) + len(head)
    # Each chunk ends 3 characters into an escape of the value, 4,200 characters apart.
    cuts = [start + 6 * k + 3 for k in range(0, 3000, 700)]
    chunks = [text[a:b] for a, b in zip([0, *cuts], [*cuts, len(text)], strict=True)]
    stream = LiveStreamRedactor() if live else StreamRedactor()
    sent = "".join(stream.feed(c) for c in chunks[:-1])
    # The value is dropped once it is held past the bound, not held to the input's end.
    assert TAG in sent
    out = sent + stream.feed(chunks[-1]) + stream.flush()
    assert head not in out and "\\u0041" not in out
    assert json.loads(out)["text"].endswith("\nnext line\n")
    if not live:
        assert (out, stream.spans) == redact(text)


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("inside", HELD_TOKEN_SPLITS, ids=HELD_TOKEN_IDS)
def test_a_held_session_token_drops_its_pad_written_as_an_escape(
    inside: int | None, live: bool
) -> None:
    text = json.dumps({"text": f"line one\naws_session_token={_TOKEN_HEAD}=\nnext line\n"})
    text = text.replace(_TOKEN_HEAD + "=", _TOKEN_HEAD + "\\u003D")
    cut = text.index(_TOKEN_HEAD) + 4200
    chunks = [text[:cut], text[cut:]]
    if inside is not None:
        end = text.index("\\u003D", cut) + inside
        chunks = [text[:cut], text[cut:end], text[end:]]
    whole = redact(text)
    assert "\\u003D" not in whole[0]
    stream = LiveStreamRedactor() if live else StreamRedactor()
    out = "".join(stream.feed(c) for c in chunks) + stream.flush()
    assert _TOKEN_HEAD[-40:] not in out and "\\u003D" not in out
    assert json.loads(out)["text"].endswith("\nnext line\n")
    if not live:
        assert (out, stream.spans) == whole


_COOKIE_VALUE = synth(4500, ALNUM, 70)


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
def test_a_cookie_line_after_an_escaped_line_break_ends_with_its_json_string(live: bool) -> None:
    # The whole text reads a Cookie line after an escaped line break to the end of its
    # JSON string, not on into the next string; a stream past the bound drops it to there.
    text = '{"req": "GET /\\nCookie: sid=' + _COOKIE_VALUE + '", "note": "x; sid=kept-as-written"}'
    cut = text.index(_COOKIE_VALUE) + 4200
    whole = redact(text)[0]
    assert _COOKIE_VALUE[:40] not in whole and _COOKIE_VALUE[-40:] not in whole
    assert json.loads(whole)["note"] == "x; sid=kept-as-written"
    stream = LiveStreamRedactor() if live else StreamRedactor()
    out = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
    assert out == whole


_FIRST_HEAD, _FIRST_TAIL = synth(46, ALNUM, 71), synth(800, ALNUM, 72)


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("inside", range(1, 6), ids=[f"escape_split{k}" for k in range(1, 6)])
def test_a_session_token_cut_inside_the_first_escape_of_its_text_is_held(
    inside: int, live: bool
) -> None:
    # No whole escape comes before the cut: the window still reads the token as held.
    text = '{"env": "AWS_SESSION_TOKEN=' + _FIRST_HEAD + "\\u002F" + _FIRST_TAIL + '"}'
    cut = text.index("\\u002F") + inside
    whole = redact(text)
    assert _FIRST_HEAD not in whole[0] and _FIRST_TAIL not in whole[0]
    stream = LiveStreamRedactor() if live else StreamRedactor()
    out = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
    assert _FIRST_HEAD not in out and _FIRST_TAIL not in out
    if not live:
        assert (out, stream.spans) == whole


_QUOTED_VALUE = synth(4500, ALNUM, 73)


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("lead", ["curl -u 'admin:", "mysql -p'"], ids=["curl_user", "mysql"])
def test_a_held_quoted_value_after_an_escaped_line_break_ends_with_its_json_string(
    lead: str, live: bool
) -> None:
    # A value quoted with ' reads to the end of its JSON string in the whole text, not on
    # into the next string; a stream past the bound drops it to there too.
    text = '{"a": "x\\n' + lead + _QUOTED_VALUE + '", "b": "after\'"}'
    cut = text.index(_QUOTED_VALUE) + 4200
    whole = redact(text)[0]
    assert _QUOTED_VALUE[:40] not in whole and _QUOTED_VALUE[-40:] not in whole
    assert json.loads(whole)["b"] == "after'"
    stream = LiveStreamRedactor() if live else StreamRedactor()
    out = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
    assert out == whole


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize(
    "lead, rest",
    [
        ("X-API-Key: ", '\\" said\\nafter the line\\n'),
        ("X-API-Key: ", "\\nafter the line\\n"),
        ("X-API-Key: ", "\\u000aafter the line\\n"),
    ],
    ids=["header_escaped_quote", "header_n", "header_u000a"],
)
def test_a_held_value_whose_window_ends_on_the_backslash_of_an_escape_keeps_that_escape(
    lead: str, rest: str, live: bool
) -> None:
    # The window ends on the backslash right after a value held past 4 KiB: the next
    # chunk shows whether that escape goes on with the value, so the text after the
    # value is kept as the whole text keeps it.
    text = '{"t": "one\\n' + lead + _HEADER_VALUE + rest + '"}'
    cut = text.index("\\", text.index(_HEADER_VALUE)) + 1
    stream = LiveStreamRedactor() if live else StreamRedactor()
    out = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
    assert _HEADER_VALUE[:40] not in out and _HEADER_VALUE[-40:] not in out
    assert json.loads(out)["t"].endswith("after the line\n")
    assert out == redact(text)[0]


@pytest.mark.parametrize("brk", ["\\n", "\\u000a", "\\r\\n"], ids=["n", "u000a", "crlf"])
def test_a_quoted_value_with_no_closing_quote_keeps_the_escaped_line_break_after_it(
    brk: str,
) -> None:
    # A quoted value that ends at an escaped line break ends before that escape, which
    # stays.
    text = '{"a": "x\\ncurl -u \'admin:Sx9cretVal12' + brk + 'next line"}'
    out = redact(text)[0]
    assert "Sx9cretVal12" not in out
    assert json.loads(out)["a"].endswith(json.loads('"' + brk + 'next line"'))
    assert _run_stream([text[:30], text[30:]])[0] == out


def test_a_quoted_value_after_an_escape_never_closes_on_a_quote_in_the_next_string() -> None:
    text = json.dumps({"out": "x\npassword='Sx9cretVal12", "note": "Alice's output"})
    assert json.loads(redact(text)[0])["note"] == "Alice's output"


@pytest.mark.parametrize(
    "lead",
    [
        'Loaded "C:\\new" ',
        'x "a\\nb" ',
        'x "a\\u00e9b" ',
        '"C:\\new" ',
        '"a\\nb" ',
        '"a\\u00e9b" ',
    ],
    ids=["path", "break", "letter", "path_first", "break_first", "letter_first"],
)
@pytest.mark.parametrize("label", ["password: ", "api_key: "], ids=["password", "api_key"])
def test_a_label_after_the_quote_that_ends_a_string_holding_an_escape_stays_mid_line(
    lead: str, label: str
) -> None:
    # The quote ends a line read from the escape before it but starts none: a label after
    # it on the same line is in the middle of that line, as after a string with no escape
    # (``x "ab" password: ...``), so its value stays. A later escaped line break still
    # starts a line, and a label after it is read there; a command after the quote
    # whose flag comes right after an escaped tab is read as with a space there.
    text = lead + label + "minimumLength8"
    assert redact(text)[0] == text
    assert _run_stream([text[:9], text[9:]])[0] == text
    later = redact(text + " \\npassword: Sx9cretVal12Q")[0]
    assert "minimumLength8" in later and "Sx9cretVal12Q" not in later
    for command in ("curl -s https://h\\t-u admin:", "mysql -u root\\t-p"):
        assert "Sx9cretVal12Q" not in redact(lead + command + "Sx9cretVal12Q")[0]


@pytest.mark.parametrize(
    "line",
    [
        "curl -u deploy:Sx9cretVal12",
        "docker login -u ci -p Sx9cretVal12",
        "Cookie: sid=Sx9cretVal12",
    ],
    ids=["curl", "docker", "cookie"],
)
def test_a_value_before_an_escaped_quote_after_an_escape_keeps_the_json_decodable(
    line: str,
) -> None:
    text = json.dumps({"command": 'bash -c "cd /srv\n' + line + '"'})
    out = redact(text)[0]
    assert "Sx9cretVal12" not in out
    assert json.loads(out)["command"].endswith('"')


_QUOTED_KEY, _QUOTED_PASSWORD = synth(32, ALNUM, 95), synth(13, ALNUM, 96)
_QUOTED_BASIC = base64.b64encode(f"deploy:{_QUOTED_PASSWORD}".encode()).decode().rstrip("=")
# Each header-detector reader with a double-quoted value plain text masks.
QUOTED_READS = {
    **{
        f"{name}{form_id}": (form.format(name, _QUOTED_KEY), _QUOTED_KEY)
        for name in ("X-API-Key", "X-Auth-Token", "X-Goog-Api-Key")
        for form_id, form in (("", '{}: "{}"'), ("_assign", '{}="{}"'), ("_json", '"{}": "{}"'))
    },
    "bearer": (f'Authorization: "Bearer {_QUOTED_KEY}"', _QUOTED_KEY),
    "basic": (f'Authorization: "Basic {_QUOTED_BASIC}"', _QUOTED_BASIC),
    "set_cookie": (f'Set-Cookie: "sid={_QUOTED_KEY}"', _QUOTED_KEY),
    "cookie_json": (f'"Cookie": "session={_QUOTED_KEY}"', _QUOTED_KEY),
    "cookie_gap": ('"Cookie"' + " " * 1100 + f': "session={_QUOTED_KEY}"', _QUOTED_KEY),
    "curl_u": (f'curl -u "deploy:{_QUOTED_PASSWORD}" https://h', _QUOTED_PASSWORD),
    "curl_user": (f'curl --user="deploy:{_QUOTED_PASSWORD}" https://h', _QUOTED_PASSWORD),
    "mysql": (f'mysql -u root -p"{_QUOTED_PASSWORD}" db', _QUOTED_PASSWORD),
    "docker": (f'docker login -u me -p "{_QUOTED_PASSWORD}" reg', _QUOTED_PASSWORD),
    "netrc": (f'machine h login me password "{_QUOTED_PASSWORD}"', _QUOTED_PASSWORD),
}
# Ids whose separator comes past the gap bound (``headers._separator_max``): a stream
# whose window ends in the gap masks the rest of the line (fail closed), more than the
# whole text does.
_GAP_READS = {"cookie_gap"}


@pytest.mark.parametrize("lead", ["\n", " "], ids=["n", "blank"])
@pytest.mark.parametrize("name", list(QUOTED_READS))
def test_a_value_after_an_escaped_quote_is_masked_as_after_a_quote(name: str, lead: str) -> None:
    line, secret = QUOTED_READS[name]
    plain = f"out{lead}{line}\nnext"
    assert secret not in redact(plain)[0]
    text = json.dumps({"content": plain})
    whole = redact(text)[0]
    assert not [k for k in range(len(secret) - 7) if secret[k : k + 8] in whole]
    assert json.loads(whole)["content"] == redact(plain)[0]
    start = text.index(json.dumps(line)[1:-1])
    opened = text.rindex('\\"', 0, text.index(secret)) + 2
    cuts = [[text[:cut], text[cut:]] for cut in range(start, opened + 5)]
    sized = [[text[k : k + w] for k in range(0, len(text), w)] for w in (7, 64)]
    for chunks in [*cuts, *sized]:
        for stream in (StreamRedactor(), LiveStreamRedactor()):
            out = "".join(stream.feed(c) for c in chunks) + stream.flush()
            where = (type(stream).__module__, len(chunks[0]))
            if name in _GAP_READS and out != whole:
                assert not [k for k in range(len(secret) - 7) if secret[k : k + 8] in out], where
            else:
                assert out == whole, where


@pytest.mark.parametrize(
    "line",
    [
        'mysql -p"letmein\\"now123" db',
        'curl -u "admin:password\\"Xy9z#q" h',
        'docker login -p "secret\\"Xy9z#q" r',
        'machine h login u password "hunter\\"Xy9z#q"',
    ],
    ids=["mysql", "curl_u", "docker", "netrc"],
)
def test_a_value_a_quote_opens_holding_an_escaped_quote_is_still_masked(line: str) -> None:
    out = redact(line)[0]
    assert "[REDACTED" in out
    assert '\\"' not in out


@pytest.mark.parametrize(
    "escape", ["\\r\\n", "\\n", "\\t", "\\u000a"], ids=["crlf", "n", "t", "u000a"]
)
def test_a_cookie_line_past_the_look_behind_after_a_json_escape_streams_like_the_whole_text(
    escape: str,
) -> None:
    pairs = "; ".join(f"_ga{k}=GA1.2.{k * 7919:010d}.{k * 104729:010d}" for k in range(32))
    line = f"Cookie: {pairs}; sessionid={_QUOTED_KEY}"
    text = '{"o": "HTTP/1.1 200 OK' + escape + line + '\\r\\nnext"}'
    whole = redact(text)[0]
    assert not [k for k in range(len(_QUOTED_KEY) - 7) if _QUOTED_KEY[k : k + 8] in whole]
    assert json.loads(whole)["o"] == redact(json.loads(text)["o"])[0]
    sized = [[text[k : k + w] for k in range(0, len(text), w)] for w in (16, 64, 1000)]
    cuts = [[text[:cut], text[cut:]] for cut in range(1, len(text), 13)]
    for chunks in [*sized, *cuts]:
        for stream in (StreamRedactor(), LiveStreamRedactor()):
            out = "".join(stream.feed(c) for c in chunks) + stream.flush()
            assert out == whole, (type(stream).__module__, len(chunks[0]))


def _wrapped_cookie_output() -> str:
    pairs = "; ".join(f"_ga{k}=GA1.2.{k * 7919:010d}" for k in range(80))
    line = f"> Cookie: {pairs}; sessionid={_QUOTED_KEY}; csrftoken=abc"
    rows = [line[k : k + 80] for k in range(0, len(line), 80)]
    return json.dumps({"output": "$ curl -v https://h/\n" + "\n".join(rows) + "\n> Accept: */*\n"})


@pytest.mark.parametrize(
    "text",
    [
        "$ curl -v https://h/\n> Cookie: lastdir=C:\\new; "
        + "; ".join(f"_ga{k}=GA1.2.{k * 7919:010d}.{k * 104729:010d}" for k in range(32))
        + f"; sessionid={_QUOTED_KEY}; csrftoken=abc\n> Accept: */*\n",
        _wrapped_cookie_output(),
    ],
    ids=["plain_backslash_n", "json_wrapped"],
)
def test_a_cookie_line_holding_an_escaped_line_break_streams_like_the_whole_text(text: str) -> None:
    whole = redact(text)[0]
    assert not [k for k in range(len(_QUOTED_KEY) - 7) if _QUOTED_KEY[k : k + 8] in whole]
    for w in (3, 4, 8, 64, 1000):
        for stream in (StreamRedactor(), LiveStreamRedactor()):
            out = "".join(stream.feed(text[k : k + w]) for k in range(0, len(text), w))
            assert out + stream.flush() == whole, (type(stream).__module__, w)


def _cut_cookie_texts() -> dict[str, str]:
    pairs = "; ".join(f"_ga{k}=GA1.2.{k * 7919:010d}.{k * 104729:010d}" for k in range(32))
    texts = {}
    for name, escape in (("n", "\n"), ("t", "\t")):
        for pad in (0, 6, 18):
            line = f"Cookie: x{'y' * pad}=1; {pairs}; sessionid={_QUOTED_KEY}"
            texts[f"{name}{pad}"] = json.dumps(
                {"o": "HTTP/1.1 200 OK" + escape + line + "\r\nnext"}
            )
    for run in (7, 15, 63, 65):
        line = f"Cookie: {pairs}; sessionid={_QUOTED_KEY}"
        before = json.dumps({"o": "dir C:\\build" + "\\" * run})[:-2]
        texts[f"run{run}_n"] = before + "\\n" + line + '\\nnext"}'
        texts[f"run{run}_u000a"] = before + "\\u000a" + line + '\\nnext"}'
    return texts


_CUT_COOKIE_TEXTS = _cut_cookie_texts()


@pytest.mark.parametrize("name", sorted(_CUT_COOKIE_TEXTS))
def test_a_cookie_line_whose_look_behind_cut_falls_by_a_json_escape_streams_like_the_whole_text(
    name: str,
) -> None:
    text = _CUT_COOKIE_TEXTS[name]
    whole = redact(text)[0]
    assert not [k for k in range(len(_QUOTED_KEY) - 7) if _QUOTED_KEY[k : k + 8] in whole]
    for w in (1, 2, 3, 7, 16):
        for stream in (StreamRedactor(), LiveStreamRedactor()):
            out = "".join(stream.feed(text[k : k + w]) for k in range(0, len(text), w))
            assert out + stream.flush() == whole, (type(stream).__module__, w)


@pytest.mark.parametrize(
    "command",
    [
        'python3 -c "print(get(u, headers={\\"X-API-Key\\": os.environ[\\"API_KEY\\"]}))"',
        'node -e "fetch(u,{headers:{\\"X-API-Key\\":process.env.API_KEY}})"',
        'jq ".headers.\\"X-API-Key\\" = env.API_KEY" config.json',
        'java -Dh="{\\"X-Auth-Token\\": System.getenv(\\"API_TOKEN\\")}" Main',
        'python3 -c "h={\\"X-Goog-Api-Key\\": self.api_key}"',
    ],
    ids=["python_environ", "node_env", "jq_env", "java_getenv", "python_attribute"],
)
def test_an_expression_after_a_header_name_in_escaped_quotes_stays(command: str) -> None:
    assert redact(command)[0] == command


@pytest.mark.parametrize(
    "blank",
    ["\\u00a0", "\\f", "\\u2028", "\\u3000", "\\u000b", "\\u0085"],
    ids=["u00a0", "f", "u2028", "u3000", "u000b", "u0085"],
)
@pytest.mark.parametrize(
    "form",
    ["password={}", "Cookie: session={}", "curl -u deploy:{} https://h", "mysql -u root -p{} db"],
    ids=["password", "cookie", "curl_u", "mysql"],
)
def test_a_value_holding_an_escaped_unicode_blank_is_masked_as_its_decoded_text_is(
    form: str, blank: str
) -> None:
    head, tail = _QUOTED_KEY[:16], _QUOTED_KEY[16:]
    text = json.dumps({"c": "out:\n" + form.format(head + "@@" + tail) + "\nnext"}).replace(
        "@@", blank
    )
    plain = json.loads(text)["c"]
    assert tail not in redact(plain)[0]
    whole = redact(text)[0]
    assert tail not in whole
    assert json.loads(whole)["c"] == redact(plain)[0]
    for w in (7, 64):
        for stream in (StreamRedactor(), LiveStreamRedactor()):
            out = "".join(stream.feed(text[k : k + w]) for k in range(0, len(text), w))
            assert out + stream.flush() == whole, (type(stream).__module__, w)


@pytest.mark.parametrize(
    "line",
    [
        "password: \\u5df2\\u91cd\\u7f6e",
        "token: d\\u00e9j\\u00e0 vu",
        "curl -u 'admin:\\u5df2\\u91cd'",
        "Cookie: sid=\\u5df2\\u91cd",
        "api_key=\\u003cAPI_KEY\\u003e",
        "password=\\ud83d\\udd12\\ud83d\\udd12\\ud83d\\udd12",
    ],
    ids=["cjk", "accented", "curl", "cookie", "placeholder", "astral"],
)
def test_a_value_spelled_through_escapes_is_as_long_as_its_decoded_text(line: str) -> None:
    # An escape of a character that is not a blank is one character of the value, so a
    # short value or a placeholder written through escapes stays, as its decoded text does.
    text = '{"t": "x\\n' + line + '"}'
    plain = "x\n" + json.loads('"' + line + '"')
    assert redact(plain)[0] == plain
    assert redact(text)[0] == text


@pytest.mark.parametrize(
    "plain",
    [
        "x password=<contrase\u00f1a>",
        "x\npassword=<contrase\u00f1a>",
        "x\nDB_PASSWORD=<votre-mot-de-passe-\u00e9>",
        "x\npassword: <mot-de-passe-\u00e0-changer>",
        "x \uff41password=Sx9cretVal12Qw7",
    ],
    ids=["placeholder", "placeholder_after_escape", "env_placeholder", "yaml_placeholder", "glued"],
)
def test_a_value_an_escaped_letter_cuts_in_the_blank_read_is_judged_as_its_decoded_text(
    plain: str,
) -> None:
    # json.dumps writes the letter as an escape, which the read with escapes as blanks
    # reads as a blank: the value is still judged whole, as its decoded text is.
    text = json.dumps(plain)
    assert redact(plain)[0] == plain
    assert redact(text)[0] == text


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
def test_a_value_an_escaped_letter_ends_in_the_blank_read_stays_masked_while_it_runs_on(
    live: bool,
) -> None:
    # At a window's end the read with escapes as blanks ends the value at an escaped
    # letter while its decoded text may still run on: no cut leaves the value as written.
    text = '{"t": "x\\n\\u002Bpassword=' + "Sx9cretVal12Qw7Zp" * 3 + '\\u00e9", "b": "kept"}'
    assert "Sx9cretVal" not in redact(text)[0]
    for cut in range(1, len(text)):
        stream = LiveStreamRedactor() if live else StreamRedactor()
        out = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
        assert "Sx9cretVal" not in out, cut
        assert json.loads(out)["b"] == "kept"


def test_a_held_value_whose_window_ends_on_the_backslash_of_a_letter_escape_waits_held() -> None:
    # The window ends on the backslash of ``\\u0041`` in a value held past 4 KiB but
    # not past twice that: the value waits for the next window, held at a display
    # boundary too, so the text after the escape never streams without its header name.
    rest = synth(300, ALNUM, 74)
    text = '{"t": "one\\nX-API-Key: ' + _HEADER_VALUE + "\\u0041" + rest + '\\nafter\\n"}'
    cut = text.index("\\u0041") + 1
    assert rest[:40] not in redact(text)[0]
    stream = LiveStreamRedactor()
    out = stream.feed(text[:cut]) + stream.release_at_boundary()
    out += stream.feed(text[cut:]) + stream.flush()
    assert rest[:40] not in out and rest[-40:] not in out
    assert _HEADER_VALUE[:40] not in out
    assert json.loads(out)["t"].endswith("\nafter\n")


# A ``password=`` value after an escaped line break whose decoded text is within
# ``known_key.LITERAL_MAX`` while its escaped spelling is not: json.dumps writing ``é``
# as ``\u00e9``, a base64 value written with each ``+`` as ``\u002B``, and a quoted
# value of 256 characters holding 64 no-break spaces, each written as ``\u00a0``, in
# double quotes (written as ``\"``) and in single quotes (no escape but blank ones), and
# values of 443 characters holding 110 backslashes, each written as ``\\`` (after
# ``password: `` as well), and 110 slashes, each written as ``\/``.
_ACCENTED = "Sx9cret" + "\u00e9" * 100 + "Val12345678tail"
_PLUSSED = "+".join(synth(41, ALNUM + "/", 77 + k) for k in range(12))
_SPACED = "\u00a0".join(synth(2 if k % 32 == 0 else 3, ALNUM, 89 + k) for k in range(65))
_BACKSLASHED = "\\".join(synth(3, ALNUM, 160 + k) for k in range(111))
_SLASHED = "/".join(synth(3, ALNUM, 280 + k) for k in range(111))
DECODED_UNDER_BOUND = {
    "accented": json.dumps({"t": "x\npassword=" + _ACCENTED + "\nnext"}),
    "u002B": json.dumps({"t": "x\npassword=" + _PLUSSED + "\nnext"}).replace("+", "\\u002B"),
    "nbsp_quoted": json.dumps({"t": 'x\npassword="' + _SPACED + '"\nnext'}),
    "nbsp_only_blank_escapes": json.dumps({"t": "x\npassword='" + _SPACED + "'\nnext"}),
    "backslashes": json.dumps({"t": "x\npassword=" + _BACKSLASHED + "\nnext"}),
    "escaped_slashes": json.dumps({"t": "x\npassword=" + _SLASHED + "\nnext"}).replace("/", "\\/"),
    "backslashes_after_a_spaced_label": json.dumps(
        {"t": "x\npassword: " + _BACKSLASHED + "\nnext"}
    ),
}


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("name", list(DECODED_UNDER_BOUND))
def test_a_value_its_decoded_text_holds_stays_masked_where_its_written_spelling_is_too_long(
    name: str, live: bool
) -> None:
    # A view read decides the value once its escaped spelling passes the bound, while
    # its decoded text still runs on: the decoded read holds the stream, so no cut there
    # shows the value as written.
    text = DECODED_UNDER_BOUND[name]
    label = "password: " if "password: " in text else "password="
    value = json.loads(text)["t"][len("x\n" + label) : -len("\nnext")]
    runs = {value[k : k + 8] for k in range(len(value) - 7)}
    assert not [run for run in runs if run in json.loads(redact(text)[0])["t"]]
    start = text.index(label) + len(label)
    for cut in range(start + 480, len(text)):
        stream = LiveStreamRedactor() if live else StreamRedactor()
        shown = json.loads(stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush())
        assert not [run for run in runs if run in shown["t"]], cut
        assert shown["t"].endswith("\nnext"), cut


# A header value written wholly as escapes of a token character, which the read with
# escapes as blanks reads as blanks up to the window's end: the label, the escape and
# how many times it repeats.
ESCAPED_ONLY = {
    "api_key_u0041": ("X-API-Key: ", "\\u0041", 3000),
    "bearer_u0041": ("Authorization: Bearer ", "\\u0041", 2000),
}


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("name", list(ESCAPED_ONLY))
def test_a_header_value_written_only_in_escapes_is_held_only_up_to_the_bound(
    name: str, live: bool
) -> None:
    label, escape, count = ESCAPED_ONLY[name]
    text = json.dumps({"t": "x\n" + label + "Q" * count + "\nnext line\n", "b": "kept"})
    text = text.replace("Q", escape)
    runs = {(escape * 2)[k : k + 8] for k in range(len(escape))}
    end = text.index("\\nnext line")
    stream = LiveStreamRedactor() if live else StreamRedactor()
    sent = "".join(stream.feed(text[k : min(k + 1000, end)]) for k in range(0, end, 1000))
    out = sent + stream.feed(text[end:]) + stream.flush()
    # The mask is sent while the value still runs: the stream does not hold it to its end.
    assert TAG in sent
    assert not [run for run in runs if run in out]
    # Past the bound the value is dropped to its decoded line end, as the whole text masks it.
    assert out == redact(text)[0]


_SLASH_TAIL = synth(300, ALNUM, 74)
# A session token past ``known_key.SESSION_FAIL_CLOSED`` with an escaped slash the whole
# text reads as ``/``, in reach of the escape before it: ``+/`` written as ``\u002B\/``
# 5,000 characters in, or ``/`` written ``\/`` 40 characters in, after the escaped line
# break before the label.
_SLASHED_TOKENS = {
    "late": json.dumps(
        {"text": f"line one\naws_session_token={_TOKEN_HEAD}#{_SLASH_TAIL}\nnext line\n"}
    ).replace("#", "\\u002B\\/"),
    "early": json.dumps(
        {"text": f"line one\naws_session_token={_SLASH_TAIL[:40]}#{_TOKEN_HEAD}\nnext line\n"}
    ).replace("#", "\\/"),
}


def _slash_chunks() -> dict[str, list[str]]:
    out = {}
    text = _SLASHED_TOKENS["late"]
    cut, slash = text.index(_TOKEN_HEAD) + 4200, text.index("\\/")
    out.update(
        {f"late-cut_{k}": [text[:cut], text[cut : slash + k], text[slash + k :]] for k in range(3)}
    )
    out["late-one_cut_after"] = [text[: slash + 2], text[slash + 2 :]]
    for kind, sizes in (("late", (64, 1000)), ("early", (64, 1000, 4096, 4500))):
        text = _SLASHED_TOKENS[kind]
        out.update(
            {f"{kind}-chunk{n}": [text[k : k + n] for k in range(0, len(text), n)] for n in sizes}
        )
    return out


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("name", list(_slash_chunks()))
def test_a_held_session_token_streams_through_an_escaped_slash_after_an_escape(
    name: str, live: bool
) -> None:
    text = _SLASHED_TOKENS[name.split("-")[0]]
    whole = redact(text)
    value = _SLASH_TAIL if name.startswith("late") else _TOKEN_HEAD
    runs = {value[k : k + 8] for k in range(len(value) - 7)}
    assert not [run for run in runs if run in whole[0]]
    stream = LiveStreamRedactor() if live else StreamRedactor()
    out = "".join(stream.feed(c) for c in _slash_chunks()[name]) + stream.flush()
    assert not [run for run in runs if run in out]
    assert json.loads(out)["text"].endswith("\nnext line\n")
    assert out == whole[0]
    if not live:
        assert stream.spans == whole[1]


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
@pytest.mark.parametrize("size", [64, 1000, 4096])
@pytest.mark.parametrize("prose", ["中文" * 1200, "é" * 2000], ids=["cjk", "accented"])
@pytest.mark.parametrize("label", ["X-API-Key: ", "Authorization: Bearer "], ids=["key", "bearer"])
def test_prose_written_in_escapes_after_a_header_name_streams_like_the_whole_text(
    label: str, prose: str, size: int, live: bool
) -> None:
    # Prose that ``ensure_ascii`` writes as escapes (``\u4e2d\u6587``, ``\u00e9``): no
    # header value, which the whole text keeps, so the stream keeps it too.
    text = json.dumps({"t": "x\n" + label + prose + "\nnext"})
    whole = redact(text)[0]
    assert json.dumps(prose)[1:-1] in whole
    stream = LiveStreamRedactor() if live else StreamRedactor()
    out = "".join(stream.feed(text[k : k + size]) for k in range(0, len(text), size))
    assert out + stream.flush() == whole


_LONG_LINE = "x" * 1500  # longer than the stream's 1,024-character look-behind
# Each place a JSON string can start, as the text that holds the command there.
_JSON_STRING_STARTS = {
    "array_first": lambda c: json.dumps([c]),
    "array_later": lambda c: json.dumps(["x", c]),
    "array_pretty": lambda c: json.dumps(["x", c], indent=2),
    "value": lambda c: json.dumps({"content": c}),
    "value_pretty": lambda c: json.dumps({"content": c}, indent=2),
    "key_first": lambda c: json.dumps({c: 1}),
    "key_later": lambda c: json.dumps({"a": 1, c: 2}),
    "key_pretty": lambda c: json.dumps({c: 1}, indent=2),
    "value_after_long_member": lambda c: json.dumps({"a": _LONG_LINE, "content": c}),
}


def _json_texts(text: str) -> list[object]:
    """Each JSON text in *text* in order, blanks and line breaks between them."""
    decoder, at = json.JSONDecoder(), 0
    values: list[object] = []
    while text[at:].strip():
        at = len(text) - len(text[at:].lstrip())
        value, at = decoder.raw_decode(text, at)
        values.append(value)
    return values


@pytest.mark.parametrize("shape", list(_JSON_STRING_STARTS))
@pytest.mark.parametrize(
    "command",
    [
        'curl -u "admin:S3cretPass99" https://h/x',
        'curl --user="admin:S3cretPass99" https://h/x',
        'docker login -u me -p "S3cretPass99" reg',
        'mysql -u root -p"S3cretPass99" db',
        'machine h login me password "S3cretPass99"',
    ],
    ids=["curl_u", "curl_user", "docker", "mysql", "netrc"],
)
def test_a_quoted_password_in_a_command_that_starts_a_json_string_is_masked(
    command: str, shape: str
) -> None:
    # The command starts a JSON string: the quote that opens it is glued to ``curl``
    # as written, and the decoded text starts a line there, wherever the string starts
    # (an array item, a member's value or name), also after a member longer than a
    # stream's look-behind. Each stream's output still reads as the JSON texts the
    # input holds.
    text = _JSON_STRING_STARTS[shape](command)
    assert "S3cretPass99" not in redact(text)[0]
    assert "S3cretPass99" not in redact_credentials(text)[0]
    for size in (1, 7, 64, 4096):
        for stream in (StreamRedactor(), LiveStreamRedactor()):
            out = "".join(stream.feed(text[k : k + size]) for k in range(0, len(text), size))
            out += stream.flush()
            where = (size, type(stream).__module__)
            assert "S3cretPass99" not in out, where
            assert len(_json_texts(out)) == len(_json_texts(text)), where


@pytest.mark.parametrize(
    "text",
    [
        '{"u": "https:\\/\\/h.example\\/app;token=Sx9cretVal12345Qw"}',
        '{"conn":"jdbc:sqlserver:\\/\\/db.internal:1433;user=sa;password=Sx9cretVal12345Qw"}',
    ],
    ids=["url", "jdbc"],
)
def test_a_url_the_decoded_reading_reads_keeps_a_secret_the_text_as_written_masks(
    text: str,
) -> None:
    # The decoded reading reads one URL through its ``\/`` escapes; that Identifier
    # drops no Secret the text as written reads.
    assert "Sx9cretVal12345Qw" not in redact(text)[0]
    assert "Sx9cretVal12345Qw" not in redact_credentials(text)[0]


def test_a_label_at_a_string_start_with_no_escape_before_its_value_stays() -> None:
    # A value at the start of a string with no escape before it is read as written,
    # also when the text holds an escape: these literals are not at a line start.
    text = (
        'sys.stdout.write("done\\n")\n'
        'print("auth", "token: not-configured")\n'
        'print("token: not-configured\\n")\n'
        'notes = ["password: rotated-by-vault-nightly", "x"]\n'
        'cfg = {"msg": "token: not-configured"}\n'
    )
    assert redact(text)[0] == text
    for stream in (StreamRedactor(), LiveStreamRedactor()):
        out = "".join(stream.feed(text[k : k + 7]) for k in range(0, len(text), 7))
        assert out + stream.flush() == text, type(stream).__module__


@pytest.mark.parametrize("live", [False, True], ids=["structured", "live"])
def test_a_long_header_value_streamed_in_a_json_record_drops_to_its_decoded_line_end(
    live: bool,
) -> None:
    # Past the 4 KiB bound a stream drops a value the decoded reading holds to its decoded
    # line end, the escaped quote after it too, which the whole text keeps; the record and
    # the next line stream as written.
    value = synth(4500, ALNUM, 97)
    record = json.dumps({"content": f'X-API-Key: "{value}"\nmore', "next": "kept"})
    text = record + "\n" + json.dumps({"after": "kept"}) + "\n"
    cut = text.index(value) + 4200
    stream = LiveStreamRedactor() if live else StreamRedactor()
    out = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
    assert out == text[: text.index(value)] + TAG + text[text.index("\\nmore") :]
    assert json.loads(out.splitlines()[0])["next"] == "kept"
    assert json.loads(redact(text)[0].splitlines()[0])["next"] == "kept"


_RUN_VALUE = synth(5000, ALNUM, 75)


@pytest.mark.parametrize("tail", ["\\", "\\u00"], ids=["backslash", "u00"])
def test_a_dropped_run_ending_in_an_unfinished_escape_keeps_it_at_flush(tail: str) -> None:
    # The end of input after a run dropped past its bound cannot become an escape:
    # the stream ends with it, as the whole text does.
    text = "line\naws_session_token=" + _RUN_VALUE + tail
    cut = text.index(_RUN_VALUE) + 4200
    whole = redact(text)
    assert _RUN_VALUE[:40] not in whole[0] and whole[0].endswith(TAG + tail)
    assert _run_stream([text[:cut], text[cut:]]) == whole
    live = LiveStreamRedactor()
    assert live.feed(text[:cut]) + live.feed(text[cut:]) + live.flush() == whole[0]


@pytest.mark.parametrize("tail", ["\\", "\\u00"], ids=["backslash", "u00"])
def test_a_dropped_line_ending_in_an_unfinished_escape_drops_it_at_flush(tail: str) -> None:
    # A line drop's held end is on the line it drops, as the whole text masks it.
    text = "Cookie: session=" + _RUN_VALUE[:4500] + tail
    whole = redact(text)
    assert whole[0] == "Cookie: session=" + TAG
    for cut in (10, 1000, 4000, len(text)):
        assert _run_stream([text[:cut], text[cut:]]) == whole, cut
        live = LiveStreamRedactor()
        assert live.feed(text[:cut]) + live.feed(text[cut:]) + live.flush() == whole[0], cut


# Each JSON text an escaped key names a value in, with that value. A number that is the
# member's value is masked as a JSON string, so every output still parses.
ESCAPED_KEY_JSON = {
    "number": ('{"X-API-K\\u0065y": 123456789}', "123456789"),
    "negative": ('{"X-API-K\\u0065y": -12345678}', "12345678"),
    "exponent": ('{"X-API-K\\u0065y": 123456789.5e3}', "123456789"),
    "compact": ('{"X-API-K\\u0065y":123456789 }', "123456789"),
    "pretty": ('{\n  "X-API-K\\u0065y": 123456789\n}', "123456789"),
    "in_string": ('{"auth": "X-API-K\\u0065y: 123456789, more"}', "123456789"),
}


@pytest.mark.parametrize("name", list(ESCAPED_KEY_JSON))
def test_a_value_an_escaped_key_names_is_masked_and_the_json_still_parses(name: str) -> None:
    text, value = ESCAPED_KEY_JSON[name]
    json.loads(text)
    whole = redact(text)
    for out, again in ((whole[0], redact), (redact_credentials(text)[0], redact_credentials)):
        assert value not in out and json.loads(out)
        assert again(out)[0] == out
    splits = [[text[:cut], text[cut:]] for cut in range(len(text) + 1)]
    splits += [[text[k : k + n] for k in range(0, len(text), n)] for n in (1, 7)]
    for chunks in splits:
        assert _run_stream(chunks) == whole, chunks
        live = LiveStreamRedactor()
        assert "".join(live.feed(c) for c in chunks) + live.flush() == whole[0], chunks


# A number a plain key names, as the member after each kind of value, in JSON written
# directly: masked as a JSON string.
PLAIN_KEY_JSON = {
    "plain": '{"X-API-Key": 123456789}',
    "backslash_elsewhere": '{"X-API-Key": 123456789, "p": "a\\\\b"}',
    "after_string": '{"a": "b", "X-API-Key": 123456789}',
    "after_number": '{"a": -2.5e3, "X-API-Key": 123456789}',
    "after_literal": '{"a": true,\n  "X-API-Key": 123456789}',
    "after_array": '{"a": [1], "X-API-Key": 123456789}',
    "after_object": '{"a": {"b": null}, "X-API-Key": 123456789}',
}


@pytest.mark.parametrize("name", list(PLAIN_KEY_JSON))
def test_a_number_a_plain_key_names_is_masked_as_a_json_string(name: str) -> None:
    text = PLAIN_KEY_JSON[name]
    masked = text.replace("123456789", '"' + TAG + '"')
    json.loads(masked)
    assert redact(text)[0] == masked and redact_credentials(text)[0] == masked
    live = LiveStreamRedactor()
    assert _run_stream([text])[0] == masked and live.feed(text) + live.flush() == masked


# A number under a credential name outside a JSON object: no ``{`` before the name, and
# no ``,`` right after a JSON value. The mask stays bare.
BARE_NUMBER_LINES = {
    "yaml_quoted_name": '"X-API-Key": 123456789',
    "yaml_later_line": 'a: 1\n"X-API-Key": 123456789',
    "header": "X-API-Key: 123456789",
    "yaml": "api_key: 123456789",
    "env": "API_KEY=123456789",
    "prose_pair": 'x, "X-API-Key": 123456789',
    "header_value_pair": 'X-Note: a, "X-API-Key": 123456789',
}


@pytest.mark.parametrize("name", list(BARE_NUMBER_LINES))
def test_a_number_outside_a_json_object_keeps_the_bare_mask(name: str) -> None:
    text = BARE_NUMBER_LINES[name]
    masked = text.replace("123456789", TAG)
    assert redact(text)[0] == masked and redact_credentials(text)[0] == masked
    for cut in range(len(text) + 1):
        assert _run_stream([text[:cut], text[cut:]])[0] == masked, cut
        live = LiveStreamRedactor()
        assert live.feed(text[:cut]) + live.feed(text[cut:]) + live.flush() == masked, cut


@pytest.mark.parametrize(
    "value", ["123456789e", "--123456789", "10.0.123456789.5", "0123456789", "123456789."]
)
def test_a_value_that_is_not_a_json_number_keeps_the_bare_mask(value: str) -> None:
    text = '{"X-API-K\\u0065y": ' + value + "}"
    masked = '{"X-API-K\\u0065y": ' + TAG + "}"
    assert redact(text)[0] == masked and redact_credentials(text)[0] == masked
    for cut in range(len(text) + 1):
        assert _run_stream([text[:cut], text[cut:]])[0] == masked, cut
        live = LiveStreamRedactor()
        assert live.feed(text[:cut]) + live.feed(text[cut:]) + live.flush() == masked, cut


# A member name written with an escape that decodes to a credential's label masks what its
# plain name would, up to the closing quote as written: its JSON string value, named by the
# Secret the plain name finds there and the text as written does not, around each Secret
# the text as written masks, which keeps its own mask and rule. Otherwise the value stays
# as written, in the whole text and in both streams.
_ESCAPED_LABELS = {
    "x_api_key": ("X-API-Key", "X-API-K\\u0065y", ""),
    "authorization": ("Authorization", "Authorizati\\u006fn", "Bearer "),
    "password": ("password", "p\\u0061ssword", ""),
    "cookie": ("Cookie", "C\\u006fokie", "session="),
    "set_cookie": ("Set-Cookie", "S\\u0065t-Cookie", "sessionid="),
}
_LABEL_VALUES = {"plain": "{}", "escaped_quote": '{}"ab', "line_break": "{}\nline2"}
_MEMBER_SHAPES = {
    "compact": lambda m: json.dumps(m, separators=(",", ":")),
    "spaced": lambda m: json.dumps(m),
    "pretty": lambda m: json.dumps(m, indent=2),
    "later_member": lambda m: json.dumps({"a": 1, **m}),
    "after_long_member": lambda m: json.dumps({"a": _LONG_LINE, **m}),
}


def _streamed_alike(text: str, masked: str, sizes: tuple[int, ...] = (1, 7, 64, 4096)) -> None:
    for size in sizes:
        chunks = [text[k : k + size] for k in range(0, len(text), size)]
        assert _run_stream(chunks)[0] == masked, size
        live = LiveStreamRedactor()
        assert "".join(live.feed(c) for c in chunks) + live.flush() == masked, size


@pytest.mark.parametrize("shape", list(_MEMBER_SHAPES))
@pytest.mark.parametrize("value", list(_LABEL_VALUES))
@pytest.mark.parametrize("row", list(_ESCAPED_LABELS))
def test_an_escaped_label_masks_its_whole_json_string_value(
    row: str, value: str, shape: str
) -> None:
    name, escaped, prefix = _ESCAPED_LABELS[row]
    secret = prefix + _LABEL_VALUES[value].format(synth(24, ALNUM, 98))
    plain = _MEMBER_SHAPES[shape]({name: secret})
    assert TAG in redact(plain)[0]
    text = plain.replace(f'"{name}"', f'"{escaped}"')
    masked = _MEMBER_SHAPES[shape]({name: TAG}).replace(f'"{name}"', f'"{escaped}"')
    assert redact(text)[0] == masked and redact_credentials(text)[0] == masked
    assert redact(masked)[0] == masked
    _streamed_alike(text, masked)


@pytest.mark.parametrize("shape", ["compact", "pretty"])
@pytest.mark.parametrize(
    "name, escaped, value",
    [
        ("Cookie", "C\\u006fokie", "theme=dark"),
        ("Set-Cookie", "S\\u0065t-Cookie", "theme=dark; Path=/"),
        ("password", "p\\u0061ssword", "***"),
        ("Authorization", "Authorizati\\u006fn", "***"),
        ("X-API-Key", "X-API-K\\u0065y", "***"),
    ],
    ids=["cookie", "set_cookie", "password", "authorization", "x_api_key"],
)
def test_a_value_its_plain_name_keeps_stays_under_an_escaped_label(
    name: str, escaped: str, value: str, shape: str
) -> None:
    plain = _MEMBER_SHAPES[shape]({name: value})
    assert redact(plain)[0] == plain and redact_credentials(plain)[0] == plain
    text = plain.replace(f'"{name}"', f'"{escaped}"')
    assert redact(text)[0] == text and redact_credentials(text)[0] == text
    _streamed_alike(text, text)


@pytest.mark.parametrize(
    "text",
    [
        '{"X-API-K\\u0065y": null, "p\\u0061ssword": ""}',
        '{"p\\u0061ssword": true}',
        '{"p\\u0061ssword": {"min": 8}}',
    ],
    ids=["null_and_empty", "bool", "object"],
)
def test_an_escaped_label_with_no_string_to_mask_stays(text: str) -> None:
    assert redact(text)[0] == text and redact_credentials(text)[0] == text
    _streamed_alike(text, text, (1, 7, 64))


def test_a_streamed_value_an_escaped_label_names_past_the_hold_bound_drops_its_string() -> None:
    text = '{"p\\u0061ssword": "' + synth(5000, ALNUM, 96) + '", "next": 1}\nkept'
    assert redact(text)[0] == '{"p\\u0061ssword": "' + TAG + '", "next": 1}\nkept'
    _streamed_alike(text, '{"p\\u0061ssword": "' + TAG + '", "next": 1}\nkept', (64, 1000))


# Labels the escape check names its mask for as the plain name does, besides those above.
_RULE_LABELS = {
    **_ESCAPED_LABELS,
    "authorization_basic": ("Authorization", "Authorizati\\u006fn", "Basic "),
    "api_key": ("api-key", "api-k\\u0065y", ""),
    "private_token": ("private-token", "pr\\u0069vate-token", ""),
}


def _secret_rules(text: str) -> list[str]:
    return [rule for _start, _end, rule, tier in redact(text)[1] if tier == SECRET]


@pytest.mark.parametrize("shape", ["compact", "pretty"])
@pytest.mark.parametrize("row", list(_RULE_LABELS))
def test_an_escaped_label_names_its_mask_as_its_plain_name_does(row: str, shape: str) -> None:
    name, escaped, prefix = _RULE_LABELS[row]
    plain = _MEMBER_SHAPES[shape]({name: prefix + synth(32, ALNUM, 64)})
    text = plain.replace(f'"{name}"', f'"{escaped}"')
    rules = _secret_rules(plain)
    assert rules and _secret_rules(text) == rules


_B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_KEY_ID = "AKIA" + synth(16, _B32, 61)
_PAIR_VALUES = {
    "pair": f"{_KEY_ID} {SAMPLE_AWS_SECRET}",
    "pair_and_words": f"{_KEY_ID} {SAMPLE_AWS_SECRET} rotated weekly",
    "example_key_id": "AKIA" + synth(9, _B32, 62) + "EXAMPLE " + SAMPLE_AWS_SECRET,
}


# The pair is a credential the text as written holds, so the mask an escaped label adds
# keeps it the record the body gate refuses, over the hold bound too.
@pytest.mark.parametrize("tail", ["", " " + synth(4200, ALNUM, 63)], ids=["short", "past_hold"])
@pytest.mark.parametrize("value", list(_PAIR_VALUES))
@pytest.mark.parametrize(
    "row",
    ["authorization", "api_key", "private_token", "password", "cookie", "x_api_key", "set_cookie"],
)
def test_the_body_gate_refuses_an_aws_pair_under_an_escaped_label(
    row: str, value: str, tail: str
) -> None:
    name, escaped, _prefix = _RULE_LABELS[row]
    plain = json.dumps({"note": "x" * 21000, name: _PAIR_VALUES[value] + tail})
    text = plain.replace(f'"{name}"', f'"{escaped}"')
    assert f'"{escaped}"' in text
    assert body_field_match_refusal({"body": text}, "srv", "send", 20 * 1024) is not None


@pytest.mark.parametrize(
    "text, masked, rules",
    [
        (
            '{"C\\u006fokie": "session='
            + synth(32, ALNUM, 65)
            + "; t="
            + github_classic("ghp_", 66)
            + '"}',
            '{"C\\u006fokie": "' + TAG + TAG + '"}',
            ["http.session_cookie", "github.classic"],
        ),
        (
            '{"Authorizati\\u006fn": "' + _PAIR_VALUES["pair"] + '"}',
            '{"Authorizati\\u006fn": "' + _KEY_ID + " " + TAG + '"}',
            ["aws.secret_access_key"],
        ),
    ],
    ids=["cookie_and_github_token", "aws_pair"],
)
def test_an_escaped_labels_mask_keeps_each_mask_of_the_text_as_written(
    text: str, masked: str, rules: list[str]
) -> None:
    assert redact(text)[0] == masked and _secret_rules(text) == rules
    assert redact(masked)[0] == masked and redact_credentials(text)[0] == masked
    _streamed_alike(text, masked)


_GHP = github_classic("ghp_", 68)
_HEX40 = synth(40, "0123456789abcdef", 69)
_ARN = "arn:aws:iam::123456789012:role/"
# Values where a raw hit of the text as written is dropped for an Identifier that holds it
# (an ARN, a git object name), or where the rest of the value lies inside an ARN or a URL.
_HELD_BY_AN_IDENTIFIER = {
    "label_in_an_arn": f"{_GHP} {_ARN}aws_secret_access_key={SAMPLE_AWS_SECRET}",
    "rest_in_an_arn": f"x/{_KEY_ID}; {_ARN}{_GHP}/aws_secret_access_key={SAMPLE_AWS_SECRET}",
    "pair_with_an_object_name": f"{_KEY_ID} {_HEX40}",
    "rest_in_a_url": f"sid={synth(32, ALNUM, 70)}\\nhttps://u:{synth(32, ALNUM, 71)}@h.example/x/{_HEX40}",
}


@pytest.mark.parametrize("row", ["password", "api_key"])
@pytest.mark.parametrize("value", list(_HELD_BY_AN_IDENTIFIER))
def test_an_escaped_label_leaves_no_part_its_plain_name_masks(row: str, value: str) -> None:
    name, escaped, _prefix = _RULE_LABELS[row]
    plain = '{"' + name + '": "' + _HELD_BY_AN_IDENTIFIER[value] + '"}'
    text = plain.replace(f'"{name}"', f'"{escaped}"')
    masked = redact(text)[0]
    parts = [SAMPLE_AWS_SECRET, _GHP, _HEX40, _KEY_ID]
    assert [p for p in parts if p in masked] == [p for p in parts if p in redact(plain)[0]]
    assert redact(masked)[0] == masked and redact_credentials(text)[0] == masked
    _streamed_alike(text, masked)


def test_an_escaped_labels_value_past_the_hold_bound_is_masked_as_a_generic_secret() -> None:
    value = synth(5000, ALNUM, 67)
    text = '{"Authorizati\\u006fn": "' + value + '"}'
    start = text.index(value)
    spans = [s for s in redact(text)[1] if s[3] == SECRET]
    assert spans == [(start, start + len(value), "labelled.secret", SECRET)]


# A name that holds an escape but decodes to no credential's label (a letter escaped by
# hand, a letter outside ASCII from ``json.dumps``, a backslash, quote or tab from it,
# ``\/`` from PHP, ``\u0026`` from Go) is read as a plain name: its value's content reads
# as under that name, line starts included.
_ENCODED_NAMES = {
    "ascii_letter": "c\\u006fntent",
    "french": "r\\u00e9sultat",
    "chinese": "\\u7ed3\\u679c",
    "windows_path": "C:\\\\proj\\\\deploy.log",
    "quote_and_tab": 'say \\"hi\\"\\tnow',
    "php_slash": "src\\/deploy.sh",
    "go_ampersand": "build \\u0026 deploy",
}
_CONTENT = {
    "label_after_a_line_break": "line1\npassword: {}",
    "command_after_a_line_break": "out\ncurl -u admin:{} https://h.example.test",
    "command_at_the_start": 'curl -u "admin:{}" https://h.example.test',
}


@pytest.mark.parametrize("content", list(_CONTENT))
@pytest.mark.parametrize("key", list(_ENCODED_NAMES))
def test_a_value_an_escaped_name_names_reads_as_under_a_plain_name(key: str, content: str) -> None:
    plain = json.dumps({"msg": _CONTENT[content].format(synth(24, ALNUM, 97))})
    text = plain.replace('"msg"', f'"{_ENCODED_NAMES[key]}"')
    masked = redact(plain)[0].replace('"msg"', f'"{_ENCODED_NAMES[key]}"')
    assert TAG in masked
    assert redact(text)[0] == masked and redact_credentials(text)[0] == masked
    _streamed_alike(text, masked)


@pytest.mark.parametrize("lead", ["", "line1\n"])
def test_code_in_a_value_an_escaped_name_names_stays(lead: str) -> None:
    text = json.dumps({"content": lead + '{"X-API-Key": os.environ["API_KEY"]}'})
    text = text.replace('"content"', '"c\\u006fntent"')
    assert redact(text)[0] == text and redact_credentials(text)[0] == text
    _streamed_alike(text, text, (1, 7, 64))
