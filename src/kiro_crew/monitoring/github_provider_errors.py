"""The GitHub monitors' shared provider-error vocabulary.

``github_pull_request`` and ``github_workflow_run`` probe the same host with
the same ``gh`` binary and token, so they read ``gh`` stderr the same way and
honour the same process-wide GitHub cooldowns. Both facts live here
once, together with the predicate that tells one monitor's own cooldown skip
from a refusal the host gave and the classifier for an exception the runner
raised; each monitor keeps only its own result type.

Parsing itself is ``taskq.adapters.github.parse_gh_stderr`` (the dependency
coordinator's adapter): this module maps the adapter's category onto the
monitors' :class:`ProviderErrorKind` and reason codes, and reads the
coordinator's shared ``retry_at`` for the GitHub scopes.
"""

from __future__ import annotations

from typing import NamedTuple

from kiro_crew.monitoring.models import MonitorObservation, ProviderErrorKind

#: ``parse_gh_stderr().category`` -> monitor error kind.
PROVIDER_KIND_BY_CATEGORY: dict[str, ProviderErrorKind] = {
    "rate_limited": ProviderErrorKind.RATE_LIMITED,
    "authentication": ProviderErrorKind.AUTHENTICATION,
    "authorization": ProviderErrorKind.AUTHORIZATION,
    "not_found": ProviderErrorKind.NOT_FOUND,
    "transient": ProviderErrorKind.TRANSIENT,
}

#: Reason code recorded on a probe that failed with the given kind.
PROVIDER_REASON_BY_KIND: dict[ProviderErrorKind, str] = {
    ProviderErrorKind.RATE_LIMITED: "provider_rate_limited",
    ProviderErrorKind.AUTHENTICATION: "provider_authentication",
    ProviderErrorKind.AUTHORIZATION: "provider_authorization",
    ProviderErrorKind.NOT_FOUND: "provider_not_found",
    ProviderErrorKind.TRANSIENT: "provider_transient",
}

#: GitHub adds these words to a rate-limit refusal only for a caller that is not signed in.
_NOT_SIGNED_IN_WORDS = "authenticated requests get a higher rate limit"

#: Reason code for a probe skipped because a process-wide GitHub schedule
#: (:func:`shared_cooldown`) is still cooling down. Distinct from
#: ``provider_rate_limited`` so a state history tells "GitHub refused this
#: probe" from "this probe waited out a refusal something else already took".
REASON_SHARED_COOLDOWN = "provider_rate_limited_shared"


def is_unattempted_probe(observation: MonitorObservation) -> bool:
    """Whether *observation* stands in for a request that was never sent.

    A tick has THREE outcomes and :class:`MonitorObservation` carries two: facts
    about the subject, or a refusal the host gave. A probe the monitor declined
    itself -- a shared GitHub schedule was still ahead of now -- has to
    borrow the refusal's shape, and :data:`REASON_SHARED_COOLDOWN` is the only
    thing that separates the two. Reading it here is what keeps the third outcome
    distinguishable from BOTH: a skip must not spend the finite provider-error
    budget, which counts how many refusals the HOST gave this watch, and it must
    not clear a streak either, or an outage interleaved with skips would never
    retire the watch it is blinding. A skip is therefore neither evidence nor a
    failure; it is a tick that observed nothing.
    """
    return observation.reason_code == REASON_SHARED_COOLDOWN


def classify_cli_error(raw: str) -> ProviderErrorKind:
    """``gh`` stderr -> provider error kind, via the one shared GitHub adapter."""
    from kiro_crew.taskq.adapters.github import parse_gh_stderr

    return PROVIDER_KIND_BY_CATEGORY[parse_gh_stderr(raw).category]


def cli_failure(raw: str) -> tuple[ProviderErrorKind, str]:
    """``gh`` stderr -> error kind and reason code; the reason names a missing sign-in.

    Without a sign-in GitHub answers 60 REST requests an hour and no GraphQL one, and
    refuses the rest in rate-limit words. The kind stays RATE_LIMITED, so the retries
    and the REST fallback stay; only the reason says what to repair.
    """
    kind = classify_cli_error(raw)
    if _NOT_SIGNED_IN_WORDS in raw.lower():
        return kind, PROVIDER_REASON_BY_KIND[ProviderErrorKind.AUTHENTICATION]
    return kind, PROVIDER_REASON_BY_KIND[kind]


def _transient_os_error(error: BaseException | None) -> bool:
    """Classify bounded host-pressure and connection failures as retryable."""
    import errno

    return isinstance(error, OSError) and error.errno in {
        errno.EAGAIN,
        errno.EMFILE,
        errno.ENFILE,
        errno.ENOMEM,
        errno.ECONNRESET,
        errno.ETIMEDOUT,
    }


def provider_exception_kind(error: BaseException) -> ProviderErrorKind:
    """A runner exception -> TRANSIENT or SETUP, never another kind.

    The imports are local so this module keeps importing only
    ``monitoring.models`` at load time.
    """
    import subprocess

    from kiro_crew.github_runner import SetupError

    if isinstance(error, subprocess.TimeoutExpired):
        return ProviderErrorKind.TRANSIENT
    if isinstance(error, FileNotFoundError):
        return ProviderErrorKind.SETUP
    if isinstance(error, SetupError):
        return (
            ProviderErrorKind.TRANSIENT
            if _transient_os_error(error.__cause__)
            else ProviderErrorKind.SETUP
        )
    if _transient_os_error(error):
        return ProviderErrorKind.TRANSIENT
    return ProviderErrorKind.SETUP


class SharedCooldown(NamedTuple):
    """The GitHub scope a probe waits out, and the instant its schedule names."""

    scope: str
    retry_at: float


def shared_cooldown(now: float) -> SharedCooldown | None:
    """The GitHub scope whose coordinated ``retry_at`` is furthest ahead of *now*.

    Tasks that hit GitHub's rate limit park on one per-scope schedule in the
    dependency coordinator (``taskq.dependency``): ``github:api`` for the
    primary limit and ``github:secondary`` for the secondary one. The adapter
    keeps those pools apart so a task refused by one does not wait on the
    other, but a monitor probe is another GitHub call from the same host with
    the same token, which either limit refuses. So it spends nothing while
    either schedule says its scope is down: the probe answers ``RATE_LIMITED``
    locally and is retried by the monitor's own cadence. ``github:graphql`` is
    not read: the pull-request monitor's REST fallback exists to keep reading
    while that pool is spent. No coordinator (a process that never opened a
    task store) reads as no cooldown. Read-only: a monitor has no task row and
    never joins the schedule.
    """
    from kiro_crew.taskq.adapters.github import SCOPE_API, SCOPE_SECONDARY
    from kiro_crew.taskq.dependency import shared_retry_at

    latest: SharedCooldown | None = None
    for scope in (SCOPE_API, SCOPE_SECONDARY):
        retry_at = shared_retry_at(scope)
        if (
            retry_at is not None
            and retry_at > now
            and (latest is None or retry_at > latest.retry_at)
        ):
            latest = SharedCooldown(scope, retry_at)
    return latest


def shared_cooldown_summary(cooldown: SharedCooldown) -> str:
    return f"{cooldown.scope} is rate limited until {cooldown.retry_at:.0f}; probe skipped"
