"""Two credentials written with nothing between them are masked whole."""

from __future__ import annotations

import base64
import string

import pytest
from redaction_structured_cases import (
    aws_key_id,
    aws_secret,
    b64url_json,
    github_classic,
    jwe,
    jwt,
    link_token,
    synth,
)

from kiro_crew.security.redaction_structured import TAG, StreamRedactor, redact
from kiro_crew.security.redaction_structured.model import SECRET
from kiro_crew.security.redaction_structured.table import TABLE, FormatRow
from kiro_crew.testing.synthetic_credentials import ALNUM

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
