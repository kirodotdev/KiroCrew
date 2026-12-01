"""Green freshness is measured on real commits, not on a mocked diff.

``green_age.py`` answers one question -- did ``origin/main`` move in files this
PR also touches since the commit this head's CI ran on? -- and every part of the
answer comes from git: which files the base gained, which files the branch owns,
and the content of a moved file on the base. A test that stubbed git would be
asserting the stub's shape rather than git's, so the cases below run against two
real repositories on disk: an ``upstream`` that the base branch moves in, and a
``work`` clone that carries the feature branch.

One case per overlap class, one negative, and one environment error, because the
four classes are the whole of the script's judgement. Each class was
mutation-checked while it was written: disabling its branch in
``classify_overlap`` turns exactly one of these tests red and leaves the others
green.
"""

from __future__ import annotations

import functools
import re
import subprocess
from pathlib import Path
from types import ModuleType, SimpleNamespace

import git_repo_templates
import pytest
import source_corpus
from skill_script_helpers import load_skill_script, skill_text

ROOT = Path(__file__).resolve().parents[1]
_SKILL_DIR = ROOT / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "kirocrew-prepare-pr"
SCRIPT = _SKILL_DIR / "scripts" / "green_age.py"

repo_templates = git_repo_templates.repo_templates  # the fixture, bound for this module


@pytest.fixture()
def mod() -> ModuleType:
    return load_skill_script("prepare_pr_green_age", SCRIPT)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout.strip()


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(root: Path, message: str) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def _identify(root: Path) -> None:
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Green Age Test")


class Pair:
    """An upstream repository and a clone of it, both real."""

    def __init__(self, upstream: Path, work: Path) -> None:
        self.upstream = upstream
        self.work = work

    def base_gains(self, files: dict[str, str], message: str = "base moves") -> str:
        for rel, text in files.items():
            _write(self.upstream, rel, text)
        return _commit(self.upstream, message)

    def branch_changes(self, files: dict[str, str], message: str = "branch work") -> str:
        _git(self.work, "switch", "-q", "-c", "feature")
        for rel, text in files.items():
            _write(self.work, rel, text)
        return _commit(self.work, message)


@pytest.fixture()
def pair(tmp_path: Path, repo_templates) -> Pair:
    """An upstream on ``main`` with one commit, plus a clone of it.

    The seed tree carries the two shapes the classes need: a module directory
    under ``src/kiro_crew/`` and a sibling test directory. Built once and
    copied per test; the copied clone's remote is the copied upstream.
    """
    repo_templates.copy(_build_pair, tmp_path)
    return Pair(tmp_path / "upstream", tmp_path / "work")


def _build_pair(tmp_path: Path) -> None:
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init", "-q", "-b", "main")
    _identify(upstream)
    _write(upstream, "src/kiro_crew/ledger/store.py", "VALUE = 1\n")
    _write(upstream, "src/kiro_crew/ledger/kinds.py", "KINDS = ()\n")
    _write(upstream, "src/kiro_crew/chat/runner.py", "def go():\n    return 1\n")
    _write(upstream, "docs/readme.md", "hello\n")
    _commit(upstream, "seed")

    _git(tmp_path, "clone", "-q", str(upstream), "work")
    _identify(tmp_path / "work")


def _git_runs_in(mod: ModuleType, monkeypatch, cwd: Path) -> None:
    """Pin every spawn the script issues to ``cwd``, at the seam the script reads.

    ``green_age.run()`` is a CLI runner whose contract is "git in the invoking
    cwd": it passes no ``cwd=`` of its own, and that ``cwd=None`` descriptor is
    deliberate and stays (test-hygiene class 7, "what not to re-derive"). Left
    alone, the ``git`` it spawns would inherit the pytest worker's cwd -- this
    checkout -- and answer about the wrong repository. The spawn is the one
    ``subprocess.run`` call in ``run()``, reached through the module's own
    ``subprocess`` binding, so that binding is replaced with one whose ``run``
    carries ``cwd``: the body of ``run()`` -- the ``which`` resolution, the
    decode, the ``OSError`` mapping -- executes unchanged, and every descriptor
    it opens names the scratch directory instead of relying on the process cwd.
    A ``chdir`` alone would place the process there too, but leaves the
    descriptor itself ``cwd=None``, which a per-spawn probe cannot tell from a
    spawn that really did run in the checkout. The binding swap alone covers
    only spawns that go through it: a ``from subprocess import run`` at module
    level, an ``os.popen`` or a helper module would still inherit the worker's
    cwd -- this checkout -- and answer. So BOTH are set: the binding for the
    descriptor the probe reads, the process cwd for the spawns it cannot see.
    """
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(
        mod, "subprocess", SimpleNamespace(run=functools.partial(subprocess.run, cwd=str(cwd)))
    )


def _run_main(mod: ModuleType, monkeypatch, pair: Pair, *argv: str) -> int:
    """Run the script's ``main`` against the work clone (see ``_git_runs_in``)."""
    _git_runs_in(mod, monkeypatch, pair.work)
    return mod.main(list(argv))


def _summary(mod: ModuleType) -> dict:
    """The same dict `pr_status.py` embeds, read where the CLI cannot show it.

    `green_age.py` has no `--json`: its only machine-readable consumer is
    `pr_status.py`, which imports `summarize()` and publishes the dict as
    `advisory.green_age`. The tests read the function the same way, so nothing is
    asserted through a flag no shipped caller passes.
    """
    return mod.summarize()


# --- the four overlap classes -------------------------------------------------


def test_same_file_edited_on_both_sides_is_stale(mod, monkeypatch, pair, capsys) -> None:
    """The most direct collision: the base changed a file this PR also changed."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    pair.base_gains({"src/kiro_crew/ledger/store.py": "VALUE = 3\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert payload["stale"] is True
    assert payload["commits"] == 1
    assert [(o["moved"], o["class"]) for o in payload["overlap"]] == [
        ("src/kiro_crew/ledger/store.py", "same-file")
    ]


def test_a_local_branch_named_like_the_remote_base_does_not_hide_its_move(
    mod, monkeypatch, pair, capsys
) -> None:
    """The base is read as ``refs/remotes/origin/main``. A short ``origin/main``
    resolves a local branch of that name first, and one left at the old base would
    read the base as unmoved and call this stale head fresh."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    _git(pair.work, "branch", "origin/main", "main")
    pair.base_gains({"src/kiro_crew/ledger/store.py": "VALUE = 3\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert payload["commits"] == 1


def test_a_non_ascii_sibling_is_stale_and_named_by_its_real_name(
    mod, monkeypatch, pair, capsys
) -> None:
    """Line output C-quotes ``kïnds.py`` with a leading double quote, so its
    directory never matched the PR's and a real collision read as fresh."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    pair.base_gains({"src/kiro_crew/ledger/kïnds.py": "KINDS = ('a',)\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [o["moved"] for o in payload["overlap"]] == ["src/kiro_crew/ledger/kïnds.py"]


def test_a_sibling_in_the_same_directory_is_stale(mod, monkeypatch, pair, capsys) -> None:
    """Two files in one module directory are one module's internals."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    pair.base_gains({"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["class"]) for o in payload["overlap"]] == [
        ("src/kiro_crew/ledger/kinds.py", "same-dir")
    ]


def test_a_moved_caller_importing_a_changed_module_is_stale(mod, monkeypatch, pair, capsys) -> None:
    """The moved file is a caller whose behaviour this PR redefines."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    pair.base_gains(
        {"src/kiro_crew/chat/runner.py": "from kiro_crew.ledger import store\n\nUSE = store\n"}
    )

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["class"]) for o in payload["overlap"]] == [
        ("src/kiro_crew/chat/runner.py", "import")
    ]
    # The class reports WHICH changed module the import reached, not the path.
    assert payload["overlap"][0]["mine"] == "kiro_crew.ledger.store"


def test_a_moved_test_named_for_a_changed_directory_is_stale(
    mod, monkeypatch, pair, capsys
) -> None:
    """The incident's own shape: no shared path component, no import at all.

    ``test/test_ledger_retention.py`` and ``src/kiro_crew/ledger/store.py`` share
    nothing a path or import check can see, yet the new test hand-writes the very
    payloads the changed module now validates.
    """
    _seed(pair, {"src/kiro_crew/__init__.py": "", "src/kiro_crew/ledger/__init__.py": ""})
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    pair.base_gains({"test/test_ledger_retention.py": "def test_x():\n    assert True\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["class"]) for o in payload["overlap"]] == [
        ("test/test_ledger_retention.py", "test-stem")
    ]
    # The stem names the package by its full path, which is what a reader acts on.
    assert payload["overlap"][0]["mine"] == "src/kiro_crew/ledger"


# --- the negative and the environment error ----------------------------------


def test_a_relative_import_resolves_against_the_moved_files_own_package(mod) -> None:
    """Skipping a relative import is a false FRESH, which is the dangerous direction.

    `src/kiro_crew/knowledge/retrieval.py` writing `from .._sqlite_compat import x`
    binds `kiro_crew._sqlite_compat`. A PR changing that module is a real overlap,
    and an unresolved relative import reports it as no overlap at all.
    """
    moved = "src/kiro_crew/knowledge/retrieval.py"

    found = mod.imported_modules("from .._sqlite_compat import x\n", moved)
    assert "kiro_crew._sqlite_compat" in found

    overlap = mod.classify_overlap(
        [moved],
        ["src/kiro_crew/_sqlite_compat.py"],
        lambda _p: "from .._sqlite_compat import x\n",
    )
    assert [(o["moved"], o["class"]) for o in overlap] == [(moved, "import")]


def test_relative_import_resolution_follows_pythons_own_rules(mod) -> None:
    package = "kiro_crew.knowledge"

    assert mod._package_of("src/kiro_crew/knowledge/retrieval.py") == package
    # __init__.py's own package is the directory it defines, not its parent.
    assert mod._package_of("src/kiro_crew/knowledge/__init__.py") == package
    assert mod._package_of("docs/readme.md") is None

    assert mod._resolve_relative(".sibling", package) == "kiro_crew.knowledge.sibling"
    assert mod._resolve_relative(".._sqlite_compat", package) == "kiro_crew._sqlite_compat"
    assert mod._resolve_relative(".", package) == package
    # Climbing to or past the root is not a real import, so it resolves to nothing
    # rather than to a top-level guess.
    assert mod._resolve_relative("...deep", package) == ""
    assert mod._resolve_relative("..x", None) == ""


_DEPENDENCY = "src/kiro_crew/taskq/dependency.py"
# taskq/dependency.py's only binding of its `adapters` subpackage, inside a
# function body: a bare relative import, so nothing names the module before
# `import`.
_DEPENDENCY_LOADER = (
    "def _load():\n    from . import adapters as _adapters_pkg\n    return _adapters_pkg\n"
)


def test_a_moved_caller_with_only_a_bare_relative_import_is_stale(
    mod, monkeypatch, pair, capsys
) -> None:
    """`from . import adapters` names its module after `import`, not after the dots.

    A regex that wanted an identifier after the dots never matched this line, so
    a moved `taskq/dependency.py` reaching a changed `taskq/adapters/github.py`
    only through it shares no directory and no test stem with it: the head read
    FRESH.
    """
    pair.branch_changes({"src/kiro_crew/taskq/adapters/github.py": "VALUE = 2\n"})
    pair.base_gains({_DEPENDENCY: _DEPENDENCY_LOADER})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["class"], o["mine"]) for o in payload["overlap"]] == [
        (_DEPENDENCY, "import", "kiro_crew.taskq.adapters.github")
    ]


def test_a_bare_relative_import_binds_each_named_submodule(mod) -> None:
    found = mod.imported_modules(_DEPENDENCY_LOADER, _DEPENDENCY)
    assert {"kiro_crew.taskq", "kiro_crew.taskq.adapters"} <= found
    # An alias is the local name, never a module.
    assert "kiro_crew.taskq._adapters_pkg" not in found

    # Each further dot climbs one package, as Python resolves it.
    facade = "def settle():\n    from .. import subagent as _facade\n"
    assert mod._parsed_imports(facade)
    assert {"kiro_crew", "kiro_crew.subagent"} <= mod.imported_modules(
        facade, "src/kiro_crew/subagent_manager/waves.py"
    )

    # A parenthesized list spans lines, and every name in it -- aliased or
    # commented -- binds its own submodule.
    text = "from .. import (\n    store,  # the queue\n    waits as w,\n)\n"
    found = mod.imported_modules(text, "src/kiro_crew/taskq/adapters/github.py")
    assert {"kiro_crew.taskq", "kiro_crew.taskq.store", "kiro_crew.taskq.waits"} <= found
    assert "kiro_crew.taskq.w" not in found

    # Climbing past the top is not a real import, so it binds nothing.
    assert mod.imported_modules("from ... import x\n", _DEPENDENCY) == set()


def test_a_bare_relative_name_that_is_no_module_reaches_the_packages_init(mod) -> None:
    """`from .. import helper` may name a function the package `__init__.py` defines."""
    found = mod.imported_modules("from .. import helper\n", "src/kiro_crew/taskq/dependency.py")

    assert mod._imports_touch(found, mod.dotted_module_paths(["src/kiro_crew/__init__.py"])) == (
        "kiro_crew"
    )
    # The root package entry reaches only the root's own __init__.py, never every
    # module below it.
    assert mod._imports_touch(found, {"kiro_crew.sel"}) == ""


def test_imports_are_read_from_the_syntax_tree_and_the_lines(mod) -> None:
    """Each spelling below is missed by one of the two readings alone."""
    path = "test/test_main_entrypoint.py"
    # A trailing comment on a plain import.
    assert "kiro_crew.__main__" in mod.imported_modules(
        "import kiro_crew.__main__  # noqa: F401\n", path
    )
    # A `)` inside a comment does not close a parenthesized list.
    text = "from kiro_crew import (\n    agent,  # loop (see #123)\n    sel,\n)\n"
    assert {"kiro_crew.agent", "kiro_crew.sel"} <= mod.imported_modules(text, path)
    # An import in a script a test hands to a child interpreter really runs.
    child = 'CHILD = """\nimport kiro_crew.vector_memory\n"""\nsubprocess.run([sys.executable, "-c", CHILD])\n'
    assert "kiro_crew.vector_memory" in mod.imported_modules(child, path)
    # A byte-order mark hides neither the parse nor the first line.
    assert "kiro_crew.ledger.store" in mod.imported_modules(
        "\ufefffrom kiro_crew.ledger import store\n", path
    )


def test_a_file_that_does_not_parse_is_still_scanned_line_by_line(mod) -> None:
    """Reading no imports out of an unparsable blob would be a false FRESH."""
    text = "def broken(:\n" + _DEPENDENCY_LOADER
    assert mod._parsed_imports(text) is None
    assert "kiro_crew.taskq.adapters" in mod.imported_modules(text, _DEPENDENCY)


def test_the_skill_states_the_loops_own_bounds() -> None:
    """The monitor bounds the loop while every stale verdict remains actionable."""
    skill = " ".join(skill_text((_SKILL_DIR / "SKILL.md")).split())

    assert "the re-sync cap is spent" not in skill
    assert "Re-sync budget reset" not in skill
    # Exit 30 does not get to jump the queue in front of a settling round.
    assert "does NOT override the no-push-while-runs-are-in-flight rule" in skill
    # Exit 2 satisfies no criterion and blocks none.
    assert "exit 2 satisfies this criterion no more than it blocks it" in skill
    assert "after **three consecutive** 2s report the reason and hand the PR over" in skill


def test_a_flat_directory_is_not_a_module(mod, monkeypatch, pair, capsys) -> None:
    """`test/` holds thousands of unrelated files, so sharing it proves nothing.

    Measured on this repository: without this rule a PR touching one test file read
    as STALE against every one of the 17 unrelated test files a few hours of `main`
    had moved. A rule that fires on every PR is a rule that gets switched off.
    """
    pair.branch_changes({"test/test_mine.py": "def test_mine():\n    assert True\n"})
    pair.base_gains({"test/test_something_else.py": "def test_x():\n    assert True\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_FRESH
    assert payload["overlap"] == []
    # The module directory below a source root still counts.
    assert mod._module_dir("src/kiro_crew/ledger/store.py") == "src/kiro_crew/ledger"
    assert mod._module_dir("test/test_mine.py") == ""
    assert mod._module_dir(".github/black-baseline.txt") == ""
    assert mod._module_dir("README.md") == ""


# A body long enough that git's rename detection pairs it with its renamed copy.
_CALLEE_BODY = "on: workflow_call\n" + "".join(f"# step {n}\n" for n in range(12))

# A tree's packages in the shapes main has: a top-level package, packages right
# under it, apps nested two levels down, two packages that end in `backend` and
# two that end in `workflows`.
_PACKAGES = [
    "src/kiro_crew/__init__.py",
    "src/kiro_crew/ledger/__init__.py",
    "src/kiro_crew/workflows/__init__.py",
    "src/kiro_crew/eval/__init__.py",
    "src/kiro_crew/eval/bench/__init__.py",
    "src/kiro_crew/apps/__init__.py",
    "src/kiro_crew/apps/builtins/__init__.py",
    "src/kiro_crew/apps/builtins/workflows/__init__.py",
    "src/kiro_crew/apps/builtins/aws_control/__init__.py",
    "src/kiro_crew/apps/builtins/aws_control/backend/__init__.py",
    "src/kiro_crew/apps/builtins/aws_control/crew/__init__.py",
    "src/kiro_crew/apps/builtins/meetings/__init__.py",
    "src/kiro_crew/apps/builtins/meetings/backend/__init__.py",
    "src/kiro_crew/dashboard/__init__.py",
    "src/kiro_crew/dashboard/state_parts/__init__.py",
]


def _seed(pair: Pair, files: dict[str, str]) -> None:
    """Commit ``files`` on main and fast-forward the work clone to them, so the
    feature branch starts from them."""
    pair.base_gains(files, "seed")
    _git(pair.work, "pull", "-q", "--ff-only")


@pytest.mark.parametrize(
    ("moved", "text"),
    [
        (".github/workflows/nightly.yml", "name: nightly\n"),
        ("test/test_workflows_inject.py", "def test_x():\n    assert True\n"),
        ("src/kiro_crew/workflows/runner.py", "def run():\n    return 1\n"),
        ("src/kiro_crew/ledger/store.py", "VALUE = 2\n"),
    ],
    ids=["another-workflow", "workflow-engine-test", "workflow-engine", "unrelated-module"],
)
def test_a_workflow_edit_stays_fresh_when_main_moves_a_file_it_does_not_use(
    mod, monkeypatch, pair, capsys, moved, text
) -> None:
    """`.github/workflows/` holds independent workflows, and its name is the engine's.

    A PR editing one workflow read STALE whenever main changed any other workflow
    file (same-dir), or any `test/test_workflows_*.py` test of the workflow engine
    in `src/kiro_crew/workflows/` (test-stem).
    """
    pair.branch_changes({".github/workflows/ci.yml": "name: ci\n"})
    pair.base_gains({moved: text})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_FRESH
    assert payload["overlap"] == []


@pytest.mark.parametrize(
    "caller",
    [".github/workflows/macos-on-demand.yml", ".github/workflows/new-caller.yml"],
    ids=["call-added-to-a-caller", "caller-added"],
)
def test_a_call_this_pr_writes_to_a_workflow_main_changed_is_stale(
    mod, monkeypatch, pair, capsys, caller
) -> None:
    """GitHub runs a `./` reusable workflow from its caller's own commit, so the caller
    this PR edits or adds runs main's new callee, which its green never ran. The call
    is only in this PR's copy of the caller."""
    callee = ".github/workflows/platform-tests.yml"
    _seed(
        pair,
        {callee: "on: workflow_call\n", ".github/workflows/macos-on-demand.yml": "name: macos\n"},
    )
    pair.branch_changes({caller: f"jobs:\n  tests:\n    uses: ./{callee}\n"})
    pair.base_gains({callee: "on: workflow_call\njobs: {}\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["mine"], o["class"]) for o in payload["overlap"]] == [
        (callee, caller, "same-dir")
    ]


def test_a_workflow_main_renames_and_this_pr_edits_is_stale(mod, monkeypatch, pair, capsys) -> None:
    """git reports a rename under its new path alone, which this PR's edit to the
    old path never meets; both sides of a rename are listed."""
    _seed(pair, {".github/workflows/ci.yml": _CALLEE_BODY})
    pair.branch_changes({".github/workflows/ci.yml": _CALLEE_BODY + "# this PR\n"})
    _git(pair.upstream, "mv", ".github/workflows/ci.yml", ".github/workflows/checks.yml")
    _commit(pair.upstream, "main renames ci.yml")

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["class"]) for o in payload["overlap"]] == [
        (".github/workflows/ci.yml", "same-file")
    ]


def test_a_workflow_main_renames_under_a_call_this_pr_adds_is_stale(
    mod, monkeypatch, pair, capsys
) -> None:
    """The call this PR adds names the old path, which main's rename removed."""
    callee = ".github/workflows/platform-tests.yml"
    caller = ".github/workflows/new-caller.yml"
    _seed(pair, {callee: _CALLEE_BODY})
    pair.branch_changes({caller: f"jobs:\n  tests:\n    uses: ./{callee}\n"})
    _git(pair.upstream, "mv", callee, ".github/workflows/platform.yml")
    _commit(pair.upstream, "main renames the called workflow")

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["mine"], o["class"]) for o in payload["overlap"]] == [
        (callee, caller, "same-dir")
    ]


def test_a_workflow_this_pr_renames_under_a_call_main_adds_is_stale(
    mod, monkeypatch, pair, capsys
) -> None:
    """Main's new caller names the old path, which this PR's rename removed."""
    callee = ".github/workflows/platform-tests.yml"
    _seed(pair, {callee: _CALLEE_BODY})
    _git(pair.work, "switch", "-q", "-c", "feature")
    _git(pair.work, "mv", callee, ".github/workflows/platform.yml")
    _commit(pair.work, "this PR renames the called workflow")
    pair.base_gains({".github/workflows/nightly.yml": f"jobs:\n  t:\n    uses: ./{callee}\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["mine"], o["class"]) for o in payload["overlap"]] == [
        (".github/workflows/nightly.yml", callee, "same-dir")
    ]


def test_each_workflow_is_read_at_most_once_per_reader(mod) -> None:
    """The base copy of every workflow involved, and this PR's copy of its own
    changed workflows only."""
    base_reads: list[str] = []
    head_reads: list[str] = []

    def read_base(path):
        base_reads.append(path)
        return ""

    def read_head(path):
        head_reads.append(path)
        return ""

    moved = [".github/workflows/a.yml", ".github/workflows/b.yml"]
    mine = [".github/workflows/c.yml", ".github/workflows/d.yml"]
    assert mod.classify_overlap(moved, mine, read_base, read_head) == []

    assert sorted(base_reads) == sorted(moved + mine)
    assert sorted(head_reads) == sorted(mine)


def test_the_workflow_engine_keeps_its_module_and_test_stem_overlaps(mod) -> None:
    """Only `.github/workflows/` is exempt: `src/kiro_crew/workflows/` is still a module.

    Another package ends in `workflows` too, but `workflows` is the engine's full
    spelling, which outranks the other package's short one."""
    moved = ["src/kiro_crew/workflows/runner.py", "test/test_workflows_inject.py"]
    mine = ["src/kiro_crew/workflows/engine.py"]
    facts = mod.tree_facts([*_PACKAGES, *moved, *mine])

    overlap = mod.classify_overlap(moved, mine, lambda path: "", facts=facts)

    assert [(o["moved"], o["mine"], o["class"]) for o in overlap] == [
        ("src/kiro_crew/workflows/runner.py", "src/kiro_crew/workflows/engine.py", "same-dir"),
        ("test/test_workflows_inject.py", "src/kiro_crew/workflows", "test-stem"),
    ]


def test_a_workflow_and_the_workflow_it_calls_still_overlap(mod) -> None:
    """A caller names the reusable workflow it runs, so the two change together,
    whichever side moved."""
    blobs = {
        ".github/workflows/macos-on-demand.yml": (
            "jobs:\n  tests:\n    uses: ./.github/workflows/platform-tests.yml\n"
        ),
        ".github/workflows/nightly.yml": "name: nightly\n",
        ".github/workflows/ci.yml": "jobs:\n  lint:\n    uses: ./.github/workflows/lint.yml\n",
    }

    def read(path):
        return blobs.get(path, "")

    callers = mod.classify_overlap(
        [".github/workflows/macos-on-demand.yml", ".github/workflows/nightly.yml"],
        [".github/workflows/platform-tests.yml"],
        read,
    )
    callees = mod.classify_overlap(
        [".github/workflows/lint.yml"], [".github/workflows/ci.yml"], read
    )

    assert [(o["moved"], o["mine"], o["class"]) for o in callers] == [
        (
            ".github/workflows/macos-on-demand.yml",
            ".github/workflows/platform-tests.yml",
            "same-dir",
        )
    ]
    assert [(o["moved"], o["mine"], o["class"]) for o in callees] == [
        (".github/workflows/lint.yml", ".github/workflows/ci.yml", "same-dir")
    ]


def test_a_package_or_an_action_under_github_is_still_one_module(mod) -> None:
    """Only `.github/workflows/` is flat: a package's lockfile, or an action's data
    file, changes together with the files beside it."""
    overlap = mod.classify_overlap(
        [".github/review-cli/package-lock.json", ".github/actions/seed/python-versions.txt"],
        [".github/review-cli/package.json", ".github/actions/seed/action.yml"],
        lambda path: "",
    )

    assert [(o["moved"], o["class"]) for o in overlap] == [
        (".github/actions/seed/python-versions.txt", "same-dir"),
        (".github/review-cli/package-lock.json", "same-dir"),
    ]


# --- one row each of the name-collision classes -------------------------------


def test_a_docs_edit_stays_fresh_when_main_moves_a_sibling_doc_or_a_ci_test(
    mod, monkeypatch, pair, capsys
) -> None:
    """`docs/ci/` is a set of separate documents, and `ci` names no package: a PR
    editing one of them read STALE for a sibling document it never links (same-dir)
    and for every `test/test_ci_*.py` test (test-stem)."""
    _seed(pair, {"docs/ci/i18n-gates.md": "# i18n\n"})
    pair.branch_changes({"docs/ci/harness-parity-gate.md": "# Harness parity\n"})
    pair.base_gains(
        {
            "docs/ci/i18n-gates.md": "# i18n gates\n",
            "test/test_ci_file_shards.py": "def test_x():\n    assert True\n",
        }
    )

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_FRESH
    assert payload["overlap"] == []


@pytest.mark.parametrize(
    ("moved", "changed"),
    [
        ("test/test_ci_file_shards.py", "scripts/ci/coverage_core.py"),
        ("test/test_workflows_inject.py", "website/src/pages/workflows/WorkflowsPage.tsx"),
        ("test/test_chat_history.py", "website/src/components/chat/Composer.tsx"),
    ],
    ids=["scripts-folder", "frontend-folder-a-package-shares", "frontend-folder"],
)
def test_a_stem_alone_reaches_no_folder_that_is_not_a_package(mod, moved, changed) -> None:
    """`ci`, `workflows` and `chat` also name folders of scripts and frontend code;
    without the test naming one, a stem reaches a Python package under `src/` only."""
    facts = mod.tree_facts([*_PACKAGES, moved, changed])

    assert mod.classify_overlap([moved], [changed], lambda path: "", facts=facts) == []


def test_a_shared_short_spelling_reaches_only_the_package_the_test_names(mod) -> None:
    """Two packages end in `backend`, so `test_backend_*` reaches one of them only
    from a test that names it."""
    changed = "src/kiro_crew/apps/builtins/meetings/backend/routes.py"
    facts = mod.tree_facts([*_PACKAGES, changed])
    blobs = {
        "test/test_backend_routes.py": "def test_x():\n    assert True\n",
        "test/test_backend_meetings.py": 'APP = "kiro_crew.apps.builtins.meetings.backend"\n',
    }

    overlap = mod.classify_overlap(list(blobs), [changed], blobs.get, facts=facts)

    assert [(o["moved"], o["mine"], o["class"]) for o in overlap] == [
        (
            "test/test_backend_meetings.py",
            "src/kiro_crew/apps/builtins/meetings/backend",
            "test-stem",
        )
    ]


@pytest.mark.parametrize(
    ("moved", "text", "changed", "folder"),
    [
        (
            "test/test_ci_runner_watchdog.py",
            '"""``scripts/ci/runner_watchdog.py`` cancels a stuck run."""\n',
            "scripts/ci/runner_watchdog.py",
            "scripts/ci",
        ),
        (
            "test/test_ci_runner_watchdog.py",
            '"""``scripts/ci/runner_watchdog.py`` cancels a stuck run."""\n',
            "docs/ci/ci-and-reviews.md",
            "",
        ),
        (
            "test/test_claude_member_tool_limits.py",
            '"""``test/fixtures/acp_frames/claude/limits-live.jsonl`` is the evidence."""\n',
            "test/fixtures/acp_frames/claude/limits-live.jsonl",
            "test/fixtures/acp_frames/claude",
        ),
        (
            "test/test_dashboard_page_checks.py",
            'SKILL = "src/kiro_crew/builtin_skills/dashboard/SKILL.md"\n',
            "src/kiro_crew/builtin_skills/dashboard/SKILL.md",
            "src/kiro_crew/builtin_skills/dashboard",
        ),
        (
            "test/test_seccomp_profile_contract.py",
            'SECCOMP = Path(__file__).resolve().parent.parent / "docker" / "seccomp"\n',
            "docker/seccomp/kirocrew-seccomp.json",
            "docker/seccomp",
        ),
        (
            "test/test_signing_split.py",
            'SIGNING = ROOT / "packaging/signing"\n',
            "packaging/signing/entitlements.plist",
            "packaging/signing",
        ),
        (
            "test/test_seccomp_profile_contract.py",
            'PROFILE = ROOT / "docker" / "seccomp.json"\n',
            "docker/seccomp/kirocrew-seccomp.json",
            "",
        ),
    ],
    ids=[
        "a-script-the-test-names",
        "a-folder-the-test-does-not-name",
        "fixtures",
        "a-skill",
        "path-parts-joined-by-slash",
        "a-folder-path-at-a-quote",
        "a-file-beside-the-folder",
    ],
)
def test_a_stem_reaches_a_folder_that_is_no_package_only_from_a_test_naming_it(
    mod, moved, text, changed, folder
) -> None:
    """A test that names a path in a folder reads or runs it, whatever the folder's
    name; `docs/ci/` stays apart from a `test_ci_*` test that names `scripts/ci/`.
    Quoted parts joined by pathlib's `/` spell one path, and a file beside the
    folder (`docker/seccomp.json`) is not the folder."""
    facts = mod.tree_facts([*_PACKAGES, moved, changed])

    overlap = mod.classify_overlap([moved], [changed], lambda path: text, facts=facts)

    assert [(o["mine"], o["class"]) for o in overlap] == ([(folder, "test-stem")] if folder else [])


@pytest.mark.parametrize("other_folder", [False, True], ids=["unique", "shared"])
def test_a_folder_named_by_its_last_name_counts_only_while_no_other_folder_has_it(
    mod, other_folder
) -> None:
    """`state_parts/dashboard_state.py` names `src/kiro_crew/dashboard/state_parts/`
    only while no other folder is called `state_parts`."""
    moved = "test/test_state_parts_dashboard_state.py"
    changed = "src/kiro_crew/dashboard/state_parts/chat_slot.py"
    extra = ["test/fixtures/state_parts/seed.json"] if other_folder else []
    facts = mod.tree_facts([*_PACKAGES, moved, changed, *extra])
    text = '"""``state_parts/dashboard_state.py`` binds its methods."""\n'

    overlap = mod.classify_overlap([moved], [changed], lambda path: text, facts=facts)

    expected = [] if other_folder else [("src/kiro_crew/dashboard/state_parts", "test-stem")]
    assert [(o["mine"], o["class"]) for o in overlap] == expected


def test_a_short_spelling_counts_only_when_the_test_names_the_package(mod) -> None:
    """`test_crew_*` is about Kiro Crew's crews, so it names
    `apps/builtins/aws_control/crew/` only when the test itself names that package."""
    changed = "src/kiro_crew/apps/builtins/aws_control/crew/manifest.py"
    facts = mod.tree_facts([*_PACKAGES, changed])
    blobs = {
        "test/test_crew_page.py": "def test_x():\n    assert True\n",
        "test/test_crew_manifest.py": (
            'MANIFEST = "src/kiro_crew/apps/builtins/aws_control/crew/manifest.json"\n'
        ),
    }

    overlap = mod.classify_overlap(list(blobs), [changed], blobs.get, facts=facts)

    assert [(o["moved"], o["mine"], o["class"]) for o in overlap] == [
        (
            "test/test_crew_manifest.py",
            "src/kiro_crew/apps/builtins/aws_control/crew",
            "test-stem",
        )
    ]


@pytest.mark.parametrize(
    ("moved", "changed", "text", "gone"),
    [
        ("docs/ci/harness-parity-gate.md", "docs/ci/i18n-gates.md", "# Gates\n", []),
        (
            "temp-screenshots/chat/after.png",
            "temp-screenshots/chat/before.png",
            "",
            ["temp-screenshots/chat/after.png"],
        ),
        (
            "docs/ci/gate.md",
            "docs/ci/README.md",
            "[The e2e gate](e2e-gate.md#runs) runs nightly.\n",
            ["docs/ci/gate.md"],
        ),
        ("docs/setup.md", "docs/faq.md", "# Docs\n", ["docs/setup.md"]),
        ("docs/ci/e2e-gate.md", "docs/ci/README.md", "- [The e2e gate](e2e-gate.md)\n", []),
        (
            "README.md",
            "CONTRIBUTING.md",
            "See [the docs rule](docs/README.md#the-rule-for-changing-docs).\n",
            ["README.md"],
        ),
        ("docs/ci/gate.md", "docs/ci/README.md", "- [The gate](../gate.md)\n", ["docs/ci/gate.md"]),
    ],
    ids=[
        "documents",
        "screenshots",
        "a-longer-name-holding-it",
        "a-layout-folder",
        "a-link-both-sides-only-edit",
        "a-file-of-that-name-in-another-folder",
        "a-file-of-that-name-in-the-parent-folder",
    ],
)
def test_two_files_of_prose_or_media_share_no_module_without_a_link_the_merge_can_break(
    mod, moved, changed, text, gone
) -> None:
    """`docs/ci/` is a set of separate documents: two of them overlap only through a
    link the merge can break. A link to `e2e-gate.md` is none to `gate.md`, and a
    link to a file neither side renamed or deleted still resolves."""
    facts = mod.tree_facts([*_PACKAGES, moved, changed])

    def read(path):
        return text

    overlap = mod.classify_overlap(
        [moved], [changed], read, read, facts=facts, gone=frozenset(gone)
    )

    assert overlap == []


@pytest.mark.parametrize(
    ("moved", "changed", "base", "head", "gone", "partner"),
    [
        (
            ["docs/ci/e2e-gate.md"],
            ["docs/ci/ci-and-reviews.md"],
            {"docs/ci/e2e-gate.md": "Lanes: [CI and reviews](ci-and-reviews.md#lanes).\n"},
            {},
            [],
            "docs/ci/ci-and-reviews.md",
        ),
        (
            ["docs/ci/e2e-gate.md"],
            ["docs/ci/README.md"],
            {},
            {"docs/ci/README.md": "- [The e2e gate](./e2e-gate.md)\n"},
            ["docs/ci/e2e-gate.md"],
            "docs/ci/README.md",
        ),
        (
            ["docs/guide/flow.png"],
            ["docs/guide/guide.md"],
            {},
            {"docs/guide/guide.md": "![The flow](flow.png)\n"},
            ["docs/guide/flow.png"],
            "docs/guide/guide.md",
        ),
        (
            ["docs/ci/README.md"],
            ["docs/ci/old-gate.md", "docs/ci/new-gate.md"],
            {"docs/ci/README.md": "- [The gate](old-gate.md)\n"},
            {},
            ["docs/ci/old-gate.md"],
            "docs/ci/old-gate.md",
        ),
        (
            ["src/kiro_crew/docs/voice.md"],
            ["src/kiro_crew/docs/README.md"],
            {},
            {"src/kiro_crew/docs/README.md": "- [Voice](voice.md)\n"},
            ["src/kiro_crew/docs/voice.md"],
            "src/kiro_crew/docs/README.md",
        ),
        (
            ["README.md"],
            ["CONTRIBUTING.md"],
            {"README.md": "Read [CONTRIBUTING.md](CONTRIBUTING.md) first.\n"},
            {},
            ["CONTRIBUTING.md"],
            "CONTRIBUTING.md",
        ),
        (
            ["docs/ci/e2e-gate.md"],
            ["docs/ci/ci-and-reviews.md"],
            {"docs/ci/e2e-gate.md": "Lanes: [the source](ci-and-reviews.md?plain=1#lanes).\n"},
            {},
            [],
            "docs/ci/ci-and-reviews.md",
        ),
        (
            ["docs/ci/README.md"],
            ["docs/ci/old-gate.md"],
            {"docs/ci/README.md": "- [The gate](/docs/ci/old-gate.md)\n"},
            {},
            ["docs/ci/old-gate.md"],
            "docs/ci/old-gate.md",
        ),
    ],
    ids=[
        "a-heading-the-moved-document-links",
        "a-link-this-pr-adds-to-a-file-main-renames",
        "an-image-main-renames-under-a-page",
        "a-link-main-adds-to-a-file-this-pr-renames",
        "a-layout-folder",
        "the-repository-root",
        "a-query-before-the-heading",
        "a-path-to-its-own-folder",
    ],
)
def test_a_link_the_merge_can_break_ties_two_documents_in_one_folder(
    mod, moved, changed, base, head, gone, partner
) -> None:
    """The merge breaks a link when one side renames or deletes the file it names, or
    edits the heading it names, in any folder: a layout folder and the repository root
    too. A media file is never read."""
    facts = mod.tree_facts([*_PACKAGES, *moved, *changed])
    reads: list[str] = []

    def reader(blobs):
        def read(path):
            reads.append(path)
            return blobs.get(path, "")

        return read

    overlap = mod.classify_overlap(
        moved, changed, reader(base), reader(head), facts=facts, gone=frozenset(gone)
    )

    assert [(o["moved"], o["mine"], o["class"]) for o in overlap] == [
        (moved[0], partner, "same-dir")
    ]
    assert [path for path in reads if path.endswith(".png")] == []


def test_a_link_this_pr_adds_to_a_document_main_renames_is_stale(
    mod, monkeypatch, pair, capsys
) -> None:
    """The link this PR adds names the old path, which main's rename removed, so the
    docs lint fails it once both are merged."""
    _seed(pair, {"docs/ci/README.md": "# CI\n", "docs/ci/e2e-gate.md": "# The e2e gate\n"})
    pair.branch_changes({"docs/ci/README.md": "# CI\n\n- [The e2e gate](e2e-gate.md)\n"})
    _git(pair.upstream, "mv", "docs/ci/e2e-gate.md", "docs/ci/e2e-gates.md")
    _commit(pair.upstream, "main renames the e2e gate document")

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["mine"], o["class"]) for o in payload["overlap"]] == [
        ("docs/ci/e2e-gate.md", "docs/ci/README.md", "same-dir")
    ]


def test_a_link_main_adds_to_a_document_this_pr_renames_is_stale(
    mod, monkeypatch, pair, capsys
) -> None:
    """The link main adds names the path this PR's rename removed."""
    _seed(pair, {"docs/ci/README.md": "# CI\n", "docs/ci/e2e-gate.md": "# The e2e gate\n"})
    _git(pair.work, "switch", "-q", "-c", "feature")
    _git(pair.work, "mv", "docs/ci/e2e-gate.md", "docs/ci/e2e-gates.md")
    _commit(pair.work, "this PR renames the e2e gate document")
    pair.base_gains({"docs/ci/README.md": "# CI\n\n- [The e2e gate](e2e-gate.md)\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_STALE
    assert [(o["moved"], o["mine"], o["class"]) for o in payload["overlap"]] == [
        ("docs/ci/README.md", "docs/ci/e2e-gate.md", "same-dir")
    ]


def test_an_index_edit_stays_fresh_when_main_edits_a_document_it_links(
    mod, monkeypatch, pair, capsys
) -> None:
    """Both sides only edit: the index's link still resolves after the merge."""
    index = "# CI\n\n- [The e2e gate](e2e-gate.md)\n"
    _seed(pair, {"docs/ci/README.md": index, "docs/ci/e2e-gate.md": "# The e2e gate\n"})
    pair.branch_changes({"docs/ci/README.md": index + "- [Lanes](ci-and-reviews.md)\n"})
    pair.base_gains({"docs/ci/e2e-gate.md": "# The e2e gate\n\nIt runs nightly.\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_FRESH
    assert payload["overlap"] == []


def test_a_moved_document_with_nothing_of_this_pr_in_its_folder_is_never_read(mod) -> None:
    """A document is read only to look for a link to a file of this PR beside it."""
    reads: list[str] = []

    def read(path):
        reads.append(path)
        return ""

    moved = ["docs/ci/e2e-gate.md", "docs/guide/flow.png"]

    assert mod.classify_overlap(moved, ["website/src/App.tsx"], read, read) == []
    assert reads == []


@pytest.mark.parametrize(
    ("moved", "changed"),
    [
        (
            "src/kiro_crew/apps/builtins/meetings/backend/crew_brief.md",
            "src/kiro_crew/apps/builtins/meetings/backend/crew_runtime_prompt.py",
        ),
        (
            "website/src/apps/radar/components/CrewGhost.tsx",
            "website/src/apps/radar/components/ghost.png",
        ),
    ],
    ids=["a-prompt-its-code-reads", "an-image-its-component-imports"],
)
def test_code_beside_the_prose_or_media_it_reads_still_shares_its_module(
    mod, moved, changed
) -> None:
    facts = mod.tree_facts([*_PACKAGES, moved, changed])

    overlap = mod.classify_overlap([moved], [changed], lambda path: "", facts=facts)

    assert [(o["moved"], o["class"]) for o in overlap] == [(moved, "same-dir")]


def test_a_tree_git_cannot_list_is_an_environment_error_not_a_green(mod, monkeypatch, pair) -> None:
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    pair.base_gains({"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"})
    real_run = mod.run

    def fake_run(args):
        if args[:2] == ["git", "ls-tree"]:
            return 1, "", "fatal: not a tree object"
        return real_run(args)

    monkeypatch.setattr(mod, "run", fake_run)
    _git_runs_in(mod, monkeypatch, pair.work)
    payload = mod.summarize()

    assert payload["ok"] is False
    assert payload["reason"].startswith("cannot list the files of ")


@pytest.mark.xdist_group(name="tree_scan_green_age_name_collisions")
def test_no_folder_on_this_tree_overlaps_by_its_name_alone(mod) -> None:
    """Every test file's stem, against a file in every folder on this tree named
    like one of its prefixes, reads as a test-stem overlap only through a package
    that holds that file; and no two prose or media files in one folder overlap.

    Each file reads as empty here, so no test names a folder: what is left is the
    one rule that needs no such evidence, a package's full spelling. Folder names
    repeat across trees (`ci` is `docs/ci/` and `scripts/ci/`, `workflows` five
    trees), so a rule that matched a stem to a folder's name would tie `test_ci_*`
    to every one of them; a new folder or test with such a name fails here if the
    rules ever read the name alone again."""
    root = source_corpus.repo_root()
    paths = [path.relative_to(root).as_posix() for path in source_corpus.repo_files()]
    facts = mod.tree_facts(paths)
    files_in: dict[str, list[str]] = {}
    for path in paths:
        files_in.setdefault(path.rsplit("/", 1)[0] if "/" in path else "", []).append(path)
    folders_named: dict[str, list[str]] = {}
    for folder in files_in:
        folders_named.setdefault(folder.rsplit("/", 1)[-1], []).append(folder)
    tests = [p for p in paths if p.rsplit("/", 1)[-1].startswith("test_") and p.endswith(".py")]
    assert len(tests) > 1000 and len(facts.packages) > 100, "the scan read too little"

    offenders = []
    for test in tests:
        for prefix in mod.test_stem_prefixes(test):
            for folder in folders_named.get(prefix, ()):
                changed = files_in[folder][0]
                for o in mod.classify_overlap([test], [changed], lambda path: "", facts=facts):
                    if o["class"] != "test-stem":
                        continue
                    if o["mine"] not in facts.packages or not changed.startswith(o["mine"] + "/"):
                        offenders.append(f"{test} -> {changed} via {o['mine']}")
    for folder, files in files_in.items():
        prose = [f for f in files if f.lower().endswith(mod._PROSE_OR_MEDIA_SUFFIXES)]
        if len(prose) > 1:
            overlap = mod.classify_overlap(prose[:1], prose[1:2], lambda path: "", facts=facts)
            offenders += [f"{o['moved']} -> {o['mine']} ({o['class']})" for o in overlap]

    assert not offenders, "overlaps through a folder name alone:\n" + "\n".join(offenders[:20])


def test_a_base_that_moved_somewhere_else_stays_fresh(mod, monkeypatch, pair, capsys) -> None:
    """Movement alone is not staleness, or every PR on a busy repo would rebase."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    pair.base_gains({"docs/readme.md": "hello again\n"})

    code = _run_main(mod, monkeypatch, pair)
    out = capsys.readouterr().out
    payload = _summary(mod)

    assert code == mod.EXIT_FRESH
    assert payload["stale"] is False
    assert payload["overlap"] == []
    assert payload["commits"] == 1
    assert "overlap: none" in out
    assert "STATUS: FRESH" in out


@pytest.mark.parametrize("base", ["origin/main", "refs/remotes/origin/main"])
def test_a_remote_qualified_base_names_the_same_branch(
    mod, monkeypatch, pair, capsys, base
) -> None:
    """``--base origin/main`` fetches ``main``, not a branch named ``origin/main``."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    pair.base_gains({"src/kiro_crew/ledger/store.py": "VALUE = 3\n"})

    code = _run_main(mod, monkeypatch, pair, "--base", base)
    stderr = capsys.readouterr().err

    assert code == mod.EXIT_STALE, stderr
    assert "origin/origin" not in stderr


def test_a_base_that_has_not_moved_is_fresh(mod, monkeypatch, pair, capsys) -> None:
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})

    code = _run_main(mod, monkeypatch, pair)
    payload = _summary(mod)

    assert code == mod.EXIT_FRESH
    assert payload["commits"] == 0
    assert payload["ci_base"] == payload["base_head"]


def _outside_any_repository(monkeypatch, tmp_path: Path) -> Path:
    """A directory git sees no repository from, wherever pytest puts ``tmp_path``.

    "Outside a git repository" is not a property ``tmp_path`` has on every host: a
    harness that pins ``TMPDIR`` under the checkout hands the script a directory
    whose ancestors include a real ``.git``, and git's upward discovery finds it.
    ``GIT_CEILING_DIRECTORIES`` is git's own seam for that walk -- discovery stops
    below the named directory -- and the script inherits the environment, so the
    state the test asserts is constructed here rather than assumed of the host.
    The directory returned is a CHILD of the ceiling because git checks the
    directory it starts in before consulting the ceiling. Callers hand it to
    ``_git_runs_in`` so the script's spawns carry it as their ``cwd``.
    """
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    return nowhere


def test_outside_a_git_repository_is_an_environment_error(mod, monkeypatch, tmp_path) -> None:
    """Unknown must never read as fresh: no verdict is exit 2, not exit 0."""
    _git_runs_in(mod, monkeypatch, _outside_any_repository(monkeypatch, tmp_path))

    assert mod.main([]) == mod.EXIT_ENV


def test_a_failed_fetch_is_an_environment_error_not_a_green(mod, monkeypatch, pair, capsys) -> None:
    """A stale origin/main cannot prove freshness, so the fetch fails closed."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    _git(pair.work, "remote", "set-url", "origin", str(pair.work / "does-not-exist"))

    code = _run_main(mod, monkeypatch, pair)

    assert code == mod.EXIT_ENV
    captured = capsys.readouterr()
    assert "green age: unavailable" in captured.err
    # The remedy names the operator's own terminal rather than reprinting git's
    # stderr, which is free text that can carry a credential.
    assert "run git fetch yourself" in captured.err


# --- the flags ---------------------------------------------------------------


def test_the_tested_base_is_the_merge_base_not_a_caller_supplied_sha(
    mod, monkeypatch, pair, capsys
) -> None:
    """The commit the green was measured on is inferred, never passed in.

    kirocrew-prepare-pr rebases before every push, so merge-base(HEAD, origin/base) IS
    the base tip at trigger time. There is no flag to override it: a caller
    that could pin an arbitrary commit could also pin today's tip and make a
    stale tree read fresh.
    """
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    pair.base_gains({"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"})

    assert _run_main(mod, monkeypatch, pair) == mod.EXIT_STALE
    with pytest.raises(SystemExit) as excinfo:
        _run_main(mod, monkeypatch, pair, "--ci-base", "0" * 40)
    assert excinfo.value.code == 2
    assert "unrecognized arguments: --ci-base" in capsys.readouterr().err


def test_pr_mode_takes_the_changed_files_from_the_host(mod, monkeypatch, pair, capsys) -> None:
    """--pr reads the PR's files, so the verdict does not depend on the checkout."""
    pair.branch_changes({"docs/readme.md": "local only\n"})
    pair.base_gains({"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"})

    real_run = mod.run
    seen: list[list[str]] = []

    def fake_run(args):
        if args[:2] == ["gh", "api"]:
            seen.append(list(args))
            return 0, "src/kiro_crew/ledger/store.py\n", ""
        return real_run(args)

    monkeypatch.setattr(mod, "run", fake_run)
    code = _run_main(mod, monkeypatch, pair, "--pr", "42")
    payload = mod.summarize(pr="42")

    assert code == mod.EXIT_STALE
    assert payload["pr_files"] == 1
    assert payload["overlap"][0]["class"] == "same-dir"
    assert seen and all(
        args[:4] == ["gh", "api", "--paginate", "repos/{owner}/{repo}/pulls/42/files"]
        for args in seen
    )


def _fake_pr(mod, monkeypatch, files: str) -> None:
    """Answer the `gh api` file list of `--pr 42` as GitHub would."""
    monkeypatch.delenv("GH_REPO", raising=False)
    real_run = mod.run

    def fake_run(args):
        if args[:2] == ["gh", "api"]:
            return 0, files, ""
        return real_run(args)

    monkeypatch.setattr(mod, "run", fake_run)


def test_pr_mode_from_the_base_tip_measures_the_prs_own_head(
    mod, monkeypatch, pair, capsys
) -> None:
    """A checkout at main's tip is not the PR: its own head, on an older base, is
    what the green was measured on, so main moving beside it reads stale."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    _git(pair.work, "push", "-q", "origin", "HEAD:refs/pull/42/head")
    _git(pair.work, "switch", "-q", "main")
    _git(pair.work, "branch", "-q", "-D", "feature")
    pair.base_gains({"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"})
    _git(pair.work, "pull", "-q", "--ff-only")
    _fake_pr(mod, monkeypatch, "src/kiro_crew/ledger/store.py\n")

    code = _run_main(mod, monkeypatch, pair, "--pr", "42")
    payload = mod.summarize(pr="42")

    assert code == mod.EXIT_STALE
    assert payload["commits"] == 1
    assert [o["class"] for o in payload["overlap"]] == ["same-dir"]


def test_pr_mode_on_an_unrelated_branch_of_the_same_name_measures_the_prs_head(
    mod, monkeypatch, pair, capsys
) -> None:
    """Another fork's PR can share this branch's name; only a branch pushed as the
    PR's head stands for it, so a same-named branch at main's tip reads stale."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    _git(pair.work, "push", "-q", "origin", "HEAD:refs/pull/42/head")
    _git(pair.work, "switch", "-q", "main")
    _git(pair.work, "branch", "-q", "-D", "feature")
    pair.base_gains({"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"})
    _git(pair.work, "pull", "-q", "--ff-only")
    _git(pair.work, "switch", "-q", "-c", "feature")
    _write(pair.work, "docs/readme.md", "mine\n")
    _commit(pair.work, "an unrelated branch named feature")
    _git(pair.work, "push", "-q", "-u", "origin", "feature")
    _fake_pr(mod, monkeypatch, "src/kiro_crew/ledger/store.py\n")

    assert _run_main(mod, monkeypatch, pair, "--pr", "42") == mod.EXIT_STALE
    assert mod.summarize(pr="42")["commits"] == 1


def test_pr_mode_on_the_prs_rebased_branch_measures_the_local_head(
    mod, monkeypatch, pair, capsys
) -> None:
    """A clean re-check keeps its rebase local, so the PR's branch reads fresh."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    _git(pair.work, "push", "-q", "origin", "feature", "HEAD:refs/pull/42/head")
    pair.base_gains({"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"})
    _git(pair.work, "fetch", "-q", "origin")
    _git(pair.work, "rebase", "-q", "origin/main")
    _fake_pr(mod, monkeypatch, "src/kiro_crew/ledger/store.py\n")

    code = _run_main(mod, monkeypatch, pair, "--pr", "42")

    assert code == mod.EXIT_FRESH
    assert mod.summarize(pr="42")["commits"] == 0


def test_pr_mode_on_the_prs_branch_reset_off_its_commits_measures_the_prs_head(
    mod, monkeypatch, pair, capsys
) -> None:
    """A tracking ref still on the PR's head proves nothing once the branch was
    reset to main: its commits lack the PR's, so the PR reads stale."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    _git(pair.work, "push", "-q", "origin", "feature", "HEAD:refs/pull/42/head")
    pair.base_gains({"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"})
    _git(pair.work, "fetch", "-q", "origin")
    _git(pair.work, "reset", "-q", "--hard", "origin/main")
    _fake_pr(mod, monkeypatch, "src/kiro_crew/ledger/store.py\n")

    assert _run_main(mod, monkeypatch, pair, "--pr", "42") == mod.EXIT_STALE
    assert mod.summarize(pr="42")["commits"] == 1


def test_pr_mode_fetches_a_pr_head_this_clone_never_held(mod, monkeypatch, pair, capsys) -> None:
    """Another author's PR: its head is only on origin, so it is fetched and measured."""
    _git(pair.upstream, "switch", "-q", "-c", "theirs")
    _write(pair.upstream, "src/kiro_crew/ledger/store.py", "VALUE = 2\n")
    pr_head = _commit(pair.upstream, "their branch work")
    _git(pair.upstream, "update-ref", "refs/pull/42/head", pr_head)
    _git(pair.upstream, "switch", "-q", "main")
    pair.base_gains({"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"})
    _git(pair.work, "pull", "-q", "--ff-only")
    _fake_pr(mod, monkeypatch, "src/kiro_crew/ledger/store.py\n")

    assert _run_main(mod, monkeypatch, pair, "--pr", "42") == mod.EXIT_STALE
    assert mod.summarize(pr="42")["commits"] == 1


def test_pr_mode_without_a_published_pr_ref_never_reads_fresh(
    mod, monkeypatch, pair, capsys
) -> None:
    """A remote with no `refs/pull/<N>/head` cannot show HEAD is the PR's, so a
    checkout at main's tip is undeterminable, never fresh."""
    pair.base_gains({"src/kiro_crew/ledger/kinds.py": "KINDS = ('a',)\n"})
    _git(pair.work, "pull", "-q", "--ff-only")
    _fake_pr(mod, monkeypatch, "src/kiro_crew/ledger/store.py\n")

    assert _run_main(mod, monkeypatch, pair, "--pr", "42") == mod.EXIT_ENV
    assert "publishes refs/pull/42/head" in mod.summarize(pr="42")["reason"]


def test_pr_mode_with_gh_repo_set_never_reads_fresh(mod, monkeypatch, pair, capsys) -> None:
    """GH_REPO points the file list at another repository, so origin's PR head,
    even one current with main, is not shown to be that PR's and never reads fresh."""
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    _git(pair.work, "push", "-q", "origin", "HEAD:refs/pull/42/head")
    _fake_pr(mod, monkeypatch, "src/kiro_crew/ledger/store.py\n")
    assert _run_main(mod, monkeypatch, pair, "--pr", "42") == mod.EXIT_FRESH

    monkeypatch.setenv("GH_REPO", "someone/elsewhere")
    assert _run_main(mod, monkeypatch, pair, "--pr", "42") == mod.EXIT_ENV
    assert "GH_REPO" in mod.summarize(pr="42")["reason"]


def test_pr_mode_reads_the_pr_ref_from_the_remote_gh_resolves(mod) -> None:
    def runner_for(config: str, remotes: str):
        def runner(args):
            if args[:2] == ["git", "config"]:
                return (0, config, "") if config else (1, "", "")
            return 0, remotes, ""

        return runner

    assert mod._pr_remote(runner_for("", "origin\n")) == "origin"
    assert mod._pr_remote(runner_for("", "origin\nupstream\n")) == "upstream"
    set_default = "remote.fork.gh-resolved base\n"
    assert mod._pr_remote(runner_for(set_default, "fork\nupstream\n")) == "fork"


def test_pr_mode_with_a_failed_ls_remote_is_an_environment_error(mod, monkeypatch) -> None:
    monkeypatch.delenv("GH_REPO", raising=False)

    def runner(args):
        return (1, "", "") if args[:2] == ["git", "ls-remote"] else (0, "", "")

    with pytest.raises(mod.EnvError, match="ls-remote origin refs/pull/42/head failed"):
        mod._pr_head("42", "main", runner)
    with pytest.raises(mod.EnvError, match="PR number"):
        mod._pr_head("42; rm -rf /", "main", runner)


def test_pr_mode_with_an_unreadable_or_unfetchable_pr_head_is_an_environment_error(
    mod, monkeypatch
) -> None:
    monkeypatch.delenv("GH_REPO", raising=False)

    def runner_for(listed: str):
        def runner(args):
            if args[:2] == ["git", "ls-remote"]:
                return 0, listed, ""
            if args[:2] == ["git", "rev-parse"]:
                return 0, "a" * 40, ""
            failing = (["git", "cat-file"], ["git", "symbolic-ref"])
            return (1, "", "") if args[:2] in failing else (0, "", "")

        return runner

    with pytest.raises(mod.EnvError, match="printed no commit"):
        mod._pr_head("42", "main", runner_for("not-a-sha\trefs/pull/42/head\n"))
    with pytest.raises(mod.EnvError, match="cannot fetch the head ffffffffffff of PR 42"):
        mod._pr_head("42", "main", runner_for("f" * 40 + "\trefs/pull/42/head\n"))


def test_pr_mode_reads_the_old_path_of_a_file_this_pr_renamed(mod, monkeypatch, pair) -> None:
    """GitHub's REST list names a rename's old path, which main's new caller still
    names; `gh pr view --json files` would list the new path only."""
    callee = ".github/workflows/platform-tests.yml"
    _seed(pair, {callee: _CALLEE_BODY})
    _git(pair.work, "switch", "-q", "-c", "feature")
    _git(pair.work, "mv", callee, ".github/workflows/platform.yml")
    _commit(pair.work, "this PR renames the called workflow")
    pair.base_gains({".github/workflows/nightly.yml": f"jobs:\n  t:\n    uses: ./{callee}\n"})

    real_run = mod.run
    jq_programs: list[str] = []

    def fake_run(args):
        if args[:2] == ["gh", "api"]:
            jq_programs.append(args[args.index("--jq") + 1])
            # What that jq prints for the PR: each filename, then each previous_filename.
            return 0, ".github/workflows/platform.yml\n{}\n".format(callee), ""
        return real_run(args)

    monkeypatch.setattr(mod, "run", fake_run)
    _git_runs_in(mod, monkeypatch, pair.work)
    payload = mod.summarize(pr="42")

    assert jq_programs and all("previous_filename" in jq for jq in jq_programs)
    assert [(o["moved"], o["mine"], o["class"]) for o in payload["overlap"]] == [
        (".github/workflows/nightly.yml", callee, "same-dir")
    ]


def test_pr_must_be_a_number(mod) -> None:
    with pytest.raises(mod.EnvError):
        mod._pr_files("42; rm -rf /")


def test_a_failed_gh_call_in_pr_mode_is_an_environment_error(mod, monkeypatch) -> None:
    monkeypatch.setattr(mod, "run", lambda args: (1, "", "gh: not logged in"))
    with pytest.raises(mod.EnvError):
        mod._pr_files("42")


# --- the monitor loop --------------------------------------------------------


def _template_text():
    """monitor-loop.md with the seams between adjacent string literals closed.

    The `monitor_start` call it documents is Python source, so its `message` is a
    run of concatenated literals and any phrase in it may be split wherever the
    author wrapped the line. Joining the seams first means these assertions are
    about what the loop receives rather than about the file's line breaks, and a
    later reflow of the call cannot redden them for no semantic reason.
    """
    text = (_SKILL_DIR / "references" / "monitor-loop.md").read_text(encoding="utf-8")
    return re.sub(r'"[ \t]*\n[ \t]*"', "", text)


def test_the_arming_template_carries_the_in_flight_guard() -> None:
    """The template's ``message`` keeps the guard each fresh cycle needs."""
    template = _template_text()
    assert "green_age 31" not in template
    assert "Re-sync budget reset" not in template
    assert "in_progress runs" in template
    assert "a cancelled lane never posts" in template

    # A re-sync waits for the head to settle; it never cancels it. Cancelling
    # belongs to exit 20, after a decision to change code, so the 30 clause must
    # not offer it -- a cycle reading "cancel" beside its own verdict will take it.
    thirty = template.split("green_age 30:", 1)[1].split("pr_status 10:", 1)[0]
    assert "wait a cycle" in thirty
    assert "cancel" not in thirty.lower()


def test_a_clean_re_check_keeps_the_rebase_local() -> None:
    """Exit 30 is a reason to test, not to push.

    With strict up-to-date checks off, a push that only moves the base buys no
    mergeability, re-runs CI on an unchanged patch and dismisses approvals. Only a
    re-check that conflicts or goes red earns a push, and both the skill and the
    arming template (the only copy a woken cycle reads) must say so. The re-check
    runs in a throwaway worktree so a red one leaves the measured HEAD on the
    published head: otherwise the next cycle reads 0 and the red is never pushed.
    """
    skill = " ".join(skill_text((_SKILL_DIR / "SKILL.md")).split())
    thirty = (
        " ".join(_template_text().split()).split("green_age 30:", 1)[1].split("pr_status 10:")[0]
    )

    assert "**Green: do NOT push**" in skill
    assert "Green: do NOT push" in thirty
    assert "conflict or a red" in thirty
    assert "When main is red" in thirty
    assert "throwaway detached worktree" in skill
    assert "throwaway detached worktree" in thirty
    assert "still reads 30" in thirty


def test_phase_four_pushes_a_rebase_only_on_a_conflict() -> None:
    """Landing keeps the exit-30 rule: being behind base alone earns no push.

    A push in Phase 4 clears auto-merge, may dismiss approvals and re-runs CI on
    an unchanged patch, which is what the exit-30 rule exists to stop. So the
    Phase 4 loop, in the skill and in the arming template's ``Exit 0`` clause,
    rebases and pushes only on a conflict and sends a clean behind-base rebase
    through the exit-30 re-check.
    """
    skill = " ".join(skill_text((_SKILL_DIR / "SKILL.md")).split())
    phase4 = skill.split("### Phase 4", 1)[1].split("### When main is red", 1)[0]
    exit0 = " ".join(_template_text().split()).split("Exit 0:", 1)[1].split("Merged,", 1)[0]

    assert "Conflict or behind base" not in phase4
    assert "**Conflict** → Phase 1 rebase" in phase4
    behind = phase4.split("**Behind base, no conflict**", 1)[1].split("- **", 1)[0]
    assert "exit-30 rule" in behind
    assert "green re-check pushes nothing" in behind
    assert "on a conflict rebase, push" in exit0
    assert "behind" not in exit0.lower()


# --- the helpers the classes are built from ----------------------------------


def test_dotted_module_paths_drops_the_source_root_and_resolves_packages(mod) -> None:
    assert mod.dotted_module_paths(["src/kiro_crew/ledger/store.py"]) == {"kiro_crew.ledger.store"}
    # __init__.py names its package; no import ever spells the file.
    assert mod.dotted_module_paths(["src/kiro_crew/ledger/__init__.py"]) == {"kiro_crew.ledger"}
    # A module outside a source root keeps its own path.
    assert mod.dotted_module_paths(["scripts/tool.py"]) == {"scripts.tool"}
    # Non-Python and non-identifier paths carry no import name.
    assert mod.dotted_module_paths(["docs/readme.md", "src/kiro_crew/not-a-module/x.py"]) == set()


def test_a_file_too_deep_to_parse_is_still_scanned_line_by_line(mod) -> None:
    """CPython raises MemoryError for a parser stack overflow; that is no verdict."""
    text = "from kiro_crew import sel\nX = " + "(" * 6000 + ")" * 6000 + "\n"
    assert mod._parsed_imports(text) is None
    assert "kiro_crew.sel" in mod.imported_modules(text, "src/kiro_crew/gen.py")


def test_imported_modules_reads_every_form_an_import_can_take(mod) -> None:
    text = (
        "import os, sys as system\n"
        "from kiro_crew.ledger import store, kinds as k\n"
        "from . import sibling\n"
        "from .relative.deep import thing\n"
        "from kiro_crew.chat import *\n"
        "from kiro_crew.parens import (one, two)\n"
        "def f():\n"
        "    from kiro_crew.deep import nested\n"
    )
    found = mod.imported_modules(text)
    # The tree reads every form below on its own, not only through the line scan.
    parsed = {name for base, names in mod._parsed_imports(text) if base is None for name in names}
    assert parsed == {"os", "sys"}

    assert {"os", "sys"} <= found
    assert {"kiro_crew.ledger", "kiro_crew.ledger.store", "kiro_crew.ledger.kinds"} <= found
    # An indented import binds the same module as one at column 0.
    assert "kiro_crew.deep.nested" in found
    assert {"kiro_crew.parens.one", "kiro_crew.parens.two"} <= found
    # A star import names the package and nothing more.
    assert "kiro_crew.chat" in found
    # An alias is the local name, never a module.
    assert "system" not in found and "kiro_crew.ledger.k" not in found
    # A relative import's target depends on the importing file's own package;
    # with no path to resolve it against, it is skipped rather than guessed.
    assert not any(name.startswith(".") for name in found)
    assert "sibling" not in found


def test_import_matching_runs_in_both_directions_on_a_dot_boundary(mod) -> None:
    # Module below a changed package.
    assert mod._imports_touch({"kiro_crew.ledger.store"}, {"kiro_crew.ledger"}) == (
        "kiro_crew.ledger"
    )
    # Package above a changed module.
    assert mod._imports_touch({"kiro_crew.ledger"}, {"kiro_crew.ledger.store"}) == (
        "kiro_crew.ledger.store"
    )
    # A shared prefix that is not a dot boundary is not a match.
    assert mod._imports_touch({"kiro_crew.ledgerx"}, {"kiro_crew.ledger"}) == ""


def test_a_package_import_reaches_its_direct_child_module(mod) -> None:
    changed = {"kiro_crew.apps.builtins.aws_control.backend.backup"}
    assert mod._imports_touch({"kiro_crew.apps.builtins.aws_control.backend"}, changed) == (
        "kiro_crew.apps.builtins.aws_control.backend.backup"
    )


def test_an_ancestor_package_import_does_not_reach_a_grandchild_module(mod) -> None:
    # ``from kiro_crew import platform_compat`` yields the bare root token; it
    # names no changed module and must not reach one through the shared root.
    changed = {"kiro_crew.apps.builtins.aws_control.backend.backup"}
    assert mod._imports_touch({"kiro_crew"}, changed) == ""
    assert mod._imports_touch({"kiro_crew.apps.builtins.aws_control"}, changed) == ""


def test_the_root_package_token_does_not_reach_a_top_level_module(mod) -> None:
    # The bare root token names no module; the real import is matched exactly.
    assert mod._imports_touch({"kiro_crew"}, {"kiro_crew.security"}) == ""
    assert mod._imports_touch({"kiro_crew", "kiro_crew.security"}, {"kiro_crew.security"}) == (
        "kiro_crew.security"
    )


def test_a_facade_package_reaches_the_deep_module_its_init_re_exports(mod) -> None:
    inits = {
        "src/kiro_crew/subagent_manager/__init__.py": (
            "from .admission import SpawnAdmissionCoordinator\n"
        ),
    }
    changed = {"kiro_crew.subagent_manager.admission.gate"}
    facade = {"kiro_crew.subagent_manager"}
    assert mod._imports_touch(facade, changed, inits.get) == (
        "kiro_crew.subagent_manager.admission.gate"
    )
    # Without the facade's own import, the deep module stays unreached.
    assert mod._imports_touch(facade, changed, {}.get) == ""


def test_a_parenthesized_import_binds_every_name_across_lines(mod) -> None:
    text = "from kiro_crew import (\n    model_registry,  # the registry\n    sel,\n)\n"
    found = mod.imported_modules(text, "src/kiro_crew/acp/client.py")
    assert {"kiro_crew.model_registry", "kiro_crew.sel"} <= found
    assert mod._imports_touch(found, {"kiro_crew.model_registry"}) == "kiro_crew.model_registry"


def test_an_inline_comment_does_not_drop_the_imported_name(mod) -> None:
    text = "from kiro_crew import agent  # the agent loop\n"
    found = mod.imported_modules(text, "src/kiro_crew/cli.py")
    assert "kiro_crew.agent" in found
    assert mod._imports_touch(found, {"kiro_crew.agent"}) == "kiro_crew.agent"


def test_each_blob_is_read_at_most_once_per_run(mod) -> None:
    blobs = {
        "src/kiro_crew/a.py": "from kiro_crew import pkg\n",
        "src/kiro_crew/b.py": "from kiro_crew import pkg\n",
        "src/kiro_crew/pkg/__init__.py": "from .sub import thing\n",
    }
    reads: list[str] = []

    def read(path):
        reads.append(path)
        return blobs.get(path, "")

    mine = ["src/kiro_crew/pkg/sub/x.py", "src/kiro_crew/pkg/sub/y.py"]
    overlap = mod.classify_overlap(["src/kiro_crew/a.py", "src/kiro_crew/b.py"], mine, read)
    assert [o["class"] for o in overlap] == ["import", "import"]
    assert len(reads) == len(set(reads))


def test_test_stem_prefixes_are_cumulative_and_only_for_test_files(mod) -> None:
    assert mod.test_stem_prefixes("test/test_ledger_retention.py") == [
        "ledger",
        "ledger_retention",
    ]
    assert mod.test_stem_prefixes("src/kiro_crew/ledger/store.py") == []
    assert mod.test_stem_prefixes("test/helpers_test.py") == []


def test_each_package_is_spelled_by_its_path_below_the_top_level_package(mod) -> None:
    facts = mod.tree_facts([*_PACKAGES, "docs/ci/e2e-gate.md", "scripts/ci/coverage_core.py"])

    assert facts.stem_names["ledger"] == ("src/kiro_crew/ledger", True)
    assert facts.stem_names["eval_bench"] == ("src/kiro_crew/eval/bench", True)
    assert facts.stem_names["bench"] == ("src/kiro_crew/eval/bench", False)
    assert facts.stem_names["meetings_backend"] == (
        "src/kiro_crew/apps/builtins/meetings/backend",
        False,
    )
    # The engine's full spelling outranks the app's short one.
    assert facts.stem_names["workflows"] == ("src/kiro_crew/workflows", True)
    # Two packages end in `backend`; the top-level package has no spelling, and a
    # folder that is not a package has none either.
    assert "backend" not in facts.stem_names
    assert "kiro_crew" not in facts.stem_names
    assert "ci" not in facts.stem_names
    # Two full spellings that collide name neither, and a package outside `src/`
    # has no spelling.
    collide = mod.tree_facts(
        [
            "src/kiro_crew/__init__.py",
            "src/kiro_crew/a_b/__init__.py",
            "src/kiro_crew/a/__init__.py",
            "src/kiro_crew/a/b/__init__.py",
            "test/e2e/__init__.py",
        ]
    )
    assert "a_b" not in collide.stem_names
    assert "e2e" not in collide.stem_names
    assert mod.changed_packages(["src/kiro_crew/eval/bench/run.py", "docs/ci/x.md"], facts) == {
        "src/kiro_crew",
        "src/kiro_crew/eval",
        "src/kiro_crew/eval/bench",
    }


def test_the_human_line_caps_the_overlap_list(mod) -> None:
    overlap = [{"moved": f"f{i}.py", "mine": f"f{i}.py", "class": "same-file"} for i in range(20)]
    line = mod.format_line(
        {
            "ok": True,
            "commits": 20,
            "ci_base": "a" * 40,
            "base_head": "b" * 40,
            "overlap": overlap,
        }
    )

    assert line.startswith("green age: base +20 commits (aaaaaaaa -> bbbbbbbb), overlap: ")
    assert "+8 more" in line
    assert "f19.py" not in line


def test_the_human_line_says_unavailable_rather_than_fresh(mod) -> None:
    line = mod.format_line({"ok": False, "reason": "not inside a git repository"})

    assert line == "green age: unavailable (not inside a git repository)"
    assert "FRESH" not in line


def test_summarize_never_reports_fresh_without_a_verdict(mod, monkeypatch, tmp_path) -> None:
    """The dict is always readable, and a failure carries ok=False plus a reason."""
    _git_runs_in(mod, monkeypatch, _outside_any_repository(monkeypatch, tmp_path))
    summary = mod.summarize()

    assert summary["ok"] is False
    assert summary["stale"] is False
    assert summary["reason"]


def test_an_injected_runner_is_the_only_way_commands_are_issued(
    mod, monkeypatch, pair, tmp_path
) -> None:
    """pr_status.py embeds this script and passes its own runner; nothing leaks.

    Every spawn is pinned to a directory that is not the repository at all: the
    verdict is still correct, which is only possible if every command went
    through the runner. That directory is constructed, not inherited: the
    default cwd is the pytest worker's -- this checkout, itself a git repository
    -- from which a command that slipped past the runner would still answer, and
    answer about the wrong repository. From ``nowhere`` a leaked ``git`` fails
    instead of passing.
    """
    _git_runs_in(mod, monkeypatch, _outside_any_repository(monkeypatch, tmp_path))
    pair.branch_changes({"src/kiro_crew/ledger/store.py": "VALUE = 2\n"})
    pair.base_gains({"src/kiro_crew/ledger/store.py": "VALUE = 3\n"})
    seen: list[list[str]] = []

    def runner(args: list[str]) -> tuple[int, str, str]:
        seen.append(list(args))
        return mod.run(["git", "-C", str(pair.work), *args[1:]] if args[0] == "git" else args)

    summary = mod.summarize(runner=runner)

    assert summary["ok"] is True
    assert summary["stale"] is True
    assert seen and all(args[0] == "git" for args in seen)
