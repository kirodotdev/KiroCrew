"""Turn a ``message.received`` event into text and put it in the bot's session.

It is never steered into a running turn: while the session runs a turn (or is
paused or closed) the message is held and the shim tries it again later, so it
starts a turn of its own once the session is idle. It goes through
:func:`kiro_crew.dashboard.session_deliver.deliver` with the ``peer`` origin, the
path another session's ``session_send`` takes, so it is never stamped as the
person's own typing. A live YOLO grant or the session's Trust holds no chat
message back (except an untrusted one while Kiro Workflows can run,
``boot.workflows_on``).

Where the message came from decides what its turn may take. A message that the
Bot's own running server took off the chat app itself, from a sender the Bot
lists by name, a person or a bot (:func:`listed_message`), starts a turn that
follows the session's Trust, YOLO and always-allow rules, as a message typed in
the dashboard does. So does a person's from a conversation the Bot lists, when
its senders hold ``*`` (``boot.start_channel_host``). Every other message's turn is ``untrusted=True``: it takes none of them, so
each tool call of its turn that asks for permission reaches the approval card.
A tool the Bot's own spec pre-allows (``allowedTools``) raises no permission
request on a harness that reads those grants, so it runs with no card there.

The sender check already ran in the channel server (deny by default); this
module frames the text as a message from that chat and names whose it is
(:func:`owner_message` picks the owner's label).
"""

from __future__ import annotations

import asyncio
import bisect
import json
import logging
import re
import sys
import unicodedata
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Callable, Optional

from kiro_crew.context_assembly.markers import _MULTIBYTE_TABLE, _is_marker_ignorable
from kiro_crew.row_cut import cut_text, redact_row

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

_UNSAFE = re.compile(r"[\x00-\x1f\x7f\[\]]")
_TEXT_MAX = 8_000
#: The longest name a line shows for a sender or a conversation.
NAME_MAX = 64
#: What a name may not hold: the marks the line's own frame is built from (brackets,
#: the parentheses round a name, the colon before the text, mention marks), so a
#: name can neither close the header nor pass for another sender.
_NAME_MARKS = re.compile(r"[\[\]()<>:#@`]")
#: First and longest wait between tries to save a delivered message that failed to save.
FLUSH_RETRY_FIRST_SECS = 1.0
FLUSH_RETRY_MAX_SECS = 30.0
#: The longest one wait for a requeued steer to leave its turn (``_steer_settled``).
STEER_SETTLE_MAX_SECS = 5.0
#: How long a close that took the slot out may run before its archival save counts
#: as failed and the message is delivered again.
CLOSE_RECEIPT_WAIT_SECS = 120.0


def _cut_cleaned(raw: str, limit: int, clean: Callable[[str], str]) -> str:
    """*raw* cleaned, at most *limit* characters, with no part of a credential.

    The cut is taken on *raw*, where the cleaned text reaches *limit*: a mark or a tab
    that *clean* takes out can be what a credential is found by (:func:`cut_text`).
    """
    cleaned = clean(raw)
    if len(cleaned) <= limit:
        return cleaned
    ends = range(len(raw) + 1)
    end = bisect.bisect_right(ends, limit, key=lambda at: len(clean(raw[:at]))) - 1
    # Shorter already, unless the cut was taken on the redacted text.
    return clean(cut_text(raw, end))[:limit]


def _token(value: str) -> str:
    return _cut_cleaned(value, 200, lambda raw: _UNSAFE.sub("", raw))


def display_name(value: Any, *, limit: int | None = NAME_MAX) -> str:
    """A person's or a conversation's name as a line may show it, or "".

    A name is text its owner can change, so it is folded to its compatibility form
    (a full-width bracket becomes a bracket), stripped of control, format and line
    separator characters and of :data:`_NAME_MARKS`, its spaces collapsed, and cut
    to *limit* (default :data:`NAME_MAX`; ``None`` cuts nothing). A credential in it
    is redacted here, whatever the display setting: without its marks a later reader
    could not find it. It is shown for memory and addressing; ids decide who is who.
    """
    folded = unicodedata.normalize("NFKC", str(value or ""))
    # Characters no reader sees go first: one inside a credential would hide it.
    folded = "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")
    # Then a credential, while the marks it is found by are still there.
    folded = redact_row(folded)
    if limit is None:
        return _shown_name(folded)
    return _cut_cleaned(folded, limit, _shown_name).strip()


def _shown_name(folded: str) -> str:
    """*folded* with no control character or name mark and its spaces collapsed."""
    kept = "".join(
        " " if unicodedata.category(ch).startswith("Z") else ch
        for ch in folded
        if not unicodedata.category(ch).startswith("C")
    )
    return " ".join(_NAME_MARKS.sub("", kept).split())


def heard_message(event: dict[str, Any], listed: Callable[[str], bool]) -> bool:
    """Whether *event* is a plain message from an id *listed* names: what the Bot's
    server received from someone it listens to, live or read back after a restart.

    Decided by the sender id the server read from the chat app, never by a name or
    the text. A button press, a reaction, or an event that does not say what it is,
    is not one.
    """
    d = event["data"]
    sender = d.get("user_id")
    return d.get("kind") == "message" and isinstance(sender, str) and listed(sender)


def listed_message(event: dict[str, Any], listed: Callable[[str], bool]) -> bool:
    """Whether *event* is a plain message, proven live, from an id *listed* names.

    Decided by the sender id the server read from the chat app, never by a name or
    the text, which the sender chooses. The id is a person's or a bot's alike: who
    wrote under it is *listed*'s to weigh (:func:`person_message`). A button press,
    a reaction, or an event that does not say what it is, is not one.
    Nor is one the server did not mark ``live``: a message it read back from its
    state files after a restart, or any event of a server that sends no mark. The
    events shim writes ``live`` from the server's answer (``EventsShim._take``),
    never from what the event itself holds, and beside it ``vouched``: a call that
    says whether the server start that vouched for that answer still runs. The
    proof is of where the message came from, read once when the message is taken.
    """
    vouched = event.get("vouched")
    return (
        event["data"].get("live") == "true"
        and callable(vouched)
        and vouched() is True
        and heard_message(event, listed)
    )


def person_message(event: dict[str, Any]) -> bool:
    """Whether the server says a person posted *event*, no bot or app under any id.

    An event that does not say who posted is not a person's.
    """
    return event["data"].get("sender_is_bot") == "false"


def owner_message(event: dict[str, Any], is_owner: Callable[[str], bool]) -> bool:
    """Whether the Crew's owner wrote *event*: a person's own
    :func:`listed_message` from an id *is_owner* names.

    It picks the label on the line the model reads (:func:`event_text`) and whom an
    edition's message gate may answer as the owner (``message_gate.ChannelEvent``),
    nothing else: what the turn may take is :func:`listed_message`'s answer for the
    Bot's own list of senders. An app's post under the owner's id is not the owner's.
    """
    return person_message(event) and listed_message(event, is_owner)


def _role_block(
    d: dict[str, Any],
    owner: bool,
    trusted: bool,
    member: str,
    entry_owner: str = "",
    *,
    proven: bool,
) -> str:
    """``[role <word>] `` for a Slack sender, with the name the owner gave them, or "".

    Words for the model only: no grant, mark or approval reads the role. ``owner`` is
    *owner*, :func:`owner_message`'s answer, never a second test of the id. *member*
    is the chat app of the server's own entry, never the event's word for it: another
    chat app has no people record and gets no block.

    A sender is looked up only for a person's own post the host proved (*trusted*,
    the host's one answer: a live post from a sender the Bot's list admits) and only
    in the built-in Slack's own workspace, whose member ids the people record holds.
    While the built-in Slack is not connected, an entry whose own owner id
    (*entry_owner*) is set reads the record against the workspace its server proved
    (:func:`~kiro_crew.slack.sender_label.role_and_name`).
    A message the host did not prove (*proven* is false: read back after a restart, or
    from a server that does not vouch for it), a reaction and a button press read
    ``not checked``: it may be the owner's own, so no role is claimed for it.
    Every other sender is a guest with no name and the record is not read: a bot or
    an app's post under any id, one ``*`` gives no grant (outside the Bot's listed
    conversations), a message from another workspace, and every sender while neither
    workspace is known. So is one the record does not name.
    """
    if member != "slack":
        return ""
    if owner:
        return "[role owner] "
    if not proven:
        return "[role not checked] "
    from kiro_crew.slack.sender_label import role_and_name

    person = trusted and d.get("sender_is_bot") == "false"
    role, given = role_and_name(
        d["user_id"], d.get("workspace", "") if person else "", entry_owner=entry_owner
    )
    # The people record bounds names to 80 characters on read; only scrub the frame's marks.
    name = display_name(given, limit=None)
    return f"[role {role}, named {name} by the owner] " if name else f"[role {role}] "


#: The words of a ``[Channel message``, ``[MCP event`` or ``[Wake-up`` header
#: (``channel_host.wake_receiver.wake_line``), whatever spacing, zero-width or punctuation sits
#: inside them. A ``[`` before them, with only such characters between, reads as the
#: header's own (:func:`_unheadered`).
_HEADER_WORDS = re.compile(
    r"channel[\W_]*message|mcp[\W_]*event|wake[\W_]*up[\W_]*(?:this[\W_]*chat|untrusted)",
    re.IGNORECASE,
)
#: A string of compact JSON, still escaped.
_JSON_STRING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"')


def _unheadered(text: str) -> str:
    """*text* as sent, but with the opening bracket of each header lookalike made ``(``.

    The lookalike is found in a folded copy (compatibility form, characters a reader
    does not see, zero-width ones and variation selectors, taken out as the turn's
    own marker scrub takes them out), so a full-width or hidden spelling is
    caught; only that one bracket of the original changes, so the rest of the
    message (CJK punctuation, circled numerals) reaches the Bot as written. The
    copy is folded as the turn folds its whole message (``_MULTIBYTE_TABLE``), so
    a character that becomes a bracket there is read as the bracket it will be.
    """
    folded: list[str] = []
    origin: list[int] = []
    for i, ch in enumerate(text):
        for f in unicodedata.normalize("NFKC", ch.translate(_MULTIBYTE_TABLE)):
            if not _is_marker_ignorable(f):
                folded.append(f)
                origin.append(i)
    out = list(text)
    for m in _HEADER_WORDS.finditer("".join(folded)):
        # Back from the words over what is no letter or digit: each run is read
        # once, so a text of nothing but brackets costs no more than any other.
        at = m.start() - 1
        while at >= 0 and not folded[at].isalnum():
            if folded[at] == "[":
                out[origin[at]] = "("
            at -= 1
    return "".join(out)


def _framed(text: str) -> str:
    """*text* as it follows a frame: no header lookalike in it, cut to ``_TEXT_MAX``.

    The cut is found on the text as sent (:func:`cut_text`). Scrubbing keeps every
    length, and it reads on past the cut, so a lookalike the cut splits is rewritten too.
    """
    kept = cut_text(text, _TEXT_MAX)
    if not text.startswith(kept):
        return _unheadered(kept)
    return _unheadered(text[: 2 * _TEXT_MAX])[: len(kept)]


#: A string of compact JSON, or the start of one that a cut left open.
_JSON_STRING_START = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*(?P<end>"|\\?\Z)')


def _redact_json(text: str) -> str:
    """Compact JSON *text*, or the start of it, redacted as its reader reads it.

    An escape hides where a credential starts (``\\n`` leaves it after an ``n``), so a
    string that holds one is redacted decoded. Then the document is, where a field's
    name can mark its value.
    """

    def _string(found: re.Match[str]) -> str:
        token = found.group()
        if "\\" not in token:
            return token
        closed = found["end"] == '"'
        body = token if closed else token + '"'
        said = None
        while said is None:
            try:
                said = json.loads(body)
            except ValueError:
                # The cut fell inside an escape, which is at most six characters long.
                body = body[:-2] + '"'
        fixed = redact_row(said)
        if fixed == said:
            return token
        return json.dumps(fixed) if closed else json.dumps(fixed)[:-1]

    return redact_row(_JSON_STRING_START.sub(_string, text))


def _json_framed(text: str) -> str:
    """Compact JSON *text* as it follows a frame, cut to ``_TEXT_MAX``.

    Only a string of the JSON can hold a sender's words: each is scrubbed on its
    own (:func:`_unheadered`), and the brackets of the JSON itself stay as the
    server sent them. A string is read as its reader reads it, escapes decoded, so
    a lookalike spelled with a tab or a zero-width space is found as it is in plain
    text; one with no lookalike is kept as dumped. A scrubbed bracket can be dumped
    shorter, so the one cut (:func:`cut_text`) is found and taken on the whole
    scrubbed JSON. No string that starts past ``_TEXT_MAX`` is scrubbed.
    """
    out: list[str] = []
    at = size = 0
    # shortcut: a string that starts before the cut is matched whole, about 0.1 s
    # for one as long as an event line may be (4 MB); bound the match if that shows.
    for found in _JSON_STRING.finditer(text):
        if size >= _TEXT_MAX:
            break
        said = json.loads(found.group())
        # No character is shorter dumped than said: past this is past the cut.
        fixed = _unheadered(said[: 2 * _TEXT_MAX]) + said[2 * _TEXT_MAX :]
        out += [text[at : found.start()], found.group() if fixed == said else json.dumps(fixed)]
        size += len(out[-2]) + len(out[-1])
        at = found.end()
    scrubbed = "".join([*out, text[at:]])
    kept = cut_text(scrubbed, _TEXT_MAX, _redact_json)
    # A redacted cut can draw in a string that was not scrubbed, or break a string's
    # quoting: no bracket is left there to open a header.
    return kept if scrubbed.startswith(kept) else kept.replace("[", "(")


def sender_meta(
    event: dict[str, Any], *, owner: bool, trusted: bool, member: str, entry_owner: str = ""
) -> dict[str, Any] | None:
    """The row meta that gives a Slack sender's turn its ``[SLACK SENDER]`` block, or None.

    Only for a person's own post the host proved (*trusted*, the host's one answer)
    on a Slack entry (*member*, the entry's ``channel_type``) that is not the
    owner's (*owner*, which ``[role owner]`` already names): bots, apps' posts,
    reactions, button presses and unproven messages get none, so their turn reads
    as before. The stamp holds the proven workspace and *entry_owner*, so the turn
    reads the people record only where :func:`_role_block` reads it
    (``sender_label.record_workspace``).
    """
    d = event["data"]
    user_id = d.get("user_id")
    if member != "slack" or owner or not trusted or not person_message(event):
        return None
    from kiro_crew.config.sections_slack import is_slack_user_id
    from kiro_crew.slack.sender_label import channel_server_meta

    if not isinstance(user_id, str) or not is_slack_user_id(user_id):
        return None
    from kiro_crew.slack import handler, shared_access

    # With nobody on the shared list the turn reads as before (no line, no block).
    if not shared_access.listed_ids(handler.slack_cfg()):
        return None
    workspace = d.get("workspace")
    return channel_server_meta(
        user_id,
        display_name(d.get("user_name")),
        workspace=workspace if isinstance(workspace, str) else "",
        entry_owner=entry_owner,
    )


def event_text(
    server: str,
    event: dict[str, Any],
    *,
    owner: bool = False,
    trusted: bool = False,
    member: str = "",
    entry_owner: str = "",
) -> str:
    """The line the model reads. Ids are stripped to plain tokens; the text is the sender's own.

    No part of the text reads as a ``[Channel message`` or ``[MCP event`` header
    (:func:`_framed`), so a line break in it cannot open a second message of either
    kind under another sender's id.

    A sender's and a conversation's names (``user_name``, ``channel_name``) follow
    their ids when the server sent them, through :func:`display_name`. The header
    says ``owner`` only for a message :func:`owner_message` named (*owner*),
    ``allowed sender`` for another :func:`listed_message` named (*trusted*), and
    ``untrusted`` for every other. It names who sent the message; what the turn
    may take with no approval is :func:`deliver_to_session`'s to decide. On a Slack
    entry (*member*, the entry's ``channel_type``) the sender's role and owner-given
    name stand before their id (:func:`_role_block`); that reads the people record
    from disk, so the host calls this off the event loop. *entry_owner* is the
    owner id the server's entry holds, which :func:`_role_block` passes on.
    """
    d = event["data"]
    conversation = _token(d["conversation_id"])
    where = f"{_token(server)}:{conversation}"
    place = display_name(d.get("channel_name"))
    if place:
        # A Slack DM id starts with D, and a DM is named by the person in it.
        where += f" {'@' if conversation.startswith('D') else '#'}{place}"
    thread = _token(d.get("thread_id") or "")
    if thread:
        where += f" thread:{thread}"
    who = _token(d["user_id"])
    name = display_name(d.get("user_name"))
    if name:
        who += f" ({name})"
    if owner:
        label = "owner"
    elif trusted:
        label = "allowed sender"
    else:
        label = "untrusted"
    # A label only: whoever sent it, was the message itself proven live?
    proven = trusted or listed_message(event, lambda _id: True)
    role = _role_block(d, owner, trusted, member, entry_owner, proven=proven)
    return (
        f"[Channel message, {label}] "
        f"[{where}] "
        f"[msg {_token(d['message_id'])}] "
        f"{role}{who}: {_framed(d['text'])}"
    )


def message_size(event: dict[str, Any]) -> int:
    """How long a message's own text is in the turn: after the cut to ``_TEXT_MAX``
    :func:`_framed` makes, which keeps each length, and before any indent."""
    return len(cut_text(event["data"]["text"], _TEXT_MAX))


def _indented(line: str) -> str:
    """*line* (:func:`event_text`'s) with every line of its text after the first
    indented by two spaces, on any break ``str.splitlines`` reads: only the host's
    own header starts a line of a joined turn."""
    first, *rest = line.splitlines() or [""]
    return "\n".join([first, *(f"  {part}" for part in rest)])


def joined_text(lines: list[str]) -> str:
    """The text of one turn that takes *lines* (:func:`event_text`'s, oldest first):
    one line from the host before two or more, then each message, indented."""
    body = [_indented(line) for line in lines]
    if len(body) < 2:
        return "\n".join(body)
    head = (
        f"[{len(body)} channel messages from one sender in one thread waited while this "
        "chat was busy. Oldest first. Each starts with its own header.]"
    )
    return "\n".join([head, *body])


def mcp_event_text(server: str, event: dict[str, Any]) -> str:
    """The line the model reads for an MCP event from a kit server (the auto shim).

    The payload is the server's own: its ``data.text`` when it has one, else the
    data as JSON. Marked untrusted like a chat message, and scrubbed of header
    lookalikes and cut to the same size (:func:`_framed`, :func:`_json_framed`).
    """
    data = event.get("data")
    text = data.get("text") if isinstance(data, dict) else None
    if isinstance(text, str):
        body = _framed(text)
    else:
        body = _json_framed(json.dumps(data, separators=(",", ":"), default=str))
    return (
        f"[MCP event, untrusted] [{_token(server)} {_token(str(event.get('name', '')))}] "
        f"[event {_token(str(event.get('eventId', '')))}] {body}"
    )


async def _resolve_slot(state: "DashboardState", session_key: str) -> Optional["_ChatSlot"]:
    from kiro_crew.dashboard.resource_wakes import slot_key_for

    return await _resolve_tab(state, slot_key_for(session_key))


async def _resolve_tab(state: "DashboardState", slot_key: str) -> Optional["_ChatSlot"]:
    from kiro_crew.dashboard import channel_slots
    from kiro_crew.dashboard.chat_persistence import rehydrate_slot_from_history_async
    from kiro_crew.dashboard.state import load_window_off_loop

    slot = state.get_slot(slot_key)
    if slot is None:
        if channel_slots.slot_closed_since(state, slot_key, 0.0):
            return None
        return await rehydrate_slot_from_history_async(state, slot_key)
    if getattr(slot, "window_pending", False) is True:
        await load_window_off_loop(slot)
        return state.get_slot(slot_key)
    return slot


def _slot_trusted(slot: Any) -> bool:
    from kiro_crew.dashboard.chat_runner import _slot_is_trusted

    # The grant itself: a job's wake that takes no grant reads Trust as off.
    return bool(_slot_is_trusted(slot, granted=True))


def _session_has_workflows(state: Any, slot: Any) -> bool:
    """Whether the live session *slot*'s turns run on was started with the workflow tools.

    Asked by the key its turns claim (``effective_session_key``), which an entry's
    own session key can differ from, with the live session under that key. The record
    lives in a module only a Kiro Agent session start loads; not loaded, no session
    has the tools, and it stays unloaded.
    """
    from kiro_crew.dashboard.chat_utils import effective_session_key

    chat = sys.modules.get("kiro_crew.kas_workflows.chat")
    if chat is None:
        return False
    key = effective_session_key(slot)
    return bool(chat.has_kas_workflows(key, state.sessions.get_provider(key)))


def _idle_slot_admits_drain(state: Any, slot: Any) -> bool:
    """Whether a queue drain would start a turn on idle *slot* now, startup memory
    preparation included: a turn admitted before it is ready waits, then may fail."""
    from kiro_crew.dashboard.chat_runner import (
        _memory_preparation_pending,
        idle_slot_admits_drain,
    )

    return bool(idle_slot_admits_drain(state, slot)) and not _memory_preparation_pending(state)


def _waiting_work(slot: Any) -> bool:
    """Whether *slot*'s queue holds an entry a drain may start: an unsent restored
    card waits for its person and never runs on its own, so it holds nothing; a
    parked send the startup drain accepted does hold it."""
    from kiro_crew.dashboard.slot_queue_repository import holds_sendable_entry

    return holds_sendable_entry(slot._queue)


def _restart_holds(state: Any, slot: Any) -> bool:
    """Whether a stop or restart of the gateway keeps a message for *slot* in its source.

    A stop ends the running turn, which would free the chat for this message: its row
    would then be the newest, so the next start would not go on with the turn that was cut.
    For the same reason it waits, after the start, until that turn has been resumed.
    An in-app restart is under way (``_gateway_restart_in_progress``) before it refuses new
    turns (``SessionManager._closing``), and both come before the stop itself: a turn that
    started then would be refused halfway, on no list to resume, and never be answered.
    """
    from kiro_crew.dashboard.restart_resume import resume_comes_first
    from kiro_crew.session import process_shutdown_requested

    sessions = getattr(state, "sessions", None)
    restarting = getattr(state, "_gateway_restart_in_progress", False) is True
    if restarting or getattr(sessions, "_closing", False) is True:
        return True
    return process_shutdown_requested(sessions) or resume_comes_first(state, slot.key)


def _yolo_holds(slot: Any) -> bool:
    """Whether the live YOLO holds a message for *slot*: the gateway grant, or its own chat's.

    The gateway grant holds every session, whether or not it reaches this slot now.
    One chat's own YOLO (``chat_yolo``) holds only that chat, never every session.
    """
    from kiro_crew.dashboard import chat_yolo
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.safety_override import safety_override

    return bool(safety_override().is_active() or chat_yolo.live(effective_session_key(slot)))


async def deliver_to_session(
    get_state: Callable[[], Optional["DashboardState"]],
    session_key: str,
    text: str,
    admit: Callable[[Any], bool] | None = None,
    *,
    trusted: bool = False,
    hold_under_grants: bool = False,
    author: dict[str, Any] | None = None,
    steer: bool = False,
    initiator: str = "",
    verified: bool = False,
    owner: bool = False,
    delivery_id: str = "",
    crew: bool = False,
    tab: str = "",
    replies_to: frozenset[tuple[str, str, str]] = frozenset(),
    turn_ids: tuple[str, ...] = (),
    row_meta: dict[str, Any] | None = None,
    on_turn: Callable[[Any], None] | None = None,
    nudge: dict[str, Any] | None = None,
) -> bool:
    """True when *text* started a turn in the session; False to retry later.

    *admit*, when given, is asked with the resolved slot right before the turn
    starts, with no wait in between: False holds the message.

    *trusted* is :func:`listed_message`'s answer for the message: its turn follows
    the session's grants, the Trust a Bot with no mode set opens its chat in
    included. Left off, the turn is untrusted.

    *hold_under_grants* also holds an untrusted turn's *text* while the
    dashboard's YOLO grant is live or the session trusts all tools: an MCP event's
    wake (``auto_boot``) waits then, and so does an untrusted chat message while
    Kiro Workflows can run (``boot``) or in a chat whose session was started with
    the workflow tools. Otherwise a chat message does not: the mark on its turn
    decides what it takes.

    *author* is the person's author stamp (``attribution.author_stamp``) the row
    carries, so the chat names who sent it as it does for a message typed there.
    *steer* (a *trusted* message only) steers a running turn rather than waiting for
    it to end; a steer the turn did not take is queued behind it, as the dashboard's.
    *initiator* is the fair-admission budget the turn it starts is charged to (the
    sender's, ``turn_gate.initiated_by``); unset, the turn is automation's.
    *verified* (a person's message this gateway itself posted for them, or the
    host's own words) is never held for a grant: it is no outside input, as a
    message typed into the chat is not. It still takes no launch grant (the launch
    flag keeps it untrusted).
    *owner* (a *verified* message that is the host owner's own post) runs its turn,
    or steers the running one, with the owner's provenance, as the owner's text
    typed into the chat does (``session_deliver.Origin.owner``); never under the
    launch flag, and never for anyone else's words.
    *crew* (with *trusted*) says the chat's own agent wrote the text, proven by the
    gateway's signature (``channel_host.wake_rights``): its turn is one of the chat's own
    background turns, whose rights ``deny_override.turn_opens_in_chat_mode`` decides.
    *tab* names the one tab of the session that may take it.
    *delivery_id* (with *admit*) names a message its source may hand over again: the
    row it starts a turn with carries the id, and a chat that holds that row answers
    True once the row is on disk, with no second turn. Before a turn starts the saved
    chat is read too, without its archive: another tab of the session, or a long chat,
    holds a window without the row. *turn_ids* (with *delivery_id* the first of them) are
    the ids of every message one turn takes: the row carries them all.
    *row_meta* (:func:`sender_meta` or ``wake_receiver.row_meta``, never a steer) rides the message's user row or
    its queue entry, so the turn names its Slack sender.
    *on_turn* is called with the resolved chat slot when *text* starts a turn of its
    own, before the save is awaited (``slot.task`` is that turn). A message that only
    joins the chat's queue does not call it.
    *replies_to* is the ``(server, bot, conversation)`` the message came from: the
    turn it starts may reply there in text without asking (``reply_grant``).
    While the gateway restarts or stops, and after a start until the turn a restart cut in
    this chat has been resumed, every message is held (:func:`_restart_holds`).
    *nudge* (with *admit*) is a loop job's wake (``scheduling.loops``): ``cycle``,
    ``loop_id`` and ``shown``, the row's text. Its turn starts as that loop's own cycle
    (:func:`_start_loop_turn`), never queued.
    """
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import session_deliver
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key, slot_history_key
    from kiro_crew.safety_override import safety_override

    state = get_state()
    if state is None:
        return False
    # The mark on the turn decides what it takes, not the moment the message came.
    # ``untrusted`` starts the turn as a Dashboard card's turn starts: it takes
    # neither grant for its whole length, a recovery included, and a queue entry
    # (behind work already waiting) carries the same mark to its drain, where one
    # marked entry marks the batch.
    #
    # ``gateway --approval yolo``'s grant is for turns the dashboard started
    # (``SafetyOverride.is_cli_launch``), and a peer turn carries no mark that tells
    # that grant a chat message started it. Under that launch flag every chat
    # message is therefore untrusted. The flag is set at launch only, so the
    # answer read here holds for the turn.
    # shortcut: that withholds the session's Trust as well under the launch flag;
    # carry the channel origin on the turn to withhold the launch grant alone.
    # A turn of the chat's own (*crew*) is no chat message: that grant is for it as well.
    untrusted = not trusted or (not crew and safety_override().is_cli_launch is True)
    owner = owner and verified and not untrusted
    slot = await (_resolve_tab(state, tab) if tab else _resolve_slot(state, session_key))
    if slot is None or slot.is_closing:
        logger.debug("channel host: session %r is not open; the message waits", session_key)
        return False
    # A receipt counts only in the session the message is for.
    if delivery_id and effective_session_key(slot) != session_key:
        return False
    if delivery_id and _holds_delivery(slot.messages, delivery_id):
        # A save that was refused may have cleared the mark while the row is still owed.
        slot._dirty = True
        return await _saved(state, slot, session_key)
    if delivery_id:
        if slot.running or crew_pause.holds_slot(slot):
            return False  # It cannot start now, so the search can wait too.
        key = slot_history_key(slot)
        if await asyncio.to_thread(_row_on_disk, state.conversation_log, key, delivery_id):
            return True
    # A session started with the workflow tools keeps them when the switch is
    # turned off, so its chat is held under a grant as well. Only a turn that
    # takes no grant waits for one to end: a listed sender's turn follows the
    # grant itself, and a run it starts may follow it too.
    hold_under_grants = (
        untrusted and not verified and (hold_under_grants or _session_has_workflows(state, slot))
    )
    if hold_under_grants and state.is_yolo_active() and _yolo_holds(slot):
        logger.debug("channel host: the dashboard's YOLO grant is live; %r held", session_key)
        return False
    if hold_under_grants and _slot_trusted(slot):
        logger.debug("channel host: session %r trusts all tools; held", session_key)
        return False
    # Only a trusted message steers: a steer the turn did not use is requeued without
    # the untrusted mark, and one turn cannot be both a listed sender's and another's.
    # Any other message waits: a busy or paused session leaves the cursor before this
    # event, and the shim retries once the session can start a turn of its own.
    # shortcut: no mid-turn steer for an untrusted message; add one once a steer can
    # carry the untrusted mark.
    if crew_pause.holds_send(slot, person=owner):
        return False
    if _restart_holds(state, slot):
        return False
    if slot.running:
        if not (steer and not untrusted):
            return False
        steered = await session_deliver.deliver(
            state,
            slot,
            text,
            session_deliver.peer(steer=True, owner=owner, outside_text=not owner),
            author=author,
        )
        if steered not in (session_deliver.DELIVERED_STEERED, session_deliver.DELIVERED_REQUEUED):
            return False  # the turn ended first: the next try starts a turn of its own
        if steered == session_deliver.DELIVERED_REQUEUED:
            # The text is in the turn's pending steers only, which no save writes: the
            # turn's end puts it in the queue (or a turn of its own). Until then the
            # source keeps the message, and it is never sent again from here.
            await _steer_settled(slot)
        return await _saved(state, slot, session_key)
    # An admitted message starts its turn now or waits in its source: from the
    # queue it would start at a later drain this check does not reach. Work a
    # drain may start, or anything a drain would wait for (the slot's lock, held
    # by an agent switch, say, a sign-in or Stop hold, or startup memory still
    # being prepared), holds it here, and
    # ``start_only`` never queues it. Nothing awaits between here and the start.
    if admit is not None and (
        _waiting_work(slot)
        or slot._lock.locked()
        or not _idle_slot_admits_drain(state, slot)
        or not admit(slot)
    ):
        return False
    if nudge is not None and admit is not None:
        from kiro_crew.scheduling import loops

        if not loops.admits(slot, nudge):
            # A crew or member chat that did not arm the loop itself: the wake waits, set
            # aside by the reader (``Loops.waits``); this is the last check before the turn.
            await loops.audit_refused(
                slot.key, slot, str(nudge.get("loop_id", "")), nudge.get("self_armed")
            )
            return False
        # Started here, with no wait after the checks above.
        _start_loop_turn(
            state,
            slot,
            text,
            nudge,
            untrusted=untrusted,
            delivery=list(turn_ids) or delivery_id,
            listed=not untrusted and not verified and not crew,
        )
        if on_turn is not None:
            on_turn(slot)
        return await _saved(state, slot, session_key)
    import contextlib

    from kiro_crew.shared_crew.turn_gate import initiated_by

    with initiated_by(initiator) if initiator else contextlib.nullcontext():
        outcome = await session_deliver.deliver(
            state,
            slot,
            text,
            session_deliver.peer(
                steer=False,
                untrusted=untrusted,
                start_only=admit is not None,
                owner=owner,
                outside_text=not untrusted and not owner and not crew,
                listed=not untrusted and not verified and not crew,
                replies_to=replies_to,
            ),
            queue_meta={
                **(row_meta or {}),
                # One turn that takes several messages lists them all (``wake_batch``).
                **(
                    {session_deliver.DELIVERY_ID_META_KEY: list(turn_ids) or delivery_id}
                    if delivery_id
                    else {}
                ),
            }
            or None,
            author=author,
        )
    if outcome not in (session_deliver.DELIVERED_TURN, session_deliver.DELIVERED_QUEUED):
        return False
    if on_turn is not None and outcome == session_deliver.DELIVERED_TURN and slot.turn_running:
        on_turn(slot)
    return await _saved(state, slot, session_key)


def _start_loop_turn(
    state: Any,
    slot: Any,
    prompt: str,
    nudge: dict[str, Any],
    *,
    untrusted: bool,
    delivery: list[str] | str,
    listed: bool = False,
) -> None:
    """Start a loop job's wake on idle *slot* as the old engine's fire starts a plain
    loop's (``nudge_dashboard_fire._start_dashboard_wake_turn``): a ``nudge`` row with
    ``meta.nudge`` (the transcript card's Loop button), the loop's self-wake mark and its
    id on the turn (so a structural error is this loop's verdict), the prompt as injected
    context. An *untrusted* wake runs as a Dashboard card's turn: its tools ask. A *listed*
    one, set by a listed channel sender's turn, runs with that sender's right and no more
    (``deny_override.turn_is_listed_senders``). *delivery* is the id the row carries, so
    the inbox's row starts no second turn."""
    from kiro_crew.dashboard import session_deliver
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
    from kiro_crew.dashboard.chat_runner import _run_chat
    from kiro_crew.dashboard.turn_dispatch import spawn_guarded_turn

    origin = session_deliver.automation(int(nudge["cycle"]), str(nudge["loop_id"]))
    meta: dict[str, Any] = {session_deliver.DELIVERY_ID_META_KEY: delivery}
    if untrusted:
        meta[CARD_ORIGIN_META_KEY] = True
    row = session_deliver.write_origin_row(
        slot, str(nudge.get("shown") or prompt), origin, extra_meta=meta
    )
    marks: dict[str, Any] = {}
    if untrusted:
        marks = {"_card_origin": True, "_outside_sender": True, "_sound_automation": True}
    if listed and not untrusted:
        marks["_listed_sender"] = True
    turn = _run_chat(
        state,
        slot,
        prompt,
        _current_message=row,
        _directive_user_origin=False,
        _directive_self_wake=True,
        _directive_loop_id=str(nudge["loop_id"]),
        _skill_trigger_text=str(nudge.get("trigger") or ""),
        _text_injected=True,
        **marks,
    )
    task = spawn_guarded_turn(state, slot, state.run_background_turn(slot, turn))
    # As the dashboard's own send: the slot reads running at once.
    slot.task = task
    state.push_slots_update()


def _holds_delivery(rows: Iterable[dict[str, Any]], delivery_id: str) -> bool:
    """Whether a row carries *delivery_id*: as its id, or in the list of a turn's ids (a list
    only this gateway writes; a store's id is always text, compared whole)."""
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    metas = (row.get("meta") for row in rows)
    carried = (m.get(DELIVERY_ID_META_KEY) for m in metas if isinstance(m, dict))
    return any(c == delivery_id or (isinstance(c, list) and delivery_id in c) for c in carried)


def _row_on_disk(log: Any, key: str, delivery_id: str) -> bool:
    """Whether the saved chat *key* holds the row of *delivery_id*. Blocking.

    Its current rows only. One that rotation has moved to the archive is not found, and
    its message runs again: that needs a lost ack and a long chat in between.
    """
    return delivery_id in _ids_on_disk(log, key, {delivery_id})


def _ids_on_disk(log: Any, key: str, wanted: set[str]) -> set[str]:
    """Which of *wanted* the saved chat *key* holds a row for, in one read. Blocking."""

    def found(rows: Iterable[dict[str, Any]]) -> set[str]:
        held: set[str] = set()
        for row in rows:
            held |= {i for i in wanted - held if _holds_delivery((row,), i)}
            if held == wanted:
                break
        return held

    return set(log.read_newest_first(key, found, chained=True)) if log is not None else set()


async def _steer_settled(slot: Any) -> None:
    """Wait until *slot*'s running turn has ended and handed its unconsumed steers
    on (``_requeue_unconsumed_steers``), so the next save holds them."""
    delay = FLUSH_RETRY_FIRST_SECS
    while not slot.is_closing and (slot.running or getattr(slot, "_pending_steers", None)):
        await asyncio.sleep(delay)
        delay = min(delay * 2, STEER_SETTLE_MAX_SECS)


async def _saved(state: Any, slot: Any, session_key: str) -> bool:
    """True once the message just put in *slot* is on disk; False to deliver it again."""
    # The started turn's user row (or the queue entry) is in memory only until a
    # flush; the source drops the message once this returns, so it goes to disk
    # first. It is in the slot now, so a failed write is retried here, never
    # answered with False: that would deliver the message again as a second turn.
    # It waits until the disk takes the row or the host stops; the next message
    # waits behind it.
    delay = FLUSH_RETRY_FIRST_SECS
    popped_since: float | None = None
    while True:
        if not slot.is_closing:
            if await asyncio.to_thread(state.flush_slot_now, slot) is not False:
                return True
            logger.error(
                "channel host: session %r could not save the message yet; retrying in %.0fs",
                session_key,
                delay,
            )
            # A refused save may have cleared the dirty mark; the row is still owed.
            slot._dirty = True
        elif state.get_slot(slot.key) is not slot:
            # Out of the table: only the close's committed archival save
            # (``note_close_recorded``, set under the transcript lock) proves the row
            # is on disk. Until then it is waited for; past the bound the close counts
            # as failed and the message is delivered again.
            # shortcut: a close that handed the key to a replacement saves the tail
            # without that mark, so its message may be delivered twice; record the
            # hand-over's own receipt if that matters.
            if getattr(slot, "_close_recorded", False) is True:
                return True
            now = asyncio.get_running_loop().time()
            popped_since = now if popped_since is None else popped_since
            if now - popped_since >= CLOSE_RECEIPT_WAIT_SECS:
                logger.error(
                    "channel host: session %r closed without saving the message; "
                    "delivering it again",
                    session_key,
                )
                return False
        # A close still running is waited out; an abandoned one leaves the slot open
        # again, and the save is retried above.
        await asyncio.sleep(delay)
        delay = min(delay * 2, FLUSH_RETRY_MAX_SECS)


async def stop_session(
    get_state: Callable[[], Optional["DashboardState"]], session_key: str
) -> None:
    """Cancel the turn running in *session_key*, as its Stop button does. No-op when idle."""
    from kiro_crew import crew_pause
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    state = get_state()
    if state is None:
        return
    slot = await _resolve_slot(state, session_key)
    if slot is None:
        return
    if not slot.running:
        crew_pause.note_idle_stop(slot)
        await crew_pause.save_stops(slot)
        return
    # Not escalated: a repeated press is one decision, never a hard kill.
    # A person's Stop: Resume all does not continue this turn.
    await crew_pause.stop_for_person(
        slot, stop_slot_turn(state, slot, source="channel_server", escalate=False)
    )
