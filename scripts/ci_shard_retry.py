"""Retry a backend shard's few failed tests once, and record each flaky pass.

One flaky test turns a whole shard job red. This plugin reruns the failed tests
once, in a fresh pytest pass in the same job, and writes every test that passed
only on that retry to a record file, so the flaky test is named, not forgotten.

    python -m pytest -p scripts.ci_shard_retry ...
        Loaded by a shard. Does nothing unless $CI_SHARD_RETRY is ``1`` and
        $CI_SHARD_RETRY_EVENT is ``pull_request``.

    python3 scripts/ci_shard_retry.py summary
        A later step of a Windows shard: how many retried tests passed and how
        many failed again, then one job summary line per retried test in the
        record. A Linux shard runs no summary: only the runner identity can
        write $GITHUB_STEP_SUMMARY, and after the tests none of its steps runs
        a file from the checkout, which the tests' user owns.

Rules (each is pinned by `test/test_ci_shard_retry.py`):

1. Off unless opted in, and never on a run whose event is not `pull_request`:
   main keeps showing every flaky failure.
2. Only a session that ended in plain test failures retries, and only when 1 to
   ``MAX_RETRY`` tests failed in setup, call or teardown. More than that is
   likely a real break: nothing is retried and one line says so. A crashed
   xdist worker (a report with no setup/call/teardown phase), a collection
   error, a session `-x` / `--maxfail` stopped early, or a failure a plugin
   counted beside the tests (a `--cov-fail-under` miss) retries nothing.
   Nor does a session in which a failed test is the pull request's own: its
   file is among the paths the pull request changed, or a ``conftest.py`` in
   its folder or a folder above it is, or any Python file under ``test/`` that
   is not a test module is (a shared helper or fixture; imports are not
   traced). A pull request's own test must pass without a retry.
   $CI_SHARD_RETRY_CHANGED_FILES names a file with ``CHANGED_MARKER`` on its
   first line and one changed path per line after it. When the variable is
   unset, or the file cannot be read or does not start with the marker,
   nothing is retried.
3. The retry is one fresh pytest pass with the session's own arguments and
   ``-n 0``: it collects what the session collected, wherever the selection
   came from (command line, ini ``addopts`` or $PYTEST_ADDOPTS), and
   deselects every test but the failed ones. A failed id with the xdist
   ``@group`` suffix matches the plain id the serial pass collects, whatever
   the group's name. Report-writing options are dropped from all three
   sources, so the first session's reports stay whole. A session that measured
   coverage gives the pass its coverage sources and settings by a separate
   input, rebuilt from the session's parsed options: the pass adds what the
   retried tests cover to the session's coverage data and writes no report,
   so a test that passes on its retry counts its lines the way a first-try
   pass does. Its command line is built from the session's command line, ini
   file and coverage settings alone: $PYTEST_ADDOPTS reaches the pass through
   its environment and none of its tokens is copied into its arguments (a
   coverage source given there comes back only as rebuilt). It is given
   the session's config file, or with none its rootdir: pytest picks both
   before it loads a plugin, so a plugin option's value given as its own token
   counts as a test path there, and once that value names a folder the session
   made (the CI progress folder, outside the checkout) a pass left to pick
   again places its rootdir above the checkout. It never retries again.
   Under xdist it starts only once the session's workers have ended, so its
   collection never holds memory beside theirs.
4. The job turns green only when every retried test passed, the retry pass
   exited 0 and the record was written. A test that fails again keeps the job
   red.
5. Each retried test is one JSON line in $CI_SHARD_RETRY_RECORD (default
   ``ci-shard-retry.jsonl`` in $RUNNER_TEMP, else the system temp dir):
   ``nodeid`` (the plain id), ``first_failure``, ``outcome``, ``shard`` and
   ``head_sha``. ``outcome`` is ``passed`` for a flaky pass and ``failed`` for
   a test that did not pass its retry: it failed again, the retry pass did not
   run it, or the pass did not report. The record never changes what the job
   does; a line with no ``outcome`` is a flaky pass, as every line was before
   the field existed. The format is `scripts/ci_shard_retry_record.py`'s, which
   the nightly test-selection ledger reads too.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

try:  # loaded as `-p scripts.ci_shard_retry`, or imported by a test
    from scripts import ci_shard_retry_record as record
    from scripts import git_names
except ImportError:  # run as `python scripts/ci_shard_retry.py summary`: its folder is on sys.path
    import ci_shard_retry_record as record  # type: ignore[no-redef]
    import git_names  # type: ignore[no-redef]

ENV_ON = "CI_SHARD_RETRY"
ENV_EVENT = "CI_SHARD_RETRY_EVENT"
ENV_RECORD = "CI_SHARD_RETRY_RECORD"
ENV_SHARD = "CI_SHARD_RETRY_SHARD"
ENV_HEAD_SHA = "CI_SHARD_RETRY_HEAD_SHA"
# A file naming the paths this pull request changed, one per line.
ENV_CHANGED = "CI_SHARD_RETRY_CHANGED_FILES"
# The first line of that file: what tells a written list, an empty one
# included, from a file that was never written or was cut short at its start.
CHANGED_MARKER = "# files this pull request changed"
# Set only on the retry pass: where it writes each node id's outcome.
ENV_RESULTS = "CI_SHARD_RETRY_RESULTS"
# Set only on the retry pass: the JSON list of failed node ids it runs.
ENV_TARGETS = "CI_SHARD_RETRY_TARGETS"
PLUGIN = "scripts.ci_shard_retry"
#: The retry pass runs its few tests in its own process, whatever ran the shard.
FORK_RUNNER = "scripts.ci_fork_runner"
MAX_RETRY = 5
# The record's `outcome` for a retried test.
PASSED_ON_RETRY = record.PASSED_ON_RETRY
FAILED_AGAIN = record.FAILED_AGAIN
SUMMARY_CHARS = 200
# Bounds the retry pass; far above five tests' worth of pytest-timeout.
RETRY_TIMEOUT_SECONDS = 1800
_PHASES = ("setup", "call", "teardown")
# Options that write a report file, each with a required value.
_REPORT_OPTIONS = frozenset(
    {"--junitxml", "--junit-xml", "--report-log", "--result-log", "--json-report-file"}
)
_COV_VALUE_OPTIONS = frozenset(
    {"--cov-report", "--cov-config", "--cov-fail-under", "--cov-context"}
)
_UNPRINTABLE = re.compile(r"[^\x20-\x7e]+")


def match_targets(nodeids: list[str], targets: list[str]) -> dict[str, str]:
    """``{collected id: failed id}`` for each failed id among ``nodeids``.

    `--dist loadgroup` reports ``<id>@<group>`` for any group name, while a
    serial pass collects ``<id>``: an exact match wins, then the longest
    ``<id>@`` prefix, so ``t::f[a]@b]@g`` picks ``t::f[a]@b]`` over ``t::f[a]``.
    """
    known = set(nodeids)
    matched = {target: target for target in targets if target in known}
    for target in targets:
        if target in known:
            continue
        prefixes = [
            nodeid
            for nodeid in nodeids
            if nodeid not in matched and target.startswith(nodeid + "@")
        ]
        if prefixes:
            matched[max(prefixes, key=len)] = target
    return matched


def printable(text: str, limit: int = SUMMARY_CHARS) -> str:
    """``text`` as printable ASCII on one line, cut to ``limit`` characters."""
    return " ".join(_UNPRINTABLE.sub(" ", text).split())[:limit]


def enabled(env: dict[str, str]) -> bool:
    return env.get(ENV_ON) == "1" and env.get(ENV_EVENT) == "pull_request"


def repo_path(text: str) -> str:
    """A path as git and pytest both spell it: forward slashes, no leading ``./``."""
    path = text.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def file_of(nodeid: str) -> str:
    """The file a node id belongs to: what precedes its first ``::``."""
    return repo_path(nodeid.split("::", 1)[0])


def changed_files(env: dict[str, str]) -> frozenset[str] | None:
    """The paths this pull request changed, or ``None`` when they are not known.

    Read from the file $CI_SHARD_RETRY_CHANGED_FILES names: ``CHANGED_MARKER``
    on its first line, then one path per line. The marker alone is a pull
    request that changed no file. ``None`` (the variable unset or empty, a file
    that cannot be read, or one that does not start with the marker) means the
    caller cannot tell a changed test from any other, and retries nothing.
    """
    name = env.get(ENV_CHANGED)
    if not name:
        return None
    try:
        lines = Path(name).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    if not lines or lines[0].strip() != CHANGED_MARKER:
        return None
    return frozenset(path for path in (repo_path(git_unquoted(line)) for line in lines[1:]) if path)


def git_unquoted(line: str) -> str:
    """The name git lists as *line*: a C-quoted spelling decoded, any other as it is.

    Even with ``core.quotePath`` off, ``git diff --name-only`` quotes a name that
    holds a control character, a double quote or a backslash
    (``"test/test_say\\"hi\\".py"``), and the quoted spelling names no test file.
    A quoted spelling git never writes is kept as listed: it names no test file
    either way, and the other paths in the list still count.
    """
    try:
        return git_names.unquote(line.strip())
    except ValueError:
        return line


def _is_test_module(name: str) -> bool:
    return name.startswith("test_") or name.endswith("_test.py")


def changed_for(test_path: str, changed: frozenset[str]) -> str | None:
    """The changed path that makes the test file ``test_path`` the pull request's own.

    Its own file; a ``conftest.py`` in its folder or in a folder above it; or
    any other Python file under ``test/`` that is not a test module, which is a
    shared helper or fixture module any test may import (imports are not
    traced). ``None`` when the pull request changed none of these.
    """
    if test_path in changed:
        return test_path
    for path in sorted(changed):
        folder, _, name = path.rpartition("/")
        if name == "conftest.py":
            if not folder or test_path.startswith(folder + "/"):
                return path
        elif path.startswith("test/") and name.endswith(".py") and not _is_test_module(name):
            return path
    return None


def record_path(env: dict[str, str]) -> Path:
    if env.get(ENV_RECORD):
        return Path(env[ENV_RECORD])
    return Path(env.get("RUNNER_TEMP") or tempfile.gettempdir()) / record.NAME


def failure_summary(report: Any) -> str:
    """Exception type and the first line of its message, from a failed report."""
    crash = getattr(report.longrepr, "reprcrash", None)
    message = getattr(crash, "message", None)
    if not isinstance(message, str):
        message = str(report.longrepr or "")
    lines = [line for line in message.splitlines() if line.strip()]
    return printable(lines[0] if lines else f"failed in {report.when}")


def _report_option(arg: str) -> tuple[bool, bool]:
    """``(is a report-writing option, its value is the next token)`` for one token."""
    name, has_value = arg.split("=", 1)[0], "=" in arg
    if name in _REPORT_OPTIONS or name in _COV_VALUE_OPTIONS:
        return True, not has_value
    if name == "--cov" or name.startswith("--cov-"):
        return True, False
    if name == "--json-report":
        # The switch alone writes `.report.json`; without it nothing is written.
        return True, False
    return False, False


def drop_report_options(args: list[str]) -> list[str]:
    """``args`` without the options that write a report file (`--junitxml`, `--cov*`, ...).

    The retry pass would rewrite the first session's report with only the
    retried tests.
    """
    kept = []
    skip_value = False
    for index, arg in enumerate(args):
        if skip_value:
            skip_value = False
            continue
        report, takes_next = _report_option(arg)
        if report:
            following = args[index + 1] if index + 1 < len(args) else ""
            # `--cov` takes an optional value: argparse binds a following
            # non-option token to it, never to the file arguments.
            skip_value = takes_next or (
                arg == "--cov" and following != "" and not following.startswith("-")
            )
            continue
        kept.append(arg)
    return kept


def names_plugin(args: list[str]) -> bool:
    """Whether ``args`` already load this plugin with ``-p``."""
    pairs = zip(args, args[1:] + [""])
    return any(arg == "-p" + PLUGIN or (arg, after) == ("-p", PLUGIN) for arg, after in pairs)


def split_terminator(args: list[str]) -> tuple[list[str], list[str]]:
    """``(the options, the first bare `--` and every token after it)``.

    What follows ``--`` is a file argument however it is spelt, so nothing there
    is an option to drop, to read or to add after.
    """
    if "--" not in args:
        return list(args), []
    at = args.index("--")
    return args[:at], args[at:]


def coverage_options(config: Any) -> list[str]:
    """The session's coverage sources and settings as retry-pass options; none if it measured none.

    Rebuilt from the parsed options, never from the session's own `--cov*`
    tokens, which `drop_report_options` drops. ``--cov-append`` keeps the
    session's data, which pytest-cov erases when a run starts without it, and
    ``--cov-report=`` writes no report. ``--dist=no`` comes with them when the
    session ran a distribution mode, such as the ini's ``--dist loadgroup``:
    pytest-cov reads any mode as distributed, even under ``-n 0``, and then
    measures with a controller that records no ``--cov-context``.
    """
    # pytest-cov registers `_cov` only for a session given a coverage source.
    if config.pluginmanager.get_plugin("_cov") is None or config.option.no_cov:
        return []
    option = config.option
    args = ["--cov" if source is True else f"--cov={source}" for source in option.cov_source]
    args.append(f"--cov-config={option.cov_config}")
    if option.cov_branch:
        args.append("--cov-branch")
    if option.cov_context:
        args.append(f"--cov-context={option.cov_context}")
    if getattr(option, "dist", "no") != "no":
        args.append("--dist=no")
    return [*args, "--cov-report=", "--cov-append"]


def retry_argv(
    args: list[str],
    xdist: bool,
    addopts: list[str] | None = None,
    rootdir: Path | None = None,
    inifile: Path | None = None,
    coverage: list[str] | None = None,
) -> list[str]:
    """The session's own arguments, serial, for a pass that deselects all but the failed tests.

    Report-writing options are dropped from the command line and from the ini
    ``addopts`` (passed back as the last ``-o addopts=``, which wins over the
    ini file and any earlier override). What this adds goes before a ``--``
    terminator, where pytest still reads options.

    The session's config file, or with none its rootdir, is added as one token
    (rule 3 of the module docstring). With a config file the rootdir is that
    file's folder, as the session's was, unless the session's own
    ``--rootdir``, kept among its arguments, names another. ``coverage``
    (`coverage_options`) is added as given.

    Built from the session's command line and ini file only, beside
    ``coverage``. $PYTEST_ADDOPTS is not read here: the retry pass inherits it
    (`retry_env`) and pytest parses it there, so none of its tokens is copied
    onto a command line; ``coverage`` rebuilds a coverage source it gave from
    the parsed options. When only $PYTEST_ADDOPTS loads this plugin, the ``-p``
    added here names it a second time, which pytest takes as one load.
    """
    head, positional = split_terminator(args)
    options = drop_report_options(head)
    ini = drop_report_options(list(addopts or []))
    loaded = names_plugin(options) or names_plugin(ini)
    extra = ([] if loaded else ["-p", PLUGIN]) + (["-n", "0"] if xdist else [])
    extra += coverage or []
    if inifile is not None:
        extra.append(f"--config-file={inifile}")
    elif rootdir is not None:
        extra.append(f"--rootdir={rootdir}")
    override = ["-o", "addopts=" + shlex.join(ini)]
    return [sys.executable, "-m", "pytest", *options, *extra, *override, *positional]


def retry_env(env: dict[str, str]) -> dict[str, str]:
    """``env`` with report-writing options dropped from $PYTEST_ADDOPTS."""
    env = dict(env)
    if env.get("PYTEST_ADDOPTS"):
        env["PYTEST_ADDOPTS"] = shlex.join(drop_report_options(shlex.split(env["PYTEST_ADDOPTS"])))
    return env


class _Retry:
    """The first session's half: collect failures, retry them, record flaky passes."""

    def __init__(self, config: Any) -> None:
        self.config = config
        self.failures: dict[str, str] = {}
        self.crashed = False
        self.collection_failed = False
        # Failed reports, counted the way pytest counts `session.testsfailed`.
        self.failed_reports = 0

    def pytest_collectreport(self, report: Any) -> None:
        if report.failed:
            self.collection_failed = True

    def pytest_runtest_logreport(self, report: Any) -> None:
        if not report.failed:
            return
        if report.when not in _PHASES:
            self.crashed = True
            return
        if not hasattr(report, "wasxfail"):
            self.failed_reports += 1
        self.failures.setdefault(report.nodeid, failure_summary(report))

    @staticmethod
    def _say(session: Any, line: str) -> None:
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(line)
        else:
            print(line)

    # First, so a later guard that fails a clean run (the root conftest's
    # residue check) sees the status this hook leaves.
    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session: Any, exitstatus: Any) -> None:
        if int(exitstatus) != 1 or not self.failures:
            return
        if self.crashed:
            self._say(session, "shard-retry: a worker crashed; no retry.")
            return
        if self.collection_failed:
            # A retry cannot clear a collection error, so a green one would hide it.
            self._say(session, "shard-retry: a collection error; no retry.")
            return
        if session.shouldfail or session.shouldstop:
            # `-x` / `--maxfail` left later tests unrun: a green retry would hide them.
            self._say(session, "shard-retry: the session stopped early; no retry.")
            return
        if session.testsfailed != self.failed_reports:
            # A plugin failed the run beside the tests (a `--cov-fail-under` miss):
            # a green retry would clear that failure too.
            self._say(session, "shard-retry: a failure beside the tests; no retry.")
            return
        changed = changed_files(dict(os.environ))
        if changed is None:
            # Without the list a changed test cannot be told from any other.
            self._say(
                session,
                "shard-retry: the files this pull request changed are not known; no retry.",
            )
            return
        failed_files = sorted({file_of(nodeid) for nodeid in self.failures})
        own = sorted({hit for hit in (changed_for(path, changed) for path in failed_files) if hit})
        if own:
            # A pull request's own test must pass without help: a retry would
            # let a flaky new test, fixture or flake fix that does not work go green.
            self._say(
                session,
                "shard-retry: a failed test is in, or is set up by, a file this pull "
                f"request changed ({printable(', '.join(own))}); no retry.",
            )
            return
        if len(self.failures) > MAX_RETRY:
            self._say(
                session,
                f"shard-retry: {len(self.failures)} tests failed, over the cap of "
                f"{MAX_RETRY}; no retry (many failures point at a real break).",
            )
            return
        nodeids = list(self.failures)
        passed, ran, retry_ok = self._run_retry(session, nodeids)
        flaky = [nodeid for nodeid in nodeids if nodeid in passed]
        env = dict(os.environ)
        path = record_path(env)
        rows = [
            record.row(
                # The plain id the pass ran; the reported one when it ran none.
                passed.get(nodeid) or ran.get(nodeid) or nodeid,
                self.failures[nodeid],
                nodeid in passed,
                env.get(ENV_SHARD),
                env.get(ENV_HEAD_SHA),
            )
            for nodeid in nodeids
        ]
        try:
            record.append(path, rows)
        except OSError as exc:
            self._say(
                session, f"::warning::shard-retry: cannot write {path} ({exc}); job stays red."
            )
            return
        self._say(
            session,
            f"shard-retry: {len(flaky)} flaky test(s) passed on retry, "
            f"{len(nodeids) - len(flaky)} failed again, recorded in {path}",
        )
        if retry_ok and len(flaky) == len(nodeids):
            session.exitstatus = 0
        elif not retry_ok:
            self._say(session, "shard-retry: the retry pass did not exit 0; job stays red.")

    def _run_retry(
        self, session: Any, nodeids: list[str]
    ) -> tuple[dict[str, str], dict[str, str], bool]:
        """``(passed, ran, whether the pass exited 0)``.

        ``passed`` and ``ran`` are ``{failed id: its plain id}``, for each test
        that passed and for each the pass collected.
        """
        config = self.config
        argv = retry_argv(
            list(config.invocation_params.args),
            config.pluginmanager.hasplugin("xdist"),
            [str(arg) for arg in config.getini("addopts")],
            config.rootpath,
            config.inipath,
            coverage_options(config)
            + (["--fork-workers=0"] if config.pluginmanager.hasplugin(FORK_RUNNER) else []),
        )
        self._say(session, f"shard-retry: retrying {len(nodeids)} failed test(s) once.")
        # xdist ends its workers in its own sessionfinish, after this one, and each
        # still holds its share of the collection. End them first, so the pass's
        # collection does not add to theirs.
        nodes = getattr(config.pluginmanager.get_plugin("dsession"), "nodemanager", None)
        if nodes is not None:
            nodes.teardown_nodes()
        with tempfile.TemporaryDirectory(prefix="ci-shard-retry-") as scratch:
            results = Path(scratch) / "results.json"
            env = retry_env(dict(os.environ))
            env[ENV_RESULTS] = str(results)
            env[ENV_TARGETS] = json.dumps(nodeids)
            capture = config.pluginmanager.get_plugin("capturemanager")
            # The retry pass writes to the job log, not into pytest's capture.
            uncaptured = (
                capture.global_and_fixture_disabled() if capture is not None else nullcontext()
            )
            try:
                with uncaptured:
                    done = subprocess.run(
                        argv,
                        cwd=config.invocation_params.dir,
                        env=env,
                        timeout=RETRY_TIMEOUT_SECONDS,
                        check=False,
                    )
                outcome = json.loads(results.read_text(encoding="utf-8"))
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                self._say(
                    session, f"::warning::shard-retry: the retry pass failed to report ({exc})."
                )
                return {}, {}, False
        passed = outcome.get("passed") if isinstance(outcome, dict) else None
        if not isinstance(passed, dict):
            return {}, {}, False
        ran = outcome.get("ran")
        plain = {str(k): str(v) for k, v in ran.items()} if isinstance(ran, dict) else {}
        return {str(k): str(v) for k, v in passed.items()}, plain, done.returncode == 0


class _Results:
    """The retry pass's half: run only the failed tests, write each one's outcome."""

    def __init__(self, path: str, targets: list[str]) -> None:
        self.path = Path(path)
        self.targets = targets
        # collected id -> the failed id it stands for
        self.matched: dict[str, str] = {}
        self.passed: set[str] = set()
        self.failed: set[str] = set()
        self.files = {file_of(target) for target in targets}

    @pytest.hookimpl(tryfirst=True)
    def pytest_make_collect_report(self, collector: Any) -> pytest.CollectReport | None:
        """Import the failed tests' files only, not the shard's other files to deselect them."""
        if isinstance(collector, pytest.File) and collector.nodeid not in self.files:
            return pytest.CollectReport(collector.nodeid, "passed", None, [])
        return None

    def pytest_collection_modifyitems(self, config: Any, items: list[Any]) -> None:
        self.matched = match_targets([item.nodeid for item in items], self.targets)
        kept = [item for item in items if item.nodeid in self.matched]
        dropped = [item for item in items if item.nodeid not in self.matched]
        if dropped:
            config.hook.pytest_deselected(items=dropped)
        items[:] = kept

    def pytest_runtest_logreport(self, report: Any) -> None:
        if report.failed:
            self.failed.add(report.nodeid)
        elif report.when == "call" and report.passed:
            self.passed.add(report.nodeid)

    def pytest_sessionfinish(self, session: Any, exitstatus: Any) -> None:
        passed = {
            self.matched[nodeid]: nodeid
            for nodeid in sorted(self.passed - self.failed)
            if nodeid in self.matched
        }
        ran = {target: nodeid for nodeid, target in sorted(self.matched.items())}
        self.path.write_text(json.dumps({"passed": passed, "ran": ran}), encoding="utf-8")


def _targets(env: dict[str, str]) -> list[str]:
    try:
        targets = json.loads(env.get(ENV_TARGETS) or "[]")
    except ValueError:
        return []
    return [str(target) for target in targets] if isinstance(targets, list) else []


@pytest.hookimpl(optionalhook=True)
def pytest_fork_child_started(session: Any) -> None:
    """A child of ``scripts/ci_fork_runner.py`` is a worker: its parent retries, it does not."""
    manager = session.config.pluginmanager
    plugin = manager.getplugin("ci-shard-retry")
    if plugin is not None:
        manager.unregister(plugin)


def pytest_configure(config: Any) -> None:
    if hasattr(config, "workerinput"):
        return
    env = dict(os.environ)
    if env.get(ENV_RESULTS):
        plugin = _Results(env[ENV_RESULTS], _targets(env))
        config.pluginmanager.register(plugin, "ci-shard-retry-results")
    elif enabled(env):
        config.pluginmanager.register(_Retry(config), "ci-shard-retry")


# -- summary: the job summary step ------------------------------------------


def read_record(path: Path) -> list[dict[str, Any]]:
    """The record's rows; a missing file, a malformed line or an unknown outcome gives no row.

    A row with no ``outcome`` is a flaky pass: every row was one before the
    field existed.
    """
    return record.read(path)


def count_outcomes(rows: list[dict[str, Any]]) -> tuple[int, int]:
    """``(tests that passed on retry, tests that failed again)`` in a record's rows."""
    failed = sum(1 for row in rows if row["outcome"] == FAILED_AGAIN)
    return len(rows) - failed, failed


def summary_line(row: dict[str, Any]) -> str:
    nodeid = printable(row["nodeid"], 400).replace("`", "'")
    failure = printable(str(row.get("first_failure") or "")).replace("`", "'")
    said = "Failed again on retry" if row["outcome"] == FAILED_AGAIN else "Flaky, passed on retry"
    return f"- {said}: `{nodeid}` (first failure: {failure})"


def cmd_summary(env: dict[str, str]) -> int:
    """Write both counts, then one job summary line per retried test; never fails the step."""
    rows = read_record(record_path(env))
    if not rows:
        print("Shard retry: no test was retried.")
        return 0
    passed, failed = count_outcomes(rows)
    text = f"Shard retry: {passed} test(s) passed on retry (flaky), {failed} failed again.\n"
    text += "".join(summary_line(row) + "\n" for row in rows)
    summary = env.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    print(text, end="")
    return 0


COMMANDS = {"summary": cmd_summary}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        print("usage: ci_shard_retry.py summary", file=sys.stderr)
        sys.exit(2)
    sys.exit(COMMANDS[sys.argv[1]](dict(os.environ)))
