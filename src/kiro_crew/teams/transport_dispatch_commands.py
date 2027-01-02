"""The handlers of ``/yolo`` and ``/dashboard``, which answer without a turn.

Each function is a ``TeamsDispatcher`` method: the class in
:mod:`kiro_crew.teams.transport_dispatch` binds it by name, so it reads the dispatcher's
own state on the instance, and a patch of the method on the class or on an instance
reaches every caller. Their dispatch stays in ``handle_message``'s routing.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from kiro_crew.messaging.commands import (
    YOLO_PHRASING_MARKDOWN,
    format_ttl,
    parse_dashboard_ttl,
    run_yolo_command,
)
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.teams.client import TeamsInbound
    from kiro_crew.teams.transport_dispatch import TeamsDispatcher

#: The dispatcher's one logger, named for the module operators filter on.
logger = logging.getLogger("kiro_crew.teams.transport_dispatch")


# ── /yolo (this conversation's auto-approve grant) ─────────────────────


async def _handle_yolo(self: TeamsDispatcher, inbound: "TeamsInbound", arg: str) -> None:
    """Report or change the process-wide auto-approve grant.

    The SAME grant the dashboard toggle drives, through the shared
    ``run_yolo_command`` -- exactly like Telegram, Webex, WeCom, iLink and
    iMessage. Teams keeps NO grant of its own, deliberately: a channel-local
    trusted-session store would be a second grant with its own lifetime, its own
    audit trail and its own way to disagree with the dashboard about whether
    auto-approve is on, and "is YOLO on?" must have one answer.

    The card's "Trust session" button arms this same grant, so the button and the
    command cannot diverge either.

    It does not weaken the PreToolUse gate: the sensitive-path keystone, the
    governance ceiling and the deny-list all run ahead of the auto-approve ladder
    in ``TurnDriver``, so a hard DENY still wins. Expiry, renewal and the SEL row
    all belong to the shared helper.
    """
    identity = self._identity(inbound)
    from kiro_crew.dashboard.chat_yolo import chat_app_refusal

    reply = await run_yolo_command(
        arg,
        source="teams",
        caller=identity or "unknown",
        caller_is_owner=self._is_owner(inbound),
        phrasing=YOLO_PHRASING_MARKDOWN,
        settings_refusal=chat_app_refusal,
    )
    await self._reply(inbound, reply)


# ── /dashboard (presigned login link) ──────────────────────────────────


async def _handle_dashboard(self: TeamsDispatcher, inbound: "TeamsInbound", arg: str) -> None:
    """Mint and send a presigned dashboard login link.

    Teams is personal-scope only, so unlike Telegram there is no group case to
    refuse: every authorized conversation here is already a 1:1 with an
    allow-listed user. The link is still a CREDENTIAL, so issuance is audited
    either way.

    ``generate_token`` is called directly rather than through a shell, and the
    TTL parse comes from the shared helper so ``/dashboard 2h`` and Telegram's
    ``/kirocrew dashboard 2h`` cannot disagree about durations.
    """
    # Imported here, not at module scope: `messaging` must not import
    # `dashboard`, and this keeps the dashboard token module off the Teams
    # import path until a user actually asks for a link.
    from kiro_crew.dashboard.token_auth import (
        MAX_SESSION_TTL_SECS,
        generate_token,
        owner_mint_extra,
        parse_duration,
    )
    from kiro_crew.dashboard.urls import (
        dashboard_origin,
        login_link_host,
        parse_dashboard_url,
    )

    identity = self._identity(inbound)
    ttl_secs = min(parse_dashboard_ttl(arg, parse_duration=parse_duration), MAX_SESSION_TTL_SECS)
    try:
        # The owner's own link carries the owner's dashboard session, as the
        # owner's Slack link does: the sender must be the identity the owner
        # named as theirs (``teams.owner_id``, the KIROCREW_OWNER_ID of this
        # channel), read live so a removed owner stops at once, and compared
        # case-insensitively as the allow-list is, against both forms the
        # activity attests (email and AAD object id): the allow-list may have
        # admitted the sender on the other one. Being the only allow-listed
        # identity is NOT that proof. The subject is the one the dashboard's
        # owner gate admits (its owner id, else ``local-app``), so the link
        # needs the dashboard attached. Every other link stays under the
        # sender's own identity, which the owner's chat refuses.
        owner_id = self._live_cfg().teams.owner_id
        owner = owner_id.strip().lower() if isinstance(owner_id, str) else ""
        attested = {f.lower() for f in (inbound.user_email, inbound.aad_object_id) if f}
        state = getattr(self, "dashboard_state", None)
        if state is not None and owner and owner in attested:
            from kiro_crew.shared_crew.owner import DEFAULT_OWNER_SUBJECT

            subject = str(getattr(state, "owner_id", "") or "") or DEFAULT_OWNER_SUBJECT
            token = generate_token(subject, ttl_seconds=ttl_secs, extra=owner_mint_extra())
        else:
            token = generate_token(identity or "teams", ttl_seconds=ttl_secs)
        origin = dashboard_origin(self.cfg.dashboard.url)
        if not origin:
            # No configured dashboard.url: fall back to the local port, which
            # parse_dashboard_url resolves with the KIROCREW_PORT override.
            _, port = parse_dashboard_url(self.cfg.dashboard.url)
            origin = f"http://{login_link_host('localhost', port)}:{port}"
        sel().log_api_access(
            caller=identity or "unknown",
            operation="teams.dashboard_token",
            outcome="ok",
            source="teams",
            resources=f"ttl={ttl_secs}",
        )
        await self._reply(
            inbound,
            f"🔗 Dashboard link (valid {format_ttl(ttl_secs)}):\n{origin}/?token={token}",
        )
    except Exception as exc:
        logger.warning("Teams /dashboard: token generation failed", exc_info=True)
        try:
            sel().log_api_access(
                caller=identity or "unknown",
                operation="teams.dashboard_token",
                outcome="error",
                source="teams",
                resources=f"ttl={ttl_secs}",
            )
        except Exception:
            # The audit trail must never turn a user-facing failure reply into
            # a crash; the warning above already captured the cause.
            pass
        await self._reply(inbound, f"⚠️ Could not generate a dashboard link: {exc}")
