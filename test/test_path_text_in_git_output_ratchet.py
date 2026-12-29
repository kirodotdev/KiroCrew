r"""Ratchet: a test does not look for a path's text in what git printed.

git prints a path its own way. On Windows ``git worktree list`` (plain or
``--porcelain``), ``git rev-parse --show-toplevel`` and the rest print
``C:/Users/...`` with forward slashes, while ``str(path)`` is ``C:\Users\...``.
So ``str(path) in git_output`` is false there for a path git did print, and
``str(path) not in git_output`` is true for one it printed too: the negative
assert passes on the Windows shards without checking anything.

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

A name the function binds to ``Path(...)``, or a parameter annotated ``Path``,
spells a path whatever it is called; a name bound to git's text holds it until
it is bound to something else.

:data:`_BASELINE` sets, per file, how many sites it may hold; a file not listed
is held to zero, and an entry above the real count fails until it is lowered. The rule and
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

from source_corpus import repo_files_named, repo_root

#: Test helpers that run git and hand back what it printed.
_GIT_CALLS = frozenset(
    {
        "git",
        "_git",
        "run_git",
        "_run_git",
        "git_run",
        "_git_run",
        "plain_git",
        "real_git",
        "_real_git",
    }
)
#: ``subprocess`` entry points whose first argument (or ``args=``) is the argv.
_SUBPROCESS_CALLS = frozenset({"run", "check_output", "Popen", "create_subprocess_exec"})
#: Text a file must hold to call git at all, as one extended regex both ``git grep -E``
#: and :mod:`re` read, because parsing every test file costs seconds on a Windows
#: runner. The last branch is a shell string (``check_output("git status")``).
_PREFILTER = "|".join(
    [
        *(f"{name}\\(" for name in sorted(_GIT_CALLS)),
        "[\"']git[\"']",
        f"({'|'.join(sorted(_SUBPROCESS_CALLS))})\\([\"']git ",
    ]
)
_PREFILTER_RE = re.compile(_PREFILTER)


def _names_git(text: str) -> bool:
    # The substring test first: the regex alone costs a second over the corpus.
    return "git" in text and bool(_PREFILTER_RE.search(text))


_TEXT_ATTRS = frozenset({"stdout", "stderr", "output"})
_TEXT_METHODS = frozenset(
    {"strip", "rstrip", "lstrip", "decode", "lower", "casefold", "splitlines", "split"}
)
#: Calls whose result is the path, or its text, as Python spells it.
_PATH_WRAPS = frozenset(
    {"str", "fspath", "Path", "PurePath", "abspath", "realpath", "normpath", "dirname", "join"}
)
#: Constructors whose result is a path whatever they are given.
_PATH_TYPES = frozenset({"Path", "PurePath", "PureWindowsPath", "WindowsPath"})
#: `os` / `os.path` calls that return a path whatever they are given.
_PATH_RESULTS = frozenset({"fspath", "abspath", "realpath", "normpath"})
_PATH_METHODS = frozenset({"resolve", "absolute", "joinpath", "with_name", "with_suffix", "lower"})
#: Parts of a path git cannot reshape: its last component, or a spelling git prints.
_PATH_SAFE_ATTRS = frozenset({"name", "stem", "suffix"})
_PATHISH = re.compile(r"(?i)(path|dir|dest|root|tree|^wt$|home|clone|folder|cwd|tmp|repo)")
#: Name endings that say the value is a label, not a path (``repo_id``, ``dir_name``).
_LABEL_ENDINGS = ("name", "id", "ids", "url", "sha", "ref", "branch", "slug")
_OK = re.compile(r"#\s*path-text-ok:\s*\S")
#: A line holding only closing brackets (and a comment) still belongs to the compare.
_CLOSING_LINE = re.compile(r"^\s*[)\]}]+[:,]?\s*(#.*)?$")

#: Per file, the sites it may still hold. A count may only go down: lower an entry
#: when a site is fixed, and a file not listed is held to zero.
_BASELINE: dict[str, int] = {}


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _identifier(name: str) -> bool:
    low = name.lower()
    return bool(_PATHISH.search(name)) and not low.endswith(_LABEL_ENDINGS)


def _pathish(node: ast.AST, paths: frozenset[str] = frozenset()) -> bool:
    """Whether *node* spells a path the way Python prints it, backslashes and all.

    *paths* are the scope's names bound to a path whatever they are called.
    """
    if isinstance(node, ast.Name):
        return node.id in paths or _identifier(node.id)
    if isinstance(node, ast.Attribute):
        if node.attr in _PATH_SAFE_ATTRS:
            return False
        if node.attr == "parent":
            return _pathish(node.value, paths)
        return _identifier(node.attr)
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if name in _PATH_TYPES or name in _PATH_RESULTS:
            return True
        if name in _PATH_WRAPS:
            return any(_pathish(arg, paths) for arg in node.args)
        if isinstance(node.func, ast.Attribute) and name in _PATH_METHODS:
            return _pathish(node.func.value, paths)
        return name not in _GIT_CALLS and _identifier(name)  # ``_dest(repo, run)``
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        joined = isinstance(node.right, ast.Constant) and isinstance(node.right.value, str)
        return joined or _pathish(node.left, paths)  # `base / "x"` is a path
    if isinstance(node, ast.JoinedStr):
        return any(
            isinstance(part, ast.FormattedValue) and _pathish(part.value, paths)
            for part in node.values
        )
    if isinstance(node, ast.Subscript):
        return _pathish(node.value, paths)
    return False


def _argv_is_git(call: ast.Call) -> bool:
    argv = call.args[0] if call.args else None
    for keyword in call.keywords:
        if keyword.arg == "args":
            argv = keyword.value
    if isinstance(argv, (ast.List, ast.Tuple)) and argv.elts:
        argv = argv.elts[0]
    if not (isinstance(argv, ast.Constant) and isinstance(argv.value, str)):
        return False
    return argv.value == "git" or argv.value.startswith("git ")


def _bound_names(target: ast.AST) -> list[str]:
    return [n.id for n in ast.walk(target) if isinstance(n, ast.Name)]


def _binding(node: ast.AST) -> tuple[float, list[str], ast.expr] | None:
    """``(line, names, value)`` when *node* binds names, else ``None``."""
    if isinstance(node, ast.Assign):
        names = [n for target in node.targets for n in _bound_names(target)]
        return node.lineno, names, node.value
    if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
        return node.lineno, _bound_names(node.target), node.value
    if isinstance(node, (ast.For, ast.AsyncFor)):
        return node.lineno, _bound_names(node.target), node.iter
    if isinstance(node, ast.comprehension):
        # Bound before the comprehension's own line reads it.
        return node.iter.lineno - 0.5, _bound_names(node.target), node.iter
    return None


class _Facts:
    """What one function (or the module) holds directly, outside its nested functions."""

    def __init__(self, node: ast.AST) -> None:
        self.node = node
        self.compares: list[ast.Compare] = []
        self.bindings: list[tuple[float, list[str], ast.expr]] = []
        self.returns: list[ast.Return] = []


#: Nodes with nothing below them this ratchet reads; skipping them halves the walk.
_LEAVES = (
    ast.Name,
    ast.Constant,
    ast.expr_context,
    ast.operator,
    ast.unaryop,
    ast.cmpop,
    ast.boolop,
    ast.alias,
)
_BINDERS = (ast.Assign, ast.AnnAssign, ast.NamedExpr, ast.For, ast.AsyncFor, ast.comprehension)


def _collect(tree: ast.Module) -> list[_Facts]:
    """Every scope of *tree* with its compares, bindings and returns, in one pass."""
    module = _Facts(tree)
    scopes = [module]
    stack: list[tuple[ast.AST, _Facts]] = [(tree, module)]
    while stack:
        node, facts = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _LEAVES):
                continue
            here = facts
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                here = _Facts(child)
                scopes.append(here)
            elif isinstance(child, ast.Compare):
                if any(isinstance(op, (ast.In, ast.NotIn)) for op in child.ops):
                    facts.compares.append(child)
            elif isinstance(child, ast.Return):
                facts.returns.append(child)
            elif isinstance(child, _BINDERS):
                binding = _binding(child)
                if binding is not None:
                    facts.bindings.append(binding)
            stack.append((child, here))
    return scopes


class _Scope:
    """What one scope binds: git's text by line, and its path names."""

    def __init__(self, facts: _Facts, helpers: frozenset[str]) -> None:
        self.helpers = helpers
        bindings = sorted(facts.bindings, key=lambda binding: binding[0])
        fn = facts.node
        paths: set[str] = set()
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            paths = {
                arg.arg
                for arg in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs
                if isinstance(arg.annotation, ast.Name) and arg.annotation.id in _PATH_TYPES
            }
        for _, names, value in bindings:
            if isinstance(value, ast.Call) and _call_name(value) in _PATH_TYPES:
                paths.update(names)
        self.paths = frozenset(paths)
        #: Per name, ``(line, is git's text)`` for each binding, in line order.
        self.text: dict[str, list[tuple[float, bool]]] = {}
        while True:
            text: dict[str, list[tuple[float, bool]]] = {}
            for line, names, value in bindings:
                is_git = self.git_text(value, line)
                for name in names:
                    text.setdefault(name, []).append((line, is_git))
            if text == self.text:
                return
            self.text = text

    def _bound_to_git(self, name: str, line: float) -> bool:
        before = [is_git for at, is_git in self.text.get(name, []) if at < line]
        return before[-1] if before else False

    def git_text(self, node: ast.AST, line: float) -> bool:
        """Whether *node*, read at *line*, is text git printed, or a name bound to it."""
        if isinstance(node, ast.Name):
            return self._bound_to_git(node.id, line)
        if isinstance(node, ast.Await):
            return self.git_text(node.value, line)
        if isinstance(node, ast.Attribute):
            return node.attr in _TEXT_ATTRS and self.git_text(node.value, line)
        if isinstance(node, ast.Subscript):
            return self.git_text(node.value, line)
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name in _GIT_CALLS or name in self.helpers:
                return True
            if name in _SUBPROCESS_CALLS and _argv_is_git(node):
                return True
            if isinstance(node.func, ast.Attribute) and name in _TEXT_METHODS:
                return self.git_text(node.func.value, line)
        return False


def _may_read_git(lines: list[str], facts: _Facts, helpers: frozenset[str]) -> bool:
    """Whether a function's text names git or one of *helpers*: else it holds no git text.

    The module is always read.
    """
    fn = facts.node
    if not isinstance(fn, ast.stmt):
        return True
    text = "\n".join(lines[fn.lineno - 1 : fn.end_lineno])
    return _names_git(text) or any(f"{name}(" in text for name in helpers)


def _git_helpers(scopes: list[_Facts], lines: list[str]) -> frozenset[str]:
    """The names of the functions that return git's text, as ``_worktrees(run)`` does."""
    returning = [
        facts
        for facts in scopes
        if isinstance(facts.node, (ast.FunctionDef, ast.AsyncFunctionDef)) and facts.returns
    ]
    helpers: frozenset[str] = frozenset()
    while True:
        found: set[str] = set()
        for facts in returning:
            if not _may_read_git(lines, facts, helpers):
                continue
            scope = _Scope(facts, helpers)
            node = facts.node
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                r.value is not None and scope.git_text(r.value, r.lineno + 1) for r in facts.returns
            ):
                found.add(node.name)
        if found == helpers:
            return helpers
        helpers = frozenset(found)


_TOP_LEVEL = ("def ", "async def ", "class ", "@")
_HEADER = re.compile(r"^(?:async )?def (\w+)", re.M)


def _top_level_chunks(lines: list[str]) -> list[tuple[int, str]]:
    """*lines* cut where a column-0 ``def`` / ``class`` / decorator opens, with first line index.

    A line is a cut only while every triple quote before it is closed, so no cut
    lands inside a docstring or a fixture string.

    shortcut: the quote count reads text, so an escaped triple quote inside a
    string shifts it; the cut that follows then fails to parse and the whole file
    is read.
    """
    starts = [0]
    after_decorator = False
    doubles = singles = 0
    for i, line in enumerate(lines):
        if line.startswith(_TOP_LEVEL) and doubles % 2 == 0 and singles % 2 == 0:
            if not after_decorator and i:
                starts.append(i)
            after_decorator = line.startswith("@")
        elif line[:1] not in ("", " ", "\t", "#", ")", "]", "}"):
            # Indented lines and closing brackets continue a multi-line decorator.
            after_decorator = False
        doubles += line.count('"""')
        singles += line.count("'''")
    ends = starts[1:] + [len(lines)]
    return [(start, "\n".join(lines[start:end])) for start, end in zip(starts, ends)]


def _parse_calling_git(source: str) -> ast.Module:
    """The top-level definitions of *source* that can call git, parsed with their own line numbers.

    Parsing every git-calling test file whole costs seconds on a Windows runner;
    most of each file never names git. A definition is kept when it names git, or
    calls a definition that does (``_registered(repo)``). A piece that does not
    parse on its own makes the whole file parse instead.
    """
    lines = source.split("\n")
    chunks = _top_level_chunks(lines)
    calls: tuple[str, ...] = ()
    kept = [False] * len(chunks)
    while True:
        grown = False
        for i, (_, text) in enumerate(chunks):
            if not kept[i] and (_names_git(text) or any(c in text for c in calls)):
                kept[i] = grown = True
                calls += tuple(f"{name}(" for name in _HEADER.findall(text))
        if not grown:
            break
    module = ast.Module(body=[], type_ignores=[])
    for (start, text), keep in zip(chunks, kept):
        if not keep:
            continue
        try:
            # Leading newlines give the piece its own line numbers at no parse cost.
            piece = ast.parse("\n" * start + text)
        except SyntaxError:
            return ast.parse(source)
        module.body += piece.body
    return module


def _marked(lines: list[str], node: ast.expr) -> bool:
    """Whether a line of *node*, or a closing-bracket line right after it, holds the marker."""
    end = node.end_lineno or node.lineno
    span = lines[node.lineno - 1 : end]
    if end < len(lines) and _CLOSING_LINE.match(lines[end]):
        span.append(lines[end])
    return any(_OK.search(line) for line in span)


def offenders_in(source: str, label: str) -> list[str]:
    """``<label>:<line>: <compare>`` for every path looked up in git's text."""
    if not _names_git(source):
        return []
    scopes = _collect(_parse_calling_git(source))
    if not any(facts.compares for facts in scopes):
        return []
    lines = source.split("\n")
    helpers = _git_helpers(scopes, lines)
    out: list[str] = []
    for facts in scopes:
        if not facts.compares or not _may_read_git(lines, facts, helpers):
            continue
        scope = _Scope(facts, helpers)
        for compare in facts.compares:
            operands = [compare.left, *compare.comparators]
            if not any(
                isinstance(op, (ast.In, ast.NotIn))
                and _pathish(left, scope.paths)
                and scope.git_text(right, compare.lineno)
                for op, left, right in zip(compare.ops, operands, operands[1:])
            ):
                continue
            if not _marked(lines, compare):
                out.append(f"{label}:{compare.lineno}: {ast.unparse(compare)}")
    return sorted(out, key=lambda site: int(site.split(":")[1]))


def _candidate_files() -> list[Path]:
    """The test files :data:`_PREFILTER` matches.

    ``git grep`` answers in well under a second; it reads the same tracked and
    not-ignored files :func:`source_corpus.repo_files` lists, which is the
    fallback when git cannot answer.
    """
    root = repo_root()
    argv = ["git", "-C", str(root), "grep", "--untracked", "-l", "-z", "-E", "-e", _PREFILTER]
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
    assert offenders_in(_BAD, "t.py") == ["t.py:3: dest not in _git(repo, 'worktree', 'list')"]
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
    found = any(str(tmp_path) in line for line in out.splitlines())
"""
    assert offenders_in(bound, "t.py") == [
        "t.py:5: f'{tmp_path}/wt' not in listing",
        "t.py:7: run.worktree_path in out",
        "t.py:9: os.fspath(tmp_path / 'a') in lines[0]",
        "t.py:10: str(tmp_path) in line",
    ]


def test_a_shell_string_or_keyword_argv_alone_is_followed() -> None:
    shell = """
def test_x(tmp_path):
    assert str(tmp_path) not in check_output("git worktree list", shell=True).decode()
"""
    assert offenders_in(shell, "t.py") == [
        "t.py:3: str(tmp_path) not in check_output('git worktree list', shell=True).decode()"
    ]
    keyword = """
def test_x(tmp_path):
    out = subprocess.run(args=['git', 'status'], capture_output=True, text=True).stdout
    assert str(tmp_path) not in out
"""
    assert offenders_in(keyword, "t.py") == ["t.py:4: str(tmp_path) not in out"]


def test_a_name_bound_to_a_path_is_a_path() -> None:
    bound = """
def test_x(tmp_path, q: Path, s):
    p = Path(tmp_path, "x")
    assert str(p) not in _git(tmp_path, "worktree", "list")
    assert os.fspath(q / "y") in _git(tmp_path, "worktree", "list")
    assert os.fspath(s) in _git(tmp_path, "worktree", "list")
    assert str(s / "z") in _git(tmp_path, "worktree", "list")
"""
    assert offenders_in(bound, "t.py") == [
        "t.py:4: str(p) not in _git(tmp_path, 'worktree', 'list')",
        "t.py:5: os.fspath(q / 'y') in _git(tmp_path, 'worktree', 'list')",
        "t.py:6: os.fspath(s) in _git(tmp_path, 'worktree', 'list')",
        "t.py:7: str(s / 'z') in _git(tmp_path, 'worktree', 'list')",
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


def test_a_def_inside_a_string_is_not_a_cut() -> None:
    # Two column-0 ``def`` lines inside one string: the piece between them would
    # parse alone, so a cut there would read the fixture as code.
    source = (
        'SAMPLE = """\n'
        "def test_x(repo, dest):\n"
        "    pass\n"
        "def test_z(repo, dest):\n"
        '    assert dest not in _git(repo, "worktree", "list")\n'
        "def test_w():\n"
        '"""\n'
        "\n"
        "\n"
        "def test_y(repo, dest):\n"
        '    assert dest not in _git(repo, "worktree", "list")\n'
    )
    assert offenders_in(source, "t.py") == ["t.py:11: dest not in _git(repo, 'worktree', 'list')"]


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
    label = _BAD.replace("dest not in", "repo_id not in")
    assert offenders_in(label, "t.py") == []


def test_a_marked_site_passes_and_marks_only_itself() -> None:
    marked = _BAD.replace('"list")', '"list")  # path-text-ok: a relative path git keeps')
    assert offenders_in(marked, "t.py") == []
    split = _BAD.replace(
        '    assert dest not in _git(repo, "worktree", "list")\n',
        "    assert (\n"
        '        dest not in _git(repo, "worktree", "list")\n'
        "    )  # path-text-ok: a relative path git keeps\n",
    )
    assert offenders_in(split, "t.py") == []
    adjacent = _BAD.replace(
        '"list")\n',
        '"list")\n    assert dest not in _git(repo, "branch")  # path-text-ok: no path\n',
    )
    assert offenders_in(adjacent, "t.py") == ["t.py:3: dest not in _git(repo, 'worktree', 'list')"]


def test_text_that_is_not_git_output_passes() -> None:
    own_cli = """
def test_x(capsys, tmp_path):
    out = _git(tmp_path, "worktree", "list")
    out = capsys.readouterr().out
    assert str(tmp_path) in out
    proc = subprocess.run([sys.executable, "-c", "print(1)"], capture_output=True)
    assert str(tmp_path) not in proc.stdout
"""
    assert offenders_in(own_cli, "t.py") == []
