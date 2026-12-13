"""A bad ``agent`` field value is warned about once per disk read, not on every config load.

Every ``KiroCrewConfig.load()`` rebuilds the ``agent`` section, whether the parsed
document came from disk or from the fingerprint cache, and a running gateway loads
config many times a minute. ``ConfigDocument.disk_read`` documents the rule the build's
advisory warnings follow ("a cached load does not repeat them"), and the loader clears
the ``agent`` field coercers' warn-once set on each disk read, as it clears
``_REPORTED_CLAMPS``. Without that rule, one typo in ``config.json`` would write the
same WARNING line once per load; with it, a file read again warns once again.

The test counts log records; it never reads a clock, and counts the same on Windows.
"""

from __future__ import annotations

import json
import logging

import pytest

from kiro_crew import acp_backends
from kiro_crew.config import sections_agent_fields
from kiro_crew.config.loader import KiroCrewConfig

LOADS = 20

#: One bad value per coercer that logs, and the text its warning starts with.
BAD_AGENT_SECTION = {
    "model_context_tokens": {"server-a/org/model-7b": 12, "ok-model": 4096},
    "acp_failover": {"enabled": True, "chain": ["claude", "no-such-harness"]},
    "kas_bundle_url": "http://mirror.example",
    "optimizer_instructions": "x" * 5000,
}
PREFIXES = {
    "model_context_tokens": "agent.model_context_tokens: ignoring",
    "acp_failover": "agent.acp_failover.chain: ignoring",
    "kas_bundle_url": "agent.kas_bundle_url",
    "optimizer_instructions": "agent.optimizer_instructions: ignoring",
}


def _counts(caplog: pytest.LogCaptureFixture) -> dict[str, int]:
    messages = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.config.loader" and r.levelno == logging.WARNING
    ]
    return {key: sum(m.startswith(p) for m in messages) for key, p in PREFIXES.items()}


def _only_claude_selectable(monkeypatch) -> None:
    """The failover chain keeps ``claude`` whatever this host's edition can select."""
    monkeypatch.setattr(acp_backends, "selectable_backend_values", lambda: ["", "claude"])


def _write(path, agent: dict) -> None:
    path.write_text(json.dumps({"agent": agent}), encoding="utf-8")


def _settle(path, agent: dict) -> None:
    """Write *agent* and load until the loader serves the file from its cache.

    The first load writes the file back once, so the second reads it as written.
    """
    _write(path, agent)
    KiroCrewConfig.load()
    KiroCrewConfig.load()


def test_loads_with_no_disk_read_repeat_no_warning(tmp_path, monkeypatch, caplog):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: cfg_file)
    _only_claude_selectable(monkeypatch)
    _settle(cfg_file, BAD_AGENT_SECTION)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        for _ in range(LOADS):
            cfg = KiroCrewConfig.load()
    # The values are still coerced as before: only the logging changed.
    assert cfg.agent.model_context_tokens == {"ok-model": 4096}
    assert cfg.agent.acp_failover["chain"] == ["claude"]
    assert cfg.agent.kas_bundle_url == "https://kas.crew.kiro.dev"
    assert cfg.agent.optimizer_instructions == ""
    counts = _counts(caplog)
    assert counts == {key: 0 for key in PREFIXES}, (
        f"{LOADS} loads of an unchanged config.json logged these warnings {counts}; "
        "a load that reads no file owes none"
    )


def test_a_changed_file_warns_once_again(tmp_path, monkeypatch, caplog):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: cfg_file)
    _only_claude_selectable(monkeypatch)
    _settle(cfg_file, BAD_AGENT_SECTION)
    caplog.clear()
    document = json.loads(cfg_file.read_text(encoding="utf-8"))
    document["agent"]["model_context_tokens"] = {"second-typo": 13}
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg_file.write_text(json.dumps(document), encoding="utf-8")
        for _ in range(LOADS):
            KiroCrewConfig.load()
    counts = _counts(caplog)
    # The read of the changed file names every bad value once, the unchanged ones too.
    assert counts == {
        key: 1 for key in PREFIXES
    }, f"{LOADS} loads after one edit logged these warnings {counts}; each bad value is owed one"
    windows = [m for m in caplog.messages if m.startswith(PREFIXES["model_context_tokens"])]
    assert len(windows) == 1 and "'second-typo'" in windows[0], windows


# The per-test reset (``test/conftest_resets_agent_fields.py``) must clear the
# warn-once set between tests, or one test's warning silences the next test's when a
# coercer runs with no disk read between them. Both call the coercer directly and run
# in one xdist group, so they share a worker and its process-wide set.
_SAME_BAD_VALUE = "http://same-mirror.example"


def _kas_url_warnings(caplog: pytest.LogCaptureFixture) -> int:
    return sum(
        r.getMessage().startswith(PREFIXES["kas_bundle_url"])
        for r in caplog.records
        if r.name == "kiro_crew.config.loader"
    )


@pytest.mark.xdist_group("agent_field_warnings_reset")
@pytest.mark.parametrize("turn", ["first", "second"])
def test_a_later_test_sees_the_same_warning_again(turn, caplog):
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        sections_agent_fields.coerce_kas_bundle_url(_SAME_BAD_VALUE)
    assert _kas_url_warnings(caplog) == 1, f"the {turn} test saw no kas_bundle_url warning"
