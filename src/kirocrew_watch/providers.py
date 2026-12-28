"""The reads behind ``kirocrew-watch``: today's monitor providers, under today's rules.

One provider per kind, the same classes the monitor controller builds
(``monitoring.controller.MonitorController``), so there is no second copy of any
of them. The owner-credential rule is the controller's own for a watch an agent
arms (``_channel_owner_credentials``): a GitHub or GitLab watch runs the user's
``gh`` or ``glab``, an Azure DevOps watch is refused as ``authorization`` (it
never runs ``az``), and a Bitbucket watch reads without the user's saved
credentials, so only a public pull request answers. A workflow run is
read with ``gh`` under the GitHub pull request's rule. The dashboard's per-watch
owner grant (``autonudge_provider_trust``) is keyed on a monitor loop, which this
server has none of, so it never applies here. Which chats may reach this server at
all is the gateway's question, asked before each request it sends
(``dashboard.mcp_owned_watch``); the server keeps no credential of its own.

Reads are shared. A whole read of a subject (no provider error, in its lifecycle or in a
checks or review read beside it) is reused by any other poll of the same subject under
the same credential rule while it is younger than that poll's own ``interval_secs``, and
a poll joins a read of that subject already running. A new or reset subscription always
gets a read started for it. Each read runs in a task of its own, so a cancelled poll ends
no read and no other poll's answer. So two chats watching one pull request cost one read
per interval, not two. A GitHub rate limit, in any part of a read, opens a cooldown window
in this process (:data:`RATE_LIMIT_FIRST_SECS`, doubling per window to
:data:`RATE_LIMIT_MAX_SECS`, reset by a whole read): a read checks it when it gets a
worker, no GitHub read runs while it lasts, and each poll is answered ``rate_limited``
with ``retryAfterMs``, so a subscriber waits it out.
"""

from __future__ import annotations

import asyncio
import functools
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor

from kiro_crew.monitoring.azure_devops_pull_request import AzureDevOpsPullRequestProvider
from kiro_crew.monitoring.bitbucket_pull_request import BitbucketPullRequestProvider
from kiro_crew.monitoring.controller import _channel_owner_credentials
from kiro_crew.monitoring.github_provider_errors import shared_cooldown
from kiro_crew.monitoring.github_pull_request import GitHubPullRequestProvider
from kiro_crew.monitoring.github_workflow_run import GitHubWorkflowRunProvider
from kiro_crew.monitoring.gitlab_merge_request import GitLabMergeRequestProvider
from kiro_crew.monitoring.models import (
    MAX_MONITOR_PROVIDER_CONCURRENCY,
    MonitorObservationStatus,
    MonitorProbeProvider,
    MonitorProbeResult,
    ProviderErrorKind,
)
from kiro_crew.monitoring.pull_request import provider_error_result
from kiro_crew.monitoring.registry import (
    AZURE_DEVOPS_PULL_REQUEST,
    BITBUCKET_PULL_REQUEST,
    GITHUB_PULL_REQUEST,
    GITHUB_WORKFLOW_RUN,
    GITLAB_MERGE_REQUEST,
)

#: The kinds whose reads share GitHub's process-wide cooldown.
_GITHUB_KINDS = frozenset({GITHUB_PULL_REQUEST, GITHUB_WORKFLOW_RUN})
#: The first wait after GitHub refuses a read for its rate limit, and the longest.
RATE_LIMIT_FIRST_SECS = 60.0
RATE_LIMIT_MAX_SECS = 900.0
#: How many subjects' last reads are kept for sharing.
SHARED_READS_MAX = 512

_Key = tuple[str, str, bool]


def _key(kind: str, subject: str, credentials: bool) -> _Key:
    """The shared-read key of *subject*, spelled as asked: the provider's facts carry the
    owner and repository as written, so two spellings are two reads."""
    return (kind, subject, credentials)


def _rate_limited(result: MonitorProbeResult | None) -> bool:
    """Whether GitHub refused any part of *result* for its rate limit: the lifecycle read
    or a checks or review read beside it."""
    observation = getattr(result, "observation", None)
    if observation is None:
        return False
    return (
        observation.status is MonitorObservationStatus.PROVIDER_ERROR
        and observation.provider_error is ProviderErrorKind.RATE_LIMITED
    ) or observation.supplemental_provider_error is ProviderErrorKind.RATE_LIMITED


def _usable(result: object) -> bool:
    """Whether *result* is a whole read worth sharing: a result with no provider error,
    in its lifecycle or in a read beside it. A partial read is never shared."""
    observation = getattr(result, "observation", None)
    return (
        isinstance(result, MonitorProbeResult)
        and observation is not None
        and observation.status is not MonitorObservationStatus.PROVIDER_ERROR
        and observation.supplemental_provider_error is None
    )


class ProviderProbe:
    """Reads one kind's subjects in a worker thread, at most
    :data:`MAX_MONITOR_PROVIDER_CONCURRENCY` reads at a time, as the controller does.

    The bound is the executor's own worker count, and a semaphore of the same size taken
    by the task that owns a read: no poll can cancel that task, so a worker is busy only
    while its read runs.
    """

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._providers: dict[str, MonitorProbeProvider] = {
            GITHUB_PULL_REQUEST: GitHubPullRequestProvider(),
            GITLAB_MERGE_REQUEST: GitLabMergeRequestProvider(),
            AZURE_DEVOPS_PULL_REQUEST: AzureDevOpsPullRequestProvider(),
            BITBUCKET_PULL_REQUEST: BitbucketPullRequestProvider(),
        }
        self._runs = GitHubWorkflowRunProvider()
        self._pool = ThreadPoolExecutor(
            max_workers=MAX_MONITOR_PROVIDER_CONCURRENCY, thread_name_prefix="kirocrew-watch"
        )
        #: Taken by a read before its last cooldown check, so a read queued behind a full
        #: pool checks the cooldown when it can run, not when it was asked for.
        self._capacity = asyncio.Semaphore(MAX_MONITOR_PROVIDER_CONCURRENCY)
        self._clock = clock
        #: Last whole read per (kind, subject, owner credentials), oldest first.
        self._reads: OrderedDict[_Key, tuple[float, MonitorProbeResult]] = OrderedDict()
        #: Reads running now, so a later poll of the same subject waits on the first.
        self._running: dict[_Key, asyncio.Future[MonitorProbeResult]] = {}
        #: The tasks that own the running reads; no caller can end one.
        self._owners: set[asyncio.Task[None]] = set()
        #: GitHub's rate limit as this process saw it: no read before ``_github_until``.
        #: ``_window_opened`` is when that window opened; a refusal from a read started
        #: before it belongs to the window already open and moves nothing.
        self._github_until = 0.0
        self._window_opened = float("-inf")
        self._github_wait = RATE_LIMIT_FIRST_SECS

    async def __call__(
        self, kind: str, subjects: Sequence[str], fresh_secs: float = 0.0
    ) -> Mapping[str, MonitorProbeResult]:
        """One result per subject. With *fresh_secs* above 0, a whole read younger than it,
        or one running now, answers; with 0 (a new or reset subscription) only a read
        started for this call does."""
        if kind == GITHUB_WORKFLOW_RUN:
            if not _channel_owner_credentials(GITHUB_PULL_REQUEST):
                refused = provider_error_result(
                    ProviderErrorKind.AUTHORIZATION, "provider_authorization"
                )
                return {subject: refused for subject in subjects}
            credentials = True
            read: Callable[[tuple[str, ...]], Mapping[str, MonitorProbeResult]] = self._runs.probe
        else:
            provider = self._providers.get(kind)
            if provider is None:
                unsupported = provider_error_result(ProviderErrorKind.SETUP, "provider_unsupported")
                return {subject: unsupported for subject in subjects}
            credentials = _channel_owner_credentials(kind)
            read = functools.partial(provider.probe, use_owner_credentials=credentials)
        return await self._shared(
            kind, tuple(dict.fromkeys(subjects)), credentials, read, fresh_secs
        )

    async def _shared(
        self,
        kind: str,
        subjects: tuple[str, ...],
        credentials: bool,
        read: Callable[[tuple[str, ...]], Mapping[str, MonitorProbeResult]],
        fresh_secs: float,
    ) -> dict[str, MonitorProbeResult]:
        now = self._clock()
        out: dict[str, MonitorProbeResult] = {}
        waits: dict[str, asyncio.Future[MonitorProbeResult]] = {}
        missing: list[str] = []
        for subject in subjects:
            key = _key(kind, subject, credentials)
            kept = self._reads.get(key)
            if fresh_secs > 0 and kept is not None and now - kept[0] < fresh_secs:
                out[subject] = kept[1]
            elif fresh_secs > 0 and key in self._running:
                waits[subject] = self._running[key]
            else:
                missing.append(subject)
        if missing:
            waits.update(self._start_read(kind, tuple(missing), credentials, read))
        for subject, future in waits.items():
            # Shielded: a caller cancelled here leaves the read and its other waiters be.
            out[subject] = await asyncio.shield(future)
        return out

    def _start_read(
        self,
        kind: str,
        subjects: tuple[str, ...],
        credentials: bool,
        read: Callable[[tuple[str, ...]], Mapping[str, MonitorProbeResult]],
    ) -> dict[str, asyncio.Future[MonitorProbeResult]]:
        """Start one read of *subjects* in a task of its own, which publishes each result
        to its future. The newest read of a subject is the one later polls join; an older
        one still answers the polls already waiting on it."""
        loop = asyncio.get_running_loop()
        futures = {subject: loop.create_future() for subject in subjects}
        for subject, future in futures.items():
            self._running[_key(kind, subject, credentials)] = future
        task = asyncio.ensure_future(self._own_read(kind, credentials, read, futures))
        self._owners.add(task)
        task.add_done_callback(self._owners.discard)
        return futures

    async def _own_read(
        self,
        kind: str,
        credentials: bool,
        read: Callable[[tuple[str, ...]], Mapping[str, MonitorProbeResult]],
        futures: dict[str, asyncio.Future[MonitorProbeResult]],
    ) -> None:
        subjects = tuple(futures)
        answered: Mapping[str, MonitorProbeResult] = {}
        started: float | None = None
        try:
            async with self._capacity:
                if kind in _GITHUB_KINDS and self._github_until > self._clock():
                    limited = provider_error_result(ProviderErrorKind.RATE_LIMITED, "rate_limited")
                    answered = {subject: limited for subject in subjects}
                else:
                    started = self._clock()
                    loop = asyncio.get_running_loop()
                    answered = await loop.run_in_executor(self._pool, read, subjects)
        finally:
            self._publish(kind, credentials, futures, answered, started)

    def _publish(
        self,
        kind: str,
        credentials: bool,
        futures: dict[str, asyncio.Future[MonitorProbeResult]],
        answered: object,
        started: float | None,
    ) -> None:
        now = self._clock()
        limited = False
        whole = False
        for subject, future in futures.items():
            key = _key(kind, subject, credentials)
            if self._running.get(key) is future:
                del self._running[key]
            result = answered.get(subject) if isinstance(answered, Mapping) else None
            if not isinstance(result, MonitorProbeResult):
                result = provider_error_result(ProviderErrorKind.TRANSIENT, "provider_transient")
            limited = limited or _rate_limited(result)
            if _usable(result) and started is not None:
                whole = True
                self._keep(key, started, result)
            if not future.done():
                future.set_result(result)
        if kind in _GITHUB_KINDS and started is not None:
            self._note_github(started, now, limited, whole)

    def _keep(self, key: _Key, read_at: float, result: MonitorProbeResult) -> None:
        kept = self._reads.get(key)
        if kept is not None and kept[0] > read_at:
            return  # A read started later already answered.
        self._reads[key] = (read_at, result)
        self._reads.move_to_end(key)
        while len(self._reads) > SHARED_READS_MAX:
            self._reads.popitem(last=False)

    def _note_github(self, started: float, now: float, limited: bool, whole: bool) -> None:
        """Move the cooldown once per window, by reads started after the open window
        opened: a refusal opens the next window with the wait doubled, a whole read resets
        the wait. A read started before that moment belongs to the open window and moves
        nothing either way."""
        if started <= self._window_opened:
            return
        if limited:
            self._window_opened = now
            self._github_until = now + self._github_wait
            self._github_wait = min(self._github_wait * 2, RATE_LIMIT_MAX_SECS)
        elif whole:
            self._github_wait = RATE_LIMIT_FIRST_SECS

    def retry_at(self, kind: str, now: float) -> float | None:
        """When a GitHub read may run again: this process's cooldown or the shared one."""
        if kind not in _GITHUB_KINDS:
            return None
        shared = github_retry_at(kind, now)
        local = self._github_until if self._github_until > now else None
        known = [t for t in (shared, local) if t is not None]
        return max(known) if known else None


def github_retry_at(kind: str, now: float) -> float | None:
    """When GitHub's shared cooldown ends, for a GitHub kind; None otherwise.

    The cooldown is the task coordinator's, registered in the gateway process only, so
    here it reads as none; :meth:`ProviderProbe.retry_at` adds this process's own.
    """
    if kind not in _GITHUB_KINDS:
        return None
    cooldown = shared_cooldown(now)
    return cooldown.retry_at if cooldown is not None else None


def gitlab_hosts() -> tuple[str, ...]:
    """The GitLab hosts the owner allowed (``dashboard.gitlab_hosts``), read per poll so
    a change in Settings applies without a restart, as ``monitor_watch`` reads it."""
    from kiro_crew.config.loader import KiroCrewConfig

    return tuple(KiroCrewConfig.load().dashboard.gitlab_hosts)
