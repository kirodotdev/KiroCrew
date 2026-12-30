"""Name tables from kiro-cli's tool names to goose's, opencode's, Strands', claude's, codex's.

A spec hook's tool matcher is written in kiro-cli's names (``execute_bash``,
``fs_write``). KAS states its own id for a call and
:func:`kiro_crew.acp.kas_permissions.kas_tool_match_names` maps it back. goose,
opencode, claude and codex state no such id on a permission request, but each
names the tool on the ``tool_call`` frame that comes first:

* goose in ``_meta.goose.toolCall.toolName`` (``shell`` for its builtin shell);
* opencode in the frame's ``title``, which on that first frame is the tool's own
  name (``bash``); later updates reuse the title for the command;
* claude-agent-acp in ``_meta.claudeCode.toolName`` (``Bash``, ``Edit``); a frame
  carrying that block is never named by its title, which the adapter builds from
  the call's arguments;
* codex-acp in its adapter-authored fields: a top-level ``name`` on some calls
  (``exec_command``, ``write_stdin``), else the ``kind`` and the shape of ``rawInput`` its reporters
  write (``codex_tool_name``). Its title is a command or prose and is never read.

The permission event carries that name as its ``harness_tool_id``, joined to the
backend by :data:`HARNESS_TOOL_ID_SEPARATOR` (``goose#shell``). A KAS id never
contains that character (``_dispatch._HARNESS_TOOL_ID_RE``), so a KAS id can never
be read through these tables, and a goose id never through KAS's. On codex the
``tool_call`` event carries the id too, because codex runs most calls without a
permission request. Crew fires no ``preToolUse`` spec hooks on claude or codex, so
there the id is what a Hooks-page PreToolUse matcher and a spec's ``postToolUse``
matcher meet; it is read by hook matching alone, and a hook can only refuse or
observe a call.

Most ids below are tools the live harness offered, measured on goose 1.61.1 (its
tool list as its request log sent it to the model) and on opencode 1.18.30 (as
``opencode debug agent build`` resolved it; the lane's pin is in
``test/real_adapters/package.json``). opencode also has writers and a lister it
offers only to some models or versions (``apply_patch``, whose name its binary
carries, plus ``patch``, ``multiedit`` and ``list``); they get rows too, because a
row for a name that is never stated matches nothing, and a missing row lets that
tool past an ``fs_write`` or ``fs_read`` deny. A tool with no row (opencode's
``todowrite``) is met only by a matcher that names it as written.

An MCP tool needs one more step on opencode. goose states the server in its
``_meta`` block, so the ``@server/tool`` form is built from that. opencode states
only a fused ``<server>_<tool>`` title (``kirocrew-core_monitor_start``). So the
permission event's id names the split instead (``opencode#@kirocrew-core/
monitor_start``), taken against the servers the session is known to mount: the
ones Crew placed, and the ones opencode's own config mounts, which the spawn's
``opencode debug config`` read-back names. That keeps a name opencode rewrote
(``docs.server`` arrives as ``docs_server``) exact. The title is also split at
every ``_``, for a server neither source named. Every split is kept, so a deny
hook on any of them still runs. When the
fused title is also opencode's own tool (``apply_patch``), that tool's kiro-cli
name stays the first name, so a spec hook's stdin still reports the built-in
(``write``, :func:`kiro_crew.agent_sdk.spec_hooks.kiro_cli_hook_payload`).

The module also holds the per-harness ARGUMENT spellings
(:data:`HARNESS_PARAM_ALIASES`), the same kind of table one level down: a harness
tool's own name for an argument Crew's gates read under another.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

from kiro_crew.acp.claude_mcp_names import claude_mcp_server_rule
from kiro_crew.acp.kas_permissions import KIRO_TOOL_ALIASES
from kiro_crew.acp_backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS

#: Joins a backend to the tool name its frame stated. Outside the characters a KAS
#: ``toolId`` may carry, so the two id spaces cannot meet.
HARNESS_TOOL_ID_SEPARATOR = "#"

#: Bound on a tool name a goose or opencode ``tool_call`` frame states, and on a
#: server name Crew keeps to split one with. Wider than any name an exact spec
#: matcher can meet (a matcher is at most 200 characters, and ``mcp__server__tool``
#: is 6 longer than the fused ``server_tool``), and wider than the 64-128
#: characters model providers allow a tool name. It also bounds the splits
#: without a cap that would leave one out: a name this long has fewer than this
#: many ``_``, each split is ``@`` plus the name, and the server splits number at
#: most the known servers (Crew's array, plus at most
#: :data:`MAX_HARNESS_CONFIG_MCP_SERVERS` from opencode's config).
MAX_HARNESS_TOOL_NAME_LEN = 256

#: Bound on how many server names opencode's resolved config contributes. Only a
#: name opencode rewrites counts (:func:`opencode_rewrites_name`); past the bound
#: the session is refused, since a name left out would lose its exact matcher.
MAX_HARNESS_CONFIG_MCP_SERVERS = 256

#: The characters opencode keeps in each half of a fused MCP name; any other is
#: written as ``_`` (its ``replace(/[^a-zA-Z0-9_-]/g, "_")``).
_OPENCODE_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]")

#: Joins the candidate ``@server/tool`` splits of one fused opencode MCP name.
#: A spec matcher cannot itself be written as ``@server/tool`` (the object form's
#: matcher rule takes no ``@`` or ``/``); it names an MCP tool as
#: ``mcp__server__tool``, which these splits also produce.
_MCP_SPLIT_SEPARATOR = "|"

#: kiro-cli tool name -> the goose builtin tools that do the same job.
GOOSE_TOOL_IDS_BY_KIRO_TOOL: dict[str, tuple[str, ...]] = {
    "execute_bash": ("shell",),
    "fs_read": ("tree", "read_image", "analyze"),
    "fs_write": ("write", "edit"),
    "use_subagent": ("delegate",),
}

#: kiro-cli tool name -> the opencode tools that do the same job.
OPENCODE_TOOL_IDS_BY_KIRO_TOOL: dict[str, tuple[str, ...]] = {
    "execute_bash": ("bash",),
    "fs_read": ("read", "list"),
    "fs_write": ("write", "edit", "apply_patch", "patch", "multiedit"),
    "grep": ("grep",),
    "glob": ("glob",),
    "web_fetch": ("webfetch",),
    "web_search": ("websearch",),
    "use_subagent": ("task",),
}

#: kiro-cli tool name -> the Strands harness built-ins that do the same job
#: (``strands_harness.defaults.BUILTIN_TOOL_NAMES``). Unlike goose's and opencode's,
#: a Strands id never comes from the CLI's ``tool_call`` card: only the gate
#: module's envelope names one, and only for a tool it proved is the harness's own
#: built-in (``owner: "builtin"``), so a project's own tool called ``shell`` meets
#: no ``execute_bash`` matcher. ``programmatic_tool_caller`` has no kiro-cli
#: counterpart and is met only by a matcher that names it as written.
STRANDS_TOOL_IDS_BY_KIRO_TOOL: dict[str, tuple[str, ...]] = {
    "execute_bash": ("shell",),
    "fs_read": ("read",),
    "fs_write": ("write", "edit"),
    "web_fetch": ("web_fetch",),
    "web_search": ("web_search",),
    "use_subagent": ("subagent",),
}

#: Backends whose tool ids come ONLY from Kiro Crew's gate envelope, which names
#: the tool's owner. Their ``tool_call`` card states a name and a kind the harness
#: guessed, so neither a card name nor a card's shell verdict names a tool there.
ENVELOPE_NAMED_TOOL_BACKENDS: frozenset[str] = frozenset({ACP_BACKEND_STRANDS})

#: kiro-cli tool name -> the claude-agent-acp built-ins that do the same job, as
#: the adapter stamps them on a ``tool_call`` frame (``_meta.claudeCode.toolName``).
#: claude names an MCP tool ``mcp__<server>__<tool>`` there, so no MCP tool can
#: reach a row. ``Task`` and ``Agent`` are the one subagent tool under the name
#: older and newer claude releases give it.
CLAUDE_TOOL_IDS_BY_KIRO_TOOL: dict[str, tuple[str, ...]] = {
    "execute_bash": ("Bash",),
    "fs_read": ("Read",),
    "fs_write": ("Write", "Edit", "MultiEdit", "NotebookEdit"),
    "grep": ("Grep",),
    "glob": ("Glob",),
    "web_fetch": ("WebFetch",),
    "web_search": ("WebSearch",),
    "use_subagent": ("Task", "Agent"),
}

#: kiro-cli tool name -> the codex model tools that do the same job, as codex-acp
#: 2.3.0 offered them to the model (``exec_command``, ``write_stdin``,
#: ``web_search``; ``shell`` is the classic shell tool of older codex releases).
#: codex turns an ``apply_patch`` command into a file change, which it reports as
#: kind ``edit``. ``view_image`` has no row: codex-acp reports it as one
#: ``tool_call`` frame that is already ``completed`` and sends no update after it,
#: so the turn gets no result for it and its ``postToolUse`` hooks could not fire. codex states no tool id on a permission
#: request, and its ``tool_call`` frame states a tool name only for some calls, so
#: the name is read from the frame's adapter-authored fields
#: (:func:`kiro_crew.acp._dispatch_parts.tool_call_identity.codex_tool_name`), never
#: from its title, which is a command or prose. An MCP call is named only by its
#: ``@server/tool`` identity.
CODEX_TOOL_IDS_BY_KIRO_TOOL: dict[str, tuple[str, ...]] = {
    "execute_bash": ("exec_command", "write_stdin", "shell"),
    "fs_write": ("apply_patch",),
    "web_search": ("web_search",),
}

#: kiro-cli tool name -> the MiMo Code tools that do the same job, by the ids its
#: 0.1.15 tool registry defines (``tool/*.ts``). A model the harness
#: addresses in PascalCase (``Bash``) still reports the internal id on the wire,
#: because the harness maps the name back before the frame is built. Like claude's
#: table, this backend is outside ``ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS``: some of the
#: harness's tools never ask, so the spec's ``preToolUse`` hooks are withheld, while
#: its other hooks are fired by Crew (``ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS``)
#: and meet a call through this row. The fork's subagent tool
#: is ``actor`` (``tool/actor.ts``, asking under its own ``actor`` permission); its
#: ``task`` is a work-item tracker that never asks, not opencode's subagent ``task``.
MIMOCODE_TOOL_IDS_BY_KIRO_TOOL: dict[str, tuple[str, ...]] = {
    "execute_bash": ("bash",),
    "fs_read": ("read", "view_image"),
    "fs_write": ("write", "edit", "apply_patch", "multiedit", "notebook_edit"),
    "grep": ("grep",),
    "glob": ("glob",),
    "web_fetch": ("webfetch",),
    "web_search": ("websearch",),
    "use_subagent": ("actor",),
}

#: The characters MiMo Code keeps in each half of a fused MCP name; any other is
#: written as ``_`` (0.1.15 ``mcp/index.ts:361``, ``replace(/[^a-zA-Z0-9_-]/g,
#: "_")``). Its MCP tools arrive under that fused ``<server>_<tool>`` title,
#: captured as ``crew-probe_crew_probe_echo``.
_MIMOCODE_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]")


def _mimocode_spelled(text: str, unsafe: re.Pattern[str]) -> str:
    """*text* with every *unsafe* character written as MiMo Code writes it.

    The harness's ``replace`` walks UTF-16 code units, so a character outside the
    Basic Multilingual Plane, two units there, becomes two ``_``.
    """
    return unsafe.sub(lambda m: "__" if ord(m.group()) > 0xFFFF else "_", text)


def mimocode_spelling(name: str) -> str:
    """One half of a fused MCP name as MiMo Code writes it (``repo.delete`` -> ``repo_delete``)."""
    return _mimocode_spelled(name, _MIMOCODE_UNSAFE_NAME_CHARS)


#: kiro-cli tool name -> Google Antigravity's canonical built-in tools.
#:
#: The standalone ACP runtime states a native non-execution tool name as
#: ``Run <name>?`` in the first ``tool_call`` title. The parser unwraps that
#: form; the kind fallback in :func:`qualified_harness_tool_id` remains the
#: conservative answer when a frame supplies no usable exact name.
ANTIGRAVITY_TOOL_IDS_BY_KIRO_TOOL: dict[str, tuple[str, ...]] = {
    "execute_bash": ("run_command", "shell"),
    "fs_read": (
        "client_view_file",
        "view_file",
        "read_file",
        "list_directory",
        "list_dir",
    ),
    "fs_write": (
        "client_create_file",
        "client_edit_file",
        "write_file",
        "write_to_file",
        "create_file",
        "edit_file",
        "replace_file_content",
        "multi_replace_file_content",
    ),
    "grep": ("grep_search",),
    "glob": ("find_by_name", "find_file", "search_directory"),
    "web_fetch": ("read_url_content",),
    "web_search": ("search_web",),
    # ``invoke_subagent`` is the name a signed-in 1.4.4 turn stated
    # (``test/fixtures/acp_frames/antigravity/turn-live-refused.jsonl``). The gate
    # refuses it (``antigravity_call_is_unverifiable``); the row lets a rule written
    # for ``use_subagent`` name it too.
    "use_subagent": ("start_subagent", "invoke_subagent"),
}

#: ACP kinds Antigravity uses when its first tool frame carries no exact name.
ANTIGRAVITY_TOOL_ID_BY_KIND: dict[str, str] = {
    "execute": "run_command",
    "edit": "edit_file",
    "read": "view_file",
    "search": "search_directory",
    "fetch": "read_url_content",
}

#: claude-agent-acp's read-only built-ins, keyed by the name the adapter stamps on
#: a ``tool_call`` frame (``_meta.claudeCode.toolName``), mapped to the kiro-cli
#: built-in that does the same job. It names that built-in on a Side Chat
#: permission event (``AcpEvent.harness_builtin_tool``) for the deny floor and the
#: read-only proof. Separate from :data:`CLAUDE_TOOL_IDS_BY_KIRO_TOOL`, which only
#: names a call for hook matching: this one is what the READ_ONLY gate accepts as
#: a read, so it lists the read tools alone and is read on a Side Chat session only.
CLAUDE_READ_ONLY_BUILTINS: dict[str, str] = {
    "Read": "fs_read",
    "Grep": "grep",
    "Glob": "glob",
    "WebFetch": "web_fetch",
    "WebSearch": "web_search",
}

#: goose's read-only built-ins a Side Chat session may run, keyed by the pair goose
#: stamps on a ``tool_call`` frame: ``(_meta.goose.toolCall.extensionName, toolName)``
#: as written, before any prefix is stripped. Mapped to the kiro-cli built-in that
#: does the same job, named on the permission event as ``harness_builtin_tool``.
#: The pair is the ownership proof. goose names an MCP or config extension's tool
#: ``<extension>__<tool>``, so a server called ``developer`` that serves ``tree``
#: arrives as ``("developer", "developer__tree")`` and matches nothing here (measured
#: on goose 1.61.1). Only the builtin ``developer`` extension Crew loads with
#: ``--with-builtin`` states a bare name. ``analyze`` is not listed: goose serves it
#: from an extension named ``analyze``, which the identity-drift refusal turns down
#: on every goose session. No tool that returns a file's text is listed, because
#: goose has none apart from its shell.
GOOSE_READ_ONLY_BUILTINS: dict[tuple[str, str], str] = {
    ("developer", "tree"): "fs_read",
    ("developer", "read_image"): "fs_read",
}

#: MiMo Code's read-only built-ins a Side Chat session may run, keyed by the tool id
#: its first ``tool_call`` frame states as the title, mapped to the kiro-cli built-in
#: that does the same job and the argument naming its target. An MCP tool's fused id
#: always holds the ``_`` joining its halves (``mimocode_tool_id``), so none of these
#: bare names can be an MCP tool, and a side session mounts none anyway. The target
#: must be an ABSOLUTE path: MiMo Code resolves a missing ``path`` (grep, glob) or a
#: relative one against the session's directory, while the gate's path checks resolve
#: a relative path against the gateway's own. Measured on 0.1.15: ``read`` names
#: ``file_path``, ``grep`` and ``glob`` name ``path``, and each asked before running.
MIMOCODE_READ_ONLY_BUILTINS: dict[str, tuple[str, str]] = {
    "read": ("fs_read", "file_path"),
    "grep": ("grep", "path"),
    "glob": ("glob", "path"),
}

#: The MiMo Code tools a Side Chat session's seed denies, which removes each from the
#: tool list the model is offered (0.1.15 ``mimo debug agent build``: the registry
#: keeps ``read``, ``grep``, ``glob``, ``webfetch``, ``websearch``, ``invalid`` and
#: ``mcp_tool_search``). The writers and the shell, and every tool that runs without
#: a permission request (``HARNESS_UNASKED_TOOL_IDS``) apart from ``invalid`` and
#: ``mcp_tool_search``, which only answer a call to an absent tool or search an MCP
#: catalog a side session does not have.
MIMOCODE_SIDE_DENIED_TOOLS: tuple[str, ...] = (
    "bash",
    "edit",
    "write",
    "apply_patch",
    "multiedit",
    "notebook_edit",
    "memory",
    "history",
    "task",
    "actor",
    "skill",
    "skill_search",
    "question",
    "plan_exit",
    "cron",
    "view_image",
)

#: What a MiMo Code Side Chat session may run without asking: the unasked tools its
#: seed leaves on the list. The tripwire stops the harness on any other call that
#: completes unasked.
MIMOCODE_SIDE_UNASKED_TOOL_IDS: frozenset[str] = frozenset({"invalid", "mcp_tool_search"})

#: The backends whose permission event carries a qualified harness tool id.
HARNESS_TOOL_TABLES: dict[str, dict[str, tuple[str, ...]]] = {
    ACP_BACKEND_ANTIGRAVITY: ANTIGRAVITY_TOOL_IDS_BY_KIRO_TOOL,
    ACP_BACKEND_GOOSE: GOOSE_TOOL_IDS_BY_KIRO_TOOL,
    ACP_BACKEND_OPENCODE: OPENCODE_TOOL_IDS_BY_KIRO_TOOL,
    ACP_BACKEND_STRANDS: STRANDS_TOOL_IDS_BY_KIRO_TOOL,
    ACP_BACKEND_CLAUDE: CLAUDE_TOOL_IDS_BY_KIRO_TOOL,
    ACP_BACKEND_CODEX: CODEX_TOOL_IDS_BY_KIRO_TOOL,
    ACP_BACKEND_MIMOCODE: MIMOCODE_TOOL_IDS_BY_KIRO_TOOL,
}

#: A harness's native tools that can complete with no permission request under its
#: seeded asking posture, by the id its ``tool_call`` frame names. The unasked-call
#: tripwire (``AcpClient._tripwire_pi_gate``) passes these and stops the harness on
#: any other call that completes unasked. MiMo Code 0.1.15 (``tool/registry.ts``):
#: ``memory``, ``history`` and ``task`` never call ``ctx.ask``; ``plan_exit`` and
#: ``question`` ask the user through the question service, not the permission
#: service; ``mcp_tool_search`` only searches the deferred MCP catalog; ``invalid``
#: answers a call to a tool that does not exist. ``actor`` asks only to start a
#: subagent, so it passes only when its input names nothing else
#: (:func:`mimocode_actor_asks_nothing`). ``skill_search`` asks only to load the
#: skill it matched, so a search with no match, or one under its auto-load score,
#: completes unasked. Its keys are ``ACP_BACKENDS_UNASKED_NATIVE_TOOLS``.
HARNESS_UNASKED_TOOL_IDS: dict[str, frozenset[str]] = {
    ACP_BACKEND_MIMOCODE: frozenset(
        {
            "memory",
            "history",
            "task",
            "plan_exit",
            "question",
            "mcp_tool_search",
            "invalid",
            "actor",
            "skill_search",
        }
    ),
    # Antigravity 1.4.4 runs its file reads with no permission request in the
    # ``default`` mode Crew writes: every ``view_file`` of the signed-in captures
    # (``test/fixtures/acp_frames/antigravity/turn-live-*.jsonl``) completed unasked
    # under the title ``Running view_file``. The row is the read-only built-ins of
    # ``ANTIGRAVITY_TOOL_IDS_BY_KIRO_TOOL`` (``fs_read``, ``grep``, ``glob``) and
    # nothing that writes, fetches or starts a sub-agent. The tripwire is fail-closed:
    # any other call that completes unasked, a read whose name was never recorded
    # included, stops the session after it ran, except the ``edit_file`` step an
    # allowed ``create_file`` ask vouches for (``acp.antigravity_new_file_ask``).
    ACP_BACKEND_ANTIGRAVITY: frozenset(
        {
            *ANTIGRAVITY_TOOL_IDS_BY_KIRO_TOOL["fs_read"],
            *ANTIGRAVITY_TOOL_IDS_BY_KIRO_TOOL["grep"],
            *ANTIGRAVITY_TOOL_IDS_BY_KIRO_TOOL["glob"],
        }
    ),
}

#: The ``actor`` actions that return before its ask (``tool/actor.ts``); ``run`` and
#: ``spawn`` start a subagent and ask first.
_MIMOCODE_ACTOR_UNASKED_ACTIONS = frozenset({"status", "wait", "cancel", "send", "models"})
_MIMOCODE_ACTOR_UNASKED_LINE = re.compile(
    r"[ \t]*actor[ \t]+(?:status|wait|cancel|send|models)(?:[ \t]|$)"
)
_MIMOCODE_ACTOR_CHAINING = re.compile(r"[;&|$`\\]|\bactor\b.*\bactor\b")


def mimocode_actor_asks_nothing(params: object) -> bool:
    """Whether a MiMo Code ``actor`` call's input names only actions that never ask.

    Read as the harness lifts it (``recoverActorArgs``): ``{"operation": {...}}``, or
    that envelope as a JSON string, passes when its ``action`` is one of
    :data:`_MIMOCODE_ACTOR_UNASKED_ACTIONS`. A ``script`` (``parseActorScript``)
    passes when every line is one such command with its verb spelled plainly and the
    script holds no backslash, shell operator, ``$``, backtick or second ``actor`` on
    a line, so no command can start mid-line whatever the tokenizer splits on. A bare
    ``{subagent_type, description, prompt}`` is a launch, and anything unreadable is
    read as one.
    """
    if not isinstance(params, dict):
        return False
    script = params.get("script")
    if isinstance(script, str) and script.strip():
        lines = [line for line in script.splitlines() if line.strip()]
        return not _MIMOCODE_ACTOR_CHAINING.search(script) and all(
            _MIMOCODE_ACTOR_UNASKED_LINE.match(x) for x in lines
        )
    operation = params.get("operation")
    if isinstance(operation, str):
        try:
            operation = json.loads(operation)
        except ValueError:
            return False
    action = operation.get("action") if isinstance(operation, dict) else None
    return isinstance(action, str) and action in _MIMOCODE_ACTOR_UNASKED_ACTIONS


#: Every harness id in these tables whose backend Crew fires spec hooks for, for the
#: spec reader's "names no tool" warning: the backends of
#: ``ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS``, which hold every member of the
#: gating set. A matcher that meets an id of one of them names a tool some spec
#: hook can see.
HARNESS_TOOL_MATCH_VOCABULARY: frozenset[str] = frozenset(
    tool_id
    for backend, table in HARNESS_TOOL_TABLES.items()
    if backend in ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS
    for ids in table.values()
    for tool_id in ids
)


def opencode_rewrites_name(server: str) -> bool:
    """Whether opencode writes *server* differently in a fused tool title.

    A name of only ``[A-Za-z0-9_-]`` is written as it is, so the every-``_``
    split already yields its exact ``@server/tool``; only another name needs
    to be known to be split back exactly.
    """
    return bool(_OPENCODE_UNSAFE_NAME_CHARS.search(server))


def _opencode_mcp_splits(tool_name: str, mcp_servers: Iterable[str]) -> list[str]:
    """``@server/tool`` for every known server whose ``<server>_`` prefixes the name.

    Compared in opencode's own spelling of the server, since that is what the
    title carries (``docs.server`` arrives as ``docs_server_``); the split keeps
    the name Crew placed, so a matcher written with it still meets the call.
    """
    splits = []
    for server in sorted({s for s in mcp_servers if s}, key=len, reverse=True):
        prefix = f"{_OPENCODE_UNSAFE_NAME_CHARS.sub('_', server)}_"
        if tool_name.startswith(prefix) and len(tool_name) > len(prefix):
            splits.append(f"@{server}/{tool_name[len(prefix):]}")
    # A server neither Crew placed nor the config read-back named still gets a
    # split, at every "_". Each split only adds names a deny hook may meet; none
    # is taken away.
    splits += [
        f"@{tool_name[:i]}/{tool_name[i + 1:]}"
        for i, c in enumerate(tool_name)
        if c == "_" and 0 < i < len(tool_name) - 1
    ]
    return list(dict.fromkeys(splits))


def opencode_fused_mcp_tool(title: str, kind: str, server: str) -> str:
    """The tool half of opencode's fused ``<server>_<tool>`` *title* for *server*, or "".

    Read only off a ``tool_call`` frame's own ``title`` (``AcpEvent.wire_title``), which
    opencode writes as the tool's id (``kirocrew-core_wait``) while the call has no title
    of its own. *kind* must be ``other``, the kind opencode gives every tool it has no
    row for (an MCP tool among them); its built-ins whose later title is model text
    (``read``, ``task``, ``webfetch``) get another kind. Only the one exact *server* is
    tried, in opencode's spelling, and only when neither half holds a ``_``: the
    title's one ``_`` is then the join, so no other server's tool fuses to the same
    title (``kirocrew-core_x`` + ``wait`` is ``kirocrew-core_x_wait``, and names
    nothing here). A tool half outside ``[A-Za-z0-9-]`` names nothing.
    """
    if kind != "other" or len(title) > MAX_HARNESS_TOOL_NAME_LEN:
        return ""
    spelled = _OPENCODE_UNSAFE_NAME_CHARS.sub("_", server)
    if not spelled or "_" in spelled or title.count("_") != 1:
        return ""
    head, _, tool = title.partition("_")
    return tool if head == spelled and tool and not _OPENCODE_UNSAFE_NAME_CHARS.search(tool) else ""


#: The characters pi keeps in a server name it writes into ``mcp__<server>__<tool>``;
#: any other is ``_`` (the gate extension's ``mcpToolPrefix``).
_PI_UNSAFE_SERVER_CHARS = re.compile(r"[^A-Za-z0-9_]")

#: A tool half that cannot hold a fused ``__`` join: words of ``[A-Za-z0-9-]``
#: joined by single ``_``, so the ``__`` before it is the only join in the name.
_FUSED_TOOL_HALF_RE = re.compile(r"[A-Za-z0-9-]+(?:_[A-Za-z0-9-]+)*")


def _fused_tool_half(name: str, prefix: str) -> str:
    """The tool half of *name* after *prefix*, or "" (see :data:`_FUSED_TOOL_HALF_RE`)."""
    if len(name) > MAX_HARNESS_TOOL_NAME_LEN or not name.startswith(prefix):
        return ""
    tool = name[len(prefix) :]
    return tool if _FUSED_TOOL_HALF_RE.fullmatch(tool) else ""


def pi_fused_mcp_tool(title: str, kind: str, server: str, servers: Iterable[str]) -> str:
    """The tool half of pi's ``mcp__<server>__<tool>`` *title* for *server*, or "".

    Read only off a ``tool_call`` frame's own ``title`` (``AcpEvent.wire_title``),
    which pi writes as the tool's name; *kind* must be ``other``, the kind pi-acp
    gives an MCP tool (its shell call, titled by its command, is ``execute``). pi
    writes every server character outside ``[A-Za-z0-9_]`` as ``_``, so another
    server can spell the same (``kirocrew_core`` for ``kirocrew-core``). *servers*
    is every server this session handed pi: *server* must be one of them and no
    other may spell as it does, else the title names nothing. The tool half holds
    no ``__`` and starts and ends with no ``_``, so a longer server
    (``kirocrew_core__x``, ``kirocrew_core_``) cannot fuse to a name read here.
    """
    if kind != "other":
        return ""
    names = [s for s in servers if isinstance(s, str)]
    if server not in names:
        return ""
    spelled = _PI_UNSAFE_SERVER_CHARS.sub("_", server)
    if any(s != server and _PI_UNSAFE_SERVER_CHARS.sub("_", s) == spelled for s in names):
        return ""
    return _fused_tool_half(title, f"mcp__{spelled}__")


def claude_fused_mcp_tool(stamp: str, server: str, servers: Iterable[str]) -> str:
    """The tool half of claude-agent-acp's ``mcp__<server>__<tool>`` *stamp*, or "".

    *stamp* is the adapter's own ``_meta.claudeCode.toolName``
    (``AcpEvent.claude_mcp_tool_name``), never the title, which claude builds from
    the call's arguments. *server* must be one of *servers*, the ones Crew placed on
    this session. Claude Code keeps ``-`` in a server name and writes other unsafe
    characters as ``_`` (``claude_mcp_names``), so only *server* itself fuses to
    its prefix (``kirocrew_core`` and ``kirocrew-core-x`` do not), and the tool
    half's shape rules out a longer server (``kirocrew-core__x``, ``kirocrew-core_``).
    """
    if server not in [s for s in servers if isinstance(s, str)]:
        return ""
    return _fused_tool_half(stamp, claude_mcp_server_rule(server) + "__")


def mimocode_rewrites_name(server: str) -> bool:
    """Whether MiMo Code writes *server* differently in a fused tool title.

    A name of only ``[A-Za-z0-9_-]`` is written as it is, so the every-``_``
    split already yields its exact ``@server/tool``; only another name needs
    to be known to be split back exactly.
    """
    return bool(_MIMOCODE_UNSAFE_NAME_CHARS.search(server))


def _mimocode_mcp_splits(tool_name: str, mcp_servers: Iterable[str]) -> list[str]:
    """``@server/tool`` for every known server whose ``<server>_`` prefixes the name.

    Compared in MiMo Code's own spelling of the server, since that is what the
    title carries (``docs.server`` arrives as ``docs_server_``); the split keeps
    the name Crew placed, so a matcher written with it still meets the call.
    """
    splits = []
    for server in sorted({s for s in mcp_servers if s}, key=len, reverse=True):
        prefix = f"{mimocode_spelling(server)}_"
        if tool_name.startswith(prefix) and len(tool_name) > len(prefix):
            splits.append(f"@{server}/{tool_name[len(prefix):]}")
    # A server neither Crew placed nor the config read-back named still gets a
    # split, at every "_". Each split only adds names a deny hook may meet; none
    # is taken away.
    splits += [
        f"@{tool_name[:i]}/{tool_name[i + 1:]}"
        for i, c in enumerate(tool_name)
        if c == "_" and 0 < i < len(tool_name) - 1
    ]
    return list(dict.fromkeys(splits))


def qualified_harness_tool_id(
    backend: str,
    tool_name: str,
    mcp_servers: Iterable[str] = (),
    *,
    tool_kind: str = "",
    mcp_server: str = "",
    mcp_tool: str = "",
) -> str:
    """``backend#tool_name`` for a backend with a table, else ``""``.

    On opencode a name that is a placed server's fused MCP tool becomes its
    ``@server/tool`` split (see the module docstring). On Antigravity an MCP call is
    ``@server/tool`` from its trusted ``_meta.mcp`` pair: *mcp_tool* is the tool half,
    and the frame's title (*tool_name*, ``probe_echo_probe``) fuses the server into it.
    """
    if backend not in HARNESS_TOOL_TABLES:
        return ""
    if backend == ACP_BACKEND_ANTIGRAVITY and mcp_server and (mcp_tool or tool_name):
        return f"{backend}{HARNESS_TOOL_ID_SEPARATOR}@{mcp_server}/{mcp_tool or tool_name}"
    if backend == ACP_BACKEND_ANTIGRAVITY and (not tool_name or tool_kind == "execute"):
        # An execute frame's title is the command line, so a one-token command
        # (``ls``) would otherwise name the tool and miss every shell matcher.
        tool_name = ANTIGRAVITY_TOOL_ID_BY_KIND.get(tool_kind, "")
    if not tool_name:
        return ""
    if backend in ENVELOPE_NAMED_TOOL_BACKENDS:
        # A card's name is not owner-proven there; the ids come only from the gate
        # envelope (``_dispatch_parts.permission_requests.strands_envelope_identity``).
        return ""
    if backend == ACP_BACKEND_OPENCODE:
        splits = _opencode_mcp_splits(tool_name, mcp_servers)
        if splits:
            tool_name = _MCP_SPLIT_SEPARATOR.join(splits)
    elif backend == ACP_BACKEND_MIMOCODE:
        splits = _mimocode_mcp_splits(tool_name, mcp_servers)
        if splits:
            tool_name = _MCP_SPLIT_SEPARATOR.join(splits)
    return f"{backend}{HARNESS_TOOL_ID_SEPARATOR}{tool_name}"


def start_event_tool_id(
    backend: str,
    stated_name: str,
    *,
    tool_kind: str = "",
    mcp_server: str = "",
    mcp_tool: str = "",
) -> str:
    """The qualified id a ``tool_call`` event carries for its PostToolUse spec hooks.

    Only a harness that runs calls with no permission request names the call this
    early: codex runs most calls that way, Antigravity runs its file reads that way,
    and MiMo Code runs ``memory``, ``task`` and an ``actor`` ``status`` that way, so no
    permission event ever names those. MiMo Code's trusted MCP server, when the frame
    names one, is the server its fused title is split against. Every other backend is
    named by its permission request alone, and gets ``""``.
    """
    if backend == ACP_BACKEND_CODEX:
        return qualified_harness_tool_id(ACP_BACKEND_CODEX, stated_name)
    if backend == ACP_BACKEND_MIMOCODE:
        return qualified_harness_tool_id(
            ACP_BACKEND_MIMOCODE, stated_name, (mcp_server,) if mcp_server else ()
        )
    if backend == ACP_BACKEND_ANTIGRAVITY:
        return qualified_harness_tool_id(
            ACP_BACKEND_ANTIGRAVITY,
            stated_name,
            tool_kind=tool_kind,
            mcp_server=mcp_server,
            mcp_tool=mcp_tool,
        )
    return ""


def split_harness_tool_id(tool_id: str) -> tuple[str, str] | None:
    """``(backend, tool_name)`` of a qualified id, or ``None`` for any other id."""
    backend, sep, name = tool_id.partition(HARNESS_TOOL_ID_SEPARATOR)
    if not sep or not name or backend not in HARNESS_TOOL_TABLES:
        return None
    return backend, name


def harness_tool_match_names(tool_id: str) -> tuple[str, ...] | None:
    """The names a tool matcher meets for a qualified id, or ``None`` if unqualified.

    Built as :func:`kiro_crew.acp.kas_permissions.kas_tool_match_names` builds KAS's:
    the kiro-cli name whose row reaches the tool first, then the harness's own name,
    then kiro-cli's aliases for that name. So ``execute_bash``, ``shell`` and
    ``bash`` all meet an opencode shell call, and the first name is the kiro-cli
    built-in a spec hook's stdin is told the call is
    (:func:`kiro_crew.agent_sdk.spec_hooks.kiro_cli_hook_payload`).
    """
    parts = split_harness_tool_id(tool_id)
    if parts is None:
        return None
    backend, name = parts
    if name.startswith("@"):
        # An MCP call: its @server/tool and mcp__server__tool forms, then the
        # fused name the harness stated. A fused name that is also the harness's
        # own tool (opencode's ``apply_patch``, split at its "_" as ``@apply/
        # patch``) keeps that tool's names too, so a hook on either reading still
        # runs -- and they go FIRST, because the first name decides a spec hook's
        # stdin ``tool_name``: a ``write`` deny that branches on it must
        # be told ``write``, not a made-up MCP name.
        forms: list[str] = []
        fused: list[str] = []
        for split in name.split(_MCP_SPLIT_SEPARATOR):
            server, _, tool = split[1:].partition("/")
            forms += [split, f"mcp__{server}__{tool}"]
            fused.append(f"{_fused_server_spelling(backend, server)}_{tool}")
        if backend in ENVELOPE_NAMED_TOOL_BACKENDS or backend == ACP_BACKEND_ANTIGRAVITY:
            # The envelope (or Antigravity's trusted ``_meta.mcp`` pair) proved an MCP
            # server's tool: only its MCP forms name it. The fused spelling is
            # opencode's, and here ``web_fetch`` fused from ``@web/fetch`` (or
            # ``view_file`` from ``@view/file``) is not the built-in its hook means.
            return tuple(dict.fromkeys(forms))
        table = HARNESS_TOOL_TABLES[backend]
        native_tools = [f for f in dict.fromkeys(fused) if any(f in ids for ids in table.values())]
        native = [n for f in native_tools for n in _native_match_names(backend, f)]
        return tuple(dict.fromkeys([*native, *forms, *fused]))
    return _native_match_names(backend, name)


def _fused_server_spelling(backend: str, server: str) -> str:
    """*server* as *backend* writes it in a fused ``<server>_<tool>`` title.

    The same spelling ``_opencode_mcp_splits`` / ``_mimocode_mcp_splits`` compare
    against, so the fused name a matcher is handed is the one the harness stated:
    MiMo Code's writes a character outside the BMP as ``__``
    (:func:`mimocode_spelling`).
    """
    if backend == ACP_BACKEND_MIMOCODE:
        return mimocode_spelling(server)
    return _OPENCODE_UNSAFE_NAME_CHARS.sub("_", server)


def _native_match_names(backend: str, name: str) -> tuple[str, ...]:
    """The kiro-cli name whose row reaches *name*, then *name*, then the aliases."""
    table = HARNESS_TOOL_TABLES[backend]
    kiro_names = sorted(kiro for kiro, ids in table.items() if name in ids)
    aliases = sorted(alias for alias, kiro in KIRO_TOOL_ALIASES.items() if kiro in kiro_names)
    return tuple(dict.fromkeys([*kiro_names, name, *aliases]))


# Per-harness argument spellings, read onto the names Crew's gates judge.
#
# The path and patch checks in ``kiro_crew.platform.tool_paths`` read one set of
# argument names on every backend (``file_path``, ``patchText``, ...). A harness
# whose own tools name the same argument differently is listed here, by backend,
# and only that backend's permission events gain the canonical spelling: no other
# backend's arguments are read any differently, and the shared readers stay
# unaware of which harness sent a call.
#
# MiMo Code 0.1.15 names ``notebook_edit``'s target ``notebook_path``
# (``tool/notebook-edit.ts``) and ``apply_patch``'s envelope ``patch_text``
# (``tool/apply_patch.ts``; the envelope and its parser are OpenCode's). Without
# the alias a ``notebook_edit`` names no target the write-protected tier can read,
# so every call is refused (captured live on xiaomi ``mimo-v2.6-flash``).
#
# claude-agent-acp names ``NotebookEdit``'s target ``notebook_path`` as well, and
# states the call as kind ``other`` with no diff block, so without the alias the
# ``spec-write-allowlist`` row has no target to judge.

#: backend -> {the harness's argument name: the name the gates read}.
HARNESS_PARAM_ALIASES: dict[str, dict[str, str]] = {
    ACP_BACKEND_CLAUDE: {"notebook_path": "file_path"},
    ACP_BACKEND_MIMOCODE: {"notebook_path": "file_path", "patch_text": "patchText"},
}


def canonical_tool_params(backend: str, params: dict | None) -> dict | None:
    """*params* with each of *backend*'s aliases also present under its canonical name.

    The harness's own key is kept, so the approval and the audit still show what
    the harness received, and *params* itself is never modified (it is the
    caller's trusted cache entry). Nothing is chosen between two spellings, the
    rule ``tool_paths.target_paths`` states for path aliases: a canonical key that
    already holds a different value is given BOTH, as a list. The path walk reads
    every string in that list; the patch gate reads a non-string envelope as
    unverifiable and refuses the call. A backend with no aliases, and params that
    are not a dict, come back as they are.
    """
    aliases = HARNESS_PARAM_ALIASES.get(backend)
    if not aliases or not isinstance(params, dict):
        return params
    out = dict(params)
    for harness_key, canonical in aliases.items():
        if harness_key not in params:
            continue
        value = params[harness_key]
        if canonical not in out:
            out[canonical] = value
        elif out[canonical] != value:
            out[canonical] = [out[canonical], value]
    return out
