"""``ctx.workflows``: an app runs the Dynamic Workflows it ships, as itself (seam level 35).

The owner's ruling D13 (option B) is: a dedicated seam, with the HTTP routes untouched,
so ``/api/workflows/*`` keeps refusing every app-owned caller; the seam runs only the
workflows the manifest declares, as the app, through the same approval, admission and
audit as any run; the app reads and cancels only the runs it started; and the grant is
shown at install. So this seam:

* is a declared grant: ``permissions.workflows``, the ids of the scripts the app ships
  at ``workflows/<id>.py`` (:mod:`kiro_crew.apps.app_workflows`), shown at the trust
  prompt, disclosed before a store install and printed in the CLI's install summary.
  Each id is an entry of the explicit-only ``workflows`` grant family, so an update
  that adds one holds it until the owner approves it on the app's page.
* is checked by the host on every start: the live manifest must still declare the id,
  the owner's sealed enable must stand (``host_exec_grants.host_exec_granted``) and the
  approved set must hold the id, each read fresh; any of them unreadable refuses.
* runs the script the gateway reads from the app's own tree, never one the app passes,
  through ``WorkflowService.start``: the engine's validation and ceilings, Shared Crew
  fair admission (charged to the app's bounded system principal, as an app's spawn
  is), the task queue and the run's SEL rows, as any run. The run carries the app in
  its execution context, so each step is vetted against ``capabilities.spawn`` under
  the app's profile, its tool calls are judged by the gate under that profile
  (``POLICY ∩ PROFILE``, tightest wins), and its sessions hold none of Kiro Crew's
  own tools, so nothing a step starts runs outside the app's governance
  (``app_workflows.withhold_crew_servers``).
* answers ``status``, ``result`` and ``cancel`` only for a run whose execution context
  names this app and whose author is ``app:<name>``, which is how the seam starts every
  run; another app's run, a person's run (a rerun a person started from one of the
  app's runs included) and a run whose owner cannot be read are refused.

Every refusal writes one Security Event Log denial row, caller ``app:<name>``, source
``app_context``; an admitted start and an admitted cancel write one ``allowed`` row
naming the run. The answers the app gets are detached copies with credentials and
exfiltration URLs redacted, as the workflow routes redact theirs. The SDK is not a
boundary against the app's own in-gateway Python; it is the public, governed door.
Nothing here names an app, and nothing holds per-caller state.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, replace
from typing import Any

from kiro_crew.apps import app_workflows as catalog

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions``, and the grant family that stores it.
PERMISSION = catalog.GRANT_FAMILY

#: ``refused`` for a workflow id, ``args``, name or run id of the wrong type or size.
INVALID_ARGUMENTS = "invalid_arguments"
#: ``refused`` when the live manifest does not declare the workflow, or cannot be read.
NOT_DECLARED = "not_declared"
#: ``refused`` when the owner's enable marker is absent, or the grant cannot be read.
NOT_ENABLED = "not_enabled"
#: ``refused`` when the workflow is declared and the owner has not approved it.
NOT_APPROVED = "not_approved"
#: ``refused`` when the app's tree holds no readable script for the workflow.
WORKFLOW_UNAVAILABLE = "workflow_unavailable"
#: ``refused`` when the gateway runs no workflow service.
SERVICE_UNAVAILABLE = "service_unavailable"
#: ``refused`` when Shared Crew fair admission refused the run.
ADMISSION_REFUSED = "admission_refused"
#: ``refused`` when the service did not start the run; ``error`` says why.
START_FAILED = "start_failed"
#: ``refused`` when no run has the id.
RUN_NOT_FOUND = "run_not_found"
#: ``refused`` for a run this app did not start.
NOT_OWN_RUN = "not_own_run"
#: ``refused`` for a run whose owner cannot be read.
OWNERSHIP_UNKNOWN = "ownership_unknown"

#: The most ``args`` one run takes, serialized as JSON, in UTF-8 bytes.
MAX_ARGS_BYTES = 256 * 1024
#: The longest run name.
MAX_NAME_CHARS = 200
#: The longest ``error`` text a refused start hands back.
MAX_ERROR_CHARS = 2000

_RUN_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")


@dataclass(frozen=True)
class AppWorkflowRun:
    """What a ``ctx.workflows`` call answered.

    ``refused`` is ``""`` when the call was admitted. ``snapshot`` is the run as the
    workflow routes show it (``status``: without its event stream; ``result``: with it
    and the result), detached and redacted. ``cancelled`` is whether a cancel stopped a
    running run. ``error`` is a refused start's reason, redacted.
    """

    run_id: str = ""
    workflow: str = ""
    snapshot: dict[str, Any] | None = None
    cancelled: bool = False
    refused: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        """Whether the call was admitted."""
        return not self.refused


def _audit(app_name: str, operation: str, outcome: str, *, resource: str, error: str) -> None:
    """One SEL row for one decision. Best effort: the decision stands either way. Blocking."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation=f"app_workflow_{operation}",
            outcome=outcome,
            source="app_context",
            resources=resource[:200],
            error=error,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.warning("app %s: a workflow %s could not be audited", app_name, operation)


def _granted(app_name: str) -> tuple[str, tuple[str, ...], frozenset[str]]:
    """``(refusal, declared, approved)`` for *app_name* now. Blocking; fails closed.

    The live manifest first, then the owner's sealed enable marker, then the approved
    set, each read fresh.
    """
    try:
        from kiro_crew.apps import host_exec_grants
        from kiro_crew.apps.manager import get_app_manifest, staged_app_grants

        manifest = get_app_manifest(app_name)
        declared = (
            catalog.declared_workflows(getattr(manifest.permissions, PERMISSION, None))
            if manifest is not None
            else []
        )
        if not declared:
            return NOT_DECLARED, (), frozenset()
        if not host_exec_grants.host_exec_granted(app_name):
            return NOT_ENABLED, tuple(declared), frozenset()
        approved = frozenset(staged_app_grants(app_name, PERMISSION, lambda: declared))
        return "", tuple(declared), approved & frozenset(declared)
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        logger.warning("app %s: the workflow grant could not be read", app_name)
        return NOT_ENABLED, (), frozenset()


def _encoded_args(args: object) -> str | None:
    """*args* as a JSON object, or ``None`` when it is not one or is too large."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None
    try:
        text = json.dumps(args, allow_nan=False)
    except (TypeError, ValueError):
        return None
    return text if len(text.encode("utf-8")) <= MAX_ARGS_BYTES else None


def _valid_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and len(name) <= MAX_NAME_CHARS
        and all(ch.isprintable() for ch in name)
    )


def _redacted_text(text: str) -> str:
    """*text* with credentials and exfiltration URLs replaced, cut to the error limit."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls
    from kiro_crew.security.redaction_switch import always_scan

    # An app is never the owner alone, so no owner view may stand the pass down.
    with always_scan():
        cleaned, _ = redact_exfiltration_urls(text)
        cleaned, _ = redact_credentials(cleaned)
    return cleaned[:MAX_ERROR_CHARS]


def _redacted_snapshot(text: str) -> dict[str, Any]:
    """A run snapshot's JSON *text*, parsed and redacted as the workflow routes do. Blocking."""
    from kiro_crew.dashboard.handlers.workflows import _redact_obj
    from kiro_crew.security.redaction_switch import always_scan

    # The routes' own pass, keys included, in full whatever the owner's setting.
    with always_scan():
        redacted = _redact_obj(json.loads(text))
    return redacted if isinstance(redacted, dict) else {}


def _app_execution(app_name: str) -> Any:
    """The execution context of a run *app_name* starts: the floor carrier, as the app's.

    The carrier a run with no launching session captures (``capture_execution``), with
    the app named, so the run is governed and recorded as the app's.
    """
    from kiro_crew.workflow_memory import capture_execution

    return replace(capture_execution(), app=app_name)


def _state_attr(host: Any, name: str) -> Any:
    getter = getattr(host, "get", None)
    state = getter("state") if callable(getter) else None
    return getattr(state, name, None) if state is not None else None


class AppWorkflowsSDK:
    """``ctx.workflows`` for one app, whose name the gateway gave its context."""

    __slots__ = ("_app", "_host")

    def __init__(self, app_name: str, host: Any) -> None:
        """*host* is the gateway's Application, whose state holds the workflow service."""
        if not isinstance(app_name, str) or not app_name:
            raise ValueError("a workflows SDK needs the app's name")
        self._app = app_name
        self._host = host

    @property
    def app_name(self) -> str:
        return self._app

    def _service(self) -> Any:
        return _state_attr(self._host, "workflow_service")

    async def _refuse(
        self, operation: str, code: str, *, resource: str = "", error: str = "", **fields: Any
    ) -> AppWorkflowRun:
        await asyncio.to_thread(
            _audit, self._app, operation, "denied", resource=resource, error=code
        )
        return AppWorkflowRun(refused=code, error=error, **fields)

    async def workflows(self) -> tuple[str, ...]:
        """The workflow ids this app may run now, in the manifest's order.

        Empty when the app may run none: not declared, not enabled or none approved.
        """
        refused, declared, approved = await asyncio.to_thread(_granted, self._app)
        if refused:
            return ()
        return tuple(w for w in declared if w in approved)

    async def run(
        self, workflow: str, *, args: dict[str, Any] | None = None, name: str = ""
    ) -> AppWorkflowRun:
        """Start the app's shipped workflow *workflow* as a background run.

        *args* is the script's ``ctx.args``, a JSON object of at most
        :data:`MAX_ARGS_BYTES`; *name* names the run (the script's ``META["name"]``
        when empty). Answers the new ``run_id``, or ``refused`` (and, for a start the
        service refused, ``error``). Never raises for a refusal.
        """
        app = self._app
        encoded = _encoded_args(args)
        if not catalog.valid_workflow_id(workflow) or encoded is None or not _valid_name(name):
            return await self._refuse("run", INVALID_ARGUMENTS)
        resource = f"workflow={workflow}"
        refused, declared, approved = await asyncio.to_thread(_granted, app)
        if not refused and workflow not in declared:
            refused = NOT_DECLARED
        if not refused and workflow not in approved:
            refused = NOT_APPROVED
        if refused:
            return await self._refuse("run", refused, resource=resource, workflow=workflow)
        source = await asyncio.to_thread(catalog.read_workflow_source, app, workflow)
        if source is None:
            return await self._refuse(
                "run", WORKFLOW_UNAVAILABLE, resource=resource, workflow=workflow
            )
        service = self._service()
        if service is None:
            return await self._refuse(
                "run", SERVICE_UNAVAILABLE, resource=resource, workflow=workflow
            )
        from kiro_crew.shared_crew.admission_entry import admit_app_workflow_run
        from kiro_crew.shared_crew.containment import principal_scope

        admission = await admit_app_workflow_run(service, app)
        if admission.rejected:
            reason = admission.reason.value if admission.reason is not None else ""
            return await self._refuse(
                "run", ADMISSION_REFUSED, resource=resource, error=reason, workflow=workflow
            )
        out: Any
        try:
            with principal_scope(None if admission.work is None else admission.work.budget_key):
                out = await service.start(
                    source,
                    name=name,
                    args=json.loads(encoded),
                    author=f"app:{app}",
                    execution_context=_app_execution(app),
                )
        except Exception:  # noqa: BLE001 - a start that raised started nothing
            logger.warning("app %s: workflow %s could not be started", app, workflow)
            out = {"error": "the workflow service could not start the run"}
        except BaseException:
            await admission.abandon()
            raise
        run_id = out.get("run_id") if isinstance(out, dict) else None
        if not isinstance(run_id, str) or not run_id:
            # Nothing started, so the slot goes back.
            await admission.abandon()
            error = str(out.get("error") or "") if isinstance(out, dict) else ""
            return await self._refuse(
                "run",
                START_FAILED,
                resource=resource,
                error=await asyncio.to_thread(_redacted_text, error),
                workflow=workflow,
            )
        await admission.attach_child(run_id, also=catalog.step_session_keys(run_id))
        await asyncio.to_thread(
            _audit, app, "run", "allowed", resource=f"{resource} run={run_id}", error=""
        )
        return AppWorkflowRun(run_id=run_id, workflow=workflow)

    def _ownership(self, service: Any, run_id: str) -> str:
        """``""`` when *run_id* is a run this app started, else the refusal code."""
        try:
            registry = getattr(service, "registry", None)
            handle = registry.get(run_id) if registry is not None else None
        except Exception:  # noqa: BLE001 - an unreadable registry is no ownership
            return OWNERSHIP_UNKNOWN
        if handle is None:
            return RUN_NOT_FOUND
        owner = catalog.run_app(handle)
        if owner is None:
            return OWNERSHIP_UNKNOWN
        if owner != self._app:
            return NOT_OWN_RUN
        # A run the seam started also names the app as its author. A person's rerun of
        # one keeps the app's execution context, and its governance, but not the author,
        # so it is that person's run.
        author = getattr(handle, "author", None)
        if not isinstance(author, str):
            return OWNERSHIP_UNKNOWN
        return "" if author == f"app:{self._app}" else NOT_OWN_RUN

    async def _own_run(self, operation: str, run_id: object) -> tuple[Any, AppWorkflowRun | None]:
        """The workflow service when *run_id* is this app's run, else the refusal."""
        if not isinstance(run_id, str) or _RUN_ID.fullmatch(run_id) is None:
            return None, await self._refuse(operation, INVALID_ARGUMENTS)
        resource = f"run={run_id}"
        service = self._service()
        if service is None:
            return None, await self._refuse(
                operation, SERVICE_UNAVAILABLE, resource=resource, run_id=run_id
            )
        refused = self._ownership(service, run_id)
        if refused:
            return None, await self._refuse(operation, refused, resource=resource, run_id=run_id)
        return service, None

    async def _snapshot(self, operation: str, run_id: str, *, events: bool) -> AppWorkflowRun:
        service, refusal = await self._own_run(operation, run_id)
        if refusal is not None:
            return refusal
        try:
            snapshot = service.result(run_id) if events else service.status(run_id)
        except Exception:  # noqa: BLE001 - a run that cannot be read is not answered
            logger.warning("app %s: workflow run %s could not be read", self._app, run_id)
            snapshot = None
        if not isinstance(snapshot, dict):
            return await self._refuse(
                operation, RUN_NOT_FOUND, resource=f"run={run_id}", run_id=run_id
            )
        # Serialized on the loop, which owns the registry, so the copy the worker
        # redacts is the app's own and never the live record.
        text = json.dumps(snapshot, default=str)
        return AppWorkflowRun(
            run_id=run_id, snapshot=await asyncio.to_thread(_redacted_snapshot, text)
        )

    async def status(self, run_id: str) -> AppWorkflowRun:
        """This app's run *run_id*: its status, phase and progress, without events."""
        return await self._snapshot("status", run_id, events=False)

    async def result(self, run_id: str) -> AppWorkflowRun:
        """This app's run *run_id* in full: its event stream, and its result once done."""
        return await self._snapshot("result", run_id, events=True)

    async def cancel(self, run_id: str) -> AppWorkflowRun:
        """Cancel this app's run *run_id*; ``cancelled`` is whether a running run stopped."""
        service, refusal = await self._own_run("cancel", run_id)
        if refusal is not None:
            return refusal
        try:
            cancelled = bool(await service.cancel(run_id))
        except Exception:  # noqa: BLE001 - a cancel that raised stopped nothing it can name
            logger.warning("app %s: workflow run %s could not be cancelled", self._app, run_id)
            cancelled = False
        await asyncio.to_thread(
            _audit,
            self._app,
            "cancel",
            "allowed",
            resource=f"run={run_id} cancelled={str(cancelled).lower()}",
            error="",
        )
        return AppWorkflowRun(run_id=run_id, cancelled=cancelled)


__all__ = [
    "ADMISSION_REFUSED",
    "INVALID_ARGUMENTS",
    "MAX_ARGS_BYTES",
    "MAX_ERROR_CHARS",
    "MAX_NAME_CHARS",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "NOT_OWN_RUN",
    "OWNERSHIP_UNKNOWN",
    "PERMISSION",
    "RUN_NOT_FOUND",
    "SERVICE_UNAVAILABLE",
    "START_FAILED",
    "WORKFLOW_UNAVAILABLE",
    "AppWorkflowRun",
    "AppWorkflowsSDK",
]
