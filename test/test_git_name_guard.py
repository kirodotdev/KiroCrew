"""Guard: no code reads git's file names, or hands git a path, in a form that misreads one.

Three shapes misread a name (``test/test_git_name_readers.py`` runs each reader on a
repository that shows it):

* A name list read from line output. ``ls-files``, ``ls-tree``, ``status --porcelain``
  and ``diff``/``log``/``show`` with ``--name-only``, ``--name-status``, ``--numstat``
  or ``--raw`` C-quote a name holding a control character, a double quote, a
  backslash or a non-ASCII byte. Read with ``-z``.
* A path after ``--``, which git reads as a glob: ``te[s]t.py`` also matches
  ``test.py``. Pass ``--literal-pathspecs``, ``:(literal)`` or
  ``GIT_LITERAL_PATHSPECS=1``.
* A patch's ``---``/``+++`` and ``diff --git`` lines, which quote a name the same
  way, end a spaced one with a TAB, and can hold a name that itself holds `` b/``.
  Read them with ``scripts/git_names.py``.

A site that keeps one of those shapes is safe only for a stated reason, such as an
answer read for emptiness alone. Each such site is a row of ``SAFE_SITES``, keyed by
file, function and shape, so two branches that add rows merge without a count to
reconcile; a row that matches no site any more fails. ``PENDING_SITES`` holds the
sites whose fix waits on another open pull request that changes the same file.

Scope: product code under ``src/kiro_crew`` (an adopted app's wheel copy excepted:
the app's own repository holds that code), ``scripts/``, ``.github/scripts/``,
``packaging/``, the root modules and the helpers under ``test/``. Test modules are
not scanned: each builds the repository it reads, with names it chose. The scan
sees an argv written as one list literal or as a git wrapper's arguments; one
assembled across statements is out of its sight.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path
from typing import Iterator, NamedTuple

import pytest
import source_corpus
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]

NAME_LISTS = {"ls-files", "ls-tree"}
DIFFS = {"diff", "diff-tree", "diff-index", "diff-files", "log", "show", "whatchanged"}
NAME_FORMATS = {"--name-only", "--name-status", "--numstat", "--raw"}
#: Subcommands that read the paths after ``--`` as pathspecs. Not ls-tree, which
#: reads them literally: ``ls-tree HEAD -- te[s]t.py`` lists that file alone.
PATHSPEC_COMMANDS = DIFFS | {
    "add", "rm", "checkout", "restore", "reset", "commit", "stash", "ls-files", "status",
    "grep", "clean", "archive", "shortlog", "rev-list", "format-patch", "blame",
}  # fmt: skip
GLOBAL_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--attr-source"}
HEADER_PREFIXES = ("+++ ", "--- ", "diff --git ")
#: Functions that read a patch header's path as ``git apply`` does.
HEADER_READERS = {"header_path", "diff_git_path", "unquote", "_post_image_path", "_unquoted"}

_PREPARE_PR = "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/"
_GOALS = ("goal-conductor", "goal-ledger-conductor")

#: ``file::function::shape`` -> why that site reads every name right as it is.
SAFE_SITES: dict[str, str] = {
    # Read for emptiness, an exit status or a status code alone.
    "src/kiro_crew/cloud/source.py::_tracked_tree_is_dirty::names:status": "emptiness only",
    "src/kiro_crew/crewmate_worktree.py::remove_run_worktree::names:status": "emptiness only",
    "src/kiro_crew/dashboard/handlers/worktree.py::_worktree_in_use::names:status": "emptiness",
    "src/kiro_crew/frontend.py::_write_build_source_fingerprint::names:status": "emptiness only",
    "src/kiro_crew/git_coord.py::_worktree_has_changes::names:status": "emptiness only",
    "src/kiro_crew/pod/provision.py::_website_dirty::names:status": "emptiness only",
    "src/kiro_crew/slack/code_channels/cleanup.py::_keep_reason::names:status": (
        "emptiness and the `!!` status code only"
    ),
    "src/kiro_crew/slack/code_channels/wrapup.py::_gather_facts_sync::names:status": "emptiness",
    "scripts/kas_bundle_publish.py::_script_commit::names:status": "emptiness only",
    f"{_PREPARE_PR}preflight.py::_main::names:status": "emptiness only",
    "scripts/check_metrics_schema_history.py::_at::names:ls-tree": (
        "existence only; ls-tree takes its paths literally"
    ),
    "test/metrics_schema_helpers.py::base_manifest::names:ls-tree": (
        "existence only; ls-tree takes its paths literally"
    ),
    "src/kiro_crew/dashboard/file_api/editor.py::api_file_diff._run::names:status": (
        "the `??` status code only"
    ),
    "scripts/check_commit_subjects.py::_checker_source::names:ls-tree": (
        "existence only; ls-tree takes its paths literally"
    ),
    # Shown to a person or a model as git prints it; nothing compares the names.
    ".github/scripts/portability_scan.py::added_lines::patch-header": (
        "printed beside the finding; the hunk counts say which lines are headers"
    ),
    "src/kiro_crew/cli_server_update.py::_update::names:status": (
        "a count and the first ten lines, shown as git prints them"
    ),
    "src/kiro_crew/eval/tasks.py::_task_branch_state::names:status": "evidence text only",
    **{
        f"src/kiro_crew/builtin_skills/{goal}/scripts/accept_eval.py::_commit_contents::{shape}": (
            "evidence text only"
        )
        for goal in _GOALS
        for shape in ("names:diff", "names:ls-files")
    },
    f"{_PREPARE_PR}diff_signals.py::main::names:diff": (
        "printed as git prints it; the signals read -z records and changed_paths unquotes each name"
    ),
    f"{_PREPARE_PR}diff_signals.py::adopted_wheel_copy_check::names:diff": (
        "the line form PR Hygiene feeds adopted_wheel_copy_check.py, which reads it as such"
    ),
    f"{_PREPARE_PR}diff_signals.py::_pins_bytes::names:ls-tree": (
        "existence only; ls-tree takes its paths literally"
    ),
    f"{_PREPARE_PR}diff_signals.py::adopted_wheel_copy_check::names:ls-tree": (
        "existence only; ls-tree takes its paths literally"
    ),
    # Read in line form, each name unquoted.
    "scripts/ci_test_map.py::git_name_status::names:diff": "parse_name_status unquotes each name",
    "src/kiro_crew/dashboard/file_api/git_panel.py::api_project_git_status._run::names:status": (
        "core.quotePath=false plus _porcelain_unquote"
    ),
    "scripts/adoption_pin.py::_deleted_copy::names:log": (
        "only <builtins>/<folder>/app.json is read, and an app's folder is named from an"
        " APP_NAME_RE name: lowercase ASCII letters, digits, `_` and `-`"
    ),
    # Read with -z by a wrapper the scan cannot see into.
    f"{_PREPARE_PR}regen_shared.py::regen::names:diff": "_git_paths appends -z",
    # Paths that are constants, or literal by magic, by environment or by contract.
    "scripts/adoption_pin.py::_deleted_copy::pathspec:log": "a constant glob, by design",
    "scripts/check_decisions_history.py::_committable_children::pathspec:ls-files": (
        "its one caller passes the default, the constant DECISIONS_DIR"
    ),
    "scripts/ci_test_selection.py::git_test_files::pathspec:ls-files": (
        "the constant ci_test_map.TESTPATHS"
    ),
    **{
        f"scripts/kas_pin_bump.py::open_pr::pathspec:{verb}": "the constant PIN_FILE"
        for verb in ("checkout", "add", "commit")
    },
    f"{_PREPARE_PR}push_guard_commit.py::_commit_by_name::pathspec:rm": (
        "every path carries :(top,literal)"
    ),
    f"{_PREPARE_PR}push_guard_commit.py::_commit_by_name::pathspec:add": (
        "every path carries :(top,literal)"
    ),
    **{
        f"src/kiro_crew/dashboard/file_diff/sides.py::{owner}::pathspec:ls-files": (
            "the path carries :(top,literal), written as an f-string"
        )
        for owner in (
            "_unmerged",
            "_git_mode",
            "path_is_ignored",
            "_git_reads_text",
            "_index_holds_base",
        )
    },
    "src/kiro_crew/code_fingerprint.py::_git_fingerprint::pathspec:diff": (
        "the pathspec is the work tree itself; the text is only digested"
    ),
    "src/kiro_crew/git_no_index_diff.py::no_index_diff::pathspec:diff": (
        "--no-index takes file system paths, not pathspecs"
    ),
    "src/kiro_crew/remote_session/workspace_tools.py::_git_bodies::pathspec:ls-files": (
        "its run prefix (_git_read) carries --literal-pathspecs"
    ),
    "src/kiro_crew/remote_session/workspace_tools.py::_git_bodies::pathspec:diff": (
        "its run prefix (_git_read) carries --literal-pathspecs"
    ),
    "src/kiro_crew/remote_session/workspace_tools.py::_git_index_entry::pathspec:ls-files": (
        "rows are kept only for the exact name; the run prefix carries --literal-pathspecs"
    ),
    "src/kiro_crew/dashboard/file_api/project_tree.py::_project_tree_repo_ignored::pathspec:ls-files": (
        "its env is _project_tree_literal_env(), which sets GIT_LITERAL_PATHSPECS=1"
    ),
    # Patch text that names no file this code looks up.
    "src/kiro_crew/acp/_dispatch_parts/surfaced_text.py::is_rendered_edit_diff::patch-header": (
        "tests the shape of a diff this module rendered"
    ),
    "src/kiro_crew/llm_helpers_parts/tool_input_denials.py::_diff_candidates::patch-header": (
        "header text is scanned as text, never looked up as a file"
    ),
    "src/kiro_crew/acp/client_copilot.py::_copilot_diff_header_paths::patch-header": (
        "a quoted, unprefixed or rename header makes the diff unreadable and the call denied;"
        " a TAB-suffixed path is judged both whole and cut"
    ),
    "src/kiro_crew/slack/code_channels/workspace/diff.py::_header_paths::patch-header": (
        "a quoted header withholds its section, the diff --git line must read a/<n> b/<n>"
        " exactly, and the TAB after a spaced name is cut"
    ),
    ".github/scripts/review_rounds.py::edits::patch-header": (
        "a finding whose file is not in the list keeps blocking, so a name read wrong hides none"
    ),
    "test/prepare_pr_status_helpers.py::_fake_git_with::names:diff": (
        "a fake git's argv pattern; it runs nothing"
    ),
}

#: Sites whose fix waits on an open pull request that changes the same file. A row
#: that matches no site any more fails like a stale SAFE_SITES row: the pull request
#: that removes the site removes its row too.
PENDING_SITES: dict[str, str] = {}


class Site(NamedTuple):
    path: str
    line: int
    function: str
    shape: str

    @property
    def key(self) -> str:
        return f"{self.path}::{self.function}::{self.shape}"


def _tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.py"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.decode("utf-8", "surrogateescape")
    return [path for path in out.split("\0") if path]


def _adopted_copies() -> tuple[str, ...]:
    pins = json.loads((ROOT / "src/kiro_crew/apps/adoption-pins.json").read_text(encoding="utf-8"))
    return tuple(
        "src/kiro_crew/apps/builtins/" + pin["name"].replace("-", "_") + "/" for pin in pins["pins"]
    )


def in_scope(path: str, adopted: tuple[str, ...]) -> bool:
    name = path.rsplit("/", 1)[-1]
    if path.startswith("test/"):
        return not name.startswith("test_")
    if path.startswith("src/kiro_crew/"):
        is_test = name.startswith("test_") or "/tests/" in path or name == "conftest.py"
        return not (is_test or path.startswith(adopted) or "/_vendor/" in path)
    return path.startswith(("scripts/", ".github/scripts/", "packaging/")) or "/" not in path


def _constants(tree: ast.Module) -> set[str]:
    """Module-level names bound to a string, or to a tuple of strings."""
    found: set[str] = set()
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        value = getattr(node, "value", None)
        literal = isinstance(value, ast.Constant) and isinstance(value.value, str)
        literal = literal or (
            isinstance(value, ast.Tuple)
            and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in value.elts)
        )
        if literal:
            found.update(t.id for t in targets if isinstance(t, ast.Name))
    return found


def _flatten(node: ast.AST) -> Iterator[ast.AST]:
    if isinstance(node, (ast.List, ast.Tuple)):
        for element in node.elts:
            yield from _flatten(element)
    elif isinstance(node, ast.Starred) and isinstance(node.value, (ast.List, ast.Tuple)):
        yield from _flatten(node.value)
    else:
        yield node


def _text(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _is_git(node: ast.AST) -> bool:
    if isinstance(node, ast.Starred):
        node = node.value
    if isinstance(node, ast.Constant):
        return node.value == "git"
    text = ast.unparse(node).lower()
    return "git" in text and "github" not in text and "gitlab" not in text


def _git_argv(node: ast.AST) -> list[ast.AST] | None:
    """The words after git in an argv list literal: ``["git", ...]``, or a list a
    runner prefixes with git, which starts with a subcommand and carries an option."""
    if not isinstance(node, (ast.List, ast.Tuple)) or not node.elts:
        return None
    if _is_git(node.elts[0]):
        return [e for element in node.elts[1:] for e in _flatten(element)]
    words = [e for element in node.elts for e in _flatten(element)]
    first = _text(words[0]) if words else None
    if first in PATHSPEC_COMMANDS | NAME_LISTS and any(
        (_text(w) or "").startswith("-") for w in words[1:]
    ):
        return words
    return None


def _argv(call: ast.Call) -> tuple[list[ast.AST], ast.AST | None] | None:
    """The words after git when *call* runs it, and the list literal they came from
    (None when they are the call's own arguments)."""
    for arg in call.args:
        seq = arg.value if isinstance(arg, ast.Starred) else arg
        if isinstance(seq, (ast.List, ast.Tuple)) and seq.elts and _is_git(seq.elts[0]):
            return [e for element in seq.elts[1:] for e in _flatten(element)], seq
    callee = _callee(call).lower()
    if "git" in callee and "github" not in callee and "gitlab" not in callee:
        for arg in call.args:
            if isinstance(arg, (ast.List, ast.Tuple)):
                return list(_flatten(arg)), arg
        return [e for arg in call.args for e in _flatten(arg)], None
    return None


def _subcommand(argv: list[ast.AST]) -> tuple[str | None, int]:
    """git's subcommand and its index: the first word that is not an option."""
    at = 0
    while at < len(argv):
        word = _text(argv[at])
        if word in GLOBAL_WITH_VALUE:
            at += 2
            continue
        if word is not None and not word.startswith("-"):
            return word, at
        at += 1
    return None, -1


def _shapes(argv: list[ast.AST], constants: set[str], env_literal: bool) -> list[str]:
    sub, at = _subcommand(argv)
    if sub is None:
        return []
    words = {_text(node) for node in argv} - {None}
    shapes = []
    lists_names = sub in NAME_LISTS or (sub in DIFFS and bool(words & NAME_FORMATS))
    lists_names = lists_names or (
        sub == "status"
        and any(w.startswith("--porcelain") or w in {"-s", "--short"} for w in words)
    )
    if lists_names and not words & {"-z", "--null"}:
        shapes.append(f"names:{sub}")
    rest = argv[at + 1 :]
    dashes = [i for i, node in enumerate(rest) if _text(node) == "--"]
    after = rest[dashes[0] + 1 :] if dashes else []
    named = (node.value if isinstance(node, ast.Starred) else node for node in after)
    dynamic = [
        node
        for node in named
        if _text(node) is None and not (isinstance(node, ast.Name) and node.id in constants)
    ]
    literal = "--literal-pathspecs" in words or any(
        w.startswith(":(") and "literal" in w for w in words
    )
    if sub in PATHSPEC_COMMANDS and dynamic and not (literal or env_literal):
        shapes.append(f"pathspec:{sub}")
    return shapes


def _callee(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


def _tests_a_header(call: ast.Call) -> bool:
    """Whether *call* tests a line for a patch header (``startswith`` or ``match``)."""
    if _callee(call) not in {"startswith", "match"}:
        return False
    for element in (e for arg in call.args[:1] for e in _flatten(arg)):
        word = _text(element)
        if word is None and isinstance(element, ast.Constant) and isinstance(element.value, bytes):
            word = element.value.decode("latin-1")
        if word is not None and word.startswith(HEADER_PREFIXES):
            return True
    return False


def _is_header_reader(call: ast.Call) -> bool:
    return _callee(call) in HEADER_READERS


def scan_source(rel: str, source: str) -> list[Site]:
    """Every site of *source*, the file *rel*, with one of the three shapes."""
    if "git" not in source and "+++" not in source:
        return []  # runs no git and reads no patch header
    tree = ast.parse(source, filename=rel)
    constants = _constants(tree)
    sites: list[Site] = []
    seen: set[int] = set()

    def record(node: ast.AST, argv: list[ast.AST], owner: list[str], env_literal: bool) -> None:
        for shape in _shapes(argv, constants, env_literal):
            sites.append(
                Site(rel, getattr(node, "lineno", 0), ".".join(owner) or "<module>", shape)
            )

    def visit(node: ast.AST, owner: list[str], marks: dict[str, bool]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = owner + [child.name]
                inner = {"reads": False, "unquotes": False}
                visit(child, name, inner)
                if not isinstance(child, ast.ClassDef) and inner["reads"] and not inner["unquotes"]:
                    sites.append(Site(rel, child.lineno, ".".join(name), "patch-header"))
                continue
            if isinstance(child, ast.Call):
                marks["reads"] = marks["reads"] or _tests_a_header(child)
                marks["unquotes"] = marks["unquotes"] or _is_header_reader(child)
                found = _argv(child)
                if found is not None:
                    argv, literal = found
                    if literal is not None:
                        seen.add(id(literal))
                    record(child, argv, owner, "GIT_LITERAL_PATHSPECS" in ast.unparse(child))
            elif id(child) not in seen:
                argv = _git_argv(child)
                if argv is not None:
                    seen.add(id(child))
                    record(child, argv, owner, False)
            visit(child, owner, marks)

    visit(tree, [], {"reads": False, "unquotes": False})
    return sites


@source_corpus.untraced()
def scan(paths: list[str]) -> list[Site]:
    return [
        site for rel in paths for site in scan_source(rel, (ROOT / rel).read_text(encoding="utf-8"))
    ]


@pytest.mark.xdist_group(name="tree_scan_test_git_name_guard")
def test_every_git_name_reader_reads_names_safely() -> None:
    adopted = _adopted_copies()
    sites = scan([path for path in _tracked() if in_scope(path, adopted)])
    unsafe = [
        site for site in sites if site.key not in SAFE_SITES and site.key not in PENDING_SITES
    ]
    assert not unsafe, (
        "These git calls can misread a file name. Read a name list with -z, pass paths with "
        "--literal-pathspecs (or :(literal)), read patch headers with scripts/git_names.py, "
        "or add the site to SAFE_SITES with the reason it is safe:\n"
        + "\n".join(f"  {s.path}:{s.line} {s.function}: {s.shape}" for s in unsafe)
    )
    stale = sorted((set(SAFE_SITES) | set(PENDING_SITES)) - {site.key for site in sites})
    assert not stale, (
        "SAFE_SITES or PENDING_SITES rows that match no site any more; remove them:\n  "
        + "\n  ".join(stale)
    )


def test_the_guard_finds_each_shape() -> None:
    """A positive control: one site of each shape, and the safe form of two of them."""
    source = (
        "import subprocess\n"
        "def names():\n"
        "    return subprocess.run(['git', 'diff', '--name-only', 'HEAD']).stdout.splitlines()\n"
        "def safe_names():\n"
        "    return subprocess.run(['git', 'diff', '--name-only', '-z', 'HEAD']).stdout\n"
        "def glob(path):\n"
        "    return subprocess.run(['git', 'log', '-1', '--', path])\n"
        "def literal(path):\n"
        "    return subprocess.run(['git', '--literal-pathspecs', 'log', '-1', '--', path])\n"
        "def headers(text):\n"
        "    return [line[6:] for line in text.splitlines() if line.startswith('+++ b/')]\n"
    )
    found = {(site.function, site.shape) for site in scan_source("scripts/probe.py", source)}
    assert found == {("names", "names:diff"), ("glob", "pathspec:log"), ("headers", "patch-header")}


# -- Printed names -------------------------------------------------------------------
#
# The CI scripts above now read each name as it is, so a name can hold a newline. A
# printed name goes through ``git_names.shown`` (``docs_only.shown`` and each tree
# scan's ``_shown`` call it or copy it), which C-quotes a name holding a control
# character, so one name is one line of output. The scan flags an f-string field
# named ``path`` or ``name`` in these files that is not such a call.

CI_FACING = (
    ".github/scripts/take_away_check.py",
    ".github/scripts/backend_lint_scope.py",
    ".github/scripts/docs_only.py",
    ".github/scripts/sibling_list_check.py",
    "scripts/ci_main_red_skip.py",
    "scripts/ci_test_selection.py",
    "scripts/ci_test_selection_windows.py",
    "scripts/ci_test_map.py",
    "scripts/check_brand_name.py",
    "scripts/check_harness_parity.py",
    "scripts/check_memory_store_seam.py",
    "scripts/check_cwd_relative_repo_reads.py",
    "scripts/generate_tips_catalog.py",
)
_NAME_FIELDS = {"path", "name"}

#: ``file::function::field`` -> why that field is no name read from git.
SAFE_PRINTS: dict[str, str] = {
    **{
        f"{rel}::{function}::path": "the script's own sibling file, loaded by path"
        for rel, function in (
            (".github/scripts/take_away_check.py", "_load_git_names"),
            (".github/scripts/backend_lint_scope.py", "_docs_only"),
        )
    },
    **{
        f".github/scripts/sibling_list_check.py::{function}::path": (
            "a path from one 'Sibling:' line of the PR body, which holds no line break"
        )
        for function in ("check",)
    },
    "scripts/ci_test_selection.py::load_bundle::path": "the bundle file the caller names",
    "scripts/ci_test_selection_windows.py::calls_into::alias.name": "a dotted module name",
    "scripts/ci_test_map.py::_check_map::path": "the map file the caller names",
    "scripts/ci_test_map.py::read_json::path": "the map file the caller names",
    "scripts/ci_test_map.py::_cmd_check::name": "a table name of the bundle schema",
    "scripts/ci_test_map.py::read::path": "a `rev:path` argument to git show, not output",
    "scripts/ci_test_map.py::changed_functions::path": "a `rev:path` argument to git show",
    "scripts/ci_test_map.py::_cmd_core::path": "a line of the core list file, not output",
    "scripts/ci_test_map.py::imported_modules::alias.name": "a dotted module name",
    "scripts/check_harness_parity.py::_narrowed::name": "a feature-set name of the gate",
    "scripts/check_harness_parity.py::check_coverage::name": "a harness name of the gate",
}


def scan_printed_names(rel: str, source: str) -> set[str]:
    """``file::function::field`` of each name field not passed through a shown()."""
    tree = ast.parse(source)
    found: set[str] = set()

    def visit(node: ast.AST, function: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.FormattedValue):
            value = node.value
            field = value.attr if isinstance(value, ast.Attribute) else getattr(value, "id", None)
            if field in _NAME_FIELDS:
                found.add(f"{rel}::{function}::{ast.unparse(value)}")
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, "<module>")
    return found


def test_every_printed_name_is_shown_as_git_prints_it() -> None:
    found = {
        key
        for rel in CI_FACING
        for key in scan_printed_names(rel, (ROOT / rel).read_text(encoding="utf-8"))
    }
    unsafe = sorted(found - set(SAFE_PRINTS))
    assert not unsafe, (
        "These fields print a name as it is; a name can hold a line break, so print "
        "git_names.shown(<name>), or add the field to SAFE_PRINTS with why it is no "
        "name read from git:\n  " + "\n  ".join(unsafe)
    )
    stale = sorted(set(SAFE_PRINTS) - found)
    assert not stale, "SAFE_PRINTS rows that match no field any more:\n  " + "\n  ".join(stale)


def test_the_printed_name_scan_finds_a_raw_name() -> None:
    """A positive control: a raw name field is found, a shown() one is not."""
    source = (
        "def report(path, name):\n"
        "    print(f'{path} and {shown(name)}')\n"
        "    return f'{fd.path}: {git_names.shown(fd.path)}'\n"
    )
    assert scan_printed_names("scripts/probe.py", source) == {
        "scripts/probe.py::report::path",
        "scripts/probe.py::report::fd.path",
    }


# -- Parsed git output ---------------------------------------------------------------
#
# Config can change what git prints (colour, quoting, prefixes, a text converter or
# an external diff, a signature check). Each call whose output is parsed goes
# through one runner that pins it: ``git_names.git_argv`` for ``scripts/`` and the
# CI scripts that can load it, and a copy of the same set where that module cannot
# be loaded: the package (it does not ship ``scripts/``), the prepare-pr skill (its
# scripts load alone), the remote workspace guest, and the sparse-checkout
# ``backend_lint_scope.py``.

#: Files whose git calls all go through ``git_names.git_argv``.
ROUTED = tuple(
    rel
    for rel in CI_FACING
    if rel not in (".github/scripts/backend_lint_scope.py", ".github/scripts/sibling_list_check.py")
)

#: ``file::function`` -> the runner name each parsing call there must use.
PINNED_CALLS: dict[str, str] = {
    ".github/scripts/backend_lint_scope.py::changed_paths": "_PINNED",
    ".github/scripts/sibling_list_check.py::_git": "_PINNED",
    "src/kiro_crew/platform/update_governance.py::hidden_worktree_edits": "git_output_args",
    "src/kiro_crew/dashboard/file_api/editor.py::api_file_diff": "git_output_args",
    "src/kiro_crew/git_no_index_diff.py::no_index_diff": "git_output_args",
    **{
        f"src/kiro_crew/dashboard/file_api/project_tree.py::{function}": "git_output_args"
        for function in (
            "_project_tree_nested_repos",
            "_project_tree_nested_ignored",
            "_project_tree_ignored_dotfiles",
            "_project_tree_repo_ignored",
            "_project_tree_listing",
        )
    },
    "src/kiro_crew/remote_session/workspace_tools.py::_git_read": "GIT_OUTPUT_CONFIG",
    f"{_PREPARE_PR}diff_signals.py::main": "parse_git",
    f"{_PREPARE_PR}resolve_profile.py::_ref_ls": "git_output",
    f"{_PREPARE_PR}resolve_profile.py::_base_commit_profile": "git_output",
    f"{_PREPARE_PR}push_guard_index.py::_unmerged": "git_output",
    f"{_PREPARE_PR}push_guard_index.py::_staged": "git_output",
    f"{_PREPARE_PR}push_guard_commit.py::_index_entries": "git_output",
}


def direct_git_lists(source: str) -> list[int]:
    """Lines of each list literal that starts with the program ``"git"``."""
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.List)
        and node.elts
        and isinstance(node.elts[0], ast.Constant)
        and node.elts[0].value == "git"
    ]


def test_every_routed_git_call_is_built_by_git_argv() -> None:
    direct = {
        rel: lines
        for rel in ROUTED
        if (lines := direct_git_lists((ROOT / rel).read_text(encoding="utf-8")))
    }
    assert not direct, (
        "These git calls bypass git_names.git_argv, so a caller's config can change "
        f"the output they parse: {direct}"
    )


def test_the_direct_git_list_scan_finds_one() -> None:
    source = (
        "import subprocess\nsubprocess.run(['git', 'diff'])\nsubprocess.run(gn.git_argv('diff'))\n"
    )
    assert direct_git_lists(source) == [2]


def _names_in(rel: str, function: str) -> set[str]:
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function:
            return {
                n.id if isinstance(n, ast.Name) else n.attr
                for n in ast.walk(node)
                if isinstance(n, (ast.Name, ast.Attribute))
            }
    raise AssertionError(f"{rel} has no function {function}")


@pytest.mark.parametrize("key", sorted(PINNED_CALLS))
def test_each_parsing_call_outside_scripts_uses_its_pinned_runner(key: str) -> None:
    rel, function = key.split("::")
    assert PINNED_CALLS[key] in _names_in(rel, function)


def _constant(rel: str, name: str) -> tuple[str, ...]:
    for node in ast.walk(ast.parse((ROOT / rel).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError(f"{rel} defines no {name}")


def test_every_copy_of_the_pinned_output_config_is_the_same() -> None:
    reference = _constant("scripts/git_names.py", "SAFE_CONFIG")
    for rel in (
        "src/kiro_crew/git_output.py",
        f"{_PREPARE_PR}_tool_argv.py",
        "src/kiro_crew/remote_session/workspace_tools.py",
        ".github/scripts/backend_lint_scope.py",
        ".github/scripts/sibling_list_check.py",
    ):
        assert _constant(rel, "GIT_OUTPUT_CONFIG") == reference, rel


#: The ways a decoder of git's C-quoted names has been spelled here: a letter-to-byte
#: table, a byte-to-letter table, or a regex class of the letter escapes.
_C_UNQUOTE_SPELLINGS = re.compile(
    r"""["']a["']\s*:\s*7\s*,\s*["']b["']\s*:\s*8|0x07\s*:\s*b?["']a["']|abtnvfr"""
)


@pytest.mark.parametrize(
    ("folder", "decoder"),
    [
        ("scripts", "scripts/git_names.py"),
        # The skill's scripts load alone, so they hold their own one decoder.
        (_PREPARE_PR.rstrip("/"), f"{_PREPARE_PR}_tool_argv.py"),
    ],
)
def test_scripts_hold_one_git_c_unquote(folder: str, decoder: str) -> None:
    """Each scripts folder holds one decoder of git's C-quoted names: a second copy
    drifts, as two did on malformed spellings."""
    copies = sorted(
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / folder).glob("*.py")
        if _C_UNQUOTE_SPELLINGS.search(path.read_text(encoding="utf-8"))
    )
    assert copies == [decoder]


_PREPARE_PR_PROVE = load_skill_script("git_name_guard_prove", ROOT / _PREPARE_PR / "prove.py")
_PREPARE_PR_DIFF_SIGNALS = load_skill_script(
    "git_name_guard_diff_signals", ROOT / _PREPARE_PR / "diff_signals.py"
)


@pytest.mark.parametrize(
    ("spelling", "prove_reads", "diff_signals_reads"),
    [
        ("plain.py", "plain.py", "plain.py"),
        ('""', "", ""),
        ('"', '"', '"'),
        ('"tab\\there.py"', "tab\there.py", "tab\there.py"),
        ('"a\\"b"', 'a"b', 'a"b'),
        ('"caf\\303\\251.py"', "caf\u00e9.py", "caf\u00e9.py"),
        # Not UTF-8: prove keeps the byte to hand back to git apply, diff_signals
        # reads it as the rest of git's output, with replacement.
        ('"\\377x"', "\udcffx", "\ufffdx"),
        # Escapes git does not write.
        ('"bad\\q"', EnvironmentError, '"bad\\q"'),
        ('"x\\"', EnvironmentError, '"x\\"'),
        ('"\\400"', EnvironmentError, '"\\400"'),
    ],
)
def test_prepare_pr_scripts_read_a_quoted_name_through_the_one_decoder(
    spelling: str, prove_reads: str | type[Exception], diff_signals_reads: str
) -> None:
    """A malformed spelling stops prove, which would revert a file under a guessed
    name, and stays as printed in diff_signals' listing."""
    if isinstance(prove_reads, type):
        with pytest.raises(prove_reads):
            _PREPARE_PR_PROVE._unquoted(spelling)
    else:
        assert _PREPARE_PR_PROVE._unquoted(spelling) == prove_reads
    assert _PREPARE_PR_DIFF_SIGNALS.git_unquoted(spelling) == diff_signals_reads
