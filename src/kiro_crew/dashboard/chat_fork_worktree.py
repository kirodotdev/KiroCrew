"""A fork into a new folder: the new chat opens in a git worktree of its own.

``POST /api/chat/slots/{slot}/fork`` with ``worktree: true`` gives the child a new
worktree of the source chat's project, on a new ``fork-<id>`` branch
(:func:`kiro_crew.fork_copy.new_branch`) that starts at the commit the source's
checkout has checked out (its ``HEAD``). The source's uncommitted and untracked files
are not copied, and nothing in its folder changes: ``git worktree add`` only records
the new branch and worktree in the shared repository. The one worktree writer makes it
(:func:`~kiro_crew.dashboard.handlers.worktree.create_worktree`), for the callers
``POST /api/worktree/create`` admits, and only once every check on the transcript has
passed, so a fork those checks refuse leaves no worktree behind. Nothing removes a
worktree: one made for a fork refused later (its source changed meanwhile) stays, and
deleting the fork keeps its worktree and branch.
"""

from __future__ import annotations

import json
import logging
from typing import Awaitable, Callable

from aiohttp import web

from kiro_crew.dashboard.chat_handlers import deny_non_dashboard_caller
from kiro_crew.dashboard.handlers.worktree import create_worktree
from kiro_crew.dashboard.owner_identity import is_owner_dashboard_request
from kiro_crew.fork_copy import new_branch
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)


def worktree_refusal(request: web.Request, worktree: object) -> web.Response | None:
    """The answer to a fork body's ``worktree`` field that stops the fork, else None."""
    if worktree is None or worktree is False:
        return None
    if worktree is not True:
        return web.json_response(
            {"error": "worktree must be a boolean", "code": "invalid_field_type"}, status=400
        )
    if request.get("internal_auth") is True and not is_owner_dashboard_request(request):
        # ``/api/chat`` admits the internal secret and ``POST /api/worktree/create`` never
        # receives it, so the gate's exception for that secret does not reach a worktree.
        claim = request.get("app")
        try:
            sel().log_api_access(
                caller=str(request.get("user") or "anonymous"),
                app=claim if isinstance(claim, str) else "",
                operation="worktree_create",
                outcome="denied",
                source="dashboard",
                error="not the dashboard owner",
            )
        except Exception:  # pragma: no cover - audit is best-effort
            logger.debug("SEL audit failed for worktree_create denial", exc_info=True)
        from kiro_crew.dashboard.handlers._shared import _owner_denial_response

        return _owner_denial_response(request, "forbidden")
    return deny_non_dashboard_caller(request, "worktree_create")


def worktree_maker(
    request: web.Request, project: str
) -> Callable[[], Awaitable[str | web.Response]]:
    """What :func:`~kiro_crew.dashboard.chat_fork.fork_slot` awaits for the child's folder.

    It answers the new worktree's path, or the refusal that stops the fork.
    """

    async def _make() -> str | web.Response:
        # A source with no project is refused by the route's own check, as every other refusal.
        made = await create_worktree(request, project, new_branch(), at_head=True)
        if made.status != 200:
            return made
        return str(json.loads(made.text or "{}")["path"])

    return _make
