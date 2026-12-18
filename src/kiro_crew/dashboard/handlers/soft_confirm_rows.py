"""Settings > Security > Ask before irreversible cloud commands (soft confirm).

``GET /api/security/soft-confirm`` lists the shipped catalog rows
(``security.soft_confirm``) with whether each still asks. ``PATCH
/api/security/soft-confirm/{id}`` with ``{"enabled": bool}`` turns one row on or
off; the approval card's Always allow sends the same PATCH before it approves the
call once. ``PATCH /api/security/soft-confirm-all`` with ``{"enabled": bool}`` is
Settings' "Turn all off" / "Turn all on": off sets the one flag
``soft_confirm_off_all`` (every row off, less the ``soft_confirm_on_ids`` the
owner turns back on one by one); on clears the flag, both id lists and the
narrower allows, so every row asks again.

``PATCH /api/security/soft-confirm-allows`` adds or removes one narrower allow (the
card's "this exact command" and "this command with any arguments" tiers) under
``soft_confirm_allows``; the GET lists them as ``allows``.

All are owner-only. The state is those keys and ``soft_confirm_off_ids`` in the keystone
``denied_commands.json``, written through the deny-rule routes' own writer
(``security._write_denied_state``: config lock, sidecar lock, atomic owner-only
write, endorsed copy), so the agent cannot turn a row off and the deny routes keep
the key as they found it. Rows are on by default: a row the owner never touched
asks.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.dashboard.handlers.security_audit import _audit, _run_off_loop
from kiro_crew.security import soft_confirm


def _snapshot() -> dict:
    off = soft_confirm.off_state()
    rows = [
        {
            "id": row.id,
            "cli": row.cli,
            "command": " ".join([row.cli, *row.service]),
            "verbs": [" ".join(verb) for verb in row.verbs]
            + ([f"{row.verb_prefix}*"] if row.verb_prefix else []),
            "why": row.why,
            "source": row.source,
            "enabled": not off.is_off(row.id),
        }
        for row in soft_confirm.catalog().rows
    ]
    allows = [
        {
            "scope": scope,
            "rule": rule,
            "words": list(words),
            "label": soft_confirm.allow_label(scope, words),
        }
        for scope, rule, words in sorted(off.allows)
    ]
    return {"rows": rows, "all_off": off.all_off, "allows": allows}


def _id_list(denied_state: dict, key: str) -> list[str]:
    raw = denied_state.get(key)
    return [i for i in raw if isinstance(i, str)] if isinstance(raw, list) else []


async def api_soft_confirm_list(request: web.Request) -> web.Response:
    """GET /api/security/soft-confirm: every row and whether it asks."""
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "soft_confirm.list")
    if denied is not None:
        return denied
    return web.json_response(await _run_off_loop(_snapshot))


async def api_soft_confirm_toggle(request: web.Request) -> web.Response:
    """PATCH /api/security/soft-confirm/{id}: ``{enabled: bool}``."""
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.dashboard.handlers.security import _apply_mutation

    op = "security.soft_confirm.toggle"
    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    row_id = request.match_info["id"]
    try:
        body = await request.json()
    except Exception:
        _audit(request, operation=op, outcome="denied", resources=f"{row_id}=invalid_json")
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    enabled = body.get("enabled") if isinstance(body, dict) else None
    if not isinstance(enabled, bool):
        _audit(request, operation=op, outcome="denied", resources=f"{row_id}=bad_type")
        return web.json_response(
            {"error": "enabled must be a boolean", "code": "bad_type"}, status=400
        )
    known = await _run_off_loop(lambda: {row.id for row in soft_confirm.catalog().rows})
    if row_id not in known:
        _audit(request, operation=op, outcome="denied", resources=f"{row_id}=unknown")
        return web.json_response(
            {"error": "unknown soft-confirm row", "code": "unknown_row"}, status=404
        )

    def _mutate(denied_state: dict) -> None:
        from kiro_crew.hooks import _coerce_bool

        all_off = _coerce_bool(denied_state.get(soft_confirm.OFF_ALL_KEY, False), default=False)
        # Under "Turn all off" a row is on only while the on list names it.
        key = soft_confirm.ON_IDS_KEY if all_off else soft_confirm.OFF_IDS_KEY
        add = enabled if all_off else not enabled
        current = [i for i in _id_list(denied_state, key) if i != row_id]
        if add:
            current.append(row_id)
        denied_state[key] = current

    err = await _apply_mutation(request, op, _mutate)
    if err is not None:
        return err
    _audit(request, operation=op, outcome="ok", resources=f"{row_id}={enabled}")
    return web.json_response(await _run_off_loop(_snapshot))


async def api_soft_confirm_all(request: web.Request) -> web.Response:
    """PATCH /api/security/soft-confirm-all: ``{enabled: bool}`` for every row at once."""
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.dashboard.handlers.security import _apply_mutation

    op = "security.soft_confirm.all"
    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        _audit(request, operation=op, outcome="denied", resources="invalid_json")
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    enabled = body.get("enabled") if isinstance(body, dict) else None
    if not isinstance(enabled, bool):
        _audit(request, operation=op, outcome="denied", resources="bad_type")
        return web.json_response(
            {"error": "enabled must be a boolean", "code": "bad_type"}, status=400
        )

    def _mutate(denied_state: dict) -> None:
        denied_state[soft_confirm.OFF_ALL_KEY] = not enabled
        denied_state[soft_confirm.ON_IDS_KEY] = []
        if enabled:
            # Turn all on: every row asks again, a narrower allow included.
            denied_state[soft_confirm.OFF_IDS_KEY] = []
            denied_state[soft_confirm.ALLOWS_KEY] = []

    err = await _apply_mutation(request, op, _mutate)
    if err is not None:
        return err
    _audit(request, operation=op, outcome="ok", resources=f"all={enabled}")
    return web.json_response(await _run_off_loop(_snapshot))


def _bad(request: web.Request, op: str, why: str, message: str, status: int = 400):
    _audit(request, operation=op, outcome="denied", resources=why)
    return web.json_response({"error": message, "code": why}, status=status)


async def api_soft_confirm_allows(request: web.Request) -> web.Response:
    """PATCH /api/security/soft-confirm-allows: add or remove one narrower allow.

    ``{"add": {"scope", "rule", "command"}}`` parses *command* as a held call is
    parsed and stores the parser's words for *scope* (``exact`` or ``root``), so the
    caller never names the stored words; ``{"remove": {"scope", "rule", "words"}}``
    drops the one entry that equals it.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.dashboard.handlers.security import _apply_mutation
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    op = "security.soft_confirm.allow"
    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    # A Shared Crew teammate passes the gate above, but which irreversible
    # commands run with no card on this machine is the machine owner's choice.
    if not is_host_owner_dashboard_request(request) or relayed_by_pane(request):
        return _bad(request, op, "owner_only", "only the machine owner can allow this", 403)
    try:
        body = await request.json()
    except Exception:
        return _bad(request, op, "invalid_json", "invalid JSON")
    add = body.get("add") if isinstance(body, dict) else None
    remove = body.get("remove") if isinstance(body, dict) else None
    if isinstance(add, dict) and remove is None:
        values = [add.get(k) for k in ("scope", "rule", "command")]
        if not all(isinstance(v, str) and v for v in values):
            return _bad(request, op, "bad_type", "scope, rule and command must be strings")
        scope, rule, command = (str(v) for v in values)
        entry = await _run_off_loop(lambda: soft_confirm.allow_for(scope, rule, command))
        if entry is None:
            return _bad(request, op, "no_match", "the command does not run that row")
    elif isinstance(remove, dict) and add is None:
        listed = soft_confirm.allow_entries([remove])
        if not listed:
            return _bad(request, op, "bad_type", "scope, rule and words are required")
        entry = listed[0]
    else:
        return _bad(request, op, "bad_type", "send one of add or remove")

    def _mutate(denied_state: dict) -> None:
        kept = [
            e
            for e in soft_confirm.allow_entries(denied_state.get(soft_confirm.ALLOWS_KEY))
            if e != entry
        ]
        denied_state[soft_confirm.ALLOWS_KEY] = [*kept, entry] if add is not None else kept

    err = await _apply_mutation(request, op, _mutate)
    if err is not None:
        return err
    verb = "add" if add is not None else "remove"
    # The rule and the scope only: an exact command's arguments may carry a secret.
    _audit(
        request, operation=op, outcome="ok", resources=f"{verb}:{entry['rule']}:{entry['scope']}"
    )
    return web.json_response(await _run_off_loop(_snapshot))
