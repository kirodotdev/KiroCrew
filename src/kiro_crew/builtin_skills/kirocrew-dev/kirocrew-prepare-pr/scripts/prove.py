#!/usr/bin/env python3
"""prove.py - prove a change's tests actually catch the bug the change fixes.

Reverts the change's PRODUCTION hunks, keeps its TEST hunks, and re-runs only
the changed test files.  A test that does not fail once the bug is back does not
test the fix, however green it looks.

This is not mutation testing.  No mutant is invented: the mutation is the exact
inverse of the diff under review, so a red run is evidence about *this* change
rather than about an arbitrary perturbation.  The cost is one extra pytest run
over one or two files, and a second one when a test fails: a test is named only
when it fails both times, so a test that is merely flaky on the host cannot take
a place on the Proof line.

Two properties make the verdict trustworthy:

* **It never touches the caller's tree.**  All work happens in a throwaway git
  worktree at HEAD, so there is nothing to restore and no uncommitted work to
  lose.  The alternative -- mutating in place and restoring afterwards -- has two
  ways to destroy work: ``git checkout --`` discards unrelated uncommitted edits
  in the same file, and a restore sequenced with ``&&`` runs only when pytest
  exits 0, i.e. only when the mutation did NOT do its job, leaving a sabotaged
  file behind.
* **It reads assertions, not exit status.**  Reverting production code can remove
  a symbol a test imports, and then every test fails at collection.  The exit
  code is non-zero and the run looks like proof while proving nothing.  So the
  verdict comes from pytest's own per-phase report and requires a failure at
  phase ``call`` raised by an assertion; a collection or setup fault, or any other
  exception mid-test, is inconclusive, and the report names each one.

A revert can also make tests hang or crawl.  Every run bounds each test: the baseline
by the suite's own per-test timeout, a mutated run by a multiple of the slowest
baseline test and never less than that same timeout.  A mutated run also stops
starting tests at a multiple of the baseline's own time.  A test that reaches its
bound is an error, like any exception that is not an assertion, and so is a stop, so
such a revert costs minutes rather than the whole run's ceiling and reads
inconclusive unless an assertion caught it.

Operates on committed state.  A dirty changed file is refused rather than
silently proving a snapshot the caller cannot see.

Portable: stdlib only; shells out to git and pytest via argument lists.

It also prints the one line a ``fix:`` pull request pastes under ``## Tests`` --
``Proof: PROVEN <tests that fail without the fix> (head <sha12>)``, or ``Proof: not
provable -- <reason>`` -- and writes ``<git-dir>/prepare-pr-prove.json``, which
``diff_signals.py --check-body`` compares a ``PROVEN`` line with, for the same tree.
The named tests are those of the changed test files that fail with the production
hunks reverted; a control test that passes both ways is not named and stays valid.

A revert that turns no test red is ``uncaught`` and makes the verdict NOT_PROVEN, unless
every path it reverted is prose, a frontend test or a media file (an image or a
recording) and no test opened one of them: that revert reads ``unprovable``, and a change
whose reverts are all unprovable exits 10 as a test-only change. A test that opens one
either catches its revert, which proves the change, or leaves it ``uncaught``.

A binary file, such as a screenshot, is reverted whole in both modes, and a renamed file
is reverted as a rename, so its former path comes back. With ``--per-hunk``, a file's
rename, mode change and content are each reverted on their own, so a test that catches
one cannot vouch for the others. A file replaced by a link, or the reverse, is one revert.

Exit 11 is for a change whose only tests are frontend tests AND whose production files are
all under ``website/``. A backend fix that carries a frontend test exits 10 with no line:
"prove.py runs Python only" is not why its Python change goes unproven.

Usage:  python3 prove.py [--base <branch>] [--per-hunk]
Exit:   0 PROVEN | 20 NOT_PROVEN | 21 INCONCLUSIVE | 10 NOTHING_TO_PROVE
        | 11 FRONTEND_TESTS | 30 BASELINE_RED | 2 environment error
"""

import argparse
import importlib.util
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Optional


def _sibling(filename: str, name: str) -> Any:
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


# argv[0] resolution and the batch-launcher guard every git call applies.
_tool_argv = _sibling("_tool_argv.py", "_prepare_pr_prove_tool_argv")
# How --base is read, the same in every prepare-pr script.
_base_ref = _sibling("_base_ref.py", "_prepare_pr_prove_base_ref")
# A timed run that a launcher's child cannot hold past its timeout on Windows.
_bounded_run = _sibling("_bounded_run.py", "_prepare_pr_prove_bounded_run")

# Emitted into the temp dir and put on PYTHONPATH so pytest reports its own
# counts.  Reading pytest's report objects is both safer and more precise than
# parsing a junit file: no XML parser is involved (the stdlib one resolves
# external entities, and this script must stay dependency-free), and `when`
# distinguishes a failed ASSERTION from a collection or setup fault directly
# rather than inferring it from element names.
_REPORTER_PLUGIN = """
import json
import os
import sys
import time

import pytest

_counts = {
    "failures": 0,
    "errors": 0,
    "tests_run": 0,
    "failed_ids": [],
    "opened": [],
    "error_details": [],
    "error_phases": [],
    "errors_not_shown": 0,
    "timed_out": 0,
    "slowest_secs": 0.0,
    "wall_secs": 0.0,
    "stopped": False,
}

# Enough to say why a run is inconclusive without copying a whole broken suite.
_MAX_ERROR_DETAILS = 20
_MAX_ERROR_CHARS = 300

_session = None
_started = 0.0
_secs_by_test = {}


def _env_secs(name):
    try:
        secs = float(os.environ.get(name, ""))
    except ValueError:
        return None
    return secs if secs > 0 else None


# A revert that slows or hangs one test usually does the same to every test on that
# code path, each waiting out its own bound. A run past its budget stops after the
# test in flight: what ran is kept, and the stop itself is an error, so the revert
# reads inconclusive unless an assertion caught it.
_RUN_BUDGET = _env_secs("PROVE_RUN_BUDGET")
# The most a test may take in a mutated run, a timeout marker of its own included.
_TEST_TIMEOUT_CAP = _env_secs("PROVE_TEST_TIMEOUT_CAP")


# The collection hook, not the session-start one: it also opens the run, and the
# start hook's name would make a source scan for the session registry import this
# script as a package module.
def pytest_collection(session):
    global _session, _started
    _session = session
    _started = time.monotonic()


def pytest_runtest_logstart(nodeid, location):
    # pytest-timeout's thread method ends the whole process at a test's bound, before
    # any hook can write the report, so the report the run would then end on is kept
    # ready beside it: this test timed out, after everything that ran before it.
    ended = json.loads(json.dumps(_counts))
    ended["tests_run"] += 1
    ended["errors"] += 1
    ended["timed_out"] += 1
    if "timeout" not in ended["error_phases"]:
        ended["error_phases"].append("timeout")
    if len(ended["error_details"]) < _MAX_ERROR_DETAILS:
        ended["error_details"].append(
            {"test": nodeid, "when": "timeout", "error": "pytest-timeout ended the process"}
        )
    else:
        ended["errors_not_shown"] += 1
    with open(os.environ["PROVE_REPORT"] + ".if-ended", "w", encoding="utf-8") as fh:
        json.dump(ended, fh)


def _marker_secs(marker):
    value = marker.kwargs.get("timeout", marker.args[0] if marker.args else None)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def pytest_collection_modifyitems(items):
    # A test's own timeout marker outranks --timeout, so a longer one is capped here;
    # 0 or less means no timeout at all, which is capped too, and so is func_only,
    # which leaves a hang in setup or teardown unbounded.
    if _TEST_TIMEOUT_CAP is None:
        return
    for item in items:
        marker = item.get_closest_marker("timeout")
        if marker is None:
            continue
        secs = _marker_secs(marker)
        whole = not marker.kwargs.get("func_only")
        if whole and secs is not None and 0 < secs <= _TEST_TIMEOUT_CAP:
            continue
        method = marker.kwargs.get("method", marker.args[1] if len(marker.args) > 1 else None)
        kept = {} if method is None else {"method": method}
        item.add_marker(pytest.mark.timeout(_TEST_TIMEOUT_CAP, **kept), append=False)


def _error_text(report):
    # pytest starts each line of the raised exception with "E" at column 0. The last run of
    # such lines is the final exception of a chain, and its first line names the exception
    # type; later lines continue a multi-line message. A report without one gives its last
    # line. A report that cannot render its text gives none: this runs inside a pytest hook.
    try:
        lines = str(getattr(report, "longreprtext", "") or "").splitlines()
    except Exception:
        return ""
    starts = [i for i, ln in enumerate(lines) if ln.startswith("E ")]
    first_of_last_run = [i for i in starts if i - 1 not in starts]
    rest = [ln.strip() for ln in lines if ln.strip()]
    if first_of_last_run:
        text = lines[first_of_last_run[-1]][1:].strip()
    else:
        text = rest[-1] if rest else ""
    return text[:_MAX_ERROR_CHARS]


def _note_error(report, when):
    # The phases are kept for every error, so a phase whose errors all come after the
    # detail cap is still named in the reason; the cut details are counted.
    if when not in _counts["error_phases"]:
        _counts["error_phases"].append(when)
    if len(_counts["error_details"]) < _MAX_ERROR_DETAILS:
        _counts["error_details"].append(
            {"test": report.nodeid, "when": when, "error": _error_text(report)}
        )
    else:
        _counts["errors_not_shown"] += 1


def _watched_paths():
    listing = os.environ.get("PROVE_WATCHED")
    if not listing:
        return {}
    with open(listing, encoding="utf-8", errors="surrogateescape") as fh:
        names = [p for p in fh.read().split("\\0") if p]
    return {os.path.normcase(os.path.realpath(p)): p for p in names}


# The prose and frontend tests prove.py watches, which no test is expected to read: the
# report names each one a test opened, under the name prove.py gave it.
_WATCHED = _watched_paths()
_WATCHED_NAMES = frozenset(os.path.basename(p) for p in _WATCHED)


def _note_an_open_of_a_watched_file(event, args):
    if event != "open" or not args:
        return
    # An audit hook that raises fails the open it observes, so nothing here may raise.
    try:
        path = os.path.normcase(os.fsdecode(args[0]))
        if os.path.basename(path) not in _WATCHED_NAMES:
            return
        name = _WATCHED.get(os.path.normcase(os.path.realpath(path)))
        if name is not None and name not in _counts["opened"]:
            _counts["opened"].append(name)
    except Exception:
        return


# shortcut: the hook sees an open in this process whose last path component is the watched
# file's own name, resolving a relative name against the working directory. A read through a
# child process, a symlink of another name or a dir_fd goes unseen, and a weak test of it
# reads unprovable; widen the watch if such a test turns up.
if _WATCHED:
    sys.addaudithook(_note_an_open_of_a_watched_file)

# A failure at phase call is only evidence that an assertion observed the bug if
# the exception WAS an assertion.  Reverting production code can just as easily
# make the test raise AttributeError/TypeError mid-call -- nothing was asserted,
# so counting that would manufacture proof out of a broken call.  pytest.fail()
# and an unmet pytest.raises() both surface as Failed and ARE deliberate test
# judgements, so they count.
_FAILED = getattr(pytest.fail, "Exception", None)
_ASSERT_EXC = tuple(t for t in (AssertionError, _FAILED) if t is not None)


def _timed_out(excinfo):
    # pytest-timeout ends a test that outlives its bound by raising pytest.fail from its
    # SIGALRM handler: the same exception a deliberate pytest.fail raises, so it is told
    # apart by the handler's frame in the traceback. A hang is no assertion.
    if excinfo is None or _FAILED is None or not issubclass(excinfo.type, _FAILED):
        return False
    tb = excinfo.tb
    while tb is not None:
        code = tb.tb_frame.f_code
        if code.co_name == "timeout_sigalrm" and code.co_filename.endswith("pytest_timeout.py"):
            return True
        tb = tb.tb_next
    return False


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.failed and _timed_out(call.excinfo):
        report.prove_timed_out = True
    if report.when == "call" and report.failed:
        excinfo = call.excinfo
        report.prove_assertion = bool(
            excinfo is not None
            and issubclass(excinfo.type, _ASSERT_EXC)
            and not _timed_out(excinfo)
        )


def _note_duration(report):
    secs = _secs_by_test.get(report.nodeid, 0.0) + float(getattr(report, "duration", 0.0) or 0.0)
    _secs_by_test[report.nodeid] = secs
    _counts["slowest_secs"] = max(_counts["slowest_secs"], secs)


def pytest_runtest_logreport(report):
    _note_duration(report)
    if getattr(report, "prove_timed_out", False):
        if report.when == "call":
            _counts["tests_run"] += 1
        _counts["errors"] += 1
        _note_error(report, "timeout")
        _counts["timed_out"] += 1
    elif report.when == "call":
        _counts["tests_run"] += 1
        # A strict xfail that unexpectedly PASSES is reported failed at phase
        # call, but nothing asserted the reverted bug -- counting it would
        # manufacture proof out of an xfail flip.
        if report.outcome == "failed" and not getattr(report, "wasxfail", None):
            if getattr(report, "prove_assertion", False):
                _counts["failures"] += 1
                _counts["failed_ids"].append(report.nodeid)
            else:
                _counts["errors"] += 1
                _note_error(report, "call")
    elif report.failed:
        # setup/teardown fault: the test never reached its assertion.
        _counts["errors"] += 1
        _note_error(report, report.when)
    if (
        report.when == "teardown"
        and _RUN_BUDGET is not None
        and _session is not None
        and time.monotonic() - _started > _RUN_BUDGET
        and not _counts["stopped"]
        and _items_left(report.nodeid)
    ):
        _counts["stopped"] = True
        _session.shouldstop = "prove: the run passed its time budget"


def _items_left(nodeid):
    items = getattr(_session, "items", None) or []
    return bool(items) and items[-1].nodeid != nodeid


def pytest_collectreport(report):
    if report.failed:
        _counts["errors"] += 1
        _note_error(report, "collect")


def pytest_sessionfinish(session):
    _counts["wall_secs"] = time.monotonic() - _started
    if _counts["stopped"]:
        # The tests not run might have caught the revert, so the stop is no verdict.
        _counts["errors"] += 1
        if "budget" not in _counts["error_phases"]:
            _counts["error_phases"].append("budget")
    with open(os.environ["PROVE_REPORT"], "w", encoding="utf-8") as fh:
        json.dump(_counts, fh)
"""

EXIT_PROVEN = 0
EXIT_NOTHING_TO_PROVE = 10
EXIT_FRONTEND_TESTS = 11
EXIT_NOT_PROVEN = 20
EXIT_INCONCLUSIVE = 21
EXIT_BASELINE_RED = 30
EXIT_ENV = 2

# The REMOTE base, deliberately.  A local `main` that has fallen behind makes the
# diff include hunks already upstream; reverting those can turn some other
# commit's test red and report this change PROVEN on evidence it did not earn.
# Spelled in full because git reads a short `origin/main` as a local branch of
# that name first, when one exists.
DEFAULT_BASE = "refs/remotes/origin/main"

# Per-run wall-clock ceiling.  A proof is meant to cost seconds over one or two
# files; a run that reaches this bound is reported as an environment fault
# rather than silently read as a verdict.  A mutated run's ceiling sits past its
# own stop when that comes later (``run_ceiling``).
PYTEST_TIMEOUT_SECS = 900

# How long a mutated run may go on after the test in flight at its budget reached its
# own bound: the session finishing and writing its report.
RUN_STOP_GRACE_SECS = 60

# Per-test bound of the baseline run: the suite's own ``--timeout`` in setup.cfg, which
# the addopts override would otherwise drop, so the baseline judges each test as CI does.
BASELINE_TEST_TIMEOUT_SECS = 120

# A revert can make a test wait forever (a writer thread that died, a lock never
# released) or wait out a bounded deadline in every test. A mutated run bounds each
# test by how long the slowest test took at baseline, and the whole run by how long
# the baseline took, each with headroom and a floor, so either costs minutes rather
# than the whole run's ceiling. The per-test floor is the suite's own bound: a test
# that waits on an explicit deadline up to it, and asserts at that deadline, still
# reaches its assertion as it does in CI.
MUTATED_TEST_TIMEOUT_FACTOR = 5
MUTATED_TEST_TIMEOUT_FLOOR_SECS = BASELINE_TEST_TIMEOUT_SECS
MUTATED_RUN_BUDGET_FACTOR = 3
MUTATED_RUN_BUDGET_FLOOR_SECS = 60

# Longest stderr tail a run keeps on disk: the last non-empty line is all that is read.
_MAX_STDERR_TAIL_CHARS = 300

# pytest.ExitCode.TESTS_FAILED, spelled as a literal so this script imports no pytest.
_PYTEST_TESTS_FAILED = 1

# The record ``diff_signals.py --check-body`` reads, inside the git directory.
RECORD_FILENAME = "prepare-pr-prove.json"

# Most tests a Proof line names; the record keeps them all.
MAX_NAMED_TESTS = 5

REASON_FRONTEND = "frontend test (prove.py runs Python only)"
REASON_TEST_ONLY = "test-only change"
REASON_DOCS_OR_CONFIG = "docs or config only"
REASON_TIMED_OUT = "prove.py timed out"

# A hunk header carries the post-image start line, which is what identifies the
# hunk to a human reading the report.
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_RENAME_PREFIXES = ("similarity index ", "rename from ", "rename to ")
_MODE_PREFIXES = ("old mode ", "new mode ")
# git C-quotes a name in a patch header when it holds a control character, a double
# quote, a backslash or DEL, whatever core.quotepath says. These bytes it escapes by a
# letter, the others in three octal digits.
_C_ESCAPES = {byte: letter.encode() for letter, byte in _tool_argv.C_LETTER_ESCAPES.items()}


# Variables that point git at a repository other than the one in ``cwd``. A parent git
# hook exports some of them; left in place they retarget every call below.
_GIT_LOCATION_VARS = frozenset(
    {
        "GIT_DIR",
        "GIT_COMMON_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_NAMESPACE",
        "GIT_PREFIX",
    }
)


def _without_git_location(env: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if k not in _GIT_LOCATION_VARS}


# The two exec vectors pinned off on EVERY git call here, as argv options. ``-c`` is the
# highest-precedence source: it beats the repository, global and system config, the
# ``GIT_CONFIG_COUNT`` form, and a ``GIT_CONFIG_PARAMETERS`` inherited from a parent
# ``git -c core.hooksPath=<dir> ...``. ``git worktree add`` runs ``post-checkout`` and the
# throwaway proof worktree must run no hook.
GIT_PINS = ("-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false")


def _git_argv(args: list[str]) -> list[str]:
    """git resolved by ``_tool_argv.resolve``, then the pins; OSError when it must not run."""
    argv, refused = _tool_argv.resolve(["git", *GIT_PINS, *args])
    if refused:
        raise OSError(refused[2])
    return argv


def _git_env() -> dict[str, str]:
    """The environment for every git call here.

    Location variables are removed, and ``GIT_CONFIG_PARAMETERS`` too: it is what a parent
    ``git -c key=value`` exports to its children, so keeping it would carry that caller's
    one-off config (a hooks path, say) into the proof. ``GIT_DIFF_OPTS`` goes too: it
    overrides any ``-U`` in argv, and a diff with no context lines is a patch git apply
    refuses. The rest of the caller's config is kept: it may hold ``safe.directory`` or an
    identity. The exec vectors are pinned in argv by ``_git_argv``, not here.
    """
    env = _without_git_location(dict(os.environ))
    env.pop("GIT_CONFIG_PARAMETERS", None)
    env.pop("GIT_DIFF_OPTS", None)
    # git refuses `--literal-pathspecs` beside the glob or icase pathspec mode.
    for mode in ("GIT_GLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"):
        env.pop(mode, None)
    return env


def _decode(raw: bytes) -> str:
    """Bytes to str with no newline translation.

    surrogateescape, not replace: _git CAPTURES the diffs that feed git apply,
    and a payload must round-trip byte-exactly through ``_encode``.
    """
    return raw.decode("utf-8", "surrogateescape")


def _encode(text: str) -> bytes:
    """Inverse of ``_decode``: the exact bytes git produced."""
    return text.encode("utf-8", "surrogateescape")


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    """Run git with a fixed argv, capturing both streams as str.

    Captured as bytes and decoded here, not with ``text=True``: text mode reads
    with universal newlines, which turns a CRLF file's diff lines into LF on
    every platform, and a patch with its CRs stripped does not apply to the file.
    """
    r = subprocess.run(
        _git_argv(args),
        cwd=str(cwd),
        env=_git_env(),
        capture_output=True,
        check=False,
    )
    return subprocess.CompletedProcess(r.args, r.returncode, _decode(r.stdout), _decode(r.stderr))


def _git_apply(args: list[str], patch: str, cwd: Path) -> subprocess.CompletedProcess:
    """Feed *patch* to ``git apply`` on stdin as the bytes git produced.

    Bytes, not ``text=True``: on Windows a text-mode pipe writes every ``\\n``
    as ``\\r\\n``, and a patch rewritten that way does not match LF files, so
    every hunk fails to apply.

    ``--whitespace=nowarn``: the caller's ``apply.whitespace`` could refuse, or rewrite,
    a hunk that brings back trailing whitespace.
    """
    r = subprocess.run(
        _git_argv(["apply", "--whitespace=nowarn", *args, "-"]),
        cwd=str(cwd),
        input=_encode(patch),
        capture_output=True,
        env=_git_env(),
        check=False,
    )
    return subprocess.CompletedProcess(r.args, r.returncode, _decode(r.stdout), _decode(r.stderr))


def _git_ok(args: list[str], cwd: Path) -> str:
    """Run git and return stdout, or raise EnvironmentError with git's own message."""
    r = _git(args, cwd)
    if r.returncode != 0:
        raise EnvironmentError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def is_test_path(path: str) -> bool:
    """Whether *path* is a test file by this repo's layout and naming.

    Both the directory prefix and the filename shape are checked: tests live
    under ``test/`` here, but a helper named ``test_*.py`` elsewhere in the tree
    is still a test, and treating it as production would revert it.
    """
    p = path.replace(os.sep, "/")
    if p.startswith(("test/", "tests/")) or "/tests/" in p or "/test/" in p:
        return True
    name = p.rsplit("/", 1)[-1]
    return name.startswith("test_") or name.endswith("_test.py")


def is_doc_path(path: str) -> bool:
    """True for prose: a ``.md``, ``.rst`` or ``.txt`` file, or any path under ``docs/``.

    A revert of prose that no test opens is no gap in the change's tests. Counting it as
    ``uncaught`` would report NOT_PROVEN on any change that updates its own spec, which
    this repo's AGENTS.md mandates in the same commit. This is narrower than
    "non-Python": JSON and config are behaviour-bearing, so an uncaught revert of one
    stays ``uncaught``.
    """
    lowered = path.lower()
    return lowered.endswith((".md", ".rst", ".txt")) or lowered.startswith("docs/")


_FRONTEND_TEST_RE = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")
_CONFIG_SUFFIXES = (".json", ".yml", ".yaml", ".toml", ".ini", ".cfg")
_MEDIA_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".bmp",
    ".webm",
    ".mp4",
    ".mov",
)


def is_frontend_test_path(path: str) -> bool:
    """True for a website test file, which pytest cannot run (a vitest runner can)."""
    p = path.replace(os.sep, "/")
    return p.startswith("website/") and (
        _FRONTEND_TEST_RE.search(p) is not None or "/__tests__/" in p
    )


def is_media_path(path: str) -> bool:
    """True for an image or a recording: a screenshot or screen capture, or a shipped icon."""
    return path.lower().endswith(_MEDIA_SUFFIXES)


def needs_no_python_test(path: str) -> bool:
    """True for prose, frontend tests and media: a change to one needs no Python test.

    Such a path is still reverted, and the run watches whether a test opens it. A test
    that does is taken to test it, so a revert it misses reads ``uncaught``; a revert of
    only such paths that no test opened reads ``unprovable``.  That is how a screenshot
    beside a test change reads test-only while a shipped icon a test reads can be proven.
    """
    return is_doc_path(path) or is_frontend_test_path(path) or is_media_path(path)


def is_docs_or_config(path: str) -> bool:
    """True for prose, media and configuration."""
    return is_doc_path(path) or is_media_path(path) or path.lower().endswith(_CONFIG_SUFFIXES)


def is_frontend_only(changed: list[str]) -> bool:
    """True when every production path in *changed* is under ``website/``.

    A path is production unless it is a frontend test, prose, media or configuration.
    A backend fix that happens to carry a frontend test is not frontend-only, so "prove.py
    runs Python only" would not be the reason its Python change goes unproven.
    """
    production = [p for p in changed if not is_frontend_test_path(p) and not is_docs_or_config(p)]
    return all(p.replace(os.sep, "/").startswith("website/") for p in production)


class ProveTimeout(EnvironmentError):
    """A pytest run reached ``PYTEST_TIMEOUT_SECS``; still an environment fault (exit 2)."""


def classify(paths: list[str]) -> tuple[list[str], list[str]]:
    """Split changed paths into (production, test), keeping only Python files.

    Every non-test path counts as production, including JSON, config and non-Python
    source.  Restricting production to ``.py`` would leave part of the change
    standing during the mutation, so a mixed change could report PROVEN while a
    reverted config hunk was never exercised.  Only the tests actually RUN are
    restricted to Python, because pytest is what runs them.
    """
    prod: list[str] = []
    tests: list[str] = []
    for p in paths:
        if is_test_path(p):
            if p.endswith(".py"):
                tests.append(p)
        else:
            prod.append(p)
    return prod, tests


def _quoted(name: str) -> str:
    """*name* as git writes it in a patch header, which is how git apply reads it back."""
    raw = _encode(name)
    escaped = bytearray()
    for byte in raw:
        if byte in _C_ESCAPES:
            escaped += b"\\" + _C_ESCAPES[byte]
        elif byte < 0x20 or byte == 0x7F:
            escaped += b"\\%03o" % byte
        else:
            escaped.append(byte)
    return name if escaped == raw else _decode(b'"' + bytes(escaped) + b'"')


def _unquoted(name: str) -> str:
    """The name a patch header spells as *name*: the inverse of ``_quoted``.

    A quoted spelling holding an escape git does not write stops the run as an
    environment fault, rather than revert a file whose name was guessed."""
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return name
    raw = _tool_argv.git_unquoted_bytes(name)
    if raw is None:
        raise EnvironmentError("could not read the quoted file name " + name)
    return _decode(raw)


def _post_image_path(lines: list[str]) -> Optional[str]:
    """The path one ``diff --git`` block's file has after the change, read exactly.

    A rename names it on its ``rename to`` line. Otherwise both halves of the
    ``diff --git a/<path> b/<path>`` line name it, so the line splits in the middle,
    even when the path itself holds `` b/``. A name git quotes is quoted alike in both
    halves. None when the line does not split that way.
    """
    for line in lines[1:]:
        if line.startswith("rename to "):
            return _unquoted(line[len("rename to ") :].rstrip("\n"))
        if line.startswith(("@@", "GIT binary patch")):
            break
    names = lines[0][len("diff --git ") :].rstrip("\n")
    middle = len(names) // 2
    old, new = _unquoted(names[:middle]), _unquoted(names[middle + 1 :])
    path = old[len("a/") :]
    splits_in_the_middle = names[middle : middle + 1] == " "
    return path if splits_in_the_middle and (old, new) == ("a/" + path, "b/" + path) else None


def _is_type_change(deleted: list[str], added: list[str]) -> bool:
    """Whether two consecutive ``diff --git`` blocks are git's type change of one path.

    git prints a file replaced by a link or a gitlink, or the reverse, as a delete and
    then an add under one ``diff --git a/<path> b/<path>`` line. Two such lines are
    equal only for the same path, while a rename's line can equal another file's.
    """
    return (
        len(deleted) > 1
        and len(added) > 1
        and deleted[0] == added[0]
        and deleted[1].startswith("deleted file mode ")
        and added[1].startswith("new file mode ")
    )


def _reverts_of_file(path: str, lines: list[str]) -> list[tuple[str, str, str]]:
    """Build independently applicable reverts for one ``diff --git`` block.

    A separated mode change or content is headed at the file's exact post-image *path*,
    so it reverts this file and no other whose name ends the same way. That header and
    each label spell the path as git prints it, so a name git quotes is quoted there too.
    """
    printed = _quoted(path)
    hunk_starts = [at for at, line in enumerate(lines) if line.startswith("@@")]
    binary_at = next((at for at, line in enumerate(lines) if line == "GIT binary patch\n"), None)
    content_at = hunk_starts[0] if hunk_starts else binary_at
    header = lines if content_at is None else lines[:content_at]
    rename = [line for line in header[1:] if line.startswith(_RENAME_PREFIXES)]
    mode = [line for line in header[1:] if line.startswith(_MODE_PREFIXES)]
    content_present = bool(hunk_starts) or binary_at is not None
    change_count = bool(rename) + bool(mode) + content_present
    out: list[tuple[str, str, str]] = []

    if change_count > 1:
        old_name, new_name = _quoted("a/" + path), _quoted("b/" + path)
        file_line = f"diff --git {old_name} {new_name}\n"
        if rename:
            out.append((f"{printed} (rename)", path, lines[0] + "".join(rename)))
        if mode:
            out.append((f"{printed} (mode)", path, file_line + "".join(mode)))
        if binary_at is not None:
            index = next((line for line in header if line.startswith("index ")), "")
            content_header = file_line + index
        else:
            content_header = f"{file_line}--- {old_name}\n+++ {new_name}\n"
    else:
        content_header = "".join(header)

    ranges = zip(hunk_starts, hunk_starts[1:] + [len(lines)])
    for start, end in ranges:
        match = _HUNK_RE.match(lines[start])
        label = f"{printed}:{match.group(1)}" if match else printed
        out.append((label, path, content_header + "".join(lines[start:end])))
    if binary_at is not None:
        out.append((printed, path, content_header + "".join(lines[binary_at:])))
    elif not content_present and change_count <= 1:
        out.append((printed, path, "".join(lines)))
    return out


def split_hunks(patch: str) -> list[tuple[str, str, str]]:
    """Split a git diff so each revert carries one independently testable change.

    Returns ``(label, path, patch_text)`` triples, where *path* is the file's exact
    post-image path and a hunk's label is ``path:line`` of its post-image start, with the
    path quoted where git quotes it. A separate rename is labelled ``<path> (rename)``
    and a separate mode change ``<path> (mode)``. They are separate because a test that
    catches one change says nothing about another.

    A type change, which git prints as a delete and then an add of one path, stays one
    revert because the delete cannot be reverted onto the path its add left: git reports
    "already exists in working directory". A separated binary block keeps its full index
    line because git apply refuses a binary patch without one.
    """
    blocks: list[list[str]] = []
    block: list[str] = []

    # Split on "\n" only: git ends a diff line there, and a line of a file it diffs as
    # text can hold a carriage return, a form feed or another character splitlines()
    # breaks on. A piece after one of them that starts with "@@" would open a false hunk
    # and cut the real one short.
    for line in re.findall(r"[^\n]*\n|[^\n]+\Z", patch):
        if line.startswith("diff --git "):
            if block:
                blocks.append(block)
            block = [line]
        else:
            block.append(line)
    if block:
        blocks.append(block)

    out: list[tuple[str, str, str]] = []
    at = 0
    while at < len(blocks):
        lines = blocks[at]
        path = _post_image_path(lines)
        if path is None:
            raise EnvironmentError("could not read the file's path from " + lines[0].rstrip("\n"))
        following = blocks[at + 1] if at + 1 < len(blocks) else []
        if _is_type_change(lines, following):
            out.append((_quoted(path), path, "".join(lines + following)))
            at += 2
        else:
            out.extend(_reverts_of_file(path, lines))
            at += 1
    return out


def mutated_test_timeout(slowest_baseline_secs: float) -> int:
    """The per-test bound of a mutated run, from the slowest test of the baseline run."""
    scaled = math.ceil(slowest_baseline_secs * MUTATED_TEST_TIMEOUT_FACTOR)
    return max(MUTATED_TEST_TIMEOUT_FLOOR_SECS, scaled)


def mutated_run_budget(baseline_wall_secs: float, test_timeout: int) -> int:
    """Seconds after which a mutated run stops starting tests, from the baseline's own.

    One test's whole bound comes on top, so a single hung test cannot use the budget up
    and keep the tests after it, an asserting one among them, from running.
    """
    scaled = math.ceil(baseline_wall_secs * MUTATED_RUN_BUDGET_FACTOR)
    return max(MUTATED_RUN_BUDGET_FLOOR_SECS, scaled) + test_timeout


def run_ceiling(run_budget: Optional[int], test_timeout: int) -> int:
    """Seconds after which a pytest run is killed and reported as a timeout.

    A mutated run stops itself once the test in flight at *run_budget* ends, which takes
    up to *test_timeout* more. A slow baseline can put that stop past
    ``PYTEST_TIMEOUT_SECS``, and a kill there would turn the stop's verdict into an
    environment fault, so the ceiling moves past it.
    """
    if run_budget is None:
        return PYTEST_TIMEOUT_SECS
    return max(PYTEST_TIMEOUT_SECS, run_budget + test_timeout + RUN_STOP_GRACE_SECS)


# pytest-timeout's thread method writes this title around its stack dump on stderr
# before it ends the process.
_THREAD_TIMEOUT_TITLE = re.compile(r"\++ Timeout \++")


def run_pytest(
    worktree: Path,
    test_files: list[str],
    report: Path,
    watched: Sequence[str] = (),
    test_timeout: int = BASELINE_TEST_TIMEOUT_SECS,
    run_budget: Optional[int] = None,
) -> Optional[int]:
    """Run only *test_files* in *worktree*, writing a JSON count file to *report*.

    Returns pytest's exit code, or None if it exceeded ``run_ceiling``.

    *test_timeout* is pytest-timeout's per-test bound. A test that reaches it is an
    error, never an assertion. With *run_budget*, a mutated run: a timeout marker
    longer than *test_timeout* is capped to it, and the run starts no test once it has
    run *run_budget* seconds, which the reporter records as an error.

    pytest-timeout's thread method (the only one without SIGALRM, and one a test's
    marker can ask for) ends the whole process at the bound, before the report is
    written. The reporter keeps the report that ending would leave ready as each test
    starts, and it becomes the report when stderr shows that timeout.

    *watched* are paths relative to *worktree*; the report names each one a test opened
    (``read_opened``). They go to the reporter in a file, not in the environment, because
    a change can touch more paths than one environment variable holds on Windows.

    ``-n0`` and the addopts override are deliberate: xdist ordering across one or
    two files buys nothing and makes per-hunk attribution unreproducible.

    ``PYTHONDONTWRITEBYTECODE`` is load-bearing. A reverted hunk often keeps the
    SAME byte length, and CPython validates ``.pyc`` on (mtime, size), so a revert
    in the baseline run's mtime tick would reuse stale bytecode and report a strong
    test NOT_PROVEN.

    ``-p no:platformdirs``: its ``pytest11`` entry point is imported at startup,
    and one that raises aborts the run before collection. With ``addopts``
    replaced no repo config can refuse it, and ``prove`` would misreport that
    crash as BASELINE_RED.
    """
    plugin_dir = report.parent
    (plugin_dir / "_prove_reporter.py").write_text(_REPORTER_PLUGIN, encoding="utf-8")
    watch_list = report.with_name(report.stem + ".watched")
    if watched:
        watch_list.write_text("\0".join(watched), encoding="utf-8", errors="surrogateescape")
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "no:platformdirs",
        "-p",
        "_prove_reporter",
        "-n0",
        "--override-ini=addopts=--ignore=build/private",
        f"--timeout={test_timeout}",
        *test_files,
    ]
    env = {
        **_without_git_location(dict(os.environ)),  # the tests run in the worktree, not the repo
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(plugin_dir),
        "PROVE_REPORT": str(report),
        "PROVE_WATCHED": str(watch_list) if watched else "",
        "PROVE_TEST_TIMEOUT_CAP": str(test_timeout) if run_budget else "",
        "PROVE_RUN_BUDGET": str(run_budget) if run_budget else "",
    }
    try:
        r = _bounded_run.run(
            cmd,
            cwd=str(worktree),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=run_ceiling(run_budget, test_timeout),
            env=env,
        )
    except subprocess.TimeoutExpired:
        return None
    lines = (r.stderr or "").strip().splitlines()
    ended = report.with_name(report.name + ".if-ended")
    if (
        not report.exists()
        and ended.exists()
        and any(_THREAD_TIMEOUT_TITLE.fullmatch(line.strip()) for line in lines)
    ):
        report.write_bytes(ended.read_bytes())
    tail = lines[-1][:_MAX_STDERR_TAIL_CHARS] if lines else ""
    _stderr_file(report).write_text(tail, encoding="utf-8")
    return r.returncode


def _stderr_file(report: Path) -> Path:
    return report.with_name(report.stem + ".stderr")


def raise_unless_a_test_failed(code: int, report: Path) -> None:
    """Raise EnvironmentError unless the run that wrote *report* failed its tests.

    A non-zero pytest exit is a red baseline when a test failed or errored, or when
    pytest exited 1 (TESTS_FAILED) with a report, which a session hook can set after
    every test passed. pytest that never started (an interpreter without pytest or
    pytest-xdist, a usage error) or was killed before its session finished writes no
    report. A collection error exits 2 and is red, since the report counts it as an
    error. With no failed or errored test, a run that collected no test (exit 5), an
    interrupted run (2), an internal error (3) or a usage error (4) shows no failing run.
    """
    try:
        failures, errors, _ = read_outcome(report)
    except EnvironmentError:
        tail = _stderr_file(report).read_text(encoding="utf-8")
        said = f": {tail}" if tail else ""
        raise EnvironmentError(
            f"pytest exited {code} under {sys.executable} without writing a usable report{said}; "
            "if pytest, pytest-xdist or pytest-timeout is missing there, run prove.py with "
            "the interpreter "
            "of the checkout's environment"
        ) from None
    if not failures and not errors and code != _PYTEST_TESTS_FAILED:
        cause = ": the changed test files hold no test it could run" if code == 5 else ""
        raise EnvironmentError(
            f"pytest exited {code} with no failed test, so the baseline is not red{cause}"
        )


def read_outcome(report: Path) -> tuple[int, int, int]:
    """Return (assertion_failures, errors, tests_run) from the reporter's JSON.

    The distinction is the whole point of asking pytest rather than reading its
    exit code: a failure recorded at phase ``call`` means a test ran and its
    assertion lost, which is the only evidence that the test observes the bug.  A
    collection or setup fault means the test never got that far -- which a broken
    revert produces in bulk and which says nothing about the assertion.
    """
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EnvironmentError(f"pytest wrote no usable report at {report}: {exc}") from exc
    return int(data["failures"]), int(data["errors"]), int(data["tests_run"])


def read_secs(report: Path, key: str) -> float:
    """A duration the run that wrote *report* recorded: ``slowest_secs`` is the slowest
    test, setup to teardown, and ``wall_secs`` the whole session."""
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0.0
    secs = data.get(key, 0.0)
    return float(secs) if isinstance(secs, (int, float)) else 0.0


def read_failed_ids(report: Path) -> list[str]:
    """Node ids of the tests whose assertion failed in the run that wrote *report*."""
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    ids = data.get("failed_ids", [])
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def read_error_details(report: Path) -> tuple[list[dict[str, str]], list[str], int]:
    """The errors in the run that wrote *report*: their details, phases and cut count.

    These are the faults that make a revert inconclusive, so the caller can tell a
    collection error from a test that raised something other than an assertion. The
    details are capped; the phases cover every error, and the count says how many
    details the cap left out.
    """
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], [], 0
    details = data.get("error_details", [])
    keys = ("test", "when", "error")
    shown = (
        [{k: str(d.get(k, "")) for k in keys} for d in details if isinstance(d, dict)]
        if isinstance(details, list)
        else []
    )
    phases = data.get("error_phases", [])
    seen = [p for p in phases if isinstance(p, str)] if isinstance(phases, list) else []
    not_shown = data.get("errors_not_shown", 0)
    cut = not_shown if isinstance(not_shown, int) and not_shown > 0 else 0
    return shown, seen, cut


def read_opened(report: Path) -> list[str]:
    """The watched paths a test opened in the run that wrote *report*, as they were given.

    Raises rather than answering "none": an empty answer reads every uncaught revert of
    prose as unprovable, so a report that cannot say must not pass for one that says none.
    """
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EnvironmentError(f"pytest wrote no usable report at {report}: {exc}") from exc
    opened = data.get("opened")
    if not isinstance(opened, list):
        raise EnvironmentError(f"the report at {report} has no list of opened paths")
    return [p for p in opened if isinstance(p, str)]


def escape_name(name: str) -> str:
    """A test id as it is printed in a PR body.

    A parametrized id can carry ``<!--`` (a generated marker), which the body parser
    reads as an HTML comment and strips. ``&#33;`` is ``!`` to a reader and to
    ``proof_line_check.py``, which decodes it before comparing with the record.
    """
    return name.replace("<!--", "<&#33;--")


# The phase pytest reports an error in, worded for the INCONCLUSIVE reason.
_ERROR_PHASES = {
    "collect": "at collection",
    "setup": "in setup",
    "call": "at call with an exception that is not an assertion",
    "teardown": "in teardown",
    "timeout": "with a test that outlived its timeout",
    "budget": "and the run stopped at its time budget with tests not run",
}


def inconclusive_reason(rows: list[dict]) -> str:
    """Why the inconclusive *rows* are no proof, naming the phases their errors were in."""
    seen = [w for row in rows for w in row.get("error_phases", [])]
    seen += [d.get("when", "") for row in rows for d in row.get("error_details", [])]
    phases = [_ERROR_PHASES[w] for w in _ERROR_PHASES if w in seen]
    where = ", ".join(phases) if phases else "before any assertion ran"
    reason = f"the mutated run only errored ({where}), so no assertion observed the bug"
    if "call" in seen:
        reason += "; assert on the value the bug changes instead of letting the test raise"
    return reason


def proof_line(result: dict, head: str) -> Optional[str]:
    """The ``Proof:`` line to paste under ``## Tests``, or None when no line is honest.

    NOT_PROVEN, INCONCLUSIVE and BASELINE_RED have none: the author fixes the tests
    first. An unnamed reason (a change with no test file and code in it) has none
    either; the author writes ``other: <20+ characters>`` and says why.
    """
    if result["verdict"] == "PROVEN":
        named = result.get("named") or []
        if not named:
            return None
        names = ", ".join(escape_name(n) for n in named[:MAX_NAMED_TESTS])
        return "Proof: PROVEN {} (head {})".format(names, head[:12])
    reason = result.get("proof_reason")
    return "Proof: not provable -- {}".format(reason) if reason else None


def pin_commit(repo: Path) -> tuple[str, str]:
    """(commit id, tree id) of HEAD, resolved once before any test runs.

    A proof takes minutes. If the author commits meanwhile, HEAD moves; the run
    still judged the commit it started from, so that commit's ids, not HEAD's at
    the end, go into the printed line and the record.
    """
    commit = _git_ok(["rev-parse", "--verify", "HEAD"], repo).strip()
    tree = _git_ok(["rev-parse", "--verify", commit + ":"], repo).strip()
    return commit, tree


def write_record(
    repo: Path, result: dict, line: Optional[str], commit: str, tree: str
) -> Optional[Path]:
    """Write ``<git-dir>/prepare-pr-prove.json`` for the commit and tree just judged.

    The record names the tree (not only the commit), so a message-only amend keeps
    it valid and any change of code makes it stale. ``commit`` and ``tree`` are the
    ids pinned before proving began. Returns the path, or None when git cannot say
    where its directory is.
    """
    gitdir = _git(["rev-parse", "--absolute-git-dir"], repo)
    if gitdir.returncode != 0:
        return None
    record = {
        "version": 1,
        "tree": tree,
        "head": commit,
        "verdict": result["verdict"],
        "exit": result["exit"],
        "tests": result.get("named", []),
        "line": line,
    }
    path = Path(gitdir.stdout.strip()) / RECORD_FILENAME
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path


def changed_paths(repo: Path, merge_base: str, commit: str) -> tuple[list[str], dict[str, str]]:
    """The paths *commit* changes since *merge_base*, and the former path of each renamed one.

    A rename is listed by its new path, and its former path is kept apart: the production
    diff needs both to pair them as a rename.  ``-z`` prints each path verbatim; line
    output C-quotes a non-ASCII name, and the quoted spelling is neither a test path nor a
    file git can revert.  ``--find-renames`` keeps a caller's diff.renames=false from
    listing a rename as a delete and an add, and ``--ignore-submodules=none`` keeps a
    caller's diff.ignoreSubmodules=all from hiding a changed gitlink.
    """
    fields = _git_ok(
        [
            "diff",
            "--name-status",
            "-z",
            "--find-renames",
            "--ignore-submodules=none",
            merge_base,
            commit,
        ],
        repo,
    ).split("\0")
    changed: list[str] = []
    renamed_from: dict[str, str] = {}
    at = 0
    while at + 1 < len(fields):
        status = fields[at]
        if status.startswith(("R", "C")):
            former, path = fields[at + 1], fields[at + 2]
            if status.startswith("R"):
                renamed_from[path] = former
            at += 3
        else:
            path = fields[at + 1]
            at += 2
        changed.append(path)
    return changed, renamed_from


def dirty_among(changed: list[str], repo: Path) -> list[str]:
    """Changed paths that also carry uncommitted edits.

    Proving runs against committed state, so an uncommitted edit to a file under
    proof means the verdict describes code the caller is not looking at.  That is
    the same shape of false pass this script exists to prevent, so it is refused
    rather than warned about.
    """
    if not changed:
        return []
    # Literal, or a path holding `[`, `*` or `?` also matches a file not under proof.
    # `-z` names each path verbatim; a rename's entry is followed by its former path.
    fields = _git_ok(
        ["--literal-pathspecs", "status", "--porcelain", "-z", "--", *changed], repo
    ).split("\0")
    dirty: list[str] = []
    at = 0
    while at < len(fields):
        entry = fields[at]
        at += 2 if {"R", "C"} & set(entry[:2]) else 1
        if len(entry) > 3:
            dirty.append(entry[3:])
    return dirty


def resolve_base(repo: Path, base: str) -> str:
    """The ref ``--base`` diffs against: a branch name means its ``origin`` copy.

    Read by ``_base_ref.base_revision``, as every prepare-pr script reads its base. A
    local ``main`` in a long-lived clone can sit weeks behind its remote; diffing against
    it sweeps every commit main gained since into the change under proof, and the
    baseline then runs tests the change never touched. A local branch with an ``origin``
    copy is still reachable by its full name, ``refs/heads/<name>``, for a stacked base
    not pushed yet.
    """
    return _base_ref.base_revision(base, lambda args: _git(args, repo).returncode)


# `worktree add --lock --reason` first shipped in this git. An older one writes only
# git's own reason, "added with --lock", so a run it leaves behind is never cleared.
_LOCK_REASON_GIT = (2, 33)
# The lock's reason names the run, so a later run can tell the worktree of a run that
# was killed from one that is still going. A PID names one process only on its own
# host and platform and in its own PID namespace, so the reason carries all three.
_LOCK_OWNER = "kirocrew-prepare-pr prove.py"
_LOCK_REASON_RE = re.compile(re.escape(_LOCK_OWNER) + r" pid=([1-9][0-9]*) at (\S+)")


def _pid_scope() -> Optional[str]:
    """Where this process's PID names one process, or None when that cannot be told.

    The host, the platform and, on Linux, the PID namespace. A Linux process that cannot
    read its own namespace cannot tell a PID in it from one in another, so it names no
    run and judges none.
    """
    namespace = "-"
    if sys.platform == "linux":
        try:
            namespace = os.readlink("/proc/self/ns/pid")
        except OSError:
            return None
    return f"{socket.gethostname()}/{sys.platform}/{namespace}"


def _lock_reason() -> Optional[str]:
    scope = _pid_scope()
    return None if scope is None else f"{_LOCK_OWNER} pid={os.getpid()} at {scope}"


def _git_version(repo: Path) -> tuple[int, int]:
    match = re.search(r"(\d+)\.(\d+)", _git(["version"], repo).stdout)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def _add_locked_worktree(repo: Path, worktree: Path, commit: str) -> subprocess.CompletedProcess:
    """Check *commit* out at *worktree*, locked until the run removes it.

    `git worktree prune` from another checkout of this repository drops every unlocked
    entry whose directory it cannot see, and a process in another sandbox or on another
    mount cannot see this private temp directory. Without the entry every later git call
    in the worktree fails.
    """
    lock = ["--lock"]
    reason = _lock_reason()
    if reason is not None and _git_version(repo) >= _LOCK_REASON_GIT:
        lock += ["--reason", reason]
    return _git(["worktree", "add", "-q", *lock, "--detach", str(worktree), commit], repo)


def _pid_is_gone(pid: int) -> bool:
    """True only when ``platform_compat.pid_liveness`` finds no process with *pid*.

    A PID it cannot signal (another user's, or one too wide for the OS's PID type) reads as
    alive and is never cleared. The helper asks ``OpenProcess`` on Windows, where
    ``os.kill(pid, 0)`` ends the process it names. Run as a bare file with no ``kiro_crew``
    importable, no PID can be proven gone, so nothing is cleared.
    """
    try:
        # Imported here, not at the top: a standalone run has no kiro_crew.
        from kiro_crew import platform_compat
    except ImportError:
        return False
    return platform_compat.pid_liveness(pid) == platform_compat.PID_DEAD


def _clear_killed_runs(repo: Path) -> None:
    """Unlock and remove each proof worktree that a run on this host left when it was killed.

    A run killed before its cleanup leaves its worktree locked, and nothing else ever
    clears a locked entry. Only an entry whose reason this script wrote, in this PID
    scope, naming a PID no process has, is removed: a running proof, a lock someone else
    took and an entry from another host, platform or PID namespace are all left alone.
    """
    scope = _pid_scope()
    if scope is None:
        return
    listing = _git(["worktree", "list", "--porcelain"], repo)
    if listing.returncode != 0:
        return
    # Split on "\n" only: git ends its lines there and prints a path unquoted, so a path
    # can hold any other character splitlines() would break on.
    for record in listing.stdout.split("\n\n"):
        lines = record.split("\n")
        path = next((ln[len("worktree ") :] for ln in lines if ln.startswith("worktree ")), "")
        reason = next((ln[len("locked ") :] for ln in lines if ln.startswith("locked ")), "")
        owner = _LOCK_REASON_RE.fullmatch(reason)
        if not path or owner is None or owner.group(2) != scope:
            continue
        if not _pid_is_gone(int(owner.group(1))):
            continue
        result = _git(["worktree", "unlock", path], repo)
        if result.returncode == 0:
            result = _git(["worktree", "remove", "--force", path], repo)
        if result.returncode:
            detail = result.stderr.strip()
            print(
                f"prove: could not clear the worktree a killed run left at {path}: {detail}",
                file=sys.stderr,
            )
        else:
            print(f"prove: cleared the worktree a killed run left at {path}", file=sys.stderr)


def prove(repo: Path, base: str, per_hunk: bool, commit: str = "HEAD") -> dict:
    """Run the proof on *commit* and return a result record; see module docstring for exits.

    *commit* is diffed against the merge base and checked out in the throwaway
    worktree, so a HEAD that moves during the run changes nothing here.
    """
    _clear_killed_runs(repo)
    base = resolve_base(repo, base)
    # "--" is required: without it a base like "--octopus" is parsed as a git
    # option, merge-base returns HEAD, and the empty diff that follows reports
    # NOTHING_TO_PROVE for a change that has plenty to prove.
    merge_base = _git_ok(["merge-base", "--", base, commit], repo).strip()
    if not merge_base:
        raise EnvironmentError(f"no merge base between {base} and HEAD")

    changed, renamed_from = changed_paths(repo, merge_base, commit)
    prod, tests = classify(changed)

    if not tests:
        if any(is_frontend_test_path(p) for p in changed) and is_frontend_only(changed):
            return {
                "verdict": "FRONTEND_TESTS",
                "exit": EXIT_FRONTEND_TESTS,
                "reason": "the changed tests are frontend tests; prove.py runs Python only",
                "proof_reason": REASON_FRONTEND,
            }
        result = {
            "verdict": "NOTHING_TO_PROVE",
            "exit": EXIT_NOTHING_TO_PROVE,
            "reason": "the change adds or edits no test file",
        }
        if changed and all(is_docs_or_config(p) for p in changed):
            result["proof_reason"] = REASON_DOCS_OR_CONFIG
        return result
    if not prod:
        return {
            "verdict": "NOTHING_TO_PROVE",
            "exit": EXIT_NOTHING_TO_PROVE,
            "reason": "test-only change: no production hunk to revert",
            "proof_reason": REASON_TEST_ONLY,
        }

    stale = dirty_among(prod + tests, repo)
    if stale:
        raise EnvironmentError(
            "uncommitted edits in files under proof; commit or stash them first: "
            + ", ".join(stale)
        )

    # A renamed file's former path goes in the diff too, so git pairs the two as a rename
    # and the revert brings the former path back instead of only deleting the new one.
    paths_of = {p: [p, renamed_from[p]] if p in renamed_from else [p] for p in prod}
    paths_to_revert = [p for path in prod for p in paths_of[path]]
    # `split_hunks` reads each file's path from git's own header lines, unquoting a name
    # with a control character, a double quote or a backslash: git quotes one even under
    # core.quotepath=false. `--binary` puts a binary file's contents in the patch, which
    # `git apply` needs to revert it.
    # The other flags keep the caller's diff settings out of the patch: a color,
    # diff.external, a textconv filter, diff.noprefix and diff.context make a patch
    # `git apply` cannot read, diff.renames=copies one with a copy it cannot reverse,
    # diff.submodule one with non-patch prose, and diff.ignoreSubmodules one that hides
    # a changed gitlink. diff.interHunkContext and diff.renames change how --per-hunk
    # splits the patch. `--literal-pathspecs`: a path holding `[`, `*` or `?` would also
    # match another file, whose hunks would then be reverted as production code.
    patch = _git_ok(
        ["-c", "core.quotepath=false", "--literal-pathspecs", "diff", "--binary"]
        + ["--no-color", "--no-ext-diff"]
        + ["--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", "--unified=3"]
        + [
            "--inter-hunk-context=0",
            "--find-renames",
            "--submodule=short",
            "--ignore-submodules=none",
        ]
        + [merge_base, commit, "--", *paths_to_revert],
        repo,
    )
    if not patch.strip():
        return {
            "verdict": "NOTHING_TO_PROVE",
            "exit": EXIT_NOTHING_TO_PROVE,
            "reason": "production diff is empty",
        }

    # (label, paths, patch): applying the patch in reverse reverts those paths.
    mutations: list[tuple[str, list[str], str]] = (
        [(label, paths_of.get(path, [path]), text) for label, path, text in split_hunks(patch)]
        if per_hunk
        else [("all production hunks", paths_to_revert, patch)]
    )
    if per_hunk and not mutations:
        raise EnvironmentError("could not split the production diff into hunks")

    tmp = Path(tempfile.mkdtemp(prefix="kc-prove-"))
    worktree = tmp / "wt"
    try:
        r = _add_locked_worktree(repo, worktree, commit)
        if r.returncode != 0:
            raise EnvironmentError(f"worktree add failed: {r.stderr.strip()}")

        # Watched in the baseline run, where the tree holds the whole change: a test that
        # reads one of these opens it there, even one that checks it exists first.
        watched = [p for p in prod if needs_no_python_test(p)]
        baseline_report = tmp / "baseline.json"
        baseline = run_pytest(worktree, tests, baseline_report, watched)
        if baseline is None:
            raise ProveTimeout(f"baseline run exceeded {PYTEST_TIMEOUT_SECS}s")
        if baseline != 0:
            raise_unless_a_test_failed(baseline, baseline_report)
            return {
                "verdict": "BASELINE_RED",
                "exit": EXIT_BASELINE_RED,
                "reason": "the changed tests do not pass before mutation, "
                "so a red mutated run cannot be attributed",
                "tests": tests,
            }
        read_by_a_test = set(read_opened(baseline_report))
        test_timeout = mutated_test_timeout(read_secs(baseline_report, "slowest_secs"))
        run_budget = mutated_run_budget(read_secs(baseline_report, "wall_secs"), test_timeout)
        ceiling = run_ceiling(run_budget, test_timeout)

        results: list[dict[str, Any]] = []
        for idx, (label, reverted_paths, mutation) in enumerate(mutations):
            applied = _git_apply(["-R"], mutation, worktree)
            if applied.returncode != 0:
                raise EnvironmentError(f"could not revert {label}: {applied.stderr.strip()}")

            report = tmp / f"mutated-{idx}.json"
            code = run_pytest(
                worktree, tests, report, test_timeout=test_timeout, run_budget=run_budget
            )
            if code is None:
                raise ProveTimeout(f"mutated run exceeded {ceiling}s")

            failures, errors, total = read_outcome(report)
            failed = read_failed_ids(report)
            error_details, error_phases, errors_not_shown = read_error_details(report)
            flaky: list[str] = []
            if failed:
                # A test that passed the baseline and fails once with the bug back may only
                # be flaky on this host. It is named only when it fails again on the same
                # tree. shortcut: one confirming run, so a test flaky enough to fail twice
                # in a row is still named, and a test that catches an intermittent bug
                # must catch it in both runs; add runs if either shows up on a Proof line.
                confirm_report = tmp / f"mutated-{idx}-again.json"
                if (
                    run_pytest(
                        worktree,
                        tests,
                        confirm_report,
                        test_timeout=test_timeout,
                        run_budget=run_budget,
                    )
                    is None
                ):
                    raise ProveTimeout(f"confirming run exceeded {ceiling}s")
                # A test that errors here never reached its assertion, so its revert is
                # judged inconclusive rather than uncaught.
                errors += read_outcome(confirm_report)[1]
                again_details, again_phases, again_not_shown = read_error_details(confirm_report)
                error_details += [d for d in again_details if d not in error_details]
                error_phases += [p for p in again_phases if p not in error_phases]
                # The confirming run repeats the same tests on the same tree, so the
                # details its cap cut are the first run's cut details again.
                errors_not_shown = max(errors_not_shown, again_not_shown)
                failed_again = set(read_failed_ids(confirm_report))
                flaky = [t for t in failed if t not in failed_again]
                failed = [t for t in failed if t in failed_again]
                failures = len(failed)
            needs_no_proof = read_by_a_test.isdisjoint(reverted_paths) and all(
                needs_no_python_test(p) for p in reverted_paths
            )
            if failures:
                outcome = "caught"
            elif errors:
                outcome = "inconclusive"
            elif needs_no_proof:
                outcome = "unprovable"
            else:
                outcome = "uncaught"
            results.append(
                {
                    "hunk": label,
                    "outcome": outcome,
                    "failures": failures,
                    "errors": errors,
                    "tests_run": total,
                    "failed": failed,
                    "flaky": flaky,
                    "error_details": error_details,
                    "error_phases": error_phases,
                    "errors_not_shown": errors_not_shown,
                }
            )

            # Re-apply so each hunk is measured against the unmutated tree.
            forward = _git_apply([], mutation, worktree)
            if forward.returncode != 0:
                raise EnvironmentError(
                    f"could not restore {label} in the worktree: {forward.stderr.strip()}"
                )

        uncaught = [r for r in results if r["outcome"] == "uncaught"]
        inconclusive = [r for r in results if r["outcome"] == "inconclusive"]
        caught = [r for r in results if r["outcome"] == "caught"]
        if uncaught:
            verdict, code = "NOT_PROVEN", EXIT_NOT_PROVEN
            reason = "the tests still pass with the bug reintroduced"
        elif inconclusive:
            verdict, code = "INCONCLUSIVE", EXIT_INCONCLUSIVE
            reason = inconclusive_reason(inconclusive)
        elif not caught:
            verdict, code = "NOTHING_TO_PROVE", EXIT_NOTHING_TO_PROVE
            reason = "test-only change: no test reads the prose, frontend tests or media it changes"
        else:
            verdict, code = "PROVEN", EXIT_PROVEN
            reason = "an assertion failed with the bug reintroduced"
        named: list[str] = []
        for row in results:
            for test_id in row.get("failed", []):
                if test_id not in named:
                    named.append(test_id)
        result = {
            "verdict": verdict,
            "exit": code,
            "reason": reason,
            "tests": tests,
            "named": named,
            "results": results,
        }
        if verdict == "NOTHING_TO_PROVE":
            result["proof_reason"] = REASON_TEST_ONLY
        return result
    finally:
        # Unlocked first: `worktree remove` refuses a locked worktree.
        _git(["worktree", "unlock", str(worktree)], repo)
        _git(["worktree", "remove", "--force", str(worktree)], repo)
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--base",
        default=DEFAULT_BASE,
        help="base to diff against; a branch name reads its origin copy when there is one "
        "and origin/<name> always does, as in the other prepare-pr scripts; "
        f"refs/heads/<name> names the local branch (default: {DEFAULT_BASE})",
    )
    ap.add_argument(
        "--per-hunk",
        action="store_true",
        help="revert one production change at a time (a hunk, rename or mode change) "
        "and name the uncaught ones",
    )
    args = ap.parse_args()

    if not _tool_argv.which("git"):
        print("prove: git not found on PATH", file=sys.stderr)
        return EXIT_ENV

    repo_root = _git(["rev-parse", "--show-toplevel"], Path.cwd())
    if repo_root.returncode != 0:
        print("prove: not inside a git repository", file=sys.stderr)
        return EXIT_ENV
    repo = Path(repo_root.stdout.strip())

    try:
        commit, tree = pin_commit(repo)
        result = prove(repo, args.base, args.per_hunk, commit)
    except ProveTimeout as exc:
        print(f"prove: {exc}", file=sys.stderr)
        result = {
            "verdict": "TIMED_OUT",
            "exit": EXIT_ENV,
            "reason": str(exc),
            "proof_reason": REASON_TIMED_OUT,
        }
    except EnvironmentError as exc:
        print(f"prove: {exc}", file=sys.stderr)
        return EXIT_ENV

    print(f"{result['verdict']}: {result['reason']}")
    for row in result.get("results", []):
        if row["outcome"] != "caught":
            print(f"  {row['outcome']}: {row['hunk']}")
        if row["outcome"] == "inconclusive":
            for detail in row.get("error_details", []):
                print(f"    {detail['when']} error in {detail['test']}: {detail['error']}")
            if row.get("errors_not_shown"):
                print(f"    {row['errors_not_shown']} more errors not shown")
        for test_id in row.get("flaky", []):
            print(f"  not named, failed only one of two runs with the bug back: {test_id}")
    line = proof_line(result, commit)
    write_record(repo, result, line, commit, tree)
    if line:
        print(line)
    return int(result["exit"])


if __name__ == "__main__":
    sys.exit(main())
