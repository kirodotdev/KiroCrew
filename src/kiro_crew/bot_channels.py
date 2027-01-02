"""A Bot's channel connections, as the Bots page sets them up.

The one place that turns "connect this Bot to Slack" into a
``channel_servers.servers`` entry (:mod:`kiro_crew.channel_host.settings`) and back.
The channel host stays generic; this catalog is where a chat app the package ships
a server for is named. A new chat app is one more :class:`ChannelType` row.

The entry this writes, for Bot ``Momo`` (slug ``momo``) on Slack::

    "slack-momo": {
      "command": ["<the gateway's python>", "-P", "-m", "kirocrew_channel_slack"],
      "env": {"CHANNEL_REAL": "1",
              "SLACK_BOT_TOKEN": "secret://channel-slack-momo-bot_token-<rev>",
              "SLACK_APP_TOKEN": "secret://channel-slack-momo-app_token-<rev>"},
      "account": "momo", "channel_type": "slack", "managed_by": "bots_page",
      "updated_at": 1797300000.0,
      "bots": {"momo": {"bot": "Momo", "allow_senders": ["W0177"]}}
    }

A Bot limited to some conversations also holds ``"allow_conversations": ["C0123"]``
beside ``allow_senders``; without it the Bot listens in every conversation. The
owner's own id on the app, when the owner gave it, is ``"owner_id": "U0123"``: it
names the owner's messages to the model and to an edition's message gate, and grants
nothing.

Tokens live in the vault only, each save's under its own ``<rev>``; the entry holds
``secret://`` references, and a read never returns a token, only whether one is
stored.

With ``slack.transport: relay`` a Slack entry needs no token: the relay's shared app
serves every Bot (:mod:`kiro_crew.channel_host.slack_relay`), and the host drops an
entry's own tokens there anyway. It then needs a channel id instead, since over the
relay a Bot hears only the channels it lists and no direct message. Such an entry
holds no token reference, and if the transport goes back to ``socket`` the host does
not start it (it logs why) and the Bots page shows it needs tokens, until a save
adds them. Pure functions: the route
(``dashboard/handlers/bot_channels.py``) does the I/O.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.channel_host import listen_rights
from kiro_crew.channel_host.settings import (
    MAX_ALLOW_CONVERSATIONS,
    MAX_ALLOW_SENDERS,
    BotSpec,
    claim_conflict,
    entry_fingerprint,
    parse_server,
    valid_name,
)
from kiro_crew.channel_host.slack_relay import lacks_own_app, relay_carries, relay_entry

#: ``managed_by`` on an entry this module wrote. An entry without it is a hand-written
#: one: it is shown as such and never edited or removed from the Bots page.
MANAGED_BY = "bots_page"
_TOKEN_MAX = 500
SECRET_PREFIX = "secret://"
#: Among a Bot's senders: everyone in the conversations the Bot lists, a person or
#: another bot. Saved only beside at least one such conversation (:func:`build_entry`).
EVERYONE = "*"


class ChannelRequestError(ValueError):
    """A request the route refuses with 400; ``code`` is the stable reason.

    *detail* holds extra fields for the refusal body, such as the Bot and channel
    a shared-connection clash names.
    """

    def __init__(self, code: str, message: str, detail: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail or {}


@dataclass(frozen=True)
class SecretField:
    #: The request and response key (``tokens.<id>``, ``has_<id>``).
    id: str
    #: The server's environment name, given a ``secret://`` reference.
    env: str
    #: What a real value starts with, so a pasted wrong token is refused.
    prefix: str


@dataclass(frozen=True)
class ChannelType:
    name: str
    #: The server module, started as ``<python> -P -m <module>``.
    module: str
    secrets: tuple[SecretField, ...]
    #: A chat user id, for each allowed sender. The server reads the Bot's own id
    #: from the chat app (Slack's ``auth.test``), so the page never asks for it.
    user_id: re.Pattern[str]
    #: A conversation id, for each conversation the Bot listens in.
    conversation_id: re.Pattern[str]
    #: A person's own member id, for the owner's id on the chat app.
    owner_id: re.Pattern[str]
    #: Set on every entry of this type.
    fixed_env: tuple[tuple[str, str], ...] = ()
    #: Whether a Bot lists the conversations it listens in. WeCom's Bot takes its
    #: one-to-one chats only, so it lists none.
    conversations: bool = True
    #: Whether a Bot may be saved listening to nobody. A WeCom owner rarely knows
    #: their own user id: they save an empty list, message the bot, and the Bots
    #: page shows the id the server refused (``refused_senders``).
    senders_optional: bool = False
    #: The states this chat app's server writes in its ``status.json`` (:func:`_status`).
    #: Any other state there, such as one another app's server left under the entry's
    #: name, is no word. A server that writes ``connecting`` writes it before it
    #: listens, so for its app alone a missing or unreadable file reads ``connecting``.
    statuses: frozenset[str] = frozenset()


CHANNEL_TYPES: dict[str, ChannelType] = {
    "slack": ChannelType(
        name="slack",
        module="kirocrew_channel_slack",
        secrets=(
            SecretField("bot_token", "SLACK_BOT_TOKEN", "xoxb-"),
            SecretField("app_token", "SLACK_APP_TOKEN", "xapp-"),
        ),
        user_id=re.compile(r"^[UWB][A-Z0-9]{2,30}$"),
        conversation_id=re.compile(r"^[CGD][A-Z0-9]{2,30}$"),
        # A member id, never a bot's: the shape ``config.sections_slack.is_slack_user_id``
        # checks, which the owner check asks again.
        owner_id=re.compile(r"^[UW][A-Z0-9]{1,19}$"),
        fixed_env=(("CHANNEL_REAL", "1"),),
        # Socket Mode only (``kirocrew_channel_slack.status``).
        statuses=frozenset({"unreachable"}),
    ),
    # Under the wecom_v2 Feature Preview (``channel_host.app_previews``).
    "wecom": ChannelType(
        name="wecom",
        module="kirocrew_channel_wecom",
        secrets=(
            # The AI bot's id is no secret, but it is kept beside its secret, so a
            # read never shows which bot the entry signs in as either.
            SecretField("bot_id", "WECOM_BOT_ID", ""),
            SecretField("secret", "WECOM_BOT_SECRET", ""),
        ),
        # A WeCom user id (the account name the admin console shows).
        user_id=re.compile(r"^[A-Za-z0-9_.@-]{1,64}$"),
        # No conversation list: the Bot takes its one-to-one chats (``u:<user id>``).
        conversation_id=re.compile(r"^$"),
        # No owner id: it would pick a label on the line the model reads, never what a
        # turn may take, so a listed WeCom sender's line says ``allowed sender``.
        owner_id=re.compile(r"^$"),
        fixed_env=(("CHANNEL_REAL", "1"),),
        conversations=False,
        senders_optional=True,
        statuses=frozenset(
            {
                "taken_over",
                "credentials_rejected",
                "unreachable",
                "connecting",
                "inbox_unreadable",
                "bot_id_changed",
            }
        ),
    ),
}


def channel_type(kind: str) -> ChannelType:
    found = CHANNEL_TYPES.get(kind)
    if found is None:
        raise ChannelRequestError("unknown_channel_type", f"unknown channel type {kind!r}")
    return found


def server_name(kind: str, slug: str) -> str:
    """The entry name for Bot *slug* on *kind*: one connection per chat app per Bot."""
    name = f"{kind}-{slug}"
    if not valid_name(name) or not valid_name(slug):
        raise ChannelRequestError("bot_name_too_long", "this Bot's name is too long for a channel")
    return name


#: How many hex characters of its Bot ID's sha256 a WeCom entry's name ends with.
BOT_ID_TAG_CHARS = 8
#: The longest entry name the host takes (``channel_host.settings``).
NAME_MAX = 64


def entry_name(kind: str, slug: str, bot_id: str = "") -> str:
    """The entry name for Bot *slug* on *kind*. A WeCom entry's ends with a short hash
    of its Bot ID: another Bot ID is another entry, with its own state folder, inbox
    and host cursor, and coming back to a Bot ID finds its own again. A long name is
    cut before the hash; the entry is found by the Bot it is given to
    (:func:`own_entry`), never by its name."""
    base = server_name(kind, slug)
    if not bot_id:
        return base
    tag = bot_id_tag(bot_id)
    return f"{base[: NAME_MAX - len(tag) - 1]}-{tag}"


def bot_id_tag(bot_id: str) -> str:
    """The short hash of WeCom *bot_id* an entry's name and its inbox file carry."""
    return hashlib.sha256(bot_id.encode("utf-8")).hexdigest()[:BOT_ID_TAG_CHARS]


def own_grant(raw: Any, kind: str, slug: str) -> bool:
    """Whether entry *raw* is the one this page wrote for Bot *slug* on *kind*: by its
    grant (``bots: {slug: ...}``), whatever its name, so another Bot's entry whose
    name looks alike is never taken for it."""
    if not isinstance(raw, dict) or raw.get("managed_by") != MANAGED_BY:
        return False
    bots = raw.get("bots")
    return (
        str(raw.get("channel_type") or "") == kind
        and isinstance(bots, dict)
        and set(bots) == {slug}
    )


def own_entry(servers: dict[str, Any], kind: str, slug: str) -> str:
    """The name of the entry this page wrote for Bot *slug* on *kind*, "" for none."""
    for name, raw in sorted(servers.items()):
        if own_grant(raw, kind, slug):
            return name
    return ""


#: The start of every vault name this module stores (:func:`vault_prefix`). No other
#: writer uses it: a remote session may not write or delete any name with it.
VAULT_NAME_PREFIX = "channel-"


def vault_prefix(server: str) -> str:
    """The start of every vault name this module stores for *server*."""
    return f"{VAULT_NAME_PREFIX}{server}-"


def vault_name(server: str, field: SecretField, rev: str) -> str:
    """The vault name of *field*'s token as saved by the save *rev*.

    Each save stores under its own name, so a save that is then refused (a second
    tab's create, a hand-written entry) never replaces a token an entry runs on.
    """
    return f"{vault_prefix(server)}{field.id}-{rev}"


def secret_ref(name: str) -> str:
    return f"{SECRET_PREFIX}{name}"


def _ids(
    values: list[Any], shape: re.Pattern[str], field: str, cap: int, also: str = ""
) -> list[str]:
    """*values* as trimmed ids of *shape*, each once, or a refusal naming *field*.

    *also* is one more value the list may hold as it is (``*`` among the senders).
    """
    clean: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str) or not (
            (also and value.strip() == also) or shape.match(value.strip())
        ):
            raise ChannelRequestError(f"invalid_{field}", f"{field} holds a bad id")
        value = value.strip()
        if value not in seen:
            if len(clean) >= cap:
                raise ChannelRequestError(f"too_many_{field}", f"{field} holds more than {cap} ids")
            seen.add(value)
            clean.append(value)
    return clean


def relay_listens(conversations: list[str]) -> bool:
    """Whether *conversations* names a channel the relay carries: any id but a DM's."""
    return any(relay_carries(c) for c in conversations)


def _relay_channel_refusal() -> ChannelRequestError:
    return ChannelRequestError(
        "relay_needs_channel",
        "over the relay a Bot needs at least one channel id; direct messages do not count",
    )


def parse_request(
    kind: str,
    body: dict[str, Any],
    *,
    creating: bool,
    relay: bool = False,
    senders_optional: bool = False,
) -> dict[str, Any]:
    """Validate a PUT body into ``{tokens, allow_senders, allow_conversations, owner_id}``.

    A token left out keeps the stored one; creating needs every token, unless
    *relay* (Slack over the Kiro relay), which needs none and instead refuses a
    create, or a given list, without a channel id :func:`relay_listens` takes.
    ``allow_conversations`` left out reads as ``None`` (keep the stored list); an
    empty list is every conversation. ``owner_id`` left out reads as ``None`` too
    (keep the stored one); an empty string clears it. ``allow_senders`` left out on an
    edit reads as ``None`` (keep the stored list), and ``add_senders`` are ids appended
    to, and ``remove_senders`` ids taken from, the list the save finds under the config
    lock (:func:`build_entry`), so a save made from an older read never puts back a
    sender removed since. ``add_conversations`` and ``remove_conversations`` change the
    conversation list the same way. *senders_optional* (the ``bot_channels_tab``
    Feature Preview) lets any chat app's list be empty: the Bot then hears nobody.
    Raises
    :class:`ChannelRequestError` naming the field, never echoing a value.
    """
    ct = channel_type(kind)
    raw_tokens = body.get("tokens", {})
    if not isinstance(raw_tokens, dict):
        raise ChannelRequestError("invalid_tokens", "tokens must be an object")
    tokens: dict[str, str] = {}
    for field in ct.secrets:
        value = raw_tokens.get(field.id, "")
        if not isinstance(value, str):
            raise ChannelRequestError(f"invalid_{field.id}", f"{field.id} must be a string")
        value = value.strip()
        if not value:
            if creating and not relay:
                raise ChannelRequestError(f"missing_{field.id}", f"{field.id} is required")
            continue
        if (
            not value.startswith(field.prefix)
            or len(value) > _TOKEN_MAX
            or any(c.isspace() for c in value)
        ):
            raise ChannelRequestError(
                f"invalid_{field.id}", f"{field.id} must start with {field.prefix}"
            )
        tokens[field.id] = value
    unknown = set(raw_tokens) - {f.id for f in ct.secrets}
    if unknown:
        raise ChannelRequestError("invalid_tokens", "tokens has a field this channel does not take")
    senders = body.get("allow_senders")
    if senders is None and not creating and "allow_senders" not in body:
        pass  # an edit that keeps the stored list
    elif not isinstance(senders, list) or not (senders or ct.senders_optional or senders_optional):
        raise ChannelRequestError("missing_allow_senders", "allow_senders needs at least one id")
    added = body.get("add_senders", [])
    removed = body.get("remove_senders", [])
    if not isinstance(added, list) or not isinstance(removed, list):
        raise ChannelRequestError(
            "invalid_allow_senders", "add_senders and remove_senders must be lists"
        )
    # Only a missing key is "left out": a null is refused like any other non-list.
    conversations = body.get("allow_conversations")
    if not ct.conversations and conversations:
        raise ChannelRequestError(
            "invalid_allow_conversations", f"a {ct.name} Bot lists no conversations"
        )
    if "allow_conversations" in body and not isinstance(conversations, list):
        raise ChannelRequestError(
            "invalid_allow_conversations", "allow_conversations must be a list"
        )
    added_conversations = body.get("add_conversations", [])
    removed_conversations = body.get("remove_conversations", [])
    if not isinstance(added_conversations, list) or not isinstance(removed_conversations, list):
        raise ChannelRequestError(
            "invalid_allow_conversations",
            "add_conversations and remove_conversations must be lists",
        )
    if not ct.conversations and (added_conversations or removed_conversations):
        raise ChannelRequestError(
            "invalid_allow_conversations", f"a {ct.name} Bot lists no conversations"
        )
    owner_id = body.get("owner_id")
    if "owner_id" in body:
        if not isinstance(owner_id, str) or (
            owner_id.strip() and not ct.owner_id.match(owner_id.strip())
        ):
            raise ChannelRequestError("invalid_owner_id", "owner_id must be a member id")
        owner_id = owner_id.strip()
    allow_senders = (
        None
        if senders is None
        else _ids(senders, ct.user_id, "allow_senders", MAX_ALLOW_SENDERS, EVERYONE)
    )
    add_senders = _ids(added, ct.user_id, "allow_senders", MAX_ALLOW_SENDERS, EVERYONE)
    remove_senders = _ids(removed, ct.user_id, "allow_senders", MAX_ALLOW_SENDERS, EVERYONE)
    allow_conversations = (
        None
        if conversations is None
        else _ids(conversations, ct.conversation_id, "allow_conversations", MAX_ALLOW_CONVERSATIONS)
    )
    conversation_edits = {
        key: _ids(values, ct.conversation_id, "allow_conversations", MAX_ALLOW_CONVERSATIONS)
        for key, values in (
            ("add_conversations", added_conversations),
            ("remove_conversations", removed_conversations),
        )
    }
    # A list left out on an edit keeps the stored one, which build_entry checks.
    if relay and (
        (allow_conversations is None and creating)
        or (allow_conversations is not None and not relay_listens(allow_conversations))
    ):
        raise _relay_channel_refusal()
    return {
        "tokens": tokens,
        "owner_id": owner_id,
        "allow_senders": allow_senders,
        "add_senders": add_senders,
        "remove_senders": remove_senders,
        "allow_conversations": allow_conversations,
        **conversation_edits,
    }


def build_entry(
    kind: str,
    slug: str,
    bot: str,
    request: dict[str, Any],
    *,
    now: float,
    rev: str,
    current: object = None,
    python: str = "",
    relay: bool = False,
    senders_optional: bool = False,
) -> dict[str, Any]:
    """The ``channel_servers.servers`` entry for Bot *bot* (slug *slug*) on *kind*.

    A token in *request* is referenced under this save's name (:func:`vault_name`
    with *rev*); a token left out keeps the reference *current* (the entry being
    edited) holds; with neither, the save is refused unless *relay*, where the
    entry holds no reference for it and must list a channel :func:`relay_listens`
    takes. Validated by the host's own parser, so the host never skips
    what this writes.
    shortcut: the command names the gateway's Python at save time; a moved
    install needs one more save (or a hand edit) until the host resolves it at start.
    """
    ct = channel_type(kind)
    server = server_name(kind, slug)
    raw_env = current.get("env") if isinstance(current, dict) else None
    current_env: dict[str, Any] = raw_env if isinstance(raw_env, dict) else {}
    env = dict(ct.fixed_env)
    for field in ct.secrets:
        if field.id in request["tokens"]:
            env[field.env] = secret_ref(vault_name(server, field, rev))
            continue
        kept = current_env.get(field.env)
        if not isinstance(kept, str) or not kept.startswith(SECRET_PREFIX):
            if relay:
                continue
            raise ChannelRequestError(f"missing_{field.id}", f"{field.id} is required")
        env[field.env] = kept
    # A relay save asks for no token, so it keeps the credentials file an entry may
    # name for Socket Mode; the relay path drops it at start (slack_relay.DIRECT_ENV).
    env_file = current_env.get("SLACK_ENV_FILE")
    if relay and isinstance(env_file, str) and env_file:
        env["SLACK_ENV_FILE"] = env_file
    # The host starts the server with a clean environment, so a gateway run from a
    # source checkout (its packages on PYTHONPATH, not installed) names where the
    # server package lives. Located without importing it: core never imports it.
    found = importlib.util.find_spec(ct.module)
    if found is not None and found.origin:
        env["PYTHONPATH"] = str(Path(found.origin).parent.parent)
    grant: dict[str, Any] = {"bot": bot}
    senders = request.get("allow_senders")
    conversations = request.get("allow_conversations")
    owner_id = request.get("owner_id")
    stored: dict[str, Any] = {}
    if isinstance(current, dict):
        # Keep an omitted field only from the single grant this module writes.
        # A bots map edited by hand has no value this save can vouch for: an
        # omitted list then refuses the save (dropping it would widen the Bot to
        # every conversation), and an omitted owner id is dropped (it names nobody).
        # Copy the value unchanged so the host refuses an unreadable list below.
        raw_bots = current.get("bots")
        if (
            isinstance(raw_bots, dict)
            and set(raw_bots) == {slug}
            and isinstance(raw_bots[slug], dict)
            and raw_bots[slug].get("bot") == bot
        ):
            stored = raw_bots[slug]
        elif conversations is None or senders is None:
            raise ChannelRequestError("invalid_entry", "the channel entry did not validate")
    if senders is None:
        kept = stored.get("allow_senders")
        if not isinstance(kept, list):
            raise ChannelRequestError("invalid_entry", "the channel entry did not validate")
        senders = kept
    # Changed against the list as it is now, so a removal saved meanwhile stays removed
    # and an addition saved meanwhile stays added.
    gone = set(request.get("remove_senders") or ())
    kept_senders = [s for s in senders if s not in gone]
    grant["allow_senders"] = kept_senders + [
        s for s in request.get("add_senders") or () if s not in kept_senders
    ]
    # The Bots page lists no conversations for this app, so it cannot say whom a ``*``
    # reaches (on WeCom, everyone in each hand-listed group): it adds none, whether
    # sent in a new list, a replacement list or ``add_senders``. One written in
    # ``config.json`` is kept on other edits and may be removed.
    kept_list = stored.get("allow_senders")
    if (
        not ct.conversations
        and EVERYONE in grant["allow_senders"]
        and not (isinstance(kept_list, list) and EVERYONE in kept_list)
    ):
        raise ChannelRequestError(
            "invalid_allow_senders", f"* is not added from the Bots page on {ct.name}"
        )
    # Listening rules (``channel_host.listening``) ride along only on a save that
    # changes no sender or conversation: such an edit is the owner choosing the lists.
    carry = (
        "listen" in stored
        and request.get("allow_senders") is None
        and not request.get("add_senders")
        and not request.get("remove_senders")
        and conversations is None
        and not request.get("add_conversations")
        and not request.get("remove_conversations")
    )
    if carry:
        grant["listen"] = stored["listen"]
        # The Trust kept from the lists it was written from, as stored: it is signed for
        # these rules, so no save here can add to it (``channel_host.listen_trust``).
        if "listen_trust" in stored:
            grant["listen_trust"] = stored["listen_trust"]
    elif "listen" in stored:
        # A sender or conversation edit would silently replace the Bot's listening
        # rules with the legacy lists, the switch on or off: refused, nothing written.
        raise ChannelRequestError(
            "listen_rules_kept", "this Bot's Slack uses listening rules; change them instead"
        )
    # Two edits that each remove one sender may leave none between them.
    if not grant["allow_senders"] and not (ct.senders_optional or senders_optional or carry):
        raise ChannelRequestError("missing_allow_senders", "allow_senders needs at least one id")
    added = request.get("add_conversations") or ()
    removed = request.get("remove_conversations") or ()
    if added or removed:
        base = conversations if conversations is not None else stored.get("allow_conversations", [])
        # A blank stored id is a malformed restriction: refused, never read as no list.
        if not isinstance(base, list) or not all(isinstance(c, str) and c.strip() for c in base):
            raise ChannelRequestError("invalid_entry", "the channel entry did not validate")
        # Changed against the list as it is now, as the senders are, each id as the host
        # reads it (trimmed), so a hand-edited " C0AAA" is removed like "C0AAA". An empty
        # list is every conversation, so taking out the last one would widen the Bot.
        base = [c.strip() for c in base]
        gone_conversations = set(removed)
        listed = [c for c in base if c not in gone_conversations]
        conversations = listed + [c for c in added if c not in listed]
        if base and not conversations:
            raise ChannelRequestError(
                "last_conversation", "removing the last channel would hear every channel"
            )
    if conversations is None:
        if "allow_conversations" in stored:
            grant["allow_conversations"] = stored["allow_conversations"]
    elif conversations:
        grant["allow_conversations"] = conversations
    if owner_id is None:
        if "owner_id" in stored:
            grant["owner_id"] = stored["owner_id"]
    elif owner_id:
        grant["owner_id"] = owner_id
    entry = {
        "command": [python or sys.executable, "-P", "-m", ct.module],
        "env": env,
        "account": slug,
        "channel_type": ct.name,
        "managed_by": MANAGED_BY,
        "updated_at": now,
        "bots": {slug: grant},
    }
    # A catalog bug, or a kept conversation list a hand edit left unreadable: the
    # host's parser skips such a bot and still answers a server with none.
    spec = parse_server(server, entry)
    if spec is None or not spec.bots:
        raise ChannelRequestError("invalid_entry", "the channel entry did not validate")
    if carry and spec.bots[0].listen_refused not in ("", "listen_off"):
        # Rules beside a sender list, or rules this build cannot read: an older build
        # would hear those senders, so the save is refused, never written back.
        raise ChannelRequestError("invalid_listen", "the Bot's listening rules did not validate")
    # ``*`` is everyone in the Bot's listed conversations, a one-to-one direct
    # message never among them: with none listed it would name nobody, so it is
    # refused, checked on the list as kept or sent.
    saved = spec.bots[0]
    # Checked on the list as the host reads it (ids stripped), kept or sent.
    if relay and not relay_listens(list(saved.allow_conversations)):
        raise _relay_channel_refusal()
    if EVERYONE in saved.allow_senders and not any(
        saved.lists_channel(c, ct.name) for c in saved.allow_conversations
    ):
        raise ChannelRequestError(
            "everyone_needs_channel", "* needs at least one channel the Bot listens in"
        )
    return entry


def refuse_shared_claims(
    servers: dict[str, Any],
    server: str,
    group: dict[str, Any] | None,
    applied: dict[str, str],
    cfg: Any,
) -> None:
    """Refuse *server*'s new entry when it would take a conversation twice on its
    shared connection: the same one as another Bot there, or no list beside another
    Bot with none.

    *group* is what the running host holds for the entry (``boot.config_shared``),
    *applied* its start-time entries. Asked only while every entry of the group
    still holds the command, channel type and environment the host grouped it by;
    otherwise the host judges the new groups at its next start. No token is read.
    """
    from kiro_crew.channel_host.bot_grant import resolve_grants

    if not group:
        return
    bots: dict[str, tuple[BotSpec, ...]] = {}
    for name in (server, *group["entries"]):
        raw = servers.get(name)
        try:
            started = json.loads(applied.get(name, "null"))
        except ValueError:
            return
        if (
            not isinstance(raw, dict)
            or not isinstance(started, dict)
            or any(raw.get(k) != started.get(k) for k in ("env", "command", "channel_type"))
        ):
            return
        # Read as the host runs them: by listening rules while the switch it started
        # with is on, so two Bots' rules that take one conversation are refused too.
        spec = parse_server(name, raw)
        if spec is not None:
            spec = listen_rights.switched(spec, listen_rights.switch_on())
        bots[name] = resolve_grants([spec], cfg)[0].bots if spec is not None else ()
    # Only a clash of this entry's own: two other Bots' clash is theirs to fix, and
    # must not hold this save.
    for mine in bots.pop(server):
        for other in (b for theirs in bots.values() for b in theirs):
            conflict = claim_conflict((other, mine))
            if conflict is not None:
                # The same name the refused row shows (``grouping``'s ``other``).
                detail = {"refused_bot": other.crew_bot or other.name}
                if conflict.conversation:
                    detail["refused_conversation"] = conflict.conversation
                raise ChannelRequestError(
                    conflict.code,
                    (
                        "another Bot on this chat app already listens in one of these "
                        "conversations"
                        if conflict.conversation
                        else (
                            "another Bot on this chat app already takes direct messages"
                            if conflict.code == "shared_direct_messages"
                            else "another Bot on this chat app also listens in every conversation"
                        )
                    ),
                    detail,
                )


def _running(state_dir: Path, server: str, bot: str, listening: Callable[[str], bool]) -> bool:
    """Whether the host runs *server* for *bot*: it listens and the bot's key file exists."""
    from kiro_crew.channel_host.host import runtime_file

    # One key file per bot, written once the server listens and removed at stop. A
    # file alone says nothing: one left by an earlier start (a child that exited
    # since, a folder the host cannot write) has no server behind it.
    return listening(server) and runtime_file(state_dir, server, bot).is_file()


def _listen_state(spec: Any, bot: object, relay: bool, saved_on: bool) -> str:
    """Whether the host reads an entry's stored listening rules now: ``active``;
    ``unreadable`` (refused by the parser); ``relay`` (a real Slack entry over the relay,
    where they never run); ``waiting`` (the switch is saved on, the gateway started
    with it off); ``off``. Only ``active`` hears anyone."""
    readable = spec is not None and any(
        sb.name == bot and sb.listen_read is not None for sb in spec.bots
    )
    if not readable:
        return "unreadable"
    if relay and relay_entry(spec):
        return "relay"
    if listen_rights.switch_on():
        return "active"
    return "waiting" if saved_on else "off"


def _placeholder(grant: dict[str, Any], bot: object, conversation: object) -> bool:
    """Whether *conversation* is the stand-in a rules entry stores for an older build."""
    from kiro_crew.channel_host.listening import placeholder

    return "listen" in grant and conversation == placeholder(str(bot))


def connections_for(
    servers: dict[str, Any],
    bot: str,
    slug: str,
    state_dir: Path,
    applied: dict[str, str],
    denied: frozenset[str] = frozenset(),
    shared: dict[str, dict[str, Any]] | None = None,
    listening: Callable[[str], bool] = lambda server: True,
    held: dict[str, str] | None = None,
    held_by: dict[str, str] | None = None,
    relay: bool = False,
    saved_on: bool = False,
) -> list[dict[str, Any]]:
    """What the Bots page shows for Bot *bot*: every entry given to it. Blocking.

    Never a token: each secret field reads as ``has_<id>``, true when the entry
    references one. ``restart_needed`` is true until the host runs the entry as it
    is now: no key file for the Bot, a server the host says does not listen
    (*listening*, ``boot.server_listening``; left out, the key file alone is read),
    or an entry that differs from the one the
    running host last read (*applied*, ``boot.config_applied``: at its start, and at
    each ``boot.apply_config`` since). A respawn of a server rewrites its key file
    but still runs the entry the host read, and an entry written by hand since is
    not that one, so neither the key file's age nor a clock says anything here.
    ``valid`` is whether the host takes this bot of the entry, ``real`` whether the
    entry talks to the chat app itself (``CHANNEL_REAL=1``). An entry that stores
    Slack listening rules (``listen``) also reads ``listen_rules`` true and
    ``listen_state`` (:func:`_listen_state`; *relay* is the Slack transport, *saved_on*
    the switch as saved now). ``denied`` is true
    for an entry the ``channels`` policy denied at that read (*denied*,
    ``boot.config_denied``): a restart does not start it, so it never reads as
    needing one.

    An entry the host runs with others as one server (*shared*,
    ``boot.config_shared``) reads that server's name as ``server``, while ``entry``
    stays its own configured name across a join or split, with ``shared_with``
    (the other Bots on it) and ``direct_messages`` (the Bot that takes them, "" for
    none). One the host did not start reads ``refused`` (why), ``refused_bot`` and
    ``refused_conversation``; ``refused_second`` also names the second participant
    when this entry holds neither. It needs no restart until it is saved again.

    ``held`` is why the host held the entry back at that read (*held*,
    ``boot.config_held``): its app's preview is off, or the built-in WeCom uses the
    same bot. ``taken_over`` is true when the entry's server stopped because another
    connection took its WeCom bot over, ``credentials_rejected`` when WeCom refused
    its Bot ID or Secret (its ``status.json``); a restart clears either.
    ``unreachable`` is true while a WeCom or Slack server has not reached its chat app
    for a minute; its next good connection clears it.
    """
    from kiro_crew.channel_host.host import server_dir

    out: list[dict[str, Any]] = []
    for name, raw in sorted(servers.items()):
        if not isinstance(raw, dict):
            continue
        bots = raw.get("bots")
        if not isinstance(bots, dict):
            continue
        for key, b in bots.items():
            if not isinstance(b, dict) or b.get("bot") != bot:
                continue
            kind = str(raw.get("channel_type") or name)
            ct = CHANNEL_TYPES.get(kind)
            raw_env = raw.get("env")
            env: dict[str, Any] = raw_env if isinstance(raw_env, dict) else {}
            managed = own_grant(raw, kind, slug) and (
                name == _safe_server(kind, slug) or kind == "wecom"
            )
            spec = parse_server(name, raw)
            raw_senders = b.get("allow_senders")
            senders: list[Any] = raw_senders if isinstance(raw_senders, list) else []
            valid = spec is not None and any(sb.name == key for sb in spec.bots)
            group = (shared or {}).get(name)
            refused = str(group["refused"]) if group else ""
            current = applied.get(name) == entry_fingerprint(raw)
            held_why = (held or {}).get(name, "") if current else ""
            if not current:
                # Written since the host read it: what the host said is the old entry's.
                group, refused = None, ""
            runs = current and _running(
                state_dir, str(group["server"]) if group else name, str(key), listening
            )
            row: dict[str, Any] = {
                "entry": name,
                # The server that runs the entry: its own, or the one it shares.
                "server": str(group["server"]) if group and not refused else name,
                "channel_type": kind,
                "managed": managed,
                "valid": valid,
                # As ``boot`` reads it: without it every sender's message asks.
                # shortcut: a hand-written command that hands the host no secret asks
                # too and still reads true; read the running server's if one is seen.
                "real": spec is not None and spec.env.get("CHANNEL_REAL") == "1",
                # A hand-written entry may hold anything here; the host skips it.
                "allow_senders": [s for s in senders if isinstance(s, str)],
                # The conversations the Bot listens in; empty is every conversation.
                # Only a list the host took is returned: that one is within its bounds.
                # A rules entry's placeholder (``listening.placeholder``) names no
                # conversation, so the page never shows it as one.
                "allow_conversations": (
                    [c for c in b.get("allow_conversations", []) if not _placeholder(b, key, c)]
                    if valid
                    else []
                ),
                # The owner's own id on the app, "" when unset or not a string.
                "owner_id": b.get("owner_id") if isinstance(b.get("owner_id"), str) else "",
                "denied": name in denied,
                "held": held_why,
                # A refused entry waits for a save, not a restart: the same entries
                # are refused again. So does a held one: its reason outlives a restart.
                "restart_needed": name not in denied
                and not held_why
                and (not current or not (refused or runs)),
            }
            if "listen" in b:
                # The entry stores listening rules: the page offers no list edit, which
                # would replace them (``listen_rules_kept``). Absent for a legacy entry.
                row["listen_rules"] = True
                row["listen_state"] = _listen_state(spec, key, relay, saved_on)
            # The server's own word counts only for the entry the host applied, while
            # its server runs: a file an earlier run left says nothing about this one.
            status = (
                _status(server_dir(state_dir, row["server"]), ct.statuses)
                if runs and ct is not None and ct.statuses
                else {}
            )
            stopped = str(status.get("state") or "")
            if ct is not None and kind == "wecom":
                row["refused_senders"] = _refused(status, ct.user_id, row["allow_senders"])
            if held_why == "same_bot_twice":
                # The Bot whose entry runs on this bot id, for the row's words.
                # The Bot of the entry the host found on this bot id as it runs it,
                # named by its entry when that names no Bot.
                holder = (held_by or {}).get(name, "")
                row["held_by"] = (grant_bot(servers.get(holder)) or holder) if holder else ""
            row["taken_over"] = stopped == "taken_over"
            row["credentials_rejected"] = stopped == "credentials_rejected"
            row["unreachable"] = stopped == "unreachable"
            # Until WeCom answers this start's first subscribe, not "Connected".
            row["connecting"] = stopped == "connecting"
            # An inbox it kept cannot be read: nothing is taken in until it can.
            row["inbox_unreadable"] = stopped == "inbox_unreadable"
            # Its Bot ID changed in place: it needs a new entry, so it never starts.
            row["bot_id_changed"] = stopped == "bot_id_changed"
            if group:
                row["shared_with"] = list(group["with"])
                row["direct_messages"] = str(group["direct"])
                row["refused"] = refused
                # Two Bots of this one entry that clash: each names the other.
                mate = (group.get("others") or {}).get(bot)
                row["refused_bot"] = str(mate or group["other"])
                row["refused_second"] = "" if mate else str(group.get("second", ""))
                row["refused_conversation"] = str(group["conversation"])
            for field in ct.secrets if ct else ():
                row[f"has_{field.id}"] = str(env.get(field.env, "")).startswith("secret://")
            # The host's own test for an entry it skips on Socket Mode (boot.py): a
            # Bots-page entry with neither both tokens nor a credentials file.
            row["needs_tokens"] = managed and spec is not None and lacks_own_app(spec)
            out.append(row)
    return out


def grant_bot(raw: Any) -> str:
    """The Bot a ``channel_servers.servers`` entry *raw* is given to, "" for none.
    A hand-written entry may hold anything, so every level is checked."""
    bots = raw.get("bots") if isinstance(raw, dict) else None
    for grant in bots.values() if isinstance(bots, dict) else ():
        if isinstance(grant, dict) and isinstance(grant.get("bot"), str) and grant["bot"]:
            return grant["bot"]
    return ""


def _status(folder: Path, statuses: frozenset[str]) -> dict[str, Any]:
    """The ``status.json`` of the running server in *folder* (``kirocrew_channel_wecom``,
    ``kirocrew_channel_slack.status``). Its ``state`` is why it is not talking to its chat
    app: ``taken_over``, ``credentials_rejected`` or ``unreachable`` (while it keeps
    retrying), "" once the chat app accepted it; ``refused_senders`` the last sender ids
    it refused. Only a state in *statuses* (``ChannelType.statuses``) counts; a file that
    is missing or cannot be read reads ``connecting`` where the app's server writes it.
    shortcut: a state an earlier start left counts until this start replaces it;
    upgrade by reading only a state this child start wrote."""
    try:
        raw = json.loads((folder / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    if not isinstance(raw, dict):
        return {"state": "connecting" if "connecting" in statuses else ""}
    state = raw.get("state")
    return raw if isinstance(state, str) and state in statuses else {**raw, "state": ""}


#: The most refused senders a row names, as the server keeps them.
REFUSED_SHOWN = 5


def _refused(
    status: dict[str, Any], user_id: re.Pattern[str], listed: list[str]
) -> list[dict[str, Any]]:
    """The refused senders *status* names that are still not *listed*, as ``{"id", "at"}``
    (epoch seconds), each id of the chat app's shape: the file is the server's, so it is
    checked again."""
    raw = status.get("refused_senders")
    out: dict[str, float] = {}
    for item in raw if isinstance(raw, list) else []:
        sender = item.get("id") if isinstance(item, dict) else None
        at = item.get("at") if isinstance(item, dict) else None
        if not isinstance(sender, str) or not user_id.fullmatch(sender) or sender in listed:
            continue
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            continue
        out.pop(sender, None)
        out[sender] = float(at)
    return [{"id": i, "at": at} for i, at in list(out.items())[-REFUSED_SHOWN:]]


def _safe_server(kind: str, slug: str) -> str:
    try:
        return server_name(kind, slug)
    except ChannelRequestError:
        return ""
