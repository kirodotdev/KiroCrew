"""The URL pass then the credential pass, planning the text once when it can.

``security.redact_exfiltration_urls_then_credentials`` is the two-pass order every
human-facing scrub runs (``external_text._redact_untrusted``). Two things are pinned:

* its output is byte for byte the two passes run one after the other;
* when the URL pass leaves the text unchanged, the credential scanner
  (``security.redaction._credential_redaction_plan``) reads that text once, not twice.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew import external_text
from kiro_crew.security import (
    exfil,
    redact_credentials,
    redact_exfiltration_urls,
    redact_exfiltration_urls_then_credentials,
    redaction,
)
from kiro_crew.testing.synthetic_credentials import aws_secret, github_classic

_TOKEN = github_classic()
_SECRET = aws_secret()

#: One text per branch of the URL pass: no URL; a URL and no credential; a URL and a
#: credential outside it; a credential inside a URL; credentials inside and outside.
_TEXTS = (
    "",
    "plain words with no link",
    "see https://example.com/docs/page for the steps",
    f"the key {_TOKEN} sits next to https://example.com/docs/page",
    f"https://example.com/hook?access_token={_TOKEN}",
    f"{_TOKEN} then https://example.com/hook?access_token={_TOKEN} and secret={_SECRET}",
    "two links https://a.example.com/x and https://b.example.com/y?q=1\nline two",
)


@pytest.fixture
def scanned(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every text handed to the credential scanner, in order."""
    seen: list[str] = []
    real = redaction._credential_redaction_plan

    def plan(text: str, *args: Any, **kwargs: Any) -> Any:
        seen.append(text)
        return real(text, *args, **kwargs)

    monkeypatch.setattr(redaction, "_credential_redaction_plan", plan)
    monkeypatch.setattr(exfil, "_credential_redaction_plan", plan)
    return seen


@pytest.mark.parametrize("text", _TEXTS)
def test_output_is_the_two_passes_in_order(text: str) -> None:
    expected = redact_credentials(redact_exfiltration_urls(text)[0])[0]
    assert redact_exfiltration_urls_then_credentials(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "see https://example.com/docs/page for the steps",
        f"the key {_TOKEN} sits next to https://example.com/docs/page",
    ],
)
def test_unchanged_url_pass_plans_the_text_once(scanned: list[str], text: str) -> None:
    redact_exfiltration_urls_then_credentials(text)
    assert scanned == [text]


def test_rewritten_url_pass_plans_the_rewritten_text(scanned: list[str]) -> None:
    text = f"https://example.com/hook?access_token={_TOKEN}"
    rewritten = redact_exfiltration_urls(text)[0]
    assert rewritten != text
    scanned.clear()
    out = redact_exfiltration_urls_then_credentials(text)
    assert _TOKEN not in out
    assert scanned == [text, rewritten]


def test_untrusted_scrub_goes_through_the_fused_pass(scanned: list[str]) -> None:
    text = "see https://example.com/docs/page for the steps"
    assert external_text.scrub_untrusted_text(text) == text
    assert scanned == [text]
