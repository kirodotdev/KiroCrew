"""Guest file searches stay confined and exact edits preserve untouched bytes."""

import itertools
import os
from pathlib import Path

import pytest

from kiro_crew.remote_session import workspace_tools
from kiro_crew.remote_session.workspace_tools import Server, ToolError, Workspace

#: The grep nesting bound, spelled here so the tests state the contract.
GROUP_DEPTH_BOUND = 100


def test_recursive_grep_skips_escaping_file_links(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "private.txt"
    outside.write_text("needle private\n")
    (root / "inside.txt").write_text("needle public\n")
    (root / "escape.txt").symlink_to(outside)
    (root / "alias.txt").symlink_to(root / "inside.txt")
    (root / "missing.txt").symlink_to(tmp_path / "missing")
    ws = Workspace(str(root))
    with pytest.raises(ToolError, match="outside the workspace"):
        ws.read_file("escape.txt")
    assert set(ws.grep("needle", ".", include="*.txt").splitlines()) == {
        "inside.txt:1: needle public",
        "alias.txt:1: needle public",
    }
    assert ws.grep("private", ".") == "(no matches)"


@pytest.mark.parametrize("replace_all", [False, True])
@pytest.mark.parametrize("newline", [b"\r\n", b"\r", b"\n"])
def test_exact_edit_preserves_unmatched_newline_bytes(tmp_path, newline, replace_all):
    path = tmp_path / "text.txt"
    original = b"old" + newline + b"untouched\r\nnext\rfinal\n"
    if replace_all:
        original += b"old" + newline
    path.write_bytes(original)
    ws = Workspace(os.fspath(tmp_path))
    old = "old" + newline.decode()
    ws.edit_file(path.name, old, "new\r\n", replace_all=replace_all)
    assert path.read_bytes() == original.replace(old.encode(), b"new\r\n")


def test_exact_edit_does_not_match_a_different_newline(tmp_path):
    path = tmp_path / "text.txt"
    original = b"old\r\nuntouched\r\n"
    path.write_bytes(original)
    with pytest.raises(ToolError, match="not found"):
        Workspace(str(tmp_path)).edit_file(path.name, "old\n", "new\n")
    assert path.read_bytes() == original


@pytest.mark.parametrize("pattern", ["a{4294967296}", "(" * 1000 + ")" * 1000])
def test_a_regex_that_overflows_is_a_tool_error_not_a_dead_server(tmp_path, pattern):
    (tmp_path / "f.txt").write_text("a\n")
    server = Server(Workspace(str(tmp_path)))
    call = {"name": "grep", "arguments": {"pattern": pattern, "path": "."}}
    reply = server.handle({"id": 1, "method": "tools/call", "params": call})
    assert reply["result"]["isError"] is True
    # The server answers the next call: one bad pattern does not end the session.
    ok = {"name": "grep", "arguments": {"pattern": "a", "path": "."}}
    assert (
        server.handle({"id": 2, "method": "tools/call", "params": ok})["result"]["isError"] is False
    )


def test_a_pattern_nested_past_the_bound_is_refused_before_it_compiles(tmp_path):
    # Compiling it would recurse to the interpreter's limit, where a finalizer
    # the collector runs meanwhile overflows and is lost.
    deep = "(" * (GROUP_DEPTH_BOUND + 1) + "a" + ")" * (GROUP_DEPTH_BOUND + 1)
    with pytest.raises(ToolError, match=f"nested more than {GROUP_DEPTH_BOUND} deep"):
        Workspace(str(tmp_path)).grep(deep, ".")


def test_a_pattern_at_the_nesting_bound_still_searches(tmp_path):
    (tmp_path / "f.txt").write_text("a\n")
    pattern = "(" * GROUP_DEPTH_BOUND + "a" + ")" * GROUP_DEPTH_BOUND
    assert Workspace(str(tmp_path)).grep(pattern, ".") == "f.txt:1: a"


@pytest.mark.parametrize(
    ("pattern", "depth"),
    [
        ("a(b(c)d)e", 2),
        ("(a)(b)(c)", 1),
        (r"\(\(\(", 0),
        ("[(((]", 0),
        ("[]((]", 0),
        ("[^]((]", 0),
        (r"[\]((]", 0),
        ("(?#((()(", 1),
        (r"(?#\)(()(", 1),
        ("(?x)(#)\n(", 3),
        ("(?ix:(#)\n)", 2),
        ("(?-x:(#))", 2),
        ("(?(1)a)", 2),
        (r"[\N{LEFT SQUARE BRACKET}]((", 2),
    ],
)
def test_group_depth_skips_what_the_regex_parser_skips(pattern, depth):
    assert workspace_tools._regex_group_depth(pattern) == depth


def test_the_bound_the_tests_state_is_the_one_grep_applies():
    assert workspace_tools.MAX_REGEX_GROUP_DEPTH == GROUP_DEPTH_BOUND


def test_many_groups_side_by_side_are_not_nesting(tmp_path):
    (tmp_path / "f.txt").write_text("ab\n")
    pattern = "(a)" * 300 + "|(b)"
    assert Workspace(str(tmp_path)).grep(pattern, ".") == "f.txt:1: ab"


def test_an_unexpected_error_in_a_tool_is_returned_as_an_error(tmp_path, monkeypatch):
    server = Server(Workspace(str(tmp_path)))
    monkeypatch.setitem(server.tools, "glob", lambda **_: (_ for _ in ()).throw(MemoryError()))
    call = {"name": "glob", "arguments": {"pattern": "*", "path": "."}}
    reply = server.handle({"id": 1, "method": "tools/call", "params": call})
    assert reply["result"] == {
        "content": [{"type": "text", "text": "glob failed: MemoryError"}],
        "isError": True,
    }


@pytest.mark.skipif(os.name != "posix", reason="POSIX guest root")
def test_a_root_workdir_admits_its_descendants(tmp_path):
    # ``/`` is an accepted workdir; every absolute path is inside it.
    ws = Workspace("/")
    target = tmp_path / "main.py"
    target.write_text("print(1)\n")
    assert ws.resolve(str(target)) == os.path.realpath(target)
    assert "print(1)" in ws.read_file(str(target))


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("**/*.py", ["main.py", "src/deep/nested.py", "src/top.py"]),
        ("src/*.py", ["src/top.py"]),
        ("src/**/*.py", ["src/deep/nested.py", "src/top.py"]),
        ("*.py", ["main.py", "src/deep/nested.py", "src/top.py"]),
        ("src/?op.py", ["src/top.py"]),
        ("src/[!t]*.py", ["(no matches)"]),
    ],
)
def test_glob_matches_path_segments(tmp_path, pattern, expected):
    (tmp_path / "src" / "deep").mkdir(parents=True)
    for rel in ("main.py", "src/top.py", "src/deep/nested.py", "src/notes.txt"):
        (tmp_path / rel).write_text("")
    found = Workspace(str(tmp_path)).glob(pattern, ".").splitlines()
    # Results use the host's separator; the guest that serves them is POSIX.
    assert sorted(f.replace(os.sep, "/") for f in found) == expected


#: Six folders deep, one chain of single folders: no one-level pattern reaches it.
LEAF = "src/deep/y/y/y/y/leaf.py"
LEAF_LEVELS = LEAF.count("/")


def _glob_tree(root):
    for rel in ("src/top.py", "src/deep/nested.py", LEAF, "docs/x/x/x/x/page.md"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("")
    return os.path.realpath(root)


def _glob_and_deepest_scan(root, pattern, monkeypatch):
    """The sorted matches, and the deepest scanned folder's levels below ``root``."""
    levels = []
    real_scandir = os.scandir

    def scandir(path="."):
        try:
            levels.append(len(Path(path).relative_to(root).parts))
        except ValueError:  # a folder outside the tree
            pass
        return real_scandir(path)

    workspace = Workspace(root)
    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", scandir)
        found = workspace.glob(pattern, ".").splitlines()
    return sorted(f.replace(os.sep, "/") for f in found), max(levels)


@pytest.mark.parametrize(
    ("pattern", "expected", "deepest"),
    [
        ("src/*.py", ["src/top.py"], 1),
        ("src/*/*.py", ["src/deep/nested.py"], 2),
        # A class can match a "/", so it lets a match sit one folder deeper.
        ("src/deep[!x]nested.py", ["src/deep/nested.py"], 2),
        ("src/*/*/*/*/*/leaf.py", [LEAF], LEAF_LEVELS),
        # No "/" matches the file name at any depth, and "**" spans segments.
        ("*.py", ["src/deep/nested.py", LEAF, "src/top.py"], LEAF_LEVELS),
        ("src/**/*.py", ["src/deep/nested.py", LEAF, "src/top.py"], LEAF_LEVELS),
    ],
)
def test_glob_scans_no_folder_below_the_depth_its_pattern_can_match_at(
    tmp_path, monkeypatch, pattern, expected, deepest
):
    found = _glob_and_deepest_scan(_glob_tree(tmp_path), pattern, monkeypatch)
    assert found == (expected, deepest)


def _spellings(rel):
    """``rel`` with ``*`` for any of its segments and ``/``, ``[/]`` or ``[!x]`` for each slash."""
    names = rel.split("/")
    for stars in itertools.product((False, True), repeat=len(names)):
        parts = ["*" if star else name for star, name in zip(stars, names)]
        for joints in itertools.product(("/", "[/]", "[!x]"), repeat=len(names) - 1):
            yield "".join(a + b for a, b in zip(parts, (*joints, "")))


def test_a_depth_bounded_glob_finds_what_the_full_walk_finds(tmp_path):
    root = _glob_tree(tmp_path)
    ws = Workspace(root)
    every = [os.path.relpath(full, root).replace(os.sep, "/") for full in ws._walk(root)]
    for pattern in (*_spellings("src/top.py"), *_spellings("src/deep/nested.py")):
        want = [rel for rel in every if workspace_tools.glob_matches(rel, pattern)]
        got = ws.glob(pattern, ".").replace(os.sep, "/")
        assert got == ("\n".join(want) or "(no matches)"), pattern


def test_paging_counts_a_line_longer_than_one_bounded_read_once(tmp_path):
    from kiro_crew.remote_session.workspace_tools import MAX_READ_BYTES

    path = tmp_path / "wide.txt"
    path.write_bytes(b"x" * (MAX_READ_BYTES * 2 + 7) + b"\nsecond\nthird\n")
    assert Workspace(str(tmp_path)).read_file(path.name, offset=1, limit=1) == "second\n"
