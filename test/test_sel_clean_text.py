"""The SEL redaction pass scans a short clean string once (``kiro_crew.sel_clean_text``).

Pins, against a REAL synchronous security event log and the real governance evaluator:

* a decision's ``governance_decision`` rows are the same rows, field for field, whether
  the strings were scanned fresh or found clean before, on the allowed path and on a
  denial alike, and every row the decision writes is still written in the same order;
* a second decision over the same strings runs no second full pass;
* a string the pass rewrote is never remembered, and a string whose pass depends on
  more than its characters always gets the full pass.
"""

from __future__ import annotations

import importlib
import json
import sys
from types import SimpleNamespace

import pytest
from sel_helpers import reset_singleton  # noqa: F401 -- fixture requested by name

from kiro_crew import sel as sel_mod
from kiro_crew import sel_clean_text
from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT as HOSTED
from kiro_crew.decisions import capability
from kiro_crew.sel import SecurityEventLog
from kiro_crew.testing import synthetic_credentials

SURFACE = "chat-clean-text"
POINT = "memory.recall"
MODEL = "jev-latest"
#: The fields that differ between any two rows by construction.
_VOLATILE = ("event_id", "timestamp", "prev_hash", "entry_hash")


class _CountingSub:
    """Wraps the SEL-only any-case AWS key pattern; one ``sub`` call is one full pass."""

    def __init__(self, pattern) -> None:
        self._pattern = pattern
        self.calls = 0

    def sub(self, repl, text):
        self.calls += 1
        return self._pattern.sub(repl, text)


@pytest.fixture(autouse=True)
def _fresh_memo():
    sel_clean_text.reset()
    yield
    sel_clean_text.reset()


@pytest.fixture
def log(tmp_path, monkeypatch):
    real = SecurityEventLog(base_dir=tmp_path, sync=True)
    monkeypatch.setattr(sel_mod, "sel", lambda: real)
    return real


@pytest.fixture
def passes(monkeypatch):
    counter = _CountingSub(sel_mod._AWS_KEY_ANYCASE_RE)
    monkeypatch.setattr(sel_mod, "_AWS_KEY_ANYCASE_RE", counter)
    return counter


def _install_policy(monkeypatch, decisions: dict | None) -> None:
    from kiro_crew.platform import context as pc
    from kiro_crew.platform.governance import parse_policy

    ceiling = None
    if decisions is not None:
        ceiling = parse_policy(
            {"version": 1, "boot": {"fail_closed": True}, "capabilities": {"decisions": decisions}}
        )
    monkeypatch.setattr(pc, "current_context", lambda: SimpleNamespace(governance=ceiling))


def _decide() -> tuple[bool, bool]:
    """The two governed questions the send path asks for one hosted decision."""
    consent_denied = capability.is_decisions_denied(SURFACE, local=False, provider="jev")
    lists_denied = capability.targets_denied(SURFACE, point=POINT, model=MODEL, endpoint=HOSTED)
    return consent_denied, lists_denied


def _rows(log: SecurityEventLog) -> list[dict]:
    path = log._dir / "security_events.jsonl"
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row.get("event_type") != "governance_decision":
            continue
        for key in _VOLATILE:
            row.pop(key, None)
        out.append(row)
    return out


def _items(rows: list[dict]) -> list[tuple[str, str]]:
    return [(r["resources"], r["outcome"]) for r in rows]


def _expected_items(outcomes: dict[str, str]) -> list[tuple[str, str]]:
    from kiro_crew.platform.governance_parts.matching import url_policy_hosts

    items = ["", "providers:jev", f"points:{POINT}", f"models:{MODEL}"]
    items += [f"endpoints:{h}" for h in url_policy_hosts(HOSTED)]
    return [(i, outcomes.get(i, "allowed")) for i in items]


class TestDecisionRows:
    def test_an_allowed_decision_writes_every_row_once_and_rescans_nothing(
        self, monkeypatch, log, passes
    ):
        _install_policy(monkeypatch, {"enabled": True})
        assert _decide() == (False, False)
        first_passes = passes.calls
        first = _rows(log)
        assert _items(first) == _expected_items({})
        assert first_passes > 0

        assert _decide() == (False, False)
        rows = _rows(log)
        second = rows[len(first) :]
        assert passes.calls == first_passes
        assert second == first

    def test_a_denial_writes_the_same_rows_warm_and_cold(self, monkeypatch, log):
        _install_policy(
            monkeypatch, {"enabled": True, "scopes": {"models": {"mode": "deny", "deny": [MODEL]}}}
        )
        assert _decide() == (False, True)
        cold = _rows(log)
        assert _items(cold) == _expected_items({f"models:{MODEL}": "denied"})

        assert _decide() == (False, True)
        warm = _rows(log)[len(cold) :]
        assert warm == cold

    def test_rows_match_the_full_pass_on_every_string(self, monkeypatch, log):
        _install_policy(
            monkeypatch, {"enabled": True, "scopes": {"models": {"mode": "deny", "deny": [MODEL]}}}
        )
        _decide()
        _decide()
        remembered = _rows(log)
        monkeypatch.setattr(sel_clean_text, "_eligible", lambda _text: False)
        _decide()
        full = _rows(log)[len(remembered) :]
        assert full == remembered[: len(full)]


class TestWhatIsRemembered:
    def test_a_rewritten_string_is_never_remembered(self, passes):
        key = synthetic_credentials.github_classic()
        assert key not in sel_mod._redact_text(key)
        assert key not in sel_mod._redact_text(key)
        assert passes.calls == 2
        assert sel_clean_text.size() == 0

    def test_a_clean_string_is_scanned_once(self, passes):
        assert sel_mod._redact_text("points:memory.recall") == "points:memory.recall"
        assert sel_mod._redact_text("points:memory.recall") == "points:memory.recall"
        assert passes.calls == 1

    @pytest.mark.parametrize(
        "text",
        [
            "https://host.example/path?token=abc",
            "a=b",
            "x" * (sel_clean_text.MAX_CHARS + 1),
            "caf\u00e9",
            "tab\there",
            "zero\u200bwidth",
        ],
    )
    def test_a_string_outside_the_safe_shape_always_gets_the_full_pass(self, passes, text):
        sel_mod._redact_text(text)
        sel_mod._redact_text(text)
        assert passes.calls == 2
        assert sel_clean_text.size() == 0

    def test_a_failed_detector_table_bypasses_what_was_remembered(self, monkeypatch, passes):
        from kiro_crew.security.redaction_structured import compat

        sel_mod._redact_text("allowed")
        monkeypatch.setattr(compat, "_LOAD_FAILED", True)
        out = sel_mod._redact_text("allowed")
        assert passes.calls == 2
        assert out != "allowed"

    def test_a_stream_look_behind_bypasses_what_was_remembered(self, passes):
        from kiro_crew.security.redaction_structured import compat

        sel_mod._redact_text("allowed")
        with compat.look_behind("context before", "allowed"):
            sel_mod._redact_text("allowed")
        assert passes.calls == 2

    def test_the_set_is_bounded(self, monkeypatch):
        monkeypatch.setattr(sel_clean_text, "MAX_ENTRIES", 3)
        for i in range(7):
            sel_mod._redact_text(f"item-{i}")
        assert 0 < sel_clean_text.size() <= 3


def test_an_unloaded_detector_module_takes_the_full_pass(monkeypatch):
    """With the plan's modules missing, the memo never imports them: the full pass runs."""
    monkeypatch.delitem(
        sys.modules, "kiro_crew.security.redaction_structured.headers", raising=False
    )
    calls = []

    def full(text):
        calls.append(text)
        return text

    assert sel_clean_text.redact("points:memory.recall", full) == "points:memory.recall"
    assert sel_clean_text.redact("points:memory.recall", full) == "points:memory.recall"
    assert calls == ["points:memory.recall", "points:memory.recall"]
    assert sel_clean_text.size() == 0


def test_the_pass_that_loads_the_detectors_seeds_the_memo(monkeypatch):
    """The first pass in a process loads the plan's modules; its clean result is kept."""
    importlib.import_module("kiro_crew.security.redaction_structured.compat")
    name = "kiro_crew.security.redaction_structured.headers"
    loaded = importlib.import_module(name)
    monkeypatch.delitem(sys.modules, name)
    calls = []

    def full(text):
        calls.append(text)
        sys.modules[name] = loaded
        return text

    assert sel_clean_text.redact("points:memory.recall", full) == "points:memory.recall"
    assert sel_clean_text.redact("points:memory.recall", full) == "points:memory.recall"
    assert calls == ["points:memory.recall"]
