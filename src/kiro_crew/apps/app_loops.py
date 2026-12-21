"""Goal loops on an app's own chat slots: stopping them when the app is switched off.

Disabling an app stops every AutoNudge loop on a slot stamped with that app, and on a
person's chat bound to one of the app's agents (:func:`_slot_agent_app`), in the
disable request (:func:`stop_app_loops`) and again at the loop's next fire
(:func:`app_disabled_for_slot`), for a disable this process never saw.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The ``stopped_reason`` of a loop stopped because its slot's app was disabled.
APP_DISABLED_REASON = "app_disabled"


def slot_owner_app(slot: Any) -> str:
    """The app stamped on *slot* by the host, or ``""`` for an unscoped slot."""
    owner = getattr(slot, "_app", "") if slot is not None else ""
    return owner if isinstance(owner, str) else ""


def _slot_agent_app(slot: Any) -> str:
    """The app whose agent a person's *slot* names, or ``""``. Blocking; never raises.

    A slot with no app stamp can still be bound to an app's agent: its agent name
    resolves (:func:`kiro_crew.agent.session_agent_spec_path`: declared name, else file
    stem, following ``agent.spec_pins``) to an ``<app>--<name>.json`` in the user agents
    folder, which ``deregister_app`` removes for that app, or a palette command opened it
    for the app's agent (``app_agent_owner``). A Bot binding (``agent_kind`` ``member``, or
    a Bot's name with no kind), a project spec of the name its session's backend runs, any
    other file, a name two specs claim with no pin, no agent and any error are no app's.
    """
    agent = getattr(slot, "agent", "") if slot is not None else ""
    kind = getattr(slot, "agent_kind", "")
    if slot_owner_app(slot) or not isinstance(agent, str) or not agent or kind == "member":
        return ""
    try:
        from kiro_crew.agent import _project_shadow_of, session_agent_spec_path  # noqa: PLC0415
        from kiro_crew.agent_sdk.backends import overlay_project_scope  # noqa: PLC0415
        from kiro_crew.apps.agent_launch import launch_provider_backend  # noqa: PLC0415
        from kiro_crew.apps.manifest import app_name_error  # noqa: PLC0415
        from kiro_crew.config.loader import KiroCrewConfig  # noqa: PLC0415
        from kiro_crew.config.paths import kiro_agents_dir  # noqa: PLC0415
        from kiro_crew.dashboard import chat_handlers  # noqa: PLC0415
        from kiro_crew.session_parts import provider_probes  # noqa: PLC0415
        from kiro_crew.slack.handler import get_dashboard_state  # noqa: PLC0415

        # A palette session runs only that app's file (``app_agent_binding_applies``).
        owner_app, _, owner_agent = str(getattr(slot, "app_agent_owner", "") or "").partition("/")
        if owner_app and owner_agent == agent:
            return owner_app if app_name_error(owner_app) is None else ""
        path = session_agent_spec_path(agent)
        if path is None or path.parent.resolve() != kiro_agents_dir().resolve():
            return ""
        app, sep, _ = path.name.partition("--")
        if not sep or path.suffix != ".json" or app_name_error(app) is not None:
            return ""
        cfg = KiroCrewConfig.load()
        # With no kind stated, a Bot's name selects the Bot, as a turn resolves it.
        if kind != "template" and agent in cfg.agents:
            return ""
        # The project's spec of the name runs instead where the backend reads it first.
        project = getattr(slot, "project", "")
        if isinstance(project, str) and project:
            key = chat_handlers.effective_session_key(slot)
            # The claim reuses a provider it treats as live, else starts one.
            sessions = getattr(get_dashboard_state(), "sessions", None)
            live = sessions.get_provider(key) if sessions is not None else None
            alive = live is not None and provider_probes._provider_effectively_alive(live)
            backend = launch_provider_backend(live) if alive else None
            if backend is None:
                backend = chat_handlers.configured_backend_for_session(key, cfg)
            scope = overlay_project_scope(backend, project)
            if scope and _project_shadow_of(agent, **scope) is not None:
                return ""
        return app
    except (OSError, ValueError):  # unreadable, or claimed twice with no pin
        return ""
    except Exception:  # noqa: BLE001 - an agent nobody can place keeps its loops
        logger.warning("could not tell which app's agent slot %r runs", agent, exc_info=True)
        return ""


def app_disabled_for_slot(slot: Any) -> bool:
    """Whether *slot* belongs to an installed app whose record reads disabled.

    An app with no installed record is not judged here: uninstalling runs
    :func:`stop_app_loops` in its own request. A record that is present but cannot
    be read reads disabled: the app can rewrite it from its sandbox, so a torn
    record must not keep its loops firing. The owner's disable, kept outside the
    app's tree, is read first.
    """
    return _slot_app_disabled(slot)[1] is not False


def _slot_app_disabled(slot: Any) -> tuple[str, bool | None]:
    """The app *slot* belongs to (its stamp, else :func:`_slot_agent_app`) and
    :func:`app_disabled_for_slot` for it, with ``None`` for a present but unreadable
    record."""
    from kiro_crew.apps import protected_app_state  # noqa: PLC0415
    from kiro_crew.apps.manager import (  # noqa: PLC0415
        INSTALLED_META_FILENAME,
        InstalledRecordShapeError,
        _read_installed,
        app_dir,
    )

    owner = slot_owner_app(slot) or _slot_agent_app(slot)
    if not owner:
        return owner, False
    if protected_app_state.owner_disabled(owner):
        return owner, True
    try:
        # Only ``.enabled`` is read, so the consent check's manifest read is skipped.
        meta = _read_installed(owner, check_consent=False)
    except InstalledRecordShapeError:
        meta = None
    if meta is not None:
        return owner, not meta.enabled
    if not (app_dir(owner) / INSTALLED_META_FILENAME).is_file():
        return owner, False
    logger.warning("app %s: its installed record cannot be read; it reads disabled", owner)
    return owner, None


def _audit_stop(app: str, loop: Any) -> None:
    from kiro_crew.sel import sel  # noqa: PLC0415

    try:
        sel().log_tool_invocation(
            session_key=loop.slot_key,
            source=f"app:{app}",
            tool_name="autonudge_stop",
            outcome="success",
            metadata={"loop_id": loop.id, "stopped_reason": APP_DISABLED_REASON},
        )
    except Exception:  # noqa: BLE001 - the stop already happened
        logger.warning("could not audit the app-disable stop of loop %s", loop.id, exc_info=True)


async def stop_loop_if_app_disabled(service: Any, loop: Any, slot: Any) -> bool:
    """Stop *loop* when *slot*'s app reads disabled; returns whether it was refused.

    The fire-time backstop for a disable this process never saw in the request. The
    stop is audited under ``app:<name>`` the same as :func:`stop_app_loops`. A record
    that cannot be read refuses only this fire and leaves the loop active: a passing
    read error (a Windows ``os.replace`` or a scanner holding the file) must not stop
    the user's loop for good as "app disabled".
    """
    owner, disabled = await asyncio.to_thread(_slot_app_disabled, slot)
    if disabled is None:
        return True
    if not disabled:
        return False
    done = await service.update(loop.id, active=False, stopped_reason=APP_DISABLED_REASON)
    if done is not None:
        await asyncio.to_thread(_audit_stop, owner, loop)
    return True


async def stop_app_loops(app: str, *, service: Any = None, state: Any = None) -> int:
    """Stop every active loop on a live slot of *app*'s; returns how many stopped.

    A slot is *app*'s when it is stamped with *app*, or when it has no stamp and is
    bound to one of *app*'s agents (:func:`_slot_agent_app`). The teardowns call this before
    ``deregister_app`` removes those agents' files.

    Never raises: it runs inside the disable teardown, which must complete.
    """
    if not app:
        return 0
    try:
        if service is None:
            from kiro_crew.autonudge import get_instance  # noqa: PLC0415

            service = get_instance()
        if state is None:
            from kiro_crew.slack.handler import get_dashboard_state  # noqa: PLC0415

            state = get_dashboard_state()
        if service is None or state is None:
            return 0
        from kiro_crew.autonudge_service.model import (  # noqa: PLC0415
            is_structured_monitor_loop,
        )

        stopped = 0
        for loop in list(service.list_all()):
            if not loop.active or is_structured_monitor_loop(loop):
                continue
            slot = state.get_slot(loop.slot_key)
            owner = slot_owner_app(slot) or await asyncio.to_thread(_slot_agent_app, slot)
            if owner != app:
                continue
            try:
                done = await service.update(
                    loop.id, active=False, stopped_reason=APP_DISABLED_REASON
                )
            except Exception:  # noqa: BLE001 - stop the rest regardless
                logger.warning("could not stop loop %s of app %s", loop.id, app, exc_info=True)
                continue
            if done is not None:
                stopped += 1
                await asyncio.to_thread(_audit_stop, app, loop)
        return stopped
    except Exception:  # noqa: BLE001 - the teardown must complete regardless
        logger.warning("could not stop the loops of app %s", app, exc_info=True)
        return 0
