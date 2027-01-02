"""Dashboard Playwright E2E suite, folded into ``test_e2e`` (E2eTestCommand).

Boots a real gateway via the same ``spawn_feature_gateway`` harness the smoke
suite uses, then runs the credential-less, crash-free Playwright spec set
(``website/playwright``) against it. Uses Playwright's own bundled Chromium
(``playwright install`` at website-setup time); this OSS fork does not vend a
browser binary.

Gating:
  * ``KIROCREW_E2E`` (set by E2eTestCommand) lifts the skipif, same as the
    smoke suite.
  * Skips gracefully when the in-tree ``website`` dir or its Playwright CLI
    can't be resolved (e.g. a python-only checkout without the built frontend
    dependency).
"""

from __future__ import annotations

import contextlib
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import NoReturn

import pytest
from usage_egress_guard import EgressRecord, usage_egress_guard, usage_hosts

# Gate the browser suite behind KIROCREW_E2E so it never runs in the default
# unit-test pass. Applied as a decorator rather than a module-level pytestmark so
# the floor helper's own tests below DO run in the default pass -- an unverified
# guard against silent darkening is no guard.
_requires_e2e = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="E2E Playwright suite. Set KIROCREW_E2E=1 to run.",
)

_WEBSITE = "website"

# Executed-spec floor.
#
# This suite has been silently darkened before: 36 of 103 authored specs were
# excluded by `grepInvert` in playwright.config.ts, so they were never collected
# and never reported as skips. The gate stayed green while a third of the suite
# did not run. An exit code alone cannot catch that, so assert the count.
#
# Every dark spec that was later un-darkened had ALSO rotted -- stale selectors
# for UI that had moved -- because nothing exercised them. That is the argument
# for a floor rather than a periodic audit.
#
# RAISE this when you add specs. Only LOWER it with a written reason in the
# commit body: a drop means specs stopped running.
# The offline browser floor adds ten member memory scenarios to the base floor,
# one that opens the link `dashboard_preview` hands a crewmate, seven resize
# sequences across the phone breakpoint (chat-form-switch-anchor.spec.ts), and
# one that keeps an SVG artifact's own stylesheet inside it, one that sizes
# an SVG drawn from its view box alone (both artifacts.spec.ts), and one that
# walks the transcript's speaker headings (chat-heading-walk.spec.ts), and eight
# that list what still needs an inline-permitting script policy
# (strict-script-policy.spec.ts), and one that presses the scroll keys in a file
# opened from a Bot's workspace (markdown-panel-scroll-keys.spec.ts).
MIN_EXECUTED_SPECS = 263

# Skips are silent passes. A spec should seed its preconditions rather than skip
# when they are absent, so the intended steady state is zero. Specs excluded by
# tag are never collected, so they do not count here.
MAX_SKIPPED_SPECS = 0

# Flaky specs: ones that failed and then passed on a CI retry. Retries are a
# detector, never the fix (docs/ci/e2e-gate.md), so a run that needed MORE retried
# passes than this fails, and each title is printed so the spec gets fixed.
# Measured 0 in two full local passes (323 specs each, CI=1, so retries were on).
# SHRINK-ONLY: it cannot go lower, and raising it hides a flake.
MAX_FLAKY_SPECS = 0

# How many failed spec titles a failure message and the job summary name; the rest
# are counted. pytest's short summary repeats the message, so it stays one line.
MAX_NAMED_FAILURES = 5

# A bound on the WHOLE Playwright run, taken from the CI job's budget so the run's
# report survives. It is not a lost-run ceiling (that bounds one wait inside a test
# at 10x its measured worst case), and it can stop a slow run that would have
# passed -- so it must be sized against the job that hosts it, not left behind it.
#
# The CI job budget is NOT one number: ci.yml gives this job 30 minutes on the
# CodeBuild fleet and 40 minutes on the hosted `kirocrew-linux-4-core` route (one
# slow dependency install there was 66 s from a cancel with no failing test). A
# fixed ceiling sized for a 25-minute budget then kills a green suite on the
# 40-minute route with ~20 minutes of job budget still unused: a run with every
# spec green (352 passed, duration 1196.8 s) was failed here for crossing 1200 s on
# the 40-minute route, and its rerun passed in 18.8 min. So the ceiling is derived
# from the SAME budget ci.yml gives the job, passed in as a minute count, and the
# two cannot drift because ci.yml sets both from one expression.
#
# A stopped run first gets SIGINT, so Playwright can run its reporters and close
# its browsers, and is killed with its whole process group after this long.
_STOP_GRACE_SECS = 60.0

# The derivation. Two different budgets bound this test, and the ceiling must
# respect both.
#
#  * The JOB budget (this job's ci.yml timeout-minutes). From it we subtract a
#    reserve for everything that runs outside the Playwright run: the step reaches
#    the run about 4 minutes into the job and the run itself starts ~75 s into the
#    step (~315 s before the run), and after the ceiling fires the run needs
#    _STOP_GRACE_SECS to flush its reporters plus about 2 minutes to read the
#    report and write the job summary before the job timeout. That reserve is
#    _CEILING_JOB_RESERVE_SECS (300 s), chosen so the 25-minute (1500 s) budget
#    derives exactly 1200 s -- the value this gate carried before, which cleared
#    the measured ~1017 s worst case with ~3 min of margin.
#
#  * The PER-TEST pytest timeout. setup.py test_e2e runs this test under
#    --timeout=_PYTEST_TIMEOUT_SECS (1800 s), and that single budget covers the
#    WHOLE test body, not just the run: the in-test gateway boot and startup before
#    the run (_IN_TEST_STARTUP_RESERVE_SECS, ~75 s), then the run, then
#    _STOP_GRACE_SECS after the ceiling fires, then reading the report
#    (_REPORT_READ_RESERVE_SECS, ~120 s). So the ceiling must leave room for all of
#    those under 1800 s, or pytest-timeout would kill the test before the ceiling's
#    own report path -- the exact failure this bound exists to prevent. The cap is
#    1800 - 75 - 60 - 120 = 1545 s, rounded DOWN to a clean 1500 s
#    (_CEILING_CAP_SECS) for margin. It also stays below MAX_PREVIEW_AGE_MS.
#
# On the fleet's 30-minute budget the job-derived value (1800 - 300 = 1500 s)
# meets the cap and on the hosted 40-minute budget (2400 - 300 = 2100 s) it
# exceeds it, so the ceiling is 1500 s on both routes. A missing or unparseable
# budget falls back to _CEILING_FALLBACK_SECS (1200 s), the prior fixed
# behaviour. RAISE the suite's room by raising the job budget in ci.yml
# (and the pytest timeout if the cap binds), not by editing a number here; split or
# speed up the suite before it nears the budget.
_PYTEST_TIMEOUT_SECS = 1800
_IN_TEST_STARTUP_RESERVE_SECS = 75
_REPORT_READ_RESERVE_SECS = 120
_CEILING_JOB_RESERVE_SECS = 300
_CEILING_FALLBACK_SECS = 1200
# Largest ceiling that still leaves the per-test pytest timeout room for the
# in-test startup, the stop grace and the report read, rounded down for margin.
_CEILING_CAP_SECS = 1500
_JOB_TIMEOUT_MINUTES_ENV = "KIROCREW_E2E_JOB_TIMEOUT_MINUTES"


def _ceiling_from_job_budget(minutes: str | None) -> int:
    """Playwright run ceiling in seconds, sized from the job's minute budget.

    ``minutes`` is the job's ``timeout-minutes`` value, passed through the
    environment by ci.yml. The ceiling is the budget minus a fixed reserve for
    the steps that run outside the Playwright run (startup, stop grace, report
    and summary), capped at _CEILING_CAP_SECS so the whole test body still fits
    under the per-test pytest timeout. A missing or unparseable value falls back
    to the prior fixed ceiling so the gate keeps working when run outside CI.
    """
    try:
        budget_secs = int(minutes) * 60
    except (TypeError, ValueError):
        return _CEILING_FALLBACK_SECS
    if budget_secs <= 0:
        return _CEILING_FALLBACK_SECS
    return min(max(budget_secs - _CEILING_JOB_RESERVE_SECS, 0), _CEILING_CAP_SECS)


PLAYWRIGHT_RUN_CEILING_SECS = _ceiling_from_job_budget(os.environ.get(_JOB_TIMEOUT_MINUTES_ENV))

# Sharding. ci.yml runs this suite as K jobs, each with its own gateway and one
# worker, and passes ``<i>/<K>`` here; the run then takes Playwright's
# ``--shard=<i>/<K>``. Unset, the command and every check are the unsharded ones.
#
# A shard cannot see the other jobs, so each one proves the whole division
# itself before it runs anything (_shard_share): it lists the full suite and
# every one of the K shards, and fails unless the K lists cover the full list
# with each test in exactly one of them. After the run it fails unless the report
# holds exactly its own list and every test in it ran (_assert_shard_ran_its_share).
#
# Two jobs agree on the division because Playwright computes it from the ordered
# test list alone (runner/testGroups.ts: createTestGroups keeps a serial block,
# or a file in serial mode, in one group; filterForShard gives each group to the
# shard whose index range holds the group's first test). The one input that
# comes from the machine is the order of the spec files, which Playwright sorts
# with the process locale's collation (runner/projectUtils.ts, localeCompare).
# So every shard also lists the K shards under LC_ALL=C and fails unless that
# division is the one it is about to run: two jobs that both pass hold the
# division of the C locale, which does not depend on the runner.
_SHARD_ENV = "KIROCREW_E2E_SHARD"
_SHARD_RE = re.compile(r"([1-9][0-9]*)/([1-9][0-9]*)")
# Projects other projects depend on (playwright.config.ts: `chromium` depends on
# `setup`). Playwright shards top-level projects only and runs a dependency in
# every shard that needs it, so these tests belong to every shard; any other
# test belongs to exactly one.
_DEPENDENCY_PROJECTS = frozenset({"setup"})
# Where the run's JSON report is copied for the CI artifact, when set.
_REPORT_DIR_ENV = "KIROCREW_E2E_REPORT_DIR"
# Statuses Playwright gives a test that ran. Its fourth, `skipped`, also covers a
# test the run never reached.
_RAN_STATUSES = frozenset({"expected", "flaky", "unexpected"})


def _parse_shard(value: str | None) -> tuple[int, int] | None:
    """``(i, K)`` from ``"<i>/<K>"``, ``None`` when unset; anything else raises."""
    if not value:
        return None
    match = _SHARD_RE.fullmatch(value)
    if not match or int(match[1]) > int(match[2]):
        raise ValueError(f"{_SHARD_ENV}={value!r} is not <i>/<K> with 1 <= i <= K")
    return int(match[1]), int(match[2])


def _playwright_argv(pw_bin: Path, shard: tuple[int, int] | None) -> list[str]:
    """The run's command. html keeps the CI artifact the config asks for; json adds
    the counts. A CLI --reporter replaces the config value, so both are named."""
    argv = [str(pw_bin), "test", "--reporter=html,json"]
    if shard is not None:
        argv.append(f"--shard={shard[0]}/{shard[1]}")
    return argv


def _report_tests(data: dict) -> dict[tuple[str, str], tuple[str, str]]:
    """``(project, spec id) -> (status, "file > title")`` for a JSON report or list."""
    found: dict[tuple[str, str], tuple[str, str]] = {}

    def walk(suite: dict) -> None:
        for spec in suite.get("specs") or ():
            name = f"{spec.get('file', '?')} > {spec.get('title', '?')}"
            for test in spec.get("tests") or ():
                key = (str(test.get("projectName", "")), str(spec.get("id", name)))
                found[key] = (str(test.get("status", "")), name)
        for child in suite.get("suites") or ():
            walk(child)

    for suite in data.get("suites") or ():
        walk(suite)
    return found


def _names(tests: dict, keys) -> str:
    """Up to ten ``file > title`` names for *keys*, for an assertion message."""
    names = sorted(tests[key][1] if key in tests else str(key) for key in keys)
    more = f" (+{len(names) - 10} more)" if len(names) > 10 else ""
    return "; ".join(names[:10]) + more


def _shard_share(
    full: dict,
    shards: list[dict],
    pinned: list[dict],
    current: int,
) -> frozenset:
    """This shard's tests, after proving the K lists divide *full* exactly.

    *full* is the unsharded list, *shards* the K shard lists in the locale the
    run uses, *pinned* the same K lists under ``LC_ALL=C``; each is a
    ``_report_tests`` mapping. Fails when the suite is under the executed-spec
    floor, when a test is in no shard, when a shard lists a test the suite does
    not have, when a test is in two shards (a dependency project's test must be in
    all of them instead), or when the division depends on the locale.
    """
    assert len(full) >= MIN_EXECUTED_SPECS, (
        f"the suite lists {len(full)} specs, floor is {MIN_EXECUTED_SPECS}. "
        "Specs stopped being collected. Check grepInvert in "
        "website/playwright.config.ts for a newly excluded tag, and check that no "
        "spec file was renamed out of the testDir. If the drop is intended, lower "
        "MIN_EXECUTED_SPECS and say why in the commit body."
    )
    known = dict(full)
    for listing in shards:
        known.update(listing)
    listed = set().union(*shards)
    missing = set(full) - listed
    assert not missing, f"{len(missing)} test(s) are in no shard: {_names(known, missing)}"
    extra = listed - set(full)
    names = _names(known, extra)
    assert not extra, f"{len(extra)} test(s) are in a shard but not in the suite: {names}"
    for key in full:
        holders = sum(1 for listing in shards if key in listing)
        if key[0] in _DEPENDENCY_PROJECTS:
            assert holders == len(shards), (
                f"{known[key][1]} belongs to dependency project {key[0]!r} and must run "
                f"in every shard, but {holders} of {len(shards)} list it"
            )
        else:
            assert holders == 1, f"{known[key][1]} is in {holders} shards, must be in one"
    assert [set(listing) for listing in shards] == [set(listing) for listing in pinned], (
        "the shards divide the suite differently under LC_ALL=C than under this "
        "runner's locale, so two runners could each skip the same test. Playwright "
        "orders spec files with the locale's collation: rename the spec file whose "
        "position depends on it."
    )
    return frozenset(shards[current - 1])


def _list_tests(pw_bin: Path, *, cwd: Path, env: dict, out: Path, shard: str | None) -> dict:
    """``_report_tests`` of ``playwright test --list``, for the suite or one shard."""
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    argv = [str(pw_bin), "test", "--list", "--reporter=json"]
    if shard is not None:
        argv.append(f"--shard={shard}")
    proc = subprocess.run(
        argv,
        cwd=str(cwd),
        env={**env, "PLAYWRIGHT_JSON_OUTPUT_NAME": str(out)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    detail = proc.stderr[-2000:]
    assert proc.returncode == 0, f"{' '.join(argv[1:])} exited {proc.returncode}: {detail}"
    data = json.loads(out.read_text(encoding="utf-8"))
    errors = data.get("errors") or []
    assert not errors, f"{' '.join(argv[1:])} reported {len(errors)} error(s): {errors[:3]}"
    return _report_tests(data)


def _prove_shard_share(
    pw_bin: Path, *, cwd: Path, env: dict, tmp: Path, shard: tuple[int, int]
) -> frozenset:
    """List the suite and all K shards, twice, and return this shard's proven share.

    One listing at a time. Playwright processes that start together on a runner
    with no transform cache race to write it, and a listing that loses the race
    leaves out a whole spec file while exiting 0.
    """
    current, total = shard
    pinned_env = {**env, "LC_ALL": "C"}
    jobs = [("full", env, None)]
    jobs += [(f"shard-{i}", env, f"{i}/{total}") for i in range(1, total + 1)]
    jobs += [(f"pinned-{i}", pinned_env, f"{i}/{total}") for i in range(1, total + 1)]

    full, *rest = (
        _list_tests(pw_bin, cwd=cwd, env=job_env, out=tmp / f"list-{name}.json", shard=flag)
        for name, job_env, flag in jobs
    )
    share = _shard_share(full, rest[:total], rest[total:], current)
    digest = hashlib.sha256("\n".join(sorted(f"{p} {i}" for p, i in share)).encode()).hexdigest()
    print(
        f"[test:e2e:playwright] shard={current}/{total} listed={len(share)} of {len(full)} "
        f"share_sha256={digest}",
        flush=True,
    )
    return share


def _assert_shard_ran_its_share(report: Path, share: frozenset) -> None:
    """Fail unless the report holds exactly *share* and every test in it ran."""
    try:
        data = json.loads(report.read_text())
    except (OSError, json.JSONDecodeError) as exc:  # pragma: no cover - defensive
        pytest.fail(f"could not read Playwright JSON report at {report}: {exc}")
    tests = _report_tests(data)
    unlisted = set(tests) - share
    assert not unlisted, (
        f"the run reported {len(unlisted)} test(s) outside this shard's list: "
        f"{_names(tests, unlisted)}"
    )
    absent = share - set(tests)
    assert not absent, (
        f"{len(absent)} test(s) of this shard's list are not in the report: "
        f"{_names(tests, absent)}"
    )
    not_run = [key for key, (status, _name) in tests.items() if status not in _RAN_STATUSES]
    assert not not_run, (
        f"{len(not_run)} of this shard's {len(share)} listed test(s) did not run: "
        f"{_names(tests, not_run)}"
    )
    stats = data.get("stats") or {}
    executed = int(stats.get("expected", 0)) + int(stats.get("flaky", 0))
    failed = sum(1 for status, _name in tests.values() if status == "unexpected")
    assert executed == len(share) - failed, (
        f"{executed} specs executed, this shard lists {len(share)} and {failed} failed. "
        "The report's counts and its tests disagree."
    )


def _keep_report(report: Path, shard: tuple[int, int] | None) -> None:
    """Copy the run's JSON report to ``$KIROCREW_E2E_REPORT_DIR`` for the CI artifact.

    Best effort, like the job summary: the report stays evidence, and a directory
    this user cannot write must not turn a green run red.
    """
    target = os.environ.get(_REPORT_DIR_ENV)
    if not target:
        return
    name = "playwright-results.json"
    if shard is not None:
        name = f"playwright-results-{shard[0]}-of-{shard[1]}.json"
    try:
        os.makedirs(target, exist_ok=True)
        shutil.copyfile(report, Path(target) / name)
    except OSError as exc:
        print(f"[test:e2e:playwright] report not kept ({exc})", flush=True)


# How often the run checks that the gateway it drives is still alive. A dead
# gateway turns every remaining spec and every retry into a timeout against
# nothing, which is what a retry must never be mistaken for. Only an exited
# gateway stops the run: a slow one under load is still the subject.
_GATEWAY_POLL_SECS = 2.0


def _read_counts(report: Path) -> tuple[dict, list[str]]:
    """``(stats, flaky titles)`` from Playwright's JSON report; fails if unreadable."""
    try:
        stats = json.loads(report.read_text()).get("stats") or {}
    except (OSError, json.JSONDecodeError) as exc:  # pragma: no cover - defensive
        pytest.fail(f"could not read Playwright JSON report at {report}: {exc}")
    return stats, _flaky_titles(report)


def _counts_line(stats: dict) -> str:
    executed = int(stats.get("expected", 0)) + int(stats.get("flaky", 0))
    skipped = int(stats.get("skipped", 0))
    return f"[test:e2e:playwright] executed={executed} skipped={skipped} stats={stats}"


def _assert_suite_not_darkened(report: Path, share: frozenset | None = None) -> None:
    """Fail if the run executed fewer specs than the floor, skipped any, or was flaky.

    Reads Playwright's JSON report rather than scraping stdout. `expected` and
    `flaky` both mean "ran and ultimately passed", so both count as executed; a
    flaky spec is then failed by the separate MAX_FLAKY_SPECS ceiling.

    A sharded run passes *share*, the list ``_shard_share`` proved for it. Its
    floor is then exact: the report must hold that list and nothing else, with
    every test run. MIN_EXECUTED_SPECS was asserted on the whole suite's list
    before the run.
    """
    stats, flaky = _read_counts(report)
    executed = int(stats.get("expected", 0)) + int(stats.get("flaky", 0))
    skipped = int(stats.get("skipped", 0))
    print(_counts_line(stats), flush=True)

    if share is not None:
        _assert_shard_ran_its_share(report, share)
    else:
        assert executed >= MIN_EXECUTED_SPECS, (
            f"only {executed} specs executed, floor is {MIN_EXECUTED_SPECS}. "
            "Specs stopped running rather than failing. Check grepInvert in "
            "website/playwright.config.ts for a newly excluded tag, and check that no "
            "spec file was renamed out of the testDir. If the drop is intended, lower "
            "MIN_EXECUTED_SPECS and say why in the commit body."
        )
    assert skipped <= MAX_SKIPPED_SPECS, (
        f"{skipped} spec(s) skipped, ceiling is {MAX_SKIPPED_SPECS}. A skip reports "
        "green while verifying nothing. Seed the precondition in a fixture instead "
        "of skipping on its absence."
    )
    flaky_count = max(int(stats.get("flaky", 0)), len(flaky))
    assert flaky_count <= MAX_FLAKY_SPECS, (
        f"{flaky_count} spec(s) passed only on a retry, ceiling is {MAX_FLAKY_SPECS}: "
        + ("; ".join(flaky) or "titles not in the report")
        + ". A retry detects a flaky spec, it does not fix it: fix the spec "
        "(website/docs/testing.md § Rules every test keeps), never raise retries or "
        "this ceiling."
    )


def _titles(report: Path, status: str) -> list[str]:
    """``file > describe > title`` for every test the JSON report marks *status*.

    A top-level suite is the spec file, so only nested suite titles (the
    ``describe`` blocks) join the path. Duplicates stay: each is a separate test.
    """
    try:
        data = json.loads(report.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    found: list[str] = []

    def walk(suite: dict, path: list[str]) -> None:
        for spec in suite.get("specs") or ():
            for test in spec.get("tests") or ():
                if test.get("status") == status:
                    found.append(" > ".join([spec.get("file", "?"), *path, spec.get("title", "?")]))
        for child in suite.get("suites") or ():
            walk(child, path + [child["title"]] if child.get("title") else path)

    for suite in data.get("suites") or ():
        walk(suite, [])
    return sorted(found)


def _flaky_titles(report: Path) -> list[str]:
    return _titles(report, "flaky")


def _failed_titles(report: Path) -> list[str]:
    """Titles of the tests that failed every attempt.

    Never fails: the names only annotate a failure, so a report of the wrong
    shape yields none and the original failure stays the one reported.
    """
    try:
        return _titles(report, "unexpected")
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return []


def _named(titles: list[str]) -> list[str]:
    """The first MAX_NAMED_FAILURES titles, then how many are left out."""
    named = [" ".join(title.split()) for title in titles[:MAX_NAMED_FAILURES]]
    left = len(titles) - len(named)
    return [*named, f"and {left} more not listed"] if left > 0 else named


def _exit_message(rc: int | None, failed: list[str]) -> str:
    line = f"playwright test exited {rc}"
    if not failed:
        return line
    return f"{line}: {len(failed)} spec(s) failed: {'; '.join(_named(failed))}"


@contextlib.contextmanager
def _naming_failed(rc: int | None, failed: list[str]):
    """Lead any verdict raised inside with the failed specs, keeping its reason.

    A failed test in a serial group leaves the rest of the group skipped, so a
    check other than the exit code can be the one that fails. The message stays on
    the first line, which is the one pytest's short summary repeats.
    """
    try:
        yield
    except AssertionError as exc:
        if failed:
            exc.args = (f"{_exit_message(rc, failed)}. {exc}",)
        raise
    except pytest.fail.Exception as exc:
        if failed:
            exc.msg = f"{_exit_message(rc, failed)}. {exc.msg}"
        raise


def _salvaged_counts(report: Path) -> tuple[str, list[str]] | None:
    """``(counts line, flaky titles)`` from whatever report a run left, or ``None``.

    Never fails: a stopped run can leave no report or a partial one, and its stop
    reason must stay the failure the reader sees.
    """
    try:
        stats = json.loads(report.read_text()).get("stats") or {}
        return _counts_line(stats), _flaky_titles(report)
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _write_step_summary(line: str, flaky: list[str], failed: list[str] | None = None) -> None:
    """Append the run's counts, and any failed or flaky spec titles, to the job summary.

    Best effort: a runner whose summary file this user cannot write (the CodeBuild
    fleet's) still gets both in the log and in the assertion message.
    """
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    body = [f"`{line}`", ""]
    if failed:
        body.append(f"**{len(failed)} failed spec(s)**:")
        body.extend(f"- {title}" for title in _named(failed))
        body.append("")
    if flaky:
        body.append(f"**{len(flaky)} flaky spec(s)** (passed only on a retry):")
        body.extend(f"- {title}" for title in flaky)
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(body) + "\n")
    except OSError as exc:
        print(f"[test:e2e:playwright] job summary not written ({exc})", flush=True)


def _run_playwright(
    argv: list[str],
    *,
    cwd: Path,
    env: dict,
    gateway,
    poll_secs: float = _GATEWAY_POLL_SECS,
    ceiling_secs: float = PLAYWRIGHT_RUN_CEILING_SECS,
    grace_secs: float = _STOP_GRACE_SECS,
) -> tuple[int | None, str | None]:
    """Run Playwright; return ``(exit code, why it was stopped)``.

    A run that ends on its own returns ``(code, None)``. A run is stopped when the
    gateway it drives exits (retrying against a dead gateway only replays timeouts)
    or when it outlives *ceiling_secs*; it then gets SIGINT so its reporters write,
    and after *grace_secs* its whole process group is killed. Playwright never
    outlives this call, whatever ends it.
    """
    from kiro_crew import platform_compat

    proc = subprocess.Popen(argv, cwd=str(cwd), env=env, start_new_session=True)
    started = time.monotonic()
    try:
        while True:
            try:
                return proc.wait(timeout=poll_secs), None
            except subprocess.TimeoutExpired:
                pass
            elapsed = time.monotonic() - started
            if gateway.proc.poll() is not None:
                diagnostics = getattr(gateway, "diagnostics", None)
                reason = (
                    f"the gateway exited with {gateway.proc.returncode} after {elapsed:.0f}s; "
                    "stopped Playwright instead of letting its retries replay against it"
                    + (f"\n{diagnostics()}" if callable(diagnostics) else "")
                )
                break
            if elapsed > ceiling_secs:
                reason = f"Playwright ran {elapsed:.0f}s, past the {ceiling_secs:.0f}s bound"
                break
        if platform_compat.IS_POSIX:  # Windows has no group SIGINT: killed below
            with contextlib.suppress(OSError):
                platform_compat.kill_process_group(proc.pid, signal.SIGINT)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=grace_secs)
        return proc.returncode, reason
    finally:
        if proc.poll() is None:
            platform_compat.kill_popen_tree(proc)
            proc.wait(timeout=poll_secs * 15)


def _node_major(node_bin: str) -> int | None:
    """Return the major version of ``node_bin``, or None if it can't run."""
    from kiro_crew.testing.wait import default_timeout

    try:
        out = subprocess.check_output(
            [node_bin, "--version"],
            text=True,
            encoding="utf-8",
            stderr=subprocess.DEVNULL,
            timeout=default_timeout(),
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    m = re.match(r"v(\d+)\.", out)
    return int(m.group(1)) if m else None


def _resolve_node18_dir() -> str | None:
    """Return a bin dir holding a real node>=18 binary, or None.

    Playwright 1.58 requires Node>=18. We cannot rely on the ambient ``node``:
    the website dir often pins an older Node via mise (its shim is cwd-sensitive
    and resolves to the pinned version when Playwright runs there), and the
    build env may not expose Node on PATH at all. So scan a prioritized list of
    *concrete* node binaries (never a mise shim, which is cwd-sensitive) and
    return the first dir whose node is >=18; prepending it to PATH makes the
    Playwright shebang resolve it regardless of mise.
    """
    candidates: list[str] = []
    # mise-managed concrete installs (local dev) — not the shim.
    candidates += sorted(
        glob.glob(os.path.expanduser("~/.local/share/mise/installs/node/*/bin/node")),
        reverse=True,
    )
    # Ambient node last; skip mise shims (cwd-sensitive, unreliable here).
    onpath = shutil.which("node")
    if onpath and "/shims/" not in onpath:
        candidates.append(onpath)
    for c in candidates:
        maj = _node_major(c)
        if maj is not None and maj >= 18:
            return str(Path(c).resolve().parent)
    return None


def _resolve_website_dir() -> Path | None:
    """Locate the in-tree ``website`` root (with ``playwright/`` + ``node_modules``).

    Mirrors ``kiro_crew.frontend`` dist resolution: the canonical frontend lives
    in-tree at ``<repo-root>/website``. ``test/`` sits at the repo root, so the
    website is a sibling of this file's parent directory.
    """
    repo_root = Path(__file__).resolve().parent.parent  # KiroCrew repo root
    in_tree = repo_root / _WEBSITE
    return in_tree if (in_tree / "playwright").is_dir() else None


#: The crewmate dashboard-preview-link.spec.ts opens. A space and capitals on purpose:
#: the slug (`preview-probe`) cannot name it, so a link built from the slug alone is
#: refused with `missing_member`, which is the defect the spec guards against.
DASHBOARD_PREVIEW_MEMBER = "Preview Probe"

#: A template the live tab never shows. A crewmate that adopted nothing shows no page
#: on the live tab, so a tab that draws this page is drawing the staged one.
DASHBOARD_PREVIEW_TEMPLATE = "standup"


def _stage_dashboard_preview(home: Path) -> tuple[str, str]:
    """Seed one crewmate in *home* and stage a page for it, as `dashboard_preview` does.

    Returns ``(member, url)``. The url is the one the tool hands the agent to show the
    person -- ``stage_preview(...).wire(member)["preview_url"]``, the same two calls
    ``agent_panel.api_dashboard_preview`` makes -- so the spec opens exactly what a
    person is given, rather than a link it built itself.

    Staged in this process with ``KIROCREW_HOME`` pointed at *home* for the duration of
    the call: the store resolves the data home per call (``paths.data_home``), so the
    page lands in the gateway's home, and the override is undone on exit.

    Staged once, before the browser starts, so it must still be applicable when the
    spec reaches it: ``test_the_staged_preview_outlives_the_whole_browser_run`` pins
    the preview window above the run's ceiling.
    """
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.dashboard_templates import instance
    from kiro_crew.members import slug_for_name

    def _seed(data: dict) -> dict:
        agents = data.setdefault("agents", {})
        assert DASHBOARD_PREVIEW_MEMBER not in agents
        agents[DASHBOARD_PREVIEW_MEMBER] = {"kiro_agent": "kirocrew", "memory_store": "default"}
        return data

    update_config_locked(home / "config.json", mutate=_seed)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("KIROCREW_HOME", str(home))
        staged = instance.stage_preview(
            slug_for_name(DASHBOARD_PREVIEW_MEMBER), template_id=DASHBOARD_PREVIEW_TEMPLATE
        )
        url = str(staged.wire(DASHBOARD_PREVIEW_MEMBER)["preview_url"])
    return DASHBOARD_PREVIEW_MEMBER, url


def _set_environ(values: dict[str, str]) -> dict[str, str | None]:
    """Set *values* in ``os.environ``; return what each name held before."""
    saved = {name: os.environ.get(name) for name in values}
    os.environ.update(values)  # flake-ok: the harness reads os.environ at spawn, restored after
    return saved


def _restore_environ(saved: dict[str, str | None]) -> None:
    """Put back what :func:`_set_environ` saved. Safe to call more than once."""
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value  # flake-ok: restores what _set_environ saved


def _assert_no_usage_egress(egress: EgressRecord) -> None:
    """No usage endpoint was reached: the guard refused every usage connection."""
    reached = sorted(set(egress.tunnelled) & usage_hosts())
    assert not reached, f"the E2E gateway reached a usage endpoint: {reached}"
    print(f"[test:e2e:playwright] usage connections refused: {len(egress.refused)}", flush=True)


def _judge_run(
    report: Path,
    share: frozenset | None,
    rc: int | None,
    stopped: str | None,
    egress: EgressRecord,
) -> None:
    """Write the job summary, then pass or fail the finished run."""
    salvaged = _salvaged_counts(report)
    failed = _failed_titles(report)
    if salvaged is not None:
        _write_step_summary(*salvaged, failed)
    # A stopped run fails with why it stopped, plus whatever counts its
    # report salvaged. Otherwise assert the counts even on failure: a red run
    # plus a collapsed spec count points at darkening, not at the failure.
    with _naming_failed(rc, failed):
        _assert_no_usage_egress(egress)
        if stopped:
            pytest.fail(f"{stopped}\n{salvaged[0] if salvaged else 'no readable report'}")
        _assert_suite_not_darkened(report, share)
    assert rc == 0, _exit_message(rc, failed)


@_requires_e2e
def test_dashboard_playwright_suite() -> None:
    """Boot a gateway and run the credential-less Playwright spec set against it."""

    def _unresolved(msg: str) -> NoReturn:
        # On the required PR gate (KIROCREW_E2E_REQUIRE, set by that step) an
        # environment-resolution miss is a HARD failure: pytest counts a skip as
        # a pass, so the gate would go green having run zero browser specs -- the
        # exact "dead suite, silent UI drift" rot this fold exists to catch. Keep
        # the graceful skip for ad-hoc local/dev runs (marker unset).
        if os.environ.get("KIROCREW_E2E_REQUIRE"):
            pytest.fail(msg)
        pytest.skip(msg)

    website = _resolve_website_dir()
    if website is None:
        _unresolved("website dir not resolvable (no playwright/ dir)")

    pw_bin = website / "node_modules" / ".bin" / "playwright"
    if not pw_bin.exists():
        _unresolved(f"Playwright CLI not found at {pw_bin}")

    node_dir = _resolve_node18_dir()
    if node_dir is None:
        _unresolved("No Node.js >=18 found; Playwright 1.58 requires it")

    shard = _parse_shard(os.environ.get(_SHARD_ENV))

    # Point the gateway's ACP client at the packaged fake backend so the
    # agent-driven specs (chat, fork) run deterministic, credential-less turns
    # instead of needing real model access. acp/client.py reads
    # KIROCREW_KIRO_BIN and, when set, spawns it as the agent binary; the
    # harness gateway inherits os.environ at spawn time.
    from kiro_crew.testing import fake_acp_backend
    from kiro_crew.testing.fake_kas_engine import seed_placeholder_sign_in
    from kiro_crew.testing.harness import spawn_feature_gateway

    prev_kiro_bin = os.environ.get("KIROCREW_KIRO_BIN")
    os.environ["KIROCREW_KIRO_BIN"] = str(fake_acp_backend.__file__)
    try:
        with (
            tempfile.TemporaryDirectory() as tmp,
            usage_egress_guard() as (proxy_env, egress),
        ):
            report = Path(tmp) / "playwright-results.json"
            # The gateway alone goes through the guard (``usage_egress_guard``): the
            # placeholder sign-in seeded below must never reach a usage endpoint.
            # The harness reads ``os.environ`` at spawn, so the proxy is set for
            # the spawn only and the Playwright run below does not inherit it.
            saved_environ = _set_environ(proxy_env)
            with contextlib.ExitStack() as stack:
                stack.callback(_restore_environ, saved_environ)
                gw = stack.enter_context(spawn_feature_gateway(fixture="minimal", approval="reads"))
                _restore_environ(saved_environ)
                from kiro_crew.config.loader import update_config_locked

                # A new-member API request already provisions private memory, so
                # it cannot represent an existing install's uninitialized alias.
                # Seed only this gateway's disposable config before the browser
                # starts. Each CI retry gets a fresh legacy identity; initialization
                # must never be undone just to reset a test.
                legacy_members = [f"memory-e2e-legacy-{attempt}" for attempt in range(3)]
                invalid_memory_bindings = [
                    {
                        "unavailable_member": f"memory-e2e-unavailable-{attempt}",
                        "unavailable_store": f"memory-e2e-missing-store-{attempt}",
                        "mismatched_member": f"memory-e2e-mismatched-{attempt}",
                        "mismatched_store": f"memory-e2e-mismatched-store-{attempt}",
                        "declared_owner": f"memory-e2e-other-owner-{attempt}",
                    }
                    for attempt in range(3)
                ]

                def _seed_legacy_members(data: dict) -> dict:
                    # Unsandboxed consent, for THIS disposable gateway only. The
                    # agent binary here is `fake_acp_backend.py`, a stdlib echo
                    # stub, so OS isolation guards nothing this suite asserts --
                    # and the CodeBuild container CI runs on refuses
                    # `unshare(CLONE_NEWUSER)` at the runtime policy level, which
                    # no sysctl can lift. Without this the browser specs get a
                    # sandbox-refusal card instead of a turn. A real sandboxed
                    # spawn completing real work stays covered by ci.yml's
                    # `e2e-private-namespace` lane, which runs the member sandbox
                    # on a hosted runner with a usable namespace, and by
                    # `e2e-boot-matrix`, which asserts both sandbox tiers.
                    data.setdefault("agent", {})["sandbox_allow_unsandboxed_exec"] = True
                    agents = data.setdefault("agents", {})
                    for name in legacy_members:
                        assert name not in agents
                        agents[name] = {"kiro_agent": "kirocrew", "memory_store": "default"}
                    # Intentional bad configuration, confined to gw.home. These
                    # declarations do not represent healthy peer stores and do
                    # not create or modify any memory directory or database.
                    stores = data.setdefault("memory_stores", {})
                    for broken in invalid_memory_bindings:
                        for kind in ("unavailable", "mismatched"):
                            name = broken[f"{kind}_member"]
                            assert name not in agents
                            agents[name] = {
                                "kiro_agent": "kirocrew",
                                "memory_store": broken[f"{kind}_store"],
                            }
                        store = broken["mismatched_store"]
                        assert store not in stores
                        assert broken["unavailable_store"] not in stores
                        stores[store] = {
                            "memory_version": 2,
                            "owner_member": broken["declared_owner"],
                        }
                    return data

                update_config_locked(gw.home / "config.json", mutate=_seed_legacy_members)
                seed_placeholder_sign_in(gw.home)
                preview_member, preview_url = _stage_dashboard_preview(gw.home)
                env = dict(os.environ)
                env.update(
                    {
                        # Prepend a node>=18 bin dir so the playwright shebang
                        # resolves it ahead of any cwd-pinned mise shim.
                        "PATH": node_dir + os.pathsep + env.get("PATH", ""),
                        "PLAYWRIGHT_BASE_URL": f"http://localhost:{gw.port}",
                        "PLAYWRIGHT_TOKEN": gw.token,
                        # Fake ACP backend is wired, so the agent specs (chat/fork)
                        # can run headlessly -- opt them back in.
                        "PLAYWRIGHT_RUN_AGENT_SPECS": "1",
                        # Explicit ephemeral-harness marker: this gateway runs on an
                        # isolated tmp KIROCREW_HOME (spawn_feature_gateway --test-mode),
                        # so its slots are disposable.
                        "KIROCREW_E2E_EPHEMERAL": "1",
                        "KIROCREW_E2E_LEGACY_MEMBERS": json.dumps(legacy_members),
                        "KIROCREW_E2E_INVALID_MEMORY_BINDINGS": json.dumps(invalid_memory_bindings),
                        # The link `dashboard_preview` hands a crewmate, built by the
                        # production store; dashboard-preview-link.spec.ts opens it.
                        "KIROCREW_E2E_DASHBOARD_PREVIEW": json.dumps(
                            {"member": preview_member, "url": preview_url}
                        ),
                        # CI mode: serial workers + retries:2 (a detector: a spec that
                        # passes only on a retry counts against MAX_FLAKY_SPECS) + html
                        # reporter, per playwright.config.ts.
                        "CI": "1",
                        # Machine-readable counts for the darkening floor below.
                        "PLAYWRIGHT_JSON_OUTPUT_NAME": str(report),
                    }
                )
                print(
                    f"[test:e2e:playwright] base={env['PLAYWRIGHT_BASE_URL']} "
                    f"node_dir={node_dir} fake_acp={fake_acp_backend.__file__} cwd={website}",
                    flush=True,
                )
                # A shard proves the division of the suite before it runs its part.
                share = None
                if shard is not None:
                    share = _prove_shard_share(
                        pw_bin, cwd=website, env=env, tmp=Path(tmp), shard=shard
                    )
                rc, stopped = _run_playwright(
                    _playwright_argv(pw_bin, shard),
                    cwd=website,
                    env=env,
                    gateway=gw,
                )
            _keep_report(report, shard)
            _judge_run(report, share, rc, stopped, egress)
    finally:
        if prev_kiro_bin is None:
            os.environ.pop("KIROCREW_KIRO_BIN", None)
        else:
            os.environ["KIROCREW_KIRO_BIN"] = prev_kiro_bin


# Floor-helper unit tests. Ungated on purpose: these need no gateway and no
# browser, and a silently broken floor would never fire when it matters.


def test_the_staged_preview_outlives_the_whole_browser_run() -> None:
    """The preview staged before the run is still applicable at the run's ceiling.

    `staged_preview` drops a page older than `MAX_PREVIEW_AGE_MS`, and the harness
    stages once before Playwright starts. A ceiling past that window would let the
    preview-link spec run late enough to read "nothing staged" and fail for a reason
    that is not the link.
    """
    from kiro_crew.dashboard_templates import instance

    assert instance.MAX_PREVIEW_AGE_MS / 1000 > PLAYWRIGHT_RUN_CEILING_SECS


def test_the_ceiling_is_sized_from_the_job_budget() -> None:
    """The run ceiling tracks the job's minute budget, capped below the pytest timeout.

    ci.yml passes the e2e job's `timeout-minutes` through the environment so the
    run bound cannot drift from the job that hosts it. A 25-minute budget derives
    exactly the 1200 s this gate carried before; a larger budget derives a larger
    ceiling but never one the per-test pytest timeout (or the staged-preview
    window) could overrun; a missing or garbage value falls back to 1200 s.
    """
    # 25 minutes derives exactly the fallback ceiling.
    assert _ceiling_from_job_budget("25") == 1200
    # The CodeBuild route's 30 minutes reaches the pytest-timeout cap.
    assert _ceiling_from_job_budget("30") == 1500
    # The hosted 40-minute route gets more room, held at the pytest-timeout cap.
    assert _ceiling_from_job_budget("40") == 1500
    assert _ceiling_from_job_budget("40") > _ceiling_from_job_budget("25")
    # The cap must leave the per-test pytest timeout room for everything else the
    # test body does around the run: in-test startup, the stop grace, and reading
    # the report. If it does not, pytest-timeout kills the test before the
    # ceiling's own report path runs. This guards the cap against drifting up.
    assert (
        _ceiling_from_job_budget("40")
        + _IN_TEST_STARTUP_RESERVE_SECS
        + _STOP_GRACE_SECS
        + _REPORT_READ_RESERVE_SECS
        <= _PYTEST_TIMEOUT_SECS
    )
    # Fail-safe: a missing or unparseable budget keeps the prior fixed behaviour.
    assert _ceiling_from_job_budget(None) == 1200
    assert _ceiling_from_job_budget("") == 1200
    assert _ceiling_from_job_budget("not-a-number") == 1200
    assert _ceiling_from_job_budget("0") == 1200
    assert _ceiling_from_job_budget("-5") == 1200


def _write_report(tmp_path: Path, **stats: int) -> Path:
    report = tmp_path / "results.json"
    report.write_text(json.dumps({"stats": stats}))
    return report


def test_floor_accepts_a_run_at_the_floor(tmp_path: Path) -> None:
    report = _write_report(tmp_path, expected=MIN_EXECUTED_SPECS, flaky=0, skipped=0)
    _assert_suite_not_darkened(report)  # must not raise


def test_floor_counts_flaky_as_executed(tmp_path: Path) -> None:
    """CI runs retries:2, so a flake absorbed by a retry still ran: the floor counts
    it, and only the flaky ceiling fails the run."""
    report = _write_report(tmp_path, expected=MIN_EXECUTED_SPECS - 1, flaky=1, skipped=0)
    with pytest.raises(AssertionError, match="passed only on a retry"):
        _assert_suite_not_darkened(report)


def test_floor_rejects_a_collapsed_spec_count(tmp_path: Path) -> None:
    report = _write_report(tmp_path, expected=MIN_EXECUTED_SPECS - 1, flaky=0, skipped=0)
    with pytest.raises(AssertionError, match="specs executed, floor is"):
        _assert_suite_not_darkened(report)


def test_floor_rejects_any_skip(tmp_path: Path) -> None:
    report = _write_report(tmp_path, expected=MIN_EXECUTED_SPECS, flaky=0, skipped=1)
    with pytest.raises(AssertionError, match="skipped, ceiling is"):
        _assert_suite_not_darkened(report)


def test_floor_fails_when_the_report_is_missing(tmp_path: Path) -> None:
    """A missing report must fail loudly, not pass for lack of evidence."""
    # pytest.fail raises Failed, which derives from BaseException, so a plain
    # `pytest.raises(Exception)` would not catch it.
    with pytest.raises(pytest.fail.Exception, match="could not read Playwright JSON report"):
        _assert_suite_not_darkened(tmp_path / "absent.json")


# Shard tests. Ungated like the floor's: the division of the suite between two
# CI jobs is checked by these functions and by nothing else.


def test_an_unset_shard_keeps_the_unsharded_command() -> None:
    assert _parse_shard(None) is None
    assert _parse_shard("") is None
    assert _playwright_argv(Path("pw"), None) == ["pw", "test", "--reporter=html,json"]


def test_a_shard_is_passed_to_playwright_as_given() -> None:
    assert _parse_shard("2/3") == (2, 3)
    assert _playwright_argv(Path("pw"), (2, 3)) == [
        "pw",
        "test",
        "--reporter=html,json",
        "--shard=2/3",
    ]


@pytest.mark.parametrize("value", ["0/2", "3/2", "1/0", "1", "a/b", "1/2 ", "-1/2", "1/2/3"])
def test_a_malformed_shard_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match=_SHARD_ENV):
        _parse_shard(value)


def _listing(*ids: str, project: str = "chromium", status: str = "skipped") -> dict:
    """A ``_report_tests`` mapping of *ids* in one project."""
    return {(project, i): (status, f"a.spec.ts > {i}") for i in ids}


_SETUP = _listing("auth", project="setup")


def _suite(count: int) -> list[str]:
    return [f"t{n}" for n in range(count)]


def test_a_division_that_covers_the_suite_once_returns_this_shards_list() -> None:
    ids = _suite(MIN_EXECUTED_SPECS)
    full = {**_SETUP, **_listing(*ids)}
    shards = [{**_SETUP, **_listing(*ids[::2])}, {**_SETUP, **_listing(*ids[1::2])}]
    assert _shard_share(full, shards, shards, 2) == frozenset(shards[1])


def test_a_suite_under_the_floor_fails_every_shard() -> None:
    ids = _suite(MIN_EXECUTED_SPECS - 2)
    full = {**_SETUP, **_listing(*ids)}
    shards = [{**_SETUP, **_listing(*ids[::2])}, {**_SETUP, **_listing(*ids[1::2])}]
    with pytest.raises(AssertionError, match="floor is"):
        _shard_share(full, shards, shards, 1)


def _division() -> tuple[dict, list[dict]]:
    ids = _suite(MIN_EXECUTED_SPECS)
    full = {**_SETUP, **_listing(*ids)}
    return full, [{**_SETUP, **_listing(*ids[::2])}, {**_SETUP, **_listing(*ids[1::2])}]


def test_a_test_in_no_shard_fails() -> None:
    full, shards = _division()
    del shards[1][("chromium", "t1")]
    with pytest.raises(AssertionError, match=r"1 test\(s\) are in no shard: a.spec.ts > t1"):
        _shard_share(full, shards, shards, 1)


def test_a_test_in_two_shards_fails() -> None:
    full, shards = _division()
    shards[0].update(_listing("t1"))
    with pytest.raises(AssertionError, match="a.spec.ts > t1 is in 2 shards"):
        _shard_share(full, shards, shards, 1)


def test_a_shard_listing_a_test_the_suite_lacks_fails() -> None:
    full, shards = _division()
    shards[0].update(_listing("stray"))
    with pytest.raises(AssertionError, match="in a shard but not in the suite: a.spec.ts > stray"):
        _shard_share(full, shards, shards, 1)


def test_a_dependency_test_missing_from_one_shard_fails() -> None:
    full, shards = _division()
    del shards[1][("setup", "auth")]
    with pytest.raises(AssertionError, match="must run in every shard, but 1 of 2"):
        _shard_share(full, shards, shards, 1)


def test_a_division_that_depends_on_the_locale_fails() -> None:
    full, shards = _division()
    pinned = [dict(shards[0]), dict(shards[1])]
    pinned[0][("chromium", "t1")] = pinned[1].pop(("chromium", "t1"))
    with pytest.raises(AssertionError, match="differently under LC_ALL=C"):
        _shard_share(full, shards, pinned, 1)


def test_the_suite_and_its_shards_are_listed_one_at_a_time(tmp_path: Path, monkeypatch) -> None:
    """Listings that overlap can each lose a spec file; the suite is listed first."""
    import threading

    full, shards = _division()
    listings = {None: full, "1/2": shards[0], "2/2": shards[1]}
    calls: list[tuple[str | None, str | None, int]] = []

    def fake_list(pw_bin, *, cwd, env, out, shard):
        calls.append((shard, env.get("LC_ALL"), threading.get_ident()))
        return listings[shard]

    monkeypatch.setitem(globals(), "_list_tests", fake_list)
    share = _prove_shard_share(Path("pw"), cwd=tmp_path, env={}, tmp=tmp_path, shard=(2, 2))
    assert share == frozenset(shards[1])
    # Every listing runs on the caller's own thread, so none can overlap another.
    assert {thread for _shard, _locale, thread in calls} == {threading.get_ident()}
    assert [call[:2] for call in calls] == [
        (None, None),
        ("1/2", None),
        ("2/2", None),
        ("1/2", "C"),
        ("2/2", "C"),
    ]


def _shard_report(tmp_path: Path, tests: dict[str, str], project: str = "chromium") -> Path:
    """A JSON report of ``id -> status`` tests, with the stats Playwright derives."""
    report = tmp_path / "results.json"
    specs = [
        {
            "id": i,
            "title": i,
            "file": "a.spec.ts",
            "tests": [{"projectName": project, "status": st}],
        }
        for i, st in tests.items()
    ]
    stats = {
        name: sum(1 for st in tests.values() if st == name)
        for name in ("expected", "flaky", "skipped", "unexpected")
    }
    report.write_text(
        json.dumps({"stats": stats, "suites": [{"title": "a.spec.ts", "specs": specs}]})
    )
    return report


def test_a_shard_that_ran_exactly_its_list_passes(tmp_path: Path) -> None:
    share = frozenset(_listing("a", "b"))
    _assert_suite_not_darkened(_shard_report(tmp_path, {"a": "expected", "b": "expected"}), share)


def test_a_shard_is_held_to_its_own_list_not_to_the_suite_floor(tmp_path: Path) -> None:
    """Two tests are far under MIN_EXECUTED_SPECS; the same report unsharded fails."""
    report = _shard_report(tmp_path, {"a": "expected", "b": "expected"})
    with pytest.raises(AssertionError, match="specs executed, floor is"):
        _assert_suite_not_darkened(report)


def test_a_shard_that_ran_fewer_tests_than_it_listed_fails(tmp_path: Path) -> None:
    share = frozenset(_listing("a", "b"))
    report = _shard_report(tmp_path, {"a": "expected"})
    with pytest.raises(AssertionError, match="are not in the report: .*b"):
        _assert_suite_not_darkened(report, share)


def test_a_shard_that_ran_a_test_it_did_not_list_fails(tmp_path: Path) -> None:
    share = frozenset(_listing("a"))
    report = _shard_report(tmp_path, {"a": "expected", "b": "expected"})
    with pytest.raises(AssertionError, match="outside this shard's list: a.spec.ts > b"):
        _assert_suite_not_darkened(report, share)


def test_a_listed_test_the_run_never_reached_fails(tmp_path: Path) -> None:
    share = frozenset(_listing("a", "b"))
    report = _shard_report(tmp_path, {"a": "expected", "b": "skipped"})
    with pytest.raises(AssertionError, match="1 of this shard's 2 listed .* did not run"):
        _assert_suite_not_darkened(report, share)


def test_a_failed_test_counts_as_run_and_leaves_the_verdict_to_the_exit_code(
    tmp_path: Path,
) -> None:
    share = frozenset(_listing("a", "b"))
    _assert_suite_not_darkened(_shard_report(tmp_path, {"a": "expected", "b": "unexpected"}), share)


def test_shard_counts_that_disagree_with_the_tests_fail(tmp_path: Path) -> None:
    share = frozenset(_listing("a", "b"))
    report = _shard_report(tmp_path, {"a": "expected", "b": "expected"})
    data = json.loads(report.read_text())
    data["stats"]["expected"] = 1
    report.write_text(json.dumps(data))
    with pytest.raises(AssertionError, match="counts and its tests disagree"):
        _assert_suite_not_darkened(report, share)


def test_a_flaky_test_still_fails_a_shard(tmp_path: Path) -> None:
    share = frozenset(_listing("a", "b"))
    report = _shard_report(tmp_path, {"a": "expected", "b": "flaky"})
    with pytest.raises(AssertionError, match="passed only on a retry"):
        _assert_suite_not_darkened(report, share)


def test_the_report_is_kept_under_its_shards_name(tmp_path: Path, monkeypatch) -> None:
    report = _shard_report(tmp_path, {"a": "expected"})
    monkeypatch.setenv(_REPORT_DIR_ENV, str(tmp_path / "kept"))
    _keep_report(report, (2, 3))
    _keep_report(report, None)
    kept = sorted(path.name for path in (tmp_path / "kept").iterdir())
    assert kept == ["playwright-results-2-of-3.json", "playwright-results.json"]
    assert (tmp_path / "kept" / kept[0]).read_text() == report.read_text()


def test_an_unwritable_report_directory_does_not_fail_the_run(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setenv(_REPORT_DIR_ENV, str(blocker / "kept"))
    _keep_report(_shard_report(tmp_path, {"a": "expected"}), (1, 2))
    assert "report not kept" in capsys.readouterr().out


def _report_with(tmp_path: Path, tests: list[tuple[str, str]]) -> Path:
    """A JSON report whose specs carry the given ``(title, status)`` tests."""
    report = tmp_path / "results.json"
    specs = [
        {"title": title, "file": "a.spec.ts", "tests": [{"status": status}]}
        for title, status in tests
    ]
    flaky = sum(1 for _title, status in tests if status == "flaky")
    stats = {"expected": MIN_EXECUTED_SPECS, "flaky": flaky, "skipped": 0}
    suites = [{"title": "a.spec.ts", "suites": [{"title": "", "specs": specs}]}]
    report.write_text(json.dumps({"stats": stats, "suites": suites}))
    return report


def test_flaky_titles_are_read_from_nested_suites(tmp_path: Path) -> None:
    report = _report_with(tmp_path, [("opens", "flaky"), ("closes", "expected"), ("x", "flaky")])
    assert _flaky_titles(report) == ["a.spec.ts > opens", "a.spec.ts > x"]


def test_a_flaky_title_names_its_describe_blocks_and_keeps_duplicates(tmp_path: Path) -> None:
    spec = {"title": "opens", "file": "a.spec.ts", "tests": [{"status": "flaky"}]}
    suites = [
        {"title": "a.spec.ts", "suites": [{"title": "menu", "specs": [spec]}]},
        {"title": "a.spec.ts", "suites": [{"title": "menu", "specs": [spec]}]},
    ]
    report = tmp_path / "results.json"
    report.write_text(json.dumps({"stats": {}, "suites": suites}))
    assert _flaky_titles(report) == ["a.spec.ts > menu > opens"] * 2


def test_floor_rejects_more_flaky_specs_than_the_ceiling(tmp_path: Path) -> None:
    tests = [(f"spec {i}", "flaky") for i in range(MAX_FLAKY_SPECS + 1)]
    with pytest.raises(AssertionError, match="passed only on a retry"):
        _assert_suite_not_darkened(_report_with(tmp_path, tests))


def test_the_counts_and_flaky_titles_reach_the_step_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    _write_step_summary("[test:e2e:playwright] executed=3", ["a.spec.ts > opens"])
    text = summary.read_text(encoding="utf-8")
    assert "executed=3" in text and "- a.spec.ts > opens" in text


def test_an_unwritable_step_summary_does_not_fail_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path))  # a directory: open() raises
    _write_step_summary("[test:e2e:playwright] executed=3", ["a.spec.ts > opens"])


def test_the_floor_never_writes_the_job_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    _assert_suite_not_darkened(_write_report(tmp_path, expected=MIN_EXECUTED_SPECS))
    assert not summary.exists()


def test_the_exit_failure_and_the_step_summary_name_the_failed_specs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = _report_with(
        tmp_path, [("opens", "unexpected"), ("closes", "expected"), ("retried", "flaky")]
    )
    failed = _failed_titles(report)
    assert _exit_message(1, failed) == (
        "playwright test exited 1: 1 spec(s) failed: a.spec.ts > opens"
    )
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    _write_step_summary("[test:e2e:playwright] executed=3", [], failed)
    assert "- a.spec.ts > opens" in summary.read_text(encoding="utf-8")


def test_a_long_list_of_failed_specs_is_capped_and_counted(tmp_path: Path) -> None:
    tests = [(f"spec {i}", "unexpected") for i in range(MAX_NAMED_FAILURES + 2)]
    message = _exit_message(1, _failed_titles(_report_with(tmp_path, tests)))
    assert f"{MAX_NAMED_FAILURES + 2} spec(s) failed" in message
    assert message.count("a.spec.ts > ") == MAX_NAMED_FAILURES
    assert message.endswith("and 2 more not listed")
    assert "\n" not in message


def _first_line_of_the_verdict(
    report: Path, *, share: frozenset | None = None, stopped: str | None = None
) -> str:
    with pytest.raises((AssertionError, pytest.fail.Exception)) as caught:
        _judge_run(report, share, 1, stopped, EgressRecord())
    return str(caught.value).splitlines()[0]


_NAMED = "playwright test exited 1: 1 spec(s) failed: a.spec.ts > opens"


def test_the_verdict_names_the_failed_specs_and_writes_them_to_the_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    report = _report_with(tmp_path, [("opens", "unexpected")])
    assert _first_line_of_the_verdict(report).startswith(_NAMED)
    assert "- a.spec.ts > opens" in summary.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("other", "reason"),
    [
        ("skipped", "1 spec(s) skipped, ceiling is"),
        ("flaky", "1 spec(s) passed only on a retry"),
    ],
)
def test_a_check_that_fails_first_still_names_the_failed_specs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other: str, reason: str
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    report = _report_with(tmp_path, [("opens", "unexpected"), ("closes", other)])
    if other == "skipped":
        data = json.loads(report.read_text())
        data["stats"]["skipped"] = 1
        report.write_text(json.dumps(data))
    line = _first_line_of_the_verdict(report)
    assert line.startswith(_NAMED) and reason in line


def test_a_shard_with_a_skipped_serial_test_names_the_failed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    report = _shard_report(tmp_path, {"a": "unexpected", "b": "skipped"})
    share = frozenset({("chromium", "a"), ("chromium", "b")})
    line = _first_line_of_the_verdict(report, share=share)
    assert line.startswith("playwright test exited 1: 1 spec(s) failed: a.spec.ts > a")
    assert "1 of this shard's 2 listed test(s) did not run" in line


def test_a_stopped_run_names_the_failed_specs_and_keeps_why_it_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    report = _report_with(tmp_path, [("opens", "unexpected")])
    line = _first_line_of_the_verdict(report, stopped="Playwright ran past the bound")
    assert line == f"{_NAMED}. Playwright ran past the bound"


def test_a_check_that_fails_with_no_failed_spec_keeps_its_own_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    report = _report_with(tmp_path, [("opens", "flaky")])
    assert _first_line_of_the_verdict(report).startswith("1 spec(s) passed only on a retry")


def test_a_newline_in_a_spec_title_stays_on_one_line() -> None:
    assert _exit_message(1, ["a.spec.ts > opens\nand closes"]) == (
        "playwright test exited 1: 1 spec(s) failed: a.spec.ts > opens and closes"
    )


def test_a_nonzero_exit_with_no_failed_spec_keeps_the_exit_code_message(tmp_path: Path) -> None:
    report = _report_with(tmp_path, [("opens", "expected")])
    assert _exit_message(1, _failed_titles(report)) == "playwright test exited 1"


@pytest.mark.parametrize(
    "content",
    [None, '{"suites": [{"spe', '["not an object"]', '{"suites": ["not a suite"]}'],
    ids=["missing", "truncated", "wrong-root", "wrong-suite"],
)
def test_an_unreadable_report_names_nothing_and_never_raises(
    tmp_path: Path, content: str | None
) -> None:
    report = tmp_path / "results.json"
    if content is not None:
        report.write_text(content)
    assert _failed_titles(report) == []


# Unit-test bounds for _run_playwright: a stop is noticed within a few polls, and a
# child that never gets going is given up on after _TEST_LOST_RUN_SECS.
_TEST_POLL_SECS = 0.05
_TEST_GRACE_SECS = 10.0
_TEST_LOST_RUN_SECS = 60.0


#: The child records its pid in a sibling file and renames it into place, so
#: ``child.pid`` only ever appears complete; a reader never sees it half written.
_CHILD_CODE = (
    "import os, sys, time\n"
    "path = sys.argv[1]\n"
    "with open(path + '.tmp', 'w') as handle:\n"
    "    handle.write(str(os.getpid()))\n"
    "os.replace(path + '.tmp', path)\n"
    "time.sleep(600)\n"
)


def _child(tmp_path: Path, code: str = _CHILD_CODE) -> list[str]:
    """A child that records its pid, then would sleep far past every bound here."""
    import sys

    return [sys.executable, "-c", code, str(tmp_path / "child.pid")]


def _recorded_pid(tmp_path: Path) -> int | None:
    """The child's pid once ``child.pid`` holds a whole positive number, else None."""
    try:
        text = (tmp_path / "child.pid").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() and int(text) > 0 else None


def test_a_run_is_stopped_when_its_gateway_exits(tmp_path: Path) -> None:
    from types import SimpleNamespace

    gateway = SimpleNamespace(
        proc=SimpleNamespace(poll=lambda: 1, returncode=1), diagnostics=lambda: "stderr tail"
    )
    _rc, reason = _run_playwright(
        _child(tmp_path),
        cwd=tmp_path,
        env=dict(os.environ),
        gateway=gateway,
        poll_secs=_TEST_POLL_SECS,
        grace_secs=_TEST_GRACE_SECS,
    )
    assert reason is not None and "the gateway exited with 1" in reason and "stderr tail" in reason


def test_a_run_is_stopped_past_its_bound(tmp_path: Path) -> None:
    from types import SimpleNamespace

    alive = SimpleNamespace(proc=SimpleNamespace(poll=lambda: None, returncode=None))
    _rc, reason = _run_playwright(
        _child(tmp_path),
        cwd=tmp_path,
        env=dict(os.environ),
        gateway=alive,
        poll_secs=_TEST_POLL_SECS,
        ceiling_secs=0.0,
        grace_secs=_TEST_GRACE_SECS,
    )
    assert reason is not None and "past the 0s bound" in reason


def test_playwright_is_reaped_when_the_poll_raises(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from kiro_crew.platform_compat import pid_exists

    started: list[int] = []

    def poll():
        pid = _recorded_pid(tmp_path)
        if pid is None:
            return None
        started.append(pid)
        raise RuntimeError("poll failed")

    gateway = SimpleNamespace(proc=SimpleNamespace(poll=poll, returncode=None))
    with pytest.raises(RuntimeError, match="poll failed"):
        _run_playwright(
            _child(tmp_path),
            cwd=tmp_path,
            env=dict(os.environ),
            gateway=gateway,
            poll_secs=_TEST_POLL_SECS,
            ceiling_secs=_TEST_LOST_RUN_SECS,
        )
    assert started and not pid_exists(started[0])


def test_a_run_that_finishes_reports_its_exit_code(tmp_path: Path) -> None:
    import sys
    from types import SimpleNamespace

    alive = SimpleNamespace(proc=SimpleNamespace(poll=lambda: None, returncode=None))
    argv = [sys.executable, "-c", "raise SystemExit(3)"]
    assert _run_playwright(
        argv,
        cwd=tmp_path,
        env=dict(os.environ),
        gateway=alive,
        poll_secs=_TEST_POLL_SECS,
        ceiling_secs=_TEST_LOST_RUN_SECS,
    ) == (3, None)


def test_a_partial_or_missing_report_salvages_nothing_and_never_raises(tmp_path: Path) -> None:
    report = tmp_path / "results.json"
    assert _salvaged_counts(report) is None
    report.write_text('{"stats": {"expected": 3, "fla')
    assert _salvaged_counts(report) is None
    report.write_text('["not", "an", "object"]')
    assert _salvaged_counts(report) is None
    report.write_text(json.dumps({"stats": {"expected": 3, "skipped": 0}}))
    assert _salvaged_counts(report) == (
        "[test:e2e:playwright] executed=3 skipped=0 stats={'expected': 3, 'skipped': 0}",
        [],
    )
