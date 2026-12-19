"""The runtime fabric's half of the daemon's identity owner (``daemon/identity.py``).

Loaded only with the runtime fabric on; ``identity`` reads the switch and keeps
main's lines when it is off.
"""

from __future__ import annotations

import dataclasses
from collections import OrderedDict
from typing import Any, Mapping

from kiro_crew.call_origin import origin_from_frame
from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import live_bound
from kiro_crew.start_priority import StartPriority


def drop_gone_over(table: "OrderedDict[str, Any]", bound: int, name: str) -> int:
    """Past *bound*, drop only the bindings whose runtime ``(pid, start id)`` is gone.

    A live session's binding is kept, since a stub of it that connects later is
    refused without one; the overflow is logged once (``live_bound``).
    """
    return live_bound.drop_gone_over(table, bound, lambda v: (v[1], v[2]), name)


def _person(register: Mapping[str, Any]) -> bool:
    # A stub whose session start a person waited on says so
    # (``session_servers.attach_stub_start_priority``): its calls go first on a
    # shared backend's queue.
    return register.get("start_priority") == StartPriority.FOREGROUND.value


def with_origin(
    caller: CallerContext, register: Mapping[str, Any], src: Mapping[str, Any]
) -> CallerContext:
    """*caller* with the origin its Register frame names (queue order only)."""
    origin = origin_from_frame(register, src, person=_person(register))
    return dataclasses.replace(caller, origin=origin) if origin != caller.origin else caller


def stub_origin(caller: CallerContext, register: Mapping[str, Any]) -> CallerContext:
    """*caller* with the stub's own start origin when the claim carried none."""
    origin = origin_from_frame(register, {}, person=_person(register))
    if origin and caller.origin != origin:
        # The claim that names this session carries no origin; the stub's own
        # start says who it is for (queue order only).
        return dataclasses.replace(caller, origin=origin)
    return caller
