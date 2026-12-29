"""GitLab merge-request readiness provider for structured monitors."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.github_runner import SetupError, gitlab_ambient_token_allowed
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
    GitLabHostNotAllowed,
    GitLabMergeRequestTarget,
    parse_gitlab_merge_request_target,
)

_TIMEOUT_SECS = 30.0
_MAX_OUTPUT_BYTES = 1024 * 1024
_PAGE_SIZE = 100
_MAX_PROVIDER_ITEMS = _PAGE_SIZE * 2
# The notes read gets its own, larger page budget, matching the GitHub and Bitbucket
# comment reads (10 pages). GitLab writes a system note for every push, approval and
# label change, so a long-running MR passes two 100-item pages with few real
# comments; on that budget its digest would stay empty (fail-closed) for good.
_COMMENT_MAX_PAGES = 10
_MAX_COMMENT_ITEMS = _PAGE_SIZE * _COMMENT_MAX_PAGES
# The discussions read lists those same system notes, one discussion each, oldest
# first, so it gets the notes' budget: on two pages a long MR would read incomplete
# for good (never ready), with its newest review threads left unread.
_DISCUSSION_MAX_PAGES = _COMMENT_MAX_PAGES
_MAX_DISCUSSION_ITEMS = _PAGE_SIZE * _DISCUSSION_MAX_PAGES
# The fetch resource for one commit, by sha: ``commit:<sha>``.
_COMMIT_RESOURCE_PREFIX = "commit:"
_CANONICAL_STATES = {"opened": "open", "merged": "merged", "closed": "closed"}
# Terminal means "no supplemental read can change the verdict", which is every
# mapped state except the open one. Deriving it keeps the two from drifting.
_TERMINAL_STATES = frozenset(
    raw for raw, canonical in _CANONICAL_STATES.items() if canonical != "open"
)

GitLabFetch = Callable[[GitLabMergeRequestTarget, str], object]


@dataclass(frozen=True)
class _Collection:
    items: list[object]
    complete: bool


class GitLabMergeRequestProvider:
    """Read GitLab.com or allowlisted self-managed merge requests through glab."""

    def __init__(
        self,
        *,
        gitlab_hosts: Sequence[str] | None = None,
        fetch: GitLabFetch | None = None,
    ) -> None:
        self._configured_hosts = tuple(gitlab_hosts) if gitlab_hosts is not None else None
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
            target = parse_gitlab_merge_request_target(
                raw_target,
                gitlab_hosts=self._gitlab_hosts(),
            )
            if self._fetch is None and not use_owner_credentials:
                audit_provider_cli_denied("glab")
                return provider_error_result(
                    ProviderErrorKind.AUTHORIZATION,
                    "provider_authorization",
                )

            def fetch(resource: str) -> object:
                if self._fetch is not None:
                    return self._fetch(target, resource)
                return self._fetch_with_glab(target, resource)

            mr = _object(fetch("merge_request"))
            if str(mr.get("state", "")).lower() in _TERMINAL_STATES:
                pipelines: list[object] = []
                merged_results_sha: str | None = None
                discussions: list[object] = []
                discussions_complete = True
                notes: list[object] = []
                notes_complete = True
            else:
                head_pipeline = mr.get("head_pipeline")
                pipelines = [] if head_pipeline is None else [_object(head_pipeline)]
                merged_results_sha = _merged_results_pipeline_sha(target, mr, pipelines, fetch)
                discussions, discussions_complete = _collection(fetch("discussions"))
                notes, notes_complete = _read_comments(fetch)
            facts = _facts(
                target,
                mr,
                pipelines,
                discussions,
                notes,
                discussions_complete=discussions_complete,
                notes_complete=notes_complete,
                merged_results_sha=merged_results_sha,
            )
            raw_state = str(mr.get("state", "")).lower()
            ended_at = provider_timestamp(
                mr.get("merged_at") if raw_state == "merged" else mr.get("closed_at")
            )
        except PullRequestProviderError as exc:
            return provider_failure_result(exc)
        except PermissionError:
            return provider_error_result(
                ProviderErrorKind.AUTHENTICATION,
                "provider_authentication",
            )
        except GitLabHostNotAllowed:
            audit_provider_cli_denied("glab", reason="host_not_allowlisted")
            return provider_error_result(
                ProviderErrorKind.AUTHORIZATION,
                "provider_authorization",
            )
        except SetupError:
            return provider_error_result(ProviderErrorKind.SETUP, "provider_setup")
        except subprocess.TimeoutExpired:
            return provider_error_result(ProviderErrorKind.TRANSIENT, "provider_transient")
        except FileNotFoundError:
            return provider_error_result(ProviderErrorKind.SETUP, "provider_setup")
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

    def _gitlab_hosts(self) -> tuple[str, ...]:
        if self._configured_hosts is not None:
            return self._configured_hosts
        return tuple(KiroCrewConfig.load().dashboard.gitlab_hosts)

    @staticmethod
    def _fetch_with_glab(
        target: GitLabMergeRequestTarget,
        resource: str,
    ) -> object:
        project = quote(target.project_path, safe="")
        root = f"projects/{project}/merge_requests/{target.iid}"
        if resource == "merge_request":
            return GitLabMergeRequestProvider._get_glab_page(target, root)
        if resource.startswith(_COMMIT_RESOURCE_PREFIX):
            sha = quote(resource[len(_COMMIT_RESOURCE_PREFIX) :], safe="")
            return GitLabMergeRequestProvider._get_glab_page(
                target, f"projects/{project}/repository/commits/{sha}"
            )
        if resource == "discussions":
            collection = f"{root}/discussions"
        elif resource == "comments":
            # MR notes are the surface a review bot's verdict comment lives on,
            # the GitLab analogue of GitHub's PR-level issue comments. Same page
            # size as discussions, with the comment reads' page budget.
            return GitLabMergeRequestProvider._fetch_collection_pages(
                target, f"{root}/notes", max_pages=_COMMENT_MAX_PAGES
            )
        else:
            raise ValueError("unsupported GitLab monitor resource")
        return GitLabMergeRequestProvider._fetch_collection_pages(
            target, collection, max_pages=_DISCUSSION_MAX_PAGES
        )

    @staticmethod
    def _fetch_collection_pages(
        target: GitLabMergeRequestTarget,
        collection: str,
        *,
        max_pages: int,
    ) -> _Collection:
        """Walk one list endpoint under the shared page size and *max_pages*.

        A short page ends the walk complete. After *max_pages* full pages one more
        page is read only to learn whether anything is left; its items are never
        retained, so the retained set is bounded at ``max_pages * _PAGE_SIZE``
        whatever the collection's true size (each page also capped at
        ``_MAX_OUTPUT_BYTES``). One walk for discussions and notes alike keeps their
        paging from drifting apart; only the budget differs.
        """

        def page(number: int) -> list[object]:
            separator = "&" if "?" in collection else "?"
            return _list(
                GitLabMergeRequestProvider._get_glab_page(
                    target,
                    f"{collection}{separator}per_page={_PAGE_SIZE}&page={number}",
                )
            )

        kept: list[object] = []
        for number in range(1, max_pages + 1):
            items = page(number)
            kept.extend(items)
            if len(items) < _PAGE_SIZE:
                return _Collection(kept, True)
        return _Collection(kept, not page(max_pages + 1))

    @staticmethod
    def _get_glab_page(target: GitLabMergeRequestTarget, endpoint: str) -> object:
        return read_gitlab_api(target.host, endpoint)


def read_gitlab_api(host: str, endpoint: str) -> object:
    """One GET of GitLab's API through ``glab`` and the sign-in it already has.

    The caller has checked *host* against ``dashboard.gitlab_hosts``. Shared by the
    merge-request monitor and the GitLab watch source.
    """
    # The host goes in the environment: ``--hostname`` refuses one with a port.
    pinned = {"GITLAB_HOST": host}
    if not gitlab_ambient_token_allowed(host):
        pinned["GITLAB_TOKEN"] = ""
    proc = run_provider_cli("glab", ["api", endpoint], timeout=_TIMEOUT_SECS, credentials=pinned)
    if proc.returncode != 0:
        error = (proc.stderr or "").lower()
        raise PullRequestProviderError(classify_provider_error_text(error))
    raw = proc.stdout or ""
    if len(raw.encode("utf-8")) > _MAX_OUTPUT_BYTES:
        raise ValueError("GitLab response exceeds the monitor bound")
    return json.loads(raw)


def _facts(
    target: GitLabMergeRequestTarget,
    mr: Mapping[str, Any],
    pipelines: list[object],
    discussions: list[object],
    notes: list[object],
    *,
    discussions_complete: bool = True,
    notes_complete: bool = True,
    merged_results_sha: str | None = None,
) -> PullRequestFacts:
    raw_state = str(mr["state"]).lower()
    state = _CANONICAL_STATES.get(raw_state, "unknown")
    detailed_merge_status = str(mr.get("detailed_merge_status") or "").lower()
    legacy_merge_status = str(mr.get("merge_status") or "").lower()
    merge_status = detailed_merge_status or legacy_merge_status
    if detailed_merge_status == "mergeable":
        mergeability = "mergeable"
    elif mr.get("has_conflicts") is True or merge_status in {
        "conflict",
        "conflicts",
        "cannot_be_merged",
    }:
        # ``detailed_merge_status`` names one blocker, and GitLab lists the
        # approval, pipeline and discussion checks before the conflict check, so a
        # conflicting MR that also lacks approval reads ``not_approved``.
        # ``has_conflicts`` still says it conflicts.
        mergeability = "conflicting"
    elif merge_status == "need_rebase":
        mergeability = "behind"
    else:
        mergeability = "pending"
    checks: list[PullRequestCheck] = []
    current_head_pipeline = False
    for item in pipelines[:_MAX_PROVIDER_ITEMS]:
        pipeline = _object(item)
        pipeline_sha = pipeline.get("sha")
        if (
            isinstance(pipeline_sha, str)
            and pipeline_sha
            and pipeline_sha != mr.get("sha")
            and pipeline_sha != merged_results_sha
        ):
            continue
        current_head_pipeline = True
        status = str(pipeline.get("status", "")).lower()
        if status in {"failed", "canceled"}:
            normalized = "failed"
        elif status in {"success", "skipped"}:
            normalized = "passed"
        elif status in {
            "running",
            "pending",
            "created",
            "preparing",
            "waiting_for_resource",
            "manual",
        }:
            normalized = "pending"
        else:
            normalized = "unknown"
        identity = opaque_provider_check_identity("pipeline", "current_head")
        checks.append(PullRequestCheck(identity, normalized))
        break
    if not current_head_pipeline:
        checks.append(
            PullRequestCheck(
                opaque_provider_check_identity("pipeline", "current_head"),
                "unknown",
            )
        )
    approved_by = mr.get("approved_by")
    if merge_status == "requested_changes":
        review_decision = "changes_requested"
    elif merge_status == "not_approved":
        review_decision = "review_required"
    elif isinstance(approved_by, list) and approved_by:
        review_decision = "approved"
    else:
        review_decision = "none"
    unresolved = 0
    for discussion_raw in discussions[:_MAX_DISCUSSION_ITEMS]:
        discussion = _object(discussion_raw)
        discussion_notes = _list(discussion.get("notes", []))
        if any(
            _object(note_raw).get("resolvable") is True
            and _object(note_raw).get("resolved") is not True
            for note_raw in discussion_notes
        ):
            unresolved += 1
    return PullRequestFacts(
        kind="gitlab_merge_request",
        target=target.identity,
        state=state,
        draft=bool(mr.get("draft", mr.get("work_in_progress", False))),
        head_revision=str(mr.get("sha") or ""),
        mergeability=mergeability,
        review_decision=review_decision,
        checks=tuple(checks),
        unresolved_review_threads=unresolved,
        review_threads_complete=discussions_complete,
        checks_complete=current_head_pipeline,
        pr_comment_body_digest=_comment_body_digest(notes, notes_complete),
    )


def _comment_body_digest(notes: list[object], notes_complete: bool) -> str:
    """Digest the MR's human note bodies, or "" when the read was incomplete.

    MR notes are GitLab's PR-level comments -- the surface a review bot rewrites
    its verdict on in place, with ``created_at`` frozen, so only a digest over
    the bodies sees that change. Mirrors the GitHub adapter: each body is reduced
    to a fixed-width fingerprint at the point of retention through the shared
    helper, and the aggregate digest is built the same way, so the two providers'
    digests cannot drift.

    Inline review notes are EXCLUDED too: a ``DiffNote`` (or any note carrying a
    ``position``) is a comment on a diff line, the GitLab analogue of a GitHub
    review-thread comment, which the GitHub adapter never digests. Those threads
    reach the watch only as the unresolved-thread count, so an inline reply does
    not wake on GitLab when it would not on GitHub.

    ``system: true`` notes are EXCLUDED. GitLab emits a system note for its own
    activity -- "approved this merge request", "added N commits", "changed the
    description", label and milestone edits -- none of which is a review remark a
    human or bot wrote, and all of which move on routine churn a comment-body
    wake must not fire on. The resolvable review remarks that carry a verdict are
    user notes (``system: false``), so dropping system notes keeps exactly the
    bodies this wake exists for.

    Fail-closed: an incomplete read yields "" so no condition is emitted and a
    page that keeps failing cannot wake the owner forever. A malformed note is
    treated as an incomplete read for the same reason, mirroring the GitHub page
    reader that marks a page incomplete on a malformed comment.
    """
    if not notes_complete:
        return ""
    fingerprints: list[str] = []
    for note_raw in notes[:_MAX_COMMENT_ITEMS]:
        if not isinstance(note_raw, Mapping):
            return ""
        if note_raw.get("system") is True:
            continue
        if note_raw.get("type") == "DiffNote" or note_raw.get("position") is not None:
            continue
        body = note_raw.get("body")
        if not isinstance(body, str):
            return ""
        if not body:
            continue
        fingerprints.append(comment_body_fingerprint(body))
    return comment_body_digest(fingerprints)


# Every failure class a supplemental read can raise, for the reads that fail closed
# instead of failing the probe: the notes read (``_read_comments``) and the merge
# commit read (``_merged_results_pipeline_sha``).
_SUPPLEMENTAL_READ_ERRORS = (
    PullRequestProviderError,
    # The CLI runner raises this for per-call faults too (pipes that do not
    # close, non-UTF-8 output); left to the probe it is a SETUP error, which
    # stops the whole watch over a read that can instead fail closed.
    SetupError,
    subprocess.TimeoutExpired,
    OSError,
    KeyError,
    TypeError,
    ValueError,
)


def _read_comments(fetch: Callable[[str], object]) -> tuple[list[object], bool]:
    """Read the MR notes, isolating any failure to the comment digest alone.

    A failed, timed-out or malformed comment read must NOT fail the whole probe:
    the comment-body digest is a per-condition wake signal with no bearing on
    review-readiness, so a refused read drops the digest and nothing else. This
    mirrors the GitHub adapter, where a comment-read failure yields "" and never a
    provider error. Every failure class ``_get_glab_page`` or ``_collection`` can
    raise is caught here and reported as an INCOMPLETE read, which ``_facts`` turns
    into an empty digest (fail-closed), so a page that keeps failing cannot wake
    the owner forever.
    """
    try:
        return _collection(fetch("comments"))
    except _SUPPLEMENTAL_READ_ERRORS:
        return [], False


def _merged_results_pipeline_sha(
    target: GitLabMergeRequestTarget,
    mr: Mapping[str, Any],
    pipelines: list[object],
    fetch: Callable[[str], object],
) -> str | None:
    """The head pipeline's sha when it is a merged results pipeline of the current head.

    A merged results pipeline runs on a temporary commit that merges the MR's source
    head into its target branch, on this MR's merge ref, so its ``sha`` is never
    ``mr["sha"]``. The ref alone is no tie to the CURRENT head: every merged results
    pipeline of the MR has it, the one for the previous push included, and the MR
    API's pipeline carries no source sha. So one commit read checks that the merge
    commit's ``parent_ids`` hold the MR's sha. That read is made only for a
    pipeline on this MR's merge ref whose sha differs from the MR's.

    Fail-closed like the notes read: a failed, oversized or malformed commit read
    returns None, so the pipeline stays incomplete check evidence and never counts.
    """
    head_sha = mr.get("sha")
    if not pipelines or not isinstance(head_sha, str) or not head_sha:
        return None
    pipeline = _object(pipelines[0])
    pipeline_sha = pipeline.get("sha")
    if not isinstance(pipeline_sha, str) or not pipeline_sha or pipeline_sha == head_sha:
        return None
    if pipeline.get("ref") != f"refs/merge-requests/{target.iid}/merge":
        return None
    try:
        commit = _object(fetch(f"{_COMMIT_RESOURCE_PREFIX}{pipeline_sha}"))
    except _SUPPLEMENTAL_READ_ERRORS:
        return None
    parent_ids = commit.get("parent_ids")
    # shortcut: the tie needs the MR's sha as a direct parent of the merge commit, as
    # GitLab's docs describe it; a merge ref built any other way stays uncounted
    # (incomplete check evidence). Upgrade if a live capture shows such a ref.
    if isinstance(parent_ids, list) and head_sha in parent_ids:
        return pipeline_sha
    return None


def _object(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("provider response must be an object")
    return value


def _list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("provider response must be a list")
    return value


def _collection(value: object) -> tuple[list[object], bool]:
    if isinstance(value, _Collection):
        return value.items, value.complete
    return _list(value), True
