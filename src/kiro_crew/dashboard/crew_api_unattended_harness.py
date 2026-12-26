"""Which engine's own built-in ids an installed App's unattended entry answers to.

An App lists ``turns.unattended:fs_write`` and the owner approves the words shown for
``fs_write``. ``crew_api_unattended.listed_call`` matches a built-in call by its stamped
``tool_name`` (``tool_names.builtin_names``), but Antigravity stamps no ``tool_name``
on its own tools, and goose stamps its own edit ``edit``. Neither ever matched. Those
engines name the call only in ``AcpEvent.harness_tool_id`` (``antigravity#edit_file``).

:data:`UNATTENDED_HARNESS_IDS` names, per engine, the ids that do no more than one
declared name's work, so the owner's approval covers the same work on that engine.
It is written by hand on purpose. ``acp.harness_tool_names`` maps the same ids for
hook matching, where a row too many only refuses or observes, so those tables are
over-inclusive by design. A row here runs a call unasked, so this table lists less:

* no delete, move or patch id, since each does more than "create and change files";
* no id an Antigravity ``search`` kind falls back to (``search_directory``), since that
  kind does not prove a file search;
* no sub-agent id, since a sub-agent runs other tools;
* no claude, codex, opencode or mimocode row. claude's id falls back to a title built
  from the call's arguments when its ``_meta.claudeCode`` block is absent; codex's id
  is derived from the kind and ``apply_patch`` can delete; opencode's and mimocode's
  is a title a fused MCP name can equal.

The table is read only for a call whose identity the host read from the frame
(``mcp_identity_trusted``) and that no MCP server served. ``builtin_names`` is not
widened: the gate's grant tiers and ``hooks.confirm_tools`` share it.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final

from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY, ACP_BACKEND_GOOSE


def _rows(by_name: Mapping[str, tuple[str, ...]]) -> Mapping[str, str]:
    """``{engine id: declared name}`` from ``{declared name: engine ids}``."""
    return MappingProxyType({tool_id: name for name, ids in by_name.items() for tool_id in ids})


#: Engine -> ``{its own tool id: the UNATTENDED_BUILTINS name that id's call answers to}``.
UNATTENDED_HARNESS_IDS: Final[Mapping[str, Mapping[str, str]]] = MappingProxyType(
    {
        # Only ids a signed-in turn stated in ``test/fixtures/acp_frames/antigravity``:
        # ``create_file`` and ``edit_file`` (``new-file-live.jsonl``,
        # ``turn-live-1.5.2-tools.jsonl``), ``view_file`` (``turn-live-tools.jsonl``),
        # and ``run_command``, the id a command titled with its own command line gets
        # from its ``execute`` kind (``turn-live-mcp.jsonl``). A row for an id no
        # capture shows would run unasked on whatever a later engine version means by
        # it, so each other id is added with its own capture.
        ACP_BACKEND_ANTIGRAVITY: _rows(
            {
                "fs_write": ("create_file", "edit_file"),
                "fs_read": ("view_file",),
                "execute_bash": ("run_command",),
            }
        ),
        # The developer extension's own edit. The identity reader clears the server
        # for that pair alone (``tool_call_identity``'s ``builtin_writes``), so any
        # other extension's ``edit`` keeps its server and never reaches this table.
        # Its ``write`` and ``shell`` already match through ``builtin_names``.
        ACP_BACKEND_GOOSE: _rows({"fs_write": ("edit",)}),
    }
)


def harness_builtin_name(event: Any) -> str:
    """The declared built-in *event*'s engine-own id stands for, or ``""``.

    Only for a call whose identity the host read from the frame, that no MCP server
    served, and whose ``harness_tool_id`` names an engine with a row here.
    """
    from kiro_crew.agent_sdk import split_harness_tool_id

    if getattr(event, "mcp_identity_trusted", False) is not True:
        return ""
    if getattr(event, "mcp_server_name", "") != "":
        return ""
    tool_id = getattr(event, "harness_tool_id", "")
    if not isinstance(tool_id, str):
        return ""
    parts = split_harness_tool_id(tool_id)
    if parts is None:
        return ""
    backend, name = parts
    declared = UNATTENDED_HARNESS_IDS.get(backend, {}).get(name, "")
    if (
        declared
        and backend == ACP_BACKEND_ANTIGRAVITY
        and not _antigravity_own(event, name, declared)
    ):
        return ""
    return declared


def operator_confirms_declared(state: Any, event: Any) -> bool:
    """Whether an operator ``hooks.confirm_tools`` pattern names the built-in *event*'s
    engine-own id stands for (:func:`harness_builtin_name`), one of its aliases, or
    that engine-own name itself (``edit_file``, ``run_command``, goose's ``edit``).

    The confirm rung matches the call's title and stamped ``tool_name``; Antigravity
    stamps none and titles its own tool ``Run <name>?``, so neither the name an
    unattended approval reads the call as nor the engine's own name reaches that rung.
    Both are matched here. Fails CLOSED like that rung: no hooks config, or a confirm
    list the load could not read, names every such call.
    """
    declared = harness_builtin_name(event)
    if not declared:
        return False
    from kiro_crew.agent_sdk import split_harness_tool_id
    from kiro_crew.hooks import _tool_matches
    from kiro_crew.platform.tool_names import builtin_names

    builder = getattr(state, "context_builder", None)
    config = getattr(getattr(builder, "hooks", None), "_config", None)  # noqa: SLF001
    if config is None or getattr(config, "confirm_tools_unknown", False):
        return True
    patterns = list(getattr(config, "confirm_tools", None) or ())
    parts = split_harness_tool_id(getattr(event, "harness_tool_id", "") or "")
    native = parts[1] if parts else ""
    names = tuple(n for n in (declared, *builtin_names(declared), native) if n)
    return any(_tool_matches(p, n) for p in patterns for n in names)


def _antigravity_own(event: Any, name: str, declared: str) -> bool:
    """Whether Antigravity's request shows *name* is its own tool, not a fused MCP title.

    Antigravity titles the permission request for its own tool ``Run <name>?`` and an
    MCP call with the bare ``<server>_<tool>`` it fuses (both in
    ``test/fixtures/acp_frames/antigravity``). The id alone cannot tell them apart when
    a frame names no ``_meta.mcp`` server: a server ``edit`` serving ``file`` is also
    ``edit_file``. A shell call is titled with its command, so it is proven by the
    host's own shell verdict instead, which a bare MCP title (kind ``other``) never gets.
    """
    if declared == "execute_bash":
        return getattr(event, "is_shell", False) is True
    return getattr(event, "title", None) == f"Run {name}?"
