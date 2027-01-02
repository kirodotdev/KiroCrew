"""The temp-directory floor: how the run names its temp roots, where ``tempfile``
points, and the reports of what a run left behind, in the temp root and in the checkout.

Part of the rootdir ``conftest.py``'s host-mutation floor. That file loads this module by
path and binds the names it needs, so pytest registers every fixture and hook here as
the rootdir conftest's own; see "the floor's own modules" there. Module-level imports
are stdlib, pytest and the floor parts loaded before this one, and nothing here imports
``conftest``: the name is ambiguous, and an in-package app suite runs with ``test/`` off
``sys.path``.
"""

from __future__ import annotations

import bisect
import contextlib
import os
import pathlib
import posixpath
import shutil
import subprocess
import sys
import tempfile
import threading
import warnings
from collections.abc import Callable, Iterator, Mapping, Sequence
from stat import S_ISDIR
from time import gmtime, strftime
from typing import NamedTuple

import pytest
from conftest_floor_home import _managed_root_over, _tmp_root_prefix_for_run

#: A short, path-shaped temp prefix for Darwin. macOS resolves the per-user temp dir to
#: ``/var/folders/<2 chars>/<30 random chars>/T``, which is both LONG and free of any
#: character outside ``[A-Za-z0-9/]`` -- and two limits the suite has nothing to do with
#: fall straight out of that:
#:
#: * ``sun_path`` for an AF_UNIX socket is 104 bytes on Darwin (108 on Linux), so a
#:   socket under a pytest temp dir cannot be bound at all: ``OSError: AF_UNIX path too
#:   long`` is raised before the behaviour under test runs.
#: * ``security._BARE_SECRET_RUN_RE`` matches a >=40-character run of ``[A-Za-z0-9+/]``,
#:   and ``/`` is IN that class, so a temp path is ONE contiguous run. The 30-character
#:   random segment carries that run over the 4.3-bits/char entropy floor whose whole
#:   job is to keep file paths out, so any temp path echoed through a redactor comes
#:   back ``[REDACTED: credential]`` and the assertion sees a mangled path.
#:
#: Both are properties of the HOST's temp prefix rather than of the code under test:
#: these same tests pass on Linux and in CI, where ``gettempdir()`` is ``/tmp``. Giving
#: macOS the prefix Linux already has is the smallest change that removes both, and it
#: removes them for every test at once instead of teaching each one about a platform
#: limit it is not about.
#:
#: The posture does not change. ``/tmp`` is world-writable with a sticky bit on Linux
#: too, pytest still builds its per-user ``pytest-of-<user>`` tree inside it, and this
#: file's own temp root is still ``mkdtemp``-created with O_EXCL and mode 0700 -- see
#: :func:`_create_tmp_root` for why that is what makes a shared parent safe.
_SHORT_TMP_BASE = "/tmp"


def _prefer_short_tmp_base() -> None:
    """Point this run's temp base somewhere short AND outside every managed data home.

    Called from ``pytest_configure``, which is early enough: pytest resolves its
    ``basetemp`` lazily from ``tempfile.gettempdir()`` on the first ``mktemp`` /
    ``getbasetemp()``, and that cannot happen before a fixture runs. Both the module
    global and the env vars are set, because ``gettempdir()`` MEMOISES into
    ``tempfile.tempdir`` and a spawned child reads the env instead.

    :func:`_short_tmp_base_target` decides where, for two reasons:

    * **Darwin**, always, for the ``AF_UNIX`` ``sun_path`` and redaction path-length
      limits on :data:`_SHORT_TMP_BASE` described above.
    * **Any platform** whose base resolves UNDER a managed data home. A Kiro Crew agent
      sets ``TMPDIR`` to its session scratch under ``~/.kiro/crew/scratch``, so pytest's
      ``tmp_path`` -- the directory a member test hands a crew member as its project
      ``cwd`` -- lands inside ``~/.kiro/crew``. ``member_essential_context`` refuses a
      project workspace under a managed root (that is where managed memory lives), so
      such a member test fails for an agent run and passes in CI, which uses ``/tmp``.
      Moving the base out of every managed root puts ``tmp_path`` where CI's already is.
      This leaves that product guard untouched; it only keeps the suite's own temp base
      off the roots the guard protects. Trade-off: a relocated base sits under the
      platform temp root, not the agent's gateway-reclaimed scratch, so a run killed
      before teardown leaves its root for the platform's own temp cleanup, the same place
      CI already relies on.
    """
    target = _short_tmp_base_target()
    if target is None:
        return
    tempfile.tempdir = target
    for name in _TMP_ENV_VARS:
        os.environ[name] = target


def _short_tmp_base_target() -> "str | None":
    """Where :func:`_prefer_short_tmp_base` should point the base, or ``None`` to leave it.

    Darwin takes :data:`_SHORT_TMP_BASE` unconditionally, as before. Otherwise the base is
    left alone UNLESS it resolves under a managed data home, in which case it moves to
    :data:`_SHORT_TMP_BASE` when that is itself outside every managed root.

    Keyed on :func:`_managed_root_over`, the raw data-home containment, NOT
    :func:`_overlaps_a_real_data_home`, which exempts this run's own scratch -- exactly
    the base that has to move here.

    shortcut: ``/tmp`` is the only neutral base, so a run whose base is under a managed
    root on a host without ``/tmp`` (Windows) is left where it is. No such run exists
    today -- CI and dev use ``/tmp`` or a runner temp outside the data home, and the agent
    case this fixes is Linux. Add a platform-default fallback here if a Windows agent ever
    points ``TMPDIR`` under the data home.
    """
    if sys.platform == "darwin" and os.path.isdir(_SHORT_TMP_BASE):
        return _SHORT_TMP_BASE
    if (
        _managed_root_over(pathlib.Path(tempfile.gettempdir())) is not None
        and os.path.isdir(_SHORT_TMP_BASE)
        and _managed_root_over(pathlib.Path(_SHORT_TMP_BASE)) is None
    ):
        return _SHORT_TMP_BASE
    return None


# ``_TMP_ROOT_PREFIX`` and ``_tmp_root_prefix_for_run`` are defined in
# ``conftest_floor_home``, beside the import-time data-home floor, rather than here
# beside their main consumer, because ``_create_host_home_floor`` calls the helper when
# that part is loaded -- before this one is -- to name the floor after the run that made
# it. Everything else about the run's temp naming is in this module.


def _create_tmp_root(parent: pathlib.Path) -> pathlib.Path:
    """Create this run's temp root under *parent*, atomically and unguessably.

    ``mkdtemp`` rather than ``mkdir(exist_ok=True)`` on a name derived from the pid, and
    the difference is a local privilege boundary rather than a style choice. The platform
    temp root is world-writable with a sticky bit on POSIX, and a pid-derived name is
    PREDICTABLE -- so another local account can pre-create that exact name as a SYMLINK to
    a directory it controls. ``mkdir(..., exist_ok=True)`` succeeds against a
    symlink-to-directory, the session redirect then follows it, and every temp write in
    the run -- including whatever secrets a test fixture fabricates -- lands somewhere the
    other account chose and can read.

    ``mkdtemp`` closes that in three ways at once: it appends a random component, so the
    name cannot be guessed ahead of time; it creates with ``O_EXCL``, so it fails rather
    than adopting anything that already exists; and it sets mode ``0o700``, so the
    directory is unreadable to other accounts once made. It also makes the name
    UNPREDICTABLE to this suite, which is what lets the invariant below hold: a run can
    only ever name the root it created itself.

    The pid stays in the name for a human reading a stray directory, not for machinery:
    nothing parses it. See :func:`_isolate_tempfile_base` for why this run never touches a
    root it did not create.
    """
    return pathlib.Path(tempfile.mkdtemp(prefix=_tmp_root_prefix_for_run(), dir=parent))


#: Env var carrying this run's SHORT temp root, so xdist workers reuse the controller's.
_SHORT_TMP_ROOT_ENV = "KIROCREW_TEST_SHORT_TMP_ROOT"


#: Env vars ``tempfile`` consults, so a CHILD process inherits the redirect too.
#: A test that spawns a helper which writes to its temp dir would otherwise put
#: that file in the real ``/tmp``, where nothing prunes it. The last name is ours, not
#: ``tempfile``'s: macOS has a per-user temp folder no variable moves, and the session
#: cleanup loop deletes expired screenshots there (``computer_use.spool``).
_TMP_ENV_VARS = ("TMPDIR", "TEMP", "TMP", "KIROCREW_HARNESS_USER_TEMP")

#: Opt-in diagnostic: give every test its OWN temp base, named after the test.
#:
#: Off by default because a directory per test is precisely the per-test cost the
#: suite's fixture audit exists to avoid (paid ~26.5k times). It is the escape hatch
#: for the one question the session-scoped ``_isolate_tempfile_base`` cannot answer: a single stray
#: directory in a 26k-test run names no culprit. Re-run the suspect subset with
#: ``KIROCREW_TMP_PER_TEST=1`` and the residue's parent directory IS the test id.
_TMP_PER_TEST_ENV = "KIROCREW_TMP_PER_TEST"

#: Whether this run is in that mode, read ONCE at conftest import.
#:
#: Read here rather than per test because it decides whether the per-test fixture below
#: is DEFINED at all, and an autouse fixture that exists costs whether or not its body
#: does anything: its name joins the fixture closure of every collected item (~106 bytes
#: each, so ~5.8 MiB per xdist worker retained for the whole session) and the fixture
#: protocol sets it up once per test (~50us, ~3 CPU-seconds across a full run). A
#: whole-run operator switch is the right thing to read once: each xdist worker is a
#: fresh process that inherits the environment, so the answer cannot differ between the
#: registration decision and the teardown that reads it.
_TMP_PER_TEST = bool(os.environ.get(_TMP_PER_TEST_ENV))

#: Names under the run's temp base that are NOT this suite's residue.
#:
#: Each entry is something OTHER than a test creating a directory it forgot to remove,
#: which is the only thing this guard is about. Measured from CI, where the surfaces this
#: developer host cannot reach are exercised:
#:
#: * ``pytest-of-`` -- a NESTED pytest's own ``basetemp`` tree. Several tests spawn one,
#:   and it resolves ``gettempdir()`` after the redirect has taken effect, so it computes
#:   its basetemp inside ours. A child runner's bookkeeping, with its own retention.
#: * ``kirocrew-computer-shots`` -- the computer-use screenshot spool, which production
#:   deliberately keeps under ``tempfile.gettempdir()`` as a persistent ring buffer
#:   (pinned by ``test_computer_use_capture.py``). Long-lived BY DESIGN, so its presence
#:   is the feature working, not a test leaking.
#: * ``playwright-`` / ``playwright_<browser>dev_profile-`` / ``.org.chromium.`` -- created
#:   by the browser and its driver, which inherit the redirected ``TMPDIR`` like any other
#:   child. Third-party scratch this suite does not own and cannot register cleanup for.
#:   The ``dev_profile-`` forms are the driver's per-launch browser profile, which the
#:   driver removes when the browser exits and so stays behind when that child is killed
#:   instead. Only the three exact profile names are allowed, so any other
#:   ``playwright_`` entry is still reported.
_TMP_RESIDUE_ALLOWED_PREFIXES: tuple[str, ...] = (
    "pytest-of-",
    "kirocrew-computer-shots",
    "playwright-",
    "playwright_chromiumdev_profile-",
    "playwright_firefoxdev_profile-",
    "playwright_webkitdev_profile-",
    ".org.chromium.",
)

#: Make temp residue FAIL the run rather than warn.
#:
#: The residue is removed and REPORTED either way; this decides only whether the report
#: fails the run. CI's ``Backend Tests*`` jobs in ``ci.yml`` set it, so a test that leaves
#: residue fails the shard it runs in. A local run warns by default, because a developer
#: host has its own tools writing under the redirected ``TMPDIR`` that CI does not have;
#: set it yourself to hold a local run to the CI rule.
_TMP_RESIDUE_STRICT_ENV = "KIROCREW_TMP_RESIDUE_STRICT"


def _redirect_tempfile_base(base: pathlib.Path) -> None:
    """Point ``tempfile`` AND every child process at *base*.

    ``tempfile.tempdir`` is the module global ``gettempdir()`` memoises into, so
    assigning it directly is what covers code already holding a reference to the
    module; the env vars are what cover a child process, which re-derives its own.
    Both are needed: patching only the global leaves subprocess writes in the real
    temp dir, and setting only the env vars is a no-op for a process that already
    resolved ``gettempdir()`` once.

    All three names are set because the platforms disagree on which one is real:
    ``TMPDIR`` is the POSIX spelling and ``TEMP``/``TMP`` are what Windows and the
    tools spawned there read. Setting a name the running platform ignores is inert,
    so there is no need to branch.
    """
    base.mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(base)
    for name in _TMP_ENV_VARS:
        os.environ[name] = str(base)


def _remove_tree(path: pathlib.Path) -> bool:
    """Delete *path*, defeating Windows read-only files. True when it is gone.

    ``shutil.rmtree(..., ignore_errors=True)`` is the reflexive spelling and it is the
    WRONG one here: on Windows a mode-444 file cannot be unlinked, a git checkout is
    full of them (loose objects are written read-only), and ``ignore_errors`` swallows
    every such failure so the caller reports success over a tree still on disk. Five
    test modules combine a bare ``mkdtemp()`` with a real ``git`` spawn, so that is not
    hypothetical. ``platform_compat.rmtree_force`` clears the attribute and retries, and
    returns a filesystem-derived boolean rather than the hook's opinion.
    """
    try:
        from kiro_crew import platform_compat as _pc
    except ImportError:  # pragma: no cover - partial checkout
        shutil.rmtree(path, ignore_errors=True)
        return not path.exists()
    return _pc.rmtree_force(path)


#: What removing a directory tree reads off ``os`` and ``os.path`` at call time, each with
#: the function bound while this file loads, before any test can replace one.
_TREE_REMOVAL_CALLS = tuple(
    (module, name, getattr(module, name))
    for module, names in (
        (os, "close fsdecode fstat lstat open rmdir scandir unlink walk"),
        (os.path, "islink join samestat"),
    )
    for name in names.split()
)


@contextlib.contextmanager
def _real_tree_removal_calls() -> Iterator[None]:
    """Hold the interpreter's own :data:`_TREE_REMOVAL_CALLS`, then put back what was there."""
    stand_ins = [
        (module, name, real, getattr(module, name))
        for module, name, real in _TREE_REMOVAL_CALLS
        if getattr(module, name) is not real
    ]
    for module, name, real, _stand_in in stand_ins:
        setattr(module, name, real)
    try:
        yield
    finally:
        for module, name, _real, stand_in in stand_ins:
            setattr(module, name, stand_in)


def _delete_tmp_path_with_the_real_calls() -> None:
    """Have pytest delete a test's ``tmp_path`` through the interpreter's own file functions.

    pytest deletes a passing test's ``tmp_path`` in that fixture's teardown, and a
    ``monkeypatch`` built earlier is undone later. ``test/conftest.py`` builds it before
    every other fixture (``_a_shared_monkeypatch_first``), so there a test's stand-in for
    ``os.fstat`` or ``os.open`` always holds during the deletion. One that raises becomes a
    teardown error on an interpreter whose ``shutil.rmtree`` calls it outside its error
    handling (Python 3.12.3, which Ubuntu 24.04 ships). On any other the directory stays
    behind without a word, because pytest passes ``ignore_errors``.

    The stand-ins are put back after the deletion: one a module-scoped fixture installed
    must still hold for the next test.
    """
    import _pytest.tmpdir

    remove = getattr(_pytest.tmpdir, "rmtree", None)
    if getattr(remove, "with_the_real_calls", False):
        return  # already installed (pytest_configure re-entered in-process)
    if remove is None:
        # The name is private to pytest, so a version that moved it costs the protection
        # and a warning, never the run.
        warnings.warn(
            "tmp_path is deleted through whatever a test left on os: a private seam moved "
            "(_pytest.tmpdir.rmtree)",
            RuntimeWarning,
            stacklevel=2,
        )
        return

    def rmtree(path, ignore_errors: bool = False) -> None:
        with _real_tree_removal_calls():
            remove(path, ignore_errors=ignore_errors)

    rmtree.with_the_real_calls = True
    _pytest.tmpdir.rmtree = rmtree


def _stop_git_discovery_above_the_temp_roots(base, tmp_path_factory) -> None:
    """Fence git's repository discovery at this run's temp roots.

    A test that builds "a directory that is not a repository" under ``tmp_path`` is
    asserting a property of the HOST unless something bounds git's upward walk: when the
    temp root sits inside a checkout -- an operator with ``TMPDIR=./tmp``, a harness that
    pins its scratch under the worktree -- ``git rev-parse`` climbs out of ``tmp_path`` and
    answers about the enclosing repository instead. One sweep measured 66 tests
    failing exactly that way across two clusters, and the shape is worse in a LINKED
    worktree, where the ``.git`` the walk finds is a FILE and a marker-based probe declines
    before the arm under test ever runs.

    ``GIT_CEILING_DIRECTORIES`` is git's own seam for this and is read by every ``git``
    child the suite spawns, so one write here covers the production helpers a test cannot
    reach. Per-site fixtures still exist and are still correct -- they document intent, and
    they cover the walks this cannot fence (an ``install.sh`` marker search, a nested pytest
    session's ``rootdir``) -- but this is what keeps the NEXT test from inheriting the
    checkout by default. Absolute, symlink-resolved paths: git ignores a ceiling entry that
    is not both.
    """
    entries: list[str] = []
    for candidate in (base, tmp_path_factory.getbasetemp(), os.environ.get(_SHORT_TMP_ROOT_ENV)):
        if not candidate:
            continue
        try:
            resolved = os.path.realpath(str(candidate))
        except OSError:  # pragma: no cover - unreadable temp root
            continue
        if resolved not in entries:
            entries.append(resolved)
    existing = os.environ.get("GIT_CEILING_DIRECTORIES")
    if existing:
        entries.append(existing)
    if entries:
        os.environ["GIT_CEILING_DIRECTORIES"] = os.pathsep.join(entries)  # flake-ok: run-wide fence


def _tmp_residue(base: pathlib.Path, *, per_test: bool) -> list[str]:
    """Names left under *base*, excluding what is not a leak.

    In per-test mode the immediate children are the per-test bases the fixture itself
    created, so the scan descends one level and reports ``<test id>/<name>``. Without
    that, every test in the run would be reported as its own leak and the mode would
    answer nothing. The allow-list is applied to the LEAF in that mode: the by-design
    entries it names (the screenshot spool, a nested basetemp) land inside the per-test
    base, so matching only the base's name would report every one of them as a leak
    of the test that happened to reach the feature.
    """
    try:
        children = sorted(base.iterdir())
    except OSError:
        return []
    residue: list[str] = []
    for child in children:
        if child.name.startswith(_TMP_RESIDUE_ALLOWED_PREFIXES):
            continue
        if not per_test:
            residue.append(child.name)
            continue
        try:
            residue.extend(
                f"{child.name}/{leaf.name}"
                for leaf in sorted(child.iterdir())
                if not leaf.name.startswith(_TMP_RESIDUE_ALLOWED_PREFIXES)
            )
        except OSError:
            continue
    return residue


#: The session temp base ``_isolate_tempfile_base`` owns while it is live, else "". One
#: slot in a list, so the root conftest's fixture sets the value this module's hook reads.
_TMP_CREATOR_BASE: list[str] = [""]

#: Entry name directly under that base -> (nodeid of the test running or last run when
#: ``tempfile`` made it, whether that test was still running, the creating thread's name
#: when it was not the main thread). The thread matters because a thread one test left
#: running can create during a LATER test, which the nodeid alone would blame. Bounded so
#: a suite that makes many bare temp dirs cannot grow it without limit.
_TMP_CREATORS: dict[str, tuple[str, bool, str]] = {}
_TMP_CREATORS_CAP = 200_000

#: The same record for an entry ``tempfile`` made under any OTHER folder, plus that folder.
#: A residue name found here was made in this worker through another spelling of the base
#: (an extended-length ``\\?\`` prefix, an 8.3 short name), which the exact match misses.
#: Its own, smaller cap, so ``dir=`` calls elsewhere never use up the base's budget.
_TMP_ELSEWHERE: dict[str, tuple[str, bool, str, str]] = {}
_TMP_ELSEWHERE_CAP = 50_000

#: Set once a record above was full and a call went unrecorded, so the report does not
#: read a missing record as proof that a child process made the entry.
_TMP_RECORD_FULL: list[bool] = [False]

#: (wall-clock start, nodeid) of each test this worker ran, in run order. A residue entry
#: no ``tempfile`` call here made -- a child process made it -- is placed in this timeline
#: by its creation time, which names the test that was running when it appeared.
_TMP_TEST_STARTS: list[tuple[float, str]] = []


def _note_tmp_creator(args: tuple, nodeid: str, active: bool) -> None:
    """Record which test ``tempfile`` was serving when it made an entry.

    The residue report runs at SESSION teardown, so on its own it can only name the last
    test a worker ran -- almost never the culprit -- and the per-test mode that does name
    it changes timing enough that a leak which shows on one CI run in three never shows
    under it. This answers the same question in the run that leaks, at the cost of a dict
    entry per bare temp entry. Any thread counts, which is the point: an entry made after
    its test finished names a thread or callback that test left running. Never raises:
    an exception from an audit hook aborts the call it watches.
    """
    try:
        base = _TMP_CREATOR_BASE[0]
        if not base:
            return
        head, name = os.path.split(args[0])
        if head == base:
            record: dict = _TMP_CREATORS
            cap = _TMP_CREATORS_CAP
        else:
            record, cap = _TMP_ELSEWHERE, _TMP_ELSEWHERE_CAP
        if len(record) >= cap:
            _TMP_RECORD_FULL[0] = True
            return
        thread = threading.current_thread()
        found = (nodeid, active, "" if thread is threading.main_thread() else thread.name)
        record[name] = found if record is _TMP_CREATORS else (*found, sys.intern(head))
    except Exception:  # noqa: BLE001 - an audit hook must never break the call it watches
        return


def _note_test_start(nodeid: str, started: float) -> None:
    """Add a test, started at wall-clock *started*, to this worker's timeline.

    The caller reads the clock, so a test that patches the root conftest's ``time``
    steers this too. Per-test mode reads no timeline.
    """
    if not _TMP_PER_TEST and len(_TMP_TEST_STARTS) < _TMP_CREATORS_CAP:
        _TMP_TEST_STARTS.append((started, nodeid))


def _tmp_births(
    base: pathlib.Path, names: Sequence[str], starts: Sequence[tuple[float, str]]
) -> dict[str, str]:
    """When each of *names* under *base* appeared, and which test had started last then.

    Read before the base is removed, and it resets :data:`_TMP_RECORD_FULL` for the next
    session. Windows and macOS report the creation time. Linux reports only the inode
    change time, which moves whenever the entry's contents change, so it is labelled
    ``last changed`` there and may name a later test.
    """
    full, _TMP_RECORD_FULL[0] = _TMP_RECORD_FULL[0], False
    times = [when for when, _nodeid in starts]
    births = {}
    for name in names:
        try:
            info = os.lstat(base / name)
            born = getattr(info, "st_birthtime", None)
            label = "created"
            if born is None:
                born, label = info.st_ctime, "created" if os.name == "nt" else "last changed"
            stamp = strftime("%Y-%m-%dT%H:%M:%SZ", gmtime(born))
        except (OSError, OverflowError, ValueError):
            continue
        index = bisect.bisect_right(times, born) - 1
        when = f"while or after {starts[index][1]} ran" if index >= 0 else "before the first test"
        births[name] = f"{label} {stamp}, {when}" + (
            "; the creator record was full, so a worker call may have made it" if full else ""
        )
    return births


def _tmp_creator_note(
    name: str,
    creators: dict[str, tuple[str, bool, str]],
    elsewhere: Mapping[str, tuple[str, bool, str, str]] | None = None,
    births: Mapping[str, str] | None = None,
) -> str:
    """Who made *name*, from what ``_note_tmp_creator`` saw in this worker."""
    found = creators.get(name)
    if found is None:
        other = (elsewhere or {}).get(name)
        if other is not None:
            return (
                f"{_tmp_creator_note(name, {name: other[:3]})}, through another "
                f"spelling of this base: {other[3]}"
            )
        note = "not made by tempfile in this worker: a child process, or a direct mkdir/open"
        born = (births or {}).get(name)
        return f"{note}; {born}" if born else note
    nodeid, during, thread_name = found
    on_thread = f" on thread {thread_name!r}" if thread_name else ""
    if not nodeid:
        return (
            f"made by tempfile{on_thread} before the first test "
            "(collection or a session fixture)"
        )
    if during:
        return f"made by tempfile{on_thread} during {nodeid}"
    return (
        f"made by tempfile{on_thread} after {nodeid} finished: "
        "a thread or callback it left running"
    )


def _tmp_residue_report(
    base: pathlib.Path,
    leaked: list[str],
    *,
    per_test: bool,
    creators: dict[str, tuple[str, bool, str]] | None = None,
    elsewhere: Mapping[str, tuple[str, bool, str, str]] | None = None,
    births: Mapping[str, str] | None = None,
) -> str:
    """The message naming what the run left behind, and how to find its owner.

    *creators* is what the audit hook recorded for this run's base, *elsewhere* what it
    recorded under other folders, and *births* what :func:`_tmp_births` read. Per-test
    mode gives each test its own base, so the hook records nothing there and the name
    alone answers.
    """
    shown = leaked[:20]
    if creators is not None and not per_test:
        lines = "".join(
            f"    {name}  <- {_tmp_creator_note(name, creators, elsewhere, births)}\n"
            for name in shown
        )
    else:
        lines = "".join(f"    {name}\n" for name in shown)
    more = f"    ... and {len(leaked) - len(shown)} more\n" if len(leaked) > len(shown) else ""
    hint = (
        "Each name above is a test id, so the leak is in that test."
        if per_test
        else f"Re-run the suspect subset with {_TMP_PER_TEST_ENV}=1 and each residue "
        f"name becomes the id of the test that leaked it."
    )
    return (
        f"{len(leaked)} temporary entr{'y' if len(leaked) == 1 else 'ies'} outlived "
        f"this run under {base}:\n"
        + lines
        + more
        + "\nThis is reported at session teardown, so it is attributed to the last "
        "test this worker ran -- that test is almost certainly NOT the culprit.\n"
        "A test must register the destruction of anything it creates in the SAME "
        "scope. Use pytest's tmp_path, or pair every tempfile.mkdtemp() with "
        "self.addCleanup(shutil.rmtree, path, ignore_errors=True) on the line "
        "after it -- NOT an rmtree in tearDown, which unittest skips entirely when "
        "setUp raises.\n" + hint
    )


#: Name prefixes the TEST RUNNER owns, exempt regardless of what git says.
#:
#: These are created by pytest and coverage, not by a test, so they are outside
#: what this guard is looking for. They are also all declared in `.gitignore`
#: (`/.pytest_cache`, `/.coverage`, `/.coverage.*`, `/.cache`), so on a host where
#: `git check-ignore` classifies them this list changes nothing. It exists because
#: that classification proved platform-dependent: MEASURED, the same
#: `.pytest_cache` at the same commit reports ignored on Linux and NOT ignored on
#: the Windows runner, which fired this guard on three shards where every test
#: passed. Matched by prefix rather than exact name because coverage writes
#: per-process files (`.coverage.<host>.<pid>.<rand>`).
_ROOT_RESIDUE_ALLOWED_PREFIXES: tuple[str, ...] = (".pytest_cache", ".coverage", ".cache")


def _runner_owned(name: str) -> bool:
    """Whether *name* is test-runner scratch rather than something a test wrote."""
    return name.startswith(_ROOT_RESIDUE_ALLOWED_PREFIXES)


#: How many leaves the repository root residue report lists under each new entry.
_ROOT_RESIDUE_LEAVES_SHOWN = 10


def _root_residue_leaves(entry: pathlib.Path) -> list[str]:
    """Up to ten leaves of a repository-root residue *entry*, each with its UTC mtime.

    The entry's name rarely says who wrote it, and a leaf usually does: a ``tmp_path``
    mirrored under the entry carries the test's own directory name, and the time places
    the write in the job log. A leaf is a file, or a folder with nothing in it.
    """
    leaves = [str(entry)]
    if entry.is_dir() and not entry.is_symlink():
        leaves = []
        for folder, subfolders, files in os.walk(entry):
            subfolders.sort()
            leaves += [os.path.join(folder, name) for name in sorted(files)]
            if not subfolders and not files:
                leaves.append(folder)
            if len(leaves) >= _ROOT_RESIDUE_LEAVES_SHOWN:
                break
    shown = []
    for leaf in leaves[:_ROOT_RESIDUE_LEAVES_SHOWN]:
        try:
            when = strftime("%Y-%m-%dT%H:%M:%SZ", gmtime(os.lstat(leaf).st_mtime))
        except OSError:
            when = "gone"
        shown.append(f"{os.path.relpath(leaf, entry.parent)}  {when}")
    return shown


#: The variables that point git at another repository or index, or let it search further
#: for one: the location set ``kiro_crew.platform.update_governance`` strips before it runs
#: git against a checkout it found, less ``GIT_CEILING_DIRECTORIES``. A ceiling only stops
#: git's upward search, and git always looks in the folder it was started in, so keeping it
#: never moves git off a checkout's own ``.git``; the floor's ``_git_vars_to_strip`` keeps it
#: for the same reason. A test keeps the two sets in step; spelled out because importing
#: ``kiro_crew`` here would load it before collection.
_GIT_RETARGETING_VARS = frozenset(
    {
        "GIT_DIR",
        "GIT_COMMON_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_NAMESPACE",
    }
)

#: The git program and the environment every git call of the checkout guard runs with.
_CheckoutGit = tuple[str, dict[str, str]]

#: :func:`_checkout_fingerprint`: ``(st_mode, st_size, st_mtime_ns)`` of what is at a path.
_Fingerprint = tuple[int, int, int]

#: One path as ``git status`` lists it: its two-letter status code, and the fingerprint of
#: what is on disk there, or ``None`` when nothing is.
_CheckoutEntry = tuple[str, _Fingerprint | None]

#: The arguments of every ``git status`` the checkout guard runs (:func:`_checkout_status`).
_CHECKOUT_STATUS_ARGS = (
    "--no-optional-locks",
    "status",
    "--porcelain",
    "-z",
    "--untracked-files=all",
    "--no-renames",
)

#: The files of the repository's ``info`` folder that change what git does in the checkout:
#: which files it ignores, how it reads their content, which ones it checks out.
_CHECKOUT_INFO_FILES = ("info/exclude", "info/attributes", "info/sparse-checkout")

#: How many changed paths the checkout report names before it gives the rest as a count.
_CHECKOUT_CHANGES_SHOWN = 20

#: Plain words for the changes a test makes most, keyed by the status git gives at the end.
_CHECKOUT_CHANGE_WORDS = {"??": "a new file", " M": "modified", " D": "deleted"}


#: How many commits the checkout report lists under a HEAD that moved.
_CHECKOUT_COMMITS_SHOWN = 10

#: The config scopes that belong to the checkout's own repository, as ``--show-scope`` names
#: them; the global, system and command scopes are the developer's and the environment's.
_CHECKOUT_CONFIG_SCOPES = (b"local", b"worktree")

#: Local config keys left out of the comparison: every linked worktree of the repository
#: shares its local config, and ``git worktree add -b`` or ``git push -u`` in another of them
#: writes ``branch.<name>.*`` there while this run goes on.
_CHECKOUT_CONFIG_SHARED_PREFIX = b"branch."


class _CheckoutRepository(NamedTuple):
    """What a commit, a checkout, a reset or a config or hook write changes, and ``git
    status`` cannot see: each status compares the work tree with the HEAD of its moment."""

    #: The commit HEAD names.
    head: str
    #: ``refs/heads/<name>`` for the checked-out branch, ``HEAD`` when HEAD is detached.
    branch: str
    #: Every local and per-worktree config value, by key, except the shared branch keys.
    config: dict[str, tuple[str, ...]]
    #: The hooks folder as git gives it: ``core.hooksPath`` when set.
    hooks: str
    #: Each hook and each of :data:`_CHECKOUT_INFO_FILES`, by the path git gives joined
    #: with ``/`` on every platform, with its fingerprint.
    files: dict[str, _Fingerprint | None]


class _GitRefused(NamedTuple):
    """A git that started, read what it was asked to, and exited with an error."""

    #: Its exit code.
    code: int
    #: The first line it wrote to stderr.
    said: str


class _CheckoutStart(NamedTuple):
    """What the checkout guard fixes when the controller's session starts."""

    #: :func:`_checkout_git`'s program and environment, which every later git call uses.
    git: _CheckoutGit
    #: The :func:`_checkout_status` snapshot, ``None`` when git could not answer.
    status: dict[str, _CheckoutEntry] | None
    #: :func:`_temp_inside`: the run's temp dir as a ``git status`` path, or ``None``.
    temp: str | None
    #: The :func:`_checkout_repository` snapshot, ``None`` when git could not answer.
    repository: _CheckoutRepository | None
    #: :func:`_dot_git`: which ``.git`` the checkout has, so that one the run replaced or
    #: removed is reported whether or not git can still read the checkout at the end.
    dot_git: tuple[int, ...] | None


def _checkout_start(root: pathlib.Path, environ: Mapping[str, str]) -> _CheckoutStart:
    """The git, the first snapshots, the temp dir and ``.git``, all read at session start."""
    git = _checkout_git(environ)
    status = _checkout_status(root, git)
    repository = None if status is None else _checkout_repository(root, git)
    if not isinstance(repository, _CheckoutRepository):
        repository = None
    return _CheckoutStart(git, status, _temp_inside(root), repository, _dot_git(root))


def _checkout_git(environ: Mapping[str, str]) -> _CheckoutGit:
    """The git program and environment for every git call of the checkout guard.

    Taken once from *environ* when the session starts, before any fixture runs, so that
    nothing a test or fixture changes later moves what git reads. pytest tears the session
    fixtures down at the last test's teardown, under ``-x`` and ``--maxfail`` too, but not in
    a run an interrupt or an internal error cuts short (Ctrl-C, ``pytest.exit``): there
    ``_git_global_config``'s ``GIT_CONFIG_GLOBAL``, its ``GIT_CONFIG_COUNT`` entries and the
    ``GIT_CONFIG_PARAMETERS`` it removed are still in place at the end. A test that set
    ``os.environ`` without ``monkeypatch`` leaves its change in any run. Asked twice under
    two configurations, git lists an untracked file one of them ignores at one end only.

    The environment is the developer's own, so git sees the checkout as their own ``git
    status`` does: through their excludes, and through the ``safe.directory`` that lets it
    read a checkout another user owns, which a neutral environment would refuse. Only
    :data:`_GIT_RETARGETING_VARS` are left out, because a git hook that started the suite
    exports ``GIT_INDEX_FILE`` or ``GIT_DIR`` for an index or repository other than the
    checkout at the root. The program is looked up on that environment's ``PATH``, and
    kept as an absolute path, so neither a later ``PATH`` nor the call's ``cwd`` moves it.
    """
    env = {name: value for name, value in environ.items() if name not in _GIT_RETARGETING_VARS}
    program = shutil.which("git", path=env.get("PATH", os.defpath))
    return (os.path.abspath(program) if program else "git"), env


def _git_run(root: pathlib.Path, git: _CheckoutGit, *args: str) -> bytes | _GitRefused | None:
    """What ``git <args>`` prints when run in *root* with *git*, a :class:`_GitRefused` when
    it exits with an error, or ``None`` when it gives no answer at all.

    No answer is a git that cannot be started, times out or is killed by a signal: nothing
    about the checkout follows from that. An error exit is git's own verdict on what it
    read: 128 for a folder that is no checkout, one git refuses for dubious ownership, or a
    config it cannot parse, 129 for an option it is too old to know.
    """
    program, env = git
    try:
        proc = subprocess.run(  # flake-ok: a git past this ceiling makes the check skip, not fail
            [program, *args],
            cwd=str(root),
            env=env,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode == 0:
        return proc.stdout
    if proc.returncode < 0:
        return None
    said = next((line for line in proc.stderr.splitlines() if line.strip()), b"")
    return _GitRefused(proc.returncode, said.decode("utf-8", "replace").strip()[:200])


def _git_stdout(root: pathlib.Path, git: _CheckoutGit, *args: str) -> bytes | None:
    """What ``git <args>`` prints when run in *root* with *git*, or ``None`` if it fails.

    An error exit prints nothing to stdout, which would read as an empty answer, so
    :func:`_git_run`'s exit code is what says git never looked.
    """
    answer = _git_run(root, git, *args)
    return answer if isinstance(answer, bytes) else None


def _is_the_top(top: bytes, root: pathlib.Path) -> bool:
    """Whether *top*, as ``git rev-parse --show-toplevel`` prints it, is *root* itself."""
    try:
        return os.path.samefile(os.fsdecode(top.rstrip(b"\r\n")), root)
    except OSError:
        return False


def _git_top_level_is(root: pathlib.Path, git: _CheckoutGit) -> bool:
    """Whether git, started in *root*, takes *root* itself for the top of its work tree.

    It does not for a source export or copy inside another checkout, a folder of a larger
    repository (a vendored subtree), or a checkout whose ``core.worktree`` names another
    folder: git then answers for that other work tree, with paths relative to its top.
    """
    top = _git_stdout(root, git, "rev-parse", "--show-toplevel")
    return top is not None and _is_the_top(top, root)


def _unreadable_checkout(root: pathlib.Path, git: _CheckoutGit) -> str | None:
    """Why git, which read the checkout's status at the start, cannot at the end: the
    report line for a git that answered with an error or for another work tree, ``None``
    for one that gave no answer (:func:`_git_run`), which only skips the check.

    A test that writes a config line git cannot parse, or ``core.worktree`` naming another
    folder, leaves git answering; a git that is only slow at the end does not.
    """
    answer = _git_run(root, git, "rev-parse", "--show-toplevel")
    if isinstance(answer, bytes):
        if not _is_the_top(answer, root):
            top = os.fsdecode(answer.rstrip(b"\r\n"))
            return f"    git: takes {top} for the top of the work tree at the end, not {root}"
        answer = _git_run(root, git, *_CHECKOUT_STATUS_ARGS)
    if isinstance(answer, _GitRefused):
        return f"    git can no longer read the checkout: exit {answer.code}: {answer.said}"
    return None


def _checkout_status(root: pathlib.Path, git: _CheckoutGit) -> dict[str, _CheckoutEntry] | None:
    """Every path ``git status`` lists for the checkout at *root*, or ``None`` if git cannot.

    The root listing sees a new NAME at the root only, so a test that rewrites a tracked
    file, deletes one, or adds a file inside a folder that already exists is invisible to
    it. ``--untracked-files=all`` names each new file wherever it is; ``--no-renames``
    lists a staged rename as its deletion and its addition, so every NUL-terminated record
    holds one path; ``--no-optional-locks`` leaves the index alone for whoever else uses
    it. Each path also carries the mode, size and mtime of what is on disk, so a file that
    was already changed when the run started still shows a rewrite.

    ``None`` is the same third answer as ``conftest._not_ignored`` gives, for a git that
    cannot answer (:func:`_git_stdout`) and for a *root* that is not git's top level
    (:func:`_git_top_level_is`), whose status would be another repository's: neither
    "changed" nor "unchanged" holds. *git* is :func:`_checkout_git`'s program and
    environment.
    """
    if not _git_top_level_is(root, git):
        return None
    listing = _git_stdout(root, git, *_CHECKOUT_STATUS_ARGS)
    if listing is None:
        return None
    listed: dict[str, _CheckoutEntry] = {}
    for record in listing.split(b"\0"):
        if record:
            path = os.fsdecode(record[3:])
            listed[path] = (record[:2].decode("ascii"), _checkout_fingerprint(root / path))
    return listed


def _temp_inside(root: pathlib.Path) -> str | None:
    """The run's temp dir as a ``git status`` path, when it lies inside *root* but is not it.

    pytest makes its basetemp under it, and so does the floor's own temp root, and pytest
    removes its basetemp in a ``pytest_sessionfinish`` of its own that runs after this
    conftest's. With ``TMPDIR`` in a folder of the checkout, which testing-conventions.md
    asks not to do, the run's own temp files would read as new files in the checkout. A
    temp dir that is the root itself gives ``None``: the run's temp folders are then new
    root entries, which the root check names as it always has.

    shortcut: a ``--basetemp`` or ``PYTEST_DEBUG_TEMPROOT`` inside the checkout is not left
    out; read ``config.option.basetemp`` here too if a runner ever passes one there.
    """
    temp = pathlib.Path(os.path.realpath(tempfile.gettempdir()))
    try:
        inside = temp.relative_to(os.path.realpath(root))
    except ValueError:
        return None
    return inside.as_posix() if inside.parts else None


def _checkout_fingerprint(path: pathlib.Path) -> _Fingerprint | None:
    """``(st_mode, st_size, st_mtime_ns)`` of *path* itself, or ``None`` when nothing is.

    The mode holds the file type and the permission bits, which ``chmod`` changes without
    touching the size or mtime: ``chmod +x`` on a sample hook makes git run it.

    shortcut: a rewrite that keeps the size and lands in the same timestamp tick as the
    snapshot reads as unchanged; hash the content instead if that case ever matters.
    """
    try:
        stat = os.lstat(path)
    except OSError:
        return None
    return stat.st_mode, stat.st_size, stat.st_mtime_ns


def _dot_git(root: pathlib.Path) -> tuple[int, ...] | None:
    """Which ``.git`` the checkout has: the device and inode of a folder, the fingerprint
    of a file (a linked worktree's) too, ``None`` when nothing is there.

    A folder's own size and mtime change whenever git writes a file in it, as every commit
    and index refresh does, so a folder counts by its identity alone, which a ``.git`` moved
    away and replaced by another folder changes. Git never replaces the folder itself.
    """
    try:
        stat = os.lstat(root / ".git")
    except OSError:
        return None
    if S_ISDIR(stat.st_mode):
        return stat.st_mode, stat.st_dev, stat.st_ino
    return stat.st_mode, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _checkout_repository(
    root: pathlib.Path, git: _CheckoutGit
) -> _CheckoutRepository | _GitRefused | None:
    """HEAD, the checked-out branch, the repository's own config, its hooks and info files.

    Two git calls: ``rev-parse`` for the hooks folder (``core.hooksPath`` when set), the
    :data:`_CHECKOUT_INFO_FILES`, the HEAD commit and the branch, and ``config
    --show-scope`` for the config. A git that exits with an error on either, as for a HEAD
    with no commit yet, gives its :class:`_GitRefused`; one that gives no answer, ``None``.
    """
    paths = [arg for name in ("hooks", *_CHECKOUT_INFO_FILES) for arg in ("--git-path", name)]
    named = _git_run(root, git, "rev-parse", *paths, "HEAD", "--symbolic-full-name", "HEAD")
    listing = _git_run(root, git, "config", "--list", "-z", "--show-scope")
    if not isinstance(named, bytes):
        return named
    if not isinstance(listing, bytes):
        return listing
    lines = os.fsdecode(named).splitlines()
    if len(lines) != 3 + len(_CHECKOUT_INFO_FILES):
        return None
    hooks, *info, head, branch = lines
    config: dict[str, tuple[str, ...]] = {}
    records = listing.split(b"\0")
    for scope, entry in zip(records[::2], records[1::2], strict=False):
        if scope in _CHECKOUT_CONFIG_SCOPES and not entry.startswith(
            _CHECKOUT_CONFIG_SHARED_PREFIX
        ):
            key, _, value = os.fsdecode(entry).partition("\n")
            config[key] = (*config.get(key, ()), value)
    try:
        hook_names = sorted(os.listdir(root / hooks))
    except OSError:
        hook_names = []
    # Joined with "/" as git joins its own paths, so a report reads the same on Windows.
    files = {
        posixpath.join(hooks, name): _checkout_fingerprint(root / hooks / name)
        for name in hook_names
    }
    files.update({path: _checkout_fingerprint(root / path) for path in info})
    return _CheckoutRepository(head, branch, config, hooks, files)


def _checkout_head(state: _CheckoutRepository) -> str:
    """Where HEAD is, in words: on which branch, or detached, and at which commit."""
    if state.branch.startswith("refs/heads/"):
        return f"branch {state.branch[len('refs/heads/'):]} at {state.head[:12]}"
    return f"detached at {state.head[:12]}"


def _repository_changes(
    root: pathlib.Path,
    git: _CheckoutGit,
    before: _CheckoutRepository | None,
    after: _CheckoutRepository | None,
) -> list[str]:
    """The report lines for what the run changed in the checkout's repository.

    A moved HEAD comes with the commits it gained and the files that differ between the two
    commits, which is how a test that ran ``git add -A && git commit`` or ``git reset
    --hard`` in the checkout shows itself: its files left ``git status`` clean at both
    ends. A config key is named without its value, which can hold a credential.
    """
    if before is None or after is None:
        return []
    lines = []
    if (before.branch, before.head) != (after.branch, after.head):
        lines.append(
            f"    HEAD: {_checkout_head(before)} at the start, {_checkout_head(after)} at the end"
        )
        gained = _git_stdout(
            root,
            git,
            "log",
            "--no-decorate",
            "--format=%h %s",
            f"-{_CHECKOUT_COMMITS_SHOWN}",
            f"{before.head}..{after.head}",
        )
        lines += [f"        {commit}" for commit in os.fsdecode(gained or b"").splitlines()]
        differ = _git_stdout(
            root, git, "diff", "--name-only", "--no-renames", "-z", before.head, after.head
        )
        paths = [os.fsdecode(path) for path in (differ or b"").split(b"\0") if path]
        if paths:
            lines.append("        Files that differ between those two commits:")
            lines += [f"            {path}" for path in paths[:_CHECKOUT_CHANGES_SHOWN]]
        if len(paths) > _CHECKOUT_CHANGES_SHOWN:
            lines.append(f"            and {len(paths) - _CHECKOUT_CHANGES_SHOWN} more")
    for key in sorted(before.config.keys() | after.config.keys()):
        was, now = before.config.get(key), after.config.get(key)
        if was != now:
            change = "added" if was is None else "removed" if now is None else "changed"
            lines.append(f"    git config {key}: {change}")
    # A moved hooks folder is named by its core.hooksPath line; listing each hook of both
    # folders as new or deleted would bury that one line.
    folders = {os.path.normpath(before.hooks), os.path.normpath(after.hooks)}
    moved = folders if len(folders) == 2 else set()
    for path in sorted(before.files.keys() | after.files.keys()):
        was, now = before.files.get(path), after.files.get(path)
        if was != now and os.path.normpath(os.path.dirname(path)) not in moved:
            change = "a new file" if was is None else "deleted" if now is None else "modified"
            lines.append(f"    {path}: {change}")
    return lines


def _checkout_changes(
    before: dict[str, _CheckoutEntry],
    after: dict[str, _CheckoutEntry],
    root_names: set[str] | None,
    runner_owned: Callable[[str], bool],
    temp: str | None,
) -> list[tuple[str, str, str]]:
    """``(path, status at the start, status at the end)`` for each path the run changed.

    A status is the two-letter ``git status`` code, or ``""`` where git did not list the
    path: unchanged since the last commit, or absent. A path git only ever lists as
    untracked is left out when it is runner scratch, when it lies under a root entry
    *root_names* did not hold, or when it lies in the run's own temp dir *temp*: the root
    check exempts the first and lists the second with its leaves, so naming either here
    would only say it twice, and the third is the run's temp space, not the checkout.
    """
    in_temp = f"{temp}/" if temp else None
    changes = []
    for path in sorted(before.keys() | after.keys()):
        was, now = before.get(path), after.get(path)
        if was == now:
            continue
        if all(entry is None or entry[0] == "??" for entry in (was, now)):
            top = path.split("/", 1)[0]
            if runner_owned(top) or (root_names is not None and top not in root_names):
                continue
            if in_temp is not None and path.startswith(in_temp):
                continue
        changes.append((path, was[0] if was else "", now[0] if now else ""))
    return changes


def _checkout_change(was: str, now: str) -> str:
    """One path's change in words, from its ``git status`` code at the start and the end."""
    if was == now:
        return f"written during the run, git status {was!r} at both ends"
    if not was and now in _CHECKOUT_CHANGE_WORDS:
        return _CHECKOUT_CHANGE_WORDS[now]
    start = repr(was) if was else "nothing"
    end = repr(now) if now else "nothing"
    return f"git status {start} at the start, {end} at the end"


def _checkout_report(
    root: pathlib.Path, changes: list[tuple[str, str, str]], repository: Sequence[str] = ()
) -> list[str]:
    """The lines under the "repository checkout changed" banner.

    Each path comes with what changed and the UTC time it was last written, the stamp the
    root report prints for its leaves, so a reader can tell a test's write from a save of
    their own made while the suite ran. *repository* holds the lines
    :func:`_repository_changes` gave for the checkout's repository.
    """
    count = len(changes)
    lines = []
    if repository:
        lines.append(f"The repository of {root} changed during this run:")
        lines += repository
    if count:
        lines.append(f"{count} path{'' if count == 1 else 's'} in {root} changed during this run:")
    for path, was, now in changes[:_CHECKOUT_CHANGES_SHOWN]:
        try:
            when = gmtime(os.lstat(root / path).st_mtime)
        except OSError:
            lines.append(f"    {path}: {_checkout_change(was, now)}")
        else:
            stamp = strftime("%Y-%m-%dT%H:%M:%SZ", when)
            lines.append(f"    {path}: {_checkout_change(was, now)}, last written {stamp}")
    if count > _CHECKOUT_CHANGES_SHOWN:
        lines.append(f"    and {count - _CHECKOUT_CHANGES_SHOWN} more")
    lines.append("")
    lines.append(
        "A test must not write into the checkout. The usual causes are a subprocess "
        "spawned without cwd=, whose relative writes land here, and a path joined onto an "
        "empty string, such as the worktree a failed setup left empty; a git command run "
        "that way commits, checks out, resets or writes config and hooks here. If you "
        "edited, saved, staged or committed one of these files, or ran git in the checkout "
        "yourself while the suite ran, that is the change: run the suite again without "
        "touching the checkout."
    )
    return lines


def _say_skipped(reporter: pytest.TerminalReporter | None, why: str) -> None:
    """Print that the checkout check, or a part of it, could not run, and *why*."""
    if reporter is not None:
        reporter.write_line(f"repository checkout change check skipped: {why}")


def _check_the_checkout(
    session: pytest.Session,
    root: pathlib.Path,
    start: _CheckoutStart,
    root_names: set[str] | None,
    runner_owned: Callable[[str], bool],
) -> None:
    """Fail the run when it changed the checkout at *root*: what ``git status`` says about
    it, or its HEAD, branch, own config or hooks (:func:`_checkout_repository`).

    *start* is what :func:`_checkout_start` read before collection, whose git the second
    snapshots use too, and *root_names* the root listing taken with it. Detected, not
    undone: putting a file back is not this guard's call, and a file the developer changed
    on purpose looks the same. A clean run alone is turned into a failure, as the root
    check does, so a more specific exit status survives.

    When git cannot read the checkout at the start, or gives no answer at the end (it is
    slow or was killed), the check says it skipped. A ``.git`` the run replaced or removed,
    and a git that answers at the end with an error or for another work tree
    (:func:`_unreadable_checkout`), are changes the run made instead.
    """
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if start.status is None:
        _say_skipped(
            reporter,
            f"git could not read the status of {root} as a checkout of its own (not a "
            "checkout, a folder inside another repository, or refused)",
        )
        return
    repository = []
    if _dot_git(root) != start.dot_git:
        repository.append("    .git: replaced or removed during the run")
    after = _checkout_status(root, start.git)
    unreadable = None if after is not None else _unreadable_checkout(root, start.git)
    if after is None and unreadable is None and not repository:
        _say_skipped(reporter, f"git gave no answer for the status of {root} at the end")
        return
    if unreadable is not None:
        repository.append(unreadable)
    changes = []
    if after is not None:
        changes = _checkout_changes(start.status, after, root_names, runner_owned, start.temp)
    now = _checkout_repository(root, start.git)
    if isinstance(now, _GitRefused) and start.repository is not None and not repository:
        repository.append(
            f"    git cannot read HEAD and config at the end: exit {now.code}: {now.said}"
        )
    if start.repository is None:
        _say_skipped(reporter, "git could not read HEAD, config and hooks at the start")
    elif now is None:
        _say_skipped(reporter, "git gave no answer for HEAD, config and hooks at the end")
    if isinstance(now, _CheckoutRepository):
        repository += _repository_changes(root, start.git, start.repository, now)
    if not changes and not repository:
        return
    if session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    if reporter is None:
        return
    reporter.write_sep("=", "repository checkout changed", red=True)
    for line in _checkout_report(root, changes, repository):
        reporter.write_line(line)


if _TMP_PER_TEST:

    @pytest.fixture(autouse=True)
    def _isolate_tempfile_base_per_test(_isolate_tempfile_base, request):
        """Opt-in: give this test its own temp base so a leak names its own test.

        DEFINED only in that mode, rather than defined always with an env-guarded early
        return, so the steady-state cost is zero rather than "one environment read per
        test". The read was never the expensive half: an autouse fixture that exists is
        added to the fixture closure of every collected item (~106 bytes per item, ~5.8
        MiB per xdist worker held for the whole session) and goes through setup/teardown
        once per test (~3 CPU-seconds across a full run) even when its body returns
        immediately -- which, since nothing in the tree sets the variable, it did 100% of
        the time. See ``_TMP_PER_TEST``; the diagnostic itself is unchanged.

        Named from the NODEID, not ``node.name``. The bare function name carries no module
        or class, and 807 function names are duplicated across this suite (``test_defaults``
        appears 17 times, ``test_invalid_json_is_400`` 29), so a name-keyed directory would
        report a leak against a name shared by dozens of tests -- answering the wrong
        question in the one mode that exists to answer it precisely. The nodeid is kept
        TAIL-first under the length cap, because the distinguishing part is at the end.
        """
        safe = "".join(ch if (ch.isalnum() or ch in "-._") else "_" for ch in request.node.nodeid)
        _redirect_tempfile_base(_isolate_tempfile_base / safe[-100:])
