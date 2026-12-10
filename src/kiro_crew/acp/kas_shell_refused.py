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

Three more surfaces get their own line. A spec read through a link names the
link and the file it points to. An enabled app's own copy of an agent names the
app and its registered file. A Bot's worker
(:func:`worker_shell_refused_notice`) names the Bot's own file when the rule sits
there, and says the Bot's next task uses a change, since a Bot has one chat.

shortcut: a worker whose rule comes from a layer other than its Bot's own file
gets no line; name that layer when one is reported.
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


def _is_regular_file(path: Path) -> bool:
    """One lstat of *path*: a regular file, not a link and not gone."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _link_target(path: Path) -> Path | None:
    """The regular file the link *path* points to, or ``None``.

    ``None`` when *path* is not a link, or its target is gone or is not a regular
    file, so the line never answers another file.
    """
    try:
        if not stat.S_ISLNK(path.lstat().st_mode):
            return None
        target = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return target if _is_regular_file(target) else None


def _step(rule: dict[str, Any], then: str) -> str:
    """The line's second sentence: what to change in the rule, then *then*."""
    if rule.get("match"):
        return f"Replace * there with the commands to refuse, {then}."
    return f"Add the commands to refuse to that rule, {then}."


def _what(rule: dict[str, Any]) -> str:
    return "matches *" if rule.get("match") else "has no match list"


def _app_file(agent: str, path: Path | None) -> tuple[str, Path] | None:
    """``(the app's name, its registered file)`` when the spec read is an enabled
    app's own copy of *agent*, else ``None``.

    *path* is the file the read took, or ``None`` for a session bound to the app's
    registered spec. A person's own file of the same agent name is not the app's,
    so it keeps the plain line. Asked only once a refusing rule was found, so an
    ordinary start walks no app.

    shortcut: a bound session is named after the first enabled app that declares
    *agent*; two apps declaring one agent name could name the other app. Read the
    binding's own app when that is reported.
    """
    from kiro_crew.apps.agent_launch import registered_spec_path
    from kiro_crew.apps.manager import owning_app_for_agent

    owner = owning_app_for_agent(agent)
    if owner is None or not owner.enabled:
        return None
    registered = registered_spec_path(owner.app, agent)
    if path is not None and path.name != registered.name:
        return None
    return (owner.label or owner.app), (path if path is not None else registered)


def _app_line(agent: str, app: str, path: Path, rule: dict[str, Any]) -> str:
    return (
        f"ℹ Agent {agent} from the app {app} refuses every shell command: the shell "
        f"deny rule in {path} {_what(rule)}. " + _step(rule, "then start a new chat")
    )


def shell_refused_notice(agent: str, spec: dict[str, Any], path: Path | None) -> str:
    """The session-start line for a spec whose own rules refuse every shell command, else ``""``.

    *spec* is the spec as read from *path*, the file its read took
    (``kas_agents.load_agent_spec``'s *read_from*), or ``None`` when it was not
    read from one file (an app's registered spec a session is bound to). An
    enabled app's own copy of the agent gets a line that names the app and its
    registered file (:func:`_app_file`). A link names the link and the regular
    file it points to. Otherwise
    the line names the file, so a spec whose file cannot be named gets none. For a
    plain file, the upgrade sentence is added only for a ``*`` in a file kiro-cli's
    upgrade stamped (``kiroUpgrade``).
    """
    rule = refusing_rule(spec.get("permissions"))
    if rule is None:
        return ""
    app = _app_file(agent, path)
    if app is not None:
        # Registration keeps a person's edit to the app's file across refreshes
        # (``bridges_agents._preserve_user_agent_edits``), so the step holds there too.
        return _app_line(agent, app[0], app[1], rule)
    if path is None:
        return ""
    if not _is_regular_file(path):
        target = _link_target(path)
        if target is None:
            return ""
        return (
            f"ℹ Agent {agent} refuses every shell command: the shell deny rule in "
            f"{target}, linked from {path}, {_what(rule)}. " + _step(rule, "then start a new chat")
        )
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


def _bot_file(session_key: str) -> tuple[str, str] | None:
    """``(the Bot's id, its own file's agent name)`` for the worker session
    *session_key*, or ``None``.

    Read from the session's execution record, as the worker merge reads it
    (``mate_worker.worker_session_spec``). Any read that fails names nothing.
    """
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.mate_worker import _worker_scope_key, mate_file_for_member

    try:
        execution = read_session_execution(_worker_scope_key(session_key))
        member_id = getattr(execution, "member_id", None) if execution is not None else None
        name = mate_file_for_member(member_id) if member_id else ""
    except Exception:  # noqa: BLE001 - an informational line never fails a start
        return None
    if not name:
        return None
    return str(member_id), name


def worker_shell_refused_notice(spec: dict[str, Any], session_key: str) -> str:
    """The session-start line for a Bot's worker whose merged *spec* refuses every
    shell command, else ``""``.

    The line names the Bot's own file only when that file holds the rule itself;
    a rule from anywhere else in the merge names no file, so it gets no line.
    """
    if refusing_rule(spec.get("permissions")) is None:
        return ""
    found = _bot_file(session_key)
    if found is None:
        return ""
    bot, name = found
    from kiro_crew.acp.kas_agents import load_agent_spec
    from kiro_crew.config import paths as paths_mod

    read_from: list[Path] = []
    try:
        # The read the worker merge makes, so the file named is the one it used.
        own = load_agent_spec(paths_mod.mate_agents_dir(), name, read_from=read_from)
    except Exception:  # noqa: BLE001 - an informational line never fails a start
        return ""
    path = read_from[0] if read_from else None
    if path is None or not _is_regular_file(path):
        return ""
    rule = refusing_rule(own.get("permissions")) if isinstance(own, dict) else None
    if rule is None:
        return ""
    return (
        f"ℹ The worker of bot {bot} refuses every shell command: the shell deny rule "
        f"in {path} {_what(rule)}. " + _step(rule, "and the bot's next task uses the change")
    )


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
    "worker_shell_refused_notice",
]
