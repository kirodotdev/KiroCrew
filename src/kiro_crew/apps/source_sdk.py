"""``ctx.source``: an app's read of a pull request, and its checks, through core's own cache.

An app that tracks the pull requests its work opens needs the same normalized read the
dashboard's pull request card shows: state, mergeability, branches, size, checks and
review comments, for GitHub, GitLab, Bitbucket Server, Gerrit and any registered
provider. Before this seam such an app imported ``dashboard.handlers.source_providers``
by private name, and a read of its own through ``gh`` or ``glab`` would be a second
copy of the provider logic and the cache. So this seam (App Kit level 97):

* is a declared capability: ``permissions.pullRequests`` as the literal ``true``, a
  staged grant family (``apps/pull_requests_grant.py``): shown at the trust prompt and
  in the CLI's install summary, approved by an install, held back on an update that adds
  it. ``ctx.source`` is ``None`` without it.
* is checked by the host on every call, before anything is read: the live manifest must
  still declare it, the owner's approval must hold it, and the owner's enable must
  stand, read from the sandbox-sealed marker (``flag_grant.FlagGrant.refusal``).
* is core's own read: each call is ``source_providers.cache.fetch_pull_request`` or
  ``fetch_pull_request_checks`` itself, resolved when the call runs, so the URL check
  (``links.parse_source_url`` and ``_require_change_ref``: HTTPS only, no userinfo, a
  host the parser accepts, never an issue), the lifetimes, revalidation, coalescing and
  the capacity ceiling are the dashboard's, and there is one parser and one cache.
* hands the app a redacted copy: the answer passes ``app_redaction.redacted_value_for_app``
  whatever the owner's redaction setting (an entry the owner's own view filled may hold
  text the owner chose to see unmasked, and an app is never the owner alone), and comes
  back as a new structure, so the app can change it without changing the cache. The
  provider sign-in stays in core: no token, header, login command or secret name is
  returned, and a failure carries only its code and its redacted message.

Every call, completed, refused or failed, writes one Security Event Log row with the app as
the caller (``app:<name>``) and source ``app_context``, under the route's own operation
name (``source.pull_request.read`` or ``source.pull_request.checks``) and outcome words,
so one filter finds the owner's reads and the apps'. A grant refusal is ``denied`` with
its code. An ``invalid_request`` is written ``failed``, as the route writes the same input,
though the app still gets :class:`AppSourceRefused` for it. The row has no ``resources``:
never the URL, its host or its repository.

It is gateway-only: the sandboxed backend has no context, so nothing in the backend SDK
names it. It adds no route and no MCP tool, and ``/api/source/pull-request`` still refuses
an app token. Await it on the gateway's event loop, the one the cache's in-flight reads are
bound to. Nothing here names an app, and nothing holds per-caller state.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.apps import flag_grant

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions`` that declares this capability.
PERMISSION = "pullRequests"

#: Refused: the live manifest does not declare ``permissions.pullRequests``.
NOT_DECLARED = flag_grant.NOT_DECLARED
#: Refused: the owner has not approved it (an update that added it waits).
NOT_APPROVED = flag_grant.NOT_APPROVED
#: Refused: the owner's enable marker is absent or unreadable.
NOT_ENABLED = flag_grant.NOT_ENABLED
#: Refused: a URL that is not a pull request on a host the parser accepts (an issue URL
#: included), a URL that is not a ``str``, or a ``refresh`` that is not a ``bool``.
INVALID_REQUEST = "invalid_request"
#: Failed: the code site refused or failed the read; the message says why, redacted.
PROVIDER_ERROR = "provider_error"
#: Failed: the gateway is at its concurrent-fetch ceiling; a later call may succeed.
SOURCE_BUSY = "source_busy"
#: Failed: the app credential pass could not run, so nothing is handed over.
REDACTION_UNAVAILABLE = "redaction_unavailable"

#: The longest provider message an :class:`AppSourceFailed` carries.
MAX_MESSAGE_CHARS = 300

OP_READ = "source.pull_request.read"
OP_CHECKS = "source.pull_request.checks"

#: The audit error a code writes where it differs, the route's own reason.
_AUDIT_REASONS = {SOURCE_BUSY: "capacity_exhausted"}
_REQUEST_CANCELLED = "request_cancelled"


class AppSourceRefused(PermissionError):
    """``ctx.source`` refused the call with nothing read; :attr:`code` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AppSourceFailed(RuntimeError):
    """The read was attempted but did not complete; :attr:`code` says how."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def grant_refusal(app_name: str) -> str:
    """Why *app_name* may not use the seam now, or ``""``. Blocking; fails closed."""
    from kiro_crew.apps.pull_requests_grant import PULL_REQUESTS

    return PULL_REQUESTS.refusal(app_name)


def _audit(app_name: str, operation: str, outcome: str, error: str) -> None:
    """Write one row with the app as the caller and no URL. Best effort, as the route's is."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation=operation,
            outcome=outcome,
            source="app_context",
            error=error,
        )
    except Exception:  # noqa: BLE001 - the call's answer stands whether or not it is logged
        # A constant line: nothing of the call reaches the plain log.
        logger.warning("an app's pull request read could not be audited")


def _failure_detail(message: str) -> str:
    """*message* through the app pass, then cut to :data:`MAX_MESSAGE_CHARS`. Blocking."""
    from kiro_crew.apps.app_redaction import redacted_for_app

    return redacted_for_app(message)[:MAX_MESSAGE_CHARS]


async def _failed(code: str, message: str) -> AppSourceFailed:
    """The :class:`AppSourceFailed` for *code*, its message redacted off the event loop."""
    try:
        detail = await asyncio.to_thread(_failure_detail, message)
    except Exception:  # noqa: BLE001 - a message that cannot be redacted is not handed over
        return AppSourceFailed(REDACTION_UNAVAILABLE)
    return AppSourceFailed(code, detail)


class AppSourceSDK:
    """``ctx.source``: one app's pull request reads through the dashboard's provider cache."""

    Refused = AppSourceRefused
    Failed = AppSourceFailed

    def __init__(self, app_name: str) -> None:
        self._app_name = app_name

    @property
    def app_name(self) -> str:
        return self._app_name

    async def pull_request(self, url: str, *, refresh: bool = False) -> dict[str, Any]:
        """The pull request at *url*, normalized as the dashboard's pull request card reads it.

        An answer up to the cache's lifetime old may be served; ``refresh=True`` reads it
        again. Raises :class:`AppSourceRefused` with nothing read, or
        :class:`AppSourceFailed` when the read did not complete.
        """
        answer: dict[str, Any] = await self._read(
            OP_READ,
            url,
            lambda cache: cache.fetch_pull_request(url, refresh=refresh),
            arguments_valid=isinstance(refresh, bool),
        )
        return answer

    async def pull_request_checks(self, url: str) -> list[dict[str, Any]]:
        """The checks of the pull request at *url*, read from the lighter checks endpoint."""
        answer: list[dict[str, Any]] = await self._read(
            OP_CHECKS, url, lambda cache: cache.fetch_pull_request_checks(url)
        )
        return answer

    async def _read(
        self,
        operation: str,
        url: Any,
        fetch: Callable[[Any], Awaitable[Any]],
        *,
        arguments_valid: bool = True,
    ) -> Any:
        """One call: the answer, and exactly one audit row, whatever the outcome."""
        try:
            answer = await self._answer(url, fetch, arguments_valid)
        except asyncio.CancelledError:
            # Written here, not in a worker: the task is being torn down. The shared
            # fetch keeps running for its other readers (the cache shields it).
            _audit(self._app_name, operation, "failed", _REQUEST_CANCELLED)
            raise
        except AppSourceRefused as exc:
            # The route writes its own invalid input as failed, not as a denial.
            outcome = "failed" if exc.code == INVALID_REQUEST else "denied"
            await asyncio.to_thread(_audit, self._app_name, operation, outcome, exc.code)
            raise
        except AppSourceFailed as exc:
            reason = _AUDIT_REASONS.get(exc.code, exc.code)
            await asyncio.to_thread(_audit, self._app_name, operation, "failed", reason)
            raise
        await asyncio.to_thread(_audit, self._app_name, operation, "completed", "")
        return answer

    async def _answer(
        self, url: Any, fetch: Callable[[Any], Awaitable[Any]], arguments_valid: bool
    ) -> Any:
        if not isinstance(url, str) or not arguments_valid:
            raise AppSourceRefused(INVALID_REQUEST)
        refusal = await asyncio.to_thread(grant_refusal, self._app_name)
        if refusal:
            raise AppSourceRefused(refusal)
        # Deferred, and resolved as a module when the call runs: only an app that reads
        # imports the provider layer, and a patch of the cache's function is the one called.
        from kiro_crew.dashboard.source_providers import cache
        from kiro_crew.dashboard.source_providers.contract import (
            SourceCapacityError,
            SourceProviderError,
        )

        # Each error is raised after its handler ends, so the provider's exception, with
        # its remedy fields, is not the context of what reaches the app.
        invalid, failure, message = False, "", ""
        try:
            data = await fetch(cache)
        except ValueError:
            invalid = True
        except SourceProviderError as exc:
            failure = SOURCE_BUSY if isinstance(exc, SourceCapacityError) else PROVIDER_ERROR
            message = str(exc)
        except Exception as exc:  # noqa: BLE001 - an unforeseen failure is still one row
            failure, message = PROVIDER_ERROR, type(exc).__name__
        if invalid:
            raise AppSourceRefused(INVALID_REQUEST)
        if failure:
            raise await _failed(failure, message)
        from kiro_crew.apps.app_redaction import redacted_value_for_app_off_loop

        try:
            return await redacted_value_for_app_off_loop(data)
        except Exception:  # noqa: BLE001 - an answer that cannot be redacted is not handed over
            pass
        raise AppSourceFailed(REDACTION_UNAVAILABLE)


__all__ = [
    "INVALID_REQUEST",
    "MAX_MESSAGE_CHARS",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "OP_CHECKS",
    "OP_READ",
    "PERMISSION",
    "PROVIDER_ERROR",
    "REDACTION_UNAVAILABLE",
    "SOURCE_BUSY",
    "AppSourceFailed",
    "AppSourceRefused",
    "AppSourceSDK",
    "grant_refusal",
]
