"""The ``code-review`` skill keeps the rules that make its review read-only and its findings proven.

The skill is text an agent follows, so each rule that gates spending, keeps the
review from publishing anything, or makes a finding prove itself is pinned here by
one assertion naming the rule. No model is called, no git runs and nothing is
fetched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.metrics.feature_usage import BUILTIN_SKILL_IDS
from kiro_crew.skills import _SHORT_DESC_CHARS, SkillsLoader
from kiro_crew.skills_body_reads import SKILL_READ_CAPACITY, kas_read_capacity
from kiro_crew.trigger_match import MIN_TRIGGER_OVERLAP, trigger_score, words_of

SKILL = Path(kiro_crew.__file__).resolve().parent / "builtin_skills" / "code-review" / "SKILL.md"
LENSES = ("correctness", "security", "tests", "project-rules")


def _text() -> str:
    assert SKILL.is_file(), "the code-review skill is not packaged"
    return SKILL.read_text(encoding="utf-8")


def _front() -> dict:
    _text()
    return SkillsLoader._parse_frontmatter(SKILL)


def _flat_body() -> str:
    """The body below the frontmatter, lowercased on single spaces, so a rule
    copied into the description cannot stand in for the rule the steps carry."""
    return " ".join(SkillsLoader.strip_frontmatter(_text()).lower().split())


def _section(start: str, end: str) -> str:
    body = _flat_body()
    head = body.index(start)
    return body[head : body.index(end, head)]


def test_front_matter_names_the_skill_and_stays_off_the_auto_inject_path() -> None:
    front = _front()
    assert front["name"] == "code-review"
    assert front["triggers"], "a skill with no triggers is found only by name"
    assert front["inject_on_trigger"] == "false", "a skill that spends credits is never injected"


def test_index_line_carries_the_routing_sentence() -> None:
    desc = " ".join(_front()["description"].split())
    assert desc.startswith("Use when the person asks to review a diff")
    assert len(desc) <= _SHORT_DESC_CHARS, "the routing sentence must fit the index line"
    assert SkillsLoader._short_desc(desc) == desc


def test_the_body_fits_one_read() -> None:
    size = len(_text().encode("utf-8"))
    assert size < kas_read_capacity("code-review", SKILL_READ_CAPACITY)


def test_the_skill_load_is_counted_under_its_own_name() -> None:
    assert "code-review" in BUILTIN_SKILL_IDS


@pytest.mark.parametrize(
    ("needle", "rule"),
    [
        ("`spawn_run`", "fans out through spawn_run"),
        ("never paste the diff into a task", "passes the change by id, not inline"),
        ("typed yes", "waits for a typed yes before spending"),
        ("at most fourteen sub-agents", "states the sub-agent count before it starts"),
        ("`resource_status`", "checks the host before it spends"),
        ("a trigger and an outcome", "defines a finding as a defect, not a taste"),
        ("file, line, trigger, outcome, evidence", "fixes the shape of a finding"),
        ("## step 4: the reproduce pass", "runs a reproduce pass"),
        ("a fresh sub-agent gets only the finding", "reproduces each finding in a fresh agent"),
        ("never gets the lens's reasoning", "keeps the lens's reasoning from the reproducer"),
        ('"dropped: <why>"', "drops a finding it cannot show"),
        ("never soften a finding to keep it", "never softens a finding"),
        ("stays out of the ranked list", "keeps an unchecked finding out of the list"),
        ("never posts a review or a comment", "never posts"),
        ("never pushes", "never pushes"),
        ("never edits a file", "never edits"),
        ("never approves or merges", "never approves"),
        ("publishing the findings stays the person's step", "leaves publishing to the person"),
        ("nothing was posted", "ends by saying nothing was posted"),
    ],
)
def test_the_body_keeps_the_rule(needle: str, rule: str) -> None:
    assert needle in _flat_body(), f"the code-review skill no longer says it {rule}"


@pytest.mark.parametrize("lens", LENSES)
def test_each_lens_is_a_task_of_the_one_lens_batch(lens: str) -> None:
    batch = _section("## step 2", "## step 3")
    assert "one `spawn_run` call" in batch
    assert f"`{lens}`" in batch, f"the {lens} lens is not a labelled task of the batch"
    assert f"**{lens}**:" in batch, f"the {lens} lens has no task text"


@pytest.mark.parametrize(
    "command",
    ["git push", "git commit", "git checkout", "git stash", "git reset", "gh pr review", "gh api"],
)
def test_the_body_never_names_a_command_it_must_not_run(command: str) -> None:
    assert command not in _text(), f"the skill names {command!r}, which it must never run"


@pytest.mark.parametrize(
    "text",
    ["code review this diff", "do a code review of my changes", "code review this pull request"],
)
def test_a_request_for_the_skill_selects_it(text: str) -> None:
    score, negated = trigger_score(_front()["triggers"], words_of(text))
    assert not negated
    assert score >= MIN_TRIGGER_OVERLAP, f"{text!r} scored {score}"


def test_every_trigger_needs_the_word_code() -> None:
    """A phrase fires on 70% of its words, so each one must fail without ``code``."""
    for phrase in _front()["triggers"].split(","):
        words = phrase.split()
        assert "code" in words, f"{phrase!r} fires on prose about any review"
        rest = " ".join(w for w in words if w != "code")
        score, _negated = trigger_score(phrase, words_of(rest))
        assert score < MIN_TRIGGER_OVERLAP, f"{phrase!r} fires without the word code"


@pytest.mark.parametrize(("start", "end"), [("## step 2", "## step 3"), ("## step 4", "## step 5")])
def test_each_batch_withholds_memory_and_lessons(start: str, end: str) -> None:
    batch = _section(start, end)
    assert "`include_memory`" in batch and "`include_lessons`" in batch
    assert "are both `false`" in batch, f"{start} lets a sub-agent inherit memory or lessons"


_LIMITS = (
    "post no review or comment, approve and merge nothing, and edit, create, commit and "
    "push nothing"
)


@pytest.mark.parametrize(
    ("start", "end"), [("shared brief, filled in", "lens texts"), ("## step 4", "## step 5")]
)
def test_each_brief_forbids_every_write(start: str, end: str) -> None:
    brief = _section(start, end).replace(" > ", " ")
    assert _LIMITS in brief, f"the brief after {start!r} allows a write"


@pytest.mark.parametrize(
    ("needle", "rule"),
    [
        ("posture `critical`: stop", "stops on critical"),
        ("contains `blocked:`", "reads the spawn floor"),
        ("say the review would wait in the queue", "says a blocked start waits"),
        ("ask whether to start it now or later", "asks before a blocked start"),
        ("posture `tight`: run the lenses as two `spawn_run` calls", "splits the wave on tight"),
        ("the reproducers two at a time", "splits the reproducers on tight"),
    ],
)
def test_step_1_reads_every_resource_state(needle: str, rule: str) -> None:
    assert needle in _section("## step 1", "## step 2"), f"step 1 no longer {rule}"
