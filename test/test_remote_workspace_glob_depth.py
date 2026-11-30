"""``Workspace.glob`` stops its walk at the depth a slashed pattern can match."""

import os

import pytest

from kiro_crew.remote_session.workspace_tools import SKIP_DIRS, Workspace, glob_matches
from kiro_crew.testing.links import make_dir_link

ISSUE_TREE = ("src/top.py", "src/deep/y/y/y/y/leaf.py", "guide/x/x/x/x/page.md")


def _plant(root, rels):
    for rel in rels:
        target = root.joinpath(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("")


def _scanned_folders(monkeypatch, ws, pattern, path="."):
    """``glob``'s result lines and every workspace folder ``os.walk`` read for them."""
    scanned = []
    real_scandir = os.scandir

    def counting_scandir(target="."):
        if isinstance(target, str) and target.startswith(ws.root):
            scanned.append(os.path.relpath(target, ws.root).replace(os.sep, "/"))
        return real_scandir(target)

    # Restored right after the call: pytest's own teardown walks with os.scandir too.
    with monkeypatch.context() as patched:
        patched.setattr(os, "scandir", counting_scandir)
        found = ws.glob(pattern, path).splitlines()
    return [f.replace(os.sep, "/") for f in found], scanned


@pytest.mark.parametrize(
    ("pattern", "expected", "folders"),
    [
        ("src/*.py", ["src/top.py"], [".", "guide", "src"]),
        ("*/top.py", ["src/top.py"], [".", "guide", "src"]),
        ("src/deep/*.py", ["(no matches)"], [".", "guide", "guide/x", "src", "src/deep"]),
        ("guide/*/x/x/x/*.md", ["guide/x/x/x/x/page.md"], None),
    ],
)
def test_a_fixed_depth_pattern_reads_no_folder_below_its_depth(
    tmp_path, monkeypatch, pattern, expected, folders
):
    _plant(tmp_path, ISSUE_TREE)
    ws = Workspace(str(tmp_path))
    found, scanned = _scanned_folders(monkeypatch, ws, pattern)
    assert found == expected
    if folders is None:
        # Five slashes: the walk reads the folders five levels down and no sixth.
        assert len(scanned) == 11
        assert "src/deep/y/y/y" in scanned and "src/deep/y/y/y/y" not in scanned
    else:
        assert sorted(scanned) == folders


def test_a_pattern_without_a_fixed_depth_keeps_the_full_walk(tmp_path, monkeypatch):
    _plant(tmp_path, ISSUE_TREE)
    ws = Workspace(str(tmp_path))
    for pattern in ("*.py", "**/*.py", "src/**/*.py", "src/[!a]*.py"):
        found, scanned = _scanned_folders(monkeypatch, ws, pattern)
        assert len(scanned) == 12, pattern
        assert found == [
            f for f in ("src/top.py", "src/deep/y/y/y/y/leaf.py") if glob_matches(f, pattern)
        ]


@pytest.mark.parametrize(
    ("pattern", "depth"),
    [
        ("src/*.py", 1),
        ("*/x.py", 1),
        ("./src/*.py", 2),
        ("src/", 1),
        ("a/b/c/d.py", 3),
        ("src/[ab]?.py", 1),
        ("src/[]x.py", 1),
        ("[!/]*.py", 0),
        ("*.py", None),
        ("**/*.py", None),
        ("src/**/*.py", None),
        ("src/**", None),
        ("src/[!a].py", None),
        ("src/[^a].py", None),
        ("src/[a/b].py", None),
        ("src/[+-z].py", None),
    ],
)
def test_glob_depth_is_the_slash_count_only_when_nothing_can_match_a_slash(pattern, depth):
    # Imported here so the module still collects when the helper is absent (prove.py).
    from kiro_crew.remote_session.workspace_tools import _glob_depth

    assert _glob_depth(pattern) == depth


EQUIVALENCE_TREE = (
    "main.py",
    "x.py",
    ".py",
    "src/top.py",
    "src/x.py",
    "src/-.py",
    "src/x/.py",
    "src/x/x.py",
    "src/deep/nested.py",
    "src/deep/x.py",
    "src/deep/y/y/leaf.py",
    "src/notes.txt",
    "guide/x.py",
    "guide/x/x.py",
    "guide/page.md",
    ".hidden/h.py",
    ".hidden/x.py",
    ".hidden/in/x.py",
    "node_modules/x.py",
    "node_modules/pkg/x.py",
    "a/b/c/d/e/f.py",
)

EQUIVALENCE_PATTERNS = (
    "src/*.py",
    "src/x.py",
    "*/x.py",
    "*/*/x.py",
    "./src/*.py",
    "src/",
    "src/*.py/",
    "src//x.py",
    "**/x.py",
    "src/**/x.py",
    "src/**",
    "**",
    "src/[tx]*.py",
    "src/[!t]*.py",
    "src/[!a][!b].py",
    "src/[^a]x.py",
    "src/[+-z].py",
    "src/[a/x].py",
    "src/[]x.py",
    "[!/]*.py",
    "src/?.py",
    ".hidden/*.py",
    "*/h.py",
    ".*/*.py",
    "node_modules/*.py",
    "link/*.py",
    "*/top.py",
    "*.py",
    "x.py",
    "a/b/c/d/e/f.py",
    "a/b/c/d/e/f/g/h.py",
    "*/*/*/*/*/*/*/*.py",
    "nothing/*.py",
)


def _old_walk_glob(ws, pattern, path):
    """The walk ``glob`` did before it learnt to stop: every folder, in the same order."""
    base = ws.resolve(path)
    found = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            if glob_matches(os.path.relpath(full, base).replace(os.sep, "/"), pattern):
                found.append(ws.rel(full))
    return found


@pytest.mark.parametrize("path", [".", "src", "src/deep"])
def test_the_bounded_walk_finds_what_the_full_walk_found_in_its_order(tmp_path, path):
    _plant(tmp_path, EQUIVALENCE_TREE)
    make_dir_link(tmp_path / "link", tmp_path / "src")
    ws = Workspace(str(tmp_path))
    for pattern in EQUIVALENCE_PATTERNS:
        expected = _old_walk_glob(ws, pattern, path)
        assert ws.glob(pattern, path).splitlines() == (expected or ["(no matches)"]), pattern
