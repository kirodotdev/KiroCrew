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

Reads are shared. A subject read for one subscription is reused by any other poll of
the same subject under the same credential rule while it is younger than that poll's
own ``interval_secs``, and two polls that ask at once wait on one read. So two chats
watching one pull request cost one read per interval, not two. A GitHub rate limit
starts a cooldown in this process (:data:`RATE_LIMIT_FIRST_SECS`, doubling to
:data:`RATE_LIMIT_MAX_SECS`, ended by a read that is not rate limited): no GitHub read
runs while it lasts, and each poll is answered ``rate_limited`` with ``retryAfterMs``,
so a subscriber waits it out.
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


def _rate_limited(result: MonitorProbeResult | None) -> bool:
    observation = getattr(result, "observation", None)
    return (
        observation is not None
        and observation.status is MonitorObservationStatus.PROVIDER_ERROR
        and observation.provider_error is ProviderErrorKind.RATE_LIMITED
    )


def _usable(result: object) -> bool:
    """Whether *result* is a read worth sharing: a result, and not a provider error."""
    observation = getattr(result, "observation", None)
    return (
        isinstance(result, MonitorProbeResult)
        and observation is not None
        and observation.status is not MonitorObservationStatus.PROVIDER_ERROR
    )


class ProviderProbe:
    """Reads one kind's subjects in a worker thread, at most
    :data:`MAX_MONITOR_PROVIDER_CONCURRENCY` reads at a time, as the controller does.

    The bound is the executor's own worker count, not a semaphore: a poll cancelled
    while its read runs leaves that worker busy until the read ends, so a retry
    cannot start a fifth read beside it.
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
        self._clock = clock
        #: Last usable read per (kind, subject, owner credentials), oldest first.
        self._reads: OrderedDict[_Key, tuple[float, MonitorProbeResult]] = OrderedDict()
        #: Reads running now, so a second poll of the same subject waits on the first.
        self._running: dict[_Key, asyncio.Future[MonitorProbeResult]] = {}
        #: GitHub's rate limit as this process saw it: no read before ``_github_until``.
        self._github_until = 0.0
        self._github_wait = RATE_LIMIT_FIRST_SECS

    async def __call__(
        self, kind: str, subjects: Sequence[str], fresh_secs: float = 0.0
    ) -> Mapping[str, MonitorProbeResult]:
        """One result per subject. A usable read younger than *fresh_secs* is reused."""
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
            key = (kind, subject, credentials)
            kept = self._reads.get(key)
            if kept is not None and now - kept[0] < fresh_secs:
                out[subject] = kept[1]
            elif key in self._running:
                waits[subject] = self._running[key]
            else:
                missing.append(subject)
        if missing:
            if kind in _GITHUB_KINDS and self._github_until > now:
                limited = provider_error_result(ProviderErrorKind.RATE_LIMITED, "rate_limited")
                out.update({subject: limited for subject in missing})
            else:
                out.update(await self._read(kind, tuple(missing), credentials, read))
        for subject, future in waits.items():
            out[subject] = await asyncio.shield(future)
        return out

    async def _read(
        self,
        kind: str,
        subjects: tuple[str, ...],
        credentials: bool,
        read: Callable[[tuple[str, ...]], Mapping[str, MonitorProbeResult]],
    ) -> dict[str, MonitorProbeResult]:
        loop = asyncio.get_running_loop()
        futures: dict[str, asyncio.Future[MonitorProbeResult]] = {}
        for subject in subjects:
            futures[subject] = loop.create_future()
            self._running[(kind, subject, credentials)] = futures[subject]
        answered: Mapping[str, MonitorProbeResult] = {}
        try:
            answered = await loop.run_in_executor(self._pool, read, subjects)
        finally:
            now = self._clock()
            limited = False
            for subject, future in futures.items():
                key = (kind, subject, credentials)
                self._running.pop(key, None)
                result = answered.get(subject) if isinstance(answered, Mapping) else None
                if not isinstance(result, MonitorProbeResult):
                    result = provider_error_result(
                        ProviderErrorKind.TRANSIENT, "provider_transient"
                    )
                limited = limited or _rate_limited(result)
                if _usable(result):
                    self._keep(key, now, result)
                if not future.done():
                    future.set_result(result)
            if kind in _GITHUB_KINDS:
                self._note_github(now, limited, bool(answered))
        return {subject: future.result() for subject, future in futures.items()}

    def _keep(self, key: _Key, now: float, result: MonitorProbeResult) -> None:
        self._reads[key] = (now, result)
        self._reads.move_to_end(key)
        while len(self._reads) > SHARED_READS_MAX:
            self._reads.popitem(last=False)

    def _note_github(self, now: float, limited: bool, answered: bool) -> None:
        if limited:
            self._github_until = now + self._github_wait
            self._github_wait = min(self._github_wait * 2, RATE_LIMIT_MAX_SECS)
        elif answered:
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
