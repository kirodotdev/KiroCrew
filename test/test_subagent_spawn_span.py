"""A sub-agent told not to create agents gets no sub-agent span in its contract.

A run that names no agent opens its task with ``_SYSTEM_PREFIX`` ("Do NOT create
other agents"), so the contract's marked span -- ``spawn_run``, the Subagent
Orchestration rules, ``task_run`` and ``workflow_run`` -- teaches it only tools it
is told not to use. ``run_turn`` hands ``build_message`` that same reading as
``spawns_forbidden``, and Kiro Crew's own contract then drops the span together
with the line break after it, a fork's (a custom agent on the managed contract)
included. The same reading keeps the packaged skills whose procedure starts agents
out of the child's skill index. A named run, every other session, a crewmate's
conductor and a custom agent's own prompt keep what they had.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from skills_helpers import _settled

from kiro_crew import context as ctx
from kiro_crew.agent import _NATIVE_PROMPT_STUB, _prompt_path
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import inclusion, sections
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT
from kiro_crew.memory import MemoryStore
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.skill_scope_pin import pin_session_skill_spec
from kiro_crew.skills import SkillsLoader
from kiro_crew.subagent import SubagentManager
from kiro_crew.subagent_parts.run_limits import _SYSTEM_PREFIX

# ``SubagentManager.spawn`` refuses while the host looks short of memory, and the
# real builder reads host resources; neither is this test's input.
pytestmark = pytest.mark.usefixtures(
    "healthy_host_memory", "ample_host_resources", "close_skills_loaders", "close_subagent_managers"
)

_PKG = Path(sections.__file__).resolve().parents[1]
_SHIPPED_PROMPT = _PKG / "config" / "prompt.md"
_BUILTIN = _PKG / "builtin_skills"
_CHILD = "subagent:run-1"
# The bot's own thread, as the session-map alias spells it.
_OWN_THREAD = "dashboard:member-aria"

#: The forbidden child's contract, measured at 19,981 B with the browser set up,
#: no computer use and the shipped prompt (Windows adds 39 B), plus a margin.
_FORBIDDEN_CONTRACT_CEILING = 20_400

#: Review list (testing-conventions, "No change-detector tests"): the packaged skills a
#: child told not to create agents gets no index row for. The procedure of each one is to
#: start agents or sessions. A skill that needs a person instead (``find-sources``,
#: ``five-whys``) stays listed.
_STARTS_AGENTS = {
    "best-of-n",
    "goal-conductor",
    "llm-council",
    "pipeline-conductor",
    "security-conductor",
    "team-lead",
}

#: How long a test waits for the run it started before failing by name: far past
#: any healthy run here, and well under the suite's per-test timeout.
_RUN_CEILING = 60.0


def _raw() -> str:
    return _SHIPPED_PROMPT.read_text(encoding="utf-8")


def _span_lines() -> list[str]:
    """The text of each non-blank line inside the shipped span, up to any token."""
    lines = _raw().split("\n")
    begin, end = lines.index(sections.SUBAGENTS_BEGIN), lines.index(sections.SUBAGENTS_END)
    inside = [line.split("{{")[0].strip() for line in lines[begin + 1 : end]]
    found = [line for line in inside if line]
    assert found, "the shipped prompt has no sub-agent span"
    return found


def _lines_around_the_span() -> tuple[str, str]:
    """The shipped prompt's line before the span and its line after it."""
    lines = _raw().split("\n")
    begin, end = lines.index(sections.SUBAGENTS_BEGIN), lines.index(sections.SUBAGENTS_END)
    return lines[begin - 1], lines[end + 1]


@pytest.fixture
def builder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ContextBuilder:
    """A builder on the shipped prompt, with the host readings the contract takes fixed."""
    monkeypatch.setattr("kiro_crew.context._prompt_path", lambda **_kw: _SHIPPED_PROMPT)
    monkeypatch.setattr("kiro_crew.browser_harness.ops.browsing_available", lambda *_a, **_k: True)
    monkeypatch.setattr(ctx._agent_module, "_computer_use_spec_gate", lambda: False)
    monkeypatch.setattr(ContextBuilder, "_live_cap_figure", staticmethod(lambda: "4"))
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )


def _contract(
    builder: ContextBuilder,
    agent: str | None = None,
    session_key: str = _CHILD,
    *,
    spawns_forbidden: bool,
) -> str:
    return builder._resolve_agent_prompt(
        agent,
        project=None,
        mode="",
        session_key=session_key,
        private_owner=False,
        session_start=True,
        spawns_forbidden=spawns_forbidden,
    )


class TestTheDrop:
    def test_a_forbidden_child_gets_none_of_the_span(self, builder: ContextBuilder) -> None:
        contract = _contract(builder, spawns_forbidden=True)
        for line in _span_lines():
            assert line not in contract, line
        assert not re.search(r"\{\{[A-Z_]+\}\}", contract)

    def test_the_lines_around_the_span_meet_with_no_gap(self, builder: ContextBuilder) -> None:
        before, after = _lines_around_the_span()
        assert f"{before}\n{after}\n" in _contract(builder, spawns_forbidden=True)

    def test_only_the_span_goes(self) -> None:
        lines = _raw().split("\n")
        begin, end = lines.index(sections.SUBAGENTS_BEGIN), lines.index(sections.SUBAGENTS_END)
        expected = "\n".join(lines[:begin] + lines[end + 1 :])
        assert sections.subagent_section(_raw(), conductor=False, forbidden=True) == expected

    def test_a_forbidden_childs_contract_fits_its_budget(self, builder: ContextBuilder) -> None:
        forbidden = _contract(builder, spawns_forbidden=True)
        assert len(forbidden.encode("utf-8")) <= _FORBIDDEN_CONTRACT_CEILING
        # The saving is at least the span's own lines, whatever the rest of the file holds.
        kept = _contract(builder, "kirocrew", "subagent:run-2", spawns_forbidden=False)
        span = sum(len(line.encode("utf-8")) for line in _span_lines())
        assert len(kept.encode("utf-8")) - len(forbidden.encode("utf-8")) >= span

    @pytest.mark.parametrize(
        ("text", "dropped"),
        [
            # A list item leaves no blank line, a paragraph leaves one.
            ("- a\n{{SUBAGENTS_BEGIN}}\n- x\n{{SUBAGENTS_END}}\n- b", "- a\n- b"),
            ("a\n\n{{SUBAGENTS_BEGIN}}\nx\n{{SUBAGENTS_END}}\n\nb", "a\n\nb"),
            ("- a\r\n{{SUBAGENTS_BEGIN}}\r\n- x\r\n{{SUBAGENTS_END}}\r\n- b", "- a\r\n- b"),
            # A marker without its partner goes alone, and its text stays.
            ("a\n{{SUBAGENTS_BEGIN}}\nb", "a\n\nb"),
            ("a\n{{SUBAGENTS_END}}\nb", "a\n\nb"),
        ],
    )
    def test_the_drop_keeps_the_text_around_it_whole(self, text: str, dropped: str) -> None:
        assert sections.subagent_section(text, conductor=False, forbidden=True) == dropped


class TestWhoKeepsIt:
    def test_a_child_that_may_spawn_keeps_the_span(self, builder: ContextBuilder) -> None:
        contract = _contract(builder, spawns_forbidden=False)
        for line in _span_lines():
            assert line in contract, line

    def test_the_conductor_keeps_its_delegation_rule(self, builder: ContextBuilder) -> None:
        told = _contract(builder, MATE_CONDUCTOR_AGENT, _OWN_THREAD, spawns_forbidden=True)
        assert "### Delegation" in told
        assert told == _contract(builder, MATE_CONDUCTOR_AGENT, _OWN_THREAD, spawns_forbidden=False)

    def test_a_custom_agents_own_prompt_keeps_its_span(
        self, builder: ContextBuilder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # KAS renders this prompt into the agent's wire definition without the
        # reading, so the block must keep matching what that definition holds.
        own = (
            f"Own persona.\n{sections.SUBAGENTS_BEGIN}\nOwn spawn rule.\n{sections.SUBAGENTS_END}\n"
        )
        monkeypatch.setattr(builder, "_load_agent_prompt", lambda *_a, **_k: own)
        told = _contract(builder, "own-agent", spawns_forbidden=True)
        assert "Own spawn rule." in told
        assert told == _contract(builder, "own-agent", "subagent:run-2", spawns_forbidden=False)


class TestAManagedFork:
    """A custom agent whose spec carries the managed contract runs Kiro Crew's own.

    KAS sends such a spec the managed stub and renders nothing live for it, so no
    held text carries the span, and an unnamed child of a fork (which runs on its
    parent's template) drops it as the default agent's child does.
    """

    @pytest.fixture(params=["stub", "pointer"])
    def fork(self, request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[str]:
        prompt = _NATIVE_PROMPT_STUB if request.param == "stub" else f"file://{_prompt_path()}"
        spec = tmp_path / "fork.json"
        spec.write_text(json.dumps({"name": "fork", "prompt": prompt}), encoding="utf-8")
        keys = (_CHILD, "subagent:run-2")
        for key in keys:
            pin_session_skill_spec(key, spec)
        yield "fork"
        for key in keys:
            pin_session_skill_spec(key, None)

    def test_a_forbidden_child_of_a_fork_drops_the_span(
        self, builder: ContextBuilder, fork: str
    ) -> None:
        told = _contract(builder, fork, spawns_forbidden=True)
        for line in _span_lines():
            assert line not in told, line
        assert _STARTS_AGENTS <= set(builder._session_unlisted_skills(_CHILD, fork))
        assert told == _contract(builder, spawns_forbidden=True)

    def test_a_forks_child_that_may_spawn_keeps_the_span(
        self, builder: ContextBuilder, fork: str
    ) -> None:
        kept = _contract(builder, fork, "subagent:run-2", spawns_forbidden=False)
        for line in _span_lines():
            assert line in kept, line


def _rows(text: str) -> set[str]:
    """The keys the skill index in *text* lists."""
    index = text.partition("## Available Skills")[2].partition("[End of skills]")[0]
    return set(re.findall(r"^- \*\*([\w/-]+)\*\*(?: \(.+?\))?: ", index, re.M))


class TestTheSkillIndex:
    """The rows of the skills that start agents go with the span, over every packaged skill."""

    @pytest.fixture
    def packaged(self, tmp_path: Path) -> None:
        for skill_md in sorted(_BUILTIN.rglob("SKILL.md")):
            dest = tmp_path / "skills" / skill_md.relative_to(_BUILTIN)
            dest.parent.mkdir(parents=True)
            shutil.copyfile(skill_md, dest)

    @pytest.fixture
    def indexed(self, packaged: None, builder: ContextBuilder) -> ContextBuilder:
        _settled(builder.skills)
        return builder

    @staticmethod
    def _index(builder: ContextBuilder, agent: str | None = None, key: str = _CHILD) -> set[str]:
        """The rows of the index assembled after that session's contract."""
        _required, text = inclusion.skill_parts(
            builder,
            globs=[],
            project=None,
            caps=ctx._resolve_caps(None),
            lazy_skills=True,
            agent=agent,
            session_key=key,
        )
        return _rows(text)

    def test_a_forbidden_child_lists_all_but_the_skills_that_start_agents(
        self, indexed: ContextBuilder
    ) -> None:
        _contract(indexed, spawns_forbidden=False)
        kept = self._index(indexed)
        _contract(indexed, spawns_forbidden=True)
        assert kept - self._index(indexed) == _STARTS_AGENTS
        # A later render without the reading (the owner takes the chat over) lists them again.
        _contract(indexed, spawns_forbidden=False)
        assert self._index(indexed) == kept

    def test_a_left_out_skill_is_still_found_and_read(self, indexed: ContextBuilder) -> None:
        _contract(indexed, spawns_forbidden=True)
        assert not _STARTS_AGENTS & self._index(indexed)
        report = indexed.skills.search_skills_report
        assert report("convene the council").matches[0]["key"] == "llm-council"
        assert _STARTS_AGENTS <= {row["key"] for row in report("", limit=200, browse=True).matches}
        for key in _STARTS_AGENTS:
            assert indexed.skills.read_scoped_skill(key), key

    def test_the_conductor_and_a_custom_agents_own_prompt_keep_the_rows(
        self, indexed: ContextBuilder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _contract(indexed, MATE_CONDUCTOR_AGENT, _OWN_THREAD, spawns_forbidden=True)
        assert _STARTS_AGENTS <= self._index(indexed, MATE_CONDUCTOR_AGENT, _OWN_THREAD)
        monkeypatch.setattr(indexed, "_load_agent_prompt", lambda *_a, **_k: "Own persona.")
        _contract(indexed, "own-agent", spawns_forbidden=True)
        assert _STARTS_AGENTS <= self._index(indexed, "own-agent")

    def test_the_built_message_carries_that_index(self, indexed: ContextBuilder) -> None:
        """The run's reading reaches the index at session start and after a compaction."""
        build = indexed.build_message
        start, _ = build("task", True, _CHILD, interactive=False, spawns_forbidden=True)
        again, _ = build(
            "next", False, _CHILD, interactive=False, needs_reinjection=True, spawns_forbidden=True
        )
        named, _ = build("task", True, "subagent:run-2", interactive=False)
        assert _rows(named) - _rows(start) == _STARTS_AGENTS
        assert _rows(again) == _rows(start)
        # Only a search finds a skill with no row, so the child's contract asks for one.
        assert "`skill_search` the installed set before concluding no skill" in start


def _agent_block(message: str) -> str:
    match = re.search(r"\[AGENT SYSTEM PROMPT\]\n(.*?)\n\[END AGENT SYSTEM PROMPT\]", message, re.S)
    assert match, "no [AGENT SYSTEM PROMPT] block"
    return match.group(1)


def test_a_post_compaction_contract_matches_the_session_start_one(builder: ContextBuilder) -> None:
    """Unit level: ``run_turn`` arms no re-injection today, and the two renders agree if one does."""
    start, _ = builder.build_message("task", True, _CHILD, interactive=False, spawns_forbidden=True)
    again, _ = builder.build_message(
        "next", False, _CHILD, interactive=False, needs_reinjection=True, spawns_forbidden=True
    )
    assert _agent_block(again) == _agent_block(start)
    assert _span_lines()[0] not in _agent_block(start)


def _stream(*_a: object, **_k: object):
    async def _gen():
        yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text="done", runtime_global=False)
        yield SimpleNamespace(kind=EVENT_COMPLETE, stop_reason="end_turn", runtime_global=False)

    return _gen()


def _mock_sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    provider = AsyncMock()
    provider.start = AsyncMock()
    provider.shutdown = AsyncMock()
    provider.context_usage_pct = lambda: 0.0
    provider.stream = MagicMock(side_effect=_stream)
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.record_success = MagicMock()
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.get_approval_policy = MagicMock(return_value="auto")
    sessions.has_session = MagicMock(return_value=True)
    return sessions


async def _child_build_call(**spawn_kwargs: object) -> tuple[tuple, dict]:
    """Spawn one sub-agent and return the ``build_message`` call it made."""
    builder = MagicMock()
    builder.build_message = MagicMock(return_value=("built_message", None))
    builder.hooks.on_tool_call = MagicMock()
    builder.hooks.auto_approve_subagent_spawn = True
    builder.hooks.auto_approve_subagent_tools = False
    mgr = SubagentManager(sessions=_mock_sessions(), ctx_builder=builder)
    mgr._should_use_session_sharing = MagicMock(return_value=False)  # type: ignore[method-assign]
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("pick the better of two designs", **spawn_kwargs)
        assert info is not None
        await asyncio.wait_for(mgr._tasks[info.id], _RUN_CEILING)
    assert builder.build_message.called, "build_message was never reached"
    call = builder.build_message.call_args
    return call.args, call.kwargs


class TestTheRunPassesThePrefixReading:
    @pytest.mark.asyncio
    async def test_a_run_that_names_no_agent_is_built_forbidden(self) -> None:
        args, kwargs = await _child_build_call()
        assert _SYSTEM_PREFIX in args[0]
        assert kwargs["spawns_forbidden"] is True

    @pytest.mark.asyncio
    async def test_a_named_run_may_spawn(self) -> None:
        args, kwargs = await _child_build_call(agent="kirocrew", _agent_prevalidated=True)
        assert _SYSTEM_PREFIX not in args[0]
        assert kwargs["spawns_forbidden"] is False
