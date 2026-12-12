"""The backend shard retry's records, read for the nightly test-selection ledger.

    Called by `scripts/ci_test_selection_ledger_night.py` once a pass, after the ledger read.

A test that fails on a Linux or Windows backend shard and passes its one retry
leaves the shard green (`scripts/ci_shard_retry.py`). The only trace is the record
the shard uploads as `linux-shard-retry-<group>` or `windows-shard-retry-<group>`
(`ci.yml`, kept 7 days):
`ci-shard-retry.jsonl`, one row per retried test
(`scripts/ci_shard_retry_record.py`). A test that is retried green on one pull
request after another has started to flake, and only a count across pull
requests shows it. A pass:

1. lists each OS's and group's artifacts back `WINDOW_DAYS` days, and keeps the live ones
   it has not read before (`retries.jsonl`, beside the ledger, says which);
2. reads each one's run: a record not uploaded by a `pull_request` run of
   `ci.yml` in this repository is not counted;
3. downloads the record and keeps its rows, with the run's pull request and
   head commit, in `retries.jsonl` for `WINDOW_DAYS` days;
4. reports each test retried green on two or more pull requests that share no
   head commit, laid out as a flaky-test case a person can post, and lists every
   record it could not read as unread, never as no retry.

It reads the oldest record no pass has tried first, so a busy day is read
before it expires, and then the ones that failed before. What a pass tried and
kept no rows for is settled by a mark in `retries.jsonl`: one set aside as not a
`pull_request` run is never asked about again, and one that fails `MAX_TRIES`
passes is given up on and listed as such until it ages out. It spends at most
`MAX_CALLS` requests and starts only when the hour's pool holds the night's
reserve beyond them; a record past either is unread tonight and read by a later
pass. A rate limit ends its reads the same way. It never fails the night: what
it could not read is said in its section, and the rows kept so far stay.

Trust: a record is uploaded by the pull request's own run, so its rows are
evidence for a person, as the ledger's are. The run, its pull request and its
head commit come from the API, not from the record; every value from the
record reaches the summary through `ci_test_selection_ledger.cell`. A record
can hold anything, so none ends the pass: whatever reading one raises (an archive
that does not unzip, a record a shard could not have written: `MAX_RECORD_ROWS`,
`MAX_NODEID_CHARS`), that record is unread; a line too deep to parse is no row; its
text is kept cut to length, and `retries.jsonl` stays under `MAX_FILE_BYTES`.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ci_shard_retry_record as record  # noqa: E402  (path set immediately above)
import ci_test_selection_ledger as ledger  # noqa: E402
import ci_test_selection_step as step  # noqa: E402

# Each OS's backend shards upload their record as `<prefix><group>`.
ARTIFACTS = ("windows-shard-retry-", "linux-shard-retry-")
# `ci.yml`'s backend shards on both; `test/test_ci_shard_retry_ledger.py` pins them equal.
GROUPS = tuple(range(1, 9))
LISTINGS = tuple(f"{prefix}{group}" for prefix in ARTIFACTS for group in GROUPS)
WORKFLOW_PATH = ".github/workflows/ci.yml"
EVENT = "pull_request"
RETRIES_NAME = "retries.jsonl"
# A pass's own requests, on top of the ledger read's: 16 listings and about 16
# records, which keeps the night's pass under a twentieth of the hour's pool.
MAX_CALLS = 48
# The records' own retention: a run in a case can still be opened.
WINDOW_DAYS = 7
PER_PAGE = 100
# A record holds at most five rows (`ci_shard_retry.MAX_RETRY`); this is far above that.
MAX_RECORD_BYTES = 256 * 1024
# A shard runs one session that loads the retry, and it retries at most
# `ci_shard_retry.MAX_RETRY` tests: a record with more rows is not one a shard wrote.
MAX_RECORD_ROWS = 5
MAX_NODEID_CHARS = 1000
# `ci_shard_retry.SUMMARY_CHARS`, and a shard's name (`linux-<group>` or
# `windows-<group>`) with room.
MAX_FAILURE_CHARS = 200
MAX_SHARD_CHARS = 40
# What `retries.jsonl` may hold: half the restore's limit
# (`ci_test_selection_ledger_causes.MAX_NOTES_BYTES`), so the next pass always restores
# it. Past it the oldest rows leave first, and the section says how many.
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_CASES = 20
MAX_UNREAD_SHOWN = 30
# Passes a record may fail to read before it is given up on: a server error clears in
# a pass or two, bytes that do not read never do. A record no pass has tried is read
# before one that failed, and a given-up one ages out with the window.
MAX_TRIES = 3
# A mark settles an artifact a pass tried and kept no rows for: `skipped` (not a
# `pull_request` run of `ci.yml`, never read again) or `failed` (tried `tries` times).
MARK = "mark"
SKIPPED, FAILED = "skipped", "failed"
_MARK_FIELDS = {
    "kind": str,
    "artifact": int,
    "run": int,
    "created": str,
    "state": str,
    "tries": int,
    "why": str,
}
# The API's timestamp form; a `created` in any other form is not a date, and would
# never age out of the window.
_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
# An error's text in the summary: no character that is markup in a list item.
_NOT_PLAIN = re.compile(r"[^\w .,;:/#()'=-]")

# Why the pool is too low for the reads to start, None when it is not.
Pool = Callable[[], "str | None"]
_ROW_FIELDS = {
    "artifact": int,
    "run": int,
    "pull": str,
    "head_sha": str,
    "created": str,
    "url": str,
    "nodeid": str,
    "outcome": str,
}


@dataclass
class Read:
    """What one pass read: new rows, unread lines, and the error types behind the unread ones."""

    fresh: list[dict[str, Any]] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    records: int = 0
    calls: int = 0
    # Exception type names: a record or listing that raised, by type. A call cap or a
    # rate limit is not an error and is not counted.
    record_errors: Counter[str] = field(default_factory=Counter)
    listing_errors: Counter[str] = field(default_factory=Counter)
    # Every mark after the pass, by artifact id: the restored ones, updated.
    marks: dict[int, dict[str, Any]] = field(default_factory=dict)


class _Spent(Exception):
    """The pass made its `MAX_CALLS` requests."""


class _Reader:
    """The API as one pass reads it, `MAX_CALLS` requests at most."""

    def __init__(self, get: step.Get, repo: str, token: str) -> None:
        self.get, self.repo, self.token, self.calls = get, repo, token, 0

    def counted(self, url: str, token: str) -> tuple[int, dict[str, str], bytes]:
        if url.startswith(step.API_URL + "/"):
            if self.calls >= MAX_CALLS:
                raise _Spent()
            self.calls += 1
        return self.get(url, token)

    def json(self, path: str) -> Any:
        return step._json(self.counted, f"{step.API_URL}/repos/{self.repo}/{path}", self.token)

    def listed(self, name: str, oldest: str) -> list[dict[str, Any]]:
        """`name`'s live artifacts created on `oldest` or later, each once; raises `step.NoBundle`.

        Paging stops at a short page or at one whose every artifact is older than
        `oldest`: the API lists newest first, but one older artifact on a page does
        not end the listing, so an order it does not promise cannot hide a later page.
        """
        found: dict[int, dict[str, Any]] = {}
        page = 1
        while True:
            body = self.json(f"actions/artifacts?name={name}&per_page={PER_PAGE}&page={page}")
            items = body.get("artifacts") if isinstance(body, dict) else None
            if not isinstance(items, list):
                raise step.NoBundle("the artifacts API did not return a list")
            dated = [item for item in items if _artifact(item, name)]
            for item in dated:
                if item["created_at"][:10] >= oldest and item.get("expired") is False:
                    found.setdefault(item["id"], item)
            all_older = bool(dated) and all(item["created_at"][:10] < oldest for item in dated)
            if all_older or len(items) < PER_PAGE:
                return list(found.values())
            page += 1

    def rows(self, artifact: dict[str, Any], run: dict[str, Any]) -> list[dict[str, Any]]:
        """The record's rows with the run's pull request; raises `step.NoBundle`."""
        archive = step.download(
            self.counted, self.repo, artifact["id"], self.token, MAX_RECORD_BYTES
        )
        text = step.member(archive, record.NAME, alone=True, most=MAX_RECORD_BYTES)
        rows = record.parse(text.decode("utf-8", errors="replace"))
        if not rows:
            raise step.NoBundle("the record holds no row the shard retry writes")
        if len(rows) > MAX_RECORD_ROWS:
            raise step.NoBundle(
                f"the record holds {len(rows)} rows; a shard writes at most {MAX_RECORD_ROWS}"
            )
        if any(len(one["nodeid"]) > MAX_NODEID_CHARS for one in rows):
            raise step.NoBundle(f"a node id in the record is over {MAX_NODEID_CHARS} characters")
        common = {
            "artifact": artifact["id"],
            "run": run["id"],
            "pull": _pull(run),
            "branch": _branch(run),
            "head_sha": run["head_sha"],
            "created": artifact["created_at"],
            "url": run.get("html_url") or "",
        }
        return [
            {
                **common,
                "nodeid": one["nodeid"],
                "outcome": one["outcome"],
                "shard": _text(one.get("shard"), MAX_SHARD_CHARS),
                "first_failure": _text(one.get("first_failure"), MAX_FAILURE_CHARS),
            }
            for one in rows
        ]


def _text(value: object, most: int) -> str:
    """A record's text field: a string cut to `most` characters, anything else empty."""
    return value[:most] if isinstance(value, str) else ""


def _artifact(item: object, name: str) -> bool:
    if not isinstance(item, dict) or item.get("name") != name:
        return False
    run = item.get("workflow_run")
    return (
        isinstance(item.get("id"), int)
        and isinstance(item.get("created_at"), str)
        and bool(_STAMP.fullmatch(item["created_at"]))
        and isinstance(run, dict)
        and isinstance(run.get("id"), int)
    )


def _pull_request_run(run: object, repo: str) -> bool:
    """Whether GitHub reports `run` as a `pull_request` run of `ci.yml` in `repo`."""
    return (
        isinstance(run, dict)
        and isinstance(run.get("id"), int)
        and run.get("path") == WORKFLOW_PATH
        and run.get("event") == EVENT
        and isinstance(run.get("head_sha"), str)
        and (run.get("repository") or {}).get("full_name") == repo
    )


def _branch(run: dict[str, Any]) -> str:
    """The run's head branch with its repository: a pull request's identity across nights.

    The API lists a run's pull request only while it is open, so the same pull request
    reads as `#N` on one night and as its branch on a later one; the branch is the same.
    """
    repository = (run.get("head_repository") or {}).get("full_name") or "?"
    return f"{repository}:{run.get('head_branch') or '?'}"


def _who(one: dict[str, Any]) -> str:
    """The pull request a row counts for: its branch, or the label of a row kept without one."""
    return str(one.get("branch") or one["pull"])


def _pull(run: dict[str, Any]) -> str:
    """The run's pull request: its number, or for a fork's (the API lists none) its branch."""
    numbers = sorted(
        pull["number"]
        for pull in run.get("pull_requests") or []
        if isinstance(pull, dict) and isinstance(pull.get("number"), int)
    )
    if numbers:
        return f"#{numbers[0]}"
    fork = (run.get("head_repository") or {}).get("full_name") or "?"
    return f"{fork}:{run.get('head_branch') or '?'}"


def _fits(one: object, fields: dict[str, type]) -> bool:
    return isinstance(one, dict) and all(
        isinstance(one.get(key), kind) for key, kind in fields.items()
    )


def kept_rows(
    path: Path, oldest: str
) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]], int]:
    """The rows and the marks kept in `path` from `oldest` on, and how many lines were neither."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return [], {}, 0
    rows, marks, bad = [], {}, 0
    seen: set[tuple[Any, ...]] = set()
    for line in text.splitlines():
        try:
            one = json.loads(line)
        except (ValueError, RecursionError):
            bad += 1
            continue
        dated = isinstance(one, dict) and bool(_STAMP.fullmatch(str(one.get("created"))))
        if not dated:
            bad += 1
        elif _fits(one, _MARK_FIELDS) and one["kind"] == MARK and one["state"] in (SKIPPED, FAILED):
            if one["created"][:10] >= oldest:
                marks[one["artifact"]] = one
        elif _fits(one, _ROW_FIELDS) and "kind" not in one:
            key = (one["artifact"], one["nodeid"], one["outcome"])
            if one["created"][:10] >= oldest and key not in seen:
                seen.add(key)
                rows.append(one)
        else:
            bad += 1
    return rows, marks, bad


def _mark(artifact: dict[str, Any], state: str, tries: int, why: str) -> dict[str, Any]:
    return {
        "kind": MARK,
        "artifact": artifact["id"],
        "run": artifact["workflow_run"]["id"],
        "created": artifact["created_at"],
        "state": state,
        "tries": tries,
        "why": why,
    }


def _settled(mark: dict[str, Any]) -> bool:
    return mark["state"] == SKIPPED or mark["tries"] >= MAX_TRIES


def plain(text: object) -> str:
    """An error's text for the summary, which a record can reach through the boundary."""
    return _NOT_PLAIN.sub("?", str(text))[:200]


def read(
    get: step.Get,
    repo: str,
    token: str,
    known: set[int],
    oldest: str,
    marks: dict[int, dict[str, Any]] | None = None,
) -> Read:
    """The records no pass has settled, within `MAX_CALLS`: first those no pass has tried,
    then those that failed before, each oldest first."""
    reader = _Reader(get, repo, token)
    done = Read(marks=dict(marks or {}))
    known = known | {artifact for artifact, mark in done.marks.items() if _settled(mark)}
    unread = done.unread
    artifacts: list[dict[str, Any]] = []
    ended = ""
    for name in LISTINGS:
        try:
            artifacts += [a for a in reader.listed(name, oldest) if a["id"] not in known]
        except _Spent:
            ended = f"this pass made its {MAX_CALLS} calls"
        except step.RateLimited as limited:
            ended = f"GitHub refused a request for a {limited}"
        except Exception as error:  # noqa: BLE001 -- no listing ends the pass (module docstring)
            unread.append(f"the `{name}` listing: {type(error).__name__}: {plain(error)}")
            done.listing_errors[type(error).__name__] += 1
            continue
        if ended:
            unread.append(f"the `{name}` listing and every listing after it: {ended}")
            break
    runs: dict[int, Any] = {}
    tried_before = set(done.marks)
    for artifact in sorted(
        artifacts, key=lambda a: (a["id"] in tried_before, a["created_at"], a["id"])
    ):
        what = f"artifact {artifact['id']} (run {artifact['workflow_run']['id']})"
        if ended:
            unread.append(f"{what}: {ended}")
            continue
        try:
            run_id = artifact["workflow_run"]["id"]
            if run_id not in runs:
                runs[run_id] = reader.json(f"actions/runs/{run_id}")
            if not isinstance(runs[run_id], dict) or runs[run_id].get("id") != run_id:
                raise step.NoBundle(f"the API did not answer for run {run_id}")
            if not _pull_request_run(runs[run_id], repo):
                why = f"not a {EVENT} run of {WORKFLOW_PATH}"
                done.marks[artifact["id"]] = _mark(artifact, SKIPPED, 1, why)
                continue
            done.fresh += reader.rows(artifact, runs[run_id])
            done.records += 1
            done.marks.pop(artifact["id"], None)
        except _Spent:
            ended = f"this pass made its {MAX_CALLS} calls"
            unread.append(f"{what}: {ended}")
        except step.RateLimited as limited:
            ended = f"GitHub refused a request for a {limited}"
            unread.append(f"{what}: {ended}")
        except Exception as error:  # noqa: BLE001 -- no record ends the pass (module docstring)
            # A record is a pull request's own upload, so the boundary is the record, not
            # a list of what reading one may raise: whatever it is, the record is unread.
            why = f"{type(error).__name__}: {plain(error)}"
            tries = (done.marks.get(artifact["id"]) or {}).get("tries", 0) + 1
            done.marks[artifact["id"]] = _mark(artifact, FAILED, tries, why)
            last = ", given up" if tries >= MAX_TRIES else ""
            unread.append(f"{what}: {why} (try {tries} of {MAX_TRIES}{last})")
            done.record_errors[type(error).__name__] += 1
    done.calls = reader.calls
    return done


def alarm(done: Read) -> str:
    """The line that says the reader itself may be broken; empty when it is not.

    The boundary turns whatever a record raises into "unread", so a bug in this
    module would look like a night of bad records. When every listing failed, or
    every record the pass tried failed, the summary says so first, with the types.
    """

    def kinds(counted: Counter[str]) -> str:
        return ", ".join(f"{name} x{count}" for name, count in counted.most_common())

    if sum(done.listing_errors.values()) == len(LISTINGS):
        return (
            f"Every retry listing failed tonight ({kinds(done.listing_errors)}): "
            "the reader may be broken."
        )
    if done.record_errors and not done.records:
        return (
            f"Every retry record this pass tried failed ({kinds(done.record_errors)}): bad "
            "bytes read as NoBundle, so any other type points at the reader."
        )
    return ""


def cases(rows: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """Each test retried green on two or more pull requests that share no head commit,
    with its rows, most pull requests first."""
    green: dict[str, list[dict[str, Any]]] = {}
    for one in rows:
        if one["outcome"] == record.PASSED_ON_RETRY:
            green.setdefault(one["nodeid"], []).append(one)
    found = []
    for nodeid, its in green.items():
        heads: dict[str, set[str]] = {}
        for one in its:
            heads.setdefault(_who(one), set()).add(one["head_sha"])
        if _unrelated(list(heads.values())):
            found.append((nodeid, sorted(its, key=lambda one: (one["created"], one["run"]))))
    found.sort(key=lambda case: (-len({_who(one) for one in case[1]}), case[0]))
    return found


def _unrelated(heads: list[set[str]]) -> bool:
    """Whether two of these pull requests (each a set of head commits) share no head commit."""
    return any(not (one & other) for at, one in enumerate(heads) for other in heads[at + 1 :])


def section(
    rows: list[dict[str, Any]],
    unread: list[str],
    status: str,
    marks: dict[int, dict[str, Any]] | None = None,
) -> str:
    """The summary's section: the status line, each case, the unread records, and the
    records given up on."""
    found = cases(rows)
    lines = [
        "### Shard retries: tests retried green on two or more pull requests",
        "",
        status,
        "",
    ]
    if not found:
        lines += [
            "No test was retried green on two or more pull requests that share no head commit.",
            "",
        ]
    for nodeid, its in found[:MAX_CASES]:
        pulls = len({_who(one) for one in its})
        lines += [
            f"**Test:** `{ledger.cell(nodeid)}`",
            "",
            f"**What happens:** it failed on a backend shard and passed its one retry "
            f"on {pulls} pull requests that share no head commit, so each shard went green.",
            "",
            "| Pull request | Run | Head | Shard | First failure |",
            "|---|---|---|---|---|",
        ]
        lines += [
            f"| {ledger.cell(one['pull'])} | {_run_link(one)} | {ledger.cell(one['head_sha'][:10])} "
            f"| {ledger.cell(one.get('shard', ''))} | {ledger.cell(one.get('first_failure', ''))} |"
            for one in its
        ]
        lines.append("")
    if len(found) > MAX_CASES:
        lines += [
            f"{len(found) - MAX_CASES} more tests are cases; `{RETRIES_NAME}` holds them.",
            "",
        ]
    once = len({one["nodeid"] for one in rows if one["outcome"] == record.PASSED_ON_RETRY})
    once -= len(found)
    lines += [
        f"Retried green on one pull request only (or only on ones sharing a head): {once} tests.",
        "",
    ]
    if unread:
        lines += ["#### Unread records", ""]
        # Each line is this module's own text: no value from a record is in one.
        lines += [f"- {line}" for line in unread[:MAX_UNREAD_SHOWN]]
        if len(unread) > MAX_UNREAD_SHOWN:
            lines.append(f"- and {len(unread) - MAX_UNREAD_SHOWN} more")
        lines.append("")
    held = sorted((marks or {}).values(), key=lambda mark: (mark["created"], mark["artifact"]))
    given_up = [mark for mark in held if mark["state"] == FAILED and _settled(mark)]
    if given_up:
        lines += [f"#### Given up after {MAX_TRIES} failed reads", ""]
        lines += [
            f"- artifact {mark['artifact']} (run {mark['run']}): {plain(mark['why'])}"
            for mark in given_up[:MAX_UNREAD_SHOWN]
        ]
        if len(given_up) > MAX_UNREAD_SHOWN:
            lines.append(f"- and {len(given_up) - MAX_UNREAD_SHOWN} more")
        lines.append("")
    skipped = sum(1 for mark in held if mark["state"] == SKIPPED)
    if skipped:
        lines += [f"Set aside, not from a {EVENT} run of {WORKFLOW_PATH}: {skipped} records.", ""]
    return "\n".join(lines)


def _run_link(one: dict[str, Any]) -> str:
    url = str(one.get("url") or "")
    text = f"run {one['run']}"
    if url.startswith("https://github.com/") and ledger.cell(url) == url:
        return f"[{text}]({url})"
    return text


def night_pass(
    get: step.Get, env: Mapping[str, str], out: Path, today: datetime, pool: Pool
) -> str:
    """Read tonight's records into `out/retries.jsonl` and return the summary's section."""
    repo, token = env.get("GITHUB_REPOSITORY", ""), env.get("GH_TOKEN", "")
    oldest = (today - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    path = out / RETRIES_NAME
    restored = path.exists()
    rows, marks, bad = kept_rows(path, oldest)
    low = pool()
    done = Read(marks=dict(marks))
    if low:
        status = f"No retry record was read tonight: {low}."
    else:
        done = read(get, repo, token, {one["artifact"] for one in rows}, oldest, marks)
        status = (
            f"Read {done.records} new retry records ({len(done.fresh)} rows) in {done.calls} "
            f"calls; {len(rows) + len(done.fresh)} rows kept from {oldest} on."
        )
    loud = alarm(done)
    if loud:
        print(f"::warning::shard retries: {loud}")
        status = f"**{loud}**\n\n{status}"
    if not restored:
        status += f" No {RETRIES_NAME} was restored, so the count starts from tonight's reads."
    if bad:
        status += f" {bad} restored lines were not retry rows and were dropped."
    rows = sorted(rows + done.fresh, key=lambda one: (one["created"], one["artifact"]))
    held = sorted(done.marks.values(), key=lambda mark: (mark["created"], mark["artifact"]))
    kept = sorted(rows + held, key=lambda one: (one["created"], one["artifact"]))
    lines = [json.dumps(one, sort_keys=True) + "\n" for one in kept]
    size, cut = sum(len(line.encode("utf-8")) for line in lines), 0
    while cut < len(lines) and size > MAX_FILE_BYTES:
        size -= len(lines[cut].encode("utf-8"))
        cut += 1
    if cut:
        status += f" The {cut} oldest rows were dropped to keep {RETRIES_NAME} under {MAX_FILE_BYTES} bytes."
    # Bytes, not text: a text write on Windows turns each newline into two bytes,
    # and the cap counts the bytes the file holds.
    path.write_bytes("".join(lines[cut:]).encode("utf-8"))
    left = kept[cut:]
    return section(
        [one for one in left if "kind" not in one],
        done.unread,
        status,
        {one["artifact"]: one for one in left if one.get("kind") == MARK},
    )
