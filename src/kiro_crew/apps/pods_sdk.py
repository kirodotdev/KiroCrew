"""``ctx.pods``: an app's calls into a running pod, pinned to the checkout it names.

An app that runs pods for its own checkouts (one pod per worktree, a page that opens
one) needs two things only the gateway can do: send an authenticated request to the
pod's API, and, when the owner clicks Open, hand the owner's browser a sign-in token.
Before this seam such an app reached ``kiro_crew.pod.runtime`` by private name to mint
the pod's credential, read its checkout pin and send the request, which put the
credential in app code and broke the app whenever those names moved. So this seam (App
Kit level 79):

* is a declared capability: ``permissions.pods`` as the literal ``true``, a staged grant
  family (``apps/pods_grant.py``): shown at the trust prompt and in the CLI's install
  summary, approved by an install, held back on an update that adds it. ``ctx.pods`` is
  ``None`` without it.
* is checked by the host on every call, never only when the context was built: the live
  manifest must still declare it, the owner's approval must hold it, and the owner's
  enable must stand, read from the sandbox-sealed marker
  (``host_exec_grants.host_exec_granted``), not from ``installed.json``.
* acts only on a pod pinned to the checkout the app names: under the pod's own lock
  (``pod_name_mutex``), the pin is read fail-closed and compared with
  ``expected_checkout`` by ``read_json.pin_refusal``, the compare ``pod down
  --expect-checkout`` makes, and the call runs in the same hold. A pod with no
  readable pin, one pinned elsewhere and a checkout that cannot be compared refuse with
  nothing sent, so no other clone's pod of the same name answers, and no ``pod up`` or
  ``pod down`` of that name lands between the compare and the call. A hold is bounded:
  every exchange with the pod in it, mint included, ends by one deadline
  :data:`HOLD_BUDGET_SECS` after the lock is taken, however the pod paces its bytes,
  so a stream or a stalled answer fails the call (:data:`POD_FAILED`) instead of
  keeping ``pod up`` and ``pod down`` of that name waiting.
* never lets the credential reach the app on :meth:`AppPodsSDK.api`: the gateway mints
  it, spends it on that one request over the pod's private socket and drops it
  (``runtime_client.pod_api``), and the answer has every form of it scrubbed out. The
  pod answers its owner and an app is never the owner alone, so a route that mints,
  returns or manages a credential, or defines a process that could mint one (a sign-in
  link and its QR code, an invite, a secret, a terminal, a cron job), is refused with
  nothing sent: the routes a relayed instance pane may not reach either
  (``instance_pane_route_class.is_credential_route``). So is a read the pane keeps for
  its owner that hands back what no text pass bounds: a file at a path the caller names,
  a stored channel credential's preview, an MCP server's stored values, the config's env
  maps (``is_owner_only_read``). Every other answer takes the app credential pass
  (``app_redaction.redacted_for_app``), as a ``gh`` command's output does; a host that
  cannot run that pass hands back nothing. It sends reads only: a method other than
  exactly ``"GET"`` or ``"HEAD"``, and a read with a body, are refused with nothing sent
  or minted, the caller sends no header, and both reads go to the pod as ``GET``. A write to a pod acts with its owner's
  whole authority over it (its config, its files, the MCP servers and hooks it starts),
  which no route list bounds, so writes have no seam; the owner keeps
  ``kirocrew pod api --allow-write``.
* hands a token out only on :meth:`AppPodsSDK.mint_token`, and only for the machine
  owner's own dashboard request, which the call passes: the owner gate every owner-only
  route runs (``require_owner_dashboard_request``), then the host owner alone
  (``is_host_owner_dashboard_request``), so an app token, a Shared Crew teammate, an
  internal caller and a missing request are each refused. The token is returned for that
  one response and is never logged or kept.

It is gateway-only: the sandboxed backend has no context, so nothing in the backend SDK
names it, and a pod still refuses a mint from a caller outside its gateway's namespaces
(``member_owner_token_refused``). It adds no route and no MCP tool.

Every call, allowed, refused or failed, writes one Security Event Log row with the app as
the caller (``app:<name>``) and source ``app_context``: operation ``pod.api`` with the pod
name, the method, the path without its query and the answer's status, or ``pod.token``
with the pod name and the token's lifetime, never the credential. A mint the owner gate
refuses also carries that gate's own denial row, as every owner-only route's refusal does.
Nothing here names an app, and nothing holds per-caller state.
"""

from __future__ import annotations

import asyncio
import atexit
import contextvars
import functools
import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, NamedTuple, TypeVar

from kiro_crew.apps import flag_grant
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: The manifest key under ``permissions`` that declares this capability.
PERMISSION = "pods"

#: Refused: the live manifest does not declare ``permissions.pods``.
NOT_DECLARED = flag_grant.NOT_DECLARED
#: Refused: the owner has not approved it (an update that added it waits).
NOT_APPROVED = flag_grant.NOT_APPROVED
#: Refused: the owner's enable marker is absent or unreadable.
NOT_ENABLED = flag_grant.NOT_ENABLED
#: Refused: a pod name, path or checkout that is not one, or a read that carries a body.
INVALID_ARGUMENT = "invalid_argument"
#: Refused: a method other than exactly ``"GET"`` or ``"HEAD"``; the seam sends reads only.
WRITE_NOT_ALLOWED = "write_not_allowed"
#: Refused: the route mints, returns or manages a credential, or defines a process that
#: could mint one (``instance_pane_route_class.is_credential_route``), or it is a read
#: that hands back what no text pass bounds (``is_owner_only_read``).
CREDENTIAL_ROUTE = "credential_route"
#: Refused: the pod is not pinned to ``expected_checkout``, or its pin cannot be read.
CHECKOUT_MISMATCH = "checkout_mismatch"
#: Refused: :meth:`AppPodsSDK.mint_token` was passed no request.
NO_REQUEST = "no_request"
#: Refused: the request carries an app's token, this app's own included.
APP_TOKEN = "app_token"
#: Refused: the request is not the machine owner's (a teammate, a non-owner session).
NOT_OWNER = "not_owner"
#: Refused: the gateway could not prove which process holds the pod's port, so it
#: withholds the credential (``runtime.PodOwnershipUnproven``).
OWNERSHIP_UNPROVEN = "ownership_unproven"
#: Failed: the pod could not be reached or answered with no usable reply.
POD_FAILED = "pod_failed"

#: The only methods :meth:`AppPodsSDK.api` sends, compared as exact ``str`` values.
READ_METHODS = ("GET", "HEAD")
#: The lifetime of a token :meth:`AppPodsSDK.mint_token` hands out, as the CLI's default.
TOKEN_TTL = "2h"
#: The longest path a ``pod.api`` row records.
MAX_RECORDED_PATH_CHARS = 200
#: The seconds one hold of a pod's lock may last: every exchange with the pod in it, its
#: mint included, ends by then. Far inside the wait a ``pod up`` or ``pod down`` of the
#: same name gives the lock before it refuses.
HOLD_BUDGET_SECS = 60.0
#: Workers for the seam's blocking calls. The pod seam's blocking work runs on its own
#: bounded pool, so a long lock wait never holds the gateway's shared pool.
MAX_POD_WORKERS = 4

_OP_API = "pod.api"
_OP_TOKEN = "pod.token"


class AppPodRefused(PermissionError):
    """``ctx.pods`` refused the call before the pod was sent anything; :attr:`code` says why."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


class AppPodFailed(RuntimeError):
    """The pod call was made but did not complete (:data:`POD_FAILED`); never the token."""

    def __init__(self, detail: str) -> None:
        super().__init__(f"{POD_FAILED}: {detail}")
        self.code = POD_FAILED


class PodApiAnswer(NamedTuple):
    """The pod's answer to :meth:`AppPodsSDK.api`: its HTTP status and body text."""

    status: int
    body: str


class PodSignIn(NamedTuple):
    """What :meth:`AppPodsSDK.mint_token` hands the owner: the token and the pod's URL."""

    token: str
    base_url: str


class _Row:
    """The one Security Event Log row a call writes, filled in as the call decides."""

    def __init__(self, operation: str, resources: str) -> None:
        self.operation = operation
        self.resources = resources
        self.outcome = "denied"
        self.error = ""


def _audit(app_name: str, row: _Row) -> None:
    """Write *row* with the app as the caller. Best effort, as the CLI's pod rows are."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation=row.operation,
            outcome=row.outcome,
            source="app_context",
            resources=row.resources,
            error=row.error,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.debug("app pod audit failed", exc_info=True)


def grant_refusal(app_name: str) -> str:
    """Why *app_name* may not use the seam now, or ``""``. Blocking; fails closed."""
    from kiro_crew.apps.pods_grant import PODS

    return PODS.refusal(app_name)


def _redacted(text: str) -> str:
    """A failure's *text* through the app credential pass; its type name if that fails."""
    from kiro_crew.apps.app_redaction import redacted_for_app

    try:
        return redacted_for_app(text)
    except Exception as exc:  # noqa: BLE001 - never hand on text that was not redacted
        return f"pod call failed ({type(exc).__name__})"


def _refuse(row: _Row, code: str, detail: str = "") -> AppPodRefused:
    row.outcome, row.error = "denied", f"{code}: {detail}" if detail else code
    return AppPodRefused(code, detail)


def _grant_refused(app_name: str, row: _Row, code: str) -> AppPodRefused:
    """The refusal for a :func:`grant_refusal` *code*; a waiting approval names its page."""
    detail = flag_grant.FlagGrant.waiting_detail(app_name) if code == NOT_APPROVED else ""
    return _refuse(row, code, detail)


def _pod_name(rt: Any, name: Any, row: _Row) -> str:
    if not isinstance(name, str):
        raise _refuse(row, INVALID_ARGUMENT, "the pod name is not a string")
    try:
        return rt.validate_name(name)
    except rt.PodError:
        raise _refuse(row, INVALID_ARGUMENT, "the pod name is not a pod name") from None


def _checkout(value: Any, row: _Row) -> str:
    """*value* as the absolute checkout path the pin is compared with, or a refusal."""
    if not isinstance(value, str) or not value or "\x00" in value or not os.path.isabs(value):
        raise _refuse(row, INVALID_ARGUMENT, "expected_checkout is not an absolute path")
    return value


def _ran_out(deadline: float) -> bool:
    """Whether a hold that had to end by *deadline* has reached it."""
    return time.monotonic() >= deadline


def _pinned(read_json: Any, cfg: Any, name: str, expected: str, row: _Row) -> None:
    """Refuse unless pod *name* is pinned to *expected*. Call under the pod's lock."""
    reason = read_json.pin_refusal(cfg, name, expected)
    if reason:
        raise _refuse(row, CHECKOUT_MISMATCH, reason)


_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()


def _pod_executor() -> ThreadPoolExecutor:
    """Return the seam's pool, creating it on first use. Threads are named ``mc-pods``."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=MAX_POD_WORKERS,
                    thread_name_prefix="mc-pods",
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


async def _on_pod_pool(fn: Callable[..., _T], *args: Any) -> _T:
    """Run *fn* on the seam's pool as ``asyncio.to_thread`` runs it on the default one.

    The caller's context is copied first, as ``asyncio.to_thread`` copies it. The first
    call builds the pool on a worker thread, because building it starts threads on the
    building thread and the event loop must not wait on that. A host that refuses the
    pool a thread runs *fn* on the shared pool instead, and the next call tries the
    build again.
    """
    context = contextvars.copy_context()
    pool = _pool
    if pool is None:
        try:
            pool = await asyncio.to_thread(_pod_executor)
        except RuntimeError as exc:
            logger.warning(
                "pod pool unavailable (%s); the call runs on the shared pool", type(exc).__name__
            )
            return await asyncio.to_thread(fn, *args)
    call = functools.partial(context.run, fn, *args)
    return await asyncio.get_running_loop().run_in_executor(pool, call)


class AppPodsSDK:
    """``ctx.pods`` for one app: a pinned pod's API, and the owner's sign-in token."""

    #: The classes this seam raises, reachable from the context an app already holds.
    Refused = AppPodRefused
    Failed = AppPodFailed

    def __init__(self, app_name: str) -> None:
        self._app_name = app_name

    @property
    def app_name(self) -> str:
        return self._app_name

    # ── the pod's API ──

    async def api(
        self,
        name: str,
        method: str,
        path: str,
        body: str | None = None,
        *,
        expected_checkout: str,
    ) -> PodApiAnswer:
        """Send one read to pod *name*'s API and return its status and body.

        *method* is exactly ``"GET"`` or ``"HEAD"``; any other value, a write, another
        verb or another spelling, is refused (:data:`WRITE_NOT_ALLOWED`). *path* is rooted
        under ``/api`` as ``pod api`` roots it, and a ``token`` query parameter is
        refused, as is a route that mints, returns or manages a credential
        (:data:`CREDENTIAL_ROUTE`). *body* must be ``None``: a read carries none, and no
        caller header is sent. Both reads reach the pod as ``GET``, and a ``HEAD`` answer
        carries no body. The pod must be running and pinned to *expected_checkout*, the
        real path of the checkout the app checked; the compare and the request share one
        hold of the pod's lock, and the answer must be in full within
        :data:`HOLD_BUDGET_SECS` of the lock being taken, so a route that streams cannot
        be read here. A non-2xx answer is returned, not raised. Raises :class:`AppPodRefused`
        with nothing sent, or :class:`AppPodFailed` when the request did not complete.
        """
        return await _on_pod_pool(self._api, name, method, path, body, expected_checkout)

    def _api(
        self,
        name: Any,
        method: Any,
        path: Any,
        body: Any,
        expected_checkout: Any,
    ) -> PodApiAnswer:
        from kiro_crew.dashboard.instance_pane_route_class import (
            is_credential_route,
            is_owner_only_read,
        )
        from kiro_crew.pod import read_json
        from kiro_crew.pod import runtime as rt
        from kiro_crew.pod.config import PodConfig

        verb = method if type(method) is str else ""
        row = _Row(_OP_API, "")
        pod, normalized, status = "<invalid>", "/api/<invalid>", 0
        deadline: float | None = None

        def _recorded() -> str:
            return normalized.split("?", 1)[0][:MAX_RECORDED_PATH_CHARS]

        def _resources() -> str:
            shown = verb if verb in rt.API_METHODS else "<invalid>"
            return f"name={pod} method={shown} path={_recorded()} status={status}"

        row.resources = _resources()
        try:
            pod = _pod_name(rt, name, row)
            row.resources = _resources()
            path_error = ""
            if isinstance(path, str):
                try:
                    normalized = rt.api_path(path)  # pure: the row records the path
                except rt.PodError as exc:
                    path_error = str(exc)
                row.resources = _resources()
            # Reads only, spelled exactly: a write acts as the pod's owner over the whole
            # pod, which no route list bounds, and a folded or padded spelling is no read.
            if verb not in READ_METHODS:
                raise _refuse(row, WRITE_NOT_ALLOWED)
            if path_error:
                raise _refuse(row, INVALID_ARGUMENT, path_error)
            refusal = grant_refusal(self._app_name)
            if refusal:
                raise _grant_refused(self._app_name, row, refusal)
            if not isinstance(path, str):
                raise _refuse(row, INVALID_ARGUMENT, "the path is not a string")
            if body is not None:
                raise _refuse(row, INVALID_ARGUMENT, "a read carries no body")
            # A read spends the owner's credential too, so one that can hand back a
            # credential or what no text pass bounds (a named file) is refused as well.
            if is_credential_route(verb, normalized) or is_owner_only_read(verb, normalized):
                raise _refuse(row, CREDENTIAL_ROUTE)
            expected = _checkout(expected_checkout, row)
            cfg = PodConfig.load()
            with rt.pod_name_mutex(cfg, pod):
                deadline = time.monotonic() + HOLD_BUDGET_SECS
                # The grant again, now the lock is held: a call that queued behind another
                # hold acts only if the owner has not disabled the app in the meantime.
                refusal = grant_refusal(self._app_name)
                if refusal:
                    raise _grant_refused(self._app_name, row, refusal)
                _pinned(read_json, cfg, pod, expected, row)
                # The pod sees GET for either read: a handler a GET route serves may branch
                # on its method and take HEAD as its write (a migration's cancel), and a GET
                # is the one method every such handler reads with.
                status, text = rt.pod_api(
                    cfg, pod, "GET", normalized, data="", allow_write=False, deadline=deadline
                )
            if verb == "HEAD":
                text = ""
            row.resources = _resources()
            from kiro_crew.apps.app_redaction import redacted_for_app

            # The pod answered its owner, and an app is never the owner alone, so the
            # answer takes the credential pass every text an app seam hands back takes.
            # It cannot see a credential in an image, which is why the routes that
            # mint one were refused above.
            answer = PodApiAnswer(status, redacted_for_app(text))
            ok = 200 <= status < 300
            row.outcome, row.error = ("allowed", "") if ok else ("failure", f"status={status}")
            return answer
        except AppPodRefused:
            raise
        except rt.PodOwnershipUnproven:
            raise _refuse(row, OWNERSHIP_UNPROVEN) from None
        except rt.PodError as exc:
            row.outcome, row.error = "failure", type(exc).__name__
            if deadline is not None and _ran_out(deadline):
                raise AppPodFailed(
                    f"{verb} {_recorded()} on pod {pod!r} did not finish within "
                    f"{HOLD_BUDGET_SECS:g} seconds"
                ) from None
            raise AppPodFailed(_redacted(str(exc))) from None
        except Exception as exc:  # noqa: BLE001 - an unforeseen failure is still one row
            row.outcome, row.error = "failure", type(exc).__name__
            raise AppPodFailed(f"pod call failed ({type(exc).__name__})") from None
        finally:
            _audit(self._app_name, row)

    # ── the owner's sign-in token ──

    async def mint_token(self, name: str, *, expected_checkout: str, request: Any) -> PodSignIn:
        """Mint pod *name*'s sign-in token for the machine owner's own *request*.

        *request* is the dashboard request the app's route is answering; the owner gate
        runs on it here, and only the machine owner's own session passes. The pod must be
        pinned to *expected_checkout*, compared under the pod's lock in the hold the mint
        runs in, and the pod must answer the mint within :data:`HOLD_BUDGET_SECS` of the
        lock being taken. Return the token, for that one response only, with the pod's
        base URL.
        Raises :class:`AppPodRefused` with no token minted, or :class:`AppPodFailed`.
        """
        row = _Row(_OP_TOKEN, "name=<invalid>")
        try:
            pod, expected = await asyncio.to_thread(
                self._mint_arguments, name, expected_checkout, row
            )
            await self._require_host_owner(request, row)
        except AppPodRefused:
            await asyncio.to_thread(_audit, self._app_name, row)
            raise
        except Exception as exc:  # noqa: BLE001 - an unforeseen failure is still one row
            row.outcome, row.error = "failure", type(exc).__name__
            await asyncio.to_thread(_audit, self._app_name, row)
            raise AppPodFailed(f"token mint failed ({type(exc).__name__})") from None
        return await _on_pod_pool(self._mint, pod, expected, row)

    def _mint_arguments(self, name: Any, expected_checkout: Any, row: _Row) -> tuple[str, str]:
        """The pod name and checkout, checked, then the grant. Blocking; raises a refusal."""
        from kiro_crew.pod import runtime as rt

        pod = _pod_name(rt, name, row)
        row.resources = f"name={pod} ttl={TOKEN_TTL}"
        refusal = grant_refusal(self._app_name)
        if refusal:
            raise _grant_refused(self._app_name, row, refusal)
        return pod, _checkout(expected_checkout, row)

    async def _require_host_owner(self, request: Any, row: _Row) -> None:
        """Refuse unless *request* is the machine owner's own dashboard session."""
        if request is None or not callable(getattr(request, "get", None)):
            raise _refuse(row, NO_REQUEST)
        if request.get("app"):
            raise _refuse(row, APP_TOKEN)
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
        from kiro_crew.dashboard.handlers.source_providers import (
            is_host_owner_dashboard_request,
        )

        # The gate every owner-only route runs, which audits its own refusal. It admits a
        # Shared Crew teammate too, so the host owner alone is asked next.
        try:
            refused = await require_owner_dashboard_request(request, f"{self._app_name}.pod_token")
            owner = refused is None and is_host_owner_dashboard_request(request)
        except Exception:  # noqa: BLE001 - a request whose owner cannot be read is no owner's
            owner = False
        if not owner:
            raise _refuse(row, NOT_OWNER)

    def _mint(self, pod: str, expected: str, row: _Row) -> PodSignIn:
        from kiro_crew.pod import read_json
        from kiro_crew.pod import runtime as rt
        from kiro_crew.pod.config import PodConfig

        deadline: float | None = None
        try:
            cfg = PodConfig.load()
            with rt.pod_name_mutex(cfg, pod):
                deadline = time.monotonic() + HOLD_BUDGET_SECS
                # The grant again, now the lock is held, as a read takes it.
                refusal = grant_refusal(self._app_name)
                if refusal:
                    raise _grant_refused(self._app_name, row, refusal)
                _pinned(read_json, cfg, pod, expected, row)
                token = rt.mint_token(cfg, pod, TOKEN_TTL, deadline=deadline)
                base_url = read_json.url(pod, rt.derive_port(cfg, pod))["base_url"]
            row.outcome, row.error = "allowed", ""
            return PodSignIn(token, base_url)
        except AppPodRefused:
            raise
        except rt.PodOwnershipUnproven:
            raise _refuse(row, OWNERSHIP_UNPROVEN) from None
        except rt.PodError as exc:
            row.outcome, row.error = "failure", type(exc).__name__
            if deadline is not None and _ran_out(deadline):
                raise AppPodFailed(
                    f"the sign-in for pod {pod!r} did not finish within "
                    f"{HOLD_BUDGET_SECS:g} seconds"
                ) from None
            raise AppPodFailed(_redacted(str(exc))) from None
        except Exception as exc:  # noqa: BLE001 - an unforeseen failure is still one row
            row.outcome, row.error = "failure", type(exc).__name__
            raise AppPodFailed(f"token mint failed ({type(exc).__name__})") from None
        finally:
            _audit(self._app_name, row)


__all__ = [
    "APP_TOKEN",
    "CHECKOUT_MISMATCH",
    "CREDENTIAL_ROUTE",
    "HOLD_BUDGET_SECS",
    "INVALID_ARGUMENT",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "NOT_OWNER",
    "NO_REQUEST",
    "OWNERSHIP_UNPROVEN",
    "PERMISSION",
    "POD_FAILED",
    "READ_METHODS",
    "TOKEN_TTL",
    "AppPodFailed",
    "AppPodRefused",
    "AppPodsSDK",
    "PodApiAnswer",
    "PodSignIn",
    "grant_refusal",
]
