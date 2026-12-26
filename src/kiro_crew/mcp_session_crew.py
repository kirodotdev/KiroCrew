"""``crew=`` on the five session tools: the MCP half (rfc-conductor-remote-dispatch.md, wave 1).

The gateway decides everything (switch, caller, crew, target fence, redaction) in
``dashboard/handlers/remote_dispatch_routes.py``; the bodies here only carry the
call on the same ``/api/session-control/*`` route the local verb uses and render
the answer. :func:`with_crew_schema` (kept with the server's tool list in
``kiro_crew.mcp_dashboard_tool_list``) adds the ``crew`` argument to the advertised
schemas while ``work_ledger.remote_dispatch`` is on, and leaves them untouched
while it is off.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from kiro_crew.conductor_patrol import reply_line
from kiro_crew.mcp_dashboard_tool_list import (  # noqa: F401 - served as this module's own
    CREW_TOOLS,
    with_crew_schema,
)
from kiro_crew.mcp_session_once import (
    CREW_CLOSE_MAY_STILL_LAND,
    LOST_REPLY_ATTEMPTS,
    _post_once,
    lost_reply_error,
    possible_double,
)
from kiro_crew.mcp_session_read_fit import fit_read_reply
from kiro_crew.mcp_tools.dashboard_client import DashboardError
from kiro_crew.mcp_tools.table import ToolContext
from kiro_crew.platform import redact_via_context as redact


def jobs_stopped(resp: dict[str, Any]) -> str:
    """The close receipt's line for the background jobs the close stopped, or ""."""
    running = resp.get("background_jobs_running")
    if isinstance(running, int) and not isinstance(running, bool) and running > 0:
        return (
            f" It had {running} background job(s) running when its tab closed; this "
            "receipt does not confirm that they stopped."
        )
    return ""


def _on(resp: dict[str, Any]) -> str:
    name = resp.get("crew_name") or resp.get("crew") or ""
    return f"on crew `{name}`"


#: Hub refusals that mean the request may have reached the crew while its answer
#: never came back (``remote_dispatch_routes.peer_call``): a reply cut off partway,
#: no reply at all, or a crew route that raised. The crew may have acted, so none is
#: a refusal.
_CREW_MAY_HAVE_ACTED = frozenset(
    {"crew_peer_interrupted", "crew_peer_server_fault", "proxy_peer_unreachable"}
)


def _unknown_outcome(
    refused: DashboardError,
    verb: str,
    outcome: str,
    check: str,
    *,
    tries: int = LOST_REPLY_ATTEMPTS,
) -> str:
    """The reply for a crew *verb* that may still have happened, or "" for a refusal.

    *tries* is how many posts went out, as in :func:`lost_reply_error`.
    """
    if refused.body.get("transport_error"):
        return lost_reply_error(verb, outcome, check, refused, tries=tries)
    if refused.code in _CREW_MAY_HAVE_ACTED:
        return (
            f"Error: the crew did not answer this {verb} ({refused.error}). The {outcome}. "
            f"Do NOT {verb} it again: {check} first."
        )
    return ""


def run_crew_create(args: dict[str, Any], ctx: ToolContext) -> str:
    payload = {
        k: args[k]
        for k in ("crew", "title", "agent", "agent_kind", "model", "work_item", "requires")
        if k in args
    }
    extra = sorted(k for k in args if k not in payload and args.get(k) not in (None, ""))
    if extra:
        return f"Error: session_create with crew does not take {', '.join(extra)}."
    try:
        # shortcut: a gateway older than this tool refuses the id fields with
        # crew_field_unsupported and opens nothing; restarting it clears that.
        created = _post_once(ctx, "/api/session-control/create", payload)
    except DashboardError as refused:
        unknown = _unknown_outcome(
            refused,
            "create",
            "crew session may still have been opened",
            "look for it on your board with work_ledger_read, or ask the user to "
            "check that crew's sidebar group",
        )
        if unknown:
            return redact(unknown)
        return redact(f"Error: could not create a session on that crew: {refused.error}")
    resp = created.resp
    title = f" ({resp['title']})" if resp.get("title") else ""
    agent = f" bound to `{resp['agent']}`" if resp.get("agent") else ""
    # The pin the crew stored, as the local create names its own.
    on_model = f" on model `{resp['model']}`" if resp.get("model") else ""
    note = f" The title was not set: {resp['title_error']}." if resp.get("title_error") else ""
    if resp.get("work_item_id"):
        note += f" It is bound to {resp['work_item_id']}; do not bind it again."
    if resp.get("decision_error"):
        note += (
            f" Your latest decision did not reach it ({resp['decision_error']}); "
            "record the decide again."
        )
    if resp.get("placed"):
        # Names can repeat across crews and an exact id wins over a name, so the
        # follow-up must carry the id the hub chose, not the name shown above.
        note += (
            f" The hub picked this crew by headroom; pass crew=`{resp.get('crew')}` "
            "(its id) on every follow-up call."
        )
    skipped = resp.get("skipped")
    names = [
        str(s.get("crew_name") or s.get("crew"))
        for s in (skipped if isinstance(skipped, list) else [])
        if isinstance(s, dict) and (s.get("crew_name") or s.get("crew"))
    ]
    if names:
        # A crew skipped because it already holds a worker for this item, left
        # running there (a create whose reply was lost).
        note += (
            f" Skipped {', '.join(f'`{n}`' for n in names)}: it already holds a "
            "worker for this item, left running there."
        )
    if "previous_branch" in resp:
        # Wave 8: a redispatch of a retired item. Two workers never share a branch.
        last = resp.get("previous_branch")
        start = f"start from `{last}` and " if last else ""
        note += (
            f" This item was retired from another crew: seed the worker to {start}"
            "push a NEW branch name."
        )
    # A bound worker's reports are pulled only on the conductor's work-ledger
    # patrol tick, so its create says whether one runs, as a local bind does.
    patrol = reply_line(resp) if resp.get("work_item_id") else ""
    if created.resent_unprotected:
        note += f" Warning: {possible_double('a second crew session may have been opened')}."
    return redact(
        f"\U0001f195 Opened `{resp.get('target')}`{title} {_on(resp)}{agent}{on_model}. It is empty "
        f"and waiting in that crew's sidebar group.{note} Pass crew and this key as "
        f"target to session_send, session_read_message, session_stop and session_close.{patrol}"
    )


def run_crew_send(args: dict[str, Any], ctx: ToolContext) -> str:
    payload: dict[str, Any] = {
        "crew": args["crew"],
        "target": args["target"],
        "message": args["message"],
    }
    if args.get("steer"):
        payload["steer"] = True
    try:
        sent = _post_once(ctx, "/api/session-control/send", payload)
    except DashboardError as refused:
        unknown = _unknown_outcome(
            refused,
            "send",
            "message may still have been delivered",
            "read the target with session_read_message and crew",
        )
        if unknown:
            return redact(unknown)
        return redact(f"Error: could not send to that crew session: {refused.error}")
    resp = sent.resp
    if resp.get("steered") is True:
        how = "steered into its running turn"
    elif args.get("steer"):
        how = "queued (the crew could not steer its running turn)"
    else:
        how = "delivered (queued if busy)"
    twice = (
        f" Warning: {possible_double('the message may have been delivered twice')}."
        if sent.resent_unprotected
        else ""
    )
    return redact(f"\U0001f4e8 Message {how} to `{resp.get('target')}` {_on(resp)}.{twice}")


def run_crew_read(args: dict[str, Any], ctx: ToolContext) -> str:
    query = (
        f"target={quote(str(args['target']))}&crew={quote(str(args['crew']))}"
        f"&limit={int(args.get('limit', 20))}"
    )
    if args.get("since") is not None:
        query += f"&since={int(args['since'])}"
    try:
        resp = ctx.client.get(f"/api/session-control/read?{query}", session_key=ctx.caller_key)
    except DashboardError as refused:
        return redact(f"Error: could not read that crew session: {refused.error}")
    state = "still working" if resp.get("running") else "idle"
    if "total" in resp:
        state += f"; total={resp['total']}"
    # Each line is redacted before the fit, which can cut a row short.
    head = redact(
        f"\U0001f4d6 `{resp.get('target', '')}` {_on(resp)} — {resp.get('title', '')} ({state})"
    )
    rows = [r for r in resp.get("messages") or [] if isinstance(r, dict)]
    lines = []
    for row in rows:
        at = f"[{row['index']}] " if "index" in row else ""
        lines.append(redact(f"{at}[{row.get('role') or '?'}] {row.get('content') or ''}"))

    def cursor_line(resume: int | None) -> str:
        if resume is not None or "next_since" in resp:
            since = resume if resume is not None else resp["next_since"]
            return f"Pass since={since} on your next read to see only what is new."
        if "total" in resp and resp.get("running"):
            return "No cursor while it is still working: read again without since."
        return ""

    text = fit_read_reply(
        head,
        lines or ["No messages yet."],
        [row.get("index") for row in rows] or [None],
        cursor_line,
        since_read=args.get("since") is not None,
        # Named by the read route for a caller on KAS, whose tool-result cut is smaller.
        budget=resp.get("read_budget"),
    )
    # A reply with no cursor line ends on its last row, not on the join's newline.
    return text.removesuffix("\n")


def run_crew_stop(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.post(
            "/api/session-control/stop",
            {"crew": args["crew"], "target": args["target"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        return redact(f"Error: could not stop that crew session: {refused.error}")
    if resp.get("compacting") is True:
        return redact(
            f"\u2139\ufe0f `{resp.get('target')}` {_on(resp)} is compacting its context, so "
            "the crew did not stop it; send session_stop again to force the stop."
        )
    return redact(f"\U0001f6d1 Stop sent to `{resp.get('target')}` {_on(resp)}.")


def run_crew_close(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.post(
            "/api/session-control/close",
            {"crew": args["crew"], "target": args["target"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        if refused.body.get("server_fault"):
            # The route raised after the close may have started: not a refusal.
            refused = DashboardError({**refused.body, "transport_error": True})
        unknown = _unknown_outcome(
            refused,
            "close",
            CREW_CLOSE_MAY_STILL_LAND,
            "read the target with session_read_message and crew",
            tries=1,
        )
        if unknown:
            return redact(unknown)
        return redact(f"Error: could not close that crew session: {refused.error}")
    return redact(
        f"\U0001f5d1\ufe0f Closed `{resp.get('target')}` {_on(resp)}; that crew archives it "
        f"to its own history.{jobs_stopped(resp)}"
    )
