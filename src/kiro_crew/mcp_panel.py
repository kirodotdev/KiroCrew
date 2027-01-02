"""MCP server ``kirocrew-panel`` — a crew fills in its own webview.

Every crew gets a webview in its drawer, and this server is the one write path
into it. A long-running crew knows things nobody can read: how many workers it
holds, which one is stuck, what it will do next, whether anything is waiting on
a decision.

Deliberately narrow: the crew publishes a DATA OBJECT and names a TEMPLATE to
render it with. It never sends markup, because the template is the human-authored
half.

Why this is its own server, not a tool on an existing one
--------------------------------------------------------
Assignment is per server, so the server IS the unit of authorization. The
dashboard server's set is ratcheted to folder organization plus session control
and a document-publishing tool belongs to neither class; putting it there would
widen a set the user granted for something else. So it gets a server, marked
``opt_in`` in ``agent._MANAGED_MCP_SERVERS``, which means a default agent's
spec carries neither the entry nor an ``@kirocrew-panel`` reference and spends
no context on it. Only an agent whose own spec names the set can reach it.

Why the tool has no session argument
------------------------------------
The panel a call writes is derived from the CALLING SESSION's identity,
resolved strictly, and passed explicitly to the transport so the value that was
checked is the value that is used. The lenient resolver walks ``/proc``
ancestors, and a subagent lives inside its parent slot's process tree — that
walk would let a subagent overwrite its parent's panel. A subagent has no panel
of its own and is told so.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Final
from urllib.parse import quote

from kiro_crew import mcp_panel_snapshot
from kiro_crew.dashboard_templates.instance import AUTHORED_PAGE_REFUSAL
from kiro_crew.dashboard_templates.manifest import MAX_FIELDS as MAX_TEMPLATE_FIELDS
from kiro_crew.mcp_core_parts.gateway import _get, _post
from kiro_crew.mcp_core_parts.identity import _resolve_session_key, require_strict_session_key
from kiro_crew.mcp_panel_tool_list import (  # noqa: F401 - served as this module's own
    SERVER,
    SERVER_NAME,
    SERVER_VERSION,
    _list_tools,
    _redeem_pickup,
    _tool_definitions,
)
from kiro_crew.mcp_shared import call_tool_with_logging, run_mcp_stdio_loop
from kiro_crew.platform import redact_via_context as redact
from kiro_crew.validation_parts.field_engine import validate_tool_args
from kiro_crew.validation_parts.opt_in_server_schemas import MCP_PANEL_SCHEMAS

logger = logging.getLogger(__name__)


#: The field list's own ceiling, because its GET does real work: the route reads the
#: dashboard instance, folds the mistake book and the page's values from the crew
#: log, and scans the template catalog, all on the gateway's shared default
#: executor, where a busy gateway makes the read wait its turn. ``_get``'s 10 s
#: default is sized for a telemetry read and its docstring asks a route like this
#: one to raise it. The value is the write path's: ``dashboard_write`` passes the
#: same caller gate and reads the same mistake book through ``_post``, whose default
#: is 30 s, so the read that tells an agent what to write is not the call that fails
#: first. Every reader of the route uses it, the type lookup a clear makes included.
DASHBOARD_FIELDS_READ_TIMEOUT_SECS = 30.0


def _strict_session_key() -> tuple[str, str]:
    """Resolve the calling session strictly. Returns ``(key, "")`` or ``("", err)``.

    Strict because the lenient resolver's ``/proc`` ancestor walk resolves a
    subagent to its PARENT slot, which would let a subagent overwrite the
    parent's panel.

    Routed through ``mcp_core.require_strict_session_key`` rather than calling the
    raw resolver: that helper is the ONE fail-closed identity gate every reflexive
    tool shares, and a ratchet over ``mcp_core.REFLEXIVE_TOOL_MODULES`` exists to
    stop the next reflexive tool reaching for the lenient resolver instead. The
    gate appends ``strict_identity_diagnosis`` itself, so the refusal below is the
    caller-facing half only.
    """
    return require_strict_session_key(
        "Error: this session's identity could not be verified strictly, so "
        "there is no panel to publish to from here. Subagents inherit no "
        "session identity of their own — publish from the parent session "
        "instead.",
        SERVER_NAME,
    )


def _validate_args(name: str, args: dict[str, Any]) -> dict[str, Any]:
    schema = MCP_PANEL_SCHEMAS.get(name)
    if schema is None:
        return args
    return validate_tool_args(args, schema)


def _call_tool_inner(name: str, args: dict[str, Any]) -> str:
    """Dispatch one validated tool call."""
    if name == "panel_templates":
        sk, err = _strict_session_key()
        if err:
            return err
        d = _get("/api/agent-panel/templates", session_key=sk)
        if d.get("error"):
            return redact(f"Error: {d['error']}")
        ids = d.get("templates") or []
        if not ids:
            return "No panel templates are installed."
        default = d.get("default") or "default"
        return (
            f"Your crew's webview renders with `{default}` unless you name "
            "another. Installed: " + ", ".join(str(i) for i in ids)
        )

    if name == "panel_publish":
        data = args.get("data")
        if not isinstance(data, dict):
            return "Error: `data` must be a JSON object describing what to show"
        payload: dict[str, Any] = {"data": data}
        for key in ("template", "title"):
            value = args.get(key)
            if value is not None:
                payload[key] = value
        sk, err = _strict_session_key()
        if err:
            return err
        d = _post("/api/agent-panel/publish", payload, session_key=sk)
        api_err = d.get("error")
        if api_err:
            # The refusal codes are actionable by the caller (a bad template id,
            # data over the cap), so the prose comes back rather than a generic
            # failure the agent cannot correct on its next cycle.
            return redact(f"Error: {api_err}")
        published = d.get("panel") or {}
        template = published.get("template") or "default"
        fields = len(data)
        return (
            f"Published using the `{template}` template "
            f"({fields} top-level field{'' if fields == 1 else 's'}). "
            "It replaced the previous panel. The Dashboard tab shows it only "
            "if its page binds the published board; dashboard_fields says "
            "whether yours does."
        )

    if name == "dashboard_fields":
        sk, err = _strict_session_key()
        if err:
            return err
        d = _get(
            "/api/agent-panel/dashboard/fields",
            session_key=sk,
            timeout=DASHBOARD_FIELDS_READ_TIMEOUT_SECS,
        )
        if d.get("error"):
            return redact(f"Error: {d['error']}")
        return redact(_render_fields(d, args.get("names")))

    if name == "dashboard_types":
        sk, err = _strict_session_key()
        if err:
            return err
        d = _get("/api/agent-panel/dashboard/types", session_key=sk)
        if d.get("error"):
            return redact(f"Error: {d['error']}")
        return redact(_render_types(d))

    if name == "dashboard_write":
        field = args.get("field")
        if not isinstance(field, str) or not field.strip():
            return "Error: `field` must name the dashboard field to fill"
        to_write: Any
        clear = args.get("clear") is True
        if not clear and "value" not in args:
            return "Error: `value` is required -- there is nothing to write without it"
        sk, err = _strict_session_key()
        if err:
            return err
        if clear:
            # The empty value is spelled HERE, not by the caller: an MCP client that
            # drops an empty container from a call's arguments delivers a boolean
            # intact. Which empty value depends on the field's declared type, read
            # from the same list dashboard_fields shows; the gateway still
            # type-checks the write like any other.
            to_write = _empty_value_for(field, sk)
        else:
            to_write = args["value"]
        d = _post(
            "/api/agent-panel/dashboard/write",
            {"field": field, "value": to_write},
            session_key=sk,
        )
        api_err = d.get("error")
        if api_err:
            # THE REFUSAL COMES BACK WHOLE, which is the one thing this tool must
            # not shorten. It names the valid fields, the type that was wanted, and
            # how many times this mistake has been made before -- an agent handed a
            # generic failure instead would guess again, which is exactly the cycle
            # the mistake book exists to end.
            return redact(f"Error: {api_err}")
        written = d.get("written") or {}
        return redact(
            f"Wrote `{written.get('field', field)}` "
            f"({written.get('type', 'value')}) to your dashboard."
            + (" It corrected an earlier refused write." if d.get("corrected") else "")
        )

    if name == "dashboard_save":
        # THE THREE, named one by one rather than forwarded as ``args``. The
        # gateway fills the package's other two keys -- ``kind`` and the
        # ``bound_to`` that decides whose tab renders this page -- from the caller
        # it vetted, so building the payload from an explicit list is what makes a
        # fourth key impossible to pass through from here. The gateway refuses one
        # too; this is the half that cannot send it.
        page: dict[str, Any] = {}
        # A key counts as SENT when it is present, null included: the save route
        # asks `in`, so a null second page key is refused here exactly as there.
        if "view" in args and "view_file" in args:
            return "Error: send the page as `view` or as `view_file`, not both"
        if "view_file" in args:
            view_file = args["view_file"]
            # The page by path: the gateway reads it through its own file gate, so
            # only the string travels from here.
            if not isinstance(view_file, str) or not view_file.strip():
                return "Error: `view_file` must be an absolute path to the page's HTML file"
            page["view_file"] = view_file
        for key in ("model", "view", "theme"):
            if key == "view" and "view_file" in page:
                continue
            part = args.get(key)
            if part is None and key == "theme":
                # Omitted, or dropped by the client as an empty object: the default look.
                part = {"tokens": {}}
            if not isinstance(part, dict):
                return (
                    f"Error: `{key}` must be an object -- a page is a `model`, a "
                    "`view` and a `theme`, and all three are saved together"
                )
            page[key] = part
        # Optional fourth: forwarded only when sent, so a save without it keeps the
        # stored widgets exactly as it did before widgets existed. A null is not
        # sent: an MCP client fills an unset optional argument with it.
        if (widgets := args.get("widgets")) is not None:
            from kiro_crew.widgets_preview import mcp_refusal

            # Behind the `widgets` feature preview: refused before the gateway is
            # called, so nothing is saved.
            refusal = mcp_refusal(args)
            if refusal is not None:
                return refusal
            if not isinstance(widgets, list):
                return (
                    "Error: `widgets` must be a list of widgets -- leave it out to "
                    "keep the stored ones, or pass [] to remove them"
                )
            page["widgets"] = widgets
        # Optional too, with the same keep-when-absent rule: the page's refresh scripts.
        refresh = args.get("refresh")
        if refresh is not None:
            if not isinstance(refresh, list):
                return (
                    "Error: `refresh` must be a list of refresh scripts -- leave it out "
                    "to keep the stored ones, or pass [] to remove them"
                )
            page["refresh"] = refresh
        summaries = args.get("summaries")
        if summaries is not None:
            if not isinstance(summaries, list):
                return (
                    "Error: `summaries` must be a list of summary fields -- leave it out "
                    "to keep the stored ones, or pass [] to remove them"
                )
            page["summaries"] = summaries
        sk, err = _strict_session_key()
        if err:
            return err
        d = _post("/api/agent-panel/dashboard/save", page, session_key=sk)
        api_err = d.get("error")
        if api_err:
            # WHOLE, like a refused write. A package refusal names the key path,
            # what was wrong with it, and for a closed catalog the values that
            # would have been taken -- which is the list the next compose is built
            # from. Shortened to a generic failure it would cost a cycle and teach
            # nothing.
            return redact(f"Error: {api_err}")
        return redact(_render_saved(d.get("saved") or {}, d.get("verification"), reply=d))

    if name == "dashboard_templates":
        query = args.get("query")
        if query is not None and not isinstance(query, str):
            return "Error: `query` must be a string"
        sk, err = _strict_session_key()
        if err:
            return err
        path = "/api/agent-panel/dashboard/templates"
        if isinstance(query, str) and query.strip():
            path = f"{path}?query={quote(query.strip(), safe='')}"
        d = _get(path, session_key=sk)
        if d.get("error"):
            return redact(f"Error: {d['error']}")
        return redact(_render_templates(d))

    if name == "dashboard_preview":
        template_id = args.get("template_id")
        if args.get("manifest") is not None or args.get("html") is not None:
            # Answered HERE as well as by the store, so an agent that wrote a page gets
            # the reason without a round trip -- and gets the SAME reason either way.
            return f"Error: {AUTHORED_PAGE_REFUSAL}"
        if not isinstance(template_id, str) or not template_id.strip():
            return "Error: nothing to preview -- pass a `template_id` from " "dashboard_templates"
        sk, err = _strict_session_key()
        if err:
            return err
        staging: dict[str, Any] = {"template_id": template_id}
        d = _post("/api/agent-panel/dashboard/preview", staging, session_key=sk)
        api_err = d.get("error")
        if api_err:
            # WHOLE, like a refused write: a parity refusal names every field the page
            # binds that the manifest does not and the other way round, which is the
            # list an agent fixes the page from. A generic failure would cost a cycle.
            return redact(f"Error: {api_err}")
        return redact(_render_preview(d.get("preview") or {}))

    if name == "dashboard_apply":
        template_id = args.get("template_id")
        if template_id is not None and (
            not isinstance(template_id, str) or not template_id.strip()
        ):
            return "Error: `template_id` must be a template id from dashboard_templates"
        sk, err = _strict_session_key()
        if err:
            return err
        applying: dict[str, Any] = {} if template_id is None else {"template_id": template_id}
        d = _post("/api/agent-panel/dashboard/apply", applying, session_key=sk)
        api_err = d.get("error")
        if api_err:
            return redact(f"Error: {api_err}")
        shown = (
            "the page you saved with dashboard_save"
            if d.get("package")
            else f"template `{d.get('template_id')}`"
        )
        return redact(
            f"LIVE: your Bot's page is now version {d.get('instance_version')}, "
            f"{shown}. dashboard_rollback goes back to any earlier version."
            + _refresh_tail(d)
            + _guide_tail(d)
        )

    if name == "dashboard_rollback":
        to_version = args.get("to_version")
        if not isinstance(to_version, int) or isinstance(to_version, bool) or to_version < 1:
            return (
                "Error: `to_version` must be a positive integer -- dashboard_fields "
                "lists the versions a rollback can still reach"
            )
        sk, err = _strict_session_key()
        if err:
            return err
        d = _post("/api/agent-panel/dashboard/rollback", {"to_version": to_version}, session_key=sk)
        api_err = d.get("error")
        if api_err:
            # The refusal names the versions still kept, which is what an agent that
            # guessed needs in order not to guess again.
            return redact(f"Error: {api_err}")
        return redact(
            f"Restored version {d.get('restored_from')} as version "
            f"{d.get('instance_version')} -- a rollback moves forward, so the page you "
            "were on is still there to go back to." + _refresh_tail(d) + _guide_tail(d)
        )

    if name == mcp_panel_snapshot.TOOL_NAME:
        sk, err = _strict_session_key()
        if err:
            return err
        own, gateway = mcp_panel_snapshot.call_snapshot(sk, _get, _render_verification, args)
        # The spool path and its numbers are this server's own and skip the pass, like
        # ``kirocrew-computer``'s screenshot note; everything the gateway sent crosses it.
        return own + (redact(gateway) if gateway else "")

    return f"Error: unknown tool '{name}'"


def _guide_tail(d: dict[str, Any]) -> str:
    """The new page's ``[DASHBOARD]`` block and upkeep pointer, after a blank line.

    The prompt carries them only from the next session start or compaction, so the
    reply that changed the page hands over the new ones now.
    """
    block = d.get("dashboard")
    return f"\n\n{block}" if isinstance(block, str) and block else ""


_ERROR_LABELS = {
    "rejection": "unhandled promise rejection: ",
    "csp": "refused by the frame's policy: ",
}


#: What the agent is told the page ran over, when it ran over anything.
_SYNTHETIC = "a synthetic copy of your Bot's current data (the same shape with invented values)"


def _error_lines(verification: dict[str, Any]) -> list[str]:
    """The numbered errors of a ``failed`` or ``timed_out`` block, each with its position."""
    errors = [e for e in verification.get("errors") or [] if isinstance(e, dict)]
    lines = []
    for number, error in enumerate(errors, start=1):
        where = ""
        if error.get("line") is not None:
            where = f" (view.html line {error['line']}"
            if error.get("column") is not None:
                where += f", column {error['column']}"
            where += ")"
        label = _ERROR_LABELS.get(str(error.get("kind")), "")
        lines.append(f"  {number}. {label}{error.get('message')}{where}")
    hidden = int(verification.get("omitted") or 0)
    if hidden:
        lines.append(f"  ... and {hidden} more.")
    return lines


def _render_verification(verification: Any) -> list[str]:
    """The ``verification`` block of a save reply, as lines for the agent.

    Leads with the verdict, because the verdict decides what the agent does next: a
    ``failed`` page is fixed and saved again before anyone is told about it. Each error
    carries where it was thrown, as a position in the agent's own ``view.html``, which is
    the one thing it cannot find out from its own session. A page that ran says what it
    ran over: a copy with the record's shape and invented values.
    """
    if not isinstance(verification, dict):
        return []
    status = verification.get("status")
    ran_over = _SYNTHETIC if verification.get("data") == "synthetic" else "your Bot's data"
    if status == "passed":
        lines = [
            f"verification: passed -- the page ran once over {ran_over} and raised no script errors."
        ]
    elif status == "skipped":
        lines = [
            f"verification: skipped -- {verification.get('reason') or 'the check did not run'}. "
            "The page was not verified: a script error in it may still be there."
        ]
    elif status == "timed_out":
        errors = _error_lines(verification)
        lines = [
            f"verification: timed_out -- {verification.get('reason') or 'the check ran out of time'}. "
            "The page was not verified. If a script of yours has a loop or a wait that may never "
            "end, fix it and call dashboard_save again; otherwise call it again."
        ]
        lines.extend(errors)
    elif status == "failed":
        errors = _error_lines(verification)
        count = len(verification.get("errors") or []) + int(verification.get("omitted") or 0)
        lines = [
            f"verification: failed -- the page ran once over {ran_over} and raised {count} "
            "error(s). Fix them and call dashboard_save again before you apply it."
        ]
        lines.extend(errors)
    else:
        return []
    lines.extend(f"  note: {note}" for note in verification.get("notes") or [])
    return lines


def _refresh_tail(reply: dict[str, Any]) -> str:
    """What became of the page's refresh scripts on an apply or rollback, or ``""``.

    The page change stands either way; a failed reconcile is said apart from it, and
    a new or changed script is said to wait for the owner.
    """
    refresh = reply.get("refresh")
    if not isinstance(refresh, dict):
        return ""
    if refresh.get("error"):
        # No "apply again": after a rollback that would put the saved draft live.
        return (
            f" Refresh scripts: NOT reconciled ({refresh['error']}); the next apply, "
            "rollback or gateway start reconciles them."
        )
    waiting = int(refresh.get("added") or 0) + int(refresh.get("turned_off") or 0)
    if waiting:
        return (
            f" Refresh scripts: {waiting} new, changed or restored, each OFF until the "
            "person turns it on in Schedule -- tell them it waits there."
        )
    return ""


def _render_saved(
    saved: dict[str, Any], verification: Any = None, *, reply: dict[str, Any] | None = None
) -> str:
    """What was SAVED, the page check's verdict, the gateway's own checks, and the next call.

    The verdict and the checks come before the next step: a ``failed`` page is fixed
    and saved again before it is applied. *reply* is the whole save reply, read for its
    ``fields``, ``manual_fields``, ``shape_warnings`` and ``theme_warnings``, which the
    crewmate has to see to act on: a reply that dropped them would check for nobody.
    """
    reply = reply or {}
    lines = [
        f"SAVED as your dashboard package ({saved.get('fields')} field(s) in "
        f"its page). It is not live yet."
    ]
    checked = _render_verification(verification)
    if checked:
        lines.append("")
        lines.extend(checked)
        note = verification.get("note") if isinstance(verification, dict) else None
        if isinstance(note, str) and note:
            lines.append(f"  {note}")
    rows = reply.get("fields")
    if isinstance(rows, list) and rows:
        lines.append("")
        lines.append("Fields:")
        for row in rows:
            if isinstance(row, dict):
                kind = row.get("type") or "untyped"
                lines.append(f"  {row.get('field')} ({kind}) -- {row.get('source')}")
    manual_note = reply.get("manual_note")
    if reply.get("manual_fields") and isinstance(manual_note, str):
        lines.append(f"  {manual_note}")
    for key, head in (("shape_warnings", "Shape warnings"), ("theme_warnings", "Theme warnings")):
        warned = reply.get(key)
        if isinstance(warned, list) and warned:
            lines.append("")
            lines.append(f"{head}:")
            lines.extend(f"  - {line}" for line in warned if isinstance(line, str))
    lines.append("")
    lines.append(
        "Next: call dashboard_apply with no arguments to put it on your Bot's "
        "Dashboard as a new version."
    )
    return "\n".join(lines)


def _render_templates(payload: dict[str, Any]) -> str:
    """The catalog as the agent reads it. Prose, like the field list.

    Each row leads with the id, because the id is what dashboard_preview takes, and
    carries the title and description, because those are what a person recognises. The
    fields are listed last and the PAGE is never carried: an agent choosing between
    templates does not read markup, and the catalog's own listing leaves it out for the
    same reason.
    """
    rows = payload.get("templates")
    query = str(payload.get("query") or "")
    if not isinstance(rows, list) or not rows:
        if query:
            return (
                f"No dashboard template matches {query!r}. Every word has to match, so "
                "try fewer or more ordinary ones, or call this again with no `query` to "
                "see all of them."
            )
        return (
            "This gateway has no dashboard template to offer. Tell the person: there is "
            "nothing here to adopt, and a page you write yourself cannot be rendered."
        )
    current = str(payload.get("current_template_id") or "")
    lines: list[str] = []
    lines.append(
        f"{len(rows)} dashboard template{'' if len(rows) == 1 else 's'}"
        + (f" matching {query!r}" if query else "")
        + (f"; your Bot is on `{current}`." if current else ".")
    )
    for row in rows:
        if not isinstance(row, dict):
            continue
        mark = " (ON NOW)" if row.get("current") else ""
        lines.append("")
        lines.append(f"  `{row.get('id')}` v{row.get('version')}{mark} -- {row.get('title')}")
        lines.append(f"    {row.get('description')}")
        fields = row.get("fields")
        if isinstance(fields, list) and fields:
            lines.append(f"    shows: {', '.join(str(f) for f in fields)}")
    problems = payload.get("problems")
    if isinstance(problems, list) and problems:
        lines.append("")
        # REPORTED, not hidden. A template somebody saved that will not load is
        # invisible otherwise, and the person who saved it is the only one who can fix
        # it -- so the agent they are talking to has to be able to tell them.
        lines.append("Templates that would not load (tell the human):")
        for row in problems:
            if isinstance(row, dict):
                lines.append(f"  {row.get('template')}: {row.get('problem')}")
    lines.append("")
    lines.append(
        "Next: dashboard_apply with the template_id that fits. dashboard_preview it "
        "first only if the person wants to look before choosing."
    )
    return "\n".join(lines)


#: How many paths one type's shape is listed with. A composing agent needs the paths it
#: can bind, and a fold wide enough to pass this is one whose remaining paths are
#: siblings of ones already shown -- so the omission is REPORTED with the count rather
#: than silently trimmed, and the whole shape is still in the JSON this prose came from.
_MAX_PATHS_PER_TYPE = 40


def _flatten(node: Any, prefix: str = "") -> list[str]:
    """One ``"<path>: <type>"`` line per bindable path inside a shape node.

    PATHS, not nested JSON, because a path is what the agent copies into a Model field
    and a nested object costs it three lines to read one. The walk stops at an array
    (nothing below is addressable) and at an opaque object (nothing below is this
    catalog's to name), and says which of the two it was.
    """
    if not isinstance(node, dict):
        return []
    ntype = str(node.get("type", "?"))
    label = prefix or "(the whole value)"
    hints: list[str] = []
    keys = node.get("row_keys")
    if isinstance(keys, list) and keys:
        hints.append("row_keys: " + ", ".join(str(key) for key in keys))
    if node.get("names_the_row"):
        hints.append("names_the_row: " + str(node["names_the_row"]))
    if node.get("row_note"):
        hints.append(str(node["row_note"]))
    nested = node.get("nested_rows")
    if isinstance(nested, dict):
        for name, row in nested.items():
            if isinstance(row, dict):
                child = _flatten({"type": "array", **row}, f"{label}[].{name}")
                hints.append("nested rows (script only): {" + "; ".join(child) + "}")
    suffix = (" [" + "; ".join(hints) + "]") if hints else ""
    if node.get("opaque") is True:
        keyed = node.get("keyed_by") or "ids"
        return [f"{label}: object, keyed by {keyed}{suffix}"]
    properties = node.get("properties")
    if ntype == "object" and isinstance(properties, dict) and properties:
        out: list[str] = []
        for key, sub in properties.items():
            out.extend(_flatten(sub, f"{prefix}.{key}" if prefix else str(key)))
        return out
    tail = " (may be null)" if node.get("nullable") else ""
    if ntype == "array":
        tail += " -- a path cannot reach inside it"
    return [f"{label}: {ntype}{tail}{suffix}"]


def _render_rendering(payload: dict[str, Any]) -> list[str]:
    """The per-type rendering advice a page needs for a list, a record or a time."""
    advice = payload.get("rendering")
    if not isinstance(advice, dict) or not advice:
        return []
    lines = ["", "Drawing a type a data-dashboard-field cell shows raw:"]
    lines.extend(f"  {kind}: {how}" for kind, how in advice.items() if isinstance(how, str))
    return lines


def _render_types(payload: dict[str, Any]) -> str:
    """The data-type catalog as the agent reads it: one type, then its paths.

    The four facts the composing agent needs lead each type -- what it is called, which
    fold it is folded from, what keys it, and how far it has been folded -- and the
    shape follows as paths it can paste. ``folded_through`` is spelled out in words
    where it is absent, because "not read" and "nothing folded yet" are the two answers
    a reader must not merge, and a bare ``null`` beside a ``0`` invites exactly that.
    """
    rows = payload.get("types")
    if not isinstance(rows, list) or not rows:
        return (
            "No data type came back, so there is nothing to bind a dashboard field to "
            "yet. Tell the human: this gateway's fold registry answered empty."
        )
    lines = [
        f"{len(rows)} data types you can bind a dashboard field to. Each one is a fold "
        "of your crew log; bind a field by naming the type and a path from its list.",
    ]
    unread = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        source = row.get("source_fold")
        lines.append("")
        head = f"  `{name}` -- {row.get('keyed_by')}-keyed"
        if source and source != name:
            head += f", derived from the `{source}` fold"
        lines.append(head)
        seq = row.get("folded_through")
        if isinstance(seq, int):
            lines.append(f"    folded through seq {seq}")
        else:
            unread = True
            lines.append("    folded through: not read -- see the note below")
        paths = _flatten(row.get("shape"))
        shown = paths[:_MAX_PATHS_PER_TYPE]
        if shown:
            lines.append("    paths:")
            lines.extend(f"      {line}" for line in shown)
        if len(paths) > len(shown):
            lines.append(f"      ... and {len(paths) - len(shown)} more paths under this type")
    unknown = str(payload.get("unknown_type") or "unknown")
    lines.append("")
    if unread:
        # SAID ONCE, and said at all. "not read" and "folded through 0" are the two
        # answers a composing agent must not merge -- one is a fold it cannot see, the
        # other a fold that has consumed nothing -- and repeating the distinction on
        # every unread row would spend a screenful of the agent's context on one fact.
        lines.append(
            "A type marked 'not read' has a position this call did not fetch, which is "
            "NOT the same as 0: 0 means that fold has consumed nothing, 'not read' "
            "means nobody looked. You may still bind to it."
        )
    lines.append(
        f"A path typed `{unknown}` is one this catalog could not type: the fold renders "
        "null until something fills it. Binding one is allowed and it may draw nothing, "
        "so prefer a path with a real type."
    )
    lines.extend(_render_rendering(payload))
    return "\n".join(lines)


def _render_preview(preview: dict[str, Any]) -> str:
    """The staged page, its link, and how to put it live.

    The link leads, because it is the only part the person needs: a preview is the
    look they asked for, and it changes nothing. The apply line is last, and it tells
    the agent to re-read its [DASHBOARD] block first, because the person may already
    have pressed Keep or Discard on the preview.
    """
    fields = preview.get("fields")
    lines = [
        f"Staged for a look -- NOTHING has changed yet. Give the person this link, "
        f"as written: [Open the dashboard preview]({preview.get('preview_url')})",
        "",
    ]
    lines.append(
        f"It is template `{preview.get('template_id')}` v"
        f"{preview.get('template_version')}, titled "
        f"{str(preview.get('title') or '')!r}."
    )
    if isinstance(fields, list) and fields:
        left_out = preview.get("left_out_count")
        more = (
            f", and {left_out} more fields not loaded"
            if isinstance(left_out, int) and left_out > 0
            else ""
        )
        lines.append(f"It shows: {', '.join(str(f) for f in fields)}{more}.")
    lines.append("")
    lines.append(
        f"dashboard_apply with template_id `{preview.get('template_id')}` puts it live. "
        "The person may also press Keep or Discard on the preview themselves, so "
        "re-read your [DASHBOARD] block before calling dashboard_apply."
    )
    return "\n".join(lines)


#: How many unknown requested names one reply echoes back.
_NAMES_ECHOED: Final[int] = 20


def _only_named(payload: dict[str, Any], names: list[str]) -> tuple[dict[str, Any], str]:
    """*payload* cut to the fields *names* lists, and a line naming any the page lacks.

    A mistake row stays when its field is named or it names one as the field to use
    instead: a refused wrong name is the lesson about the field it should have been.
    """
    rows = [row for row in payload.get("fields") or [] if isinstance(row, dict)]
    on_page = [str(row.get("field")) for row in rows]
    wanted = set(names)
    cut = {
        **payload,
        "fields": [row for row in rows if row.get("field") in wanted],
        "mistakes": [
            row
            for row in payload.get("mistakes") or []
            if isinstance(row, dict)
            and (row.get("field") in wanted or row.get("use_instead") in wanted)
        ],
    }
    # A requested name the template leaves out is answered on the left-out line.
    left_out = payload.get("left_out")
    held = set(left_out) if isinstance(left_out, list) else set()
    cut["left_out"] = [name for name in dict.fromkeys(names) if name in held]
    cut["left_out_filtered"] = True
    unknown = [n for n in dict.fromkeys(names) if n not in on_page and n not in held]
    if not unknown:
        return cut, ""
    missing = ", ".join(f"`{name[:64]}`" for name in unknown[:_NAMES_ECHOED])
    if len(unknown) > _NAMES_ECHOED:
        missing += f" and {len(unknown) - _NAMES_ECHOED} more"
    line = f"Not a field on your page: {missing}. Its fields are: {', '.join(on_page)}."
    count = payload.get("left_out_count")
    if isinstance(count, int) and isinstance(left_out, list) and count > len(left_out):
        # The route names only a sample of the left-out fields, so a name past it
        # cannot be told apart from one the template never declared.
        line += (
            f" This template also leaves out {count} fields past the "
            f"{MAX_TEMPLATE_FIELDS}-field limit and names only {len(left_out)}, so "
            "such a name may be one of them; either way it is not loaded and a write "
            "to it is refused."
        )
    return cut, line


def _left_out_line(payload: dict[str, Any]) -> str:
    """The fields past the template's ceiling: not loaded, so a write to one is refused.

    The count is exact and the names are the route's bounded sample; after a
    *names* filter (:func:`_only_named`) only the requested ones are listed.
    """
    left_out = payload.get("left_out")
    count = payload.get("left_out_count")
    if not isinstance(left_out, list) or not left_out:
        return ""
    if not isinstance(count, int) or isinstance(count, bool) or count < len(left_out):
        count = len(left_out)
    shown = ", ".join(f"`{n}`" for n in left_out)
    more = count - len(left_out)
    if more and not payload.get("left_out_filtered"):
        shown += f" and {more} more"
    return (
        f"Left out ({count} past the {MAX_TEMPLATE_FIELDS}-field limit; not loaded, "
        f"their cells stay empty): {shown}"
    )


def _render_fields(payload: dict[str, Any], names: list[str] | None = None) -> str:
    """The field list and mistake book as the agent reads them.

    PROSE rather than the raw JSON, because the reader spends context on this and
    the JSON's shape is not the message: what matters is which fields are the
    agent's to write, which are already recorded, and which of its own past guesses
    were wrong. The mistake rows lead with the count, so the one made five times is
    the one read first.

    *names* (the tool's optional argument) keeps only those fields and their mistake
    rows; without it every field is listed.
    """
    unknown_line = ""
    if names:
        payload, unknown_line = _only_named(payload, names)
    template = payload.get("template")
    lines: list[str] = []
    if not isinstance(template, dict):
        lines.append(
            "You have no dashboard page yet, so there is no field to write. Write your "
            "own HTML page (view.html) with the dashboard skill: dashboard_save it, then "
            "dashboard_apply it."
        )
    else:
        lines.append(
            f"Dashboard: template `{template.get('id')}` version "
            f"{template.get('version')}, your copy at version "
            f"{payload.get('instance_version')}."
        )
        if unknown_line:
            lines.append(unknown_line)
        # The roster and the left-out line come before any value: a reply cut at the
        # response limit keeps every name the agent may write and the overflow note.
        roster = [str(r.get("field")) for r in payload.get("fields") or [] if isinstance(r, dict)]
        if roster:
            lines.append(f"Field names ({len(roster)}): {', '.join(roster)}")
        if left_out_line := _left_out_line(payload):
            lines.append(left_out_line)
        note = payload.get("upkeep_note")
        if isinstance(note, str) and note:
            lines.append(note)
        rows = payload.get("fields")
        if isinstance(rows, list) and rows:
            lines.append("")
            lines.append("Fields:")
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if row.get("source") == "agentic":
                    lines.append(f"  {row.get('field')} ({row.get('type')}) -- YOURS to write")
                    upkeep = row.get("upkeep")
                    if isinstance(upkeep, dict):
                        # What it means, when to write it, how -- and the helper that
                        # fetches the data when the crew log does not hold it.
                        lines.append(f"    means: {upkeep.get('means')}")
                        lines.append(f"    when: {upkeep.get('when')}")
                        lines.append(f"    how: {upkeep.get('how')}")
                        if upkeep.get("helper"):
                            lines.append(
                                f"    helper: python3 {upkeep['helper']} --help (prints the "
                                "dashboard_write payload; if you have no shell, write the "
                                "value you can read instead)"
                            )
                    schema = row.get("schema")
                    if isinstance(schema, dict) and set(schema) != {"type"}:
                        # The nested shape whole: the write is refused for any key
                        # it does not list, so the agent needs every key it does.
                        lines.append("    shape: " + json.dumps(schema, ensure_ascii=False))
                    if row.get("written") is True:
                        at = row.get("written_at")
                        lines.append(
                            "    current value"
                            + (f" (written {at})" if at else "")
                            + ": "
                            + json.dumps(row.get("value"), ensure_ascii=False)
                        )
                    elif row.get("written") is False:
                        lines.append("    current value: not written yet")
                    limit = row.get("stale_after_s")
                    if isinstance(limit, int) and not isinstance(limit, bool):
                        lines.append(
                            "    stale_after_s: 0 (never out of date)"
                            if limit == 0
                            else f"    stale_after_s: {limit}"
                            + (" (out of date now)" if row.get("stale") is True else "")
                        )
                else:
                    summary = row.get("summary")
                    lines.append(
                        f"  {row.get('field')} ({row.get('type')}) -- read from the "
                        f"{row.get('fold')} fold at {row.get('path')}"
                        + (f"; now: {summary}" if summary else "")
                    )
    mistakes = payload.get("mistakes")
    if isinstance(mistakes, list) and mistakes:
        lines.append("")
        lines.append("Your mistake book (refused writes you have made before):")
        for row in mistakes:
            if not isinstance(row, dict):
                continue
            times = "once" if row.get("count") == 1 else f"{row.get('count')} times"
            fix, field, reason = row.get("use_instead"), row.get("field"), row.get("reason")
            # A NAME mistake is corrected by another field. A VALUE mistake is
            # corrected by a later write to the same one, so its lesson is the reason.
            if fix and fix != field:
                tail = f" -- use `{fix}` instead"
            elif fix:
                tail = (
                    f" -- {reason} (a later write fixed it)"
                    if reason
                    else " -- a later write fixed it"
                )
            else:
                tail = f" -- {reason}"
            lines.append(f"  {times}: {row.get('code')} on `{field}`{tail}")
    elif isinstance(template, dict):
        lines.append("")
        lines.append(
            "None of your most-repeated refused writes is to these fields."
            if names
            else "Your mistake book is empty: no write of yours has been refused."
        )
    history = payload.get("history")
    if isinstance(history, list) and history:
        lines.append("")
        lines.append("Your page's history, oldest first:")
        for row in history:
            if not isinstance(row, dict):
                continue
            lines.append(
                f"  v{row.get('instance_version')}: {row.get('action')} "
                f"`{row.get('template_id')}`"
            )
    retained = payload.get("rollback_versions")
    if isinstance(retained, list) and retained:
        lines.append("")
        # The RETAINED versions, which is a shorter list than the history above: a
        # rollback can only reach a payload still on disk, and naming a version the
        # history mentions but the store has dropped is a refusal an agent can avoid
        # by reading this line.
        lines.append(
            "Versions dashboard_rollback can still reach: " + ", ".join(str(v) for v in retained)
        )
    budget = payload.get("retry_budget")
    if budget:
        lines.append("")
        lines.append(
            f"A refused write names the fields you could have used. Fix it from that "
            f"list and retry; after {budget} tries, ask the human."
        )
    lines.extend(_render_rendering(payload))
    return "\n".join(lines)


def _empty_value_for(field: str, sk: str) -> Any:
    """The value ``clear: true`` writes to *field*: ``{}`` for an object field, else ``[]``.

    The type comes from the field list ``dashboard_fields`` shows, which is the
    declared type the write route checks against. Nothing is refused here. The write
    route answers every clear: a string, number or boolean field with ``wrong_type``,
    a fold-sourced field with ``field_not_agentic`` and a field the list does not name
    with ``unknown_field``, each recorded in the mistake book. A refusal here would
    repeat that answer and keep it out of the book.

    A field list that cannot be read gets ``[]`` as well, so emptying an array field
    does not depend on the fields route answering. An object field cleared then is
    refused by the write route as ``wrong_type``, and the next clear that can read
    the list writes ``{}``.
    """
    d = _get(
        "/api/agent-panel/dashboard/fields",
        session_key=sk,
        timeout=DASHBOARD_FIELDS_READ_TIMEOUT_SECS,
    )
    rows = None if d.get("error") else d.get("fields")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and row.get("field") == field:
                return {} if row.get("type") == "object" else []
    return []


def _call_tool(name: str, raw_args: dict[str, Any]) -> str:
    """Guarded entry point — schema validation and SEL audit live in the wrapper."""
    return call_tool_with_logging(
        name,
        raw_args,
        _validate_args,
        _call_tool_inner,
        session_key=_resolve_session_key() or SERVER_NAME,
        downstream_service=SERVER_NAME,
    )


#: This server consumes the per-call caller block the gateway injects rather
#: than reading identity from its own process, and refuses a caller the gateway
#: cannot name — so it is safe in the shareable set. Kept in step with
#: ``mcp_discovery._MANAGED_SERVERS_CALLER_AWARE`` by a ratchet test.
ADVERTISE_CALLER_IDENTITY = SERVER.advertise_caller_identity


def run_mcp_server() -> None:
    """Run the MCP stdio server — reads JSON-RPC from stdin, writes to stdout."""
    # An enforced harness hands this server a one-time pickup in place of the secret
    # it withholds (``agent_ipc_client``); redeem it before the first request, since
    # listing the tools already reads the tool policy. A no-op once the early answers
    # ran it (``mcp_entry.EARLY_ANSWERS``).
    _redeem_pickup()
    run_mcp_stdio_loop(
        SERVER.name, SERVER.version, _list_tools, _call_tool, **SERVER.loop_options()
    )


if __name__ == "__main__":  # pragma: no cover - process entry
    logging.basicConfig(level=logging.INFO)
    run_mcp_server()
