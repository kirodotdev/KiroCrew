"""Typed public-GitHub pull-request observations for structured monitors."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse

from kiro_crew.github_runner import (
    GITHUB_OWNER_SEGMENT_RE,
    GITHUB_REPO_SEGMENT_RE,
    SetupError,
    run_gh,
)
from kiro_crew.monitoring.github_provider_errors import (
    REASON_SHARED_COOLDOWN,
    SharedCooldown,
    classify_cli_error,
    provider_exception_kind,
    shared_cooldown,
    shared_cooldown_summary,
)
from kiro_crew.monitoring.github_pull_request_people import (
    person_comment_digest,
    person_fingerprints,
)
from kiro_crew.monitoring.models import (
    MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET,
    MAX_MONITOR_CHECK_IDENTITY_CHARS,
    PULL_REQUEST_CHECK_FIELDS,
    PULL_REQUEST_SUPERSEDED_CHECK_FIELD,
    MonitorObservation,
    MonitorObservationStatus,
    ProviderErrorKind,
)
from kiro_crew.monitoring.provider_cli import audit_provider_cli_denied, resolve_monitor_gh
from kiro_crew.monitoring.pull_request import (
    PullRequestCheck,
    PullRequestFacts,
    PullRequestProbeResult,
    build_pull_request_probe_result,
    comment_body_digest,
    comment_body_fingerprint,
    opaque_provider_check_identity,
    provider_error_result,
)
from kiro_crew.security import redact

_GITHUB_HOST = "github.com"
_URL_IN_CHECK_IDENTITY_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_RAW_URL_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_HEAD_REVISION_RE = re.compile(r"^[0-9a-fA-F]{1,128}$")
_PROBE_TIMEOUT_SECS = 30.0
_REVIEW_THREAD_PAGE_SIZE = 100
_REVIEW_THREAD_MAX_PAGES = 10
# PR-level (issue) comments: the four bot verdicts read here (design-review,
# codex-ai-review, first-principles-review, claude-ai-review) post there, NOT as
# review threads. ``first:`` not ``last:``: a verdict comment is created at PR open
# and rewritten in place, so it is among the OLDEST and ``last:100`` misses it on a
# busy PR. A direct connection: 25 subjects x first:100 is 2,500 nodes at 1 point,
# far under the 500,000-node ceiling. Paged like the thread read.
_PR_COMMENT_PAGE_SIZE = 100
_PR_COMMENT_MAX_PAGES = 10
_MERGEABLE_SETTLED_STATES = frozenset({"CLEAN", "HAS_HOOKS", "UNSTABLE"})
_MAX_PULL_REQUEST_NUMBER = 2_147_483_647
# GitHub bounds one connection page at 100 nodes, so the row budget this adapter
# has always enforced is spent as pages rather than as one oversized request.
_ROLLUP_PAGE_SIZE = 100
_ROLLUP_MAX_PAGES = 4
_MAX_CHECK_ROWS = MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET * 4
# How one group's rows fold to a single state: the most blocking wins. The terminal
# non-blocking state ranks LAST, so a group holding one displaced row beside a live
# one reports the live row's state, and a group of only displaced rows reports that
# it was displaced.
_CHECK_STATE_PRECEDENCE = (
    "failed",
    "pending",
    "unknown",
    "passed",
    PULL_REQUEST_SUPERSEDED_CHECK_FIELD,
)
# One document holds many subjects, and a document that grows without a bound is
# a request that times out rather than a batch. A call with more subjects than
# this is spent as consecutive queries, the same way a paginated read is.
_MAX_SUBJECTS_PER_QUERY = 25
# Aliases and variable names are built from a subject's INDEX in the batch, never
# from any part of the subject, so no owner, repository, number or cursor is ever
# interpolated into a query document. Every one of those travels as a typed
# GraphQL variable instead.
_ALIAS_RE = re.compile(r"^s(\d+)$")
# The last opinion reviews, oldest first, read so a Request changes review from a reviewer
# who cannot push is seen: GitHub leaves it out of ``reviewDecision`` (and
# ``latestOpinionatedReviews`` has no row for it), and ``latestReviews`` shows a
# later comment review in its place. See ``_review_decision``.
_LAST_REVIEWS_PAGE_SIZE = 100
_PR_CORE_SELECTION = (
    "number state isDraft headRefOid mergeable mergeStateStatus reviewDecision "
    f"reviews(last:{_LAST_REVIEWS_PAGE_SIZE},states:[APPROVED,CHANGES_REQUESTED,DISMISSED])"
    "{nodes{state author{login}}}"
)
_ROLLUP_SELECTION = """
headRefOid
commits(last:1){nodes{commit{oid statusCheckRollup{contexts(first:PAGE_SIZE,after:$CURSOR){
  totalCount pageInfo{hasNextPage endCursor}
  nodes{
    __typename
    ... on CheckRun{name status conclusion checkSuite{conclusion workflowRun{databaseId event workflow{databaseId name}}}}
    ... on StatusContext{context state}
  }
}}}}}
""".replace("PAGE_SIZE", str(_ROLLUP_PAGE_SIZE)).strip()
_REVIEW_THREADS_SELECTION = """
reviewThreads(first:PAGE_SIZE,after:$CURSOR){
  pageInfo{hasNextPage endCursor}
  nodes{isResolved isOutdated}
}
""".replace("PAGE_SIZE", str(_REVIEW_THREAD_PAGE_SIZE)).strip()
_PR_COMMENTS_SELECTION = """
author{login}
comments(first:PAGE_SIZE,after:$CURSOR){
  pageInfo{hasNextPage endCursor}
  nodes{body author{login __typename}}
}
""".replace("PAGE_SIZE", str(_PR_COMMENT_PAGE_SIZE)).strip()
# Read on the first comment page only, and not paged: it feeds the person digest
# alone, and a pull request with more reviews than one page yields no digest.
_PR_REVIEWS_SELECTION = """
reviews(first:PAGE_SIZE){
  pageInfo{hasNextPage}
  nodes{body author{login __typename}}
}
""".replace("PAGE_SIZE", str(_PR_COMMENT_PAGE_SIZE)).strip()
# GitHub meters GraphQL in points and REST in requests, and the two budgets are
# SEPARATE. An exhausted point budget therefore refuses every read above while
# these two paths keep answering, which is the whole reason the fallback exists.
#
# Both are built only from a validated target: `GitHubPullRequestTarget` admits
# an owner matching `GITHUB_OWNER_SEGMENT_RE`, a repository matching
# `GITHUB_REPO_SEGMENT_RE` -- each a bounded charset AND a bounded width -- and a
# positive integer number, and a revision reaching the second path has already
# passed `_HEAD_REVISION_RE`. So no provider-controlled text is interpolated into
# a request path.
_REST_PULL_REQUEST_PATH = "repos/{owner}/{repo}/pulls/{number}"
_REST_COMMIT_STATUS_PATH = "repos/{owner}/{repo}/commits/{revision}/status?per_page={page_size}"
_REST_STATUS_PAGE_SIZE = 100
#: GraphQL's ``mergeable`` enum, keyed by the REST boolean carrying the same fact.
_REST_MERGEABLE = {True: "MERGEABLE", False: "CONFLICTING"}
#: Reported for the one primary fact REST does not carry at all.
#: ``_normalize_review_decision`` maps it to ``"unknown"``, which
#: ``classify_pull_request_facts`` answers with PENDING -- so a REST-sourced
#: observation can report a FAILING board but never a ready one. This is the
#: fail-closed half of the fallback, and the test suite asserts it directly
#: rather than leaving it to follow from the mapping.
_REST_ABSENT_REVIEW_DECISION = "UNKNOWN"
# GraphQL error types that name a cause this adapter's taxonomy already has. An
# unlisted or absent type is not guessed at: it falls through to the message
# classifier and then to TRANSIENT, so an unclassified failure still leaves this
# layer classified.
_GRAPHQL_ERROR_KINDS = {
    "NOT_FOUND": ProviderErrorKind.NOT_FOUND,
    "FORBIDDEN": ProviderErrorKind.AUTHORIZATION,
    "INSUFFICIENT_SCOPES": ProviderErrorKind.AUTHORIZATION,
    "UNAUTHORIZED": ProviderErrorKind.AUTHENTICATION,
    "RATE_LIMITED": ProviderErrorKind.RATE_LIMITED,
    "SERVICE_UNAVAILABLE": ProviderErrorKind.TRANSIENT,
    "INTERNAL": ProviderErrorKind.TRANSIENT,
}
_PROVIDER_ERROR_REASONS = {
    ProviderErrorKind.RATE_LIMITED: "provider_rate_limited",
    ProviderErrorKind.AUTHENTICATION: "provider_authentication",
    ProviderErrorKind.AUTHORIZATION: "provider_authorization",
    ProviderErrorKind.NOT_FOUND: "provider_not_found",
    ProviderErrorKind.TRANSIENT: "provider_transient",
    ProviderErrorKind.SETUP: "provider_setup",
}
# How specific each failure is, lowest first. One subject can be named by several
# reported errors and two supplemental reads can fail differently, so both
# reductions rank them here rather than each keeping its own table.
_PROVIDER_ERROR_PRIORITY = {
    ProviderErrorKind.AUTHENTICATION: 0,
    ProviderErrorKind.AUTHORIZATION: 1,
    ProviderErrorKind.NOT_FOUND: 2,
    ProviderErrorKind.RATE_LIMITED: 3,
    ProviderErrorKind.TRANSIENT: 4,
    ProviderErrorKind.SETUP: 5,
}

GitHubResolver = Callable[[], str]
GitHubRunner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class GitHubPullRequestTarget:
    """Validated identity of one public GitHub pull request."""

    host: str
    owner: str
    repo: str
    number: int

    def __post_init__(self) -> None:
        if self.host != _GITHUB_HOST:
            raise ValueError("target must be a public GitHub pull request")
        if (
            self.owner in {".", ".."}
            or self.repo in {".", ".."}
            or GITHUB_OWNER_SEGMENT_RE.fullmatch(self.owner) is None
            or GITHUB_REPO_SEGMENT_RE.fullmatch(self.repo) is None
        ):
            raise ValueError("target must be a public GitHub pull request")
        if isinstance(self.number, bool) or not isinstance(self.number, int) or self.number <= 0:
            raise ValueError("target must be a public GitHub pull request")

    @property
    def identity(self) -> str:
        return f"{self.host}/{self.owner}/{self.repo}#{self.number}"

    @property
    def url(self) -> str:
        return f"https://{self.host}/{self.owner}/{self.repo}/pull/{self.number}"


GitHubCheck = PullRequestCheck


@dataclass(frozen=True)
class GitHubPullRequestResponse:
    """Allowlisted provider facts with no raw response attached."""

    target: GitHubPullRequestTarget
    state: str
    draft: bool
    head_revision: str
    mergeability: str
    review_decision: str
    checks: tuple[GitHubCheck, ...]
    checks_complete: bool
    unresolved_review_threads: int
    review_threads_complete: bool
    #: Digest over the PR-level (issue) comment bodies, or "" when there are none
    #: or the comment read was incomplete. Set after the supplemental comment
    #: read via ``replace``; the primary-only and REST paths leave it empty.
    pr_comment_body_digest: str = ""
    #: ``PullRequestFacts.person_comment_digest``, set from the same read.
    person_comment_digest: str = ""


GitHubPullRequestProbeResult = PullRequestProbeResult

# A classified failure and the reason code it is reported under. The pair travels
# together because two failures of the same kind can still name different reasons
# -- a malformed response and a transport fault are both retryable -- and a caller
# reading only the kind would report them identically.
_Failure = tuple[ProviderErrorKind, str]


@dataclass(frozen=True)
class _BatchSubject:
    """One subject as the caller spelled it, beside its validated identity."""

    raw: str
    target: GitHubPullRequestTarget


def _chunked(
    members: Sequence[_BatchSubject],
    size: int,
) -> list[Sequence[_BatchSubject]]:
    """Split the subjects into documents small enough to answer inside the timeout."""
    return [members[start : start + size] for start in range(0, len(members), size)]


def _shared_host(members: Sequence[_BatchSubject]) -> str | None:
    """The one host this chunk may be pinned to, or ``None`` if it names two.

    One query carries one credential, so a query spanning two hosts would read the
    second host's subjects with the first host's token. That is what may not
    happen, and this is the check that makes it true rather than assumed: the
    caller refuses the whole query when it does not hold, because the query is the
    unit that carries the identity.

    Nothing can reach the ``None`` branch today -- ``parse_github_pull_request_target``
    accepts only ``github.com`` -- which is why the check exists instead of a
    grouping pass keyed on the host. A pass that sorts subjects into per-host
    queries would be machinery for a case no test can construct; a check is
    exercised by construction and fails closed the day the target gate admits a
    second host.
    """
    hosts = {member.target.host for member in members}
    if len(hosts) != 1:
        return None
    return hosts.pop()


class GitHubPullRequestProvider:
    """Read public pull-request state through the authenticated hardened gh runner."""

    def __init__(
        self,
        *,
        resolver: GitHubResolver = resolve_monitor_gh,
        runner: GitHubRunner = run_gh,
    ) -> None:
        self._resolver = resolver
        self._runner = runner

    def probe(
        self,
        subjects: Sequence[str],
        *,
        previous_observations: Mapping[str, Mapping[str, object]] | None = None,
        use_owner_credentials: bool = True,
    ) -> Mapping[str, GitHubPullRequestProbeResult]:
        """Return one canonical review-ready observation per subject.

        GitHub's GraphQL API answers for many pull requests in one document, so
        this BATCHES rather than looping: the subjects of one call share each
        read, and each read costs one request per chunk of at most
        ``_MAX_SUBJECTS_PER_QUERY`` subjects instead of one per subject. A tick of
        any size up to that bound is three requests, and each further chunk adds
        three. Fifty subjects were roughly one hundred and fifty ``gh``
        invocations and are now six, plus one document for each further page a
        subject's rollup or thread list advertises.

        One query carries one identity, and that is checked rather than assumed.
        The credential is this call's argument, so it cannot differ between two of
        its subjects; the host is per subject, so every chunk is checked to name
        one host and the query is refused if it names two, which is what keeps a
        document from reading one host's subjects with another host's token.

        The three reads stay separate because their failures are separate. The
        load-bearing primary read selects no check rollup, so a missing Checks
        permission cannot erase authorized lifecycle facts; each supplemental
        read carries the head revision, so a push mid-tick becomes typed
        incomplete evidence rather than another commit's checks; and a merged or
        closed primary state issues neither supplemental request.

        A subject that cannot be read degrades ALONE. GitHub answers a partial
        failure with the readable subjects populated under ``data`` and the rest
        named in ``errors[].path``, and ``gh`` exits non-zero while still writing
        that ``data`` -- so the exit code is not what decides, and one unreadable
        subject costs the other subjects nothing.

        Keyed by the subject string as passed, so a caller can always look up
        what it asked for.
        """
        previous = previous_observations or {}
        results: dict[str, GitHubPullRequestProbeResult] = {}
        members: list[_BatchSubject] = []
        seen: set[str] = set()
        for raw_target in subjects:
            if raw_target in seen:
                continue
            seen.add(raw_target)
            try:
                target = parse_github_pull_request_target(raw_target)
            except (TypeError, ValueError):
                results[raw_target] = _provider_error(
                    ProviderErrorKind.TRANSIENT,
                    "provider_malformed_response",
                )
                continue
            members.append(_BatchSubject(raw_target, target))
        if not members:
            return results
        if not use_owner_credentials:
            # One refusal per call, not per subject: the queries that were not
            # allowed to run are what the audit records, and this call is those
            # queries. The credential arrives here, so it cannot differ between
            # two subjects of one call the way a host could.
            audit_provider_cli_denied("gh")
            results.update(
                _group_error(members, _classified_failure(ProviderErrorKind.AUTHORIZATION)),
            )
            return results
        cooldown = _shared_cooldown(time.time())
        if cooldown is not None:
            # One cooldown per CALL, charged to every subject: a shared GitHub
            # scope is a property of the host's rate limit, not of a subject, and
            # none of these queries ran.
            results.update({member.raw: _shared_cooldown_result(cooldown) for member in members})
            return results
        try:
            gh = self._resolver()
        except (SetupError, FileNotFoundError, OSError) as exc:
            # The resolver is the same trust decision the glab and az paths
            # audit as `denied`, so its refusal leaves the same evidence.
            audit_provider_cli_denied("gh", reason=_resolver_refusal_reason(exc))
            results.update(_group_error(members, _exception_failure(exc)))
            return results
        for chunk in _chunked(members, _MAX_SUBJECTS_PER_QUERY):
            host = _shared_host(chunk)
            if host is None:
                # Refuse the query rather than pin it to one of two hosts, which
                # would read the other host's subjects with this host's token.
                results.update(_group_error(chunk, _classified_failure(ProviderErrorKind.SETUP)))
                continue
            results.update(self._probe_batch(gh, host, chunk, previous))
        return results

    def _probe_batch(
        self,
        gh: str,
        host: str,
        members: Sequence[_BatchSubject],
        previous: Mapping[str, Mapping[str, object]],
    ) -> dict[str, GitHubPullRequestProbeResult]:
        """Read one chunk of subjects with one request per evidence kind."""
        results: dict[str, GitHubPullRequestProbeResult] = {}
        facts, primary_errors = self._primary(gh, host, members)
        degraded = self._degrade_primary_to_rest(gh, host, members, facts, primary_errors)
        for raw_target, (kind, reason) in primary_errors.items():
            results[raw_target] = _provider_error(kind, reason)
        live: list[_BatchSubject] = []
        for member in members:
            response = facts.get(member.raw)
            if response is None:
                continue
            if response.state in {"merged", "closed"}:
                results[member.raw] = _build_result(response, previous.get(member.raw), None)
                continue
            live.append(member)
        heads = {member.raw: facts[member.raw].head_revision for member in live}
        # A subject whose primary facts came from REST is one the GraphQL bucket
        # has already refused, so its supplemental documents are not spent: the
        # same budget would refuse them in the same tick.
        graphql_live = [member for member in live if member.raw not in degraded]
        checks = self._checks(gh, host, graphql_live, heads)
        threads = self._review_threads(gh, host, graphql_live)
        comments = self._pr_comments(gh, host, graphql_live)
        rest_checks = self._checks_rest(
            gh,
            host,
            [
                member
                for member in live
                if member.raw in degraded or checks[member.raw][2] is ProviderErrorKind.RATE_LIMITED
            ],
            heads,
        )
        for member in live:
            if member.raw in rest_checks:
                check_rows, checks_complete, checks_error = rest_checks[member.raw]
            else:
                check_rows, checks_complete, checks_error = checks[member.raw]
            unresolved, threads_complete, threads_error = (
                (0, False, None) if member.raw in degraded else threads[member.raw]
            )
            comment_digest, person_digest = (
                ("", "") if member.raw in degraded else comments[member.raw]
            )
            known_person_digest = (previous.get(member.raw) or {}).get("person_comment_digest")
            if not person_digest and isinstance(known_person_digest, str):
                # A failed read keeps the last digest it knew, so a comment posted
                # during the failure still differs from it once the read recovers.
                person_digest = known_person_digest
            if threads_error is ProviderErrorKind.RATE_LIMITED:
                # Thread resolution is the ONE signal REST cannot express, so a
                # refused thread read is reported as an incomplete COUNT rather
                # than as a provider error. Incompleteness already holds the
                # subject at PENDING, and it does not spend the retirement budget
                # that an exhausted point bucket would otherwise drain to zero.
                threads_error = None
            response = replace(
                facts[member.raw],
                checks=check_rows,
                checks_complete=checks_complete,
                unresolved_review_threads=unresolved,
                review_threads_complete=threads_complete,
                pr_comment_body_digest=comment_digest,
                person_comment_digest=person_digest,
            )
            results[member.raw] = _build_result(
                response,
                previous.get(member.raw),
                _combine_provider_errors(checks_error, threads_error),
            )
        return results

    def _degrade_primary_to_rest(
        self,
        gh: str,
        host: str,
        members: Sequence[_BatchSubject],
        facts: dict[str, GitHubPullRequestResponse],
        primary_errors: dict[str, _Failure],
    ) -> set[str]:
        """Re-read the rate-limited subjects on REST and name the ones that recovered.

        A watch reading only GraphQL retires on ``max_provider_errors`` whenever
        the account's point budget is spent, with the REST bucket untouched and
        answering. This is the one place that asymmetry is spent.

        ONLY a rate limit is retried. Authentication, authorization, not-found and
        transient failures each say something about the credential or the subject
        that a second transport would answer identically, so they are charged
        exactly as before.

        A subject the fallback cannot read either KEEPS the rate limit it was
        already charged. The REST failure is a second diagnosis of a subject
        already known to be refused, and letting it replace the first could
        substitute a terminal kind for a retryable one -- a REST ``404`` would
        retire a watch that the GraphQL-only code would have retried. Bounding it
        this way is what makes the fallback never worse than no fallback.

        ``facts`` and ``primary_errors`` are corrected in place, because this is
        the same answer they already hold rather than a third one beside it.
        """
        retry = [
            member
            for member in members
            if primary_errors.get(member.raw, (None, ""))[0] is ProviderErrorKind.RATE_LIMITED
        ]
        if not retry:
            return set()
        recovered = self._primary_rest(gh, host, retry)
        for raw_target, response in recovered.items():
            facts[raw_target] = response
            primary_errors.pop(raw_target, None)
        return set(recovered)

    def _primary_rest(
        self,
        gh: str,
        host: str,
        members: Sequence[_BatchSubject],
    ) -> dict[str, GitHubPullRequestResponse]:
        """Re-read the load-bearing facts on the REST bucket, one request per subject.

        REST has no batching, so a chunk costs one request per subject instead of
        one per chunk. The chunk is already bounded by ``_MAX_SUBJECTS_PER_QUERY``
        and this runs only while the cheaper transport is refusing, so the bound is
        the one the batched path already carries.
        """
        facts: dict[str, GitHubPullRequestResponse] = {}
        for member in members:
            target = member.target
            payload, _ = self._rest(
                gh,
                host,
                _REST_PULL_REQUEST_PATH.format(
                    owner=target.owner,
                    repo=target.repo,
                    number=target.number,
                ),
            )
            if payload is None:
                continue
            try:
                facts[member.raw] = _normalize_response(
                    target,
                    _rest_primary_node(payload),
                    checks=(),
                    checks_complete=False,
                    unresolved_review_threads=0,
                    review_threads_complete=False,
                )
            except (KeyError, TypeError, ValueError):
                continue
        return facts

    def _checks_rest(
        self,
        gh: str,
        host: str,
        members: Sequence[_BatchSubject],
        expected_heads: Mapping[str, str],
    ) -> dict[str, tuple[tuple[GitHubCheck, ...], bool, ProviderErrorKind | None]]:
        """Read the REST-expressible half of each subject's board, one request each.

        Commit statuses ONLY, and that is a measured bound rather than a choice.
        REST names no workflow for a check run -- neither the run's own payload nor
        its check suite carries one -- while the GraphQL rollup builds a check
        run's identity as ``"<workflow> / <name>"``. A check run read here would
        therefore carry a DIFFERENT identity for the same check, and the watch
        would report one failure twice, once per transport. A commit status
        carries ``context``, which IS its GraphQL identity, so the status half is
        exactly the half that can be read without that drift.

        The missing half is why every result here is incomplete. Incomplete
        already means PENDING unless a check failed, so the degraded board still
        wakes the session on a red status and still cannot call the subject
        review-ready.

        The read is PINNED to the revision the primary read reported, so the
        mid-tick push that the GraphQL path detects by comparing heads cannot
        arise: a status page for another commit is not reachable from here.
        """
        resolved: dict[str, tuple[tuple[GitHubCheck, ...], bool, ProviderErrorKind | None]] = {}
        for member in members:
            revision = expected_heads.get(member.raw, "")
            if not revision:
                # No revision to pin the read to. The primary facts stand and the
                # board is reported unread, which classifies as PENDING.
                resolved[member.raw] = ((), False, None)
                continue
            target = member.target
            payload, _ = self._rest(
                gh,
                host,
                _REST_COMMIT_STATUS_PATH.format(
                    owner=target.owner,
                    repo=target.repo,
                    revision=revision,
                    page_size=_REST_STATUS_PAGE_SIZE,
                ),
            )
            if payload is None:
                # Both buckets refused this subject, so there is no third transport
                # to degrade to. Every member here was first refused by GraphQL for
                # a rate limit, and this is a SECOND diagnosis: it must not swap that
                # retryable charge for a terminal one (a REST 404 or 403 would retire
                # the watch on its first tick), the same rule
                # ``_degrade_primary_to_rest`` keeps for the primary read.
                resolved[member.raw] = ((), False, ProviderErrorKind.RATE_LIMITED)
                continue
            try:
                normalized = _normalize_checks(_rest_status_rows(payload))
            except (KeyError, TypeError, ValueError):
                resolved[member.raw] = ((), False, ProviderErrorKind.TRANSIENT)
                continue
            bounded, _ = _bounded_checks(normalized)
            resolved[member.raw] = (bounded, False, None)
        return resolved

    def _rest(
        self,
        gh: str,
        host: str,
        path: str,
    ) -> tuple[Mapping[str, Any] | None, _Failure | None]:
        """Run one REST read on the bucket the GraphQL point budget does not share.

        One request answers for one subject, so unlike :meth:`_graphql` there is no
        partially-readable answer to preserve: a non-zero exit is about this
        request and nothing else. The exit code is therefore read FIRST -- the
        error body GitHub writes to stdout is itself a valid JSON object, so a
        parse-led order would read a refusal as a response.
        """
        try:
            proc = self._runner(
                [gh, "api", path],
                timeout=_PROBE_TIMEOUT_SECS,
                audit_caller="core:monitor",
                pin_host=host,
            )
        except (SetupError, FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
            return None, _exception_failure(exc)
        if proc.returncode != 0:
            stderr = proc.stderr if isinstance(proc.stderr, str) else ""
            return None, _classified_failure(_classify_cli_error(stderr))
        try:
            return _json_object(proc.stdout), None
        except ValueError:
            return None, (ProviderErrorKind.TRANSIENT, "provider_malformed_response")

    def _primary(
        self,
        gh: str,
        host: str,
        members: Sequence[_BatchSubject],
    ) -> tuple[dict[str, GitHubPullRequestResponse], dict[str, _Failure]]:
        """Read every subject's load-bearing facts in one document."""
        if not members:
            return {}, {}
        document, argv_tail = _batch_document(members, _PR_CORE_SELECTION)
        payload, group_failure = self._graphql(gh, host, document, argv_tail)
        if payload is None:
            failure = group_failure or _classified_failure(ProviderErrorKind.TRANSIENT)
            return {}, dict.fromkeys((member.raw for member in members), failure)
        facts: dict[str, GitHubPullRequestResponse] = {}
        # An error under one subject's ``reviews`` costs only that evidence: the node's
        # other facts (a merge, a closure, the checks' inputs) still stand. An error on
        # one review's author drops that row; any other makes ``reviews`` read as null,
        # which ``_review_decision`` answers as unknown.
        payload, unreadable_reviews = _without_review_errors(payload)
        reported = _subject_errors(payload, members)
        failures: dict[str, _Failure] = {
            raw: _classified_failure(kind) for raw, kind in reported.items()
        }
        for index, member in enumerate(members):
            if member.raw in failures:
                continue
            node = _alias_pull_request(payload, index)
            if node is not None and index in unreadable_reviews:
                node = {**node, "reviews": _drop_review_rows(node, unreadable_reviews[index])}
            if node is None:
                # A null pull request with no error naming it is GitHub saying the
                # subject is not there, which is the same answer as NOT_FOUND.
                failures[member.raw] = _classified_failure(ProviderErrorKind.NOT_FOUND)
                continue
            try:
                facts[member.raw] = _normalize_response(
                    member.target,
                    node,
                    checks=(),
                    checks_complete=True,
                    unresolved_review_threads=0,
                    review_threads_complete=True,
                )
            except (KeyError, TypeError, ValueError):
                failures[member.raw] = (
                    ProviderErrorKind.TRANSIENT,
                    "provider_malformed_response",
                )
        return facts, failures

    def _checks(
        self,
        gh: str,
        host: str,
        members: Sequence[_BatchSubject],
        expected_heads: Mapping[str, str],
    ) -> dict[str, tuple[tuple[GitHubCheck, ...], bool, ProviderErrorKind | None]]:
        """Read every subject's check rollup, bounded in pages rather than rows."""
        rows: dict[str, list[Mapping[str, Any]]] = {member.raw: [] for member in members}
        complete: dict[str, bool] = dict.fromkeys((m.raw for m in members), True)
        errors: dict[str, ProviderErrorKind | None] = dict.fromkeys((m.raw for m in members), None)
        pending = list(members)
        cursors: dict[str, str] = {}
        seen_cursors: dict[str, set[str]] = {member.raw: set() for member in members}
        for _ in range(_ROLLUP_MAX_PAGES):
            if not pending:
                break
            document, argv_tail = _batch_document(pending, _ROLLUP_SELECTION, cursors=cursors)
            payload, group_failure = self._graphql(gh, host, document, argv_tail)
            if payload is None:
                for member in pending:
                    errors[member.raw] = (
                        group_failure[0] if group_failure else ProviderErrorKind.TRANSIENT
                    )
                    complete[member.raw] = False
                break
            round_errors = _subject_errors(payload, pending)
            advancing: list[_BatchSubject] = []
            for index, member in enumerate(pending):
                if member.raw in round_errors:
                    errors[member.raw] = round_errors[member.raw]
                    complete[member.raw] = False
                    continue
                node = _alias_pull_request(payload, index)
                if node is None:
                    errors[member.raw] = ProviderErrorKind.NOT_FOUND
                    complete[member.raw] = False
                    continue
                try:
                    page, commit_revision, total, has_next, cursor = _rollup_page(node)
                except (KeyError, TypeError, ValueError):
                    errors[member.raw] = ProviderErrorKind.TRANSIENT
                    complete[member.raw] = False
                    continue
                # The head is re-read beside the rollup, and the rollup's own
                # commit is read too, so a push that lands mid-tick is typed
                # incomplete evidence instead of another commit's checks. Both
                # comparisons are the same guard: this page does not describe the
                # revision the primary read reported. The commit comparison needs
                # both values to say anything, so a subject whose head GitHub did
                # not report is judged on the head field alone.
                head = node.get("headRefOid")
                expected = expected_heads.get(member.raw, "")
                mismatched_commit = bool(
                    commit_revision and expected and commit_revision != expected
                )
                if not isinstance(head, str) or head != expected or mismatched_commit:
                    rows[member.raw] = []
                    errors[member.raw] = ProviderErrorKind.TRANSIENT
                    complete[member.raw] = False
                    continue
                rows[member.raw].extend(page)
                if total > _MAX_CHECK_ROWS:
                    complete[member.raw] = False
                if not has_next or cursor is None:
                    continue
                if cursor in seen_cursors[member.raw]:
                    errors[member.raw] = ProviderErrorKind.TRANSIENT
                    complete[member.raw] = False
                    continue
                seen_cursors[member.raw].add(cursor)
                cursors[member.raw] = cursor
                advancing.append(member)
            pending = advancing
        for member in pending:
            # The page cap was reached with more pages still advertised: the rows
            # so far are real but incomplete, and that is not a provider failure.
            complete[member.raw] = False
        resolved: dict[str, tuple[tuple[GitHubCheck, ...], bool, ProviderErrorKind | None]] = {}
        for member in members:
            error = errors[member.raw]
            if error is not None:
                resolved[member.raw] = ((), False, error)
                continue
            try:
                normalized = _normalize_checks(rows[member.raw])
            except (KeyError, TypeError, ValueError):
                resolved[member.raw] = ((), False, ProviderErrorKind.TRANSIENT)
                continue
            bounded, buckets_complete = _bounded_checks(normalized)
            resolved[member.raw] = (bounded, complete[member.raw] and buckets_complete, None)
        return resolved

    def _review_threads(
        self,
        gh: str,
        host: str,
        members: Sequence[_BatchSubject],
    ) -> dict[str, tuple[int, bool, ProviderErrorKind | None]]:
        """Count each subject's unresolved, non-outdated review threads.

        Returns ``(unresolved_count, complete, error)`` per subject.
        """
        unresolved: dict[str, int] = dict.fromkeys((m.raw for m in members), 0)
        complete: dict[str, bool] = dict.fromkeys((m.raw for m in members), True)
        errors: dict[str, ProviderErrorKind | None] = dict.fromkeys((m.raw for m in members), None)
        pending = list(members)
        cursors: dict[str, str] = {}
        seen_cursors: dict[str, set[str]] = {member.raw: set() for member in members}
        for _ in range(_REVIEW_THREAD_MAX_PAGES):
            if not pending:
                break
            document, argv_tail = _batch_document(
                pending,
                _REVIEW_THREADS_SELECTION,
                cursors=cursors,
            )
            payload, group_failure = self._graphql(gh, host, document, argv_tail)
            if payload is None:
                for member in pending:
                    errors[member.raw] = (
                        group_failure[0] if group_failure else ProviderErrorKind.TRANSIENT
                    )
                    complete[member.raw] = False
                break
            round_errors = _subject_errors(payload, pending)
            advancing: list[_BatchSubject] = []
            for index, member in enumerate(pending):
                node = _alias_pull_request(payload, index)
                if node is None:
                    errors[member.raw] = round_errors.get(member.raw, ProviderErrorKind.NOT_FOUND)
                    complete[member.raw] = False
                    continue
                try:
                    counted, nodes_complete, has_next, cursor = _review_thread_page(node)
                except (KeyError, TypeError, ValueError):
                    errors[member.raw] = round_errors.get(member.raw, ProviderErrorKind.TRANSIENT)
                    complete[member.raw] = False
                    continue
                # A usable node still counts, whether its page also reported an
                # error or a malformed sibling. An unresolved thread GitHub did
                # return is a real blocker, and dropping the count because the page
                # was partial would report the subject as having none; only the
                # count's completeness is lost.
                unresolved[member.raw] += counted
                if member.raw in round_errors:
                    errors[member.raw] = round_errors[member.raw]
                    complete[member.raw] = False
                    continue
                if not nodes_complete:
                    errors[member.raw] = ProviderErrorKind.TRANSIENT
                    complete[member.raw] = False
                    continue
                if not has_next or cursor is None:
                    continue
                if cursor in seen_cursors[member.raw]:
                    errors[member.raw] = ProviderErrorKind.TRANSIENT
                    complete[member.raw] = False
                    continue
                seen_cursors[member.raw].add(cursor)
                cursors[member.raw] = cursor
                advancing.append(member)
            pending = advancing
        for member in pending:
            # The page cap was reached with more pages still advertised: the count
            # so far is real but incomplete, and that is not a provider failure.
            complete[member.raw] = False
        return {
            member.raw: (
                unresolved[member.raw],
                complete[member.raw],
                errors[member.raw],
            )
            for member in members
        }

    def _pr_comments(
        self,
        gh: str,
        host: str,
        members: Sequence[_BatchSubject],
    ) -> dict[str, tuple[str, str]]:
        """Digest each subject's PR-level (issue) comment bodies in shared pages.

        Mirrors :meth:`_review_threads` in paging shape -- page size 100, the same
        page cap, cursor de-duplication and fail-closed handling -- but reports
        ONLY digests. PR-level comment completeness has no bearing on
        review-readiness classification, so a refused, malformed or capped read is
        never a provider error and never forces a retry: it simply yields "" and
        emits no condition (fail-closed). The first digest is over ALL comment
        bodies, human and bot alike, because a human editing a comment in place is
        exactly as invisible to a count and as load-bearing as a bot rewriting a
        verdict; filtering by author would encode "only bots matter", which is
        false. Known bounded cost: the tick after the owning session posts its own
        comment, the digest moves once and wakes once, then dedupes.

        The second is the person digest (``github_pull_request_people``): what a
        person other than the author wrote, in a comment or a review. It is what a
        pull request that waits on people wakes on, so a bot rewriting its verdict
        does not move it.
        """
        bodies: dict[str, list[str]] = {member.raw: [] for member in members}
        persons: dict[str, list[str]] = {member.raw: [] for member in members}
        complete: dict[str, bool] = dict.fromkeys((m.raw for m in members), True)
        persons_complete: dict[str, bool] = dict.fromkeys((m.raw for m in members), True)
        pending = list(members)
        cursors: dict[str, str] = {}
        seen_cursors: dict[str, set[str]] = {member.raw: set() for member in members}
        for page_index in range(_PR_COMMENT_MAX_PAGES):
            if not pending:
                break
            document, argv_tail = _batch_document(
                pending,
                _PR_COMMENTS_SELECTION + ("\n" + _PR_REVIEWS_SELECTION if page_index == 0 else ""),
                cursors=cursors,
            )
            payload, _group_failure = self._graphql(gh, host, document, argv_tail)
            if payload is None:
                for member in pending:
                    complete[member.raw] = False
                break
            round_errors = _subject_errors(payload, pending)
            advancing: list[_BatchSubject] = []
            for index, member in enumerate(pending):
                node = _alias_pull_request(payload, index)
                if node is None:
                    complete[member.raw] = False
                    continue
                try:
                    page_bodies, nodes_complete, has_next, cursor = _pr_comment_page(node)
                except (KeyError, TypeError, ValueError):
                    complete[member.raw] = False
                    continue
                bodies[member.raw].extend(page_bodies)
                page_persons, persons_read = person_fingerprints(node, with_reviews=page_index == 0)
                persons[member.raw].extend(page_persons)
                persons_complete[member.raw] = persons_complete[member.raw] and persons_read
                if member.raw in round_errors or not nodes_complete:
                    complete[member.raw] = False
                    continue
                if not has_next or cursor is None:
                    continue
                if cursor in seen_cursors[member.raw]:
                    complete[member.raw] = False
                    continue
                seen_cursors[member.raw].add(cursor)
                cursors[member.raw] = cursor
                advancing.append(member)
            pending = advancing
        for member in pending:
            # The page cap was reached with more pages still advertised: an
            # incomplete read, so no digest.
            complete[member.raw] = False
        return {
            member.raw: (
                (
                    _pr_comment_body_digest(bodies[member.raw]),
                    (
                        person_comment_digest(persons[member.raw])
                        if persons_complete[member.raw]
                        else ""
                    ),
                )
                if complete[member.raw]
                else ("", "")
            )
            for member in members
        }

    def _graphql(
        self,
        gh: str,
        host: str,
        document: str,
        argv_tail: Sequence[str],
    ) -> tuple[Mapping[str, Any] | None, _Failure | None]:
        """Run one document, keeping a partially-readable answer usable.

        ``gh`` exits non-zero whenever the response carries ANY error, including
        one scoped to a single alias, so the exit code is read as evidence about
        that alias rather than about the request. It decides the outcome only when
        there is no payload to read instead -- which is what lets one unreadable
        subject leave its siblings' verdicts intact.
        """
        try:
            proc = self._runner(
                [gh, "api", "graphql", "-f", f"query={document}", *argv_tail],
                timeout=_PROBE_TIMEOUT_SECS,
                audit_caller="core:monitor",
                pin_host=host,
            )
        except (SetupError, FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
            return None, _exception_failure(exc)
        stderr = proc.stderr if isinstance(proc.stderr, str) else ""
        try:
            payload = _json_object(proc.stdout)
        except ValueError:
            if proc.returncode != 0:
                return None, _classified_failure(_classify_cli_error(stderr))
            return None, (ProviderErrorKind.TRANSIENT, "provider_malformed_response")
        if not isinstance(payload.get("data"), Mapping):
            reported = _reported_error_kinds(payload.get("errors"))
            if reported:
                return None, _classified_failure(_reduce_provider_errors(reported))
            if proc.returncode != 0:
                return None, _classified_failure(_classify_cli_error(stderr))
            # Parseable JSON carrying no ``data`` and reporting no error is a
            # response this adapter cannot read, which is malformed rather than a
            # transport failure.
            return None, (ProviderErrorKind.TRANSIENT, "provider_malformed_response")
        return payload, None


def parse_github_pull_request_target(raw: str) -> GitHubPullRequestTarget:
    """Parse one exact public GitHub pull-request URL into a typed identity."""
    if not isinstance(raw, str) or not raw or _RAW_URL_CONTROL_RE.search(raw):
        raise ValueError("target must be a GitHub pull request URL")
    parsed = urlparse(raw)
    try:
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as exc:
        raise ValueError("target must be a public GitHub pull request URL") from exc
    if (
        parsed.scheme != "https"
        or host not in {_GITHUB_HOST, f"www.{_GITHUB_HOST}"}
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("target must be a public GitHub pull request URL")
    parts = PurePosixPath(parsed.path).parts
    if len(parts) != 5 or parts[0] != "/" or parts[3] != "pull":
        raise ValueError("target must be a GitHub pull request URL")
    owner, repo, raw_number = parts[1], parts[2], parts[4]
    if parsed.path != f"/{owner}/{repo}/pull/{raw_number}":
        raise ValueError("target must be a canonical GitHub pull request URL")
    if (
        not raw_number.isascii()
        or not raw_number.isdecimal()
        or raw_number.startswith("0")
        or int(raw_number, 10) > _MAX_PULL_REQUEST_NUMBER
    ):
        raise ValueError("target must be a GitHub pull request with a positive number")
    try:
        return GitHubPullRequestTarget(_GITHUB_HOST, owner, repo, int(raw_number, 10))
    except ValueError as exc:
        raise ValueError("target must be a valid GitHub pull request") from exc


def _json_object(raw: str | None) -> dict[str, Any]:
    if not isinstance(raw, str):
        raise ValueError("GitHub response is malformed")
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError("GitHub response is malformed") from exc
    if not isinstance(payload, dict):
        raise ValueError("GitHub response is malformed")
    return payload


def _normalize_response(
    target: GitHubPullRequestTarget,
    raw: Mapping[str, Any],
    checks: tuple[GitHubCheck, ...],
    checks_complete: bool,
    unresolved_review_threads: int,
    review_threads_complete: bool,
) -> GitHubPullRequestResponse:
    required = {
        "number",
        "state",
        "isDraft",
        "headRefOid",
        "mergeable",
        "mergeStateStatus",
        "reviewDecision",
    }
    if not required.issubset(raw):
        raise ValueError("GitHub pull request response is malformed")
    number = raw["number"]
    if (
        isinstance(number, bool)
        or not isinstance(number, int)
        or number != target.number
        or not isinstance(raw["isDraft"], bool)
    ):
        raise ValueError("GitHub pull request response is malformed")
    for name in ("state", "mergeable", "mergeStateStatus"):
        if not isinstance(raw[name], str):
            raise ValueError("GitHub pull request response is malformed")
    head_revision = raw["headRefOid"]
    if not isinstance(head_revision, str) or (
        head_revision and _HEAD_REVISION_RE.fullmatch(head_revision) is None
    ):
        raise ValueError("GitHub pull request response is malformed")
    review_decision = raw["reviewDecision"]
    if review_decision is not None and not isinstance(review_decision, str):
        raise ValueError("GitHub pull request response is malformed")
    # Absent (the REST fallback) is not the same as null (the read failed).
    reviews = raw["reviews"] if "reviews" in raw else _REVIEWS_NOT_READ
    return GitHubPullRequestResponse(
        target=target,
        state=_normalize_pr_state(raw["state"]),
        draft=raw["isDraft"],
        head_revision=head_revision,
        mergeability=_normalize_mergeability(raw["mergeable"], raw["mergeStateStatus"]),
        review_decision=_review_decision(review_decision, reviews),
        checks=checks,
        checks_complete=checks_complete,
        unresolved_review_threads=unresolved_review_threads,
        review_threads_complete=review_threads_complete,
    )


def _superseded_key(raw: object) -> tuple[object, ...] | None:
    """The identity a check run can be superseded within, or ``None`` to exempt it.

    The identity is the workflow DEFINITION's id, the RUN's triggering event and the
    check name. Never the display name: two workflow files may share one ``name:``
    and publish same-named checks, and the collapse would drop one of them. The
    event is included because a file on ``push`` and ``pull_request`` runs twice on
    one commit as concurrent dispatches, so only a later run of the SAME trigger may
    replace an earlier one.

    A row missing any component is exempt: the ids are nullable on the wire, and a
    missing event (a truncated response) would silently MERGE two triggers. Withheld
    evidence is not evidence that two rows are one check. A row that is not a
    well-formed CheckRun is exempt too, so the normalizer still raises on it.
    """
    if not isinstance(raw, Mapping) or raw.get("__typename") != "CheckRun":
        return None
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        return None
    definition = _identifier(raw.get("workflowDefinitionId"))
    if definition is None:
        return None
    event = raw.get("workflowRunEvent")
    if not isinstance(event, str) or not event:
        return None
    return (definition, event, name)


def _check_run_of(raw: object) -> object:
    """The workflow run a check row belongs to, or ``None`` when unidentified."""
    return _identifier(raw.get("workflowRunId") if isinstance(raw, Mapping) else None)


def _run_was_cancelled(raw: object) -> bool:
    """Whether this row's own RUN was cancelled -- the only proof of displacement here.

    The rollup has no lineage edge, and a higher run id proves only a later start:
    a ``synchronize`` run and an ``edited`` run share ``pull_request``, so recency
    alone cannot license dropping a row.

    A cancelled RUN establishes displacement (its concurrency group cancelled it
    for the superseding run). A row alone reaches ``CANCELLED`` for other reasons
    too (a fail-fast matrix, a failed ``needs``, an operator) while its run
    concludes ``FAILURE`` and is live; dropping it would hide that silently on every
    poll.

    Both are required: the run's cancellation proves displacement, and the row's
    own ``COMPLETED``+``CANCELLED`` proves no verdict is lost, since a cancelled run
    can hold a row that reached a real ``FAILURE`` first.
    """
    if not isinstance(raw, Mapping):
        return False
    if raw.get("workflowRunConclusion") != "CANCELLED":
        return False
    return raw.get("status") == "COMPLETED" and raw.get("conclusion") == "CANCELLED"


def _mark_superseded_rows(rows: list[object]) -> list[tuple[object, bool]]:
    """Pair every check row with whether a newer run of the same check replaced it.

    A host keeps a replaced round's completed rows in the rollup beside the round
    that replaced them. Counting every row then reports a failure that is not live,
    and the monitor wakes the session on a phantom it cannot act on. What decides
    supersession is the RUN a row belongs to and whether that run was cancelled --
    never the row's own conclusion, which reaches ``CANCELLED`` inside live runs too.

    EVERY row is returned. A displaced row is flagged, not removed, so the state fold
    can declassify it while the report still shows it: the rollup carries no lineage
    edge, so a row deleted here leaves nothing behind to explain why a wake did not
    happen, and because the fold re-runs identically on every poll that silence never
    self-corrects. The flag is what stops the row counting; the row is what makes the
    decision auditable.

    Newest is the greatest RUN ID, which increases monotonically. Not a timestamp:
    ``WorkflowRun.createdAt`` resolves only to the second, and two runs of one
    workflow on one head routinely share it -- a workflow firing on both
    ``synchronize`` and ``edited`` produces exactly that, both under the
    ``pull_request`` event. Ordering on it leaves such a pair tied, neither row is
    flagged, and the state fold then reports the replaced one, so a lane whose newest
    run succeeded reads as a blocking failure. The run id orders them on its own.

    Two rows of ONE run do not replace each other and neither is flagged, because they
    share one id: a workflow can publish a check run through the Checks API under its
    own job's display name, so both are live at the same time and declassifying either
    would hide a live failure. No filter on conclusion either -- declassifying a
    cancelled newest run would revive the verdict of the run it superseded.

    A row whose run the response did not identify is left unflagged and takes no part
    in choosing the winner, since it may BE the run that would supersede the others.
    Over-report rather than hide a live failure.
    """
    winner: dict[tuple[object, ...], int] = {}
    for raw in rows:
        key = _superseded_key(raw)
        if key is None:
            continue
        run = _check_run_of(raw)
        if not isinstance(run, int):
            continue
        if key not in winner or run > winner[key]:
            winner[key] = run
    marked: list[tuple[object, bool]] = []
    for raw in rows:
        key = _superseded_key(raw)
        if key is None or key not in winner:
            marked.append((raw, False))
            continue
        run = _check_run_of(raw)
        superseded = isinstance(run, int) and run != winner[key] and _run_was_cancelled(raw)
        marked.append((raw, superseded))
    return marked


def _normalize_checks(raw: object) -> tuple[GitHubCheck, ...]:
    if not isinstance(raw, list):
        raise ValueError("GitHub check rollup is malformed")
    grouped: dict[tuple[str, ...], tuple[str, list[str]]] = {}
    # The row cap is spent AFTER the mark, because the mark needs every FETCHED row to
    # find each check's newest run -- the paged read has its own cap, so a successor
    # beyond it is unseen here either way, and this ordering is what stops the cap from
    # cutting a successor whose predecessor it keeps. That kept row would win its own
    # key and be reported live, which is the phantom failure the mark exists to remove.
    marked = _mark_superseded_rows(raw)[:_MAX_CHECK_ROWS]
    for row_index, (item, superseded) in enumerate(marked):
        if not isinstance(item, Mapping):
            raise ValueError("GitHub check rollup is malformed")
        identity, state, group_key = _normalize_check(item)
        if superseded:
            state = PULL_REQUEST_SUPERSEDED_CHECK_FIELD
        if group_key is None:
            group_key = ("independent_check_run", str(row_index))
        _, candidates = grouped.setdefault(group_key, (identity, []))
        candidates.append(state)
    normalized: list[GitHubCheck] = []
    for identity, candidates in grouped.values():
        state = min(candidates, key=_CHECK_STATE_PRECEDENCE.index)
        try:
            check = GitHubCheck(_sanitize_check_identity(identity), state)
        except ValueError:
            check = GitHubCheck(
                opaque_provider_check_identity("github_check", identity),
                state,
            )
        normalized.append(check)
    return tuple(sorted(normalized, key=lambda item: item.identity))


def _bounded_checks(checks: tuple[GitHubCheck, ...]) -> tuple[tuple[GitHubCheck, ...], bool]:
    """Bound each live state bucket without letting one state consume the others."""
    bounded: list[GitHubCheck] = []
    complete = True
    for state in PULL_REQUEST_CHECK_FIELDS:
        matching = [check for check in checks if check.state == state]
        if state == "passed":
            # A passed row carries no blocking verdict, so a large passed list
            # leaves the board measured: calling it incomplete held a green board
            # with over 100 passing checks pending forever. It is not cut here
            # either -- the total row cap bounds it, and the projection is the one
            # place that cuts a bucket and says so, so the count it reports is
            # never a cut list read as a whole one.
            bounded.extend(matching)
            continue
        if len(matching) > MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET:
            complete = False
        bounded.extend(matching[:MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET])
    # The displaced bucket does NOT report the board incomplete when it grows: a
    # displaced row carries no verdict, so a head that accumulates many of them still
    # has every live row measured, and calling it unmeasured would hold a green board
    # pending on nothing. It is also not cut here. The total row cap already bounds it,
    # and cutting it twice would spend the bound before the projection can announce the
    # cut, leaving a saturated list that reads like a whole one.
    bounded.extend(check for check in checks if check.state == PULL_REQUEST_SUPERSEDED_CHECK_FIELD)
    return tuple(sorted(bounded, key=lambda item: (item.identity, item.state))), complete


def _normalize_check(
    raw: Mapping[str, object],
) -> tuple[str, str, tuple[str, ...] | None]:
    typename = raw.get("__typename")
    if typename == "CheckRun":
        name = raw.get("name")
        workflow = raw.get("workflowName")
        status = raw.get("status")
        conclusion = raw.get("conclusion")
        if status != "COMPLETED":
            state = "pending" if isinstance(status, str) else "unknown"
        elif conclusion in {"SUCCESS", "NEUTRAL", "SKIPPED", "STALE"}:
            state = "passed"
        elif conclusion in {
            "FAILURE",
            "CANCELLED",
            "TIMED_OUT",
            "ACTION_REQUIRED",
            "STARTUP_FAILURE",
        }:
            state = "failed"
        else:
            state = "unknown"
        if not isinstance(name, str):
            raise ValueError("GitHub check rollup is malformed")
        identity = (
            f"{workflow} / {name}"
            if name and isinstance(workflow, str) and workflow
            else name
            or opaque_provider_check_identity(
                "github_check",
                (typename, workflow, status, conclusion),
            )
        )
        return identity, state, None
    if typename == "StatusContext":
        context = raw.get("context")
        if not isinstance(context, str):
            raise ValueError("GitHub check rollup is malformed")
        raw_state = raw.get("state")
        if isinstance(raw_state, str):
            state = {
                "SUCCESS": "passed",
                "PENDING": "pending",
                "EXPECTED": "pending",
                "FAILURE": "failed",
                "ERROR": "failed",
            }.get(raw_state, "unknown")
        else:
            state = "unknown"
        if context:
            return context, state, ("status_context", context)
        return (
            opaque_provider_check_identity("github_check", (typename, raw_state)),
            state,
            None,
        )
    raise ValueError("GitHub check rollup is malformed")


def _normalize_pr_state(raw: str) -> str:
    return {"OPEN": "open", "CLOSED": "closed", "MERGED": "merged"}.get(raw.upper(), "unknown")


def _sanitize_check_identity(identity: str) -> str:
    normalized = "".join(
        (
            " "
            if unicodedata.category(character).startswith("C")
            or unicodedata.category(character) in {"Zl", "Zp"}
            else character
        )
        for character in identity
    ).strip()
    redacted = redact(_URL_IN_CHECK_IDENTITY_RE.sub("[provider-url]", normalized)).strip()
    if not redacted:
        raise ValueError("GitHub check identity is empty after sanitization")
    if len(redacted) <= MAX_MONITOR_CHECK_IDENTITY_CHARS:
        return redacted
    digest = hashlib.sha256(redacted.encode("utf-8")).hexdigest()[:16]
    prefix_length = MAX_MONITOR_CHECK_IDENTITY_CHARS - len(digest) - 1
    return f"{redacted[:prefix_length]}#{digest}"


#: ``_review_decision``'s marker for a node that never selected ``reviews`` (the REST
#: fallback), as opposed to one whose ``reviews`` came back null.
_REVIEWS_NOT_READ = object()


def _review_decision(raw: str | None, reviews: object) -> str:
    """``reviewDecision``, raised to ``changes_requested`` by a standing change request.

    GitHub counts only reviewers who can push in ``reviewDecision``. A reviewer who
    cannot push still requests changes, and it stands until that reviewer approves
    or the review is dismissed: a later comment review does not lift it. So each
    reviewer's last ``APPROVED``, ``CHANGES_REQUESTED`` or ``DISMISSED`` review in
    ``reviews`` (oldest first, read with only those states) decides. A review with
    no readable author login (null, or its author field failed) is skipped; the
    readable rows still count.

    Only a decision GitHub left empty (``none``) or ``review_required`` is raised;
    every other decision is GitHub's, unchanged. With ``reviews`` null (its read
    failed) an empty decision reads as ``unknown``: PENDING, so the watch polls
    again next cycle instead of stopping as ready on missing evidence. A node that
    never selected ``reviews`` (the REST fallback) keeps GitHub's decision.
    shortcut: only the last ``_LAST_REVIEWS_PAGE_SIZE`` opinion reviews are read,
    so an older change request is missed, as without this read; page back if a
    pull request ever has more.
    """
    decision = _normalize_review_decision(raw)
    if decision not in ("none", "review_required") or reviews is _REVIEWS_NOT_READ:
        return decision
    if not isinstance(reviews, Mapping):
        return "unknown" if decision == "none" else decision
    nodes = reviews.get("nodes")
    standing: dict[str, str] = {}
    for node in nodes if isinstance(nodes, list) else ():
        state = node.get("state") if isinstance(node, Mapping) else None
        if not isinstance(state, str):
            continue
        author = node.get("author")
        login = author.get("login") if isinstance(author, Mapping) else None
        if not isinstance(login, str) or not login:
            continue
        state = state.upper()
        if state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            standing[login] = state
    if "CHANGES_REQUESTED" in standing.values():
        return "changes_requested"
    return decision


#: ``_without_review_errors``'s answer for a subject whose ``reviews`` read failed as a
#: whole, as opposed to the set of review rows whose author field failed.
_WHOLE_REVIEWS = None


def _without_review_errors(
    payload: Mapping[str, Any],
) -> tuple[Mapping[str, Any], dict[int, set[int] | None]]:
    """*payload* minus the errors scoped to a subject's ``reviews``, and what they cost.

    An error whose path runs ``sN.pullRequest.reviews...`` is about review evidence
    alone. Charging it to the whole subject would hide a merge, a closure or a
    failing check the node still reports. Per subject, the answer is the set of
    review rows whose author field failed (``reviews.nodes[i].author...``), which
    are dropped while the rest still count, or ``_WHOLE_REVIEWS`` when any other
    part of the read failed.
    """
    errors = payload.get("errors")
    if not isinstance(errors, list):
        return payload, {}
    kept: list[object] = []
    subjects: dict[int, set[int] | None] = {}
    for entry in errors:
        path = entry.get("path") if isinstance(entry, Mapping) else None
        steps: list[object] = path if isinstance(path, list) else []
        index = _alias_index(steps)
        if index is None or steps[1:3] != ["pullRequest", "reviews"]:
            kept.append(entry)
            continue
        row = steps[4] if len(steps) > 5 and steps[3] == "nodes" else None
        rows = subjects.get(index, set())
        if rows is _WHOLE_REVIEWS or type(row) is not int or steps[5] != "author":
            subjects[index] = _WHOLE_REVIEWS
        else:
            subjects[index] = {*rows, row}
    if not subjects:
        return payload, {}
    trimmed = dict(payload)
    if kept:
        trimmed["errors"] = kept
    else:
        trimmed.pop("errors")
    return trimmed, subjects


def _drop_review_rows(node: Mapping[str, Any], rows: set[int] | None) -> object:
    """*node*'s ``reviews`` without *rows*, or null when the whole read failed."""
    reviews = node.get("reviews")
    if rows is _WHOLE_REVIEWS or not isinstance(reviews, Mapping):
        return None
    nodes = reviews.get("nodes")
    if not isinstance(nodes, list):
        return None
    return {**reviews, "nodes": [row for i, row in enumerate(nodes) if i not in rows]}


def _normalize_review_decision(raw: str | None) -> str:
    if raw is None or raw == "":
        return "none"
    return {
        "APPROVED": "approved",
        "CHANGES_REQUESTED": "changes_requested",
        "REVIEW_REQUIRED": "review_required",
    }.get(raw.upper(), "unknown")


def _normalize_mergeability(mergeable: str, merge_state: str) -> str:
    normalized_mergeable = mergeable.upper()
    normalized_state = merge_state.upper()
    if normalized_mergeable == "CONFLICTING" or normalized_state == "DIRTY":
        return "conflicting"
    if normalized_state == "BEHIND":
        return "behind"
    if normalized_state == "BLOCKED":
        return "blocked"
    if normalized_mergeable != "MERGEABLE" or normalized_state not in _MERGEABLE_SETTLED_STATES:
        return "pending"
    return "mergeable"


def _rest_enum(value: object) -> object:
    """Spell one REST enum the way GraphQL spells it, leaving a non-string alone.

    The two transports use the same vocabulary in different case --
    ``mergeable_state: "blocked"`` against ``mergeStateStatus: BLOCKED``, ``state:
    "failure"`` against ``FAILURE`` -- so case is the whole translation.

    A non-string is passed through so that ``_normalize_response`` and
    ``_normalize_check`` reject it as malformed, which is the same answer the
    GraphQL path gives for the same shape. Coercing it here would turn a response
    this adapter cannot read into a confident verdict about the subject.
    """
    return value.upper() if isinstance(value, str) else value


def _rest_primary_node(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Translate one REST pull request into the primary read's own node shape.

    A translation, not a second normalizer. Every validation, enum mapping and
    bound stays in ``_normalize_response`` and ``_normalize_mergeability``, so one
    fact cannot come to mean two things depending on which bucket answered. What
    REST genuinely spells differently is what this maps: ``merged`` is a boolean
    beside ``state`` rather than a third state, ``mergeable`` is a boolean rather
    than an enum, ``head.sha`` carries the revision, and ``mergeable_state`` is
    the lowercase of ``mergeStateStatus``.

    ``reviewDecision`` is the one primary fact REST does not carry AT ALL, so it
    is reported as unknown rather than guessed at. That is the fail-closed half of
    the fallback: an unknown review decision classifies as PENDING, so a
    REST-sourced observation can report a failing board but never a ready one.
    """
    head = raw.get("head")
    mergeable = raw.get("mergeable")
    return {
        "number": raw.get("number"),
        "state": "MERGED" if raw.get("merged") is True else _rest_enum(raw.get("state")),
        "isDraft": raw.get("draft"),
        "headRefOid": head.get("sha") if isinstance(head, Mapping) else None,
        "mergeable": _REST_MERGEABLE[mergeable] if isinstance(mergeable, bool) else "UNKNOWN",
        "mergeStateStatus": _rest_enum(raw.get("mergeable_state")),
        "reviewDecision": _REST_ABSENT_REVIEW_DECISION,
    }


def _rest_status_rows(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Translate one combined-status response into the rollup's own row shape.

    REST's combined status reports the latest status per context, which is the
    same projection the GraphQL rollup reports, so each row becomes the
    ``StatusContext`` row ``_normalize_check`` already reads and no second check
    normalizer exists. Rows past the adapter's long-standing row budget are
    dropped here for the same reason the paginated GraphQL path drops them.
    """
    statuses = payload.get("statuses")
    if not isinstance(statuses, list):
        raise ValueError("GitHub commit status is malformed")
    rows: list[dict[str, Any]] = []
    for row in statuses[:_MAX_CHECK_ROWS]:
        if not isinstance(row, Mapping):
            raise ValueError("GitHub commit status is malformed")
        rows.append(
            {
                "__typename": "StatusContext",
                "context": row.get("context"),
                "state": _rest_enum(row.get("state")),
            }
        )
    return rows


def _batch_document(
    members: Sequence[_BatchSubject],
    selection: str,
    cursors: Mapping[str, str] | None = None,
) -> tuple[str, list[str]]:
    """Build one document over many subjects, passing every value as a variable.

    Nothing from a subject reaches the document TEXT: each alias and its variable
    names are built from the subject's index in the batch, while owner,
    repository, number and cursor travel as typed GraphQL variables. So a hostile
    repository name is a value the server binds, never syntax this function emits.

    A selection carrying the ``$CURSOR`` placeholder is paginated, and each
    subject gets its own cursor variable -- one document therefore advances
    subjects that are on different pages of their own connections.
    """
    paginated = "$CURSOR" in selection
    declarations: list[str] = []
    blocks: list[str] = []
    argv: list[str] = []
    for index, member in enumerate(members):
        declarations.extend((f"$o{index}:String!", f"$r{index}:String!", f"$n{index}:Int!"))
        body = selection
        if paginated:
            declarations.append(f"$c{index}:String")
            body = selection.replace("$CURSOR", f"$c{index}")
            cursor = (cursors or {}).get(member.raw)
            if cursor is not None:
                argv.extend(("-f", f"c{index}={cursor}"))
        blocks.append(
            f"s{index}:repository(owner:$o{index},name:$r{index})"
            f"{{pullRequest(number:$n{index}){{{body}}}}}"
        )
        argv.extend(
            (
                "-f",
                f"o{index}={member.target.owner}",
                "-f",
                f"r{index}={member.target.repo}",
                "-F",
                f"n{index}={member.target.number}",
            )
        )
    return "query(" + ",".join(declarations) + "){" + " ".join(blocks) + "}", argv


def _alias_index(path: object) -> int | None:
    """Read which subject an error's path names, or nothing if it names none."""
    if not isinstance(path, list) or not path or not isinstance(path[0], str):
        return None
    match = _ALIAS_RE.fullmatch(path[0])
    return int(match.group(1), 10) if match is not None else None


def _alias_pull_request(payload: Mapping[str, Any], index: int) -> Mapping[str, Any] | None:
    """Take one subject's node out of a batched response."""
    data = payload.get("data")
    node = data.get(f"s{index}") if isinstance(data, Mapping) else None
    pull_request = node.get("pullRequest") if isinstance(node, Mapping) else None
    return pull_request if isinstance(pull_request, Mapping) else None


def _classify_graphql_error(entry: Mapping[str, Any]) -> ProviderErrorKind:
    """Classify one reported error before it leaves this layer.

    The reported ``type`` is preferred because it is the host's own vocabulary. An
    unlisted or absent one is not guessed at: the message goes through the same
    classifier the CLI's stderr does, which ends at TRANSIENT, so an unclassified
    failure is still a classified provider error rather than a silent pass.
    """
    reported = entry.get("type")
    if isinstance(reported, str):
        kind = _GRAPHQL_ERROR_KINDS.get(reported.upper())
        if kind is not None:
            return kind
    message = entry.get("message")
    return _classify_cli_error(message if isinstance(message, str) else "")


def _reported_error_kinds(errors: object) -> list[ProviderErrorKind]:
    """Classify every error a response reported, ignoring which subject it named."""
    if not isinstance(errors, list):
        return []
    return [_classify_graphql_error(entry) for entry in errors if isinstance(entry, Mapping)]


def _subject_errors(
    payload: Mapping[str, Any],
    members: Sequence[_BatchSubject],
) -> dict[str, ProviderErrorKind]:
    """Attribute each reported error to the subject its alias names.

    An error whose path names no alias in this batch is not attributable to one
    subject, so it is charged to EVERY subject in the batch: a document-level
    failure means none of them was read, and dropping it would report a verdict
    from a response that carried none. A subject named more than once keeps its
    most specific error, the same ranking supplemental failures use.
    """
    reported: dict[str, list[ProviderErrorKind]] = {}
    errors = payload.get("errors")
    if not isinstance(errors, list):
        return {}
    for entry in errors:
        if not isinstance(entry, Mapping):
            continue
        kind = _classify_graphql_error(entry)
        index = _alias_index(entry.get("path"))
        named = (
            [members[index]] if index is not None and 0 <= index < len(members) else list(members)
        )
        for member in named:
            reported.setdefault(member.raw, []).append(kind)
    return {raw: _reduce_provider_errors(kinds) for raw, kinds in reported.items()}


def _group_error(
    members: Sequence[_BatchSubject],
    failure: _Failure,
) -> dict[str, GitHubPullRequestProbeResult]:
    """Charge one failure that preceded the query to every subject it covered."""
    kind, reason = failure
    return {member.raw: _provider_error(kind, reason) for member in members}


def _build_result(
    response: GitHubPullRequestResponse,
    previous_observation: Mapping[str, object] | None,
    supplemental_provider_error: ProviderErrorKind | None,
) -> GitHubPullRequestProbeResult:
    """Reduce one subject's allowlisted facts to its canonical result."""
    return build_pull_request_probe_result(
        PullRequestFacts(
            kind="github_pull_request",
            target=response.target.identity,
            state=response.state,
            draft=response.draft,
            head_revision=response.head_revision,
            mergeability=response.mergeability,
            review_decision=response.review_decision,
            checks=response.checks,
            checks_complete=response.checks_complete,
            unresolved_review_threads=response.unresolved_review_threads,
            review_threads_complete=response.review_threads_complete,
            pr_comment_body_digest=response.pr_comment_body_digest,
            person_comment_digest=response.person_comment_digest,
        ),
        previous_observation=previous_observation,
        response=response,
        supplemental_provider_error=supplemental_provider_error,
    )


def _page_cursor(page_info: object) -> tuple[bool, str | None]:
    """Read one page's continuation, refusing a shape that cannot be trusted."""
    if not isinstance(page_info, Mapping):
        raise ValueError("GitHub pagination is malformed")
    has_next = page_info.get("hasNextPage")
    if has_next is False:
        return False, None
    if has_next is not True:
        raise ValueError("GitHub pagination is malformed")
    cursor = page_info.get("endCursor")
    if not isinstance(cursor, str) or not cursor:
        raise ValueError("GitHub pagination is malformed")
    return True, cursor


def _flat_check_row(raw: object) -> dict[str, Any]:
    """Present one rollup node in the flat shape the check normalizer reads.

    A ``CheckRun``'s workflow name, its run's id, its run's triggering event, its
    run's conclusion and its workflow definition's id are all reached through the
    check suite; every other field is passed through untouched, so
    ``_normalize_check`` reads exactly the keys it always has. Those four travel
    beside the name because the collapse is keyed on them rather than on a display
    string: the definition id and the event say which check a row IS, the run id says
    which attempt of it this is and, because it increases monotonically, which
    attempt came later, and the run's conclusion says whether that attempt was
    displaced at all.

    The run's conclusion is read from the check suite, which is the run's own status
    container -- ``WorkflowRun`` exposes no ``conclusion`` of its own, and
    ``CheckSuite.workflowRun`` is the inverse edge of the one followed here, so the
    suite's conclusion IS this run's.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("GitHub check rollup is malformed")
    row = {key: value for key, value in raw.items() if key != "checkSuite"}
    suite = raw.get("checkSuite")
    run = suite.get("workflowRun") if isinstance(suite, Mapping) else None
    workflow = run.get("workflow") if isinstance(run, Mapping) else None
    name = workflow.get("name") if isinstance(workflow, Mapping) else None
    if isinstance(name, str):
        row["workflowName"] = name
    run_id = run.get("databaseId") if isinstance(run, Mapping) else None
    if _identifier(run_id) is not None:
        row["workflowRunId"] = run_id
    event = run.get("event") if isinstance(run, Mapping) else None
    if isinstance(event, str) and event:
        row["workflowRunEvent"] = event
    definition_id = workflow.get("databaseId") if isinstance(workflow, Mapping) else None
    if _identifier(definition_id) is not None:
        row["workflowDefinitionId"] = definition_id
    run_conclusion = suite.get("conclusion") if isinstance(suite, Mapping) else None
    if isinstance(run_conclusion, str) and run_conclusion:
        row["workflowRunConclusion"] = run_conclusion
    return row


def _identifier(value: object) -> object:
    """*value* when it can serve as a host-supplied id, else ``None``.

    Both ids the collapse reads are nullable ``Int`` on the wire, so absence is a
    normal answer rather than a malformed one. ``bool`` is refused because it is an
    ``int`` subclass and would silently group two rows under ``True``.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _rollup_page(
    node: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], str, int, bool, str | None]:
    """Flatten one rollup page and name the commit it describes."""
    commits = node["commits"]
    entries = commits.get("nodes") if isinstance(commits, Mapping) else None
    if not isinstance(entries, list):
        raise ValueError("GitHub check rollup is malformed")
    if not entries:
        # A pull request carrying no commit has no rollup to read, which is an
        # empty complete check set rather than a failure.
        return [], "", 0, False, None
    entry = entries[0]
    commit = entry.get("commit") if isinstance(entry, Mapping) else None
    if not isinstance(commit, Mapping) or not isinstance(commit.get("oid"), str):
        raise ValueError("GitHub check rollup is malformed")
    revision = commit["oid"]
    rollup = commit.get("statusCheckRollup")
    if rollup is None:
        return [], revision, 0, False, None
    contexts = rollup.get("contexts") if isinstance(rollup, Mapping) else None
    if not isinstance(contexts, Mapping):
        raise ValueError("GitHub check rollup is malformed")
    rows = contexts.get("nodes")
    total = contexts.get("totalCount")
    if not isinstance(rows, list) or isinstance(total, bool) or not isinstance(total, int):
        raise ValueError("GitHub check rollup is malformed")
    has_next, cursor = _page_cursor(contexts.get("pageInfo"))
    return [_flat_check_row(row) for row in rows], revision, total, has_next, cursor


def _review_thread_page(
    node: Mapping[str, Any],
) -> tuple[int, bool, bool, str | None]:
    """Count one page's unresolved, non-outdated review threads.

    A malformed thread marks the page incomplete so the caller does not trust a
    count built from a partial read.
    """
    threads = node["reviewThreads"]
    if not isinstance(threads, Mapping):
        raise ValueError("GitHub review threads are malformed")
    nodes = threads.get("nodes")
    if not isinstance(nodes, list):
        raise ValueError("GitHub review threads are malformed")
    unresolved = 0
    nodes_complete = True
    for thread in nodes:
        if (
            not isinstance(thread, Mapping)
            or not isinstance(thread.get("isResolved"), bool)
            or not isinstance(thread.get("isOutdated"), bool)
        ):
            nodes_complete = False
            continue
        if thread["isResolved"] or thread["isOutdated"]:
            continue
        unresolved += 1
    has_next, cursor = _page_cursor(threads.get("pageInfo"))
    return unresolved, nodes_complete, has_next, cursor


def _pr_comment_page(node: Mapping[str, Any]) -> tuple[list[str], bool, bool, str | None]:
    """Read one page of a pull request's PR-level (issue) comments.

    Returns a fixed-length FINGERPRINT per readable non-empty body rather than
    the body itself: the bound is applied here, at the point of retention, so a
    309-comment pull request carrying megabytes of review prose costs 64
    characters per comment to watch.

    An EMPTY body contributes nothing, which is what the aggregate digest has
    always done with it -- doing it here keeps the pull request with no readable
    prose emitting no condition, and keeps this surface's unit the COMMENT.

    A malformed comment marks the page incomplete so a digest built from a
    partial read is not trusted, mirroring the thread page reader.
    """
    comments = node["comments"]
    if not isinstance(comments, Mapping):
        raise ValueError("GitHub pull request comments are malformed")
    nodes = comments.get("nodes")
    if not isinstance(nodes, list):
        raise ValueError("GitHub pull request comments are malformed")
    fingerprints: list[str] = []
    nodes_complete = True
    for comment in nodes:
        if not isinstance(comment, Mapping) or not isinstance(comment.get("body"), str):
            nodes_complete = False
            continue
        body = comment["body"]
        if not body:
            continue
        fingerprints.append(comment_body_fingerprint(body))
    has_next, cursor = _page_cursor(comments.get("pageInfo"))
    return fingerprints, nodes_complete, has_next, cursor


def _pr_comment_body_digest(fingerprints: list[str]) -> str:
    """A stable digest over a pull request's PR-level comment bodies.

    Thin alias for the shared :func:`comment_body_digest`; the name stays so this
    module's callers and tests keep addressing it per adapter.
    """
    return comment_body_digest(fingerprints)


# ``gh`` stderr classification and the process-wide GitHub cooldowns are
# shared with the sibling monitor (``monitoring.github_provider_errors``); the
# module-level names stay so tests and callers address them per monitor.
_classify_cli_error = classify_cli_error
_shared_cooldown = shared_cooldown


def _shared_cooldown_result(cooldown: SharedCooldown) -> GitHubPullRequestProbeResult:
    return _provider_error(
        ProviderErrorKind.RATE_LIMITED,
        REASON_SHARED_COOLDOWN,
        summary=shared_cooldown_summary(cooldown),
    )


def _reduce_provider_errors(kinds: Sequence[ProviderErrorKind]) -> ProviderErrorKind:
    """Keep the most specific failure out of several reported for one subject."""
    if not kinds:
        return ProviderErrorKind.TRANSIENT
    return min(kinds, key=_PROVIDER_ERROR_PRIORITY.__getitem__)


def _combine_provider_errors(
    first: ProviderErrorKind | None,
    second: ProviderErrorKind | None,
) -> ProviderErrorKind | None:
    """Keep the most specific supplemental failure when both evidence reads fail."""
    present = [error for error in (first, second) if error is not None]
    return _reduce_provider_errors(present) if present else None


def _classified_failure(kind: ProviderErrorKind) -> _Failure:
    """Pair a classified kind with the reason code it is reported under."""
    return kind, _PROVIDER_ERROR_REASONS[kind]


def _resolver_refusal_reason(error: BaseException) -> str:
    """Name a gh resolver refusal with one fixed, credential-free audit word."""
    if isinstance(error, SetupError):
        return error.reason or "executable_untrusted"
    if isinstance(error, FileNotFoundError):
        return "executable_not_found"
    return "executable_untrusted"


def _exception_failure(error: BaseException) -> _Failure:
    """Classify a runner exception without letting it erase primary facts.

    ``provider_exception_kind`` returns only TRANSIENT or SETUP, so the reason is
    derivable from the kind. The split is not cosmetic: TRANSIENT becomes
    RETRY_PROVIDER, but only until ``max_provider_errors`` (3 by default) is
    reached, after which it too retires the monitor; SETUP is not retryable at all
    and retires it on the FIRST occurrence (STOP_BLOCKED, outcome BLOCKED). So a
    host fault mislabelled SETUP costs the whole watch immediately rather than
    after the budget. If that classifier ever gains a third kind, this must gain
    the matching reason rather than stamping ``"provider_setup"`` on it.
    """
    return _classified_failure(provider_exception_kind(error))


def _provider_error(
    kind: ProviderErrorKind, reason_code: str, *, summary: str = ""
) -> GitHubPullRequestProbeResult:
    result = provider_error_result(kind, reason_code)
    if not summary:
        return result
    return GitHubPullRequestProbeResult(
        response=None,
        canonical={},
        observation=MonitorObservation(
            "",
            MonitorObservationStatus.PROVIDER_ERROR,
            provider_error=kind,
            reason_code=reason_code,
            summary=summary,
        ),
    )
