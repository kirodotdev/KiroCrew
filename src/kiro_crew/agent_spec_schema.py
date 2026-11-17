"""One table of the agent spec fields, read by the offline checker and the JSON Schema.

``kirocrew agent validate`` and ``kirocrew agent validate --print-schema`` both
answer from :data:`FIELDS`, so a field added to the table is checked and
published together. The schema also carries the rules :func:`check_spec` applies
to each ``mcpServers``, ``tools`` and ``allowedTools`` entry and to a key set
beside its alias (:data:`_ALIASED_FIELDS`), so an editor applying it to a JSON
spec gives the checker's verdict on them. The table lists the top-level
fields kiro-cli documents (``docs/reference/kiro-cli/custom-agents``) plus the
few Kiro Crew itself writes; it is not a claim that kiro-cli accepts nothing
else, which is why :func:`check_spec` can be told to let unknown fields pass.

Pure functions over a parsed spec dict: no file, config or network access.
Whether an ``@server`` ref names a server a session can reach is not checked here:
that depends on the backend and on what Kiro Crew mounts, and ``kirocrew doctor``
judges it per backend with the resolver a session uses.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kiro_crew.mcp_cleanup import MCP_REGISTRY_TYPE, mcp_entry_is_registry_governed

#: Value shapes a field can take. ``any`` states nothing about the value; ``tools``
#: is a list of strings or the single string ``"*"`` (every tool).
KINDS = ("string", "bool", "object", "string_list", "tools", "resources", "hooks", "any")


@dataclass(frozen=True)
class SpecField:
    """One top-level spec field: its key, the shape of its value and what it does."""

    name: str
    kind: str
    doc: str


FIELDS: tuple[SpecField, ...] = (
    SpecField("$schema", "string", "URL of the JSON Schema that describes this file."),
    SpecField("name", "string", "Agent identifier; defaults to the file name."),
    SpecField("description", "string", "Human-readable purpose."),
    SpecField("prompt", "string", "System prompt, inline or a file:// URI."),
    SpecField("mcpServers", "object", "MCP servers the agent defines, keyed by server name."),
    SpecField(
        "tools", "tools", 'Tools the agent can use, or "*"; @server and @server/tool name MCP.'
    ),
    SpecField("excludedTools", "string_list", "Tools removed even when tools allows them."),
    SpecField("toolAliases", "object", "Tool name remapping."),
    SpecField("allowedTools", "string_list", "Tools that run without a permission prompt."),
    SpecField("permissions", "object", "Inline capability-based allow and deny rules."),
    SpecField("toolsSettings", "object", "Per-tool configuration."),
    SpecField("resources", "resources", "Files, skills and knowledge bases."),
    SpecField("hooks", "hooks", "Lifecycle commands."),
    SpecField("includeMcpJson", "bool", "Also mount the servers of the mcp.json files."),
    SpecField("useLegacyMcpJson", "bool", "Older spelling of includeMcpJson."),
    SpecField("includePowers", "bool", "Include IDE-installed powers."),
    SpecField("model", "string", "Model id."),
    SpecField("keyboardShortcut", "string", "Quick-switch shortcut, such as ctrl+a."),
    SpecField("welcomeMessage", "string", "Message shown when the agent is selected."),
    SpecField("managedToolPolicy", "object", "Policy written by an administrator."),
    SpecField(
        "includeCrewContext", "bool", "Kiro Crew: false keeps Crew context out of the session."
    ),
    SpecField(
        "includeCrossSessionContext",
        "bool",
        "Kiro Crew: false keeps stored memory and lessons out of the session.",
    ),
    SpecField(
        "systemPrompt", "string", "Another spelling of prompt; prompt wins when both are set."
    ),
    SpecField("slashCommand", "any", "Slash command settings, read by kiro-cli."),
    SpecField(
        "claudeCodeAgent", "string", "Kiro Crew: the Claude Code agent a claude session runs as."
    ),
)

_BY_NAME = {field.name: field for field in FIELDS}

#: ``(key, alias)`` pairs kiro-cli reads as one field: its strict parser refuses a
#: JSON spec that sets both as a duplicate field and drops the whole agent, as
#: ``dashboard/side_readonly_spec.py`` records in ``_ALIASED_SPEC_KEYS``.
_ALIASED_FIELDS: tuple[tuple[str, str], ...] = (("includeMcpJson", "useLegacyMcpJson"),)

#: The json-schema fragment for each kind that has one.
_SCHEMA_FRAGMENTS: dict[str, dict[str, Any]] = {
    "string": {"type": "string"},
    "bool": {"type": "boolean"},
    "object": {"type": "object"},
    "string_list": {"type": "array", "items": {"type": "string"}},
    "tools": {"oneOf": [{"const": "*"}, {"type": "array", "items": {"type": "string"}}]},
    "resources": {"type": "array", "items": {"type": ["string", "object"]}},
    "hooks": {"type": ["object", "array"]},
    "any": {},
}


def _space_class() -> str:
    """Every character ``str.isspace`` reads as whitespace, for a regex character class.

    The checker judges whitespace with ``isspace`` and ``strip``, and ECMA-262's
    ``\\s``, which editors apply, is a different set, so the schema lists these.
    ``isspace`` holds no character past the BMP.
    """
    return "".join(chr(code) for code in range(0x10000) if chr(code).isspace())


def _entry_fragments() -> dict[str, dict[str, Any]]:
    """The fragments of the fields :func:`check_spec` also judges entry by entry.

    A ``tools`` / ``allowedTools`` entry is not empty, holds no whitespace and names
    a server after ``@`` (:func:`_tool_entry_problem`). An ``mcpServers`` entry is an
    object whose typed keys have their shapes and that launches (a non-blank
    ``command`` or ``url``), defers to the registry or only mutes
    (:func:`_server_problems`).
    """
    space = _space_class()
    entry = {
        "type": "string",
        "minLength": 1,
        "not": {"anyOf": [{"pattern": f"[{space}]"}, {"pattern": "^@/"}, {"const": "@"}]},
    }
    non_blank = {"type": "string", "pattern": f"[^{space}]"}
    server = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "url": {"type": "string"},
            "args": {"type": "array", "items": {"type": "string"}},
            "env": {"type": "object"},
            "disabled": {"type": "boolean"},
        },
        "anyOf": [
            {"required": ["command"], "properties": {"command": non_blank}},
            {"required": ["url"], "properties": {"url": non_blank}},
            {"required": ["type"], "properties": {"type": {"const": MCP_REGISTRY_TYPE}}},
            {"required": ["disabled"], "properties": {"disabled": {"const": True}}},
        ],
    }
    return {
        "mcpServers": {"type": "object", "additionalProperties": server},
        "tools": {"oneOf": [{"const": "*"}, {"type": "array", "items": entry}]},
        "allowedTools": {"type": "array", "items": entry},
    }


def json_schema() -> dict[str, Any]:
    """The JSON Schema (draft 2020-12) of an agent spec, built from :data:`FIELDS`.

    Its ``mcpServers``, ``tools`` and ``allowedTools`` entries carry the rules
    :func:`check_spec` applies to them (:func:`_entry_fragments`), and a key set
    beside its alias is refused.
    """
    entries = _entry_fragments()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Agent spec",
        "type": "object",
        "properties": {
            f.name: {**entries.get(f.name, _SCHEMA_FRAGMENTS[f.kind]), "description": f.doc}
            for f in FIELDS
        },
        "additionalProperties": False,
        "allOf": [{"not": {"required": [key, alias]}} for key, alias in _ALIASED_FIELDS],
    }


def _shape_problem(kind: str, value: Any) -> str:
    """Why *value* is not a *kind*, or ``""`` when it is."""
    if kind == "string":
        return "" if isinstance(value, str) else "must be a string"
    if kind == "bool":
        return "" if isinstance(value, bool) else "must be true or false"
    if kind == "object":
        return "" if isinstance(value, dict) else "must be an object"
    if kind == "string_list":
        if not isinstance(value, list):
            return "must be a list of strings"
        for index, item in enumerate(value):
            if not isinstance(item, str):
                return f"entry {index} must be a string"
        return ""
    if kind == "tools":
        if value == "*":
            return ""
        if not isinstance(value, list):
            return 'must be "*" or a list of strings'
        return _shape_problem("string_list", value)
    if kind == "resources":
        if not isinstance(value, list):
            return "must be a list"
        for index, item in enumerate(value):
            if not isinstance(item, (str, dict)):
                return f"entry {index} must be a string or an object"
        return ""
    if kind == "hooks":
        return "" if isinstance(value, (dict, list)) else "must be an object or a list"
    return ""


def _tool_entry_problem(entry: str) -> str:
    """Why one ``tools`` / ``allowedTools`` entry is malformed, or ``""``.

    ``@server``, ``@server/`` and ``@server/*`` all name the whole server, as the
    session's own grant matching reads them; only a ref with no server is wrong.
    """
    if not entry.strip():
        return "is empty"
    if any(ch.isspace() for ch in entry):
        return "contains whitespace"
    if entry.startswith("@") and not entry[1:].partition("/")[0]:
        return "names no server after @"
    return ""


def _server_problems(servers: Mapping[str, Any]) -> list[tuple[str, str]]:
    problems: list[tuple[str, str]] = []
    for name, entry in sorted(servers.items(), key=lambda kv: str(kv[0])):
        where = f"mcpServers.{name}"
        if not isinstance(entry, dict):
            problems.append((where, "must be an object"))
            continue
        command, url = entry.get("command"), entry.get("url")
        launchable = (isinstance(command, str) and command.strip()) or (
            isinstance(url, str) and url.strip()
        )
        # Only a literal true mutes: a string such as "false" is refused by the spec
        # schemas the harnesses apply, though Kiro Crew's own reading (fail-closed)
        # treats it as a mute, so it is reported, not taken as a mute-only entry.
        disabled = entry.get("disabled")
        if "disabled" in entry and not isinstance(disabled, bool):
            problems.append((f"{where}.disabled", "must be true or false"))
        if not launchable and not (mcp_entry_is_registry_governed(entry) or disabled is True):
            problems.append((where, "names neither a command to run nor a url to reach"))
        if "command" in entry and not isinstance(command, str):
            problems.append((f"{where}.command", "must be a string"))
        if "url" in entry and not isinstance(url, str):
            problems.append((f"{where}.url", "must be a string"))
        args = entry.get("args")
        if "args" in entry and not (
            isinstance(args, list) and all(isinstance(a, str) for a in args)
        ):
            problems.append((f"{where}.args", "must be a list of strings"))
        if "env" in entry and not isinstance(entry.get("env"), dict):
            problems.append((f"{where}.env", "must be an object"))
    return problems


def check_spec(
    spec: Any, *, allow_unknown: bool = False, markdown: bool = False
) -> list[tuple[str, str]]:
    """Every problem in a parsed spec, as ``(field path, message)`` pairs in field order.

    *allow_unknown* stops an unlisted top-level field from being reported, for a
    kiro-cli newer than this table. *markdown* says the spec is the markdown form,
    where a key set beside its alias is not reported: kiro-cli reads only the JSON
    form, and Crew's KAS projection carries one key. Never raises.
    """
    if not isinstance(spec, dict):
        return [("", "the spec must be an object")]
    problems: list[tuple[str, str]] = []
    for key in sorted(spec, key=str):
        known = _BY_NAME.get(key) if isinstance(key, str) else None
        if known is None:
            if not allow_unknown:
                problems.append((str(key), "unknown field"))
            continue
        reason = _shape_problem(known.kind, spec[key])
        if reason:
            problems.append((key, reason))
    for key, alias in _ALIASED_FIELDS:
        if not markdown and key in spec and alias in spec:
            problems.append(
                (
                    alias,
                    f"is the older spelling of {key}, which is also set; kiro-cli drops an "
                    f"agent that sets both, so keep only {key}",
                )
            )
    servers = spec.get("mcpServers")
    if isinstance(servers, dict):
        problems.extend(_server_problems(servers))
    for field_name in ("tools", "allowedTools"):
        entries = spec.get(field_name)
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(entries):
            reason = _tool_entry_problem(entry) if isinstance(entry, str) else ""
            if reason:
                problems.append((f"{field_name}[{index}]", f"{entry!r} {reason}"))
    return problems
