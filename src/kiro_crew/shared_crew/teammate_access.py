"""Who a Shared Crew teammate is, and whether an owner gate admits them.

A teammate is a person a sharing path admitted by its own check:

* an SSM invite guest on the Session Manager listener (:func:`is_ssm_guest_request`);
* a team Crew teammate the Kiro relay verified and this Crew's relay client handed
  over (``routes_identity._relay_teammate``);
* a collaborator a Tailscale membership boundary admitted: the direct tailnet
  listener's ``whois`` or the allowlisted ``tailscale serve`` path
  (``collaborators.is_collaborator_actor``).

While roles are off, every admitted person has the owner's rights, so a teammate passes
every owner gate (``source_providers.is_owner_dashboard_request``) except on what
:func:`is_owner_only_for_teammates` keeps for the owner:

* the rows of :data:`kiro_crew.shared_crew.teammate_rules.OWNER_RULES`: a security
  setting, or a change that destroys something of the owner's for good. What a
  teammate may still remove is :func:`teammate_owns_target`;
* every route the relay refuses a remote caller by its path alone
  (``kiro_relay.limits.remote_route_limit``): remote instances, whose routes mint a
  peer's owner token; Crew's local tokens and secrets, the vault, an app secret, a
  webhook bearer; shutdown; and a path not in canonical form.

A teammate is not the owner for redaction either: what they read stays redacted
while the owner's switch is off (the recorded credential-redaction decision: the
owner's OFF covers only what the owner alone sees), so the redaction audience asks
``is_host_owner_dashboard_request`` and a teammate's owner socket carries
:data:`TEAMMATE_WS_FLAG`.

A teammate keeps their own identity: ``request["user"]`` stays their subject
(``ssm:<invite>``, ``relay:<id>``, ``tailnet:uid:<id>``) and the published actor
stays their principal, so every audit row and attribution names them, never the
owner. A Slack, Telegram, Teams or Webex allowlist link, an app token, an internal
caller, a widened-bind tailnet peer (attribution only) and an Unknown actor are not
teammates. The SSM and Tailscale paths exist only while the Shared Crew preview is
on; a relay teammate is the team Crew's own access path, granted by the control
plane, and is admitted as its other routes admit it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import parse_qsl

from kiro_crew.shared_crew.teammate_rules import (
    ROUTINES_START,
    OwnerRule,
    owner_rule_for,
    owner_rule_for_config_key,
)

logger = logging.getLogger(__name__)

__all__ = [
    "TEAMMATE_WS_FLAG",
    "TERMINAL_PATH_PREFIXES",
    "is_admission_config_key",
    "is_owner_only_for_teammates",
    "is_shared_crew_teammate",
    "is_ssm_guest_request",
    "is_terminal_request",
    "owner_only_config_key_refusal",
    "may_ask_bot_undo",
    "owner_rule_of",
    "principal_id_of",
    "teammate_owns_target",
    "teammate_passes_owner_gate",
]

#: Every route that opens, drives, lists or launches a host shell.
TERMINAL_PATH_PREFIXES = ("/api/terminal", "/api/ws/terminal")

#: Set on an owner socket a teammate opened, so the WebSocket redaction treats it as
#: a non-owner reader while every owner frame still reaches it.
TEAMMATE_WS_FLAG = "_shared_crew_teammate"


def is_admission_config_key(path: str) -> bool:
    """Whether config key *path* opens a listener or a tunnel, or is an allow-list."""
    rule = owner_rule_for_config_key(path)
    return rule is not None and rule.action == "config.access"


def owner_only_config_key_refusal(key: str) -> str | None:
    """Why config key *key* is the machine owner's to write, or ``None`` when it is not.

    The one answer the config route (``core_config_patch``) and a change card's press
    (``change_cards_press_rules``) give everyone but the machine owner.
    """
    rule = owner_rule_for_config_key(key)
    if rule is None:
        return None
    if key == "instances" or key.startswith("instances."):
        return "only the Crew owner can manage remote crews"
    if rule.action == "config.access":
        return "only the Crew owner can change who may reach this Crew"
    return "only the Crew owner can change this security setting"


def owner_rule_of(request: Any) -> OwnerRule | None:
    """The owner rule *request* falls under, by its path and its matched route."""
    method = str(getattr(request, "method", "GET") or "GET")
    path = str(getattr(request, "path", "") or "")
    route = getattr(getattr(request, "match_info", None), "route", None)
    canonical = getattr(getattr(route, "resource", None), "canonical", "")
    return owner_rule_for(
        method,
        path,
        canonical if isinstance(canonical, str) else "",
        query=getattr(request, "query", None),
    )


def is_owner_only_for_teammates(request: Any) -> bool:
    """Whether *request* addresses a route a teammate does not get as the owner does."""
    from kiro_crew.dashboard.kiro_relay.limits import remote_route_limit

    if remote_route_limit(str(getattr(request, "path", "") or "")) is not None:
        return True
    rule = owner_rule_of(request)
    return rule is not None and not rule.held_in


def is_terminal_request(request: Any) -> bool:
    """Whether *request* addresses a Terminal route."""
    path = str(getattr(request, "path", "") or "")
    return any(path == p or path.startswith(p + "/") for p in TERMINAL_PATH_PREFIXES)


def _dashboard_user_session(getter: Any) -> bool:
    """The dashboard-user claims token auth publishes: never an app or internal caller."""
    if getter("internal_auth") is True or getter("app", None) != "":
        return False
    return getter("is_dashboard_user") is True


def is_ssm_guest_request(request: Any) -> bool:
    """Whether *request* is a person who signed in through an SSM invite.

    Read from the claims the SSM gate and the auth middleware publish, never a
    header: the gate's ``SsmGuest`` mark, an empty ``app`` claim on a
    dashboard-user session, and an actor whose principal is the ``ssm_invite``
    person for that same invite. App tokens and internal callers never are.
    """
    from kiro_crew.shared_crew.contracts import (
        ACTOR_REQUEST_KEY,
        SSM_GUEST_REQUEST_KEY,
        ActorContext,
        PrincipalKind,
        Provenance,
        SsmGuest,
    )
    from kiro_crew.shared_crew.identity import PROVIDER_SSM
    from kiro_crew.shared_crew.preview import preview_enabled

    getter = getattr(request, "get", None)
    if not callable(getter) or not _dashboard_user_session(getter):
        return False
    guest = getter(SSM_GUEST_REQUEST_KEY)
    if not isinstance(guest, SsmGuest):
        return False
    actor = getter(ACTOR_REQUEST_KEY)
    if not isinstance(actor, ActorContext):
        return False
    principal = actor.principal
    if (
        principal.is_unknown
        or principal.kind is not PrincipalKind.HUMAN
        or principal.provider != PROVIDER_SSM
        or principal.provenance is not Provenance.SSM_INVITE
        or principal.subject != guest.invite_id.strip()
    ):
        return False
    return preview_enabled()


def _tailnet_collaborator(getter: Any) -> bool:
    """A person a Tailscale membership boundary admitted, on their own session."""
    from kiro_crew.shared_crew.collaborators import is_collaborator_actor
    from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, Provenance

    actor = getter(ACTOR_REQUEST_KEY)
    if not is_collaborator_actor(actor):
        return False
    provenance = actor.principal.provenance
    if provenance is Provenance.TAILSCALE_LISTENER:
        return getter("auth_tailnet_direct") is True
    return provenance is Provenance.TAILSCALE_SERVE


def is_shared_crew_teammate(request: Any) -> bool:
    """Whether *request* is a Shared Crew teammate's own dashboard session.

    Never the machine owner, whichever path they came in on: the owner reaching
    the dashboard over a tailnet path carries a ``tailscale_*`` actor too.
    """
    getter = getattr(request, "get", None)
    if not callable(getter) or not _dashboard_user_session(getter):
        return False
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    if is_host_owner_dashboard_request(request):
        return False
    if is_ssm_guest_request(request):
        return True
    from kiro_crew.shared_crew.routes_identity import _relay_teammate

    if _relay_teammate(request):
        return True
    return _tailnet_collaborator(getter)


def teammate_passes_owner_gate(request: Any) -> bool:
    """Whether the owner gate admits *request* as a teammate: any route but the owner-only ones."""
    return not is_owner_only_for_teammates(request) and is_shared_crew_teammate(request)


def may_ask_bot_undo(request: Any) -> bool:
    """Whether *request* is a teammate's delete of a Bot, which a card's Undo may be.

    The card step checks the card, and that this teammate applied it, before it names
    the Bot the card made; :func:`teammate_owns_target` then asks for that name, so a
    delete that is no such Undo is still refused.
    """
    rule = owner_rule_of(request)
    return rule is not None and rule.action == "bot.delete" and is_shared_crew_teammate(request)


def teammate_may_run_plan(plan: Any, op: str, *, own_card: bool) -> bool:
    """Whether a teammate may take every step of a change card's *plan*.

    The steps are read against the owner-only table. One owner-only step is theirs: the
    Undo of a card they applied deletes the Bot that card made. A step on a job is left to the
    job's own handler, which the step reaches as this teammate's request: ``ROUTINES_START``
    matches every job's path and holds for a routine alone. No other row is, one with
    ``held_in`` included.
    """
    for step in plan if isinstance(plan, list) else ():
        path, _, query = str(step.get("path") or "").partition("?")
        rule = owner_rule_for(str(step.get("method") or ""), path, query=dict(parse_qsl(query)))
        if rule is None or rule.action == ROUTINES_START:
            continue
        if not (own_card and op == "undo" and rule.action == "bot.delete"):
            return False
    return True


def principal_id_of(request: Any) -> str:
    """The id of the person *request* was published as, or ``""``."""
    from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, ActorContext

    getter = getattr(request, "get", None)
    actor = getter(ACTOR_REQUEST_KEY) if callable(getter) else None
    if not isinstance(actor, ActorContext) or actor.principal.is_unknown:
        return ""
    return str(actor.principal.id or "")


#: Request attribute: this delete may only take back a source that was never scanned.
REQ_UNSCANNED_SOURCE_ONLY = "teammate_unscanned_source_only"


def source_awaits_first_scan(store: Any, source_id: str) -> bool:
    """Whether knowledge source *source_id* was added and never confirmed, and holds nothing.

    The delete asks again under its own write lock (:data:`REQ_UNSCANNED_SOURCE_ONLY`),
    so a source confirmed after the gate asked is kept.
    """
    row = store.db.execute(
        "SELECT 1 FROM sources s WHERE s.id = ? AND s.sync_status = 'pending_confirmation' "
        "AND NOT EXISTS (SELECT 1 FROM items i WHERE i.source_id = s.id) "
        "AND NOT EXISTS (SELECT 1 FROM source_locations l WHERE l.source_id = s.id)",
        (source_id,),
    ).fetchone()
    return row is not None


async def teammate_owns_target(request: Any) -> bool:
    """Whether *request* is a teammate changing for good only what is their own.

    Three cases pass: a session whose recorded creator is this teammate; the Undo of a
    card this teammate applied that made a Bot, which removes only that Bot (the card
    step checks who applied it, the delete checks the Bot's id); and a knowledge source
    still waiting for its first confirmation, which is how the add dialog's Cancel takes
    it back and which holds nothing yet. Anything unknown, a session with no recorded
    creator included, is the owner's.
    """
    from kiro_crew.dashboard.kiro_relay.limits import remote_route_limit

    rule = owner_rule_of(request)
    if (
        rule is None
        or not is_shared_crew_teammate(request)
        or remote_route_limit(str(getattr(request, "path", "") or "")) is not None
    ):
        return False
    if rule.action == "bot.delete":
        from kiro_crew.dashboard.handlers.undo_identity_guard import (
            REQ_CARD_UNDO_CREWMATE_EXPECT,
        )

        return bool(request.get(REQ_CARD_UNDO_CREWMATE_EXPECT))
    if rule.action == "library.delete":
        if not str(request.path).startswith("/api/knowledge/sources/"):
            return False
        knowledge = getattr(request.app.get("state"), "knowledge_store", None)
        source_id = str(request.match_info.get("id") or "")
        if knowledge is None or not source_id:
            return False
        try:
            unscanned = await asyncio.to_thread(source_awaits_first_scan, knowledge, source_id)
        except Exception:
            logger.debug("no state read for source %s", source_id, exc_info=True)
            return False
        if unscanned:
            request[REQ_UNSCANNED_SOURCE_ONLY] = True
        return unscanned
    if not rule.except_own_session:
        return False
    log = getattr(request.app.get("state"), "conversation_log", None)
    key = str(request.match_info.get("key") or "")
    if log is None or not key:
        return False
    from kiro_crew.shared_crew.contracts import SessionAttribution

    try:
        meta, readable = await asyncio.to_thread(log.get_metadata_status, key)
        if not readable:
            return False
        creator = SessionAttribution.from_metadata(meta).creator
    except Exception:
        logger.debug("no creator read for session %s", key, exc_info=True)
        return False
    return not creator.is_unknown and creator.id == principal_id_of(request)
