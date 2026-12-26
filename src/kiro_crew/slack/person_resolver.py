"""Which listed person the owner's words name, for the ``permissions`` tool.

The owner writes "make Ana a member" or "make <@U0ANA00001> a member". The agent
passes the person as the owner wrote them and this module resolves them: a Slack
mention by its id, the word ``everyone``, or a plain name. The agent never maps a
name to an id itself and no answer here gives it one.

A plain name is matched against stored names only (``slack.people``), which only the
owner sets, so a listed person who renames themself in Slack to another person's
name is not picked by it. Both sides are folded as ``slack.sender_label`` folds a
name (NFKC, case, spaces) and nothing else: no accents, look-alike letters or
spelling distance. A person matches when the name equals their whole stored name or
its first word. Exactly one match is a person; two or none is a note for the owner.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, NamedTuple

from kiro_crew.config.sections_slack import is_slack_user_id
from kiro_crew.slack import people, shared_access

#: A Slack mention as a message carries it, with or without its label.
_MENTION = re.compile(r"<@([UW][A-Z0-9]{1,19})(?:\|[^<>]*)?>")

NOT_LISTED_TEXT = (
    "That person is not on the shared list. Nothing was changed. The owner adds people "
    "on the Slack setup page: Settings > Messaging Channels > Slack > Share Slack access."
)
OWNER_TEXT = "The owner has no role and no lines to change. Nothing was changed."
NO_PERSON_TEXT = "Name one person, by @-mention or by their stored name, or say everyone."
NO_MATCH_TEXT = (
    'No one on the shared list has the stored name "{name}". Nothing was changed. Use an '
    "@-mention, or give the person a name on the Slack setup page first."
)
SEVERAL_TEXT = (
    'The name "{name}" fits more than one person on the shared list. Nothing was changed. '
    "Use an @-mention."
)


class Target(NamedTuple):
    """Who a change is for.

    ``key`` is where the role and the lines are stored: a person's key as
    ``slack.people.resolve`` gives it, or ``everyone``. ``sender_id`` is that key's
    Slack id (``""`` for everyone). ``by_mention`` says the owner named the person by
    mention or id, which is when a first Role card may offer Slack's own name.
    """

    key: str
    sender_id: str = ""
    name: str = ""
    role: str = ""
    by_mention: bool = False

    @property
    def everyone(self) -> bool:
        return self.key == people.EVERYONE


def fold(text: str) -> str:
    """*text* as names are compared: NFKC, case and runs of spaces folded."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _person(cfg: Any, sender_id: str, *, by_mention: bool) -> Target | None:
    """The listed person behind *sender_id*, or ``None`` for anyone not on the live list."""
    found = people.resolve(cfg, people.person_key(people.CHANNEL_SLACK, sender_id))
    if found is None:
        return None
    parts = people.split_key(found.key)
    return Target(found.key, parts[1] if parts else sender_id, found.name, found.role, by_mention)


def find(cfg: Any, person: object, *, is_owner: Any) -> Target | str:
    """The target *person* names, or the note to answer when it names none.

    *is_owner* is the caller's own owner test for a Slack id: the owner is never a
    target, also when the owner's id is on the list.
    """
    if not isinstance(person, str) or not person.strip():
        return NO_PERSON_TEXT
    text = person.strip()
    mention = _MENTION.fullmatch(text)
    # A bare id counts as one only when it is a listed person's or the owner's: an
    # upper-case stored name ("UMA") has an id's shape too.
    if mention:
        sender_id = mention.group(1)
    elif is_slack_user_id(text):
        sender_id = text
    else:
        sender_id = ""
    if sender_id:
        if is_owner(sender_id):
            return OWNER_TEXT
        found = _person(cfg, sender_id, by_mention=True)
        if found is not None:
            return found
        if mention:
            return NOT_LISTED_TEXT
    wanted = fold(text.removeprefix("@"))
    if not wanted:
        return NO_PERSON_TEXT
    if wanted == people.EVERYONE:
        return Target(people.EVERYONE)
    matches = _named(cfg, wanted, is_owner)
    shown = " ".join(text.split())[: people.NAME_MAX]
    if len(matches) == 1:
        return matches[0]
    return (SEVERAL_TEXT if matches else NO_MATCH_TEXT).format(name=shown)


def _named(cfg: Any, wanted: str, is_owner: Any) -> list[Target]:
    """The listed people whose stored name, or its first word, is the folded *wanted*.

    One entry per stored person: two listed ids linked to one entry are one match.
    """
    matches: dict[str, Target] = {}
    for sender_id in shared_access.listed_ids(cfg):
        if not isinstance(sender_id, str) or is_owner(sender_id):
            continue
        found = _person(cfg, sender_id, by_mention=False)
        if found is None or not found.name:
            continue
        stored = fold(found.name)
        if wanted in (stored, stored.split(" ", 1)[0]):
            matches.setdefault(found.key, found)
    return list(matches.values())


def name_in_use(cfg: Any, name: str, is_owner: Any) -> bool:
    """Whether *name*, or its first word, already names a listed person, or is ``everyone``.

    A person sets their own Slack name, so one that a stored name already answers to
    is never offered for storing: they would be picked by another person's name.
    """
    for wanted in {fold(name), fold(name).split(" ", 1)[0]}:
        if wanted == people.EVERYONE or _named(cfg, wanted, is_owner):
            return True
    return False
