"""Denied-commands REST API — Settings > Security denied-commands surface.

The 6 CRUD endpoints let a user turn individual built-in denied commands on and
off, turn them all off at once, and add/edit/remove their own patterns. Every
built-in rule ships off. The state lives in the KEYSTONE file
``<config_dir>/denied_commands.json`` (on ``security._SENSITIVE_HOME_DIRS`` — the
agent cannot read OR write it), NOT in the agent-readable ``config.json``. The
file root IS the state object:

    {
      "enabled_ids": ["<builtin-rule-id>", ...],
      "disable_all": false,
      "disabled_ids": ["<builtin-rule-id>", ...],
      "user_added": [{"id": "user-xxxx", "pattern": "rm -rf /tmp/mine",
                      "enabled": true, "note": "use a scoped path instead"}],
      "scope": {"<rule id>": "normal" | "approve_for_me" | "trust" | "yolo"}
    }

``scope`` holds each rule's scope stop (``security.deny_scope``; set through
``deny_scope_route``): how far up the chat modes the rule's override card
shows. A rule that is on with no entry stops at its default.

``note`` is optional operator prose surfaced in the refusal when the rule fires,
so the caller reads remediation instead of a raw regex. It is metadata only: it
never participates in matching. The PATCH edits ``pattern`` and ``note`` through
the add's own checks, so an edit cannot store what an add refuses. Each
``user_added`` row of the snapshot also carries ``capped``, computed and never
stored: true when the matcher checks that pattern only within the first 2,000
characters of a command.

Mutations run under the shared config lock, write atomically (owner-only
before the payload is published), and emit a SEL audit entry (``ok`` on
success, ``denied`` on reject). A built-in rule is on while its id is in
``enabled_ids``, not in ``disabled_ids`` (an older file's opt-outs), and
``disable_all`` is false. Governance ``commands``-scope pins force a built-in
rule on even when the owner left it off, disabled it or set disable-all
(tightest-wins): a pinned rule cannot be turned off (409). A ceiling pin holds
for every session and counts as enabled in the snapshot; a pin from a profile
alone holds only for sessions bound to it, so its row shows the owner's own
choice and can still be turned on.

All file I/O is offloaded to a thread executor (``build_denied_commands_snapshot_async``
+ ``_write_denied_state``) so the async handlers never block the gateway event
loop. Every endpoint (GET + all mutations) returns the full refreshed snapshot.

The module is also the import path of three adjacent Security-page surfaces,
which live in sibling owners: the read-only governance policy viewer, the
per-app third-party trust grants (``/api/security/trusted-apps``) and the
registry owner-trust grants. App grants are the one write surface that targets
the agent-writable ``config.json`` rather than a keystone file — see the
section comment in ``security_trusted_apps`` for why that inversion is deliberate.
"""

from __future__ import annotations

import asyncio
import importlib as _importlib
import json
import logging
import re
import sys as _sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

from kiro_crew import _facade_mirror
from kiro_crew.config.loader import (
    denied_commands_path,
)
from kiro_crew.dashboard.handlers.agents import _get_config_lock
from kiro_crew.dashboard.handlers.security_audit import ConfigCorruptError, _audit, _run_off_loop
from kiro_crew.security import DENY_REASON_MATCH_PREFIX, edition_denied_rules

logger = logging.getLogger("kiro_crew.dashboard.handlers.security")

_MAX_PATTERN_LEN = 512
# Notes are prose, not regexes, and land in a refusal the agent reads inline, so
# they get their own (tighter) cap. A note is a one-line remediation hint; a
# paragraph would bury the pattern it annotates.
_MAX_NOTE_LEN = 200


def _read_denied_data() -> dict:
    """Read denied_commands.json, tolerant of a missing/corrupt file (``{}``).

    For the READ/snapshot path only — a corrupt file degrades to empty state so
    GET still renders. Mutations MUST use :func:`_read_denied_strict`. The file
    root IS the state object (``{enabled_ids, disable_all, disabled_ids, user_added}``).

    The read retries the Windows sharing violation a concurrent
    ``_write_denied_state`` replace causes (``loosening_provenance.read_regular_with_retry``), so a
    reader that lands in that window gets the file, not ``{}``. The rule
    toggle/delete pre-checks read through here off the event loop; folding that
    transient into ``{}`` would answer 404 "unknown user rule" for a rule that
    exists.

    The bytes are decoded as the gate decodes them
    (``hooks.load_denied_commands_state``): UTF-8 with or without a leading mark,
    or UTF-16 / UTF-32 as Windows PowerShell 5.1 saves a file by default.
    """
    from kiro_crew.config import loosening_provenance

    try:
        # Shows what the gate enforces: where the sandbox seals this keystone, a
        # tampered, deleted or unreadable file reads as the gateway-endorsed copy.
        content = loosening_provenance.reconciled_bytes(
            loosening_provenance.LEAF_DENIED_COMMANDS,
            denied_commands_path(),
            loosening_provenance.read_regular_with_retry,
        )
        if content is None:
            return {}
        loaded = json.loads(content.decode(json.detect_encoding(content)))
        return loaded if isinstance(loaded, dict) else {}
    except OSError:
        # A read that raises is not an empty file: show what the gate enforces,
        # which keeps the last rules it read rather than dropping them.
        logger.warning("denied_commands.json unreadable; showing the gate's state", exc_info=True)
        from kiro_crew.hooks import load_denied_commands_state

        return load_denied_commands_state()
    except (UnicodeDecodeError, json.JSONDecodeError):
        logger.warning("denied_commands.json unreadable/corrupt; treating as empty", exc_info=True)
        return {}


def _read_denied_strict() -> dict:
    """Read denied_commands.json for a MUTATION: raise on corrupt, ``{}`` if absent."""
    path = denied_commands_path()
    try:
        # Same sharing-violation retry as the tolerant reader: a transient
        # Windows read contention is not a corrupt file. Mutate what the gate
        # enforces, not a tampered file: where the namespace sandbox seals this
        # keystone, a direct in-sandbox rewrite or delete reads as the
        # gateway-endorsed copy, so this save cannot re-endorse it. See
        # loosening_provenance.reconciled_bytes.
        from kiro_crew.config import loosening_provenance

        content = loosening_provenance.reconciled_bytes(
            loosening_provenance.LEAF_DENIED_COMMANDS,
            path,
            loosening_provenance.read_regular_with_retry,
        )
        if content is None:
            return {}
    except OSError as exc:
        raise ConfigCorruptError(str(exc)) from exc
    try:
        # Decoded as the gate decodes it: UTF-8 with or without a leading mark, or
        # UTF-16 / UTF-32. Strict, so bytes that are not text still refuse the save.
        raw = content.decode(json.detect_encoding(content))
    except UnicodeDecodeError as exc:
        from kiro_crew.user_json import NOT_UTF8_REASON, wide_bom_reason

        reason = wide_bom_reason(content) or NOT_UTF8_REASON
        raise ConfigCorruptError(f"denied_commands.json cannot be decoded: {reason}") from exc
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigCorruptError(f"denied_commands.json is not valid JSON: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ConfigCorruptError("denied_commands.json top level is not a JSON object")
    return loaded


def _denied_state(data: dict) -> dict:
    """Normalize the denied_commands.json object with defaults filled.

    Defensive against a hand-edited file (mirrors ``HooksConfig.from_dict``):
    ``enabled_ids`` and ``disabled_ids`` are filtered to non-empty strings so a malformed entry (e.g.
    ``[{}]``) can't later raise ``TypeError: unhashable type: 'dict'`` when the
    snapshot builds ``set(...)``, and ``disable_all`` goes through
    ``_coerce_bool`` so a hand-typed ``"false"`` (truthy under plain ``bool()``)
    does not silently disable everything. Fail safe: unknown junk → False.

    *data* is the file root (the opt-out object itself), not a config wrapper.
    """
    from kiro_crew.hooks import _coerce_bool
    from kiro_crew.security.deny_scope import scope_map

    denied = data if isinstance(data, dict) else {}
    disabled_ids = denied.get("disabled_ids", [])
    if not isinstance(disabled_ids, list):
        disabled_ids = []
    enabled_ids = denied.get("enabled_ids", [])
    if not isinstance(enabled_ids, list):
        enabled_ids = []
    user_added = denied.get("user_added", [])
    return {
        "enabled_ids": [i for i in enabled_ids if isinstance(i, str) and i],
        "disable_all": _coerce_bool(denied.get("disable_all", False), default=False),
        "disabled_ids": [i for i in disabled_ids if isinstance(i, str) and i],
        "user_added": list(user_added) if isinstance(user_added, list) else [],
        # Each rule's scope stop (security.deny_scope), well-formed entries only.
        "scope": scope_map(denied),
        # This function REBUILDS the object rather than passing it through, so an
        # unlisted key is invisible to every consumer downstream. A new key must
        # be added here or it silently does nothing.
    }


def _user_rule_ids() -> set:
    """Set of existing user-rule ids, tolerant of malformed entries.

    A hand-edited file can hold a malformed ``user_added`` entry (e.g. ``{}``
    or one missing ``id``); those are skipped rather than raising ``KeyError`` —
    so an unknown id yields a clean 404, never a 500. Synchronous (reads the
    keystone file) — async handlers MUST use :func:`_user_rule_ids_async`.
    """
    ids = set()
    for u in _denied_state(_read_denied_data())["user_added"]:
        if isinstance(u, dict):
            uid = u.get("id")
            if isinstance(uid, str) and uid:
                ids.add(uid)
    return ids


async def _user_rule_ids_async() -> set:
    """`_user_rule_ids` off the event loop (keystone file read)."""
    return await _run_off_loop(_user_rule_ids)


async def _pinned_ids_for_snapshot_async() -> set:
    """`security.pinned_builtin_command_ids_for_snapshot` off the event loop.

    Walks the governance profile store (filesystem) — offloaded so a stalled FS
    cannot block the gateway loop from the builtin-toggle 409 check.
    """
    from kiro_crew.security import pinned_builtin_command_ids_for_snapshot

    return await _run_off_loop(pinned_builtin_command_ids_for_snapshot)


def owner_turned_on(state: dict) -> frozenset[str]:
    """The built-in rule ids the owner turned on in *state* (``_denied_state``'s result)."""
    from kiro_crew.security import owner_enabled_rule_ids

    return owner_enabled_rule_ids(state["enabled_ids"], state["disabled_ids"], state["disable_all"])


def visible_rule_ids(pinned: "set[str] | frozenset[str]", on: frozenset[str]) -> set[str]:
    """The ids to pass ``builtin_denied_rules`` so it lists every row the owner can act on.

    A pin-only compatibility row is listed while a governance pin names it, and
    also while the owner has it turned on (*on*, :func:`owner_turned_on`). The
    resolver enforces that opt-in in every session, so the row must stay listed,
    with a switch the owner can turn off, after the profile pin that first showed
    it is removed.
    """
    from kiro_crew.security.denied_rules import PIN_ONLY_DENIED_RULES

    return set(pinned) | {r.id for r in PIN_ONLY_DENIED_RULES if r.id in on}


def profile_only_rule_ids(rules, state) -> set[str]:
    """Ids of built-in rules the owner did not turn on that stay on only through a profile pin.

    *rules* are snapshot rows and *state* is ``_denied_state``'s result. The gate
    keeps a ceiling pin on for every session and a profile pin only for sessions
    bound to that profile, so the snapshot marks a rule pinned only by a profile
    with ``lock_reason`` ``profile``. Such a rule the owner did not turn on
    (:func:`owner_turned_on`) is not enforced everywhere, and is in this set.
    """
    on = owner_turned_on(state)
    return {
        rid for r in rules if r.get("lock_reason") == "profile" and (rid := r.get("id")) not in on
    }


def build_denied_commands_snapshot() -> dict:
    """Compute the full snapshot returned by every endpoint.

    ``enabled = floor-enforced OR pinned for every session OR (not disable_all
    AND id in enabled_ids AND id not in disabled_ids)``, so a rule ships off;
    ``governance_locked`` is true while any ceiling or profile pin exists;
    ``effective_count = #enabled builtins + #enabled user_added``.

    Each builtin carries an additive ``lock_reason`` discriminator so the UI can
    say WHY a rule is locked: ``"floor"`` (enforced by an always-on floor,
    never opt-out-able), ``"policy"`` (pinned for every session: the ceiling,
    or every pin-only row while a profile cannot load), ``"profile"`` (pinned
    only by a governance profile, so enforced only for sessions bound to it: the
    row shows the owner's own choice and the owner can turn it on, but not off),
    or ``None`` (freely toggleable). ``pinned`` stays true for any governance
    pin, ceiling or profile.
    """
    from kiro_crew.security import (
        _DenyMatcher,
        builtin_denied_rules,
        floor_enforced_builtin_command_ids,
        pinned_builtin_command_ids,
        pinned_builtin_command_ids_for_snapshot,
        unloadable_profile_pin_ids,
    )

    state = _denied_state(_read_denied_data())
    disable_all = state["disable_all"]
    on = owner_turned_on(state)
    # Snapshot is surface-agnostic → union pins across ALL profiles so a
    # profile-pinned rule is marked and its disable is refused (never a no-op
    # opt-out). The ENFORCEMENT gate uses the ctx-scoped pinned_builtin_command_ids
    # + bound-profile plane, so this display-only union does not widen enforcement.
    pinned = pinned_builtin_command_ids_for_snapshot()
    # The pins the gate adds for EVERY session (resolve_effective_denied_regexes):
    # the ceiling, plus every pin-only row while a profile cannot load. Only these
    # render forced on; a pin from a profile alone holds just for bound sessions.
    everywhere = (pinned_builtin_command_ids() | unloadable_profile_pin_ids()) & pinned
    floor_ids = floor_enforced_builtin_command_ids()

    builtins: list[dict] = []
    # Edition-contributed rules are listed in the SAME array so the panel's
    # category grouping, counts and toggles work with no frontend change. They
    # carry source="edition" so a consumer can tell them apart, and they are
    # never pinned or floor-enforced: a governance pin resolves a pattern to a
    # rule id against the static catalog only, so a pin cannot name one.
    catalog: list[tuple[dict, bool]] = [
        (r, False) for r in builtin_denied_rules(visible_rule_ids(pinned, on))
    ]
    catalog += [
        (
            {
                "id": r.id,
                "pattern": r.pattern,
                "category": r.category,
                "description": r.description,
            },
            True,
        )
        for r in edition_denied_rules()
    ]
    for rule, from_edition in catalog:
        rid = rule["id"]
        is_pinned = (not from_edition) and rid in pinned
        is_floor = (not from_edition) and rid in floor_ids
        # Floor-enforced rules render forced-on whatever the file says (an id in
        # disabled_ids persisted before the toggle rejected it, or no enabled_ids):
        # the floor consults no keystone state, so honesty requires enabled=true.
        is_everywhere = is_pinned and rid in everywhere
        enabled = is_everywhere or is_floor or rid in on
        # "floor" wins over "policy": the floor holds even if every governance
        # pin were removed, so it is the stronger (and always-true) reason.
        lock_reason: str | None
        if is_floor:
            lock_reason = "floor"
        elif is_everywhere:
            lock_reason = "policy"
        elif is_pinned:
            lock_reason = "profile"
        else:
            lock_reason = None
        builtins.append(
            {
                "id": rid,
                "pattern": rule["pattern"],
                "category": rule["category"],
                "description": rule["description"],
                "enabled": enabled,
                "pinned": is_pinned,
                "lock_reason": lock_reason,
                "source": "edition" if from_edition else "builtin",
            }
        )

    from kiro_crew.hooks import _coerce_bool

    user_added: list[dict] = []
    for entry in state["user_added"]:
        if not isinstance(entry, dict):
            continue
        user_added.append(
            {
                "id": str(entry.get("id", "")),
                "pattern": str(entry.get("pattern", "")),
                # _coerce_bool (not bool()): a hand-typed "enabled": "false" is
                # truthy under bool(); mirror from_dict so the snapshot's enabled
                # flag matches what the gate actually enforces.
                "enabled": _coerce_bool(entry.get("enabled", True), default=True),
                # This serializer is an ALLOWLIST rebuild, not a passthrough — a
                # key absent here is stored on disk but invisible to every
                # endpoint, so the Settings row could never render the note.
                "note": str(entry.get("note", "") or ""),
                # The matcher's own engine choice, built uncached: a capped rule
                # matches only within the first 2,000 characters of a command, so
                # the row must not read as enforcing over the whole of it.
                "capped": _DenyMatcher(str(entry.get("pattern", "")))._bounded,
            }
        )

    from kiro_crew.dashboard.handlers.deny_scope_route import add_scope_fields

    add_scope_fields(builtins, user_added, state)
    effective_count = sum(1 for b in builtins if b["enabled"]) + sum(
        1 for u in user_added if u["enabled"]
    )
    return {
        "builtins": builtins,
        "user_added": user_added,
        "disable_all": disable_all,
        "effective_count": effective_count,
        "governance_locked": bool(pinned),
    }


def count_effective_denied_commands() -> int:
    """Return the number of effectively-enabled denied commands (builtins + user).

    Synchronous — reads the keystone file + governance profiles. Async callers on
    the gateway event loop MUST offload it (see ``build_denied_commands_snapshot_async``).
    """
    snapshot = build_denied_commands_snapshot()
    return snapshot["effective_count"]


async def build_denied_commands_snapshot_async() -> dict:
    """Build the snapshot off the event loop.

    ``build_denied_commands_snapshot`` reads ``denied_commands.json`` and walks
    the governance profile store — blocking filesystem I/O. Running it inline in
    an async handler would stall aiohttp's sole event loop (and every heartbeat)
    on a slow/stalled FS, so it is offloaded to the default thread executor.
    """
    return await asyncio.get_running_loop().run_in_executor(None, build_denied_commands_snapshot)


async def _snapshot_response() -> web.Response:
    return web.json_response(await build_denied_commands_snapshot_async())


async def _write_denied_state(
    mutate, *, resolving_pending: bool = False, unsynced: list[str] | None = None
) -> dict:
    """Read-modify-write the keystone ``denied_commands.json`` atomically.

    ``mutate(denied: dict) -> None`` edits the opt-out object (the file root) in
    place. Runs under the shared config lock and, from read to publish, the file's
    cross-process sidecar lock (``denied_commands.json.lock``), so the gateway and
    the ``kirocrew security ssh-ports`` CLI never lose each other's update. Returns
    the updated object so the
    caller can hot-reload the live HookManager. *resolving_pending* is True only for the
    owner's Apply or Discard of a pending change; any other save of a pending file
    raises ``PendingEditBlocksSave`` before anything is written. The file is locked
    down to the owner only on every write: 0600 on POSIX and an owner-only DACL on Windows.
    The lockdown is applied to the temp file before any content reaches it, so
    the keystone never exists in a world-readable file. A directory sync the disk
    refused after the file was replaced is logged and, when *unsynced* is given,
    appended to it (the path), so the caller can tell the owner the change may not
    survive a power loss.

    The blocking read-modify-write (disk read, JSON (de)serialize, atomic
    replace) runs in a thread executor so it never stalls the gateway event
    loop; the async config lock still serializes concurrent mutations.
    """
    from kiro_crew.atomic_write import atomic_write, fsync_dir, text_bytes

    path: Path = denied_commands_path()

    def _read_modify_write() -> dict:
        from kiro_crew.config.loader_document import _config_write_lock, _lock_target

        # The asyncio lock serializes one process only; the CLI writes this file from
        # another, so the whole read-modify-publish holds the file's sidecar lock too.
        with _config_write_lock(_lock_target(path)):
            return _read_modify_write_locked()

    def _read_modify_write_locked() -> dict:
        from kiro_crew.config import loosening_provenance

        if not resolving_pending:
            # Before the read: a stale endorsed copy must not be published over an Apply.
            loosening_provenance.refuse_save_if_pending(loosening_provenance.LEAF_DENIED_COMMANDS)
        denied = _read_denied_strict()
        mutate(denied)
        payload = text_bytes(json.dumps(denied, indent=2) + "\n")
        # Endorse these exact bytes BEFORE the rename publishes them, so
        # load_denied_commands_state keeps this opt-out and drops one written directly
        # inside a sandbox (the per-file read-only bind stops covering this file after
        # the rename), and nothing landed on the name around the rename is endorsed.
        # The same bytes are published, so the copy equals the file on every platform.
        with loosening_provenance.endorsing(
            loosening_provenance.LEAF_DENIED_COMMANDS,
            payload,
            resolving_pending=resolving_pending,
        ):
            # atomic_write(..., restrict_to_owner=True) refuses a linked parent
            # before it mkdir's, then locks the temp. A mkdir here would walk
            # through a planted link and create dirs under its target first.
            atomic_write(path, payload, restrict_to_owner=True, fsync=True)
        # The gate's fallback for a read that raises must reflect this save, which
        # is in place now, before the directory sync can raise.
        from kiro_crew import hooks as hooks_mod

        hooks_mod.record_denied_state_save(path, json.dumps(denied))
        # Durable before the gate reloads it and the change is answered (the name
        # too). The file is already in place and in force, so a sync the disk
        # refused is not raised: the answer never reports a failure for a change
        # the gate already follows. It is logged and handed to the caller, which
        # tells the owner the change may not be saved.
        try:
            fsync_dir(path.parent)
        except OSError:
            logger.warning(
                "could not sync %s; the denied-commands change may not be durable",
                path.parent,
                exc_info=True,
            )
            if unsynced is not None:
                unsynced.append(str(path))
        return denied

    async with _get_config_lock():
        # ConfigCorruptError raised in the executor propagates through await.
        return await asyncio.get_running_loop().run_in_executor(None, _read_modify_write)


def _reload_live_hooks(request: web.Request, denied_state: dict) -> None:
    """Hot-reload the running HookManager so the opt-out takes effect NOW.

    The PreToolUse gate reads ``HookManager._config`` (built at gateway boot). The
    manager that watches config reads the file again itself at its next deny-set
    read (``HookManager._follow_denied_file``); this refresh applies a
    Settings>Security change at once, on whichever manager the dashboard holds.
    The live manager's existing flat hook keys are preserved; only the
    denied-command opt-out fields are replaced from *denied_state* (the keystone
    file's new content). Best-effort: a missing context builder (e.g. in a unit
    test harness) is a no-op.
    """
    from kiro_crew.hooks import HooksConfig, splice_denied_commands

    try:
        state = request.app["state"]
        builder = getattr(state, "context_builder", None)
        manager = getattr(builder, "hooks", None)
        if manager is None:
            return
        # Splice ONLY the opt-out fields from the keystone state onto the live config
        # so the flat hook keys (auto_replies, transforms, auto_approve_tools, …) are
        # not lost. Same helper the config.json hooks reload uses from the other
        # side, so neither write reverts the other's half.
        current = getattr(manager, "_config", None)
        base = current if isinstance(current, HooksConfig) else HooksConfig()
        manager.reload(splice_denied_commands(base, denied_state))
    except Exception:
        logger.warning(
            "failed to hot-reload HookManager after denied-commands change", exc_info=True
        )


async def _apply_mutation(request: web.Request, op: str, mutate) -> web.Response | None:
    """Run a mutation + write; on a corrupt denied_commands.json return 500.

    Returns ``None`` on success (caller then returns the snapshot), or a 500
    ``web.Response`` when the file is corrupt — so we never overwrite a
    populated-but-unparseable opt-out file. On success the live HookManager is
    hot-reloaded so the change enforces without a restart.
    """
    from kiro_crew.config.loader import PendingEditBlocksSave

    unsynced: list[str] = []
    try:
        denied_state = await _write_denied_state(mutate, unsynced=unsynced)
    except PendingEditBlocksSave as exc:
        _audit(request, operation=op, outcome="denied", resources="file_pending_review")
        return web.json_response({"error": str(exc), "code": exc.code}, status=409)
    except ConfigCorruptError as exc:
        _audit(request, operation=op, outcome="denied", resources="config_corrupt")
        logger.error("refusing denied-commands mutation: %s", exc)
        return web.json_response(
            {"error": "denied_commands.json is corrupt; fix it before changing security settings"},
            status=500,
        )
    _reload_live_hooks(request, denied_state)
    if unsynced:
        _notify_not_saved(request)
    return None


def _notify_not_saved(request: web.Request) -> None:
    """Tell the owner a denied-commands change is in force but may not survive a power loss."""
    from kiro_crew.kept_grants import NOT_SAVED

    try:
        request.app["state"].notify(
            "safety", "A denied-command change may not be saved to disk", NOT_SAVED
        )
    except Exception:
        logger.warning("could not show the denied-commands not-saved notice", exc_info=True)


# ── GET ──


async def api_denied_commands_list(request: web.Request) -> web.Response:
    """GET /api/security/denied-commands — full snapshot (no audit; read)."""
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "denied_commands.list")
    if denied is not None:
        return denied
    return await _snapshot_response()


# ── builtin toggle ──


async def api_denied_command_builtin_toggle(request: web.Request) -> web.Response:
    """PATCH /api/security/denied-commands/builtins/{id} — {enabled: bool}."""
    from kiro_crew.security import (
        builtin_denied_rules,
        edition_denied_rules,
        floor_enforced_builtin_command_ids,
    )

    op = "security.denied_commands.builtin_toggle"

    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    rule_id = request.match_info["id"]
    try:
        body = await request.json()
    except Exception:
        _audit(request, operation=op, outcome="denied", resources=f"{rule_id}=invalid_json")
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)

    # A valid-but-non-object body (e.g. `[]`) must yield a clean 400, not a 500.
    if not isinstance(body, dict):
        body = {}
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        _audit(request, operation=op, outcome="denied", resources=f"{rule_id}=bad_type")
        return web.json_response({"error": "enabled must be a boolean"}, status=400)

    # Union the edition-contributed ids: a rule listed in the panel must be
    # toggleable there, or the UI offers a switch the API 404s.
    # Resolve profile pins off-loop once, for both visibility and the policy lock.
    pinned = await _pinned_ids_for_snapshot_async()
    # A pin-only row the owner turned on stays listed after its pin goes, so it
    # stays toggleable here too: the owner can turn off what they turned on.
    on = await _run_off_loop(lambda: owner_turned_on(_denied_state(_read_denied_data())))
    known_ids = {r["id"] for r in builtin_denied_rules(visible_rule_ids(pinned, on))} | {
        r.id for r in edition_denied_rules()
    }
    if rule_id not in known_ids:
        _audit(request, operation=op, outcome="denied", resources=f"{rule_id}=unknown")
        return web.json_response({"error": "unknown builtin rule"}, status=404)

    # Floor-enforced rules (the always-on git-publish and environment-credential
    # floors) are never opt-out-able:
    # a disable must be rejected here, before any state write, or the write
    # records a choice nothing ever reads (silent no-op opt-out). Enabling stays a
    # harmless write below. Pure set lookup — no FS, safe on the event loop.
    if not enabled and rule_id in floor_enforced_builtin_command_ids():
        _audit(request, operation=op, outcome="denied", resources=f"{rule_id}=floor_enforced")
        return web.json_response(
            {
                "error": "rule is enforced by an always-on security floor and cannot be disabled",
                "code": "floor_enforced",
            },
            status=409,
        )

    # Snapshot-scoped (all-profile union) to match what the UI renders locked:
    # a rule shown pinned must reject a disable with 409, not silently 200.
    # Offloaded — walks the governance profile store (FS) off the event loop.
    if not enabled and rule_id in pinned:
        _audit(request, operation=op, outcome="denied", resources=f"{rule_id}=pinned")
        return web.json_response(
            {"error": "rule is enforced by governance policy and cannot be disabled"},
            status=409,
        )

    def _mutate(denied: dict) -> None:
        # A rule is on only while ``enabled_ids`` names it, so the toggle writes
        # that list. Turning a rule on also drops it from ``disabled_ids``, where an
        # older file's opt-out would otherwise keep it off.
        current = denied.get("enabled_ids")
        current = list(current) if isinstance(current, list) else []
        if enabled:
            if rule_id not in current:
                current.append(rule_id)
            opted_out = denied.get("disabled_ids")
            if isinstance(opted_out, list) and rule_id in opted_out:
                denied["disabled_ids"] = [rid for rid in opted_out if rid != rule_id]
        else:
            current = [rid for rid in current if rid != rule_id]
        denied["enabled_ids"] = current

    err = await _apply_mutation(request, op, _mutate)
    if err is not None:
        return err
    _audit(request, operation=op, outcome="ok", resources=f"{rule_id}={enabled}")
    return await _snapshot_response()


# ── disable-all ──


async def api_denied_commands_disable_all(request: web.Request) -> web.Response:
    """PATCH /api/security/denied-commands/disable-all — {value: bool}."""
    op = "security.denied_commands.disable_all"

    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        _audit(request, operation=op, outcome="denied", resources="invalid_json")
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)

    if not isinstance(body, dict):
        body = {}
    value = body.get("value")
    if not isinstance(value, bool):
        _audit(request, operation=op, outcome="denied", resources="bad_type")
        return web.json_response({"error": "value must be a boolean"}, status=400)

    def _mutate(denied: dict) -> None:
        denied["disable_all"] = value

    err = await _apply_mutation(request, op, _mutate)
    if err is not None:
        return err
    _audit(request, operation=op, outcome="ok", resources=str(value))
    return await _snapshot_response()


# ── user add ──


def _reject_user_pattern(
    request: web.Request, op: str, pattern: object, subject: str = ""
) -> web.Response | None:
    """The 400 for a custom deny pattern the gate must never store, else ``None``.

    Shared by the add and the edit, so an edit cannot store a pattern an add
    refuses. ``subject`` prefixes the audit resource (the edit's ``<id>=``).
    """
    problem = _user_pattern_problem(pattern)
    if problem is None:
        return None
    resource, error = problem
    _audit(request, operation=op, outcome="denied", resources=f"{subject}{resource}")
    return web.json_response({"error": error}, status=400)


def _user_pattern_problem(pattern: object) -> tuple[str, str] | None:
    """``(audit resource, reason)`` for a custom deny pattern the gate must never
    store, else ``None``. The one rule behind the add, the edit and the Settings
    review of a hand-edited ``denied_commands.json`` (:func:`denied_edit_problem`).
    """
    if not isinstance(pattern, str) or not pattern.strip():
        return "empty", "pattern must be a non-empty string"
    if len(pattern) > _MAX_PATTERN_LEN:
        return "oversize", f"pattern must be at most {_MAX_PATTERN_LEN} characters"
    try:
        re.compile(pattern)
    except re.error as exc:
        return "bad_regex", f"invalid regex: {exc}"

    # Reject catastrophic-backtracking (ReDoS) patterns before they can enter the
    # effective set: the gate runs user regexes synchronously on the event loop,
    # so an unsafe pattern like ``(a+)+$`` would freeze the gateway.
    from kiro_crew.security import (
        _DANGEROUS_AWS_FLAG_RUN,
        _LINEARIZED_AWS_FLAG_RUN,
        _has_top_level_alternation,
        _redos_prone,
        is_safe_user_regex,
    )

    if not is_safe_user_regex(pattern):
        # ``is_safe_user_regex`` also refuses a top-level alternation, which has no
        # backtracking risk: name that cause and the remedy its docstring gives.
        if _has_top_level_alternation(pattern) and not _redos_prone(pattern):
            return "top_level_alternation", (
                "pattern rejected: a top-level alternation such as a|b is not"
                " accepted; add each alternative as its own rule"
            )
        error = "pattern rejected: unsafe (catastrophic-backtracking) regex"
        # A user who copies a built-in pattern and tweaks it embeds the dangerous
        # flag-run fragment verbatim and hits a dead end: the fragment is exempt
        # from the backtracking check only as part of a COMPLETE built-in pattern
        # (the scrub in ``is_safe_user_regex`` is builtin-gated), and a complete
        # built-in never reaches this branch, so any pattern here is
        # user-authored. Name the fragment so the trigger is self-explanatory --
        # but only when it really is the trigger: the hint is emitted only if
        # the pattern with both fragments scrubbed would pass, mirroring the
        # builtin scrub (the linearized form is checked too for symmetry with
        # it). ``is_safe_user_regex`` returns False on a non-compiling residue,
        # so a misleading hint fails safe to the generic message.
        embedded = next(
            (
                frag
                for frag in (_DANGEROUS_AWS_FLAG_RUN, _LINEARIZED_AWS_FLAG_RUN)
                if frag in pattern
            ),
            None,
        )
        if embedded is not None:
            scrubbed = pattern.replace(_DANGEROUS_AWS_FLAG_RUN, "").replace(
                _LINEARIZED_AWS_FLAG_RUN, ""
            )
            if is_safe_user_regex(scrubbed):
                error += (
                    f"; the embedded built-in flag-run fragment '{embedded}' is"
                    " the trigger. It is exempt only inside a complete built-in"
                    " pattern, so remove or rewrite that fragment"
                )
        return "redos_unsafe", error
    return None


def _clean_user_note(
    request: web.Request, op: str, note_raw: object, subject: str = ""
) -> tuple[str, web.Response | None]:
    """A custom deny's note collapsed to one line, or ``("", <the 400>)``.

    Shared by the add and the edit, like :func:`_reject_user_pattern`.
    """
    note, problem = _user_note_check(note_raw)
    if problem is None:
        return note, None
    resource, error, code = problem
    _audit(request, operation=op, outcome="denied", resources=f"{subject}{resource}")
    return "", web.json_response({"error": error, "code": code}, status=400)


def _user_note_check(note_raw: object) -> tuple[str, tuple[str, str, str] | None]:
    """A custom deny's note collapsed to one line, or ``("", (resource, reason, code))``.

    The one rule behind :func:`_clean_user_note` and :func:`denied_edit_problem`.
    """
    # A wrong-typed note is a 400, matching how ``pattern`` is handled rather
    # than silently dropping input the caller believes it supplied.
    if not isinstance(note_raw, str):
        return "", ("note_bad_type", "note must be a string", "note_not_a_string")
    # Newlines would forge extra lines in the refusal, where the first line is a
    # parsed contract (RecoveryCard's per-line POLICY_RE). Collapse rather than
    # reject: the intent is unambiguous and a 400 over whitespace is hostile.
    note = " ".join(note_raw.split())
    if len(note) > _MAX_NOTE_LEN:
        return "", (
            "note_oversize",
            f"note must be at most {_MAX_NOTE_LEN} characters",
            "note_too_long",
        )
    # The note is emitted on its own line of the refusal, and RecoveryCard parses
    # refusals with a GLOBAL per-line regex — so a note carrying the refusal
    # prefix would be read as a second, fabricated deny pattern. Pasting a
    # refusal you just saw into this field is a natural thing to do, so reject it
    # with a real error rather than silently mangling the text. Guard on the
    # COLON-terminated form: the regex makes the space after the colon optional,
    # so "…policy:forged" parses as a refusal line without matching the emitted
    # prefix.
    if DENY_REASON_MATCH_PREFIX in note:
        return "", (
            "note_forges_reason",
            f"note must not contain {DENY_REASON_MATCH_PREFIX!r}",
            "note_forges_reason",
        )
    return note, None


def denied_edit_problem(endorsed: dict, edited: dict) -> str | None:
    """Why a hand edit of ``denied_commands.json`` cannot be applied, else ``None``.

    Applies the save routes' own rules to what the edit CHANGES against *endorsed*
    (the version in force), the way each route judges only the field it sets:
    ``disable_all`` must be a boolean (the disable-all PATCH); ``enabled_ids`` and
    ``disabled_ids`` must be lists of rule ids; a newly disabled built-in may not be
    floor-enforced or governance-pinned (the builtin toggle's 409s). Dropping such a
    rule from ``enabled_ids`` is not refused: a floor rule and a ceiling-pinned rule
    stay on whatever the list says, but a rule pinned only by a governance profile
    then holds only for sessions bound to that profile, where the toggle would
    answer 409. That hand edit is reviewed like any other. Every new or changed
    custom rule needs a non-empty string ``id`` unique in the file, a pattern the
    add accepts, a string note the add accepts and a boolean ``enabled``. Notes are collapsed to one line in *edited* as the add stores them.
    Synchronous: the pin check walks the governance profile store.
    """
    from kiro_crew.security import (
        floor_enforced_builtin_command_ids,
        pinned_builtin_command_ids_for_snapshot,
    )
    from kiro_crew.user_json import strict_json_equal

    # Type-strict: ``1`` is not the ``true`` in force, so it is a change to judge.
    if "disable_all" in edited and not strict_json_equal(
        edited.get("disable_all"), endorsed.get("disable_all")
    ):
        if not isinstance(edited["disable_all"], bool):
            return "disable_all must be a boolean"
    turned_on = edited.get("enabled_ids", [])
    if not isinstance(turned_on, list) or not all(isinstance(i, str) for i in turned_on):
        return "enabled_ids must be a list of rule ids"
    disabled = edited.get("disabled_ids", [])
    if not isinstance(disabled, list) or not all(isinstance(i, str) for i in disabled):
        return "disabled_ids must be a list of rule ids"
    before = endorsed.get("disabled_ids")
    newly = set(disabled) - {
        i for i in (before if isinstance(before, list) else []) if isinstance(i, str)
    }
    if newly & floor_enforced_builtin_command_ids():
        return "a rule enforced by an always-on security floor cannot be disabled"
    if newly & pinned_builtin_command_ids_for_snapshot():
        return "a rule enforced by governance policy cannot be disabled"
    from kiro_crew.security.deny_scope import ON_STOPS

    scope = edited.get("scope", {})
    if not isinstance(scope, dict) or not all(
        isinstance(k, str) and k and isinstance(v, str) and v in ON_STOPS for k, v in scope.items()
    ):
        return "scope must map rule ids to " + ", ".join(sorted(ON_STOPS))
    rules = edited.get("user_added", [])
    if not isinstance(rules, list):
        return "user_added must be a list of rules"
    prior = endorsed.get("user_added")
    unchanged = [r for r in prior if isinstance(r, dict)] if isinstance(prior, list) else []
    ids: set[str] = set()
    for rule in rules:
        if not isinstance(rule, dict):
            return "each custom rule must be an object"
        rid = rule.get("id")
        if not isinstance(rid, str) or not rid:
            return "each custom rule needs a non-empty string id"
        if rid in ids:
            return f"custom rule id {rid!r} is used twice"
        ids.add(rid)
        if any(strict_json_equal(rule, kept) for kept in unchanged):
            continue
        problem = _user_pattern_problem(rule.get("pattern"))
        if problem is not None:
            return f"custom rule {rid!r}: {problem[1]}"
        note, note_problem = _user_note_check(rule.get("note", ""))
        if note_problem is not None:
            return f"custom rule {rid!r}: {note_problem[1]}"
        if not isinstance(rule.get("enabled", True), bool):
            return f"custom rule {rid!r}: enabled must be a boolean"
        if "note" in rule:
            rule["note"] = note
    return None


async def api_denied_command_user_add(request: web.Request) -> web.Response:
    """POST /api/security/denied-commands/user — {pattern: str, note?: str}."""
    op = "security.denied_commands.user_add"

    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        _audit(request, operation=op, outcome="denied", resources="invalid_json")
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)

    if not isinstance(body, dict):
        body = {}
    pattern = body.get("pattern")
    rejected = _reject_user_pattern(request, op, pattern)
    if rejected is not None:
        return rejected
    # An absent note is the norm (and the pre-existing shape), so it reads as empty.
    note, rejected = _clean_user_note(request, op, body.get("note", ""))
    if rejected is not None:
        return rejected

    rule_id = "user-" + uuid.uuid4().hex[:12]

    def _mutate(denied: dict) -> None:
        current = denied.get("user_added")
        current = list(current) if isinstance(current, list) else []
        current.append({"id": rule_id, "pattern": pattern, "enabled": True, "note": note})
        denied["user_added"] = current

    err = await _apply_mutation(request, op, _mutate)
    if err is not None:
        return err
    _audit(request, operation=op, outcome="ok", resources=f"{rule_id}={pattern}")
    return await _snapshot_response()


# ── user toggle / delete ──


async def api_denied_command_user_toggle(request: web.Request) -> web.Response:
    """PATCH /api/security/denied-commands/user/{id} — {enabled?, pattern?, note?}.

    Sets only the fields the body carries; a body with none of them is refused
    as a missing ``enabled``. ``pattern`` and ``note`` pass the add's own checks.
    """
    op = "security.denied_commands.user_toggle"

    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    rule_id = request.match_info["id"]
    try:
        body = await request.json()
    except Exception:
        _audit(request, operation=op, outcome="denied", resources=f"{rule_id}=invalid_json")
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)

    # A valid-but-non-object body (e.g. `[]`) must yield a clean 400, not a 500.
    if not isinstance(body, dict):
        body = {}
    changes: dict[str, object] = {}
    if "pattern" in body:
        rejected = _reject_user_pattern(request, op, body["pattern"], f"{rule_id}=")
        if rejected is not None:
            return rejected
        changes["pattern"] = body["pattern"]
    if "note" in body:
        note, rejected = _clean_user_note(request, op, body["note"], f"{rule_id}=")
        if rejected is not None:
            return rejected
        changes["note"] = note
    if "enabled" in body or not changes:
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            _audit(request, operation=op, outcome="denied", resources=f"{rule_id}=bad_type")
            return web.json_response({"error": "enabled must be a boolean"}, status=400)
        changes["enabled"] = enabled

    if rule_id not in await _user_rule_ids_async():
        _audit(request, operation=op, outcome="denied", resources=f"{rule_id}=unknown")
        return web.json_response({"error": "unknown user rule"}, status=404)

    def _mutate(denied: dict) -> None:
        entries = denied.get("user_added", [])
        if not isinstance(entries, list):
            return
        for entry in entries:
            if isinstance(entry, dict) and entry.get("id") == rule_id:
                entry.update(changes)

    err = await _apply_mutation(request, op, _mutate)
    if err is not None:
        return err
    resources = f"{rule_id}={json.dumps(changes, sort_keys=True)}"
    _audit(request, operation=op, outcome="ok", resources=resources)
    return await _snapshot_response()


async def api_denied_command_user_delete(request: web.Request) -> web.Response:
    """DELETE /api/security/denied-commands/user/{id}."""
    op = "security.denied_commands.user_delete"

    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    rule_id = request.match_info["id"]

    if rule_id not in await _user_rule_ids_async():
        _audit(request, operation=op, outcome="denied", resources=f"{rule_id}=unknown")
        return web.json_response({"error": "unknown user rule"}, status=404)
    from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard
    from kiro_crew.security.deny_scope import scope_map

    # A card's Undo deletes the rule only as its apply left it, read under the lock.
    expected = undo_guard.expected_fingerprint(request)

    def _mutate(denied: dict) -> None:
        current = denied.get("user_added", [])
        if not isinstance(current, list):
            current = []
        scope = scope_map(denied).get(rule_id, "")
        if expected is not None and not any(
            isinstance(e, dict)
            and e.get("id") == rule_id
            and undo_guard.denied_rule_fingerprint(e, scope) == expected
            for e in current
        ):
            raise undo_guard.UndoTargetChanged(rule_id)
        denied["user_added"] = [
            e for e in current if not (isinstance(e, dict) and e.get("id") == rule_id)
        ]

    try:
        err = await _apply_mutation(request, op, _mutate)
    except undo_guard.UndoTargetChanged:
        _audit(request, operation=op, outcome="denied", resources=f"{rule_id}=changed_since_apply")
        return undo_guard.changed_since_apply()
    if err is not None:
        return err
    _audit(request, operation=op, outcome="ok", resources=rule_id)
    return await _snapshot_response()


if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.dashboard.handlers.security_audit import (  # noqa: F401
        _sel,
    )
    from kiro_crew.dashboard.handlers.security_governance_policy import (  # noqa: F401
        _distribution_posture,
        _other_bound_surfaces,
        _serialize_control,
        _serialize_ruleset,
        _surface_scope_note,
        api_governance_policy,
        build_governance_policy_snapshot,
        build_governance_policy_snapshot_async,
    )
    from kiro_crew.dashboard.handlers.security_trusted_apps import (  # noqa: F401
        _TRUST_SETTING_NAMES,
        TrustSettingOverlayOwned,
        _apply_allow_all,
        _blanket_fence_apps,
        _mutate_agent_config,
        _overlay_owned_trust_settings,
        _preflight_agent_config_mutable,
        _stop_apps_running_on_blanket_trust,
        _trusted_apps_response,
        _trusted_list,
        _trusted_list_raw,
        _trusted_local_list_raw,
        _trusted_repositories_raw,
        api_trusted_app_grant,
        api_trusted_app_revoke,
        api_trusted_apps_allow_all,
        api_trusted_apps_list,
        build_trusted_apps_snapshot,
        build_trusted_apps_snapshot_async,
    )
    from kiro_crew.dashboard.handlers.security_trusted_registries import (  # noqa: F401
        _expire_registry_index_cache,
        _matching_operator_registry,
        _operator_registry_rows,
        _registry_served_state,
        _served_state_for_key,
        _trusted_registries_response,
        _trusted_registry_repo_from_body,
        api_trusted_registries_list,
        api_trusted_registry_grant,
        api_trusted_registry_revoke,
        build_trusted_registries_snapshot,
    )


if TYPE_CHECKING:  # names it serves from outside the family, from their homes
    from kiro_crew.apps.execution import (  # noqa: F401
        APP_NAME_RE,
        _repository_grant_denied_for_binding,
        builtin_app_names,
        trusted_app_names,
    )
    from kiro_crew.apps.manager import (  # noqa: F401
        disable_app,
        get_app,
        list_apps,
    )
    from kiro_crew.apps.official_catalog import (  # noqa: F401
        CatalogUnavailable,
    )
    from kiro_crew.apps.registry import (  # noqa: F401
        _entry_git_url,
        _expire_cache_file,
        _external_registry_cache_identity,
        _external_registry_cache_path,
        _git_target_is_unsupported,
        _git_url_host,
        _grant_repository,
        _is_supported_registry_transport,
        _pinned_registries,
        _same_git_target,
        _strip_git_target_userinfo,
        get_registry_app,
        resolve_installed_trust_repository,
    )
    from kiro_crew.apps.routes import (  # noqa: F401
        app_lifecycle_lock,
    )
    from kiro_crew.apps.teardown import (  # noqa: F401
        run_on_disable,
        teardown_app_runtime,
    )
    from kiro_crew.config.loader import (  # noqa: F401
        ConfigReadError,
        KiroCrewConfig,
        _invalidate_config_cache,
        config_local_path,
        config_path,
        read_config_text,
        read_endorsed_config_text,
        update_config_locked,
    )
    from kiro_crew.edition_locks import (  # noqa: F401
        POLICY_ONLY_SCOPES,
    )
    from kiro_crew.executors import (  # noqa: F401
        governance_executor,
    )
    from kiro_crew.platform.context import (  # noqa: F401
        current_context,
    )
    from kiro_crew.platform.governance import (  # noqa: F401
        _SCOPE_ALIASES,
        CAPABILITY,
        ORDINAL,
        RULESET,
        SCOPE_CATALOG,
        SCOPEDMAP,
        CapabilityGate,
        GovernanceCeiling,
        OrdinalControl,
        ScopedMap,
        ScopedRuleset,
        _AndRuleset,
        _compose_controls,
        policy_level_control,
    )
    from kiro_crew.platform.governance_profiles import (  # noqa: F401
        HOST_SESSION_KEY,
        bound_surfaces,
        fallback_profile_names,
        resolve_active_scope,
        unknown_profile_scopes,
    )


# This module is the facade of the Settings > Security API handlers: every name is
# reached through it as ``kiro_crew.dashboard.handlers.security.<name>``. A read is
# served by the owner that binds the name, and a write -- ``monkeypatch.setattr``,
# ``mock.patch`` -- reaches every owner holding it (:mod:`kiro_crew._facade_mirror`).
# Owners never import this module. The denied-commands surface above stays here. New
# work goes to the owner of its responsibility:
#
#   ``security_audit`` -- the SEL audit and the write-path pieces the write endpoints share
#   ``security_trusted_apps`` -- per-app third-party trust grants
#   ``security_governance_policy`` -- the read-only governance policy viewer
#   ``security_trusted_registries`` -- registry owner-trust grants
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.dashboard.handlers.security_audit",
    "kiro_crew.dashboard.handlers.security_trusted_apps",
    "kiro_crew.dashboard.handlers.security_governance_policy",
    "kiro_crew.dashboard.handlers.security_trusted_registries",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
