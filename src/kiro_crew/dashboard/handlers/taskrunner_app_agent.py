"""Task Runner routes: an app caller names one of its own agents.

The proof, its audit rows and the 403 for an app that names an agent that is not its own,
on ``POST /api/taskrunner``, ``/plan`` and ``/{task_id}/execute``, and the 403 for a
request with an installed app's claim that names none there and on ``/{task_id}/retry``:
its work would run on the owner's default agent.
:mod:`kiro_crew.dashboard.handlers.taskrunner` imports the names its routes call, so that
module stays the import path.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from types import ModuleType
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX
from kiro_crew.dashboard.crew_api_owner_remote import PREFIX as OWNER_REMOTE_PREFIX
from kiro_crew.dashboard.slot_ownership import APP_ISOLATION_SOURCE, _record_isolation_denial

# The handler module's logger: the log format prints the logger name.
logger = logging.getLogger("kiro_crew.dashboard.handlers.taskrunner")

#: The prefixes of the app claims the Crew API publishes for a local grant's session and
#: for the owner's remote credential. A request whose claim starts with one is not judged
#: for naming no agent.
_CLAIM_PREFIXES_NOT_JUDGED = (LOCAL_GRANT_APP_PREFIX, OWNER_REMOTE_PREFIX)


def _handler() -> ModuleType:
    """``handlers.taskrunner``, read from ``sys.modules`` when called: it imports this module.

    ``_sel`` and ``_drain_worker`` are reached through it, so a test that replaces either on
    the handler module reaches the calls here, and nothing here imports it back.
    """
    return sys.modules["kiro_crew.dashboard.handlers.taskrunner"]


def _sel() -> Any:
    """The handler module's late-bound audit log."""
    return _handler()._sel()


async def _drain_worker(worker: asyncio.Task) -> None:
    """The handler module's drain of a dispatched worker across a cancel."""
    await _handler()._drain_worker(worker)


def _not_own_agent() -> web.Response:
    """The answer to an app caller that names an agent it may not run."""
    return web.json_response(
        {
            "error": "an app may name only its own agents, by their declared name; a begun run keeps its own",
            "code": "not_own_agent",
        },
        status=403,
    )


def _agent_required() -> web.Response:
    """The answer to a request with an installed app's claim that names no agent."""
    return web.json_response(
        {
            "error": "an app's Task Runner work must name one of the app's own agents; "
            "without one it would run on the owner's default agent",
            "code": "app_agent_required",
        },
        status=403,
    )


def _run_agent(runner: Any, task_id: str) -> str | None:
    """The agent run *task_id* keeps, in any state (``""`` for none); ``None`` for no such run."""
    run = runner._runs.get(task_id)
    return None if run is None else str(run.agent or "")


def _kept_agent(runner: Any, task_id: str) -> str | None:
    """The agent execute leaves on a run that has begun, by the runner's own test; else ``None``."""
    run = runner._runs.get(task_id)
    return None if run is None or run.status == "planned" else str(run.agent or "")


def _own_filed_stem(app: str, agent: str) -> bool:
    """Whether *agent* is the stem of a file under *app*'s own ``<app>--`` prefix.

    The only name of a spec that declares none: the session resolver picks its file by stem.
    Own only when the name starts with ``<app>--`` (an app name holds no ``--``) and the
    resolver picks ``<agent>.json`` in the user agents folder. No install record or manifest
    is read, so a missing one or an update under way changes no answer. Blocking; a fault is
    not own.
    """
    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.config.paths import kiro_agents_dir

    try:
        if not app or not agent.startswith(f"{app}--"):
            return False
        path = session_agent_spec_path(agent)
        return (
            path is not None
            and path.parent.resolve() == kiro_agents_dir().resolve()
            and path.name == f"{agent}.json"
        )
    except Exception:  # noqa: BLE001 - a proof that cannot run is not the app's own agent
        logger.warning("%s: filed agent stem unresolved; not own", app, exc_info=True)
        return False


def _foreign_agent_reason(
    agent: object, app: str, operation: str, kept: str | None = None, defer_allow: bool = False
) -> str:
    """Why *app* may not name *agent*, or ``""`` for one of its own. Blocking; fails closed.

    *kept* is :func:`_kept_agent`'s answer on execute: a run that has begun keeps its
    agent, so a name it would not run is refused too.
    The proof is the one ``ctx.turns`` holds a turn to (``_not_own_denial``): the
    resolver a step session starts from (``agent.spec_pins`` applied) must pick the
    file the app bridge wrote for this app and this name. The agents roster is not
    asked: it keeps one row per name, so it cannot say which file a pin chose.
    A name that proof refuses is still own as that file's stem (:func:`_own_filed_stem`).
    Either answer files its :func:`_agent_row` here, the allow unless *defer_allow*.
    """
    from kiro_crew.apps.agent_turn_sdk import _not_own_denial

    if isinstance(agent, str):
        reason = _not_own_denial(app, agent) or ""
        if reason and _own_filed_stem(app, agent):
            reason = ""
        if not reason and kept not in (None, agent):
            reason = f"app {app!r} named {agent!r} on a run that keeps agent {kept!r}"
    else:
        reason = f"app {app!r} named an agent that is not a string"
    if reason or not defer_allow:
        _agent_row(app, operation, agent, reason)
    return reason


def _agent_row(app: str, operation: str, agent: object, refusal: str = "") -> None:
    """One app-isolation SEL row for *app*'s named agent. Blocking; a log fault changes no answer."""
    if refusal:
        _record_isolation_denial(app, operation, "agent=", refusal)
        return
    try:
        _sel().log_api_access(
            caller=app,
            operation=operation,
            outcome="allowed",
            source=APP_ISOLATION_SOURCE,
            resources=f"agent={agent}",
        )
    except Exception:  # noqa: BLE001 - a log fault must not refuse the app's own agent
        logger.warning("failed to record an app-isolation allow", exc_info=True)


async def _foreign_agent_refusal(
    request: web.Request,
    agent: object,
    endpoint: str,
    kept: str | None = None,
    run: tuple[Any, str] | None = None,
) -> web.Response | None:
    """403 for an app caller that names an agent that is not one of its own, or none.

    The proof (:func:`_foreign_agent_reason`) reads the agents directory, so it runs off
    the loop. Not judged: the owner's dashboard (``request["app"] == ""``) and an internal
    caller with no app claim.

    A request that names no agent (absent, ``null`` or ``""``) runs on the owner's default
    agent, so one that carries an app claim is refused with one denied row: a new run
    (start, plan), and on execute and retry the run *run* (the runner and its id) when it
    keeps no agent (:func:`_run_agent`). A run that keeps one runs it, and a reference to
    no run is the runner's to answer. A claim that starts with a Crew API prefix
    (:data:`_CLAIM_PREFIXES_NOT_JUDGED`) is not judged for naming none.
    """
    app = request.get("app")
    if not app:
        return None
    operation = f"taskrunner.{endpoint}"
    if agent is None or agent == "":
        if str(app).startswith(_CLAIM_PREFIXES_NOT_JUDGED):
            return None
        if run is not None and _run_agent(*run) != "":
            return None
        await _file_agent_row(app, operation, "", f"app {app!r} named no agent")
        return _agent_required()
    # Execute files its one row itself, when the request ends (``api_taskrunner_execute_plan``).
    defer = endpoint == "execute"
    check = asyncio.ensure_future(
        asyncio.to_thread(_foreign_agent_reason, agent, app, operation, kept, defer)
    )
    try:
        reason = await asyncio.shield(check)
    except asyncio.CancelledError:  # the check ends, and an allow still files its deferred row
        await _drain_worker(check)
        if defer and not check.exception() and not check.result():
            await _file_agent_row(app, operation, agent)
        raise
    return _not_own_agent() if reason else None


async def _file_agent_row(app: str, operation: str, agent: object, refusal: str = "") -> None:
    """:func:`_agent_row` off the loop. A cancel never drops the write: it waits, then goes on."""
    worker = asyncio.ensure_future(asyncio.to_thread(_agent_row, app, operation, agent, refusal))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        await _drain_worker(worker)
        raise
