"""The shipped system prompts must not promise directly callable MCP tools.

``agent.tool_search`` ships enabled, and Tool Search's only precondition is one
configured MCP server -- which a Kiro Crew install always has, because it
registers its own managed ``kirocrew-core`` / ``kirocrew-cron``. Every MCP tool
is therefore deferred: its spec is absent from the model's tool list until the
harness's loader loads it. A prompt that names those tools and says to use them
directly makes the model emit a call that CANNOT succeed, and the resulting
refusal (kiro-cli's ``A tool with the name '<name>' does not exist``, KAS's
``This tool is deferred``) is indistinguishable from a dead server -- so the
model reports the capability as missing, and that wrong diagnosis reaches the
user and persists in memory.

The refusal text is emitted by the harness, so it cannot be reworded from this
repository. The prompt says what the refusal means and defers the loader itself
to the session's ``[TOOL NAMES]`` block (``context_assembly/tool_names.py``),
which names each harness's own loader and recipe
(``test_tool_names_every_harness.py``). These assertions pin that instruction
against prompt rewrites.
"""

from __future__ import annotations

from pathlib import Path

import pytest

CONFIG_DIR = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "config"
PROMPTS = ("prompt.md",)


@pytest.mark.parametrize("name", PROMPTS)
def test_prompt_does_not_promise_direct_mcp_tool_calls(name: str) -> None:
    text = (CONFIG_DIR / name).read_text(encoding="utf-8")
    # The retired claim: it told the model the listed tools were already usable.
    assert "(use directly, never via bash)" not in text


@pytest.mark.parametrize("name", PROMPTS)
def test_prompt_explains_the_deferred_tool_error(name: str) -> None:
    text = (CONFIG_DIR / name).read_text(encoding="utf-8")
    # The model must be able to recognise the errors it will actually receive:
    # kiro-cli says the tool "does not exist", KAS quotes these two literals.
    assert "a tool does not exist" in text
    assert "`This tool is deferred`" in text
    assert "`has not been loaded yet`" in text
    # ... and read them as deferral rather than absence.
    assert "DEFERRED, not missing: load it and repeat the call" in text


@pytest.mark.parametrize("name", PROMPTS)
def test_prompt_defers_the_loader_to_the_tool_names_block(name: str) -> None:
    text = (CONFIG_DIR / name).read_text(encoding="utf-8")
    # Each harness loads a deferred tool its own way, and the block sent at
    # session start, in a minimal start and after compaction names this one's.
    assert "using the loader this session has, as the `[TOOL NAMES]` block says" in text
    for loader in ("tool_search", "load_resource", "tool_load", "ToolSearch", "tool_call"):
        assert loader not in text, loader


@pytest.mark.parametrize("name", PROMPTS)
def test_prompt_says_the_listed_tools_may_be_deferred(name: str) -> None:
    text = (CONFIG_DIR / name).read_text(encoding="utf-8")
    # The capability list names tools bare; on the default agent most of them are
    # deferred, so a direct first call would be refused.
    assert "any tool listed below may be deferred: load it before its first call" in text


@pytest.mark.parametrize("name", PROMPTS)
def test_prompt_forbids_the_dead_server_conclusion(name: str) -> None:
    text = (CONFIG_DIR / name).read_text(encoding="utf-8")
    assert "Never read that error as the MCP server being down" in text


@pytest.mark.parametrize("name", PROMPTS)
def test_prompt_reads_the_error_as_deferred_only_where_a_loader_exists(name: str) -> None:
    """A direct harness's ``[TOOL NAMES]`` block says nothing is deferred and a tool
    missing from the list is not mounted; the contract must not tell it otherwise."""
    from kiro_crew.context_assembly import tool_names

    text = (CONFIG_DIR / name).read_text(encoding="utf-8")
    assert "When your tool list has the loader that block names, an error" in text
    assert "When the block says every tool is already in your list, a tool missing" in text
    direct = tool_names._direct_block()
    assert "every tool you can call is already in your tool list" in direct
    assert "the tool is not mounted for this session" in direct
