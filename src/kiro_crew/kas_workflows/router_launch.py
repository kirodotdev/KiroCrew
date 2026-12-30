"""The KAS workflow router's launch: the checks before it, and the run's start.

Each function here whose first parameter is ``self`` is a
:class:`~kiro_crew.kas_workflows.router.KasWorkflowRouter` method: the class binds it
by name (``start_in_session = _r_launch.start_in_session``), so it reads and writes the
router's own state, and a patch of the method on the class or on an instance reaches
every caller. Nothing here redacts: a :class:`KasWorkflowError` carries KAS's text as it
came, and the dashboard redacts it at its boundary.
"""

from __future__ import annotations

import weakref
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from kiro_crew.kas_workflows import router_gate as _r_gate
from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.mirror import MAX_RUN_ID_CHARS
from kiro_crew.kas_workflows.router_base import (
    MAX_DEFINITION_BYTES,
    KasWorkflowError,
    RunOrigin,
    WorkflowLaunch,
)

if TYPE_CHECKING:
    from kiro_crew.kas_workflows.router import KasWorkflowRouter

#: Inputs a launch may carry, and the longest launch field (cwd, label, model,
#: effort, an input's name or value). Refused past either, never cut.
MAX_LAUNCH_INPUTS = 64
_MAX_LAUNCH_FIELD_CHARS = 4096

#: Launches remembered as unsettled (:func:`has_unsettled_launch`). None is dropped for a
#: newer one, whose chat could then be discarded with its run: past it a launch is refused.
MAX_UNSETTLED_LAUNCHES = 1024


def launch_request(
    self: KasWorkflowRouter,
    cwd: str,
    source: str,
    inputs: Mapping[str, str],
    *,
    run_label: str | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> WorkflowLaunch:
    """The launch for :func:`start_in_session`, or :class:`KasWorkflowError` past a bound.

    Keeps nothing: the caller starts the launch it gets back, or drops it.
    *model* / *effort* become the run's default for its steps (a step's own
    override still wins; KAS ``_kiro/workflow/new`` ``modelId`` /
    ``effortLevel``).
    """
    if not source:
        raise KasWorkflowError("A workflow source is required.")
    if len(source) > MAX_DEFINITION_BYTES:
        raise KasWorkflowError("The workflow source is too long.")
    fields = (cwd, run_label or "", model or "", effort or "")
    if any(len(text) > _MAX_LAUNCH_FIELD_CHARS for text in fields):
        raise KasWorkflowError("A workflow launch field is too long.")
    if len(inputs) > MAX_LAUNCH_INPUTS or any(
        len(str(k)) > _MAX_LAUNCH_FIELD_CHARS or len(str(v)) > _MAX_LAUNCH_FIELD_CHARS
        for k, v in inputs.items()
    ):
        raise KasWorkflowError("The workflow inputs are too many or too long.")
    return WorkflowLaunch(
        cwd=cwd,
        source=source,
        inputs=dict(inputs),
        run_label=run_label,
        model=model or None,
        effort=effort or None,
    )


async def start_in_session(
    self: KasWorkflowRouter,
    runtime: Any,
    session_id: str,
    launch: WorkflowLaunch,
    *,
    owners: bool = True,
) -> dict[str, Any]:
    """Create and start *launch*'s run with *session_id* as its parent.

    *owners*: the machine's owner launched it, so its steps take the chat's mode;
    a teammate's take none, whatever turn the chat runs.

    Refused before anything is sent, so with no run to look for: a dead process, and a
    launch past :data:`MAX_UNSETTLED_LAUNCHES`."""
    try:
        params = wire.new_run_params(
            source=launch.source,
            parent_session_id=session_id,
            inputs=launch.inputs,
            run_label=launch.run_label,
            model_id=launch.model,
            effort_level=launch.effort,
        )
    except ValueError as exc:
        raise KasWorkflowError(str(exc)) from exc
    if not runtime.is_alive():
        raise KasWorkflowError("Kiro Agent stopped before the run could start. Try again.")
    unsettled = _note_unsettled_launch(self, session_id)
    try:
        created = await self._call(runtime, wire.METHOD_NEW, params)
    except KasWorkflowError as exc:
        # Only an error KAS answered with says that it made no run.
        if getattr(exc.__cause__, "rpc_error", None) is not None:
            self._unsettled_launches.pop(unsettled, None)
        raise
    workflow_id = wire.as_str(created.get("workflowId"))
    if workflow_id is None:
        self._unsettled_launches.pop(unsettled, None)
        raise KasWorkflowError("Kiro Agent created no run.")
    if len(workflow_id) > MAX_RUN_ID_CHARS:
        raise KasWorkflowError("Kiro Agent named the run by an id too long to keep.")
    self._route_run(workflow_id, weakref.ref(runtime))
    origin = RunOrigin.CHAT if owners else RunOrigin.OUTSIDE
    _r_gate._note_run_origin(self, workflow_id, origin)
    state = wire.as_mapping(created.get("initialState"))
    if state is not None:
        # The parent names the run's chat (slot_of): the session it started under.
        state = {"parentSessionId": session_id, **state}
        self.mirror.apply_load({"workflowId": workflow_id, "state": state})
        # Shown before the start answers: a refused or lost start leaves the run.
        self.revision += 1
        if workflow_id in self.mirror:
            self._unsettled_launches.pop(unsettled, None)
    await self._call(runtime, wire.METHOD_INVOKE, {"workflowId": workflow_id})
    self._unsettled_launches.pop(unsettled, None)
    self.revision += 1
    return self._row(workflow_id) or {"workflowId": workflow_id}


def _note_unsettled_launch(router: KasWorkflowRouter, session_id: str) -> object:
    """Remember a launch under *session_id* until its outcome is known; returns its key.

    Keyed per launch: another launch of the same chat that settles leaves it.
    """
    if len(router._unsettled_launches) >= MAX_UNSETTLED_LAUNCHES:
        raise KasWorkflowError(
            "Kiro Agent did not answer too many earlier launches. Restart Kiro Crew, then try again."
        )
    key = object()
    router._unsettled_launches[key] = session_id
    return key


def has_unsettled_launch(self: KasWorkflowRouter, slot_key: str) -> bool:
    """Whether Kiro Agent may hold a run of *slot_key*'s that no row here names.

    True from the moment a launch goes out until its answer says what came of it, and for
    good where none does: a timed-out or dropped answer, or a dead process, can leave a
    run that Kiro Agent lists later.
    """
    return any(self._chat_of_session(sid) == slot_key for sid in self._unsettled_launches.values())
