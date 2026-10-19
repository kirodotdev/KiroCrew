"""The builtin channel roster — the ONE place that knows every channel.

Adding a builtin channel = add its descriptor to :func:`builtin_channel_descriptors`.
That is the "one required edit" the channel-plugin RFC's seam collapse promises
(plus, for now, an icon and i18n keys on the frontend — measured in PR ③'s
seam audit as irreducible until the frontend registry endpoint lands).

WHY THIS MODULE EXISTS (and why the list is not in ``messaging/registry.py``):
``messaging/`` must never import a channel package — the dependency direction
``<channel> -> messaging`` is pinned in ``messaging/dispatch.py`` and is what
keeps the shared pipeline reusable. But SOMETHING has to import all the
channels to enumerate them. This module is that something: it sits above both
sides and is imported only by hosts (the gateway, dashboard handlers), never
by ``messaging/`` or by any channel package.

Imports are at MODULE scope on purpose: channel modules pull in their vendor
clients, and this module is imported by hosts (``slack/gateway.py``) at
process import time — BEFORE any event loop starts. That keeps every channel's
dependency graph loading at host import time. Lazy in-function imports
here would instead run those dependency graphs synchronously on the live
gateway loop the first time ``_start_channel_transports()`` enumerates the
roster, stalling the dashboard mid-boot. Executor-side callers such as
``_channel_members()`` still import this module lazily on their side, which
stays correct either way.

Signal is the one exception: it is opt-in and needs a separately installed
``signal-cli``, so its modules stay off the boot path entirely
(``no-new-work-on-gateway-boot-path``, clause 5: gate the import of a disabled
subsystem). :func:`_start_signal` imports them only when the registry starts
the channel, which it does only while the channel is enabled, and imports on a
worker thread so that first start does not stall the loop as described above.

Slack's descriptor carries ``start=None``: it is governed like every other
member, but its socket-client lifecycle is host-managed in ``_connect_slack``
(a governance deny must drop the client, not merely skip a start call), and it
deliberately connects AFTER the other channels — same boot order as before.
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from kiro_crew.config.loader import (
    CRED_DISCORD_BOT_TOKEN,
    CRED_FEISHU_APP_ID,
    CRED_FEISHU_APP_SECRET,
    CRED_MICROSOFT_APP_ID,
    CRED_MICROSOFT_APP_PASSWORD,
    CRED_MICROSOFT_APP_TENANT_ID,
    CRED_SLACK_APP_TOKEN,
    CRED_SLACK_BOT_TOKEN,
    CRED_TELEGRAM_BOT_TOKEN,
    CRED_WEBEX_BOT_TOKEN,
    CRED_WECOM_BOT_ID,
    CRED_WECOM_SECRET,
    CRED_WEIXIN_TOKEN,
)
from kiro_crew.discord.gateway import maybe_start_discord, reconnect_discord
from kiro_crew.feishu.gateway import maybe_start_feishu
from kiro_crew.imessage.gateway import maybe_start_imessage
from kiro_crew.messaging.registry import ChannelDescriptor
from kiro_crew.teams.gateway import maybe_start_teams
from kiro_crew.telegram.gateway import maybe_start_telegram
from kiro_crew.webex.gateway import maybe_start_webex
from kiro_crew.wecom.gateway import maybe_start_wecom
from kiro_crew.weixin.gateway import maybe_start_weixin
from kiro_crew.whatsapp.gateway import maybe_start_whatsapp

#: The module :func:`_start_signal` loads on first start.
_SIGNAL_GATEWAY_MODULE = "kiro_crew.signal_cli.gateway"


async def _start_signal(orch: Any) -> Any:
    """Signal's start factory: import the channel, then run ``maybe_start_signal``.

    The registry calls a factory only for an enabled, permitted channel, so a
    gateway with Signal off never loads ``kiro_crew.signal_cli``'s runtime.

    The import is an await ahead of the dispatcher's watcher subscription, so
    the registry's ``before_start`` adoption is not the last read before it: a
    write landing during the import (an allow-list revocation) reaches no Signal
    applier, and the deferred restart applier re-runs only for boot keys. The
    section is adopted again here, synchronously, after the import, and
    ``maybe_start_signal`` builds the dispatcher before its own first await.
    """
    module = await asyncio.to_thread(importlib.import_module, _SIGNAL_GATEWAY_MODULE)
    # Signal's hoist reads no credential: signal-cli keeps its own key store.
    orch._adopt_channel_section_from_watcher(_signal_descriptor(), {})
    return await module.maybe_start_signal(orch)


def _signal_descriptor() -> ChannelDescriptor:
    return next(d for d in builtin_channel_descriptors() if d.channel_type == "signal")


@lru_cache(maxsize=1)
def builtin_channel_descriptors() -> tuple[ChannelDescriptor, ...]:
    """Every builtin channel, in governance-membership order."""
    return (
        ChannelDescriptor(
            channel_type="slack",
            start=None,
            credentials=(CRED_SLACK_APP_TOKEN, CRED_SLACK_BOT_TOKEN),
        ),
        ChannelDescriptor(
            channel_type="wecom",
            start=maybe_start_wecom,
            boot_keys=frozenset({"enabled", "ws_url"}),
            credentials=(CRED_WECOM_BOT_ID, CRED_WECOM_SECRET),
        ),
        ChannelDescriptor(
            channel_type="telegram",
            start=maybe_start_telegram,
            # `accounts` is inert but is a STOP condition for the channel, so a change
            # to it changes whether the bot runs at all.
            boot_keys=frozenset({"enabled", "bot_token", "accounts"}),
            credentials=(CRED_TELEGRAM_BOT_TOKEN,),
            credential_fallbacks=((CRED_TELEGRAM_BOT_TOKEN, "bot_token"),),
        ),
        ChannelDescriptor(
            channel_type="discord",
            start=maybe_start_discord,
            boot_keys=frozenset({"enabled", "bot_token"}),
            credentials=(CRED_DISCORD_BOT_TOKEN,),
            credential_fallbacks=((CRED_DISCORD_BOT_TOKEN, "bot_token"),),
            # A new .env token, and an allow-list change that moves the bot
            # between DM-only and server-thread intents, re-IDENTIFY the live
            # client instead of restarting the channel.
            reconnect=reconnect_discord,
            reconnect_keys=frozenset({"allowed_thread_ids", "allowed_channel_ids"}),
        ),
        ChannelDescriptor(
            channel_type="webex",
            start=maybe_start_webex,
            boot_keys=frozenset({"enabled", "bot_token", "wdm_base"}),
            credentials=(CRED_WEBEX_BOT_TOKEN,),
            credential_fallbacks=((CRED_WEBEX_BOT_TOKEN, "bot_token"),),
        ),
        ChannelDescriptor(
            channel_type="teams",
            start=maybe_start_teams,
            boot_keys=frozenset({"enabled", "app_id", "app_password", "tenant_id"}),
            credentials=(CRED_MICROSOFT_APP_ID, CRED_MICROSOFT_APP_PASSWORD),
            # The tenant is restart-relevant but NOT required: a live TeamsClient
            # authenticates against a fixed tenant and cannot adopt a corrected
            # one, so a tenant-only .env edit (MICROSOFT_APP_TENANT_ID) must
            # restart the channel -- but leaving it unset is the supported
            # multi-tenant mode, so it must not read as a missing credential.
            restart_credentials=(CRED_MICROSOFT_APP_TENANT_ID,),
            # app_password is env-only by design: the loader hardcodes "" so the
            # Azure Bot secret stays out of a file the agent can read. Only the id
            # has a fallback.
            credential_fallbacks=((CRED_MICROSOFT_APP_ID, "app_id"),),
        ),
        ChannelDescriptor(
            channel_type="weixin",
            start=maybe_start_weixin,
            boot_keys=frozenset({"enabled", "token", "account_id", "base_url"}),
            credentials=(CRED_WEIXIN_TOKEN,),
            credential_fallbacks=((CRED_WEIXIN_TOKEN, "token"),),
            # weixin/gateway.py refuses to start on either half missing, so a
            # readiness answer that checked only the token would report a channel
            # as ready that the gateway then silently skips.
            required_config=("account_id",),
        ),
        # iMessage needs no credential: the transport IS the operator's own
        # Messages.app, so there is nothing to store, and an empty tuple reads as
        # "nothing missing".
        ChannelDescriptor(
            channel_type="imessage",
            start=maybe_start_imessage,
            # db_path and service are handed to the Messages.app bridge when it
            # opens, so a new value needs the bridge reopened.
            boot_keys=frozenset({"enabled", "db_path", "service"}),
        ),
        # Signal needs no credential either: signal-cli keeps its own key store
        # under its data dir, registered or linked out of band. The account
        # number IS required -- the gateway cannot launch signal-cli without it.
        ChannelDescriptor(
            channel_type="signal",
            start=_start_signal,
            # The account is handed to signal-cli on its argv, so a new value
            # needs the daemon respawned.
            boot_keys=frozenset({"enabled", "account"}),
            required_config=("account",),
        ),
        # WhatsApp needs no credential either: it pairs by QR and keeps its own
        # session store, so `whatsapp.enabled` is the whole gate.
        ChannelDescriptor(
            channel_type="whatsapp",
            start=maybe_start_whatsapp,
            # db_path is documented read-only (the pairing store must stay where the
            # sensitive-path guard expects it), so `enabled` is the only key that
            # changes the connection.
            boot_keys=frozenset({"enabled"}),
        ),
        ChannelDescriptor(
            channel_type="feishu",
            start=maybe_start_feishu,
            boot_keys=frozenset({"enabled"}),
            # BOTH, because `_feishu_enabled` requires both: the gateway skips the
            # channel when either is missing, so declaring one would let readiness
            # report "credentials present" for a channel that then silently does not
            # start -- the exact failure this descriptor's data exists to prevent.
            credentials=(CRED_FEISHU_APP_ID, CRED_FEISHU_APP_SECRET),
        ),
    )


@dataclass(frozen=True)
class ChannelReadiness:
    """One channel's answer to "would this start, and if not, why not".

    Derived from data on the descriptor rather than a per-channel branch, so a
    diagnostic covers every channel — including the next one — from one loop.
    """

    channel_type: str
    enabled: bool
    missing_credentials: tuple[str, ...]
    #: Non-secret config the channel also needs to start. Reported separately from
    #: the credentials so the operator is sent to config.json rather than to their
    #: credential store.
    missing_config: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        """Enabled with every credential AND every required config value present.

        Says nothing about CONNECTED — a live handshake is the gateway's answer, not
        a config read's.
        """
        return self.enabled and not self.missing_credentials and not self.missing_config


def _config_credential(section: object, attr: str | None) -> bool:
    """Whether *section* carries a non-empty value for *attr*.

    The credential's other legal home. ``TELEGRAM_BOT_TOKEN`` in the environment is
    the recommended one, but ``telegram.bot_token`` in ``config.json`` starts the
    channel just as well — so a readiness check that consults only the environment
    reports a missing credential for a bot that is running, which is worse than not
    reporting at all: the operator goes looking for a problem that is not there.
    """
    if section is None or not attr:
        return False
    return bool(str(getattr(section, attr, "") or "").strip())


def channel_readiness(cfg: object, creds: Mapping[str, str]) -> tuple[ChannelReadiness, ...]:
    """Every builtin channel's readiness, in roster order.

    ``cfg`` is a :class:`~kiro_crew.config.loader.KiroCrewConfig`; each channel's
    section is looked up by its own ``channel_type``, which the contract tests pin
    as the single identity used for the config section too. A channel with no
    section reads as disabled rather than raising, so a config predating a channel
    degrades instead of breaking the diagnostic that reports it.

    Slack is the one channel whose ``enabled`` is implied by its credentials: it
    has no ``slack.enabled`` flag, because configuring the tokens IS the opt-in.
    """
    out: list[ChannelReadiness] = []
    for descriptor in builtin_channel_descriptors():
        section = getattr(cfg, descriptor.channel_type, None)
        fallbacks = dict(descriptor.credential_fallbacks)
        missing = tuple(
            key
            for key in descriptor.credentials
            if not creds.get(key) and not _config_credential(section, fallbacks.get(key))
        )
        # The fallback when a section carries no ``enabled`` field: credentials
        # present IS the opt-in. Slack is the channel that works this way, and it
        # must hold whether the section is absent or merely field-less — reading an
        # absent section as a hard "disabled" would report a fully configured Slack
        # as off.
        implied = bool(descriptor.credentials) and not missing
        enabled = implied if section is None else bool(getattr(section, "enabled", implied))
        missing_config = tuple(
            attr for attr in descriptor.required_config if not _config_credential(section, attr)
        )
        out.append(ChannelReadiness(descriptor.channel_type, enabled, missing, missing_config))
    return tuple(out)
