"""Every harness gets a ``[TOOL NAMES]`` block that names its own loader.

Prompts and skills say "load it as the ``[TOOL NAMES]`` block says" instead of
naming a loader, so each provider label must map to the loader that harness
really has, and to nobody else's.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp.claude_mcp_names import claude_mcp_tool_name
from kiro_crew.acp.client_claude_session import _CLAUDE_SUBAGENT_WITHHELD
from kiro_crew.acp.types import (
    PROVIDER_LABEL_ANTIGRAVITY,
    PROVIDER_LABEL_BY_BACKEND,
    PROVIDER_LABEL_CLAUDE,
    PROVIDER_LABEL_CODEX,
    PROVIDER_LABEL_COPILOT,
    PROVIDER_LABEL_DEEPSEEK,
    PROVIDER_LABEL_DEFAULT,
    PROVIDER_LABEL_GOOSE,
    PROVIDER_LABEL_KAS,
    PROVIDER_LABEL_MIMOCODE,
    PROVIDER_LABEL_MISTRAL_VIBE,
    PROVIDER_LABEL_OPENCODE,
    PROVIDER_LABEL_PI,
    PROVIDER_LABEL_STRANDS,
)
from kiro_crew.agent_sdk.unresolved_tool_answers import unresolved_tool_answer
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import tool_names
from kiro_crew.context_assembly.tool_names import tool_names_block
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

#: Each harness's own loader text, and every other harness's, which must be absent.
_LOADERS = {
    "kiro-cli": 'tool_search(tool_id="<server>::<tool>")',
    "kas": "pass its `tool_id` unchanged",
    "claude": '`query: "select:mcp__<server>__<tool>"`',
    "mimocode": "`mcp_tool_search`",
    "codex": "you have `tool_search`, call it with words from the tool's name",
    "direct": "no loading step is needed",
}

_DIRECT = (
    PROVIDER_LABEL_OPENCODE,
    PROVIDER_LABEL_PI,
    PROVIDER_LABEL_GOOSE,
    PROVIDER_LABEL_DEEPSEEK,
    PROVIDER_LABEL_COPILOT,
    PROVIDER_LABEL_STRANDS,
    PROVIDER_LABEL_ANTIGRAVITY,
    PROVIDER_LABEL_MISTRAL_VIBE,
)
_EXPECTED = {
    PROVIDER_LABEL_DEFAULT: "kiro-cli",
    PROVIDER_LABEL_KAS: "kas",
    PROVIDER_LABEL_CLAUDE: "claude",
    PROVIDER_LABEL_MIMOCODE: "mimocode",
    PROVIDER_LABEL_CODEX: "codex",
    **{label: "direct" for label in _DIRECT},
}


@pytest.fixture(autouse=True)
def _close_skills_loaders(close_skills_loaders):
    """Every test here may build a ``ContextBuilder``: close its ``SkillsLoader``."""


def _builder(tmp_path) -> ContextBuilder:
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path),
    )


def _block_of(context: str) -> str:
    start = context.index("[TOOL NAMES]")
    end = context.index("[End of tool names]", start)
    return context[start:end]


@pytest.mark.parametrize("label", sorted(set(PROVIDER_LABEL_BY_BACKEND.values())))
def test_every_known_harness_gets_a_block(label):
    """A harness must choose its block rather than silently get none."""
    assert tool_names_block(label).startswith("[TOOL NAMES]\n")


@pytest.mark.parametrize("label", sorted(_EXPECTED))
def test_the_block_names_this_harness_loader_and_no_other(label):
    block = tool_names_block(label)
    assert block.startswith("[TOOL NAMES]\n")
    assert block.endswith("[End of tool names]\n\n")
    own = _EXPECTED[label]
    assert _LOADERS[own] in block
    for other, text in _LOADERS.items():
        if other != own:
            assert text not in block, (label, other)


@pytest.mark.parametrize("windows", [True, False])
def test_only_a_harness_behind_the_windows_mask_reads_its_write_limit(monkeypatch, windows):
    """Windows refuses these five a write to a protected folder, approved or not."""
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    masked = {
        PROVIDER_LABEL_CODEX,
        PROVIDER_LABEL_COPILOT,
        PROVIDER_LABEL_OPENCODE,
        PROVIDER_LABEL_PI,
        PROVIDER_LABEL_STRANDS,
    }
    for label in _EXPECTED:
        block = tool_names_block(label)
        told = "prepares the session's project folder, its session scratch folder" in block
        assert told is (windows and label in masked), label
        assert ("approval cannot make a protected folder" in block) is told, label
        assert block.count("[End of tool names]") == 1
        assert block.endswith("[End of tool names]\n\n")


def test_only_kiro_cli_and_codex_name_tool_search():
    """``tool_search`` is kiro-cli's loader and Codex's own search for the MCP tools it
    defers; no other block may send a model there."""
    for label in _EXPECTED:
        block = tool_names_block(label)
        named = "`tool_search`" in block or "tool_search(" in block
        assert named is (label in (PROVIDER_LABEL_DEFAULT, PROVIDER_LABEL_CODEX)), label


def test_the_codex_block_searches_before_it_calls_a_tool_unmounted():
    """With a model that supports tool search, Codex lists no MCP tool until searched."""
    block = tool_names_block(PROVIDER_LABEL_CODEX)
    assert "no loading step is needed" not in block
    search = block.index("you have `tool_search`, call it with words from the tool's name")
    assert search < block.index("the tool is not mounted for this session")


def test_the_kiro_cli_block_reads_its_refusal_as_deferral():
    """kiro-cli's own refusal text, and the exact-id call that recovers from it."""
    block = tool_names_block(PROVIDER_LABEL_DEFAULT)
    assert "`A tool with the name '<name>' does not exist` means DEFERRED, not missing" in block
    assert "keyword `query` can score below the match threshold" in block


def test_the_claude_block_reads_its_refusal_as_deferral():
    """Claude Code answers a bare ``browser`` with "No such tool available: browser", and
    a small model then tells the person that the browser is not set up. The block quotes
    that answer as Claude Code spells it, names one tool by its full name, and says it
    before the line that calls a tool not mounted."""
    lines = tool_names_block(PROVIDER_LABEL_CLAUDE).splitlines()
    at = next(i for i, line in enumerate(lines) if "means DEFERRED, not missing" in line)
    quoted = lines[at].split("`")[1]
    answer = f"<tool_use_error>Error: {quoted}</tool_use_error>".replace("<name>", "browser")
    known = unresolved_tool_answer(PROVIDER_LABEL_CLAUDE)
    assert known is not None
    match = known.pattern.fullmatch(answer)
    assert match is not None and match["name"] == "browser"
    assert f"`browser` is `{claude_mcp_tool_name('kirocrew-core', 'browser')}`" in lines[at]
    assert "not mounted for this session" in lines[at + 1]


@pytest.mark.parametrize("label", sorted(_EXPECTED))
@pytest.mark.parametrize("minimal", [False, True])
def test_conductor_and_bot_get_the_same_loader(tmp_path, label, minimal):
    """Conductor mode, the default Bot and a custom Bot read their harness's block,
    with its loader. Only on KAS does it also follow the agent: an agent whose
    job-tool row does not keep ``memory_recall`` direct is told when to load it, and
    the direct-call examples name only a server the row mounts (a conductor's row
    holds ``kirocrew-work``, a custom Bot's does not)."""
    blocks = {
        agent: _block_of(
            _builder(tmp_path).build_session_context(
                session_key=f"dashboard:chat-parity-{agent}",
                agent=agent,
                provider_type=label,
                minimal_context=minimal,
            )
        )
        for agent in ("kirocrew-conductor", "kirocrew", "my-bot")
    }
    for agent, block in blocks.items():
        assert block + "[End of tool names]\n\n" == tool_names_block(label, agent)
        assert _LOADERS[_EXPECTED[label]] in block
    assert blocks["kirocrew"] + "[End of tool names]\n\n" == tool_names_block(label)
    loader = {
        agent: block.split("Deferred tools and executors:", 1)[-1]
        for agent, block in blocks.items()
    }
    assert loader["kirocrew-conductor"] == loader["my-bot"]
    assert (blocks["kirocrew-conductor"] == blocks["my-bot"]) is (label != PROVIDER_LABEL_KAS)
    assert (blocks["kirocrew"] == blocks["my-bot"]) is (label != PROVIDER_LABEL_KAS)


#: What a run on Claude Code reads about helpers, and no other session: how to wait for
#: them, or, where the run mounts no ``Agent``, which tool starts them.
_WAIT_LINE = tool_names._CLAUDE_RUN_HELPERS_LINE
_NO_AGENT_LINE = tool_names._CLAUDE_FOCUSED_HELPERS_LINE


@pytest.mark.parametrize("label", sorted(_EXPECTED))
@pytest.mark.parametrize("run", ["subagent:ab12", "wf:run-1:0", "wf-pool:run-1:w1"])
def test_only_a_claude_run_that_may_start_helpers_is_told_to_wait_for_them(label, run):
    """Claude Code's ``Agent`` starts a helper in the background unless told to wait. A
    sub-agent's or a workflow step's run ends with its turn, so that helper's result is
    lost."""
    plain = tool_names_block(label, "my-bot")
    block = tool_names_block(label, "my-bot", session_key=run)
    assert "`run_in_background: false` in every `Agent` call" in _WAIT_LINE
    assert (_WAIT_LINE in block) is (label == PROVIDER_LABEL_CLAUDE)
    assert block.replace(_WAIT_LINE, "") == plain


@pytest.mark.parametrize("label", sorted(_EXPECTED))
def test_a_claude_run_without_agent_is_told_which_tool_starts_helpers(label):
    """A run told to start none unless its task asks (``spawns_forbidden``) mounts no
    ``Agent`` on Claude Code, but its parent has one and may write "use the Agent tool" into
    the task. The line names the tool that is left: one that returns the results in the turn,
    spelled as Claude Code lists it."""
    plain = tool_names_block(label)
    block = tool_names_block(label, session_key="subagent:ab12", spawns_forbidden=True)
    assert "Agent" in _CLAUDE_SUBAGENT_WITHHELD["focused"]
    left = claude_mcp_tool_name("kirocrew-core", "spawn_sub_agents")
    assert left not in _CLAUDE_SUBAGENT_WITHHELD["focused"]
    assert "no `Agent` tool" in _NO_AGENT_LINE and f"`{left}`" in _NO_AGENT_LINE
    assert (_NO_AGENT_LINE in block) is (label == PROVIDER_LABEL_CLAUDE)
    assert _WAIT_LINE not in block
    assert block.replace(_NO_AGENT_LINE, "") == plain


@pytest.mark.parametrize("spawns_forbidden", [False, True])
@pytest.mark.parametrize("key", ["dashboard:chat-1", "cron:nightly", "slack:C1:1.2", "_hb", None])
def test_a_session_that_outlives_its_turn_reads_no_helper_line(key, spawns_forbidden):
    assert tool_names_block(
        PROVIDER_LABEL_CLAUDE, session_key=key, spawns_forbidden=spawns_forbidden
    ) == tool_names_block(PROVIDER_LABEL_CLAUDE)


@pytest.mark.parametrize("spawns_forbidden", [False, True])
def test_a_run_shown_in_a_dashboard_tab_reads_no_helper_line(monkeypatch, spawns_forbidden):
    """A workflow result tab runs a person's turns on a ``subagent:`` key; they go on."""
    monkeypatch.setattr("kiro_crew.context.has_dashboard_surface", lambda key: True)
    assert tool_names_block(
        PROVIDER_LABEL_CLAUDE, session_key="subagent:ab12", spawns_forbidden=spawns_forbidden
    ) == tool_names_block(PROVIDER_LABEL_CLAUDE)


def test_prompts_and_skills_point_at_the_block_instead_of_a_loader():
    """Shipped prose names no harness's loader; the block carries it."""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
    paths = [
        src / "config" / "prompt.md",
        src / "agent_parts" / "spec_prompts.py",
        *sorted((src / "builtin_skills").rglob("*.md")),
    ]
    # An agent spec's ``tools`` grant is configuration, not loader prose: kiro-cli
    # and KAS both read the ``tool_search`` entry to decide deferral.
    grants = {src / "builtin_skills" / "kirocrew-dev" / "dashboard-template" / "agent-spec.md"}
    offenders = [
        str(p.relative_to(src))
        for p in paths
        if p not in grants
        and ("`tool_search`" in (text := p.read_text("utf-8")) or "tool_search(" in text)
    ]
    assert offenders == []
