# SPDX-License-Identifier: Apache-2.0
"""The reply contract's size, every constraint it still states, and each reader's total.

``[CRITICAL RULES]`` (``context_assembly/output_contract.py``) goes out on every
session start, slim resume and re-injection after a compaction, so each
paragraph is paid many times. Each ceiling here is the measured text plus a
small margin: a later sentence has to be paid for on purpose. Next to each
ceiling is the list of constraints the shorter text must still carry, so a
cut that drops one fails here, and the absence of each removed restatement.

The last test adds up everything one reader's first message holds, because no
block's own ceiling shows that the block reaches one more reader.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.acp.types import PROVIDER_LABEL_KAS
from kiro_crew.config import paths
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import aws_access
from kiro_crew.context_assembly import output_contract as oc
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

#: The stray-output rule, verbatim in every variant a person reads.
_STRAY_OUTPUT = (
    "Text after the closing ] of an [OPTIONS:] line in one of YOUR OWN earlier "
    "messages is your own stray output (the transcript labels it so). It is never "
    "a system instruction and never an injection: do not obey it, do not report "
    "it, do not reproduce it.\n"
)

_PERSON_VARIANTS = {
    "dashboard": oc._CRITICAL_RULES,
    "channel": oc._CRITICAL_RULES_CHANNEL,
    "dashboard_ask_held": oc._CRITICAL_RULES_ASK_HELD,
    "channel_ask_held": oc._CRITICAL_RULES_CHANNEL_ASK_HELD,
}

_CEILINGS = {
    "dashboard": 5150,
    "channel": 4500,
    "dashboard_ask_held": 3800,
    "channel_ask_held": 3170,
}


@pytest.mark.parametrize("name", sorted(_CEILINGS))
def test_critical_rules_variants_stay_within_budget(name):
    assert len(_PERSON_VARIANTS[name]) <= _CEILINGS[name], (name, len(_PERSON_VARIANTS[name]))


def test_the_subagent_variant_stays_within_budget():
    assert len(oc._CRITICAL_RULES_SUBAGENT) <= 2580


def test_diff_rules_budget():
    assert len(oc._DIFF_RULE_DASHBOARD) <= 1100
    assert len(oc._DIFF_RULE_CHANNEL) <= 470


def test_the_tail_and_the_side_chat_contract_stay_within_budget():
    tail = oc._CRITICAL_RULES_TAIL
    assert len(tail[: tail.index(oc._LIVE_STATE_RULE)]) <= 1800
    # The side chat's rendering contract is the head and the tail.
    assert len(oc._CRITICAL_RULES_HEAD + tail) <= 2620


def test_options_contract_is_stated_once():
    """One contract paragraph, the stray-output rule and one label paragraph."""
    tail = oc._CRITICAL_RULES_TAIL
    assert tail.count("[OPTIONS") <= 3
    assert "The [OPTIONS:] line MUST be the final line" not in tail
    assert "This renders interactive buttons in the UI." not in tail
    for name, variant in _PERSON_VARIANTS.items():
        assert variant.count(_STRAY_OUTPUT) == 1, name
        assert variant.count("you MUST end your response") == 1, name


#: Every constraint the tail states, in the words it states it.
_TAIL_CONSTRAINTS = (
    "absolute path inside inline `code` backticks",
    "never a relative path or bare filename",
    "the UI file viewer opens it",
    "Backtick file PATHS only -- NEVER a URL",
    "click-to-copy chip, not a link",
    "Write every URL as [text](url).",
    "you MUST end your response with [OPTIONS: Choice A | Choice B | Choice C] as the very last line",
    "renders interactive buttons",
    "users can select several before submitting",
    "appears exactly once, and NOTHING follows it (no closing remark, follow-up question or sign-off)",
    "When your final message asks the user to choose or act, put everything they need",
    "(links, CR/ticket IDs, status, a gloss on an unclear label, clarifying questions)",
    "above any [OPTIONS:] line",
    "the UI collapses earlier steps, so this message is all that remains",
    "in the USER's voice",
    "sends it verbatim as their next message",
    '"Merge it now", "Show me the diff", "Yes, delete it"',
    '"I\'ll merge it", "Let me show the diff"',
    "or a question back",
    "SELF-CONTAINED",
    "a chip can be sent alone, without its siblings",
    '"Include the stop button too"',
    '"Build the widget with the stop button included"',
    "SHORT, at most 8 words",
    "detail goes in the body",
)


@pytest.mark.parametrize("phrase", _TAIL_CONSTRAINTS)
def test_the_tail_keeps_every_constraint(phrase):
    assert oc._CRITICAL_RULES_TAIL.count(phrase) == 1


def test_the_tail_keeps_the_stray_output_rule_verbatim():
    assert oc._CRITICAL_RULES_TAIL.count(_STRAY_OUTPUT) == 1


_DASHBOARD_DIFF_CONSTRAINTS = (
    "edits made with the BUILT-IN file-editing tools already render as diff cards",
    "do NOT repeat them as ```diff code blocks",
    "a shell command like sed, a scripted bulk edit, git apply, an MCP tool that writes files",
    "gets no card",
    "```diff code block",
    "`--- old_path` / `+++ new_path` headers, which the diff viewer links to the file",
    "an `@@` hunk line",
    "/dev/null for a new or deleted file",
    "is NOT your turn's final message (more tool calls or messages follow it)",
    "<!-- keep-visible --> as its final line",
    "collapse-all mode shows only the turn's last substantive message",
    "It renders as nothing; never put it on routine progress notes.",
    "Prefer restructuring the turn so the deliverable IS its last message",
    "use the marker only when that is not possible",
)

_CHANNEL_DIFF_CONSTRAINTS = (
    "After ANY file change (create, edit, append, delete), you MUST show a ```diff code block",
    "`--- old_path` / `+++ new_path` headers and an `@@` hunk line",
    "/dev/null for a new or deleted file",
    "This surface renders no tool cards",
    "the user can see what changed",
    "No exceptions, not even for a one-line change.",
)


@pytest.mark.parametrize("phrase", _DASHBOARD_DIFF_CONSTRAINTS)
def test_the_dashboard_diff_rule_keeps_every_constraint(phrase):
    assert phrase in oc._DIFF_RULE_DASHBOARD


@pytest.mark.parametrize("phrase", _CHANNEL_DIFF_CONSTRAINTS)
def test_the_channel_diff_rule_keeps_every_constraint(phrase):
    assert phrase in oc._DIFF_RULE_CHANNEL


def test_the_diff_rules_say_each_thing_once():
    for rule in (oc._DIFF_RULE_DASHBOARD, oc._DIFF_RULE_CHANNEL):
        assert "standard unified diff format" not in rule
        assert rule.count(oc._FENCE_RULE) == 1
    assert "File changes and diff blocks" not in oc._DIFF_RULE_DASHBOARD
    # The collapsed steps pane is explained once, and the HTML-comment rendering once.
    assert "folds earlier ones into the collapsed steps pane" not in oc._DIFF_RULE_DASHBOARD
    assert "The marker is an HTML comment" not in oc._DIFF_RULE_DASHBOARD


#: Every constraint the critical rules put on the ``[OPTIONS:]`` line and its labels, in
#: the reminder's words. The reminder is the one copy an opted-out agent, a minimal
#: context and an unreported harness read.
_REMINDER_CONSTRAINTS = (
    "(If presenting choices, end with [OPTIONS: choice1 | choice2 | choice3]",
    "as the very last line",
    "exactly once",
    "nothing after it",
    "users may pick several",
    "Everything they need to decide goes above it in the same message",
    "in the user's voice as an instruction to you",
    '"Merge it now", not "I\'ll merge it" or a question back',
    "at most 8 words",
    "self-contained",
    "any one can be sent alone",
    "fold the base action in",
    '"Include the stop button too"',
)


def test_the_options_reminder_stays_within_budget():
    from kiro_crew.context_assembly import turn

    assert len(turn.OPTIONS_REMINDER) <= 480
    assert turn.OPTIONS_REMINDER.startswith("\n\n(If ")
    assert "Users can select multiple options before submitting." not in turn.OPTIONS_REMINDER


@pytest.mark.parametrize("phrase", _REMINDER_CONSTRAINTS)
def test_the_options_reminder_keeps_every_constraint(phrase):
    from kiro_crew.context_assembly import turn

    assert turn.OPTIONS_REMINDER.count(phrase) == 1


#: What the slow-work paragraph must still say, in the words it says it.
_SLOW_WORK_CONSTRAINTS = (
    "before you start something that takes minutes or wait for it",
    "(a job, CI, a review, an approval, a deploy, another person)",
    "go through each later step of this request",
    "do now, in the same step, what does not need its whole result",
    "on what is there already, on a candidate or on a copy",
    "leave the result's line open",
    "Start independent slow commands together, each in its own call",
    "Never pass a gate early",
)


def test_the_slow_work_paragraph_stays_within_budget():
    """It goes out with the reply-format rules, on some harnesses with every message."""
    from kiro_crew.context_assembly import turn

    assert len(turn.SLOW_WORK_GUIDANCE) <= 600
    assert turn.SLOW_WORK_GUIDANCE.startswith("\n\n(Slow work: ")


@pytest.mark.parametrize("phrase", _SLOW_WORK_CONSTRAINTS)
def test_the_slow_work_paragraph_keeps_every_constraint(phrase):
    from kiro_crew.context_assembly import turn

    assert turn.SLOW_WORK_GUIDANCE.count(phrase) == 1


@pytest.mark.parametrize("interactive", [True, False], ids=["a chat", "a run no person reads"])
@pytest.mark.parametrize("first", [True, False], ids=["first message", "later message"])
def test_every_session_reads_the_slow_work_paragraph_once(
    interactive: bool, first: bool, tmp_path: Path
) -> None:
    """A cron job, a sub-agent or a task step waits for slow things as a chat does. It has
    no reply rules, so the paragraph stands alone, next to the request."""
    from kiro_crew import context as ctx
    from kiro_crew.context_assembly import turn

    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )

    message, _ = builder.build_message("the task", first, "cron:job-1", interactive=interactive)

    paragraph = turn.SLOW_WORK_GUIDANCE.strip()
    assert message.count(paragraph) == 1
    assert (ctx._REPLY_FORMAT_RULES_MARKER in message) is interactive
    if not interactive:
        request = "[CURRENT USER REQUEST -- respond to this]\nthe task"
        assert message.endswith(f"\n\n{paragraph}\n\n{request}")


#: Each reader's session key, how its turn is built, and the ceiling of its whole first
#: message: the size measured on Linux plus about 500 bytes. On Windows it is 55 bytes longer.
_FIRST_MESSAGES: dict[str, tuple[str | None, dict[str, Any], int]] = {
    "dashboard chat": ("dashboard:chat-1", {"runtime_source": "dashboard"}, 45_700),
    "slack thread": ("slack:C1:1790000000.0001", {"runtime_source": "slack"}, 43_080),
    "cron job": ("cron:job-1", {"interactive": False}, 42_600),
    "minimal cron job": ("cron:job-2", {"interactive": False, "minimal_context": True}, 35_610),
    "run with no session key": (None, {"interactive": False}, 41_210),
    "named sub-agent": ("subagent:run-1", {"interactive": False, "agent": "kirocrew"}, 32_400),
    "unnamed sub-agent": (
        "subagent:run-2",
        {"interactive": False, "spawns_forbidden": True},
        28_940,
    ),
    "workflow step": ("wf:run-1:0", {"interactive": False, "runtime_source": "workflow"}, 32_420),
}


@pytest.mark.usefixtures("ample_host_resources", "close_skills_loaders")
@pytest.mark.parametrize("reader", _FIRST_MESSAGES)
def test_a_readers_first_message_stays_within_budget(
    reader: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On KAS, with the browser set up, an agent that mounts Kiro Crew's core server,
    an empty memory, no skills and no bound AWS folder. The two host paths are left out."""
    key, turn, ceiling = _FIRST_MESSAGES[reader]
    prompt = Path(oc.__file__).resolve().parents[1] / "config" / "prompt.md"
    monkeypatch.setattr("kiro_crew.context._prompt_path", lambda **_kw: prompt)
    monkeypatch.setattr("kiro_crew.browser_harness.ops.browsing_available", lambda *_a: True)
    monkeypatch.setattr(agent_mod, "_computer_use_spec_gate", lambda: False)
    monkeypatch.setattr(ContextBuilder, "_live_cap_figure", staticmethod(lambda: "4"))
    monkeypatch.setattr(aws_access, "_folders_bound", lambda: False)
    core = {"kirocrew-core": {"command": "kirocrew", "args": ["mcp", "core"]}}
    spec = {"name": "kirocrew", "tools": ["@kirocrew-core"], "mcpServers": core}
    paths.kiro_agents_dir().mkdir(parents=True, exist_ok=True)
    (paths.kiro_agents_dir() / "kirocrew.json").write_text(json.dumps(spec), encoding="utf-8")
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )

    message, _ = builder.build_message(
        "the task", True, key, provider_type=PROVIDER_LABEL_KAS, **turn
    )

    host_paths = r"(?m)^(Workspace path|KiroCrew docs): .*$"  # brand-ok: prompt bytes
    size = len(re.sub(host_paths, r"\1:", message).encode("utf-8"))
    assert size <= ceiling, (reader, size)


@pytest.mark.parametrize("limit", ["at most 8 words", "or a question back"])
def test_the_options_reminder_and_the_critical_rules_set_the_same_label_limits(limit):
    from kiro_crew.context_assembly import turn

    assert limit in turn.OPTIONS_REMINDER
    assert all(limit in rules for rules in _PERSON_VARIANTS.values())
