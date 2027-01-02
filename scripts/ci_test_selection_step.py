#!/usr/bin/env python3
"""Step of ci.yml's `changes` job: find the tests this pull request can affect.

It fetches the newest record of what each test uses, which a run of `test-map.yml` on
main published, has `scripts/ci_test_selection.py` score the checked-out merge commit
against its first parent, and writes what the workflow uploads:

    test-selection-verdict/verdict.json   the verdict, which also feeds the miss ledger
                                          (`scripts/ci_test_selection_ledger.py`)
    test-selection-parts/parts.json       the tests to leave out of partly run files
    test-selection-facts/file-facts.zip   what the whole-tree guards know of each file's
                                          text (`test/file_facts.py`), from the same run

    python3 scripts/ci_test_selection_step.py

It reads `GH_TOKEN`, `GITHUB_REPOSITORY`, `RUNNER_TEMP` and `GITHUB_STEP_SUMMARY`,
and takes no argument. It sets no job output: whether a run follows the verdict is
decided by `scripts/ci_test_selection_enforce.py`.

Which record is trusted
-----------------------
An artifact's name proves nothing: a dispatch on any branch, or a pull request
that adds a trigger to its own copy of `test-map.yml`, uploads one of the same
name. The record is taken only from a run for which GitHub itself reports every
one of (`trusted_run`): the workflow file `test-map.yml`, the branch `main`,
completed with success, the event `schedule` or `workflow_dispatch`, and this
repository as both the run's repository and its head repository. The file
inside must then name that run's commit.

Failing closed, and never failing the job
-----------------------------------------
No trusted run, no artifact or an expired one, a refused or failed request (a
rate limit is never waited for: the `changes` job gates every other job), an
archive without the two expected files, a record built more than
`MAX_BUNDLE_AGE_DAYS` days before the head commit or one that does not say when
it was built: each gives verdict `full` with the reason. So does anything the
scorer cannot do inside what is left of `BUDGET_SECS`. Exit 0 always.

The age is taken at the head commit, not at the time of the run: what matters is how
much `main` changed between the two, and a rerun tests the merge its first run did.

Requests: three GETs per run (the workflow's runs, the run's artifacts, the
archive), none repeated.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ci_main_red_skip as red  # noqa: E402  (path set immediately above)
import ci_test_deps_bundle as deps  # noqa: E402
import ci_test_selection as selection  # noqa: E402
import git_names  # noqa: E402

API_URL = "https://api.github.com"
WORKFLOW = "test-map.yml"
BRANCH = "main"
EVENTS = ("schedule", "workflow_dispatch")
ARTIFACT = "test-selection"
MEMBER = "test-deps.zip"
FACTS = "file-facts.zip"
VERDICT_DIR = "test-selection-verdict"
VERDICT_NAME = "verdict.json"
PARTS_DIR = "test-selection-parts"
PARTS_NAME = "parts.json"
FACTS_DIR = "test-selection-facts"
# Newest successful runs looked at. A run that could not build a whole record
# uploads nothing and is not successful, so the first one normally serves.
RUNS_READ = 5
MAX_BUNDLE_AGE_DAYS = 3
# Seconds for the whole step: the job's other steps are done by then, but every
# other CI job waits for this job to end.
BUDGET_SECS = 60.0
REQUEST_TIMEOUT = 10.0
# The least time worth starting the scorer with.
MIN_SCORE_SECS = 5.0
# Characters of the reason the summary line shows; the verdict file holds all of it.
SUMMARY_REASON_CHARS = 200
# The timings of the verdict, in the order the summary line prints them: `fetch` is the
# step's own (finding, downloading and checking the record), the rest the scorer's.
TIMED = ("fetch", "load", "score")
# Three times the archive of the day this was written (about 130 MB): one past it is
# not ours.
MAX_ARCHIVE_BYTES = 384 * 1024 * 1024
GIT_TIMEOUT_SECS = 30.0
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")

# One GET: `(status, lower-cased headers, body)` for a URL and a token ("" sends none).
Get = Callable[[str, str], tuple[int, dict[str, str], bytes]]


class NoBundle(Exception):
    """No trusted record could be read; the message is the verdict's reason."""


class RateLimited(NoBundle):
    """GitHub refused a request for a rate limit; the message names which."""


class NothingPublished(NoBundle):
    """GitHub answered, and no trusted run holds a live artifact: not a failed read."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Hands a redirect back as the answer, so its target is fetched without the token."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def http_get(
    url: str, token: str, schemes: tuple[str, ...] = ("https",), most: int = MAX_ARCHIVE_BYTES
) -> tuple[int, dict[str, str], bytes]:
    """`Get` over HTTPS. A body past `most` bytes is cut there, which no reader accepts."""
    if url.split("://", 1)[0] not in schemes:
        raise NoBundle("a request was not for an https URL")
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers=headers)
    try:
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- scheme checked above
        with opener.open(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310
            return response.status, _lowered(response.headers), response.read(most + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, _lowered(exc.headers), b""


def _lowered(headers: Any) -> dict[str, str]:
    return {str(key).lower(): str(value) for key, value in (headers.items() if headers else [])}


def trusted_run(run: object, repo: str, workflow: str = WORKFLOW, branch: str = BRANCH) -> bool:
    """Whether GitHub reports `run` as a successful scheduled or dispatched run of `workflow`
    on `branch` of `repo` (by default `test-map.yml` on main)."""
    if not isinstance(run, dict):
        return False
    names = [
        side.get("full_name") if isinstance(side, dict) else None
        for side in (run.get("repository"), run.get("head_repository"))
    ]
    return (
        isinstance(run.get("id"), int)
        and run.get("path") == f".github/workflows/{workflow}"
        and run.get("head_branch") == branch
        and run.get("status") == "completed"
        and run.get("conclusion") == "success"
        and run.get("event") in EVENTS
        and names == [repo, repo]
    )


def _json(get: Get, url: str, token: str) -> Any:
    """The JSON of a 200 answer; anything else raises `NoBundle` and is not asked again."""
    status, headers, body = get(url, token)
    if status != 200:
        limit = red.rate_limit((status, headers, body), time.time())
        if limit:
            raise RateLimited(f"{limit[0]} rate limit")
        raise NoBundle(f"HTTP {status} from the API")
    return json.loads(body.decode("utf-8"))


def find_artifact(
    get: Get,
    repo: str,
    token: str,
    workflow: str = WORKFLOW,
    branch: str = BRANCH,
    artifact_name: str = ARTIFACT,
) -> tuple[dict[str, Any], int]:
    """The newest trusted run of `workflow` and the id of its live `artifact_name`."""
    runs = _json(
        get,
        f"{API_URL}/repos/{repo}/actions/workflows/{workflow}/runs"
        f"?branch={branch}&status=success&per_page={RUNS_READ}",
        token,
    )
    listed = runs.get("workflow_runs") if isinstance(runs, dict) else None
    if not isinstance(listed, list):
        raise NoBundle("the workflow runs API did not return a list")
    run = next((r for r in listed if trusted_run(r, repo, workflow, branch)), None)
    if run is None:
        raise NothingPublished(f"no trusted {workflow} run among the newest {RUNS_READ}")
    live, _expired = run_artifact(get, repo, token, run["id"], artifact_name)
    if live is None:
        raise NothingPublished(f"run {run['id']} has no live {artifact_name} artifact")
    return run, live


def run_artifact(
    get: Get, repo: str, token: str, run_id: int, artifact_name: str
) -> tuple[int | None, bool]:
    """The id of run `run_id`'s live `artifact_name`, None without one, and whether the run
    lists an expired one."""
    found = _json(
        get, f"{API_URL}/repos/{repo}/actions/runs/{run_id}/artifacts?name={artifact_name}", token
    )
    if not isinstance(found, dict) or not isinstance(found.get("artifacts"), list):
        raise NoBundle("the artifacts API did not return a list")
    live, expired = None, False
    for artifact in found["artifacts"]:
        if (
            not isinstance(artifact, dict)
            or artifact.get("name") != artifact_name
            or not isinstance(artifact.get("id"), int)
            or (artifact.get("workflow_run") or {}).get("id") != run_id
        ):
            continue
        if artifact.get("expired") is False:
            live = artifact["id"] if live is None else live
        else:
            expired = True
    return live, expired


def download(
    get: Get, repo: str, artifact: int, token: str, most: int = MAX_ARCHIVE_BYTES
) -> bytes:
    """The artifact's archive. The API answers with a redirect, followed without the token."""
    status, headers, body = get(f"{API_URL}/repos/{repo}/actions/artifacts/{artifact}/zip", token)
    if status in (301, 302, 303, 307, 308) and headers.get("location"):
        status, headers, body = get(headers["location"], "")
    if status != 200:
        limit = red.rate_limit((status, headers, body), time.time())
        if limit:
            raise RateLimited(f"{limit[0]} rate limit")
        raise NoBundle(f"HTTP {status} for the archive")
    if len(body) > most:
        raise NoBundle(f"the archive is over {most} bytes")
    return body


def member(
    archive: bytes, name: str = MEMBER, alone: bool = True, most: int = MAX_ARCHIVE_BYTES
) -> bytes:
    """The file `name` read out of an artifact's zip, at most `most` bytes of it.

    With `alone`, the archive must hold nothing else.
    An archive that does not unzip (a bad header, corrupt or cut-short compressed data)
    raises `NoBundle`, as `ci_test_selection_ledger`'s own verdict reader treats one.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
            infos = [info for info in zipped.infolist() if info.filename == name]
            if len(infos) != 1 or (alone and len(zipped.infolist()) != 1):
                raise NoBundle(f"the archive does not hold exactly {name}")
            if infos[0].file_size > most:
                raise NoBundle(f"{name} is over {most} bytes")
            return zipped.read(infos[0])
    except (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        OSError,
        ValueError,
        RuntimeError,
    ) as exc:
        raise NoBundle(f"unreadable archive: {type(exc).__name__}") from exc


def bundle_age(built_at: object, at: datetime) -> timedelta | None:
    """How long before `at` the record was built; None when it does not say, with a UTC offset."""
    if not isinstance(built_at, str):
        return None
    try:
        return at - datetime.fromisoformat(built_at)
    except (ValueError, TypeError):
        return None


def commit_time(ref: str, root: Path) -> datetime:
    """The commit date of `ref`, with its UTC offset."""
    shown = subprocess.run(
        git_names.git_argv("show", "-s", "--format=%cI", f"{ref}^{{commit}}"),
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=GIT_TIMEOUT_SECS,
        env=git_names.git_env(),
    )
    return datetime.fromisoformat(shown.stdout.strip())


def fetch_bundle(
    get: Get, repo: str, token: str, path: Path, facts: Path, at: datetime
) -> timedelta:
    """Write the trusted record to `path` and the file facts to `facts`; the record's age at `at`.

    Raises `NoBundle` when there is none to trust.
    """
    if not _REPO.fullmatch(repo):
        raise NoBundle("GITHUB_REPOSITORY is not an owner/name pair")
    try:
        run, artifact = find_artifact(get, repo, token)
        archive = download(get, repo, artifact, token)
        path.write_bytes(member(archive, alone=False))
        facts.write_bytes(member(archive, FACTS, alone=False))
        meta = deps.Record(path).meta
    except NoBundle:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as exc:
        raise NoBundle(f"{type(exc).__name__}: {exc}") from exc
    if meta.get("commit") != run.get("head_sha"):
        raise NoBundle(f"the record is not of run {run['id']}'s commit")
    age = bundle_age(meta.get("built_at"), at)
    if age is None:
        raise NoBundle("the record does not say when it was built")
    if age > timedelta(days=MAX_BUNDLE_AGE_DAYS):
        raise NoBundle(f"bundle_stale: built {age.days} days before the head commit")
    return age


def summary_line(verdict: Mapping[str, Any], age: timedelta | None) -> str:
    """The step's one line: verdict, reason, would-run share, bundle age, and its timings."""
    built = "no record" if age is None else f"record {age.total_seconds() / 3600:.1f} h old"
    timings = verdict.get("timings") or {}
    took = ", ".join(f"{name} {timings[name]:.1f} s" for name in TIMED if name in timings)
    if "modified_py" in timings:
        took += f"; {timings['modified_py']} modified .py files"
    return (
        f"Test selection: verdict `{verdict['verdict']}`, "
        f"reason: {str(verdict['reason'])[:SUMMARY_REASON_CHARS]}, affected tests take "
        f"{verdict['would_run_share']:.1%} of the suite's recorded seconds on Linux and "
        f"{verdict['windows']['would_run_share']:.1%} on Windows, {built}. Took: {took}."
    )


def score(
    root: Path,
    temp: Path,
    env: Mapping[str, str],
    get: Get = http_get,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[dict[str, Any], dict[str, selection.Chosen], timedelta | None]:
    """The verdict for the checked-out merge commit against its first parent, its parts, and
    the record's age. The record and the file facts are kept under *temp*."""
    started = clock()
    base, head = "HEAD^1", "HEAD"
    record = temp / MEMBER
    try:
        at = commit_time(head, root)
        repo, token = env.get("GITHUB_REPOSITORY", ""), env.get("GH_TOKEN", "")
        age = fetch_bundle(get, repo, token, record, temp / FACTS_DIR / FACTS, at)
        left = BUDGET_SECS - (clock() - started)
        if left < MIN_SCORE_SECS:
            raise NoBundle(f"{left:.0f}s of the step's {BUDGET_SECS:g}s were left to score in")
    except Exception as exc:  # noqa: BLE001  (the step never fails the job)
        reason = str(exc) if isinstance(exc, NoBundle) else f"{type(exc).__name__}: {exc}"
        verdict = selection.unscored({"base": base, "head": head}, f"no_bundle: {reason}")
        verdict["timings"] = {"fetch": round(clock() - started, 2)}
        return verdict, {}, None
    fetched = round(clock() - started, 2)
    verdict, parts = selection.run(record, root, base, head, left, env)
    verdict["timings"] = {"fetch": fetched, **verdict.get("timings", {})}
    return verdict, parts, age


def main(env: Mapping[str, str] | None = None, root: Path = REPO_ROOT, get: Get = http_get) -> int:
    env = os.environ if env is None else env
    try:
        temp = Path(env["RUNNER_TEMP"])
        for name in (VERDICT_DIR, PARTS_DIR, FACTS_DIR):
            (temp / name).mkdir(parents=True, exist_ok=True)
        verdict, parts, age = score(root, temp, env, get)
        selection.write(
            verdict, parts, temp / VERDICT_DIR / VERDICT_NAME, temp / PARTS_DIR / PARTS_NAME
        )
        line = summary_line(verdict, age)
        print(line)
        if env.get("GITHUB_STEP_SUMMARY"):
            with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                summary.write(line + "\n")
    except Exception as exc:  # noqa: BLE001  (the step never fails the job)
        print(f"::notice::Test selection: no verdict written: {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
