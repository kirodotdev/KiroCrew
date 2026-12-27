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
server has none of, so it never applies here.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Mapping, Sequence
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


class ProviderProbe:
    """Reads one kind's subjects in a worker thread, at most
    :data:`MAX_MONITOR_PROVIDER_CONCURRENCY` reads at a time, as the controller does.

    The bound is the executor's own worker count, not a semaphore: a poll cancelled
    while its read runs leaves that worker busy until the read ends, so a retry
    cannot start a fifth read beside it.
    """

    def __init__(self) -> None:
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

    async def __call__(
        self, kind: str, subjects: Sequence[str]
    ) -> Mapping[str, MonitorProbeResult]:
        loop = asyncio.get_running_loop()
        if kind == GITHUB_WORKFLOW_RUN:
            if not _channel_owner_credentials(GITHUB_PULL_REQUEST):
                refused = provider_error_result(
                    ProviderErrorKind.AUTHORIZATION, "provider_authorization"
                )
                return {subject: refused for subject in subjects}
            return await loop.run_in_executor(self._pool, self._runs.probe, tuple(subjects))
        provider = self._providers.get(kind)
        if provider is None:
            unsupported = provider_error_result(ProviderErrorKind.SETUP, "provider_unsupported")
            return {subject: unsupported for subject in subjects}
        read = functools.partial(
            provider.probe,
            tuple(subjects),
            use_owner_credentials=_channel_owner_credentials(kind),
        )
        return await loop.run_in_executor(self._pool, read)


def github_retry_at(kind: str, now: float) -> float | None:
    """When GitHub's shared cooldown ends, for a GitHub kind; None otherwise.

    shortcut: the cooldown is the task coordinator's, registered in the gateway
    process only, so here it reads as none and GitHub's own refusal is the
    rate-limit error (with no ``retryAfterMs``). Share the coordinator's schedule
    across processes when the Event service starts this server.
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
