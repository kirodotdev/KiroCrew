"""What a consolidation pass may say about the person it talks with.

A pass that guesses a name writes it into history and memory, and every later
session reads that memory back as if the person had said it. So the prompt asks
for "the user" unless the person named themselves, and the code keeps a NEW name
fact only when its value appears in a turn the person wrote.

The same holds for what the person wants. The assistant's own habit is no preference,
and a permission given for one chat or one hour is no rule for the next chat.

shortcut: the code check reads no meaning. It stops a name that appears nowhere
in the person's words (an email address does not count as their words), and
cannot tell a quoted coworker from the person speaking about themself. A name
the store already holds is changed only by the paths every other fact takes.
shortcut: a process that never learned the configured owner id (the
``kirocrew consolidate`` command, when the gateway was started with one) cannot
tell the owner's stamped turns from another person's, so a name the owner wrote
there is dropped, never invented; read the owner id in that process if this
matters.
"""

from __future__ import annotations

import logging
import re
import unicodedata

#: The rule every consolidation prompt carries about the person.
PERSON_FACTS_RULE = (
    "About the person you are talking with: write only what they said themselves. "
    'Call them "the user", with singular they, unless a USER turn below states their '
    'name in their own words ("I\'m Sam", "call me Sam") or the note on who wrote the '
    "turns names them. Never take a name, role, employer, pronouns or location from a "
    "username, an email address, a path, the assistant's words or the stored memory "
    "in this prompt, and never guess one. Store a name exactly as the user wrote it, "
    "in their script. When the user states a name that differs from one in memory, "
    "theirs is right."
    "\n\nA preference is what the user asked for or said they want. How the assistant "
    "answered (its language, length, format or tone) is not one, and neither is the "
    "language of the chat. Write a preference about the reply language as a sentence "
    'that says so ("The user wants replies in <language>"), never as the bare name of '
    "the language."
    "\n\nAn instruction or a permission the user gave for one chat, for one task or for "
    "the work of the next while ends with it. It is never a fact, a preference, a project "
    "rule or a lesson. A summary or an episode that tells what was done under it also says "
    "that it held only there, and that such a permission does not cover later work. An "
    "instruction or a prohibition the user gave without such a limit is kept as they said "
    "it. One they gave for every chat until a date is kept together with that date."
    "\n\nThese rules leave out nothing else: facts about a project are kept as before."
)

# ``user.name`` and its spellings; ``user.pet.name`` and ``user.team_name`` are
# about someone else, and a shared Crew's ``user.<person>.name`` names a writer the
# system stamped.
_NAME_KEY = re.compile(
    r"user\.(?:profile\.|identity\.)?"
    r"(?:(?:first|last|full|given|family|middle|preferred|display|real|legal|nick|"
    r"english|chinese|native|birth)_?)?(?:name|surname)(?:_[a-z]{2})?"
)
# Starts only where a run of address characters starts, so a long run with no "@"
# (a pasted blob) is scanned once, not once per character.
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Characters a path, an email address or an identifier puts around a login
# ("/srv/rkim", "rkim@", "rkim.py", "j_rkim"); a name inside one is not a name.
_TOKEN_BEFORE = r"(?<![/@\\.-])(?<![^\W_]_)"
_TOKEN_AFTER = r"(?![/@\\-])(?!_[^\W_])(?!\.\w)"
# Scripts written without spaces between words (Thai, Lao, Myanmar, Khmer, kana,
# CJK ideographs, Hangul): a name in one of them sits right next to other letters
# of its script.
_UNSPACED = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff"
    "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]"
)


def is_name_key(key: object) -> bool:
    """Whether *key* holds the person's own name."""
    return isinstance(key, str) and _NAME_KEY.fullmatch(key) is not None


def _normal(text: str) -> str:
    """*text* in one Unicode form, with one apostrophe."""
    return unicodedata.normalize("NFC", text).replace("’", "'")


def _text(message: dict) -> str | None:
    """The message's text, with every email address blanked out."""
    content = message.get("content")
    return _EMAIL.sub(" ", _normal(content)) if isinstance(content, str) else None


def _from_the_person(message: dict) -> bool:
    """Whether *message* is a user turn the person (or the owner, on a shared Crew) wrote.

    An agent relay, an automation turn (every injected envelope
    :func:`kiro_crew.session_summary.is_injected_text` names, and a cron run stamped
    with the automation principal) and a turn stamped with another person never
    are. An unstamped user turn (a channel turn, an older transcript) is.
    """
    from kiro_crew.memory_origin_gate import TURN_AGENT, classify_turn
    from kiro_crew.session_summary import is_injected_text
    from kiro_crew.shared_crew.attribution import is_person, message_author
    from kiro_crew.shared_crew.contracts import PrincipalKind
    from kiro_crew.shared_crew.owner import is_owner_principal

    text = _text(message)
    if message.get("role") != "user" or text is None or is_injected_text(text):
        return False
    if classify_turn(message) == TURN_AGENT:
        return False
    author = message_author(message.get("meta"))
    if is_person(author):
        return is_owner_principal(author)
    return author.kind is PrincipalKind.UNKNOWN


def person_wrote(value: object, messages: list[dict]) -> bool:
    """Whether *value* appears, as a whole word, in a turn of *messages* the person wrote."""
    name = _normal(str(value).strip()) if isinstance(value, (str, int, float)) else ""
    if not name:
        return False
    found = re.compile(_TOKEN_BEFORE + re.escape(name) + _TOKEN_AFTER, re.I)
    return any(_from_the_person(m) and _holds_word(_text(m) or "", found, name) for m in messages)


def _in_spaced_word(char: str) -> bool:
    """Whether *char* is part of a word in a script that spaces its words.

    A letter, a digit and a combining mark (an Indic vowel sign, an accent) all
    are; a Thai, Lao, Myanmar, Khmer, kana, CJK or Hangul character is not, since
    a name in those scripts sits right next to other letters.
    """
    return unicodedata.category(char)[0] in "LNM" and not _UNSPACED.match(char)


def _holds_word(text: str, found: re.Pattern[str], name: str) -> bool:
    """Whether *found* matches *text* somewhere the name is a whole word.

    A side is checked only where the name itself ends in a spaced-script
    character there; the neighbour on that side must not be one.
    """
    check_start, check_end = _in_spaced_word(name[0]), _in_spaced_word(name[-1])
    pos = 0
    while (match := found.search(text, pos)) is not None:
        start, end = match.span()
        if not (check_start and start > 0 and _in_spaced_word(text[start - 1])) and not (
            check_end and end < len(text) and _in_spaced_word(text[end])
        ):
            return True
        pos = start + 1
    return False


def drop_unwritten_names(
    result: dict, messages: list[dict], logger: logging.Logger, held: frozenset[str] = frozenset()
) -> dict:
    """*result* without the new name facts whose value no turn the person wrote holds.

    A key the store already *held*, and a delete, pass unchanged: they take the
    same review and conflict rules as any other fact.
    """
    items = result.get("semantic") if isinstance(result, dict) else None
    if not isinstance(items, list):
        return result
    kept = []
    for item in items:
        if (
            isinstance(item, dict)
            and is_name_key(item.get("key"))
            and item["key"] not in held
            and not item.get("delete")
            and not person_wrote(item.get("value"), messages)
        ):
            logger.info(
                "Consolidation dropped %r: its value is in no turn the user wrote", item["key"]
            )
            continue
        kept.append(item)
    if len(kept) == len(items):
        return result
    return {**result, "semantic": kept}
