"""One streamed read of the ``kiro_crew`` source tree, shared by every AST ratchet.

Several gates in this suite pin a structural property of the whole package by
walking ``src/kiro_crew/**/*.py`` and ``ast.parse``-ing each file. Independently
they each paid the same costs, and the suite paid them once per gate:

* the ``rglob`` walk and the read of ~62 MB of source (0.2 s), and
* a full ``ast.parse`` of all ~1700 modules (~6 s), even though a violation of
  any one gate can only exist in a file whose TEXT already contains the token
  that gate matches on.

So each gate declares the literals its pattern requires, and
:func:`parsed_candidates` parses only the files that can possibly match, which
is 10-22 files for the narrow gates and about a third of the tree for the broad
ones. The tree is STREAMED: one file's text is resident at a time, matched,
handed to the caller and dropped before the next is read.

Three things this module deliberately does NOT do.

It does not cache parsed trees. Retaining all modules' ASTs measures at ~900 MB
RSS and 3.2 M live nodes, which is per xdist worker, and it makes the parse
itself 4x slower (11.1 s vs 2.3 s) because every later generational collection
then traverses that live set -- a tax the whole rest of the session pays. Trees
are therefore yielded and dropped.

It does not cache the TEXT either. An earlier revision memoised every file's
``str`` plus an NFKC-normalised copy for the calling module's lifetime, on the
arithmetic that 41 MB of source is 41 MB of ``str``. It is not: 1,262 of the
files hold at least one non-BMP character (an emoji in a docstring), CPython
stores such a ``str`` at four bytes per code point, and the two copies measured
at +212 MiB of resident memory before a single file was parsed. Every ratchet
that touched the corpus -- including ones that parse a dozen files in a second
-- therefore carried a +200 MiB high-water mark that was the cache, not the
gate. So the read is repeated per call. What is memoised is small: the sorted
file list (a megabyte), dropped by :func:`_clear_caches` at module teardown, and
the few lines NFKC changes (half a megabyte, `changed_by_nfkc` in `scripts/ci_test_deps_words.py`).

And it never narrows a gate. A literal is only accepted as a filter when the
gate's AST pattern cannot match without that literal appearing in the source
text, so filtering removes files that were always going to be non-matches.
Exclusions (``_vendor``, ``testing/``) stay in the calling gate, because which
files a gate polices is that gate's contract, not this module's.

The second half of the module answers the wider question -- *what files does the
CHECKOUT hold* -- for the gates that police more than the package (shell
scripts, ``SKILL.md``, the coverage omit list). :func:`repo_files` is the one
answer, because the obvious one is wrong in a way that stays green: see its
docstring.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import os
import re
import subprocess
import sys
import tempfile
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import TypeVar

if (_checkout := str(Path(__file__).resolve().parent.parent)) not in sys.path:
    sys.path.append(_checkout)  # a gate run as a script starts with its own folder alone

from scripts.ci_test_deps_words import Question, Word, question  # noqa: E402


def src_root() -> Path:
    """Locate the ``kiro_crew`` package.

    Prefer the importable package (correct regardless of CWD / install layout);
    fall back to the in-repo path so a gate also runs standalone under a bare
    ``python3`` with no deps installed.
    """
    try:
        import kiro_crew  # noqa: PLC0415

        return Path(kiro_crew.__file__).resolve().parent
    except Exception:
        return Path(__file__).resolve().parent.parent / "src" / "kiro_crew"


@functools.lru_cache(maxsize=1)
def _paths() -> tuple[Path, ...]:
    """Every ``*.py`` under the package, sorted -- the one walk worth keeping.

    ~1,700 ``Path`` objects, about a megabyte; the TEXT behind them is read per
    call by :func:`iter_source_texts`, never memoised (see the module docstring).
    """
    return tuple(sorted(src_root().rglob("*.py")))


@functools.lru_cache(maxsize=1)
def _paths_unseen() -> tuple[Path, ...]:
    """:func:`_paths` for a question. Kept apart, or the walk of a question would hide from
    the recorder that a later caller asks for the whole list."""
    return tuple(sorted(src_root().rglob("*.py")))


def _read(path: Path) -> str | None:
    """*path*'s text, or ``None`` for a file no gate can read.

    Recorded rather than swallowed: a file no gate can read is a file no gate can
    see, and ``test_source_corpus.py`` fails on a non-empty :func:`unreadable_files`
    so going blind cannot look like a green run.
    """
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def iter_source_texts() -> Iterator[tuple[Path, str]]:
    """Stream every readable ``*.py`` under the package as ``(path, text)``.

    One file's text is live at a time. This is the form every whole-tree
    consumer should iterate; :func:`source_texts` materialises the same
    sequence and costs ~130 MB of ``str`` while the tuple is alive.
    """
    for path in _paths():
        text = _read(path)
        if text is not None:
            yield path, text


def source_texts() -> tuple[tuple[Path, str], ...]:
    """Every readable ``*.py`` under the package, as ``(path, text)`` pairs, at once."""
    return tuple(iter_source_texts())


def unreadable_files() -> tuple[Path, ...]:
    """Files the corpus could not decode. Expected empty; pinned by a test."""
    return tuple(path for path in _paths() if _read(path) is None)


#: Where pytest collects tests and fixtures from, for ``texts_with(..., under=TEST_TREES)``:
#: the root conftest, ``test/`` and the folders of tests beside the code they test.
TEST_TREES = ("conftest.py", "test", "**/tests", "**/container_tests")

#: The recorder's events (``scripts/ci_test_deps_trace.py``); without one they cost nothing.
_ASKED = "kirocrew.asked"
_UNSEEN = "kirocrew.unseen"

_Result = TypeVar("_Result")


def _unseen(look: Callable[..., _Result], *args: object) -> _Result:
    """Call *look* without the recorder noting what it opens: the question stands for it."""
    sys.audit(_UNSEEN, True)
    try:
        return look(*args)
    finally:
        sys.audit(_UNSEEN, False)


def _answers(
    asked: Question,
    root: Path,
    files: Callable[[], Iterable[Path]],
    read: Callable[[Path], str | None],
) -> Iterator[tuple[Path, str]]:
    sys.audit(_ASKED, str(root), asked.written())
    for path in _unseen(files):
        text = _unseen(read, path)
        if text is not None and asked.holds(text):
            yield path, text


def texts_with(
    *words: Word | Iterable[Word],
    under: str | Path | Iterable[str] = "src/kiro_crew",
    suffix: str | Iterable[str] = ".py",
) -> Iterator[tuple[Path, str]]:
    """Stream the checkout's files below *under* that hold every one of *words*.

    A list among *words* stands for any one of its members, and a compiled pattern for a
    match: ``texts_with("create=True", ["setattr(", "patch("], under="test")``.

    This is how a guard reads a tree. Name the words without which a file cannot interest
    the guard. It then never sees a file without them, so a pull request that changes only
    such files does not run it (``scripts/ci_test_deps_words.py``); a guard that reads every
    file runs for nearly all of them. So the guard must not ask anything else about the
    files left out, such as how many there are: what it learns with :func:`repo_files` or a
    walk of its own ties it to every file again.

    *under* is one or several folders and files (``"."`` is the checkout, ``"**/tests"`` every
    folder of that name, :data:`TEST_TREES` all tests), and *suffix* what their paths end
    with. A byte that is not UTF-8 arrives as a surrogate.

    A guard that takes its tree as an argument passes that :class:`Path`. A folder outside the
    checkout, which a test planted, is walked instead of asked about.
    """
    root = repo_root()
    planted = None
    if isinstance(under, Path):
        folder = under.resolve()
        if folder.is_relative_to(root):
            under = folder.relative_to(root).as_posix()
        else:
            planted, under = under, "."
    places = (under,) if isinstance(under, str) else tuple(under)
    endings = (suffix,) if isinstance(suffix, str) else tuple(suffix)
    asked = question(
        places, endings, [(w,) if isinstance(w, (str, re.Pattern)) else tuple(w) for w in words]
    )
    if planted:
        found = (
            p for p in sorted(planted.rglob("*")) if p.as_posix().endswith(endings) and p.is_file()
        )
        return ((p, text) for p in found if asked.holds(text := p.read_text(encoding="utf-8")))
    return _answers(asked, root, lambda: _files_for(root, asked), _read_any)


def _files_for(root: Path, asked: Question) -> list[Path]:
    return [root / name for name in _repo_names_unseen(root) if asked.about(name)]


#: What may stand between two tokens of one expression: blanks, a line continuation and,
#: inside brackets, line breaks and comments.
TOKEN_GAP = r"(?:[\s\\]|#.*\n)*"


def whole(*names: str) -> re.Pattern[str]:
    """One of *names*, not as a part of a longer one (:func:`texts_with`): for a guard that
    looks for a name many longer words hold, such as ``open``."""
    return re.compile("|".join(rf"{name}(?<!\w{name})\b" for name in sorted(names)))


def attribute(*names: str) -> re.Pattern[str]:
    """One of *names* taken off something, however the dot is spaced (:func:`texts_with`):
    for a guard that reads an attribute whose name is a common word, such as ``.home``."""
    return re.compile(rf"\.{TOKEN_GAP}(?:{'|'.join(sorted(names))})\b")


def called(*names: str) -> re.Pattern[str]:
    """A call of one of *names* (:func:`texts_with`): ``open(p)``, ``io.open(p)``,
    ``(io.open)(p)``. For a guard that reads the calls of a name common elsewhere; one that
    follows a name through an alias or an argument asks for the name alone."""
    after = r"(?:[\s\\)]|#.*\n)*\("
    return re.compile("|".join(rf"{name}(?<!\w{name}){after}" for name in sorted(names)))


def _read_any(path: Path) -> str | None:
    """The text of *path*, or ``None`` for a file deleted since it was listed.

    Any other failure is raised: a guard that is not shown a file it asked about would
    pass without having read it.
    """
    try:
        return path.read_text(encoding="utf-8", errors="surrogateescape")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as why:
        raise OSError(why.errno, f"{why.strerror}, so no guard can judge it", str(path)) from why


def iter_candidate_sources(
    require_all: Sequence[Word] = (),
    require_any: Sequence[Word] = (),
) -> Iterator[tuple[Path, str]]:
    """Stream the files whose text holds every ``require_all`` and one of ``require_any``.

    An empty ``require_any`` imposes no alternation, so passing neither argument
    streams the whole corpus. One file is resident at a time; a gate over the
    whole tree therefore costs one read and no lasting heap. Like :func:`texts_with`
    for the package, and the same holds for it.
    """
    # Match on the NFKC-normalised text too, with NFKC-normalised needles, so a call
    # whose identifier is a Unicode compatibility homoglyph of a literal (which
    # CPython folds to that literal at parse time, making it a real AST match) is
    # not skipped by a raw-byte pre-filter. The yielded ``text`` stays RAW, which
    # gates that scan comments or string literals (a ``# render-ok`` marker, an
    # import alias) depend on.
    words = [(word,) for word in require_all] + ([tuple(require_any)] if require_any else [])
    if not words:
        return iter_source_texts()
    package, root = src_root(), repo_root()
    inside = package.is_relative_to(root)
    folder = package.relative_to(root).as_posix() if inside else "."
    asked = question((folder,), (".py",), words)
    return _answers(asked, root if inside else package, _paths_unseen, _read)


def candidate_sources(
    require_all: Sequence[Word] = (),
    require_any: Sequence[Word] = (),
) -> tuple[tuple[Path, str], ...]:
    """:func:`iter_candidate_sources`, materialised.

    Every candidate's text is alive at once for as long as the caller holds the
    tuple, so this is for the NARROW gates (a few dozen files) and for callers
    that need a sequence; a gate over a third of the tree or more should iterate
    :func:`iter_candidate_sources` or :func:`parsed_candidates` instead.
    """
    return tuple(iter_candidate_sources(require_all, require_any))


#: The fields that hold a list of statements, or the handlers and cases whose bodies do.
_STATEMENT_BLOCKS = frozenset({"body", "orelse", "finalbody", "handlers", "cases"})


def iter_statements(tree: ast.AST) -> Iterator[ast.stmt]:
    """Every statement in *tree*, at any depth, without entering an expression.

    A gate that reads imports, definitions or assignments is reading statements,
    and no expression holds a statement (a lambda's body is an expression), so a
    walk that descends only through statement blocks reaches every one of them
    while visiting about a sixth of the nodes ``ast.walk`` does: the names,
    constants, calls and operators that make up the rest of a module. The order
    is ``ast.walk``'s own -- breadth first, children in field order -- so a gate
    that lets a later binding of a name replace an earlier one keeps the same
    winner it had under the full walk.

    An ``ExceptHandler`` and a ``match_case`` are not statements but hold a block
    of them, so the walk passes through both without yielding them.
    """
    pending: deque[ast.AST] = deque([tree])
    while pending:
        node = pending.popleft()
        if isinstance(node, ast.stmt):
            yield node
        for field in node._fields:
            if field in _STATEMENT_BLOCKS:
                block = getattr(node, field)
                if isinstance(block, list):
                    pending.extend(block)


def parsed_candidates(
    require_all: Sequence[Word] = (),
    require_any: Sequence[Word] = (),
    *,
    skip_syntax_errors: bool = True,
) -> Iterator[tuple[Path, str, ast.Module]]:
    """Yield ``(path, text, tree)`` for each candidate file, one tree at a time.

    Neither trees nor texts are retained between iterations, so a gate over a
    third of the tree costs one parse and no lasting heap. With
    ``skip_syntax_errors`` false the ``SyntaxError`` propagates, for a gate that
    treats an unparseable module as a hole in its own coverage rather than as
    the compiler's problem.
    """
    for path, text in iter_candidate_sources(require_all, require_any):
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError:
            if skip_syntax_errors:
                continue
            raise
        yield path, text, tree


@contextlib.contextmanager
def untraced() -> Iterator[None]:
    """Run the block with this thread's trace function removed, then put it back.

    The full-suite Linux shards run under coverage, and its tracer runs on every
    Python call a tree scan makes, gate code included, though only the package is
    measured. A scan of the whole test or source tree then costs far more CPU
    there than untraced. A gate wraps only its corpus read in this: the read is
    test-side code that coverage does not report, so nothing it measures is lost.
    """
    tracer = sys.gettrace()
    sys.settrace(None)
    try:
        yield
    finally:
        sys.settrace(tracer)


def repo_root() -> Path:
    """The checkout root -- the directory holding ``src/``, ``test/`` and ``.git``."""
    return Path(__file__).resolve().parent.parent


#: Directory names the no-git fallback below never descends. Each is a tree the
#: repo never commits (``.git`` itself, dependency and virtualenv trees, byte
#: caches), so pruning them only makes that walk cheaper -- it cannot make it
#: narrower than the answer git gives.
_UNTRACKABLE_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__"})


def _fallback_walk() -> list[Path]:
    """Approximate :func:`repo_files` by walking, for a checkout with no git.

    Prunes any directory that holds a ``.git`` entry of its own -- a nested
    checkout or worktree is a DIFFERENT repository, and its copy of every shipped
    file is not ours. That is the general rule, not a skip of one path: git draws
    the same line by refusing to descend into a nested repository, so this branch
    and the git branch agree on it. ``.git`` is a FILE in a worktree and a
    directory in a clone, hence ``exists()``.

    Honest about the rest: with no git there is no way to read the ignore rules,
    so a gitignored file that survives the prune above is in scope here and would
    not be under git. Which is why :func:`repo_files` reaches this branch ONLY with
    no ``.git`` at all (an sdist, where nothing generated those trees to begin
    with) or no git binary to ask -- never for a checkout whose git call merely
    failed.
    """
    root = repo_root()
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = [
            d for d in dirnames if d not in _UNTRACKABLE_DIRS and not (here / d / ".git").exists()
        ]
        found += [here / name for name in filenames]
    return found


def repo_files() -> tuple[Path, ...]:
    """Every file the checkout CONTAINS, enumerated the way git sees it.

    Not ``rglob``/``os.walk``, which is the answer a repo-wide gate reaches for
    and the one that fails while staying green. Both descend gitignored trees and
    nested checkouts, so a worktree under ``.claude/worktrees/`` (the Claude Code
    harness creates them there), a local ``.kirocrew-dev/`` data home or any
    scratch clone puts a SECOND copy of every shipped file in front of the gate.
    Where the gate reports offenders that is a false positive naming a path the
    author cannot edit; where it asserts ``any(...)`` over the matches it is
    worse -- a stale copy keeps satisfying the assertion after the real file lost
    the property. Git excludes both kinds: an ignored path by its ignore rules, a
    nested repository by not descending into one at all.

    ``--others --exclude-standard`` keeps a file that is not yet ``git add``ed in
    scope, so a newly written file is policed on the machine that wrote it and
    not only in CI, where the checkout is fully tracked.

    Scope exclusions (``_vendor``, ``test/``, generated trees) stay in the
    CALLING gate: this says what the checkout holds, never what a gate polices.
    """
    return _repo_files_under(repo_root())


@functools.lru_cache(maxsize=1)
@untraced()
def _repo_files_under(root: Path) -> tuple[Path, ...]:
    """:func:`repo_files` for *root*, memoised on it.

    Keyed on the root, so a test that points :func:`repo_root` at a temporary
    checkout is answered for that checkout, never from the memo of the real one.
    """
    return tuple(root / name for name in _repo_names(root))


@functools.lru_cache(maxsize=1)
@untraced()
def _repo_names_unseen(root: Path) -> tuple[str, ...]:
    """The names of :func:`repo_files` for a question, kept apart as :func:`_paths_unseen` is."""
    return tuple(_repo_names(root))


def _repo_names(root: Path) -> list[str]:
    """The names of :func:`repo_files` relative to *root*, in the order of their paths."""
    scratch = [candidate.relative_to(root) for candidate in _run_scratch_roots(root)]
    # What ``_is_run_scratch`` drops below is also handed to git as exclusions, so
    # ``--others`` does not WALK it first: a sweep's ``TMPDIR`` under the checkout
    # held ~126k files under pytest's ``pytest-of-<user>`` marker -- 20 s of git
    # per worker (plus 138k ``Path`` objects built to be dropped), paid by every
    # gate that first asked on that worker and again by every test that cleared the
    # cache. Excluded, the same enumeration is under a second. The Python filter
    # stays: it is the contract (``test_the_runs_own_temp_files_are_not_the_checkout``
    # pins it with real git), and the two must agree, so both read the same roots
    # and the same marker.
    argv = [
        "git",
        "-C",
        str(root),
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
        f"--exclude={_PYTEST_TEMP_ROOT_PREFIX}*/",
        *(f"--exclude={_gitignore_literal(folder)}" for folder in scratch),
    ]
    try:
        out = subprocess.run(argv, capture_output=True, check=True, timeout=60, cwd=str(root))
    except OSError:
        # No git binary to ask. The walk is the only enumeration left.
        names = _names_walked(root)
    except subprocess.SubprocessError as exc:
        # git ran and refused. With no ``.git`` that is an sdist and the walk is
        # right; WITH one it is an anomaly -- a leaked ``GIT_DIR``, an unreadable
        # index, ``safe.directory`` -- and falling back would answer WIDER than git
        # does, because the walk cannot read the ignore rules. Wider is the failure
        # this module exists to stop, and no floor can catch it: a second copy of
        # every shipped file is a surplus, not a shortage. So fail loudly instead.
        if (root / ".git").exists():
            stderr = getattr(exc, "stderr", b"") or b""
            raise RuntimeError(
                f"git could not enumerate {root}, which has a .git: "
                f"{stderr.decode('utf-8', 'replace').strip() or exc}. Every repo-wide "
                "gate reads this; walking instead would silently hand them the "
                "gitignored trees git excludes."
            ) from exc
        names = _names_walked(root)
    else:
        # Bytes and an explicit decode rather than ``text=True``: a filename that
        # is not valid UTF-8 must not take every gate down with it. ``-z``
        # because git otherwise QUOTES such a path instead of emitting it.
        names = out.stdout.decode("utf-8", "surrogateescape").split("\0")
    # ``--cached`` also lists what cannot be read -- a file deleted in the working
    # tree but not yet staged (the index entry survives, so git still names it),
    # and a submodule gitlink, which arrives as a DIRECTORY path -- and ``--others``
    # lists a nested repository as its bare directory. ``isfile`` drops all three.
    # Judged and sorted as strings: the same done on 37,000 ``Path``s took 2 s. The key
    # is the one ``Path`` compares by.
    own = tuple(f"{folder.as_posix()}/" for folder in scratch)
    kept = [n for n in names if n and not _is_run_scratch(n, own) and os.path.isfile(root / n)]
    kept.sort(key=lambda name: os.path.normcase(name).split(os.sep))
    return kept


def _names_walked(root: Path) -> list[str]:
    """:func:`_fallback_walk`, as names under *root* spelled the way git spells them."""
    return [path.relative_to(root).as_posix() for path in _fallback_walk()]


def _gitignore_literal(rel: Path) -> str:
    """*rel* as a ``--exclude`` pattern matching exactly that directory under the root.

    gitignore syntax: a leading ``/`` anchors the pattern at the top level and a
    trailing ``/`` matches only a directory, so ``/hygiene/tmp/`` is that tree and
    nothing that merely shares its name. The wildcard characters and the escape
    itself are escaped so a temp root spelled with one is still a literal.
    """
    text = rel.as_posix()
    for char in ("\\", "*", "?", "[", "]"):
        text = text.replace(char, "\\" + char)
    return f"/{text}/"


#: pytest's per-user temp root. ``_pytest/tmpdir.py`` creates every ``tmp_path``
#: under ``<platform temp dir>/pytest-of-<user>/pytest-<n>/``; the name is pytest's
#: own marker, the same one the root conftest recognises in its residue scan.
_PYTEST_TEMP_ROOT_PREFIX = "pytest-of-"

#: The temp dir as this process FIRST saw it: the platform root every temp tree on
#: the host descends from. Read at import because nothing can recover it later --
#: the root conftest redirects ``tempfile`` to a per-run root UNDER it before the
#: first test runs, and a module is imported at collection, before that fixture.
#: Never resolved at import: that would ``stat`` on every import of a gate helper.
_TEMP_ROOT_AT_IMPORT = tempfile.gettempdir()


def _run_scratch_roots(root: Path) -> tuple[Path, ...]:
    """The temporary-file roots this process knows of that lie inside the checkout.

    Where the platform keeps temporary files is a property of the host, not of the
    checkout. A harness that pins ``TMPDIR`` under the repository (so a ``/tmp``
    reaper cannot delete a run's scratch mid-flight) puts every fixture the suite
    writes in front of ``git ls-files --others``: copies of shipped scripts under
    fake homes, nested repositories, and files another worker deletes between the
    enumeration and a gate's ``read_text``. None of that is what the checkout
    holds, and on a host whose temp dir is outside the checkout none of it is ever
    listed -- so a gate that reads it asserts the host's temp layout, not the tree.

    Two roots are named: the platform temp dir as it was at import
    (:data:`_TEMP_ROOT_AT_IMPORT`, the ancestor of every run's scratch on the host,
    including a concurrent run's ``--basetemp``) and the process's CURRENT
    ``tempfile`` dir, which the root conftest has redirected by the time a gate
    runs. pytest's ``basetemp`` is a child of the first; when a lazy import misses
    that, :func:`_is_run_scratch` still recognises it by pytest's own marker.
    Empty when the temp dir is not inside the checkout, which is every CI runner.
    """
    roots: list[Path] = []
    for candidate in (_TEMP_ROOT_AT_IMPORT, tempfile.gettempdir()):
        try:
            resolved = Path(candidate).resolve()
        except OSError:
            continue
        if resolved != root and resolved.is_relative_to(root) and resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def _is_run_scratch(name: str, scratch: tuple[str, ...]) -> bool:
    """Whether the file *name*, relative to the checkout root, is one of this run's
    temporary files rather than the checkout's.

    True under one of *scratch*, the roots from :func:`_run_scratch_roots` written as
    ``folder/``, or under a directory pytest names as its temp root
    (:data:`_PYTEST_TEMP_ROOT_PREFIX`) anywhere strictly below the checkout root. A
    shipped directory carrying that name would be hidden from every gate, which is why
    the marker is pytest's own and not a generic ``tmp``.
    """
    folder = f"/{name}".rpartition("/")[0]
    return name.startswith(scratch) or f"/{_PYTEST_TEMP_ROOT_PREFIX}" in folder


def repo_files_named(*suffixes: str) -> tuple[Path, ...]:
    """The :func:`repo_files` entries whose file name ends with one of *suffixes*."""
    return tuple(path for path in repo_files() if path.name.endswith(suffixes))


def _clear_caches() -> None:
    """Drop the cached file list.

    It is small (a megabyte of ``Path`` objects), but it is an ``lru_cache``
    global and would otherwise live for the rest of the xdist worker.
    ``test/conftest.py``'s module-scoped ``_release_source_corpus_after_module``
    calls this at every module's teardown; the next gate that needs the corpus
    re-walks the tree (~50 ms). The text itself is never cached, so there is
    nothing larger to release -- see the module docstring for why.
    """
    _paths.cache_clear()
    _paths_unseen.cache_clear()
