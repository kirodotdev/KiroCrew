"""What each session-control tool of the ``kirocrew-dashboard`` server does when called.

One ``_run_session_*`` body per row of ``_session_tools``
(:mod:`kiro_crew.mcp_dashboard_session_tools`): each takes ``(args, ctx)``, sends the
request its row declares under the verified caller key, and renders the answer. The folder
filing ``session_create``, ``session_fork`` and ``session_revive`` share, and the renderers
of a session summary and of a gone row's close time, are defined here too.
:mod:`kiro_crew.mcp_dashboard` binds every name defined here, so each one reads, imports
and patches as ``kiro_crew.mcp_dashboard.<name>``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, NamedTuple
from urllib.parse import quote

from kiro_crew.conductor_patrol import reply_line
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_dashboard_caller_scope import (
    CREW_MODE_FOLDER_NOTE,
    _caller_app_scope,
    _caller_folder_id,
    _caller_in_crew_tree,
    _inherited_caller_folder,
    _refuse_tree_shaping_if_unverifiable,
)
from kiro_crew.mcp_dashboard_folder_tree import _chat_folder_paths
from kiro_crew.mcp_dashboard_references import (
    _ensure_chat_folder_path,
    _get_rows,
    _resolve_chat_folder_id,
    _resolve_chat_folder_ref,
)
from kiro_crew.mcp_session_once import (
    CLOSE_MAY_STILL_LAND,
    _post_once,
    call_deadline,
    lost_reply_error,
    possible_double,
    refuse_if_spent,
    wait_left,
)
from kiro_crew.mcp_session_read_fit import fit_read_reply
from kiro_crew.mcp_tools.dashboard_client import DashboardClient, DashboardError
from kiro_crew.mcp_tools.table import ToolContext
from kiro_crew.platform import redact_via_context as redact
from kiro_crew.validation_parts.input_bounds import (  # noqa: F401 - mcp_dashboard serves the caps
    BROADCAST_DELIVERY_BUDGET_SECS,
    BROADCAST_RESPONSE_MARGIN_SECS,
    BROADCAST_TARGET_ALLOWANCE_SECS,
    MAX_BROADCAST_TARGETS,
)


def _resolve_folder_for_new_session(
    ctx: ToolContext,
    folder_ref: str,
    verb: str,
    preflight: Callable[[str], str | None] | None = None,
    crew_project: bool = False,
    inherit_caller_folder: bool = False,
) -> tuple[str, str, str, str | None]:
    """``(folder_id, folder_label, made_note, error)`` for filing a NEW session.

    Shared by ``session_create``, ``session_fork`` and ``session_revive``, which file a session the same
    way: the reference is resolved with ``chat_folder_create``'s `parent`
    semantics -- missing path segments are CREATED -- and creating folders is
    tree shaping, so the same gate applies rather than a second authorization
    path: a caller that could not reshape the tree by creating a folder must not
    reach the same write by naming the path here. The gate's verified key is what
    the segment creation writes under, per its own contract.

    An empty reference resolves to ``("", "", "", None)``: nothing to file, unless
    ``inherit_caller_folder`` (``session_create`` only: a fork already lands beside
    its source and a revive keeps its own placement) files it in the caller's own
    folder. On that same create path ``/`` is the top level and a reference starting
    ``./`` is a path below the caller's own folder (the top level for an unfiled
    caller); fork and revive resolve both like any other path, as before.
    ``made_note`` names any path segments the mkdir -p walk created, and it is
    reported on BOTH outcomes -- those segments persist even when the create
    itself is then refused, the same partial-report posture chat_folder_create
    takes, since folder deletion is deliberately not a capability this server
    has.

    ``preflight`` closes that gap for the common case. The walk calls it just
    before its first create, with the deepest folder that already exists, and
    it returns an error string when the session create itself would be
    refused. That refusal ends the walk with nothing made, so a create that
    cannot succeed leaves no empty folder behind. Only a refusal that appears
    between the preflight and the create (a race, or a folder-create rate limit
    hit part-way down the path) can still strand segments.
    """
    folder_ref = folder_ref.strip()
    if not folder_ref:
        if not inherit_caller_folder:
            return "", "", "", None
        return (*_inherited_caller_folder(ctx), "", None)
    if folder_ref == "/" and inherit_caller_folder:
        return "", "", "", None
    relative = inherit_caller_folder and (folder_ref == "." or folder_ref.startswith("./"))
    if relative:
        folder_ref = folder_ref[2:].strip()
    gate_key, _gate_app, gate = _refuse_tree_shaping_if_unverifiable(ctx, verb)
    if gate:
        return "", "", "", gate
    # An app-scoped caller may create folders, but it can NEVER complete a
    # session create or fork (the endpoints refuse `app_scoped_caller`), so
    # resolving the folder for it would only leave created path segments behind
    # for a call that cannot succeed. This is a side-effect guard, not a second
    # authorization home: the endpoint's refusal stays authoritative for the
    # create itself.
    scope_rows, scope_err = _get_rows(ctx.client, "/api/chat/slots")
    if scope_err:
        return "", "", "", redact(f"Error: {scope_err}")
    root = _caller_folder_id(gate_key, scope_rows) if relative else ""
    if relative and not root and not folder_ref:
        # `./` from an unfiled caller names the top level.
        return "", "", "", None
    if _caller_in_crew_tree(gate_key, scope_rows):
        # A chat that turned Crew Mode on keeps its sessions out of the person's
        # folders: no path segment is created and the reply says so. With
        # *crew_project* (``session_create`` only, whose server route files nothing
        # for a Crew Mode caller) an EXISTING folder is still named, which gives the
        # child that folder's project directory.
        if not crew_project:
            return "", "", CREW_MODE_FOLDER_NOTE, None
        crew_folders, crew_err = _get_rows(ctx.client, "/api/chat/folders")
        if crew_err:
            return "", "", "", redact(f"Error: {crew_err}")
        # The shared resolver, creating nothing. A folder that does not exist (one
        # the conductor's instructions would have created) names no project
        # directory and is ignored like the folder itself: the dispatch goes ahead
        # unfiled and the note says so. An AMBIGUOUS reference is still refused: it
        # would pick a project directory nobody chose.
        crew_id, _created, crew_ref_err = _resolve_chat_folder_ref(
            folder_ref, crew_folders, create_missing=False, root=root
        )
        if crew_ref_err:
            if crew_ref_err.startswith("folder not found"):
                return "", "", CREW_MODE_FOLDER_NOTE, None
            return "", "", CREW_MODE_FOLDER_NOTE, redact(f"Error: {crew_ref_err}")
        # The id only: the session is not filed there, so no label says it is.
        return crew_id, "", CREW_MODE_FOLDER_NOTE, None
    if _caller_app_scope(gate_key, scope_rows):
        return (
            "",
            "",
            "",
            (
                "Error: an app-scoped session cannot create sessions, so there is "
                "nothing to file — folder resolution is refused before it would "
                "create path segments for a create that cannot succeed."
            ),
        )
    chat_folders, folders_err = _get_rows(ctx.client, "/api/chat/folders")
    if folders_err:
        return "", "", "", redact(f"Error: {folders_err}")
    fld_id, created_segments, fld_err = _ensure_chat_folder_path(
        folder_ref,
        chat_folders,
        client=ctx.client,
        session_key=gate_key,
        before_create=preflight,
        root=root,
    )
    made_note = ""
    if created_segments:
        made_note = f" (created folder path: {'/'.join(created_segments)})"
    if fld_err:
        # Refuse the whole create: the caller asked for a session filed in this
        # folder, and "created but unfiled" would silently honor half of that.
        # No SESSION exists yet; path segments the mkdir -p walk already created
        # DO persist and are reported in `made_note`.
        return "", "", made_note, redact(f"Error: {fld_err}{made_note}")
    return fld_id, _chat_folder_paths(chat_folders).get(fld_id, fld_id), made_note, None


def _summary_time(value: object) -> str:
    """The sidecar's ``generated_at`` (a ``time.time()`` float) as UTC ISO-8601."""
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError, OSError):
        return "at an unknown time"


def _closed_at_display(value: object) -> str:
    """A gone row's ``closed_at`` (crew-log epoch MILLISECONDS) as UTC ISO-8601.

    The close edge stamps ``entry.time`` from ``now_ms()``, so the value is in
    milliseconds; render it human-readable rather than as a raw epoch number. Falls
    back to the value's own string form when it is not a finite millisecond count,
    so a malformed stamp still shows something rather than raising in the renderer.
    """
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(value) / 1000.0))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError, OSError):
        return str(value)


def _render_session_summary(resp: dict[str, Any]) -> str:
    """Render a ``/api/session-control/summary`` body as compact text.

    The route has already bounded and redacted every field; this only formats
    it and says where the route left something out.
    """
    state_line = "still working" if resp.get("running") else "idle"
    state_line += _activity_suffix(resp)
    head = f"\U0001f9ed `{resp.get('target', '')}` — {resp.get('title', '')} ({state_line})"
    if not resp.get("enabled"):
        return (
            f"{head}\nSession summaries are switched off on this gateway "
            "(session_summary.enabled), so there is no digest to read. Use "
            "session_read_message instead."
        )
    intents = [i for i in (resp.get("intents") or []) if isinstance(i, dict)]
    if not intents:
        return (
            f"{head}\nNo summary has been written for this session yet (one is written "
            "at turn end once the session has enough turns). Use session_read_message "
            "instead."
        )
    when = _summary_time(resp.get("generated_at"))
    stale = " — STALE: newer turns exist." if resp.get("stale") else "."
    lines = [head, f"Summary written {when}{stale}"]
    for intent in intents:
        lines.append(f"- [{intent.get('state') or '?'}] {intent.get('title', '')}")
        lines.extend(f"    progress: {p}" for p in intent.get("progress") or [])
        if intent.get("progress_omitted"):
            lines.append(f"    ({intent['progress_omitted']} earlier progress item(s) not shown)")
        lines.extend(f"    next: {st}" for st in intent.get("next_steps") or [])
        if intent.get("next_steps_omitted"):
            lines.append(f"    ({intent['next_steps_omitted']} more next step(s) not shown)")
    if resp.get("intents_omitted"):
        lines.append(f"({resp['intents_omitted']} older intent(s) not shown.)")
    notes = resp.get("constraints") or []
    if notes:
        lines.append("Project notes:")
        lines.extend(f"- {n}" for n in notes)
    if resp.get("constraints_omitted"):
        lines.append(f"({resp['constraints_omitted']} more project note(s) not shown.)")
    return "\n".join(lines)


#: How the ``session_create`` reply names the fields the caller's crewmate profile
#: supplied. They are copied into the child's own slot when it is created, as a
#: per-session pick, so a later profile edit does not reach a child already open;
#: the note says "copied" so the reply does not read as a live link to the profile.
_PROFILE_COPY_NOTE = "copied from your Bot profile at creation"


class _Created(NamedTuple):
    """What one ``session_create`` folder walk plus create call came back with.

    ``resp`` is the create route's JSON reply, or ``None`` when no session was
    made. Then ``error`` is the text ``session_create`` replies with, and either
    ``refused`` is the create call's own refusal, or the folder walk stopped first
    and ``walk_refused`` is the last refusal a request of the walk raised (the
    create's dry run or a folder write; ``None`` when none raised one). A walk that
    stopped never sent the create, so no session can exist then, but a folder
    write whose reply was lost may have made a folder.
    """

    resp: dict[str, Any] | None
    folder_label: str
    made_note: str
    error: str
    refused: DashboardError | None
    walk_refused: DashboardError | None = None


class _RefusalCodes:
    """A dashboard client that remembers every refusal it raised."""

    def __init__(self, client: DashboardClient) -> None:
        self._client = client
        self.refusals: list[DashboardError] = []

    def _note(self, refused: DashboardError) -> DashboardError:
        self.refusals.append(refused)
        return refused

    def get(
        self, path: str, *, session_key: str | None = None, timeout: float | None = None
    ) -> Any:
        try:
            return self._client.get(path, session_key=session_key, timeout=timeout)
        except DashboardError as refused:
            raise self._note(refused)

    def post(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        session_key: str | None = None,
        timeout: float | None = None,
    ) -> Any:
        try:
            return self._client.post(path, body, session_key=session_key, timeout=timeout)
        except DashboardError as refused:
            raise self._note(refused)

    def patch(
        self, path: str, body: dict[str, Any] | None = None, *, session_key: str | None = None
    ) -> Any:
        return self._client.patch(path, body, session_key=session_key)

    def put(
        self, path: str, body: dict[str, Any] | None = None, *, session_key: str | None = None
    ) -> Any:
        return self._client.put(path, body, session_key=session_key)

    def delete(
        self, path: str, body: dict[str, Any] | None = None, *, session_key: str | None = None
    ) -> Any:
        return self._client.delete(path, body, session_key=session_key)


def _create_session(
    args: dict[str, Any],
    ctx: ToolContext,
    *,
    keep_walk: bool = False,
    deadline: float | None = None,
) -> _Created:
    """Run ``session_create``'s folder walk and create call, and return the reply.

    Shared by ``session_create``, which renders the reply as text, and
    ``work_dispatch``, which needs the key the route returned. ``keep_walk`` sends
    the walk through :class:`_RefusalCodes` so a refusal that stopped it comes
    back as ``walk_refused``; ``session_create`` has no use for it. *deadline* is
    when the tool call must answer by (:func:`call_deadline` from here by default),
    so the create waits only for what the folder walk left of the call.
    """
    if deadline is None:
        deadline = call_deadline()
    payload: dict[str, Any] = {"title": args.get("title", ""), "agent": args.get("agent", "")}
    if args.get("model"):
        payload["model"] = args["model"]
    if args.get("reasoning_effort"):
        payload["reasoning_effort"] = args["reasoning_effort"]
    if args.get("backend"):
        payload["backend"] = args["backend"]
    if args.get("agent_kind"):
        payload["agent_kind"] = args["agent_kind"]
    if args.get("autocompact_pct") is not None:
        # Set before the folder preflight below, so its dry-run probe carries the
        # value and a refused threshold creates no folder.
        payload["autocompact_pct"] = args["autocompact_pct"]
    if args.get("message") is not None:
        # Also before the preflight: a message the route refuses creates no folder.
        payload["message"] = args["message"]
    if args.get("skills") is not None:
        payload["skills"] = args["skills"]
    if runtime_fabric_on():
        from kiro_crew.dashboard_tools_fabric import add_create_fields  # noqa: PLC0415 -- on only

        add_create_fields(payload, args)
    for switch in ("include_memory", "include_lessons"):
        # Only a False is sent: an absent or true switch keeps its group, and a
        # body without the key is the one this call always sent.
        if args.get(switch) is False:
            payload[switch] = False

    def _refused(refused: DashboardError, suffix: str) -> str:
        return redact(
            f"could not create a session: {refused.error}{suffix}"
            f"{_create_refusal_remedy(refused, payload)}"
        )

    walk = _RefusalCodes(ctx.client)
    walk_ctx = (
        ToolContext(client=walk, caller=ctx.caller, caller_key=ctx.caller_key) if keep_walk else ctx
    )

    def _preflight_create(deepest_id: str) -> str | None:
        # The same create, as a dry run, against the folder the new path
        # segments would hang from. Its refusal is the real create's, rendered
        # WITHOUT the `Error:` prefix: `_resolve_folder_for_new_session` adds
        # one to whatever the walk returns, and two of them read as a bug.
        probe = {**payload, "dry_run": True}
        if deepest_id:
            probe["folder_id"] = deepest_id
        try:
            walk_ctx.client.post("/api/session-control/create", probe, session_key=ctx.caller_key)
        except DashboardError as refused:
            return _refused(refused, " (no folder was created)")
        return None

    try:
        # Before the walk, which can make folders: a spent call changes nothing.
        refuse_if_spent(deadline)
    except DashboardError as refused:
        return _Created(None, "", "", f"Error: {_refused(refused, '')}", refused)
    folder_ref = str(args.get("folder") or "")
    fld_id, folder_label, made_note, fld_err = _resolve_folder_for_new_session(
        walk_ctx,
        folder_ref,
        "filing a new session at creation",
        preflight=_preflight_create,
        crew_project=True,
        inherit_caller_folder=True,
    )
    if fld_err:
        return _Created(None, "", made_note, fld_err, None, next(reversed(walk.refusals), None))
    if fld_id:
        payload["folder_id"] = fld_id
        if not folder_ref.strip():
            # Inherited from the caller: it files the child, and the route keeps
            # the child's project the caller's instead of the folder's.
            payload["folder_inherited"] = True
    try:
        created = _post_once(ctx, "/api/session-control/create", payload, deadline=deadline)
    except DashboardError as refused:
        if refused.body.get("transport_error"):
            lost = redact(
                lost_reply_error(
                    "create",
                    "session may still have been opened",
                    "look for it with session_status",
                    refused,
                )
                + made_note
            )
            return _Created(None, "", made_note, lost, refused)
        return _Created(None, "", made_note, f"Error: {_refused(refused, made_note)}", refused)
    if created.resent_unprotected:
        made_note += f" Warning: {possible_double('a second session may have been opened')}; check session_status."
    if runtime_fabric_on() and created.resp.get("dispatch_note"):
        made_note += f" Warning: {created.resp['dispatch_note']}"
    if fld_id and str(created.resp.get("folder_id") or "") != fld_id:
        # The route filed it elsewhere (a Bot's home) or nowhere: name no folder.
        folder_label = ""
    return _Created(created.resp, folder_label, made_note, "", None)


def _run_session_create(args: dict[str, Any], ctx: ToolContext) -> str:
    from kiro_crew.session_harness_preview import mcp_refusal

    preview_off = mcp_refusal(args)
    if preview_off is not None:
        return preview_off
    if args.get("requires") is not None and "crew" not in args and not args.get("work_item"):
        return "Error: requires is taken only with crew or work_item."
    if runtime_fabric_on():
        from kiro_crew.dashboard_tools_fabric import create_refusal  # noqa: PLC0415 -- on only

        refused_here = create_refusal(args)
        if refused_here:
            return refused_here
    if args.get("work_item") and "crew" not in args:
        from kiro_crew.remote_dispatch import remote_dispatch_enabled

        if not remote_dispatch_enabled():
            return "Error: work_item is taken only with crew; bind a local session with work_ledger_record."
        # Wave 5: no crew named, so the hub places the item on one.
        from kiro_crew.mcp_session_crew import run_crew_create

        return run_crew_create(args, ctx)
    if "crew" in args:
        if args.get("backend"):
            return "Error: backend is taken only for a session on this gateway, not with crew."
        from kiro_crew.mcp_session_crew import run_crew_create

        return run_crew_create(args, ctx)
    created = _create_session(args, ctx)
    if created.resp is None:
        return created.error
    resp, folder_label, made_note = created.resp, created.folder_label, created.made_note
    crew_mode = bool(resp.get("crew_mode") or resp.get("folder_ignored"))
    filed = f" filed in `{folder_label}`" if folder_label and not crew_mode else ""
    on_model = f" on model `{resp['model']}`" if resp.get("model") else ""
    if resp.get("reasoning_effort"):
        on_model += f" at reasoning effort `{resp['reasoning_effort']}`"
    if resp.get("backend"):
        on_model += f" on harness `{resp['backend']}`"
        if resp.get("failover_from"):
            on_model += f" (agent.acp_failover moved it from `{resp['failover_from']}`)"
    # Name what the caller did not choose, so a conductor reading its own reply
    # learns the child runs on its profile's pick rather than the default.
    inherited = resp.get("inherited") or []
    if inherited:
        on_model += f" ({_PROFILE_COPY_NOTE}: {', '.join(inherited)})"
    if resp.get("inherited_model_dropped"):
        on_model += (
            " (your Bot profile's worker model is not usable here, so the "
            "session starts on the default model; fix the profile or pass `model`)"
        )
    if resp.get("autocompact_pct") is not None:
        on_model += f", auto-compacting at {resp['autocompact_pct']:g}%"
    if resp.get("skills"):
        on_model += f", triggering only {', '.join(f'`{k}`' for k in resp['skills'])}"
    if resp.get("context_withheld"):
        on_model += f", without {' and '.join(resp['context_withheld'])}"
    opened = f"\U0001f195 Opened `{resp.get('target')}` ({resp.get('title')}){filed}{on_model}.{made_note} "
    guidance = str(resp.get("guidance") or "")
    if guidance:
        # A code channel's conductor: it cannot read the worker's transcript, so
        # it is told what it CAN do (the state read and the worker's link).
        link = str(resp.get("dashboard_link") or "")
        link_line = f" Dashboard: {link}" if link else ""
        # A first message that did not land is still named (the conductor's only
        # word that its worker got nothing); the rest of that line points at a
        # transcript read this caller is not given.
        failed = resp.get("delivery_error")
        undelivered = (
            _first_message_line({"message": ""}, resp) + " "
            if args.get("message") is not None and isinstance(failed, dict)
            else ""
        )
        return redact(f"{opened}{undelivered}{guidance}{link_line}" + reply_line(resp))
    # A Crew Mode chat's worker is in the sidebar but filed in no folder.
    where = (
        "the user's sidebar, unfiled (this chat is in conductor mode)"
        if crew_mode
        else "the user's sidebar"
    )
    return redact(
        opened
        + _first_message_line(
            {"message": args["message"]} if args.get("message") is not None else {}, resp, where
        )
        + reply_line(resp)
        + _worker_capabilities_line(resp)
        + _mcp_receipt_line(resp)
    )


def _mcp_receipt_line(resp: dict[str, Any]) -> str:
    """The worker MCP receipt with the runtime fabric on; off, nothing, as on main."""
    if runtime_fabric_on():
        from kiro_crew.worker_mcp_selection import receipt_line  # noqa: PLC0415 -- on only

        return receipt_line(resp)
    return ""


def _first_message_line(
    payload: dict[str, Any], resp: dict[str, Any], where: str = "the user's sidebar"
) -> str:
    """What became of the create's first message, or that the session is empty."""
    if "message" not in payload:
        return f"It is empty and waiting in {where}; watch it with session_read_message."
    failed = resp.get("delivery_error")
    if isinstance(failed, dict):
        return (
            f"Your first message was NOT delivered: {failed.get('error')} "
            f"({failed.get('code')}). The session is kept; session_send to it to retry."
        )
    receipt = resp.get("delivery") or {}
    if receipt.get("started"):
        return "It started a turn on your first message; watch it with session_read_message."
    return "Your first message is queued for its next turn; poll it with session_read_message."


def _worker_capabilities_line(resp: dict[str, Any]) -> str:
    """The gateway's line on what a crewmate's own worker can use, when it sent one."""
    note = resp.get("worker_capabilities")
    return f"\n{note}" if isinstance(note, str) and note else ""


def _create_refusal_remedy(refused: DashboardError, payload: dict[str, Any]) -> str:
    """The one refusal a caller can act on by itself, with the two real remedies.

    ``memory_delegation_denied`` is deliberately terse on the wire -- it names
    neither the store nor the member, so a guessed agent name is never confirmed --
    and that terseness is what left callers inventing remedies that do not exist
    (a memory-store setting under Settings > Crew: a crew member's memory binding is
    immutable, and the dashboard offers no such control). The remedy is appended
    HERE, in the tool reply, because it holds for the whole refusal class and
    discloses nothing the refusal withholds: dispatch the TEMPLATE of that name on
    the caller's own memory (what a one-item worker needs), or let the owner's own
    tab make the create. A request that already asked for the template gets the
    owner's remedies alone, since the first is what it just tried.

    Picking the agent again in the refused chat is NOT a remedy, and the text says
    so because it is the one a reader reaches for. Every chat that gets here has
    messages: a different member is refused ``member_session_pinned``, and the same
    agent is recorded through ``record_agent_selection(replace=True)``, which never
    vouches. The binder that does vouch runs only for a chat with no messages, which
    is why a NEW chat with this session's agent is a remedy that works.
    """
    # The create route's refusals of a ``backend`` that cannot start here
    # (``messaging_api/spawn._requested_backend``), named by the code the tool
    # description promises, so a conductor can branch on it.
    if refused.code in ("unknown_backend", "backend_not_installed", "backend_restart_required"):
        return (
            f" (code `{refused.code}`). Pick a backend from that list, or omit `backend` "
            "to run on the default harness."
        )
    if refused.code != "memory_delegation_denied":
        return ""
    if payload.get("agent_kind") == "template":
        return (
            " The template dispatch binds this session's OWN memory, and that binding is "
            "what could not be verified. A member's memory binding cannot be changed in "
            "Settings, and picking an agent again in this chat does not verify it. The "
            "owner can run the dispatch from their own chat tab, or start a new chat with "
            "this session's agent (a new chat is verified when it is created) and "
            "dispatch from there."
        )
    return (
        " The agent you named is a Bot whose private memory this session may "
        "not bind; a member's memory binding cannot be changed in Settings. Re-send "
        'with `agent_kind: "template"` to run that agent\'s shared template on your own '
        "memory (a kirocrew-worker needs no memory of its own), or ask the owner to run "
        "this dispatch from their own chat tab."
    )


def _run_session_fork(args: dict[str, Any], ctx: ToolContext) -> str:
    # Before the folder walk, so the fork waits only for what the walk left.
    deadline = call_deadline()
    payload = {"source": args.get("source", ""), "title": args.get("title", "")}
    if args.get("at_message_index") is not None:
        payload["at_message_index"] = args["at_message_index"]
    try:
        # Before the walk, which can make folders: a spent call changes nothing.
        refuse_if_spent(deadline)
    except DashboardError as refused:
        return redact(f"Error: could not fork the session: {refused.error}")
    fld_id, folder_label, made_note, fld_err = _resolve_folder_for_new_session(
        ctx, str(args.get("folder") or ""), "filing a forked session at creation"
    )
    if fld_err:
        return fld_err
    if fld_id:
        payload["folder_id"] = fld_id
    try:
        forked = _post_once(ctx, "/api/session-control/fork", payload, deadline=deadline)
    except DashboardError as refused:
        if refused.body.get("transport_error"):
            lost = lost_reply_error(
                "fork",
                "forked session may still have been opened",
                "look for it with session_status",
                refused,
            )
            return redact(lost + made_note)
        return redact(f"Error: could not fork the session: {refused.error}{made_note}")
    resp = forked.resp
    if forked.resent_unprotected:
        made_note += f" Warning: {possible_double('a second fork may have been opened')}; check session_status."
    filed = f" filed in `{folder_label}`" if folder_label else ""
    return redact(
        f"\U0001f500 Forked `{resp.get('source')}` into `{resp.get('target')}` "
        f"({resp.get('title')}) carrying {resp.get('messages')} message(s){filed}."
        f"{made_note} It is idle and waiting in the user's sidebar; seed it with "
        "session_send and watch it with session_read_message."
    )


def _run_session_stop(args: dict[str, Any], ctx: ToolContext) -> str:
    if "crew" in args:
        from kiro_crew.mcp_session_crew import run_crew_stop

        return run_crew_stop(args, ctx)
    try:
        resp = ctx.client.post(
            "/api/session-control/stop",
            {"target": args["target"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        return f"Error: could not stop that session: {refused.error}"
    target = resp.get("target", args["target"])
    info = resp.get("info")
    if resp.get("compacting"):
        # The target's own compaction declined the stop and its turn goes on:
        # "nothing to stop" would read as an idle target. Worded as
        # ``session_run_queued`` words the same decline.
        return f"\u2139\ufe0f `{target}` is compacting its context, so nothing was stopped."
    # ``worker_recovery.RETRY_DROPPED``, which this process does not import.
    if runtime_fabric_on() and info == "held retry dropped":
        return f"\U0001f6d1 `{target}` was between turns: its held automatic retry was dropped."
    if info:
        # Two different facts share this reply and must not read alike. A
        # target that was never running has nothing to stop; one whose
        # cooperative cancel is still in flight IS stopping, and a re-sent
        # stop lands there routinely — telling that caller "nothing to
        # stop" would report the opposite of what happened and invite it to
        # act as though the target were still free-running.
        if resp.get("already_stopping"):
            return f"\u2139\ufe0f `{target}`: {info} — the earlier stop still stands."
        return f"\u2139\ufe0f `{target}`: {info} — nothing to stop."
    return f"\U0001f6d1 Stop sent to `{target}`. Its transcript now shows the stop card."


def _run_session_end_wait(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.post(
            "/api/session-control/end-wait",
            {"target": args["target"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        return f"Error: could not end that session's wait: {refused.error}"
    target = resp.get("target", args["target"])
    if not resp.get("ended"):
        info = resp.get("info") or "not sleeping in the wait tool"
        return f"\u2139\ufe0f `{target}`: {info}. Nothing to end."
    return (
        f"\u23f0 End-wait sent to `{target}`. Its wait returns on the next "
        "keepalive ping (within about 5s) and the turn continues."
    )


def _run_session_retry(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        retried = _post_once(ctx, "/api/session-control/retry", {"target": args["target"]})
    except DashboardError as refused:
        if refused.body.get("transport_error"):
            return lost_reply_error(
                "retry",
                "failed turn may still have been started again",
                "read the target with session_read_message",
                refused,
            )
        return f"Error: could not retry that session's turn: {refused.error}"
    resp = retried.resp
    target = resp.get("target", args["target"])
    twice = (
        f" Warning: {possible_double('the turn may have been retried twice')}."
        if retried.resent_unprotected
        else ""
    )
    return redact(
        f"\U0001f501 Retry started in `{target}`. Its transcript shows the resume row; "
        f"read it with session_read_message.{twice}"
    )


def _run_session_continue(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        continued = _post_once(ctx, "/api/session-control/continue", {"target": args["target"]})
    except DashboardError as refused:
        if refused.body.get("transport_error"):
            return lost_reply_error(
                "continue",
                "continuation may still have been queued",
                "read the target with session_read_message",
                refused,
            )
        return f"Error: could not continue that session: {refused.error}"
    resp = continued.resp
    target = resp.get("target", args["target"])
    body = resp.get("body", "continued")
    if body == "resumed":
        how = "its last turn was interrupted, so it was told to pick that turn up"
    else:
        how = "its last turn had ended, so it was told to carry on"
    twice = (
        f" Warning: {possible_double('it may have been told to continue twice')}."
        if continued.resent_unprotected
        else ""
    )
    return redact(
        f"\u25b6\ufe0f Continue sent to `{target}` ({body}): {how}. "
        f"Read the result with session_read_message.{twice}"
    )


def _run_session_set_model(args: dict[str, Any], ctx: ToolContext) -> str:
    payload = {"target": args["target"]}
    for key in ("model", "reasoning_effort"):
        if key in args:
            payload[key] = args[key]
    try:
        resp = ctx.client.post(
            "/api/session-control/set-model",
            payload,
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        return f"Error: could not change that session's model: {refused.error}"
    target = resp.get("target", args["target"])
    effort = resp.get("reasoning_effort")
    effort_text = f"reasoning effort `{effort}`"
    if "model" in resp:
        change = f"`{resp.get('model') or 'auto'}`"
        if effort is not None:
            change += f" at {effort_text}"
    else:
        change = effort_text
    return redact(f"\U0001f501 `{target}` will switch to {change} when its next turn starts.")


def _run_session_rename(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.post(
            "/api/session-control/rename",
            {"target": args["target"], "title": args["title"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        resp = refused.body
    if resp.get("error"):
        return redact(f"Error: could not rename that session: {resp['error']}")
    target = resp.get("target", args["target"])
    return redact(f"Renamed `{target}` to {resp.get('title', args['title'])!r}.")


#: The generate-title route waits for one titling-model call, so the client
#: allows longer than the 30-second default. A transport timeout does not undo
#: the call: the title can still land, and the target's one-per-window budget
#: (``create_rate_limit.WINDOW_SECS``, longer than this wait) refuses a retry.
GENERATE_TITLE_TIMEOUT_SECS = 120


def _run_session_generate_title(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.post(
            "/api/session-control/generate-title",
            {"target": args["target"]},
            timeout=GENERATE_TITLE_TIMEOUT_SECS,
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        resp = refused.body
    if resp.get("error"):
        return redact(f"Error: could not generate a title for that session: {resp['error']}")
    target = resp.get("target", args["target"])
    title = resp.get("title", "")
    if resp.get("changed"):
        return redact(f"Retitled `{target}` to {title!r}.")
    return redact(f"`{target}` keeps its title {title!r}; the model offered nothing new.")


def _run_session_reload(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.post(
            "/api/session-control/reload",
            {"target": args["target"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        resp = refused.body
    # Read off the code before any error: the process WAS torn down and only the
    # notice was skipped, so "could not reload" would tell the agent nothing
    # happened.
    if resp.get("code") == "target_changed_during_reload":
        return (
            "Warning: the target's agent process was reset and starts again on "
            f"its next message, but no reload notice was added: {resp.get('error', '')}"
        )
    if resp.get("error"):
        return f"Error: could not reload that session: {resp['error']}"
    target = resp.get("target", args["target"])
    if resp.get("warning"):
        return redact(
            f"\U0001f504 `{target}` is relaunching its agent process with the conversation "
            f"kept, but the old process's teardown reported an error ({resp['warning']})."
        )
    return redact(
        f"\U0001f504 `{target}` is relaunching its agent process with the conversation "
        "kept. Its transcript shows the reload notice."
    )


def _run_session_set_color(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.post(
            "/api/session-control/set-color",
            {"target": args["target"], "color": args["color"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        return f"Error: could not set that session's color: {refused.error}"
    target = resp.get("target", args["target"])
    if resp.get("color_index") is None:
        return redact(f"Cleared the color of `{target}`.")
    return redact(f"Set the color of `{target}` to palette swatch {resp['color_index']}.")


def _run_session_set_note(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        noted = _post_once(
            ctx, "/api/session-control/set-note", {"target": args["target"], "note": args["note"]}
        )
    except DashboardError as refused:
        if refused.body.get("transport_error"):
            return lost_reply_error(
                "note",
                "note may still have been left",
                "read the target with session_read_message",
                refused,
                again="leave",
            )
        return f"Error: could not leave that note: {refused.error}"
    resp = noted.resp
    target = args["target"]
    if resp.get("visibleDeferred"):
        reply = (
            f"`{target}` is running a turn, so the note is held and written into its "
            "transcript when that turn ends."
        )
    else:
        reply = f"Left the note in `{target}`'s transcript."
    if resp.get("contextSkipped"):
        reply += (
            " Its next turn will not read it: the session already holds as many notes as "
            "it takes, or the note looks like a credential."
        )
    else:
        reply += " Its next turn reads it once"
        if resp.get("deliveryConditional"):
            reply += ", unless the session is first bound to another conversation"
        reply += "."
    if noted.resent_unprotected:
        reply += f" Warning: {possible_double('the note may have been left twice')}."
    return redact(reply)


def _run_session_close(args: dict[str, Any], ctx: ToolContext) -> str:
    if "crew" in args:
        from kiro_crew.mcp_session_crew import run_crew_close

        return run_crew_close(args, ctx)
    try:
        resp = ctx.client.post(
            "/api/session-control/close",
            {"target": args["target"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        if refused.body.get("transport_error") or refused.body.get("server_fault"):
            # The teardown can outlast the client's wait, or the route can raise
            # after it, and still finish; a repeat then finds no open session.
            return lost_reply_error(
                "close",
                CLOSE_MAY_STILL_LAND,
                "look for the target in session_status or session_history_list",
                refused,
                tries=1,
            )
        return f"Error: could not close that session: {refused.error}"
    target = resp.get("target", args["target"])
    from kiro_crew.mcp_session_crew import jobs_stopped

    jobs = jobs_stopped(resp)
    return (
        f"\U0001f5d1\ufe0f Closed `{target}` — the tab is dismissed and the "
        f"conversation archived to history (it can be reopened later).{jobs}"
    )


def _run_session_revive(args: dict[str, Any], ctx: ToolContext) -> str:
    payload_r: dict[str, Any] = {"target": args["target"]}
    fld_id, folder_label, made_note, fld_error = _resolve_folder_for_new_session(
        ctx, str(args.get("folder") or ""), "filing a revived session"
    )
    if fld_error:
        return fld_error
    if fld_id:
        payload_r["folder_id"] = fld_id
    try:
        resp = ctx.client.post("/api/session-control/revive", payload_r, session_key=ctx.caller_key)
    except DashboardError as refused:
        return redact(f"Error: could not revive that session: {refused.error}{made_note}")
    target = resp.get("target", args["target"])
    filed = f" and filed in `{folder_label}`" if resp.get("filed") and folder_label else ""
    unfiled_note = (
        " (the folder could not be applied; the session keeps its previous placement)"
        if fld_id and not resp.get("filed") and resp.get("folder_id") != fld_id
        else ""
    )
    return redact(
        f"\u267b\ufe0f Revived `{target}` ({resp.get('title')}) with "
        f"{resp.get('messages', 0)} messages{filed}.{unfiled_note}{made_note} It is open and idle "
        "in the user's sidebar; session_send starts its next turn."
        # Only a caller that runs a work ledger is answered with a patrol outcome.
        + (reply_line(resp) if resp.get("patrol") else "")
    )


def _run_session_history_list(args: dict[str, Any], ctx: ToolContext) -> str:
    limit = int(args.get("limit") or 20)
    query = f"limit={limit}"
    folder_label = ""
    folder_ref = str(args.get("folder") or "").strip()
    if folder_ref:
        # Read-only resolution: a filter must never create the folder it
        # names, and an unknown one is refused rather than widened to "all".
        chat_folders, folders_err = _get_rows(ctx.client, "/api/chat/folders")
        if folders_err:
            return f"Error: {folders_err}"
        fid, folder_err = _resolve_chat_folder_id(folder_ref, chat_folders)
        if folder_err:
            return redact(f"Error: {folder_err}")
        if fid:  # "root" resolves to the top level, which filters nothing
            query += f"&folder_id={quote(fid)}"
            folder_label = _chat_folder_paths(chat_folders).get(fid, fid)
    try:
        resp = ctx.client.get(f"/api/session-control/history?{query}", session_key=ctx.caller_key)
    except DashboardError as refused:
        return redact(f"Error: could not list archived sessions: {refused.error}")
    hist_rows = resp.get("sessions") or []
    where = f" in `{folder_label}`" if folder_label else ""
    notes: list[str] = []
    if resp.get("lineage_unknown"):
        notes.append(
            "Some sessions you created may be missing: the crew log's session-tree "
            "lineage could not vouch for them (log off, or not seeded yet), and "
            "session_revive would refuse them for the same reason."
        )
    more = " (more exist; raise `limit` or narrow by `folder`)" if resp.get("more") else ""
    if not hist_rows:
        # Rows kept by the scan can be revived before the answer is built
        # while older rows remain unread, so an empty page is not an empty
        # archive whenever ``more`` is set.
        if more:
            empty = f"\U0001f5c4\ufe0f No archived sessions on this page{where}{more}."
        else:
            empty = f"\U0001f5c4\ufe0f No archived sessions you can revive{where}."
        return redact(" ".join([empty, *notes]))
    hist_lines = [
        f"\U0001f5c4\ufe0f {len(hist_rows)} archived session(s){where}, newest first{more}:"
    ]
    for row in hist_rows:
        bits = [str(row.get("last_active") or "")]
        if row.get("folder_id") and not folder_label:
            bits.append(f"folder {row['folder_id']}")
        meta = f" — {', '.join(b for b in bits if b)}" if any(bits) else ""
        hist_lines.append(f"  `{row.get('target', '')}` ({row.get('title', '')}){meta}")
    hist_lines.append("Pass a key to session_revive to reopen it.")
    hist_lines.extend(notes)
    return redact("\n".join(hist_lines))


# A creator's send lifts its worker's hand-over fence; this says when that lift did
# not reach disk, so a restart would fence the worker again.
_FENCE_LIFT_UNCONFIRMED = (
    "Note: this worker's fence lift save was not confirmed. That alone is no reason to "
    "send again. If the gateway restarts before the save lands, this worker's reports "
    "may stop reaching you until you send to it again."
)


def _run_session_send(args: dict[str, Any], ctx: ToolContext) -> str:
    if "crew" in args:
        from kiro_crew.mcp_session_crew import run_crew_send

        return run_crew_send(args, ctx)
    steer = bool(args.get("steer"))
    try:
        sent = _post_once(
            ctx,
            "/api/session-control/send",
            # ``receipt``: this call's row draws the outgoing card from what the
            # gateway delivered (``dashboard.session_send_receipts``).
            {"target": args["target"], "message": args["message"], "steer": steer, "receipt": True},
        )
    except DashboardError as refused:
        if refused.body.get("transport_error"):
            return lost_reply_error(
                "send",
                "message may still have been delivered",
                "read the target with session_read_message",
                refused,
            )
        return f"Error: could not send to that session: {refused.error}"
    resp = sent.resp
    target = resp.get("target", args["target"])
    # Only a send that opened a closed worker again is answered with a patrol outcome.
    patrol = reply_line(resp) if resp.get("patrol") else ""
    caps = patrol + redact(_worker_capabilities_line(resp))
    if sent.resent_unprotected:
        caps += f"\nWarning: {possible_double('the message may have been delivered twice')}. Check the target with session_read_message."
    if resp.get("fence_lift_unconfirmed"):
        caps += f"\n{_FENCE_LIFT_UNCONFIRMED}"
    if resp.get("steered"):
        return (
            f"\U0001f4e8 Steered `{target}` — your message went into the turn it "
            "is running, so it reads it mid-work. Watch what it does with it "
            "with session_read_message." + caps
        )
    if resp.get("pending_steer"):
        return (
            f"\U0001f4e8 pending-steer for `{target}` (steer {str(resp.get('steer_id', ''))[:16]}) "  # emoji-ok: tool text, the glyph of its sibling replies
            "— it could not take your message "
            "this instant, so the gateway holds it and injects it at the target's next "
            "tool-call boundary in the same turn. session_status then shows "
            "delivered@<time> for that steer id; if the turn ends first it is queued and "
            "the next turn starts at once. Do not re-send it while it reads pending-steer, "
            "delivered or queued. If session_status shows unconfirmed@<time>, the turn "
            "ended before the target's harness confirmed the steer: it may not have run "
            "and it is not queued. Check the target with session_read_message, and send "
            "it again if the target did not act on it." + caps
        )
    if resp.get("steer_state"):
        # Not pending: the same steer is still on its way into the running turn.
        return (
            f"\U0001f4e8 Already on its way to `{target}` — the same steer is still going "  # emoji-ok: tool text, the glyph of its sibling replies
            "into its running turn. Nothing was sent again." + caps
        )
    if resp.get("started"):
        return (
            f"\U0001f4e8 Delivered to `{target}` — it started a turn on your message. "
            "Watch the result with session_read_message." + caps
        )
    # A plain send that waits for the turn to end lands here, and so does a steer
    # the gateway queued without holding it (no pending_steer): say so, or the
    # caller reads "queued" as "the target was busy" and never learns its steer
    # did not cut anything.
    queued_note = (
        " Your steer could not go into the running turn, so it was queued instead." if steer else ""
    )
    return (
        f"\U0001f4e8 Queued for `{target}` — it is mid-turn, so your message runs "
        f"when the current turn ends.{queued_note} Poll with session_read_message." + caps
    )


def _run_session_broadcast(args: dict[str, Any], ctx: ToolContext) -> str:
    payload = {"message": args["message"], "mode": args["mode"]}
    # A call that names no audience is refused HERE, before any request. Kiro CLI
    # drops an empty `targets: []` from the call, so "no audience" reaches this
    # function as a missing key, and a bare body is the one thing that must never be
    # sent: a gateway older than this tool reads a body without `targets` as every
    # session the caller created. The backend refuses the same call, so a new
    # gateway gives the same answer; this check only covers the older one.
    if args.get("targets") is None and args.get("all") is not True:
        return (
            "Error: could not broadcast: no audience selected: name the sessions in "
            "targets, or pass all: true to reach every session you created "
            "(target_required). Nothing was sent."
        )
    # The VALUE decides, not the key: the validator keeps an explicit JSON
    # `null` as the field's `None` default, so a presence test would send
    # `None` into `list()`. A list is forwarded as given, an empty one included:
    # a gateway older than this tool refuses an explicit empty list but reads a
    # bare body as "every session you created", so dropping `[]` here would turn
    # an empty audience into a fleet-wide send during a mixed-version rollout.
    if args.get("targets") is not None:
        payload["targets"] = list(args["targets"])
    if args.get("all") is True:
        payload["all"] = True
    try:
        sent = _post_once(
            ctx,
            "/api/session-control/broadcast",
            payload,
            # The backend delivers SEQUENTIALLY and stops starting targets once
            # `BROADCAST_DELIVERY_BUDGET_SECS` has less than one allowance left, so
            # its reply is due within the budget plus the shared response margin.
            # The 30-second default would expire first and discard the per-target
            # report, and the caller's natural retry would deliver the whole
            # message twice.
            timeout=BROADCAST_DELIVERY_BUDGET_SECS + BROADCAST_RESPONSE_MARGIN_SECS,
            # That one wait fills the MCP call, so a resend could not finish inside
            # it: a lost reply is reported at once instead. The request id still
            # lets the route answer a repeat of this id from the first reply.
            attempts=1,
        )
    except DashboardError as refused:
        if refused.body.get("transport_error"):
            return lost_reply_error(
                "broadcast",
                "message may still have reached some or all of its sessions",
                "read each target with session_read_message",
                refused,
                tries=1,
            )
        return f"Error: could not broadcast: {refused.error}"
    resp = sent.resp
    rows = resp.get("results") or []
    requested = int(resp.get("requested", len(rows)) or 0)
    delivered = int(resp.get("delivered", 0) or 0)
    mode = str(resp.get("mode", args["mode"]))
    if resp.get("audience_empty"):
        # Not an error, and said plainly: a conductor before its first dispatch
        # is in this state, and "delivered to 0 of 0" reads like a failure.
        return (
            "\U0001f4e3 Nothing to broadcast to — you have not created any "
            "session that is still open. Name `targets` to reach a session you "
            "did not create, or open one with session_create."
        )
    verb = "Steered" if mode == "steer" else "Queued for"
    lines = [f"\U0001f4e3 {verb} {delivered}/{requested} session(s):"]
    for row in rows:
        target = str(row.get("target", ""))
        if not row.get("ok"):
            lines.append(
                f"  \u274c `{target}` — {row.get('error', 'refused')} "
                f"({row.get('code', 'unknown')})"
            )
        elif row.get("steered"):
            lines.append(f"  \u2705 `{target}` — cut into its running turn")
        elif row.get("started"):
            lines.append(f"  \u2705 `{target}` — started a turn on it")
        elif row.get("pending_steer"):
            lines.append(
                f"  ✅ `{target}` — pending-steer {str(row.get('steer_id', ''))[:16]}: injected at its next tool-call "  # emoji-ok: tool text, the glyph of its sibling rows
                "boundary, or queued with the next turn started at once if the turn ends first"
            )
        elif row.get("steer_id") and row.get("steer_state"):
            # Not pending: the same steer is still on its way into the running turn.
            lines.append(
                f"  \u2705 `{target}` — same steer {str(row['steer_id'])[:16]} already on its "  # emoji-ok: tool text, the glyph of its sibling rows
                "way into its running turn; nothing was sent again"
            )
        else:
            # A steer the gateway queued without holding it lands here, for the
            # reason session_send spells out: reporting a plain queue would leave
            # the caller believing that target was interrupted.
            fell_back = (
                " (steer fell back to the queue)"
                if mode == "steer" and not row.get("steer_state")
                else ""
            )
            lines.append(
                f"  \u2705 `{target}` — queued until its turn ends{fell_back}"  # emoji-ok: tool text, the glyph of its sibling rows
            )
        if row.get("ok") and row.get("fence_lift_unconfirmed"):
            lines.append(f"    `{target}`: {_FENCE_LIFT_UNCONFIRMED}")
    if delivered < requested:
        lines.append(
            "Some targets were not reached — the rows above say which and why. "
            "Nothing retries them for you."
        )
    not_sent = [str(row.get("target", "")) for row in rows if row.get("not_sent")]
    if not_sent:
        # Named one by one so the retry goes to exactly these: resending the whole
        # broadcast would deliver it a second time to every target above that got it.
        lines.append(
            "The broadcast ran out of time before "
            + ", ".join(f"`{target}`" for target in not_sent)
            + ". Nothing reached them: broadcast again with targets set to just these, "
            "not to the whole audience."
        )
    return redact("\n".join(lines))


#: Seconds the client gives ONE ``session_status`` read. Its GET does real work: the
#: route scans the transcript catalog and folds each ended child's crew log on the
#: gateway's shared default executor, where a busy gateway makes every hop wait its
#: turn. ``mcp_core._get``'s 10 s default is sized for a telemetry read and its
#: docstring asks a route like this one to raise it. The value is the write path's:
#: ``session_send`` reaches the same gateway through ``mcp_core._post``, whose default
#: is 30 s, so a patrol's roster read is not the call that fails first while its sends
#: still land.
SESSION_STATUS_READ_TIMEOUT_SECS = 30.0


def _run_session_status(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.get(
            "/api/session-control/status",
            session_key=ctx.caller_key,
            timeout=SESSION_STATUS_READ_TIMEOUT_SECS,
        )
    except DashboardError as refused:
        return f"Error: could not read your session roster: {refused.error}"
    rows = resp.get("sessions") or []
    tree = str(resp.get("tree", "unreadable"))
    history = str(resp.get("history", "readable"))
    quality_notes: list[str] = []
    if tree == "incomplete":
        quality_notes.append(
            "The crew-log roster read was INCOMPLETE, so this count is a floor: "
            "a session you created may be missing from it."
        )
    elif tree == "unreadable":
        quality_notes.append(
            "The crew-log roster was unreadable (crew log off, or not seeded "
            "yet), so this lists only sessions that are still open — a worker "
            "that was lost would not appear."
        )
    if history == "incomplete":
        quality_notes.append(
            "The transcript-metadata roster read was INCOMPLETE, so a session "
            "created before its first crew-log edge may be missing."
        )
    elif history == "unreadable":
        quality_notes.append(
            "The transcript-metadata roster was unreadable, so archived birth "
            "records could not complete this answer."
        )
    # The union cut, caveated under its OWN name. Three states, not two: the
    # field ABSENT (an older backend that does not compute it) says nothing and
    # must not claim a cut, zero says the union was retained whole, and a
    # published value that will not read as a number is a cut whose size is
    # unknown -- which is not the same as no cut and gets its own sentence.
    omitted_raw = resp.get("roster_omitted")
    if omitted_raw is not None:
        try:
            roster_cut = int(omitted_raw)
        except (TypeError, ValueError):
            roster_cut = -1
        if roster_cut > 0:
            quality_notes.append(
                f"{roster_cut} more session(s) you created are NOT listed: the "
                "three rosters' union exceeded this reply's row bound. Name a "
                "session directly to read it."
            )
        elif roster_cut < 0:
            quality_notes.append(
                "Sessions you created may be missing: this reply reported a "
                "roster overflow without a readable count."
            )
    if not rows:
        empty = "\U0001f4cb You have no sessions open or on record."
        if quality_notes:
            empty += " " + " ".join(quality_notes)
        return empty
    status_lines = [f"\U0001f4cb {len(rows)} session(s) you stood up:"]
    for row in rows:
        target = str(row.get("target", ""))
        status = str(row.get("status", ""))
        if status == "closed":
            closed_at = row.get("closed_at")
            when = f" at {_closed_at_display(closed_at)}" if closed_at else ""
            status_lines.append(
                f"  \u2705 `{target}` — closed (finished and closed its tab{when}; "
                "nothing to re-dispatch)"
            )
            continue
        if status == "lost":
            status_lines.append(
                f"  \U0001faa6 `{target}` — lost (the crew log has it, the "
                "dashboard does not, and it did not close cleanly — a turn was "
                "open, a recycle or destroy tore it down, or the lifecycle could "
                "not be read: re-dispatch it)"
            )
            continue
        title = str(row.get("title", ""))
        depth = int(row.get("queue_depth", 0) or 0)
        queued = f", {depth} queued" if depth else ""
        if status == "unknown":
            # Its OWN mark, not the glyph map's default. Falling through to that
            # default draws idle's sleep glyph -- "open and doing nothing", the
            # one status that means no decision is needed -- for a row whose
            # actual meaning is the opposite: nothing here knows whether this
            # session finished or was lost.
            status_lines.append(
                f"  \u2753 `{target}` ({title}) — unknown (you created it; "
                "neither a live session nor the crew log accounts for it)"
            )
            continue
        mark = {"working": "\U0001f503", "queued": "\u23f8\ufe0f"}.get(status, "\U0001f4a4")
        extra = _status_activity_suffix(row)
        if row.get("pending_approval"):
            status_lines.append(
                f"  \u270b `{target}` ({title}) — {status}, "
                f"{_pending_approval_phrase(row)}{queued}{extra}"
            )
            continue
        # A turn admitted to a released worker reads `working` before its
        # process exists, so only a resting row may say released.
        released = (
            ", released (no process running; the next message starts or resumes it)"
            if row.get("process") == "released" and status != "working"
            else ""
        )
        # Idle between checks of its own loop (waiting on CI): wait, nothing to decide.
        looping = (
            ", its own loop will wake it (waiting on a check: wait)"
            if status == "idle" and row.get("looping")
            else ""
        )
        status_lines.append(
            f"  {mark} `{target}` ({title}) — {status}{queued}{looping}{released}{extra}"
        )
    status_lines.extend(quality_notes)
    return redact("\n".join(status_lines))


def _run_session_handoff(args: dict[str, Any], ctx: ToolContext) -> str:
    body: dict[str, Any] = {"target": args["target"], "to": args["to"]}
    if args.get("bind") is True:
        body["bind"] = True
    try:
        resp = ctx.client.post("/api/session-control/handoff", body, session_key=ctx.caller_key)
    except DashboardError as refused:
        return f"Error: could not hand that session over: {refused.error}"
    target = resp.get("target", args["target"])
    manager = resp.get("manager", args["to"])
    text = (
        f"\U0001f91d Handed `{target}` to `{manager}`. That session manages it now: it "
        "can send to, read, stop and close it. If you are a fenced session you lose "
        "that reach, unless agent.session_manager_chain is on and you still manage "
        "that session. It cannot hand the session back to you. Who created it is "
        "unchanged."
    )
    if resp.get("bind") is True:
        text += f" It may also bind `{target}` to its work-ledger items now; you may not."
        if resp.get("release_note"):
            text += f" {resp['release_note']}"
    return redact(text)


def _run_session_adopt(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.post(
            "/api/session-control/adopt",
            {"target": args["target"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        return f"Error: could not adopt that session: {refused.error}"
    target = resp.get("target", args["target"])
    previous = resp.get("previous_parent") or ""
    took_over = (
        f" It was under `{previous}` before, and that is recorded."
        if previous
        else " It was a root before."
    )
    return (
        f"\U0001f91d Adopted `{target}` — the sidebar now nests it under this "
        f"session, along with anything it opened.{took_over}"
    )


def _run_session_release(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.post(
            "/api/session-control/release",
            {"target": args["target"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        return f"Error: could not release that session: {refused.error}"
    target = resp.get("target", args["target"])
    previous = resp.get("previous_parent") or ""
    return (
        f"\U0001f513 Released `{target}` from `{previous}` — it stands on its own "
        "in the sidebar again, keeping whatever it opened under itself."
    )


def _activity_suffix(row: dict[str, Any]) -> str:
    """The closed activity kinds a live session row reports."""
    labels = {
        "turn": "turn",
        "admission": "turn admission",
        "subagents": "sub-agents",
        "subagents_queued": "sub-agents queued",
        "workflow": "workflow",
        "synthesis": "synthesis",
        "preparing": "preparation",
        "compaction": "compaction",
        "background_job": "background job",
        "automation": "automation",
        "unknown": "unknown work",
    }
    raw = row.get("activity")
    if not isinstance(raw, list):
        return ""
    shown = [labels[kind] for kind in raw if kind in labels]
    return f", active: {', '.join(shown)}" if shown else ""


#: What an ``unconfirmed@<time>`` steer receipt means, printed once after the
#: receipts on a status row that holds one. The state alone names no next step.
_UNCONFIRMED_STEER_GLOSS = (
    "unconfirmed: the turn ended before the target's harness confirmed that steer, "
    "so it may not have run and it is not queued; check the target with "
    "session_read_message, and send it again if the target did not act on it"
)


def _status_activity_suffix(row: dict[str, Any]) -> str:
    """``, active: workflow, last activity 40s ago — <link>`` from a live row.

    Activity is a closed server-authored list. The other fields are state, never
    transcript text: the server stamps the newest row's age, and attaches a
    credential-free dashboard link only for a code channel's conductor. Absent
    fields add nothing, so ordinary rows read as before.
    """
    parts = _activity_suffix(row)
    since = row.get("since_activity_s")
    if isinstance(since, int) and not isinstance(since, bool) and since >= 0:
        if since < 120:
            age = f"{since}s"
        elif since < 7200:
            age = f"{since // 60}m"
        else:
            age = f"{since // 3600}h"
        parts += f", last activity {age} ago"
    link = row.get("dashboard_link")
    if isinstance(link, str) and link:
        parts += f" — {link}"
    # Peer steers held for a tool boundary, and how recent ones settled: an id the
    # send reply named, and a state, never text.
    receipts = [r for r in row.get("steer_receipts") or [] if isinstance(r, dict)][:8]
    if receipts:
        shown = ", ".join(
            f"{str(r.get('steer_id', ''))[:16]} {str(r.get('state', ''))[:40]}" for r in receipts
        )
        parts += f"; steers: {shown}"
        if any(str(r.get("state", "")).startswith("unconfirmed") for r in receipts):
            # The one state the send reply's "do not re-send" does not cover: the
            # steer is neither delivered nor queued, so say what the sender does next.
            parts += f" ({_UNCONFIRMED_STEER_GLOSS})"
    return parts


def _pending_approval_phrase(resp: dict[str, Any]) -> str:
    """The state words for a session parked on a tool approval."""
    tool = str(resp.get("pending_approval_tool") or "")
    return "waiting on a tool approval" + (f": {redact(tool)}" if tool else "")


def _run_session_read_message(args: dict[str, Any], ctx: ToolContext) -> str:
    if "crew" in args:
        from kiro_crew.mcp_session_crew import run_crew_read

        return run_crew_read(args, ctx)
    query = f"target={quote(str(args['target']))}&limit={args.get('limit', 20)}"
    if args.get("since") is not None:
        query += f"&since={int(args['since'])}"
    try:
        resp = ctx.client.get(f"/api/session-control/read?{query}", session_key=ctx.caller_key)
    except DashboardError as refused:
        return f"Error: could not read that session: {refused.error}"
    msg_rows = resp.get("messages") or []
    state_line = "still working" if resp.get("running") else "idle"
    if resp.get("pending_approval"):
        state_line = _pending_approval_phrase(resp)
    state_line += _activity_suffix(resp)
    queued = resp.get("queue_depth", 0)
    if queued:
        state_line += f", {queued} message(s) queued"
    if resp.get("model"):
        state_line += f", model {redact(str(resp['model']))}"
    if resp.get("pending_model"):
        state_line += f", pending model {redact(str(resp['pending_model']))} for its next turn"
    if resp.get("reasoning_effort"):
        state_line += f", reasoning effort {redact(str(resp['reasoning_effort']))}"
    if resp.get("pending_reasoning_effort"):
        pending_effort = redact(str(resp["pending_reasoning_effort"]))
        state_line += f", pending reasoning effort {pending_effort} for its next turn"
    head_line = (
        f"\U0001f4d6 `{resp.get('target', '')}` — {resp.get('title', '')} "
        f"({state_line}; total={resp.get('total', 0)})"
    )
    if not msg_rows:
        # The cursor rides along even with nothing to show. A poll loop's most
        # common answer is an empty window, and a caller left without a
        # position either re-reads without `since` -- taking the tail, which
        # silently skips everything older than the last `limit` rows once the
        # target answers in a burst -- or keeps reusing a cursor from before,
        # re-reading rows it has already seen. The server now returns
        # `next_since` on trimmed sessions too (positions are based on a
        # durable-only prefix count), so its absence is only a defensive
        # possibility here, not a live server state.
        empty_lines = [head_line, "No messages in that window yet."]
        if "next_since" in resp:
            empty_lines.append(
                f"Pass since={resp['next_since']} on your next read to resume from here."
            )
        return "\n".join(empty_lines)
    read_lines = []
    for row in msg_rows:
        text_body = str(row.get("content", ""))
        if row.get("truncated"):
            text_body += " …[truncated]"
        read_lines.append(f"[{row.get('index')}] {row.get('role')}: {text_body}")

    def head_of(kept: range) -> str:
        # Above the rows, by position: a row's own text can claim anything.
        if not any(row.get("role") == "user" for row in msg_rows):
            return head_line
        typed = [i for i, row in enumerate(msg_rows) if row.get("typed_by_person") is True]
        shown = ", ".join(str(msg_rows[i].get("index")) for i in typed if i in kept)
        line = f"{head_line}\nRows the person typed: {shown or 'none'}."
        # Older rows the reply leaves out: its cursor is already past them.
        missed = [str(msg_rows[i].get("index")) for i in typed if i < kept.start]
        if missed:
            line += (
                f" Left out of this reply for length: {', '.join(missed)}. "
                f"Read with since={missed[0]} to see what the person asked."
            )
        return line

    def cursor_line(resume: int | None) -> str:
        if resume is None and "next_since" not in resp:
            return (
                "No cursor came back with this read. "
                "Read again without `since` to get the latest messages."
            )
        next_since = resume if resume is not None else resp["next_since"]
        return (
            f"Pass since={next_since} on your next read to see only what "
            f"is new. (total={resp.get('total', 0)} is the backlog depth — when it "
            f"exceeds next_since there are older rows this window did not reach, so "
            f"read again immediately rather than waiting.)"
        )

    return fit_read_reply(
        head_of,
        read_lines,
        [row.get("index") for row in msg_rows],
        cursor_line,
        since_read=args.get("since") is not None,
    )


def _run_session_summary(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.get(
            f"/api/session-control/summary?target={quote(str(args['target']))}",
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        return f"Error: could not read that session's summary: {refused.error}"
    return _render_session_summary(resp)


#: The ``kirocrew-work`` route ``work_dispatch`` writes the ledger through, as the caller.
_WORK_RECORD_ROUTE = "/api/work-ledger/record"


def _dispatch_create_fields(args: dict[str, Any], item_id: str) -> dict[str, Any]:
    """The runtime fabric's fields of work_dispatch's create; off, none, as on main."""
    if runtime_fabric_on():
        from kiro_crew.dashboard_tools_fabric import dispatch_create_fields  # noqa: PLC0415

        return dispatch_create_fields(args, item_id)
    return {}


def _dispatch_outcome(refused: DashboardError) -> tuple[str, str]:
    """``(outcome, code)`` of a failed step: a lost reply is never a refusal.

    Nor is a route that raised (``server_fault``): it may have acted first.
    """
    if refused.body.get("transport_error") or refused.body.get("server_fault"):
        return "outcome_unknown", ""
    return "refused", refused.code


def _dispatch_cleanup(
    ctx: ToolContext,
    step: str,
    item_id: str,
    target: str,
    deadline: float,
    error: object = "",
) -> list[str]:
    """Close the session, then the item, best effort; one line per action.

    A refused cleanup is reported with the id that survived, never retried. Each
    close waits only for what *deadline*, the tool call's, has left (:func:`wait_left`).
    """
    lines: list[str] = []
    actions: list[tuple[str, str, dict[str, Any]]] = []
    if target:
        actions.append(
            (f"close session `{target}`", "/api/session-control/close", {"target": target})
        )
    if item_id:
        decision = f"work_dispatch failed at step {step}; nothing was sent."
        if runtime_fabric_on():
            from kiro_crew.dashboard_tools_fabric import cleanup_decision  # noqa: PLC0415

            decision = cleanup_decision(step, redact(str(error)) if error else "")
        body = {"action": "close", "item_id": item_id, "state": "abandoned", "decision": decision}
        actions.append((f"close item `{item_id}` as abandoned", _WORK_RECORD_ROUTE, body))
    for label, route, body in actions:
        try:
            ctx.client.post(route, body, session_key=ctx.caller_key, timeout=wait_left(deadline))
        except DashboardError as refused:
            outcome, code = _dispatch_outcome(refused)
            lines.append(f"cleanup: {label}: {outcome} (code={code or 'none'}): {refused.error}")
            continue
        lines.append(f"cleanup: {label}: done")
    return lines


def _dispatch_failed(
    step: str,
    outcome: str,
    code: str,
    error: object,
    ids: tuple[str, str],
    tail: list[str],
) -> str:
    """The reply for a dispatch that stopped at *step*."""
    item_id, target = ids
    head = (
        f"Error: work_dispatch stopped at step={step} outcome={outcome} "
        f"code={code or 'none'}: {error}"
    )
    held = f"item_id={item_id or '(none)'} worker_session_key={target or '(none)'}"
    return redact("\n".join([head, held, *tail]))


def _run_work_dispatch(args: dict[str, Any], ctx: ToolContext) -> str:
    """Create, open, bind and seed one work item, in that order (rfc-work-dispatch.md).

    Each step is the route the four-call path uses, called as the caller. The seed
    goes only to the key step 2 returned, and only after ``bind`` succeeded.
    """
    from kiro_crew import worker_guidance
    from kiro_crew.session_harness_preview import mcp_refusal

    # Before step 1, so no item is created only to be closed again.
    preview_off = mcp_refusal(args) or worker_guidance.mcp_refusal(args)
    if preview_off is not None:
        return preview_off
    if runtime_fabric_on() and (args.get("items") is not None or args.get("retry_unbound")):
        from kiro_crew.dispatch_batch_tool_fabric import (  # noqa: PLC0415 -- on only
            run_work_dispatch_batch,
        )

        return run_work_dispatch_batch(args, ctx)
    # The create and the seed wait only for what the call has left, so a slow create
    # cannot push the seed's wait past the end of the MCP call.
    deadline = call_deadline()
    not_sent = "seed: not sent"
    look = (
        "seed: not sent. Read your board (work_ledger_read) and sidebar (session_status) "
        "for anything this step may have made before dispatching again."
    )

    # Step 1: create the item.
    # Marked, so the record route refuses ``no_ledger`` instead of opening one: the
    # route, not this tool, decides who may dispatch (rfc-work-dispatch.md,
    # record-route amendment).
    create = {
        "action": "create",
        "title": args["title"],
        "acceptance": args["acceptance"],
        "dispatch": True,
    }
    if worker_guidance.enabled():
        # The create judges the guidance against the agent step 2 opens, so an
        # item is refused before anything exists (worker_guidance.resolve_for_dispatch).
        create["worker_agent"] = args["agent"]
        create["worker_agent_kind"] = args.get("agent_kind") or ""
        if args.get("guidance"):
            create["guidance"] = args["guidance"]
    try:
        # A call that waited in the dispatcher's queue until its time was spent
        # makes no item, so it leaves nothing to clean up.
        refuse_if_spent(deadline)
        item = ctx.client.post(
            _WORK_RECORD_ROUTE, create, session_key=ctx.caller_key, timeout=wait_left(deadline)
        )
    except DashboardError as refused:
        outcome, code = _dispatch_outcome(refused)
        tail = [look if outcome == "outcome_unknown" else not_sent]
        return _dispatch_failed("create", outcome, code, refused.error, ("", ""), tail)
    item_id = str((item.get("item") or {}).get("item_id") or "")
    if not item_id:
        error = "the reply named no item_id"
        return _dispatch_failed("create", "outcome_unknown", "", error, ("", ""), [look])

    # Step 2: open the session, filed in its folder.
    opened = _create_session(
        {
            "title": args.get("session_title") or args["title"],
            **{
                k: args[k]
                for k in ("agent", "agent_kind", "folder", "model", "reasoning_effort", "backend")
                if args.get(k)
            },
            **({"skills": args["skills"]} if args.get("skills") is not None else {}),
            **_dispatch_create_fields(args, item_id),
        },
        ctx,
        keep_walk=True,
        deadline=deadline,
    )
    target = str((opened.resp or {}).get("target") or "")
    # A created session's notes (a folder walk, a resend that may have opened a
    # second session) reach the caller on every reply from here on; a refused
    # create already carries them in ``opened.error``.
    created_notes = (
        [opened.made_note.strip()] if opened.resp is not None and opened.made_note else []
    )
    if not target:
        outcome, code = ("outcome_unknown", "") if opened.resp is not None else ("refused", "")
        stopped = opened.refused or opened.walk_refused
        if stopped is not None:
            outcome, code = _dispatch_outcome(stopped)
        error = opened.error.removeprefix("Error: ") or "the reply named no session key"
        if runtime_fabric_on() and opened.refused and opened.refused.body.get("transport_error"):
            from kiro_crew.dashboard_tools_fabric import lost_create_note  # noqa: PLC0415

            cleanup = [lost_create_note(item_id)]
        else:
            cleanup = _dispatch_cleanup(ctx, "session_create", item_id, "", deadline, error)
        tail = [look if outcome == "outcome_unknown" else not_sent, *created_notes, *cleanup]
        return _dispatch_failed("session_create", outcome, code, error, (item_id, ""), tail)

    # Step 3: bind the item to the key step 2 returned.
    bind = {"action": "bind", "item_id": item_id, "worker_session_key": target}
    try:
        bound = ctx.client.post(
            _WORK_RECORD_ROUTE, bind, session_key=ctx.caller_key, timeout=wait_left(deadline)
        )
    except DashboardError as refused:
        outcome, code = _dispatch_outcome(refused)
        if runtime_fabric_on() and code == "worker_already_dispatched":
            bound = {}  # this session is new: only the gateway's hand-over can have bound it
        else:
            cleanup = _dispatch_cleanup(ctx, "bind", item_id, target, deadline, refused.error)
            tail = [not_sent, *created_notes, *cleanup]
            return _dispatch_failed("bind", outcome, code, refused.error, (item_id, target), tail)

    # Step 4: seed. Only reached once the bind succeeded.
    seed = {"target": target, "message": args["seed"], "steer": False}
    if runtime_fabric_on():
        seed["ledger_item_id"] = item_id  # the gateway sends one item's seed once
    try:
        seeded = _post_once(ctx, "/api/session-control/send", seed, deadline=deadline)
    except DashboardError as refused:
        outcome, code = _dispatch_outcome(refused)
        tail = ["The item is bound and the session exists; nothing was cleaned up.", *created_notes]
        if outcome == "outcome_unknown":
            tail.append(
                "Check the session with session_read_message before resending: a blind "
                "resend can seed it twice."
            )
        else:
            tail.append("Seed it with session_send once the refusal is resolved.")
        return _dispatch_failed("seed", outcome, code, refused.error, (item_id, target), tail)
    sent = seeded.resp
    delivery = "started a turn" if sent.get("started") else "queued"
    if seeded.resent_unprotected:
        delivery += f"; {possible_double('the seed may have been delivered twice')}"
    created = opened.resp or {}
    crew_mode = bool(created.get("crew_mode") or created.get("folder_ignored"))
    filed = f" filed in `{opened.folder_label}`" if opened.folder_label and not crew_mode else ""
    # The create and the seed each carry the same note; the seed's is the newer.
    caps = _worker_capabilities_line(sent) or _worker_capabilities_line(created)
    return redact(
        f"\U0001f4cc Dispatched item `{item_id}` to `{target}`{filed}: created, opened, "
        f"bound, and seeded ({delivery}).{opened.made_note}\n"
        f"item_id={item_id} worker_session_key={target}"
        + reply_line(bound)
        + caps
        + _mcp_receipt_line(created)
    )


def _render_session_queue(resp: dict[str, Any]) -> str:
    """Render a ``/api/session-control/queue`` body as compact text.

    The route has already redacted and cut every excerpt; this only formats the
    listing and leads with what the action did.
    """
    state_line = "still working" if resp.get("running") else "idle"
    count = int(resp.get("count") or 0)
    # The title is editable text too, so it is collapsed like the entry rows below.
    target_text = " ".join(str(resp.get("target") or "").split())
    title_text = " ".join(str(resp.get("title") or "").split())
    head = f"\U0001f4e5 `{target_text}` — {title_text} ({state_line}), {count} queued"
    lines: list[str] = []
    if resp.get("moved"):
        lines.append(f"Moved queued entry {resp['moved']} to position {resp.get('position')}.")
    lines.append(head)
    entries = [e for e in (resp.get("entries") or []) if isinstance(e, dict)]
    if not entries:
        lines.append("The queue is empty.")
    # A local, not a module name: the facade must bind every module name an owner defines.
    from_labels = {"yours": "yours ", "person": "person", "other": "other "}
    for e in entries:
        label = from_labels.get(str(e.get("from")), "other ")
        # Every whitespace run, CR, CRLF and U+2028 included, becomes one space: an
        # entry's id and text are untrusted, and a line break in either would render
        # as an extra listing row with a forged position, id and owner label.
        excerpt = " ".join(str(e.get("excerpt") or "").split())
        entry_id = " ".join(str(e.get("id") or "").split())
        lines.append(f"{e.get('position')}  {entry_id}  {label}  \"{excerpt}\"")
    if resp.get("omitted"):
        lines.append(f"({resp['omitted']} more queued entries not shown.)")
    return "\n".join(lines)


def _run_session_queue(args: dict[str, Any], ctx: ToolContext) -> str:
    action = args.get("action") or "list"
    body: dict[str, Any] = {"target": args["target"], "action": action}
    if args.get("entry") is not None:
        body["entry"] = args["entry"]
    if args.get("position") is not None:
        body["position"] = args["position"]
    try:
        resp = ctx.client.post("/api/session-control/queue", body, session_key=ctx.caller_key)
    except DashboardError as refused:
        return f"Error: could not {action} that session's queue: {refused.error}"
    return _render_session_queue(resp)


def _run_session_run_queued(args: dict[str, Any], ctx: ToolContext) -> str:
    try:
        resp = ctx.client.post(
            "/api/session-control/run-queued",
            {"target": args["target"], "queue_id": args["queue_id"]},
            session_key=ctx.caller_key,
        )
    except DashboardError as refused:
        return f"Error: could not run that queued message: {refused.error}"
    target = " ".join(str(resp.get("target") or args["target"]).split())
    queue_id = " ".join(str(resp.get("queue_id") or args["queue_id"]).split())
    outcome = resp.get("outcome")
    if outcome == "started":
        return f"\u25b6\ufe0f `{target}` started your queued message `{queue_id}` now. Nothing was stopped."
    if outcome == "stopping":
        return (
            f"\U0001f6d1 Stopped the running turn on `{target}`; its work is discarded. "
            f"Your queued message `{queue_id}` runs next, ahead of the rest of the queue, "
            "which is kept. Its transcript shows the stop card."
        )
    if outcome == "idle":
        return (
            f"\u2139\ufe0f `{target}` had no active turn to stop. Your queued message "
            f"`{queue_id}` is at the front and runs when the target's turn ends."
        )
    if outcome == "compacting":
        # ``stop`` rides along only when the entry was promoted before the decline.
        place = "is at the front of" if resp.get("stop") else "keeps its place in"
        return (
            f"\u2139\ufe0f `{target}` is compacting its context, so nothing was stopped. "
            f"`{queue_id}` {place} the queue; try again once the compaction finishes."
        )
    return (
        f"\u2139\ufe0f `{target}`: {resp.get('info') or 'stop already in progress'} — "
        f"nothing changed, and `{queue_id}` keeps its place in the queue."
    )
