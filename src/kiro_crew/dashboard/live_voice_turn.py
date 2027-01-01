"""What a live conversation remembers: what was said, the turn under way and the calls it made."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.dashboard import live_voice_notes as notes
from kiro_crew.dashboard import live_voice_tasks as work
from kiro_crew.dashboard.live_voice_fields import Changes
from kiro_crew.platform.context import redact_via_context
from kiro_crew.platform.interfaces_conversation import ConversationSession, ToolCall

#: How often news is given to a model that says nothing to it.
MAX_TELLS = 2
#: What the memory keeps: that many entries, each at most this long.
MAX_ENTRIES, MAX_ENTRY_CHARS = 40, 900


@dataclass
class Memory:
    """What a conversation keeps from one session, and one socket, to the next."""

    said: "list[tuple[str, str]]" = field(default_factory=list)
    book: work.Book = field(default_factory=work.Book)
    #: Not told yet: the newest of each task.
    news: "dict[str, work.News]" = field(default_factory=dict)
    #: The texts of theirs that the voice put others in place of.
    changes: Changes = field(default_factory=Changes)

    def keep(self, who: str, text: str) -> None:
        """Add what the ``user`` or the ``assistant`` said, already redacted."""
        if self.said and self.said[-1][0] == who:
            # Again as one: a secret can come in two parts that say nothing alone.
            text = redact_via_context(f"{self.said.pop()[1]} {text}")
        self.said.append((who, text[-MAX_ENTRY_CHARS:]))
        del self.said[:-MAX_ENTRIES]

    def begins(self) -> None:
        """A conversation begins. What had no answer in the last one is over: the model did that
        wish in place of the next one."""
        if self.said and self.said[-1][0] == "user":
            self.keep("assistant", notes.OVER)

    def history(self) -> "tuple[tuple[str, str], ...]":
        """What was said, from the person's first words on."""
        start = next((n for n, (who, _) in enumerate(self.said) if who == "user"), len(self.said))
        return tuple(self.said[start:])


@dataclass
class Counts:
    """Numbers for the log line at the end, with no word of anybody."""

    sentences: int = 0
    #: Sentences that seem to say something is finished with nothing that says so.
    unfounded: int = 0
    calls: int = 0
    renewals: int = 0


@dataclass(eq=False)
class Turn:
    """What one wish of the person, or one piece of news, leads to. A call belongs to the turn it
    came in, also when another began before it ran."""

    #: The person's words opened it, not news.
    persons: bool = False
    #: What they said in it.
    heard: str = ""
    #: The news that opened it, when they did not.
    news: "work.News | None" = None
    #: Nothing more of it is heard or shown: a stop, or "not for me".
    mute: bool = False
    #: Why it may do nothing: a stop word met more than one task or only asked for silence, or
    #: news was told in the moment the person began. Empty: they spoke on, and it may ask again.
    refuses: "dict[str, Any] | None" = None
    #: What they had said before that, and nothing was done for: the start of the same wish.
    half: str = ""
    #: A sound that had no words after all: the turn before it, whose calls these are.
    means: "Turn | None" = None
    #: What of the voice's own steps those calls are of (``Hands.wish``).
    wish: Any = None
    #: What it did, how many calls it made, and whether anything was said in it.
    did: "set[int]" = field(default_factory=set)
    calls: int = 0
    #: How many calls came while too many waited, and it was not told so yet.
    left_out: int = 0
    #: It called something, or was told once that it had not and said that it did.
    tried: bool = False
    #: It called something besides a look, which is no evidence that anything was done.
    acted: bool = False
    #: One of its steps asked an app to save.
    saved: bool = False
    #: It asked how the tasks stand, and one is finished: a "Done." can be about that one.
    task_done: bool = False
    #: It looked at the screen, or did something there.
    looked: bool = False
    #: It was told once where what it did not find may be.
    urged: bool = False
    #: How many of its own steps failed in a row by now, and whether an agent has the wish, or it was
    #: told once to give it to one.
    failed: int = 0
    #: How many looks and steps in a row did nothing.
    idle: int = 0
    handed: bool = False
    #: Its own steps so far, and those from before it last spoke: it can begin all over again
    #: after it told what it did.
    steps: "list[int]" = field(default_factory=list)
    #: In which view each was done (``Hands.where``).
    views: "dict[int, int]" = field(default_factory=dict)
    #: The ones that come once more now, since one of them found all as it had left it, and the
    #: view that is so for. Each is not done again once.
    again: "list[int]" = field(default_factory=list)
    again_at: "int | None" = None
    told_of: "list[int]" = field(default_factory=list)
    #: When it said last that all is done, which can be while the last step still runs.
    ended_at: float = -1.0
    #: When each was done last, and until when a call of one that was not done again is of the same
    #: breath: it was asked for before the model knew that.
    done_at: "dict[int, float]" = field(default_factory=dict)
    held_until: "dict[int, float]" = field(default_factory=dict)
    #: It was told that a part is not done, since they stopped or paused it.
    broken_off: bool = False
    #: The steps that were done whole, in the words of the calls, and what is there of a text after
    #: them that did not go in whole.
    whole: "list[str]" = field(default_factory=list)
    part: str = ""
    #: Why its last step is not done, as the model is told it, and whether it was told once that
    #: something it said is not so.
    undone: str = ""
    corrected: bool = False
    #: How often it was asked for an answer.
    asked: int = 0
    #: What is left to do of a text that is there, and the app that the last text is in.
    partly: "dict[int, dict[str, Any]]" = field(default_factory=dict)
    wrote_in: str = ""
    answered: bool = False
    #: Something of it says that something is over.
    founded: bool = False
    #: What a stop word of it did. The model hears the same words and may ask for the same.
    halt: "dict[str, Any] | None" = None
    #: News, or a result for it, was given to the model and nothing came of that yet.
    owes: bool = False

    def done(self) -> str:
        """:attr:`whole` as the model is told it, which said of a step it never called that it was
        done, and with "nothing" alone that nothing was typed."""
        done = json.dumps(self.whole, ensure_ascii=False) if self.whole else "nothing"
        if not self.part:
            return done
        return f"{done}, and of the last text only this is there: {json.dumps(self.part, ensure_ascii=False)}"


@dataclass(frozen=True, eq=False)
class Asked:
    """A call of the model, with where it came in: its turn, its session, the number of the
    sentence, and what had been heard of the turn by then."""

    call: ToolCall
    turn: Turn
    session: "ConversationSession | None"
    sentence: int
    heard: str
    at: float
    #: What of the voice's own steps it is one of (``Hands.wish``).
    wish: Any = None


__all__ = ["Asked", "Counts", "MAX_ENTRIES", "MAX_ENTRY_CHARS", "MAX_TELLS", "Memory", "Turn"]
