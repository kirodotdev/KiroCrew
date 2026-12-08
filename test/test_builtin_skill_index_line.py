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
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import kiro_crew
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
    "apps/dev_fleet/feature-demo-recording": 369,
    "apps/dev_fleet/pod-e2e": 751,
    "deploy/deploy-web": 382,
}

# Shrink-only: descriptions whose first routing directive starts past the cut
# on main today.
DIRECTIVE_PAST_THE_CUT_BASELINE = frozenset({"apps/dev_fleet/pod-e2e"})

# Shrink-only: packaged descriptions with no routing directive at all on main
# today, so the index line says what the skill is but never when to load it.
NO_DIRECTIVE_BASELINE = frozenset(
    {
        "apps/auto_improvement/ai-discover",
        "apps/auto_improvement/metric-design",
        "crystallize",
        "dashboard",
        "goal-ledger-conductor",
        "kirocrew-dev/kirocrew-worktree-dev",
        "living-ui-blocks",
    }
)

# Phrases a description uses to say WHEN the skill applies. Case-insensitive.
# Every packaged description carries one (``NO_DIRECTIVE_BASELINE`` lists the
# ones that do not yet), so the position check below judges every skill.
_DIRECTIVE = re.compile(
    r"\b("
    r"use (this )?(skill )?(when|for|whenever|after)"
    r"|load (this|it|the skill|when|for|on)"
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
    assert "apps/dev_fleet/pod-e2e" in names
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


class TestRoutingDirectiveSurvivesIndexCut:
    def test_every_description_carries_a_directive(self) -> None:
        """A description with no directive escapes the position check below."""
        missing = {
            name for name, desc in _packaged_descriptions().items() if not _DIRECTIVE.search(desc)
        }
        new = sorted(missing - NO_DIRECTIVE_BASELINE)
        assert not new, (
            "description has no routing directive ('Use when ...', 'Load when ...'), so "
            f"the Available Skills line never says when to load it: {new}"
        )
        gained = sorted(NO_DIRECTIVE_BASELINE - missing)
        assert not gained, f"now carries a directive; delete from NO_DIRECTIVE_BASELINE: {gained}"

    @pytest.mark.parametrize(
        ("text", "phrase"),
        [
            ("Load when asked to draw an image.", "Load when"),
            ("Load for Dynamic Dashboards on long workflows.", "Load for"),
            ("Load on a 'command denied' result.", "Load on"),
            ("Use whenever you start a dev server.", "Use whenever"),
            ("Use after a user-visible UI edit.", "Use after"),
            ("Use when the user asks.", "Use when"),
            ("LOAD THIS FOR EVERY PR.", "LOAD THIS"),
            ("Capture the current session as a reusable skill.", None),
            ("Loads one helper; uses no tools.", None),
        ],
    )
    def test_directive_phrases(self, text: str, phrase: str | None) -> None:
        m = _DIRECTIVE.search(text)
        assert (m.group(0) if m else None) == phrase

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
