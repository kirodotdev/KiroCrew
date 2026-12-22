"""The Bots page's Slack app manifest asks for exactly what the Slack server uses.

The manifest's owner is ``website/src/pages/members/slackChannelManifest.ts``. This
test reads its two lists as text and checks them against the Slack Web API methods
the server package calls and the Socket Mode events it handles, so a method or an
event added to the server without its scope (or a scope the server stopped needing)
fails here instead of in a person's first Slack setup.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SERVER = REPO / "src" / "kirocrew_channel_slack"
MANIFEST = REPO / "website" / "src" / "pages" / "members" / "slackChannelManifest.ts"

#: Each Slack Web API method the server calls, and the bot scopes it needs.
#: ``search.messages`` is offered only against the fake Slack (real Slack refuses
#: it for a bot token), and ``auth.test`` needs no scope.
METHOD_SCOPES: dict[str, frozenset[str]] = {
    "auth.test": frozenset(),
    "chat.postMessage": frozenset({"chat:write"}),
    "chat.postEphemeral": frozenset({"chat:write"}),
    "chat.update": frozenset({"chat:write"}),
    # A channel's or DM's name. A private channel or group DM needs groups:read /
    # mpim:read, which the manifest does not ask for: those keep their id alone.
    "conversations.info": frozenset({"channels:read", "im:read"}),
    "conversations.history": frozenset(
        {"channels:history", "groups:history", "im:history", "mpim:history"}
    ),
    "conversations.replies": frozenset(
        {"channels:history", "groups:history", "im:history", "mpim:history"}
    ),
    "files.info": frozenset({"files:read"}),
    # slack_sdk's files_upload_v2: files.getUploadURLExternal, then
    # files.completeUploadExternal.
    "files.uploadV2": frozenset({"files:write"}),
    "reactions.add": frozenset({"reactions:write"}),
    "search.messages": frozenset(),
    # Listed for the start window: public channels and DMs (socket_feed.SEED_TYPES).
    "users.conversations": frozenset({"channels:read", "im:read"}),
    "users.info": frozenset({"users:read"}),
}

#: Each event type the Socket Mode feed handles, as manifest events and the scopes
#: those events need.
EVENT_SUBSCRIPTIONS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "message": (
        frozenset({"message.channels", "message.groups", "message.im", "message.mpim"}),
        frozenset({"channels:history", "groups:history", "im:history", "mpim:history"}),
    ),
    "app_mention": (frozenset({"app_mention"}), frozenset({"app_mentions:read"})),
    "reaction_added": (frozenset({"reaction_added"}), frozenset({"reactions:read"})),
}

_METHOD_LITERAL = re.compile(
    r"\"((?:auth|chat|conversations|files|reactions|search|users)\.[A-Za-z]+)\""
)
_SDK_CALL = re.compile(r"\.((?:auth|chat|conversations|files|reactions|search|users)_[a-z0-9_]+)\(")


def _server_methods() -> set[str]:
    found: set[str] = set()
    for path in SERVER.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        found.update(_METHOD_LITERAL.findall(text))
        for call in _SDK_CALL.findall(text):
            family, _, rest = call.partition("_")
            head, *tail = rest.split("_")
            found.add(f"{family}.{head}" + "".join(t.capitalize() for t in tail))
    return found


def _handled_events() -> set[str]:
    text = (SERVER / "socket_feed.py").read_text(encoding="utf-8")
    return {e for e in EVENT_SUBSCRIPTIONS if re.search(rf"\"{re.escape(e)}\"", text)}


def _manifest_list(name: str) -> set[str]:
    text = MANIFEST.read_text(encoding="utf-8")
    block = re.search(rf"export const {name} = \[(.*?)\] as const", text, re.S)
    assert block is not None, f"{name} not found in {MANIFEST.name}"
    return set(re.findall(r"'([^']+)'", block.group(1)))


def test_every_server_method_has_a_known_scope():
    unknown = _server_methods() - set(METHOD_SCOPES)
    assert not unknown, f"add the bot scopes these Slack methods need: {sorted(unknown)}"


def test_the_manifest_asks_for_exactly_the_scopes_the_server_uses():
    needed: set[str] = set()
    for method in _server_methods():
        needed |= METHOD_SCOPES[method]
    for event in _handled_events():
        needed |= EVENT_SUBSCRIPTIONS[event][1]
    assert _manifest_list("SLACK_CHANNEL_BOT_SCOPES") == needed


def test_the_manifest_subscribes_to_exactly_the_events_the_feed_handles():
    wanted: set[str] = set()
    for event in _handled_events():
        wanted |= EVENT_SUBSCRIPTIONS[event][0]
    assert _handled_events() == set(EVENT_SUBSCRIPTIONS)
    assert _manifest_list("SLACK_CHANNEL_BOT_EVENTS") == wanted


def test_the_manifest_asks_for_no_agent_session_scope():
    # The server's agent-session tools turn on only when the install holds this.
    assert "assistant:write" not in _manifest_list("SLACK_CHANNEL_BOT_SCOPES")
