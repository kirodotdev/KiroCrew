"""A code-channel test reaches a bound record's worktree only through ``channel_tree``.

A bind that makes no worktree leaves ``record.worktree == ""``, and a path built
from it resolves against the working directory, which is the checkout the suite
runs from: ``(Path(rec.worktree) / "README.md").write_text(...)`` overwrites the
checkout's own README.md. ``channel_tree(record)`` refuses such a record, so the
test fails at the bind instead.

What the guard counts, in every ``test/*code_channel*.py``: an ``<expr>.worktree``
value used as anything but plain data. Plain data is a comparison operand, a
truth test (``assert``, ``if``, ``not``, or ``and``/``or`` inside one), the subject
of a ``startswith`` or ``endswith`` test, or a ``worktree=`` / ``project_dir=``
keyword, which copies it into another record or binding. Any other use
(``Path()``, an ``os.path`` call, ``cwd=``, an argument to ``git``, an f-string, a
return value, an assignment to a name, a ``str`` method such as ``rstrip`` that
returns a new string) is a path use and goes through ``channel_tree``.

What it cannot see: a worktree read with ``getattr`` or out of a dict, and a
code-channel record used in a test file whose name does not say code_channel.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from code_channel_tree_helpers import channel_tree

from conftest import make_dir_link

TEST_ROOT = Path(__file__).resolve().parent
CHECKOUT = TEST_ROOT.parent

#: Keywords that copy a worktree into another record or a binding, as data.
_DATA_FIELDS = frozenset({"worktree", "project_dir"})
#: Nodes whose own use decides what a value inside them is used for.
_CONTAINERS = (ast.Tuple, ast.List, ast.Set, ast.Dict, ast.BoolOp)
#: ``str`` methods that answer a yes/no question about the worktree, never a path.
_TRUTH_METHODS = frozenset({"startswith", "endswith"})


def _plain_data(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether the worktree value at *node* is only compared, truth-tested or copied."""
    child, up = node, parents.get(node)
    while isinstance(up, _CONTAINERS):
        child, up = up, parents.get(up)
    if isinstance(up, ast.Compare):
        return True
    if isinstance(up, (ast.Assert, ast.If, ast.While, ast.IfExp)) and child is up.test:
        return True
    if isinstance(up, ast.UnaryOp) and isinstance(up.op, ast.Not):
        return True
    if isinstance(up, ast.keyword) and up.arg in _DATA_FIELDS:
        return True
    # A method that returns a new string (``rstrip``, ``replace``) hands on the
    # same empty value, so only a yes/no test of it is data.
    return isinstance(up, ast.Attribute) and child is up.value and up.attr in _TRUTH_METHODS


def raw_tree_uses(source: str) -> list[tuple[int, str, str]]:
    """``(line, owner, line text)`` for each worktree value in *source* used as a path.

    The owner is the module-level function or class the site is in.
    """
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    owner: dict[ast.AST, str] = {}
    for top in tree.body:
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for node in ast.walk(top):
                owner[node] = top.name
    lines = source.splitlines()
    return sorted(
        (node.lineno, owner.get(node, "<module>"), lines[node.lineno - 1].strip())
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr == "worktree"
        and isinstance(node.ctx, ast.Load)
        and not _plain_data(node, parents)
    )


def test_a_tree_outside_the_checkout_is_handed_back(tmp_path):
    tree = channel_tree(SimpleNamespace(worktree=str(tmp_path / "proj-wt-x")))
    assert tree == tmp_path / "proj-wt-x"


@pytest.mark.parametrize(
    ("worktree", "reason"),
    [
        pytest.param(
            "",
            r"made no worktree \(worktree_skipped='worktree_refused'\)",
            id="no_worktree_is_the_working_directory",
        ),
        pytest.param("proj-wt-x", "is a relative path", id="a_relative_path"),
        pytest.param(str(CHECKOUT), "inside the checkout", id="the_checkout_itself"),
        pytest.param(str(CHECKOUT / "test"), "inside the checkout", id="a_folder_in_the_checkout"),
    ],
)
def test_a_tree_that_resolves_into_the_checkout_is_refused(worktree, reason):
    record = SimpleNamespace(worktree=worktree, worktree_skipped="worktree_refused")
    with pytest.raises(AssertionError, match=reason):
        channel_tree(record)


def test_a_record_with_no_worktree_field_is_refused():
    with pytest.raises(AssertionError, match="made no worktree"):
        channel_tree(None)


def test_a_link_into_the_checkout_is_refused(tmp_path):
    link = tmp_path / "proj-wt-x"
    make_dir_link(link, CHECKOUT)
    with pytest.raises(AssertionError, match="inside the checkout"):
        channel_tree(SimpleNamespace(worktree=str(link)))


_SITES = """
def test_paths(rec, h, tmp_path):
    (Path(rec.worktree) / "README.md").write_text("x")  # 3
    os.path.join(rec.worktree, "pkg")  # 4
    subprocess.run(["git", "status"], cwd=rec.worktree)  # 5
    _git("worktree", "remove", "--force", rec.worktree, cwd=tmp_path)  # 6
    tree = rec.worktree  # 7
    f"{rec.worktree}/README.md"  # 8
    Path(h.store.get("T1", "C1").worktree)  # 9
    os.path.isdir(rec.worktree or "")  # 10
    Path(rec.worktree.rstrip("/")) / "README.md"  # 11

def helper(record):
    return record.worktree  # 14

def test_plain_data(rec, a, b, fresh):
    assert rec.worktree and rec.worktree == ""
    assert a.worktree != b.worktree
    if not rec.worktree:
        pass
    assert h.projects == [("chat-1", rec.worktree)]
    WorkspaceRecord(worktree=fresh.worktree, branch=fresh.branch)
    FakeBinding("C1", project_dir=rec.worktree)
    assert rec.worktree.startswith("/") and not rec.worktree.endswith("/")
    rec.worktree = ""
    channel_tree(rec)
"""


def test_the_scan_flags_each_path_use_and_no_plain_read():
    """Positive and negative control for the rule the guard below applies."""
    found = raw_tree_uses(_SITES)
    assert [(line, owner) for line, owner, _text in found] == [
        (3, "test_paths"),
        (4, "test_paths"),
        (5, "test_paths"),
        (6, "test_paths"),
        (7, "test_paths"),
        (8, "test_paths"),
        (9, "test_paths"),
        (10, "test_paths"),
        (11, "test_paths"),
        (14, "helper"),
    ]


def test_every_code_channel_test_reaches_a_bound_worktree_through_channel_tree():
    files = sorted(TEST_ROOT.glob("*code_channel*.py"))
    # Positive control: the glob reaches the suite that binds the most records.
    assert TEST_ROOT / "test_slack_code_channel_workspace.py" in files
    raw: list[str] = []
    for path in files:
        source = path.read_text(encoding="utf-8")
        if "worktree" in source:  # an attribute named worktree spells it: parse only these
            raw += [
                f"{path.name}:{n} ({owner}): {text}" for n, owner, text in raw_tree_uses(source)
            ]
    assert not raw, (
        f"{len(raw)} path use(s) of a record's worktree; build each with channel_tree(record) "
        "from test/code_channel_tree_helpers.py:\n" + "\n".join(raw)
    )
