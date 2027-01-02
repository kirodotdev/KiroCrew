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

from kirocrew_channel_slack.socket_feed import message_update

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

#: What the server can use but the manifest leaves out, and what goes without it.
#: Reading every message of a private channel is a scope a workspace admin may
#: refuse, so a new app does not ask for it: an @mention there still arrives, as
#: ``app_mention``. An owner who adds both to the app in Slack gets them back.
#: Viewing the people in a workspace (``users:read``) is such a scope too: a person
#: is named from the profile on their own message, else keeps the id alone. A
#: reaction carries no profile, so without ``users:read`` its author cannot be told
#: from a bot, and reactions are not asked for either.
NOT_ASKED_SCOPES: dict[str, str] = {
    "groups:history": "private channels: messages with no @mention, and history reads",
    "users:read": "a name for a sender whose own message carried no profile",
    "reactions:read": "needs users:read to tell a person's reaction from a bot's",
}
NOT_ASKED_EVENTS: dict[str, str] = {
    "message.groups": "needs groups:history",
    "reaction_added": "needs reactions:read",
}

#: The scope Slack wants before it sends each ``message.*`` event.
MESSAGE_EVENT_SCOPE: dict[str, str] = {
    "message.channels": "channels:history",
    "message.groups": "groups:history",
    "message.im": "im:history",
    "message.mpim": "mpim:history",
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
    # A left-out scope the server stopped using must leave this list too.
    assert set(NOT_ASKED_SCOPES) <= needed
    assert _manifest_list("SLACK_CHANNEL_BOT_SCOPES") == needed - set(NOT_ASKED_SCOPES)


def test_the_manifest_subscribes_to_exactly_the_events_the_feed_handles():
    wanted: set[str] = set()
    for event in _handled_events():
        wanted |= EVENT_SUBSCRIPTIONS[event][0]
    assert _handled_events() == set(EVENT_SUBSCRIPTIONS)
    assert set(NOT_ASKED_EVENTS) <= wanted
    assert _manifest_list("SLACK_CHANNEL_BOT_EVENTS") == wanted - set(NOT_ASKED_EVENTS)


def test_every_message_event_the_manifest_subscribes_to_has_its_scope():
    # Slack refuses a manifest whose event lacks its scope.
    scopes = _manifest_list("SLACK_CHANNEL_BOT_SCOPES")
    for event in _manifest_list("SLACK_CHANNEL_BOT_EVENTS") & set(MESSAGE_EVENT_SCOPE):
        assert MESSAGE_EVENT_SCOPE[event] in scopes, event
    for event in set(NOT_ASKED_EVENTS) & set(MESSAGE_EVENT_SCOPE):
        assert MESSAGE_EVENT_SCOPE[event] in NOT_ASKED_SCOPES, event


def test_the_default_manifest_asks_for_no_users_scope_and_no_reactions():
    scopes = _manifest_list("SLACK_CHANNEL_BOT_SCOPES")
    assert not [s for s in scopes if s.startswith("users:")]
    # users.info falls back to the id; a second method that needs the scope must
    # not ride in on that exemption.
    assert [m for m in sorted(_server_methods()) if "users:read" in METHOD_SCOPES[m]] == [
        "users.info"
    ]
    assert "reactions:read" not in scopes
    assert "reaction_added" not in _manifest_list("SLACK_CHANNEL_BOT_EVENTS")
    # Posting a reaction of its own needs no read scope.
    assert "reactions:write" in scopes


def test_the_default_manifest_reads_no_private_channel_history_and_has_no_user_scope():
    assert "groups:history" not in _manifest_list("SLACK_CHANNEL_BOT_SCOPES")
    assert "message.groups" not in _manifest_list("SLACK_CHANNEL_BOT_EVENTS")
    oauth = re.search(r"oauth_config: \{ scopes: \{(.*?)\} \}", MANIFEST.read_text("utf-8"))
    assert oauth is not None, "oauth_config not found"
    assert re.findall(r"(\w+):", oauth.group(1)) == ["bot"]


def test_a_private_channel_mention_is_delivered_without_a_message_event():
    # What Slack sends an app that holds app_mentions:read and not groups:history.
    event = {
        "type": "app_mention",
        "channel": "G1",
        "user": "U1",
        "ts": "1.2",
        "text": "<@UBOT> hi",
    }
    got = message_update(event, "UBOT")
    assert got is not None
    assert got[1]["kind"] == "message" and got[1]["mentions_bot"] is True
    assert got[1]["conversation"] == "G1"


def test_the_manifest_asks_for_no_agent_session_scope():
    # The server's agent-session tools turn on only when the install holds this.
    assert "assistant:write" not in _manifest_list("SLACK_CHANNEL_BOT_SCOPES")
