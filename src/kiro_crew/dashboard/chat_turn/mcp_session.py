"""The session MCP report, the session-start notice for Kiro Crew's own servers a session
lacks, the session-init OAuth drain, the MCP OAuth banner lifecycle, the scrub of the ACP
strings it shows, the stream's MCP arms (``_on_mcp_oauth_request``,
``_on_mcp_server_initialized``, ``_on_mcp_server_init_failure``), and the consent link
that reaches a chat between turns (``_watch_mcp_consent_between_turns``)."""

from __future__ import annotations

import asyncio
import functools
import json
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KAS,
    ACP_BACKENDS_OPEN_EXTERNAL_URL,
)
from kiro_crew.config.loader import oauth_endpoints_path
from kiro_crew.dashboard.chat_utils import (
    _expire_dead_child_oauth_meta,
    _live_child_instance,
    _redact_meta_for_role,
)
from kiro_crew.dashboard.chat_utils_injected_rows import TOOLS_WITHHELD_NOTICE_KIND
from kiro_crew.dashboard.mcp_banner_dedupe import (
    forget_mcp_banner,
    rejected_banner_is_repeat,
)
from kiro_crew.dashboard.mcp_oauth_expiry_watch import watch_open_oauth_banners
from kiro_crew.dashboard.mcp_oauth_provenance import record_emitted
from kiro_crew.dashboard.mcp_sign_in_cards import (
    note_sign_in_attempts,
    open_sign_in_settles,
    sign_in_card_may_close,
    sign_in_card_stamp,
    sign_in_event_settle,
    sign_in_settle_taken,
)
from kiro_crew.dashboard.ready_worker import unlisted as unlisted_ready_workers
from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.dashboard.urls import is_loopback
from kiro_crew.mcp_cleanup import CONTROL_PLANE_SERVERS
from kiro_crew.security import sanitized_oauth_endpoint, sanitized_oauth_endpoint_display

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        EVENT_MCP_OAUTH_REQUEST,
        DashboardState,
        SessionMcpReport,
        _ChatSlot,
        _is_safe_oauth_url,
        _log_task_exception,
        append_and_surface,
        capabilities_of,
        effective_session_key,
        get_visible_providers,
        kirocrew_managed_names,
        logger,
        oauth_url_contains_credential,
    )
    from kiro_crew.dashboard.chat_turn.mcp_auth_blocked_notice import _notice_mcp_auth_blocked
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


def _mcp_server_name_is_ambiguous(server_name: str, safe_name: str) -> bool:
    """Whether *safe_name* could stand for a DIFFERENT server than *server_name*.

    ``server_name`` is stored REDACTED, because it is ACP-controlled and reaches
    chat content and the WS broadcast. :func:`_redact_acp_string` maps EVERY
    credential-shaped name onto one sentinel (``[REDACTED: credential]``), so once
    redaction has fired the stored name cannot identify a server: two
    unrelated servers can share it.

    Redaction firing at all is the exact test. A name that came through untouched
    is stored verbatim and still identifies its server; a name that was rewritten
    has been collapsed toward a shared value, and nothing recoverable from the
    stored row can separate it from another name that collapsed the same way.

    Deliberately NOT solved by persisting a digest of the raw name. That would put
    an unsalted, cheap, offline-testable verifier for a credential onto the very
    two surfaces the redaction exists to keep it off -- trading a stale-link bug
    for a weaker secret, which is the worse end of the trade.
    """
    return safe_name != server_name


def _connections_managed_mcp_names() -> frozenset[str]:
    """Servers whose OAuth consent a rendered Connections card owns end to end.

    Membership is an ownership FACT, not a decision about what the user sees: it
    only tells the caller that a card surface drives this server's consent flow,
    so a request for it can be tagged ``card_owned`` and the render layer given
    something to act on. Nothing here suppresses anything.

    Two conditions, both required, each consumed from the facility that already
    decides it rather than re-derived here:

    * :func:`kirocrew_managed_names` -- our own MCP store wrote the entry. This is
      the single ownership discriminator, shared with the agent-spec emit path and
      the config-sync gate, so ownership means one thing everywhere.
    * :func:`get_visible_providers` -- the name is a Connections provider with a
      rendered card. Connect keys the store by provider slug and the card reads it
      back by slug, so the slug is the join between the two.

    Ownership ALONE is not enough. The dashboard's add-custom-server API writes to
    the same store, so a hand-added remote is every bit as "ours" while having no
    card anywhere. A provider whose launch gate is closed has no card either.
    Requiring a card keeps the annotation on servers that genuinely have a second
    surface, so the render layer never has to second-guess it.

    Registry slugs are slash-free, so ``mcp_server_alias`` is the identity on this
    set and kiro-cli's ``serverName`` is the slug verbatim -- no alias widening is
    needed. What remains open is an exact-slug collision: a server hand-added
    under a real slug is annotated, though it still renders on that provider's
    card, so a surface survives.

    Does blocking file I/O (store read + registry read) -- callers on the event
    loop must hand it to a worker thread.

    FAILS OPEN to the empty set on any error: nothing is annotated and every
    surface renders every banner, which is exactly today's behavior.
    """
    try:
        managed = kirocrew_managed_names()
        carded = {provider["slug"] for provider in get_visible_providers()}
    except Exception:
        logger.warning("Cannot resolve Connections-owned MCP names", exc_info=True)
        return frozenset()
    return frozenset(managed & carded)


def _card_signs_in_on_kas(slug: str) -> bool:
    """Whether *slug*'s Connect saves its sign-in for KAS chats, False when unknown. Blocking."""
    # Local so importing the chat runner does not load the Connections mint engine.
    from kiro_crew.connections.mint_kas import kas_sign_in_entry

    try:
        return kas_sign_in_entry(slug) is not None
    except Exception:
        logger.warning("Cannot resolve where %s's Connect signs in", slug, exc_info=True)
        return False


async def _card_owns_sign_in(client: Any, server_name: str, managed: frozenset[str]) -> bool:
    """Whether *server_name*'s card owns its consent: membership, and on KAS a saved KAS sign-in."""
    if not server_name or server_name not in managed:
        return False
    if capabilities_of(client).backend == ACP_BACKEND_KAS:  # harness-ok: KAS Connect sign-in
        return await asyncio.to_thread(_card_signs_in_on_kas, server_name)
    return True


async def _drain_session_init_oauth_requests(
    state: "DashboardState", slot: "_ChatSlot", client: Any
) -> None:
    """Surface the MCP OAuth requests kiro-cli buffered during session init.

    kiro-cli emits ``_kiro.dev/mcp/oauth_request`` while bringing MCP servers up;
    ``AcpClient`` collects them into ``pending_oauth_requests``. EVERY one is
    emitted as an ``mcp_oauth`` message, with no exceptions — that message is not
    just a banner, it is the state feed the Connections card reads its approval
    URL out of, so dropping one costs the user their only way to authorize.

    Requests for a server a Connections card owns are tagged ``card_owned`` (see
    :func:`_card_owns_sign_in`) purely so the render layer can decide
    whether chat needs to repeat a prompt the card already shows. That is a
    presentation question and it is answered where the flag that governs the card
    is known — not here.

    Async because resolving ownership reads files; the lookup runs in a worker
    thread and only when there is something to tag.
    """
    acp_client = getattr(client, "client", None)
    pop_pending = getattr(acp_client, "pop_pending_oauth_requests", None)
    if not callable(pop_pending):
        return
    pending = pop_pending() or []
    if not pending:
        # Resolve ownership only when there is something to tag — this runs on
        # every session init and the common case is zero requests.
        return
    managed = await asyncio.to_thread(_connections_managed_mcp_names)
    # The requests were buffered by the child `client` fronts, so that child's
    # process instance is the identity every one of these banners is stamped
    # with — the flow's loopback listener and verifier live in it.
    minted_by = str(getattr(client, "process_instance", "") or "")
    session_id = _provider_session_id(client)
    for req in pending:
        if not isinstance(req, dict):
            continue
        server_name = req.get("serverName") or ""
        # Raw (unredacted) name on purpose: store keys are raw and this is a
        # set-membership test, so an untrusted value can only miss. Redaction
        # happens inside _emit_mcp_oauth_request.
        oauth_url = req.get("oauthUrl") or ""
        await _approve_discovered_mcp_oauth_endpoint(server_name, oauth_url)
        _emit_mcp_oauth_request(
            state,
            slot,
            server_name,
            oauth_url,
            card_owned=await _card_owns_sign_in(client, server_name, managed),
            minted_by=minted_by,
            session_id=session_id,
            attempt=sign_in_card_stamp(client, server_name, _redact_acp_string),
        )
    # A sign-in that settled while these cards were drawn closes its card now.
    _close_settled_sign_in_cards(state, slot, client)


def _starts_sign_in_when_named(provider: Any) -> bool:
    """Whether a message naming a server that waits for a sign-in starts it on *provider*."""
    starts = getattr(provider, "starts_mcp_sign_in_when_named", None)
    try:
        return callable(starts) and starts() is True
    except Exception:  # noqa: BLE001 - an informational flag must never fail a publish
        logger.debug("Failed to read whether naming a server starts its sign-in", exc_info=True)
        return False


def _redacted_auth_blocked(
    payload: dict[str, Any] | None,
) -> tuple[dict[str, str], str, frozenset[str]]:
    """The report's ``blocked`` map, identity provider name and client-credentials
    servers (``client_credentials``), redacted for a chat row.

    Both are host-controlled text that reaches chat content and the WS broadcast,
    so each is passed through :func:`_redact_acp_string` here, beside the sign-in
    row's names, before ``_notice_mcp_auth_blocked`` draws them.
    """
    blocked = (payload or {}).get("blocked")
    names = (
        {
            _redact_acp_string(name): kind
            for name, kind in blocked.items()
            if isinstance(name, str) and name and isinstance(kind, str)
        }
        if isinstance(blocked, dict)
        else {}
    )
    idp = (payload or {}).get("identity_provider")
    plain = (payload or {}).get("client_credentials")
    client_credentials = frozenset(
        _redact_acp_string(name)
        for name in (plain if isinstance(plain, list) else ())
        if isinstance(name, str) and name
    )
    return (
        names,
        (_redact_acp_string(idp) if isinstance(idp, str) and idp else ""),
        client_credentials,
    )


def _publish_session_mcp_report(state: "DashboardState", slot: "_ChatSlot", provider: Any) -> None:
    """Store this session's MCP report on the slot and push the delta.

    What the session's backend actually reported about its servers, which is a
    different fact from the agent spec on disk or the gateway's own probe. It is
    published so a reader can tell "configured" from "started here" instead of
    having to infer one from the other.

    Takes the PROVIDER, not its inner client: the shared runtime's provider has
    no ``.client``, so reaching through one dropped the report on that transport
    entirely.
    """
    report = _session_mcp_report(provider)
    if report is None:
        return
    payload = report.payload()
    if payload is not None and _starts_sign_in_when_named(provider):
        # The chat's MCP view offers a Sign in button on each server waiting for
        # a sign-in only where the message that button sends starts one.
        payload["sign_in_by_name"] = True
    # A server this session reports as connected has signed in, however that
    # was learned: a mid-turn event, or a frame the init drain or a session
    # load consumed without one. Its next rejection is news, so its
    # rejected-banner record goes, before the unchanged-report early return.
    for name in (payload or {}).get("ready") or ():
        if isinstance(name, str) and name:
            forget_mcp_banner(slot, name)
            forget_mcp_banner(slot, _redact_acp_string(name))
    # The engine answers a sign-in request after 60 s at the latest, while the sign-in
    # runs on. Its real end is the server that turns to failed: the Authorize link is
    # dead then. One that was failed already says nothing about a link drawn since.
    before = (getattr(slot, "_mcp_report", None) or {}).get("failed") or ()
    failures = (payload or {}).get("failures") or {}
    for name in (payload or {}).get("failed") or ():
        error = failures.get(name, "")
        if name in before:
            continue
        if "timed out" in error.lower():
            _expire_ended_mcp_oauth_banners(state, slot, name)
        else:
            _mark_mcp_oauth_completed(state, slot, name, success=False, error=error)
    _notice_mcp_sign_in_needed(state, slot, payload, provider)
    _notice_mcp_may_need_sign_in(state, slot, payload, provider)
    # A server that waits for a client secret or the organization sign-in has no
    # sign-in a message can start, so the row above never names it.
    _notice_mcp_auth_blocked(state, slot, *_redacted_auth_blocked(payload))
    # Stamp the payload with the session it describes. This copy outlives its
    # owner — the report itself lives on the transport and is inherently that
    # session's — so without the id a reader cannot tell a current answer from a
    # replaced session's, which is the leak every teardown patch chased.
    session_id = str(getattr(provider, "session_id", "") or "")
    # Only the MCP panel reads a named start failure's row text and detail; the
    # stored payload keeps the hint for every other reader (``/mcp``, workers).
    shape = getattr(getattr(report, "start_failure_reason", None), "panel", None)
    panel = shape(payload) if callable(shape) else payload
    if slot.set_mcp_report(payload, session_id, *(() if panel is payload else (panel,))):
        state.broadcast_ws(
            "mcp_report_update",
            {"slot": slot.key, "mcp_report": panel},
        )


def _unresolved_control_plane(provider: Any) -> list[str]:
    """Kiro Crew's own servers this session's spec names and nothing sent it defines.

    Read off the session's MCP report (``unresolved_refs``, which
    :mod:`kiro_crew.acp.mcp_ref_guard` fills at session establishment), kept to
    ``CONTROL_PLANE_SERVERS`` and returned as this module's own constants in their
    order, never as spec text. Empty for a clean report, for a provider that keeps
    none, and for one that cannot be read.
    """
    report = _session_mcp_report(provider)
    if report is None:
        return []
    try:
        payload = report.payload() or {}
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("Failed to read the session MCP report", exc_info=True)
        return []
    refs = payload.get("unresolved_refs")
    unresolved = {ref for ref in refs if isinstance(ref, str)} if isinstance(refs, list) else set()
    return [name for name in CONTROL_PLANE_SERVERS if f"@{name}" in unresolved]


def _unresolved_control_plane_notice(names: list[str]) -> str:
    """The session-start notice naming the control-plane servers *names*."""
    one = len(names) == 1
    servers = ", ".join(names)
    refs = ", ".join(f"@{name}" for name in names)
    return (
        "⚠ This session started without Kiro Crew's own MCP "
        f"{'server' if one else 'servers'} {servers}. The agent's tools list names "
        f"{refs}, but nothing Kiro Crew sent this session defines "
        f"{'it' if one else 'them'}, so {'its' if one else 'their'} tools are missing "
        "here. On Kiro CLI this usually means the agent ran without its skill view: "
        "skill projection is off (agent.native_skill_projection), or too many skill "
        "views are on disk, which the skill views row of kirocrew doctor reports with "
        "the way to clear it. Fix that, then start a new chat."
    )


async def _notice_unresolved_control_plane(
    state: "DashboardState", slot: "_ChatSlot", provider: Any
) -> None:
    """One notice row on a new session that lacks Kiro Crew's own servers its spec names.

    The session's report records each ``@server`` ref nothing Kiro Crew sent the
    session defines, and apart from this row only the gateway log and the slot
    list's ``mcp_report`` carry it, which no chat surface renders. On kiro-cli a
    custom agent gets ``kirocrew-core`` and ``kirocrew-cron`` through its skill view
    only, so a spawn that falls back to the authored agent runs without them, and
    this row is how the chat says so.

    Only ``CONTROL_PLANE_SERVERS`` are named: every session is meant to hold them,
    so their absence is never the healthy state, while any other unresolved ref is
    left to the log line, the report and ``kirocrew doctor``. No row when
    the session's settings file withholds Crew's servers: the seed-declined notice
    already says so and names the remedy. Best-effort: a read that fails renders
    no row rather than failing the turn.
    """
    missing = _unresolved_control_plane(provider)
    if not missing:
        return
    read_cause = getattr(provider, "settings_withheld_cause", None)
    if callable(read_cause):
        try:
            cause = await asyncio.to_thread(read_cause)
        except Exception:  # noqa: BLE001 - an informational row must never fail a turn
            logger.debug("settings-withheld cause could not be read", exc_info=True)
            cause = ""
        if isinstance(cause, str) and cause:
            return
    append_and_surface(
        state,
        slot,
        "notice",
        _unresolved_control_plane_notice(missing),
        "msg msg-warn",
        meta={"kind": TOOLS_WITHHELD_NOTICE_KIND},
    )


#: Most servers the left-out notice names; the rest are counted.
_LEFT_OUT_NOTICE_NAMES = 8
#: ``meta.kind`` of that notice. The transcript keeps a row of this kind visible
#: when it folds the turn's steps (``TurnBlock.isAlwaysVisible``).
MCP_SERVERS_LEFT_OUT_KIND = "mcp_servers_left_out"


def _crew_left_out_notice(provider: Any, told: Collection[str] = ()) -> str:
    """The notice naming the servers Crew left out as unstartable, or ``""``.

    A name in *told* is left out.

    Read off the session's MCP report (``crew_left_out``, filled by
    ``record_pruned`` from the array prune and the spec writer's command-not-found
    drops, and pi's registration refusals), kept to the names still in its failed
    bucket, each with its own reason. The reason says what is wrong (a command not
    found, a same-named entry in pi's ``mcp.json``), so the row gives no cause of
    its own.
    """
    report = _session_mcp_report(provider)
    if report is None:
        return ""
    try:
        left_out = getattr(report, "crew_left_out", ())
        payload = report.payload() or {}
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("Failed to read the session MCP report", exc_info=True)
        return ""
    failed = set(payload.get("failed") or ())
    failures = payload.get("failures") or {}
    names = [n for n in left_out if isinstance(n, str) and n in failed and n not in told]
    if not names:
        return ""
    shown = [
        (
            f"{name}: {failures[name]}"
            if isinstance(failures.get(name), str) and failures[name]
            else name
        )
        for name in names[:_LEFT_OUT_NOTICE_NAMES]
    ]
    more = len(names) - len(shown)
    one = len(names) == 1
    # A reason holds commas of its own, so the entries are split by semicolons.
    return (
        f"⚠ This session started without MCP {'server' if one else 'servers'} "
        + "; ".join(shown)
        + (f" (+{more} more)" if more else "")
        + f". {'Its' if one else 'Their'} tools are missing here. Fix what "
        f"{'the reason names' if one else 'each reason names'}, then start a new chat."
    )


def _notice_crew_left_out_mcp(
    state: "DashboardState", slot: "_ChatSlot", provider: Any, told: Collection[str] = ()
) -> None:
    """One notice row on a new session that Crew started without some of its MCP servers.

    A server whose command was not found never reaches the harness: the spec
    writer drops it, or the array prune leaves it out. One that did not come up may be
    replaced by an empty one (``acp.mcp_relay_note``), which a chat may learn only as
    its first turn answers, so *told* names the servers an earlier row has. Apart from
    this row only the session report and the Connections page say so. Best-effort.
    """
    notice = _crew_left_out_notice(provider, told)
    if notice:
        append_and_surface(
            state, slot, "notice", notice, "msg msg-warn", meta={"kind": MCP_SERVERS_LEFT_OUT_KIND}
        )


#: ``meta.kind`` of the row that tells a chat its servers wait for a sign-in.
MCP_SIGN_IN_NEEDED_KIND = "mcp_sign_in_needed"
#: How many servers that row names; the rest are counted.
_MCP_SIGN_IN_NOTICE_NAMES = 5


def _mcp_sign_in_needed_notice(names: list[str], more: int) -> str:
    """The row's own text, for a surface that draws no card for it.

    The chat page draws the same sentence from ``meta`` in the reader's language
    (``McpSignInNeededNotice.tsx``); keep the two in step.
    """
    if len(names) == 1 and not more:
        name = names[0]
        return (
            f"⚠ {name} (an MCP server you added) needs you to sign in before its tools "
            f'work in this chat. Send a message that names {name}, such as "Sign in to '
            f'{name}".'
        )
    if more:
        listed = ", ".join(names) + f" and {more} more"
    else:
        listed = ", ".join(names[:-1]) + f" and {names[-1]}"
    return (
        "⚠ These MCP servers you added need you to sign in before their tools work in "
        f"this chat: {listed}. Each one needs its own sign-in. Send a message that "
        f'names it, such as "Sign in to {names[0]}".'
    )


def _notice_mcp_sign_in_needed(
    state: "DashboardState", slot: "_ChatSlot", payload: dict[str, Any] | None, provider: Any
) -> None:
    """One row naming the servers this session reports as waiting for a sign-in.

    A session that needs a sign-in draws a card only when its host sends a link by
    itself. A host that waits to be asked (KAS: the user names the server) leaves
    the chat with missing tools and nothing that says why, so this row names the
    servers that have no sign-in card in the chat and how to sign in. It starts no
    sign-in: the person does, by sending the message.

    Shown only where naming a server starts its sign-in: a backend whose host
    sends the consent link back (``ACP_BACKENDS_OPEN_EXTERNAL_URL``, the check
    ``begin_mcp_sign_in`` makes first). Elsewhere the advice would start nothing.

    A chat shows at most one such row per gateway run, and once a person's own
    plain dashboard chat has named a server, no other chat names it again in that
    run: a server that stays unsigned is not repeated in every chat. A chat whose
    rows in memory already name it (reopened after a restart) does not name it
    again. Best-effort: a row that cannot be built is skipped.
    """
    if slot._mcp_sign_in_notice_shown:
        return
    if capabilities_of(provider).backend not in ACP_BACKENDS_OPEN_EXTERNAL_URL:
        return
    try:
        waiting = [
            _redact_acp_string(name)
            for name in (payload or {}).get("awaiting_auth") or ()
            if isinstance(name, str) and name
        ]
        # A card counts only while it still offers this server a way in: it has
        # its link and is not finished, failed, withdrawn or expired. Marking a
        # card finished keeps its oauth_url, and a restored transcript keeps it too.
        # A card whose child is gone is judged expired only at read time, and that
        # verdict is never saved, so the read gate judges each card here too.
        # A rejected-link banner also counts: it already says why this server's
        # sign-in did not start, and its advice differs from this row's.
        live_child = _live_child_instance(state, slot)
        carded = {
            str(meta.get("server_name") or "")
            for row in slot.messages
            if isinstance(row, dict)
            and row.get("role") == "mcp_oauth"
            and isinstance(meta := row.get("meta"), dict)
            and (
                meta.get("rejected_url")
                or (
                    meta.get("oauth_url")
                    and not any(
                        meta.get(flag) for flag in ("completed", "failed", "superseded", "expired")
                    )
                    and _expire_dead_child_oauth_meta("mcp_oauth", meta, live_child) is meta
                )
            )
        }
        told = state._mcp_sign_in_notice_servers | {
            name
            for row in slot.messages
            if isinstance(row, dict)
            and row.get("role") == "notice"
            and isinstance(meta := row.get("meta"), dict)
            and meta.get("kind") == MCP_SIGN_IN_NEEDED_KIND
            for name in meta.get("servers") or ()
        }
        names = [name for name in waiting if name and name not in carded and name not in told]
        if not names:
            return
        shown = names[:_MCP_SIGN_IN_NOTICE_NAMES]
        more = len(names) - len(shown)
        slot._mcp_sign_in_notice_shown = True
        append_and_surface(
            state,
            slot,
            "notice",
            _mcp_sign_in_needed_notice(shown, more),
            "msg msg-warn",
            meta={"kind": MCP_SIGN_IN_NEEDED_KIND, "servers": shown, "more": more},
        )
        # Only a person's own plain dashboard chat uses up the run's one row: a cron's,
        # an app's, a channel's, a mode chat (an app page's worker) or a session an
        # agent opened (``_created_by``, though its origin is user) may go unread.
        if (
            slot._origin == SlotOrigin.USER
            and not slot._app
            and not slot.mode
            and not slot._created_by
        ):
            state._mcp_sign_in_notice_servers.update(shown)
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("Failed to show the MCP sign-in notice", exc_info=True)


#: ``meta.kind`` of the row that tells a chat a changed server waits for a new session.
MCP_RESTART_TO_LOAD_KIND = "mcp_restart_to_load"

#: The session notice mark of the row that tells an opencode chat a server may need a
#: sign-in, so the chat shows it once however the list of servers grows.
MCP_MAY_NEED_SIGN_IN_MARK = "mcp_may_need_sign_in"


def _mcp_may_need_sign_in_notice(names: list[str], more: int) -> str:
    """The row's text naming the remote servers *names* that asked Crew's probe to sign in."""
    one = len(names) == 1 and not more
    listed = ", ".join(names) + (f" and {more} more" if more else "")
    return (
        f"⚠ The MCP {'server' if one else 'servers'} {listed} may need a sign-in: "
        f"{'it answers' if one else 'each answers'} a request without credentials by "
        "asking for one. This harness cannot sign in to a remote MCP server through Kiro "
        "Crew yet. If its tools already work in this chat, nothing is wrong. If they do "
        "not, use a harness that can sign in, or give the server an Authorization header."
    )


def _notice_mcp_may_need_sign_in(
    state: "DashboardState", slot: "_ChatSlot", payload: dict[str, Any] | None, provider: Any
) -> None:
    """One row per chat naming the servers its report lists in ``sign_in_suspected``.

    Only where the harness has ``SessionCapabilities.reports_mcp_sign_in_suspects``
    (opencode): it sends no sign-in frame, so that list is what Crew's
    credential-free probe found (:mod:`kiro_crew.acp.mcp_sign_in_probe`).
    The server may already be signed in through opencode itself, so the row says
    "may", never that the server is broken. Best-effort: a row that cannot be
    built is skipped.
    """
    try:
        reports = capabilities_of(provider).reports_mcp_sign_in_suspects
        names = [
            _redact_acp_string(name)
            for name in ((payload or {}).get("sign_in_suspected") or () if reports else ())
            if isinstance(name, str) and name
        ]
        names = [name for name in names if name]
        if not names or not _session_notice_is_new(slot, MCP_MAY_NEED_SIGN_IN_MARK):
            return
        shown = names[:_MCP_SIGN_IN_NOTICE_NAMES]
        more = len(names) - len(shown)
        append_and_surface(
            state,
            slot,
            "notice",
            _mcp_may_need_sign_in_notice(shown, more),
            "msg msg-warn",
        )
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("Failed to show the MCP may-need-sign-in notice", exc_info=True)


def _mcp_restart_to_load_notice(names: list[str]) -> str:
    """The row's text naming the changed servers *names* this session will not load."""
    if len(names) == 1:
        return (
            f"⚠ The MCP server {names[0]} was added or changed after this chat's session "
            "started, and this session cannot load it. Start a new chat to use it."
        )
    return (
        f"⚠ The MCP servers {', '.join(names)} were added or changed after this chat's "
        "session started, and this session cannot load them. Start a new chat to use them."
    )


def notice_mcp_restart_to_load(state: "DashboardState", names: list[str]) -> int:
    """Tell each running chat whose session cannot load an MCP config change about it.

    A config write that rewrites the agent spec reaches a running session only on
    a backend that applies it live: kiro-cli watches its agent file, KAS takes a
    re-sent projection, Strands relaunches (``kiro_crew.mcp_hot_reload``). Any
    other session keeps the server set it started with, so each such session's
    report lists *names* in ``restart_to_load`` and its chat gets one notice row
    naming them. Nothing is restarted. A server already listed is not told again.
    A chat started ahead of its use is in no list, so nobody reads a row there: it gets
    none and is closed instead of used (``SessionManager.prestart_stamp``).

    Returns how many sessions were marked. Best-effort: a write already landed,
    so a slot that cannot be read is skipped rather than failing the request.
    """
    from kiro_crew.mcp_hot_reload import (
        provider_hot_reloads,
        provider_reinjects_mcp,
        provider_relaunches_for_mcp,
    )

    slots = getattr(state, "_slots", None)
    if not names or not isinstance(slots, dict):
        return 0
    seen: set[int] = set()
    marked = 0
    unlisted = unlisted_ready_workers(state)
    for slot in list(slots.values()):
        try:
            provider = state.sessions.get_provider(effective_session_key(slot))
            if provider is None or id(provider) in seen:
                continue
            seen.add(id(provider))
            if (
                provider_hot_reloads(provider)
                or provider_reinjects_mcp(provider)
                or provider_relaunches_for_mcp(provider)
            ):
                continue
            report = _session_mcp_report(provider)
            if report is None:
                continue
            fresh = list(report.mark_restart_to_load(names))
            # Published even when nothing was admitted: a name past the bound
            # still moves the report's omitted count.
            _publish_session_mcp_report(state, slot, provider)
            if not fresh:
                continue
            marked += 1
            if slot.key in unlisted:
                continue
            append_and_surface(
                state,
                slot,
                "notice",
                _mcp_restart_to_load_notice(fresh),
                "msg msg-warn",
                meta={"kind": MCP_RESTART_TO_LOAD_KIND, "servers": fresh},
            )
        except Exception:  # noqa: BLE001 - an informational row must never fail a write
            logger.debug("Failed to mark a session restart_to_load", exc_info=True)
    return marked


def _record_session_mcp_event(
    state: "DashboardState",
    slot: "_ChatSlot",
    provider: Any,
    kind: str,
    server_name: str,
    error: str = "",
    *,
    fanout_no_owner: bool = False,
) -> None:
    """Fold a mid-turn MCP registration event into the slot's report.

    The init drain has already consumed the frames it saw, so a server that
    finishes init after an OAuth callback (or fails later) shows up only here.
    Without this the report would freeze at its init-time answer and keep
    showing a server as unreported after it came up.

    ``fanout_no_owner`` comes from ``AcpEvent.runtime_global``: the banner is
    still surfaced for an ownerless event, only the report mutation is gated —
    the same split the compaction path already makes.

    A transport that folds each frame as it arrives (``folded_on_arrival``) has
    already recorded the state this event names, and maybe a newer one, so the
    event is not written to its report again: it only republishes. The slot
    drops a payload equal to the one it holds, so a repeat pushes nothing.
    """
    report = _session_mcp_report(provider)
    if report is None:
        return
    if not report.folded_on_arrival:
        report.record_event(kind, server_name, error, fanout_no_owner=fanout_no_owner)
    _publish_session_mcp_report(state, slot, provider)


def _left_out_names(provider: Any) -> set[str]:
    return set(getattr(_session_mcp_report(provider), "crew_left_out", ()))


def _watch_session_mcp_report(state: "DashboardState", slot: "_ChatSlot", provider: Any) -> None:
    """Republish this slot's MCP report each time the session's servers move it.

    The report follows its servers during a turn and between turns, and most of
    those moves (a server that simply connects) yield no turn event. Called at
    turn admission, after the report was published once: the hook belongs to the
    session's current report, so each turn sets it on the report it will read.
    A server Crew learns it left out after that gets its row here.

    A sign-in attempt the report settles gets its Authorize card completed here:
    most sign-ins end after the turn that offered them, and the engine's
    ``mcp_server_initialized`` reaches a turn only with the next message. Which
    card a settle may close is :mod:`kiro_crew.dashboard.mcp_sign_in_cards`'s rule.
    """
    told = _left_out_names(provider)
    note_sign_in_attempts(slot, provider)
    # A settle that came while no watch was set (an init drain's card) is taken now.
    session_id = str(getattr(provider, "session_id", "") or "")
    if session_id and slot._mcp_report_session_id == session_id:
        _close_settled_sign_in_cards(state, slot, provider)

    def republish() -> None:
        # Only while the slot still shows THIS session's report: a reset clears
        # the stored copy, and a late frame must not bring it back.
        session_id = str(getattr(provider, "session_id", "") or "")
        if session_id and slot._mcp_report_session_id == session_id:
            _publish_session_mcp_report(state, slot, provider)
            left_out = _left_out_names(provider)
            if left_out - told:
                _notice_crew_left_out_mcp(state, slot, provider, frozenset(told))
                told.update(left_out)
            _close_settled_sign_in_cards(state, slot, provider)

    provider.set_mcp_report_changed_hook(republish)


def _close_settled_sign_in_cards(state: "DashboardState", slot: "_ChatSlot", provider: Any) -> None:
    """Complete the card of each sign-in attempt the report settled that no card took yet.

    A settle no card can take stays open and is tried again at the next draw or
    report change, so only one a card took clears the rejected-banner record.
    """
    for name, attempt in open_sign_in_settles(slot, provider):
        if _mark_mcp_oauth_completed(
            state, slot, name, success=True, up_to=attempt, forget_rejection=False
        ):
            forget_mcp_banner(slot, _redact_acp_string(name))
            sign_in_settle_taken(slot, provider, name, attempt)


def _redact_acp_string(s: str) -> str:
    """Scrub credentials + exfil URLs from an ACP-controlled string.

    server_name and error fields come from kiro-cli (and ultimately from the
    MCP server's own metadata).  Treat them as untrusted: they end up in chat
    content and in the live WS broadcast, both of which are external surfaces.
    """
    if not s:
        return s
    from kiro_crew.security import redact

    s = redact(s)
    return s


async def _approve_discovered_mcp_oauth_endpoint(server_name: str, oauth_url: str) -> None:
    """Let the banner gate accept a configured server's own consent endpoint.

    Awaited just before :func:`_emit_mcp_oauth_request`. A consent URL whose
    endpoint is outside the builtin and operator sets is otherwise refused for
    its PKCE entropy, which left every hand-added remote MCP server with its own
    authorization server unconnectable. ``mcp_oauth_discovery`` verifies the
    endpoint against the discovery metadata of the server URL the operator
    configured and, on an exact match, approves it process-wide, so this banner
    and every later render of it (``chat_utils._redact_meta_for_role``) pass the
    same gate. It does nothing (and makes no request) for a URL the gate already
    accepts or would refuse for any other reason, and it never raises.
    """
    if not server_name or not oauth_url:
        return
    from kiro_crew.mcp_oauth_discovery import approve_discovered_oauth_endpoint

    await approve_discovered_oauth_endpoint(server_name, oauth_url)


def _provider_session_id(provider: Any) -> str:
    """The ACP session id *provider* serves, or "" when it has none."""
    session_id = getattr(provider, "session_id", "")
    return session_id if isinstance(session_id, str) else ""


def _append_rejected_mcp_oauth_banner(
    slot: "_ChatSlot",
    server_name: str,
    safe_name: str,
    ambiguous: bool,
    session_id: str,
    content: str,
    meta: dict[str, Any],
) -> None:
    """Append a rejected-URL banner unless it repeats the last one shown.

    kiro-cli retries a signed-out server's sign-in on every turn, so without
    this check the same rejection is posted on every user turn and every
    auto-nudge cycle. See :mod:`kiro_crew.dashboard.mcp_banner_dedupe`
    for what counts as a change.
    """
    if rejected_banner_is_repeat(
        slot, server_name, safe_name, ambiguous, session_id, content, str(meta.get("error", ""))
    ):
        logger.debug("ACP: not repeating an unchanged MCP OAuth rejection banner")
        return
    slot.append("mcp_oauth", content, "msg msg-warn", meta=meta)


def _emit_mcp_oauth_request(
    state: "DashboardState",
    slot: "_ChatSlot",
    server_name: str,
    oauth_url: str,
    card_owned: bool = False,
    minted_by: str = "",
    session_id: str = "",
    attempt: dict[str, Any] | None = None,
) -> None:
    """Append an mcp_oauth banner so the user can authorize an MCP server.

    If the URL is unsafe (non-http(s) scheme) or carries a credential / exfil
    pattern, surface a *rejected* banner explaining why instead of silently
    dropping.  Otherwise the user has no idea their MCP server failed to
    authenticate, and they can't escalate to whoever owns that server.

    ``minted_by`` is the process-instance identity of the ACP child asking for
    authorization — the process whose loopback listener and PKCE verifier the
    URL is redeemable against. It is stamped into the banner meta so the
    read-time gate (`_expire_dead_child_oauth_meta`) can withdraw the link the
    moment that child ceases to be the live one serving the slot, HOWEVER it
    ended: gateway restart, session reset, idle sweep, RSS recycle, or the
    child exiting on its own. An empty value stamps nothing, and an unstamped
    banner is judged dead on first read — the fail direction that removes a
    dead button rather than preserving it.

    ``card_owned`` records that some other surface owns this request's consent
    flow end to end — see :func:`_connections_managed_mcp_names`. It is an
    annotation, not a filter: the message is appended either way, because it is
    also the data feed that surface reads its approval URL out of. Only the
    render layer may act on it. Left off, the meta key is absent and the message
    is byte-identical to an unannotated one.

    Deliberately annotates the authorize banner only. A rejected URL is a
    security notice rather than a consent prompt — no card can act on it — so it
    stays unconditionally visible wherever banners render.

    ``session_id`` is the ACP session the request came from. With it, a
    rejected banner that repeats the last one shown for the same server in the
    same session is not posted again (see
    :mod:`~kiro_crew.dashboard.mcp_banner_dedupe`). Without it every
    rejection is posted. The authorize banner is always posted: it carries a
    fresh link.
    """
    safe_name = _redact_acp_string(server_name)
    ambiguous = _mcp_server_name_is_ambiguous(server_name, safe_name)
    label = safe_name or "MCP server"

    if not _is_safe_oauth_url(oauth_url):
        logger.warning("ACP: refusing unsafe MCP OAuth URL for %s", server_name or "(unknown)")
        _append_rejected_mcp_oauth_banner(
            slot,
            server_name,
            safe_name,
            ambiguous,
            session_id,
            f"🚫 {label} sent an unsafe authentication URL (scheme rejected).",
            {
                "server_name": safe_name,
                "failed": True,
                "rejected_url": True,
                "error": "unsafe URL scheme",
            },
        )
        return
    if oauth_url_contains_credential(oauth_url, server_name):
        # Two distinct causes reach this branch and the user cannot tell them
        # apart from the banner alone:
        #   1. A genuinely bogus URL — legitimate OAuth consent URLs carry
        #      state/code_challenge/client_id, never AKIA*/Bearer/etc.
        #   2. A legitimate consent URL at an endpoint outside
        #      ``_OAUTH_AUTHORIZATION_ENDPOINTS``. The PKCE entropy carve-out
        #      applies only at an approved (host, path), so an unlisted
        #      self-hosted IdP has its ``code_challenge`` scanned as a bare
        #      secret and fails closed.
        # Case 2 has a remedy (the ``oauth_endpoints.json`` operator keystone,
        # see security._load_operator_oauth_endpoints) but it is agent-fenced
        # with no dashboard writer, so naming it here is the only way the user
        # learns it exists. Without this the failure reads as unfixable.
        # Only the server's name is logged; the rejected URL never is.
        logger.warning(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            "ACP: rejecting MCP OAuth URL with credential/exfil pattern for %s",
            server_name or "(unknown)",
        )
        # Name the endpoint so case 2 is actionable: without the host+path the
        # user cannot know what to write into oauth_endpoints.json. The helper
        # returns host and path ONLY (query/PKCE material is never echoed) and
        # self-redacts a credential-bearing path, so surfacing it does not
        # weaken the rejection.
        endpoint = sanitized_oauth_endpoint(oauth_url)
        rejected_meta: dict[str, Any] = {
            "server_name": safe_name,
            "failed": True,
            "rejected_url": True,
            "error": "URL contained credential or exfiltration pattern",
            "remedy": "oauth_endpoints.json",
        }
        if endpoint is not None and is_loopback(endpoint[0]):
            # An authorize URL on this machine. The oauth_endpoints.json remedy
            # cannot apply here: the file refuses loopback hosts, and the gate
            # never relaxes http or an explicit port. In practice this is the
            # MCP client's own OAuth fallback after a local, no-auth server
            # failed one connect, so the advice is a retry. The guard verdict
            # above is unchanged; only the advice differs. The failed banner
            # renders meta["error"], so the advice must ride there.
            rejected_host, rejected_path = endpoint
            rejected_meta.pop("remedy")
            loopback_advice = (
                f"sign-in URL on this machine ({rejected_host}{rejected_path}) was "
                "rejected. A local MCP server that needs no sign-in usually lands "
                "here when its first connection attempt failed and the MCP client "
                "fell back to OAuth. Check the server is running, then start a new "
                "chat to reconnect."
            )
            rejected_meta["error"] = loopback_advice[0].upper() + loopback_advice[1:]
            _append_rejected_mcp_oauth_banner(
                slot,
                server_name,
                safe_name,
                ambiguous,
                session_id,
                f"🚫 {label}: {loopback_advice}",
                rejected_meta,
            )
            return
        endpoint_detail = ""
        if endpoint is not None:
            rejected_host, rejected_path = endpoint
            # The dashboard's failed-banner renderer (McpOAuthBanner) displays
            # meta["error"], not the content string — the endpoint must ride in
            # the error field to actually reach the user's screen. The banner
            # content below additionally spells the oauth_endpoints.json entry
            # shape, so text + error together carry the whole remedy; no extra
            # meta keys are emitted because no surface reads them.
            rejected_meta["error"] = (
                "URL contained credential or exfiltration pattern "
                f"(endpoint: {rejected_host}{rejected_path})"
            )
            # The failed banner renders ONLY meta["error"], so the remedy has to
            # ride there too or it never reaches the screen. It is
            # added only when writing the entry would actually clear this
            # rejection: sanitized_oauth_endpoint_display re-runs the gate as if
            # the endpoint were approved and answers None for a fixed
            # credential, http, an explicit port, a loopback/IP host, a redacted
            # or capped component, or a shape the extension loader refuses.
            # Those keep the bare error rather than advertise a fix that fails.
            # Naming the remedy changes no verdict: the URL is still rejected
            # and the file stays operator-written, out-of-band.
            if sanitized_oauth_endpoint_display(oauth_url) is not None:
                entry = json.dumps({"host": rejected_host, "path": rejected_path})
                # One wording for both cases that get the advice: a provider Kiro Crew does
                # not know, and a built-in endpoint whose client_id only an operator entry
                # exempts. So it says what this sign-in needs, not who the provider is. The
                # helper above alone decides who gets the advice.
                rejected_meta["error"] = (
                    "Kiro Crew did not open this sign-in page. For this sign-in, its address "
                    "must first be on your own list of sign-in pages "
                    f"(endpoint: {rejected_host}{rejected_path})"
                    ". If you trust this identity provider, add "
                    f'{entry} to "additional_authorization_endpoints" in '
                    f"{oauth_endpoints_path()} and retry"
                )
            endpoint_detail = (
                f" The rejected authorization endpoint was "
                f"{rejected_host}{rejected_path} (query values withheld)."
            )
        _append_rejected_mcp_oauth_banner(
            slot,
            server_name,
            safe_name,
            ambiguous,
            session_id,
            f"🚫 {label} sent an authentication URL containing a credential "
            f"pattern (rejected).{endpoint_detail} If this is a self-hosted "
            "or otherwise unlisted identity provider, its authorization "
            "endpoint may need adding to oauth_endpoints.json in the Kiro "
            'Crew data home, shaped {"additional_authorization_endpoints": '
            '[{"host": ..., "path": ...}]}; otherwise ask the server owner '
            "to fix the URL.",
            rejected_meta,
        )
        return
    # A new authorize request for this server means kiro-cli started a FRESH
    # flow, and the loopback listener plus the PKCE verifier live in that flow —
    # so every still-open banner for the same server now points at a callback
    # port that cannot redeem anything. Retire them before appending, or
    # the older button stays live-looking forever and sends the browser to a
    # dead port that answers with a bare `/?code=…` page.
    #
    # Deliberately NOT done on the two rejected-URL branches above: those append
    # a banner with no `oauth_url`, so superseding an older one there would take
    # away the only authorize affordance the user has and hand back nothing.
    _supersede_open_mcp_oauth_banners(state, slot, safe_name, ambiguous)
    # A sign-in prompt is a new state for this server: a rejection after it is
    # news again, so it must not be held back as a repeat of an older one.
    forget_mcp_banner(slot, safe_name)
    content = f"🔐 {label} requires authentication."
    meta: dict[str, Any] = {
        "server_name": safe_name,
        "oauth_url": oauth_url,
        # The process instance that owns the listener and the PKCE verifier this
        # URL is redeemable against. Read back by `_expire_dead_child_oauth_meta`,
        # which withdraws the link once this stops being the live child serving
        # the slot — covering every way the flow can die (hard restart, session
        # reset, idle sweep, RSS recycle, self-exit) with one comparison, because
        # no code of ours has to run at the moment of death. Stamped ONLY on this
        # branch: the rejected-URL branches carry no `oauth_url`, so they have no
        # link whose liveness this could describe.
        "child": minted_by,
    }
    if card_owned:
        meta["card_owned"] = True
    # The sign-in attempt this link belongs to (``mcp_sign_in_cards.sign_in_card_stamp``).
    meta.update(attempt or {})
    # Recorded before the append, so the first read of this row (a refetch the
    # append's broadcast may trigger) already finds it. Every later read of the
    # banner goes through `_redact_meta_for_role`, which shows the link only for
    # a (child, URL) pair recorded here; see `mcp_oauth_provenance`.
    record_emitted(minted_by, oauth_url)
    slot.append(
        "mcp_oauth",
        content,
        "msg msg-info",
        meta=meta,
    )
    # The read gate withdraws this link on the next fetch once `minted_by` is no
    # longer the live child, but an open tab does not refetch. This watch tells
    # it as soon as that happens, however the child ended.
    watch_open_oauth_banners(state, slot)


def _supersede_open_mcp_oauth_banners(
    state: "DashboardState", slot: "_ChatSlot", safe_name: str, ambiguous: bool
) -> None:
    """Retire every still-open mcp_oauth banner for ``safe_name``.

    An authorize link is only redeemable while the kiro-cli flow that minted it
    is alive: that process owns the loopback listener the provider redirects to
    and the PKCE verifier the code is exchanged with. A newer request replaces
    both, so an older open banner is unredeemable by anyone — clicking it walks
    the user through a full provider login and lands them on a bare
    ``http://127.0.0.1:<dead-port>/?code=…`` page that looks like success and
    consumes nothing.

    ``oauth_url`` is POPPED rather than merely flagged around, so a client that
    does not know the ``superseded`` flag still cannot render the dead link —
    the render layers all gate on having a URL. This mirrors the vocabulary the
    relay already answers a dead callback port with (``approval_superseded``).

    Walks the whole history rather than stopping at the first match: banners
    accumulate one per re-announce (every session init re-emits pending
    requests), and leaving any of them open is the defect.

    Retires NOTHING when *ambiguous* -- see
    :func:`_mcp_server_name_is_ambiguous`. Once redaction has collapsed the
    stored name, a row bearing it may belong to a different server, and this
    function's whole effect is to POP a URL: acting on a guess would take away a
    link that is still live and still the user's only way in. That is strictly
    worse than the stale link this exists to withdraw, so the ambiguous case
    keeps the same posture the rejected-URL branches take -- leave the banner
    alone rather than remove an affordance we cannot prove is dead. The cost is a
    known limitation: a server whose NAME looks like a credential keeps its stale
    banner, exactly as it does on main today.
    """
    if ambiguous:
        return
    label = safe_name or "MCP server"
    _retire_open_mcp_oauth_banners(
        state,
        slot,
        safe_name,
        {"superseded": True},
        f"↻ {label} sign-in is no longer active — a newer request replaced it.",
    )


def _expire_ended_mcp_oauth_banners(
    state: "DashboardState", slot: "_ChatSlot", server_name: str
) -> None:
    """Withdraw ``server_name``'s open Authorize links once its sign-in attempt ended.

    The runtime calls this (see :func:`_watch_mcp_sign_in_ends`) when a sign-in
    Crew started ends unconnected, whether or not a turn is running. The engine
    kept that attempt's callback listener open only for its connect timeout (60 s
    by default), so the link would walk the user through the provider's consent
    page to a refused ``localhost`` port. The row takes
    ``expired`` with ``expired_reason: "attempt_ended"``, which the banner draws
    as a timed-out sign-in; a later success still turns it green (see
    :func:`_mark_mcp_oauth_completed`). An ambiguous name retires nothing, for
    the reason :func:`_supersede_open_mcp_oauth_banners` gives.
    """
    safe_name = _redact_acp_string(server_name)
    if _mcp_server_name_is_ambiguous(server_name, safe_name):
        return
    label = safe_name or "MCP server"
    _retire_open_mcp_oauth_banners(
        state,
        slot,
        safe_name,
        {"expired": True, "expired_reason": "attempt_ended"},
        f"⌛ {label} sign-in timed out before it was completed.",
    )


def _watch_mcp_sign_in_ends(state: "DashboardState", slot: "_ChatSlot", client: Any) -> None:
    """Have *client* retire this chat's Authorize links whose sign-in attempt ended.

    Called by :func:`_show_mcp_oauth_request` before it draws a link, on the two
    paths a sign-in Crew starts reaches the chat by: a turn's event and a link
    that lands between turns. An attempt that ends before that row exists (its
    link queued behind a prompt, or the draw still awaiting discovery) finds
    nothing to retire, so the draw asks ``client.mcp_sign_in_ended`` once the
    row is appended.
    """
    client.set_mcp_sign_in_ended_hook(
        functools.partial(_expire_ended_mcp_oauth_banners, state, slot)
    )


def _retire_open_mcp_oauth_banners(
    state: "DashboardState",
    slot: "_ChatSlot",
    safe_name: str,
    terminal: dict[str, Any],
    new_content: str,
) -> None:
    """Withdraw the link from every open banner for ``safe_name``, marking it *terminal*."""
    for message in slot.messages:
        if message.get("role") != "mcp_oauth":
            continue
        meta = message.get("meta") or {}
        if meta.get("server_name") != safe_name:
            continue
        if (
            meta.get("completed")
            or meta.get("failed")
            or meta.get("superseded")
            or meta.get("expired")
        ):
            continue
        # Redact the RESTORED payload before it is re-emitted, for the same
        # reason _mark_mcp_oauth_completed does: this copies a stored dict into
        # both slot.messages and a broadcast that bypasses _prepare_messages.
        # Safe here despite that gate being stricter than the emit-path one
        # (see the long note in _mark_mcp_oauth_completed) because `oauth_url`
        # is dead data on this path — it is dropped outright below and a
        # retired row renders no link.
        new_meta = _redact_meta_for_role("mcp_oauth", dict(meta))
        new_meta.pop("oauth_url", None)
        new_meta.update(terminal)
        row_mid = new_meta.get("mid")
        # Resolve by `mid`, this row's server-minted identity, NOT by `ts`. That
        # column is not an identity: `_ChatSlot.append` preserves an explicitly
        # supplied `ts` verbatim for a row replayed from a channel transcript, and
        # a coarse OS clock stamps two same-tick rows identically. A ts lookup
        # resolves the FIRST match, so on a collision this loop would rewrite one
        # row once per duplicate and leave the later banner open, still offering
        # the dead link this function exists to withdraw.
        if (
            slot.update_message(
                message.get("ts", ""),
                content=new_content,
                meta=new_meta,
                mid=row_mid if isinstance(row_mid, str) else None,
            )
            is None
        ):
            continue
        # The wire payload differs from what is PERSISTED, in two deliberate ways.
        #
        # `mid` travels so the CLIENT can resolve the same row the same way -- its
        # patch reducer prefers it over `ts` for exactly the reason above.
        #
        # `oauth_url` is sent back as an empty string even though it is ABSENT from
        # the persisted meta, because the client MERGES an incoming meta over the
        # row's existing one rather than replacing it. Omitting the key would leave
        # the live URL in place on the client row -- harmless for a client that
        # knows the terminal flag, but a tab still running pre-upgrade JS would keep
        # rendering the dead link. An empty string fails that client's own
        # isSafeOAuthUrl check, so the banner withdraws instead.
        state.broadcast_ws(
            "chat_message_update",
            {
                "slot": slot.key,
                "ts": message.get("ts", ""),
                "mid": row_mid or "",
                "meta": {**new_meta, "oauth_url": ""},
                "content": new_content,
            },
        )


def _session_mcp_report(provider: Any) -> "SessionMcpReport | None":
    """The provider's per-session MCP report, or None when it keeps none.

    Reached through the ``LLMProvider`` contract, NOT by probing an attribute.
    The probe this replaces asked the provider's inner ``.client`` — which the
    shared runtime's provider does not have, so it silently answered None there
    and the whole report went missing on that transport while looking fine on the
    dedicated one. A declared method with a safe default cannot fail that way.
    """
    if provider is None:
        return None
    try:
        report = provider.mcp_session_report()
    except Exception:  # pragma: no cover — a report is never worth a failed turn
        logger.debug("Failed to read the session MCP report", exc_info=True)
        return None
    return report if isinstance(report, SessionMcpReport) else None


def _mark_mcp_oauth_completed(
    state: "DashboardState",
    slot: "_ChatSlot",
    server_name: str,
    success: bool,
    error: str = "",
    *,
    up_to: int | None = None,
    forget_rejection: bool = True,
) -> bool:
    """Patch the most recent open mcp_oauth banner for ``server_name`` to a terminal state.

    A success also clears the server's rejected-banner record, so a later
    sign-out is announced again even when its rejection reads the same. With
    *up_to*, the settled sign-in attempt, a card drawn for a newer attempt is
    not touched (``mcp_sign_in_cards.sign_in_card_may_close``). True when a card
    was patched. ``forget_rejection=False`` leaves the rejected-banner record to
    the caller.
    """
    safe_name = _redact_acp_string(server_name)
    if success and forget_rejection:
        forget_mcp_banner(slot, safe_name)
    target: dict | None = None
    newer_completed = False
    for m in reversed(slot.messages):
        if m.get("role") != "mcp_oauth":
            continue
        meta = m.get("meta") or {}
        # Compare against the redacted form already stored on the banner.
        if not sign_in_card_may_close(meta, server_name, up_to, _redact_acp_string):
            continue
        # A success still lands on a timed-out attempt's row: the server is
        # signed in, however the sign-in finished. Not past a newer row that is
        # already completed: one success arrives twice (the session's report,
        # then the turn's event), and the retry's row took it the first time.
        attempt_ended = meta.get("expired_reason") == "attempt_ended"
        newer_completed = newer_completed or bool(meta.get("completed"))
        if (
            meta.get("completed")
            or meta.get("failed")
            or meta.get("superseded")
            or (meta.get("expired") and not (success and attempt_ended and not newer_completed))
        ):
            continue
        target = m
        break
    if target is None:
        return False
    # Redact the RESTORED payload before it is re-emitted. This function copies the
    # whole stored dict into both slot.messages and the `chat_message_update`
    # broadcast below, and that broadcast bypasses _prepare_messages — a genuine
    # egress point.
    #
    # Scope of the exposure, stated precisely: the SAVE path already redacts meta
    # (`_build_message_entry`), and `ConversationLog.append` has no `meta` parameter
    # at all, so meta this version wrote to disk comes back already clean. What this
    # guards is history lines this version did not write — legacy lines, a tampered
    # session file, or the verbatim-preserved foreign byte ranges. That is the same
    # threat model the sibling gates are written against, so it is defence in depth
    # rather than a live hole.
    #
    # The matching loop above reads only control fields (`server_name`,
    # `completed`, `failed`), which is why this reader looked safe on a first pass.
    # What decides safety is not which fields a reader INSPECTS but whether it
    # re-emits the dict. This one does.
    #
    # CAREFUL — `_redact_meta_for_role` is STRICTER than the emit-path gate and does
    # NOT preserve realistic `oauth_url`s: it calls `redact_exfiltration_urls`,
    # whose query-length (>=200) and base64-blob heuristics blank a real Google OIDC
    # or GitHub PKCE consent URL. (Measured: those two are blanked; only a short URL
    # survives.) The emit-path gate `security.oauth_url_contains_credential`
    # deliberately exempts OAuth params from exactly those heuristics — it is
    # "the sole path allowed to exempt standard OAuth entropy from the generic
    # URL heuristics" (its docstring).
    #
    # That is harmless HERE only because `oauth_url` is dead data by this point:
    # every path through this function sets `completed` or `failed`, and
    # McpOAuthBanner.tsx returns on the `failed` (line 50) and `completed` (line 61)
    # branches BEFORE the link-rendering branch (line 73). Do NOT reuse this gate on
    # a path where the authorize link is still rendered — there it would break the
    # user's ability to authorize an MCP server.
    new_meta = _redact_meta_for_role("mcp_oauth", dict(target.get("meta") or {}))
    if success:
        new_meta["completed"] = True
        new_meta.pop("failed", None)
        new_meta.pop("error", None)
        new_meta.pop("expired", None)
        new_meta.pop("expired_reason", None)
    else:
        new_meta["failed"] = True
        safe_err = _redact_acp_string(error)
        if safe_err:
            new_meta["error"] = safe_err
    label = safe_name or "MCP server"
    new_content = f"🔓 {label} authenticated." if success else f"🚫 {label} authentication failed."
    # Resolve and broadcast by `mid`, the row's server-minted identity, for the
    # same reason the supersede path does: two rows can carry one `ts`, and a ts
    # lookup resolves the first match, so a completion could land on the wrong
    # banner. `ts` stays in the payload and as the resolver's fallback for a legacy
    # row written before the id existed.
    target_mid = new_meta.get("mid")
    updated = slot.update_message(
        target.get("ts", ""),
        content=new_content,
        meta=new_meta,
        mid=target_mid if isinstance(target_mid, str) else None,
    )
    if updated is None:
        return False
    state.broadcast_ws(
        "chat_message_update",
        {
            "slot": slot.key,
            "ts": target.get("ts", ""),
            "mid": target_mid or "",
            "meta": new_meta,
            "content": new_content,
        },
    )
    return True


async def _show_mcp_oauth_request(
    state: "DashboardState",
    slot: "_ChatSlot",
    client: Any,
    server_name: str,
    oauth_url: str,
    *,
    runtime_global: bool = False,
    between_turns: bool = False,
) -> None:
    """Draw one MCP server's consent link in this chat as its Authorize banner.

    The one pipeline a link takes, whether a turn yielded it or it reached the
    chat between turns (:func:`_watch_mcp_consent_between_turns`); it needs no
    turn. A request for a server a Connections card owns is tagged exactly as the
    session-init drain tags it, or the render layer cannot drop a prompt the card
    already shows: kiro-cli retries a signed-out server's sign-in on every turn,
    so a carded provider reaches this on every turn of every session.
    """
    name = server_name or ""
    _watch_mcp_sign_in_ends(state, slot, client)
    managed = await asyncio.to_thread(_connections_managed_mcp_names) if name else frozenset()
    await _approve_discovered_mcp_oauth_endpoint(server_name, oauth_url)
    card_owned = await _card_owns_sign_in(client, name, managed)
    if between_turns and (
        state._slots.get(slot.key) is not slot
        or state.sessions.get_provider(effective_session_key(slot)) is not client
    ):
        return  # no turn held the session: the chat closed or its session was reset meanwhile
    _emit_mcp_oauth_request(
        state,
        slot,
        server_name,
        oauth_url,
        card_owned=card_owned,
        minted_by=str(getattr(client, "process_instance", "") or ""),
        session_id=_provider_session_id(client),
        attempt=sign_in_card_stamp(client, name, _redact_acp_string),
    )
    # A sign-in that settled while this link awaited its draw closes the card now.
    _close_settled_sign_in_cards(state, slot, client)
    if client.mcp_sign_in_ended(name):
        _expire_ended_mcp_oauth_banners(state, slot, name)
    _record_session_mcp_event(
        state,
        slot,
        client,
        EVENT_MCP_OAUTH_REQUEST,
        server_name,
        fanout_no_owner=runtime_global,
    )


def _watch_mcp_consent_between_turns(
    state: "DashboardState", slot: "_ChatSlot", client: Any
) -> None:
    """Have *client* hand this chat each consent link that reaches it while no turn reads.

    A KAS sign-in starts at turn start, and the engine's discovery often sends
    its link after that turn ended; the provider then gives it here instead of
    queueing it for a turn that may come too late. The link is drawn by
    :func:`_show_mcp_oauth_request` in a task the gateway holds, since the
    provider's caller cannot wait; a draw that fails is logged, and one whose chat
    closed or whose session was reset meanwhile draws nothing. Called at turn
    admission; a provider that receives no such link ignores it.
    """

    def deliver(request: dict[str, str]) -> bool:
        task = asyncio.get_running_loop().create_task(
            _show_mcp_oauth_request(
                state,
                slot,
                client,
                request["serverName"],
                request["oauthUrl"],
                between_turns=True,
            )
        )
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
        task.add_done_callback(_log_task_exception)
        return True

    client.set_mcp_consent_hook(deliver)


async def _on_mcp_oauth_request(turn: _ChatTurn, event) -> None:
    """An MCP server's OAuth request a turn yielded."""
    # kiro-cli emits this notification when an MCP server's token
    # has expired or never existed. Surface as an inline banner —
    # kiro-cli's local callback handles the rest of the OAuth flow.
    await _show_mcp_oauth_request(
        turn.state,
        turn.slot,
        turn.client,
        event.server_name,
        event.oauth_url,
        runtime_global=event.runtime_global,
    )


async def _on_mcp_server_initialized(turn: _ChatTurn, event) -> None:
    """An MCP server that finished initializing."""
    client = turn.client
    slot = turn.slot
    state = turn.state
    # kiro-cli emits this once an MCP server has finished init
    # (typically right after a successful OAuth callback completes).
    # Patch the matching mcp_oauth banner so the user sees a
    # confirmation instead of a stale "Authorize" prompt, unless this event
    # repeats a settle already shown (``mcp_sign_in_cards.sign_in_event_settle``).
    closes, up_to = sign_in_event_settle(slot, client, event.server_name)
    if closes and _mark_mcp_oauth_completed(
        state, slot, event.server_name, success=True, up_to=up_to
    ):
        if up_to is not None:
            sign_in_settle_taken(slot, client, event.server_name, up_to)
    _record_session_mcp_event(
        state,
        slot,
        client,
        event.kind,
        event.server_name,
        fanout_no_owner=event.runtime_global,
    )


async def _on_mcp_server_init_failure(turn: _ChatTurn, event) -> None:
    """An MCP server that failed to initialize."""
    client = turn.client
    slot = turn.slot
    state = turn.state
    _mark_mcp_oauth_completed(state, slot, event.server_name, success=False, error=event.text or "")
    _record_session_mcp_event(
        state,
        slot,
        client,
        event.kind,
        event.server_name,
        event.text or "",
        fanout_no_owner=event.runtime_global,
    )
