"""Channel rows of ``kirocrew doctor``: Slack, Discord, WhatsApp, and every other one.

No token value is ever printed, in whole or in part.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew import cli_doctor
from kiro_crew.doctor_checks import render

if TYPE_CHECKING:
    from kiro_crew.config import KiroCrewConfig

# Display names for the packages behind the shared channel -> SDK table in
# ``dashboard/handlers/messaging.py`` (``_CHANNEL_SDK_EXTRA``), which this file
# reads rather than copies. Names only: which module to probe and which extra
# installs it stay in that one table.
_SDK_PACKAGE_NAMES: dict[str, str] = {"teams": "PyJWT", "feishu": "lark-oapi"}

# The config field each roster channel admits senders from. Empty, the gateway
# starts the channel and rejects every message (fail closed), and the channel's
# ``GET /api/<channel>/config`` answers ``configured: false``, so Settings shows
# it as needing setup. Discord's section reports the same state for Discord.
_SENDER_ALLOW_LISTS: dict[str, str] = {
    "telegram": "allowed_user_ids",
    "teams": "allowed_emails",
    "webex": "allowed_emails",
    "feishu": "allowed_open_ids",
    "imessage": "allowed_handles",
}


def _sender_allow_list_empty(cfg: object, channel: str) -> bool:
    """Whether *channel*'s sender allow-list is a list with nothing on it.

    Only a list counts, as the loader builds it: a value of any other shape is
    left to the gateway's own warning rather than read as empty here.
    """
    attr = _SENDER_ALLOW_LISTS.get(channel)
    if attr is None:
        return False
    value = getattr(getattr(cfg, channel, None), attr, None)
    return isinstance(value, (list, tuple)) and not value


def _print_sdk_fix(command: str) -> None:
    """Say how to add a channel's missing SDK, given its install *command*.

    Same rule as the faiss row in ``features.py``: *command* names THIS
    interpreter and is empty wherever it cannot run. A bare ``pip`` lands in
    whatever Python owns that name, which on the desktop app is never the
    bundled one the gateway imports from, so the next doctor run would print the
    same advice.
    """
    if command:
        print(f"               Fix: {command}")
    else:
        print("               This install's Python cannot add packages with pip;")
        print("               see Settings > Messaging Channels")


def _discord_live_state(port: int | None) -> dict[str, object] | None:
    """Read the gateway's live Discord state, or ``None`` when unreachable.

    ``GET /api/discord/config`` takes a dashboard token and is owner-gated, so
    the read goes through ``cli_server._owner_get`` like doctor's relay-keys
    row: a one-minute owner token minted with the local secret, over the
    peer-proven loopback transport. Only the two liveness fields are kept: the
    same payload carries a masked token preview, which has no business in a
    report an operator pastes into an issue. Unreachable covers every reason
    (gateway down, a refused read, a stale port) because none of them is a
    Discord fault, so all of them read the same to the reader.
    """
    if not port:
        return None
    # In-function: a family binds no project module at module scope (the facade rule).
    from kiro_crew.cli_server import _owner_get

    data = _owner_get(port, "discord/config", operation="doctor_discord_read")
    if not isinstance(data, dict):
        return None
    return {key: data[key] for key in ("connected", "connect_error") if key in data}


def _discord_msg_content_line(
    grants: cli_doctor.intent_probe.IntentGrants, *, needs_content: bool, issues: list[str]
) -> None:
    """Report the Message Content intent against what this install needs.

    Severity is decided by the allow-lists, not by the grant alone: Discord
    delivers DM content without the privileged intent, so a DM-only install
    with the intent off is correct, while a thread or channel allow-list with
    the intent off is a channel that silently reads nothing.
    """
    state = grants.message_content
    if not needs_content:
        detail = (
            "on, and unused by a DM-only install"
            if state in cli_doctor.intent_probe.GRANTED_STATES
            else "not needed (DMs deliver content without it)"
        )
        print(f"  msg content: ⏭  {detail}")
    elif state in cli_doctor.intent_probe.GRANTED_STATES:
        limited = state == cli_doctor.intent_probe.INTENT_LIMITED
        extra = " (capped at 100 servers until the app is verified)" if limited else ""
        print(f"  msg content: ✅ granted{extra}")
    elif state == cli_doctor.intent_probe.INTENT_DISABLED:
        print("  msg content: ❌ OFF, so thread and channel messages arrive empty")
        print(f"{render._INDENT}and Discord can close the connection with code 4014.")
        print(f"{render._INDENT}Fix: Developer Portal → Bot → Message Content Intent,")
        print(f"{render._INDENT}then `kirocrew restart`.")
        issues.append("discord: Message Content Intent off with threads allow-listed")
    else:
        print(f"  msg content: ⚠️  cannot verify ({grants.error or 'no answer'})")
        print(f"{render._INDENT}If thread messages arrive empty, enable Message Content")
        print(f"{render._INDENT}Intent in the Developer Portal → Bot.")


def _discord_unused_intent_line(label: str, name: str, state: str) -> None:
    """Flag a privileged intent nothing in Kiro Crew reads, if it is granted.

    Silent when the intent is off (the wanted state) or unknown (the probe
    already reported that once), so this line only ever appears when there is
    something to turn off.
    """
    if state in cli_doctor.intent_probe.GRANTED_STATES:
        print(f"  {label + ':':<13}⚠️  {name} Intent is on but unused")
        print(f"{render._INDENT}Turn it off in the Developer Portal → Bot: nothing in Kiro")
        print(f"{render._INDENT}Crew reads it, and it widens what Discord sends this bot.")


def _discord_install_line(application_id: str, *, dm_only: bool) -> None:
    """Print the install URL matching this configuration, when it can be built.

    Discord has no app manifest to publish, so the authorize URL IS the install
    surface. The app id comes from the live probe; without it (no token, or
    offline) the doc keeps the fallback, since a URL with a placeholder id is
    not something an operator can click.
    """
    shape = "DM-only" if dm_only else "thread-capable"
    try:
        url = cli_doctor.install_url.build_install_url(application_id, dm_only=dm_only)
    except ValueError:
        print(f"  install URL: ⏭  needs the app id: the {shape} template is")
        print(f"{render._INDENT}in the Discord Integration doc")
        return
    print(f"  install URL: {url}")
    print(f"{render._INDENT}({shape}: re-run it to update scopes or permissions)")


#: Printed in place of a credential verdict when the credentials file could not be
#: read: the value may be in that file, so its absence from *creds* proves nothing.
_CREDS_UNKNOWN = "⏭  unknown — credentials not readable from this shell"


def _doctor_discord(
    cfg: KiroCrewConfig,
    creds: dict[str, str],
    port: int | None,
    issues: list[str],
    *,
    creds_unreadable: bool = False,
) -> None:
    """Report the Discord channel: config, grants, and the live connection.

    Ordered the way a Discord install fails: the channel must be enabled, then
    hold a token, then allow SOMEONE (an empty user allow-list is a fail-closed
    transport that denies every message, and is the most common way a
    fully-configured install stays mute), then hold the privileged intent its
    allow-lists imply, and only then be connected. Every branch names the
    action that fixes it, because the reader of this section is someone whose
    bot is not answering.
    """
    print("\nDiscord Integration")
    dc = cfg.discord
    if not dc.enabled:
        print("  status:      ⏭  not enabled (optional)")
        print("  setup:       enable it in the dashboard under")
        print(f"{render._INDENT}Settings → Messaging Channels → Discord, or set")
        print(f"{render._INDENT}discord.enabled in config.json and DISCORD_BOT_TOKEN in")
        print(f"{render._INDENT}{cli_doctor.env_path()}, then `kirocrew restart`")
        return

    print("  status:      ✅ enabled")
    # Same resolution order the gateway uses, so doctor and the running channel
    # can never disagree about whether a token exists. The value itself is
    # never printed, in whole or in part.
    token = creds.get(cli_doctor.CRED_DISCORD_BOT_TOKEN, "") or dc.bot_token
    if token:
        print("  token:       ✅ present")
    elif creds_unreadable:
        print(f"  token:       {_CREDS_UNKNOWN}")
    else:
        print("  token:       ❌ missing, so the channel never starts")
        print(f"{render._INDENT}Fix: paste the bot token in")
        print(f"{render._INDENT}Settings → Messaging Channels → Discord, or add")
        print(
            f"{render._INDENT}DISCORD_BOT_TOKEN=<token> to {cli_doctor.env_path()}, then `kirocrew restart`"
        )
        issues.append("discord: enabled without a bot token")

    users = [str(u) for u in dc.allowed_user_ids]
    threads = [str(t) for t in dc.allowed_thread_ids]
    channels = [str(c) for c in dc.allowed_channel_ids]
    if users:
        print(f"  users:       ✅ {len(users)} allow-listed")
    else:
        print("  users:       ❌ allow-list empty, so EVERY message is denied")
        print(f"{render._INDENT}Fix: add your numeric user ID under")
        print(f"{render._INDENT}Settings → Messaging Channels → Discord")
        print(f"{render._INDENT}(Discord → Settings → Advanced → Developer Mode, then")
        print(f"{render._INDENT}right-click your name → Copy User ID), then `kirocrew restart`")
        issues.append("discord: empty user allow-list denies every message")

    # A server allow-list of either kind is what makes the privileged intent
    # mandatory, so the line that reports the allow-lists names that link: the
    # operator who just added a thread ID is the one who has to go and grant it.
    needs_content = bool(threads or channels)
    if needs_content:
        print(
            f"  servers:     ✅ {len(threads)} thread(s), {len(channels)} channel(s)"
            " (Message Content required)"
        )
    else:
        print("  servers:     ⏹ none, DMs only (add thread or channel IDs to use one)")

    grants = cli_doctor._discord_intent_grants(token)
    _discord_msg_content_line(grants, needs_content=needs_content, issues=issues)
    _discord_unused_intent_line("members", "Server Members", grants.server_members)
    _discord_unused_intent_line("presence", "Presence", grants.presence)

    live = _discord_live_state(port)
    if live is None:
        print("  connection:  ⏹ live state unavailable (gateway not running, or it")
        print(f"{render._INDENT}refused doctor's owner read)")
    elif live.get("connected"):
        print("  connection:  ✅ connected to Discord's Gateway")
    elif str(live.get("connect_error", "")):
        # Foreign text on the way to a terminal: shown escaped, so a control
        # sequence in a close reason cannot rewrite the lines around it.
        reason = render._safe_display(str(live.get("connect_error", ""))[:120])
        print(f"  connection:  ❌ not connected: {reason}")
        print(f"{render._INDENT}Fix: 4014 = enable Message Content Intent (or clear the")
        print(f"{render._INDENT}thread and channel allow-lists); 4004 = reset the bot")
        print(f"{render._INDENT}token. Then `kirocrew restart`.")
        issues.append("discord: channel not connected")
    else:
        print("  connection:  ⚠️  not connected, and no reason was recorded")
        print(f"{render._INDENT}Discord settings are read at startup: run `kirocrew")
        print(f"{render._INDENT}restart` after changing them.")

    _discord_install_line(grants.application_id, dm_only=not needs_content)


def _doctor_whatsapp(cfg: KiroCrewConfig, issues: list[str]) -> None:
    """Report the WhatsApp channel's two invisible prerequisites.

    WhatsApp is the only channel whose whole runtime hangs off an OPTIONAL wheel
    plus a locally stored credential, so both halves can be absent on a machine
    whose config says the channel is on. Neither absence produces an error the
    operator sees: a message simply never arrives, which is exactly what a
    preflight exists to answer.

    Both probes are cheap and side-effect free by design. ``neonize_available()``
    is a ``find_spec`` metadata lookup, and the store check is one ``stat`` plus, for
    a store that exists, one read-only query for its paired-device row; doctor
    must never import neonize (a ~19 MB ``ctypes`` load plus protobuf descriptors)
    or construct a client, because a health check that initializes the subsystem it
    is checking is both slow and a side effect of asking a question.
    """
    # Function-local, so the channel package loads only when this section runs,
    # never merely because the doctor's families were imported.
    from kiro_crew.whatsapp.client import (
        default_db_path,
        neonize_available,
        store_has_paired_device,
    )

    print("\nWhatsApp Integration")
    wa = cfg.whatsapp
    if not wa.enabled:
        print("  status:      ⏭  not enabled (optional)")
        print("  setup:       run 'kirocrew setup --whatsapp', or enable it from")
        print("               the dashboard (Settings → Messaging Channels → WhatsApp)")
        return

    if neonize_available():
        print("  extra:       ✅ neonize importable")
    else:
        print("  extra:       ❌ neonize not installed, so the enabled channel cannot start")
        command = ""
        if cli_doctor.pip_install_channel_available():
            command = cli_doctor.pip_install_command("whatsapp")
        _print_sdk_fix(command)
        issues.append("whatsapp extra missing")

    # The SAME expression ``whatsapp/gateway.py`` builds the client from, so doctor
    # can never report on a store the channel does not open. ``data_home()``
    # rather than ``config_dir()``: this is a read, and it must not refresh the
    # recovery breadcrumb as a side effect of reporting a path.
    store = default_db_path(cli_doctor.data_home())
    present, refused = render._probe_file(store)
    # The store exists from the first gateway start, before any pairing.
    paired = store_has_paired_device(store) if present else False
    # Every agent sandbox hides ``whatsapp/``: macOS refuses the ``stat``, while
    # Linux binds one of its stand-ins over the folder, so the store reads as
    # absent. Only that stand-in makes an absent store prove nothing, and the
    # vault's check already tells it from a plain folder or a mount of the
    # operator's own; with no mount list to read it counts a confined Linux
    # process as masked.
    masked = False
    if not present and refused is None:
        # Through the cron script facade, the import path its owner module names.
        from kiro_crew.cron_script import _vault_is_masked

        masked = _vault_is_masked(store.parent)
    if paired:
        print(f"  session:     ✅ paired session store at {store}")
    elif refused is not None or masked:
        # Not an issue: the doctor an agent runs cannot see a store that is there.
        reason = (
            (refused.strerror or type(refused).__name__)
            if refused is not None
            else "hidden from this shell"
        )
        print(f"  session:     ⚠  could not check the session store ({reason})")
        print(f"               Store: {store}")
        render._print_wrapped(
            "If this shell runs inside an agent sandbox, the sandbox hides the WhatsApp "
            "session store: run `kirocrew doctor` from your own terminal to see it. "
            "Otherwise check the ownership and permissions of that folder."
        )
    elif paired is None:
        # Not an issue either: the gateway opens the store itself and reports.
        print("  session:     ⚠  could not read the session store")
        print(f"               Store: {store}")
    else:
        # Deliberately NOT an issue. Pairing is a QR scan served BY the running
        # gateway, so a freshly enabled channel legitimately has no store yet, and
        # failing here would break the documented `kirocrew doctor && kirocrew
        # gateway` chain at the one moment the operator must start the gateway to
        # make progress.
        print("  session:     ⚠️  not paired yet, so the channel starts unpaired")
        print(f"               Expected store: {store}")
        print("               Pair from the dashboard (Settings → Messaging Channels → WhatsApp)")

    groups = [g for g in (wa.groups or []) if isinstance(g, dict) and str(g.get("jid", "")).strip()]
    if groups:
        # Membership is only knowable from a live connection, so the gateway checks
        # it on connect and logs the unmatched JIDs; doctor reports the count.
        print(f"  groups:      ✅ {len(groups)} configured")
    else:
        print("  groups:      ⏹ none configured (group messages are ignored)")
    print(f"  dm policy:   {wa.dm_policy}")


def _doctor_slack(
    cfg: KiroCrewConfig,
    creds: dict[str, str],
    has_slack: bool,
    issues: list[str],
    *,
    creds_unreadable: bool = False,
) -> None:
    """Render the ``Slack Integration`` section.

    *has_slack* is the Configuration section's own token check, so the two
    sections cannot disagree about whether Slack is configured.
    """
    print("\nSlack Integration")
    if has_slack:
        has_owner = bool(creds.get("KIROCREW_OWNER_ID"))
        print("  tokens:      ✅ configured")
        if has_owner:
            print(f"  owner:       ✅ {creds['KIROCREW_OWNER_ID']}")
        else:
            print("  owner:       ⚠️  KIROCREW_OWNER_ID not set")

        # Optional workspace allowlist validation (default-open unless the user
        # configured slack.allowed_enterprise_ids).
        bot_token = creds.get("SLACK_BOT_TOKEN", "")
        if bot_token:
            extra_ids = cfg.slack_enterprise_ids
            # Route through the active PlatformContext's Slack gate so the doctor
            # reports the SAME enterprise-gate decision the gateway enforces
            # (slack/events.py uses the context gate). The Default gate delegates
            # to enterprise.validate_enterprise, so standalone is unchanged.
            if cli_doctor.current_context().slack_gate.validate_enterprise(
                bot_token, extra_ids=extra_ids
            ):
                print("  workspace:   ✅ allowed")
            else:
                print("  workspace:   ❌ not in configured workspace allowlist")
                print("               The gateway will refuse to connect.")
                issues.append("slack workspace: not in allowlist")
    elif creds_unreadable:
        print(f"  status:      {_CREDS_UNKNOWN}")
    else:
        print("  status:      ⏭  not configured (optional)")
        print("  setup:       run 'kirocrew setup --slack', or connect any channel")
        print("               (Slack, Discord, Telegram, …) from the dashboard")


def _doctor_other_channels(
    cfg: KiroCrewConfig,
    creds: dict[str, str],
    issues: list[str],
    *,
    creds_unreadable: bool = False,
) -> None:
    """Render the ``Other Channels`` section: every channel without its own section.

    One loop over the roster rather than a section per channel: the doctor knows
    Slack and Discord by name, so without this an operator with
    `telegram.enabled: true` and no token gets a clean bill of health from the
    tool whose whole job is telling them what is wrong. Readiness is derived from
    descriptor data, so the next channel is covered by adding its descriptor.
    Readiness is config-only, so a channel whose gateway also needs an optional
    SDK is probed here whatever its config says, and a ready channel whose sender
    allow-list is empty is reported as failing rather than fine.
    """
    print("\nOther Channels")
    try:
        from kiro_crew.channels import channel_readiness
        from kiro_crew.dashboard.handlers.messaging import _channel_sdk_status

        # Slack, Discord and WhatsApp each have a dedicated section above reporting
        # the same credential AND the live connection, so listing them again here
        # would name one fault twice in the closing issue line.
        rows = [
            row
            for row in channel_readiness(cfg, creds)
            if row.channel_type not in ("slack", "discord", "whatsapp")
        ]
    except Exception:
        rows = []
        print("  status:      ⚠️  channel roster unavailable")
    if rows and not any(row.enabled for row in rows):
        print("  status:      ⏭  none enabled (optional)")
        print("  setup:       connect one from the dashboard's Settings > Messaging Channels")
    for row in rows:
        if not row.enabled:
            continue
        name = row.channel_type
        # The same probe Settings' optional-SDK card uses: a find_spec lookup
        # (never an import), and a command only where pip can install. Probed
        # whatever the config says, as that card is, so a channel missing both
        # its SDK and a credential names both in one run.
        installed, _supported, command = _channel_sdk_status(name)
        if not installed:
            package = _SDK_PACKAGE_NAMES.get(name, f"the {name} SDK")
            print(f"  {name + ':':12} ❌ enabled, but {package} is not installed,")
            print("               so the channel cannot start")
            _print_sdk_fix(command)
            issues.append(f"{name}: {package} not installed")
        if row.ready:
            if name == "imessage" and not cli_doctor.platform_compat.IS_MACOS:
                print("  imessage:    ❌ iMessage requires macOS with Messages signed in")
                issues.append("imessage: requires macOS with Messages signed in")
            elif installed and _sender_allow_list_empty(cfg, name):
                attr = _SENDER_ALLOW_LISTS[name]
                print(f"  {name + ':':12} ❌ enabled, but {name}.{attr} is empty,")
                print("               so EVERY message is denied")
                # No restart: the channel's dispatcher applies a saved list live.
                print("               Fix: add yourself under Settings > Messaging Channels")
                issues.append(f"{name}: empty {attr} denies every message")
            elif installed:
                print(f"  {name + ':':12} ✅ enabled, credentials present")
        else:
            # Credentials and required config are reported separately because they
            # live in different places: a secret belongs in .env, a non-secret like
            # an account id in config.json. One combined line would send the
            # operator to the wrong file.
            parts = []
            places = []
            # A credential missing from an unreadable file is unknown, not missing;
            # missing config is still read from config.json and still counts.
            if row.missing_credentials and creds_unreadable:
                print(f"  {name + ':':12} credentials {_CREDS_UNKNOWN}")
            elif row.missing_credentials:
                from kiro_crew.constants import env_file_display

                parts.append(", ".join(row.missing_credentials))
                places.append(f"Settings > Messaging Channels, or in {env_file_display()}")
            if row.missing_config:
                parts.append(", ".join(f"{name}.{attr}" for attr in row.missing_config))
                places.append("Settings > Messaging Channels (saved to config.json)")
            if not parts:
                continue
            missing = " and ".join(parts)
            print(f"  {name + ':':12} ❌ enabled but missing {missing}")
            print("               The channel will not start.")
            for part, place in zip(parts, places):
                print(f"               Set {part} in {place}")
            issues.append(f"{name}: missing {missing}")
