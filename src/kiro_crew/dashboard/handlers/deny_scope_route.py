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

An organisation's policy minimum (``deny_scope.policy_min_stop``, the policy's
``deny_rule_min_stop``) holds a rule that is on at that stop or higher:
naming a rule with a lower stop other than ``off`` answers 409
``policy_min_stop``, Set all rules raises each rule to its minimum, and the
snapshot names each row's minimum as ``scope_min``.
The write takes the same lock, endorsement and pending-edit refusal as every
other denied-commands write (``security._apply_mutation``).
"""

from __future__ import annotations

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
    """Add ``scope``, ``scope_fixed`` and ``scope_min`` to each snapshot row, in place.

    ``scope`` is ``off`` for a rule that is off, ``yolo`` (every mode) for a rule
    with no stop that is on, else the rule's stop. ``scope_min`` is the lowest
    stop the policy lets the rule sit at while on (``normal`` with no minimum).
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
        row["scope_min"] = deny_scope.policy_min_stop(row["id"])
        if not row["enabled"]:
            row["scope"] = deny_scope.STOP_OFF
        elif row["scope_fixed"]:
            row["scope"] = deny_scope.STOP_YOLO
        else:
            # The stop the gate reads: the strictest of every rule with this pattern.
            row["scope"] = deny_scope.stop_in_state(state, row["pattern"], edition)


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
    rows = {r["id"]: ("builtin", r) for r in snap["builtins"]}
    rows.update({r["id"]: ("user", r) for r in snap["user_added"]})
    if ids is None:
        # Set all rules moves only the rules that are on: one the owner left off
        # stays off (Off itself turns every movable rule off).
        targets = {
            rid: kind
            for rid, (kind, row) in rows.items()
            if not row["scope_fixed"] and (row["enabled"] or stop == deny_scope.STOP_OFF)
        }
    else:
        targets = {}
        for rid in ids:
            if rid not in rows:
                return _bad(request, op, "unknown", f"unknown rule {rid}", 404)
            kind, row = rows[rid]
            if row["scope_fixed"]:
                return _bad(request, op, "scope_fixed", f"rule {rid} has no scope stop", 409)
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
