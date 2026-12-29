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
import json
import logging
from pathlib import Path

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
    from kiro_crew.mcp_gateway.mate_overlays import MATE_IDENTITY_PREFIX, MATE_WORKER_AGENT
    from kiro_crew.mcp_gateway.session_servers import pooled_session_servers
    from kiro_crew.mcp_gateway.stub import (
        _asks_to_share,
        _declared_env,
        _launch_fields,
        read_stub_flags,
    )

    agent = spec.register.get("agent_name")
    if not isinstance(agent, str) or not agent:
        return spec
    try:
        stubs = pooled_session_servers(
            overlay_dir,
            # A crewmate's stub names the crewmate; its overlay is found by the session.
            MATE_WORKER_AGENT if agent.startswith(MATE_IDENTITY_PREFIX) else agent,
            # Decided at the session's start: an agent of its checkout gets no stub, so
            # there would be no Register.
            work_dir=None,
            worker_session_key=spec.session_key,
            crew_added=(spec.server,),
        )
        entry = next((stub for stub in stubs if stub["name"] == spec.server), None)
        flags = read_stub_flags(entry.get("args")) if entry is not None else None
        if flags is None or flags.refuse or flags.agent != agent:
            return spec
        if flags.env_file:
            # Read as no env at all below when it is damaged, which is not an edit.
            json.loads(Path(flags.env_file).read_text(encoding="utf-8"))
        env_pairs = _declared_env(flags)
        launch, _fingerprint = _launch_fields(flags, env_pairs)
        poolable = _asks_to_share(flags, env_pairs)
    except Exception:  # noqa: BLE001 - the Register it has is still the best answer
        logger.warning("event holder: the launch of %r could not be read", spec.server)
        return spec
    if any(spec.register.get(field) != launch[field] for field in _SAME_SERVER_FIELDS):
        return spec
    # An env that now needs a credential takes the server out of the shared backends.
    now = {**spec.register, **launch, "poolable": poolable}
    return spec if now == spec.register else dataclasses.replace(spec, register=now)
