"""Deselect, on a pull request, the tests that are already red on main.

`.github/workflows/main-red-watch.yml` keeps one open `Main is red:` issue while
a push run of `CI` on main names failing tests. A pull request opened meanwhile
fails the same tests and its author loops on a red they did not cause. This
module lets PR CI skip exactly those tests, and nothing else.

It has two halves, so the trust rules live in one place:

    python3 scripts/ci_main_red_skip.py decide
        Run ONCE per CI run, in the `changes` job. Reads the open issue through
        the REST API and writes `main_red_skip=<json>` to $GITHUB_OUTPUT, or an
        empty value for "run everything". It also writes one line saying why to
        $GITHUB_STEP_SUMMARY.

    python -m pytest -p scripts.ci_main_red_skip ...
        Loaded by every backend shard. Reads $CI_MAIN_RED_SKIP (the output
        above), validates it again, and deselects the exact node ids it collects.

    python3 scripts/ci_main_red_skip.py summary
        A shard step before the tests, as the runner identity: lists the same
        node ids, with the issue link, in the shard's job summary.

    python3 scripts/ci_main_red_skip.py measure <pytest args>
        Shard 1 of a full-suite run, after its tests: runs the same node ids
        once more with the coverage arguments it is given, and adds what they
        cover to the shard's coverage only when that pytest run exits 0. Without it a file
        only those tests reach reads low in the coverage `Coverage Gate` judges,
        and the pull request fails for a file it never touched. It never fails
        the step.

Guards (each is pinned by `test/test_ci_main_red_skip.py`):

1. Only an OPEN issue with the `main-red` label is considered, and of those
   only the one the watcher's own `pick_issue` (in
   `.github/scripts/main_red_nodeids.py`) takes as its own: the Actions bot as
   author, the `Main is red: ` title and a valid state record. Its node ids
   come from the watcher's own `parse_state`. Each must also match
   ``_NODEID`` (a path under test/ or src/ ending .py, then ::name, with an
   optional `@group`). An id that does not match is not deselected; it runs.
   A watcher issue closed as completed after the run's tested base was
   committed adds its ids too when that base is its record's last red commit
   and the watcher's closing comment names a green run of a later commit:
   an approved fork run, or a re-run, tests the main of its push, which still
   carries that red. The tested base is the first parent of the merge commit
   the run checked out (`tested_base`), not the event's ``base.sha``. An
   earlier commit of the streak is not covered, and neither is an issue a
   green re-run of its last red run closed.
2. Only exact node ids are deselected, never a file, directory or shard. More
   than ``MAX_DESELECT`` ids deselects nothing.
3. Only a `pull_request` run whose base is `main` reads the issue. A push,
   merge_group or release/** run always runs everything, so the watcher still
   sees the break and closes it.
4. A PR labelled `main-red-fix` or `ci-full-run`, or whose body names the
   issue, runs everything: the fix must prove itself. A node id whose test
   file the PR changes is kept too. The PR's changes are read against the
   run's tested base, and against the event's ``base.sha`` only when no merge
   commit is checked out.
5. Any failure to read or parse the issue runs everything, with a ::warning.
   This module fails open to running tests, never to skipping them. A read
   the API refuses for a rate limit is tried once without the token, then
   waited for within ``MAX_WAIT_SECONDS``; a refusal that names no rate limit
   is not retried. Each answer passes the same checks as a first one.
6. Each shard's job summary lists what it deselected and links the issue.

Nothing read from the issue reaches a shell word or a ``${{ }}`` expression in
a `run:` script: the workflow hands the JSON to pytest through an `env:` value,
and this module reads it there.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LABEL = "main-red"
FIX_LABEL = "main-red-fix"
FULL_RUN_LABEL = "ci-full-run"
ENV_NAME = "CI_MAIN_RED_SKIP"
MAX_DESELECT = 50
# The watcher's own module: which issue is its own, and its state record, are
# read with the same functions `main-red-watch.yml` and `main-red-pr-notice.yml`
# use, never a second copy.
_WATCH_SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "main_red_nodeids.py"
# The module that says whether a shard records lines or branch arcs on this run.
_COVERAGE_CORE_SCRIPT = Path(__file__).resolve().parent / "ci" / "coverage_core.py"

# A path under test/ or src/: segments start with a letter, digit or underscore,
# so `..`, `.hidden` and an absolute path cannot match. Then `::name`, at most
# one `::method`, an optional parameter id of plain characters (no shell
# metacharacter, no quote, no backslash, no slash), and the optional `@group`
# that `--dist loadgroup` appends to an `xdist_group` test's id.
_SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
_GROUP = re.compile(r"@[A-Za-z0-9_.-]{1,100}$")
_NODEID = re.compile(
    rf"(?:test|src)/(?:{_SEGMENT}/){{0,10}}{_SEGMENT}\.py"
    r"::[A-Za-z_][A-Za-z0-9_]{0,199}(?:::[A-Za-z_][A-Za-z0-9_]{0,199})?"
    r"(?:\[[A-Za-z0-9_.,:=+ -]{1,150}\])?"
    r"(?:@[A-Za-z0-9_.-]{1,100})?"
)
_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_SHA = re.compile(r"[0-9a-f]{40}")


def _git_names():
    """``scripts/git_names.py``: the one builder of a parsed git call's argv and env."""
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import git_names  # noqa: E402  (reused, not copied)

    return git_names


def valid_nodeid(value: Any) -> bool:
    """True for one exact pytest node id this module may deselect."""
    return (
        isinstance(value, str)
        and len(value) <= 400
        and ".." not in value
        and _NODEID.fullmatch(value) is not None
    )


def without_group(nodeid: str) -> str:
    """The id without its `@group` suffix: xdist adds it after this plugin's hook runs."""
    return _GROUP.sub("", nodeid)


def issue_url(repo: str, number: int) -> str:
    return f"https://github.com/{repo}/issues/{number}"


# -- decide: the `changes` job half ------------------------------------------


def _watch_module() -> Any:
    spec = importlib.util.spec_from_file_location("main_red_nodeids_for_skip", _WATCH_SCRIPT)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load {_WATCH_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _measure_env(env: dict[str, str]) -> dict[str, str]:
    """The coverage variables the shard's own run has, for a pass on the C tracer.

    The pass's data file is folded into the shard's, and line data does not
    combine with branch data, so both record the same kind.
    """
    spec = importlib.util.spec_from_file_location("coverage_core_for_skip", _COVERAGE_CORE_SCRIPT)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load {_COVERAGE_CORE_SCRIPT}")
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    kept = {key: value for key, value in env.items() if key not in core.SWITCH_ENV}
    event = env.get("GITHUB_EVENT_NAME", "")
    return {**kept, **core.step_env(event, "ctrace", env.get(core.SWITCH_VARIABLE, ""))}


def as_watcher_rows(issues: list[Any]) -> list[dict[str, Any]]:
    """REST issues in the `gh issue list --json number,title,body,author` shape.

    Keeps only open, `main-red`-labelled issues that are not pull requests; the
    watcher's `pick_issue` then decides which one is its own.
    """
    rows = []
    for issue in issues:
        if not isinstance(issue, dict) or "pull_request" in issue or issue.get("state") != "open":
            continue
        labels = issue.get("labels")
        if not isinstance(labels, list) or not any(
            isinstance(lab, dict) and lab.get("name") == LABEL for lab in labels
        ):
            continue
        number = issue.get("number")
        if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
            continue
        rows.append(
            {
                "number": number,
                "title": issue.get("title"),
                "body": issue.get("body"),
                "author": issue.get("user"),
            }
        )
    return rows


def _timestamp(value: Any) -> float | None:
    """Seconds since the epoch for a REST ``...Z`` time, or None."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def closed_rows(
    issues: list[Any],
    base_time: float,
    base_carries: Callable[[str, str], bool],
    green_after: Callable[[int, str], bool],
) -> list[dict[str, Any]]:
    """Watcher-shaped rows of the closed `main-red` issues the run's base still carries.

    An approved fork run, or a re-run, tests the main of its push: an issue
    closed since then names tests red on that base. Kept: closed as completed,
    after the base was committed, ``base_carries(last_sha, last_sha)`` of its
    record: the base is its last red commit, and ``green_after(number,
    last_sha)``: the watcher closed it on a green run of a later commit. A green
    re-run of the last red run also closes it, on that same commit, which may
    pass those tests; an issue a person or a merged pull request closed shows
    no green run at all. Neither is kept. The record keeps only the last red
    commit's failures, so an earlier base of the streak may have had others.
    """
    rows = []
    for item in issues:
        if not isinstance(item, dict) or item.get("state") != "closed":
            continue
        if item.get("state_reason") != "completed":
            continue
        closed_at = _timestamp(item.get("closed_at"))
        if closed_at is None or closed_at <= base_time:
            continue
        row = as_watcher_rows([{**item, "state": "open"}])
        if not row:
            continue
        state = _watch_module().parse_state(str(row[0].get("body") or ""))
        if state is None or not base_carries(state["last_sha"], state["last_sha"]):
            continue
        if green_after(int(row[0]["number"]), state["last_sha"]):
            rows.append(row[0])
    return rows


# The comment `main-red-watch.yml` posts as a green push run of `CI` closes the
# issue: it names that run's commit, cut to 12 characters as the record's are.
_GREEN_CLOSE = re.compile(r"Main is green again: the `CI` push run for `([0-9a-f]{12})` passed ")


def green_close_sha(comments: list[Any]) -> str | None:
    """The commit of the green run the watcher's last closing comment names, or None.

    Only the watcher's own comments count: anyone can write the same words.
    """
    watch = _watch_module()
    green = None
    for comment in comments:
        if not isinstance(comment, dict) or not watch.is_watcher_author(comment.get("user")):
            continue
        match = _GREEN_CLOSE.match(str(comment.get("body") or ""))
        if match is not None:
            green = match.group(1)
    return green


def body_names_issue(body: str, repo: str, number: int) -> bool:
    """True when a PR body links issue ``number`` (``#N`` or its URL)."""
    if re.search(rf"(?<![\w/#])#{number}(?!\d)", body):
        return True
    return (
        re.search(rf"github\.com/{re.escape(repo)}/issues/{number}(?!\d)", body, re.I) is not None
    )


def decide(
    *,
    event: str,
    base_ref: str,
    labels: list[str],
    pr_body: str,
    repo: str,
    issues: list[Any],
    changed_files: set[str] | None,
    closed: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """``(plan, reason)``. ``plan`` is None for "run everything".

    ``issues`` is the open-issue list the API returned. ``changed_files`` is the
    set of paths the PR changes, or None when it could not be read. ``closed``
    holds the `closed_rows` of the run's base: their node ids are added to the
    open issue's, under the same checks and the one cap.
    """
    if event != "pull_request":
        return None, f"{event} run: full suite (the main-red watcher needs it)."
    if base_ref != "main":
        return None, f"base is {base_ref or 'unknown'}, not main: full suite."
    if FULL_RUN_LABEL in labels:
        return None, f"`{FULL_RUN_LABEL}` label: full suite."
    watch = _watch_module()
    picked = [watch.pick_issue(as_watcher_rows(issues))]
    picked = [issue for issue in picked if issue is not None]
    seen = {int(issue["number"]) for issue in picked}
    from_open = bool(picked)
    for row in closed or []:
        if watch.pick_issue([row]) is not None and int(row["number"]) not in seen:
            seen.add(int(row["number"]))
            picked.append(row)
    # Each source is named only when it contributed: an open issue's newer red is never
    # described as one the run's base already carried.
    from_closed = len(picked) > int(from_open)
    source = {
        (True, False): "red on main",
        (False, True): "red on this run's base (closed since)",
        (True, True): "red on main or on this run's base (closed since)",
    }.get((from_open, from_closed), "red on main")
    if not picked:
        return None, "No open main-red issue filed by the watcher: full suite."
    number = int(picked[0]["number"])
    link = ", ".join(issue_url(repo, int(issue["number"])) for issue in picked)
    if FIX_LABEL in labels:
        return None, f"`{FIX_LABEL}` label: full suite, so the fix for {link} proves itself."
    for issue in picked:
        if body_names_issue(pr_body, repo, int(issue["number"])):
            named = issue_url(repo, int(issue["number"]))
            return None, f"The PR body names {named}: full suite, so the fix proves itself."
    nodeids = list(
        dict.fromkeys(
            nodeid
            for issue in picked
            for nodeid in watch.parse_state(str(issue.get("body") or ""))["failures"]
        )
    )
    if len(nodeids) > MAX_DESELECT:
        return None, (
            f"{link} names {len(nodeids)} tests, over the cap of {MAX_DESELECT}: full suite."
        )
    if changed_files is None:
        return None, "Could not list the PR's changed files: full suite."
    kept: list[str] = []
    rejected = touched = 0
    for nodeid in nodeids:
        if not valid_nodeid(nodeid):
            rejected += 1
        elif nodeid.split("::", 1)[0] in changed_files:
            touched += 1
        elif nodeid not in kept:
            kept.append(nodeid)
    note = f" {rejected} id(s) failed validation and run." if rejected else ""
    note += f" {touched} id(s) are in files this PR changes and run." if touched else ""
    if not kept:
        return None, f"{link} leaves nothing to deselect for this PR: full suite.{note}"
    plan = {"issue": number, "nodeids": kept}
    return plan, f"Deselecting {len(kept)} test(s) {source}, from {link}.{note}"


API_URL = "https://api.github.com"
REQUEST_TIMEOUT = 20
# Seconds one `decide` may sleep for rate-limit resets, in total. The `changes`
# job gates every other CI job and holds its runner while this sleeps, so the
# budget is a third of that job's timeout: a slow full-history checkout and
# this wait together still end inside it. A reset further away is not waited
# for at all. `test_the_wait_budget_fits_the_changes_job` pins the fit.
MAX_WAIT_SECONDS = 300
MAX_TOKEN_READS = 3
# Added to a reset time: the runner's clock and GitHub's are not the same one.
RESET_MARGIN_SECONDS = 5
# GitHub's guidance for a secondary limit that names no `Retry-After`.
SECONDARY_WAIT_SECONDS = 60
_ERROR_BODY_BYTES = 4000
_WHOLE = re.compile(r"[0-9]{1,12}")

Response = tuple[int, dict[str, str], bytes]


class IssueReadError(Exception):
    """The issue was not read. The caller runs the full suite."""


class RateLimited(IssueReadError):
    """A rate limit refused the read and the bounded wait did not clear it."""


def _send(url: str, token: str) -> Response:
    """One GET: ``(status, lower-cased headers, body)``. No ``token`` reads anonymously."""
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- scheme and host pinned to API_URL, repo checked against _REPO
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310
            return response.status, _lowered(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(_ERROR_BODY_BYTES)
        except (OSError, ValueError, AttributeError):
            body = b""
        return exc.code, _lowered(exc.headers), body


def _lowered(headers: Any) -> dict[str, str]:
    return {str(key).lower(): str(value) for key, value in (headers.items() if headers else [])}


def _whole(value: str | None) -> int | None:
    text = (value or "").strip()
    return int(text) if _WHOLE.fullmatch(text) else None


def rate_limit(response: Response, now: float) -> tuple[str, int | None] | None:
    """``(kind, seconds to wait)`` for a refusal that names a rate limit, else None.

    A 403 or 429 names one through a `Retry-After` header, through
    `X-RateLimit-Remaining: 0`, by being a 429, or in its body text. A 403
    with none of these is a permission error. The wait is None when the
    primary limit's reset time cannot be read.
    """
    status, headers, body = response
    if status not in (403, 429):
        return None
    if "retry-after" in headers:
        after = _whole(headers["retry-after"])
        return "secondary", SECONDARY_WAIT_SECONDS if after is None else max(after, 1)
    if headers.get("x-ratelimit-remaining", "").strip() == "0":
        reset = _whole(headers.get("x-ratelimit-reset"))
        if reset is None:
            return "primary", None
        return "primary", max(reset - int(now), 0) + RESET_MARGIN_SECONDS
    if status == 429 or b"rate limit" in body.lower():
        return "secondary", SECONDARY_WAIT_SECONDS
    return None


def issue_page(response: Response) -> list[Any]:
    """The issues of one complete 200 answer. Anything less raises."""
    _status, headers, body = response
    if 'rel="next"' in headers.get("link", ""):
        raise ValueError("the open main-red issues do not fit one page")
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, list):
        raise ValueError("the issues API did not return a list")
    return data


def fetch_open_issues(
    repo: str,
    token: str,
    *,
    send: Callable[[str, str], Response] | None = None,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
    since: str = "",
    budget: int = MAX_WAIT_SECONDS,
    comments_of: int = 0,
) -> list[Any]:
    """The open `main-red` issues, or an exception: the caller then runs everything.

    The token draws on the rate limit every workflow of the repository shares.
    When that refuses the read, one read without the token is tried first: it
    draws on the runner address's own small limit and costs no wait. Only then
    does this sleep for the token's reset, when that is inside what is left of
    ``budget``. A ``since`` time reads the closed issues updated since then
    instead; more than one page of them raises, so the caller adds none. A
    ``comments_of`` issue number reads that issue's comments, on the same terms.
    """
    if _REPO.fullmatch(repo) is None:
        raise ValueError("REPO has an unexpected shape")
    if not token:
        raise IssueReadError("GH_TOKEN is empty")
    send = send or _send
    params = {"state": "open", "labels": LABEL, "per_page": "100"}
    if since:
        params.update(state="closed", since=since)
    query = urllib.parse.urlencode(params)
    url = f"{API_URL}/repos/{repo}/issues?{query}"
    if comments_of:
        url = f"{API_URL}/repos/{repo}/issues/{int(comments_of)}/comments?per_page=100"
    waited = 0
    anonymous = ""
    for read in range(1, MAX_TOKEN_READS + 1):
        response = send(url, token)
        if response[0] == 200:
            return issue_page(response)
        limit = rate_limit(response, clock())
        if limit is None:
            raise IssueReadError(f"HTTP {response[0]} that names no rate limit, so not retried")
        kind, delay = limit
        if not anonymous:
            try:
                without_token = send(url, "")
            except OSError as exc:
                anonymous = f"; the read without a token failed ({type(exc).__name__})"
            else:
                if without_token[0] == 200:
                    log(f"Main-red skip: {kind} rate limit on the token; read without it.")
                    return issue_page(without_token)
                anonymous = f"; the read without a token got HTTP {without_token[0]}"
        if delay is None:
            raise RateLimited(f"{kind} rate limit with no readable reset time{anonymous}")
        if read == MAX_TOKEN_READS:
            raise RateLimited(f"{kind} rate limit still set after {read} reads and {waited}s")
        if waited + delay > budget:
            raise RateLimited(
                f"{kind} rate limit resets in {delay}s, past what is left of the "
                f"{budget}s wait budget ({waited}s used){anonymous}"
            )
        log(f"::notice::Main-red skip: {kind} rate limit; waiting {delay}s, then reading again.")
        sleep(delay)
        waited += delay
    raise RateLimited("the read loop ended without an answer")


def changed_paths(base_sha: str) -> set[str] | None:
    if _SHA.fullmatch(base_sha) is None:
        return None
    # `-z` prints each name verbatim: line output C-quotes a name holding a quote,
    # a backslash, a control character or a non-ASCII byte. Bytes, decoded below:
    # text mode turns a CR inside a name into a newline.
    done = subprocess.run(
        _git_names().git_argv("diff", "--name-only", "-z", "--no-renames", base_sha, "HEAD"),
        capture_output=True,
        timeout=60,
        check=False,
        env=_git_names().git_env(),
    )
    if done.returncode != 0:
        return None
    return {name for name in done.stdout.decode("utf-8").split("\0") if name}


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    """One git call for the closed read, built by ``git_names`` as ``changed_paths``'s is."""
    return subprocess.run(
        _git_names().git_argv(*args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
        env=_git_names().git_env(),
    )


def commit_time(sha: str) -> float | None:
    """The committer time of ``sha``, or None when it is not a SHA or not read."""
    if _SHA.fullmatch(sha) is None:
        return None
    done = _git("show", "-s", "--format=%ct", sha)
    text = done.stdout.strip()
    return float(text) if done.returncode == 0 and _WHOLE.fullmatch(text) else None


def is_ancestor(older: str, newer: str) -> bool:
    """True when commit ``older`` is in ``newer``'s history (either may be a short SHA)."""
    if not all(re.fullmatch(r"[0-9a-f]{7,40}", sha) for sha in (older, newer)):
        return False
    return _git("merge-base", "--is-ancestor", older, newer).returncode == 0


def tested_base() -> str | None:
    """The first parent of a two-parent ``HEAD``: the main commit this run tests.

    A pull request run checks out GitHub's merge commit, built on main's tip when
    the event fired. The event's ``base.sha`` can be older: GitHub does not always
    move it on a later push (`.github/scripts/code-review-history.sh` reads the
    same parent for that reason). Any other ``HEAD`` gives None.
    """
    done = _git("rev-list", "--parents", "-n", "1", "HEAD")
    parents = done.stdout.split()[1:]
    if done.returncode != 0 or len(parents) != 2 or _SHA.fullmatch(parents[0]) is None:
        return None
    return parents[0]


def read_closed(repo: str, token: str, base: str | None) -> list[dict[str, Any]]:
    """`closed_rows` for the main commit this run tests, whether or not another issue is open now.

    ``base`` is that commit, `tested_base`, never the event's ``base.sha``.
    With no merge commit checked out it is None and this adds nothing. A rate
    limit on this read is not waited for: the open read may already have spent
    the wait budget. A failed read adds nothing, so those tests run.
    """
    if base is None:
        return []
    base_time = commit_time(base)
    if base_time is None:
        return []
    since = datetime.fromtimestamp(base_time, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        closed = fetch_open_issues(repo, token, since=since, budget=0)
    except (IssueReadError, ValueError, OSError) as exc:
        print(f"::notice::Main-red skip: closed issues not read ({type(exc).__name__}).")
        return []

    def carries(first: str, last: str) -> bool:
        return is_ancestor(first, base) and is_ancestor(base, last)

    def green_after(number: int, last: str) -> bool:
        """The watcher's closing comment names a green commit past ``last``."""
        try:
            comments = fetch_open_issues(repo, token, budget=0, comments_of=number)
        except (IssueReadError, ValueError, OSError) as exc:
            print(
                f"::notice::Main-red skip: how #{number} closed was not read ({type(exc).__name__})."
            )
            return False
        green = green_close_sha(comments)
        return green is not None and green != last and is_ancestor(last, green)

    return closed_rows(closed, base_time, carries, green_after)


def _append(path: str | None, text: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)


def cmd_decide(env: dict[str, str]) -> int:
    plan: dict[str, Any] | None = None
    repo = env.get("REPO", "")
    try:
        event = env.get("EVENT_NAME", "")
        base_ref = env.get("BASE_BRANCH", "")
        labels = json.loads(env.get("LABELS") or "[]")
        if not isinstance(labels, list):
            raise ValueError("LABELS is not a JSON list")
        labels = [str(name) for name in labels]
        closed: list[dict[str, Any]] = []
        base: str | None = None
        if event != "pull_request" or base_ref != "main" or FULL_RUN_LABEL in labels:
            issues: list[Any] = []
        else:
            issues = fetch_open_issues(repo, env.get("GH_TOKEN", ""))
            base = tested_base()
            closed = read_closed(repo, env.get("GH_TOKEN", ""), base)
        # The PR's files are diffed from the main commit this run tests. A stale
        # event base.sha would miss a file the PR restored to that older content.
        # With no merge commit checked out, the event's base is the only one.
        diff_base = base or env.get("BASE_SHA", "")
        changed = changed_paths(diff_base) if issues or closed else set()
        plan, reason = decide(
            event=event,
            base_ref=base_ref,
            labels=labels,
            pr_body=env.get("PR_BODY", ""),
            repo=repo,
            issues=issues,
            changed_files=changed,
            closed=closed,
        )
    except Exception as exc:  # noqa: BLE001 - every failure runs the full suite
        plan = None
        detail = " ".join(str(exc).split())[:160]
        reason = f"Could not read the main-red issue ({type(exc).__name__}: {detail}): full suite."
        print(f"::warning::{reason}")
    value = json.dumps(plan, separators=(",", ":")) if plan else ""
    _append(env.get("GITHUB_OUTPUT"), f"main_red_skip={value}\n")
    _append(env.get("GITHUB_STEP_SUMMARY"), f"Main-red skip: {reason}\n")
    print(f"Main-red skip: {reason}")
    return 0


# -- the pytest plugin half --------------------------------------------------


def read_plan(raw: str | None, repo: str) -> tuple[int, list[str]] | None:
    """``(issue number, node ids)`` from $CI_MAIN_RED_SKIP, or None to deselect nothing.

    Validated again here: the value crossed a job boundary, and an id that
    fails the pattern, a count over the cap, or a malformed value deselects
    nothing at all.
    """
    if not raw:
        return None
    plan = json.loads(raw)
    if not isinstance(plan, dict):
        raise ValueError("not an object")
    number = plan.get("issue")
    nodeids = plan.get("nodeids")
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise ValueError("bad issue number")
    if not isinstance(nodeids, list) or not nodeids or len(nodeids) > MAX_DESELECT:
        raise ValueError("bad node id count")
    if not all(valid_nodeid(nodeid) for nodeid in nodeids):
        raise ValueError("a node id failed validation")
    if _REPO.fullmatch(repo) is None:
        raise ValueError("GITHUB_REPOSITORY has an unexpected shape")
    return number, list(dict.fromkeys(nodeids))


def summary_text(repo: str, number: int, nodeids: list[str]) -> str:
    lines = [
        f"### Deselected: {len(nodeids)} test(s) red on main, wherever this shard collects them",
        "",
        f"From {issue_url(repo, number)}. Push runs on main still run them. "
        f"Add the `{FIX_LABEL}` label, or name the issue in the PR body, to run them here.",
        "",
    ]
    lines += [f"- `{nodeid}`" for nodeid in nodeids]
    return "\n".join(lines) + "\n\n"


_PLAN_ATTR = "_ci_main_red_skip_plan"


def pytest_configure(config: Any) -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    try:
        plan = read_plan(os.environ.get(ENV_NAME), repo)
    except (ValueError, TypeError) as exc:
        plan = None
        if not hasattr(config, "workerinput"):
            print(f"::warning::{ENV_NAME} ignored ({exc}); running every test.", file=sys.stderr)
    # No job summary from here: the Linux shards run pytest as an unprivileged
    # user that cannot write $GITHUB_STEP_SUMMARY (run-as-runner). The workflow's
    # own `summary` step, as the runner identity, writes it.
    setattr(config, _PLAN_ATTR, plan)


def pytest_collection_modifyitems(session: Any, config: Any, items: list[Any]) -> None:
    plan = getattr(config, _PLAN_ATTR, None)
    if plan is None:
        return
    wanted = {without_group(nodeid) for nodeid in plan[1]}
    deselected = [item for item in items if without_group(item.nodeid) in wanted]
    if deselected:
        items[:] = [item for item in items if without_group(item.nodeid) not in wanted]
        config.hook.pytest_deselected(items=deselected)


def pytest_terminal_summary(terminalreporter: Any, exitstatus: Any, config: Any) -> None:
    plan = getattr(config, _PLAN_ATTR, None)
    if plan is not None:
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        terminalreporter.write_line(
            f"main-red: deselected wherever collected, {len(plan[1])} node id(s) red on main "
            f"({issue_url(repo, plan[0])})"
        )


def cmd_summary(env: dict[str, str]) -> int:
    """Write the shard's job summary for $CI_MAIN_RED_SKIP; never fails the step."""
    repo = env.get("GITHUB_REPOSITORY", "")
    try:
        plan = read_plan(env.get(ENV_NAME), repo)
    except (ValueError, TypeError) as exc:
        print(f"::warning::{ENV_NAME} ignored ({exc}); running every test.")
        return 0
    if plan is None:
        print("Main-red skip: nothing deselected on this shard.")
        return 0
    text = summary_text(repo, *plan)
    _append(env.get("GITHUB_STEP_SUMMARY"), text)
    print(text, end="")
    return 0


# The measure pass's own coverage data file: see `cmd_measure`.
MEASURE_DATA = ".coverage-measure"


def cmd_measure(env: dict[str, str], pytest_args: list[str]) -> int:
    """Run the deselected node ids once more, for coverage only; never fails the step.

    The pass writes its own data file, and only a pytest run that exits 0 is
    renamed to where the shard's `coverage combine` folds it in: a red test that
    fails can reach lines a passing run does not, and counting those would let a
    real drop through. The ids reach pytest as argv elements built here, never as
    shell words.
    """
    repo = env.get("GITHUB_REPOSITORY", "")
    try:
        plan = read_plan(env.get(ENV_NAME), repo)
    except (ValueError, TypeError) as exc:
        print(f"::warning::{ENV_NAME} ignored ({exc}); nothing to measure.")
        return 0
    if plan is None:
        print("Main-red skip: nothing deselected, nothing to measure.")
        return 0
    nodeids = [without_group(nodeid) for nodeid in plan[1]]
    # Without GITHUB_ACTIONS the suite writes no ::error annotation for them:
    # they are main's reds, not this pull request's.
    child = {key: value for key, value in _measure_env(env).items() if key != "GITHUB_ACTIONS"}
    child["COVERAGE_FILE"] = MEASURE_DATA
    done = subprocess.run(
        [sys.executable, "-m", "pytest", *pytest_args, *nodeids], env=child, check=False
    )
    counted = "not counted"
    if done.returncode == 0:
        counted = "counted"
        for path in Path.cwd().glob(MEASURE_DATA + "*"):
            path.rename(path.with_name(".coverage.measure" + path.name[len(MEASURE_DATA) :]))
    print(
        f"Main-red skip: ran {len(nodeids)} test(s) red on main for coverage only; "
        f"pytest exit {done.returncode}, {counted}."
    )
    return 0


COMMANDS = {"decide": cmd_decide, "summary": cmd_summary}


def main(argv: list[str], env: dict[str, str]) -> int:
    if argv[:1] == ["measure"]:
        return cmd_measure(env, argv[1:])
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print("usage: ci_main_red_skip.py decide|summary|measure <pytest args>", file=sys.stderr)
        return 2
    return COMMANDS[argv[0]](env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], dict(os.environ)))
