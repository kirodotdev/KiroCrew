"""Shared types for the structured credential detector: hits, tiers and ranks."""

from __future__ import annotations

from dataclasses import dataclass

TAG = "[REDACTED: credential]"
#: The placeholders the credential plan writes (``redaction.CREDENTIAL_REDACTION_TAGS``).
PLAN_TAGS = (TAG, "[REDACTED: encoded credential]")

SECRET = "secret"
IDENTIFIER = "identifier"
TIERS = frozenset({SECRET, IDENTIFIER})
TIER_RANK = {SECRET: 2, IDENTIFIER: 1}

# Resolve step 3: a more certain detector names a merged span.
CERTAINTY_RANK = {
    "checksum": 5,
    "fixed_format": 4,
    "armour": 3,
    "jose": 3,
    "known_key": 2,
    "key_id_pair": 1,
    "structure": 0,
}

# Detectors whose Secret hits a structural Identifier that fully contains them overrides.
CONTAINABLE_DETECTORS = frozenset({"known_key", "key_id_pair"})

# Structural Identifier rows that do NOT override an exact-label (known_key) Secret hit
# (owner ruling R4): the label is exact evidence, the object-name row only an alphabet
# and a length. They still override key-ID pairing.
LABEL_BEATS_RULES = frozenset({"git.object_name"})

# A hit whose unit is still running when a stream window ends, decided as a Secret:
# ``all`` covers everything to the end of the text, ``b64run`` the rest of a base64 run,
# ``encrun`` the rest of an encoded run (base64 in either alphabet, or percent-encoded).
# A run's tail also takes at most two ``=`` after it.
TAIL_ALL = "all"
TAIL_B64RUN = "b64run"
TAIL_ENCRUN = "encrun"
# ``line`` covers the rest of the line a held header, cookie or command-line value is
# on, up to its CR or LF (``headers._held``).
TAIL_LINE = "line"
# ``string`` covers the rest of a held JSON string value, up to the quote that closes it.
TAIL_STRING = "string"
# ``stringline`` covers the rest of a value the decoded reading holds, up to the quote that
# closes its string or a line break as that reading reads one (CR, LF, ``\n``, ``\r``,
# ``\u000a``, ``\u000d``); ``stringline2`` and ``stringline3`` that of a value a reading one
# and two levels further down holds (``engine._NESTED_MAX``), each to its own level's end.
TAIL_STRING_LINE = "stringline"
STRING_LINE_TAILS = (TAIL_STRING_LINE, TAIL_STRING_LINE + "2", TAIL_STRING_LINE + "3")
#: The drops of a value replaced at its hold bound, each read for a private-key BEGIN.
HELD_TAILS = frozenset({TAIL_LINE, TAIL_STRING, *STRING_LINE_TAILS})


@dataclass(frozen=True, slots=True)
class Hit:
    """One detection over ``text[start:end]``. Never holds the value itself."""

    start: int
    end: int
    rule_id: str
    tier: str
    detector: str
    certainty: str
    structural: bool = False
    tail: str = ""
    # Where the text this hit was decided from begins, when that is before ``start``
    # (a URL parameter is decided from its URL's start); -1 when it is ``start``. A
    # stream keeps this position uncommitted until the hit itself is committed.
    anchor: int = -1
    # The quote a Secret's mask is written between, as a JSON string at its level (``"``,
    # ``\\"``, ...; empty: the bare tag), and where that spelling starts in the text.
    quote: str = ""
    quote_at: int = -1

    def rank_key(self) -> tuple[int, int, int, str]:
        """Ascending sort key: higher tier, more certain detector, longer span, lower id."""
        return (
            -TIER_RANK[self.tier],
            -CERTAINTY_RANK[self.certainty],
            -(self.end - self.start),
            self.rule_id,
        )


Span = tuple[int, int, str, str]
