"""A bad config value is warned about once per disk read, not on every config load.

Every ``KiroCrewConfig.load()`` rebuilds every section, whether the parsed document
came from disk or from the fingerprint cache, and a running gateway loads config many
times a minute. ``ConfigDocument.disk_read`` documents the rule the build's advisory
warnings follow ("a cached load does not repeat them"), and the loader clears the
``agent`` field coercers' warn-once set on each disk read, as it clears
``_REPORTED_CLAMPS``. The ``memory.history_idle_hours``, ``work_ledger.max_depth`` and two
``session`` readers in ``config.section_builders`` and ``config.loader_builders``, and the
``skills`` and ``session_summary`` checks in ``config.memory_sections``, log through the
same set. Without that rule, one typo in ``config.json`` would write the same WARNING line
once per load; with it, a file read again warns once again.

The test counts log records; it never reads a clock, and counts the same on Windows.
"""

from __future__ import annotations

import json
import logging

import pytest

from kiro_crew import acp_backends
from kiro_crew.config import sections_agent_fields
from kiro_crew.config.fields import field_default
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.memory_sections import HISTORY_IDLE_HOURS_MIN, MemoryConfig
from kiro_crew.config.sections import HARNESS_BACKGROUND_HOLD_SECS_MIN, IDLE_EXEMPT_KEY_MAX_CHARS
from kiro_crew.config.service_sections import WorkLedgerConfig
from kiro_crew.work_vocab import WORK_MAX_DEPTH_MIN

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
    "history_idle_hours": "Config: memory.history_idle_hours",
    "max_depth": "Config: work_ledger.max_depth",
}

#: A ``memory.history_idle_hours`` its reader raises to the floor or replaces with the
#: default, and the value it loads as. ``work_ledger.max_depth`` is one below its range,
#: which its reader refuses for the default.
IDLE_HOURS = [
    pytest.param(HISTORY_IDLE_HOURS_MIN / 2, HISTORY_IDLE_HOURS_MIN, id="idle-hours-floored"),
    pytest.param(
        -1.0, float(field_default(MemoryConfig, "history_idle_hours")), id="idle-hours-refused"
    ),
]
BAD_MAX_DEPTH = WORK_MAX_DEPTH_MIN - 1

#: The section checks that log through the same set, one per row: the value written,
#: the text its warning starts with, and the value it loads as.
SECTION_CHECKS = [
    pytest.param("skills", "max_triggered", -1, "max_triggered -1 < 0", 0, id="skills"),
    pytest.param(
        "session_summary", "min_user_turns", 0, "min_user_turns 0 < 1", 1, id="session_summary"
    ),
    pytest.param(
        "session",
        "harness_background_hold_secs",
        HARNESS_BACKGROUND_HOLD_SECS_MIN - 1,
        "session.harness_background_hold_secs=",
        HARNESS_BACKGROUND_HOLD_SECS_MIN,
        id="session-background-hold",
    ),
    pytest.param(
        "session",
        "idle_exempt_keys",
        ["k" * (IDLE_EXEMPT_KEY_MAX_CHARS + 1)],
        "session.idle_exempt_keys: dropped",
        [],
        id="session-idle-exempt-keys",
    ),
]


def _loader_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The text of each WARNING record on the loader's logger."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.config.loader" and r.levelno == logging.WARNING
    ]


def _warned(caplog: pytest.LogCaptureFixture, prefix: str) -> int:
    """How many of the loader's WARNING lines start with *prefix*."""
    return sum(message.startswith(prefix) for message in _loader_warnings(caplog))


def _counts(caplog: pytest.LogCaptureFixture) -> dict[str, int]:
    return {key: _warned(caplog, prefix) for key, prefix in PREFIXES.items()}


def _only_claude_selectable(monkeypatch) -> None:
    """The failover chain keeps ``claude`` whatever this host's edition can select."""
    monkeypatch.setattr(acp_backends, "selectable_backend_values", lambda: ["", "claude"])


def _bad_document(idle_hours: float) -> dict:
    """The bad ``agent`` values, *idle_hours* and the refused ``work_ledger.max_depth``."""
    return {
        "agent": BAD_AGENT_SECTION,
        "memory": {"history_idle_hours": idle_hours},
        "work_ledger": {"max_depth": BAD_MAX_DEPTH},
    }


def _settle(path, document: dict) -> None:
    """Write *document* and load until the loader serves the file from its cache.

    The first load writes the file back once, so the second reads it as written.
    """
    path.write_text(json.dumps(document), encoding="utf-8")
    KiroCrewConfig.load()
    KiroCrewConfig.load()


@pytest.mark.parametrize(("idle_hours", "idle_loaded"), IDLE_HOURS)
def test_loads_with_no_disk_read_repeat_no_warning(
    tmp_path, monkeypatch, caplog, idle_hours, idle_loaded
):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: cfg_file)
    _only_claude_selectable(monkeypatch)
    _settle(cfg_file, _bad_document(idle_hours))
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        for _ in range(LOADS):
            cfg = KiroCrewConfig.load()
    # The values are still coerced as before: only the logging changed.
    assert cfg.agent.model_context_tokens == {"ok-model": 4096}
    assert cfg.agent.acp_failover["chain"] == ["claude"]
    assert cfg.agent.kas_bundle_url == "https://kas.crew.kiro.dev"
    assert cfg.agent.optimizer_instructions == ""
    assert cfg.memory.history_idle_hours == idle_loaded
    assert cfg.work_ledger.max_depth == field_default(WorkLedgerConfig, "max_depth")
    counts = _counts(caplog)
    assert counts == {key: 0 for key in PREFIXES}, (
        f"{LOADS} loads of an unchanged config.json logged these warnings {counts}; "
        "a load that reads no file owes none"
    )


@pytest.mark.parametrize(("idle_hours", "idle_loaded"), IDLE_HOURS)
def test_a_changed_file_warns_once_again(tmp_path, monkeypatch, caplog, idle_hours, idle_loaded):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: cfg_file)
    _only_claude_selectable(monkeypatch)
    _settle(cfg_file, _bad_document(idle_hours))
    caplog.clear()
    document = json.loads(cfg_file.read_text(encoding="utf-8"))
    document["agent"]["model_context_tokens"] = {"second-typo": 13}
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg_file.write_text(json.dumps(document), encoding="utf-8")
        for _ in range(LOADS):
            cfg = KiroCrewConfig.load()
    assert cfg.memory.history_idle_hours == idle_loaded
    assert cfg.work_ledger.max_depth == field_default(WorkLedgerConfig, "max_depth")
    counts = _counts(caplog)
    # The read of the changed file names every bad value once, the unchanged ones too.
    assert counts == {
        key: 1 for key in PREFIXES
    }, f"{LOADS} loads after one edit logged these warnings {counts}; each bad value is owed one"
    windows = [
        message
        for message in _loader_warnings(caplog)
        if message.startswith(PREFIXES["model_context_tokens"])
    ]
    assert len(windows) == 1 and "'second-typo'" in windows[0], windows


@pytest.mark.parametrize(("section", "key", "stored", "prefix", "loaded"), SECTION_CHECKS)
def test_a_section_check_warns_once_per_read(
    tmp_path, monkeypatch, caplog, section, key, stored, prefix, loaded
):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: cfg_file)
    _settle(cfg_file, {section: {key: stored}})
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        for _ in range(LOADS):
            KiroCrewConfig.load()
        cached = _warned(caplog, prefix)
        # The settled file with one unrelated key changed, so the next load reads it again.
        document = json.loads(cfg_file.read_text(encoding="utf-8"))
        document.setdefault("cron", {})["sign_in_notice"] = False
        cfg_file.write_text(json.dumps(document), encoding="utf-8")
        for _ in range(LOADS):
            cfg = KiroCrewConfig.load()
    assert getattr(getattr(cfg, section), key) == loaded
    total = _warned(caplog, prefix)
    assert (cached, total) == (0, 1), (
        f"{section}.{key}: {LOADS} loads of an unchanged file logged {cached} warnings and "
        f"{LOADS} after one edit brought the total to {total}; owed none, then one"
    )


# The per-test reset (``test/conftest_resets_agent_fields.py``) must clear the
# warn-once set between tests, or one test's warning silences the next test's when a
# coercer runs with no disk read between them. Both call the coercer directly and run
# in one xdist group, so they share a worker and its process-wide set.
_SAME_BAD_VALUE = "http://same-mirror.example"


@pytest.mark.xdist_group("agent_field_warnings_reset")
@pytest.mark.parametrize("turn", ["first", "second"])
def test_a_later_test_sees_the_same_warning_again(turn, caplog):
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        sections_agent_fields.coerce_kas_bundle_url(_SAME_BAD_VALUE)
    kas_url_warnings = _warned(caplog, PREFIXES["kas_bundle_url"])
    assert kas_url_warnings == 1, f"the {turn} test saw no kas_bundle_url warning"
