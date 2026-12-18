"""The Dynamic Workflows an app ships for ``ctx.workflows``, and whose runs are whose.

The owner's ruling D13 (option B) gives an app a run of its own: a dedicated seam,
with the ``/api/workflows/*`` routes left refusing every app-owned caller. It runs only
the workflows the manifest declares, as the app, through the same approval, admission
and audit as any run, and it answers only for the runs the app started. This module is
the declaration, the grant and the ownership half; ``workflows_sdk`` is the call.

* **A workflow is a file the app ships.** ``permissions.workflows`` lists ids; the id
  ``<id>`` is the Dynamic Workflow script ``workflows/<id>.py`` beside the app's
  ``app.json``, read by the gateway from the app's own tree (never a source the app
  hands over at run time). An id is 1 to 64 of ``a-z 0-9 -``, starting and ending with
  a letter or digit and never a Windows device name, so it is one plain file name on
  every platform. Anything but a list, an invalid id and a repeat declare nothing, so a
  malformed value grants less.
* **Each id is an entry of the ``workflows`` grant family**, registered explicit-only in
  ``point_grants``: an install approves the declared ids, an update that adds one holds
  it until the owner approves it on the app's page, and a set stored before this host
  knew the key approves none.
* **A run is the app's when its execution context says so.** The seam starts every run
  with ``ExecutionContext.app`` set to the name the gateway gave the app's context; the
  gateway keeps that context on the run's handle and in its durable record, and the
  run's steps are vetted, gated and governed under that app.
* **A step of an app's run holds none of Kiro Crew's own tools.** Every tool on Kiro
  Crew's managed servers acts as the session that calls it, and a step session's key
  names a run, not an app, so no registry would attribute what such a tool starts
  (a subagent, a chat, a cron job, another run) to the app. The step's tool policy
  therefore withholds those servers whole (:func:`withhold_crew_servers`), the shape a
  spec's ``managedToolPolicy.excludeServers`` gives, which every managed server
  enforces on every harness by its own name.
* **What a step calls without a tool is the app's.** The auth middleware attributes a
  step key to its live run's app (:func:`live_step_run_app`, read by
  ``token_auth_callers.derive_caller_app``), so the app's refusals apply to a call from
  the step's own shell too, and a step whose run's owner is unknown is refused.

Nothing here names an app, and nothing holds per-caller state.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions``, and the grant family that stores it.
GRANT_FAMILY = "workflows"

#: The folder beside ``app.json`` that holds an app's workflow scripts.
WORKFLOWS_DIR = "workflows"
#: The most workflow ids one manifest declares; the rest declare nothing.
MAX_DECLARED = 32

_WORKFLOW_ID = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")

#: The session-key prefixes of a workflow run's step sessions, each followed by
#: ``<run_id>:``: per call, pooled worker, unpooled call and memory-scoped worker.
STEP_SESSION_PREFIXES = ("wf:", "wf-pool:", "wf-unpooled:", "wf-worker:")


def valid_workflow_id(value: object) -> bool:
    """Whether *value* is a workflow id: one plain, portable file name stem."""
    from kiro_crew.constants import WINDOWS_DEVICE_STEMS

    return (
        isinstance(value, str)
        and _WORKFLOW_ID.fullmatch(value) is not None
        and value not in WINDOWS_DEVICE_STEMS
    )


def declared_workflows(value: Any) -> list[str]:
    """The workflow ids in a raw ``permissions.workflows`` value, each once, in order.

    Anything but a list declares nothing, an invalid entry is dropped, and past
    :data:`MAX_DECLARED` ids the rest are dropped, so a malformed value grants less.
    """
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for entry in value:
        if valid_workflow_id(entry) and entry not in out:
            out.append(entry)
    return out[:MAX_DECLARED]


def _declared(permissions: Any) -> list[str]:
    """The ids a manifest's ``permissions`` (parsed or a raw dict) declare."""
    if isinstance(permissions, dict):
        return declared_workflows(permissions.get(GRANT_FAMILY))
    return declared_workflows(getattr(permissions, GRANT_FAMILY, None))


def workflows_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return {GRANT_FAMILY: _declared(permissions)}


def workflows_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``workflowsGrant`` key of an app row, absent when nothing is declared.

    ``approved`` lists the declared ids the owner's approved set holds, the only ones
    the seam runs; ``staged`` the declared ones it does not, which the detail page
    offers for approval.
    """
    permissions = (
        manifest.get("permissions")
        if isinstance(manifest, dict)
        else getattr(manifest, "permissions", None)
    )
    declared = _declared(permissions)
    if not declared:
        return {}
    # Deferred: the facade's family imports ``point_grants``, which reaches this module.
    from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415

    approved_set = set(staged_app_grants(name, GRANT_FAMILY, lambda: declared))
    approved = [w for w in declared if w in approved_set]
    staged = [w for w in declared if w not in approved_set]
    return {"workflowsGrant": {"approved": approved, "staged": staged}}


def workflow_source_path(app_root: Path, workflow_id: str) -> Path:
    """Where *workflow_id*'s script sits under *app_root*."""
    return app_root / WORKFLOWS_DIR / f"{workflow_id}.py"


def read_workflow_source(app_name: str, workflow_id: str) -> str | None:
    """The script of *app_name*'s shipped workflow *workflow_id*, or ``None``. Blocking.

    Read from the app's own tree (the shipped package of a built-in, else its folder
    under the apps root) at ``workflows/<id>.py``, through the gateway's no-link read:
    a link at the file, a hardlinked or non-regular file, a descriptor whose real path
    leaves the app's tree, a sensitive path, a file over the engine's script limit and
    one that is not UTF-8 all answer ``None``.
    """
    if not valid_workflow_id(workflow_id):
        return None
    from kiro_crew import hooks
    from kiro_crew.apps.execution import shipped_builtin_app_root
    from kiro_crew.apps.manager import app_dir
    from kiro_crew.workflows.validate import MAX_SCRIPT_BYTES

    try:
        root = (shipped_builtin_app_root(app_name) or app_dir(app_name)).resolve(strict=True)
        raw = hooks.safe_read_file_bytes_nolink(
            str(workflow_source_path(root, workflow_id)),
            str(root),
            max_bytes=MAX_SCRIPT_BYTES,
            within_root_is_canonical=True,
        )
    except (OSError, ValueError, hooks.FileTooLargeError):
        logger.warning("app %s: workflow %s could not be read", app_name, workflow_id)
        return None
    if raw is None:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def run_app(handle: Any) -> str | None:
    """The app a run's handle names as its own: ``""`` for none, ``None`` when unreadable.

    The app is the one the run's execution context carries (``ExecutionContext.app``),
    which the gateway set when the run started and keeps for its life. A run with no
    execution context is a run nobody attributed to an app.
    """
    execution = getattr(handle, "execution_context", None)
    if execution is None:
        return ""
    app = getattr(execution, "app", None)
    return app if isinstance(app, str) else None


def is_step_session_key(session_key: object) -> bool:
    """Whether *session_key* has the shape of a workflow run's step session."""
    return isinstance(session_key, str) and session_key.startswith(STEP_SESSION_PREFIXES)


def _step_run_id(session_key: str) -> str:
    """The run id a step session key names, or ``""`` when it names none."""
    parts = session_key.split(":", 2)
    return parts[1] if len(parts) == 3 else ""


def live_step_run_app(registry: Any, session_key: str) -> str | None:
    """The app whose LIVE run *session_key* is a step of, from the run registry alone.

    ``""`` for a key that is not a step session's, and for a step of a running run no app
    started. ``None`` when the key names no run, the registry holds no such run or cannot
    be read, or the run's owner cannot be read: the registry never evicts a running run,
    so a step whose run it does not hold is no live step, and its owner is unknown. Reads
    memory only, so the auth middleware may call it on the event loop.
    """
    if not is_step_session_key(session_key):
        return ""
    run_id = _step_run_id(session_key)
    if not run_id:
        return None
    try:
        handle = registry.get(run_id)
    except Exception:  # noqa: BLE001 - an unreadable registry is no answer
        logger.warning("workflow step %s: the run registry could not be read", session_key)
        return None
    return run_app(handle) if handle is not None else None


def step_session_app(workflow_service: Any, session_key: str) -> str | None:
    """The app whose run *session_key* is a step of: ``""`` for none, ``None`` for unknown.

    ``""`` for a key that is not a step session's, and for a step of a run no app
    started. The run is read from the gateway's live registry, and from its durable
    record once it has left the registry. A step key whose run id cannot be read, a
    registry that raises and a record that cannot be read answer ``None``. Blocking (the
    record read); call it off the event loop.
    """
    if not is_step_session_key(session_key):
        return ""
    run_id = _step_run_id(session_key)
    if not run_id:
        return None
    try:
        registry = getattr(workflow_service, "registry", None)
        handle = registry.get(run_id) if registry is not None else None
    except Exception:  # noqa: BLE001 - an unreadable registry is no answer
        logger.warning("workflow step %s: the run registry could not be read", session_key)
        return None
    if handle is not None:
        return run_app(handle)
    from kiro_crew.workflow_memory import read_binding

    try:
        row = read_binding(run_id)
    except Exception:  # noqa: BLE001 - an unreadable record is no answer
        logger.warning("workflow step %s: the run record could not be read", session_key)
        return None
    if row is None:
        return ""
    execution = row.get("execution_context")
    app = execution.get("app", "") if isinstance(execution, dict) else None
    return app if isinstance(app, str) else None


def withhold_crew_servers() -> dict[str, Any]:
    """The tool policy of a step of an app's run: every Kiro Crew managed server withheld.

    Each server is answered an empty ``include`` list, the answer a spec's
    ``managedToolPolicy.excludeServers`` gets: that server lists nothing and refuses
    every call.
    """
    from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

    return {"include": {server: [] for server in KIROCREW_BIN_MCP_SERVERS}}


def step_session_keys(run_id: str) -> tuple[str, ...]:
    """The key prefixes a run's step sessions sit under, bound to its admitted budget."""
    return tuple(f"{prefix}{run_id}" for prefix in STEP_SESSION_PREFIXES)


__all__ = [
    "GRANT_FAMILY",
    "MAX_DECLARED",
    "STEP_SESSION_PREFIXES",
    "WORKFLOWS_DIR",
    "declared_workflows",
    "is_step_session_key",
    "live_step_run_app",
    "read_workflow_source",
    "run_app",
    "step_session_app",
    "step_session_keys",
    "valid_workflow_id",
    "withhold_crew_servers",
    "workflow_source_path",
    "workflows_grant_entries",
    "workflows_grant_row",
]
