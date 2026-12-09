"""Kiro Crew accepts no new built-in app: the set that still ships only shrinks.

AGENTS.md "No built-in apps" and website/AGENTS.md "No built-in app pages" state
the rule and link the decision record. The AI review rule ``no-new-builtin-apps``
reads it too, but an AI lane is not a deterministic gate, so this pins the per-app
directories and manifests on disk.

Each set below is closed. A name not in it is a new built-in app and fails. A name
in it that is gone from disk also fails, so the row is deleted when the app moves
out to its own repository and the set never grows back.
"""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest
import source_corpus

#: Per-app directories that still ship, keyed by the directory that holds them.
SHIPPED_APP_DIRS: dict[str, frozenset[str]] = {
    "src/kiro_crew/apps/builtins": frozenset(
        {"auto_improvement", "aws_control", "dev_fleet", "workflows"}
    ),
    "website/src/apps": frozenset(
        {"auto-improvement", "aws-control", "crew-companion", "dev-fleet", "mochi", "workflows"}
    ),
    "website/public/app-assets": frozenset(
        {
            "app-store",
            "auto-improvement",
            "aws-control",
            "channels",
            "dev-fleet",
            "feature-previews",
            "projects",
            "workflows",
        }
    ),
    "website/public/apps": frozenset({"demo-app"}),
}

#: ``app.json`` manifests outside the examples and the test fixtures.
SHIPPED_MANIFESTS: frozenset[str] = frozenset(
    {
        "src/kiro_crew/apps/builtins/auto_improvement/app.json",
        "src/kiro_crew/apps/builtins/aws_control/app.json",
        "src/kiro_crew/apps/builtins/dev_fleet/app.json",
        "src/kiro_crew/apps/builtins/workflows/app.json",
        "website/public/apps/demo-app/app.json",
    }
)

_MANIFEST_EXEMPT_PREFIXES = ("docs/app-kit/examples/",)
_FIXTURE_DIR_NAMES = frozenset({"fixtures", "tests_fixtures"})


def _repo_relative_files() -> list[PurePosixPath]:
    root = source_corpus.repo_root()
    return [PurePosixPath(path.relative_to(root).as_posix()) for path in source_corpus.repo_files()]


def _child_dirs(files: list[PurePosixPath], parent: str) -> set[str]:
    """Names of the directories directly under *parent* that hold at least one file."""
    depth = len(PurePosixPath(parent).parts)
    found = set()
    for path in files:
        if len(path.parts) > depth + 1 and path.parts[:depth] == PurePosixPath(parent).parts:
            found.add(path.parts[depth])
    return found


def _manifests(files: list[PurePosixPath]) -> set[str]:
    found = set()
    for path in files:
        if path.name != "app.json" or path.as_posix().startswith(_MANIFEST_EXEMPT_PREFIXES):
            continue
        if _FIXTURE_DIR_NAMES.intersection(path.parts):
            continue
        found.add(path.as_posix())
    return found


def _diff_message(kind: str, actual: set[str], pinned: frozenset[str]) -> str:
    added, gone = sorted(actual - pinned), sorted(pinned - actual)
    lines = []
    if added:
        lines.append(
            f"new built-in {kind} {added}: Kiro Crew accepts no new built-in app. Ship it "
            "from its own repository listed in kirodotdev/KiroCrewApps (AGENTS.md "
            '"No built-in apps").'
        )
    if gone:
        lines.append(f"{kind} {gone} left the tree: delete the row from this test's pin.")
    return "\n".join(lines)


@pytest.fixture(scope="module")
def repo_files() -> list[PurePosixPath]:
    return _repo_relative_files()


@pytest.mark.parametrize("parent", sorted(SHIPPED_APP_DIRS))
def test_per_app_directories_are_the_closed_set(parent, repo_files):
    actual = _child_dirs(repo_files, parent)
    pinned = SHIPPED_APP_DIRS[parent]
    assert actual == pinned, _diff_message(f"app directory under {parent}", actual, pinned)


def test_app_manifests_are_the_closed_set(repo_files):
    actual = _manifests(repo_files)
    assert actual == SHIPPED_MANIFESTS, _diff_message("app.json", actual, SHIPPED_MANIFESTS)


def test_the_scan_sees_a_planted_app_directory_and_manifest():
    files = [
        PurePosixPath("src/kiro_crew/apps/builtins/new_app/app.json"),
        PurePosixPath("src/kiro_crew/apps/builtins/__init__.py"),
        PurePosixPath("docs/app-kit/examples/minimal-app/app.json"),
        PurePosixPath("test/fixtures/some_app/app.json"),
        PurePosixPath("website/tsconfig.app.json"),
    ]
    assert _child_dirs(files, "src/kiro_crew/apps/builtins") == {"new_app"}
    assert _manifests(files) == {"src/kiro_crew/apps/builtins/new_app/app.json"}
