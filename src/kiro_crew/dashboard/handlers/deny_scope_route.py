"""Settings > Security > Denied commands: each rule's scope stop, and Set all rules.

A rule's stop (``security.deny_scope``) says how far up the chat modes it
reaches. ``PATCH /api/security/denied-commands/scope`` with
``{"scope": <stop>, "ids": [<rule id>, ...]}`` moves the named rules; with no
``ids`` it moves every rule that is on and has a stop ("Set all rules"; to
``off`` it turns every rule with a stop off, and a rule left off stays off for
any other stop). ``off``
turns a rule off the way its switch always did (``enabled_ids`` for a built-in,
``enabled`` for a custom rule); any other stop turns it on and records the stop
under ``scope`` in the keystone ``denied_commands.json``.

A rule with no override card has no stop (``scope_fixed`` in the snapshot): an
always-on floor, a governance pin, a self-guard rule (self-protection or
credential exfiltration) and a companion overlay pattern refuse in every mode
whatever a stop would say. Naming one answers 409, and Set all rules skips it.

A rule held for a person (``deny_scope.held_for_a_person``) sits at YOLO while it is
on, and any other rule at Trust or lower: naming a held rule with another stop than
``off`` or ``yolo`` answers 409 ``held_rule``, a YOLO pick for any other rule reads
back as Trust, and the snapshot names each row's bounds as ``scope_min`` and
``scope_max``.

An organisation's policy minimum (``deny_scope.policy_min_stop``, the policy's
``deny_rule_min_stop``) holds a rule that is on at that stop or higher:
naming a rule with a lower stop other than ``off`` answers 409
``policy_min_stop``, and Set all rules raises each rule to its minimum.
The write takes the same lock, endorsement and pending-edit refusal as every
other denied-commands write (``security._apply_mutation``).
"""

from __future__ import annotations

import copy
from typing import Any, Iterable

from aiohttp import web

from kiro_crew.security import deny_scope


def _overlay_patterns() -> set[str]:
    """The overlay's patterns for display; none when unreadable (the gate fails closed)."""
    from kiro_crew.dashboard.deny_override import _overlay_patterns as read

    return read() or set()


def _key_is_fixed(key: str, overlay: set[str]) -> bool:
    from kiro_crew.security.deny_waiver import deny_key_is_overlay, deny_key_is_self_guard

    return deny_key_is_self_guard(key) or deny_key_is_overlay(key, overlay)


def add_scope_fields(builtins: list[dict], user_added: list[dict], state: dict) -> None:
    """Add ``scope``, ``scope_fixed`` and the scope bounds to each snapshot row, in place.

    ``scope`` is ``off`` for a rule that is off, ``yolo`` (every mode) for a rule
    with no stop that is on, else the rule's stop. ``scope_min`` is the lowest stop
    the rule can sit at while on (``normal`` with no minimum; ``scope_held`` says it is
    held for a person, not by the policy) and ``scope_max`` the highest.
    Synchronous: it reads the companion overlay.
    """
    from kiro_crew.security import edition_denied_rules, pinned_builtin_command_ids_for_snapshot
    from kiro_crew.security.deny_waiver import deny_key_is_pinned

    overlay = _overlay_patterns()
    pinned = pinned_builtin_command_ids_for_snapshot()
    edition = edition_denied_rules()
    for row in builtins:
        row["scope_fixed"] = bool(
            row["pinned"]
            or row["lock_reason"] == "floor"
            or _key_is_fixed(row["id"], overlay)
            or _key_is_fixed(row["pattern"], overlay)
        )
    for row in user_added:
        row["scope_fixed"] = _key_is_fixed(row["pattern"], overlay) or deny_key_is_pinned(
            row["pattern"], pinned
        )
    for row in (*builtins, *user_added):
        held = _row_is_held(row)
        minimum = deny_scope.policy_min_stop(row["id"])
        row["scope_held"] = held
        row["scope_min"] = deny_scope.DEFAULT_STOP_HELD if held else minimum
        row["scope"] = _shown_stop(row, row["enabled"], state, edition)
        highest = deny_scope.higher(row["scope_min"], deny_scope.DEFAULT_STOP_ORDINARY)
        # A stop another rule with this pattern holds higher is shown where it is.
        row["scope_max"] = deny_scope.higher(highest, row["scope"])
    _add_set_all_preview(builtins, user_added, state, edition)


def _row_is_held(row: dict) -> bool:
    """Whether the row's rule is held for a person (a custom rule by its pattern)."""
    return deny_scope.held_for_a_person(row["pattern"] or row["id"])


def _shown_stop(row: dict, enabled: bool, state: dict, edition: Any) -> str:
    """The stop a snapshot row shows while it is *enabled* or not in *state*."""
    if not enabled:
        return deny_scope.STOP_OFF
    if row["scope_fixed"]:
        return deny_scope.STOP_YOLO
    # The stop the gate reads: the strictest of every rule with this pattern.
    return deny_scope.stop_in_state(state, row["pattern"], edition)


def _rows_by_id(builtins: list[dict], user_added: list[dict]) -> dict[str, tuple[str, dict]]:
    """Each rule id -> (``builtin`` / ``user``, its snapshot row); a custom rule wins an id."""
    rows = {r["id"]: ("builtin", r) for r in builtins}
    rows.update({r["id"]: ("user", r) for r in user_added})
    return rows


def _set_all_targets(rows: Iterable[tuple[str, dict]], stop: str) -> dict[str, str]:
    """The rules Set all rules moves to *stop*: rule id -> ``builtin`` / ``user``.

    Only the rules that are on: one the owner left off stays off (Off itself turns
    every movable rule off).
    """
    return {
        row["id"]: kind
        for kind, row in rows
        if not row["scope_fixed"] and (row["enabled"] or stop == deny_scope.STOP_OFF)
    }


def _add_set_all_preview(
    builtins: list[dict], user_added: list[dict], state: dict, edition: Any
) -> None:
    """Add ``scope_after``: each row's shown stop once Set all rules moved every rule to each stop.

    Set all rules writes each rule's own stop, but a row shows the strictest stop of
    every rule with its pattern, so the dialog counts what this reads back, not the
    pick raised to the row's own minimum. ``scope_after_held`` says, for each stop,
    whether a policy minimum sets that shown stop, so the dialog names the policy
    only where it holds the row.
    """
    from kiro_crew.hooks import _coerce_bool

    by_id = _rows_by_id(builtins, user_added)
    shown = [*(("builtin", r) for r in builtins), *(("user", r) for r in user_added)]
    after: list[dict[str, str]] = [{} for _row in shown]
    held: list[dict[str, bool]] = [{} for _row in shown]
    for stop in deny_scope.STOPS:
        # The PATCH's own selection, from the same table; ``_apply_stop`` then moves
        # every row of the chosen kind with a chosen id, so a row moves exactly then.
        targets = _set_all_targets(by_id.values(), stop)
        moved = copy.deepcopy(state)
        _apply_stop(moved, targets, stop)
        users = iter(_user_entries(moved))
        for i, (kind, row) in enumerate(shown):
            if kind == "user":
                # Read back from the moved copy, row for row as the snapshot reads the
                # file, so the preview turns off exactly the entries the PATCH turns off.
                enabled = _coerce_bool(next(users, {}).get("enabled", True), default=True)
            else:
                target = targets.get(row["id"]) == kind
                enabled = stop != deny_scope.STOP_OFF if target else row["enabled"]
            after[i][stop] = _shown_stop(row, enabled, moved, edition)
            held[i][stop] = _held_by_policy(row, after[i][stop], moved, edition)
    for (_kind, row), stops, holds in zip(shown, after, held):
        row["scope_after"] = stops
        row["scope_after_held"] = holds


def _held_by_policy(row: dict, stop: str, state: dict, edition: Any) -> bool:
    """Whether a policy minimum sets *stop*, the stop *row* shows in *state*.

    It does when the highest minimum of the rules the gate reads for the row's pattern
    is *stop*; no rule's own stop or default counts. Off, Normal and a row with no
    stop are never held.
    """
    if row["scope_fixed"] or stop in (deny_scope.STOP_OFF, deny_scope.STOP_NORMAL):
        return False
    minimum = deny_scope.STOP_NORMAL
    for rule_id in deny_scope.rule_ids_in_state(state, row["pattern"], edition):
        minimum = deny_scope.higher(minimum, deny_scope.policy_min_stop(rule_id))
    return minimum == stop


def _user_entries(state: dict) -> list[dict]:
    """*state*'s custom rule entries, as the snapshot keeps them (one row per dict)."""
    users = state.get("user_added")
    return [e for e in users if isinstance(e, dict)] if isinstance(users, list) else []


def _bad(request: web.Request, op: str, why: str, message: str, status: int = 400):
    from kiro_crew.dashboard.handlers.security_audit import _audit

    _audit(request, operation=op, outcome="denied", resources=why)
    return web.json_response({"error": message, "code": why}, status=status)


async def api_denied_commands_scope(request: web.Request) -> web.Response:
    """PATCH /api/security/denied-commands/scope — {scope: stop, ids?: [rule id]}."""
    from kiro_crew.dashboard.handlers import security as sec
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.dashboard.handlers.security_audit import _audit

    op = "security.denied_commands.scope"
    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return _bad(request, op, "invalid_json", "invalid JSON")
    if not isinstance(body, dict):
        body = {}
    stop = body.get("scope")
    if stop not in deny_scope.STOPS:
        return _bad(request, op, "bad_scope", "scope must be one of " + ", ".join(deny_scope.STOPS))
    ids = body.get("ids")
    if ids is not None and (
        not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids)
    ):
        return _bad(request, op, "bad_ids", "ids must be a list of rule ids")

    snap = await sec.build_denied_commands_snapshot_async()
    rows = _rows_by_id(snap["builtins"], snap["user_added"])
    if ids is None:
        targets = _set_all_targets(rows.values(), stop)
    else:
        targets = {}
        for rid in ids:
            if rid not in rows:
                return _bad(request, op, "unknown", f"unknown rule {rid}", 404)
            kind, row = rows[rid]
            if row["scope_fixed"]:
                return _bad(request, op, "scope_fixed", f"rule {rid} has no scope stop", 409)
            if _row_is_held(row) and stop not in (deny_scope.STOP_OFF, deny_scope.STOP_YOLO):
                return _bad(
                    request,
                    op,
                    "held_rule",
                    f"rule {rid} asks on every call in every mode; it can only be turned off",
                    409,
                )
            floor = deny_scope.policy_min_stop(rid)
            if stop != deny_scope.STOP_OFF and deny_scope.higher(stop, floor) != stop:
                return _bad(
                    request,
                    op,
                    "policy_min_stop",
                    f"your organization's policy keeps rule {rid} at {floor} or higher",
                    409,
                )
            targets[rid] = kind

    # "Disable all built-in denies" keeps every built-in off, so a stop would not hold.
    if snap["disable_all"] and stop != deny_scope.STOP_OFF and "builtin" in targets.values():
        return _bad(
            request,
            op,
            "disable_all",
            "built-in rules are all off; turn off Disable all built-in denies first",
            409,
        )

    moved: list[int] = []

    def _mutate(state: dict) -> None:
        # Set all rules picks its rules from the file as it is under the write lock,
        # so a rule another tab turned off since the snapshot stays off.
        chosen = targets if ids is not None else _still_eligible(state, targets, stop)
        _apply_stop(state, chosen, stop)
        moved.append(len(chosen))

    err = await sec._apply_mutation(request, op, _mutate)
    if err is not None:
        return err
    _audit(request, operation=op, outcome="ok", resources=f"{moved[-1]} rules={stop}")
    return await sec._snapshot_response()


def _still_eligible(state: dict, targets: dict[str, str], stop: str) -> dict[str, str]:
    """The Set all rules *targets* still on in *state* (the file, read under its lock).

    Off reaches every movable rule; any other stop only the rules that are on now.
    """
    if stop == deny_scope.STOP_OFF:
        return targets
    from kiro_crew.dashboard.handlers.security import _denied_state, owner_turned_on
    from kiro_crew.hooks import _coerce_bool

    normalized = _denied_state(state)
    on = owner_turned_on(normalized)
    users = {
        str(entry.get("id", "")): _coerce_bool(entry.get("enabled", True), default=True)
        for entry in normalized["user_added"]
        if isinstance(entry, dict)
    }
    return {
        rid: kind
        for rid, kind in targets.items()
        if (rid in on if kind == "builtin" else users.get(rid, False))
    }


def _apply_stop(state: dict, targets: dict[str, str], stop: str) -> None:
    """Set each of *targets* (rule id -> ``builtin`` / ``user``) to *stop* in *state*.

    Only string ids are matched: a hand-edited entry of another type names no rule,
    so it is kept as it is, never hashed (an unhashable one would raise).
    """
    on = stop != deny_scope.STOP_OFF
    enabled = state.get("enabled_ids")
    enabled = [i for i in enabled if isinstance(i, str)] if isinstance(enabled, list) else []
    opted_out = state.get("disabled_ids")
    scope = state.get("scope")
    scope = dict(scope) if isinstance(scope, dict) else {}
    builtin_ids = {rid for rid, kind in targets.items() if kind == "builtin"}
    if on:
        enabled += [rid for rid in targets if rid in builtin_ids and rid not in enabled]
        if isinstance(opted_out, list):
            state["disabled_ids"] = [
                i for i in opted_out if not (isinstance(i, str) and i in builtin_ids)
            ]
        # Set all rules raises each rule to the policy's minimum for it.
        scope.update(
            {rid: deny_scope.higher(stop, deny_scope.policy_min_stop(rid)) for rid in targets}
        )
    else:
        enabled = [i for i in enabled if i not in builtin_ids]
        for rid in targets:
            scope.pop(rid, None)
    state["enabled_ids"] = enabled
    users = state.get("user_added")
    for entry in users if isinstance(users, list) else ():
        entry_id = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(entry_id, str) and targets.get(entry_id) == "user":
            entry["enabled"] = on
    if scope:
        state["scope"] = scope
    else:
        state.pop("scope", None)
