"""A scheduled job's MCP check names what its agent lacks, and only what the job needs.

Covers ``cron_service/mcp_check.py`` (the check and the per-job record of the
servers its runs called), the ``cron_update`` warning, the Schedule list's
``mcp_missing``, and the one bell note ``notifications/cron_mcp_check_note.py`` keeps.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from cron_reaper_helpers import _kill_seam
from redaction_structured_cases import github_fine_grained, secret_cases
from test_cron_tab_run_ending import _Harness

from kiro_crew.acp.types import EVENT_TOOL_CALL, AcpEvent
from kiro_crew.cron import CronService
from kiro_crew.cron_service import mcp_check
from kiro_crew.cron_service.execution import apply_run_record
from kiro_crew.cron_service.mcp_check import (
    NOT_SET_UP,
    NOT_SIGNED_IN,
    PROGRAM_NOT_FOUND,
    SWITCHED_OFF,
    McpCheck,
    MissingServer,
    missing_mcp_servers,
    note_run_servers,
    save_warning,
)
from kiro_crew.cron_service.model import (
    USED_RUN_WINDOW,
    CronJob,
    CronSchedule,
    used_servers_field,
)
from kiro_crew.cron_service.store import _CRONS_FILE, _job_from_record, job_record
from kiro_crew.dashboard.handlers.cron import api_crons
from kiro_crew.dashboard.handlers.mcp_config_files import _MAX_MCP_NAME_LEN
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts.notification_log import _redact_note_value
from kiro_crew.mcp_cron import _call_tool_locally
from kiro_crew.notifications import cron_mcp_check_note as note_mod
from kiro_crew.notifications.bridge_slack import render_slack_parts
from kiro_crew.notifications.bus import (
    _MAX_BODY_LEN,
    NotificationBus,
    NotificationPayload,
    NotificationValidationError,
)
from kiro_crew.validation import MAX_SHORT_STRING

# The kill path refuses every real signal (``cron_reaper_helpers._kill_seam``).
_kill_seam = _kill_seam


def _job(**fields) -> CronJob:
    return CronJob(
        id=fields.pop("id", "job1"),
        name=fields.pop("name", "digest"),
        message="m",
        schedule=CronSchedule(kind="cron", cron_expr="0 9 * * *"),
        **fields,
    )


@pytest.fixture
def sources(monkeypatch):
    """Every source the check reads, as plain data a test fills."""
    data: dict = {
        "configured": {},
        "dropped": {},
        "muted": set(),
        "signed_out": set(),
        "unstartable": set(),
        "default_agent": "",
    }

    monkeypatch.setattr(mcp_check, "_load_configured", lambda: dict(data["configured"]))
    monkeypatch.setattr(mcp_check, "_load_dropped", lambda: dict(data["dropped"]))
    monkeypatch.setattr(mcp_check, "_load_muted", lambda: frozenset(data["muted"]))
    monkeypatch.setattr(
        "kiro_crew.config.live.snapshot",
        lambda: SimpleNamespace(agent=SimpleNamespace(default_agent=data["default_agent"])),
    )
    monkeypatch.setattr(mcp_check, "_connection_signed_out", lambda url: url in data["signed_out"])
    monkeypatch.setattr(
        mcp_check, "_unstartable", lambda entry: entry.get("command") in data["unstartable"]
    )
    return data


class TestWhatAJobLacks:
    def test_a_removed_server_its_runs_called_is_named(self, sources) -> None:
        assert McpCheck().missing(_job(mcp_servers_used={"github": 3})) == [
            MissingServer("github", NOT_SET_UP)
        ]

    def test_a_server_the_job_never_called_raises_nothing(self, sources) -> None:
        sources["configured"] = {"github": {"command": "gh-mcp"}}
        sources["dropped"] = {"jira": "jira-mcp"}
        sources["muted"] = {"slack"}
        assert McpCheck().missing(_job(mcp_servers_used={"github": 0})) == []

    def test_a_program_the_rebuild_could_not_find_is_named_without_its_command(
        self, sources
    ) -> None:
        sources["configured"] = {"github": {"command": "/opt/bin/github-mcp-server"}}
        sources["dropped"] = {"github": "/opt/bin/github-mcp-server"}
        assert McpCheck().missing(_job(mcp_servers_used={"github": 0})) == [
            MissingServer("github", PROGRAM_NOT_FOUND)
        ]

    def test_a_program_missing_since_the_last_rebuild_is_named(self, sources) -> None:
        sources["configured"] = {"github": {"command": "gh-mcp"}}
        sources["unstartable"] = {"gh-mcp"}
        assert McpCheck().missing(_job(mcp_servers_used={"github": 0})) == [
            MissingServer("github", PROGRAM_NOT_FOUND)
        ]

    def test_a_switched_off_server_is_named(self, sources) -> None:
        sources["configured"] = {"github": {"command": "gh-mcp"}}
        sources["muted"] = {"github"}
        assert McpCheck().missing(_job(mcp_servers_used={"github": 0})) == [
            MissingServer("github", SWITCHED_OFF)
        ]

    def test_a_lost_connections_sign_in_is_named_and_clears_once_back(self, sources) -> None:
        url = "https://mcp.example.com/mcp"
        sources["configured"] = {"notion": {"url": url}}
        sources["signed_out"] = {url}
        job = _job(mcp_servers_used={"notion": 0})
        assert McpCheck().missing(job) == [MissingServer("notion", NOT_SIGNED_IN)]
        sources["signed_out"] = set()
        assert McpCheck().missing(job) == []

    def test_configured_server_with_own_headers_needs_no_connections_sign_in(self, sources) -> None:
        url = "https://mcp.example.com/mcp"
        sources["configured"] = {"github": {"url": url, "has_headers": True}}
        sources["signed_out"] = {url}
        assert McpCheck().missing(_job(mcp_servers_used={"github": 0})) == []

    def test_configured_servers_keep_only_whether_headers_exist(self, monkeypatch) -> None:
        server = SimpleNamespace(
            name="github",
            command="",
            env={},
            url="https://mcp.example.com/mcp",
            headers={"X-Test": "private"},
        )
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: [server])
        assert mcp_check._load_configured() == {
            "github": {
                "command": "",
                "env": {},
                "url": "https://mcp.example.com/mcp",
                "has_headers": True,
            }
        }

    def test_a_custom_agent_jobs_unlisted_server_names_nothing(self, sources) -> None:
        job = _job(agent_id="reporter", mcp_servers_used={"jira": 0})
        assert McpCheck().missing(job) == []

    def test_only_agents_with_the_default_servers_are_on_the_floor(
        self, sources, monkeypatch
    ) -> None:
        reporter_view = "kirocrew-skill-view-" + "a" * 24
        floor_view = "kirocrew-skill-view-" + "b" * 24
        view_sources = {reporter_view: "reporter", floor_view: "kirocrew"}
        monkeypatch.setattr(
            "kiro_crew.agent_sdk.drivers.acp.skill_view_source_agent",
            lambda name: view_sources.get(name),
        )
        url = "https://mcp.example.com/mcp"
        sources["configured"] = {
            "slack-x": {"command": "slack-mcp"},
            "notion": {"url": url},
        }
        sources["dropped"] = {"jira": "jira-mcp"}
        sources["unstartable"] = {"slack-mcp"}
        sources["signed_out"] = {url}
        sources["muted"] = {"wiki"}
        sources["default_agent"] = "kirocrew-report"
        used = {name: 0 for name in ("github", "jira", "slack-x", "notion", "wiki")}
        only_switched_off = [MissingServer("wiki", SWITCHED_OFF)]
        every_reason = [
            MissingServer("github", NOT_SET_UP),
            MissingServer("jira", PROGRAM_NOT_FOUND),
            MissingServer("notion", NOT_SIGNED_IN),
            MissingServer("slack-x", PROGRAM_NOT_FOUND),
            MissingServer("wiki", SWITCHED_OFF),
        ]
        jobs = {
            "only switched off": {
                "kirocrew-report": _job(agent_id="kirocrew-report", mcp_servers_used=used),
                "kirocrew-conductor": _job(agent_id="kirocrew-conductor", mcp_servers_used=used),
                "reporter skill view": _job(agent_id=reporter_view, mcp_servers_used=used),
                "kirocrew-report default": _job(agent_id="", mcp_servers_used=used),
            },
            "every reason": {
                "kirocrew": _job(agent_id="kirocrew", mcp_servers_used=used),
                "kirocrew-worker": _job(agent_id="kirocrew-worker", mcp_servers_used=used),
                "kirocrew skill view": _job(agent_id=floor_view, mcp_servers_used=used),
            },
        }

        actual = {
            group: {name: McpCheck().missing(job) for name, job in group_jobs.items()}
            for group, group_jobs in jobs.items()
        }

        assert actual == {
            "only switched off": dict.fromkeys(jobs["only switched off"], only_switched_off),
            "every reason": dict.fromkeys(jobs["every reason"], every_reason),
        }

    def test_a_job_off_the_floor_is_judged_only_by_the_scope_switches(self, sources) -> None:
        url = "https://mcp.example.com/mcp"
        sources["configured"] = {
            "slack-x": {"command": "slack-mcp"},
            "notion": {"url": url},
        }
        sources["dropped"] = {"jira": "jira-mcp"}
        sources["unstartable"] = {"slack-mcp"}
        sources["signed_out"] = {url}
        sources["muted"] = {"wiki"}
        job = _job(
            agent_id="reporter",
            mcp_servers_used={"jira": 0, "slack-x": 0, "notion": 0, "wiki": 0},
        )
        assert McpCheck().missing(job) == [MissingServer("wiki", SWITCHED_OFF)]

    def test_a_floor_jobs_unlisted_server_is_not_set_up(self, sources) -> None:
        job = _job(agent_id="", mcp_servers_used={"jira": 0})
        assert McpCheck().missing(job) == [MissingServer("jira", NOT_SET_UP)]

    def test_an_unreadable_listing_names_nothing(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", _unreadable)
        monkeypatch.setattr("kiro_crew.mcp_cleanup.mcp_scope_muted_aliases", lambda: {"slack"})
        monkeypatch.setattr(
            "kiro_crew.mcp_dropped_servers.load_dropped",
            lambda: {"jira": {"command": "jira-mcp"}},
        )
        job = _job(mcp_servers_used={"github": 0, "jira": 0, "slack": 0})
        assert McpCheck().missing(job) == [
            MissingServer("jira", PROGRAM_NOT_FOUND),
            MissingServer("slack", SWITCHED_OFF),
        ]

    def test_a_default_agent_setting_naming_another_agent_takes_the_job_off_the_floor(
        self, sources, monkeypatch
    ) -> None:
        job = _job(agent_id="", mcp_servers_used={"jira": 0})
        sources["default_agent"] = "kirocrew"
        assert McpCheck().missing(job) == [MissingServer("jira", NOT_SET_UP)]
        sources["default_agent"] = None  # dispatch reads a non-string setting as the floor
        assert McpCheck().missing(job) == [MissingServer("jira", NOT_SET_UP)]
        sources["default_agent"] = "reporter"
        assert McpCheck().missing(job) == []
        # A setting that cannot be read may name another agent, so it names nothing.
        monkeypatch.setattr("kiro_crew.config.live.snapshot", _unreadable)
        check = McpCheck()
        assert check.missing(job) == []
        assert check.unread is True

    def test_an_explicit_floor_agent_ignores_the_default_agent_setting(self, sources) -> None:
        sources["default_agent"] = "reporter"
        job = _job(agent_id="kirocrew", mcp_servers_used={"jira": 0})
        assert McpCheck().missing(job) == [MissingServer("jira", NOT_SET_UP)]

    def test_a_floor_sequence_ignores_the_default_agent_setting(self, sources) -> None:
        sources["default_agent"] = "reporter"
        job = _job(
            agent_sequence=["kirocrew", "kirocrew"],
            mcp_servers_used={"jira": 0},
        )
        assert McpCheck().missing(job) == [MissingServer("jira", NOT_SET_UP)]

    def test_a_captured_template_takes_the_job_off_the_floor(self, sources) -> None:
        job = _job(
            agent_id="",
            execution_context={"template_id": "custom"},
            mcp_servers_used={"jira": 0},
        )
        assert McpCheck().missing(job) == []

    def test_an_agentless_job_on_a_captured_kirocrew_worker_ignores_the_default_agent(
        self, sources
    ) -> None:
        sources["default_agent"] = "reporter"
        job = _job(
            agent_id="",
            execution_context={"template_id": "kirocrew-worker"},
            mcp_servers_used={"jira": 0},
        )
        assert McpCheck().missing(job) == [MissingServer("jira", NOT_SET_UP)]

    def test_a_project_job_is_off_the_floor(self, sources, tmp_path: Path) -> None:
        job = _job(agent_id="", project_path=str(tmp_path), mcp_servers_used={"jira": 0})
        assert McpCheck().missing(job) == []
        job = _job(agent_id="", project_path="  ", mcp_servers_used={"jira": 0})
        assert McpCheck().missing(job) == [MissingServer("jira", NOT_SET_UP)]

    def test_kiro_crews_own_servers_are_never_named(self, sources) -> None:
        assert McpCheck().missing(_job(mcp_servers_used={"kirocrew-core": 0})) == []

    @pytest.mark.parametrize(
        "fields", [{"script": "~/x.py:run"}, {"command": "echo hi"}, {"notify_only": True}]
    )
    def test_a_job_that_runs_no_agent_is_not_checked(self, sources, fields) -> None:
        assert McpCheck().missing(_job(mcp_servers_used={"github": 0}, **fields)) == []

    def test_a_new_job_on_the_default_agent_has_nothing_to_check(self, sources) -> None:
        assert McpCheck().missing(_job()) == []

    def test_a_floor_template_keeps_the_job_on_the_floor(self, sources) -> None:
        job = _job(
            agent_id="",
            execution_context={"template_id": "kirocrew"},
            mcp_servers_used={"jira": 0},
        )
        assert McpCheck().missing(job) == [MissingServer("jira", NOT_SET_UP)]

    def test_a_sequence_is_on_the_floor_only_when_every_step_is(self, sources) -> None:
        job = _job(agent_sequence=["kirocrew-worker", "kirocrew"], mcp_servers_used={"jira": 0})
        assert McpCheck().missing(job) == [MissingServer("jira", NOT_SET_UP)]
        job = _job(agent_sequence=["kirocrew-worker", "reporter"], mcp_servers_used={"jira": 0})
        assert McpCheck().missing(job) == []

    def test_a_bot_jobs_unlisted_server_names_nothing(self, sources) -> None:
        assert McpCheck().missing(_job(member_id="m1", mcp_servers_used={"chorus": 0})) == []
        job = _job(execution_context={"member_id": "m1"}, mcp_servers_used={"chorus": 0})
        assert McpCheck().missing(job) == []

    def test_a_paused_job_is_still_checked(self, sources) -> None:
        job = _job(enabled=False, user_paused=True, mcp_servers_used={"github": 0})
        assert McpCheck().missing(job) == [MissingServer("github", NOT_SET_UP)]

    def test_a_check_that_fails_names_nothing(self, sources, monkeypatch) -> None:
        def _boom(self, job):
            raise RuntimeError("unreadable")

        monkeypatch.setattr(McpCheck, "missing", _boom)
        check = McpCheck()
        assert missing_mcp_servers(_job(mcp_servers_used={"github": 0}), check) == []
        assert check.unread is True

    def test_each_reason_has_its_own_code(self) -> None:
        # The Schedule page words a reason in its own language from its code.
        reasons = (NOT_SET_UP, SWITCHED_OFF, NOT_SIGNED_IN, PROGRAM_NOT_FOUND)
        codes = {reason: MissingServer("github", reason).code for reason in reasons}
        assert codes == {
            NOT_SET_UP: "not_set_up",
            SWITCHED_OFF: "switched_off",
            NOT_SIGNED_IN: "not_signed_in",
            PROGRAM_NOT_FOUND: "program_not_found",
        }

    def test_an_unstartable_command_is_found_on_this_machine(self, monkeypatch, tmp_path) -> None:
        assert mcp_check._unstartable({"command": "/no/such/dir/prog-x1"}) is True
        assert mcp_check._unstartable({"command": sys.executable}) is False
        assert mcp_check._unstartable({"url": "https://x", "command": "nope"}) is False
        assert mcp_check._unstartable({"command": "bin/local-tool"}) is False
        if sys.platform == "win32":
            return  # a bare command there also needs a PATHEXT suffix
        # A bare command is looked up on the search path the session uses; the
        # test chooses that path, so the answer does not depend on this host.
        tool = tmp_path / "found-tool"
        tool.write_text("#!/bin/sh\n", encoding="utf-8")
        tool.chmod(0o755)
        monkeypatch.setattr(
            "kiro_crew.acp.mcp_startable.mcp_search_path", lambda own: own or str(tmp_path)
        )
        assert mcp_check._unstartable({"command": "found-tool"}) is False
        assert mcp_check._unstartable({"command": "absent-tool"}) is True
        empty = tmp_path / "empty"
        empty.mkdir()
        entry = {"command": "found-tool", "env": {"Path": str(empty)}}
        assert mcp_check._unstartable(entry) is True


def _unreadable(*args, **kwargs):
    raise OSError("unreadable")


# A store whose bytes are not valid UTF-8, so the load fails and lists no job.
_UNREADABLE_STORE = b'{"version": 2, "jobs": [{"id": "a", "name": "digest"}], "n": "\xff\xfe"}'


def _crons(jobs: Callable[[], list[Any]]) -> SimpleNamespace:
    """The cron service the start check reads: a readable store holding *jobs*."""

    async def list_jobs_async(include_disabled: bool = False) -> list[Any]:
        return jobs()

    return SimpleNamespace(list_jobs_async=list_jobs_async, raise_if_store_unreadable=lambda: None)


def _listed(name: str) -> SimpleNamespace:
    """One row of the MCP Servers page."""
    return SimpleNamespace(name=name, command=f"{name}-mcp", env={}, url="", headers={})


@pytest.fixture
def credential_server(monkeypatch) -> tuple[str, str]:
    """One listed server whose unstartable command holds a synthetic credential."""
    token = github_fine_grained()
    command = f"/opt/mcp/jira --token={token}"
    server = SimpleNamespace(name="jira", command=command, env={}, url="", headers={})
    monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: [server])
    monkeypatch.setattr("kiro_crew.mcp_cleanup.mcp_scope_muted_aliases", frozenset)
    monkeypatch.setattr("kiro_crew.mcp_dropped_servers.load_dropped", dict)
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.mcp_startable.command_unstartable",
        lambda candidate, env=None: "missing" if candidate == command else "",
    )
    return token, command


class TestTheSourcesTheCheckReads:
    def test_the_drop_record_gives_each_server_its_program(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "kiro_crew.mcp_dropped_servers.load_dropped",
            lambda: {"jira": {"command": "jira-mcp --stdio"}, "wiki": {}},
        )
        assert mcp_check._load_dropped() == {"jira": "jira-mcp --stdio", "wiki": ""}

    def test_a_connections_endpoint_is_signed_out_only_on_a_confirmed_absence(
        self, monkeypatch
    ) -> None:
        notion = {"slug": "notion", "mcp_url": "https://mcp.notion.com/mcp"}
        monkeypatch.setattr(
            "kiro_crew.connections.registry.get_visible_providers", lambda: [notion]
        )
        verdicts: dict = {"notion": False}
        monkeypatch.setattr(
            "kiro_crew.connections.status.grant_presence_map", lambda providers: dict(verdicts)
        )
        assert mcp_check._connection_signed_out("https://mcp.notion.com/mcp") is True
        verdicts["notion"] = None  # a grant store that cannot be read is not an absence
        assert mcp_check._connection_signed_out("https://mcp.notion.com/mcp") is None
        assert mcp_check._connection_signed_out("https://other.example/mcp") is False

    def test_an_unreadable_source_names_nothing(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.mcp_cleanup.mcp_scope_muted_aliases", _unreadable)
        assert mcp_check._load_muted() is None
        monkeypatch.setattr("kiro_crew.mcp_dropped_servers.load_dropped", _unreadable)
        assert mcp_check._load_dropped() is None
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", _unreadable)
        assert mcp_check._load_configured() is None

    def test_an_unreadable_lookup_names_nothing(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.connections.registry.get_visible_providers", _unreadable)
        assert mcp_check._connection_signed_out("https://mcp.notion.com/mcp") is None
        monkeypatch.setattr("kiro_crew.agent_sdk.mcp_startable.command_unstartable", _unreadable)
        assert mcp_check._unstartable({"command": "/no/such/prog-x1"}) is None

    @pytest.mark.parametrize(
        ("source", "configured", "agent_id"),
        [
            ("_load_muted", {"github": {"command": "gh-mcp"}}, "kirocrew"),
            ("_load_dropped", {"github": {"command": "gh-mcp"}}, "kirocrew"),
            ("_load_configured", {"github": {"command": "gh-mcp"}}, "kirocrew"),
            ("_default_agent_is_floor", {}, ""),
            ("_unstartable", {"github": {"command": "gh-mcp"}}, "kirocrew"),
            (
                "_connection_signed_out",
                {"github": {"url": "https://mcp.example.com/mcp"}},
                "kirocrew",
            ),
        ],
    )
    def test_a_failed_source_marks_the_pass_unread(
        self, sources, monkeypatch, source, configured, agent_id
    ) -> None:
        sources["configured"] = configured
        monkeypatch.setattr(mcp_check, source, lambda *args: None)
        check = McpCheck()

        assert check.missing(_job(agent_id=agent_id, mcp_servers_used={"github": 0})) == []
        assert check.unread is True


class TestTheRecordOfServersRunsCalled:
    def test_a_call_restarts_the_age_and_the_window_drops_the_rest(self) -> None:
        used = note_run_servers({}, ["github", "kirocrew-core"])
        assert used == {"github": 0}
        for _ in range(USED_RUN_WINDOW - 1):
            used = note_run_servers(used, ["jira"])
        assert used == {"jira": 0, "github": USED_RUN_WINDOW - 1}
        assert note_run_servers(used, []) == {"jira": 1}

    def test_the_record_keeps_every_server_called_in_the_window(self) -> None:
        called = [f"server{i}" for i in range(40)]
        assert note_run_servers({}, called) == {name: 0 for name in called}

    def test_a_stored_value_that_is_not_a_record_reads_as_nothing(self) -> None:
        stored = {"a": "1", "b": True, "c": -1, "": 0, "d": 3, "e": USED_RUN_WINDOW}
        assert used_servers_field(stored) == {"d": 3}
        assert used_servers_field(["github"]) == {}

    def test_the_record_is_stored_only_when_set_and_merged_from_the_run(self) -> None:
        job = _job(mcp_servers_used={"github": 1})
        record = job_record(job)
        assert record["mcp_servers_used"] == {"github": 1}
        assert _job_from_record(record).mcp_servers_used == {"github": 1}
        assert "mcp_servers_used" not in job_record(_job())
        stored = _job()
        apply_run_record(stored, job)
        assert stored.mcp_servers_used == {"github": 1}

    @pytest.mark.asyncio
    async def test_an_agent_run_records_what_it_called(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: [_listed("jira")])
        job = _job(mcp_servers_used={"github": 0})
        await mcp_check.after_agent_run(SimpleNamespace(), job, {"jira"})
        assert job.mcp_servers_used == {"jira": 0, "github": 1}

    @pytest.mark.asyncio
    async def test_a_run_records_only_the_servers_the_mcp_servers_page_lists(
        self, monkeypatch
    ) -> None:
        # A harness such as codex also starts servers from its own config, which
        # the page does not list; the check cannot judge those, so it keeps none.
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: [_listed("github")])
        job = _job()
        await mcp_check.after_agent_run(SimpleNamespace(), job, {"github", "codex-own"})
        assert job.mcp_servers_used == {"github": 0}

    @pytest.mark.asyncio
    async def test_an_unreadable_listing_records_nothing_new(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", _unreadable)
        job = _job(mcp_servers_used={"github": 0})
        await mcp_check.after_agent_run(SimpleNamespace(), job, {"jira"})
        assert job.mcp_servers_used == {"github": 1}

    @pytest.mark.asyncio
    async def test_a_server_removed_during_its_first_calling_run_is_recorded_and_named(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", list)
        monkeypatch.setattr("kiro_crew.mcp_cleanup.mcp_scope_muted_aliases", frozenset)
        monkeypatch.setattr("kiro_crew.mcp_dropped_servers.load_dropped", dict)
        job = _job(agent_id="kirocrew")

        await mcp_check.after_agent_run(
            SimpleNamespace(),
            job,
            {"github"},
            listed_at_start=frozenset({"github"}),
        )

        assert job.mcp_servers_used == {"github": 0}
        assert McpCheck().missing(job) == [MissingServer("github", NOT_SET_UP)]

    @pytest.mark.asyncio
    async def test_an_unreadable_end_listing_still_records_what_the_start_listing_names(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", _unreadable)
        job = _job(mcp_servers_used={"jira": 0})

        await mcp_check.after_agent_run(
            SimpleNamespace(), job, {"github", "jira"}, listed_at_start=frozenset({"github"})
        )

        assert job.mcp_servers_used == {"github": 0, "jira": 1}

    @pytest.mark.asyncio
    async def test_a_removed_server_a_reused_session_still_calls_stays_named(
        self, monkeypatch
    ) -> None:
        # A persistent session keeps a server removed from the MCP Servers page
        # until the next session, which will not get it; the call must not erase it.
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", list)
        monkeypatch.setattr("kiro_crew.mcp_cleanup.mcp_scope_muted_aliases", frozenset)
        monkeypatch.setattr("kiro_crew.mcp_dropped_servers.load_dropped", dict)
        job = _job(agent_id="kirocrew", mcp_servers_used={"github": 0})

        await mcp_check.after_agent_run(
            SimpleNamespace(), job, {"github"}, listed_at_start=frozenset()
        )

        assert job.mcp_servers_used == {"github": 1}
        assert McpCheck().missing(job) == [MissingServer("github", NOT_SET_UP)]


class _ToolCallHarness(_Harness):
    """The ``_Harness`` run, whose turn makes MCP tool calls before its result.

    The registry's job is swapped for a fresh copy mid-run, as a store reload
    does, so only the run's result merge can store the record.
    """

    async def _stream(self, _client: Any, _msg: str, **kw: Any) -> str:
        svc = self.gw.cron_svc
        svc._jobs = [dataclasses.replace(job) for job in svc._jobs]
        for server in ("github", "codex-own", ""):
            await kw["on_event"](
                AcpEvent(
                    kind=EVENT_TOOL_CALL,
                    tool_call_id=f"call-{server or 'shell'}",
                    title="search",
                    tool_name="search",
                    mcp_server_name=server,
                )
            )
        return await super()._stream(_client, _msg, **kw)


class _SequenceToolCallHarness(_Harness):
    """The ``_Harness`` run of a two-step sequence: step 1 calls github, step 2 codex-own.

    The registry's job is swapped for a fresh copy mid-run, as a store reload
    does, so only the run's result merge can store the record.
    """

    async def _stream(self, _client: Any, _msg: str, **kw: Any) -> str:
        self.turns += 1
        svc = self.gw.cron_svc
        svc._jobs = [dataclasses.replace(job) for job in svc._jobs]
        server = "github" if self.turns == 1 else "codex-own"
        await kw["on_event"](
            AcpEvent(
                kind=EVENT_TOOL_CALL,
                tool_call_id=f"call-{self.turns}",
                title="search",
                tool_name="search",
                mcp_server_name=server,
            )
        )
        kw["on_complete"](SimpleNamespace(stop_reason="end_turn"))
        return f"Step {self.turns} checked the backups."


@pytest.mark.asyncio
class TestARunRecordsTheServersItCalled:
    async def test_a_tool_call_event_stores_its_listed_server_on_the_job(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _kill_seam: None
    ) -> None:
        # Through the gateway's real cron callback, the real stream wrapper
        # (``_cron_stream_with_posttoken_resume``) and the run's result merge:
        # only a server the MCP Servers page lists is recorded.
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: [_listed("github")])
        harness = _ToolCallHarness(tmp_path, monkeypatch)
        svc = await harness.service()

        await harness.run(svc, harness.job())

        [stored] = CronService(base_dir=tmp_path / "cron").list_jobs(include_disabled=True)
        assert stored.mcp_servers_used == {"github": 0}

    async def test_a_run_passes_the_listing_snapshot_taken_before_its_tool_calls(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _kill_seam: None
    ) -> None:
        # Through the gateway's real cron callback, stream wrapper and result merge.
        # github is listed when the run starts and removed while the stream runs, so
        # it is recorded. With no snapshot, or one taken after the tool calls, it
        # would not be.
        listed = [_listed("github")]
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: list(listed))

        class _RemovingServerHarness(_ToolCallHarness):
            async def _stream(self, _client: Any, _msg: str, **kw: Any) -> str:
                listed.clear()
                return await super()._stream(_client, _msg, **kw)

        harness = _RemovingServerHarness(tmp_path, monkeypatch)
        svc = await harness.service()

        await harness.run(svc, harness.job())

        [stored] = CronService(base_dir=tmp_path / "cron").list_jobs(include_disabled=True)
        assert stored.mcp_servers_used == {"github": 0}

    async def test_a_sequence_run_passes_the_listing_snapshot_taken_before_its_first_step(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _kill_seam: None
    ) -> None:
        # The same through the real sequence run: github is removed during step 1.
        listed = [_listed("github")]
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: list(listed))

        class _RemovingServerSequenceHarness(_SequenceToolCallHarness):
            async def _stream(self, _client: Any, _msg: str, **kw: Any) -> str:
                listed.clear()
                return await super()._stream(_client, _msg, **kw)

        harness = _RemovingServerSequenceHarness(tmp_path, monkeypatch)
        svc = await harness.service()

        await harness.run(
            svc,
            harness.job(agent_sequence=["kirocrew", "kirocrew"]),
        )

        assert harness.turns == 2
        [stored] = CronService(base_dir=tmp_path / "cron").list_jobs(include_disabled=True)
        assert stored.mcp_servers_used == {"github": 0}

    async def test_each_sequence_step_stores_its_listed_server_on_the_job(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _kill_seam: None
    ) -> None:
        # Through the gateway's real sequence run (``_cron_run_sequence``) and the
        # run's result merge: each step calls one server, and only the one the
        # MCP Servers page lists is recorded.
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: [_listed("github")])
        harness = _SequenceToolCallHarness(tmp_path, monkeypatch)
        svc = await harness.service()

        await harness.run(svc, harness.job(agent_sequence=["kirocrew", "kirocrew"]))

        assert harness.turns == 2
        [stored] = CronService(base_dir=tmp_path / "cron").list_jobs(include_disabled=True)
        assert stored.mcp_servers_used == {"github": 0}


class TestTheSaveAnswer:
    @pytest.fixture(autouse=True)
    def _cron_caller_is_named(self, named_cron_caller):
        """``cron_add`` refuses a caller it cannot name; see ``named_cron_caller``."""

    def test_the_warning_names_each_server(self, sources) -> None:
        warning = save_warning(_job(mcp_servers_used={"github": 0}))
        assert "github (not set up)" in warning and "MCP Servers" in warning
        assert save_warning(_job()) == ""

    def test_cron_update_names_no_part_of_a_token_in_the_command(
        self, monkeypatch, tmp_path: Path, credential_server: tuple[str, str]
    ) -> None:
        token, _command = credential_server
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
        name = f"mcp-{uuid.uuid4().hex[:8]}"
        added = _call_tool_locally("cron_add", {"name": name, "message": "go", "every": 600})
        assert "Added job" in added
        svc = CronService(base_dir=tmp_path)
        job = next(j for j in svc.list_jobs() if j.name == name)
        job.agent_id = "kirocrew"
        job.mcp_servers_used = {"jira": 0}
        svc._save()

        updated = _call_tool_locally("cron_update", {"job_id": job.id, "message": "again"})

        assert "Updated job" in updated and "jira" in updated
        assert all(token[i : i + 8] not in updated for i in range(len(token) - 7))

    def test_cron_update_names_no_part_of_a_token_in_a_server_name(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        token = github_fine_grained()
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", list)
        name = f"mcp-{uuid.uuid4().hex[:8]}"
        added = _call_tool_locally("cron_add", {"name": name, "message": "go", "every": 600})
        assert "Added job" in added
        svc = CronService(base_dir=tmp_path)
        job = next(j for j in svc.list_jobs() if j.name == name)
        job.agent_id = "kirocrew"
        job.mcp_servers_used = {token: 0}
        svc._save()

        updated = _call_tool_locally("cron_update", {"job_id": job.id, "message": "again"})

        assert "Updated job" in updated and "Warning" in updated and "not set up" in updated
        assert all(token[i : i + 8] not in updated for i in range(len(token) - 7))

    def test_cron_update_answers_with_what_is_missing_and_cron_add_does_not(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        # A new job has no runs, so only cron_update can find something missing.
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
        monkeypatch.setattr(
            "kiro_crew.cron_service.mcp_check.McpCheck.missing",
            lambda self, job: [MissingServer("github", NOT_SET_UP)],
        )
        name = f"mcp-{uuid.uuid4().hex[:8]}"
        added = _call_tool_locally("cron_add", {"name": name, "message": "go", "every": 600})
        assert "Added job" in added and "Warning" not in added
        job = next(j for j in CronService(base_dir=tmp_path).list_jobs() if j.name == name)
        updated = _call_tool_locally("cron_update", {"job_id": job.id, "message": "again"})
        assert "Updated job" in updated and "github (not set up)" in updated
        # The check never pauses or edits the job.
        stored = next(j for j in CronService(base_dir=tmp_path).list_jobs() if j.id == job.id)
        assert stored.enabled and stored.message == "again"


@pytest.mark.asyncio
class TestTheScheduleList:
    async def test_get_api_crons_names_what_a_job_lacks_and_null_otherwise(self, sources) -> None:
        sources["muted"] = {"wiki"}
        # A server name the person typed can hold a credential; the row names it redacted.
        token = github_fine_grained()
        jobs = [
            _job(id="a", mcp_servers_used={"github": 0, "wiki": 0, token: 0}),
            _job(id="b", name="watch"),
        ]
        state = MagicMock()
        state.has_slot.return_value = False
        state.crons.list_jobs_async = AsyncMock(return_value=jobs)
        state.crons.is_running.return_value = False
        state.crons.running_since.return_value = None
        request = MagicMock()
        request.app = {"state": state}

        resp = await api_crons(request)

        rows = {row["id"]: row for row in json.loads(resp.body)["jobs"]}
        redacted = _redact_note_value(token)
        assert redacted != token
        assert rows["a"]["mcp_missing"] == [
            {"server": "github", "reason": NOT_SET_UP, "code": "not_set_up"},
            {"server": redacted, "reason": NOT_SET_UP, "code": "not_set_up"},
            {"server": "wiki", "reason": SWITCHED_OFF, "code": "switched_off"},
        ]
        assert rows["b"]["mcp_missing"] is None
        body = resp.body.decode("utf-8")
        assert all(token[i : i + 8] not in body for i in range(len(token) - 7))


class _State:
    """What the note publisher reads off the dashboard state."""

    def __init__(self) -> None:
        self._notification_log: list[dict] = []
        self.notification_bus = NotificationBus(sink=self._deliver)
        self.last_notification_persist: asyncio.Future[bool] | None = None
        self.persist = True

    def _deliver(self, note: dict) -> None:
        # A keyed note replaces the held note with its source and key, as the
        # notification coordinator does, but only after its write succeeds.
        if self.persist:
            self._notification_log[:] = [
                n
                for n in self._notification_log
                if not (n["source"] == note["source"] and n.get("key") and n["key"] == note["key"])
            ]
            self._notification_log.append(note)
        done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        done.set_result(self.persist)
        self.last_notification_persist = done

    async def dismiss_notification(self, *, source: str, key: str) -> tuple[bool, bool]:
        held = [n for n in self._notification_log if n["source"] == source and n["key"] == key]
        if self.persist:
            self._notification_log[:] = [n for n in self._notification_log if n not in held]
        return bool(held), self.persist


@pytest.mark.asyncio
class TestNotificationCredentialRedaction:
    @pytest.fixture(autouse=True)
    def _setup(
        self,
        _floor_monkeypatch,
        tmp_path: Path,
        credential_server: tuple[str, str],
    ) -> None:
        self.token, self.command = credential_server
        self.build = "1.0"
        self.notifications_path = tmp_path / "notifications.jsonl"
        patch = _floor_monkeypatch
        patch.setenv("KIROCREW_HOME", str(tmp_path))
        patch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        patch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
        patch.setattr(note_mod, "_marker_path", lambda: tmp_path / note_mod.MARKER)
        patch.setattr("kiro_crew.dashboard.restart_resume.running_build", lambda: self.build)
        self.job = _job(
            id="a",
            name="digest",
            agent_id="kirocrew",
            mcp_servers_used={"jira": 0},
        )
        self.crons = _crons(lambda: [self.job])

    def _state(self) -> tuple[DashboardState, asyncio.Queue[dict[str, Any]]]:
        state = DashboardState(
            sessions=MagicMock(count=0),
            crons=MagicMock(),
            lessons=MagicMock(),
            start_time=0.0,
        )
        return state, state.register_sse()

    async def test_an_oversized_job_name_is_counted_without_hiding_a_later_job(self) -> None:
        marker = "oversized-job-name-must-not-be-cut"
        oversized_name = (marker + "-") * (_MAX_BODY_LEN // len(marker) + 2)
        oversized = _job(
            id="oversized",
            name=oversized_name,
            agent_id="kirocrew",
            mcp_servers_used={"jira": 0},
        )
        self.job.name = "watch"
        self.job.mcp_servers_used = {"github": 0}
        self.crons = _crons(lambda: [oversized, self.job])
        state, broadcasts = self._state()

        assert await note_mod.publish_at_start(state, self.crons) is True

        [note] = state._notification_log
        broadcast = broadcasts.get_nowait()
        stored = self.notifications_path.read_text(encoding="utf-8")
        assert f"- **{self.job.name}**: github ({NOT_SET_UP})" in note["body"]
        assert "- and 1 more" in note["body"]
        assert marker not in stored
        assert broadcasts.empty()
        assert broadcast["body"] == note["body"]
        assert note[note_mod.NOTE_KEY] == {
            "jobs": {
                "oversized": [[note_mod._digest("jira"), PROGRAM_NOT_FOUND]],
                "a": [[note_mod._digest("github"), NOT_SET_UP]],
            }
        }
        assert note_mod._read_build() == self.build

    async def test_an_oversized_server_name_is_counted_without_hiding_a_later_job(self) -> None:
        marker = "oversized-server-name-must-not-be-cut"
        oversized_server = (marker + "-") * (_MAX_BODY_LEN // len(marker) + 2)
        oversized = _job(
            id="oversized",
            name="alpha",
            agent_id="kirocrew",
            mcp_servers_used={oversized_server: 0},
        )
        self.job.name = "watch"
        self.job.mcp_servers_used = {"github": 0}
        self.crons = _crons(lambda: [oversized, self.job])
        state, broadcasts = self._state()

        assert await note_mod.publish_at_start(state, self.crons) is True

        [note] = state._notification_log
        broadcast = broadcasts.get_nowait()
        stored = self.notifications_path.read_text(encoding="utf-8")
        assert f"- **{self.job.name}**: github ({NOT_SET_UP})" in note["body"]
        assert "- and 1 more" in note["body"]
        assert marker not in stored
        assert broadcasts.empty()
        assert broadcast["body"] == note["body"]
        assert note[note_mod.NOTE_KEY] == {
            "jobs": {
                "oversized": [[note_mod._digest(oversized_server), NOT_SET_UP]],
                "a": [[note_mod._digest("github"), NOT_SET_UP]],
            }
        }
        assert note_mod._read_build() == self.build

    async def test_a_token_in_an_unstartable_command_stays_out_of_the_note(self) -> None:
        state, broadcasts = self._state()

        assert await note_mod.publish_at_start(state, self.crons) is True

        [note] = state._notification_log
        broadcast = broadcasts.get_nowait()
        stored = self.notifications_path.read_text(encoding="utf-8")
        delivered = json.dumps({"note": note, "broadcast": broadcast})
        assert all(
            self.token[i : i + 8] not in stored and self.token[i : i + 8] not in delivered
            for i in range(len(self.token) - 7)
        )
        assert note[note_mod.NOTE_KEY] == _redact_note_value(note[note_mod.NOTE_KEY])
        assert f"jira ({PROGRAM_NOT_FOUND})" in note["body"]

    async def test_a_token_in_a_server_name_stays_out_of_the_note(self) -> None:
        self.job.mcp_servers_used = {self.token: 0}
        state, broadcasts = self._state()

        assert await note_mod.publish_at_start(state, self.crons) is True

        [note] = state._notification_log
        broadcast = broadcasts.get_nowait()
        stored = self.notifications_path.read_text(encoding="utf-8")
        delivered = json.dumps({"note": note, "broadcast": broadcast})
        assert all(
            self.token[i : i + 8] not in stored and self.token[i : i + 8] not in delivered
            for i in range(len(self.token) - 7)
        )
        assert note[note_mod.NOTE_KEY] == {
            "jobs": {"a": [[note_mod._digest(self.token), NOT_SET_UP]]}
        }

    async def test_a_same_build_restart_keeps_the_note_for_a_token_named_server(self) -> None:
        self.job.mcp_servers_used = {self.token: 0}
        state, _broadcasts = self._state()
        assert await note_mod.publish_at_start(state, self.crons) is True
        before = self.notifications_path.read_bytes()
        restarted, broadcasts = self._state()

        assert await note_mod.publish_at_start(restarted, self.crons) is False

        assert self.notifications_path.read_bytes() == before
        assert broadcasts.empty()
        [note] = restarted._notification_log
        assert note["key"] == f"{note_mod.KEY}:{self.build}"

    async def test_a_same_build_unreadable_grant_keeps_the_note_byte_for_byte(
        self, monkeypatch
    ) -> None:
        url = "https://mcp.notion.com/mcp"
        server = SimpleNamespace(name="notion", command="", env={}, url=url, headers={})
        monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: [server])
        monkeypatch.setattr(
            "kiro_crew.connections.registry.get_visible_providers",
            lambda: [{"slug": "notion", "mcp_url": url}],
        )
        verdicts: dict[str, bool | None] = {"notion": False}
        monkeypatch.setattr(
            "kiro_crew.connections.status.grant_presence_map",
            lambda providers: dict(verdicts),
        )
        self.job.mcp_servers_used = {"notion": 0}
        state, _broadcasts = self._state()
        assert await note_mod.publish_at_start(state, self.crons) is True
        before = self.notifications_path.read_bytes()
        restarted, broadcasts = self._state()
        verdicts["notion"] = None

        assert await note_mod.publish_at_start(restarted, self.crons) is False

        assert self.notifications_path.read_bytes() == before
        assert broadcasts.empty()

    async def test_a_new_build_unreadable_source_keeps_the_note_and_retries(
        self, monkeypatch, caplog
    ) -> None:
        state, _broadcasts = self._state()
        assert await note_mod.publish_at_start(state, self.crons) is True
        before = self.notifications_path.read_bytes()
        restarted, broadcasts = self._state()
        self.build = "2.0"
        monkeypatch.setattr("kiro_crew.mcp_cleanup.mcp_scope_muted_aliases", _unreadable)
        caplog.clear()

        assert await note_mod.publish_at_start(restarted, self.crons) is False

        assert self.notifications_path.read_bytes() == before
        assert broadcasts.empty()
        assert note_mod._read_build() == "1.0"
        warnings = [
            record
            for record in caplog.records
            if record.name == note_mod.__name__
            and record.getMessage()
            == "cron MCP check note: source read failed; leaving note unchanged"
        ]
        assert len(warnings) == 1

        monkeypatch.setattr("kiro_crew.mcp_cleanup.mcp_scope_muted_aliases", frozenset)
        monkeypatch.setattr(
            "kiro_crew.agent_sdk.mcp_startable.command_unstartable", lambda command, env=None: ""
        )
        assert await note_mod.publish_at_start(restarted, self.crons) is False
        assert note_mod._read_build() == self.build
        assert restarted._notification_log == []

    async def test_an_unreadable_cron_store_keeps_the_note_and_records_no_build(
        self, tmp_path: Path
    ) -> None:
        # A real store that cannot be read lists no job without raising; neither a
        # same-build nor a new-build start may read that as "nothing is missing".
        state, _broadcasts = self._state()
        assert await note_mod.publish_at_start(state, self.crons) is True
        before = self.notifications_path.read_bytes()
        store = tmp_path / "unreadable-cron"
        (store / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (store / _CRONS_FILE).write_bytes(_UNREADABLE_STORE)
        unreadable = CronService(base_dir=store)

        for build in ("1.0", "2.0"):
            self.build = build
            restarted, broadcasts = self._state()

            assert await note_mod.publish_at_start(restarted, unreadable) is False

            assert self.notifications_path.read_bytes() == before
            assert broadcasts.empty()
            assert note_mod._read_build() == "1.0"

    async def test_a_new_build_with_a_token_named_server_does_not_ring_again(self) -> None:
        self.job.mcp_servers_used = {self.token: 0}
        state, _broadcasts = self._state()
        assert await note_mod.publish_at_start(state, self.crons) is True
        before = self.notifications_path.read_bytes()
        restarted, broadcasts = self._state()
        self.build = "2.0"

        assert await note_mod.publish_at_start(restarted, self.crons) is False

        assert self.notifications_path.read_bytes() == before
        assert broadcasts.empty()

    async def test_a_token_across_character_200_of_a_job_name_stays_out_of_the_note(
        self,
    ) -> None:
        # The token starts at character 121 and crosses character 200: a cut there
        # would leave a prefix the bell's redaction cannot match.
        self.job.name = "digest " + "n" * 113 + " " + self.token
        state, broadcasts = self._state()

        assert await note_mod.publish_at_start(state, self.crons) is True

        [note] = state._notification_log
        stored = self.notifications_path.read_text(encoding="utf-8")
        delivered = json.dumps({"note": note, "broadcast": broadcasts.get_nowait()})
        assert all(
            self.token[i : i + 8] not in stored and self.token[i : i + 8] not in delivered
            for i in range(len(self.token) - 7)
        )
        assert note["body"].startswith("- **digest " + "n" * 113 + " ")

    async def test_a_same_build_restart_does_not_push_the_redacted_record_again(self) -> None:
        state, _broadcasts = self._state()
        assert await note_mod.publish_at_start(state, self.crons) is True
        before = self.notifications_path.read_bytes()
        restarted, broadcasts = self._state()

        assert await note_mod.publish_at_start(restarted, self.crons) is False

        assert self.notifications_path.read_bytes() == before
        assert broadcasts.empty()

    async def test_a_new_build_with_the_same_redacted_record_does_not_ring(self) -> None:
        state, _broadcasts = self._state()
        assert await note_mod.publish_at_start(state, self.crons) is True
        before = self.notifications_path.read_bytes()
        restarted, broadcasts = self._state()
        self.build = "2.0"

        assert await note_mod.publish_at_start(restarted, self.crons) is False

        assert self.notifications_path.read_bytes() == before
        assert broadcasts.empty()

    @pytest.mark.parametrize(
        "case",
        ["aws.label.diff_plus", "aws.session.diff_plus", "aws.label.html_cell", "aws.label.xml"]
        + ["aws.session.html_cell", "aws.session.xml", "labelled.shape.yaml_lower_case"],
    )
    async def test_a_credential_the_bell_reads_by_its_lines_or_tags_stays_out_of_the_note(
        self, case: str
    ) -> None:
        # The bell finds each of these by a line start, a tag or a run of lines, so
        # the job is counted: its name on one line would hide that shape from the bell.
        text, hidden = next((row[1], row[2]) for row in secret_cases() if row[0] == case)
        pieces = [text[i : i + 8] for i in range(len(text) - 7) if text[i : i + 8] not in hidden]
        self.job.name = "x" + chr(10) + text
        state, broadcasts = self._state()

        assert await note_mod.publish_at_start(state, self.crons) is True

        [note] = state._notification_log
        stored = self.notifications_path.read_text(encoding="utf-8")
        delivered = json.dumps({"note": note, "broadcast": broadcasts.get_nowait()})
        assert len(pieces) > 8 and not any(p in stored or p in delivered for p in pieces)
        assert note[note_mod.NOTE_KEY] == {
            "jobs": {"a": [[note_mod._digest("jira"), PROGRAM_NOT_FOUND]]}
        }


def _body_as_typed(found: note_mod.Found) -> str:
    """The body with every name, server and reason written as typed.

    A copy of the note's layout, kept here so the note's own builder is compared
    with it byte for byte where nothing is rewritten and no job is counted.
    """
    closing = (
        "Fix them on the MCP Servers or Connections page before these jobs run again. "
        "Each job's row on the Schedule page shows what it lacks."
    )
    lines: list[str] = []
    for name, missing in sorted(found.values(), key=lambda item: item[0]):
        if len(lines) == 10:
            break
        parts = [f"{item.server} ({item.reason})" for item in missing[:4]]
        if len(missing) > 4:
            parts.append(f"and {len(missing) - 4} more")
        line = f"- **{name}**: {', '.join(parts)}"
        candidate = [*lines, line]
        omitted = len(found) - len(candidate)
        if omitted:
            candidate.append(f"- and {omitted} more")
        candidate.extend(("", closing))
        if len(chr(10).join(candidate)) <= _MAX_BODY_LEN:
            lines.append(line)
    omitted = len(found) - len(lines)
    if omitted:
        lines.append(f"- and {omitted} more")
    lines.extend(("", closing))
    return chr(10).join(lines)


def _all_counted(jobs: int) -> str:
    """The body with no job listed, as a report of names too long to list reads."""
    return f"- and {jobs} more" + chr(10) + _body_as_typed({})


def _plain(text: str, listed: int) -> bool:
    """Whether *text* holds *listed* list lines and nothing a channel links or escapes."""
    lines = text.splitlines()
    return (
        sum(line.startswith("- **") for line in lines) == listed
        and len(lines) == listed + text.count("- and ") + 2
        and not set("[]<>" + chr(92)) & set(text)
        and "&lt;" not in text
    )


# chr() rather than source escapes, so no control character lands in this file.
_BREAKS = [chr(code) for code in (0, 10, 11, 13, 0x1B, 0x7F, 0x85, 0x2028, 0x2029)]
_MARKUP = ["[x](http://e.co)", "<http://e.co>", "<a href=x>", "![i](x)", "[x][y]"]
_MARKUP += ["nightly [docs](https://example.invalid/)" + chr(10) + "- **forged**: line"]
_MARKUP += [f"one{gap}- two" for gap in [*_BREAKS, chr(13) + chr(10), chr(10) * 3]]


@pytest.mark.asyncio
class TestTheNote:
    @pytest.fixture(autouse=True)
    def _setup(self, _floor_monkeypatch, tmp_path: Path):
        # The floor's own MonkeyPatch: a test's monkeypatch.undo() cannot lift it (D11).
        patch = _floor_monkeypatch
        self.missing: dict[str, list[MissingServer]] = {}
        self.build = "1.0"
        patch.setattr(note_mod, "_marker_path", lambda: tmp_path / note_mod.MARKER)
        patch.setattr(
            note_mod, "missing_mcp_servers", lambda job, check=None: self.missing.get(job.id, [])
        )
        patch.setattr("kiro_crew.dashboard.restart_resume.running_build", lambda: self.build)
        self.jobs = [_job(id="a", name="digest"), _job(id="b", name="watch")]
        self.crons = _crons(lambda: self.jobs)
        self.state = _State()

    def _notes(self) -> list[dict]:
        return [
            n
            for n in self.state._notification_log
            if n["key"] == note_mod.KEY or n["key"].startswith(note_mod.KEY + ":")
        ]

    async def test_a_large_report_fits_the_bell(self) -> None:
        # Every name at the cap its save path keeps, with the longest fixed reason.
        self.jobs = [
            _job(id=str(i), name=f"{i:02d}" + "d" * (MAX_SHORT_STRING - 2)) for i in range(10)
        ]
        missing = [
            MissingServer(f"{i:02d}" + "s" * (_MAX_MCP_NAME_LEN - 2), NOT_SIGNED_IN)
            for i in range(32)
        ]
        self.missing = {job.id: missing for job in self.jobs}

        assert await note_mod.publish_at_start(self.state, self.crons) is True
        [note] = self._notes()
        assert len(note["body"]) <= _MAX_BODY_LEN
        assert note["body"].count("and 28 more") == 10
        assert all(f"- **{job.name}**: " in note["body"] for job in self.jobs)
        assert all(f"{m.server} ({NOT_SIGNED_IN})" in note["body"] for m in missing[:4])

    async def test_a_replacement_that_cannot_be_stored_keeps_the_earlier_note(
        self, monkeypatch
    ) -> None:
        earlier = {"a": ("digest", [MissingServer("github", NOT_SET_UP)])}
        assert await note_mod.ring(self.state, earlier, "1.0") is True
        [stored] = self._notes()
        monkeypatch.setattr(
            "kiro_crew.notifications.cron_mcp_check_note._body",
            lambda found: "x" * (_MAX_BODY_LEN + 1),
        )

        replacement = {"b": ("watch", [MissingServer("jira", SWITCHED_OFF)])}
        with pytest.raises(NotificationValidationError):
            await note_mod.ring(self.state, replacement, "1.1")
        assert self._notes() == [stored]

    async def test_a_replacement_that_is_not_stored_keeps_the_earlier_note(self) -> None:
        earlier = {"a": ("digest", [MissingServer("github", NOT_SET_UP)])}
        assert await note_mod.ring(self.state, earlier, "1.0") is True
        [stored] = self._notes()
        self.state.persist = False

        replacement = {"b": ("watch", [MissingServer("jira", SWITCHED_OFF)])}
        with pytest.raises(note_mod.NoteNotSaved):
            await note_mod.ring(self.state, replacement, "1.1")
        assert self._notes() == [stored]

    async def test_a_new_build_announces_and_then_removes_the_earlier_note(self) -> None:
        earlier = {"a": ("digest", [MissingServer("github", NOT_SET_UP)])}
        assert await note_mod.ring(self.state, earlier, "1.0") is True

        replacement = {"b": ("watch", [MissingServer("jira", SWITCHED_OFF)])}
        assert await note_mod.ring(self.state, replacement, "1.1") is True
        [stored] = self._notes()
        assert stored["key"] == f"{note_mod.KEY}:1.1"
        assert "quiet" not in stored
        assert stored[note_mod.NOTE_KEY] == {
            "jobs": {"b": [[note_mod._digest("jira"), SWITCHED_OFF]]}
        }

    async def test_a_leftover_earlier_note_is_removed_when_the_set_is_unchanged(self) -> None:
        found = {"a": ("digest", [MissingServer("github", NOT_SET_UP)])}
        await note_mod._push(self.state, found, note_mod._payload(found, f"{note_mod.KEY}:1.0"))
        await note_mod._push(self.state, found, note_mod._payload(found, f"{note_mod.KEY}:1.1"))
        _earlier, newest = self._notes()

        assert await note_mod.ring(self.state, found, "1.1") is False
        assert self._notes() == [newest]

    async def test_a_new_build_rings_once_and_a_restart_does_not_repeat_it(self) -> None:
        self.missing = {"a": [MissingServer("github", NOT_SET_UP)]}
        assert await note_mod.publish_at_start(self.state, self.crons) is True
        [note] = self._notes()
        assert "digest" in note["body"] and "github (not set up)" in note["body"]
        assert note[note_mod.NOTE_KEY] == {
            "jobs": {"a": [[note_mod._digest("github"), NOT_SET_UP]]}
        }
        assert await note_mod.publish_at_start(self.state, self.crons) is False
        assert self._notes() == [note]

    async def test_a_changed_reason_replaces_the_note_quietly(self) -> None:
        self.missing = {"a": [MissingServer("notion", SWITCHED_OFF)]}
        assert await note_mod.publish_at_start(self.state, self.crons) is True
        [earlier] = self._notes()

        self.missing = {"a": [MissingServer("notion", NOT_SIGNED_IN)]}
        assert await note_mod.publish_at_start(self.state, self.crons) is False
        [replacement] = self._notes()
        assert replacement["key"] == earlier["key"]
        assert "notion (not signed in on the Connections page)" in replacement["body"]
        assert replacement[note_mod.NOTE_KEY] == {
            "jobs": {"a": [[note_mod._digest("notion"), NOT_SIGNED_IN]]}
        }

    async def test_a_failed_note_write_does_not_settle_the_build(self) -> None:
        self.missing = {"a": [MissingServer("github", NOT_SET_UP)]}
        self.state.persist = False
        assert await note_mod.publish_at_start(self.state, self.crons) is False
        assert not note_mod._marker_path().exists()
        assert self._notes() == []

        self.state.persist = True
        assert await note_mod.publish_at_start(self.state, self.crons) is True
        assert self._notes()
        assert note_mod._read_build() == self.build

    async def test_a_failed_note_removal_does_not_settle_the_build(self) -> None:
        self.missing = {"a": [MissingServer("github", NOT_SET_UP)]}
        assert await note_mod.publish_at_start(self.state, self.crons) is True
        self.build = "1.1"
        self.missing = {"b": [MissingServer("jira", SWITCHED_OFF)]}
        self.state.persist = False
        assert await note_mod.publish_at_start(self.state, self.crons) is False
        assert note_mod._read_build() == "1.0"

        self.state.persist = True
        assert await note_mod.publish_at_start(self.state, self.crons) is True
        [note] = self._notes()
        assert note[note_mod.NOTE_KEY] == {
            "jobs": {"b": [[note_mod._digest("jira"), SWITCHED_OFF]]}
        }
        assert note_mod._read_build() == self.build

    async def test_the_note_clears_once_the_server_is_back(self) -> None:
        self.missing = {
            "a": [MissingServer("github", NOT_SET_UP)],
            "b": [MissingServer("jira", SWITCHED_OFF)],
        }
        await note_mod.publish_at_start(self.state, self.crons)
        self.missing = {"b": [MissingServer("jira", SWITCHED_OFF)]}
        assert await note_mod.publish_at_start(self.state, self.crons) is False
        [note] = self._notes()
        assert (
            note[note_mod.NOTE_KEY] == {"jobs": {"b": [[note_mod._digest("jira"), SWITCHED_OFF]]}}
            and "digest" not in note["body"]
        )
        self.missing = {}
        await note_mod.publish_at_start(self.state, self.crons)
        assert self._notes() == []

    async def test_the_build_is_read_off_the_event_loop(self, monkeypatch) -> None:
        threads: list[int] = []

        def _build() -> str:
            threads.append(threading.get_ident())
            return self.build

        monkeypatch.setattr("kiro_crew.dashboard.restart_resume.running_build", _build)
        await note_mod.publish_at_start(self.state, self.crons)
        assert threads and threading.get_ident() not in threads

    async def test_a_same_build_start_does_not_add_a_new_missing_server(self) -> None:
        await note_mod.publish_at_start(self.state, self.crons)
        self.missing = {"a": [MissingServer("github", NOT_SET_UP)]}
        assert await note_mod.publish_at_start(self.state, self.crons) is False
        assert self._notes() == []
        self.build = "1.1"
        assert await note_mod.publish_at_start(self.state, self.crons) is True

    async def test_a_paused_job_is_left_out_of_the_note(self) -> None:
        self.jobs[0].enabled = False
        self.missing = {"a": [MissingServer("github", NOT_SET_UP)]}
        assert await note_mod.publish_at_start(self.state, self.crons) is False
        assert self._notes() == []

    @pytest.mark.parametrize(
        "name",
        ["digest", "daily_digest", "*b* _i_ ~s~ `c`", "two  spaces", "tab" + chr(9) + "x", ""]
        + ["see https://e.co/a_b?c=d#g (docs)", "back" + chr(92) + "_slash", "- dash", "a | b"],
    )
    async def test_a_name_with_nothing_to_rewrite_reads_as_typed_on_both_paths(
        self, name: str
    ) -> None:
        self.jobs = [_job(id="a", name=name), _job(id="b", name="watch " + name)]
        self.missing = {
            "a": [MissingServer("git_hub " + name, NOT_SET_UP)],
            "b": [MissingServer("jira", SWITCHED_OFF), MissingServer(name + "-x", NOT_SIGNED_IN)],
        }
        both = {job.id: (job.name, self.missing[job.id]) for job in self.jobs}
        pushed: list[NotificationPayload] = []
        push = self.state.notification_bus.push
        self.state.notification_bus.push = lambda payload: pushed.append(payload) or push(payload)

        assert await note_mod.publish_at_start(self.state, self.crons) is True
        # The same build with one job mended: the stored note is narrowed.
        del self.missing["a"]
        assert await note_mod.publish_at_start(self.state, self.crons) is False

        fixed = dict(source="system", channel="system.cron", priority="default", kind="cron")
        fixed.update(url="/schedule", key=f"{note_mod.KEY}:{self.build}")
        assert pushed == [
            NotificationPayload(
                title=title, body=_body_as_typed(jobs), waits_on_person=True, **fixed
            )
            for title, jobs in (
                ("Scheduled jobs are missing MCP servers", both),
                ("A scheduled job is missing MCP servers", {"b": both["b"]}),
            )
        ]

    @pytest.mark.parametrize("typed", _MARKUP)
    @pytest.mark.parametrize("where", ["name", "server", "reason"])
    async def test_typed_markup_adds_no_link_and_no_list_line(self, where: str, typed: str) -> None:
        self.jobs = [_job(id="a", name=typed if where == "name" else "digest")]
        server = MissingServer(
            typed if where == "server" else "github", typed if where == "reason" else NOT_SET_UP
        )
        self.missing = {"a": [server]}

        assert await note_mod.publish_at_start(self.state, self.crons) is True

        [note] = self._notes()
        plain = typed.translate(str.maketrans("[]<>", "()()"))
        for gap in [chr(13) + chr(10), chr(10) * 3, *_BREAKS]:
            plain = plain.replace(gap, " ")
        assert plain in note["body"] and _plain(note["body"], 1)
        # Slack draws the same body after its own entity escape: no backslash shows
        # there, and nothing is left for it to read as a link or a mention.
        [slack] = render_slack_parts(note)
        assert slack.split(chr(10))[1:-1] == note["body"].split(chr(10))

    @pytest.mark.parametrize(
        "markup", ["[{}]", "<b> {}", "{}" + chr(10) + "- x", "{}(http://e.co)"]
    )
    @pytest.mark.parametrize("where", ["name", "server"])
    async def test_markup_beside_a_credential_is_counted_not_listed(
        self, where: str, markup: str
    ) -> None:
        token = github_fine_grained()
        typed = markup.format(token)
        watch = {"b": ("watch", [MissingServer(token, SWITCHED_OFF)])}
        found: note_mod.Found = {
            "a": (
                typed if where == "name" else "digest",
                [MissingServer(typed if where == "server" else "github", NOT_SET_UP)],
            ),
            **watch,
        }

        body = note_mod._body(found)

        # The other job holds no markup: it is listed as typed, for the bell to redact.
        assert body.split(chr(10))[:2] == [_body_as_typed(watch).split(chr(10))[0], "- and 1 more"]
        assert body.count(token) == 1 and "REDACTED" not in body
        assert "](" not in _redact_note_value(body)
        # With no markup at all the body is the typed one.
        assert note_mod._body(watch) == _body_as_typed(watch)

    @pytest.mark.parametrize("after", ["", "(http://e.co)"])
    async def test_a_typed_redaction_tag_is_listed_as_plain_words(self, after: str) -> None:
        body = note_mod._body(
            {"a": ("[REDACTED: credential]" + after, [MissingServer("github", NOT_SET_UP)])}
        )

        assert body.startswith(f"- **(REDACTED: credential){after}**: github (not set up)")
        assert _plain(body, 1) and _redact_note_value(body) == body

    async def test_a_counted_job_keeps_its_place_and_the_count_adds_up(self) -> None:
        servers = [MissingServer("github", NOT_SET_UP)]
        counted = {f"c{i}": (f"<{i}> {github_fine_grained()}", servers) for i in range(3)}
        listed = {f"l{i}": (f"job {i}", servers) for i in range(12)}

        body = note_mod._body({**counted, **listed})

        # Main lists ten of the fifteen; three of those are counted, and none moves up.
        assert body.count("- **job ") == 7 and "- and 8 more" in body and _plain(body, 7)
        # Nothing listed reads as a report of names too long to list does.
        oversized = {jid: ("n" * _MAX_BODY_LEN, servers) for jid in counted}
        assert note_mod._body(counted) == _body_as_typed(oversized) == _all_counted(3)
        # Typed, this line is too long to list; as one line it would fit. It stays counted.
        long = {"a": ("[" + "n" * (_MAX_BODY_LEN - 400) + "]" + chr(10) * 400, servers)}
        assert note_mod._body(long) == _body_as_typed(long) == _all_counted(1)

    @pytest.mark.parametrize("case", ["pem", "pem.json_escaped", "pgp"])
    @pytest.mark.parametrize("third", [None, "c [x]"])
    async def test_a_key_block_split_over_two_lines_is_read_as_the_bell_reads_it(
        self, third: str | None, case: str
    ) -> None:
        text = next(row[1] for row in secret_cases() if row[0] == case)
        rows = [row for row in text.replace(chr(92) + "n", chr(10)).split(chr(10)) if len(row) > 60]
        servers = [MissingServer("github", NOT_SET_UP)]
        found: note_mod.Found = {
            "a": ("a " + text[: len(text) // 2], servers),
            "b": ("b " + text[len(text) // 2 :], servers),
            **({"c": (third, servers)} if third else {}),
        }

        body = note_mod._body(found)

        stored = _redact_note_value(body)
        assert rows and not any(row[i : i + 8] in stored for row in rows for i in range(56))
        if third or chr(10) in text:
            # Each half reads differently beside the other, so both jobs are counted.
            listed = ["- **c (x)**: github (not set up)"] if third else []
            assert body == chr(10).join([*listed, _all_counted(2)]) and stored == body
        else:
            # Nothing to rewrite: the body is the typed one, and the bell hides the block.
            assert body == _body_as_typed(found) and stored != body

    async def test_the_rounds_end_after_one_per_listed_job(self, monkeypatch) -> None:
        # A stand-in for the bell that changes the last listed line of every body as
        # listed: the worst case, where each round counts one more job.
        servers = [MissingServer("github", NOT_SET_UP)]
        found: note_mod.Found = {str(i): (f"<{i}>", servers) for i in range(12)}
        bodies: list[str] = []

        def _bell(text: str) -> str:
            if not text.endswith("lacks.") or "<" in text or text.startswith("- and"):
                return text
            bodies.append(text)
            end = text.rindex("**: github", 0, text.index("- and"))
            return text[: text.rindex("- **", 0, end)] + "- **[REDACTED: credential]" + text[end:]

        monkeypatch.setattr(note_mod, "_as_stored", _bell)

        assert note_mod._body(found) == _all_counted(12)
        assert len(bodies) == 10

    async def test_two_jobs_with_one_line_are_both_listed_when_one_stands_whole(self) -> None:
        # The bell joins the key block from job a into the first of two identical
        # lines. The second stands whole in the stored note, so listing both shows
        # no text that note does not show already.
        text = next(row[1] for row in secret_cases() if row[0] == "pem")
        servers = [MissingServer("github", NOT_SET_UP)]
        half = "b " + text[len(text) // 2 :]
        found: note_mod.Found = {
            "a": ("a " + text[: len(text) // 2], servers),
            "b": (half, servers),
            "c": (half, servers),
        }
        typed = f"- **{half}**: github (not set up)"

        body = note_mod._body(found)

        stored_typed = _redact_note_value(_body_as_typed(found))
        assert stored_typed.count(typed) == 1 and _body_as_typed(found).count(typed) == 2
        line = note_mod._one_line(typed)
        assert body == chr(10).join([line, line, _all_counted(1)])
        assert _redact_note_value(body) == body

    async def test_the_note_reads_text_as_the_bell_stores_it(self) -> None:
        # What is listed rests on reading text exactly as the stored note's own pass does.
        texts = [row[1] for row in secret_cases()]
        assert [note_mod._as_stored(text) for text in texts] == _redact_note_value(texts)
        assert _redact_note_value(texts) != texts

    @pytest.mark.parametrize(
        "name", ["digest", "key " + github_fine_grained(), "nightly [docs] <x>"]
    )
    async def test_no_redacted_text_reaches_the_body(self, monkeypatch, name: str) -> None:
        # The note reads redacted text only to compare it. With redactors that
        # return a marker, the marker is in nothing the note builds.
        marker = "REDACTOR-OUTPUT-MARKER"
        for redactor in ("redact_credentials", "redact_exfiltration_urls"):
            monkeypatch.setattr(f"kiro_crew.security.{redactor}", lambda text, **_: (marker, []))
        found: note_mod.Found = {
            "a": (name, [MissingServer(name, NOT_SET_UP)]),
            "b": ("watch", [MissingServer("jira", SWITCHED_OFF)]),
        }

        payload = note_mod._payload(found)

        assert note_mod._as_stored(name) == marker
        assert marker not in json.dumps(dataclasses.asdict(payload))


@pytest.mark.asyncio
class TestTheCheckAtStart:
    async def test_the_start_check_runs_in_the_background_and_stores_the_note_and_build(
        self, sources, monkeypatch, tmp_path: Path
    ) -> None:
        # What ``service_boot`` hands it: the gateway, with its dashboard state,
        # cron service and background task set.
        marker = tmp_path / note_mod.MARKER
        monkeypatch.setattr(
            "kiro_crew.notifications.cron_mcp_check_note._marker_path", lambda: marker
        )
        monkeypatch.setattr("kiro_crew.dashboard.restart_resume.running_build", lambda: "2.0")
        jobs = [_job(id="a", mcp_servers_used={"github": 0}), _job(id="b", name="watch")]
        state = _State()
        tasks: set = set()
        gateway = SimpleNamespace(
            dashboard_state=state,
            cron_svc=_crons(lambda: jobs),
            _background_tasks=tasks,
        )

        note_mod.schedule_at_start(gateway)

        # Started as a background task: the boot step returns before the check runs.
        [task] = tasks
        assert state._notification_log == [] and not marker.exists()
        await task
        [note] = state._notification_log
        assert note["key"] == f"{note_mod.KEY}:2.0"
        assert "digest" in note["body"] and "github (not set up)" in note["body"]
        assert note[note_mod.NOTE_KEY] == {
            "jobs": {"a": [[note_mod._digest("github"), NOT_SET_UP]]}
        }
        assert note_mod._read_build() == "2.0"
        assert tasks == set()
