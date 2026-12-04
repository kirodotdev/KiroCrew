"""An agent file whose own ``permissions`` block refuses every shell command.

kiro-cli's agent upgrade writes a shell ``deny`` on ``*`` into an agent file when
it cannot convert a ``deniedCommands`` entry. KAS receives the file's deny as
written (``kas_permissions.merge_user_permissions``), so every command is refused,
and the engine names the rule to the model but not the file it sits in. The
session-start line here names the agent and its file
(:func:`shell_refused_notice`), and the ``deniedCommands`` sentences of
``spec_hooks.spec_keys_notice`` stop before saying that a command is not refused
or runs for such a file (:func:`shell_refused_mark`,
:func:`keys_say_shell_refused`).

shortcut: only the file the chat's own agent was read from is looked at. A Bot's
worker, whose rules are layered from its Bot's files, an app's own agent and a
spec that is a link get no line; name the layer's file, or the link's target,
when one of those is reported.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

from kiro_crew.acp.kas_permissions import projection_accepts

#: The field a session-start deny record carries when the agent's own rules
#: refuse every shell command (``kas_agents.spec_keys_without_carrier``).
SHELL_REFUSED_FIELD = "shellRefused"

_RECORD_HEAD = '{"deniedCommand":'


def _covers_every_command(rule: Any) -> bool:
    """Whether *rule* is a shell ``deny`` no command escapes.

    An ``exclude`` lets the commands it names through, so a rule with one is not
    counted. A ``match`` that is absent or empty matches every command, as ``*``
    does.
    """
    if not isinstance(rule, dict) or rule.get("capability") != "shell":
        return False
    if rule.get("effect") != "deny" or rule.get("exclude"):
        return False
    match = rule.get("match")
    return not match or "*" in match


def refusing_rule(permissions: Any) -> dict[str, Any] | None:
    """The first rule of an authored *permissions* block that refuses every shell command.

    ``None`` for a block the projection refuses whole: none of its rules is sent,
    so none of them refuses anything.
    """
    if not isinstance(permissions, dict) or not projection_accepts(permissions):
        return None
    rules = permissions.get("rules")
    if not isinstance(rules, list):
        return None
    covering = [rule for rule in rules if _covers_every_command(rule)]
    # One with ``*`` first: that is the entry a person can replace.
    return next((rule for rule in covering if rule.get("match")), covering[0] if covering else None)


def _names_a_file(path: Path | None) -> bool:
    """Whether *path*, the file the session's spec was read from, is a regular file.

    A link is not named (see the module's shortcut), and neither is a path that
    is gone: one lstat of the path the read took, so it never answers another file.
    """
    if path is None:
        return False
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def shell_refused_notice(agent: str, spec: dict[str, Any], path: Path | None) -> str:
    """The session-start line for a spec whose own rules refuse every shell command, else ``""``.

    *spec* is the spec as read from *path*, the file its read took
    (``kas_agents.load_agent_spec``'s *read_from*), or ``None`` when it was not
    read from one file. The line names that file, so a spec whose file cannot be
    named gets none. The upgrade sentence is added only for a ``*`` in a file
    kiro-cli's upgrade stamped (``kiroUpgrade``).
    """
    rule = refusing_rule(spec.get("permissions"))
    if rule is None or not _names_a_file(path):
        return ""
    if not rule.get("match"):
        return (
            f"ℹ Agent {agent} refuses every shell command. Its file {path} has a shell "
            "deny rule with no match list, which covers every command."
        )
    line = (
        f"ℹ Agent {agent} refuses every shell command. Its file {path} has a shell "
        "deny rule that matches *."
    )
    if "kiroUpgrade" in spec:
        line += (
            " kiro-cli's agent upgrade writes that rule when it cannot convert a "
            "deniedCommands entry. Replace * with the commands to refuse."
        )
    return line


def shell_refused_mark(permissions: Any) -> dict[str, bool]:
    """What a deny record adds when the authored *permissions* refuse every shell command."""
    return {SHELL_REFUSED_FIELD: True} if refusing_rule(permissions) is not None else {}


def keys_say_shell_refused(keys: list[str]) -> bool:
    """Whether a deny record among *keys* says the agent refuses every shell command."""
    return any(
        json.loads(key)["deniedCommand"].get(SHELL_REFUSED_FIELD) is True
        for key in keys
        if key.startswith(_RECORD_HEAD)
    )


__all__ = [
    "SHELL_REFUSED_FIELD",
    "keys_say_shell_refused",
    "refusing_rule",
    "shell_refused_mark",
    "shell_refused_notice",
]
