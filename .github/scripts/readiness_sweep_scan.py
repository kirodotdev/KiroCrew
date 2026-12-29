#!/usr/bin/env python3
"""Scan every open pull request for pr-readiness-sweep.yml, over GraphQL.

The sweep needs three facts per open pull request: its head SHA, the state and
timestamp of the "PR Readiness" commit status on that SHA, and the newest
completed / newest failure-class check-run on it. Read over REST that is one
`/statuses` call plus one or two `/check-runs` calls PER pull request -- about
1500-2500 requests per sweep at 500 open PRs, four sweeps an hour, on the
installation REST pool that every workflow in this repository shares. On
2026-09-15 that pool was exhausted: 36 `PR Readiness` runs and every AI review
lane failed closed, and this sweep's own log read `statuses lookup failed;
skipping` for pull request after pull request -- the backstop taken out by its
own cost, exactly when a frozen status could not be corrected by anything else.

GraphQL bills against a SEPARATE pool, and one query carries all three facts for
a page of pull requests. So the whole scan stays off the REST pool and the
sweep no longer competes with the lanes it exists to unfreeze.

A pull request whose rollup runs past 100 contexts needs its next page read by
commit. Up to CONTEXTS_BATCH_SIZE of a page's pull requests share one request for
it, each commit under its own alias, because a request per pull request grows
with the open set: on 2026-11-29 that was 350 requests, about 40% of a
450-second scan.

Page size starts at 12 and that number is measured, not chosen for tidiness.
Asking for each pull request's `statusCheckRollup.contexts(first: 100)` alongside
the status, `first: 100` and `first: 50` both answered HTTP 504 and `first: 25`
took 4s while this repository's pull requests carried fewer check-runs. On
2026-11-29, with 46% of the open set past 100 contexts, a page of 25 took 6.6 to
22 seconds against GraphQL's 10-second limit and the same page answered HTTP 504
on every replayed scan that asked for it, while 245 pages of 12 took 0.8 to 6.9
seconds and none failed.

Page cost is content-dependent, so a page that times out at 12 can time out at
12 on every sweep, and ending the walk there would leave every pull request
older than that page unscanned for good. A page that fails its three attempts
is therefore retried at the SAME cursor with a smaller size, halving 12 -> 6 ->
3 -> 1. The three attempts at the original size rule out a transient, so
each smaller size is probed once. Once a size succeeds the walk continues from
that page's `endCursor` AT THAT SIZE for the rest of the sweep -- the size is
never grown back within a sweep, the next sweep starts at 12 again. That keeps
the request count bounded: each size is given up at most once per sweep, so the
fallback adds at most 12 failed requests (3 attempts at 12 plus 3 at each size
it later fails at, or one probe each when the whole cascade fails at once), and
in the worst case -- a sweep forced down to size 1 on its first page -- one
request per remaining open pull request. GraphQL charges points by the nodes
asked for (one point a call at least), not by the request, so the smaller
pages cost about the same budget spread over more, slower calls.

Output is one JSON object per line on stdout, one per open pull request:

    {"number": 123, "sha": "<oid>", "pr_updated_at": "<ISO8601>",
     "readiness": {"state": "pending", "updated_at": "<ISO8601>",
                   "description": "<text>"} | null,
     "newest_completed_check_at": "<ISO8601>" | null,
     "newest_failed_check_at": "<ISO8601>" | null,
     "newest_review_at": "<ISO8601>" | null,
     "comments_read": true,
     "newest_comment_at": "<ISO8601>" | null,
     "dispositions_read": true,
     "newest_disposition_at": "<ISO8601>" | null,
     "running_checks": 0,
     "checks_complete": true}

Three of those facts exist so the sweep can skip a REST read per pull request,
and each says whether it was READ, because the sweep skips only on an answer:

- `readiness.description` is the status's own description (`""` when it has
  none). The key is ABSENT when the answer did not carry it, and the sweep then
  reads the description over REST.
- `newest_comment_at` is the newest `updatedAt` across the pull request's issue
  comments, null when it has none. It is an answer only when `comments_read` is
  true; when false the sweep makes its comment read as if this field did not
  exist. A disposition record is an issue comment, so one created or edited
  after a verdict makes this timestamp newer than the verdict: the sweep reads
  the comments exactly when that holds.
- `newest_disposition_at` is the `updatedAt` of the newest disposition record
  changed after the readiness verdict, null when none was. It is an answer only
  when `dispositions_read` is true. The scan reads it for every pull request
  whose newest comment is newer than its verdict, holding those rows until a
  batch is full or the walk ends, which are the
  ones the sweep would read over REST: their DISPOSITION_COMMENTS most recently
  updated comments, DISPOSITION_BATCH_SIZE pull requests a request. Comments
  come newest-updated first, so the first record met is the newest, and the
  first comment no newer than the verdict ends the search. Running out of
  comments before either, a failed request and a field error all leave
  `dispositions_read` false, and the sweep makes its REST read.

The description and the newest comment ride on `PR_PAGE_QUERY`. A page that
query cannot get is asked once more with `PR_PAGE_QUERY_PLAIN`, the same query
without them, before the page size is reduced: if that answers, the rest of the
sweep uses the plain query and every record says "not read", so the sweep makes
its REST reads instead of skipping any. One extra request per page failure, at
most.

A 200 body can carry `errors` next to usable `data`: GitHub nulls the one field
it could not resolve (one pull request's rollup timing out, say) and reports it
under `errors` with the field's path, and the rest of the page is intact. Such
a page is kept and its cursor followed. The pull requests the errors touched are
told apart by that path: one whose readiness status could not be read is LEFT
OUT of the output, because an emitted record with a null `readiness` would read
as "no verdict published" and re-fire that pull request on transient trouble;
one whose rollup could not be read is emitted with `checks_complete: false`, so
the evidence is marked partial rather than read as "no checks"; one whose
review timeline could not be read is still emitted, with a null
`newest_review_at`, since missing review evidence can only fail to re-fire;
one whose comments could not be read is emitted with `comments_read: false`.
Only a body whose `data` lacks the connection being walked is a failed attempt.

Degradation is deliberate: when even a page of one pull request fails, the walk
ends with a `::warning::` (saying how many pull requests were emitted before
it) and exit 0, because a cursor is only obtainable from the page that failed.
The pull requests past it are simply not scanned this sweep and the next sweep
retries them -- the same trade the workflow's concurrency block already takes,
which is to run less completely rather than not at all. A stale verdict
survives 15 more minutes; a sweep that exits non-zero rescues nothing at all.

stdlib only: the workflow runs this straight off a sparse checkout with no
`pip install` step, and `gh` (already authenticated by `GH_TOKEN`) is the only
external command.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess  # noqa: S404 - fixed argv, no shell
import sys
import time
from typing import Any

# Measured ceiling, not a guess. See the module docstring: 25 and larger time out.
PR_PAGE_SIZE = 12
# A GraphQL connection serves at most 100 nodes per request, and on 2026-11-29
# 350 of this repository's 755 open pull requests carried more than 100 rollup
# contexts -- so a pull request routinely exceeds one page, and `hasNextPage`
# must be followed.
CONTEXTS_PAGE_SIZE = 100
# How many pull requests' next rollup pages one request reads. Measured
# 2026-11-29 on this repository: 50 such pages took 23.5 s at one per request and
# 3.9 s at ten per request. Ten pages are at most 1,000 nodes, fewer than the
# 1,200 a page of PR_PAGE_SIZE pull requests asks for, so a batch stays inside
# the GraphQL timeout even when every page in it is full.
CONTEXTS_BATCH_SIZE = 10

# The prefix a disposition record's body starts with: the literal the sweep's
# REST read selects on, which test_readiness_sweep_scan.py compares with this.
DISPOSITION_MARKER = "<!-- ai-review-disposition "
# How many pull requests' comments one request reads, and how many comments of
# each. Measured 2026-11-29 on the 400 open pull requests whose newest comment
# was newer than their verdict: 399 had at most 6 comments newer than it, and 20
# requests of 20 pull requests read them all in 19 seconds, at most 1.2 each.
DISPOSITION_BATCH_SIZE = 20
DISPOSITION_COMMENTS = 10

# The failure class, as GraphQL spells it. Semantically identical to the
# lower-case list the workflow's REST reader used
# (failure/timed_out/cancelled/action_required/stale/startup_failure); GraphQL
# enums are UPPER_CASE. test_readiness_sweep_scan.py compares the two
# case-insensitively so they cannot drift apart.
FAILURE_CONCLUSIONS = frozenset(
    {
        "FAILURE",
        "TIMED_OUT",
        "CANCELLED",
        "ACTION_REQUIRED",
        "STALE",
        "STARTUP_FAILURE",
    }
)

# The workflows readiness waits on: pr-readiness.yml's `on.workflow_run`
# list, whose `in_progress` holds the verdict. A queued or running check-run
# of any other Actions workflow (`macOS Tests (on demand)`, say) is not a lane
# the sweep's debounce waits for. test_readiness_sweep_scan.py compares the
# two lists so they cannot drift apart.
MONITORED_WORKFLOWS = frozenset(
    {
        "CI",
        "Fast Gate",
        "Build",
        "Code Review",
        "PR Hygiene",
        "Issue Gate",
        "PR Policy",
        "Opus 5.5 Review",
        "GPT 6.2 Review",
        # The name before the rename, carried by a re-run of an older run.
        "GPT 6.1 Review",
        "Design Review",
        "UX Review",
        "First Principles Review",
        "Security Scope Review",
        "CodeQL",
        "Internal Content Scan Gate",
        "Sensitive Change Review (approval)",
    }
)

ATTEMPTS = 3
# Two waits for three attempts.
BACKOFF_SECONDS = (2.0, 4.0)

# One page of open pull requests with everything the sweep decides on.
#
# `commits(last: 1)` is the head commit. `status.contexts` is the COMMIT STATUS
# list, which is where "PR Readiness" lives and which GraphQL returns already
# collapsed to the latest status per context -- the same answer REST's
# newest-first `/statuses` first entry gave. The rollup is a different thing: it
# mixes check-runs in, and the readiness verdict must never be read from it.
#
# `timelineItems` carries the newest human-review activity: readiness blocks on
# a changes-requested review of the head, and a review submission or dismissal
# emits no event pr-readiness.yml hears, so the sweep is what re-evaluates it.
# The last 10 items, not 1, because a review sits in the timeline where it was
# STARTED: one drafted before a dismissal and submitted after it is behind that
# dismissal, so the newest timestamp is taken across the window.
#
# `$first` is the page size, 12 until a page fails (see the module docstring).
#
# CREATED_AT DESC, newest pull request first. The order decides nothing about
# which pull request the sweep re-fires, but it decides whether every one is
# read: `updatedAt` moves while the walk runs, and a pull request updated after
# its page was passed jumps ahead of the cursor and is not read in that scan
# (1-2 a scan, measured under UPDATED_AT DESC). The creation time
# never moves, so every pull request open when the walk starts is read once.
#
# Two fragments are optional, and PR_PAGE_QUERY carries both:
#
# - `StatusContext.description`, the text pr-readiness.yml writes beside the
#   state. The sweep classifies a pending by it.
# - the pull request's most recently updated issue comment:
#   `comments(first: 1, orderBy: {field: UPDATED_AT, direction: DESC})`.
#   `IssueCommentOrderField` has the one value UPDATED_AT, and `updatedAt` moves
#   on an edit as well as on creation, so this is the newest change to any issue
#   comment. One node, no body.
#
# PR_PAGE_QUERY_PLAIN is the same document without them; see the module
# docstring for when it is used.
_PR_PAGE_QUERY_TEMPLATE = """
query($owner: String!, $name: String!, $first: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: $first, after: $cursor,
                 orderBy: {field: CREATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        updatedAt
        headRefOid%(comments)s
        timelineItems(last: 10,
                      itemTypes: [PULL_REQUEST_REVIEW, REVIEW_DISMISSED_EVENT]) {
          nodes {
            __typename
            ... on PullRequestReview { submittedAt }
            ... on ReviewDismissedEvent { createdAt }
          }
        }
        commits(last: 1) {
          nodes {
            commit {
              status { contexts { context state createdAt%(description)s } }
              statusCheckRollup {
                contexts(first: 100) {
                  totalCount
                  pageInfo { hasNextPage endCursor }
                  nodes {
                    __typename
                    ... on CheckRun {
                      status conclusion completedAt
                      checkSuite { workflowRun { workflow { name } } }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""

COMMENTS_FRAGMENT = """
        comments(first: 1, orderBy: {field: UPDATED_AT, direction: DESC}) {
          nodes { updatedAt }
        }"""
PR_PAGE_QUERY = _PR_PAGE_QUERY_TEMPLATE % {
    "comments": COMMENTS_FRAGMENT,
    "description": " description",
}
PR_PAGE_QUERY_PLAIN = _PR_PAGE_QUERY_TEMPLATE % {"comments": "", "description": ""}

# Remaining rollup pages for ONE commit, reached by oid. There is no way to
# resume a nested connection from the pull-request query, so the commit is
# re-addressed directly.
CONTEXTS_PAGE_QUERY = """
query($owner: String!, $name: String!, $oid: GitObjectID!, $after: String!) {
  repository(owner: $owner, name: $name) {
    object(oid: $oid) {
      ... on Commit {
        statusCheckRollup {
          contexts(first: 100, after: $after) {
            totalCount
            pageInfo { hasNextPage endCursor }
            nodes {
              __typename
              ... on CheckRun {
                status conclusion completedAt
                checkSuite { workflowRun { workflow { name } } }
              }
            }
          }
        }
      }
    }
  }
}
"""

# CONTEXTS_PAGE_QUERY for several commits in one request: commit `i` answers
# under the alias `c<i>`, with its own `$oid<i>` and `$after<i>`. The selection
# is the single query's, field for field, and test_readiness_sweep_scan.py
# compares the two so they cannot drift apart.
_CONTEXTS_BATCH_COMMIT = """
    c%(i)d: object(oid: $oid%(i)d) {
      ... on Commit {
        statusCheckRollup {
          contexts(first: 100, after: $after%(i)d) {
            totalCount
            pageInfo { hasNextPage endCursor }
            nodes {
              __typename
              ... on CheckRun {
                status conclusion completedAt
                checkSuite { workflowRun { workflow { name } } }
              }
            }
          }
        }
      }
    }"""
_CONTEXTS_BATCH_ALIAS = re.compile(r"c([0-9]+)")


def contexts_batch_query(count: int) -> str:
    """The rollup-page query for `count` commits at once."""
    variables = "".join(f", $oid{i}: GitObjectID!, $after{i}: String!" for i in range(count))
    commits = "".join(_CONTEXTS_BATCH_COMMIT % {"i": i} for i in range(count))
    return (
        f"\nquery($owner: String!, $name: String!{variables}) {{\n"
        f"  repository(owner: $owner, name: $name) {{{commits}\n  }}\n}}\n"
    )


# Several pull requests' most recently updated issue comments, each under the
# alias `p<i>` with its own `$n<i>`. `updatedAt` moves on an edit as well as on
# creation, the same order the page query's newest-comment field reads.
_DISPOSITIONS_PULL_REQUEST = """
    p%(i)d: pullRequest(number: $n%(i)d) {
      comments(first: %(comments)d, orderBy: {field: UPDATED_AT, direction: DESC}) {
        pageInfo { hasNextPage }
        nodes { updatedAt body }
      }
    }"""
_DISPOSITIONS_ALIAS = re.compile(r"p([0-9]+)")


def dispositions_batch_query(count: int) -> str:
    """The disposition-record query for `count` pull requests at once."""
    variables = "".join(f", $n{i}: Int!" for i in range(count))
    pulls = "".join(
        _DISPOSITIONS_PULL_REQUEST % {"i": i, "comments": DISPOSITION_COMMENTS}
        for i in range(count)
    )
    return (
        f"\nquery($owner: String!, $name: String!{variables}) {{\n"
        f"  repository(owner: $owner, name: $name) {{{pulls}\n  }}\n}}\n"
    )


# Where a field error's `path` enters the pull-request page: everything after
# the node index names the field that came back null.
PR_NODES_PATH = ("repository", "pullRequests", "nodes")


class Counters:
    """What the closing `::notice::` reports."""

    def __init__(self) -> None:
        self.pull_requests = 0
        self.pr_pages = 0
        self.context_pages = 0
        self.context_requests = 0
        self.dispositions_asked = 0
        self.dispositions_read = 0
        self.disposition_requests = 0
        self.oversized = 0
        self.shrinks = 0
        self.left_out = 0
        self.plain_pages = 0


def _graphql(
    query: str,
    variables: dict[str, str | int],
    *,
    required: tuple[str, ...],
    attempts: int = ATTEMPTS,
) -> tuple[dict[str, Any] | None, str]:
    """Run one `gh api graphql` call with retries; `(document, "")` or `(None, reason)`.

    A nullable variable that is absent from the map is null to the server, which
    is how the first page asks for no cursor. String values go over `-f` (raw
    string), never `-F`: `-F` applies magic type conversion, and a cursor that
    happened to be all digits would be sent as a number and rejected. Integer
    values (the page size, an `Int!`) go over `-F` for exactly that conversion.

    A body is usable when `data` carries every step of `required` non-null --
    the connection the caller is about to walk. It is returned even when the
    body also carries `errors` (field-level failures GitHub reports alongside
    the fields it nulled); the caller reads `document["errors"]` and marks what
    they touched. A body with no usable `data` is a failed attempt like a
    non-zero exit, and is retried.
    """
    argv = ["gh", "api", "graphql", "-f", f"query={query}"]
    for name, value in variables.items():
        argv += ["-F" if isinstance(value, int) else "-f", f"{name}={value}"]

    reason = "unknown failure"
    for attempt in range(attempts):
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            argv, capture_output=True, text=True
        )
        if proc.returncode != 0:
            reason = _first_line(proc.stderr) or f"gh exited {proc.returncode}"
        else:
            try:
                document = json.loads(proc.stdout)
            except (ValueError, TypeError):
                reason = "gh returned a response that is not JSON"
            else:
                if isinstance(document, dict) and _usable(document.get("data"), required):
                    return document, ""
                errors = document.get("errors") if isinstance(document, dict) else None
                reason = _error_summary(errors) if errors else "GraphQL response carried no data"
        if attempt + 1 < attempts:
            time.sleep(BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)])
    return None, reason


def _usable(data: Any, required: tuple[str, ...]) -> bool:
    node = data
    for key in required:
        if not isinstance(node, dict):
            return False
        node = node.get(key)
    return node is not None


def _first_line(text: str | None) -> str:
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def _error_summary(errors: Any) -> str:
    if isinstance(errors, list):
        messages = [
            str(entry.get("message", entry))
            for entry in errors
            if isinstance(entry, dict) or entry is not None
        ]
        if messages:
            return "; ".join(messages[:3])
    return "GraphQL returned errors"


def _errors_by_pr_node(errors: Any) -> tuple[dict[int, set[str]], bool]:
    """Attribute each field error to the page node it nulled.

    Returns `(touched, page_wide)`: `touched[i]` holds `"checks"` when an error
    path under node `i` runs through `statusCheckRollup`, `"reviews"` when it
    runs through `timelineItems`, `"comments"` when it runs through `comments`,
    and `"status"` for any other field of that node (the status list, or the commit above it, which nulls the status too).
    An error with no path under the page's nodes cannot be placed and sets
    `page_wide`, which the caller treats as touching every node every way.
    """
    touched: dict[int, set[str]] = {}
    page_wide = False
    for entry in errors if isinstance(errors, list) else []:
        path = entry.get("path") if isinstance(entry, dict) else None
        prefix = tuple(path[: len(PR_NODES_PATH)]) if isinstance(path, list) else ()
        deep = prefix == PR_NODES_PATH and len(path) > len(PR_NODES_PATH)
        index = path[len(PR_NODES_PATH)] if deep else None
        if not isinstance(index, int):
            page_wide = True
            continue
        rest = path[len(PR_NODES_PATH) + 1 :]
        if "statusCheckRollup" in rest:
            kind = "checks"
        elif "timelineItems" in rest:
            kind = "reviews"
        elif "comments" in rest:
            kind = "comments"
        else:
            kind = "status"
        touched.setdefault(index, set()).add(kind)
    return touched, page_wide


def _head_commit(pr: dict[str, Any]) -> dict[str, Any]:
    nodes = ((pr.get("commits") or {}).get("nodes")) or []
    if not nodes:
        return {}
    return (nodes[0] or {}).get("commit") or {}


def _readiness(commit: dict[str, Any], status_context: str) -> dict[str, str] | None:
    """The commit status for `status_context`, or None when the SHA carries none.

    Read from `status.contexts` and never from the rollup: the rollup interleaves
    check-runs, and a check-run named like the aggregate would then be able to
    decide the sweep. States are lower-cased to the spelling the workflow's
    `case` arms use (GitHub's REST spelling).

    `description` is present only when the answer carried the field, so a
    record from the plain query says nothing about it and the sweep reads it
    over REST. A status with no description answers `""`.
    """
    contexts = ((commit.get("status") or {}).get("contexts")) or []
    for context in contexts:
        if (context or {}).get("context") != status_context:
            continue
        verdict = {
            "state": str(context.get("state") or "").lower(),
            "updated_at": str(context.get("createdAt") or ""),
        }
        if "description" in context:
            verdict["description"] = str(context.get("description") or "")
        return verdict
    return None


def _fold_checks(nodes: list[Any], completed: list[str], failed: list[str]) -> int:
    """Accumulate completion timestamps from one page of rollup contexts.

    Returns how many check-runs on the page have not completed yet (queued or
    in progress). The sweep holds a "check completed later" re-fire while any
    is still running, because the next completion would re-open it. A
    check-run filed under an Actions workflow outside MONITORED_WORKFLOWS is
    not counted: readiness does not wait on that workflow, and one can stay
    queued for hours. One with no workflow run (another app's check) still
    is. Every completion stays evidence.

    Non-CheckRun nodes (the commit statuses the rollup mixes in) carry no
    conclusion and are skipped -- the readiness verdict is read from
    `status.contexts` instead, so nothing is lost here.
    """
    running = 0
    for node in nodes:
        if not isinstance(node, dict) or node.get("__typename") != "CheckRun":
            continue
        if node.get("status") != "COMPLETED":
            run = (node.get("checkSuite") or {}).get("workflowRun") or {}
            workflow = (run.get("workflow") or {}).get("name")
            if workflow is None or workflow in MONITORED_WORKFLOWS:
                running += 1
            continue
        at = node.get("completedAt")
        if not at:
            continue
        completed.append(str(at))
        if str(node.get("conclusion") or "").upper() in FAILURE_CONCLUSIONS:
            failed.append(str(at))
    return running


def _newest(values: list[str]) -> str | None:
    """Chronological max. GitHub emits zero-padded UTC ISO 8601, so max() is sound."""
    return max(values) if values else None


def _newest_review(pr: dict[str, Any]) -> str | None:
    """Newest review submission or dismissal across the timeline window.

    A review that is still a draft has no `submittedAt` and is not evidence:
    nobody but its author can see it, and readiness does not read it.
    """
    nodes = ((pr.get("timelineItems") or {}).get("nodes")) or []
    stamps: list[str] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        at = node.get("submittedAt") or node.get("createdAt")
        if at:
            stamps.append(str(at))
    return _newest(stamps)


def _newest_comment(pr: dict[str, Any]) -> tuple[bool, str | None]:
    """`(read, newest updatedAt)` for the pull request's issue comments.

    `read` is False when the answer carries no usable `comments` connection:
    the plain query never asks for it, and a field error nulls it. A pull
    request with no comment at all is read, with no timestamp.
    """
    connection = pr.get("comments")
    if not isinstance(connection, dict) or not isinstance(connection.get("nodes"), list):
        return False, None
    stamps = [
        str(node["updatedAt"])
        for node in connection["nodes"]
        if isinstance(node, dict) and node.get("updatedAt")
    ]
    if len(stamps) != len(connection["nodes"]):
        # A node with no timestamp is not an answer about that comment.
        return False, None
    return True, _newest(stamps)


class _Rollup:
    """One head's check-run evidence, folded page by page."""

    def __init__(self, number: int, sha: str, complete: bool) -> None:
        self.number = number
        self.sha = sha
        self.complete = complete
        self.completed: list[str] = []
        self.failed: list[str] = []
        self.running = 0
        # The cursor of the next rollup page to read, None once none is left.
        self.after: str | None = None

    def fold(self, contexts: dict[str, Any]) -> None:
        """Fold one page of rollup contexts and note where the next one starts."""
        self.running += _fold_checks(contexts.get("nodes") or [], self.completed, self.failed)
        page_info = contexts.get("pageInfo") or {}
        self.after = None
        if page_info.get("hasNextPage"):
            cursor = page_info.get("endCursor")
            if cursor:
                self.after = str(cursor)
            else:
                # hasNextPage with no cursor: nothing can resume the walk.
                self.complete = False

    def stop(self) -> None:
        """Mark the pages past this point as never read."""
        self.complete = False
        self.after = None


def _scan_pr(
    pr: dict[str, Any],
    *,
    status_context: str,
    counters: Counters,
    checks_complete: bool = True,
    comments_usable: bool = True,
) -> tuple[dict[str, Any], _Rollup] | None:
    """One output record from its page, and the rollup it still needs read.

    `checks_complete=False` when the page already nulled the rollup, and
    `comments_usable=False` when it reported an error under the comments. The
    record's check-run fields are filled by `_with_evidence` once
    `_read_rollup_pages` has read the pages past the first.
    """
    number = pr.get("number")
    sha = pr.get("headRefOid")
    if not isinstance(number, int) or not sha:
        return None

    commit = _head_commit(pr)
    rollup = _Rollup(number, str(sha), checks_complete)
    contexts = ((commit.get("statusCheckRollup") or {}).get("contexts")) or {}
    rollup.fold(contexts)
    total = contexts.get("totalCount") or 0
    if isinstance(total, int) and total > CONTEXTS_PAGE_SIZE:
        counters.oversized += 1

    comments_read, newest_comment = _newest_comment(pr) if comments_usable else (False, None)
    record = {
        "number": number,
        "sha": str(sha),
        "pr_updated_at": str(pr.get("updatedAt") or ""),
        "readiness": _readiness(commit, status_context),
        "newest_completed_check_at": None,
        "newest_failed_check_at": None,
        "newest_review_at": _newest_review(pr),
        "comments_read": comments_read,
        "newest_comment_at": newest_comment,
        "dispositions_read": False,
        "newest_disposition_at": None,
        "running_checks": 0,
        "checks_complete": checks_complete,
    }
    return record, rollup


def _with_evidence(record: dict[str, Any], rollup: _Rollup) -> dict[str, Any]:
    """The record with the check-run evidence of every rollup page read."""
    record["newest_completed_check_at"] = _newest(rollup.completed)
    record["newest_failed_check_at"] = _newest(rollup.failed)
    record["running_checks"] = rollup.running
    record["checks_complete"] = rollup.complete
    return record


def _read_rollup_pages(
    rollups: list[_Rollup], *, owner: str, name: str, counters: Counters
) -> None:
    """Read every rollup page past the first for these heads.

    Up to CONTEXTS_BATCH_SIZE heads share a request, round after round until no
    head has a page left. A batch of one, and every head of a batch whose
    request did not answer for the batch as a whole, is read on its own with
    CONTEXTS_PAGE_QUERY, so batching can cost requests but never evidence.
    """
    waiting = [rollup for rollup in rollups if rollup.after]
    while waiting:
        for start in range(0, len(waiting), CONTEXTS_BATCH_SIZE):
            batch = waiting[start : start + CONTEXTS_BATCH_SIZE]
            if len(batch) > 1 and _read_batch(batch, owner=owner, name=name, counters=counters):
                continue
            for rollup in batch:
                _read_one(rollup, owner=owner, name=name, counters=counters)
        waiting = [rollup for rollup in waiting if rollup.after]


def _read_one(rollup: _Rollup, *, owner: str, name: str, counters: Counters) -> None:
    """Read one head's next rollup page in a request of its own."""
    document, reason = _graphql(
        CONTEXTS_PAGE_QUERY,
        {"owner": owner, "name": name, "oid": rollup.sha, "after": str(rollup.after)},
        required=("repository",),
    )
    if document is None:
        rollup.stop()
        print(
            f"::warning::readiness sweep scan: PR #{rollup.number} check-run page failed "
            f"{ATTEMPTS} GraphQL attempts ({reason}); evaluating it on the pages "
            "already read. Never falls back to REST -- the shared REST pool is "
            "what this scan exists to stay out of.",
            file=sys.stderr,
        )
        return
    counters.context_requests += 1
    counters.context_pages += 1
    contexts = (
        (((document.get("data") or {}).get("repository") or {}).get("object") or {}).get(
            "statusCheckRollup"
        )
        or {}
    ).get("contexts") or {}
    _fold_follow_up(rollup, contexts, document.get("errors"))


def _read_batch(batch: list[_Rollup], *, owner: str, name: str, counters: Counters) -> bool:
    """Read the next rollup page of every head in `batch` in one request.

    False, with nothing folded, when the request failed or an error in its
    answer names no commit of the batch: the caller then reads each head on its
    own, which places every error on the pull request it belongs to.
    """
    variables: dict[str, str | int] = {"owner": owner, "name": name}
    for index, rollup in enumerate(batch):
        variables[f"oid{index}"] = rollup.sha
        variables[f"after{index}"] = str(rollup.after)
    document, _reason = _graphql(
        contexts_batch_query(len(batch)), variables, required=("repository",)
    )
    if document is None:
        return False
    errors = _errors_by_alias(document.get("errors"), _CONTEXTS_BATCH_ALIAS, len(batch))
    if errors is None:
        return False
    counters.context_requests += 1
    repository = (document.get("data") or {}).get("repository") or {}
    for index, rollup in enumerate(batch):
        counters.context_pages += 1
        commit = repository.get(f"c{index}") or {}
        contexts = ((commit.get("statusCheckRollup") or {}).get("contexts")) or {}
        _fold_follow_up(rollup, contexts, errors.get(index))
    return True


def _errors_by_alias(
    errors: Any, alias: re.Pattern[str], count: int
) -> dict[int, list[Any]] | None:
    """A batch answer's field errors by the alias under `repository` their path runs through.

    None when an error cannot be placed: its path names no alias of the batch.
    """
    placed: dict[int, list[Any]] = {}
    for entry in errors if isinstance(errors, list) else []:
        index = _alias_index(entry.get("path") if isinstance(entry, dict) else None, alias, count)
        if index is None:
            return None
        placed.setdefault(index, []).append(entry)
    return placed


def _alias_index(path: Any, alias: re.Pattern[str], count: int) -> int | None:
    """The batch position that an error path's `repository.<alias>` names, or None."""
    if not isinstance(path, list) or len(path) < 2 or path[0] != "repository":
        return None
    match = alias.fullmatch(path[1]) if isinstance(path[1], str) else None
    if match is None:
        return None
    index = int(match.group(1))
    return index if index < count else None


def _fold_follow_up(rollup: _Rollup, contexts: dict[str, Any], errors: Any) -> None:
    """Fold a rollup page past the first, marking where the answer fell short."""
    rollup.fold(contexts)
    if errors:
        # A field error nulled part of this page: whatever it held past the
        # nodes that did arrive was never read.
        rollup.stop()
        print(
            f"::warning::readiness sweep scan: PR #{rollup.number} check-run page answered "
            f"with field errors ({_error_summary(errors)}); evaluating "
            "it on the nodes that arrived.",
            file=sys.stderr,
        )
    elif not contexts:
        # `hasNextPage` promised more, and the follow-up resolved to nothing:
        # the head moved between the two queries (`object: null`), or the
        # rollup vanished. Either way the pages past this one were never
        # read, and saying otherwise would let a stale-green verdict pass as
        # fully evidenced.
        rollup.stop()


_GITHUB_INSTANT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def _instant(value: Any) -> str | None:
    """A GitHub timestamp, or None when the value is not one.

    GitHub writes zero-padded UTC ISO 8601 to the second, so two of these
    compare chronologically as strings, the property `_newest` rests on too.
    """
    return value if isinstance(value, str) and _GITHUB_INSTANT.fullmatch(value) else None


def _comments_changed_after_verdict(record: dict[str, Any]) -> bool:
    """Whether the sweep would read this pull request's comments for a disposition record."""
    verdict = _instant((record.get("readiness") or {}).get("updated_at"))
    newest = _instant(record.get("newest_comment_at"))
    if record.get("comments_read") is not True or verdict is None or newest is None:
        return False
    return newest > verdict


def _newest_disposition(connection: Any, verdict: str) -> tuple[bool, str | None]:
    """`(read, newest)` from a pull request's most recently updated issue comments.

    `newest` is the `updatedAt` of the newest disposition record changed after
    `verdict`, None when none was. The comments come newest-updated first, so
    the first record met is the newest one, and the first comment no newer than
    the verdict proves that no record changed after it. `read` is False when
    the comments run out before either while more exist, or when a comment is
    not an answer because it lacks its timestamp or its body.
    """
    nodes = connection.get("nodes") if isinstance(connection, dict) else None
    if not isinstance(nodes, list):
        return False, None
    for node in nodes:
        updated = _instant(node.get("updatedAt")) if isinstance(node, dict) else None
        body = node.get("body") if isinstance(node, dict) else None
        if updated is None or not isinstance(body, str):
            return False, None
        if updated <= verdict:
            return True, None
        if body.startswith(DISPOSITION_MARKER):
            return True, updated
    if (connection.get("pageInfo") or {}).get("hasNextPage") is not False:
        return False, None
    return True, None


def _read_dispositions(
    records: list[dict[str, Any]], *, owner: str, name: str, counters: Counters
) -> None:
    """Answer the sweep's disposition read for every pull request that needs one.

    A record is answered only when its pull request's comments were read far
    enough to decide; every other record keeps `dispositions_read` false, and
    the sweep makes the REST read for it, so a failure here costs REST calls,
    never a missed record.
    """
    waiting = [record for record in records if _comments_changed_after_verdict(record)]
    counters.dispositions_asked += len(waiting)
    for start in range(0, len(waiting), DISPOSITION_BATCH_SIZE):
        batch = waiting[start : start + DISPOSITION_BATCH_SIZE]
        variables: dict[str, str | int] = {"owner": owner, "name": name}
        for index, record in enumerate(batch):
            variables[f"n{index}"] = record["number"]
        document, reason = _graphql(
            dispositions_batch_query(len(batch)), variables, required=("repository",)
        )
        errors = None
        if document is not None:
            errors = _errors_by_alias(document.get("errors"), _DISPOSITIONS_ALIAS, len(batch))
            reason = reason or _error_summary(document.get("errors"))
        if document is None or errors is None:
            print(
                f"::warning::readiness sweep scan: the disposition records of {len(batch)} "
                f"pull requests could not be read ({reason}); the sweep reads their "
                "comments over REST.",
                file=sys.stderr,
            )
            continue
        counters.disposition_requests += 1
        repository = (document.get("data") or {}).get("repository") or {}
        for index, record in enumerate(batch):
            if index in errors:
                continue
            pull = repository.get(f"p{index}") or {}
            read, newest = _newest_disposition(
                pull.get("comments"), record["readiness"]["updated_at"]
            )
            if read:
                record["dispositions_read"] = True
                record["newest_disposition_at"] = newest
                counters.dispositions_read += 1


def _write(records: list[dict[str, Any]], *, owner: str, name: str, counters: Counters) -> None:
    """Answer the disposition reads `records` need, then write each as one line."""
    if not records:
        return
    _read_dispositions(records, owner=owner, name=name, counters=counters)
    for record in records:
        print(json.dumps(record), flush=True)


def _repo(value: str) -> tuple[str, str]:
    owner, _, name = value.partition("/")
    if not owner or not name or "/" in name:
        raise argparse.ArgumentTypeError(f"expected OWNER/NAME, got {value!r}")
    return owner, name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=_repo, metavar="OWNER/NAME")
    parser.add_argument(
        "--status-context",
        required=True,
        metavar="NAME",
        help='the commit status the sweep owns, e.g. "PR Readiness"',
    )
    args = parser.parse_args(argv)
    owner, name = args.repo

    counters = Counters()
    # Every record, in walk order, printed once the disposition reads after
    # the walk have answered what they can.
    waiting: list[dict[str, Any]] = []
    cursor: str | None = None
    page_size = PR_PAGE_SIZE
    query = PR_PAGE_QUERY
    # True for the first request after a shrink: the failed size already spent
    # its attempts ruling out a transient, so each smaller size is probed once.
    probe = False
    while True:
        variables: dict[str, str | int] = {"owner": owner, "name": name, "first": page_size}
        if cursor:
            variables["cursor"] = cursor
        document, reason = _graphql(
            query,
            variables,
            required=("repository", "pullRequests"),
            attempts=1 if probe else ATTEMPTS,
        )
        if document is None and query is not PR_PAGE_QUERY_PLAIN:
            # Ask the same page without the two optional fragments, once. An
            # answer means they are what failed, so the sweep goes on without
            # them and reads over REST what they would have told it.
            document, plain_reason = _graphql(
                PR_PAGE_QUERY_PLAIN,
                variables,
                required=("repository", "pullRequests"),
                attempts=1,
            )
            if document is not None:
                query = PR_PAGE_QUERY_PLAIN
                print(
                    f"::warning::readiness sweep scan: a page of {page_size} pull requests "
                    f"failed with the description and comment fields ({reason}) and "
                    "answered without them; the rest of this sweep scans without them "
                    "and the sweep reads descriptions and comments over REST.",
                    file=sys.stderr,
                )
        if document is None:
            if page_size > 1:
                smaller = max(1, page_size // 2)
                print(
                    f"::warning::readiness sweep scan: a page of {page_size} pull requests "
                    f"failed ({reason}); retrying the same cursor at {smaller}.",
                    file=sys.stderr,
                )
                page_size = smaller
                probe = True
                counters.shrinks += 1
                continue
            print(
                f"::warning::readiness sweep scan: a page of 1 pull request failed "
                f"({reason}) after {counters.pull_requests} pull requests were emitted. "
                "A cursor comes only from the page that failed, so the walk ends here: "
                "pull requests after this point are not scanned in this sweep and the "
                "next sweep retries them.",
                file=sys.stderr,
            )
            break
        probe = False
        counters.pr_pages += 1
        if query is PR_PAGE_QUERY_PLAIN:
            counters.plain_pages += 1
        connection = ((document.get("data") or {}).get("repository") or {}).get(
            "pullRequests"
        ) or {}
        nodes = connection.get("nodes") or []
        touched, page_wide = _errors_by_pr_node(document.get("errors"))
        left_out: list[Any] = []
        scanned: list[tuple[dict[str, Any], _Rollup]] = []
        for index, pr in enumerate(nodes):
            pr = pr or {}
            hit = {"status", "checks", "comments"} if page_wide else touched.get(index, set())
            if "status" in hit:
                # The readiness status could not be read. A record with a null
                # `readiness` would read as "no verdict published" and re-fire
                # this pull request on transient trouble, so it is left out
                # instead and the next sweep reads it again.
                left_out.append(pr.get("number"))
                continue
            opened = _scan_pr(
                pr,
                status_context=args.status_context,
                counters=counters,
                checks_complete="checks" not in hit,
                comments_usable="comments" not in hit,
            )
            if opened is not None:
                scanned.append(opened)
        _read_rollup_pages(
            [rollup for _record, rollup in scanned], owner=owner, name=name, counters=counters
        )
        for record, rollup in scanned:
            counters.pull_requests += 1
            row = _with_evidence(record, rollup)
            # Written as its page is read, so the sweep can re-fire it while the
            # walk goes on. A row whose comments changed after its verdict waits
            # for the batched disposition read, which keeps that read at
            # DISPOSITION_BATCH_SIZE pull requests a request.
            if _comments_changed_after_verdict(row):
                waiting.append(row)
                if len(waiting) >= DISPOSITION_BATCH_SIZE:
                    _write(waiting, owner=owner, name=name, counters=counters)
                    waiting = []
            else:
                _write([row], owner=owner, name=name, counters=counters)
        if document.get("errors"):
            counters.left_out += len(left_out)
            names = ", ".join(f"#{n}" for n in left_out)
            print(
                f"::warning::readiness sweep scan: a page of {page_size} pull requests "
                f"answered with field errors ({_error_summary(document['errors'])}). "
                f"Left out, readiness status unreadable: {names or 'none'}; a pull "
                "request whose rollup was nulled is emitted with checks_complete: false, "
                "and one whose comments were nulled with comments_read: false.",
                file=sys.stderr,
            )
        page_info = connection.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        next_cursor = page_info.get("endCursor")
        if not next_cursor:
            break
        cursor = str(next_cursor)

    _write(waiting, owner=owner, name=name, counters=counters)
    print(
        f"::notice::readiness sweep scan: {counters.pull_requests} pull requests, "
        f"{counters.pr_pages} GraphQL pages, {counters.context_pages} context pages "
        f"in {counters.context_requests} requests, "
        f"{counters.oversized} PRs with >{CONTEXTS_PAGE_SIZE} contexts, "
        f"{counters.shrinks} page-size reductions (ending at {page_size}), "
        f"{counters.left_out} PRs left out on field errors, "
        f"{counters.plain_pages} pages without the description and comment fields, "
        f"{counters.dispositions_read} of {counters.dispositions_asked} disposition reads "
        f"answered in {counters.disposition_requests} requests",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - module entry point
    sys.exit(main())
