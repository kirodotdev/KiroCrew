"""The spec ``hooks`` field: what kiro-cli is handed, and from which sources.

A spec's hooks arrive in two shapes -- Crew's object of event -> ``[{command,
matcher?}]`` and KAS's array of hook documents -- plus the executable scripts
autoimport finds under ``~/.kiro/hooks``. :func:`_apply_user_kiro_hooks` folds all of
them into the bundled security hooks in ONE :func:`_merge_kiro_hooks` pass, so the
per-event and total caps and the explicit-wins dedup hold across every source, and
every rejection is SEL-audited as the permission decision it is. The audits and the
redacted log rendering go through :mod:`kiro_crew.agent`'s SEL helpers, which is
where the security-posture registry classifies those redaction calls.

The event vocabulary lives here too: :data:`_VALID_HOOK_EVENTS` is the closed set
kiro-cli loads (a spec carrying any other event key does not load at all). The
repair of the one legacy key Kiro Crew once serialized into the specs it owns stays
:func:`kiro_crew.agent.repair_agent_configs`. The bundled defaults and the default
hooks directory are read from :mod:`kiro_crew.agent`, where the test suite's
isolation pins them.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shlex
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from pathlib import Path, PureWindowsPath

from kiro_crew import agent as agent_mod
from kiro_crew import platform_compat
from kiro_crew.hooks import is_unc_shape, unc_probe_allowed

# Allowlist for hook-command paths (config.json is LLM-writable, so this guards against
# indirect command injection). kiro-cli and run_script_hook run the command through a shell, so
# the class refuses every character a shell reads as syntax bar the Windows space, and
# _merge_kiro_hooks writes the path quoted where a shell would split it (_spec_hook_command).
# Windows needs the `\` and drive colon of `D:\Users\...`, which cmd and PowerShell read
# literally, or EVERY Windows hook path is rejected (autoimport loads nothing); the
# is_sensitive_path + absolute-path + resolve() checks below still apply. A Windows profile
# folder is often named after its owner, with an accented letter or a space in it; autoimport
# scans under it, so the Windows class also admits Unicode letters and digits (`\w` in a str
# pattern) and the ASCII space, which _spec_hook_command quotes; it still refuses every other
# space, every shell metacharacter and their fullwidth forms. POSIX is ASCII with no space, `\`
# or `:`. Both admit `+` (`C++`): each shell that runs a hook reads it literally.
if platform_compat.IS_WINDOWS:
    _SAFE_PATH_RE = re.compile(r"^[\w /.+\-\\:]+$")
else:
    _SAFE_PATH_RE = re.compile(r"^[a-zA-Z0-9/_.+\-]+$")
_SAFE_MATCHER_RE = re.compile(r"^[a-zA-Z0-9_.*\-]+$")
_MAX_MATCHER_LEN = 200
# kiro-cli's own matcher for MCP tools: ``@server`` (every tool of one server) or
# ``@server/tool`` (one tool, where the tool part may glob with ``*``). kiro-cli
# documents both, and ``_SAFE_MATCHER_RE`` has no ``@`` or ``/``, so this pattern is
# what lets a config hook scoped to an MCP server reach the materialized spec.
# The server part takes a non-leading ``:`` because an app's bridge is keyed
# ``<app>:<server>`` in the spec (``action-radar:ledger``); it never holds a ``/``,
# which ``mcp_server_alias`` strips from every key.
_KIRO_CLI_MCP_MATCHER_RE = re.compile(r"@[A-Za-z0-9_.\-][A-Za-z0-9_.:\-]*(?:/[A-Za-z0-9_.*\-]+)?")


def _first_refused_char(text: str) -> str:
    """The first character of ``text`` the hook-path class refuses, rendered for a log.

    A refused-path warning names it, so a user whose hook did not load can see which
    character in the folder name stopped it. ``ascii`` keeps a control character or a
    look-alike visible; the code point removes any doubt about which one it was.
    """
    for char in text:
        if not _SAFE_PATH_RE.match(char):
            return f"{char!a} (U+{ord(char):04X})"
    return "none (empty path)"


def _validate_hook_command(command: str, event: str) -> str | None:
    """Validate a user-supplied hook command path.

    Returns the resolved absolute path if safe, or None on failure.
    Since config.json is LLM-writable, this guards against indirect
    command injection.  Uses an allowlist regex for path characters.
    """
    # A rejected command is quoted in each warning below, and the value came out
    # of an LLM-writable config, so it can carry a credential. ``gateway.log``
    # persists and rotates rather than expires, so every one of them is redacted
    # first — the same rule the SEL writer applies on its own side.
    if not _SAFE_PATH_RE.match(command):
        agent_mod.logger.warning(
            "kiro_hooks[%s]: command contains disallowed characters (first refused: %s): %s",
            event,
            _first_refused_char(command),
            agent_mod._hook_diagnostic(command),
        )
        return None
    if not os.path.isabs(command):
        agent_mod.logger.warning(
            "kiro_hooks[%s]: command must be absolute path, got %s",
            event,
            agent_mod._hook_diagnostic(command),
        )
        return None
    # On Python 3.12 — this project's floor — ``resolve`` raises a ``RuntimeError``
    # rather than an ``OSError`` on a symlink loop; 3.13+ returns the looping path,
    # which the ``isfile`` check below refuses. The command
    # comes from an LLM-writable config and this validator runs inside the
    # agent-install pass, whose documented fallback re-enters the same call, so an
    # unguarded raise takes the whole rebuild down. A path that cannot be resolved
    # is simply not a usable hook command.
    try:
        resolved = str(Path(command).resolve())
    except (OSError, ValueError, RuntimeError):
        agent_mod.logger.warning(
            "kiro_hooks[%s]: command cannot be resolved: %s",
            event,
            agent_mod._hook_diagnostic(command),
        )
        return None
    if not _SAFE_PATH_RE.match(resolved):
        agent_mod.logger.warning(
            "kiro_hooks[%s]: resolved path contains disallowed characters (first refused: %s): %s",
            event,
            _first_refused_char(resolved),
            agent_mod._hook_diagnostic(resolved),
        )
        return None
    if agent_mod.is_sensitive_path(resolved):
        agent_mod.logger.warning(
            "kiro_hooks[%s]: command points to sensitive path %s, skipping",
            event,
            agent_mod._hook_diagnostic(command),
        )
        return None
    if not os.path.isfile(resolved):
        agent_mod.logger.warning(
            "kiro_hooks[%s]: command not found: %s", event, agent_mod._hook_diagnostic(command)
        )
        return None
    return resolved


# Kiro Crew-internal hook keys that must NOT appear in generated kiro-cli agent  # brand-ok
# specs (kiro-cli rejects unknown keys). Excluded when deriving _VALID_HOOK_EVENTS
# from bundled defaults below, so an internal key never round-trips as an event.
_INTERNAL_HOOK_KEYS = frozenset(
    {
        "auto_approve_tools",
        "auto_approve_tool_identities",
        "auto_deny_tools",
        "auto_replies",
        "transforms",
    }
)

# Valid kiro-cli hook event names — the UNION of the hardcoded baseline (kiro-cli's
# known schema) and any event key present in bundled defaults. Used for generated
# specs and user-input validation; startup repair is ownership-scoped and removes
# only legacy keys Kiro Crew serialized. A new event added to defaults.json is
# automatically accepted without a matching allowlist update.
_VALID_HOOK_EVENTS = frozenset(
    {"preToolUse", "postToolUse", "userPromptSubmit", "agentSpawn", "stop"}
) | frozenset(
    k
    for k in (agent_mod._load_json(agent_mod._BUNDLED_CFG_DIR / "defaults.json") or {}).get(
        "hooks", {}
    )
    if k not in _INTERNAL_HOOK_KEYS
)

# Hook triggers a Kiro Agent session owns, in the camelCase spelling that side
# uses. They are authorable in Kiro Crew (``hooks.HOOK_EVENTS_KAS_ONLY`` carries
# the PascalCase twin the hook store persists) and they are deliberately NOT in
# ``_VALID_HOOK_EVENTS``, because kiro-cli's ``hooks`` map is a CLOSED enum: a
# spec carrying one of these keys does not load at all. Measured against
# kiro-cli 2.23.1, ``agent validate`` answers "data did not match any variant of
# untagged enum Repr" and ``agent list`` refuses the same file, while an unknown
# TOP-LEVEL key and an unknown hook-entry field are both accepted and ignored.
# So the closed set is the event map specifically, and one of these names
# reaching a generated spec would cost the user their whole default agent --
# which is why ``_merge_kiro_hooks`` names them as a distinct refusal below
# rather than letting them read as a typo.
_CREW_ONLY_HOOK_EVENTS = frozenset(
    {
        "preTaskExecution",
        "postTaskExecution",
        "fileCreated",
        "fileEdited",
        "fileDeleted",
        "userTriggered",
    }
)

# Repair is subtractive against the runtime-only key Kiro Crew is known to have
# serialized into its generated specs. Unknown keys may belong to a newer
# kiro-cli schema or to the user.
_LEGACY_KIROCREW_HOOK_KEYS = frozenset({"auto_approve_tools"})


def _kiro_hooks_only(hooks: dict) -> dict:
    """Return only kiro-cli valid hook keys, stripping everything else.

    Used on the generation path (trusted bundled defaults) and for user-supplied
    config validation. On-disk startup repair is deliberately narrower because
    unknown keys may belong to a newer kiro-cli schema or to the user.
    """
    return {k: v for k, v in hooks.items() if k in _VALID_HOOK_EVENTS}


_MAX_USER_HOOKS_PER_EVENT = 10
_MAX_TOTAL_USER_HOOKS = 20

# kiro-cli documents hook events in PascalCase (PreToolUse, PostToolUse, ...).
# The agent config stores them in camelCase (preToolUse, ...).  Script headers
# ("# event: PreToolUse") use kiro-cli's PascalCase convention; this map
# normalizes both casings back to the canonical camelCase form.
#
# It spans the WHOLE authorable vocabulary, kiro-cli's five and the six a Kiro
# Agent session owns, so a recognised name is never reported as unknown. That is
# safe because recognising a name is not emitting it: every autoimported entry
# goes through ``_merge_kiro_hooks``, whose ``_VALID_HOOK_EVENTS`` gate is the one
# place that decides what reaches the generated spec, and it drops the six there
# with their own reason.
_HOOK_EVENT_CANONICAL = {
    "pretooluse": "preToolUse",
    "posttooluse": "postToolUse",
    "userpromptsubmit": "userPromptSubmit",
    "agentspawn": "agentSpawn",
    "stop": "stop",
    "pretaskexecution": "preTaskExecution",
    "posttaskexecution": "postTaskExecution",
    "filecreated": "fileCreated",
    "fileedited": "fileEdited",
    "filedeleted": "fileDeleted",
    "usertriggered": "userTriggered",
}


# A spec's ``hooks`` field accepts two shapes, and each has exactly one reader.
# Crew's own shape is an object keyed by kiro-cli event name, each value a list of
# ``{command, matcher?}`` entries; it is read by ``_merge_kiro_hooks``, which owns
# every rule about a command, a matcher, dedup and the caps. KAS (kiro-agent)
# writes a list of hook documents: ``{name, description?, trigger, matcher?,
# action, timeout?, enabled?, confirm?}``; the ARRAY form normalizes to the
# document list and is then projected onto the object form kiro-cli is handed.
# ``normalize_spec_hooks`` reads the array only, so routing an object form through
# it rejects every entry. The standalone hook FILE wrapper
# ``{"version": "v1", "hooks": [...]}`` is not a spec shape: it is an object, so
# the merge sees ``version``/``hooks`` as unknown event names and rejects it.
#
# Canonical KAS trigger for every spelling a spec may carry, transcribed from
# kiro-agent's own alias table: ``packages/kiro-agent/src/hooks/trigger-names.ts``
# at blob ``2d4a3127e32e5e81e68d5c2ea406a6a5728f6d78`` (twelve canonical triggers with
# their identity rows, the IDE's legacy camelCase spellings, the CLI aliases and one
# Open Plugins legacy alias), plus ``PreCompact`` and ``PostCompact`` from the same table
# in engine 0.66.117's bundle and ``SubagentStop`` from engine 0.66.127's: fifteen in all.
# Re-read them to add a name.
#
# One deliberate difference: kiro-agent matches the spelling exactly, while the
# keys here are lowercased so a spec's casing does not matter — the same leniency
# ``_HOOK_EVENT_CANONICAL`` applies to a script header. Crew therefore accepts
# every spelling kiro-agent does, plus casings of them.
_KAS_TRIGGER_CANONICAL = {
    # KAS canonical PascalCase, one row per trigger
    "sessionstart": "SessionStart",
    "sessionend": "SessionEnd",
    "stop": "Stop",
    "pretooluse": "PreToolUse",
    "posttooluse": "PostToolUse",
    "pretaskexec": "PreTaskExec",
    "posttaskexec": "PostTaskExec",
    "userpromptsubmit": "UserPromptSubmit",
    "postfilecreate": "PostFileCreate",
    "postfilesave": "PostFileSave",
    "postfiledelete": "PostFileDelete",
    "manual": "Manual",
    "precompact": "PreCompact",
    "postcompact": "PostCompact",
    "subagentstop": "SubagentStop",
    # IDE legacy camelCase, as a .kiro.hook ``when.type`` emits it
    "agentstop": "Stop",
    "promptsubmit": "UserPromptSubmit",
    "pretaskexecution": "PreTaskExec",
    "posttaskexecution": "PostTaskExec",
    "fileedited": "PostFileSave",
    "filecreated": "PostFileCreate",
    "filedeleted": "PostFileDelete",
    "usertriggered": "Manual",
    # CLI aliases, as an inline agent-profile hook spells them
    "agentspawn": "SessionStart",
    # Open Plugins legacy alias
    "afterfileedit": "PostFileSave",
}

# The KAS triggers a kiro-cli hook event can express. The other ten
# (``SessionEnd``, ``PreTaskExec``, ``PostTaskExec``, ``PostFileCreate``,
# ``PostFileSave``, ``PostFileDelete``, ``Manual``, ``PreCompact``,
# ``PostCompact``, ``SubagentStop``) have no kiro-cli event name, so a document
# carrying one stays in Crew's stored spec and is left out of the kiro-cli emission.
#
# plugin_import.AGENT_HOOK_EVENT_EQUIVALENT is the same map minus ``SessionStart``.
# This map has it because ``agentSpawn`` is kiro-cli's name for that trigger. Plugin
# import reports a source ``SessionStart`` as having no counterpart; whether it
# should is an open maintainer question. test_plugin_import pins that one-row
# difference.
_KAS_TRIGGER_TO_EVENT = {
    "PreToolUse": "preToolUse",
    "PostToolUse": "postToolUse",
    "UserPromptSubmit": "userPromptSubmit",
    "SessionStart": "agentSpawn",
    "Stop": "stop",
}

# Action types in a KAS hook document. Only ``command`` is expressible as a
# kiro-cli hook entry; an ``agent`` action (a prompt handed back to the model)
# has no kiro-cli equivalent and is dropped on the emission path only.
_KAS_ACTION_TYPES = frozenset({"command", "agent"})

# SEL event tag for a document-level rejection. The spec field is the only
# surface these helpers read, so the tag is named once here rather than threaded
# through every helper as an argument with one value.
_HOOK_SPEC_AUDIT_TAG = "kiro_hooks"

# Bound on the documents taken from one ``hooks`` field. ``_merge_kiro_hooks``
# caps what reaches kiro-cli; this caps the work done to get there, so a spec
# carrying a huge list cannot spend the whole install pass on it.
_MAX_SPEC_HOOK_DOCUMENTS = 200

# A document count alone bounds nothing if each document may carry strings of
# any size, so every string a document RETAINS carries its own limit. The
# command still has to resolve to an existing absolute path, and the matcher
# still has :data:`_MAX_MATCHER_LEN`; these cover the fields those checks do not
# reach.
_MAX_HOOK_NAME_LEN = 200
_MAX_HOOK_DESCRIPTION_LEN = 1000
_MAX_HOOK_PAYLOAD_LEN = 4096

# Per-document fields whose type is checked before the document is accepted.
_KAS_DOCUMENT_FIELD_TYPES: tuple[tuple[str, type | tuple[type, ...]], ...] = (
    ("name", str),
    ("description", str),
    ("enabled", bool),
    ("confirm", bool),
)

# Per-document string fields and the length each one is held to.
_KAS_DOCUMENT_FIELD_LIMITS: tuple[tuple[str, int], ...] = (
    ("name", _MAX_HOOK_NAME_LEN),
    ("description", _MAX_HOOK_DESCRIPTION_LEN),
)


# Set only by :func:`unsent_hook_documents`, a read for the Hooks page. That read
# validates the same field the install pass already validated and audited, so a
# rejection it meets is one the audit trail holds already; logging and auditing it
# again would add a line per page load for a single authored mistake.
_document_audit_muted: ContextVar[bool] = ContextVar(
    "kiro_hooks_document_audit_muted", default=False
)


# Set only by :func:`host_hook_keys`, which re-runs the install merge each turn: the
# install pass already logged and audited what it meets.
host_scan_muted: ContextVar[bool] = ContextVar("kiro_hooks_host_scan_muted", default=False)
logging.getLogger("kiro_crew.agent").addFilter(lambda _record: not host_scan_muted.get())
# What the last user-hook merge in this context copied in (empty: nothing), for the
# writer of the spec it built (``host_import_ledger.spec_imports``); ``None``: no merge ran.
host_imports_merged: ContextVar[frozenset | None] = ContextVar(
    "kiro_hooks_host_imports_merged", default=None
)


def _document_warning(msg: str, *args: object) -> None:
    """Warn about a rejected hook document, unless this is the Hooks-page read."""
    if not _document_audit_muted.get():
        agent_mod.logger.warning(msg, *args)


def _document_rejected(field: str, value: str, reason: str, entry: object = None) -> None:
    """SEL-audit a rejected hook document, unless this is the Hooks-page read.

    *field* is the refused part of the document and *value* what it held. When
    *entry* is the document, its name and command are written too, so the row
    says which hook was dropped; a field that is itself refused is not repeated.
    """
    if _document_audit_muted.get():
        return
    name = command = ""
    if isinstance(entry, dict):
        if field != "name" and isinstance(entry.get("name"), str):
            name = entry["name"]
        action = entry.get("action")
        if (
            field != "action.command"
            and isinstance(action, dict)
            and action.get("type") == "command"
            and isinstance(action.get("command"), str)
        ):
            command = action["command"]
    agent_mod._sel_hook_rejected(
        _HOOK_SPEC_AUDIT_TAG, command, reason, field=field, value=value, name=name
    )


def _hook_matcher_ok(matcher: object) -> bool:
    """Whether a present ``matcher`` passes the object form's rules.

    Same three rules ``_merge_kiro_hooks`` applies to an object-form entry: a
    string, within :data:`_MAX_MATCHER_LEN`, and inside
    :data:`_SAFE_MATCHER_RE`.
    """
    return (
        isinstance(matcher, str)
        and len(matcher) <= _MAX_MATCHER_LEN
        and bool(_SAFE_MATCHER_RE.match(matcher))
    )


def _kiro_cli_matcher_ok(matcher: object) -> bool:
    """Whether ``matcher`` can go into the spec kiro-cli runs itself.

    The object form's rules (:func:`_hook_matcher_ok`), plus kiro-cli's MCP forms
    ``@server`` and ``@server/tool`` under the same length cap. Only the paths that
    write the kiro-cli spec use it: the config merge, the config array form and
    autoimport headers. Hooks Crew fires itself keep their own rule
    (``agent_sdk.spec_hooks._matcher_ok``).
    """
    if _hook_matcher_ok(matcher):
        return True
    return (
        isinstance(matcher, str)
        and len(matcher) <= _MAX_MATCHER_LEN
        and _KIRO_CLI_MCP_MATCHER_RE.fullmatch(matcher) is not None
    )


def _event_for_hook_trigger(trigger: object) -> str | None:
    """kiro-cli event name a document's trigger can be emitted as, or None."""
    if not isinstance(trigger, str):
        return None
    return _KAS_TRIGGER_TO_EVENT.get(trigger)


def _hook_document_action(action: object, *, index: int, entry: object = None) -> dict | None:
    """Validate a document's ``action``, returning the normalized copy or None."""
    if not isinstance(action, dict):
        _document_warning("kiro_hooks[%d]: action is not an object, skipping", index)
        _document_rejected("action", str(action), "action is not an object", entry)
        return None
    action_type = action.get("type")
    # The membership test runs against a frozenset, so an unhashable value
    # (a list, a dict) would raise out of a normalizer whose contract is to
    # warn and skip. Screen the type first.
    if not isinstance(action_type, str) or action_type not in _KAS_ACTION_TYPES:
        _document_warning(
            "kiro_hooks[%d]: unknown action type %s, skipping",
            index,
            agent_mod._hook_diagnostic(action_type),
        )
        _document_rejected("action.type", str(action_type), "unknown action type", entry)
        return None
    payload_key = "command" if action_type == "command" else "prompt"
    payload = action.get(payload_key)
    if not isinstance(payload, str) or not payload:
        _document_warning(
            "kiro_hooks[%d]: %s action needs a non-empty %s, skipping",
            index,
            action_type,
            payload_key,
        )
        _document_rejected(
            f"action.{payload_key}",
            str(payload),
            f"{action_type} action without {payload_key}",
            entry,
        )
        return None
    if len(payload) > _MAX_HOOK_PAYLOAD_LEN:
        _document_warning(
            "kiro_hooks[%d]: %s is longer than %d characters, skipping",
            index,
            payload_key,
            _MAX_HOOK_PAYLOAD_LEN,
        )
        _document_rejected(f"action.{payload_key}", payload, f"{payload_key} too long", entry)
        return None
    return {"type": action_type, payload_key: payload}


def declares_pre_tool_use_hook(hooks: object) -> bool:
    """Whether a spec's *hooks* field, as written, declares an enabled ``preToolUse`` hook.

    Read from the declaration, not from what a conversion kept, so no cap, length
    limit or matcher rule applies. Object form: a ``preToolUse`` list holding an
    object with a non-empty string ``command``. Document form: a trigger that
    :func:`_hook_document_from_document`'s normalization reads as ``PreToolUse``,
    ``enabled`` not ``false`` and a ``command`` action with a non-empty command; a
    ``confirm: true`` document counts.
    """
    if isinstance(hooks, dict):
        entries = hooks.get("preToolUse")
        return isinstance(entries, list) and any(
            isinstance(e, dict) and isinstance(e.get("command"), str) and e["command"].strip()
            for e in entries
        )
    if not isinstance(hooks, list):
        return False
    for doc in hooks:
        if not isinstance(doc, dict) or doc.get("enabled") is False:
            continue
        raw = doc.get("trigger")
        trigger = _KAS_TRIGGER_CANONICAL.get(raw.lower()) if isinstance(raw, str) else None
        action = doc.get("action")
        if (
            _event_for_hook_trigger(trigger) == "preToolUse"
            and isinstance(action, dict)
            and action.get("type") == "command"
            and isinstance(action.get("command"), str)
            and action["command"].strip()
        ):
            return True
    return False


def _hook_document_from_document(
    entry: object,
    *,
    index: int,
    matcher_ok: Callable[[object], bool] = _hook_matcher_ok,
    tool_matcher_ok: Callable[[object], bool] | None = None,
) -> dict | None:
    """Validate one KAS hook document, returning the normalized copy or None.

    *matcher_ok* is the matcher rule: the object form's by default, which is what
    kiro-cli's materialized spec receives. *tool_matcher_ok*, when given, also admits a
    matcher on a PreToolUse/PostToolUse document only.
    """
    if not isinstance(entry, dict):
        _document_warning("kiro_hooks[%d]: hook document is not an object, skipping", index)
        _document_rejected("document", str(entry), "hook document is not an object")
        return None
    # ``"matcher": null`` is how JSON spells an optional the author left out, so
    # a null reads as absent. Without this it is a present value of the wrong
    # type, and the whole document is lost over a field that says nothing.
    entry = {key: value for key, value in entry.items() if value is not None}
    trigger_raw = entry.get("trigger")
    trigger = (
        _KAS_TRIGGER_CANONICAL.get(trigger_raw.lower()) if isinstance(trigger_raw, str) else None
    )
    if trigger is None:
        _document_warning(
            "kiro_hooks[%d]: unknown trigger %s, skipping",
            index,
            agent_mod._hook_diagnostic(trigger_raw),
        )
        _document_rejected("trigger", str(trigger_raw), "unknown trigger", entry)
        return None
    action = _hook_document_action(entry.get("action"), index=index, entry=entry)
    if action is None:
        return None
    for field, expected in _KAS_DOCUMENT_FIELD_TYPES:
        if field in entry and not isinstance(entry[field], expected):
            _document_warning("kiro_hooks[%d]: %s has the wrong type, skipping", index, field)
            _document_rejected(field, str(entry.get(field)), f"{field} has the wrong type", entry)
            return None
    if "timeout" in entry and (
        not isinstance(entry["timeout"], int)
        or isinstance(entry["timeout"], bool)
        or entry["timeout"] <= 0
    ):
        _document_warning("kiro_hooks[%d]: timeout must be a positive integer, skipping", index)
        _document_rejected(
            "timeout", str(entry.get("timeout")), "timeout not a positive integer", entry
        )
        return None
    for field, limit in _KAS_DOCUMENT_FIELD_LIMITS:
        value = entry.get(field)
        if isinstance(value, str) and len(value) > limit:
            _document_warning(
                "kiro_hooks[%d]: %s is longer than %d characters, skipping", index, field, limit
            )
            _document_rejected(field, value, f"{field} too long", entry)
            return None
    name = entry.get("name")
    if name is not None and not name:
        _document_warning("kiro_hooks[%d]: name is empty, skipping", index)
        _document_rejected("name", "", "name is empty", entry)
        return None
    if "matcher" in entry and not (
        matcher_ok(entry["matcher"])
        or (
            tool_matcher_ok is not None
            and trigger in ("PreToolUse", "PostToolUse")
            and tool_matcher_ok(entry["matcher"])
        )
    ):
        _document_warning(
            "kiro_hooks[%d]: matcher contains disallowed characters or is too long, skipping", index
        )
        _document_rejected("matcher", str(entry.get("matcher")), "invalid matcher", entry)
        return None
    doc: dict = {
        "name": name if isinstance(name, str) else f"{trigger}-{index}",
        "trigger": trigger,
        "action": action,
    }
    if "matcher" in entry:
        doc["matcher"] = entry["matcher"]
    for field, _expected in _KAS_DOCUMENT_FIELD_TYPES:
        if field in entry and field != "name":
            doc[field] = entry[field]
    if "timeout" in entry:
        doc["timeout"] = entry["timeout"]
    return doc


def _hook_documents_from_array_form(
    hooks: list,
    matcher_ok: Callable[[object], bool] = _hook_matcher_ok,
    tool_matcher_ok: Callable[[object], bool] | None = None,
) -> list[dict]:
    """Normalize a KAS array of hook documents to the document list."""
    if len(hooks) > _MAX_SPEC_HOOK_DOCUMENTS:
        _document_warning(
            "kiro_hooks: %d documents exceeds the limit of %d, ignoring the remainder",
            len(hooks),
            _MAX_SPEC_HOOK_DOCUMENTS,
        )
        _document_rejected("hooks", str(len(hooks)), "document limit exceeded")
    docs: list[dict] = []
    for index, entry in enumerate(hooks[:_MAX_SPEC_HOOK_DOCUMENTS]):
        doc = _hook_document_from_document(
            entry, index=index, matcher_ok=matcher_ok, tool_matcher_ok=tool_matcher_ok
        )
        if doc is not None:
            docs.append(doc)
    return docs


def normalize_spec_hooks(
    value: object,
    *,
    matcher_ok: Callable[[object], bool] = _hook_matcher_ok,
    tool_matcher_ok: Callable[[object], bool] | None = None,
) -> list[dict]:
    """Normalize a KAS array of hook documents to the internal document list.

    *matcher_ok* defaults to the object form's matcher rule, which kiro-cli's
    materialized spec keeps. Crew's own spec-hook conversion passes its wider
    rule (``agent_sdk.spec_hooks._matcher_ok``), since it fires the hooks itself, and
    for a standalone hook file *tool_matcher_ok* too
    (``agent_sdk.hook_file_conversion._regex_matcher_ok``), consulted on a tool trigger only.

    A rejected element is warned about and SEL-audited rather than raising, which
    is how a spec's ``hooks`` has always treated bad input.

    Crew's object-of-arrays is NOT read here. It goes to ``_merge_kiro_hooks`` as
    it was read, because that merge is the object form's own validator and
    auditor: every rule about a command, a matcher, dedup and the caps lives
    there, and re-deriving the object form from documents would move its error
    path and the bytes kiro-cli receives. So anything that is not an array —
    an object included — is rejected here, and the one caller sends an object
    straight to that merge instead.
    """
    if isinstance(value, list):
        return _hook_documents_from_array_form(value, matcher_ok, tool_matcher_ok)
    _document_warning("kiro_hooks is not an array of hook documents, ignoring")
    _document_rejected("hooks", str(value), "hooks is not an array of hook documents")
    return []


def _hook_command_reaches_a_share(command: str) -> bool:
    """True when resolving this command would touch a network or device path.

    ``Path.resolve()`` on a UNC path is an outbound SMB authentication on Windows,
    so an LLM-writable config naming ``\\\\attacker\\share\\x.sh`` would make the
    install pass hand credentials to a host of someone else's choosing. The shape
    is judged lexically, before any resolution, and it is judged on the string the
    author wrote AND on its user-expanded form so a ``~`` cannot smuggle one in.

    The three terms are the spelling every UNC gate in this tree uses, and each
    one is load-bearing. The probe is a Windows one: on POSIX a leading ``//`` is
    an ordinary path and ``\\\\host\\share`` is one filename, so refusing either
    there would reject a legal command for a risk that platform does not have.
    And ``unc_probe_allowed`` is the user's own consent — a roaming profile whose
    data home IS a share must be able to run a hook script that lives on it.

    Two callers: :func:`_resolved_hook_command`, where the resolve is the first
    thing that touches the path, and :func:`_spec_hook_script`, before its existence
    check on a spec hook's command text. ``_validate_hook_command`` deliberately does NOT
    ask — the object form has always resolved its command there, autoimport hands
    it a path already resolved and stat-ed, and refusing on shape at that point
    would silently un-install every hook on a host whose hooks directory lives on
    a share while preventing no probe at all.
    """
    if not platform_compat.IS_WINDOWS:
        return False
    for candidate in (command, os.path.expanduser(command)):
        if is_unc_shape(candidate) and not unc_probe_allowed(candidate):
            return True
    return False


def _resolved_hook_command(command: object) -> str | None:
    """Resolve a hook command for the suppression comparison, or None.

    One spelling for both sides: a document's command and an autoimport entry's
    command must resolve through the same steps or a match is missed. ``resolve``
    raises on a symlink loop, and a command that cannot be resolved matches
    nothing.

    ``expanduser`` here is deliberately NOT what ``_validate_hook_command`` does:
    its allowlist rejects ``~`` outright, so a document spelling its command that
    way can never itself install a hook. The expansion exists for the other side
    of the comparison — autoimport reports absolute resolved paths, and a document
    that switched off ``~/.kiro/hooks/guard.sh`` has to suppress the script that
    scan finds.
    """
    if not isinstance(command, str) or not command:
        return None
    if _hook_command_reaches_a_share(command):
        # Naming the consequence, not just the refusal: this read is what
        # subtracts a switched-off script from the autoimport scan, so a command
        # left unresolved here leaves that script installed. On a host whose
        # hooks directory is itself on a share, that is every such document.
        agent_mod.logger.warning(
            "kiro_hooks: command %s is a network or device path, so it is not resolved "
            "and a scan-discovered script by that name stays installed",
            agent_mod._hook_diagnostic(command),
        )
        return None
    try:
        return str(platform_compat.resolve_refusing_loops(Path(os.path.expanduser(command))))
    except (OSError, ValueError, RuntimeError):
        agent_mod.logger.debug("kiro_hooks: cannot resolve a hook command", exc_info=True)
        return None


# Why each suppressed command is suppressed, as the audit line reports it. The
# two causes are not interchangeable in an audit trail: one says the author
# switched the hook off, the other says the author wanted it to run behind a
# prompt kiro-cli cannot give.
_HOOK_SUPPRESSED_DISABLED = "suppressed by a disabled spec document"
_HOOK_SUPPRESSED_CONFIRM = "suppressed by a confirmation-gated spec document"


def hook_documents_suppressed_commands(hooks: object) -> dict[str, str]:
    """Resolved commands whose author switched execution OFF, and why, read RAW.

    ``enabled: false`` and ``confirm: true`` keep a hook out of the emission, and
    that has to hold against the OTHER source of hooks: autoimport scans
    ``~/.kiro/hooks`` for executable scripts, so a document naming a command that
    lives there would be dropped here and rediscovered as a fresh entry, landing
    on autoimport's default event — a broader one than the document named. The
    caller subtracts these commands from what autoimport found, so "off" means off
    whichever way the script is reachable.

    Read from the RAW array rather than from the normalized documents, and this
    ordering is the point: a document that says ``enabled: false`` and is then
    rejected for something else entirely — a kiro-agent matcher like
    ``@git/status``, a bad ``timeout`` — never becomes a document at all, so a
    post-validation read would let autoimport arm its script, unscoped, against an
    author who switched it off. "Off" is legible from two well-typed fields and a
    command string, so it is taken from those alone.

    Only the fields this decision needs are trusted: the flag must be exactly
    ``False``/``True`` and the command a non-empty string. Everything else about
    the entry stays the validator's business, and a normalized document is
    accepted here too because it carries the same three fields.

    Bypassing the validator means carrying its two bounds here rather than
    inheriting them. The same ``_MAX_SPEC_HOOK_DOCUMENTS`` slice the normalizer
    announces, because a document the log calls ignored must not still delete an
    autoimported script; and ``_MAX_HOOK_PAYLOAD_LEN`` on the command, because
    this mapping is retained and an unbounded string in it is unbounded memory.

    The cause travels with the command because the caller audits it. ``enabled:
    false`` outranks ``confirm: true`` on one document and across two documents
    naming the same command: "the author switched this off" is the stronger
    statement, and it must not be weakened by the order the array happens to be
    written in.
    """
    if not isinstance(hooks, list):
        return {}
    suppressed: dict[str, str] = {}
    for entry in hooks[:_MAX_SPEC_HOOK_DOCUMENTS]:
        if not isinstance(entry, dict):
            continue
        if entry.get("enabled") is False:
            cause = _HOOK_SUPPRESSED_DISABLED
        elif entry.get("confirm") is True:
            cause = _HOOK_SUPPRESSED_CONFIRM
        else:
            continue
        raw_action = entry.get("action")
        action: dict = raw_action if isinstance(raw_action, dict) else {}
        command = action.get("command")
        if not isinstance(command, str) or not command:
            continue
        if len(command) > _MAX_HOOK_PAYLOAD_LEN:
            continue
        resolved = _resolved_hook_command(command)
        if resolved is None:
            continue
        if suppressed.get(resolved) == _HOOK_SUPPRESSED_DISABLED:
            continue
        suppressed[resolved] = cause
    return suppressed


# Why a document that validated is left out of the kiro-cli spec. These are wire
# values: the Hooks page keys its copy on them.
UNSENT_DISABLED = "disabled"
UNSENT_CONFIRM = "confirm"
UNSENT_TRIGGER = "trigger"
UNSENT_AGENT_ACTION = "agent_action"


def hook_document_unsent_reason(doc: dict) -> str | None:
    """Why :func:`hook_documents_to_object_form` leaves *doc* out, or None.

    The one place that decision is made, so the Hooks page reports the reason
    the emission acted on rather than a second reading of the same fields. The
    order is the emission's: ``enabled: false`` outranks ``confirm: true``, and
    both outrank expressibility. A trigger kiro-cli has no event for outranks an
    ``agent`` action on the same document.
    """
    if doc.get("enabled") is False:
        return UNSENT_DISABLED
    if doc.get("confirm") is True:
        return UNSENT_CONFIRM
    if _event_for_hook_trigger(doc.get("trigger")) is None:
        return UNSENT_TRIGGER
    raw_action = doc.get("action")
    action: dict = raw_action if isinstance(raw_action, dict) else {}
    if action.get("type") != "command" or not isinstance(action.get("command"), str):
        return UNSENT_AGENT_ACTION
    return None


def _normalize_config_hook_documents(value: object) -> list[dict]:
    """:func:`normalize_spec_hooks` for an ``agent.kiro_hooks`` array.

    That array is written into the spec kiro-cli runs, so its matchers are held to
    kiro-cli's rule (:func:`_kiro_cli_matcher_ok`). Install and the Hooks page both
    read it through here, so the two cannot disagree on which documents are valid.
    """
    return normalize_spec_hooks(value, matcher_ok=_kiro_cli_matcher_ok)


def unsent_hook_documents(hooks: object) -> list[dict]:
    """The documents in an array-form ``hooks`` that validate but reach no kiro-cli spec.

    Each item is ``{name, trigger, matcher?, action, reason}``, with *reason* from
    :func:`hook_document_unsent_reason`. Empty for the object form, which drops
    nothing for these reasons, and for anything that is not a list.

    Validation runs exactly as on install, through :func:`_normalize_config_hook_documents`,
    with its warnings and audit lines muted: the install pass already wrote them,
    and this is a read the Hooks page makes on every load. A document that fails
    validation is not here, because it is not a hook Crew accepted.
    """
    if not isinstance(hooks, list):
        return []
    token = _document_audit_muted.set(True)
    try:
        documents = _normalize_config_hook_documents(hooks)
    finally:
        _document_audit_muted.reset(token)
    unsent: list[dict] = []
    for doc in documents:
        reason = hook_document_unsent_reason(doc)
        if reason is None:
            continue
        item = {key: doc[key] for key in ("name", "trigger", "matcher", "action") if key in doc}
        item["reason"] = reason
        unsent.append(item)
    return unsent


def unsent_kiro_hook_rows() -> list[dict[str, str]]:
    """The Hooks page's rows for ``agent.kiro_hooks`` documents kiro-cli is not handed.

    Read from ``config.json``, the field :func:`_apply_user_kiro_hooks` reads, and
    judged by :func:`hook_document_unsent_reason`, the rule the kiro-cli spec is
    built with. An ``agent`` action's prompt fills ``command``: either one is what
    the author asked to run. Returned UNREDACTED: the dashboard handler that sends
    these is the registered redaction sink, and redacts ``name``, ``matcher`` and
    ``command`` before they leave.
    """
    agent_cfg = agent_mod._load_json(agent_mod._mc_config_path()).get("agent")
    if not isinstance(agent_cfg, dict):
        return []
    rows: list[dict[str, str]] = []
    for doc in unsent_hook_documents(agent_cfg.get("kiro_hooks")):
        raw_action = doc.get("action")
        action: dict = raw_action if isinstance(raw_action, dict) else {}
        action_type = str(action.get("type") or "")
        payload = action.get("command") if action_type == "command" else action.get("prompt")
        rows.append(
            {
                "name": str(doc.get("name") or ""),
                "trigger": str(doc.get("trigger") or ""),
                "matcher": str(doc.get("matcher") or ""),
                "action_type": action_type,
                "command": str(payload or ""),
                "reason": str(doc.get("reason") or ""),
            }
        )
    return rows


def hook_documents_to_object_form(docs: Sequence[dict]) -> dict[str, list[dict]]:
    """Derive the kiro-cli object form from normalized hook documents.

    Only a ``command`` action on one of the five triggers kiro-cli names is
    expressible. An ``agent`` action, one of the ten triggers kiro-cli has no
    name for, and the per-document ``name``, ``description`` and ``timeout`` have
    no object-form slot, so they are dropped HERE, on the emission path, and kept
    in Crew's stored spec.

    ``enabled`` and ``confirm`` are not dropped that way. Each grants LESS
    execution than the object form can express, so an entry emitted without them
    would run unconditionally and unprompted: ``enabled: false`` and
    ``confirm: true`` keep the whole hook out of the emission instead.
    """
    result: dict[str, list[dict]] = {}
    for doc in docs:
        raw_action = doc.get("action")
        action: dict = raw_action if isinstance(raw_action, dict) else {}
        event = _event_for_hook_trigger(doc.get("trigger"))
        command = action.get("command")
        reason = hook_document_unsent_reason(doc)
        # ``enabled`` and ``confirm`` each grant LESS execution than the object
        # form can express, so neither may be dropped the way a label is: an
        # entry emitted without them runs unconditionally and unprompted. A hook
        # the author switched off, or asked to be prompted for, is left out.
        if reason == UNSENT_DISABLED:
            # A chosen steady state, re-read on every refresh: INFO, not a
            # warning an operator learns to scroll past. The SEL line stays,
            # because what is installed differs from what was authored.
            agent_mod.logger.info(
                "kiro_hooks: hook %s is disabled, leaving it out of the kiro-cli spec",
                agent_mod._hook_diagnostic(doc.get("name")),
            )
            agent_mod._sel_hook_rejected(str(doc.get("trigger")), str(command), "hook is disabled")
            continue
        if reason == UNSENT_CONFIRM:
            # Unlike ``enabled: false``, this author wanted the hook to run —
            # with a prompt kiro-cli cannot give. The hook not firing is the
            # surprise, so it warns at the same level as an inexpressible
            # trigger rather than at the disabled hook's INFO.
            agent_mod.logger.warning(
                "kiro_hooks: hook %s asks to be confirmed, which a kiro-cli hook cannot do, "
                "leaving it out of the kiro-cli spec",
                agent_mod._hook_diagnostic(doc.get("name")),
            )
            agent_mod._sel_hook_rejected(
                str(doc.get("trigger")), str(command), "hook asks to be confirmed"
            )
            continue
        # ``reason`` already holds both cases; the two extra tests only narrow
        # ``event`` and ``command`` for the entry built below.
        if reason is not None or event is None or not isinstance(command, str):
            agent_mod.logger.warning(
                "kiro_hooks: hook %s has trigger %s and action type %s, which no kiro-cli hook "
                "event can express, so it does not run there",
                agent_mod._hook_diagnostic(doc.get("name")),
                agent_mod._hook_diagnostic(doc.get("trigger")),
                agent_mod._hook_diagnostic(action.get("type")),
            )
            agent_mod._sel_hook_rejected(
                str(doc.get("trigger")),
                str(command),
                "no kiro-cli hook event can express this hook",
            )
            continue
        if doc.get("timeout") is not None:
            # A bound the author asked for, which kiro-cli's hook entry cannot
            # carry: the command still runs, under kiro-cli's own bound rather
            # than this one. That is a constraint quietly widened, so it warns
            # like a confirm that cannot prompt rather than sitting at INFO.
            agent_mod.logger.warning(
                "kiro_hooks: hook %s asks for a %s second timeout, which a kiro-cli hook "
                "cannot carry, so the command runs under kiro-cli's own bound",
                agent_mod._hook_diagnostic(doc.get("name")),
                agent_mod._hook_diagnostic(doc.get("timeout")),
            )
        entry: dict[str, str] = {"command": command}
        if isinstance(doc.get("matcher"), str):
            entry["matcher"] = doc["matcher"]
        result.setdefault(event, []).append(entry)
    return result


# Recognize hook event from filename suffix when no "# event:" header is set.
# Ordering matters: check more specific suffixes first.
_FILENAME_EVENT_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("-post.sh", "postToolUse"),
    ("-prompt.sh", "userPromptSubmit"),
    ("-spawn.sh", "agentSpawn"),
    ("-stop.sh", "stop"),
    ("-pre.sh", "preToolUse"),
)

# Header parsing — only inspect the first few lines so the scan stays O(K).
_HOOK_HEADER_SCAN_LINES = 5
# The value ends on a non-space, so the trailing ``\s*`` is the only reader of
# the whitespace after it: a lazy value beside ``\s*$`` rescanned that run once
# per character, quadratic on a long header line. The captured value is unchanged.
_HOOK_HEADER_RE = re.compile(r"^\s*#\s*(event|matcher)\s*:\s*(\S(?:.*\S)?)\s*$", re.IGNORECASE)


def _parse_hook_script_headers(path: Path) -> tuple[str | None, str | None]:
    """Read the first few lines of a hook script and extract ``# event:`` / ``# matcher:`` directives.

    Returns ``(event_header, matcher_header)``.  Either may be ``None`` if not present.
    Values are returned unparsed; callers normalize/validate them.
    """
    event_header: str | None = None
    matcher_header: str | None = None
    try:
        # Read at most a handful of lines; hook scripts can be large, and we
        # only care about headers immediately after the shebang.
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= _HOOK_HEADER_SCAN_LINES:
                    break
                m = _HOOK_HEADER_RE.match(line)
                if not m:
                    continue
                key = m.group(1).lower()
                val = m.group(2)
                if key == "event" and event_header is None:
                    event_header = val
                elif key == "matcher" and matcher_header is None:
                    matcher_header = val
    except OSError:
        agent_mod.logger.debug(
            "kiro_hooks_autoimport: could not read %s for headers",
            agent_mod._hook_diagnostic(path),
            exc_info=True,
        )
    return event_header, matcher_header


def _infer_hook_event(script_path: Path, event_header: str | None) -> str | None:
    """Resolve a script's kiro hook event.

    Precedence:
      1. Explicit ``# event:`` header (normalized to camelCase).  Unknown values
         return ``None`` so the caller can WARN and skip.
      2. Filename suffix convention (``*-post.sh`` -> ``postToolUse`` etc.).
      3. Default: ``preToolUse``.
    """
    if event_header is not None:
        canonical = _HOOK_EVENT_CANONICAL.get(
            event_header.lower().replace("-", "").replace("_", "")
        )
        return canonical  # None if unknown -- caller decides what to do

    name = script_path.name.lower()
    for suffix, event in _FILENAME_EVENT_SUFFIXES:
        if name.endswith(suffix):
            return event
    return "preToolUse"


def _autoimport_kiro_hooks(hooks_dir: Path) -> dict[str, list[dict[str, str]]]:
    """Scan ``hooks_dir`` for executable ``*.sh`` files and return a ``kiro_hooks``-shaped dict.

    Each discovered script becomes an entry under its resolved event (camelCase).
    Returns an empty dict if the directory is missing or contains no usable scripts.

    Security parity with the explicit config path:
      * Each script's resolved path goes through ``_validate_hook_command``.
      * ``# matcher:`` headers are validated by ``_kiro_cli_matcher_ok`` (``_SAFE_MATCHER_RE``
        or kiro-cli's ``@server`` / ``@server/tool`` form, capped at ``_MAX_MATCHER_LEN``).
      * Non-executable files are skipped (INFO log).
      * Sensitive paths are skipped (via ``_validate_hook_command``).

    Final dedup, per-event cap, and total cap are enforced by ``_merge_kiro_hooks``
    which runs on the returned dict.  That keeps explicit config precedence correct:
    callers should invoke ``_merge_kiro_hooks`` with the already-merged ``hooks``
    (bundled + explicit) so auto-imported scripts that duplicate an explicit entry
    are deduped out rather than taking its slot.
    """
    result: dict[str, list[dict[str, str]]] = {}
    try:
        resolved_hooks_dir = platform_compat.resolve_refusing_loops(hooks_dir)
    except (OSError, ValueError, RuntimeError) as exc:
        # OSError: ENAMETOOLONG, ELOOP, EACCES on a path component.
        # ValueError: null bytes (``"\x00"``) reject at Path construction.
        # RuntimeError: a symlink loop, on every Python. A looping folder is a
        # broken hooks folder the user must see, as the unreadable-folder warning
        # below shows it, so it is logged as a warning.
        # Emit SEL audit so an auditor sees a distinct "hooks_dir
        # unresolvable" signal — same symmetry principle as the
        # per-entry ``cannot resolve entry`` branch below.
        log = agent_mod.logger.warning if isinstance(exc, RuntimeError) else agent_mod.logger.debug
        log(
            "kiro_hooks_autoimport: cannot resolve %s, skipping",
            agent_mod._hook_diagnostic(hooks_dir),
            exc_info=True,
        )
        agent_mod._sel_hook_rejected(
            "autoimport", "", "cannot resolve hooks_dir", field="hooks_dir", value=str(hooks_dir)
        )
        return result
    try:
        entries = sorted(resolved_hooks_dir.iterdir())
    except FileNotFoundError:
        agent_mod.logger.debug(
            "kiro_hooks_autoimport: directory %s does not exist, skipping",
            agent_mod._hook_diagnostic(hooks_dir),
        )
        return result
    except OSError:
        agent_mod.logger.warning(
            "kiro_hooks_autoimport: cannot read %s, skipping",
            agent_mod._hook_diagnostic(hooks_dir),
            exc_info=True,
        )
        # Emit SEL audit so an auditor reconstructing agent-install
        # activity sees a distinct "hooks dir unreadable" signal rather
        # than only the merge-summary ``requested_autoimport=0`` (which
        # looks identical to the no-scripts-configured case).  Same
        # symmetry principle as the per-script rejection branches.
        agent_mod._sel_hook_rejected(
            "autoimport", "", "cannot read hooks_dir", field="hooks_dir", value=str(hooks_dir)
        )
        return result

    loaded = 0
    for entry in entries:
        if not entry.is_file() or entry.suffix != ".sh":
            continue

        # Resolve once up-front and reuse the resolved path for all subsequent
        # checks (stat, validation).  This closes two issues:
        # * TOCTOU: repeated resolve() in _validate_hook_command could race
        #   with an attacker swapping the symlink target between calls.
        # * Symlink escape: entry.is_file() follows symlinks, so a symlink
        #   inside the hooks dir pointing at /tmp/attacker.sh would otherwise
        #   pass (not in _SENSITIVE_HOME_DIRS).  Require the resolved target
        #   to stay under the resolved hooks dir.
        try:
            resolved_entry = entry.resolve()
        except (OSError, ValueError):
            # OSError: typical filesystem failures.  ValueError: filename
            # from ``iterdir()`` carries a null byte or other malformed
            # character that ``Path.resolve()`` rejects.  Without this
            # catch, a maliciously-named file in hooks_dir crashes agent
            # bootstrap.
            agent_mod.logger.warning(
                "kiro_hooks_autoimport: cannot resolve %s, skipping",
                agent_mod._hook_diagnostic(entry),
                exc_info=True,
            )
            agent_mod._sel_hook_rejected("autoimport", str(entry), "cannot resolve entry")
            continue
        if (
            resolved_entry != resolved_hooks_dir
            and resolved_hooks_dir not in resolved_entry.parents
        ):
            agent_mod.logger.warning(
                "kiro_hooks_autoimport: %s resolves outside %s (to %s), skipping",
                agent_mod._hook_diagnostic(entry),
                agent_mod._hook_diagnostic(resolved_hooks_dir),
                agent_mod._hook_diagnostic(resolved_entry),
            )
            agent_mod._sel_hook_rejected(
                "autoimport", str(entry), "resolved path escapes hooks dir"
            )
            continue

        try:
            resolved_entry.stat()  # surface a stat error (broken symlink, perms) as a skip
        except OSError:
            agent_mod.logger.warning(
                "kiro_hooks_autoimport: cannot stat %s, skipping", agent_mod._hook_diagnostic(entry)
            )
            agent_mod._sel_hook_rejected("autoimport", str(entry), "cannot stat entry")
            continue
        # Executable check is platform-aware: POSIX requires the execute bit (so
        # `chmod -x` disables a hook); Windows has no execute bit, so requiring
        # X_OK there would skip EVERY hook and silently break the whole autoimport
        # — instead a known script extension (.sh/.ps1/.cmd/...) is treated as
        # runnable. See platform_compat.is_executable_file.
        if not platform_compat.is_executable_file(resolved_entry):
            agent_mod.logger.info(
                "kiro_hooks_autoimport: %s is not executable, skipping",
                agent_mod._hook_diagnostic(entry),
            )
            # Audit parity with the other rejection branches
            # (symlink-escape, cannot-resolve, cannot-stat,
            # failed-validation, unknown-event, invalid-matcher,
            # cannot-read-dir): the non-executable skip is also a
            # permission decision — it determines that a discovered
            # ``.sh`` file will NOT be loaded as a hook — so it must
            # emit a SEL audit event per AUTOSDE.yaml security-controls
            # rule.  Without this call, an auditor reconstructing
            # agent-install activity from SEL would not see scripts
            # that were skipped for lacking the execute bit.
            agent_mod._sel_hook_rejected("autoimport", str(entry), "not executable")
            continue

        # Defense-in-depth: run the full validation (including
        # is_sensitive_path) BEFORE any file I/O on the script.  The
        # symlink-escape check above already rejects most attacks, but
        # running _validate_hook_command first keeps the "no reads on
        # sensitive paths" invariant intact even if the resolved-path
        # check is ever loosened.  The ``"autoimport"`` event label
        # below is a log tag only - _validate_hook_command uses ``event``
        # solely for log formatting, never as a policy key (e.g. it is
        # never matched against _VALID_HOOK_EVENTS).  The real event is
        # computed from headers after this call succeeds.
        validated_command = _validate_hook_command(str(resolved_entry), "autoimport")
        if validated_command is None:
            # _validate_hook_command already emitted a WARNING with the reason.
            agent_mod._sel_hook_rejected("autoimport", str(entry), "failed validation")
            continue

        event_header, matcher_header = _parse_hook_script_headers(resolved_entry)
        event = _infer_hook_event(entry, event_header)
        if event is None:
            agent_mod.logger.warning(
                "kiro_hooks_autoimport: %s declares unknown event %s, skipping",
                agent_mod._hook_diagnostic(entry),
                agent_mod._hook_diagnostic(event_header),
            )
            # Match the other three rejection branches in this function
            # (symlink-escape, failed-validation, invalid-matcher): every
            # rejection must emit a SEL audit event per AUTOSDE.yaml's
            # security-controls rule.  Without this call, an auditor
            # reconstructing agent-install activity from SEL would not
            # see scripts that were dropped for declaring unknown event
            # names, which defeats the purpose of the audit trail.
            agent_mod._sel_hook_rejected("autoimport", str(entry), "unknown event header")
            continue

        entry_dict: dict[str, str] = {"command": validated_command}
        if matcher_header is not None:
            if not _kiro_cli_matcher_ok(matcher_header):
                # An invalid matcher is treated as a validation failure:
                # promoting a tool-scoped hook to unscoped (firing on every
                # tool call) would be a silent privilege expansion.
                agent_mod.logger.warning(
                    "kiro_hooks_autoimport: %s matcher %s is invalid, skipping script",
                    agent_mod._hook_diagnostic(entry),
                    agent_mod._hook_diagnostic(matcher_header),
                )
                agent_mod._sel_hook_rejected("autoimport", str(entry), "invalid matcher")
                continue
            entry_dict["matcher"] = matcher_header

        result.setdefault(event, []).append(entry_dict)
        loaded += 1

    if loaded:
        agent_mod.logger.info(
            "kiro_hooks_autoimport: loaded %d scripts from %s",
            loaded,
            agent_mod._hook_diagnostic(hooks_dir),
        )
    else:
        agent_mod.logger.debug(
            "kiro_hooks_autoimport: no scripts loaded from %s",
            agent_mod._hook_diagnostic(hooks_dir),
        )
    return result


def _windows_cmd_prefix() -> str:
    """How :func:`_spec_hook_command` opens a Windows path that holds a space."""
    return f'{platform_compat.trusted_system_bin_quiet("cmd") or "cmd"} /d /c "'


def _windows_bash_prefix() -> str | None:
    """How :func:`_spec_hook_command` opens a Windows ``.sh`` script, or ``None``.

    System32's ``cmd.exe`` calls Git for Windows' ``bin\\bash.exe`` under one of its fixed
    install roots, never a ``bash`` found on ``PATH`` or in the working directory (System32's
    own ``bash.exe`` is the WSL launcher). ``call`` stops cmd.exe from stripping the first
    and last quote of what follows ``/c``, so both quoted paths reach bash whole.
    """
    cmd = platform_compat.trusted_system_bin_quiet("cmd")
    if cmd is None:
        return None
    for directory in platform_compat._WINDOWS_GIT_DIRS:
        bash = str(PureWindowsPath(directory).parent / "bin" / "bash.exe")
        if os.path.isfile(bash) and os.access(bash, os.X_OK):
            return f'{cmd} /d /c call "{bash}" "'
    return None


#: The second line of every Windows spec hook command. PowerShell ``-Command``
#: (kiro-cli v2) exits 1 for any failing program, so a deny hook's 2 would read
#: as a warning; this line exits with the hook's own code. cmd.exe runs only the
#: first line of a ``/c`` command, so the other two readers never run it. It reads
#: ``$?`` first, before the ``if`` resets it, and a hook that succeeded exits 0 whatever
#: ``$LASTEXITCODE`` a program inside a ``.ps1`` hook left behind. A hook that failed
#: exits with its nonzero ``$LASTEXITCODE``, or 1 when it has none (a hook file that is
#: gone), as PowerShell does without the line. A ``.ps1`` asks for a warning with ``exit 1``.
_WINDOWS_EXIT_CODE_LINE = (
    "\n$ok = $?; exit $(if ($ok) { 0 } elseif ($LASTEXITCODE) { $LASTEXITCODE } else { 1 })"
)


def _spec_hook_command(path: str) -> str:
    """The command a validated hook *path* is written into a kiro-cli spec as.

    kiro-cli runs it through ``$SHELL -c`` on POSIX, so there it is shell-quoted. On
    Windows kiro-cli runs it through ``cmd.exe /d /s /c`` (engine v3) or ``powershell
    -Command`` (v2), and Kiro Crew through ``%ComSpec% /c``. A ``.sh`` script is handed
    to Git for Windows' bash (:func:`_windows_bash_prefix`): cmd.exe would open it through
    the file association, which gives the script neither the event on stdin nor its exit
    code. Without that bash it is written like any other path, with a warning. A path with
    a space is handed to System32's ``cmd.exe /d /c`` double-quoted, the one form all three
    run as the one program it names; any other Windows path is written as it is. Each
    Windows form ends with :data:`_WINDOWS_EXIT_CODE_LINE`.
    """
    if not platform_compat.IS_WINDOWS:
        return shlex.quote(path)
    return _windows_spec_hook_form(path) + _WINDOWS_EXIT_CODE_LINE


def _windows_spec_hook_form(path: str) -> str:
    """The line cmd.exe runs for *path*: :func:`_spec_hook_command` on Windows."""
    if path.lower().endswith(".sh"):
        prefix = _windows_bash_prefix()
        if prefix is not None:
            return f'{prefix}{path}"'
        agent_mod.logger.warning(
            "kiro_hooks: %s is a shell script, which needs System32's cmd.exe and Git for "
            "Windows' bash under %s. One of them was not found there, and a Git installed "
            "for the current user only is not used, so Windows opens the script by file "
            "association: it gets no hook event and its exit code is not read",
            agent_mod._hook_diagnostic(path),
            " or ".join(str(PureWindowsPath(d).parent) for d in platform_compat._WINDOWS_GIT_DIRS),
        )
    if " " not in path:
        return path
    return f'{_windows_cmd_prefix()}{path}"'


def _spec_hook_line(command: str) -> str:
    """A spec hook's *command* without the PowerShell exit line the Windows writer adds.

    Kiro Crew runs a spec hook through ``cmd.exe`` on Windows, so it reads, vets and
    matches the command it runs. The line is cut on every host: a spec written on
    Windows and read elsewhere would otherwise hand that PowerShell line to
    ``/bin/sh``, whose syntax error exits 2, a deny. Any other second line stays.
    """
    if command.endswith(_WINDOWS_EXIT_CODE_LINE):
        return command[: -len(_WINDOWS_EXIT_CODE_LINE)]
    return command


def _spec_hook_script(command: str) -> str:
    """A spec hook's *command* with each Windows form :func:`_spec_hook_command` writes read back.

    Applied to an agent spec's own hooks only, so a ``~/.kiro/hooks/*.json`` file or a
    Hooks-page hook that names an autoimported script by exactly its path still matches
    the spec's copy when that absolute path, an existing file, has a space or is a ``.sh``
    script. Every other command comes back as :func:`_spec_hook_line` reads it.
    """
    command = _spec_hook_line(command)
    if platform_compat.IS_WINDOWS and command.endswith('"'):
        bash_prefix = _windows_bash_prefix()
        for prefix in (_windows_cmd_prefix(), bash_prefix):
            if prefix is None or not command.startswith(prefix):
                continue
            inner = command[len(prefix) : -1]
            # Each form wraps only the paths the writer gives it.
            written = inner.lower().endswith(".sh") if prefix == bash_prefix else " " in inner
            if (
                written
                and os.path.isabs(inner)
                and not _hook_command_reaches_a_share(inner)
                and os.path.isfile(inner)
            ):
                return inner
    return command


def _merge_kiro_hooks(hooks: dict, user_hooks: dict) -> dict:
    """Append user-defined kiro_hooks to bundled hooks (per event type).

    Bundled hooks are always first.  User hooks are appended, deduped by
    ``(command, matcher)`` tuple so the same hook doesn't fire twice.
    Malformed entries (missing ``command``) are silently skipped.
    Commands are validated: must be absolute paths to existing files,
    with no shell metacharacters (a Windows space is written quoted, by
    :func:`_spec_hook_command`) and not in sensitive locations.
    """
    if not isinstance(user_hooks, dict):
        agent_mod.logger.warning("kiro_hooks is not a dict, ignoring")
        return hooks
    merged = dict(hooks)
    total_added = 0
    for event, entries in user_hooks.items():
        if event not in _VALID_HOOK_EVENTS:
            # Two different rejections wearing one message is a support cost: a
            # Kiro-Agent-only trigger is a name Kiro Crew knows and stores, it
            # just cannot travel in a kiro-cli spec, and reporting it as
            # "unknown" sends the reader hunting a typo that is not there.
            #
            # Through `_hook_diagnostic`, like every other rejection line here: the
            # event name is author-supplied, and that helper escapes before it
            # redacts so a newline inside it cannot forge a second log record.
            crew_only = event in _CREW_ONLY_HOOK_EVENTS
            reason = (
                "Kiro Agent trigger, not emitted to kiro-cli" if crew_only else "unknown event type"
            )
            agent_mod.logger.warning(
                "kiro_hooks: %s: %s, skipping", reason, agent_mod._hook_diagnostic(event)
            )
            # Audit parity with every other rejection branch in this
            # function: per AUTOSDE.yaml security-controls, rejecting an
            # entire event-bucket is a permission decision that must be
            # SEL-audited.  Use the (invalid) event name as the tag so
            # auditors can correlate with the config input.
            agent_mod._sel_hook_rejected(
                str(event), "", reason, field="entries", value=str(entries)
            )
            continue
        if not isinstance(entries, list):
            agent_mod.logger.warning(
                "kiro_hooks[%s] is not a list, skipping", agent_mod._hook_diagnostic(event)
            )
            # Same audit-parity rationale: dropping a non-list
            # entries-bucket removes all configured hooks for that
            # event.  SEL must record the decision so auditors can
            # distinguish "0 configured" from "N dropped as non-list".
            agent_mod._sel_hook_rejected(
                event, "", "entries not a list", field="entries", value=str(entries)
            )
            continue
        existing = list(merged.get(event, []))
        # Keyed by the line cmd.exe runs, so a bundled entry written without the
        # PowerShell exit line still dedups the same hook.
        existing_keys = {
            (
                _spec_hook_line(e["command"]) if isinstance(e.get("command"), str) else None,
                e.get("matcher"),
            )
            for e in existing
            if isinstance(e, dict)
        }
        added = 0
        for entry in entries:
            if added >= _MAX_USER_HOOKS_PER_EVENT:
                agent_mod.logger.warning(
                    "kiro_hooks[%s]: limit of %d reached, ignoring remaining",
                    event,
                    _MAX_USER_HOOKS_PER_EVENT,
                )
                # Audit parity with every other rejection branch in this
                # function (missing command, failed validation, non-string
                # matcher, invalid matcher): hitting the per-event cap is
                # a permission decision - configured hooks are being
                # prevented from loading - and must emit a SEL audit
                # event per AUTOSDE.yaml security-controls.  Without
                # this, an auditor cannot distinguish "user configured 15
                # preToolUse hooks and 5 were cap-dropped" from "user
                # configured 10 and all loaded".
                if isinstance(entry, dict):
                    agent_mod._sel_hook_rejected(
                        event, str(entry.get("command", "")), "per-event limit exceeded"
                    )
                else:
                    agent_mod._sel_hook_rejected(
                        event, "", "per-event limit exceeded", field="entry", value=str(entry)
                    )
                break
            if total_added >= _MAX_TOTAL_USER_HOOKS:
                agent_mod.logger.warning(
                    "kiro_hooks: global limit of %d reached, ignoring remaining",
                    _MAX_TOTAL_USER_HOOKS,
                )
                # Same audit-parity rationale as the per-event cap above:
                # hitting the global cap drops remaining hooks across all
                # events, and auditors need a SEL signal to distinguish
                # "25 configured, 5 cap-dropped" from "20 configured, all
                # loaded".
                if isinstance(entry, dict):
                    agent_mod._sel_hook_rejected(
                        event, str(entry.get("command", "")), "global limit exceeded"
                    )
                else:
                    agent_mod._sel_hook_rejected(
                        event, "", "global limit exceeded", field="entry", value=str(entry)
                    )
                break
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("command"), str)
                or not entry["command"]
            ):
                agent_mod.logger.warning("kiro_hooks[%s]: skipping entry without command", event)
                agent_mod._sel_hook_rejected(
                    event, "", "missing or invalid command", field="entry", value=str(entry)
                )
                continue
            resolved = _validate_hook_command(entry["command"], event)
            if resolved is None:
                agent_mod._sel_hook_rejected(event, entry["command"], "failed validation")
                continue
            matcher = entry.get("matcher")
            if matcher is not None and not isinstance(matcher, str):
                agent_mod.logger.warning(
                    "kiro_hooks[%s]: matcher must be a string, skipping", event
                )
                agent_mod._sel_hook_rejected(event, entry["command"], "non-string matcher")
                continue
            if isinstance(matcher, str) and not _kiro_cli_matcher_ok(matcher):
                agent_mod.logger.warning(
                    "kiro_hooks[%s]: matcher contains disallowed characters or is too long, skipping",
                    event,
                )
                agent_mod._sel_hook_rejected(event, entry["command"], "invalid matcher")
                continue
            command = _spec_hook_command(resolved)
            key = (_spec_hook_line(command), matcher)
            if key not in existing_keys:
                sanitized = {"command": command}
                if isinstance(matcher, str):
                    sanitized["matcher"] = matcher
                existing.append(sanitized)
                existing_keys.add(key)
                added += 1
                total_added += 1
        merged[event] = existing
    return merged


def _user_kiro_hooks_locked() -> bool:
    """Whether an LTS build withholds the user's kiro hooks from the agent.

    kiro-cli runs these scripts itself, so the Crew script-hook gate never sees
    them. In an LTS build they follow ``capabilities.script_hooks`` like
    every other hook (RFC LTS edition, Red "Hooks by name"), asked on the
    host key because the agent file is built for the whole host. An unreadable
    answer withholds them. An ``oss`` build returns False without asking.
    """
    from kiro_crew.edition_locks import locked_off

    if not locked_off():
        return False
    from kiro_crew.hooks import _script_hooks_capability_denied
    from kiro_crew.platform.governance_profiles import HOST_SESSION_KEY

    try:
        reason = _script_hooks_capability_denied(HOST_SESSION_KEY)
    except Exception:
        reason = "governance unavailable (fail-closed)"
    if reason is None:
        return False
    agent_mod.logger.info("kiro_hooks: user hooks not installed: %s", reason)
    agent_mod._sel_hook_rejected("user_hooks", "", reason)
    return True


def _drop_refused_kiro_hook_events(hooks: dict) -> dict:
    """*hooks* without the events the policy's ``script_hooks`` events list refuses.

    LTS builds only, for the reason :func:`_user_kiro_hooks_locked` gives;
    an ``oss`` build returns *hooks* without asking. kiro-cli spells an event
    ``preToolUse`` where a policy writes ``PreToolUse``; the identifier matcher is
    case-insensitive, so one list covers both. An unreadable answer drops the event.
    """
    from kiro_crew.edition_locks import locked_off

    if not locked_off():
        return hooks
    from kiro_crew.hook_event_governance import event_refusal
    from kiro_crew.platform.governance_profiles import HOST_SESSION_KEY

    kept: dict = {}
    for event, entries in hooks.items():
        try:
            reason = event_refusal(HOST_SESSION_KEY, str(event))
        except Exception:
            reason = "governance unavailable (fail-closed)"
        if reason is None:
            kept[event] = entries
            continue
        # Event keys come from config before event-name validation, so both values
        # go through the same diagnostic scrub as the neighbouring rejections.
        agent_mod.logger.info(
            "kiro_hooks[%s]: not installed: %s",
            agent_mod._hook_diagnostic(event),
            agent_mod._hook_diagnostic(reason),
        )
        agent_mod._sel_hook_rejected(str(event), "", reason)
    return kept


#: Fixed-size fingerprint of the current rejected setting and reason.
_WARNED_REJECTED_KIRO_HOOKS_DIR: str | None = None

#: Why a setting with a ``..`` segment is rejected, and the fix, as the warning says it.
_PARENT_SEGMENT_REJECTION = "it contains a '..' path segment; write the path without '..'"

#: Why a setting is rejected when a folder comparison its rules need gets no answer in time.
_PATH_RULES_UNCHECKED = "it could not be checked in time"


def kiro_hooks_dir_within_path_rules(requested: Path) -> Path | None:
    """*requested* resolved, when it passes every rule of the setting but the sensitive one.

    The rules :func:`resolve_kiro_hooks_dir` applies that need no sensitive-path check,
    so the sandbox seal can apply them alone when that check stalls. ``None`` when the
    path has a ``..`` segment, cannot be resolved, is ``$HOME`` or outside it, is or holds
    a Kiro state folder, is, holds or sits inside the agent scratch folder, or names
    something there that is not a folder. A rule whose folder comparison got no answer in
    time counts as passed: the seal is the fail-closed side, so it seals that folder too.
    """
    resolved, failure = _kiro_hooks_dir_path_rules(requested)
    return None if failure and failure != _PATH_RULES_UNCHECKED else resolved


def _kiro_hooks_dir_path_rules(requested: Path) -> tuple[Path | None, str | None]:
    """*requested* resolved, and why it fails the rules that need no sensitive-path check."""
    from kiro_crew import agent_scratch  # call time: config loads later
    from kiro_crew.config.paths import at_or_under as _at_or_under
    from kiro_crew.config.paths import (
        kiro_hooks_dir_as_written,
        kiro_hooks_dir_has_parent_segment,
        kiro_state_roots,
    )

    try:
        if kiro_hooks_dir_has_parent_segment(requested):
            return None, _PARENT_SEGMENT_REJECTION
        # Follow links only after the setting's text has passed the path rules.
        requested = kiro_hooks_dir_as_written(requested)
        resolved = platform_compat.resolve_refusing_loops(requested)
        home = Path.home().resolve()
        state_roots = [root.resolve() for root in kiro_state_roots()]
        scratch_root = agent_scratch.scratch_root().resolve()
    except (OSError, ValueError, RuntimeError):
        # OSError: ENAMETOOLONG, ELOOP, EACCES. RuntimeError: a symlink loop, which
        # resolve_refusing_loops raises on every Python (3.13+ resolve() does not).
        # ValueError: Path() / resolve() reject strings with null bytes
        # (``"\x00"``) or similar malformed Unicode. An LLM-writable
        # ``kiro_hooks_dir: "\x00"`` would otherwise propagate ValueError up
        # through install_agent() and crash agent bootstrap (denial of service).
        return None, "it cannot be resolved"
    # Strict containment: require ``resolved`` to be *under* HOME, not equal to it.
    # ``~`` alone would otherwise scan the entire home directory, auto-registering
    # anything a user (or attacker) drops anywhere under ``$HOME``.
    if resolved == home:
        return resolved, "it is the home folder itself"
    if home not in resolved.parents:
        return resolved, f"it resolves outside {home}"
    # The readers list a folder, so a file named here is no hooks folder, and sealing it
    # would only take that file from the agent. An absent folder is still accepted.
    # Checked before the folder comparisons: one that stalls leaves the share alone.
    try:
        if resolved.exists() and not resolved.is_dir():
            return resolved, "it is not a folder"
    except OSError:
        return None, "it cannot be resolved"
    # ``~/.kiro``, the data home or ``KIRO_HOME`` itself, or a folder holding one:
    # sealing it read-only for the hooks would take the agent's own state with it.
    from kiro_crew.security.paths_resolver import PathResolutionStalled

    try:
        if any(_at_or_under(root, resolved, candidate=False) for root in state_roots):
            return resolved, "it is or holds a Kiro state folder"
        # A session's scratch folder is remounted writable over every seal at its root
        # when the session respawns, so a hooks folder there would lose its seal.
        if _at_or_under(resolved, scratch_root, candidate=False):
            return resolved, "it is or sits inside the agent scratch folder"
        # A session's scratch folder is a folder the harness writes, which a seal over it
        # would refuse to hand out.
        if _at_or_under(scratch_root, resolved, candidate=False):
            return resolved, "it holds the agent scratch folder"
    except PathResolutionStalled:
        return resolved, _PATH_RULES_UNCHECKED
    return resolved, None


def _kiro_hooks_dir_verdict(custom_dir: str) -> tuple[Path | None, str | None]:
    """The folder ``agent.kiro_hooks_dir`` names, resolved, and why it is rejected (or ``None``)."""
    from kiro_crew.config.paths import kiro_hooks_dir_as_written, kiro_hooks_dir_has_parent_segment

    try:
        requested = kiro_hooks_dir_as_written(custom_dir)
    except (OSError, ValueError, RuntimeError):
        requested = Path(custom_dir)
    # The ``..`` rule reads the setting as written, as the seal and the fence do, so an
    # expanded ``~`` cannot change the decision.
    resolved, failure = (
        (None, _PARENT_SEGMENT_REJECTION)
        if kiro_hooks_dir_has_parent_segment(custom_dir)
        else _kiro_hooks_dir_path_rules(requested)
    )
    if failure is None and agent_mod.is_sensitive_path(str(resolved)):
        failure = "it is a sensitive location (or could not be checked in time)"
    if failure is None and resolved is None:
        failure = "it cannot be resolved"
    return resolved, failure


def resolve_kiro_hooks_dir(agent_cfg: dict, *, audit: bool = True) -> Path:
    """The ``~/.kiro/hooks`` directory for *agent_cfg*, HOME-contained.

    ``agent.kiro_hooks_dir`` when set and safe, else the default
    ``~/.kiro/hooks``. ``config.json`` is LLM-writable, so a custom override is
    required to resolve UNDER the user's HOME (not equal to it) and outside a
    sensitive location; any failure falls back to the default rather than turning
    the directory off. Shared by the ``*.sh`` script autoimport and the standalone
    ``*.json`` hook-file loader
    (:func:`kiro_crew.agent_sdk.spec_hooks.user_hook_files`) so the two agree on
    exactly one directory and its containment rule.

    *audit* controls whether a rejected override writes the WARNING and the SEL
    rejection event. The install path leaves it ``True`` (the rejection is logged
    and audited once, where it happens). The per-turn resolution
    (:func:`kiro_crew.agent.resolved_kiro_hooks_dir`) passes ``False``: it runs on
    every KAS turn, so auditing there would fill the log and the SEL trail with the
    same rejection on each turn: it writes no SEL event and logs the WARNING once per
    change of rejected setting and reason. An accepted or unset setting clears that
    fingerprint, so the same later rejection is reported again. The fallback itself is
    unchanged.
    """
    global _WARNED_REJECTED_KIRO_HOOKS_DIR

    hooks_dir = agent_mod._DEFAULT_KIRO_HOOKS_DIR
    if not isinstance(agent_cfg, dict):
        _WARNED_REJECTED_KIRO_HOOKS_DIR = None
        return hooks_dir
    custom_dir = agent_cfg.get("kiro_hooks_dir")
    if not (isinstance(custom_dir, str) and custom_dir):
        _WARNED_REJECTED_KIRO_HOOKS_DIR = None
        return hooks_dir
    # config.json is LLM-writable; a malicious override could point hooks_dir at
    # /tmp, a world-writable mount, or ~/Downloads. Require the resolved path to
    # live under the user's HOME and not match a sensitive location. On any
    # failure, log + SEL audit and fall back to the default (~/.kiro/hooks)
    # rather than turning the directory off entirely - the safe default is still
    # available.
    resolved, failure = _kiro_hooks_dir_verdict(custom_dir)
    if failure is not None or resolved is None:
        # The person's own hooks in that folder stop running, so say so on every
        # install and when the per-turn rejection fingerprint changes.
        fingerprint = hashlib.sha256(
            f"{custom_dir}\0{failure}".encode("utf-8", "surrogatepass")
        ).hexdigest()
        if audit or fingerprint != _WARNED_REJECTED_KIRO_HOOKS_DIR:
            agent_mod.logger.warning(
                "agent.kiro_hooks_dir %s is rejected because %s; Crew reads hooks from "
                "%s instead, so the hooks in that folder do not run",
                agent_mod._hook_diagnostic(custom_dir),
                failure,
                agent_mod._DEFAULT_KIRO_HOOKS_DIR,
            )
        if not host_scan_muted.get():
            _WARNED_REJECTED_KIRO_HOOKS_DIR = fingerprint
        if audit:
            agent_mod._sel_hook_rejected(
                "autoimport",
                "",
                f"kiro_hooks_dir rejected: {failure}",
                field="hooks_dir",
                value=str(Path(os.path.expanduser(custom_dir))),
            )
        return agent_mod._DEFAULT_KIRO_HOOKS_DIR
    # Return the already-resolved path, not the unresolved ``requested``. Keeping
    # ``requested`` would leave a symlink-swap window: a path component could be
    # swapped between this resolve() and a later one, bypassing the HOME
    # containment check just performed.
    if not host_scan_muted.get():
        _WARNED_REJECTED_KIRO_HOOKS_DIR = None
    return resolved


def host_hook_keys() -> frozenset[tuple[str, str, str]]:
    """``(event, command, matcher)``, every command spelling, of each hook
    :func:`_apply_user_kiro_hooks` copies into a spec, read by running that merge on an
    empty spec, so its own file checks and spellings pick them. The event is the spec's
    camelCase key; only a tool event keeps its matcher, as the spec's hooks do. Read-only:
    only the merge that copies them records them (:func:`record_host_imports`)."""
    config: dict = {}
    token = host_scan_muted.set(True)
    try:
        _apply_user_kiro_hooks(config, agent_mod._load_crew_config(agent_mod._mc_config_path()))
    finally:
        host_scan_muted.reset(token)
    return _hook_keys(config.get("hooks", {}))


def _hook_keys(hooks: dict) -> frozenset[tuple[str, str, str]]:
    keys = set()
    for event, entries in hooks.items():
        for e in entries if isinstance(entries, list) else ():
            command, matcher = (
                (e.get("command"), e.get("matcher")) if isinstance(e, dict) else (0, 0)
            )
            if not isinstance(command, str):
                continue
            raw = _spec_hook_script(command)
            if not platform_compat.IS_WINDOWS:
                try:
                    words = shlex.split(raw)
                except ValueError:
                    words = []
                raw = words[0] if len(words) == 1 else raw
            if event not in ("preToolUse", "postToolUse") or not isinstance(matcher, str):
                matcher = ""
            for spelling in (command, raw, _spec_hook_command(raw)):
                keys.add((event, spelling, matcher))
    return frozenset(keys)


def _apply_user_kiro_hooks(config: dict, mc_cfg: dict) -> None:
    """:func:`_merge_user_kiro_hooks`, noting what it copied in (:data:`host_imports_merged`)."""
    prior = config.get("hooks")
    prior_keys = _hook_keys(prior) if isinstance(prior, dict) else frozenset()
    _merge_user_kiro_hooks(config, mc_cfg)
    if not host_scan_muted.get():
        hooks = config.get("hooks")
        merged = _hook_keys(hooks) if isinstance(hooks, dict) else frozenset()
        host_imports_merged.set(merged - prior_keys)


def _merge_user_kiro_hooks(config: dict, mc_cfg: dict) -> None:
    """Merge user-defined kiro_hooks from kirocrew config into *config* (additive).

    Two sources, explicit first then auto-discovered:

      1. ``agent.kiro_hooks`` in ``~/.kiro/crew/config.json`` -- explicit entries
         the user wrote by hand.  Unchanged behavior.
      2. ``agent.kiro_hooks_autoimport`` (default true): scan
         ``agent.kiro_hooks_dir`` (default ``~/.kiro/hooks``) for executable
         ``*.sh`` scripts and merge each as a hook entry.  Event is parsed from
         an optional ``# event:`` header, inferred from a filename suffix, or
         defaults to ``preToolUse``.  Optional ``# matcher:`` header gives the
         same tool-name matcher as explicit entries.

    Autoimport runs in a single merge pass with explicit entries listed first,
    so autoimported scripts that duplicate an explicit entry are deduped out
    (explicit wins) and caps (``_MAX_USER_HOOKS_PER_EVENT`` and
    ``_MAX_TOTAL_USER_HOOKS``) are enforced across both sources combined,
    not per-source.
    """
    if _user_kiro_hooks_locked():
        return
    agent_cfg = mc_cfg.get("agent") if isinstance(mc_cfg.get("agent"), dict) else {}
    user_hooks = agent_cfg.get("kiro_hooks") if isinstance(agent_cfg, dict) else None
    autoimport_enabled = True
    hooks_dir = agent_mod._DEFAULT_KIRO_HOOKS_DIR
    if isinstance(agent_cfg, dict):
        if "kiro_hooks_autoimport" in agent_cfg:
            autoimport_enabled = bool(agent_cfg.get("kiro_hooks_autoimport"))
        hooks_dir = resolve_kiro_hooks_dir(agent_cfg)

    # Both spec shapes are accepted. The object form goes to the merge below
    # exactly as it is read: that merge is the object form's own validator and
    # auditor, and routing it through the document form instead would move its
    # error path and could perturb the bytes kiro-cli receives. The array form is
    # normalized to hook documents and then projected onto the object form, so
    # command validation, matcher rules, dedup and the caps hold both shapes to
    # one bar.
    explicit_hooks: dict
    suppressed_commands: dict[str, str] = {}
    # Documents the author wrote, for the audit summary. Zero on the object-form
    # path, where the per-event loop below counts entries instead.
    requested_documents = 0
    if isinstance(user_hooks, dict):
        explicit_hooks = user_hooks
    elif user_hooks is not None:
        # Every other value, a list included, goes through the normalizer, so a
        # ``hooks`` that is neither shape is audited rather than dropped in
        # silence.
        documents = _normalize_config_hook_documents(user_hooks)
        explicit_hooks = hook_documents_to_object_form(documents)
        # Read from the raw value, BEFORE validation: a document that says
        # ``enabled: false`` and is rejected for an unrelated field must still
        # keep its script out of the autoimport scan.
        suppressed_commands = hook_documents_suppressed_commands(user_hooks)
        # The audit's "requested" figure counts what the author WROTE — the raw
        # array — not the documents that survived validation and not the
        # projection that survived expressibility. Either narrower count reports
        # a fraction of the config as requested.
        requested_documents = len(user_hooks) if isinstance(user_hooks, list) else 0
    else:
        explicit_hooks = {}
    has_explicit = bool(explicit_hooks)
    if not has_explicit and not autoimport_enabled:
        return

    before = sum(len(v) for v in config.get("hooks", {}).values() if isinstance(v, list))

    # Collect both sources up-front and merge in a SINGLE ``_merge_kiro_hooks``
    # pass.  Rationale: ``_merge_kiro_hooks`` initializes ``total_added = 0`` on
    # each call, so invoking it twice would allow the per-call
    # ``_MAX_TOTAL_USER_HOOKS`` cap (20) to apply to each source independently —
    # yielding up to 40 user hooks total instead of the intended 20.  A single
    # pass enforces the per-event cap AND the total cap across the combined
    # set.  Explicit entries are listed first in each event's list so they
    # claim the dedup key before any duplicate from autoimport, preserving the
    # "explicit wins" precedence.
    # Count explicit entries AND audit any non-list buckets as we go.
    # Using a plain loop rather than a generator expression so we can
    # emit WARNING + SEL audit for each dropped event bucket -- dropping
    # a whole event's hooks is a permission decision per AUTOSDE.yaml
    # security-controls, and the caller-side filter must audit it
    # (``_merge_kiro_hooks``'s internal defensive check never fires here
    # because this filter runs first).
    requested_explicit = requested_documents
    for event, entries in explicit_hooks.items():
        if isinstance(entries, list):
            if not requested_documents:
                requested_explicit += len(entries)
        else:
            agent_mod.logger.warning(
                "kiro_hooks[%s] is not a list, skipping", agent_mod._hook_diagnostic(event)
            )
            agent_mod._sel_hook_rejected(
                str(event), "", "entries not a list", field="entries", value=str(entries)
            )
    requested_autoimport = 0
    discovered: dict[str, list[dict[str, str]]] = {}
    if autoimport_enabled:
        discovered = _autoimport_kiro_hooks(hooks_dir)
        requested_autoimport = sum(len(v) for v in discovered.values() if isinstance(v, list))

    if requested_explicit == 0 and requested_autoimport == 0:
        # Nothing to merge; keep config["hooks"] untouched (or create empty
        # dict for shape consistency if it wasn't there).
        if "hooks" not in config:
            config["hooks"] = {}
        return

    if suppressed_commands and discovered:
        # A script the author switched off is not re-armed by having been found on
        # disk. Filtered before the merge, so the caps and the dedup below see the
        # set that is actually installed.
        kept: dict[str, list[dict[str, str]]] = {}
        for event, entries in discovered.items():
            survivors = [
                entry
                for entry in entries
                if _resolved_hook_command(entry.get("command", "")) not in suppressed_commands
            ]
            dropped = len(entries) - len(survivors)
            if dropped:
                agent_mod.logger.info(
                    "kiro_hooks_autoimport[%s]: %d script(s) left out, switched off in the spec",
                    event,
                    dropped,
                )
                # The emission path's own audit cannot stand in for this: an
                # off-document rejected for an unrelated field never reaches it,
                # so without this line a discovered, validated hook would stop
                # being installed with nothing in the audit trail.
                for entry in entries:
                    if entry not in survivors:
                        command = str(entry.get("command", ""))
                        # The cause is read back from the mapping rather than
                        # assumed: the same filter drops a hook the author
                        # disabled and one the author asked to be prompted for,
                        # and an audit line that names the wrong one is worse
                        # than a generic one.
                        agent_mod._sel_hook_rejected(
                            str(event),
                            command,
                            suppressed_commands.get(
                                _resolved_hook_command(entry.get("command", "")) or "",
                                _HOOK_SUPPRESSED_DISABLED,
                            ),
                        )
            if survivors:
                kept[event] = survivors
        discovered = kept

    combined_user_hooks: dict[str, list[dict[str, str]]] = {}
    for src in (explicit_hooks, discovered):
        if not isinstance(src, dict):
            continue
        for event, entries in src.items():
            if not isinstance(entries, list):
                # Already WARN+SEL-audited in the ``requested_explicit``
                # loop above (for explicit_hooks) or filtered out at
                # return-time of ``_autoimport_kiro_hooks`` (discovered
                # never contains non-list values).  Defensive continue.
                continue
            combined_user_hooks.setdefault(event, []).extend(entries)

    combined_user_hooks = _drop_refused_kiro_hook_events(combined_user_hooks)
    prior = config.get("hooks", {})
    config["hooks"] = _merge_kiro_hooks(prior, combined_user_hooks)

    after = sum(len(v) for v in config["hooks"].values() if isinstance(v, list))
    added = after - before
    agent_mod._sel_hooks_merged(requested_explicit, requested_autoimport, added)
