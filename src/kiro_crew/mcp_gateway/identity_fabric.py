"""The runtime fabric's half of the daemon's identity owner (``daemon/identity.py``).

Loaded only with the runtime fabric on; ``identity`` reads the switch and keeps
main's lines when it is off.
"""

from __future__ import annotations

import dataclasses
from collections import OrderedDict
from typing import Any, Iterable, Mapping

from kiro_crew.call_origin import origin_from_frame
from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import live_bound
from kiro_crew.start_priority import StartPriority


def drop_gone_over(table: "OrderedDict[str, Any]", bound: int, name: str) -> int:
    """Past *bound*, drop only the bindings whose runtime ``(pid, start id)`` is gone.

    A live session's binding is kept, since a stub of it that connects later is
    refused without one; the overflow is logged once (``live_bound``). A binding
    just written for a token already revoked is dropped at once: its claim lost the
    race to its session's end (a start cancelled while the claim was in flight), and
    nothing would release it later.
    """
    newest = next(reversed(table), None)
    if newest is not None and _revoked(newest):
        del table[newest]
    return live_bound.drop_gone_over(table, bound, lambda v: (v[1], v[2]), name)


def _revoked(token: str) -> bool:
    from kiro_crew.mcp_gateway import http_front  # noqa: PLC0415 - the front's own table

    return token in http_front._REVOKED_STUBS


def release_session(stub: str, session_keys: Iterable[str]) -> None:
    """Forget what an ended session left in gatewayd: its token's bindings and its folder.

    Called at the session's ``http_revoke`` (``http_front.apply_revoke``) with the
    session keys of the grants it ended, and when a chat's copy ends with its opener's. A shared engine outlives its sessions, so
    the gone-only bound never drops these. A folder goes only when no other token
    binding and no live grant names its session key: a newer life of the same key
    (a resume) may have claimed before this life's revoke landed.
    """
    from kiro_crew.mcp_gateway import folder_scope_fabric  # noqa: PLC0415
    from kiro_crew.mcp_gateway import http_front  # noqa: PLC0415
    from kiro_crew.mcp_gateway import http_per_chat  # noqa: PLC0415
    from kiro_crew.mcp_gateway import gatewayd as facade  # noqa: PLC0415

    bound = facade._TOKEN_BINDINGS.pop(stub, None)
    facade._AGENT_BINDINGS.pop(stub, None)
    keys = set(session_keys)
    if bound is not None:
        keys.add(bound[0].session_key)
    keys.discard("")
    if not keys:
        return
    named = {caller.session_key for caller, _pid, _start in facade._TOKEN_BINDINGS.values()}
    named.update(grant.caller.session_key for grant in http_front._GRANTS.values())
    # A chat's copy goes on as the session that opened it, whose folder its calls read.
    named.update(http_per_chat.openers())
    folder_scope_fabric.forget_ended(keys - named)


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
