"""The launch a holder's server has now, for a holder whose Register is older.

A holder registers with the Register its session's stub was accepted with
(:mod:`kiro_crew.mcp_gateway.event_holder`). That frame names the launch by hashes of
its command, args and declared env, so an edit of the server's env leaves it naming the
launch from before the edit, which gatewayd refuses to start. The overlay the
rewriter wrote last holds the launch the server has now, the one a new chat's stub
registers with, so the holder reads those fields from there each time it starts.

It follows only an entry that runs the same command with the same args in the same
folder. The name alone does not say that it is the same server, and the subscription's
arguments and cursor were given to that one; a chat subscribes again to another.

It approves nothing: gatewayd checks the frame against the approval store as it does a
stub's, so a launch the operator has not approved is refused as before.
"""

from __future__ import annotations

import dataclasses
import logging
from pathlib import Path
from typing import Any, Optional

from kiro_crew.mcp_gateway.resource_holder import HolderSpec

logger = logging.getLogger(__name__)

#: The launch fields that say which program runs: a different value is another server.
_SAME_SERVER_FIELDS = ("command_args_hash", "work_dir")


def with_current_launch(spec: HolderSpec, overlay_dir: Path) -> HolderSpec:
    """*spec* with the launch the overlay in *overlay_dir* gives its server now.

    *spec* itself when nothing changed, when the entry runs another program, and when the
    overlay holds no stub of that server for the agent the Register names (switched off,
    removed, or not readable now): the gateway then answers for the launch it knows.
    Blocking.
    """
    found = launch_now(spec, overlay_dir)
    if found is None:
        return spec
    launch, poolable, _declared, _secret = found
    if any(spec.register.get(field) != launch[field] for field in _SAME_SERVER_FIELDS):
        return spec
    # An env that now needs a credential takes the server out of the shared backends.
    now = {**spec.register, **launch, "poolable": poolable}
    return spec if now == spec.register else dataclasses.replace(spec, register=now)


def launch_now(
    spec: HolderSpec, overlay_dir: Path
) -> Optional[tuple[dict[str, str], bool, str, bool]]:
    """The launch fields the overlay gives *spec*'s server now, whether it may share a
    backend, a digest of its whole declared env (secret references included, as
    written, never resolved), and whether that env declares a key the pool's hash leaves
    out, whatever program it runs; None when the overlay holds no stub of it for the
    agent the Register names, or it cannot be read now. Blocking."""
    found = _stub_now(spec, overlay_dir)
    return found if isinstance(found, tuple) else None


#: :func:`_stub_now`'s answer when the agent's overlay was read and holds no stub of the
#: server: the gateway does not serve it for that agent now (the rewriter leaves a
#: settings server with a secret, or one that is not pooled, to the harness).
UNSERVED = "unserved"


def _stub_now(
    spec: HolderSpec, overlay_dir: Path
) -> Optional[tuple[dict[str, str], bool, str, bool] | str]:
    """:func:`launch_now`'s answer, or :data:`UNSERVED`; None when it cannot be read
    now (no agent named, no overlay read, or a read that failed). Blocking."""
    from kiro_crew.mcp_gateway.mate_overlays import MATE_IDENTITY_PREFIX, MATE_WORKER_AGENT
    from kiro_crew.mcp_gateway.session_servers import (
        _load_overlay_for_agent,
        pooled_session_servers,
    )
    from kiro_crew.mcp_gateway.stub import current_launch, read_stub_flags

    agent = spec.register.get("agent_name")
    if not isinstance(agent, str) or not agent:
        return None
    # A crewmate's stub names the crewmate; its overlay is found by the session.
    lookup = MATE_WORKER_AGENT if agent.startswith(MATE_IDENTITY_PREFIX) else agent
    try:
        stubs = pooled_session_servers(
            overlay_dir,
            lookup,
            # Decided at the session's start: an agent of its checkout gets no stub, so
            # there would be no Register.
            work_dir=None,
            worker_session_key=spec.session_key,
            crew_added=(spec.server,),
        )
        entry = next((stub for stub in stubs if stub["name"] == spec.server), None)
        flags = read_stub_flags(entry.get("args")) if entry is not None else None
        if entry is None or (flags is not None and flags.refuse):
            # No stub: an overlay that was read says the gateway does not serve it; one
            # that was not read says nothing.
            read = _load_overlay_for_agent(
                overlay_dir, lookup, None, worker_session_key=spec.session_key
            )
            return UNSERVED if isinstance(read, dict) else None
        if flags is None or flags.agent != agent:
            return None
        digest, secret = _declared_env(flags)
        return current_launch(flags), bool(flags.poolable), digest, secret
    except Exception:  # noqa: BLE001 - the Register it has is still the best answer
        logger.warning("event holder: the launch of %r could not be read", spec.server)
        return None


def _declared_env(flags: Any) -> tuple[str, bool]:
    """A digest of every env pair *flags* declare, read as ``current_launch`` reads them,
    and whether one of them is a key the pool's hash leaves out (``is_secret_env_key``):
    a changed secret is another server too. The digest is the pool's own
    (``hashing.hash_declared_env``): every pair, secrets too, with the install's own
    ``site-packages`` in ``PYTHONPATH`` read as its alias, so moving the install pauses
    nothing."""
    from kiro_crew.mcp_gateway.hashing import hash_declared_env, is_secret_env_key

    pairs = declared_pairs(flags)
    return hash_declared_env(pairs), any(is_secret_env_key(key) for key in pairs)


def declared_pairs(flags: Any) -> dict[str, str]:
    """Every env pair *flags* declare now, read as ``current_launch`` reads them."""
    from kiro_crew.mcp_gateway.stub import _parse_env_csv, _parse_env_file, _parse_env_json

    path = flags.env_file or flags.later_env_file
    if path:
        # A server that declares no env has the place of its file and no file: no env.
        return _parse_env_file(path) if Path(path).exists() else {}
    if flags.env_json:
        return _parse_env_json(flags.env_json)
    return _parse_env_csv(flags.env)


#: The Register fields that say which program runs with which env.
_RUNS = ("command_args_hash", "work_dir", "effective_env_hash")


def pin_now(spec: HolderSpec, overlay_dir: Path) -> Optional[dict[str, str]]:
    """The pin of *spec*'s server now (``events.bot_bindings.launch_pin``), marked
    ``stale`` when the holder runs another program or env than the one configured, and
    ``unproven`` when nothing shows the backend loaded the env declared now, and
    ``{"unserved": "1"}`` alone when the agent's overlay was read and the gateway does not
    serve the server for it (:data:`UNSERVED`): only a
    shared backend started from the same ``effective_env_hash``, with no env key that
    hash leaves out, shows that (a shared backend is never given such a key). A private
    backend may still run with a secret since removed from its declaration. None when
    it cannot be read now. Blocking."""
    from kiro_crew.events.bot_bindings import launch_pin

    found = _stub_now(spec, overlay_dir)
    if found == UNSERVED:
        # Read, and not served through the gateway: nothing of it can be compared.
        return {"unserved": "1"}
    if not isinstance(found, tuple):
        return None
    launch, poolable, declared, secret = found
    pin = launch_pin({**launch, "declared_env_hash": declared})
    if pin is None:
        return None
    if any(spec.register.get(key) != launch[key] for key in _RUNS):
        pin["stale"] = "1"
    if secret or not poolable or spec.register.get("poolable") is not True:
        pin["unproven"] = "1"
    return pin
