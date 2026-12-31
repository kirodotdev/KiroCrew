"""Azure DevOps Services pull-request readiness provider."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.github_runner import SetupError
from kiro_crew.monitoring.models import ProviderErrorKind
from kiro_crew.monitoring.provider_cli import audit_provider_cli_denied, run_provider_cli
from kiro_crew.monitoring.pull_request import (
    PullRequestCheck,
    PullRequestFacts,
    PullRequestProbeResult,
    PullRequestProviderError,
    build_pull_request_probe_result,
    classify_provider_error_text,
    comment_body_digest,
    comment_body_fingerprint,
    opaque_provider_check_identity,
    provider_error_result,
    provider_failure_result,
    provider_timestamp,
)
from kiro_crew.monitoring.targets import (
    AzureDevOpsPullRequestTarget,
    parse_azure_devops_pull_request_target,
)

_TIMEOUT_SECS = 30.0
_MAX_OUTPUT_BYTES = 1024 * 1024
_MAX_EVIDENCE_ITEMS = 100
# Azure DevOps nests comments inside threads, so the comment count is unbounded
# even when the thread count is not. This bounds the comment bodies the digest is
# built over the same way ``_MAX_EVIDENCE_ITEMS`` bounds every other evidence
# list: a read carrying more than this is treated as incomplete and digests to
# "" (no wake), rather than silently digesting a truncated view.
_MAX_EVIDENCE_COMMENTS = 500
# Azure stamps its own lifecycle narration ("voted", "updated the source branch")
# as comments with ``commentType == "system"``. They are not review prose, they
# turn over on their own cadence, and digesting them would wake the watch on
# activity no reviewer authored. Only author-written comment types are digested.
_SYSTEM_COMMENT_TYPE = "system"
_UNRESOLVED_STATUSES = frozenset({"active", "pending"})
_CANONICAL_STATUSES = {"active": "open", "completed": "merged", "abandoned": "closed"}
# Terminal means "no supplemental read can change the verdict", which is every
# mapped status except the open one. Deriving it keeps the two from drifting.
_TERMINAL_STATUSES = frozenset(
    raw for raw, canonical in _CANONICAL_STATUSES.items() if canonical != "open"
)

AzureFetch = Callable[[AzureDevOpsPullRequestTarget, str], object]


class AzureDevOpsPullRequestProvider:
    """Read Azure DevOps Services through a preinstalled Azure CLI extension."""

    def __init__(self, *, fetch: AzureFetch | None = None) -> None:
        self._fetch = fetch

    def probe(
        self,
        subjects: Sequence[str],
        *,
        previous_observations: Mapping[str, Mapping[str, object]] | None = None,
        use_owner_credentials: bool = True,
    ) -> Mapping[str, PullRequestProbeResult]:
        previous = previous_observations or {}
        return {
            subject: self._probe_one(
                subject,
                previous.get(subject),
                use_owner_credentials=use_owner_credentials,
            )
            for subject in subjects
        }

    def _probe_one(
        self,
        raw_target: str,
        previous_observation: Mapping[str, object] | None = None,
        use_owner_credentials: bool = True,
    ) -> PullRequestProbeResult:
        try:
            target = parse_azure_devops_pull_request_target(raw_target)
            if self._fetch is None and not use_owner_credentials:
                audit_provider_cli_denied("az")
                return provider_error_result(
                    ProviderErrorKind.AUTHORIZATION,
                    "provider_authorization",
                )
            credentials = (
                None
                if self._fetch is not None
                else KiroCrewConfig.load().load_credentials(propagate=False)
            )

            def fetch(resource: str) -> object:
                if self._fetch is not None:
                    return self._fetch(target, resource)
                return self._fetch_with_az(target, resource, credentials or {})

            pull_request = _object(fetch("pull_request"))
            current_iteration = 0
            if str(pull_request.get("status", "")).lower() in _TERMINAL_STATUSES:
                statuses: list[object] = []
                threads: list[object] = []
                policies: list[object] = []
                statuses_complete = threads_complete = policies_complete = True
            else:
                statuses, statuses_complete = _values(fetch("statuses"))
                threads, threads_complete = _values(fetch("threads"))
                policies, policies_complete = _values(fetch("policies"))
                if any(_status_iteration(_object(raw)) for raw in statuses):
                    # Read last: a push during this probe then makes the posts
                    # read above older, never current. No iteration at all
                    # contradicts the posts, and ``max`` raises on it.
                    iterations, iterations_complete = _values(fetch("iterations"))
                    current_iteration = max(int(_object(raw)["id"]) for raw in iterations)
                    statuses_complete = statuses_complete and iterations_complete
            facts = _facts(
                target,
                pull_request,
                statuses,
                threads,
                policies,
                current_iteration=current_iteration,
                statuses_complete=statuses_complete,
                threads_complete=threads_complete,
                policies_complete=policies_complete,
            )
            ended_at = provider_timestamp(pull_request.get("closedDate"))
        except PullRequestProviderError as exc:
            return provider_failure_result(exc)
        except PermissionError:
            return provider_error_result(
                ProviderErrorKind.AUTHENTICATION,
                "provider_authentication",
            )
        except (SetupError, FileNotFoundError):
            return provider_error_result(ProviderErrorKind.SETUP, "provider_setup")
        except subprocess.TimeoutExpired:
            return provider_error_result(ProviderErrorKind.TRANSIENT, "provider_transient")
        except OSError:
            return provider_error_result(ProviderErrorKind.TRANSIENT, "provider_transient")
        except (KeyError, TypeError, ValueError):
            return provider_error_result(
                ProviderErrorKind.TRANSIENT,
                "provider_malformed_response",
            )
        return build_pull_request_probe_result(
            facts,
            previous_observation=previous_observation,
            ended_at=ended_at,
        )

    @staticmethod
    def _fetch_with_az(
        target: AzureDevOpsPullRequestTarget,
        resource: str,
        credentials: Mapping[str, str],
    ) -> object:
        organization_url = f"https://dev.azure.com/{target.organization}"
        common = [
            "--organization",
            organization_url,
            "--output",
            "json",
        ]
        if resource == "pull_request":
            args = [
                "repos",
                "pr",
                "show",
                "--id",
                str(target.pull_request_id),
                *common,
            ]
        elif resource == "policies":
            args = [
                "repos",
                "pr",
                "policy",
                "list",
                "--id",
                str(target.pull_request_id),
                *common,
            ]
        else:
            resource_names = {
                "statuses": "pullRequestStatuses",
                "threads": "pullRequestThreads",
                "iterations": "pullRequestIterations",
            }
            args = [
                "devops",
                "invoke",
                *common,
                "--area",
                "git",
                "--resource",
                resource_names[resource],
                "--route-parameters",
                f"project={target.project}",
                f"repositoryId={target.repository}",
                f"pullRequestId={target.pull_request_id}",
                "--api-version",
                "7.1",
            ]
        proc = run_provider_cli(
            "az",
            args,
            timeout=_TIMEOUT_SECS,
            credentials=credentials,
        )
        if proc.returncode != 0:
            error = (proc.stderr or "").lower()
            if "azure-devops extension" in error or "az extension add" in error:
                raise SetupError("Azure DevOps extension is unavailable")
            raise PullRequestProviderError(classify_provider_error_text(error))
        raw = proc.stdout or ""
        if len(raw.encode("utf-8")) > _MAX_OUTPUT_BYTES:
            raise ValueError("Azure DevOps response exceeds the monitor bound")
        return json.loads(raw)


def _facts(
    target: AzureDevOpsPullRequestTarget,
    pr: Mapping[str, Any],
    statuses: list[object],
    threads: list[object],
    policies: list[object],
    *,
    current_iteration: int,
    statuses_complete: bool,
    threads_complete: bool,
    policies_complete: bool,
) -> PullRequestFacts:
    repository = _object(pr["repository"])
    project = _object(repository["project"])
    if (
        str(repository["name"]).casefold() != target.repository.casefold()
        or str(project["name"]).casefold() != target.project.casefold()
    ):
        raise ValueError("Azure DevOps response identity does not match the target")
    raw_state = str(pr["status"]).lower()
    state = _CANONICAL_STATUSES.get(raw_state, "unknown")
    raw_merge = str(pr.get("mergeStatus", "")).lower()
    if raw_merge == "succeeded":
        mergeability = "mergeable"
    elif raw_merge == "conflicts":
        mergeability = "conflicting"
    elif raw_merge == "failure":
        mergeability = "blocked"
    else:
        mergeability = "pending"
    checks: list[PullRequestCheck] = []
    # Fold first, then bound: cutting the history first could drop a newer post
    # while keeping the one it replaced.
    latest_statuses = _latest_statuses(statuses, current_iteration)
    for index, item in latest_statuses[:_MAX_EVIDENCE_ITEMS]:
        # The context names the check; each post of it gets a new ``id``.
        raw_identity = _status_context_key(item) or item.get("id") or index
        identity = opaque_provider_check_identity("status", raw_identity)
        # A post for an older iteration says nothing about the current head: its
        # check has yet to report.
        superseded = _is_superseded(item, current_iteration)
        state_now = "pending" if superseded else _status_state(item.get("state"))
        checks.append(PullRequestCheck(identity, state_now))
    for index, raw in enumerate(policies[:_MAX_EVIDENCE_ITEMS]):
        item = _object(raw)
        configuration = item.get("configuration")
        policy_raw_identity: object = index
        if isinstance(configuration, Mapping):
            policy_raw_identity = configuration.get("id") or index
        identity = opaque_provider_check_identity("policy", policy_raw_identity)
        checks.append(PullRequestCheck(identity, _status_state(item.get("status"))))
    reviewers = pr.get("reviewers", [])
    if not isinstance(reviewers, list):
        raise ValueError("Azure DevOps reviewers are malformed")
    reviewer_records = [item for item in reviewers if isinstance(item, Mapping)]
    votes = [item.get("vote") for item in reviewer_records]
    required_votes = [item.get("vote") for item in reviewer_records if item.get("isRequired")]
    if any(isinstance(vote, int) and vote < 0 for vote in votes):
        review_decision = "changes_requested"
    elif required_votes and all(isinstance(vote, int) and vote > 0 for vote in required_votes):
        review_decision = "approved"
    elif required_votes:
        review_decision = "review_required"
    elif any(isinstance(vote, int) and vote > 0 for vote in votes):
        review_decision = "approved"
    else:
        review_decision = "none"
    # Azure writes a thread of its own for each push, vote and reviewer change, so
    # a long pull request has far more of those than review threads. They are
    # never unresolved and carry no review prose: the bound counts review threads.
    review_threads = [raw for raw in threads if not _is_system_thread(raw)]
    # A thread whose comments were all deleted (``isDeleted``) keeps its status,
    # but the page does not show it and nobody can resolve it.
    unresolved = sum(
        1
        for thread in map(_object, review_threads[:_MAX_EVIDENCE_ITEMS])
        if str(thread.get("status", "")).lower() in _UNRESOLVED_STATUSES
        and thread.get("isDeleted") is not True
    )
    raw_commit = pr.get("lastMergeSourceCommit")
    commit = {} if raw_commit is None else _object(raw_commit)
    review_threads_complete = threads_complete and len(review_threads) <= _MAX_EVIDENCE_ITEMS
    return PullRequestFacts(
        kind="azure_devops_pull_request",
        target=target.identity,
        state=state,
        draft=bool(pr.get("isDraft", False)),
        head_revision=str(commit.get("commitId", "")),
        mergeability=mergeability,
        review_decision=review_decision,
        checks=tuple(checks),
        unresolved_review_threads=unresolved,
        review_threads_complete=review_threads_complete,
        checks_complete=(
            statuses_complete
            and policies_complete
            and len(latest_statuses) <= _MAX_EVIDENCE_ITEMS
            and len(policies) <= _MAX_EVIDENCE_ITEMS
        ),
        pr_comment_body_digest=_comment_body_digest(threads, review_threads_complete),
    )


def _is_system_thread(raw: object) -> bool:
    """True for a thread Azure wrote for its own event: only ``system`` comments.

    Its status, if it has one, is not an unresolved one, so dropping it changes
    neither the unresolved count nor the digest, which skips ``system`` comments.
    """
    if not isinstance(raw, Mapping):
        return False
    comments = raw.get("comments")
    return (
        str(raw.get("status", "")).lower() not in _UNRESOLVED_STATUSES
        and isinstance(comments, list)
        and bool(comments)
        and all(
            isinstance(comment, Mapping)
            and str(comment.get("commentType", "")).lower() == _SYSTEM_COMMENT_TYPE
            for comment in comments
        )
    )


def _comment_body_digest(threads: list[object], threads_complete: bool) -> str:
    """Digest the author-written comment bodies carried inside the PR threads.

    Azure DevOps nests comments in threads, and the adapter already fetched every
    thread for the unresolved-count, so the bodies are read from that same list
    rather than through a second request that could observe a different head.

    Fails closed to "" -- which emits no ``review_comment_bodies`` condition and
    so no wake -- whenever the evidence is not trustworthy: the thread read was
    incomplete, the comment count passed the bound, or any thread or comment was
    malformed. A ``system``-type comment (Azure's own lifecycle narration) is
    skipped, as is an empty body, so neither moves the digest.

    The digest is over BODIES, not timestamps, so a verdict comment edited in
    place -- same id, same ``publishedDate`` -- still flips it, which is the whole
    point of a body digest over a count.
    """
    if not threads_complete:
        return ""
    fingerprints: list[str] = []
    for raw_thread in threads:
        thread = _object(raw_thread)
        comments = thread.get("comments", [])
        if not isinstance(comments, list):
            return ""
        for raw_comment in comments:
            comment = _object(raw_comment)
            if str(comment.get("commentType", "")).lower() == _SYSTEM_COMMENT_TYPE:
                continue
            body = comment.get("content")
            if body is None or body == "":
                continue
            if not isinstance(body, str):
                return ""
            fingerprints.append(comment_body_fingerprint(body))
            if len(fingerprints) > _MAX_EVIDENCE_COMMENTS:
                return ""
    return comment_body_digest(fingerprints)


def _status_context_key(item: Mapping[str, Any]) -> tuple[str, str | None, str] | None:
    """The check a status posts to: its context's genre and name, or None.

    The fold and a named status's check identity both key on this tuple. It is
    hashed as ``str()``, which quotes each part, so a ``/`` inside a part or a
    missing genre cannot make two contexts read as one.
    """
    context = item.get("context")
    context = context if isinstance(context, Mapping) else {}
    name = context.get("name")
    if not name:
        return None
    genre = context.get("genre")
    return ("context", None if genre is None else str(genre), str(name))


def _status_iteration(item: Mapping[str, Any]) -> int:
    """The iteration a status was posted for, or 0 when it names none.

    A status that names no iteration is about the pull request as a whole.
    """
    iteration = item.get("iterationId")
    return iteration if isinstance(iteration, int) else 0


def _is_superseded(item: Mapping[str, Any], current_iteration: int) -> bool:
    """True for a status posted for an iteration older than the current one."""
    return 0 < _status_iteration(item) < current_iteration


def _latest_statuses(
    statuses: list[object], current_iteration: int
) -> list[tuple[int, Mapping[str, Any]]]:
    """The newest status per context, in first-seen order.

    A post for an older iteration ranks below every post that applies to the current
    head (one for the current iteration, or one that names none): an old build that
    finishes late does not replace either.

    Azure DevOps lists every status ever posted to the pull request, across
    iterations, and each post has its own ``id``. Counting them all left a
    superseded ``failed`` or ``pending`` post in the verdict after the same
    check posted ``succeeded``. A status with no context name stands alone, as
    before.
    """

    def _rank(item: Mapping[str, Any]) -> tuple[bool, int]:
        # Status ids grow with each post on a pull request, so the highest id is
        # the newest, whether or not a post names its iteration.
        status_id = item.get("id")
        applies = not _is_superseded(item, current_iteration)
        return applies, status_id if isinstance(status_id, int) else 0

    latest: dict[object, tuple[int, Mapping[str, Any]]] = {}
    for index, raw in enumerate(statuses):
        item = _object(raw)
        key: object = _status_context_key(item) or ("index", index)
        held = latest.get(key)
        if held is None:
            latest[key] = (index, item)
        elif _rank(item) >= _rank(held[1]):
            latest[key] = (held[0], item)
    return list(latest.values())


def _status_state(value: object) -> str:
    status = str(value or "").lower()
    if status in {"succeeded", "approved", "notapplicable"}:
        return "passed"
    if status in {"failed", "error", "rejected", "broken", "canceled"}:
        return "failed"
    if status in {"pending", "queued", "running", "notset"}:
        return "pending"
    return "unknown"


def _object(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("provider response must be an object")
    return value


def _values(value: object) -> tuple[list[object], bool]:
    if isinstance(value, list):
        return value, True
    payload = _object(value)
    raw = payload.get("value")
    if not isinstance(raw, list):
        raise ValueError("provider response values must be a list")
    continuation = payload.get("continuationToken", payload.get("continuation_token"))
    return raw, not bool(continuation)
