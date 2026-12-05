"""Owner-defined redaction rules (``security.redaction_rules``): email, phone, literal terms."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from redaction_structured_cases import github_classic

from kiro_crew import security
from kiro_crew.platform.defaults import DefaultCredentialPolicy
from kiro_crew.security import redaction_custom, redaction_switch
from kiro_crew.security.redaction import CREDENTIAL_REDACTION_TAGS

AKIA = github_classic(seed=11)  # a token the structured detectors mask


@pytest.fixture
def set_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # Credential redaction defaults to off in tests; turn it on so composition is observable.
    monkeypatch.setattr(redaction_switch, "_path", lambda: tmp_path / "redaction.json")
    monkeypatch.setattr(redaction_switch, "DEFAULT_REDACTION_ENABLED", True)

    def _set(rules: object) -> None:
        doc = {} if rules is None else {"security": {"redaction_rules": rules}}
        (tmp_path / "config.json").write_text(json.dumps(doc))

    return _set


def _redact(text: str) -> str:
    return DefaultCredentialPolicy().redact(text)


def test_email_is_masked(set_rules) -> None:
    set_rules([{"type": "email"}])
    assert _redact("mail a.b@corp.com now") == "mail [REDACTED: email] now"


def test_phone_is_masked_and_short_numbers_are_left_alone(set_rules) -> None:
    set_rules([{"type": "phone"}])
    assert _redact("call +1 (512) 555-0142 or 512-555-0142.") == (
        "call [REDACTED: phone] or [REDACTED: phone]."
    )
    assert _redact("order 20261205 and 12345") == "order 20261205 and 12345"


def test_term_is_case_insensitive_and_literal(set_rules) -> None:
    set_rules([{"type": "term", "value": "Project Falcon"}, {"type": "term", "value": "a.b"}])
    assert _redact("project FALCON ships") == "[REDACTED: term] ships"
    assert _redact("a.b and axb") == "[REDACTED: term] and axb"


def test_default_off_is_byte_identical_and_does_not_import_the_module(
    set_rules, tmp_path: Path
) -> None:
    corpus = [f"mail a@b.com {AKIA} 512-555-0142", "plain text", ""]
    for rules in (None, []):
        set_rules(rules)
        assert [_redact(t) for t in corpus] == [security.redact(t) for t in corpus]
    code = (
        "import os, sys\n"
        f"os.environ['KIROCREW_HOME'] = {str(tmp_path)!r}\n"
        "from kiro_crew.platform.defaults import DefaultCredentialPolicy\n"
        "DefaultCredentialPolicy().redact('a@b.com')\n"
        "sys.exit(1 if 'kiro_crew.security.redaction_custom' in sys.modules else 0)\n"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_composes_with_credentials_and_uses_its_own_tag(set_rules) -> None:
    set_rules([{"type": "email"}])
    out = _redact(f"{AKIA} a@b.com")
    assert AKIA not in out and "[REDACTED: email]" in out
    assert "[REDACTED: email]" not in CREDENTIAL_REDACTION_TAGS
    assert not any(tag.startswith("[REDACTED: email") for tag in CREDENTIAL_REDACTION_TAGS)


@pytest.mark.parametrize(
    "rules",
    ["email", 7, {"type": "email"}, [{"type": "ssn"}], [{"type": "term", "value": ""}], [3, None]],
)
def test_malformed_rules_never_raise_or_disable_credentials(set_rules, rules) -> None:
    set_rules(rules)
    out = _redact(f"{AKIA} a@b.com")
    assert AKIA not in out
    assert redaction_custom.apply("a@b.com", rules)[0] == "a@b.com"


def test_scan_is_bounded_on_a_large_input() -> None:
    rules = [{"type": "email"}, {"type": "phone"}, {"type": "term", "value": "x"}]
    for blob in ("a@" * 500_000, "7" * 1_000_000, "a" * 1_000_000 + "@"):
        start = time.perf_counter()
        redaction_custom.apply(blob, rules)
        assert time.perf_counter() - start < 15  # flake-ok: linear-work guard, cap is 10x+ headroom


def test_chat_save_seam_masks_email(set_rules) -> None:
    from kiro_crew.platform.context import redact_via_context

    set_rules([{"type": "email"}])
    assert redact_via_context("hi a@b.com") == "hi [REDACTED: email]"
