"""A bad config value is warned about once per disk read, not on every config load.

Every ``KiroCrewConfig.load()`` rebuilds every section, whether the parsed document
came from disk or from the fingerprint cache, and a running gateway loads config many
times a minute. ``ConfigDocument.disk_read`` documents the rule the build's advisory
warnings follow ("a cached load does not repeat them"), and the loader clears the
``agent`` field coercers' warn-once set on each disk read, as it clears
``_REPORTED_CLAMPS``. The other config readers that ignore or replace a stored value log
through the same set. Without that rule, one typo in ``config.json`` would write the same
WARNING line once per load; with it, a file read again warns once again.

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

#: The other config readers that log through the same set, one per row: a document with
#: the values that reader ignores or replaces, and the text each log line starts with.
READER_CHECKS = [
    pytest.param(
        {
            "instances": {
                "warm_set_cap": -1,
                "tunnel_base_port": 70000,
                "connect_timeout_secs": 0.5,
                "mint_timeout_secs": 100000,
                "max_recovery_attempts": 0,
                "recover_backoff_max_secs": 0,
                "probe_failure_threshold": 0,
            }
        },
        [
            "instances.warm_set_cap -1",
            "instances.tunnel_base_port 70000",
            "instances.connect_timeout_secs 0.5",
            "instances.mint_timeout_secs 100000",
            "instances.max_recovery_attempts 0",
            "instances.recover_backoff_max_secs 0",
            "instances.probe_failure_threshold 0",
        ],
        id="instances",
    ),
    pytest.param(
        {
            "telemetry": {
                "export_interval_seconds": 0,
                "retention_days": -1,
                "max_total_mb": -1,
                "beacon_endpoint": "http://plain.example",
            }
        },
        ["export_interval_seconds 0", "retention_days -1", "max_total_mb -1", "beacon_endpoint"],
        id="telemetry",
    ),
    pytest.param(
        {"dashboard": {"tailscale": {"pin_scope": "bogus", "https_port": 0}}},
        ["dashboard.tailscale.pin_scope 'bogus'", "dashboard.tailscale.https_port 0"],
        id="tailscale",
    ),
    pytest.param(
        {"dashboard": {"tailscale": {"trust_identity": "true", "allowed_logins": ["a@b", 1]}}},
        [
            "config: 'dashboard.tailscale.trust_identity'",
            "config: 'dashboard.tailscale.allowed_logins'",
            "config: skipping write-back migration",
        ],
        id="tailscale-degraded",
    ),
    pytest.param(
        {"dashboard": {"tailscale": {"trust_identity": True, "allowed_logins": []}}},
        ["dashboard.tailscale.trust_identity is on but allowed_logins is empty"],
        id="tailscale-empty-allowlist",
    ),
    pytest.param(
        {
            "agent": {
                "child_env_defaults": {"NOPE_THREADS": "4", "TOKIO_WORKER_THREADS": "x"},
                "env": {"1BAD": "x"},
            }
        },
        [
            "agent.child_env_defaults: ignoring 'NOPE_THREADS'",
            "agent.child_env_defaults: ignoring TOKIO_WORKER_THREADS",
            "agent.env: ignoring '1BAD'",
        ],
        id="agent-env",
    ),
    pytest.param(
        {"stt": {"custom_model_sha256": "zz"}},
        ["Ignoring stt.custom_model_sha256"],
        id="stt-custom-sha256",
    ),
    pytest.param(
        {
            "dashboard": {
                "github_hosts": ["ghe.example:8443", "one.example"],
                "gitlab_hosts": ["one.example", "two.example", "three.example"],
                "bitbucket_server_hosts": ["two.example"],
                "gerrit_hosts": ["three.example"],
            }
        },
        [
            "dashboard.github_hosts entry 'ghe.example:8443'",
            "dashboard.github_hosts entry 'one.example'",
            "dashboard.bitbucket_server_hosts entry 'two.example'",
            "dashboard.gerrit_hosts entry 'three.example'",
        ],
        id="provider-hosts",
    ),
    pytest.param(
        {"dashboard": {"jira_auth": [{"host": "jira.example", "custom_fields": ["Points"]}]}},
        ["dashboard.jira_auth custom_fields entry 'Points'"],
        id="jira-custom-fields",
    ),
    pytest.param(
        {"monitoring": {"max_runtime_secs": 0}},
        ["monitoring.max_runtime_secs=0"],
        id="monitoring",
    ),
    pytest.param(
        {
            "tunnel": {
                "relay_viewer_cps_url": "http://example.com",
                "relay_viewer_credential": "plain-text",
                "relay_viewer_oidc_scope_prefix": "BAD-1",
            }
        },
        [
            "tunnel.relay_viewer_cps_url ignored",
            "tunnel.relay_viewer_credential ignored",
            "tunnel.relay_viewer_oidc_scope_prefix ignored",
        ],
        id="relay-viewer",
    ),
    pytest.param(
        {"slack": {"tracking_channels": ["C123", 5], "allowed_users": [{"user_id": "U1"}]}},
        [
            "Config: slack.tracking_channels has 1 bare",
            "Config: slack.tracking_channels has 1 invalid",
            "Config: slack.allowed_users has 1",
        ],
        id="slack",
    ),
    pytest.param(
        {"telegram": {"forum_activation": "bogus"}},
        ["telegram.forum_activation='bogus'"],
        id="telegram",
    ),
    pytest.param(
        {"dashboard": {"shared_crew": {"tailnet_direct": "yes"}}},
        ["config: 'dashboard.shared_crew.tailnet_direct'"],
        id="shared-crew",
    ),
    pytest.param(
        {"publish": {"allowed_destinations": "x"}, "hooks": "x"},
        ["config: 'publish.allowed_destinations' is not a list", "config: 'hooks' section"],
        id="degraded-sections",
    ),
    pytest.param(
        {"publish": {"allowed_destinations": ["", "ok"]}, "workspaces": []},
        ["config: 'publish.allowed_destinations' carries", "Config 'workspaces' is not"],
        id="publish-entries-workspaces",
    ),
    pytest.param(
        {"memory_stores": {"bad name/x": {"path": "m"}}, "default_memory_store": "bad/one"},
        ["memory_stores: store name 'bad name/x'", "default_memory_store 'bad/one'"],
        id="memory-store-names",
    ),
    pytest.param(
        {"agent": {"yolo": "x"}, "stt": {"custom_model_path": "   "}},
        ["agent.yolo must be a real boolean", "Ignoring stt.custom_model_path"],
        id="skip-permissions-stt-path",
    ),
    pytest.param(
        {"agent": {"acp_backend": "typo"}},
        ["Ignoring agent.acp_backend 'typo'"],
        id="acp-backend",
    ),
    pytest.param(
        {"agent": {"spec_pins": {"x": "a/b.json"}}},
        ["agent.spec_pins: ignoring the entry 'x'"],
        id="spec-pins",
    ),
    pytest.param(
        {"agent": {"member_branch_prefix": "bad..prefix"}},
        ["agent.member_branch_prefix 'bad..prefix'"],
        id="member-branch-prefix",
    ),
    pytest.param(
        {"aws": {"project_profiles": {"rel/dir": "p"}}},
        ["aws.project_profiles: ignoring an entry"],
        id="aws-project-profiles",
    ),
    pytest.param(
        {
            "session_environments": {
                "coder_url": "ftp://x",
                "default_profile": "-",
                "profiles": [{}],
            }
        },
        [
            "session_environments: coder_url must be an http or https URL",
            "session_environments: default_profile must be a profile id",
            "session_environments: profiles[0] is missing",
        ],
        id="session-environments",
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


@pytest.mark.parametrize(("document", "prefixes"), READER_CHECKS)
def test_a_config_reader_warns_once_per_read(tmp_path, monkeypatch, caplog, document, prefixes):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: cfg_file)

    def counts() -> dict[str, int]:
        # Every logger and level: ``monitoring.max_runtime_secs`` keeps ``monitoring.limits``'
        # own logger, and the empty tailnet allowlist is an ERROR.
        messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        return {prefix: sum(m.startswith(prefix) for m in messages) for prefix in prefixes}

    _settle(cfg_file, document)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        for _ in range(LOADS):
            KiroCrewConfig.load()
        cached = counts()
        # The settled file with one unrelated key changed, so the next load reads it again.
        changed = json.loads(cfg_file.read_text(encoding="utf-8"))
        changed.setdefault("cron", {})["sign_in_notice"] = False
        cfg_file.write_text(json.dumps(changed), encoding="utf-8")
        for _ in range(LOADS):
            KiroCrewConfig.load()
    assert (cached, counts()) == ({p: 0 for p in prefixes}, {p: 1 for p in prefixes}), (
        f"{LOADS} loads of an unchanged file logged {cached}, and {LOADS} after one edit "
        f"brought the totals to {counts()}; owed none, then one each"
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
