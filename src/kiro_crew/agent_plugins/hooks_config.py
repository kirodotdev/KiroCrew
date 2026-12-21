"""Validate a plugin's ``hooks.json`` (Agent Plugins 1.1.0, §7.3.1).

Kiro Crew runs no plugin hook yet, and a hook may be a plugin's governance or
security control, so a plugin that declares any handler is rejected as a whole
rather than loaded without it. Every problem with the file rejects the plugin
too. That is stricter than the spec's failure boundaries (§7.3.2), which skip
only the bad file, event or handler; it matches how KAS loads the same tree.
Nothing here expands placeholders or starts a process.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from kiro_crew.agent_plugins.manifest import (
    MANIFEST_SCHEMAS,
    SCHEMA_PREFIX,
    VERSION_FOR,
    check_extensions,
)
from kiro_crew.agent_plugins.mcp_config import check_command
from kiro_crew.agent_plugins.model import HookHandler
from kiro_crew.agent_plugins.paths import resolves_within
from kiro_crew.bounded_read import bounded_read
from kiro_crew.user_json import loads_user_json

HOOKS_FILE = "hooks.json"
#: Same bound as ``mcp.json``'s; a real ``hooks.json`` is a few KB.
MAX_HOOKS_BYTES = 256 * 1024
#: The events 1.1.0 defines (§7.3.4-§7.3.8), in the spec's order.
HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
#: Manifest schema identifier -> the matching ``hooks.json`` identifier. 1.0.0
#: defines no hooks, so it has none.
HOOKS_SCHEMA_FOR = {
    schema: f"{SCHEMA_PREFIX}{version}/hooks.schema.json"
    for schema, version in VERSION_FOR.items()
    if schema != MANIFEST_SCHEMAS["1.0.0"]
}
#: The ``reason`` of a plugin whose valid ``hooks.json`` declares handlers.
HOOKS_NOT_RUN_REASON = "the plugin declares hooks, which Kiro Crew does not run yet"
#: The ``reason`` of a plugin whose ``hooks.json`` breaks a rule; each problem is listed.
HOOKS_INVALID_REASON = "hooks.json is not valid"

_HANDLER_FIELDS = frozenset({"command", "args", "extensions"})


class _HandlerError(Exception):
    """One handler is invalid; the message says why."""


@dataclass(frozen=True)
class HooksVerdict:
    """What reading ``hooks.json`` found.

    ``problems`` lists every reason the file rejects the plugin, each with the
    event it is about (``None`` for the whole file). A message about an event
    does not repeat its name: the list shows the event beside it. ``failed`` is true when the
    file could not be read on this host, the split :class:`~.model.Issue` makes.
    """

    handlers: tuple[HookHandler, ...] = ()
    problems: tuple[tuple[str | None, str], ...] = ()
    failed: bool = False


def load_hooks_config(root_real: str, manifest_schema: str) -> HooksVerdict:
    """Read ``hooks.json`` under the resolved plugin root.

    A missing file is no hooks and no problem. Anything named ``hooks.json`` in a
    1.0.0 plugin is a problem: 1.0.0 has no hooks, so a client that ignored the
    file would drop a hook its author may rely on.
    """
    path = os.path.join(root_real, HOOKS_FILE)
    if not os.path.lexists(path):
        return HooksVerdict()
    expected = HOOKS_SCHEMA_FOR.get(manifest_schema)
    if expected is None:
        version = VERSION_FOR[manifest_schema]
        return _rejected(f"hooks.json needs Agent Plugins 1.1.0, but plugin.json targets {version}")
    resolved = resolves_within(path, root_real)
    if resolved is None:
        return _rejected("hooks.json points outside the plugin folder")
    if not os.path.isfile(resolved):
        return _rejected("hooks.json is not a regular file")
    try:
        if os.path.getsize(resolved) > MAX_HOOKS_BYTES:
            return _rejected("hooks.json is too large")
        # The size above is only a hint: a file can report 0 or grow after the
        # check, so the read itself is bounded too.
        with open(resolved, "rb") as fh:
            raw = bounded_read(fh, MAX_HOOKS_BYTES + 1)
        if len(raw) > MAX_HOOKS_BYTES:
            return _rejected("hooks.json is too large")
        text = raw.decode("utf-8")
    except OSError as exc:
        return _rejected(f"hooks.json could not be read: {exc.__class__.__name__}", failed=True)
    except UnicodeDecodeError:
        return _rejected("hooks.json is not UTF-8 text")
    try:
        data = loads_user_json(text)
    except (ValueError, RecursionError):
        # RecursionError: nesting deeper than the parser's stack, well under the size cap.
        return _rejected("hooks.json is not valid JSON")
    return parse_hooks_config(data, root_real, expected)


def parse_hooks_config(data: Any, root_real: str, expected_schema: str) -> HooksVerdict:
    """Validate an already-parsed ``hooks.json`` object."""
    if not isinstance(data, dict):
        return _rejected("hooks.json must hold a JSON object")
    extra = sorted(set(data) - {"$schema", "hooks"})
    if extra:
        return _rejected(f"hooks.json has an unknown field ({extra[0]})")
    schema = data.get("$schema")
    if not isinstance(schema, str) or not schema:
        return _rejected("hooks.json is missing $schema")
    if schema != expected_schema:
        return _rejected("hooks.json targets a different version than plugin.json")
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return _rejected("hooks.json is missing the hooks object")

    handlers: list[HookHandler] = []
    problems: list[tuple[str | None, str]] = []
    for event, entries in hooks.items():
        if event not in HOOK_EVENTS:
            problems.append((event, "is not an Agent Plugins hook event"))
            continue
        if not isinstance(entries, list) or not entries:
            problems.append((event, "must be a nonempty list of handlers"))
            continue
        for index, entry in enumerate(entries):
            try:
                handlers.append(_parse_handler(event, index, entry, root_real))
            except _HandlerError as exc:
                problems.append((event, f"handler {index + 1}: {exc}"))
    return HooksVerdict(handlers=tuple(handlers), problems=tuple(problems))


def _parse_handler(event: str, index: int, entry: Any, root_real: str) -> HookHandler:
    if not isinstance(entry, dict):
        raise _HandlerError("the handler is not an object")
    extra = sorted(set(entry) - _HANDLER_FIELDS)
    if extra:
        raise _HandlerError(f"unknown field {extra[0]!r}")
    command = entry.get("command")
    if not isinstance(command, str) or not command:
        raise _HandlerError("command is missing")
    check_command(command, root_real, _HandlerError)
    if "args" in entry:
        args = entry["args"]
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise _HandlerError("args must be a list of strings")
    else:
        args = []
    extensions = (
        check_extensions(entry["extensions"], _HandlerError) if "extensions" in entry else {}
    )
    return HookHandler(
        event=event, index=index, command=command, args=tuple(args), extensions=extensions
    )


def _rejected(reason: str, *, failed: bool = False) -> HooksVerdict:
    return HooksVerdict(problems=((None, reason),), failed=failed)
