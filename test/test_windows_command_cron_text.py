"""On native Windows no agent-facing text recommends what does not run there.

Native Windows refuses a ``command`` cron at create
(``mcp_cron_vet._command_cron_platform_refusal``), so there the agent prompt's
process-lifetime rule and the cron server's MCP instructions name a ``script`` job. The
shell there is PowerShell, so the background-jobs rule describes its watch loop in words.
Every other platform keeps these texts as they are.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import mcp_cron_vet, mcp_instructions, platform_compat
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.context_assembly import agent_spec, sections

_PROMPT = (Path(mcp_instructions.__file__).parent / "config" / "prompt.md").read_text(
    encoding="utf-8"
)


def _render(agent: str = "kirocrew", jobs: bt.JobsStated = False) -> str:
    return agent_spec._render_contract(
        agent,
        _PROMPT,
        "dashboard:chat-1",
        background_jobs=lambda: jobs,
        cap_figure=lambda: "3",
        computer_use=lambda: False,
        browser=lambda: False,
        substitute_bot_name=lambda s: s,
    )


@pytest.mark.parametrize("windows", [True, False])
def test_the_prompt_names_a_job_the_platform_accepts(monkeypatch, windows: bool) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    refused = mcp_cron_vet._command_cron_platform_refusal() is not None
    assert refused is windows
    text = _render()
    if windows:
        assert sections.RUNTIME_PROCESS_RULE not in text
        assert sections.WINDOWS_RUNTIME_PROCESS_RULE in text
        assert "a one-shot `cron_add` `script` job's `timeout`" in text
        assert "`command` job's" not in text
    else:
        assert sections.RUNTIME_PROCESS_RULE in text
        assert sections.WINDOWS_RUNTIME_PROCESS_RULE not in text


def test_the_windows_prompt_changes_only_that_rule(monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    posix = _render()
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _render() == posix.replace(
        sections.RUNTIME_PROCESS_RULE, sections.WINDOWS_RUNTIME_PROCESS_RULE
    )


@pytest.mark.parametrize("jobs", [True, bt.RUN_JOBS])
def test_the_jobs_rule_gives_no_bash_loop_to_powershell(monkeypatch, jobs) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    posix = _render(jobs=jobs)
    assert posix.count("until <check>; do echo pending; sleep 30; done") == 1
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    text = _render(jobs=jobs)
    assert "until <check>" not in text and "; done`" not in text
    assert (
        "start one job with `start_in_background: true` that checks, prints a line and "
        "sleeps 30 s each round, and ends on any final state, failed included"
    ) in text
    assert text == posix.replace(sections.JOBS_WATCH_LOOP, sections.WINDOWS_JOBS_WATCH_LOOP)


@pytest.mark.parametrize("windows", [True, False])
def test_the_cron_instructions_name_a_job_the_platform_accepts(monkeypatch, windows) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    text = mcp_instructions.cron_instructions()
    assert len(text) <= mcp_instructions.MAX_INSTRUCTIONS_CHARS
    if windows:
        assert mcp_instructions.CRON_PREFER_WINDOWS in text
        assert "mutually exclusive `command`" not in text
    else:
        assert mcp_instructions.CRON_PREFER in text
        assert "refuses `command`" not in text


def test_the_served_text_is_this_platforms() -> None:
    assert mcp_instructions.CRON == mcp_instructions.cron_instructions()
    assert mcp_instructions.BY_SERVER["kirocrew-cron"] == mcp_instructions.CRON
