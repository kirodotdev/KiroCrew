"""Tool declarations of the ``server_request`` domain of ``kirocrew-core``.

The handlers are in :mod:`kiro_crew.mcp_tools.server_request`, which reads every name here as
its own. This module imports none of them (see the package docstring).
"""

from __future__ import annotations

import sys
from typing import Any

#: Which sessions get a refusal rather than a card, said up front so the agent
#: does not try from a turn nobody sees.
_DESCRIPTION = (
    "Ask the user to add, change or remove an MCP server. This is the only way to "
    "change MCP servers: the MCP config files (mcp.json) are not writable by you. "
    "To give the agent you run on a server it lacks, use action 'add' with source "
    "'gateway' for a server this Kiro Crew already runs (its name on the MCP page) "
    "or source 'registry' with its id in an MCP registry; Kiro Crew builds the "
    "entry, and the card lists every agent and open session it reaches. To add a "
    "new server to the MCP page, use action 'add' with source 'custom' and the "
    "server's entry ({command, args?, env?} or {url, headers?}). To change one, use "
    "action 'change' with the server's name and its whole new entry; to remove one, "
    "action 'remove' with its name. With an entry, always set uses_chat_folder: true "
    "if the server reads or writes files in the chat's folder (a filesystem, git or "
    "code tool, or one given '.', a relative path or the project path), false if it "
    "does not; Kiro Crew also checks the entry itself, and a server that uses the "
    "folder keeps one copy per chat. The card shows the change and the user applies "
    "it. To also add it to kiro-cli's own list (~/.kiro/settings/mcp.json, read by "
    "kiro-cli and other Kiro tools), set target 'kiro-cli'. To add it only to this chat's "
    "folder (its .kiro/settings/mcp.json or .mcp.json, which you cannot edit either), set "
    "target 'project'; that is refused when this chat would not load the file. "
    "The card adds no tool approval. "
    "Use this instead of starting a server's program from the shell. Only "
    "the user's dashboard message or the owner's Slack or Discord message can raise "
    "the card: a schedule, subagent, other message or patrol wake is refused with "
    "the reason. "
    "Nothing changes when you call this; the outcome reaches you on your next turn."
)


def _hook_shell(platform: str) -> tuple[str, str]:
    """What a hook command is on *platform*: the sentence for the tool and for its field.

    A hook runs through ``cmd /c`` on Windows and ``sh -c`` elsewhere
    (``hook_runtime.script_hooks``), so a POSIX guard proposed on Windows would fail,
    and deny, on every call it matches.
    """
    if platform == "win32":
        return (
            "command is one command line that cmd.exe runs (this computer runs Windows; "
            'write a guard as powershell -NoProfile -Command "...") that reads the call '
            "as JSON on stdin ",
            "The whole command, one line that cmd.exe runs.",
        )
    return (
        "command is one POSIX shell line or script that reads the call as JSON on stdin ",
        "The whole POSIX shell command or script.",
    )


_HOOK_SHELL, _HOOK_COMMAND_FIELD = _hook_shell(sys.platform)

#: ``propose_hook``: the same card path, for a PreToolUse hook.
_HOOK_DESCRIPTION = (
    "Ask the user to create a PreToolUse hook: a shell command Kiro Crew runs before "
    "a tool call, which stops the call when it exits 2. The agent then reads the first "
    "line the command printed to stderr, so make that line block_message, written out "
    "in full in command: what was stopped, then what to do instead, e.g. 'No pytest -n "
    "here: run pytest in one process.' Use it when a mistake can be caught by a rule on a tool call (a "
    "command, a path, a flag): a hook stops it every time, a lesson only when it is "
    "read. matcher is the tool name the hook runs for, a glob or names joined by '|' "
    "(for shell commands 'execute_bash|shell|run_command'; empty for every tool). "
    + _HOOK_SHELL
    + "({tool_name, tool_input}; a shell call's text is tool_input.command) and exits 0 "
    "to allow or 2 to deny; any other exit also denies, so make it exit 0 on every "
    "call it does not mean to stop. Put the whole logic in command; do not point it "
    "at a script file. The card shows the command in full and offers where it runs: "
    "this bot and its tasks, or the folder of this chat's project; the user ticks "
    "which before pressing Create, and the outcome you get says the scope that was "
    "created. You cannot create, edit or remove hooks any other way. Only "
    "the user's dashboard message or the owner's Slack or Discord message can raise "
    "the card; a task, schedule, subagent or other message is refused with the "
    "reason. Nothing changes when you call this."
)


def schemas() -> list[dict[str, Any]]:
    return [
        {
            "name": "request_server",
            "description": _DESCRIPTION,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "server": {
                        "type": "string",
                        "maxLength": 128,
                        "description": (
                            "The server's name: on this gateway (source 'gateway'), the "
                            "new name (source 'custom'), or the one to change or remove."
                        ),
                    },
                    "action": {
                        "type": "string",
                        "enum": ["add", "change", "remove"],
                        "description": "Default 'add'.",
                    },
                    "source": {
                        "type": "string",
                        "enum": ["gateway", "registry", "custom"],
                        "description": "For action 'add' only.",
                    },
                    "entry": {
                        "type": "object",
                        "description": (
                            "The server's whole entry, for source 'custom' and for "
                            "action 'change': {command, args?, env?} or {url, headers?}."
                        ),
                    },
                    "registry_id": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "The server's id in an MCP registry (source 'registry').",
                    },
                    "uses_chat_folder": {
                        "type": "boolean",
                        "description": (
                            "Required with an entry (source 'custom' or action "
                            "'change'): does the server read or write files in the "
                            "chat's folder?"
                        ),
                    },
                    "target": {
                        "type": "string",
                        "enum": ["crew", "kiro-cli", "project"],
                        "description": (
                            "For action 'add' with source 'custom': 'kiro-cli' also adds "
                            "it to ~/.kiro/settings/mcp.json; 'project' adds it only to "
                            "this chat's folder (.kiro/settings/mcp.json, for a Kiro "
                            "agent with includeMcpJson on). Default 'crew'."
                        ),
                    },
                    "reason": {"type": "string", "maxLength": 500},
                },
                "required": [],
                "additionalProperties": False,
            },
        },
        {
            "name": "propose_hook",
            "description": _HOOK_DESCRIPTION,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "What the hook does, in a few plain words; the card's title. E.g. 'No git writes in the live checkout'.",
                    },
                    "does": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "One plain sentence for a person who will not read the command: the effect they will see, such as what the agent can no longer do, and where. Say it in their words, not as a list of commands or tool names. The card shows it above the command. Not the name again, and not 'runs a check'. E.g. 'Stops the agent from switching or resetting branches in /work/app'.",
                    },
                    "matcher": {
                        "type": "string",
                        "maxLength": 500,
                        "description": "The tool names it runs for; empty for every tool.",
                    },
                    "command": {
                        "type": "string",
                        "maxLength": 2000,
                        "description": _HOOK_COMMAND_FIELD,
                    },
                    "block_message": {
                        "type": "string",
                        "maxLength": 2000,
                        "description": "The one line the agent reads when this hook stops a call: what was stopped, then what to do instead. command must print it to stderr before it exits 2, written out word for word inside double quotes, not built from variables. The card shows it. E.g. 'No git fetch in /work/app: read files with git show instead.'",
                    },
                    "reason": {
                        "type": "string",
                        "maxLength": 500,
                        "description": "Your own account of the mistake this hook stops: one full sentence in the first person, shown on the card as Why. E.g. 'I ran git fetch in the live checkout twice today.'",
                    },
                },
                "required": ["name", "does", "command", "block_message", "reason"],
                "additionalProperties": False,
            },
        },
    ]
