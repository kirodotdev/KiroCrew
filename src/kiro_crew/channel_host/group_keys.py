"""A WeCom group's own key: the only key its session's facade holds.

A Bot's action key (``ServerProcess.action_keys``) lets its own chat use its
one-to-one chats. Each group the Bot lists gets a key of its own, derived from that
action key and bound to the server, the entry's bot, the group and the Bot that owns
the entry now (:func:`group_key`). The host hands the server every listed group's
key (``CHANNEL_GROUP_KEYS``) and writes each one to a file of its own
(:func:`group_key_file`), which ``connect --only-conversation`` reads in place of the
Bot's key and never falls back from. The server takes a call's scope from the key
it verified, never from a header: a group key reaches its group alone, and the
Bot's key no group. A delisted group, or an entry given to another Bot, changes the
entry, so the server restarts without the old key.
"""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path

from kiro_crew.channel_host.settings import BotSpec, is_direct_message


def group_key(action_key: str, server: str, bot: str, group: str, crew_bot: str) -> str:
    """Group *group*'s key on *server* for *bot*, owned by Bot *crew_bot*."""
    message = "\0".join(("wecom-group", server, bot, group, crew_bot)).encode("utf-8")
    return hmac.new(action_key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def listed_groups(bot: BotSpec, channel_type: str) -> list[str]:
    """The groups *bot* lists (no one-to-one chat), when it names a Bot to own them."""
    if not bot.crew_bot:
        return []
    return [c for c in bot.allow_conversations if not is_direct_message(c, channel_type)]


def group_keys_dir(state_root: Path, server: str, bot: str) -> Path:
    """*bot*'s group key files on *server*, beside its own key file."""
    return state_root / "keys" / server / "groups" / bot


def group_key_file(state_root: Path, server: str, bot: str, group: str) -> Path:
    """The owner-only file a group's facade reads: ``{url, key, channel_type, session}``."""
    name = hashlib.sha256(group.encode("utf-8")).hexdigest()[:24]
    return group_keys_dir(state_root, server, bot) / f"{name}.json"
