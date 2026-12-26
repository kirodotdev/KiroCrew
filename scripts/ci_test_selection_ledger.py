#!/usr/bin/env python3
"""Miss ledger for diff-based test selection: shadow verdicts joined with full-run failures.

Reads only: `gh` (completed pull_request `CI` runs, each run's verdict artifact,
its Linux `Backend Tests` jobs, their annotations and, where those may not be the
whole answer, their logs; the main-red issues, in one call). Appends to a JSONL ledger,
writes proposed tier rates as JSON and a markdown summary. It never edits the
checked-in rates file: a person moves the proposal in by PR.

A verdict is uploaded by the pull request's own run, so its numbers are evidence
for a person and never a switch: nothing may turn selection on, or make a tier
skippable, from this ledger alone. Turning selection off on it is safe.

A verdict is the scorer's JSON for one PR run (`schema` 1: `verdict`, `tiers`,
`would_skip`, and `covered` when the scorer wrote it), read from the run's `--artifact`, or from `<--verdict-dir>/<run
id>.json` when it was scored offline. A failing test file the verdict lists in
`would_skip` is a MISS.

Only a run that proves what it ran is an observation: every Linux backend shard
ended in success or failure, ran the full suite (the reduced and leaf scopes
skip the `FULL_SUITE_STEP` step), and every failed shard names a failing test.
Any other run is recorded as excluded, with the reason, and fits nothing.

What a failed shard failed is read from the annotations of its check run, which
the Actions token can read; it cannot read a job log in this repository
(`.github/workflows/main-red-watch.yml`). The suite writes
`ANNOTATED_FAILURES_MAX` failure annotations for a job at most (a test may take
two, its call and its teardown) and none for a collection error, so a job with
none, or with that many, is not taken to be answered whole: its log is read
too. When GitHub refuses the log, the run is excluded (`UNREAD_FAILURES`) rather
than recorded with failures missing.

A run is recorded, and so never asked for again, only on what will not change:
what GitHub answered, or refused. A read that failed (an error, a spent limit, a
download cut short, a page of a listing that did not arrive) records nothing and
leaves the run for a later pass, and so does a run whose conclusion is not final.
A run's conclusion speaks for its last attempt alone, so nothing is decided from
it on a rerun: every attempt of a rerun is read.

What a pass costs. The requests are REST ones from the pool every job of the
repository shares, so a run costs as few as say what is needed: none when the
ledger holds it or when, on its first attempt, it was cancelled or never ran its
jobs; its verdict alone when, on its first attempt, it is green and its verdicts
are `full` on both systems (it can show no miss and no shard of it failed);
otherwise one download for its verdict (the artifacts are listed a hundred to a
call, and a run that listing does not name exactly one artifact of is asked for
its own), the jobs of each attempt, and one read for each failed backend shard. `--max-calls` ends a pass at a number of calls and
`--reserve` keeps the pass from starting, and stops it, when the pool is under
that many requests; rows are kept every `KEEP_EVERY_RUNS` runs and when a pass
ends, however it ends, so a later pass reads only the rest. A window of more
runs than GitHub lists for one query (1,000) is read in parts.

Ledger rows, one JSON object per line, keyed on run id and attempt. A pass
appends only what the ledger does not hold; a rerun appends a fresh observation
of the whole run, and the report reads each run's newest attempt only:

    {"kind": "run", "run", "attempt", "source", "fork", "pr", "head", "date",
     "verdict", "tiers": {tier: files}, "covered": {cause: rows},
     "unknown": {kind: files}, "timings": {step: seconds}}
    {"kind": "failure", <the same seven>, "file", "tier", "miss", "rerun_green", "main_red",
     "poisoned_shard"}
    {"kind": "skip", <the same seven>, "reason"}

`covered` is the verdict's own: what let the diff be narrowed where a rule
would else fall back. A git status letter (`A`, `D`, `M`, `R`) counts the
changed docs and frontend paths whose readers took the place of a fall-back
(`scripts/ci_test_data_readers.py`); `added_test` counts the test files the
diff adds and `added_source` the modules. Any key of letters and underscores
is kept as written, so a cause the scorer names later needs no change here. A
verdict written before the scorer had the field reads as none, and so does a
run row without it. The summary splits the `select` runs and every miss by it,
so a cause that lets misses through shows before selection is turned on.

`unknown` and `timings` are the verdict's own too, kept as written and summed
up in the summary (`scripts/ci_test_selection_ledger_measures.py`).

Rows are joined and deduplicated only on values every later pass reads the same:
the run id and attempt, the run's creation `date`, and `source`, which is `<head
repository id>:<head branch>` as the run recorded them. A run keeps both after
its PR merges and after the branch is deleted or the repository renamed. `pr` is
the number GitHub lists only while the PR is open; it is kept for the summary
and never compared. Two PRs opened one after the other from one branch share a
`source`, so a failure they have in common is not marked `shared`: that keeps a
rate up, never down. A run whose head repository no longer exists has no
`source` and is excluded.

A failure is not caused by the diff when the shard that failed it ended green on
a rerun (`rerun_green`), the shard was poisoned by one setup error
(`poisoned_shard`: the id of its job, None for any other row and absent on a row
written without it; `scripts/ci_test_selection_ledger_causes.py`), the
watcher's open main-red issue named its file when the row was recorded and the
run is no older than the first red run on main (`main_red`), or the same file
failed under another `source` within `--window-days` (`shared`, decided over the
ledger at report time). Those rows stay in the ledger and are reported apart; a
poisoned shard is one event in the miss tables and the Windows-only failure count.

Two more reasons are decided at report time, in
`scripts/ci_test_selection_ledger_causes.py`. `flake`: another `source` failed
the file and passed it on a rerun within 14 days, or, of a Windows failure, a
`retried` note says the shard retry passed it on another branch and head in 14
days. A Windows miss that stays caused by the diff, was never rerun and is its
file's only failure in 14 days carries the note `one_off`, which changes no
count. `from_main`, with `--notes`: a main-red issue the watcher wrote named the
file while the run was created, open or closed since. Each pass writes the spans
of the issues it listed, and whether it left a listed run unread, to the notes
file. Without `--notes` an issue closed before the pass, or a retry, clears nothing.

Each tier's rate is its diff-caused failing files over the files `select`
verdicts placed in it, with the upper bound of the two-sided 95% Wilson
interval. A test file the Linux suite never collects still counts as a trial. A

Trust: what a run from another repository (a fork) says is never evidence. Its
verdict and its logs are written by code the fork controls, so its rows are
recorded and its misses are listed, but the fit, the `shared` evidence, the days
of data and the withheld-rates check read same-repository rows only. No fork row
can change a number this script proposes. A same-repository run is trusted as
far as its author, who can already push to the repository. The main-red issue is
trusted only when the watcher wrote it.

Every row is checked with `valid_row` before it is written, the same check a
later pass applies when it reads the ledger; a run whose rows fail it is
recorded as excluded. The ledger is replaced through a temporary file, so an
interrupted pass leaves the old ledger whole. A
failing file a `select` verdict gave no tier cannot be fitted: the summary lists
it first and no rates are written.

Windows, on unless `--no-windows`: a run with a verdict is read again for its
`Backend Tests (Windows)` shards, under the same full-suite rule, and the failed
push runs on `main` are listed for them alone: a push selects nothing, so it can
show no miss, and a failed one says which files failed elsewhere than on a pull
request. The Linux shards need not
have run the full suite (once Linux selection is enforced they will not), only
ended in a pass or a fail naming each failing test; a file a selected Linux run
skipped then counts as not failing on Linux, which keeps a Windows rate up,
never down. A file that failed on Windows and not on Linux in the same run is a
Windows-only failure,
labelled `os`, `timing` or `unclear` from its messages; outside the verdict's
`windows.run` while `windows.verdict` is `select`, it is a Windows MISS:

    {"kind": "windows_run", <the same seven>, "os": "windows", "verdict", "trial", "files"}
    {"kind": "windows_failure", <the same seven>, "os": "windows", "file", "in_run",
     "label", "miss", "rerun_green", "main_red", "poisoned_shard"}
    {"kind": "windows_skip", <the same seven>, "os": "windows", "reason"}

`trial` is `push` for a push run, else the block's `source` (`shadow` when it
names none). `shared` reads Linux and Windows failures alike; every Windows
number is reported apart from the Linux ones, ending in one JSON status line
(`windows_status`) that turns Windows selection off. Only a trial under a
`select` Windows verdict can show a miss, so the status counts those apart
(`trials_that_can_miss`) and holds them to the same minimum. With `--notes` the
line says whether the pass was `settled`; an unsettled pass holds the answer
of the newest settled one of the last 36 hours (`held_from`), and is judged on
its own rows when there is none. A `windows` block
of the wrong shape excludes the Windows half alone; the Linux half still counts.

Exit codes: 0 the proposal was written; 2 the pass ended on a ledger line of the
wrong shape or a failed `gh` call (the rows read before it are kept); 3 the
rates are withheld; 4 the pass did not start, the pool being under `--reserve`.
1 is left to the interpreter, so an error this script did not foresee is never
read as one of those.

Verdicts, logs and the ledger are data: parsed as JSON, checked field by field,
size-capped, and every table cell is cut to a fixed character set.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import heapq
import io
import json
import math
import os
import re
import subprocess
import sys
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ci_main_red_skip as red_skip  # noqa: E402  (path set immediately above)
import ci_test_map_shadow as shadow  # noqa: E402
import ci_test_selection_ledger_causes as causes  # noqa: E402
import ci_test_selection_ledger_measures as measures  # noqa: E402

# ci.yml's `backend-test` job runs this step only when `steps.scope.outputs.reduced`
# is 'false'; `test_the_full_suite_step_is_the_one_ci_gates_on_scope` pins that.
FULL_SUITE_STEP = "Prewarm assertion rewrites"
VERDICT_SCHEMA = 1
MAX_VERDICT_BYTES = 8 * 1024 * 1024
# A verdict's archive is its one JSON file, compressed, and a zip's own headers.
MAX_ARCHIVE_BYTES = MAX_VERDICT_BYTES + 64 * 1024
# GitHub lists at most 1,000 runs for one query: a window that holds more is
# read as two halves, each listed for itself, down to `MIN_LISTING_SECS`.
MAX_RUN_PAGES = 10
MAX_LISTED_RUNS = 1000
MIN_LISTING_SECS = 60
# The suite writes one failure annotation for each of a job's first failing tests
# and only counts the rest (`test/conftest_floor_reporting.py`,
# `_MAX_ANNOTATED_FAILURES`); a page of annotations holds this many rows at most.
ANNOTATED_FAILURES_MAX = 10
ANNOTATION_PAGE = 100
UNREAD_FAILURES = "the failing tests of a failed backend shard could not all be read"
# `gh api` ends a refused request with its status: `gh: Not Found (HTTP 404)`.
Z95 = 1.959964
NO_VERDICT = "no verdict artifact"
BAD_VERDICT = "invalid verdict"
NO_SOURCE = "its head repository no longer exists"
BAD_ROW = "its rows would not read back from the ledger"
RUN_CANCELLED = "the run was cancelled"
# A run conclusion that is final and says no backend shard can be an observation.
_NOT_RUN = ("cancelled", "skipped", "startup_failure")
# One that may still change under the same run id and attempt (a fork run
# waiting for approval): such a run is neither read nor recorded.
_NOT_YET = ("action_required", "stale")
NEVER_RAN = "the run did not run its jobs"
FULL_GREEN = "a full verdict on a green run: nothing to learn"
# Linux exclusions decided before any job is read: the run has no Windows half either.
_NO_WINDOWS_HALF = (
    NO_VERDICT,
    BAD_VERDICT,
    NO_SOURCE,
    BAD_ROW,
    RUN_CANCELLED,
    NEVER_RAN,
    FULL_GREEN,
)
EXIT_NOT_RECORDED = 2
EXIT_WITHHELD = 3
EXIT_REFUSED = 4
# Rows are kept in the ledger every this many runs, so a pass that ends badly
# loses at most that many; and the pool is read again every this many calls.
KEEP_EVERY_RUNS = 25
RECHECK_CALLS = 100
# ci.yml's `backend-test-windows` matrix job, `Backend Tests (Windows) (3)`.
WINDOWS_BACKEND_JOB = re.compile(r"Backend Tests \(Windows\)(?: \(\d+\))?")
LANES = {"Linux": shadow.LINUX_BACKEND_JOB, "Windows": WINDOWS_BACKEND_JOB}
NO_WINDOWS_BLOCK = "the verdict has no windows block"
BAD_WINDOWS_BLOCK = "the verdict's windows block is invalid"
# A push runs the full Windows suite and selects nothing: a trial that cannot miss.
PUSH_BLOCK = {"verdict": "full", "run": frozenset(), "source": "push"}
TRIAL_SOURCES = ("shadow", "sample", "label", "push")
WINDOWS_LABELS = ("os", "timing", "unclear")
# Windows selection stays on while fewer than WINDOWS_MISS_BAR diff-caused
# Windows misses fall in the last WINDOWS_STATUS_DAYS days, and only with at
# least WINDOWS_MIN_TRIALS full-Windows trials there to say so, as many of
# them under a `select` Windows verdict: no other trial can show a miss.
WINDOWS_STATUS_DAYS = 14
WINDOWS_MISS_BAR = 2
WINDOWS_MIN_TRIALS = 20
_OS_FAILURE = re.compile(
    r"WinError|PermissionError|\b[A-Za-z]:[\\/]|\w\\{1,2}[\w.-]+\\|\\r\\n|\bCRLF\b|\.cmd\b"
    r"|has no attribute '(?:getuid|geteuid|getgid|getegid|getpgid|setsid|setpgrp|fork"
    r"|killpg|chown|uname|sync|getloadavg|SIGKILL|SIGHUP|SIGALRM)'",
    re.IGNORECASE,
)
_TIMING_FAILURE = re.compile(
    r"timeout|timed out|still false after|node down|not properly terminated"
    r"|worker .{0,40}crashed",
    re.IGNORECASE,
)

_TIER = re.compile(r"[A-Za-z0-9_-]{1,20}")
_STATUS = re.compile(r"[A-Za-z_]{1,20}")
_FILE = re.compile(r"[A-Za-z0-9_./-]{1,300}\.py")
_SHA = re.compile(r"[0-9a-f]{40}")
_DAY = re.compile(r"\d{4}-\d\d-\d\d")
_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
_ARTIFACT = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_NOT_CELL = re.compile(r"[^A-Za-z0-9 _./:#-]")

Row = dict[str, Any]


def cell(value: object) -> str:
    """One markdown table cell: a fixed character set, so no cell can add markup."""
    return _NOT_CELL.sub("?", str(value))[:120]


def _files(value: object) -> set[str] | None:
    if not isinstance(value, list):
        return None
    if not all(isinstance(item, str) and _FILE.fullmatch(item) for item in value):
        return None
    return set(value)


def _covered(value: object) -> dict[str, int] | None:
    """A `covered` table, `{cause: rows}` with every count above zero, else None."""
    if not isinstance(value, dict):
        return None
    for status, rows in value.items():
        if not isinstance(status, str) or not _STATUS.fullmatch(status):
            return None
        if not _is_int(rows) or rows < 1:
            return None
    return dict(sorted(value.items()))


def parse_verdict(text: str) -> Row | None:
    """A verdict's `verdict`, `tiers` and `would_skip`, None unless each has its fixed shape.

    `windows` is the parsed block, or the reason the run has no Windows half.
    `covered` is the verdict's table, empty for a verdict that has none, and
    `unknown` and `timings` are too, also for one of another shape.
    """
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != VERDICT_SCHEMA:
        return None
    raw, skip = doc.get("tiers"), _files(doc.get("would_skip"))
    if doc.get("verdict") not in ("select", "full") or not isinstance(raw, dict) or skip is None:
        return None
    covered = _covered(doc.get("covered", {}))
    if covered is None:
        return None
    tiers: dict[str, set[str]] = {}
    for tier, listed in raw.items():
        files = _files(listed)
        if not isinstance(tier, str) or not _TIER.fullmatch(tier) or files is None:
            return None
        tiers[tier] = files
    windows: Row | str = NO_WINDOWS_BLOCK
    if doc.get("windows") is not None:
        windows = parse_windows(doc["windows"]) or BAD_WINDOWS_BLOCK
    return {
        "verdict": doc["verdict"],
        "tiers": tiers,
        "would_skip": skip,
        "windows": windows,
        "covered": covered,
        **{field: measures.table(doc.get(field)) or {} for field in measures.FIELDS},
    }


def parse_windows(block: object) -> Row | None:
    """A verdict's `windows` block: `verdict`, `run` (may be absent under `full`), `source`."""
    if not isinstance(block, dict) or block.get("verdict") not in ("select", "full"):
        return None
    listed = block.get("run", [] if block["verdict"] == "full" else None)
    run, source = _files(listed), block.get("source", "shadow")
    if run is None or source not in TRIAL_SOURCES or source == "push":
        return None
    return {"verdict": block["verdict"], "run": run, "source": source}


def _capped_text(path: Path) -> str:
    """The file's text, or "" (never a valid verdict) for a link, a non-file or an oversized one."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_VERDICT_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _unexpired(listed: object, name: str, run_id: int | None = None) -> dict[int, dict[int, int]]:
    """`{run id: {its unexpired artifact named `name`: the size GitHub lists for it}}`.

    A size that is not listed as a whole number is 0: the download is then held
    to the limit by the stream alone.
    """
    found: dict[int, dict[int, int]] = {}
    for item in listed if isinstance(listed, list) else []:
        item = _dict(item)
        of_run = _int(_dict(item.get("workflow_run")).get("id")) if run_id is None else run_id
        held = _int(item.get("id"))
        if item.get("name") == name and of_run is not None and held is not None:
            if not item.get("expired"):
                found.setdefault(of_run, {})[held] = _int(item.get("size_in_bytes")) or 0
    return found


class Verdicts:
    """The verdict artifact of each run, from the repository's artifact listing.

    One page names a hundred runs' artifacts, where asking each run for its own
    costs a call a run. The listing is newest first, like the runs, so it is read
    only as far back as the run asked for: an artifact is never older than its run.

    The listing is paged by position while artifacts are uploaded and deleted, so
    a page may show an artifact a second time or never show it. It is therefore
    trusted only for a run it names exactly one artifact of. For any other run
    the run's own, short listing is asked, which is the answer that is recorded.
    A page that could not be read is asked for again, never passed over.
    """

    def __init__(self, root: Path, name: str) -> None:
        self.root, self.name = root, name
        self.found: dict[int, dict[int, int]] = {}
        self.read = 0  # pages read whole
        self.oldest = "9"  # later than any date read
        self.ended = False

    def _more(self) -> None:
        page = self.read + 1
        url = f"repos/{shadow.REPO}/actions/artifacts?name={self.name}&per_page=100&page={page}"
        listed = _dict(shadow._gh_json(["api", url], self.root)).get("artifacts")
        if not isinstance(listed, list):
            raise ValueError("the artifact listing is not a page of artifacts")
        for run_id, held in _unexpired(listed, self.name).items():
            self.found.setdefault(run_id, {}).update(held)
        for item in listed:
            self.oldest = min(self.oldest, str(_dict(item).get("created_at")))
        self.read, self.ended = page, not listed

    def of(self, run: Row) -> dict[int, int]:
        """The run's unexpired verdict artifacts, each with its listed size. Raises when `gh` fails."""
        run_id = run["id"]
        while (
            run_id not in self.found
            and not self.ended
            and self.oldest >= str(run.get("created_at"))
        ):
            self._more()
        held = self.found.get(run_id, {})
        if len(held) != 1:
            url = (
                f"repos/{shadow.REPO}/actions/runs/{run_id}/artifacts?name={self.name}&per_page=100"
            )
            own = _dict(shadow._gh_json(["api", url], self.root)).get("artifacts")
            if not isinstance(own, list):
                raise ValueError("a run's artifact listing is not a page of artifacts")
            held = _unexpired(own, self.name, run_id).get(run_id, {})
        return held


def _only_json(archive: bytes) -> str | None:
    """The text of the JSON file an archive holds and nothing else; "" for any other
    archive (never a valid verdict), None for bytes that are no archive or whose
    member does not unpack.

    Nothing is unpacked on the archive's word for its size: the one member is
    read through to `MAX_VERDICT_BYTES` and no further.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as held:
            members = held.infolist()
            if len(members) != 1 or not members[0].filename.endswith(".json"):
                return ""
            if members[0].file_size > MAX_VERDICT_BYTES:
                return ""
            with held.open(members[0]) as member:
                text = shadow.capped(member, MAX_VERDICT_BYTES)
            return "" if text is None else text.decode("utf-8", errors="replace")
    except (zipfile.BadZipFile, zlib.error, EOFError):
        # Damaged on the way or in the making: what it held cannot be known.
        return None
    except (OSError, ValueError, RuntimeError):
        return ""


def verdict_text(run: Row, args: argparse.Namespace, root: Path, verdicts: Verdicts) -> str | None:
    """The run's verdict JSON text, None when the run has none. Raises when `gh` fails.

    An artifact is whatever the pull request's run uploaded, so it is held to
    `MAX_ARCHIVE_BYTES` before a byte of it is kept: one GitHub lists as larger
    is not downloaded, and a download is cut off at the limit. Either is an
    invalid verdict, for good: the artifact will not shrink. A download that is
    not an archive at all is a failed read: it raises, so the run is asked for again.
    """
    if args.verdict_dir:
        path = Path(args.verdict_dir) / f"{run['id']}.json"
        return _capped_text(path) if path.exists() else None
    held = verdicts.of(run)
    if not held:
        return None
    if len(held) != 1:
        return ""
    ((artifact, listed),) = held.items()
    if listed > MAX_ARCHIVE_BYTES:
        return ""
    argv = ["gh", "api", f"repos/{shadow.REPO}/actions/artifacts/{artifact}/zip"]
    archive = shadow._gh_bytes(argv, root, MAX_ARCHIVE_BYTES)
    if archive is None:
        return ""
    text = _only_json(archive)
    if text is None:
        raise subprocess.CalledProcessError(1, argv)
    return text


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _listed(
    root: Path, query: str, start: datetime | None, end: datetime, cut: list[str] | None = None
) -> Iterator[Row]:
    """The runs `query` names that were created from `start` to `end`, newest first.

    A window GitHub will not list whole is read as its later half, then its
    earlier half: the halves share no second and leave none out. A window that
    cannot be halved further (one minute, or no `start`) is listed as far as
    GitHub goes, and the runs past that are named on stderr and in `cut`, never
    dropped in silence.
    """
    created = f"&created={_stamp(start)}..{_stamp(end)}" if start else ""
    url = f"repos/{shadow.REPO}/actions/workflows/ci.yml/runs?{query}&per_page=100"
    first = _dict(shadow._gh_json(["api", f"{url}&page=1{created}"], root))
    total = _int(first.get("total_count"))
    runs = first.get("workflow_runs")
    if not isinstance(runs, list) or total is None:
        raise ValueError("the run listing is not a page of runs")
    if total > MAX_LISTED_RUNS:
        if start and (end - start).total_seconds() > MIN_LISTING_SECS:
            middle = start + (end - start) / 2
            middle = middle.replace(microsecond=0)
            yield from _listed(root, query, middle + timedelta(seconds=1), end, cut)
            yield from _listed(root, query, start, middle, cut)
            return
        short = (
            f"the listing holds {total} runs and GitHub gives {MAX_LISTED_RUNS}: "
            f"the {total - MAX_LISTED_RUNS} oldest are not read"
        )
        if cut is not None:
            cut.append(short)
        print(f"{short}; narrow it with --since", file=sys.stderr)
    page = 1
    while runs:
        yield from runs
        page += 1
        if page > MAX_RUN_PAGES:
            return
        runs = _dict(shadow._gh_json(["api", f"{url}&page={page}{created}"], root)).get(
            "workflow_runs"
        )
        if not isinstance(runs, list):
            raise ValueError("the run listing is not a page of runs")


def list_runs(
    root: Path, since: str | None, query: str = "event=pull_request", cut: list[str] | None = None
) -> Iterator[Row]:
    """Completed `CI` runs that `query` names, newest first, since the UTC day `since`."""
    start = datetime.fromisoformat(since).replace(tzinfo=timezone.utc) if since else None
    end = datetime.now(timezone.utc).replace(microsecond=0)
    yield from _listed(root, f"{query}&status=completed", start, end, cut)


def ran_full_suite(job: Row) -> bool:
    steps = job.get("steps") or []
    return any(
        str(step.get("name", "")).startswith(FULL_SUITE_STEP)
        and step.get("conclusion") not in (None, "skipped")
        for step in steps
    )


Listing = Callable[[int], list[Row] | None]


# The watcher's own readers of a job's annotations and log, loaded once.
_watch = functools.cache(shadow.watch_module)


def job_failing(
    job: Row, root: Path, parse: Callable[[str], dict[str, str]]
) -> dict[str, str] | str | None:
    """`{node id: message}` for the tests one failed job names, its annotations first.

    The annotations of the job's check run are one read the Actions token can
    make; its log is one it cannot make in this repository
    (`.github/workflows/main-red-watch.yml`). The annotations are the whole
    answer when they name a test and fewer than the suite writes at most. When
    they name none (a collection error, a shard that died early), reach the
    suite's limit or fill their page, the log is read too. A log that cannot be
    read then leaves the job's failing tests unknown: `UNREAD_FAILURES`, which
    excludes the run. None is an unreadable annotation list, left for a later pass.
    """
    try:
        rows = shadow._gh_json(
            [
                "api",
                f"repos/{shadow.REPO}/check-runs/{job['id']}/annotations"
                f"?per_page={ANNOTATION_PAGE}",
            ],
            root,
        )
    except subprocess.CalledProcessError as error:
        return causes.unread(error)
    watch = _watch()
    named: dict[str, str] = watch.parse_annotations(rows)
    listed = rows if isinstance(rows, list) else []
    # The suite's limit is on the annotations it writes, and one test may take
    # two (its call and its teardown): count the records, not the tests named.
    written = sum(1 for row in listed if watch.annotation_entry(row) is not None)
    if 0 < written < ANNOTATED_FAILURES_MAX and len(listed) < ANNOTATION_PAGE:
        return named
    try:
        log = shadow.job_log(job, root)
    except subprocess.CalledProcessError as error:
        # Refused or gone is an answer that will not change; anything else
        # (a rate limit, a server error, a time-out) is a read to make again.
        return UNREAD_FAILURES if causes.refused(error) else causes.unread(error)
    if log is None:
        # Larger than is ever held: it will not shrink, so this is an answer too.
        return UNREAD_FAILURES
    return {**parse(log), **named}


def read_run(
    run: Row,
    root: Path,
    parse: Callable[[str], dict[str, str]],
    listing: Listing,
    lane: str = "Linux",
    full: bool = True,
    notes: dict[str, list[str]] | None = None,
    poisoned: dict[str, int] | None = None,
) -> dict[str, bool] | str | None:
    """`{failing file: its shard ended green on a rerun}` for a full-suite run of one lane.

    `listing` gives an attempt's jobs. A string says why the run is not an
    observation; None means `gh` could not read it, so a later pass tries again.
    Which attempts are read is `causes.attempts_read`'s to say.
    `full=False` drops the full-suite rule alone: what a selected run failed.
    `notes` takes each failing file's messages, and `poisoned` each failing file
    that only shards one setup error poisoned failed, with one such job's id.
    """
    final: dict[str, Row] = {}
    named: dict[int, set[str]] = {}
    held: dict[int, dict[str, str]] = {}
    failed: dict[str, set[str]] = {}
    shard_of: dict[str, int] = {}
    unpoisoned: set[str] = set()
    for jobs in causes.attempts_read(listing, run):
        if jobs is None:
            return None
        shards = [job for job in jobs if LANES[lane].fullmatch(str(job.get("name")))]
        for job in shards:
            final[job["name"]] = job
            if job["conclusion"] != "failure":
                continue
            if job["id"] not in named:
                failures = job_failing(job, root, parse)
                if failures is None or isinstance(failures, str):
                    return failures
                for nodeid, message in failures.items():
                    if notes is not None:
                        notes.setdefault(nodeid.split("::", 1)[0], []).append(message)
                named[job["id"]] = set(shadow.failing_test_files(failures))
                held[job["id"]] = failures
            failed.setdefault(job["name"], set()).update(named[job["id"]])
        bad = causes.poisoned(shards, held)
        for job in (job for job in shards if job["conclusion"] == "failure"):
            if job["id"] in bad:
                for test_file in named[job["id"]]:
                    shard_of.setdefault(test_file, job["id"])
            else:
                unpoisoned.update(named[job["id"]])
    if not final:
        return f"no {lane} backend shard ran"
    for job in final.values():
        if job["conclusion"] not in ("success", "failure"):
            return "a backend shard neither passed nor failed"
        if full and not ran_full_suite(job):
            return "a backend shard did not run the full suite"
        if job["conclusion"] == "failure" and not named[job["id"]]:
            return "a failed backend shard names no failing test"
    failing: dict[str, bool] = {}
    for name, files in failed.items():
        green = final[name]["conclusion"] == "success" or causes.passed_over(listing)
        for test_file in files:
            failing[test_file] = failing.get(test_file, True) and green
    if poisoned is not None:
        poisoned.update({f: job for f, job in shard_of.items() if f not in unpoisoned})
    return failing


def main_red_issues(root: Path) -> object:
    """The main-red issues, open and closed, most recently updated first: one call.

    Not narrowed by date: an open issue no run of `main` has touched for days
    still says `main` is red.
    """
    query = f"state=all&labels={red_skip.LABEL}&sort=updated&direction=desc&per_page=100"
    return shadow._gh_json(["api", f"repos/{shadow.REPO}/issues?{query}"], root)


def main_red_files(issues: object) -> tuple[int, set[str]]:
    """`(first red run on main, the test files named)` from the watcher's open main-red issue.

    Read with the watcher's own `pick_issue` and `parse_state`. With no such issue
    the set is empty.
    """
    watch = shadow.watch_module()
    issue = watch.pick_issue(red_skip.as_watcher_rows(issues if isinstance(issues, list) else []))
    state = watch.parse_state(str(issue.get("body") or "")) if issue else None
    if not state:
        return 0, set()
    return int(state["first_run_id"]), set(shadow.failing_test_files(state["failures"]))


def _dict(value: object) -> Row:
    return value if isinstance(value, dict) else {}


def run_key(run: Row) -> Row:
    """The fields every row of one run attempt carries, as GitHub gave them.

    `source` is None with no head repository. Nothing here is checked: `collect`
    passes the result through `valid_row` before it uses it.
    """
    head = _dict(run.get("head_repository"))
    prs = run.get("pull_requests")
    number = _dict(prs[0]).get("number") if isinstance(prs, list) and prs else None
    return {
        "run": run.get("id"),
        "attempt": run.get("run_attempt", 1),
        "source": f"{head['id']}:{run.get('head_branch')}" if _is_int(head.get("id")) else None,
        "fork": head.get("id") != _dict(run.get("repository")).get("id"),
        "pr": number if _is_int(number) else None,
        "head": run.get("head_sha"),
        "date": run.get("created_at"),
    }


def run_rows(
    key: Row,
    verdict: Row,
    failing: dict[str, bool],
    main_red: set[str],
    poisoned: dict[str, int] | None = None,
) -> list[Row]:
    tiers: dict[str, set[str]] = verdict["tiers"]
    poisoned = poisoned or {}
    rows: list[Row] = [
        {
            "kind": "run",
            **key,
            "verdict": verdict["verdict"],
            "tiers": {tier: len(files) for tier, files in sorted(tiers.items())},
            "covered": verdict.get("covered", {}),
            **{field: verdict.get(field, {}) for field in measures.FIELDS},
        }
    ]
    for test_file in sorted(failing):
        rows.append(
            {
                "kind": "failure",
                **key,
                "file": test_file,
                "tier": next((t for t in sorted(tiers) if test_file in tiers[t]), None),
                "miss": test_file in verdict["would_skip"],
                "rerun_green": failing[test_file],
                "main_red": test_file in main_red,
                "poisoned_shard": poisoned.get(test_file),
            }
        )
    return rows


def windows_label(messages: list[str]) -> str:
    """`os` when a message is a Windows trait, `timing` when one is a timeout or a worker crash."""
    if any(_OS_FAILURE.search(message) for message in messages):
        return "os"
    if any(_TIMING_FAILURE.search(message) for message in messages):
        return "timing"
    return "unclear"


def windows_rows(
    run: Row,
    key: Row,
    block: Row | str,
    linux: dict[str, bool] | str,
    read: tuple[Path, Callable[[str], dict[str, str]], Listing],
    main_red: set[str],
) -> list[Row] | None:
    """The Windows rows of one run attempt; None when `gh` could not read its Windows shards."""
    base = {**key, "os": "windows"}
    if isinstance(linux, str):
        reason = RUN_CANCELLED if run.get("conclusion") == "cancelled" else f"Linux: {linux}"
        return [{"kind": "windows_skip", **base, "reason": reason}]
    if isinstance(block, str):
        return [{"kind": "windows_skip", **base, "reason": block}]
    root, parse, listing = read
    notes: dict[str, list[str]] = {}
    poisoned: dict[str, int] = {}
    seen = read_run(run, root, parse, listing, "Windows", notes=notes, poisoned=poisoned)
    if seen is None:
        return None
    if isinstance(seen, str):
        return [{"kind": "windows_skip", **base, "reason": seen}]
    rows: list[Row] = [
        {
            "kind": "windows_run",
            **base,
            "verdict": block["verdict"],
            "trial": block["source"],
            "files": len(block["run"]),
        }
    ]
    for test_file in sorted(set(seen) - set(linux)):
        in_run = test_file in block["run"]
        rows.append(
            {
                "kind": "windows_failure",
                **base,
                "file": test_file,
                "in_run": in_run,
                "label": windows_label(notes.get(test_file, [])),
                "miss": block["verdict"] == "select" and not in_run,
                "rerun_green": seen[test_file],
                "main_red": test_file in main_red,
                "poisoned_shard": poisoned.get(test_file),
            }
        )
    return rows


def examine(
    run: Row,
    args: argparse.Namespace,
    root: Path,
    parse: Callable[[str], dict[str, str]],
    listing: Listing,
    verdicts: Verdicts,
    poisoned: dict[str, int] | None = None,
) -> tuple[Row | None, dict[str, bool] | str | None]:
    """`(verdict, what the run showed)`: a string excludes the run, None leaves it for later.

    `poisoned` takes what `read_run` says of a pull request's Linux shards.
    """
    # A conclusion speaks for a run's last attempt alone. What it decides is
    # decided on a first attempt only: a later one may sit on top of an attempt
    # whose shards failed, and that evidence is read, never skipped.
    first = int(run.get("run_attempt") or 1) == 1
    if first and run.get("conclusion") in _NOT_RUN:
        # Decided from the listing: no job, log or artifact of such a run is read.
        return None, RUN_CANCELLED if run["conclusion"] == "cancelled" else NEVER_RAN
    if run.get("event") == "push":
        return {"windows": PUSH_BLOCK}, read_run(run, root, parse, listing)
    try:
        text = verdict_text(run, args, root, verdicts)
    except subprocess.CalledProcessError as error:
        return None, causes.unread(error)
    if text is None:
        return None, NO_VERDICT
    verdict = parse_verdict(text)
    if verdict is None:
        return None, BAD_VERDICT
    if run_key(run)["source"] is None:
        return None, NO_SOURCE
    block = verdict["windows"]
    selects = verdict["verdict"] == "select" or (
        isinstance(block, dict) and block["verdict"] == "select"
    )
    if first and run.get("conclusion") == "success" and not selects:
        # It can show no miss on either system and no shard of it failed: its
        # jobs would be read to learn nothing.
        return None, FULL_GREEN
    return verdict, read_run(run, root, parse, listing, poisoned=poisoned)


def runs_to_read(
    root: Path, args: argparse.Namespace, cut: list[str] | None = None
) -> Iterator[Row]:
    """The pull_request runs and (with Windows on) the failed push runs on `main`.

    A push run selects nothing, so it can never show a miss: only a failed one
    is read, for the files it says failed elsewhere than on a pull request.
    Merged newest first, so a backlog of one event never keeps the other out of a pass.
    `cut` takes a line for each listing GitHub would not give whole.
    """
    prs = list_runs(root, args.since, cut=cut)
    if not args.windows:
        yield from prs
        return
    # GitHub filters a listing by one status: a failed run is a completed one.
    pushes = (
        run
        for run in _listed(
            root,
            "event=push&branch=main&status=failure",
            datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc) if args.since else None,
            datetime.now(timezone.utc).replace(microsecond=0),
            cut,
        )
        if _dict(run).get("head_branch") == "main"
    )
    yield from heapq.merge(
        prs, pushes, key=lambda run: str(_dict(run).get("created_at")), reverse=True
    )


def recorded_lanes(rows: list[Row]) -> tuple[dict[int, int], dict[int, int]]:
    """`(Linux, Windows)`: per run, the newest attempt each lane's rows hold.

    A Linux exclusion no verdict could pass leaves no Windows half to collect.
    """
    linux: dict[int, int] = {}
    windows: dict[int, int] = {}
    for row in rows:
        lanes = [windows] if _on_windows(row) else [linux]
        if row["kind"] == "skip" and row["reason"] in _NO_WINDOWS_HALF:
            lanes.append(windows)
        for lane in lanes:
            lane[row["run"]] = max(lane.get(row["run"], 0), row["attempt"])
    return linux, windows


class BudgetSpent(Exception):
    """A pass is at a limit of its budget: the call it was about to make is not made."""


class Budget:
    """What one pass may spend of the REST requests every job of the repository shares.

    `most` is the calls this pass makes at most (0: no limit) and `reserve` what
    the pool must keep (0: not checked). The pool is read from `/rate_limit`,
    which costs nothing, before the pass and again every `RECHECK_CALLS` calls.
    Both are checked before each call, so a pass never makes a call past either;
    the run it was reading is then left whole for a later pass.
    """

    def __init__(self, most: int, reserve: int, root: Path) -> None:
        self.most, self.reserve, self.root = most, reserve, root
        self.spent = 0
        self._checked = 0
        self._read = shadow._gh_json  # the uncounted reader, for `/rate_limit`

    def left(self) -> int:
        """The REST requests the pool has left this hour."""
        doc = _dict(self._read(["api", "rate_limit"], self.root))
        left = _int(_dict(_dict(doc.get("resources")).get("core")).get("remaining"))
        if left is None:
            raise ValueError("the rate limit could not be read")
        return left

    def refusal(self) -> str | None:
        """Why the pass may not start, None when it may."""
        if not self.reserve:
            return None
        left, needs = self.left(), self.reserve + self.most
        if left < needs:
            return (
                f"the REST pool has {left} requests left this hour; this pass keeps "
                f"{self.reserve} and may spend {self.most}, so it needs {needs}"
            )
        return None

    def ended(self) -> str | None:
        """Why the pass makes no further call, None while it may."""
        if self.most and self.spent >= self.most:
            return f"this pass has made its {self.most} calls ({self.spent})"
        if self.reserve and self.spent - self._checked >= RECHECK_CALLS:
            self._checked = self.spent
            left = self.left()
            if left < self.reserve:
                return f"the REST pool is down to {left} requests, under the {self.reserve} kept"
        return None

    @contextlib.contextmanager
    def counting(self) -> Iterator[None]:
        """Count every `gh` call the pass makes, through whichever reader makes it."""
        readers = {name: shadow for name in ("_gh_json", "_run", "_gh_bytes")}
        originals = {name: getattr(owner, name) for name, owner in readers.items()}

        inside = [False]

        def counted(call: Callable[..., Any]) -> Callable[..., Any]:
            def made(*args: Any, **kwargs: Any) -> Any:
                # One reader may go through another: the outermost is the call.
                if inside[0]:
                    return call(*args, **kwargs)
                ended = self.ended()
                if ended:
                    raise BudgetSpent(ended)
                self.spent += 1
                inside[0] = True
                try:
                    return call(*args, **kwargs)
                finally:
                    inside[0] = False

            return made

        for name, owner in readers.items():
            setattr(owner, name, counted(originals[name]))
        try:
            yield
        finally:
            for name, owner in readers.items():
                setattr(owner, name, originals[name])


def collect(
    args: argparse.Namespace,
    recorded: tuple[dict[int, int], dict[int, int]],
    root: Path,
    budget: Budget,
    saw: causes.Seen | None = None,
) -> Iterator[list[Row]]:
    """The rows of each run attempt a lane of the ledger lacks, newest run first.

    Up to `--limit` attempts, and no further one once `budget` has ended. Only
    the lanes the ledger lacks are written: a Windows half is collected for an
    attempt whose Linux half an earlier pass recorded, without repeating it.
    Every row passes `valid_row`, so the ledger never holds a line a later pass
    refuses. A run the ledger holds costs no call beyond the listing. A run the
    budget ends in the middle of yields nothing: no part of it is recorded.
    `saw` takes the issues listed and a line for each run left unread.
    """
    saw = saw or causes.Seen()
    try:
        yield from _each_run(args, recorded, root, budget, saw)
    except BudgetSpent as spent:
        saw.left.append(str(spent))
        print(f"stopped early: {spent}; a later pass reads the rest", file=sys.stderr)
    finally:
        saw.keep()


def _each_run(
    args: argparse.Namespace,
    recorded: tuple[dict[int, int], dict[int, int]],
    root: Path,
    budget: Budget,
    saw: causes.Seen,
) -> Iterator[list[Row]]:
    """`collect`, without the end a spent budget puts to it."""
    parse = shadow._nodeid_parser()
    saw.issues = main_red_issues(root)
    red_since, red_files = main_red_files(saw.issues)
    verdicts = Verdicts(root, args.artifact)
    taken = 0
    on_linux, on_windows = recorded
    for run in runs_to_read(root, args, saw.left):
        if _dict(run).get("conclusion") in _NOT_YET:
            continue  # not final: it costs no call, and is listed again when it is
        key = run_key(_dict(run))
        push = _dict(run).get("event") == "push"
        win_excluded = {"kind": "windows_skip", **key, "os": "windows", "reason": BAD_ROW}
        excluded = win_excluded if push else {"kind": "skip", **key, "reason": BAD_ROW}
        if not valid_row(excluded):
            print(f"run {cell(key['run'])}: its listing is unusable; not recorded", file=sys.stderr)
            continue
        need_linux = not push and key["attempt"] > on_linux.get(key["run"], 0)
        need_windows = args.windows and key["attempt"] > on_windows.get(key["run"], 0)
        if not (need_linux or need_windows) or saw.skip(key):
            continue
        # Only a run that still needs reading is left unread by the limit or the budget.
        if taken >= args.limit:
            saw.left.append(f"the pass recorded its {args.limit} run attempts")
            break
        ended = budget.ended()
        if ended:
            saw.left.append(ended)
            print(f"stopped early: {ended}; a later pass reads the rest", file=sys.stderr)
            break
        listing = causes.Attempts(functools.partial(shadow.attempt_jobs, key["run"], root=root))
        poisoned: dict[str, int] = {}
        verdict, seen = examine(run, args, root, parse, listing, verdicts, poisoned)
        if seen == NO_VERDICT and args.verdict_dir:
            continue  # not scored offline: nothing was fetched, so nothing is recorded
        named = red_files if key["run"] >= red_since else set()
        fresh: list[Row] = []
        if isinstance(seen, str) and not push:
            fresh = [{**excluded, "reason": seen}]
        elif isinstance(seen, dict) and verdict is not None and not push:
            fresh = run_rows(key, verdict, seen, named, poisoned)
        if args.windows and seen is not None and verdict is not None:
            # A Linux run that selected its tests still says which files failed on Linux.
            linux = (
                read_run(run, root, parse, listing, full=False) if isinstance(seen, str) else seen
            )
            more = None
            if linux is not None:
                more = windows_rows(
                    run, key, verdict["windows"], linux, (root, parse, listing), named
                )
            win_unread = more is None
            if more is not None:
                fresh += more
        else:
            win_unread = False
        said = saw.could_not(key, listing) if seen is None or win_unread else ""
        if seen is None or (win_unread and not need_linux):
            print(
                f"run {key['run']}: gh could not read it ({said}); a later pass will",
                file=sys.stderr,
            )
            continue
        if win_unread:
            # The Linux half is recorded; the unread Windows half stays for a later pass.
            print(
                f"run {key['run']}: gh could not read its Windows shards ({said})", file=sys.stderr
            )
        elif below := saw.was_read(key, listing):
            print(below, file=sys.stderr)
        fresh = [r for r in fresh if (need_windows if _on_windows(r) else need_linux)]
        if not need_linux and not any(_on_windows(r) for r in fresh):
            # The Windows half alone was wanted and nothing let it be read.
            fresh = [{**win_excluded, "reason": seen if isinstance(seen, str) else BAD_ROW}]
        on_linux[key["run"]] = key["attempt"]
        if not win_unread:
            on_windows[key["run"]] = key["attempt"]
        taken += 1
        yield (
            fresh
            if all(valid_row(row) for row in fresh)
            else [excluded if need_linux else win_excluded]
        )


def _on_windows(row: Row) -> bool:
    return str(row["kind"]).startswith("windows_")


def append_rows(path: Path, rows: list[Row]) -> None:
    """Add `rows` to the ledger by replacing it, so no reader ever sees a half-written line."""
    if not rows:
        return
    old = path.read_bytes() if path.is_file() else b""
    if old and not old.endswith(b"\n"):
        old += b"\n"
    text = "".join(json.dumps(row, allow_nan=False) + "\n" for row in rows)
    partial = path.with_name(path.name + ".partial")
    partial.write_bytes(old + text.encode("utf-8"))
    os.replace(partial, path)


def _when(row: Row) -> datetime:
    return datetime.fromisoformat(str(row["date"]).replace("Z", "+00:00"))


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _int(value: object) -> int | None:
    """`value` when it is a whole number, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def valid_row(row: object) -> bool:
    """Whether one parsed ledger line has the shape this script writes."""
    if not isinstance(row, dict) or not _is_int(row.get("run")) or not _is_int(row.get("attempt")):
        return False
    if row["attempt"] < 1:
        return False
    kind, source = row.get("kind"), row.get("source")
    if not (isinstance(source, str) or (source is None and kind in ("skip", "windows_skip"))):
        return False
    if str(kind).startswith("windows_") and row.get("os") != "windows":
        return False
    if not (row.get("pr") is None or _is_int(row.get("pr"))) or not isinstance(
        row.get("fork"), bool
    ):
        return False
    if not isinstance(row.get("head"), str) or not _SHA.fullmatch(row["head"]):
        return False
    if not isinstance(row.get("date"), str) or not _STAMP.fullmatch(row["date"]):
        return False
    try:
        _when(row)
    except ValueError:
        return False
    if kind in ("skip", "windows_skip"):
        return isinstance(row.get("reason"), str)
    if kind == "windows_run":
        return (
            row.get("verdict") in ("select", "full")
            and row.get("trial") in TRIAL_SOURCES
            and _is_int(row.get("files"))
            and row["files"] >= 0
        )
    if kind == "windows_failure":
        return (
            isinstance(row.get("file"), str)
            and _FILE.fullmatch(row["file"]) is not None
            and row.get("label") in WINDOWS_LABELS
            and all(
                isinstance(row.get(k), bool) for k in ("in_run", "miss", "rerun_green", "main_red")
            )
            and _shard(row.get("poisoned_shard"))
        )
    if kind == "run":
        tiers = row.get("tiers")
        return (
            row.get("verdict") in ("select", "full")
            and isinstance(tiers, dict)
            and all(isinstance(t, str) and _TIER.fullmatch(t) for t in tiers)
            and all(_is_int(n) and n >= 0 for n in tiers.values())
            and _covered(row.get("covered", {})) is not None
            and all(measures.table(row.get(field, {})) is not None for field in measures.FIELDS)
        )
    if kind == "failure":
        tier = row.get("tier")
        return (
            isinstance(row.get("file"), str)
            and _FILE.fullmatch(row["file"]) is not None
            and (tier is None or (isinstance(tier, str) and _TIER.fullmatch(tier) is not None))
            and all(isinstance(row.get(k), bool) for k in ("miss", "rerun_green", "main_red"))
            and _shard(row.get("poisoned_shard"))
        )
    return False


def _shard(value: object) -> bool:
    """A failure row's `poisoned_shard`: absent or None, or the id of the job one error poisoned."""
    return value is None or (_is_int(value) and value > 0)


def read_ledger(path: Path) -> list[Row]:
    rows: list[Row] = []
    if not path.is_file():
        return rows
    with open(path, encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                row = None
            if not valid_row(row):
                raise ValueError(f"{path}:{number}: not a ledger row")
            rows.append(row)
    return rows


def current(rows: list[Row], since: str | None) -> list[Row]:
    """Each run's newest attempt per lane only, and only runs created on or after `since`.

    A Linux rerun whose Windows half is still unread keeps the older Windows rows.
    """
    linux, windows = recorded_lanes(rows)
    return [
        row
        for row in rows
        if row["attempt"] == (windows if _on_windows(row) else linux)[row["run"]]
        and (not since or str(row["date"])[:10] >= since)
    ]


def classify(rows: list[Row], window_days: float, notes: list[Row] | None = None) -> list[Row]:
    """The failure rows of `select` runs, each with its reasons and `diff_caused` set.

    Only a same-repository failure is evidence that a file fails elsewhere; under
    a `full` verdict it has no tier to fit, but it is evidence all the same.
    """
    select = {row["run"] for row in rows if row["kind"] == "run" and row["verdict"] == "select"}
    picked = [r for r in rows if r["kind"] == "failure" and r["run"] in select]
    return _marked(picked, rows, ("failure",), window_days, notes or [])


def classify_windows(
    rows: list[Row], window_days: float, notes: list[Row] | None = None
) -> list[Row]:
    """The Windows-only failure rows, marked as `classify` marks Linux ones.

    A same-repository failure of the file on either OS under another `source` is
    evidence it fails elsewhere.
    """
    picked = [r for r in rows if r["kind"] == "windows_failure"]
    return _marked(picked, rows, ("failure", "windows_failure"), window_days, notes or [])


def _marked(
    picked: list[Row], rows: list[Row], kinds: tuple[str, ...], days: float, notes: list[Row]
) -> list[Row]:
    by_file: dict[str, list[Row]] = {}
    for row in rows:
        # A poisoned shard's rows say one worker broke, not that each of their files fails.
        if row["kind"] in kinds and not row["fork"] and not row.get("poisoned_shard"):
            by_file.setdefault(row["file"], []).append(row)
    out = []
    for row in picked:
        shared = any(
            other["source"] != row["source"]
            and abs((_when(other) - _when(row)).total_seconds()) <= days * 86400
            for other in by_file.get(row["file"], ())
        )
        marks = {
            "shared": shared,
            "flake": causes.flake(row, by_file.get(row["file"], []), notes),
            "from_main": causes.from_main(row, notes),
        }
        caused = not (row["rerun_green"] or row["main_red"] or any(marks.values()))
        caused = caused and not row.get("poisoned_shard")
        one_off = caused and causes.one_off(row, by_file.get(row["file"], []))
        out.append({**row, **marks, "diff_caused": caused, "one_off": one_off})
    return out


def untiered(failures: list[Row]) -> list[Row]:
    """Same-repository failing files a `select` verdict gave no tier: they cannot be fitted."""
    return [row for row in failures if row["tier"] is None and not row["fork"]]


def wilson_upper(failures: int, trials: int) -> float:
    """The upper end of the two-sided 95% Wilson interval.

    1.0 with no trial, and for a count the interval is not defined on: as many
    failures as trials, or more, which only a ledger this script did not write holds.
    """
    if trials <= 0 or failures >= trials:
        return 1.0
    p = failures / trials
    centre = p + Z95 * Z95 / (2 * trials)
    margin = Z95 * math.sqrt(p * (1 - p) / trials + Z95 * Z95 / (4 * trials * trials))
    return min(1.0, (centre + margin) / (1 + Z95 * Z95 / trials))


def fit(rows: list[Row], failures: list[Row]) -> dict[str, Row]:
    """Per tier, from same-repository runs: files held, failures, the rate and its upper bound.

    The bound is rounded up, so rounding never makes a tier look safer than the data.
    """
    tiers: dict[str, Row] = {}

    def entry(tier: str) -> Row:
        return tiers.setdefault(tier, {"trials": 0, "failures": 0, "other": 0})

    for row in rows:
        if row["kind"] == "run" and row["verdict"] == "select" and not row["fork"]:
            for tier, count in row["tiers"].items():
                entry(tier)["trials"] += count
    for row in failures:
        if row["tier"] is not None and not row["fork"]:
            entry(row["tier"])["failures" if row["diff_caused"] else "other"] += 1
    for counts in tiers.values():
        below = counts["failures"] < counts["trials"]
        counts["rate"] = round(counts["failures"] / counts["trials"], 8) if below else 1.0
        counts["upper95"] = (
            math.ceil(wilson_upper(counts["failures"], counts["trials"]) * 1e8) / 1e8
        )
    return dict(sorted(tiers.items()))


def proposed_rates(tiers: dict[str, Row]) -> Row:
    """The fit in the scorer's rates shape: `{"schema": 1, "tiers": {tier: {rate, upper95}}}`."""
    return {
        "schema": VERDICT_SCHEMA,
        "tiers": {t: {"rate": c["rate"], "upper95": c["upper95"]} for t, c in tiers.items()},
    }


def _table(head: list[str], body: list[list[object]]) -> list[str]:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return lines + ["| " + " | ".join(cell(value) for value in line) + " |" for line in body]


def _where(row: Row) -> list[object]:
    pr = f"#{row['pr']}" if _is_int(row["pr"]) else row["source"]
    return [pr, row["head"][:12], row["run"], row["file"]]


def _covered_cell(covered: dict[str, int]) -> str:
    return " ".join(f"{cause}:{rows}" for cause, rows in sorted(covered.items()))


def summarize(rows: list[Row], failures: list[Row], tiers: dict[str, Row]) -> str:
    runs = [row for row in rows if row["kind"] == "run"]
    select = [row for row in runs if row["verdict"] == "select"]
    fitted = [row for row in select if not row["fork"]]
    days = [_when(row) for row in fitted]
    span = (max(days) - min(days)).total_seconds() / 86400 if days else 0.0
    skipped = Counter(row["reason"] for row in rows if row["kind"] == "skip")
    covered = {(row["run"], row["attempt"]): row.get("covered", {}) for row in runs}
    by_status = Counter(status for row in fitted for status in row.get("covered", {}))
    lines = [
        f"Runs fitted: {len(fitted)} with a `select` verdict; {len(runs) - len(select)} more "
        f"had a `full` verdict. Days of data: {span:.1f}. "
        f"Fork runs, reported but not fitted: {len(select) - len(fitted)}.",
        f"Runs excluded: {sum(skipped.values())}"
        + "".join(f"; {cell(reason)}: {n}" for reason, n in sorted(skipped.items()))
        + ".",
        "Fitted runs by what their verdict covered, a status of a docs or frontend path, "
        f"an added test file or module (a run counts under each it has): none {sum(1 for r in fitted if not r.get('covered'))}"
        + "".join(f"; {cell(status)}: {n}" for status, n in sorted(by_status.items()))
        + ".",
        "",
    ]
    unfitted = untiered(failures)
    if unfitted:
        lines += [
            f"**Failing files a `select` verdict gave no tier: {len(unfitted)}. "
            "No rates are proposed while the ledger holds one.**",
            "",
            *_table(["PR", "Head", "Run", "File"], [_where(row) for row in unfitted]),
            "",
        ]
    lines += _table(
        ["Tier", "Files held", "Diff-caused failures", "Other failures", "Rate", "Upper 95%"],
        [
            [t, c["trials"], c["failures"], c["other"], f"{c['rate']:.8f}", f"{c['upper95']:.8f}"]
            for t, c in tiers.items()
        ],
    )
    measured = measures.rows(fitted)
    lines += ["", measures.HEAD, "", *_table(measures.COLUMNS, measured)] if measured else []
    misses = causes.events([row for row in failures if row["miss"]])
    groups = [
        ("Misses caused by the diff", [r for r in misses if r["diff_caused"] and not r["fork"]]),
        ("Misses not caused by it", [r for r in misses if not r["diff_caused"] and not r["fork"]]),
        ("Misses on fork runs, reported and not fitted", [r for r in misses if r["fork"]]),
    ]
    for title, picked in groups:
        lines += ["", causes.miss_line(title, picked, failures, picked is groups[0][1])]
        if picked:
            body = [
                [
                    *_where(row),
                    row["tier"],
                    causes.reasons(row),
                    _covered_cell(covered.get((row["run"], row["attempt"]), {})),
                ]
                for row in picked
            ]
            head = ["PR", "Head", "Run", "File", "Tier", "Not diff-caused", "Covered paths"]
            lines += ["", *_table(head, body)]
    return "\n".join(lines)


def windows_status(rows: list[Row], failures: list[Row], now: datetime) -> Row:
    """The auto-off line: same-repository trials and diff-caused misses in the last window."""

    def recent(row: Row) -> bool:
        return (now - _when(row)).total_seconds() <= WINDOWS_STATUS_DAYS * 86400

    trials = [r for r in rows if r["kind"] == "windows_run" and not r["fork"] and recent(r)]
    can_miss = sum(1 for r in trials if r["verdict"] == "select")
    misses = sum(
        1 for r in failures if r["miss"] and r["diff_caused"] and not r["fork"] and recent(r)
    )
    return {
        "windows_selection_ok": misses < WINDOWS_MISS_BAR and can_miss >= WINDOWS_MIN_TRIALS,
        "window_days": WINDOWS_STATUS_DAYS,
        "diff_caused_windows_misses": misses,
        "trials": len(trials),
        "trials_that_can_miss": can_miss,
        "bar": WINDOWS_MISS_BAR,
    }


def summarize_windows(rows: list[Row], failures: list[Row], status: Row) -> str:
    """The Windows section: its own trials, misses and days, never mixed into a Linux number."""
    trials = [row for row in rows if row["kind"] == "windows_run" and not row["fork"]]
    days = [_when(row) for row in trials]
    span = (max(days) - min(days)).total_seconds() / 86400 if days else 0.0
    sources = Counter(row["trial"] for row in trials)
    can_miss = sum(1 for row in trials if row["verdict"] == "select")
    source_of = {row["run"]: row["trial"] for row in rows if row["kind"] == "windows_run"}
    skipped = Counter(row["reason"] for row in rows if row["kind"] == "windows_skip")
    shown = causes.events([row for row in failures if not row["fork"]])
    labels = Counter("poisoned_shard" if r.get("poisoned_shard") else r["label"] for r in shown)
    lines = [
        "## Windows",
        "",
        f"Windows trials: {len(trials)}"
        + "".join(f"; {source}: {sources[source]}" for source in TRIAL_SOURCES)
        + f". Days of data: {span:.1f}.",
        f"Windows trials that can show a miss (a `select` Windows verdict): {can_miss}.",
        "Not read, so not a trial: a green push, and a green run whose verdicts are both `full`.",
        f"Windows runs excluded: {sum(skipped.values())}"
        + "".join(f"; {cell(reason)}: {n}" for reason, n in sorted(skipped.items()))
        + ".",
        f"Windows-only failures: {sum(labels.values())}"
        + "".join(f"; {label}: {labels[label]}" for label in (*WINDOWS_LABELS, "poisoned_shard"))
        + ".",
    ]
    misses = causes.events([row for row in failures if row["miss"]])
    groups = [
        ("Windows misses caused by the diff", [r for r in misses if r["diff_caused"]]),
        ("Windows misses not caused by it", [r for r in misses if not r["diff_caused"]]),
    ]
    for title, picked in groups:
        same = [row for row in picked if not row["fork"]]
        lines += [
            "",
            f"{title}: {len(same)}; on fork runs, not counted: {len(picked) - len(same)}.",
        ]
        if picked:
            body = [
                [
                    *_where(row),
                    row["label"],
                    source_of.get(row["run"], ""),
                    "fork" if row["fork"] else "",
                    causes.reasons(row),
                    "one_off" if row["one_off"] else "",
                ]
                for row in picked
            ]
            head = ["PR", "Head", "Run", "File", "Label", "Source", "Fork", "Not diff-caused"]
            head.append("Note")
            lines += ["", *_table(head, body)]
    return "\n".join(lines + ["", json.dumps(status, sort_keys=True)])


def _day(value: str) -> str:
    if not _DAY.fullmatch(value):
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD")
    return value


def _artifact(value: str) -> str:
    if not _ARTIFACT.fullmatch(value):
        raise argparse.ArgumentTypeError("expected an artifact name of letters, digits, . _ -")
    return value


def _with_spans(path: Path | None, notes: list[Row], saw: causes.Seen, now: datetime) -> list[Row]:
    """`notes` with the spans of the issues this pass listed; unchanged when no notes are kept."""
    if path is None:
        return notes
    spans = causes.issue_spans(saw.issues, shadow.watch_module(), red_skip.LABEL, now)
    return causes.merge_notes(notes, spans, now)


def _keep_notes(
    path: Path | None, notes: list[Row], now: datetime, settled: bool, ok: bool | None
) -> list[Row]:
    """`notes` with this pass's own note, written to `path`: what a later pass starts from."""
    if path is None:
        return notes
    notes = causes.merge_notes(notes, [causes.pass_note(now, settled, ok)], now)
    causes.write_notes(path, notes)
    return notes


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--ledger", required=True, help="JSONL ledger to read and append to")
    parser.add_argument("--rates-out", required=True, help="where the proposed tier rates go")
    parser.add_argument("--summary-out", help="where the markdown summary goes (always printed)")
    parser.add_argument("--limit", type=int, default=50, help="run attempts to record; 0 reports")
    parser.add_argument("--since", type=_day, help="only runs created on or after YYYY-MM-DD")
    parser.add_argument("--window-days", type=float, default=3.0, help="the `shared` window")
    parser.add_argument("--artifact", type=_artifact, default="test-selection-verdict")
    parser.add_argument("--verdict-dir", help="verdicts scored offline, <run id>.json each")
    parser.add_argument("--root", default=str(REPO_ROOT))
    parser.add_argument(
        "--no-windows", dest="windows", action="store_false", help="read no Windows shard"
    )
    parser.add_argument("--windows-status-out", help="where the Windows auto-off JSON goes")
    parser.add_argument(
        "--notes",
        help="JSONL of main-red spans and settled passes, read and kept beside the ledger",
    )
    parser.add_argument(
        "--max-calls", type=int, default=0, help="gh calls this pass makes at most; 0: no limit"
    )
    parser.add_argument(
        "--reserve",
        type=int,
        default=0,
        help="REST requests the hour's pool must keep; the pass does not start, and stops, "
        "under it; 0: not checked",
    )
    args = parser.parse_args(argv)
    ledger_path = Path(args.ledger)
    root = Path(args.root)
    budget = Budget(args.max_calls, args.reserve, root)
    now = now or datetime.now(timezone.utc)
    notes_path = Path(args.notes) if args.notes else None
    notes = causes.read_notes(notes_path) if notes_path else []
    unread_path = notes_path.with_name(causes.UNREAD_NAME) if notes_path else None
    saw = causes.Seen(unread_path if args.limit > 0 else None, now, args.since)
    new: list[Row] = []
    kept = 0
    try:
        ledger = read_ledger(ledger_path)
        refused = budget.refusal() if args.limit > 0 else None
        if refused:
            print(f"not started: {refused}", file=sys.stderr)
            return EXIT_REFUSED
        with budget.counting():
            try:
                for number, fresh in enumerate(
                    (
                        collect(args, recorded_lanes(ledger), root, budget, saw)
                        if args.limit > 0
                        else []
                    ),
                    1,
                ):
                    new += fresh
                    if number % KEEP_EVERY_RUNS == 0:
                        append_rows(ledger_path, new[kept:])
                        kept = len(new)
            finally:
                # What was read is kept, whatever ended the pass.
                append_rows(ledger_path, new[kept:])
    except (ValueError, subprocess.CalledProcessError) as error:
        print(f"stopped after {budget.spent} calls, {len(new)} rows kept: {error}", file=sys.stderr)
        if args.limit > 0:
            _keep_notes(notes_path, _with_spans(notes_path, notes, saw, now), now, False, None)
        return EXIT_NOT_RECORDED
    print(f"gh calls this pass: {budget.spent}", file=sys.stderr)
    rows = current(ledger + new, args.since)
    if args.limit > 0:
        notes = _with_spans(notes_path, notes, saw, now)
    failures = classify(rows, args.window_days, notes)
    tiers = fit(rows, failures)
    text = summarize(rows, failures, tiers)
    if args.windows:
        on_windows = classify_windows(rows, args.window_days, notes)
        status = windows_status(rows, on_windows, now)
        if args.limit > 0 and notes_path:
            # `--since` narrows this report; the answer a later pass may hold is of
            # the whole ledger, like the report that reads the notes.
            whole = current(ledger + new, None)
            kept = windows_status(whole, classify_windows(whole, args.window_days, notes), now)
            notes = _keep_notes(notes_path, notes, now, not saw.left, kept["windows_selection_ok"])
        if notes_path:
            status = causes.settle(status, notes, now)
        text += "\n\n" + summarize_windows(rows, on_windows, status)
        if args.windows_status_out:
            Path(args.windows_status_out).write_text(json.dumps(status) + "\n", encoding="utf-8")
    elif args.limit > 0:
        _keep_notes(notes_path, notes, now, not saw.left, None)
    text += "\n\n" + said if (said := causes.unread_summary(unread_path)) else ""
    if args.summary_out:
        Path(args.summary_out).write_text(text + "\n", encoding="utf-8")
    print(text)
    if untiered(failures):
        print("no rates written: a failing file has no tier", file=sys.stderr)
        return EXIT_WITHHELD
    Path(args.rates_out).write_text(
        json.dumps(proposed_rates(tiers), indent=2) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
