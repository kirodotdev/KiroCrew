"""On native Windows no agent-facing text recommends a ``command`` cron job.

Native Windows refuses a ``command`` cron at create
(``mcp_cron_vet._command_cron_platform_refusal``), so there the agent prompt's
process-lifetime rule and the cron server's MCP instructions name a ``script`` job.
Every other platform keeps both texts as they are.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import mcp_cron_vet, mcp_instructions, platform_compat
from kiro_crew.context_assembly import agent_spec, sections

_PROMPT = (Path(mcp_instructions.__file__).parent / "config" / "prompt.md").read_text(
    encoding="utf-8"
)


def _render(agent: str = "kirocrew") -> str:
    return agent_spec._render_contract(
        agent,
        _PROMPT,
        "dashboard:chat-1",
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
