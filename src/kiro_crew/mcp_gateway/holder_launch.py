"""The launch a holder's server has now, for a holder whose Register is older.

A holder registers with the Register its session's stub was accepted with
(:mod:`kiro_crew.mcp_gateway.event_holder`). That frame names the launch by hashes of
its command, args and declared env, so an edit of the server leaves it naming the launch
from before the edit, which gatewayd refuses to start. The overlay the
rewriter wrote last holds the launch the server has now, the one a new chat's stub
registers with, so the holder reads those fields from there each time it starts.

It approves nothing: gatewayd checks the frame against the approval store as it does a
stub's, so a launch the operator has not approved is refused as before.
"""

from __future__ import annotations

import dataclasses
import logging
from pathlib import Path

from kiro_crew.mcp_gateway.resource_holder import HolderSpec

logger = logging.getLogger(__name__)


def with_current_launch(spec: HolderSpec, overlay_dir: Path) -> HolderSpec:
    """*spec* with the launch the overlay in *overlay_dir* gives its server now.

    *spec* itself when nothing changed, and when the overlay holds no stub of that server
    for the agent the Register names (switched off, removed, or not readable now): the
    gateway then answers for the launch it knows. Blocking.
    """
    from kiro_crew.mcp_gateway.session_servers import pooled_session_servers
    from kiro_crew.mcp_gateway.stub import read_stub_flags
    from kiro_crew.mcp_gateway.stub_register import _launch_fields

    agent = spec.register.get("agent_name")
    if not isinstance(agent, str) or not agent:
        return spec
    try:
        stubs = pooled_session_servers(
            overlay_dir,
            agent,
            worker_session_key=spec.session_key,
            crew_added=(spec.server,),
        )
        entry = next((stub for stub in stubs if stub["name"] == spec.server), None)
        flags = read_stub_flags(entry.get("args")) if entry is not None else None
        if flags is None or flags.refuse:
            return spec
        launch, _fingerprint = _launch_fields(flags)
    except Exception:  # noqa: BLE001 - the Register it has is still the best answer
        logger.warning("event holder: the launch of %r could not be read", spec.server)
        return spec
    if all(spec.register.get(field) == value for field, value in launch.items()):
        return spec
    return dataclasses.replace(spec, register={**spec.register, **launch})
