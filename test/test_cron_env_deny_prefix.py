"""A cron child never inherits a name the agent deny list covers by prefix.

``_clean_cron_env`` is the base env of every script and command cron child and of
every MCP server ``ctx.call_tool`` starts. ``sandbox._AGENT_DENIED_ENV_KEYS`` names
most credentials exactly and the per-host Jira tokens (``JIRA_TOKEN_<HEX>``) by the
trailing-underscore entry ``JIRA_TOKEN_``; both kinds stay out of a cron child's
environment, as the spawn scrubs keep them out of an agent's.
"""

from __future__ import annotations

import os
import sys

import pytest

from kiro_crew import cron_script
from kiro_crew.sandbox import _AGENT_DENIED_ENV_KEYS

_PREFIX_ENTRIES = [k for k in _AGENT_DENIED_ENV_KEYS if k.endswith("_")]


def test_a_per_host_jira_token_is_dropped_beside_the_exact_names(monkeypatch) -> None:
    monkeypatch.setenv("JIRA_TOKEN_6A69", "per-host")
    monkeypatch.setenv("JIRA_API_TOKEN", "global")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "bot")
    monkeypatch.setenv("KIROCREW_PROBE_KEEP", "ordinary")

    env = cron_script._clean_cron_env()

    assert "JIRA_TOKEN_6A69" not in env
    assert "JIRA_API_TOKEN" not in env
    assert "SLACK_BOT_TOKEN" not in env
    assert env.get("KIROCREW_PROBE_KEEP") == "ordinary"


@pytest.mark.parametrize("prefix", _PREFIX_ENTRIES)
def test_every_prefix_entry_of_the_list_drops_a_suffixed_name(monkeypatch, prefix: str) -> None:
    monkeypatch.setenv(f"{prefix}0A1B", "value")

    assert f"{prefix}0A1B" not in cron_script._clean_cron_env()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows itself folds the name")
def test_a_lower_case_spelling_is_dropped_only_where_names_fold(monkeypatch) -> None:
    # No PATH or temp key, so the call reads nothing but the names.
    for key in ("PATH", "TMPDIR", "TMP", "TEMP"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("jira_token_6a69", "per-host")

    monkeypatch.setattr(os, "name", "nt")
    assert "jira_token_6a69" not in cron_script._clean_cron_env()
    # On POSIX the lower-case spelling is a different variable, as in ``scrub_env``.
    monkeypatch.setattr(os, "name", "posix")
    assert cron_script._clean_cron_env().get("jira_token_6a69") == "per-host"


def test_a_jobs_own_env_block_still_reaches_the_child(monkeypatch) -> None:
    monkeypatch.setenv("JIRA_TOKEN_6A69", "inherited")
    env = cron_script._clean_cron_env()

    cron_script._overlay_job_env(env, {"REPORT_CHANNEL": "ops"}, granted=False, job_id="j1")

    assert env["REPORT_CHANNEL"] == "ops"
    assert "JIRA_TOKEN_6A69" not in env
