"""Guard: skill guidance must point at the CURRENT data home, not the legacy one.

The data home is ``~/.kiro/crew`` (nested under kiro-cli's ``~/.kiro``), not the
top-level ``~/.kirocrew``. A skill that points at the legacy path makes agents
run commands against a path that does not exist, and the scripts some skills
execute (``kirocrew-prepare-pr``'s ``$SKILL_DIR/scripts/*.py``,
``self-nudge-loop``'s ``autonudge.json`` path, ``feature-demo-recording``'s venv)
fail outright.

These tests keep the fix from silently regressing: a skill that reintroduces the
legacy home fails here rather than at an agent's runtime.

Deliberately NOT covered: production modules (e.g. ``config/paths.py``) reference
the legacy home on purpose, to migrate it and to keep detecting it. Only skill files
are asserted.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

SKILL_SUFFIXES = {".md", ".sh", ".py"}

# Top-level siblings that did NOT move and must stay spelled the legacy way:
#   ~/.kirocrew-pods       -> KIROCREW_POD_ROOT default (pod/config.py)
#   ~/.kirocrew-dev        -> per-worktree dev data dir (dev-backend.sh)
#   ~/.kirocrew.breadcrumb -> recovery pointer written beside the home
# The negative lookahead below is what distinguishes them from the old home.
LEGACY_HOME = re.compile(r"\.kirocrew(?![-.])")

CURRENT_HOME_POSIX = "~/.kiro/crew"

# A skill may legitimately *mention* the legacy home when it is documenting the
# migration itself ("legacy installs auto-migrate from ~/.kirocrew on first
# launch") rather than telling an agent to use that path. Those lines are
# accurate and worth keeping, so a line carrying one of these markers is
# exempt. A line without a marker is an instruction, and an instruction
# pointing at the legacy home is the bug this guard exists to catch.
MIGRATION_CONTEXT = ("legacy", "migrat", "pre-move", "archived")


def _is_migration_prose(line: str) -> bool:
    lowered = line.lower()
    return any(marker in lowered for marker in MIGRATION_CONTEXT)


def _skill_files() -> list[Path]:
    """Every skill-authored file: top-level skills/, packaged builtin_skills/, plus app-bundled skills/."""
    roots = [REPO_ROOT / "skills", REPO_ROOT / "src" / "kiro_crew" / "builtin_skills"]
    roots += sorted((REPO_ROOT / "src" / "kiro_crew" / "apps" / "builtins").glob("*/skills"))
    files: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        files += [p for p in sorted(root.rglob("*")) if p.is_file() and p.suffix in SKILL_SUFFIXES]
    return files


def test_skill_files_exist() -> None:
    """Confidence check: the guard is actually scanning something."""
    files = _skill_files()
    assert len(files) > 10, f"expected to find skill files, got {len(files)}"


def test_no_skill_references_the_legacy_data_home() -> None:
    """No skill file may *instruct* against the pre-move ``~/.kirocrew`` home."""
    offenders: list[str] = []
    for path in _skill_files():
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if LEGACY_HOME.search(line) and not _is_migration_prose(line):
                rel = path.relative_to(REPO_ROOT)
                offenders.append(f"{rel}:{lineno}: {line.strip()}")

    assert not offenders, (
        "Skill files must reference the current data home "
        f"({CURRENT_HOME_POSIX}), not the legacy ~/.kirocrew. If a line is "
        "documenting the migration rather than instructing, say so explicitly "
        "(mention 'legacy' or 'migrates'):\n  " + "\n  ".join(offenders)
    )


def test_sibling_paths_that_did_not_move_are_preserved() -> None:
    """The fix must not have rewritten ``.kirocrew-pods`` / ``.kirocrew-dev``.

    These are separate top-level names, not the data home, so the sweep that
    fixed the home must have left them alone.
    """
    joined = "\n".join(p.read_text(encoding="utf-8") for p in _skill_files())
    assert ".kirocrew-pods" in joined, "pod-root references should be unchanged"
    assert ".kiro/crew-pods" not in joined, "pod root was wrongly rewritten"
    assert ".kiro/crew-dev" not in joined, "worktree dev dir was wrongly rewritten"


def test_windows_examples_use_windows_separators() -> None:
    """A Windows path example must not end up with a mixed ``\\.kiro/crew\\`` form."""
    offenders: list[str] = []
    for path in _skill_files():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if "\\.kiro/crew" in line:
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}")
    assert not offenders, "Windows examples must use \\.kiro\\crew:\n  " + "\n  ".join(offenders)


# ── No ``${NAME:-default}`` in a path position ───────────────────────────────
# kirocrew-prepare-pr states the rule ("Never put a `${VAR:-default}` in a path
# position") and references/rationale.md gives the reason: the agent safety
# filter resolves ``$HOME`` but cannot evaluate a ``:-`` default, so it refuses
# the whole call and ends the turn before the script runs. Every skill that
# hands an agent a command is held to that rule, not only the one stating it.
DEFAULT_EXPANSION_IN_PATH = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:-[^}]*\}/")

# Shrink-only: the markdown lines that break the rule on main today, keyed on
# (repo-relative file, the expansion as written). Fixing one means deleting its
# row; a new one fails the test below.
DEFAULT_EXPANSION_BASELINE = frozenset(
    {
        ("skills/gateway-restart/SKILL.md", "${KIROCREW_HOME:-$HOME/.kiro/crew}/"),
        (
            "src/kiro_crew/builtin_skills/ios-simulator-preview/SKILL.md",
            "${KIROCREW_HOME:-$HOME/.kiro/crew}/",
        ),
        (
            "src/kiro_crew/builtin_skills/web-verify/SKILL.md",
            "${KIROCREW_HOME:-$HOME/.kiro/crew}/",
        ),
    }
)


def _skill_markdown() -> list[Path]:
    """Every skill markdown file a product install ships, plus top-level skills/."""
    files = [p for p in _skill_files() if p.suffix == ".md"]
    deploy = REPO_ROOT / "src" / "kiro_crew" / "deploy" / "skills"
    files += sorted(p for p in deploy.rglob("*.md") if p.is_file())
    return files


def _default_expansions_in_paths(files: list[Path]) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for path in files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        for match in DEFAULT_EXPANSION_IN_PATH.finditer(path.read_text(encoding="utf-8")):
            found.add((rel, match.group(0)))
    return found


def test_no_skill_puts_a_default_expansion_in_a_path() -> None:
    files = _skill_markdown()
    assert any("deploy/skills" in p.as_posix() for p in files), "deploy skills not scanned"
    found = _default_expansions_in_paths(files)
    new = sorted(found - DEFAULT_EXPANSION_BASELINE)
    fixed = sorted(DEFAULT_EXPANSION_BASELINE - found)
    assert not new, (
        "A skill puts a ${NAME:-default} expansion in a path. The agent safety "
        "filter cannot evaluate the default and refuses the call. Resolve the "
        "path first (echo it in its own command) and write the absolute path:\n  "
        + "\n  ".join(f"{f}: {e}" for f, e in new)
    )
    assert not fixed, (
        "These baseline rows no longer occur; delete them from "
        "DEFAULT_EXPANSION_BASELINE:\n  " + "\n  ".join(f"{f}: {e}" for f, e in fixed)
    )


@pytest.mark.parametrize(
    ("text", "flagged"),
    [
        ('SKILL_DIR="${KIROCREW_HOME:-$HOME/.kiro/crew}/skills/x"', True),
        ("python3 ${TOOLS:-/opt/t}/run.py", True),
        ("Never put a `${VAR:-default}` in a path position", False),
        ('SKILL_DIR="$HOME/.kiro/crew/skills/x"', False),
        ("cd ${DIR}/sub", False),
    ],
)
def test_default_expansion_pattern(text: str, flagged: bool) -> None:
    assert bool(DEFAULT_EXPANSION_IN_PATH.search(text)) is flagged


def test_migration_exemption_is_narrow() -> None:
    """The exemption must not become a loophole for real instruction paths."""
    # An instruction line is still caught...
    assert not _is_migration_prose("SECRET=$(cat ~/.kirocrew/.local_secret)")
    assert LEGACY_HOME.search("SECRET=$(cat ~/.kirocrew/.local_secret)")
    # ...while prose about the move is allowed.
    assert _is_migration_prose("legacy installs auto-migrate from ~/.kirocrew")


# ── Agent-instruction surfaces ────────────────────────────────────────────────
# Skill files are not the only text that *tells an agent where to write*. The
# system prompts, the MCP tool-schema descriptions and the AUTOSDE review rules
# do too, and each of those named the pre-move home after the data-home move --
# so an agent that obeyed them re-created the abandoned directory by hand. That
# is the same defect as a stale skill instruction, so it gets the same guard.
#
# Scope is an explicit list rather than a glob, and stated honestly: these are
# the instruction surfaces that were found to have rotted. A NEW MCP tool that
# puts a legacy path in its schema description would not be caught here -- the
# runtime write-path guard (``test_runtime_home_write_paths.py``) covers code,
# this covers prose, and neither covers a brand-new description string.
AGENT_INSTRUCTION_FILES = (
    "src/kiro_crew/config/prompt.md",
    "src/kiro_crew/mcp_cron.py",
    "src/kiro_crew/mcp_cron_tool_list.py",
    "AUTOSDE.yaml",
    "website/AUTOSDE.yaml",
)


def test_agent_instruction_surfaces_do_not_name_the_legacy_home() -> None:
    """Prompts, tool-schema descriptions and review rules must name the current home.

    ``config/prompt.md`` is the concrete case this exists for: it instructed
    every agent that cron scripts "must live under ``~/.kirocrew/crons/``" while
    ``cron_script_paths.py`` enforces ``config_dir()/crons``, so an obedient agent
    created the abandoned directory and then had its registration refused.
    """
    scanned = 0
    offenders: list[str] = []
    for rel in AGENT_INSTRUCTION_FILES:
        path = REPO_ROOT / rel
        if not path.is_file():
            continue
        scanned += 1
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if LEGACY_HOME.search(line) and not _is_migration_prose(line):
                offenders.append(f"{rel}:{lineno}: {line.strip()[:120]}")

    assert scanned >= 3, f"guard scanned too few instruction surfaces: {scanned}"
    assert not offenders, (
        "An agent-instruction surface points at the pre-move legacy home. An "
        "agent that follows it re-creates the abandoned directory, which is what "
        f"the data-home conflict warning then reports. Use {CURRENT_HOME_POSIX}; "
        "if the line documents the migration, say so explicitly (mention "
        "'legacy' or 'migrates'):\n  " + "\n  ".join(offenders)
    )


def test_shipped_user_docs_do_not_name_the_legacy_home() -> None:
    """The docs that ship to users must state the current data home.

    ``src/kiro_crew/docs/`` is packaged and surfaced in-product, so a stale path
    there sends a user to a directory that does not exist -- or has them create
    it. Top-level ``docs/`` is deliberately NOT covered: it holds dated design
    records, RFCs and plans that describe the layout as it was when written, and
    rewriting those would falsify history.
    """
    root = REPO_ROOT / "src" / "kiro_crew" / "docs"
    if not root.is_dir():
        pytest.skip("shipped docs directory not present")

    files = [p for p in sorted(root.rglob("*.md")) if p.is_file()]
    assert len(files) > 5, f"guard scanned too few shipped docs: {len(files)}"

    offenders: list[str] = []
    for path in files:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if LEGACY_HOME.search(line) and not _is_migration_prose(line):
                rel = path.relative_to(REPO_ROOT)
                offenders.append(f"{rel}:{lineno}: {line.strip()[:120]}")

    assert not offenders, (
        f"Shipped user docs must state the current data home ({CURRENT_HOME_POSIX}). "
        "If a line documents the migration, say so explicitly:\n  " + "\n  ".join(offenders)
    )
