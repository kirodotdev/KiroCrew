"""The review contract redacts repeated PEM headers with no END marker in linear time.

The block pattern's lazy tail read to the end of the text before failing on a
header no END marker followed, so a log repeating that header cost quadratic
time: about 4.6 s at 4,000 headers. ``redact`` now runs the block pattern only
up to the last END marker, and the bare headers past it are masked by the
credential stage, as before. The guard counts what the pattern is handed, never a
clock.
"""

from __future__ import annotations

import re

import pytest
from ai_review_workflows_helpers import _review_contract_module

HEADER = "-----BEGIN RSA " "PRIVATE KEY-----\n"
BLOCK = "-----BEGIN RSA " "PRIVATE KEY-----\nMIIEbody\n-----END RSA PRIVATE KEY-----"

#: ``redact`` before the fix, kept only as the oracle the fix must agree with.
_OLD_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN[A-Z ]*PRIVATE KEY-----.*?-----END[A-Z ]*PRIVATE KEY-----", re.DOTALL
)


def _old_redact(contract, text: str) -> str:
    text = _OLD_PEM_BLOCK_RE.sub("[REDACTED PRIVATE KEY]", text)
    text = contract._SECRET_RE.sub("[REDACTED]", text)
    text = contract._AUTH_RE.sub(lambda m: m.group(1) + ": [REDACTED]", text)
    text = contract._BEARER_RE.sub("Bearer [REDACTED]", text)
    text = contract._URLCRED_RE.sub(lambda m: m.group(1) + "[REDACTED]@", text)
    return contract._KV_RE.sub(lambda m: m.group(1) + "=[REDACTED]", text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "plain log line\nAuthorization: Basic abc\n",
        BLOCK,
        "before\n" + BLOCK + "\nafter",
        HEADER * 5 + BLOCK + "\n" + HEADER * 5,
        BLOCK + "\n" + BLOCK,
        HEADER + "no end here",
        "-----END RSA PRIVATE KEY-----" + HEADER,
        "-----END not a key\n" + BLOCK + "\n-----END nope",
        "-----BEGIN " "PRIVATE KEY-----x-----END PRIVATE KEY-----END PRIVATE KEY-----",
        "-----BEGIN " "PRIVATE KEY-----END PRIVATE KEY-----",
    ],
)
def test_redact_matches_the_old_output(text):
    contract = _review_contract_module()
    assert contract.redact(text) == _old_redact(contract, text)


def test_a_key_block_among_bare_headers_is_still_redacted():
    contract = _review_contract_module()
    out = contract.redact(HEADER * 50 + "\n" + BLOCK + "\n" + HEADER * 50)
    assert "[REDACTED PRIVATE KEY]" in out
    assert "MIIEbody" not in out


def test_a_bare_header_is_still_masked():
    contract = _review_contract_module()
    assert contract.redact(HEADER) == "[REDACTED]\n"


class _SubSpy:
    """Stands in for the block pattern and records each text ``redact`` hands it."""

    def __init__(self, pattern: re.Pattern[str]) -> None:
        self._pattern = pattern
        self.handed: list[str] = []

    def sub(self, repl: str, text: str) -> str:
        self.handed.append(text)
        return self._pattern.sub(repl, text)


@pytest.mark.parametrize(
    ("text", "handed"),
    [
        (HEADER * 4000, []),
        (BLOCK + "\n" + HEADER * 4000, [BLOCK]),
        (HEADER * 3 + BLOCK + HEADER * 4000, [HEADER * 3 + BLOCK]),
    ],
    ids=["bare-headers", "block-then-headers", "headers-block-headers"],
)
def test_the_block_pattern_never_sees_headers_past_the_last_end_marker(monkeypatch, text, handed):
    """Work counted, not timed: the lazy tail rescans only text with no END marker after it.

    Every header the pattern is handed has an END marker after it, so each attempt
    succeeds and the scan moves past the block it matched; the unterminated headers,
    which cost one read to the end each, never reach it.
    """
    contract = _review_contract_module()
    spy = _SubSpy(contract._PEM_BLOCK_RE)
    monkeypatch.setattr(contract, "_PEM_BLOCK_RE", spy)
    out = contract.redact(text)
    assert spy.handed == handed
    assert "BEGIN" not in out
