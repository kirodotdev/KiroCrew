"""A tool-less claude session replaces Claude Code's coding preset.

Without a ``systemPrompt`` the adapter runs the ``claude_code`` preset, which tells
the model to read files and run commands. A session whose spec declares
``"tools": []`` mounts no tool, so a request that names a file is answered with
tool-call markup written as text until the caller's timeout.
"""

from __future__ import annotations

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.kas_prompt import _KAS_FALLBACK_PROMPT
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE


def _client(tmp_path, agent: str, *, zero_tools: bool) -> AcpClient:
    client = AcpClient(work_dir=tmp_path, agent=agent, acp_backend=ACP_BACKEND_CLAUDE)
    client._spec_zero_tools = zero_tools
    return client


def test_the_lite_agent_sends_the_text_only_brief_in_place_of_the_preset(tmp_path):
    meta = _client(tmp_path, "kirocrew-lite", zero_tools=True)._claude_session_meta()
    assert meta["systemPrompt"] == _KAS_FALLBACK_PROMPT
    assert meta["claudeCode"]["options"]["tools"] == []


def test_another_zero_tool_agent_gets_a_text_only_prompt_in_place_of_the_preset(tmp_path):
    meta = _client(tmp_path, "auto-improvement-pr-author", zero_tools=True)._claude_session_meta()
    prompt = meta.get("systemPrompt")
    assert isinstance(prompt, str) and "You have no tools" in prompt, prompt
    assert meta["claudeCode"]["options"]["tools"] == []


def test_a_lite_spec_given_tools_is_not_told_it_has_none(tmp_path):
    meta = _client(tmp_path, "kirocrew-lite", zero_tools=False)._claude_session_meta()
    assert "systemPrompt" not in meta


def test_an_agent_with_tools_keeps_the_adapters_default(tmp_path):
    meta = _client(tmp_path, "auto-improvement-pr-author", zero_tools=False)._claude_session_meta()
    assert "systemPrompt" not in meta


# The brief's rendered size when it was set was 826 characters; a sentence added
# back fails here.
_LITE_PROMPT_BUDGET = 840


def test_lite_prompt_under_840_chars():
    assert len(_KAS_FALLBACK_PROMPT) <= _LITE_PROMPT_BUDGET


def test_lite_prompt_keeps_every_rule():
    """The same brief is lite's KAS prompt and its claude system prompt."""
    prompt = _KAS_FALLBACK_PROMPT
    assert "no tools" in prompt
    assert "touch no external state" in prompt
    # Open-ended: lite also runs consolidation judges, app one-shots and card JSON.
    assert "and similar" in prompt
    assert "never a person" in prompt
    assert "Do exactly that task and nothing else" in prompt
    assert "is binding" in prompt and "markdown fences unless it asks for them" in prompt
    assert "deterministic" in prompt
    assert "minimal safe default" in prompt
    assert "no user to address and no session to" in " ".join(prompt.split())
