"""The bundle's ``agent.json`` and ``mcp.json``, derived from the source spec.

Ported from ``crew_export/spec.py`` and the reader guard in ``serving/smc/bundle.py``
(``validate_tool_refs``): the prompt is inlined, deployment-owned keys are dropped, MCP
servers are narrowed to the approved set and cleaned, and tool grants are narrowed to the
tools that survive.
"""

from __future__ import annotations

import getpass
import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew.agent_sdk.mcp_refs import entry_grants

from . import prompt as _prompt
from . import scan as _scan
from .contract import ExportRefused
from .crew import ResolvedCrew

# `@builtin` names kiro-cli's own native tool group, not an MCP server, so a
# tool reference to it is never treated as dangling. Ported from
# ``serving/smc/bundle.py:BUILTIN_TOOL_GROUPS``.
_BUILTIN_TOOL_GROUPS = frozenset({"builtin"})

# Spec keys dropped on export. Ported from ``crew_export/spec.py:_DROPPED_KEYS``:
# an inherited security posture or a file outside the bundle is a silent policy
# change in the deployment.
_DROPPED_SPEC_KEYS = ("hooks", "includeMcpJson")


def _clean_mcp_server(name: str, server: dict, notes: list[str]) -> dict:
    """Strip secret-bearing material from one server before it ships.

    ``env`` and ``headers`` are SUPPLEMENTARY and are dropped WHOLESALE, not
    scanned-and-kept. Two reasons this is stricter than
    ``crew_export/spec.py:_clean_mcp_server`` (which keeps benign env): the plan's
    own operator-facing note says "env, headers stripped on export", so keeping
    them contradicts what the owner was told; and a bespoke token format the
    scanner does not recognise would otherwise ship. Dropping them leaves a server
    that fails loudly at connect time -- the safe direction -- and the deployment
    re-supplies whatever the container genuinely needs. This tightening is called
    out in the track report.

    ``args`` and ``url`` are LOAD-BEARING: a credential there refuses the export
    rather than being edited out, because a server minus one arg connects and
    misbehaves. The JSON text of a list of ``args`` puts ``", "`` between a flag and
    its value, and the detectors need the label next to the value, so
    ``["--token", "<value>"]`` is not a finding there. So each option (a word that
    starts with ``-`` and holds no ``=``) is also read with the word after it, the
    same way ``candidates.mcp_candidates`` reads it for the plan. As
    ``--flag=value`` in JSON text, which is exactly what the one-element form
    scans, so a pair answers as that form does: splitting a flag from its value
    never hides it, and never refuses a pair that form lets through. One case goes
    further. A value that holds a space is also read as ``--flag 'value'``,
    shell-quoted, because the detectors end a value at a space unless it is quoted.
    Only such a pair is joined: a whole joined line would put a finished value next
    to the following word and read the two as one thing. One kind of value is not
    read with its option at all: a reference to where the secret lives
    (``scan._is_secret_reference``), which is what this refusal asks the owner for.
    """
    out = dict(server)
    for field_name in ("env", "headers"):
        # PRESENT, not "present and a non-empty dict". The type test was there to avoid a
        # note about a field that carried nothing, and it decided the strip as well: a
        # server with ``"env": "TOKEN=sk-live-..."`` or a list of pairs kept the field and
        # shipped it. A malformed value is exactly the one a scanner has no shape for, so
        # the case the type test skipped is the case that most needed dropping.
        if field_name not in out:
            continue
        block = out.pop(field_name)
        if not block:
            continue  # nothing to report, but it is still gone
        # ``len`` only for the shapes that have one. The value may be any type, so the note
        # must not be the thing that raises.
        try:
            count = f"{len(block)} entr(y/ies)"
        except TypeError:
            count = f"a {type(block).__name__} value"
        notes.append(
            f"mcp/{name}: dropped {field_name} ({count}; supplementary and can bear a "
            f"credential, so re-supply via the deployment if needed)"
        )
    for field_name in ("args", "url"):
        value = out.get(field_name)
        if not value:
            continue
        views = [json.dumps(value, ensure_ascii=False)]
        if field_name == "args" and isinstance(value, list):
            words = [str(element) for element in value]
            for flag, word in zip(words, words[1:]):
                if _scan._is_secret_reference(word):
                    continue
                if flag.startswith("-") and "=" not in flag:
                    views.append(json.dumps(f"{flag}={word}", ensure_ascii=False))
                    if any(char.isspace() for char in word):
                        views.append(f"{flag} {shlex.quote(word)}")
        if any(_scan.scan_text(view, f"mcp/{name}/{field_name}") for view in views):
            raise ExportRefused(
                f"MCP server {name!r} carries a credential in {field_name!r}. That "
                f"field cannot be stripped without breaking the server, so the export "
                f"refuses. Move the value into an env var or a vault reference and re-plan."
            )
    return out


# What a host path looks like anywhere inside a string value. A POSIX home, ``/root`` or a
# WSL drive mount counts only where a path starts: after ``file://`` or ``skill://``, glued
# to a one-letter flag (``-I/home/a``), or where no word, path or URL host runs into it, so
# ``http://host/home/x``, ``and/or`` and ``./home/x`` are not one. A Windows drive counts
# with either slash and either case, and a UNC share with backslashes. A system path such
# as ``/usr/bin/node`` is the same on every machine and names no one, so it is not one.
#
# Each branch opens on a literal (``/``, ``:``, two backslashes) and looks BEHIND from
# there, so the scan skips to those characters and no branch backtracks past its start.
_HOST_PATH_RE = re.compile(
    r"/(?:(?<![\w.~%/\\})\]-]/)|(?<=(?i:file):///)|(?<=(?i:skill):///)"
    r"|(?<=-[A-Za-z]/)(?<![\w.-]-[A-Za-z]/))"
    r"(?:(?:home|Users)/[^\s/]|root(?![\w-]|\.\w)|mnt/[A-Za-z]/)"
    r"|:(?<=[A-Za-z]:)(?:(?<!\w.:)|(?<=-[A-Za-z].:)(?<![\w.-]-[A-Za-z].:))[\\/]"
    r"|\\\\(?<!\\\\\\)[^\s\\/]+\\[^\s\\/]"
)

# Account names an operating system, an image or a build service creates by itself. They
# are the same on every such machine, so they name no one, and most are ordinary words:
# looking for one would note every sentence that says "user". Their paths are still noted.
_STOCK_ACCOUNT_NAMES = frozenset(
    "admin administrator agent app build codespace dev docker ec2-user guest nobody node "
    "root runner runneradmin test ubuntu user vagrant vscode".split()
)

# A shorter account name is not looked for: one or two letters match ordinary words.
_ACCOUNT_NAME_MIN_LEN = 3

# The only dict keys a note prints: field names of the agent spec format, which are the
# same in every spec. Top-level fields, then the fields of an MCP server, of a tool's
# settings and of a resource entry. Every other key is text the owner wrote (a server
# name, a tool name, a key of their own), and a note names it by its position instead.
_KNOWN_SPEC_FIELDS = frozenset(
    "name description prompt mcpServers tools excludedTools toolAliases allowedTools "
    "permissions toolsSettings resources hooks includeMcpJson useLegacyMcpJson includePowers "
    "model keyboardShortcut welcomeMessage managedToolPolicy includeCrewContext "
    "includeCrossSessionContext slashCommand systemPrompt "
    "command args cwd url env headers type disabled timeout oauth oauthScopes "
    "allowedPaths deniedPaths allowedCommands deniedCommands autoAllowReadonly denyByDefault "
    "source indexType autoUpdate".split()
)


def _host_path_notes(spec: dict) -> list[str]:
    """Name each field of the bundle's spec whose value keeps a host path or the account name.

    Nothing here changes ``spec``: the bundle ships these values as written. A note never
    prints text the owner wrote, because build output lands in logs. A field's name is built
    only from a key in ``_KNOWN_SPEC_FIELDS``, ``<key N>`` for any other key (its place in
    its dict as the bundle writes it, from 0) and ``[N]`` for a list entry, and what follows
    it is one of two fixed texts. Only string VALUES are read, never a key. A field gets one
    note per kind however often it matches. ``mcp.json`` is ``spec["mcpServers"]`` and the
    inlined persona is ``spec["prompt"]``, so one walk reads both files. The walk keeps its
    own stack, so a value nested deep or wide cannot fail here.
    """
    try:
        account = getpass.getuser()
    except (ImportError, KeyError, OSError):
        # No passwd entry (a container), no name in the environment: skip this one check.
        account = ""
    account_re = None
    if len(account) >= _ACCOUNT_NAME_MIN_LEN and account.casefold() not in _STOCK_ACCOUNT_NAMES:
        # In either case, with no letter or digit on either side. The look-behind comes
        # first: a name of one repeated letter is then not compared at every position.
        account_re = re.compile(rf"(?<![^\W_]){re.escape(account)}(?![^\W_])", re.IGNORECASE)

    def _name(field: Any) -> str:
        # ``field`` is ``(parent field, ".key" or "[index]")``, and None at the top.
        parts: list[str] = []
        while field is not None:
            field, part = field
            parts.append(part)
        return "".join(reversed(parts)).removeprefix(".")

    notes: list[str] = []
    stack: list[tuple[Any, object]] = [(None, spec)]
    while stack:
        field, value = stack.pop()
        children: list[tuple[Any, object]] = []
        if isinstance(value, str):
            if _HOST_PATH_RE.search(value):
                notes.append(f"{_name(field)}: absolute host path kept")
            if account_re is not None and account_re.search(value):
                notes.append(f"{_name(field)}: build account name kept")
        elif isinstance(value, dict):
            for position, (key, child) in enumerate(value.items()):
                shown = key if key in _KNOWN_SPEC_FIELDS else f"<key {position}>"
                children.append(((field, f".{shown}"), child))
        elif isinstance(value, list):
            children = [((field, f"[{index}]"), child) for index, child in enumerate(value)]
        stack.extend(reversed(children))
    return notes


@dataclass
class SpecResult:
    spec: dict
    mcp: dict
    notes: list[str] = field(default_factory=list)


def build_spec(
    crew: ResolvedCrew, agent_spec: dict, selected_mcp: set[str], agents_dir: Path
) -> SpecResult:
    """Produce the bundle's ``agent.json`` and ``mcp.json`` from a source spec."""
    notes: list[str] = []
    spec = json.loads(json.dumps(agent_spec))  # detach from the source mapping

    if spec.get("name") != crew.name:
        notes.append(f"renamed spec {spec.get('name')!r} -> {crew.name!r}")
    spec["name"] = crew.name

    _prompt._inline_prompt(spec, crew.name, agents_dir, notes)

    for key in _DROPPED_SPEC_KEYS:
        if key in spec:
            spec.pop(key)
            notes.append(f"dropped {key!r}: it is a deployment decision, not the owner's")

    # MCP: keep only what curation approved, cleaned of secret material.
    raw_servers = agent_spec.get("mcpServers")
    source_servers: dict = raw_servers if isinstance(raw_servers, dict) else {}
    mcp: dict[str, dict] = {}
    for name in sorted(selected_mcp):
        server = source_servers.get(name)
        if not isinstance(server, dict):
            raise ExportRefused(
                f"plan selects MCP server {name!r}, which the spec does not declare"
            )
        mcp[name] = _clean_mcp_server(name, server, notes)
    dropped = sorted(set(source_servers) - set(mcp))
    if dropped:
        notes.append(f"MCP servers not selected: {', '.join(dropped)}")

    # Both files are emitted from this one dict so they cannot drift within a build
    # (crew_export/spec.py records the bug where they did). agent.json stays
    # installable as-is.
    if mcp:
        spec["mcpServers"] = mcp
    else:
        spec.pop("mcpServers", None)

    # tools: a `@server` reference to a server curation removed leaves the crew
    # holding a tool that points at nothing (kiro-cli drops it silently at mount
    # time). `@builtin` is kiro-cli's native group and is NOT an orphan.
    removed_servers = set(source_servers) - set(mcp)

    def _is_orphan(entry: str) -> bool:
        if not entry.startswith("@"):
            return False
        server = entry[1:].split("/", 1)[0]
        return server not in _BUILTIN_TOOL_GROUPS and server in removed_servers

    tools = spec.get("tools")
    # Shape first, and REFUSE rather than ignore. The isinstance(list) branch below quietly
    # skipped a non-list, and then `set(spec.get("tools") or [])` a few lines down hit it
    # anyway: a truthy non-iterable such as `"tools": 3` raised an uncaught TypeError. That
    # crash is loud and happens before anything is written, so nothing was corrupted -- but
    # a traceback tells the operator nothing about which field of which file is wrong, and
    # silently ignoring the value would ship a spec whose tool list is not the one they
    # wrote. allowedTools is checked with it because it feeds the same expression.
    for field_name in ("tools", "allowedTools"):
        value = spec.get(field_name)
        if value is not None and not isinstance(value, list):
            raise ExportRefused(
                f"{field_name!r} in the agent spec is {type(value).__name__}, not a list. "
                f"The bundle's tool grants are computed from it, so a value of another "
                f"shape cannot be narrowed safely. Fix the spec."
            )
    if isinstance(tools, list):
        # REFUSE a non-string element, never ``str()`` it. Coercing a dict/int/list into a
        # tool id fabricates a capability grant nothing in the spec authorized, and the bundle
        # is then SIGNED with it -- worse than a missing tool, which fails visibly at use, an
        # invented one may succeed. Element type is invalid input, so it is named and refused.
        for e in tools:
            if not isinstance(e, str):
                raise ExportRefused(
                    f"'tools' contains a {type(e).__name__} entry ({e!r}), not a string. A "
                    f"tool grant is computed from it and would be fabricated by coercion; the "
                    f"bundle is signed, so an invented capability cannot be allowed. Fix the "
                    f"spec."
                )
        kept = [e for e in tools if not _is_orphan(e)]
        orphans = [e for e in tools if _is_orphan(e)]
        spec["tools"] = kept
        if orphans:
            notes.append("removed tool references with no surviving server: " + ", ".join(orphans))

    # allowedTools cannot inflate past the surviving tools: a grant for a tool the
    # bundle does not carry is dropped. A grant stays when it is a ``tools`` entry, or
    # when it names one tool and a ``tools`` entry of the documented whole-set shapes
    # carries it (``*``, a bare ``@server``, and ``@builtin`` for a bare built-in
    # name) and, for an ``@server/...`` grant, the bundle keeps that server. A grant
    # that is itself a pattern stays only as an exact ``tools`` entry.
    final_tools = set(spec.get("tools") or [])
    whole_sets = {e for e in final_tools if e == "*" or (e.startswith("@") and "/" not in e)}
    # The characters that make an ``allowedTools`` entry a pattern rather than one name.
    pattern_chars = frozenset("*?[]{}!\\")

    def _carried(grant: str) -> bool:
        if _is_orphan(grant):
            return False
        if grant in final_tools:
            return True
        # globset, which kiro-cli matches grants with, also reads braces, ``!`` and a
        # backslash as pattern syntax.
        if not grant or not pattern_chars.isdisjoint(grant):
            return False
        if grant.startswith("@"):
            server = grant[1:].split("/", 1)[0]
            if server not in _BUILTIN_TOOL_GROUPS and server not in mcp:
                return False
        elif "@builtin" in final_tools:
            return True
        return any(entry_grants(entry, grant) for entry in whole_sets)

    # REFUSE a non-string allowedTools element rather than silently dropping it (the same
    # invented-vs-omitted concern as tools above: a dropped grant is a silent capability
    # change in a signed bundle). Shape of the list itself is checked at the top of this
    # function; here the elements are.
    raw_allowed = spec.get("allowedTools") or []
    for t in raw_allowed:
        if not isinstance(t, str):
            raise ExportRefused(
                f"'allowedTools' contains a {type(t).__name__} entry ({t!r}), not a string. "
                f"It grants a capability in a signed bundle and cannot be coerced or dropped "
                f"silently. Fix the spec."
            )
    granted = sorted(t for t in raw_allowed if _carried(t))
    if sorted(raw_allowed) != granted:
        notes.append(f"allowedTools narrowed to surviving tools ({len(granted)} kept)")
    spec["allowedTools"] = granted

    rendered = json.dumps(spec, indent=2, ensure_ascii=False)
    if _scan.scan_text(rendered, "agent.json"):
        raise ExportRefused("the agent spec contains a credential after cleaning")

    notes.extend(_host_path_notes(spec))
    return SpecResult(spec=spec, mcp=mcp, notes=notes)
