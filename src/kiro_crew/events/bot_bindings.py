"""The owner's approval of one MCP server as an event source of one Bot: its binding.

Behind ``mcp_gateway.event_subscriptions.bot_bindings`` (off by default). While it is on,
a row a Bot owns (``bot_rows``) is made only with its owner's approval, and the owner's
own subscribe call is that approval: the row keeps, in its ``source``, a pin of what the
server is (a fingerprint of its command and one of its env, never an env value) and of
its event type's ``events/list`` entry. With the row's ``bot_id``, server and event, the
pin is the binding. It is checked before every request for the row, so a row whose server
now differs in any of those pauses with the part that differs, and wakes nobody. The pause
is kept in the row's state: it stays also once the source is put back, until the owner's
next subscribe of that row, which resumes it when the source matches the pin again. A
subscribe never approves a changed source again: it is refused, and the pin and the
pause stay. The pin goes with its row, so the owner accepts a changed source by
cancelling the row and subscribing again.

A binding grants nothing: no tool, no mount and no policy answer. What the Bot's own
chat may call on the server is still its agent's configuration.

A binding listens apart from the Bot's chats: its rows poll through one holder of its
own, keyed :func:`holder_key` with the server, whose Register is built by the gateway
(``mcp_gateway.binding_sources``), never borrowed from a chat's live stub. So two chats of
one Bot share one holder, and listening needs no chat to run. The policy is still asked
as the row's approver (:func:`subject`), whose session key tells the surface.

With ``mcp_gateway.event_subscriptions.bot_user_servers`` also on (off by default), a Bot
may bind a server its own chat does not have at all, only in its owner's own turn, and
only one the owner defined in the user-level MCP configuration
(``binding_sources.user_launch``). Such a row's pin says :data:`VIA_USER`, and the check
before each of its polls asks that configuration again: a server that left it pauses the
row with :data:`USER_PART`. While that switch is off such a row waits with zero wakes,
from where it was, and goes on once it is on again.

The pin and the pause are keys in the row's existing JSON, written with the row in one
store transaction, so the store's version does not change and a build without bindings
opens the store and reads the row as any other.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any, Optional

#: The launch of (session, server) now: ``{"command": fp, "env": fp}``, with ``"stale"``
#: when the program the holder runs is not the configured one yet; None when it cannot be
#: read now.
LaunchOf = Callable[[str, str], Awaitable[Optional[dict[str, str]]]]

#: The parts of a pin, in the words a refusal or a pause uses.
PARTS = (("command", "command"), ("env", "env"), ("schema", "events/list schema"))
#: The part of an event the server lists no more.
GONE_PART = "event"
#: The part of a server its Bot's chat does not have that left the user-level config.
USER_PART = "user-level MCP configuration"
#: Why a row on a server its Bot's chat lacks waits while a switch is off.
REACH_OFF = "it waits: a Bot listening to a server its chat lacks is off"
#: The pin key, and its value, of a source bound without the Bot's chat having it.
VIA, VIA_USER = "via", "user"
#: The session key prefix of a binding's own holder (:func:`holder_key`).
HOLDER_PREFIX = "event-binding:"
#: The name part of a read's own holder key (``holder_key(READ_PREFIX + token)``): one
#: read, no Bot's binding, no row.
READ_PREFIX = "read-"
#: The key of a row's state that holds its pause; the store keeps a paused row's health and
#: reason through every other write (``events.local`` reads this one constant).
PAUSED = "pin_paused"
#: Why a server whose running env cannot be shown to be the declared one is refused.
UNPROVEN = (
    "{server!r} runs in a backend of its own, or its env holds a secret, so Kiro Crew "
    "cannot tell which env the running server loaded; a Bot can listen to it once its "
    "source is held apart from the Bot's chat. Until then, use a server with no secret "
    "in its env that the gateway runs shared"
)


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def launch_pin(register: dict[str, Any]) -> Optional[dict[str, str]]:
    """The pin of a launch from its Register fields (``stub_register._launch_fields``)
    and ``declared_env_hash`` (``holder_launch.launch_now``), which are hashes already: no
    env value is kept. None when one is missing."""
    command, work_dir = register.get("command_args_hash"), register.get("work_dir")
    env, declared = register.get("effective_env_hash"), register.get("declared_env_hash")
    if not all(isinstance(v, str) and v for v in (command, work_dir, env, declared)):
        return None
    return {"command": fingerprint([command, work_dir]), "env": fingerprint([env, declared])}


def schema_pin(entry: dict[str, Any]) -> str:
    """The pin of one ``events/list`` entry: its name, delivery and ``inputSchema``."""
    return fingerprint({k: entry.get(k) for k in ("name", "delivery", "inputSchema")})


def pin_of(row: dict[str, Any]) -> Optional[dict[str, str]]:
    """The pin *row* was made under, else None (a row with no binding)."""
    pin = row["source"].get("pin")
    return pin if isinstance(pin, dict) else None


def holder_key(bot_id: str) -> str:
    """The session key the holder of Bot *bot_id*'s bindings registers as: one per Bot,
    and with the server one per binding. No chat has it, and only the gateway sends it."""
    return HOLDER_PREFIX + bot_id


def bot_of_key(session_key: str) -> str:
    """The ``bot_id`` a :func:`holder_key` names, else ``""``."""
    return session_key[len(HOLDER_PREFIX) :] if session_key.startswith(HOLDER_PREFIX) else ""


def holder_of(row: dict[str, Any]) -> str:
    """The session key *row* polls through while the switch is on: its binding's holder
    for a Bot's pinned row, else the session that made it."""
    owner = row["source"].get("owner")
    if isinstance(owner, str) and owner and pin_of(row) is not None:
        return holder_key(owner)
    return str(row["made_by"])


def subject(row: dict[str, Any]) -> str:
    """The session key the policy is asked as for *row*: its approver, the session that
    made it, whose key names the surface (``sel._infer_source``). Never a holder key,
    which names no surface."""
    return str(row["made_by"])


def via_user(row: dict[str, Any]) -> bool:
    """Whether *row* was bound to a server its Bot's chat did not have."""
    pin = pin_of(row)
    return bool(pin is not None and pin.get(VIA) == VIA_USER)


def differs(pin: dict[str, Any], now: dict[str, Any]) -> str:
    """The first part of *now* that differs from *pin*, in words, or ``""``. A part *now*
    does not hold (a schema not read this time) is not compared."""
    for key, word in PARTS:
        if key in now and pin.get(key) != now[key]:
            return word
    return ""


def refusal(part: str, server: str) -> str:
    """Why a subscribe of a changed source is refused, naming the part, never a value."""
    return (
        f"the {part} of {server!r} changed since the owner approved it for this Bot, so this "
        "subscription is paused; to go on, cancel it and subscribe again, from any of the "
        "Bot's chats"
    )


def pause_text(part: str, server: str) -> str:
    return (
        f"Paused: the {part} of {server!r} is not what the owner approved for this Bot. "
        "To go on, the owner cancels this subscription and subscribes again, from any of "
        "the Bot's chats. Once it is put back, subscribing again from the chat that made it "
        "also resumes it"
    )


#: Why a server the gateway does not serve for the Bot's chat is refused.
#: Why a Bot's subscription to a remote (url) server is refused, or waits, while the
#: switch is on: a pin reads a launch on this machine, and a url server has none.
REMOTE = (
    "{server!r} is a remote server. A pin covers only servers this Kiro Crew runs on its "
    "own machine, so while mcp_gateway.event_subscriptions.bot_bindings is on in "
    "config.json, a Bot cannot listen to it. Trying again or restarting will not help; it "
    "works again with that switch off"
)
UNSERVED = (
    "{server!r} is not run through the Kiro Crew gateway for this Bot's chat now (a server "
    "set up in the global MCP file whose env holds a secret is left to the chat's own "
    "engine), so Kiro Crew cannot tell what it runs; a Bot can listen to it once the "
    "gateway runs it, for example with no secret in its env"
)


async def _unknown(server: str) -> Any:
    return None


async def _not_saved(session_key: str, server: str) -> bool:
    return False


def _off() -> bool:
    return False


class BotBindings:
    """How a launch is read now, whether the switches are on, and whether a server is still
    one the owner defined in the user-level configuration."""

    def __init__(
        self,
        launch_of: LaunchOf,
        on: Callable[[], bool],
        user_source: Callable[[str], Awaitable[Any]] = _unknown,
        register_saved: Callable[[str, str], Awaitable[bool]] = _not_saved,
        users_on: Callable[[], bool] = _off,
    ) -> None:
        self.launch_of = launch_of
        #: Whether the switch is on now: off, no row is pinned, checked or refused.
        self.on = on
        #: Whether a Bot may reach a user-level server its chat does not have now
        #: (``event_subscriptions.bot_user_servers``); it counts only while :attr:`on`.
        self.users_on = users_on
        #: The pin of a server's launch in the owner's user-level configuration, when it
        #: is one a Bot may bind without its chat having it (``binding_sources.user_pin``);
        #: False when it is not, None while that cannot be read.
        self.user_source = user_source
        #: Whether a Register is saved for (session key, server) now, under today's
        #: conditions. A binding's row keeps its approver's saved Register until then.
        self.register_saved = register_saved
