"""The reply language a chat follows while ``dashboard.preferred_language`` is Auto.

A chat judges its language ONCE, from the first request the person typed that holds
enough words, and keeps the result on the slot (``_ChatSlot.reply_language``,
persisted with it). Every turn names it through the per-turn reply-language refresh
(``context_assembly.sections.reply_language_refresh``), so English wakes, worker
reports and tool output in a long chat do not pull the replies to English.

The judgement is script-based (``warm_task_brief_inputs.language_of``): no model and
no dependency. Latin-script languages all read as English there, and Cyrillic,
Devanagari and Bengali script each belong to several languages, so for those the
chat stores :data:`FOLLOW_USER` and the turn says "the language of the user's latest
request" instead of a name.

A fixed setting wins over the stored value and clears it, so a chat whose setting is
set back to Auto judges again on its next request. The setting itself is never
written here.
"""

from __future__ import annotations

import re

#: Stored when the chat was judged but its language has no name to give (English,
#: and every script the detector does not recognise or that several languages share).
FOLLOW_USER = "follow"

#: Injected in the place of :data:`FOLLOW_USER`, never stored: this turn answers words the
#: person typed, and :func:`detect` gives them no name. The line then starts from English
#: and gives way to the language of the request. "The language of the user's latest
#: request" alone let the model answer an English request in German after a tool result.
#: No other turn has it (a wake, a worker report, words that may not be the person's): beside
#: an English report it turned German chats to English.
OWN_REQUEST = "own_request"

#: ``language_of`` codes whose script one language owns, each with the name the
#: rule spells out. Han reads as "Chinese" with no script named, since the detector
#: cannot tell Simplified from Traditional. Cyrillic (Russian, Ukrainian,
#: Bulgarian...), Devanagari (Hindi, Marathi, Nepali...) and Bengali script
#: (Bengali, Assamese) are each written by several languages, so they get no name
#: and store :data:`FOLLOW_USER` like any other unnamed script.
NAMES: dict[str, str] = {
    "zh": "Chinese, in the script the user writes (Simplified or Traditional)",
    "ja": "Japanese",
    "ko": "Korean",
}

#: Pasted code, which says nothing about the language a person writes in; the
#: session card's language sample cuts the same spans. A fence of four or more
#: backticks opened at a line start after at most three spaces, with no backtick
#: after its info string, closes only on a line holding a run at least as long and
#: nothing but white space after it, so a ```` block that holds a ``` one is dropped
#: whole, as the chat draws it. Any other ``` run closes on the next ```, and a fence
#: that never closes, even one opened on the last line, runs to the end.
#: shortcut: a fence in a quote, or indented four spaces or more in a list item,
#: reads as any other run does; read container blocks if a README pasted in one is
#: seen judged wrongly.
#: shortcut: an unpaired ``` run inside a line before a long fence closes on that
#: fence's first three backticks, as on main, so the fence is read in pieces; read
#: runs inside a line as the chat does if a request holding both is judged wrongly.
CODE_SPANS = re.compile(
    r"^ {0,3}(?P<ticks>`{4,})[^`\n]*(?:\n|\Z).*?(?:^ {0,3}(?P=ticks)`*[^\S\n]*$|\Z)"
    r"|```.*?(?:```|\Z)|`[^`\n]*`",
    re.DOTALL | re.MULTILINE,
)
_WORD = re.compile(r"[^\W\d_]{2,}")
_HIRAGANA_RUN = re.compile(r"[\u3040-\u309f]+")
#: Letters a named script needs before it is trusted; Latin text needs this many words.
_MIN_SCRIPT_LETTERS = 2
_MIN_WORDS = 3
#: Characters of a request that are judged. The opening of a request decides its
#: language, and the bound keeps a pasted blob from costing time on the event loop.
_MAX_JUDGED_CHARS = 4000


def _is_url_or_path(token: str) -> bool:
    """Whether *token* is an ASCII-only URL or path.

    A token with non-ASCII characters is kept: Chinese or Japanese prose has no
    spaces, so a whole sentence around one slash is a single token.
    """
    return token.isascii() and ("/" in token or "\\" in token)


def _is_script_character(char: str, code: str) -> bool:
    """Whether *char* is in the script ranges used by ``language_of`` for *code*."""
    point = ord(char)
    if code in {"ja", "zh"}:
        return (
            0x4E00 <= point <= 0x9FFF
            or 0x3400 <= point <= 0x4DBF
            or (code == "ja" and 0x3040 <= point <= 0x30FF)
        )
    if code == "ko":
        return 0xAC00 <= point <= 0xD7AF or 0x1100 <= point <= 0x11FF
    return False


def detect(text: str) -> str | None:
    """The stored value for a request *text*, or ``None`` when it is too short to judge.

    Code spans, URLs and paths are dropped first, so a pasted stack trace or a bare
    command does not decide the language. A named script wins when it has at least
    two of its own characters and its weighted count (each counts twice) meets or
    exceeds all other letters. Japanese counts both kana and Han, and is named only
    when kana are at least as many as Han or hiragana appears in two separate runs,
    so Chinese quoting one kana word is not Japanese.
    Anything else needs three words and then stores :data:`FOLLOW_USER`.
    """
    from kiro_crew.dashboard.warm_task_brief_inputs import language_of

    unfenced = CODE_SPANS.sub(" ", (text or "")[:_MAX_JUDGED_CHARS])
    prose = " ".join(token for token in unfenced.split() if not _is_url_or_path(token))
    detected = language_of(prose)
    code = detected if detected in NAMES else ""
    if code:
        script_letters = 0
        kana_letters = 0
        other_letters = 0
        for char in prose:
            if _is_script_character(char, code):
                script_letters += 1
                kana_letters += 0x3040 <= ord(char) <= 0x30FF
            elif char.isalpha():
                other_letters += 1
        # shortcut: Chinese quoting two separate hiragana words reads as Japanese.
        # Weigh the Han around each run if such a chat is seen judged wrongly.
        kana_holds = (
            code != "ja"
            or 2 * kana_letters >= script_letters
            or len(_HIRAGANA_RUN.findall(prose)) >= 2
        )
        if (
            kana_holds
            and script_letters >= _MIN_SCRIPT_LETTERS
            and 2 * script_letters >= other_letters
        ):
            return code
    # shortcut: unfenced code with three words ("def run(x): return x") reads as
    # prose and stores FOLLOW_USER, which only ever asks to follow the user. Strip
    # code more carefully if a chat is seen judged on such a request.
    if len(_WORD.findall(prose)) >= _MIN_WORDS:
        return FOLLOW_USER
    return None


def stored_code(value: object) -> str:
    """*value* when it is a value :func:`detect` stores, else ``""`` (a hand-edited line)."""
    if isinstance(value, str) and (value == FOLLOW_USER or value in NAMES):
        return str(value)
    return ""


def setting_is_fixed(cfg: object) -> bool:
    """Whether ``dashboard.preferred_language`` names a language (not Auto)."""
    from kiro_crew.config.sections import PREFERRED_LANGUAGES

    code = getattr(getattr(cfg, "dashboard", None), "preferred_language", "")
    return isinstance(code, str) and bool(PREFERRED_LANGUAGES.get(code))


def turn_language(stored: str, request_text: str | None, cfg: object) -> tuple[str, str]:
    """``(value to store on the slot, value the turn injects)`` for one turn.

    *request_text* is the person's own words on a real request, ``None`` on any
    other turn (a wake, a worker report, a nudge, a recovery). It is judged only
    while nothing is stored. A fixed setting returns ``("", "")``: the turn injects
    nothing new and the stored value is dropped, so Auto later judges again. An
    unjudged chat injects :data:`FOLLOW_USER`.
    """
    if setting_is_fixed(cfg):
        return "", ""
    if not stored and request_text is not None:
        stored = detect(request_text) or ""
    return stored, stored or FOLLOW_USER


def hidden_turn_tag(stored: str, cfg: object) -> str:
    """The BCP-47 tag a hidden turn writes in from the chat's stored language, or ``""``.

    Only under Auto and only for a named language: :data:`FOLLOW_USER` gives no tag.
    """
    if setting_is_fixed(cfg) or stored == FOLLOW_USER:
        return ""
    return stored_code(stored)
