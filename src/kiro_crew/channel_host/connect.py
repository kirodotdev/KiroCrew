"""The stdio facade a bot's agent spec lists to get one channel server's tools.

    "mcpServers": {"chat": {"command": "<python>",
                            "args": ["-P", "-m", "kiro_crew.channel_host", "connect",
                                     "--server", "chat", "--bot", "momo"]}}

It reads the bot's action key from the host's owner-only key file and relays
the session's MCP traffic to the channel server with
:class:`kiro_crew.kas_http_bridge.Bridge`, which keeps the header local and
follows no redirect (``facade_bridge.ChannelBridge`` also asks the governance gates,
for every server but Kiro bot messaging, and scrubs each tool call's text first). The key never sits in the spec, the session's environment
or its arguments, and the chat app's own credential never leaves the server.

A bot the server entry does not name gets no key, so the facade exits with a
one-line reason and the session simply has no such server.
"""

from __future__ import annotations

import json
import sys

from kiro_crew.channel_host.settings import valid_bot_id, valid_name


def connect(server: str, bot: str, builtin: bool = False, only: str = "", owner: str = "") -> int:
    """*builtin*: the server is Kiro bot messaging, whose state has its own folder.
    *only*: every tool call must name this conversation (a Bot's own chat, which
    answers its home channel alone). On a configured server it is a WeCom group's
    session: the facade reads that group's own key (``group_keys.group_key_file``)
    and nothing else, never the Bot's, and with none it does not start; nor when the
    key is for another Bot than *owner*, the one the session was opened under."""
    from kiro_crew.channel_host.boot import BUILTIN_DIRNAME, STATE_DIRNAME
    from kiro_crew.channel_host.host import runtime_file
    from kiro_crew.config.paths import config_dir

    if not valid_name(server) or not valid_bot_id(bot):
        print("channel connect: --server and --bot must be plain names", file=sys.stderr)
        return 2
    root = config_dir() / STATE_DIRNAME
    if builtin:
        root = root / BUILTIN_DIRNAME
    path = runtime_file(root, server, bot)
    if only and not builtin:
        from kiro_crew.channel_host.group_keys import group_key_file

        path = group_key_file(root, server, bot, only)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        url = record["url"]
        key = record["key"]
        member = record.get("channel_type", server)
        session = record.get("session", "")
    except (OSError, ValueError, KeyError, TypeError):
        if only and not builtin:
            print(
                f"channel connect: no key for this group on {server!r}: it is not "
                f"listed for bot {bot!r}, or the server is not running",
                file=sys.stderr,
            )
            return 2
        print(
            f"channel connect: channel server {server!r} is not running for bot {bot!r} "
            "(turn on 'Give each bot its own Slack app and full Slack tools' in Settings > Developer > Feature previews, "
            "restart, and check channel_servers.servers)",
            file=sys.stderr,
        )
        return 2
    if only and not builtin and (not owner or record.get("crew_bot") != owner):
        # The entry now belongs to another Bot: this session may not take its key.
        print(f"channel connect: this group's key on {server!r} is another Bot's", file=sys.stderr)
        return 2
    if (
        not isinstance(url, str)
        or not url.startswith("http://127.0.0.1:")
        or not isinstance(key, str)
        or not isinstance(member, str)
        or not valid_name(member)
        or not isinstance(session, str)
    ):
        print("channel connect: the key file is not one this host wrote", file=sys.stderr)
        return 2
    return _serve(url, key, server, member, session, only, builtin)


def _serve(
    url: str,
    key: str,
    server: str,
    member: str,
    session: str,
    only: str = "",
    builtin: bool = False,
) -> int:
    from kiro_crew.channel_host.facade_bridge import ChannelBridge
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.mcp_core_parts.governance import (
        _vet_channel_governance,
        _vet_messaging_governance,
    )
    from kiro_crew.platform import boot_platform
    from kiro_crew.security.exfil import redact_exfiltration_urls_then_credentials

    # The gates below read the policy ceiling from the platform context, as the
    # kirocrew-core stdio server does.
    boot_platform(KiroCrewConfig.load())

    def refusal() -> str | None:
        # The same two gates the core send_message tool asks, for the BOT's own
        # session: its capabilities.messaging grant, then the channels member.
        # The first refusal's own reason is given. Kiro bot messaging (*builtin*, the
        # server whose key file is in the host's own folder, never a name) is the
        # core of the Bot chat, so neither rule applies to it: only a Bot with no
        # chat session, an identity nobody can name, is refused.
        if builtin:
            from kiro_crew.channel_host.bot_messaging_boot import bot_messaging_refusal

            return bot_messaging_refusal(session, member)
        why = _vet_messaging_governance(session, "channel_server")
        if why is not None:
            return why
        return _vet_channel_governance(session, member, "channel_server")

    bridge = ChannelBridge(
        url,
        {"Authorization": f"Bearer {key}"},
        server=f"channel-{server}",
        out=sys.stdout.buffer,
        err=sys.stderr,
        refusal=refusal,
        redact=redact_exfiltration_urls_then_credentials,
        only_conversation=only,
    )
    return bridge.serve(sys.stdin.buffer)
