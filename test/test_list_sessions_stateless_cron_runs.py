"""The ``list_sessions`` tool lists conversations, not each fire of a stateless cron job.

A cron job with ``persistent_session=False`` writes one transcript per fire, keyed
``cron_<job>_<run>``, and each job keeps its newest 20. The tool takes the newest
``limit`` transcripts (default 20), so once such a job has fired after the last
conversation its default answer is a page of runs. The tests seed made-up
transcripts in a throwaway data home and read the tool's text.
"""

from __future__ import annotations

import os
import time

import pytest

from kiro_crew import mcp_core
from kiro_crew.history import ConversationLog

JOB_A = "cron_0939f281_{:08x}"
JOB_B = "cron_0bbb2222_{:08x}"
FIRES = 20
NEWER = 60
OLDER = 7200


@pytest.fixture(autouse=True)
def established_session(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")


@pytest.fixture
def log(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    sessions = tmp_path / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    return ConversationLog(base_dir=sessions)


def _write(log: ConversationLog, key: str, text: str, age_secs: int, tag: str = "") -> None:
    log.append(key, "user", text)
    log.append(key, "assistant", "noted")
    if tag:
        log.update_metadata(key, {"cron_run": tag})
    stamp = time.time() - age_secs
    os.utime(log._dir / f"{key}.jsonl", (stamp, stamp))


def _conversations(log: ConversationLog) -> None:
    _write(log, "dashboard_chat-1", "plan the garden beds for spring", OLDER)
    _write(log, "dashboard_chat-2", "draft the picnic checklist", OLDER + 10)


def _fires(log: ConversationLog, pattern: str, tag: str = "") -> list[str]:
    keys = [pattern.format(n) for n in range(1, FIRES + 1)]
    for number, key in enumerate(keys, start=1):
        _write(log, key, f"poll the queue, fire {number}", NEWER * number, tag)
    return keys


def _listed(text: str) -> list[str]:
    """The keys the tool printed, in order: each row's title line ends in its backticked key."""
    return [line.split("`")[1] for line in text.splitlines() if line.startswith("**")]


def _call(args: dict | None = None) -> str:
    return mcp_core._call_tool_inner("list_sessions", args or {})


class TestRunsAreNotListed:
    def test_default_call_lists_both_conversations_and_no_run(self, log):
        _conversations(log)
        _fires(log, JOB_A, "ephemeral")
        assert _listed(_call()) == ["dashboard_chat-1", "dashboard_chat-2"]

    def test_two_busy_jobs_leave_both_conversations_listed(self, log):
        _conversations(log)
        _fires(log, JOB_A, "ephemeral")
        _fires(log, JOB_B, "ephemeral")
        assert _listed(_call()) == ["dashboard_chat-1", "dashboard_chat-2"]

    def test_all_workspaces_lists_both_conversations_and_no_run(self, log):
        _conversations(log)
        _fires(log, JOB_A, "ephemeral")
        _fires(log, JOB_B, "ephemeral")
        text = _call({"all_workspaces": True})
        assert _listed(text) == ["dashboard_chat-1", "dashboard_chat-2"]
        assert "(2, newest first)" in text

    def test_a_run_with_no_cron_run_tag_is_left_out_too(self, log):
        _conversations(log)
        _fires(log, JOB_A)
        assert _listed(_call()) == ["dashboard_chat-1", "dashboard_chat-2"]


class TestControlsThatMainAlsoPasses:
    """Rows the filter keeps. Each passes with and without the filter."""

    def test_a_run_in_its_own_chat_tab_is_listed(self, log):
        _conversations(log)
        _write(log, JOB_A.format(1), "a run in its own chat tab", NEWER, "tab")
        assert _listed(_call({"limit": 100})) == [
            JOB_A.format(1),
            "dashboard_chat-1",
            "dashboard_chat-2",
        ]

    def test_a_persistent_jobs_chat_is_listed_beside_its_neighbours_runs(self, log):
        _conversations(log)
        _fires(log, JOB_A, "ephemeral")
        _write(log, "cron_0aaa1111", "the persistent job's one chat", NEWER // 2)
        assert "cron_0aaa1111" in _listed(_call({"limit": 100}))

    def test_an_agent_sequence_step_is_listed_beside_runs(self, log):
        _conversations(log)
        _fires(log, JOB_A, "ephemeral")
        _write(log, "cron_0ccc3333_planner", "an agent-sequence step", NEWER // 2)
        assert "cron_0ccc3333_planner" in _listed(_call({"limit": 100}))

    def test_without_a_run_on_disk_three_conversations_are_named_newest_first(self, log):
        _write(log, "dashboard_chat-1", "plan the garden beds", 300)
        _write(log, "dashboard_chat-2", "draft the picnic checklist", 200)
        _write(log, "dashboard_chat-3", "book the train tickets", 100)
        assert _listed(_call()) == ["dashboard_chat-3", "dashboard_chat-2", "dashboard_chat-1"]

    def test_limit_one_returns_one_row(self, log):
        _write(log, "dashboard_chat-1", "plan the garden beds", 300)
        _write(log, "dashboard_chat-2", "draft the picnic checklist", 200)
        _write(log, "dashboard_chat-3", "book the train tickets", 100)
        assert _listed(_call({"limit": 1})) == ["dashboard_chat-3"]
