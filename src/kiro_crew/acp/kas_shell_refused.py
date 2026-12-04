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
import logging
from pathlib import Path
from typing import Any

from kiro_crew.acp.kas_permissions import projection_accepts

logger = logging.getLogger(__name__)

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


def _spec_file(agent: str, spec_dir: Path, rule: dict[str, Any]) -> Path | None:
    """The file in *spec_dir* that holds *rule* for a session of *agent*, or ``None``.

    The spec was read before this lookup, and the lookup skips a linked spec the
    reader follows, so it can answer another file of that name. The file it
    answers is therefore named only when its document is the one the session's
    reader returns for *agent* and its own block holds *rule*: a different
    document is never named, whatever rules it carries. A spec that cannot be
    named gets no line.
    """
    # Call-time: the agent package imports the config loader, which sits above
    # this module, and ``kas_agents`` imports this module.
    from kiro_crew.acp.kas_agents import load_agent_spec
    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.agent_discovery import read_agent_spec_strict

    try:
        path = session_agent_spec_path(agent, agents_dir=spec_dir)
        if path is None:
            return None
        held = read_agent_spec_strict(path, operation="kas_shell_refused_notice", source="unknown")
        if held != load_agent_spec(spec_dir, agent):
            return None
    except Exception:  # noqa: BLE001 - a file that cannot be named gets no line
        logger.debug("no agent file to name for %r in %s", agent, spec_dir, exc_info=True)
        return None
    block = held.get("permissions") if isinstance(held, dict) else None
    rules = block.get("rules") if isinstance(block, dict) else None
    return path if isinstance(rules, list) and rule in rules else None


def shell_refused_notice(agent: str, spec: dict[str, Any], spec_dir: Path) -> str:
    """The session-start line for a spec whose own rules refuse every shell command, else ``""``.

    *spec* is the spec as read from *spec_dir*. The line names the file a person
    can open, so a spec whose file cannot be named gets none. The upgrade
    sentence is added only for a ``*`` in a file kiro-cli's upgrade stamped
    (``kiroUpgrade``).
    """
    rule = refusing_rule(spec.get("permissions"))
    if rule is None:
        return ""
    path = _spec_file(agent, spec_dir, rule)
    if path is None:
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
