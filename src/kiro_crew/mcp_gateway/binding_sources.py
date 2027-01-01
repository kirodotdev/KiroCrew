"""The Register of a Bot's binding holder, built by the gateway, never a chat's stub.

A Bot's pinned row (``events.bot_bindings``) polls through a holder of its own, keyed
``bot_bindings.holder_key`` with the server. No chat's stub has that key, so the daemon's
``describe-session`` cannot answer for it. :class:`BindingSpecs` answers it instead:

1. The row's approver (the owner's session that made it) still has a live stub of the
   server: that stub's Register, as today's holder would register with it.
2. Else the Register the approver's holder saved (a row pinned before bindings had a
   holder of their own, after a restart).
3. Else, only for a binding bound to a server the Bot's chat does not have (its pin says
   ``via: "user"``, or the subscribe in flight is such a call), the launch the owner
   defined in the shared, user-level MCP configuration (:func:`user_launch`).

Each answer is a Register the daemon already accepts from the gateway's holder: its pool
key is checked against the approved launch at the daemon, as for any holder. Nothing
here approves a launch or grants a tool.

:func:`user_launch` is the only door to a server the Bot's chat does not have. It answers
only for a name the owner defined in ``~/.kiro/crew/mcp.json`` or kiro-cli's
``settings/mcp.json`` (:func:`sealed_user_mcp_files`), as one stdio entry, not disabled, not remote, not a server the
gateway owns, with no secret in its env, and whose stub an overlay of a user-level agent
holds with exactly that command, args and env, shared, with one launch across those
overlays. A name only another Bot's, agent's, app's, worker kit's or project's definition
has is not in those files, and answers as a name that does not exist. Anything it
cannot read is a no.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Optional

from kiro_crew.events.bot_bindings import bot_of_key
from kiro_crew.mcp_gateway.holder_launch import UNSERVED
from kiro_crew.mcp_gateway.resource_holder import HolderSpec

logger = logging.getLogger(__name__)

#: :func:`_user_flags`' answer for a name still defined whose overlay has not caught up.
SETTLING = "settling"
#: ``(binding key, server) -> approver session key``, or None. Blocking.
ApproverOf = Callable[[str, str], Optional[str]]
#: ``(binding key, server) -> whether it is bound to a server its chat lacks``. Blocking.
ApproverVia = Callable[[str, str], bool]
Describe = Callable[[Path, str, str], Awaitable[dict[str, Any]]]


class Unreadable(Exception):
    """A file :func:`user_launch` needs cannot be read now."""


def _described(register: dict[str, Any], initialize: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "session-described",
        "channel_id": "",
        "private_backend": False,
        "register": register,
        "initialize": initialize,
    }


def sealed_user_mcp_files() -> list[Path]:
    """The user-level MCP files a Bot's source may come from: those of
    ``mcp_sources.user_mcp_files`` that the sandbox seals against writes, Kiro Crew's
    ``mcp.json`` store (``sandbox_leaves``) and kiro-cli's ``settings/mcp.json``
    (``sandbox_seals``). An edition's provider-global file (such as another tool's own
    settings) is left out: nothing seals it, so an agent could write a server into it."""
    from kiro_crew.agent import _kiro_mcp_json, user_mcp_files
    from kiro_crew.config.paths import config_dir

    sealed = {config_dir() / "mcp.json", _kiro_mcp_json()}
    return [path for path in user_mcp_files() if path in sealed]


def _user_entry(server: str) -> Optional[dict[str, Any]]:
    """The one entry of *server* in the sealed user-level MCP files, or None (none, or
    two that differ). Raises :class:`Unreadable`. Blocking."""
    from kiro_crew.mcp_file_save import read_mcp_text
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.user_json import loads_mcp_config

    found: list[dict[str, Any]] = []
    for path in sealed_user_mcp_files():
        try:
            raw = loads_mcp_config(read_mcp_text(path), jsonc=True, blank_ok=True)
        except FileNotFoundError:
            continue
        except Exception as exc:  # noqa: BLE001 - unreadable is a no
            raise Unreadable(str(path)) from exc
        servers = raw.get("mcpServers") or {}
        for name, entry in servers.items():
            if name == server or mcp_server_alias(str(name)) == server:
                if not isinstance(entry, dict):
                    return None
                found.append(entry)
    distinct = {json.dumps(e, sort_keys=True, default=str) for e in found}
    return found[0] if len(distinct) == 1 else None


def _agents(overlay_dir: Path) -> list[str]:
    """The user-level agents the overlay directory holds a spec for, by name. Crewmate
    overlays (a subdirectory) are a Bot's own definition and are not read."""
    names: list[str] = []
    for path in sorted(overlay_dir.glob("*.json")):
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Unreadable(str(path)) from exc
        name = spec.get("name") if isinstance(spec, dict) else None
        if isinstance(name, str) and name:
            names.append(name)
    return names


def _user_flags(server: str, overlay_dir: Optional[Path]) -> Any:
    """The stub flags of *server*'s one user-level launch, or None when *server* is not
    a source a Bot's chat may lack (see the module docstring). Raises
    :class:`Unreadable`. Blocking."""
    from kiro_crew.mcp_cleanup import mcp_entry_is_remote
    from kiro_crew.mcp_gateway import owned_targets
    from kiro_crew.mcp_gateway.hashing import is_secret_env_key
    from kiro_crew.mcp_gateway.holder_launch import declared_pairs
    from kiro_crew.mcp_gateway.rewriter import _normalized_env, _resolve_target_command, _spec_args
    from kiro_crew.mcp_gateway.secret_uri import secret_reference_keys
    from kiro_crew.mcp_gateway.session_servers import pooled_session_servers
    from kiro_crew.mcp_gateway.stub import _resolve_target_args, current_launch, read_stub_flags

    if overlay_dir is None or server in owned_targets.OWNED_TARGETS:
        return None
    entry = _user_entry(server)
    if (
        entry is None
        or entry.get("disabled") is True
        or mcp_entry_is_remote(entry)
        or not isinstance(entry.get("command"), str)
    ):
        return None
    env = {str(k): str(v) for k, v in _normalized_env(entry).items()}
    if secret_reference_keys(env) or any(is_secret_env_key(k) for k in env):
        # Its backend would run with a secret the gateway cannot compare: answered as a
        # server the gateway does not run for the Bot (``holder_launch.UNSERVED``).
        return UNSERVED
    command = _resolve_target_command(entry["command"], dict(env), None)
    if not command:
        return None
    args = _spec_args(entry)
    matched: list[Any] = []
    for agent in _agents(overlay_dir):
        try:
            stubs = pooled_session_servers(overlay_dir, agent, work_dir=None, crew_added=(server,))
        except Exception as exc:  # noqa: BLE001 - unreadable is a no
            raise Unreadable(agent) from exc
        stub = next((s for s in stubs if s.get("name") == server), None)
        flags = read_stub_flags(stub.get("args")) if stub is not None else None
        if flags is None or flags.refuse or not flags.poolable:
            continue
        if (
            flags.target_command == command
            and _resolve_target_args(flags) == args
            and declared_pairs(flags) == env
        ):
            matched.append(flags)
    launches = {json.dumps(current_launch(f), sort_keys=True) for f in matched}
    if not launches:
        # Still defined, but no overlay runs that launch yet: the rewriter has not caught
        # up with an edit. A wait, never "left the configuration".
        return SETTLING
    return matched[0] if len(launches) == 1 else None


def user_launch(
    server: str, overlay_dir: Optional[Path]
) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
    """The Register and ``initialize`` a binding holder of *server* sends when the Bot's
    chat does not have it, or None when *server* is not such a source. Raises
    :class:`Unreadable`. Blocking."""
    from kiro_crew.mcp_gateway import owned_targets

    flags = _user_flags(server, overlay_dir)
    if flags is None or flags in (UNSERVED, SETTLING):
        return None
    return binding_register(flags), owned_targets.owned_initialize()


def user_pin(server: str, overlay_dir: Optional[Path]) -> Optional[dict[str, str]]:
    """The pin (``bot_bindings.launch_pin``: command and env fingerprints) of *server*'s
    user-level launch now, as ``holder_launch.pin_now`` makes one; ``{"unserved": "1"}``
    when its env holds a secret, as ``pin_now`` answers for such a server;
    ``{"settling": "1"}`` while the owner's edit has not reached the overlays yet; None
    when *server* is not such a source. A row bound to it compares this with its own pin, so another
    launch under the same name pauses it. Raises :class:`Unreadable`. Blocking."""
    from kiro_crew.events.bot_bindings import launch_pin
    from kiro_crew.mcp_gateway.holder_launch import _declared_env
    from kiro_crew.mcp_gateway.stub import current_launch

    flags = _user_flags(server, overlay_dir)
    if flags is None:
        return None
    if flags in (UNSERVED, SETTLING):
        return {flags: "1"}
    return launch_pin({**current_launch(flags), "declared_env_hash": _declared_env(flags)[0]})


def binding_register(flags: Any) -> dict[str, Any]:
    """The Register of the stub *flags* describe, as a holder sends it: the stub's own
    fields (``stub_register.build_register_payload``) with the launch the server has now,
    and no identity of the process building it (the holder sets the caller)."""
    from kiro_crew.mcp_gateway.stub import build_register_payload, current_launch

    # The one definition of a stub's Register. Its env reads (caller, token, priority)
    # name a stub's own process; in the gateway they find nothing the holder keeps.
    register = {**build_register_payload(flags), **current_launch(flags)}
    for key in ("stub_uuid", "stub_session_token", "ancestor_pids", "start_priority"):
        register.pop(key, None)
    register["poolable"] = True
    return register


class BindingSpecs:
    """``describe`` and ``current`` for :class:`~kiro_crew.mcp_gateway.event_holder.EventHolders`
    that answer a binding key themselves and pass every other key through."""

    def __init__(
        self,
        describe: Describe,
        load_spec: Callable[[str, str], Optional[HolderSpec]],
        approver_of: ApproverOf,
        overlay_dir: Callable[[], Optional[Path]],
        current: Callable[[HolderSpec], HolderSpec],
        user_ok: Callable[[str], bool],
        via_user_of: ApproverVia = lambda key, server: False,
    ) -> None:
        self._describe = describe
        #: A stored Register of (session, server), under today's conditions. Blocking.
        self._load_spec = load_spec
        self._approver_of = approver_of
        self._overlay_dir = overlay_dir
        self._current = current
        #: Whether the user-level door may be used for a server now (the switch). Blocking.
        self._user_ok = user_ok
        #: Whether the binding was bound to a server its Bot's chat does not have: only
        #: then is the user-level launch its Register. Blocking.
        self._via_user_of = via_user_of

    async def describe(self, path: Path, session_key: str, server: str) -> dict[str, Any]:
        if not bot_of_key(session_key):
            return await self._describe(path, session_key, server)
        approver = await asyncio.to_thread(self._approver_of, session_key, server)
        if approver:
            reply = await self._describe(path, approver, server)
            if reply.get("type") == "session-described":
                return {**reply, "channel_id": ""}
            if reply.get("absent") is not True:
                return reply  # A stub that exists and was refused: said, never bypassed.
            stored = await asyncio.to_thread(self._load_spec, approver, server)
            if stored is not None:
                return _described(stored.register, stored.initialize)
        try:
            found = (
                await asyncio.to_thread(user_launch, server, self._overlay_dir())
                if await asyncio.to_thread(self._user_ok, server)
                and await asyncio.to_thread(self._via_user_of, session_key, server)
                else None
            )
        except Unreadable:
            found = None
            logger.warning("events: the user-level source %r cannot be read now", server)
        if found is not None:
            return _described(*found)
        return {
            "type": "session-undescribed",
            "reason": f"no {server!r} this Bot may listen to is configured",
            "absent": True,
        }

    def current(self, spec: HolderSpec) -> HolderSpec:
        """*spec* with the launch its server has now; a binding's read through its
        approver's session, the one a crewmate's overlay is found by. Blocking."""
        if not bot_of_key(spec.session_key):
            return self._current(spec)
        approver = self._approver_of(spec.session_key, spec.server) or spec.session_key
        moved = self._current(dataclasses.replace(spec, session_key=approver))
        return dataclasses.replace(moved, session_key=spec.session_key)

    def as_approver(self, spec: HolderSpec) -> HolderSpec:
        """*spec* keyed by its approver, for an overlay read (``holder_launch.pin_now``)."""
        if not bot_of_key(spec.session_key):
            return spec
        approver = self._approver_of(spec.session_key, spec.server)
        return dataclasses.replace(spec, session_key=approver) if approver else spec
