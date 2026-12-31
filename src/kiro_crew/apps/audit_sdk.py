"""Audit SDK — the app-facing half of the security event log.

An app that acts on the user's behalf against something outside the machine makes
decisions worth reconstructing later: it refused a write because the remote said
no, it published a document, it declined a path as sensitive. Those belong in the
same append-only SEL log the gateway's own decisions land in, or "who changed what,
and what was refused" is answerable for the gateway and unanswerable for the app
half of the same operation.

Before this seam the only route was ``from kiro_crew.sel import sel`` — a
built-in-only surface, so an installed app pinned to it breaks silently when the
wheel moves. Unlike the redaction seam there was no copy-it alternative: an app
cannot write this log itself, so the absence was not a drifting control but a
missing one.

**Attribution is SDK-minted, never a parameter.** ``caller_identity`` is derived
from the app name the context was built with, so there is no ``caller=`` argument
to pass the wrong value into — the common way attribution goes wrong is a caller
that copies the wrong constant, and that is closed. This mirrors ``job_sdk``'s
checkpoint rule: a fact the SDK owns needs no sanitizing.

It is **cooperative, not unforgeable**, and the distinction matters for anyone
reading a row as evidence. Hook code runs inside the gateway process with full
filesystem access, so an app can construct ``AuditSDK("other-app")`` directly, or
reach ``sel()`` itself, and write whatever it likes. What this seam removes is the
accidental misattribution; a deliberate one is already outside what an in-process
API can prevent, and the boundary that would prevent it is process isolation.

**Spawned backends.** Inside a spawned app backend ``sel()`` is the client for the
gateway's ``_sel`` route (``apps/sel_client.py``): the backend holds no SEL key, and
the gateway signs the row as ``app:<name>``. The operation is normalized and the row is
kept: every character outside ``[A-Za-z0-9_.-]`` becomes ``_``, the result is clipped to
64 characters, and an empty one is stored as ``unnamed``.

**Best-effort.** ``record`` swallows a write failure: an audit sink that is full or
unwritable must not take down the operation it only describes, and an app that let
it raise would fail a user's publish because logging failed.

**Fail-closed when the row gates the action** (seam level 17). ``record_or_raise``
writes the same row synchronously and raises when it did not land, for an action that
must not run unrecorded: an unattended agent launch, a tool call no person sees, a git
run over the user's repository. It takes no attribution parameter either, and it
writes only under the name the gateway gave the app (``ctx.audit``, or a spawned
backend's ``KIROCREW_APP_NAME``): a writer built for a name the app chose itself
refuses it, so no public spelling writes a fail-closed row as another app.

**The tool row** (seam level 92). ``record_tool_invocation`` writes the
``tool_invocation`` row ``serve_mcp_tools`` writes for each call (caller ``app:<name>``,
source ``mcp``, downstream ``<name>:<server>``), for an app that runs its own stdio loop.
Every row it writes, critical or not, is written only under the name the gateway gave
the app. A writer that is not gateway-named arises for real in one case: an app's MCP
server whose data home is not the gateway's, where ``backend_sdk.audit`` names no app.
That process's log is another data home's, so a row written there would land in another
gateway's log or create a stray data home; it writes nothing instead, and a critical row
raises ``LookupError`` so the call it gates is refused. This is cooperative too: it
closes the accidental misattribution, not a deliberate one.

**``outcome`` is not narrowed to a vocabulary.** The gateway's own writers use
``denied``, ``allowed``, ``ok``, ``completed``, ``rejected`` and more, and nothing
filters the log by outcome, so constraining an app to a subset would make its rows
less precise than its siblings' — and rewriting an unrecognised value would
mislabel the very fact being recorded.

It IS redacted and clipped — but in ``log_api_access``, not here. That is a
deliberate placement: this seam is what turns ``outcome`` from an in-tree constant
into caller text, and the fix belongs at the boundary every filler crosses rather
than in one SDK that happens to notice. Redaction is the identity function on every
real outcome spelling, so no existing row changes, and the log is append-only and
served over ``/api/sel/events``, so a secret landing there has no recovery path.
Narrowing to a vocabulary would have been a different and worse move; scrubbing is
not.
"""

from __future__ import annotations

import logging

from ..sel import sel

logger = logging.getLogger(__name__)

#: Writer method -> the App Kit seam level that publishes it, for each method added
#: after ``record``. An app reaches the writer as ``ctx.audit`` or through
#: ``backend_sdk.audit_log``, so the adoption pin tool counts a tree's mention of one
#: in any of its files, whichever package it names, at that level.
METHOD_LEVELS: dict[str, int] = {"record_or_raise": 17, "record_tool_invocation": 92}

_NOT_NAMED = (
    "a tool audit row is written only under the name the gateway gave the app "
    "(ctx.audit, or audit_log() with no name in a spawned backend or in an MCP "
    "server on the gateway's data home)"
)


def _tool_row_problem(
    tool: object,
    outcome: object,
    server: object,
    tool_kind: object,
    request_id: object,
    error: object,
) -> TypeError | ValueError | None:
    """Why the tool row's arguments cannot be written, or ``None``.

    The answer names a parameter, never a value: the values are caller text that has
    not been through the log's redaction.
    """
    for name, value in (("tool", tool), ("outcome", outcome), ("server", server)):
        if not isinstance(value, str):
            return TypeError(f"{name} must be a string")
        if not value.strip():
            return ValueError(f"{name} must not be empty")
    for name, value in (("tool_kind", tool_kind), ("error", error)):
        if not isinstance(value, str):
            return TypeError(f"{name} must be a string")
    if isinstance(request_id, bool) or not isinstance(request_id, (str, int)):
        return TypeError("request_id must be a string or an int")
    return None


class AuditSDK:
    """App-scoped writes to the security event log.

    Reached as ``ctx.audit``. Requires no permission: an app cannot use it to
    obtain anything, only to state what it did, and an app unable to audit would
    simply not audit — leaving the gap this seam closes.
    """

    def __init__(self, app_name: str, *, named_by_gateway: bool = False) -> None:
        self._app_name = app_name
        #: `app:<name>` matches how `cron_sdk` tags ownership, so one convention
        #: identifies app-originated rows across cron jobs and audit events.
        self._caller = f"app:{app_name}"
        #: Whether the gateway chose *app_name* (the context it built, or the name it
        #: set on a spawned backend) rather than the app. Only then may a fail-closed
        #: row be written.
        self._named_by_gateway = named_by_gateway

    def record(
        self,
        operation: str,
        outcome: str,
        *,
        resources: str = "",
        error: str = "",
    ) -> None:
        """Append one event. Never raises.

        ``operation`` is the app's own verb (``"publish"``, ``"pull"``); it is
        prefixed with the app name so two apps cannot collide on a bare
        ``"publish"``. Use this for the ordinary case — every permission decision
        and every write worth reconstructing.

        ``outcome`` keeps whatever word the app chose (see the module docstring).
        Every field an app fills here is redacted downstream by `log_api_access`,
        so this method adds no scrubbing of its own.
        """
        try:
            sel().log_api_access(
                caller=self._caller,
                operation=f"{self._app_name}.{operation}",
                outcome=outcome,
                source="app",
                resources=resources,
                error=error,
            )
        except Exception:
            # Best-effort: auditing must not break the operation it describes.
            #
            # `operation` is deliberately NOT interpolated. It is app-supplied text,
            # and on this branch the SEL write is what just failed -- so the value
            # never went through the scrubbing `log_api_access` applies, while this
            # line does reach `gateway.log`. A credential an app put in its verb
            # would persist there, in a file the SEL redaction never covers. The app
            # name is a manifest identifier and is safe to name; the app knows which
            # of its own calls failed from its own flow, as no traceback is logged.
            #
            # Warning, not debug: in a spawned backend the key is hidden and the row goes
            # through the gateway route, so a failure here is a lost audit row the
            # operator must be able to see. No traceback: the line reaches the same log.
            logger.warning("app %s: audit emit failed", self._app_name)

    def record_or_raise(
        self,
        operation: str,
        outcome: str,
        *,
        resources: str = "",
        error: str = "",
    ) -> None:
        """Append the event :meth:`record` would, synchronously, or raise.

        For an action that must not run unrecorded: write this first and refuse the
        action when it raises. The row is the one ``record`` writes (``app:<name>``,
        ``<name>.<operation>``, source ``app``, every field redacted), written with the
        security event log's ``critical`` flag, so the write's own error (an
        ``OSError`` when the log is unwritable or this process cannot open it, or, in
        a spawned backend, the route client's ``SelClientError`` when the gateway did
        not take the row) propagates instead of being dropped. It blocks on the write, so call it from a
        worker thread in an event-loop handler.

        Raises ``LookupError`` before writing when the app chose this writer's name
        (``backend_sdk.audit_log(app_name=...)`` naming an app other than the one the
        gateway spawned): a fail-closed row is attributed only to the app the gateway
        named.
        """
        if not self._named_by_gateway:
            raise LookupError(
                f"app {self._app_name}: a fail-closed audit row is written only under the "
                "name the gateway gave the app (ctx.audit, or audit_log() with no name in "
                "a spawned backend)"
            )
        sel().log_api_access(
            caller=self._caller,
            operation=f"{self._app_name}.{operation}",
            outcome=outcome,
            source="app",
            resources=resources,
            error=error,
            critical=True,
        )

    def record_tool_invocation(
        self,
        tool: str,
        outcome: str,
        *,
        server: str,
        tool_kind: str = "",
        request_id: str | int = "",
        error: str = "",
        critical: bool = False,
    ) -> None:
        """Append the ``tool_invocation`` row for one call to the app's own MCP server.

        The row ``serve_mcp_tools`` writes for a call: caller ``app:<name>``, source
        ``mcp``, ``tool`` as the operation, downstream ``<name>:<server>``, with
        ``outcome``, ``tool_kind``, ``request_id`` and ``error`` as given. The log's
        writer redacts every one of those fields (``error`` is also clipped), so this
        method adds no scrubbing of its own, as :meth:`record` adds none.

        It writes only under the name the gateway gave the app (``ctx.audit``, or
        ``audit_log()`` with no name). For any other writer it writes nothing: with
        ``critical=True`` it raises ``LookupError`` before writing, and otherwise it
        returns. ``critical=True`` is audit-or-deny: the row is written synchronously and
        the write's own error propagates, so write it before the call runs and refuse the
        call when it raises; a ``tool``, ``outcome`` or ``server`` that is not a
        non-empty string, or another argument of the wrong type, raises ``TypeError`` or
        ``ValueError`` there too. Without it the method never raises. It blocks on a
        critical write, so call it from a worker thread in an event-loop handler.
        """
        if not self._named_by_gateway:
            if critical:
                raise LookupError(f"app {self._app_name}: {_NOT_NAMED}")
            # The name is NOT interpolated on this branch: the app chose it, so it is
            # caller text, where the other branches name a manifest identifier.
            logger.debug("tool audit row not written: the writer is not gateway-named")
            return
        problem = _tool_row_problem(tool, outcome, server, tool_kind, request_id, error)
        if problem is not None:
            if critical:
                raise problem
            logger.debug("app %s: tool audit row not written: %s", self._app_name, problem)
            return
        if critical:
            self._write_tool_row(tool, outcome, server, tool_kind, request_id, error, True)
            return
        try:
            self._write_tool_row(tool, outcome, server, tool_kind, request_id, error, False)
        except Exception:
            # Best-effort, as in `record`: no caller field is interpolated, because on
            # this branch the write that redacts them is what just failed.
            logger.debug("app %s: tool audit emit failed", self._app_name, exc_info=True)

    def _write_tool_row(
        self,
        tool: str,
        outcome: str,
        server: str,
        tool_kind: str,
        request_id: str | int,
        error: str,
        critical: bool,
    ) -> None:
        sel().log_tool_invocation(
            session_key=self._caller,
            source="mcp",
            tool_name=tool,
            tool_kind=tool_kind,
            outcome=outcome,
            request_id=request_id,
            downstream_service=f"{self._app_name}:{server}",
            error=error,
            critical=critical,
        )
