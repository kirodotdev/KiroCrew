"""The ``permissions`` tool's decisions: who may ask, the compare step, the card, the press.

The owner changes a listed person's role or permission lines from Slack in plain
words. The agent calls the ``permissions`` tool; :func:`answer` is the gateway side of
that call. It answers text, and for a change it posts one card that code draws. The
agent never writes a card's text and nothing is stored before the owner presses Save
(:func:`handle_press`).

**Who may ask.** One caller passes, named positively: a session whose running turn was
opened by the owner's own typed Slack message, while the session is not marked as
driven by a listed person. Each Slack door records that opening here
(:func:`note_slack_opener`), keyed by the turn's own task, and :func:`owner_turn`
answers only while that same task still runs the session's turn: it holds the
session's turn lease on the plain Slack doors, and is the slot's running task on a
thread linked to a dashboard chat. Every other caller reads as no record, so it gets
:data:`NOT_OWNER_TURN_TEXT`, no waiting record and no post: a listed person's turn, a
turn typed in the dashboard (in a linked chat too), another channel, a schedule, a
wake or nudge, a sub-agent, a Bot, a button's answer.

**The card.** A waiting record is kept in memory per card, under an id the card's
buttons carry, with the card's own message ts. A press counts once, only on that
message, only from the owner, only within :data:`LAPSE_SECS`, and only while what the
card showed as "Now" is still stored and the person is still on the live list. A
restart forgets every waiting record, so a press after it stores nothing. A button
some other message wears is not a waiting card and is answered as lapsed.

Text inside the owner's own turn (a page, a file, a listed person's earlier message)
can still lead the agent to ask for a card the owner did not ask for. So every card
names the person by stored name, mention and id, shows the whole change, and says to
press Save only if the owner asked for it.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
import weakref
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

from kiro_crew.slack import people, permission_store, person_resolver
from kiro_crew.slack.people import ROLE_MEMBER
from kiro_crew.slack.person_resolver import Target

logger = logging.getLogger(__name__)

#: The tool's name on the ``kirocrew-core`` server (``mcp_tools.catalog.permissions``).
TOOL_NAME = "permissions"
#: What the owner says, in their DM with the agent, to move old permission lessons.
MOVE_ASK = "move my permission lessons"

#: The answer to every caller but a turn the owner's own Slack message opened. The
#: tool's handler says the same sentence when it cannot name its session
#: (``mcp_tools.catalog.permissions.NOT_OWNER_TURN_TEXT``).
NOT_OWNER_TURN_TEXT = (
    "I take role and permission changes only from the owner's own Slack message. "
    "On the dashboard, use the Slack setup page."
)
ASK_IN_DM_TEXT = "Ask this in your DM with me."
ASK_IN_THREAD_TEXT = "Ask this in a thread or in your DM with me."
STALE_TEXT = "The list changed after this card was made. Nothing was changed. Say it again."
LAPSED_TEXT = "This card has lapsed. Nothing was changed. Say it again."
CANCELLED_TEXT = "Cancelled. Nothing was changed."
SAVED_TEXT = "Saved."
NOT_SAVED_TEXT = (
    "This could not be saved: the record cannot be read or written. Nothing was changed. "
    "Look at the Slack setup page."
)
CARD_POSTED_TEXT = (
    "A card with Save and Cancel is posted for the owner. Nothing is saved until the "
    "owner presses Save, so do not say it was saved."
)
POST_FAILED_TEXT = "The card could not be posted. Nothing was changed."
CARD_TEXT_REFUSED_TEXT = (
    "The card would show text that reads as a credential or as a link that sends data "
    "out, so no card is posted. Nothing was changed. Word the new line or name without "
    "it. If a stored name or line is the cause, the owner has to fix that one first."
)
BAD_REQUEST_TEXT = (
    "That is not a request this tool takes. Nothing was changed. Use action list, "
    "propose or move."
)
ONE_CHANGE_TEXT = "One card holds one change: a role, or lines. Nothing was changed. Ask for each."
NOTHING_ASKED_TEXT = (
    "Give a role, a line, or the numbers of lines to remove in replaces. Nothing was changed."
)
ROLE_EVERYONE_TEXT = "A role is given to one person, never to everyone. Nothing was changed."
ROLE_UNKNOWN_TEXT = (
    "A role is member or guest. The owner is the saved owner and no card can give that "
    "role. Nothing was changed."
)
UNCHECKABLE_TEXT = (
    "The permission lines cannot be read right now. Nothing was changed. The owner can "
    "look at the Slack setup page."
)
BAD_NUMBER_TEXT = (
    "replaces and covered_by hold line numbers from the list this tool answered: "
    "replaces only the person's own lines, covered_by any line. Nothing was changed."
)
COVERED_AND_REPLACES_TEXT = (
    "When covered_by names a line, replaces must be empty. Nothing was changed."
)
LINE_PROBLEM_TEXT = {
    "empty": "The line is empty. Nothing was changed.",
    "too_long": (
        f"A line may have at most {permission_store.LINE_MAX} characters. Nothing was "
        "changed. Word it shorter."
    ),
    "unsafe": (
        "A line is one plain line with single spaces, no space at either end, none of "
        "< > &, and nothing that reads as prompt markup. Nothing was changed. Word it again."
    ),
}

#: How long a card may be pressed.
LAPSE_SECS = 3600.0
#: The most cards that wait at once; a new card drops the oldest first.
_WAITING_MAX = 64
#: The most cards one turn may post: a move's item limit.
_TURN_CARDS_MAX = 20
TOO_MANY_CARDS_TEXT = (
    f"This turn has already posted {_TURN_CARDS_MAX} cards, so no more are posted. "
    "Nothing was changed. The owner can ask again in a new message."
)

SAVE_ACTION_ID = "kc_permission_save"
#: A move card's "Save and remove the lessons".
SAVE_REMOVE_ACTION_ID = "kc_permission_save_remove"
CANCEL_ACTION_ID = "kc_permission_cancel"
ACTION_IDS = frozenset({SAVE_ACTION_ID, SAVE_REMOVE_ACTION_ID, CANCEL_ACTION_ID})

OPERATION = "slack.permissions"

MEMBER_NOTE = (
    "A member may ask for work that changes things, may save lessons, and may look up "
    "your saved memory, notes of your other chats included."
)
GUEST_NOTE = (
    "A guest may ask questions and get drafts in the thread. Anything else needs a "
    "line. A guest has no memory tools."
)
PRESS_ONLY_TEXT = "Press Save only if you asked for this."
UNTIL_PRESSED_TEXT = "Nothing is saved until {owner} presses Save. This card lapses in 1 hour."
BOTH_TEXT = "A line goes and a line comes. Read both."

#: Seam the tests replace.
clock: Callable[[], float] = time.monotonic


# ---------------------------------------------------------------------------
# Who may ask: the owner's own Slack message opened the running turn
# ---------------------------------------------------------------------------


class Opener(NamedTuple):
    """The owner's Slack message that opened a session's running turn."""

    task: "weakref.ref[asyncio.Task[Any]]"
    #: The session manager whose lease the turn holds (it lives as long as the
    #: gateway); ``None`` for a turn that runs in a dashboard slot (a linked thread),
    #: which is read by the slot's task.
    sessions: Any
    channel: str
    #: The thread the message is in (its own ts when it starts one).
    reply_ts: str
    #: Where that turn's answers are posted: ``None`` is the channel's top level.
    post_thread_ts: str | None

    @property
    def dm(self) -> bool:
        """Whether the message was sent in a 1:1 DM, which is then the owner's own."""
        return self.channel.startswith("D")


#: ``session mark key -> the owner's message that opened its running turn``. One
#: entry per session; a finished turn's entry is dropped at the next note or look-up.
_openers: dict[str, Opener] = {}


def _mark_key(session_key: str) -> str:
    from kiro_crew.slack.turn_requester import session_mark_key

    return session_mark_key(session_key) if isinstance(session_key, str) else ""


def note_slack_opener(
    session_key: str,
    user_id: str,
    *,
    typed: bool,
    channel: str,
    reply_ts: str,
    post_thread_ts: str | None,
    sessions: Any = None,
    task: "asyncio.Task[Any] | None" = None,
) -> None:
    """A Slack message opens a turn on *session_key*: record it when it is the owner's own.

    Called by each Slack door where it notes the turn for the session mark. *typed*
    is False for a button's or a card's answer, whose text an agent wrote. A plain
    Slack door calls from the turn's own task with its session manager; the linked
    door passes the slot's turn *task* and no manager. Anyone but the owner, and an
    answer that was not typed, drops the session's record.
    """
    # circular import: slack.handler imports the modules that call this.
    from kiro_crew.slack import handler

    key = _mark_key(session_key)
    if not key:
        return
    for stale in [k for k, entry in _openers.items() if _finished(entry)]:
        _openers.pop(stale, None)
    if task is None:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
    if not (typed and task is not None and channel and handler.is_owner(user_id)):
        _openers.pop(key, None)
        return
    _openers[key] = Opener(weakref.ref(task), sessions, channel, reply_ts, post_thread_ts)


def _finished(entry: Opener) -> bool:
    task = entry.task()
    return task is None or task.done()


def _runs_the_turn(entry: Opener, key: str) -> bool:
    """Whether the task that opened *entry* still runs the session's turn."""
    task = entry.task()
    if task is None or task.done():
        return False
    try:
        if entry.sessions is not None:
            # A plain Slack door: the turn's task holds the session's turn lease from
            # before the note until the turn ends. A wake, a schedule or a queued
            # message that takes the lease afterwards is another task.
            from kiro_crew.agent_sdk.spec_hooks_reproject import live_session_entry

            session = live_session_entry(entry.sessions, key)
            return session is not None and getattr(session, "turn_owner", None) is task
        # A linked thread: the turn is the slot's running task, as the linked
        # approval card reads it (``turn_requester.turn_requester``).
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key
        from kiro_crew.slack import handler

        state = handler.get_dashboard_state()
        slots = getattr(state, "_slots", None) or {}
        return any(
            getattr(slot, "task", None) is task and _mark_key(effective_session_key(slot)) == key
            for slot in list(slots.values())
        )
    except Exception:
        logger.debug("could not read who runs the turn on %s", key, exc_info=True)
        return False


def owner_turn(session_key: str) -> Opener | None:
    """The owner's message that opened *session_key*'s running turn, or ``None``.

    ``None`` for every session whose running turn the owner's own typed Slack message
    did not open, and for a session marked as driven by a listed person. It may read
    the shared-session record, so the event loop calls :func:`card_turn` instead.
    """
    from kiro_crew.slack.turn_requester import shared_session_marked

    return _owner_turn(session_key, shared_session_marked)


def _owner_turn(session_key: str, marked: Callable[[str], bool]) -> Opener | None:
    key = _mark_key(session_key)
    entry = _openers.get(key) if key else None
    if entry is None:
        return None
    if _finished(entry):
        _openers.pop(key, None)
        return None
    if marked(session_key) or not _runs_the_turn(entry, key):
        return None
    return entry


#: The turn tasks a person's message was steered into on a plain Slack door
#: (``midturn.steer_if_busy``). Such a turn raises no change card (:func:`card_turn`);
#: :func:`owner_turn`, which the ``permissions`` tool reads, does not look here.
_steered: "weakref.WeakSet[Any]" = weakref.WeakSet()


def note_steered(task: Any) -> None:
    """Text is about to be steered into the turn *task* runs: it raises no change card."""
    try:
        _steered.add(task)
    except TypeError:  # a test double that cannot be weakly referenced
        logger.debug("could not note a steer into %r", task)


def card_turn(session_key: str) -> Opener | None:
    """The owner's message whose turn on *session_key* may raise a change card, or ``None``.

    :func:`owner_turn`, and never once any text was steered into that turn. It reads
    memory only, so the event loop calls it: a session counts as marked until the
    shared-session record was read off the loop (``shared_session_marked_in_memory``).
    """
    from kiro_crew.slack.turn_requester import shared_session_marked_in_memory

    entry = _owner_turn(session_key, shared_session_marked_in_memory)
    task = entry.task() if entry is not None else None
    if task is None or task in _steered:
        return None
    return entry


def _channel_top_level(opener: Opener) -> bool:
    """Whether a card for *opener*'s turn would land at a channel's top level.

    A code channel answers a top-level message at top level, where a card would show
    to every member. A DM's top level is the owner's own.
    """
    return not opener.dm and opener.post_thread_ts is None


def reset() -> None:
    """Forget every opening and every waiting card (tests, gateway stop)."""
    _openers.clear()
    _steered.clear()
    _waiting.clear()
    _posted_by_turn.clear()


# ---------------------------------------------------------------------------
# What a card would change
# ---------------------------------------------------------------------------


class Section(NamedTuple):
    """One Slack section of a card. *plain* text is drawn as written, with no markup."""

    text: str
    plain: bool = False


#: Characters that show as blank and are not a space: they can pad a text so its tail
#: wraps onto a row of its own.
_BLANK_FILLERS = frozenset("\u2800\u3164\u115f\u1160\uffa0")


def reads_as_written(text: str) -> bool:
    """Whether *text* shows on a card as one row a reader can take in: no padding.

    A run of spaces or a blank filler character can push a text's tail onto its own
    row, where it reads as a row of the card.
    """
    return "  " not in text and not any(
        c in _BLANK_FILLERS or c.isspace() and c != " " for c in text
    )


@dataclass
class Card:
    """One change, as planned from the tool call and as the card shows it."""

    kind: str  # "role" or "lines"
    target: Target
    now_role: str = ""
    new_role: str = ""
    #: Slack's own name for the person, offered on a first Role card by mention.
    first_name: str = ""
    now: tuple[str, ...] = ()
    #: The numbers, in ``now``, of the lines the press removes.
    goes: tuple[int, ...] = ()
    comes: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    #: A move card only (``slack.permission_move``): the lessons it shows whole, which
    #: its "Save and remove the lessons" press removes after the save.
    lessons: tuple[Any, ...] = ()

    def who(self) -> str:
        """Who the card is for, in words code wrote: the mention and the id."""
        if self.target.everyone:
            return "everyone on the shared list"
        return f"<@{self.target.sender_id}> ({self.target.sender_id})"

    def name_row(self) -> list[str]:
        """The stored name, shown beside the mention and id so a look-alike shows."""
        if self.target.everyone:
            return []
        return [f"Stored name: {self.target.name or '(none)'}"]

    def _change(self) -> list[str]:
        """What the press stores, row by row."""
        if self.kind == "role":
            rows = [f"Now: {self.now_role}", f"New: {self.new_role}"]
            if self.first_name:
                rows.append(
                    f"Name to store: {self.first_name} (their own Slack name; they can "
                    "change it, the stored one stays)"
                )
            return rows + [MEMBER_NOTE if self.new_role == ROLE_MEMBER else GUEST_NOTE]
        everyone = self.target.everyone
        rows = [f"Now ({_size(self.now, everyone)}):"]
        rows += _numbered(self.now) or ["(no lines)"]
        if self.goes:
            rows.append("Goes:")
            rows += [f"{n}. {self.now[n - 1]}" for n in self.goes]
        if self.comes:
            rows += ["Comes:", *self.comes]
        if self.goes and self.comes:
            rows.append(BOTH_TEXT)
        rows.append(f"After ({_size(self.after, everyone)}):")
        rows += _numbered(self.after) or ["(no lines)"]
        return rows + ["Lines only allow. They never forbid."]

    def sections(self, owner: str) -> list[Section]:
        """The card's text, one Slack section each.

        The first and the last are words code wrote and may hold a mention. Every
        stored or offered text (a name, a line, a lesson) sits in a plain section,
        where Slack draws no bold, strike-through or link, so the owner reads what
        the press stores.
        """
        tail = Section("\n".join([PRESS_ONLY_TEXT, UNTIL_PRESSED_TEXT.format(owner=owner)]))
        if not self.lessons:
            title = "Role change for" if self.kind == "role" else "Permission lines for"
            body = Section("\n".join(self.name_row() + self._change()), plain=True)
            return [Section(f"{title} {self.who()}"), body, tail]
        from kiro_crew.slack import permission_move

        return permission_move.sections(self, self._change(), tail)


def _size(lines: Sequence[str], everyone: bool) -> str:
    """``2 of 5 lines, 68 of 500 characters`` for one list."""
    most_lines = (
        permission_store.EVERYONE_LINES_MAX if everyone else permission_store.PERSON_LINES_MAX
    )
    most_chars = (
        permission_store.EVERYONE_CHARS_MAX if everyone else permission_store.PERSON_CHARS_MAX
    )
    return (
        f"{len(lines)} of {most_lines} lines, " f"{sum(map(len, lines))} of {most_chars} characters"
    )


def _numbered(lines: Sequence[str], start: int = 1, mark: str = "") -> list[str]:
    return [f"{n}. {mark}{line}" for n, line in enumerate(lines, start)]


def _label(target: Target) -> str:
    """How a note names the target: the stored name, never an id."""
    if target.everyone:
        return "everyone"
    return target.name or "that person"


def _numbers(value: object) -> list[int] | None:
    """*value* as a short list of distinct line numbers, or ``None`` when it is not one."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 2 * permission_store.PERSON_LINES_MAX:
        return None
    if any(isinstance(n, bool) or not isinstance(n, int) for n in value):
        return None
    return value if len(set(value)) == len(value) else None


def _lines_shown(own: Sequence[str], others: Sequence[str], target: Target) -> list[str]:
    """The numbered lines the compare step counts by: the target's own, then ``everyone``'s."""
    rows = [f"Lines for {_label(target)} ({_size(own, target.everyone)}):"]
    rows += _numbered(own) or ["(no lines)"]
    if others:
        rows.append("Lines for everyone on the shared list:")
        rows += _numbered(others, len(own) + 1, "(everyone) ")
    return rows


def new_line_problem(line: object) -> str:
    """Why *line* may not go on a card: the store's own answer, or ``"unsafe"`` for padding."""
    problem = permission_store.line_problem(line)
    if problem:
        return problem if problem in LINE_PROBLEM_TEXT else "unsafe"
    return "" if isinstance(line, str) and reads_as_written(line) else "unsafe"


def _plan_role(target: Target, role: object) -> Card | str:
    if target.everyone:
        return ROLE_EVERYONE_TEXT
    if role not in people.ROLES:
        return ROLE_UNKNOWN_TEXT
    if role == target.role:
        return f"No change: {_label(target)} is already a {role}."
    return Card("role", target, now_role=target.role, new_role=str(role))


def _plan_lines(
    cfg: Any, target: Target, line: object, replaces: object, covered_by: object
) -> Card | str:
    """The compare step: a note, or the card for the list after."""
    others: tuple[str, ...] = ()
    if target.everyone:
        stored = permission_store.everyone_lines()
        if stored is None:
            return UNCHECKABLE_TEXT
        own = stored
    else:
        if target.role == ROLE_MEMBER:
            return f"No change: {_label(target)} is a member and needs no line."
        found = permission_store.lines_for(cfg, target.key)
        if not found.checkable:
            return UNCHECKABLE_TEXT
        own, others = found.own, found.everyone
    if line is not None:
        problem = new_line_problem(line)
        if problem:
            return LINE_PROBLEM_TEXT[problem]
    shown = _lines_shown(own, others, target)
    if replaces is None:
        if line is None:
            return NOTHING_ASKED_TEXT
        # The first answer: the agent compares, then calls again with the numbers.
        return "\n".join(
            shown
            + [
                "Nothing was changed. Compare the new line with each line above, then "
                "call this tool again with the same person and line, and:",
                "- replaces: the numbers of this person's own lines the new line is "
                "wider than. They go when the new line is saved. An empty list when none.",
                "- covered_by: the numbers of lines above that already say or cover the "
                "new line. Then nothing is saved.",
            ]
        )
    goes, covers = _numbers(replaces), _numbers(covered_by)
    if goes is None or covers is None:
        return BAD_NUMBER_TEXT
    every = own + others
    if isinstance(line, str):
        folded = [person_resolver.fold(stored) for stored in every]
        if person_resolver.fold(line) in folded:
            at = folded.index(person_resolver.fold(line))
            return f"No change. Line {at + 1} already says this:\n{at + 1}. {every[at]}"
        if covers:
            if goes:
                return COVERED_AND_REPLACES_TEXT
            if not all(1 <= n <= len(every) for n in covers):
                return BAD_NUMBER_TEXT
            rows = [f"{n}. {every[n - 1]}" for n in sorted(covers)]
            return "\n".join(["No change. Saved lines already cover this:"] + rows)
    elif covers or not goes:
        return NOTHING_ASKED_TEXT
    if not all(1 <= n <= len(own) for n in goes):
        return BAD_NUMBER_TEXT
    after = tuple(stored for n, stored in enumerate(own, 1) if n not in goes)
    if isinstance(line, str):
        after += (line,)
    problem = permission_store.list_problem(after, everyone=target.everyone)
    if problem in ("too_many_lines", "too_many_chars"):
        ways = (
            "one wider line that replaces several"
            if target.everyone
            else "one wider line that replaces several, cleaning up their lines, removing "
            "a line, or making them a member"
        )
        return "\n".join(
            [f"No room: the list for {_label(target)} would be over its limit."]
            + shown
            + [f"Nothing was changed. Ways out: {ways}."]
        )
    if problem:
        return LINE_PROBLEM_TEXT["unsafe"]
    return Card(
        "lines",
        target,
        now=tuple(own),
        goes=tuple(sorted(goes)),
        comes=(line,) if isinstance(line, str) else (),
        after=after,
    )


def _plan(cfg: Any, body: dict[str, Any], is_owner: Callable[[str], bool]) -> Card | str:
    """What a ``propose`` call asks for: a card to post, or the note to answer."""
    target = person_resolver.find(cfg, body.get("person"), is_owner=is_owner)
    if isinstance(target, str):
        return target
    role, line = body.get("role"), body.get("line")
    replaces, covered_by = body.get("replaces"), body.get("covered_by")
    if role is not None:
        if line is not None or replaces or covered_by:
            return ONE_CHANGE_TEXT
        return _plan_role(target, role)
    return _plan_lines(cfg, target, line, replaces, covered_by)


def _list_text(cfg: Any, is_owner: Callable[[str], bool]) -> str:
    """The stored roles, names and lines, for the owner's DM."""
    from kiro_crew.slack import shared_access

    rows = ["Roles and permission lines for Slack shared access:"]
    seen: set[str] = set()
    readable = True
    for sender_id in shared_access.listed_ids(cfg):
        if not isinstance(sender_id, str) or is_owner(sender_id):
            continue
        target = person_resolver.find(cfg, f"<@{sender_id}>", is_owner=is_owner)
        if isinstance(target, str) or target.key in seen:
            continue
        seen.add(target.key)
        who = target.name or f"<@{target.sender_id}> (no stored name)"
        if target.role == ROLE_MEMBER:
            rows.append(f"{who}: member")
            continue
        found = permission_store.lines_for(cfg, target.key)
        readable = readable and found.checkable
        if found.own:
            rows.append(f"{who}: guest, {_size(found.own, False)}")
            rows += [f"  {row}" for row in _numbered(found.own)]
        else:
            rows.append(f"{who}: guest, no lines of their own")
    if len(rows) == 1:
        rows.append("Nobody is on the shared list.")
    everyone = permission_store.everyone_lines()
    if everyone is None or not readable:
        rows.append("Some permission lines cannot be read right now. Look at the Slack setup page.")
    if everyone:
        rows.append(f"Everyone on the shared list: {_size(everyone, True)}")
        rows += [f"  {row}" for row in _numbered(everyone)]
    elif everyone is not None:
        rows.append("Everyone on the shared list: no lines")
    return "\n".join(rows)


# ---------------------------------------------------------------------------
# The waiting cards
# ---------------------------------------------------------------------------


@dataclass
class _Waiting:
    card: Card
    channel: str
    #: The card's text as posted, one Slack section each; the redraw keeps it.
    sections: list[Section]
    made_at: float
    #: The card's own message ts; ``""`` until Slack answered the post.
    ts: str = ""


#: ``card id -> the card that waits for the owner's press``. In memory on purpose:
#: a press after a restart finds nothing and stores nothing.
_waiting: dict[str, _Waiting] = {}
#: ``turn task -> the cards that turn has posted``, so text that steers the agent
#: inside the owner's turn cannot flood the thread or push out a waiting card.
_posted_by_turn: "weakref.WeakKeyDictionary[asyncio.Task[Any], int]" = weakref.WeakKeyDictionary()


def _drop_lapsed(*, make_room: bool = False) -> None:
    """Forget the lapsed cards; with *make_room*, also the oldest ones over the bound.

    Only a new card makes room. A press adds none, so it never ends another card.
    """
    now = clock()
    for card_id in [k for k, w in _waiting.items() if now - w.made_at >= LAPSE_SECS]:
        _waiting.pop(card_id, None)
    while make_room and len(_waiting) >= _WAITING_MAX:
        _waiting.pop(next(iter(_waiting)), None)


def _shown(sections: Sequence[Section]) -> str:
    """A card's whole text, for the message's fallback text.

    Slack reads the fallback as mrkdwn (notifications show it), so a plain
    section's text is escaped here: a mention or a link inside stored text is shown
    as written and reaches nobody. The plain section itself holds the text as stored.
    """
    from kiro_crew.slack.format import escape_mrkdwn

    return "\n".join(
        escape_mrkdwn(section.text) if section.plain else section.text for section in sections
    )


def _blocks(
    sections: Sequence[Section], card_id: str = "", *, move: bool = False
) -> list[dict[str, Any]]:
    """The card: its text, and its buttons while it waits (*card_id* given).

    A move card has three: save and remove the lessons, save and keep them, cancel.
    """
    blocks: list[dict[str, Any]] = [
        {
            "type": "section",
            "text": (
                {"type": "plain_text", "text": section.text, "emoji": False}
                if section.plain
                else {"type": "mrkdwn", "text": section.text}
            ),
        }
        for section in sections
    ]
    if not card_id:
        return blocks

    def button(action_id: str, label: str) -> dict[str, Any]:
        return {
            "type": "button",
            "action_id": action_id,
            "value": card_id,
            "text": {"type": "plain_text", "text": label},
        }

    if move:
        buttons = [
            button(SAVE_REMOVE_ACTION_ID, "Save and remove the lessons"),
            button(SAVE_ACTION_ID, "Save, keep the lessons"),
        ]
    else:
        buttons = [{**button(SAVE_ACTION_ID, "Save"), "style": "primary"}]
    blocks.append({"type": "actions", "elements": buttons + [button(CANCEL_ACTION_ID, "Cancel")]})
    return blocks


def _audit(caller: str, operation: str, outcome: str, resources: str, error: str = "") -> None:
    """One security-log row. It never holds a line's or a name's text."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller or "unknown",
            operation=f"{OPERATION}.{operation}",
            outcome=outcome,
            source="slack_shared_access",
            resources=resources,
            error=error,
        )
    except Exception:  # an audit failure must not change the answer
        logger.debug("permissions audit failed", exc_info=True)


async def _slack_name(slack: Any, cfg: Any, sender_id: str, is_owner: Callable[[str], bool]) -> str:
    """Slack's own name for *sender_id* when it may be offered for storing, else ``""``.

    Offered only when it may be stored as it is, shows as written, and names no
    listed person who already has a stored name.
    """
    try:
        profile = await slack.get_user_profile(sender_id)
    except Exception:
        return ""
    if not isinstance(profile, dict):
        return ""
    for field in ("real_name", "display_name"):
        name = profile.get(field)
        if not isinstance(name, str) or people.name_problem(name.strip()):
            continue
        name = name.strip()
        if (
            reads_as_written(name)
            and _passes_channel_display(name)
            and not await asyncio.to_thread(person_resolver.name_in_use, cfg, name, is_owner)
        ):
            return name
    return ""


def _passes_channel_display(text: str) -> bool:
    """Whether Slack's own display pass would post *text* unchanged.

    The pass every code-channel post goes through (``surface.display_text``): it
    redacts credentials and links that send data out. Text it would change is not
    put on a card. A pass that fails counts as a change.
    """
    from kiro_crew.slack.code_channels import surface

    try:
        return surface.display_text(text, mentions=False) == text
    except Exception:
        logger.debug("the display pass failed on a card's text", exc_info=True)
        return False


async def _post_card(session_key: str, opener: Opener, card: Card) -> str:
    """Post *card* in the thread of *opener*'s turn and keep its waiting record."""
    # circular import: slack.handler imports the modules that call this.
    from kiro_crew.slack import handler
    from kiro_crew.slack.code_channels import surface

    slack = surface.slack()
    if slack is None or not await surface.outbound_permitted():
        return POST_FAILED_TEXT
    # Not on a move card: a move stores a role or lines, never a name, and its
    # "saves nothing new" card has no row that would show one.
    if card.kind == "role" and card.target.by_mention and not card.target.name and not card.lessons:
        card.first_name = await _slack_name(
            slack, handler.slack_cfg(), card.target.sender_id, handler.is_owner
        )
    # Asked again after the awaits, right before the post: the turn may have ended,
    # or a listed person's text may have entered the session meanwhile.
    if owner_turn(session_key) is not opener:
        return NOT_OWNER_TURN_TEXT
    turn = opener.task()
    if turn is None or _posted_by_turn.get(turn, 0) >= _TURN_CARDS_MAX:
        return TOO_MANY_CARDS_TEXT
    sections = card.sections(surface.owner_name())
    # A card shows exactly what Save stores, so text the channel would redact is
    # never posted and never stored: the card is refused, not redrawn differently.
    if not all(_passes_channel_display(section.text) for section in sections if section.plain):
        _audit(session_key, "card", "denied", f"kind={card.kind}", "text the channel redacts")
        return CARD_TEXT_REFUSED_TEXT
    _posted_by_turn[turn] = _posted_by_turn.get(turn, 0) + 1
    card_id = uuid.uuid4().hex
    _drop_lapsed(make_room=True)
    waiting = _waiting[card_id] = _Waiting(card, opener.channel, sections, clock())
    resources = f"card={card_id} kind={card.kind} target={card.target.key}"
    if card.lessons:
        resources += f" lessons={len(card.lessons)}"
    try:
        ts = await slack.post_blocks(
            opener.channel,
            _blocks(sections, card_id, move=bool(card.lessons)),
            _shown(sections),
            thread_ts=opener.post_thread_ts,
        )
    except Exception:
        logger.warning("a permissions card could not be posted", exc_info=True)
        ts = ""
    if not ts:
        _waiting.pop(card_id, None)
        _audit(session_key, "card", "error", resources, "post failed")
        return POST_FAILED_TEXT
    waiting.ts = str(ts)
    _audit(session_key, "card", "allowed", resources)
    return CARD_POSTED_TEXT


async def answer(session_key: str, body: object, *, marked: bool = False) -> str:
    """The ``permissions`` tool's answer for the attested caller *session_key*.

    *marked* is the route's own reading of the session mark, taken as the request
    arrived. Text only: a card is a Slack post this function makes.
    """
    # circular import: slack.handler imports the modules that call this.
    from kiro_crew.slack import handler

    opener = None if marked else owner_turn(session_key)
    if opener is None:
        _audit(session_key, "ask", "denied", "-", "not the owner's own Slack turn")
        return NOT_OWNER_TURN_TEXT
    action = body.get("action") if isinstance(body, dict) else None
    cfg = handler.slack_cfg()
    if action == "list":
        if not opener.dm:
            return ASK_IN_DM_TEXT
        return await asyncio.to_thread(_list_text, cfg, handler.is_owner)
    if action == "propose" and isinstance(body, dict):
        if _channel_top_level(opener):
            return ASK_IN_THREAD_TEXT
        planned = await asyncio.to_thread(_plan, cfg, body, handler.is_owner)
        if isinstance(planned, str):
            return planned
        return await _post_card(session_key, opener, planned)
    if action == "move" and isinstance(body, dict):
        if not opener.dm:
            return ASK_IN_DM_TEXT
        from kiro_crew.slack import permission_move

        return await permission_move.answer(session_key, opener, cfg, body.get("items"))
    return BAD_REQUEST_TEXT


# ---------------------------------------------------------------------------
# The press
# ---------------------------------------------------------------------------


def _store(cfg: Any, card: Card) -> str:
    """Write what *card* shows, if what it showed as "Now" is still stored."""
    from kiro_crew.slack import shared_access

    target = card.target
    if target.everyone:
        # ``everyone`` is the live list: with sharing off or nobody on it, nothing is stored.
        if not shared_access.listed_ids(cfg):
            return people.STALE
    else:
        found = people.resolve(cfg, target.key)
        if found is None or found.key != target.key:
            return people.STALE
    if card.kind == "role":
        return people.set_role(
            target.key, card.new_role, expect=card.now_role, first_name=card.first_name or None
        )
    return permission_store.set_lines(target.key, card.after, expect=card.now)


async def handle_press(orch: Any, payload: dict[str, Any]) -> bool:
    """A press on Save or Cancel. Only the owner's press on a waiting card stores anything."""
    # circular import: slack.handler imports the modules that call this.
    from kiro_crew.slack import handler
    from kiro_crew.slack.code_channels import surface

    channel = str((payload.get("channel") or {}).get("id") or "")
    user = str((payload.get("user") or {}).get("id") or "")
    message = payload.get("message") or {}
    msg_ts = str(message.get("ts") or "")
    thread_ts = str(message.get("thread_ts") or "") or None
    action = (payload.get("actions") or [{}])[0] or {}
    action_id, card_id = str(action.get("action_id") or ""), str(action.get("value") or "")
    resources = f"card={card_id} channel={channel}"
    slack = surface.slack()

    async def tell(text: str) -> None:
        if slack is None or not (channel and user):
            return
        try:
            await slack.post_ephemeral(channel, user, text, thread_ts=thread_ts)
        except Exception:
            logger.debug("permissions press reply failed", exc_info=True)

    if not handler.is_owner(user):
        from kiro_crew.slack.shared_access import SHARED_OWNER_ONLY_TEXT

        _audit(user, "press", "denied", resources, "not the owner")
        await tell(SHARED_OWNER_ONLY_TEXT)
        return True
    _drop_lapsed()
    waiting = _waiting.get(card_id)
    if waiting is None or not msg_ts or waiting.ts != msg_ts or waiting.channel != channel:
        # Lapsed, pressed before, made before a restart, or not a card code drew.
        _audit(user, "press", "denied", resources, "no waiting card")
        await tell(LAPSED_TEXT)
        return True
    # Taken before anything awaits, so a second press finds nothing.
    _waiting.pop(card_id, None)
    card = waiting.card
    resources += f" kind={card.kind} target={card.target.key}"
    if action_id not in (SAVE_ACTION_ID, SAVE_REMOVE_ACTION_ID):
        outcome = CANCELLED_TEXT
        _audit(user, "cancel", "allowed", resources)
    else:
        result = await asyncio.to_thread(_store, handler.slack_cfg(orch), card)
        if result == people.OK:
            outcome = SAVED_TEXT
            _audit(user, "save", "allowed", resources)
            if action_id == SAVE_REMOVE_ACTION_ID and card.lessons:
                # Only now, after the role or the lines are stored, and only a lesson
                # this card shows whose stored text is still the card's.
                from kiro_crew.slack import permission_move

                outcome = await permission_move.remove_lessons(card, user, resources)
        else:
            stale = result in (people.STALE, people.LINKED)
            outcome = STALE_TEXT if stale else NOT_SAVED_TEXT
            _audit(user, "save", "denied" if stale else "error", resources, result)
    sections = [*waiting.sections, Section(f"*{outcome}*")]
    try:
        if slack is not None:
            await slack.update_message(channel, msg_ts, _shown(sections), _blocks(sections))
            return True
    except Exception:
        logger.warning("a pressed permissions card could not be redrawn", exc_info=True)
    await tell(outcome)
    return True
