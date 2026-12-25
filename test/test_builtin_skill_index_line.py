"""Guard: a packaged skill's "when to load" sentence must survive the index cut.

The session-start ``## Available Skills`` block shows each on-demand skill as one
line: its name plus ``SkillsLoader._short_desc(description)``, which truncates
the description at ``_SHORT_DESC_CHARS``. Per-message trigger matching is off
by default (``skills.max_triggered = 0``), so that one line is the ONLY thing
telling an agent whether to ``cat`` the skill. A description that spends its
first 300 characters on what the skill does and puts "use when ..." / "load
this whenever ..." after the cut ships a routing rule no agent ever reads.

This happened to ``kirocrew-prepare-pr``: its "FULL LOOP IS THE DEFAULT: load this
whenever a task will open or update a PR" sentence started at character 339,
so a worker that opened a PR saw a feature summary and never loaded the loop
that answers reviewer CONCERNS. Five other packaged skills had the same shape.

These tests fail if a packaged skill's first routing directive lands past the
cut again.

The cut is what the index can show, not what a description should spend: every
whole-catalog session start and compaction re-injection pays for each packaged
line again. A packaged description is held to ``_SHIPPED_DESC_TARGET``: when to
load the skill and what it is, with the mechanics left to the body the agent
reads once it loads the skill.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from skills_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _close_skills_loaders,
    _isolate_extra_paths,
    _settled,
)

import kiro_crew
from kiro_crew.config.loader import KiroCrewConfig, SkillsConfig
from kiro_crew.memory_recall import recall_terms
from kiro_crew.skills import _SHORT_DESC_CHARS, SkillsLoader

PKG = Path(kiro_crew.__file__).resolve().parent
BUILTIN = PKG / "builtin_skills"
# The other packaged skills that reach the same index: the deploy layer's own
# copies (``skills_selection._packaged_skill_names``) and the skills an enabled
# built-in app links into the skills dir. Keyed with a prefix so a name never
# collides with a builtin one.
OTHER_ROOTS = {"deploy": PKG / "deploy" / "skills"} | {
    f"apps/{app.parent.name}": app for app in sorted((PKG / "apps" / "builtins").glob("*/skills"))
}

# Shrink-only: packaged descriptions longer than the index cut on main today,
# with the length each one may not grow past. Trimming one under the cut means
# deleting its row.
OVER_THE_CUT_BASELINE = {
    "apps/auto_improvement/ai-discover": 364,
    "apps/auto_improvement/metric-design": 386,
}

_SHIPPED_DESC_TARGET = 200

# Shrink-only and exact per key: packaged descriptions longer than the target, each
# at its length today. Trimming one lowers its own row; trimming it to the target
# deletes the row. ``blocked-by-policy``, ``browser-auth``, ``feature-request`` and
# ``kirocrew-dev/kirocrew-worktree-dev`` route security and safety work, so their
# lines keep what an agent must know before it acts rather than fit the target.
OVER_THE_TARGET_BASELINE = {
    "apps/auto_improvement/ai-discover": 364,
    "apps/auto_improvement/metric-design": 386,
    "blocked-by-policy": 299,
    "browser-auth": 293,
    "computer-use": 295,
    "deploy/deploy-web": 298,
    "feature-request": 288,
    "ios-simulator-preview": 279,
    "kirocrew-dev/dashboard-template": 296,
    "kirocrew-dev/kirocrew-prepare-pr": 285,
    "kirocrew-dev/kirocrew-worktree-dev": 292,
    "kirocrew-dev/writing-tests": 290,
    "pipeline-conductor": 279,
    "security-conductor": 286,
}

# The consent and scope clauses a description carries into the index line: the one
# place an agent reads them before it decides to load the skill.
_INDEX_LINE_CLAUSES = (
    ("best-of-n", "Costs credits, so it waits for a typed yes."),
    ("cron-cost-optimize", "Read-only; never edits a job."),
    (
        "find-sources",
        "Adding to the shared library needs knowledge.auto_add_documents, which is off by default.",
    ),
    ("deploy/deploy-web", "the user's own AWS account"),
    ("deploy/deploy-web", "Kiro Crew never stores credentials — only an AWS profile name."),
    ("deploy/artifact-deploy", "into their OWN AWS account"),
)

# Review list (testing-conventions, "No change-detector tests"): the words people use to
# ask for a packaged skill, by that skill's key. The index row is the only line that
# selects a skill on its own, so a trim that drops one of these words stops the request
# from finding it. The rows are English: a Chinese request finds one by its Latin word.
_REQUESTS = {
    "artifact-deploy": (
        "one-click deploy",
        "deploy like Vercel",
        "persistent deploy",
        "部署到 Vercel",
    ),
    "artifacts": ("iterate on a widget",),
    "best-of-n": ("compare several models",),
    "browser-recording": (
        "record a video",
        "record the transition",
        "record a multi-step interaction",
        "录一段 GIF",
    ),
    "cron-cost-optimize": ("cron audit", "cheaper cron", "zero-token cron script"),
    "dashboard": ("change my dashboard tab",),
    "debug-gateway": ("what a 403 means",),
    "deploy-web": ("publish this HTML publicly", "publish this widget publicly", "recall a site"),
    "explain-for": ("explain to a 5-year-old", "explain with an analogy"),
    "find-sources": ("web sources on a topic",),
    "five-whys": ("deep research report",),
    "frontend-design-workflow": ("visual design", "product design", "画一个 mockup"),
    "goal-conductor": ("decompose this goal", "own a goal until done"),
    "living-ui": ("animated widget", "keyboard and screen reader"),
    "llm-council": ("convene the council", "council of different models"),
    "remote-crew-microvm": ("tear down the microvm",),
    "session-summaries": ("session summary is empty",),
    "team-lead": ("run a goal as a team",),
    "theme-pack-authoring": ("edit a theme pack", "做一个 theme pack"),
    "web-browse": ("view a public URL",),
    "web-preview": ("right-panel preview", "see the dev server"),
    "web-verify": ("a11y audit", "pixel diff", "检查页面的 a11y"),
    "widgets": ("render HTML inline",),
}

# Shrink-only: descriptions whose first routing directive starts past the cut
# on main today.
DIRECTIVE_PAST_THE_CUT_BASELINE: frozenset[str] = frozenset()

# Phrases a description uses to say WHEN the skill applies. Case-insensitive.
# Deliberately narrow: a description with none of these has no routing
# directive to protect and is not judged by this guard.
_DIRECTIVE = re.compile(
    r"\b("
    r"use (this )?(skill )?(when|for)"
    r"|load (this|it|the skill)"
    r"|invoke (this|it|when)"
    r"|apply when"
    r"|is the default"
    r")\b",
    re.I,
)


def _descriptions_under(root: Path, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for skill_md in sorted(root.rglob("SKILL.md")):
        name = prefix + skill_md.parent.relative_to(root).as_posix()
        fm = SkillsLoader._parse_frontmatter_text(skill_md.read_text(encoding="utf-8"))
        out[name] = " ".join((fm.get("description") or "").split())
    return out


def _packaged_descriptions() -> dict[str, str]:
    out = _descriptions_under(BUILTIN)
    for prefix, root in OTHER_ROOTS.items():
        out |= _descriptions_under(root, f"{prefix}/")
    return out


def test_every_packaged_skill_root_is_read() -> None:
    names = _packaged_descriptions()
    assert "deploy/deploy-web" in names and "deploy/artifact-deploy" in names
    assert "apps/auto_improvement/metric-design" in names
    assert "kirocrew-dev/kirocrew-prepare-pr" in names


class TestEveryDescriptionFitsTheIndexLine:
    def test_no_packaged_description_exceeds_the_index_cut(self) -> None:
        """Every packaged description fits the ``_SHORT_DESC_CHARS`` index line.

        The index renders a description through ``_short_desc``, which cuts at
        ``_SHORT_DESC_CHARS`` and appends an ellipsis; text past the cut is never
        shown to any reader of the index. Pinning the whole corpus at or under the
        cut keeps the cleanup from eroding one skill at a time.
        """
        over = {
            name: len(desc)
            for name, desc in _packaged_descriptions().items()
            if len(desc) > _SHORT_DESC_CHARS
        }
        offenders = {name: n for name, n in over.items() if n > OVER_THE_CUT_BASELINE.get(name, 0)}
        assert not offenders, (
            f"description longer than the {_SHORT_DESC_CHARS}-char index line, so the "
            "Available Skills entry ends on an ellipsis and the tail is never shown; "
            f"trim it to what the skill is and when to load it: {offenders}"
        )
        fitted = sorted(set(OVER_THE_CUT_BASELINE) - set(over))
        assert not fitted, f"now inside the index cut; delete from OVER_THE_CUT_BASELINE: {fitted}"

    def test_shipped_descriptions_fit_the_target(self) -> None:
        over = {
            name: len(desc)
            for name, desc in _packaged_descriptions().items()
            if len(desc) > _SHIPPED_DESC_TARGET
        }
        grown = {
            name: n
            for name, n in over.items()
            if n > OVER_THE_TARGET_BASELINE.get(name, _SHIPPED_DESC_TARGET)
        }
        assert not grown, (
            f"description longer than {_SHIPPED_DESC_TARGET} characters; lead with when to "
            "load the skill, say what it is, and leave the mechanics to its body: "
            f"{grown}"
        )
        trimmed = {
            name: n
            for name, n in over.items()
            if name in OVER_THE_TARGET_BASELINE and n < OVER_THE_TARGET_BASELINE[name]
        }
        assert not trimmed, f"shorter now; lower its OVER_THE_TARGET_BASELINE row: {trimmed}"
        fitted = sorted(set(OVER_THE_TARGET_BASELINE) - set(over))
        assert not fitted, f"now inside the target; delete from OVER_THE_TARGET_BASELINE: {fitted}"

    @pytest.mark.parametrize("name, clause", _INDEX_LINE_CLAUSES)
    def test_a_consent_clause_reaches_the_index_line(self, name: str, clause: str) -> None:
        line = SkillsLoader._short_desc(_packaged_descriptions()[name])
        assert clause in line, f"{name}: the index line lost {clause!r}: {line!r}"


class TestRoutingDirectiveSurvivesIndexCut:
    def test_first_directive_lands_inside_the_index_line(self) -> None:
        offenders: list[str] = []
        late: set[str] = set()
        for name, desc in _packaged_descriptions().items():
            m = _DIRECTIVE.search(desc)
            if m is None:
                continue
            if m.start() >= _SHORT_DESC_CHARS:
                late.add(name)
                if name not in DIRECTIVE_PAST_THE_CUT_BASELINE:
                    offenders.append(f"{name}: directive {m.group(0)!r} starts at {m.start()}")
        fitted = sorted(DIRECTIVE_PAST_THE_CUT_BASELINE - late)
        assert not fitted, f"directive now inside the cut; delete from the baseline: {fitted}"
        assert not offenders, (
            f"routing directive falls past the {_SHORT_DESC_CHARS}-char index cut, so the "
            "Available Skills line never shows it — move the 'use when / load this' "
            f"sentence to the front of the description: {offenders}"
        )

    @pytest.mark.parametrize(
        "name",
        [
            "kirocrew-dev/kirocrew-prepare-pr",
            "kirocrew-dev/babysit",
            "goal-conductor",
            "llm-council",
            "pipeline-conductor",
            "security-conductor",
        ],
    )
    def test_rendered_index_line_carries_the_directive(self, name: str) -> None:
        """End to end through the real renderer, for the six that were broken.

        Pinned by name so a rewording that drops the directive entirely (which
        the scan above would silently accept) still fails here.
        """
        desc = _packaged_descriptions()[name]
        line = SkillsLoader._short_desc(desc)
        assert _DIRECTIVE.search(
            line
        ), f"{name}: rendered index line has no routing directive: {line!r}"


class TestARequestFindsItsSkill:
    """The index row holds a request's words, and search ranks that row's skill first.

    Search counts the request words a skill holds, in its row or its body, and prefers
    the row. So only another row that holds every word can pass one that does, and a body
    edited elsewhere moves no rank here.
    """

    @pytest.fixture
    def loader(self, tmp_path: Path, opened) -> SkillsLoader:
        """The packaged skills at the keys an install gives them, in one skills folder."""
        root = tmp_path / "skills"
        for packaged in (BUILTIN, OTHER_ROOTS["deploy"]):
            for skill_md in sorted(packaged.rglob("SKILL.md")):
                dest = root / skill_md.relative_to(packaged)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(skill_md, dest)
        config = KiroCrewConfig(skills=SkillsConfig(extra_paths=[]))
        loader = SkillsLoader(skills_path=root, install_builtins=False, config=config)
        return _settled(opened(loader))

    def test_the_index_row_holds_the_words(self, loader: SkillsLoader) -> None:
        index = loader.get_context(budget=50_000).splitlines()
        lost: dict[str, list[str]] = {}
        for key, requests in _REQUESTS.items():
            row = next(line for line in index if line.startswith(f"- **{key}**: "))
            held = recall_terms(row.lower())
            for request in requests:
                asked = [term for term in recall_terms(request.lower()) if term.isascii()]
                assert asked, request
                missing = [t for t in asked if not any(word.startswith(t) for word in held)]
                if missing:
                    lost[f"{key} <- {request!r}"] = sorted(missing)
        assert not lost, (
            "an index row lost words people ask for that skill with; put them back in its "
            f"description: {lost}"
        )

    def test_search_ranks_the_skill_first(self, loader: SkillsLoader) -> None:
        passed: dict[str, list[str]] = {}
        for key, requests in _REQUESTS.items():
            for request in requests:
                matches = loader.search_skills_report(request, limit=3).matches
                found = [str(match["key"]) for match in matches]
                if found[:1] != [key]:
                    passed[f"{key} <- {request!r}"] = found
        assert not passed, (
            "another skill now answers these requests first; tell the two descriptions "
            f"apart by the words each one keeps: {passed}"
        )
