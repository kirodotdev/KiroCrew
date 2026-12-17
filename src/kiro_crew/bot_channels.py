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

Tokens live in the vault only, each save's under its own ``<rev>``; the entry holds
``secret://`` references, and a read never returns a token, only whether one is
stored. Pure functions: the route
(``dashboard/handlers/bot_channels.py``) does the I/O.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.channel_host.settings import (
    MAX_ALLOW_SENDERS,
    entry_fingerprint,
    parse_server,
    valid_name,
)

#: ``managed_by`` on an entry this module wrote. An entry without it is a hand-written
#: one: it is shown as such and never edited or removed from the Bots page.
MANAGED_BY = "bots_page"
_TOKEN_MAX = 500
SECRET_PREFIX = "secret://"


class ChannelRequestError(ValueError):
    """A request the route refuses with 400; ``code`` is the stable reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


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
    #: Set on every entry of this type.
    fixed_env: tuple[tuple[str, str], ...] = ()


CHANNEL_TYPES: dict[str, ChannelType] = {
    "slack": ChannelType(
        name="slack",
        module="kirocrew_channel_slack",
        secrets=(
            SecretField("bot_token", "SLACK_BOT_TOKEN", "xoxb-"),
            SecretField("app_token", "SLACK_APP_TOKEN", "xapp-"),
        ),
        user_id=re.compile(r"^[UWB][A-Z0-9]{2,30}$"),
        fixed_env=(("CHANNEL_REAL", "1"),),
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


def vault_prefix(server: str) -> str:
    """The start of every vault name this module stores for *server*."""
    return f"channel-{server}-"


def vault_name(server: str, field: SecretField, rev: str) -> str:
    """The vault name of *field*'s token as saved by the save *rev*.

    Each save stores under its own name, so a save that is then refused (a second
    tab's create, a hand-written entry) never replaces a token an entry runs on.
    """
    return f"{vault_prefix(server)}{field.id}-{rev}"


def secret_ref(name: str) -> str:
    return f"{SECRET_PREFIX}{name}"


def parse_request(kind: str, body: dict[str, Any], *, creating: bool) -> dict[str, Any]:
    """Validate a PUT body into ``{tokens, allow_senders}``.

    A token left out keeps the stored one; creating needs every token. Raises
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
            if creating:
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
    if not isinstance(senders, list) or not senders:
        raise ChannelRequestError("missing_allow_senders", "allow_senders needs at least one id")
    clean: list[str] = []
    for sender in senders:
        if not isinstance(sender, str) or not ct.user_id.match(sender.strip()):
            raise ChannelRequestError("invalid_allow_senders", "allow_senders holds a bad id")
        if sender.strip() not in clean:
            clean.append(sender.strip())
    if len(clean) > MAX_ALLOW_SENDERS:
        raise ChannelRequestError(
            "too_many_allow_senders", f"allow_senders holds more than {MAX_ALLOW_SENDERS} ids"
        )
    return {"tokens": tokens, "allow_senders": clean}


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
) -> dict[str, Any]:
    """The ``channel_servers.servers`` entry for Bot *bot* (slug *slug*) on *kind*.

    A token in *request* is referenced under this save's name (:func:`vault_name`
    with *rev*); a token left out keeps the reference *current* (the entry being
    edited) holds. Validated by the host's own parser, so the host never skips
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
            raise ChannelRequestError(f"missing_{field.id}", f"{field.id} is required")
        env[field.env] = kept
    # The host starts the server with a clean environment, so a gateway run from a
    # source checkout (its packages on PYTHONPATH, not installed) names where the
    # server package lives. Located without importing it: core never imports it.
    found = importlib.util.find_spec(ct.module)
    if found is not None and found.origin:
        env["PYTHONPATH"] = str(Path(found.origin).parent.parent)
    entry = {
        "command": [python or sys.executable, "-P", "-m", ct.module],
        "env": env,
        "account": slug,
        "channel_type": ct.name,
        "managed_by": MANAGED_BY,
        "updated_at": now,
        "bots": {slug: {"bot": bot, "allow_senders": list(request["allow_senders"])}},
    }
    if parse_server(server, entry) is None:  # pragma: no cover - a catalog bug, never input
        raise ChannelRequestError("invalid_entry", "the channel entry did not validate")
    return entry


def _running(state_dir: Path, server: str, bot: str) -> bool:
    """Whether the host runs *server* for *bot*: its key file exists."""
    from kiro_crew.channel_host.host import runtime_file

    # One key file per bot, written once the server listens and removed at stop.
    return runtime_file(state_dir, server, bot).is_file()


def connections_for(
    servers: dict[str, Any],
    bot: str,
    slug: str,
    state_dir: Path,
    applied: dict[str, str],
    denied: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """What the Bots page shows for Bot *bot*: every entry given to it. Blocking.

    Never a token: each secret field reads as ``has_<id>``, true when the entry
    references one. ``restart_needed`` is true until the host runs the entry as it
    is now: no key file for the Bot, or an entry that differs from the one the
    running host started with (*applied*, ``boot.config_applied``). A respawn of a
    server rewrites its key file but still runs the start-time entry, and a save
    made while the gateway was starting is not in that entry, so neither the key
    file's age nor a clock says anything here. ``valid`` is whether the host takes
    this bot of the entry. ``denied`` is true for an entry the ``channels`` policy
    denied when the gateway started (*denied*, ``boot.config_denied``): a restart
    does not start it, so it never reads as needing one.
    """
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
            managed = raw.get("managed_by") == MANAGED_BY and name == _safe_server(kind, slug)
            spec = parse_server(name, raw)
            raw_senders = b.get("allow_senders")
            senders: list[Any] = raw_senders if isinstance(raw_senders, list) else []
            row: dict[str, Any] = {
                "server": name,
                "channel_type": kind,
                "managed": managed,
                "valid": spec is not None and any(sb.name == key for sb in spec.bots),
                # A hand-written entry may hold anything here; the host skips it.
                "allow_senders": [s for s in senders if isinstance(s, str)],
                "denied": name in denied,
                "restart_needed": name not in denied
                and (
                    not _running(state_dir, name, str(key))
                    or applied.get(name) != entry_fingerprint(raw)
                ),
            }
            for field in ct.secrets if ct else ():
                row[f"has_{field.id}"] = str(env.get(field.env, "")).startswith("secret://")
            out.append(row)
    return out


def _safe_server(kind: str, slug: str) -> str:
    try:
        return server_name(kind, slug)
    except ChannelRequestError:
        return ""
