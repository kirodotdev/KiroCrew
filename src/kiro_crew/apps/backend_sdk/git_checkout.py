"""Whether a repository declares a content filter a checkout would run (seam level 22).

A ``.gitattributes`` entry can name a filter whose driver (``filter.<name>.smudge``,
``.process`` or ``.clean``) the repository's own config defines, and a checkout
(``git worktree add``, ``git checkout``) runs that driver. ``-c`` cannot switch off a
filter whose name the repository chooses, so the gateway refuses such a repository
instead. :func:`checkout_filter_reason` is that refusal, the gateway's own
``dashboard.handlers.worktree._checkout_filter``, the check its worktree route makes
before ``git worktree add``; nothing here is a copy, so the verdict is the gateway's.

It runs git only through the gateway's sandbox chokepoint, asking for the ``strict``
tier, with the repository's config-defined hooks switched off by name and its hook path
and fsmonitor overridden, and it takes no binary: the git it runs is the one the gateway
runs for its own check, sandboxed or not as that check is. A probe that fails is a
refusal.
"""

from __future__ import annotations

import os

from kiro_crew.apps.backend_sdk import _platform

__all__ = ["checkout_filter_reason"]


def checkout_filter_reason(repo: str | os.PathLike[str]) -> str:
    """The filter key a checkout in *repo* would run, a refusal reason, or ``""`` (level 22).

    ``kiro_crew.dashboard.handlers.worktree._checkout_filter``, looked up at call time.
    It reads the repository's own config scopes, ``--local`` and, when
    ``extensions.worktreeConfig`` is on, ``--worktree``, with includes followed, and
    answers the first ``filter.<name>.process``, ``.smudge`` or ``.clean`` key it finds
    (at most 120 characters), or ``"unreadable git config"`` when a live scope cannot be
    read. ``""`` means no repository-supplied filter driver: refuse the checkout on any
    other answer. The user's own global and system config are not the repository's and
    are not read. On a host with no sandbox backend the probe goes the way the
    gateway's own check does: its git runs unsandboxed when
    ``agent.sandbox_allow_unsandboxed_exec`` allows it, and only when that is off or
    ``config.json`` is absent does it raise ``SandboxUnavailableError``, with no git
    run. It blocks on git, so call it off the event loop. In a
    spawned backend the platform context is resolved first (``_platform.ensure_context``),
    as for the git hook names, since the sandbox chokepoint reads it.
    """
    _platform.ensure_context()
    from kiro_crew import sandbox
    from kiro_crew.dashboard.handlers import worktree

    try:
        return str(worktree._checkout_filter(os.fspath(repo)))
    except worktree.SandboxUnavailable as exc:
        # The gateway's class, with the chokepoint's own kind when it gave one: a launcher
        # that could not build the sandbox in the child raises with no cause.
        cause = exc.__cause__
        if isinstance(cause, sandbox.SandboxUnavailableError):
            kind, detail, remedy = cause.kind, cause.detail, cause.remedy
        else:
            kind, detail, remedy = "no_backend", str(exc), ""
        raise sandbox.SandboxUnavailableError(str(exc), kind, detail, remedy) from exc
