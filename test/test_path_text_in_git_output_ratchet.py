r"""Ratchet: a test does not look for a path's text in what git printed.

git prints a path its own way. On Windows ``git worktree list`` (plain or
``--porcelain``), ``git rev-parse --show-toplevel`` and the rest print
``C:/Users/...`` with forward slashes, while ``str(path)`` is ``C:\Users\...``.
So ``str(path) in git_output`` is false there for a path git did print, and
``str(path) not in git_output`` is true for one it printed too: the negative
assert passes on the Windows shards without checking anything
([#52630](https://github.com/kirodotdev/KiroCrew/issues/52630)).

So under ``test/`` an ``in`` / ``not in`` whose left side spells a path
(``str(p)``, ``os.fspath(p)``, ``p / "x"``, an f-string of one, or a name such as
``dest`` / ``run.worktree_path``) and whose right side is git's text fails here.
Git's text is a call to a git helper (``_git``, ``git``, ``run_git``, ...), or
``subprocess.run`` / ``check_output`` of an argv that starts with ``"git"``,
followed through ``.stdout``, ``.strip()``, ``.splitlines()``, ``await``, a
subscript, and a name bound to any of those in the same function. Ask
``path_identity.lists_worktree(porcelain, path)`` for a worktree listing, or
compare each printed path with ``path_identity.same_path``. A left side spelled
``p.as_posix()`` or ``p.name`` is already git's shape and passes. A site whose
path git cannot reshape says so on one of its lines with
``# path-text-ok: <reason>``.

:data:`_BASELINE` holds, per file, the count it had when this gate landed. A
count may go down and never up; a file not listed starts at zero. The rule and
its reason: ``docs/system-specs/common/testing-conventions.md``, "A path a
Windows helper hands to a fake".

shortcut: only git's output is checked, because git is the tool seen reshaping a
path. Another child program that prints a path (a resolved ``\\?\`` spelling, an
8.3 short name) is the doc's rule alone; widen :data:`_GIT_CALLS` when one is
found.
"""

from __future__ import annotations

import ast
import re
import subprocess
from collections import Counter
from pathlib import Path
from typing import Union

from source_corpus import repo_files_named, repo_root

#: Test helpers that run git and hand back what it printed.
_GIT_CALLS = frozenset(
    {"git", "_git", "run_git", "_run_git", "git_run", "_git_run", "plain_git", "real_git", "_real_git"}
)
#: ``subprocess`` entry points whose first argument is the argv.
_SUBPROCESS_CALLS = frozenset({"run", "check_output", "Popen", "create_subprocess_exec"})
#: Text a file must hold to call git at all: plain substring tests, because parsing
#: every test file costs seconds on a Windows runner.
_PREFILTER = tuple(sorted({f"{name}(" for name in _GIT_CALLS} | {'"git"', "'git'"}))
_TEXT_ATTRS = frozenset({"stdout", "stderr", "output"})
_TEXT_METHODS = frozenset(
    {"strip", "rstrip", "lstrip", "decode", "lower", "casefold", "splitlines", "split"}
)
#: Calls whose result is the path, or its text, as Python spells it.
_PATH_WRAPS = frozenset(
    {"str", "fspath", "Path", "PurePath", "abspath", "realpath", "normpath", "dirname", "join"}
)
_PATH_METHODS = frozenset({"resolve", "absolute", "joinpath", "with_name", "with_suffix", "lower"})
#: Parts of a path git cannot reshape: its last component, or a spelling git prints.
_PATH_SAFE_ATTRS = frozenset({"name", "stem", "suffix"})
_PATHISH = re.compile(r"(?i)(path|dir|dest|root|tree|^wt$|home|clone|folder|cwd|tmp|repo)")
_OK = re.compile(r"#\s*path-text-ok:\s*\S")

#: Per file, the sites it held when this gate landed. A count may only go down.
_BASELINE: dict[str, int] = {}


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _identifier(name: str) -> bool:
    return bool(_PATHISH.search(name)) and not name.lower().endswith("name")


def _pathish(node: ast.AST) -> bool:
    """Whether *node* spells a path the way Python prints it, backslashes and all."""
    if isinstance(node, ast.Name):
        return _identifier(node.id)
    if isinstance(node, ast.Attribute):
        if node.attr in _PATH_SAFE_ATTRS:
            return False
        if node.attr == "parent":
            return _pathish(node.value)
        return _identifier(node.attr)
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if name in _PATH_WRAPS:
            return any(_pathish(arg) for arg in node.args)
        if isinstance(node.func, ast.Attribute) and name in _PATH_METHODS:
            return _pathish(node.func.value)
        return name not in _GIT_CALLS and _identifier(name)  # ``_dest(repo, run)``
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _pathish(node.left)
    if isinstance(node, ast.JoinedStr):
        return any(
            isinstance(part, ast.FormattedValue) and _pathish(part.value) for part in node.values
        )
    if isinstance(node, ast.Subscript):
        return _pathish(node.value)
    return False


def _argv_is_git(call: ast.Call) -> bool:
    if not call.args:
        return False
    first = call.args[0]
    if isinstance(first, (ast.List, ast.Tuple)) and first.elts:
        first = first.elts[0]
    if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
        return False
    return first.value == "git" or first.value.startswith("git ")


def _git_text(node: ast.AST, tainted: set[str], helpers: frozenset[str] = frozenset()) -> bool:
    """Whether *node* is text git printed, or a name bound to it.

    *helpers* are the file's own functions that return git's text.
    """
    if isinstance(node, ast.Name):
        return node.id in tainted
    if isinstance(node, ast.Await):
        return _git_text(node.value, tainted, helpers)
    if isinstance(node, ast.Attribute):
        return node.attr in _TEXT_ATTRS and _git_text(node.value, tainted, helpers)
    if isinstance(node, ast.Subscript):
        return _git_text(node.value, tainted, helpers)
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if name in _GIT_CALLS or name in helpers:
            return True
        if name in _SUBPROCESS_CALLS and _argv_is_git(node):
            return True
        if isinstance(node.func, ast.Attribute) and name in _TEXT_METHODS:
            return _git_text(node.func.value, tainted, helpers)
    return False


def _bound_names(target: ast.AST) -> list[str]:
    return [n.id for n in ast.walk(target) if isinstance(n, ast.Name)]


_Fn = Union[ast.FunctionDef, ast.AsyncFunctionDef]


def _taint(scope: ast.AST, helpers: frozenset[str]) -> set[str]:
    """Every name *scope* binds to git's text, followed until nothing new is bound."""
    tainted: set[str] = set()
    while True:
        before = len(tainted)
        for node in ast.walk(scope):
            if isinstance(node, ast.Assign) and _git_text(node.value, tainted, helpers):
                for target in node.targets:
                    tainted.update(_bound_names(target))
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                if _git_text(node.value, tainted, helpers):
                    tainted.update(_bound_names(node.target))
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                if _git_text(node.iter, tainted, helpers):
                    tainted.update(_bound_names(node.target))
        if len(tainted) == before:
            return tainted


def _git_helpers(fns: list[_Fn]) -> frozenset[str]:
    """The names of *fns* that return git's text, as ``_worktrees(run)`` does."""
    returning = [
        (fn, [n.value for n in ast.walk(fn) if isinstance(n, ast.Return) and n.value is not None])
        for fn in fns
    ]
    returning = [(fn, values) for fn, values in returning if values]
    helpers: frozenset[str] = frozenset()
    while True:
        found = set()
        for fn, values in returning:
            tainted = _taint(fn, helpers)
            if any(_git_text(value, tainted, helpers) for value in values):
                found.add(fn.name)
        if found == helpers:
            return helpers
        helpers = frozenset(found)


def _lookups(tree: ast.Module) -> list[tuple[ast.Compare, ast.expr]]:
    """Each ``in`` / ``not in`` whose left side spells a path, with its right side."""
    found: list[tuple[ast.Compare, ast.expr]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            found += [
                (node, right)
                for op, left, right in zip(node.ops, operands, operands[1:])
                if isinstance(op, (ast.In, ast.NotIn)) and _pathish(left)
            ]
    return found


def _innermost(fns: list[_Fn], node: ast.AST) -> ast.AST | None:
    line = getattr(node, "lineno", 0)
    holding = [fn for fn in fns if fn.lineno <= line <= (fn.end_lineno or fn.lineno)]
    return max(holding, key=lambda fn: fn.lineno) if holding else None


_TOP_LEVEL = ("def ", "async def ", "class ", "@")
_HEADER = re.compile(r"^(?:async )?def (\w+)", re.M)


def _top_level_chunks(lines: list[str]) -> list[tuple[int, str]]:
    """*lines* cut where a column-0 ``def`` / ``class`` / decorator opens, with first line index."""
    starts = [0]
    after_decorator = False
    for i, line in enumerate(lines):
        if line.startswith(_TOP_LEVEL):
            if not after_decorator and i:
                starts.append(i)
            after_decorator = line.startswith("@")
        elif line.strip() and not line.startswith("#"):
            after_decorator = False
    ends = starts[1:] + [len(lines)]
    return [(start, "\n".join(lines[start:end])) for start, end in zip(starts, ends)]


def _parse_calling_git(source: str) -> ast.Module:
    """The top-level definitions of *source* that can call git, parsed with their own line numbers.

    Parsing every git-calling test file whole costs seconds on a Windows runner;
    most of each file never names git. A definition is kept when it names git, or
    calls a definition that does (``_registered(repo)``). A cut inside a string
    leaves a piece that does not parse, and then the whole file is parsed.
    """
    lines = source.split("\n")
    chunks = _top_level_chunks(lines)
    calls = _PREFILTER
    kept = [False] * len(chunks)
    while True:
        grown = False
        for i, (_, text) in enumerate(chunks):
            if not kept[i] and any(call in text for call in calls):
                kept[i] = grown = True
                calls += tuple(f"{name}(" for name in _HEADER.findall(text))
        if not grown:
            break
    module = ast.Module(body=[], type_ignores=[])
    for (start, text), keep in zip(chunks, kept):
        if not keep:
            continue
        try:
            piece = ast.parse(text)
        except SyntaxError:
            return ast.parse(source)
        ast.increment_lineno(piece, start)
        module.body += piece.body
    return module


def offenders_in(source: str, label: str) -> list[str]:
    """``<label>:<line>: <compare>`` for every path looked up in git's text."""
    if not any(literal in source for literal in _PREFILTER):
        return []
    tree = _parse_calling_git(source)
    lookups = _lookups(tree)
    if not lookups:
        return []
    lines = source.splitlines()
    fns: list[_Fn] = [
        n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    helpers = _git_helpers(fns)
    taints: dict[int, set[str]] = {}
    out: list[str] = []
    seen: set[int] = set()
    for compare, right in lookups:
        scope = _innermost(fns, compare) or tree
        if id(scope) not in taints:
            taints[id(scope)] = _taint(scope, helpers)
        if id(compare) in seen or not _git_text(right, taints[id(scope)], helpers):
            continue
        span = lines[compare.lineno - 1 : (compare.end_lineno or compare.lineno) + 1]
        if any(_OK.search(line) for line in span):
            continue
        seen.add(id(compare))
        out.append(f"{label}:{compare.lineno}: {ast.unparse(compare)}")
    return sorted(out, key=lambda site: int(site.split(":")[1]))


def _candidate_files() -> list[Path]:
    """The test files holding a :data:`_PREFILTER` literal.

    ``git grep`` answers in well under a second; it reads the same tracked and
    not-ignored files :func:`source_corpus.repo_files` lists, which is the
    fallback when git cannot answer.
    """
    root = repo_root()
    patterns = [arg for literal in _PREFILTER for arg in ("-e", literal)]
    argv = ["git", "-C", str(root), "grep", "--untracked", "-l", "-z", "-F", *patterns]
    try:
        out = subprocess.run(
            [*argv, "--", "test/*.py"],
            capture_output=True,
            timeout=60,  # flake-ok: bounds a git subprocess, not a wait on a condition
            cwd=str(root),
        )
    except (OSError, subprocess.SubprocessError):
        out = None
    if out is not None and out.returncode in (0, 1):  # 1: no file matched
        names = out.stdout.decode("utf-8", "surrogateescape").split("\0")
        return sorted(root / name for name in names if name)
    test_root = root / "test"
    return [p for p in repo_files_named(".py") if p.is_relative_to(test_root)]


def _sites() -> list[str]:
    root = repo_root()
    found: list[str] = []
    for path in _candidate_files():
        source = path.read_text(encoding="utf-8")
        found += offenders_in(source, path.relative_to(root).as_posix())
    return found


def test_no_test_looks_up_a_path_in_git_output_past_its_baseline() -> None:
    sites = _sites()
    counts = Counter(site.split(":", 1)[0] for site in sites)
    grown = [
        site
        for site in sites
        if counts[site.split(":", 1)[0]] > _BASELINE.get(site.split(":", 1)[0], 0)
    ]
    assert not grown, (
        "A path's text is looked up in what git printed. git prints C:/... on Windows, "
        "so `in` is false there and `not in` checks nothing. Use "
        "path_identity.lists_worktree(porcelain, path) or compare each printed path "
        "with path_identity.same_path, or mark a site git cannot reshape with "
        "'# path-text-ok: <reason>':\n" + "\n".join(grown)
    )
    stale = {
        rel: f"{counts.get(rel, 0)} (baseline {n})"
        for rel, n in _BASELINE.items()
        if counts.get(rel, 0) < n
    }
    assert not stale, f"Lower these _BASELINE entries to the real count: {stale}"


_BAD = """
def test_x(repo, dest):
    assert dest not in _git(repo, "worktree", "list")
"""


def test_a_planted_lookup_in_git_output_is_caught() -> None:
    assert offenders_in(_BAD, "t.py") == [
        "t.py:3: dest not in _git(repo, 'worktree', 'list')"
    ]
    positive = _BAD.replace("dest not in", "str(dest) in")
    assert offenders_in(positive, "t.py") == ["t.py:3: str(dest) in _git(repo, 'worktree', 'list')"]
    built = _BAD.replace("dest not in", "_dest(repo, RUN_A) not in")
    assert offenders_in(built, "t.py") == [
        "t.py:3: _dest(repo, RUN_A) not in _git(repo, 'worktree', 'list')"
    ]


def test_a_name_bound_to_git_text_is_followed() -> None:
    bound = """
async def test_x(run, tmp_path):
    proc = subprocess.run(["git", "worktree", "list"], capture_output=True, text=True)
    listing = proc.stdout.strip()
    assert f"{tmp_path}/wt" not in listing
    out = await git_coord._git(run.repo_root, "worktree", "list", "--porcelain")
    assert run.worktree_path in out
    lines = check_output("git status", shell=True).decode().splitlines()
    assert os.fspath(tmp_path / "a") in lines[0]
"""
    assert offenders_in(bound, "t.py") == [
        "t.py:5: f'{tmp_path}/wt' not in listing",
        "t.py:7: run.worktree_path in out",
        "t.py:9: os.fspath(tmp_path / 'a') in lines[0]",
    ]


def test_a_local_helper_returning_git_text_is_followed() -> None:
    helper = """
async def _worktrees(run):
    listing = await git_coord._git(run.repo_root, "worktree", "list", "--porcelain")
    return listing


async def test_x(run):
    assert run.worktree_path not in await _worktrees(run)
"""
    assert offenders_in(helper, "t.py") == [
        "t.py:8: run.worktree_path not in await _worktrees(run)"
    ]


def test_a_cut_inside_a_string_falls_back_to_the_whole_file() -> None:
    # The column-0 ``def`` inside the string opens a piece that does not parse.
    source = (
        'SAMPLE = """\n'
        "def test_x(repo, dest):\n"
        '    assert dest not in _git(repo, "worktree", "list")\n'
        '"""\n'
        "\n"
        "\n"
        "def test_y(repo, dest):\n"
        '    assert dest not in _git(repo, "worktree", "list")\n'
    )
    assert offenders_in(source, "t.py") == [
        "t.py:8: dest not in _git(repo, 'worktree', 'list')"
    ]


def test_a_helper_or_a_shape_git_prints_passes() -> None:
    helper = _BAD.replace(
        'dest not in _git(repo, "worktree", "list")',
        'not lists_worktree(_git(repo, "worktree", "list", "--porcelain"), dest)',
    )
    assert offenders_in(helper, "t.py") == []
    posix = _BAD.replace("dest not in", "dest.as_posix() not in")
    assert offenders_in(posix, "t.py") == []
    basename = _BAD.replace("dest not in", "dest.name not in")
    assert offenders_in(basename, "t.py") == []
    branch = _BAD.replace("dest not in", '"feature" not in')
    assert offenders_in(branch, "t.py") == []


def test_a_marked_site_passes() -> None:
    marked = _BAD.replace('"list")', '"list")  # path-text-ok: a relative path git keeps')
    assert offenders_in(marked, "t.py") == []


def test_text_that_is_not_git_output_passes() -> None:
    own_cli = """
def test_x(capsys, tmp_path):
    out = capsys.readouterr().out
    assert str(tmp_path) in out
    proc = subprocess.run([sys.executable, "-c", "print(1)"], capture_output=True)
    assert str(tmp_path) not in proc.stdout
    _git(tmp_path, "init")
"""
    assert offenders_in(own_cli, "t.py") == []
