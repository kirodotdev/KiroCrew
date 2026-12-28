"""Task Runner routes: an app caller names only its own agents.

The proof, its audit rows and the 403 for an app that names an agent that is not its own,
on ``POST /api/taskrunner``, ``/plan`` and ``/{task_id}/execute``.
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

from kiro_crew.dashboard.slot_ownership import APP_ISOLATION_SOURCE, _record_isolation_denial

# The handler module's logger: the log format prints the logger name.
logger = logging.getLogger("kiro_crew.dashboard.handlers.taskrunner")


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


def _kept_agent(runner: Any, task_id: str) -> str | None:
    """The agent execute leaves on a run that has begun, by the runner's own test; else ``None``."""
    run = runner._runs.get(task_id)
    return None if run is None or run.status == "planned" else str(run.agent or "")


def _own_filed_stem(app: str, agent: str) -> bool:
    """Whether *agent* is the ``<app>--<name>`` stem the app bridge filed an agent of *app* under.

    The only name of a spec that declares none: the session resolver picks its file by stem.
    Own only when *app*'s manifest lists the stem, read where registration reads it, and the
    resolver picks ``<agent>.json`` in the user agents folder. Blocking; a fault is not own.
    """
    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.apps.manager import _declared_agents, app_dir
    from kiro_crew.config.paths import kiro_agents_dir

    try:
        # The declared set holds names and stems alike, and a declared name is never read as
        # a stem: the part after the prefix must be a declared name that is itself no stem.
        # shortcut: a no-name spec whose file stem starts with ``<app>--`` is refused by its
        # filed stem; upgrade when ``_declared_agents`` tells names from stems.
        name = agent.removeprefix(f"{app}--")
        if name == agent or name.startswith(f"{app}--"):
            return False
        declared = _declared_agents(app_dir(app))
        if declared is None or name not in declared[2]:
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
    request: web.Request, agent: object, endpoint: str, kept: str | None = None
) -> web.Response | None:
    """403 for an app caller that names an agent that is not one of its own.

    The proof (:func:`_foreign_agent_reason`) reads the agents directory, so it runs off
    the loop. Not judged: a request that names no agent (absent, ``null`` or ``""``), the
    owner's dashboard (``request["app"] == ""``) and an internal caller with no app claim.
    """
    app = request.get("app")
    if not app or agent is None or agent == "":
        return None
    operation = f"taskrunner.{endpoint}"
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
