"""What the operator decided for this host: the publish verdict and the GitLab hosts (level 22).

Each name answers from the gateway's own decision, looked up at call time, and grants
nothing. :func:`publish_denied_reason` is refuse-only: an app that publishes to its
own destination asks it first and stops on a reason. :func:`gitlab_hosts` is a
read-only view of the operator's list, for wording a refusal or recognising a link,
never for admitting a host the list does not name.
"""

from __future__ import annotations

from typing import Any

__all__ = ["gitlab_hosts", "publish_denied_reason"]


def publish_denied_reason(request: Any, provider_name: str) -> str | None:
    """Why publishing to *provider_name* is denied for *request*, or ``None`` (level 22).

    ``kiro_crew.publish_governance.publish_denied_reason``, looked up at call time,
    the decision the gateway's own publish routes take: the ``capabilities.publish``
    ceiling and its destinations, for the profile of the session the request's
    ``X-Session-Key`` names, then the operator's ``publish.allowed_destinations``. It
    fails closed: a policy or config that cannot be read is a reason. A denial is
    audited by the gateway. *provider_name* is the destination id the app's own
    publish provider is registered under. It reads the policy and config from disk, so
    call it off the event loop.
    """
    from kiro_crew import publish_governance

    reason = publish_governance.publish_denied_reason(request, provider_name)
    if reason is None:
        return None
    # A refusal is never answered as a falsy value, so ``if reason:`` stops on it.
    return str(reason) or "publishing denied by policy"


def gitlab_hosts() -> frozenset[str]:
    """The self-managed GitLab hosts the operator listed (``dashboard.gitlab_hosts``) (level 22).

    ``kiro_crew.dashboard.source_providers.hosts.gitlab_hosts_blocking``, looked up at
    call time: the entries as the operator wrote them (a host, or ``host:port``), and
    empty when none are listed or the config cannot be read. ``gitlab.com`` is never
    in it. Read-only, and it may read the config file, so call it off the event loop.
    """
    from kiro_crew.dashboard.source_providers import hosts

    return frozenset(str(entry) for entry in hosts.gitlab_hosts_blocking())
