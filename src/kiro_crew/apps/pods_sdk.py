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
  maps (``is_owner_only_read``), and so are a listing or a search of the files of the
  computer the pod runs on, the audit rows, a whole export of the pod's memory, chats,
  knowledge or prompts, the reads that answer from the owner's home (prompts, steering,
  agents, a project folder, everything under ``/api/skills``), a cloud launch job and
  the reads that call out of the pod (``APP_REFUSED_READS``; that refusal names the
  read and the owner's ``kirocrew pod api``). Every other answer takes the app credential pass
  (``app_redaction.redacted_for_app``), as a ``gh`` command's output does; a host that
  cannot run that pass hands back nothing. The method is one of exactly
  :data:`METHODS`; any other value or spelling, and a read with a body, are refused
  with nothing sent or minted, the caller sends no header, and both reads go to the
  pod as ``GET``. A write (``POST``, ``PUT``, ``PATCH``, ``DELETE``) goes to the pod as
  sent, with its JSON body, and acts as the pod's owner, but only to drive the pod's
  chats: turn on YOLO or Trust, open a chat and send it a message
  (``instance_pane_route_class.POD_WRITE_FIELDS``: send a message, which opens a chat
  on a new slot key, retitle a chat, set the approval mode, turn on YOLO for the whole
  pod, each with only its listed body fields, matched on the literal path it is sent
  to). A message goes only to a pod whose gateway honours both of its marks, 0.15.0 or
  later (asked of the pod under the pin's lock, :func:`_marks_agent_turns`). That is the point of it: an agent testing a change drives
  the test pod with no owner click per write. Any other write (a file, a setting, an
  import, a definition) is refused: a pod runs with its owner's home, so such a write
  would reach this host's own files; it stays the owner's
  ``kirocrew pod api --allow-write``. The owner consents once, by approving ``permissions.pods`` (the trust prompt
  says an agent can drive the app's pods), and the reach is bounded by the pin: only a
  pod running on this host from the checkout the app names. The credential routes and
  the owner-only reads above stay refused for writes as for reads.
* hands a token out only on :meth:`AppPodsSDK.mint_token`, and only for the machine
  owner's own dashboard request, which the call passes: the owner gate every owner-only
  route runs (``require_owner_dashboard_request``), then the host owner alone
  (``is_host_owner_dashboard_request``), so an app token, a Shared Crew teammate, an
  internal caller and a missing request are each refused. The token is returned for that
  one response and is never logged or kept.

* runs the pod CLI in the gateway on :meth:`AppPodsSDK.cli` (level 107), only where pods
  are detached processes with no service manager (``pods_cli.required``), so the app's
  sandboxed spawn can neither start a pod outside the sandbox nor read a pod's identity.
  Only the calls ``pods_cli.admission`` admits run, and only while the owner's approval
  holds the family's lifecycle entry (``pods_grant.LIFECYCLE_ENTRY``, which an approval
  from before level 107 does not); ``restart`` first compares the pin with
  ``expected_checkout``. Each writes one ``pod.cli`` row, and both output streams
  take the app credential pass. ``apps/pods_cli.py`` says what that runs outside the
  sandbox.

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
import json
import logging
import os
import threading
import time
import uuid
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
#: Refused: a pod name, path or checkout that is not one, a read that carries a body,
#: or a write body that is not text.
INVALID_ARGUMENT = "invalid_argument"
#: Refused: a method that is not exactly one of :data:`METHODS` (another verb, a folded
#: or padded spelling, not a ``str``), or a write that does not only drive the pod's
#: chats (``instance_pane_route_class.POD_WRITE_FIELDS``) or names a field it may not.
WRITE_NOT_ALLOWED = "write_not_allowed"
#: Refused: the route mints, returns or manages a credential, or defines a process that
#: could mint one (``instance_pane_route_class.is_credential_route``), or it is a read
#: that hands back what no text pass bounds, or one of ``APP_REFUSED_READS``
#: (``is_owner_only_read``).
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
#: Refused by :meth:`AppPodsSDK.cli`: pods here are service-manager units, which the
#: app's sandboxed spawn reaches (``pods_cli.NOT_REQUIRED``).
CLI_NOT_REQUIRED = "not_required"
#: Refused by :meth:`AppPodsSDK.cli`: a call ``pods_cli.admission`` does not admit.
CLI_NOT_ADMITTED = "not_admitted"

#: The reads :meth:`AppPodsSDK.api` sends, both as ``GET``, with no body.
READ_METHODS = ("GET", "HEAD")
#: The writes :meth:`AppPodsSDK.api` sends as named, each with an optional JSON body.
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
#: Every method :meth:`AppPodsSDK.api` sends, compared as exact ``str`` values.
METHODS = READ_METHODS + WRITE_METHODS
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
_OP_CLI = "pod.cli"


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
    """What :meth:`AppPodsSDK.mint_token` hands the owner: the token and the pod's link.

    *base_url* is the pod's own browser origin (``pod.link.browser_origin``),
    never the dashboard's host, so the browser sends the pod no dashboard cookie.
    """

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


def lifecycle_refusal(app_name: str) -> str:
    """Why *app_name* may not use :meth:`AppPodsSDK.cli` now, or ``""``. Blocking; fails closed.

    The ``pods`` family's lifecycle entry (``pods_grant.LIFECYCLE_ENTRY``): an approval
    stored before level 107 does not hold it, so it refuses as ``not_approved`` until the
    owner approves it on the app's page.
    """
    from kiro_crew.apps.pods_grant import PODS_LIFECYCLE

    return PODS_LIFECYCLE.refusal(app_name)


async def host_owner_refusal(request: Any, operation: str) -> str:
    """Why *request* is not the machine owner's own dashboard session, or ``""``.

    The pod-token rule ``ctx.pods.mint_token`` and ``ctx.hosts.pod_open`` share:
    :data:`NO_REQUEST` without a request, :data:`APP_TOKEN` for an app's token, and
    :data:`NOT_OWNER` for anyone but the host owner. *operation* names the owner gate's
    own denial row.
    """
    if request is None or not callable(getattr(request, "get", None)):
        return NO_REQUEST
    if request.get("app"):
        return APP_TOKEN
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    # The gate every owner-only route runs, which audits its own refusal. It admits a
    # Shared Crew teammate too, so the host owner alone is asked next.
    try:
        refused = await require_owner_dashboard_request(request, operation)
        owner = refused is None and is_host_owner_dashboard_request(request)
    except Exception:  # noqa: BLE001 - a request whose owner cannot be read is no owner's
        owner = False
    return "" if owner else NOT_OWNER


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


#: The first gateway version that honours both marks a message carries: ``turn_origin``
#: (0.12.0: no person-only right for the turn) and ``launch_origin: "software"``
#: (0.15.0: a picture its text names stays a path, never read into the prompt). An
#: older pod would run the message with a person's rights or attach a local picture.
AGENT_MESSAGE_SINCE = (0, 15, 0)


def _marks_agent_turns(rt: Any, cfg: Any, pod: str, row: _Row, deadline: float) -> None:
    """Refuse a message unless the running pod honours both of its marks.

    Asked under the pin's lock, of the pod itself (``GET /api/version``): the pin names
    the checkout, not the gateway build it runs. A version that cannot be read, or one
    older than :data:`AGENT_MESSAGE_SINCE`, refuses with the message unsent.
    """
    from kiro_crew.apps.version import parse_version

    status, text = rt.pod_api(
        cfg, pod, "GET", "/api/version", data="", allow_write=False, deadline=deadline
    )
    try:
        version = parse_version(str(json.loads(text).get("version", "")))
    except (ValueError, AttributeError, TypeError):
        version = ()
    if status != 200 or not version or version < AGENT_MESSAGE_SINCE:
        raise _refuse(row, WRITE_NOT_ALLOWED, "the pod does not honour an agent message's marks")


def _send_id() -> str:
    """A fresh send-correlation id for a message, in the alphabet the pod accepts."""
    return f"pod-{uuid.uuid4().hex[:16]}"


def _write(row: _Row, verb: str, path: str, body: str | None) -> tuple[str, str]:
    """The path and body a write is sent with, or a refusal.

    The literal path must be a route of ``POD_WRITE_FIELDS`` (no query, no other
    spelling), and the body a JSON object naming only that route's fields, each a string,
    a mode one of ``POD_APPROVAL_MODES``. The body sent is the one checked, re-encoded.
    A message goes with ``ws=1``, so the pod answers with its receipt instead of
    streaming the turn inside the hold, and with ``launch_origin: "software"`` and
    ``turn_origin: "agent"``: no person typed it, so a picture its text names stays a
    path, and the turn holds no person-only right nor is recorded as a person's. It
    carries a fresh ``meta.sendId`` too, so the pod echoes the message to its open tabs.
    """
    from kiro_crew.dashboard.instance_pane_route_class import (
        POD_APPROVAL_MODES,
        POD_WRITE_FIELDS,
        POD_YOLO_SCOPES,
        pod_write_route,
    )

    route = pod_write_route(verb, path)
    if route is None:
        raise _refuse(row, WRITE_NOT_ALLOWED)
    try:
        fields = json.loads(body) if body else {}
    except ValueError:
        fields = None
    if not isinstance(fields, dict):
        raise _refuse(row, INVALID_ARGUMENT, "a write body is a JSON object")
    if set(fields) - POD_WRITE_FIELDS[route]:
        raise _refuse(row, WRITE_NOT_ALLOWED, "a field this write may not name")
    if not all(isinstance(value, str) for value in fields.values()):
        raise _refuse(row, INVALID_ARGUMENT, "every field is a string")
    if route == ("POST", "/api/chat/mode") and fields.get("mode") not in POD_APPROVAL_MODES:
        # Named, never defaulted: a body without one would reset the pod to Normal.
        raise _refuse(row, WRITE_NOT_ALLOWED, "an approval mode this write may not set")
    if route == ("POST", "/api/chat/yolo-scope") and fields.get("scope") not in POD_YOLO_SCOPES:
        raise _refuse(row, WRITE_NOT_ALLOWED, "a YOLO scope this write may not set")
    if route == ("POST", "/api/chat"):
        # A message that opens with ``/`` is a command the pod runs as its owner (an agent
        # switch, a goal, a workflow), and one that opens with ``@`` expands the owner's
        # saved prompt: neither is text a chat is driven with.
        if fields.get("message", "").lstrip()[:1] in ("/", "@"):
            raise _refuse(row, WRITE_NOT_ALLOWED, "a message is text, not a command or prompt")
        marks = {"launch_origin": "software", "turn_origin": "agent"}
        # A fresh send id: a ``ws=1`` send without one is not echoed to the pod's open
        # tabs, which would show the reply without the message that prompted it.
        meta = {"sendId": _send_id()}
        return "/api/chat?ws=1", json.dumps({**fields, **marks, "meta": meta})
    return path, json.dumps(fields)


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
        """Send one request to pod *name*'s API and return its status and body.

        *method* is exactly one of :data:`METHODS`; any other value, another verb or
        another spelling, is refused (:data:`WRITE_NOT_ALLOWED`). *path* is rooted
        under ``/api`` as ``pod api`` roots it, and a ``token`` query parameter is
        refused, as is a route that mints, returns or manages a credential
        (:data:`CREDENTIAL_ROUTE`). For a read *body* must be ``None``, and both reads
        reach the pod as ``GET``, a ``HEAD`` answer carrying no body. A write is sent as
        named, with *body*, a JSON text or ``None``, as its JSON body. No caller header
        is sent. The pod must be running and pinned to *expected_checkout*, the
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
            app_refused_read,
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
            # Spelled exactly: a folded or padded spelling may reach a handler as another
            # method than the one checked against the credential routes below.
            if verb not in METHODS:
                raise _refuse(row, WRITE_NOT_ALLOWED)
            if path_error:
                raise _refuse(row, INVALID_ARGUMENT, path_error)
            refusal = grant_refusal(self._app_name)
            if refusal:
                raise _refuse(row, refusal)
            if not isinstance(path, str):
                raise _refuse(row, INVALID_ARGUMENT, "the path is not a string")
            write = verb in WRITE_METHODS
            if not write and body is not None:
                raise _refuse(row, INVALID_ARGUMENT, "a read carries no body")
            if write and body is not None and not isinstance(body, str):
                raise _refuse(row, INVALID_ARGUMENT, "a write body is JSON text")
            # Reads and writes alike spend the owner's credential, so a route that can
            # mint, hand back or manage a credential, define a process that could mint
            # one, or hand back what no text pass bounds (a named file) is refused.
            if is_credential_route(verb, normalized) or is_owner_only_read(verb, normalized):
                kind = app_refused_read(verb, normalized)
                # Said only for those reads: the owner still has them, in a terminal.
                detail = f"{kind} is the owner's to read, with `kirocrew pod api`" if kind else ""
                raise _refuse(row, CREDENTIAL_ROUTE, detail)
            # A write only drives the pod's chats. The pod runs with its owner's home, so
            # a file write, a setting or an import would reach this host's own files.
            if write:
                normalized, body = _write(row, verb, normalized, body)
            expected = _checkout(expected_checkout, row)
            cfg = PodConfig.load()
            with rt.pod_name_mutex(cfg, pod):
                deadline = time.monotonic() + HOLD_BUDGET_SECS
                # The grant again, now the lock is held: a call that queued behind another
                # hold acts only if the owner has not disabled the app in the meantime.
                refusal = grant_refusal(self._app_name)
                if refusal:
                    raise _refuse(row, refusal)
                _pinned(read_json, cfg, pod, expected, row)
                if verb == "POST" and normalized == "/api/chat?ws=1":
                    _marks_agent_turns(rt, cfg, pod, row, deadline)
                # The pod sees GET for either read: a handler a GET route serves may branch
                # on its method and take HEAD as its write (a migration's cancel), and a GET
                # is the one method every such handler reads with.
                status, text = rt.pod_api(
                    cfg,
                    pod,
                    verb if write else "GET",
                    normalized,
                    data=(body or "") if write else "",
                    allow_write=write,
                    deadline=deadline,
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

    # ── the pod CLI, where the sandbox cannot reach pods (level 107) ──

    def cli_required(self) -> bool:
        """Whether this host's pod CLI calls must go through :meth:`cli`.

        True only where pods are detached processes (no ``systemd --user``): there a
        sandboxed CLI can neither start a pod outside the sandbox nor read a pod's
        process identity. Elsewhere the app keeps its sandboxed spawn.
        """
        from kiro_crew.apps import pods_cli

        return pods_cli.required()

    async def cli(
        self, args: list[str], *, timeout: int, expected_checkout: str | None = None
    ) -> tuple[int, str, str]:
        """Run ``kirocrew pod <args>`` in the gateway: ``(returncode, stdout, stderr)``.

        Only where :meth:`cli_required` is True, and only for a call
        ``pods_cli.admission`` admits (``ls``, ``status``, ``logs``, ``down`` with
        ``--expect-checkout``, ``up`` with ``--checkout`` and ``--no-token``,
        ``restart`` with *expected_checkout*, which must be the pod's pin). Both
        streams take the app credential pass. *timeout* is 1 to
        ``pods_cli.MAX_TIMEOUT_SECS`` seconds; a call that runs out answers ``-1``.
        Raises :class:`AppPodRefused` with nothing run.
        """
        return await _on_pod_pool(self._cli, args, timeout, expected_checkout)

    def _cli(self, args: Any, timeout: Any, expected_checkout: Any) -> tuple[int, str, str]:
        from kiro_crew.apps import pods_cli
        from kiro_crew.apps.app_redaction import redacted_for_app

        verb = args[0] if isinstance(args, list) and args and isinstance(args[0], str) else ""
        name = args[1] if verb != "ls" and isinstance(args, list) and len(args) > 1 else ""
        shown = f"verb={verb[:16] or '<invalid>'} name={str(name)[:64] or '-'}"
        row = _Row(_OP_CLI, shown)
        try:
            if not pods_cli.required():
                raise _refuse(row, CLI_NOT_REQUIRED, "this host's service manager runs pods")
            refusal = lifecycle_refusal(self._app_name)
            if refusal:
                raise _refuse(row, refusal)
            if type(timeout) is not int or not 1 <= timeout <= pods_cli.MAX_TIMEOUT_SECS:
                raise _refuse(row, INVALID_ARGUMENT, "timeout is not 1 to 600 seconds")
            why = pods_cli.admission(args, expected_checkout)
            if why:
                raise _refuse(row, CLI_NOT_ADMITTED, why)
            argv = list(args)
            if verb == "restart":
                reason = pods_cli.pin_refusal(args[1], str(expected_checkout))
                if reason:
                    raise _refuse(row, CHECKOUT_MISMATCH, reason)
                # Compared again by the child under the pod's lock, before it stops anything.
                argv += ["--expect-checkout", str(expected_checkout)]
            rc, stdout, stderr = pods_cli._spawn_cli(argv, timeout)
            row.resources = f"{shown} rc={rc}"
            row.outcome, row.error = ("allowed", "") if rc == 0 else ("failure", f"rc={rc}")
            return rc, redacted_for_app(stdout), redacted_for_app(stderr)
        except AppPodRefused:
            raise
        except Exception as exc:  # noqa: BLE001 - an unforeseen failure is still one row
            row.outcome, row.error = "failure", type(exc).__name__
            raise AppPodFailed(f"pod cli failed ({type(exc).__name__})") from None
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
        link (:class:`PodSignIn`).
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
            raise _refuse(row, refusal)
        return pod, _checkout(expected_checkout, row)

    async def _require_host_owner(self, request: Any, row: _Row) -> None:
        """Refuse unless *request* is the machine owner's own dashboard session."""
        code = await host_owner_refusal(request, f"{self._app_name}.pod_token")
        if code:
            raise _refuse(row, code)

    def _mint(self, pod: str, expected: str, row: _Row) -> PodSignIn:
        from kiro_crew.pod import read_json
        from kiro_crew.pod import runtime as rt
        from kiro_crew.pod.config import PodConfig
        from kiro_crew.pod.link import browser_origin

        deadline: float | None = None
        try:
            cfg = PodConfig.load()
            with rt.pod_name_mutex(cfg, pod):
                deadline = time.monotonic() + HOLD_BUDGET_SECS
                # The grant again, now the lock is held, as a read takes it.
                refusal = grant_refusal(self._app_name)
                if refusal:
                    raise _refuse(row, refusal)
                _pinned(read_json, cfg, pod, expected, row)
                # The link the owner's browser opens, never the dashboard's host. Asked
                # first, so a refused link mints nothing, and again after the mint, so
                # the gateway generation that minted the token is the one that holds
                # every family the link reaches.
                port = rt.derive_port(cfg, pod)
                browser_origin(cfg, pod, port)
                token = rt.mint_token(cfg, pod, TOKEN_TTL, deadline=deadline)
                base_url = browser_origin(cfg, pod, port)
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
    "CLI_NOT_ADMITTED",
    "CLI_NOT_REQUIRED",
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
    "lifecycle_refusal",
    "host_owner_refusal",
]
