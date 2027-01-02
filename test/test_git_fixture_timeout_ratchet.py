"""Every git child a test starts through ``subprocess`` carries a ``timeout=``.

A fixture's ``git init``, ``git commit`` or ``git rev-parse`` with no timeout
waits forever on a stalled child (a lock held by a crashed run, a credential
prompt, a hung filesystem), and the xdist worker running it hangs with it until
the CI job's own timeout. With ``timeout=FALLBACK_TIMEOUT_SECS`` the child is
killed, ``subprocess.TimeoutExpired`` names the command, and only that one test
fails.

The scan reads every ``*.py`` under ``test/``, helper modules and conftests
included, and flags:

* a ``subprocess.run``, ``check_output``, ``check_call`` or ``call`` (through
  ``import subprocess``, an ``as`` alias, or ``from subprocess import``) with no
  ``timeout=`` keyword whose argv is a git command: a ``"git"`` string, a list
  or tuple whose first item is ``"git"``, or a name the same function binds to
  one (``argv = ["git", ...]``, ``for argv in (["git", ...], ...)``);
* a call with a git argv to a function or lambda the same file defines whose
  own ``subprocess`` call has no ``timeout=`` (``run("git", "add", ".")``
  through ``run = lambda *a: subprocess.run(a, ...)``).

It does not see an argv whose program is not the literal ``"git"``
(``shutil.which("git")``, a ``GIT`` constant), an argv built in another file,
a ``timeout`` passed only through a ``**`` splat, ``Popen`` or
``asyncio.create_subprocess_exec`` (neither takes ``timeout=``), or production
helpers a test calls (``local_review.run``). It skips the built-in apps'
``src/**/tests/`` suites: a fix to an app that ``adoption-pins.json`` pins lands
in the app's own repository first.
"""

from __future__ import annotations

import ast
import unicodedata
from pathlib import Path

import file_facts
import pytest
from source_corpus import untraced

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_git_fixture_timeout_ratchet")

_SPAWNS = frozenset({"run", "check_output", "check_call", "call"})
_Scope = ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda


def _is_git_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value == "git" or node.value.startswith("git ")
    if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
        first = node.elts[0]
        return isinstance(first, ast.Constant) and first.value == "git"
    return False


def _holds_git_literal(node: ast.AST) -> bool:
    return any(_is_git_literal(inner) for inner in ast.walk(node))


def _has_timeout(call: ast.Call) -> bool:
    return any(keyword.arg == "timeout" for keyword in call.keywords)


class _Scan:
    def __init__(self, tree: ast.Module) -> None:
        self.modules: set[str] = set()
        self.bare: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "subprocess":
                        self.modules.add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                for alias in node.names:
                    if alias.name in _SPAWNS:
                        self.bare.add(alias.asname or alias.name)
        self.unbounded_wrappers = self._unbounded_wrappers(tree)

    def is_spawn(self, call: ast.Call) -> bool:
        func = call.func
        if isinstance(func, ast.Attribute):
            return (
                func.attr in _SPAWNS
                and isinstance(func.value, ast.Name)
                and func.value.id in self.modules
            )
        return isinstance(func, ast.Name) and func.id in self.bare

    def _unbounded_wrappers(self, tree: ast.Module) -> set[str]:
        bodies: list[tuple[str, ast.AST]] = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                bodies.append((node.name, node))
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Lambda):
                bodies.extend(
                    (target.id, node.value)
                    for target in node.targets
                    if isinstance(target, ast.Name)
                )
        return {
            name
            for name, body in bodies
            if any(
                isinstance(inner, ast.Call) and self.is_spawn(inner) and not _has_timeout(inner)
                for inner in ast.walk(body)
            )
        }


def _argv(call: ast.Call) -> ast.AST | None:
    if call.args:
        return call.args[0]
    return next((keyword.value for keyword in call.keywords if keyword.arg == "args"), None)


def _own_nodes(scope: _Scope) -> list[ast.AST]:
    """The nodes of *scope* outside any function or lambda nested in it."""
    found: list[ast.AST] = []
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        found.append(node)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            pending.extend(ast.iter_child_nodes(node))
    return found


def _git_names(scope: _Scope) -> set[str]:
    names: set[str] = set()
    for node in _own_nodes(scope):
        if isinstance(node, ast.Assign) and _holds_git_literal(node.value):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, (ast.For, ast.AsyncFor)) and _holds_git_literal(node.iter):
            if isinstance(node.target, ast.Name):
                names.add(node.target.id)
    return names


@file_facts.per_text
def unbounded_git_sites(source: str) -> list[int]:
    """Line numbers where *source* starts a git child with no ``timeout=``."""
    tree = ast.parse(source)
    scan = _Scan(tree)
    sites: set[int] = set()

    def visit(scope: _Scope, git_names: set[str]) -> None:
        for node in ast.iter_child_nodes(scope):
            _visit_node(node, git_names)

    def _visit_node(node: ast.AST, git_names: set[str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            visit(node, git_names | _git_names(node))
            return
        if isinstance(node, ast.Call) and not _has_timeout(node):
            argv = _argv(node)
            is_git = argv is not None and (
                _is_git_literal(argv) or (isinstance(argv, ast.Name) and argv.id in git_names)
            )
            wrapper = isinstance(node.func, ast.Name) and node.func.id in scan.unbounded_wrappers
            if is_git and (scan.is_spawn(node) or wrapper):
                sites.add(node.lineno)
        for child in ast.iter_child_nodes(node):
            _visit_node(child, git_names)

    visit(tree, _git_names(tree))
    return sorted(sites)


def _scanned_files(root: Path) -> list[Path]:
    return sorted((root / "test").rglob("*.py"))


def _offenders(root: Path) -> list[str]:
    offenders = []
    with untraced():
        for path in _scanned_files(root):
            source = path.read_text(encoding="utf-8")
            # A site needs a git literal and a spawn reached through an import of
            # ``subprocess``, so only a file spelling both can hold one. Python
            # NFKC-folds an identifier, not a string, so only the module name is
            # looked for in the folded text.
            if "'git" not in source and '"git' not in source:
                continue
            if "subprocess" not in source and "subprocess" not in unicodedata.normalize(
                "NFKC", source
            ):
                continue
            rel = path.relative_to(root).as_posix()
            offenders.extend(f"{rel}:{line}" for line in unbounded_git_sites(source))
    return offenders


def test_every_git_child_a_test_starts_has_a_timeout() -> None:
    offenders = _offenders(ROOT)
    assert offenders == [], (
        "these git subprocess calls have no timeout, so a stalled child hangs the xdist "
        "worker; pass timeout=FALLBACK_TIMEOUT_SECS from kiro_crew.testing.wait: "
        + ", ".join(offenders)
    )


def test_the_scan_reads_test_helpers_and_conftests() -> None:
    files = _scanned_files(ROOT)
    assert ROOT / "test" / "test_api_file_diff.py" in files
    assert ROOT / "test" / "git_repo_templates.py" in files
    assert ROOT / "test" / "conftest.py" in files


_UNBOUNDED = {
    "list_argv": 'import subprocess\nsubprocess.run(["git", "init"], check=True)\n',
    "check_output": "import subprocess\nsubprocess.check_output(('git', 'rev-parse', 'HEAD'))\n",
    "alias": 'import subprocess as sp\nsp.run(["git", "add", "."])\n',
    "from_import": 'from subprocess import check_call\ncheck_call(["git", "status"])\n',
    "shell_string": 'import subprocess\nsubprocess.run("git log", shell=True)\n',
    "args_keyword": 'import subprocess\nsubprocess.run(args=["git", "init"])\n',
    "bound_name": 'import subprocess\ndef f():\n    argv = ["git", "init"]\n    subprocess.run(argv)\n',
    "loop_name": (
        "import subprocess\n"
        "def f():\n"
        '    for argv in (["git", "init"], ["git", "commit"]):\n'
        "        subprocess.run(argv)\n"
    ),
    "def_wrapper": (
        "import subprocess\n"
        "def run(*argv):\n"
        "    return subprocess.run(argv, capture_output=True)\n"
        'run("git", "add", ".")\n'
    ),
    "lambda_wrapper": (
        "import subprocess\n"
        "run = lambda *a: subprocess.run(a, check=True)\n"
        'run("git", "init")\n'
    ),
}

_BOUNDED = {
    "list_argv": 'import subprocess\nsubprocess.run(["git", "init"], timeout=60)\n',
    "def_wrapper": (
        "import subprocess\n"
        "def run(*argv):\n"
        "    return subprocess.run(argv, timeout=60)\n"
        'run("git", "add", ".")\n'
    ),
    "not_git": 'import subprocess\nsubprocess.run(["npm", "test"])\n',
    "not_subprocess": 'import local_review\nlocal_review.run(["git", "show"])\n',
    "other_scope_name": (
        "import subprocess\n"
        'def f():\n    argv = ["git", "init"]\n'
        "def g(argv):\n    subprocess.run(argv)\n"
    ),
}


@pytest.mark.parametrize("shape", sorted(_UNBOUNDED))
def test_a_planted_unbounded_git_call_is_caught(shape: str) -> None:
    assert unbounded_git_sites(_UNBOUNDED[shape]), shape


@pytest.mark.parametrize("shape", sorted(_BOUNDED))
def test_a_bounded_or_unrelated_call_passes(shape: str) -> None:
    assert unbounded_git_sites(_BOUNDED[shape]) == [], shape


@pytest.mark.parametrize("rel", ["test/test_planted.py", "test/sub/planted_helpers.py"])
def test_a_planted_file_is_caught_then_cleared(tmp_path: Path, rel: str) -> None:
    planted = tmp_path / rel
    planted.parent.mkdir(parents=True)
    planted.write_text(_UNBOUNDED["list_argv"], encoding="utf-8")
    assert _offenders(tmp_path) == [f"{rel}:2"]
    planted.write_text(_BOUNDED["list_argv"], encoding="utf-8")
    assert _offenders(tmp_path) == []


def test_a_module_name_python_folds_to_subprocess_is_caught(tmp_path: Path) -> None:
    """U+017F is an ``s`` to the parser, so this file imports ``subprocess``."""
    planted = tmp_path / "test" / "test_folded.py"
    planted.parent.mkdir()
    planted.write_text('from subproce\u017fs import run\nrun(["git", "init"])\n', encoding="utf-8")
    assert _offenders(tmp_path) == ["test/test_folded.py:2"]
