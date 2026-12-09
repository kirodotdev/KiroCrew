"""Persistent app members and their assignments on the gateway session manager."""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.crew_avatar_seed import default_icon_avatar
from kiro_crew.execution_context import member_config_for_id
from kiro_crew.member_workspace import (
    AUTO_WORKSPACE,
    provision_member_workspace,
    retire_unpublished_workspace,
)
from kiro_crew.memory_stores import (
    persist_member_config,
    provision_member_memory,
    require_member_memory_store,
    retire_unpublished_allocation,
)
from kiro_crew.user_json import loads_user_json
from kiro_crew.workflows.registry import _await_owned

from . import store

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Role:
    name: str
    template: str
    description: str


ROLES = {
    "discovery": Role(
        "auto-improvement-scout",
        "auto-improvement-scout",
        "Finds concrete improvement candidates and hands evidence to the Engineer.",
    ),
    "implementation": Role(
        "auto-improvement-engineer",
        "auto-improvement-engineer",
        "Implements the Scout's candidates; deterministic tests decide what is kept.",
    ),
}
_team_lock = threading.Lock()


def _team_path() -> Path:
    return store.data_dir() / "crew.json"


def _read_team() -> dict[str, str]:
    path = _team_path()
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        # A UTF-16 save (PowerShell 5.1 ``>``) names no file in the codec's own message.
        raise ValueError(f"{path} is not UTF-8 text: {exc}") from exc
    data = loads_user_json(text)
    if not isinstance(data, dict) or any(
        role not in ROLES or not isinstance(identity, str) or not identity
        for role, identity in data.items()
    ):
        raise ValueError("Auto-Improvement member identities are unreadable")
    return data


def resolve_role(role: str, identity: str):
    """Resolve by immutable ID so a member rename cannot move an assignment."""
    config = KiroCrewConfig.load()
    name, member = member_config_for_id(config, identity)
    if member.source != store.APP_NAME or member.kiro_agent != ROLES[role].template:
        raise ValueError(f"The Auto-Improvement {role} member has a different template or owner")
    require_member_memory_store(config, name)
    return config, name, member


def _recorded_member_is_gone(config, identity: str) -> bool:
    """Whether *config* has no row for the recorded *identity*.

    Only a load that read every row can tell: one that dropped an ``agents`` entry the
    file still names, or could not read a whole file, may lack a member that exists.
    """
    if set(config.degraded_sections) & {"agents", DEGRADED_WHOLE_CONFIG}:
        return False
    return all(getattr(member, "member_id", "") != identity for member in config.agents.values())


def ensure_team() -> dict[str, str]:
    """Create missing roles; retain member edits, IDs, rules and memory.

    A role whose recorded member is missing from config is created afresh, as on the
    first enable, and only that role's entry in ``crew.json`` changes. The old identity
    keeps its retained memory: its store is never bound to the new member, and while
    the store is retained it reserves the old ID, so the new member gets another one.
    """
    with _team_lock:
        identities = _read_team()
        for role, spec in ROLES.items():
            config = KiroCrewConfig.load()
            replaced = identities.get(role)
            if replaced is not None and not _recorded_member_is_gone(config, replaced):
                resolve_role(role, replaced)
                continue
            existing = config.agents.get(spec.name)
            if existing is None:
                member = KiroCrewAgentConfig(
                    kiro_agent=spec.template,
                    workspace=AUTO_WORKSPACE,
                    description=spec.description,
                    source=store.APP_NAME,
                    # The same name-seeded icon every create path applies, so an
                    # app-provisioned crew is born an icon, not the trait ghost.
                    avatar=default_icon_avatar(spec.name),
                )
                config.agents[spec.name] = member
                previous_store = member.memory_store
                previous_id = member.member_id
                previous_workspace = member.workspace
                new_workspace = ""
                try:
                    provision_member_memory(config, spec.name)
                    new_workspace = provision_member_workspace(config, spec.name)
                    persist_member_config(
                        config, spec.name, create=True, new_workspace=new_workspace
                    )
                except BaseException:
                    retire_unpublished_workspace(
                        config, spec.name, new_workspace, previous_workspace=previous_workspace
                    )
                    if member.memory_store != previous_store:
                        retire_unpublished_allocation(
                            config,
                            spec.name,
                            member.memory_store,
                            previous_store=previous_store,
                            previous_member_id=previous_id,
                        )
                    raise
                existing = member
            if existing.source != store.APP_NAME or existing.kiro_agent != spec.template:
                raise ValueError(f"Bot {spec.name!r} already belongs to another purpose")
            require_member_memory_store(config, spec.name)
            if not existing.member_id:
                raise ValueError(f"Bot {spec.name!r} has no private member identity")
            identities[role] = existing.member_id
            store.write_json_atomic(_team_path(), identities)
            if replaced is not None:
                logger.warning(
                    "%s: re-created the %s role: its recorded member %s is no longer in"
                    " config, and the role now has member %s",
                    store.APP_NAME,
                    role,
                    replaced,
                    existing.member_id,
                )
        return identities


@dataclass(frozen=True)
class GatewayRuntime:
    sessions: Any
    context_builder: Any
    loop: asyncio.AbstractEventLoop


_runtime: GatewayRuntime | None = None


def attach_gateway(state: Any) -> None:
    global _runtime
    if state is not None and state.sessions is not None and state.context_builder is not None:
        _runtime = GatewayRuntime(state.sessions, state.context_builder, asyncio.get_running_loop())


async def on_startup(ctx: Any) -> None:
    # Startup and enable share this hook. Provisioning is off the gateway loop.
    await _await_owned(asyncio.create_task(asyncio.to_thread(ensure_team)))
    from .runner import get_supervisor

    # Built here, off the loop, rather than at the first run request: building it reads the run
    # record back, and after an in-place restart that read is what saves the run the restart cut
    # off as interrupted, which a stdio MCP server cannot tell on its own.
    await _await_owned(asyncio.create_task(asyncio.to_thread(get_supervisor)))


async def on_shutdown(ctx: Any) -> None:
    from .runner import get_supervisor

    # The lookup rides inside the hop: on first use it builds the supervisor, which reads the run
    # record back from disk.
    await _await_owned(asyncio.create_task(asyncio.to_thread(lambda: get_supervisor().stop())))


def build_runner(*, stop_check, on_activity):
    # The provider stack is deliberately lazy: this module is also a boot hook.
    from ..spine.crew_runner import CrewRunner

    if _runtime is None or not _runtime.loop.is_running():
        raise RuntimeError("Auto-Improvement requires the gateway's member session runtime")
    return CrewRunner(_runtime, ensure_team(), stop_check=stop_check, on_activity=on_activity)
