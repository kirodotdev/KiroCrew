"""Texts a cut is tried in: the credential detector's own corpus, and where to cut it.

No import of the cut itself, so a test file that takes its places from here still loads,
and fails on what is sent, in a tree without it.
"""

from __future__ import annotations

from redaction_structured_cases import secret_cases

from kiro_crew.security.redaction import _credential_redaction_plan

#: Keys the corpus holds none of. URL passwords with punctuation, or a character
#: past ASCII, in them: the gate refuses each whole and no part of it, so ``cut``
#: never ends in a URL's user and password. Each is written in two parts, so that a scan
#: of this repo reads no login here. Labelled values with quotes and
#: punctuation, which the gate reads only with their closing quote or 6 or more
#: characters, and a header token, which it reads from 8.
MORE_KEYS = (
    ("url-password", "see postgres://admin:" "Zq8!Lm3$Xv7^Rt2&@db.example.com:5432/app now"),
    ("url-password", "see https://admin:" "p@ss~word!2024x@db.example.com/app now"),
    ("url-password", "see postgres://admin:" "Zq8\u4e2dLm3$Xv7^Rt2&@db.example.com/app now"),
    ("quoted-password", 'config "password": "Zq8!Lm3$Xv7^Rt2&Wq9#" end'),
    ("punctuated-password", "set password=Zq8!Lm3$Xv7^Rt2&Wq9# end"),
    ("bearer-tilde", "Authorization: Bearer " "ab~cdEF12gh~IJ34kl~MN56 end"),
    # A long value, its label far from its end.
    ("long-quoted-password", 'config "password": "' + ("Zq8!Lm3$Xv7^Rt2&Wq9#" * 5) + '" end'),
)

#: Quoted values with a space in them, which the gate reads whole and no part of.
QUOTED_KEYS = (
    ("quoted-spaced-password", 'config "password": "Zq8!Lm3 $Xv7^Rt2&Wq9#" end'),
    ("single-quoted-spaced-password", "config 'password': 'Zq8!Lm3 $Xv7^Rt2&Wq9#' end"),
    ("env-quoted-spaced-password", 'export DB_PASSWORD="Zq8!Lm3 $Xv7^Rt2&Wq9#" end'),
    ("json-spaced-secret", 'config {"secret":"Zq8!Lm3$Xv7 ^Rt2&Wq9#xx"} end'),
    (
        "escaped-json-spaced-password",
        '"SecretString": "{\\"username\\":\\"kc\\",\\"password\\":\\"Pg-kry'
        + ' Zq8!Lm3$Xv7^Rt2\\"}"',
    ),
    (
        "long-quoted-spaced-password",
        'config "password": "' + ("Zq8!Lm3 $Xv7^Rt2&Wq9#" * 5) + '" end',
    ),
)


#: Chinese page text, 4 characters with no space.
CJK = "\u4e2d\u6587\u9875\u9762"


def spans_of(text: str) -> list[tuple[int, int]]:
    return [(start, end) for start, end, _tag in _credential_redaction_plan(text)[0]]


def _spaced(cases: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Each case again with words put inside its value, as written and in each quote,
    wherever the detector still reads the whole of it."""
    out = []
    for case, text in cases:
        for start, end in spans_of(text):
            half = (start + end) // 2
            value = text[start:half] + " two " + text[half:end]
            for quote in ("", '"', "'"):
                spaced = text[:start] + quote + value + quote + text[end:]
                at = start + len(quote)
                if any(s <= at and at + len(value) <= e for s, e in spans_of(spaced)):
                    out.append((f"{case}/spaced{quote}", spaced))
    return out


CORPUS = [(case[0], case[1]) for case in secret_cases()] + list(MORE_KEYS) + list(QUOTED_KEYS)
#: Every text a cut is tried at each place in.
CUT_CORPUS = CORPUS + _spaced(CORPUS)


def cut_places(cap: int | None = None, count: int | None = None):
    """``(id, text, start, place)`` for each place *place* characters into a text of
    :data:`CUT_CORPUS`, inside a key starting at *start*, where a cut keeps less than
    the text. With *cap*, only the places a cut at *cap* reaches with the key's start
    kept; with *count*, at most that many places spread over each key. The test of each
    point that cuts text walks these."""
    for case, text in CUT_CORPUS:
        for start, end in spans_of(text):
            places = range(start + 1, min(end, len(text) - 1, cap or len(text)))
            step = max(1, len(places) // count) if count else 1
            for place in places[::step]:
                yield case, text, start, place


def led(text: str, place: int, cap: int) -> str:
    """*text* on a line after words, so that a cut of the whole to *cap* characters,
    its ellipsis included, would end *place* characters into *text*. A line of its own,
    since the gate reads some keys only at a line's start (a diff's ``+``)."""
    size = cap - 1 - place
    return ("w " * size)[: size - 1] + "\n" + text if size else text


def part_sent(sent: str, whole: str, start: int) -> bool:
    """Whether *sent*, a cut of *whole* (its head, then an ellipsis), holds the character at
    *start*. An ellipsis inside it stands for a whole key replaced there."""
    at = 0
    for number, piece in enumerate(sent.removesuffix("\u2026").split("\u2026")):
        found = whole.find(piece, at)
        assert found == 0 or (number and found > 0), "the cut text is not a head of the text"
        if found <= start < found + len(piece):
            return True
        at = found + len(piece)
    return False
