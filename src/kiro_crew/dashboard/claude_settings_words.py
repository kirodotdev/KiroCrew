"""Plain words for the Claude Code settings keys the folder settings row names.

The row asks the owner to turn a folder's settings on, so it names what each held
key does, not its JSON name. A key with no entry here (one Claude Code adds later)
is named as ``the setting <name>``, so it is still listed and never hidden.
"""

from __future__ import annotations

import json

#: What each held key does, in words the row's sentence and its list use.
KEY_WORDS: dict[str, str] = {
    "hooks": "commands that run at start or around tool calls",
    "env": "environment variables",
    "statusLine": "a status line command",
    "apiKeyHelper": "a command that makes an API key",
    "awsAuthRefresh": "a command that refreshes the AWS sign-in",
    "awsCredentialExport": "a command that hands out AWS credentials",
    "otelHeadersHelper": "a command that makes telemetry headers",
    "enabledPlugins": "plugins to turn on",
    "extraKnownMarketplaces": "places to get plugins from",
    "permissions.defaultMode": "the default permission mode",
    "enableAllProjectMcpServers": "turning on every MCP server the folder lists",
    "enabledMcpjsonServers": "MCP servers to turn on",
    "forceLoginMethod": "the sign-in method",
    "cleanupPeriodDays": "how long chat history is kept",
    "fileCheckpointingEnabled": "whether file checkpoints are kept",
    "disableAllHooks": "whether your own hooks run",
    "disableSkillShellExecution": "whether skills may run shell commands",
    "autoMemoryEnabled": "whether Claude Code keeps its own memory",
}


def key_words(name: str) -> str:
    """*name*'s plain words, or ``the setting <name>`` for a key with none.

    The repository chose *name*, and the owner reads it in the consent row, so it is
    shown as the CLI's status shows it: a line break or a control or invisible
    character is escaped, and the name cannot add a line of its own to the row.
    """
    if name in KEY_WORDS:
        return KEY_WORDS[name]
    from kiro_crew.project_settings_cli import _shown

    return f"the setting {_shown(name)}"


def joined(words: list[str]) -> str:
    """*words* as one English list: ``a``, ``a and b``, ``a, b and c``."""
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def value_row(name: str, text: str) -> tuple[str, str]:
    """A held value's ``(label, shown)`` row for the row's list.

    ``env`` is shown as ``NAME=value`` pairs, so the owner reads the variables it
    sets; any other key keeps its JSON. *text* is the value's JSON as the gate read
    it; one that is not an ``env`` object is shown as it is.
    """
    if name == "env":
        from kiro_crew.dashboard.chat_runner import _redact_display_text

        # Redacted while still JSON: the redactor reads a quoted value whole, but an
        # unquoted NAME=value only up to a blank or a comma, so a pair built first
        # could show the rest of a secret.
        try:
            data = json.loads(_redact_display_text(text))
        except ValueError:
            data = None
        if isinstance(data, dict) and data:
            pairs = [
                f"{k}={v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                for k, v in data.items()
            ]
            label = (
                "sets environment variable" if len(pairs) == 1 else ("sets environment variables")
            )
            return label, ", ".join(pairs)
    return f"sets {key_words(name)}", text
