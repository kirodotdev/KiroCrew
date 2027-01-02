"""An outgoing prompt as segments that each say where their text came from.

A prompt is mostly injected context -- memory, lessons, a member's rules and
notes, steering, replayed history, a work ledger, a cron job's previous result
-- with the user's own turn near the end. The prompt builder
(``kiro_crew.acp.prompt_blocks.build_prompt_blocks``) upgrades text into extra
content blocks (today: a readable image path becomes an image block), and an
upgrade asserts that the user sent it with THIS request. So the builder reads
only :data:`SOURCE_USER` segments; every :data:`SOURCE_INJECTED` segment goes
out as text, as written.

:class:`SegmentedPrompt` is a ``str`` whose value is exactly the concatenation of
its segments, so every transport step that treats the prompt as text keeps
working unchanged. A string operation on it (concatenation, ``replace``) returns
a plain ``str``, and a plain ``str`` reads as ONE user segment: the behaviour every
caller had before segments existed. A step that rewrites a segmented prompt and
must keep its provenance uses :func:`replace_in_injected`.

A leaf module: ``kiro_crew.context`` builds segmented prompts and the ACP layer
reads them, and the agent-sdk boundary forbids application code from importing
``kiro_crew.acp``.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import NamedTuple

#: The user's own words in this turn: the only text a builder may upgrade.
SOURCE_USER = "user"
#: Everything the assembly added around them; sent as text, never upgraded.
SOURCE_INJECTED = "injected"
#: The user's own words on a turn whose sender may not name a file of the host: sent
#: as written. Not :data:`SOURCE_USER`, so a builder reads no file they name; not
#: :data:`SOURCE_INJECTED`, so no step that rewrites injected context touches them.
SOURCE_USER_TEXT = "user_text"
_SOURCES = (SOURCE_USER, SOURCE_INJECTED, SOURCE_USER_TEXT)


class PromptSegment(NamedTuple):
    source: str
    text: str


class SegmentedPrompt(str):
    """A prompt string that also carries its segments' provenance."""

    segments: tuple[PromptSegment, ...]
    #: What the person typed for this turn and nothing else, or ``""`` when that is in
    #: any doubt. Narrower than the user segments, which also hold what the composer put
    #: in (a quote, a paste, a file's marker). Set by ``dashboard.turn_own_words`` alone.
    own_words: str

    def __new__(cls, segments: Iterable[PromptSegment | tuple[str, str]]) -> SegmentedPrompt:
        merged: list[PromptSegment] = []
        for source, text in segments:
            if source not in _SOURCES:
                raise ValueError(f"unknown prompt segment source: {source!r}")
            if not text:
                continue
            if merged and merged[-1].source == source:
                merged[-1] = PromptSegment(source, merged[-1].text + text)
            else:
                merged.append(PromptSegment(source, text))
        self = super().__new__(cls, "".join(text for _, text in merged))
        self.segments = tuple(merged)
        self.own_words = ""
        return self

    def __reduce__(self):  # type: ignore[override]
        # Persisted or pickled, a prompt is text; provenance is per send.
        return (str, (str(self),))


def segments_of(message: str) -> tuple[PromptSegment, ...]:
    """*message*'s segments; a plain string is one user segment."""
    if isinstance(message, SegmentedPrompt):
        return message.segments
    return (PromptSegment(SOURCE_USER, message),) if message else ()


def sole_user_segment(message: str) -> str | None:
    """The one user segment of a prompt its producer marked as partly context, else None.

    An API request's flattened prompt has one: its last user message. A plain string,
    and a segmented prompt with no user segment or with several, have none.
    """
    if not isinstance(message, SegmentedPrompt):
        return None
    own = [text for source, text in message.segments if source == SOURCE_USER]
    return own[0] if len(own) == 1 else None


def text_only_except(message: str, staged: Collection[object] | None) -> str:
    """*message* with its user text as :data:`SOURCE_USER_TEXT`, *staged* lines excepted.

    For a turn whose sender may not name a file of the host. *staged* is the paths
    the channel's own ingest saved for this message, never anything read out of the
    text. A whole line of a user segment that IS one of them stays
    :data:`SOURCE_USER`, so the builder still attaches the sender's real attachment;
    every other byte the sender typed goes out as written. The text is unchanged. A
    message with no user segment comes back as the same object, and so does every
    message when *staged* is ``None``: a turn whose sender may name files.
    """
    segments = segments_of(message)
    if staged is None or all(source != SOURCE_USER for source, _ in segments):
        return message
    out: list[tuple[str, str]] = []
    for source, text in segments:
        if source != SOURCE_USER:
            out.append((source, text))
            continue
        # The lines since the last staged one, joined once: ``SegmentedPrompt`` merges
        # two neighbours of one source by copying, so a slice per line costs the
        # square of the line count.
        typed: list[str] = []
        for line in text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            if body in staged:
                out += [(SOURCE_USER_TEXT, "".join(typed)), (SOURCE_USER, body)]
                typed = [line[len(body) :]]
            else:
                typed.append(line)
        out.append((SOURCE_USER_TEXT, "".join(typed)))
    return SegmentedPrompt(out)


def prepend_injected(prefix: str, message: str) -> str:
    """Prepend injected text without losing an assembled prompt's provenance."""
    if not prefix:
        return message
    if isinstance(message, SegmentedPrompt):
        return SegmentedPrompt([(SOURCE_INJECTED, prefix), *message.segments])
    return prefix + message


#: The frame of the text a turn's script hooks print, in front of the message.
_HOOK_OPENER = "[Hook context]\n"
_HOOK_CLOSER = "[End hook context]"


def hook_context_block(text: str) -> str:
    """*text*, printed by a turn's script hooks, in its frame.

    The block holds one closing line, its own: a hook can print one too, or echo one from
    the message it was given (:func:`behind_hook_context` reads the first).
    """
    return f"{_HOOK_OPENER}{text.replace(_HOOK_CLOSER, '[marker-removed]')}\n{_HOOK_CLOSER}\n\n"


def behind_hook_context(message: str) -> str:
    """*message* without the :func:`hook_context_block` it starts with, if it does."""
    if not message.startswith(_HOOK_OPENER):
        return message
    _block, closed, rest = message.partition(f"\n{_HOOK_CLOSER}\n\n")
    return rest if closed else message


def around(message: str, start: int, end: int) -> SegmentedPrompt:
    """*message* with ``[start:end]`` as the user's text and the rest injected."""
    if not 0 <= start <= end <= len(message):
        raise ValueError("user span outside the prompt")
    return SegmentedPrompt(
        [
            PromptSegment(SOURCE_INJECTED, message[:start]),
            PromptSegment(SOURCE_USER, message[start:end]),
            PromptSegment(SOURCE_INJECTED, message[end:]),
        ]
    )


def replace_in_injected(message: str, old: str, new: str) -> str:
    """*message* with the first *old* inside one injected segment replaced by *new*.

    Provenance survives: the user segment is never searched or touched. A plain
    string is a single user segment, so it falls back to ``str.replace``.
    """
    if not isinstance(message, SegmentedPrompt):
        return message.replace(old, new, 1)
    out: list[PromptSegment] = []
    done = False
    for source, text in message.segments:
        if not done and source == SOURCE_INJECTED and old in text:
            text = text.replace(old, new, 1)
            done = True
        out.append(PromptSegment(source, text))
    if not done:
        return message
    replaced = SegmentedPrompt(out)
    replaced.own_words = message.own_words
    return replaced
