"""Two credentials written with nothing between them are masked whole."""

from __future__ import annotations

import base64
import string

import pytest
from redaction_structured_cases import aws_key_id, aws_secret, github_classic, link_token, synth

from kiro_crew.security.redaction_structured import TAG, StreamRedactor, redact
from kiro_crew.security.redaction_structured.model import SECRET
from kiro_crew.security.redaction_structured.table import TABLE, FormatRow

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
