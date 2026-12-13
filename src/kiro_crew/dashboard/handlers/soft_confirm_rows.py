"""Settings > Security > Ask before irreversible cloud commands (soft confirm).

``GET /api/security/soft-confirm`` lists the shipped catalog rows
(``security.soft_confirm``) with whether each still asks. ``PATCH
/api/security/soft-confirm/{id}`` with ``{"enabled": bool}`` turns one row on or
off; the approval card's Always allow sends the same PATCH before it approves the
call once. ``PATCH /api/security/soft-confirm-all`` with ``{"enabled": bool}`` is
Settings' "Turn all off" / "Turn all on": off sets the one flag
``soft_confirm_off_all`` (every row off, less the ``soft_confirm_on_ids`` the
owner turns back on one by one); on clears the flag and both id lists, so every
row asks again.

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
    return {"rows": rows, "all_off": off.all_off}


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
            denied_state[soft_confirm.OFF_IDS_KEY] = []

    err = await _apply_mutation(request, op, _mutate)
    if err is not None:
        return err
    _audit(request, operation=op, outcome="ok", resources=f"all={enabled}")
    return web.json_response(await _run_off_loop(_snapshot))
