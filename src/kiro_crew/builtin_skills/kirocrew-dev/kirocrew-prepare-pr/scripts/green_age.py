#!/usr/bin/env python3
"""green_age.py - has this head's CI green expired because the base moved?

A pull request's green is a verdict about ``refs/pull/<N>/merge`` at the moment
the run was triggered, not about the branch. Nothing re-derives it when the base
branch moves, so a head that passed hours ago can be merged against a base whose
new commits its tests never saw. That is not hypothetical: a PR ran CI once,
waited about ten hours for review, and merged with no re-run after two other
PRs had added tests that the merged change makes fail. The red surfaced on an
unrelated PR two hours later.

This script answers the one question that decides whether the wait invalidated
the verdict: **did the base move in files this PR also touches?**

* ``moved``  - ``git diff --name-only --no-renames <merge-base> origin/<base>``, the
  files the base gained or changed since the commit this head was tested on top of.
  kirocrew-prepare-pr rebases before every push, and keeps a clean re-check's
  rebase local, so the merge base of the measured head and ``origin/<base>`` IS
  the base tip the latest green (CI or local re-check) was measured on.
* ``mine``   - the PR's own changed files, from GitHub's REST list
  (``gh api --paginate repos/{owner}/{repo}/pulls/<N>/files``) with ``--pr``,
  otherwise ``git diff --name-only --no-renames origin/<base>...HEAD``. Either way
  what a file of the PR says, and whether it still exists, are read from the
  measured head.

The CLI measures ``HEAD``. With ``--pr N`` it measures ``HEAD`` only while that is
PR N's published head, or a clean rebase of it onto a base no older than the
published head's: the loop's re-check, kept local. From any other checkout (main's
tip, another branch, a stale copy of the PR) it measures PR N's published head,
fetched from ``refs/pull/N/head`` when this clone lacks it. PR N's head is read
again after its file list, so the list always belongs to the head measured. A head
that cannot be resolved, or that moved between the two reads, is exit 2.

Both lists name a renamed file under its old and its new path (``--no-renames``,
and the REST list's ``previous_filename``): a file that still names the old path,
or edits it, overlaps the rename. ``gh pr view --json files`` names a rename by its
new path only, and lists at most 100 files.

An overlap between the two is reported in one of four classes, most direct
first. Each class exists because it has been observed to break a green head:

1. ``same-file``  - both sides edited one file. Textual conflict or silent
   semantic collision.
2. ``same-dir``   - the two files share a parent directory, named by its full path,
   that is a MODULE. A parent that only describes layout (``test/``, ``scripts/``,
   ``.github/``) does not count: those are flat directories holding thousands of
   unrelated files, so treating one as a module would make every moved test file
   collide with every PR that touches any test. ``.github/workflows/`` is flat
   too: two workflows count only when one names the other's path (a caller and
   the reusable workflow it uses). Two files of prose or media (``docs/ci/*.md``,
   screenshots), in any folder, a layout folder or the repository root included,
   count only when one links the other in a way the merge can break: a link to a
   file the other side renamed or deleted, or to one of its headings. A link
   between two files both sides only edited still resolves. A file of prose or
   media beside code in a module counts.
3. ``import``     - a moved ``.py`` imports a module this PR changed, absolute or
   relative. The moved file is a caller whose behaviour this PR redefines.
4. ``test-stem``  - a moved ``test_<stem>.py`` whose stem prefix names a folder
   this PR changed. This is the incident's own shape: new tests in
   ``test/test_ledger_*.py`` against a changed ``src/kiro_crew/ledger/``, which share
   no path component at all. A prefix that spells a Python package under ``src/``
   by its path below the top-level package (``ledger``) counts on its own; any
   other folder it names counts only when the test also names that folder: by its
   path (whole, or as quoted parts joined by ``/``), by a trailing part of it that
   no other folder ends with, or by its dotted name. So
   ``test_ci_*`` reaches ``docs/ci/`` or ``scripts/ci/`` only from a test that names
   it, and ``test_backend_*`` only the ``backend`` package the test names.

**This is information for the merger, never a merge gate.** It runs client-side,
during the review wait, and costs anything only on a PR whose files actually
collide. It adds no required check and slows no merge.

A STALE answer always tells the caller to re-check on a local rebase and push
only on a conflict or a red this PR causes.
The loop's own cycle and runtime bounds stop a watch that cannot converge.

Usage:  python3 green_age.py [--base BRANCH] [--pr N]
Exit:   0 FRESH (no overlap) | 30 STALE (rebase and re-run)
        | 2 environment error
"""

import argparse
import ast
import collections
import functools
import importlib.util
import os
import re
import subprocess
import sys
import warnings


def _sibling(filename, name):
    """``filename`` beside this script, loaded by path and without writing bytecode."""
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError("cannot import kirocrew-prepare-pr sibling " + filename)
    module = importlib.util.module_from_spec(spec)
    writes_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = writes_bytecode
    return module


# argv[0] resolution and the batch-launcher guard ``run`` applies.
_tool_argv = _sibling("_tool_argv.py", "_prepare_pr_green_age_tool_argv")

# Exit codes, named so the callers in SKILL.md and pr_status.py cannot drift
# from the values here.
EXIT_FRESH = 0
EXIT_STALE = 30
EXIT_ENV = 2

# Directory components that name a layout, not a module. A parent whose last
# component is one of these is not evidence that two files belong together --
# `test/` is one flat directory holding thousands of unrelated files, so treating
# it as a module directory makes every moved test file collide with every PR that
# touches any test.
GENERIC_DIR_NAMES = frozenset(
    {
        "src",
        "test",
        "tests",
        "scripts",
        "website",
        "lib",
        "app",
        "docs",
        "packages",
        "public",
        "assets",
        ".github",
    }
)

# The LINE reading of a file (see `_import_statements`): `from X import a, b` and
# `import X.Y, Z`, with optional indentation, since an import inside a function
# body -- or inside a child-process script held in a string -- binds the same
# module as one at column 0. The base is either a (possibly relative) dotted name
# or dots alone: a bare `from . import a` / `from .. import a` names no module
# after its dots.
_IMPORT_RE = re.compile(
    r"^[ \t]*(?:from[ \t]+(?P<from>\.*[A-Za-z_][\w.]*|\.+)[ \t]+import[ \t]+(?P<names>.+)"
    r"|import[ \t]+(?P<plain>[A-Za-z_][\w.,\t ]*))$",
    re.MULTILINE,
)

# git prints every path with forward slashes, on every OS. Every split and join
# below is applied to git's own output -- a repository path, never a filesystem
# path -- so the separator is git's and pathlib would be the wrong tool: it would
# rewrite a repository path into a host path on Windows. Named so that is legible
# at each call site, the way diff_signals.py already does it.
GIT_SEP = "/"
GITHUB_WORKFLOWS_DIR = ".github/workflows"

# Prose and media: read by people, not built or imported, so two files of these kinds
# in one folder are coupled only through a link or an embedded image one shows of the
# other (`docs/ci/` is a set of separate documents that link each other).
_PROSE_SUFFIXES = (".md", ".mdx", ".rst")
# Media is never read: the docs lint checks no link inside it, and most of it is binary.
_MEDIA_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".mp4",
    ".mov",
    ".webm",
    ".pdf",
)
_PROSE_OR_MEDIA_SUFFIXES = _PROSE_SUFFIXES + _MEDIA_SUFFIXES

# Quoted path parts joined by pathlib's `/` operator: `ROOT / "docker" / "seccomp"`.
_SLASH_JOINED_PARTS = re.compile(r"""["']\s*/\s*["']""")

# What links a heading right after a file's name: `#part`, or a query first
# (`e2e-gate.md?plain=1#part`).
_HEADING_AFTER_NAME = re.compile(r"(?:\?[^#\s)]*)?#")

#: What a tree's file list says about its folders; built by ``tree_facts``.
TreeFacts = collections.namedtuple("TreeFacts", ["packages", "stem_names", "unique_tails"])

# How many overlap entries the human line prints before it summarises the rest.
# The list is one line in a poll cycle's output, not a report.
_OVERLAP_PRINT_CAP = 12


def run(args):
    """Run a command; return (returncode, stdout, stderr) as stripped text.

    Every command this script issues goes through ONE runner, and
    :func:`summarize` takes it as a parameter, so an embedding caller
    (``pr_status.py``) reuses its own audited runner rather than the script
    growing a second, separately-stubbed way to reach git.
    """
    try:
        argv, refused = _tool_argv.resolve(args)
        if refused:
            return refused
        if "-z" in args:
            # Bytes, and stdout unstripped: text mode turns a CR inside a name into a
            # newline, and a strip drops a space the first name starts with.
            raw = subprocess.run(argv, capture_output=True)
            out = raw.stdout.decode("utf-8", "replace")
            return raw.returncode, out, raw.stderr.decode("utf-8", "replace").strip()
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace")
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except OSError as exc:
        return 127, "", "{}: {}".format(args[0], exc)


def err(msg):
    sys.stderr.write(msg + "\n")


class EnvError(Exception):
    """An environment or state problem: freshness could not be determined.

    Raised rather than returned so no caller can mistake "could not tell" for
    "fresh". :func:`summarize` converts it into ``ok: False`` plus a reason, and
    :func:`main` into exit 2.
    """


def _lines(text):
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


def _nul_paths(text):
    """Paths from ``git diff --name-only -z``. Line output C-quotes a non-ASCII
    name, and the quoted spelling never matches the PR's own file list."""
    return [path for path in (text or "").split("\0") if path.strip()]


def dotted_module_paths(paths):
    """Dotted import paths for the ``.py`` files in ``paths``.

    A leading ``src/`` is dropped because it is a source root, not a package,
    and ``__init__.py`` resolves to its package rather than to a submodule that
    no import names.
    """
    dotted = set()
    source_root = "src" + GIT_SEP
    for path in paths:
        if not path.endswith(".py"):
            continue
        rel = path[len(source_root) :] if path.startswith(source_root) else path
        parts = rel[: -len(".py")].split(GIT_SEP)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and all(re.match(r"^[A-Za-z_]\w*$", p) for p in parts):
            dotted.add(".".join(parts))
    return dotted


def _package_of(path):
    """The dotted package a ``.py`` file's own relative imports resolve against.

    ``src/kiro_crew/knowledge/retrieval.py`` -> ``kiro_crew.knowledge``. Returns
    None when the path is not a ``.py`` file whose parts are all identifiers, since
    a relative import inside it cannot be resolved either.
    """
    if not path.endswith(".py"):
        return None
    source_root = "src" + GIT_SEP
    rel = path[len(source_root) :] if path.startswith(source_root) else path
    # Dropping the last part gives the package either way: a module's package is
    # its directory, and __init__.py's own package is the directory it defines.
    parts = rel[: -len(".py")].split(GIT_SEP)[:-1]
    if not parts or not all(re.match(r"^[A-Za-z_]\w*$", p) for p in parts):
        return None
    return ".".join(parts)


def _resolve_relative(base, package):
    """``..x`` inside package ``a.b.c`` -> ``a.b.x``; "" when it cannot resolve.

    One leading dot is the file's own package, each further dot climbs one level,
    exactly as Python resolves it. Climbing past the top is not a real import, so
    it resolves to nothing rather than to a guess.
    """
    if not package:
        return ""
    dots = len(base) - len(base.lstrip("."))
    tail = base[dots:]
    parts = package.split(".")
    # Climbing to or past the root is not a real import, so it resolves to
    # nothing rather than to a top-level guess.
    if dots - 1 >= len(parts):
        return ""
    anchor = parts[: len(parts) - (dots - 1)]
    return ".".join(anchor + ([tail] if tail else []))


def imported_modules(text, path=""):
    """Every dotted name the ``import`` statements in ``text`` bind.

    ``from X import a, b`` yields ``X``, ``X.a`` and ``X.b``: which of the three
    a name refers to is not decidable from the text, and for an overlap test any
    of them is enough.

    A RELATIVE import is resolved against ``path``'s own package when one is
    given, because skipping it is a false FRESH -- the dangerous direction.
    ``src/kiro_crew/knowledge/retrieval.py`` writing ``from .._sqlite_compat
    import x`` binds ``kiro_crew._sqlite_compat``, and a PR changing that module
    is a real overlap that a skipped import reports as no overlap at all. A bare
    relative import is the same rule with an empty tail:
    ``src/kiro_crew/taskq/dependency.py`` writing ``from . import adapters``
    binds ``kiro_crew.taskq`` and ``kiro_crew.taskq.adapters``: the named
    submodule is matched like any other, and a name that is not a module -- a
    function the package's ``__init__.py`` defines -- still reaches that
    ``__init__.py`` through the package entry. With no
    ``path`` (a bare text probe) a relative target cannot be resolved and is
    skipped, which is why the callers always pass one.
    """
    found: set[str] = set()
    package = _package_of(path) if path else None
    for base, names in _import_statements(text or ""):
        if base is None:
            found.update(name for name in names if name and not name.startswith("."))
            continue
        if base.startswith("."):
            base = _resolve_relative(base, package)
        if not base:
            continue
        found.add(base)
        # `*` and anything else that is not an identifier names no submodule.
        for leaf in names:
            if re.match(r"^[A-Za-z_]\w*$", leaf):
                found.add(base + "." + leaf)
    return found


@functools.lru_cache(maxsize=256)
def _import_statements(text):
    """``(base, names)`` for every import ``text`` makes, read two ways at once.

    ``base`` is None for a plain ``import a.b, c``, whose ``names`` are the
    modules, and otherwise the ``from`` target spelled with its leading dots.

    The syntax tree (:func:`_parsed_imports`) reads what a line scan misreads:
    a trailing comment, a ``)`` inside one, a statement split across lines. The
    line scan (:func:`_scanned_imports`) reads what the tree cannot: an import
    inside a string a test hands to a child interpreter, which really runs it,
    and every import of a blob that does not parse. Their UNION is used, so
    neither reading can turn an overlap the other sees into a false FRESH; an
    import-shaped line in a docstring over-reports, which is the safe direction.

    A leading byte-order mark is dropped first: ``git show`` keeps it, and it
    would fail the parse and hide the first line from the scan.

    Cached because :func:`_imports_touch` re-reads a facade package's
    ``__init__.py`` for every moved file that imports the package, and a parse
    costs an order of magnitude more than the line scan.
    """
    text = text.lstrip("\ufeff")
    return tuple(_parsed_imports(text) or ()) + tuple(_scanned_imports(text))


def _parsed_imports(text):
    """The import statements in ``text``'s syntax tree, or None when it does not parse.

    It does not parse when the syntax is newer than the running interpreter, the
    blob is truncated, or it nests deeper than the parser's stack (CPython raises
    MemoryError for that one). A blob's compile-time warnings (an invalid escape
    in a string) are not this script's output, so they are silenced.

    Only statement lists are walked: an import is always a statement, and
    visiting every expression node costs ten times as much for nothing.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    statements: list[tuple[str | None, list[str]]] = []
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Import):
            statements.append((None, [alias.name for alias in node.names]))
        elif isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            statements.append((base, [alias.name for alias in node.names]))
        # Bodies of functions, classes, branches, loops, `with`, `try` and its
        # handlers, and `match` cases. An expression's `body`/`orelse` (a lambda,
        # a conditional expression) is a single node, never a list.
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            children = getattr(node, field, None)
            if isinstance(children, list):
                pending.extend(children)
    return statements


def _scanned_imports(text):
    """The ``(base, names)`` of :func:`_import_statements`, from a line scan."""

    def leaves(spelled):
        return [chunk.strip().split(" as ")[0].strip() for chunk in spelled.split(",")]

    statements: list[tuple[str | None, list[str]]] = []
    for m in _IMPORT_RE.finditer(text):
        if m.group("plain"):
            statements.append((None, leaves(m.group("plain"))))
            continue
        names = m.group("names").split("#", 1)[0].strip()
        if names.startswith("(") and ")" not in names:
            # A parenthesized import spans lines; its names run to the close paren.
            close = text.find(")", m.end())
            names += re.sub(r"#[^\n]*", "", text[m.end() : close if close != -1 else None])
        statements.append((m.group("from"), leaves(names.strip("()"))))
    return statements


def _package_init_paths(package):
    rel = package.replace(".", GIT_SEP) + GIT_SEP + "__init__.py"
    return ("src" + GIT_SEP + rel, rel)


def _module_paths(module):
    rel = module.replace(".", GIT_SEP)
    return ("src" + GIT_SEP + rel + ".py", rel + ".py") + _package_init_paths(module)


def _literal_str_seq(node):
    if isinstance(node, (ast.Tuple, ast.List)):
        values = [elt.value for elt in node.elts if isinstance(elt, ast.Constant)]
        if len(values) == len(node.elts) and all(isinstance(v, str) for v in values):
            return values
    return None


def _facade_owners(text):
    """Owner dotted names a mirrored facade module declares, or [].

    A split module's facade calls ``_facade_mirror.install(module, owners)``
    where ``owners`` is a literal tuple/list of dotted names or a module-level
    name bound to one (``_OWNERS`` in ``cli_server.py``). A computed owner
    list stays unmatched rather than guessed.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse((text or "").lstrip("\ufeff"))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    bound = {}
    for node in tree.body:
        targets = []
        value = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        seq = _literal_str_seq(value) if value is not None else None
        if seq is not None:
            for target in targets:
                if isinstance(target, ast.Name):
                    bound[target.id] = seq
    owners = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "install"):
            continue
        if not (isinstance(func.value, ast.Name) and func.value.id.endswith("_facade_mirror")):
            continue
        arg = node.args[1] if len(node.args) > 1 else None
        if arg is None:
            arg = next((kw.value for kw in node.keywords if kw.arg == "owners"), None)
        seq = _literal_str_seq(arg) if arg is not None else None
        if seq is None and isinstance(arg, ast.Name):
            seq = bound.get(arg.id)
        if seq:
            owners.extend(seq)
    return owners


def _imports_touch(imported, changed_dotted, read=None, _seen=None):
    """The changed module an import binds, or "" when none.

    Matching runs in both directions on a dot boundary: importing
    ``kiro_crew.ledger.store`` reaches a changed ``kiro_crew/ledger/__init__.py``
    (package below module), and importing the package ``kiro_crew.ledger``
    reaches a changed ``kiro_crew/ledger/store.py`` (module below package).
    The package-above-module direction is bounded to the changed module's own
    parent package, and never to a top-level token: every module sits below the
    source-root package, so ``from kiro_crew import X`` would otherwise reach
    every changed file. That form still matches through its ``kiro_crew.X`` name.
    A deeper package still reaches the changed module when its ``__init__.py``,
    read through ``read``, imports toward it: a facade that re-exports a module
    two levels down is a real dependency. A mirrored facade module likewise
    reaches every owner module its ``_facade_mirror.install`` call declares,
    even though those owners are siblings, not below it.
    """
    seen = set() if _seen is None else _seen
    for target in sorted(imported):
        for changed in sorted(changed_dotted):
            if target == changed or target.startswith(changed + "."):
                return changed
            if "." not in target or not changed.startswith(target + "."):
                continue
            if changed.rsplit(".", 1)[0] == target:
                return changed
            if read and (target, changed) not in seen:
                seen.add((target, changed))
                for path in _package_init_paths(target):
                    text = read(path)
                    if text and _imports_touch(imported_modules(text, path), {changed}, read, seen):
                        return changed
    if read:
        # A mirrored facade (``kiro_crew.cli_server``) serves names defined in
        # owner modules that are not below it (``kiro_crew.cli_server_restart``),
        # so neither direction above reaches them. Read each imported module
        # and count it when its declared owners hold the changed module.
        for target in sorted(imported):
            if "." not in target:
                continue
            for changed in sorted(changed_dotted):
                if ("facade", target, changed) in seen:
                    continue
                seen.add(("facade", target, changed))
                for path in _module_paths(target):
                    text = read(path)
                    if text and changed in _facade_owners(text):
                        return changed
    return ""


def test_stem_prefixes(path):
    """Cumulative underscore prefixes of a ``test_<stem>.py`` file's stem.

    ``test/test_ledger_retention.py`` yields ``ledger`` and
    ``ledger_retention``, so the file can be matched against a directory named
    for either.
    """
    name = path.rsplit(GIT_SEP, 1)[-1]
    if not name.startswith("test_") or not name.endswith(".py"):
        return []
    parts = [p for p in name[len("test_") : -len(".py")].split("_") if p]
    return ["_".join(parts[: i + 1]) for i in range(len(parts))]


def _is_github_workflow(path):
    """True for a GitHub workflow file, ``.github/workflows/<name>``.

    That directory is flat: each workflow is its own file, so two of them are coupled
    only when one names the other, as a caller names a reusable workflow in
    ``uses: ./.github/workflows/<name>``. Its name says nothing about code either:
    ``workflows`` is also ``src/kiro_crew/workflows/``, the engine every
    ``test/test_workflows_*.py`` covers.
    """
    return path.startswith(GITHUB_WORKFLOWS_DIR + GIT_SEP)


def _names_path(text, path):
    """True when ``text`` holds ``path`` whole, as a caller names the reusable workflow
    it uses: ``uses: ./.github/workflows/<name>``."""
    return path in text


def _link_can_break(text, path, gone):
    """True when ``text`` names the file at ``path`` the way a link or an image in a
    sibling document does, and merging both sides can break that link: it names one
    of the file's headings (``e2e-gate.md#gate``), which an edit can rename, or the
    file is in ``gone``, renamed or deleted by the side that changed it.

    A name counts bare (``e2e-gate.md``) or after a path to the file's own folder
    (``./``, ``docs/ci/``, ``/`` at the root); after any other path it names another
    folder's file. A link to a file both sides only edited still resolves after the
    merge.

    shortcut: a link through another folder (``../ci/gate.md``) to a file one side
    moves out of this folder is not matched; resolve each link to its target path
    if such a move ever goes unnoticed.
    """
    folder = _parent(path)
    name = re.escape(path.rsplit(GIT_SEP, 1)[-1])
    for match in re.finditer(r"(?<![\w.-])" + name + r"(?![\w-])", text):
        before = text[: match.start()]
        if before.endswith(GIT_SEP) and not _names_own_folder(before, folder):
            continue
        if _HEADING_AFTER_NAME.match(text, match.end()) or path in gone:
            return True
    return False


def _names_own_folder(before, folder):
    """True when ``before``, the text ahead of a file name that ends in ``/``, ends
    with a path to ``folder``: ``./``, the folder's own path, or ``/`` at the root."""
    if before.endswith("./") and not before.endswith("../"):
        return True
    own = folder + GIT_SEP if folder else GIT_SEP
    return bool(re.search(r"(?<![\w.-])" + re.escape(own) + r"\Z", before))


def _partner_by_reference(moved, changed, read_base, read_head, names):
    """The first of ``changed`` that the moved file names or that names it, as
    ``names(text, path)`` judges, else "".

    The moved file is read as the base has it now. A changed file is read both as
    the base has it and as this PR has it, so a reference this PR adds counts, and
    one this PR removes still counts, which only over-reports.
    """
    if not changed:
        return ""
    moved_text = read_base(moved)
    for path in changed:
        if (
            names(moved_text, path)
            or names(read_base(path), moved)
            or names(read_head(path), moved)
        ):
            return path
    return ""


def _parent(path):
    return path.rsplit(GIT_SEP, 1)[0] if GIT_SEP in path else ""


def tree_facts(paths):
    """What ``paths``, a tree's files, say about its folders.

    ``packages`` holds every folder with an ``__init__.py``; ``stem_names`` maps each
    test-stem spelling to the one package under ``src/`` it names (see
    ``_stem_names``); ``unique_tails`` maps a trailing part of a folder's path, such
    as ``state_parts`` or ``dashboard/state_parts``, to the one folder that ends so.
    """
    packages = frozenset(
        _parent(path) for path in paths if path.rsplit(GIT_SEP, 1)[-1] == "__init__.py"
    ) - {""}
    folders = set()
    for path in paths:
        parent = _parent(path)
        while parent and parent not in folders:
            folders.add(parent)
            parent = _parent(parent)
    by_tail = collections.defaultdict(set)
    for folder in folders:
        parts = folder.split(GIT_SEP)
        for start in range(1, len(parts)):
            by_tail[GIT_SEP.join(parts[start:])].add(folder)
    unique = {tail: next(iter(found)) for tail, found in by_tail.items() if len(found) == 1}
    return TreeFacts(packages, _stem_names(packages), unique)


def _stem_names(packages):
    """``{spelling: (package, full)}`` for each test-stem spelling of one package.

    A package under ``src/`` is spelled in full by its path below its top-level
    package, joined with ``_`` (``src/kiro_crew/eval/bench`` is ``eval_bench``), and
    in short by any shorter trailing part of that path (``bench``). A short spelling
    another package also has, such as ``backend``, names neither of them; a full
    spelling outranks another package's short one. ``full`` says which kind it is.
    """
    full = collections.defaultdict(set)
    short = collections.defaultdict(set)
    for package in packages:
        parts = package.split(GIT_SEP)
        # src/<top-level package>/...: the top-level package itself has no spelling.
        if parts[0] != "src" or len(parts) < 3:
            continue
        below = parts[2:]
        full["_".join(below)].add(package)
        for start in range(1, len(below)):
            short["_".join(below[start:])].add(package)
    names = {
        name: (next(iter(found)), False)
        for name, found in short.items()
        if len(found) == 1 and name not in full
    }
    names.update(
        {name: (next(iter(found)), True) for name, found in full.items() if len(found) == 1}
    )
    return names


def _stem_target(path, facts, packages, folders, read):
    """The changed package or folder a moved test's stem ties it to, else ``""``.

    A stem prefix that spells a changed package in full is the repository's own
    naming rule for its tests (``test/test_ledger_*.py`` covers
    ``src/kiro_crew/ledger/``), so it counts on its own. Anything else a prefix
    names, a package by a short spelling or a changed folder by its last name,
    counts only when the test names that folder (``_names_folder``): folder names
    repeat across trees (``ci`` is ``docs/ci/`` and ``scripts/ci/``), and short ones
    are often common words (``test_crew_*`` is about Kiro Crew's crews, not
    a folder named ``crew/`` inside some package).
    """
    text = None
    for prefix in test_stem_prefixes(path):
        package, full = facts.stem_names.get(prefix, ("", False))
        if full and package in packages:
            return package
        candidates = sorted(folders.get(prefix, ()))
        if package in packages and package not in candidates:
            candidates.insert(0, package)
        for folder in candidates:
            if text is None:
                text = _joined_path_parts(read(path))
            if _names_folder(text, folder, facts):
                return folder
    return ""


def _joined_path_parts(text):
    """``text`` with quoted path parts joined by ``/`` written as one path, so
    ``ROOT / "docker" / "seccomp"`` reads as ``"docker/seccomp"``.

    shortcut: parts passed as separate arguments (``os.path.join(root, "docker",
    "seccomp")``) stay apart, since a comma also separates list and dict items; join
    them when a test names its folder only that way.
    """
    return _SLASH_JOINED_PARTS.sub(GIT_SEP, text)


def _names_folder(text, folder, facts):
    """True when ``text`` names ``folder``: its path, or a trailing part of it that
    no other folder ends with, followed by ``/``; or its dotted name under ``src/``.
    A part that holds a ``/`` itself is a path already, so any character that
    cannot continue a name may end it (a quote, a space).

    A path counts only where it starts, so the ``ci/`` inside ``scripts/ci/`` does
    not name ``docs/ci/``; ``./`` and ``../`` may come before it.
    """
    parts = folder.split(GIT_SEP)
    for start in range(len(parts)):
        tail = GIT_SEP.join(parts[start:])
        if start and facts.unique_tails.get(tail) != folder:
            continue
        end = r"(?![\w.-])" if GIT_SEP in tail else re.escape(GIT_SEP)
        if re.search(r"(?<![\w.-])(?<![\w-]/)" + re.escape(tail) + end, text):
            return True
    if folder.startswith("src" + GIT_SEP):
        dotted = folder[len("src" + GIT_SEP) :].replace(GIT_SEP, ".")
        return bool(re.search(r"(?<![\w.])" + re.escape(dotted) + r"(?!\w)", text))
    return False


def _changed_folders(paths):
    """Each folder holding one of ``paths``, at any depth, keyed by its last name.

    A layout folder (``GENERIC_DIR_NAMES``) is left out: a test that names ``test/``
    or ``scripts/`` says nothing about which file in it the test reads.
    """
    found = collections.defaultdict(set)
    for path in paths:
        parent = _parent(path)
        while parent:
            name = parent.rsplit(GIT_SEP, 1)[-1]
            if name not in GENERIC_DIR_NAMES:
                found[name].add(parent)
            parent = _parent(parent)
    return found


def _is_prose_or_media(path):
    return path.lower().endswith(_PROSE_OR_MEDIA_SUFFIXES)


def _is_media(path):
    return path.lower().endswith(_MEDIA_SUFFIXES)


def changed_packages(paths, facts):
    """Every package in ``facts`` that holds one of ``paths``, at any depth."""
    found = set()
    for path in paths:
        parent = _parent(path)
        while parent:
            if parent in facts.packages:
                found.add(parent)
            parent = _parent(parent)
    return found


def _module_dir(path):
    """The parent directory of ``path`` when it is a module, else ``""``.

    A parent whose last component only describes layout (``test/``, ``scripts/``,
    ``.github/``) is not a module: those directories are flat and hold thousands of
    unrelated files, so two files sharing one says nothing about either. Neither is
    ``.github/workflows/`` (see ``_is_github_workflow``).
    """
    parent = _parent(path)
    if not parent or parent.rsplit(GIT_SEP, 1)[-1] in GENERIC_DIR_NAMES:
        return ""
    if _is_github_workflow(path):
        return ""
    return parent


def classify_overlap(moved, mine, read_moved, read_mine=None, facts=None, gone=frozenset()):
    """Classify every moved file that overlaps ``mine``.

    ``read_moved(path)`` returns a file's text on the base branch, and
    ``read_mine(path)`` its text at this PR's head; each returns ``""`` when the
    file cannot be read there (absent, or not text). A file is read only when a
    class needs its text. ``read_moved`` reads a moved ``.py`` file that reaches
    the ``import`` check and each package ``__init__.py`` that check follows; both
    files of a moved workflow and a workflow of this PR, or of a moved file of
    prose or media and one of this PR in its folder, when no code of this PR in a
    module pairs them; and a moved test whose stem names a changed folder other
    than by a package's full spelling. ``read_mine`` reads this PR's side of those
    workflows and prose. A media file is never read. Each reader is asked about
    each path at most once per run. Without ``read_mine``, a changed file is read
    only as the base has it.

    ``facts`` is ``tree_facts`` of the base tree plus both file lists; without it,
    of the two file lists alone. ``gone`` holds the files the side that changed them
    renamed or deleted: a moved file missing from the base tip, and a file of this
    PR missing from its head.

    Returns a list of ``{"moved", "mine", "class"}`` dicts, ordered by moved
    path so two runs on the same pair of commits print the same line.
    """
    if facts is None:
        facts = tree_facts([*moved, *mine])
    mine_set = set(mine)
    # A file of prose or media beside code in a module pairs with it, since code
    # reads it (a prompt, an image). Two of them pair only through a link the merge
    # can break, in any folder: a broken link fails a reader wherever it sits.
    mine_by_dir: dict[str, str] = {}
    code_by_dir: dict[str, str] = {}
    prose_by_folder: dict[str, list[str]] = {}
    for path in mine:
        if _is_prose_or_media(path):
            prose_by_folder.setdefault(_parent(path), []).append(path)
        module_dir = _module_dir(path)
        if not module_dir:
            continue
        mine_by_dir.setdefault(module_dir, path)
        if not _is_prose_or_media(path):
            code_by_dir.setdefault(module_dir, path)
    mine_workflows = [path for path in mine if _is_github_workflow(path)]
    changed_dotted = dotted_module_paths(mine)
    packages = changed_packages(mine, facts)
    folders = _changed_folders(mine)
    blobs: dict[str, str] = {}

    def read_once(path):
        if path not in blobs:
            blobs[path] = "" if _is_media(path) else read_moved(path)
        return blobs[path]

    head_blobs: dict[str, str] = {}

    def read_head_once(path):
        if read_mine is None:
            return ""
        if path not in head_blobs:
            head_blobs[path] = "" if _is_media(path) else read_mine(path)
        return head_blobs[path]

    overlaps = []
    for path in sorted(set(moved)):
        if path in mine_set:
            overlaps.append({"moved": path, "mine": path, "class": "same-file"})
            continue
        module_dir = _module_dir(path)
        if not _is_prose_or_media(path):
            sibling = mine_by_dir.get(module_dir, "") if module_dir else ""
        elif module_dir in code_by_dir:
            sibling = code_by_dir[module_dir]
        else:
            sibling = _partner_by_reference(
                path,
                prose_by_folder.get(_parent(path), []),
                read_once,
                read_head_once,
                functools.partial(_link_can_break, gone=gone),
            )
        if not sibling and mine_workflows and _is_github_workflow(path):
            sibling = _partner_by_reference(
                path, mine_workflows, read_once, read_head_once, _names_path
            )
        if sibling:
            overlaps.append({"moved": path, "mine": sibling, "class": "same-dir"})
            continue
        if path.endswith(".py") and changed_dotted:
            imported = imported_modules(read_once(path), path)
            hit = _imports_touch(imported, changed_dotted, read_once)
            if hit:
                overlaps.append({"moved": path, "mine": hit, "class": "import"})
                continue
        stem_hit = _stem_target(path, facts, packages, folders, read_once)
        if stem_hit:
            overlaps.append({"moved": path, "mine": stem_hit, "class": "test-stem"})
    return overlaps


def _rev_parse(ref, runner=None):
    rc, out, _ = (runner or run)(["git", "rev-parse", "--verify", "--quiet", ref])
    if rc != 0 or not out:
        raise EnvError("cannot resolve {} in this checkout".format(ref))
    return out.split()[0]


def _fetch_base(base, runner=None):
    """Fetch ``origin/<base>``; a failure is an environment error, never fresh.

    The explicit refspec updates the remote-tracking ref whatever the clone's
    configured ``remote.origin.fetch`` is, and the leading ``+`` accepts a
    non-fast-forward update after an upstream force-push.

    git's stderr is deliberately NOT surfaced. It is free text that can carry a
    bare credential from a remote helper or a credential helper's error message,
    and push_guard.py's own history shows that shape enumeration does not close
    that class. The operator's own terminal is where the full error belongs.
    """
    refspec = "+refs/heads/{}:refs/remotes/origin/{}".format(base, base)
    rc, _, _ = (runner or run)(["git", "fetch", "--quiet", "origin", refspec])
    if rc != 0:
        raise EnvError(
            "git fetch origin {} failed, so origin/{} may be stale and freshness "
            "cannot be determined (run git fetch yourself to see the error)".format(base, base)
        )


def _pr_endpoint(pr):
    # The number also names a git ref (`refs/pull/<N>/head`), so nothing else may pass.
    if not re.fullmatch(r"[0-9]+", str(pr)):
        raise EnvError("--pr takes a PR number, got: {!r}".format(pr))
    return "repos/{owner}/{repo}/pulls/" + str(pr)


def _pr_files(pr, runner=None):
    endpoint = _pr_endpoint(pr) + "/files"
    # The jq holds no cmd.exe metacharacter (no `|`), so a gh.cmd launcher runs it.
    jq = ".[].filename, .[].previous_filename // empty"
    rc, out, _ = (runner or run)(["gh", "api", "--paginate", endpoint, "--jq", jq])
    if rc != 0:
        raise EnvError("gh api {} failed (is gh authenticated?)".format(endpoint))
    return list(dict.fromkeys(_lines(out)))


def _pr_head(pr, runner):
    """PR ``pr``'s head commit as GitHub reports it at this moment."""
    endpoint = _pr_endpoint(pr)
    rc, out, _ = runner(["gh", "api", endpoint, "--jq", ".head.sha"])
    if rc != 0:
        raise EnvError("gh api {} failed (is gh authenticated?)".format(endpoint))
    sha = (out or "").strip()
    # Only an object id reaches git: a name would resolve to a ref of this clone.
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        raise EnvError("gh api {} named no head commit".format(endpoint))
    return sha


def _require_unmoved(pr, pr_head, runner):
    """Raise unless PR ``pr`` is still at ``pr_head``, read after its file list.

    The head and the file list are two reads of a PR that a push can move between
    them, and a head measured against another head's files can read FRESH for a
    stale PR. Reading the head again after the list pairs a measured head only with
    a list read while ``pr_head`` was the PR's head.

    shortcut: a push and a push back between the two reads go unseen; read the list
    at a pinned head if that ever matters (GitHub's compare API caps it at 300 files).
    """
    now = _pr_head(pr, runner)
    if now != pr_head:
        raise EnvError(
            "PR #{} is at {} now, not at the measured {}, so its file list may belong "
            "to the newer head (run again)".format(pr, now[:12], pr_head[:12])
        )


def _published_head(pr, runner=None):
    """PR ``pr``'s published head commit, fetched from ``refs/pull/<N>/head`` when this
    clone does not hold it.

    A head that still does not resolve (``origin`` is not the PR's repository, or the
    PR moved after the read) is an environment error, never a reason to measure
    another commit.
    """
    _run = runner or run
    sha = _pr_head(pr, _run)
    if not _is_commit(sha, _run):
        _run(["git", "fetch", "--quiet", "origin", "refs/pull/{}/head".format(pr)])
        if not _is_commit(sha, _run):
            raise EnvError(
                "PR #{} head {} is not in this checkout, and fetching refs/pull/{}/head "
                "from origin did not bring it".format(pr, sha[:12], pr)
            )
    return sha


def _is_commit(sha, runner):
    rc, kind, _ = runner(["git", "cat-file", "-t", sha])
    return rc == 0 and kind == "commit"


def _is_clean_rebase_of(local, published, base_ref, runner):
    """True when ``local`` holds ``published``'s change and nothing else, on a base no
    older than ``published``'s: the loop's clean re-check of the PR, kept local
    (``docs/request-for-change/rfc-green-age-local-recheck.md`` section 5).

    ``local``'s base must contain ``published``'s, and ``local``'s tree must equal
    ``published`` merged into ``local``'s base. Once the base check holds,
    ``published``'s base is a merge base of those two, so the merge replays the PR's
    change onto ``local``'s base. The base check also turns away a copy of the PR from
    before its author rebased it, whose tree equals that merge when the copy already
    held the change main gained.

    ``git merge-tree --write-tree`` merges without a worktree, leaving the merged
    tree's objects in the clone for ``git gc``. It needs git 2.38: an older git, a
    conflict or any other failure answers False, so the published head is measured
    and a clean re-check repeats on every cycle there.

    shortcut: the merge replays the PR's whole change at once, so a re-check whose
    commit-by-commit rebase built another tree is not recognised and repeats; record
    the re-checked head if that repeat ever costs more than it saves.
    """
    bases = []
    for commit in (published, local):
        rc, out, _ = runner(["git", "merge-base", commit, base_ref])
        if rc != 0 or not out:
            return False
        bases.append(out.split()[0])
    published_base, local_base = bases
    if runner(["git", "merge-base", "--is-ancestor", published_base, local_base])[0] != 0:
        return False
    rc, out, _ = runner(["git", "merge-tree", "--write-tree", local_base, published])
    if rc != 0 or not out:
        return False
    rc, tree, _ = runner(["git", "rev-parse", "--verify", "--quiet", local + ":"])
    return rc == 0 and out.split()[0] == tree


def _measured_head(head, pr, base_ref, runner):
    """The commit ``summarize`` measures, and the PR head it stands for ("" without
    ``pr``).

    With ``pr`` and the CLI's ``HEAD``, this checkout stands for the PR only while its
    HEAD is the PR's published head or a clean rebase of it (``_is_clean_rebase_of``).
    Any other checkout (main's tip, another branch, a stale copy of the PR) is
    measured at the PR's published head. A head the caller names stands for itself:
    ``pr_status.py`` names the published head it read.
    """
    local = _rev_parse(head, runner)
    if not pr:
        return local, ""
    if head != "HEAD":
        return local, local
    published = _published_head(pr, runner)
    if local == published or _is_clean_rebase_of(local, published, base_ref, runner):
        return local, published
    return published, published


def summarize(base="main", pr="", head="HEAD", runner=None):
    """Measure this head's green against today's ``origin/<base>``.

    With ``pr``, the head measured is the PR's (see ``_measured_head``), and the PR's
    file list is used only when the PR still has that head after the list is read
    (``_require_unmoved``).

    Returns a dict that is always safe to read: ``ok`` False with a ``reason``
    when freshness could not be determined, never a bare "fresh".
    """
    _run = runner or run
    result = {
        "ok": False,
        "base": base,
        "ci_base": "",
        "base_head": "",
        "commits": 0,
        "moved_files": 0,
        "pr_files": 0,
        "overlap": [],
        "stale": False,
        "reason": "",
    }
    try:
        if _run(["git", "rev-parse", "--is-inside-work-tree"])[0] != 0:
            raise EnvError("not inside a git repository")
        _fetch_base(base, _run)
        # The ref the fetch wrote, in full: the short ``origin/<base>`` resolves a
        # local branch, tag or other ref of that name first.
        base_ref = "refs/remotes/origin/{}".format(base)
        base_head = _rev_parse(base_ref, _run)
        head_sha, pr_head = _measured_head(head, pr, base_ref, _run)
        # The base this head was tested on top of. kirocrew-prepare-pr rebases before
        # every push and keeps a clean re-check local, so the merge base IS the base
        # tip the latest green was measured on.
        rc, out, _ = _run(["git", "merge-base", head_sha, base_ref])
        if rc != 0 or not out:
            raise EnvError(
                "cannot compute the merge base of {} and {}".format(head_sha[:12], base_ref)
            )
        tested_base = out.split()[0]

        rc, out, _ = _run(["git", "rev-list", "--count", "{}..{}".format(tested_base, base_head)])
        if rc != 0:
            raise EnvError("cannot count commits between the tested base and " + base_ref)
        commits = int(out or "0")

        # Every listing covers the whole tree with root-relative names, wherever the
        # caller stands: from a subdirectory, a ``diff.relative=true`` config cuts a
        # diff down to that directory, and ``ls-tree`` without ``--full-tree`` lists
        # only that directory.
        rc, out, _ = _run(
            ["git", "diff", "--name-only", "--no-relative", "--no-renames", "-z"]
            + [tested_base, base_head]
        )
        if rc != 0:
            raise EnvError("cannot list the files {} gained since the tested base".format(base_ref))
        moved = _nul_paths(out)

        if pr:
            mine = _pr_files(pr, _run)
            _require_unmoved(pr, pr_head, _run)
        else:
            rc, out, _ = _run(
                [
                    "git",
                    "diff",
                    "--name-only",
                    "--no-relative",
                    "--no-renames",
                    "-z",
                    "{}...{}".format(base_ref, head_sha),
                ]
            )
            if rc != 0:
                raise EnvError("cannot list this branch's own changed files")
            mine = _nul_paths(out)

        rc, out, _ = _run(["git", "ls-tree", "--full-tree", "-r", "-z", "--name-only", base_head])
        if rc != 0:
            raise EnvError("cannot list the files of " + base_ref)
        base_files = _nul_paths(out)
        facts = tree_facts([*base_files, *moved, *mine])
        rc, out, _ = _run(["git", "ls-tree", "--full-tree", "-r", "-z", "--name-only", head_sha])
        if rc != 0:
            raise EnvError("cannot list the files of " + head_sha[:12])
        on_base, on_head = set(base_files), set(_nul_paths(out))
        gone = {p for p in moved if p not in on_base} | {p for p in mine if p not in on_head}

        def read_moved(path):
            rc, text, _ = _run(["git", "show", "{}:{}".format(base_head, path)])
            return text if rc == 0 else ""

        def read_mine(path):
            rc, text, _ = _run(["git", "show", "{}:{}".format(head_sha, path)])
            return text if rc == 0 else ""

        overlap = classify_overlap(moved, mine, read_moved, read_mine, facts, gone)
        result.update(
            {
                "ok": True,
                "ci_base": tested_base,
                "base_head": base_head,
                "commits": commits,
                "moved_files": len(moved),
                "pr_files": len(mine),
                "overlap": overlap,
                "stale": bool(overlap),
            }
        )
    except EnvError as exc:
        result["reason"] = str(exc)
    except ValueError as exc:
        result["reason"] = "unexpected git output: {}".format(exc)
    return result


def format_line(summary):
    """The one human line, also the line pr_status.py prints.

    Shaped so a poll cycle's reader sees the verdict, the distance and the
    colliding files without reading anything else.
    """
    if not summary.get("ok"):
        return "green age: unavailable ({})".format(summary.get("reason") or "unknown")
    overlap = summary.get("overlap") or []
    if overlap:
        shown = ["{} ({})".format(o["moved"], o["class"]) for o in overlap[:_OVERLAP_PRINT_CAP]]
        rest = len(overlap) - len(shown)
        if rest > 0:
            shown.append("+{} more".format(rest))
        what = ", ".join(shown)
    else:
        what = "none"
    line = "green age: base +{} commits ({} -> {}), overlap: {}".format(
        summary.get("commits", 0),
        (summary.get("ci_base") or "")[:8],
        (summary.get("base_head") or "")[:8],
        what,
    )
    return line


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Report whether the base moved in files this PR also touches."
    )
    parser.add_argument(
        "--base",
        default="main",
        help="Base branch name; a leading origin/ or refs/remotes/origin/ is dropped.",
    )
    parser.add_argument(
        "--pr",
        default="",
        help=(
            "Measure this PR: its changed files from GitHub, and its published head "
            "unless HEAD is that head or a clean rebase of it."
        ),
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    # Loaded here, not at import: the readiness sweep imports this module through
    # pr_status.py from a checkout of only the files that import needs.
    base_ref = _sibling("_base_ref.py", "_prepare_pr_green_age_base_ref")
    args.base = base_ref.base_branch(args.base)

    summary = summarize(base=args.base, pr=args.pr)
    line = format_line(summary)
    if not summary["ok"]:
        err("ERROR: " + line)
        code = EXIT_ENV
    else:
        print(line)
        code = EXIT_STALE if summary["stale"] else EXIT_FRESH
        if summary["stale"]:
            err(
                "STALE: origin/{} gained {} commit(s) touching {} file(s) this PR also "
                "touches, so this head's green was not measured against them. Rebase "
                "onto origin/{} locally and run the gates (related tests included). "
                "Push only on a conflict or a red this PR causes; a clean re-check "
                "stays local.".format(
                    args.base, summary["commits"], len(summary["overlap"]), args.base
                )
            )
        else:
            print("STATUS: FRESH (the base moved in nothing this PR touches)")
    return code


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
