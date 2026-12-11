"""``kirocrew-core`` surface tools: read the caller's surface, show status on it, edit its canvas.

The tools never name a surface. The gateway's ``/api/surface/agent`` routes act on the
surface the calling conversation conducts, so
the session key sent is the strict one -- the identity the gateway can attest -- and
a session without one is refused here rather than sent under a guessed identity.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.surfaces import schemas  # noqa: F401
from kiro_crew.surfaces import canvas_tidy
from kiro_crew.validation import (
    CANVAS_APPLY_SCHEMA,
    CANVAS_SUMMARY_SCHEMA,
    SURFACE_STATE_SCHEMA,
    SURFACE_STATUS_CLEAR_SCHEMA,
    SURFACE_STATUS_SET_SCHEMA,
    validate_tool_args,
)

_NO_IDENTITY = (
    "Error: this session has no verified identity, so it cannot act on a surface. "
    "Surface tools work only in a Kiro Crew conversation started for a surface."
)


def _refusal(d: dict[str, Any]) -> str:
    if d.get("code") == "not_on_surface":
        return (
            "Error: this conversation is not working on a surface. Surface tools work "
            "only in a surface's conductor conversation."
        )
    return f"Error: {d['error']}" + (f" ({d['code']})" if d.get("code") else "")


def _render(d: dict[str, Any]) -> str:
    return json.dumps({k: d[k] for k in ("role", "surface") if k in d}, ensure_ascii=False)


def surface_state(name: str, args: dict[str, Any]) -> str:
    validate_tool_args(args, SURFACE_STATE_SCHEMA)
    sk = mcp_core._resolve_session_key_strict()
    if not sk:
        return _NO_IDENTITY
    d = mcp_core._get("/api/surface/agent/state", session_key=sk)
    return _refusal(d) if d.get("error") else _render(d)


def surface_status_set(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, SURFACE_STATUS_SET_SCHEMA)
    sk = mcp_core._resolve_session_key_strict()
    if not sk:
        return _NO_IDENTITY
    body = {k: args[k] for k in ("anchor", "state", "label") if k in args}
    d = mcp_core._post("/api/surface/agent/status", body, session_key=sk)
    if d.get("error"):
        return _refusal(d) + "\nNo status was shown; do not say it was."
    return f"Status {args['state']!r} is now shown on that spot."


def surface_status_clear(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, SURFACE_STATUS_CLEAR_SCHEMA)
    sk = mcp_core._resolve_session_key_strict()
    if not sk:
        return _NO_IDENTITY
    d = mcp_core._post(
        "/api/surface/agent/status/clear", {"anchor": args["anchor"]}, session_key=sk
    )
    if d.get("error"):
        return _refusal(d)
    return "The status on that spot is cleared."


def canvas_apply(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, CANVAS_APPLY_SCHEMA)
    sk = mcp_core._resolve_session_key_strict()
    if not sk:
        return _NO_IDENTITY
    d = mcp_core._post("/api/surface/agent/canvas", {"steps": args["steps"]}, session_key=sk)
    if d.get("error"):
        if d.get("code") in ("bad_step", "canvas_changed", "quota_exceeded"):
            return f"Error: {d['error']}"
        return _refusal(d) + "\nNothing on the canvas changed; do not say it did."
    made = d.get("created") or []
    review = [str(w) for w in d.get("review") or []]
    fixed = [str(w) for w in d.get("fixed") or []]
    return (
        f"Applied {d.get('steps')} step(s); the canvas is now version {d.get('version')}."
        + (f" New ids, in order: {', '.join(made)}." if made else "")
        + " The person sees them play on the board."
        + (
            "\nThe board put these right for you; leave them as they are:\n"
            + "\n".join(f"- {w}" for w in fixed)
            if fixed
            else ""
        )
        + (
            "\nReview, to fix in your next call:\n" + "\n".join(f"- {w}" for w in review)
            if review
            else ""
        )
        + (canvas_tidy.in_words(d["measured"]) if isinstance(d.get("measured"), dict) else "")
    )


def canvas_summary(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, CANVAS_SUMMARY_SCHEMA)
    sk = mcp_core._resolve_session_key_strict()
    if not sk:
        return _NO_IDENTITY
    template = args.get("template") or ""
    if template:
        # A template is the same for every board, so it is read here, not from the board.
        from kiro_crew.surfaces import canvas_templates

        found = canvas_templates.detail(template)
        if found is None:
            return f"There is no template {template!r}. The templates:\n" + (
                canvas_templates.listing()
            )
        return json.dumps(found, ensure_ascii=False)
    ids = args.get("ids") or []
    pattern = args.get("pattern") or ""
    path = "/api/surface/agent/canvas/summary"
    if pattern:
        path += "?pattern=" + quote(pattern, safe="")
    elif ids:
        path += "?ids=" + quote(",".join(ids), safe=",")
    d = mcp_core._get(path, session_key=sk)
    if d.get("error"):
        return _refusal(d)
    if pattern:
        return json.dumps(d.get("pattern", {}), ensure_ascii=False)
    if ids:
        return json.dumps(d.get("shapes", []), ensure_ascii=False)
    return str(d.get("summary", ""))


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "surface_state": surface_state,
    "surface_status_set": surface_status_set,
    "surface_status_clear": surface_status_clear,
    "canvas_apply": canvas_apply,
    "canvas_summary": canvas_summary,
}
