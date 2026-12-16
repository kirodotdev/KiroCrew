"""The one-time move of old permission lessons into roles and permission lines.

Before roles and lines existed, a grant such as "Sam may ask to build PRs" lived as a
saved lesson. Code cannot tell a permission lesson from another lesson, so the move is
one ask: the owner says ``move my permission lessons`` in their DM, the agent reads the
lessons and calls the ``permissions`` tool once with one item per lesson and person.

Code checks each item against the store, never against the agent's words: the lesson
exists, its whole text can be shown, no listed person saved it as their own tip, the
person resolves to one listed person, a role is ``member``, a line passes the line
check and the list after fits. It then draws one move card per person with each
lesson's whole text (in a plain section, which Slack does not interpret, so a mention
inside pings nobody), where it came from, and what the press would save. The card's press is ``slack.permission_cards.handle_press``: it stores the
role or the lines first, and only "Save and remove the lessons" then removes a lesson,
only one this card shows, and only while its stored text still equals the card's. The
pressed card keeps the removed text, which is the undo.

A lesson's "may not" half is not kept: lines only allow, and the card says so.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.slack import permission_cards, permission_store, person_resolver
from kiro_crew.slack.people import ROLE_MEMBER
from kiro_crew.slack.permission_cards import Card, Section
from kiro_crew.slack.person_resolver import Target

logger = logging.getLogger(__name__)

#: The most items one call may hold, and the most lessons one card shows.
ITEMS_MAX = 20
LESSONS_PER_CARD = 8
#: The longest lesson a card shows whole.
LESSON_SHOWN_MAX = 1500
ITEMS_TEXT = (
    f"Give items: one per lesson and person, at most {ITEMS_MAX}, each with the lesson "
    "(its id or its whole text), the person as the lesson writes them, and role member "
    "or one line. Nothing was changed."
)
LESSONS_UNREADABLE_TEXT = (
    "The saved lessons cannot be read here, so nothing can be moved. Nothing was changed."
)
NOT_KEPT_TEXT = 'A "may not" half of a lesson is not kept: lines only allow.'
#: Code cannot tell who said a lesson's words: only a member's own tip carries a
#: mark of the person (see :func:`_saved_by_a_listed_person`).
WHOSE_WORDS_TEXT = (
    "Code cannot tell whose words a lesson holds: a person on the list may have said "
    "them in a thread. Save only a grant you gave."
)
REMOVES_TEXT = (
    '"Save and remove the lessons" also removes the lessons above from your saved '
    "lessons. This card keeps their text."
)


@dataclass
class _Group:
    """The items that name one person: what their card would save and show."""

    target: Target
    items: list[int] = field(default_factory=list)
    lessons: list[Any] = field(default_factory=list)
    member: bool = False
    lines: list[str] = field(default_factory=list)


def _origin(lesson: Any) -> str:
    """Where a lesson came from, as the card says it."""
    if lesson.source == "user_explicit":
        return "saved with the learn tool in a chat"
    if lesson.source:
        return "saved by the agent from a chat, not typed by you"
    return "where it was saved is not recorded"


def sections(card: Card, change: list[str], tail: Section) -> list[Section]:
    """A move card's text: who, each lesson whole, what the press saves and removes.

    Each lesson has a plain section of its own, with its text as stored: Slack does
    not interpret a plain section, so nothing in it is drawn as markup, a mention
    inside pings nobody, and it does not read as a row of the card outside its
    section. The message's fallback text escapes it (``permission_cards._shown``).
    """
    out = [Section(f"Move of permission lessons for {card.who()}")]
    for n, lesson in enumerate(card.lessons, 1):
        out.append(Section(f"Lesson {n} ({_origin(lesson)}):\n{lesson.text}", plain=True))
    if card.kind == "role" and card.now_role == card.new_role:
        change = [f"Saves nothing new: this person is already a {card.new_role}."]
        if card.new_role == ROLE_MEMBER:
            change.append("A member needs no line.")
    elif card.kind == "lines" and not card.comes:
        change = ["Saves nothing new: the saved lines already say this."] + change
    else:
        change = ["Saves:"] + change
    out.append(Section("\n".join(card.name_row() + change), plain=True))
    out.append(Section("\n".join([WHOSE_WORDS_TEXT, NOT_KEPT_TEXT, REMOVES_TEXT, tail.text])))
    return out


def _saved_by_a_listed_person(lesson: Any) -> bool:
    """Whether a listed person saved *lesson*: its stamp's id is a person key.

    Also true after that person was removed or made a guest. The owner's own lessons
    carry no stamp or another kind of id.

    The stamp is the first sign; the member-tip source is the second, for a row whose
    stamp was lost.

    shortcut: only a member's own tip carries this mark. A lesson saved from a listed
    person's words another way carries none: for example a helper agent's
    ``learn_add``, a lesson saved before that person's words were gated, or a
    consolidation pass that ran after they were removed. So every move card says code
    cannot tell whose words a lesson holds (:data:`WHOSE_WORDS_TEXT`). Upgrade when
    every lesson writer records the person key.
    """
    # Here, not at the top: the gate module is large, and a card that is not a move
    # never needs it.
    from kiro_crew.memory_origin_gate import LESSON_SOURCE_MEMBER_TIP
    from kiro_crew.slack.turn_requester import stamp_person_key

    return bool(stamp_person_key(lesson.written_by)) or lesson.source == LESSON_SOURCE_MEMBER_TIP


def _find_lesson(lessons: list[Any], ref: object) -> Any:
    """The one stored lesson *ref* names by id or by whole text, or why there is none."""
    if not isinstance(ref, str) or not ref.strip():
        return "it names no lesson"
    wanted = ref.strip()
    hits = [le for le in lessons if le.key and le.key == wanted]
    if not hits:
        folded = wanted.casefold()
        hits = [
            le
            for le in lessons
            if folded in (le.text.strip().casefold(), le.selector.strip().casefold())
        ]
    distinct = {(le.text, le.selector, le.repo_scope): le for le in hits}
    if not distinct:
        return "no saved lesson has this id or this whole text"
    if len(distinct) > 1:
        return "more than one saved lesson has this text"
    lesson = next(iter(distinct.values()))
    if _saved_by_a_listed_person(lesson):
        return "the lesson was saved by another person, so it is not the owner's to move"
    # The check every card's text goes through before it is posted, asked here per
    # lesson so one such lesson is skipped and the person's other lessons still go.
    if len(lesson.text) > LESSON_SHOWN_MAX or not permission_cards._passes_channel_display(
        lesson.text
    ):
        return "the lesson's text cannot be shown whole on a card"
    return lesson


def _take(
    cfg: Any,
    lessons: list[Any],
    n: int,
    item: object,
    groups: dict[str, _Group],
    is_owner: Callable[[str], bool],
) -> str:
    """Add item *n* to its person's group, or answer why it is skipped."""
    if not isinstance(item, dict):
        return "it is not an item"
    lesson = _find_lesson(lessons, item.get("lesson"))
    if isinstance(lesson, str):
        return lesson
    target = person_resolver.find(cfg, item.get("person"), is_owner=is_owner)
    if isinstance(target, str):
        return target
    role, line = item.get("role"), item.get("line")
    if (role is None) == (line is None):
        return "give role member or one line, not both and not neither"
    if role is not None:
        if target.everyone:
            return permission_cards.ROLE_EVERYONE_TEXT
        if role != ROLE_MEMBER:
            return "a move can give the role member only"
    else:
        problem = permission_cards.new_line_problem(line)
        if problem:
            return permission_cards.LINE_PROBLEM_TEXT[problem]
    group = groups.setdefault(target.key, _Group(target))
    if lesson not in group.lessons:
        if len(group.lessons) >= LESSONS_PER_CARD:
            return "the card for this person is full; ask again for the rest"
        group.lessons.append(lesson)
    group.items.append(n)
    if role is not None:
        group.member = True
    elif isinstance(line, str):
        group.lines.append(line)
    return ""


def _group_card(cfg: Any, group: _Group) -> Card | str:
    """The move card for one person, or why all their items are skipped."""
    target, lessons = group.target, tuple(group.lessons)
    if not target.everyone and (group.member or target.role == ROLE_MEMBER):
        # A member needs no line: the role is all the card saves.
        return Card("role", target, now_role=target.role, new_role=ROLE_MEMBER, lessons=lessons)
    if target.everyone:
        stored = permission_store.everyone_lines()
        if stored is None:
            return permission_cards.UNCHECKABLE_TEXT
        own = stored
    else:
        found = permission_store.lines_for(cfg, target.key)
        if not found.checkable:
            return permission_cards.UNCHECKABLE_TEXT
        own = found.own
    # Only this list's own lines count as already saved: the press stores only while
    # that list is unchanged, so a card that leaves a line out is still right then. A
    # line the ``everyone`` list says is saved for the person too; removing the
    # ``everyone`` line later, or before the press, does not take the grant with it.
    said = {person_resolver.fold(line) for line in own}
    comes: list[str] = []
    for line in group.lines:
        if person_resolver.fold(line) not in said:
            said.add(person_resolver.fold(line))
            comes.append(line)
    after = tuple(own) + tuple(comes)
    if permission_store.list_problem(after, everyone=target.everyone):
        return (
            "no room: this person's list would be over its limit. Ask for one wider "
            "line in place of several, or make them a member"
        )
    return Card("lines", target, now=tuple(own), comes=tuple(comes), after=after, lessons=lessons)


def _plan(
    cfg: Any, state: Any, items: list[Any], is_owner: Callable[[str], bool]
) -> tuple[list[Card], list[str]] | str:
    """The move cards to post and the skipped items with their reasons."""
    from kiro_crew.dashboard.handlers.permission_lessons import owner_lessons

    lessons = owner_lessons(state)
    if lessons is None:
        return LESSONS_UNREADABLE_TEXT
    groups: dict[str, _Group] = {}
    skipped: list[str] = []
    for n, item in enumerate(items, 1):
        reason = _take(cfg, lessons, n, item, groups, is_owner)
        if reason:
            skipped.append(f"- item {n}: {reason}")
    cards: list[Card] = []
    for group in groups.values():
        card = _group_card(cfg, group)
        if isinstance(card, str):
            skipped += [f"- item {n}: {card}" for n in group.items]
        else:
            cards.append(card)
    return cards, skipped


async def answer(session_key: str, opener: Any, cfg: Any, items: object) -> str:
    """The tool's answer to a move: the cards made and the items skipped, with reasons."""
    # circular import: slack.handler imports the modules that call this.
    from kiro_crew.slack import handler

    if not isinstance(items, list) or not items or len(items) > ITEMS_MAX:
        return ITEMS_TEXT
    planned = await asyncio.to_thread(
        _plan, cfg, handler.get_dashboard_state(), items, handler.is_owner
    )
    if isinstance(planned, str):
        return planned
    cards, skipped = planned
    made = 0
    for card in cards:
        result = await permission_cards._post_card(session_key, opener, card)
        if result == permission_cards.NOT_OWNER_TURN_TEXT:
            return result
        if result == permission_cards.CARD_POSTED_TEXT:
            made += 1
        else:
            skipped.append(f"- a card for {len(card.lessons)} lesson(s): {result}")
    rows = [f"Move cards posted: {made}, one per person."]
    if skipped:
        rows += ["Skipped:"] + skipped
    rows.append("Nothing is saved or removed until the owner presses a button on a card.")
    return "\n".join(rows)


async def remove_lessons(card: Card, user: str, resources: str) -> str:
    """Remove the lessons *card* shows, after its save; the outcome line for the card."""
    # circular import: slack.handler imports the modules that call this.
    from kiro_crew.dashboard.handlers.permission_lessons import remove_owner_lesson
    from kiro_crew.slack import handler

    state: Any = handler.get_dashboard_state()
    removed = 0
    for lesson in card.lessons:
        if await asyncio.to_thread(remove_owner_lesson, state, lesson):
            removed += 1
    if removed:
        # Here, on the event loop: the push writes to the dashboard's own queues.
        try:
            state.push_refresh("lessons")
        except Exception:
            logger.debug("lessons refresh push failed", exc_info=True)
    total = len(card.lessons)
    permission_cards._audit(user, "move", "allowed", f"{resources} removed={removed}/{total}")
    if removed == total:
        return f"Saved. Removed {removed} of {total} lessons. This card keeps their text."
    return (
        f"Saved. Removed {removed} of {total} lessons. A lesson whose stored text "
        "changed, or that could not be removed, was left."
    )
