"""Discord command parsing.

Text commands use ``!`` because Discord's client swallows bare ``/`` messages
into its slash-command UI; ``/`` forms are also accepted (Telegram parity) and
the same names are published as real slash commands. ``!queue`` / ``!steer``
override ``messaging.queue_mode`` for one mid-turn message.

``COMMAND_SPEC`` is the single source behind both the ``!help`` card and the
published slash-command menu, so the two cannot drift apart. Per-conversation
state is the shared ``messaging.conversation.ConversationState``.
"""

from __future__ import annotations

from typing import Any

# The wire limits belong to the module that talks to the REST API and enforces
# them on whatever a caller hands it; the catalogue below builds rows against the
# same two so a description this module truncates and one the client truncates
# cannot disagree.
from kiro_crew.discord.client import (
    _APP_COMMAND_DESC_LIMIT,
    _APP_COMMAND_MESSAGE,
    _APP_COMMAND_NAME_RE,
)
from kiro_crew.messaging.conversation import ConversationState  # noqa: F401

# ── Command constants (each accepts ! and / prefixes) ──

_NEW_ALIASES = frozenset(("!new", "!start", "/new", "/start"))
_COMPACT_ALIASES = frozenset(("!compact", "/compact"))
_HELP_ALIASES = frozenset(("!help", "/help"))
_LINK_ALIASES = frozenset(("!link", "/link"))
_UNLINK_ALIASES = frozenset(("!unlink", "/unlink"))
_STOP_ALIASES = frozenset(("!stop", "!cancel", "/stop", "/cancel"))
# ``!session`` (singular) is a typo-safe alias, not a separate command. Without
# it the message falls through to the LLM as ordinary chat text, which reads as
# "the feature isn't installed" rather than "you typed it wrong" — and because
# parse_command matches only the FIRST token, a trailing phrase (e.g.
# "!session link to a certain session") resolves here too instead of being sent
# to the model.
_SESSIONS_ALIASES = frozenset(("!sessions", "/sessions", "!session", "/session"))
# ``!bots`` (plural) is a typo-safe alias for the same reason.
_BOT_ALIASES = frozenset(("!bot", "/bot", "!bots", "/bots"))
# ``!models`` (plural) is a typo-safe alias for the same reason.
_MODEL_ALIASES = frozenset(("!model", "/model", "!models", "/models"))
_STATUS_ALIASES = frozenset(("!status", "/status"))
# ``!agents`` (plural) is a typo-safe alias for the same reason.
_AGENT_ALIASES = frozenset(("!agent", "/agent", "!agents", "/agents"))
# Privacy modifiers, Slack's ``!temporary`` / ``!incognito`` with the same modes
# (``messaging/privacy_mode.py``). Read as a leading token, as Telegram reads its
# ``/temporary``: ``!temporary <msg>`` marks the conversation and answers <msg>.
_TEMPORARY_ALIASES = frozenset(("!temporary", "/temporary"))
_INCOGNITO_ALIASES = frozenset(("!incognito", "/incognito"))

_PREFIXES = ("!", "/")


def parse_command_argument(text: str) -> str:
    """Return the optional text following a Discord command token."""
    parts = text.strip().split(None, 1)
    return parts[1].strip() if len(parts) == 2 else ""


def after_bot_mention(text: str, bot_user_id: str) -> str:
    """Return *text* without the bot's own leading mention when a command token follows.

    Discord puts a mention in ``content`` as ``<@id>`` (``<@!id>`` for a
    nickname), and its composer places it first, so ``@Bot !stop`` arrives as
    ``<@id> !stop``. Only the bot's own id, only as the very first token, and
    only when a ``!``/``/`` token follows: the result then reads exactly like
    the bare command. Any other text comes back unchanged.
    """
    if not bot_user_id:
        return text
    head = text.lstrip()
    for mention in (f"<@{bot_user_id}>", f"<@!{bot_user_id}>"):
        if head.startswith(mention):
            rest = head[len(mention) :].lstrip()
            return rest if rest.startswith(_PREFIXES) else text
    return text


def parse_command(text: str) -> str | None:
    """Return the command name for *text*, or None when it is not a command.

    One of 'new', 'compact', 'model', 'agent', 'temporary', 'incognito',
    'status', 'sessions', 'bot', 'link', 'unlink', 'stop', 'help'.
    """
    stripped = text.strip()
    if not stripped.startswith(_PREFIXES):
        return None
    # Prefix-led after a strip, so the first token always exists.
    cmd = stripped.split()[0].lower()
    if cmd in _NEW_ALIASES:
        return "new"
    if cmd in _COMPACT_ALIASES:
        return "compact"
    if cmd in _LINK_ALIASES:
        return "link"
    if cmd in _UNLINK_ALIASES:
        return "unlink"
    if cmd in _SESSIONS_ALIASES:
        return "sessions"
    if cmd in _BOT_ALIASES:
        return "bot"
    if cmd in _MODEL_ALIASES:
        return "model"
    if cmd in _AGENT_ALIASES:
        return "agent"
    if cmd in _TEMPORARY_ALIASES:
        return "temporary"
    if cmd in _INCOGNITO_ALIASES:
        return "incognito"
    if cmd in _STATUS_ALIASES:
        return "status"
    if cmd in _HELP_ALIASES:
        return "help"
    if cmd in _STOP_ALIASES:
        return "stop"
    return None


_QUEUE_ALIASES = frozenset(("!queue", "/queue"))
_STEER_ALIASES = frozenset(("!steer", "/steer"))


def parse_mid_turn_override(text: str) -> tuple[str | None, str]:
    """Detect a per-message mid-turn override.

    ``!queue <msg>`` forces the message to be queued (answered after the current
    turn); ``!steer <msg>`` forces it to steer the running turn. Each overrides
    the global ``messaging.queue_mode`` for THIS message only. Returns
    ``(mode, rest)`` with the directive stripped -- ``mode`` is ``"queue"`` or
    ``"steer"`` -- or ``(None, text)`` when there is no directive (or the
    directive carries no message body, e.g. a bare ``!queue``).
    """
    parts = text.lstrip().split(None, 1)
    if len(parts) != 2:  # needs a directive AND a message body
        return None, text
    cmd, rest = parts[0].lower(), parts[1]
    if cmd in _QUEUE_ALIASES:
        return "queue", rest
    if cmd in _STEER_ALIASES:
        return "steer", rest
    return None, text


def is_bare_mid_turn_override(text: str) -> bool:
    """True for a lone ``!queue`` / ``!steer`` carrying no message body.

    Those two are message PREFIXES, not standalone commands, so the bare token
    matches neither :func:`parse_command` nor :func:`parse_mid_turn_override` and
    would otherwise reach the model as ordinary chat text -- the user sees an
    answer to the literal string "!queue" instead of being told they left the
    message off. Mirrors the Telegram parser of the same name; Discord has no
    ``@BotUsername`` suffix to strip, so the token is matched as typed.
    """
    parts = text.strip().split()
    return len(parts) == 1 and parts[0].lower() in (_QUEUE_ALIASES | _STEER_ALIASES)


# ── Command catalogue (help card + slash-command menu) ──

#: Ordered ``(command, description)`` rows for both the ``!help`` card and the
#: slash-command menu. Names carry no prefix (the bulk-overwrite payload rejects
#: one); descriptions stay under Discord's 100-character ceiling.
#:
#: ``queue`` and ``steer`` are absent: they are message PREFIXES, and a menu tap
#: sends the bare token with no body to act on. The card's footer documents them.
COMMAND_SPEC: tuple[tuple[str, str], ...] = (
    ("new", "Start a fresh conversation"),
    ("compact", "Compress the context when it gets long"),
    ("model", "Choose the model from a list"),
    ("agent", "Show the agent, or switch it by name"),
    ("temporary", "This conversation reads and saves no memory"),
    ("incognito", "This conversation may read memory but saves nothing"),
    ("status", "Show gateway runtime stats and the approval mode"),
    ("sessions", "Continue a recent or matching session here (owner only)"),
    ("bot", "Talk to one of your Bots here, in its own thread (owner only)"),
    ("link", "Resume mirroring dashboard replies here (on by default)"),
    ("unlink", "Stop mirroring dashboard replies here"),
    ("stop", "Stop the current reply and clear the queue"),
    ("help", "Show the command list"),
)

# Discord application-command wire constants. CHAT_INPUT is the slash-command
# type; STRING is the only option type needed because every argument here is
# free text or a fixed choice.
_APP_COMMAND_CHAT_INPUT = 1
_APP_OPTION_STRING = 3
_APP_CONTEXT_GUILD = 0
_APP_CONTEXT_BOT_DM = 1

#: Where each command is offered: an approved guild thread and the bot DM.
#: ``contexts`` supersedes the deprecated ``dm_permission``, which is therefore
#: never emitted.
_APP_COMMAND_CONTEXTS = (_APP_CONTEXT_GUILD, _APP_CONTEXT_BOT_DM)

#: The message command (right-click a message -> Apps), Slack's message shortcut.
#: A message command's name is what the menu shows, so unlike a slash name it may
#: hold capitals and spaces (still at most 32 characters), and it carries no
#: description. Discord allows at most 5 per app. The dispatcher matches it by
#: :data:`MESSAGE_COMMAND_KEY`, the name as the gateway lowercases it.
MESSAGE_COMMAND_NAME = "Ask Kiro about this"
MESSAGE_COMMAND_KEY = MESSAGE_COMMAND_NAME.lower()

#: Option rows for the commands that take an argument, keyed by command name;
#: a command absent here takes none. Option names obey the same
#: ``[a-z0-9_-]{1,32}`` rule as a command name and descriptions the same
#: 100-character ceiling, and a choice list may hold at most 25 entries. A
#: ``value`` is what comes back in ``DiscordInteraction.options``, so it has to
#: be a token the ``!`` text handlers already accept: the slash and text paths
#: share one parser.
#:
#: ``autocomplete`` makes Discord ask for matches as the user types (an
#: interaction of type 4, answered in ``transport_dispatch_interactions``). It
#: suggests; it does not restrict, so a typed value still reaches the same
#: handler and is checked there.
_COMMAND_OPTIONS: dict[str, tuple[dict[str, Any], ...]] = {
    "model": (
        {
            "type": _APP_OPTION_STRING,
            "name": "name",
            "description": "The model to switch to; leave empty for the list",
            "required": False,
            "autocomplete": True,
        },
    ),
    "agent": (
        {
            "type": _APP_OPTION_STRING,
            "name": "name",
            "description": "The agent to switch to, or default",
            "required": False,
            "autocomplete": True,
        },
    ),
    "sessions": (
        {
            "type": _APP_OPTION_STRING,
            "name": "query",
            "description": "Match a session by title or slot name",
            "required": False,
            "autocomplete": True,
        },
    ),
    "bot": (
        {
            "type": _APP_OPTION_STRING,
            "name": "name",
            "description": "Match a Bot by its name",
            "required": False,
            "autocomplete": True,
        },
    ),
}


def _option_payload(option: dict[str, Any]) -> dict[str, Any]:
    """Copy one option row, choices included.

    The table is module state shared by every call, so the payload hands out
    copies: a caller that adjusts a row in place would otherwise change what
    every later registration sends.
    """
    row = dict(option)
    choices = row.get("choices")
    if choices:
        row["choices"] = [dict(choice) for choice in choices]
    return row


def application_command_payload() -> list[dict[str, Any]]:
    """``COMMAND_SPEC`` shaped as Discord's bulk-overwrite command array, then
    the :data:`MESSAGE_COMMAND_NAME` message command.

    The array is the whole global command set for
    ``PUT /applications/{id}/commands``. Slash rows that break Discord's own
    constraints (name ``[a-z0-9_-]{1,32}``, non-empty description) are skipped
    rather than sent, because Discord rejects the ENTIRE array on one bad row:
    a single malformed entry would otherwise cost the user every slash command.
    """
    rows: list[dict[str, Any]] = []
    for name, desc in COMMAND_SPEC:
        if not _APP_COMMAND_NAME_RE.match(name) or not desc:
            continue
        row: dict[str, Any] = {
            "name": name,
            "description": desc[:_APP_COMMAND_DESC_LIMIT],
            "type": _APP_COMMAND_CHAT_INPUT,
            "contexts": list(_APP_COMMAND_CONTEXTS),
        }
        options = _COMMAND_OPTIONS.get(name)
        if options:
            row["options"] = [_option_payload(opt) for opt in options]
        rows.append(row)
    # Its own row: the slash-name rule above would drop a name with spaces.
    rows.append(
        {
            "name": MESSAGE_COMMAND_NAME,
            "type": _APP_COMMAND_MESSAGE,
            "contexts": list(_APP_COMMAND_CONTEXTS),
        }
    )
    return rows


_HELP_HEADER = "🦞 **Kiro Crew — Discord**"
_HELP_FOOTER = (
    "`!temporary <msg>` / `!incognito <msg>` — make this conversation private, "
    "then answer <msg>\n"
    "\n"
    "While a reply is running, prefix a message to control it:\n"
    "`!queue <msg>` — answer it after the current turn\n"
    "`!steer <msg>` — fold it into the running turn now\n"
    "\n"
    "Just send a message to chat. Replies stream in real-time."
)


def _usage(name: str) -> str:
    """Render one command's invocation with its argument placeholders.

    Placeholders come from the same option table the slash registration uses, so
    an argument cannot appear in the menu and be missing from the card.
    """
    parts = [f"!{name}"]
    for opt in _COMMAND_OPTIONS.get(name, ()):
        arg = str(opt["name"])
        parts.append(f"<{arg}>" if opt.get("required") else f"[{arg}]")
    return " ".join(parts)


def build_help_text() -> str:
    """Render the ``!help`` card from :data:`COMMAND_SPEC`.

    The two accepted prefixes are named once in the heading instead of per row:
    every command takes either, and printing both forms on every row doubles the
    card's length for no added information.
    """
    lines = [_HELP_HEADER, "", "Commands (`!` or `/` — both prefixes work):"]
    lines += [f"`{_usage(name)}` — {desc}" for name, desc in COMMAND_SPEC]
    lines += ["", _HELP_FOOTER]
    return "\n".join(lines)


#: The shortest ``!``-token this module will read as a mistyped command. Two
#: characters and a leading LETTER, on top of Discord's own command-name grammar
#: (``_APP_COMMAND_NAME_RE``), are what keep prose out: a single character or a
#: leading digit is far more likely to be text than an attempted command.
_MIN_COMMAND_NAME_LEN = 2


def unknown_command_usage(text: str) -> str:
    """The usage reply for a command-shaped ``!token`` that names no command.

    ``""`` means "not a mistyped command" and the message runs as a turn.
    Without this, ``!sesions`` reaches the model, which reads as "the feature
    does not exist" rather than "you typed it wrong".

    A false positive costs a whole message, so it is narrow: only ``!`` (a
    ``/`` message that arrives is more likely a path, since Discord's client
    captures real slash commands), and a SHAPE test rather than a list of
    near-misses: a valid Discord command name, at least
    :data:`_MIN_COMMAND_NAME_LEN` long, starting with a letter. Known commands
    and ``!queue``/``!steer`` are matched by the real parsers first.
    """
    stripped = text.strip()
    if not stripped.startswith("!"):
        return ""
    token = stripped.split()[0]
    name = token[1:].lower()
    if (
        not _APP_COMMAND_NAME_RE.match(name)
        or len(name) < _MIN_COMMAND_NAME_LEN
        or not name[:1].isalpha()
    ):
        return ""
    if parse_command(token) is not None or token.lower() in (_QUEUE_ALIASES | _STEER_ALIASES):
        return ""
    # The escape hatch is named first: this is the one reply a user gets for a
    # message that was never a command, and it must tell them how to resend it.
    # Echoing the token back is safe because the shape check above admits only
    # ``[a-z0-9_-]``, so it carries no backtick, mention or credential syntax.
    return (
        f"❓ `{token}` isn't a command. To chat, send the message without the "
        f"leading `!`.\n\n{build_help_text()}"
    )
