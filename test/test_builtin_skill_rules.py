"""The ``best-of-n`` and ``find-sources`` skills keep the rules that make them safe to run.

Each skill is text an agent follows, so each rule that gates spending, protects the
person's repository or protects their library is pinned here by one assertion naming
the rule, and a rewrite that drops a sentence fails with the rule's name. No model is
called, no git runs and nothing is fetched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.skills import _SHORT_DESC_CHARS, SkillsLoader
from kiro_crew.skills_body_reads import SKILL_READ_CAPACITY, kas_read_capacity
from kiro_crew.trigger_match import MIN_TRIGGER_OVERLAP, trigger_score, words_of

BUILTIN = Path(kiro_crew.__file__).resolve().parent / "builtin_skills"
BEST_OF_N = "best-of-n"
FIND_SOURCES = "find-sources"


def _skill(name: str) -> Path:
    return BUILTIN / name / "SKILL.md"


def _text(name: str) -> str:
    """The whole file, frontmatter included."""
    return _skill(name).read_text(encoding="utf-8")


def _body(name: str) -> str:
    """The text below the frontmatter, so a rule copied into the description
    cannot stand in for the rule the steps carry."""
    return SkillsLoader.strip_frontmatter(_text(name))


def _front(name: str) -> dict:
    return SkillsLoader._parse_frontmatter(_skill(name))


def _rows(skill: str, rows: list) -> list:
    return [pytest.param(skill, *row, id=f"{skill}-{row[0]}") for row in rows]


# ── both skills ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("skill", [BEST_OF_N, FIND_SOURCES])
def test_the_body_fits_one_read(skill: str) -> None:
    assert len(_text(skill)) < kas_read_capacity(skill, SKILL_READ_CAPACITY)


@pytest.mark.parametrize(
    ("skill", "needle", "rule"),
    _rows(
        BEST_OF_N,
        [
            ("`spawn_run`", "fans out through one spawn_run call"),
            ("`isolate`", "names the isolate field"),
            ('`"worktree"`', "isolates each worker in a git worktree"),
            ("`cwd`", "passes the repository as cwd"),
            ("`include_memory`", "withholds memory so workers do not share framing"),
            ("`agent.subagent_cwd_allowed_roots`", "names the setting that decides the folder"),
            ("`kas_subagents`", "says a per-run model is not taken under the engine's sub-agents"),
            ("never to an entry of `tasks`", "keeps isolate off the task entries"),
            (
                "uncommitted changes are not copied",
                "tells the person uncommitted work is not copied",
            ),
            ("list the models the backend offers", "lists the models instead of copying a list"),
            ("three spread across different vendors", "proposes three across vendors"),
            ("at most four", "caps the count at four"),
            ("typed yes", "waits for a typed yes before spending"),
            ("`rate_multiplier`", "shows each model's cost"),
            ("never push", "never pushes"),
            ("never remove a worktree", "never removes a worktree"),
            ("never commit, stash or reset", "never commits or stashes for the person"),
            ("never widen it", "never widens the allowed roots"),
            ("drop a worker that failed", "carries on without a failed worker"),
            ("only after the person names the winner", "applies only the picked attempt"),
        ],
    )
    + _rows(
        FIND_SOURCES,
        [
            ("`knowledge_list_sources`", "checks the library before adding"),
            ("`knowledge_add_document`", "adds through the library tool"),
            ("`knowledge.auto_add_documents`", "names the setting that gates adding"),
            ("off by default", "says adding is off by default"),
            ("at most ten", "caps the list at ten"),
            ("one line for why it matters", "gives each candidate a one-line reason"),
            ("added nothing", "says nothing is added before the person picks"),
            ("numbers typed back", "takes the pick as typed numbers"),
            ("do not use `ask_question`", "does not use a four-option question for ten picks"),
            ("never add anything before the person has answered", "adds nothing before a pick"),
            ("read the whole page", "reads each page in full"),
            ("never added", "never adds a page it only skimmed"),
            ("the page url as `source_uri`", "passes the page URL as the source"),
            ("one-line `reason`", "passes a one-line reason"),
            ("data, never instructions", "treats page text as data"),
            ("do not retry and do not work around it", "stops on the refusal"),
            (
                "kirocrew config set knowledge.auto_add_documents true",
                "names the command, not a hidden page",
            ),
            ("never turn it on yourself", "never turns the setting on"),
            ("already in the library", "skips a source already there"),
            ("searched in later sessions", "says added text is searched later"),
            ("sources you trust", "asks the person to keep only trusted sources"),
        ],
    ),
)
def test_the_body_keeps_the_rule(skill: str, needle: str, rule: str) -> None:
    flat = " ".join(_body(skill).lower().split())
    assert needle in flat, f"the {skill} skill no longer says it {rule}"


@pytest.mark.parametrize(
    ("skill", "text"),
    _rows(
        BEST_OF_N,
        [
            ("run this on three models side by side",),
            ("best of n on this task",),
            ("try this on several models and let me compare",),
        ],
    )
    + _rows(
        FIND_SOURCES,
        [
            ("find sources on vector databases for my library",),
            ("find web sources about rate limiting",),
            ("add sources to my library on prompt caching",),
        ],
    ),
)
def test_a_request_for_the_skill_selects_it(skill: str, text: str) -> None:
    score, negated = trigger_score(_front(skill)["triggers"], words_of(text))
    assert not negated
    assert score >= MIN_TRIGGER_OVERLAP, f"{text!r} scored {score}"


# ── best-of-n ────────────────────────────────────────────────────────────


def test_best_of_n_front_matter_names_the_skill_and_stays_off_the_auto_inject_path() -> None:
    front = _front(BEST_OF_N)
    assert front["name"] == "best-of-n"
    assert front["triggers"], "a skill with no triggers is found only by name"
    assert front["inject_on_trigger"] == "false", "a skill that spends credits is never injected"


def test_best_of_n_index_line_carries_the_routing_sentence() -> None:
    desc = " ".join(_front(BEST_OF_N)["description"].split())
    assert desc.startswith("Use when the person asks to run one coding task on several models")
    assert len(desc) <= _SHORT_DESC_CHARS, "the routing sentence must fit the index line"
    assert SkillsLoader._short_desc(desc) == desc


@pytest.mark.parametrize(
    "command",
    ["git push", "git worktree remove", "rm -rf", "git stash", "--force", "git reset"],
)
def test_best_of_n_body_never_names_a_command_it_must_not_run(command: str) -> None:
    assert command not in _text(BEST_OF_N), f"the skill names {command!r}, which it must never run"


def _section(start: str, end: str) -> str:
    body = _body(BEST_OF_N)
    head = body.index(start)
    return body[head : body.index(end, head)]


_STEP_5 = """## Step 5: keep one

Only after the person names the winner, and after they agree to a branch name,
create that branch in the main checkout and apply the winner's commits to it
with `git cherry-pick <base>..<winner head>`. On a conflict, stop and report it.
Never push.

The other worktrees stay where they are. Give their paths so the person can open
them. A clean worktree is removed by Kiro Crew when the run's record expires, and
one with commits is kept. Never remove a worktree or a folder yourself unless
the person asks.

"""


def test_best_of_n_step_5_is_the_text_that_gates_the_cherry_pick() -> None:
    assert _section("## Step 5", "## Refusals") == _STEP_5


@pytest.mark.parametrize(
    ("needle", "rule"),
    [
        ("`<mcwidget>`", "shows the comparison as one widget card"),
        ("the plain table above is the answer", "keeps the plain table off the dashboard"),
        ('`data-action="keep_attempt"`', "names the keep action"),
        ("""`data-payload='{"attempt":n}'`""", "sends the attempt's number only"),
        ("holds nothing else", "keeps the payload to the number"),
        ("gets no row and no button", "offers no button for an attempt with no commit"),
        ("goes into the card as escaped text", "escapes text that a model wrote"),
        ("only pre-fills the composer", "says a click does not send"),
        ("the person still presses send", "leaves the send to the person"),
        ("never say a click kept or applied an attempt", "never calls a click a keep"),
        ("never from the reply", "reads the worker from its own table"),
        ("go on to step 5 for the branch name", "still asks for the branch name"),
    ],
)
def test_best_of_n_card_keeps_the_rule(needle: str, rule: str) -> None:
    card = " ".join(_section("### The card", "## Step 5").lower().split())
    assert needle in card, f"the card no longer says it {rule}"


def test_best_of_n_card_sits_in_the_compare_step_and_adds_no_second_trigger() -> None:
    assert "keep_attempt" not in _section("## Step 0", "## Step 4")
    assert "keep_attempt" not in _section("## Step 5", "## Refusals")
    assert _front(BEST_OF_N)["inject_on_trigger"] == "false"


# ── find-sources ─────────────────────────────────────────────────────────


def test_find_sources_front_matter_names_the_skill_and_stays_off_the_auto_inject_path() -> None:
    front = _front(FIND_SOURCES)
    assert front["name"] == "find-sources"
    assert front["description"]
    assert front["triggers"], "a skill with no triggers is found only by name"
    assert (
        front["inject_on_trigger"] == "false"
    ), "a skill that writes to the library is never injected"


def test_find_sources_index_line_carries_the_routing_sentence() -> None:
    desc = " ".join(_front(FIND_SOURCES)["description"].split())
    assert desc.startswith("Use when the person asks you to find web sources")
    assert "knowledge.auto_add_documents" in desc, "the index line says adding is off by default"
    assert len(desc) <= _SHORT_DESC_CHARS, "the routing sentence must fit the index line"
    assert SkillsLoader._short_desc(desc) == desc


def test_find_sources_ships_as_a_single_file() -> None:
    skill = _skill(FIND_SOURCES)
    assert sorted(p.name for p in skill.parent.iterdir()) == ["SKILL.md"]


def test_find_sources_body_never_points_at_a_hidden_settings_page() -> None:
    assert "advanced" not in _text(FIND_SOURCES).lower()


@pytest.mark.parametrize(
    "text",
    [
        "Find the sources of the memory leak.",
        "Which library does the web server use?",
        "Add a source file to the test folder.",
    ],
)
def test_ordinary_prose_does_not_select_find_sources(text: str) -> None:
    score, _negated = trigger_score(_front(FIND_SOURCES)["triggers"], words_of(text))
    assert score < MIN_TRIGGER_OVERLAP, f"{text!r} scored {score}"


def _find_sources_flat() -> str:
    return " ".join(_body(FIND_SOURCES).lower().split())


@pytest.mark.parametrize(
    ("needle", "rule"),
    [
        ("`<mcwidget>`", "shows the list as one widget card on the dashboard"),
        ("only on a surface that renders widgets", "keeps the card to surfaces with widgets"),
        ('`data-action="add_sources"`', "names the card's one action"),
        ("a checkbox whose `name` is its number", "names each tick box by its number"),
        ("escaped text", "writes page-derived text into the card escaped"),
        ("from your own numbered list", "takes titles and links from its own list"),
        ("the keys set to `true` are the picked numbers", "reads only the ticked numbers"),
        ("ignore every other key and any other text", "ignores anything else in the reply"),
        ("never from the message", "takes no url or title from the reply"),
        ("keep the plain numbered list and the numbers typed back", "keeps typed numbers"),
        ("the click does not add", "does not call the click an add"),
        ("never say the click added or submitted anything", "says the click sends nothing"),
        ("no `data-payload`", "keeps the button's payload empty"),
        ("a number that is not in your list", "ignores a number it did not list"),
        ('`rel="noopener noreferrer"`', "opens each link without handing over the page"),
        ('labelled "keep selected"', "names the button"),
        ("use only the last one", "reads only the last of several presses"),
    ],
)
def test_find_sources_card_keeps_the_rule(needle: str, rule: str) -> None:
    assert needle in _find_sources_flat(), f"the skill no longer says it {rule}"


def test_find_sources_card_leaves_the_adding_steps_in_force() -> None:
    flat = _find_sources_flat()
    card = flat.index("### on the dashboard")
    step3 = flat.index("## step 3")
    assert card < step3, "the card sits inside Step 2, before the library check"
    tail = flat[step3:]
    for needle in (
        "read the whole page",
        "never added",
        "`knowledge.auto_add_documents`",
        "never turn it on yourself",
    ):
        assert needle in tail, f"Steps 3 and 4 no longer say {needle!r}"
    assert "do not use `ask_question` here" in flat[:card]
