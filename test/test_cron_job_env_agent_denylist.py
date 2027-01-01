"""A cron job's own ``env`` map never delivers a name ``agent.env`` refuses.

``job.env`` is applied as the agent child's ``extra_env`` after ``agent.env`` was
filtered, so ``PATH``, ``NODE_OPTIONS`` or ``SystemRoot`` set there would steer
the child the same way the refused ``agent.env`` entries would.
"""

from __future__ import annotations

from types import SimpleNamespace

from kiro_crew.dashboard.cron_deny_allow import _launched_with_env
from kiro_crew.slack import gateway as _gateway  # noqa: F401  composes cron_fire's globals
from kiro_crew.slack.gateway_runtime.cron_dispatch import cron_job_env_without_reserved
from kiro_crew.slack.gateway_runtime.cron_fire import _cron_extra_env


def test_code_channel_names_are_dropped_in_any_case() -> None:
    env = {
        "PATH": "/x",
        "path": "/y",
        "Path": "/z",
        "NODE_OPTIONS": "--require /tmp/x.js",
        "SystemRoot": "C:\\x",
        "ComSpec": "x.exe",
        "DIGEST_LANG": "en",
    }
    assert cron_job_env_without_reserved(env) == {"DIGEST_LANG": "en"}


def test_harness_home_overrides_are_dropped() -> None:
    env = {"CODEX_HOME": "/tmp/c", "pi_coding_agent_dir": "/tmp/p", "DIGEST_LANG": "en"}
    assert cron_job_env_without_reserved(env) == {"DIGEST_LANG": "en"}


def test_data_names_and_data_only_exceptions_still_pass() -> None:
    env = {"DIGEST_LANG": "en", "GIT_TERMINAL_PROMPT": "0", "GIT_SSL_CAINFO": "/ca.pem"}
    assert cron_job_env_without_reserved(env) == env


def test_reserved_names_are_still_dropped() -> None:
    assert cron_job_env_without_reserved({"kirocrew_approval_mode": "auto", "A": "1"}) == {"A": "1"}
    assert cron_job_env_without_reserved(None) == {}


def test_auto_job_still_carries_its_approval_mode() -> None:
    job = SimpleNamespace(env={"PATH": "/x", "DIGEST_LANG": "en"}, approval_mode="auto")
    assert _cron_extra_env(job) == {"DIGEST_LANG": "en", "KIROCREW_APPROVAL_MODE": "auto"}


def test_launch_check_compares_the_env_the_session_got() -> None:
    # The session never gets ``PATH``, so a job naming it still matches its runtime.
    job = SimpleNamespace(env={"PATH": "/x", "DIGEST_LANG": "en"})
    runtime = SimpleNamespace(_extra_env={"DIGEST_LANG": "en"})
    assert _launched_with_env(runtime, job) is True
