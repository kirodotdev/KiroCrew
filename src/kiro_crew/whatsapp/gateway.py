"""WhatsApp channel startup, wired into the gateway boot."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew.config.paths import data_home
from kiro_crew.messaging.dispatch import warn_if_toolless_turns_unservable
from kiro_crew.messaging.driver import APPROVAL_AUTO, APPROVAL_INTERACTIVE
from kiro_crew.messaging.spool_notice_after_connect import NoticeAfterConnect
from kiro_crew.whatsapp.client import (
    FAILED_STATES,
    STATE_CONNECTED,
    STATE_STOPPED,
    WhatsAppClient,
    default_db_path,
    neonize_available,
)
from kiro_crew.whatsapp.jids import normalize_jid
from kiro_crew.whatsapp.transport import DM_POLICY_ALLOWLIST, DM_POLICY_OPEN, WhatsAppTransport
from kiro_crew.whatsapp.transport_dispatch import WhatsAppDispatcher

if TYPE_CHECKING:
    from kiro_crew.slack.gateway import GatewayOrchestrator

logger = logging.getLogger(__name__)


def _warn_if_non_operator_turns_unservable(cfg) -> None:
    """Name, at startup, the configurations that silently answer no non-operator.

    Two of them. A configured group with an empty allowlist (its own
    ``allowed_wa_ids`` when the entry has one, else the global list) admits only
    the linked account, so every other member is dropped without a reply. The
    other, non-operators admitted on a backend that cannot run a tool-less turn,
    is the shared :func:`warn_if_toolless_turns_unservable`; this only supplies
    the WhatsApp admission facts.

    A non-operator's turn runs tool-less, and only a backend whose routing mounts
    the agent spec can make a turn tool-less
    (``dispatch.toolless_turns_supported``). On any other backend such a turn is
    refused with a one-line note. An operator
    who admits non-operators (a configured group, or a DM policy wider than
    ``self``) on such a backend would otherwise learn that only from the SEL.
    """
    wa = cfg.whatsapp
    # Only a group whose mode can respond admits anyone; ``off`` is configured
    # but muted, so it neither answers members nor warrants a warning.
    live_groups = [
        g
        for g in (wa.groups or [])
        if isinstance(g, dict)
        and str(g.get("mode", "mention") or "mention").strip().lower() != "off"
    ]
    allowlist = [w for w in (wa.allowed_wa_ids or []) if str(w).strip()]

    def _group_allowlist(group: dict) -> list:
        # A group's own list replaces the global one, exactly as the transport
        # reads it; a present value that is not a list admits nobody.
        if "allowed_wa_ids" not in group:
            return allowlist
        own = group["allowed_wa_ids"]
        return [w for w in own if str(w).strip()] if isinstance(own, list) else []

    unanswered_groups = [g for g in live_groups if not _group_allowlist(g)]
    # Normalized the way the transport reads it; a value outside the known
    # policies denies everyone there (fail closed), so it admits nobody.
    policy = str(wa.dm_policy or "").strip().lower()
    if unanswered_groups:
        # A configured group with nobody allowlisted answers only the operator;
        # every other member is dropped silently. Said once here, since the
        # members see nothing and the operator otherwise learns it from the SEL.
        logger.warning(
            "whatsapp: %d group(s) configured with an empty allowlist (the group's own "
            "allowed_wa_ids, else the global allowed_wa_ids): only the linked account "
            "can make the agent reply there; other members are dropped. Add their "
            "numbers to the group's allowed_wa_ids, or to the global allowed_wa_ids "
            "for a group without its own list, to admit them.",
            len(unanswered_groups),
        )
    admits_others = (
        len(unanswered_groups) < len(live_groups)
        or policy == DM_POLICY_OPEN
        or (policy == DM_POLICY_ALLOWLIST and bool(allowlist))
    )
    backend = getattr(cfg.agent, "acp_backend", "")
    warn_if_toolless_turns_unservable(
        "whatsapp",
        admits_non_operators=admits_others,
        backend=backend if isinstance(backend, str) else "",
        admission=f"groups={len(live_groups)}, dm_policy={policy}, allowed={len(allowlist)}",
    )


def _resolve_approval_mode(orch: "GatewayOrchestrator") -> str:
    if getattr(orch, "_approval_mode", None) == "yolo":
        return APPROVAL_AUTO
    mode = getattr(orch, "_approval_mode", None) or orch._cfg.agent.approval_mode
    return APPROVAL_AUTO if mode == APPROVAL_AUTO else APPROVAL_INTERACTIVE


def _configured_group_jids(groups: object) -> list[str]:
    """The non-empty ``jid`` of each group entry, keyed exactly as the gate keys it.

    ``GroupGate`` indexes its entries through :func:`normalize_jid`, so this reads
    the same value the same way. Both sides MUST normalize: a bare ``.strip()`` here
    would compare the operator's raw text against membership answers that ARE
    normalized, so a group the gate silently drops would look configured and be
    joined from here. This has to keep matching the gate or the diagnostic starts
    lying in the other direction.
    """
    if not isinstance(groups, list):
        return []
    out: list[str] = []
    for entry in groups:
        if not isinstance(entry, dict):
            continue
        jid = normalize_jid(str(entry.get("jid", "")))
        if jid:
            out.append(jid)
    return out


async def _check_configured_groups(client: "WhatsAppClient", groups: object) -> None:
    """Warn once about configured group JIDs the linked account is not a member of.

    A group entry whose JID the account cannot resolve is INVISIBLE rather than
    broken: the gate drops every message from a JID it does not hold, so a
    mistyped entry and a group nobody has written in look identical from the
    operator's chair, and the only lever they have is a JID no surface shows them.

    Runs off the CONNECTED transition and never on the start path, because
    ``client.connect()`` returns once the attempt is merely underway: a check taken
    there finds no joined groups yet and would name every configured one.
    """
    configured = _configured_group_jids(groups)
    if not configured:
        return
    try:
        joined = await client.list_groups()
    except Exception:  # noqa: BLE001 (a diagnostic must never raise out of a task)
        logger.warning("whatsapp: group membership check failed", exc_info=True)
        return
    if not joined:
        # ``list_groups()`` answers ``[]`` both for "this account is in no groups"
        # and for a swallowed ``get_joined_groups`` failure, so an empty answer
        # cannot tell a stale JID from a probe that never ran. Naming every
        # configured group on a transient API failure is what teaches an operator
        # to ignore the warning, so silence is the trustworthy branch.
        logger.debug("whatsapp: group membership check skipped, no joined groups reported")
        return
    present = {str(g.get("jid", "")).strip() for g in joined if isinstance(g, dict)}
    missing = [jid for jid in configured if jid not in present]
    if not missing:
        return
    # ONE aggregated line: a warning per group buries the rest of the channel's
    # startup log and reads as several unrelated faults instead of one stale list.
    logger.warning(
        "whatsapp: %d of %d configured group(s) are not groups this account is in, "
        "so messages there are ignored: %s. Re-pick them in Settings > Messaging Channels.",
        len(missing),
        len(configured),
        ", ".join(missing),
    )


async def maybe_start_whatsapp(orch: "GatewayOrchestrator") -> "WhatsAppClient | None":
    """Start the WhatsApp channel if enabled; else no-op."""
    if not getattr(orch, "_whatsapp_enabled", False):
        return None
    state = orch.dashboard_state
    if not neonize_available():
        from kiro_crew.whatsapp.client import MISSING_EXTRA_HINT, MISSING_EXTRA_STATUS

        logger.warning("whatsapp: %s", MISSING_EXTRA_HINT)
        if state is not None:
            state.whatsapp_connected = False
            state.whatsapp_connect_failed = True
            state.whatsapp_connect_error = MISSING_EXTRA_STATUS[:120]
        return None

    try:
        assert orch.sessions is not None and orch.ctx_builder is not None
        cfg = orch._cfg.whatsapp
        # ALWAYS the default path. The store holds whatsmeow's device keys, which
        # are the whole credential: anything that reads them can act as the
        # operator on WhatsApp. Its protection is a PATH match on the sensitive
        # keystone (`whatsapp` under the data home), so an operator-supplied
        # location silently moves the credential outside the one thing stopping a
        # prompt-injected agent from reading it. A relocation option is not worth
        # a credential whose protection depends on where it happens to sit.
        client = WhatsAppClient(str(default_db_path(data_home())))
        dispatcher = WhatsAppDispatcher(
            orch._cfg,
            orch.sessions,
            orch.ctx_builder,
            approval_mode=_resolve_approval_mode(orch),
        )
        dispatcher.client = client
        dispatcher.conv_log = getattr(orch, "conv_log", None)
        transport = WhatsAppTransport(
            client,
            dispatcher.handle_message,
            dm_policy=cfg.dm_policy,
            allowed_wa_ids=list(cfg.allowed_wa_ids),
            groups=list(cfg.groups),
        )
        dispatcher.transport = transport
        _warn_if_non_operator_turns_unservable(orch._cfg)

        loop = asyncio.get_running_loop()
        checked_groups = False
        # Strong references to the in-flight check: the loop keeps only a weak one,
        # so a task nobody awaits can be collected mid-flight.
        pending: set[asyncio.Task] = set()

        def _start_group_check() -> None:
            task = loop.create_task(
                _check_configured_groups(client, cfg.groups),
                name="whatsapp-group-check",
            )
            pending.add(task)
            task.add_done_callback(pending.discard)

        # connect() only starts connecting, so the boot pass can run before this
        # client is up; this owes the client one more pass once it is.
        notice_after_connect = NoticeAfterConnect(orch)

        # ONE observer for both jobs. ``on_state_change`` is a single slot, so a
        # second assignment would silently drop whichever was installed first.
        def _on_state(new_state: str, detail: str) -> None:
            nonlocal checked_groups
            if state is not None:
                state.whatsapp_connected = new_state == STATE_CONNECTED
                # The structured verdict the settings panel reads; the error
                # text below is the human detail only. A never-paired device
                # that failed stays `unpaired`, so the client flags that one.
                state.whatsapp_connect_failed = new_state in FAILED_STATES or client.connect_failed
                state.whatsapp_connect_error = (
                    ""
                    if new_state in (STATE_CONNECTED, STATE_STOPPED)
                    else f"{new_state}: {detail}"[:120]
                )
            try:
                loop.call_soon_threadsafe(
                    notice_after_connect.connected
                    if new_state == STATE_CONNECTED
                    else notice_after_connect.disconnected
                )
            except RuntimeError:
                logger.debug("whatsapp: spool notice state not recorded, loop closed")
            if new_state != STATE_CONNECTED or checked_groups:
                return
            checked_groups = True
            # Scheduled rather than awaited, so the round trip lands after the
            # remaining channels have started instead of inside the sequence that
            # starts them. ``call_soon_threadsafe`` because the neonize event that
            # drives this transition need not arrive on the gateway's own thread.
            try:
                loop.call_soon_threadsafe(_start_group_check)
            except RuntimeError:
                # The loop is gone (shutdown raced the transition). This is a
                # diagnostic, so losing it must never surface as an error.
                logger.debug("whatsapp: group membership check not scheduled, loop closed")

        client.on_state_change = _on_state
        if state is not None:
            state.register_channel_transport(transport)
        await transport.connect()
        logger.info("WhatsApp channel started (state=%s).", client.state)
        return client
    except Exception as exc:
        logger.exception("Failed to start WhatsApp channel; continuing without it.")
        if state is not None:
            state.whatsapp_connected = False
            state.whatsapp_connect_failed = True
            state.whatsapp_connect_error = str(exc)[:120]
        return None
