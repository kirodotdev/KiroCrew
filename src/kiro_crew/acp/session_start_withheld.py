"""What a session start leaves out of its spec's servers, and why.

Split out of ``kiro_crew.acp.runtime_session_setup``, which imports each name back, so
``from kiro_crew.acp.runtime_session_setup import withheld_not_delivered`` still works:
the worker stubs a later spec read withdrew, the ``(server, reason code)`` record a
mirrored host's start and the array client write after ``begin_session``, and that
record less what a worker's MCP selection left out. None is an ``AcpRuntime`` member.
The module logs as ``kiro_crew.acp.runtime``, the name the runtime's owners use.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger("kiro_crew.acp.runtime")


def _drop_withdrawn_stubs(
    mcp_servers: list[dict[str, Any]], withdrawn: frozenset[str]
) -> list[dict[str, Any]]:
    """*mcp_servers* without the stubs the later spec read withdrew.

    A crewmate worker's stubs are picked before its KAS payload, or a mirrored
    host's projection, reads the worker spec again, so a server muted in between
    is dropped here, by the later reading. With nothing withdrawn the list is
    returned as it is.
    """
    if not withdrawn:
        return mcp_servers
    for name in sorted(withdrawn):
        logger.info("stub %s withdrawn: the session's spec does not mount its server", name)
    return [e for e in mcp_servers if not (isinstance(e, dict) and e.get("name") in withdrawn)]


def withheld_not_delivered(
    projected: Any,
    spec: Any,
    withdrawn: frozenset[str],
    servers: list[Any],
) -> tuple[tuple[str, str], ...]:
    """``(server, reason code)`` for each server of *spec* the array *servers* leaves out.

    *projected* is the mirror's own record (``SessionProjection.withheld_servers``);
    *withdrawn* adds the worker stubs the later spec read withdrew
    (:func:`_drop_withdrawn_stubs`), under the code the spec gives: a muted entry is
    switched off, a marked one in registry mode is the registry's, a gone one is
    withdrawn. A marked entry outside registry mode is a drop for its marker, not a
    policy, as on KAS. A name *servers* still carries is delivered and left out.
    With no *spec* (a mirror that withheld its whole array) the withdrawal is not
    coded: the stubs went with the array, under the code the mirror gave it.
    """
    from kiro_crew import mcp_server_policy
    from kiro_crew.acp.mcp_session_report import (
        WITHHELD_POLICY,
        WITHHELD_REGISTRY,
        WITHHELD_STUB_WITHDRAWN,
        WITHHELD_SWITCHED_OFF,
    )
    from kiro_crew.acp.session_mcp import _registry_mode
    from kiro_crew.mcp_cleanup import (
        mcp_entry_is_muted,
        mcp_entry_is_registry_governed,
        mcp_scope_muted_aliases,
    )
    from kiro_crew.mcp_utils import mcp_server_alias

    codes = dict(projected or ())
    if not isinstance(spec, dict):
        withdrawn = frozenset()
    entries = spec.get("mcpServers") if isinstance(spec, dict) else None
    entries = entries if isinstance(entries, dict) else {}
    scope_muted = mcp_scope_muted_aliases() if withdrawn else frozenset()
    for name in sorted(withdrawn):
        entry = entries.get(name)
        if not isinstance(entry, dict):
            codes.setdefault(name, WITHHELD_STUB_WITHDRAWN)
        elif mcp_server_policy.refusal(name, entry):
            codes.setdefault(name, WITHHELD_POLICY)
        elif mcp_entry_is_muted(entry) or mcp_server_alias(name) in scope_muted:
            codes.setdefault(name, WITHHELD_SWITCHED_OFF)
        elif not mcp_entry_is_registry_governed(entry):
            codes.setdefault(name, WITHHELD_STUB_WITHDRAWN)
        elif _registry_mode():
            codes.setdefault(name, WITHHELD_REGISTRY)
    delivered = {e.get("name") for e in servers if isinstance(e, dict)}
    return tuple((name, code) for name, code in codes.items() if name not in delivered)


def withheld_for_scope(
    withheld: tuple[tuple[str, str], ...],
    scope: tuple[tuple[str, ...] | None, bool],
    active_agent: str,
) -> tuple[tuple[str, str], ...]:
    """*withheld* as it is, or with the switch on less what the worker's selection left out."""
    if runtime_fabric_on():
        from kiro_crew.worker_mcp_selection import (  # noqa: PLC0415 -- on only
            without_selection_withheld,
        )

        return without_selection_withheld(withheld, scope, active_agent)
    return withheld
