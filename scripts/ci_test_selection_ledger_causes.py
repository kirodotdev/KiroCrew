#!/usr/bin/env python3
"""Beside the miss ledger's rows: flakes, main-red spans, poisoned shards, settled passes.

`scripts/ci_test_selection_ledger.py` decides whether a failure was caused by
its pull request's diff. Four of its answers need more than the failure's own
row, and this module holds them, with what a pass knows of the runs it could not
read. It reads nothing from GitHub itself.

`flake`. A file is flaky when a shard that failed it ended green on a rerun of
the same head (`rerun_green`). A failure of that file under ANOTHER `source`
within `FLAKE_DAYS` is then labelled `flake`. A rerun under the failure's own
`source` clears nothing here: a diff that makes a test flaky is that diff's
doing. A Windows failure is a `flake` too when the Windows shard retry passed
a test of its file on another branch at another head within `FLAKE_DAYS`. Such
a shard ends green, so its only trace is the retry's record
(`scripts/ci_shard_retry_ledger.py`), which is kept a week: the night script
writes each pass the records hold to the notes as a `retried` note, kept as
long as a span. A branch is compared by its name alone, because the ledger
names a repository by its id and the record by its name: a branch of the
failure's name in any repository is its own, which keeps a miss counted rather
than cleared. Only a record of the repository's own branches counts: a fork's
workflow writes its own record, and no fork row is evidence. A Linux failure is
not cleared this way, as no Windows rerun clears one.

`from_main`. The watcher's main-red issue names the test files that are red on
`main`, from its first red run until it closes. A pass that runs after the
issue closed, or before it was filed, sees no open issue, so each pass writes
what the issues it listed say to the notes file and the report reads the spans
from there: a failure is `from_main` when a span names its file, its run is no
older than the span's first red run, and it was created no later than the
span's close. Only an issue the watcher wrote counts, read with the watcher's
own checks; an issue or a field that does not read as one adds no span.

`settled`. A pass reads newest runs first and stops at its budget, so the
evidence that clears a failure may sit in a run it has not reached. A pass is
settled when GitHub listed its runs whole and it left none that still needed
reading unread; a run the ledger already holds leaves nothing. The answer a
pass keeps is of the whole ledger, whatever days it listed. On an unsettled pass the Windows
auto-off line holds what the newest settled pass said, when that pass is no
older than `SETTLED_WITHIN`; with none that recent it is judged on the rows as
they stand, so a ledger that never settles cannot keep selection on.

`one_off`. A Windows miss counted as caused by the diff, whose run was never
rerun and whose file no other run failed within `FLAKE_DAYS`, is noted
`one_off`. The note is for display: it clears nothing and changes no count,
and a person reads the row.

`poisoned_shard`. One bad instant on one worker can turn every later test of a
shard into a setup error, so that one cause writes a failure row for each of
hundreds of files. A failed shard job is poisoned when it fails at least
`POISONED_FILES` test files, at least `POISONED_SHARE` of its messages are one
text once numbers and addresses are masked, and another shard of its OS in the
same attempt ended green or failed without that text: a break that shows in
every shard stays the diff's. A file that only poisoned jobs failed carries the
id of one such job in its row. The row stays in the ledger, is not caused by the
diff and is no evidence that its file fails elsewhere, and the summary's miss
tables and Windows-only failure count show the job as one event. It is decided
when the run is read, from the messages the pass already holds: a job whose
messages `gh` did not give whole leaves its run unread or excluded, so it labels
nothing, and an empty message is no text.

The notes file is JSONL beside the ledger, one object per line:

    {"kind": "main_red", "issue", "first_run", "closed", "files", "date"}
    {"kind": "retried", "file", "branch", "head", "date"}
    {"kind": "pass", "date", "settled", "ok"}

`date` is when a pass last listed the issue, or ended, and of a `retried` note
when the retry's record was uploaded. The file is data: every line is checked,
and a file with one line that does not read as a note, or over
`MAX_NOTES_BYTES`, is read as no notes at all. No note then labels a failure
and no pass counts as settled.

Unread runs. A read `gh` fails leaves its run for a later pass, and a run left
unread keeps a pass from being settled. Three things keep one stubborn run from
doing that for as long as it is listed:

* what `gh` said of a failed read (`status_of`: `HTTP 502`, `rate limit`,
  `no status`) is kept at the place the read of the run stops, so the pass
  prints the error that stopped it: a listing error of an attempt that was
  passed over, or of one asked for only to see whether it lists, is not it;
* `attempts_read`: when the newest attempt of a run answers a server error
  (`HTTP 5xx`) to its job listing and the run ended in success, the attempts
  below it are read. Success means every job the unlisted attempts ran again
  ended green, so a shard that failed below counts as green on a rerun. A run
  that did not end in success is not read this way: what its unlisted attempts
  failed is unknown. Nor is one whose listing failed any other way (a spent
  limit, no status): that may pass, and a run read from below is not read again;
* a run that answered a server error on passes of `BACKSTOP_NIGHTS` different
  nights is given up on: it stops keeping a pass from being settled, it is
  tried once a night instead of on every pass, and the summary lists it by id
  and status. It is fitted as usual the night it reads.

They are kept in `unread.jsonl` beside the ledger, a file of its own so that
nothing that reads the notes file meets a line it does not know:

    {"run", "attempt", "created", "status", "nights", "tried", "through"}

`nights` is the UTC days a pass met a server error on the run, `tried` when it
was last asked for, and `through` the attempt a read stopped at when the newest
would not list (0: not read). A line that does not read as one is passed over.
A run leaves the file when it is read whole, or when no pass lists it any
more: its day is before the first day the pass lists (`--since`), or, for a
pass given no first day, it is over `UNREAD_DAYS` old.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

Row = dict[str, Any]

FLAKE_DAYS = 14.0
SETTLED_WITHIN = timedelta(hours=36)
# Days a closed span is kept: the ledger's own.
SPAN_DAYS = 90
# Days a pass note is kept: several times `SETTLED_WITHIN`.
PASS_DAYS = 7
MAX_NOTES_BYTES = 8 * 1024 * 1024
MAX_SPAN_FILES = 100
# The newest `retried` notes kept, about 1 MB at real name lengths: a flood of records
# stays far under `MAX_NOTES_BYTES`, where the notes would label nothing at all.
MAX_RETRIED = 5000
MAX_NAME_CHARS = 255
# The order a row's reasons are listed in.
REASONS = ("rerun_green", "poisoned_shard", "flake", "main_red", "from_main", "shared")
# Read from the data: the largest ordinary failure held 6 files a run, one flooded shard 558.
POISONED_FILES = 50
POISONED_SHARE = 0.9
_NUMBER = re.compile(r"0x[0-9a-f]+|\d+", re.IGNORECASE)
_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
_FILE = re.compile(r"[A-Za-z0-9_./-]{1,300}\.py")
UNREAD_NAME = "unread.jsonl"
# Nights of server errors after which a run stops keeping a pass from being settled.
BACKSTOP_NIGHTS = 2
# Days an unread run is kept by a pass that was given no first day to list.
UNREAD_DAYS = 14.0
MAX_UNREAD_NIGHTS = 60
_HTTP = re.compile(r"\(HTTP (\d{3})\)")
_STATUS = re.compile(r"HTTP \d{3}|rate limit|no status")
_DAY = re.compile(r"\d{4}-\d\d-\d\d")
# The answers that will not change: the resource may not be read, or is gone.
_FINAL = ("HTTP 403", "HTTP 404", "HTTP 410")


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _is_stamp(value: object) -> bool:
    if not isinstance(value, str) or not _STAMP.fullmatch(value):
        return False
    try:
        _when(value)
    except ValueError:
        return False
    return True


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def valid_note(row: object) -> bool:
    """Whether one parsed line of the notes file has the shape this module writes."""
    if not isinstance(row, dict) or not _is_stamp(row.get("date")):
        return False
    if row.get("kind") == "pass":
        return isinstance(row.get("settled"), bool) and (
            row.get("ok") is None or isinstance(row.get("ok"), bool)
        )
    if row.get("kind") == "main_red":
        files = row.get("files")
        return (
            _count(row.get("issue"))
            and _count(row.get("first_run"))
            and (row.get("closed") is None or _is_stamp(row.get("closed")))
            and isinstance(files, list)
            and len(files) <= MAX_SPAN_FILES
            and all(isinstance(name, str) and _FILE.fullmatch(name) for name in files)
        )
    if row.get("kind") == "retried":
        file, branch, head = row.get("file"), row.get("branch"), row.get("head")
        return (
            isinstance(file, str)
            and bool(_FILE.fullmatch(file))
            and all(isinstance(v, str) and 0 < len(v) <= MAX_NAME_CHARS for v in (branch, head))
        )
    return False


def read_notes(path: Path) -> list[Row]:
    """The notes at `path`; none when it is missing or any part of it is not a note."""
    if not path.is_file():
        return []
    try:
        if path.stat().st_size > MAX_NOTES_BYTES:
            raise ValueError(f"over {MAX_NOTES_BYTES} bytes")
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
        if not all(valid_note(row) for row in rows):
            raise ValueError("a line is not a note")
    except (OSError, ValueError, RecursionError) as error:
        print(f"the notes are not read, so they label nothing: {error}", file=sys.stderr)
        return []
    return rows


def write_notes(path: Path, rows: list[Row]) -> None:
    """Replace the notes file whole, so no reader sees a half-written line."""
    text = "".join(json.dumps(row, allow_nan=False, sort_keys=True) + "\n" for row in rows)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(text, encoding="utf-8")
    os.replace(partial, path)


def issue_spans(issues: object, watch: Any, label: str, now: datetime) -> list[Row]:
    """A `main_red` note for each listed issue the watcher wrote, open or closed.

    `watch` is the watcher's module: its author check, title prefixes and state
    record decide what is the watcher's. An issue that fails one of them, a
    closed one with no close time, and a file name that is not a test path are
    left out.
    """
    spans: list[Row] = []
    for issue in issues if isinstance(issues, list) else []:
        if not isinstance(issue, dict) or "pull_request" in issue:
            continue
        labels = issue.get("labels")
        if not isinstance(labels, list) or not any(
            isinstance(lab, dict) and lab.get("name") == label for lab in labels
        ):
            continue
        if not watch.is_watcher_author(issue.get("user")):
            continue
        if not str(issue.get("title", "")).startswith(watch.TITLE_PREFIXES):
            continue
        state = watch.parse_state(str(issue.get("body") or ""))
        closed = issue.get("closed_at") if issue.get("state") == "closed" else None
        if state is None or issue.get("state") not in ("open", "closed"):
            continue
        if issue.get("state") == "closed" and not _is_stamp(closed):
            continue
        files = sorted({str(nodeid).split("::", 1)[0] for nodeid in state["failures"]})
        span = {
            "kind": "main_red",
            "issue": issue.get("number"),
            "first_run": state["first_run_id"],
            "closed": closed,
            "files": [name for name in files if _FILE.fullmatch(name)][:MAX_SPAN_FILES],
            "date": stamp(now),
        }
        if valid_note(span):
            spans.append(span)
    return spans


def merge_notes(old: list[Row], fresh: list[Row], now: datetime) -> list[Row]:
    """`old` with `fresh` laid over it, less what is too old to matter.

    One span an issue: what the newest pass listed says when it started and
    closed, and the files are every file a pass saw it name, since the watcher
    rewrites the list on each red run of `main`. A `retried` note is kept once,
    for as long as a span, the newest `MAX_RETRIED` of them.
    """
    spans: dict[int, Row] = {}
    retried: dict[tuple[str, ...], Row] = {}
    passes: list[Row] = []
    for row in [*old, *fresh]:
        if row["kind"] == "pass":
            passes.append(row)
            continue
        if row["kind"] == "retried":
            retried[(row["date"], row["file"], row["branch"], row["head"])] = row
            continue
        held = spans.get(row["issue"])
        files = sorted({*(held["files"] if held else ()), *row["files"]})[:MAX_SPAN_FILES]
        spans[row["issue"]] = {**row, "files": files}
    kept = [
        span
        for _issue, span in sorted(spans.items())
        if now - _when(span["closed"] or span["date"]) <= timedelta(days=SPAN_DAYS)
    ]
    passed = [
        retried[key]
        for key in sorted(retried)
        if now - _when(retried[key]["date"]) <= timedelta(days=SPAN_DAYS)
    ][-MAX_RETRIED:]
    recent = [row for row in passes if now - _when(row["date"]) <= timedelta(days=PASS_DAYS)]
    return kept + passed + sorted(recent, key=lambda row: str(row["date"]))


def pass_note(now: datetime, settled: bool, ok: bool | None) -> Row:
    return {"kind": "pass", "date": stamp(now), "settled": settled, "ok": ok}


def from_main(row: Row, notes: list[Row]) -> bool:
    """Whether a main-red span names the failure's file and holds its run."""
    return any(
        note["kind"] == "main_red"
        and row["file"] in note["files"]
        and row["run"] >= note["first_run"]
        and (note["closed"] is None or str(row["date"]) <= note["closed"])
        for note in notes
    )


def flake(
    row: Row, same_file: list[Row], notes: list[Row] | None = None, days: float = FLAKE_DAYS
) -> bool:
    """Whether another `source` failed the file and passed it on a rerun, within `days`;
    or, of a Windows failure, a `retried` note passed its file on another branch and head."""
    at = _when(str(row["date"]))
    branch = str(row["source"]).split(":", 1)[-1]

    def near(when: object) -> bool:
        return abs((_when(str(when)) - at).total_seconds()) <= days * 86400

    return any(
        other["rerun_green"] and other["source"] != row["source"] and near(other["date"])
        for other in same_file
    ) or (
        row["kind"] == "windows_failure"
        and any(
            note["kind"] == "retried"
            and note["file"] == row["file"]
            and note["branch"] != branch
            and note["head"] != row["head"]
            and near(note["date"])
            for note in notes or ()
        )
    )


def retried_notes(rows: Iterable[Row], repo: str) -> list[Row]:
    """A `retried` note for each of `rows`, the `retries.jsonl` rows that passed their retry.

    Only a row of a branch of `repo` gives one, not a fork's, and only when its node id
    names a test path. A Linux shard's row gives none: a note clears a Windows failure,
    and a Linux pass says nothing of Windows.
    """
    notes = []
    for one in rows:
        branch = one.get("branch")
        owner, _, name = branch.partition(":") if isinstance(branch, str) else ("", "", "")
        if owner != repo or str(one.get("shard") or "").startswith("linux-"):
            continue
        note = {
            "kind": "retried",
            "file": str(one["nodeid"]).split("::", 1)[0],
            "branch": name,
            "head": one["head_sha"],
            "date": one["created"],
        }
        if valid_note(note):
            notes.append(note)
    return notes


def one_off(row: Row, same_file: list[Row], days: float = FLAKE_DAYS) -> bool:
    """Whether a Windows miss was never rerun and no other run failed its file within `days`."""
    at = _when(str(row["date"]))
    return (
        row["kind"] == "windows_failure"
        and row["miss"]
        and row["attempt"] == 1
        and not any(
            other["run"] != row["run"]
            and abs((_when(str(other["date"])) - at).total_seconds()) <= days * 86400
            for other in same_file
        )
    )


def poisoned(shards: list[Row], held: dict[int, dict[str, str]]) -> set[int]:
    """The failed jobs among one attempt's shards of one OS that one setup error poisoned.

    `held` is each failed job's `{node id: message}`, as the pass read it.
    """
    texts = {job: [_NUMBER.sub("#", said) for said in got.values()] for job, got in held.items()}
    found: set[int] = set()
    for shard in shards:
        got = held.get(shard["id"], {})
        if len({nodeid.split("::", 1)[0] for nodeid in got}) < POISONED_FILES:
            continue
        ((text, count),) = Counter(texts[shard["id"]]).most_common(1)
        if not text or count < POISONED_SHARE * len(got):
            continue
        if any(
            other["id"] != shard["id"]
            and (
                other["conclusion"] == "success"
                or (other["id"] in texts and text not in texts[other["id"]])
            )
            for other in shards
        ):
            found.add(shard["id"])
    return found


def events(rows: list[Row]) -> list[Row]:
    """`rows` with the rows of each poisoned shard folded into one, its file cell their count."""
    count = Counter(row.get("poisoned_shard") for row in rows)
    out: list[Row] = []
    for row in rows:
        shard = row.get("poisoned_shard")
        if not shard:
            out.append(row)
        elif count[shard]:
            # One line for the job: no single file's tier or label speaks for it.
            out.append(
                {**row, "file": f"{count[shard]} files of job {shard}", "tier": "", "label": ""}
            )
            count[shard] = 0
    return out


def miss_line(title: str, misses: list[Row], failures: list[Row], by_run: bool) -> str:
    """A summary line of misses: their count, and with `by_run` the runs they fall in."""
    return f"{title}: {len(misses)}." + (run_outcomes(misses, failures) if by_run else "")


def run_outcomes(misses: list[Row], failures: list[Row]) -> str:
    """The runs `misses` fall in, and what selection would have left each of them, as one sentence.

    A run counts once however many files it missed. A run stays red when a file selection
    would have run failed too and did not pass on a rerun; otherwise it would have gone green,
    and the sentence names it. A rerun run's rows hold the failures of every attempt under its
    newest one, so they cannot say whether that selected file failed in the last attempt: such
    a run is named apart, to be read by hand. Empty when there is no miss.
    """
    runs = sorted(
        {(str(row["run"]), str(row["attempt"])) for row in misses},
        key=lambda key: (len(key[0]), key[0]),
    )
    if not runs:
        return ""
    held = {
        (str(row["run"]), str(row["attempt"]))
        for row in failures
        if not row.get("miss") and not row.get("rerun_green")
    }
    green = [key for key in runs if key not in held]
    by_hand = [key for key in runs if key in held and key[1] != "1"]
    red = len(runs) - len(green) - len(by_hand)
    noun = "run" if len(runs) == 1 else "runs"
    text = (
        f" In {len(runs)} {noun}: {red} stayed red (a selected file failed too),"
        f" {len(green)} would have gone green{_named(green)}"
    )
    if by_hand:
        text += f", {len(by_hand)} rerun to read by hand{_named(by_hand)}"
    return text + "."


def _named(keys: list[tuple[str, str]]) -> str:
    """The runs of `keys` in brackets, or nothing for none."""
    return f" ({', '.join(f'run {run}' for run, _ in keys)})" if keys else ""


def reasons(row: Row) -> str:
    """The reasons a classified row is not diff-caused, as one table cell."""
    named = [key for key in REASONS if row.get(key)]
    if "main_red" in named and "from_main" in named:
        named.remove("from_main")
    return ", ".join(named)


def settle(status: Row, notes: list[Row], now: datetime) -> Row:
    """`status` with `settled`, holding the newest settled pass's answer on an unsettled one."""
    passes = sorted((n for n in notes if n["kind"] == "pass"), key=lambda n: str(n["date"]))
    out = {**status, "settled": bool(passes) and passes[-1]["settled"]}
    if out["settled"]:
        return out
    for note in reversed(passes):
        recent = now - _when(note["date"]) <= SETTLED_WITHIN
        if note["settled"] and isinstance(note["ok"], bool) and recent:
            return {**out, "windows_selection_ok": note["ok"], "held_from": note["date"]}
    return out


def status_of(error: BaseException) -> str:
    """What `gh` said of a read it failed: `HTTP <code>`, `rate limit`, or `no status`."""
    return status_of_text(
        f"{getattr(error, 'stderr', '') or ''} {getattr(error, 'output', '') or ''}"
    )


def status_of_text(said: str) -> str:
    """`status_of`, of the words `gh` ended with."""
    if "rate limit" in said.lower():
        return "rate limit"
    found = _HTTP.search(said)
    return f"HTTP {found.group(1)}" if found else "no status"


def refused(error: BaseException) -> bool:
    """Whether `gh` said the resource may not be read or is gone, and not a spent limit."""
    return status_of(error) in _FINAL


# What `gh` said each time the read of the run in hand stopped, in the order it happened.
_failed: list[str] = []


def unread(error: BaseException) -> None:
    """Keep what `gh` said of a failed read; the answer is None, a read to make again."""
    _failed.append(status_of(error))


class Attempts:
    """The job listings of one run, an attempt at a time, each asked for once.

    `read` gives an attempt's jobs and raises when `gh` fails. Called with an
    attempt it gives the jobs, or None when they would not list; `status` then
    holds what `gh` said. `through` and `of` are the attempt a read stopped at
    and the run's newest, set by `attempts_read`.
    """

    def __init__(self, read: Callable[[int], list[Row]]) -> None:
        self._read = read
        self._jobs: dict[int, list[Row] | None] = {}
        self.status: dict[int, str] = {}
        self.through = self.of = 0

    def __call__(self, attempt: int) -> list[Row] | None:
        if attempt not in self._jobs:
            try:
                self._jobs[attempt] = self._read(attempt)
            except subprocess.CalledProcessError as error:
                self._jobs[attempt] = None
                self.status[attempt] = status_of(error)
        return self._jobs[attempt]


def attempts_read(
    listing: Callable[[int], list[Row] | None], run: Row
) -> Iterator[list[Row] | None]:
    """The jobs of each attempt to read, oldest first; None for one `gh` could not list.

    Every attempt is read, but for a run that ended in success whose newest
    attempts answer a server error: those are passed over, down to the newest
    that does not. Only an `Attempts` listing says what `gh` answered, so any
    other listing is read whole.
    """
    last = int(run.get("run_attempt") or 1)
    top = last
    if isinstance(listing, Attempts):
        if run.get("conclusion") == "success":
            while top > 1 and listing(top) is None and _server_error(listing.status[top]):
                top -= 1
        listing.through, listing.of = top, last
    for attempt in range(1, top + 1):
        jobs = listing(attempt)
        if jobs is None and isinstance(listing, Attempts):
            # The read stops here: this listing's answer is why.
            _failed.append(listing.status[attempt])
        yield jobs


def _server_error(status: str) -> bool:
    return status.startswith("HTTP 5")


def passed_over(listing: object) -> bool:
    """Whether a read stopped below the newest attempt of a run that ended in success."""
    return isinstance(listing, Attempts) and 0 < listing.through < listing.of


def valid_unread(row: object) -> bool:
    """Whether one parsed line of the unread file has the shape this module writes."""
    if not isinstance(row, dict):
        return False
    nights = row.get("nights")
    through = row.get("through")
    return (
        _count(row.get("run"))
        and _count(row.get("attempt"))
        and _is_stamp(row.get("created"))
        and _is_stamp(row.get("tried"))
        and isinstance(row.get("status"), str)
        and _STATUS.fullmatch(row["status"]) is not None
        and isinstance(nights, list)
        and len(nights) <= MAX_UNREAD_NIGHTS
        and all(isinstance(night, str) and _DAY.fullmatch(night) for night in nights)
        and isinstance(through, int)
        and not isinstance(through, bool)
        and 0 <= through < row["attempt"]
    )


def read_unread(path: Path | None) -> dict[int, Row]:
    """The unread runs kept at `path`, by run id; a line that is not one is passed over."""
    kept: dict[int, Row] = {}
    if path is None or not path.is_file():
        return kept
    try:
        if path.stat().st_size > MAX_NOTES_BYTES:
            raise ValueError(f"over {MAX_NOTES_BYTES} bytes")
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError) as error:
        print(f"the unread runs are not read, so none is given up on: {error}", file=sys.stderr)
        return kept
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if valid_unread(row):
            kept[row["run"]] = row
    return kept


def given_up(row: Row) -> bool:
    """Whether a run answered a server error on enough nights to stop holding a pass open."""
    return row["through"] == 0 and len(row["nights"]) >= BACKSTOP_NIGHTS


class Seen:
    """What a pass saw beside its rows: the main-red issues, and the runs it left unread.

    `left` holds a line for everything that keeps the pass from being settled.
    `path` is the unread file, read here and written by `keep`; with none, no
    run is given up on and nothing is kept.
    """

    def __init__(
        self, path: Path | None = None, now: datetime | None = None, since: str | None = None
    ) -> None:
        self.issues: object = None
        self.left: list[str] = []
        self.path = path
        self.now = now
        # The first UTC day the pass lists, when it was given one.
        self.since = since
        self.unread = read_unread(path)
        _failed.clear()

    def _today(self) -> str:
        return stamp(self.now)[:10] if self.now else ""

    def skip(self, key: Row) -> bool:
        """Whether a run given up on was already tried tonight: it costs no call."""
        _failed.clear()
        row = self.unread.get(key["run"])
        return (
            row is not None
            and row["attempt"] == key["attempt"]
            and given_up(row)
            and row["tried"][:10] == self._today()
        )

    def could_not(self, key: Row, listing: object) -> str:
        """Record a run this pass could not read; what `gh` said, for the pass to print."""
        status = (_failed or ["no status"])[-1]
        if self.now is None or not _count(key.get("run")) or not _is_stamp(key.get("date")):
            self.left.append(f"run {key['run']} could not be read ({status})")
            return status
        held = self.unread.get(key["run"])
        if held is None or held["attempt"] != key["attempt"] or held["through"]:
            held = {"nights": []}
        nights = set(held["nights"])
        if _server_error(status):
            nights.add(self._today())
        row = {
            "run": key["run"],
            "attempt": key["attempt"],
            "created": key["date"],
            "status": status,
            "nights": sorted(nights)[-MAX_UNREAD_NIGHTS:],
            "tried": stamp(self.now),
            "through": 0,
        }
        self.unread[key["run"]] = row
        if not given_up(row):
            self.left.append(f"run {key['run']} could not be read ({status})")
        return status

    def was_read(self, key: Row, listing: object) -> str:
        """Forget a run that was read; the line to print when it was read below its newest attempt."""
        self.unread.pop(key["run"], None)
        if not (passed_over(listing) and isinstance(listing, Attempts) and self.now):
            return ""
        status = listing.status.get(listing.of, "no status")
        row = {
            "run": key["run"],
            "attempt": key["attempt"],
            "created": key["date"],
            "status": status,
            "nights": [],
            "tried": stamp(self.now),
            "through": listing.through,
        }
        if valid_unread(row):
            self.unread[key["run"]] = row
        return (
            f"run {key['run']}: attempt {listing.of} would not list ({status}); "
            f"read through attempt {listing.through}"
        )

    def keep(self) -> None:
        """Write the unread runs this pass ends with, less those no pass lists any more."""
        if self.path is None or self.now is None:
            return
        oldest = self.since or stamp(self.now - timedelta(days=UNREAD_DAYS))[:10]
        rows = [row for _run, row in sorted(self.unread.items()) if row["created"][:10] >= oldest]
        write_notes(self.path, rows)


def unread_summary(path: Path | None) -> str:
    """The summary's lines for the runs given up on and the runs read below their newest attempt."""
    rows = [row for _run, row in sorted(read_unread(path).items())]
    lines = []
    gone = [row for row in rows if given_up(row)]
    if gone:
        listed = "; ".join(
            f"run {row['run']} (attempt {row['attempt']}, {row['status']}, "
            f"{len(row['nights'])} nights)"
            for row in gone
        )
        lines.append(
            f"Runs not read after a server error on {BACKSTOP_NIGHTS} or more nights, tried "
            f"once a night while a pass still lists them and not holding a pass open: {listed}."
        )
    below = [row for row in rows if row["through"]]
    if below:
        listed = "; ".join(
            f"run {row['run']} (attempt {row['through']} of {row['attempt']}, {row['status']})"
            for row in below
        )
        lines.append(
            "Runs read below their newest attempt, which would not list; the run ended in "
            f"success, so a shard that failed below counts as green on a rerun: {listed}."
        )
    return "\n\n".join(lines)
